#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Catalyst hunter T+1/T+2 replay.

This replay matches the user's original objective: capture a 3%-5% short-term
move in T+1/T+2, while measuring whether drawdown before/without target is
acceptable. It is read-only and writes audit artifacts only.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Sequence

import pandas as pd

from yoga_catalyst_hunter_deep_dive import (
    build_feature_frame,
    finite_float,
    load_basic_history,
    load_daily_history,
    normalize_code,
)
from yoga_catalyst_hunter_shadow import feature_for_code, load_sector_filter, load_selected_rule, score_actual_candidate


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
SCHEMA_VERSION = "catalyst_t1t2_replay_v1"
CATALYST_FILE_RE = re.compile(r"^catalyst_hunter_(\d{8})\.json$")


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def catalyst_files() -> List[str]:
    paths: List[str] = []
    for path in glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_*.json")):
        if CATALYST_FILE_RE.match(os.path.basename(path)):
            paths.append(path)
    return sorted(paths)


def future_rows_for_code(daily: pd.DataFrame, code: str, signal_date: str) -> pd.DataFrame:
    rows = daily[(daily["ts_code"] == code) & (daily["trade_date"] > signal_date)].copy()
    return rows.sort_values("trade_date").head(2).reset_index(drop=True)


def replay_item(item: Dict[str, Any], signal_date: str, daily: pd.DataFrame, bucket: str) -> Dict[str, Any]:
    code = normalize_code(item.get("ts_code") or item.get("code"))
    base: Dict[str, Any] = {
        "signal_date": signal_date,
        "ts_code": code,
        "name": str(item.get("name", "")),
        "bucket": bucket,
        "sector": str(item.get("sector", "")),
        "industry": str(item.get("industry", "")),
        "pct_chg": finite_float(item.get("pct_chg"), 0.0),
        "turnover_rate": finite_float(item.get("turnover_rate"), 0.0),
        "avg_amplitude": finite_float(item.get("avg_amplitude"), 0.0),
        "total_mv_yi": finite_float(item.get("total_mv"), 0.0),
        "sector_chg": finite_float(item.get("sector_chg"), 0.0),
        "entry_contract": "T+1_open",
        "target_window": "T+1_to_T+2",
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

    high_t1 = finite_float(future.iloc[0].get("high"), 0.0)
    low_t1 = finite_float(future.iloc[0].get("low"), 0.0)
    close_t1 = finite_float(future.iloc[0].get("close"), 0.0)
    if len(future) >= 2:
        high_t2 = finite_float(future.iloc[1].get("high"), 0.0)
        low_t2 = finite_float(future.iloc[1].get("low"), 0.0)
        close_t2 = finite_float(future.iloc[1].get("close"), 0.0)
        t2_date = str(future.iloc[1].get("trade_date"))
    else:
        high_t2 = math.nan
        low_t2 = math.nan
        close_t2 = math.nan
        t2_date = ""

    window_high = max(value for value in [high_t1, high_t2] if math.isfinite(value))
    window_low = min(value for value in [low_t1, low_t2] if math.isfinite(value))
    hit_3_t1 = high_t1 >= entry_price * 1.03
    hit_5_t1 = high_t1 >= entry_price * 1.05
    hit_3_t2 = math.isfinite(high_t2) and high_t2 >= entry_price * 1.03
    hit_5_t2 = math.isfinite(high_t2) and high_t2 >= entry_price * 1.05
    close_exit = close_t2 if math.isfinite(close_t2) else close_t1
    return {
        **base,
        "status": "ready" if len(future) >= 2 else "partial",
        "entry_date": str(entry.get("trade_date")),
        "t2_date": t2_date,
        "entry_price": round(entry_price, 4),
        "future_days": int(len(future)),
        "t1_high_return_pct": round((high_t1 / entry_price - 1.0) * 100.0, 4),
        "t2_window_high_return_pct": round((window_high / entry_price - 1.0) * 100.0, 4),
        "t2_window_max_drawdown_pct": round((window_low / entry_price - 1.0) * 100.0, 4),
        "t1_close_return_pct": round((close_t1 / entry_price - 1.0) * 100.0, 4),
        "t2_close_return_pct": round((close_exit / entry_price - 1.0) * 100.0, 4),
        "hit_3pct_t1": bool(hit_3_t1),
        "hit_3pct_t2": bool(hit_3_t1 or hit_3_t2),
        "hit_5pct_t1": bool(hit_5_t1),
        "hit_5pct_t2": bool(hit_5_t1 or hit_5_t2),
        "stop_2pct_t2": bool(window_low <= entry_price * 0.98),
        "stop_3pct_t2": bool(window_low <= entry_price * 0.97),
    }


def collect_rows(daily: pd.DataFrame, features: pd.DataFrame) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    sector_filter = load_sector_filter()
    selected_rule = load_selected_rule()
    for path in catalyst_files():
        data = load_json(path)
        match = CATALYST_FILE_RE.match(os.path.basename(path))
        signal_date = str(data.get("date", "")) or (match.group(1) if match else "")
        candidates = data.get("candidates", [])
        if not isinstance(candidates, list):
            candidates = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            code = normalize_code(item.get("ts_code") or item.get("code"))
            feature = feature_for_code(features, code, signal_date)
            shadow_row = score_actual_candidate(item, feature, sector_filter, selected_rule)
            bucket = "activity_pullback_shadow" if shadow_row.get("shadow_status") == "shadow_ready" else "raw_catalyst"
            replay = replay_item(item, signal_date, daily, bucket)
            replay["shadow_blocks"] = shadow_row.get("blocks", [])
            replay["shadow_status"] = shadow_row.get("shadow_status", "")
            replay["source_file"] = os.path.basename(path)
            rows.append(replay)
    return rows


def numeric_values(rows: List[Dict[str, Any]], key: str) -> List[float]:
    values: List[float] = []
    for row in rows:
        value = row.get(key)
        parsed = finite_float(value, math.nan)
        if math.isfinite(parsed):
            values.append(parsed)
    return values


def summarize_group(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    partial = [row for row in rows if row.get("status") == "partial"]
    t1_returns = numeric_values(ready, "t1_high_return_pct")
    t2_high_returns = numeric_values(ready, "t2_window_high_return_pct")
    t2_drawdowns = numeric_values(ready, "t2_window_max_drawdown_pct")
    t2_close_returns = numeric_values(ready, "t2_close_return_pct")
    return {
        "name": name,
        "total_count": len(rows),
        "ready_count": len(ready),
        "partial_count": len(partial),
        "hit_3pct_t1_rate": round(sum(1 for row in ready if row.get("hit_3pct_t1")) / len(ready), 4) if ready else None,
        "hit_3pct_t2_rate": round(sum(1 for row in ready if row.get("hit_3pct_t2")) / len(ready), 4) if ready else None,
        "hit_5pct_t1_rate": round(sum(1 for row in ready if row.get("hit_5pct_t1")) / len(ready), 4) if ready else None,
        "hit_5pct_t2_rate": round(sum(1 for row in ready if row.get("hit_5pct_t2")) / len(ready), 4) if ready else None,
        "stop_2pct_t2_rate": round(sum(1 for row in ready if row.get("stop_2pct_t2")) / len(ready), 4) if ready else None,
        "stop_3pct_t2_rate": round(sum(1 for row in ready if row.get("stop_3pct_t2")) / len(ready), 4) if ready else None,
        "avg_t1_high_return_pct": round(sum(t1_returns) / len(t1_returns), 4) if t1_returns else None,
        "avg_t2_window_high_return_pct": round(sum(t2_high_returns) / len(t2_high_returns), 4) if t2_high_returns else None,
        "avg_t2_window_max_drawdown_pct": round(sum(t2_drawdowns) / len(t2_drawdowns), 4) if t2_drawdowns else None,
        "avg_t2_close_return_pct": round(sum(t2_close_returns) / len(t2_close_returns), 4) if t2_close_returns else None,
    }


def group_by(rows: List[Dict[str, Any]], key: str) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        value = str(row.get(key, "") or "UNKNOWN")
        result.setdefault(value, []).append(row)
    return result


def top_groups(rows: List[Dict[str, Any]], key: str, min_ready: int, limit: int) -> Dict[str, Dict[str, Any]]:
    summaries: List[Dict[str, Any]] = []
    for name, group_rows in group_by(rows, key).items():
        summary = summarize_group(name, group_rows)
        if int(summary.get("ready_count", 0) or 0) >= min_ready:
            summaries.append(summary)
    summaries.sort(key=lambda item: float(item.get("hit_3pct_t2_rate") or -1.0), reverse=True)
    return {str(item["name"]): item for item in summaries[:limit]}


def build_replay() -> Dict[str, Any]:
    daily = load_daily_history()
    basic = load_basic_history()
    features = build_feature_frame(daily, basic)
    selected_rule = load_selected_rule()
    rows = collect_rows(daily, features)
    shadow_rows = [row for row in rows if row.get("bucket") == "activity_pullback_shadow"]
    raw_rows = [row for row in rows if row.get("bucket") == "raw_catalyst"]
    overall = summarize_group("all_catalyst_hunter_t1t2", rows)
    shadow = summarize_group("activity_pullback_shadow_t1t2", shadow_rows)
    operation_decision = "shadow_only_keep_observing"
    reject_reasons = [
        "T+1/T+2 replay is promising but must be validated live before operation.",
        "Shadow profile may over-filter and needs live availability acceptance.",
        "Old YOGA mixed chain remains frozen; this artifact cannot authorize BUY/WATCH.",
    ]
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "entry_contract": "T+1_open",
        "target_window": "T+1_to_T+2",
        "target_return_pct": [3.0, 5.0],
        "max_pre_target_drawdown_pct": 3.0,
        "operation_decision": operation_decision,
        "reject_reasons": reject_reasons,
        "selected_rule": selected_rule.get("rule", {}),
        "selected_summary": shadow,
        "selected_rule_evidence": {
            "source": selected_rule.get("source", ""),
            "audit_evidence": selected_rule.get("evidence", {}),
            "split_evidence": selected_rule.get("split_evidence", {}),
            "sector_guard": selected_rule.get("sector_guard", {}),
        },
        "source_files": {
            "catalyst_file_count": len(catalyst_files()),
            "daily_cache_count": len(glob.glob(os.path.join(TRACK_PATH, "daily_cache", "daily_*.pkl"))),
            "daily_basic_cache_count": len(glob.glob(os.path.join(TRACK_PATH, "sbvb_cache", "daily_basic_*.pkl"))),
        },
        "summary": {
            "all_catalyst_hunter": overall,
            "activity_pullback_shadow": shadow,
            "raw_non_shadow_catalyst": summarize_group("raw_non_shadow_catalyst_t1t2", raw_rows),
            "top_sectors_by_3pct_t2": top_groups(rows, "sector", 8, 12),
            "top_industries_by_3pct_t2": top_groups(rows, "industry", 8, 12),
        },
        "sample_rows": rows,
        "next_action": "run isolated catalyst_hunter shadow live; accept only after T+1/T+2 target and drawdown gates pass",
    }
    return payload


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Replay catalyst_hunter against T+1/T+2 target contract.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(list(argv))
    payload = build_replay()
    if not args.dry_run:
        out_path = os.path.join(TRACK_PATH, "catalyst_t1t2_replay_latest.json")
        write_json_atomic(out_path, payload)
        payload["output_path"] = out_path
    print(
        json.dumps(
            {
                "operation_decision": payload["operation_decision"],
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
