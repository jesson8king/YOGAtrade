#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build read-only market-intel sidecar artifacts for Data Harbor and TATA."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlencode


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import get_config, http_get, relay_get_kline_minute, relay_post, safe_json_save
from yoga_data_harbor_daily_review import LoadedArtifact, limitup_perf_rows, top_sectors
from yoga_runtime import write_task_status


MODULE = "DataHarborMarketIntel"
SCHEMA_VERSION = "data_harbor_market_intel_v1"


class SourceStatus(TypedDict):
    ready: bool
    source: str
    detail: str


class KeyStock(TypedDict):
    ts_code: str
    code: str
    name: str
    sector_name: str
    board_text: str
    concepts: list[str]
    close_pct: float
    turnover_rate: float


class BlockFlowRow(TypedDict):
    name: str
    pct: float
    main_net: float
    leader: str


class NewsDigest(TypedDict):
    policy: list[str]
    finance: list[str]
    global_market: list[str]
    stock_specific: list[str]


class KlineDigest(TypedDict):
    ts_code: str
    name: str
    bars: int
    latest_close: float
    session_return_pct: float
    late_return_pct: float
    late_amount_total: float
    trend: str
    summary: str


@dataclass(frozen=True)
class Context:
    date_key: str
    generated_at: str
    stage: str


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build market-intel sidecar for Data Harbor.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--stage", choices=("first", "refresh"), default="refresh", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(argv)


def current_date_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def resolve_date_key(raw_date: str | None) -> str:
    if raw_date:
        if not re.fullmatch(r"\d{8}", raw_date):
            raise ValueError(f"invalid date key: {raw_date}")
        return raw_date
    return current_date_key()


def output_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_market_intel_{date_key}.json"


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        payload = json.load(file_obj)
    return payload if isinstance(payload, dict) else {}


def read_news_items(date_key: str) -> list[dict[str, Any]]:
    payload = load_json(TRACK_PATH / f"post_market_news_{date_key}.json")
    rows = payload.get("news", [])
    return [row for row in rows if isinstance(row, dict)]


def normalize_concepts(value: str) -> list[str]:
    parts = [item.strip() for item in re.split(r"[、,，/ ]+", value) if item.strip()]
    return parts[:4]


def to_ts_code(code: str) -> str:
    text = str(code).strip()
    if not re.fullmatch(r"\d{6}", text):
        return text
    if text.startswith(("6", "5", "9")):
        return f"{text}.SH"
    if text.startswith(("8", "4")):
        return f"{text}.BJ"
    return f"{text}.SZ"


def board_height(board_text: str) -> int:
    direct_match = re.search(r"(\d+)板", board_text)
    if direct_match:
        return int(direct_match.group(1))
    ladder_match = re.search(r"(\d+)天(\d+)板", board_text)
    if ladder_match:
        return int(ladder_match.group(2))
    if "首板" in board_text:
        return 1
    return 0


def selected_key_stocks(date_key: str) -> tuple[list[KeyStock], SourceStatus]:
    post_review_path = TRACK_PATH / f"kpl_post_review_{date_key}.json"
    post_review_data = load_json(post_review_path)
    sector_rows = top_sectors(
        LoadedArtifact(
            label="kpl_post_review",
            path=post_review_path,
            exists=post_review_path.exists(),
            data=post_review_data if post_review_data else None,
            text=None,
            generated_at=str(post_review_data.get("compiled_at", "")),
        ),
        date_key,
    )
    target_names = {str(row.get("name", "")).strip() for row in sector_rows[:4] if isinstance(row, dict)}
    if not target_names:
        return ([], {"ready": False, "source": "kpl_post_review+limitup_perf", "detail": "no_target_sectors"})
    rows: list[KeyStock] = []
    for raw in limitup_perf_rows(date_key):
        sector_name = raw["primary_sector"].strip()
        if sector_name not in target_names:
            continue
        rows.append(
            {
                "ts_code": to_ts_code(raw["code"]),
                "code": raw["code"],
                "name": raw["name"],
                "sector_name": sector_name,
                "board_text": raw["board_text"],
                "concepts": normalize_concepts(raw["concepts"]),
                "close_pct": raw["pct_chg"],
                "turnover_rate": raw["turnover_rate"],
            }
        )
    rows.sort(
        key=lambda item: (
            board_height(item["board_text"]),
            item["turnover_rate"],
            item["close_pct"],
        ),
        reverse=True,
    )
    deduped: list[KeyStock] = []
    seen: set[str] = set()
    sector_counts: dict[str, int] = {}
    for row in rows:
        if row["ts_code"] in seen:
            continue
        current_sector_count = sector_counts.get(row["sector_name"], 0)
        if current_sector_count >= 2:
            continue
        seen.add(row["ts_code"])
        sector_counts[row["sector_name"]] = current_sector_count + 1
        deduped.append(row)
        if len(deduped) >= 8:
            break
    if not deduped:
        return ([], {"ready": False, "source": "kpl_post_review+limitup_perf", "detail": "no_key_stocks_selected"})
    return (deduped, {"ready": True, "source": "kpl_post_review+limitup_perf", "detail": f"rows={len(deduped)}"})


