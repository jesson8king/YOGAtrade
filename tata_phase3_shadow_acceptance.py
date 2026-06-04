#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize three-day TATA Phase 3 shadow acceptance.

This script reads existing TATA runtime views and writes only an acceptance
summary under ``track/tata_v1``. It does not generate runtime views, schedule
tasks, send pushes, or write alert state.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal, Sequence, TypedDict

from tata_runtime_view import SHADOW_WATERMARK


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase3_shadow_acceptance_v1"
RUNTIME_VIEW_SCHEMA_VERSION = "tata_runtime_view_v1"
REQUIRED_VIEW_COUNT = 3
ACCEPTANCE_PASS = "PASS"
ACCEPTANCE_FAIL = "FAIL"

ScopeCategory = Literal["core", "watch", "shadow"]


class CheckResult(TypedDict):
    name: str
    passed: bool
    detail: str


class DayResult(TypedDict):
    date: str
    view_path: str
    status: str
    checks: list[CheckResult]
    summary: dict[str, Any]


class Phase3AcceptanceError(RuntimeError):
    """Raised when the acceptance summary cannot be built safely."""


def normalize_date(value: str) -> str:
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD: value={value!r}")


def parse_dates(value: str) -> list[str]:
    dates = [normalize_date(item.strip()) for item in value.split(",") if item.strip()]
    if len(dates) != REQUIRED_VIEW_COUNT:
        raise ValueError(f"Phase 3 compressed acceptance requires exactly 3 dates: dates={dates!r}")
    if len(set(dates)) != len(dates):
        raise ValueError(f"Phase 3 dates must be unique: dates={dates!r}")
    return dates


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase3AcceptanceError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise Phase3AcceptanceError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def runtime_view_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_runtime_view_{trade_date}.json"


def acceptance_output_paths(base_path: Path, as_of: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase3_acceptance_{as_of}.json",
        output_dir / f"tata_phase3_acceptance_{as_of}.md",
    )


def append_check(checks: list[CheckResult], name: str, passed: bool, detail: str) -> None:
    checks.append({"name": name, "passed": bool(passed), "detail": detail})


