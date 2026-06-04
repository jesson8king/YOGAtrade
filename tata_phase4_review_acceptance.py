#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize TATA Phase 4 review-view acceptance."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

from tata_runtime_view import SHADOW_WATERMARK


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase4_review_acceptance_v1"
REVIEW_VIEW_SCHEMA_VERSION = "tata_review_view_v1"
ACCEPTANCE_PASS = "PASS"
ACCEPTANCE_FAIL = "FAIL"
FORBIDDEN_EXECUTION_TOKENS = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")


class CheckResult(TypedDict):
    name: str
    passed: bool
    detail: str


class DayResult(TypedDict):
    date: str
    view_path: str
    markdown_path: str
    status: str
    checks: list[CheckResult]
    summary: dict[str, Any]


class Phase4AcceptanceError(RuntimeError):
    """Raised when the Phase 4 acceptance summary cannot be built safely."""


def normalize_date(value: str) -> str:
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD: value={value!r}")


def parse_dates(value: str) -> list[str]:
    dates = [normalize_date(item.strip()) for item in value.split(",") if item.strip()]
    if not dates:
        raise ValueError("at least one date is required")
    if len(set(dates)) != len(dates):
        raise ValueError(f"Phase 4 dates must be unique: dates={dates!r}")
    return dates


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase4AcceptanceError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise Phase4AcceptanceError(f"failed to read json: path={path}") from exc


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Phase4AcceptanceError(f"failed to read file: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def review_view_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_review_view_{trade_date}.json",
        output_dir / f"tata_review_view_{trade_date}.md",
    )


def acceptance_output_paths(base_path: Path, as_of: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase4_acceptance_{as_of}.json",
        output_dir / f"tata_phase4_acceptance_{as_of}.md",
    )


def append_check(checks: list[CheckResult], name: str, passed: bool, detail: str) -> None:
    checks.append({"name": name, "passed": bool(passed), "detail": detail})


def required_sources_present(view: dict[str, Any]) -> tuple[bool, str]:
    sources = view.get("sources")
    if not isinstance(sources, list):
        return False, "sources missing"
    missing_required: list[str] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        if bool(source.get("required")) and not bool(source.get("found")):
            missing_required.append(str(source.get("name") or "unknown"))
    return len(missing_required) == 0, f"missing_required={missing_required}"


def boundary_is_locked(view: dict[str, Any]) -> tuple[bool, str]:
    boundary = view.get("boundary")
    if not isinstance(boundary, dict):
        return False, "boundary missing"
    read_only = boundary.get("read_only") is True
    scheduler_integration = boundary.get("scheduler_integration") is False
    push_allowed = boundary.get("push_allowed") is False
    execution_language_allowed = boundary.get("execution_language_allowed") is False
    threshold_feedback_allowed = boundary.get("threshold_feedback_allowed") is False
    passed = all(
        (
            read_only,
            scheduler_integration,
            push_allowed,
            execution_language_allowed,
            threshold_feedback_allowed,
        )
    )
    detail = (
        f"read_only={read_only}, scheduler_integration_false={scheduler_integration}, "
        f"push_allowed_false={push_allowed}, execution_language_allowed_false={execution_language_allowed}, "
        f"threshold_feedback_allowed_false={threshold_feedback_allowed}"
    )
    return passed, detail


def core_sections_present(view: dict[str, Any]) -> tuple[bool, str]:
    core_review = view.get("core_review")
    if not isinstance(core_review, dict):
        return False, "core_review missing"
    required_keys = (
        "data_harbor_daily_review",
        "data_harbor_evening_analysis",
        "data_harbor_ai_accuracy_report",
    )
    missing = [key for key in required_keys if core_review.get(key) is None]
    return len(missing) == 0, f"missing={missing}"


def shadow_rows_watermarked(view: dict[str, Any]) -> tuple[bool, str]:
    shadow_review = view.get("shadow_review")
    if not isinstance(shadow_review, dict):
        return False, "shadow_review missing"
    missing: list[str] = []
    for key, value in shadow_review.items():
        if value is None:
            continue
        if not isinstance(value, dict):
            missing.append(key)
            continue
        if value.get("shadow_watermark") != SHADOW_WATERMARK:
            missing.append(key)
    return len(missing) == 0, f"missing={missing}"


