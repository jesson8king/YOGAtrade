#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA Phase 5 push profile."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from tata_phase3_shadow_acceptance import SCHEMA_VERSION as PHASE3_ACCEPTANCE_SCHEMA_VERSION
from tata_phase4_review_acceptance import SCHEMA_VERSION as PHASE4_ACCEPTANCE_SCHEMA_VERSION
from tata_review_view import SCHEMA_VERSION as REVIEW_VIEW_SCHEMA_VERSION
from tata_runtime_view import SCHEMA_VERSION as RUNTIME_VIEW_SCHEMA_VERSION
from tata_runtime_view import SHADOW_WATERMARK


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase5_push_profile_v1"
FORBIDDEN_EXECUTION_TOKENS = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")
CORE_ACCELERATION_WATCH_CANDIDATE = "core_acceleration_watch_candidate"
RISK_PREFIX = "risk"
REPAIR_HINTS = ("repair", "realiz")
OPS_CONTEXT_REASONS = {
    "context",
    "data sync",
    "data health",
    "data health only",
    "data trace",
    "data/brief context only",
    "kpl context",
    "kpl data archive",
    "kpl data collection",
    "kpl data health",
    "kpl review",
    "runtime/data health",
    "state/position context",
}
WATCH_REASON_NAME_ALLOWLIST = {
    "关注股消息证据层",
    "关注股消息证据层(午间)",
}
BOUNDARY_NOTES = [
    "bucket names group rows by entry source; advisory_label is the binding classification for downstream consumers"
]
SHADOW_OPERATION_DECISION_ALLOWLIST = {
    "shadow_only_keep_observing",
    "continue_shadow_insufficient_live_samples",
}
WATCH_RUNTIME_LABEL = "watch_label_only"
WATCH_REVIEW_LABEL = "watch_review_summary_only"


