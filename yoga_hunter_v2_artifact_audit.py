#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hunter_v2 artifact readiness audit.

This script checks whether existing intraday and tail Hunter artifacts contain
enough signal-time fields to support a leak-free T+1/T+2 replay. It is read-only
except for its audit artifact.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
INTRADAY_HUNTER_PATH: str = os.path.join(TRACK_PATH, "intraday_hunter")
SCHEMA_VERSION: str = "hunter_v2_artifact_audit_v1"


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def dated_files(path_pattern: str) -> List[str]:
    return sorted(glob.glob(path_pattern))


def required_field_report(rows: Sequence[Mapping[str, Any]], required_fields: Sequence[str]) -> Dict[str, Any]:
    total_count: int = len(rows)
    field_counts: Dict[str, int] = {}
    missing_counts: Dict[str, int] = {}
    for field in required_fields:
        present_count: int = 0
        for row in rows:
            value: Any = row.get(field)
            if value not in (None, "", []):
                present_count += 1
        field_counts[field] = present_count
        missing_counts[field] = total_count - present_count
    return {
        "total_count": total_count,
        "field_present_counts": field_counts,
        "field_missing_counts": missing_counts,
        "complete_count": sum(1 for row in rows if all(row.get(field) not in (None, "", []) for field in required_fields)),
    }


def collect_discoveries() -> Dict[str, Any]:
    discovery_files: List[str] = dated_files(os.path.join(INTRADAY_HUNTER_PATH, "discoveries_*.json"))
    rows: List[Dict[str, Any]] = []
    scan_rows: List[Dict[str, Any]] = []
    for path in discovery_files:
        data: Dict[str, Any] = load_json(path)
        date_text: str = str(data.get("date", ""))
        for item in data.get("discoveries", []):
            if isinstance(item, dict):
                rows.append({**item, "date": date_text, "source_file": os.path.basename(path)})
        for item in data.get("scans", []):
            if isinstance(item, dict):
                scan_rows.append({**item, "date": date_text, "source_file": os.path.basename(path)})
    report: Dict[str, Any] = required_field_report(
        rows,
        ["date", "sector_code", "sector_name", "pct", "net_inflow", "score", "discovered_at"],
    )
    sector_day_counts: Dict[str, int] = {}
    for row in rows:
        key: str = f"{row.get('date', '')}:{row.get('sector_name', '')}"
        sector_day_counts[key] = sector_day_counts.get(key, 0) + 1
    recurring_count: int = sum(1 for count in sector_day_counts.values() if count >= 2)
    return {
        "file_count": len(discovery_files),
        "discovery_report": report,
        "scan_count": len(scan_rows),
        "sector_same_day_duplicate_count": recurring_count,
        "recurrence_observable": False,
        "recurrence_note": "scans record newly found sectors, not repeated confirmations of the same sector anomaly",
        "sample_rows": rows[:20],
    }


def collect_intraday_signals() -> Dict[str, Any]:
    signal_files: List[str] = dated_files(os.path.join(INTRADAY_HUNTER_PATH, "signals_*.json"))
    pullback_files: List[str] = dated_files(os.path.join(INTRADAY_HUNTER_PATH, "pullback_pool_*.json"))
    signal_rows: List[Dict[str, Any]] = []
    pullback_rows: List[Dict[str, Any]] = []
    for path in signal_files:
        data: Dict[str, Any] = load_json(path)
        date_text: str = str(data.get("date", ""))
        for item in data.get("signals", []):
            if isinstance(item, dict):
                signal_rows.append({**item, "date": date_text, "source_file": os.path.basename(path)})
    for path in pullback_files:
        data = load_json(path)
        date_text = str(data.get("date", ""))
        for item in data.get("pool", []):
            if isinstance(item, dict):
                pullback_rows.append({**item, "date": date_text, "source_file": os.path.basename(path)})
    return {
        "signal_file_count": len(signal_files),
        "pullback_file_count": len(pullback_files),
        "signal_report": required_field_report(
            signal_rows,
            ["date", "ts_code", "sector", "trigger_price", "trigger_time", "pullback_pct", "active_buy_pct"],
        ),
        "pullback_report": required_field_report(
            pullback_rows,
            ["date", "ts_code", "sector", "open_price", "high_price", "current_price", "active_buy_pct", "added_at", "status"],
        ),
        "sample_signals": signal_rows[:20],
        "sample_pullback_rows": pullback_rows[:20],
    }


