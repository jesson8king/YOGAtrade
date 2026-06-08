#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strict V1.0 shadow backtest for the accumulation pullback breakout study."""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime
from typing import Any, Sequence

import numpy as np
import pandas as pd

from yoga_accumulation_low_volume_bearish_backtest import (
    BASIC_CACHE_PATH,
    RESEARCH_MODE,
    RESEARCH_PATH,
    available_trade_dates,
    finite_float,
    load_daily_history,
    markdown_table,
    pct_change,
    write_json_atomic,
    write_markdown_atomic,
)


SCHEMA_VERSION: str = "accumulation_strict_v1_shadow"
ROUND_TRIP_COST_PCT: float = 0.5


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run strict V1.0 accumulation pullback breakout shadow backtest.")
    parser.add_argument("--start-date", required=False, default="20251024")
    parser.add_argument("--end-date", required=False, default="20260605")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--max-codes", required=False, default="0")
    return parser.parse_args(list(argv))


def board_limit_pct(ts_code: str) -> float:
    symbol: str = ts_code.split(".", 1)[0]
    if symbol.startswith(("300", "301", "688", "689")):
        return 20.0
    if symbol.startswith(("430", "830", "831", "832", "833", "834", "835", "836", "837", "838", "839", "870", "871", "872", "873", "920")):
        return 30.0
    return 10.0


def load_industry_map() -> dict[str, str]:
    if not os.path.exists(BASIC_CACHE_PATH):
        return {}
    frame: pd.DataFrame = pd.read_csv(BASIC_CACHE_PATH)
    if "ts_code" not in frame.columns or "industry" not in frame.columns:
        return {}
    result: dict[str, str] = {}
    for row in frame.to_dict("records"):
        code: str = str(row.get("ts_code", "")).strip().upper()
        industry: str = str(row.get("industry", "")).strip()
        if code and industry and industry.lower() != "nan":
            result[code] = industry
    return result


def attach_industry(history: pd.DataFrame) -> pd.DataFrame:
    enriched: pd.DataFrame = history.copy()
    industry_map: dict[str, str] = load_industry_map()
    enriched["industry"] = enriched["ts_code"].map(industry_map).fillna("")
    return enriched


def add_strict_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    enriched: pd.DataFrame = frame.copy().sort_values("trade_date").reset_index(drop=True)
    for window in [5, 20, 60]:
        enriched[f"ma{window}"] = enriched["close"].rolling(window).mean()
    enriched["ma60_lag10"] = enriched["ma60"].shift(10)
    enriched["vol_ma5_prev"] = enriched["vol"].shift(1).rolling(5).mean()
    enriched["vol_ma20_prev"] = enriched["vol"].shift(1).rolling(20).mean()
    enriched["amount_ma20_prev"] = enriched["amount"].shift(1).rolling(20).mean()
    enriched["prior_high_20"] = enriched["high"].shift(1).rolling(20).max()
    enriched["return_20"] = enriched["close"] / enriched["close"].shift(20) - 1.0
    enriched["return_60"] = enriched["close"] / enriched["close"].shift(60) - 1.0
    enriched["volatility_20"] = enriched["pct_chg"].shift(1).rolling(20).std()
    day_range: pd.Series = (enriched["high"] - enriched["low"]).replace(0, pd.NA)
    enriched["clv"] = (enriched["close"] - enriched["low"]) / day_range
    enriched["upper_shadow_pct"] = enriched["high"] / enriched[["open", "close"]].max(axis=1) - 1.0
    enriched["board_limit_pct"] = board_limit_pct(str(enriched.iloc[0]["ts_code"])) if not enriched.empty else 10.0
    enriched["daily_return_pct"] = enriched["pct_chg"]
    enriched["limit_like_threshold_pct"] = enriched["board_limit_pct"] * 0.85
    enriched["volume_ratio_20_prev"] = enriched["vol"] / enriched["vol_ma20_prev"]
    return enriched


def enough_liquidity(row: pd.Series) -> bool:
    amount_ma20: float = finite_float(row.get("amount_ma20_prev"), math.nan)
    return math.isfinite(amount_ma20) and amount_ma20 >= 30000.0