def forbidden_execution_tokens_absent(markdown_text: str) -> tuple[bool, str]:
    hits = [token for token in FORBIDDEN_EXECUTION_TOKENS if token in markdown_text]
    return len(hits) == 0, f"hits={hits}"


def collect_forbidden_json_hits(payload: Any, path: str) -> list[str]:
    hits: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_path = f"{path}.{key}" if path else str(key)
            hits.extend(collect_forbidden_json_hits(value, key_path))
        return hits
    if isinstance(payload, list):
        for index, value in enumerate(payload):
            item_path = f"{path}[{index}]"
            hits.extend(collect_forbidden_json_hits(value, item_path))
        return hits
    if isinstance(payload, str):
        for token in FORBIDDEN_EXECUTION_TOKENS:
            if token in payload:
                hits.append(f"{path}:{token}")
    return hits


def validate_review_view(base_path: Path, trade_date: str) -> DayResult:
    json_path, md_path = review_view_paths(base_path, trade_date)
    checks: list[CheckResult] = []
    if not json_path.exists():
        append_check(checks, "review_view_exists", False, relative_path(base_path, json_path))
        return {
            "date": trade_date,
            "view_path": relative_path(base_path, json_path),
            "markdown_path": relative_path(base_path, md_path),
            "status": ACCEPTANCE_FAIL,
            "checks": checks,
            "summary": {},
        }
    append_check(checks, "review_view_exists", True, relative_path(base_path, json_path))
    append_check(checks, "review_markdown_exists", md_path.exists(), relative_path(base_path, md_path))
    view = read_json(json_path)
    if not isinstance(view, dict):
        raise Phase4AcceptanceError(f"review view must be object: path={json_path}")
    append_check(
        checks,
        "schema_version",
        view.get("schema_version") == REVIEW_VIEW_SCHEMA_VERSION,
        str(view.get("schema_version") or ""),
    )
    append_check(checks, "date_matches", view.get("date") == trade_date, str(view.get("date") or ""))
    required_ok, required_detail = required_sources_present(view)
    append_check(checks, "required_sources_present", required_ok, required_detail)
    boundary_ok, boundary_detail = boundary_is_locked(view)
    append_check(checks, "boundary_locked", boundary_ok, boundary_detail)
    core_ok, core_detail = core_sections_present(view)
    append_check(checks, "core_sections_present", core_ok, core_detail)
    shadow_ok, shadow_detail = shadow_rows_watermarked(view)
    append_check(checks, "shadow_rows_watermarked", shadow_ok, shadow_detail)
    json_execution_hits = collect_forbidden_json_hits(view, "")
    append_check(
        checks,
        "forbidden_execution_tokens_absent_json",
        len(json_execution_hits) == 0,
        f"hits={json_execution_hits[:10]}",
    )
    markdown_text = read_text(md_path) if md_path.exists() else ""
    execution_ok, execution_detail = forbidden_execution_tokens_absent(markdown_text)
    append_check(checks, "forbidden_execution_tokens_absent", execution_ok, execution_detail)
    status = ACCEPTANCE_PASS if all(item["passed"] for item in checks) else ACCEPTANCE_FAIL
    summary = view.get("summary") if isinstance(view.get("summary"), dict) else {}
    return {
        "date": trade_date,
        "view_path": relative_path(base_path, json_path),
        "markdown_path": relative_path(base_path, md_path),
        "status": status,
        "checks": checks,
        "summary": {
            "source_count": int(summary.get("source_count", 0) or 0),
            "found_source_count": int(summary.get("found_source_count", 0) or 0),
            "missing_source_warning_count": int(summary.get("missing_source_warning_count", 0) or 0),
            "core_sections_ready": int(summary.get("core_sections_ready", 0) or 0),
            "watch_sections_ready": int(summary.get("watch_sections_ready", 0) or 0),
            "shadow_sections_ready": int(summary.get("shadow_sections_ready", 0) or 0),
        },
    }


