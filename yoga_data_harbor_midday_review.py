#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a noon observation-only Data Harbor review from noon-eligible artifacts."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict

from jaeger_core import push_wechat, safe_json_save
from production_data_harbor_bridge import write_data_harbor_gateway_outputs
from yoga_runtime import write_task_status
from yoga_data_harbor_daily_review import (
    MorningBiddingRow,
    OUTPUT_PATH,
    TRACK_PATH,
    LoadedArtifact,
    atomic_write_text,
    build_morning_bidding_rows,
    build_sector_auction_rows,
    file_generated_at,
    format_amount,
    iso_date,
    load_json_artifact,
    read_dict,
    resolve_date_key,
    safe_float,
)
from yoga_review_trust import (
    FORBIDDEN_OUTPUT_TERMS,
    ReviewTrustLevel,
    assert_review_input_allowed,
    assert_review_output_allowed,
    review_schema_guard_pass,
    trusted_source_from_artifact,
    trusted_source_to_dict,
)


SCHEMA_VERSION = "data_harbor_midday_review_v1"
MODULE = "DataHarborMiddayReview"
MIDDAY_MARKET_PROXY_CODES: tuple[str, ...] = ("510300.SH",)
THEME_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "芯片": ("芯片", "半导体", "电子", "存储", "封装", "光刻"),
    "算力": ("ai", "算力", "液冷", "数据中心", "服务器", "通信", "交换机", "光模块"),
    "新能源链": ("智能电网", "电力", "火电", "光伏", "锂电池", "储能", "电源", "特高压"),
    "化工": ("化工", "氟化工", "氢氟酸", "制冷剂", "有机硅"),
    "机器人": ("机器人", "人形机器人", "减速器", "传感器", "机械"),
    "军工": ("军工",),
}
GENERIC_THEME_TOKENS = {"创业板", "科技成长", "券商", "基金", "etf", "科创板"}
ALLOWED_POSITION_SCRIPT_FIELDS: tuple[str, ...] = (
    "stock_name",
    "name",
    "wyckoff_phase",
    "support",
    "resistance",
)


class IntradayAlertRow(TypedDict):
    keyword: str
    source_count: int
    total_hits: int
    sectors: list[str]
    is_new_theme: bool
    resonance_score: int
    sample_titles: list[str]
    scan_time: str


class MiddayTheme(TypedDict):
    name: str
    confidence: float
    alert_score: int
    auction_score: float
    bidding_support_count: float
    positive_bidding_count: float
    representative_keyword: str
    sample_title: str
    source_mix: str


class MiddaySample(TypedDict):
    name: str
    role: str
    theme: str
    trigger: str
    midday: str
    afternoon: str


class MiddayHealthRow(TypedDict):
    label: str
    tier: str
    ready: bool
    path: str
    note: str


class MiddayMorningWindow(TypedDict):
    proxy_code: str
    row_count: int
    first_time: str
    latest_time: str
    return_pct: float
    amount_total: float
    interpretation: str
    noon_window_complete: bool
    after_close_replay: bool


class MiddayTrackedWindow(TypedDict):
    code: str
    name: str
    role: str
    row_count: int
    first_time: str
    latest_time: str
    return_pct: float
    amount_total: float
    interpretation: str
    noon_window_complete: bool
    after_close_replay: bool
    quantity: int
    recent_weighted_buy_price: float
    price_label: str
    source_path: str
    source_trade_date: str
    script_covered: bool
    script_source_path: str
    script_note: str


class UserConfirmedPosition(TypedDict):
    code: str
    name: str
    quantity: int
    recent_weighted_buy_price: float
    price_label: str
    source_path: str
    source_trade_date: str
    script_covered: bool
    script_source_path: str
    script_note: str


class ManualExecutionFill(TypedDict):
    trade_date: str
    fill_time: str
    code: str
    name: str
    signed_quantity: int
    fill_price: float
    sequence: str


class MiddayPaths(TypedDict):
    markdown_path: str
    summary_path: str


class MiddayArtifactReference(TypedDict):
    label: str
    path: str
    exists: bool
    generated_at: str


class MiddayMarketEcology(TypedDict):
    sentiment_time: str
    limit_up_count: int
    negative_feedback_count: int
    strong_count: int
    high_board_count: int
    radar_count: int
    radar_status_counts: dict[str, int]
    kpl_http_live: bool
    kpl_http_success_ratio: str
    kpl_cutoff_after_morning_close: bool


class KplExecutionPhaseRow(TypedDict):
    phase: str
    generated_at: str
    top_code: str
    top_name: str
    top_phase_score: float
    candidate_count: int
    pushed_count: int


class ThemeAccumulator(TypedDict):
    name: str
    alert_score: float
    auction_score: float
    bidding_support_count: float
    positive_bidding_count: float
    bidding_net_total: float
    representative_keyword: str
    sample_title: str
    sources: set[str]


@dataclass(frozen=True)
class MiddayExtraArtifacts:
    intraday_alert: LoadedArtifact
    morning_bidding: LoadedArtifact
    morning_bidding_l2: LoadedArtifact
    sector_auction: LoadedArtifact
    opening_manual_guard: LoadedArtifact
    opening_manual_auction: LoadedArtifact


@dataclass(frozen=True)
class MiddayContext:
    date_key: str
    generated_at: str
    data_port_summary: LoadedArtifact
    tushare_port: LoadedArtifact
    kpl_http_port: LoadedArtifact


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build YOGA midday observation-only review markdown.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args(list(argv))


def build_midday_context(date_key: str) -> MiddayContext:
    return MiddayContext(
        date_key=date_key,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        data_port_summary=load_json_artifact(
            "daily_market_data_port_summary",
            TRACK_PATH / f"daily_market_data_port_summary_{date_key}.json",
        ),
        tushare_port=load_json_artifact(
            "tushare_minute_price_volume_port",
            TRACK_PATH / f"tushare_minute_price_volume_port_{date_key}.json",
        ),
        kpl_http_port=load_json_artifact(
            "kpl_http_data_port",
            TRACK_PATH / f"kpl_http_data_port_{date_key}.json",
        ),
    )


def load_extras(date_key: str) -> MiddayExtraArtifacts:
    return MiddayExtraArtifacts(
        intraday_alert=disabled_artifact("intraday_alert"),
        morning_bidding=disabled_artifact("morning_bidding_hist"),
        morning_bidding_l2=disabled_artifact("morning_bidding_l2"),
        sector_auction=disabled_artifact("sector_auction"),
        opening_manual_guard=disabled_artifact("opening_manual_guard"),
        opening_manual_auction=disabled_artifact("opening_manual_auction"),
    )


def disabled_artifact(label: str) -> LoadedArtifact:
    return LoadedArtifact(
        label=label,
        path=Path("disabled_by_review_v2"),
        exists=False,
        data=None,
        text=None,
        generated_at="",
    )


def load_optional_json(label: str, path: Path) -> LoadedArtifact:
    assert_review_input_allowed(path, label)
    if not path.exists():
        return LoadedArtifact(label=label, path=path, exists=False, data=None, text=None, generated_at="")
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if isinstance(data, list):
        data = {"_raw_list": data}
    return LoadedArtifact(
        label=label,
        path=path,
        exists=True,
        data=data if isinstance(data, dict) else None,
        text=None,
        generated_at=file_generated_at(path),
    )


def intraday_alert_rows(extra: MiddayExtraArtifacts) -> list[IntradayAlertRow]:
    payload = read_dict(extra.intraday_alert)
    rows = payload.get("alerts", [])
    if not isinstance(rows, list):
        rows = payload.get("_raw_list", [])
    if not isinstance(rows, list):
        return []
    normalized: list[IntradayAlertRow] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        normalized.append(
            {
                "keyword": str(row.get("keyword", "")),
                "source_count": int(row.get("source_count", 0) or 0),
                "total_hits": int(row.get("total_hits", 0) or 0),
                "sectors": [str(item) for item in row.get("sectors", []) if str(item)],
                "is_new_theme": bool(row.get("is_new_theme", False)),
                "resonance_score": int(row.get("resonance_score", 0) or 0),
                "sample_titles": [str(item) for item in row.get("sample_titles", []) if str(item)],
                "scan_time": str(row.get("scan_time", "")),
            }
        )
    return normalized