def is_probe_day(row: pd.Series) -> bool:
    close_price: float = finite_float(row.get("close"), math.nan)
    high_price: float = finite_float(row.get("high"), math.nan)
    pre_close: float = finite_float(row.get("pre_close"), math.nan)
    ma60: float = finite_float(row.get("ma60"), math.nan)
    ma60_lag10: float = finite_float(row.get("ma60_lag10"), math.nan)
    prior_high_20: float = finite_float(row.get("prior_high_20"), math.nan)
    vol_ratio: float = finite_float(row.get("volume_ratio_20_prev"), math.nan)
    upper_shadow: float = finite_float(row.get("upper_shadow_pct"), 0.0)
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    limit_threshold: float = finite_float(row.get("limit_like_threshold_pct"), math.nan)
    if not all(math.isfinite(item) for item in [close_price, high_price, pre_close, ma60, ma60_lag10, prior_high_20]):
        return False
    return (
        enough_liquidity(row)
        and close_price > ma60
        and ma60 >= ma60_lag10 * 0.995
        and high_price >= prior_high_20 * 1.005
        and pct_change(pre_close, high_price) >= 4.0
        and math.isfinite(vol_ratio)
        and vol_ratio >= 1.5
        and (upper_shadow >= 0.02 or close_price <= high_price * 0.975)
        and math.isfinite(limit_threshold)
        and pct_chg_value < limit_threshold
    )


def support_ok(row: pd.Series) -> tuple[bool, str]:
    low_price: float = finite_float(row.get("low"), math.nan)
    close_price: float = finite_float(row.get("close"), math.nan)
    for support_name in ["ma20", "ma60"]:
        support: float = finite_float(row.get(support_name), math.nan)
        if math.isfinite(support) and low_price <= support * 1.03 and close_price >= support * 0.99:
            return True, support_name
    return False, ""


def is_a_day(row: pd.Series, probe_row: pd.Series, between_low: float) -> tuple[bool, dict[str, Any]]:
    close_price: float = finite_float(row.get("close"), math.nan)
    open_price: float = finite_float(row.get("open"), math.nan)
    pre_close: float = finite_float(row.get("pre_close"), math.nan)
    ma60: float = finite_float(row.get("ma60"), math.nan)
    ma60_lag10: float = finite_float(row.get("ma60_lag10"), math.nan)
    vol: float = finite_float(row.get("vol"), math.nan)
    vol_ma5: float = finite_float(row.get("vol_ma5_prev"), math.nan)
    probe_vol: float = finite_float(probe_row.get("vol"), math.nan)
    probe_high: float = finite_float(probe_row.get("high"), math.nan)
    support_pass, support_name = support_ok(row)
    if not all(math.isfinite(item) for item in [close_price, open_price, pre_close, ma60, ma60_lag10, vol, vol_ma5, probe_vol, probe_high]):
        return False, {}
    drawdown_ok: bool = between_low >= probe_high * 0.78
    conditions: dict[str, bool] = {
        "bearish_weak_k": close_price < open_price and pct_change(pre_close, close_price) >= -7.0,
        "low_volume": vol / vol_ma5 <= 0.85 and vol / probe_vol <= 0.65,
        "support_ok": support_pass,
        "trend_intact": close_price >= ma60 * 0.99 and ma60 >= ma60_lag10 * 0.995,
        "drawdown_not_too_deep": drawdown_ok,
    }
    return all(conditions.values()), {
        "support_name": support_name,
        "volume_ratio_a_5": round(vol / vol_ma5, 3),
        "volume_ratio_a_vs_p": round(vol / probe_vol, 3),
        "drawdown_from_p_high_pct": round(pct_change(probe_high, between_low), 3),
        "conditions": conditions,
    }


def b_variant(row: pd.Series, probe_high: float) -> str:
    close_price: float = finite_float(row.get("close"), math.nan)
    open_price: float = finite_float(row.get("open"), math.nan)
    prior_high_20: float = finite_float(row.get("prior_high_20"), math.nan)
    vol_ratio: float = finite_float(row.get("volume_ratio_20_prev"), math.nan)
    clv: float = finite_float(row.get("clv"), math.nan)
    ma20: float = finite_float(row.get("ma20"), math.nan)
    ma60: float = finite_float(row.get("ma60"), math.nan)
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    threshold: float = finite_float(row.get("limit_like_threshold_pct"), math.nan)
    if not all(math.isfinite(item) for item in [close_price, prior_high_20, vol_ratio, clv, ma20, ma60, pct_chg_value, threshold]):
        return ""
    common: bool = (
        close_price >= probe_high * 1.003
        and close_price >= prior_high_20 * 1.003
        and vol_ratio >= 1.2
        and clv >= 0.65
        and close_price > ma20
        and close_price > ma60
        and enough_liquidity(row)
    )
    if not common:
        return ""
    if pct_chg_value >= threshold:
        return "limit_like_breakout"
    if close_price < open_price:
        return ""
    if 1.2 <= vol_ratio <= 2.8 and 2.0 < pct_chg_value < threshold:
        return "moderate_volume_breakout"
    return ""


