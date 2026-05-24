#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a noon observation-only Data Harbor review from noon-eligible artifacts."""

from __future__ import annotations

import argparse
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


class MiddayPaths(TypedDict):
    markdown_path: str
    summary_path: str


class MiddayArtifactReference(TypedDict):
    label: str
    path: str
    exists: bool
    generated_at: str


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
    yoga_state: LoadedArtifact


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
        yoga_state=load_json_artifact("yoga_state", TRACK_PATH / "yoga_state.json"),
    )


def load_extras(date_key: str) -> MiddayExtraArtifacts:
    return MiddayExtraArtifacts(
        intraday_alert=load_optional_json("intraday_alert", TRACK_PATH / f"intraday_alert_{date_key}.json"),
        morning_bidding=load_optional_json(
            "morning_bidding_hist",
            TRACK_PATH / "kaipanla" / f"morning_bidding_hist_{date_key}.json",
        ),
        morning_bidding_l2=load_optional_json(
            "morning_bidding_l2",
            TRACK_PATH / "kaipanla" / f"morning_bidding_l2_{date_key}.json",
        ),
        sector_auction=load_optional_json(
            "sector_auction",
            TRACK_PATH / "kaipanla" / f"sector_auction_{date_key}.json",
        ),
        opening_manual_guard=load_optional_json(
            "opening_manual_guard",
            TRACK_PATH / f"opening_manual_advice_guard_{date_key}.json",
        ),
        opening_manual_auction=load_optional_json(
            "opening_manual_auction",
            TRACK_PATH / f"opening_manual_advice_auction_{date_key}.json",
        ),
    )


def load_optional_json(label: str, path: Path) -> LoadedArtifact:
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
    mapping: dict[str, str] = {}
    yoga_state = read_dict(context.yoga_state)
    for row in yoga_state.get("positions", []):
        if isinstance(row, dict):
            code = str(row.get("ts_code", "")).strip().upper()
            name = str(row.get("name", "")).strip()
            if code and name and code not in mapping:
                mapping[code] = name
    for row in yoga_state.get("top10", []):
        if isinstance(row, dict):
            code = str(row.get("ts_code", "")).strip().upper()
            name = str(row.get("name", "")).strip()
            if code and name and code not in mapping:
                mapping[code] = name
    for artifact in (extra.opening_manual_guard, extra.opening_manual_auction):
        payload = read_dict(artifact)
        for row in payload.get("scored", []):
            if not isinstance(row, dict):
                continue
            code = str(row.get("ts_code", "")).strip().upper()
            name = str(row.get("name", "")).strip()
            if code and name and code not in mapping:
                mapping[code] = name
    mapping["510300.SH"] = mapping.get("510300.SH", "沪深300")
    return mapping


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


def tracked_window(code: str, name: str, role: str, window: MiddayMorningWindow) -> MiddayTrackedWindow:
    return {
        "code": code,
        "name": name,
        "role": role,
        "row_count": window["row_count"],
        "first_time": window["first_time"],
        "latest_time": window["latest_time"],
        "return_pct": window["return_pct"],
        "amount_total": window["amount_total"],
        "interpretation": window["interpretation"],
        "noon_window_complete": window["noon_window_complete"],
        "after_close_replay": window["after_close_replay"],
    }


def extract_watch_targets(context: MiddayContext, extra: MiddayExtraArtifacts) -> list[tuple[str, str]]:
    yoga_state = read_dict(context.yoga_state)
    name_map = code_name_map(context, extra)
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    position_codes = {
        str(row.get("ts_code", "")).strip().upper()
        for row in yoga_state.get("positions", [])
        if isinstance(row, dict)
    }
    for artifact in (extra.opening_manual_guard, extra.opening_manual_auction):
        payload = read_dict(artifact)
        for row in payload.get("scored", [])[:4]:
            if not isinstance(row, dict):
                continue
            code = str(row.get("ts_code", "")).strip().upper()
            if not code or code in seen or code in position_codes:
                continue
            targets.append((code, str(row.get("name", "")).strip() or name_map.get(code, code)))
            seen.add(code)
    for row in yoga_state.get("top10", [])[:4]:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code", "")).strip().upper()
        if not code or code in seen or code in position_codes:
            continue
        targets.append((code, str(row.get("name", "")).strip() or name_map.get(code, code)))
        seen.add(code)
    return targets[:4]


