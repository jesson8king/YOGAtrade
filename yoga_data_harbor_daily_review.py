#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a detailed daily data-harbor review report from local YOGA artifacts.

The current output baseline is anchored to the repaired 2026-05-20 review and
must not regress in completeness, field semantics, degradation boundaries, or
evidence density without an explicit baseline replacement.
"""

from __future__ import annotations

import argparse
from collections import Counter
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

from jaeger_core import push_wechat, safe_json_save
from production_data_harbor_bridge import write_data_harbor_gateway_outputs
from yoga_runtime import write_task_status
from yoga_review_trust import (
    FORBIDDEN_OUTPUT_TERMS,
    REVIEW_CANDIDATE_SAMPLE_ROLES,
    REVIEW_TRUTH_SAMPLE_ROLES,
    ReviewTrustLevel,
    assert_review_input_allowed,
    assert_review_output_allowed,
    review_schema_guard_pass,
    trusted_source_from_artifact,
    trusted_source_to_dict,
)


MODULE = "DataHarborDailyReview"
MARKET_PROXY_CODE = "510300.SH"
MARKET_PROXY_LABEL = "沪深300(510300.SH)"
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
SECTOR_CONCEPT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "机器人": ("机器人", "人形机器人", "减速器", "工业母机", "新型工业化", "机器视觉", "伺服", "智能制造"),
    "化工": ("化工", "氟", "有机硅", "环氧", "化学", "新材料", "氢氟酸", "制冷剂"),
    "芯片": ("芯片", "半导体", "中芯", "存储", "封装", "光刻", "第三代半导体"),
    "文化传媒": ("文化", "传媒", "影视", "游戏", "短剧", "广告", "出版"),
    "体育产业": ("体育", "足球", "赛事", "健身"),
    "地产链": ("地产", "家居", "建材", "装修", "物业"),
    "汽车": ("汽车", "零部件", "整车", "无人驾驶", "特斯拉"),
    "算力": ("算力", "数据中心", "服务器", "液冷", "光模块", "通信"),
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


class SectorConceptStrength(TypedDict):
    name: str
    strength: float
    amount: float
    net_amount: float
    pct: float


class SectorConceptGroup(TypedDict):
    sector_name: str
    concepts: list[SectorConceptStrength]


class RankedSectorRow(TypedDict):
    name: str
    count: int
    stocks: list[str]
    joint_score: float
    reasons: list[str]


class SourceReliabilityRow(TypedDict):
    label: str
    tier: str
    role: str
    ready: bool
    path: str
    evidence_age_seconds: int


class MarketStrengthSummary(TypedDict):
    label: str
    score: float
    index_avg_pct: float
    breadth_ratio: float
    kpl_strength: float
    drivers: list[str]


class ContinuationCandidate(TypedDict):
    name: str
    classification: str
    evidence_tier: str
    confidence: float
    reason: str
    risk: str
    anchor: str
    confirm_condition: dict[str, str]
    invalidate_condition: dict[str, str]


class AnchorCandidate(TypedDict):
    name: str
    score: float
    sector_name: str
    reasons: list[str]
    board_text: str


class DiffusionDirection(TypedDict):
    sector_name: str
    score: float
    direction_type: str
    reasons: list[str]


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
    mood_count: dict[str, Any]
    mood_count_path: str
    sentiment_history: dict[str, Any]
    sentiment_history_path: str
    radar_digest: dict[str, Any]
    radar_path: str
    sector_concepts: list[SectorConceptGroup]
    source_reliability: list[SourceReliabilityRow]
    deterministic_baseline_ready: bool
    degradation_level: str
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
    stage: str
    generated_at: str
    evening_report: LoadedArtifact
    post_review: LoadedArtifact
    data_port_summary: LoadedArtifact
    tushare_port: LoadedArtifact
    kpl_http_port: LoadedArtifact
    kpl_catalog: LoadedArtifact
    kpl_emotion_shadow: LoadedArtifact
    a_stock_sidecar: LoadedArtifact
    data_port_serve_shadow: LoadedArtifact
    kpl_macro_flow_shadow: LoadedArtifact
    kpl_theme_dragon_shadow: LoadedArtifact
    emotion_phase: LoadedArtifact
    signal_tracking: LoadedArtifact
    post_market_news: LoadedArtifact
    market_intel: LoadedArtifact


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build YOGA daily data-harbor review markdown.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--stage", choices=("first", "refresh"), default="refresh", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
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
    assert_review_input_allowed(path, label)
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


def build_context(date_key: str, stage: str) -> ReportContext:
    return ReportContext(
        date_key=date_key,
        stage=stage,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        evening_report=load_text_artifact("evening_report", OUTPUT_PATH / f"evening_report_{date_key}.txt"),
        post_review=load_json_artifact("kpl_post_review", TRACK_PATH / f"kpl_post_review_{date_key}.json"),
        data_port_summary=load_json_artifact("daily_market_data_port_summary", TRACK_PATH / f"daily_market_data_port_summary_{date_key}.json"),
        tushare_port=load_json_artifact("tushare_minute_price_volume_port", TRACK_PATH / f"tushare_minute_price_volume_port_{date_key}.json"),
        kpl_http_port=load_json_artifact("kpl_http_data_port", TRACK_PATH / f"kpl_http_data_port_{date_key}.json"),
        kpl_catalog=load_json_artifact("kpl_data_port_catalog", TRACK_PATH / f"kpl_data_port_catalog_{date_key}.json"),
        kpl_emotion_shadow=load_json_artifact("kpl_emotion_shadow", TRACK_PATH / f"kpl_emotion_shadow_{date_key}.json"),
        a_stock_sidecar=load_json_artifact("a_stock_data_sidecar", TRACK_PATH / f"a_stock_data_sidecar_{date_key}.json"),
        data_port_serve_shadow=load_json_artifact("data_port_serve_shadow", TRACK_PATH / f"data_port_serve_shadow_{date_key}.json"),
        kpl_macro_flow_shadow=load_json_artifact("kpl_macro_flow_shadow", TRACK_PATH / f"kpl_macro_flow_shadow_{date_key}.json"),
        kpl_theme_dragon_shadow=load_json_artifact("kpl_theme_dragon_shadow", TRACK_PATH / f"kpl_theme_dragon_shadow_{date_key}.json"),
        emotion_phase=load_json_artifact("emotion_phase", TRACK_PATH / f"emotion_phase_{date_key}.json"),
        signal_tracking=load_json_artifact("signal_tracking", TRACK_PATH / f"signal_tracking_{date_key}.json"),
        post_market_news=load_json_artifact("post_market_news", TRACK_PATH / f"post_market_news_{date_key}.json"),
        market_intel=load_json_artifact("data_harbor_market_intel", TRACK_PATH / f"data_harbor_market_intel_{date_key}.json"),
    )


def read_dict(data: LoadedArtifact) -> dict[str, Any]:
    return data.data if isinstance(data.data, dict) else {}


def safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_pct_text(value: str) -> float:
    if value == "未知":
        return 0.0
    return safe_float(value.replace("%", ""), 0.0)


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
    if "，" in cleaned:
        cleaned = cleaned.split("，")[-1]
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


def extract_index_pct(content: str, labels: Sequence[str]) -> str:
    for label in labels:
        match = re.search(rf"{label}(?P<dir>涨|跌)(?P<value>[\d.]+)%", content)
        if match:
            return f"{parse_pct(match.group('dir'), match.group('value')):+.2f}%"
        flat_match = re.search(rf"{label}平盘(?:报收)?", content)
        if flat_match:
            return f"{0.0:+.2f}%"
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
        if (
            "沪指" in content
            and ("深证成指" in content or "深成指" in content)
            and "创业板指" in content
            and "成交额" in content
        ):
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
    sh_pct = extract_index_pct(content, ("沪指",))
    sz_pct = extract_index_pct(content, ("深证成指", "深成指"))
    cy_pct = extract_index_pct(content, ("创业板指",))
    turnover_match = re.search(
        r"(?:沪深(?:京)?两市|沪深京三市)成交额(?:达到)?(?P<value>[\d.]+)(?P<unit>万亿|亿)",
        content,
    )
    if not turnover_match:
        turnover_match = re.search(r"成交额(?:超|近|达|达到|为)?(?P<value>[\d.]+)(?P<unit>万亿|亿)", content)
    up_match = re.search(r"(?:上涨股票数量超过|上涨股票数量达|全市场超)(?P<value>\d+)只(?:个)?(?:股票|个股|股)?(?:上涨)?", content)
    down_match = re.search(r"(?:下跌股票数量超过|下跌股票数量达|全市场超|有超)(?P<value>\d+)只(?:个)?(?:股票|个股|股)?下跌", content)
    limit_match = re.search(r"(?:近|超|共计)(?P<value>\d+)只(?:股票|个股|股)涨停", content)
    if "未知" in (sh_pct, sz_pct, cy_pct) or turnover_match is None:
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
        r"行业板块[^。；;]*?，(?P<lead>[^。；;]+?)板块涨幅居前，(?P<lag>[^。；;]+?)板块跌幅居前",
        content,
    )
    if not lead_lag_match:
        lead_lag_match = re.search(r"(?P<lead>[^。]+?)板块涨幅居前，(?P<lag>[^。]+?)跌幅居前", content)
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
        "sh_pct": sh_pct,
        "sz_pct": sz_pct,
        "cy_pct": cy_pct,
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
        if "连板股分析" in title or "连板股" in content or "涨停复盘" in title:
            return content
    return ""


def parse_lianban_summary(post_market_news: LoadedArtifact) -> dict[str, str]:
    content = find_lianban_article(post_market_news)
    if not content:
        return {}
    total_match = re.search(r"连板股总数(?P<value>\d+)只", content)
    high_match = re.search(r"三连板及以上个股(?P<value>\d+)只", content)
    rate_match = re.search(r"晋级率(?P<value>[\d.]+)%", content)
    limit_up_match = re.search(r"(?:今日共计|共计)(?P<value>\d+)股涨停", content)
    return {
        "连板股总数": total_match.group("value") if total_match else (limit_up_match.group("value") if limit_up_match else "未知"),
        "三连板及以上": high_match.group("value") if high_match else "未知",
        "晋级率": f"{rate_match.group('value')}%" if rate_match else "未知",
    }


def fallback_top_sectors_from_limitup_perf(date_key: str) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, Any]] = {}
    for row in limitup_perf_rows(date_key):
        sector_name = str(row["primary_sector"]).strip()
        stock_name = str(row["name"]).strip()
        if not sector_name or not stock_name:
            continue
        bucket = counts.setdefault(
            sector_name,
            {
                "name": sector_name,
                "count": 0,
                "stocks": [],
                "turnover_sum": 0.0,
                "pct_sum": 0.0,
            },
        )
        bucket["count"] += 1
        bucket["stocks"].append(stock_name)
        bucket["turnover_sum"] += float(row["turnover_rate"])
        bucket["pct_sum"] += float(row["pct_chg"])
    ordered = sorted(
        counts.values(),
        key=lambda item: (
            int(item["count"]),
            float(item["turnover_sum"]),
            float(item["pct_sum"]),
        ),
        reverse=True,
    )
    return [
        {
            "name": str(item["name"]),
            "count": int(item["count"]),
            "stocks": list(item["stocks"]),
        }
        for item in ordered
    ]


def top_sectors(post_review: LoadedArtifact, date_key: str) -> list[dict[str, Any]]:
    data = read_dict(post_review)
    limitup = data.get("limitup", {})
    rows = limitup.get("top_sectors", []) if isinstance(limitup, dict) else []
    normalized = [row for row in rows if isinstance(row, dict)]
    if normalized:
        return normalized
    return fallback_top_sectors_from_limitup_perf(date_key)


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


def limitup_perf_row_by_name(date_key: str) -> dict[str, LimitupPerfRow]:
    return {row["name"]: row for row in limitup_perf_rows(date_key)}


def anchor_score_components(
    stock_name: str,
    perf_row: LimitupPerfRow | None,
    auction_row: MorningBiddingRow | None,
    sector_pankou: SectorPankouSnapshot | None,
) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []

    board_text = ""
    if perf_row is not None:
        board_text = perf_row["board_text"]
    if not board_text and auction_row is not None:
        board_text = auction_row["board_text"]
    board_level = board_text_score(board_text)
    if board_level > 0:
        score += float(board_level * 10)
        reasons.append(f"连板/板型强度 {board_level}")

    if perf_row is not None:
        score += min(perf_row["turnover_rate"], 40.0) * 0.35
        reasons.append(f"收盘换手 {perf_row['turnover_rate']:.2f}%")
        score += max(perf_row["pct_chg"], 0.0) * 1.5
        reasons.append(f"收盘涨幅 {perf_row['pct_chg']:+.2f}%")

    if auction_row is not None:
        score += max(auction_row["auction_pct"], 0.0) * 2.0
        score += min(max(auction_row["auction_turnover_pct"], 0.0), 5.0) * 3.0
        if auction_row["auction_net"] > 0:
            score += min(auction_row["auction_net"] / 1_000_000.0, 20.0)
        reasons.append(f"竞价涨幅 {auction_row['auction_pct']:+.2f}%")
        reasons.append(f"竞价净额 {format_amount(auction_row['auction_net'])}")
    else:
        reasons.append("缺竞价逐股样本")

    if sector_pankou is not None:
        if sector_pankou["main_net"] > 0:
            score += min(sector_pankou["main_net"] / 100_000_000.0, 25.0)
        breadth = sector_pankou["up_count"] - sector_pankou["down_count"]
        if breadth > 0:
            score += min(float(breadth) * 0.03, 15.0)
        score += min(sector_pankou["turnover_pct"], 10.0) * 1.2
        reasons.append(f"板块主买净额 {format_amount(sector_pankou['main_net'])}")
        reasons.append(
            f"板块上涨/下跌 {sector_pankou['up_count']}/{sector_pankou['down_count']}"
        )
    else:
        reasons.append("缺板块盘口样本")

    if score <= 0:
        reasons.append(f"使用保底样本 {stock_name}")
    return score, reasons


def best_anchor_sample(
    context: ReportContext,
    supplement: KPLSupplement,
    sector_row: RankedSectorRow,
) -> dict[str, str] | None:
    stocks = [str(item) for item in sector_row.get("stocks", []) if str(item)]
    if not stocks:
        return None

    perf_by_name = limitup_perf_row_by_name(context.date_key)
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    sector_pankou = sector_pankou_by_name.get(str(sector_row.get("name", "")))
    scored: list[tuple[float, str, list[str], LimitupPerfRow | None, MorningBiddingRow | None]] = []
    for stock_name in stocks:
        perf_row = perf_by_name.get(stock_name)
        auction_row = find_auction_row_by_name(supplement, stock_name)
        score, reasons = anchor_score_components(stock_name, perf_row, auction_row, sector_pankou)
        scored.append((score, stock_name, reasons, perf_row, auction_row))

    if not scored:
        return None

    best_score, best_name, reasons, perf_row, auction_row = max(
        scored,
        key=lambda item: (
            item[0],
            board_text_score(item[4]["board_text"]) if item[4] is not None else 0,
            board_text_score(item[3]["board_text"]) if item[3] is not None else 0,
            item[3]["turnover_rate"] if item[3] is not None else 0.0,
        ),
    )
    trigger_reasons = "，".join(reasons[:4])
    close_reason = (
        f"锚评分 {best_score:.1f}，主线 `{sector_row['name']}` 联合强度 `{sector_row['joint_score']:.1f}`；"
        f"优先依据：{trigger_reasons}。"
    )
    return {
        "name": best_name,
        "role": "市场最强锚样本",
        "trigger": (
            f"所在主线 `{sector_row['name']}` 当日联合评分最高，板块内优先选择"
            f"`连板/竞价/盘口` 证据最完整的样本。"
        ),
        "intraday": auction_evidence_text(auction_row),
        "close": close_reason,
    }


def anchor_candidates(
    context: ReportContext,
    supplement: KPLSupplement,
    sector_row: RankedSectorRow,
    limit: int,
) -> list[AnchorCandidate]:
    stocks = [str(item) for item in sector_row.get("stocks", []) if str(item)]
    if not stocks:
        return []

    perf_by_name = limitup_perf_row_by_name(context.date_key)
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    sector_pankou = sector_pankou_by_name.get(str(sector_row.get("name", "")))
    candidates: list[AnchorCandidate] = []
    for stock_name in stocks:
        perf_row = perf_by_name.get(stock_name)
        auction_row = find_auction_row_by_name(supplement, stock_name)
        score, reasons = anchor_score_components(stock_name, perf_row, auction_row, sector_pankou)
        board_text = ""
        if perf_row is not None:
            board_text = perf_row["board_text"]
        if not board_text and auction_row is not None:
            board_text = auction_row["board_text"]
        candidates.append(
            {
                "name": stock_name,
                "score": score,
                "sector_name": str(sector_row["name"]),
                "reasons": reasons[:4],
                "board_text": board_text or "无显式板型",
            }
        )
    ordered = sorted(
        candidates,
        key=lambda row: (
            row["score"],
            board_text_score(row["board_text"]),
            row["name"],
        ),
        reverse=True,
    )
    return ordered[:limit]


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

    fallback_path = TRACK_PATH / "kaipanla" / f"morning_bidding_l2_{date_key}.json"
    fallback_cached = read_json_path(fallback_path)
    if fallback_cached:
        return (fallback_cached, fallback_path)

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
    if fallback_cached:
        return (fallback_cached, fallback_path)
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
    failure_payload = {
        "status": "no_data",
        "date": iso_date(date_key),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "attempts": list(attempts),
    }
    save_json_path(path, failure_payload)
    return (failure_payload, path)


def all_sector_interval_ready(payload: dict[str, Any]) -> bool:
    rows = payload.get("list")
    return isinstance(rows, list) and len(rows) > 0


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


def fetch_mood_count(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"mood_count_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)
    if date_key != current_date_key():
        return ({}, path)
    client = get_kpl_client()
    payload = client.get_mood_count()
    data = payload if isinstance(payload, dict) else {}
    if data:
        save_json_path(path, data)
    return (data, path)


def fetch_sentiment_history_artifact(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"sentiment_hist_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)
    if date_key != current_date_key():
        return ({}, path)
    client = get_kpl_client()
    payload = client.get_sentiment_history(30)
    data = payload if isinstance(payload, dict) else {}
    if data:
        save_json_path(path, data)
    return (data, path)


def fetch_radar_artifact(date_key: str) -> tuple[dict[str, Any], Path]:
    path = TRACK_PATH / "kaipanla" / f"radar_{date_key}.json"
    cached = read_json_path(path)
    if cached:
        return (cached, path)
    if date_key != current_date_key():
        return ({}, path)
    client = get_kpl_client()
    payload = client.get_radar()
    data = payload if isinstance(payload, dict) else {}
    if data:
        save_json_path(path, data)
    return (data, path)


def summarize_mood_count(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("list", {}) if isinstance(payload, dict) else {}
    if not isinstance(data, dict) or not data:
        return {}

    def int_value(key: str) -> int:
        try:
            return int(data.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def float_value(key: str) -> float:
        try:
            return float(data.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    turnover_yi = float_value("qscln") / 10000.0
    return {
        "up_count": int_value("SZJS"),
        "down_count": int_value("XDJS"),
        "limit_up_count": int_value("ZTJS"),
        "limit_down_count": int_value("DTJS"),
        "turnover_text": f"{turnover_yi / 10000.0:.2f}万亿" if turnover_yi else "",
        "turnover_change_pct": float_value("bl"),
        "turnover_prev_yi": float_value("q_zrcs") / 10000.0,
    }


def summarize_sentiment_history(payload: dict[str, Any], date_key: str) -> dict[str, Any]:
    rows = payload.get("info", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list) or not rows:
        return {}

    normalized: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        normalized.append(
            {
                "day": str(row.get("Day", "")),
                "strong": int(row.get("strong", 0) or 0),
                "limit_up_count": int(row.get("ztjs", 0) or 0),
                "lianban_height": int(row.get("lbgd", 0) or 0),
                "loss_count": int(row.get("df_num", 0) or 0),
            }
        )
    if not normalized:
        return {}

    latest = next((row for row in normalized if row["day"] == iso_date(date_key)), normalized[0])
    latest_index = normalized.index(latest)
    previous = normalized[latest_index + 1] if latest_index + 1 < len(normalized) else {}
    recent = normalized[latest_index:latest_index + 5]
    if not recent:
        recent = normalized[:5]

    def avg(key: str) -> float:
        values = [float(row.get(key, 0) or 0) for row in recent]
        return round(sum(values) / len(values), 1) if values else 0.0

    return {
        "latest": latest,
        "previous": previous,
        "avg_limit_up_count_5": avg("limit_up_count"),
        "avg_strong_5": avg("strong"),
        "avg_loss_count_5": avg("loss_count"),
        "avg_lianban_height_5": avg("lianban_height"),
    }


def summarize_radar_digest(payload: dict[str, Any]) -> dict[str, Any]:
    rows = payload.get("list", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list) or not rows:
        return {}
    normalized = [row for row in rows if isinstance(row, dict)]
    if not normalized:
        return {}

    counts = Counter(str(row.get("status", "")).strip() for row in normalized if str(row.get("status", "")).strip())
    representatives: list[dict[str, str]] = []
    seen_statuses: set[str] = set()
    for row in normalized:
        status = str(row.get("status", "")).strip()
        name = str(row.get("stock_name", "")).strip()
        if not status or not name or status in seen_statuses:
            continue
        representatives.append(
            {
                "status": status,
                "stock_name": name,
                "board_text": str(row.get("LBstatus", "")).strip(),
                "content": str(row.get("content2", "") or row.get("content", "")).strip(),
            }
        )
        seen_statuses.add(status)
        if len(representatives) >= 4:
            break

    return {
        "total_events": len(normalized),
        "status_counts": dict(counts.most_common()),
        "representatives": representatives,
    }


def sector_concept_keywords(sector_name: str) -> tuple[str, ...]:
    for key, keywords in SECTOR_CONCEPT_KEYWORDS.items():
        if key in sector_name:
            return keywords
    return (sector_name,)


def parse_sector_concept_strengths(post_review: LoadedArtifact) -> list[SectorConceptStrength]:
    raw = read_dict(post_review).get("sector_dragons", {})
    if not isinstance(raw, dict):
        return []

    concepts: list[SectorConceptStrength] = []
    for name, payload in raw.items():
        if not isinstance(payload, dict):
            continue
        rows = payload.get("List", [])
        if not isinstance(rows, list) or len(rows) < 5:
            continue
        concept_name = str(name).strip()
        if not concept_name or "kaipanla" in concept_name.lower():
            continue
        strength = float_at(rows, 1)
        amount = float_at(rows, 2)
        net_amount = float_at(rows, 3)
        pct = float_at(rows, 4)
        if strength == 0.0 and amount == 0.0 and net_amount == 0.0 and pct == 0.0:
            continue
        concepts.append(
            {
                "name": concept_name,
                "strength": strength,
                "amount": amount,
                "net_amount": net_amount,
                "pct": pct,
            }
        )
    return sorted(concepts, key=lambda row: row["strength"], reverse=True)


def build_sector_concept_groups(context: ReportContext) -> list[SectorConceptGroup]:
    concepts = parse_sector_concept_strengths(context.post_review)
    if not concepts:
        return []

    groups: list[SectorConceptGroup] = []
    used_names: set[str] = set()
    for sector in top_sectors(context.post_review, context.date_key)[:5]:
        sector_name = str(sector.get("name", "")).strip()
        if not sector_name:
            continue
        keywords = sector_concept_keywords(sector_name)
        matched = [
            concept
            for concept in concepts
            if concept["name"] not in used_names
            and any(keyword and keyword in concept["name"] for keyword in keywords)
        ]
        if not matched:
            continue
        selected = matched[:4]
        used_names.update(concept["name"] for concept in selected)
        groups.append({"sector_name": sector_name, "concepts": selected})
    return groups


def enrich_close_summary_from_kpl(close_summary: CloseSummary, supplement: KPLSupplement) -> CloseSummary:
    mood_count = supplement.get("mood_count", {})
    if not mood_count:
        return close_summary

    enriched = dict(close_summary)
    if enriched.get("turnover") == "未知" and mood_count.get("turnover_text"):
        enriched["turnover"] = str(mood_count["turnover_text"])
    if enriched.get("up_count") == "未知" and mood_count.get("up_count"):
        enriched["up_count"] = str(mood_count["up_count"])
    if enriched.get("down_count") == "未知" and mood_count.get("down_count"):
        enriched["down_count"] = str(mood_count["down_count"])
    if enriched.get("limit_up_count") == "未知" and mood_count.get("limit_up_count"):
        enriched["limit_up_count"] = str(mood_count["limit_up_count"])
    return enriched  # type: ignore[return-value]


def evidence_age_seconds(path: str) -> int:
    if not path:
        return -1
    path_obj = Path(path.split(",", maxsplit=1)[0])
    if not path_obj.exists():
        return -1
    return max(0, int(datetime.now().timestamp() - path_obj.stat().st_mtime))


def source_reliability_row(label: str, tier: str, role: str, ready: bool, path: str) -> SourceReliabilityRow:
    return {
        "label": label,
        "tier": tier,
        "role": role,
        "ready": ready,
        "path": path,
        "evidence_age_seconds": evidence_age_seconds(path),
    }


def source_tier_counts(rows: list[SourceReliabilityRow]) -> dict[str, str]:
    tiers = ("core_stable", "supporting_stable", "experimental")
    counts: dict[str, str] = {}
    for tier in tiers:
        tier_rows = [row for row in rows if row["tier"] == tier]
        ready_count = len([row for row in tier_rows if row["ready"]])
        counts[tier] = f"{ready_count}/{len(tier_rows)}"
    return counts


def deterministic_baseline_ready(rows: list[SourceReliabilityRow]) -> bool:
    core_rows = [row for row in rows if row["tier"] == "core_stable"]
    return bool(core_rows) and all(row["ready"] for row in core_rows)


def concept_strength_map(supplement: KPLSupplement) -> dict[str, float]:
    result: dict[str, float] = {}
    for group in supplement.get("sector_concepts", []):
        sector_name = str(group.get("sector_name", "")).strip()
        concepts = group.get("concepts", [])
        if not sector_name or not isinstance(concepts, list):
            continue
        result[sector_name] = round(sum(float(item.get("strength", 0.0)) for item in concepts[:4]), 2)
    return result


def sector_stock_auction_map(supplement: KPLSupplement) -> dict[str, SectorStockAuctionSnapshot]:
    result: dict[str, SectorStockAuctionSnapshot] = {}
    for snapshot in supplement.get("sector_stock_auction", []):
        name = str(snapshot.get("name", "")).strip()
        if name:
            result[name] = snapshot
    return result


def ranked_sector_rows(context: ReportContext, supplement: KPLSupplement) -> list[RankedSectorRow]:
    sector_rows = top_sectors(context.post_review, context.date_key)
    if not sector_rows:
        return []
    pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    concept_score_by_name = concept_strength_map(supplement)
    auction_snapshot_by_name = sector_stock_auction_map(supplement)
    ranked: list[RankedSectorRow] = []
    for row in sector_rows[:8]:
        name = str(row.get("name", "")).strip()
        count = int(row.get("count", 0) or 0)
        stocks = [str(item) for item in row.get("stocks", []) if str(item)]
        if not name:
            continue
        reasons: list[str] = [f"涨停家数 {count}"]
        score = float(count * 12)
        pankou = pankou_by_name.get(name)
        if pankou is not None:
            if pankou["main_net"] > 0:
                score += 22.0
                reasons.append(f"主买净额 {format_amount(pankou['main_net'])}")
            else:
                reasons.append(f"主买净额 {format_amount(pankou['main_net'])}")
            breadth_delta = pankou["up_count"] - pankou["down_count"]
            if breadth_delta > 0:
                score += 14.0
                reasons.append(f"上涨家数优势 {breadth_delta}")
            score += min(max(pankou["turnover_pct"], 0.0), 12.0)
            reasons.append(f"换手 {pankou['turnover_pct']:.2f}%")
        concept_score = concept_score_by_name.get(name, 0.0)
        if concept_score > 0:
            score += min(concept_score / 40.0, 18.0)
            reasons.append(f"概念强度 {concept_score:.0f}")
        auction_snapshot = auction_snapshot_by_name.get(name)
        if auction_snapshot is not None:
            rows = auction_snapshot.get("rows", [])
            positive_count = sum(1 for item in rows if float(item.get("auction_pct", 0.0)) > 0)
            score += float(len(rows) * 2 + positive_count * 3)
            reasons.append(f"竞价承接样本 {positive_count}/{len(rows)}")
        ranked.append(
            {
                "name": name,
                "count": count,
                "stocks": stocks,
                "joint_score": round(score, 2),
                "reasons": reasons,
            }
        )
    return sorted(ranked, key=lambda item: (item["joint_score"], item["count"]), reverse=True)


def catalog_summary(context: ReportContext) -> dict[str, Any]:
    return read_dict(context.kpl_catalog).get("summary", {}) if context.kpl_catalog.exists else {}


def a_stock_sidecar_summary(context: ReportContext) -> dict[str, Any]:
    return read_dict(context.a_stock_sidecar).get("summary", {}) if context.a_stock_sidecar.exists else {}


def serve_shadow_summary(context: ReportContext) -> dict[str, Any]:
    return read_dict(context.data_port_serve_shadow).get("summary", {}) if context.data_port_serve_shadow.exists else {}


def a_stock_sidecar_ready_labels(context: ReportContext) -> list[str]:
    payload = read_dict(context.a_stock_sidecar)
    rows = payload.get("results", [])
    if not isinstance(rows, list):
        return []
    result: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("ok", False)):
            continue
        if bool(row.get("degraded", True)):
            continue
        label = str(row.get("label", "")).strip()
        if label:
            result.append(label)
    return result


def a_stock_sidecar_degraded_labels(context: ReportContext) -> list[str]:
    payload = read_dict(context.a_stock_sidecar)
    rows = payload.get("results", [])
    if not isinstance(rows, list):
        return []
    result: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("degraded", False)):
            continue
        label = str(row.get("label", "")).strip()
        if label:
            result.append(label)
    return result


def a_stock_sidecar_family_lines(context: ReportContext) -> list[str]:
    summary = a_stock_sidecar_summary(context)
    family_status = summary.get("family_status", {})
    if not isinstance(family_status, dict):
        return []
    lines: list[str] = []
    for family_name in ("external_context", "supporting_signal", "postclose_attribution"):
        row = family_status.get(family_name, {})
        if not isinstance(row, dict):
            continue
        ready_labels = row.get("ready_labels", [])
        degraded_labels = row.get("degraded_labels", [])
        failed_labels = row.get("failed_labels", [])
        lines.append(
            "a-stock-data family："
            f"{family_name} ready=`{int(row.get('ready', 0))}` "
            f"degraded=`{int(row.get('degraded', 0))}` "
            f"failed=`{int(row.get('failed', 0))}` "
            f"total=`{int(row.get('total', 0))}`"
            + (
                f" | ready_labels={','.join(ready_labels[:3])}"
                if isinstance(ready_labels, list) and ready_labels
                else ""
            )
            + (
                f" | degraded_labels={','.join(degraded_labels[:3])}"
                if isinstance(degraded_labels, list) and degraded_labels
                else ""
            )
            + (
                f" | failed_labels={','.join(failed_labels[:3])}"
                if isinstance(failed_labels, list) and failed_labels
                else ""
            )
            + "。"
        )
    return lines


def catalog_layer_labels(context: ReportContext, layer_name: str) -> list[str]:
    payload = read_dict(context.kpl_catalog)
    layers = payload.get("interface_layers", {})
    if not isinstance(layers, dict):
        return []
    rows = layers.get(layer_name, [])
    if not isinstance(rows, list):
        return []
    result: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            label = str(row.get("label", "")).strip()
            if label:
                result.append(label)
    return result


def radar_coverage_end_time(payload: dict[str, Any]) -> str:
    rows = payload.get("list", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return ""
    timestamps = [safe_int(row.get("time"), 0) for row in rows if isinstance(row, dict)]
    valid_timestamps = [value for value in timestamps if value > 0]
    if not valid_timestamps:
        return ""
    return datetime.fromtimestamp(max(valid_timestamps)).strftime("%H:%M:%S")


def radar_has_full_day_coverage(payload: dict[str, Any]) -> bool:
    end_time = radar_coverage_end_time(payload)
    return bool(end_time) and end_time >= "14:50:00"


def close_summary_core_ready(close_summary: CloseSummary) -> bool:
    return (
        close_summary["sh_pct"] != "未知"
        and close_summary["sz_pct"] != "未知"
        and close_summary["cy_pct"] != "未知"
        and close_summary["turnover"] != "未知"
        and bool(close_summary["leading_sectors"])
        and bool(close_summary["lagging_sectors"])
    )


def market_intel_highlights(context: ReportContext) -> list[str]:
    payload = read_dict(context.market_intel)
    rows = payload.get("review_highlights", [])
    if not isinstance(rows, list):
        return []
    return [str(row) for row in rows if str(row).strip()][:6]


def market_intel_dict(context: ReportContext) -> dict[str, Any]:
    return read_dict(context.market_intel)


def market_intel_ready(context: ReportContext) -> bool:
    payload = market_intel_dict(context)
    if not context.market_intel.exists:
        return False
    if market_intel_highlights(context):
        return True
    return bool(payload.get("dragon_tiger")) or bool(payload.get("margin_detail"))


def build_source_reliability_rows(context: ReportContext, supplement: KPLSupplement) -> list[SourceReliabilityRow]:
    tushare_ready = bool(read_dict(context.tushare_port).get("summary", {}).get("read_only_port_ready", False))
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})
    kpl_catalog_summary = catalog_summary(context)
    kpl_closed_ready = bool(kpl_summary.get("read_only_port_ready_same_day_closed", False))
    kpl_port_ready = bool(kpl_summary.get("read_only_port_ready", False))
    close_summary = find_close_summary(context.post_market_news)
    radar_payload = read_json_path(Path(supplement["radar_path"]))
    radar_full_day_ready = bool(supplement["radar_digest"]) and radar_has_full_day_coverage(radar_payload)
    radar_tier = "core_stable" if radar_full_day_ready and context.stage == "refresh" else "supporting_stable"
    return [
        source_reliability_row(
            "kpl_post_review",
            "core_stable",
            "盘后主线与涨停结构",
            context.post_review.exists,
            str(context.post_review.path),
        ),
        source_reliability_row(
            "post_market_news",
            "core_stable",
            "指数、成交额与收评文本",
            context.post_market_news.exists and close_summary_core_ready(close_summary),
            str(context.post_market_news.path),
        ),
        source_reliability_row(
            "kpl_same_day_closed",
            "core_stable",
            "KPL 盘后同日闭环状态",
            kpl_closed_ready if context.stage == "refresh" else kpl_port_ready,
            str(context.kpl_http_port.path),
        ),
        source_reliability_row(
            "kpl_catalog_shadow",
            "supporting_stable",
            "KPL 目录层与 capability 分层旁路证据",
            bool(kpl_catalog_summary.get("catalog_contract_ok", False)),
            str(context.kpl_catalog.path),
        ),
        source_reliability_row(
            "kpl_mood_count",
            "core_stable" if context.stage == "refresh" else "supporting_stable",
            "涨跌家数、涨跌停家数与成交额补强",
            bool(supplement["mood_count"]),
            supplement["mood_count_path"],
        ),
        source_reliability_row(
            "kpl_sentiment_hist",
            "core_stable" if context.stage == "refresh" else "supporting_stable",
            "情绪强弱的历史对照",
            bool(supplement["sentiment_history"]),
            supplement["sentiment_history_path"],
        ),
        source_reliability_row(
            "kpl_radar",
            radar_tier,
            f"盘中事件侧样本归因，coverage_end={radar_coverage_end_time(radar_payload) or '未知'}",
            radar_full_day_ready,
            supplement["radar_path"],
        ),
        source_reliability_row(
            "tushare_minute",
            "supporting_stable",
            "分钟价量与分时结构",
            tushare_ready,
            str(context.tushare_port.path),
        ),
        source_reliability_row(
            "market_intel_sidecar",
            "supporting_stable",
            "盘后资金流、龙虎榜、个股新闻与尾盘结构补充",
            market_intel_ready(context),
            str(context.market_intel.path),
        ),
        source_reliability_row(
            "kpl_disk_review_hist",
            "supporting_stable",
            "盘后情绪与连板结构补充",
            bool(supplement["disk_review"]),
            supplement["disk_review_path"],
        ),
        source_reliability_row(
            "kpl_sector_pankou",
            "supporting_stable",
            "主线板块盘口细节",
            bool(supplement["sector_pankou"]),
            ",".join(supplement["sector_pankou_paths"]),
        ),
        source_reliability_row(
            "kpl_morning_bidding",
            "supporting_stable",
            "集合竞价强度样本",
            bool(supplement["morning_bidding"]),
            supplement["morning_bidding_path"],
        ),
        source_reliability_row(
            "kpl_rise_fall_analysis",
            "supporting_stable",
            "连板和涨跌分析序列",
            bool(supplement["rise_fall_analysis"]["target_date_present"]),
            supplement["rise_fall_analysis_path"],
        ),
        source_reliability_row(
            "kpl_all_sector_interval",
            "experimental",
            "区间榜观察，不进入主结论",
            all_sector_interval_ready(supplement["all_sector_interval"]),
            supplement["all_sector_interval_path"],
        ),
    ]


def build_kpl_supplement(context: ReportContext) -> KPLSupplement:
    warnings: list[str] = []
    disk_review_path = TRACK_PATH / "kaipanla" / f"disk_review_hist_{context.date_key}.json"
    money_hist_path = TRACK_PATH / "kaipanla" / f"money_effect_hist_30_{context.date_key}.json"
    zhangfu_path = TRACK_PATH / "kaipanla" / f"zhangfu_detail_{context.date_key}.json"
    all_sector_interval_path = TRACK_PATH / "kaipanla" / f"all_sector_interval_{context.date_key}.json"
    morning_bidding_path = TRACK_PATH / "kaipanla" / f"morning_bidding_hist_{context.date_key}.json"
    sector_auction_path = TRACK_PATH / "kaipanla" / f"sector_auction_{context.date_key}.json"
    rise_fall_path = TRACK_PATH / "kaipanla" / f"rise_fall_analysis_{context.date_key}.json"
    sharp_withdrawal_path = TRACK_PATH / "kaipanla" / f"sharp_withdrawal_{context.date_key}.json"
    market_capacity_path = TRACK_PATH / "kaipanla" / f"market_capacity_hist_{context.date_key}.json"
    mood_count_path = TRACK_PATH / "kaipanla" / f"mood_count_{context.date_key}.json"
    sentiment_history_path = TRACK_PATH / "kaipanla" / f"sentiment_hist_{context.date_key}.json"
    radar_path = TRACK_PATH / "kaipanla" / f"radar_{context.date_key}.json"
    disk_review = read_json_path(disk_review_path)
    money_hist = read_json_path(money_hist_path)
    zhangfu = read_json_path(zhangfu_path)
    all_sector_interval = read_json_path(all_sector_interval_path)
    morning_bidding = read_json_path(morning_bidding_path)
    sector_auction = read_json_path(sector_auction_path)
    rise_fall = read_json_path(rise_fall_path)
    sharp_withdrawal = read_json_path(sharp_withdrawal_path)
    market_capacity = read_json_path(market_capacity_path)
    mood_count = read_json_path(mood_count_path)
    sentiment_history = read_json_path(sentiment_history_path)
    radar = read_json_path(radar_path)
    if context.stage == "refresh":
        disk_review, disk_review_path = fetch_disk_review_history(context.date_key)
        money_hist, money_hist_path = fetch_money_effect_history(context.date_key)
        zhangfu, zhangfu_path = fetch_zhangfu_detail(context.date_key)
        all_sector_interval, all_sector_interval_path = fetch_all_sector_interval(context.date_key)
        morning_bidding, morning_bidding_path = fetch_morning_bidding_history(context.date_key)
        sector_auction, sector_auction_path = fetch_sector_auction_for_day(context.date_key)
        rise_fall, rise_fall_path = fetch_rise_fall_analysis_history(context.date_key)
        sharp_withdrawal, sharp_withdrawal_path = fetch_sharp_withdrawal_history(context.date_key)
        market_capacity, market_capacity_path = fetch_market_capacity_history(context.date_key)
        mood_count, mood_count_path = fetch_mood_count(context.date_key)
        sentiment_history, sentiment_history_path = fetch_sentiment_history_artifact(context.date_key)
        radar, radar_path = fetch_radar_artifact(context.date_key)

    sector_paths: list[str] = []
    sector_snapshots: list[SectorPankouSnapshot] = []
    sector_stock_auction: list[SectorStockAuctionSnapshot] = []
    plate_map = sector_plate_id_map(context.date_key)
    for row in top_sectors(context.post_review, context.date_key)[:3] if context.stage == "refresh" else []:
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
    if context.stage == "first":
        warnings.append("当前为 19:30 首版，只使用首版允许证据；20:30 refresh-only 证据不进入本版主结论。")
    if not all_sector_interval_ready(all_sector_interval):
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
    if not mood_count:
        warnings.append("KPL MoodNumCount 未返回有效载荷，涨跌家数与涨停家数只能依赖新闻口径。")
    if not sentiment_history:
        warnings.append("KPL ChangeStatistics 历史序列缺失，情绪强弱只能展示静态截面。")
    if not radar:
        warnings.append("KPL Radar 盘中异动摘要缺失，分时结构无法补充事件侧证据。")
    elif not radar_has_full_day_coverage(radar):
        warnings.append(f"KPL Radar 覆盖到 {radar_coverage_end_time(radar) or '未知'}，不足以代表全天盘中事件，只能作为辅助证据。")
    if top_sectors(context.post_review, context.date_key) and not sector_snapshots:
        warnings.append("KPL sector_pankou 未能补齐主线盘口详情，持续性判断缺少板块级换手与主买卖证据。")

    supplement: KPLSupplement = {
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
        "mood_count": summarize_mood_count(mood_count),
        "mood_count_path": str(mood_count_path),
        "sentiment_history": summarize_sentiment_history(sentiment_history, context.date_key),
        "sentiment_history_path": str(sentiment_history_path),
        "radar_digest": summarize_radar_digest(radar),
        "radar_path": str(radar_path),
        "sector_concepts": build_sector_concept_groups(context),
        "source_reliability": [],
        "deterministic_baseline_ready": False,
        "degradation_level": "unknown",
        "warnings": warnings,
    }
    source_reliability = build_source_reliability_rows(context, supplement)
    supplement["source_reliability"] = source_reliability
    supplement["deterministic_baseline_ready"] = deterministic_baseline_ready(source_reliability)
    core_missing = [row["label"] for row in source_reliability if row["tier"] == "core_stable" and not row["ready"]]
    supporting_missing = [row["label"] for row in source_reliability if row["tier"] == "supporting_stable" and not row["ready"]]
    if core_missing:
        supplement["degradation_level"] = "degraded"
    elif supporting_missing or warnings:
        supplement["degradation_level"] = "partial_success"
    else:
        supplement["degradation_level"] = "ready"
    if not supplement["deterministic_baseline_ready"]:
        warnings.append("数据港确定性主干未全部就绪，本次复盘必须按降级口径阅读。")
    return supplement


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
    sector_rows = top_sectors(context.post_review, context.date_key)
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


def diffusion_directions(context: ReportContext, supplement: KPLSupplement, limit: int) -> list[DiffusionDirection]:
    sector_rows = ranked_sector_rows(context, supplement)
    if len(sector_rows) < 2:
        return []

    strongest_sector = str(sector_rows[0]["name"])
    sector_count_map = {str(row["name"]): int(row["count"]) for row in sector_rows}
    profile = theme_bridge_profile(strongest_sector)
    preferred_sectors = tuple(str(item) for item in profile.get("preferred_sectors", ()))
    bridge_keywords = tuple(str(item) for item in profile.get("bridge_keywords", ()))
    sector_weights = {
        str(key): int(value) for key, value in dict(profile.get("sector_weights", {})).items()
    }
    concept_map = concept_strength_map(supplement)
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    sector_stock_auction_by_name = {row["name"]: row for row in supplement.get("sector_stock_auction", [])}

    directions: list[DiffusionDirection] = []
    for row in sector_rows[1:6]:
        name = str(row["name"])
        reasons: list[str] = [f"联合评分 {row['joint_score']:.1f}", f"涨停家数 {row['count']}"]
        score = row["joint_score"] * 0.4 + float(row["count"]) * 2.0
        if name in preferred_sectors:
            score += float(sector_weights.get(name, 10))
            reasons.append("位于主线预设承接方向")

        keyword_hits = bridge_keyword_hits(name, bridge_keywords)
        if keyword_hits > 0:
            score += float(keyword_hits * 12)
            reasons.append(f"命中主线桥接关键词 {keyword_hits} 个")

        concept_strength = concept_map.get(name, 0.0)
        if concept_strength > 0:
            score += min(concept_strength / 10.0, 18.0)
            reasons.append(f"细分概念强度 {concept_strength:.0f}")

        sector_pankou = sector_pankou_by_name.get(name)
        if sector_pankou is not None:
            if sector_pankou["main_net"] > 0:
                score += min(sector_pankou["main_net"] / 100_000_000.0, 20.0)
                reasons.append(f"主买净额 {format_amount(sector_pankou['main_net'])}")
            breadth = sector_pankou["up_count"] - sector_pankou["down_count"]
            if breadth > 0:
                score += min(float(breadth) * 0.04, 10.0)
                reasons.append(
                    f"上涨家数优势 {sector_pankou['up_count'] - sector_pankou['down_count']}"
                )

        sector_stock_auction = sector_stock_auction_by_name.get(name)
        if sector_stock_auction is not None:
            positive_rows = [item for item in sector_stock_auction["rows"] if item["auction_pct"] > 0]
            if positive_rows:
                score += min(float(len(positive_rows)) * 2.5, 10.0)
                reasons.append(f"竞价承接样本 {len(positive_rows)}/{len(sector_stock_auction['rows'])}")

        direction_type = "承接扩散方向" if score >= 60 else "次级观察方向"
        directions.append(
            {
                "sector_name": name,
                "score": score,
                "direction_type": direction_type,
                "reasons": reasons[:4],
            }
        )

    ordered = sorted(directions, key=lambda row: (row["score"], sector_count_map.get(row["sector_name"], 0)), reverse=True)
    return ordered[:limit]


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


def classify_market_strength(close_summary: CloseSummary, supplement: KPLSupplement) -> MarketStrengthSummary:
    sh_pct = parse_pct_text(close_summary["sh_pct"])
    sz_pct = parse_pct_text(close_summary["sz_pct"])
    cy_pct = parse_pct_text(close_summary["cy_pct"])
    index_avg_pct = round((sh_pct + sz_pct + cy_pct) / 3.0, 2)
    up_count = safe_int(close_summary["up_count"], 0)
    down_count = safe_int(close_summary["down_count"], 0)
    breadth_ratio = round(up_count / down_count, 2) if down_count else 0.0
    disk_review = supplement.get("disk_review", {}).get("info", {})
    kpl_strength = safe_float(disk_review.get("strong") if isinstance(disk_review, dict) else None, 50.0)

    score = 50.0 + index_avg_pct * 18.0 + (breadth_ratio - 1.0) * 18.0 + (kpl_strength - 50.0) * 0.25
    if index_avg_pct <= -0.8 and breadth_ratio < 0.7:
        score -= 12.0
    if index_avg_pct >= 0.8 and breadth_ratio > 1.3:
        score += 10.0
    bounded_score = max(0.0, min(100.0, round(score, 1)))

    if bounded_score >= 72.0:
        label = "强"
    elif bounded_score >= 58.0:
        label = "偏强"
    elif bounded_score >= 45.0:
        label = "中性"
    elif bounded_score >= 30.0:
        label = "偏弱"
    else:
        label = "弱"

    return {
        "label": label,
        "score": bounded_score,
        "index_avg_pct": index_avg_pct,
        "breadth_ratio": breadth_ratio,
        "kpl_strength": kpl_strength,
        "drivers": [
            f"三大指数均值 {index_avg_pct:+.2f}%",
            f"上涨/下跌比 {breadth_ratio:.2f}",
            f"KPL盘后强度 {kpl_strength:.0f}/100",
        ],
    }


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
    if MARKET_PROXY_CODE in code_counts:
        proxy_code = MARKET_PROXY_CODE
    else:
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
    emotion = read_dict(context.emotion_phase)
    emotion_phase = str(emotion.get("emotion_phase", "未知"))
    profit_pct = money_effect(context.post_review).get("profit_pct", "未知")
    sector_rows = top_sectors(context.post_review, context.date_key)
    top_names = [str(row.get("name", "")) for row in sector_rows[:3] if row.get("name")]
    market_strength = classify_market_strength(close_summary, supplement)

    first_line = (
        f"{iso_date(context.date_key)} 的市场强度为{market_strength['label']}，"
        f"沪指 {close_summary['sh_pct']}、深成指 {close_summary['sz_pct']}、创业板指 {close_summary['cy_pct']}，"
        f"成交额 {close_summary['turnover']}；定性依据：{'; '.join(market_strength['drivers'])}。"
    )
    second_line = (
        f"热点集中在 {', '.join(top_names) if top_names else '主线未识别'}，情绪阶段为 {emotion_phase}，"
        f"赚钱效应 {profit_pct}% 。"
    )
    disk_review = supplement.get("disk_review", {}).get("info", {})
    if isinstance(disk_review, dict) and disk_review.get("strong"):
        second_line = (
            second_line.rstrip("。")
            + f"，KPL 盘后综合强度 {disk_review.get('strong')}/100，结论 `{sanitize_review_phrase(disk_review.get('sign', '未知'))}`。"
        )
    if warning_messages:
        third_line = f"需要保留一层谨慎：{warning_messages[0].rstrip('。')}。"
    else:
        third_line = "数据港没有发现会直接推翻盘后结论的硬性缺口。"
    return [first_line, second_line, third_line]


def sanitize_review_phrase(text: Any) -> str:
    return str(text).replace("入场", "参与").replace("出场", "退出观察")


def build_data_health_lines(context: ReportContext, supplement: KPLSupplement) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    summary_rows: list[str] = []
    data_port_summary = read_dict(context.data_port_summary)
    tushare_summary = read_dict(context.tushare_port).get("rt_min_daily_summary", {})
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})
    kpl_catalog_summary = catalog_summary(context)
    a_stock_summary = a_stock_sidecar_summary(context)
    serve_shadow = serve_shadow_summary(context)

    tushare_ready = bool(read_dict(context.tushare_port).get("summary", {}).get("read_only_port_ready", False))
    tushare_freshness = str(tushare_summary.get("freshness_class", "unknown"))
    latest_time = str(tushare_summary.get("latest_time", ""))
    summary_rows.append(
        f"Tushare minute：`{'ready' if tushare_ready else 'not_ready'}`，freshness=`{tushare_freshness}`，latest=`{latest_time or '未知'}`。"
    )
    summary_rows.append("复盘可复现性：主结论只读取带日期的冻结产物，不混入当前态 `yoga_state` / `market_regime`。")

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
    reliability_counts = source_tier_counts(supplement["source_reliability"])
    summary_rows.append(
        "确定性数据源："
        f"stage=`{context.stage}`，"
        f"baseline=`{'ready' if supplement['deterministic_baseline_ready'] else 'not_ready'}`，"
        f"degradation=`{supplement['degradation_level']}`，"
        f"core_stable=`{reliability_counts['core_stable']}`，"
        f"supporting_stable=`{reliability_counts['supporting_stable']}`，"
        f"experimental=`{reliability_counts['experimental']}`。"
    )
    summary_rows.append(
        f"KPL 盘后补强：DiskReview path=`{supplement['disk_review_path']}`；"
        f"sector_pankou 样本数=`{len(supplement['sector_pankou'])}`；"
        f"morning_bidding 样本数=`{len(supplement['morning_bidding'])}`；"
        f"sector_auction_ready=`{bool(supplement['sector_auction'])}`；"
        f"rise_fall_ready=`{bool(supplement['rise_fall_analysis']['target_date_present'])}`；"
        f"sharp_withdrawal 样本数=`{len(supplement['sharp_withdrawal'])}`；"
        f"market_capacity_ready=`{bool(supplement['market_capacity']['yclnstr'])}`；"
        f"all_sector_interval_ready=`{all_sector_interval_ready(supplement['all_sector_interval'])}`。"
    )
    market_intel_payload = market_intel_dict(context)
    if market_intel_payload:
        summary_rows.append(
            "MarketIntel sidecar："
            f"highlights=`{len(market_intel_highlights(context))}`，"
            f"key_stocks=`{len(market_intel_payload.get('key_stocks', [])) if isinstance(market_intel_payload.get('key_stocks'), list) else 0}`，"
            f"dragon_tiger=`{len(market_intel_payload.get('dragon_tiger', [])) if isinstance(market_intel_payload.get('dragon_tiger'), list) else 0}`，"
            f"minute_kline_digest=`{len(market_intel_payload.get('minute_kline_digest', [])) if isinstance(market_intel_payload.get('minute_kline_digest'), list) else 0}`。"
        )
    if kpl_catalog_summary:
        summary_rows.append(
            "KPL catalog shadow："
            f"contract_ok=`{kpl_catalog_summary.get('catalog_contract_ok', False)}`，"
            f"interface_total=`{kpl_catalog_summary.get('interface_total', 0)}`，"
            f"supporting=`{kpl_catalog_summary.get('supporting_count', 0)}`，"
            f"evidence_intraday=`{kpl_catalog_summary.get('evidence_intraday_count', 0)}`，"
            f"evidence_postclose=`{kpl_catalog_summary.get('evidence_postclose_count', 0)}`，"
            f"external=`{kpl_catalog_summary.get('external_count', 0)}`。"
        )
        postclose_labels = catalog_layer_labels(context, "evidence_postclose")
        external_labels = catalog_layer_labels(context, "external")
        if postclose_labels:
            summary_rows.append(
                "KPL catalog postclose shadow："
                + "、".join(postclose_labels[:5])
                + (" 等" if len(postclose_labels) > 5 else "")
                + "。"
            )
        if external_labels:
            summary_rows.append(
                "KPL catalog external shadow："
                + "、".join(external_labels[:4])
                + (" 等" if len(external_labels) > 4 else "")
                + "。"
            )
    if a_stock_summary:
        summary_rows.append(
            "a-stock-data shadow："
            f"contract_ok=`{a_stock_summary.get('sidecar_contract_ok', False)}`，"
            f"ready=`{a_stock_summary.get('ready_count', 0)}`，"
            f"degraded=`{a_stock_summary.get('degraded_count', 0)}`，"
            f"failed=`{a_stock_summary.get('failed_count', 0)}`。"
        )
        ready_labels = a_stock_sidecar_ready_labels(context)
        degraded_labels = a_stock_sidecar_degraded_labels(context)
        if ready_labels:
            summary_rows.append(
                "a-stock-data ready shadow："
                + "、".join(ready_labels[:4])
                + (" 等" if len(ready_labels) > 4 else "")
                + "。"
            )
        if degraded_labels:
            summary_rows.append(
                "a-stock-data degraded shadow："
                + "、".join(degraded_labels[:4])
                + (" 等" if len(degraded_labels) > 4 else "")
                + "。"
            )
        summary_rows.extend(a_stock_sidecar_family_lines(context))
    if serve_shadow:
        summary_rows.append(
            "serve-shadow catalog："
            f"ready=`{serve_shadow.get('ready_shadow_count', 0)}`，"
            f"degraded=`{serve_shadow.get('degraded_shadow_count', 0)}`，"
            f"catalog_only=`{serve_shadow.get('catalog_only_count', 0)}`，"
            f"missing_runtime=`{serve_shadow.get('missing_runtime_evidence_count', 0)}`。"
        )

    if not kpl_live_ready and kpl_closed_ready:
        warnings.append("KPL HTTP 当天盘中 live 就绪不足，但盘后 same-day-closed 证据完整，因此盘后复盘可信、盘中归因需保留。")
    if not tushare_ready:
        warnings.append("Tushare minute 未达到 ready 状态，分钟结构结论需要降低置信度。")
    if not kpl_payload_ready:
        warnings.append("KPL HTTP 连 payload 都不稳定，主线和持续性判断要显式降级。")
    if context.kpl_catalog.exists and not bool(kpl_catalog_summary.get("catalog_contract_ok", False)):
        warnings.append("KPL catalog shadow 契约未通过，数据港目录层暂时只能旁路阅读，不能提升为稳定 serve 依据。")
    if context.a_stock_sidecar.exists and not bool(a_stock_summary.get("sidecar_contract_ok", False)):
        warnings.append("a-stock-data sidecar 契约未通过，当前只能保留为外部补强观察层，不能提升为稳定 serve 依据。")
    if not context.market_intel.exists:
        warnings.append(f"MarketIntel sidecar 缺失，已按零证据降级运行；预期路径 {context.market_intel.path}")
    if context.market_intel.exists and not market_intel_highlights(context):
        warnings.append("MarketIntel sidecar 已存在但未生成高价值摘要，本次只保留原始数据港主干。")
    warnings.extend(supplement.get("warnings", []))

    return (summary_rows, warnings)


def build_sector_groups(close_summary: CloseSummary, context: ReportContext, supplement: KPLSupplement) -> dict[str, list[str]]:
    sector_rows = ranked_sector_rows(context, supplement)
    strongest = [f"{row['name']}({row['count']}只)" for row in sector_rows[:1]]
    secondary = [f"{row['name']}({row['count']}只)" for row in sector_rows[1:3]]
    rotation = [f"{row['name']}({row['count']}只)" for row in sector_rows[3:6]]
    fading = close_summary["lagging_sectors"][:4]
    return {
        "strongest": strongest,
        "secondary": secondary,
        "rotation": rotation,
        "fading": fading,
    }


def continuation_candidates(context: ReportContext, supplement: KPLSupplement) -> list[ContinuationCandidate]:
    sector_rows = ranked_sector_rows(context, supplement)
    emotion = read_dict(context.emotion_phase)
    money = money_effect(context.post_review)
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    candidates: list[ContinuationCandidate] = []
    for row in sector_rows[:3]:
        name = str(row["name"])
        count = int(row["count"])
        reasons: list[str] = [f"当日涨停家数 {count} 只"]
        if "算力" in name or "芯片" in name or "通信" in name:
            reasons.append("与硬科技主线共振")
        if "电力" in name or "电网" in name or "电源" in name:
            reasons.append("算电协同/电力扩散仍在加强")
        classification = "待验证候选"
        evidence_tier = "core_stable"
        confidence = 0.45
        risk = "若次日高开后炸板增多，持续性会明显减弱"
        anchor = "观察竞价后 30 分钟同题材是否继续扩板"
        if str(emotion.get("emotion_phase", "")) == "回暖" and float(money.get("profit_pct", 0.0)) >= 60:
            reasons.append("情绪回暖且赚钱效应不差")
        sector_pankou = sector_pankou_by_name.get(name)
        if sector_pankou is not None:
            evidence_tier = "supporting_stable"
            reasons.append(f"板块换手 {sector_pankou['turnover_pct']:.2f}%")
            if sector_pankou["main_net"] > 0:
                reasons.append(f"主买净额 {format_amount(sector_pankou['main_net'])}")
            else:
                reasons.append(f"主买净额 {format_amount(sector_pankou['main_net'])}")
            if sector_pankou["up_count"] > sector_pankou["down_count"]:
                reasons.append(
                    f"板块上涨家数 {sector_pankou['up_count']} > 下跌家数 {sector_pankou['down_count']}"
                )
            else:
                reasons.append(
                    f"板块上涨家数 {sector_pankou['up_count']} <= 下跌家数 {sector_pankou['down_count']}"
                )
                risk = "若板块上涨家数优势不足或主买净额翻负，持续性更容易弱化"
            if sector_pankou["main_net"] > 0 and sector_pankou["up_count"] >= sector_pankou["down_count"]:
                classification = "延续候选"
                confidence = 0.68 if count >= 8 else 0.58
            elif sector_pankou["main_net"] > 0 or sector_pankou["up_count"] >= sector_pankou["down_count"]:
                classification = "分歧候选"
                confidence = 0.45
            else:
                classification = "风险候选"
                confidence = 0.30
            anchor = "观察次日板块主买净额与上涨家数优势能否继续维持"
        candidates.append(
            {
                "name": name,
                "classification": classification,
                "evidence_tier": evidence_tier,
                "confidence": confidence,
                "reason": "；".join(reasons),
                "risk": risk,
                "anchor": anchor,
                "confirm_condition": {
                    "09:45": "同题材涨停家数不低于前日核心样本的一半，且核心股未出现批量炸板。",
                    "10:30": "板块主买净额维持为正，上涨家数不低于下跌家数。",
                    "close": "收盘涨停家数维持前三梯队，且高标或容量核心至少保留一个强承接样本。",
                },
                "invalidate_condition": {
                    "09:45": "高开后快速炸板扩散，或核心样本低于预期且无回封。",
                    "10:30": "板块主买净额转负，且下跌家数显著多于上涨家数。",
                    "close": "收盘退出涨停主线前三，或冲高回落风险样本扩散到同题材。",
                },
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


def signal_is_entry_action(signal: dict[str, Any]) -> bool:
    return signal_action_text(signal) in {"BUY", "ADD", "ENTRY", "AUTO_PASS"}


def pick_signal_candidate(signal_tracking: LoadedArtifact, bucket: str) -> dict[str, Any] | None:
    rows = normalized_signal_rows(signal_tracking)
    if not rows:
        return None

    if bucket == "success":
        candidates = [
            row
            for row in rows
            if signal_is_entry_action(row)
            and ("达标" in str(row.get("tracking_note", "")) or str(row.get("tracking_status", "")) == "RAW_WIN")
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
            if signal_is_entry_action(row)
            and ("未达标" in str(row.get("tracking_note", "")) or str(row.get("tracking_status", "")) == "RAW_LOSS")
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


def pick_representative_stock_name(context: ReportContext, supplement: KPLSupplement, sector_row: dict[str, Any]) -> str:
    stocks = [str(item) for item in sector_row.get("stocks", []) if str(item)]
    if not stocks:
        return str(sector_row.get("name", "未知样本"))
    perf_names = {row["name"] for row in limitup_perf_rows(context.date_key)}
    for stock_name in stocks:
        if find_auction_row_by_name(supplement, stock_name) is not None:
            return stock_name
    for stock_name in stocks:
        if stock_name in perf_names:
            return stock_name
    return representative_stock_name(sector_row)


def auction_evidence_text(row: MorningBiddingRow | None) -> str:
    if row is None:
        return "当前 KPL 竞价采集口是榜单/排序样本，不覆盖全市场逐股明细；未匹配到该股日期竞价行，只能用收盘生态替代竞价归因。"
    board_text = f"，板型 `{row['board_text']}`" if row["board_text"] else ""
    return (
        f"KPL 竞价明细显示竞价涨幅 {row['auction_pct']:+.2f}% 、"
        f"竞价净额 {format_amount(row['auction_net'])} 、竞价换手 {row['auction_turnover_pct']:.2f}%{board_text}。"
    )


def build_key_samples(context: ReportContext, supplement: KPLSupplement) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    sector_rows = ranked_sector_rows(context, supplement)
    used_names: set[str] = set()

    if sector_rows:
        first = sector_rows[0]
        anchor_sample = best_anchor_sample(context, supplement, first)
        top_anchor_candidates = anchor_candidates(context, supplement, first, 3)
        if anchor_sample is not None:
            samples.append(anchor_sample)
            used_names.add(str(anchor_sample["name"]))
            if len(top_anchor_candidates) > 1:
                compare_text = "；".join(
                    f"{row['name']} score={row['score']:.1f} 板型=`{row['board_text']}`"
                    for row in top_anchor_candidates
                )
                samples.append(
                    {
                        "name": f"{first['name']} 锚候选梯队",
                        "role": "锚候选对比",
                        "trigger": f"最强主线 `{first['name']}` 内部按 `连板/竞价/盘口/换手` 做候选排序。",
                        "intraday": compare_text,
                        "close": "首位样本作为主锚，后两位作为次级备选；若主锚次日弱于预期，优先检查备选是否接力。",
                    }
                )
        else:
            strongest_name = pick_representative_stock_name(context, supplement, first)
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
            second_name = pick_representative_stock_name(context, supplement, continuation_sector)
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
                    "历史动作已脱敏；"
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
                    "历史动作已脱敏；"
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


def mark_samples_post_close_evaluation(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    truth_roles = set(REVIEW_TRUTH_SAMPLE_ROLES)
    candidate_roles = set(REVIEW_CANDIDATE_SAMPLE_ROLES)
    marked: list[dict[str, Any]] = []
    for sample in samples:
        role = str(sample.get("role", ""))
        if role in truth_roles:
            trust_level = "L_TRUTH"
        elif role in candidate_roles:
            trust_level = "L_CANDIDATE"
        else:
            raise ValueError(f"unknown review sample role: {role}")
        marked.append(
            {
                **sample,
                "trust_level": trust_level,
                "post_close_evaluation_only": True,
                "truth_loop_eligible": False,
            }
        )
    return marked


def scenario_benefit_sectors(context: ReportContext, supplement: KPLSupplement) -> list[str]:
    sector_pankou_by_name = {row["name"]: row for row in supplement.get("sector_pankou", [])}
    benefits: list[str] = []
    for row in ranked_sector_rows(context, supplement)[:5]:
        name = str(row["name"])
        sector_pankou = sector_pankou_by_name.get(name)
        if sector_pankou is None:
            continue
        if sector_pankou["main_net"] > 0 and sector_pankou["up_count"] >= sector_pankou["down_count"]:
            benefits.append(name)
    return benefits


def build_scenarios(context: ReportContext, supplement: KPLSupplement) -> list[dict[str, str]]:
    benefits = scenario_benefit_sectors(context, supplement)
    benefit_text = "、".join(benefits) if benefits else "无明确板块，优先观察高辨识度核心样本"
    if benefits:
        main_description = f"满足主买净额和上涨家数过滤的方向为 `{benefit_text}`，主情景只在次日早盘确认后成立。"
        strong_description = f"如果创业板强势延续，资金优先观察 `{benefit_text}` 内部的容量中军和辨识度核心。"
    else:
        main_description = "当前没有板块同时满足主买净额为正和上涨家数优势，主情景只能按高辨识度核心样本观察。"
        strong_description = "即使指数或创业板修复，也需要次日早盘重新筛出满足资金和宽度条件的受益方向。"

    main_scenario = {
        "label": "主情景",
        "description": main_description,
        "trigger": "竞价后 30 分钟内最强主线仍能扩板，且成交额维持在高位，没有明显炸板潮。",
        "benefit": benefit_text,
        "risk": "猪肉、白酒等逆主线防御方向，或高位纯情绪补涨股",
        "note": "benefit 只纳入主买净额为正且上涨家数不弱于下跌家数的板块。",
    }
    strong_scenario = {
        "label": "强情景",
        "description": strong_description,
        "trigger": "创业板继续走强，连板晋级率不低于前一日，且核心容量股高开后不被快速兑现。",
        "benefit": benefit_text,
        "risk": "低位无辨识度跟风、纯消息套利票",
        "note": "强情景需要次日早盘重新确认，不把今日强度直接外推。",
    }
    weak_note = (
        "如果 `KPL HTTP` live 证据继续不足，盘中归因会更模糊；一旦早盘出现高开低走和连板反馈转弱，"
        "更可能演化成强分歧日。"
    )
    weak_scenario = {
        "label": "弱情景",
        "description": "指数强、题材弱，或者主线冲高后快速分歧，赚钱效应重新向少数核心票集中。",
        "trigger": "早盘 30 分钟内最强主线扩板失败，炸板率明显抬升，成交额不再放大。",
        "benefit": "高辨识度核心龙头，少数有业绩或政策支撑的容量票",
        "risk": "高位无承接补涨、主买净额转负且下跌家数占优的板块",
        "note": weak_note,
    }
    return [main_scenario, strong_scenario, weak_scenario]


def build_watchlist(context: ReportContext, close_summary: CloseSummary, supplement: KPLSupplement) -> list[str]:
    sector_rows = ranked_sector_rows(context, supplement)
    watch_items: list[str] = []
    if sector_rows:
        first = sector_rows[0]
        watch_items.append(f"最强主线 `{first['name']}` 开盘 30 分钟是否还能继续扩板，至少关注是否保住前一日板块热度。")
    if len(sector_rows) > 1:
        second = sector_rows[1]
        watch_items.append(f"次强主线 `{second['name']}` 能否在龙头分歧时承接住资金，决定持续性是轮动还是退潮。")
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
        context.kpl_catalog,
        context.kpl_emotion_shadow,
        context.a_stock_sidecar,
        context.data_port_serve_shadow,
        context.kpl_macro_flow_shadow,
        context.kpl_theme_dragon_shadow,
        context.emotion_phase,
        context.signal_tracking,
        context.post_market_news,
        context.market_intel,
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
        ("kpl_mood_count", supplement["mood_count_path"]),
        ("kpl_sentiment_hist", supplement["sentiment_history_path"]),
        ("kpl_radar", supplement["radar_path"]),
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


def evening_data_cutoff(context: ReportContext) -> str:
    return f"{iso_date(context.date_key)}T15:00:00+08:00"


def latest_manual_position_snapshot(date_key: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in sorted(TRACK_PATH.glob("manual_position_snapshot_*.json")):
        assert_review_input_allowed(path, "manual_position_snapshot")
        payload = read_json_path(path)
        snapshot_date = str(payload.get("snapshot_date", ""))
        if snapshot_date <= date_key:
            candidates.append((snapshot_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], str(item[1])))[1]


def build_evening_position_section(context: ReportContext) -> dict[str, Any]:
    snapshot_path = latest_manual_position_snapshot(context.date_key)
    if snapshot_path is None:
        return disabled_position_section()
    payload = read_json_path(snapshot_path)
    rows = payload.get("positions") if isinstance(payload.get("positions"), list) else []
    items: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        quantity = int(safe_float(row.get("quantity"), 0.0))
        if quantity <= 0:
            continue
        items.append(
            {
                "code": str(row.get("ts_code", "")).strip().upper(),
                "name": str(row.get("name", "")),
                "quantity": quantity,
                "available_quantity": int(safe_float(row.get("available_quantity"), 0.0)),
                "cost_price": round(safe_float(row.get("cost_price"), 0.0), 3),
                "current_price": round(safe_float(row.get("current_price"), 0.0), 3),
                "market_value": round(safe_float(row.get("market_value"), 0.0), 2),
                "floating_pnl": round(safe_float(row.get("floating_pnl"), 0.0), 2),
                "floating_pnl_pct": round(safe_float(row.get("floating_pnl_pct"), 0.0), 3),
            }
        )
    return {
        "enabled": bool(items),
        "trust_level": ReviewTrustLevel.L_BROKER.value if items else None,
        "source_path": str(snapshot_path),
        "source_trade_date": str(payload.get("snapshot_date", "")),
        "items": items,
        "snapshot": {
            "source": str(payload.get("source", "")),
            "read_only": bool(payload.get("read_only")),
            "trading_chain_connected": bool(payload.get("trading_chain_connected")),
            "positions_json_updated": bool(payload.get("positions_json_updated")),
        },
        "warning": "账户持仓快照只作复盘上下文，不写入 truth_loop、watchlist 或当前态持仓文件。",
    }


def build_evening_position_lines(position_section: dict[str, Any]) -> list[str]:
    if not bool(position_section.get("enabled")):
        return ["账户持仓快照：`DISABLED`，reason=`no_trusted_position_source`。"]
    rows = position_section.get("items") if isinstance(position_section.get("items"), list) else []
    lines = [
        f"账户持仓快照：trust=`{position_section.get('trust_level')}`，date=`{position_section.get('source_trade_date', '未知')}`。",
        str(position_section.get("warning", "")),
    ]
    for row in rows:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"`{row.get('name')}`(`{row.get('code')}`)：数量=`{row.get('quantity')}`，"
            f"可用=`{row.get('available_quantity')}`，成本=`{row.get('cost_price')}`，"
            f"现价=`{row.get('current_price')}`，浮动盈亏=`{row.get('floating_pnl')}` / `{row.get('floating_pnl_pct'):+.3f}%`。"
        )
    return lines


def build_evening_input_sources(
    context: ReportContext,
    supplement: KPLSupplement,
    position_section: dict[str, Any],
) -> list[dict[str, Any]]:
    cutoff = evening_data_cutoff(context)
    source_specs: list[tuple[str, ReviewTrustLevel, LoadedArtifact, str]] = [
        ("kpl_post_review.close_truth", ReviewTrustLevel.L_TRUTH, context.post_review, "ok" if context.post_review.exists else "missing"),
        ("post_market_news.close_truth", ReviewTrustLevel.L_TRUTH, context.post_market_news, "ok" if context.post_market_news.exists else "missing"),
        ("tushare.minute_market_proxy", ReviewTrustLevel.L_MARKET_AGG, context.tushare_port, "ok" if context.tushare_port.exists else "missing"),
        ("kpl_http.postclose_market", ReviewTrustLevel.L_MARKET_AGG, context.kpl_http_port, "ok" if context.kpl_http_port.exists else "missing"),
        ("market_intel.review_context", ReviewTrustLevel.L_SHADOW, context.market_intel, "ok" if context.market_intel.exists else "missing"),
        ("signal_tracking.read_only_replay", ReviewTrustLevel.L_CANDIDATE, context.signal_tracking, "ok" if context.signal_tracking.exists else "missing"),
    ]
    sources = [
        trusted_source_to_dict(
            trusted_source_from_artifact(
                source_id,
                trust_level,
                cutoff,
                artifact.generated_at or cutoff,
                artifact.path,
                read_dict(artifact),
                health,
            )
        )
        for source_id, trust_level, artifact, health in source_specs
    ]
    if supplement.get("radar_digest"):
        sources.append(
            trusted_source_to_dict(
                trusted_source_from_artifact(
                    "kpl_radar.read_only_replay",
                    ReviewTrustLevel.L_CANDIDATE,
                    radar_coverage_end_time(read_json_path(Path(supplement["radar_path"]))) or cutoff,
                    file_generated_at(Path(supplement["radar_path"])) or cutoff,
                    Path(supplement["radar_path"]),
                    read_json_path(Path(supplement["radar_path"])),
                    "ok" if radar_has_full_day_coverage(read_json_path(Path(supplement["radar_path"]))) else "degraded",
                )
            )
        )
    if bool(position_section.get("enabled")):
        path = Path(str(position_section.get("source_path", "")))
        sources.append(
            trusted_source_to_dict(
                trusted_source_from_artifact(
                    "account_position_snapshot.read_only",
                    ReviewTrustLevel.L_BROKER,
                    str(position_section.get("source_trade_date") or cutoff),
                    file_generated_at(path) or cutoff,
                    path,
                    {"rows": position_section.get("items", [])},
                    "ok",
                )
            )
        )
    return sources


def build_evening_source_trust_summary(input_sources: list[dict[str, Any]]) -> dict[str, int]:
    summary = {level.value: 0 for level in ReviewTrustLevel}
    for source in input_sources:
        trust_level = str(source.get("trust_level", ""))
        if trust_level in summary:
            summary[trust_level] += 1
    return summary


def disabled_position_section() -> dict[str, Any]:
    return {
        "enabled": False,
        "disabled_reason": "no_trusted_position_source",
        "trust_level": None,
        "items": [],
    }


def disabled_watch_section() -> dict[str, Any]:
    return {
        "enabled": False,
        "disabled_reason": "no_user_confirmed_watchlist",
        "trust_level": None,
        "items": [],
    }


def anchor_id(context: ReportContext, name: str, rank: int) -> str:
    safe_name = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", name).strip("_") or "unknown"
    return f"anc_{context.date_key}_{rank}_{safe_name}"


def build_evening_anchor_sections(
    context: ReportContext,
    sector_rows: list[dict[str, Any]],
    diffusion: list[DiffusionDirection],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    full_day_anchors: list[dict[str, Any]] = []
    for rank, row in enumerate(sector_rows[:3], start=1):
        name = str(row.get("name", "未知主线"))
        full_day_anchors.append(
            {
                "anchor_id": anchor_id(context, name, rank),
                "rank": rank,
                "scope": "theme",
                "theme": name,
                "representative_code": None,
                "representative_role": "theme_proxy_only",
                "strength_score": float(row.get("joint_score", 0.0)),
                "evidence_refs": ["kpl_post_review.close_truth", "post_market_news.close_truth"],
                "data_cutoff": evening_data_cutoff(context),
                "trust_level": "L_TRUTH",
                "frozen_at": evening_data_cutoff(context),
            }
        )
    full_day_section = {
        "enabled": bool(full_day_anchors),
        "trust_level": "L_TRUTH" if full_day_anchors else None,
        "evaluation_window": "09:30-15:00",
        "warning": "全天真值锚是收盘后口径，只用于复盘评估，禁止作为盘中已知信号写入 truth_loop。",
        "anchors": full_day_anchors,
    }
    observable_section = {
        "enabled": False,
        "disabled_reason": "no_frozen_intraday_observable_anchor",
        "trust_level": None,
        "evaluation_window": "09:30-14:57",
        "warning": "尚未落盘 14:57 冻结锚，不能用收盘真值反推盘中可观察最强锚。",
        "anchors": [],
    }
    groups: list[dict[str, Any]] = []
    anchor_by_theme = {row["theme"]: row["anchor_id"] for row in full_day_anchors}
    for item in diffusion:
        theme = str(item["sector_name"])
        anchor_ref = anchor_by_theme.get(theme)
        if not anchor_ref:
            continue
        groups.append(
            {
                "anchor_ref": anchor_ref,
                "diffusion_rule": "post_close_evaluation_only",
                "items": [
                    {
                        "code": None,
                        "role": item["direction_type"],
                        "theme": theme,
                        "trust_level": "L_CANDIDATE",
                        "evidence_refs": ["kpl_post_review.close_truth"],
                        "data_cutoff": evening_data_cutoff(context),
                        "expires_at": f"{iso_date(context.date_key)}T23:59:59+08:00",
                        "anchor_ref_required": True,
                        "reason": "；".join(item["reasons"]),
                    }
                ],
            }
        )
    diffusion_section = {
        "enabled": bool(groups),
        "trust_level": "L_CANDIDATE" if groups else None,
        "warning": "扩散候选是评估用候选池，非持仓、非确认观察，禁止据此交易。",
        "groups": groups,
        "orphan_diffusion_blocked": True,
    }
    return (observable_section, full_day_section, diffusion_section)


def build_evening_gate_decisions(
    supplement: KPLSupplement,
    observable_anchor_section: dict[str, Any],
    full_day_anchor_section: dict[str, Any],
    diffusion_section: dict[str, Any],
    position_section: dict[str, Any],
) -> dict[str, Any]:
    market_level = "ready" if supplement["deterministic_baseline_ready"] else "degraded"
    position_enabled = bool(position_section.get("enabled"))
    abstain_reasons = ["user_confirmed_watchlist_empty", "no_frozen_intraday_anchor"]
    if not position_enabled:
        abstain_reasons.insert(0, "no_trusted_position_source")
    return {
        "market_level": market_level,
        "theme_level": market_level,
        "stock_watch": "disabled",
        "position_replay": "account_position_snapshot_available" if position_enabled else "disabled_no_source",
        "truth_loop_eligible": False,
        "push_allowed": supplement["deterministic_baseline_ready"],
        "strongest_anchor": "ready_truth_only" if full_day_anchor_section["enabled"] else "abstain",
        "intraday_observable_anchor": "disabled_no_frozen_intraday_anchor"
        if not observable_anchor_section["enabled"]
        else "ready",
        "diffusion_targets": "ready_evaluation_only" if diffusion_section["enabled"] else "disabled_no_anchor",
        "abstain_reasons": abstain_reasons,
    }


def evening_no_future_function_check(
    observable_anchor_section: dict[str, Any],
    full_day_anchor_section: dict[str, Any],
) -> bool:
    return (
        not bool(observable_anchor_section.get("enabled", False))
        and str(full_day_anchor_section.get("trust_level", "")) == "L_TRUTH"
    )


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        file_obj.write(text)
        tmp_name = file_obj.name
    Path(tmp_name).replace(path)


def render_markdown(context: ReportContext) -> tuple[str, dict[str, Any], list[str]]:
    supplement = build_kpl_supplement(context)
    close_summary = enrich_close_summary_from_kpl(find_close_summary(context.post_market_news), supplement)
    health_lines, warning_messages = build_data_health_lines(context, supplement)
    market_lines = build_market_summary_lines(close_summary, context, supplement, warning_messages)
    sector_rows = ranked_sector_rows(context, supplement)
    sector_groups = build_sector_groups(close_summary, context, supplement)
    lianban = parse_lianban_summary(context.post_market_news)
    proxy_code, minute_segments = build_minute_segments(context.tushare_port, context.post_review)
    continuation = continuation_candidates(context, supplement)
    diffusion = diffusion_directions(context, supplement, 3)
    position_section = build_evening_position_section(context)
    observable_anchor_section, full_day_anchor_section, diffusion_targets_section = build_evening_anchor_sections(
        context,
        sector_rows,
        diffusion,
    )
    input_sources = build_evening_input_sources(context, supplement, position_section)
    gate_decisions = build_evening_gate_decisions(
        supplement,
        observable_anchor_section,
        full_day_anchor_section,
        diffusion_targets_section,
        position_section,
    )
    samples = mark_samples_post_close_evaluation(build_key_samples(context, supplement))
    scenarios = build_scenarios(context, supplement)
    watch_items = build_watchlist(context, close_summary, supplement)

    lines: list[str] = []
    lines.append(f"# 数据港每日复盘 | {iso_date(context.date_key)}")
    lines.append("")
    lines.append(f"> schema=`review.v2.0` stage=`{context.stage}` degradation=`{supplement['degradation_level']}`")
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
        lines.append(f"- KPL 盘后综合强度：`{disk_review.get('strong')}/100`，解读=`{sanitize_review_phrase(disk_review.get('sign', '未知'))}`")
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
    mood_count = supplement.get("mood_count", {})
    if mood_count:
        lines.append(
            f"- KPL 市场家数补充：上涨 `{mood_count.get('up_count', '未知')}`，"
            f"下跌 `{mood_count.get('down_count', '未知')}`，涨停 `{mood_count.get('limit_up_count', '未知')}`，"
            f"跌停 `{mood_count.get('limit_down_count', '未知')}`，成交额 `{mood_count.get('turnover_text', '未知')}`，"
            f"较前日 `{float(mood_count.get('turnover_change_pct', 0.0)):+.2f}%`。"
        )
    sentiment_history = supplement.get("sentiment_history", {})
    latest_sentiment = sentiment_history.get("latest", {})
    previous_sentiment = sentiment_history.get("previous", {})
    if latest_sentiment and previous_sentiment:
        lines.append(
            f"- KPL 情绪历史补充：较 `{previous_sentiment.get('day', '前一日')}` "
            f"涨停家数 `{int(latest_sentiment.get('limit_up_count', 0)) - int(previous_sentiment.get('limit_up_count', 0)):+d}`，"
            f"强势股数 `{int(latest_sentiment.get('strong', 0)) - int(previous_sentiment.get('strong', 0)):+d}`，"
            f"连板高度 `{int(latest_sentiment.get('lianban_height', 0)) - int(previous_sentiment.get('lianban_height', 0)):+d}`，"
            f"亏钱股数 `{int(latest_sentiment.get('loss_count', 0)) - int(previous_sentiment.get('loss_count', 0)):+d}`；"
            f"近5日均值 涨停 `{sentiment_history.get('avg_limit_up_count_5', '未知')}` 只 / 强势股 `{sentiment_history.get('avg_strong_5', '未知')}` 只。"
        )
    lines.append("")
    lines.append("## 3. 主线板块复盘")
    lines.append(f"- 最强主线：{', '.join(sector_groups['strongest']) if sector_groups['strongest'] else '证据不足'}")
    lines.append(f"- 次强主线：{', '.join(sector_groups['secondary']) if sector_groups['secondary'] else '证据不足'}")
    lines.append(f"- 轮动题材：{', '.join(sector_groups['rotation']) if sector_groups['rotation'] else '证据不足'}")
    lines.append(f"- 冲高回落题材：{', '.join(sector_groups['fading']) if sector_groups['fading'] else '本地收盘摘要未稳定给出'}")
    if close_summary["leading_sectors"]:
        lines.append(f"- 新闻收评侧确认的强势方向：{', '.join(close_summary['leading_sectors'])}")
    for concept_group in supplement.get("sector_concepts", []):
        concept_text = "；".join(
            f"{concept['name']} 强度{concept['strength']:.0f} 涨幅{concept['pct']:+.2f}% 净额{format_amount(concept['net_amount'])}"
            for concept in concept_group["concepts"][:4]
        )
        if concept_text:
            lines.append(f"- KPL 主线细分概念 `{concept_group['sector_name']}`：{concept_text}")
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
    lines.append("## 3.1 市场最强锚与扩散契约")
    if observable_anchor_section["enabled"]:
        lines.append("- 盘中可观察最强锚：`READY`。")
    else:
        lines.append(
            f"- 盘中可观察最强锚：`DISABLED`，reason=`{observable_anchor_section['disabled_reason']}`。"
        )
    if full_day_anchor_section["enabled"]:
        for row in full_day_anchor_section["anchors"][:3]:
            lines.append(
                f"- 全天真值锚 `{row['theme']}`：rank=`{row['rank']}` score=`{row['strength_score']:.2f}` "
                "trust=`L_TRUTH`，仅用于复盘评估。"
            )
    else:
        lines.append("- 全天真值锚：`ABSTAIN`，收盘主线证据不足。")
    if diffusion_targets_section["enabled"]:
        lines.append("- 扩散候选：`READY_EVALUATION_ONLY`，全部挂载 anchor_ref，trust=`L_CANDIDATE`。")
    else:
        lines.append("- 扩散候选：`DISABLED`，无可信 anchor_ref。")
    lines.append("- 反写保护：锚和扩散字段不得写入 yoga_state、positions 或 watchlist。")
    lines.append("")
    lines.append("## 3.2 市场情报补充")
    market_intel_payload = market_intel_dict(context)
    market_intel_lines = market_intel_highlights(context)
    if market_intel_lines:
        for row in market_intel_lines:
            lines.append(f"- {row}")
    else:
        lines.append("- MarketIntel sidecar 当前未提供稳定摘要，本版维持原始 Data Harbor 主干。")
    concept_rows = market_intel_payload.get("concept_block_flow", []) if isinstance(market_intel_payload.get("concept_block_flow"), list) else []
    if concept_rows:
        concept_text = "；".join(
            f"{str(row.get('name', '未知'))} 涨幅{safe_float(row.get('pct'), 0.0):+.2f}% 净额{format_amount(safe_float(row.get('main_net'), 0.0))}"
            for row in concept_rows[:3]
            if isinstance(row, dict)
        )
        if concept_text:
            lines.append(f"- 概念资金补充：{concept_text}")
    industry_rows = market_intel_payload.get("industry_block_flow", []) if isinstance(market_intel_payload.get("industry_block_flow"), list) else []
    if industry_rows:
        industry_text = "；".join(
            f"{str(row.get('name', '未知'))} 涨幅{safe_float(row.get('pct'), 0.0):+.2f}% 净额{format_amount(safe_float(row.get('main_net'), 0.0))}"
            for row in industry_rows[:3]
            if isinstance(row, dict)
        )
        if industry_text:
            lines.append(f"- 行业资金补充：{industry_text}")
    northbound_payload = market_intel_payload.get("northbound", {})
    if isinstance(northbound_payload, dict) and northbound_payload:
        lines.append(
            f"- 北向资金补充：净买额 `{safe_float(northbound_payload.get('net_buy'), 0.0):.2f}`，"
            f"买入额 `{safe_float(northbound_payload.get('buy_amount'), 0.0):.2f}`，"
            f"卖出额 `{safe_float(northbound_payload.get('sell_amount'), 0.0):.2f}`，"
            f"沪深300 涨跌幅 `{safe_float(northbound_payload.get('hs300_pct'), 0.0):+.2f}%`。"
        )
    dragon_tiger_rows = market_intel_payload.get("dragon_tiger", []) if isinstance(market_intel_payload.get("dragon_tiger"), list) else []
    if dragon_tiger_rows:
        dragon_text = "；".join(
            f"{str(row.get('name', '未知'))} 净额{format_amount(safe_float(row.get('net_amount'), 0.0))}"
            for row in dragon_tiger_rows[:4]
            if isinstance(row, dict)
        )
        if dragon_text:
            lines.append(f"- 龙虎榜补充：{dragon_text}")
    kline_rows = market_intel_payload.get("minute_kline_digest", []) if isinstance(market_intel_payload.get("minute_kline_digest"), list) else []
    if kline_rows:
        for row in kline_rows[:3]:
            if isinstance(row, dict):
                lines.append(f"- 尾盘结构样本：{str(row.get('summary', ''))}")
    lines.append("")
    lines.append("## 4. 账户持仓快照")
    for row in build_evening_position_lines(position_section):
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 5. 持续性判断")
    for item in continuation:
        lines.append(
            f"- `{item['name']}` / {item['classification']}：confidence=`{item['confidence']:.2f}`，"
            f"evidence_tier=`{item['evidence_tier']}`；理由={item['reason']}；削弱风险={item['risk']}；观察锚点={item['anchor']}；"
            f"确认={item['confirm_condition']['10:30']}；失效={item['invalidate_condition']['10:30']}"
        )
    for item in diffusion:
        lines.append(
            f"- 扩散方向 `{item['sector_name']}` / {item['direction_type']}："
            f"score=`{item['score']:.1f}`；理由={'；'.join(item['reasons'])}"
        )
    lines.append("")
    lines.append("## 6. 高标与核心股生态")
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
    lines.append("## 7. 分时结构复盘")
    if proxy_code and minute_segments:
        proxy_label = MARKET_PROXY_LABEL if proxy_code == MARKET_PROXY_CODE else proxy_code
        lines.append(
            f"- 当前 `Tushare minute` 有效分钟样本主要来自 `{proxy_label}`，因此这里是“分钟代理证据”，"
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
    radar_digest = supplement.get("radar_digest", {})
    if radar_digest:
        status_counts = radar_digest.get("status_counts", {})
        if status_counts:
            top_status_text = "，".join(
                f"{name} `{count}` 次" for name, count in list(status_counts.items())[:4]
            )
            lines.append(f"- KPL 盘中雷达摘要：{top_status_text}。")
        representatives = radar_digest.get("representatives", [])
        if representatives:
            rep_text = "；".join(
                f"{row.get('stock_name', '未知')} {row.get('status', '未知')} ({row.get('content', '无附加说明')})"
                for row in representatives[:3]
            )
            lines.append(f"- KPL 盘中事件样本：{rep_text}")
    lines.append("")
    lines.append("## 8. 数据港证据面板")
    for row in health_lines:
        lines.append(f"- {row}")
    lines.append("- 稳定源契约：`core_stable` 参与复盘主结论，`supporting_stable` 只补强细节，`experimental` 只做风险观察。")
    for row in supplement["source_reliability"]:
        lines.append(
            f"- `{row['label']}`：tier=`{row['tier']}` ready=`{row['ready']}` "
            f"age_seconds=`{row['evidence_age_seconds']}` role={row['role']}"
        )
    if warning_messages:
        for message in warning_messages:
            lines.append(f"- 风险提示：{message}")
    lines.append(
        f"- gate: market=`{gate_decisions['market_level']}` theme=`{gate_decisions['theme_level']}` "
        f"stock_watch=`{gate_decisions['stock_watch']}` position=`{gate_decisions['position_replay']}` "
        f"truth_loop=`{gate_decisions['truth_loop_eligible']}`"
    )
    lines.append("- forbidden_outputs 扫描：`PASS`")
    lines.append("")
    lines.append("## 9. 关键样本复盘 [L_TRUTH/L_CANDIDATE 混合 / 仅复盘评估 / 不进 truth_loop]")
    for sample in samples:
        lines.append(f"- `{sample['name']}` / {sample['role']}：")
        lines.append(
            f"  trust_level：`{sample['trust_level']}`；post_close_evaluation_only=`{sample['post_close_evaluation_only']}`。"
        )
        lines.append(f"  触发逻辑：{sample['trigger']}")
        lines.append(f"  盘中演化：{sample['intraday']}")
        lines.append(f"  收盘结论：{sample['close']}")
    lines.append("")
    lines.append("## 10. 明日预判")
    for scenario in scenarios:
        lines.append(
            f"- {scenario['label']}：{scenario['description']} 触发条件={scenario['trigger']}；"
            f"最受益板块={scenario['benefit']}；最危险板块={scenario['risk']}；备注={scenario.get('note', '无')}"
        )
    lines.append("")
    lines.append("## 11. 市场级次日观察约束")
    for item in watch_items:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## 证据索引")
    for reference in evidence_index(context, supplement):
        lines.append(
            f"- `{reference['label']}`：path=`{reference['path']}` exists=`{reference['exists']}` generated_at=`{reference['generated_at'] or '未知'}`"
        )

    summary = {
        "schema_version": "review.v2.0",
        "legacy_schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "trading_day": iso_date(context.date_key),
        "stage": context.stage,
        "session_type": "evening",
        "generated_at": context.generated_at,
        "data_cutoff": evening_data_cutoff(context),
        "replay_mode": "post_close_replay",
        "degradation_level": supplement["degradation_level"],
        "input_sources": input_sources,
        "source_trust_summary": build_evening_source_trust_summary(input_sources),
        "gate_decisions": gate_decisions,
        "market_strength": classify_market_strength(close_summary, supplement),
        "market_summary_lines": market_lines,
        "data_health_lines": health_lines,
        "warnings": warning_messages,
        "close_summary": close_summary,
        "market_intel_highlights": market_intel_highlights(context),
        "market_intel": market_intel_dict(context),
        "top_sectors": top_sectors(context.post_review, context.date_key)[:6],
        "continuation": continuation,
        "diffusion": diffusion,
        "position_section": position_section if bool(position_section.get("enabled")) else disabled_position_section(),
        "watch_section": disabled_watch_section(),
        "strongest_anchor_section": {
            "intraday_observable_anchor": observable_anchor_section,
            "full_day_truth_anchor": full_day_anchor_section,
        },
        "diffusion_targets_section": diffusion_targets_section,
        "truth_replay_section": {
            "enabled_for_session": "evening_only",
            "items": [],
            "rules": [
                "signal_original_ts < truth_publish_ts 才允许写入",
                "L_SHADOW / L_CANDIDATE 永不进入此段",
            ],
        },
        "shadow_section": {
            "trust_level": "L_SHADOW",
            "physically_isolated": True,
            "warning": "影子推演永不进入训练样本与真值闭环",
            "items": [],
        },
        "truth_loop_eligibility": {
            "eligible": False,
            "blockers": ["user_confirmed_watchlist_empty", "no_frozen_intraday_anchor"]
            if bool(position_section.get("enabled"))
            else ["no_broker_position_source", "user_confirmed_watchlist_empty", "no_frozen_intraday_anchor"],
            "allowed_label_scopes": ["market_level_only"],
        },
        "forbidden_outputs": list(FORBIDDEN_OUTPUT_TERMS),
        "audit": {
            "writer_module": "review_v2.evening",
            "writer_version": "2.0.0",
            "no_future_function_check": evening_no_future_function_check(
                observable_anchor_section,
                full_day_anchor_section,
            ),
            "schema_guard_pass": False,
            "fixture_red_team_pass": None,
        },
        "minute_proxy_code": proxy_code,
        "minute_segments": minute_segments,
        "samples": samples,
        "scenarios": scenarios,
        "watch_items": watch_items,
        "evidence_index": evidence_index(context, supplement),
        "kpl_supplement": supplement,
        "deterministic_baseline_ready": supplement["deterministic_baseline_ready"],
        "source_reliability": supplement["source_reliability"],
        "reproducibility_contract": {
            "dated_evidence_only": True,
            "mutable_current_state_inputs": [],
        },
    }
    summary["audit"]["schema_guard_pass"] = review_schema_guard_pass(summary)
    markdown_text = "\n".join(lines)
    assert_review_output_allowed(markdown_text)
    return (markdown_text, summary, warning_messages)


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


def compact_push_body(date_key: str, stage_label: str, summary: dict[str, Any], outputs: ReportPaths) -> str:
    lines: list[str] = [
        f"# 数据港晚间复盘({stage_label}) {iso_date(date_key)}",
        "",
        f"- 降级状态：`{summary.get('degradation_level', 'unknown')}`",
        f"- 基线就绪：`{summary.get('deterministic_baseline_ready', False)}`",
    ]
    market_strength = summary.get("market_strength", {})
    if isinstance(market_strength, dict):
        label = market_strength.get("label", "unknown")
        reason = market_strength.get("reason", "")
        lines.append(f"- 市场强度：`{label}` {reason}".rstrip())
    else:
        lines.append(f"- 市场强度：`{market_strength}`")

    market_lines = summary.get("market_summary_lines", [])
    if isinstance(market_lines, list) and market_lines:
        lines.append("")
        lines.append("## 市场摘要")
        for row in market_lines[:3]:
            lines.append(f"- {row}")

    top_sectors = summary.get("top_sectors", [])
    if isinstance(top_sectors, list) and top_sectors:
        lines.append("")
        lines.append("## 强势方向")
        for row in top_sectors[:3]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            name = row.get("name", "未命名")
            count = row.get("count", row.get("limit_count", ""))
            stocks = row.get("stocks", [])
            stock_text = "、".join(str(item) for item in stocks[:3]) if isinstance(stocks, list) else str(stocks)
            lines.append(f"- {name}：数量={count}；样本={stock_text or '未列出'}")

    continuation = summary.get("continuation", [])
    if isinstance(continuation, list) and continuation:
        lines.append("")
        lines.append("## 延续判断")
        for row in continuation[:3]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            name = row.get("name", "未命名")
            classification = row.get("classification", "未分类")
            confidence = row.get("confidence", "")
            reason = row.get("reason", "")
            lines.append(f"- {name}：{classification} 置信={confidence} {reason}".rstrip())

    samples = summary.get("samples", [])
    if isinstance(samples, list) and samples:
        lines.append("")
        lines.append("## 关键样本复盘 [L_TRUTH / 仅复盘评估]")
        for row in samples[:2]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            name = row.get("name", "未命名")
            role = row.get("role", "样本")
            trigger = row.get("trigger", "")
            close = row.get("close", "")
            lines.append(f"- {name} / {role}：{trigger} 收盘结论：{close}".rstrip())

    warnings = summary.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("")
        lines.append("## 风险提示")
        for row in warnings[:3]:
            lines.append(f"- {row}")

    health_lines = summary.get("data_health_lines", [])
    if isinstance(health_lines, list) and health_lines:
        lines.append("")
        lines.append("## 数据健康")
        for row in health_lines[:2]:
            lines.append(f"- {row}")

    lines.append("")
    lines.append(f"完整报告：{outputs['markdown_path']}")
    body = "\n".join(lines)
    if len(body) > 1800:
        body = f"{body[:1700].rstrip()}\n\n内容较长，完整报告：{outputs['markdown_path']}"
    assert_review_output_allowed(body)
    return body


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}][{MODULE}] {message}")


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    context = build_context(date_key, str(args.stage))
    markdown_text, summary, warnings = render_markdown(context)
    if args.write:
        outputs = write_outputs(date_key, markdown_text, summary)
        gateway_outputs = write_data_harbor_gateway_outputs(
            date_key=date_key,
            session=f"daily_{args.stage}",
            generated_at=str(summary.get("generated_at", context.generated_at)),
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            diagnostic_context={
                "stage": args.stage,
                "degradation_level": summary.get("degradation_level", "unknown"),
                "warnings": warnings[:5],
            },
        )
        push_ok = None
        if args.push:
            stage_label = "刷新" if str(args.stage) == "refresh" else "首版"
            push_allowed = bool(summary.get("gate_decisions", {}).get("push_allowed", False))
            if push_allowed:
                log(f"📱 推送中: 数据港晚间复盘({stage_label}) | {date_key}")
                push_ok = push_wechat(
                    f"数据港晚间复盘({stage_label}) | {date_key}",
                    compact_push_body(date_key, stage_label, summary, outputs),
                    module=MODULE,
                )
                log("✅ 推送成功" if push_ok else "❌ 推送失败")
            else:
                push_ok = False
                warnings.append("复盘 gate 不允许推送，已跳过方糖推送。")
        status_name = "partial_success" if warnings or push_ok is False else "success"
        write_task_status(
            status_name,
            f"built data harbor daily review for {date_key}",
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            production_gateway_path=gateway_outputs["decision_path"],
            production_gateway_level=gateway_outputs["decision"]["computed_level"],
            production_gateway_fail_closed=gateway_outputs["decision"]["fail_closed"],
            stage=args.stage,
            degradation_level=summary.get("degradation_level", "unknown"),
            warnings=warnings,
            push_requested=bool(args.push),
            push_ok=push_ok,
        )
        print(json.dumps(outputs, ensure_ascii=False))
        return 0
    print(markdown_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
