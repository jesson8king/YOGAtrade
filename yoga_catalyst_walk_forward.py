#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Catalyst hunter walk-forward acceptance monitor.

This script evaluates only out-of-sample shadow observations created after the
selected catalyst rule was introduced. It remains shadow-only and cannot
authorize trading by itself.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Sequence, Set


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
OUT_PATH = os.path.join(TRACK_PATH, "catalyst_walk_forward_latest.json")
SCHEMA_VERSION = "catalyst_walk_forward_v1"
SHADOW_FILE_RE = re.compile(r"^catalyst_hunter_shadow_(\d{8})\.json$")
MIN_READY_FOR_PROMOTION_DISCUSSION = 20
MIN_LIVE_DATES = 8
MIN_HIT_3_T2_RATE = 0.70
MAX_STOP_3_T2_RATE = 0.20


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


def shadow_files() -> List[str]:
    paths: List[str] = []
    for path in glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_shadow_*.json")):
        if SHADOW_FILE_RE.match(os.path.basename(path)):
            paths.append(path)
    return sorted(paths)


def live_shadow_keys() -> Set[str]:
    keys: Set[str] = set()
    for path in shadow_files():
        data = load_json(path)
        date_str = str(data.get("date", ""))
        for item in data.get("candidates", []):
            if not isinstance(item, dict):
                continue
            code = str(item.get("ts_code", ""))
            if date_str and code:
                keys.add(f"{date_str}|{code}")
    return keys


def replay_rows_for_keys(keys: Set[str]) -> List[Dict[str, Any]]:
    path = os.path.join(TRACK_PATH, "catalyst_t1t2_replay_latest.json")
    if not os.path.exists(path):
        return []
    replay = load_json(path)
    rows: List[Dict[str, Any]] = []
    for row in replay.get("sample_rows", []):
        if not isinstance(row, dict):
            continue
        key = f"{row.get('signal_date')}|{row.get('ts_code')}"
        if key in keys:
            rows.append(row)
    return rows


def summarize(rows: List[Dict[str, Any]], live_dates: List[str], live_signal_count: int) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    pending = max(live_signal_count - len(ready), 0)
    if not ready:
        return {
            "live_signal_count": live_signal_count,
            "ready_count": 0,
            "pending_count": pending,
            "live_date_count": len(live_dates),
            "live_date_range": [live_dates[0], live_dates[-1]] if live_dates else [],
            "hit_3pct_t2_rate": None,
            "hit_5pct_t2_rate": None,
            "stop_3pct_t2_rate": None,
        }
    return {
        "live_signal_count": live_signal_count,
        "ready_count": len(ready),
        "pending_count": pending,
        "live_date_count": len(live_dates),
        "live_date_range": [live_dates[0], live_dates[-1]] if live_dates else [],
        "hit_3pct_t2_rate": round(sum(1 for row in ready if row.get("hit_3pct_t2")) / len(ready), 4),
        "hit_5pct_t2_rate": round(sum(1 for row in ready if row.get("hit_5pct_t2")) / len(ready), 4),
        "stop_2pct_t2_rate": round(sum(1 for row in ready if row.get("stop_2pct_t2")) / len(ready), 4),
        "stop_3pct_t2_rate": round(sum(1 for row in ready if row.get("stop_3pct_t2")) / len(ready), 4),
        "avg_t2_high_return_pct": round(
            sum(float(row.get("t2_window_high_return_pct", 0.0) or 0.0) for row in ready) / len(ready),
            4,
        ),
        "avg_t2_close_return_pct": round(
            sum(float(row.get("t2_close_return_pct", 0.0) or 0.0) for row in ready) / len(ready),
            4,
        ),
    }


def acceptance_decision(summary: Dict[str, Any]) -> str:
    ready_count = int(summary.get("ready_count", 0) or 0)
    live_date_count = int(summary.get("live_date_count", 0) or 0)
    hit_3 = summary.get("hit_3pct_t2_rate")
    stop_3 = summary.get("stop_3pct_t2_rate")
    if ready_count < MIN_READY_FOR_PROMOTION_DISCUSSION or live_date_count < MIN_LIVE_DATES:
        return "continue_shadow_insufficient_live_samples"
    if hit_3 is None or stop_3 is None:
        return "continue_shadow_no_ready_outcomes"
    if float(hit_3) >= MIN_HIT_3_T2_RATE and float(stop_3) <= MAX_STOP_3_T2_RATE:
        return "eligible_for_promotion_discussion_not_trade"
    return "continue_shadow_or_reject_rule"


def build_report() -> Dict[str, Any]:
    keys = live_shadow_keys()
    live_dates = sorted(set(key.split("|", 1)[0] for key in keys))
    rows = replay_rows_for_keys(keys)
    summary = summarize(rows, live_dates, len(keys))
    decision = acceptance_decision(summary)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "walk_forward_shadow_acceptance",
        "operation_decision": decision,
        "acceptance_thresholds": {
            "min_ready_for_promotion_discussion": MIN_READY_FOR_PROMOTION_DISCUSSION,
            "min_live_dates": MIN_LIVE_DATES,
            "min_hit_3pct_t2_rate": MIN_HIT_3_T2_RATE,
            "max_stop_3pct_t2_rate": MAX_STOP_3_T2_RATE,
        },
        "summary": summary,
        "shadow_file_count": len(shadow_files()),
        "live_keys": sorted(keys),
        "sample_rows": rows,
        "next_action": "continue live shadow until thresholds pass; this artifact cannot authorize trades",
    }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Evaluate catalyst_hunter walk-forward shadow acceptance.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(list(argv))
    payload = build_report()
    if not args.dry_run:
        write_json_atomic(OUT_PATH, payload)
        payload["output_path"] = OUT_PATH
    print(
        json.dumps(
            {
                "operation_decision": payload["operation_decision"],
                "acceptance_thresholds": payload["acceptance_thresholds"],
                "summary": payload["summary"],
                "shadow_file_count": payload["shadow_file_count"],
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
