#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail-closed production gateway for YOGA signal envelopes."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict

from jaeger_core import TRACK_PATH, safe_json_save
from production_signal_envelope import (
    FROZEN_ACTIONS,
    ProductionLevel,
    validate_envelope,
)
from yoga_runtime import write_task_status


SCHEMA_VERSION = "production_gateway_decision_v1"
LEVEL_RANK: dict[ProductionLevel, int] = {"L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4, "L5": 5}
ROUTE_BY_LEVEL: dict[ProductionLevel, str] = {
    "L0": "ledger_only",
    "L1": "summary_push_candidate",
    "L2": "strong_push_candidate_manual_only",
    "L3": "paper_ledger_candidate",
    "L4": "brain_review_candidate",
    "L5": "manual_trade_candidate",
}
ALLOWED_OUTPUTS_BY_LEVEL: dict[ProductionLevel, list[str]] = {
    "L0": ["write_ledger"],
    "L1": ["write_ledger", "summary_push"],
    "L2": ["write_ledger", "strong_push", "manual_review"],
    "L3": ["write_ledger", "paper_ledger", "manual_review"],
    "L4": ["write_ledger", "brain_review", "manual_review"],
    "L5": ["write_ledger", "manual_trade_candidate", "manual_review"],
}


class GatewayDecision(TypedDict):
    schema_version: str
    generated_at: str
    envelope_id: str
    source_module: str
    computed_level: ProductionLevel
    route: str
    allowed_outputs: list[str]
    forbidden_actions: list[str]
    fail_closed: bool
    validation_errors: list[str]
    reasons: list[str]
    dedupe_key: str
    diagnostic_context: dict[str, Any]


def evaluate_envelope(envelope: dict[str, Any]) -> GatewayDecision:
    validation = validate_envelope(envelope)
    envelope_id = str(envelope.get("envelope_id", "invalid_envelope"))
    source_module = str(envelope.get("source_module", "unknown_source"))
    if not validation["ok"]:
        return _decision(
            envelope,
            "L0",
            True,
            validation["errors"],
            ["fail_closed_invalid_envelope"],
        )

    level, reasons = _compute_level(envelope)
    return _decision(envelope, level, False, [], reasons)


def write_decision(decision: GatewayDecision, date_key: str) -> Path:
    out_path = Path(TRACK_PATH) / f"production_gateway_decision_{date_key}_{decision['envelope_id']}.json"
    ok = safe_json_save(str(out_path), decision, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save production gateway decision: {out_path}")
    return out_path


def main(argv: Sequence[str]) -> int:
    args = _parse_args(argv)
    with open(args.envelope_path, "r", encoding="utf-8") as file_obj:
        envelope = json.load(file_obj)
    if not isinstance(envelope, dict):
        raise TypeError(f"envelope root must be object: {args.envelope_path}")
    decision = evaluate_envelope(envelope)
    output_path = ""
    if args.write:
        output_path = str(write_decision(decision, str(envelope.get("trade_date", "unknown"))))
    write_task_status(
        "success" if not decision["fail_closed"] else "partial_success",
        "production gateway decision built",
        summary={
            "computed_level": decision["computed_level"],
            "route": decision["route"],
            "fail_closed": decision["fail_closed"],
            "validation_errors": decision["validation_errors"],
        },
        output_path=output_path,
    )
    print(json.dumps({"decision": decision, "output_path": output_path}, ensure_ascii=False, indent=2))
    return 0


def _compute_level(envelope: dict[str, Any]) -> tuple[ProductionLevel, list[str]]:
    source_module = str(envelope["source_module"])
    signal_type = str(envelope["signal_type"])
    freshness = str(envelope["data_freshness"])
    sample_status = str(envelope["sample_status"])
    evidence_strength = float(envelope["evidence_strength"])
    freshness_age_seconds = int(envelope["freshness_age_seconds"])
    diagnostic_context = envelope.get("diagnostic_context", {})
    if not isinstance(diagnostic_context, dict):
        diagnostic_context = {}

    if source_module == "data_harbor":
        if signal_type != "info_report":
            return "L0", ["data_harbor_non_info_report_forced_l0"]
        return "L1", ["data_harbor_information_only_l1"]

    if source_module == "intraday_watch":
        if freshness != "live" or freshness_age_seconds > 60:
            return "L1", ["intraday_watch_stale_or_not_live_downgraded_l1"]
        if signal_type == "intraday_anomaly" and sample_status == "live_verified" and evidence_strength >= 70.0:
            return "L2", ["intraday_watch_live_anomaly_manual_strong_push_l2"]
        return "L1", ["intraday_watch_observation_l1"]

    if source_module == "catalyst_hunter":
        if sample_status == "live_walk_forward_accepted":
            return "L1", ["catalyst_hunter_live_walk_forward_accepted_l1_only"]
        return "L0", ["catalyst_hunter_shadow_or_unaccepted_l0"]

    if source_module == "three_line_adjudicator":
        return "L0", ["three_line_shadow_diagnostic_only_gateway_must_not_route"]

    if source_module in {"kpl_lock_king", "kpl_observation_acceptance"}:
        if freshness == "live" and freshness_age_seconds <= 60 and evidence_strength >= 65.0:
            return "L1", ["kpl_observation_summary_only_l1"]
        return "L0", ["kpl_not_live_or_weak_l0"]

    if source_module == "focus_news_context":
        route_hint = str(diagnostic_context.get("route_hint", ""))
        if signal_type != "news_context":
            return "L0", ["focus_news_non_context_forced_l0"]
        if evidence_strength >= 82.0 and sample_status == "news_event_detected" and route_hint == "manual_review_now":
            return "L2", ["focus_news_material_event_manual_review_l2"]
        if evidence_strength >= 55.0:
            return "L1", ["focus_news_summary_context_l1"]
        return "L0", ["focus_news_ledger_only_l0"]

    if source_module == "brain_review":
        return "L4", ["brain_review_output_review_only_l4"]

    return "L0", [f"unknown_source_forced_l0:{source_module}"]


def _decision(
    envelope: dict[str, Any],
    level: ProductionLevel,
    fail_closed: bool,
    validation_errors: list[str],
    reasons: list[str],
) -> GatewayDecision:
    diagnostic_context = envelope.get("diagnostic_context", {})
    if not isinstance(diagnostic_context, dict):
        diagnostic_context = {}
    source_module = str(envelope.get("source_module", "unknown_source"))
    ts_code = str(envelope.get("ts_code", "") or "market")
    trade_date = str(envelope.get("trade_date", "unknown_date"))
    signal_type = str(envelope.get("signal_type", "unknown_signal"))
    dedupe_key = f"{trade_date}:{source_module}:{ts_code}:{signal_type}"
    if source_module == "focus_news_context":
        session = str(diagnostic_context.get("session", "") or "unknown_session")
        dedupe_key = f"{dedupe_key}:{session}"
    level = _cap_level(level)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "envelope_id": str(envelope.get("envelope_id", "invalid_envelope")),
        "source_module": source_module,
        "computed_level": level,
        "route": ROUTE_BY_LEVEL[level],
        "allowed_outputs": ALLOWED_OUTPUTS_BY_LEVEL[level],
        "forbidden_actions": list(FROZEN_ACTIONS),
        "fail_closed": fail_closed,
        "validation_errors": validation_errors,
        "reasons": reasons,
        "dedupe_key": dedupe_key,
        "diagnostic_context": diagnostic_context,
    }


def _cap_level(level: ProductionLevel) -> ProductionLevel:
    if LEVEL_RANK[level] > LEVEL_RANK["L5"]:
        return "L5"
    return level


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate a production signal envelope through the fail-closed gateway.")
    parser.add_argument("envelope_path")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
