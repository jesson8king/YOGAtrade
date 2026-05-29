#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strict production signal envelope contract for YOGA module outputs."""

from __future__ import annotations

import os
import re
from typing import Any, Literal, TypedDict


SCHEMA_VERSION = "production_signal_envelope_v1"
ENVELOPE_ID_RE = re.compile(r"^pse_[0-9]{8}_[0-9]{6}_[a-z0-9_]{3,80}$")
TRADE_DATE_RE = re.compile(r"^[0-9]{8}$")
IMMUTABLE_DATE_RE = re.compile(r"(20[0-9]{6})")
FROZEN_ACTIONS = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "POSITION", "ORDER", "BROKER_ACTION")

ProductionLevel = Literal["L0", "L1", "L2", "L3", "L4", "L5"]
SourceModule = Literal[
    "data_harbor",
    "intraday_watch",
    "catalyst_hunter",
    "three_line_adjudicator",
    "kpl_lock_king",
    "kpl_observation_acceptance",
    "focus_news_context",
    "brain_review",
    "manual_import",
]
SignalType = Literal[
    "info_report",
    "intraday_anomaly",
    "catalyst_observation",
    "shadow_diagnostic",
    "kpl_watch",
    "news_context",
    "review_only",
    "manual_fact",
]
DataFreshness = Literal["live", "same_day", "stale", "unknown"]
SampleStatus = Literal[
    "not_applicable",
    "live_verified",
    "shadow_only",
    "historical_replay",
    "insufficient_live",
    "live_walk_forward_accepted",
    "news_event_detected",
]
HumanAction = Literal["read_only", "observe", "manual_review", "paper_record", "brain_review"]


class ProductionSignalEnvelope(TypedDict, total=False):
    schema_version: str
    envelope_id: str
    source_module: SourceModule
    signal_type: SignalType
    trade_date: str
    created_at: str
    valid_until: str
    ts_code: str
    name: str
    theme: str
    theme_version: str
    evidence_strength: float
    data_freshness: DataFreshness
    freshness_age_seconds: int
    sample_status: SampleStatus
    recommended_human_action: HumanAction
    forbidden_actions: list[str]
    evidence_paths: list[str]
    diagnostic_context: dict[str, Any]
    metadata: dict[str, Any]


class EnvelopeValidation(TypedDict):
    ok: bool
    errors: list[str]


REQUIRED_FIELDS: tuple[str, ...] = (
    "schema_version",
    "envelope_id",
    "source_module",
    "signal_type",
    "trade_date",
    "created_at",
    "valid_until",
    "evidence_strength",
    "data_freshness",
    "freshness_age_seconds",
    "sample_status",
    "recommended_human_action",
    "forbidden_actions",
    "evidence_paths",
)
SOURCE_MODULES: set[str] = set(SourceModule.__args__)  # type: ignore[attr-defined]
SIGNAL_TYPES: set[str] = set(SignalType.__args__)  # type: ignore[attr-defined]
DATA_FRESHNESS_VALUES: set[str] = set(DataFreshness.__args__)  # type: ignore[attr-defined]
SAMPLE_STATUS_VALUES: set[str] = set(SampleStatus.__args__)  # type: ignore[attr-defined]
HUMAN_ACTION_VALUES: set[str] = set(HumanAction.__args__)  # type: ignore[attr-defined]
FORBIDDEN_SELF_DECLARED_FIELDS: tuple[str, ...] = (
    "allowed_production_level",
    "production_level",
    "gateway_level",
    "action",
    "trade_action",
    "position_pct",
    "entry_price",
    "stop_loss",
    "target",
)


def validate_envelope(envelope: dict[str, Any]) -> EnvelopeValidation:
    errors: list[str] = []
    if not isinstance(envelope, dict):
        return {"ok": False, "errors": ["envelope_root_must_be_object"]}

    for field_name in REQUIRED_FIELDS:
        if field_name not in envelope:
            errors.append(f"missing_required_field:{field_name}")

    for field_name in FORBIDDEN_SELF_DECLARED_FIELDS:
        if field_name in envelope:
            errors.append(f"forbidden_field:{field_name}")

    if envelope.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"unsupported_schema_version:{envelope.get('schema_version')}")
    if not _is_non_empty_string(envelope.get("envelope_id")) or not ENVELOPE_ID_RE.match(str(envelope.get("envelope_id"))):
        errors.append("invalid_envelope_id")
    if str(envelope.get("source_module", "")) not in SOURCE_MODULES:
        errors.append(f"invalid_source_module:{envelope.get('source_module')}")
    if str(envelope.get("signal_type", "")) not in SIGNAL_TYPES:
        errors.append(f"invalid_signal_type:{envelope.get('signal_type')}")
    if not TRADE_DATE_RE.match(str(envelope.get("trade_date", ""))):
        errors.append("invalid_trade_date")
    if str(envelope.get("data_freshness", "")) not in DATA_FRESHNESS_VALUES:
        errors.append(f"invalid_data_freshness:{envelope.get('data_freshness')}")
    if str(envelope.get("sample_status", "")) not in SAMPLE_STATUS_VALUES:
        errors.append(f"invalid_sample_status:{envelope.get('sample_status')}")
    if str(envelope.get("recommended_human_action", "")) not in HUMAN_ACTION_VALUES:
        errors.append(f"invalid_recommended_human_action:{envelope.get('recommended_human_action')}")
    if _float_value(envelope.get("evidence_strength"), -1.0) < 0.0 or _float_value(envelope.get("evidence_strength"), 101.0) > 100.0:
        errors.append("invalid_evidence_strength")
    if _int_value(envelope.get("freshness_age_seconds"), -1) < 0:
        errors.append("invalid_freshness_age_seconds")

    forbidden_actions = envelope.get("forbidden_actions")
    if not isinstance(forbidden_actions, list):
        errors.append("forbidden_actions_must_be_list")
    else:
        normalized_actions = {str(item).upper() for item in forbidden_actions}
        for action in FROZEN_ACTIONS:
            if action not in normalized_actions:
                errors.append(f"missing_frozen_forbidden_action:{action}")

    evidence_paths = envelope.get("evidence_paths")
    if not isinstance(evidence_paths, list) or not evidence_paths:
        errors.append("evidence_paths_must_be_non_empty_list")
    elif any(not _is_immutable_evidence_path(str(path)) for path in evidence_paths):
        errors.append("evidence_paths_must_point_to_immutable_snapshots")

    theme = envelope.get("theme")
    if _is_non_empty_string(theme) and not _is_non_empty_string(envelope.get("theme_version")):
        errors.append("theme_version_required_when_theme_present")

    return {"ok": not errors, "errors": errors}


def immutable_evidence_path(path: str) -> bool:
    return _is_immutable_evidence_path(path)


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _float_value(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _int_value(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _is_immutable_evidence_path(path: str) -> bool:
    basename = os.path.basename(path)
    if "latest" in basename.lower():
        return False
    if not IMMUTABLE_DATE_RE.search(basename):
        return False
    return True