def task_sections(view: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    sections = view.get("task_sections")
    if not isinstance(sections, dict):
        return {"core": [], "watch": [], "shadow": []}
    result: dict[str, list[dict[str, Any]]] = {"core": [], "watch": [], "shadow": []}
    for category in result:
        rows = sections.get(category)
        if isinstance(rows, list):
            result[category] = [row for row in rows if isinstance(row, dict)]
    return result


def excluded_leaked_into_main(sections: dict[str, list[dict[str, Any]]]) -> bool:
    for category in sections:
        for row in sections[category]:
            if row.get("scope_category") == "excluded":
                return True
    return False


def shadow_rows_without_watermark(sections: dict[str, list[dict[str, Any]]]) -> list[str]:
    missing: list[str] = []
    for row in sections["shadow"]:
        if row.get("shadow_watermark") != SHADOW_WATERMARK:
            missing.append(str(row.get("method") or row.get("name") or "unknown"))
    return missing


def boundary_is_read_only(view: dict[str, Any]) -> tuple[bool, str]:
    boundary = view.get("boundary")
    if not isinstance(boundary, dict):
        return False, "boundary missing"
    read_only = boundary.get("read_only") is True
    push_allowed = boundary.get("push_allowed") is False
    scheduler_integration = boundary.get("scheduler_integration") is False
    forbidden_actions = boundary.get("forbidden_actions")
    action_set = set(forbidden_actions) if isinstance(forbidden_actions, list) else set()
    actions_blocked = {"BUY", "SELL", "AUTO_PASS", "AUTO_REJECT"}.issubset(action_set)
    passed = read_only and push_allowed and scheduler_integration and actions_blocked
    detail = (
        f"read_only={read_only}, push_allowed_false={push_allowed}, "
        f"scheduler_integration_false={scheduler_integration}, actions_blocked={actions_blocked}"
    )
    return passed, detail


def summary_value(summary: dict[str, Any], key: str) -> int:
    value = summary.get(key)
    if isinstance(value, int):
        return value
    return 0


def validate_runtime_view(base_path: Path, trade_date: str) -> DayResult:
    path = runtime_view_path(base_path, trade_date)
    checks: list[CheckResult] = []
    if not path.exists():
        append_check(checks, "runtime_view_exists", False, relative_path(base_path, path))
        return {
            "date": trade_date,
            "view_path": relative_path(base_path, path),
            "status": ACCEPTANCE_FAIL,
            "checks": checks,
            "summary": {},
        }
    view = read_json(path)
    if not isinstance(view, dict):
        raise Phase3AcceptanceError(f"runtime view must be object: path={path}")
    append_check(checks, "runtime_view_exists", True, relative_path(base_path, path))
    append_check(
        checks,
        "schema_version",
        view.get("schema_version") == RUNTIME_VIEW_SCHEMA_VERSION,
        str(view.get("schema_version") or ""),
    )
    append_check(checks, "date_matches", view.get("date") == trade_date, str(view.get("date") or ""))
    summary = view.get("summary") if isinstance(view.get("summary"), dict) else {}
    append_check(
        checks,
        "unclassified_task_count_zero",
        summary_value(summary, "unclassified_task_count") == 0,
        f"unclassified={summary_value(summary, 'unclassified_task_count')}",
    )
    sections = task_sections(view)
    append_check(
        checks,
        "excluded_hidden_from_main",
        not excluded_leaked_into_main(sections),
        "checked core/watch/shadow sections",
    )
    missing_shadow_watermarks = shadow_rows_without_watermark(sections)
    append_check(
        checks,
        "shadow_rows_watermarked",
        len(missing_shadow_watermarks) == 0,
        f"missing={missing_shadow_watermarks}",
    )
    boundary_passed, boundary_detail = boundary_is_read_only(view)
    append_check(checks, "read_only_boundary", boundary_passed, boundary_detail)
    append_check(
        checks,
        "dense_morning_latency_recorded",
        summary_value(summary, "dense_morning_latency_count") > 0,
        f"dense_morning_latency_count={summary_value(summary, 'dense_morning_latency_count')}",
    )
    status = ACCEPTANCE_PASS if all(item["passed"] for item in checks) else ACCEPTANCE_FAIL
    return {
        "date": trade_date,
        "view_path": relative_path(base_path, path),
        "status": status,
        "checks": checks,
        "summary": {
            "task_counts": summary.get("task_counts") if isinstance(summary.get("task_counts"), dict) else {},
            "excluded_task_count": summary_value(summary, "excluded_task_count"),
            "unclassified_task_count": summary_value(summary, "unclassified_task_count"),
            "missing_source_warning_count": summary_value(summary, "missing_source_warning_count"),
            "core_state_count": summary_value(summary, "core_state_count"),
            "dense_morning_latency_count": summary_value(summary, "dense_morning_latency_count"),
        },
    }


def build_acceptance(base_path: Path, dates: list[str], as_of: str) -> dict[str, Any]:
    day_results = [validate_runtime_view(base_path, trade_date) for trade_date in dates]
    passed_days = sum(1 for result in day_results if result["status"] == ACCEPTANCE_PASS)
    overall_status = ACCEPTANCE_PASS if passed_days == len(day_results) else ACCEPTANCE_FAIL
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "window": {
            "mode": "compressed_3_trading_day_shadow_acceptance",
            "dates": dates,
            "required_view_count": REQUIRED_VIEW_COUNT,
            "passed_view_count": passed_days,
        },
        "boundary": {
            "read_only": True,
            "push_allowed": False,
            "scheduler_integration": False,
            "writes_allowed": [
                "track/tata_v1/tata_phase3_acceptance_YYYYMMDD.json",
                "track/tata_v1/tata_phase3_acceptance_YYYYMMDD.md",
            ],
            "does_not_generate_runtime_views": True,
        },
        "overall_status": overall_status,
        "days": day_results,
    }


