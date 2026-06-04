#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA V1 runtime view.

This module is a filter membrane over existing YOGA artifacts. It never
schedules tasks, sends pushes, writes alert state, or emits execution actions.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Literal, Sequence, TypedDict

from yoga_alert_state import PUSHABLE_FIRST_ENTRY
from yoga_alert_state import STATE_PRIORITY


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_runtime_view_v1"
REGISTRY_RELATIVE_PATH = Path("docs") / "tata_v1_scope_registry_20260529.md"

ScopeCategory = Literal["core", "watch", "shadow", "excluded"]

SECTION_TO_CATEGORY: dict[str, ScopeCategory] = {
    "## Core Tasks": "core",
    "## Watch Tasks": "watch",
    "## Shadow Tasks": "shadow",
    "## Excluded Tasks": "excluded",
}
MAIN_CATEGORIES: tuple[ScopeCategory, ScopeCategory, ScopeCategory] = ("core", "watch", "shadow")
METHOD_PREFIXES: tuple[str, str, str] = ("intel.", "select.", "trade.")
SHADOW_WATERMARK = "SHADOW_ONLY_NOT_TATA_MAIN"
CATALYST_GATE_NOTE = "validation gate only; not a catalyst signal"
OBSERVATION_NOTE = "KPL/position/catalyst observations do not upgrade Gemini alert-state directly"
EQUAL_PRIORITY_TRANSITION_KIND = "upgrade_blocked_by_equal_priority"


class RegistryRow(TypedDict):
    category: ScopeCategory
    time: str
    name: str
    method: str
    normalized_method: str
    reason: str


class SchedulerRow(TypedDict):
    time: str
    name: str
    engine: str
    method: str
    normalized_method: str


class SourceSpec(TypedDict):
    name: str
    patterns: list[str]
    required: bool


SOURCE_SPECS: list[SourceSpec] = [
    {
        "name": "opening_scenario_reports",
        "patterns": ["track/opening_scenario/opening_scenario_{date}_*.json"],
        "required": False,
    },
    {
        "name": "strong_alert_state",
        "patterns": ["track/alert_state/strong_alert_state_{date}.json"],
        "required": False,
    },
    {
        "name": "unmapped_alert_state_audit",
        "patterns": ["track/intraday_urgent/unmapped_alert_state_events_{date}.jsonl"],
        "required": False,
    },
    {
        "name": "intraday_urgent_outputs",
        "patterns": ["track/intraday_urgent/urgent_{date}_*.jsonl"],
        "required": False,
    },
    {
        "name": "intraday_watch_outputs",
        "patterns": ["factor_backtest/reports/intraday_watch/intraday_watch_{date}_*.jsonl"],
        "required": False,
    },
    {
        "name": "kpl_observation_artifacts",
        "patterns": [
            "track/kpl_observation_acceptance_{date}*.json",
            "track/kpl_lock_king_live_guard_{date}_*.json",
            "track/kaipanla/lock_king_execution_ledger_latest.json",
        ],
        "required": False,
    },
    {
        "name": "catalyst_shadow_artifacts",
        "patterns": [
            "track/catalyst_hunter_{date}.json",
            "track/catalyst_hunter_shadow_{date}.json",
            "track/catalyst_walk_forward_latest.json",
            "track/catalyst_t1t2_replay_latest.json",
        ],
        "required": False,
    },
]