def load_track_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as file_obj:
            payload = json.load(file_obj)
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def build_market_ecology(context: MiddayContext) -> MiddayMarketEcology:
    base = TRACK_PATH / "kaipanla"
    sentiment = load_track_json(base / f"sentiment_rt_{context.date_key}.json")
    radar = load_track_json(base / f"radar_{context.date_key}.json")
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})
    realtime = sentiment.get("realtime") if isinstance(sentiment.get("realtime"), dict) else {}
    info_rows = realtime.get("info") if isinstance(realtime.get("info"), list) else []
    info = info_rows[0] if info_rows and isinstance(info_rows[0], dict) else {}
    radar_rows = radar.get("list") if isinstance(radar.get("list"), list) else []
    status_counts: dict[str, int] = {}
    for row in radar_rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status", "")).strip() or "未知"
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "sentiment_time": str(sentiment.get("time", "")),
        "limit_up_count": int(safe_float(info.get("ztjs"), 0.0)),
        "negative_feedback_count": int(safe_float(info.get("df_num"), 0.0)),
        "strong_count": int(safe_float(info.get("strong"), 0.0)),
        "high_board_count": int(safe_float(info.get("lbgd"), 0.0)),
        "radar_count": len(radar_rows),
        "radar_status_counts": status_counts,
        "kpl_http_live": bool(kpl_summary.get("read_only_port_ready_live", False)),
        "kpl_http_success_ratio": str(kpl_summary.get("success_ratio_today", "未知")),
        "kpl_cutoff_after_morning_close": str(sentiment.get("time", "")) > "11:30:00",
    }


def describe_radar_status(status_counts: dict[str, int]) -> str:
    if not status_counts:
        return "暂无雷达事件"
    ordered = sorted(status_counts.items(), key=lambda item: item[1], reverse=True)
    return "、".join(f"{name}{count}" for name, count in ordered[:5])


def classify_market_ecology(ecology: MiddayMarketEcology) -> str:
    limit_up_count = ecology["limit_up_count"]
    negative_count = ecology["negative_feedback_count"]
    strong_count = ecology["strong_count"]
    radar_counts = ecology["radar_status_counts"]
    opening_count = radar_counts.get("涨停打开", 0)
    shrink_count = radar_counts.get("封涨大减", 0)
    if limit_up_count >= 70 and strong_count >= 40 and negative_count <= 8:
        if opening_count + shrink_count >= 6:
            return "情绪强但封单分歧明显"
        return "情绪偏强"
    if negative_count >= 10 or opening_count >= 4:
        return "亏钱效应抬头"
    return "中性震荡"


def canonical_theme_name(raw_name: str) -> str:
    normalized = raw_name.strip()
    if not normalized:
        return ""
    lowered = normalized.lower()
    if lowered in GENERIC_THEME_TOKENS or normalized in GENERIC_THEME_TOKENS:
        return ""
    for canonical, aliases in THEME_ALIAS_GROUPS.items():
        if normalized == canonical:
            return canonical
        for alias in aliases:
            if alias and (alias in normalized or alias == lowered):
                return canonical
    return normalized if len(normalized) <= 8 else ""


def theme_aliases(theme_name: str) -> tuple[str, ...]:
    aliases = THEME_ALIAS_GROUPS.get(theme_name)
    if aliases:
        return aliases + (theme_name,)
    return (theme_name,)


def split_concepts(text: str) -> list[str]:
    cleaned = text.replace("概念", "")
    parts = cleaned.replace("，", "、").replace(",", "、").split("、")
    return [part.strip() for part in parts if part.strip()]


def extract_canonical_themes(text: str) -> list[str]:
    concepts = split_concepts(text)
    names: list[str] = []
    for concept in concepts:
        canonical = canonical_theme_name(concept)
        if canonical and canonical not in names:
            names.append(canonical)
    return names


def row_matches_theme(row: MorningBiddingRow, theme_name: str) -> bool:
    aliases = theme_aliases(theme_name)
    concepts = row["concepts"].lower()
    board_text = row["board_text"].lower()
    return any(alias.lower() in concepts or alias.lower() in board_text for alias in aliases)


def merge_morning_rows(extra: MiddayExtraArtifacts) -> list[MorningBiddingRow]:
    merged: dict[str, MorningBiddingRow] = {}
    for artifact in (extra.morning_bidding_l2, extra.morning_bidding):
        payload = read_dict(artifact)
        for row in build_morning_bidding_rows(payload, 20):
            key = row["name"] or row["code"]
            if not key:
                continue
            existing = merged.get(key)
            if existing is None:
                merged[key] = row
                continue
            existing_score = abs(existing["auction_net"]) + abs(existing["auction_pct"]) * 1000000
            new_score = abs(row["auction_net"]) + abs(row["auction_pct"]) * 1000000
            if new_score > existing_score or (row["board_text"] and not existing["board_text"]):
                merged[key] = row
    return list(merged.values())


def add_theme_source(bucket: ThemeAccumulator, source_name: str) -> None:
    bucket["sources"].add(source_name)


def theme_bucket(name: str) -> ThemeAccumulator:
    return {
        "name": name,
        "alert_score": 0.0,
        "auction_score": 0.0,
        "bidding_support_count": 0.0,
        "positive_bidding_count": 0.0,
        "bidding_net_total": 0.0,
        "representative_keyword": "",
        "sample_title": "",
        "sources": set(),
    }


def aggregate_midday_themes(extra: MiddayExtraArtifacts) -> list[MiddayTheme]:
    alerts = intraday_alert_rows(extra)
    morning_rows = merge_morning_rows(extra)
    sector_rows = build_sector_auction_rows(read_dict(extra.sector_auction))
    buckets: dict[str, ThemeAccumulator] = {}

    for row in alerts:
        names = row["sectors"][:2] if row["sectors"] else []
        names = names + [row["keyword"]]
        canonical_names: list[str] = []
        for name in names:
            canonical = canonical_theme_name(name)
            if canonical and canonical not in canonical_names:
                canonical_names.append(canonical)
        for canonical in canonical_names:
            existing = buckets.get(canonical)
            title = row["sample_titles"][0] if row["sample_titles"] else "午间资讯未提供标题样本"
            if existing is None:
                existing = theme_bucket(canonical)
                buckets[canonical] = existing
            existing["alert_score"] += row["resonance_score"] / len(canonical_names)
            add_theme_source(existing, "alert")
            if not existing["representative_keyword"]:
                existing["representative_keyword"] = row["keyword"]
                existing["sample_title"] = title

    for row in sector_rows:
        canonical = canonical_theme_name(row["name"])
        if not canonical:
            continue
        existing = buckets.get(canonical)
        if existing is None:
            existing = theme_bucket(canonical)
            buckets[canonical] = existing
        auction_score = max(row["auction_pct"], 0.0) * 1.6 + max(row["net_amount"], 0.0) / 100000000.0
        existing["auction_score"] += auction_score
        add_theme_source(existing, "sector_auction")
        if not existing["representative_keyword"]:
            existing["representative_keyword"] = row["name"]

    for row in morning_rows:
        matched_names = extract_canonical_themes(row["concepts"])
        if not matched_names:
            continue
        share = 1.0 / len(matched_names)
        for canonical in matched_names:
            existing = buckets.get(canonical)
            if existing is None:
                existing = theme_bucket(canonical)
                buckets[canonical] = existing
            existing["bidding_support_count"] += share
            if row["auction_net"] > 0:
                existing["positive_bidding_count"] += share
            existing["bidding_net_total"] += row["auction_net"] * share
            add_theme_source(existing, "morning_bidding")

    themes: list[MiddayTheme] = []
    for bucket in buckets.values():
        raw_score = (
            bucket["alert_score"] * 1.0
            + bucket["auction_score"] * 1.8
            + bucket["bidding_support_count"] * 4.0
            + bucket["positive_bidding_count"] * 5.0
            + max(bucket["bidding_net_total"], 0.0) / 120000000.0
        )
        if raw_score < 8.0:
            continue
        source_mix = "+".join(sorted(bucket["sources"])) if bucket["sources"] else "unknown"
        confidence = min(
            0.95,
            bucket["alert_score"] * 0.008
            + bucket["auction_score"] * 0.004
            + min(bucket["bidding_support_count"], 5.0) * 0.035
            + min(bucket["positive_bidding_count"], 4.0) * 0.04
            + min(max(bucket["bidding_net_total"], 0.0) / 300000000.0, 1.0) * 0.12
            + min(max(len(bucket["sources"]) - 1, 0), 2) * 0.05,
        )
        themes.append(
            {
                "name": bucket["name"],
                "confidence": round(confidence, 2),
                "alert_score": int(round(bucket["alert_score"])),
                "auction_score": round(bucket["auction_score"], 2),
                "bidding_support_count": round(bucket["bidding_support_count"], 2),
                "positive_bidding_count": round(bucket["positive_bidding_count"], 2),
                "representative_keyword": bucket["representative_keyword"] or bucket["name"],
                "sample_title": bucket["sample_title"] or "竞价与午间主题共振未提供额外标题样本",
                "source_mix": source_mix,
            }
        )
    return sorted(
        themes,
        key=lambda row: (
            row["confidence"],
            row["positive_bidding_count"],
            row["alert_score"] + row["auction_score"],
        ),
        reverse=True,
    )[:5]


def time_hhmm(value: str) -> str:
    if len(value) >= 16:
        return value[11:16]
    if len(value) >= 5:
        return value[:5]
    return ""


def artifact_generated_hhmm(artifact: LoadedArtifact) -> str:
    return time_hhmm(artifact.generated_at)


def artifact_generated_after(artifact: LoadedArtifact, cutoff_hhmm: str) -> bool:
    generated_hhmm = artifact_generated_hhmm(artifact)
    return bool(generated_hhmm) and generated_hhmm >= cutoff_hhmm


