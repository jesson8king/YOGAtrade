#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
S7 Catalyst Hunter.

The scanner keeps the historical output contract, but its source path is now:
KPL HTTP sector strength -> KPL HTTP sector stock list -> local T-1 truth data.
It does not depend on AkShare block_flow, Socket theme streams, or realtime
Tushare minute freshness.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Any, Dict, List, Tuple

import pandas as pd

BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
TRACK_PATH = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH = os.path.join(BASE_PATH, "daily_cache")
BASIC_CACHE_PATH = os.path.join(BASE_PATH, "basic_cache.csv")
sys.path.insert(0, BASE_PATH)

MAX_SECTORS = 8
SECTOR_STOCK_LIMIT = 300
OUTPUT_LIMIT = 15
MAX_PER_SECTOR = 5

STRICT_RULE: Dict[str, float] = {
    "pct_min": -2.0,
    "pct_max": 1.0,
    "turnover_min": 1.0,
    "turnover_max": 20.0,
    "amplitude_min": 4.0,
    "amplitude_max": 8.0,
    "mv_min": 200.0,
    "mv_max": 500.0,
}

LAST_SCAN_META: Dict[str, Any] = {}


def _to_float(value: Any, fallback: float) -> float:
    try:
        if value is None:
            return fallback
        text = str(value).strip()
        if text in ("", "--", "nan", "None"):
            return fallback
        return float(text)
    except (TypeError, ValueError):
        return fallback


def _round_float(value: Any, digits: int) -> float:
    return float(round(_to_float(value, 0.0), digits))


