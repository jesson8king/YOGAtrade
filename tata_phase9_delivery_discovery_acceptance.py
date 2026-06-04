#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize TATA Phase 9 delivery-discovery acceptance."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

from tata_phase5_push_profile import FORBIDDEN_EXECUTION_TOKENS
from tata_phase7_dispatcher_acceptance import ACCEPTANCE_FAIL
from tata_phase7_dispatcher_acceptance import ACCEPTANCE_PASS
from tata_phase8_routing_acceptance import SCHEMA_VERSION as PHASE8_ACCEPTANCE_SCHEMA_VERSION
from tata_phase8_routing_contract import SCHEMA_VERSION as PHASE8_CONTRACT_SCHEMA_VERSION
from tata_phase9_delivery_discovery import BOUNDARY_NOTES
from tata_phase9_delivery_discovery import CLASS_REPAIR
from tata_phase9_delivery_discovery import CLASS_SHADOW
from tata_phase9_delivery_discovery import CLASS_URGENT
from tata_phase9_delivery_discovery import CLASS_WATCH
from tata_phase9_delivery_discovery import CLASS_WATCH_SUMMARY
from tata_phase9_delivery_discovery import PAIR_TO_DISCOVERY_CLASS
from tata_phase9_delivery_discovery import SCHEMA_VERSION as DISCOVERY_CONTRACT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase9_delivery_discovery_acceptance_v1"
ALLOWED_PAIRS_BY_DISCOVERY_CLASS = {
    discovery_class: {
        pair for pair, mapped_class in PAIR_TO_DISCOVERY_CLASS.items() if mapped_class == discovery_class
    }
    for discovery_class in {CLASS_URGENT, CLASS_REPAIR, CLASS_WATCH, CLASS_WATCH_SUMMARY, CLASS_SHADOW}
}


class CheckResult(TypedDict):
    name: str
    passed: bool
    detail: str


class Phase9DeliveryDiscoveryAcceptanceError(RuntimeError):
    """Raised when the Phase 9 delivery-discovery acceptance cannot be built safely."""


def normalize_date(value: str) -> str:
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD: value={value!r}")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase9DeliveryDiscoveryAcceptanceError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase9DeliveryDiscoveryAcceptanceError(f"failed to read json: path={path}") from exc


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Phase9DeliveryDiscoveryAcceptanceError(f"failed to read file: path={path}") from exc


def resolve_contract_path(base_path: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (base_path / path).resolve()


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def contract_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase9_delivery_discovery_{trade_date}.json",
        output_dir / f"tata_phase9_delivery_discovery_{trade_date}.md",
    )


def acceptance_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase9_delivery_discovery_acceptance_{trade_date}.json",
        output_dir / f"tata_phase9_delivery_discovery_acceptance_{trade_date}.md",
    )


def append_check(checks: list[CheckResult], name: str, passed: bool, detail: str) -> None:
    checks.append({"name": name, "passed": bool(passed), "detail": detail})


def collect_forbidden_hits(payload: Any, path: str) -> list[str]:
    hits: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_path = f"{path}.{key}" if path else str(key)
            hits.extend(collect_forbidden_hits(value, key_path))
        return hits
    if isinstance(payload, list):
        for index, value in enumerate(payload):
            item_path = f"{path}[{index}]"
            hits.extend(collect_forbidden_hits(value, item_path))
        return hits
    if isinstance(payload, str):
        for token in FORBIDDEN_EXECUTION_TOKENS:
            if token in payload:
                hits.append(f"{path}:{token}")
    return hits


def boundary_is_locked(contract: dict[str, Any]) -> tuple[bool, str]:
    boundary = contract.get("boundary")
    if not isinstance(boundary, dict):
        return False, "boundary missing"
    checks = (
        boundary.get("read_only") is True,
        boundary.get("scheduler_integration") is False,
        boundary.get("push_allowed") is False,
        boundary.get("execution_language_allowed") is False,
        boundary.get("threshold_feedback_allowed") is False,
        boundary.get("delivery_binding_allowed") is False,
        boundary.get("notes") == BOUNDARY_NOTES,
    )
    return all(checks), (
        f"read_only={checks[0]}, scheduler_integration_false={checks[1]}, push_allowed_false={checks[2]}, "
        f"execution_language_allowed_false={checks[3]}, threshold_feedback_allowed_false={checks[4]}, "
        f"delivery_binding_allowed_false={checks[5]}, boundary_notes_match={checks[6]}"
    )