def plain_variant(row: pd.Series) -> str:
    close_price: float = finite_float(row.get("close"), math.nan)
    open_price: float = finite_float(row.get("open"), math.nan)
    prior_high_20: float = finite_float(row.get("prior_high_20"), math.nan)
    vol_ratio: float = finite_float(row.get("volume_ratio_20_prev"), math.nan)
    clv: float = finite_float(row.get("clv"), math.nan)
    ma20: float = finite_float(row.get("ma20"), math.nan)
    ma60: float = finite_float(row.get("ma60"), math.nan)
    pct_chg_value: float = finite_float(row.get("pct_chg"), math.nan)
    threshold: float = finite_float(row.get("limit_like_threshold_pct"), math.nan)
    if not all(math.isfinite(item) for item in [close_price, prior_high_20, vol_ratio, clv, ma20, ma60, pct_chg_value, threshold]):
        return ""
    common: bool = (
        close_price >= prior_high_20 * 1.003
        and vol_ratio >= 1.2
        and clv >= 0.65
        and close_price > ma20
        and close_price > ma60
        and enough_liquidity(row)
    )
    if not common:
        return ""
    if pct_chg_value >= threshold:
        return "plain_limit_like"
    if close_price > open_price and 1.2 <= vol_ratio <= 2.8 and 2.0 < pct_chg_value < threshold:
        return "plain_moderate_volume"
    return ""


def outcome_from_close(rows: pd.DataFrame, event_index: int) -> dict[str, Any]:
    event_close: float = finite_float(rows.iloc[event_index].get("close"), math.nan)
    if not math.isfinite(event_close) or event_close <= 0:
        return {}
    result: dict[str, Any] = {"event_close": round(event_close, 3)}
    for horizon in [1, 3, 5, 10]:
        target_index: int = event_index + horizon
        if target_index >= len(rows):
            continue
        close_value: float = finite_float(rows.iloc[target_index].get("close"), math.nan)
        if not math.isfinite(close_value):
            continue
        raw_return: float = pct_change(event_close, close_value)
        result[f"raw_return_t{horizon}_pct"] = round(raw_return, 3)
        result[f"net_return_t{horizon}_pct"] = round(raw_return - ROUND_TRIP_COST_PCT, 3)
        result[f"exit_t{horizon}_date"] = str(rows.iloc[target_index].get("trade_date"))
    result["fail_t5"] = finite_float(result.get("net_return_t5_pct"), math.nan) <= -3.0
    result["fail_t10"] = finite_float(result.get("net_return_t10_pct"), math.nan) <= -5.0
    return result


def build_event_record(
    rows: pd.DataFrame,
    event_type: str,
    event_index: int,
    p_index: int | None,
    a_index: int | None,
    a_details: dict[str, Any],
) -> dict[str, Any]:
    row: pd.Series = rows.iloc[event_index]
    p_row: pd.Series | None = rows.iloc[p_index] if p_index is not None else None
    a_row: pd.Series | None = rows.iloc[a_index] if a_index is not None else None
    prior_high: float = finite_float(row.get("prior_high_20"), math.nan)
    close_price: float = finite_float(row.get("close"), math.nan)
    return {
        "ts_code": str(row.get("ts_code")),
        "name": str(row.get("name", "")),
        "industry": str(row.get("industry", "")),
        "board_limit_pct": finite_float(row.get("board_limit_pct"), 10.0),
        "event_type": event_type,
        "p_date": str(p_row.get("trade_date")) if p_row is not None else "",
        "a_date": str(a_row.get("trade_date")) if a_row is not None else "",
        "b_date": str(row.get("trade_date")),
        "p_high": round(finite_float(p_row.get("high"), math.nan), 3) if p_row is not None else None,
        "a_close": round(finite_float(a_row.get("close"), math.nan), 3) if a_row is not None else None,
        "b_close": round(close_price, 3),
        "support_name": a_details.get("support_name", ""),
        "volume_ratio_p": round(finite_float(p_row.get("volume_ratio_20_prev"), math.nan), 3) if p_row is not None else None,
        "volume_ratio_a_5": a_details.get("volume_ratio_a_5"),
        "volume_ratio_a_vs_p": a_details.get("volume_ratio_a_vs_p"),
        "volume_ratio_b": round(finite_float(row.get("volume_ratio_20_prev"), math.nan), 3),
        "breakout_strength_pct": round(pct_change(prior_high, close_price), 3) if math.isfinite(prior_high) else None,
        "daily_return_b_pct": round(finite_float(row.get("pct_chg"), math.nan), 3),
        "clv_b": round(finite_float(row.get("clv"), math.nan), 3),
        "circ_mv": round(finite_float(row.get("circ_mv"), math.nan), 3),
        "avg_amount_20": round(finite_float(row.get("amount_ma20_prev"), math.nan), 3),
        "return_20": round(finite_float(row.get("return_20"), math.nan) * 100.0, 3),
        "return_60": round(finite_float(row.get("return_60"), math.nan) * 100.0, 3),
        "volatility_20": round(finite_float(row.get("volatility_20"), math.nan), 3),
        "outcome": outcome_from_close(rows, event_index),
    }


