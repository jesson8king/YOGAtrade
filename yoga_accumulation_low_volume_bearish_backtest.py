#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shadow backtest for the probe-washout low-volume bearish accumulation setup."""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
from datetime import datetime
from typing import Any, Sequence

import pandas as pd


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
DAILY_CACHE_PATH: str = os.path.join(BASE_PATH, "daily_cache")
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
RESEARCH_PATH: str = os.path.join(TRACK_PATH, "research")
BASIC_CACHE_PATH: str = os.path.join(BASE_PATH, "basic_cache.csv")
SCHEMA_VERSION: str = "accumulation_low_volume_bearish_shadow_v1"
RESEARCH_MODE: str = "shadow_research_only_no_trade_instruction"
MIN_LAYER_SAMPLE_COUNT: int = 30
ROUND_TRIP_COST_BPS: list[int] = [20, 50]
BOUNDARY_KEYS: list[str] = ["production_connected", "push_connected", "broker_connected", "trade_instruction"]


def research_protocol_v1() -> dict[str, Any]:
    return {
        "version": "V1.0_shadow_research_frozen",
        "status": "frozen_for_forward_observation_not_production",
        "a_segment_role": "context_filter_only_not_trigger",
        "primary_variants": ["limit_like_breakout", "moderate_volume_breakout"],
        "appendix_variants_only": ["fast_limit_like", "limit_like_and_moderate_volume"],
        "primary_metric": "T5 net 50bps incremental return versus matched same-type no-A baseline",
        "required_baselines": {
            "limit_like_breakout": "matched_plain_limit_like_without_A_context",
            "moderate_volume_breakout": "matched_plain_moderate_volume_without_A_context",
        },
        "minimum_forward_sample_gate": {
            "completed_t10_events_per_primary_variant": 60,
            "unique_stocks_per_primary_variant": 30,
            "unique_industries_per_primary_variant": 10,
            "covered_calendar_months": 3,
            "single_month_max_share_pct": 40.0,
            "single_industry_max_share_pct": 35.0,
            "single_stock_repeat_event_max_share_pct": 10.0,
        },
        "upgrade_gates": {
            "limit_like_breakout": {
                "t3_incremental_avg_min_pct": 0.30,
                "t5_incremental_avg_min_pct": 1.00,
                "t10_incremental_avg_min_pct": 0.30,
                "t5_incremental_median_positive": True,
                "t5_win_rate_incremental_min_pct_points": 3.0,
                "t5_incremental_avg_without_top_5pct_min_pct": 0.70,
                "bootstrap_90pct_ci_lower_gt_zero": True,
                "a_context_regression_coefficient_stably_positive": True,
            },
            "moderate_volume_breakout": {
                "t3_incremental_avg_min_pct": 0.20,
                "t5_incremental_avg_min_pct": 0.80,
                "t10_incremental_avg_min_pct": 0.20,
                "t5_incremental_median_positive": True,
                "t5_win_rate_incremental_min_pct_points": 3.0,
                "t5_incremental_avg_without_top_5pct_min_pct": 0.50,
                "bootstrap_90pct_ci_lower_gt_zero": True,
                "a_context_regression_coefficient_stably_positive": True,
            },
        },
        "discard_gates": {
            "a_context": [
                "matched_t5_incremental_avg_below_0p30_pct",
                "a_context_regression_coefficient_unstable_or_negative",
                "t5_incremental_median_non_positive",
                "edge_from_one_to_three_extreme_samples",
                "edge_concentrated_in_single_month_industry_or_theme",
                "pseudo_a_context_has_similar_effect",
            ],
            "limit_like_breakout": [
                "matched_plain_limit_like_t5_incremental_avg_non_positive",
                "matched_plain_limit_like_t5_incremental_avg_below_0p50_pct",
                "t10_reverses_clearly_negative",
                "edge_disappears_after_removing_top_5pct_samples",
                "failure_rate_above_baseline_by_more_than_3pct_points",
                "a_context_regression_unstable",
            ],
            "moderate_volume_breakout": [
                "matched_plain_moderate_volume_t5_incremental_avg_non_positive",
                "matched_plain_moderate_volume_t5_incremental_avg_below_0p40_pct",
                "returns_only_exist_in_one_horizon",
                "t5_median_negative",
                "failure_rate_above_baseline_by_more_than_3pct_points",
                "edge_disappears_after_matching",
            ],
        },
        "prohibited_claims": [
            "A segment is a standalone positive signal",
            "A+B broad rule is proven superior",
            "main force accumulation is proven",
            "main uptrend acceleration is proven",
            "any production or trade instruction is allowed",
        ],
    }


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backtest probe-washout low-volume bearish accumulation structure from local daily_cache."
    )
    parser.add_argument(
        "command",
        choices=("build", "forward", "truth", "daily-board", "daily-run", "status", "walk-forward"),
    )
    parser.add_argument("--start-date", required=False, default="20251024")
    parser.add_argument("--end-date", required=False, default="20260605")
    parser.add_argument("--date", required=False, default="")
    parser.add_argument("--signal-date", required=False, default="")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--max-codes", required=False, default="0")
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


def pct_change(base: float, current: float) -> float:
    if base <= 0:
        raise ValueError(f"base price must be positive: base={base}")
    return (current / base - 1.0) * 100.0


def date_from_daily_path(path: str) -> str:
    return os.path.basename(os.path.dirname(path))


def available_daily_paths(start_date: str, end_date: str) -> list[str]:
    paths: list[str] = []
    for path in glob.glob(os.path.join(DAILY_CACHE_PATH, "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]", "daily.csv")):
        date_text: str = date_from_daily_path(path)
        if date_text < start_date or date_text > end_date:
            continue
        paths.append(path)
    return sorted(paths)


def available_trade_dates() -> list[str]:
    dates: list[str] = []
    for path in glob.glob(os.path.join(DAILY_CACHE_PATH, "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]", "daily.csv")):
        date_text: str = date_from_daily_path(path)
        if len(date_text) == 8 and date_text.isdigit():
            dates.append(date_text)
    return sorted(set(dates))


def last_available_trade_date() -> str:
    dates: list[str] = available_trade_dates()
    if not dates:
        raise FileNotFoundError(f"no local daily.csv under {DAILY_CACHE_PATH}")
    return dates[-1]


def prior_trade_date(target_date: str, lookback_days: int) -> str:
    dates: list[str] = [date_text for date_text in available_trade_dates() if date_text <= target_date]
    if len(dates) <= lookback_days:
        raise ValueError(f"not enough local trade dates before target={target_date} lookback={lookback_days}")
    return dates[-(lookback_days + 1)]


def load_csv(path: str) -> pd.DataFrame:
    if not os.path.exists(path):
        raise FileNotFoundError(f"required csv not found: {path}")
    frame: pd.DataFrame = pd.read_csv(path, encoding="utf-8-sig")
    if frame.empty:
        raise ValueError(f"csv is empty: {path}")
    return frame


def load_name_map() -> dict[str, str]:
    if not os.path.exists(BASIC_CACHE_PATH):
        return {}
    frame: pd.DataFrame = pd.read_csv(BASIC_CACHE_PATH)
    if "ts_code" not in frame.columns or "name" not in frame.columns:
        return {}
    result: dict[str, str] = {}
    for row in frame.to_dict("records"):
        code: str = str(row.get("ts_code", "")).strip().upper()
        name: str = str(row.get("name", "")).strip()
        if code and name:
            result[code] = name
    return result


def valid_a_share_code(ts_code: str, name: str) -> bool:
    code: str = ts_code.strip().upper()
    if not code.endswith((".SH", ".SZ")):
        return False
    symbol: str = code.split(".", 1)[0]
    if symbol.startswith(("688", "8", "4")):
        return False
    if "ST" in name.upper() or "退" in name:
        return False
    return True


def load_daily_history(start_date: str, end_date: str) -> pd.DataFrame:
    paths: list[str] = available_daily_paths(start_date, end_date)
    if not paths:
        raise FileNotFoundError(f"no local daily.csv matched start={start_date} end={end_date}")
    frames: list[pd.DataFrame] = []
    for path in paths:
        daily: pd.DataFrame = load_csv(path)
        daily["trade_date"] = daily["trade_date"].astype(str)
        daily["ts_code"] = daily["ts_code"].astype(str).str.upper()
        basic_path: str = os.path.join(os.path.dirname(path), "daily_basic.csv")
        if os.path.exists(basic_path):
            basic: pd.DataFrame = load_csv(basic_path)
            basic["trade_date"] = basic["trade_date"].astype(str)
            basic["ts_code"] = basic["ts_code"].astype(str).str.upper()
            basic_columns: list[str] = [
                column
                for column in ["ts_code", "trade_date", "turnover_rate", "turnover_rate_f", "volume_ratio", "circ_mv"]
                if column in basic.columns
            ]
            daily = daily.merge(basic[basic_columns], on=["ts_code", "trade_date"], how="left")
        frames.append(daily)
    history: pd.DataFrame = pd.concat(frames, ignore_index=True)
    name_map: dict[str, str] = load_name_map()
    history["name"] = history["ts_code"].map(name_map).fillna(history["ts_code"])
    history = history[
        history.apply(lambda row: valid_a_share_code(str(row["ts_code"]), str(row["name"])), axis=1)
    ].copy()
    numeric_columns: list[str] = [
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "pct_chg",
        "vol",
        "amount",
        "turnover_rate",
        "turnover_rate_f",
        "volume_ratio",
        "circ_mv",
    ]
    for column in numeric_columns:
        if column in history.columns:
            history[column] = pd.to_numeric(history[column], errors="coerce")
    return history.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def add_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    enriched: pd.DataFrame = frame.copy()
    for window in [5, 10, 20, 60]:
        enriched[f"ma{window}"] = enriched["close"].rolling(window).mean()
        enriched[f"vol_ma{window}"] = enriched["vol"].rolling(window).mean()
    enriched["range_pct"] = (enriched["high"] / enriched["low"] - 1.0) * 100.0
    raw_range: pd.Series = (enriched["high"] - enriched["low"]).replace(0, pd.NA)
    enriched["upper_shadow_ratio"] = (enriched["high"] - enriched[["open", "close"]].max(axis=1)) / raw_range
    enriched["close_position"] = (enriched["close"] - enriched["low"]) / raw_range
    enriched["vol_ratio_5"] = enriched["vol"] / enriched["vol_ma5"]
    enriched["vol_ratio_20"] = enriched["vol"] / enriched["vol_ma20"]
    enriched["amount_ma20"] = enriched["amount"].rolling(20).mean()
    return enriched


def nearest_support(row: pd.Series) -> tuple[str, float]:
    close_price: float = finite_float(row.get("close"), math.nan)
    candidates: list[tuple[str, float]] = []
    for label in ["ma20", "ma60"]:
        value: float = finite_float(row.get(label), math.nan)
        if math.isfinite(value) and value > 0:
            candidates.append((label, value))
    if not candidates or not math.isfinite(close_price):
        return "", math.nan
    return min(candidates, key=lambda item: abs(close_price - item[1]) / item[1])


def is_probe_day(row: pd.Series) -> bool:
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    vol_ratio: float = finite_float(row.get("vol_ratio_20"), math.nan)
    upper_shadow: float = finite_float(row.get("upper_shadow_ratio"), 0.0)
    close_position: float = finite_float(row.get("close_position"), 1.0)
    amount: float = finite_float(row.get("amount"), 0.0)
    return (
        math.isfinite(pct_chg_value)
        and math.isfinite(vol_ratio)
        and pct_chg_value >= 1.5
        and vol_ratio >= 1.5
        and amount >= 50000.0
        and (upper_shadow >= 0.22 or close_position <= 0.62)
    )


