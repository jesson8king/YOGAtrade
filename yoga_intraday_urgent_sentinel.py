#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only intraday urgent event sentinel.

This sidecar fills the gap between fixed checkpoint reports. It only reads
existing watch contexts and pushes urgent observation messages. It does not
write BUY/SELL/AUTO_PASS, route to stock_pipeline, or call LLMs.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

BASE_PATH = Path(__file__).resolve().parent
TRACK_DIR = BASE_PATH / "track"
URGENT_DIR = TRACK_DIR / "intraday_urgent"
ASSIST_DIR = TRACK_DIR / "assist"
LOG_PATH = BASE_PATH / "logs" / "intraday_urgent_sentinel.jsonl"
PUSH_STATE_PATH = URGENT_DIR / "urgent_push_state.json"
HEARTBEAT_PATH = URGENT_DIR / "heartbeat.jsonl"

if str(BASE_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_PATH))
if str(BASE_PATH / "factor_backtest") not in sys.path:
    sys.path.insert(0, str(BASE_PATH / "factor_backtest"))

from jaeger_core import is_trading_day, load_positions, push_wechat
from yoga_assist_freshness_gate import FreshnessDecision
from yoga_assist_signal_bus import accepted_signal_ids, build_signal_id, route_signals
from yoga_catalyst_shadow_action import bool_env as catalyst_bool_env
from yoga_catalyst_shadow_action import contains_soft_forbidden, decide as decide_catalyst_shadow_action
from yoga_decision_push_gate import urgent_decision_verdict
from yoga_relay_market_context import (
    fetch_relay_fundflow_batch,
    fetch_kpl_snapshot_batch,
    fetch_relay_kline,
    fetch_relay_snapshot_batch,
    generated_ths_boundaries,
)
import yoga_intraday_guidance_engine as guidance_engine
import yoga_intraday_guidance_recorder as guidance_recorder
from intraday_watch import (
    load_opening_scenario_context,
    latest_opening_scenario_report,
    normalize_date,
    normalize_ts_code,
)
from yoga_watch_universe import load_manual_position_universe, load_market_watch_universe
import yoga_alert_state as alert_state


SCHEMA_VERSION = 1
MAX_PUSH_PER_RUN = 5
MAX_RISK_PUSH_PER_RUN = 2
MAX_BREAKOUT_PUSH_PER_RUN = 2
MAX_STRENGTH_PUSH_PER_RUN = 5
STOP_COOLDOWN_MINUTES = 30
BREAKOUT_COOLDOWN_MINUTES = 10
REALIZATION_COOLDOWN_MINUTES = 60
ACCELERATION_COOLDOWN_MINUTES = 45
STRENGTH_EVENT_TYPES = (
    "gemini_realization_confirmed",
    "gemini_acceleration_watch",
    "script_limit_up",
    "script_limit_up_near",
    "script_limit_up_broken",
)
FAILURE_ALERT_THRESHOLD = 3
GUIDANCE_PUSHABLE_GATE_LEVELS = {"manual_review", "high_conviction"}
GUIDANCE_SEVERITY_OVERRIDES = {
    "limit_up_sealing_hold": "strength",
    "manual_entry_condition_met": "breakout",
    "pullback_holding_watch": "observe",
    "kpl_escalated_watch_upgrade": "observe",
}
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")
CATALYST_TRANSLATOR_ENV = "CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED"
TRANSLATOR_AUDIT_LOG = BASE_PATH / "logs" / "catalyst_shadow_action_translator.jsonl"

# B: 第三层 fundflow fallback（东财分钟级），仅在 KPL snapshot + relay_fundflow 双失时启用
# 严格 evidence-only：只挂在 event["relay_context"]["fundflow_em_minute"]，
# 不改写 fundflow / kpl 任何一路，不影响 generated_ths_boundaries 与 decision_push_gate。
EM_FUNDFLOW_THIRD_FALLBACK_ENV = "URGENT_SENTINEL_EM_FUNDFLOW_FALLBACK"
EM_FUNDFLOW_THIRD_FALLBACK_DEFAULT = True
EM_FUNDFLOW_AUDIT_LOG = BASE_PATH / "logs" / "urgent_em_fundflow_third_fallback.jsonl"

# === A-plan P0.1 hard push filter ===
# Default ON. Set TATA_A_PLAN_PUSH_FILTER_ENABLED=0 to bypass (testing only).
A_PLAN_PUSH_FILTER_ENV = "TATA_A_PLAN_PUSH_FILTER_ENABLED"
A_PLAN_AUDIT_LOG = BASE_PATH / "logs" / "a_plan_push_filter.jsonl"
A_PLAN_PROTECTIVE_EVENT_TYPES = {"break_stop_loss", "break_entry_zone_low", "fast_drop"}
A_PLAN_PROTECTIVE_SIGNAL_FAMILIES = {"F1_hold_defense"}
A_PLAN_ENTRY_SIGNAL_FAMILIES = {"F4_watch_breakout_confirm"}
A_PLAN_BLOCKED_REASON_KEY = "a_plan_blocked_reason"


def unmapped_alert_state_audit_path(trade_date: str) -> Path:
    suffix = str(trade_date or "unknown")
    return URGENT_DIR / f"unmapped_alert_state_events_{suffix}.jsonl"


def a_plan_push_filter_enabled() -> bool:
    raw = os.environ.get(A_PLAN_PUSH_FILTER_ENV, "1")
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def a_plan_intraday_push_disabled(trade_date: str) -> bool:
    try:
        import tata_daily_cache_guard
    except ImportError:
        return False
    try:
        return bool(tata_daily_cache_guard.is_intraday_push_disabled(trade_date))
    except Exception:
        return False


def a_plan_normalize_ts_code(raw_value: Any) -> str:
    normalized = normalize_ts_code(raw_value)
    if normalized:
        return normalized
    return str(raw_value or "").strip().upper()


