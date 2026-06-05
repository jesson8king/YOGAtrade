#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 7 dispatcher contract."""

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
from tata_phase6_dispatch_acceptance import ACCEPTANCE_FAIL
from tata_phase6_dispatch_acceptance import ACCEPTANCE_PASS
from tata_phase6_dispatch_acceptance import SCHEMA_VERSION as PHASE6_ACCEPTANCE_SCHEMA_VERSION
from tata_phase6_dispatch_intent import INTENT_SHADOW
from tata_phase6_dispatch_intent import INTENT_URGENT
from tata_phase6_dispatch_intent import INTENT_WATCH
from tata_phase6_dispatch_intent import SCHEMA_VERSION as PHASE6_INTENT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase7_dispatcher_contract_v1"
BOUNDARY_NOTES = [
    "dispatcher contract is routing normalization only; consumers must dispatch on dispatch_intent plus advisory_label together",
    "dispatcher_lane is the binding machine-consumption lane; dispatch_allowed and delivery_bound must remain false in phase7",
]
LANE_URGENT = "urgent_human_review_lane"
LANE_REPAIR = "repair_human_review_lane"
LANE_WATCH = "watch_human_review_lane"
LANE_SHADOW = "shadow_suppressed_lane"
PAIR_TO_LANE = {
    (INTENT_URGENT, "core_risk_confirmed_candidate"): LANE_URGENT,
    (INTENT_URGENT, "core_risk_warning_candidate"): LANE_URGENT,
    (INTENT_URGENT, CORE_ACCELERATION_WATCH_CANDIDATE): LANE_URGENT,
    (INTENT_WATCH, "core_repair_or_realization_candidate"): LANE_REPAIR,
    (INTENT_WATCH, "watch_label_only"): LANE_WATCH,
    (INTENT_WATCH, "watch_review_summary_only"): LANE_WATCH,
    (INTENT_SHADOW, "shadow_observation_only"): LANE_SHADOW,
}


class Phase7DispatcherContractError(RuntimeError):
    """Raised when the Phase 7 dispatcher contract cannot be built safely."""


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
        raise Phase7DispatcherContractError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase7DispatcherContractError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase7_dispatcher_contract_{trade_date}.json",
        output_dir / f"tata_phase7_dispatcher_contract_{trade_date}.md",
    )


def phase6_intent_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase6_dispatch_intent_{trade_date}.json"


def phase6_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase6_dispatch_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase7DispatcherContractError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase7DispatcherContractError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase7DispatcherContractError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    if overall != ACCEPTANCE_PASS:
        raise Phase7DispatcherContractError(f"{label} must be PASS: actual={overall or 'missing'}")


def build_row(
    row: dict[str, Any],
    source_dispatch_intent_rel: str,
) -> dict[str, Any]:
    dispatch_intent = str(row.get("dispatch_intent", "")).strip()
    advisory_label = str(row.get("advisory_label", "")).strip()
    lane = PAIR_TO_LANE.get((dispatch_intent, advisory_label))
    if lane is None:
        raise Phase7DispatcherContractError(
            f"unsupported dispatch pair: dispatch_intent={dispatch_intent!r}, advisory_label={advisory_label!r}"
        )
    source_row_key = str(row.get("source_row_key", "")).strip()
    if not source_row_key:
        raise Phase7DispatcherContractError(f"dispatch row missing source_row_key: row={row!r}")
    return {
        "line_key": f"{lane}:{source_row_key}",
        "source_bucket": str(row.get("source_bucket", "")).strip(),
        "dispatch_intent": dispatch_intent,
        "advisory_label": advisory_label,
        "dispatcher_lane": lane,
        "human_review_priority": str(row.get("human_review_priority", "")).strip(),
        "dispatch_allowed": False,
        "delivery_bound": False,
        "reason": str(row.get("reason", "")),
        "ts_code": str(row.get("ts_code", "")),
        "semantic_state": str(row.get("semantic_state", "")),
        "source_dispatch_intent_path": source_dispatch_intent_rel,
        "source_row_key": source_row_key,
    }


