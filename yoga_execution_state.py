#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic shadow-only execution style state for manual copilot evidence."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Final, Literal, TypedDict


SCHEMA_VERSION: Final[str] = "execution_style_shadow_v1"
STATE_ORDER: Final[tuple[str, ...]] = (
    "PRE_LOCK_OBSERVE",
    "LOCK_FORMING",
    "LOCK_EXECUTION",
    "LOCK_CONFIRMED",
    "FIRST_OPEN",
    "RESEAL_PENDING",
    "RESEAL_CONFIRMED",
    "MULTI_OPEN_RISK",
    "LATE_CHASE_BLOCKED",
    "ABSTAIN_OBSERVE",
)
ABSORBING_STATES: Final[set[str]] = {"MULTI_OPEN_RISK", "LATE_CHASE_BLOCKED", "ABSTAIN_OBSERVE"}
STYLE_VALUES: Final[tuple[str, ...]] = ("COMFORT", "HIGH_PRESSURE", "MIXED")
ACTION_CLASS_VALUES: Final[tuple[str, ...]] = ("INFO", "WATCH", "MANUAL_CONFIRM", "RISK_BLOCK")
FORBIDDEN_UI_TERMS: Final[tuple[str, ...]] = (
    "建议买",
    "建议卖",
    "买点",
    "可买",
    "卖点",
    "可卖",
    "买入",
    "卖出",
    "建仓",
    "加仓",
    "减仓",
    "清仓",
    "减码",
    "加码",
    "入场",
    "出场",
    "进场",
    "介入",
    "不介入",
    "止盈",
    "止损",
    "上车",
    "下车",
    "抄底",
    "追高",
    "打板",
    "低吸",
    "翘板",
    "满仓",
    "排板",
    "砸",
    "点击",
    "可执行",
    "执行窗口",
    "接力买",
    "接力进",
    "首板买",
    "扫货",
    "抢筹",
    "BUY",
    "SELL",
    "AUTO_PASS",
    "AUTO_REJECT",
    "ORDER",
    "BROKER",
)


ExecutionStyle = Literal["COMFORT", "HIGH_PRESSURE", "MIXED"]
ExecutionState = Literal[
    "PRE_LOCK_OBSERVE",
    "LOCK_FORMING",
    "LOCK_EXECUTION",
    "LOCK_CONFIRMED",
    "FIRST_OPEN",
    "RESEAL_PENDING",
    "RESEAL_CONFIRMED",
    "MULTI_OPEN_RISK",
    "LATE_CHASE_BLOCKED",
    "ABSTAIN_OBSERVE",
]
ExecutionActionClass = Literal["INFO", "WATCH", "MANUAL_CONFIRM", "RISK_BLOCK"]
LateChaseWarning = Literal["CLEAR", "WATCH", "BLOCKED"]


class ExecutionPressure(TypedDict):
    level: int
    drivers: dict[str, float]
    friction_count: int
    late_chase_warning: LateChaseWarning


