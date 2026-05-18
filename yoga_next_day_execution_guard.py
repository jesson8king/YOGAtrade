#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Record next-day execution evidence for data ports and catalyst_hunter."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
DB_PATH = TRACK_PATH / "scheduler.db"
SCHEMA_VERSION = "yoga_next_day_execution_guard_v1"
CATALYST_SHADOW_CHECKPOINT = "2001"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build YOGA next-day execution guard evidence.")
    parser.add_argument("--date", required=False)
    parser.add_argument("--checkpoint", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(argv)


def current_date_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def current_checkpoint() -> str:
    return datetime.now().strftime("%H%M")


def checkpoint_minutes(checkpoint: str) -> int:
    digits = "".join(char for char in str(checkpoint) if char.isdigit())
    if len(digits) == 3:
        digits = f"0{digits}"
    if len(digits) < 4:
        raise ValueError(f"checkpoint must contain HHMM digits: {checkpoint}")
    normalized = digits[:4]
    hour = int(normalized[:2])
    minute = int(normalized[2:4])
    if hour > 23 or minute > 59:
        raise ValueError(f"checkpoint must be valid HHMM: {checkpoint}")
    return hour * 60 + minute


def load_json_object(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def read_jsonl_objects(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as file_obj:
        for line in file_obj:
            text = line.strip()
            if not text:
                continue
            data = json.loads(text)
            if isinstance(data, dict):
                rows.append(data)
    return rows


def scheduler_rows(date_key: str) -> list[dict[str, Any]]:
    if not DB_PATH.exists():
        return []
    methods = (
        "s7-catalyst",
        "catalyst-shadow",
        "catalyst-t1t2-replay",
        "catalyst-walk-forward",
        "sbvb-shadow",
        "distill-verify",
    )
    query = """
        select date, task_name, engine, method, schedule_time, status, started_at, finished_at, exit_code, error
        from task_runs
        where date = ? and method in (?, ?, ?, ?, ?, ?)
        order by schedule_time, method
    """
    with sqlite3.connect(str(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(query, (date_key, *methods)).fetchall()
    return [dict(row) for row in rows]


def build_data_port_section(date_key: str) -> dict[str, Any]:
    report_path = TRACK_PATH / f"daily_market_data_port_summary_{date_key}.json"
    audit_path = TRACK_PATH / f"daily_market_data_port_summary_{date_key}.jsonl"
    report = load_json_object(report_path) if report_path.exists() else {}
    audit_rows = read_jsonl_objects(audit_path)
    windows = [str(row.get("observer_window", "")) for row in audit_rows if isinstance(row, dict)]
    return {
        "report_path": str(report_path),
        "audit_path": str(audit_path),
        "report_exists": report_path.exists(),
        "audit_row_count": len(audit_rows),
        "observer_windows": windows,
        "latest_generated_at": report.get("generated_at"),
        "latest_summary": report.get("summary", {}),
    }


def build_s7_section(date_key: str) -> dict[str, Any]:
    artifact_path = TRACK_PATH / f"catalyst_hunter_{date_key}.json"
    artifact = load_json_object(artifact_path) if artifact_path.exists() else {}
    candidates = artifact.get("candidates", [])
    candidate_count = len(candidates) if isinstance(candidates, list) else None
    guard_rows = []
    guard_log = BASE_PATH / "logs" / "s7_catalyst_guard.jsonl"
    for row in read_jsonl_objects(guard_log):
        if str(row.get("date", "")) == date_key:
            guard_rows.append(row)
    return {
        "artifact_path": str(artifact_path),
        "artifact_exists": artifact_path.exists(),
        "generated_at": artifact.get("generated_at"),
        "candidate_count": candidate_count,
        "count_field": artifact.get("count"),
        "guard_log": str(guard_log),
        "guard_event_count": len(guard_rows),
        "guard_latest": guard_rows[-1] if guard_rows else {},
    }


def build_catalyst_shadow_section(date_key: str) -> dict[str, Any]:
    shadow_path = TRACK_PATH / f"catalyst_hunter_shadow_{date_key}.json"
    walk_path = TRACK_PATH / "catalyst_walk_forward_latest.json"
    shadow = load_json_object(shadow_path) if shadow_path.exists() else {}
    walk = load_json_object(walk_path) if walk_path.exists() else {}
    summary = shadow.get("summary", {}) if isinstance(shadow.get("summary", {}), dict) else {}
    return {
        "shadow_path": str(shadow_path),
        "shadow_exists": shadow_path.exists(),
        "shadow_generated_at": shadow.get("generated_at"),
        "shadow_summary": summary,
        "scheduler_due_checkpoint": CATALYST_SHADOW_CHECKPOINT,
        "walk_forward_path": str(walk_path),
        "walk_forward_generated_at": walk.get("generated_at"),
        "walk_forward_decision": walk.get("operation_decision"),
        "walk_forward_summary": walk.get("summary", {}),
    }


def find_method_row(rows: list[dict[str, Any]], method: str) -> dict[str, Any]:
    matches = [row for row in rows if str(row.get("method", "")) == method]
    return matches[-1] if matches else {}


def build_sbvb_section(date_key: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    log_path = TRACK_PATH / f"sbvb_log_{date_key}.json"
    sector_path = TRACK_PATH / f"sector_rotation_{date_key}.json"
    sbvb = load_json_object(log_path) if log_path.exists() else {}
    counters = sbvb.get("counters", {}) if isinstance(sbvb.get("counters", {}), dict) else {}
    return {
        "scheduler_row": find_method_row(rows, "sbvb-shadow"),
        "log_path": str(log_path),
        "log_exists": log_path.exists(),
        "sector_rotation_path": str(sector_path),
        "sector_rotation_exists": sector_path.exists(),
        "generated_at": sbvb.get("generated_at"),
        "candidate_count": counters.get("candidate_count"),
        "near_miss_count": counters.get("near_miss_count"),
    }


def build_distill_section(date_key: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "scheduler_row": find_method_row(rows, "distill-verify"),
    }


def decide_next_actions(
    checkpoint: str,
    data_port: dict[str, Any],
    s7: dict[str, Any],
    shadow: dict[str, Any],
    sbvb: dict[str, Any],
    distill: dict[str, Any],
) -> list[str]:
    actions: list[str] = []
    if not data_port["report_exists"]:
        actions.append("verify_data_port_observer_launchd_or_run_status_script")
    if int(data_port["audit_row_count"]) < 2:
        actions.append("wait_for_or_investigate_two_data_port_checkpoints")
    if not s7["artifact_exists"]:
        actions.append("verify_s7_guard_after_2307_or_run_s7_status_script")
    elif not s7["candidate_count"]:
        actions.append("diagnose_strategy_s7_catalyst_data_source_or_filters")
    if not shadow["shadow_exists"]:
        if checkpoint_minutes(checkpoint) < checkpoint_minutes(CATALYST_SHADOW_CHECKPOINT):
            actions.append("wait_for_catalyst_shadow_2001")
        else:
            actions.append("verify_catalyst_shadow_scheduler")
    sbvb_row = sbvb.get("scheduler_row", {})
    if sbvb_row and str(sbvb_row.get("status", "")) == "BLOCKED":
        actions.append("verify_sbvb_sector_rotation_dependency")
    if sbvb["sector_rotation_exists"] and not sbvb["log_exists"]:
        actions.append("verify_sbvb_shadow_after_sector_rotation")
    distill_row = distill.get("scheduler_row", {})
    if distill_row and str(distill_row.get("status", "")) == "FAILED":
        actions.append("investigate_distill_verify_failure")
    return actions


def build_report(date_key: str, checkpoint: str) -> dict[str, Any]:
    rows = scheduler_rows(date_key)
    data_port = build_data_port_section(date_key)
    s7 = build_s7_section(date_key)
    shadow = build_catalyst_shadow_section(date_key)
    sbvb = build_sbvb_section(date_key, rows)
    distill = build_distill_section(date_key, rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "date": date_key,
        "checkpoint": checkpoint,
        "mode": "evidence_only",
        "production_behavior_changed": False,
        "must_not_trade": True,
        "must_not_alert": True,
        "data_port": data_port,
        "s7_catalyst": s7,
        "catalyst_shadow": shadow,
        "sbvb_shadow": sbvb,
        "distill_verify": distill,
        "scheduler_rows": rows,
        "next_actions": decide_next_actions(checkpoint, data_port, s7, shadow, sbvb, distill),
    }


def write_report(report: dict[str, Any], date_key: str) -> Path:
    TRACK_PATH.mkdir(parents=True, exist_ok=True)
    output_path = TRACK_PATH / f"yoga_next_day_execution_guard_{date_key}.json"
    audit_path = TRACK_PATH / f"yoga_next_day_execution_guard_{date_key}.jsonl"
    tmp_path = output_path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as file_obj:
        json.dump(report, file_obj, ensure_ascii=False, indent=2, sort_keys=True)
    tmp_path.replace(output_path)
    with audit_path.open("a", encoding="utf-8") as file_obj:
        file_obj.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")
    return output_path


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    date_key = str(args.date or current_date_key())
    checkpoint = str(args.checkpoint or current_checkpoint())
    report = build_report(date_key, checkpoint)
    output_path = write_report(report, date_key) if bool(args.write) else Path("")
    print(
        json.dumps(
            {
                "date": report["date"],
                "checkpoint": report["checkpoint"],
                "data_port": {
                    "report_exists": report["data_port"]["report_exists"],
                    "audit_row_count": report["data_port"]["audit_row_count"],
                    "observer_windows": report["data_port"]["observer_windows"],
                },
                "s7_catalyst": {
                    "artifact_exists": report["s7_catalyst"]["artifact_exists"],
                    "candidate_count": report["s7_catalyst"]["candidate_count"],
                    "guard_event_count": report["s7_catalyst"]["guard_event_count"],
                },
                "catalyst_shadow": {
                    "shadow_exists": report["catalyst_shadow"]["shadow_exists"],
                    "walk_forward_decision": report["catalyst_shadow"]["walk_forward_decision"],
                },
                "sbvb_shadow": {
                    "log_exists": report["sbvb_shadow"]["log_exists"],
                    "sector_rotation_exists": report["sbvb_shadow"]["sector_rotation_exists"],
                    "scheduler_status": report["sbvb_shadow"]["scheduler_row"].get("status"),
                },
                "distill_verify": {
                    "scheduler_status": report["distill_verify"]["scheduler_row"].get("status"),
                    "scheduler_error": report["distill_verify"]["scheduler_row"].get("error"),
                },
                "next_actions": report["next_actions"],
                "output_path": str(output_path),
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
