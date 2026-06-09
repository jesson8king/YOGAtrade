#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA high-conviction pool from registry and scorecard."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
SCHEMA_VERSION = "tata_high_conviction_pool_v1"
PROJECT_NAME = "TATA High-Conviction Engine"
REGISTRY_SCHEMA_VERSION = "tata_high_conviction_candidate_registry_v1"
SCORECARD_SCHEMA_VERSION = "tata_signal_family_scorecard_v1"
MAX_POOL_SIZE = 2
MIN_CLEAN_CORE_FAMILY_COUNT = 2
MIN_AGGREGATE_SCORE = 80.0

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json
from tata_high_conviction_contracts import validate_no_trading_payload


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only TATA high-conviction pool.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: path={path}")
    return data


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def validation_result(status: str, error: str) -> JsonObject:
    return {"status": status, "error": error}


def validate_registry(registry_path: Path, registry: JsonObject, trade_date: str) -> JsonObject:
    if not registry_path.exists():
        return validation_result("registry_missing", f"registry missing: {artifact_ref(registry_path)}")
    if registry.get("schema_version") != REGISTRY_SCHEMA_VERSION:
        return validation_result("registry_invalid", f"schema={registry.get('schema_version')}")
    if registry.get("trade_date") != trade_date:
        return validation_result("registry_date_mismatch", f"trade_date={registry.get('trade_date')} expected={trade_date}")
    if not isinstance(registry.get("candidates"), list):
        return validation_result("registry_invalid", "candidates must be list")
    return validation_result("ok", "")


def validate_scorecard(scorecard_path: Path, scorecard: JsonObject, trade_date: str) -> JsonObject:
    if not scorecard_path.exists():
        return validation_result("scorecard_missing", f"scorecard missing: {artifact_ref(scorecard_path)}")
    if scorecard.get("schema_version") != SCORECARD_SCHEMA_VERSION:
        return validation_result("scorecard_invalid", f"schema={scorecard.get('schema_version')}")
    if scorecard.get("trade_date") != trade_date:
        return validation_result("scorecard_date_mismatch", f"trade_date={scorecard.get('trade_date')} expected={trade_date}")
    if not isinstance(scorecard.get("families"), list):
        return validation_result("scorecard_invalid", "families must be list")
    return validation_result("ok", "")


def family_status_by_id(scorecard: JsonObject) -> dict[str, JsonObject]:
    families = scorecard.get("families") if isinstance(scorecard.get("families"), list) else []
    return {str(item.get("family_id")): item for item in families if isinstance(item, dict)}


def candidate_gate_reasons(candidate: JsonObject, families: dict[str, JsonObject]) -> list[str]:
    reasons: list[str] = []
    clean_families = candidate.get("clean_core_source_families")
    if not isinstance(clean_families, list):
        reasons.append("clean_core_source_families_missing")
        clean_families = []
    if len(clean_families) < MIN_CLEAN_CORE_FAMILY_COUNT:
        reasons.append(f"clean_core_family_count_below_threshold:{len(clean_families)}<{MIN_CLEAN_CORE_FAMILY_COUNT}")
    aggregate_score = float(candidate.get("aggregate_score") or 0.0)
    if aggregate_score < MIN_AGGREGATE_SCORE:
        reasons.append(f"aggregate_score_below_threshold:{aggregate_score}<{MIN_AGGREGATE_SCORE}")
    if candidate.get("pool_eligible") is not True:
        reasons.append("registry_pool_eligible_false")
    candidate_blockers = candidate.get("blockers") if isinstance(candidate.get("blockers"), list) else []
    if candidate_blockers:
        reasons.append("candidate_blockers_present")
    for family_id in clean_families:
        family = families.get(str(family_id))
        if not isinstance(family, dict):
            reasons.append(f"family_missing_in_scorecard:{family_id}")
            continue
        if family.get("readiness_status") != "eligible_for_conviction_input":
            reasons.append(f"family_not_eligible:{family_id}")
        blockers = family.get("blockers") if isinstance(family.get("blockers"), list) else []
        if blockers:
            reasons.append(f"family_blockers_present:{family_id}")
    return sorted(set(reasons))


