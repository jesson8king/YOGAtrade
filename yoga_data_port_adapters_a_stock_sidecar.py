#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only a-stock-data sidecar adapter for the YOGA data port.

This adapter ports a narrow first wave of public-data enrichments inspired by
the `simonlin1212/a-stock-data` project. It is intentionally shadow-only:

    evidence_only=true
    production_behavior_changed=false
    promotion_use_allowed=false
    ai_prompt_allowed=false

It does not replace KPL HTTP. It only emits supplemental evidence for:
    - external_context_now
    - postclose_attribution_context
    - stock_microstructure_now
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, TypedDict

import requests

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save


MODULE = "AStockSidecar"
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
EM_SESSION = requests.Session()
EM_SESSION.headers.update({"User-Agent": UA})
EM_MIN_INTERVAL = 1.2
EM_LAST_CALL_TS = [0.0]
DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
FALLBACK_STOCK_CODE = "600519"
EM_MAX_RETRIES = 2


class SidecarResult(TypedDict):
    label: str
    capability_id: str
    usage_layer: str
    temporal_scope: str
    ok: bool
    degraded: bool
    row_count: int
    freshness_class: str
    latest_time: str
    key_digest: dict[str, Any]
    downgrade_reason: str
    payload_integrity_ok: bool
    ai_prompt_allowed: bool
    production_action_allowed: bool
    error_type: str
    error_message: str


class SidecarReport(TypedDict):
    schema_version: int
    generated_at: str
    report_date: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    inputs: dict[str, str]
    results: list[SidecarResult]
    summary: dict[str, Any]
    outputs: dict[str, str]


CAPABILITY_BY_LABEL: dict[str, str] = {
    "eastmoney_concept_blocks": "external_context_now",
    "eastmoney_fund_flow_minute": "stock_microstructure_now",
    "dragon_tiger_board": "postclose_attribution_context",
    "daily_dragon_tiger": "postclose_attribution_context",
    "eastmoney_global_news": "external_context_now",
    "eastmoney_stock_news": "external_context_now",
}

LAYER_BY_LABEL: dict[str, str] = {
    "eastmoney_concept_blocks": "external_context",
    "eastmoney_fund_flow_minute": "supporting_signal",
    "dragon_tiger_board": "postclose_attribution",
    "daily_dragon_tiger": "postclose_attribution",
    "eastmoney_global_news": "external_context",
    "eastmoney_stock_news": "external_context",
}

TEMPORAL_SCOPE_BY_LABEL: dict[str, str] = {
    "eastmoney_concept_blocks": "same_day_context",
    "eastmoney_fund_flow_minute": "realtime",
    "dragon_tiger_board": "postclose_snapshot",
    "daily_dragon_tiger": "postclose_snapshot",
    "eastmoney_global_news": "realtime",
    "eastmoney_stock_news": "realtime",
}


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a-stock-data sidecar evidence for YOGA data port.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Report date YYYYMMDD, default Beijing today.")
    parser.add_argument("--stock-code", required=False, default=FALLBACK_STOCK_CODE, help="Six-digit stock code.")
    return parser.parse_args(argv)


def beijing_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def beijing_today_compact() -> str:
    return beijing_now().strftime("%Y%m%d")


def iso_date(report_date: str) -> str:
    if len(report_date) == 8 and report_date.isdigit():
        return f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:8]}"
    return report_date


def shift_iso_date(iso_day: str, offset_days: int) -> str:
    base_day = dt.datetime.strptime(iso_day, "%Y-%m-%d").date()
    shifted = base_day + dt.timedelta(days=offset_days)
    return shifted.isoformat()


def normalized_stock_code(raw_code: str) -> str:
    code = str(raw_code).strip().upper()
    if code.endswith(".SH") or code.endswith(".SZ") or code.endswith(".BJ"):
        code = code.split(".", 1)[0]
    if code.startswith(("SH", "SZ", "BJ")):
        code = code[2:]
    return code


