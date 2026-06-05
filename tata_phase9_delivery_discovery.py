#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 9 delivery-discovery contract."""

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
from tata_phase8_routing_acceptance import ACCEPTANCE_PASS
from tata_phase8_routing_acceptance import SCHEMA_VERSION as PHASE8_ACCEPTANCE_SCHEMA_VERSION
from tata_phase8_routing_contract import PROFILE_REPAIR
from tata_phase8_routing_contract import PROFILE_SHADOW
from tata_phase8_routing_contract import PROFILE_URGENT
from tata_phase8_routing_contract import PROFILE_WATCH
from tata_phase8_routing_contract import PROFILE_WATCH_SUMMARY
from tata_phase8_routing_contract import SCHEMA_VERSION as PHASE8_CONTRACT_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase9_delivery_discovery_v1"
BOUNDARY_NOTES = [
    "delivery discovery contract is classification only; consumers must classify on routing_profile plus advisory_label together",
    "delivery_discovery_class is the binding machine-consumption class; dispatch_allowed and delivery_bound must remain false in phase9",
]
CLASS_URGENT = "urgent_human_delivery_candidate"
CLASS_REPAIR = "repair_human_delivery_candidate"
CLASS_WATCH = "watch_review_discovery_only"
CLASS_WATCH_SUMMARY = "watch_summary_archive_only"
CLASS_SHADOW = "shadow_discovery_suppressed"
PAIR_TO_DISCOVERY_CLASS = {
    (PROFILE_URGENT, "core_risk_confirmed_candidate"): CLASS_URGENT,
    (PROFILE_URGENT, "core_risk_warning_candidate"): CLASS_URGENT,
    (PROFILE_URGENT, CORE_ACCELERATION_WATCH_CANDIDATE): CLASS_URGENT,
    (PROFILE_REPAIR, "core_repair_or_realization_candidate"): CLASS_REPAIR,
    (PROFILE_WATCH, "watch_label_only"): CLASS_WATCH,
    (PROFILE_WATCH_SUMMARY, "watch_review_summary_only"): CLASS_WATCH_SUMMARY,
    (PROFILE_SHADOW, "shadow_observation_only"): CLASS_SHADOW,
}


class Phase9DeliveryDiscoveryError(RuntimeError):
    """Raised when the Phase 9 delivery-discovery contract cannot be built safely."""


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
        raise Phase9DeliveryDiscoveryError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase9DeliveryDiscoveryError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase9_delivery_discovery_{trade_date}.json",
        output_dir / f"tata_phase9_delivery_discovery_{trade_date}.md",
    )


def phase8_contract_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase8_routing_contract_{trade_date}.json"


def phase8_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase8_routing_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase9DeliveryDiscoveryError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase9DeliveryDiscoveryError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase9DeliveryDiscoveryError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    if overall != ACCEPTANCE_PASS:
        raise Phase9DeliveryDiscoveryError(f"{label} must be PASS: actual={overall or 'missing'}")


def build_row(row: dict[str, Any], source_routing_contract_rel: str) -> dict[str, Any]:
    routing_profile = str(row.get("routing_profile", "")).strip()
    advisory_label = str(row.get("advisory_label", "")).strip()
    delivery_discovery_class = PAIR_TO_DISCOVERY_CLASS.get((routing_profile, advisory_label))
    if delivery_discovery_class is None:
        raise Phase9DeliveryDiscoveryError(
            f"unsupported delivery discovery pair: routing_profile={routing_profile!r}, advisory_label={advisory_label!r}"
        )
    source_row_key = str(row.get("source_row_key", "")).strip()
    if not source_row_key:
        raise Phase9DeliveryDiscoveryError(f"routing row missing source_row_key: row={row!r}")
    return {
        "line_key": f"{delivery_discovery_class}:{source_row_key}",
        "source_bucket": str(row.get("source_bucket", "")).strip(),
        "dispatch_intent": str(row.get("dispatch_intent", "")).strip(),
        "advisory_label": advisory_label,
        "dispatcher_lane": str(row.get("dispatcher_lane", "")).strip(),
        "routing_profile": routing_profile,
        "delivery_discovery_class": delivery_discovery_class,
        "human_review_priority": str(row.get("human_review_priority", "")).strip(),
        "dispatch_allowed": False,
        "delivery_bound": False,
        "reason": str(row.get("reason", "")),
        "ts_code": str(row.get("ts_code", "")),
        "semantic_state": str(row.get("semantic_state", "")),
        "source_routing_contract_path": source_routing_contract_rel,
        "source_row_key": source_row_key,
    }


