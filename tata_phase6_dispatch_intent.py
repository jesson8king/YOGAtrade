#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 6 dispatch intent."""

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
from tata_phase5_push_profile import SCHEMA_VERSION as PHASE5_PROFILE_SCHEMA_VERSION
from tata_phase5_push_profile_acceptance import ACCEPTANCE_PASS
from tata_phase5_push_profile_acceptance import SCHEMA_VERSION as PHASE5_ACCEPTANCE_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase6_dispatch_intent_v1"
BOUNDARY_NOTES = [
    "dispatch intent is routing classification only; dispatch_allowed and delivery_bound must remain false in phase6"
]
INTENT_URGENT = "urgent_review_only"
INTENT_WATCH = "watch_review_only"
INTENT_SHADOW = "shadow_suppressed_only"


class Phase6DispatchIntentError(RuntimeError):
    """Raised when the Phase 6 dispatch intent cannot be built safely."""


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
        raise Phase6DispatchIntentError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase6DispatchIntentError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase6_dispatch_intent_{trade_date}.json",
        output_dir / f"tata_phase6_dispatch_intent_{trade_date}.md",
    )


def phase5_profile_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase5_push_profile_{trade_date}.json"


def phase5_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase5_push_profile_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase6DispatchIntentError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase6DispatchIntentError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase6DispatchIntentError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    if overall != ACCEPTANCE_PASS:
        raise Phase6DispatchIntentError(f"{label} must be PASS: actual={overall or 'missing'}")


def source_row_key_for_core(row: dict[str, Any]) -> str:
    state_transition_key = str(row.get("state_transition_key", "")).strip()
    if state_transition_key:
        return f"core:{state_transition_key}"
    ts_code = str(row.get("ts_code", "")).strip()
    semantic_state = str(row.get("semantic_state", "")).strip()
    if not ts_code or not semantic_state:
        raise Phase6DispatchIntentError(f"core row missing key fields: row={row!r}")
    return f"core:{ts_code}|{semantic_state}"


def source_row_key_for_line(row: dict[str, Any], source_bucket: str) -> str:
    line_key = str(row.get("line_key", "")).strip()
    if not line_key:
        raise Phase6DispatchIntentError(f"{source_bucket} row missing line_key: row={row!r}")
    return f"{source_bucket}:{line_key}"