def market_code(code: str) -> int:
    if code.startswith("6"):
        return 1
    return 0


def em_get(url: str, params: dict[str, Any], headers: dict[str, str], timeout: int) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(1, EM_MAX_RETRIES + 1):
        wait = EM_MIN_INTERVAL - (time.time() - EM_LAST_CALL_TS[0])
        if wait > 0:
            time.sleep(wait + random.uniform(0.1, 0.4))
        try:
            response = EM_SESSION.get(url, params=params, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            log(
                f"a-stock-data eastmoney request retry attempt={attempt} url={url}",
                module=MODULE,
            )
            if attempt >= EM_MAX_RETRIES:
                raise
            time.sleep(0.8 + random.uniform(0.1, 0.3))
        finally:
            EM_LAST_CALL_TS[0] = time.time()
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"unexpected eastmoney request state: {url}")


def eastmoney_datacenter(
    report_name: str,
    filter_str: str,
    page_size: int,
    sort_columns: str,
    sort_types: str,
) -> list[dict[str, Any]]:
    params = {
        "reportName": report_name,
        "columns": "ALL",
        "filter": filter_str,
        "pageNumber": "1",
        "pageSize": str(page_size),
        "sortColumns": sort_columns,
        "sortTypes": sort_types,
        "source": "WEB",
        "client": "WEB",
    }
    headers = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
    response = em_get(DATACENTER_URL, params=params, headers=headers, timeout=15)
    payload = response.json()
    if not isinstance(payload, dict):
        return []
    result = payload.get("result", {})
    if not isinstance(result, dict):
        return []
    data = result.get("data", [])
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def eastmoney_concept_blocks(code: str) -> dict[str, Any]:
    params = {
        "fltt": "2",
        "invt": "2",
        "secid": f"{market_code(code)}.{code}",
        "spt": "3",
        "pi": "0",
        "pz": "200",
        "po": "1",
        "fields": "f12,f14,f3,f128",
    }
    headers = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
    response = em_get("https://push2.eastmoney.com/api/qt/slist/get", params=params, headers=headers, timeout=15)
    payload = response.json()
    diff = (payload.get("data") or {}).get("diff") or {}
    items = diff.values() if isinstance(diff, dict) else diff
    boards: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        boards.append(
            {
                "name": str(item.get("f14", "")),
                "code": str(item.get("f12", "")),
                "change_pct": item.get("f3", ""),
                "lead_stock": str(item.get("f128", "")),
            }
        )
    return {
        "total": len(boards),
        "boards": boards,
        "concept_tags": [str(board["name"]) for board in boards if str(board["name"])],
    }


def eastmoney_fund_flow_minute(code: str) -> list[dict[str, Any]]:
    params = {
        "secid": f"{market_code(code)}.{code}",
        "klt": 1,
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
    }
    headers = {
        "User-Agent": UA,
        "Referer": "https://quote.eastmoney.com/",
        "Origin": "https://quote.eastmoney.com",
    }
    response = em_get(
        "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get",
        params=params,
        headers=headers,
        timeout=10,
    )
    payload = response.json()
    rows: list[dict[str, Any]] = []
    for line in (payload.get("data", {}) or {}).get("klines", []):
        if not isinstance(line, str):
            continue
        parts = line.split(",")
        if len(parts) < 6:
            continue
        rows.append(
            {
                "time": parts[0],
                "main_net": float(parts[1]),
                "small_net": float(parts[2]),
                "mid_net": float(parts[3]),
                "large_net": float(parts[4]),
                "super_net": float(parts[5]),
            }
        )
    return rows