def markdown_cell(value: Any) -> str:
    return str(value).replace("\n", " ").replace("|", "\\|")


def render_checks(checks: list[CheckResult]) -> str:
    passed = sum(1 for check in checks if check["passed"])
    return f"{passed}/{len(checks)}"


def render_acceptance_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# TATA Phase 3 Shadow Acceptance {report['as_of']}",
        "",
        f"- Schema: `{report['schema_version']}`",
        f"- Generated at: `{report['generated_at']}`",
        f"- Overall status: `{report['overall_status']}`",
        "- Boundary: reads existing runtime views only; no scheduler integration; no push; no state writes.",
        "",
        "## Window",
        "",
        f"- Mode: `{report['window']['mode']}`",
        f"- Dates: {', '.join(report['window']['dates'])}",
        f"- Passed views: {report['window']['passed_view_count']}/{report['window']['required_view_count']}",
        "",
        "## Daily Results",
        "",
        "| Date | Status | Checks | Core | Watch | Shadow | Excluded | Missing Sources | View |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for day in report["days"]:
        summary = day["summary"]
        task_counts = summary.get("task_counts") if isinstance(summary.get("task_counts"), dict) else {}
        lines.append(
            "| {date} | {status} | {checks} | {core} | {watch} | {shadow} | {excluded} | {missing} | `{view}` |".format(
                date=day["date"],
                status=day["status"],
                checks=render_checks(day["checks"]),
                core=task_counts.get("core", 0),
                watch=task_counts.get("watch", 0),
                shadow=task_counts.get("shadow", 0),
                excluded=summary.get("excluded_task_count", 0),
                missing=summary.get("missing_source_warning_count", 0),
                view=markdown_cell(day["view_path"]),
            )
        )
    lines.extend(["", "## Failed Checks", ""])
    failed_lines = 0
    lines.append("| Date | Check | Detail |")
    lines.append("|---|---|---|")
    for day in report["days"]:
        for check in day["checks"]:
            if check["passed"]:
                continue
            failed_lines += 1
            lines.append(
                "| {date} | {name} | {detail} |".format(
                    date=day["date"],
                    name=markdown_cell(check["name"]),
                    detail=markdown_cell(check["detail"]),
                )
            )
    if failed_lines == 0:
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
        raise Phase3AcceptanceError(f"failed to write output: path={path}") from exc


def write_acceptance(base_path: Path, as_of: str, report: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = acceptance_output_paths(base_path, as_of)
    json_text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_text = render_acceptance_markdown(report)
    write_text_atomic(json_path, json_text)
    write_text_atomic(md_path, md_text)
    return json_path, md_path


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build TATA Phase 3 shadow acceptance summary")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build", help="build acceptance summary")
    build_parser.add_argument("--dates", required=True, help="comma-separated YYYYMMDD dates; exactly 3")
    build_parser.add_argument("--as-of", required=True, help="YYYYMMDD output suffix")
    build_parser.add_argument("--base-path", required=True, help="YOGA base path")
    build_parser.add_argument("--write", action="store_true", help="write track/tata_v1 acceptance outputs")
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command != "build":
        raise Phase3AcceptanceError(f"unsupported command: command={args.command!r}")
    base_path = Path(str(args.base_path)).resolve()
    dates = parse_dates(str(args.dates))
    as_of = normalize_date(str(args.as_of))
    report = build_acceptance(base_path, dates, as_of)
    if args.write:
        json_path, md_path = write_acceptance(base_path, as_of, report)
        print(json.dumps({"json": str(json_path), "md": str(md_path), "status": report["overall_status"]}, ensure_ascii=False))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
