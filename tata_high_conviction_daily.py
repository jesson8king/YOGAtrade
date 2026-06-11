#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run the read-only TATA high-conviction daily chain and acceptance checks."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

import tata_high_conviction_candidate_registry as candidate_registry
import tata_high_conviction_pool as conviction_pool
import tata_high_conviction_truth_resolver as truth_resolver
import tata_signal_family_scorecard as scorecard
from tata_high_conviction_contracts import HighConvictionContractError
from tata_high_conviction_contracts import validate_no_trading_payload
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
SCHEMA_VERSION = "tata_high_conviction_daily_acceptance_v1"
PROJECT_NAME = "TATA High-Conviction Engine"
TRUTH_BACKFILL_LIMIT = 3
REGISTRY_FILE_PATTERN = re.compile(r"high_conviction_candidate_registry_(\d{8})\.json")
TRUTH_FILE_PATTERN = re.compile(r"high_conviction_truth_resolution_(\d{8})\.json")


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the read-only TATA high-conviction daily chain.")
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


def artifact_check(name: str, passed: bool, detail: str) -> JsonObject:
    return {
        "name": name,
        "passed": passed,
        "detail": detail,
    }


def schema_date_check(payload: JsonObject, expected_schema: str, date_field: str, trade_date: str) -> list[JsonObject]:
    return [
        artifact_check(
            f"{expected_schema}_schema",
            payload.get("schema_version") == expected_schema,
            f"actual={payload.get('schema_version')}",
        ),
        artifact_check(
            f"{expected_schema}_date",
            payload.get(date_field) == trade_date,
            f"{date_field}={payload.get(date_field)} expected={trade_date}",
        ),
    ]


def read_only_flag_checks(label: str, payload: JsonObject) -> list[JsonObject]:
    return [
        artifact_check(f"{label}_read_only", payload.get("read_only") is True, f"read_only={payload.get('read_only')}"),
        artifact_check(
            f"{label}_manual_decision_only",
            payload.get("manual_decision_only") is True,
            f"manual_decision_only={payload.get('manual_decision_only')}",
        ),
        artifact_check(
            f"{label}_auto_trade_disabled",
            payload.get("auto_trade_eligible") is False,
            f"auto_trade_eligible={payload.get('auto_trade_eligible')}",
        ),
        artifact_check(
            f"{label}_trading_chain_disconnected",
            payload.get("trading_chain_connected") is False,
            f"trading_chain_connected={payload.get('trading_chain_connected')}",
        ),
    ]


def no_trading_check(label: str, payload: JsonObject) -> JsonObject:
    try:
        validate_no_trading_payload(payload)
    except HighConvictionContractError as exc:
        return artifact_check(f"{label}_no_trading_contract", False, str(exc))
    return artifact_check(f"{label}_no_trading_contract", True, "ok")


def prediction_success_errors(payload: Any, path: str) -> list[str]:
    errors: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_text = str(key)
            key_path = f"{path}.{key_text}" if path else key_text
            if key_text.strip().lower() == "prediction_success_claimed" and value is True:
                errors.append(key_path)
            errors.extend(prediction_success_errors(value, key_path))
        return errors
    if isinstance(payload, list):
        for index, value in enumerate(payload):
            errors.extend(prediction_success_errors(value, f"{path}[{index}]"))
    return errors


def prediction_success_check(label: str, payload: JsonObject) -> JsonObject:
    errors = prediction_success_errors(payload, "")
    return artifact_check(
        f"{label}_prediction_success_not_claimed",
        not errors,
        f"true_paths={errors[:10]}",
    )


def artifact_record(role: str, path: Path, payload: JsonObject) -> JsonObject:
    return {
        "role": role,
        "path": artifact_ref(path),
        "exists": path.exists(),
        "schema_version": payload.get("schema_version"),
        "generated_at": payload.get("generated_at"),
    }