def minute_rows(context: MiddayContext) -> list[dict[str, Any]]:
    rows = read_dict(context.tushare_port).get("daily_bars", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and str(row.get("ts_code", ""))]


def code_name_map(context: MiddayContext, extra: MiddayExtraArtifacts) -> dict[str, str]:
    return {"510300.SH": "沪深300"}


def read_jsonl_rows(path: Path, source_id: str) -> list[dict[str, Any]]:
    assert_review_input_allowed(path, source_id)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as file_obj:
        for line in file_obj:
            text = line.strip()
            if not text:
                continue
            payload = json.loads(text)
            if isinstance(payload, dict):
                rows.append(payload)
    return rows


def historical_manual_truth_paths(date_key: str) -> list[Path]:
    candidates: list[tuple[str, Path]] = []
    for path in sorted(TRACK_PATH.glob("manual_execution_truth_*.jsonl")):
        rows = read_jsonl_rows(path, "manual_execution_truth")
        row_dates = [str(row.get("trade_date", "")) for row in rows if str(row.get("trade_date", ""))]
        if not row_dates:
            continue
        trade_date = max(row_dates)
        if trade_date < date_key:
            candidates.append((trade_date, path))
    ordered = sorted(candidates, key=lambda item: (item[0], str(item[1])))
    return [path for _, path in ordered]


def latest_manual_position_snapshot(date_key: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in sorted(TRACK_PATH.glob("manual_position_snapshot_*.json")):
        payload = load_track_json(path)
        snapshot_date = str(payload.get("snapshot_date", ""))
        if snapshot_date < date_key:
            candidates.append((snapshot_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], str(item[1])))[1]


def brief_path_for_review_date(date_key: str) -> Path:
    candidates: list[tuple[str, Path]] = []
    for path in sorted(Path("intel").glob("brief_*.json")):
        stem_date = path.stem.replace("brief_", "")
        if stem_date < date_key:
            candidates.append((stem_date, path))
    if not candidates:
        return Path("intel") / f"brief_{date_key}.json"
    return max(candidates, key=lambda item: item[0])[1]


def load_user_position_scripts(date_key: str) -> dict[str, dict[str, str]]:
    path = brief_path_for_review_date(date_key)
    assert_review_input_allowed(path, "user_confirmed_position_script")
    payload = load_track_json(path)
    tactics = payload.get("tactics") if isinstance(payload.get("tactics"), dict) else {}
    position_tactics = tactics.get("position_tactics") if isinstance(tactics.get("position_tactics"), dict) else {}
    rich_analysis = payload.get("rich_analysis") if isinstance(payload.get("rich_analysis"), dict) else {}
    scripts: dict[str, dict[str, str]] = {}
    for code, row in position_tactics.items():
        if not isinstance(row, dict):
            continue
        candidate_keys = set(row.keys()) | set(rich_analysis.get(str(code).strip().upper(), {}).keys() if isinstance(rich_analysis.get(str(code).strip().upper()), dict) else [])
        ts_code = str(code).strip().upper()
        if not ts_code:
            continue
        rich_row = rich_analysis.get(ts_code) if isinstance(rich_analysis.get(ts_code), dict) else {}
        allowed_keys = set(ALLOWED_POSITION_SCRIPT_FIELDS)
        ignored_keys = sorted(candidate_keys - allowed_keys)
        name = str(rich_row.get("stock_name") or row.get("stock_name") or row.get("name") or ts_code)
        phase = str(row.get("wyckoff_phase") or rich_row.get("wyckoff_phase") or "")
        support = str(row.get("support") or rich_row.get("support") or "")
        resistance = str(row.get("resistance") or rich_row.get("resistance") or "")
        note_parts = [part for part in (phase, f"支撑={support}" if support else "", f"压力={resistance}" if resistance else "") if part]
        scripts[ts_code] = {
            "name": name,
            "source_path": str(path),
            "note": "；".join(note_parts) if note_parts else "前瞻已覆盖",
            "ignored_fields": ",".join(ignored_keys),
        }
    return scripts


def collect_manual_execution_fills(truth_paths: list[Path]) -> list[ManualExecutionFill]:
    fills: list[ManualExecutionFill] = []
    seen_fills: set[tuple[str, str, str, int, float, str]] = set()
    for truth_path in truth_paths:
        rows = read_jsonl_rows(truth_path, "manual_execution_truth")
        for row in rows:
            truth = row.get("manual_execution_truth") if isinstance(row.get("manual_execution_truth"), dict) else {}
            if not bool(truth.get("filled")):
                continue
            code = str(row.get("ts_code", "")).strip().upper()
            if not code:
                continue
            signed_quantity = int(safe_float(truth.get("signed_quantity"), 0.0))
            if signed_quantity == 0:
                continue
            fill_price = safe_float(truth.get("fill_price"), 0.0)
            fill = {
                "trade_date": str(row.get("trade_date", "")),
                "fill_time": str(truth.get("fill_time", "")),
                "code": code,
                "name": str(row.get("name") or code),
                "signed_quantity": signed_quantity,
                "fill_price": fill_price,
                "sequence": str(truth.get("broker_sequence", "")),
            }
            fill_key = (
                fill["trade_date"],
                fill["code"],
                fill["fill_time"],
                fill["signed_quantity"],
                fill["fill_price"],
                fill["sequence"],
            )
            if fill_key in seen_fills:
                continue
            seen_fills.add(fill_key)
            fills.append(fill)
    return sorted(fills, key=lambda item: (item["trade_date"], item["fill_time"], item["sequence"]))


def position_section_from_snapshot(snapshot_path: Path, scripts: dict[str, dict[str, str]]) -> dict[str, Any]:
    assert_review_input_allowed(snapshot_path, "manual_position_snapshot")
    payload = load_track_json(snapshot_path)
    rows = payload.get("positions") if isinstance(payload.get("positions"), list) else []
    items: list[UserConfirmedPosition] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code", "")).strip().upper()
        quantity = int(safe_float(row.get("quantity"), 0.0))
        if not code or quantity <= 0:
            continue
        script = scripts.get(code, {})
        items.append(
            {
                "code": code,
                "name": str(row.get("name") or script.get("name") or code),
                "quantity": quantity,
                "recent_weighted_buy_price": round(safe_float(row.get("cost_price"), 0.0), 3),
                "price_label": "快照成本",
                "source_path": str(snapshot_path),
                "source_trade_date": str(payload.get("snapshot_date", "")),
                "script_covered": bool(script),
                "script_source_path": str(script.get("source_path", "")),
                "script_note": str(script.get("note", "")),
            }
        )
    return {
        "enabled": bool(items),
        "trust_level": ReviewTrustLevel.L_BROKER.value if items else None,
        "supporting_trust_level": ReviewTrustLevel.L_CANDIDATE.value if scripts else None,
        "source_path": str(snapshot_path),
        "source_paths": [str(snapshot_path)],
        "source_trade_date": str(payload.get("snapshot_date", "")),
        "items": items,
        "snapshot": {
            "source": str(payload.get("source", "")),
            "read_only": bool(payload.get("read_only")),
            "trading_chain_connected": bool(payload.get("trading_chain_connected")),
            "positions_json_updated": bool(payload.get("positions_json_updated")),
        },
        "ledger_anomalies": [],
        "warning": "用户确认持仓优先来自账户持仓快照；前瞻只作上下文，不消费旧当前态文件。",
    }


