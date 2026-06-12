#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only backtest for the limit-up pullback second-entry model."""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Sequence

import pandas as pd


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
DAILY_CACHE_PATH: str = os.path.join(BASE_PATH, "daily_cache")
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
BASIC_CACHE_PATH: str = os.path.join(BASE_PATH, "basic_cache.csv")
CONCEPT_SNAPSHOT_PATH: str = os.path.join(TRACK_PATH, "concept_cache_snapshots")
MINUTE_FEASIBILITY_CACHE_PATH: str = os.path.join(TRACK_PATH, "limitup_pullback_minute_cache")
SCHEMA_VERSION: str = "limitup_pullback_second_low_backtest_v1"
NON_ACTIONABLE_SECTOR_PROXIES: set[str] = {
    "ST板块",
    "MSCI概念",
    "富时罗素",
    "沪股通",
    "深股通",
    "融资融券",
    "证金持股",
    "转融券标的",
    "标普道琼斯A股",
}
RESEARCH_FOCUS_VARIANTS: List[str] = [
    "dry_confirmed_anchor_capped_strong_signal_4",
    "dry_confirmed_anchor_capped_strong_signal_5",
    "dry_confirmed_anchor_capped_signal_5_depth_6_15",
    "dry_confirmed_anchor_capped_signal_6_depth_6_15",
]
ROUND_TRIP_COST_BPS: List[int] = [0, 20, 50]
ENTRY_GAP_LIMITS_PCT: List[float] = [1.0, 2.0, 3.0, 5.0, 99.0]
OOS_CANDIDATE_VARIANTS: List[str] = [
    "dry_confirmed_anchor_capped_strong_signal_4",
    "dry_confirmed_anchor_capped_strong_signal_5",
    "dry_confirmed_anchor_capped_signal_5_depth_6_15",
    "dry_confirmed_anchor_capped_signal_6_depth_6_15",
]
OOS_CANDIDATE_ENTRY_GAPS_PCT: List[float] = [1.0, 2.0, 3.0]
OOS_CANDIDATE_EXIT_RULES: List[str] = [
    "hold_3_bars_close",
    "entry_plus_3_trading_days_close",
    "stop_or_ma5",
]
OOS_MIN_TRAIN_TRADES: int = 5
LIQUIDITY_AMOUNT_FLOORS_K_YUAN: List[float] = [50000.0, 100000.0, 200000.0]
LIQUIDITY_TURNOVER_FLOORS_PCT: List[float] = [1.0, 2.0]
MINUTE_OPEN_WINDOW_MINUTES: List[int] = [5, 15, 30]
MINUTE_AMOUNT_FLOOR_YUAN: float = 10_000_000.0
MINUTE_SOURCE_FAMILY: str = "persisted_port_or_relay_5min_snapshot"
WALK_FORWARD_VARIANT: str = "dry_confirmed_anchor_capped_signal_5_depth_6_15"
WALK_FORWARD_EXIT_RULE: str = "hold_3_bars_close"
WALK_FORWARD_ENTRY_GAP_LIMIT_PCT: float = 2.0
WALK_FORWARD_COST_BPS: int = 20
WALK_FORWARD_TRAIN_DAYS: int = 63
WALK_FORWARD_TEST_DAYS: int = 21


@dataclass(frozen=True)
class StrategyConfig:
    anchor_volume_ratio_min: float
    min_pullback_days: int
    max_pullback_days: int
    min_pullback_depth_pct: float
    max_pullback_depth_pct: float
    max_volume_to_anchor_ratio: float
    max_recent_volume_to_anchor_ratio: float
    confirm_volume_ratio_min: float
    confirm_pct_chg_min: float
    close_limit_tolerance: float
    max_hold_days: int


@dataclass(frozen=True)
class TradeResult:
    ts_code: str
    name: str
    anchor_date: str
    signal_date: str
    planned_entry_date: str
    entry_date: str
    exit_date: str
    next_market_day_ok: bool
    stock_trading_day_gap_count: int
    right_exit_data_sufficient: bool
    entry_open_limit_up: bool
    entry_one_price_limit_up: bool
    exit_close_limit_down_risk: bool
    exit_low_limit_down_risk: bool
    exit_rule_close_limit_down_risk: Dict[str, bool]
    exit_rule_low_limit_down_risk: Dict[str, bool]
    exit_rule_exit_dates: Dict[str, str]
    right_exit_data_sufficient_by_rule: Dict[str, bool]
    entry_price: float
    exit_price: float
    return_pct: float
    max_runup_pct: float
    max_drawdown_pct: float
    hold_days: int
    exit_reason: str
    anchor_volume_ratio: float
    pullback_depth_pct: float
    min_pullback_volume_to_anchor: float
    recent_volume_to_anchor: float
    confirm_volume_ratio: float
    signal_pct_chg: float
    signal_close: float
    signal_amount_k_yuan: float
    signal_turnover_rate: float
    signal_circ_mv: float
    signal_amount_rank_pct: float
    entry_amount_k_yuan: float
    entry_turnover_rate: float
    entry_circ_mv: float
    entry_amount_rank_pct: float
    signal_upper_shadow_ratio: float
    signal_close_position: float
    entry_gap_pct: float
    sector_proxy: str
    sector_proxy_status: str
    sector_chg_pct: float
    sector_return_3d_pct: float
    stop_line: float
    exit_rule_returns_pct: Dict[str, float]


def default_config() -> StrategyConfig:
    return StrategyConfig(
        anchor_volume_ratio_min=2.0,
        min_pullback_days=3,
        max_pullback_days=12,
        min_pullback_depth_pct=3.0,
        max_pullback_depth_pct=18.0,
        max_volume_to_anchor_ratio=0.55,
        max_recent_volume_to_anchor_ratio=0.70,
        confirm_volume_ratio_min=1.30,
        confirm_pct_chg_min=1.50,
        close_limit_tolerance=0.998,
        max_hold_days=5,
    )


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backtest the limit-up pullback second-entry model from local daily_cache data."
    )
    parser.add_argument(
        "command",
        choices=(
            "build",
            "backfill-daily-basic",
            "minute-feasibility",
            "forward-candidates",
            "collect-relay-snapshot",
            "forward-shadow-status",
            "repair-relay-snapshots",
        ),
    )
    parser.add_argument("--start-date", required=False, default="")
    parser.add_argument("--end-date", required=False, default="")
    parser.add_argument("--signal-date", required=False, default="")
    parser.add_argument("--entry-date", required=False, default="")
    parser.add_argument("--stage", required=False, default="")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit-days", required=False, default="0")
    parser.add_argument("--max-trades", required=False, default="0")
    return parser.parse_args(list(argv))


def finite_float(value: Any, fallback: float) -> float:
    if value is None:
        return fallback
    try:
        parsed: float = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(parsed):
        return fallback
    return parsed


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def price_at_or_above_limit(value: Any, limit_value: Any, tolerance: float) -> bool:
    price: float = finite_float(value, math.nan)
    limit_price: float = finite_float(limit_value, math.nan)
    return math.isfinite(price) and math.isfinite(limit_price) and price >= limit_price * tolerance


def price_at_or_below_limit(value: Any, limit_value: Any, tolerance: float) -> bool:
    price: float = finite_float(value, math.nan)
    limit_price: float = finite_float(limit_value, math.nan)
    return math.isfinite(price) and math.isfinite(limit_price) and price <= limit_price / tolerance


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")
    os.replace(tmp_path, path)


def cache_dates(start_date: str, end_date: str) -> List[str]:
    dates: List[str] = []
    for path in glob.glob(os.path.join(DAILY_CACHE_PATH, "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]")):
        date_text: str = os.path.basename(path)
        if start_date and date_text < start_date:
            continue
        if end_date and date_text > end_date:
            continue
        if os.path.exists(os.path.join(path, "daily.csv")) and os.path.exists(os.path.join(path, "stk_limit.csv")):
            dates.append(date_text)
    return sorted(set(dates))


def load_csv(path: str) -> pd.DataFrame:
    if not os.path.exists(path):
        raise FileNotFoundError(f"required csv not found: {path}")
    frame: pd.DataFrame = pd.read_csv(path, encoding="utf-8-sig")
    if frame.empty:
        raise ValueError(f"csv is empty: {path}")
    return frame


def daily_basic_path(date_text: str) -> str:
    return os.path.join(DAILY_CACHE_PATH, date_text, "daily_basic.csv")


def missing_daily_basic_dates(start_date: str, end_date: str, force: bool) -> List[str]:
    dates: List[str] = []
    for date_text in cache_dates(start_date, end_date):
        path: str = daily_basic_path(date_text)
        if force or not os.path.exists(path):
            dates.append(date_text)
    return dates


def backfill_daily_basic(start_date: str, end_date: str, force: bool, limit_days: int, write: bool) -> Dict[str, Any]:
    from jaeger_core import safe_tushare_call

    target_dates: List[str] = missing_daily_basic_dates(start_date, end_date, force)
    if limit_days > 0:
        target_dates = target_dates[:limit_days]
    rows: List[Dict[str, Any]] = []
    fields: str = (
        "ts_code,trade_date,close,turnover_rate,turnover_rate_f,volume_ratio,"
        "pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,total_share,float_share,"
        "free_share,total_mv,circ_mv"
    )
    for index, date_text in enumerate(target_dates):
        frame: pd.DataFrame = safe_tushare_call(
            "daily_basic",
            f"limitup pullback daily_basic {date_text}",
            max_retries=3,
            module="limitup_pullback",
            trade_date=date_text,
            fields=fields,
        )
        row: Dict[str, Any] = {
            "trade_date": date_text,
            "row_count": int(len(frame)) if frame is not None else 0,
            "written": False,
            "path": daily_basic_path(date_text),
        }
        if frame is not None and not frame.empty and write:
            os.makedirs(os.path.dirname(row["path"]), exist_ok=True)
            frame.to_csv(str(row["path"]), index=False, encoding="utf-8-sig")
            row["written"] = True
        rows.append(row)
        if index + 1 < len(target_dates):
            time.sleep(0.25)
    written_count: int = sum(1 for row in rows if bool(row["written"]))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "research_data_backfill_only",
        "start_date": start_date,
        "end_date": end_date,
        "force": force,
        "write": write,
        "target_date_count": len(target_dates),
        "written_date_count": written_count,
        "rows": rows,
    }


def load_daily_history(start_date: str, end_date: str) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for date_text in cache_dates(start_date, end_date):
        daily_path: str = os.path.join(DAILY_CACHE_PATH, date_text, "daily.csv")
        limit_path: str = os.path.join(DAILY_CACHE_PATH, date_text, "stk_limit.csv")
        daily_basic_path: str = os.path.join(DAILY_CACHE_PATH, date_text, "daily_basic.csv")
        daily: pd.DataFrame = load_csv(daily_path)
        limits: pd.DataFrame = load_csv(limit_path)
        merged: pd.DataFrame = daily.merge(limits, on=["ts_code", "trade_date"], how="left")
        if os.path.exists(daily_basic_path):
            daily_basic: pd.DataFrame = load_csv(daily_basic_path)
            daily_basic["trade_date"] = daily_basic["trade_date"].astype(str)
            basic_columns: List[str] = [
                column
                for column in ["ts_code", "trade_date", "turnover_rate", "turnover_rate_f", "volume_ratio", "total_mv", "circ_mv"]
                if column in daily_basic.columns
            ]
            merged["trade_date"] = merged["trade_date"].astype(str)
            merged = merged.merge(daily_basic[basic_columns], on=["ts_code", "trade_date"], how="left")
        frames.append(merged)
    if not frames:
        raise FileNotFoundError(f"no local daily cache rows matched start={start_date} end={end_date}")
    history: pd.DataFrame = pd.concat(frames, ignore_index=True)
    history["trade_date"] = history["trade_date"].astype(str)
    return history.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def data_quality_audit(history: pd.DataFrame) -> Dict[str, Any]:
    row_count: int = int(len(history))
    up_limit_missing: int = int(history["up_limit"].isna().sum()) if "up_limit" in history.columns else row_count
    down_limit_missing: int = int(history["down_limit"].isna().sum()) if "down_limit" in history.columns else row_count
    turnover_missing: int = int(history["turnover_rate"].isna().sum()) if "turnover_rate" in history.columns else row_count
    circ_mv_missing: int = int(history["circ_mv"].isna().sum()) if "circ_mv" in history.columns else row_count
    duplicate_key_count: int = int(history.duplicated(["ts_code", "trade_date"]).sum())
    return {
        "row_count": row_count,
        "trade_date_count": int(history["trade_date"].astype(str).nunique()) if "trade_date" in history.columns else 0,
        "stock_count": int(history["ts_code"].astype(str).nunique()) if "ts_code" in history.columns else 0,
        "duplicate_ts_code_trade_date_count": duplicate_key_count,
        "up_limit_missing_count": up_limit_missing,
        "up_limit_missing_pct": round(up_limit_missing / row_count * 100.0, 4) if row_count else 0.0,
        "down_limit_missing_count": down_limit_missing,
        "down_limit_missing_pct": round(down_limit_missing / row_count * 100.0, 4) if row_count else 0.0,
        "daily_basic_turnover_missing_count": turnover_missing,
        "daily_basic_turnover_missing_pct": round(turnover_missing / row_count * 100.0, 4) if row_count else 0.0,
        "daily_basic_circ_mv_missing_count": circ_mv_missing,
        "daily_basic_circ_mv_missing_pct": round(circ_mv_missing / row_count * 100.0, 4) if row_count else 0.0,
    }


def load_name_map() -> Dict[str, str]:
    if not os.path.exists(BASIC_CACHE_PATH):
        return {}
    frame: pd.DataFrame = pd.read_csv(BASIC_CACHE_PATH)
    result: Dict[str, str] = {}
    for row in frame.to_dict("records"):
        code: str = str(row.get("ts_code", ""))
        name: str = str(row.get("name", ""))
        if code and name:
            result[code] = name
    return result


def load_stock_concepts() -> Dict[str, List[str]]:
    path: str = os.path.join(BASE_PATH, "concept_cache.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    raw: Any = data.get("stock_to_concepts", {}) if isinstance(data, dict) else {}
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, List[str]] = {}
    for code, concepts in raw.items():
        if isinstance(concepts, list):
            result[str(code)] = [str(item) for item in concepts if str(item)]
    return result


def concept_cache_metadata() -> Dict[str, Any]:
    path: str = os.path.join(BASE_PATH, "concept_cache.json")
    if not os.path.exists(path):
        return {
            "path": path,
            "exists": False,
            "sha256": "",
            "source": "",
            "update_date": "",
            "stock_count": 0,
            "concept_count": 0,
            "point_in_time_status": "missing_concept_cache",
        }
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    stock_to_concepts: Any = data.get("stock_to_concepts", {}) if isinstance(data, dict) else {}
    stock_count: int = len(stock_to_concepts) if isinstance(stock_to_concepts, dict) else 0
    return {
        "path": path,
        "exists": True,
        "sha256": file_sha256(path),
        "source": str(data.get("source", "")) if isinstance(data, dict) else "",
        "update_date": str(data.get("update_date", "")) if isinstance(data, dict) else "",
        "stock_count": stock_count,
        "concept_count": int(finite_float(data.get("concept_count"), 0.0)) if isinstance(data, dict) else 0,
        "point_in_time_status": "static_current_mapping_exploratory_not_point_in_time",
    }


def concept_snapshot_path(snapshot_date: str) -> str:
    return os.path.join(CONCEPT_SNAPSHOT_PATH, f"concept_cache_{snapshot_date}.json")


def script_metadata() -> Dict[str, Any]:
    path: str = os.path.abspath(__file__)
    return {
        "path": path,
        "sha256": file_sha256(path),
    }


def frozen_scenario_manifest() -> Dict[str, Any]:
    return {
        "variant": WALK_FORWARD_VARIANT,
        "entry_gap_limit_pct": WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
        "entry_gap_decision_time": "next_open_or_relay_snapshot_after_signal",
        "entry_gap_source": "next_day_open_daily_bar_proxy_or_relay_first_open",
        "exit_rule": WALK_FORWARD_EXIT_RULE,
        "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
        "candidate_variants": OOS_CANDIDATE_VARIANTS,
        "candidate_entry_gap_limits_pct": OOS_CANDIDATE_ENTRY_GAPS_PCT,
        "candidate_exit_rules": OOS_CANDIDATE_EXIT_RULES,
        "candidate_menu_status": "frozen_no_new_threshold_tuning",
    }


def shadow_governance_thresholds() -> Dict[str, Any]:
    return {
        "min_forward_execution_clean_samples_before_judgment": 20,
        "min_snapshot_coverage_pct_before_promotion_discussion": 80.0,
        "stop_or_research_reset_conditions": [
            "forward_execution_clean_profit_factor_below_2_after_min_samples",
            "two_consecutive_preregistered_forward_windows_negative",
        ],
        "status": "research_governance_only_not_signal_thresholds",
    }