def resolved_truth_rows(trade_date: str) -> list[JsonObject]:
    rows: list[JsonObject] = []
    for path in sorted(TRACK_PATH.glob("high_conviction_truth_resolution_*.json")):
        match = TRUTH_FILE_PATTERN.fullmatch(path.name)
        if match is None or match.group(1) > trade_date:
            continue
        payload = read_json(path)
        payload_rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
        for row in payload_rows:
            if isinstance(row, dict) and row.get("truth_status") == "resolved":
                rows.append(row)
    return rows


def truth_hit3_stats(rows: list[JsonObject]) -> JsonObject:
    sample_count = len(rows)
    hit3_count = sum(1 for row in rows if bool(row.get("hit_3pct_t1_t2")))
    hit3_rate = round(hit3_count / sample_count, 4) if sample_count else None
    return {
        "sample_count": sample_count,
        "hit3_count": hit3_count,
        "hit3_rate": hit3_rate,
    }


def cumulative_pool_truth_stats(trade_date: str) -> JsonObject:
    registry_rows = resolved_truth_rows(trade_date)
    pool_rows = [row for row in registry_rows if bool(row.get("in_pool"))]
    registry_stats = truth_hit3_stats(registry_rows)
    pool_stats = truth_hit3_stats(pool_rows)
    registry_rate = registry_stats["hit3_rate"]
    pool_rate = pool_stats["hit3_rate"]
    rate_lift = None
    if isinstance(pool_rate, float) and isinstance(registry_rate, float):
        rate_lift = round(pool_rate - registry_rate, 4)
    return {
        "scope": "cumulative_resolved_truth_rows_up_to_trade_date",
        "trade_date": trade_date,
        "pool": pool_stats,
        "registry_baseline": registry_stats,
        "hit3_rate_lift_vs_registry": rate_lift,
    }


def previous_registry_dates(trade_date: str, limit: int = TRUTH_BACKFILL_LIMIT) -> list[str]:
    dates: list[str] = []
    for path in sorted(TRACK_PATH.glob("high_conviction_candidate_registry_*.json")):
        match = REGISTRY_FILE_PATTERN.fullmatch(path.name)
        if match and match.group(1) < trade_date:
            dates.append(match.group(1))
    return dates[-limit:]


def backfill_previous_truth(trade_date: str) -> list[JsonObject]:
    # T+1/T+2 OHLC for a signal date only lands in daily_cache on later evenings,
    # so each run re-resolves truth for recent prior registry dates.
    results: list[JsonObject] = []
    for signal_date in previous_registry_dates(trade_date):
        truth_payload = truth_resolver.build_payload(signal_date)
        truth_resolver.write_payload(truth_payload)
        summary = truth_payload.get("summary") if isinstance(truth_payload.get("summary"), dict) else {}
        results.append(
            {
                "signal_date": signal_date,
                "candidate_row_count": summary.get("candidate_row_count"),
                "resolved_count": summary.get("resolved_count"),
                "pending_count": summary.get("pending_count"),
                "missing_data_count": summary.get("missing_data_count"),
            }
        )
    return results


def run_read_only_chain(trade_date: str) -> list[JsonObject]:
    backfill_results = backfill_previous_truth(trade_date)

    registry_payload = candidate_registry.build_payload(trade_date)
    candidate_registry.write_payload(registry_payload)

    truth_payload = truth_resolver.build_payload(trade_date)
    truth_resolver.write_payload(truth_payload)

    scorecard_payload = scorecard.build_payload(trade_date)
    scorecard.write_payload(scorecard_payload)

    pool_payload = conviction_pool.build_payload(trade_date)
    conviction_pool.write_payload(pool_payload)

    # Re-resolve today's truth after the pool exists so in_pool flags reflect
    # the authoritative truth-gated pool instead of the registry preview.
    truth_payload = truth_resolver.build_payload(trade_date)
    truth_resolver.write_payload(truth_payload)

    return backfill_results


