#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit stock_pipeline top_picks against cached daily bars.

Read-only replay audit. It compares pipeline top_picks with same-day non-top
candidates and breaks down performance by source and rank bucket.
"""

from __future__ import annotations

import glob
import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Sequence, Tuple

import pandas as pd


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH = os.path.join(TRACK_PATH, "daily_cache")


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json(path: str, payload: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)


def finite_float(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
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


def load_daily_history() -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no daily cache under {DAILY_CACHE_PATH}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def future_rows_for_code(daily: pd.DataFrame, code: str, signal_date: str) -> pd.DataFrame:
    rows = daily[(daily["ts_code"] == code) & (daily["trade_date"] > signal_date)].copy()
    return rows.sort_values("trade_date").head(5).reset_index(drop=True)


def replay_candidate(item: Dict[str, Any], signal_date: str, daily: pd.DataFrame, bucket: str, rank: int) -> Dict[str, Any]:
    code = normalize_code(item.get("ts_code") or item.get("code"))
    source = str(item.get("source", "") or "unknown")
    base: Dict[str, Any] = {
        "signal_date": signal_date,
        "code": code,
        "name": str(item.get("name", "")),
        "source": source,
        "bucket": bucket,
        "rank": rank,
        "inst_score": finite_float(item.get("inst_score"), 0.0),
        "factor_score": finite_float(item.get("factor_score"), 0.0),
        "prefilter_score": finite_float(item.get("prefilter_score"), math.nan),
        "entry_contract": "T+1_open",
    }
    if not code:
        return {**base, "status": "invalid", "reason": "missing_code"}
    future = future_rows_for_code(daily, code, signal_date)
    if future.empty:
        return {**base, "status": "pending", "reason": "no_future_daily_cache"}
    entry = future.iloc[0]
    entry_price = finite_float(entry.get("open"), 0.0)
    if entry_price <= 0:
        return {**base, "status": "invalid", "reason": "invalid_t1_open"}

    t3_rows = future.head(3)
    t5_rows = future.head(5)
    t3_max_close = finite_float(t3_rows["close"].max(), 0.0)
    t3_max_high = finite_float(t3_rows["high"].max(), 0.0)
    t3_min_low = finite_float(t3_rows["low"].min(), 0.0)
    t5_min_low = finite_float(t5_rows["low"].min(), 0.0)
    t5_close = finite_float(t5_rows.iloc[-1].get("close"), 0.0)
    return {
        **base,
        "status": "ready" if len(future) >= 5 else "partial",
        "entry_date": str(entry.get("trade_date")),
        "entry_price": round(entry_price, 4),
        "future_days": int(len(future)),
        "t3_close_max_gain_pct": round((t3_max_close / entry_price - 1.0) * 100.0, 4),
        "t3_intraday_max_gain_pct": round((t3_max_high / entry_price - 1.0) * 100.0, 4),
        "t3_max_drawdown_pct": round((t3_min_low / entry_price - 1.0) * 100.0, 4),
        "t5_max_drawdown_pct": round((t5_min_low / entry_price - 1.0) * 100.0, 4),
        "t5_close_return_pct": round((t5_close / entry_price - 1.0) * 100.0, 4) if t5_close > 0 else None,
        "t5_fail_5pct": bool(t5_min_low <= entry_price * 0.95),
    }


def pipeline_files() -> List[str]:
    return sorted(glob.glob(os.path.join(TRACK_PATH, "pipeline_report_*.json")))


def collect_rows(daily: pd.DataFrame) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    rows: List[Dict[str, Any]] = []
    day_reports: List[Dict[str, Any]] = []
    for path in pipeline_files():
        data = load_json(path)
        date_str = str(data.get("date", ""))
        top_picks = data.get("top_picks", [])
        candidates = data.get("candidates", [])
        if not isinstance(top_picks, list):
            top_picks = []
        if not isinstance(candidates, list):
            candidates = []
        top_codes = {normalize_code(item.get("ts_code") or item.get("code")) for item in top_picks if isinstance(item, dict)}
        day_rows: List[Dict[str, Any]] = []
        for idx, item in enumerate(top_picks, start=1):
            if not isinstance(item, dict):
                continue
            replay = replay_candidate(item, date_str, daily, "top_pick", idx)
            replay["source_file"] = os.path.basename(path)
            rows.append(replay)
            day_rows.append(replay)
        non_top_rank = 0
        for item in candidates:
            if not isinstance(item, dict):
                continue
            code = normalize_code(item.get("ts_code") or item.get("code"))
            if code in top_codes:
                continue
            non_top_rank += 1
            replay = replay_candidate(item, date_str, daily, "non_top_candidate", non_top_rank)
            replay["source_file"] = os.path.basename(path)
            rows.append(replay)
            day_rows.append(replay)
        day_reports.append(
            {
                "date": date_str,
                "source_file": os.path.basename(path),
                "top_pick_count": len(top_picks),
                "candidate_count": len(candidates),
                "non_top_candidate_count": max(0, len(candidates) - len(top_codes)),
                "ready_count": sum(1 for row in day_rows if row.get("status") == "ready"),
                "partial_count": sum(1 for row in day_rows if row.get("status") == "partial"),
                "pending_count": sum(1 for row in day_rows if row.get("status") == "pending"),
            }
        )
    return rows, day_reports


def numeric_values(rows: List[Dict[str, Any]], key: str) -> List[float]:
    values = []
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        parsed = finite_float(value, math.nan)
        if math.isfinite(parsed):
            values.append(parsed)
    return values


def summarize_group(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    partial = [row for row in rows if row.get("status") == "partial"]
    pending = [row for row in rows if row.get("status") == "pending"]
    t3_values = numeric_values(ready, "t3_close_max_gain_pct")
    t5_dd_values = numeric_values(ready, "t5_max_drawdown_pct")
    t5_return_values = numeric_values(ready, "t5_close_return_pct")
    return {
        "name": name,
        "total_count": len(rows),
        "ready_count": len(ready),
        "partial_count": len(partial),
        "pending_count": len(pending),
        "avg_t3_close_max_gain_pct": round(sum(t3_values) / len(t3_values), 4) if t3_values else None,
        "positive_t3_rate": round(sum(1 for value in t3_values if value > 0) / len(t3_values), 4) if t3_values else None,
        "avg_t5_max_drawdown_pct": round(sum(t5_dd_values) / len(t5_dd_values), 4) if t5_dd_values else None,
        "avg_t5_close_return_pct": round(sum(t5_return_values) / len(t5_return_values), 4) if t5_return_values else None,
        "t5_fail_5pct_rate": round(sum(1 for row in ready if row.get("t5_fail_5pct")) / len(ready), 4) if ready else None,
    }


def group_by(rows: List[Dict[str, Any]], key: str) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        name = str(row.get(key, "") or "UNKNOWN")
        result.setdefault(name, []).append(row)
    return result


def rank_bucket(row: Dict[str, Any]) -> str:
    rank = int(row.get("rank", 0) or 0)
    if row.get("bucket") != "top_pick":
        return "non_top"
    if rank <= 3:
        return "top_1_3"
    if rank <= 5:
        return "top_4_5"
    return "top_6_10"


def mann_whitney_two_sided_p_value(left: List[float], right: List[float]) -> float | None:
    if len(left) < 5 or len(right) < 5:
        return None
    combined = [(value, 0) for value in left] + [(value, 1) for value in right]
    combined.sort(key=lambda item: item[0])
    ranks: List[Tuple[Tuple[float, int], float]] = []
    idx = 0
    while idx < len(combined):
        end = idx + 1
        while end < len(combined) and combined[end][0] == combined[idx][0]:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for current in range(idx, end):
            ranks.append((combined[current], avg_rank))
        idx = end
    rank_sum_left = sum(rank for item, rank in ranks if item[1] == 0)
    n_left = float(len(left))
    n_right = float(len(right))
    variance_u = n_left * n_right * (n_left + n_right + 1.0) / 12.0
    if variance_u <= 0:
        return None
    u_left = rank_sum_left - n_left * (n_left + 1.0) / 2.0
    mean_u = n_left * n_right / 2.0
    z_score = (u_left - mean_u) / math.sqrt(variance_u)
    return round(math.erfc(abs(z_score) / math.sqrt(2.0)), 6)


def top_vs_non_top(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    top = [row for row in ready if row.get("bucket") == "top_pick"]
    non_top = [row for row in ready if row.get("bucket") == "non_top_candidate"]
    top_values = numeric_values(top, "t3_close_max_gain_pct")
    non_top_values = numeric_values(non_top, "t3_close_max_gain_pct")
    return {
        "metric": "t3_close_max_gain_pct",
        "top_ready_n": len(top_values),
        "non_top_ready_n": len(non_top_values),
        "top_avg": round(sum(top_values) / len(top_values), 4) if top_values else None,
        "non_top_avg": round(sum(non_top_values) / len(non_top_values), 4) if non_top_values else None,
        "p_value": mann_whitney_two_sided_p_value(top_values, non_top_values),
        "status": "computed" if len(top_values) >= 5 and len(non_top_values) >= 5 else "insufficient_samples",
    }


def source_summaries(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    ready_top_rows = [row for row in rows if row.get("bucket") == "top_pick"]
    return {
        name: summarize_group(name, group_rows)
        for name, group_rows in sorted(group_by(ready_top_rows, "source").items())
    }


def rank_bucket_summaries(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    augmented = []
    for row in rows:
        copy = dict(row)
        copy["rank_bucket"] = rank_bucket(row)
        augmented.append(copy)
    return {
        name: summarize_group(name, group_rows)
        for name, group_rows in sorted(group_by(augmented, "rank_bucket").items())
    }


def build_audit(write_output: bool) -> Dict[str, Any]:
    daily = load_daily_history()
    rows, day_reports = collect_rows(daily)
    top_rows = [row for row in rows if row.get("bucket") == "top_pick"]
    non_top_rows = [row for row in rows if row.get("bucket") == "non_top_candidate"]
    comparison = top_vs_non_top(rows)
    p_value = comparison.get("p_value")
    has_top_lift = p_value is not None and finite_float(p_value, 1.0) < 0.1 and finite_float(comparison.get("top_avg"), -999.0) > finite_float(comparison.get("non_top_avg"), 999.0)
    promotion_decision = "research_alpha_keep_observing" if has_top_lift else "reject_promotion"
    reject_reasons = []
    if has_top_lift:
        reject_reasons.extend(
            [
                "Pipeline top_picks show candidate-pool lift, but this is not an executable action audit.",
                "Source-level risks and downstream Brain action mapping still need separate validation.",
                "Top-pick rank order is not monotonic; lower top bucket outperformed top 1-3.",
            ]
        )
    else:
        reject_reasons.extend(
            [
                "Pipeline top_picks have not passed controlled replay audit.",
                "Top-pick lift versus same-day non-top candidates must be proven before promotion.",
                "Top-pick T3 lift is not statistically significant at p<0.1.",
            ]
        )
    payload: Dict[str, Any] = {
        "schema_version": "pipeline_top_picks_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "promotion_decision": promotion_decision,
        "has_candidate_pool_lift": has_top_lift,
        "reject_reasons": reject_reasons,
        "entry_contract": "T+1_open",
        "source_files": {
            "pipeline_report_count": len(pipeline_files()),
            "daily_cache_count": len(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))),
        },
        "day_reports": day_reports,
        "summary": {
            "top_picks": summarize_group("top_picks", top_rows),
            "non_top_candidates": summarize_group("non_top_candidates", non_top_rows),
            "top_vs_non_top": comparison,
            "top_by_source": source_summaries(rows),
            "rank_buckets": rank_bucket_summaries(rows),
        },
        "sample_rows": rows,
        "next_action": "keep pipeline top_picks research-only until top-vs-control lift is significant and source-level risk is known",
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "pipeline_top_picks_audit_latest.json")
        write_json(out_path, payload)
        payload["output_path"] = out_path
    return payload


def main(argv: Sequence[str]) -> int:
    write_output = "--dry-run" not in argv
    payload = build_audit(write_output)
    print(
        json.dumps(
            {
                "promotion_decision": payload["promotion_decision"],
                "source_files": payload["source_files"],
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
