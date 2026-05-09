#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit AI Gate decision logs and attribution readiness.

Existing historical AI Gate logs may not contain stock identifiers. When that
happens, this audit explicitly rejects promotion because action-path replay is
not possible without ts_code-level attribution.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Sequence


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
AI_GATE_LOG_DIR = os.path.join(TRACK_PATH, "ai_gate_logs")


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as file_obj:
        for line in file_obj:
            if not line.strip():
                continue
            data = json.loads(line)
            if isinstance(data, dict):
                data["source_file"] = os.path.basename(path)
                rows.append(data)
    return rows


def write_json(path: str, payload: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)


def collect_logs() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(AI_GATE_LOG_DIR, "ai_gate_*.jsonl"))):
        rows.extend(load_jsonl(path))
    return rows


def count_by(rows: List[Dict[str, Any]], key: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for row in rows:
        value = str(row.get(key, "") or "UNKNOWN")
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def has_attribution(row: Dict[str, Any]) -> bool:
    return bool(str(row.get("ts_code", "") or "").strip())


def build_audit(write_output: bool) -> Dict[str, Any]:
    rows = collect_logs()
    attributed = [row for row in rows if has_attribution(row)]
    unattributed = [row for row in rows if not has_attribution(row)]
    action_changing = [
        row
        for row in rows
        if str(row.get("decision", "")) in ("AUTO_PASS", "AUTO_REJECT", "BUDGET_BLOCK")
    ]
    attributed_action_changing = [row for row in action_changing if has_attribution(row)]
    attribution_ready = len(rows) > 0 and len(unattributed) == 0
    action_replay_ready = len(action_changing) > 0 and len(attributed_action_changing) == len(action_changing)
    if not attribution_ready:
        promotion_decision = "reject_promotion_unattributed_logs"
    elif not action_replay_ready:
        promotion_decision = "observe_no_action_changing_samples"
    else:
        promotion_decision = "ready_for_action_replay"
    payload: Dict[str, Any] = {
        "schema_version": "ai_gate_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_log_audit",
        "promotion_decision": promotion_decision,
        "reject_reasons": [
            "Historical AI Gate logs lack ts_code/name attribution, so stock-level replay is impossible.",
            "AI Gate can alter action or routing; it must not be promoted until action-changing samples are replayable.",
        ] if not attribution_ready else [],
        "log_summary": {
            "log_file_count": len(glob.glob(os.path.join(AI_GATE_LOG_DIR, "ai_gate_*.jsonl"))),
            "row_count": len(rows),
            "attributed_row_count": len(attributed),
            "unattributed_row_count": len(unattributed),
            "action_changing_count": len(action_changing),
            "attributed_action_changing_count": len(attributed_action_changing),
            "decision_counts": count_by(rows, "decision"),
            "source_file_counts": count_by(rows, "source_file"),
        },
        "required_fix": [
            "Write ts_code, name, scenario, prefilter_score, confluence_count, and suggested_action into every AI Gate log row.",
            "Replay AUTO_PASS/AUTO_REJECT/BUDGET_BLOCK against T+1/T+3/T+5 after at least 20 attributed action-changing samples.",
        ],
        "sample_rows": rows[:20],
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "ai_gate_audit_latest.json")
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
                "log_summary": payload["log_summary"],
                "required_fix": payload["required_fix"],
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