def build_core_rows(profile: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    core_rows = profile.get("core_risk_upgrade_candidates")
    repair_rows = profile.get("core_repair_or_realization_candidates")
    if not isinstance(core_rows, list):
        raise Phase6DispatchIntentError("core_risk_upgrade_candidates missing")
    if not isinstance(repair_rows, list):
        raise Phase6DispatchIntentError("core_repair_or_realization_candidates missing")
    urgent_rows: list[dict[str, Any]] = []
    watch_rows: list[dict[str, Any]] = []
    for row in core_rows:
        if not isinstance(row, dict):
            raise Phase6DispatchIntentError("core row must be object")
        advisory_label = str(row.get("advisory_label", "")).strip()
        if advisory_label == "core_risk_confirmed_candidate":
            priority = "high"
        elif advisory_label in {"core_risk_warning_candidate", CORE_ACCELERATION_WATCH_CANDIDATE}:
            priority = "medium"
        else:
            raise Phase6DispatchIntentError(f"unsupported core advisory_label: {advisory_label!r}")
        urgent_rows.append(
            {
                "line_key": source_row_key_for_core(row),
                "source_bucket": "core",
                "advisory_label": advisory_label,
                "dispatch_intent": INTENT_URGENT,
                "human_review_priority": priority,
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": str(row.get("last_event", "")),
                "ts_code": str(row.get("ts_code", "")),
                "semantic_state": str(row.get("semantic_state", "")),
                "source_profile_path": "",
                "source_row_key": source_row_key_for_core(row),
            }
        )
    for row in repair_rows:
        if not isinstance(row, dict):
            raise Phase6DispatchIntentError("repair row must be object")
        advisory_label = str(row.get("advisory_label", "")).strip()
        if advisory_label != "core_repair_or_realization_candidate":
            raise Phase6DispatchIntentError(f"unsupported repair advisory_label: {advisory_label!r}")
        watch_rows.append(
            {
                "line_key": source_row_key_for_core(row),
                "source_bucket": "core",
                "advisory_label": advisory_label,
                "dispatch_intent": INTENT_WATCH,
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": str(row.get("last_event", "")),
                "ts_code": str(row.get("ts_code", "")),
                "semantic_state": str(row.get("semantic_state", "")),
                "source_profile_path": "",
                "source_row_key": source_row_key_for_core(row),
            }
        )
    return urgent_rows, watch_rows


def build_watch_rows(profile: dict[str, Any]) -> list[dict[str, Any]]:
    watch_rows = profile.get("watch_label_only_candidates")
    if not isinstance(watch_rows, list):
        raise Phase6DispatchIntentError("watch_label_only_candidates missing")
    intent_rows: list[dict[str, Any]] = []
    for row in watch_rows:
        if not isinstance(row, dict):
            raise Phase6DispatchIntentError("watch row must be object")
        advisory_label = str(row.get("advisory_label", "")).strip()
        if advisory_label not in {"watch_label_only", "watch_review_summary_only"}:
            raise Phase6DispatchIntentError(f"unsupported watch advisory_label: {advisory_label!r}")
        priority = "medium" if advisory_label == "watch_label_only" else "low"
        intent_rows.append(
            {
                "line_key": source_row_key_for_line(row, "watch"),
                "source_bucket": "watch",
                "advisory_label": advisory_label,
                "dispatch_intent": INTENT_WATCH,
                "human_review_priority": priority,
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": str(row.get("registry_reason", "")) or str(row.get("name", "")),
                "ts_code": str(row.get("ts_code", "")),
                "semantic_state": str(row.get("semantic_state", "")),
                "source_profile_path": "",
                "source_row_key": source_row_key_for_line(row, "watch"),
            }
        )
    return intent_rows


def build_shadow_rows(profile: dict[str, Any]) -> list[dict[str, Any]]:
    shadow_rows = profile.get("shadow_suppressed_candidates")
    if not isinstance(shadow_rows, list):
        raise Phase6DispatchIntentError("shadow_suppressed_candidates missing")
    intent_rows: list[dict[str, Any]] = []
    for row in shadow_rows:
        if not isinstance(row, dict):
            raise Phase6DispatchIntentError("shadow row must be object")
        advisory_label = str(row.get("advisory_label", "")).strip()
        if advisory_label != "shadow_observation_only":
            raise Phase6DispatchIntentError(f"unsupported shadow advisory_label: {advisory_label!r}")
        intent_rows.append(
            {
                "line_key": source_row_key_for_line(row, "shadow"),
                "source_bucket": "shadow",
                "advisory_label": advisory_label,
                "dispatch_intent": INTENT_SHADOW,
                "human_review_priority": "suppressed",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": str(row.get("registry_reason", "")) or str(row.get("operation_decision", "")) or str(row.get("name", "")),
                "ts_code": str(row.get("ts_code", "")),
                "semantic_state": str(row.get("semantic_state", "")),
                "source_profile_path": "",
                "source_row_key": source_row_key_for_line(row, "shadow"),
            }
        )
    return intent_rows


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


def build_dispatch_intent(base_path: Path, trade_date: str) -> dict[str, Any]:
    profile_path = phase5_profile_path(base_path, trade_date)
    acceptance_path = phase5_acceptance_path(base_path, trade_date)
    profile = require_existing_json(profile_path)
    acceptance = require_existing_json(acceptance_path)
    require_schema(profile, PHASE5_PROFILE_SCHEMA_VERSION, "phase5 profile")
    require_schema(acceptance, PHASE5_ACCEPTANCE_SCHEMA_VERSION, "phase5 acceptance")
    require_pass_acceptance(acceptance, "phase5 acceptance")

    urgent_rows, watch_rows_from_core = build_core_rows(profile)
    watch_rows = watch_rows_from_core + build_watch_rows(profile)
    shadow_rows = build_shadow_rows(profile)

    source_profile_rel = relative_path(base_path, profile_path)
    for bucket in (urgent_rows, watch_rows, shadow_rows):
        for row in bucket:
            row["source_profile_path"] = source_profile_rel

    intent = {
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
                "track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.json",
                "track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "phase5_profile_path": source_profile_rel,
            "phase5_acceptance_path": relative_path(base_path, acceptance_path),
        },
        "urgent_review_only_candidates": urgent_rows,
        "watch_review_only_candidates": watch_rows,
        "shadow_suppressed_only_candidates": shadow_rows,
        "summary": {
            "urgent_review_only_count": len(urgent_rows),
            "watch_review_only_count": len(watch_rows),
            "shadow_suppressed_only_count": len(shadow_rows),
            "total_dispatch_rows": len(urgent_rows) + len(watch_rows) + len(shadow_rows),
        },
    }
    forbidden_hits = collect_forbidden_hits(intent, "")
    if forbidden_hits:
        raise Phase6DispatchIntentError(f"forbidden execution tokens found in phase6 intent: hits={forbidden_hits[:10]}")
    return intent


def render_markdown(intent: dict[str, Any]) -> str:
    lines = [
        f"# TATA Phase 6 Dispatch Intent {intent['date']}",
        "",
        f"- Schema: `{intent['schema_version']}`",
        f"- Generated at: `{intent['generated_at']}`",
        "- Boundary: routing-intent only; no scheduler integration; no real push dispatch; no delivery binding.",
        "- Note: dispatch intent is classification only; every row keeps `dispatch_allowed=false` and `delivery_bound=false` in Phase 6.",
        "",
        "## Summary",
        "",
        f"- Urgent review only candidates: {intent['summary']['urgent_review_only_count']}",
        f"- Watch review only candidates: {intent['summary']['watch_review_only_count']}",
        f"- Shadow suppressed only candidates: {intent['summary']['shadow_suppressed_only_count']}",
        f"- Total dispatch rows: {intent['summary']['total_dispatch_rows']}",
        "",
        "## Urgent Review Only Candidates",
        "",
    ]
    for row in intent["urgent_review_only_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not intent["urgent_review_only_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Watch Review Only Candidates", ""])
    for row in intent["watch_review_only_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not intent["watch_review_only_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Suppressed Only Candidates", ""])
    for row in intent["shadow_suppressed_only_candidates"]:
        lines.append(
            f"- {row['line_key']} | label={row['advisory_label']} | intent={row['dispatch_intent']} | priority={row['human_review_priority']} | reason={row['reason']}"
        )
    if not intent["shadow_suppressed_only_candidates"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, intent: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(intent, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(intent), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 6 dispatch intent.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    intent = build_dispatch_intent(base_path, trade_date)
    payload: dict[str, Any] = {"intent": intent}
    if args.write:
        json_path, md_path = write_outputs(base_path, trade_date, intent)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase6_dispatch_intent.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