def low_volume_bearish_signal(row: pd.Series, anchor_row: pd.Series) -> tuple[bool, dict[str, Any]]:
    open_price: float = finite_float(row.get("open"), math.nan)
    close_price: float = finite_float(row.get("close"), math.nan)
    low_price: float = finite_float(row.get("low"), math.nan)
    anchor_high: float = finite_float(anchor_row.get("high"), math.nan)
    anchor_vol: float = finite_float(anchor_row.get("vol"), math.nan)
    vol: float = finite_float(row.get("vol"), math.nan)
    vol_ratio_5: float = finite_float(row.get("vol_ratio_5"), math.nan)
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    support_label, support_value = nearest_support(row)
    if not all(math.isfinite(item) for item in [open_price, close_price, low_price, anchor_high, anchor_vol, vol]):
        return False, {}
    if not math.isfinite(support_value) or support_value <= 0:
        return False, {}
    pullback_depth: float = pct_change(anchor_high, low_price) * -1.0
    close_from_anchor_high: float = pct_change(anchor_high, close_price)
    recent_vol_to_anchor: float = vol / anchor_vol if anchor_vol > 0 else math.nan
    support_distance_pct: float = pct_change(support_value, low_price)
    support_close_buffer_pct: float = pct_change(support_value, close_price)
    is_bearish: bool = close_price < open_price
    conditions: dict[str, bool] = {
        "bearish_or_small_negative": is_bearish and -4.5 <= pct_chg_value <= 0.5,
        "pullback_from_probe": 2.5 <= pullback_depth <= 18.0 and close_from_anchor_high <= -1.5,
        "low_volume": math.isfinite(vol_ratio_5) and vol_ratio_5 <= 0.82 and recent_vol_to_anchor <= 0.68,
        "support_near_and_intact": -3.0 <= support_distance_pct <= 2.5 and support_close_buffer_pct >= -1.2,
    }
    details: dict[str, Any] = {
        "support_label": support_label,
        "support_value": round(support_value, 3),
        "pullback_depth_pct": round(pullback_depth, 3),
        "close_from_anchor_high_pct": round(close_from_anchor_high, 3),
        "vol_ratio_5": round(vol_ratio_5, 3) if math.isfinite(vol_ratio_5) else None,
        "recent_vol_to_anchor": round(recent_vol_to_anchor, 3) if math.isfinite(recent_vol_to_anchor) else None,
        "support_distance_pct": round(support_distance_pct, 3),
        "support_close_buffer_pct": round(support_close_buffer_pct, 3),
        "conditions": conditions,
    }
    return all(conditions.values()), details


def is_confirmed_breakout(row: pd.Series, anchor_high: float, signal_vol: float) -> tuple[bool, dict[str, Any]]:
    close_price: float = finite_float(row.get("close"), math.nan)
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    vol_ratio_5: float = finite_float(row.get("vol_ratio_5"), math.nan)
    vol: float = finite_float(row.get("vol"), math.nan)
    if not all(math.isfinite(item) for item in [close_price, pct_chg_value, vol_ratio_5, vol, anchor_high, signal_vol]):
        return False, {}
    signal_vol_ratio: float = vol / signal_vol if signal_vol > 0 else math.nan
    close_over_anchor_pct: float = pct_change(anchor_high, close_price)
    conditions: dict[str, bool] = {
        "close_breaks_probe_high": close_over_anchor_pct >= 0.5,
        "positive_impulse": pct_chg_value >= 1.5,
        "volume_expansion": vol_ratio_5 >= 1.2 and signal_vol_ratio >= 1.35,
    }
    return all(conditions.values()), {
        "close_over_anchor_pct": round(close_over_anchor_pct, 3),
        "pct_chg": round(pct_chg_value, 3),
        "vol_ratio_5": round(vol_ratio_5, 3),
        "volume_to_signal": round(signal_vol_ratio, 3),
        "conditions": conditions,
    }


def outcome_from_entry(rows: pd.DataFrame, entry_position: int, horizons: list[int]) -> dict[str, Any]:
    if entry_position >= len(rows):
        return {"entry_available": False}
    entry_row: pd.Series = rows.iloc[entry_position]
    entry_open: float = finite_float(entry_row.get("open"), math.nan)
    if not math.isfinite(entry_open) or entry_open <= 0:
        return {"entry_available": False}
    result: dict[str, Any] = {
        "entry_available": True,
        "entry_date": str(entry_row.get("trade_date")),
        "entry_open": round(entry_open, 3),
    }
    for horizon in horizons:
        end_position: int = min(entry_position + horizon - 1, len(rows) - 1)
        window: pd.DataFrame = rows.iloc[entry_position : end_position + 1]
        exit_close: float = finite_float(window.iloc[-1].get("close"), math.nan)
        max_high: float = finite_float(window["high"].max(), math.nan)
        min_low: float = finite_float(window["low"].min(), math.nan)
        if not all(math.isfinite(item) for item in [exit_close, max_high, min_low]):
            continue
        result[f"ret_t{horizon}_close_pct"] = round(pct_change(entry_open, exit_close), 3)
        result[f"max_runup_t{horizon}_pct"] = round(pct_change(entry_open, max_high), 3)
        result[f"max_drawdown_t{horizon}_pct"] = round(pct_change(entry_open, min_low), 3)
        result[f"exit_t{horizon}_date"] = str(window.iloc[-1].get("trade_date"))
    return result


