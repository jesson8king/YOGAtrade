#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize TATA Phase 6 dispatch-intent acceptance."""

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
from tata_phase5_push_profile import CORE_ACCELERATION_WATCH_CANDIDATE
from tata_phase5_push_profile_acceptance import ACCEPTANCE_PASS
from tata_phase5_push_profile_acceptance import SCHEMA_VERSION as PHASE5_ACCEPTANCE_SCHEMA_VERSION
from tata_phase6_dispatch_intent import BOUNDARY_NOTES
from tata_phase6_dispatch_intent import INTENT_SHADOW
from tata_phase6_dispatch_intent import INTENT_URGENT
from tata_phase6_dispatch_intent import INTENT_WATCH
from tata_phase6_dispatch_intent import SCHEMA_VERSION as DISPATCH_INTENT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase6_dispatch_acceptance_v1"
ACCEPTANCE_FAIL = "FAIL"
ALLOWED_INTENTS_BY_LABEL = {
    "core_risk_confirmed_candidate": INTENT_URGENT,
    "core_risk_warning_candidate": INTENT_URGENT,
    CORE_ACCELERATION_WATCH_CANDIDATE: INTENT_URGENT,
    "core_repair_or_realization_candidate": INTENT_WATCH,
    "watch_label_only": INTENT_WATCH,
    "watch_review_summary_only": INTENT_WATCH,
    "shadow_observation_only": INTENT_SHADOW,
}


class CheckResult(TypedDict):
    name: str
    passed: bool
    detail: str


class Phase6AcceptanceError(RuntimeError):
    """Raised when the Phase 6 acceptance summary cannot be built safely."""


def normalize_date(value: str) -> str:
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD: value={value!r}")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase6AcceptanceError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise Phase6AcceptanceError(f"failed to read json: path={path}") from exc


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Phase6AcceptanceError(f"failed to read file: path={path}") from exc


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


def intent_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase6_dispatch_intent_{trade_date}.json",
        output_dir / f"tata_phase6_dispatch_intent_{trade_date}.md",
    )


def acceptance_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase6_dispatch_acceptance_{trade_date}.json",
        output_dir / f"tata_phase6_dispatch_acceptance_{trade_date}.md",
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


def boundary_is_locked(intent: dict[str, Any]) -> tuple[bool, str]:
    boundary = intent.get("boundary")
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


def upstream_phase5_acceptance_still_pass(base_path: Path, intent: dict[str, Any]) -> tuple[bool, str]:
    contract = intent.get("input_contract")
    if not isinstance(contract, dict):
        return False, "input_contract missing"
    raw_path = str(contract.get("phase5_acceptance_path", "")).strip()
    if not raw_path:
        return False, "phase5_acceptance_path missing"
    resolved = resolve_contract_path(base_path, raw_path)
    if not resolved.exists():
        return False, f"phase5_acceptance_path missing: path={resolved}"
    payload = read_json(resolved)
    if not isinstance(payload, dict):
        return False, "phase5 acceptance not object"
    schema_version = str(payload.get("schema_version", ""))
    overall_status = str(payload.get("overall_status", ""))
    return (
        schema_version == PHASE5_ACCEPTANCE_SCHEMA_VERSION and overall_status == ACCEPTANCE_PASS,
        f"schema={schema_version or 'missing'}, overall={overall_status or 'missing'}",
    )


