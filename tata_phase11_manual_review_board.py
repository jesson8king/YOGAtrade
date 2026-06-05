#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 11 manual review board contract."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from tata_phase5_push_profile import FORBIDDEN_EXECUTION_TOKENS
from tata_phase5_push_profile import CORE_ACCELERATION_WATCH_CANDIDATE
from tata_phase7_dispatcher_acceptance import ACCEPTANCE_PASS
from tata_phase9_delivery_discovery import CLASS_REPAIR
from tata_phase9_delivery_discovery import CLASS_SHADOW
from tata_phase9_delivery_discovery import CLASS_URGENT
from tata_phase9_delivery_discovery import CLASS_WATCH
from tata_phase9_delivery_discovery import CLASS_WATCH_SUMMARY
from tata_phase9_delivery_discovery_acceptance import SCHEMA_VERSION as PHASE9_ACCEPTANCE_SCHEMA_VERSION
from tata_phase9_delivery_discovery import SCHEMA_VERSION as PHASE9_CONTRACT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase11_manual_review_board_v1"
BOUNDARY_NOTES = [
    "manual review board is presentation-only; consumers must group on delivery_discovery_class plus advisory_label together",
    "board_section is the binding machine-consumption section; dispatch_allowed and delivery_bound must remain false in phase11",
]
SECTION_URGENT = "urgent_review_board_section"
SECTION_REPAIR = "repair_review_board_section"
SECTION_WATCH = "watch_review_board_section"
SECTION_WATCH_SUMMARY = "watch_summary_board_section"
SECTION_SHADOW = "shadow_suppressed_board_section"
PAIR_TO_BOARD_SECTION = {
    (CLASS_URGENT, "core_risk_confirmed_candidate"): SECTION_URGENT,
    (CLASS_URGENT, "core_risk_warning_candidate"): SECTION_URGENT,
    (CLASS_URGENT, CORE_ACCELERATION_WATCH_CANDIDATE): SECTION_URGENT,
    (CLASS_REPAIR, "core_repair_or_realization_candidate"): SECTION_REPAIR,
    (CLASS_WATCH, "watch_label_only"): SECTION_WATCH,
    (CLASS_WATCH_SUMMARY, "watch_review_summary_only"): SECTION_WATCH_SUMMARY,
    (CLASS_SHADOW, "shadow_observation_only"): SECTION_SHADOW,
}


class Phase11ManualReviewBoardError(RuntimeError):
    """Raised when the Phase 11 manual review board cannot be built safely."""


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
        raise Phase11ManualReviewBoardError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase11ManualReviewBoardError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase11_manual_review_board_{trade_date}.json",
        output_dir / f"tata_phase11_manual_review_board_{trade_date}.md",
    )


def phase9_contract_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase9_delivery_discovery_{trade_date}.json"


def phase9_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase9_delivery_discovery_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase11ManualReviewBoardError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase11ManualReviewBoardError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase11ManualReviewBoardError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    if overall != ACCEPTANCE_PASS:
        raise Phase11ManualReviewBoardError(f"{label} must be PASS: actual={overall or 'missing'}")


def build_row(row: dict[str, Any], source_delivery_discovery_rel: str) -> dict[str, Any]:
    delivery_discovery_class = str(row.get("delivery_discovery_class", "")).strip()
    advisory_label = str(row.get("advisory_label", "")).strip()
    board_section = PAIR_TO_BOARD_SECTION.get((delivery_discovery_class, advisory_label))
    if board_section is None:
        raise Phase11ManualReviewBoardError(
            f"unsupported board pair: delivery_discovery_class={delivery_discovery_class!r}, advisory_label={advisory_label!r}"
        )
    source_row_key = str(row.get("source_row_key", "")).strip()
    if not source_row_key:
        raise Phase11ManualReviewBoardError(f"delivery discovery row missing source_row_key: row={row!r}")
    return {
        "line_key": f"{board_section}:{source_row_key}",
        "source_bucket": str(row.get("source_bucket", "")).strip(),
        "dispatch_intent": str(row.get("dispatch_intent", "")).strip(),
        "advisory_label": advisory_label,
        "dispatcher_lane": str(row.get("dispatcher_lane", "")).strip(),
        "routing_profile": str(row.get("routing_profile", "")).strip(),
        "delivery_discovery_class": delivery_discovery_class,
        "board_section": board_section,
        "human_review_priority": str(row.get("human_review_priority", "")).strip(),
        "dispatch_allowed": False,
        "delivery_bound": False,
        "reason": str(row.get("reason", "")),
        "ts_code": str(row.get("ts_code", "")),
        "semantic_state": str(row.get("semantic_state", "")),
        "source_delivery_discovery_path": source_delivery_discovery_rel,
        "source_row_key": source_row_key,
    }