def a_plan_eligible_codes(trade_date: str) -> set[str]:
    """Stocks today's kpl_lock_king lock-confirmed list OR three_line high_priority.

    F4 entry signals only get to push when the underlying ts_code is in this
    set. Both source artifacts are optional; missing => empty set => no F4
    pushes today, which is the safe failure mode for the A-plan.
    """
    codes: set[str] = set()
    if not trade_date:
        return codes
    lock_path = TRACK_DIR / f"kpl_lock_king_live_guard_{trade_date}_lock_confirmed.json"
    if lock_path.exists():
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        for item in payload.get("candidates", []) or []:
            if not isinstance(item, dict):
                continue
            ts_code = a_plan_normalize_ts_code(item.get("ts_code") or item.get("code") or "")
            if ts_code:
                codes.add(ts_code)
    import glob as _glob
    three_line_paths = sorted(_glob.glob(str(TRACK_DIR / f"three_line_ai_adjudication_{trade_date}_*.json")))
    if three_line_paths:
        try:
            payload = json.loads(Path(three_line_paths[-1]).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        for row in payload.get("records", []) or payload.get("rows", []) or []:
            if not isinstance(row, dict):
                continue
            ts_code = a_plan_normalize_ts_code(row.get("ts_code") or row.get("code") or "")
            priority = str(row.get("priority") or row.get("priority_grade") or "").lower()
            if ts_code and (not priority or priority in {"high", "high_priority", "official_high_priority"}):
                codes.add(ts_code)
    return codes


def a_plan_event_decision(event: dict[str, Any], eligible_codes: set[str]) -> tuple[bool, str]:
    """Return (allowed, reason). Only F1 defense and F4 entry from eligible families pass."""
    event_type = str(event.get("event_type") or "")
    signal_family = str(event.get("signal_family") or "")
    ts_code = a_plan_normalize_ts_code(event.get("ts_code") or "")
    if event_type in A_PLAN_PROTECTIVE_EVENT_TYPES:
        return True, "protective_event_type"
    if signal_family in A_PLAN_PROTECTIVE_SIGNAL_FAMILIES:
        return True, "protective_signal_family"
    if signal_family in A_PLAN_ENTRY_SIGNAL_FAMILIES:
        if ts_code in eligible_codes:
            return True, "entry_from_eligible_family"
        return False, "a_plan_filter:entry_ts_code_not_in_kpl_or_three_line_eligible"
    if signal_family:
        return False, f"a_plan_filter:family_not_in_scope:{signal_family}"
    if event_type:
        return False, f"a_plan_filter:event_type_not_in_scope:{event_type}"
    return False, "a_plan_filter:no_signal_family_or_event_type"


def a_plan_apply_filter(events: list[dict[str, Any]], trade_date: str) -> dict[str, Any]:
    """Mutate events with a_plan_blocked_reason. Returns audit summary."""
    audit: dict[str, Any] = {
        "trade_date": trade_date,
        "filter_enabled": a_plan_push_filter_enabled(),
        "disabled_by_flag": False,
        "eligible_codes": [],
        "events_seen": len(events),
        "events_blocked": 0,
        "events_allowed": 0,
        "block_reasons": {},
    }
    if not audit["filter_enabled"]:
        audit["events_allowed"] = len(events)
        return audit
    if a_plan_intraday_push_disabled(trade_date):
        audit["disabled_by_flag"] = True
        for event in events:
            event[A_PLAN_BLOCKED_REASON_KEY] = "a_plan_filter:daily_cache_disable_flag"
            audit["events_blocked"] += 1
        audit["block_reasons"]["a_plan_filter:daily_cache_disable_flag"] = audit["events_blocked"]
        return audit
    eligible = a_plan_eligible_codes(trade_date)
    audit["eligible_codes"] = sorted(eligible)
    for event in events:
        allowed, reason = a_plan_event_decision(event, eligible)
        if allowed:
            audit["events_allowed"] += 1
            continue
        event[A_PLAN_BLOCKED_REASON_KEY] = reason
        audit["events_blocked"] += 1
        audit["block_reasons"][reason] = audit["block_reasons"].get(reason, 0) + 1
    try:
        append_jsonl(A_PLAN_AUDIT_LOG, {"generated_at": now_iso(), **audit})
    except OSError:
        pass
    return audit


def a_plan_guard_result(trade_date: str, should_mutate: bool, current_trade_date: str) -> dict[str, Any]:
    audit: dict[str, Any] = {
        "trade_date": trade_date,
        "current_trade_date": current_trade_date,
        "guard_evaluated": False,
        "guard_triggered": False,
        "skipped_reason": "",
    }
    if not a_plan_push_filter_enabled():
        audit["skipped_reason"] = "filter_disabled"
        return audit
    if not should_mutate:
        audit["skipped_reason"] = "no_write_or_push"
        return audit
    if trade_date != current_trade_date:
        audit["skipped_reason"] = "historical_trade_date"
        return audit
    audit["guard_evaluated"] = True
    try:
        import tata_daily_cache_guard
    except ImportError as exc:
        audit["skipped_reason"] = f"guard_import_failed:{exc}"
        return audit
    result = tata_daily_cache_guard.guard(trade_date, attempt_backfill=True)
    audit["guard_triggered"] = True
    audit["result"] = result
    return audit


def a_plan_push_kind(event: dict[str, Any]) -> str | None:
    signal_family = str(event.get("signal_family") or "")
    event_type = str(event.get("event_type") or "")
    if signal_family == "F4_watch_breakout_confirm":
        return "intraday_f4_entry"
    if signal_family == "F1_hold_defense" or event_type in A_PLAN_PROTECTIVE_EVENT_TYPES:
        return "intraday_f1_defense"
    return None


def a_plan_append_pushed_events_to_ledger(events: list[dict[str, Any]], trade_date: str) -> dict[str, Any]:
    audit: dict[str, Any] = {
        "trade_date": trade_date,
        "append_attempted": False,
        "appended_count": 0,
        "skipped_count": 0,
        "error_count": 0,
        "errors": [],
    }
    pushed_events = [event for event in events if event.get("pushed")]
    if not pushed_events:
        return audit
    try:
        import tata_a_plan_ledger
    except ImportError as exc:
        audit["error_count"] = len(pushed_events)
        audit["errors"].append(f"ledger_import_failed:{exc}")
        return audit
    audit["append_attempted"] = True
    for event in pushed_events:
        push_kind = a_plan_push_kind(event)
        if push_kind is None:
            audit["skipped_count"] += 1
            continue
        entry = {
            "entry_date": trade_date,
            "ts_code": a_plan_normalize_ts_code(event.get("ts_code") or ""),
            "name": str(event.get("name") or ""),
            "source_family": str(event.get("source_family") or ""),
            "push_kind": push_kind,
            "event_key": str(event.get("guidance_id") or ""),
            "entry_price": numeric(event.get("close_at_fire")),
            "truth_status": "pending_intraday_guidance_truth",
            "generated_at": now_iso(),
        }
        try:
            tata_a_plan_ledger.append_entry(entry)
        except Exception as exc:
            audit["error_count"] += 1
            audit["errors"].append(f"{entry['ts_code']}:{type(exc).__name__}:{exc}")
            continue
        audit["appended_count"] += 1
    return audit


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only intraday urgent sentinel.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--date", default="today")
    parser.add_argument("--cutoff-time", default="", help="HH:MM for replay/dry-run; default now - 60s.")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def cutoff_timestamp(trade_date: str, cutoff_time: str) -> pd.Timestamp:
    if cutoff_time:
        return pd.Timestamp(f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} {cutoff_time}:00")
    safe_now = datetime.now() - timedelta(seconds=60)
    return pd.Timestamp(safe_now.replace(microsecond=0))


def load_hold_candidates(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in load_manual_position_universe(BASE_PATH, trade_date):
        rows.append({
            "ts_code": str(item.get("ts_code") or ""),
            "name": str(item.get("name") or ""),
            "role": "hold",
            "source_family": "manual_position_snapshot",
            "stop_loss": item.get("stop_loss"),
            "support_low": item.get("support_low"),
            "abort_price": item.get("abort_price"),
            "entry_zone_low": item.get("entry_zone_low"),
            "entry_zone_high": item.get("entry_zone_high"),
            "target": item.get("target"),
            "gemini": item.get("gemini") if isinstance(item.get("gemini"), dict) else {},
            "note": str(item.get("note") or ""),
        })
    data = load_positions()
    for row in data.get("positions", []):
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        stop_loss = numeric(row.get("stop_loss"))
        if not ts_code or stop_loss is None or stop_loss <= 0:
            continue
        rows.append({
            "ts_code": ts_code,
            "name": str(row.get("name") or ""),
            "role": "hold",
            "source_family": "positions",
            "stop_loss": stop_loss,
            "entry_zone_low": None,
            "entry_zone_high": None,
            "target": numeric(row.get("target")),
            "gemini": {},
            "note": "positions.json",
        })
    return rows


def load_gemini_candidates(trade_date: str) -> list[dict[str, Any]]:
    report = latest_opening_scenario_report(trade_date)
    context = load_opening_scenario_context(trade_date)
    rows = report.get("rows")
    if not isinstance(rows, list):
        return []
    candidates: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        trigger = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
        stop_loss = numeric(trigger.get("stop_loss"))
        support_low = numeric(trigger.get("support_low"))
        abort_price = numeric(trigger.get("abort_price"))
        if not ts_code:
            continue
        candidates.append({
            "ts_code": ts_code,
            "name": str(row.get("name") or ""),
            "role": "gemini",
            "source_family": "gemini_scenario",
            "stop_loss": stop_loss,
            "support_low": support_low,
            "abort_price": abort_price,
            "entry_zone_low": None,
            "entry_zone_high": None,
            "target": None,
            "gemini": context.get(ts_code, {}),
            "note": f"opening_scenario:{report.get('phase', '-')}",
        })
    return candidates


def load_market_watch_candidates(trade_date: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for item in load_market_watch_universe(BASE_PATH, trade_date):
        if bool(item.get("post_close_evaluation_only")):
            continue
        ts_code = normalize_ts_code(item.get("ts_code") or item.get("code"))
        if not ts_code:
            continue
        source_family = str(item.get("source_family") or "")
        candidates.append({
            "ts_code": ts_code,
            "name": str(item.get("name") or ""),
            "role": "watch",
            "source_family": source_family,
            "stop_loss": item.get("stop_loss"),
            "support_low": item.get("support_low"),
            "abort_price": item.get("abort_price"),
            "entry_zone_low": item.get("entry_zone_low"),
            "entry_zone_high": item.get("entry_zone_high"),
            "target": item.get("target"),
            "gemini": {},
            "note": str(item.get("note") or ""),
        })
    return candidates


def merge_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    priority = {"hold": 3, "gemini": 2, "watch": 1}
    for row in rows:
        ts_code = str(row.get("ts_code") or "")
        if not ts_code:
            continue
        existing = merged.get(ts_code)
        if existing is None or priority.get(str(row.get("role")), 0) > priority.get(str(existing.get("role")), 0):
            merged[ts_code] = dict(row)
            continue
        for key in ("stop_loss", "support_low", "abort_price", "entry_zone_low", "entry_zone_high", "target"):
            if existing.get(key) is None and row.get(key) is not None:
                existing[key] = row[key]
        row_gemini = row.get("gemini") if isinstance(row.get("gemini"), dict) else {}
        existing_gemini = existing.get("gemini") if isinstance(existing.get("gemini"), dict) else {}
        if row_gemini:
            merged_gemini = dict(existing_gemini)
            merged_gemini.update({key: value for key, value in row_gemini.items() if value not in (None, "", [], {})})
            existing["gemini"] = merged_gemini
    return list(merged.values())


def load_candidates(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rows.extend(load_hold_candidates(trade_date))
    rows.extend(load_gemini_candidates(trade_date))
    rows.extend(load_market_watch_candidates(trade_date))
    return merge_candidates(rows)


def pct_text(value: Any) -> str:
    number = numeric(value)
    return "n/a" if number is None else f"{number:+.2f}%"



def gemini_line(context: dict[str, Any]) -> str:
    if not context:
        return "—"
    semantic = context.get("semantic_action") or context.get("trade_mode") or "-"
    return f"{context.get('scenario_label') or context.get('scenario')} / 下一段 {context.get('most_likely_path') or '-'} / {context.get('phase') or '-'} / 语义 {semantic}"



def event_cooldown_minutes(event_type: str) -> int:
    if event_type in {
        "break_stop_loss", "break_gemini_abort", "break_support_two_bars", "break_support_latest",
        "exit_now_manual", "reduce_or_exit", "reduce_structural",
    }:
        return STOP_COOLDOWN_MINUTES
    if event_type in {
        "gemini_realization_confirmed", "script_limit_up", "script_limit_up_near",
        "target_hit_consider_reduce", "target_hit_fading_reduce",
        "limit_up_sealing_hold", "limit_up_broken_reduce",
    }:
        return REALIZATION_COOLDOWN_MINUTES
    if event_type in {
        "gemini_acceleration_watch", "script_limit_up_broken",
        "weakening_reduce_watch", "momentum_lost_drop",
    }:
        return ACCELERATION_COOLDOWN_MINUTES
    return BREAKOUT_COOLDOWN_MINUTES


def load_push_state() -> dict[str, str]:
    data = read_json(PUSH_STATE_PATH, {})
    return data if isinstance(data, dict) else {}


def save_push_state(state: dict[str, str]) -> None:
    write_json(PUSH_STATE_PATH, state)


def apply_cooldown(events: list[dict[str, Any]], state: dict[str, str]) -> list[dict[str, Any]]:
    ready: list[dict[str, Any]] = []
    now = datetime.now()
    for event in events:
        key = f"{event['ts_code']}|{event['event_type']}"
        event["push_key"] = key
        last_text = state.get(key)
        if last_text:
            try:
                last_dt = datetime.fromisoformat(last_text)
            except ValueError:
                last_dt = None
            if last_dt is not None and (now - last_dt).total_seconds() < event_cooldown_minutes(str(event["event_type"])) * 60:
                event["cooldown_state"] = "cooldown_skip"
                continue
        ready.append(event)
    return ready


def select_push_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    severity_rank = {"risk": 4, "strength": 3, "observe": 2, "breakout": 1}
    type_rank = {
        "break_stop_loss": 7,
        "break_gemini_abort": 7,
        "break_support_two_bars": 6,
        "break_support_latest": 5,
        "script_limit_up_broken": 6,
        "script_limit_up": 6,
        "script_limit_up_near": 5,
        "market_watch_strong_surge": 5,
        "gemini_realization_confirmed": 4,
        "gemini_acceleration_watch": 3,
        "gemini_watch_flat_abnormal_surge": 3,
        "breakout_entry_zone_high": 2,
        "break_entry_zone_low": 2,
        "exit_now_manual": 7,
        "reduce_or_exit": 7,
        "reduce_structural": 6,
        "limit_up_broken_reduce": 6,
        "target_hit_fading_reduce": 5,
        "manual_entry_condition_met": 5,
        "target_hit_consider_reduce": 4,
        "limit_up_sealing_hold": 4,
        "weakening_reduce_watch": 4,
        "breakout_failed_stand_aside": 4,
        "momentum_lost_drop": 3,
        "pullback_holding_watch": 2,
        "kpl_escalated_watch_upgrade": 2,
    }
    by_code: dict[str, dict[str, Any]] = {}
    for event in events:
        current = by_code.get(event["ts_code"])
        if current is None:
            by_code[event["ts_code"]] = event
            continue
        if (severity_rank.get(str(event["severity"]), 0), type_rank.get(str(event["event_type"]), 0)) > (
            severity_rank.get(str(current["severity"]), 0),
            type_rank.get(str(current["event_type"]), 0),
        ):
            by_code[event["ts_code"]] = event
    selected: list[dict[str, Any]] = []
    risk_count = 0
    strength_count = 0
    breakout_count = 0
    for event in sorted(
        by_code.values(),
        key=lambda row: (
            severity_rank.get(str(row["severity"]), 0),
            type_rank.get(str(row["event_type"]), 0),
            numeric(row.get("pct_from_open")) or 0.0,
            numeric(row.get("redball_score")) or 0.0,
        ),
        reverse=True,
    ):
        if len(selected) >= MAX_PUSH_PER_RUN:
            break
        if event["severity"] == "risk":
            if risk_count >= MAX_RISK_PUSH_PER_RUN:
                continue
            risk_count += 1
        elif event["severity"] == "strength":
            if strength_count >= MAX_STRENGTH_PUSH_PER_RUN:
                continue
            strength_count += 1
        elif event["severity"] == "observe":
            strength_count += 1
        elif event["severity"] == "breakout":
            if breakout_count >= MAX_BREAKOUT_PUSH_PER_RUN:
                continue
            breakout_count += 1
        selected.append(event)
    return selected


def apply_alert_state_filter(
    events: list[dict[str, Any]],
    state: dict[str, Any],
    *,
    source: str,
    trade_date: str,
    audit_unmapped: bool,
) -> list[dict[str, Any]]:
    """Drop events whose alert state was already pushed today.

    Mutates ``state`` so subsequent runs (and the opening scenario validator
    sharing the same file) inherit the new transitions. Risk states keep
    their pre-emption behavior — already covered by ``should_push_state_transition``.
    """
    kept: list[dict[str, Any]] = []
    for event in events:
        ts_code = str(event.get("ts_code") or "")
        if not ts_code:
            continue
        next_state = alert_state.classify_sentinel_next_state(event)
        if next_state == alert_state.STATE_NONE:
            if audit_unmapped:
                append_jsonl(unmapped_alert_state_audit_path(trade_date), {
                    "ts": now_iso(),
                    "source": source,
                    "trade_date": str(trade_date or ""),
                    "ts_code": ts_code,
                    "name": str(event.get("name") or ""),
                    "event_type": str(event.get("event_type") or ""),
                    "severity": str(event.get("severity") or ""),
                    "fire_time": str(event.get("fire_time") or ""),
                    "action": "kept_by_legacy_cooldown",
                    "reason": "event_type_not_mapped_to_alert_state",
                })
            kept.append(event)
            continue
        score, band = alert_state.score_sentinel_event(event)
        decision = alert_state.evaluate_transition(
            state,
            ts_code,
            next_state,
            source=source,
            event=str(event.get("event_type") or ""),
            evidence_score=score,
            evidence_band=band,
        )
        if decision["push"]:
            event["alert_state"] = decision
            kept.append(event)
        else:
            event["alert_state"] = decision
            event["suppress_push"] = True
            event["cooldown_state"] = decision["reason"]
    return kept


def event_title(event: dict[str, Any]) -> str:
    if event.get("source_family") == "s7_catalyst_shadow" and event.get("human_track"):
        prefix = {
            "参与观察": "[OBSERVE+]",
            "继续观察": "[OBSERVE=]",
            "放弃观察": "[OBSERVE-]",
        }.get(str(event.get("human_track")), "[OBSERVE]")
        return f"{prefix} {event.get('name') or event['ts_code']} {event['close_at_fire']:.2f}"
    label = {
        "break_stop_loss": "破位",
        "break_gemini_abort": "失守剧本",
        "break_support_two_bars": "失守支撑",
        "break_support_latest": "失守支撑",
        "gemini_realization_confirmed": "剧本兑现",
        "gemini_acceleration_watch": "盘中加速",
        "script_limit_up": "剧本涨停",
        "script_limit_up_near": "临近涨停",
        "script_limit_up_broken": "涨停打开",
        "market_watch_strong_surge": "自选强拉",
        "gemini_watch_flat_abnormal_surge": "空仓异动",
        "breakout_entry_zone_high": "催化突破",
        "break_entry_zone_low": "催化失效",
        "exit_now_manual": "破位离场",
        "reduce_or_exit": "止损确认",
        "reduce_structural": "结构破位",
        "target_hit_consider_reduce": "目标兑现",
        "target_hit_fading_reduce": "冲高回落",
        "limit_up_sealing_hold": "封板持有",
        "limit_up_broken_reduce": "涨停打开",
        "weakening_reduce_watch": "盘中转弱",
        "manual_entry_condition_met": "突破确认",
        "breakout_failed_stand_aside": "突破失败",
        "pullback_holding_watch": "回踩企稳",
        "momentum_lost_drop": "动能消失",
        "kpl_escalated_watch_upgrade": "情绪升级",
        "intraday_strength_confirm": "短脉冲提示",
    }.get(str(event["event_type"]), "紧急")
    return f"[URGENT·{label}] {event.get('name') or event['ts_code']} {event['close_at_fire']:.2f}"


# 中文动作映射: event_type -> (emoji, action_template)
# 模板里 {trigger}/{stop}/{target}/{support}/{abort} 由 event_action_line 填
# 改动语义直接对齐操作手册 (manual_review = 看一眼盘口再动; high_conviction = 标准仓直接执行)
GUIDANCE_ACTION_PLAYBOOK: dict[str, tuple[str, str]] = {
    "exit_now_manual":              ("🛑", "**高风险复核** — 已跌破防守价 {abort}"),
    "reduce_or_exit":               ("🛑", "**风险升级复核** — 已跌破止损 {stop} (连续两次确认)"),
    "reduce_structural":            ("⚠️", "**结构走弱复核** — 收盘价连破支撑 {support}"),
    "target_hit_fading_reduce":     ("💰", "**目标兑现复核** — 触及目标 {target} 后冲高回落"),
    "limit_up_broken_reduce":       ("💰", "**开板异动复核** — 涨停被砸开"),
    "limit_up_sealing_hold":        ("✅", "**继续持有** — 封单实, 板未破"),
    "weakening_reduce_watch":       ("⚠️", "**走弱观察** — 连 3 根棒 < VWAP + 主动买盘弱"),
    "breakout_failed_stand_aside":  ("❌", "**突破失败观察** — 突破后跌回 trigger 下"),
    "momentum_lost_drop":           ("⚠️", "**动能丢失复核** — 动能丢失 (历史 64% 概率继续跌≥2%)"),
    "kpl_escalated_watch_upgrade":  ("📍", "**加进盯盘列表, 不入场** — 等 F4 / F4b 进一步确认"),
    "intraday_strength_confirm":    ("⚡", "**短脉冲观察** — 重点观察 30min 内是否延续上冲"),
    # 以下两条需要按 gate_level / why_not_stronger 细分, 在函数里特判
    "manual_entry_condition_met":   ("🟢", "**突破确认复核** — trigger {trigger} / stop {stop} / target {target}"),
    "target_hit_consider_reduce":   ("⏸️", "**先不动, 等下个 tick** — 触及目标 {target} 但 KPL 缺数据"),
}


def _fmt_price(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number or number == float("inf") or number == float("-inf"):
        return "—"
    return f"{number:.2f}"


def event_action_line(event: dict[str, Any]) -> str:
    """单行中文动作建议, 放在推送 body 最上面。"""
    event_type = str(event.get("event_type") or "")
    gate_level = str(event.get("gate_level") or "")
    why_not = str(event.get("why_not_stronger") or "")

    entry_zone = event.get("entry_zone")
    entry_low = entry_zone[0] if isinstance(entry_zone, (list, tuple)) and len(entry_zone) > 0 else None
    fields = {
        "stop": _fmt_price(event.get("stop_loss")),
        "abort": _fmt_price(event.get("abort_price") or event.get("stop_loss")),
        "support": _fmt_price(event.get("support_low")),
        "target": _fmt_price(event.get("target")),
        "trigger": _fmt_price(event.get("ref_price") or entry_low or event.get("target")),
    }

    template = GUIDANCE_ACTION_PLAYBOOK.get(event_type)
    if template is None:
        return f"- 🔔 **动作**: 人工复核 ({event_type or '未知事件'})"
    emoji, body = template

    # F4 入场: 按 gate + why_not_stronger 细分仓位与依据
    if event_type == "manual_entry_condition_met":
        if gate_level == "high_conviction":
            sub = "**突破确认复核**"
        elif why_not == "kpl_missing_used_fundflow_fallback":
            sub = "**降档确认复核** — KPL 缺, 用 fundflow 兜底"
        elif why_not == "tape_only_no_money_corroboration":
            sub = "**盘面试探观察** — 仅盘面强度, 看是否回踩 trigger 站稳"
        else:
            sub = "**突破确认复核**"
        body = f"{sub} — trigger {fields['trigger']} / stop {fields['stop']} / target {fields['target']}"

    # F2 target_hit_consider_reduce: KPL stale = observe, fresh = manual_review
    if event_type == "target_hit_consider_reduce":
        if gate_level in {"manual_review", "high_conviction"}:
            emoji = "💰"
            body = f"**目标兑现复核** — 触及目标 {fields['target']}, KPL 资金面支持"
        # 否则保持默认 (⏸️ 先不动)

    try:
        body_filled = body.format(**fields)
    except (KeyError, IndexError):
        body_filled = body
    return f"- {emoji} **动作**: {body_filled}"


def event_content(event: dict[str, Any]) -> str:
    gemini = event.get("gemini") if isinstance(event.get("gemini"), dict) else {}
    price_move_label = "开盘后" if event.get("bar_mode") == "minute_window" else "本分钟"
    assist_signal = event.get("assist_signal") if isinstance(event.get("assist_signal"), dict) else {}
    decision_gate = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else {}
    if event.get("source_family") == "s7_catalyst_shadow" and event.get("human_track"):
        gates_passed = event.get("gates_passed") if isinstance(event.get("gates_passed"), list) else []
        gates_failed = event.get("gates_failed") if isinstance(event.get("gates_failed"), list) else []
        return "\n".join([
            f"## {event.get('name') or ''} ({event['ts_code']})",
            f"- 时间: {event['fire_time']}",
            f"- 人工动作: {event.get('human_track')}（仅人工参考，非操作指令）",
            f"- 触发: {event.get('human_reason')}",
            f"- 证据通过: {' / '.join(gates_passed) if gates_passed else '—'}",
            f"- 证据未过: {' / '.join(gates_failed) if gates_failed else '—'}",
            f"- 当前价: {event['close_at_fire']:.2f} ({price_move_label} {pct_text(event.get('pct_from_open'))}; 较上一根 {pct_text(event.get('pct_chg_intra'))})",
            f"- 决策级预测: {decision_gate.get('summary', '—')}",
            f"- 关键位: 止损 {event.get('stop_loss') or '—'} | 区间 {event.get('entry_zone') or '—'} | VWAP {event.get('vwap_at_fire') or '—'}",
            f"- 池子归属: {event.get('role')} <- {event.get('source_family')} (shadow_only_observe 仍生效)",
            f"- 红球: {event.get('redball_band') or '—'}/{event.get('redball_trend') or '—'} (健康分 {event.get('redball_score') or '—'})",
            render_assist_card_block(assist_signal),
            "- 人工边界: 仅人工复核提示；不进交易链路；不构成投资意见。",
        ])
    return "\n".join([
        f"## {event.get('name') or ''} ({event['ts_code']})",
        event_action_line(event),
        f"- 时间: {event['fire_time']}",
        render_assist_card_block(assist_signal),
        f"- 紧急事件: {event['detail']}",
        f"- 当前价: {event['close_at_fire']:.2f} ({price_move_label} {pct_text(event.get('pct_from_open'))}; 较上一根 {pct_text(event.get('pct_chg_intra'))})",
        f"- 决策级预测: {decision_gate.get('summary', '—')}",
        f"- 数据模式: {event.get('bar_mode')}",
        f"- 关键位: 止损 {event.get('stop_loss') or '—'} | 防守 {event.get('support_low') or event.get('abort_price') or '—'} | 区间 {event.get('entry_zone') or '—'} | VWAP {event.get('vwap_at_fire') or '—'}",
        f"- 池子: {event.get('role')} <- {event.get('source_family')}",
        f"- Gemini剧本: {gemini_line(gemini)}",
        f"- S7 shadow: {'有' if event.get('source_family') == 's7_catalyst_shadow' else '—'}",
        f"- 红球: {event.get('redball_band') or '—'}/{event.get('redball_trend') or '—'} (健康分 {event.get('redball_score') or '—'})",
        "- 人工边界: 仅提示人工复核，不进入任何执行链路",
    ])


def render_assist_card_block(signal: dict[str, Any]) -> str:
    evidence = signal.get("evidence") if isinstance(signal.get("evidence"), dict) else {}
    source_chain = evidence.get("source_chain") if isinstance(evidence.get("source_chain"), list) else []
    snapshot_refs = evidence.get("snapshot_refs") if isinstance(evidence.get("snapshot_refs"), list) else []
    source_text = " / ".join(str(item) for item in source_chain) or "missing"
    refs_text = " / ".join(str(item) for item in snapshot_refs) or "missing"
    freshness = evidence.get("data_freshness_sec", "missing")
    fallback = evidence.get("fallback_used", "missing")
    non_trading = evidence.get("non_trading_day", "missing")
    return "\n".join([
        f"- action_class: **{signal.get('action_class', 'INFO')}**",
        f"- freshness: {freshness}s; fallback={fallback}; non_trading_day={non_trading}",
        f"- source_chain: {source_text}",
        f"- expires_at: {signal.get('expires_at', 'missing')}",
        f"- evidence_refs: {refs_text}",
    ])


def validate_no_forbidden(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for value in FORBIDDEN_OUTPUT_VALUES:
        if value in text:
            raise ValueError(f"forbidden output value detected: {value}")
    if contains_soft_forbidden(text):
        raise ValueError("soft forbidden trading phrase detected")


def translator_state_key(event: dict[str, Any], trade_date: str) -> str:
    return f"translator::{event.get('ts_code')}::{trade_date}"


def parse_translator_state(value: str | None) -> dict[str, str]:
    if not value:
        return {}
    if value in {"first_break", "persistent_break"}:
        return {"stop_loss_state": value}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    parsed: dict[str, str] = {}
    for key, item in data.items():
        if isinstance(key, str) and isinstance(item, str):
            parsed[key] = item
    return parsed


def dump_translator_state(data: dict[str, str]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def source_allows_relay_generated_boundaries(event: dict[str, Any]) -> bool:
    return str(event.get("source_family") or "") in {"ths_self_selected", "tata_watch", "market_watch"}


def relay_generation_direction(event: dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type in {"break_stop_loss", "break_entry_zone_low", "fast_drop"} or event.get("severity") == "risk":
        return "risk"
    if event.get("severity") in {"breakout", "strength"}:
        return "bullish"
    return "mixed"


def first_context_row(result: Any, ts_code: str, kind: str) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {"status": "missing", "reason": "fetch_invalid", "ts_code": ts_code, "kind": kind}
    rows = result.get("rows")
    if not isinstance(rows, list):
        return {"status": "missing", "reason": "rows_missing", "ts_code": ts_code, "kind": kind}
    normalized_ts_code = normalize_ts_code(ts_code)
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not row_ts_code or row_ts_code == normalized_ts_code:
            return row
    return {"status": "missing", "reason": "missing_row", "ts_code": ts_code, "kind": kind}


def should_fetch_fundflow_fallback(result: Any, expected_count: int) -> bool:
    if not isinstance(result, dict):
        return True
    rows = result.get("rows")
    if not isinstance(rows, list) or not rows:
        return True
    return len(rows) < expected_count


# ---------------------------------------------------------------------------
# B: 第三层 fundflow fallback - eastmoney fund_flow_minute (evidence-only)
# ---------------------------------------------------------------------------

def em_fundflow_third_fallback_enabled() -> bool:
    raw = os.environ.get(EM_FUNDFLOW_THIRD_FALLBACK_ENV, "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return EM_FUNDFLOW_THIRD_FALLBACK_DEFAULT


def context_row_is_ok(row: Any) -> bool:
    """`first_context_row` 命中真实行时 status 字段会被 normalize 设为 'ok'；
    未命中时返回的合成行 status='missing'。"""
    if not isinstance(row, dict):
        return False
    status = row.get("status")
    if status is None:
        # legacy rows that lacked an explicit status; presence of numeric ts/code is enough
        return bool(row.get("ts_code") or row.get("code"))
    return str(status).lower() == "ok"


def should_use_em_fundflow_third_fallback(kpl_row: Any, fundflow_row: Any) -> bool:
    """Only trigger when BOTH primary (KPL snapshot) and secondary (relay fundflow)
    failed to deliver a real row. Never replaces existing data; merely supplements."""
    if context_row_is_ok(kpl_row):
        return False
    if context_row_is_ok(fundflow_row):
        return False
    return True


def fetch_em_fundflow_minute_evidence(ts_code: str) -> dict[str, Any]:
    """Single-stock evidence wrapper around a-stock-data sidecar's
    eastmoney_fund_flow_minute. Never raises - returns shaped dict in all paths."""
    if not em_fundflow_third_fallback_enabled():
        return {
            "status": "missing",
            "reason": "third_fallback_disabled",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    code6 = normalize_ts_code(ts_code).split(".")[0]
    if not code6:
        return {
            "status": "missing",
            "reason": "empty_ts_code",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    try:
        import yoga_data_port_adapters_a_stock_sidecar as sidecar  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "missing",
            "reason": f"module_unavailable:{type(exc).__name__}",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    try:
        payload = sidecar.eastmoney_fund_flow_minute(code6)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "missing",
            "reason": f"fetch_failed:{type(exc).__name__}",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
            "error_message": str(exc),
        }
    if not isinstance(payload, list) or not payload:
        return {
            "status": "missing",
            "reason": "empty_payload",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    try:
        total_main_net = round(sum(float(item.get("main_net", 0.0) or 0.0) for item in payload), 2)
        latest_row = payload[-1] if isinstance(payload[-1], dict) else {}
        latest_main_net = numeric(latest_row.get("main_net"))
        latest_time = str(latest_row.get("time", ""))
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "missing",
            "reason": f"digest_failed:{type(exc).__name__}",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": len(payload),
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    direction = "flat"
    if total_main_net > 0:
        direction = "inflow"
    elif total_main_net < 0:
        direction = "outflow"
    return {
        "status": "ok",
        "reason": "",
        "source": "eastmoney_fund_flow_minute",
        "ts_code": ts_code,
        "rows_count": len(payload),
        "latest_time": latest_time,
        "latest_main_net": latest_main_net,
        "total_main_net": total_main_net,
        "direction": direction,
    }


def audit_em_fundflow_third_fallback(event: dict[str, Any], evidence: dict[str, Any]) -> None:
    try:
        EM_FUNDFLOW_AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "ts_code": event.get("ts_code"),
            "event_type": event.get("event_type"),
            "source_family": event.get("source_family"),
            "evidence_status": evidence.get("status"),
            "evidence_reason": evidence.get("reason"),
            "rows_count": evidence.get("rows_count"),
            "direction": evidence.get("direction"),
        }
        with EM_FUNDFLOW_AUDIT_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001 - audit must never break the urgent path
        pass


def relay_redball_context_for_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "score": event.get("redball_score"),
        "trend": event.get("redball_trend"),
        "band": event.get("redball_band"),
    }


def market_watch_limit_up_saturated(event: dict[str, Any]) -> bool:
    if event.get("event_type") != "market_watch_strong_surge":
        return False
    relay_context = event.get("relay_context") if isinstance(event.get("relay_context"), dict) else {}
    snapshot = relay_context.get("snapshot") if isinstance(relay_context.get("snapshot"), dict) else {}
    limit_up = numeric(snapshot.get("limit_up"))
    current_price = numeric(snapshot.get("price"))
    if current_price is None:
        current_price = numeric(event.get("close_at_fire"))
    if limit_up is None or limit_up <= 0 or current_price is None:
        return False
    return current_price >= limit_up * 0.998


def attach_relay_guardrails_for_urgent_event(event: dict[str, Any], confidence: float) -> bool:
    if not source_allows_relay_generated_boundaries(event):
        return True
    ts_code = normalize_ts_code(event.get("ts_code"))
    if not ts_code:
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": "missing_ts_code"})
        return False
    try:
        snapshot_result = fetch_relay_snapshot_batch([ts_code])
    except Exception as exc:
        snapshot_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    try:
        kpl_result = fetch_kpl_snapshot_batch([ts_code])
    except Exception as exc:
        kpl_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    try:
        fundflow_result = fetch_relay_fundflow_batch([ts_code]) if should_fetch_fundflow_fallback(kpl_result, 1) else {"status": "missing", "reason": "not_requested", "rows": []}
    except Exception as exc:
        fundflow_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    try:
        kline_5m = fetch_relay_kline(ts_code, klt=5, lmt=48)
    except Exception as exc:
        kline_5m = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    kline_rows = kline_5m.get("rows") if isinstance(kline_5m, dict) and isinstance(kline_5m.get("rows"), list) else []
    snapshot = first_context_row(snapshot_result, ts_code, "snapshot")
    kpl = first_context_row(kpl_result, ts_code, "kpl_snapshot")
    fundflow = first_context_row(fundflow_result, ts_code, "fundflow")
    # B: 第三层 fundflow fallback evidence — 只在 KPL + relay_fundflow 双失时触发，
    # 仅挂在 relay_context 旁路供下游解释/AI prompt 参考；不喂给 generated_ths_boundaries，
    # 不影响 decision_push_gate，不修改 fundflow 本身。
    if should_use_em_fundflow_third_fallback(kpl, fundflow):
        fundflow_em_minute = fetch_em_fundflow_minute_evidence(ts_code)
        audit_em_fundflow_third_fallback(event, fundflow_em_minute)
    else:
        fundflow_em_minute = {
            "status": "missing",
            "reason": "upstream_ok_third_fallback_not_required",
            "source": "eastmoney_fund_flow_minute",
            "ts_code": ts_code,
            "rows_count": 0,
            "latest_time": "",
            "latest_main_net": None,
            "total_main_net": None,
            "direction": "",
        }
    event["relay_context"] = {
        "snapshot": snapshot,
        "snapshot_fetch": snapshot_result,
        "kline_5m": kline_5m,
        "kpl": kpl,
        "kpl_fetch": kpl_result,
        "fundflow": fundflow,
        "fundflow_fetch": fundflow_result,
        "fundflow_em_minute": fundflow_em_minute,
        "redball": relay_redball_context_for_event(event),
    }
    try:
        generated = generated_ths_boundaries(
            relay_generation_direction(event),
            {"close": event.get("close_at_fire"), "sub_event": event.get("event_type")},
            snapshot,
            kline_rows,
            kpl,
        )
    except Exception as exc:
        generated = {
            "allow": False,
            "reason": "relay_generated_boundary_failed",
            "error": type(exc).__name__,
            "boundary_origin": None,
            "trigger_price": None,
            "support_price": None,
            "stop_price": None,
            "target_price": None,
            "boundary_sources": [],
            "boundary_count": 0,
            "has_closed_5min_source": False,
        }
    event["generated_boundaries"] = generated
    if generated.get("allow") is not True:
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": str(generated.get("reason") or "relay_generated_boundary_blocked")})
        return False
    if market_watch_limit_up_saturated(event):
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": "limit_up_already_saturated"})
        return False
    support_price = numeric(generated.get("support_price"))
    trigger_price = numeric(generated.get("trigger_price"))
    stop_price = numeric(generated.get("stop_price"))
    target_price = numeric(generated.get("target_price"))
    if support_price is not None and support_price > 0 and trigger_price is not None and trigger_price > 0:
        event["entry_zone"] = [support_price, trigger_price]
        event["support_low"] = support_price
        event["ref_price"] = trigger_price
    if stop_price is not None and stop_price > 0:
        event["stop_loss"] = stop_price
    if target_price is not None and target_price > 0:
        event["target"] = target_price
    return True


def translator_cooldown_elapsed(event: dict[str, Any], stored: dict[str, str]) -> bool:
    first_fire_time = stored.get("first_fire_time")
    if not first_fire_time:
        return True
    try:
        current_dt = datetime.fromisoformat(iso_from_fire_time(str(event.get("fire_time") or "")))
        first_dt = datetime.fromisoformat(iso_from_fire_time(first_fire_time))
    except ValueError:
        return False
    return (current_dt - first_dt).total_seconds() >= STOP_COOLDOWN_MINUTES * 60


def apply_catalyst_shadow_translation(event: dict[str, Any], trade_date: str, state: dict[str, str]) -> None:
    if event.get("source_family") != "s7_catalyst_shadow":
        return
    if not catalyst_bool_env(os.environ.get, CATALYST_TRANSLATOR_ENV):
        return
    try:
        key = translator_state_key(event, trade_date)
        stored = parse_translator_state(state.get(key))
        previous_state = {}
        if stored.get("stop_loss_state") == "persistent_break":
            previous_state = {"catalyst_shadow|" + str(event.get("ts_code")) + "|" + trade_date: {"stop_loss_state": "persistent_break"}}
        elif stored.get("stop_loss_state") == "first_break" and translator_cooldown_elapsed(event, stored):
            previous_state = {"catalyst_shadow|" + str(event.get("ts_code")) + "|" + trade_date: {"stop_loss_state": "first_break"}}
        decision = decide_catalyst_shadow_action(event, trade_date, previous_state)
        event["human_track"] = decision["human_track"]
        event["gates_passed"] = decision["gates_passed"]
        event["gates_failed"] = decision["gates_failed"]
        event["action_decision_enabled"] = decision["enabled"]
        event["human_reason"] = decision["human_reason"]
        event["detail"] = decision["human_reason"]
        event["severity"] = "risk" if decision["action_class"] == "MANUAL_CONFIRM" else "breakout"
        event["manual_action_required_override"] = decision["action_class"] == "MANUAL_CONFIRM"
        event["confidence_override"] = decision["confidence"]
        event["action_class_override"] = decision["action_class"]
        event["severity_override"] = decision["severity"]
        event["suppress_push"] = decision["suppress_push"]
        if event.get("event_type") == "break_stop_loss":
            first_fire_time = stored.get("first_fire_time") or str(event.get("fire_time") or "")
            next_state = {
                "stop_loss_state": "first_break" if decision["human_track"] == "继续观察" else "persistent_break",
                "first_fire_time": first_fire_time,
                "last_fire_time": str(event.get("fire_time") or ""),
            }
            state[key] = dump_translator_state(next_state)
    except Exception as exc:
        append_jsonl(TRANSLATOR_AUDIT_LOG, {
            "generated_at": now_iso(),
            "trade_date": trade_date,
            "ts_code": event.get("ts_code"),
            "source_family": event.get("source_family"),
            "error_type": type(exc).__name__,
            "message": str(exc),
            "fallback": "original_sentinel_behavior",
        })


def push_events(events: list[dict[str, Any]], state: dict[str, str], alert_state_payload: dict[str, Any]) -> int:
    pushed = 0
    for event in events:
        if event.get(A_PLAN_BLOCKED_REASON_KEY):
            continue
        if event.get("suppress_push"):
            continue
        confidence = numeric(event.get("confidence_override"))
        if confidence is None:
            confidence = confidence_for_event(event)
        if source_allows_relay_generated_boundaries(event):
            if not isinstance(event.get("decision_push_gate"), dict) and not attach_relay_guardrails_for_urgent_event(event, confidence):
                continue
            verdict = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else urgent_decision_verdict(event, confidence)
            event["decision_push_gate"] = verdict
        else:
            verdict = urgent_decision_verdict(event, confidence)
            event["decision_push_gate"] = verdict
        if not bool(verdict["allow"]):
            continue
        title = event_title(event)
        content = event_content(event)
        validate_no_forbidden({"title": title, "content": content})
        ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
        if ok:
            event["pushed"] = True
            decision = event.get("alert_state") if isinstance(event.get("alert_state"), dict) else {}
            alert_state.mark_transition_pushed(
                alert_state_payload,
                str(event.get("ts_code") or ""),
                str(decision.get("state") or ""),
            )
            state[str(event["push_key"])] = datetime.now().isoformat(timespec="seconds")
            pushed += 1
    return pushed


def attach_push_decision_gate(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ready: list[dict[str, Any]] = []
    for event in events:
        confidence = numeric(event.get("confidence_override"))
        if confidence is None:
            confidence = confidence_for_event(event)
        if source_allows_relay_generated_boundaries(event):
            if not attach_relay_guardrails_for_urgent_event(event, confidence):
                continue
            verdict = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else urgent_decision_verdict(event, confidence)
        else:
            verdict = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"] = verdict
        if not bool(verdict["allow"]):
            continue
        ready.append(event)
    return ready


def build_urgent_assist_signal(event: dict[str, Any], trade_date: str, evidence_path: Path) -> dict[str, Any]:
    action_class = "MANUAL_CONFIRM" if event.get("severity") == "risk" else "WATCH"
    if event.get("action_class_override") in {"WATCH", "MANUAL_CONFIRM", "RISK_BLOCK"}:
        action_class = str(event.get("action_class_override"))
    fire_time = str(event.get("fire_time") or "")
    signal = {
        "ts_event": iso_from_fire_time(fire_time),
        "ts_emit": datetime.now().isoformat(timespec="seconds"),
        "trading_day": trade_date.replace("-", ""),
        "session_phase": session_phase_from_fire_time(fire_time),
        "symbol": str(event.get("ts_code") or ""),
        "name": str(event.get("name") or ""),
        "current_price": event.get("close_at_fire"),
        "change_pct": event.get("pct_from_open"),
        "module": "urgent_sentinel",
        "action_class": action_class,
        "severity": int(event.get("severity_override")) if event.get("severity_override") is not None else (2 if action_class == "MANUAL_CONFIRM" else 1),
        "confidence": float(event.get("confidence_override")) if event.get("confidence_override") is not None else confidence_for_event(event),
        "reason_code": f"urgent_{event.get('event_type')}",
        "human_reason": str(event.get("detail") or "盘中急迫事件触发人工复核")[:80],
        "evidence": {
            "data_freshness_sec": freshness_seconds(fire_time),
            "source_chain": source_chain_for_event(event),
            "fallback_used": event.get("bar_mode") == "latest_snapshot",
            "non_trading_day": not is_trading_day(trade_date.replace("-", "")),
            "snapshot_refs": [str(evidence_path)],
            "evidence_present": {
                "human_track": event.get("human_track"),
                "gates_passed": event.get("gates_passed", []),
                "gates_failed": event.get("gates_failed", []),
            },
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_fire_time(fire_time, 5),
        "manual_action_required": bool(event.get("manual_action_required_override")) if event.get("manual_action_required_override") is not None else (action_class == "MANUAL_CONFIRM"),
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = build_signal_id(signal)
    return signal


def route_urgent_assist_events(events: list[dict[str, Any]], trade_date: str, output_path: Path, state: dict[str, str]) -> set[str]:
    raw_signals: list[dict[str, Any]] = []
    event_by_id: dict[str, dict[str, Any]] = {}
    for event in events:
        apply_catalyst_shadow_translation(event, trade_date, state)
        signal = build_urgent_assist_signal(event, trade_date, output_path)
        event["assist_signal"] = signal
        raw_signals.append(signal)
        event_by_id[str(signal["signal_id"])] = event
    decision: FreshnessDecision = {
        "trading_day": trade_date.replace("-", ""),
        "is_trading_day": is_trading_day(trade_date.replace("-", "")),
        "max_freshness_sec": 180,
        "fallback_used": False,
        "reason": "urgent_sentinel_push_gate",
    }
    result = route_signals(raw_signals, decision, output_path)
    ids = accepted_signal_ids(result)
    for signal_id, event in event_by_id.items():
        event["assist_gate_status"] = "accepted" if signal_id in ids else "blocked"
    return ids


def source_chain_for_event(event: dict[str, Any]) -> list[str]:
    chain = [f"{event.get('bar_mode', 'unknown')}@{event.get('fire_time', '')}"]
    source_family = str(event.get("source_family") or "")
    if source_family:
        chain.append(f"candidate_source@{source_family}")
    if event.get("redball_band"):
        chain.append("kpl_redball_context")
    if isinstance(event.get("gemini"), dict) and event["gemini"]:
        chain.append("gemini_script_context")
    return chain


def confidence_for_event(event: dict[str, Any]) -> float:
    if event.get("event_type") in {"break_stop_loss", "break_gemini_abort"}:
        return 0.8
    if event.get("event_type") in {"script_limit_up", "script_limit_up_broken"}:
        return 0.78
    if event.get("event_type") in {"break_support_two_bars", "break_support_latest"}:
        return 0.72
    if event.get("event_type") in {"gemini_realization_confirmed", "script_limit_up_near"}:
        return 0.7
    if event.get("event_type") == "market_watch_strong_surge":
        return 0.72
    if event.get("event_type") == "gemini_acceleration_watch":
        return 0.66
    return 0.62


def iso_from_fire_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").isoformat(timespec="seconds")
        except ValueError:
            return datetime.now().isoformat(timespec="seconds")


def expires_at_from_fire_time(value: str, minutes: int) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        event_dt = datetime.now()
    return (event_dt + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def freshness_seconds(value: str) -> int:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        return 10**9
    return max(0, int((datetime.now() - event_dt).total_seconds()))


def session_phase_from_fire_time(value: str) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        return "after_close"
    hhmm = event_dt.hour * 100 + event_dt.minute
    if hhmm < 925:
        return "pre_open"
    if hhmm < 930:
        return "call_auction"
    if hhmm <= 1130:
        return "am"
    if hhmm < 1300:
        return "noon"
    if hhmm <= 1500:
        return "pm"
    return "after_close"


def recent_heartbeat_failures() -> int:
    if not HEARTBEAT_PATH.exists():
        return 0
    rows = []
    for line in HEARTBEAT_PATH.read_text(encoding="utf-8").splitlines()[-FAILURE_ALERT_THRESHOLD:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return sum(1 for row in rows if not row.get("ok"))


def push_failure_if_needed(heartbeat: dict[str, Any], state: dict[str, str]) -> bool:
    if heartbeat.get("ok"):
        return False
    if recent_heartbeat_failures() < FAILURE_ALERT_THRESHOLD:
        return False
    key = f"{heartbeat['date']}|urgent_sentinel_failure"
    if key in state:
        return False
    assist_signal = build_failure_assist_signal(heartbeat)
    assist_path = ASSIST_DIR / f"urgent_sentinel_failure_assist_{heartbeat['date']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
    decision: FreshnessDecision = {
        "trading_day": str(heartbeat["date"]).replace("-", ""),
        "is_trading_day": is_trading_day(str(heartbeat["date"]).replace("-", "")),
        "max_freshness_sec": 90,
        "fallback_used": False,
        "reason": "urgent_sentinel_failure_push_gate",
    }
    result = route_signals([assist_signal], decision, assist_path)
    if str(assist_signal["signal_id"]) not in accepted_signal_ids(result):
        return False
    title = "[URGENT·哨兵失联] 紧急事件哨兵连续失败"
    content = (
        f"## 紧急事件哨兵连续失败\n\n"
        f"{render_assist_card_block(assist_signal)}\n"
        f"- 日期: {heartbeat['date']}\n"
        f"- 连续失败阈值: {FAILURE_ALERT_THRESHOLD}\n"
        f"- 本轮错误: {heartbeat.get('errors')}\n"
        f"- 人工边界: 仅提示人工复核，不自动交易\n"
    )
    ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
    if ok:
        state[key] = datetime.now().isoformat(timespec="seconds")
    return bool(ok)


def build_failure_assist_signal(heartbeat: dict[str, Any]) -> dict[str, Any]:
    event_time = datetime.now().isoformat(timespec="seconds")
    trade_date = str(heartbeat.get("date") or datetime.now().strftime("%Y%m%d")).replace("-", "")
    signal = {
        "ts_event": event_time,
        "ts_emit": event_time,
        "trading_day": trade_date,
        "session_phase": session_phase_from_fire_time(event_time),
        "symbol": "system",
        "name": "紧急哨兵故障",
        "current_price": None,
        "change_pct": None,
        "module": "urgent_sentinel",
        "action_class": "RISK_BLOCK",
        "severity": 4,
        "confidence": 1.0,
        "reason_code": "sentinel_heartbeat_failure",
        "human_reason": "紧急事件哨兵连续失败",
        "evidence": {
            "data_freshness_sec": 0,
            "source_chain": ["urgent_sentinel_heartbeat", "scheduler_heartbeat"],
            "fallback_used": True,
            "non_trading_day": not is_trading_day(trade_date),
            "snapshot_refs": [str(HEARTBEAT_PATH)],
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_fire_time(event_time, 5),
        "manual_action_required": True,
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = build_signal_id(signal)
    return signal


# --------------------------------------------------------------------------
# snapshot-driven guidance detection (F1-F6 via yoga_intraday_guidance_engine)
# --------------------------------------------------------------------------


def guidance_engine_state_path(trade_date: str) -> Path:
    return URGENT_DIR / f"guidance_engine_state_{trade_date}.json"


def load_guidance_engine_state(trade_date: str) -> dict[str, dict[str, Any]]:
    data = read_json(guidance_engine_state_path(trade_date), {})
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, dict)}


def save_guidance_engine_state(trade_date: str, state: dict[str, dict[str, Any]]) -> None:
    write_json(guidance_engine_state_path(trade_date), state)


def guidance_severity(detection: dict[str, Any]) -> str:
    action = str(detection.get("guidance_action") or "")
    override = GUIDANCE_SEVERITY_OVERRIDES.get(action)
    if override:
        return override
    return "risk" if str(detection.get("direction")) == "risk" else "strength"


def detect_guidance_events(
    candidate: dict[str, Any],
    snapshot: dict[str, Any],
    kline_rows: list[dict[str, Any]],
    kpl: dict[str, Any],
    fundflow: dict[str, Any],
    code_state: dict[str, Any],
    now: datetime,
) -> list[dict[str, Any]]:
    detections: list[dict[str, Any]] = []
    role = str(candidate.get("role") or "watch")
    if role in {"hold", "gemini"}:
        for detection in (
            guidance_engine.detect_hold_defense(candidate, snapshot, kline_rows, code_state, now),
            guidance_engine.detect_hold_realization(candidate, snapshot, kpl, kline_rows, now),
            guidance_engine.detect_hold_deterioration(candidate, snapshot, kpl, kline_rows, now),
        ):
            if detection:
                detections.append(detection)
        return detections
    boundaries: dict[str, Any] = {"allow": False, "reason": "source_not_eligible"}
    if source_allows_relay_generated_boundaries(candidate):
        closed = guidance_engine.closed_5m_rows(kline_rows, now=now)
        alert_close = closed[-1].get("close") if closed else None
        try:
            boundaries = generated_ths_boundaries(
                "bullish",
                {"close": alert_close, "sub_event": "guidance_watch_breakout"},
                snapshot,
                kline_rows,
                kpl,
                now=now,
            )
        except Exception as exc:
            boundaries = {"allow": False, "reason": f"boundary_failed:{type(exc).__name__}"}
    for detection in (
        guidance_engine.detect_watch_breakout(candidate, snapshot, kpl, fundflow, kline_rows, boundaries, now, code_state),
        guidance_engine.detect_watch_pullback(candidate, snapshot, kpl, kline_rows, boundaries, now),
        guidance_engine.detect_kpl_escalation(candidate, snapshot, now, code_state),
        # 改动2: F4b 不依赖闭合棒, 抓盘面强度直接确认 (prior>=1 池)
        guidance_engine.detect_intraday_strength(candidate, snapshot, kpl, fundflow, kline_rows, now, code_state),
    ):
        if detection:
            detections.append(detection)
    return detections


def make_guidance_event(
    candidate: dict[str, Any],
    detection: dict[str, Any],
    snapshot: dict[str, Any],
    gate_level: str,
    why_not_stronger: str,
    prior: int,
    zone: str,
    forbidden: list[str],
    freshness: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "ts_code": candidate["ts_code"],
        "name": candidate.get("name", ""),
        "role": candidate.get("role", "watch"),
        "source_family": candidate.get("source_family", ""),
        "fire_time": now.isoformat(timespec="seconds"),
        "event_type": str(detection.get("guidance_action") or ""),
        "severity": guidance_severity(detection),
        "detail": str(detection.get("why_now") or ""),
        "bar_mode": "snapshot_poll",
        "signal_family": str(detection.get("signal_family") or ""),
        "gate_level": gate_level,
        "why_not_stronger": why_not_stronger,
        "prior_level": prior,
        "session_zone": zone,
        "forbidden_zones": list(forbidden),
        "freshness": dict(freshness),
        "evidence_sources": list(detection.get("evidence_sources") or []),
        "ref_price": numeric(detection.get("trigger_price"))
        or numeric(detection.get("stop_price"))
        or numeric(detection.get("target_price"))
        or numeric(detection.get("support_price")),
        "close_at_fire": numeric(snapshot.get("price")) or 0.0,
        "vol_burst_ratio": None,
        "pct_from_open": guidance_engine.compute_pct(snapshot),
        "pct_chg_intra": None,
        "vwap_at_fire": numeric(detection.get("vwap_at_guidance"))
        if detection.get("vwap_at_guidance") is not None
        else guidance_engine.compute_vwap(snapshot),
        "redball_band": None,
        "redball_score": None,
        "redball_trend": None,
        "gemini": candidate.get("gemini") or {},
        "entry_zone": [candidate.get("entry_zone_low"), candidate.get("entry_zone_high")],
        "stop_loss": numeric(detection.get("stop_price")) if detection.get("stop_price") is not None else candidate.get("stop_loss"),
        "support_low": numeric(detection.get("support_price")) if detection.get("support_price") is not None else candidate.get("support_low"),
        "abort_price": candidate.get("abort_price"),
        "target": numeric(detection.get("target_price")) if detection.get("target_price") is not None else candidate.get("target"),
        "source_trade_date": candidate.get("source_trade_date"),
        "confidence_override": numeric(detection.get("confidence")),
        "pushed": False,
        "cooldown_state": "new",
        "push_key": "",
    }


def guidance_record_for_event(
    event: dict[str, Any],
    detection: dict[str, Any],
    snapshot: dict[str, Any],
    trade_date: str,
    now: datetime,
) -> dict[str, Any] | None:
    price = numeric(snapshot.get("price"))
    if price is None or price <= 0:
        return None
    try:
        return guidance_recorder.build_guidance_record(
            trade_date=trade_date,
            ts_code=str(event["ts_code"]),
            name=str(event.get("name") or ""),
            role=str(event.get("role") or ""),
            source_family=str(event.get("source_family") or ""),
            signal_family=str(detection.get("signal_family") or ""),
            guidance_action=str(detection.get("guidance_action") or ""),
            gate_level=str(event.get("gate_level") or "observe"),
            direction=str(detection.get("direction") or "neutral"),
            confidence=numeric(detection.get("confidence")),
            price_at_guidance=price,
            why_now=str(detection.get("why_now") or ""),
            why_not_stronger=str(event.get("why_not_stronger") or ""),
            trigger_price=numeric(detection.get("trigger_price")),
            support_price=numeric(detection.get("support_price")),
            stop_price=numeric(detection.get("stop_price")),
            target_price=numeric(detection.get("target_price")),
            boundary_sources=list(detection.get("boundary_sources") or []),
            vwap_at_guidance=numeric(event.get("vwap_at_fire")),
            pct_at_guidance=numeric(event.get("pct_from_open")),
            limit_headroom_pct=numeric(detection.get("limit_headroom_pct")),
            evidence_sources=list(detection.get("evidence_sources") or []),
            freshness=dict(event.get("freshness") or {}),
            prior={
                "prior_level": event.get("prior_level"),
                "session_zone": event.get("session_zone"),
                "forbidden_zones": list(event.get("forbidden_zones") or []),
            },
            now=now,
        )
    except guidance_recorder.GuidanceRecordError:
        return None


def guidance_delivery(event: dict[str, Any]) -> dict[str, Any]:
    if event.get("pushed"):
        return {"pushed": True, "suppressed_reason": ""}
    blocked_reason = event.get(A_PLAN_BLOCKED_REASON_KEY)
    if blocked_reason:
        return {"pushed": False, "suppressed_reason": str(blocked_reason)}
    if str(event.get("gate_level") or "") not in GUIDANCE_PUSHABLE_GATE_LEVELS:
        return {"pushed": False, "suppressed_reason": "gate_level_observe"}
    if event.get("cooldown_state") == "cooldown_skip":
        return {"pushed": False, "suppressed_reason": "cooldown"}
    if event.get("suppress_push"):
        return {"pushed": False, "suppressed_reason": f"alert_state:{event.get('cooldown_state')}"}
    gate = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else {}
    if gate and not gate.get("allow"):
        return {"pushed": False, "suppressed_reason": f"decision_gate:{gate.get('reason') or 'blocked'}"}
    if event.get("assist_gate_status") == "blocked":
        return {"pushed": False, "suppressed_reason": "assist_gate_blocked"}
    if event.get("selected_for_push"):
        return {"pushed": False, "suppressed_reason": "push_not_executed_or_failed"}
    return {"pushed": False, "suppressed_reason": "not_selected_for_push"}


def run_once(args: argparse.Namespace) -> dict[str, Any]:
    trade_date = normalize_date(str(args.date))
    current_trade_date = normalize_date("today")
    cutoff = cutoff_timestamp(trade_date, str(args.cutoff_time or ""))
    now_moment = cutoff.to_pydatetime() if str(args.cutoff_time or "") else datetime.now()
    zone = guidance_engine.session_zone(now_moment)
    state = load_push_state()
    engine_state = load_guidance_engine_state(trade_date)
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    heartbeat: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "date": trade_date,
        "cutoff": cutoff.isoformat(),
        "session_zone": zone,
        "ok": True,
        "candidate_count": 0,
        "scanned_count": 0,
        "event_count": 0,
        "push_candidate_count": 0,
        "pushed_count": 0,
        "snapshot_stale_count": 0,
        "guidance_recorded_count": 0,
        "errors": [],
    }
    all_events: list[dict[str, Any]] = []
    guidance_entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    try:
        heartbeat["a_plan_guard"] = a_plan_guard_result(
            trade_date,
            should_mutate=bool(args.write) or bool(args.push),
            current_trade_date=current_trade_date,
        )
        candidates = load_candidates(trade_date)
        heartbeat["candidate_count"] = len(candidates)
        ts_codes = [str(row["ts_code"]) for row in candidates]
        try:
            snapshot_result = fetch_relay_snapshot_batch(ts_codes)
        except Exception as exc:
            snapshot_result = {"status": "missing", "reason": "fetch_failed", "rows": []}
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "snapshot_batch"})
        try:
            kpl_result = fetch_kpl_snapshot_batch(ts_codes)
        except Exception as exc:
            kpl_result = {"status": "missing", "reason": "fetch_failed", "rows": []}
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "kpl_batch"})
        if str(kpl_result.get("status") or "") != "ok":
            heartbeat["errors"].append({
                "type": "KplBatchUnavailable",
                "message": str(kpl_result.get("reason") or "status_not_ok"),
                "scope": "kpl_batch",
                "status": str(kpl_result.get("status") or ""),
            })
        try:
            fundflow_result = fetch_relay_fundflow_batch(ts_codes) if should_fetch_fundflow_fallback(kpl_result, len(ts_codes)) else {"status": "missing", "reason": "not_requested", "rows": []}
        except Exception as exc:
            fundflow_result = {"status": "missing", "reason": "fetch_failed", "rows": []}
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "fundflow_batch"})
        if not str(args.cutoff_time or ""):
            # relay stamps ts at response time; re-anchor so snapshot age is not negative
            now_moment = datetime.now()
            zone = guidance_engine.session_zone(now_moment)
            heartbeat["session_zone"] = zone
        for candidate in candidates:
            try:
                ts_code = str(candidate["ts_code"])
                snapshot = first_context_row(snapshot_result, ts_code, "snapshot")
                if not guidance_engine.snapshot_is_fresh(snapshot, now_moment):
                    heartbeat["snapshot_stale_count"] += 1
                    continue
                kpl = first_context_row(kpl_result, ts_code, "kpl_snapshot")
                fundflow = first_context_row(fundflow_result, ts_code, "fundflow")
                try:
                    kline_5m = fetch_relay_kline(ts_code, klt=5, lmt=48)
                except Exception as exc:
                    kline_5m = {"status": "missing", "reason": f"fetch_failed:{type(exc).__name__}", "rows": []}
                kline_rows = kline_5m.get("rows") if isinstance(kline_5m, dict) and isinstance(kline_5m.get("rows"), list) else []
                heartbeat["scanned_count"] += 1
                code_state = engine_state.setdefault(ts_code, {})
                detections = detect_guidance_events(candidate, snapshot, kline_rows, kpl, fundflow, code_state, now_moment)
                if not detections:
                    continue
                freshness = guidance_engine.freshness_report(snapshot, kline_rows, kpl, now_moment)
                for detection in detections:
                    prior = guidance_engine.effective_prior(candidate, detection)
                    forbidden = guidance_engine.forbidden_zones(detection, freshness, zone, prior, candidate)
                    gate_level, gate_why = guidance_engine.assign_gate_level(detection, prior, freshness, forbidden)
                    why_not_stronger = gate_why or str(detection.get("why_not_stronger") or "")
                    event = make_guidance_event(
                        candidate,
                        detection,
                        snapshot,
                        gate_level,
                        why_not_stronger,
                        prior,
                        zone,
                        forbidden,
                        freshness,
                        now_moment,
                    )
                    all_events.append(event)
                    record = guidance_record_for_event(event, detection, snapshot, trade_date, now_moment)
                    if record is not None:
                        event["guidance_id"] = record["guidance_id"]
                        guidance_entries.append((event, record))
            except Exception as exc:
                heartbeat["errors"].append({
                    "ts_code": candidate.get("ts_code"),
                    "type": type(exc).__name__,
                    "message": str(exc),
                })
        heartbeat["event_count"] = len(all_events)
        if heartbeat["candidate_count"] > 0 and heartbeat["scanned_count"] == 0:
            heartbeat["ok"] = False
            heartbeat["errors"].append({
                "type": "NoFreshSnapshots",
                "message": "candidate pool was non-empty but no stock had a fresh snapshot",
            })
        pushable_events = [
            event for event in all_events
            if str(event.get("gate_level") or "") in GUIDANCE_PUSHABLE_GATE_LEVELS
        ]
        ready_events = apply_cooldown(pushable_events, state)
        decision_ready_events = attach_push_decision_gate(ready_events)
        alert_state_payload = alert_state.load_alert_state(trade_date)
        state_ready_events = apply_alert_state_filter(
            decision_ready_events,
            alert_state_payload,
            source="intraday_urgent_sentinel",
            trade_date=trade_date,
            audit_unmapped=bool(args.write) or bool(args.push),
        )
        push_events_selected = select_push_events(state_ready_events)
        heartbeat["push_candidate_count"] = len(push_events_selected)
        a_plan_audit = a_plan_apply_filter(push_events_selected, trade_date)
        heartbeat["a_plan_filter"] = a_plan_audit
        accepted_assist_ids: set[str] = set()
        if bool(args.write) or bool(args.push):
            assist_path = ASSIST_DIR / f"urgent_sentinel_assist_{trade_date}_{run_stamp}.jsonl"
            accepted_assist_ids = route_urgent_assist_events(push_events_selected, trade_date, assist_path, state)
        if bool(args.push):
            routed_events = [
                event for event in push_events_selected
                if str((event.get("assist_signal") or {}).get("signal_id")) in accepted_assist_ids
                and not event.get(A_PLAN_BLOCKED_REASON_KEY)
            ]
            heartbeat["pushed_count"] = push_events(routed_events, state, alert_state_payload)
            heartbeat["a_plan_ledger"] = a_plan_append_pushed_events_to_ledger(routed_events, trade_date)
        if bool(args.write) or bool(args.push):
            alert_state.save_alert_state(alert_state_payload, writer="intraday_urgent_sentinel")
        for event in push_events_selected:
            event["selected_for_push"] = True
    except Exception as exc:
        heartbeat["ok"] = False
        heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc)})

    if bool(args.write) or bool(args.push):
        try:
            records = []
            for event, record in guidance_entries:
                record["delivery"] = guidance_delivery(event)
                records.append(record)
            if records:
                guidance_path = guidance_recorder.append_records(records, trade_date)
                heartbeat["guidance_recorded_count"] = len(records)
                heartbeat["guidance_path"] = str(guidance_path)
        except Exception as exc:
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "guidance_recorder"})
        try:
            save_guidance_engine_state(trade_date, engine_state)
        except Exception as exc:
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "guidance_engine_state"})
    if bool(args.write):
        output_path = URGENT_DIR / f"urgent_{trade_date}_{run_stamp}.jsonl"
        for event in all_events:
            append_jsonl(output_path, event)
        append_jsonl(HEARTBEAT_PATH, heartbeat)
        append_jsonl(LOG_PATH, heartbeat)
        heartbeat["output_path"] = str(output_path)
    if bool(args.push):
        push_failure_if_needed(heartbeat, state)
    if bool(args.write) or bool(args.push):
        save_push_state(state)
    return heartbeat


def main() -> None:
    args = parse_args()
    heartbeat = run_once(args)
    print(json.dumps(heartbeat, ensure_ascii=False, indent=2, default=str))
    if not heartbeat.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
