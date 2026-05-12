#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Replay KPL monitor samples through the read-only permission envelopes.

This script does not call KPL and does not change production routing. It reads
`logs/kpl_full_monitor.jsonl` plus an existing permission report and writes a
replay artifact for audit.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Dict, List, Tuple, Type

from kpl_permission_envelope import KplPermissionEnvelopeStore


JsonDict = Dict[str, Any]

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
MONITOR_JSONL_PATH = LOG_PATH / "kpl_full_monitor.jsonl"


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
                raise RuntimeError(f"network connect blocked during KPL envelope replay: {address}")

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
            raise RuntimeError(f"network create_connection blocked during KPL envelope replay: {address}")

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
        raise FileNotFoundError(f"required replay input is missing: {path}")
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
    if len(argv) == 2 and argv[1] == "replay":
        report_date = today_compact()
        return report_date, default_report_path(report_date), MONITOR_JSONL_PATH
    if len(argv) == 4 and argv[1] == "replay" and argv[2] == "--date":
        report_date = argv[3]
        if not re.fullmatch(r"\d{8}", report_date):
            raise ValueError("--date must use YYYYMMDD format")
        return report_date, default_report_path(report_date), MONITOR_JSONL_PATH
    raise ValueError("usage: python3 kpl_envelope_replay.py replay [--date YYYYMMDD]")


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


def increment_count(counts: JsonDict, key: str) -> None:
    counts[key] = int(counts.get(key, 0)) + 1


def build_runtime_guard(imported_before: bool, imported_after: bool, network_connect_attempts: int) -> JsonDict:
    guard_passed = not imported_before and not imported_after and network_connect_attempts == 0
    return {
        "kaipanla_client_imported_before": imported_before,
        "kaipanla_client_imported_after": imported_after,
        "kaipanla_client_not_loaded_during_replay": not imported_before and not imported_after,
        "network_connect_attempts": network_connect_attempts,
        "network_connect_not_attempted": network_connect_attempts == 0,
        "read_only_guard_passed": guard_passed,
    }


def build_replay(report_date: str, report_path: Path, monitor_path: Path) -> JsonDict:
    imported_before = "kaipanla_client" in sys.modules
    with NetworkConnectGuard() as network_guard:
        report = read_json(report_path)
        store = KplPermissionEnvelopeStore(report_path)
        entries = load_monitor_entries(monitor_path)
        permission_counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
        replay_entries: List[JsonDict] = []
        report_permissions = report.get("permissions", [])
        monitor_only_capabilities = [
            str(item.get("capability", ""))
            for item in report_permissions
            if isinstance(item, dict) and bool(item.get("monitor_only", False))
        ]
        total_samples = 0
        p3_component_samples = 0
        degraded_samples = 0
        unknown_samples = 0
        unknown_capabilities: set[str] = set()

        for entry in entries:
            results = entry.get("results", {})
            if not isinstance(results, dict):
                continue
            cycle_items: List[JsonDict] = []
            cycle_permission_counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
            for capability, sample in sorted(results.items()):
                if not isinstance(sample, dict):
                    continue
                envelope = store.envelope_for(str(capability)).to_dict()
                permission = str(envelope.get("permission", "UNKNOWN"))
                if permission not in permission_counts:
                    permission = "UNKNOWN"
                increment_count(permission_counts, permission)
                increment_count(cycle_permission_counts, permission)
                total_samples += 1
                if bool(envelope.get("p3_component_eligible", False)):
                    p3_component_samples += 1
                if bool(envelope.get("degraded", False)):
                    degraded_samples += 1
                if permission == "UNKNOWN":
                    unknown_samples += 1
                    unknown_capabilities.add(str(capability))
                cycle_items.append(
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
            replay_entries.append(
                {
                    "ts": str(entry.get("ts", "")),
                    "cycle": entry.get("cycle"),
                    "permission_counts": cycle_permission_counts,
                    "items": cycle_items,
                }
            )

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
        "mode": "monitor_jsonl_replay",
        "production_behavior_changed": not guard_passed,
        "real_kpl_called": not guard_passed,
        "runtime_guard": runtime_guard,
        "source_files": {
            "permission_report": str(report_path),
            "monitor_jsonl": str(monitor_path),
        },
        "permission_report_summary": report.get("summary", {}),
        "summary": {
            "monitor_entry_count": len(entries),
            "replayed_cycle_count": len(replay_entries),
            "total_samples": total_samples,
            "permission_counts": permission_counts,
            "p3_component_sample_count": p3_component_samples,
            "degraded_sample_count": degraded_samples,
            "unknown_sample_count": unknown_samples,
            "unknown_capabilities": sorted(unknown_capabilities),
            "report_monitor_only_count": len(monitor_only_capabilities),
            "report_monitor_only_capabilities": sorted(monitor_only_capabilities),
        },
        "cycles": replay_entries,
    }


def run_replay(report_date: str, report_path: Path, monitor_path: Path) -> int:
    payload = build_replay(report_date, report_path, monitor_path)
    output_path = TRACK_PATH / f"kpl_envelope_replay_{report_date}.json"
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
    return run_replay(report_date, report_path, monitor_path)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
