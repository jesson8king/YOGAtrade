#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build the read-only Phase 2.5 double-read reconciliation skeleton.

The script reads local track/log artifacts only. It does not call KPL,
Tushare, AI Gate, stock_pipeline, or production clients.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from yoga_data_port_registry import get_port_capability_by_family


JsonDict = Dict[str, Any]

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"

ALLOWED_PORTS: Tuple[str, ...] = (
    "market_emotion_now",
    "limitup_ecology_now",
    "sector_strength_now",
    "truth_t1_reconcile",
)
FORBIDDEN_PORTS: Tuple[str, ...] = (
    "theme_heat_now",
    "auction_snapshot_now",
    "dragon_tiger_snapshot_now",
    "market_macro_now",
)
PIPELINE_PORTS: Tuple[str, ...] = ("limitup_ecology_now", "sector_strength_now")


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path: Path) -> JsonDict:
    if not path.exists():
        raise FileNotFoundError(f"required Phase 2.5 input is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def write_json(path: Path, payload: JsonDict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def parse_args(argv: List[str]) -> str:
    if len(argv) == 2 and argv[1] == "build":
        return today_compact()
    if len(argv) == 4 and argv[1] == "build" and argv[2] == "--date":
        report_date = argv[3]
        if not re.fullmatch(r"\d{8}", report_date):
            raise ValueError("--date must use YYYYMMDD format")
        return report_date
    raise ValueError("usage: python3 yoga_phase25_double_read.py build [--date YYYYMMDD]")


def intraday_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_permission_report_{report_date}.intraday.json"


def replay_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_envelope_replay_{report_date}.json"


def monitor_path() -> Path:
    return LOG_PATH / "kpl_full_monitor.jsonl"


def signal_tracking_path(report_date: str) -> Path:
    return TRACK_PATH / f"signal_tracking_{report_date}.json"


def output_path(report_date: str) -> Path:
    return TRACK_PATH / f"yoga_phase25_double_read_{report_date}.json"


def load_optional_json(path: Path) -> JsonDict | None:
    if not path.exists():
        return None
    return read_json(path)


def increment_count(counts: JsonDict, key: str) -> None:
    counts[key] = int(counts.get(key, 0)) + 1


def permission_counts_for_items(items: List[JsonDict]) -> JsonDict:
    counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
    for item in items:
        envelope = item.get("data_permission", {})
        permission = "UNKNOWN"
        if isinstance(envelope, dict):
            permission = str(envelope.get("permission", "UNKNOWN"))
        if permission not in counts:
            permission = "UNKNOWN"
        increment_count(counts, permission)
    return counts


def ok_stats_for_items(items: List[JsonDict]) -> JsonDict:
    sample_count = 0
    ok_count = 0
    for item in items:
        sample = item.get("monitor_sample", {})
        if not isinstance(sample, dict):
            continue
        sample_count += 1
        if bool(sample.get("ok", False)):
            ok_count += 1
    ok_ratio = round(ok_count / sample_count, 4) if sample_count > 0 else 0.0
    return {"sample_count": sample_count, "ok_count": ok_count, "ok_ratio": ok_ratio}


def p3_component_count_for_items(items: List[JsonDict]) -> int:
    total = 0
    for item in items:
        envelope = item.get("data_permission", {})
        if isinstance(envelope, dict) and bool(envelope.get("p3_component_eligible", False)):
            total += 1
    return total


def group_cycle_items_by_port(cycle: JsonDict) -> Dict[str, List[JsonDict]]:
    grouped: Dict[str, List[JsonDict]] = {}
    raw_items = cycle.get("items", [])
    if not isinstance(raw_items, list):
        return grouped
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        envelope = raw_item.get("data_permission", {})
        if not isinstance(envelope, dict):
            continue
        family = str(envelope.get("family", ""))
        capability_id = get_port_capability_by_family(family).capability_id
        grouped.setdefault(capability_id, []).append(raw_item)
    return grouped


def build_port_cycle_summary(cycle: JsonDict, port_id: str) -> JsonDict:
    grouped = group_cycle_items_by_port(cycle)
    items = grouped.get(port_id, [])
    window = cycle.get("window", {})
    if not isinstance(window, dict):
        window = {"window_match": "unknown", "window_matches": []}
    return {
        "ts": str(cycle.get("ts", "")),
        "cycle": cycle.get("cycle"),
        "window_match": str(window.get("window_match", "unknown")),
        "entry_contaminated": bool(cycle.get("entry_contaminated", False)),
        "contamination_reasons": cycle.get("contamination_reasons", []),
        "http_only_entry_contaminated": bool(cycle.get("http_only_entry_contaminated", True)),
        "http_only_contamination_reasons": cycle.get("http_only_contamination_reasons", []),
        "atomic_sample_count": len(items),
        "ok_stats": ok_stats_for_items(items),
        "permission_counts": permission_counts_for_items(items),
        "p3_component_count": p3_component_count_for_items(items),
    }


def summarize_port_from_intraday(intraday: JsonDict, port_id: str) -> JsonDict:
    cycles = intraday.get("cycles", [])
    if not isinstance(cycles, list):
        cycles = []
    cycle_summaries: List[JsonDict] = [
        build_port_cycle_summary(cycle, port_id)
        for cycle in cycles
        if isinstance(cycle, dict)
    ]
    window_counts: JsonDict = {}
    http_only_evidence_window_counts: JsonDict = {}
    contaminated_count = 0
    http_only_contaminated_count = 0
    total_atomic_samples = 0
    total_p3_components = 0
    permission_counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
    for cycle in cycle_summaries:
        increment_count(window_counts, str(cycle.get("window_match", "unknown")))
        if bool(cycle.get("entry_contaminated", False)):
            contaminated_count += 1
        if bool(cycle.get("http_only_entry_contaminated", True)):
            http_only_contaminated_count += 1
        else:
            increment_count(http_only_evidence_window_counts, str(cycle.get("window_match", "unknown")))
        total_atomic_samples += int(cycle.get("atomic_sample_count", 0))
        total_p3_components += int(cycle.get("p3_component_count", 0))
        cycle_permissions = cycle.get("permission_counts", {})
        if isinstance(cycle_permissions, dict):
            for permission, value in cycle_permissions.items():
                permission_counts[str(permission)] = int(permission_counts.get(str(permission), 0)) + int(value)
    return {
        "port_id": port_id,
        "read_side": "kpl_intraday_monitor",
        "allowed_for_phase25": port_id in ALLOWED_PORTS,
        "cycle_count": len(cycle_summaries),
        "contaminated_cycle_count": contaminated_count,
        "http_only_contaminated_cycle_count": http_only_contaminated_count,
        "window_match_counts": dict(sorted(window_counts.items())),
        "http_only_evidence_window_match_counts": dict(sorted(http_only_evidence_window_counts.items())),
        "http_only_evidence_is_promotion_evidence": False,
        "atomic_sample_count": total_atomic_samples,
        "permission_counts": permission_counts,
        "p3_component_sample_count": total_p3_components,
        "intraday_p3_anchor_authoritative": False,
        "p3_component_sample_count_caveat": (
            "derived from cross_day_report envelopes; not an intraday P3 anchor"
        ),
        "http_only_evidence_caveat": (
            "http_only fields ignore socket_failure_hint only; they are evidence-only and not promotion evidence"
        ),
        "cycle_summaries": cycle_summaries,
    }


def summarize_pipeline(intraday: JsonDict) -> JsonDict:
    port_summaries = [
        summarize_port_from_intraday(intraday, port_id)
        for port_id in PIPELINE_PORTS
    ]
    total_atomic_samples = sum(int(item["atomic_sample_count"]) for item in port_summaries)
    total_p3_components = sum(int(item["p3_component_sample_count"]) for item in port_summaries)
    return {
        "port_id": "pipeline_candidates_readonly",
        "read_side": "kpl_intraday_monitor",
        "allowed_for_phase25": True,
        "component_ports": list(PIPELINE_PORTS),
        "atomic_sample_count": total_atomic_samples,
        "p3_component_sample_count": total_p3_components,
        "intraday_p3_anchor_authoritative": False,
        "p3_component_sample_count_caveat": (
            "derived from cross_day_report envelopes; not an intraday P3 anchor"
        ),
        "http_only_evidence_is_promotion_evidence": False,
        "http_only_evidence_caveat": (
            "http_only fields ignore socket_failure_hint only; they are evidence-only and not promotion evidence"
        ),
        "component_summaries": port_summaries,
    }


def summarize_truth_tracking(tracking: JsonDict | None, tracking_path: Path) -> JsonDict:
    if tracking is None:
        return {
            "port_id": "truth_t1_reconcile",
            "read_side": "signal_tracking_track",
            "allowed_for_phase25": True,
            "source_file": str(tracking_path),
            "available": False,
            "reason": "signal_tracking artifact missing",
            "truth_source_type": "self_pipeline_lookback",
            "is_independent_truth_source": False,
        }
    signals = tracking.get("signals", [])
    if not isinstance(signals, list):
        signals = []
    status_counts = Counter()
    tracking_dict_count = 0
    t1_t2_win_count = 0
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        status_counts[str(signal.get("tracking_status", "UNKNOWN"))] += 1
        tracking_payload = signal.get("tracking")
        if isinstance(tracking_payload, dict):
            tracking_dict_count += 1
            if bool(tracking_payload.get("t1_t2_win", False)):
                t1_t2_win_count += 1
    return {
        "port_id": "truth_t1_reconcile",
        "read_side": "signal_tracking_track",
        "allowed_for_phase25": True,
        "source_file": str(tracking_path),
        "available": True,
        "truth_source_type": "self_pipeline_lookback",
        "is_independent_truth_source": False,
        "tracking_date": tracking.get("date"),
        "generated_at": tracking.get("generated_at"),
        "total_signals": int(tracking.get("total_signals", len(signals)) or 0),
        "signals_with_tracking": tracking_dict_count,
        "status_counts": dict(sorted(status_counts.items())),
        "t1_t2_win_count": t1_t2_win_count,
        "calibration": tracking.get("calibration", {}),
    }


def build_forbidden_scope_summary() -> List[JsonDict]:
    return [
        {
            "port_id": port_id,
            "allowed_for_phase25": False,
            "reason": "forbidden by Claude PASS boundary for this round",
            "enforced_by": "phase25 build script",
            "enforcement_strategy": "report-only; no runtime block",
        }
        for port_id in FORBIDDEN_PORTS
    ]


def validate_inputs(intraday: JsonDict, replay: JsonDict) -> List[str]:
    errors: List[str] = []
    if intraday.get("mode") != "intraday_clean_baseline":
        errors.append("intraday artifact must use mode=intraday_clean_baseline")
    if intraday.get("envelope_sample_source") != "cross_day_report":
        errors.append("intraday artifact must declare envelope_sample_source=cross_day_report")
    if intraday.get("intraday_envelope_rate_authoritative") is not False:
        errors.append("intraday envelope rate must be non-authoritative")
    runtime_guard = replay.get("runtime_guard", {})
    if not isinstance(runtime_guard, dict):
        errors.append("replay runtime_guard must be an object")
    elif not bool(runtime_guard.get("read_only_guard_passed", False)):
        errors.append("replay read-only guard must pass")
    return errors


def build_report(report_date: str) -> JsonDict:
    intraday = read_json(intraday_path(report_date))
    replay = read_json(replay_path(report_date))
    tracking_path = signal_tracking_path(report_date)
    tracking = load_optional_json(tracking_path)
    input_errors = validate_inputs(intraday, replay)
    input_warnings: List[str] = []
    if tracking is None:
        input_warnings.append("truth artifact missing: signal_tracking track is unavailable")
    return {
        "schema_version": 1,
        "generated_at": now_iso(),
        "report_date": report_date,
        "mode": "phase25_double_read_readonly_skeleton",
        "production_behavior_changed": False,
        "real_kpl_called": False,
        "source_files": {
            "intraday_baseline": str(intraday_path(report_date)),
            "envelope_replay": str(replay_path(report_date)),
            "monitor_jsonl": str(monitor_path()),
            "truth_t1_track": str(tracking_path),
        },
        "scope": {
            "allowed_ports": list(ALLOWED_PORTS),
            "forbidden_ports": list(FORBIDDEN_PORTS),
            "production_actions_allowed": False,
            "ai_gate_allowed": False,
            "stock_pipeline_allowed": False,
        },
        "input_errors": input_errors,
        "input_warnings": input_warnings,
        "reconcile_metrics_definition": {
            "atomic_sample_count": "count of allowed-port atomic monitor samples in accepted intraday cycles",
            "contaminated_cycle_count": "accepted intraday cycles with entry_contaminated=true",
            "http_only_contaminated_cycle_count": (
                "accepted intraday cycles after ignoring socket_failure_hint reasons only"
            ),
            "http_only_evidence_window_match_counts": (
                "accepted intraday cycles grouped by window_match for HTTP-only evidence after ignoring socket_failure_hint reasons only"
            ),
            "window_match_counts": "accepted intraday cycles grouped by window_match",
            "permission_counts": "allowed-port atomic envelopes grouped by permission",
            "p3_component_sample_count": "allowed-port atomic envelopes with p3_component_eligible=true",
            "truth_status_counts": "signal_tracking statuses for T+1/T+2 truth side",
        },
        "ports": {
            "market_emotion_now": summarize_port_from_intraday(intraday, "market_emotion_now"),
            "pipeline_candidates_readonly": summarize_pipeline(intraday),
            "truth_t1_reconcile": summarize_truth_tracking(tracking, tracking_path),
        },
        "forbidden_scope": build_forbidden_scope_summary(),
        "constraints": {
            "intraday_envelope_rate_authoritative": False,
            "do_not_use_cross_day_rate_as_intraday_p3_anchor": True,
            "do_not_treat_socket_soft_contaminated_entries_as_socket_baseline": True,
            "do_not_treat_http_only_evidence_entries_as_promotion_evidence": True,
            "do_not_write_back_permission_or_production_state": True,
        },
    }


def run_build(report_date: str) -> int:
    payload = build_report(report_date)
    path = output_path(report_date)
    write_json(path, payload)
    print(
        json.dumps(
            {
                "output_path": str(path),
                "report_date": report_date,
                "input_error_count": len(payload["input_errors"]),
                "ports": {
                    key: {
                        "allowed_for_phase25": value.get("allowed_for_phase25", True),
                        "read_side": value.get("read_side"),
                    }
                    for key, value in payload["ports"].items()
                },
                "production_behavior_changed": payload["production_behavior_changed"],
                "real_kpl_called": payload["real_kpl_called"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not payload["input_errors"] else 1


def main(argv: List[str]) -> int:
    report_date = parse_args(argv)
    return run_build(report_date)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
