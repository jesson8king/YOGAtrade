#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contracts shared by the three-line AI adjudication shadow layer."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any


SCHEMA_EVIDENCE_VERSION = "yoga_three_line_evidence_v1"
SCHEMA_ADJUDICATION_VERSION = "yoga_three_line_ai_adjudication_v1"
SCHEMA_FANGTANG_GUARD_VERSION = "yoga_three_line_fangtang_guard_v1"
SCHEMA_BACKTEST_VERSION = "yoga_three_line_adjudication_backtest_v1"
VERDICT_NAMESPACE = "yoga_three_line_adjudication_v1"
ADJUDICATION_VERDICTS = ("HIGH_PRIORITY", "WATCH", "INVALIDATED", "NO_ACTION")
HARD_FILTER_STATES = ("MUST_BLOCK", "WARN", "PASS_TO_AI")
FORBIDDEN_OUTPUT_FIELDS = ("action", "buy", "sell", "position_size", "order_price", "auto_pass")
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "REJECT")
DEFAULT_TRIGGER_TIME = "09:35"


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    temp_path.replace(path)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def today_key() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def normalize_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    if not raw:
        return ""
    return raw.split(".")[0]


def normalize_ts_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        return raw
    if raw.startswith("6"):
        return f"{raw}.SH"
    return f"{raw}.SZ"


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def bool_value(value: Any) -> bool:
    return bool(value)


def artifact_age_sec(path: Path, generated_at: dt.datetime, mode: str) -> int | None:
    if not path.exists():
        return None
    if mode == "historical":
        return 0
    modified = dt.datetime.fromtimestamp(path.stat().st_mtime)
    return max(0, int((generated_at - modified).total_seconds()))


def require_three_line_contracts() -> None:
    try:
        from yoga_ai_gate import GateDecision
    except Exception as exc:
        raise RuntimeError("cannot import yoga_ai_gate.GateDecision for contract validation") from exc
    gate_decisions = {str(item.value) for item in GateDecision}
    overlap = sorted(set(ADJUDICATION_VERDICTS) & gate_decisions)
    if overlap:
        raise AssertionError(f"adjudication verdicts overlap GateDecision values: {overlap}")
    primary_fields = ("adjudication_verdict", "verdict_namespace")
    if any(field == "action" for field in primary_fields):
        raise AssertionError("adjudication contract must not expose action as primary field")


def forbidden_field_paths(payload: Any, path: str) -> list[str]:
    if isinstance(payload, dict):
        paths: list[str] = []
        for key, value in payload.items():
            next_path = f"{path}.{key}" if path else str(key)
            if str(key) in FORBIDDEN_OUTPUT_FIELDS:
                paths.append(next_path)
            paths.extend(forbidden_field_paths(value, next_path))
        return paths
    if isinstance(payload, list):
        paths = []
        for index, value in enumerate(payload):
            paths.extend(forbidden_field_paths(value, f"{path}[{index}]"))
        return paths
    return []


def forbidden_value_paths(payload: Any, path: str) -> list[str]:
    if isinstance(payload, dict):
        paths: list[str] = []
        for key, value in payload.items():
            next_path = f"{path}.{key}" if path else str(key)
            paths.extend(forbidden_value_paths(value, next_path))
        return paths
    if isinstance(payload, list):
        paths = []
        for index, value in enumerate(payload):
            paths.extend(forbidden_value_paths(value, f"{path}[{index}]"))
        return paths
    if isinstance(payload, str) and payload.strip().upper() in FORBIDDEN_OUTPUT_VALUES:
        return [path]
    return []


def validate_no_trading_payload(payload: dict[str, Any]) -> None:
    forbidden_fields = forbidden_field_paths(payload, "")
    if forbidden_fields:
        raise AssertionError(f"forbidden trading fields in payload: {forbidden_fields}")
    forbidden_values = forbidden_value_paths(payload, "")
    if forbidden_values:
        raise AssertionError(f"forbidden trading values in payload paths: {forbidden_values}")