def all_rows(intent: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_rows = intent.get("urgent_review_only_candidates")
    watch_rows = intent.get("watch_review_only_candidates")
    shadow_rows = intent.get("shadow_suppressed_only_candidates")
    if not isinstance(urgent_rows, list):
        raise Phase6AcceptanceError("urgent_review_only_candidates missing")
    if not isinstance(watch_rows, list):
        raise Phase6AcceptanceError("watch_review_only_candidates missing")
    if not isinstance(shadow_rows, list):
        raise Phase6AcceptanceError("shadow_suppressed_only_candidates missing")
    return urgent_rows, watch_rows, shadow_rows


def dispatch_rows_valid(intent: dict[str, Any]) -> tuple[bool, str]:
    urgent_rows, watch_rows, shadow_rows = all_rows(intent)
    invalid: list[str] = []
    for bucket_name, rows in (
        ("urgent", urgent_rows),
        ("watch", watch_rows),
        ("shadow", shadow_rows),
    ):
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                return False, f"{bucket_name}[{index}] not object"
            advisory_label = str(row.get("advisory_label", "")).strip()
            dispatch_intent = str(row.get("dispatch_intent", "")).strip()
            expected_intent = ALLOWED_INTENTS_BY_LABEL.get(advisory_label)
            if expected_intent is None:
                invalid.append(f"{bucket_name}[{index}]:unknown_label={advisory_label or 'missing'}")
                continue
            if dispatch_intent != expected_intent:
                invalid.append(f"{bucket_name}[{index}]:{dispatch_intent}->{expected_intent}")
            if bucket_name == "urgent" and dispatch_intent != INTENT_URGENT:
                invalid.append(f"{bucket_name}[{index}]:wrong_list_position={dispatch_intent}")
            if bucket_name == "watch" and dispatch_intent != INTENT_WATCH:
                invalid.append(f"{bucket_name}[{index}]:wrong_list_position={dispatch_intent}")
            if bucket_name == "shadow" and dispatch_intent != INTENT_SHADOW:
                invalid.append(f"{bucket_name}[{index}]:wrong_list_position={dispatch_intent}")
            if row.get("dispatch_allowed") is not False:
                invalid.append(f"{bucket_name}[{index}]:dispatch_allowed")
            if row.get("delivery_bound") is not False:
                invalid.append(f"{bucket_name}[{index}]:delivery_bound")
            if advisory_label == "shadow_observation_only" and dispatch_intent != INTENT_SHADOW:
                invalid.append(f"{bucket_name}[{index}]:shadow_not_suppressed")
    return len(invalid) == 0, f"invalid={invalid[:10]}"


def no_duplicate_source_rows(intent: dict[str, Any]) -> tuple[bool, str]:
    urgent_rows, watch_rows, shadow_rows = all_rows(intent)
    seen: set[str] = set()
    duplicates: list[str] = []
    for rows in (urgent_rows, watch_rows, shadow_rows):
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


def summary_counts_match_lists(intent: dict[str, Any]) -> tuple[bool, str]:
    summary = intent.get("summary")
    if not isinstance(summary, dict):
        return False, "summary missing"
    urgent_rows, watch_rows, shadow_rows = all_rows(intent)
    expected = {
        "urgent_review_only_count": len(urgent_rows),
        "watch_review_only_count": len(watch_rows),
        "shadow_suppressed_only_count": len(shadow_rows),
        "total_dispatch_rows": len(urgent_rows) + len(watch_rows) + len(shadow_rows),
    }
    mismatches: list[str] = []
    for key, value in expected.items():
        actual = summary.get(key)
        if actual != value:
            mismatches.append(f"{key}:{actual}->{value}")
    return len(mismatches) == 0, f"mismatches={mismatches[:10]}"


def forbidden_execution_tokens_absent(markdown_text: str) -> tuple[bool, str]:
    hits = [token for token in FORBIDDEN_EXECUTION_TOKENS if token in markdown_text]
    return len(hits) == 0, f"hits={hits}"


def validate_intent(base_path: Path, trade_date: str) -> dict[str, Any]:
    json_path, md_path = intent_paths(base_path, trade_date)
    checks: list[CheckResult] = []
    if not json_path.exists():
        append_check(checks, "intent_exists", False, relative_path(base_path, json_path))
        return {
            "date": trade_date,
            "intent_path": relative_path(base_path, json_path),
            "markdown_path": relative_path(base_path, md_path),
            "status": ACCEPTANCE_FAIL,
            "checks": checks,
            "summary": {},
        }
    append_check(checks, "intent_exists", True, relative_path(base_path, json_path))
    append_check(checks, "intent_markdown_exists", md_path.exists(), relative_path(base_path, md_path))
    intent = read_json(json_path)
    if not isinstance(intent, dict):
        raise Phase6AcceptanceError(f"intent must be object: path={json_path}")
    append_check(
        checks,
        "schema_version",
        intent.get("schema_version") == DISPATCH_INTENT_SCHEMA_VERSION,
        str(intent.get("schema_version") or ""),
    )
    append_check(checks, "date_matches", intent.get("date") == trade_date, str(intent.get("date") or ""))
    boundary_ok, boundary_detail = boundary_is_locked(intent)
    append_check(checks, "boundary_locked", boundary_ok, boundary_detail)
    upstream_ok, upstream_detail = upstream_phase5_acceptance_still_pass(base_path, intent)
    append_check(checks, "phase5_acceptance_still_pass", upstream_ok, upstream_detail)
    rows_ok, rows_detail = dispatch_rows_valid(intent)
    append_check(checks, "dispatch_rows_valid", rows_ok, rows_detail)
    duplicates_ok, duplicates_detail = no_duplicate_source_rows(intent)
    append_check(checks, "no_duplicate_source_rows", duplicates_ok, duplicates_detail)
    summary_ok, summary_detail = summary_counts_match_lists(intent)
    append_check(checks, "summary_counts_match_lists", summary_ok, summary_detail)
    json_hits = collect_forbidden_hits(intent, "")
    append_check(checks, "forbidden_execution_tokens_absent_json", len(json_hits) == 0, f"hits={json_hits[:10]}")
    markdown_text = read_text(md_path) if md_path.exists() else ""
    md_ok, md_detail = forbidden_execution_tokens_absent(markdown_text)
    append_check(checks, "forbidden_execution_tokens_absent_markdown", md_ok, md_detail)
    status = ACCEPTANCE_PASS if all(item["passed"] for item in checks) else ACCEPTANCE_FAIL
    summary = intent.get("summary") if isinstance(intent.get("summary"), dict) else {}
    return {
        "date": trade_date,
        "intent_path": relative_path(base_path, json_path),
        "markdown_path": relative_path(base_path, md_path),
        "status": status,
        "checks": checks,
        "summary": {
            "urgent_review_only_count": int(summary.get("urgent_review_only_count", 0) or 0),
            "watch_review_only_count": int(summary.get("watch_review_only_count", 0) or 0),
            "shadow_suppressed_only_count": int(summary.get("shadow_suppressed_only_count", 0) or 0),
            "total_dispatch_rows": int(summary.get("total_dispatch_rows", 0) or 0),
        },
    }


def build_acceptance(base_path: Path, trade_date: str) -> dict[str, Any]:
    day = validate_intent(base_path, trade_date)
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "writes_allowed": [
                "track/tata_v1/tata_phase6_dispatch_acceptance_YYYYMMDD.json",
                "track/tata_v1/tata_phase6_dispatch_acceptance_YYYYMMDD.md",
            ],
        },
        "overall_status": day["status"],
        "day": day,
    }


def render_markdown(acceptance: dict[str, Any]) -> str:
    day = acceptance["day"]
    summary = day.get("summary", {})
    lines = [
        f"# TATA Phase 6 Dispatch Acceptance {acceptance['as_of']}",
        "",
        f"- Schema: `{acceptance['schema_version']}`",
        f"- Generated at: `{acceptance['generated_at']}`",
        f"- Overall status: `{acceptance['overall_status']}`",
        "- Boundary: reads existing Phase 6 intent only; no scheduler integration; no push; no state writes.",
        "",
        "## Result",
        "",
        f"- Date: {day['date']}",
        f"- Status: `{day['status']}`",
        f"- Urgent review only candidates: {summary.get('urgent_review_only_count', 0)}",
        f"- Watch review only candidates: {summary.get('watch_review_only_count', 0)}",
        f"- Shadow suppressed only candidates: {summary.get('shadow_suppressed_only_count', 0)}",
        f"- Total dispatch rows: {summary.get('total_dispatch_rows', 0)}",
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
    parser = argparse.ArgumentParser(description="Build TATA Phase 6 dispatch-intent acceptance.")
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
        raise SystemExit("usage: tata_phase6_dispatch_acceptance.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
