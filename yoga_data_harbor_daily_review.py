#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a detailed daily data-harbor review report from local YOGA artifacts."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import safe_json_save
from yoga_runtime import write_task_status


MODULE = "DataHarborDailyReview"
SCHEMA_VERSION = "data_harbor_daily_review_v1"
THEME_BRIDGE_PROFILES: dict[str, dict[str, Any]] = {
    "算力": {
        "preferred_sectors": ("智能电网", "电源", "通信", "电力", "发电机"),
        "bridge_keywords": ("算力", "数据中心", "液冷", "东数西算", "服务器", "AI", "通信"),
        "sector_weights": {"智能电网": 24, "电源": 22, "通信": 18, "电力": 14, "发电机": 12},
    },
    "芯片": {
        "preferred_sectors": ("通信", "算力", "先进封装", "存储芯片", "第三代半导体"),
        "bridge_keywords": ("芯片", "半导体", "存储", "先进封装", "光刻胶", "服务器", "通信"),
        "sector_weights": {"通信": 22, "算力": 18},
    },
    "电力": {
        "preferred_sectors": ("智能电网", "电源", "发电机", "储能", "通信"),
        "bridge_keywords": ("智能电网", "特高压", "电源", "储能", "算力", "数据中心"),
        "sector_weights": {"智能电网": 24, "电源": 22, "发电机": 16, "储能": 14, "通信": 12},
    },
    "通信": {
        "preferred_sectors": ("算力", "芯片", "电源", "智能电网"),
        "bridge_keywords": ("通信", "光模块", "PCB", "算力", "服务器", "数据中心"),
        "sector_weights": {"算力": 24, "芯片": 18, "电源": 14, "智能电网": 12},
    },
}


class ArtifactReference(TypedDict):
    label: str
    path: str
    exists: bool
    generated_at: str


class CloseSummary(TypedDict):
    sh_pct: str
    sz_pct: str
    cy_pct: str
    turnover: str
    up_count: str
    down_count: str
    limit_up_count: str
    source_title: str
    source_excerpt: str
    leading_sectors: list[str]
    lagging_sectors: list[str]


class MinuteSegment(TypedDict):
    label: str
    start_time: str
    end_time: str
    return_pct: str
    amount_total: str
    interpretation: str


class LimitupPerfRow(TypedDict):
    code: str
    name: str
    primary_sector: str
    concepts: str
    turnover_rate: float
    board_text: str
    sector_hint: str
    latest_price: float
    pct_chg: float


class SectorPankouSnapshot(TypedDict):
    name: str
    plate_id: str
    turnover_pct: float
    pe: float
    main_buy: float
    main_sell: float
    main_net: float
    up_count: int
    down_count: int
    flat_count: int
    circulating_value: float
    total_value: float


class MorningBiddingRow(TypedDict):
    code: str
    name: str
    auction_pct: float
    limit_buy_amount: float
    auction_net: float
    auction_turnover_pct: float
    auction_amount: float
    concepts: str
    board_text: str


class SectorAuctionRow(TypedDict):
    plate_id: str
    name: str
    auction_pct: float
    amount: float
    net_amount: float


class SectorStockAuctionSnapshot(TypedDict):
    name: str
    plate_id: str
    rows: list[MorningBiddingRow]
    path: str


class RiseFallAnalysisSummary(TypedDict):
    row: list[Any]
    row_count: int
    target_date_present: bool


class SharpWithdrawalRow(TypedDict):
    code: str
    name: str
    high_pct: float
    retreat_pct: float
    close_pct: float


class MarketCapacitySummary(TypedDict):
    yclnstr: str
    last: str
    s_zrcs: str
    s_zrtj: str


class KPLSupplement(TypedDict):
    disk_review: dict[str, Any]
    disk_review_path: str
    money_effect_hist: dict[str, Any]
    money_effect_hist_path: str
    zhangfu_detail: dict[str, Any]
    zhangfu_detail_path: str
    sector_pankou: list[SectorPankouSnapshot]
    sector_pankou_paths: list[str]
    all_sector_interval: dict[str, Any]
    all_sector_interval_path: str
    morning_bidding: list[MorningBiddingRow]
    morning_bidding_path: str
    sector_auction: list[SectorAuctionRow]
    sector_auction_path: str
    sector_stock_auction: list[SectorStockAuctionSnapshot]
    rise_fall_analysis: RiseFallAnalysisSummary
    rise_fall_analysis_path: str
    sharp_withdrawal: list[SharpWithdrawalRow]
    sharp_withdrawal_path: str
    market_capacity: MarketCapacitySummary
    market_capacity_path: str
    warnings: list[str]


class ReportPaths(TypedDict):
    markdown_path: str
    summary_path: str


@dataclass(frozen=True)
class LoadedArtifact:
    label: str
    path: Path
    exists: bool
    data: dict[str, Any] | None
    text: str | None
    generated_at: str


@dataclass(frozen=True)
class ReportContext:
    date_key: str
    generated_at: str
    evening_report: LoadedArtifact
    post_review: LoadedArtifact
    data_port_summary: LoadedArtifact
    tushare_port: LoadedArtifact
    kpl_http_port: LoadedArtifact
    emotion_phase: LoadedArtifact
    signal_tracking: LoadedArtifact
    yoga_state: LoadedArtifact
    market_regime: LoadedArtifact
    post_market_news: LoadedArtifact


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build YOGA daily data-harbor review markdown.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def current_date_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def resolve_date_key(raw_date: str | None) -> str:
    if raw_date:
        if not re.fullmatch(r"\d{8}", raw_date):
            raise ValueError(f"invalid date key: {raw_date}")
        return raw_date
    return current_date_key()


def iso_date(date_key: str) -> str:
    return f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"


def file_generated_at(path: Path) -> str:
    if not path.exists():
        return ""
    return datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")


def load_json_artifact(label: str, path: Path) -> LoadedArtifact:
    if not path.exists():
        return LoadedArtifact(label=label, path=path, exists=False, data=None, text=None, generated_at="")
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"{label} must be a JSON object: {path}")
    generated_at = str(data.get("generated_at", "") or data.get("compiled_at", "") or data.get("updated_at", ""))
    if not generated_at:
        generated_at = file_generated_at(path)
    return LoadedArtifact(label=label, path=path, exists=True, data=data, text=None, generated_at=generated_at)


def load_text_artifact(label: str, path: Path) -> LoadedArtifact:
    if not path.exists():
        return LoadedArtifact(label=label, path=path, exists=False, data=None, text=None, generated_at="")
    with path.open("r", encoding="utf-8") as file_obj:
        text = file_obj.read()
    return LoadedArtifact(label=label, path=path, exists=True, data=None, text=text, generated_at=file_generated_at(path))


def build_context(date_key: str) -> ReportContext:
    return ReportContext(
        date_key=date_key,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        evening_report=load_text_artifact("evening_report", OUTPUT_PATH / f"evening_report_{date_key}.txt"),
        post_review=load_json_artifact("kpl_post_review", TRACK_PATH / f"kpl_post_review_{date_key}.json"),
        data_port_summary=load_json_artifact("daily_market_data_port_summary", TRACK_PATH / f"daily_market_data_port_summary_{date_key}.json"),
        tushare_port=load_json_artifact("tushare_minute_price_volume_port", TRACK_PATH / f"tushare_minute_price_volume_port_{date_key}.json"),
        kpl_http_port=load_json_artifact("kpl_http_data_port", TRACK_PATH / f"kpl_http_data_port_{date_key}.json"),
        emotion_phase=load_json_artifact("emotion_phase", TRACK_PATH / f"emotion_phase_{date_key}.json"),
        signal_tracking=load_json_artifact("signal_tracking", TRACK_PATH / f"signal_tracking_{date_key}.json"),
        yoga_state=load_json_artifact("yoga_state", TRACK_PATH / "yoga_state.json"),
        market_regime=load_json_artifact("market_regime", TRACK_PATH / "market_regime.json"),
        post_market_news=load_json_artifact("post_market_news", TRACK_PATH / f"post_market_news_{date_key}.json"),
    )


def read_dict(data: LoadedArtifact) -> dict[str, Any]:
    return data.data if isinstance(data.data, dict) else {}


def parse_pct(direction: str, value: str) -> float:
    numeric = float(value)
    if direction == "跌":
        return -numeric
    return numeric


def normalize_turnover(value: str, unit: str) -> str:
    numeric = float(value)
    if unit == "亿":
        return f"{numeric / 10000.0:.2f}万亿"
    return f"{numeric:.2f}万亿"


def parse_news_list(post_market_news: LoadedArtifact) -> list[dict[str, Any]]:
    data = read_dict(post_market_news)
    news = data.get("news", [])
    if isinstance(news, list):
        rows = [row for row in news if isinstance(row, dict)]
        return rows
    return []


def parse_sector_names(text: str) -> list[str]:
    cleaned = text.replace("板块", "").replace("概念", "")
    parts = re.split(r"[、，,；; ]+", cleaned)
    return [part.strip() for part in parts if part.strip()]


def first_match_value(news: list[dict[str, Any]], patterns: list[str]) -> str:
    for item in news:
        content = str(item.get("content", ""))
        for pattern in patterns:
            match = re.search(pattern, content)
            if match:
                return str(match.group("value"))
    return "未知"


