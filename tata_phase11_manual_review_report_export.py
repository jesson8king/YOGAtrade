#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Export the TATA Phase 11 manual review board as a report bundle."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from tata_phase11_manual_review_board import SCHEMA_VERSION as BOARD_SCHEMA_VERSION
from tata_phase11_manual_review_board_acceptance import ACCEPTANCE_PASS
from tata_phase11_manual_review_board_acceptance import SCHEMA_VERSION as BOARD_ACCEPTANCE_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase11_manual_review_report_export_v1"
SECTION_ORDER = (
    "urgent_review_board_section_rows",
    "repair_review_board_section_rows",
    "watch_review_board_section_rows",
    "watch_summary_board_section_rows",
    "shadow_suppressed_board_section_rows",
)
SECTION_TITLES = {
    "urgent_review_board_section_rows": "Urgent Review",
    "repair_review_board_section_rows": "Repair Review",
    "watch_review_board_section_rows": "Watch Review",
    "watch_summary_board_section_rows": "Watch Summary",
    "shadow_suppressed_board_section_rows": "Shadow Suppressed",
}
PRIORITY_ORDER = {
    "high": 0,
    "medium": 1,
    "low": 2,
    "suppressed": 3,
}
CSV_FIELDS = (
    "board_section",
    "section_title",
    "ts_code",
    "semantic_state",
    "display_item",
    "advisory_label",
    "human_review_priority",
    "reason",
    "delivery_discovery_class",
    "source_bucket",
    "dispatch_intent",
    "dispatcher_lane",
    "routing_profile",
    "source_row_key",
)