def build_tracked_windows(context: MiddayContext, extra: MiddayExtraArtifacts) -> tuple[list[MiddayTrackedWindow], list[MiddayTrackedWindow]]:
    rows = minute_rows(context)
    after_close_replay = artifact_generated_after(context.tushare_port, "12:00")
    name_map = code_name_map(context, extra)
    yoga_state = read_dict(context.yoga_state)
    available_codes = {str(row.get("ts_code", "")).strip().upper() for row in rows}

    holding_windows: list[MiddayTrackedWindow] = []
    for row in yoga_state.get("positions", []):
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code", "")).strip().upper()
        if not code or code not in available_codes:
            continue
        name = str(row.get("name", "")).strip() or name_map.get(code, code)
        window = build_window_for_code(rows, code, after_close_replay)
        if not window["row_count"]:
            continue
        holding_windows.append(tracked_window(code, name, "持仓股", window))

    watch_windows: list[MiddayTrackedWindow] = []
    for code, name in extract_watch_targets(context, extra):
        if code not in available_codes:
            continue
        window = build_window_for_code(rows, code, after_close_replay)
        if not window["row_count"]:
            continue
        watch_windows.append(tracked_window(code, name, "重点观察标的", window))
    return (holding_windows, watch_windows)


def format_tracked_window(window: MiddayTrackedWindow) -> str:
    return (
        f"`{window['name']}`(`{window['code']}`) "
        f"{window['return_pct']:+.2f}% / {window['interpretation']}"
    )


def market_proxy_label(context: MiddayContext, extra: MiddayExtraArtifacts, window: MiddayMorningWindow) -> str:
    code = window["proxy_code"] or "未知"
    name = code_name_map(context, extra).get(code, "")
    if name and name != code:
        return f"{name}({code})"
    return code