def find_close_summary(post_market_news: LoadedArtifact) -> CloseSummary:
    news = parse_news_list(post_market_news)
    chosen: dict[str, Any] | None = None
    for item in news:
        content = str(item.get("content", ""))
        title = str(item.get("title", ""))
        if "截至收盘" in content and "创业板指" in content and "沪指" in content:
            chosen = item
            break
        if "收评" in title and "创业板指" in content:
            chosen = item
            break
    if chosen is None:
        return {
            "sh_pct": "未知",
            "sz_pct": "未知",
            "cy_pct": "未知",
            "turnover": "未知",
            "up_count": "未知",
            "down_count": "未知",
            "limit_up_count": "未知",
            "source_title": "close_summary_missing",
            "source_excerpt": "",
            "leading_sectors": [],
            "lagging_sectors": [],
        }

    content = str(chosen.get("content", ""))
    title = str(chosen.get("title", ""))
    sh_match = re.search(r"沪指(?P<dir>涨|跌)(?P<value>[\d.]+)%", content)
    sz_match = re.search(r"深(?:证成指|成指)(?P<dir>涨|跌)(?P<value>[\d.]+)%", content)
    cy_match = re.search(r"创业板指(?P<dir>涨|跌)(?P<value>[\d.]+)%", content)
    turnover_match = re.search(
        r"(?:沪深(?:京)?两市|沪深京三市)成交额(?:达到)?(?P<value>[\d.]+)(?P<unit>万亿|亿)",
        content,
    )
    up_match = re.search(r"(?:上涨股票数量超过|全市场超)(?P<value>\d+)只(?:个)?股上涨", content)
    down_match = re.search(r"(?:全市场超|有超)(?P<value>\d+)只(?:个)?股下跌", content)
    limit_match = re.search(r"(?:近|超)(?P<value>\d+)只股票涨停", content)
    if not (sh_match and sz_match and cy_match and turnover_match):
        return {
            "sh_pct": "未知",
            "sz_pct": "未知",
            "cy_pct": "未知",
            "turnover": "未知",
            "up_count": "未知",
            "down_count": "未知",
            "limit_up_count": "未知",
            "source_title": title or "close_summary_parse_failed",
            "source_excerpt": content[:220],
            "leading_sectors": [],
            "lagging_sectors": [],
        }

    lead_lag_match = re.search(
        r"行业板块涨多跌少，(?P<lead>.+?)板块涨幅居前，(?P<lag>.+?)板块跌幅居前",
        content,
    )
    leading_sectors = parse_sector_names(lead_lag_match.group("lead")) if lead_lag_match else []
    lagging_sectors = parse_sector_names(lead_lag_match.group("lag")) if lead_lag_match else []
    if not up_match:
        up_value = first_match_value(news, [r"(?:上涨股票数量超过|全市场超)(?P<value>\d+)只(?:个)?股上涨"])
    else:
        up_value = up_match.group("value")
    if not down_match:
        down_value = first_match_value(news, [r"(?:全市场超|有超)(?P<value>\d+)只(?:个)?股下跌"])
    else:
        down_value = down_match.group("value")

    return {
        "sh_pct": f"{parse_pct(sh_match.group('dir'), sh_match.group('value')):+.2f}%",
        "sz_pct": f"{parse_pct(sz_match.group('dir'), sz_match.group('value')):+.2f}%",
        "cy_pct": f"{parse_pct(cy_match.group('dir'), cy_match.group('value')):+.2f}%",
        "turnover": normalize_turnover(turnover_match.group("value"), turnover_match.group("unit")),
        "up_count": up_value,
        "down_count": down_value,
        "limit_up_count": limit_match.group("value") if limit_match else "未知",
        "source_title": title,
        "source_excerpt": content[:220],
        "leading_sectors": leading_sectors[:8],
        "lagging_sectors": lagging_sectors[:8],
    }


def find_lianban_article(post_market_news: LoadedArtifact) -> str:
    news = parse_news_list(post_market_news)
    for item in news:
        title = str(item.get("title", ""))
        content = str(item.get("content", ""))
        if "连板股分析" in title or "连板股" in content:
            return content
    return ""


def parse_lianban_summary(post_market_news: LoadedArtifact) -> dict[str, str]:
    content = find_lianban_article(post_market_news)
    if not content:
        return {}
    total_match = re.search(r"连板股总数(?P<value>\d+)只", content)
    high_match = re.search(r"三连板及以上个股(?P<value>\d+)只", content)
    rate_match = re.search(r"晋级率(?P<value>[\d.]+)%", content)
    return {
        "连板股总数": total_match.group("value") if total_match else "未知",
        "三连板及以上": high_match.group("value") if high_match else "未知",
        "晋级率": f"{rate_match.group('value')}%" if rate_match else "未知",
    }


def top_sectors(post_review: LoadedArtifact) -> list[dict[str, Any]]:
    data = read_dict(post_review)
    limitup = data.get("limitup", {})
    rows = limitup.get("top_sectors", []) if isinstance(limitup, dict) else []
    return [row for row in rows if isinstance(row, dict)]


def representative_stock_name(sector_row: dict[str, Any]) -> str:
    stocks = sector_row.get("stocks", [])
    if not isinstance(stocks, list) or not stocks:
        return str(sector_row.get("name", "未知样本"))

    def board_score(stock_name: Any) -> tuple[int, int]:
        text = str(stock_name)
        match = re.search(r"(\d+)板", text)
        if match:
            return (1, int(match.group(1)))
        return (0, 0)

    best_name = max(stocks, key=board_score)
    return str(best_name)


def limitup_perf_rows(date_key: str) -> list[LimitupPerfRow]:
    path = TRACK_PATH / "kaipanla" / f"limitup_perf_{date_key}.json"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as file_obj:
        raw = json.load(file_obj)
    if not isinstance(raw, dict):
        raise TypeError(f"limitup_perf must be a JSON object: {path}")
    info = raw.get("info")
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        raise ValueError(f"limitup_perf info shape invalid: {path}")

    rows: list[LimitupPerfRow] = []
    for raw_row in info[0]:
        if not isinstance(raw_row, list) or len(raw_row) < 23:
            continue
        rows.append(
            {
                "code": str(raw_row[0]),
                "name": str(raw_row[1]),
                "primary_sector": str(raw_row[5]),
                "concepts": str(raw_row[12]),
                "turnover_rate": float(raw_row[14]),
                "board_text": str(raw_row[18]),
                "sector_hint": str(raw_row[19]),
                "latest_price": float(raw_row[21]),
                "pct_chg": float(raw_row[22]),
            }
        )
    return rows