def detect_code_events(code_frame: pd.DataFrame) -> tuple[list[dict[str, Any]], set[str]]:
    rows: pd.DataFrame = add_strict_indicators(code_frame)
    if len(rows) < 130:
        return [], set()
    ab_events: list[dict[str, Any]] = []
    a_context_b_dates: set[str] = set()
    used_b_dates: set[str] = set()
    cooldown_until: int = -1
    for p_index in range(70, len(rows) - 11):
        if p_index <= cooldown_until:
            continue
        p_row: pd.Series = rows.iloc[p_index]
        if not is_probe_day(p_row):
            continue
        a_index: int | None = None
        a_details: dict[str, Any] = {}
        for candidate_a_index in range(p_index + 3, min(p_index + 16, len(rows) - 11)):
            between_low: float = finite_float(rows.iloc[p_index + 1 : candidate_a_index + 1]["low"].min(), math.nan)
            ok, details = is_a_day(rows.iloc[candidate_a_index], p_row, between_low)
            if ok:
                a_index = candidate_a_index
                a_details = details
                break
        if a_index is None:
            continue
        for b_index in range(a_index + 1, min(a_index + 11, len(rows) - 10)):
            b_date: str = str(rows.iloc[b_index].get("trade_date"))
            a_context_b_dates.add(b_date)
            variant: str = b_variant(rows.iloc[b_index], finite_float(p_row.get("high"), math.nan))
            if not variant or b_date in used_b_dates:
                continue
            ab_events.append(build_event_record(rows, variant, b_index, p_index, a_index, a_details))
            used_b_dates.add(b_date)
            cooldown_until = b_index + 20
            break
    return ab_events, a_context_b_dates


def detect_a_context_dates(code_frame: pd.DataFrame) -> set[str]:
    rows: pd.DataFrame = add_strict_indicators(code_frame)
    if len(rows) < 130:
        return set()
    context_dates: set[str] = set()
    for p_index in range(70, len(rows) - 11):
        p_row: pd.Series = rows.iloc[p_index]
        if not is_probe_day(p_row):
            continue
        a_index: int | None = None
        for candidate_a_index in range(p_index + 3, min(p_index + 16, len(rows) - 11)):
            between_low: float = finite_float(rows.iloc[p_index + 1 : candidate_a_index + 1]["low"].min(), math.nan)
            ok, _ = is_a_day(rows.iloc[candidate_a_index], p_row, between_low)
            if ok:
                a_index = candidate_a_index
                break
        if a_index is None:
            continue
        for b_index in range(a_index + 1, min(a_index + 11, len(rows))):
            context_dates.add(str(rows.iloc[b_index].get("trade_date")))
    return context_dates


def detect_plain_events(code_frame: pd.DataFrame, a_context_dates: set[str]) -> list[dict[str, Any]]:
    rows: pd.DataFrame = add_strict_indicators(code_frame)
    if len(rows) < 130:
        return []
    records: list[dict[str, Any]] = []
    cooldown_until: int = -1
    for index in range(70, len(rows) - 10):
        if index <= cooldown_until:
            continue
        event_date: str = str(rows.iloc[index].get("trade_date"))
        if event_date in a_context_dates:
            continue
        variant: str = plain_variant(rows.iloc[index])
        if not variant:
            continue
        records.append(build_event_record(rows, variant, index, None, None, {}))
        cooldown_until = index + 20
    return records