def build_acceptance(base_path: Path, dates: list[str], as_of: str) -> dict[str, Any]:
    day_results = [validate_review_view(base_path, trade_date) for trade_date in dates]
    passed_days = sum(1 for result in day_results if result["status"] == ACCEPTANCE_PASS)
    overall_status = ACCEPTANCE_PASS if passed_days == len(day_results) else ACCEPTANCE_FAIL
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "window": {
            "mode": "review_view_integration_acceptance",
            "dates": dates,
            "required_view_count": len(dates),
            "passed_view_count": passed_days,
        },
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "writes_allowed": [
                "track/tata_v1/tata_phase4_acceptance_YYYYMMDD.json",
                "track/tata_v1/tata_phase4_acceptance_YYYYMMDD.md",
            ],
        },
        "overall_status": overall_status,
        "days": day_results,
    }


def render_markdown(acceptance: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# TATA Phase 4 Review Acceptance {acceptance['as_of']}",
        "",
        f"- Schema: `{acceptance['schema_version']}`",
        f"- Generated at: `{acceptance['generated_at']}`",
        f"- Overall status: `{acceptance['overall_status']}`",
        "- Boundary: reads existing review views only; no scheduler integration; no push; no state writes.",
        "",
        "## Window",
        "",
        f"- Mode: `{acceptance['window']['mode']}`",
        f"- Dates: {', '.join(acceptance['window']['dates'])}",
        f"- Passed views: {acceptance['window']['passed_view_count']}/{acceptance['window']['required_view_count']}",
        "",
        "## Daily Results",
        "",
        "| Date | Status | Checks | Sources | Missing Warnings | Core | Watch | Shadow | View |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for day in acceptance["days"]:
        passed_checks = sum(1 for item in day["checks"] if item["passed"])
        total_checks = len(day["checks"])
        summary = day.get("summary", {})
        lines.append(
            "| {date} | {status} | {passed}/{total} | {found}/{source_count} | {missing} | {core} | {watch} | {shadow} | `{view_path}` |".format(
                date=day["date"],
                status=day["status"],
                passed=passed_checks,
                total=total_checks,
                found=summary.get("found_source_count", 0),
                source_count=summary.get("source_count", 0),
                missing=summary.get("missing_source_warning_count", 0),
                core=summary.get("core_sections_ready", 0),
                watch=summary.get("watch_sections_ready", 0),
                shadow=summary.get("shadow_sections_ready", 0),
                view_path=day["view_path"],
            )
        )
    lines.extend(["", "## Failed Checks", ""])
    lines.extend(["| Date | Check | Detail |", "|---|---|---|"])
    failed = False
    for day in acceptance["days"]:
        for check in day["checks"]:
            if check["passed"]:
                continue
            failed = True
            lines.append(f"| {day['date']} | {check['name']} | {check['detail']} |")
    if not failed:
        lines.append("| - | - | - |")
    lines.append("")
    return "\n".join(lines)


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        raise Phase4AcceptanceError(f"failed to write output: path={path}") from exc


def write_acceptance(base_path: Path, as_of: str, acceptance: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = acceptance_output_paths(base_path, as_of)
    json_text = json.dumps(acceptance, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_text = render_markdown(acceptance)
    write_text_atomic(json_path, json_text)
    write_text_atomic(md_path, md_text)
    return json_path, md_path


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build TATA Phase 4 review-view acceptance")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build", help="build acceptance summary")
    build_parser.add_argument("--dates", required=True, help="comma-separated YYYYMMDD list")
    build_parser.add_argument("--as-of", required=True, help="YYYYMMDD")
    build_parser.add_argument("--base-path", help="YOGA base path")
    build_parser.add_argument("--write", action="store_true")
    return parser.parse_args(argv)


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command != "build":
        raise Phase4AcceptanceError(f"unsupported command: command={args.command!r}")
    base_path = resolve_base_path(args.base_path)
    dates = parse_dates(str(args.dates))
    as_of = normalize_date(str(args.as_of))
    acceptance = build_acceptance(base_path, dates, as_of)
    if args.write:
        json_path, md_path = write_acceptance(base_path, as_of, acceptance)
        print(json.dumps({"json": str(json_path), "md": str(md_path)}, ensure_ascii=False))
    else:
        print(json.dumps(acceptance, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