def read_json_path(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    return data if isinstance(data, dict) else {}


def save_json_path(path: Path, payload: dict[str, Any]) -> None:
    ok = safe_json_save(str(path), payload, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save json: {path}")


def get_kpl_client() -> Any:
    client = getattr(get_kpl_client, "_client", None)
    if client is not None:
        return client
    from kaipanla_client import KaipanlaClient

    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    setattr(get_kpl_client, "_client", client)
    return client


def fetch_raw_kpl_history(params: dict[str, str]) -> dict[str, Any]:
    from kaipanla_client import HOST_HISTORY

    client = get_kpl_client()
    data = client._request(HOST_HISTORY, params, cache_key=None, cache_ttl=0)  # noqa: SLF001
    return data if isinstance(data, dict) else {}


def fetch_raw_kpl_l2(params: dict[str, str]) -> dict[str, Any]:
    from kaipanla_client import HOST_L2

    client = get_kpl_client()
    data = client._request(HOST_L2, params, cache_key=None, cache_ttl=0)  # noqa: SLF001
    return data if isinstance(data, dict) else {}


def payload_day_matches(payload: dict[str, Any], date_key: str) -> bool:
    raw_day = str(payload.get("Day", "") or payload.get("day", "") or payload.get("Date", ""))
    if not raw_day:
        return True
    return raw_day in (date_key, iso_date(date_key))


def fetch_disk_review_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"disk_review_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_history(
        {
            "a": "DiskReview",
            "apiv": "w33",
            "c": "HisHomeDingPan",
            "Day": iso_date(date_key),
            "Date": iso_date(date_key),
            "Index": "0",
        }
    )
    if payload:
        save_json_path(path, payload)
    return (payload, path)


def fetch_money_effect_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"money_effect_hist_30_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)
    if date_key != current_date_key():
        return ({}, path)
    client = get_kpl_client()
    payload = client.get_money_effect_history(30)
    data = payload if isinstance(payload, dict) else {}
    return (data, path)


def fetch_zhangfu_detail(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"zhangfu_detail_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)
    if date_key != current_date_key():
        return ({}, path)
    client = get_kpl_client()
    payload = client.get_zhangfu_detail()
    data = payload if isinstance(payload, dict) else {}
    return (data, path)


def sector_plate_id_map(date_key: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for row in limitup_perf_rows(date_key):
        primary_sector = row["primary_sector"]
        if primary_sector and row["sector_hint"] and primary_sector not in mapping:
            mapping[primary_sector] = row["sector_hint"]
    return mapping


def fetch_sector_pankou_for_day(plate_id: str, date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"sector_pankou_{plate_id}_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload: dict[str, Any] = {}
    if date_key == current_date_key():
        client = get_kpl_client()
        live_payload = client.get_sector_pankou(plate_id)
        if isinstance(live_payload, dict):
            payload = live_payload
    if not payload:
        payload = fetch_raw_kpl_history(
            {
                "a": "GetPanKou",
                "apiv": "w42",
                "c": "ZhiShuL2Data",
                "StockID": plate_id,
                "Day": iso_date(date_key),
            }
        )
    if payload:
        save_json_path(path, payload)
    return (payload, path)


def fetch_morning_bidding_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"morning_bidding_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_history(
        {
            "Order": "1",
            "a": "MorningBiddingList",
            "st": "20",
            "c": "HisHomeDingPan",
            "Index": "0",
            "PidType": "0",
            "Date": iso_date(date_key),
            "apiv": "w41",
            "Type": "4",
        }
    )
    if payload and payload_day_matches(payload, date_key):
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_sector_auction_for_day(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"sector_auction_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_l2(
        {
            "a": "GetBKJJ_W36",
            "c": "StockBidYiDong",
            "apiv": "w41",
            "Day": iso_date(date_key),
        }
    )
    if payload and payload_day_matches(payload, date_key):
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_sector_stock_auction_for_day(plate_id: str, date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"sector_stock_auction_{plate_id}_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_l2(
        {
            "Order": "1",
            "a": "GetBKJJBL",
            "st": "20",
            "IsLB": "0",
            "c": "StockBidYiDong",
            "IsZT": "0",
            "Isst": "1",
            "Index": "0",
            "filter": "1",
            "apiv": "w41",
            "Type": "1",
            "StockID": plate_id,
            "Day": iso_date(date_key),
        }
    )
    if payload and payload_day_matches(payload, date_key):
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_rise_fall_analysis_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"rise_fall_analysis_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_history(
        {
            "a": "RiseFallAnalysis",
            "st": "250",
            "apiv": "w43",
            "c": "HisHomeDingPan",
            "Index": "0",
        }
    )
    rows = payload.get("info", []) if isinstance(payload, dict) else []
    if isinstance(rows, list) and any(isinstance(row, list) and iso_date(date_key) in [str(item) for item in row] for row in rows):
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_sharp_withdrawal_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"sharp_withdrawal_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_history(
        {
            "Order": "0",
            "a": "SharpWithdrawalList",
            "st": "20",
            "apiv": "w37",
            "Type": "5",
            "c": "HisHomeDingPan",
            "Index": "0",
            "Day": date_key,
        }
    )
    if payload and payload_day_matches(payload, date_key):
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_market_capacity_history(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"market_capacity_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    payload = fetch_raw_kpl_history(
        {
            "a": "MarketCapacity",
            "apiv": "w34",
            "Type": "0",
            "c": "HisHomeDingPan",
            "Date": iso_date(date_key),
        }
    )
    info = payload.get("info", {}) if isinstance(payload, dict) else {}
    if isinstance(info, dict) and info:
        save_json_path(path, payload)
        return (payload, path)
    return ({}, path)


def fetch_all_sector_interval(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"all_sector_interval_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)

    attempts = (
        {
            "Order": "1",
            "a": "RealRankingInfo",
            "st": "60",
            "c": "ZhiShuRanking",
            "RStart": "0925",
            "Index": "0",
            "Date": iso_date(date_key),
            "REnd": "1500",
            "apiv": "w41",
            "Type": "1",
            "ZSType": "7",
        },
        {
            "Order": "1",
            "a": "RealRankingInfo",
            "st": "5",
            "c": "ZhiShuRanking",
            "RStart": "0925",
            "Index": "0",
            "Date": iso_date(date_key),
            "REnd": "0930",
            "apiv": "w39",
            "ZSType": "7",
        },
    )
    for params in attempts:
        payload = fetch_raw_kpl_history(params)
        if isinstance(payload.get("list"), list) and payload.get("list"):
            save_json_path(path, payload)
            return (payload, path)
    return ({}, path)


def summarize_money_effect_history(data: dict[str, Any]) -> dict[str, Any]:
    rows = data.get("ZY", []) if isinstance(data, dict) else []
    if not isinstance(rows, list) or not rows:
        return {}

    cgl_series: list[float] = []
    yll_series: list[float] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            cgl_series.append(float(row.get("CGL", 0) or 0))
        except (TypeError, ValueError):
            continue
        try:
            yll_series.append(float(row.get("YLL", 0) or 0))
        except (TypeError, ValueError):
            continue
    if not cgl_series and not yll_series:
        return {}

    latest = rows[0] if isinstance(rows[0], dict) else {}
    recent_count = min(5, len(cgl_series)) if cgl_series else min(5, len(yll_series))
    return {
        "count": len(rows),
        "latest_day": str(latest.get("Day", "")),
        "latest_cgl": cgl_series[0] if cgl_series else None,
        "latest_yll": yll_series[0] if yll_series else None,
        "avg_cgl": round(sum(cgl_series) / len(cgl_series), 2) if cgl_series else None,
        "avg_yll": round(sum(yll_series) / len(yll_series), 2) if yll_series else None,
        "avg_cgl_5": round(sum(cgl_series[:recent_count]) / recent_count, 2) if cgl_series else None,
        "avg_yll_5": round(sum(yll_series[:recent_count]) / recent_count, 2) if yll_series else None,
    }


def summarize_zhangfu_detail(data: dict[str, Any]) -> dict[str, Any]:
    info = data.get("info", {}) if isinstance(data, dict) else {}
    if not isinstance(info, dict) or not info:
        return {}

    def int_value(key: str) -> int:
        try:
            return int(info.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    gain_5_plus = sum(int_value(key) for key in ("5", "6", "7", "8", "9", "10"))
    loss_5_plus = sum(int_value(key) for key in ("-5", "-6", "-7", "-8", "-9", "-10"))
    return {
        "sign": str(info.get("sign", "")),
        "real_limit_up": int_value("SJZT"),
        "real_limit_down": int_value("SJDT"),
        "limit_up_total": int_value("ZT"),
        "up_5_plus": gain_5_plus,
        "down_5_plus": loss_5_plus,
        "up_1_to_4": sum(int_value(key) for key in ("1", "2", "3", "4")),
        "down_1_to_4": sum(int_value(key) for key in ("-1", "-2", "-3", "-4")),
    }


def build_sector_pankou_snapshot(name: str, plate_id: str, payload: dict[str, Any]) -> SectorPankouSnapshot | None:
    pankou = payload.get("pankou", [])
    if not isinstance(pankou, list) or len(pankou) < 11:
        return None
    return {
        "name": name,
        "plate_id": plate_id,
        "turnover_pct": float(pankou[1]),
        "pe": float(pankou[2]),
        "main_buy": float(pankou[3]),
        "main_sell": abs(float(pankou[4])),
        "main_net": float(pankou[5]),
        "up_count": int(pankou[6]),
        "down_count": int(pankou[7]),
        "flat_count": int(pankou[8]),
        "circulating_value": float(pankou[9]),
        "total_value": float(pankou[10]),
    }


def float_at(row: list[Any], index: int) -> float:
    if index >= len(row):
        return 0.0
    try:
        return float(row[index] or 0.0)
    except (TypeError, ValueError):
        return 0.0


def text_at(row: list[Any], index: int) -> str:
    if index >= len(row):
        return ""
    return str(row[index])


def build_morning_bidding_rows(payload: dict[str, Any], limit: int) -> list[MorningBiddingRow]:
    raw_rows = payload.get("info", [])
    if not isinstance(raw_rows, list):
        raw_rows = payload.get("List", [])
    if not isinstance(raw_rows, list):
        raw_rows = payload.get("list", [])
    if not isinstance(raw_rows, list):
        return []

    rows: list[MorningBiddingRow] = []
    for raw_row in raw_rows[:limit]:
        if not isinstance(raw_row, list) or len(raw_row) < 12:
            continue
        rows.append(
            {
                "code": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "auction_pct": float_at(raw_row, 3),
                "limit_buy_amount": float_at(raw_row, 4),
                "auction_net": float_at(raw_row, 6),
                "auction_turnover_pct": float_at(raw_row, 7),
                "auction_amount": float_at(raw_row, 8),
                "concepts": text_at(raw_row, 11),
                "board_text": text_at(raw_row, 16),
            }
        )
    return rows


def build_sector_stock_auction_rows(payload: dict[str, Any], limit: int) -> list[MorningBiddingRow]:
    raw_rows = payload.get("List", [])
    if not isinstance(raw_rows, list):
        return []

    rows: list[MorningBiddingRow] = []
    for raw_row in raw_rows[:limit]:
        if not isinstance(raw_row, list) or len(raw_row) < 11:
            continue
        rows.append(
            {
                "code": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "auction_pct": float_at(raw_row, 3),
                "limit_buy_amount": float_at(raw_row, 5),
                "auction_net": float_at(raw_row, 7),
                "auction_turnover_pct": float_at(raw_row, 8),
                "auction_amount": 0.0,
                "concepts": text_at(raw_row, 10),
                "board_text": text_at(raw_row, 13),
            }
        )
    return rows


def build_sector_auction_rows(payload: dict[str, Any]) -> list[SectorAuctionRow]:
    raw_rows = payload.get("List1", [])
    if not isinstance(raw_rows, list):
        return []

    rows: list[SectorAuctionRow] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) < 6:
            continue
        rows.append(
            {
                "plate_id": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "auction_pct": float_at(raw_row, 2),
                "amount": float_at(raw_row, 3),
                "net_amount": float_at(raw_row, 5),
            }
        )
    return rows


def summarize_rise_fall_analysis(data: dict[str, Any], date_key: str) -> RiseFallAnalysisSummary:
    rows = data.get("info", []) if isinstance(data, dict) else []
    if not isinstance(rows, list):
        return {"row": [], "row_count": 0, "target_date_present": False}
    target_date = iso_date(date_key)
    for row in rows:
        if isinstance(row, list) and target_date in [str(item) for item in row]:
            return {"row": row, "row_count": len(rows), "target_date_present": True}
    return {"row": [], "row_count": len(rows), "target_date_present": False}


def build_sharp_withdrawal_rows(payload: dict[str, Any]) -> list[SharpWithdrawalRow]:
    raw_rows = payload.get("info", []) if isinstance(payload, dict) else []
    if not isinstance(raw_rows, list):
        return []

    rows: list[SharpWithdrawalRow] = []
    for raw_row in raw_rows[:10]:
        if not isinstance(raw_row, list) or len(raw_row) < 7:
            continue
        rows.append(
            {
                "code": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "high_pct": float_at(raw_row, 4),
                "retreat_pct": float_at(raw_row, 5),
                "close_pct": float_at(raw_row, 6),
            }
        )
    return rows


def summarize_market_capacity(payload: dict[str, Any]) -> MarketCapacitySummary:
    info = payload.get("info", {}) if isinstance(payload, dict) else {}
    if not isinstance(info, dict):
        info = {}
    return {
        "yclnstr": str(info.get("yclnstr", "")),
        "last": str(info.get("last", "")),
        "s_zrcs": str(info.get("s_zrcs", "")),
        "s_zrtj": str(info.get("s_zrtj", "")),
    }


def build_kpl_supplement(context: ReportContext) -> KPLSupplement:
    warnings: list[str] = []
    disk_review, disk_review_path = fetch_disk_review_history(context.date_key)
    money_hist, money_hist_path = fetch_money_effect_history(context.date_key)
    zhangfu, zhangfu_path = fetch_zhangfu_detail(context.date_key)
    all_sector_interval, all_sector_interval_path = fetch_all_sector_interval(context.date_key)
    morning_bidding, morning_bidding_path = fetch_morning_bidding_history(context.date_key)
    sector_auction, sector_auction_path = fetch_sector_auction_for_day(context.date_key)
    rise_fall, rise_fall_path = fetch_rise_fall_analysis_history(context.date_key)
    sharp_withdrawal, sharp_withdrawal_path = fetch_sharp_withdrawal_history(context.date_key)
    market_capacity, market_capacity_path = fetch_market_capacity_history(context.date_key)

    sector_paths: list[str] = []
    sector_snapshots: list[SectorPankouSnapshot] = []
    sector_stock_auction: list[SectorStockAuctionSnapshot] = []
    plate_map = sector_plate_id_map(context.date_key)
    for row in top_sectors(context.post_review)[:3]:
        name = str(row.get("name", ""))
        plate_id = plate_map.get(name, "")
        if not name or not plate_id:
            continue
        payload, path = fetch_sector_pankou_for_day(plate_id, context.date_key)
        sector_paths.append(str(path))
        snapshot = build_sector_pankou_snapshot(name, plate_id, payload)
        if snapshot is not None:
            sector_snapshots.append(snapshot)
        auction_payload, auction_path = fetch_sector_stock_auction_for_day(plate_id, context.date_key)
        auction_rows = build_sector_stock_auction_rows(auction_payload, 5)
        if auction_rows:
            sector_stock_auction.append(
                {
                    "name": name,
                    "plate_id": plate_id,
                    "rows": auction_rows,
                    "path": str(auction_path),
                }
            )

    if not disk_review:
        warnings.append("KPL DiskReview 盘后总结接口未返回有效载荷，市场强弱只能回退到新闻收评与 post_review。")
    if not all_sector_interval:
        warnings.append("KPL all_sector_interval 区间榜当前未稳定返回，因此主线强弱仍以收盘口径为主。")
    if not morning_bidding:
        warnings.append("KPL MorningBiddingList 历史竞价榜未返回有效载荷，关键样本缺少集合竞价层证据。")
    if not sector_auction:
        warnings.append("KPL GetBKJJ_W36 板块竞价扩散未返回日期匹配载荷，因此竞价扩散只保留个股榜或收盘口径。")
    if not rise_fall:
        warnings.append("KPL RiseFallAnalysis 未找到目标日期行，连板/涨跌分析序列不进入当日结论。")
    if not sharp_withdrawal:
        warnings.append("KPL SharpWithdrawalList 未返回目标日期载荷，冲高回落风险样本暂缺。")
    if not market_capacity:
        warnings.append("KPL MarketCapacity 未返回有效载荷，容量侧补充维持原成交额口径。")
    if top_sectors(context.post_review) and not sector_snapshots:
        warnings.append("KPL sector_pankou 未能补齐主线盘口详情，持续性判断缺少板块级换手与主买卖证据。")

    return {
        "disk_review": disk_review,
        "disk_review_path": str(disk_review_path),
        "money_effect_hist": summarize_money_effect_history(money_hist),
        "money_effect_hist_path": str(money_hist_path),
        "zhangfu_detail": summarize_zhangfu_detail(zhangfu),
        "zhangfu_detail_path": str(zhangfu_path),
        "sector_pankou": sector_snapshots,
        "sector_pankou_paths": sector_paths,
        "all_sector_interval": all_sector_interval,
        "all_sector_interval_path": str(all_sector_interval_path),
        "morning_bidding": build_morning_bidding_rows(morning_bidding, 10),
        "morning_bidding_path": str(morning_bidding_path),
        "sector_auction": build_sector_auction_rows(sector_auction),
        "sector_auction_path": str(sector_auction_path),
        "sector_stock_auction": sector_stock_auction,
        "rise_fall_analysis": summarize_rise_fall_analysis(rise_fall, context.date_key),
        "rise_fall_analysis_path": str(rise_fall_path),
        "sharp_withdrawal": build_sharp_withdrawal_rows(sharp_withdrawal),
        "sharp_withdrawal_path": str(sharp_withdrawal_path),
        "market_capacity": summarize_market_capacity(market_capacity),
        "market_capacity_path": str(market_capacity_path),
        "warnings": warnings,
    }


def theme_bridge_profile(strongest_sector: str) -> dict[str, Any]:
    for keyword, profile in THEME_BRIDGE_PROFILES.items():
        if keyword in strongest_sector:
            return profile
    return {
        "preferred_sectors": tuple(),
        "bridge_keywords": (strongest_sector,),
        "sector_weights": {},
    }


def board_text_score(board_text: str) -> int:
    if not board_text:
        return 0
    lianban_match = re.search(r"(\d+)连板", board_text)
    if lianban_match:
        return int(lianban_match.group(1))
    ladder_match = re.search(r"(\d+)天(\d+)板", board_text)
    if ladder_match:
        return int(ladder_match.group(2))
    if "首板" in board_text:
        return 1
    numbers = [int(value) for value in re.findall(r"(\d+)", board_text)]
    return numbers[-1] if numbers and "板" in board_text else 0


def bridge_keyword_hits(concepts: str, bridge_keywords: Sequence[str]) -> int:
    return sum(1 for keyword in bridge_keywords if keyword and keyword in concepts)


def continuation_sample_from_bridge(context: ReportContext, used_names: set[str]) -> dict[str, str] | None:
    sector_rows = top_sectors(context.post_review)
    if not sector_rows:
        return None

    strongest_sector = str(sector_rows[0].get("name", ""))
    sector_count_map = {str(row.get("name", "")): int(row.get("count", 0)) for row in sector_rows}
    profile = theme_bridge_profile(strongest_sector)
    preferred_sectors = tuple(str(item) for item in profile.get("preferred_sectors", ()))
    bridge_keywords = tuple(str(item) for item in profile.get("bridge_keywords", ()))
    sector_weights = {
        str(key): int(value) for key, value in dict(profile.get("sector_weights", {})).items()
    }

    rows = limitup_perf_rows(context.date_key)
    candidates: list[tuple[float, LimitupPerfRow]] = []
    for row in rows:
        name = row["name"]
        primary_sector = row["primary_sector"]
        if name in used_names or primary_sector == strongest_sector:
            continue
        hits = bridge_keyword_hits(row["concepts"], bridge_keywords)
        if primary_sector not in preferred_sectors and hits == 0:
            continue
        sector_count = float(sector_count_map.get(primary_sector, 0))
        bridge_score = float(hits * 18)
        board_score = float(board_text_score(row["board_text"]) * 4)
        sector_score = float(sector_weights.get(primary_sector, 8 if hits > 0 else 0))
        turnover_score = row["turnover_rate"] * 0.1
        total_score = bridge_score + board_score + sector_score + sector_count * 0.5 + turnover_score
        candidates.append((total_score, row))

    if not candidates:
        return None

    _, chosen = max(
        candidates,
        key=lambda item: (
            item[0],
            bridge_keyword_hits(item[1]["concepts"], bridge_keywords),
            board_text_score(item[1]["board_text"]),
            item[1]["turnover_rate"],
        ),
    )
    chosen_sector = chosen["primary_sector"]
    chosen_sector_count = sector_count_map.get(chosen_sector, 0)
    bridge_summary = "、".join([keyword for keyword in bridge_keywords if keyword in chosen["concepts"]][:3]) or chosen["concepts"]
    board_text = chosen["board_text"] or "无显式连板标签"
    return {
        "name": chosen["name"],
        "role": "持续性观察样本",
        "trigger": (
            f"它来自 `{chosen_sector}`，但概念同时踩中 `{bridge_summary}` 这条承接链，"
            f"比单纯按主线排名更适合观察 `{strongest_sector}` 分歧后的资金接力。"
        ),
        "intraday": (
            f"当前 `limitup_perf` 显示该股当日涨幅 {chosen['pct_chg']:+.2f}% 、"
            f"换手 {chosen['turnover_rate']:.2f}% 、板型 `{board_text}`；"
            f"所在承接方向 `{chosen_sector}` 收盘涨停家数 {chosen_sector_count} 只。"
        ),
        "close": (
            f"若明日 `{strongest_sector}` 龙头分歧时它仍能稳住，说明承接从主线向 `{chosen_sector}` 扩散仍在继续；"
            "若它先掉队，资金承接大概率只是日内补涨。"
        ),
    }


def money_effect(post_review: LoadedArtifact) -> dict[str, Any]:
    data = read_dict(post_review)
    raw = data.get("money_effect", {})
    return raw if isinstance(raw, dict) else {}


def volume_info(post_review: LoadedArtifact) -> dict[str, Any]:
    data = read_dict(post_review)
    raw = data.get("volume", {})
    return raw if isinstance(raw, dict) else {}


def segment_rows(rows: list[dict[str, Any]], start_time: str, end_time: str) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for row in rows:
        time_text = str(row.get("time", ""))[11:16]
        if start_time <= time_text <= end_time:
            selected.append(row)
    return selected


def format_amount(amount_value: float) -> str:
    sign = "-" if amount_value < 0 else ""
    abs_value = abs(amount_value)
    if abs_value >= 100000000:
        return f"{sign}{abs_value / 100000000:.2f}亿"
    if abs_value >= 10000:
        return f"{sign}{abs_value / 10000:.2f}万"
    return f"{amount_value:.0f}"


def interpret_segment(return_pct: float, market_delta_pct: float) -> str:
    if return_pct >= 0.3 and market_delta_pct >= -5:
        return "主动进攻"
    if return_pct <= -0.3 and market_delta_pct <= -8:
        return "承压回落"
    if abs(return_pct) < 0.2 and market_delta_pct <= -5:
        return "缩量拉锯"
    if return_pct > 0 and market_delta_pct < 0:
        return "缩量修复"
    return "分歧换手"


def nearest_market_delta(trends: list[list[Any]], target_time: str) -> float:
    chosen_delta = 0.0
    smallest_gap = 10**9
    for row in trends:
        if len(row) < 5:
            continue
        time_text = str(row[0])
        try:
            hh = int(time_text[:2])
            mm = int(time_text[3:5])
            target_hh = int(target_time[:2])
            target_mm = int(target_time[3:5])
            gap = abs((hh * 60 + mm) - (target_hh * 60 + target_mm))
            if gap < smallest_gap:
                smallest_gap = gap
                chosen_delta = float(str(row[4]))
        except ValueError:
            continue
    return chosen_delta


def build_minute_segments(tushare_port: LoadedArtifact, post_review: LoadedArtifact) -> tuple[str, list[MinuteSegment]]:
    data = read_dict(tushare_port)
    rows = data.get("daily_bars", [])
    if not isinstance(rows, list):
        return ("", [])
    normalized = [row for row in rows if isinstance(row, dict) and "ts_code" in row]
    if not normalized:
        return ("", [])

    code_counts: dict[str, int] = {}
    for row in normalized:
        code = str(row.get("ts_code", ""))
        code_counts[code] = code_counts.get(code, 0) + 1
    proxy_code = max(code_counts.items(), key=lambda item: item[1])[0]
    proxy_rows = [row for row in normalized if str(row.get("ts_code", "")) == proxy_code]
    volume_trends = volume_info(post_review).get("trends", [])
    market_trends = volume_trends if isinstance(volume_trends, list) else []

    segments: list[MinuteSegment] = []
    for label, start_time, end_time, market_time in (
        ("早盘", "09:30", "10:30", "10:30"),
        ("午后", "13:00", "14:00", "14:00"),
        ("尾盘", "14:30", "15:00", "15:00"),
    ):
        selected = segment_rows(proxy_rows, start_time, end_time)
        if not selected:
            continue
        start_open = float(selected[0].get("open", 0.0))
        end_close = float(selected[-1].get("close", 0.0))
        return_pct = ((end_close - start_open) / start_open * 100.0) if start_open else 0.0
        amount_total = sum(float(row.get("amount", 0.0)) for row in selected)
        market_delta_pct = nearest_market_delta(market_trends, market_time)
        interpretation = interpret_segment(return_pct, market_delta_pct)
        segments.append(
            {
                "label": label,
                "start_time": start_time,
                "end_time": end_time,
                "return_pct": f"{return_pct:+.2f}%",
                "amount_total": format_amount(amount_total),
                "interpretation": interpretation,
            }
        )

    return (proxy_code, segments)


def build_market_summary_lines(
    close_summary: CloseSummary,
    context: ReportContext,
    supplement: KPLSupplement,
    warning_messages: list[str],
) -> list[str]:
    state = read_dict(context.yoga_state).get("regime", {})
    state_type = str(state.get("type", "UNKNOWN"))
    state_score = str(state.get("score", "未知"))
    emotion = read_dict(context.emotion_phase)
    emotion_phase = str(emotion.get("emotion_phase", "未知"))
    profit_pct = money_effect(context.post_review).get("profit_pct", "未知")
    sector_rows = top_sectors(context.post_review)
    top_names = [str(row.get("name", "")) for row in sector_rows[:3] if row.get("name")]

    first_line = (
        f"{iso_date(context.date_key)} 的市场强度偏强，沪指 {close_summary['sh_pct']}、深成指 {close_summary['sz_pct']}、"
        f"创业板指 {close_summary['cy_pct']}，成交额 {close_summary['turnover']}。"
    )
    second_line = (
        f"热点集中在 {', '.join(top_names) if top_names else '主线未识别'}，情绪阶段为 {emotion_phase}，"
        f"系统体制判定 {state_type}({state_score}分)，赚钱效应 {profit_pct}% 。"
    )
    disk_review = supplement.get("disk_review", {}).get("info", {})
    if isinstance(disk_review, dict) and disk_review.get("strong"):
        second_line = (
            second_line.rstrip("。")
            + f"，KPL 盘后综合强度 {disk_review.get('strong')}/100，结论 `{disk_review.get('sign', '未知')}`。"
        )
    if warning_messages:
        third_line = f"需要保留一层谨慎：{warning_messages[0].rstrip('。')}。"
    else:
        third_line = "数据港没有发现会直接推翻盘后结论的硬性缺口。"
    return [first_line, second_line, third_line]


def build_data_health_lines(context: ReportContext, supplement: KPLSupplement) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    summary_rows: list[str] = []
    data_port_summary = read_dict(context.data_port_summary)
    tushare_summary = read_dict(context.tushare_port).get("rt_min_daily_summary", {})
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})

    tushare_ready = bool(read_dict(context.tushare_port).get("summary", {}).get("read_only_port_ready", False))
    tushare_freshness = str(tushare_summary.get("freshness_class", "unknown"))
    latest_time = str(tushare_summary.get("latest_time", ""))
    summary_rows.append(
        f"Tushare minute：`{'ready' if tushare_ready else 'not_ready'}`，freshness=`{tushare_freshness}`，latest=`{latest_time or '未知'}`。"
    )

    kpl_live_ready = bool(kpl_summary.get("read_only_port_ready_live", False))
    kpl_closed_ready = bool(kpl_summary.get("read_only_port_ready_same_day_closed", False))
    kpl_payload_ready = bool(kpl_summary.get("endpoint_payload_ready", False))
    kpl_success_ratio = kpl_summary.get("success_ratio_today", "未知")
    summary_rows.append(
        "KPL HTTP："
        f"live_ready=`{kpl_live_ready}`，same_day_closed_ready=`{kpl_closed_ready}`，"
        f"payload_ready=`{kpl_payload_ready}`，success_ratio_today=`{kpl_success_ratio}`。"
    )

    socket_status = str(data_port_summary.get("summary", {}).get("socket_route_status", "paused"))
    summary_rows.append(f"Socket shadow：status=`{socket_status}`，仅作审计展示，不进入次日主判断链。")
    summary_rows.append(
        f"KPL 盘后补强：DiskReview path=`{supplement['disk_review_path']}`；"
        f"sector_pankou 样本数=`{len(supplement['sector_pankou'])}`；"
        f"morning_bidding 样本数=`{len(supplement['morning_bidding'])}`；"
        f"sector_auction_ready=`{bool(supplement['sector_auction'])}`；"
        f"rise_fall_ready=`{bool(supplement['rise_fall_analysis']['target_date_present'])}`；"
        f"sharp_withdrawal 样本数=`{len(supplement['sharp_withdrawal'])}`；"
        f"market_capacity_ready=`{bool(supplement['market_capacity']['yclnstr'])}`；"
        f"all_sector_interval_ready=`{bool(supplement['all_sector_interval'])}`。"
    )

    if not kpl_live_ready and kpl_closed_ready:
        warnings.append("KPL HTTP 当天盘中 live 就绪不足，但盘后 same-day-closed 证据完整，因此盘后复盘可信、盘中归因需保留。")
    if not tushare_ready:
        warnings.append("Tushare minute 未达到 ready 状态，分钟结构结论需要降低置信度。")
    if not kpl_payload_ready:
        warnings.append("KPL HTTP 连 payload 都不稳定，主线和持续性判断要显式降级。")
    warnings.extend(supplement.get("warnings", []))

    return (summary_rows, warnings)