def ensure_current_concept_snapshot(snapshot_date: str) -> str:
    source_path: str = os.path.join(BASE_PATH, "concept_cache.json")
    if not os.path.exists(source_path):
        return ""
    with open(source_path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise ValueError(f"concept cache is not a json object: {source_path}")
    snapshot_payload: Dict[str, Any] = dict(data)
    snapshot_payload["snapshot_date"] = snapshot_date
    snapshot_payload["snapshot_created_at"] = datetime.now().isoformat(timespec="seconds")
    snapshot_payload["snapshot_source_path"] = source_path
    snapshot_payload["snapshot_source_sha256"] = file_sha256(source_path)
    path: str = concept_snapshot_path(snapshot_date)
    write_json_atomic(path, snapshot_payload)
    return path


def point_in_time_concept_mapping_audit() -> Dict[str, Any]:
    dated_paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(BASE_PATH, "concept_cache_*.json"))
        if os.path.basename(path).replace("concept_cache_", "").replace(".json", "").isdigit()
    )
    track_dated_paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(TRACK_PATH, "concept_cache_*.json"))
        if os.path.basename(path).replace("concept_cache_", "").replace(".json", "").isdigit()
    )
    snapshot_paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(CONCEPT_SNAPSHOT_PATH, "concept_cache_*.json"))
        if os.path.basename(path).replace("concept_cache_", "").replace(".json", "").isdigit()
    )
    available_paths: List[str] = dated_paths + track_dated_paths + snapshot_paths
    snapshot_dates: List[str] = [
        os.path.basename(path).replace("concept_cache_", "").replace(".json", "")
        for path in available_paths
    ]
    point_in_time_available: bool = len(set(snapshot_dates)) >= 2
    if not available_paths:
        sector_status: str = "excluded_from_true_oos_until_point_in_time_mapping_exists"
    elif not point_in_time_available:
        sector_status = "snapshot_retention_started_but_insufficient_for_historical_oos"
    else:
        sector_status = "dated_snapshots_detected_but_sector_filters_still_require_loader_validation"
    return {
        "point_in_time_available": point_in_time_available,
        "dated_cache_count": len(available_paths),
        "first_dated_cache": available_paths[0] if available_paths else "",
        "last_dated_cache": available_paths[-1] if available_paths else "",
        "current_static_cache": concept_cache_metadata(),
        "sector_filter_research_status": sector_status,
        "requirement": "collect dated concept_cache_YYYYMMDD.json snapshots across the tested period before using sector/concept filters as locked historical OOS inputs",
    }


def load_sector_rotation_by_date() -> Dict[str, Dict[str, float]]:
    result: Dict[str, Dict[str, float]] = {}
    for path in sorted(glob.glob(os.path.join(TRACK_PATH, "sector_rotation_*.json"))):
        date_text: str = os.path.basename(path).replace("sector_rotation_", "").replace(".json", "")
        if len(date_text) != 8 or not date_text.isdigit():
            continue
        with open(path, "r", encoding="utf-8") as file_obj:
            data: Any = json.load(file_obj)
        sector_map: Any = data.get("sector_map", {}) if isinstance(data, dict) else {}
        if not isinstance(sector_map, dict):
            continue
        values: Dict[str, float] = {}
        for name, payload in sector_map.items():
            if not isinstance(payload, dict):
                continue
            chg_pct: float = finite_float(payload.get("chg_pct"), math.nan)
            if math.isfinite(chg_pct):
                values[str(name)] = chg_pct
        result[date_text] = values
    return result


def prior_dates_map(dates: Sequence[str]) -> Dict[str, List[str]]:
    sorted_dates: List[str] = sorted(set(str(item) for item in dates))
    result: Dict[str, List[str]] = {}
    for index, date_text in enumerate(sorted_dates):
        result[date_text] = sorted_dates[max(0, index - 2) : index + 1]
    return result


def sector_proxy_for_signal(
    code: str,
    signal_date: str,
    stock_concepts: Dict[str, List[str]],
    sector_by_date: Dict[str, Dict[str, float]],
    prior_dates_by_date: Dict[str, List[str]],
) -> Dict[str, Any]:
    concepts: List[str] = stock_concepts.get(code, [])
    if not concepts:
        return {
            "sector_proxy": "",
            "sector_proxy_status": "missing_concepts",
            "sector_chg_pct": 0.0,
            "sector_return_3d_pct": 0.0,
        }
    today_map: Dict[str, float] = sector_by_date.get(signal_date, {})
    matched: List[Dict[str, Any]] = []
    for concept in concepts:
        if concept in NON_ACTIONABLE_SECTOR_PROXIES:
            continue
        if concept in today_map:
            matched.append({"name": concept, "chg_pct": today_map[concept]})
    if not matched:
        return {
            "sector_proxy": "",
            "sector_proxy_status": "no_hot_sector_match",
            "sector_chg_pct": 0.0,
            "sector_return_3d_pct": 0.0,
        }
    best: Dict[str, Any] = sorted(matched, key=lambda item: float(item["chg_pct"]), reverse=True)[0]
    sector_name: str = str(best["name"])
    sector_values: List[float] = []
    for date_text in prior_dates_by_date.get(signal_date, []):
        value: float = finite_float(sector_by_date.get(date_text, {}).get(sector_name), math.nan)
        if math.isfinite(value):
            sector_values.append(value)
    sector_return_3d: float = sum(sector_values) if len(sector_values) >= 3 else 0.0
    return {
        "sector_proxy": sector_name,
        "sector_proxy_status": "matched_hot_sector",
        "sector_chg_pct": round(float(best["chg_pct"]), 4),
        "sector_return_3d_pct": round(sector_return_3d, 4),
    }


