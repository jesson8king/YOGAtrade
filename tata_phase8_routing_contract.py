#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 8 routing contract."""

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
from tata_phase7_dispatcher_acceptance import SCHEMA_VERSION as PHASE7_ACCEPTANCE_SCHEMA_VERSION
from tata_phase7_dispatcher_contract import SCHEMA_VERSION as PHASE7_CONTRACT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase8_routing_contract_v1"
BOUNDARY_NOTES = [
    "routing contract is profile normalization only; consumers must route on dispatcher_lane plus advisory_label together",
    "routing_profile is the binding machine-consumption profile; dispatch_allowed and delivery_bound must remain false in phase8",
]
PROFILE_URGENT = "urgent_manual_review_profile"
PROFILE_REPAIR = "repair_manual_review_profile"
PROFILE_WATCH = "watch_manual_review_profile"
PROFILE_WATCH_SUMMARY = "watch_summary_profile"
PROFILE_SHADOW = "shadow_suppressed_profile"
PAIR_TO_PROFILE = {
    ("urgent_human_review_lane", "core_risk_confirmed_candidate"): PROFILE_URGENT,
    ("urgent_human_review_lane", "core_risk_warning_candidate"): PROFILE_URGENT,
    ("urgent_human_review_lane", CORE_ACCELERATION_WATCH_CANDIDATE): PROFILE_URGENT,
    ("repair_human_review_lane", "core_repair_or_realization_candidate"): PROFILE_REPAIR,
    ("watch_human_review_lane", "watch_label_only"): PROFILE_WATCH,
    ("watch_human_review_lane", "watch_review_summary_only"): PROFILE_WATCH_SUMMARY,
    ("shadow_suppressed_lane", "shadow_observation_only"): PROFILE_SHADOW,
}


class Phase8RoutingContractError(RuntimeError):
    """Raised when the Phase 8 routing contract cannot be built safely."""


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
        raise Phase8RoutingContractError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase8RoutingContractError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase8_routing_contract_{trade_date}.json",
        output_dir / f"tata_phase8_routing_contract_{trade_date}.md",
    )


def phase7_contract_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase7_dispatcher_contract_{trade_date}.json"


def phase7_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase7_dispatcher_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase8RoutingContractError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase8RoutingContractError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase8RoutingContractError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    if overall != ACCEPTANCE_PASS:
        raise Phase8RoutingContractError(f"{label} must be PASS: actual={overall or 'missing'}")


def build_row(row: dict[str, Any], source_dispatcher_contract_rel: str) -> dict[str, Any]:
    dispatcher_lane = str(row.get("dispatcher_lane", "")).strip()
    advisory_label = str(row.get("advisory_label", "")).strip()
    routing_profile = PAIR_TO_PROFILE.get((dispatcher_lane, advisory_label))
    if routing_profile is None:
        raise Phase8RoutingContractError(
            f"unsupported routing pair: dispatcher_lane={dispatcher_lane!r}, advisory_label={advisory_label!r}"
        )
    source_row_key = str(row.get("source_row_key", "")).strip()
    if not source_row_key:
        raise Phase8RoutingContractError(f"dispatcher row missing source_row_key: row={row!r}")
    return {
        "line_key": f"{routing_profile}:{source_row_key}",
        "source_bucket": str(row.get("source_bucket", "")).strip(),
        "dispatch_intent": str(row.get("dispatch_intent", "")).strip(),
        "advisory_label": advisory_label,
        "dispatcher_lane": dispatcher_lane,
        "routing_profile": routing_profile,
        "human_review_priority": str(row.get("human_review_priority", "")).strip(),
        "dispatch_allowed": False,
        "delivery_bound": False,
        "reason": str(row.get("reason", "")),
        "ts_code": str(row.get("ts_code", "")),
        "semantic_state": str(row.get("semantic_state", "")),
        "source_dispatcher_contract_path": source_dispatcher_contract_rel,
        "source_row_key": source_row_key,
    }