def build_sector_groups(close_summary: CloseSummary, context: ReportContext) -> dict[str, list[str]]:
    sector_rows = top_sectors(context.post_review)
    strongest = [f"{row.get('name')}({row.get('count')}只)" for row in sector_rows[:1]]
    secondary = [f"{row.get('name')}({row.get('count')}只)" for row in sector_rows[1:3]]
    rotation = [f"{row.get('name')}({row.get('count')}只)" for row in sector_rows[3:6]]
    fading = close_summary["lagging_sectors"][:4]
    return {
        "strongest": strongest,
        "secondary": secondary,
        "rotation": rotation,
        "fading": fading,
    }


def continuation_candidates(context: ReportContext, supplement: KPLSupplement) -> list[dict[str, str]]:
    sector_rows = top_sectors(context.post_review)
    emotion = read_dict(context.emotion_phase)
    money = money_effect(context.post_review)
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    candidates: list[dict[str, str]] = []
    for row in sector_rows[:3]:
        name = str(row.get("name", ""))
        count = int(row.get("count", 0))
        reasons: list[str] = [f"当日涨停家数 {count} 只"]
        if "算力" in name or "芯片" in name or "通信" in name:
            reasons.append("与硬科技主线共振")
        if "电力" in name or "电网" in name or "电源" in name:
            reasons.append("算电协同/电力扩散仍在加强")
        risk = "若次日高开后炸板增多，持续性会明显减弱"
        anchor = "观察竞价后 30 分钟同题材是否继续扩板"
        if str(emotion.get("emotion_phase", "")) == "回暖" and float(money.get("profit_pct", 0.0)) >= 60:
            reasons.append("情绪回暖且赚钱效应不差")
        sector_pankou = sector_pankou_by_name.get(name)
        if sector_pankou is not None:
            reasons.append(f"板块换手 {sector_pankou['turnover_pct']:.2f}%")
            if sector_pankou["main_net"] > 0:
                reasons.append(f"主买净额 {format_amount(sector_pankou['main_net'])}")
            if sector_pankou["up_count"] > sector_pankou["down_count"]:
                reasons.append(
                    f"板块上涨家数 {sector_pankou['up_count']} > 下跌家数 {sector_pankou['down_count']}"
                )
            else:
                risk = "若板块上涨家数优势不足或主买净额翻负，持续性更容易弱化"
            anchor = "观察次日板块主买净额与上涨家数优势能否继续维持"
        candidates.append(
            {
                "name": name,
                "reason": "；".join(reasons),
                "risk": risk,
                "anchor": anchor,
            }
        )
    return candidates