def build_midday_samples(extra: MiddayExtraArtifacts, themes: list[MiddayTheme]) -> list[MiddaySample]:
    morning_rows = merge_morning_rows(extra)
    alert_ready = bool(intraday_alert_rows(extra))
    morning_payload_live = (
        (extra.morning_bidding.exists and not artifact_generated_after(extra.morning_bidding, "12:00"))
        or (extra.morning_bidding_l2.exists and not artifact_generated_after(extra.morning_bidding_l2, "12:00"))
    )
    if not morning_rows:
        return [
            {
                "name": "样本暂缺",
                "role": "午盘样本缺口",
                "theme": "无",
                "trigger": "当前本地没有午盘前可复用的竞价样本缓存。",
                "midday": "午间版只保留主题级观察，不把缺失的个股证据伪装成结论。",
                "afternoon": "若后续补齐本地竞价缓存，再恢复股票级午盘跟踪。",
            }
        ]
    if not alert_ready and not morning_payload_live:
        return [
            {
                "name": "样本暂缺",
                "role": "午间主样本未确认",
                "theme": "主题未明",
                "trigger": "当前只有午后或盘后竞价缓存，没有午间实时主题主证据，因此不硬贴股票级主线标签。",
                "midday": "样本区保留空缺说明，避免把回放缓存包装成真实午间主样本。",
                "afternoon": "等真实午间留痕稳定后，再恢复股票级承接锚点输出。",
            }
        ]

    top_themes = [theme["name"] for theme in themes[:3]]
    if not top_themes:
        return [
            {
                "name": "样本暂缺",
                "role": "午盘样本缺口",
                "theme": "主题未明",
                "trigger": "当前午间主题没有形成稳定列表，因此不强行产出主线承接锚点。",
                "midday": "样本区只保留空缺说明，避免把无主题共振的个股包装成主线样本。",
                "afternoon": "下午若主题重新共振，再恢复股票级锚点观察。",
            }
        ]

    themed_rows = [
        row
        for row in morning_rows
        if any(row_matches_theme(row, theme_name) for theme_name in top_themes)
    ]
    if not themed_rows:
        return [
            {
                "name": "样本暂缺",
                "role": "主线未与个股共振",
                "theme": "主题未明",
                "trigger": "上午主题列表与本地竞价样本没有稳定共振，不强行指定主线承接锚样本。",
                "midday": "当前竞价样本无法证明哪只股票真正代表了上午主线承接。",
                "afternoon": "下午先观察主题是否重新与个股共振，再决定是否恢复股票级锚点。",
            }
        ]

    def primary_theme_of_row(row: MorningBiddingRow) -> str:
        names = extract_canonical_themes(row["concepts"])
        return names[0] if names else ""

    def row_score(row: MorningBiddingRow, prefer_theme: str) -> float:
        score = 0.0
        if primary_theme_of_row(row) == prefer_theme:
            score += 24.0
        if prefer_theme and row_matches_theme(row, prefer_theme):
            score += 40.0
        matched_theme_count = sum(1 for theme_name in top_themes if row_matches_theme(row, theme_name))
        score += matched_theme_count * 14.0
        score += min(max(row["auction_net"], 0.0) / 10000000.0, 15.0)
        score += row["auction_pct"] * 1.4
        score += row["auction_turnover_pct"] * 0.6
        if row["board_text"]:
            score += 3.0
        return score

    strongest_theme = top_themes[0]
    secondary_theme = top_themes[1] if len(top_themes) > 1 else strongest_theme
    lead_row = max(themed_rows, key=lambda row: row_score(row, strongest_theme))
    bridge_candidates = [
        row
        for row in themed_rows
        if row["name"] != lead_row["name"]
        and row["auction_net"] > 0
        and any(row_matches_theme(row, theme_name) for theme_name in top_themes)
    ]
    if bridge_candidates:
        bridge_row = max(
            bridge_candidates,
            key=lambda row: (
                row_matches_theme(row, secondary_theme),
                sum(1 for theme_name in top_themes if row_matches_theme(row, theme_name)),
                row_score(row, secondary_theme),
            ),
        )
    else:
        bridge_row = themed_rows[min(1, len(themed_rows) - 1)]

    lead_theme = next((theme for theme in top_themes if row_matches_theme(lead_row, theme)), "主题未明")
    bridge_theme = next((theme for theme in top_themes if row_matches_theme(bridge_row, theme)), "主题未明")

    samples: list[MiddaySample] = [
        {
            "name": lead_row["name"],
            "role": "主线承接锚样本",
            "theme": lead_theme,
            "trigger": (
                f"它与上午主题 `{lead_theme}` 有明确共振，且竞价净额 {format_amount(lead_row['auction_net'])}，"
                "更适合作为主线承接锚点。"
            ),
            "midday": (
                f"概念 `{lead_row['concepts'] or '未记录'}`，竞价涨幅 {lead_row['auction_pct']:+.2f}% ，"
                f"竞价换手 {lead_row['auction_turnover_pct']:.2f}% 。"
            ),
            "afternoon": f"下午先看 `{lead_theme}` 分歧时它是否还能稳住；稳住才算上午主线有真实承接。",
        },
        {
            "name": bridge_row["name"],
            "role": "扩散承接样本",
            "theme": bridge_theme,
            "trigger": f"它与 `{bridge_theme}` 存在共振，适合观察主线是否向外扩散。",
            "midday": (
                f"概念 `{bridge_row['concepts'] or '未记录'}`，竞价涨幅 {bridge_row['auction_pct']:+.2f}% ，"
                f"净额 {format_amount(bridge_row['auction_net'])}。"
            ),
            "afternoon": f"下午看 `{bridge_theme}` 能否跟随最强线继续扩散；承接不住，上午热度大概率只是表面共振。",
        },
    ]

    risk_threshold = -10000000.0
    risk_candidates = [
        row
        for row in themed_rows
        if row["name"] not in {lead_row["name"], bridge_row["name"]}
        and row["auction_net"] <= risk_threshold
        and row["auction_pct"] < 0
    ]
    if risk_candidates:
        risk_row = min(risk_candidates, key=lambda row: (row["auction_net"], row["auction_pct"]))
        risk_theme = next((theme for theme in top_themes if row_matches_theme(risk_row, theme)), "主题未明")
        samples.append(
            {
                "name": risk_row["name"],
                "role": "分歧风险样本",
                "theme": risk_theme,
                "trigger": f"它属于 `{risk_theme}` 观察链，且竞价净额 {format_amount(risk_row['auction_net'])}，早段承接偏弱。",
                "midday": f"概念 `{risk_row['concepts'] or '未记录'}`，竞价涨幅 {risk_row['auction_pct']:+.2f}% 。",
                "afternoon": f"如果 `{risk_theme}` 下午继续从它这一侧扩散转弱，午间主线判断需要整体下调一档。",
            }
        )
    else:
        samples.append(
            {
                "name": "暂无显著分歧样本",
                "role": "风险样本暂缺",
                "theme": "无",
                "trigger": "当前午间样本里没有同时满足负净额和负涨幅阈值的显著分歧个股。",
                "midday": "不为了凑满样本而硬指定风险锚点。",
                "afternoon": "若下午出现明显走弱样本，再补充到风险观察清单。",
            }
        )
    return samples