def truth_pool_empty_consistent(truth_summary: JsonObject) -> bool:
    if truth_summary.get("registry_validation_status") != "ok":
        return False
    if int(truth_summary.get("pool_candidate_count") or 0) != 0:
        return False
    candidate_row_count = int(truth_summary.get("candidate_row_count") or 0)
    if candidate_row_count == 0:
        return (
            int(truth_summary.get("empty_pool_count") or 0) == 1
            and truth_summary.get("status_counts") == {"empty_pool": 1}
        )
    return int(truth_summary.get("empty_pool_count") or 0) == 0


def acceptance_status(checks: list[JsonObject], truth_summary: JsonObject, pool_payload: JsonObject) -> str:
    failed_names = [str(check.get("name")) for check in checks if check.get("passed") is not True]
    summary = pool_payload.get("summary") if isinstance(pool_payload.get("summary"), dict) else {}
    pool_count = int(summary.get("high_conviction_pool_count") or 0)
    if failed_names:
        if failed_names == ["truth_empty_pool_semantics_when_pool_empty"] and pool_count == 0:
            return "FAIL_TRUTH_NOT_EMPTY_POOL"
        return "FAIL"
    if pool_count == 0:
        if truth_pool_empty_consistent(truth_summary):
            return "PASS_EMPTY_POOL"
        return "FAIL_TRUTH_NOT_EMPTY_POOL"
    return "PASS_POOL_READY"