def normalized_signal_rows(signal_tracking: LoadedArtifact) -> list[dict[str, Any]]:
    rows = read_dict(signal_tracking).get("signals", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("tracking"), dict)]


def signal_action_text(signal: dict[str, Any]) -> str:
    action = str(signal.get("action", "") or signal.get("raw_action", "")).upper()
    if not action or action == "UNKNOWN":
        return "UNKNOWN"
    return action


def signal_metric(signal: dict[str, Any], key: str) -> float:
    return float(signal.get("tracking", {}).get(key, 0.0))


def pick_signal_candidate(signal_tracking: LoadedArtifact, bucket: str) -> dict[str, Any] | None:
    rows = normalized_signal_rows(signal_tracking)
    if not rows:
        return None

    if bucket == "success":
        candidates = [
            row
            for row in rows
            if ("达标" in str(row.get("tracking_note", "")) or str(row.get("tracking_status", "")) == "RAW_WIN")
            and signal_metric(row, "net_gain_t1_t2_pct") > 0
            and "REJECT" not in str(row.get("tracking_status", ""))
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda row: (
                signal_metric(row, "max_gain_t1_t2_pct"),
                -abs(signal_metric(row, "mae_t1_t2_pct")),
            ),
        )

    if bucket == "failure":
        candidates = [
            row
            for row in rows
            if ("未达标" in str(row.get("tracking_note", "")) or str(row.get("tracking_status", "")) == "RAW_LOSS")
            and signal_metric(row, "net_gain_t1_t2_pct") < 0
            and "拒绝正确" not in str(row.get("tracking_note", ""))
            and "谨慎正确" not in str(row.get("tracking_note", ""))
            and "REJECT" not in str(row.get("tracking_status", ""))
        ]
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda row: (
                signal_metric(row, "net_gain_t1_t2_pct"),
                signal_metric(row, "mae_t1_t2_pct"),
            ),
        )

    if bucket == "missed":
        candidates = [
            row
            for row in rows
            if "错过机会" in str(row.get("tracking_note", ""))
            or "WRONG_REJECT" in str(row.get("tracking_status", ""))
            or "REJECT后大涨" in str(row.get("tracking_note", ""))
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda row: (
                signal_metric(row, "max_gain_t1_t2_pct"),
                signal_metric(row, "net_gain_t1_t2_pct"),
            ),
        )

    return None


