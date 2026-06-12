#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared intraday alert state machine.

Read-only side car shared by ``yoga_opening_scenario_validator`` and
``yoga_intraday_urgent_sentinel``. Centralizes:

- Per-symbol per-day alert state (with rolling history).
- Evidence quality scoring (high/medium/negative weights).
- State transition / push gating (so two scripts do not double push).
- Critical risk pre-emption: risk states always break cooldown.

This module never decides BUY/SELL and never calls LLM/strategy paths.
Callers stay responsible for actually emitting Server酱/微信 messages; this
module only answers "is the current state worth pushing?".
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
ALERT_STATE_DIR = BASE_PATH / "track" / "alert_state"
SCHEMA_VERSION = "alert_state_v2"
ALERT_STATE_WRITER_MODULES: dict[str, str] = {
    "opening_scenario_validator": "yoga_opening_scenario_validator",
    "intraday_urgent_sentinel": "yoga_intraday_urgent_sentinel",
}
ALERT_STATE_WRITERS: frozenset[str] = frozenset(ALERT_STATE_WRITER_MODULES)

# ----- state ranking ---------------------------------------------------------

STATE_NONE = "none"
STATE_WATCH_REPAIR = "watch_repair"
STATE_REPAIR_CONFIRMED = "repair_confirmed"
STATE_REALIZATION_CONFIRMED = "realization_confirmed"
STATE_ACCELERATION_WATCH = "acceleration_watch"
STATE_EXHAUSTION_WATCH = "exhaustion_watch"
STATE_RISK_WARNING = "risk_warning"
STATE_RISK_CONFIRMED = "risk_confirmed"

STATE_PRIORITY: dict[str, int] = {
    STATE_NONE: 0,
    STATE_WATCH_REPAIR: 1,
    STATE_REPAIR_CONFIRMED: 2,
    STATE_REALIZATION_CONFIRMED: 3,
    STATE_ACCELERATION_WATCH: 4,
    # Review-only pullback state; it is deliberately not pushable on first entry.
    STATE_EXHAUSTION_WATCH: 2,
    STATE_RISK_WARNING: 5,
    STATE_RISK_CONFIRMED: 6,
}

RISK_STATES: frozenset[str] = frozenset({STATE_RISK_WARNING, STATE_RISK_CONFIRMED})
PUSHABLE_FIRST_ENTRY: frozenset[str] = frozenset({
    STATE_REPAIR_CONFIRMED,
    STATE_REALIZATION_CONFIRMED,
    STATE_ACCELERATION_WATCH,
    STATE_RISK_WARNING,
    STATE_RISK_CONFIRMED,
})

# Cooldown defaults (minutes). Risk states still respect a tiny cooldown to
# avoid hammering the same code within the same minute; but the priority gate
# above can still break them.
DEFAULT_COOLDOWN_MINUTES: dict[str, int] = {
    STATE_WATCH_REPAIR: 30,
    STATE_REPAIR_CONFIRMED: 45,
    STATE_REALIZATION_CONFIRMED: 60,
    STATE_ACCELERATION_WATCH: 45,
    STATE_EXHAUSTION_WATCH: 30,
    STATE_RISK_WARNING: 15,
    STATE_RISK_CONFIRMED: 15,
}

# Push levels for downstream routing. The two scripts can map these to their
# own senders (push_wechat vs urgent_push_wechat) without changing this module.
PUSH_LEVEL_INFO = "INFO"
PUSH_LEVEL_WATCH = "WATCH"
PUSH_LEVEL_URGENT = "URGENT"
PUSH_LEVEL_REVIEW = "REVIEW"

STATE_PUSH_LEVEL: dict[str, str] = {
    STATE_WATCH_REPAIR: PUSH_LEVEL_INFO,
    STATE_REPAIR_CONFIRMED: PUSH_LEVEL_WATCH,
    STATE_REALIZATION_CONFIRMED: PUSH_LEVEL_WATCH,
    STATE_ACCELERATION_WATCH: PUSH_LEVEL_URGENT,
    STATE_EXHAUSTION_WATCH: PUSH_LEVEL_REVIEW,
    STATE_RISK_WARNING: PUSH_LEVEL_URGENT,
    STATE_RISK_CONFIRMED: PUSH_LEVEL_URGENT,
}