def fetch_post_endpoint(endpoint: str, payload: dict[str, Any], timeout: int) -> tuple[dict[str, Any], SourceStatus]:
    response = relay_post(endpoint, payload, timeout=timeout, module=MODULE)
    if not response:
        return ({}, {"ready": False, "source": endpoint, "detail": "relay_unavailable"})
    if not bool(response.get("ok", False)):
        return ({}, {"ready": False, "source": endpoint, "detail": str(response.get("error", "not_ok"))})
    return (response, {"ready": True, "source": endpoint, "detail": "ok"})


def fetch_get_endpoint(endpoint: str, params: dict[str, Any], timeout: int) -> tuple[dict[str, Any], SourceStatus]:
    relay_url = str(get_config("relay_url")).rstrip("/")
    secret = str(get_config("relay_secret"))
    query = urlencode({key: value for key, value in params.items() if value not in ("", None)})
    url = f"{relay_url}{endpoint}"
    if query:
        url = f"{url}?{query}"
    try:
        response = http_get(url, timeout=timeout, headers={"X-Auth-Token": secret}, max_retries=2, module=MODULE)
    except Exception as exc:
        return ({}, {"ready": False, "source": endpoint, "detail": str(exc)})
    if response.status_code != 200:
        return ({}, {"ready": False, "source": endpoint, "detail": f"http_{response.status_code}"})
    try:
        payload = response.json()
    except ValueError as exc:
        return ({}, {"ready": False, "source": endpoint, "detail": f"invalid_json:{exc}"})
    if not isinstance(payload, dict):
        return ({}, {"ready": False, "source": endpoint, "detail": "non_dict_payload"})
    if not bool(payload.get("ok", False)):
        return ({}, {"ready": False, "source": endpoint, "detail": str(payload.get("error", "not_ok"))})
    return (payload, {"ready": True, "source": endpoint, "detail": "ok"})


def to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def pct_to_float(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, str):
        text = value.replace("%", "").replace("＋", "+").strip()
        try:
            return float(text)
        except ValueError:
            return 0.0
    return to_float(value)


def date_lag_days(trade_date: str, date_key: str) -> int:
    try:
        trade_day = datetime.strptime(trade_date, "%Y%m%d")
        target_day = datetime.strptime(date_key, "%Y%m%d")
    except ValueError:
        return 999
    return abs((trade_day - target_day).days)


def block_flow_rows(raw_rows: list[dict[str, Any]]) -> list[BlockFlowRow]:
    rows: list[BlockFlowRow] = []
    for raw in raw_rows[:5]:
        name = str(raw.get("行业") or raw.get("名称") or raw.get("name") or "").strip()
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "pct": pct_to_float(
                    raw.get("行业-涨跌幅")
                    or raw.get("涨跌幅")
                    or raw.get("今日涨跌幅")
                    or raw.get("pct")
                ),
                "main_net": to_float(raw.get("主力净流入-净额") or raw.get("主力净流入") or raw.get("净额") or raw.get("main_net")),
                "leader": str(raw.get("领涨股") or raw.get("领涨股票") or raw.get("leader") or "").strip(),
            }
        )
    return rows


def summarize_news_line(row: dict[str, Any]) -> str:
    title = str(row.get("title", "")).strip()
    media = str(row.get("media", row.get("source", ""))).strip()
    if media:
        return f"{title} [{media}]"
    return title