def find_auction_row_by_name(supplement: KPLSupplement, name: str) -> MorningBiddingRow | None:
    for row in supplement.get("morning_bidding", []):
        if row["name"] == name:
            return row
    for snapshot in supplement.get("sector_stock_auction", []):
        for row in snapshot["rows"]:
            if row["name"] == name:
                return row
    return None


def auction_evidence_text(row: MorningBiddingRow | None) -> str:
    if row is None:
        return "当前没有日期匹配的 KPL 竞价明细，只能用收盘生态替代竞价归因。"
    board_text = f"，板型 `{row['board_text']}`" if row["board_text"] else ""
    return (
        f"KPL 竞价明细显示竞价涨幅 {row['auction_pct']:+.2f}% 、"
        f"竞价净额 {format_amount(row['auction_net'])} 、竞价换手 {row['auction_turnover_pct']:.2f}%{board_text}。"
    )


def build_key_samples(context: ReportContext, supplement: KPLSupplement) -> list[dict[str, str]]:
    samples: list[dict[str, str]] = []
    sector_rows = top_sectors(context.post_review)
    used_names: set[str] = set()

    if sector_rows:
        first = sector_rows[0]
        strongest_name = representative_stock_name(first)
        auction_row = find_auction_row_by_name(supplement, strongest_name)
        samples.append(
            {
                "name": strongest_name,
                "role": "市场最强锚样本",
                "trigger": f"所在主线 `{first.get('name')}` 当日聚集 {first.get('count')} 只涨停，是最强收盘生态。",
                "intraday": auction_evidence_text(auction_row),
                "close": "收盘仍属于最强主线，适合作为次日最先观察的反馈锚。",
            }
        )
        used_names.add(strongest_name)

    continuation_sample = continuation_sample_from_bridge(context, used_names)
    if continuation_sample is not None:
        auction_row = find_auction_row_by_name(supplement, str(continuation_sample["name"]))
        if auction_row is not None:
            continuation_sample["intraday"] = continuation_sample["intraday"] + " " + auction_evidence_text(auction_row)
        samples.append(continuation_sample)
        used_names.add(str(continuation_sample["name"]))
    else:
        continuation_sector = None
        if len(sector_rows) > 2:
            continuation_sector = sector_rows[2]
        elif len(sector_rows) > 1:
            continuation_sector = sector_rows[1]
        if continuation_sector is not None:
            second_name = representative_stock_name(continuation_sector)
            samples.append(
                {
                    "name": second_name,
                    "role": "持续性观察样本",
                    "trigger": (
                        f"所在主线 `{continuation_sector.get('name')}` 收盘仍有 {continuation_sector.get('count')} 只涨停，"
                        "更适合拿来判断次日扩散是否继续。"
                    ),
                    "intraday": "它不是绝对龙头，但更能反映资金是否愿意从最强线向外扩散。",
                    "close": "若次日龙头分歧而它仍有承接，这条线的持续性会更高；若它先掉队，说明扩散强度不足。",
                }
            )
            used_names.add(second_name)

    success_signal = pick_signal_candidate(context.signal_tracking, "success")
    failure_signal = pick_signal_candidate(context.signal_tracking, "failure")
    missed_signal = pick_signal_candidate(context.signal_tracking, "missed")

    if success_signal and str(success_signal.get("name", "")) not in used_names:
        tracking = success_signal.get("tracking", {})
        samples.append(
            {
                "name": str(success_signal.get("name", success_signal.get("ts_code", "未知样本"))),
                "role": "历史跟踪成功样本",
                "trigger": (
                    f"来源 `{success_signal.get('strategy_source', 'unknown')}`，"
                    f"动作 `{signal_action_text(success_signal)}`；"
                    f"{str(success_signal.get('catalyst') or success_signal.get('title') or '触发逻辑未记录')[:90]}"
                ),
                "intraday": (
                    f"T+1/T+2 最大增益 {float(tracking.get('max_gain_t1_t2_pct', 0.0)):+.2f}% ，"
                    f"最大回撤 {float(tracking.get('mae_t1_t2_pct', 0.0)):+.2f}% 。"
                ),
                "close": str(success_signal.get("tracking_note", "跟踪样本表现较好")),
            }
        )
        used_names.add(str(success_signal.get("name", "")))

    if failure_signal and str(failure_signal.get("name", "")) not in used_names:
        tracking = failure_signal.get("tracking", {})
        samples.append(
            {
                "name": str(failure_signal.get("name", failure_signal.get("ts_code", "未知样本"))),
                "role": "历史跟踪失败样本",
                "trigger": (
                    f"来源 `{failure_signal.get('strategy_source', 'unknown')}`，"
                    f"动作 `{signal_action_text(failure_signal)}`；"
                    f"{str(failure_signal.get('catalyst') or failure_signal.get('title') or '触发逻辑未记录')[:90]}"
                ),
                "intraday": (
                    f"T+1/T+2 净收益 {float(tracking.get('net_gain_t1_t2_pct', 0.0)):+.2f}% ，"
                    f"最大回撤 {float(tracking.get('mae_t1_t2_pct', 0.0)):+.2f}% 。"
                ),
                "close": str(failure_signal.get("tracking_note", "跟踪样本失败")),
            }
        )
        used_names.add(str(failure_signal.get("name", "")))

    if missed_signal and str(missed_signal.get("name", "")) not in used_names:
        tracking = missed_signal.get("tracking", {})
        samples.append(
            {
                "name": str(missed_signal.get("name", missed_signal.get("ts_code", "未知样本"))),
                "role": "最值得跟踪样本",
                "trigger": (
                    f"来源 `{missed_signal.get('strategy_source', 'unknown')}`，"
                    f"状态 `{missed_signal.get('tracking_status', 'unknown')}`；"
                    f"{str(missed_signal.get('catalyst') or missed_signal.get('title') or '触发逻辑未记录')[:90]}"
                ),
                "intraday": (
                    f"这是一次典型“错过机会”样本，T+1/T+2 最大增益 {float(tracking.get('max_gain_t1_t2_pct', 0.0)):+.2f}% ，"
                    f"最大回撤 {float(tracking.get('mae_t1_t2_pct', 0.0)):+.2f}% 。"
                ),
                "close": str(missed_signal.get("tracking_note", "建议继续跟踪这类误判样本")),
            }
        )
    return samples[:5]


