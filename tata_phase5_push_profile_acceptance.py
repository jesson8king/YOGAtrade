#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize TATA Phase 5 push-profile acceptance."""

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
from tata_phase5_push_profile import BOUNDARY_NOTES
from tata_phase5_push_profile import CORE_ACCELERATION_WATCH_CANDIDATE
from tata_phase5_push_profile import OPS_CONTEXT_REASONS
from tata_phase5_push_profile import SCHEMA_VERSION as PUSH_PROFILE_SCHEMA_VERSION
from tata_phase5_push_profile import SHADOW_OPERATION_DECISION_ALLOWLIST
from tata_phase5_push_profile import WATCH_REASON_NAME_ALLOWLIST
from tata_phase5_push_profile import normalize_registry_reason
from tata_runtime_view import SHADOW_WATERMARK


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase5_push_profile_acceptance_v1"
ACCEPTANCE_PASS = "PASS"
ACCEPTANCE_FAIL = "FAIL"
ALLOWED_ADVISORY_LABELS = {
    "core_risk_confirmed_candidate",
    "core_risk_warning_candidate",
    CORE_ACCELERATION_WATCH_CANDIDATE,
    "core_repair_or_realization_candidate",
    "watch_label_only",
    "watch_review_summary_only",
    "shadow_observation_only",
}


class CheckResult(TypedDict):
    name: str
    passed: bool
    detail: str


class Phase5AcceptanceError(RuntimeError):
    """Raised when the Phase 5 acceptance summary cannot be built safely."""


def normalize_date(value: str) -> str:
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD: value={value!r}")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase5AcceptanceError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise Phase5AcceptanceError(f"failed to read json: path={path}") from exc


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Phase5AcceptanceError(f"failed to read file: path={path}") from exc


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


def profile_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase5_push_profile_{trade_date}.json",
        output_dir / f"tata_phase5_push_profile_{trade_date}.md",
    )


def acceptance_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase5_push_profile_acceptance_{trade_date}.json",
        output_dir / f"tata_phase5_push_profile_acceptance_{trade_date}.md",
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


def boundary_is_locked(profile: dict[str, Any]) -> tuple[bool, str]:
    boundary = profile.get("boundary")
    if not isinstance(boundary, dict):
        return False, "boundary missing"
    notes = boundary.get("notes")
    checks = (
        boundary.get("read_only") is True,
        boundary.get("scheduler_integration") is False,
        boundary.get("push_allowed") is False,
        boundary.get("execution_language_allowed") is False,
        boundary.get("threshold_feedback_allowed") is False,
        notes == BOUNDARY_NOTES,
    )
    return all(checks), (
        f"read_only={checks[0]}, scheduler_integration_false={checks[1]}, push_allowed_false={checks[2]}, "
        f"execution_language_allowed_false={checks[3]}, threshold_feedback_allowed_false={checks[4]}, "
        f"boundary_notes_match={checks[5]}"
    )


def advisory_labels_valid(profile: dict[str, Any]) -> tuple[bool, str]:
    invalid: list[str] = []
    buckets = (
        "core_risk_upgrade_candidates",
        "core_repair_or_realization_candidates",
        "watch_label_only_candidates",
        "shadow_suppressed_candidates",
    )
    for bucket in buckets:
        rows = profile.get(bucket)
        if not isinstance(rows, list):
            return False, f"{bucket} missing"
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                return False, f"{bucket}[{index}] not object"
            label = str(row.get("advisory_label", "")).strip()
            if label not in ALLOWED_ADVISORY_LABELS:
                invalid.append(f"{bucket}[{index}]={label or 'missing'}")
    return len(invalid) == 0, f"invalid={invalid[:10]}"


def watch_ops_filtered(profile: dict[str, Any]) -> tuple[bool, str]:
    invalid: list[str] = []
    rows = profile.get("watch_label_only_candidates")
    if not isinstance(rows, list):
        return False, "watch_label_only_candidates missing"
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, f"watch_label_only_candidates[{index}] not object"
        if str(row.get("source", "")) != "runtime_watch":
            continue
        if str(row.get("name", "")) in WATCH_REASON_NAME_ALLOWLIST:
            continue
        reason = normalize_registry_reason(str(row.get("registry_reason", "")))
        if reason in OPS_CONTEXT_REASONS:
            invalid.append(f"{row.get('name','unknown')}:{reason}")
    return len(invalid) == 0, f"invalid={invalid[:10]}"