def build_signal_records(
    history: pd.DataFrame,
    max_codes: int,
    min_future_rows_for_outcome: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    signal_records: list[dict[str, Any]] = []
    confirmed_records: list[dict[str, Any]] = []
    grouped: list[tuple[str, pd.DataFrame]] = list(history.groupby("ts_code", sort=True))
    if max_codes > 0:
        grouped = grouped[:max_codes]
    for ts_code, code_frame in grouped:
        rows: pd.DataFrame = add_indicators(code_frame.reset_index(drop=True))
        if len(rows) < 90:
            continue
        probe_indices: list[int] = [index for index in range(60, len(rows)) if is_probe_day(rows.iloc[index])]
        for probe_index in probe_indices:
            anchor_row: pd.Series = rows.iloc[probe_index]
            anchor_high: float = finite_float(anchor_row.get("high"), math.nan)
            anchor_vol: float = finite_float(anchor_row.get("vol"), math.nan)
            if not math.isfinite(anchor_high) or not math.isfinite(anchor_vol):
                continue
            search_start: int = probe_index + 3
            search_end: int = min(probe_index + 16, len(rows) - 1 - min_future_rows_for_outcome)
            if search_start > search_end:
                continue
            first_signal_index: int | None = None
            first_signal_details: dict[str, Any] = {}
            for signal_index in range(search_start, search_end + 1):
                signal_ok, signal_details = low_volume_bearish_signal(rows.iloc[signal_index], anchor_row)
                if signal_ok:
                    first_signal_index = signal_index
                    first_signal_details = signal_details
                    break
            if first_signal_index is None:
                continue
            signal_row: pd.Series = rows.iloc[first_signal_index]
            breakout_index: int | None = None
            breakout_details: dict[str, Any] = {}
            for candidate_index in range(first_signal_index + 1, min(first_signal_index + 11, len(rows))):
                breakout_ok, candidate_details = is_confirmed_breakout(
                    rows.iloc[candidate_index],
                    anchor_high,
                    finite_float(signal_row.get("vol"), math.nan),
                )
                if breakout_ok:
                    breakout_index = candidate_index
                    breakout_details = candidate_details
                    break
            signal_outcome: dict[str, Any] = outcome_from_entry(rows, first_signal_index + 1, [3, 5, 10])
            record: dict[str, Any] = {
                "ts_code": ts_code,
                "name": str(signal_row.get("name", "")),
                "anchor_date": str(anchor_row.get("trade_date")),
                "signal_date": str(signal_row.get("trade_date")),
                "anchor_high": round(anchor_high, 3),
                "signal_close": round(finite_float(signal_row.get("close"), math.nan), 3),
                "signal_pct_chg": round(finite_float(signal_row.get("pct_chg"), math.nan), 3),
                "breakout_within_10d": breakout_index is not None,
                "breakout_date": str(rows.iloc[breakout_index].get("trade_date")) if breakout_index is not None else "",
                "days_from_probe": first_signal_index - probe_index,
                "days_to_breakout": breakout_index - first_signal_index if breakout_index is not None else None,
                "details": first_signal_details,
                "breakout_details": breakout_details,
                "outcome_next_open_after_signal": signal_outcome,
            }
            signal_records.append(record)
            if breakout_index is not None:
                breakout_row: pd.Series = rows.iloc[breakout_index]
                confirmed_records.append(
                    {
                        "ts_code": ts_code,
                        "name": str(breakout_row.get("name", "")),
                        "anchor_date": str(anchor_row.get("trade_date")),
                        "signal_date": str(signal_row.get("trade_date")),
                        "breakout_date": str(breakout_row.get("trade_date")),
                        "breakout_close": round(finite_float(breakout_row.get("close"), math.nan), 3),
                        "days_from_probe": first_signal_index - probe_index,
                        "days_to_breakout": breakout_index - first_signal_index,
                        "details": first_signal_details,
                        "breakout_details": breakout_details,
                        "outcome_next_open_after_breakout": outcome_from_entry(rows, breakout_index + 1, [3, 5, 10]),
                    }
                )
    return signal_records, confirmed_records


def build_baseline_breakouts(history: pd.DataFrame, max_codes: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    grouped: list[tuple[str, pd.DataFrame]] = list(history.groupby("ts_code", sort=True))
    if max_codes > 0:
        grouped = grouped[:max_codes]
    for ts_code, code_frame in grouped:
        rows: pd.DataFrame = add_indicators(code_frame.reset_index(drop=True))
        if len(rows) < 90:
            continue
        for index in range(70, len(rows) - 11):
            row: pd.Series = rows.iloc[index]
            prior_high: float = finite_float(rows.iloc[index - 20 : index]["high"].max(), math.nan)
            close_price: float = finite_float(row.get("close"), math.nan)
            pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
            vol_ratio_5: float = finite_float(row.get("vol_ratio_5"), math.nan)
            amount: float = finite_float(row.get("amount"), 0.0)
            if not all(math.isfinite(item) for item in [prior_high, close_price, pct_chg_value, vol_ratio_5]):
                continue
            if close_price >= prior_high * 1.005 and pct_chg_value >= 1.5 and vol_ratio_5 >= 1.2 and amount >= 50000.0:
                records.append(
                    {
                        "ts_code": ts_code,
                        "name": str(row.get("name", "")),
                        "breakout_date": str(row.get("trade_date")),
                        "prior_high_20d": round(prior_high, 3),
                        "breakout_close": round(close_price, 3),
                        "pct_chg": round(pct_chg_value, 3),
                        "vol_ratio_5": round(vol_ratio_5, 3),
                        "outcome_next_open_after_breakout": outcome_from_entry(rows, index + 1, [3, 5, 10]),
                    }
                )
    return records


def event_key(record: dict[str, Any], date_key: str) -> str:
    return f"{record.get('ts_code', '')}|{record.get(date_key, '')}"


def baseline_without_ab_context(
    baseline_records: list[dict[str, Any]],
    confirmed_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    ab_keys: set[str] = {event_key(record, "breakout_date") for record in confirmed_records}
    return [record for record in baseline_records if event_key(record, "breakout_date") not in ab_keys]


def summarize_outcomes(records: list[dict[str, Any]], outcome_key: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"sample_count": len(records)}
    for horizon in [3, 5, 10]:
        key: str = f"ret_t{horizon}_close_pct"
        values: list[float] = []
        runups: list[float] = []
        drawdowns: list[float] = []
        for record in records:
            outcome: dict[str, Any] = record.get(outcome_key, {})
            value: float = finite_float(outcome.get(key), math.nan)
            runup: float = finite_float(outcome.get(f"max_runup_t{horizon}_pct"), math.nan)
            drawdown: float = finite_float(outcome.get(f"max_drawdown_t{horizon}_pct"), math.nan)
            if math.isfinite(value):
                values.append(value)
            if math.isfinite(runup):
                runups.append(runup)
            if math.isfinite(drawdown):
                drawdowns.append(drawdown)
        if values:
            series: pd.Series = pd.Series(values)
            summary[f"t{horizon}"] = {
                "valid_count": len(values),
                "win_rate_pct": round(float((series > 0).mean() * 100.0), 3),
                "avg_ret_pct": round(float(series.mean()), 3),
                "median_ret_pct": round(float(series.median()), 3),
                "profit_factor_like": round(
                    float(series[series > 0].sum() / abs(series[series < 0].sum()))
                    if float(abs(series[series < 0].sum())) > 0
                    else 0.0,
                    3,
                ),
                "avg_max_runup_pct": round(float(pd.Series(runups).mean()), 3) if runups else None,
                "avg_max_drawdown_pct": round(float(pd.Series(drawdowns).mean()), 3) if drawdowns else None,
            }
            for cost_bps in ROUND_TRIP_COST_BPS:
                cost_pct: float = cost_bps / 100.0
                net_series: pd.Series = series - cost_pct
                summary[f"t{horizon}"][f"net_{cost_bps}bps_win_rate_pct"] = round(
                    float((net_series > 0).mean() * 100.0),
                    3,
                )
                summary[f"t{horizon}"][f"net_{cost_bps}bps_avg_ret_pct"] = round(float(net_series.mean()), 3)
        else:
            summary[f"t{horizon}"] = {"valid_count": 0}
    return summary


def summarize_signal_a(records: list[dict[str, Any]]) -> dict[str, Any]:
    breakout_count: int = sum(1 for record in records if bool(record.get("breakout_within_10d")))
    support_labels: dict[str, int] = {}
    for record in records:
        label: str = str(record.get("details", {}).get("support_label", "unknown"))
        support_labels[label] = support_labels.get(label, 0) + 1
    result: dict[str, Any] = summarize_outcomes(records, "outcome_next_open_after_signal")
    result["breakout_within_10d_count"] = breakout_count
    result["breakout_within_10d_rate_pct"] = round(breakout_count / len(records) * 100.0, 3) if records else 0.0
    result["support_label_distribution"] = support_labels
    return result


def top_records(records: list[dict[str, Any]], outcome_key: str, metric_key: str, limit: int) -> list[dict[str, Any]]:
    scored: list[tuple[float, dict[str, Any]]] = []
    for record in records:
        value: float = finite_float(record.get(outcome_key, {}).get(metric_key), math.nan)
        if math.isfinite(value):
            scored.append((value, record))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[:limit]]


def numeric_bucket(value: Any, edges: list[float], labels: list[str], fallback: str) -> str:
    parsed: float = finite_float(value, math.nan)
    if not math.isfinite(parsed):
        return fallback
    for index, edge in enumerate(edges):
        if parsed <= edge:
            return labels[index]
    return labels[-1]


def record_layer_value(record: dict[str, Any], layer_name: str) -> str:
    details: dict[str, Any] = record.get("details", {})
    breakout: dict[str, Any] = record.get("breakout_details", {})
    if layer_name == "support_label":
        return str(details.get("support_label", "unknown"))
    if layer_name == "days_from_probe":
        return numeric_bucket(
            record.get("days_from_probe"),
            [5.0, 10.0],
            ["probe_to_signal_3_5d", "probe_to_signal_6_10d", "probe_to_signal_11_15d"],
            "unknown_days_from_probe",
        )
    if layer_name == "days_to_breakout":
        return numeric_bucket(
            record.get("days_to_breakout"),
            [3.0, 6.0],
            ["signal_to_breakout_1_3d", "signal_to_breakout_4_6d", "signal_to_breakout_7_10d"],
            "no_breakout",
        )
    if layer_name == "pullback_depth":
        return numeric_bucket(
            details.get("pullback_depth_pct"),
            [6.0, 10.0],
            ["pullback_2p5_6", "pullback_6_10", "pullback_10_18"],
            "unknown_pullback",
        )
    if layer_name == "vol_ratio_5":
        return numeric_bucket(
            details.get("vol_ratio_5"),
            [0.55, 0.70],
            ["vol_ratio_le_0p55", "vol_ratio_0p55_0p70", "vol_ratio_0p70_0p82"],
            "unknown_vol_ratio",
        )
    if layer_name == "volume_to_signal":
        return numeric_bucket(
            breakout.get("volume_to_signal"),
            [2.0, 3.5],
            ["breakout_vol_to_signal_1p35_2", "breakout_vol_to_signal_2_3p5", "breakout_vol_to_signal_gt_3p5"],
            "unknown_volume_to_signal",
        )
    if layer_name == "breakout_pct_chg":
        return numeric_bucket(
            breakout.get("pct_chg"),
            [3.0, 7.0, 9.5],
            ["breakout_pct_1p5_3", "breakout_pct_3_7", "breakout_pct_7_9p5", "breakout_pct_ge_9p5"],
            "unknown_breakout_pct",
        )
    if layer_name == "close_over_anchor":
        return numeric_bucket(
            breakout.get("close_over_anchor_pct"),
            [2.0, 6.0],
            ["break_probe_high_0p5_2", "break_probe_high_2_6", "break_probe_high_gt_6"],
            "unknown_close_over_anchor",
        )
    raise ValueError(f"unsupported layer_name: {layer_name}")


def summarize_by_layer(records: list[dict[str, Any]], outcome_key: str, layer_name: str) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        layer_value: str = record_layer_value(record, layer_name)
        grouped.setdefault(layer_value, []).append(record)
    summaries: dict[str, Any] = {}
    for layer_value, layer_records in sorted(grouped.items()):
        if len(layer_records) < MIN_LAYER_SAMPLE_COUNT:
            continue
        summaries[layer_value] = summarize_outcomes(layer_records, outcome_key)
    return summaries


def candidate_layer_edges(layer_summaries: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for layer_name, summaries in layer_summaries.items():
        for layer_value, summary in summaries.items():
            t5: dict[str, Any] = summary.get("t5", {})
            t10: dict[str, Any] = summary.get("t10", {})
            sample_count: int = int(summary.get("sample_count", 0))
            t5_avg: float = finite_float(t5.get("avg_ret_pct"), math.nan)
            t5_pf: float = finite_float(t5.get("profit_factor_like"), math.nan)
            t10_avg: float = finite_float(t10.get("avg_ret_pct"), math.nan)
            if sample_count >= MIN_LAYER_SAMPLE_COUNT and math.isfinite(t5_avg) and math.isfinite(t5_pf):
                if t5_avg > 0.8 and t5_pf > 1.2:
                    candidates.append(
                        {
                            "layer_name": layer_name,
                            "layer_value": layer_value,
                            "sample_count": sample_count,
                            "t5_avg_ret_pct": t5_avg,
                            "t5_win_rate_pct": t5.get("win_rate_pct"),
                            "t5_profit_factor_like": t5_pf,
                            "t10_avg_ret_pct": t10_avg if math.isfinite(t10_avg) else None,
                            "status": "candidate_edge_requires_out_of_sample_confirmation",
                        }
                    )
    candidates.sort(key=lambda item: (float(item["t5_avg_ret_pct"]), int(item["sample_count"])), reverse=True)
    return candidates


def record_matches_variant(record: dict[str, Any], variant_name: str) -> bool:
    details: dict[str, Any] = record.get("details", {})
    breakout: dict[str, Any] = record.get("breakout_details", {})
    support_label: str = str(details.get("support_label", ""))
    pullback_depth: float = finite_float(details.get("pullback_depth_pct"), math.nan)
    signal_vol_ratio: float = finite_float(details.get("vol_ratio_5"), math.nan)
    volume_to_signal: float = finite_float(breakout.get("volume_to_signal"), math.nan)
    breakout_pct: float = finite_float(breakout.get("pct_chg"), math.nan)
    close_over_anchor: float = finite_float(breakout.get("close_over_anchor_pct"), math.nan)
    days_to_breakout: float = finite_float(record.get("days_to_breakout"), math.nan)
    if variant_name == "confirmed_all":
        return True
    if variant_name == "limit_like_breakout":
        return math.isfinite(breakout_pct) and breakout_pct >= 9.5
    if variant_name == "moderate_volume_breakout":
        return math.isfinite(volume_to_signal) and 1.35 <= volume_to_signal <= 2.0
    if variant_name == "deep_pullback":
        return math.isfinite(pullback_depth) and 10.0 <= pullback_depth <= 18.0
    if variant_name == "ma60_support":
        return support_label == "ma60"
    if variant_name == "tight_signal_volume":
        return math.isfinite(signal_vol_ratio) and signal_vol_ratio <= 0.55
    if variant_name == "fast_breakout":
        return math.isfinite(days_to_breakout) and 1.0 <= days_to_breakout <= 3.0
    if variant_name == "strong_close_over_anchor":
        return math.isfinite(close_over_anchor) and close_over_anchor > 6.0
    if variant_name == "limit_like_and_moderate_volume":
        return record_matches_variant(record, "limit_like_breakout") and record_matches_variant(
            record,
            "moderate_volume_breakout",
        )
    if variant_name == "moderate_volume_and_deep_pullback":
        return record_matches_variant(record, "moderate_volume_breakout") and record_matches_variant(
            record,
            "deep_pullback",
        )
    if variant_name == "ma60_and_limit_like":
        return record_matches_variant(record, "ma60_support") and record_matches_variant(record, "limit_like_breakout")
    if variant_name == "fast_limit_like":
        return record_matches_variant(record, "fast_breakout") and record_matches_variant(record, "limit_like_breakout")
    raise ValueError(f"unsupported variant_name: {variant_name}")


def baseline_matches_variant(record: dict[str, Any], variant_name: str) -> bool:
    pct_chg_value: float = finite_float(record.get("pct_chg"), math.nan)
    vol_ratio_5: float = finite_float(record.get("vol_ratio_5"), math.nan)
    if variant_name == "plain_all":
        return True
    if variant_name == "plain_limit_like":
        return math.isfinite(pct_chg_value) and pct_chg_value >= 9.5
    if variant_name == "plain_moderate_volume":
        return math.isfinite(vol_ratio_5) and 1.2 <= vol_ratio_5 <= 2.0
    if variant_name == "plain_strong_volume":
        return math.isfinite(vol_ratio_5) and vol_ratio_5 > 2.0
    raise ValueError(f"unsupported baseline variant_name: {variant_name}")


def filter_records_by_variant(records: list[dict[str, Any]], variant_name: str) -> list[dict[str, Any]]:
    return [record for record in records if record_matches_variant(record, variant_name)]


def filter_baseline_by_variant(records: list[dict[str, Any]], variant_name: str) -> list[dict[str, Any]]:
    return [record for record in records if baseline_matches_variant(record, variant_name)]


def summarize_confirmed_variants(records: list[dict[str, Any]]) -> dict[str, Any]:
    variant_names: list[str] = [
        "confirmed_all",
        "limit_like_breakout",
        "moderate_volume_breakout",
        "deep_pullback",
        "ma60_support",
        "tight_signal_volume",
        "fast_breakout",
        "strong_close_over_anchor",
        "limit_like_and_moderate_volume",
        "moderate_volume_and_deep_pullback",
        "ma60_and_limit_like",
        "fast_limit_like",
    ]
    return {
        variant_name: summarize_outcomes(filter_records_by_variant(records, variant_name), "outcome_next_open_after_breakout")
        for variant_name in variant_names
    }


def summarize_baseline_variants(records: list[dict[str, Any]]) -> dict[str, Any]:
    variant_names: list[str] = [
        "plain_all",
        "plain_limit_like",
        "plain_moderate_volume",
        "plain_strong_volume",
    ]
    return {
        variant_name: summarize_outcomes(filter_baseline_by_variant(records, variant_name), "outcome_next_open_after_breakout")
        for variant_name in variant_names
    }


def baseline_variant_for_candidate(variant_name: str) -> str:
    if variant_name in {"limit_like_breakout", "fast_limit_like"}:
        return "plain_limit_like"
    if variant_name in {"moderate_volume_breakout", "limit_like_and_moderate_volume"}:
        return "plain_moderate_volume"
    return "plain_all"


def metric_delta(left: dict[str, Any], right: dict[str, Any], horizon: int, key: str) -> float | None:
    left_value: float = finite_float(left.get(f"t{horizon}", {}).get(key), math.nan)
    right_value: float = finite_float(right.get(f"t{horizon}", {}).get(key), math.nan)
    if not math.isfinite(left_value) or not math.isfinite(right_value):
        return None
    return round(left_value - right_value, 3)


def research_risk_level(
    sample_count: int,
    test_count: int,
    t5_net_delta: float | None,
    test_t5_net_delta: float | None,
) -> str:
    if sample_count < 50 or test_count < 30:
        return "high_small_sample"
    if t5_net_delta is None or test_t5_net_delta is None:
        return "high_missing_baseline_comparison"
    if t5_net_delta < 0.5 or test_t5_net_delta < 0.5:
        return "high_no_clear_incremental_edge"
    if sample_count < 100 or test_count < 50:
        return "medium_small_sample_incremental_edge"
    return "medium_incremental_edge_requires_forward_confirmation"


def variant_edge_audit(
    variant_summaries: dict[str, Any],
    baseline_summaries: dict[str, Any],
    variant_periods: dict[str, Any],
    baseline_periods: dict[str, Any],
) -> list[dict[str, Any]]:
    candidate_names: list[str] = [
        "limit_like_breakout",
        "moderate_volume_breakout",
        "fast_limit_like",
        "limit_like_and_moderate_volume",
    ]
    rows: list[dict[str, Any]] = []
    for variant_name in candidate_names:
        baseline_name: str = baseline_variant_for_candidate(variant_name)
        summary: dict[str, Any] = variant_summaries.get(variant_name, {})
        baseline_summary: dict[str, Any] = baseline_summaries.get(baseline_name, {})
        period_summary: dict[str, Any] = variant_periods.get(variant_name, {})
        baseline_period_summary: dict[str, Any] = baseline_periods.get(baseline_name, {})
        test_summary: dict[str, Any] = period_summary.get("test_20260401_20260605", {})
        baseline_test_summary: dict[str, Any] = baseline_period_summary.get("test_20260401_20260605", {})
        sample_count: int = int(summary.get("sample_count", 0))
        test_count: int = int(test_summary.get("sample_count", 0))
        t5_delta: float | None = metric_delta(summary, baseline_summary, 5, "net_50bps_avg_ret_pct")
        t10_delta: float | None = metric_delta(summary, baseline_summary, 10, "net_50bps_avg_ret_pct")
        test_t5_delta: float | None = metric_delta(test_summary, baseline_test_summary, 5, "net_50bps_avg_ret_pct")
        rows.append(
            {
                "variant": variant_name,
                "baseline_variant": baseline_name,
                "sample_count": sample_count,
                "test_count": test_count,
                "variant_t5_net_50bps_avg_ret_pct": summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "baseline_t5_net_50bps_avg_ret_pct": baseline_summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "t5_net_50bps_delta_pct": t5_delta,
                "variant_test_t5_net_50bps_avg_ret_pct": test_summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "baseline_test_t5_net_50bps_avg_ret_pct": baseline_test_summary.get("t5", {}).get(
                    "net_50bps_avg_ret_pct"
                ),
                "test_t5_net_50bps_delta_pct": test_t5_delta,
                "t10_net_50bps_delta_pct": t10_delta,
                "risk_level": research_risk_level(sample_count, test_count, t5_delta, test_t5_delta),
            }
        )
    return rows


def ab_context_incremental_audit(
    variant_summaries: dict[str, Any],
    no_ab_baseline_summaries: dict[str, Any],
    variant_periods: dict[str, Any],
    no_ab_baseline_periods: dict[str, Any],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for variant_name in ["limit_like_breakout", "moderate_volume_breakout"]:
        baseline_name: str = baseline_variant_for_candidate(variant_name)
        summary: dict[str, Any] = variant_summaries.get(variant_name, {})
        baseline_summary: dict[str, Any] = no_ab_baseline_summaries.get(baseline_name, {})
        period_summary: dict[str, Any] = variant_periods.get(variant_name, {})
        baseline_period_summary: dict[str, Any] = no_ab_baseline_periods.get(baseline_name, {})
        test_summary: dict[str, Any] = period_summary.get("test_20260401_20260605", {})
        baseline_test_summary: dict[str, Any] = baseline_period_summary.get("test_20260401_20260605", {})
        t5_delta: float | None = metric_delta(summary, baseline_summary, 5, "net_50bps_avg_ret_pct")
        test_t5_delta: float | None = metric_delta(test_summary, baseline_test_summary, 5, "net_50bps_avg_ret_pct")
        rows.append(
            {
                "variant": variant_name,
                "no_ab_baseline_variant": baseline_name,
                "variant_sample_count": int(summary.get("sample_count", 0)),
                "no_ab_baseline_sample_count": int(baseline_summary.get("sample_count", 0)),
                "variant_test_count": int(test_summary.get("sample_count", 0)),
                "no_ab_baseline_test_count": int(baseline_test_summary.get("sample_count", 0)),
                "variant_t5_net_50bps_avg_ret_pct": summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "no_ab_t5_net_50bps_avg_ret_pct": baseline_summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "t5_net_50bps_delta_pct": t5_delta,
                "variant_test_t5_net_50bps_avg_ret_pct": test_summary.get("t5", {}).get("net_50bps_avg_ret_pct"),
                "no_ab_test_t5_net_50bps_avg_ret_pct": baseline_test_summary.get("t5", {}).get(
                    "net_50bps_avg_ret_pct"
                ),
                "test_t5_net_50bps_delta_pct": test_t5_delta,
                "risk_level": research_risk_level(
                    int(summary.get("sample_count", 0)),
                    int(test_summary.get("sample_count", 0)),
                    t5_delta,
                    test_t5_delta,
                ),
            }
        )
    return rows


def candidate_variants_for_record(record: dict[str, Any]) -> list[str]:
    variant_names: list[str] = [
        "limit_like_breakout",
        "moderate_volume_breakout",
        "fast_limit_like",
        "limit_like_and_moderate_volume",
    ]
    return [variant_name for variant_name in variant_names if record_matches_variant(record, variant_name)]


def variant_research_status(variant_name: str) -> str:
    if variant_name in {"limit_like_breakout", "moderate_volume_breakout"}:
        return "locked_shadow_candidate"
    if variant_name in {"fast_limit_like", "limit_like_and_moderate_volume"}:
        return "small_sample_shadow_candidate"
    return "watch_only"


def summarize_by_period(records: list[dict[str, Any]], outcome_key: str, date_key: str) -> dict[str, Any]:
    periods: dict[str, list[dict[str, Any]]] = {
        "train_20251024_20260331": [],
        "test_20260401_20260605": [],
    }
    for record in records:
        date_value: str = str(record.get(date_key, ""))
        if date_value <= "20260331":
            periods["train_20251024_20260331"].append(record)
        else:
            periods["test_20260401_20260605"].append(record)
    return {
        period_name: summarize_outcomes(period_records, outcome_key)
        for period_name, period_records in periods.items()
    }


def summarize_variant_periods(records: list[dict[str, Any]]) -> dict[str, Any]:
    variant_periods: dict[str, Any] = {}
    for variant_name in [
        "confirmed_all",
        "limit_like_breakout",
        "moderate_volume_breakout",
        "limit_like_and_moderate_volume",
        "fast_limit_like",
    ]:
        variant_records: list[dict[str, Any]] = filter_records_by_variant(records, variant_name)
        variant_periods[variant_name] = summarize_by_period(
            variant_records,
            "outcome_next_open_after_breakout",
            "breakout_date",
        )
    return variant_periods


def summarize_baseline_variant_periods(records: list[dict[str, Any]]) -> dict[str, Any]:
    variant_periods: dict[str, Any] = {}
    for variant_name in ["plain_all", "plain_limit_like", "plain_moderate_volume", "plain_strong_volume"]:
        variant_records: list[dict[str, Any]] = filter_baseline_by_variant(records, variant_name)
        variant_periods[variant_name] = summarize_by_period(
            variant_records,
            "outcome_next_open_after_breakout",
            "breakout_date",
        )
    return variant_periods


def locked_research_candidates(variant_summaries: dict[str, Any], variant_periods: dict[str, Any]) -> list[dict[str, Any]]:
    candidate_names: list[str] = [
        "limit_like_breakout",
        "moderate_volume_breakout",
        "fast_limit_like",
        "limit_like_and_moderate_volume",
    ]
    locked: list[dict[str, Any]] = []
    for variant_name in candidate_names:
        summary: dict[str, Any] = variant_summaries.get(variant_name, {})
        periods: dict[str, Any] = variant_periods.get(variant_name, {})
        test_summary: dict[str, Any] = periods.get("test_20260401_20260605", {})
        t5: dict[str, Any] = summary.get("t5", {})
        test_t5: dict[str, Any] = test_summary.get("t5", {})
        sample_count: int = int(summary.get("sample_count", 0))
        test_count: int = int(test_summary.get("sample_count", 0))
        net_50bps: float = finite_float(t5.get("net_50bps_avg_ret_pct"), math.nan)
        test_net_50bps: float = finite_float(test_t5.get("net_50bps_avg_ret_pct"), math.nan)
        status: str = "watch_only_insufficient_forward_evidence"
        if sample_count >= 100 and test_count >= 50 and net_50bps > 0.8 and test_net_50bps > 0.8:
            status = "locked_shadow_candidate"
        elif sample_count >= 50 and test_count >= 30 and net_50bps > 0.5 and test_net_50bps > 0.5:
            status = "small_sample_shadow_candidate"
        locked.append(
            {
                "variant": variant_name,
                "sample_count": sample_count,
                "test_count": test_count,
                "t5_avg_ret_pct": t5.get("avg_ret_pct"),
                "t5_net_20bps_avg_ret_pct": t5.get("net_20bps_avg_ret_pct"),
                "t5_net_50bps_avg_ret_pct": t5.get("net_50bps_avg_ret_pct"),
                "test_t5_avg_ret_pct": test_t5.get("avg_ret_pct"),
                "test_t5_net_50bps_avg_ret_pct": test_t5.get("net_50bps_avg_ret_pct"),
                "status": status,
            }
        )
    return locked


def write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")
    os.replace(tmp_path, path)


def markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    lines: list[str] = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def fmt_metric(summary: dict[str, Any], horizon: int, key: str) -> str:
    value: Any = summary.get(f"t{horizon}", {}).get(key)
    if value is None:
        return "N/A"
    return str(value)


def build_research_protocol_markdown(protocol: dict[str, Any]) -> str:
    sample_gate: dict[str, Any] = protocol.get("minimum_forward_sample_gate", {})
    upgrade: dict[str, Any] = protocol.get("upgrade_gates", {})
    discard: dict[str, Any] = protocol.get("discard_gates", {})
    gate_rows: list[list[str]] = [
        ["每个主变体完成 T10 后验事件数", str(sample_gate.get("completed_t10_events_per_primary_variant"))],
        ["每个主变体不同股票数", str(sample_gate.get("unique_stocks_per_primary_variant"))],
        ["每个主变体不同行业数", str(sample_gate.get("unique_industries_per_primary_variant"))],
        ["覆盖自然月", str(sample_gate.get("covered_calendar_months"))],
        ["单一月份占比上限", str(sample_gate.get("single_month_max_share_pct"))],
        ["单一行业占比上限", str(sample_gate.get("single_industry_max_share_pct"))],
        ["单一股票重复事件占比上限", str(sample_gate.get("single_stock_repeat_event_max_share_pct"))],
    ]
    upgrade_rows: list[list[str]] = []
    for variant, rules in upgrade.items():
        upgrade_rows.append(
            [
                str(variant),
                str(rules.get("t3_incremental_avg_min_pct")),
                str(rules.get("t5_incremental_avg_min_pct")),
                str(rules.get("t10_incremental_avg_min_pct")),
                str(rules.get("t5_win_rate_incremental_min_pct_points")),
                str(rules.get("t5_incremental_avg_without_top_5pct_min_pct")),
            ]
        )
    discard_rows: list[list[str]] = [
        [str(scope), "; ".join(str(item) for item in rules)]
        for scope, rules in discard.items()
    ]
    lines: list[str] = [
        "## V1.0 冻结研究协议",
        "",
        f"- version: `{protocol.get('version')}`",
        f"- status: `{protocol.get('status')}`",
        f"- A 段角色: `{protocol.get('a_segment_role')}`",
        f"- 主检验变体: `{protocol.get('primary_variants')}`",
        f"- 附录观察变体: `{protocol.get('appendix_variants_only')}`",
        f"- 主指标: `{protocol.get('primary_metric')}`",
        "",
        "### 最小前推样本门槛",
        "",
        markdown_table(["gate", "required"], gate_rows),
        "",
        "### 升级门槛",
        "",
        markdown_table(
            ["variant", "T3 avg delta", "T5 avg delta", "T10 avg delta", "T5 win delta pct", "T5 no top5 delta"],
            upgrade_rows,
        ),
        "",
        "### 废弃门槛",
        "",
        markdown_table(["scope", "discard_if"], discard_rows),
        "",
        "### 禁止结论",
        "",
        "- " + "\n- ".join(str(item) for item in protocol.get("prohibited_claims", [])),
        "",
    ]
    return "\n".join(lines)


def build_markdown(payload: dict[str, Any]) -> str:
    signal_a: dict[str, Any] = payload["summaries"]["signal_a_low_volume_bearish"]
    signal_b: dict[str, Any] = payload["summaries"]["signal_b_confirmed_breakout"]
    baseline: dict[str, Any] = payload["summaries"]["baseline_plain_breakout"]
    baseline_without_ab: dict[str, Any] = payload["summaries"]["baseline_plain_breakout_without_ab_context"]
    rows: list[list[str]] = []
    for label, summary in [
        ("A 缩量阴吸筹预判", signal_a),
        ("B 吸筹后放量突破", signal_b),
        ("普通放量突破对照", baseline),
        ("普通放量突破剔除 A+B", baseline_without_ab),
    ]:
        rows.append(
            [
                label,
                str(summary.get("sample_count", 0)),
                fmt_metric(summary, 3, "win_rate_pct"),
                fmt_metric(summary, 3, "avg_ret_pct"),
                fmt_metric(summary, 5, "win_rate_pct"),
                fmt_metric(summary, 5, "avg_ret_pct"),
                fmt_metric(summary, 10, "win_rate_pct"),
                fmt_metric(summary, 10, "avg_ret_pct"),
            ]
        )
    layer_rows: list[list[str]] = []
    for item in payload.get("candidate_layer_edges", [])[:12]:
        layer_rows.append(
            [
                str(item.get("layer_name")),
                str(item.get("layer_value")),
                str(item.get("sample_count")),
                str(item.get("t5_win_rate_pct")),
                str(item.get("t5_avg_ret_pct")),
                str(item.get("t5_profit_factor_like")),
                str(item.get("t10_avg_ret_pct")),
            ]
        )
    variant_rows: list[list[str]] = []
    for variant_name, summary in payload.get("variant_summaries", {}).get("signal_b_confirmed_breakout", {}).items():
        if int(summary.get("sample_count", 0)) < MIN_LAYER_SAMPLE_COUNT:
            continue
        variant_rows.append(
            [
                str(variant_name),
                str(summary.get("sample_count", 0)),
                fmt_metric(summary, 3, "avg_ret_pct"),
                fmt_metric(summary, 5, "win_rate_pct"),
                fmt_metric(summary, 5, "avg_ret_pct"),
                fmt_metric(summary, 5, "net_50bps_avg_ret_pct"),
                fmt_metric(summary, 5, "profit_factor_like"),
                fmt_metric(summary, 10, "avg_ret_pct"),
            ]
        )
    period_rows: list[list[str]] = []
    for variant_name, periods in payload.get("variant_period_summaries", {}).items():
        train_summary: dict[str, Any] = periods.get("train_20251024_20260331", {})
        test_summary: dict[str, Any] = periods.get("test_20260401_20260605", {})
        period_rows.append(
            [
                str(variant_name),
                str(train_summary.get("sample_count", 0)),
                fmt_metric(train_summary, 5, "avg_ret_pct"),
                str(test_summary.get("sample_count", 0)),
                fmt_metric(test_summary, 5, "avg_ret_pct"),
                fmt_metric(test_summary, 5, "net_50bps_avg_ret_pct"),
                fmt_metric(test_summary, 5, "profit_factor_like"),
            ]
        )
    locked_rows: list[list[str]] = [
        [
            str(item.get("variant")),
            str(item.get("sample_count")),
            str(item.get("test_count")),
            str(item.get("t5_net_50bps_avg_ret_pct")),
            str(item.get("test_t5_net_50bps_avg_ret_pct")),
            str(item.get("status")),
        ]
        for item in payload.get("locked_research_candidates", [])
    ]
    edge_audit_rows: list[list[str]] = [
        [
            str(item.get("variant")),
            str(item.get("baseline_variant")),
            str(item.get("sample_count")),
            str(item.get("test_count")),
            str(item.get("t5_net_50bps_delta_pct")),
            str(item.get("test_t5_net_50bps_delta_pct")),
            str(item.get("t10_net_50bps_delta_pct")),
            str(item.get("risk_level")),
        ]
        for item in payload.get("variant_edge_audit", [])
    ]
    ab_context_rows: list[list[str]] = [
        [
            str(item.get("variant")),
            str(item.get("no_ab_baseline_variant")),
            str(item.get("variant_sample_count")),
            str(item.get("no_ab_baseline_sample_count")),
            str(item.get("t5_net_50bps_delta_pct")),
            str(item.get("variant_test_count")),
            str(item.get("no_ab_baseline_test_count")),
            str(item.get("test_t5_net_50bps_delta_pct")),
            str(item.get("risk_level")),
        ]
        for item in payload.get("ab_context_incremental_audit", [])
    ]
    lines: list[str] = [
        "# 吸筹缩量阴影子回测",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- period: `{payload['period']['start_date']}` to `{payload['period']['end_date']}`",
        f"- generated_at: `{payload['generated_at']}`",
        "",
        "## 策略定义",
        "",
        "- A: 先出现试盘压力，3-15 个交易日后出现缩量阴线，回踩 MA20/MA60 支撑且不有效跌破。",
        "- B: A 出现后 10 个交易日内放量突破试盘高点。",
        "- 对照组: 普通 20 日高点放量突破，不要求前置 A 结构。",
        "",
        "## 汇总",
        "",
        markdown_table(
            ["group", "n", "T3 win%", "T3 avg%", "T5 win%", "T5 avg%", "T10 win%", "T10 avg%"],
            rows,
        ),
        "",
        "## A 信号突破转化",
        "",
        f"- breakout_within_10d_count: `{signal_a.get('breakout_within_10d_count', 0)}`",
        f"- breakout_within_10d_rate_pct: `{signal_a.get('breakout_within_10d_rate_pct', 0.0)}`",
        f"- support_label_distribution: `{signal_a.get('support_label_distribution', {})}`",
        "",
        "## 候选边界",
        "",
        markdown_table(
            ["layer", "value", "n", "T5 win%", "T5 avg%", "T5 PF", "T10 avg%"],
            layer_rows,
        )
        if layer_rows
        else "未发现满足最小样本与 T5 边际阈值的单因子候选边界。",
        "",
        "## 组合变体",
        "",
        markdown_table(
            ["variant", "n", "T3 avg%", "T5 win%", "T5 avg%", "T5 net50%", "T5 PF", "T10 avg%"],
            variant_rows,
        ),
        "",
        "## 时间切分",
        "",
        markdown_table(
            ["variant", "train n", "train T5 avg%", "test n", "test T5 avg%", "test T5 net50%", "test T5 PF"],
            period_rows,
        ),
        "",
        "## 锁定候选",
        "",
        markdown_table(
            ["variant", "n", "test n", "T5 net50%", "test T5 net50%", "status"],
            locked_rows,
        ),
        "",
        "## 增量边际审计",
        "",
        markdown_table(
            ["variant", "baseline", "n", "test n", "T5 net50 delta", "test T5 net50 delta", "T10 net50 delta", "risk"],
            edge_audit_rows,
        ),
        "",
        "## 无 A 背景对照审计",
        "",
        "这里比较的是：有 A 背景的同类型突破 vs 剔除 A+B 事件后的同类型普通突破。",
        "",
        markdown_table(
            [
                "variant",
                "no-A baseline",
                "A+B n",
                "no-A n",
                "T5 net50 delta",
                "A+B test n",
                "no-A test n",
                "test T5 net50 delta",
                "risk",
            ],
            ab_context_rows,
        ),
        "",
        "## 研究结论",
        "",
        "- A 段缩量阴回踩本身为负边际，只能作为结构背景，不作为触发点。",
        "- B 段整体接近普通突破基准，必须用变体相对基准增量来筛选，不能只看绝对收益。",
        "- 无 A 背景对照用于检验 A 是否真的贡献增量；若该差值消失，A 应继续降级甚至删除。",
        "- `medium_incremental_edge_requires_forward_confirmation` 只代表值得继续前推观察，不代表可生产化。",
        "- `high_small_sample` 或 `high_no_clear_incremental_edge` 只能保留为观察项，不能升级。",
        "",
        build_research_protocol_markdown(payload.get("research_protocol_v1", {})),
        "",
        "## 边界",
        "",
        "本报告仅用于影子研究，未接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def build_forward_markdown(payload: dict[str, Any]) -> str:
    rows: list[list[str]] = []
    for item in payload.get("candidates", []):
        rows.append(
            [
                str(item.get("ts_code")),
                str(item.get("name")),
                str(item.get("breakout_date")),
                ",".join(str(value) for value in item.get("matched_variants", [])),
                str(item.get("research_status")),
                str(item.get("breakout_pct_chg")),
                str(item.get("volume_to_signal")),
                str(item.get("support_label")),
                str(item.get("days_to_breakout")),
            ]
        )
    lines: list[str] = [
        "# 吸筹缩量阴前推影子观察",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- target_date: `{payload['target_date']}`",
        f"- generated_at: `{payload['generated_at']}`",
        f"- total_candidates: `{payload['total_candidates']}`",
        "",
        "## 候选",
        "",
        markdown_table(
            ["code", "name", "date", "variants", "status", "breakout%", "vol/signal", "support", "days"],
            rows,
        )
        if rows
        else "当日没有命中锁定候选或小样本候选。",
        "",
        "## 边界",
        "",
        "本报告仅用于前推影子观察，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def build_payload(start_date: str, end_date: str, max_codes: int) -> dict[str, Any]:
    history: pd.DataFrame = load_daily_history(start_date, end_date)
    signal_a, signal_b = build_signal_records(history, max_codes, 11)
    baseline = build_baseline_breakouts(history, max_codes)
    no_ab_baseline = baseline_without_ab_context(baseline, signal_b)
    signal_a_layers: dict[str, Any] = {
        layer_name: summarize_by_layer(signal_a, "outcome_next_open_after_signal", layer_name)
        for layer_name in ["support_label", "days_from_probe", "pullback_depth", "vol_ratio_5"]
    }
    signal_b_layers: dict[str, Any] = {
        layer_name: summarize_by_layer(signal_b, "outcome_next_open_after_breakout", layer_name)
        for layer_name in [
            "support_label",
            "days_from_probe",
            "days_to_breakout",
            "pullback_depth",
            "vol_ratio_5",
            "volume_to_signal",
            "breakout_pct_chg",
            "close_over_anchor",
        ]
    }
    candidate_edges: list[dict[str, Any]] = candidate_layer_edges(
        {f"signal_b.{layer_name}": value for layer_name, value in signal_b_layers.items()}
    )
    signal_b_variant_summaries: dict[str, Any] = summarize_confirmed_variants(signal_b)
    baseline_variant_summaries: dict[str, Any] = summarize_baseline_variants(baseline)
    no_ab_baseline_variant_summaries: dict[str, Any] = summarize_baseline_variants(no_ab_baseline)
    signal_b_variant_periods: dict[str, Any] = summarize_variant_periods(signal_b)
    baseline_variant_periods: dict[str, Any] = summarize_baseline_variant_periods(baseline)
    no_ab_baseline_variant_periods: dict[str, Any] = summarize_baseline_variant_periods(no_ab_baseline)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "period": {
            "start_date": start_date,
            "end_date": end_date,
            "trade_date_count": int(history["trade_date"].nunique()),
            "stock_count": int(history["ts_code"].nunique()),
            "row_count": int(len(history)),
            "max_codes": max_codes,
        },
        "research_protocol_v1": research_protocol_v1(),
        "rule_manifest": {
            "probe_pressure": {
                "pct_chg_min": 1.5,
                "vol_ratio_20_min": 1.5,
                "amount_min_k_yuan": 50000.0,
                "upper_shadow_min_or_close_position_max": "upper_shadow>=0.22 or close_position<=0.62",
            },
            "low_volume_bearish": {
                "days_after_probe": "3..15",
                "pct_chg_range": "-4.5..0.5",
                "pullback_depth_pct": "2.5..18.0",
                "vol_ratio_5_max": 0.82,
                "vol_to_probe_max": 0.68,
                "support": "nearest MA20/MA60, low within -3.0..2.5 pct, close no lower than -1.2 pct",
            },
            "confirmed_breakout": {
                "days_after_signal": "1..10",
                "close_over_probe_high_min_pct": 0.5,
                "pct_chg_min": 1.5,
                "vol_ratio_5_min": 1.2,
                "vol_to_signal_min": 1.35,
            },
        },
        "summaries": {
            "signal_a_low_volume_bearish": summarize_signal_a(signal_a),
            "signal_b_confirmed_breakout": summarize_outcomes(signal_b, "outcome_next_open_after_breakout"),
            "baseline_plain_breakout": summarize_outcomes(baseline, "outcome_next_open_after_breakout"),
            "baseline_plain_breakout_without_ab_context": summarize_outcomes(
                no_ab_baseline,
                "outcome_next_open_after_breakout",
            ),
        },
        "layer_summaries": {
            "signal_a_low_volume_bearish": signal_a_layers,
            "signal_b_confirmed_breakout": signal_b_layers,
        },
        "candidate_layer_edges": candidate_edges,
        "variant_summaries": {
            "signal_b_confirmed_breakout": signal_b_variant_summaries,
            "baseline_plain_breakout": baseline_variant_summaries,
            "baseline_plain_breakout_without_ab_context": no_ab_baseline_variant_summaries,
        },
        "variant_period_summaries": signal_b_variant_periods,
        "baseline_variant_period_summaries": baseline_variant_periods,
        "baseline_without_ab_variant_period_summaries": no_ab_baseline_variant_periods,
        "variant_edge_audit": variant_edge_audit(
            signal_b_variant_summaries,
            baseline_variant_summaries,
            signal_b_variant_periods,
            baseline_variant_periods,
        ),
        "ab_context_incremental_audit": ab_context_incremental_audit(
            signal_b_variant_summaries,
            no_ab_baseline_variant_summaries,
            signal_b_variant_periods,
            no_ab_baseline_variant_periods,
        ),
        "locked_research_candidates": locked_research_candidates(signal_b_variant_summaries, signal_b_variant_periods),
        "top_examples": {
            "signal_a_t10": top_records(signal_a, "outcome_next_open_after_signal", "ret_t10_close_pct", 10),
            "signal_b_t10": top_records(signal_b, "outcome_next_open_after_breakout", "ret_t10_close_pct", 10),
            "baseline_t10": top_records(baseline, "outcome_next_open_after_breakout", "ret_t10_close_pct", 10),
        },
        "sample_records": {
            "signal_a_first_20": signal_a[:20],
            "signal_b_first_20": signal_b[:20],
            "baseline_first_20": baseline[:20],
        },
    }
    return payload


def build_forward_payload(target_date: str, max_codes: int) -> dict[str, Any]:
    if not target_date:
        target_date = last_available_trade_date()
    start_date: str = prior_trade_date(target_date, 100)
    history: pd.DataFrame = load_daily_history(start_date, target_date)
    _, signal_b = build_signal_records(history, max_codes, 0)
    candidate_records: list[dict[str, Any]] = []
    for record in signal_b:
        if str(record.get("breakout_date")) != target_date:
            continue
        variants: list[str] = candidate_variants_for_record(record)
        if not variants:
            continue
        primary_status: str = "small_sample_shadow_candidate"
        if any(variant_research_status(variant) == "locked_shadow_candidate" for variant in variants):
            primary_status = "locked_shadow_candidate"
        details: dict[str, Any] = record.get("details", {})
        breakout: dict[str, Any] = record.get("breakout_details", {})
        candidate_records.append(
            {
                "ts_code": record.get("ts_code"),
                "name": record.get("name"),
                "anchor_date": record.get("anchor_date"),
                "signal_date": record.get("signal_date"),
                "breakout_date": record.get("breakout_date"),
                "matched_variants": variants,
                "research_status": primary_status,
                "breakout_pct_chg": breakout.get("pct_chg"),
                "volume_to_signal": breakout.get("volume_to_signal"),
                "close_over_anchor_pct": breakout.get("close_over_anchor_pct"),
                "support_label": details.get("support_label"),
                "pullback_depth_pct": details.get("pullback_depth_pct"),
                "signal_vol_ratio_5": details.get("vol_ratio_5"),
                "days_from_probe": record.get("days_from_probe"),
                "days_to_breakout": record.get("days_to_breakout"),
                "outcome_tracking": {
                    "entry_policy": "next_trade_day_open_for_research_measurement_only",
                    "horizons": ["T3", "T5", "T10"],
                    "status": "pending_until_future_daily_cache_available",
                },
            }
        )
    candidate_records.sort(key=lambda item: (str(item["research_status"]), str(item["ts_code"])))
    return {
        "schema_version": f"{SCHEMA_VERSION}_forward",
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "target_date": target_date,
        "history_start_date": start_date,
        "history_end_date": target_date,
        "total_candidates": len(candidate_records),
        "locked_candidate_count": sum(1 for item in candidate_records if item["research_status"] == "locked_shadow_candidate"),
        "small_sample_candidate_count": sum(
            1 for item in candidate_records if item["research_status"] == "small_sample_shadow_candidate"
        ),
        "candidates": candidate_records,
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def forward_json_path(signal_date: str) -> str:
    return os.path.join(RESEARCH_PATH, f"accumulation_low_volume_bearish_forward_{signal_date}.json")


def load_forward_payload(signal_date: str) -> dict[str, Any]:
    path: str = forward_json_path(signal_date)
    if not os.path.exists(path):
        raise FileNotFoundError(f"forward payload missing: {path}")
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"forward payload root must be object: {path}")
    return data


def candidate_truth_outcome(history: pd.DataFrame, ts_code: str, signal_date: str) -> dict[str, Any]:
    rows: pd.DataFrame = history[history["ts_code"] == ts_code].sort_values("trade_date").reset_index(drop=True)
    if rows.empty:
        return {"status": "missing_code_history"}
    positions: list[int] = [index for index, value in enumerate(rows["trade_date"].astype(str).tolist()) if value == signal_date]
    if not positions:
        return {"status": "missing_signal_date"}
    signal_position: int = positions[0]
    entry_position: int = signal_position + 1
    if entry_position >= len(rows):
        return {"status": "pending_entry_day"}
    outcome: dict[str, Any] = outcome_from_entry(rows, entry_position, [3, 5, 10])
    completed: list[str] = []
    pending: list[str] = []
    for horizon in [3, 5, 10]:
        if f"ret_t{horizon}_close_pct" in outcome:
            expected_end_position: int = entry_position + horizon - 1
            if expected_end_position < len(rows):
                completed.append(f"T{horizon}")
            else:
                pending.append(f"T{horizon}")
        else:
            pending.append(f"T{horizon}")
    outcome["status"] = "completed" if not pending else "partial_pending"
    outcome["completed_horizons"] = completed
    outcome["pending_horizons"] = pending
    return outcome


def build_truth_markdown(payload: dict[str, Any]) -> str:
    rows: list[list[str]] = []
    for item in payload.get("truth_rows", []):
        outcome: dict[str, Any] = item.get("outcome", {})
        rows.append(
            [
                str(item.get("ts_code")),
                str(item.get("name")),
                ",".join(str(value) for value in item.get("matched_variants", [])),
                str(outcome.get("status")),
                str(outcome.get("ret_t3_close_pct", "pending")),
                str(outcome.get("ret_t5_close_pct", "pending")),
                str(outcome.get("ret_t10_close_pct", "pending")),
            ]
        )
    lines: list[str] = [
        "# 吸筹缩量阴前推后验",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- signal_date: `{payload['signal_date']}`",
        f"- as_of_date: `{payload['as_of_date']}`",
        f"- generated_at: `{payload['generated_at']}`",
        "",
        "## 后验",
        "",
        markdown_table(["code", "name", "variants", "status", "T3%", "T5%", "T10%"], rows)
        if rows
        else "没有候选可更新。",
        "",
        "## 边界",
        "",
        "本报告仅用于前推影子后验，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def build_truth_payload(signal_date: str, as_of_date: str) -> dict[str, Any]:
    if not signal_date:
        signal_date = last_available_trade_date()
    if not as_of_date:
        as_of_date = last_available_trade_date()
    forward_payload: dict[str, Any] = load_forward_payload(signal_date)
    start_date: str = prior_trade_date(signal_date, 5)
    history: pd.DataFrame = load_daily_history(start_date, as_of_date)
    truth_rows: list[dict[str, Any]] = []
    for candidate in forward_payload.get("candidates", []):
        if not isinstance(candidate, dict):
            continue
        ts_code: str = str(candidate.get("ts_code", ""))
        truth_rows.append(
            {
                "ts_code": ts_code,
                "name": candidate.get("name"),
                "matched_variants": candidate.get("matched_variants", []),
                "research_status": candidate.get("research_status"),
                "outcome": candidate_truth_outcome(history, ts_code, signal_date),
            }
        )
    return {
        "schema_version": f"{SCHEMA_VERSION}_truth",
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "as_of_date": as_of_date,
        "forward_total_candidates": forward_payload.get("total_candidates", 0),
        "truth_rows": truth_rows,
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def write_markdown_atomic(path: str, markdown: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        file_obj.write(markdown)
        file_obj.write("\n")
    os.replace(tmp_path, path)


def write_forward_artifacts(payload: dict[str, Any]) -> dict[str, str]:
    target_date: str = str(payload["target_date"])
    stem: str = f"accumulation_low_volume_bearish_forward_{target_date}"
    json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
    md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
    write_json_atomic(json_path, payload)
    write_markdown_atomic(md_path, build_forward_markdown(payload))
    return {"json": json_path, "markdown": md_path}


def write_truth_artifacts(payload: dict[str, Any]) -> dict[str, str]:
    signal_date: str = str(payload["signal_date"])
    as_of_date: str = str(payload["as_of_date"])
    stem: str = f"accumulation_low_volume_bearish_truth_{signal_date}_asof_{as_of_date}"
    json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
    md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
    write_json_atomic(json_path, payload)
    write_markdown_atomic(md_path, build_truth_markdown(payload))
    return {"json": json_path, "markdown": md_path}


def load_json_object(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"json root must be object: {path}")
    return data


def latest_truth_payloads(as_of_date: str) -> list[dict[str, Any]]:
    latest_by_signal_date: dict[str, tuple[str, dict[str, Any]]] = {}
    for path in sorted(glob.glob(os.path.join(RESEARCH_PATH, "accumulation_low_volume_bearish_truth_*_asof_*.json"))):
        basename: str = os.path.basename(path)
        marker: str = basename.replace("accumulation_low_volume_bearish_truth_", "").replace(".json", "")
        if "_asof_" not in marker:
            continue
        signal_date, truth_as_of = marker.split("_asof_", 1)
        if truth_as_of > as_of_date:
            continue
        payload: dict[str, Any] = load_json_object(path)
        old: tuple[str, dict[str, Any]] | None = latest_by_signal_date.get(signal_date)
        if old is None or truth_as_of > old[0]:
            latest_by_signal_date[signal_date] = (truth_as_of, payload)
    return [item[1] for item in sorted(latest_by_signal_date.values(), key=lambda value: value[0], reverse=True)]


def latest_truth_by_signal_date(as_of_date: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for payload in latest_truth_payloads(as_of_date):
        signal_date: str = str(payload.get("signal_date", ""))
        if signal_date:
            result[signal_date] = payload
    return result


def truth_payload_has_pending(payload: dict[str, Any]) -> bool:
    for row in payload.get("truth_rows", []):
        if not isinstance(row, dict):
            continue
        if row.get("outcome", {}).get("status") != "completed":
            return True
    return False


def refresh_forward_and_pending_truth(target_date: str, max_codes: int, write: bool) -> dict[str, Any]:
    forward_payload: dict[str, Any] = build_forward_payload(target_date, max_codes)
    written: dict[str, Any] = {"forward": {}, "truth": {}}
    if write:
        written["forward"] = write_forward_artifacts(forward_payload)
    latest_truth: dict[str, dict[str, Any]] = latest_truth_by_signal_date(target_date)
    signal_dates: set[str] = set(latest_truth.keys())
    signal_dates.add(target_date)
    for signal_date in sorted(signal_dates):
        existing: dict[str, Any] | None = latest_truth.get(signal_date)
        should_refresh: bool = signal_date == target_date
        if existing is not None and truth_payload_has_pending(existing):
            should_refresh = True
        if not should_refresh:
            continue
        try:
            truth_payload: dict[str, Any] = build_truth_payload(signal_date, target_date)
        except FileNotFoundError:
            continue
        if write:
            written["truth"][signal_date] = write_truth_artifacts(truth_payload)
        latest_truth[signal_date] = truth_payload
    return {"forward": forward_payload, "truth_by_signal_date": latest_truth, "written": written}


def truth_summary_rows(truth_payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for payload in truth_payloads:
        signal_date: str = str(payload.get("signal_date", ""))
        as_of_date: str = str(payload.get("as_of_date", ""))
        truth_rows: list[Any] = payload.get("truth_rows", [])
        completed: int = 0
        pending: int = 0
        t5_values: list[float] = []
        for row in truth_rows:
            if not isinstance(row, dict):
                continue
            outcome: dict[str, Any] = row.get("outcome", {})
            if outcome.get("status") == "completed":
                completed += 1
            else:
                pending += 1
            t5_value: float = finite_float(outcome.get("ret_t5_close_pct"), math.nan)
            if math.isfinite(t5_value):
                t5_values.append(t5_value)
        average_t5: float | None = round(float(pd.Series(t5_values).mean()), 3) if t5_values else None
        rows.append(
            {
                "signal_date": signal_date,
                "as_of_date": as_of_date,
                "total": len(truth_rows),
                "completed": completed,
                "pending": pending,
                "avg_t5_pct": average_t5,
            }
        )
    return rows


def truth_payloads_for_window(start_date: str, end_date: str) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for payload in latest_truth_payloads(end_date):
        signal_date: str = str(payload.get("signal_date", ""))
        if start_date and signal_date < start_date:
            continue
        if end_date and signal_date > end_date:
            continue
        payloads.append(payload)
    return sorted(payloads, key=lambda item: str(item.get("signal_date", "")))


def append_variant_metrics(metrics: dict[str, dict[str, Any]], variant: str, row: dict[str, Any]) -> None:
    outcome: dict[str, Any] = row.get("outcome", {})
    item: dict[str, Any] = metrics.setdefault(
        variant,
        {
            "candidate_count": 0,
            "completed_count": 0,
            "pending_count": 0,
            "t3_values": [],
            "t5_values": [],
            "t10_values": [],
        },
    )
    item["candidate_count"] += 1
    if outcome.get("status") == "completed":
        item["completed_count"] += 1
    else:
        item["pending_count"] += 1
    for horizon in [3, 5, 10]:
        value: float = finite_float(outcome.get(f"ret_t{horizon}_close_pct"), math.nan)
        if math.isfinite(value):
            item[f"t{horizon}_values"].append(value)


def summarize_metric_values(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"valid_count": 0}
    series: pd.Series = pd.Series(values)
    result: dict[str, Any] = {
        "valid_count": len(values),
        "win_rate_pct": round(float((series > 0).mean() * 100.0), 3),
        "avg_ret_pct": round(float(series.mean()), 3),
        "median_ret_pct": round(float(series.median()), 3),
        "profit_factor_like": round(
            float(series[series > 0].sum() / abs(series[series < 0].sum()))
            if float(abs(series[series < 0].sum())) > 0
            else 0.0,
            3,
        ),
    }
    for cost_bps in ROUND_TRIP_COST_BPS:
        cost_pct: float = cost_bps / 100.0
        net_series: pd.Series = series - cost_pct
        result[f"net_{cost_bps}bps_win_rate_pct"] = round(float((net_series > 0).mean() * 100.0), 3)
        result[f"net_{cost_bps}bps_avg_ret_pct"] = round(float(net_series.mean()), 3)
    return result


def summarize_walk_forward_metrics(metrics: dict[str, dict[str, Any]]) -> dict[str, Any]:
    summaries: dict[str, Any] = {}
    for variant, raw in sorted(metrics.items()):
        summary: dict[str, Any] = {
            "candidate_count": raw.get("candidate_count", 0),
            "completed_count": raw.get("completed_count", 0),
            "pending_count": raw.get("pending_count", 0),
        }
        for horizon in [3, 5, 10]:
            summary[f"t{horizon}"] = summarize_metric_values(raw.get(f"t{horizon}_values", []))
        summaries[variant] = summary
    return summaries


def build_walk_forward_payload(start_date: str, end_date: str) -> dict[str, Any]:
    if not end_date:
        end_date = last_available_trade_date()
    payloads: list[dict[str, Any]] = truth_payloads_for_window(start_date, end_date)
    variant_metrics: dict[str, dict[str, Any]] = {}
    all_metrics: dict[str, dict[str, Any]] = {}
    signal_rows: list[dict[str, Any]] = []
    for payload in payloads:
        signal_date: str = str(payload.get("signal_date", ""))
        as_of_date: str = str(payload.get("as_of_date", ""))
        truth_rows: list[Any] = payload.get("truth_rows", [])
        completed: int = 0
        pending: int = 0
        for row in truth_rows:
            if not isinstance(row, dict):
                continue
            append_variant_metrics(all_metrics, "all_candidates", row)
            for variant in row.get("matched_variants", []):
                append_variant_metrics(variant_metrics, str(variant), row)
            if row.get("outcome", {}).get("status") == "completed":
                completed += 1
            else:
                pending += 1
        signal_rows.append(
            {
                "signal_date": signal_date,
                "as_of_date": as_of_date,
                "candidate_count": len(truth_rows),
                "completed_count": completed,
                "pending_count": pending,
            }
        )
    return {
        "schema_version": f"{SCHEMA_VERSION}_walk_forward",
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "period": {
            "start_date": start_date,
            "end_date": end_date,
            "signal_date_count": len(signal_rows),
        },
        "signal_rows": signal_rows,
        "summaries": {
            "all_candidates": summarize_walk_forward_metrics(all_metrics).get("all_candidates", {}),
            "by_variant": summarize_walk_forward_metrics(variant_metrics),
        },
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def walk_forward_paths(end_date: str) -> dict[str, str]:
    stem: str = f"accumulation_low_volume_bearish_walk_forward_{end_date}"
    return {
        "json": os.path.join(RESEARCH_PATH, f"{stem}.json"),
        "markdown": os.path.join(RESEARCH_PATH, f"{stem}.md"),
    }


def build_walk_forward_markdown(payload: dict[str, Any]) -> str:
    all_summary: dict[str, Any] = payload.get("summaries", {}).get("all_candidates", {})
    variant_rows: list[list[str]] = []
    for variant, summary in payload.get("summaries", {}).get("by_variant", {}).items():
        t5: dict[str, Any] = summary.get("t5", {})
        variant_rows.append(
            [
                str(variant),
                str(summary.get("candidate_count", 0)),
                str(summary.get("completed_count", 0)),
                str(summary.get("pending_count", 0)),
                str(t5.get("valid_count", 0)),
                str(t5.get("win_rate_pct", "N/A")),
                str(t5.get("avg_ret_pct", "N/A")),
                str(t5.get("net_50bps_avg_ret_pct", "N/A")),
                str(t5.get("profit_factor_like", "N/A")),
            ]
        )
    signal_rows: list[list[str]] = []
    for row in payload.get("signal_rows", []):
        signal_rows.append(
            [
                str(row.get("signal_date")),
                str(row.get("as_of_date")),
                str(row.get("candidate_count")),
                str(row.get("completed_count")),
                str(row.get("pending_count")),
            ]
        )
    lines: list[str] = [
        "# 吸筹缩量阴滚动前推评估",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- start_date: `{payload.get('period', {}).get('start_date', '')}`",
        f"- end_date: `{payload.get('period', {}).get('end_date', '')}`",
        f"- signal_date_count: `{payload.get('period', {}).get('signal_date_count', 0)}`",
        f"- generated_at: `{payload['generated_at']}`",
        "",
        "## 总体",
        "",
        markdown_table(
            ["scope", "n", "completed", "pending", "T5 n", "T5 win%", "T5 avg%", "T5 net50%", "T5 PF"],
            [
                [
                    "all_candidates",
                    str(all_summary.get("candidate_count", 0)),
                    str(all_summary.get("completed_count", 0)),
                    str(all_summary.get("pending_count", 0)),
                    str(all_summary.get("t5", {}).get("valid_count", 0)),
                    str(all_summary.get("t5", {}).get("win_rate_pct", "N/A")),
                    str(all_summary.get("t5", {}).get("avg_ret_pct", "N/A")),
                    str(all_summary.get("t5", {}).get("net_50bps_avg_ret_pct", "N/A")),
                    str(all_summary.get("t5", {}).get("profit_factor_like", "N/A")),
                ]
            ],
        ),
        "",
        "## 变体",
        "",
        markdown_table(
            ["variant", "n", "completed", "pending", "T5 n", "T5 win%", "T5 avg%", "T5 net50%", "T5 PF"],
            variant_rows,
        )
        if variant_rows
        else "暂无可汇总的变体后验。",
        "",
        "## 信号日期",
        "",
        markdown_table(["signal_date", "as_of", "n", "completed", "pending"], signal_rows)
        if signal_rows
        else "暂无前推后验日期。",
        "",
        "## 边界",
        "",
        "本报告仅用于只读滚动研究评估，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def build_daily_board_payload(target_date: str, max_codes: int, refresh: bool, write_refresh: bool) -> dict[str, Any]:
    if not target_date:
        target_date = last_available_trade_date()
    refresh_result: dict[str, Any] = {"written": {}}
    if refresh:
        refresh_result = refresh_forward_and_pending_truth(target_date, max_codes, write_refresh)
        forward_payload: dict[str, Any] = refresh_result["forward"]
        truth_payloads: list[dict[str, Any]] = list(refresh_result["truth_by_signal_date"].values())
    else:
        try:
            forward_payload = load_forward_payload(target_date)
        except FileNotFoundError:
            forward_payload = build_forward_payload(target_date, max_codes)
        truth_payloads = latest_truth_payloads(target_date)
    truth_rows: list[dict[str, Any]] = truth_summary_rows(truth_payloads)
    pending_dates: list[str] = [
        row["signal_date"]
        for row in truth_rows
        if int(row.get("pending", 0)) > 0
    ]
    completed_dates: list[str] = [
        row["signal_date"]
        for row in truth_rows
        if int(row.get("completed", 0)) > 0 and int(row.get("pending", 0)) == 0
    ]
    return {
        "schema_version": f"{SCHEMA_VERSION}_daily_board",
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "target_date": target_date,
        "auto_refresh": {
            "enabled": refresh,
            "write_refresh": write_refresh,
            "written": refresh_result.get("written", {}),
        },
        "forward": {
            "target_date": forward_payload.get("target_date"),
            "total_candidates": forward_payload.get("total_candidates", 0),
            "locked_candidate_count": forward_payload.get("locked_candidate_count", 0),
            "small_sample_candidate_count": forward_payload.get("small_sample_candidate_count", 0),
            "candidates": forward_payload.get("candidates", []),
        },
        "truth_summary": {
            "date_count": len(truth_rows),
            "completed_date_count": len(completed_dates),
            "pending_date_count": len(pending_dates),
            "pending_dates": pending_dates,
            "completed_dates": completed_dates,
            "rows": truth_rows,
        },
        "next_observation": {
            "forward_command": f"python3 yoga_accumulation_low_volume_bearish_backtest.py forward --date {target_date} --write",
            "truth_update_command_template": (
                "python3 yoga_accumulation_low_volume_bearish_backtest.py truth "
                "--signal-date YYYYMMDD --date ASOF_YYYYMMDD --write"
            ),
            "daily_board_command": f"python3 yoga_accumulation_low_volume_bearish_backtest.py daily-board --date {target_date} --write",
            "pending_dates": pending_dates,
        },
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def build_daily_board_markdown(payload: dict[str, Any]) -> str:
    forward: dict[str, Any] = payload.get("forward", {})
    candidate_rows: list[list[str]] = []
    for item in forward.get("candidates", []):
        candidate_rows.append(
            [
                str(item.get("ts_code")),
                str(item.get("name")),
                ",".join(str(value) for value in item.get("matched_variants", [])),
                str(item.get("research_status")),
                str(item.get("breakout_pct_chg")),
                str(item.get("volume_to_signal")),
            ]
        )
    truth_table_rows: list[list[str]] = []
    for row in payload.get("truth_summary", {}).get("rows", []):
        truth_table_rows.append(
            [
                str(row.get("signal_date")),
                str(row.get("as_of_date")),
                str(row.get("total")),
                str(row.get("completed")),
                str(row.get("pending")),
                str(row.get("avg_t5_pct")),
            ]
        )
    lines: list[str] = [
        "# 吸筹缩量阴每日研究面板",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- target_date: `{payload['target_date']}`",
        f"- generated_at: `{payload['generated_at']}`",
        f"- auto_refresh: `{payload.get('auto_refresh', {}).get('enabled', False)}`",
        "",
        "## 今日前推",
        "",
        f"- 候选总数: `{forward.get('total_candidates', 0)}`",
        f"- 锁定候选: `{forward.get('locked_candidate_count', 0)}`",
        f"- 小样本候选: `{forward.get('small_sample_candidate_count', 0)}`",
        "",
        markdown_table(
            ["code", "name", "variants", "status", "breakout%", "vol/signal"],
            candidate_rows,
        )
        if candidate_rows
        else "今日没有前推候选。",
        "",
        "## 后验进度",
        "",
        markdown_table(
            ["signal_date", "as_of", "total", "completed", "pending", "avg T5%"],
            truth_table_rows,
        )
        if truth_table_rows
        else "暂无后验记录。",
        "",
        "## 下一步观察",
        "",
        f"- 待更新日期: `{payload.get('next_observation', {}).get('pending_dates', [])}`",
        f"- 每日命令: `{payload.get('next_observation', {}).get('daily_board_command', '')}`",
        "",
        "## 边界",
        "",
        "本面板仅用于只读研究观察，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def run_record_paths(target_date: str) -> dict[str, str]:
    stem: str = f"accumulation_low_volume_bearish_daily_run_{target_date}"
    return {
        "record": os.path.join(RESEARCH_PATH, f"{stem}.json"),
        "latest": os.path.join(RESEARCH_PATH, "accumulation_low_volume_bearish_daily_run_latest.json"),
    }


def build_daily_run_record(payload: dict[str, Any], written_paths: dict[str, Any]) -> dict[str, Any]:
    forward: dict[str, Any] = payload.get("forward", {})
    truth_summary: dict[str, Any] = payload.get("truth_summary", {})
    return {
        "schema_version": f"{SCHEMA_VERSION}_daily_run_record",
        "research_mode": RESEARCH_MODE,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "target_date": payload.get("target_date"),
        "status": "ok",
        "forward_total_candidates": forward.get("total_candidates", 0),
        "locked_candidate_count": forward.get("locked_candidate_count", 0),
        "truth_date_count": truth_summary.get("date_count", 0),
        "truth_pending_date_count": truth_summary.get("pending_date_count", 0),
        "pending_dates": truth_summary.get("pending_dates", []),
        "written_paths": written_paths,
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def write_daily_run_record(record: dict[str, Any]) -> dict[str, str]:
    target_date: str = str(record["target_date"])
    paths: dict[str, str] = run_record_paths(target_date)
    write_json_atomic(paths["record"], record)
    write_json_atomic(paths["latest"], record)
    return paths


def latest_daily_run_record_path() -> str:
    return os.path.join(RESEARCH_PATH, "accumulation_low_volume_bearish_daily_run_latest.json")


def collect_paths(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        paths: list[str] = []
        for child in value.values():
            paths.extend(collect_paths(child))
        return paths
    if isinstance(value, list):
        paths = []
        for child in value:
            paths.extend(collect_paths(child))
        return paths
    return []


def boundary_violations(payload: dict[str, Any], label: str, required: bool) -> list[str]:
    boundary: Any = payload.get("boundary")
    if not isinstance(boundary, dict):
        return [f"{label}: missing boundary"] if required else []
    violations: list[str] = []
    for key in BOUNDARY_KEYS:
        if boundary.get(key) is not False:
            violations.append(f"{label}: boundary.{key} is not false")
    return violations


def status_artifact_boundary_required(payload: dict[str, Any]) -> bool:
    schema_version: str = str(payload.get("schema_version", ""))
    expected_suffixes: tuple[str, ...] = ("_forward", "_truth", "_daily_board", "_daily_run_record")
    return schema_version.startswith(SCHEMA_VERSION) and schema_version.endswith(expected_suffixes)


def status_paths() -> dict[str, str]:
    return {
        "json": os.path.join(RESEARCH_PATH, "accumulation_low_volume_bearish_status_latest.json"),
        "markdown": os.path.join(RESEARCH_PATH, "accumulation_low_volume_bearish_status_latest.md"),
    }


def build_status_markdown(payload: dict[str, Any]) -> str:
    missing_rows: list[list[str]] = [[path] for path in payload.get("artifact_missing_paths", [])]
    boundary_rows: list[list[str]] = [[violation] for violation in payload.get("boundary_violations", [])]
    lines: list[str] = [
        "# 吸筹缩量阴自动化状态",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- target_date: `{payload.get('target_date', '')}`",
        f"- run_status: `{payload.get('run_status', '')}`",
        f"- generated_at: `{payload['generated_at']}`",
        f"- ready_for_scheduler: `{payload['ready_for_scheduler']}`",
        "",
        "## 产物检查",
        "",
        f"- latest_record_path: `{payload.get('latest_record_path', '')}`",
        f"- artifact_count: `{payload.get('artifact_count', 0)}`",
        f"- artifact_missing_count: `{payload.get('artifact_missing_count', 0)}`",
        markdown_table(["missing_path"], missing_rows) if missing_rows else "产物齐全。",
        "",
        "## 边界检查",
        "",
        f"- boundary_ok: `{payload.get('boundary_ok', False)}`",
        markdown_table(["violation"], boundary_rows) if boundary_rows else "边界字段全部为 false。",
        "",
        "## 待观察窗口",
        "",
        f"- pending_dates: `{payload.get('pending_dates', [])}`",
        "",
        "## 自动化入口",
        "",
        "- 每日只读刷新命令: `python3 yoga_accumulation_low_volume_bearish_backtest.py daily-run`",
        "- 状态验收命令: `python3 yoga_accumulation_low_volume_bearish_backtest.py status --write`",
        "",
        "## 边界",
        "",
        "本状态页仅用于只读研究验收，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def build_status_payload(write: bool) -> dict[str, Any]:
    latest_path: str = latest_daily_run_record_path()
    if not os.path.exists(latest_path):
        payload: dict[str, Any] = {
            "schema_version": f"{SCHEMA_VERSION}_status",
            "research_mode": RESEARCH_MODE,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "latest_record_path": latest_path,
            "latest_exists": False,
            "target_date": "",
            "run_status": "missing_latest_record",
            "artifact_count": 0,
            "artifact_missing_count": 1,
            "artifact_missing_paths": [latest_path],
            "boundary_ok": False,
            "boundary_violations": ["latest daily-run record is missing"],
            "pending_dates": [],
            "ready_for_scheduler": False,
        }
    else:
        record: dict[str, Any] = load_json_object(latest_path)
        paths: list[str] = sorted(set(collect_paths(record.get("written_paths", {})) + [latest_path]))
        missing_paths: list[str] = [path for path in paths if not os.path.exists(path)]
        violations: list[str] = boundary_violations(record, "latest_run_record", required=True)
        for path in paths:
            if path in missing_paths or not path.endswith(".json"):
                continue
            artifact_payload: dict[str, Any] = load_json_object(path)
            required: bool = status_artifact_boundary_required(artifact_payload)
            violations.extend(boundary_violations(artifact_payload, path, required=required))
        run_status: str = str(record.get("status", ""))
        payload = {
            "schema_version": f"{SCHEMA_VERSION}_status",
            "research_mode": RESEARCH_MODE,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "latest_record_path": latest_path,
            "latest_exists": True,
            "target_date": record.get("target_date", ""),
            "run_status": run_status,
            "artifact_count": len(paths),
            "artifact_missing_count": len(missing_paths),
            "artifact_missing_paths": missing_paths,
            "boundary_ok": not violations,
            "boundary_violations": violations,
            "pending_dates": record.get("pending_dates", []),
            "ready_for_scheduler": run_status == "ok" and not missing_paths and not violations,
        }
    if write:
        paths_to_write: dict[str, str] = status_paths()
        write_json_atomic(paths_to_write["json"], payload)
        write_markdown_atomic(paths_to_write["markdown"], build_status_markdown(payload))
        payload["written_paths"] = paths_to_write
    return payload


def run_build(args: argparse.Namespace) -> dict[str, Any]:
    max_codes: int = int(str(args.max_codes))
    payload: dict[str, Any] = build_payload(str(args.start_date), str(args.end_date), max_codes)
    if args.write:
        stem: str = f"accumulation_low_volume_bearish_backtest_{args.start_date}_{args.end_date}"
        json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
        md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
        write_json_atomic(json_path, payload)
        markdown: str = build_markdown(payload)
        os.makedirs(os.path.dirname(md_path), exist_ok=True)
        with open(md_path, "w", encoding="utf-8") as file_obj:
            file_obj.write(markdown)
            file_obj.write("\n")
        payload["written_paths"] = {"json": json_path, "markdown": md_path}
    return payload


def run_forward(args: argparse.Namespace) -> dict[str, Any]:
    max_codes: int = int(str(args.max_codes))
    payload: dict[str, Any] = build_forward_payload(str(args.date), max_codes)
    if args.write:
        payload["written_paths"] = write_forward_artifacts(payload)
    return payload


def run_truth(args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = build_truth_payload(str(args.signal_date), str(args.date))
    if args.write:
        payload["written_paths"] = write_truth_artifacts(payload)
    return payload


def run_daily_board(args: argparse.Namespace) -> dict[str, Any]:
    max_codes: int = int(str(args.max_codes))
    payload: dict[str, Any] = build_daily_board_payload(str(args.date), max_codes, refresh=True, write_refresh=bool(args.write))
    if args.write:
        target_date: str = str(payload["target_date"])
        stem: str = f"accumulation_low_volume_bearish_daily_board_{target_date}"
        json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
        md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
        write_json_atomic(json_path, payload)
        markdown: str = build_daily_board_markdown(payload)
        os.makedirs(os.path.dirname(md_path), exist_ok=True)
        with open(md_path, "w", encoding="utf-8") as file_obj:
            file_obj.write(markdown)
            file_obj.write("\n")
        payload["written_paths"] = {"json": json_path, "markdown": md_path}
    return payload


def run_daily_run(args: argparse.Namespace) -> dict[str, Any]:
    max_codes: int = int(str(args.max_codes))
    target_date: str = str(args.date) if str(args.date) else last_available_trade_date()
    payload: dict[str, Any] = build_daily_board_payload(target_date, max_codes, refresh=True, write_refresh=True)
    stem: str = f"accumulation_low_volume_bearish_daily_board_{target_date}"
    board_json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
    board_md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
    write_json_atomic(board_json_path, payload)
    write_markdown_atomic(board_md_path, build_daily_board_markdown(payload))
    board_paths: dict[str, str] = {"json": board_json_path, "markdown": board_md_path}
    written_paths: dict[str, Any] = {
        "board": board_paths,
        "auto_refresh": payload.get("auto_refresh", {}).get("written", {}),
    }
    record: dict[str, Any] = build_daily_run_record(payload, written_paths)
    record_paths: dict[str, str] = write_daily_run_record(record)
    record["written_paths"]["run_record"] = record_paths
    payload["written_paths"] = written_paths
    payload["run_record"] = record
    return payload


def run_status(args: argparse.Namespace) -> dict[str, Any]:
    return build_status_payload(bool(args.write))


def run_walk_forward(args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = build_walk_forward_payload(str(args.start_date), str(args.end_date))
    if args.write:
        end_date: str = str(payload.get("period", {}).get("end_date", args.end_date))
        paths: dict[str, str] = walk_forward_paths(end_date)
        write_json_atomic(paths["json"], payload)
        write_markdown_atomic(paths["markdown"], build_walk_forward_markdown(payload))
        payload["written_paths"] = paths
    return payload


def main(argv: Sequence[str]) -> int:
    args: argparse.Namespace = parse_args(argv)
    if args.command == "build":
        payload: dict[str, Any] = run_build(args)
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "period": payload["period"],
            "summaries": payload["summaries"],
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "forward":
        payload = run_forward(args)
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "target_date": payload["target_date"],
            "total_candidates": payload["total_candidates"],
            "locked_candidate_count": payload["locked_candidate_count"],
            "small_sample_candidate_count": payload["small_sample_candidate_count"],
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "truth":
        payload = run_truth(args)
        completed_count = 0
        pending_count = 0
        for row in payload.get("truth_rows", []):
            status = row.get("outcome", {}).get("status")
            if status == "completed":
                completed_count += 1
            else:
                pending_count += 1
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "signal_date": payload["signal_date"],
            "as_of_date": payload["as_of_date"],
            "forward_total_candidates": payload["forward_total_candidates"],
            "completed_count": completed_count,
            "pending_count": pending_count,
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "daily-board":
        payload = run_daily_board(args)
        forward = payload.get("forward", {})
        truth_summary = payload.get("truth_summary", {})
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "target_date": payload["target_date"],
            "forward_total_candidates": forward.get("total_candidates", 0),
            "truth_date_count": truth_summary.get("date_count", 0),
            "truth_pending_date_count": truth_summary.get("pending_date_count", 0),
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "daily-run":
        payload = run_daily_run(args)
        record = payload.get("run_record", {})
        print(json.dumps({
            "schema_version": record.get("schema_version"),
            "research_mode": record.get("research_mode"),
            "target_date": record.get("target_date"),
            "status": record.get("status"),
            "forward_total_candidates": record.get("forward_total_candidates", 0),
            "truth_pending_date_count": record.get("truth_pending_date_count", 0),
            "written_paths": record.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "status":
        payload = run_status(args)
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "latest_exists": payload["latest_exists"],
            "target_date": payload["target_date"],
            "run_status": payload["run_status"],
            "artifact_count": payload["artifact_count"],
            "artifact_missing_count": payload["artifact_missing_count"],
            "boundary_ok": payload["boundary_ok"],
            "pending_dates": payload["pending_dates"],
            "ready_for_scheduler": payload["ready_for_scheduler"],
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "walk-forward":
        payload = run_walk_forward(args)
        all_summary = payload.get("summaries", {}).get("all_candidates", {})
        print(json.dumps({
            "schema_version": payload["schema_version"],
            "research_mode": payload["research_mode"],
            "period": payload["period"],
            "candidate_count": all_summary.get("candidate_count", 0),
            "completed_count": all_summary.get("completed_count", 0),
            "pending_count": all_summary.get("pending_count", 0),
            "t5": all_summary.get("t5", {}),
            "variant_count": len(payload.get("summaries", {}).get("by_variant", {})),
            "written_paths": payload.get("written_paths", {}),
        }, ensure_ascii=False, indent=2))
        return 0
    raise ValueError(f"unsupported command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main(os.sys.argv[1:]))