def build_scenarios(close_summary: CloseSummary, context: ReportContext, warnings: list[str]) -> list[dict[str, str]]:
    sector_rows = top_sectors(context.post_review)
    main_sector = str(sector_rows[0].get("name", "主线")) if sector_rows else "主线"
    second_sector = str(sector_rows[1].get("name", "次主线")) if len(sector_rows) > 1 else "次主线"
    third_sector = str(sector_rows[2].get("name", "补涨线")) if len(sector_rows) > 2 else "补涨线"
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})

    main_scenario = {
        "label": "主情景",
        "description": f"主线继续围绕 `{main_sector}` 与 `{second_sector}` 演绎，市场更像高位强势轮动而不是全面退潮。",
        "trigger": "竞价后 30 分钟内最强主线仍能扩板，且成交额维持在高位，没有明显炸板潮。",
        "benefit": f"{main_sector}、{second_sector}、{third_sector}",
        "risk": "猪肉、白酒等逆主线防御方向，或高位纯情绪补涨股",
    }
    strong_scenario = {
        "label": "强情景",
        "description": f"如果创业板强势延续，资金可能继续朝 `{main_sector}` 的容量中军与 `{second_sector}` 的补涨端集中。",
        "trigger": "创业板继续走强，连板晋级率不低于前一日，且核心容量股高开后不被快速兑现。",
        "benefit": f"{main_sector} 中军、{second_sector} 龙头、算电协同扩散链",
        "risk": "低位无辨识度跟风、纯消息套利票",
    }
    weak_risk_text = (
        "如果 `KPL HTTP` live 证据继续不足，盘中归因会更模糊；一旦早盘出现高开低走和连板反馈转弱，"
        "更可能演化成强分歧日。"
    )
    if not bool(kpl_summary.get("read_only_port_ready_live", False)):
        weak_risk_text = weak_risk_text + " 当前就已经存在 live-ready 缺口。"
    if warnings:
        weak_risk_text = weak_risk_text + f" {warnings[0]}"
    weak_scenario = {
        "label": "弱情景",
        "description": "指数强、题材弱，或者主线冲高后快速分歧，赚钱效应重新向少数核心票集中。",
        "trigger": "早盘 30 分钟内最强主线扩板失败，炸板率明显抬升，成交额不再放大。",
        "benefit": "高辨识度核心龙头，少数有业绩或政策支撑的容量票",
        "risk": weak_risk_text,
    }
    return [main_scenario, strong_scenario, weak_scenario]


def build_watchlist(context: ReportContext, close_summary: CloseSummary, supplement: KPLSupplement) -> list[str]:
    sector_rows = top_sectors(context.post_review)
    watch_items: list[str] = []
    if sector_rows:
        first = sector_rows[0]
        watch_items.append(f"最强主线 `{first.get('name')}` 开盘 30 分钟是否还能继续扩板，至少关注是否保住前一日板块热度。")
    if len(sector_rows) > 1:
        second = sector_rows[1]
        watch_items.append(f"次强主线 `{second.get('name')}` 能否在龙头分歧时承接住资金，决定持续性是轮动还是退潮。")
    if supplement.get("sector_auction"):
        auction_names = [row["name"] for row in supplement["sector_auction"][:3]]
        watch_items.append(f"KPL 板块竞价榜前排 `{', '.join(auction_names)}` 是否向收盘主线扩散，而不是形成竞价与收盘两张皮。")
    elif supplement.get("morning_bidding"):
        watch_items.append("KPL 历史竞价强势股次日是否仍有承接；如果竞价强而收盘主线不跟，按分歧处理。")
    if supplement.get("sharp_withdrawal"):
        names = [row["name"] for row in supplement["sharp_withdrawal"][:3]]
        watch_items.append(f"KPL 冲高回落样本 `{', '.join(names)}` 是否扩散到同题材；若扩散，次日按风险优先观察。")
    watch_items.append(f"两市成交额是否仍能维持高位，参考前一日收盘 {close_summary['turnover']}。")
    watch_items.append("创业板强势是否继续外溢到容量票，而不是只剩少数高辨识度个股独舞。")
    watch_items.append("KPL HTTP 次日 live-ready 是否恢复；如果仍不足，盘中判断继续按保守模式处理。")
    watch_items.append("Tushare minute 次日早盘是否按时刷新；若分钟端掉线，分时结构观察只能退回到成交额曲线。")
    return watch_items[:6]


def evidence_index(context: ReportContext, supplement: KPLSupplement) -> list[ArtifactReference]:
    artifacts = [
        context.evening_report,
        context.post_review,
        context.data_port_summary,
        context.tushare_port,
        context.kpl_http_port,
        context.emotion_phase,
        context.signal_tracking,
        context.post_market_news,
        context.yoga_state,
    ]
    references: list[ArtifactReference] = []
    for artifact in artifacts:
        references.append(
            {
                "label": artifact.label,
                "path": str(artifact.path),
                "exists": artifact.exists,
                "generated_at": artifact.generated_at,
            }
        )
    for label, path in (
        ("kpl_disk_review_hist", supplement["disk_review_path"]),
        ("kpl_money_effect_hist", supplement["money_effect_hist_path"]),
        ("kpl_zhangfu_detail", supplement["zhangfu_detail_path"]),
        ("kpl_morning_bidding_hist", supplement["morning_bidding_path"]),
        ("kpl_sector_auction", supplement["sector_auction_path"]),
        ("kpl_rise_fall_analysis_hist", supplement["rise_fall_analysis_path"]),
        ("kpl_sharp_withdrawal_hist", supplement["sharp_withdrawal_path"]),
        ("kpl_market_capacity_hist", supplement["market_capacity_path"]),
        ("kpl_all_sector_interval", supplement["all_sector_interval_path"]),
    ):
        references.append(
            {
                "label": label,
                "path": path,
                "exists": Path(path).exists(),
                "generated_at": file_generated_at(Path(path)) if path else "",
            }
        )
    for index, snapshot in enumerate(supplement.get("sector_stock_auction", []), start=1):
        path = snapshot["path"]
        references.append(
            {
                "label": f"kpl_sector_stock_auction_{index}",
                "path": path,
                "exists": Path(path).exists(),
                "generated_at": file_generated_at(Path(path)),
            }
        )
    for index, path in enumerate(supplement.get("sector_pankou_paths", []), start=1):
        references.append(
            {
                "label": f"kpl_sector_pankou_{index}",
                "path": path,
                "exists": Path(path).exists(),
                "generated_at": file_generated_at(Path(path)),
            }
        )
    return references


def markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_daily_review_{date_key}.md"


def summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        file_obj.write(text)
        tmp_name = file_obj.name
    Path(tmp_name).replace(path)