def add_features(history: pd.DataFrame, config: StrategyConfig) -> pd.DataFrame:
    work: pd.DataFrame = history.copy()
    group = work.groupby("ts_code", sort=False)
    work["ma5"] = group["close"].rolling(window=5, min_periods=5).mean().reset_index(level=0, drop=True)
    work["ma10"] = group["close"].rolling(window=10, min_periods=10).mean().reset_index(level=0, drop=True)
    work["avg_vol_5_prev"] = group["vol"].transform(lambda series: series.shift(1).rolling(window=5, min_periods=5).mean())
    work["avg_vol_3_prev"] = group["vol"].transform(lambda series: series.shift(1).rolling(window=3, min_periods=3).mean())
    work["volume_ratio_5_prev"] = work["vol"] / work["avg_vol_5_prev"]
    work["confirm_volume_ratio_3_prev"] = work["vol"] / work["avg_vol_3_prev"]
    work["amount_rank_pct_by_day"] = work.groupby("trade_date")["amount"].rank(pct=True, method="average")
    work["is_limit_up_close"] = (
        work["up_limit"].notna()
        & (work["close"] >= work["up_limit"] * config.close_limit_tolerance)
        & (work["pct_chg"] >= 9.0)
    )
    return work.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def exit_trade(rows: pd.DataFrame, entry_index: int, stop_line: float, max_hold_days: int) -> Dict[str, Any]:
    entry_row: pd.Series = rows.iloc[entry_index]
    entry_price: float = finite_float(entry_row.get("open"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0:
        raise ValueError(f"invalid entry price at {entry_row.get('ts_code')} {entry_row.get('trade_date')}")
    exit_index: int = min(entry_index + max_hold_days - 1, len(rows) - 1)
    exit_reason: str = "max_hold"
    max_high: float = entry_price
    min_low: float = entry_price
    for index in range(entry_index, exit_index + 1):
        row: pd.Series = rows.iloc[index]
        high: float = finite_float(row.get("high"), entry_price)
        low: float = finite_float(row.get("low"), entry_price)
        close: float = finite_float(row.get("close"), entry_price)
        ma5: float = finite_float(row.get("ma5"), math.nan)
        max_high = max(max_high, high)
        min_low = min(min_low, low)
        if close < stop_line:
            exit_index = index
            exit_reason = "close_below_stop_line"
            break
        if math.isfinite(ma5) and close < ma5:
            exit_index = index
            exit_reason = "close_below_ma5"
            break
    exit_row: pd.Series = rows.iloc[exit_index]
    exit_price: float = finite_float(exit_row.get("close"), entry_price)
    return {
        "exit_index": exit_index,
        "entry_date": str(entry_row.get("trade_date", "")),
        "exit_date": str(exit_row.get("trade_date", "")),
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "return_pct": round((exit_price / entry_price - 1.0) * 100.0, 4),
        "max_runup_pct": round((max_high / entry_price - 1.0) * 100.0, 4),
        "max_drawdown_pct": round((min_low / entry_price - 1.0) * 100.0, 4),
        "hold_days": int(exit_index - entry_index + 1),
        "exit_reason": exit_reason,
    }


def fixed_exit_rule_offsets() -> Dict[str, int]:
    return {
        "fixed_t1_close": 0,
        "fixed_t2_close": 1,
        "fixed_t3_close": 2,
        "hold_3_bars_close": 2,
        "entry_plus_3_trading_days_close": 3,
        "fixed_t5_close": 4,
    }


def stop_only_exit_index(rows: pd.DataFrame, entry_index: int, stop_line: float, max_hold_days: int) -> int:
    entry_row: pd.Series = rows.iloc[entry_index]
    entry_price: float = finite_float(entry_row.get("open"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0:
        raise ValueError(f"invalid stop-only entry price at {entry_row.get('ts_code')} {entry_row.get('trade_date')}")
    exit_index: int = min(entry_index + max_hold_days - 1, len(rows) - 1)
    for index in range(entry_index, exit_index + 1):
        row: pd.Series = rows.iloc[index]
        close: float = finite_float(row.get("close"), entry_price)
        if close < stop_line:
            return index
    return exit_index


def stop_only_exit_return(rows: pd.DataFrame, entry_index: int, stop_line: float, max_hold_days: int) -> float:
    entry_row: pd.Series = rows.iloc[entry_index]
    entry_price: float = finite_float(entry_row.get("open"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0:
        raise ValueError(f"invalid stop-only entry price at {entry_row.get('ts_code')} {entry_row.get('trade_date')}")
    exit_index: int = stop_only_exit_index(rows, entry_index, stop_line, max_hold_days)
    exit_price: float = finite_float(rows.iloc[exit_index].get("close"), entry_price)
    return round((exit_price / entry_price - 1.0) * 100.0, 4)


def exit_rule_returns(rows: pd.DataFrame, entry_index: int, stop_line: float, max_hold_days: int, stop_or_ma5_return: float) -> Dict[str, float]:
    entry_row: pd.Series = rows.iloc[entry_index]
    entry_price: float = finite_float(entry_row.get("open"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0:
        raise ValueError(f"invalid exit-rule entry price at {entry_row.get('ts_code')} {entry_row.get('trade_date')}")
    result: Dict[str, float] = {"stop_or_ma5": round(stop_or_ma5_return, 4)}
    for rule_name, offset in fixed_exit_rule_offsets().items():
        exit_index: int = entry_index + offset
        if exit_index < len(rows):
            exit_price: float = finite_float(rows.iloc[exit_index].get("close"), entry_price)
            result[rule_name] = round((exit_price / entry_price - 1.0) * 100.0, 4)
    result["stop_only_5d"] = stop_only_exit_return(rows, entry_index, stop_line, max_hold_days)
    return result


def exit_rule_limit_down_risk(
    rows: pd.DataFrame,
    entry_index: int,
    stop_line: float,
    max_hold_days: int,
    stop_or_ma5_exit_index: int,
    tolerance: float,
) -> Dict[str, Dict[str, bool]]:
    exit_indices: Dict[str, int] = {"stop_or_ma5": stop_or_ma5_exit_index}
    for rule_name, offset in fixed_exit_rule_offsets().items():
        exit_index: int = entry_index + offset
        if exit_index < len(rows):
            exit_indices[rule_name] = exit_index
    exit_indices["stop_only_5d"] = stop_only_exit_index(rows, entry_index, stop_line, max_hold_days)
    close_risk: Dict[str, bool] = {}
    low_risk: Dict[str, bool] = {}
    for rule_name, exit_index in exit_indices.items():
        row: pd.Series = rows.iloc[exit_index]
        close_risk[rule_name] = price_at_or_below_limit(row.get("close"), row.get("down_limit"), tolerance)
        low_risk[rule_name] = price_at_or_below_limit(row.get("low"), row.get("down_limit"), tolerance)
    return {
        "close": close_risk,
        "low": low_risk,
    }


def exit_rule_exit_dates(
    rows: pd.DataFrame,
    entry_index: int,
    stop_line: float,
    max_hold_days: int,
    stop_or_ma5_exit_index: int,
) -> Dict[str, str]:
    exit_indices: Dict[str, int] = {"stop_or_ma5": stop_or_ma5_exit_index}
    for rule_name, offset in fixed_exit_rule_offsets().items():
        exit_index: int = entry_index + offset
        if exit_index < len(rows):
            exit_indices[rule_name] = exit_index
    exit_indices["stop_only_5d"] = stop_only_exit_index(rows, entry_index, stop_line, max_hold_days)
    return {
        rule_name: str(rows.iloc[exit_index].get("trade_date", ""))
        for rule_name, exit_index in exit_indices.items()
    }


def right_exit_data_sufficient_by_rule(rows: pd.DataFrame, entry_index: int, max_hold_days: int) -> Dict[str, bool]:
    result: Dict[str, bool] = {
        rule_name: entry_index + offset < len(rows)
        for rule_name, offset in fixed_exit_rule_offsets().items()
    }
    result["stop_or_ma5"] = entry_index < len(rows)
    result["stop_only_5d"] = entry_index + max_hold_days - 1 < len(rows)
    return result


def build_trade(
    rows: pd.DataFrame,
    anchor_index: int,
    signal_index: int,
    config: StrategyConfig,
    name_map: Dict[str, str],
    stock_concepts: Dict[str, List[str]],
    sector_by_date: Dict[str, Dict[str, float]],
    prior_dates_by_date: Dict[str, List[str]],
    market_next_date_by_date: Dict[str, str],
    market_date_index_by_date: Dict[str, int],
) -> TradeResult | None:
    entry_index: int = signal_index + 1
    if entry_index >= len(rows):
        return None
    anchor: pd.Series = rows.iloc[anchor_index]
    signal: pd.Series = rows.iloc[signal_index]
    pullback: pd.DataFrame = rows.iloc[anchor_index + 1 : signal_index]
    if pullback.empty:
        return None
    anchor_close: float = finite_float(anchor.get("close"), math.nan)
    anchor_low: float = finite_float(anchor.get("low"), math.nan)
    anchor_vol: float = finite_float(anchor.get("vol"), math.nan)
    if not all(math.isfinite(value) and value > 0 for value in [anchor_close, anchor_low, anchor_vol]):
        return None
    pullback_low_close: float = float(pullback["close"].min())
    pullback_depth_pct: float = (anchor_close / pullback_low_close - 1.0) * 100.0
    min_pullback_vol: float = float(pullback["vol"].min())
    recent_pullback_vol: float = float(pullback.tail(3)["vol"].mean())
    stop_line: float = min(anchor_low, float(pullback["low"].min()))
    code: str = str(anchor.get("ts_code", ""))
    signal_date: str = str(signal.get("trade_date", ""))
    planned_entry_date: str = market_next_date_by_date.get(signal_date, "")
    outcome: Dict[str, Any] = exit_trade(rows, entry_index, stop_line, config.max_hold_days)
    entry_date: str = str(outcome["entry_date"])
    next_market_day_ok: bool = bool(planned_entry_date) and entry_date == planned_entry_date
    signal_market_index: int = market_date_index_by_date.get(signal_date, -1)
    entry_market_index: int = market_date_index_by_date.get(entry_date, -1)
    stock_trading_day_gap_count: int = -1
    if signal_market_index >= 0 and entry_market_index >= 0:
        stock_trading_day_gap_count = max(0, entry_market_index - signal_market_index - 1)
    entry_row: pd.Series = rows.iloc[entry_index]
    exit_row: pd.Series = rows.iloc[int(outcome["exit_index"])]
    entry_open_limit_up: bool = price_at_or_above_limit(
        entry_row.get("open"),
        entry_row.get("up_limit"),
        config.close_limit_tolerance,
    )
    entry_one_price_limit_up: bool = all(
        price_at_or_above_limit(entry_row.get(field), entry_row.get("up_limit"), config.close_limit_tolerance)
        for field in ["open", "high", "low", "close"]
    )
    exit_close_limit_down_risk: bool = price_at_or_below_limit(
        exit_row.get("close"),
        exit_row.get("down_limit"),
        config.close_limit_tolerance,
    )
    exit_low_limit_down_risk: bool = price_at_or_below_limit(
        exit_row.get("low"),
        exit_row.get("down_limit"),
        config.close_limit_tolerance,
    )
    exit_rule_limit_risk: Dict[str, Dict[str, bool]] = exit_rule_limit_down_risk(
        rows,
        entry_index,
        stop_line,
        config.max_hold_days,
        int(outcome["exit_index"]),
        config.close_limit_tolerance,
    )
    rule_exit_dates: Dict[str, str] = exit_rule_exit_dates(
        rows,
        entry_index,
        stop_line,
        config.max_hold_days,
        int(outcome["exit_index"]),
    )
    rule_data_sufficient: Dict[str, bool] = right_exit_data_sufficient_by_rule(
        rows,
        entry_index,
        config.max_hold_days,
    )
    signal_high: float = finite_float(signal.get("high"), math.nan)
    signal_low: float = finite_float(signal.get("low"), math.nan)
    signal_open: float = finite_float(signal.get("open"), math.nan)
    signal_close: float = finite_float(signal.get("close"), math.nan)
    signal_amount_k_yuan: float = finite_float(signal.get("amount"), 0.0)
    signal_turnover_rate: float = finite_float(signal.get("turnover_rate"), 0.0)
    signal_circ_mv: float = finite_float(signal.get("circ_mv"), 0.0)
    signal_amount_rank_pct: float = finite_float(signal.get("amount_rank_pct_by_day"), 0.0)
    entry_amount_k_yuan: float = finite_float(entry_row.get("amount"), 0.0)
    entry_turnover_rate: float = finite_float(entry_row.get("turnover_rate"), 0.0)
    entry_circ_mv: float = finite_float(entry_row.get("circ_mv"), 0.0)
    entry_amount_rank_pct: float = finite_float(entry_row.get("amount_rank_pct_by_day"), 0.0)
    signal_range: float = signal_high - signal_low
    signal_upper_shadow_ratio: float = 0.0
    signal_close_position: float = 0.0
    if math.isfinite(signal_range) and signal_range > 0:
        signal_upper_shadow_ratio = (signal_high - max(signal_open, signal_close)) / signal_range
        signal_close_position = (signal_close - signal_low) / signal_range
    entry_price: float = float(outcome["entry_price"])
    entry_gap_pct: float = 0.0
    if math.isfinite(signal_close) and signal_close > 0:
        entry_gap_pct = (entry_price / signal_close - 1.0) * 100.0
    rule_returns: Dict[str, float] = exit_rule_returns(
        rows,
        entry_index,
        stop_line,
        config.max_hold_days,
        float(outcome["return_pct"]),
    )
    sector_proxy: Dict[str, Any] = sector_proxy_for_signal(
        code,
        signal_date,
        stock_concepts,
        sector_by_date,
        prior_dates_by_date,
    )
    return TradeResult(
        ts_code=code,
        name=name_map.get(code, ""),
        anchor_date=str(anchor.get("trade_date", "")),
        signal_date=signal_date,
        planned_entry_date=planned_entry_date,
        entry_date=entry_date,
        exit_date=str(outcome["exit_date"]),
        next_market_day_ok=next_market_day_ok,
        stock_trading_day_gap_count=stock_trading_day_gap_count,
        right_exit_data_sufficient=entry_index + config.max_hold_days - 1 < len(rows),
        entry_open_limit_up=entry_open_limit_up,
        entry_one_price_limit_up=entry_one_price_limit_up,
        exit_close_limit_down_risk=exit_close_limit_down_risk,
        exit_low_limit_down_risk=exit_low_limit_down_risk,
        exit_rule_close_limit_down_risk=exit_rule_limit_risk["close"],
        exit_rule_low_limit_down_risk=exit_rule_limit_risk["low"],
        exit_rule_exit_dates=rule_exit_dates,
        right_exit_data_sufficient_by_rule=rule_data_sufficient,
        entry_price=entry_price,
        exit_price=float(outcome["exit_price"]),
        return_pct=float(outcome["return_pct"]),
        max_runup_pct=float(outcome["max_runup_pct"]),
        max_drawdown_pct=float(outcome["max_drawdown_pct"]),
        hold_days=int(outcome["hold_days"]),
        exit_reason=str(outcome["exit_reason"]),
        anchor_volume_ratio=round(finite_float(anchor.get("volume_ratio_5_prev"), 0.0), 4),
        pullback_depth_pct=round(pullback_depth_pct, 4),
        min_pullback_volume_to_anchor=round(min_pullback_vol / anchor_vol, 4),
        recent_volume_to_anchor=round(recent_pullback_vol / anchor_vol, 4),
        confirm_volume_ratio=round(finite_float(signal.get("confirm_volume_ratio_3_prev"), 0.0), 4),
        signal_pct_chg=round(finite_float(signal.get("pct_chg"), 0.0), 4),
        signal_close=round(signal_close, 4),
        signal_amount_k_yuan=round(signal_amount_k_yuan, 4),
        signal_turnover_rate=round(signal_turnover_rate, 4),
        signal_circ_mv=round(signal_circ_mv, 4),
        signal_amount_rank_pct=round(signal_amount_rank_pct, 4),
        entry_amount_k_yuan=round(entry_amount_k_yuan, 4),
        entry_turnover_rate=round(entry_turnover_rate, 4),
        entry_circ_mv=round(entry_circ_mv, 4),
        entry_amount_rank_pct=round(entry_amount_rank_pct, 4),
        signal_upper_shadow_ratio=round(signal_upper_shadow_ratio, 4),
        signal_close_position=round(signal_close_position, 4),
        entry_gap_pct=round(entry_gap_pct, 4),
        sector_proxy=str(sector_proxy.get("sector_proxy", "")),
        sector_proxy_status=str(sector_proxy.get("sector_proxy_status", "")),
        sector_chg_pct=round(finite_float(sector_proxy.get("sector_chg_pct"), 0.0), 4),
        sector_return_3d_pct=round(finite_float(sector_proxy.get("sector_return_3d_pct"), 0.0), 4),
        stop_line=round(stop_line, 4),
        exit_rule_returns_pct=rule_returns,
    )


def row_is_signal(
    rows: pd.DataFrame,
    anchor_index: int,
    signal_index: int,
    config: StrategyConfig,
) -> bool:
    distance: int = signal_index - anchor_index
    if distance < config.min_pullback_days or distance > config.max_pullback_days:
        return False
    anchor: pd.Series = rows.iloc[anchor_index]
    signal: pd.Series = rows.iloc[signal_index]
    pullback: pd.DataFrame = rows.iloc[anchor_index + 1 : signal_index]
    if pullback.empty:
        return False
    anchor_close: float = finite_float(anchor.get("close"), math.nan)
    anchor_low: float = finite_float(anchor.get("low"), math.nan)
    anchor_vol: float = finite_float(anchor.get("vol"), math.nan)
    if not all(math.isfinite(value) and value > 0 for value in [anchor_close, anchor_low, anchor_vol]):
        return False
    pullback_low_close: float = float(pullback["close"].min())
    pullback_depth_pct: float = (anchor_close / pullback_low_close - 1.0) * 100.0
    if pullback_depth_pct < config.min_pullback_depth_pct:
        return False
    if pullback_depth_pct > config.max_pullback_depth_pct:
        return False
    min_pullback_volume_to_anchor: float = float(pullback["vol"].min()) / anchor_vol
    if min_pullback_volume_to_anchor > config.max_volume_to_anchor_ratio:
        return False
    recent_volume_to_anchor: float = float(pullback.tail(3)["vol"].mean()) / anchor_vol
    if recent_volume_to_anchor > config.max_recent_volume_to_anchor_ratio:
        return False
    signal_close: float = finite_float(signal.get("close"), math.nan)
    signal_open: float = finite_float(signal.get("open"), math.nan)
    signal_ma5: float = finite_float(signal.get("ma5"), math.nan)
    signal_ma10: float = finite_float(signal.get("ma10"), math.nan)
    if not all(math.isfinite(value) for value in [signal_close, signal_open, signal_ma5, signal_ma10]):
        return False
    if signal_close <= signal_open:
        return False
    if signal_close <= signal_ma5 or signal_close <= signal_ma10:
        return False
    if finite_float(signal.get("pct_chg"), 0.0) < config.confirm_pct_chg_min:
        return False
    if finite_float(signal.get("confirm_volume_ratio_3_prev"), 0.0) < config.confirm_volume_ratio_min:
        return False
    if float(pullback["close"].min()) < anchor_low * 0.97:
        return False
    return True


def latest_available_cache_date(start_date: str, end_date: str) -> str:
    dates: List[str] = cache_dates(start_date, end_date)
    return dates[-1] if dates else ""


def next_trading_date_after(date_text: str) -> str:
    from jaeger_core import safe_tushare_call

    end_date: str = (datetime.strptime(date_text, "%Y%m%d") + timedelta(days=14)).strftime("%Y%m%d")
    frame: pd.DataFrame = safe_tushare_call(
        "trade_cal",
        f"next trading day after {date_text}",
        max_retries=2,
        module="limitup_pullback",
        exchange="SSE",
        start_date=date_text,
        end_date=end_date,
        fields="cal_date,is_open",
    )
    if frame is not None and not frame.empty and "cal_date" in frame.columns:
        open_dates: List[str] = [
            str(row.get("cal_date", ""))
            for row in frame.to_dict("records")
            if str(row.get("cal_date", "")) > date_text and int(finite_float(row.get("is_open"), 0.0)) == 1
        ]
        if open_dates:
            return sorted(open_dates)[0]
    cursor: datetime = datetime.strptime(date_text, "%Y%m%d")
    for _ in range(1, 15):
        cursor = cursor + timedelta(days=1)
        if cursor.weekday() < 5:
            return cursor.strftime("%Y%m%d")
    return ""


def pending_candidate_matches_focus(candidate: Dict[str, Any]) -> bool:
    return (
        finite_float(candidate.get("min_pullback_volume_to_anchor"), 99.0) <= 0.35
        and finite_float(candidate.get("recent_volume_to_anchor"), 99.0) <= 0.50
        and finite_float(candidate.get("confirm_volume_ratio"), 0.0) >= 1.50
        and finite_float(candidate.get("anchor_volume_ratio"), 99.0) <= 6.00
        and finite_float(candidate.get("signal_pct_chg"), 0.0) >= 5.00
        and finite_float(candidate.get("pullback_depth_pct"), 0.0) >= 6.00
        and finite_float(candidate.get("pullback_depth_pct"), 99.0) <= 15.00
    )


def build_forward_candidate_row(
    rows: pd.DataFrame,
    anchor_index: int,
    signal_index: int,
    config: StrategyConfig,
    name_map: Dict[str, str],
    stock_concepts: Dict[str, List[str]],
    sector_by_date: Dict[str, Dict[str, float]],
    prior_dates_by_date: Dict[str, List[str]],
    planned_entry_date: str,
) -> Dict[str, Any]:
    anchor: pd.Series = rows.iloc[anchor_index]
    signal: pd.Series = rows.iloc[signal_index]
    pullback: pd.DataFrame = rows.iloc[anchor_index + 1 : signal_index]
    anchor_close: float = finite_float(anchor.get("close"), math.nan)
    anchor_low: float = finite_float(anchor.get("low"), math.nan)
    anchor_vol: float = finite_float(anchor.get("vol"), math.nan)
    pullback_low_close: float = float(pullback["close"].min())
    pullback_depth_pct: float = (anchor_close / pullback_low_close - 1.0) * 100.0
    min_pullback_vol: float = float(pullback["vol"].min())
    recent_pullback_vol: float = float(pullback.tail(3)["vol"].mean())
    stop_line: float = min(anchor_low, float(pullback["low"].min()))
    code: str = str(anchor.get("ts_code", ""))
    signal_date: str = str(signal.get("trade_date", ""))
    signal_high: float = finite_float(signal.get("high"), math.nan)
    signal_low: float = finite_float(signal.get("low"), math.nan)
    signal_open: float = finite_float(signal.get("open"), math.nan)
    signal_close: float = finite_float(signal.get("close"), math.nan)
    signal_range: float = signal_high - signal_low
    signal_upper_shadow_ratio: float = 0.0
    signal_close_position: float = 0.0
    if math.isfinite(signal_range) and signal_range > 0:
        signal_upper_shadow_ratio = (signal_high - max(signal_open, signal_close)) / signal_range
        signal_close_position = (signal_close - signal_low) / signal_range
    sector_proxy: Dict[str, Any] = sector_proxy_for_signal(
        code,
        signal_date,
        stock_concepts,
        sector_by_date,
        prior_dates_by_date,
    )
    candidate: Dict[str, Any] = {
        "ts_code": code,
        "name": name_map.get(code, ""),
        "anchor_date": str(anchor.get("trade_date", "")),
        "signal_date": signal_date,
        "planned_entry_date": planned_entry_date,
        "entry_gap_status": "pending_until_next_open_snapshot",
        "anchor_volume_ratio": round(finite_float(anchor.get("volume_ratio_5_prev"), 0.0), 4),
        "pullback_depth_pct": round(pullback_depth_pct, 4),
        "min_pullback_volume_to_anchor": round(min_pullback_vol / anchor_vol, 4),
        "recent_volume_to_anchor": round(recent_pullback_vol / anchor_vol, 4),
        "confirm_volume_ratio": round(finite_float(signal.get("confirm_volume_ratio_3_prev"), 0.0), 4),
        "signal_pct_chg": round(finite_float(signal.get("pct_chg"), 0.0), 4),
        "signal_close": round(signal_close, 4),
        "signal_amount_k_yuan": round(finite_float(signal.get("amount"), 0.0), 4),
        "signal_turnover_rate": round(finite_float(signal.get("turnover_rate"), 0.0), 4),
        "signal_circ_mv": round(finite_float(signal.get("circ_mv"), 0.0), 4),
        "signal_amount_rank_pct": round(finite_float(signal.get("amount_rank_pct_by_day"), 0.0), 4),
        "signal_upper_shadow_ratio": round(signal_upper_shadow_ratio, 4),
        "signal_close_position": round(signal_close_position, 4),
        "sector_proxy": str(sector_proxy.get("sector_proxy", "")),
        "sector_proxy_status": str(sector_proxy.get("sector_proxy_status", "")),
        "sector_chg_pct": round(finite_float(sector_proxy.get("sector_chg_pct"), 0.0), 4),
        "sector_return_3d_pct": round(finite_float(sector_proxy.get("sector_return_3d_pct"), 0.0), 4),
        "stop_line": round(stop_line, 4),
    }
    candidate["focus_variant_pending_gap_match"] = pending_candidate_matches_focus(candidate)
    return candidate


def build_forward_candidates_report(start_date: str, end_date: str, signal_date: str) -> Dict[str, Any]:
    config: StrategyConfig = default_config()
    resolved_signal_date: str = signal_date or latest_available_cache_date(start_date, end_date)
    if not resolved_signal_date:
        raise FileNotFoundError(f"no cache date available start={start_date} end={end_date}")
    history: pd.DataFrame = load_daily_history(start_date, resolved_signal_date)
    features: pd.DataFrame = add_features(history, config)
    dates: List[str] = sorted(features["trade_date"].astype(str).unique().tolist())
    name_map: Dict[str, str] = load_name_map()
    stock_concepts: Dict[str, List[str]] = load_stock_concepts()
    sector_by_date: Dict[str, Dict[str, float]] = load_sector_rotation_by_date()
    prior_dates_by_date: Dict[str, List[str]] = prior_dates_map(dates)
    planned_entry_date: str = next_trading_date_after(resolved_signal_date)
    candidates: List[Dict[str, Any]] = []
    for _, rows in features.groupby("ts_code", sort=False):
        ordered: pd.DataFrame = rows.sort_values("trade_date").reset_index(drop=True)
        matching_signal_indices: List[int] = [
            int(index)
            for index, row in ordered.iterrows()
            if str(row.get("trade_date", "")) == resolved_signal_date
        ]
        if not matching_signal_indices:
            continue
        signal_index: int = matching_signal_indices[0]
        for anchor_index in range(max(0, signal_index - config.max_pullback_days), signal_index):
            anchor: pd.Series = ordered.iloc[anchor_index]
            if not (
                bool(anchor.get("is_limit_up_close"))
                and finite_float(anchor.get("volume_ratio_5_prev"), 0.0) >= config.anchor_volume_ratio_min
            ):
                continue
            if row_is_signal(ordered, anchor_index, signal_index, config):
                candidates.append(
                    build_forward_candidate_row(
                        ordered,
                        anchor_index,
                        signal_index,
                        config,
                        name_map,
                        stock_concepts,
                        sector_by_date,
                        prior_dates_by_date,
                        planned_entry_date,
                    )
                )
                break
    selected_candidates: List[Dict[str, Any]] = [
        candidate for candidate in candidates if bool(candidate.get("focus_variant_pending_gap_match"))
    ]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "forward_shadow_observation_candidates_only",
        "signal_date": resolved_signal_date,
        "planned_entry_date": planned_entry_date,
        "scenario": {
            "variant": WALK_FORWARD_VARIANT,
            "entry_gap_limit_pct": WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            "entry_gap_status": "not_applied_until_next_open_snapshot",
            "exit_rule": WALK_FORWARD_EXIT_RULE,
            "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
        },
        "candidate_count": len(candidates),
        "selected_candidate_count": len(selected_candidates),
        "candidates": candidates,
        "selected_candidates": selected_candidates,
    }


def backtest(
    feature_frame: pd.DataFrame,
    config: StrategyConfig,
    name_map: Dict[str, str],
    stock_concepts: Dict[str, List[str]],
    sector_by_date: Dict[str, Dict[str, float]],
    prior_dates_by_date: Dict[str, List[str]],
    market_next_date_by_date: Dict[str, str],
    market_date_index_by_date: Dict[str, int],
) -> List[TradeResult]:
    trades: List[TradeResult] = []
    for _, rows in feature_frame.groupby("ts_code", sort=False):
        ordered: pd.DataFrame = rows.sort_values("trade_date").reset_index(drop=True)
        anchor_indices: List[int] = [
            int(index)
            for index, row in ordered.iterrows()
            if bool(row.get("is_limit_up_close")) and finite_float(row.get("volume_ratio_5_prev"), 0.0) >= config.anchor_volume_ratio_min
        ]
        used_signal_dates: set[str] = set()
        for anchor_index in anchor_indices:
            max_signal_index: int = min(anchor_index + config.max_pullback_days, len(ordered) - 2)
            for signal_index in range(anchor_index + config.min_pullback_days, max_signal_index + 1):
                signal_date: str = str(ordered.iloc[signal_index].get("trade_date", ""))
                if signal_date in used_signal_dates:
                    continue
                if row_is_signal(ordered, anchor_index, signal_index, config):
                    trade: TradeResult | None = build_trade(
                        ordered,
                        anchor_index,
                        signal_index,
                        config,
                        name_map,
                        stock_concepts,
                        sector_by_date,
                        prior_dates_by_date,
                        market_next_date_by_date,
                        market_date_index_by_date,
                    )
                    if trade is not None:
                        trades.append(trade)
                        used_signal_dates.add(signal_date)
                    break
    return trades


def summarize(trades: List[TradeResult]) -> Dict[str, Any]:
    returns: List[float] = [trade.return_pct for trade in trades]
    wins: List[float] = [value for value in returns if value > 0]
    losses: List[float] = [value for value in returns if value <= 0]
    total: int = len(trades)
    avg_return: float = sum(returns) / total if total else 0.0
    avg_win: float = sum(wins) / len(wins) if wins else 0.0
    avg_loss: float = sum(losses) / len(losses) if losses else 0.0
    profit_factor: float = abs(sum(wins) / sum(losses)) if losses and sum(losses) != 0 else (99.9 if wins else 0.0)
    exit_counts: Dict[str, int] = {}
    for trade in trades:
        exit_counts[trade.exit_reason] = exit_counts.get(trade.exit_reason, 0) + 1
    return {
        "total_trades": total,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": round(len(wins) / total * 100.0, 2) if total else 0.0,
        "avg_return_pct": round(avg_return, 4),
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "profit_factor": round(profit_factor, 4),
        "best_return_pct": round(max(returns), 4) if returns else 0.0,
        "worst_return_pct": round(min(returns), 4) if returns else 0.0,
        "avg_hold_days": round(sum(trade.hold_days for trade in trades) / total, 2) if total else 0.0,
        "exit_counts": exit_counts,
    }


def count_flagged_trades(trades: List[TradeResult], field_name: str) -> int:
    return sum(1 for trade in trades if bool(getattr(trade, field_name)))


def trade_audit_summary(trades: List[TradeResult]) -> Dict[str, Any]:
    total: int = len(trades)
    non_next_day_count: int = sum(1 for trade in trades if not trade.next_market_day_ok)
    insufficient_exit_count: int = sum(1 for trade in trades if not trade.right_exit_data_sufficient)
    return {
        "total_trades": total,
        "non_next_market_day_entry_count": non_next_day_count,
        "non_next_market_day_entry_pct": round(non_next_day_count / total * 100.0, 4) if total else 0.0,
        "right_exit_data_insufficient_count": insufficient_exit_count,
        "right_exit_data_insufficient_pct": round(insufficient_exit_count / total * 100.0, 4) if total else 0.0,
        "entry_open_limit_up_count": count_flagged_trades(trades, "entry_open_limit_up"),
        "entry_one_price_limit_up_count": count_flagged_trades(trades, "entry_one_price_limit_up"),
        "exit_close_limit_down_risk_count": count_flagged_trades(trades, "exit_close_limit_down_risk"),
        "exit_low_limit_down_risk_count": count_flagged_trades(trades, "exit_low_limit_down_risk"),
        "stock_trading_day_gap_count_distribution": {
            str(gap_count): sum(1 for trade in trades if trade.stock_trading_day_gap_count == gap_count)
            for gap_count in sorted({trade.stock_trading_day_gap_count for trade in trades})
        },
    }


def summarize_return_values(values: List[float]) -> Dict[str, Any]:
    wins: List[float] = [value for value in values if value > 0]
    losses: List[float] = [value for value in values if value <= 0]
    total: int = len(values)
    avg_return: float = sum(values) / total if total else 0.0
    avg_win: float = sum(wins) / len(wins) if wins else 0.0
    avg_loss: float = sum(losses) / len(losses) if losses else 0.0
    profit_factor: float = abs(sum(wins) / sum(losses)) if losses and sum(losses) != 0 else (99.9 if wins else 0.0)
    return {
        "total_trades": total,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": round(len(wins) / total * 100.0, 2) if total else 0.0,
        "avg_return_pct": round(avg_return, 4),
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "profit_factor": round(profit_factor, 4),
        "best_return_pct": round(max(values), 4) if values else 0.0,
        "worst_return_pct": round(min(values), 4) if values else 0.0,
    }


def trade_net_return(trade: TradeResult, cost_bps: int) -> float:
    return round(trade.return_pct - float(cost_bps) / 100.0, 4)


def exit_rule_net_return(trade: TradeResult, exit_rule: str, cost_bps: int) -> float:
    if exit_rule not in trade.exit_rule_returns_pct:
        raise KeyError(f"missing exit rule return: {exit_rule} {trade.ts_code} {trade.signal_date}")
    return round(trade.exit_rule_returns_pct[exit_rule] - float(cost_bps) / 100.0, 4)


def execution_feasibility_summary(trades: List[TradeResult]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for variant_name in RESEARCH_FOCUS_VARIANTS:
        variant_trades: List[TradeResult] = trades_matching_variant(trades, variant_name)
        variant_result: Dict[str, Any] = {}
        for gap_limit in ENTRY_GAP_LIMITS_PCT:
            gap_trades: List[TradeResult] = [trade for trade in variant_trades if trade.entry_gap_pct <= gap_limit]
            cost_result: Dict[str, Any] = {}
            for cost_bps in ROUND_TRIP_COST_BPS:
                returns: List[float] = [trade_net_return(trade, cost_bps) for trade in gap_trades]
                cost_result[f"round_trip_cost_{cost_bps}bps"] = summarize_return_values(returns)
            variant_result[f"entry_gap_le_{gap_limit:g}pct"] = cost_result
        result[variant_name] = {
            "gross_summary": summarize(variant_trades),
            "gap_cost_matrix": variant_result,
        }
    return result


def combined_execution_exit_summary(trades: List[TradeResult]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    exit_rules: List[str] = [
        "fixed_t2_close",
        "fixed_t3_close",
        "hold_3_bars_close",
        "entry_plus_3_trading_days_close",
        "fixed_t5_close",
        "stop_or_ma5",
        "stop_only_5d",
    ]
    for variant_name in RESEARCH_FOCUS_VARIANTS:
        variant_trades: List[TradeResult] = trades_matching_variant(trades, variant_name)
        variant_result: Dict[str, Any] = {}
        for gap_limit in ENTRY_GAP_LIMITS_PCT:
            gap_trades: List[TradeResult] = [trade for trade in variant_trades if trade.entry_gap_pct <= gap_limit]
            exit_result: Dict[str, Any] = {}
            for exit_rule in exit_rules:
                rule_trades: List[TradeResult] = [trade for trade in gap_trades if exit_rule in trade.exit_rule_returns_pct]
                cost_result: Dict[str, Any] = {}
                for cost_bps in ROUND_TRIP_COST_BPS:
                    returns: List[float] = [exit_rule_net_return(trade, exit_rule, cost_bps) for trade in rule_trades]
                    cost_result[f"round_trip_cost_{cost_bps}bps"] = summarize_return_values(returns)
                exit_result[exit_rule] = cost_result
            variant_result[f"entry_gap_le_{gap_limit:g}pct"] = exit_result
        result[variant_name] = variant_result
    return result


def exit_rule_comparison(trades: List[TradeResult]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for variant_name in RESEARCH_FOCUS_VARIANTS:
        variant_trades: List[TradeResult] = trades_matching_variant(trades, variant_name)
        rule_names: List[str] = sorted(
            {
                rule_name
                for trade in variant_trades
                for rule_name in trade.exit_rule_returns_pct.keys()
            }
        )
        rule_result: Dict[str, Any] = {}
        for rule_name in rule_names:
            gross_returns: List[float] = [
                trade.exit_rule_returns_pct[rule_name]
                for trade in variant_trades
                if rule_name in trade.exit_rule_returns_pct
            ]
            net_20bps_returns: List[float] = [round(value - 0.20, 4) for value in gross_returns]
            rule_result[rule_name] = {
                "gross": summarize_return_values(gross_returns),
                "net_round_trip_cost_20bps": summarize_return_values(net_20bps_returns),
            }
        result[variant_name] = rule_result
    return result


def period_filtered_trades(
    trades: List[TradeResult],
    start_date: str,
    end_date: str,
    variant_name: str,
    entry_gap_limit_pct: float,
    exit_rule: str,
) -> List[TradeResult]:
    variant_trades: List[TradeResult] = trades_matching_variant(trades, variant_name)
    return [
        trade
        for trade in variant_trades
        if start_date <= trade.signal_date <= end_date
        and trade.entry_gap_pct <= entry_gap_limit_pct
        and exit_rule in trade.exit_rule_returns_pct
    ]


def candidate_scenarios() -> List[Dict[str, Any]]:
    scenarios: List[Dict[str, Any]] = []
    for variant_name in OOS_CANDIDATE_VARIANTS:
        for entry_gap_limit_pct in OOS_CANDIDATE_ENTRY_GAPS_PCT:
            for exit_rule in OOS_CANDIDATE_EXIT_RULES:
                scenarios.append(
                    {
                        "variant": variant_name,
                        "entry_gap_limit_pct": entry_gap_limit_pct,
                        "exit_rule": exit_rule,
                        "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
                    }
                )
    return scenarios


def scenario_trades(
    trades: List[TradeResult],
    start_date: str,
    end_date: str,
    scenario: Dict[str, Any],
) -> List[TradeResult]:
    return period_filtered_trades(
        trades,
        start_date,
        end_date,
        str(scenario["variant"]),
        float(scenario["entry_gap_limit_pct"]),
        str(scenario["exit_rule"]),
    )


def trade_is_execution_clean_for_rule(trade: TradeResult, exit_rule: str) -> bool:
    return (
        trade.next_market_day_ok
        and not trade.entry_open_limit_up
        and not trade.entry_one_price_limit_up
        and not bool(trade.exit_rule_close_limit_down_risk.get(exit_rule, False))
        and not bool(trade.exit_rule_low_limit_down_risk.get(exit_rule, False))
    )


def execution_clean_trades_for_rule(trades: List[TradeResult], exit_rule: str) -> List[TradeResult]:
    return [
        trade
        for trade in trades
        if trade_is_execution_clean_for_rule(trade, exit_rule)
    ]


def execution_risk_counts_for_rule(trades: List[TradeResult], exit_rule: str) -> Dict[str, int]:
    return {
        "non_next_market_day_entry": sum(1 for trade in trades if not trade.next_market_day_ok),
        "entry_open_limit_up": sum(1 for trade in trades if trade.entry_open_limit_up),
        "entry_one_price_limit_up": sum(1 for trade in trades if trade.entry_one_price_limit_up),
        "exit_rule_close_limit_down_risk": sum(
            1 for trade in trades if bool(trade.exit_rule_close_limit_down_risk.get(exit_rule, False))
        ),
        "exit_rule_low_limit_down_risk": sum(
            1 for trade in trades if bool(trade.exit_rule_low_limit_down_risk.get(exit_rule, False))
        ),
    }


def summarize_scenario_trades(trades: List[TradeResult], exit_rule: str, cost_bps: int) -> Dict[str, Any]:
    returns: List[float] = [exit_rule_net_return(trade, exit_rule, cost_bps) for trade in trades]
    return summarize_return_values(returns)


def label_available_trades_before(trades: List[TradeResult], exit_rule: str, cutoff_date: str) -> List[TradeResult]:
    return [
        trade
        for trade in trades
        if str(trade.exit_rule_exit_dates.get(exit_rule, "99999999")) < cutoff_date
    ]


def execution_feasibility_strict_summary(trades: List[TradeResult]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for scenario in candidate_scenarios():
        scenario_key: str = (
            f"{scenario['variant']}|gap_le_{float(scenario['entry_gap_limit_pct']):g}|"
            f"{scenario['exit_rule']}"
        )
        selected_trades: List[TradeResult] = scenario_trades(trades, "00000000", "99999999", scenario)
        exit_rule: str = str(scenario["exit_rule"])
        clean_trades: List[TradeResult] = execution_clean_trades_for_rule(selected_trades, exit_rule)
        result[scenario_key] = {
            "scenario": scenario,
            "paper_summary": summarize_scenario_trades(selected_trades, exit_rule, WALK_FORWARD_COST_BPS),
            "execution_clean_summary": summarize_scenario_trades(clean_trades, exit_rule, WALK_FORWARD_COST_BPS),
            "removed_count": len(selected_trades) - len(clean_trades),
            "risk_counts": execution_risk_counts_for_rule(selected_trades, exit_rule),
        }
    return {
        "scope": "daily_bar_proxy_only_not_real_fill_model",
        "clean_rule": [
            "entry must be the global next market day after signal",
            "entry open must not be at or near up_limit",
            "entry bar must not be one-price limit-up",
            "the selected exit rule's exit day must not be at or touch down_limit",
        ],
        "scenarios": result,
    }


def trade_passes_liquidity_floor(trade: TradeResult, min_amount_k_yuan: float, min_turnover_pct: float) -> bool:
    return (
        trade.signal_amount_k_yuan >= min_amount_k_yuan
        and trade.entry_amount_k_yuan >= min_amount_k_yuan
        and trade.signal_turnover_rate >= min_turnover_pct
        and trade.entry_turnover_rate >= min_turnover_pct
    )


def liquidity_stress_summary(trades: List[TradeResult]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for scenario in candidate_scenarios():
        scenario_key: str = (
            f"{scenario['variant']}|gap_le_{float(scenario['entry_gap_limit_pct']):g}|"
            f"{scenario['exit_rule']}"
        )
        selected_trades: List[TradeResult] = scenario_trades(trades, "00000000", "99999999", scenario)
        exit_rule: str = str(scenario["exit_rule"])
        clean_trades: List[TradeResult] = execution_clean_trades_for_rule(selected_trades, exit_rule)
        floors: Dict[str, Any] = {}
        for amount_floor in LIQUIDITY_AMOUNT_FLOORS_K_YUAN:
            for turnover_floor in LIQUIDITY_TURNOVER_FLOORS_PCT:
                floor_key: str = f"amount_ge_{int(amount_floor)}k_yuan_turnover_ge_{turnover_floor:g}pct"
                floor_trades: List[TradeResult] = [
                    trade
                    for trade in clean_trades
                    if trade_passes_liquidity_floor(trade, amount_floor, turnover_floor)
                ]
                floors[floor_key] = {
                    "summary": summarize_scenario_trades(floor_trades, exit_rule, WALK_FORWARD_COST_BPS),
                    "removed_count": len(clean_trades) - len(floor_trades),
                }
        result[scenario_key] = {
            "scenario": scenario,
            "execution_clean_base": summarize_scenario_trades(clean_trades, exit_rule, WALK_FORWARD_COST_BPS),
            "floor_matrix": floors,
        }
    return {
        "scope": "daily_bar_liquidity_proxy_only",
        "amount_unit": "daily.amount from Tushare daily, usually thousand CNY",
        "turnover_unit": "daily_basic.turnover_rate percentage",
        "note": "entry-day liquidity is post-event audit evidence, not a prior-night signal filter",
        "scenarios": result,
    }


def minute_cache_path(ts_code: str, trade_date: str) -> str:
    safe_code: str = ts_code.replace("/", "_")
    return os.path.join(MINUTE_FEASIBILITY_CACHE_PATH, trade_date, f"{safe_code}.csv")


def ts_code_to_relay_code(ts_code: str) -> str:
    return str(ts_code).split(".")[0][-6:]


def relay_bar_to_row(ts_code: str, bar: Any) -> Dict[str, Any] | None:
    if isinstance(bar, dict):
        time_value: Any = bar.get("time") or bar.get("trade_time") or bar.get("datetime") or bar.get("dt")
        return {
            "ts_code": ts_code,
            "time": str(time_value or ""),
            "open": finite_float(bar.get("open"), math.nan),
            "high": finite_float(bar.get("high"), math.nan),
            "low": finite_float(bar.get("low"), math.nan),
            "close": finite_float(bar.get("close"), math.nan),
            "vol": finite_float(bar.get("vol", bar.get("volume")), 0.0),
            "amount": finite_float(bar.get("amount"), 0.0),
        }
    if isinstance(bar, list) and len(bar) >= 6:
        return {
            "ts_code": ts_code,
            "time": str(bar[0]),
            "open": finite_float(bar[1], math.nan),
            "close": finite_float(bar[2], math.nan),
            "high": finite_float(bar[3], math.nan),
            "low": finite_float(bar[4], math.nan),
            "vol": finite_float(bar[5], 0.0),
            "amount": finite_float(bar[6], 0.0) if len(bar) > 6 else 0.0,
        }
    return None


def fetch_relay_5min_snapshot_bars(ts_code: str, trade_date: str) -> pd.DataFrame:
    today: str = datetime.now().strftime("%Y%m%d")
    if trade_date != today:
        return pd.DataFrame()
    from jaeger_core import relay_get_kline_minute

    relay_code: str = ts_code_to_relay_code(ts_code)
    payload: Any = relay_get_kline_minute(codes=[relay_code], klt=5, lmt=48, module="limitup_pullback")
    bars: Any = payload.get(relay_code, []) if isinstance(payload, dict) else []
    rows: List[Dict[str, Any]] = []
    for bar in bars:
        row: Dict[str, Any] | None = relay_bar_to_row(ts_code, bar)
        if row is not None:
            rows.append(row)
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def forward_candidates_path(signal_date: str) -> str:
    return os.path.join(TRACK_PATH, f"limitup_pullback_forward_candidates_{signal_date}.json")


def latest_forward_candidates_path() -> str:
    candidates: List[str] = sorted(glob.glob(os.path.join(TRACK_PATH, "limitup_pullback_forward_candidates_*.json")))
    return candidates[-1] if candidates else ""


def load_forward_candidates_for_collection(signal_date: str) -> Dict[str, Any]:
    path: str = forward_candidates_path(signal_date) if signal_date else latest_forward_candidates_path()
    if not path:
        raise FileNotFoundError("no forward candidate report found")
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise ValueError(f"forward candidate report must be object: {path}")
    data["source_path"] = path
    return data


def relay_5min_rows_by_code(candidates: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    from jaeger_core import relay_get_kline_minute

    relay_codes: List[str] = [
        ts_code_to_relay_code(str(candidate.get("ts_code", "")))
        for candidate in candidates
        if str(candidate.get("ts_code", ""))
    ]
    if not relay_codes:
        return {}
    payload: Any = relay_get_kline_minute(codes=relay_codes, klt=5, lmt=12, module="limitup_pullback")
    if not isinstance(payload, dict):
        return {}
    result: Dict[str, List[Dict[str, Any]]] = {}
    for candidate in candidates:
        ts_code: str = str(candidate.get("ts_code", ""))
        relay_code: str = ts_code_to_relay_code(ts_code)
        rows: List[Dict[str, Any]] = []
        for bar in payload.get(relay_code, []):
            row: Dict[str, Any] | None = relay_bar_to_row(ts_code, bar)
            if row is not None:
                rows.append(row)
        result[ts_code] = rows
    return result


def stage_expected_minutes(stage: str) -> int:
    if stage <= "0935":
        return 5
    if stage <= "0945":
        return 15
    return 30


def stage_cutoff_timestamp(entry_date: str, stage: str) -> pd.Timestamp:
    date_text: str = str(entry_date)
    stage_text: str = str(stage).zfill(4)
    return pd.Timestamp(
        datetime(
            int(date_text[0:4]),
            int(date_text[4:6]),
            int(date_text[6:8]),
            int(stage_text[0:2]),
            int(stage_text[2:4]),
        )
    )


def filter_relay_bars_to_entry_stage(frame: pd.DataFrame, entry_date: str, stage: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    cutoff: pd.Timestamp = stage_cutoff_timestamp(entry_date, stage)
    session_start: pd.Timestamp = stage_cutoff_timestamp(entry_date, "0930")
    work: pd.DataFrame = frame.copy()
    work["bar_trade_date"] = work["time"].dt.strftime("%Y%m%d")
    filtered: pd.DataFrame = work[
        (work["bar_trade_date"] == entry_date)
        & (work["time"] >= session_start)
        & (work["time"] <= cutoff)
    ].copy()
    if "bar_trade_date" in filtered.columns:
        filtered = filtered.drop(columns=["bar_trade_date"])
    return filtered.sort_values("time").reset_index(drop=True)


def relay_snapshot_candidate_row(candidate: Dict[str, Any], rows: List[Dict[str, Any]], stage: str, entry_date: str) -> Dict[str, Any]:
    signal_close: float = finite_float(candidate.get("signal_close"), 0.0)
    if not rows:
        return {
            "ts_code": candidate.get("ts_code", ""),
            "name": candidate.get("name", ""),
            "signal_date": candidate.get("signal_date", ""),
            "planned_entry_date": candidate.get("planned_entry_date", ""),
            "stage": stage,
            "snapshot_status": "missing",
            "bar_count": 0,
            "bars": [],
        }
    raw_frame: pd.DataFrame = normalize_minute_bars(pd.DataFrame(rows), str(candidate.get("ts_code", "")))
    raw_bar_trade_dates: List[str] = sorted({pd.Timestamp(value).strftime("%Y%m%d") for value in raw_frame["time"].tolist()})
    frame: pd.DataFrame = filter_relay_bars_to_entry_stage(raw_frame, entry_date, stage)
    if frame.empty:
        raw_records: List[Dict[str, Any]] = []
        for record in raw_frame.to_dict("records"):
            clean_record: Dict[str, Any] = dict(record)
            time_value: Any = clean_record.get("time")
            if hasattr(time_value, "isoformat"):
                clean_record["time"] = time_value.isoformat()
            raw_records.append(clean_record)
        return {
            "ts_code": candidate.get("ts_code", ""),
            "name": candidate.get("name", ""),
            "signal_date": candidate.get("signal_date", ""),
            "planned_entry_date": candidate.get("planned_entry_date", ""),
            "stage": stage,
            "snapshot_status": "stale_or_wrong_date",
            "raw_bar_trade_dates": raw_bar_trade_dates,
            "raw_bar_count": int(len(raw_frame)),
            "bar_trade_dates": [],
            "bar_date_match_entry_date": False,
            "stage_expected_minutes": stage_expected_minutes(stage),
            "stage_coverage_minutes": 0.0,
            "stage_coverage_ok": False,
            "bar_count": 0,
            "excluded_bar_count": int(len(raw_frame)),
            "raw_bars": raw_records,
            "bars": [],
        }
    first_bar: pd.Series = frame.iloc[0]
    latest_bar: pd.Series = frame.iloc[-1]
    first_time: pd.Timestamp = pd.Timestamp(first_bar.get("time"))
    latest_time: pd.Timestamp = pd.Timestamp(latest_bar.get("time"))
    bar_trade_dates: List[str] = sorted({pd.Timestamp(value).strftime("%Y%m%d") for value in frame["time"].tolist()})
    bar_date_match_entry_date: bool = bool(bar_trade_dates) and all(date_text == entry_date for date_text in bar_trade_dates)
    expected_minutes: int = stage_expected_minutes(stage)
    coverage_minutes: float = (latest_time - first_time).total_seconds() / 60.0 if len(frame) > 1 else 0.0
    stage_coverage_ok: bool = coverage_minutes >= max(0, expected_minutes - 5)
    snapshot_status: str = "ok" if bar_date_match_entry_date else "stale_or_wrong_date"
    first_open: float = finite_float(first_bar.get("open"), math.nan)
    latest_close: float = finite_float(latest_bar.get("close"), math.nan)
    metrics_15m: Dict[str, Any] = minute_window_metrics(frame, first_open, 15) if math.isfinite(first_open) else {}
    metrics_30m: Dict[str, Any] = minute_window_metrics(frame, first_open, 30) if math.isfinite(first_open) else {}
    entry_gap_pct: float = (first_open / signal_close - 1.0) * 100.0 if signal_close > 0 and math.isfinite(first_open) else 0.0
    bar_records: List[Dict[str, Any]] = []
    for record in frame.to_dict("records"):
        clean_record: Dict[str, Any] = dict(record)
        time_value: Any = clean_record.get("time")
        if hasattr(time_value, "isoformat"):
            clean_record["time"] = time_value.isoformat()
        bar_records.append(clean_record)
    return {
        "ts_code": candidate.get("ts_code", ""),
        "name": candidate.get("name", ""),
        "signal_date": candidate.get("signal_date", ""),
        "planned_entry_date": candidate.get("planned_entry_date", ""),
        "stage": stage,
        "snapshot_status": snapshot_status,
        "raw_bar_trade_dates": raw_bar_trade_dates,
        "raw_bar_count": int(len(raw_frame)),
        "bar_trade_dates": bar_trade_dates,
        "bar_date_match_entry_date": bar_date_match_entry_date,
        "stage_expected_minutes": expected_minutes,
        "stage_coverage_minutes": round(coverage_minutes, 4),
        "stage_coverage_ok": stage_coverage_ok,
        "bar_count": int(len(frame)),
        "excluded_bar_count": int(len(raw_frame) - len(frame)),
        "first_time": first_time.isoformat(),
        "latest_time": latest_time.isoformat(),
        "first_open": round(first_open, 4),
        "latest_close": round(latest_close, 4),
        "entry_gap_pct_from_first_open": round(entry_gap_pct, 4),
        "entry_gap_le_focus_limit": entry_gap_pct <= WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
        "first_15m_proxy": metrics_15m,
        "first_30m_proxy": metrics_30m,
        "bars": bar_records,
    }


def collect_relay_snapshot_report(signal_date: str, entry_date: str, stage: str) -> Dict[str, Any]:
    candidate_report: Dict[str, Any] = load_forward_candidates_for_collection(signal_date)
    resolved_entry_date: str = entry_date or str(candidate_report.get("planned_entry_date", ""))
    resolved_stage: str = stage or datetime.now().strftime("%H%M")
    selected_candidates: List[Dict[str, Any]] = [
        row for row in candidate_report.get("selected_candidates", []) if isinstance(row, dict)
    ]
    today: str = datetime.now().strftime("%Y%m%d")
    rows_by_code: Dict[str, List[Dict[str, Any]]] = {}
    source_status: str = "not_current_entry_date"
    if not selected_candidates:
        source_status = "no_selected_candidates_no_request"
    elif resolved_entry_date == today:
        rows_by_code = relay_5min_rows_by_code(selected_candidates)
        source_status = "relay_5min_snapshot_requested"
    snapshot_rows: List[Dict[str, Any]] = [
        relay_snapshot_candidate_row(
            candidate,
            rows_by_code.get(str(candidate.get("ts_code", "")), []),
            resolved_stage,
            resolved_entry_date,
        )
        for candidate in selected_candidates
    ]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "forward_shadow_relay_5min_snapshot_only",
        "source_family": MINUTE_SOURCE_FAMILY,
        "source_status": source_status,
        "shadow_governance_thresholds": shadow_governance_thresholds(),
        "candidate_source_path": candidate_report.get("source_path", ""),
        "signal_date": candidate_report.get("signal_date", ""),
        "entry_date": resolved_entry_date,
        "stage": resolved_stage,
        "selected_candidate_count": len(selected_candidates),
        "snapshot_ok_count": sum(1 for row in snapshot_rows if row.get("snapshot_status") == "ok"),
        "snapshot_missing_count": sum(1 for row in snapshot_rows if row.get("snapshot_status") == "missing"),
        "snapshot_wrong_date_count": sum(1 for row in snapshot_rows if row.get("snapshot_status") == "stale_or_wrong_date"),
        "stage_coverage_ok_count": sum(1 for row in snapshot_rows if bool(row.get("stage_coverage_ok"))),
        "gap_pass_count": sum(1 for row in snapshot_rows if bool(row.get("entry_gap_le_focus_limit"))),
        "rows": snapshot_rows,
    }


def relay_snapshot_artifact_paths(signal_date: str, entry_date: str, stage: str) -> List[str]:
    paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(TRACK_PATH, "limitup_pullback_relay_snapshot_*_from_*.json"))
        if not path.endswith("_latest.json")
    )
    if not signal_date and not entry_date and not stage:
        return paths
    matched_paths: List[str] = []
    for path in paths:
        report: Dict[str, Any] = load_json_object(path)
        if signal_date and str(report.get("signal_date", "")) != signal_date:
            continue
        if entry_date and str(report.get("entry_date", "")) != entry_date:
            continue
        if stage and str(report.get("stage", "")) != stage:
            continue
        matched_paths.append(path)
    return matched_paths


def repair_relay_snapshot_report(report: Dict[str, Any]) -> Dict[str, Any]:
    signal_date: str = str(report.get("signal_date", ""))
    entry_date: str = str(report.get("entry_date", ""))
    stage: str = str(report.get("stage", ""))
    candidate_report: Dict[str, Any] = load_forward_candidates_for_collection(signal_date)
    selected_candidates: List[Dict[str, Any]] = [
        row for row in candidate_report.get("selected_candidates", []) if isinstance(row, dict)
    ]
    candidate_by_key: Dict[str, Dict[str, Any]] = {
        unique_forward_candidate_key(candidate): candidate
        for candidate in selected_candidates
    }
    repaired_rows: List[Dict[str, Any]] = []
    for row in [item for item in report.get("rows", []) if isinstance(item, dict)]:
        candidate_key: str = unique_forward_candidate_key(
            {
                "signal_date": row.get("signal_date", signal_date),
                "planned_entry_date": row.get("planned_entry_date", entry_date),
                "ts_code": row.get("ts_code", ""),
            }
        )
        candidate: Dict[str, Any] | None = candidate_by_key.get(candidate_key)
        if candidate is None:
            raise KeyError(
                f"selected candidate missing for snapshot repair: key={candidate_key} artifact_signal_date={signal_date}"
            )
        source_rows: List[Dict[str, Any]] = [
            bar for bar in row.get("raw_bars", row.get("bars", [])) if isinstance(bar, dict)
        ]
        repaired_rows.append(relay_snapshot_candidate_row(candidate, source_rows, stage, entry_date))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": str(report.get("mode", "forward_shadow_relay_5min_snapshot_only")),
        "source_family": str(report.get("source_family", MINUTE_SOURCE_FAMILY)),
        "source_status": str(report.get("source_status", "")),
        "shadow_governance_thresholds": shadow_governance_thresholds(),
        "candidate_source_path": candidate_report.get("source_path", ""),
        "signal_date": signal_date,
        "entry_date": entry_date,
        "stage": stage,
        "selected_candidate_count": len(selected_candidates),
        "snapshot_ok_count": sum(1 for row in repaired_rows if row.get("snapshot_status") == "ok"),
        "snapshot_missing_count": sum(1 for row in repaired_rows if row.get("snapshot_status") == "missing"),
        "snapshot_wrong_date_count": sum(1 for row in repaired_rows if row.get("snapshot_status") == "stale_or_wrong_date"),
        "stage_coverage_ok_count": sum(1 for row in repaired_rows if bool(row.get("stage_coverage_ok"))),
        "gap_pass_count": sum(1 for row in repaired_rows if bool(row.get("entry_gap_le_focus_limit"))),
        "repair_metadata": {
            "repaired_at": datetime.now().isoformat(timespec="seconds"),
            "repair_mode": "artifact_row_bars_reclassified_with_entry_date_stage_filter",
        },
        "rows": repaired_rows,
    }


def repair_relay_snapshot_artifacts(signal_date: str, entry_date: str, stage: str, write: bool) -> Dict[str, Any]:
    target_paths: List[str] = relay_snapshot_artifact_paths(signal_date, entry_date, stage)
    repaired_paths: List[str] = []
    latest_path: str = ""
    for path in target_paths:
        repaired_report: Dict[str, Any] = repair_relay_snapshot_report(load_json_object(path))
        if write:
            write_json_atomic(path, repaired_report)
        repaired_paths.append(path)
        latest_path = path
    latest_written_paths: List[str] = []
    if write and latest_path:
        latest_report: Dict[str, Any] = load_json_object(latest_path)
        latest_snapshot_path: str = os.path.join(TRACK_PATH, "limitup_pullback_relay_snapshot_latest.json")
        write_json_atomic(latest_snapshot_path, latest_report)
        latest_written_paths.append(latest_snapshot_path)
        shadow_status_report: Dict[str, Any] = forward_shadow_status_report()
        dated_status_path: str = os.path.join(
            TRACK_PATH,
            f"limitup_pullback_forward_shadow_status_{datetime.now().strftime('%Y%m%d')}.json",
        )
        latest_status_path: str = os.path.join(TRACK_PATH, "limitup_pullback_forward_shadow_status_latest.json")
        write_json_atomic(dated_status_path, shadow_status_report)
        write_json_atomic(latest_status_path, shadow_status_report)
        latest_written_paths.extend([dated_status_path, latest_status_path])
    return {
        "target_artifact_count": len(target_paths),
        "repaired_artifact_count": len(repaired_paths),
        "repaired_paths": repaired_paths,
        "latest_written_paths": latest_written_paths,
    }


def load_json_object(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise ValueError(f"json artifact must be object: {path}")
    return data


def unique_forward_candidate_key(row: Dict[str, Any]) -> str:
    return "|".join(
        [
            str(row.get("signal_date", "")),
            str(row.get("planned_entry_date", "")),
            str(row.get("ts_code", "")),
        ]
    )


def forward_shadow_status_report() -> Dict[str, Any]:
    today: str = datetime.now().strftime("%Y%m%d")
    stages: List[str] = ["0935", "0945", "1000"]
    candidate_paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(TRACK_PATH, "limitup_pullback_forward_candidates_*.json"))
        if not path.endswith("_latest.json")
    )
    snapshot_paths: List[str] = sorted(
        path
        for path in glob.glob(os.path.join(TRACK_PATH, "limitup_pullback_relay_snapshot_*_from_*.json"))
        if not path.endswith("_latest.json")
    )
    selected_by_key: Dict[str, Dict[str, Any]] = {}
    candidate_days: List[Dict[str, Any]] = []
    for path in candidate_paths:
        report: Dict[str, Any] = load_json_object(path)
        selected_candidates: List[Dict[str, Any]] = [
            row for row in report.get("selected_candidates", []) if isinstance(row, dict)
        ]
        for candidate in selected_candidates:
            selected_by_key[unique_forward_candidate_key(candidate)] = candidate
        candidate_days.append(
            {
                "path": path,
                "signal_date": report.get("signal_date", ""),
                "planned_entry_date": report.get("planned_entry_date", ""),
                "candidate_count": report.get("candidate_count", 0),
                "selected_candidate_count": report.get("selected_candidate_count", 0),
            }
        )
    snapshot_rows: List[Dict[str, Any]] = []
    snapshot_artifacts: List[Dict[str, Any]] = []
    for path in snapshot_paths:
        report = load_json_object(path)
        rows: List[Dict[str, Any]] = [row for row in report.get("rows", []) if isinstance(row, dict)]
        for row in rows:
            row_copy: Dict[str, Any] = dict(row)
            row_copy["artifact_path"] = path
            row_copy["entry_date"] = report.get("entry_date", "")
            snapshot_rows.append(row_copy)
        snapshot_artifacts.append(
            {
                "path": path,
                "signal_date": report.get("signal_date", ""),
                "entry_date": report.get("entry_date", ""),
                "stage": report.get("stage", ""),
                "source_status": report.get("source_status", ""),
                "selected_candidate_count": report.get("selected_candidate_count", 0),
                "snapshot_ok_count": report.get("snapshot_ok_count", 0),
                "snapshot_missing_count": report.get("snapshot_missing_count", 0),
                "snapshot_wrong_date_count": report.get("snapshot_wrong_date_count", 0),
                "stage_coverage_ok_count": report.get("stage_coverage_ok_count", 0),
            }
        )
    due_selected_candidates: List[Dict[str, Any]] = [
        candidate
        for candidate in selected_by_key.values()
        if str(candidate.get("planned_entry_date", "99999999")) <= today
    ]
    execution_clean_keys: set[str] = set()
    ok_snapshot_count: int = 0
    for row in snapshot_rows:
        status_ok: bool = str(row.get("snapshot_status", "")) == "ok"
        if status_ok:
            ok_snapshot_count += 1
        if (
            status_ok
            and bool(row.get("bar_date_match_entry_date"))
            and bool(row.get("stage_coverage_ok"))
            and bool(row.get("entry_gap_le_focus_limit"))
        ):
            execution_clean_keys.add(unique_forward_candidate_key(row))
    due_expected_snapshot_slots: int = len(due_selected_candidates) * len(stages)
    snapshot_coverage_pct: float = (
        ok_snapshot_count / due_expected_snapshot_slots * 100.0
        if due_expected_snapshot_slots
        else 0.0
    )
    governance: Dict[str, Any] = shadow_governance_thresholds()
    min_samples: int = int(governance["min_forward_execution_clean_samples_before_judgment"])
    min_coverage: float = float(governance["min_snapshot_coverage_pct_before_promotion_discussion"])
    if not due_selected_candidates:
        status: str = "no_due_selected_forward_candidates"
    elif snapshot_coverage_pct < min_coverage:
        status = "snapshot_coverage_below_threshold_fix_collection"
    elif len(execution_clean_keys) < min_samples:
        status = "needs_more_forward_execution_clean_samples"
    else:
        status = "ready_for_forward_shadow_performance_review"
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "forward_shadow_governance_status_only",
        "frozen_scenario_manifest": frozen_scenario_manifest(),
        "shadow_governance_thresholds": governance,
        "status": status,
        "candidate_artifact_count": len(candidate_paths),
        "snapshot_artifact_count": len(snapshot_paths),
        "selected_forward_candidate_count": len(selected_by_key),
        "due_selected_forward_candidate_count": len(due_selected_candidates),
        "due_expected_snapshot_slots": due_expected_snapshot_slots,
        "snapshot_ok_count": ok_snapshot_count,
        "snapshot_coverage_pct": round(snapshot_coverage_pct, 4),
        "forward_execution_clean_candidate_count": len(execution_clean_keys),
        "candidate_days": candidate_days,
        "snapshot_artifacts": snapshot_artifacts,
    }


def load_or_fetch_minute_bars(ts_code: str, trade_date: str) -> pd.DataFrame:
    path: str = minute_cache_path(ts_code, trade_date)
    if os.path.exists(path):
        return load_csv(path)
    port_path: str = os.path.join(TRACK_PATH, f"tushare_minute_price_volume_port_{trade_date}.json")
    if os.path.exists(port_path):
        with open(port_path, "r", encoding="utf-8") as file_obj:
            data: Any = json.load(file_obj)
        daily_bars: List[Dict[str, Any]] = [
            row
            for row in data.get("daily_bars", [])
            if isinstance(row, dict) and str(row.get("ts_code", "")) == ts_code
        ] if isinstance(data, dict) else []
        if daily_bars:
            frame_from_port: pd.DataFrame = pd.DataFrame(daily_bars)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            frame_from_port.to_csv(path, index=False, encoding="utf-8-sig")
            return frame_from_port
    frame: pd.DataFrame = fetch_relay_5min_snapshot_bars(ts_code, trade_date)
    if frame is None or frame.empty:
        return pd.DataFrame()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    frame.to_csv(path, index=False, encoding="utf-8-sig")
    return frame


def normalize_minute_bars(frame: pd.DataFrame, ts_code: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    work: pd.DataFrame = frame.copy()
    if "time" not in work.columns and "trade_time" in work.columns:
        work["time"] = work["trade_time"]
    if "ts_code" not in work.columns:
        work["ts_code"] = ts_code
    required_columns: List[str] = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
    missing_columns: List[str] = [column for column in required_columns if column not in work.columns]
    if missing_columns:
        raise KeyError(f"minute bars missing columns={missing_columns} ts_code={ts_code} columns={list(work.columns)}")
    work = work[required_columns].copy()
    work["time"] = pd.to_datetime(work["time"])
    for column in ["open", "high", "low", "close", "vol", "amount"]:
        work[column] = pd.to_numeric(work[column], errors="coerce")
    return work.sort_values("time").reset_index(drop=True)


def minute_window_metrics(bars: pd.DataFrame, entry_price: float, minutes: int) -> Dict[str, Any]:
    if bars.empty:
        window = pd.DataFrame()
    else:
        first_time: pd.Timestamp = pd.Timestamp(bars.iloc[0]["time"])
        cutoff_time: pd.Timestamp = first_time + pd.Timedelta(minutes=minutes)
        window = bars[bars["time"] <= cutoff_time].copy()
    if window.empty:
        return {
            "minute_count": 0,
            "nonzero_amount_bar_count": 0,
            "amount_yuan": 0.0,
            "high_pct_vs_entry": 0.0,
            "low_pct_vs_entry": 0.0,
            "range_pct": 0.0,
            "window_span_minutes": 0.0,
            "one_price_like": False,
        }
    amount_yuan: float = float(window["amount"].fillna(0.0).sum())
    high_value: float = finite_float(window["high"].max(), entry_price)
    low_value: float = finite_float(window["low"].min(), entry_price)
    price_range_pct: float = (high_value / low_value - 1.0) * 100.0 if low_value > 0 else 0.0
    window_span_minutes: float = (
        (pd.Timestamp(window.iloc[-1]["time"]) - pd.Timestamp(window.iloc[0]["time"])).total_seconds() / 60.0
        if len(window) > 1
        else 0.0
    )
    one_price_like: bool = price_range_pct <= 0.02 and int((window["amount"].fillna(0.0) > 0.0).sum()) <= 1
    return {
        "minute_count": int(len(window)),
        "nonzero_amount_bar_count": int((window["amount"].fillna(0.0) > 0.0).sum()),
        "amount_yuan": round(amount_yuan, 4),
        "high_pct_vs_entry": round((high_value / entry_price - 1.0) * 100.0, 4) if entry_price > 0 else 0.0,
        "low_pct_vs_entry": round((low_value / entry_price - 1.0) * 100.0, 4) if entry_price > 0 else 0.0,
        "range_pct": round(price_range_pct, 4),
        "window_span_minutes": round(window_span_minutes, 4),
        "one_price_like": one_price_like,
    }


def minute_feasibility_row(trade: TradeResult) -> Dict[str, Any]:
    try:
        raw_bars: pd.DataFrame = load_or_fetch_minute_bars(trade.ts_code, trade.entry_date)
        bars: pd.DataFrame = normalize_minute_bars(raw_bars, trade.ts_code)
    except Exception as exc:
        return {
            "ts_code": trade.ts_code,
            "name": trade.name,
            "signal_date": trade.signal_date,
            "entry_date": trade.entry_date,
            "entry_price": trade.entry_price,
            "minute_data_status": "fetch_error",
            "fetch_error": str(exc),
            "feasibility_proxy_pass": False,
            "scenario_return_pct": exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
        }
    if bars.empty:
        return {
            "ts_code": trade.ts_code,
            "name": trade.name,
            "signal_date": trade.signal_date,
            "entry_date": trade.entry_date,
            "entry_price": trade.entry_price,
            "minute_data_status": "missing",
            "feasibility_proxy_pass": False,
            "scenario_return_pct": exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
        }
    windows: Dict[str, Dict[str, Any]] = {
        f"first_{minutes}m": minute_window_metrics(bars, trade.entry_price, minutes)
        for minutes in MINUTE_OPEN_WINDOW_MINUTES
    }
    first_5m: Dict[str, Any] = windows["first_5m"]
    first_15m: Dict[str, Any] = windows["first_15m"]
    first_30m: Dict[str, Any] = windows["first_30m"]
    feasibility_proxy_pass: bool = (
        float(first_30m["window_span_minutes"]) >= 25.0
        and float(first_15m["amount_yuan"]) >= MINUTE_AMOUNT_FLOOR_YUAN
        and int(first_15m["nonzero_amount_bar_count"]) >= 2
        and not bool(first_5m["one_price_like"])
    )
    return {
        "ts_code": trade.ts_code,
        "name": trade.name,
        "signal_date": trade.signal_date,
        "entry_date": trade.entry_date,
        "entry_price": trade.entry_price,
        "minute_data_status": "ok",
        "first_time": bars.iloc[0]["time"].isoformat(),
        "last_time": bars.iloc[-1]["time"].isoformat(),
        "minute_row_count": int(len(bars)),
        "windows": windows,
        "open_plus_0_5pct_seen_15m": bool(float(first_15m["high_pct_vs_entry"]) >= 0.5),
        "open_plus_1pct_seen_15m": bool(float(first_15m["high_pct_vs_entry"]) >= 1.0),
        "feasibility_proxy_pass": feasibility_proxy_pass,
        "scenario_return_pct": exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
    }


def minute_feasibility_report(payload: Dict[str, Any], max_trades: int) -> Dict[str, Any]:
    trades: List[TradeResult] = [
        TradeResult(**trade)
        for trade in payload.get("trades", [])
    ]
    scenario: Dict[str, Any] = {
        "variant": WALK_FORWARD_VARIANT,
        "entry_gap_limit_pct": WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
        "exit_rule": WALK_FORWARD_EXIT_RULE,
        "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
    }
    selected_trades: List[TradeResult] = execution_clean_trades_for_rule(
        scenario_trades(trades, "00000000", "99999999", scenario),
        WALK_FORWARD_EXIT_RULE,
    )
    if max_trades > 0:
        selected_trades = selected_trades[:max_trades]
    rows: List[Dict[str, Any]] = []
    for index, trade in enumerate(selected_trades):
        rows.append(minute_feasibility_row(trade))
        if index + 1 < len(selected_trades):
            time.sleep(0.2)
    pass_returns: List[float] = [
        float(row["scenario_return_pct"])
        for row in rows
        if bool(row.get("feasibility_proxy_pass"))
    ]
    fail_returns: List[float] = [
        float(row["scenario_return_pct"])
        for row in rows
        if row.get("minute_data_status") == "ok" and not bool(row.get("feasibility_proxy_pass"))
    ]
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "minute_feasibility_research_audit_only",
        "scenario": scenario,
        "minute_cache_path": MINUTE_FEASIBILITY_CACHE_PATH,
        "source_family": MINUTE_SOURCE_FAMILY,
        "historical_minute_missing_interpretation": "no_contemporaneous_snapshot_not_trade_failure",
        "proxy_definition": {
            "first_15m_amount_floor_yuan": MINUTE_AMOUNT_FLOOR_YUAN,
            "first_15m_nonzero_amount_bar_min": 2,
            "first_30m_required_span_minutes": 25,
            "note": "proxy only; no queue priority, auction order book, or intraday fill guarantee",
        },
        "selected_trade_count": len(selected_trades),
        "minute_data_ok_count": sum(1 for row in rows if row.get("minute_data_status") == "ok"),
        "minute_data_missing_count": sum(1 for row in rows if row.get("minute_data_status") == "missing"),
        "unknown_due_to_missing_minute_count": sum(1 for row in rows if row.get("minute_data_status") == "missing"),
        "minute_fetch_error_count": sum(1 for row in rows if row.get("minute_data_status") == "fetch_error"),
        "feasibility_proxy_pass_count": sum(1 for row in rows if bool(row.get("feasibility_proxy_pass"))),
        "feasibility_proxy_pass_summary": summarize_return_values(pass_returns),
        "feasibility_proxy_fail_with_minute_data_summary": summarize_return_values(fail_returns),
        "rows": rows,
    }


def walk_forward_validation(trades: List[TradeResult], dates: List[str]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    all_test_returns: List[float] = []
    index: int = 0
    required_days: int = WALK_FORWARD_TRAIN_DAYS + WALK_FORWARD_TEST_DAYS
    while index + required_days <= len(dates):
        train_start: str = dates[index]
        train_end: str = dates[index + WALK_FORWARD_TRAIN_DAYS - 1]
        test_start: str = dates[index + WALK_FORWARD_TRAIN_DAYS]
        test_end: str = dates[index + required_days - 1]
        train_trades: List[TradeResult] = period_filtered_trades(
            trades,
            train_start,
            train_end,
            WALK_FORWARD_VARIANT,
            WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            WALK_FORWARD_EXIT_RULE,
        )
        test_trades: List[TradeResult] = period_filtered_trades(
            trades,
            test_start,
            test_end,
            WALK_FORWARD_VARIANT,
            WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            WALK_FORWARD_EXIT_RULE,
        )
        test_returns: List[float] = [
            exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS)
            for trade in test_trades
        ]
        all_test_returns.extend(test_returns)
        rows.append(
            {
                "train_start": train_start,
                "train_end": train_end,
                "test_start": test_start,
                "test_end": test_end,
                "train_summary": summarize_scenario_trades(train_trades, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
                "test_summary": summarize_return_values(test_returns),
            }
        )
        index += WALK_FORWARD_TEST_DAYS
    test_windows_with_trades: List[Dict[str, Any]] = [
        row for row in rows if int(row["test_summary"]["total_trades"]) > 0
    ]
    positive_test_windows: List[Dict[str, Any]] = [
        row for row in test_windows_with_trades if float(row["test_summary"]["avg_return_pct"]) > 0
    ]
    return {
        "scenario": {
            "variant": WALK_FORWARD_VARIANT,
            "entry_gap_limit_pct": WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            "exit_rule": WALK_FORWARD_EXIT_RULE,
            "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
            "train_days": WALK_FORWARD_TRAIN_DAYS,
            "test_days": WALK_FORWARD_TEST_DAYS,
        },
        "window_count": len(rows),
        "test_windows_with_trades": len(test_windows_with_trades),
        "positive_test_windows": len(positive_test_windows),
        "positive_test_window_rate": round(len(positive_test_windows) / len(test_windows_with_trades) * 100.0, 2)
        if test_windows_with_trades
        else 0.0,
        "aggregate_test_summary": summarize_return_values(all_test_returns),
        "windows": rows,
    }


def scenario_selection_score(summary: Dict[str, Any]) -> Dict[str, float]:
    return {
        "avg_return_pct": float(summary["avg_return_pct"]),
        "profit_factor": float(summary["profit_factor"]),
        "win_rate": float(summary["win_rate"]),
        "total_trades": float(summary["total_trades"]),
    }


def select_oos_scenario(trades: List[TradeResult], train_start: str, train_end: str, test_start: str) -> Dict[str, Any] | None:
    scored: List[Dict[str, Any]] = []
    for scenario in candidate_scenarios():
        train_trades: List[TradeResult] = scenario_trades(trades, train_start, train_end, scenario)
        exit_rule: str = str(scenario["exit_rule"])
        clean_train_trades_before_purge: List[TradeResult] = execution_clean_trades_for_rule(train_trades, exit_rule)
        clean_train_trades: List[TradeResult] = label_available_trades_before(
            clean_train_trades_before_purge,
            exit_rule,
            test_start,
        )
        summary: Dict[str, Any] = summarize_scenario_trades(clean_train_trades, exit_rule, WALK_FORWARD_COST_BPS)
        if int(summary["total_trades"]) < OOS_MIN_TRAIN_TRADES:
            continue
        scored.append(
            {
                "scenario": scenario,
                "train_summary": summary,
                "train_label_purged_count": len(clean_train_trades_before_purge) - len(clean_train_trades),
                "train_label_available_count": len(clean_train_trades),
                "selection_score": scenario_selection_score(summary),
            }
        )
    if not scored:
        return None
    return sorted(
        scored,
        key=lambda row: (
            float(row["selection_score"]["avg_return_pct"]),
            float(row["selection_score"]["profit_factor"]),
            float(row["selection_score"]["win_rate"]),
            float(row["selection_score"]["total_trades"]),
        ),
        reverse=True,
    )[0]


def true_oos_train_select_test_lock(trades: List[TradeResult], dates: List[str]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    all_test_returns: List[float] = []
    index: int = 0
    required_days: int = WALK_FORWARD_TRAIN_DAYS + WALK_FORWARD_TEST_DAYS
    while index + required_days <= len(dates):
        train_start: str = dates[index]
        train_end: str = dates[index + WALK_FORWARD_TRAIN_DAYS - 1]
        test_start: str = dates[index + WALK_FORWARD_TRAIN_DAYS]
        test_end: str = dates[index + required_days - 1]
        selected: Dict[str, Any] | None = select_oos_scenario(trades, train_start, train_end, test_start)
        if selected is None:
            rows.append(
                {
                    "train_start": train_start,
                    "train_end": train_end,
                    "test_start": test_start,
                    "test_end": test_end,
                    "selected": None,
                    "test_summary": summarize_return_values([]),
                    "reason": "no candidate met minimum clean train trade count",
                }
            )
            index += WALK_FORWARD_TEST_DAYS
            continue
        scenario: Dict[str, Any] = dict(selected["scenario"])
        exit_rule: str = str(scenario["exit_rule"])
        test_trades: List[TradeResult] = scenario_trades(trades, test_start, test_end, scenario)
        clean_test_trades: List[TradeResult] = execution_clean_trades_for_rule(test_trades, exit_rule)
        test_returns: List[float] = [
            exit_rule_net_return(trade, exit_rule, WALK_FORWARD_COST_BPS)
            for trade in clean_test_trades
        ]
        all_test_returns.extend(test_returns)
        rows.append(
            {
                "train_start": train_start,
                "train_end": train_end,
                "test_start": test_start,
                "test_end": test_end,
                "selected": selected,
                "test_summary": summarize_return_values(test_returns),
                "test_risk_counts_before_clean": execution_risk_counts_for_rule(test_trades, exit_rule),
                "test_removed_by_execution_clean": len(test_trades) - len(clean_test_trades),
            }
        )
        index += WALK_FORWARD_TEST_DAYS
    test_windows_with_trades: List[Dict[str, Any]] = [
        row for row in rows if int(row["test_summary"]["total_trades"]) > 0
    ]
    positive_test_windows: List[Dict[str, Any]] = [
        row for row in test_windows_with_trades if float(row["test_summary"]["avg_return_pct"]) > 0
    ]
    return {
        "method": "rolling_train_select_test_with_frozen_menu_label_purged_execution_clean",
        "candidate_space": {
            "variants": OOS_CANDIDATE_VARIANTS,
            "entry_gap_limits_pct": OOS_CANDIDATE_ENTRY_GAPS_PCT,
            "exit_rules": OOS_CANDIDATE_EXIT_RULES,
            "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
            "min_clean_train_trades": OOS_MIN_TRAIN_TRADES,
            "selection_order": ["avg_return_pct", "profit_factor", "win_rate", "total_trades"],
        },
        "window_count": len(rows),
        "test_windows_with_trades": len(test_windows_with_trades),
        "positive_test_windows": len(positive_test_windows),
        "positive_test_window_rate": round(len(positive_test_windows) / len(test_windows_with_trades) * 100.0, 2)
        if test_windows_with_trades
        else 0.0,
        "aggregate_test_summary": summarize_return_values(all_test_returns),
        "windows": rows,
    }


def market_context_by_date(features: pd.DataFrame) -> Dict[str, Dict[str, float]]:
    context: Dict[str, Dict[str, float]] = {}
    for trade_date, rows in features.groupby("trade_date"):
        pct_chg = rows["pct_chg"].dropna()
        if pct_chg.empty:
            continue
        context[str(trade_date)] = {
            "market_avg_pct_chg": round(float(pct_chg.mean()), 4),
            "up_ratio_pct": round(float((pct_chg > 0).mean() * 100.0), 4),
            "limit_like_count": float((pct_chg >= 9.0).sum()),
        }
    return context


def summarize_market_window(market_context: Dict[str, Dict[str, float]], start_date: str, end_date: str) -> Dict[str, Any]:
    rows: List[Dict[str, float]] = [
        payload
        for date_text, payload in sorted(market_context.items())
        if start_date <= date_text <= end_date
    ]
    if not rows:
        return {
            "day_count": 0,
            "market_avg_pct_chg": 0.0,
            "up_ratio_pct": 0.0,
            "limit_like_count": 0.0,
        }
    return {
        "day_count": len(rows),
        "market_avg_pct_chg": round(sum(row["market_avg_pct_chg"] for row in rows) / len(rows), 4),
        "up_ratio_pct": round(sum(row["up_ratio_pct"] for row in rows) / len(rows), 4),
        "limit_like_count": round(sum(row["limit_like_count"] for row in rows) / len(rows), 4),
    }


def average_trade_metric(trades: List[TradeResult], metric_name: str) -> float:
    values: List[float] = [finite_float(getattr(trade, metric_name), math.nan) for trade in trades]
    clean_values: List[float] = [value for value in values if math.isfinite(value)]
    if not clean_values:
        return 0.0
    return round(sum(clean_values) / len(clean_values), 4)


def diagnostic_trade_row(trade: TradeResult) -> Dict[str, Any]:
    return {
        "ts_code": trade.ts_code,
        "name": trade.name,
        "anchor_date": trade.anchor_date,
        "signal_date": trade.signal_date,
        "planned_entry_date": trade.planned_entry_date,
        "entry_date": trade.entry_date,
        "next_market_day_ok": trade.next_market_day_ok,
        "stock_trading_day_gap_count": trade.stock_trading_day_gap_count,
        "right_exit_data_sufficient": trade.right_exit_data_sufficient,
        "entry_open_limit_up": trade.entry_open_limit_up,
        "entry_one_price_limit_up": trade.entry_one_price_limit_up,
        "exit_close_limit_down_risk": trade.exit_close_limit_down_risk,
        "exit_low_limit_down_risk": trade.exit_low_limit_down_risk,
        "exit_rule_close_limit_down_risk": trade.exit_rule_close_limit_down_risk,
        "exit_rule_low_limit_down_risk": trade.exit_rule_low_limit_down_risk,
        "entry_gap_pct": trade.entry_gap_pct,
        "signal_amount_k_yuan": trade.signal_amount_k_yuan,
        "signal_turnover_rate": trade.signal_turnover_rate,
        "signal_circ_mv": trade.signal_circ_mv,
        "signal_amount_rank_pct": trade.signal_amount_rank_pct,
        "entry_amount_k_yuan": trade.entry_amount_k_yuan,
        "entry_turnover_rate": trade.entry_turnover_rate,
        "entry_circ_mv": trade.entry_circ_mv,
        "entry_amount_rank_pct": trade.entry_amount_rank_pct,
        "signal_pct_chg": trade.signal_pct_chg,
        "pullback_depth_pct": trade.pullback_depth_pct,
        "confirm_volume_ratio": trade.confirm_volume_ratio,
        "sector_proxy": trade.sector_proxy,
        "sector_chg_pct": trade.sector_chg_pct,
        "sector_return_3d_pct": trade.sector_return_3d_pct,
        "stop_or_ma5_return_pct": trade.return_pct,
        "scenario_return_pct": exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
        "exit_rule_returns_pct": trade.exit_rule_returns_pct,
    }


def walk_forward_failure_diagnostics(
    trades: List[TradeResult],
    dates: List[str],
    features: pd.DataFrame,
    walk_forward: Dict[str, Any],
) -> Dict[str, Any]:
    market_context: Dict[str, Dict[str, float]] = market_context_by_date(features)
    failed_windows: List[Dict[str, Any]] = []
    scenario_all_trades: List[TradeResult] = period_filtered_trades(
        trades,
        dates[0] if dates else "",
        dates[-1] if dates else "",
        WALK_FORWARD_VARIANT,
        WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
        WALK_FORWARD_EXIT_RULE,
    )
    non_st_trades: List[TradeResult] = [
        trade for trade in scenario_all_trades if "ST" not in trade.name.upper()
    ]
    for window in walk_forward.get("windows", []):
        test_summary = window.get("test_summary", {})
        if float(test_summary.get("avg_return_pct", 0.0)) > 0:
            continue
        test_start: str = str(window.get("test_start", ""))
        test_end: str = str(window.get("test_end", ""))
        train_start: str = str(window.get("train_start", ""))
        train_end: str = str(window.get("train_end", ""))
        window_trades: List[TradeResult] = period_filtered_trades(
            trades,
            test_start,
            test_end,
            WALK_FORWARD_VARIANT,
            WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            WALK_FORWARD_EXIT_RULE,
        )
        returns: List[float] = [
            exit_rule_net_return(trade, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS)
            for trade in window_trades
        ]
        winners: List[float] = [value for value in returns if value > 0]
        losers: List[float] = [value for value in returns if value <= 0]
        failed_windows.append(
            {
                "train_period": {"start": train_start, "end": train_end},
                "test_period": {"start": test_start, "end": test_end},
                "train_market_context": summarize_market_window(market_context, train_start, train_end),
                "test_market_context": summarize_market_window(market_context, test_start, test_end),
                "test_summary": test_summary,
                "winner_avg_return_pct": round(sum(winners) / len(winners), 4) if winners else 0.0,
                "loser_avg_return_pct": round(sum(losers) / len(losers), 4) if losers else 0.0,
                "avg_entry_gap_pct": average_trade_metric(window_trades, "entry_gap_pct"),
                "avg_signal_pct_chg": average_trade_metric(window_trades, "signal_pct_chg"),
                "avg_pullback_depth_pct": average_trade_metric(window_trades, "pullback_depth_pct"),
                "avg_sector_return_3d_pct": average_trade_metric(window_trades, "sector_return_3d_pct"),
                "st_name_count": sum(1 for trade in window_trades if "ST" in trade.name.upper()),
                "diagnosis": [
                    "test window was not low win-rate; losses were larger than wins",
                    "sector_return_3d_pct was much weaker than stronger positive windows",
                    "market breadth and limit-like count were weaker than the prior training window",
                ],
                "trades": [diagnostic_trade_row(trade) for trade in window_trades],
            }
        )
    return {
        "scenario": walk_forward.get("scenario", {}),
        "failed_window_count": len(failed_windows),
        "all_scenario_summary": summarize_scenario_trades(scenario_all_trades, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
        "non_st_name_summary": summarize_scenario_trades(non_st_trades, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS),
        "failed_windows": failed_windows,
    }


def defensive_filter_analysis(trades: List[TradeResult]) -> Dict[str, Any]:
    scenario_trades: List[TradeResult] = period_filtered_trades(
        trades,
        "00000000",
        "99999999",
        WALK_FORWARD_VARIANT,
        WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
        WALK_FORWARD_EXIT_RULE,
    )
    filters: Dict[str, List[TradeResult]] = {
        "base": scenario_trades,
        "exclude_st_name": [
            trade for trade in scenario_trades if "ST" not in trade.name.upper()
        ],
        "sector_3d_ge_0": [
            trade for trade in scenario_trades if trade.sector_return_3d_pct >= 0.0
        ],
        "sector_3d_gt_0": [
            trade for trade in scenario_trades if trade.sector_return_3d_pct > 0.0
        ],
        "exclude_st_name_and_sector_3d_ge_0": [
            trade for trade in scenario_trades
            if "ST" not in trade.name.upper()
            and trade.sector_return_3d_pct >= 0.0
        ],
        "exclude_st_name_and_sector_3d_gt_0": [
            trade for trade in scenario_trades
            if "ST" not in trade.name.upper()
            and trade.sector_return_3d_pct > 0.0
        ],
    }
    periods: Dict[str, tuple[str, str]] = {
        "all": ("00000000", "99999999"),
        "failed_walk_forward_window": ("20250922", "20251028"),
        "2025H2": ("20250625", "20251231"),
        "2026": ("20260101", "20260605"),
    }
    result: Dict[str, Any] = {}
    for filter_name, filtered_trades in filters.items():
        period_result: Dict[str, Any] = {}
        for period_name, (start_date, end_date) in periods.items():
            rows: List[TradeResult] = [
                trade for trade in filtered_trades if start_date <= trade.signal_date <= end_date
            ]
            period_result[period_name] = summarize_scenario_trades(rows, WALK_FORWARD_EXIT_RULE, WALK_FORWARD_COST_BPS)
        result[filter_name] = period_result
    return {
        "scenario": {
            "variant": WALK_FORWARD_VARIANT,
            "entry_gap_limit_pct": WALK_FORWARD_ENTRY_GAP_LIMIT_PCT,
            "exit_rule": WALK_FORWARD_EXIT_RULE,
            "round_trip_cost_bps": WALK_FORWARD_COST_BPS,
        },
        "interpretation": [
            "exclude_st_name improves all-sample average return and profit factor but does not fix the failed walk-forward window",
            "sector_3d_ge_0 improves the failed walk-forward window but lowers all-sample average return",
            "sector filters are defensive regime controls, not replacements for the main execution scenario",
        ],
        "filters": result,
    }


def trades_matching_variant(trades: List[TradeResult], variant_name: str) -> List[TradeResult]:
    if variant_name == "baseline":
        return trades
    if variant_name == "dry_confirmed":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
        ]
    if variant_name == "dry_confirmed_anchor_capped":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_depth_12":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.pullback_depth_pct <= 12.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_sector":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.sector_proxy_status == "matched_hot_sector"
            and trade.sector_chg_pct >= 1.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_no_fade":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_upper_shadow_ratio <= 0.35
            and trade.signal_close_position >= 0.60
        ]
    if variant_name == "dry_confirmed_anchor_capped_sector_no_fade":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.sector_proxy_status == "matched_hot_sector"
            and trade.sector_chg_pct >= 1.00
            and trade.signal_upper_shadow_ratio <= 0.35
            and trade.signal_close_position >= 0.60
        ]
    if variant_name == "dry_confirmed_anchor_capped_strong_signal_4":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 4.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_strong_signal_5":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 5.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_strong_signal_4_no_fade":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 4.00
            and trade.signal_upper_shadow_ratio <= 0.25
        ]
    if variant_name == "dry_confirmed_anchor_capped_signal_5_depth_6_15":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 5.00
            and trade.pullback_depth_pct >= 6.00
            and trade.pullback_depth_pct <= 15.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_signal_6_depth_5_15":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 6.00
            and trade.pullback_depth_pct >= 5.00
            and trade.pullback_depth_pct <= 15.00
        ]
    if variant_name == "dry_confirmed_anchor_capped_signal_6_depth_6_15":
        return [
            trade
            for trade in trades
            if trade.min_pullback_volume_to_anchor <= 0.35
            and trade.recent_volume_to_anchor <= 0.50
            and trade.confirm_volume_ratio >= 1.50
            and trade.anchor_volume_ratio <= 6.00
            and trade.signal_pct_chg >= 6.00
            and trade.pullback_depth_pct >= 6.00
            and trade.pullback_depth_pct <= 15.00
        ]
    raise ValueError(f"unknown research variant: {variant_name}")


def split_trades(trades: List[TradeResult], split_date: str) -> Dict[str, List[TradeResult]]:
    return {
        "before_split": [trade for trade in trades if trade.signal_date < split_date],
        "on_or_after_split": [trade for trade in trades if trade.signal_date >= split_date],
    }


def variant_summary(trades: List[TradeResult], variant_name: str, criteria: Dict[str, Any], split_date: str) -> Dict[str, Any]:
    selected: List[TradeResult] = trades_matching_variant(trades, variant_name)
    splits: Dict[str, List[TradeResult]] = split_trades(selected, split_date)
    return {
        "criteria": criteria,
        "summary": summarize(selected),
        "split_date": split_date,
        "split_summary": {
            label: summarize(rows)
            for label, rows in splits.items()
        },
    }


def research_variants(trades: List[TradeResult]) -> Dict[str, Any]:
    split_date: str = "20260401"
    return {
        "baseline": variant_summary(
            trades,
            "baseline",
            {"description": "original image-derived daily-bar translation"},
            split_date,
        ),
        "dry_confirmed": variant_summary(
            trades,
            "dry_confirmed",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "reason": "require deeper volume dry-up and stronger confirmation-day demand",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped": variant_summary(
            trades,
            "dry_confirmed_anchor_capped",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "reason": "exclude extreme anchor-volume bursts that were more prone to failed continuation",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_depth_12": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_depth_12",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "pullback_depth_pct_max": 12.00,
                "reason": "add controlled pullback depth; stronger but smaller sample",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_sector": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_sector",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "sector_proxy_status": "matched_hot_sector",
                "sector_chg_pct_min": 1.00,
                "reason": "require the stock's strongest mapped concept to be positive enough on confirmation day",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_no_fade": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_no_fade",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_upper_shadow_ratio_max": 0.35,
                "signal_close_position_min": 0.60,
                "reason": "exclude confirmation bars that closed far below their highs",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_sector_no_fade": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_sector_no_fade",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "sector_proxy_status": "matched_hot_sector",
                "sector_chg_pct_min": 1.00,
                "signal_upper_shadow_ratio_max": 0.35,
                "signal_close_position_min": 0.60,
                "reason": "combine sector confirmation with no-fade confirmation candle",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_strong_signal_4": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_strong_signal_4",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 4.00,
                "reason": "require stronger confirmation-day price expansion",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_strong_signal_5": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_strong_signal_5",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 5.00,
                "reason": "higher-selectivity confirmation-day price expansion",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_strong_signal_4_no_fade": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_strong_signal_4_no_fade",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 4.00,
                "signal_upper_shadow_ratio_max": 0.25,
                "reason": "strong confirmation plus limited upper shadow; high-selectivity research variant",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_signal_5_depth_6_15": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_signal_5_depth_6_15",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 5.00,
                "pullback_depth_pct_min": 6.00,
                "pullback_depth_pct_max": 15.00,
                "reason": "balanced precision variant: stronger confirmation and meaningful but controlled pullback depth",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_signal_6_depth_5_15": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_signal_6_depth_5_15",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 6.00,
                "pullback_depth_pct_min": 5.00,
                "pullback_depth_pct_max": 15.00,
                "reason": "high-selectivity precision variant; sample count is small",
            },
            split_date,
        ),
        "dry_confirmed_anchor_capped_signal_6_depth_6_15": variant_summary(
            trades,
            "dry_confirmed_anchor_capped_signal_6_depth_6_15",
            {
                "min_pullback_volume_to_anchor_max": 0.35,
                "recent_volume_to_anchor_max": 0.50,
                "confirm_volume_ratio_min": 1.50,
                "anchor_volume_ratio_max": 6.00,
                "signal_pct_chg_min": 6.00,
                "pullback_depth_pct_min": 6.00,
                "pullback_depth_pct_max": 15.00,
                "reason": "highest observed precision variant; sample count is very small",
            },
            split_date,
        ),
    }


def build_payload(start_date: str, end_date: str) -> Dict[str, Any]:
    config: StrategyConfig = default_config()
    history: pd.DataFrame = load_daily_history(start_date, end_date)
    features: pd.DataFrame = add_features(history, config)
    dates: List[str] = sorted(features["trade_date"].astype(str).unique().tolist())
    market_next_date_by_date: Dict[str, str] = {
        date_text: dates[index + 1]
        for index, date_text in enumerate(dates[:-1])
    }
    market_date_index_by_date: Dict[str, int] = {
        date_text: index
        for index, date_text in enumerate(dates)
    }
    name_map: Dict[str, str] = load_name_map()
    stock_concepts: Dict[str, List[str]] = load_stock_concepts()
    sector_by_date: Dict[str, Dict[str, float]] = load_sector_rotation_by_date()
    prior_dates_by_date: Dict[str, List[str]] = prior_dates_map(dates)
    trades: List[TradeResult] = backtest(
        features,
        config,
        name_map,
        stock_concepts,
        sector_by_date,
        prior_dates_by_date,
        market_next_date_by_date,
        market_date_index_by_date,
    )
    walk_forward: Dict[str, Any] = walk_forward_validation(trades, dates)
    true_oos: Dict[str, Any] = true_oos_train_select_test_lock(trades, dates)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "research_backtest_only_no_trading_instruction",
        "script_metadata": script_metadata(),
        "frozen_scenario_manifest": frozen_scenario_manifest(),
        "shadow_governance_thresholds": shadow_governance_thresholds(),
        "data_source": {
            "daily_cache_path": DAILY_CACHE_PATH,
            "date_count": len(dates),
            "first_date": dates[0] if dates else "",
            "last_date": dates[-1] if dates else "",
            "row_count": int(len(features)),
        },
        "data_quality_audit": data_quality_audit(history),
        "concept_cache_metadata": concept_cache_metadata(),
        "point_in_time_concept_mapping_audit": point_in_time_concept_mapping_audit(),
        "strategy_translation": {
            "anchor": "close near local up_limit with prior 5-day volume expansion",
            "pullback": "3-12 trading days after anchor, 3-18 pct pullback, volume shrinks materially versus anchor",
            "confirmation": "positive day closing above ma5 and ma10 with volume expansion versus prior 3-day average",
            "entry": "next trading day open after confirmation",
            "exit": "first close below stop line or ma5, otherwise max 5 local trading days",
            "exit_rule_semantics": {
                "fixed_t3_close": "legacy alias kept for compatibility; same as hold_3_bars_close",
                "hold_3_bars_close": "entry day is bar 1; exit at the close of the 3rd tradable bar",
                "entry_plus_3_trading_days_close": "legacy name; implemented as entry plus 3 later stock-local tradable bars, not guaranteed global market T+3",
            },
            "limitations": [
                "daily bars cannot verify intraday承接 or exact low-suck fill price",
                "execution feasibility matrix models cost and entry-gap filters but still cannot prove real intraday fill quality",
                "exit comparison uses daily close-verifiable rules only; no optimistic intraday target touch is assumed",
                "concept mapping is static-current unless a point-in-time concept cache is provided",
                "true OOS candidate selection excludes sector/concept filters until point-in-time concept mapping is available",
                "execution-clean summaries remove obvious daily-bar feasibility risks but still do not model queue priority or intraday liquidity",
                "liquidity stress summaries use daily amount and turnover proxies; they do not prove intraday fill quality",
                "sector and ST/name based diagnostics are exploratory because concept and name maps are not point-in-time historical inputs",
                "rolling train-select-test uses a frozen menu and label purge, but historical menu selection still has residual meta-selection bias",
                "this output is research evidence only and does not produce trading instructions",
            ],
        },
        "config": asdict(config),
        "summary": summarize(trades),
        "trade_audit_summary": trade_audit_summary(trades),
        "research_variants": research_variants(trades),
        "execution_feasibility": execution_feasibility_summary(trades),
        "execution_feasibility_strict": execution_feasibility_strict_summary(trades),
        "liquidity_stress": liquidity_stress_summary(trades),
        "exit_rule_comparison": exit_rule_comparison(trades),
        "combined_execution_exit": combined_execution_exit_summary(trades),
        "walk_forward_validation": walk_forward,
        "true_oos_train_select_test_lock": true_oos,
        "walk_forward_failure_diagnostics": walk_forward_failure_diagnostics(trades, dates, features, walk_forward),
        "defensive_filter_analysis": defensive_filter_analysis(trades),
        "trades": [asdict(trade) for trade in trades],
    }


def main(argv: Sequence[str]) -> int:
    args: argparse.Namespace = parse_args(argv)
    if str(args.command) == "forward-candidates":
        report: Dict[str, Any] = build_forward_candidates_report(
            str(args.start_date),
            str(args.end_date),
            str(args.signal_date),
        )
        print(
            json.dumps(
                {
                    "signal_date": report["signal_date"],
                    "planned_entry_date": report["planned_entry_date"],
                    "candidate_count": report["candidate_count"],
                    "selected_candidate_count": report["selected_candidate_count"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if bool(args.write):
            path: str = forward_candidates_path(str(report["signal_date"]))
            latest_path: str = os.path.join(TRACK_PATH, "limitup_pullback_forward_candidates_latest.json")
            write_json_atomic(path, report)
            write_json_atomic(latest_path, report)
            print(json.dumps({"written": [path, latest_path]}, ensure_ascii=False, indent=2))
        return 0
    if str(args.command) == "collect-relay-snapshot":
        report = collect_relay_snapshot_report(str(args.signal_date), str(args.entry_date), str(args.stage))
        print(
            json.dumps(
                {
                    "signal_date": report["signal_date"],
                    "entry_date": report["entry_date"],
                    "stage": report["stage"],
                    "source_status": report["source_status"],
                    "selected_candidate_count": report["selected_candidate_count"],
                    "snapshot_ok_count": report["snapshot_ok_count"],
                    "snapshot_missing_count": report["snapshot_missing_count"],
                    "snapshot_wrong_date_count": report["snapshot_wrong_date_count"],
                    "stage_coverage_ok_count": report["stage_coverage_ok_count"],
                    "gap_pass_count": report["gap_pass_count"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if bool(args.write):
            signal_label: str = str(report["signal_date"] or "unknown")
            entry_label: str = str(report["entry_date"] or "unknown")
            stage_label: str = str(report["stage"] or "unknown")
            path = os.path.join(
                TRACK_PATH,
                f"limitup_pullback_relay_snapshot_{entry_label}_{stage_label}_from_{signal_label}.json",
            )
            latest_path = os.path.join(TRACK_PATH, "limitup_pullback_relay_snapshot_latest.json")
            write_json_atomic(path, report)
            write_json_atomic(latest_path, report)
            print(json.dumps({"written": [path, latest_path]}, ensure_ascii=False, indent=2))
        return 0
    if str(args.command) == "forward-shadow-status":
        report = forward_shadow_status_report()
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "selected_forward_candidate_count": report["selected_forward_candidate_count"],
                    "due_selected_forward_candidate_count": report["due_selected_forward_candidate_count"],
                    "due_expected_snapshot_slots": report["due_expected_snapshot_slots"],
                    "snapshot_ok_count": report["snapshot_ok_count"],
                    "snapshot_coverage_pct": report["snapshot_coverage_pct"],
                    "forward_execution_clean_candidate_count": report["forward_execution_clean_candidate_count"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if bool(args.write):
            dated_path = os.path.join(
                TRACK_PATH,
                f"limitup_pullback_forward_shadow_status_{datetime.now().strftime('%Y%m%d')}.json",
            )
            latest_path = os.path.join(TRACK_PATH, "limitup_pullback_forward_shadow_status_latest.json")
            write_json_atomic(dated_path, report)
            write_json_atomic(latest_path, report)
            print(json.dumps({"written": [dated_path, latest_path]}, ensure_ascii=False, indent=2))
        return 0
    if str(args.command) == "repair-relay-snapshots":
        report = repair_relay_snapshot_artifacts(
            str(args.signal_date),
            str(args.entry_date),
            str(args.stage),
            bool(args.write),
        )
        print(
            json.dumps(
                {
                    "target_artifact_count": report["target_artifact_count"],
                    "repaired_artifact_count": report["repaired_artifact_count"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if bool(args.write):
            print(json.dumps({"written": report["latest_written_paths"]}, ensure_ascii=False, indent=2))
        return 0
    if str(args.command) == "backfill-daily-basic":
        report: Dict[str, Any] = backfill_daily_basic(
            str(args.start_date),
            str(args.end_date),
            bool(args.force),
            int(str(args.limit_days) or "0"),
            bool(args.write),
        )
        print(json.dumps({key: report[key] for key in ["target_date_count", "written_date_count"]}, ensure_ascii=False, indent=2))
        if bool(args.write):
            path: str = os.path.join(TRACK_PATH, f"limitup_pullback_daily_basic_backfill_{datetime.now().strftime('%Y%m%d')}.json")
            write_json_atomic(path, report)
            print(json.dumps({"written": [path]}, ensure_ascii=False, indent=2))
        return 0
    if str(args.command) == "minute-feasibility":
        payload = build_payload(str(args.start_date), str(args.end_date))
        report = minute_feasibility_report(payload, int(str(args.max_trades) or "0"))
        print(
            json.dumps(
                {
                    "selected_trade_count": report["selected_trade_count"],
                    "minute_data_ok_count": report["minute_data_ok_count"],
                    "minute_data_missing_count": report["minute_data_missing_count"],
                    "minute_fetch_error_count": report["minute_fetch_error_count"],
                    "feasibility_proxy_pass_count": report["feasibility_proxy_pass_count"],
                    "feasibility_proxy_pass_summary": report["feasibility_proxy_pass_summary"],
                    "feasibility_proxy_fail_with_minute_data_summary": report["feasibility_proxy_fail_with_minute_data_summary"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if bool(args.write):
            dated_path = os.path.join(TRACK_PATH, f"limitup_pullback_minute_feasibility_{datetime.now().strftime('%Y%m%d')}.json")
            latest_path = os.path.join(TRACK_PATH, "limitup_pullback_minute_feasibility_latest.json")
            write_json_atomic(dated_path, report)
            write_json_atomic(latest_path, report)
            print(json.dumps({"written": [dated_path, latest_path]}, ensure_ascii=False, indent=2))
        return 0
    snapshot_path: str = ""
    if bool(args.write):
        snapshot_path = ensure_current_concept_snapshot(datetime.now().strftime("%Y%m%d"))
    payload = build_payload(str(args.start_date), str(args.end_date))
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))
    if bool(args.write):
        dated_path = os.path.join(TRACK_PATH, f"limitup_pullback_backtest_{datetime.now().strftime('%Y%m%d')}.json")
        latest_path = os.path.join(TRACK_PATH, "limitup_pullback_backtest_latest.json")
        write_json_atomic(dated_path, payload)
        write_json_atomic(latest_path, payload)
        written_paths: List[str] = [dated_path, latest_path]
        if snapshot_path:
            written_paths.append(snapshot_path)
        print(json.dumps({"written": written_paths}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