def dragon_tiger_board(code: str, trade_date: str, look_back: int) -> dict[str, Any]:
    start = dt.datetime.strptime(trade_date, "%Y-%m-%d") - dt.timedelta(days=look_back)
    start_str = start.strftime("%Y-%m-%d")
    records_data = eastmoney_datacenter(
        "RPT_DAILYBILLBOARD_DETAILSNEW",
        filter_str=f"(TRADE_DATE>='{start_str}')(TRADE_DATE<='{trade_date}')(SECURITY_CODE=\"{code}\")",
        page_size=50,
        sort_columns="TRADE_DATE",
        sort_types="-1",
    )
    records: list[dict[str, Any]] = []
    for row in records_data:
        records.append(
            {
                "date": str(row.get("TRADE_DATE", ""))[:10],
                "reason": str(row.get("EXPLANATION", "")),
                "net_buy_wan": round((row.get("BILLBOARD_NET_AMT") or 0) / 10000, 1),
                "turnover_pct": round(float(row.get("TURNOVERRATE") or 0), 2),
            }
        )

    seats_buy: list[dict[str, Any]] = []
    seats_sell: list[dict[str, Any]] = []
    institution = {"buy_amt_wan": 0.0, "sell_amt_wan": 0.0, "net_amt_wan": 0.0}
    if records:
        latest_date = str(records[0]["date"])
        buy_rows = eastmoney_datacenter(
            "RPT_BILLBOARD_DAILYDETAILSBUY",
            filter_str=f"(TRADE_DATE='{latest_date}')(SECURITY_CODE=\"{code}\")",
            page_size=10,
            sort_columns="BUY",
            sort_types="-1",
        )
        sell_rows = eastmoney_datacenter(
            "RPT_BILLBOARD_DAILYDETAILSSELL",
            filter_str=f"(TRADE_DATE='{latest_date}')(SECURITY_CODE=\"{code}\")",
            page_size=10,
            sort_columns="SELL",
            sort_types="-1",
        )
        for row in buy_rows[:5]:
            seats_buy.append(
                {
                    "name": str(row.get("OPERATEDEPT_NAME", "")),
                    "buy_amt_wan": round((row.get("BUY") or 0) / 10000, 1),
                    "sell_amt_wan": round((row.get("SELL") or 0) / 10000, 1),
                    "net_wan": round((row.get("NET") or 0) / 10000, 1),
                }
            )
        for row in sell_rows[:5]:
            seats_sell.append(
                {
                    "name": str(row.get("OPERATEDEPT_NAME", "")),
                    "buy_amt_wan": round((row.get("BUY") or 0) / 10000, 1),
                    "sell_amt_wan": round((row.get("SELL") or 0) / 10000, 1),
                    "net_wan": round((row.get("NET") or 0) / 10000, 1),
                }
            )
        for row in buy_rows:
            if str(row.get("OPERATEDEPT_CODE", "")) == "0":
                institution["buy_amt_wan"] += round((row.get("BUY") or 0) / 10000, 1)
        for row in sell_rows:
            if str(row.get("OPERATEDEPT_CODE", "")) == "0":
                institution["sell_amt_wan"] += round((row.get("SELL") or 0) / 10000, 1)
        institution["net_amt_wan"] = round(institution["buy_amt_wan"] - institution["sell_amt_wan"], 1)
    return {
        "records": records,
        "seats": {"buy": seats_buy, "sell": seats_sell},
        "institution": institution,
    }


def daily_dragon_tiger(trade_date: str) -> dict[str, Any]:
    rows = eastmoney_datacenter(
        "RPT_DAILYBILLBOARD_DETAILSNEW",
        filter_str=f"(TRADE_DATE>='{trade_date}')(TRADE_DATE<='{trade_date}')",
        page_size=500,
        sort_columns="BILLBOARD_NET_AMT",
        sort_types="-1",
    )
    stocks: list[dict[str, Any]] = []
    actual_date = trade_date
    if rows:
        actual_date = str(rows[0].get("TRADE_DATE", ""))[:10] or trade_date
    for row in rows:
        stocks.append(
            {
                "code": str(row.get("SECURITY_CODE", "")),
                "name": str(row.get("SECURITY_NAME_ABBR", "")),
                "reason": str(row.get("EXPLANATION", "")),
                "change_pct": round(float(row.get("CHANGE_RATE") or 0), 2),
                "net_buy_wan": round((row.get("BILLBOARD_NET_AMT") or 0) / 10000, 1),
                "turnover_pct": round(float(row.get("TURNOVERRATE") or 0), 2),
            }
        )
    return {"date": actual_date, "total_records": len(stocks), "stocks": stocks}