def build_rows(
    contract: dict[str, Any], source_dispatcher_contract_rel: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_source = contract.get("urgent_human_review_lane_candidates")
    repair_source = contract.get("repair_human_review_lane_candidates")
    watch_source = contract.get("watch_human_review_lane_candidates")
    shadow_source = contract.get("shadow_suppressed_lane_candidates")
    if not isinstance(urgent_source, list):
        raise Phase8RoutingContractError("urgent_human_review_lane_candidates missing")
    if not isinstance(repair_source, list):
        raise Phase8RoutingContractError("repair_human_review_lane_candidates missing")
    if not isinstance(watch_source, list):
        raise Phase8RoutingContractError("watch_human_review_lane_candidates missing")
    if not isinstance(shadow_source, list):
        raise Phase8RoutingContractError("shadow_suppressed_lane_candidates missing")

    urgent_rows: list[dict[str, Any]] = []
    repair_rows: list[dict[str, Any]] = []
    watch_rows: list[dict[str, Any]] = []
    watch_summary_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []

    for row in urgent_source:
        if not isinstance(row, dict):
            raise Phase8RoutingContractError("urgent row must be object")
        built = build_row(row, source_dispatcher_contract_rel)
        if built["routing_profile"] != PROFILE_URGENT:
            raise Phase8RoutingContractError(
                f"urgent source row mapped to unexpected profile: profile={built['routing_profile']}"
            )
        urgent_rows.append(built)

    for row in repair_source:
        if not isinstance(row, dict):
            raise Phase8RoutingContractError("repair row must be object")
        built = build_row(row, source_dispatcher_contract_rel)
        if built["routing_profile"] != PROFILE_REPAIR:
            raise Phase8RoutingContractError(
                f"repair source row mapped to unexpected profile: profile={built['routing_profile']}"
            )
        repair_rows.append(built)

    for row in watch_source:
        if not isinstance(row, dict):
            raise Phase8RoutingContractError("watch row must be object")
        built = build_row(row, source_dispatcher_contract_rel)
        profile = str(built["routing_profile"])
        if profile == PROFILE_WATCH:
            watch_rows.append(built)
            continue
        if profile == PROFILE_WATCH_SUMMARY:
            watch_summary_rows.append(built)
            continue
        raise Phase8RoutingContractError(
            f"watch source row mapped to unexpected profile: profile={profile}"
        )

    for row in shadow_source:
        if not isinstance(row, dict):
            raise Phase8RoutingContractError("shadow row must be object")
        built = build_row(row, source_dispatcher_contract_rel)
        if built["routing_profile"] != PROFILE_SHADOW:
            raise Phase8RoutingContractError(
                f"shadow source row mapped to unexpected profile: profile={built['routing_profile']}"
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


def build_routing_contract(base_path: Path, trade_date: str) -> dict[str, Any]:
    contract_path = phase7_contract_path(base_path, trade_date)
    acceptance_path = phase7_acceptance_path(base_path, trade_date)
    contract = require_existing_json(contract_path)
    acceptance = require_existing_json(acceptance_path)
    require_schema(contract, PHASE7_CONTRACT_SCHEMA_VERSION, "phase7 contract")
    require_schema(acceptance, PHASE7_ACCEPTANCE_SCHEMA_VERSION, "phase7 acceptance")
    require_pass_acceptance(acceptance, "phase7 acceptance")

    source_dispatcher_contract_rel = relative_path(base_path, contract_path)
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = build_rows(
        contract, source_dispatcher_contract_rel
    )

    routing_contract = {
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
                "track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.json",
                "track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "phase7_dispatcher_contract_path": source_dispatcher_contract_rel,
            "phase7_dispatcher_acceptance_path": relative_path(base_path, acceptance_path),
        },
        "urgent_manual_review_profile_candidates": urgent_rows,
        "repair_manual_review_profile_candidates": repair_rows,
        "watch_manual_review_profile_candidates": watch_rows,
        "watch_summary_profile_candidates": watch_summary_rows,
        "shadow_suppressed_profile_candidates": shadow_rows,
        "summary": {
            "urgent_manual_review_profile_count": len(urgent_rows),
            "repair_manual_review_profile_count": len(repair_rows),
            "watch_manual_review_profile_count": len(watch_rows),
            "watch_summary_profile_count": len(watch_summary_rows),
            "shadow_suppressed_profile_count": len(shadow_rows),
            "total_routing_rows": len(urgent_rows) + len(repair_rows) + len(watch_rows) + len(watch_summary_rows) + len(shadow_rows),
        },
    }
    forbidden_hits = collect_forbidden_hits(routing_contract, "")
    if forbidden_hits:
        raise Phase8RoutingContractError(
            f"forbidden execution tokens found in phase8 routing contract: hits={forbidden_hits[:10]}"
        )
    return routing_contract


def render_markdown(contract: dict[str, Any]) -> str:
    lines = [
        f"# TATA Phase 8 Routing Contract {contract['date']}",
        "",
        f"- Schema: `{contract['schema_version']}`",
        f"- Generated at: `{contract['generated_at']}`",
        "- Boundary: routing-profile contract only; no scheduler integration; no real push dispatch; no delivery binding.",
        "- Note: consumers must route on `(dispatcher_lane, advisory_label)` together; `routing_profile` is the binding machine-consumption profile.",
        "",
        "## Summary",
        "",
        f"- Urgent manual review profile candidates: {contract['summary']['urgent_manual_review_profile_count']}",
        f"- Repair manual review profile candidates: {contract['summary']['repair_manual_review_profile_count']}",
        f"- Watch manual review profile candidates: {contract['summary']['watch_manual_review_profile_count']}",
        f"- Watch summary profile candidates: {contract['summary']['watch_summary_profile_count']}",
        f"- Shadow suppressed profile candidates: {contract['summary']['shadow_suppressed_profile_count']}",
        f"- Total routing rows: {contract['summary']['total_routing_rows']}",
        "",
        "## Urgent Manual Review Profile",
        "",
    ]
    for row in contract["urgent_manual_review_profile_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | lane={row['dispatcher_lane']} | profile={row['routing_profile']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["urgent_manual_review_profile_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Repair Manual Review Profile", ""])
    for row in contract["repair_manual_review_profile_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | lane={row['dispatcher_lane']} | profile={row['routing_profile']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["repair_manual_review_profile_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Watch Manual Review Profile", ""])
    for row in contract["watch_manual_review_profile_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | lane={row['dispatcher_lane']} | profile={row['routing_profile']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["watch_manual_review_profile_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Watch Summary Profile", ""])
    for row in contract["watch_summary_profile_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | lane={row['dispatcher_lane']} | profile={row['routing_profile']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["watch_summary_profile_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Suppressed Profile", ""])
    for row in contract["shadow_suppressed_profile_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | lane={row['dispatcher_lane']} | profile={row['routing_profile']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["shadow_suppressed_profile_candidates"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, contract: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(contract), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 8 routing contract.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    contract = build_routing_contract(base_path, trade_date)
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
        raise SystemExit("usage: tata_phase8_routing_contract.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