def build_user_confirmed_position_section(context: MiddayContext) -> dict[str, Any]:
    scripts = load_user_position_scripts(context.date_key)
    snapshot_path = latest_manual_position_snapshot(context.date_key)
    if snapshot_path is not None:
        return position_section_from_snapshot(snapshot_path, scripts)
    truth_paths = historical_manual_truth_paths(context.date_key)
    if not truth_paths:
        script_only_items = [
            {
                "code": code,
                "name": row["name"],
                "quantity": 0,
                "recent_weighted_buy_price": 0.0,
                "price_label": "近期加权买入价",
                "source_path": "",
                "source_trade_date": "",
                "script_covered": True,
                "script_source_path": row["source_path"],
                "script_note": row["note"],
            }
            for code, row in sorted(scripts.items())
        ]
        return {
            "enabled": False,
            "trust_level": None,
            "supporting_trust_level": ReviewTrustLevel.L_CANDIDATE.value if script_only_items else None,
            "source_path": "",
            "source_trade_date": "",
            "items": [],
            "script_context_items": script_only_items,
            "warning": "仅有前瞻上下文，缺少历史交割单净持仓确认。" if script_only_items else "未找到交割单或前瞻持仓源。",
        }

    position_quantity: dict[str, int] = {}
    buy_amount: dict[str, float] = {}
    buy_quantity: dict[str, int] = {}
    names: dict[str, str] = {}
    trade_dates: list[str] = []
    ledger_anomalies: list[dict[str, Any]] = []
    for fill in collect_manual_execution_fills(truth_paths):
        code = fill["code"]
        signed_quantity = fill["signed_quantity"]
        next_quantity = position_quantity.get(code, 0) + signed_quantity
        if next_quantity < 0:
            ledger_anomalies.append(
                {
                    "code": code,
                    "name": fill["name"],
                    "trade_date": fill["trade_date"],
                    "fill_time": fill["fill_time"],
                    "signed_quantity": signed_quantity,
                    "quantity_before": position_quantity.get(code, 0),
                    "quantity_after_raw": next_quantity,
                    "policy": "clamped_to_zero_no_short_position_assumed",
                }
            )
            position_quantity[code] = 0
            buy_quantity[code] = 0
            buy_amount[code] = 0.0
        else:
            position_quantity[code] = next_quantity
            if signed_quantity < 0 and next_quantity == 0:
                buy_quantity[code] = 0
                buy_amount[code] = 0.0
        names[code] = str(fill["name"] or scripts.get(code, {}).get("name") or code)
        trade_dates.append(fill["trade_date"])
        if signed_quantity > 0 and fill["fill_price"] > 0:
            buy_quantity[code] = buy_quantity.get(code, 0) + signed_quantity
            buy_amount[code] = buy_amount.get(code, 0.0) + signed_quantity * fill["fill_price"]

    items: list[UserConfirmedPosition] = []
    for code, quantity in sorted(position_quantity.items()):
        if quantity <= 0:
            continue
        recent_weighted_buy_price = buy_amount.get(code, 0.0) / buy_quantity.get(code, 1) if buy_quantity.get(code, 0) > 0 else 0.0
        script = scripts.get(code, {})
        items.append(
            {
                "code": code,
                "name": names.get(code) or str(script.get("name") or code),
                "quantity": quantity,
                "recent_weighted_buy_price": round(recent_weighted_buy_price, 3),
                "price_label": "近期加权买入价",
                "source_path": f"{truth_paths[0]}..{truth_paths[-1]}",
                "source_trade_date": max(trade_dates) if trade_dates else "",
                "script_covered": bool(script),
                "script_source_path": str(script.get("source_path", "")),
                "script_note": str(script.get("note", "")),
            }
        )
    return {
        "enabled": bool(items),
        "trust_level": ReviewTrustLevel.L_BROKER.value if items else None,
        "supporting_trust_level": ReviewTrustLevel.L_CANDIDATE.value if scripts else None,
        "source_path": f"{truth_paths[0]}..{truth_paths[-1]}",
        "source_paths": [str(path) for path in truth_paths],
        "source_trade_date": max(trade_dates) if trade_dates else "",
        "items": items,
        "ledger_anomalies": ledger_anomalies,
        "warning": "用户确认持仓只来自历史交割单净成交；前瞻只作上下文，不消费旧当前态文件。",
    }


def empty_window(code: str, after_close_replay: bool) -> MiddayMorningWindow:
    return {
        "proxy_code": code,
        "row_count": 0,
        "first_time": "",
        "latest_time": "",
        "return_pct": 0.0,
        "amount_total": 0.0,
        "interpretation": "证据不足",
        "noon_window_complete": False,
        "after_close_replay": after_close_replay,
    }


def build_window_for_code(rows: list[dict[str, Any]], code: str, after_close_replay: bool) -> MiddayMorningWindow:
    code_rows = [row for row in rows if str(row.get("ts_code", "")).strip().upper() == code]
    morning_rows = [
        row
        for row in code_rows
        if "09:30" <= time_hhmm(str(row.get("time", ""))) <= "11:30"
    ]
    if not morning_rows:
        return empty_window(code, after_close_replay)

    first_time = str(morning_rows[0].get("time", ""))
    latest_time = str(morning_rows[-1].get("time", ""))
    first_open = safe_float(morning_rows[0].get("open"), 0.0)
    latest_close = safe_float(morning_rows[-1].get("close"), 0.0)
    amount_total = sum(safe_float(row.get("amount"), 0.0) for row in morning_rows)
    latest_hhmm = time_hhmm(latest_time)
    noon_window_complete = latest_hhmm >= "11:30"
    if first_open <= 0 or latest_close <= 0:
        return {
            "proxy_code": code,
            "row_count": len(morning_rows),
            "first_time": first_time,
            "latest_time": latest_time,
            "return_pct": 0.0,
            "amount_total": amount_total,
            "interpretation": "证据不足",
            "noon_window_complete": False,
            "after_close_replay": after_close_replay,
        }
    return_pct = ((latest_close - first_open) / first_open * 100.0)
    interpretation = classify_midday_window(return_pct, amount_total, noon_window_complete)
    return {
        "proxy_code": code,
        "row_count": len(morning_rows),
        "first_time": first_time,
        "latest_time": latest_time,
        "return_pct": round(return_pct, 2),
        "amount_total": amount_total,
        "interpretation": interpretation,
        "noon_window_complete": noon_window_complete,
        "after_close_replay": after_close_replay,
    }


def build_midday_window(context: MiddayContext) -> MiddayMorningWindow:
    normalized = minute_rows(context)
    after_close_replay = artifact_generated_after(context.tushare_port, "12:00")
    if not normalized:
        return empty_window("", after_close_replay)

    available_codes = {str(row.get("ts_code", "")).strip().upper() for row in normalized}
    for code in MIDDAY_MARKET_PROXY_CODES:
        if code in available_codes:
            return build_window_for_code(normalized, code, after_close_replay)

    counts: dict[str, int] = {}
    for row in normalized:
        code = str(row.get("ts_code", "")).strip().upper()
        counts[code] = counts.get(code, 0) + 1
    proxy_code = max(counts.items(), key=lambda item: item[1])[0]
    return build_window_for_code(normalized, proxy_code, after_close_replay)


def classify_midday_window(return_pct: float, amount_total: float, noon_window_complete: bool) -> str:
    if not noon_window_complete:
        return "午盘窗口未收齐"
    if amount_total <= 0:
        return "证据不足"
    if return_pct >= 0.8 and amount_total > 0:
        return "主动进攻"
    if return_pct <= -0.8:
        return "承压回落"
    if return_pct >= 0.2:
        return "震荡偏强"
    if return_pct <= -0.2:
        return "震荡偏弱"
    return "分歧拉锯"


def tracked_window(position: UserConfirmedPosition, role: str, window: MiddayMorningWindow) -> MiddayTrackedWindow:
    interpretation = window["interpretation"]
    if window["row_count"] == 0:
        interpretation = "分钟样本未覆盖"
    return {
        "code": position["code"],
        "name": position["name"],
        "role": role,
        "row_count": window["row_count"],
        "first_time": window["first_time"],
        "latest_time": window["latest_time"],
        "return_pct": window["return_pct"],
        "amount_total": window["amount_total"],
        "interpretation": interpretation,
        "noon_window_complete": window["noon_window_complete"],
        "after_close_replay": window["after_close_replay"],
        "quantity": position["quantity"],
        "recent_weighted_buy_price": position["recent_weighted_buy_price"],
        "price_label": position["price_label"],
        "source_path": position["source_path"],
        "source_trade_date": position["source_trade_date"],
        "script_covered": position["script_covered"],
        "script_source_path": position["script_source_path"],
        "script_note": position["script_note"],
    }


def extract_watch_targets(context: MiddayContext, extra: MiddayExtraArtifacts) -> list[tuple[str, str]]:
    return []


def build_tracked_windows(
    context: MiddayContext,
    extra: MiddayExtraArtifacts,
    position_section: dict[str, Any],
) -> tuple[list[MiddayTrackedWindow], list[MiddayTrackedWindow]]:
    rows = minute_rows(context)
    after_close_replay = artifact_generated_after(context.tushare_port, "12:00")
    raw_items = position_section.get("items") if isinstance(position_section.get("items"), list) else []
    holding_windows: list[MiddayTrackedWindow] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        position: UserConfirmedPosition = {
            "code": str(item.get("code", "")).strip().upper(),
            "name": str(item.get("name", "")),
            "quantity": int(safe_float(item.get("quantity"), 0.0)),
            "recent_weighted_buy_price": safe_float(item.get("recent_weighted_buy_price"), 0.0),
            "price_label": str(item.get("price_label") or "近期加权买入价"),
            "source_path": str(item.get("source_path", "")),
            "source_trade_date": str(item.get("source_trade_date", "")),
            "script_covered": bool(item.get("script_covered")),
            "script_source_path": str(item.get("script_source_path", "")),
            "script_note": str(item.get("script_note", "")),
        }
        if not position["code"] or position["quantity"] <= 0:
            continue
        window = build_window_for_code(rows, position["code"], after_close_replay)
        holding_windows.append(tracked_window(position, "user_confirmed_position", window))
    return (holding_windows, [])