def eastmoney_stock_news(code: str, page_size: int) -> list[dict[str, Any]]:
    callback_name = "jQuery_news"
    inner_params = json.dumps(
        {
            "uid": "",
            "keyword": code,
            "type": ["cmsArticleWebOld"],
            "client": "web",
            "clientType": "web",
            "clientVersion": "curr",
            "param": {
                "cmsArticleWebOld": {
                    "searchScope": "default",
                    "sort": "default",
                    "pageIndex": 1,
                    "pageSize": page_size,
                    "preTag": "",
                    "postTag": "",
                }
            },
        },
        separators=(",", ":"),
    )
    params = {"cb": callback_name, "param": inner_params}
    headers = {"User-Agent": UA, "Referer": "https://so.eastmoney.com/"}
    response = em_get(
        "https://search-api-web.eastmoney.com/search/jsonp",
        params=params,
        headers=headers,
        timeout=15,
    )
    text = response.text
    left = text.find("(")
    right = text.rfind(")")
    if left < 0 or right <= left:
        return []
    payload = json.loads(text[left + 1 : right])
    rows: list[dict[str, Any]] = []
    for article in (payload.get("result", {}) or {}).get("cmsArticleWebOld", []) or []:
        if not isinstance(article, dict):
            continue
        rows.append(
            {
                "title": re.sub(r"<[^>]+>", "", str(article.get("title", ""))),
                "content": re.sub(r"<[^>]+>", "", str(article.get("content", "")))[:200],
                "time": str(article.get("date", "")),
                "source": str(article.get("mediaName", "")),
                "url": str(article.get("url", "")),
            }
        )
    return rows


def eastmoney_global_news(page_size: int) -> list[dict[str, Any]]:
    params = {
        "client": "web",
        "biz": "web_724",
        "fastColumn": "102",
        "sortEnd": "",
        "pageSize": str(page_size),
        "req_trace": str(uuid.uuid4()),
    }
    headers = {"User-Agent": UA, "Referer": "https://kuaixun.eastmoney.com/"}
    response = em_get(
        "https://np-weblist.eastmoney.com/comm/web/getFastNewsList",
        params=params,
        headers=headers,
        timeout=10,
    )
    payload = response.json()
    rows: list[dict[str, Any]] = []
    for item in (payload.get("data", {}) or {}).get("fastNewsList", []) or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "title": str(item.get("title", "")),
                "summary": str(item.get("summary", ""))[:200],
                "time": str(item.get("showTime", "")),
            }
        )
    return rows


def base_result(label: str) -> SidecarResult:
    return {
        "label": label,
        "capability_id": CAPABILITY_BY_LABEL[label],
        "usage_layer": LAYER_BY_LABEL[label],
        "temporal_scope": TEMPORAL_SCOPE_BY_LABEL[label],
        "ok": False,
        "degraded": True,
        "row_count": 0,
        "freshness_class": "empty",
        "latest_time": "",
        "key_digest": {},
        "downgrade_reason": "",
        "payload_integrity_ok": False,
        "ai_prompt_allowed": False,
        "production_action_allowed": False,
        "error_type": "",
        "error_message": "",
    }


def classify_freshness(label: str, now: dt.datetime, row_count: int) -> str:
    if row_count <= 0:
        return "empty"
    temporal_scope = TEMPORAL_SCOPE_BY_LABEL[label]
    if temporal_scope == "postclose_snapshot":
        return "postclose_ok"
    if temporal_scope == "same_day_context":
        return "same_day_context"
    market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if market_open <= now <= market_close:
        return "live"
    return "same_day_closed"


