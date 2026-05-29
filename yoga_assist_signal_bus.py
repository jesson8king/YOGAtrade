#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Assist-only signal contract and aggregation bus for manual decisions."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, TypedDict

from yoga_assist_freshness_gate import FreshnessDecision, apply_freshness_gate


SCHEMA_VERSION = "assist_signal_v1"
ACTION_CLASSES = ("WATCH", "MANUAL_CONFIRM", "REJECT", "RISK_BLOCK", "INFO")
ASSIST_MODULES = (
    "intraday_watch",
    "urgent_sentinel",
    "catalyst_shadow",
    "kpl_lock_king",
    "gemini_script",
    "s7_catalyst",
)
SHADOW_ONLY_MODULES = ("three_line",)
FORBIDDEN_ACTION_TOKENS = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "ORDER", "BROKER_ACTION")

ActionClass = Literal["WATCH", "MANUAL_CONFIRM", "REJECT", "RISK_BLOCK", "INFO"]
SessionPhase = Literal["pre_open", "call_auction", "am", "noon", "pm", "after_close"]
ShadowOrAssist = Literal["shadow", "assist"]


class AssistEvidence(TypedDict, total=False):
    data_freshness_sec: int
    source_chain: list[str]
    fallback_used: bool
    non_trading_day: bool
    snapshot_refs: list[str]


class AssistSignal(TypedDict, total=False):
    schema_version: str
    signal_id: str
    ts_event: str
    ts_emit: str
    trading_day: str
    session_phase: SessionPhase
    symbol: str
    name: str
    current_price: float | None
    change_pct: float | None
    module: str
    action_class: ActionClass
    severity: int
    confidence: float
    reason_code: str
    human_reason: str
    evidence: AssistEvidence
    conflicts_with: list[str]
    supersedes: list[str]
    expires_at: str
    manual_action_required: bool
    shadow_or_assist: ShadowOrAssist


class SignalValidation(TypedDict):
    ok: bool
    errors: list[str]


class BusResult(TypedDict):
    accepted: list[AssistSignal]
    blocked: list[dict[str, Any]]
    output_path: str


REQUIRED_FIELDS: tuple[str, ...] = (
    "schema_version",
    "signal_id",
    "ts_event",
    "ts_emit",
    "trading_day",
    "session_phase",
    "symbol",
    "module",
    "action_class",
    "severity",
    "confidence",
    "reason_code",
    "human_reason",
    "evidence",
    "expires_at",
    "manual_action_required",
    "shadow_or_assist",
)


def build_signal_id(signal: dict[str, Any]) -> str:
    material = "|".join(
        [
            str(signal.get("trading_day", "")),
            str(signal.get("module", "")),
            str(signal.get("symbol", "")),
            str(signal.get("reason_code", "")),
            str(signal.get("ts_event", "")),
        ]
    )
    digest = hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]
    return f"as_{digest}"


def validate_assist_signal(signal: dict[str, Any]) -> SignalValidation:
    errors: list[str] = []
    if not isinstance(signal, dict):
        return {"ok": False, "errors": ["signal_root_must_be_object"]}
    for field_name in REQUIRED_FIELDS:
        if field_name not in signal:
            errors.append(f"missing_required_field:{field_name}")
    if signal.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"unsupported_schema_version:{signal.get('schema_version')}")
    if str(signal.get("action_class", "")) not in ACTION_CLASSES:
        errors.append(f"invalid_action_class:{signal.get('action_class')}")
    if str(signal.get("module", "")) in SHADOW_ONLY_MODULES and str(signal.get("shadow_or_assist")) == "assist":
        errors.append(f"shadow_only_module_cannot_assist:{signal.get('module')}")
    if str(signal.get("module", "")) not in ASSIST_MODULES and str(signal.get("module", "")) not in SHADOW_ONLY_MODULES:
        errors.append(f"invalid_assist_module:{signal.get('module')}")
    if str(signal.get("shadow_or_assist", "")) not in {"shadow", "assist"}:
        errors.append(f"invalid_shadow_or_assist:{signal.get('shadow_or_assist')}")
    if int_value(signal.get("severity"), -1) not in range(0, 5):
        errors.append("invalid_severity")
    confidence = float_value(signal.get("confidence"), -1.0)
    if confidence < 0.0 or confidence > 1.0:
        errors.append("invalid_confidence")
    evidence = signal.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("evidence_must_be_object")
    else:
        for field_name in ("data_freshness_sec", "source_chain", "fallback_used", "non_trading_day", "snapshot_refs"):
            if field_name not in evidence:
                errors.append(f"missing_evidence_field:{field_name}")
        if int_value(evidence.get("data_freshness_sec"), -1) < 0:
            errors.append("invalid_data_freshness_sec")
        if not isinstance(evidence.get("source_chain"), list) or not evidence.get("source_chain"):
            errors.append("source_chain_must_be_non_empty_list")
        if not isinstance(evidence.get("snapshot_refs"), list) or not evidence.get("snapshot_refs"):
            errors.append("snapshot_refs_must_be_non_empty_list")
    errors.extend(forbidden_action_field_errors(signal))
    if not is_iso_datetime(str(signal.get("ts_event", ""))):
        errors.append("invalid_ts_event")
    if not is_iso_datetime(str(signal.get("ts_emit", ""))):
        errors.append("invalid_ts_emit")
    if not is_iso_datetime(str(signal.get("expires_at", ""))):
        errors.append("invalid_expires_at")
    return {"ok": not errors, "errors": errors}