def build_rows(
    contract: dict[str, Any], source_delivery_discovery_rel: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_source = contract.get("urgent_human_delivery_candidate_rows")
    repair_source = contract.get("repair_human_delivery_candidate_rows")
    watch_source = contract.get("watch_review_discovery_only_rows")
    watch_summary_source = contract.get("watch_summary_archive_only_rows")
    shadow_source = contract.get("shadow_discovery_suppressed_rows")
    if not isinstance(urgent_source, list):
        raise Phase11ManualReviewBoardError("urgent_human_delivery_candidate_rows missing")
    if not isinstance(repair_source, list):
        raise Phase11ManualReviewBoardError("repair_human_delivery_candidate_rows missing")
    if not isinstance(watch_source, list):
        raise Phase11ManualReviewBoardError("watch_review_discovery_only_rows missing")
    if not isinstance(watch_summary_source, list):
        raise Phase11ManualReviewBoardError("watch_summary_archive_only_rows missing")
    if not isinstance(shadow_source, list):
        raise Phase11ManualReviewBoardError("shadow_discovery_suppressed_rows missing")

    urgent_rows: list[dict[str, Any]] = []
    repair_rows: list[dict[str, Any]] = []
    watch_rows: list[dict[str, Any]] = []
    watch_summary_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []

    for row in urgent_source:
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardError("urgent row must be object")
        built = build_row(row, source_delivery_discovery_rel)
        if built["board_section"] != SECTION_URGENT:
            raise Phase11ManualReviewBoardError(
                f"urgent source row mapped to unexpected board section: section={built['board_section']}"
            )
        urgent_rows.append(built)

    for row in repair_source:
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardError("repair row must be object")
        built = build_row(row, source_delivery_discovery_rel)
        if built["board_section"] != SECTION_REPAIR:
            raise Phase11ManualReviewBoardError(
                f"repair source row mapped to unexpected board section: section={built['board_section']}"
            )
        repair_rows.append(built)

    for row in watch_source:
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardError("watch row must be object")
        built = build_row(row, source_delivery_discovery_rel)
        if built["board_section"] != SECTION_WATCH:
            raise Phase11ManualReviewBoardError(
                f"watch source row mapped to unexpected board section: section={built['board_section']}"
            )
        watch_rows.append(built)

    for row in watch_summary_source:
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardError("watch summary row must be object")
        built = build_row(row, source_delivery_discovery_rel)
        if built["board_section"] != SECTION_WATCH_SUMMARY:
            raise Phase11ManualReviewBoardError(
                f"watch summary row mapped to unexpected board section: section={built['board_section']}"
            )
        watch_summary_rows.append(built)

    for row in shadow_source:
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardError("shadow row must be object")
        built = build_row(row, source_delivery_discovery_rel)
        if built["board_section"] != SECTION_SHADOW:
            raise Phase11ManualReviewBoardError(
                f"shadow source row mapped to unexpected board section: section={built['board_section']}"
            )
        shadow_rows.append(built)

    return urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows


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


def build_manual_review_board(base_path: Path, trade_date: str) -> dict[str, Any]:
    contract_path = phase9_contract_path(base_path, trade_date)
    acceptance_path = phase9_acceptance_path(base_path, trade_date)
    contract = require_existing_json(contract_path)
    acceptance = require_existing_json(acceptance_path)
    require_schema(contract, PHASE9_CONTRACT_SCHEMA_VERSION, "phase9 contract")
    require_schema(acceptance, PHASE9_ACCEPTANCE_SCHEMA_VERSION, "phase9 acceptance")
    require_pass_acceptance(acceptance, "phase9 acceptance")

    source_delivery_discovery_rel = relative_path(base_path, contract_path)
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = build_rows(
        contract, source_delivery_discovery_rel
    )

    board = {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "delivery_binding_allowed": False,
            "notes": BOUNDARY_NOTES,
            "writes_allowed": [
                "track/tata_v1/tata_phase11_manual_review_board_YYYYMMDD.json",
                "track/tata_v1/tata_phase11_manual_review_board_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "phase9_delivery_discovery_path": source_delivery_discovery_rel,
            "phase9_delivery_discovery_acceptance_path": relative_path(base_path, acceptance_path),
        },
        "urgent_review_board_section_rows": urgent_rows,
        "repair_review_board_section_rows": repair_rows,
        "watch_review_board_section_rows": watch_rows,
        "watch_summary_board_section_rows": watch_summary_rows,
        "shadow_suppressed_board_section_rows": shadow_rows,
        "summary": {
            "urgent_review_board_section_count": len(urgent_rows),
            "repair_review_board_section_count": len(repair_rows),
            "watch_review_board_section_count": len(watch_rows),
            "watch_summary_board_section_count": len(watch_summary_rows),
            "shadow_suppressed_board_section_count": len(shadow_rows),
            "total_board_rows": len(urgent_rows) + len(repair_rows) + len(watch_rows) + len(watch_summary_rows) + len(shadow_rows),
        },
    }
    forbidden_hits = collect_forbidden_hits(board, "")
    if forbidden_hits:
        raise Phase11ManualReviewBoardError(
            f"forbidden execution tokens found in phase11 manual review board: hits={forbidden_hits[:10]}"
        )
    return board


def render_markdown(board: dict[str, Any]) -> str:
    lines = [
        f"# TATA Phase 11 Manual Review Board {board['date']}",
        "",
        f"- Schema: `{board['schema_version']}`",
        f"- Generated at: `{board['generated_at']}`",
        "- Boundary: manual-review presentation only; no scheduler integration; no real push dispatch; no delivery binding.",
        "- Note: consumers must group on `(delivery_discovery_class, advisory_label)` together; `board_section` is the binding machine-consumption display section.",
        "",
        "## Summary",
        "",
        f"- Urgent review board rows: {board['summary']['urgent_review_board_section_count']}",
        f"- Repair review board rows: {board['summary']['repair_review_board_section_count']}",
        f"- Watch review board rows: {board['summary']['watch_review_board_section_count']}",
        f"- Watch summary board rows: {board['summary']['watch_summary_board_section_count']}",
        f"- Shadow suppressed board rows: {board['summary']['shadow_suppressed_board_section_count']}",
        f"- Total board rows: {board['summary']['total_board_rows']}",
        "",
        "## Urgent Review Board Section",
        "",
    ]
    for row in board["urgent_review_board_section_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | class={row['delivery_discovery_class']} | section={row['board_section']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not board["urgent_review_board_section_rows"]:
        lines.append("- none")
    lines.extend(["", "## Repair Review Board Section", ""])
    for row in board["repair_review_board_section_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | class={row['delivery_discovery_class']} | section={row['board_section']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not board["repair_review_board_section_rows"]:
        lines.append("- none")
    lines.extend(["", "## Watch Review Board Section", ""])
    for row in board["watch_review_board_section_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | class={row['delivery_discovery_class']} | section={row['board_section']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not board["watch_review_board_section_rows"]:
        lines.append("- none")
    lines.extend(["", "## Watch Summary Board Section", ""])
    for row in board["watch_summary_board_section_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | class={row['delivery_discovery_class']} | section={row['board_section']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not board["watch_summary_board_section_rows"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Suppressed Board Section", ""])
    for row in board["shadow_suppressed_board_section_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | class={row['delivery_discovery_class']} | section={row['board_section']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not board["shadow_suppressed_board_section_rows"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, board: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(board), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 11 manual review board.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    board = build_manual_review_board(base_path, trade_date)
    payload: dict[str, Any] = {"board": board}
    if args.write:
        json_path, md_path = write_outputs(base_path, trade_date, board)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase11_manual_review_board.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