def validate_payload_integrity(label: str, digest: dict[str, Any]) -> bool:
    if label == "eastmoney_concept_blocks":
        return int(digest.get("board_count", 0)) > 0 and bool(digest.get("top_tags"))
    if label == "eastmoney_fund_flow_minute":
        return int(digest.get("row_count", 0)) > 0 and bool(digest.get("latest_time"))
    if label == "dragon_tiger_board":
        return "record_count" in digest and "institution_net_wan" in digest
    if label == "daily_dragon_tiger":
        return "total_records" in digest and "top_net_buy_wan" in digest
    if label == "eastmoney_global_news":
        return int(digest.get("row_count", 0)) > 0 and bool(digest.get("latest_time"))
    if label == "eastmoney_stock_news":
        return int(digest.get("row_count", 0)) > 0 and bool(digest.get("latest_time"))
    return False


def call_guard(fn) -> tuple[Any, str, str]:
    try:
        return fn(), "", ""
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__, str(exc)


def load_previous_results(report_date: str) -> dict[str, SidecarResult]:
    path = TRACK_PATH / f"a_stock_data_sidecar_{report_date}.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return {}
    rows = payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, SidecarResult] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        label = str(row.get("label", "")).strip()
        if label:
            result[label] = row  # type: ignore[assignment]
    return result


def row_is_ready(row: SidecarResult) -> bool:
    return bool(row["ok"]) and not bool(row["degraded"]) and not bool(str(row["error_type"]).strip())


def prefer_previous_ready_results(results: list[SidecarResult], previous_rows: dict[str, SidecarResult]) -> list[SidecarResult]:
    stabilized: list[SidecarResult] = []
    for row in results:
        previous_row = previous_rows.get(row["label"])
        if previous_row is not None and row_is_ready(previous_row) and not row_is_ready(row):
            stabilized.append(previous_row)
            continue
        stabilized.append(row)
    return stabilized


def fill_result(
    label: str,
    payload: Any,
    digest: dict[str, Any],
    now: dt.datetime,
    error_type: str,
    error_message: str,
) -> SidecarResult:
    result = base_result(label)
    if error_type:
        result["error_type"] = error_type
        result["error_message"] = error_message
        result["downgrade_reason"] = "exception"
        return result
    row_count = int(digest.get("row_count", digest.get("board_count", digest.get("total_records", digest.get("record_count", 0)))))
    latest_time = str(digest.get("latest_time", digest.get("trade_date", "")))
    degraded = row_count <= 0
    result["ok"] = True
    result["degraded"] = degraded
    result["row_count"] = row_count
    result["freshness_class"] = classify_freshness(label, now, row_count)
    result["latest_time"] = latest_time
    result["key_digest"] = digest
    result["downgrade_reason"] = "no_data" if degraded else ""
    result["payload_integrity_ok"] = validate_payload_integrity(label, digest)
    return result


def digest_concept_blocks(payload: dict[str, Any]) -> dict[str, Any]:
    boards = payload.get("boards", [])
    tags = payload.get("concept_tags", [])
    return {
        "board_count": len(boards) if isinstance(boards, list) else 0,
        "top_tags": list(tags[:5]) if isinstance(tags, list) else [],
    }


def digest_fund_flow_minute(payload: list[dict[str, Any]]) -> dict[str, Any]:
    total_main_net = round(sum(float(item.get("main_net", 0.0)) for item in payload), 2)
    latest_time = str(payload[-1].get("time", "")) if payload else ""
    latest_main_net = float(payload[-1].get("main_net", 0.0)) if payload else 0.0
    return {
        "row_count": len(payload),
        "latest_time": latest_time,
        "latest_main_net": latest_main_net,
        "total_main_net": total_main_net,
    }