def format_tracked_window(window: MiddayTrackedWindow) -> str:
    script_text = "前瞻已读取(只作上下文)" if window.get("script_covered") else "前瞻未覆盖"
    if window["row_count"] == 0:
        return (
            f"`{window['name']}`(`{window['code']}`) "
            f"确认数量=`{window['quantity']}` {window['price_label']}=`{window['recent_weighted_buy_price']:.3f}` / "
            f"{window['interpretation']} / {script_text}"
        )
    return (
        f"`{window['name']}`(`{window['code']}`) "
        f"确认数量=`{window['quantity']}` {window['price_label']}=`{window['recent_weighted_buy_price']:.3f}` / "
        f"{window['return_pct']:+.2f}% / {window['interpretation']} / {script_text}"
    )


def market_proxy_label(context: MiddayContext, extra: MiddayExtraArtifacts, window: MiddayMorningWindow) -> str:
    code = window["proxy_code"] or "未知"
    name = code_name_map(context, extra).get(code, "")
    if name and name != code:
        return f"{name}({code})"
    return code


def build_midday_samples(extra: MiddayExtraArtifacts, themes: list[MiddayTheme]) -> list[MiddaySample]:
    return [
        {
            "name": "样本停用",
            "role": "错误输入止血",
            "theme": "无",
            "trigger": "午间复盘已停止消费 top10、开盘缓存、竞价缓存和 sector_auction 生成股票级样本。",
            "midday": "当前只保留市场代理、真实持仓分钟窗口和数据健康状态。",
            "afternoon": "恢复股票级午间样本前，必须先接入可信的真实持仓/人工确认观察清单。",
        }
    ]


def build_health_rows(
    context: MiddayContext,
    extra: MiddayExtraArtifacts,
    window: MiddayMorningWindow,
    position_section: dict[str, Any],
) -> tuple[list[MiddayHealthRow], list[str], str, bool]:
    warnings: list[str] = []
    observer_summary = read_dict(context.data_port_summary).get("summary", {})
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})
    kpl_live_claim = bool(kpl_summary.get("read_only_port_ready_live", False)) and not artifact_generated_after(context.kpl_http_port, "12:00")
    rows = [
        {
            "label": "tushare_morning_window",
            "tier": "midday_core_live",
            "ready": bool(window["row_count"]) and window["noon_window_complete"] and not window["after_close_replay"],
            "path": str(context.tushare_port.path),
            "note": f"proxy={window['proxy_code'] or '未知'} latest={window['latest_time'] or '未知'}",
        },
        {
            "label": "midday_theme_engine",
            "tier": "midday_core_live",
            "ready": False,
            "path": "disabled_by_review_v2",
            "note": "已停用：当前不消费 intraday_alert、竞价缓存或 sector_auction 生成午间主线。",
        },
        {
            "label": "kpl_http_live",
            "tier": "midday_supporting_live",
            "ready": kpl_live_claim,
            "path": str(context.kpl_http_port.path),
            "note": f"payload_ready={kpl_summary.get('endpoint_payload_ready', False)} success_ratio_today={kpl_summary.get('success_ratio_today', '未知')}",
        },
        {
            "label": "intraday_alert",
            "tier": "midday_supporting_live",
            "ready": False,
            "path": "disabled_by_review_v2",
            "note": "已停用：午间复盘不再消费该缓存。",
        },
        {
            "label": "morning_bidding_cache",
            "tier": "midday_supporting_live",
            "ready": False,
            "path": "disabled_by_review_v2",
            "note": "已停用：午间复盘不再消费该缓存。",
        },
        {
            "label": "market_data_observer",
            "tier": "midday_supporting_live",
            "ready": bool(observer_summary.get("observation_ready", False)),
            "path": str(context.data_port_summary.path),
            "note": f"all_components_ready_live={observer_summary.get('all_components_ready_live', False)}",
        },
        {
            "label": "sector_auction_cache",
            "tier": "midday_observational",
            "ready": False,
            "path": "disabled_by_review_v2",
            "note": "已停用：午间复盘不再消费该缓存。",
        },
    ]

    core_missing = [row["label"] for row in rows if row["tier"] == "midday_core_live" and not row["ready"]]
    supporting_missing = [row["label"] for row in rows if row["tier"] == "midday_supporting_live" and not row["ready"]]
    baseline_ready = not core_missing
    if core_missing:
        degradation_level = "degraded"
    elif supporting_missing:
        degradation_level = "partial_success"
    else:
        degradation_level = "ready"

    if window["after_close_replay"]:
        baseline_ready = False
        degradation_level = "partial_success" if degradation_level == "ready" else "degraded"
    if not window["noon_window_complete"]:
        warnings.append("Tushare 上午窗口未完整覆盖到 11:30，午间结论只能按半截样本阅读。")
    if window["interpretation"] == "证据不足":
        warnings.append("Tushare 上午窗口缺少有效开收盘价格，分钟代理结构不能作为午间定性依据。")
    if window["after_close_replay"]:
        warnings.append("当前午间报告使用的是盘后回放样本截取上午窗口，不等同于真实 11:35 的实时留痕。")
    if not kpl_live_claim:
        warnings.append("KPL HTTP live 未就绪，午间主线更偏向观察版，不把板块强弱写成确定结论。")
    if bool(kpl_summary.get("read_only_port_ready_live", False)) and artifact_generated_after(context.kpl_http_port, "12:00"):
        warnings.append("KPL HTTP 的 live 状态来自午后或盘后文件，午间版不把这类自声明 live 当成独立实时证据。")
    warnings.append("已停用午间主题/股票样本输入：不消费 top10、开盘人工建议缓存、竞价缓存、sector_auction 或 intraday_alert。")
    if bool(position_section.get("enabled")):
        warnings.append("持仓股跟踪只使用交割单净成交与前瞻持仓覆盖；旧当前态文件继续禁用。")
    else:
        warnings.append("已停用持仓股分钟跟踪：当前没有交割单或用户前瞻确认的真实持仓源，不消费旧当前态文件生成持仓结论。")
    return (rows, warnings, degradation_level, baseline_ready)


def build_summary_lines(
    context: MiddayContext,
    extra: MiddayExtraArtifacts,
    themes: list[MiddayTheme],
    window: MiddayMorningWindow,
    holding_windows: list[MiddayTrackedWindow],
    watch_windows: list[MiddayTrackedWindow],
    market_ecology: MiddayMarketEcology,
    warnings: list[str],
) -> list[str]:
    proxy_label = market_proxy_label(context, extra, window)
    theme_text = "、".join(f"{theme['name']}({theme['confidence']:.2f})" for theme in themes[:3]) if themes else "主线未稳定识别"
    holding_text = "；".join(format_tracked_window(row) for row in holding_windows[:2]) if holding_windows else "暂无可用持仓分钟样本"
    watch_text = "；".join(format_tracked_window(row) for row in watch_windows[:3]) if watch_windows else "暂无可用重点观察标的分钟样本"
    ecology_read = classify_market_ecology(market_ecology)
    first_line = (
        f"{iso_date(context.date_key)} 的市场代理样本 `{proxy_label}` "
        f"自 {time_hhmm(window['first_time']) or '未知'} 到 {time_hhmm(window['latest_time']) or '未知'} "
        f"变动 `{window['return_pct']:+.2f}%`，代理结构判定为 `{window['interpretation']}`。"
    )
    second_line = (
        f"截至午盘，主题共振主要集中在 {theme_text}，"
        f"本版只回答下午该盯什么，不把上午结构外推成全天结论。"
    )
    third_line = f"持仓股跟踪：{holding_text}；重点观察标的：{watch_text}。"
    fourth_line = (
        f"KPL 生态读数：涨停数 `{market_ecology['limit_up_count']}`，负反馈 `{market_ecology['negative_feedback_count']}`，"
        f"强势数 `{market_ecology['strong_count']}`，连板高度 `{market_ecology['high_board_count']}`，"
        f"雷达事件 `{market_ecology['radar_count']}`，结构判定为 `{ecology_read}`。"
    )
    fifth_line = f"午间需要保留的硬约束：{warnings[0]}" if warnings else "午间证据链没有出现直接失效的硬缺口。"
    return [first_line, second_line, third_line, fourth_line, fifth_line]


def build_theme_lines(themes: list[MiddayTheme], extra: MiddayExtraArtifacts) -> list[str]:
    lines: list[str] = []
    if themes:
        for theme in themes[:3]:
            lines.append(
                f"`{theme['name']}`：confidence=`{theme['confidence']:.2f}`，"
                f"alert_score=`{theme['alert_score']}`，auction_score=`{theme['auction_score']:.2f}`，"
                f"bidding_support=`{theme['positive_bidding_count']:.2f}/{theme['bidding_support_count']:.2f}`，"
                f"source_mix=`{theme['source_mix']}`，代表关键词=`{theme['representative_keyword']}`。"
            )
            lines.append(f"`{theme['name']}` 标题样本：{theme['sample_title']}")
    else:
        lines.append("午间主题/股票样本输入已停用，只保留市场代理、真实持仓分钟窗口和数据健康状态。")
    return lines


