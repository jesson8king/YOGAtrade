#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Track-backed read-only adapter for the YOGA data port.

This adapter only reads existing permission and replay artifacts. It does not
call KPL, Tushare, or production clients.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from yoga_data_port_registry import get_port_capability_by_family, list_pending_classification_capabilities
from yoga_data_port_types import JsonDict, validate_atomic_permission_item


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"


def read_json(path: Path) -> JsonDict:
    if not path.exists():
        raise FileNotFoundError(f"required data port input is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def permission_report_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_permission_report_{report_date}.json"


def envelope_replay_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_envelope_replay_{report_date}.json"


def load_permission_report(report_date: str) -> JsonDict:
    return read_json(permission_report_path(report_date))


def load_envelope_replay(report_date: str) -> JsonDict:
    return read_json(envelope_replay_path(report_date))


def iter_permission_items(report: JsonDict) -> List[JsonDict]:
    permissions = report.get("permissions", [])
    if not isinstance(permissions, list):
        raise TypeError("permission report field `permissions` must be a list")
    result: List[JsonDict] = []
    for item in permissions:
        if isinstance(item, dict):
            result.append(dict(item))
    return result


def group_permission_items_by_port_capability(report: JsonDict) -> Dict[str, List[JsonDict]]:
    grouped: Dict[str, List[JsonDict]] = {}
    for item in iter_permission_items(report):
        family = str(item.get("family", ""))
        if family == "socket":
            capability_id = "unclassified_quarantine"
        else:
            capability_id = get_port_capability_by_family(family).capability_id
        grouped.setdefault(capability_id, []).append(item)
    return grouped


def validate_report_against_data_port(report: JsonDict) -> List[str]:
    errors: List[str] = []
    pending_capabilities = set(list_pending_classification_capabilities())
    for item in iter_permission_items(report):
        errors.extend(validate_atomic_permission_item(item))
        capability = str(item.get("capability", ""))
        family = str(item.get("family", ""))
        permission = str(item.get("permission", "UNKNOWN"))
        capability_id = get_port_capability_by_family(family).capability_id
        p3_component_eligible = bool(item.get("p3_component_eligible", False))
        if family == "other" and capability_id != "unclassified_quarantine":
            errors.append(f"{capability}: family=other escaped quarantine")
        if family == "socket" and permission != "P0":
            errors.append(f"{capability}: socket must stay P0")
        if str(item.get("transport", "")) == "http_raw" and permission != "P0":
            errors.append(f"{capability}: raw transport must stay P0")
        if capability in pending_capabilities and family != "other":
            errors.append(f"{capability}: pending classification capability must stay family=other")
        if capability in pending_capabilities and p3_component_eligible and capability_id != "unclassified_quarantine":
            errors.append(f"{capability}: pending classification P3 component must stay quarantined")
    return errors


def summarize_port_p3_components(report: JsonDict) -> JsonDict:
    port_component_counts: JsonDict = {}
    quarantined_components: List[str] = []
    for item in iter_permission_items(report):
        if not bool(item.get("p3_component_eligible", False)):
            continue
        family = str(item.get("family", ""))
        capability_id = get_port_capability_by_family(family).capability_id
        if capability_id == "unclassified_quarantine":
            quarantined_components.append(str(item.get("capability", "")))
            continue
        port_component_counts[capability_id] = int(port_component_counts.get(capability_id, 0)) + 1
    return {
        "effective_p3_component_count": sum(int(value) for value in port_component_counts.values()),
        "effective_p3_component_counts": dict(sorted(port_component_counts.items())),
        "quarantined_p3_component_count": len(quarantined_components),
        "quarantined_p3_components": sorted(quarantined_components),
        "pending_classification_capabilities": list_pending_classification_capabilities(),
    }


def build_runtime_guard() -> JsonDict:
    return {
        "kaipanla_client_imported": "kaipanla_client" in sys.modules,
        "kaipanla_client_not_loaded": "kaipanla_client" not in sys.modules,
    }


def validate_replay_against_data_port(replay: JsonDict) -> List[str]:
    errors: List[str] = []
    if bool(replay.get("real_kpl_called", True)):
        errors.append("replay must not call real KPL")
    if bool(replay.get("production_behavior_changed", True)):
        errors.append("replay must not change production behavior")
    summary = replay.get("summary", {})
    if not isinstance(summary, dict):
        errors.append("replay summary must be an object")
        return errors
    if int(summary.get("unknown_sample_count", -1)) != 0:
        errors.append("replay unknown_sample_count must remain 0")
    unknown_capabilities = summary.get("unknown_capabilities", [])
    if unknown_capabilities != []:
        errors.append("replay unknown_capabilities must be empty")
    runtime_guard = replay.get("runtime_guard", {})
    if not isinstance(runtime_guard, dict):
        errors.append("replay runtime_guard must be an object")
    else:
        if not bool(runtime_guard.get("kaipanla_client_not_loaded_during_replay", False)):
            errors.append("replay must prove kaipanla_client was not loaded")
        if not bool(runtime_guard.get("network_connect_not_attempted", False)):
            errors.append("replay must prove network connect was not attempted")
        if not bool(runtime_guard.get("read_only_guard_passed", False)):
            errors.append("replay read-only guard must pass")
    return errors


def build_data_port_status(report_date: str) -> JsonDict:
    report = load_permission_report(report_date)
    replay = load_envelope_replay(report_date)
    grouped = group_permission_items_by_port_capability(report)
    p3_component_summary = summarize_port_p3_components(report)
    report_errors = validate_report_against_data_port(report)
    replay_errors = validate_replay_against_data_port(replay)
    runtime_guard = build_runtime_guard()
    guard_passed = bool(runtime_guard["kaipanla_client_not_loaded"])
    return {
        "schema_version": 1,
        "report_date": report_date,
        "source_files": {
            "permission_report": str(permission_report_path(report_date)),
            "envelope_replay": str(envelope_replay_path(report_date)),
        },
        "permission_report_summary": report.get("summary", {}),
        "replay_summary": replay.get("summary", {}),
        "port_capability_counts": {
            capability_id: len(items) for capability_id, items in sorted(grouped.items())
        },
        "port_p3_component_summary": p3_component_summary,
        "errors": report_errors + replay_errors,
        "production_behavior_changed": not guard_passed,
        "real_kpl_called": not guard_passed,
        "runtime_guard": runtime_guard,
    }
