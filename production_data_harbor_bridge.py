#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bridge Data Harbor reports into the production envelope/gateway ledger."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, TypedDict

from production_gateway import evaluate_envelope, write_decision
from production_signal_envelope import FROZEN_ACTIONS, SCHEMA_VERSION


class DataHarborGatewayOutputs(TypedDict):
    envelope: dict[str, Any]
    decision: dict[str, Any]
    decision_path: str


def build_data_harbor_envelope(
    *,
    date_key: str,
    session: str,
    generated_at: str,
    markdown_path: str,
    summary_path: str,
    diagnostic_context: dict[str, Any],
) -> dict[str, Any]:
    created_at = _normalize_created_at(generated_at)
    envelope_id = f"pse_{date_key}_{created_at.strftime('%H%M%S')}_data_harbor_{_slug(session)}"
    return {
        "schema_version": SCHEMA_VERSION,
        "envelope_id": envelope_id,
        "source_module": "data_harbor",
        "signal_type": "info_report",
        "trade_date": date_key,
        "created_at": created_at.isoformat(timespec="seconds"),
        "valid_until": (created_at + timedelta(hours=16)).isoformat(timespec="seconds"),
        "ts_code": "",
        "name": "",
        "evidence_strength": 50.0,
        "data_freshness": "same_day",
        "freshness_age_seconds": 0,
        "sample_status": "not_applicable",
        "recommended_human_action": "read_only",
        "forbidden_actions": list(FROZEN_ACTIONS),
        "evidence_paths": [markdown_path, summary_path],
        "diagnostic_context": diagnostic_context,
        "metadata": {
            "session": session,
            "gateway_boundary": "information_only_l1",
        },
    }


def write_data_harbor_gateway_outputs(
    *,
    date_key: str,
    session: str,
    generated_at: str,
    markdown_path: str,
    summary_path: str,
    diagnostic_context: dict[str, Any],
) -> DataHarborGatewayOutputs:
    envelope = build_data_harbor_envelope(
        date_key=date_key,
        session=session,
        generated_at=generated_at,
        markdown_path=markdown_path,
        summary_path=summary_path,
        diagnostic_context=diagnostic_context,
    )
    decision = evaluate_envelope(envelope)
    decision_path = write_decision(decision, date_key)
    return {
        "envelope": envelope,
        "decision": decision,
        "decision_path": str(decision_path),
    }


def _normalize_created_at(value: str) -> datetime:
    text = str(value or "").strip()
    if text:
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
    return datetime.now()


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(value).lower()).strip("_")
    return slug or "unknown"