def shadow_rows_valid(profile: dict[str, Any]) -> tuple[bool, str]:
    rows = profile.get("shadow_suppressed_candidates")
    if not isinstance(rows, list):
        return False, "shadow_suppressed_candidates missing"
    invalid: list[str] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, f"shadow_suppressed_candidates[{index}] not object"
        if str(row.get("shadow_watermark", "")) != SHADOW_WATERMARK:
            invalid.append(f"{row.get('name','unknown')}:watermark")
        operation_decision = row.get("operation_decision")
        if operation_decision is not None and str(operation_decision) not in SHADOW_OPERATION_DECISION_ALLOWLIST:
            invalid.append(f"{row.get('name','unknown')}:{operation_decision}")
    return len(invalid) == 0, f"invalid={invalid[:10]}"


def no_duplicate_keys(profile: dict[str, Any]) -> tuple[bool, str]:
    core_rows = profile.get("core_risk_upgrade_candidates")
    if not isinstance(core_rows, list):
        return False, "core_risk_upgrade_candidates missing"
    watch_rows = profile.get("watch_label_only_candidates")
    if not isinstance(watch_rows, list):
        return False, "watch_label_only_candidates missing"
    shadow_rows = profile.get("shadow_suppressed_candidates")
    if not isinstance(shadow_rows, list):
        return False, "shadow_suppressed_candidates missing"
    core_seen: set[str] = set()
    watch_seen: set[str] = set()
    shadow_seen: set[str] = set()
    duplicates: list[str] = []
    for row in core_rows:
        if not isinstance(row, dict):
            return False, "core row not object"
        key = f"{row.get('ts_code','')}|{row.get('semantic_state','')}"
        if key in core_seen:
            duplicates.append(f"core:{key}")
        core_seen.add(key)
    for row in watch_rows:
        if not isinstance(row, dict):
            return False, "watch row not object"
        key = str(row.get("line_key", ""))
        if key in watch_seen:
            duplicates.append(f"watch:{key}")
        watch_seen.add(key)
    for row in shadow_rows:
        if not isinstance(row, dict):
            return False, "shadow row not object"
        key = str(row.get("line_key", ""))
        if key in shadow_seen:
            duplicates.append(f"shadow:{key}")
        shadow_seen.add(key)
    return len(duplicates) == 0, f"duplicates={duplicates[:10]}"


def summary_counts_match_lists(profile: dict[str, Any]) -> tuple[bool, str]:
    summary = profile.get("summary")
    if not isinstance(summary, dict):
        return False, "summary missing"
    core_rows = profile.get("core_risk_upgrade_candidates")
    repair_rows = profile.get("core_repair_or_realization_candidates")
    watch_rows = profile.get("watch_label_only_candidates")
    shadow_rows = profile.get("shadow_suppressed_candidates")
    if not all(isinstance(rows, list) for rows in (core_rows, repair_rows, watch_rows, shadow_rows)):
        return False, "one or more candidate lists missing"
    expected = {
        "core_risk_upgrade_count": len(core_rows),
        "core_repair_or_realization_count": len(repair_rows),
        "watch_label_only_count": sum(1 for row in watch_rows if row.get("advisory_label") == "watch_label_only"),
        "watch_review_summary_count": sum(
            1 for row in watch_rows if row.get("advisory_label") == "watch_review_summary_only"
        ),
        "total_watch_candidate_count": len(watch_rows),
        "shadow_suppressed_count": len(shadow_rows),
        "core_risk_confirmed_count": sum(
            1 for row in core_rows if row.get("advisory_label") == "core_risk_confirmed_candidate"
        ),
        "core_risk_warning_count": sum(
            1 for row in core_rows if row.get("advisory_label") == "core_risk_warning_candidate"
        ),
        "core_acceleration_watch_count": sum(
            1 for row in core_rows if row.get("advisory_label") == CORE_ACCELERATION_WATCH_CANDIDATE
        ),
    }
    mismatches: list[str] = []
    for key, value in expected.items():
        actual = summary.get(key)
        if actual != value:
            mismatches.append(f"{key}:{actual}->{value}")
    return len(mismatches) == 0, f"mismatches={mismatches[:10]}"


