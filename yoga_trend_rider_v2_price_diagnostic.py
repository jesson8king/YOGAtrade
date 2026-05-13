#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trend_rider_v2 price-only feasibility diagnostic.

This script intentionally ignores concept_cache and sector_rotation. It answers
one narrow question: whether the trend-up price structure has enough clean
T+1/T+5 close-based edge to justify more research.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence

import pandas as pd


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH: str = os.path.join(TRACK_PATH, "daily_cache")
BASIC_CACHE_PATH: str = os.path.join(TRACK_PATH, "sbvb_cache")
SCHEMA_VERSION: str = "trend_rider_v2_price_diagnostic_v1"


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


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


def load_pickle_history(path_pattern: str, label: str) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(path_pattern)):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no {label} cache matched {path_pattern}")
    frame: pd.DataFrame = pd.concat(frames, ignore_index=True)
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def load_daily_history() -> pd.DataFrame:
    return load_pickle_history(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"), "daily")


def load_basic_history() -> pd.DataFrame:
    return load_pickle_history(os.path.join(BASIC_CACHE_PATH, "daily_basic_*.pkl"), "daily_basic")


def build_feature_frame(daily: pd.DataFrame, basic: pd.DataFrame) -> pd.DataFrame:
    work: pd.DataFrame = daily.copy()
    group = work.groupby("ts_code")
    work["ma5"] = group["close"].rolling(window=5, min_periods=5).mean().reset_index(level=0, drop=True)
    work["ma10"] = group["close"].rolling(window=10, min_periods=10).mean().reset_index(level=0, drop=True)
    work["ma20"] = group["close"].rolling(window=20, min_periods=20).mean().reset_index(level=0, drop=True)
    work["ma20_slope"] = (work["ma20"] / group["ma20"].shift(5) - 1.0) * 100.0
    work["return_5d"] = (work["close"] / group["close"].shift(5) - 1.0) * 100.0
    work["return_20d"] = (work["close"] / group["close"].shift(20) - 1.0) * 100.0
    work["high_20d"] = group["high"].rolling(window=20, min_periods=20).max().reset_index(level=0, drop=True)
    work["drawdown_from_20d_high"] = (work["high_20d"] - work["close"]) / work["high_20d"] * 100.0
    work["avg_vol_5"] = group["vol"].rolling(window=5, min_periods=5).mean().reset_index(level=0, drop=True)
    work["volume_ratio_5"] = work["vol"] / work["avg_vol_5"]
    work["price_range"] = work["high"] - work["low"]
    work["upper_shadow_ratio"] = (work["high"] - work[["open", "close"]].max(axis=1)) / work["price_range"]
    work.loc[work["price_range"] <= 0, "upper_shadow_ratio"] = 0.0

    future_opens: List[pd.Series] = [group["open"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    future_highs: List[pd.Series] = [group["high"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    future_lows: List[pd.Series] = [group["low"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    future_closes: List[pd.Series] = [group["close"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    future_pct_chg: List[pd.Series] = [group["pct_chg"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    work["entry_open_t1"] = future_opens[0]
    work["entry_date_t1"] = group["trade_date"].shift(-1)
    work["t1_high"] = future_highs[0]
    work["t1_low"] = future_lows[0]
    work["t1_pct_chg"] = future_pct_chg[0]
    work["t3_close_max"] = pd.concat(future_closes[:3], axis=1).max(axis=1)
    work["t5_close_max"] = pd.concat(future_closes, axis=1).max(axis=1)
    work["t5_close_min"] = pd.concat(future_closes, axis=1).min(axis=1)
    work["t5_close"] = future_closes[4]
    work["t5_low_min"] = pd.concat(future_lows, axis=1).min(axis=1)

    basic_keep: pd.DataFrame = basic[["ts_code", "trade_date", "turnover_rate", "volume_ratio", "circ_mv"]].copy()
    merged: pd.DataFrame = work.merge(basic_keep, on=["ts_code", "trade_date"], how="left")
    merged["circ_mv_yi"] = merged["circ_mv"] / 10000.0
    return merged.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def missing_reasons(row: Mapping[str, Any]) -> List[str]:
    required_fields: List[str] = [
        "close",
        "ma5",
        "ma10",
        "ma20",
        "ma20_slope",
        "volume_ratio_5",
        "return_5d",
        "return_20d",
        "drawdown_from_20d_high",
        "upper_shadow_ratio",
        "turnover_rate",
        "entry_open_t1",
        "t5_close",
    ]
    missing: List[str] = []
    for field in required_fields:
        if not math.isfinite(finite_float(row.get(field), math.nan)):
            missing.append(f"missing_{field}")
    return missing


def price_structure_status(row: Mapping[str, Any]) -> Dict[str, Any]:
    missing: List[str] = missing_reasons(row)
    code: str = str(row.get("ts_code", ""))
    if code.startswith("688") or code.endswith(".BJ"):
        missing.append("unsupported_board")
    if missing:
        return {"status": "invalid", "reasons": missing}

    close: float = finite_float(row.get("close"), 0.0)
    ma5: float = finite_float(row.get("ma5"), 0.0)
    ma10: float = finite_float(row.get("ma10"), 0.0)
    ma20: float = finite_float(row.get("ma20"), 0.0)
    ma20_slope: float = finite_float(row.get("ma20_slope"), 0.0)
    volume_ratio_5: float = finite_float(row.get("volume_ratio_5"), 0.0)
    return_5d: float = finite_float(row.get("return_5d"), 0.0)
    return_20d: float = finite_float(row.get("return_20d"), 0.0)
    drawdown: float = finite_float(row.get("drawdown_from_20d_high"), 0.0)
    upper_shadow_ratio: float = finite_float(row.get("upper_shadow_ratio"), 0.0)
    turnover_rate: float = finite_float(row.get("turnover_rate"), 0.0)
    reasons: List[str] = []
    if not (ma5 > ma10 > ma20):
        reasons.append("reject_ma_alignment")
    if ma20_slope <= 0:
        reasons.append("reject_ma20_slope")
    if close < ma20:
        reasons.append("reject_close_below_ma20")
    if volume_ratio_5 < 1.1 or volume_ratio_5 > 2.2:
        reasons.append("reject_volume_ratio_outside_rule")
    if drawdown < 2.0 and not (close >= ma5 and upper_shadow_ratio <= 0.2):
        reasons.append("reject_no_controlled_pullback")
    if return_5d > 18.0:
        reasons.append("veto_return_5d_overheat")
    if return_20d > 45.0:
        reasons.append("veto_return_20d_overheat")
    if upper_shadow_ratio > 0.45:
        reasons.append("veto_upper_shadow")
    if turnover_rate > 20.0:
        reasons.append("veto_extreme_turnover")
    return {"status": "price_ready" if not reasons else "filtered", "reasons": reasons}


def replay_metrics(row: Mapping[str, Any]) -> Dict[str, Any]:
    entry_price: float = finite_float(row.get("entry_open_t1"), math.nan)
    t1_high: float = finite_float(row.get("t1_high"), math.nan)
    t1_low: float = finite_float(row.get("t1_low"), math.nan)
    t1_pct_chg: float = finite_float(row.get("t1_pct_chg"), math.nan)
    t3_close_max: float = finite_float(row.get("t3_close_max"), math.nan)
    t5_close_max: float = finite_float(row.get("t5_close_max"), math.nan)
    t5_close_min: float = finite_float(row.get("t5_close_min"), math.nan)
    t5_close: float = finite_float(row.get("t5_close"), math.nan)
    t5_low_min: float = finite_float(row.get("t5_low_min"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0 or not math.isfinite(t5_close):
        return {"future_status": "pending"}
    unbuyable_t1: bool = (
        math.isfinite(t1_high)
        and math.isfinite(t1_low)
        and math.isfinite(t1_pct_chg)
        and abs(t1_high - entry_price) < 0.0001
        and abs(t1_low - entry_price) < 0.0001
        and t1_pct_chg >= 9.5
    )
    return {
        "future_status": "ready",
        "entry_date": str(row.get("entry_date_t1", "")),
        "entry_price": round(entry_price, 4),
        "unbuyable_t1": unbuyable_t1,
        "hit_3pct_close_t3": bool(t3_close_max >= entry_price * 1.03),
        "hit_3pct_close_t5": bool(t5_close_max >= entry_price * 1.03),
        "hit_5pct_close_t5": bool(t5_close_max >= entry_price * 1.05),
        "stop_3pct_close_t5": bool(t5_close_min <= entry_price * 0.97),
        "stop_3pct_low_t5_aux": bool(t5_low_min <= entry_price * 0.97),
        "t3_close_max_return_pct": round((t3_close_max / entry_price - 1.0) * 100.0, 4),
        "t5_close_max_return_pct": round((t5_close_max / entry_price - 1.0) * 100.0, 4),
        "t5_close_min_return_pct": round((t5_close_min / entry_price - 1.0) * 100.0, 4),
        "t5_close_return_pct": round((t5_close / entry_price - 1.0) * 100.0, 4),
    }


def build_rows(features: pd.DataFrame) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for source_row in features.to_dict("records"):
        status: Dict[str, Any] = price_structure_status(source_row)
        metrics: Dict[str, Any] = replay_metrics(source_row)
        rows.append(
            {
                "trade_date": str(source_row.get("trade_date", "")),
                "ts_code": str(source_row.get("ts_code", "")),
                "price_status": status["status"],
                "veto_reasons": status["reasons"],
                "entry_contract": "T+1_open",
                "target_window": "T+1_to_T+5",
                "source_features": {
                    "close": finite_float(source_row.get("close"), math.nan),
                    "pct_chg": finite_float(source_row.get("pct_chg"), math.nan),
                    "ma5": finite_float(source_row.get("ma5"), math.nan),
                    "ma10": finite_float(source_row.get("ma10"), math.nan),
                    "ma20": finite_float(source_row.get("ma20"), math.nan),
                    "ma20_slope": finite_float(source_row.get("ma20_slope"), math.nan),
                    "volume_ratio_5": finite_float(source_row.get("volume_ratio_5"), math.nan),
                    "return_5d": finite_float(source_row.get("return_5d"), math.nan),
                    "return_20d": finite_float(source_row.get("return_20d"), math.nan),
                    "drawdown_from_20d_high": finite_float(source_row.get("drawdown_from_20d_high"), math.nan),
                    "upper_shadow_ratio": finite_float(source_row.get("upper_shadow_ratio"), math.nan),
                    "turnover_rate": finite_float(source_row.get("turnover_rate"), math.nan),
                },
                **metrics,
            }
        )
    return rows


def numeric_values(rows: Sequence[Mapping[str, Any]], key: str) -> List[float]:
    values: List[float] = []
    for row in rows:
        value: float = finite_float(row.get(key), math.nan)
        if math.isfinite(value):
            values.append(value)
    return values


def summarize(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    ready_rows: List[Mapping[str, Any]] = [
        row
        for row in rows
        if row.get("price_status") == "price_ready" and row.get("future_status") == "ready"
    ]
    buyable_rows: List[Mapping[str, Any]] = [row for row in ready_rows if not row.get("unbuyable_t1")]
    t5_returns: List[float] = numeric_values(buyable_rows, "t5_close_return_pct")
    return {
        "raw_count": len(rows),
        "invalid_count": sum(1 for row in rows if row.get("price_status") == "invalid"),
        "filtered_count": sum(1 for row in rows if row.get("price_status") == "filtered"),
        "price_ready_count": sum(1 for row in rows if row.get("price_status") == "price_ready"),
        "price_future_ready_count": len(ready_rows),
        "unbuyable_t1_count": sum(1 for row in ready_rows if row.get("unbuyable_t1")),
        "buyable_future_ready_count": len(buyable_rows),
        "hit_3pct_close_t3_rate": round(
            sum(1 for row in buyable_rows if row.get("hit_3pct_close_t3")) / len(buyable_rows),
            4,
        )
        if buyable_rows
        else None,
        "hit_3pct_close_t5_rate": round(
            sum(1 for row in buyable_rows if row.get("hit_3pct_close_t5")) / len(buyable_rows),
            4,
        )
        if buyable_rows
        else None,
        "hit_5pct_close_t5_rate": round(
            sum(1 for row in buyable_rows if row.get("hit_5pct_close_t5")) / len(buyable_rows),
            4,
        )
        if buyable_rows
        else None,
        "stop_3pct_close_t5_rate": round(
            sum(1 for row in buyable_rows if row.get("stop_3pct_close_t5")) / len(buyable_rows),
            4,
        )
        if buyable_rows
        else None,
        "stop_3pct_low_t5_aux_rate": round(
            sum(1 for row in buyable_rows if row.get("stop_3pct_low_t5_aux")) / len(buyable_rows),
            4,
        )
        if buyable_rows
        else None,
        "avg_t5_close_return_pct": round(sum(t5_returns) / len(t5_returns), 4) if t5_returns else None,
    }


def decide(summary: Mapping[str, Any]) -> Dict[str, Any]:
    ready_count: int = int(summary.get("buyable_future_ready_count", 0) or 0)
    hit_t5: float = finite_float(summary.get("hit_3pct_close_t5_rate"), 0.0)
    stop_t5: float = finite_float(summary.get("stop_3pct_close_t5_rate"), 1.0)
    viable: bool = ready_count >= 80 and hit_t5 >= 0.60 and stop_t5 <= 0.30
    reasons: List[str] = [
        "Price-only diagnostic; concept and sector filters intentionally excluded.",
        "Decision uses close-based outcomes to avoid high/low intraday ordering ambiguity.",
        "T+1 limit-up unbuyable rows are excluded from buyable outcomes.",
    ]
    if ready_count < 80:
        reasons.append("buyable_future_ready_count below 80")
    if hit_t5 < 0.60:
        reasons.append("T+5 close +3pct hit rate below 60pct")
    if stop_t5 > 0.30:
        reasons.append("T+5 close -3pct stop rate above 30pct")
    return {
        "feasibility_decision": "price_structure_viable_for_more_research" if viable else "price_structure_not_high_win_candidate",
        "decision_reasons": reasons,
    }


def sample_rows(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    selected: List[Mapping[str, Any]] = [
        row
        for row in rows
        if row.get("price_status") == "price_ready" and row.get("future_status") == "ready"
    ][:50]
    return [dict(row) for row in selected]


def build_diagnostic() -> Dict[str, Any]:
    daily: pd.DataFrame = load_daily_history()
    basic: pd.DataFrame = load_basic_history()
    features: pd.DataFrame = build_feature_frame(daily, basic)
    rows: List[Dict[str, Any]] = build_rows(features)
    summary: Dict[str, Any] = summarize(rows)
    decision: Dict[str, Any] = decide(summary)
    trade_dates: List[str] = sorted(str(value) for value in features["trade_date"].dropna().unique())
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_price_diagnostic",
        "strategy": "trend_rider_v2",
        "feasibility_decision": decision["feasibility_decision"],
        "decision_reasons": decision["decision_reasons"],
        "data_lineage": {
            "daily_cache_path": DAILY_CACHE_PATH,
            "basic_cache_path": BASIC_CACHE_PATH,
            "excluded_inputs": ["concept_cache.json", "sector_rotation_YYYYMMDD.json"],
            "date_range": [trade_dates[0], trade_dates[-1]] if trade_dates else [],
            "trade_date_count": len(trade_dates),
        },
        "summary": summary,
        "sample_rows": sample_rows(rows),
    }


def main(argv: Sequence[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Run trend_rider_v2 price-only feasibility diagnostic.")
    parser.add_argument("--dry-run", action="store_true")
    args: argparse.Namespace = parser.parse_args(list(argv))
    payload: Dict[str, Any] = build_diagnostic()
    if not args.dry_run:
        output_path: str = os.path.join(TRACK_PATH, "trend_rider_v2_price_diagnostic_latest.json")
        write_json_atomic(output_path, payload)
        payload["output_path"] = output_path
    print(
        json.dumps(
            {
                "feasibility_decision": payload["feasibility_decision"],
                "summary": payload["summary"],
                "output_path": payload.get("output_path", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