def build_afternoon_watch(themes: list[MiddayTheme], window: MiddayMorningWindow) -> list[str]:
    if not themes:
        return [
            "13:00-13:30 先看上午代理结构是否延续；若上午只是分歧拉锯，下午默认不主动拔高主线预期。",
            "若 KPL live 继续缺口，则下午只做观察清单，不把主线排名写成结论。",
        ]

    lines: list[str] = []
    for theme in themes[:3]:
        source_set = set(filter(None, theme["source_mix"].split("+")))
        has_independent_confirmation = "alert" in source_set and bool({"morning_bidding", "sector_auction"} & source_set)
        classification = "主线延续候选" if theme["confidence"] >= 0.75 and has_independent_confirmation else "分歧观察候选"
        lines.append(
            f"`{theme['name']}` / {classification}："
            f"延续条件=13:00 后同主题仍有新增共振或资金回流；"
            f"转弱信号=午间热度高但下午没有扩散，或 `{theme['name']}` 相关样本先掉队；"
            f"观察锚点=代表关键词 `{theme['representative_keyword']}` 是否继续被市场引用。"
        )
    if window["interpretation"] == "承压回落":
        lines.append("上午结构偏弱，下午先防“指数修复但题材更弱”的反抽陷阱。")
    return lines


def build_market_ecology_lines(ecology: MiddayMarketEcology) -> list[str]:
    return [
        f"实时情绪时间：`{ecology['sentiment_time'] or '未知'}`",
        (
            f"涨停数=`{ecology['limit_up_count']}`，负反馈=`{ecology['negative_feedback_count']}`，"
            f"强势数=`{ecology['strong_count']}`，连板高度=`{ecology['high_board_count']}`。"
        ),
        f"雷达事件=`{ecology['radar_count']}`，事件结构：{describe_radar_status(ecology['radar_status_counts'])}。",
        f"KPL HTTP live=`{ecology['kpl_http_live']}`，success_ratio_today=`{ecology['kpl_http_success_ratio']}`。",
        f"KPL cutoff_after_morning_close=`{ecology['kpl_cutoff_after_morning_close']}`。",
        f"市场级判断：`{classify_market_ecology(ecology)}`。",
    ]


def read_jsonl_rows(path: Path, source_id: str) -> list[dict[str, Any]]:
    assert_review_input_allowed(path, source_id)
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def build_kpl_execution_shadow_section(context: MiddayContext) -> dict[str, Any]:
    guard_path = TRACK_PATH / f"kpl_lock_king_live_guard_{context.date_key}.jsonl"
    shadow_path = TRACK_PATH / f"execution_style_shadow_{context.date_key}.jsonl"
    guard_rows = read_jsonl_rows(guard_path, "kpl_lock_king.live_guard")
    shadow_rows = read_jsonl_rows(shadow_path, "kpl_lock_king.execution_shadow")
    phase_rows: list[KplExecutionPhaseRow] = []
    review_anchors: list[dict[str, str]] = []
    live_anchor: dict[str, str] = {}
    for row in guard_rows:
        phase = str(row.get("phase", ""))
        generated_at = str(row.get("generated_at", ""))
        summary = row.get("summary") if isinstance(row.get("summary"), dict) else {}
        phase_row: KplExecutionPhaseRow = {
            "phase": phase,
            "generated_at": generated_at,
            "top_code": str(summary.get("top_code") or ""),
            "top_name": str(summary.get("top_name") or ""),
            "top_phase_score": safe_float(summary.get("top_phase_score"), 0.0),
            "candidate_count": int(safe_float(summary.get("candidate_count"), 0.0)),
            "pushed_count": int(safe_float(summary.get("pushed_count"), 0.0)),
        }
        phase_rows.append(phase_row)
        candidates = row.get("candidates") if isinstance(row.get("candidates"), list) else []
        if phase == "LOCK_WATCH":
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                role = str(candidate.get("preferred_role") or "")
                if role in {"市场最强锚样本", "持续性观察样本"}:
                    review_anchors.append(
                        {
                            "code": str(candidate.get("code") or ""),
                            "name": str(candidate.get("name") or ""),
                            "role": role,
                            "sector": str(candidate.get("source_sector") or ""),
                        }
                    )
        if phase in {"LOCK_FORMING", "LOCK_EXECUTION", "LOCK_CONFIRMED"} and phase_row["top_code"]:
            live_anchor = {
                "code": phase_row["top_code"],
                "name": phase_row["top_name"],
                "phase": phase,
                "score": f"{phase_row['top_phase_score']:.2f}",
            }

    style_counts = Counter(str(row.get("execution_style", "")) for row in shadow_rows if isinstance(row, dict))
    state_counts = Counter(str(row.get("state", "")) for row in shadow_rows if isinstance(row, dict))
    action_counts = Counter(str(row.get("action_class", "")) for row in shadow_rows if isinstance(row, dict))
    boundary_violations = [
        row for row in shadow_rows
        if not bool(row.get("shadow_only"))
        or bool(row.get("main_push_allowed"))
        or bool(row.get("auto_trade_eligible"))
        or bool(row.get("external_route_connected"))
    ]
    review_anchor_names = [f"{row['name']}({row['role']})" for row in review_anchors if row["name"]]
    relation = "no_live_anchor"
    if live_anchor and review_anchors:
        review_codes = {row["code"] for row in review_anchors}
        relation = "live_anchor_matches_review_anchor" if live_anchor["code"] in review_codes else "live_anchor_switched_from_review_anchor"
    elif live_anchor:
        relation = "live_anchor_without_review_anchor"
    return {
        "enabled": bool(guard_rows or shadow_rows),
        "trust_level": ReviewTrustLevel.L_SHADOW.value,
        "guard_path": str(guard_path),
        "shadow_path": str(shadow_path),
        "guard_rows": len(guard_rows),
        "shadow_rows": len(shadow_rows),
        "review_anchors": review_anchors,
        "live_anchor": live_anchor,
        "anchor_relation": relation,
        "phase_rows": phase_rows,
        "style_counts": dict(style_counts),
        "state_counts": dict(state_counts),
        "action_counts": dict(action_counts),
        "boundary_violation_count": len(boundary_violations),
        "readable_summary": {
            "review_anchor_text": "、".join(review_anchor_names) if review_anchor_names else "无复盘观察锚",
            "live_anchor_text": f"{live_anchor.get('name')}({live_anchor.get('phase')}, score={live_anchor.get('score')})" if live_anchor else "无实时执行锚",
        },
        "warning": "KPL 锁王 execution shadow 只用于解释上午锚切换和状态观察，不进入自动化交易或主决策。",
    }


def build_kpl_execution_lines(section: dict[str, Any]) -> list[str]:
    if not section.get("enabled"):
        return ["KPL 锁王 execution shadow 今日尚无产物，午间不输出锚切换观察。"]
    summary = section.get("readable_summary") if isinstance(section.get("readable_summary"), dict) else {}
    lines = [
        f"复盘观察锚：`{summary.get('review_anchor_text', '无')}`。",
        f"实时执行锚：`{summary.get('live_anchor_text', '无')}`。",
        f"锚关系：`{section.get('anchor_relation', 'unknown')}`。",
        (
            f"shadow 统计：rows=`{section.get('shadow_rows', 0)}`，"
            f"style={section.get('style_counts', {})}，state={section.get('state_counts', {})}，"
            f"action={section.get('action_counts', {})}。"
        ),
        f"边界违规：`{section.get('boundary_violation_count', 0)}`。",
        str(section.get("warning", "")),
    ]
    phase_rows = section.get("phase_rows") if isinstance(section.get("phase_rows"), list) else []
    for row in phase_rows[:5]:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"{row.get('generated_at', '')} `{row.get('phase', '')}`："
            f"top=`{row.get('top_name', '')}` score=`{row.get('top_phase_score', 0)}` "
            f"candidates=`{row.get('candidate_count', 0)}` pushed=`{row.get('pushed_count', 0)}`。"
        )
    return lines


def midday_no_future_function_check(window: MiddayMorningWindow, market_ecology: MiddayMarketEcology) -> bool:
    return (
        not window["after_close_replay"]
        and not market_ecology["kpl_cutoff_after_morning_close"]
        and (not window["latest_time"] or time_hhmm(window["latest_time"]) <= "11:30")
    )


def evidence_index(context: MiddayContext, extra: MiddayExtraArtifacts) -> list[MiddayArtifactReference]:
    refs = [
        context.data_port_summary,
        context.tushare_port,
        context.kpl_http_port,
    ]
    rows: list[MiddayArtifactReference] = []
    for ref in refs:
        rows.append(
            {
                "label": ref.label,
                "path": str(ref.path),
                "exists": ref.exists,
                "generated_at": ref.generated_at,
            }
        )
    return rows


def midpoint_data_cutoff(context: MiddayContext, window: MiddayMorningWindow) -> str:
    if window["latest_time"]:
        return str(window["latest_time"])
    return f"{iso_date(context.date_key)}T11:30:00+08:00"