def watch_ops_filtered_count_matches_runtime(base_path: Path, profile: dict[str, Any]) -> tuple[bool, str]:
    contract = profile.get("input_contract")
    summary = profile.get("summary")
    if not isinstance(contract, dict):
        return False, "input_contract missing"
    if not isinstance(summary, dict):
        return False, "summary missing"
    raw_path = str(contract.get("runtime_view_path", "")).strip()
    if not raw_path:
        return False, "runtime_view_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"runtime_view_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "runtime view not object"
    task_sections = payload.get("task_sections")
    if not isinstance(task_sections, dict):
        return False, "runtime task_sections missing"
    watch_rows = task_sections.get("watch")
    if not isinstance(watch_rows, list):
        return False, "runtime task_sections.watch missing"
    filtered_count = 0
    for row in watch_rows:
        if not isinstance(row, dict):
            return False, "runtime watch row not object"
        if str(row.get("status", "")) != "SUCCESS":
            continue
        name = str(row.get("name", "")).strip()
        normalized_reason = normalize_registry_reason(str(row.get("registry_reason", "")))
        if normalized_reason in OPS_CONTEXT_REASONS and name not in WATCH_REASON_NAME_ALLOWLIST:
            filtered_count += 1
    actual = int(summary.get("watch_ops_filtered_count", 0) or 0)
    return actual == filtered_count, f"actual={actual}, expected={filtered_count}"


def forbidden_execution_tokens_absent(markdown_text: str) -> tuple[bool, str]:
    hits = [token for token in FORBIDDEN_EXECUTION_TOKENS if token in markdown_text]
    return len(hits) == 0, f"hits={hits}"


def upstream_acceptances_still_pass(base_path: Path, profile: dict[str, Any]) -> tuple[bool, str]:
    contract = profile.get("input_contract")
    if not isinstance(contract, dict):
        return False, "input_contract missing"
    failures: list[str] = []
    for key in ("phase3_acceptance_path", "phase4_acceptance_path"):
        raw_path = str(contract.get(key, "")).strip()
        if not raw_path:
            failures.append(f"{key}:missing")
            continue
        resolved = resolve_contract_path(base_path, raw_path)
        if not resolved.exists():
            failures.append(f"{key}:not_found")
            continue
        payload = read_json(resolved)
        if not isinstance(payload, dict):
            failures.append(f"{key}:not_object")
            continue
        overall_status = str(payload.get("overall_status", ""))
        if overall_status != ACCEPTANCE_PASS:
            failures.append(f"{key}:{overall_status or 'missing'}")
    return len(failures) == 0, f"failures={failures}"


