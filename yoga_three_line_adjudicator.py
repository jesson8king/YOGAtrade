#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shadow AI adjudication for the three primary YOGA strategy lines."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"

sys.path.insert(0, str(BASE_PATH))

from yoga_runtime import write_task_status
from yoga_three_line_contracts import ADJUDICATION_VERDICTS
from yoga_three_line_contracts import HARD_FILTER_STATES
from yoga_three_line_contracts import SCHEMA_ADJUDICATION_VERSION
from yoga_three_line_contracts import VERDICT_NAMESPACE
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import float_value
from yoga_three_line_contracts import now_iso
from yoga_three_line_contracts import read_json
from yoga_three_line_contracts import require_three_line_contracts
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import validate_no_trading_payload
from yoga_three_line_contracts import write_json
from yoga_three_line_evidence_builder import build_payload as build_evidence_payload
from yoga_three_line_evidence_builder import write_payload as write_evidence_payload


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run three-line AI adjudication in shadow mode.")
    parser.add_argument("command", choices=("run", "contract-test"))
    parser.add_argument("--date", default="")
    parser.add_argument("--trigger-time", default="09:35")
    parser.add_argument("--mode", choices=("live", "historical"), default="live")
    parser.add_argument("--ai-mode", choices=("deterministic", "llm-shadow"), default="deterministic")
    parser.add_argument("--evidence", default="")
    parser.add_argument("--max-candidates", type=int, default=12)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def present_lines(evidence: dict[str, Any]) -> list[str]:
    source_lines = evidence.get("source_lines", {})
    if not isinstance(source_lines, dict):
        return []
    return [name for name, row in source_lines.items() if isinstance(row, dict) and bool(row.get("present"))]


def hard_filter(evidence: dict[str, Any]) -> dict[str, Any]:
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    lines = present_lines(evidence)
    auction = evidence.get("auction_evidence") if isinstance(evidence.get("auction_evidence"), dict) else {}
    minute = evidence.get("minute_evidence") if isinstance(evidence.get("minute_evidence"), dict) else {}
    vwap = evidence.get("vwap_state") if isinstance(evidence.get("vwap_state"), dict) else {}
    sector = evidence.get("sector_evidence") if isinstance(evidence.get("sector_evidence"), dict) else {}
    freshness = evidence.get("data_freshness") if isinstance(evidence.get("data_freshness"), dict) else {}
    execution = evidence.get("execution_difficulty") if isinstance(evidence.get("execution_difficulty"), dict) else {}
    analogs = evidence.get("historical_analogs") if isinstance(evidence.get("historical_analogs"), dict) else {}
    overlap = evidence.get("cross_line_overlap") if isinstance(evidence.get("cross_line_overlap"), dict) else {}

    if not lines:
        blockers.append({"type": "three_lines_absent", "detail": "no primary source line is present"})
    freshness_grade = str(freshness.get("freshness_grade", "expired"))
    if freshness_grade in {"expired", "missing"}:
        blockers.append({"type": "freshness_expired", "detail": freshness})
    elif freshness_grade == "stale":
        warnings.append({"type": "freshness_stale_shadow_only", "detail": freshness})
    if str(auction.get("auction_payload_day_status", "unknown")) == "mismatched":
        blockers.append({"type": "auction_payload_day_mismatched", "detail": auction})
    if float_value(auction.get("auction_pct")) >= 9.0 and float_value(minute.get("close_0945_pct")) <= 2.0:
        blockers.append({"type": "high_open_instant_fail", "detail": {"auction": auction, "minute": minute}})
    if int(float_value(vwap.get("vwap_break_consecutive_bars"))) >= 2:
        blockers.append({"type": "vwap_break_not_reclaimed", "detail": vwap})
    if float_value(minute.get("latest_pct_vs_entry_close")) < 0.0 and "anchor_diffusion" in lines:
        blockers.append({"type": "below_observation_close", "detail": minute})
    if str(sector.get("inflow_direction", "unknown")) == "out":
        blockers.append({"type": "sector_inflow_flip", "detail": sector})

    execution_gap = execution.get("outstanding_execution_evidence_gap", [])
    if isinstance(execution_gap, list) and execution_gap:
        warnings.append({"type": "execution_evidence_gap_non_empty", "detail": execution_gap})
    if int(float_value(analogs.get("k"))) < 30:
        warnings.append({"type": "historical_analog_sample_lt_30", "detail": analogs})
    if int(float_value(overlap.get("independent_evidence_count"))) <= 1:
        warnings.append({"type": "independent_evidence_count_le_1", "detail": overlap})

    state = "PASS_TO_AI"
    if blockers:
        state = "MUST_BLOCK"
    elif warnings:
        state = "WARN"
    if state not in HARD_FILTER_STATES:
        raise AssertionError(f"invalid hard filter state: {state}")
    return {
        "state": state,
        "blockers": blockers,
        "warnings": warnings,
        "ai_allowed": state == "PASS_TO_AI",
        "ai_max_verdict": "HIGH_PRIORITY" if state == "PASS_TO_AI" else ("WATCH" if state == "WARN" else "INVALIDATED"),
    }