def build_review_input_sources(
    context: MiddayContext,
    window: MiddayMorningWindow,
    market_ecology: MiddayMarketEcology,
    kpl_execution_shadow: dict[str, Any],
    position_section: dict[str, Any],
) -> list[dict[str, Any]]:
    data_cutoff = midpoint_data_cutoff(context, window)
    sources = [
        trusted_source_from_artifact(
            "tushare.minute_market_proxy",
            ReviewTrustLevel.L_MARKET_AGG,
            data_cutoff,
            context.tushare_port.generated_at or data_cutoff,
            context.tushare_port.path,
            read_dict(context.tushare_port),
            "ok" if window["row_count"] and window["noon_window_complete"] else "degraded",
        ),
        trusted_source_from_artifact(
            "kpl_http.market_ecology",
            ReviewTrustLevel.L_MARKET_AGG,
            market_ecology["sentiment_time"] or data_cutoff,
            context.kpl_http_port.generated_at or data_cutoff,
            context.kpl_http_port.path,
            read_dict(context.kpl_http_port),
            "ok" if market_ecology["kpl_http_live"] else "degraded",
        ),
    ]
    if bool(kpl_execution_shadow.get("enabled")):
        shadow_path = Path(str(kpl_execution_shadow.get("shadow_path", "")))
        sources.append(
            trusted_source_from_artifact(
                "kpl_lock_king.execution_shadow",
                ReviewTrustLevel.L_SHADOW,
                data_cutoff,
                str(context.generated_at),
                shadow_path,
                {"rows": [None] * int(safe_float(kpl_execution_shadow.get("shadow_rows"), 0.0))},
                "ok" if int(safe_float(kpl_execution_shadow.get("boundary_violation_count"), 0.0)) == 0 else "degraded",
            )
        )
    if bool(position_section.get("enabled")):
        source_path = Path(str(position_section.get("source_path") or "intel/brief_position_context.json"))
        sources.append(
            trusted_source_from_artifact(
                "user_confirmed_positions.execution_truth_and_script",
                ReviewTrustLevel.L_BROKER if str(position_section.get("trust_level")) == ReviewTrustLevel.L_BROKER.value else ReviewTrustLevel.L_CANDIDATE,
                str(position_section.get("source_trade_date") or data_cutoff),
                str(context.generated_at),
                source_path,
                {"rows": position_section.get("items", [])},
                "ok",
            )
        )
        script_paths = {
            str(item.get("script_source_path", ""))
            for item in position_section.get("items", [])
            if isinstance(item, dict) and str(item.get("script_source_path", ""))
        }
        for script_path in sorted(script_paths):
            sources.append(
                trusted_source_from_artifact(
                    "user_position_script_context",
                    ReviewTrustLevel.L_CANDIDATE,
                    data_cutoff,
                    str(context.generated_at),
                    Path(script_path),
                    {"rows": [item for item in position_section.get("items", []) if isinstance(item, dict) and str(item.get("script_source_path", "")) == script_path]},
                    "ok",
                )
            )
    return [trusted_source_to_dict(source) for source in sources]


def build_source_trust_summary(input_sources: list[dict[str, Any]]) -> dict[str, int]:
    summary = {level.value: 0 for level in ReviewTrustLevel}
    for source in input_sources:
        trust_level = str(source.get("trust_level", ""))
        if trust_level in summary:
            summary[trust_level] += 1
    return summary


def build_review_gate_decisions(
    window: MiddayMorningWindow,
    market_ecology: MiddayMarketEcology,
    baseline_ready: bool,
    position_section: dict[str, Any],
) -> dict[str, Any]:
    market_ready = (
        bool(window["row_count"])
        and window["noon_window_complete"]
        and not window["after_close_replay"]
        and market_ecology["kpl_http_live"]
        and not market_ecology["kpl_cutoff_after_morning_close"]
    )
    position_enabled = bool(position_section.get("enabled"))
    abstain_reasons = ["no_user_confirmed_watchlist", "candidate_only_for_stocks"]
    if not position_enabled:
        abstain_reasons.insert(0, "no_user_confirmed_position_source")
    # position_replay only means execution-side position context is readable.
    # It must not promote truth_loop_eligible, which is reserved for market-result truth.
    return {
        "market_level": "ready" if market_ready else "degraded",
        "theme_level": "abstain",
        "stock_watch": "disabled",
        "position_replay": "user_confirmed_positions_available" if position_enabled else "disabled_no_source",
        "truth_loop_eligible": False,
        "push_allowed": bool(market_ready and baseline_ready),
        "abstain_reasons": abstain_reasons,
        "strongest_anchor": "disabled_no_trusted_theme_source",
        "diffusion_targets": "disabled_no_anchor",
    }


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


def disabled_anchor_section() -> dict[str, Any]:
    return {
        "enabled": False,
        "disabled_reason": "no_trusted_theme_source_after_stop_consume",
        "trust_level": None,
        "evaluation_window": "09:30-11:30",
        "anchors": [],
        "warning": "市场最强锚暂不输出：午间复盘已停止消费候选池、竞价缓存和 intraday_alert。",
    }


def disabled_diffusion_section() -> dict[str, Any]:
    return {
        "enabled": False,
        "disabled_reason": "no_anchor_available",
        "trust_level": None,
        "groups": [],
        "orphan_diffusion_blocked": True,
        "warning": "扩散候选必须挂载可信市场锚；当前无锚，因此不输出扩散标的。",
    }


def markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_midday_review_{date_key}.md"


def summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_midday_review_{date_key}.json"


