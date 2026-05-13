#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Deep-dive catalyst_hunter common traits and longer-window technical holdout.

This is a read-only research script. It does not change the production S7
scanner. The long-window section is an approximation because historical
sector_rotation fallback files do not preserve the original leader-to-industry
mapping used by strategy_s7_catalyst.py.
"""

from __future__ import annotations

import glob
import json
import math
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Sequence

import pandas as pd


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH = os.path.join(TRACK_PATH, "daily_cache")
BASIC_CACHE_PATH = os.path.join(TRACK_PATH, "sbvb_cache")
CATALYST_FILE_RE = re.compile(r"^catalyst_hunter_(\d{8})\.json$")


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json(path: str, payload: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)


def finite_float(value: Any, fallback: float) -> float:
    if value is None:
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(parsed):
        return fallback
    return parsed


def normalize_code(code: Any) -> str:
    clean = str(code or "").strip()
    if not clean:
        return ""
    if "." in clean:
        return clean
    if clean.startswith("6"):
        return f"{clean}.SH"
    return f"{clean}.SZ"


def catalyst_files() -> List[str]:
    paths: List[str] = []
    for path in glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_*.json")):
        if CATALYST_FILE_RE.match(os.path.basename(path)):
            paths.append(path)
    return sorted(paths)


def load_daily_history() -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no daily cache under {DAILY_CACHE_PATH}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def load_basic_history() -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(os.path.join(BASIC_CACHE_PATH, "daily_basic_*.pkl"))):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no daily_basic cache under {BASIC_CACHE_PATH}")
    basic = pd.concat(frames, ignore_index=True)
    basic["trade_date"] = basic["trade_date"].astype(str)
    return basic.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def build_feature_frame(daily: pd.DataFrame, basic: pd.DataFrame) -> pd.DataFrame:
    work = daily.copy()
    pre_close = work["pre_close"].where(work["pre_close"] > 0, work["open"])
    work["amplitude_pct"] = (work["high"] - work["low"]) / pre_close * 100.0
    work["avg_amplitude_5"] = (
        work.groupby("ts_code")["amplitude_pct"]
        .rolling(window=5, min_periods=5)
        .mean()
        .reset_index(level=0, drop=True)
    )
    work["prev_pct_chg"] = work.groupby("ts_code")["pct_chg"].shift(1)

    group = work.groupby("ts_code")
    work["entry_open_t1"] = group["open"].shift(-1)
    work["entry_date_t1"] = group["trade_date"].shift(-1)
    close_shifts = [group["close"].shift(-idx) for idx in [1, 2, 3]]
    high_shifts = [group["high"].shift(-idx) for idx in [1, 2, 3]]
    low_shifts = [group["low"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    work["t3_close_max"] = pd.concat(close_shifts, axis=1).max(axis=1)
    work["t3_high_max"] = pd.concat(high_shifts, axis=1).max(axis=1)
    work["t5_low_min"] = pd.concat(low_shifts, axis=1).min(axis=1)
    work["t5_close"] = group["close"].shift(-5)
    work["future_ready"] = work["entry_open_t1"].notna() & work["t5_close"].notna() & (work["entry_open_t1"] > 0)
    work["t3_close_max_gain_pct"] = (work["t3_close_max"] / work["entry_open_t1"] - 1.0) * 100.0
    work["t3_intraday_max_gain_pct"] = (work["t3_high_max"] / work["entry_open_t1"] - 1.0) * 100.0
    work["t5_max_drawdown_pct"] = (work["t5_low_min"] / work["entry_open_t1"] - 1.0) * 100.0
    work["t5_close_return_pct"] = (work["t5_close"] / work["entry_open_t1"] - 1.0) * 100.0
    work["t5_fail_5pct"] = work["t5_low_min"] <= work["entry_open_t1"] * 0.95

    keep_basic = basic[["ts_code", "trade_date", "turnover_rate", "volume_ratio", "circ_mv"]].copy()
    merged = work.merge(keep_basic, on=["ts_code", "trade_date"], how="left")
    merged["circ_mv_yi"] = merged["circ_mv"] / 10000.0
    merged["is_double_limit_up"] = (merged["pct_chg"] >= 9.5) & (merged["prev_pct_chg"] >= 9.5)
    merged["trade_date"] = merged["trade_date"].astype(str)

    percentile_cols = ["turnover_rate", "volume_ratio", "avg_amplitude_5", "circ_mv_yi", "pct_chg"]
    for col in percentile_cols:
        merged[f"{col}_pctile"] = merged.groupby("trade_date")[col].rank(pct=True)
    return merged.reset_index(drop=True)


def collect_actual_candidates(features: pd.DataFrame) -> pd.DataFrame:
    rows: List[Dict[str, Any]] = []
    for path in catalyst_files():
        data = load_json(path)
        date_str = str(data.get("date", "")) or CATALYST_FILE_RE.match(os.path.basename(path)).group(1)
        candidates = data.get("candidates", [])
        if not isinstance(candidates, list):
            candidates = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            rows.append(
                {
                    "signal_date": date_str,
                    "ts_code": normalize_code(item.get("ts_code") or item.get("code")),
                    "name": str(item.get("name", "")),
                    "sector": str(item.get("sector", "")),
                    "industry": str(item.get("industry", "")),
                    "is_sector_leader": bool(item.get("is_sector_leader", False)),
                    "source_total_mv_yi": finite_float(item.get("total_mv"), math.nan),
                    "source_turnover_rate": finite_float(item.get("turnover_rate"), math.nan),
                    "source_avg_amplitude": finite_float(item.get("avg_amplitude"), math.nan),
                    "source_pct_chg": finite_float(item.get("pct_chg"), math.nan),
                    "source_sector_chg": finite_float(item.get("sector_chg"), math.nan),
                }
            )
    if not rows:
        return pd.DataFrame()
    actual = pd.DataFrame(rows)
    feature_groups = {code: group.sort_values("trade_date") for code, group in features.groupby("ts_code")}
    attached_rows: List[Dict[str, Any]] = []
    for row in actual.to_dict("records"):
        code = str(row.get("ts_code", ""))
        signal_date = str(row.get("signal_date", ""))
        group = feature_groups.get(code)
        if group is None:
            attached_rows.append({**row, "trade_date": signal_date, "feature_date": "", "future_ready": False})
            continue
        eligible = group[group["trade_date"] <= signal_date]
        if eligible.empty:
            attached_rows.append({**row, "trade_date": signal_date, "feature_date": "", "future_ready": False})
            continue
        feature_row = eligible.iloc[-1].to_dict()
        feature_date = str(feature_row.get("trade_date", ""))
        merged = {**feature_row, **row}
        merged["trade_date"] = signal_date
        merged["feature_date"] = feature_date
        attached_rows.append(merged)
    return pd.DataFrame(attached_rows)


def numeric_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(dtype="float64")
    return pd.to_numeric(frame[column], errors="coerce").dropna()


def summarize_outcomes(name: str, frame: pd.DataFrame) -> Dict[str, Any]:
    ready = frame[frame["future_ready"] == True].copy() if "future_ready" in frame.columns else frame.iloc[0:0].copy()
    t3_values = numeric_series(ready, "t3_close_max_gain_pct")
    t5_dd_values = numeric_series(ready, "t5_max_drawdown_pct")
    t5_return_values = numeric_series(ready, "t5_close_return_pct")
    trade_dates = sorted(str(value) for value in ready["trade_date"].dropna().unique()) if "trade_date" in ready.columns else []
    return {
        "name": name,
        "total_count": int(len(frame)),
        "ready_count": int(len(ready)),
        "date_count": int(len(trade_dates)),
        "date_range": [trade_dates[0], trade_dates[-1]] if trade_dates else [],
        "avg_t3_close_max_gain_pct": round(float(t3_values.mean()), 4) if len(t3_values) else None,
        "median_t3_close_max_gain_pct": round(float(t3_values.median()), 4) if len(t3_values) else None,
        "positive_t3_rate": round(float((t3_values > 0).mean()), 4) if len(t3_values) else None,
        "avg_t5_max_drawdown_pct": round(float(t5_dd_values.mean()), 4) if len(t5_dd_values) else None,
        "avg_t5_close_return_pct": round(float(t5_return_values.mean()), 4) if len(t5_return_values) else None,
        "t5_fail_5pct_rate": round(float((ready["t5_fail_5pct"] == True).mean()), 4) if len(ready) else None,
    }


def summarize_feature_distribution(name: str, frame: pd.DataFrame, columns: Sequence[str]) -> Dict[str, Any]:
    values: Dict[str, Any] = {"name": name, "count": int(len(frame))}
    for column in columns:
        series = numeric_series(frame, column)
        if series.empty:
            values[column] = {"count": 0}
            continue
        values[column] = {
            "count": int(len(series)),
            "p10": round(float(series.quantile(0.10)), 4),
            "p25": round(float(series.quantile(0.25)), 4),
            "median": round(float(series.median()), 4),
            "p75": round(float(series.quantile(0.75)), 4),
            "p90": round(float(series.quantile(0.90)), 4),
            "mean": round(float(series.mean()), 4),
        }
    return values


def summarize_named_groups(frame: pd.DataFrame, column: str, min_ready_count: int, limit: int) -> Dict[str, Dict[str, Any]]:
    if column not in frame.columns:
        return {}
    groups: List[Dict[str, Any]] = []
    for name, group in frame.groupby(column, dropna=False):
        summary = summarize_outcomes(str(name), group)
        if int(summary.get("ready_count", 0) or 0) >= min_ready_count:
            groups.append(summary)
    groups.sort(key=lambda item: float(item.get("avg_t3_close_max_gain_pct") or -999.0), reverse=True)
    return {str(item["name"]): item for item in groups[:limit]}


def segment_by_bins(frame: pd.DataFrame, column: str, bins: Sequence[float], labels: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if column not in frame.columns:
        return {}
    copy = frame.copy()
    copy["_bin"] = pd.cut(pd.to_numeric(copy[column], errors="coerce"), bins=list(bins), labels=list(labels), include_lowest=True)
    result: Dict[str, Dict[str, Any]] = {}
    for name, group in copy.groupby("_bin", dropna=True, observed=True):
        result[str(name)] = summarize_outcomes(str(name), group)
    return result


def mann_whitney_two_sided_p_value(left_values: List[float], right_values: List[float]) -> float | None:
    if len(left_values) < 5 or len(right_values) < 5:
        return None
    combined = [(value, 0) for value in left_values] + [(value, 1) for value in right_values]
    combined.sort(key=lambda item: item[0])
    ranks: List[tuple[tuple[float, int], float]] = []
    idx = 0
    while idx < len(combined):
        end = idx + 1
        while end < len(combined) and combined[end][0] == combined[idx][0]:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for current in range(idx, end):
            ranks.append((combined[current], avg_rank))
        idx = end
    n_left = float(len(left_values))
    n_right = float(len(right_values))
    rank_sum_left = sum(rank for item, rank in ranks if item[1] == 0)
    u_left = rank_sum_left - n_left * (n_left + 1.0) / 2.0
    mean_u = n_left * n_right / 2.0
    variance_u = n_left * n_right * (n_left + n_right + 1.0) / 12.0
    if variance_u <= 0:
        return None
    z_score = (u_left - mean_u) / math.sqrt(variance_u)
    return round(math.erfc(abs(z_score) / math.sqrt(2.0)), 6)


def compare_t3(left_name: str, left: pd.DataFrame, right_name: str, right: pd.DataFrame) -> Dict[str, Any]:
    left_values = numeric_series(left[left["future_ready"] == True], "t3_close_max_gain_pct").tolist()
    right_values = numeric_series(right[right["future_ready"] == True], "t3_close_max_gain_pct").tolist()
    return {
        "left": left_name,
        "right": right_name,
        "left_ready_n": len(left_values),
        "right_ready_n": len(right_values),
        "left_avg": round(sum(left_values) / len(left_values), 4) if left_values else None,
        "right_avg": round(sum(right_values) / len(right_values), 4) if right_values else None,
        "p_value": mann_whitney_two_sided_p_value(left_values, right_values),
    }


def base_technical_mask(features: pd.DataFrame) -> pd.Series:
    return (
        features["future_ready"]
        & features["avg_amplitude_5"].ge(3.0)
        & features["turnover_rate"].ge(1.0)
        & features["circ_mv_yi"].ge(30.0)
        & features["circ_mv_yi"].le(500.0)
        & features["pct_chg"].le(9.5)
        & ~features["is_double_limit_up"]
    )


def ranked_top_per_day(frame: pd.DataFrame, per_day_count: int) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    copy = frame.copy()
    copy["activity_score"] = (
        copy["turnover_rate_pctile"].fillna(0.0)
        + copy["volume_ratio_pctile"].fillna(0.0)
        + copy["avg_amplitude_5_pctile"].fillna(0.0)
        - copy["pct_chg"].clip(lower=0.0).fillna(0.0) / 20.0
    )
    return (
        copy.sort_values(["trade_date", "activity_score"], ascending=[True, False])
        .groupby("trade_date")
        .head(per_day_count)
        .reset_index(drop=True)
    )


def window_summary(name: str, frame: pd.DataFrame, start_date: str, end_date: str) -> Dict[str, Any]:
    window = frame[(frame["trade_date"] >= start_date) & (frame["trade_date"] <= end_date)]
    return summarize_outcomes(name, window)


def build_long_window_profiles(features: pd.DataFrame, actual: pd.DataFrame) -> Dict[str, Any]:
    base = features[base_technical_mask(features)].copy()
    pullback = base[base["pct_chg"].le(0.0)]
    low_positive = base[base["pct_chg"].gt(0.0) & base["pct_chg"].le(3.0)]
    activity_pullback = base[
        base["pct_chg"].le(1.0)
        & base["turnover_rate"].ge(3.0)
        & base["avg_amplitude_5"].ge(4.0)
        & base["volume_ratio"].ge(1.0)
    ]
    high_turnover = base[base["turnover_rate"].ge(5.0)]
    overheated = base[base["pct_chg"].ge(5.0)]
    ranked_top15 = ranked_top_per_day(base, 15)
    all_ready = features[features["future_ready"] == True]

    actual_dates = sorted(str(value) for value in actual["trade_date"].dropna().unique()) if not actual.empty else []
    first_actual_date = actual_dates[0] if actual_dates else "99999999"
    all_dates = sorted(str(value) for value in features["trade_date"].dropna().unique())
    recent_60_start = all_dates[-60] if len(all_dates) >= 60 else all_dates[0]
    last_date = all_dates[-1]

    profiles = {
        "all_ready_universe": all_ready,
        "base_s7_technical_proxy": base,
        "pullback_proxy": pullback,
        "low_positive_proxy": low_positive,
        "activity_pullback_proxy": activity_pullback,
        "high_turnover_proxy": high_turnover,
        "overheated_proxy": overheated,
        "ranked_top15_activity_proxy": ranked_top15,
    }
    summaries = {name: summarize_outcomes(name, frame) for name, frame in profiles.items()}
    comparisons = {
        name: compare_t3(name, frame, "all_ready_universe", all_ready)
        for name, frame in profiles.items()
        if name != "all_ready_universe"
    }
    split_summaries: Dict[str, Dict[str, Any]] = {}
    for name, frame in profiles.items():
        split_summaries[name] = {
            "pre_artifact_period": summarize_outcomes(
                f"{name}_pre_artifact_period",
                frame[frame["trade_date"] < first_actual_date],
            ),
            "artifact_period": summarize_outcomes(
                f"{name}_artifact_period",
                frame[frame["trade_date"] >= first_actual_date],
            ),
            "recent_60_trade_days": window_summary(f"{name}_recent_60_trade_days", frame, recent_60_start, last_date),
        }
    return {
        "data_window": {
            "trade_date_count": len(all_dates),
            "date_range": [all_dates[0], last_date] if all_dates else [],
            "first_actual_catalyst_date": first_actual_date,
            "recent_60_start": recent_60_start,
        },
        "profile_summaries": summaries,
        "profile_vs_universe_t3": comparisons,
        "split_summaries": split_summaries,
    }


def risk_adjusted_rank(profile_summaries: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for name, summary in profile_summaries.items():
        if name == "all_ready_universe":
            continue
        t3 = summary.get("avg_t3_close_max_gain_pct")
        drawdown = summary.get("avg_t5_max_drawdown_pct")
        fail_rate = summary.get("t5_fail_5pct_rate")
        t5_close = summary.get("avg_t5_close_return_pct")
        ready_count = int(summary.get("ready_count", 0) or 0)
        if t3 is None or drawdown is None or fail_rate is None or t5_close is None or ready_count < 200:
            continue
        score = float(t3) + float(t5_close) + float(drawdown) * 0.25 - float(fail_rate) * 2.0
        ranked.append(
            {
                "name": name,
                "risk_adjusted_score": round(score, 4),
                "ready_count": ready_count,
                "avg_t3_close_max_gain_pct": t3,
                "avg_t5_close_return_pct": t5_close,
                "avg_t5_max_drawdown_pct": drawdown,
                "t5_fail_5pct_rate": fail_rate,
            }
        )
    ranked.sort(key=lambda item: float(item["risk_adjusted_score"]), reverse=True)
    return ranked


def build_report() -> Dict[str, Any]:
    daily = load_daily_history()
    basic = load_basic_history()
    features = build_feature_frame(daily, basic)
    actual = collect_actual_candidates(features)

    actual_ready = actual[actual["future_ready"] == True].copy() if not actual.empty else actual
    winners = actual_ready[actual_ready["t3_close_max_gain_pct"] > 0].copy() if not actual_ready.empty else actual_ready
    losers = actual_ready[actual_ready["t3_close_max_gain_pct"] <= 0].copy() if not actual_ready.empty else actual_ready

    feature_columns = [
        "source_pct_chg",
        "source_turnover_rate",
        "source_avg_amplitude",
        "source_total_mv_yi",
        "source_sector_chg",
        "pct_chg_pctile",
        "turnover_rate_pctile",
        "volume_ratio_pctile",
        "avg_amplitude_5_pctile",
        "circ_mv_yi_pctile",
    ]
    actual_commonality = {
        "actual_all": summarize_feature_distribution("actual_all", actual_ready, feature_columns),
        "actual_t3_positive": summarize_feature_distribution("actual_t3_positive", winners, feature_columns),
        "actual_t3_non_positive": summarize_feature_distribution("actual_t3_non_positive", losers, feature_columns),
        "outcome": summarize_outcomes("actual_catalyst_hunter_artifacts", actual),
        "by_sector_top": summarize_named_groups(actual_ready, "sector", 8, 15),
        "by_industry_top": summarize_named_groups(actual_ready, "industry", 8, 15),
        "pct_chg_bins": segment_by_bins(actual_ready, "source_pct_chg", [-30.0, 0.0, 3.0, 5.0, 9.5], ["<=0", "0_to_3", "3_to_5", "5_to_9_5"]),
        "turnover_bins": segment_by_bins(actual_ready, "source_turnover_rate", [0.0, 2.0, 5.0, 10.0, 100.0], ["0_to_2", "2_to_5", "5_to_10", "10_plus"]),
        "amplitude_bins": segment_by_bins(actual_ready, "source_avg_amplitude", [0.0, 4.0, 6.0, 8.0, 50.0], ["0_to_4", "4_to_6", "6_to_8", "8_plus"]),
        "market_cap_bins": segment_by_bins(actual_ready, "source_total_mv_yi", [0.0, 120.0, 200.0, 350.0, 600.0], ["0_to_120", "120_to_200", "200_to_350", "350_to_600"]),
        "sector_chg_bins": segment_by_bins(actual_ready, "source_sector_chg", [-20.0, 1.5, 3.0, 5.0, 20.0], ["<=1_5", "1_5_to_3", "3_to_5", "5_plus"]),
    }
    long_window = build_long_window_profiles(features, actual)

    best_t3_profile = max(
        (
            item
            for name, item in long_window["profile_summaries"].items()
            if name != "all_ready_universe" and item.get("avg_t3_close_max_gain_pct") is not None
        ),
        key=lambda item: float(item.get("avg_t3_close_max_gain_pct") or -999.0),
    )
    risk_rank = risk_adjusted_rank(long_window["profile_summaries"])
    payload = {
        "schema_version": "catalyst_hunter_deep_dive_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_research",
        "scope_note": (
            "Long-window profiles are technical proxies, not exact S7 replays, because historical "
            "sector_rotation fallback artifacts lack leader and industry mapping."
        ),
        "source_files": {
            "catalyst_file_count": len(catalyst_files()),
            "daily_cache_count": len(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))),
            "daily_basic_cache_count": len(glob.glob(os.path.join(BASIC_CACHE_PATH, "daily_basic_*.pkl"))),
        },
        "actual_commonality": actual_commonality,
        "long_window": long_window,
        "research_conclusion": {
            "best_t3_long_window_profile": best_t3_profile,
            "risk_adjusted_profile_rank": risk_rank,
            "preferred_shadow_profile": risk_rank[0] if risk_rank else {},
            "operation_status": "not_operation_ready",
            "next_step": "build isolated catalyst_hunter shadow with explicit freshness, sector, and risk gates",
        },
    }
    return payload


def main(argv: Sequence[str]) -> int:
    write_output = "--dry-run" not in argv
    payload = build_report()
    if write_output:
        out_path = os.path.join(TRACK_PATH, "catalyst_hunter_deep_dive_latest.json")
        write_json(out_path, payload)
        payload["output_path"] = out_path
    print(
        json.dumps(
            {
                "source_files": payload["source_files"],
                "actual_outcome": payload["actual_commonality"]["outcome"],
                "data_window": payload["long_window"]["data_window"],
                "profile_summaries": payload["long_window"]["profile_summaries"],
                "profile_vs_universe_t3": payload["long_window"]["profile_vs_universe_t3"],
                "research_conclusion": payload["research_conclusion"],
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