def digest_dragon_tiger_board(payload: dict[str, Any]) -> dict[str, Any]:
    records = payload.get("records", [])
    institution = payload.get("institution", {})
    latest_trade_date = ""
    if isinstance(records, list) and records:
        latest_trade_date = str(records[0].get("date", ""))
    return {
        "record_count": len(records) if isinstance(records, list) else 0,
        "trade_date": latest_trade_date,
        "institution_net_wan": float(institution.get("net_amt_wan", 0.0)) if isinstance(institution, dict) else 0.0,
        "top_reason": str(records[0].get("reason", "")) if isinstance(records, list) and records else "",
    }


def digest_daily_dragon_tiger(payload: dict[str, Any]) -> dict[str, Any]:
    stocks = payload.get("stocks", [])
    top_net_buy = 0.0
    if isinstance(stocks, list) and stocks:
        top_net_buy = float(stocks[0].get("net_buy_wan", 0.0))
    return {
        "total_records": int(payload.get("total_records", 0)),
        "trade_date": str(payload.get("date", "")),
        "top_net_buy_wan": top_net_buy,
        "top_stock": str(stocks[0].get("name", "")) if isinstance(stocks, list) and stocks else "",
    }


def digest_global_news(payload: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "row_count": len(payload),
        "latest_time": str(payload[0].get("time", "")) if payload else "",
        "top_title": str(payload[0].get("title", "")) if payload else "",
    }


def digest_stock_news(payload: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "row_count": len(payload),
        "latest_time": str(payload[0].get("time", "")) if payload else "",
        "top_title": str(payload[0].get("title", "")) if payload else "",
    }


def pick_daily_dragon_tiger_top_stock(payload: dict[str, Any]) -> str:
    stocks = payload.get("stocks", [])
    if not isinstance(stocks, list) or not stocks:
        return ""
    first = stocks[0]
    if not isinstance(first, dict):
        return ""
    for key in ("code", "stock_code", "scode", "SECURITY_CODE"):
        value = first.get(key)
        text = normalized_stock_code(str(value or ""))
        if text:
            return text
    return ""


def resolve_postclose_trade_date(now: dt.datetime, report_trade_date: str) -> tuple[str, dict[str, Any]]:
    for offset_days in range(0, 6):
        trade_date = shift_iso_date(report_trade_date, -offset_days)
        payload = daily_dragon_tiger(trade_date)
        if not isinstance(payload, dict):
            continue
        if int(payload.get("total_records", 0) or 0) > 0:
            return trade_date, payload
    return report_trade_date, {}


def run_concept_blocks(stock_code: str, now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: eastmoney_concept_blocks(stock_code))
    digest = digest_concept_blocks(payload) if isinstance(payload, dict) else {}
    return fill_result("eastmoney_concept_blocks", payload, digest, now, error_type, error_message)


def run_fund_flow_minute(stock_code: str, now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: eastmoney_fund_flow_minute(stock_code))
    digest = digest_fund_flow_minute(payload) if isinstance(payload, list) else {}
    return fill_result("eastmoney_fund_flow_minute", payload, digest, now, error_type, error_message)


def run_dragon_tiger_board(stock_code: str, trade_date: str, now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: dragon_tiger_board(stock_code, trade_date, 30))
    digest = digest_dragon_tiger_board(payload) if isinstance(payload, dict) else {}
    return fill_result("dragon_tiger_board", payload, digest, now, error_type, error_message)


def run_daily_dragon_tiger_payload(payload: dict[str, Any], now: dt.datetime) -> SidecarResult:
    digest = digest_daily_dragon_tiger(payload) if isinstance(payload, dict) else {}
    return fill_result("daily_dragon_tiger", payload, digest, now, "", "")