def upstream_phase8_acceptance_still_pass(base_path: Path, contract: dict[str, Any]) -> tuple[bool, str]:
    input_contract = contract.get("input_contract")
    if not isinstance(input_contract, dict):
        return False, "input_contract missing"
    raw_path = str(input_contract.get("phase8_routing_acceptance_path", "")).strip()
    if not raw_path:
        return False, "phase8_routing_acceptance_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"phase8_routing_acceptance_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "phase8 acceptance not object"
    schema_version = str(payload.get("schema_version", ""))
    overall_status = str(payload.get("overall_status", ""))
    day = payload.get("day")
    checks_payload = day.get("checks") if isinstance(day, dict) else None
    checks_ok = isinstance(checks_payload, list) and all(
        isinstance(item, dict) and item.get("passed") is True for item in checks_payload
    )
    return (
        schema_version == PHASE8_ACCEPTANCE_SCHEMA_VERSION and overall_status == ACCEPTANCE_PASS and checks_ok,
        f"schema={schema_version or 'missing'}, overall={overall_status or 'missing'}, checks_all_pass={checks_ok}",
    )


def upstream_phase8_contract_schema_matches(base_path: Path, contract: dict[str, Any]) -> tuple[bool, str]:
    input_contract = contract.get("input_contract")
    if not isinstance(input_contract, dict):
        return False, "input_contract missing"
    raw_path = str(input_contract.get("phase8_routing_contract_path", "")).strip()
    if not raw_path:
        return False, "phase8_routing_contract_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"phase8_routing_contract_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "phase8 contract not object"
    schema_version = str(payload.get("schema_version", ""))
    return schema_version == PHASE8_CONTRACT_SCHEMA_VERSION, f"schema={schema_version or 'missing'}"