def build_health_rows(context: MiddayContext, extra: MiddayExtraArtifacts, window: MiddayMorningWindow) -> tuple[list[MiddayHealthRow], list[str], str, bool]:
    warnings: list[str] = []
    observer_summary = read_dict(context.data_port_summary).get("summary", {})
    kpl_summary = read_dict(context.kpl_http_port).get("summary", {})
    alert_rows = intraday_alert_rows(extra)
    morning_payload_ready = extra.morning_bidding.exists or extra.morning_bidding_l2.exists
    morning_payload_live = (
        (extra.morning_bidding.exists and not artifact_generated_after(extra.morning_bidding, "12:00"))
        or (extra.morning_bidding_l2.exists and not artifact_generated_after(extra.morning_bidding_l2, "12:00"))
    )
    sector_auction_ready = extra.sector_auction.exists and not artifact_generated_after(extra.sector_auction, "12:00")
    midday_theme_ready = bool(alert_rows) or morning_payload_live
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
            "ready": midday_theme_ready,
            "path": f"{extra.intraday_alert.path},{extra.morning_bidding_l2.path if extra.morning_bidding_l2.exists else extra.morning_bidding.path}",
            "note": "午间主题至少需要 alert 或午盘前生成的竞价缓存之一，才允许输出下午主线观察。",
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
            "ready": bool(alert_rows),
            "path": str(extra.intraday_alert.path),
            "note": f"scan_time={alert_rows[0]['scan_time'] if alert_rows else '未知'} alerts={len(alert_rows)}",
        },
        {
            "label": "morning_bidding_cache",
            "tier": "midday_supporting_live",
            "ready": morning_payload_live,
            "path": str(extra.morning_bidding_l2.path if extra.morning_bidding_l2.exists else extra.morning_bidding.path),
            "note": "优先使用本地竞价缓存，不在午间版里直接额外联网拉 KPL。",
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
            "ready": sector_auction_ready,
            "path": str(extra.sector_auction.path),
            "note": "只做午间主线扩散观察，不单独构成硬结论。",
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
    if morning_payload_ready and not morning_payload_live:
        warnings.append("竞价缓存文件来自午后或盘后留痕，午间版只把它当作辅助回放，不把它当成实时主证据。")
    if not alert_rows:
        warnings.append("午间消息/主题共振未形成稳定 alert，下午观察清单主要依赖分钟结构和竞价缓存。")
    return (rows, warnings, degradation_level, baseline_ready)


def build_summary_lines(
    context: MiddayContext,
    extra: MiddayExtraArtifacts,
    themes: list[MiddayTheme],
    window: MiddayMorningWindow,
    holding_windows: list[MiddayTrackedWindow],
    watch_windows: list[MiddayTrackedWindow],
    warnings: list[str],
) -> list[str]:
    proxy_label = market_proxy_label(context, extra, window)
    theme_text = "、".join(f"{theme['name']}({theme['confidence']:.2f})" for theme in themes[:3]) if themes else "主线未稳定识别"
    holding_text = "；".join(format_tracked_window(row) for row in holding_windows[:2]) if holding_windows else "暂无可用持仓分钟样本"
    watch_text = "；".join(format_tracked_window(row) for row in watch_windows[:3]) if watch_windows else "暂无可用重点观察标的分钟样本"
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
    fourth_line = f"午间需要保留的硬约束：{warnings[0]}" if warnings else "午间证据链没有出现直接失效的硬缺口。"
    return [first_line, second_line, third_line, fourth_line]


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
        lines.append("午间 alert 未形成稳定主题共振，只能按分钟结构和竞价样本保守观察。")

    sector_payload = read_dict(extra.sector_auction)
    sector_rows = build_sector_auction_rows(sector_payload)
    if sector_rows:
        sector_text = "；".join(
            f"{row['name']} {row['auction_pct']:+.2f}% 净额{format_amount(row['net_amount'])}"
            for row in sector_rows[:5]
        )
        lines.append(f"KPL 板块竞价扩散缓存：{sector_text}")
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


def evidence_index(context: MiddayContext, extra: MiddayExtraArtifacts) -> list[MiddayArtifactReference]:
    refs = [
        context.data_port_summary,
        context.tushare_port,
        context.kpl_http_port,
        context.yoga_state,
        extra.intraday_alert,
        extra.morning_bidding,
        extra.morning_bidding_l2,
        extra.sector_auction,
        extra.opening_manual_guard,
        extra.opening_manual_auction,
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


def markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_midday_review_{date_key}.md"


def summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_midday_review_{date_key}.json"


def render_markdown(context: MiddayContext, extra: MiddayExtraArtifacts) -> tuple[str, dict[str, Any], list[str]]:
    themes = aggregate_midday_themes(extra)
    window = build_midday_window(context)
    holding_windows, watch_windows = build_tracked_windows(context, extra)
    health_rows, warnings, degradation_level, baseline_ready = build_health_rows(context, extra, window)
    proxy_label = market_proxy_label(context, extra, window)
    summary_lines = build_summary_lines(context, extra, themes, window, holding_windows, watch_windows, warnings)
    theme_lines = build_theme_lines(themes, extra)
    samples = build_midday_samples(extra, themes)
    afternoon_watch = build_afternoon_watch(themes, window)

    lines: list[str] = []
    lines.append(f"# 数据港午间观察版 | {iso_date(context.date_key)}")
    lines.append("")
    lines.append(f"> session=`midday` degradation=`{degradation_level}` baseline=`{'ready' if baseline_ready else 'not_ready'}`")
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
    else:
        lines.append("- 持仓股分钟样本：暂无可用持仓分钟样本")
    if watch_windows:
        lines.append(f"- 重点观察标的分钟样本：{'；'.join(format_tracked_window(row) for row in watch_windows)}")
    else:
        lines.append("- 重点观察标的分钟样本：暂无可用重点观察标的分钟样本")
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
    lines.append("")
    lines.append("## 证据索引")
    for ref in evidence_index(context, extra):
        lines.append(
            f"- `{ref['label']}`：path=`{ref['path']}` exists=`{ref['exists']}` generated_at=`{ref['generated_at'] or '未知'}`"
        )

    summary = {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "session": "midday",
        "generated_at": context.generated_at,
        "degradation_level": degradation_level,
        "baseline_ready": baseline_ready,
        "warnings": warnings,
        "summary_lines": summary_lines,
        "morning_window": window,
        "market_window": window,
        "market_proxy_label": proxy_label,
        "holding_windows": holding_windows,
        "watch_windows": watch_windows,
        "themes": themes,
        "samples": samples,
        "health_rows": health_rows,
        "evidence_index": evidence_index(context, extra),
    }
    return ("\n".join(lines), summary, warnings)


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
    lines: list[str] = [
        f"# 数据港午间复盘 {iso_date(date_key)}",
        "",
        f"- 降级状态：`{summary.get('degradation_level', 'unknown')}`",
        f"- 基线就绪：`{summary.get('baseline_ready', False)}`",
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
    if len(body) <= 1800:
        return body
    return f"{body[:1700].rstrip()}\n\n内容较长，完整报告：{outputs['markdown_path']}"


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
            push_ok = push_wechat(
                f"数据港午间复盘 | {date_key}",
                compact_push_body(date_key, summary, outputs),
                module=MODULE,
            )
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