EVIDENCE_BAND_LOW = "low"
EVIDENCE_BAND_MEDIUM = "medium"
EVIDENCE_BAND_HIGH = "high"

# Sentinel event_type -> proposed state (only the strong tracking branch).
SENTINEL_EVENT_TO_STATE: dict[str, str] = {
    "gemini_realization_confirmed": STATE_REALIZATION_CONFIRMED,
    "gemini_acceleration_watch": STATE_ACCELERATION_WATCH,
    "script_limit_up": STATE_ACCELERATION_WATCH,
    "script_limit_up_near": STATE_REALIZATION_CONFIRMED,
    "script_limit_up_broken": STATE_RISK_WARNING,
    "market_watch_strong_surge": STATE_ACCELERATION_WATCH,
    "breakout_entry_zone_high": STATE_REPAIR_CONFIRMED,
    "break_entry_zone_low": STATE_RISK_WARNING,
    "break_stop_loss": STATE_RISK_CONFIRMED,
    "break_gemini_abort": STATE_RISK_CONFIRMED,
    "break_support_two_bars": STATE_RISK_CONFIRMED,
    "break_support_latest": STATE_RISK_WARNING,
    # intraday guidance families (F1-F6, snapshot-driven sentinel)
    "exit_now_manual": STATE_RISK_CONFIRMED,
    "reduce_or_exit": STATE_RISK_CONFIRMED,
    "reduce_structural": STATE_RISK_CONFIRMED,
    "target_hit_consider_reduce": STATE_REALIZATION_CONFIRMED,
    "target_hit_fading_reduce": STATE_REALIZATION_CONFIRMED,
    "limit_up_sealing_hold": STATE_ACCELERATION_WATCH,
    "limit_up_broken_reduce": STATE_RISK_WARNING,
    "weakening_reduce_watch": STATE_RISK_WARNING,
    "manual_entry_condition_met": STATE_REPAIR_CONFIRMED,
    "breakout_failed_stand_aside": STATE_RISK_WARNING,
    "momentum_lost_drop": STATE_RISK_WARNING,
}


# ----- path / IO -------------------------------------------------------------


def alert_state_path(trade_date: str) -> Path:
    return ALERT_STATE_DIR / f"strong_alert_state_{trade_date}.json"


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _empty_state(trade_date: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "date": str(trade_date),
        "updated_at": _now_iso(),
        "symbols": {},
    }


def load_alert_state(trade_date: str) -> dict[str, Any]:
    path = alert_state_path(trade_date)
    if not path.exists():
        return _empty_state(trade_date)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_state(trade_date)
    if not isinstance(data, dict):
        return _empty_state(trade_date)
    if str(data.get("date") or "") != str(trade_date):
        # Different trading day on disk -> ignore (read-only side car never
        # overwrites a stale neighbour file silently here; caller writes back
        # to the correct path).
        return _empty_state(trade_date)
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("symbols", {})
    return data


def _calling_module_identity() -> tuple[str, str]:
    frame = inspect.currentframe()
    if frame is None or frame.f_back is None or frame.f_back.f_back is None:
        return "", ""
    caller = frame.f_back.f_back
    return (
        str(caller.f_globals.get("__name__") or ""),
        Path(str(caller.f_code.co_filename or "")).stem,
    )


def assert_alert_state_writer(writer: str, caller_module: str, caller_file_stem: str) -> None:
    expected_module = ALERT_STATE_WRITER_MODULES.get(writer)
    if expected_module is None:
        raise PermissionError(
            "strong_alert_state writer is not allowed: "
            f"writer={writer!r}, allowed={sorted(ALERT_STATE_WRITERS)!r}"
        )
    if caller_module != expected_module and caller_file_stem != expected_module:
        raise PermissionError(
            "strong_alert_state caller does not match writer: "
            f"writer={writer!r}, caller={caller_module!r}, "
            f"caller_file={caller_file_stem!r}, expected={expected_module!r}"
        )