class ExecutionShadowRecord(TypedDict):
    schema_version: str
    generated_at: str
    target_date: str
    code: str
    name: str
    source_module: str
    source_phase: str
    execution_style: ExecutionStyle
    state: ExecutionState
    action_class: ExecutionActionClass
    pressure: ExecutionPressure
    evidence_present: list[str]
    evidence_missing: list[str]
    mechanical_entry_conditions: dict[str, Any]
    manual_precommit_required: bool
    shadow_only: bool
    main_push_allowed: bool
    auto_trade_eligible: bool
    external_route_connected: bool
    state_reason: str
    notes: list[str]


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def int_value(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def clip(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def phase_event_time(phase: str, generated_at: str) -> dt.datetime:
    generated = dt.datetime.fromisoformat(generated_at)
    phase_times = {
        "LOCK_WATCH": "09:26:00",
        "LOCK_FORMING": "09:31:00",
        "LOCK_EXECUTION": "09:35:00",
        "LOCK_CONFIRMED": "09:47:00",
    }
    hhmmss = phase_times.get(phase, generated.strftime("%H:%M:%S"))
    return dt.datetime.fromisoformat(f"{generated.date().isoformat()}T{hhmmss}")


def minutes_since_open(generated_at: str) -> float:
    generated = dt.datetime.fromisoformat(generated_at)
    open_time = dt.datetime.fromisoformat(f"{generated.date().isoformat()}T09:30:00")
    return max(0.0, (generated - open_time).total_seconds() / 60.0)


def minutes_since_phase(phase: str, generated_at: str) -> float:
    generated = dt.datetime.fromisoformat(generated_at)
    return max(0.0, (generated - phase_event_time(phase, generated_at)).total_seconds() / 60.0)


def pct_to_limit_bp(row: dict[str, Any]) -> float:
    candidates = [
        float_value(row.get("auction_pct")),
        float_value(row.get("pct_from_pre_close")),
    ]
    reclaim = row.get("reclaim_metrics") if isinstance(row.get("reclaim_metrics"), dict) else {}
    metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
    candidates.extend(
        [
            float_value(reclaim.get("morning_last_pct")),
            float_value(reclaim.get("morning_max_pct")),
            float_value(metrics.get("close_0945_pct")),
            float_value(metrics.get("max_0931_0945_pct")),
        ]
    )
    observed_pct = max(candidates)
    return max(0.0, (10.0 - observed_pct) * 100.0)


def open_event_count(row: dict[str, Any]) -> int:
    explicit = int_value(row.get("open_event_count"))
    if explicit > 0:
        return explicit
    if bool(row.get("has_open_event")):
        return 1
    return 0


def friction_count(row: dict[str, Any], generated_at: str) -> int:
    count = 0
    if open_event_count(row) >= 1:
        count += 1
    if pct_to_limit_bp(row) <= 30.0:
        count += 1
    if float_value(row.get("cancel_rate_pct")) > 35.0:
        count += 1
    if float_value(row.get("sector_sync_delta")) < 0.0:
        count += 1
    if minutes_since_open(generated_at) > 30.0:
        count += 1
    return count


def strength_count(row: dict[str, Any]) -> int:
    count = 0
    if str(row.get("phase", "")) in {"LOCK_FORMING", "LOCK_EXECUTION", "LOCK_CONFIRMED"}:
        count += 1
    if pct_to_limit_bp(row) <= 50.0:
        count += 1
    if bool(row.get("minute_locked")):
        count += 1
    return count


def pressure_level(row: dict[str, Any], generated_at: str) -> ExecutionPressure:
    dist_component = clip((150.0 - pct_to_limit_bp(row)) / 150.0, 0.0, 1.0) * 100.0
    open_component = clip(float(open_event_count(row)) / 3.0, 0.0, 1.0) * 100.0
    late_component = clip(minutes_since_open(generated_at) / 90.0, 0.0, 1.0) * 100.0
    cancel_component = clip(float_value(row.get("cancel_rate_pct")) / 60.0, 0.0, 1.0) * 100.0
    seal_component = clip(float_value(row.get("seal_volatility_pct")) / 60.0, 0.0, 1.0) * 100.0
    level = int(
        round(
            clip(
                0.30 * dist_component
                + 0.20 * open_component
                + 0.20 * late_component
                + 0.15 * cancel_component
                + 0.15 * seal_component,
                0.0,
                100.0,
            )
        )
    )
    return {
        "level": level,
        "drivers": {
            "dist_to_limit_bp": round(pct_to_limit_bp(row), 2),
            "open_count": float(open_event_count(row)),
            "late_minutes": round(minutes_since_open(generated_at), 2),
            "cancel_rate_pct": round(float_value(row.get("cancel_rate_pct")), 2),
            "seal_volatility_pct": round(float_value(row.get("seal_volatility_pct")), 2),
        },
        "friction_count": friction_count(row, generated_at),
        "late_chase_warning": late_chase_warning(row, generated_at),
    }


def late_chase_warning(row: dict[str, Any], generated_at: str) -> LateChaseWarning:
    if str(row.get("phase", "")) not in {"LOCK_EXECUTION", "LOCK_CONFIRMED"}:
        return "CLEAR"
    elapsed = minutes_since_phase("LOCK_EXECUTION", generated_at)
    if elapsed >= 15.0:
        return "BLOCKED"
    if elapsed >= 6.0:
        return "WATCH"
    return "CLEAR"


def execution_style(row: dict[str, Any], generated_at: str) -> ExecutionStyle:
    pressure = pressure_level(row, generated_at)
    friction = pressure["friction_count"]
    strength = strength_count(row)
    if strength >= 1 and friction >= 1:
        return "HIGH_PRESSURE"
    if pressure["level"] < 40 and friction == 0:
        return "COMFORT"
    if pressure["level"] >= 60 or friction >= 2:
        return "HIGH_PRESSURE"
    return "MIXED"


def observed_state(row: dict[str, Any], phase: str, generated_at: str) -> ExecutionState:
    if bool(row.get("yoga_math_veto")):
        return "ABSTAIN_OBSERVE"
    if open_event_count(row) >= 3:
        return "ABSTAIN_OBSERVE"
    if open_event_count(row) >= 2:
        return "MULTI_OPEN_RISK"
    if late_chase_warning({**row, "phase": phase}, generated_at) == "BLOCKED":
        return "LATE_CHASE_BLOCKED"
    if open_event_count(row) == 1:
        if int_value(row.get("reseal_score")) >= 3:
            return "RESEAL_CONFIRMED"
        if bool(row.get("near_limit_after_open")):
            return "RESEAL_PENDING"
        return "FIRST_OPEN"
    if phase == "LOCK_CONFIRMED":
        return "LOCK_CONFIRMED"
    if phase == "LOCK_EXECUTION":
        return "LOCK_EXECUTION"
    if phase == "LOCK_FORMING":
        return "LOCK_FORMING"
    return "PRE_LOCK_OBSERVE"


def merge_forward_state(previous_state: str, current_state: ExecutionState) -> ExecutionState:
    if previous_state in ABSORBING_STATES:
        return previous_state  # type: ignore[return-value]
    if previous_state not in STATE_ORDER:
        return current_state
    previous_rank = STATE_ORDER.index(previous_state)
    current_rank = STATE_ORDER.index(current_state)
    return STATE_ORDER[max(previous_rank, current_rank)]  # type: ignore[return-value]


def merge_forward_style(previous_style: str, current_style: ExecutionStyle) -> ExecutionStyle:
    if previous_style == "HIGH_PRESSURE":
        return "HIGH_PRESSURE"
    return current_style


def action_class_for_state(state: ExecutionState, style: ExecutionStyle) -> ExecutionActionClass:
    if state in {"MULTI_OPEN_RISK", "LATE_CHASE_BLOCKED", "ABSTAIN_OBSERVE"}:
        return "RISK_BLOCK"
    if style == "HIGH_PRESSURE" and state in {"LOCK_EXECUTION", "LOCK_CONFIRMED", "FIRST_OPEN", "RESEAL_PENDING", "RESEAL_CONFIRMED"}:
        return "MANUAL_CONFIRM"
    if state == "PRE_LOCK_OBSERVE":
        return "INFO"
    return "WATCH"


def evidence_present(row: dict[str, Any], phase: str) -> list[str]:
    present = [f"lock_phase@{phase}"]
    if bool(row.get("minute_locked")):
        present.append("minute_locked")
    if pct_to_limit_bp(row) <= 50.0:
        present.append("near_limit")
    if float_value(row.get("auction_score")) > 0.0:
        present.append("auction_score")
    if open_event_count(row) > 0:
        present.append(f"open_count={open_event_count(row)}")
    if int_value(row.get("reseal_score")) > 0:
        present.append(f"reseal_score={int_value(row.get('reseal_score'))}")
    return present


def evidence_missing(row: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if float_value(row.get("cancel_rate_pct")) <= 0.0:
        missing.append("cancel_rate")
    if float_value(row.get("seal_volatility_pct")) <= 0.0:
        missing.append("seal_volatility")
    if float_value(row.get("sector_sync_delta")) == 0.0:
        missing.append("sector_sync_delta")
    if open_event_count(row) > 0 and int_value(row.get("reseal_score")) < 3:
        missing.append("reseal_confirmed")
    return missing


def mechanical_entry_conditions(state: ExecutionState, row: dict[str, Any]) -> dict[str, Any]:
    required = [
        "state in allowed_lock_states",
        "state != MULTI_OPEN_RISK",
        "state != LATE_CHASE_BLOCKED",
        "state != ABSTAIN_OBSERVE",
    ]
    if open_event_count(row) > 0:
        required.append("reseal_score >= 3")
    satisfied = 0
    if state in {"LOCK_EXECUTION", "LOCK_CONFIRMED", "RESEAL_CONFIRMED"}:
        satisfied += 1
    if state != "MULTI_OPEN_RISK":
        satisfied += 1
    if state != "LATE_CHASE_BLOCKED":
        satisfied += 1
    if state != "ABSTAIN_OBSERVE":
        satisfied += 1
    if open_event_count(row) > 0 and int_value(row.get("reseal_score")) >= 3:
        satisfied += 1
    return {"required_all": required, "current_satisfied": f"{satisfied}/{len(required)}"}


def state_reason(state: ExecutionState) -> str:
    reasons = {
        "PRE_LOCK_OBSERVE": "lock evidence not yet active",
        "LOCK_FORMING": "lock forming event observed",
        "LOCK_EXECUTION": "lock execution event observed",
        "LOCK_CONFIRMED": "lock confirmed without open event",
        "FIRST_OPEN": "first open event observed",
        "RESEAL_PENDING": "near-limit recovery observed without full reseal evidence",
        "RESEAL_CONFIRMED": "reseal score reached deterministic threshold",
        "MULTI_OPEN_RISK": "multiple open events observed",
        "LATE_CHASE_BLOCKED": "execution window elapsed",
        "ABSTAIN_OBSERVE": "hard downgrade evidence observed",
    }
    return reasons[state]


def scan_forbidden_ui_text(text: str) -> list[str]:
    hits = [term for term in FORBIDDEN_UI_TERMS if term in text.upper() or term in text]
    allowed = {"WATCH"}
    return [hit for hit in hits if hit not in allowed]


def assert_ui_text_allowed(text: str) -> None:
    hits = scan_forbidden_ui_text(text)
    if hits:
        raise ValueError(f"copilot text contains forbidden terms: {hits}")


def validate_ui_text(record: ExecutionShadowRecord) -> list[str]:
    return scan_forbidden_ui_text(json.dumps(record, ensure_ascii=False))


def build_execution_shadow_record(
    row: dict[str, Any],
    phase: str,
    target_date: str,
    generated_at: str,
    previous_state: str,
    previous_style: str,
) -> ExecutionShadowRecord:
    enriched = dict(row)
    enriched["phase"] = phase
    style = merge_forward_style(previous_style, execution_style(enriched, generated_at))
    current_state = observed_state(enriched, phase, generated_at)
    state = merge_forward_state(previous_state, current_state)
    action_class = action_class_for_state(state, style)
    pressure = pressure_level(enriched, generated_at)
    record: ExecutionShadowRecord = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "target_date": target_date,
        "code": str(row.get("code") or ""),
        "name": str(row.get("name") or ""),
        "source_module": "kpl_lock_king_live_guard",
        "source_phase": phase,
        "execution_style": style,
        "state": state,
        "action_class": action_class,
        "pressure": pressure,
        "evidence_present": evidence_present(enriched, phase),
        "evidence_missing": evidence_missing(enriched),
        "mechanical_entry_conditions": mechanical_entry_conditions(state, enriched),
        "manual_precommit_required": style == "HIGH_PRESSURE",
        "shadow_only": True,
        "main_push_allowed": False,
        "auto_trade_eligible": False,
        "external_route_connected": False,
        "state_reason": state_reason(state),
        "notes": [
            "Shadow-only execution style evidence.",
            "Manual copilot context only.",
            "No automated trading route is connected.",
        ],
    }
    hits = validate_ui_text(record)
    if hits:
        raise ValueError(f"execution shadow text contains forbidden terms: {hits}")
    return record


def write_execution_shadow_records(path: Path, records: list[ExecutionShadowRecord]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
    temp_path.replace(path)
    return str(path)