def validate_profile(base_path: Path, trade_date: str) -> dict[str, Any]:
    json_path, md_path = profile_paths(base_path, trade_date)
    checks: list[CheckResult] = []
    if not json_path.exists():
        append_check(checks, "profile_exists", False, relative_path(base_path, json_path))
        return {
            "date": trade_date,
            "profile_path": relative_path(base_path, json_path),
            "markdown_path": relative_path(base_path, md_path),
            "status": ACCEPTANCE_FAIL,
            "checks": checks,
            "summary": {},
        }
    append_check(checks, "profile_exists", True, relative_path(base_path, json_path))
    append_check(checks, "profile_markdown_exists", md_path.exists(), relative_path(base_path, md_path))
    profile = read_json(json_path)
    if not isinstance(profile, dict):
        raise Phase5AcceptanceError(f"profile must be object: path={json_path}")
    append_check(
        checks,
        "schema_version",
        profile.get("schema_version") == PUSH_PROFILE_SCHEMA_VERSION,
        str(profile.get("schema_version") or ""),
    )
    append_check(checks, "date_matches", profile.get("date") == trade_date, str(profile.get("date") or ""))
    boundary_ok, boundary_detail = boundary_is_locked(profile)
    append_check(checks, "boundary_locked", boundary_ok, boundary_detail)
    upstream_ok, upstream_detail = upstream_acceptances_still_pass(base_path, profile)
    append_check(checks, "upstream_acceptances_still_pass", upstream_ok, upstream_detail)
    labels_ok, labels_detail = advisory_labels_valid(profile)
    append_check(checks, "advisory_labels_valid", labels_ok, labels_detail)
    duplicates_ok, duplicates_detail = no_duplicate_keys(profile)
    append_check(checks, "no_duplicate_keys", duplicates_ok, duplicates_detail)
    summary_ok, summary_detail = summary_counts_match_lists(profile)
    append_check(checks, "summary_counts_match_lists", summary_ok, summary_detail)
    filtered_count_ok, filtered_count_detail = watch_ops_filtered_count_matches_runtime(base_path, profile)
    append_check(checks, "watch_ops_filtered_count_matches_runtime", filtered_count_ok, filtered_count_detail)
    watch_ok, watch_detail = watch_ops_filtered(profile)
    append_check(checks, "watch_ops_filtered", watch_ok, watch_detail)
    shadow_ok, shadow_detail = shadow_rows_valid(profile)
    append_check(checks, "shadow_rows_valid", shadow_ok, shadow_detail)
    json_hits = collect_forbidden_hits(profile, "")
    append_check(checks, "forbidden_execution_tokens_absent_json", len(json_hits) == 0, f"hits={json_hits[:10]}")
    markdown_text = read_text(md_path) if md_path.exists() else ""
    md_ok, md_detail = forbidden_execution_tokens_absent(markdown_text)
    append_check(checks, "forbidden_execution_tokens_absent_markdown", md_ok, md_detail)
    status = ACCEPTANCE_PASS if all(item["passed"] for item in checks) else ACCEPTANCE_FAIL
    summary = profile.get("summary") if isinstance(profile.get("summary"), dict) else {}
    return {
        "date": trade_date,
        "profile_path": relative_path(base_path, json_path),
        "markdown_path": relative_path(base_path, md_path),
        "status": status,
        "checks": checks,
        "summary": {
            "core_risk_upgrade_count": int(summary.get("core_risk_upgrade_count", 0) or 0),
            "core_repair_or_realization_count": int(summary.get("core_repair_or_realization_count", 0) or 0),
            "watch_label_only_count": int(summary.get("watch_label_only_count", 0) or 0),
            "watch_ops_filtered_count": int(summary.get("watch_ops_filtered_count", 0) or 0),
            "shadow_suppressed_count": int(summary.get("shadow_suppressed_count", 0) or 0),
            "core_acceleration_watch_count": int(summary.get("core_acceleration_watch_count", 0) or 0),
        },
    }


def build_acceptance(base_path: Path, trade_date: str) -> dict[str, Any]:
    day = validate_profile(base_path, trade_date)
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "writes_allowed": [
                "track/tata_v1/tata_phase5_push_profile_acceptance_YYYYMMDD.json",
                "track/tata_v1/tata_phase5_push_profile_acceptance_YYYYMMDD.md",
            ],
        },
        "overall_status": day["status"],
        "day": day,
    }


def render_markdown(acceptance: dict[str, Any]) -> str:
    day = acceptance["day"]
    summary = day.get("summary", {})
    lines = [
        f"# TATA Phase 5 Push Profile Acceptance {acceptance['as_of']}",
        "",
        f"- Schema: `{acceptance['schema_version']}`",
        f"- Generated at: `{acceptance['generated_at']}`",
        f"- Overall status: `{acceptance['overall_status']}`",
        "- Boundary: reads existing Phase 5 profile only; no scheduler integration; no push; no state writes.",
        "",
        "## Result",
        "",
        f"- Date: {day['date']}",
        f"- Status: `{day['status']}`",
        f"- Core risk upgrade candidates: {summary.get('core_risk_upgrade_count', 0)}",
        f"- Core repair or realization candidates: {summary.get('core_repair_or_realization_count', 0)}",
        f"- Watch label only candidates: {summary.get('watch_label_only_count', 0)}",
        f"- Watch ops filtered count: {summary.get('watch_ops_filtered_count', 0)}",
        f"- Shadow suppressed candidates: {summary.get('shadow_suppressed_count', 0)}",
        f"- Core acceleration watch candidates: {summary.get('core_acceleration_watch_count', 0)}",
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
    parser = argparse.ArgumentParser(description="Build TATA Phase 5 push-profile acceptance.")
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
        raise SystemExit("usage: tata_phase5_push_profile_acceptance.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