def build_news_digest(date_key: str, key_stocks: list[KeyStock]) -> NewsDigest:
    news_rows = read_news_items(date_key)
    key_names = {row["name"] for row in key_stocks}
    digest: NewsDigest = {"policy": [], "finance": [], "global_market": [], "stock_specific": []}
    for row in news_rows:
        line = summarize_news_line(row)
        if not line:
            continue
        category = str(row.get("category", "")).strip()
        title = str(row.get("title", "")).strip()
        if any(name and name in title for name in key_names):
            if len(digest["stock_specific"]) < 6:
                digest["stock_specific"].append(line)
            continue
        if category == "policy" and len(digest["policy"]) < 6:
            digest["policy"].append(line)
            continue
        if category == "global_market" and len(digest["global_market"]) < 4:
            digest["global_market"].append(line)
            continue
        if category in {"finance_news", "market_review"} and len(digest["finance"]) < 6:
            digest["finance"].append(line)
    return digest


def summarize_northbound(raw_rows: list[dict[str, Any]], date_key: str) -> dict[str, Any]:
    if not raw_rows:
        return {}
    latest = raw_rows[-1]
    trade_date = str(latest.get("日期", "")).replace("-", "")
    lag_days = date_lag_days(trade_date, date_key) if trade_date else 999
    if trade_date and lag_days > 1:
        return {}
    return {
        "trade_date": str(latest.get("日期", "")),
        "lag_days": lag_days if trade_date else None,
        "net_buy": to_float(latest.get("当日成交净买额")),
        "buy_amount": to_float(latest.get("买入成交额")),
        "sell_amount": to_float(latest.get("卖出成交额")),
        "hs300_pct": to_float(latest.get("沪深300-涨跌幅")),
    }