def normalize_signal(raw_signal: dict[str, Any]) -> AssistSignal:
    signal: AssistSignal = dict(raw_signal)
    signal["schema_version"] = SCHEMA_VERSION
    if not signal.get("signal_id"):
        signal["signal_id"] = build_signal_id(signal)
    if "conflicts_with" not in signal:
        signal["conflicts_with"] = []
    if "supersedes" not in signal:
        signal["supersedes"] = []
    return signal


def route_signals(raw_signals: list[dict[str, Any]], freshness_decision: FreshnessDecision, output_path: Path) -> BusResult:
    accepted_by_key: dict[str, AssistSignal] = {}
    blocked: list[dict[str, Any]] = []
    for raw_signal in raw_signals:
        gated = apply_freshness_gate(raw_signal, freshness_decision)
        signal = normalize_signal(gated)
        validation = validate_assist_signal(signal)
        if not validation["ok"]:
            blocked.append({"signal": signal, "errors": validation["errors"]})
            continue
        if signal["shadow_or_assist"] != "assist":
            blocked.append({"signal": signal, "errors": ["shadow_signal_not_routed"]})
            continue
        key = f"{signal['trading_day']}:{signal['symbol']}"
        existing = accepted_by_key.get(key)
        if existing is None:
            accepted_by_key[key] = signal
            continue
        accepted_by_key[key] = choose_stronger_signal(existing, signal)
    accepted = sorted(accepted_by_key.values(), key=lambda item: (str(item["trading_day"]), str(item["symbol"])))
    if not accepted:
        return {"accepted": accepted, "blocked": blocked, "output_path": ""}
    written_path = write_assist_signals(accepted, output_path)
    return {"accepted": accepted, "blocked": blocked, "output_path": written_path}


def accepted_signal_ids(result: BusResult) -> set[str]:
    return {str(signal["signal_id"]) for signal in result["accepted"]}


def forbidden_action_field_errors(signal: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for field_name in ("action_class", "reason_code"):
        value = str(signal.get(field_name, "")).upper()
        for token in FORBIDDEN_ACTION_TOKENS:
            if token in value:
                errors.append(f"forbidden_action_token:{field_name}:{token}")
    human_reason = str(signal.get("human_reason", ""))
    if human_reason_has_forbidden_action(human_reason):
        errors.append("forbidden_action_token:human_reason")
    return errors


def human_reason_has_forbidden_action(text: str) -> bool:
    upper = text.upper()
    compliance_markers = ("不产生", "禁止", "不自动", "不进入", "NOT ", "NO ")
    for token in FORBIDDEN_ACTION_TOKENS:
        if token in upper and not any(marker in text or marker in upper for marker in compliance_markers):
            return True
    return False


def choose_stronger_signal(left: AssistSignal, right: AssistSignal) -> AssistSignal:
    left_rank = action_rank(str(left["action_class"]))
    right_rank = action_rank(str(right["action_class"]))
    if right_rank > left_rank:
        merged = dict(right)
        merged["supersedes"] = list(right.get("supersedes", [])) + [str(left["signal_id"])]
        return merged
    merged = dict(left)
    if right_rank == left_rank:
        merged["conflicts_with"] = list(left.get("conflicts_with", [])) + [str(right["signal_id"])]
    return merged


def action_rank(action_class: str) -> int:
    rank_by_action = {"INFO": 0, "WATCH": 1, "MANUAL_CONFIRM": 2, "REJECT": 3, "RISK_BLOCK": 4}
    return rank_by_action.get(action_class, -1)


def write_assist_signals(signals: list[AssistSignal], output_path: Path) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        for signal in signals:
            handle.write(json.dumps(signal, ensure_ascii=False, sort_keys=True) + "\n")
    temp_path.replace(output_path)
    return str(output_path)


def is_iso_datetime(value: str) -> bool:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def int_value(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def float_value(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