def all_rows(
    contract: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_rows = contract.get("urgent_human_delivery_candidate_rows")
    repair_rows = contract.get("repair_human_delivery_candidate_rows")
    watch_rows = contract.get("watch_review_discovery_only_rows")
    watch_summary_rows = contract.get("watch_summary_archive_only_rows")
    shadow_rows = contract.get("shadow_discovery_suppressed_rows")
    if not isinstance(urgent_rows, list):
        raise Phase9DeliveryDiscoveryAcceptanceError("urgent_human_delivery_candidate_rows missing")
    if not isinstance(repair_rows, list):
        raise Phase9DeliveryDiscoveryAcceptanceError("repair_human_delivery_candidate_rows missing")
    if not isinstance(watch_rows, list):
        raise Phase9DeliveryDiscoveryAcceptanceError("watch_review_discovery_only_rows missing")
    if not isinstance(watch_summary_rows, list):
        raise Phase9DeliveryDiscoveryAcceptanceError("watch_summary_archive_only_rows missing")
    if not isinstance(shadow_rows, list):
        raise Phase9DeliveryDiscoveryAcceptanceError("shadow_discovery_suppressed_rows missing")
    return urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows


def delivery_discovery_rows_valid(contract: dict[str, Any]) -> tuple[bool, str]:
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = all_rows(contract)
    invalid: list[str] = []
    class_expected = (
        (CLASS_URGENT, urgent_rows),
        (CLASS_REPAIR, repair_rows),
        (CLASS_WATCH, watch_rows),
        (CLASS_WATCH_SUMMARY, watch_summary_rows),
        (CLASS_SHADOW, shadow_rows),
    )
    for expected_class, rows in class_expected:
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                return False, f"{expected_class}[{index}] not object"
            routing_profile = str(row.get("routing_profile", "")).strip()
            advisory_label = str(row.get("advisory_label", "")).strip()
            actual_class = str(row.get("delivery_discovery_class", "")).strip()
            pair = (routing_profile, advisory_label)
            pair_class = PAIR_TO_DISCOVERY_CLASS.get((routing_profile, advisory_label))
            if pair not in ALLOWED_PAIRS_BY_DISCOVERY_CLASS.get(expected_class, set()):
                invalid.append(f"{expected_class}[{index}]:expected_class_disallows_pair={routing_profile}|{advisory_label}")
            if pair_class is None:
                invalid.append(f"{expected_class}[{index}]:unknown_pair={routing_profile}|{advisory_label}")
            if pair_class is not None and actual_class != pair_class:
                invalid.append(f"{expected_class}[{index}]:{actual_class}->{pair_class}")
            if actual_class != expected_class:
                invalid.append(f"{expected_class}[{index}]:wrong_list_position={actual_class}")
            if row.get("dispatch_allowed") is not False:
                invalid.append(f"{expected_class}[{index}]:dispatch_allowed")
            if row.get("delivery_bound") is not False:
                invalid.append(f"{expected_class}[{index}]:delivery_bound")
    return len(invalid) == 0, f"invalid={invalid[:10]}"


def no_duplicate_source_rows(contract: dict[str, Any]) -> tuple[bool, str]:
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = all_rows(contract)
    seen: set[str] = set()
    duplicates: list[str] = []
    for rows in (urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows):
        for row in rows:
            if not isinstance(row, dict):
                return False, "row not object"
            source_row_key = str(row.get("source_row_key", "")).strip()
            if not source_row_key:
                return False, "source_row_key missing"
            if source_row_key in seen:
                duplicates.append(source_row_key)
            seen.add(source_row_key)
    return len(duplicates) == 0, f"duplicates={duplicates[:10]}"


def summary_counts_match_lists(contract: dict[str, Any]) -> tuple[bool, str]:
    summary = contract.get("summary")
    if not isinstance(summary, dict):
        return False, "summary missing"
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = all_rows(contract)
    expected = {
        "urgent_human_delivery_candidate_count": len(urgent_rows),
        "repair_human_delivery_candidate_count": len(repair_rows),
        "watch_review_discovery_only_count": len(watch_rows),
        "watch_summary_archive_only_count": len(watch_summary_rows),
        "shadow_discovery_suppressed_count": len(shadow_rows),
        "total_discovery_rows": len(urgent_rows) + len(repair_rows) + len(watch_rows) + len(watch_summary_rows) + len(shadow_rows),
    }
    mismatches: list[str] = []
    for key, value in expected.items():
        actual = summary.get(key)
        if actual != value:
            mismatches.append(f"{key}:{actual}->{value}")
    return len(mismatches) == 0, f"mismatches={mismatches[:10]}"


def phase8_row_count_matches_phase9_total(base_path: Path, contract: dict[str, Any]) -> tuple[bool, str]:
    input_contract = contract.get("input_contract")
    if not isinstance(input_contract, dict):
        return False, "input_contract missing"
    raw_path = str(input_contract.get("phase8_routing_contract_path", "")).strip()
    if not raw_path:
        return False, "phase8_routing_contract_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"phase8_routing_contract_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "phase8 contract not object"
    phase8_summary = payload.get("summary")
    if not isinstance(phase8_summary, dict):
        return False, "phase8 summary missing"
    expected_total = int(phase8_summary.get("total_routing_rows", 0) or 0)
    phase9_summary = contract.get("summary")
    if not isinstance(phase9_summary, dict):
        return False, "phase9 summary missing"
    actual_total = int(phase9_summary.get("total_discovery_rows", 0) or 0)
    return actual_total == expected_total, f"actual={actual_total}, expected={expected_total}"


def phase8_to_phase9_row_keys_consistent(base_path: Path, contract: dict[str, Any]) -> tuple[bool, str]:
    input_contract = contract.get("input_contract")
    if not isinstance(input_contract, dict):
        return False, "input_contract missing"
    raw_path = str(input_contract.get("phase8_routing_contract_path", "")).strip()
    if not raw_path:
        return False, "phase8_routing_contract_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"phase8_routing_contract_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "phase8 contract not object"

    phase8_rows: dict[str, tuple[str, str]] = {}
    phase8_buckets = (
        payload.get("urgent_manual_review_profile_candidates"),
        payload.get("repair_manual_review_profile_candidates"),
        payload.get("watch_manual_review_profile_candidates"),
        payload.get("watch_summary_profile_candidates"),
        payload.get("shadow_suppressed_profile_candidates"),
    )
    for rows in phase8_buckets:
        if not isinstance(rows, list):
            return False, "phase8 rows missing"
        for row in rows:
            if not isinstance(row, dict):
                return False, "phase8 row not object"
            source_row_key = str(row.get("source_row_key", "")).strip()
            if not source_row_key:
                return False, "phase8 source_row_key missing"
            phase8_rows[source_row_key] = (
                str(row.get("advisory_label", "")).strip(),
                str(row.get("routing_profile", "")).strip(),
            )

    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = all_rows(contract)
    mismatches: list[str] = []
    for rows in (urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows):
        for row in rows:
            if not isinstance(row, dict):
                return False, "phase9 row not object"
            source_row_key = str(row.get("source_row_key", "")).strip()
            if source_row_key not in phase8_rows:
                mismatches.append(f"missing={source_row_key}")
                continue
            expected_advisory_label, expected_routing_profile = phase8_rows[source_row_key]
            actual_advisory_label = str(row.get("advisory_label", "")).strip()
            actual_routing_profile = str(row.get("routing_profile", "")).strip()
            if actual_advisory_label != expected_advisory_label:
                mismatches.append(
                    f"advisory_label:{source_row_key}:{actual_advisory_label}->{expected_advisory_label}"
                )
            if actual_routing_profile != expected_routing_profile:
                mismatches.append(
                    f"routing_profile:{source_row_key}:{actual_routing_profile}->{expected_routing_profile}"
                )
    return len(mismatches) == 0, f"mismatches={mismatches[:10]}"


def forbidden_execution_tokens_absent(markdown_text: str) -> tuple[bool, str]:
    hits = [token for token in FORBIDDEN_EXECUTION_TOKENS if token in markdown_text]
    return len(hits) == 0, f"hits={hits}"


def validate_contract(base_path: Path, trade_date: str) -> dict[str, Any]:
    json_path, md_path = contract_paths(base_path, trade_date)
    checks: list[CheckResult] = []
    if not json_path.exists():
        append_check(checks, "contract_exists", False, relative_path(base_path, json_path))
        return {
            "date": trade_date,
            "contract_path": relative_path(base_path, json_path),
            "markdown_path": relative_path(base_path, md_path),
            "status": ACCEPTANCE_FAIL,
            "checks": checks,
            "summary": {},
        }
    append_check(checks, "contract_exists", True, relative_path(base_path, json_path))
    append_check(checks, "contract_markdown_exists", md_path.exists(), relative_path(base_path, md_path))
    contract = read_json(json_path)
    if not isinstance(contract, dict):
        raise Phase9DeliveryDiscoveryAcceptanceError(f"contract must be object: path={json_path}")
    append_check(
        checks,
        "schema_version",
        contract.get("schema_version") == DISCOVERY_CONTRACT_SCHEMA_VERSION,
        str(contract.get("schema_version") or ""),
    )
    append_check(checks, "date_matches", contract.get("date") == trade_date, str(contract.get("date") or ""))
    boundary_ok, boundary_detail = boundary_is_locked(contract)
    append_check(checks, "boundary_locked", boundary_ok, boundary_detail)
    upstream_ok, upstream_detail = upstream_phase8_acceptance_still_pass(base_path, contract)
    append_check(checks, "phase8_acceptance_still_pass", upstream_ok, upstream_detail)
    upstream_contract_ok, upstream_contract_detail = upstream_phase8_contract_schema_matches(base_path, contract)
    append_check(checks, "phase8_contract_schema_matches", upstream_contract_ok, upstream_contract_detail)
    rows_ok, rows_detail = delivery_discovery_rows_valid(contract)
    append_check(checks, "delivery_discovery_rows_valid", rows_ok, rows_detail)
    duplicates_ok, duplicates_detail = no_duplicate_source_rows(contract)
    append_check(checks, "no_duplicate_source_rows", duplicates_ok, duplicates_detail)
    summary_ok, summary_detail = summary_counts_match_lists(contract)
    append_check(checks, "summary_counts_match_lists", summary_ok, summary_detail)
    total_ok, total_detail = phase8_row_count_matches_phase9_total(base_path, contract)
    append_check(checks, "phase8_row_count_matches_phase9_total", total_ok, total_detail)
    row_keys_ok, row_keys_detail = phase8_to_phase9_row_keys_consistent(base_path, contract)
    append_check(checks, "phase8_to_phase9_row_keys_consistent", row_keys_ok, row_keys_detail)
    json_hits = collect_forbidden_hits(contract, "")
    append_check(checks, "forbidden_execution_tokens_absent_json", len(json_hits) == 0, f"hits={json_hits[:10]}")
    markdown_text = read_text(md_path) if md_path.exists() else ""
    md_ok, md_detail = forbidden_execution_tokens_absent(markdown_text)
    append_check(checks, "forbidden_execution_tokens_absent_markdown", md_ok, md_detail)
    status = ACCEPTANCE_PASS if all(item["passed"] for item in checks) else ACCEPTANCE_FAIL
    summary = contract.get("summary") if isinstance(contract.get("summary"), dict) else {}
    return {
        "date": trade_date,
        "contract_path": relative_path(base_path, json_path),
        "markdown_path": relative_path(base_path, md_path),
        "status": status,
        "checks": checks,
        "summary": {
            "urgent_human_delivery_candidate_count": int(summary.get("urgent_human_delivery_candidate_count", 0) or 0),
            "repair_human_delivery_candidate_count": int(summary.get("repair_human_delivery_candidate_count", 0) or 0),
            "watch_review_discovery_only_count": int(summary.get("watch_review_discovery_only_count", 0) or 0),
            "watch_summary_archive_only_count": int(summary.get("watch_summary_archive_only_count", 0) or 0),
            "shadow_discovery_suppressed_count": int(summary.get("shadow_discovery_suppressed_count", 0) or 0),
            "total_discovery_rows": int(summary.get("total_discovery_rows", 0) or 0),
        },
    }


def build_acceptance(base_path: Path, trade_date: str) -> dict[str, Any]:
    day = validate_contract(base_path, trade_date)
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "writes_allowed": [
                "track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.json",
                "track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.md",
            ],
        },
        "overall_status": day["status"],
        "day": day,
    }