def build_pool_candidates(registry: JsonObject, scorecard: JsonObject) -> tuple[list[JsonObject], list[JsonObject]]:
    families = family_status_by_id(scorecard)
    selected: list[JsonObject] = []
    rejected: list[JsonObject] = []
    candidates = registry.get("candidates") if isinstance(registry.get("candidates"), list) else []
    sorted_candidates = sorted(candidates, key=lambda item: float(item.get("aggregate_score") or 0.0), reverse=True)
    for candidate in sorted_candidates:
        if not isinstance(candidate, dict):
            continue
        reasons = candidate_gate_reasons(candidate, families)
        record = {
            "code": candidate.get("code"),
            "ts_code": candidate.get("ts_code"),
            "name": candidate.get("name"),
            "clean_core_source_families": candidate.get("clean_core_source_families", []),
            "aggregate_score": candidate.get("aggregate_score"),
            "gate_reasons": reasons,
            "source_evidence_paths": candidate.get("evidence_paths", []),
            "read_only": True,
            "manual_decision_only": True,
            "auto_trade_eligible": False,
            "trading_chain_connected": False,
        }
        if reasons:
            rejected.append(record)
            continue
        if len(selected) < MAX_POOL_SIZE:
            selected.append(record)
        else:
            record["gate_reasons"] = ["pool_size_limit_reached"]
            rejected.append(record)
    return selected, rejected


def build_payload(trade_date: str) -> JsonObject:
    registry_path = TRACK_PATH / f"high_conviction_candidate_registry_{trade_date}.json"
    scorecard_path = TRACK_PATH / f"signal_family_scorecard_{trade_date}.json"
    registry = read_json(registry_path)
    scorecard = read_json(scorecard_path)
    registry_validation = validate_registry(registry_path, registry, trade_date)
    scorecard_validation = validate_scorecard(scorecard_path, scorecard, trade_date)
    if registry_validation["status"] == "ok" and scorecard_validation["status"] == "ok":
        pool, rejected = build_pool_candidates(registry, scorecard)
    else:
        pool = []
        rejected = []
    status_counts: dict[str, int] = {}
    for record in rejected:
        for reason in record.get("gate_reasons", []):
            key = str(reason)
            status_counts[key] = status_counts.get(key, 0) + 1
    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "input_registry_path": artifact_ref(registry_path),
        "input_scorecard_path": artifact_ref(scorecard_path),
        "registry_validation": registry_validation,
        "scorecard_validation": scorecard_validation,
        "data_policy": {
            "uses_candidate_registry": True,
            "uses_signal_family_scorecard": True,
            "uses_tushare_minute": False,
            "uses_relay_5min": False,
            "uses_data_harbor_for_truth": False,
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "gate_policy": {
            "max_pool_size": MAX_POOL_SIZE,
            "min_clean_core_family_count": MIN_CLEAN_CORE_FAMILY_COUNT,
            "min_aggregate_score": MIN_AGGREGATE_SCORE,
            "requires_registry_pool_eligible": True,
            "requires_scorecard_family_eligible": True,
            "prediction_success_claimed": False,
        },
        "summary": {
            "input_candidate_count": len(registry.get("candidates", [])) if isinstance(registry.get("candidates"), list) else 0,
            "selected_count": len(pool),
            "rejected_count": len(rejected),
            "high_conviction_pool_count": len(pool),
            "empty_pool_reason": "no_candidate_passed_conviction_gate" if not pool else "",
            "gate_reason_counts": dict(sorted(status_counts.items())),
            "prediction_success_claimed": False,
        },
        "high_conviction_pool": pool,
        "rejected_candidates": rejected,
    }


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"high_conviction_pool_{trade_date}.json"
    latest_path = TRACK_PATH / "high_conviction_pool_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = build_payload(trade_date)
    if args.write:
        payload["written_paths"] = write_payload(payload)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