def render_markdown(context: MiddayContext, extra: MiddayExtraArtifacts) -> tuple[str, dict[str, Any], list[str]]:
    themes: list[MiddayTheme] = []
    window = build_midday_window(context)
    position_section = build_user_confirmed_position_section(context)
    holding_windows, watch_windows = build_tracked_windows(context, extra, position_section)
    health_rows, warnings, degradation_level, baseline_ready = build_health_rows(context, extra, window, position_section)
    market_ecology = build_market_ecology(context)
    kpl_execution_shadow = build_kpl_execution_shadow_section(context)
    input_sources = build_review_input_sources(context, window, market_ecology, kpl_execution_shadow, position_section)
    gate_decisions = build_review_gate_decisions(window, market_ecology, baseline_ready, position_section)
    proxy_label = market_proxy_label(context, extra, window)
    summary_lines = build_summary_lines(context, extra, themes, window, holding_windows, watch_windows, market_ecology, warnings)
    kpl_execution_lines = build_kpl_execution_lines(kpl_execution_shadow)
    if bool(kpl_execution_shadow.get("enabled")):
        readable_summary = kpl_execution_shadow.get("readable_summary") if isinstance(kpl_execution_shadow.get("readable_summary"), dict) else {}
        summary_lines.insert(
            2,
            (
                f"KPL 锁王观察：复盘观察锚 `{readable_summary.get('review_anchor_text', '无')}`；"
                f"实时执行锚 `{readable_summary.get('live_anchor_text', '无')}`；"
                f"关系 `{kpl_execution_shadow.get('anchor_relation', 'unknown')}`。"
            ),
        )
    theme_lines = build_theme_lines(themes, extra)
    samples = build_midday_samples(extra, themes)
    afternoon_watch = build_afternoon_watch(themes, window)

    lines: list[str] = []
    lines.append(f"# 数据港午间观察版 | {iso_date(context.date_key)}")
    lines.append("")
    lines.append(
        f"> schema=`review.v2.0` session=`midday` degradation=`{degradation_level}` "
        f"baseline=`{'ready' if baseline_ready else 'not_ready'}`"
    )
    lines.append("")
    lines.append("## 午间结论摘要")
    for row in summary_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 1. 上午一句话定性")
    for row in summary_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 2. 上午交易与情绪截面")
    lines.append(f"- 市场代理样本：`{proxy_label}`")
    lines.append(f"- 市场代理窗口：`{time_hhmm(window['first_time']) or '未知'} ~ {time_hhmm(window['latest_time']) or '未知'}`")
    lines.append(f"- 市场代理涨跌：`{window['return_pct']:+.2f}%`")
    lines.append(f"- 市场代理累计金额：`{format_amount(window['amount_total'])}`")
    lines.append(f"- 市场代理结构：`{window['interpretation']}`")
    lines.append(f"- 午盘窗口完整性：`{window['noon_window_complete']}`")
    lines.append(f"- 是否盘后回放样本：`{window['after_close_replay']}`")
    if holding_windows:
        lines.append(f"- 持仓股分钟样本：{'；'.join(format_tracked_window(row) for row in holding_windows)}")
        for row in holding_windows:
            lines.append(
                f"- 持仓识别源：`{row['name']}` 交割单日期=`{row['source_trade_date'] or '未知'}` "
                f"前瞻上下文已读取=`{row['script_covered']}`"
            )
    else:
        lines.append("- 持仓股分钟样本：暂无可用持仓分钟样本")
    if watch_windows:
        lines.append(f"- 重点观察标的分钟样本：{'；'.join(format_tracked_window(row) for row in watch_windows)}")
    else:
        lines.append("- 重点观察标的分钟样本：暂无可用重点观察标的分钟样本")
    lines.append("")
    lines.append("## 2.1 KPL 市场生态")
    for row in build_market_ecology_lines(market_ecology):
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 2.2 市场最强锚与扩散")
    lines.append("- 市场最强锚：`DISABLED`，reason=`no_trusted_theme_source_after_stop_consume`。")
    lines.append("- 扩散候选：`DISABLED`，reason=`no_anchor_available`，orphan_diffusion_blocked=`true`。")
    lines.append("- 说明：锚与扩散只允许由可信市场聚合源产生，不能由 top10、持仓、竞价缓存或盘中 alert 反推。")
    lines.append("")
    lines.append("## 2.3 KPL 锁王 shadow：复盘锚 vs 实时执行锚")
    for row in kpl_execution_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 3. 上午主线与承接")
    for row in theme_lines:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 4. 下午持续性观察")
    for row in afternoon_watch:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 5. 关键样本午盘跟踪")
    for sample in samples:
        lines.append(f"- `{sample['name']}` / {sample['role']} / 主题=`{sample['theme']}`：")
        lines.append(f"  触发逻辑：{sample['trigger']}")
        lines.append(f"  午盘观察：{sample['midday']}")
        lines.append(f"  下午要看：{sample['afternoon']}")
    lines.append("")
    lines.append("## 6. 数据港健康面板")
    lines.append("- 午间证据契约：`midday_core_live` 才能支撑下午观察主结论；`midday_supporting_live` 只补强；`midday_observational` 只提示风险。")
    for row in health_rows:
        lines.append(
            f"- `{row['label']}`：tier=`{row['tier']}` ready=`{row['ready']}` path=`{row['path']}` note={row['note']}"
        )
    for warning in warnings:
        lines.append(f"- 风险提示：{warning}")
    lines.append(f"- gate: market=`{gate_decisions['market_level']}` theme=`{gate_decisions['theme_level']}` stock_watch=`{gate_decisions['stock_watch']}` position=`{gate_decisions['position_replay']}`")
    lines.append("- forbidden_outputs 扫描：`PASS`")
    lines.append("")
    lines.append("## 证据索引")
    for ref in evidence_index(context, extra):
        lines.append(
            f"- `{ref['label']}`：path=`{ref['path']}` exists=`{ref['exists']}` generated_at=`{ref['generated_at'] or '未知'}`"
        )

    summary = {
        "schema_version": "review.v2.0",
        "legacy_schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "trading_day": iso_date(context.date_key),
        "session": "midday",
        "session_type": "midday",
        "generated_at": context.generated_at,
        "data_cutoff": midpoint_data_cutoff(context, window),
        "replay_mode": "live" if not window["after_close_replay"] else "post_close_replay",
        "degradation_level": degradation_level,
        "baseline_ready": baseline_ready,
        "input_sources": input_sources,
        "source_trust_summary": build_source_trust_summary(input_sources),
        "gate_decisions": gate_decisions,
        "warnings": warnings,
        "summary_lines": summary_lines,
        "morning_window": window,
        "market_window": window,
        "market_proxy_label": proxy_label,
        "market_ecology": market_ecology,
        "kpl_execution_shadow_section": kpl_execution_shadow,
        "position_section": position_section if bool(position_section.get("enabled")) else disabled_position_section(),
        "watch_section": disabled_watch_section(),
        "candidate_section": {
            "trust_level": "L_CANDIDATE",
            "warning": "候选池非持仓、非确认观察，当前午间复盘不输出候选个股。",
            "items": [],
        },
        "strongest_anchor_section": disabled_anchor_section(),
        "diffusion_targets_section": disabled_diffusion_section(),
        "truth_loop_eligibility": {
            "eligible": False,
            "blockers": ["user_confirmed_watchlist_empty"] if bool(position_section.get("enabled")) else ["no_user_confirmed_position_source", "user_confirmed_watchlist_empty"],
            "allowed_label_scopes": ["market_level_only"],
        },
        "forbidden_outputs": list(FORBIDDEN_OUTPUT_TERMS),
        "audit": {
            "writer_module": "review_v2.midday",
            "writer_version": "2.0.0",
            "no_future_function_check": midday_no_future_function_check(window, market_ecology),
            "schema_guard_pass": False,
            "fixture_red_team_pass": None,
        },
        "holding_windows": holding_windows,
        "watch_windows": watch_windows,
        "themes": themes,
        "samples": samples,
        "health_rows": health_rows,
        "evidence_index": evidence_index(context, extra),
    }
    summary["audit"]["schema_guard_pass"] = review_schema_guard_pass(summary)
    markdown_text = "\n".join(lines)
    assert_review_output_allowed(markdown_text)
    return (markdown_text, summary, warnings)


def write_outputs(date_key: str, markdown_text: str, summary: dict[str, Any]) -> MiddayPaths:
    report_markdown_path = markdown_path(date_key)
    report_summary_path = summary_path(date_key)
    atomic_write_text(report_markdown_path, markdown_text)
    ok = safe_json_save(str(report_summary_path), summary, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save data harbor midday review summary: {report_summary_path}")
    return {
        "markdown_path": str(report_markdown_path),
        "summary_path": str(report_summary_path),
    }


def compact_push_body(date_key: str, summary: dict[str, Any], outputs: MiddayPaths) -> str:
    replay_mode = str(summary.get("replay_mode", "unknown"))
    title_prefix = "[盘后回放] " if replay_mode != "live" else ""
    lines: list[str] = [
        f"# {title_prefix}数据港午间复盘 {iso_date(date_key)}",
        "",
        f"- 降级状态：`{summary.get('degradation_level', 'unknown')}`",
        f"- 基线就绪：`{summary.get('baseline_ready', False)}`",
        f"- replay_mode：`{replay_mode}`",
    ]
    summary_lines = summary.get("summary_lines", [])
    if isinstance(summary_lines, list) and summary_lines:
        lines.append("")
        lines.append("## 午间结论")
        for row in summary_lines[:4]:
            lines.append(f"- {row}")

    themes = summary.get("themes", [])
    if isinstance(themes, list) and themes:
        lines.append("")
        lines.append("## 上午主线")
        for row in themes[:3]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            name = row.get("name", "未命名")
            confidence = row.get("confidence", "")
            keyword = row.get("representative_keyword", "")
            source_mix = row.get("source_mix", "")
            lines.append(f"- {name}：置信={confidence}；关键词={keyword}；来源={source_mix}")

    watch_windows = summary.get("watch_windows", [])
    if isinstance(watch_windows, list) and watch_windows:
        lines.append("")
        lines.append("## 重点观察")
        for row in watch_windows[:3]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            lines.append(
                f"- {row.get('code', '')} {row.get('name', '')}："
                f"{row.get('interpretation', '')}，涨跌 `{row.get('return_pct', 0):+.2f}%`"
            )

    samples = summary.get("samples", [])
    if isinstance(samples, list) and samples:
        lines.append("")
        lines.append("## 关键样本复盘")
        for row in samples[:2]:
            if not isinstance(row, dict):
                lines.append(f"- {row}")
                continue
            name = row.get("name", "未命名")
            role = row.get("role", "样本")
            theme = row.get("theme", "主题未明")
            trigger = row.get("trigger", "")
            afternoon = row.get("afternoon", "")
            lines.append(f"- {name} / {role} / {theme}：{trigger} 下午看：{afternoon}".rstrip())

    warnings = summary.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("")
        lines.append("## 风险提示")
        for row in warnings[:3]:
            lines.append(f"- {row}")

    lines.append("")
    lines.append(f"完整报告：{outputs['markdown_path']}")
    body = "\n".join(lines)
    if len(body) > 1800:
        body = f"{body[:1700].rstrip()}\n\n内容较长，完整报告：{outputs['markdown_path']}"
    assert_review_output_allowed(body)
    return body


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    context = build_midday_context(date_key)
    extra = load_extras(date_key)
    markdown_text, summary, warnings = render_markdown(context, extra)
    if args.write:
        outputs = write_outputs(date_key, markdown_text, summary)
        gateway_outputs = write_data_harbor_gateway_outputs(
            date_key=date_key,
            session="midday_review",
            generated_at=str(summary.get("generated_at", context.generated_at)),
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            diagnostic_context={
                "session": "midday",
                "degradation_level": summary.get("degradation_level", "unknown"),
                "warnings": warnings[:5],
            },
        )
        push_ok = None
        if args.push:
            push_allowed = bool(summary.get("gate_decisions", {}).get("push_allowed", False))
            if push_allowed:
                push_ok = push_wechat(
                    f"数据港午间复盘 | {date_key}",
                    compact_push_body(date_key, summary, outputs),
                    module=MODULE,
                )
            else:
                push_ok = False
                warnings.append("复盘 gate 不允许推送，已跳过方糖推送。")
        write_task_status(
            "partial_success" if warnings or push_ok is False else "success",
            f"built data harbor midday review for {date_key}",
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            production_gateway_path=gateway_outputs["decision_path"],
            production_gateway_level=gateway_outputs["decision"]["computed_level"],
            production_gateway_fail_closed=gateway_outputs["decision"]["fail_closed"],
            session="midday",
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
    import sys

    raise SystemExit(main(sys.argv[1:]))