class Phase11ManualReviewReportExportError(RuntimeError):
    """Raised when the Phase 11 report/export bundle cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if len(value) == 8 and value.isdigit():
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase11ManualReviewReportExportError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase11ManualReviewReportExportError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def board_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase11_manual_review_board_{trade_date}.json"


def acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase11_manual_review_board_acceptance_{trade_date}.json"


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase11_manual_review_report_export_{trade_date}.json",
        output_dir / f"tata_phase11_manual_review_report_export_{trade_date}.md",
        output_dir / f"tata_phase11_manual_review_report_export_{trade_date}.csv",
    )


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase11ManualReviewReportExportError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase11ManualReviewReportExportError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase11ManualReviewReportExportError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_acceptance_pass(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    day = payload.get("day")
    checks_payload = day.get("checks") if isinstance(day, dict) else None
    checks_ok = isinstance(checks_payload, list) and all(
        isinstance(item, dict) and item.get("passed") is True for item in checks_payload
    )
    if overall != ACCEPTANCE_PASS or not checks_ok:
        raise Phase11ManualReviewReportExportError(
            f"{label} must be PASS with all checks passed: overall={overall or 'missing'}, checks_all_pass={checks_ok}"
        )


def require_rows(board: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = board.get(key)
    if not isinstance(rows, list):
        raise Phase11ManualReviewReportExportError(f"{key} missing")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise Phase11ManualReviewReportExportError(f"{key}[{index}] must be object")
    return rows


def display_item(row: dict[str, Any]) -> str:
    ts_code = str(row.get("ts_code", "")).strip()
    semantic_state = str(row.get("semantic_state", "")).strip()
    source_row_key = str(row.get("source_row_key", "")).strip()
    if ts_code and semantic_state:
        return f"{ts_code} / {semantic_state}"
    if ts_code:
        return ts_code
    return source_row_key


def flatten_rows(board: dict[str, Any]) -> list[dict[str, str]]:
    flat_rows: list[dict[str, str]] = []
    for section_key in SECTION_ORDER:
        rows = require_rows(board, section_key)
        for row in rows:
            flat_rows.append(
                {
                    "board_section": str(row.get("board_section", "")),
                    "section_title": SECTION_TITLES[section_key],
                    "ts_code": str(row.get("ts_code", "")),
                    "semantic_state": str(row.get("semantic_state", "")),
                    "display_item": display_item(row),
                    "advisory_label": str(row.get("advisory_label", "")),
                    "human_review_priority": str(row.get("human_review_priority", "")),
                    "reason": str(row.get("reason", "")),
                    "delivery_discovery_class": str(row.get("delivery_discovery_class", "")),
                    "source_bucket": str(row.get("source_bucket", "")),
                    "dispatch_intent": str(row.get("dispatch_intent", "")),
                    "dispatcher_lane": str(row.get("dispatcher_lane", "")),
                    "routing_profile": str(row.get("routing_profile", "")),
                    "source_row_key": str(row.get("source_row_key", "")),
                }
            )
    flat_rows.sort(
        key=lambda row: (
            SECTION_ORDER.index(f"{row['board_section']}_rows"),
            PRIORITY_ORDER.get(row["human_review_priority"], 9),
            row["display_item"],
        )
    )
    return flat_rows


def build_bundle(base_path: Path, trade_date: str) -> dict[str, Any]:
    board_json_path = board_path(base_path, trade_date)
    acceptance_json_path = acceptance_path(base_path, trade_date)
    board = require_existing_json(board_json_path)
    acceptance = require_existing_json(acceptance_json_path)
    require_schema(board, BOARD_SCHEMA_VERSION, "phase11 board")
    require_schema(acceptance, BOARD_ACCEPTANCE_SCHEMA_VERSION, "phase11 acceptance")
    require_acceptance_pass(acceptance, "phase11 acceptance")

    summary = board.get("summary")
    if not isinstance(summary, dict):
        raise Phase11ManualReviewReportExportError("board summary missing")

    flat_rows = flatten_rows(board)
    urgent_rows = [row for row in flat_rows if row["board_section"] == "urgent_review_board_section"]
    watch_summary_rows = [row for row in flat_rows if row["board_section"] == "watch_summary_board_section"]

    return {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "input_contract": {
            "phase11_manual_review_board_path": relative_path(base_path, board_json_path),
            "phase11_manual_review_board_acceptance_path": relative_path(base_path, acceptance_json_path),
        },
        "summary": {
            "urgent_review_board_section_count": summary.get("urgent_review_board_section_count"),
            "repair_review_board_section_count": summary.get("repair_review_board_section_count"),
            "watch_review_board_section_count": summary.get("watch_review_board_section_count"),
            "watch_summary_board_section_count": summary.get("watch_summary_board_section_count"),
            "shadow_suppressed_board_section_count": summary.get("shadow_suppressed_board_section_count"),
            "total_board_rows": summary.get("total_board_rows"),
        },
        "urgent_focus_rows": urgent_rows,
        "watch_summary_rows": watch_summary_rows,
        "flat_rows": flat_rows,
    }


def render_markdown(bundle: dict[str, Any]) -> str:
    summary = bundle["summary"]
    lines = [
        f"# TATA Manual Review Report Export {bundle['date']}",
        "",
        f"- Schema: `{bundle['schema_version']}`",
        f"- Generated at: `{bundle['generated_at']}`",
        "- Scope: read-only report/export bundle derived from Phase 11 manual review board.",
        "",
        "## Summary",
        "",
        f"- Urgent review rows: {summary['urgent_review_board_section_count']}",
        f"- Repair review rows: {summary['repair_review_board_section_count']}",
        f"- Watch review rows: {summary['watch_review_board_section_count']}",
        f"- Watch summary rows: {summary['watch_summary_board_section_count']}",
        f"- Shadow suppressed rows: {summary['shadow_suppressed_board_section_count']}",
        f"- Total rows: {summary['total_board_rows']}",
        "",
        "## Urgent Focus",
        "",
    ]
    urgent_rows = bundle["urgent_focus_rows"]
    if urgent_rows:
        for row in urgent_rows:
            lines.append(
                f"- {row['display_item']} | label={row['advisory_label']} | priority={row['human_review_priority']} | reason={row['reason']}"
            )
    else:
        lines.append("- none")
    lines.extend(["", "## Watch Summary", ""])
    watch_summary_rows = bundle["watch_summary_rows"]
    if watch_summary_rows:
        for row in watch_summary_rows:
            lines.append(
                f"- {row['display_item']} | label={row['advisory_label']} | priority={row['human_review_priority']} | reason={row['reason']}"
            )
    else:
        lines.append("- none")
    lines.extend(
        [
            "",
            "## Export Fields",
            "",
            "- `board_section`",
            "- `section_title`",
            "- `ts_code`",
            "- `semantic_state`",
            "- `display_item`",
            "- `advisory_label`",
            "- `human_review_priority`",
            "- `reason`",
            "- `delivery_discovery_class`",
            "- `source_bucket`",
            "- `dispatch_intent`",
            "- `dispatcher_lane`",
            "- `routing_profile`",
            "- `source_row_key`",
            "",
        ]
    )
    return "\n".join(lines)


def write_csv(path: Path, flat_rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_FIELDS))
        writer.writeheader()
        for row in flat_rows:
            writer.writerow(row)


def write_outputs(base_path: Path, trade_date: str, bundle: dict[str, Any]) -> tuple[Path, Path, Path]:
    json_path, md_path, csv_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(bundle), encoding="utf-8")
    write_csv(csv_path, bundle["flat_rows"])
    return json_path, md_path, csv_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 11 manual review report/export bundle.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    bundle = build_bundle(base_path, trade_date)
    payload: dict[str, Any] = {"bundle": bundle}
    if args.write:
        json_path, md_path, csv_path = write_outputs(base_path, trade_date, bundle)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
        payload["csv"] = str(csv_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit(
            "usage: tata_phase11_manual_review_report_export.py build --date YYYYMMDD [--write]"
        )
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
