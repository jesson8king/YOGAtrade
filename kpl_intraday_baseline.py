#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a clean intraday KPL permission baseline for Phase 2.5 prep.

This script reads only local monitor JSONL and permission report artifacts. It
does not import the production KPL client or alter production routing.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from datetime import datetime, time
from pathlib import Path
from types import TracebackType
from typing import Any, Dict, List, Tuple, Type

from kpl_permission_envelope import KplPermissionEnvelopeStore
from yoga_data_port_registry import get_port_capability_by_family, list_pending_classification_capabilities


JsonDict = Dict[str, Any]

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
MONITOR_JSONL_PATH = LOG_PATH / "kpl_full_monitor.jsonl"
HARD_CONTAMINATION_REASONS = (
    "whole_row_ok_ratio_below_0_5",
)
SOCKET_CONTAMINATION_PREFIX = "socket_failure_hint:"

WINDOWS: Tuple[Tuple[str, time, time], ...] = (
    ("auction_open", time(9, 15, 0), time(9, 25, 0)),
    ("morning_confirmation", time(10, 0, 0), time(10, 5, 0)),
    ("afternoon_reopen", time(13, 0, 0), time(13, 5, 0)),
    ("late_risk", time(14, 30, 0), time(14, 55, 0)),
)


class NetworkConnectGuard:
    def __init__(self):
        self.network_connect_attempts = 0
        self._original_socket = socket.socket
        self._original_create_connection = socket.create_connection

    def __enter__(self) -> "NetworkConnectGuard":
        original_socket = self._original_socket

        class GuardedSocket:
            def __init__(inner_self, *args: Any, **kwargs: Any):
                inner_self._socket = original_socket(*args, **kwargs)

            def connect(inner_self, address: Any) -> None:
                self.network_connect_attempts += 1
                raise RuntimeError(f"network connect blocked during KPL intraday baseline: {address}")

            def __enter__(inner_self) -> "GuardedSocket":
                return inner_self

            def __exit__(
                inner_self,
                exc_type: Type[BaseException] | None,
                exc_value: BaseException | None,
                traceback: TracebackType | None,
            ) -> None:
                inner_self._socket.close()

            def __getattr__(inner_self, name: str) -> Any:
                return getattr(inner_self._socket, name)

        def blocked_create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
            self.network_connect_attempts += 1
            raise RuntimeError(f"network create_connection blocked during KPL intraday baseline: {address}")

        socket.socket = GuardedSocket
        socket.create_connection = blocked_create_connection
        return self

    def __exit__(
        self,
        exc_type: Type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        socket.socket = self._original_socket
        socket.create_connection = self._original_create_connection


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path: Path) -> JsonDict:
    if not path.exists():
        raise FileNotFoundError(f"required intraday input is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def write_json(path: Path, payload: JsonDict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def default_report_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_permission_report_{report_date}.json"


def parse_args(argv: List[str]) -> Tuple[str, Path, Path]:
    if len(argv) == 2 and argv[1] == "build":
        report_date = today_compact()
        return report_date, default_report_path(report_date), MONITOR_JSONL_PATH
    if len(argv) == 4 and argv[1] == "build" and argv[2] == "--date":
        report_date = argv[3]
        if not re.fullmatch(r"\d{8}", report_date):
            raise ValueError("--date must use YYYYMMDD format")
        return report_date, default_report_path(report_date), MONITOR_JSONL_PATH
    raise ValueError("usage: python3 kpl_intraday_baseline.py build [--date YYYYMMDD]")


def load_monitor_entries(path: Path) -> List[JsonDict]:
    if not path.exists():
        raise FileNotFoundError(f"monitor jsonl is missing: {path}")
    entries: List[JsonDict] = []
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                entries.append(payload)
    return entries


def compact_date_from_ts(value: str) -> str:
    if len(value) < 10:
        return ""
    return value[:10].replace("-", "")


def parse_entry_time(value: str) -> time | None:
    try:
        return datetime.fromisoformat(value).time()
    except ValueError:
        return None


def window_match_for_ts(ts_value: str) -> JsonDict:
    entry_time = parse_entry_time(ts_value)
    if entry_time is None:
        return {"window_match": "unknown", "window_matches": []}
    matches: List[str] = []
    for name, start, end in WINDOWS:
        if start <= entry_time <= end:
            matches.append(name)
    return {
        "window_match": "in_window" if matches else "outside",
        "window_matches": matches,
    }


def entry_ok_stats(entry: JsonDict) -> JsonDict:
    results = entry.get("results", {})
    if not isinstance(results, dict):
        return {"sample_count": 0, "ok_count": 0, "ok_ratio": 0.0}
    sample_count = 0
    ok_count = 0
    for raw_result in results.values():
        if not isinstance(raw_result, dict):
            continue
        sample_count += 1
        if bool(raw_result.get("ok", False)):
            ok_count += 1
    ok_ratio = round(ok_count / sample_count, 4) if sample_count > 0 else 0.0
    return {"sample_count": sample_count, "ok_count": ok_count, "ok_ratio": ok_ratio}


def contamination_reasons(entry: JsonDict) -> List[str]:
    reasons: List[str] = []
    results = entry.get("results", {})
    if not isinstance(results, dict):
        return ["missing_results"]
    ok_stats = entry_ok_stats(entry)
    if float(ok_stats["ok_ratio"]) < 0.5:
        reasons.append("whole_row_ok_ratio_below_0_5")
    for capability, raw_result in results.items():
        if not isinstance(raw_result, dict):
            continue
        hint = str(raw_result.get("hint", "") or "")
        if "exc:" in hint:
            reasons.append(f"exception_hint:{capability}")
        if hint.startswith("login_notice:") or "连接错误" in hint or "Errno 8" in hint or "nodename nor servname" in hint:
            reasons.append(f"socket_failure_hint:{capability}")
    return reasons


def should_exclude_entry(reasons: List[str]) -> bool:
    for reason in reasons:
        if reason in HARD_CONTAMINATION_REASONS or reason.startswith("exception_hint:"):
            return True
    return False


def http_only_contamination_reasons(reasons: List[str]) -> List[str]:
    return [reason for reason in reasons if not reason.startswith(SOCKET_CONTAMINATION_PREFIX)]


def increment_count(counts: JsonDict, key: str) -> None:
    counts[key] = int(counts.get(key, 0)) + 1


def build_cycle(entry: JsonDict, store: KplPermissionEnvelopeStore, reasons: List[str]) -> JsonDict:
    results = entry.get("results", {})
    if not isinstance(results, dict):
        results = {}
    permission_counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
    port_component_counts: JsonDict = {}
    quarantined_components: List[str] = []
    items: List[JsonDict] = []
    for capability, sample in sorted(results.items()):
        if not isinstance(sample, dict):
            continue
        envelope = store.envelope_for(str(capability)).to_dict()
        permission = str(envelope.get("permission", "UNKNOWN"))
        if permission not in permission_counts:
            permission = "UNKNOWN"
        increment_count(permission_counts, permission)
        if bool(envelope.get("p3_component_eligible", False)):
            family = str(envelope.get("family", ""))
            port_capability = get_port_capability_by_family(family).capability_id
            if port_capability == "unclassified_quarantine":
                quarantined_components.append(str(capability))
            else:
                increment_count(port_component_counts, port_capability)
        items.append(
            {
                "capability": str(capability),
                "monitor_sample": {
                    "ok": bool(sample.get("ok", False)),
                    "hint": str(sample.get("hint", "")),
                    "ms": sample.get("ms"),
                    "family": sample.get("family"),
                    "transport": sample.get("transport"),
                },
                "data_permission": envelope,
            }
        )
    return {
        "ts": str(entry.get("ts", "")),
        "cycle": entry.get("cycle"),
        "entry_contaminated": bool(reasons),
        "contamination_reasons": reasons,
        "http_only_entry_contaminated": bool(http_only_contamination_reasons(reasons)),
        "http_only_contamination_reasons": http_only_contamination_reasons(reasons),
        "window": window_match_for_ts(str(entry.get("ts", ""))),
        "ok_stats": entry_ok_stats(entry),
        "permission_counts": permission_counts,
        "port_p3_component_counts": dict(sorted(port_component_counts.items())),
        "quarantined_p3_components": sorted(quarantined_components),
        "items": items,
    }


def build_excluded_entry(entry: JsonDict, reasons: List[str]) -> JsonDict:
    return {
        "ts": str(entry.get("ts", "")),
        "cycle": entry.get("cycle"),
        "entry_contaminated": True,
        "contamination_reasons": reasons,
        "http_only_entry_contaminated": bool(http_only_contamination_reasons(reasons)),
        "http_only_contamination_reasons": http_only_contamination_reasons(reasons),
        "window": window_match_for_ts(str(entry.get("ts", ""))),
        "ok_stats": entry_ok_stats(entry),
    }


def summarize_cycles(cycles: List[JsonDict], excluded_entries: List[JsonDict], raw_intraday_count: int) -> JsonDict:
    permission_counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
    window_match_counts: JsonDict = {}
    http_only_evidence_window_match_counts: JsonDict = {}
    total_samples = 0
    p3_component_samples = 0
    quarantined_components: set[str] = set()
    in_window_count = 0
    in_window_http_only_evidence_count = 0
    in_window_http_only_evidence_timestamps: List[str] = []
    for cycle in cycles:
        cycle_counts = cycle.get("permission_counts", {})
        if isinstance(cycle_counts, dict):
            for key, value in cycle_counts.items():
                permission_counts[str(key)] = int(permission_counts.get(str(key), 0)) + int(value)
                total_samples += int(value)
        window = cycle.get("window", {})
        if isinstance(window, dict):
            window_match = str(window.get("window_match", "unknown"))
            increment_count(window_match_counts, window_match)
            if window_match == "in_window":
                in_window_count += 1
                if not bool(cycle.get("http_only_entry_contaminated", True)):
                    in_window_http_only_evidence_count += 1
                    in_window_http_only_evidence_timestamps.append(str(cycle.get("ts", "")))
            if not bool(cycle.get("http_only_entry_contaminated", True)):
                increment_count(http_only_evidence_window_match_counts, window_match)
        component_counts = cycle.get("port_p3_component_counts", {})
        if isinstance(component_counts, dict):
            p3_component_samples += sum(int(value) for value in component_counts.values())
        quarantined = cycle.get("quarantined_p3_components", [])
        if isinstance(quarantined, list):
            for capability in quarantined:
                quarantined_components.add(str(capability))
    return {
        "raw_intraday_entry_count": raw_intraday_count,
        "accepted_entry_count": len(cycles),
        "excluded_entry_count": len(excluded_entries),
        "accepted_timestamps": [str(cycle.get("ts", "")) for cycle in cycles],
        "excluded_timestamps": [str(entry.get("ts", "")) for entry in excluded_entries],
        "total_samples": total_samples,
        "permission_counts": permission_counts,
        "p3_component_sample_count": p3_component_samples,
        "quarantined_p3_component_count": len(quarantined_components),
        "quarantined_p3_components": sorted(quarantined_components),
        "window_match_counts": dict(sorted(window_match_counts.items())),
        "http_only_evidence_window_match_counts": dict(sorted(http_only_evidence_window_match_counts.items())),
        "http_only_fields_are_evidence_only": True,
        "http_only_fields_promotion_use_allowed": False,
        "in_window_count": in_window_count,
        "in_window_http_only_evidence_count": in_window_http_only_evidence_count,
        "in_window_http_only_evidence_timestamps": in_window_http_only_evidence_timestamps,
        "pending_classification_capabilities": list_pending_classification_capabilities(),
    }


def build_runtime_guard(imported_before: bool, imported_after: bool, network_connect_attempts: int) -> JsonDict:
    guard_passed = not imported_before and not imported_after and network_connect_attempts == 0
    return {
        "kaipanla_client_imported_before": imported_before,
        "kaipanla_client_imported_after": imported_after,
        "kaipanla_client_not_loaded_during_baseline": not imported_before and not imported_after,
        "network_connect_attempts": network_connect_attempts,
        "network_connect_not_attempted": network_connect_attempts == 0,
        "read_only_guard_passed": guard_passed,
    }


def build_baseline(report_date: str, report_path: Path, monitor_path: Path) -> JsonDict:
    imported_before = "kaipanla_client" in sys.modules
    with NetworkConnectGuard() as network_guard:
        report = read_json(report_path)
        store = KplPermissionEnvelopeStore(report_path)
        entries = load_monitor_entries(monitor_path)
        intraday_entries = [
            entry for entry in entries
            if compact_date_from_ts(str(entry.get("ts", ""))) == report_date
        ]
        cycles: List[JsonDict] = []
        excluded_entries: List[JsonDict] = []
        for entry in intraday_entries:
            reasons = contamination_reasons(entry)
            if should_exclude_entry(reasons):
                excluded_entries.append(build_excluded_entry(entry, reasons))
                continue
            cycles.append(build_cycle(entry, store, reasons))
        imported_after = "kaipanla_client" in sys.modules
    runtime_guard = build_runtime_guard(
        imported_before,
        imported_after,
        network_guard.network_connect_attempts,
    )
    guard_passed = bool(runtime_guard["read_only_guard_passed"])
    return {
        "schema_version": 1,
        "generated_at": now_iso(),
        "report_date": report_date,
        "mode": "intraday_clean_baseline",
        "production_behavior_changed": not guard_passed,
        "real_kpl_called": not guard_passed,
        "runtime_guard": runtime_guard,
        "source_files": {
            "permission_report": str(report_path),
            "monitor_jsonl": str(monitor_path),
        },
        "envelope_sample_source": "cross_day_report",
        "intraday_envelope_rate_authoritative": False,
        "phase_2_5_usage_constraint": (
            "Use this artifact as an entry-level intraday monitor baseline only; "
            "do not use permission_report_summary rate or sample-count fields as intraday P3 anchors."
        ),
        "http_only_fields_promotion_use_allowed": False,
        "filters": {
            "date_filter": report_date,
            "contaminated_rules": [
                "any sample hint contains exc:",
                "whole-row ok ratio < 0.5",
                "socket login notice or connection error marks entry_contaminated",
            ],
            "http_only_evidence_rules": [
                "socket_failure_hint reasons are ignored only for http_only_entry_contaminated",
                "http_only fields are evidence-only and must not be used as socket baseline",
            ],
        },
        "permission_report_summary": report.get("summary", {}),
        "summary": summarize_cycles(cycles, excluded_entries, len(intraday_entries)),
        "excluded_entries": excluded_entries,
        "cycles": cycles,
    }


def run_build(report_date: str, report_path: Path, monitor_path: Path) -> int:
    payload = build_baseline(report_date, report_path, monitor_path)
    output_path = TRACK_PATH / f"kpl_permission_report_{report_date}.intraday.json"
    write_json(output_path, payload)
    print(
        json.dumps(
            {
                "output_path": str(output_path),
                "summary": payload["summary"],
                "production_behavior_changed": payload["production_behavior_changed"],
                "real_kpl_called": payload["real_kpl_called"],
                "runtime_guard": payload["runtime_guard"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main(argv: List[str]) -> int:
    report_date, report_path, monitor_path = parse_args(argv)
    return run_build(report_date, report_path, monitor_path)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
