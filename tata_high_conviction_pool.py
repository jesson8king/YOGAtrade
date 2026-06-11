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
SCHEMA_VERSION = "tata_high_conviction_pool_v2"
PROJECT_NAME = "TATA High-Conviction Engine"
REGISTRY_SCHEMA_VERSION = "tata_high_conviction_candidate_registry_v1"
SCORECARD_SCHEMA_VERSION = "tata_signal_family_scorecard_v2"
MAX_POOL_SIZE = 2
# v2: entry requires at least one scorecard-eligible family GROUP (kpl_lock_king
# and three_line are one group due to 100% candidate overlap). Ranking uses the
# sum of best historical hit_3pct rate per eligible group, replacing the
# engineering aggregate_score which was permanently 0 under family blockers.
MIN_ELIGIBLE_FAMILY_GROUPS = 1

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


def eligible_family_info(candidate: JsonObject, families: dict[str, JsonObject]) -> list[JsonObject]:
    info: list[JsonObject] = []
    source_families = candidate.get("source_families") if isinstance(candidate.get("source_families"), list) else []
    for family_id in source_families:
        family = families.get(str(family_id))
        if not isinstance(family, dict):
            continue
        if family.get("readiness_status") != "eligible_for_conviction_input":
            continue
        performance = (
            family.get("prediction_performance") if isinstance(family.get("prediction_performance"), dict) else {}
        )
        info.append(
            {
                "family_id": str(family_id),
                "family_group": str(family.get("family_group") or family_id),
                "hit_3pct_t1_t2_rate": performance.get("hit_3pct_t1_t2_rate"),
                "stop_2pct_t1_t2_rate": performance.get("stop_2pct_t1_t2_rate"),
                "sample_count": performance.get("sample_count"),
            }
        )
    return info


def conviction_score(info: list[JsonObject]) -> float:
    best_by_group: dict[str, float] = {}
    for item in info:
        group = str(item.get("family_group"))
        rate = float(item.get("hit_3pct_t1_t2_rate") or 0.0)
        if rate > best_by_group.get(group, -1.0):
            best_by_group[group] = rate
    return round(sum(best_by_group.values()), 4)


def build_pool_candidates(registry: JsonObject, scorecard: JsonObject) -> tuple[list[JsonObject], list[JsonObject]]:
    families = family_status_by_id(scorecard)
    candidates = registry.get("candidates") if isinstance(registry.get("candidates"), list) else []
    records: list[JsonObject] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        info = eligible_family_info(candidate, families)
        groups = sorted({str(item.get("family_group")) for item in info})
        score = conviction_score(info)
        reasons: list[str] = []
        if len(groups) < MIN_ELIGIBLE_FAMILY_GROUPS:
            reasons.append(
                f"eligible_family_group_count_below_threshold:{len(groups)}<{MIN_ELIGIBLE_FAMILY_GROUPS}"
            )
        records.append(
            {
                "code": candidate.get("code"),
                "ts_code": candidate.get("ts_code"),
                "name": candidate.get("name"),
                "source_families": candidate.get("source_families", []),
                "eligible_families": info,
                "eligible_family_groups": groups,
                "conviction_score": score,
                "conviction_score_semantics": "sum_of_best_rolling_hit_3pct_rate_per_eligible_family_group",
                "legacy_aggregate_score": candidate.get("aggregate_score"),
                "gate_reasons": sorted(set(reasons)),
                "source_evidence_paths": candidate.get("evidence_paths", []),
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
            }
        )
    records.sort(
        key=lambda item: (
            -float(item.get("conviction_score") or 0.0),
            -sum(int(fam.get("sample_count") or 0) for fam in item.get("eligible_families", [])),
            str(item.get("code", "")),
        )
    )
    selected: list[JsonObject] = []
    rejected: list[JsonObject] = []
    for record in records:
        if record["gate_reasons"]:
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
            "min_eligible_family_groups": MIN_ELIGIBLE_FAMILY_GROUPS,
            "family_eligibility_source": "scorecard_rolling_truth_gate",
            "ranking": "sum_of_best_rolling_hit_3pct_rate_per_eligible_family_group",
            "gate_calibration_basis": "174_resolved_truth_samples_20260528_20260609",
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