def build_rows(
    contract: dict[str, Any], source_routing_contract_rel: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    urgent_source = contract.get("urgent_manual_review_profile_candidates")
    repair_source = contract.get("repair_manual_review_profile_candidates")
    watch_source = contract.get("watch_manual_review_profile_candidates")
    watch_summary_source = contract.get("watch_summary_profile_candidates")
    shadow_source = contract.get("shadow_suppressed_profile_candidates")
    if not isinstance(urgent_source, list):
        raise Phase9DeliveryDiscoveryError("urgent_manual_review_profile_candidates missing")
    if not isinstance(repair_source, list):
        raise Phase9DeliveryDiscoveryError("repair_manual_review_profile_candidates missing")
    if not isinstance(watch_source, list):
        raise Phase9DeliveryDiscoveryError("watch_manual_review_profile_candidates missing")
    if not isinstance(watch_summary_source, list):
        raise Phase9DeliveryDiscoveryError("watch_summary_profile_candidates missing")
    if not isinstance(shadow_source, list):
        raise Phase9DeliveryDiscoveryError("shadow_suppressed_profile_candidates missing")

    urgent_rows: list[dict[str, Any]] = []
    repair_rows: list[dict[str, Any]] = []
    watch_rows: list[dict[str, Any]] = []
    watch_summary_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []

    for row in urgent_source:
        if not isinstance(row, dict):
            raise Phase9DeliveryDiscoveryError("urgent row must be object")
        built = build_row(row, source_routing_contract_rel)
        if built["delivery_discovery_class"] != CLASS_URGENT:
            raise Phase9DeliveryDiscoveryError(
                f"urgent source row mapped to unexpected class: class={built['delivery_discovery_class']}"
            )
        urgent_rows.append(built)

    for row in repair_source:
        if not isinstance(row, dict):
            raise Phase9DeliveryDiscoveryError("repair row must be object")
        built = build_row(row, source_routing_contract_rel)
        if built["delivery_discovery_class"] != CLASS_REPAIR:
            raise Phase9DeliveryDiscoveryError(
                f"repair source row mapped to unexpected class: class={built['delivery_discovery_class']}"
            )
        repair_rows.append(built)

    for row in watch_source:
        if not isinstance(row, dict):
            raise Phase9DeliveryDiscoveryError("watch row must be object")
        built = build_row(row, source_routing_contract_rel)
        if built["delivery_discovery_class"] != CLASS_WATCH:
            raise Phase9DeliveryDiscoveryError(
                f"watch source row mapped to unexpected class: class={built['delivery_discovery_class']}"
            )
        watch_rows.append(built)

    for row in watch_summary_source:
        if not isinstance(row, dict):
            raise Phase9DeliveryDiscoveryError("watch summary row must be object")
        built = build_row(row, source_routing_contract_rel)
        if built["delivery_discovery_class"] != CLASS_WATCH_SUMMARY:
            raise Phase9DeliveryDiscoveryError(
                f"watch summary row mapped to unexpected class: class={built['delivery_discovery_class']}"
            )
        watch_summary_rows.append(built)

    for row in shadow_source:
        if not isinstance(row, dict):
            raise Phase9DeliveryDiscoveryError("shadow row must be object")
        built = build_row(row, source_routing_contract_rel)
        if built["delivery_discovery_class"] != CLASS_SHADOW:
            raise Phase9DeliveryDiscoveryError(
                f"shadow source row mapped to unexpected class: class={built['delivery_discovery_class']}"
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


def build_delivery_discovery_contract(base_path: Path, trade_date: str) -> dict[str, Any]:
    contract_path = phase8_contract_path(base_path, trade_date)
    acceptance_path = phase8_acceptance_path(base_path, trade_date)
    contract = require_existing_json(contract_path)
    acceptance = require_existing_json(acceptance_path)
    require_schema(contract, PHASE8_CONTRACT_SCHEMA_VERSION, "phase8 contract")
    require_schema(acceptance, PHASE8_ACCEPTANCE_SCHEMA_VERSION, "phase8 acceptance")
    require_pass_acceptance(acceptance, "phase8 acceptance")

    source_routing_contract_rel = relative_path(base_path, contract_path)
    urgent_rows, repair_rows, watch_rows, watch_summary_rows, shadow_rows = build_rows(
        contract, source_routing_contract_rel
    )

    discovery_contract = {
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
                "track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.json",
                "track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "phase8_routing_contract_path": source_routing_contract_rel,
            "phase8_routing_acceptance_path": relative_path(base_path, acceptance_path),
        },
        "urgent_human_delivery_candidate_rows": urgent_rows,
        "repair_human_delivery_candidate_rows": repair_rows,
        "watch_review_discovery_only_rows": watch_rows,
        "watch_summary_archive_only_rows": watch_summary_rows,
        "shadow_discovery_suppressed_rows": shadow_rows,
        "summary": {
            "urgent_human_delivery_candidate_count": len(urgent_rows),
            "repair_human_delivery_candidate_count": len(repair_rows),
            "watch_review_discovery_only_count": len(watch_rows),
            "watch_summary_archive_only_count": len(watch_summary_rows),
            "shadow_discovery_suppressed_count": len(shadow_rows),
            "total_discovery_rows": len(urgent_rows)
            + len(repair_rows)
            + len(watch_rows)
            + len(watch_summary_rows)
            + len(shadow_rows),
        },
    }
    forbidden_hits = collect_forbidden_hits(discovery_contract, "")
    if forbidden_hits:
        raise Phase9DeliveryDiscoveryError(
            f"forbidden execution tokens found in phase9 delivery discovery contract: hits={forbidden_hits[:10]}"
        )
    return discovery_contract


def render_markdown(contract: dict[str, Any]) -> str:
    lines = [
        f"# TATA Phase 9 Delivery Discovery {contract['date']}",
        "",
        f"- Schema: `{contract['schema_version']}`",
        f"- Generated at: `{contract['generated_at']}`",
        "- Boundary: delivery-discovery classification only; no scheduler integration; no real push dispatch; no delivery binding.",
        "- Note: consumers must classify on `(routing_profile, advisory_label)` together; `delivery_discovery_class` is the binding machine-consumption class.",
        "",
        "## Summary",
        "",
        f"- Urgent human delivery candidates: {contract['summary']['urgent_human_delivery_candidate_count']}",
        f"- Repair human delivery candidates: {contract['summary']['repair_human_delivery_candidate_count']}",
        f"- Watch review discovery only rows: {contract['summary']['watch_review_discovery_only_count']}",
        f"- Watch summary archive only rows: {contract['summary']['watch_summary_archive_only_count']}",
        f"- Shadow discovery suppressed rows: {contract['summary']['shadow_discovery_suppressed_count']}",
        f"- Total discovery rows: {contract['summary']['total_discovery_rows']}",
        "",
        "## Urgent Human Delivery Candidate",
        "",
    ]
    for row in contract["urgent_human_delivery_candidate_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | profile={row['routing_profile']} | class={row['delivery_discovery_class']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["urgent_human_delivery_candidate_rows"]:
        lines.append("- none")
    lines.extend(["", "## Repair Human Delivery Candidate", ""])
    for row in contract["repair_human_delivery_candidate_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | profile={row['routing_profile']} | class={row['delivery_discovery_class']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["repair_human_delivery_candidate_rows"]:
        lines.append("- none")
    lines.extend(["", "## Watch Review Discovery Only", ""])
    for row in contract["watch_review_discovery_only_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | profile={row['routing_profile']} | class={row['delivery_discovery_class']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["watch_review_discovery_only_rows"]:
        lines.append("- none")
    lines.extend(["", "## Watch Summary Archive Only", ""])
    for row in contract["watch_summary_archive_only_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | profile={row['routing_profile']} | class={row['delivery_discovery_class']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["watch_summary_archive_only_rows"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Discovery Suppressed", ""])
    for row in contract["shadow_discovery_suppressed_rows"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | profile={row['routing_profile']} | class={row['delivery_discovery_class']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not contract["shadow_discovery_suppressed_rows"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, contract: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(contract), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 9 delivery discovery contract.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    contract = build_delivery_discovery_contract(base_path, trade_date)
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
        raise SystemExit("usage: tata_phase9_delivery_discovery.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