def collect_tail_hunter() -> Dict[str, Any]:
    candidate_files: List[str] = dated_files(os.path.join(TRACK_PATH, "hunter_candidates_*.json"))
    plan_files: List[str] = dated_files(os.path.join(TRACK_PATH, "hunter_plan_202*.json"))
    candidate_rows: List[Dict[str, Any]] = []
    plan_rows: List[Dict[str, Any]] = []
    for path in candidate_files:
        data: Dict[str, Any] = load_json(path)
        date_text: str = str(data.get("date", ""))
        for item in data.get("candidates", []):
            if isinstance(item, dict):
                candidate_rows.append({**item, "date": date_text, "source_file": os.path.basename(path)})
    for path in plan_files:
        data = load_json(path)
        signal_date: str = os.path.basename(path).replace("hunter_plan_", "").replace(".json", "")
        for item in data.get("picks", []):
            if isinstance(item, dict):
                plan_rows.append(
                    {
                        **item,
                        "signal_date": signal_date,
                        "plan_date": str(data.get("plan_date", "")),
                        "env_score": data.get("env_score"),
                        "source_file": os.path.basename(path),
                    }
                )
    candidate_report: Dict[str, Any] = required_field_report(
        candidate_rows,
        ["date", "ts_code", "name", "close_price", "entry_zone", "stop_loss", "target", "hold_days"],
    )
    missing_signal_time_fields: List[str] = [
        "generated_at",
        "sector",
        "intraday_discovery_time",
        "sector_anomaly_count",
        "sector_strength_score",
        "stock_relative_strength",
        "vwap_position",
        "late_volume_ratio",
        "five_min_momentum",
        "tail_return_pct",
        "upper_shadow_ratio",
        "fund_flow_score",
        "large_order_acceptance",
        "index_tail_risk",
    ]
    return {
        "candidate_file_count": len(candidate_files),
        "plan_file_count": len(plan_files),
        "candidate_report": candidate_report,
        "plan_pick_report": required_field_report(
            plan_rows,
            ["signal_date", "plan_date", "ts_code", "name", "today_close", "entry_zone_low", "entry_zone_high", "stop_loss", "target"],
        ),
        "missing_signal_time_fields": missing_signal_time_fields,
        "sample_candidates": candidate_rows[:20],
        "sample_plan_picks": plan_rows[:20],
    }


def build_readiness_decision(
    discoveries: Mapping[str, Any],
    intraday_signals: Mapping[str, Any],
    tail_hunter: Mapping[str, Any],
) -> Dict[str, Any]:
    signal_count: int = int(intraday_signals["signal_report"]["total_count"])
    pullback_count: int = int(intraday_signals["pullback_report"]["total_count"])
    tail_candidate_count: int = int(tail_hunter["candidate_report"]["total_count"])
    complete_tail_count: int = int(tail_hunter["candidate_report"]["complete_count"])
    blockers: List[str] = []
    if signal_count == 0:
        blockers.append("intraday_hunter has no signals_YYYYMMDD artifacts")
    if pullback_count == 0:
        blockers.append("intraday_hunter has no pullback_pool_YYYYMMDD artifacts")
    if not bool(discoveries.get("recurrence_observable")):
        blockers.append("sector anomaly recurrence is not observable from current discovery artifacts")
    if tail_candidate_count == 0:
        blockers.append("tail Hunter has no candidate artifacts")
    if complete_tail_count != tail_candidate_count:
        blockers.append("tail Hunter candidate rows are not all complete on saved plan fields")
    blockers.extend(
        [
            "tail Hunter does not persist 5m momentum snapshot used before AI",
            "tail Hunter does not persist fund-flow and structure feature snapshot used before AI",
            "tail Hunter plan lacks generated_at or tail confirmation time",
            "tail Hunter candidates cannot be joined to intraday discoveries by stock-level sector state",
            "VWAP/reference-level status is not persisted",
            "large-order acceptance is not persisted",
            "index tail risk is not persisted",
        ]
    )
    can_replay: bool = not blockers
    return {
        "can_build_hunter_v2_replay": can_replay,
        "operation_decision": "collector_gap_do_not_replay" if not can_replay else "ready_to_build_read_only_replay",
        "blockers": blockers,
        "next_action": "add a shadow collector for signal-time intraday and tail snapshots before replay"
        if not can_replay
        else "build hunter_v2 read-only replay",
    }


def build_audit() -> Dict[str, Any]:
    discoveries: Dict[str, Any] = collect_discoveries()
    intraday_signals: Dict[str, Any] = collect_intraday_signals()
    tail_hunter: Dict[str, Any] = collect_tail_hunter()
    readiness: Dict[str, Any] = build_readiness_decision(discoveries, intraday_signals, tail_hunter)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_artifact_audit",
        "strategy": "hunter_v2",
        "operation_decision": readiness["operation_decision"],
        "can_build_hunter_v2_replay": readiness["can_build_hunter_v2_replay"],
        "blockers": readiness["blockers"],
        "next_action": readiness["next_action"],
        "required_replay_fields": [
            "trade_date",
            "ts_code",
            "name",
            "sector",
            "intraday_discovery_time",
            "sector_anomaly_count",
            "sector_strength_score",
            "stock_relative_strength",
            "vwap_position",
            "late_volume_ratio",
            "five_min_momentum",
            "tail_return_pct",
            "upper_shadow_ratio",
            "fund_flow_score",
            "large_order_acceptance",
            "index_tail_risk",
        ],
        "artifacts": {
            "intraday_discoveries": discoveries,
            "intraday_signals": intraday_signals,
            "tail_hunter": tail_hunter,
        },
    }


def main(argv: Sequence[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Audit hunter_v2 replay artifact readiness.")
    parser.add_argument("--dry-run", action="store_true")
    args: argparse.Namespace = parser.parse_args(list(argv))
    payload: Dict[str, Any] = build_audit()
    if not args.dry_run:
        out_path: str = os.path.join(TRACK_PATH, "hunter_v2_artifact_audit_latest.json")
        write_json_atomic(out_path, payload)
        payload["output_path"] = out_path
    print(
        json.dumps(
            {
                "operation_decision": payload["operation_decision"],
                "can_build_hunter_v2_replay": payload["can_build_hunter_v2_replay"],
                "blockers": payload["blockers"],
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