def summarize_dragon_tiger(raw_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    ordered = sorted(
        raw_rows,
        key=lambda row: abs(
            to_float(
                row.get("龙虎榜净买额")
                or row.get("净买额")
                or row.get("净额")
            )
        ),
        reverse=True,
    )
    for raw in ordered[:8]:
        name = str(raw.get("名称") or raw.get("股票名称") or "").strip()
        code = str(raw.get("代码") or raw.get("股票代码") or "").strip()
        if not name or not code:
            continue
        normalized.append(
            {
                "ts_code": to_ts_code(code.zfill(6)),
                "name": name,
                "reason": str(raw.get("上榜原因") or raw.get("解读") or "").strip(),
                "buy_amount": to_float(raw.get("龙虎榜买入额") or raw.get("买入金额") or raw.get("买入额")),
                "sell_amount": to_float(raw.get("龙虎榜卖出额") or raw.get("卖出金额") or raw.get("卖出额")),
                "net_amount": to_float(raw.get("龙虎榜净买额") or raw.get("净买额") or raw.get("净额")),
            }
        )
    return normalized


def summarize_margin(raw_data: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for code, items in raw_data.items():
        matched = [row for row in items if isinstance(row, dict)]
        if not matched:
            continue
        latest = matched[0]
        rows.append(
            {
                "ts_code": to_ts_code(str(code)),
                "fin_balance": to_float(latest.get("融资余额") or latest.get("融资余额(元)") or latest.get("融资买入额")),
                "fin_buy": to_float(latest.get("融资买入额")),
                "sec_balance": to_float(latest.get("融券余额") or latest.get("融券余量金额")),
            }
        )
    return rows


def summarize_holder_count(raw_map: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for code, items in raw_map.items():
        matched = [row for row in items if isinstance(row, dict)]
        if not matched:
            continue
        latest = matched[-1]
        rows.append(
            {
                "ts_code": to_ts_code(str(code)),
                "latest_event": str(latest.get("变动期间") or latest.get("公告日期") or "").strip(),
                "holder": str(latest.get("变动股东") or "").strip(),
                "change_count": str(latest.get("变动数量") or "").strip(),
                "route": str(latest.get("变动途径") or "").strip(),
            }
        )
    return rows


def summarize_unlock(raw_rows: list[dict[str, Any]], key_stocks: list[KeyStock]) -> list[dict[str, Any]]:
    key_codes = {row["code"] for row in key_stocks}
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        code = str(raw.get("股票代码") or raw.get("证券代码") or "").strip().zfill(6)
        if code not in key_codes:
            continue
        rows.append(
            {
                "ts_code": to_ts_code(code),
                "name": str(raw.get("股票简称") or raw.get("股票名称") or "").strip(),
                "unlock_date": str(raw.get("解禁时间") or raw.get("日期") or "").strip(),
                "unlock_market_value": to_float(raw.get("解禁市值") or raw.get("解禁金额")),
                "unlock_ratio": to_float(raw.get("解禁比例") or raw.get("解禁股占总股本比例")),
            }
        )
    return rows[:6]


def summarize_kline(ts_code: str, stock_name: str, raw_bars: list[dict[str, Any]]) -> KlineDigest | None:
    if len(raw_bars) < 3:
        return None
    closes = [to_float(row.get("close")) for row in raw_bars if isinstance(row, dict)]
    amounts = [to_float(row.get("amount")) for row in raw_bars if isinstance(row, dict)]
    if len(closes) < 3:
        return None
    window_open_close = closes[0]
    latest_close = closes[-1]
    late_base = closes[max(len(closes) - 4, 0)]
    session_return_pct = 0.0 if window_open_close == 0 else round((latest_close / window_open_close - 1.0) * 100.0, 2)
    late_return_pct = 0.0 if late_base == 0 else round((latest_close / late_base - 1.0) * 100.0, 2)
    late_amount_total = round(sum(amounts[-3:]), 2)
    if late_amount_total == 0.0 and session_return_pct == 0.0 and late_return_pct == 0.0:
        return None
    if late_return_pct >= 1.5:
        trend = "late_acceleration"
    elif late_return_pct <= -1.5:
        trend = "late_fade"
    elif session_return_pct >= 0:
        trend = "range_up"
    else:
        trend = "range_down"
    summary = (
        f"{stock_name} {ts_code} 近1h{session_return_pct:+.2f}% "
        f"尾段{late_return_pct:+.2f}% 近三段成交额{late_amount_total:.0f} trend={trend}"
    )
    return {
        "ts_code": ts_code,
        "name": stock_name,
        "bars": len(closes),
        "latest_close": latest_close,
        "session_return_pct": session_return_pct,
        "late_return_pct": late_return_pct,
        "late_amount_total": late_amount_total,
        "trend": trend,
        "summary": summary,
    }


def build_kline_digests(key_stocks: list[KeyStock]) -> tuple[list[KlineDigest], SourceStatus]:
    codes = [row["code"] for row in key_stocks[:6]]
    if not codes:
        return ([], {"ready": False, "source": "/api/kline/minute", "detail": "no_codes"})
    raw = relay_get_kline_minute(codes=codes, klt=5, lmt=12, fqt=1, module=MODULE)
    if not isinstance(raw, dict) or not raw:
        return ([], {"ready": False, "source": "/api/kline/minute", "detail": "no_payload"})
    name_map = {row["code"]: row for row in key_stocks}
    rows: list[KlineDigest] = []
    for code, bars in raw.items():
        stock = name_map.get(str(code))
        if stock is None or not isinstance(bars, list):
            continue
        digest = summarize_kline(stock["ts_code"], stock["name"], [item for item in bars if isinstance(item, dict)])
        if digest is not None:
            rows.append(digest)
    rows.sort(key=lambda item: (item["trend"], item["late_return_pct"], item["session_return_pct"]), reverse=True)
    return (rows[:6], {"ready": bool(rows), "source": "/api/kline/minute", "detail": f"rows={len(rows)}"})


def build_payload(context: Context) -> dict[str, Any]:
    key_stocks, key_stocks_status = selected_key_stocks(context.date_key)
    stock_codes = [row["code"] for row in key_stocks]
    news_digest = build_news_digest(context.date_key, key_stocks)

    concept_response, concept_status = fetch_get_endpoint("/api/akshare/block_flow", {"sector": "concept", "top": 8}, 30)
    industry_response, industry_status = fetch_get_endpoint("/api/akshare/block_flow", {"sector": "industry", "top": 8}, 30)
    northbound_response, northbound_status = fetch_get_endpoint("/api/akshare/northbound", {"days": 5}, 30)
    dragon_tiger_response, dragon_tiger_status = fetch_get_endpoint("/api/akshare/dragon_tiger", {"date": context.date_key}, 30)
    margin_response, margin_status = fetch_post_endpoint("/api/akshare/margin_detail", {"symbols": stock_codes, "date": context.date_key}, 45)
    news_response, stock_news_status = fetch_post_endpoint("/api/akshare/news", {"symbols": stock_codes, "limit": 6}, 45)

    holder_statuses: dict[str, SourceStatus] = {}
    holder_rows: dict[str, list[dict[str, Any]]] = {}
    for stock in key_stocks[:4]:
        response, status = fetch_get_endpoint("/api/akshare/holder_count", {"symbol": stock["code"]}, 30)
        holder_statuses[stock["ts_code"]] = status
        holder_rows[stock["code"]] = response.get("data", []) if isinstance(response.get("data"), list) else []

    unlock_response, unlock_status = fetch_get_endpoint("/api/akshare/unlock_schedule", {"days": 30}, 30)
    kline_digests, kline_status = build_kline_digests(key_stocks)
    concept_rows = block_flow_rows([row for row in concept_response.get("data", []) if isinstance(row, dict)])
    industry_rows = block_flow_rows([row for row in industry_response.get("data", []) if isinstance(row, dict)])
    northbound = summarize_northbound([row for row in northbound_response.get("data", []) if isinstance(row, dict)], context.date_key)
    dragon_tiger = summarize_dragon_tiger([row for row in dragon_tiger_response.get("data", []) if isinstance(row, dict)])
    margin_rows = summarize_margin(margin_response.get("data", {}) if isinstance(margin_response.get("data"), dict) else {})
    holder_summary = summarize_holder_count(holder_rows)
    unlock_rows = summarize_unlock([row for row in unlock_response.get("data", []) if isinstance(row, dict)], key_stocks)
    if not northbound:
        northbound_status = {"ready": False, "source": "/api/akshare/northbound", "detail": "stale_trade_date"}

    payload = {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "stage": context.stage,
        "runtime_boundary": {
            "read_only": True,
            "ai_prompt_allowed": True,
            "trading_action_allowed": False,
            "production_action_allowed": False,
            "usage": "review_and_observation_only",
        },
        "source_status": {
            "concept_block_flow": concept_status,
            "industry_block_flow": industry_status,
            "northbound": northbound_status,
            "dragon_tiger": dragon_tiger_status,
            "margin_detail": margin_status,
            "stock_news": stock_news_status,
            "unlock_schedule": unlock_status,
            "minute_kline": kline_status,
            "holder_count": holder_statuses,
            "key_stocks_selection": key_stocks_status,
        },
        "key_stocks": key_stocks,
        "news_digest": news_digest,
        "concept_block_flow": concept_rows,
        "industry_block_flow": industry_rows,
        "northbound": northbound,
        "dragon_tiger": dragon_tiger,
        "margin_detail": margin_rows,
        "holder_count": holder_summary,
        "unlock_schedule": unlock_rows,
        "stock_news": news_response.get("data", {}) if isinstance(news_response.get("data"), dict) else {},
        "minute_kline_digest": kline_digests,
        "review_highlights": build_review_highlights(
            news_digest,
            concept_rows,
            industry_rows,
            northbound,
            kline_digests,
        ),
    }
    return payload


def build_review_highlights(
    news_digest: NewsDigest,
    concept_rows: list[BlockFlowRow],
    industry_rows: list[BlockFlowRow],
    northbound: dict[str, Any],
    kline_digests: list[KlineDigest],
) -> list[str]:
    rows: list[str] = []
    if news_digest["policy"]:
        rows.append(f"政策催化: {news_digest['policy'][0]}")
    if concept_rows:
        first = concept_rows[0]
        rows.append(
            f"概念资金: {first['name']} 涨幅{first['pct']:+.2f}% 主力净额{first['main_net']:.0f} 领涨股={first['leader'] or '未知'}"
        )
    if industry_rows:
        first = industry_rows[0]
        rows.append(
            f"行业资金: {first['name']} 涨幅{first['pct']:+.2f}% 主力净额{first['main_net']:.0f} 领涨股={first['leader'] or '未知'}"
        )
    if northbound:
        rows.append(
            f"北向资金: 当日净买额{northbound.get('net_buy', 0.0):.2f} 沪深300涨跌幅{northbound.get('hs300_pct', 0.0):+.2f}%"
        )
    if kline_digests:
        rows.append(f"尾盘结构: {kline_digests[0]['summary']}")
    return rows[:6]


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}][{MODULE}] {message}")


def write_outputs(date_key: str, payload: dict[str, Any]) -> Path:
    path = output_path(date_key)
    ok = safe_json_save(str(path), payload, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save market intel payload: {path}")
    return path


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    context = Context(
        date_key=date_key,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        stage=str(args.stage),
    )
    payload = build_payload(context)
    output = None
    if args.write:
        output = write_outputs(date_key, payload)
        log(f"wrote {output}")
        write_task_status(
            MODULE,
            {
                "status": "ok",
                "date": date_key,
                "output_path": str(output),
                "review_highlights": payload.get("review_highlights", [])[:4],
            },
        )
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