def run_daily_dragon_tiger(trade_date: str, now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: daily_dragon_tiger(trade_date))
    if error_type:
        return fill_result("daily_dragon_tiger", payload, {}, now, error_type, error_message)
    return run_daily_dragon_tiger_payload(payload, now)


def run_global_news(now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: eastmoney_global_news(20))
    digest = digest_global_news(payload) if isinstance(payload, list) else {}
    return fill_result("eastmoney_global_news", payload, digest, now, error_type, error_message)


def run_stock_news(stock_code: str, now: dt.datetime) -> SidecarResult:
    payload, error_type, error_message = call_guard(lambda: eastmoney_stock_news(stock_code, 20))
    digest = digest_stock_news(payload) if isinstance(payload, list) else {}
    return fill_result("eastmoney_stock_news", payload, digest, now, error_type, error_message)


def build_summary(results: list[SidecarResult]) -> dict[str, Any]:
    ready = [item for item in results if item["ok"] and not item["error_type"] and not item["degraded"]]
    failed = [item for item in results if item["error_type"]]
    degraded = [item for item in results if item["ok"] and item["degraded"] and not item["error_type"]]
    ai_prompt_locked = all(not item["ai_prompt_allowed"] for item in results)
    production_locked = all(not item["production_action_allowed"] for item in results)
    capability_calibrated = all(item["capability_id"] == CAPABILITY_BY_LABEL[item["label"]] for item in results)
    usage_layer_calibrated = all(item["usage_layer"] == LAYER_BY_LABEL[item["label"]] for item in results)
    payload_integrity_ready_count = sum(1 for item in results if item["payload_integrity_ok"])
    family_status: dict[str, dict[str, Any]] = {}
    for layer_name in ("external_context", "supporting_signal", "postclose_attribution"):
        layer_rows = [item for item in results if item["usage_layer"] == layer_name]
        family_status[layer_name] = {
            "total": len(layer_rows),
            "ready": sum(1 for item in layer_rows if item["ok"] and not item["degraded"] and not item["error_type"]),
            "degraded": sum(1 for item in layer_rows if item["ok"] and item["degraded"] and not item["error_type"]),
            "failed": sum(1 for item in layer_rows if bool(item["error_type"])),
            "ready_labels": [item["label"] for item in layer_rows if item["ok"] and not item["degraded"] and not item["error_type"]],
            "degraded_labels": [item["label"] for item in layer_rows if item["ok"] and item["degraded"] and not item["error_type"]],
            "failed_labels": [item["label"] for item in layer_rows if bool(item["error_type"])],
        }
    return {
        "ready_count": len(ready),
        "failed_count": len(failed),
        "degraded_count": len(degraded),
        "labels_total": len(results),
        "labels_ready": [item["label"] for item in ready],
        "labels_failed": [item["label"] for item in failed],
        "labels_degraded": [item["label"] for item in degraded],
        "payload_integrity_ready_count": payload_integrity_ready_count,
        "ai_prompt_locked": ai_prompt_locked,
        "production_locked": production_locked,
        "capability_calibrated": capability_calibrated,
        "usage_layer_calibrated": usage_layer_calibrated,
        "family_status": family_status,
        "sidecar_contract_ok": ai_prompt_locked and production_locked and capability_calibrated and usage_layer_calibrated,
    }


