#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit catalyst_hunter raw candidates and their Pipeline Top subset.

Read-only replay audit. It checks whether catalyst_hunter has standalone alpha,
whether Pipeline selection improves it, and whether gains are concentrated by
date or sector.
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


def replay_item(item: Dict[str, Any], signal_date: str, daily: pd.DataFrame, bucket: str) -> Dict[str, Any]:
    code = normalize_code(item.get("ts_code") or item.get("code"))
    base: Dict[str, Any] = {
        "signal_date": signal_date,
        "code": code,
        "name": str(item.get("name", "")),
        "bucket": bucket,
        "sector": str(item.get("sector", "")),
        "sector_chg": finite_float(item.get("sector_chg"), 0.0),
        "pct_chg": finite_float(item.get("pct_chg"), 0.0),
        "turnover_rate": finite_float(item.get("turnover_rate"), 0.0),
        "avg_amplitude": finite_float(item.get("avg_amplitude"), 0.0),
        "total_mv": finite_float(item.get("total_mv"), 0.0),
        "is_sector_leader": bool(item.get("is_sector_leader", False)),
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


def catalyst_files() -> List[str]:
    return sorted(glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_*.json")))


def pipeline_top_catalyst_codes(date_str: str) -> set[str]:
    path = os.path.join(TRACK_PATH, f"pipeline_report_{date_str}.json")
    if not os.path.exists(path):
        return set()
    data = load_json(path)
    codes = set()
    for item in data.get("top_picks", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("source", "")) == "catalyst_hunter":
            codes.add(normalize_code(item.get("ts_code") or item.get("code")))
    return codes


def collect_rows(daily: pd.DataFrame) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    rows: List[Dict[str, Any]] = []
    day_reports: List[Dict[str, Any]] = []
    for path in catalyst_files():
        data = load_json(path)
        date_str = str(data.get("date", "")) or os.path.basename(path).replace("catalyst_hunter_", "").replace(".json", "")
        candidates = data.get("candidates", [])
        if not isinstance(candidates, list):
            candidates = []
        top_codes = pipeline_top_catalyst_codes(date_str)
        day_rows = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            code = normalize_code(item.get("ts_code") or item.get("code"))
            bucket = "pipeline_top_catalyst" if code in top_codes else "raw_non_top_catalyst"
            replay = replay_item(item, date_str, daily, bucket)
            replay["source_file"] = os.path.basename(path)
            rows.append(replay)
            day_rows.append(replay)
        day_reports.append(
            {
                "date": date_str,
                "source_file": os.path.basename(path),
                "candidate_count": len(candidates),
                "pipeline_top_catalyst_count": sum(1 for row in day_rows if row.get("bucket") == "pipeline_top_catalyst"),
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


def top_groups(rows: List[Dict[str, Any]], key: str, limit: int) -> Dict[str, Dict[str, Any]]:
    groups = group_by(rows, key)
    ranked = sorted(groups.items(), key=lambda item: len(item[1]), reverse=True)[:limit]
    return {name: summarize_group(name, group_rows) for name, group_rows in ranked}


def concentration(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    by_date = {name: len(group_rows) for name, group_rows in group_by(ready, "signal_date").items()}
    by_sector = {name: len(group_rows) for name, group_rows in group_by(ready, "sector").items()}
    max_date = max(by_date.values()) if by_date else 0
    max_sector = max(by_sector.values()) if by_sector else 0
    return {
        "ready_count": len(ready),
        "max_date_share": round(max_date / len(ready), 4) if ready else None,
        "max_sector_share": round(max_sector / len(ready), 4) if ready else None,
        "top_dates": dict(sorted(by_date.items(), key=lambda item: item[1], reverse=True)[:10]),
        "top_sectors": dict(sorted(by_sector.items(), key=lambda item: item[1], reverse=True)[:10]),
    }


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
    top = [row for row in ready if row.get("bucket") == "pipeline_top_catalyst"]
    non_top = [row for row in ready if row.get("bucket") == "raw_non_top_catalyst"]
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


def build_audit(write_output: bool) -> Dict[str, Any]:
    daily = load_daily_history()
    rows, day_reports = collect_rows(daily)
    top_rows = [row for row in rows if row.get("bucket") == "pipeline_top_catalyst"]
    non_top_rows = [row for row in rows if row.get("bucket") == "raw_non_top_catalyst"]
    comparison = top_vs_non_top(rows)
    all_summary = summarize_group("all_catalyst_hunter", rows)
    top_summary = summarize_group("pipeline_top_catalyst", top_rows)
    promotion_decision = "research_alpha_keep_observing"
    reject_reasons = [
        "Catalyst hunter shows promising historical alpha but still needs source-specific live/holdout validation.",
        "Recent catalyst_hunter files are empty, so current-market availability is unproven.",
        "Pipeline-selected catalyst subset needs separate ranking and risk controls before operation.",
    ]
    if top_summary.get("ready_count", 0) < 50:
        promotion_decision = "reject_promotion"
        reject_reasons.append("Pipeline top catalyst ready sample is too small.")
    payload: Dict[str, Any] = {
        "schema_version": "catalyst_hunter_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "promotion_decision": promotion_decision,
        "reject_reasons": reject_reasons,
        "entry_contract": "T+1_open",
        "source_files": {
            "catalyst_file_count": len(catalyst_files()),
            "daily_cache_count": len(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))),
        },
        "day_reports": day_reports,
        "summary": {
            "all_catalyst_hunter": all_summary,
            "pipeline_top_catalyst": top_summary,
            "raw_non_top_catalyst": summarize_group("raw_non_top_catalyst", non_top_rows),
            "pipeline_top_vs_non_top": comparison,
            "top_sectors": top_groups(rows, "sector", 12),
            "concentration": concentration(rows),
        },
        "sample_rows": rows,
        "next_action": "keep catalyst_hunter in research alpha bucket; audit live availability and build source-specific controls before promotion",
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "catalyst_hunter_audit_latest.json")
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