def build_rows(
    intent: dict[str, Any],
    source_dispatch_intent_rel: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_source = intent.get("urgent_review_only_candidates")
    watch_source = intent.get("watch_review_only_candidates")
    shadow_source = intent.get("shadow_suppressed_only_candidates")
    if not isinstance(urgent_source, list):
        raise Phase7DispatcherContractError("urgent_review_only_candidates missing")
    if not isinstance(watch_source, list):
        raise Phase7DispatcherContractError("watch_review_only_candidates missing")
    if not isinstance(shadow_source, list):
        raise Phase7DispatcherContractError("shadow_suppressed_only_candidates missing")

    urgent_rows: list[dict[str, Any]] = []
    repair_rows: list[dict[str, Any]] = []
    watch_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []

    for row in urgent_source:
        if not isinstance(row, dict):
            raise Phase7DispatcherContractError("urgent row must be object")
        built = build_row(row, source_dispatch_intent_rel)
        if built["dispatcher_lane"] != LANE_URGENT:
            raise Phase7DispatcherContractError(
                f"urgent source row mapped to unexpected lane: lane={built['dispatcher_lane']}"
            )
        urgent_rows.append(built)

    for row in watch_source:
        if not isinstance(row, dict):
            raise Phase7DispatcherContractError("watch row must be object")
        built = build_row(row, source_dispatch_intent_rel)
        lane = str(built["dispatcher_lane"])
        if lane == LANE_REPAIR:
            repair_rows.append(built)
            continue
        if lane == LANE_WATCH:
            watch_rows.append(built)
            continue
        raise Phase7DispatcherContractError(f"watch source row mapped to unexpected lane: lane={lane}")

    for row in shadow_source:
        if not isinstance(row, dict):
            raise Phase7DispatcherContractError("shadow row must be object")
        built = build_row(row, source_dispatch_intent_rel)
        if built["dispatcher_lane"] != LANE_SHADOW:
            raise Phase7DispatcherContractError(
                f"shadow source row mapped to unexpected lane: lane={built['dispatcher_lane']}"
            )
        shadow_rows.append(built)

    return urgent_rows, repair_rows, watch_rows, shadow_rows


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


def build_dispatcher_contract(base_path: Path, trade_date: str) -> dict[str, Any]:
    intent_path = phase6_intent_path(base_path, trade_date)
    acceptance_path = phase6_acceptance_path(base_path, trade_date)
    intent = require_existing_json(intent_path)
    acceptance = require_existing_json(acceptance_path)
    require_schema(intent, PHASE6_INTENT_SCHEMA_VERSION, "phase6 intent")
    require_schema(acceptance, PHASE6_ACCEPTANCE_SCHEMA_VERSION, "phase6 acceptance")
    require_pass_acceptance(acceptance, "phase6 acceptance")

    source_dispatch_intent_rel = relative_path(base_path, intent_path)
    urgent_rows, repair_rows, watch_rows, shadow_rows = build_rows(intent, source_dispatch_intent_rel)

    contract = {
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
                "track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.json",
                "track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "phase6_dispatch_intent_path": source_dispatch_intent_rel,
            "phase6_dispatch_acceptance_path": relative_path(base_path, acceptance_path),
        },
        "urgent_human_review_lane_candidates": urgent_rows,
        "repair_human_review_lane_candidates": repair_rows,
        "watch_human_review_lane_candidates": watch_rows,
        "shadow_suppressed_lane_candidates": shadow_rows,
        "summary": {
            "urgent_human_review_lane_count": len(urgent_rows),
            "repair_human_review_lane_count": len(repair_rows),
            "watch_human_review_lane_count": len(watch_rows),
            "shadow_suppressed_lane_count": len(shadow_rows),
            "total_dispatcher_rows": len(urgent_rows) + len(repair_rows) + len(watch_rows) + len(shadow_rows),
        },
    }
    forbidden_hits = collect_forbidden_hits(contract, "")
    if forbidden_hits:
        raise Phase7DispatcherContractError(
            f"forbidden execution tokens found in phase7 dispatcher contract: hits={forbidden_hits[:10]}"
        )
    return contract


def render_markdown(contract: dict[str, Any]) -> str:
    lines = [
        f"# TATA Phase 7 Dispatcher Contract {contract['date']}",
        "",
        f"- Schema: `{contract['schema_version']}`",
        f"- Generated at: `{contract['generated_at']}`",
        "- Boundary: dispatcher-facing routing contract only; no scheduler integration; no real push dispatch; no delivery binding.",
        "- Note: consumers must route on `(dispatch_intent, advisory_label)` together; `dispatcher_lane` is the binding machine-consumption lane.",
        "",
        "## Summary",
        "",
        f"- Urgent human review lane candidates: {contract['summary']['urgent_human_review_lane_count']}",
        f"- Repair human review lane candidates: {contract['summary']['repair_human_review_lane_count']}",
        f"- Watch human review lane candidates: {contract['summary']['watch_human_review_lane_count']}",
        f"- Shadow suppressed lane candidates: {contract['summary']['shadow_suppressed_lane_count']}",
        f"- Total dispatcher rows: {contract['summary']['total_dispatcher_rows']}",
        "",
        "## Urgent Human Review Lane",
        "",
    ]
    for row in contract["urgent_human_review_lane_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | lane={row['dispatcher_lane']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["urgent_human_review_lane_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Repair Human Review Lane", ""])
    for row in contract["repair_human_review_lane_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | lane={row['dispatcher_lane']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["repair_human_review_lane_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Watch Human Review Lane", ""])
    for row in contract["watch_human_review_lane_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | lane={row['dispatcher_lane']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["watch_human_review_lane_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Suppressed Lane", ""])
    for row in contract["shadow_suppressed_lane_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | lane={row['dispatcher_lane']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["shadow_suppressed_lane_candidates"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, contract: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(contract), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 7 dispatcher contract.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    contract = build_dispatcher_contract(base_path, trade_date)
    payload: dict[str, Any] = {"contract": contract}
    if args.write:
        json_path, md_path = write_outputs(base_path, trade_date, contract)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase7_dispatcher_contract.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