def build_events(history: pd.DataFrame, max_codes: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    groups: list[tuple[str, pd.DataFrame]] = list(history.groupby("ts_code", sort=True))
    if max_codes > 0:
        groups = groups[:max_codes]
    for _, code_frame in groups:
        independent_context_dates: set[str] = detect_a_context_dates(code_frame)
        ab_records, _ = detect_code_events(code_frame)
        plain_records = detect_plain_events(code_frame, independent_context_dates)
        records.extend(ab_records)
        records.extend(plain_records)
    return records


def event_values(records: list[dict[str, Any]], event_type: str, horizon: int) -> list[float]:
    values: list[float] = []
    for record in records:
        if record.get("event_type") != event_type:
            continue
        value: float = finite_float(record.get("outcome", {}).get(f"net_return_t{horizon}_pct"), math.nan)
        if math.isfinite(value):
            values.append(value)
    return values


def trimmed_mean(values: list[float], top_pct: float) -> float | None:
    if not values:
        return None
    sorted_values: list[float] = sorted(values)
    trim_count: int = int(len(sorted_values) * top_pct)
    kept: list[float] = sorted_values[:-trim_count] if trim_count > 0 else sorted_values
    if not kept:
        return None
    return round(float(pd.Series(kept).mean()), 3)


def top_contribution(values: list[float], top_pct: float) -> float | None:
    positives: list[float] = [value for value in values if value > 0]
    if not positives:
        return None
    sorted_values: list[float] = sorted(positives, reverse=True)
    top_count: int = max(1, int(len(sorted_values) * top_pct))
    total: float = float(sum(sorted_values))
    return round(float(sum(sorted_values[:top_count]) / total * 100.0), 3) if total > 0 else None


def summarize_event_type(records: list[dict[str, Any]], event_type: str) -> dict[str, Any]:
    typed: list[dict[str, Any]] = [record for record in records if record.get("event_type") == event_type]
    summary: dict[str, Any] = {
        "count": len(typed),
        "unique_stock_count": len({record.get("ts_code") for record in typed}),
        "unique_industry_count": len({record.get("industry") for record in typed if record.get("industry")}),
        "month_count": len({str(record.get("b_date", ""))[:6] for record in typed if record.get("b_date")}),
    }
    for horizon in [1, 3, 5, 10]:
        values: list[float] = event_values(records, event_type, horizon)
        if not values:
            summary[f"t{horizon}"] = {"valid_count": 0}
            continue
        series: pd.Series = pd.Series(values)
        summary[f"t{horizon}"] = {
            "valid_count": len(values),
            "mean_net_ret_pct": round(float(series.mean()), 3),
            "median_net_ret_pct": round(float(series.median()), 3),
            "win_rate_pct": round(float((series > 0).mean() * 100.0), 3),
            "trimmed_mean_without_top_5pct": trimmed_mean(values, 0.05),
            "top_5pct_contribution_pct": top_contribution(values, 0.05),
        }
    t5_values: list[float] = event_values(records, event_type, 5)
    t10_values: list[float] = event_values(records, event_type, 10)
    summary["fail_rate_t5_pct"] = round(float((pd.Series(t5_values) <= -3.0).mean() * 100.0), 3) if t5_values else None
    summary["fail_rate_t10_pct"] = round(float((pd.Series(t10_values) <= -5.0).mean() * 100.0), 3) if t10_values else None
    return summary


def delta(left: dict[str, Any], right: dict[str, Any], horizon: int, key: str) -> float | None:
    left_value: float = finite_float(left.get(f"t{horizon}", {}).get(key), math.nan)
    right_value: float = finite_float(right.get(f"t{horizon}", {}).get(key), math.nan)
    if not math.isfinite(left_value) or not math.isfinite(right_value):
        return None
    return round(left_value - right_value, 3)


def compare_pairs(summaries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    pairs: dict[str, str] = {
        "limit_like_breakout": "plain_limit_like",
        "moderate_volume_breakout": "plain_moderate_volume",
    }
    result: dict[str, Any] = {}
    for variant, baseline in pairs.items():
        left: dict[str, Any] = summaries.get(variant, {})
        right: dict[str, Any] = summaries.get(baseline, {})
        result[variant] = {
            "baseline": baseline,
            "count": left.get("count", 0),
            "baseline_count": right.get("count", 0),
            "t3_mean_delta_pct": delta(left, right, 3, "mean_net_ret_pct"),
            "t5_mean_delta_pct": delta(left, right, 5, "mean_net_ret_pct"),
            "t10_mean_delta_pct": delta(left, right, 10, "mean_net_ret_pct"),
            "t5_median_delta_pct": delta(left, right, 5, "median_net_ret_pct"),
            "t5_win_rate_delta_pct_points": delta(left, right, 5, "win_rate_pct"),
            "t5_fail_rate_delta_pct_points": (
                round(
                    finite_float(left.get("fail_rate_t5_pct"), math.nan)
                    - finite_float(right.get("fail_rate_t5_pct"), math.nan),
                    3,
                )
                if left.get("fail_rate_t5_pct") is not None and right.get("fail_rate_t5_pct") is not None
                else None
            ),
            "t5_trimmed_mean_delta_pct": delta(left, right, 5, "trimmed_mean_without_top_5pct"),
        }
    return result


def event_week_index(trade_date: str) -> int:
    dates: list[str] = available_trade_dates()
    if trade_date not in dates:
        return -1
    return dates.index(trade_date) // 5


def matching_distance(event: dict[str, Any], control: dict[str, Any]) -> float:
    keys: list[str] = [
        "return_20",
        "return_60",
        "volatility_20",
        "volume_ratio_b",
        "breakout_strength_pct",
        "daily_return_b_pct",
        "clv_b",
    ]
    distance: float = 0.0
    for key in keys:
        left: float = finite_float(event.get(key), math.nan)
        right: float = finite_float(control.get(key), math.nan)
        if math.isfinite(left) and math.isfinite(right):
            distance += abs(left - right)
    left_amount: float = finite_float(event.get("avg_amount_20"), math.nan)
    right_amount: float = finite_float(control.get("avg_amount_20"), math.nan)
    if math.isfinite(left_amount) and math.isfinite(right_amount) and left_amount > 0 and right_amount > 0:
        distance += abs(math.log(left_amount) - math.log(right_amount)) * 10.0
    left_mv: float = finite_float(event.get("circ_mv"), math.nan)
    right_mv: float = finite_float(control.get("circ_mv"), math.nan)
    if math.isfinite(left_mv) and math.isfinite(right_mv) and left_mv > 0 and right_mv > 0:
        distance += abs(math.log(left_mv) - math.log(right_mv)) * 10.0
    return distance


def candidate_controls(event: dict[str, Any], controls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    event_date: str = str(event.get("b_date", ""))
    event_month: str = event_date[:6]
    event_week: int = event_week_index(event_date)
    exact: list[dict[str, Any]] = []
    month_same_industry: list[dict[str, Any]] = []
    month_any_industry: list[dict[str, Any]] = []
    for control in controls:
        if finite_float(control.get("board_limit_pct"), math.nan) != finite_float(event.get("board_limit_pct"), math.nan):
            continue
        control_date: str = str(control.get("b_date", ""))
        control_week: int = event_week_index(control_date)
        same_industry: bool = str(control.get("industry", "")) == str(event.get("industry", ""))
        if same_industry and event_week >= 0 and control_week >= 0 and abs(control_week - event_week) <= 1:
            exact.append(control)
        elif same_industry and control_date[:6] == event_month:
            month_same_industry.append(control)
        elif control_date[:6] == event_month:
            month_any_industry.append(control)
    selected_pool: list[dict[str, Any]] = exact
    if len(selected_pool) < 3:
        selected_pool = exact + month_same_industry
    if len(selected_pool) < 3:
        selected_pool = exact + month_same_industry + month_any_industry
    ranked: list[tuple[float, dict[str, Any]]] = [
        (matching_distance(event, control), control)
        for control in selected_pool
        if control.get("ts_code") != event.get("ts_code")
    ]
    ranked.sort(key=lambda item: item[0])
    return [item[1] for item in ranked[:10]]


def matched_moderate_results(events: list[dict[str, Any]]) -> dict[str, Any]:
    treated: list[dict[str, Any]] = [event for event in events if event.get("event_type") == "moderate_volume_breakout"]
    controls: list[dict[str, Any]] = [event for event in events if event.get("event_type") == "plain_moderate_volume"]
    rows: list[dict[str, Any]] = []
    deltas_t5: list[float] = []
    matched_control_values_t5: list[float] = []
    for event in treated:
        matches: list[dict[str, Any]] = candidate_controls(event, controls)
        control_t5: list[float] = [
            finite_float(control.get("outcome", {}).get("net_return_t5_pct"), math.nan)
            for control in matches
        ]
        control_t5 = [value for value in control_t5 if math.isfinite(value)]
        event_t5: float = finite_float(event.get("outcome", {}).get("net_return_t5_pct"), math.nan)
        matched_mean_t5: float | None = round(float(pd.Series(control_t5).mean()), 3) if control_t5 else None
        delta_t5: float | None = round(event_t5 - matched_mean_t5, 3) if matched_mean_t5 is not None and math.isfinite(event_t5) else None
        if delta_t5 is not None:
            deltas_t5.append(delta_t5)
        matched_control_values_t5.extend(control_t5)
        rows.append(
            {
                "ts_code": event.get("ts_code"),
                "b_date": event.get("b_date"),
                "industry": event.get("industry"),
                "matched_control_count": len(matches),
                "event_net_t5_pct": event_t5 if math.isfinite(event_t5) else None,
                "matched_mean_t5_pct": matched_mean_t5,
                "event_minus_matched_t5_pct": delta_t5,
            }
        )
    delta_series: pd.Series = pd.Series(deltas_t5)
    control_series: pd.Series = pd.Series(matched_control_values_t5)
    return {
        "treated_count": len(treated),
        "matched_event_count": sum(1 for row in rows if int(row["matched_control_count"]) >= 3),
        "matched_event_rate_pct": round(
            sum(1 for row in rows if int(row["matched_control_count"]) >= 3) / len(treated) * 100.0,
            3,
        )
        if treated
        else 0.0,
        "matched_delta_t5_mean_pct": round(float(delta_series.mean()), 3) if not delta_series.empty else None,
        "matched_delta_t5_median_pct": round(float(delta_series.median()), 3) if not delta_series.empty else None,
        "matched_delta_t5_win_rate_pct": round(float((delta_series > 0).mean() * 100.0), 3) if not delta_series.empty else None,
        "matched_control_t5_fail_rate_pct": round(float((control_series <= -3.0).mean() * 100.0), 3)
        if not control_series.empty
        else None,
        "treated_t5_fail_rate_pct": round(
            float(
                (
                    pd.Series(
                        [
                            finite_float(event.get("outcome", {}).get("net_return_t5_pct"), math.nan)
                            for event in treated
                        ]
                    ).dropna()
                    <= -3.0
                ).mean()
                * 100.0
            ),
            3,
        )
        if treated
        else None,
        "rows": rows,
    }


def moderate_regression_ablation(events: list[dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for event in events:
        event_type: str = str(event.get("event_type", ""))
        if event_type not in {"moderate_volume_breakout", "plain_moderate_volume"}:
            continue
        y_value: float = finite_float(event.get("outcome", {}).get("net_return_t5_pct"), math.nan)
        if not math.isfinite(y_value):
            continue
        rows.append(
            {
                "y": y_value,
                "a_context": 1.0 if event_type == "moderate_volume_breakout" else 0.0,
                "log_circ_mv": math.log(max(finite_float(event.get("circ_mv"), 1.0), 1.0)),
                "log_avg_amount_20": math.log(max(finite_float(event.get("avg_amount_20"), 1.0), 1.0)),
                "return_20": finite_float(event.get("return_20"), 0.0),
                "return_60": finite_float(event.get("return_60"), 0.0),
                "volatility_20": finite_float(event.get("volatility_20"), 0.0),
                "volume_ratio_b": finite_float(event.get("volume_ratio_b"), 0.0),
                "breakout_strength_pct": finite_float(event.get("breakout_strength_pct"), 0.0),
                "daily_return_b_pct": finite_float(event.get("daily_return_b_pct"), 0.0),
                "clv_b": finite_float(event.get("clv_b"), 0.0),
            }
        )
    if len(rows) < 30:
        return {"status": "insufficient_rows", "row_count": len(rows)}
    frame: pd.DataFrame = pd.DataFrame(rows)
    columns: list[str] = [
        "a_context",
        "log_circ_mv",
        "log_avg_amount_20",
        "return_20",
        "return_60",
        "volatility_20",
        "volume_ratio_b",
        "breakout_strength_pct",
        "daily_return_b_pct",
        "clv_b",
    ]
    x_matrix: np.ndarray = np.column_stack([np.ones(len(frame)), frame[columns].to_numpy(dtype=float)])
    y_vector: np.ndarray = frame["y"].to_numpy(dtype=float)
    beta: np.ndarray = np.linalg.lstsq(x_matrix, y_vector, rcond=None)[0]
    return {
        "status": "ok",
        "row_count": len(frame),
        "a_context_coefficient_pct": round(float(beta[1]), 3),
        "feature_order": ["intercept"] + columns,
        "coefficients": [round(float(value), 6) for value in beta.tolist()],
        "note": "OLS without industry/week fixed effects; use direction and size only, not p-value.",
    }


def build_payload(start_date: str, end_date: str, max_codes: int) -> dict[str, Any]:
    history: pd.DataFrame = attach_industry(load_daily_history(start_date, end_date))
    events: list[dict[str, Any]] = build_events(history, max_codes)
    event_types: list[str] = [
        "limit_like_breakout",
        "moderate_volume_breakout",
        "plain_limit_like",
        "plain_moderate_volume",
    ]
    summaries: dict[str, dict[str, Any]] = {
        event_type: summarize_event_type(events, event_type)
        for event_type in event_types
    }
    matched: dict[str, Any] = matched_moderate_results(events)
    regression: dict[str, Any] = moderate_regression_ablation(events)
    return {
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
        "strict_v1_rule_notes": {
            "a_segment_role": "context_filter_only_not_trigger",
            "event_return_basis": "B close to future close, net subtracts 50bps",
            "liquidity_gate": "prior 20-day avg amount >= 30000 thousand yuan",
            "cooldown": "20 trading days after each emitted event per stock",
            "matched_sample": "not implemented in this first mechanical strict run",
            "regression_ablation": "simple OLS for moderate only; no fixed effects",
        },
        "summaries": summaries,
        "pair_comparison": compare_pairs(summaries),
        "matched_moderate": matched,
        "moderate_regression_ablation": regression,
        "events": events,
        "boundary": {
            "production_connected": False,
            "push_connected": False,
            "broker_connected": False,
            "trade_instruction": False,
        },
    }


def fmt(summary: dict[str, Any], horizon: int, key: str) -> str:
    value: Any = summary.get(f"t{horizon}", {}).get(key)
    return "N/A" if value is None else str(value)


def build_markdown(payload: dict[str, Any]) -> str:
    summary_rows: list[list[str]] = []
    for event_type, summary in payload["summaries"].items():
        summary_rows.append(
            [
                event_type,
                str(summary.get("count")),
                str(summary.get("unique_stock_count")),
                str(summary.get("unique_industry_count")),
                str(summary.get("month_count")),
                fmt(summary, 3, "mean_net_ret_pct"),
                fmt(summary, 5, "mean_net_ret_pct"),
                fmt(summary, 5, "median_net_ret_pct"),
                fmt(summary, 5, "win_rate_pct"),
                str(summary.get("fail_rate_t5_pct")),
            ]
        )
    comparison_rows: list[list[str]] = []
    for variant, item in payload["pair_comparison"].items():
        comparison_rows.append(
            [
                variant,
                str(item.get("baseline")),
                str(item.get("count")),
                str(item.get("baseline_count")),
                str(item.get("t3_mean_delta_pct")),
                str(item.get("t5_mean_delta_pct")),
                str(item.get("t10_mean_delta_pct")),
                str(item.get("t5_median_delta_pct")),
                str(item.get("t5_win_rate_delta_pct_points")),
                str(item.get("t5_trimmed_mean_delta_pct")),
            ]
        )
    matched: dict[str, Any] = payload.get("matched_moderate", {})
    regression: dict[str, Any] = payload.get("moderate_regression_ablation", {})
    lines: list[str] = [
        "# 吸筹缩量阴 Strict V1.0 回测",
        "",
        f"- schema: `{payload['schema_version']}`",
        f"- mode: `{payload['research_mode']}`",
        f"- period: `{payload['period']['start_date']}` to `{payload['period']['end_date']}`",
        f"- generated_at: `{payload['generated_at']}`",
        "",
        "## 规则说明",
        "",
        "- A 段只做背景，不做触发。",
        "- B 日才输出事件，收益从 B 日收盘到未来 T1/T3/T5/T10 收盘，统一扣 50bps。",
        "- no-A baseline 使用独立 A-context 日历排除，不依赖成功 AB 事件。",
        "- matched sample 和简化 OLS 仅对 `moderate_volume_breakout` 执行。",
        "",
        "## 汇总",
        "",
        markdown_table(
            ["type", "n", "stocks", "industries", "months", "T3 net avg", "T5 net avg", "T5 median", "T5 win%", "T5 fail%"],
            summary_rows,
        ),
        "",
        "## 同类型对照",
        "",
        markdown_table(
            ["variant", "baseline", "n", "base n", "T3 delta", "T5 delta", "T10 delta", "T5 median delta", "T5 win delta", "T5 trimmed delta"],
            comparison_rows,
        ),
        "",
        "## Moderate Matched Sample",
        "",
        markdown_table(
            ["treated", "matched events", "matched rate%", "T5 delta mean", "T5 delta median", "T5 delta win%", "treated fail%", "control fail%"],
            [
                [
                    str(matched.get("treated_count")),
                    str(matched.get("matched_event_count")),
                    str(matched.get("matched_event_rate_pct")),
                    str(matched.get("matched_delta_t5_mean_pct")),
                    str(matched.get("matched_delta_t5_median_pct")),
                    str(matched.get("matched_delta_t5_win_rate_pct")),
                    str(matched.get("treated_t5_fail_rate_pct")),
                    str(matched.get("matched_control_t5_fail_rate_pct")),
                ]
            ],
        ),
        "",
        "## Moderate 回归消融",
        "",
        f"- status: `{regression.get('status')}`",
        f"- rows: `{regression.get('row_count')}`",
        f"- A_context coefficient T5 pct: `{regression.get('a_context_coefficient_pct')}`",
        f"- note: `{regression.get('note', '')}`",
        "",
        "## 边界",
        "",
        "本报告仅用于只读事件研究，不接入生产、推送、券商或 BUY/SELL 决策。",
        "",
    ]
    return "\n".join(lines)


def write_artifacts(payload: dict[str, Any]) -> dict[str, str]:
    stem: str = f"accumulation_strict_v1_backtest_{payload['period']['start_date']}_{payload['period']['end_date']}"
    json_path: str = os.path.join(RESEARCH_PATH, f"{stem}.json")
    md_path: str = os.path.join(RESEARCH_PATH, f"{stem}.md")
    csv_path: str = os.path.join(RESEARCH_PATH, f"{stem}_events.csv")
    write_json_atomic(json_path, payload)
    write_markdown_atomic(md_path, build_markdown(payload))
    pd.DataFrame(payload["events"]).to_csv(csv_path, index=False, encoding="utf-8-sig")
    return {"json": json_path, "markdown": md_path, "events_csv": csv_path}


def main(argv: Sequence[str]) -> int:
    args: argparse.Namespace = parse_args(argv)
    payload: dict[str, Any] = build_payload(str(args.start_date), str(args.end_date), int(str(args.max_codes)))
    if args.write:
        payload["written_paths"] = write_artifacts(payload)
    print(json.dumps({
        "schema_version": payload["schema_version"],
        "research_mode": payload["research_mode"],
        "period": payload["period"],
        "summaries": payload["summaries"],
        "pair_comparison": payload["pair_comparison"],
        "written_paths": payload.get("written_paths", {}),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(os.sys.argv[1:]))