def _normalize_code(raw: Any) -> str:
    text = str(raw or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return ""
    return digits.zfill(6)[-6:]


def _to_ts_code(raw: Any) -> str:
    code = _normalize_code(raw)
    if not code:
        return ""
    suffix = ".SH" if code.startswith(("5", "6", "9")) else ".SZ"
    return f"{code}{suffix}"


def _cache_file(date_key: str, name: str) -> str:
    day_dir = os.path.join(DAILY_CACHE_PATH, date_key)
    for ext in ("parquet", "csv"):
        path = os.path.join(day_dir, f"{name}.{ext}")
        if os.path.exists(path):
            return path
    raise FileNotFoundError(f"Daily cache file missing: date={date_key} name={name}")


def _read_cache_frame(date_key: str, name: str) -> pd.DataFrame:
    path = _cache_file(date_key, name)
    if path.endswith(".parquet"):
        return pd.read_parquet(path)
    return pd.read_csv(path, dtype={"ts_code": str, "trade_date": str})


def _available_truth_dates() -> List[str]:
    dates: List[str] = []
    if not os.path.isdir(DAILY_CACHE_PATH):
        raise FileNotFoundError(f"Daily cache directory missing: {DAILY_CACHE_PATH}")
    for name in os.listdir(DAILY_CACHE_PATH):
        if len(name) != 8 or not name.isdigit():
            continue
        try:
            _cache_file(name, "daily")
            _cache_file(name, "daily_basic")
        except FileNotFoundError:
            continue
        dates.append(name)
    return sorted(set(dates))


def _resolve_truth_date(target_date: str) -> str:
    requested_date = str(target_date or "").strip()
    if requested_date:
        _cache_file(requested_date, "daily")
        _cache_file(requested_date, "daily_basic")
        return requested_date
    dates = _available_truth_dates()
    if not dates:
        raise FileNotFoundError("No daily_cache dates with daily and daily_basic")
    return dates[-1]


def _load_local_truth(target_date: str) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, pd.DataFrame], str, Dict[str, str]]:
    trade_date = _resolve_truth_date(target_date)
    available_dates = [item for item in _available_truth_dates() if item <= trade_date]
    if not available_dates:
        raise RuntimeError(f"No daily_cache rows on or before target date {trade_date}")

    daily_frames = [_read_cache_frame(date_key, "daily") for date_key in available_dates[-20:]]
    daily = pd.concat(daily_frames, ignore_index=True)
    daily_basic = _read_cache_frame(trade_date, "daily_basic")
    if daily.empty or daily_basic.empty:
        raise RuntimeError(f"Daily cache is empty: date={trade_date}")

    required_daily = {"ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "pct_chg", "amount"}
    required_basic = {"ts_code", "trade_date", "total_mv", "circ_mv", "turnover_rate", "volume_ratio"}
    missing_daily = required_daily - set(daily.columns)
    missing_basic = required_basic - set(daily_basic.columns)
    if missing_daily or missing_basic:
        raise RuntimeError(f"Local truth columns missing: daily={sorted(missing_daily)} basic={sorted(missing_basic)}")
    daily["ts_code"] = daily["ts_code"].astype(str)
    daily["trade_date"] = daily["trade_date"].astype(str)
    daily_basic["ts_code"] = daily_basic["ts_code"].astype(str)
    daily_basic["trade_date"] = daily_basic["trade_date"].astype(str)

    latest_basic = daily_basic[daily_basic["trade_date"] == trade_date].copy()
    if latest_basic.empty:
        raise RuntimeError(f"No daily_basic rows for target trade date {trade_date}")

    daily = daily[daily["trade_date"] <= trade_date].copy()
    daily_groups = {
        str(code): group.sort_values("trade_date").reset_index(drop=True)
        for code, group in daily.groupby("ts_code")
    }

    industry_map: Dict[str, str] = {}
    if os.path.exists(BASIC_CACHE_PATH):
        basic_cache = pd.read_csv(BASIC_CACHE_PATH, dtype={"ts_code": str})
        if {"ts_code", "industry"}.issubset(basic_cache.columns):
            industry_map = {
                str(row["ts_code"]): str(row.get("industry") or "")
                for _, row in basic_cache.iterrows()
            }

    return daily, latest_basic.set_index("ts_code"), daily_groups, trade_date, industry_map


def _load_avoid_terms() -> List[str]:
    path = os.path.join(TRACK_PATH, "sector_filter.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    terms = payload.get("avoid_sectors", [])
    if not isinstance(terms, list):
        return []
    return [str(item).strip() for item in terms if str(item).strip()]


def _is_blocked_sector(sector: str, industry: str, avoid_terms: List[str]) -> bool:
    text = f"{sector} {industry}"
    return any(term in text or text in term for term in avoid_terms)


def _kpl_date(date_key: str) -> str:
    text = str(date_key or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _parse_sector_row(row: Any, rank: int, source: str) -> Dict[str, Any]:
    if not isinstance(row, list) or len(row) < 7:
        return {}
    name = str(row[1] or "").strip()
    plate_id = str(row[0] or "").strip()
    if not name or not plate_id:
        return {}
    return {
        "plate_id": plate_id,
        "name": name,
        "chg_pct": _to_float(row[3], 0.0),
        "net_flow": _to_float(row[6], 0.0),
        "rank": rank,
        "source": source,
    }


def _fetch_hot_sectors(kpl: Any, avoid_terms: List[str], target_date: str, backfill_mode: bool) -> List[Dict[str, Any]]:
    skip_keywords = [
        "融资融券",
        "深股通",
        "沪股通",
        "同花顺",
        "转债",
        "ETF",
        "指数",
        "注册制次新",
        "近端次新",
        "次新股",
        "ST板块",
    ]

    if backfill_mode:
        date_text = _kpl_date(target_date)
        payload = kpl.get_all_sector_interval(date_text, date_text)
        source = "get_all_sector_interval"
        rows = payload.get("list", payload.get("List", [])) if isinstance(payload, dict) else []
    else:
        payload = kpl.get_sector_anomaly()
        source = "get_sector_anomaly"
        rows = payload.get("list", []) if isinstance(payload, dict) else []
        if not rows:
            payload = kpl.get_sector_list()
            source = "get_sector_list"
            rows = payload.get("list", payload.get("List", [])) if isinstance(payload, dict) else []

    sectors: List[Dict[str, Any]] = []
    for index, row in enumerate(rows[:30], start=1):
        sector = _parse_sector_row(row, index, source)
        if not sector:
            continue
        name = str(sector["name"])
        if any(keyword in name for keyword in skip_keywords):
            continue
        if _is_blocked_sector(name, "", avoid_terms):
            continue
        if float(sector["chg_pct"]) < -1.0 and float(sector["net_flow"]) <= 0:
            continue
        sectors.append(sector)

    sectors.sort(
        key=lambda item: (
            max(float(item["net_flow"]), 0.0) / 1e8,
            float(item["chg_pct"]),
            -int(item["rank"]),
        ),
        reverse=True,
    )
    return sectors[:MAX_SECTORS]


def _fetch_sector_members(kpl: Any, sector: Dict[str, Any], target_date: str, backfill_mode: bool) -> List[Any]:
    payload = kpl.get_sector_stock_list(
        str(sector["plate_id"]),
        SECTOR_STOCK_LIMIT,
        0,
        "0925",
        "1500",
        target_date if backfill_mode else "",
    )
    if not isinstance(payload, dict):
        return []
    rows = payload.get("list", payload.get("List", []))
    return rows if isinstance(rows, list) else []


def _basic_row(latest_basic: pd.DataFrame, ts_code: str) -> pd.Series | None:
    if ts_code not in latest_basic.index:
        return None
    row = latest_basic.loc[ts_code]
    if isinstance(row, pd.DataFrame):
        if row.empty:
            return None
        return row.iloc[0]
    return row


def _avg_amplitude(recent: pd.DataFrame, fallback: float) -> float:
    if recent.empty:
        return fallback
    pre_close = pd.to_numeric(recent["pre_close"], errors="coerce").replace(0, pd.NA)
    high = pd.to_numeric(recent["high"], errors="coerce")
    low = pd.to_numeric(recent["low"], errors="coerce")
    value = ((high - low) / pre_close).mean() * 100
    if pd.isna(value):
        return fallback
    return float(value)


def _is_double_limit_up(daily: pd.DataFrame) -> bool:
    if len(daily) < 2:
        return False
    last2 = pd.to_numeric(daily.tail(2)["pct_chg"], errors="coerce").fillna(0.0)
    return bool((last2 >= 9.5).all())


def _activity_score(candidate: Dict[str, Any]) -> float:
    sector_net_yi = _to_float(candidate.get("sector_net_flow_yi"), 0.0)
    sector_chg = _to_float(candidate.get("sector_chg"), 0.0)
    turnover = _to_float(candidate.get("turnover_rate"), 0.0)
    amplitude = _to_float(candidate.get("avg_amplitude"), 0.0)
    volume_ratio = _to_float(candidate.get("volume_ratio"), 0.0)
    pct_chg = _to_float(candidate.get("pct_chg"), 0.0)
    return round(
        min(max(sector_net_yi, -20.0), 80.0) * 0.7
        + max(sector_chg, 0.0) * 3.0
        + turnover * 0.5
        + amplitude * 0.7
        + volume_ratio * 2.0
        - max(pct_chg, 0.0) * 2.5
        - max(abs(pct_chg) - 2.0, 0.0),
        4,
    )


def _candidate_from_row(
    row: Any,
    rank_in_sector: int,
    sector: Dict[str, Any],
    latest_basic: pd.DataFrame,
    daily_groups: Dict[str, pd.DataFrame],
    trade_date: str,
    industry_map: Dict[str, str],
    avoid_terms: List[str],
) -> Dict[str, Any]:
    if not isinstance(row, list) or len(row) < 9:
        return {}

    code = _normalize_code(row[0])
    ts_code = _to_ts_code(code)
    stock_name = str(row[1] or "").strip()
    if not ts_code or not stock_name:
        return {}
    if "ST" in stock_name or stock_name.startswith(("退市", "DR")):
        return {}

    basic = _basic_row(latest_basic, ts_code)
    daily = daily_groups.get(ts_code)
    if basic is None or daily is None or len(daily) < 10:
        return {}

    daily = daily.sort_values("trade_date").tail(10).reset_index(drop=True)
    if _is_double_limit_up(daily):
        return {}

    latest = daily.iloc[-1]
    recent5 = daily.tail(5)
    close = _to_float(latest.get("close"), 0.0)
    low5 = _to_float(recent5["low"].min(), 0.0)
    ma10 = _to_float(daily.tail(10)["close"].mean(), 0.0)
    pct_chg = _to_float(latest.get("pct_chg"), 0.0)
    kpl_amplitude = _to_float(row[20] if len(row) > 20 else None, 0.0)
    avg_amplitude = _avg_amplitude(recent5, kpl_amplitude)

    total_mv = _to_float(basic.get("total_mv"), 0.0) / 10000.0
    circ_mv = _to_float(basic.get("circ_mv"), 0.0) / 10000.0
    turnover = _to_float(basic.get("turnover_rate"), 0.0)
    volume_ratio = _to_float(basic.get("volume_ratio"), 0.0)
    amount_yi = _to_float(latest.get("amount"), 0.0) / 100000.0
    sector_name = str(sector.get("name") or "")
    industry = industry_map.get(ts_code, "")

    if _is_blocked_sector(sector_name, industry, avoid_terms):
        return {}
    if total_mv < 30.0 or total_mv > 800.0:
        return {}
    if circ_mv < 30.0:
        return {}
    if turnover < 0.8:
        return {}
    if pct_chg > 9.5:
        return {}
    if avg_amplitude < 3.0:
        return {}
    if amount_yi < 0.8:
        return {}
    if close <= 0:
        return {}

    entry_low = round(max(low5, close * 0.97), 2)
    entry_high = round(close * 1.01, 2)
    stop_loss = round(min(low5, ma10) * 0.98, 2) if low5 > 0 and ma10 > 0 else round(close * 0.96, 2)
    target = round(close * 1.04, 2)

    candidate: Dict[str, Any] = {
        "ts_code": ts_code,
        "name": stock_name,
        "source": "catalyst_hunter",
        "trade_style": "short_term",
        "sector": sector_name,
        "sector_chg": _round_float(sector.get("chg_pct"), 3),
        "sector_net_flow_yi": _round_float(float(sector.get("net_flow", 0.0)) / 1e8, 2),
        "is_sector_leader": rank_in_sector <= 3,
        "rank_in_sector": rank_in_sector,
        "total_mv": _round_float(total_mv, 1),
        "circ_mv": _round_float(circ_mv, 1),
        "turnover_rate": _round_float(turnover, 2),
        "volume_ratio": _round_float(volume_ratio, 2),
        "amount_yi": _round_float(amount_yi, 2),
        "avg_amplitude": _round_float(avg_amplitude, 1),
        "industry": industry,
        "close": _round_float(close, 2),
        "pct_chg": _round_float(pct_chg, 2),
        "entry_zone": [float(entry_low), float(entry_high)],
        "stop_loss": float(stop_loss),
        "target": float(target),
        "feature_date": trade_date,
        "data_source": "kpl_http_sector_stock_list+jaeger_data_hub_daily_cache",
        "reason": (
            f"{sector_name}板块KPL热度命中，T-1涨幅{pct_chg:+.1f}%，"
            f"市值{total_mv:.0f}亿，振幅{avg_amplitude:.1f}%，换手{turnover:.1f}%"
        ),
    }
    candidate["catalyst_source_score"] = _activity_score(candidate)
    return candidate


def _passes_strict_rule(candidate: Dict[str, Any]) -> bool:
    pct = _to_float(candidate.get("pct_chg"), 0.0)
    turnover = _to_float(candidate.get("turnover_rate"), 0.0)
    amplitude = _to_float(candidate.get("avg_amplitude"), 0.0)
    total_mv = _to_float(candidate.get("total_mv"), 0.0)
    return (
        STRICT_RULE["pct_min"] <= pct <= STRICT_RULE["pct_max"]
        and STRICT_RULE["turnover_min"] <= turnover <= STRICT_RULE["turnover_max"]
        and STRICT_RULE["amplitude_min"] <= amplitude <= STRICT_RULE["amplitude_max"]
        and STRICT_RULE["mv_min"] <= total_mv <= STRICT_RULE["mv_max"]
    )


def _passes_activity_pullback(candidate: Dict[str, Any]) -> bool:
    return (
        _to_float(candidate.get("pct_chg"), 0.0) <= 1.0
        and _to_float(candidate.get("turnover_rate"), 0.0) >= 3.0
        and _to_float(candidate.get("avg_amplitude"), 0.0) >= 4.0
        and 100.0 <= _to_float(candidate.get("total_mv"), 0.0) <= 500.0
        and _to_float(candidate.get("volume_ratio"), 0.0) >= 1.0
    )


def _cap_by_sector(candidates: List[Dict[str, Any]], limit: int, max_per_sector: int) -> List[Dict[str, Any]]:
    selected: List[Dict[str, Any]] = []
    sector_counts: Dict[str, int] = {}
    for candidate in candidates:
        sector = str(candidate.get("sector") or "")
        if sector_counts.get(sector, 0) >= max_per_sector:
            continue
        selected.append(candidate)
        sector_counts[sector] = sector_counts.get(sector, 0) + 1
        if len(selected) >= limit:
            return selected
    if len(selected) >= limit:
        return selected

    selected_codes = {str(item.get("ts_code") or "") for item in selected}
    for candidate in candidates:
        code = str(candidate.get("ts_code") or "")
        if code in selected_codes:
            continue
        selected.append(candidate)
        selected_codes.add(code)
        if len(selected) >= limit:
            break
    return selected


def _select_candidates(candidates: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    strict = [item for item in candidates if _passes_strict_rule(item)]
    activity = [item for item in candidates if _passes_activity_pullback(item)]
    if strict:
        pool = strict
        profile = "strict_activity_pullback_without_sector_chg_gate"
    elif activity:
        pool = activity
        profile = "relaxed_activity_pullback"
    else:
        pool = candidates
        profile = "base_kpl_sector_candidate"

    ranked = sorted(pool, key=lambda item: _to_float(item.get("catalyst_source_score"), 0.0), reverse=True)
    selected = _cap_by_sector(ranked, OUTPUT_LIMIT, MAX_PER_SECTOR)
    for item in selected:
        item["source_profile"] = profile
    return selected, profile


def _candidate_push_line(rank: int, candidate: Dict[str, Any]) -> str:
    name = str(candidate.get("name") or "")
    ts_code = str(candidate.get("ts_code") or "")
    sector = str(candidate.get("sector") or "")
    pct = _round_float(candidate.get("pct_chg"), 2)
    turnover = _round_float(candidate.get("turnover_rate"), 2)
    amplitude = _round_float(candidate.get("avg_amplitude"), 1)
    total_mv = _round_float(candidate.get("total_mv"), 1)
    score = _round_float(candidate.get("catalyst_source_score"), 2)
    return (
        f"{rank}. {name} {ts_code} | {sector} | "
        f"涨幅{pct:+.2f}% | 换手{turnover:.2f}% | 振幅{amplitude:.1f}% | "
        f"市值{total_mv:.1f}亿 | 分{score:.2f}"
    )


def _format_push_payload(result: Dict[str, Any]) -> Tuple[str, str, str]:
    date_key = str(result.get("date") or "")
    candidates = result.get("candidates", [])
    if not isinstance(candidates, list):
        candidates = []
    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        source_meta = {}

    count = len(candidates)
    raw_count = source_meta.get("raw_candidate_count", "unknown")
    feature_date = str(source_meta.get("feature_date") or "unknown")
    profile = str(source_meta.get("selected_profile") or "unknown")
    data_source = str(source_meta.get("data_source") or result.get("data_source") or "unknown")
    sector_counts = source_meta.get("sector_member_counts", {})
    if isinstance(sector_counts, dict):
        sector_names = list(sector_counts.keys())[:8]
    else:
        sector_names = []

    title = f"S7催化候选 | {date_key} | {count}只"
    short = f"S7催化候选{count}只，原始池{raw_count}，特征日{feature_date}"
    lines = [
        f"## S7 catalyst_hunter {date_key}",
        "",
        f"- 状态: {source_meta.get('status', 'unknown')}",
        f"- 特征日: {feature_date}",
        f"- 数据源: {data_source}",
        f"- 原始候选池: {raw_count}",
        f"- 输出候选: {count}",
        f"- 输出画像: {profile}",
        "- 边界: 观察数据，不触发 BUY / AUTO_PASS / 交易动作",
    ]
    if sector_names:
        lines.append(f"- KPL板块: {'、'.join(sector_names)}")
    lines.extend(["", "### 候选明细"])
    if candidates:
        for rank, candidate in enumerate(candidates[:15], start=1):
            if isinstance(candidate, dict):
                lines.append(_candidate_push_line(rank, candidate))
    else:
        lines.append("本次未筛出候选，需要检查数据源或过滤条件。")
    lines.extend(["", f"产物: track/catalyst_hunter_{date_key}.json"])
    return title, "\n".join(lines), short


def _result_has_stale_feature_date(result: Dict[str, Any]) -> bool:
    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        return False
    output_date = str(result.get("date") or "")
    feature_date = str(source_meta.get("feature_date") or "")
    return bool(output_date and feature_date and output_date != feature_date)


def _apply_feature_date_guard(result: Dict[str, Any]) -> Dict[str, Any]:
    if not _result_has_stale_feature_date(result):
        return result

    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        raise TypeError("source_meta must be a dict when applying feature-date guard")
    candidates = result.get("candidates", [])
    if not isinstance(candidates, list):
        raise TypeError("candidates must be a list when applying feature-date guard")

    output_date = str(result.get("date") or "")
    feature_date = str(source_meta.get("feature_date") or "")
    stale_count = len(candidates)
    guarded_meta = dict(source_meta)
    guarded_meta["status"] = "data_stale"
    guarded_meta["target_trade_date"] = output_date
    guarded_meta["stale_reason"] = "feature_date_mismatch"
    guarded_meta["stale_candidate_count"] = stale_count
    guarded_meta["selected_count"] = 0

    print(
        f"[S7] 数据陈旧: target_trade_date={output_date} "
        f"feature_date={feature_date} stale_candidate_count={stale_count}"
    )
    return {
        **result,
        "source_meta": guarded_meta,
        "candidates": [],
        "count": 0,
    }


def push_catalyst_result(result: Dict[str, Any]) -> bool:
    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        source_meta = {}
    if str(source_meta.get("status") or "") == "data_stale":
        print("[S7] 方糖推送跳过: data_stale")
        return False

    from jaeger_core import urgent_push_wechat

    title, body, short = _format_push_payload(result)
    body = f"{short}\n\n{body}"
    ok = urgent_push_wechat(title, body, module="S7CatalystHunter")
    print(f"[S7] 方糖推送: {'ok' if ok else 'failed'}")
    return bool(ok)


def push_data_quality_diagnostic(result: Dict[str, Any]) -> bool:
    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        source_meta = {}
    date_key = str(result.get("date") or "")
    status = str(source_meta.get("status") or "unknown")
    feature_date = str(source_meta.get("feature_date") or "unknown")
    stale_reason = str(source_meta.get("stale_reason") or source_meta.get("error") or "")
    stale_count = source_meta.get("stale_candidate_count", "")
    title = f"S7源数据未达标 | {date_key} | {status}"
    short = f"S7源数据未达标 {date_key}: {status}, feature={feature_date}"
    lines = [
        f"## S7 catalyst_hunter 数据诊断 {date_key}",
        "",
        f"- 状态: {status}",
        f"- 目标日期: {date_key}",
        f"- 特征日期: {feature_date}",
        f"- 原候选数: {stale_count if stale_count != '' else source_meta.get('selected_count', 'unknown')}",
        f"- 原因: {stale_reason or 'unknown'}",
        "- 边界: 观察诊断，不触发 BUY / AUTO_PASS / 交易动作",
        "",
        f"产物: track/catalyst_hunter_{date_key}.json",
        "日志: logs/s7_catalyst_guard.jsonl",
    ]
    from jaeger_core import urgent_push_wechat

    ok = urgent_push_wechat(title, f"{short}\n\n" + "\n".join(lines), module="S7CatalystHunter")
    print(f"[S7] 数据诊断方糖推送: {'ok' if ok else 'failed'}")
    return bool(ok)


def push_catalyst_shadow_ready(result: Dict[str, Any]) -> bool:
    source_meta = result.get("source_meta", {})
    if not isinstance(source_meta, dict):
        source_meta = {}
    if str(source_meta.get("status") or "") == "data_stale":
        print("[S7] shadow_ready 推送跳过: data_stale")
        return False

    from yoga_catalyst_hunter_shadow import push_shadow_observation, run_shadow

    output_date = str(result.get("date") or "")
    payload = run_shadow(output_date, True, 15)
    ok = push_shadow_observation(payload)
    print(f"[S7] shadow 观察推送: {'ok' if ok else 'skipped_or_failed'}")
    return bool(ok)


def _read_regime() -> str:
    path = os.path.join(BASE_PATH, "regime_today.json")
    if not os.path.exists(path):
        return "OSCILLATION"
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return str(payload.get("regime") or "OSCILLATION")
    except (OSError, json.JSONDecodeError):
        return "OSCILLATION"


def scan_catalyst_candidates_for_date(target_date: str, backfill_mode: bool) -> List[Dict[str, Any]]:
    """
    Run the S7 scanner and return candidates in the historical schema.
    """
    global LAST_SCAN_META
    print("[S7] catalyst_hunter 启动：KPL HTTP + T-1 真值缓存")

    regime = _read_regime()
    if regime in ("BEAR_STRONG", "PANIC"):
        print(f"  [S7] Regime={regime}，策略暂停")
        LAST_SCAN_META = {"regime": regime, "status": "paused_by_regime"}
        return []

    try:
        from kaipanla_client import get_client
    except ImportError as exc:
        print(f"  [S7] KPL 客户端不可用: {exc}")
        LAST_SCAN_META = {"status": "kpl_client_import_failed", "error": str(exc)}
        return []

    try:
        _, latest_basic, daily_groups, trade_date, industry_map = _load_local_truth(target_date)
    except (FileNotFoundError, RuntimeError, OSError, pd.errors.ParserError, ValueError) as exc:
        print(f"  [S7] T-1 真值缓存不可用: {exc}")
        LAST_SCAN_META = {"status": "local_truth_unavailable", "error": str(exc)}
        return []

    kpl = get_client()
    avoid_terms = _load_avoid_terms()
    sectors = _fetch_hot_sectors(kpl, avoid_terms, trade_date, backfill_mode)
    if not sectors:
        print("  [S7] KPL 板块接口未产出可用板块")
        LAST_SCAN_META = {
            "status": "no_sector_rows",
            "feature_date": trade_date,
            "historical_backfill": bool(backfill_mode),
        }
        return []

    print(f"  [S7] T-1 真值日期: {trade_date}")
    print(f"  [S7] KPL 热点板块: {len(sectors)} 个")
    for sector in sectors[:5]:
        print(
            f"    {sector['name']}: {float(sector['chg_pct']):+.2f}% | "
            f"净流入{float(sector['net_flow']) / 1e8:+.1f}亿"
        )

    raw_candidates: List[Dict[str, Any]] = []
    seen_codes: set[str] = set()
    sector_member_counts: Dict[str, int] = {}

    for sector in sectors:
        rows = _fetch_sector_members(kpl, sector, trade_date, backfill_mode)
        sector_member_counts[str(sector["name"])] = len(rows)
        for rank, row in enumerate(rows, start=1):
            candidate = _candidate_from_row(
                row,
                rank,
                sector,
                latest_basic,
                daily_groups,
                trade_date,
                industry_map,
                avoid_terms,
            )
            if not candidate:
                continue
            code = str(candidate.get("ts_code") or "")
            if code in seen_codes:
                continue
            raw_candidates.append(candidate)
            seen_codes.add(code)

    selected, profile = _select_candidates(raw_candidates)
    LAST_SCAN_META = {
        "status": "ok",
        "feature_date": trade_date,
        "data_source": "kpl_http_sector_stock_list+jaeger_data_hub_daily_cache",
        "historical_backfill": bool(backfill_mode),
        "requested_date": str(target_date or ""),
        "sector_count": len(sectors),
        "sector_member_counts": sector_member_counts,
        "raw_candidate_count": len(raw_candidates),
        "selected_profile": profile,
        "selected_count": len(selected),
    }

    print(f"  [S7] 原始候选: {len(raw_candidates)} 只")
    print(f"  [S7] 输出画像: {profile}")
    print(f"  [S7] 最终输出: {len(selected)} 只")
    for candidate in selected:
        print(
            f"    {candidate['name']}({candidate['ts_code']}) | {candidate['sector']} "
            f"| 涨幅{candidate['pct_chg']:+.2f}% | 市值{candidate['total_mv']}亿 "
            f"| 振幅{candidate['avg_amplitude']}% | 换手{candidate['turnover_rate']}%"
        )

    return selected


def scan_catalyst_candidates() -> List[Dict[str, Any]]:
    return scan_catalyst_candidates_for_date("", False)


def run_s7_for_date(target_date: str, backfill_mode: bool, push_enabled: bool) -> Dict[str, Any]:
    """
    Run S7 and persist the historical catalyst_hunter artifact.
    """
    today = datetime.now().strftime("%Y%m%d")
    requested_date = str(target_date or "").strip()
    effective_backfill = bool(backfill_mode or requested_date)
    output_date = requested_date or today
    candidates = scan_catalyst_candidates_for_date(output_date if effective_backfill else "", effective_backfill)

    result: Dict[str, Any] = {
        "date": output_date,
        "scanner": "S7_CatalystHunter",
        "version": "V12.8-kpl-http",
        "data_source": "kpl_http_sector_stock_list+jaeger_data_hub_daily_cache",
        "source_meta": LAST_SCAN_META,
        "candidates": candidates,
        "count": len(candidates),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    result = _apply_feature_date_guard(result)

    save_path = os.path.join(TRACK_PATH, f"catalyst_hunter_{output_date}.json")
    with open(save_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(f"[S7] 已保存: {save_path}")

    if push_enabled:
        status = str((result.get("source_meta") or {}).get("status") or "")
        if status != "ok":
            if not push_data_quality_diagnostic(result):
                raise RuntimeError("S7CatalystHunter data-quality diagnostic push failed")
        elif not push_catalyst_result(result):
            raise RuntimeError("S7CatalystHunter push failed")
        elif not push_catalyst_shadow_ready(result):
            raise RuntimeError("S7CatalystShadow observation push failed")

    return result


def run_s7() -> Dict[str, Any]:
    return run_s7_for_date("", False, False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run S7 catalyst_hunter.")
    parser.add_argument("--date", required=False, default="")
    parser.add_argument("--backfill", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run_s7_for_date(str(args.date or ""), bool(args.backfill), bool(args.push))