def deterministic_adjudication(evidence: dict[str, Any], filter_result: dict[str, Any]) -> dict[str, Any]:
    state = str(filter_result.get("state", "MUST_BLOCK"))
    analogs = evidence.get("historical_analogs") if isinstance(evidence.get("historical_analogs"), dict) else {}
    overlap = evidence.get("cross_line_overlap") if isinstance(evidence.get("cross_line_overlap"), dict) else {}
    hit_rate = float_value(analogs.get("hit_rate_t1"))
    stop_rate = float_value(analogs.get("stop_2pct_rate"))
    independent_count = int(float_value(overlap.get("independent_evidence_count")))
    if state == "MUST_BLOCK":
        verdict = "INVALIDATED"
        reasons = ["hard_filter_must_block"]
    elif state == "WARN":
        verdict = "WATCH"
        reasons = ["hard_filter_warn_caps_verdict"]
    elif independent_count >= 2 and hit_rate >= 0.6 and stop_rate <= 0.25:
        verdict = "HIGH_PRIORITY"
        reasons = ["multi_line_independent_evidence", "historical_analog_hit_rate_pass", "drawdown_proxy_pass"]
    else:
        verdict = "WATCH"
        reasons = ["shadow_observation_required", "promotion_gate_not_ready"]
    return {
        "adjudication_verdict": verdict,
        "historical_analog_hit_rate": hit_rate,
        "shadow_priority_candidate": shadow_priority_candidate(evidence, filter_result),
        "reasons": reasons[:3],
        "invalidation_conditions": evidence.get("invalidation_predicates", []),
        "execution_risk": evidence.get("execution_difficulty", {}),
        "data_quality_notes": {
            "hard_filter_state": state,
            "blockers": filter_result.get("blockers", []),
            "warnings": filter_result.get("warnings", []),
        },
        "fangtang_push_allowed": False,
        "manual_decision_only": True,
        "verdict_namespace": VERDICT_NAMESPACE,
        "ai_mode": "deterministic_shadow",
    }


def shadow_priority_candidate(evidence: dict[str, Any], filter_result: dict[str, Any]) -> dict[str, Any]:
    state = str(filter_result.get("state", "MUST_BLOCK"))
    if state == "MUST_BLOCK":
        return {
            "eligible": False,
            "tier": "blocked",
            "reason": "hard_filter_must_block",
            "informational_for_observability": True,
        }
    analogs = evidence.get("historical_analogs") if isinstance(evidence.get("historical_analogs"), dict) else {}
    overlap = evidence.get("cross_line_overlap") if isinstance(evidence.get("cross_line_overlap"), dict) else {}
    execution = evidence.get("execution_difficulty") if isinstance(evidence.get("execution_difficulty"), dict) else {}
    hit_rate = float_value(analogs.get("hit_rate_t1"))
    stop_rate = float_value(analogs.get("stop_2pct_rate"))
    sample_count = int(float_value(analogs.get("k")))
    independent_count = int(float_value(overlap.get("independent_evidence_count")))
    execution_gap = execution.get("outstanding_execution_evidence_gap", [])
    has_execution_gap = isinstance(execution_gap, list) and len(execution_gap) > 0
    if sample_count >= 30 and hit_rate >= 0.6 and stop_rate <= 0.25:
        tier = "multi_line_strong" if independent_count >= 2 else "single_line_strong"
        return {
            "eligible": True,
            "tier": tier,
            "reason": "shadow_candidate_only_execution_or_single_line_caps_official_verdict",
            "informational_for_observability": True,
            "sample_count": sample_count,
            "hit_rate_t1": hit_rate,
            "stop_2pct_rate": stop_rate,
            "independent_evidence_count": independent_count,
            "execution_gap_present": has_execution_gap,
        }
    return {
        "eligible": False,
        "tier": "insufficient_shadow_strength",
        "reason": "historical_strength_threshold_not_met",
        "informational_for_observability": True,
        "sample_count": sample_count,
        "hit_rate_t1": hit_rate,
        "stop_2pct_rate": stop_rate,
        "independent_evidence_count": independent_count,
        "execution_gap_present": has_execution_gap,
    }