def build_report(report_date: str, stock_code: str) -> SidecarReport:
    now = beijing_now()
    trade_date = iso_date(report_date)
    normalized_code = normalized_stock_code(stock_code)
    previous_rows = load_previous_results(report_date)
    resolved_postclose_trade_date, resolved_daily_dragon_tiger = resolve_postclose_trade_date(now, trade_date)
    resolved_postclose_stock_code = pick_daily_dragon_tiger_top_stock(resolved_daily_dragon_tiger) or normalized_code
    results = [
        run_concept_blocks(normalized_code, now),
        run_fund_flow_minute(normalized_code, now),
        run_dragon_tiger_board(resolved_postclose_stock_code, resolved_postclose_trade_date, now),
        (
            run_daily_dragon_tiger_payload(resolved_daily_dragon_tiger, now)
            if resolved_daily_dragon_tiger
            else run_daily_dragon_tiger(trade_date, now)
        ),
        run_global_news(now),
        run_stock_news(normalized_code, now),
    ]
    results = prefer_previous_ready_results(results, previous_rows)
    return {
        "schema_version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "report_date": report_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "inputs": {
            "stock_code": normalized_code,
            "resolved_postclose_trade_date": resolved_postclose_trade_date,
            "resolved_postclose_stock_code": resolved_postclose_stock_code,
        },
        "results": results,
        "summary": build_summary(results),
        "outputs": {
            "json": str(TRACK_PATH / f"a_stock_data_sidecar_{report_date}.json"),
            "markdown": str(OUTPUT_PATH / f"a_stock_data_sidecar_{report_date}.md"),
        },
    }


def build_markdown(report: SidecarReport) -> str:
    summary = report["summary"]
    lines = [
        f"# A-Stock-Data Sidecar {report['report_date']}",
        "",
        "## 结论",
        f"- ready=`{summary['ready_count']}` degraded=`{summary['degraded_count']}` failed=`{summary['failed_count']}` total=`{summary['labels_total']}`",
        f"- sidecar_contract_ok=`{summary['sidecar_contract_ok']}`",
        f"- capability_calibrated=`{summary['capability_calibrated']}` usage_layer_calibrated=`{summary['usage_layer_calibrated']}`",
        f"- ai_prompt_locked=`{summary['ai_prompt_locked']}` production_locked=`{summary['production_locked']}`",
        "",
        "## Family 状态",
    ]
    family_status = summary.get("family_status", {})
    if isinstance(family_status, dict):
        for layer_name in ("external_context", "supporting_signal", "postclose_attribution"):
            row = family_status.get(layer_name, {})
            if not isinstance(row, dict):
                continue
            lines.append(
                f"- {layer_name} | ready=`{row.get('ready', 0)}` degraded=`{row.get('degraded', 0)}` "
                f"failed=`{row.get('failed', 0)}` total=`{row.get('total', 0)}`"
            )
    lines.extend(
        [
            "",
        "## 端点逐项",
        ]
    )
    for item in report["results"]:
        lines.append(
            f"- {item['label']} | capability={item['capability_id']} | layer={item['usage_layer']} | "
            f"ok={item['ok']} | degraded={item['degraded']} | rows={item['row_count']} | "
            f"freshness={item['freshness_class']} | payload_ok={item['payload_integrity_ok']} | "
            f"downgrade={item['downgrade_reason']}"
        )
    return "\n".join(lines)


def save_report(report: SidecarReport) -> tuple[str, str]:
    json_path = report["outputs"]["json"]
    markdown_path = report["outputs"]["markdown"]
    if not safe_json_save(json_path, report, atomic=True):
        raise RuntimeError(f"failed to save sidecar report: {json_path}")
    markdown_target = Path(markdown_path)
    markdown_target.parent.mkdir(parents=True, exist_ok=True)
    markdown_tmp = markdown_target.with_suffix(markdown_target.suffix + ".tmp")
    markdown_tmp.write_text(build_markdown(report), encoding="utf-8")
    markdown_tmp.replace(markdown_target)
    return json_path, markdown_path


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    report_date = str(args.date) if args.date else beijing_today_compact()
    report = build_report(report_date, str(args.stock_code))
    json_path, markdown_path = save_report(report)
    summary = report["summary"]
    log(
        "a-stock-data sidecar saved "
        f"json={json_path} markdown={markdown_path} "
        f"ready={summary['ready_count']}/{summary['labels_total']} "
        f"contract_ok={summary['sidecar_contract_ok']}",
        module=MODULE,
    )
    print(json_path)
    print(markdown_path)
    return 0 if summary["sidecar_contract_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