def render_markdown(context: ReportContext) -> tuple[str, dict[str, Any], list[str]]:
    close_summary = find_close_summary(context.post_market_news)
    supplement = build_kpl_supplement(context)
    health_lines, warning_messages = build_data_health_lines(context, supplement)
    market_lines = build_market_summary_lines(close_summary, context, supplement, warning_messages)
    sector_groups = build_sector_groups(close_summary, context)
    lianban = parse_lianban_summary(context.post_market_news)
    proxy_code, minute_segments = build_minute_segments(context.tushare_port, context.post_review)
    continuation = continuation_candidates(context, supplement)
    samples = build_key_samples(context, supplement)
    scenarios = build_scenarios(close_summary, context, warning_messages)
    watch_items = build_watchlist(context, close_summary, supplement)

    lines: list[str] = []
    lines.append(f"# 数据港每日复盘 | {iso_date(context.date_key)}")
    lines.append("")
    lines.append("## 市场结论摘要")
    for row in market_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 数据港健康摘要")
    for row in health_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 1. 当日一句话定性")
    for row in market_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 2. 指数与情绪总览")
    lines.append(f"- 上证指数：`{close_summary['sh_pct']}`")
    lines.append(f"- 深成指：`{close_summary['sz_pct']}`")
    lines.append(f"- 创业板指：`{close_summary['cy_pct']}`")
    lines.append(f"- 成交额：`{close_summary['turnover']}`")
    lines.append(f"- 上涨家数：`{close_summary['up_count']}`")
    lines.append(f"- 下跌家数：`{close_summary['down_count']}`")
    lines.append(f"- 涨停家数：`{close_summary['limit_up_count']}`")
    lines.append(f"- 连板高度：`{money_effect(context.post_review).get('lianban_height', '未知')}板`")
    lines.append(f"- 炸板率：`{read_dict(context.emotion_phase).get('kpl_metrics', {}).get('break_rate', '未知')}%`")
    lines.append(f"- 赚钱效应温度：`{money_effect(context.post_review).get('profit_pct', '未知')}%`")
    disk_review = supplement.get("disk_review", {}).get("info", {})
    if isinstance(disk_review, dict) and disk_review.get("strong"):
        lines.append(f"- KPL 盘后综合强度：`{disk_review.get('strong')}/100`，解读=`{disk_review.get('sign', '未知')}`")
    zhangfu = supplement.get("zhangfu_detail", {})
    if zhangfu:
        lines.append(
            f"- KPL 涨跌分布：5%+ `{zhangfu.get('up_5_plus', '未知')}`，-5%以下 `{zhangfu.get('down_5_plus', '未知')}`，"
            f"实际涨停 `{zhangfu.get('real_limit_up', '未知')}`，实际跌停 `{zhangfu.get('real_limit_down', '未知')}`，"
            f"情绪标签 `{zhangfu.get('sign', '未知')}`"
        )
    money_hist = supplement.get("money_effect_hist", {})
    if money_hist:
        lines.append(
            f"- KPL 赚钱效应历史：最新 `{money_hist.get('latest_day', '未知')}` "
            f"CGL=`{money_hist.get('latest_cgl', '未知')}` / YLL=`{money_hist.get('latest_yll', '未知')}`，"
            f"近5日均值 CGL=`{money_hist.get('avg_cgl_5', '未知')}` / YLL=`{money_hist.get('avg_yll_5', '未知')}`"
        )
    rise_fall = supplement.get("rise_fall_analysis", {})
    if rise_fall.get("target_date_present"):
        lines.append(
            f"- KPL RiseFallAnalysis 目标日行：`{rise_fall.get('row')}`，"
            f"序列样本数 `{rise_fall.get('row_count', 0)}`；字段语义暂按原始证据展示，不扩展成交易结论。"
        )
    market_capacity = supplement.get("market_capacity", {})
    if market_capacity.get("yclnstr"):
        lines.append(f"- KPL MarketCapacity 容量补充：`{market_capacity.get('yclnstr')}`。")
    if lianban:
        lines.append(
            f"- 连板生态补充：连板股总数 `{lianban.get('连板股总数', '未知')}`，"
            f"三连板及以上 `{lianban.get('三连板及以上', '未知')}`，晋级率 `{lianban.get('晋级率', '未知')}`"
        )
    lines.append("")
    lines.append("## 3. 主线板块复盘")
    lines.append(f"- 最强主线：{', '.join(sector_groups['strongest']) if sector_groups['strongest'] else '证据不足'}")
    lines.append(f"- 次强主线：{', '.join(sector_groups['secondary']) if sector_groups['secondary'] else '证据不足'}")
    lines.append(f"- 轮动题材：{', '.join(sector_groups['rotation']) if sector_groups['rotation'] else '证据不足'}")
    lines.append(f"- 冲高回落题材：{', '.join(sector_groups['fading']) if sector_groups['fading'] else '本地收盘摘要未稳定给出'}")
    if close_summary["leading_sectors"]:
        lines.append(f"- 新闻收评侧确认的强势方向：{', '.join(close_summary['leading_sectors'])}")
    for sector_pankou in supplement.get("sector_pankou", []):
        lines.append(
            f"- KPL 板块盘口补充 `{sector_pankou['name']}`：换手 `{sector_pankou['turnover_pct']:.2f}%`，"
            f"PE `{sector_pankou['pe']:.2f}`，主买 `{format_amount(sector_pankou['main_buy'])}`，"
            f"主卖 `{format_amount(sector_pankou['main_sell'])}`，净额 `{format_amount(sector_pankou['main_net'])}`，"
            f"上涨/下跌/平盘=`{sector_pankou['up_count']}/{sector_pankou['down_count']}/{sector_pankou['flat_count']}`。"
        )
    morning_rows = supplement.get("morning_bidding", [])
    if morning_rows:
        morning_text = "；".join(
            f"{row['name']} {row['auction_pct']:+.2f}% 净额{format_amount(row['auction_net'])}"
            for row in morning_rows[:5]
        )
        lines.append(f"- KPL 历史竞价榜补充：{morning_text}")
    sector_auction_rows = supplement.get("sector_auction", [])
    if sector_auction_rows:
        sector_auction_text = "；".join(
            f"{row['name']} {row['auction_pct']:+.2f}% 净额{format_amount(row['net_amount'])}"
            for row in sector_auction_rows[:5]
        )
        lines.append(f"- KPL 板块竞价扩散补充：{sector_auction_text}")
    for snapshot in supplement.get("sector_stock_auction", []):
        stock_text = "；".join(
            f"{row['name']} {row['auction_pct']:+.2f}%"
            for row in snapshot["rows"][:3]
        )
        if stock_text:
            lines.append(f"- KPL 主线竞价个股 `{snapshot['name']}`：{stock_text}")
    withdrawal_rows = supplement.get("sharp_withdrawal", [])
    if withdrawal_rows:
        withdrawal_text = "；".join(
            f"{row['name']} 高点{row['high_pct']:+.2f}% 回撤{row['retreat_pct']:+.2f}% 收盘{row['close_pct']:+.2f}%"
            for row in withdrawal_rows[:5]
        )
        lines.append(f"- KPL 冲高回落风险样本：{withdrawal_text}")
    sector_interval = supplement.get("all_sector_interval", {})
    if isinstance(sector_interval.get("list"), list) and sector_interval.get("list"):
        interval_rows = sector_interval["list"][:3]
        interval_text = "；".join(
            f"{row[1]} 强度{row[2]} 涨幅{row[3]}%" for row in interval_rows if isinstance(row, list) and len(row) >= 4
        )
        if interval_text:
            lines.append(f"- KPL 历史区间榜补充：{interval_text}")
    lines.append("")
    lines.append("## 4. 持续性判断")
    for item in continuation:
        lines.append(
            f"- `{item['name']}`：延续理由={item['reason']}；削弱风险={item['risk']}；观察锚点={item['anchor']}"
        )
    lines.append("")
    lines.append("## 5. 高标与核心股生态")
    lines.append(
        f"- 市场连板高度参考：KPL 盘后统计给出 `{money_effect(context.post_review).get('lianban_height', '未知')}板`，"
        f"但当前 `kpl_post_review` 的 `dragons` 列表未稳定产出单股高标明细。"
    )
    lines.append(
        f"- 连板晋级率：`{lianban.get('晋级率', '未知') if lianban else '未知'}`，"
        "重点观察明日是否出现“龙头分歧但板块仍有承接”的强势换手。"
    )
    if sector_groups["strongest"]:
        lines.append(f"- 最强主线核心生态：{', '.join(sector_groups['strongest'])}")
    if sector_groups["secondary"]:
        lines.append(f"- 次强承接生态：{', '.join(sector_groups['secondary'])}")
    lines.append("")
    lines.append("## 6. 分时结构复盘")
    if proxy_code and minute_segments:
        lines.append(
            f"- 当前 `Tushare minute` 有效分钟样本主要来自 `{proxy_code}`，因此这里是“分钟代理证据”，"
            "不是全市场指数分钟线。"
        )
        for item in minute_segments:
            lines.append(
                f"- {item['label']}（{item['start_time']}~{item['end_time']}）：代理样本涨跌 `{item['return_pct']}`，"
                f"累计金额 `{item['amount_total']}`，判断为 `{item['interpretation']}`。"
            )
    else:
        lines.append("- 当日 `Tushare minute` 未产出足够分钟样本，无法做可靠的分时结构复盘。")
    market_volume_text = str(volume_info(context.post_review).get("yclnstr", ""))
    if market_volume_text:
        lines.append(f"- 全市场成交额曲线补充：收盘口径 `{market_volume_text}`。")
    lines.append("")
    lines.append("## 7. 数据港证据面板")
    for row in health_lines:
        lines.append(f"- {row}")
    if warning_messages:
        for message in warning_messages:
            lines.append(f"- 风险提示：{message}")
    lines.append("")
    lines.append("## 8. 关键样本复盘")
    for sample in samples:
        lines.append(f"- `{sample['name']}` / {sample['role']}：")
        lines.append(f"  触发逻辑：{sample['trigger']}")
        lines.append(f"  盘中演化：{sample['intraday']}")
        lines.append(f"  收盘结论：{sample['close']}")
    lines.append("")
    lines.append("## 9. 明日预判")
    for scenario in scenarios:
        lines.append(
            f"- {scenario['label']}：{scenario['description']} 触发条件={scenario['trigger']}；"
            f"最受益板块={scenario['benefit']}；最危险板块={scenario['risk']}"
        )
    lines.append("")
    lines.append("## 10. 次日观察清单")
    for item in watch_items:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## 证据索引")
    for reference in evidence_index(context, supplement):
        lines.append(
            f"- `{reference['label']}`：path=`{reference['path']}` exists=`{reference['exists']}` generated_at=`{reference['generated_at'] or '未知'}`"
        )

    summary = {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "market_summary_lines": market_lines,
        "data_health_lines": health_lines,
        "warnings": warning_messages,
        "close_summary": close_summary,
        "top_sectors": top_sectors(context.post_review)[:6],
        "continuation": continuation,
        "minute_proxy_code": proxy_code,
        "minute_segments": minute_segments,
        "scenarios": scenarios,
        "watch_items": watch_items,
        "evidence_index": evidence_index(context, supplement),
        "kpl_supplement": supplement,
    }
    return ("\n".join(lines), summary, warning_messages)


def write_outputs(date_key: str, markdown_text: str, summary: dict[str, Any]) -> ReportPaths:
    report_markdown_path = markdown_path(date_key)
    report_summary_path = summary_path(date_key)
    atomic_write_text(report_markdown_path, markdown_text)
    ok = safe_json_save(str(report_summary_path), summary, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save data harbor review summary: {report_summary_path}")
    return {
        "markdown_path": str(report_markdown_path),
        "summary_path": str(report_summary_path),
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    context = build_context(date_key)
    markdown_text, summary, warnings = render_markdown(context)
    if args.write:
        outputs = write_outputs(date_key, markdown_text, summary)
        status_name = "partial_success" if warnings else "success"
        write_task_status(
            status_name,
            f"built data harbor daily review for {date_key}",
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            warnings=warnings,
        )
        print(json.dumps(outputs, ensure_ascii=False))
        return 0
    print(markdown_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