def adjudication_prompt(evidence: dict[str, Any], filter_result: dict[str, Any]) -> str:
    compact = {
        "code": evidence.get("code"),
        "name": evidence.get("name"),
        "source_lines": evidence.get("source_lines"),
        "cross_line_overlap": evidence.get("cross_line_overlap"),
        "auction_evidence": evidence.get("auction_evidence"),
        "minute_evidence": evidence.get("minute_evidence"),
        "vwap_state": evidence.get("vwap_state"),
        "sector_evidence": evidence.get("sector_evidence"),
        "historical_analogs": evidence.get("historical_analogs"),
        "execution_difficulty": evidence.get("execution_difficulty"),
        "data_freshness": evidence.get("data_freshness"),
        "hard_filter": filter_result,
    }
    return (
        "You are the YOGA three-line manual-advice adjudicator. "
        "Read only the JSON evidence. Do not infer from external market data. "
        "Output strict JSON only with adjudication_verdict in "
        f"{list(ADJUDICATION_VERDICTS)}. "
        "Never output BUY, SELL, AUTO_PASS, position size, order price, or broker action. "
        "If execution evidence gap is non-empty, the highest allowed verdict is WATCH. "
        "If independent_evidence_count <= 1, the highest allowed verdict is WATCH. "
        "historical_analog_hit_rate may only be accepted or lowered, never raised. "
        "fangtang_push_allowed must be false in shadow mode. "
        f"Evidence JSON: {json.dumps(compact, ensure_ascii=False, sort_keys=True)}"
    )


def extract_json_object(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, flags=re.S)
    if not match:
        raise ValueError("LLM response did not contain a JSON object")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise TypeError("LLM JSON response must be an object")
    return data


def llm_shadow_adjudication(evidence: dict[str, Any], filter_result: dict[str, Any]) -> dict[str, Any]:
    if str(filter_result.get("state")) != "PASS_TO_AI":
        return deterministic_adjudication(evidence, filter_result)
    from yoga_ai_router import ai_router
    response = ai_router.call("three_line_advisor", adjudication_prompt(evidence, filter_result), timeout=12, max_tokens=900)
    if not response:
        raise RuntimeError("three_line_advisor returned empty response")
    data = extract_json_object(response)
    verdict = str(data.get("adjudication_verdict", ""))
    if verdict not in ADJUDICATION_VERDICTS:
        raise ValueError(f"invalid adjudication_verdict from LLM: {verdict}")
    data["fangtang_push_allowed"] = False
    data["manual_decision_only"] = True
    data["verdict_namespace"] = VERDICT_NAMESPACE
    data["ai_mode"] = "llm_shadow"
    return data


def adjudicate_one(evidence: dict[str, Any], ai_mode: str) -> dict[str, Any]:
    require_three_line_contracts()
    filter_result = hard_filter(evidence)
    if ai_mode == "llm-shadow":
        verdict = llm_shadow_adjudication(evidence, filter_result)
    else:
        verdict = deterministic_adjudication(evidence, filter_result)
    validate_no_trading_payload(verdict)
    return {
        "schema_version": SCHEMA_ADJUDICATION_VERSION,
        "generated_at": now_iso(),
        "verdict_namespace": VERDICT_NAMESPACE,
        "code": evidence.get("code"),
        "ts_code": evidence.get("ts_code"),
        "name": evidence.get("name"),
        "trade_date": evidence.get("trade_date"),
        "trigger_ts": evidence.get("trigger_ts"),
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "promotion_gate_ready": False,
        "shadow_mode": True,
        "hard_filter": filter_result,
        "adjudication": verdict,
        "evidence_ref": {
            "schema_version": evidence.get("schema_version"),
            "source_lines": present_lines(evidence),
            "historical_analogs": evidence.get("historical_analogs"),
            "execution_difficulty": evidence.get("execution_difficulty"),
            "data_freshness": evidence.get("data_freshness"),
        },
    }