def render_markdown(acceptance: dict[str, Any]) -> str:
    day = acceptance["day"]
    summary = day.get("summary", {})
    lines = [
        f"# TATA Phase 9 Delivery Discovery Acceptance {acceptance['as_of']}",
        "",
        f"- Schema: `{acceptance['schema_version']}`",
        f"- Generated at: `{acceptance['generated_at']}`",
        f"- Overall status: `{acceptance['overall_status']}`",
        "- Boundary: reads existing Phase 9 contract only; no scheduler integration; no push; no state writes.",
        "",
        "## Result",
        "",
        f"- Date: {day['date']}",
        f"- Status: `{day['status']}`",
        f"- Urgent human delivery candidates: {summary.get('urgent_human_delivery_candidate_count', 0)}",
        f"- Repair human delivery candidates: {summary.get('repair_human_delivery_candidate_count', 0)}",
        f"- Watch review discovery only rows: {summary.get('watch_review_discovery_only_count', 0)}",
        f"- Watch summary archive only rows: {summary.get('watch_summary_archive_only_count', 0)}",
        f"- Shadow discovery suppressed rows: {summary.get('shadow_discovery_suppressed_count', 0)}",
        f"- Total discovery rows: {summary.get('total_discovery_rows', 0)}",
        "",
        "## Checks",
        "",
    ]
    for check in day["checks"]:
        status = "PASS" if check["passed"] else "FAIL"
        lines.append(f"- {check['name']}: {status} ({check['detail']})")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, acceptance: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = acceptance_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(acceptance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(acceptance), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 9 delivery discovery acceptance.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = Path(str(args.base_path)).resolve() if args.base_path else BASE_PATH.resolve()
    acceptance = build_acceptance(base_path, trade_date)
    payload: dict[str, Any] = {"acceptance": acceptance}
    if args.write:
        json_path, md_path = write_outputs(base_path, trade_date, acceptance)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase9_delivery_discovery_acceptance.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