class RuntimeViewError(RuntimeError):
    """Raised when the runtime view cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def normalize_method(method: str) -> str:
    value = method.strip()
    for prefix in METHOD_PREFIXES:
        if value.startswith(prefix):
            return value[len(prefix):]
    return value


def method_candidates(engine: str, method: str) -> set[str]:
    normalized = normalize_method(method)
    return {method, normalized, f"{engine}.{normalized}"}


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeViewError(f"failed to read file: path={path}") from exc


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeViewError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise RuntimeViewError(f"failed to read json: path={path}") from exc


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeViewError(f"failed to read jsonl: path={path}") from exc
    for index, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeViewError(f"invalid jsonl: path={path}, line={index}, error={exc.msg}") from exc
        if not isinstance(payload, dict):
            raise RuntimeViewError(f"jsonl row must be object: path={path}, line={index}")
        rows.append(payload)
    return rows


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def split_markdown_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def method_from_markdown_cell(cell: str) -> str:
    match = re.search(r"`([^`]+)`", cell)
    if match is None:
        return cell.strip()
    return match.group(1).strip()


def parse_scope_registry(registry_path: Path) -> list[RegistryRow]:
    text = read_text(registry_path)
    rows: list[RegistryRow] = []
    current_category: ScopeCategory | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped in SECTION_TO_CATEGORY:
            current_category = SECTION_TO_CATEGORY[stripped]
            continue
        if current_category is None or not stripped.startswith("|"):
            continue
        cells = split_markdown_row(stripped)
        if len(cells) < 3 or cells[0] == "Time" or set(cells[0]) <= {"-"}:
            continue
        method = method_from_markdown_cell(cells[2])
        reason = cells[3] if len(cells) > 3 else ""
        rows.append(
            {
                "category": current_category,
                "time": cells[0],
                "name": cells[1],
                "method": method,
                "normalized_method": normalize_method(method),
                "reason": reason,
            }
        )
    if not rows:
        raise RuntimeViewError(f"TATA scope registry has no task rows: path={registry_path}")
    return rows


def load_scheduler_definitions(scheduler_path: Path) -> list[SchedulerRow]:
    text = read_text(scheduler_path)
    try:
        tree = ast.parse(text, filename=str(scheduler_path))
    except SyntaxError as exc:
        raise RuntimeViewError(f"invalid scheduler syntax: path={scheduler_path}, line={exc.lineno}") from exc
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "SCHEDULE" for target in node.targets):
            continue
        try:
            raw_rows = ast.literal_eval(node.value)
        except (SyntaxError, ValueError) as exc:
            raise RuntimeViewError(f"failed to evaluate SCHEDULE literal: path={scheduler_path}") from exc
        rows: list[SchedulerRow] = []
        for item in raw_rows:
            if not isinstance(item, tuple) or len(item) != 4:
                raise RuntimeViewError(f"invalid SCHEDULE row: path={scheduler_path}, row={item!r}")
            time_value, name, engine, method = item
            rows.append(
                {
                    "time": str(time_value),
                    "name": str(name),
                    "engine": str(engine),
                    "method": str(method),
                    "normalized_method": normalize_method(str(method)),
                }
            )
        return rows
    raise RuntimeViewError(f"SCHEDULE assignment not found: path={scheduler_path}")


def build_registry_lookup(registry_rows: list[RegistryRow]) -> dict[str, RegistryRow]:
    lookup: dict[str, RegistryRow] = {}
    for row in registry_rows:
        exact_keys = {
            f"{row['time']}|{row['name']}|{row['method']}",
            f"{row['time']}|{row['name']}|{row['normalized_method']}",
            f"*|*|{row['method']}",
            f"*|*|{row['normalized_method']}",
        }
        for key in exact_keys:
            lookup.setdefault(key, row)
    return lookup


def classify_scheduler_row(row: SchedulerRow, registry_lookup: dict[str, RegistryRow]) -> RegistryRow | None:
    for candidate in method_candidates(row["engine"], row["method"]):
        exact_key = f"{row['time']}|{row['name']}|{candidate}"
        if exact_key in registry_lookup:
            return registry_lookup[exact_key]
    for candidate in method_candidates(row["engine"], row["method"]):
        method_key = f"*|*|{candidate}"
        if method_key in registry_lookup:
            return registry_lookup[method_key]
    return None


def parse_datetime(value: Any) -> dt.datetime | None:
    if not value:
        return None
    text = str(value)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        return dt.datetime.fromisoformat(text)
    except ValueError:
        return None


def expected_schedule_datetime(trade_date: str, schedule_time: str) -> dt.datetime | None:
    if not re.fullmatch(r"\d{2}:\d{2}", schedule_time):
        return None
    return dt.datetime.strptime(f"{trade_date} {schedule_time}", "%Y%m%d %H:%M")


def calculate_latency_seconds(trade_date: str, schedule_time: str, scheduled_at: Any, started_at: Any) -> int | None:
    started = parse_datetime(started_at)
    if started is None:
        return None
    scheduled = parse_datetime(scheduled_at)
    if scheduled is None:
        scheduled = expected_schedule_datetime(trade_date, schedule_time)
    if scheduled is None:
        return None
    return int((started - scheduled).total_seconds())


def load_scheduler_ledger(base_path: Path, trade_date: str, warnings: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    db_path = base_path / "track" / "scheduler.db"
    if not db_path.exists():
        warnings.append(
            {
                "source": "scheduler_ledger",
                "path": relative_path(base_path, db_path),
                "reason": "missing optional source",
            }
        )
        return {}
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise RuntimeViewError(f"failed to open scheduler ledger read-only: path={db_path}") from exc
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='task_runs'"
        ).fetchone()
        if table is None:
            raise RuntimeViewError(f"scheduler ledger missing task_runs table: path={db_path}")
        rows = conn.execute(
            """
            SELECT *
            FROM task_runs
            WHERE date=?
            ORDER BY schedule_time, task_name, method
            """,
            (trade_date,),
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeViewError(f"failed to query scheduler ledger: path={db_path}, date={trade_date}") from exc
    finally:
        conn.close()
    lookup: dict[str, dict[str, Any]] = {}
    for row in rows:
        payload = dict(row)
        schedule_time = str(payload.get("schedule_time") or "")
        engine = str(payload.get("engine") or "")
        method = str(payload.get("method") or "")
        name = str(payload.get("task_name") or "")
        payload["scheduler_latency_seconds"] = calculate_latency_seconds(
            trade_date,
            schedule_time,
            payload.get("scheduled_at"),
            payload.get("started_at"),
        )
        keys = {
            f"{schedule_time}|{name}|{engine}|{method}",
            f"{schedule_time}|{name}|{engine}|{normalize_method(method)}",
            f"{schedule_time}|*|{engine}|{method}",
            f"{schedule_time}|*|{engine}|{normalize_method(method)}",
        }
        for key in keys:
            lookup.setdefault(key, payload)
    return lookup


def find_ledger_row(row: SchedulerRow, ledger_lookup: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    for candidate in method_candidates(row["engine"], row["method"]):
        exact_key = f"{row['time']}|{row['name']}|{row['engine']}|{candidate}"
        if exact_key in ledger_lookup:
            return ledger_lookup[exact_key]
    for candidate in method_candidates(row["engine"], row["method"]):
        fallback_key = f"{row['time']}|*|{row['engine']}|{candidate}"
        if fallback_key in ledger_lookup:
            return ledger_lookup[fallback_key]
    return None


def build_task_row(row: SchedulerRow, registry_row: RegistryRow, ledger_row: dict[str, Any] | None) -> dict[str, Any]:
    task: dict[str, Any] = {
        "time": row["time"],
        "name": row["name"],
        "engine": row["engine"],
        "method": row["method"],
        "scope_category": registry_row["category"],
        "registry_reason": registry_row["reason"],
        "status": "not_recorded",
        "scheduler_latency_seconds": None,
    }
    if ledger_row is not None:
        task.update(
            {
                "status": str(ledger_row.get("status") or "unknown"),
                "attempt": int(ledger_row.get("attempt") or 0),
                "started_at": str(ledger_row.get("started_at") or ""),
                "finished_at": str(ledger_row.get("finished_at") or ""),
                "exit_code": ledger_row.get("exit_code"),
                "error": str(ledger_row.get("error") or ""),
                "scheduler_latency_seconds": ledger_row.get("scheduler_latency_seconds"),
            }
        )
    if registry_row["category"] == "shadow":
        task["shadow_watermark"] = SHADOW_WATERMARK
    if registry_row["method"] in {"intel.catalyst-walk-forward", "catalyst-walk-forward"}:
        task["catalyst_gate_note"] = CATALYST_GATE_NOTE
    return task


def collect_task_sections(
    scheduler_rows: list[SchedulerRow],
    registry_lookup: dict[str, RegistryRow],
    ledger_lookup: dict[str, dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    sections: dict[str, list[dict[str, Any]]] = {"core": [], "watch": [], "shadow": []}
    excluded: list[dict[str, Any]] = []
    unclassified: list[dict[str, Any]] = []
    for row in scheduler_rows:
        registry_row = classify_scheduler_row(row, registry_lookup)
        if registry_row is None:
            unclassified.append(
                {
                    "time": row["time"],
                    "name": row["name"],
                    "engine": row["engine"],
                    "method": row["method"],
                    "reason": "unclassified_scheduler_task",
                }
            )
            continue
        ledger_row = find_ledger_row(row, ledger_lookup)
        task = build_task_row(row, registry_row, ledger_row)
        category = registry_row["category"]
        if category in MAIN_CATEGORIES:
            sections[category].append(task)
        else:
            excluded.append(task)
    return sections, excluded, unclassified


def collect_source_artifacts(base_path: Path, trade_date: str, warnings: list[dict[str, str]]) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    for spec in SOURCE_SPECS:
        matched_paths: list[Path] = []
        for pattern in spec["patterns"]:
            matched_paths.extend(sorted(base_path.glob(pattern.format(date=trade_date))))
        if not matched_paths:
            warnings.append(
                {
                    "source": spec["name"],
                    "path": ";".join(spec["patterns"]),
                    "reason": "missing optional source",
                }
            )
            continue
        for path in matched_paths:
            stat = path.stat()
            artifacts.append(
                {
                    "source": spec["name"],
                    "path": relative_path(base_path, path),
                    "size_bytes": stat.st_size,
                    "mtime": dt.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                }
            )
    return artifacts


def collect_unmapped_event_types(base_path: Path, trade_date: str) -> list[dict[str, Any]]:
    path = base_path / "track" / "intraday_urgent" / f"unmapped_alert_state_events_{trade_date}.jsonl"
    if not path.exists():
        return []
    counts: dict[str, int] = {}
    rows = read_jsonl(path)
    for row in rows:
        event_type = str(row.get("event_type") or "unknown")
        counts[event_type] = counts.get(event_type, 0) + 1
    return [{"event_type": key, "count": counts[key]} for key in sorted(counts)]


def state_priority_snapshot() -> dict[str, Any]:
    return {
        "source": "yoga_alert_state",
        "state_priority": dict(STATE_PRIORITY),
        "pushable_first_entry": sorted(PUSHABLE_FIRST_ENTRY),
    }


def transition_is_blocked_by_equal_priority(from_state: str, to_state: str) -> bool:
    if from_state == "none":
        return False
    if to_state not in PUSHABLE_FIRST_ENTRY:
        return False
    from_rank = STATE_PRIORITY.get(from_state)
    to_rank = STATE_PRIORITY.get(to_state)
    if from_rank is None or to_rank is None:
        return False
    return from_rank == to_rank


def state_transition_kind(symbol_state: dict[str, Any]) -> str:
    history = symbol_state.get("history")
    if not isinstance(history, list):
        return "state_observed"
    for item in history:
        if not isinstance(item, dict):
            continue
        from_state = str(item.get("from") or "none")
        to_state = str(item.get("to") or "none")
        if transition_is_blocked_by_equal_priority(from_state, to_state):
            return EQUAL_PRIORITY_TRANSITION_KIND
    return "state_observed"


def collect_core_state(base_path: Path, trade_date: str, warnings: list[dict[str, str]]) -> dict[str, Any]:
    path = base_path / "track" / "alert_state" / f"strong_alert_state_{trade_date}.json"
    if not path.exists():
        warnings.append(
            {
                "source": "strong_alert_state",
                "path": relative_path(base_path, path),
                "reason": "missing optional source",
            }
        )
        return {
            "rows": [],
            "duplicate_state_transition_keys": [],
            "state_priority_snapshot": state_priority_snapshot(),
        }
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise RuntimeViewError(f"strong alert state must be object: path={path}")
    symbols = payload.get("symbols")
    if not isinstance(symbols, dict):
        raise RuntimeViewError(f"strong alert state missing symbols object: path={path}")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    for ts_code in sorted(symbols):
        symbol_state = symbols[ts_code]
        if not isinstance(symbol_state, dict):
            raise RuntimeViewError(f"strong alert symbol state must be object: path={path}, ts_code={ts_code}")
        current_state = str(symbol_state.get("current_state") or "none")
        transition_key = f"{ts_code}|{current_state}|{trade_date}"
        if transition_key in seen:
            duplicates.append(transition_key)
            continue
        seen.add(transition_key)
        rows.append(
            {
                "ts_code": ts_code,
                "current_state": current_state,
                "last_pushed_state": str(symbol_state.get("last_pushed_state") or "none"),
                "last_push_at": str(symbol_state.get("last_push_at") or ""),
                "last_source": str(symbol_state.get("last_source") or ""),
                "last_event": str(symbol_state.get("last_event") or ""),
                "evidence_score": int(symbol_state.get("evidence_score") or 0),
                "evidence_level": str(symbol_state.get("evidence_level") or "low"),
                "state_transition_key": transition_key,
                "state_transition_kind": state_transition_kind(symbol_state),
            }
        )
    return {
        "rows": rows,
        "duplicate_state_transition_keys": duplicates,
        "state_priority_snapshot": state_priority_snapshot(),
    }


def collect_dense_morning_latency(sections: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for category in MAIN_CATEGORIES:
        for task in sections[category]:
            time_value = str(task.get("time") or "")
            latency = task.get("scheduler_latency_seconds")
            if time_value < "09:20" or time_value > "10:00" or latency is None:
                continue
            rows.append(
                {
                    "time": time_value,
                    "name": str(task.get("name") or ""),
                    "method": str(task.get("method") or ""),
                    "scope_category": category,
                    "scheduler_latency_seconds": int(latency),
                }
            )
    return rows


def count_sections(sections: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    return {category: len(sections[category]) for category in MAIN_CATEGORIES}


def build_runtime_view(base_path: Path, trade_date: str) -> dict[str, Any]:
    registry_path = base_path / REGISTRY_RELATIVE_PATH
    scheduler_path = base_path / "yoga_scheduler.py"
    warnings: list[dict[str, str]] = []
    registry_rows = parse_scope_registry(registry_path)
    scheduler_rows = load_scheduler_definitions(scheduler_path)
    registry_lookup = build_registry_lookup(registry_rows)
    ledger_lookup = load_scheduler_ledger(base_path, trade_date, warnings)
    task_sections, excluded_tasks, unclassified_tasks = collect_task_sections(
        scheduler_rows,
        registry_lookup,
        ledger_lookup,
    )
    source_artifacts = collect_source_artifacts(base_path, trade_date, warnings)
    core_state = collect_core_state(base_path, trade_date, warnings)
    unmapped_event_types = collect_unmapped_event_types(base_path, trade_date)
    dense_morning_latency = collect_dense_morning_latency(task_sections)
    if unclassified_tasks:
        warnings.append(
            {
                "source": "tata_scope_registry",
                "path": relative_path(base_path, registry_path),
                "reason": f"unclassified_scheduler_task count={len(unclassified_tasks)}",
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "source_registry": relative_path(base_path, registry_path),
        "boundary": {
            "read_only": True,
            "push_allowed": False,
            "scheduler_integration": False,
            "writes_allowed": ["track/tata_v1/tata_runtime_view_YYYYMMDD.json", "track/tata_v1/tata_runtime_view_YYYYMMDD.md"],
            "forbidden_state_writes": [
                "track/alert_state/strong_alert_state_YYYYMMDD.json",
                "track/intraday_urgent/urgent_push_state.json",
                "factor_backtest/reports/intraday_watch/_push_state.json",
            ],
            "forbidden_actions": ["BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "ORDER", "BROKER_ACTION"],
            "observation_note": OBSERVATION_NOTE,
        },
        "summary": {
            "task_counts": count_sections(task_sections),
            "excluded_task_count": len(excluded_tasks),
            "unclassified_task_count": len(unclassified_tasks),
            "core_state_count": len(core_state["rows"]),
            "duplicate_core_state_keys": len(core_state["duplicate_state_transition_keys"]),
            "missing_source_warning_count": len(warnings),
            "unmapped_alert_state_event_type_count": len(unmapped_event_types),
            "dense_morning_latency_count": len(dense_morning_latency),
        },
        "task_sections": task_sections,
        "core_state": core_state,
        "scheduler_latency": {
            "dense_morning_window": "09:20-10:00",
            "dense_morning_rows": dense_morning_latency,
        },
        "audits": {
            "excluded_tasks": excluded_tasks,
            "unclassified_scheduler_tasks": unclassified_tasks,
            "missing_source_warnings": warnings,
            "source_artifacts": source_artifacts,
            "unmapped_alert_state_event_types": unmapped_event_types,
        },
    }


def ensure_no_excluded_in_main(view: dict[str, Any]) -> None:
    sections = view.get("task_sections")
    if not isinstance(sections, dict):
        raise RuntimeViewError("runtime view task_sections must be object")
    for category in MAIN_CATEGORIES:
        rows = sections.get(category)
        if not isinstance(rows, list):
            raise RuntimeViewError(f"runtime view task_sections.{category} must be list")
        for row in rows:
            if isinstance(row, dict) and row.get("scope_category") == "excluded":
                raise RuntimeViewError(f"excluded task leaked into main view: row={row!r}")


def enforce_registry_strict(view: dict[str, Any]) -> None:
    audits = view.get("audits")
    if not isinstance(audits, dict):
        raise RuntimeViewError("runtime view audits must be object")
    unclassified = audits.get("unclassified_scheduler_tasks")
    if isinstance(unclassified, list) and unclassified:
        raise RuntimeViewError(f"unclassified scheduler tasks remain: count={len(unclassified)}")


def render_task_table(rows: list[dict[str, Any]]) -> list[str]:
    header = "| Time | Name | Status | Latency(s) | Method | Note |"
    separator = "|---|---|---:|---:|---|---|"
    lines = [header, separator]
    for row in rows:
        note = str(row.get("shadow_watermark") or row.get("registry_reason") or "")
        lines.append(
            "| {time} | {name} | {status} | {latency} | `{method}` | {note} |".format(
                time=row.get("time") or "",
                name=row.get("name") or "",
                status=row.get("status") or "",
                latency="" if row.get("scheduler_latency_seconds") is None else row.get("scheduler_latency_seconds"),
                method=row.get("method") or "",
                note=note,
            )
        )
    if len(rows) == 0:
        lines.append("| - | - | - | - | - | - |")
    return lines


def render_shadow_task_table(rows: list[dict[str, Any]]) -> list[str]:
    shadow_rows: list[dict[str, Any]] = []
    for row in rows:
        shadow_row = dict(row)
        shadow_row.setdefault("shadow_watermark", SHADOW_WATERMARK)
        shadow_rows.append(shadow_row)
    return render_task_table(shadow_rows)


def markdown_cell(value: Any) -> str:
    return str(value).replace("\n", " ").replace("|", "\\|")


def render_unmapped_event_type_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Event Type | Count |",
        "|---|---:|",
    ]
    for row in rows:
        lines.append(
            "| {event_type} | {count} |".format(
                event_type=markdown_cell(row.get("event_type") or ""),
                count=int(row.get("count") or 0),
            )
        )
    if len(rows) == 0:
        lines.append("| - | - |")
    return lines


def render_missing_source_table(rows: list[dict[str, str]]) -> list[str]:
    lines = [
        "| Source | Path | Reason |",
        "|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {source} | `{path}` | {reason} |".format(
                source=markdown_cell(row.get("source") or ""),
                path=markdown_cell(row.get("path") or ""),
                reason=markdown_cell(row.get("reason") or ""),
            )
        )
    if len(rows) == 0:
        lines.append("| - | - | - |")
    return lines


def render_core_state_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| TS Code | State | Last Pushed | Evidence | Transition Kind |",
        "|---|---|---|---:|---|",
    ]
    for row in rows:
        lines.append(
            "| {ts_code} | {state} | {pushed} | {score} | {kind} |".format(
                ts_code=row.get("ts_code") or "",
                state=row.get("current_state") or "",
                pushed=row.get("last_pushed_state") or "",
                score=row.get("evidence_score") or 0,
                kind=row.get("state_transition_kind") or "",
            )
        )
    if len(rows) == 0:
        lines.append("| - | - | - | - | - |")
    return lines


def render_runtime_view_markdown(view: dict[str, Any]) -> str:
    summary = view["summary"]
    audits = view["audits"]
    task_sections = view["task_sections"]
    lines: list[str] = [
        f"# TATA V1 Runtime View {view['date']}",
        "",
        f"- Schema: `{view['schema_version']}`",
        f"- Generated at: `{view['generated_at']}`",
        "- Boundary: read-only; no scheduler integration; no push; no BUY/SELL/AUTO actions.",
        f"- Observation boundary: {view['boundary']['observation_note']}",
        "",
        "## Summary",
        "",
        f"- Core tasks: {summary['task_counts']['core']}",
        f"- Watch tasks: {summary['task_counts']['watch']}",
        f"- Shadow tasks: {summary['task_counts']['shadow']}",
        f"- Excluded tasks in audit appendix: {summary['excluded_task_count']}",
        f"- Unclassified scheduler tasks: {summary['unclassified_task_count']}",
        f"- Core state rows: {summary['core_state_count']}",
        f"- Missing source warnings: {summary['missing_source_warning_count']}",
        "",
        "## Core State",
        "",
    ]
    lines.extend(render_core_state_table(view["core_state"]["rows"]))
    lines.extend(["", "## Core Tasks", ""])
    lines.extend(render_task_table(task_sections["core"]))
    lines.extend(["", "## Watch Tasks", ""])
    lines.extend(render_task_table(task_sections["watch"]))
    lines.extend(["", "## Shadow Tasks", ""])
    lines.extend(render_shadow_task_table(task_sections["shadow"]))
    lines.extend(["", "## Scheduler Latency", ""])
    lines.extend(render_task_table(view["scheduler_latency"]["dense_morning_rows"]))
    lines.extend(["", "## Audit Appendix", ""])
    lines.append(f"- Excluded tasks are hidden from main sections: {len(audits['excluded_tasks'])}")
    lines.extend(["", "### Unmapped Alert-State Event Types", ""])
    lines.extend(render_unmapped_event_type_table(audits["unmapped_alert_state_event_types"]))
    lines.extend(["", "### Missing Sources", ""])
    lines.extend(render_missing_source_table(audits["missing_source_warnings"]))
    lines.append("")
    return "\n".join(lines)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_runtime_view_{trade_date}.json",
        output_dir / f"tata_runtime_view_{trade_date}.md",
    )


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        raise RuntimeViewError(f"failed to write output: path={path}") from exc


def write_runtime_view(base_path: Path, trade_date: str, view: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_text = json.dumps(view, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_text = render_runtime_view_markdown(view)
    write_text_atomic(json_path, json_text)
    write_text_atomic(md_path, md_text)
    return json_path, md_path


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only TATA V1 runtime view")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build", help="build runtime view")
    build_parser.add_argument("--date", required=True, help="YYYYMMDD or today")
    build_parser.add_argument("--write", action="store_true", help="write track/tata_v1 outputs")
    build_parser.add_argument("--strict-registry", action="store_true", help="fail if scheduler tasks are unclassified")
    build_parser.add_argument("--base-path", help="YOGA base path")
    return parser.parse_args(argv)


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command != "build":
        raise RuntimeViewError(f"unsupported command: command={args.command!r}")
    base_path = resolve_base_path(args.base_path)
    trade_date = normalize_date(str(args.date))
    view = build_runtime_view(base_path, trade_date)
    ensure_no_excluded_in_main(view)
    if args.strict_registry:
        enforce_registry_strict(view)
    if args.write:
        json_path, md_path = write_runtime_view(base_path, trade_date, view)
        print(json.dumps({"json": str(json_path), "md": str(md_path)}, ensure_ascii=False))
    else:
        print(json.dumps(view, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