def save_alert_state(state: Mapping[str, Any], *, writer: str) -> None:
    """Persist strong alert state from the approved writer module file only."""
    caller_module, caller_file_stem = _calling_module_identity()
    assert_alert_state_writer(writer, caller_module, caller_file_stem)
    trade_date = str(state.get("date") or "")
    if not trade_date:
        raise ValueError("alert_state missing 'date'")
    path = alert_state_path(trade_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(state)
    payload["updated_at"] = _now_iso()
    payload["schema_version"] = SCHEMA_VERSION
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


# ----- evidence scoring ------------------------------------------------------


HIGH_WEIGHT = 18
MEDIUM_WEIGHT = 9
NEGATIVE_WEIGHT = -20

HIGH_WEIGHT_REASON_KEYS: frozenset[str] = frozenset({
    "latest_above_vwap_supports_A",
    "volume_confirms_dominant_attack_evidence",
    "kpl_redball_health_supports_A",
    "above_resistance_keeps_continuation_live",
    "持仓目标位兑现确认",
    "Gemini剧本兑现确认",
    "持仓剧本兑现确认",
    "盘中加速确认",
})
MEDIUM_WEIGHT_REASON_KEYS: frozenset[str] = frozenset({
    "last_window_repair_momentum",
    "intraday_recovery_from_low_reduces_breakdown_certainty",
    "kpl_redball_mixed_keeps_forecast_probabilistic",
    "near_support_keeps_repair_or_range_live",
    "观察池强势兑现确认",
})
NEGATIVE_REASON_KEYS: frozenset[str] = frozenset({
    "latest_below_vwap_pressures_C",
    "below_support_keeps_breakdown_risk_high",
    "abort_trigger_area_has_been_touched",
    "stop_loss_area_has_been_touched",
    "kpl_redball_health_pressures_C",
    "volume_confirms_dominant_breakdown_evidence",
    "drawdown_from_opening_high_warns_against_A",
})

HIGH_WEIGHT_EVIDENCE_TYPES: frozenset[str] = frozenset({
    "price_above_resistance",
    "attack_price_touched",
    "above_vwap",
})
NEGATIVE_EVIDENCE_TYPES: frozenset[str] = frozenset({
    "below_vwap",
    "below_stop_loss",
    "below_support",
    "abort_price_touched",
})


def _band_for_score(score: int) -> str:
    if score >= 60:
        return EVIDENCE_BAND_HIGH
    if score >= 30:
        return EVIDENCE_BAND_MEDIUM
    return EVIDENCE_BAND_LOW


def score_validator_row(row: Mapping[str, Any]) -> tuple[int, str]:
    """Score a row produced by yoga_opening_scenario_validator.evaluate_one."""
    score = 0
    if str(row.get("scenario") or "") == "A":
        score += HIGH_WEIGHT
    forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
    if str(forecast.get("most_likely_path") or "") == "A":
        score += HIGH_WEIGHT
    probabilities = forecast.get("heuristic_probabilities") if isinstance(forecast.get("heuristic_probabilities"), dict) else {}
    try:
        prob_a = float(probabilities.get("A") or 0.0)
    except (TypeError, ValueError):
        prob_a = 0.0
    try:
        score_a = float(row.get("score_A") or 0.0)
    except (TypeError, ValueError):
        score_a = 0.0
    if prob_a >= 0.56 or score_a >= 0.6:
        score += HIGH_WEIGHT
    elif prob_a >= 0.5 or score_a >= 0.5:
        score += MEDIUM_WEIGHT
    evidence = row.get("evidence") if isinstance(row.get("evidence"), list) else []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        etype = str(item.get("type") or "")
        if etype in HIGH_WEIGHT_EVIDENCE_TYPES:
            score += HIGH_WEIGHT
        elif etype in NEGATIVE_EVIDENCE_TYPES:
            score += NEGATIVE_WEIGHT
    reasons = forecast.get("reasons") if isinstance(forecast.get("reasons"), list) else []
    for reason in reasons:
        text = str(reason)
        if text in HIGH_WEIGHT_REASON_KEYS:
            score += HIGH_WEIGHT
        elif text in MEDIUM_WEIGHT_REASON_KEYS:
            score += MEDIUM_WEIGHT
        elif text in NEGATIVE_REASON_KEYS:
            score += NEGATIVE_WEIGHT
    redball = row.get("kpl_redball") if isinstance(row.get("kpl_redball"), dict) else {}
    try:
        health = float(redball.get("health_score") or 0.0)
    except (TypeError, ValueError):
        health = 0.0
    if health >= 70:
        score += HIGH_WEIGHT
    elif health >= 60:
        score += MEDIUM_WEIGHT
    elif 0 < health < 40:
        score += NEGATIVE_WEIGHT // 2
    # Clamp 0..100 for human reading.
    if score < 0:
        score = 0
    elif score > 100:
        score = 100
    return score, _band_for_score(score)


def score_sentinel_event(event: Mapping[str, Any]) -> tuple[int, str]:
    """Score a sentinel event payload produced by detect_events / detect_latest_risk_events."""
    score = 0
    severity = str(event.get("severity") or "")
    event_type = str(event.get("event_type") or "")
    if severity == "risk":
        # Risk events are intrinsically high quality evidence about risk.
        score += HIGH_WEIGHT * 2
    elif severity == "strength":
        score += HIGH_WEIGHT
    elif severity == "breakout":
        score += MEDIUM_WEIGHT
    if event_type in {
        "gemini_realization_confirmed",
        "gemini_acceleration_watch",
        "script_limit_up",
        "script_limit_up_near",
        "script_limit_up_broken",
    }:
        score += HIGH_WEIGHT
    try:
        vol_burst = float(event.get("vol_burst_ratio") or 0.0)
    except (TypeError, ValueError):
        vol_burst = 0.0
    if vol_burst >= 2.0:
        score += MEDIUM_WEIGHT
    try:
        redball_score = float(event.get("redball_score") or 0.0)
    except (TypeError, ValueError):
        redball_score = 0.0
    if redball_score >= 70:
        score += HIGH_WEIGHT
    elif redball_score >= 60:
        score += MEDIUM_WEIGHT
    redband = str(event.get("redball_band") or "")
    if redband == "weak":
        score += NEGATIVE_WEIGHT // 2
    bar_mode = str(event.get("bar_mode") or "")
    if bar_mode == "latest_snapshot":
        # Latest-snapshot fallback carries lower certainty than a closed-minute
        # window confirmation.
        score = max(0, score - MEDIUM_WEIGHT)
    if score < 0:
        score = 0
    elif score > 100:
        score = 100
    return score, _band_for_score(score)


# ----- state classification --------------------------------------------------


def classify_validator_next_state(row: Mapping[str, Any]) -> str:
    """Pick the V2 state that best describes a validator row."""
    scenario = str(row.get("scenario") or "")
    forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
    most_likely = str(forecast.get("most_likely_path") or "")
    if scenario in {"C", "CONFLICT"} or most_likely == "C":
        # Distinguish "we already hit defense" vs "we are leaning C".
        evidence = row.get("evidence") if isinstance(row.get("evidence"), list) else []
        evidence_types = {str(item.get("type")) for item in evidence if isinstance(item, dict)}
        if {"below_stop_loss", "abort_price_touched"} & evidence_types:
            return STATE_RISK_CONFIRMED
        if scenario == "C":
            return STATE_RISK_CONFIRMED
        return STATE_RISK_WARNING
    if scenario == "A":
        return STATE_REALIZATION_CONFIRMED
    if scenario == "B" and most_likely == "A":
        # Strong repair signal -> repair_confirmed. Otherwise just watch_repair.
        try:
            score_a = float(row.get("score_A") or 0.0)
        except (TypeError, ValueError):
            score_a = 0.0
        probabilities = forecast.get("heuristic_probabilities") if isinstance(forecast.get("heuristic_probabilities"), dict) else {}
        try:
            prob_a = float(probabilities.get("A") or 0.0)
        except (TypeError, ValueError):
            prob_a = 0.0
        if score_a >= 0.55 or prob_a >= 0.56:
            return STATE_REPAIR_CONFIRMED
        return STATE_WATCH_REPAIR
    return STATE_NONE


def classify_sentinel_next_state(event: Mapping[str, Any]) -> str:
    """Pick the V2 state that best describes a sentinel event."""
    event_type = str(event.get("event_type") or "")
    return SENTINEL_EVENT_TO_STATE.get(event_type, STATE_NONE)


# ----- transition / push gating ---------------------------------------------


def _parse_iso(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _is_cooldown_active(symbol_state: Mapping[str, Any], next_state: str, now: dt.datetime) -> bool:
    cooldowns = symbol_state.get("cooldowns") if isinstance(symbol_state.get("cooldowns"), Mapping) else {}
    until = _parse_iso(cooldowns.get(next_state))
    if until is None:
        return False
    return now < until


def should_push_state_transition(
    symbol_state: Mapping[str, Any] | None,
    next_state: str,
    *,
    now: dt.datetime | None = None,
) -> tuple[bool, str]:
    """Decide whether a state transition should fire a new push.

    Implements the rules in the task brief:
      1. First time entering a pushable state -> push.
      2. Same-state repeat -> do not push.
      3. Low -> high transition -> push.
      4. High -> low fall back -> do not push unless the new state is a risk.
      5. Risk states pre-empt cooldown.
    """
    if next_state == STATE_NONE:
        return False, "next_state_is_none"
    if next_state not in PUSHABLE_FIRST_ENTRY:
        return False, "state_not_in_pushable_set"
    now = now or dt.datetime.now()
    previous_state = STATE_NONE
    last_pushed_state = STATE_NONE
    if isinstance(symbol_state, Mapping):
        previous_state = str(symbol_state.get("current_state") or STATE_NONE)
        last_pushed_state = str(symbol_state.get("last_pushed_state") or STATE_NONE)
    next_rank = STATE_PRIORITY.get(next_state, 0)
    pushed_rank = STATE_PRIORITY.get(last_pushed_state, 0)
    previous_rank = STATE_PRIORITY.get(previous_state, 0)
    cooldown_active = _is_cooldown_active(symbol_state or {}, next_state, now)

    # Risk pre-emption: always allow push when escalating into risk states,
    # except when we've already pushed *exactly* this risk state recently.
    if next_state in RISK_STATES:
        if next_state == last_pushed_state and cooldown_active:
            return False, "risk_same_state_within_cooldown"
        return True, "risk_state_breaks_cooldown"

    if next_state == last_pushed_state:
        return False, "duplicate_state_already_pushed"
    if cooldown_active:
        return False, "cooldown_active"
    if next_rank > pushed_rank and next_rank >= previous_rank:
        return True, "state_upgrade"
    if last_pushed_state == STATE_NONE and previous_state == STATE_NONE:
        return True, "first_entry"
    return False, "no_upgrade"


def update_symbol_alert_state(
    state: dict[str, Any],
    ts_code: str,
    *,
    next_state: str,
    source: str,
    event: str,
    evidence_score: int,
    evidence_band: str,
    pushed: bool,
    reason: str,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Mutate ``state`` in place to record a (possibly pushed) transition."""
    if next_state == STATE_NONE:
        return state
    now = now or dt.datetime.now()
    now_iso = now.isoformat(timespec="seconds")
    symbols = state.setdefault("symbols", {})
    symbol = symbols.setdefault(ts_code, {
        "current_state": STATE_NONE,
        "last_pushed_state": STATE_NONE,
        "last_push_at": "",
        "last_source": "",
        "last_event": "",
        "evidence_score": 0,
        "evidence_level": EVIDENCE_BAND_LOW,
        "cooldowns": {},
        "history": [],
    })
    previous_state = str(symbol.get("current_state") or STATE_NONE)
    symbol["current_state"] = next_state
    symbol["evidence_score"] = int(evidence_score)
    symbol["evidence_level"] = evidence_band
    symbol["last_source"] = source
    symbol["last_event"] = event
    if pushed:
        symbol["last_pushed_state"] = next_state
        symbol["last_push_at"] = now_iso
        cooldown_minutes = DEFAULT_COOLDOWN_MINUTES.get(next_state, 30)
        cooldowns = symbol.setdefault("cooldowns", {})
        cooldowns[next_state] = (now + dt.timedelta(minutes=cooldown_minutes)).isoformat(timespec="seconds")
    history = symbol.setdefault("history", [])
    history.append({
        "time": now_iso,
        "source": source,
        "event": event,
        "from": previous_state,
        "to": next_state,
        "pushed": bool(pushed),
        "evidence_score": int(evidence_score),
        "evidence_level": evidence_band,
        "reason": reason,
    })
    # Cap history so the file does not grow unbounded across a long session.
    if len(history) > 32:
        del history[: len(history) - 32]
    return state


def push_level_for_state(state: str) -> str:
    return STATE_PUSH_LEVEL.get(state, PUSH_LEVEL_INFO)


def evaluate_transition(
    state: dict[str, Any],
    ts_code: str,
    next_state: str,
    *,
    source: str,
    event: str,
    evidence_score: int,
    evidence_band: str,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """One-stop helper: decide push, then update state in place.

    Returns a decision dict with ``push`` (bool), ``reason`` (str), and
    ``push_level`` (str) so callers can route to the appropriate sender.
    """
    symbol_state = (state.get("symbols") or {}).get(ts_code)
    push, reason = should_push_state_transition(symbol_state, next_state, now=now)
    update_symbol_alert_state(
        state,
        ts_code,
        next_state=next_state,
        source=source,
        event=event,
        evidence_score=evidence_score,
        evidence_band=evidence_band,
        pushed=False,
        reason=reason,
        now=now,
    )
    return {
        "push": push,
        "reason": reason,
        "push_level": push_level_for_state(next_state),
        "state": next_state,
        "evidence_score": int(evidence_score),
        "evidence_level": evidence_band,
    }


def mark_transition_pushed(
    state: dict[str, Any],
    ts_code: str,
    pushed_state: str,
    *,
    now: dt.datetime | None = None,
) -> None:
    """Mark a transition as pushed only after the caller confirms delivery."""
    if pushed_state == STATE_NONE:
        return
    now = now or dt.datetime.now()
    symbol = (state.get("symbols") or {}).get(ts_code)
    if not isinstance(symbol, dict):
        return
    now_iso = now.isoformat(timespec="seconds")
    symbol["last_pushed_state"] = pushed_state
    symbol["last_push_at"] = now_iso
    cooldown_minutes = DEFAULT_COOLDOWN_MINUTES.get(pushed_state, 30)
    cooldowns = symbol.setdefault("cooldowns", {})
    cooldowns[pushed_state] = (now + dt.timedelta(minutes=cooldown_minutes)).isoformat(timespec="seconds")


__all__ = [
    "ALERT_STATE_DIR",
    "ALERT_STATE_WRITER_MODULES",
    "ALERT_STATE_WRITERS",
    "alert_state_path",
    "assert_alert_state_writer",
    "load_alert_state",
    "save_alert_state",
    "score_validator_row",
    "score_sentinel_event",
    "classify_validator_next_state",
    "classify_sentinel_next_state",
    "should_push_state_transition",
    "update_symbol_alert_state",
    "evaluate_transition",
    "mark_transition_pushed",
    "push_level_for_state",
    "STATE_NONE",
    "STATE_WATCH_REPAIR",
    "STATE_REPAIR_CONFIRMED",
    "STATE_REALIZATION_CONFIRMED",
    "STATE_ACCELERATION_WATCH",
    "STATE_EXHAUSTION_WATCH",
    "STATE_RISK_WARNING",
    "STATE_RISK_CONFIRMED",
    "STATE_PRIORITY",
    "RISK_STATES",
    "PUSHABLE_FIRST_ENTRY",
    "PUSH_LEVEL_INFO",
    "PUSH_LEVEL_WATCH",
    "PUSH_LEVEL_URGENT",
    "PUSH_LEVEL_REVIEW",
    "DEFAULT_COOLDOWN_MINUTES",
    "EVIDENCE_BAND_LOW",
    "EVIDENCE_BAND_MEDIUM",
    "EVIDENCE_BAND_HIGH",
]