class Phase5ProfileError(RuntimeError):
    """Raised when the Phase 5 push profile cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def normalize_registry_reason(value: str) -> str:
    return re.sub(r"[\s_\-]+", " ", value.strip().lower())


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase5ProfileError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise Phase5ProfileError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_phase5_push_profile_{trade_date}.json",
        output_dir / f"tata_phase5_push_profile_{trade_date}.md",
    )


def runtime_view_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_runtime_view_{trade_date}.json"


def review_view_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_review_view_{trade_date}.json"


def phase3_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase3_acceptance_{trade_date}.json"


def phase4_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase4_acceptance_{trade_date}.json"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase5ProfileError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase5ProfileError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    schema_version = str(payload.get("schema_version", ""))
    if schema_version != expected:
        raise Phase5ProfileError(
            f"{label} schema mismatch: expected={expected}, actual={schema_version or 'missing'}"
        )


def require_pass_acceptance(payload: dict[str, Any], label: str) -> None:
    overall_status = str(payload.get("overall_status", ""))
    if overall_status != "PASS":
        raise Phase5ProfileError(f"{label} must be PASS: actual={overall_status or 'missing'}")


def classify_core_state(state: str) -> str:
    lowered = state.lower()
    if lowered == "risk_confirmed":
        return "core_risk_confirmed_candidate"
    if lowered == "risk_warning":
        return "core_risk_warning_candidate"
    if lowered == "acceleration_watch":
        return CORE_ACCELERATION_WATCH_CANDIDATE
    if any(hint in lowered for hint in REPAIR_HINTS):
        return "core_repair_or_realization_candidate"
    raise Phase5ProfileError(f"unsupported core state for phase5 profile: current_state={state!r}")


def build_core_candidates(runtime_view: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    core_state = runtime_view.get("core_state")
    if not isinstance(core_state, dict):
        raise Phase5ProfileError("runtime core_state missing")
    rows = core_state.get("rows")
    if not isinstance(rows, list):
        raise Phase5ProfileError("runtime core_state.rows missing")
    seen_symbol_state: set[str] = set()
    risk_candidates: list[dict[str, Any]] = []
    repair_candidates: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise Phase5ProfileError("runtime core_state row must be object")
        ts_code = str(row.get("ts_code", "")).strip()
        current_state = str(row.get("current_state", "")).strip()
        if not ts_code or not current_state:
            raise Phase5ProfileError(f"runtime core row missing ts_code/current_state: row={row!r}")
        symbol_state_key = f"{ts_code}|{current_state}"
        if symbol_state_key in seen_symbol_state:
            raise Phase5ProfileError(f"duplicate same symbol+state in one profile: key={symbol_state_key}")
        seen_symbol_state.add(symbol_state_key)
        candidate = {
            "ts_code": ts_code,
            "semantic_state": current_state,
            "advisory_label": classify_core_state(current_state),
            "last_event": str(row.get("last_event", "")),
            "last_source": str(row.get("last_source", "")),
            "evidence_level": str(row.get("evidence_level", "")),
            "evidence_score": row.get("evidence_score"),
            "state_transition_key": str(row.get("state_transition_key", "")),
        }
        if candidate["advisory_label"] in {
            "core_risk_confirmed_candidate",
            "core_risk_warning_candidate",
            CORE_ACCELERATION_WATCH_CANDIDATE,
        }:
            risk_candidates.append(candidate)
        else:
            repair_candidates.append(candidate)
    return risk_candidates, repair_candidates


def build_watch_candidates(runtime_view: dict[str, Any], review_view: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    task_sections = runtime_view.get("task_sections")
    if not isinstance(task_sections, dict):
        raise Phase5ProfileError("runtime task_sections missing")
    watch_rows = task_sections.get("watch")
    if not isinstance(watch_rows, list):
        raise Phase5ProfileError("runtime task_sections.watch missing")
    latest_by_name: dict[str, dict[str, Any]] = {}
    filtered_ops_count = 0
    for row in watch_rows:
        if not isinstance(row, dict):
            raise Phase5ProfileError("watch row must be object")
        if str(row.get("status", "")) != "SUCCESS":
            continue
        name = str(row.get("name", "")).strip()
        registry_reason = str(row.get("registry_reason", "")).strip()
        normalized_reason = normalize_registry_reason(registry_reason)
        if not name:
            continue
        if normalized_reason in OPS_CONTEXT_REASONS and name not in WATCH_REASON_NAME_ALLOWLIST:
            filtered_ops_count += 1
            continue
        latest_by_name[name] = {
            "line_key": name,
            "name": name,
            "time": str(row.get("time", "")),
            "status": str(row.get("status", "")),
            "engine": str(row.get("engine", "")),
            "registry_reason": registry_reason,
            "normalized_registry_reason": normalized_reason,
            "advisory_label": WATCH_RUNTIME_LABEL,
            "source": "runtime_watch",
        }
    watch_candidates = sorted(latest_by_name.values(), key=lambda item: (str(item["time"]), str(item["name"])))
    watch_review = review_view.get("watch_review")
    if not isinstance(watch_review, dict):
        raise Phase5ProfileError("review watch_review missing")
    kpl_ledger = watch_review.get("kpl_execution_ledger")
    if isinstance(kpl_ledger, dict):
        watch_candidates.append(
            {
                "line_key": "kpl_execution_ledger",
                "name": "KPL execution ledger",
                "source": "review_watch",
                "advisory_label": WATCH_REVIEW_LABEL,
                "manual_decision_only": bool(kpl_ledger.get("manual_decision_only", False)),
                "promotion_gate_ready": bool(kpl_ledger.get("promotion_gate_ready", False)),
                "total_candidates": int(kpl_ledger.get("total_candidates", 0) or 0),
                "minute_lock_count": int(kpl_ledger.get("minute_lock_count", 0) or 0),
                "openable_pool_count": int(kpl_ledger.get("openable_pool_count", 0) or 0),
            }
        )
    return watch_candidates, filtered_ops_count


def build_shadow_candidates(runtime_view: dict[str, Any], review_view: dict[str, Any]) -> list[dict[str, Any]]:
    task_sections = runtime_view.get("task_sections")
    if not isinstance(task_sections, dict):
        raise Phase5ProfileError("runtime task_sections missing")
    shadow_rows = task_sections.get("shadow")
    if not isinstance(shadow_rows, list):
        raise Phase5ProfileError("runtime task_sections.shadow missing")
    latest_by_name: dict[str, dict[str, Any]] = {}
    for row in shadow_rows:
        if not isinstance(row, dict):
            raise Phase5ProfileError("shadow row must be object")
        name = str(row.get("name", "")).strip()
        watermark = str(row.get("shadow_watermark", "")).strip()
        if not name:
            continue
        if watermark != SHADOW_WATERMARK:
            raise Phase5ProfileError(f"shadow runtime row missing watermark: name={name}")
        latest_by_name[name] = {
            "line_key": name,
            "name": name,
            "time": str(row.get("time", "")),
            "status": str(row.get("status", "")),
            "registry_reason": str(row.get("registry_reason", "")),
            "source": "runtime_shadow",
            "shadow_watermark": watermark,
            "advisory_label": "shadow_observation_only",
        }
    shadow_candidates = sorted(latest_by_name.values(), key=lambda item: (str(item["time"]), str(item["name"])))
    shadow_review = review_view.get("shadow_review")
    if not isinstance(shadow_review, dict):
        raise Phase5ProfileError("review shadow_review missing")
    for name in sorted(shadow_review.keys()):
        row = shadow_review.get(name)
        if not isinstance(row, dict):
            raise Phase5ProfileError(f"review shadow row invalid: name={name}")
        watermark = str(row.get("shadow_watermark", "")).strip()
        if watermark != SHADOW_WATERMARK:
            raise Phase5ProfileError(f"review shadow row missing watermark: name={name}")
        operation_decision = str(row.get("operation_decision", ""))
        if operation_decision not in SHADOW_OPERATION_DECISION_ALLOWLIST:
            raise Phase5ProfileError(
                f"unsupported shadow operation_decision: name={name}, operation_decision={operation_decision!r}"
            )
        candidate = {
            "line_key": name,
            "name": name,
            "source": "review_shadow",
            "shadow_watermark": watermark,
            "operation_decision": operation_decision,
            "advisory_label": "shadow_observation_only",
        }
        if name == "catalyst_walk_forward":
            summary = row.get("summary")
            if isinstance(summary, dict):
                candidate["live_signal_count"] = int(summary.get("live_signal_count", 0) or 0)
                candidate["ready_count"] = int(summary.get("ready_count", 0) or 0)
                candidate["pending_count"] = int(summary.get("pending_count", 0) or 0)
        if name == "catalyst_t1t2_replay":
            selected_summary = row.get("selected_summary")
            if isinstance(selected_summary, dict):
                candidate["selected_rule_name"] = str(selected_summary.get("name", ""))
                candidate["ready_count"] = int(selected_summary.get("ready_count", 0) or 0)
                candidate["total_count"] = int(selected_summary.get("total_count", 0) or 0)
        shadow_candidates.append(candidate)
    return shadow_candidates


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


def build_push_profile(base_path: Path, trade_date: str) -> dict[str, Any]:
    runtime_view = require_existing_json(runtime_view_path(base_path, trade_date))
    review_view = require_existing_json(review_view_path(base_path, trade_date))
    phase3_acceptance = require_existing_json(phase3_acceptance_path(base_path, trade_date))
    phase4_acceptance = require_existing_json(phase4_acceptance_path(base_path, trade_date))

    require_schema(runtime_view, RUNTIME_VIEW_SCHEMA_VERSION, "runtime view")
    require_schema(review_view, REVIEW_VIEW_SCHEMA_VERSION, "review view")
    require_schema(phase3_acceptance, PHASE3_ACCEPTANCE_SCHEMA_VERSION, "phase3 acceptance")
    require_schema(phase4_acceptance, PHASE4_ACCEPTANCE_SCHEMA_VERSION, "phase4 acceptance")
    require_pass_acceptance(phase3_acceptance, "phase3 acceptance")
    require_pass_acceptance(phase4_acceptance, "phase4 acceptance")

    risk_candidates, repair_candidates = build_core_candidates(runtime_view)
    watch_candidates, filtered_ops_count = build_watch_candidates(runtime_view, review_view)
    shadow_candidates = build_shadow_candidates(runtime_view, review_view)

    profile = {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "notes": BOUNDARY_NOTES,
            "writes_allowed": [
                "track/tata_v1/tata_phase5_push_profile_YYYYMMDD.json",
                "track/tata_v1/tata_phase5_push_profile_YYYYMMDD.md",
            ],
        },
        "input_contract": {
            "runtime_view_path": relative_path(base_path, runtime_view_path(base_path, trade_date)),
            "review_view_path": relative_path(base_path, review_view_path(base_path, trade_date)),
            "phase3_acceptance_path": relative_path(base_path, phase3_acceptance_path(base_path, trade_date)),
            "phase4_acceptance_path": relative_path(base_path, phase4_acceptance_path(base_path, trade_date)),
        },
        "core_risk_upgrade_candidates": risk_candidates,
        "core_repair_or_realization_candidates": repair_candidates,
        "watch_label_only_candidates": watch_candidates,
        "shadow_suppressed_candidates": shadow_candidates,
        "summary": {
            "core_risk_upgrade_count": len(risk_candidates),
            "core_repair_or_realization_count": len(repair_candidates),
            "watch_label_only_count": sum(1 for row in watch_candidates if row["advisory_label"] == WATCH_RUNTIME_LABEL),
            "watch_review_summary_count": sum(
                1 for row in watch_candidates if row["advisory_label"] == WATCH_REVIEW_LABEL
            ),
            "total_watch_candidate_count": len(watch_candidates),
            "watch_ops_filtered_count": filtered_ops_count,
            "shadow_suppressed_count": len(shadow_candidates),
            "core_risk_confirmed_count": sum(
                1 for row in risk_candidates if row["advisory_label"] == "core_risk_confirmed_candidate"
            ),
            "core_risk_warning_count": sum(
                1 for row in risk_candidates if row["advisory_label"] == "core_risk_warning_candidate"
            ),
            "core_acceleration_watch_count": sum(
                1 for row in risk_candidates if row["advisory_label"] == CORE_ACCELERATION_WATCH_CANDIDATE
            ),
        },
    }
    forbidden_hits = collect_forbidden_hits(profile, "")
    if forbidden_hits:
        raise Phase5ProfileError(f"forbidden execution tokens found in phase5 profile: hits={forbidden_hits[:10]}")
    return profile


def render_markdown(profile: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# TATA Phase 5 Push Profile {profile['date']}",
        "",
        f"- Schema: `{profile['schema_version']}`",
        f"- Generated at: `{profile['generated_at']}`",
        "- Boundary: read-only advisory profile; no scheduler integration; no push dispatch; no state writes.",
        "- Note: bucket names are entry scopes; each row's `advisory_label` is the actual classification.",
        "",
        "## Summary",
        "",
        f"- Core risk upgrade candidates: {profile['summary']['core_risk_upgrade_count']}",
        f"- Core risk confirmed candidates: {profile['summary']['core_risk_confirmed_count']}",
        f"- Core risk warning candidates: {profile['summary']['core_risk_warning_count']}",
        f"- Core acceleration watch candidates: {profile['summary']['core_acceleration_watch_count']}",
        f"- Core repair or realization candidates: {profile['summary']['core_repair_or_realization_count']}",
        f"- Watch label only candidates: {profile['summary']['watch_label_only_count']}",
        f"- Watch review summary candidates: {profile['summary']['watch_review_summary_count']}",
        f"- Total watch candidates: {profile['summary']['total_watch_candidate_count']}",
        f"- Watch ops filtered count: {profile['summary']['watch_ops_filtered_count']}",
        f"- Shadow suppressed candidates: {profile['summary']['shadow_suppressed_count']}",
        "",
        "## Core Risk Upgrade Candidates",
        "",
    ]
    for row in profile["core_risk_upgrade_candidates"]:
        lines.append(
            f"- `{row['ts_code']}` | label={row['advisory_label']} | state={row['semantic_state']} | event={row['last_event']} | source={row['last_source']} | evidence={row['evidence_level']}:{row['evidence_score']}"
        )
    if not profile["core_risk_upgrade_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Core Repair Or Realization Candidates", ""])
    for row in profile["core_repair_or_realization_candidates"]:
        lines.append(
            f"- `{row['ts_code']}` | state={row['semantic_state']} | event={row['last_event']} | source={row['last_source']} | evidence={row['evidence_level']}:{row['evidence_score']}"
        )
    if not profile["core_repair_or_realization_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Watch Label Only Candidates", ""])
    for row in profile["watch_label_only_candidates"]:
        if row["source"] == "runtime_watch":
            lines.append(
                f"- {row['name']} | label={row['advisory_label']} | time={row['time']} | status={row['status']} | reason={row['registry_reason'] or 'n/a'}"
            )
        else:
            lines.append(
                f"- {row['name']} | label={row['advisory_label']} | manual_decision_only={row['manual_decision_only']} | promotion_gate_ready={row['promotion_gate_ready']} | total_candidates={row['total_candidates']}"
            )
    if not profile["watch_label_only_candidates"]:
        lines.append("- none")
    lines.extend(["", "## Shadow Suppressed Candidates", ""])
    for row in profile["shadow_suppressed_candidates"]:
        if row["source"] == "runtime_shadow":
            lines.append(
                f"- {row['name']} | label={row['advisory_label']} | time={row['time']} | status={row['status']} | watermark={row['shadow_watermark']}"
            )
        elif row["name"] == "catalyst_walk_forward":
            lines.append(
                f"- {row['name']} | label={row['advisory_label']} | decision={row['operation_decision']} | live_signal_count={row.get('live_signal_count', 0)} | ready_count={row.get('ready_count', 0)} | watermark={row['shadow_watermark']}"
            )
        else:
            lines.append(
                f"- {row['name']} | label={row['advisory_label']} | decision={row['operation_decision']} | selected_rule_name={row.get('selected_rule_name', '')} | ready_count={row.get('ready_count', 0)} | watermark={row['shadow_watermark']}"
            )
    if not profile["shadow_suppressed_candidates"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"


def write_outputs(base_path: Path, trade_date: str, profile: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(profile), encoding="utf-8")
    return json_path, md_path


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Build TATA Phase 5 push profile.")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    profile = build_push_profile(base_path, trade_date)
    payload: dict[str, Any] = {"profile": profile}
    if args.write:
        json_path, md_path = write_outputs(base_path, trade_date, profile)
        payload["json"] = str(json_path)
        payload["md"] = str(md_path)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase5_push_profile.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