def freshness_grade_counts(records: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records:
        evidence_ref = record.get("evidence_ref") if isinstance(record.get("evidence_ref"), dict) else {}
        freshness = evidence_ref.get("data_freshness") if isinstance(evidence_ref.get("data_freshness"), dict) else {}
        grade = str(freshness.get("freshness_grade", "unknown"))
        counts[grade] = counts.get(grade, 0) + 1
    return dict(sorted(counts.items()))


def load_or_build_evidence(args: argparse.Namespace) -> dict[str, Any]:
    if str(args.evidence):
        return read_json(Path(str(args.evidence)))
    trade_date = str(args.date or today_key())
    payload = build_evidence_payload(trade_date, str(args.trigger_time), str(args.mode), int(args.max_candidates))
    if bool(args.write):
        write_evidence_payload(payload)
    return payload


def build_adjudication_payload(args: argparse.Namespace) -> dict[str, Any]:
    evidence_payload = load_or_build_evidence(args)
    evidences = evidence_payload.get("evidences", [])
    if not isinstance(evidences, list):
        raise TypeError("evidence payload must contain evidences list")
    records = [adjudicate_one(evidence, str(args.ai_mode)) for evidence in evidences if isinstance(evidence, dict)]
    shadow_priority = [
        record for record in records
        if bool(((record.get("adjudication") or {}).get("shadow_priority_candidate") or {}).get("eligible"))
    ]
    shadow_priority_tiers: dict[str, int] = {}
    for record in shadow_priority:
        candidate = (record.get("adjudication") or {}).get("shadow_priority_candidate")
        tier = str(candidate.get("tier", "unknown")) if isinstance(candidate, dict) else "unknown"
        shadow_priority_tiers[tier] = shadow_priority_tiers.get(tier, 0) + 1
    trade_date = str(evidence_payload.get("trade_date") or args.date or today_key())
    summary = {
        "record_count": len(records),
        "high_priority_count": sum(1 for row in records if row.get("adjudication", {}).get("adjudication_verdict") == "HIGH_PRIORITY"),
        "official_high_priority_count": sum(1 for row in records if row.get("adjudication", {}).get("adjudication_verdict") == "HIGH_PRIORITY"),
        "shadow_priority_candidate_count": len(shadow_priority),
        "shadow_priority_candidate_tier_counts": dict(sorted(shadow_priority_tiers.items())),
        "watch_count": sum(1 for row in records if row.get("adjudication", {}).get("adjudication_verdict") == "WATCH"),
        "invalidated_count": sum(1 for row in records if row.get("adjudication", {}).get("adjudication_verdict") == "INVALIDATED"),
        "no_action_count": sum(1 for row in records if row.get("adjudication", {}).get("adjudication_verdict") == "NO_ACTION"),
        "fangtang_push_allowed_count": sum(1 for row in records if bool(row.get("adjudication", {}).get("fangtang_push_allowed"))),
        "freshness_grade_counts": freshness_grade_counts(records),
        "shadow_mode": True,
    }
    return {
        "schema_version": SCHEMA_ADJUDICATION_VERSION,
        "generated_at": now_iso(),
        "verdict_namespace": VERDICT_NAMESPACE,
        "trade_date": trade_date,
        "trigger_time": str(args.trigger_time),
        "ai_mode": str(args.ai_mode),
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "promotion_gate_ready": False,
        "shadow_mode": True,
        "summary": summary,
        "records": records,
        "notes": [
            "Day-0 adjudication is shadow-only.",
            "Fangtang is disabled until the promotion gate passes.",
            "The adjudication namespace is isolated from AI Gate decisions.",
        ],
    }


def write_adjudication_payload(payload: dict[str, Any]) -> None:
    trade_date = str(payload["trade_date"])
    trigger_time = str(payload["trigger_time"]).replace(":", "")
    latest_path = TRACK_PATH / "three_line_ai_adjudication_latest.json"
    dated_path = TRACK_PATH / f"three_line_ai_adjudication_{trade_date}_{trigger_time}.json"
    jsonl_path = TRACK_PATH / f"three_line_ai_adjudication_{trade_date}.jsonl"
    invalidation_path = TRACK_PATH / f"three_line_invalidation_ledger_{trade_date}.jsonl"
    write_json(latest_path, payload)
    write_json(dated_path, payload)
    append_jsonl(jsonl_path, payload)
    for record in payload.get("records", []):
        if not isinstance(record, dict):
            continue
        if record.get("adjudication", {}).get("adjudication_verdict") == "INVALIDATED":
            append_jsonl(invalidation_path, record)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if str(args.command) == "contract-test":
        require_three_line_contracts()
        print(json.dumps({"ok": True, "verdict_namespace": VERDICT_NAMESPACE}, ensure_ascii=False))
        return 0
    payload = build_adjudication_payload(args)
    if bool(args.write):
        write_adjudication_payload(payload)
    write_task_status("success", "three_line_ai_adjudication_shadow_built", summary=payload["summary"])
    print(json.dumps({"summary": payload["summary"], "trade_date": payload["trade_date"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