def build_payload(trade_date: str, write_chain: bool) -> JsonObject:
    truth_backfill: list[JsonObject] = []
    if write_chain:
        truth_backfill = run_read_only_chain(trade_date)

    registry_path = TRACK_PATH / f"high_conviction_candidate_registry_{trade_date}.json"
    truth_path = TRACK_PATH / f"high_conviction_truth_resolution_{trade_date}.json"
    scorecard_path = TRACK_PATH / f"signal_family_scorecard_{trade_date}.json"
    pool_path = TRACK_PATH / f"high_conviction_pool_{trade_date}.json"

    registry_payload = read_json(registry_path)
    truth_payload = read_json(truth_path)
    scorecard_payload = read_json(scorecard_path)
    pool_payload = read_json(pool_path)

    checks: list[JsonObject] = []
    checks.extend(schema_date_check(registry_payload, candidate_registry.SCHEMA_VERSION, "trade_date", trade_date))
    checks.extend(schema_date_check(truth_payload, truth_resolver.SCHEMA_VERSION, "signal_date", trade_date))
    checks.extend(schema_date_check(scorecard_payload, scorecard.SCHEMA_VERSION, "trade_date", trade_date))
    checks.extend(schema_date_check(pool_payload, conviction_pool.SCHEMA_VERSION, "trade_date", trade_date))
    for label, payload in (
        ("registry", registry_payload),
        ("truth_resolution", truth_payload),
        ("scorecard", scorecard_payload),
        ("pool", pool_payload),
    ):
        checks.extend(read_only_flag_checks(label, payload))
        checks.append(no_trading_check(label, payload))
        checks.append(prediction_success_check(label, payload))

    truth_summary = truth_payload.get("summary") if isinstance(truth_payload.get("summary"), dict) else {}
    pool_summary = pool_payload.get("summary") if isinstance(pool_payload.get("summary"), dict) else {}
    registry_validation = pool_payload.get("registry_validation") if isinstance(pool_payload.get("registry_validation"), dict) else {}
    scorecard_validation = pool_payload.get("scorecard_validation") if isinstance(pool_payload.get("scorecard_validation"), dict) else {}
    pool_items = pool_payload.get("high_conviction_pool") if isinstance(pool_payload.get("high_conviction_pool"), list) else []
    pool_count = int(pool_summary.get("high_conviction_pool_count") or 0)

    checks.extend(
        [
            artifact_check(
                "truth_registry_valid",
                truth_summary.get("registry_validation_status") == "ok",
                f"registry_validation_status={truth_summary.get('registry_validation_status')}",
            ),
            artifact_check(
                "pool_registry_valid",
                registry_validation.get("status") == "ok",
                f"status={registry_validation.get('status')}",
            ),
            artifact_check(
                "pool_scorecard_valid",
                scorecard_validation.get("status") == "ok",
                f"status={scorecard_validation.get('status')}",
            ),
            artifact_check(
                "scorecard_truth_available",
                (
                    isinstance(scorecard_payload.get("truth_resolution"), dict)
                    and scorecard_payload["truth_resolution"].get("status") == "available"
                ),
                f"status={scorecard_payload.get('truth_resolution', {}).get('status') if isinstance(scorecard_payload.get('truth_resolution'), dict) else None}",
            ),
            artifact_check(
                "pool_size_at_most_two",
                len(pool_items) <= conviction_pool.MAX_POOL_SIZE,
                f"pool_size={len(pool_items)} max={conviction_pool.MAX_POOL_SIZE}",
            ),
            artifact_check(
                "pool_summary_matches_items",
                int(pool_summary.get("high_conviction_pool_count") or 0) == len(pool_items),
                f"summary={pool_summary.get('high_conviction_pool_count')} items={len(pool_items)}",
            ),
            artifact_check(
                "truth_covers_all_registry_candidates",
                truth_summary.get("registry_validation_status") != "ok"
                or int(truth_summary.get("candidate_row_count") or 0) == int(truth_summary.get("registry_candidate_count") or 0),
                (
                    f"candidate_row_count={truth_summary.get('candidate_row_count')} "
                    f"registry_candidate_count={truth_summary.get('registry_candidate_count')}"
                ),
            ),
            artifact_check(
                "truth_empty_pool_semantics_when_pool_empty",
                pool_count > 0 or truth_pool_empty_consistent(truth_summary),
                (
                    f"pool_count={pool_count} "
                    f"registry_validation_status={truth_summary.get('registry_validation_status')} "
                    f"pool_candidate_count={truth_summary.get('pool_candidate_count')} "
                    f"candidate_row_count={truth_summary.get('candidate_row_count')} "
                    f"empty_pool_count={truth_summary.get('empty_pool_count')} "
                    f"status_counts={truth_summary.get('status_counts')}"
                ),
            ),
        ]
    )

    status = acceptance_status(checks, truth_summary, pool_payload)
    pool_truth_stats = cumulative_pool_truth_stats(trade_date)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "chain_order": [
            "truth_backfill_previous_dates",
            "candidate_registry",
            "truth_resolver",
            "signal_family_scorecard",
            "high_conviction_pool",
            "daily_acceptance",
        ],
        "truth_backfill": truth_backfill,
        "data_policy": {
            "uses_postclose_daily_only_for_truth": True,
            "uses_tushare_minute": False,
            "uses_relay_5min_for_core_prediction": False,
            "uses_data_harbor_for_truth": False,
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "artifact_refs": [
            artifact_record("candidate_registry", registry_path, registry_payload),
            artifact_record("truth_resolution", truth_path, truth_payload),
            artifact_record("signal_family_scorecard", scorecard_path, scorecard_payload),
            artifact_record("high_conviction_pool", pool_path, pool_payload),
        ],
        "pool_truth_stats": pool_truth_stats,
        "summary": {
            "acceptance_status": status,
            "registry_candidate_count": truth_summary.get("registry_candidate_count"),
            "pool_candidate_count": truth_summary.get("pool_candidate_count"),
            "truth_candidate_row_count": truth_summary.get("candidate_row_count"),
            "truth_in_pool_row_count": truth_summary.get("in_pool_row_count"),
            "high_conviction_pool_count": pool_summary.get("high_conviction_pool_count"),
            "truth_status_counts": truth_summary.get("status_counts", {}),
            "pool_truth_stats": pool_truth_stats,
            "failed_check_count": sum(1 for check in checks if check.get("passed") is not True),
            "prediction_success_claimed": False,
        },
        "checks": checks,
    }
    validate_no_trading_payload(payload)
    return payload


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"high_conviction_daily_acceptance_{trade_date}.json"
    latest_path = TRACK_PATH / "high_conviction_daily_acceptance_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = build_payload(trade_date, args.write)
    if args.write:
        payload["written_paths"] = write_payload(payload)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
