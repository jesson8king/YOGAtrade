#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Assist-only catalyst shadow action translator."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypedDict


ENABLED_ENV = "CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED"
SOFT_FORBIDDEN_TEXT = ("买入", "卖出", "建仓", "加仓", "止盈", "清仓", "满仓")


class CatalystShadowDecision(TypedDict):
    enabled: bool
    human_track: str
    action_class: str
    severity: int
    confidence: float
    human_reason: str
    gates_passed: list[str]
    gates_failed: list[str]
    state_key: str
    suppress_push: bool


def bool_env(getter: Any, key: str) -> bool:
    value = getter(key, "0")
    return str(value).strip() in {"1", "true", "True", "YES", "yes"}


def signal_age_days(trading_day: str, source_trade_date: str) -> int | None:
    try:
        current = datetime.strptime(trading_day, "%Y%m%d")
        source = datetime.strptime(source_trade_date, "%Y%m%d")
    except ValueError:
        return None
    return (current - source).days


def state_key_for_event(event: dict[str, Any], trading_day: str) -> str:
    return f"catalyst_shadow|{event.get('ts_code') or ''}|{trading_day}"


def contains_soft_forbidden(text: str) -> bool:
    return any(token in text for token in SOFT_FORBIDDEN_TEXT)


def fallback_decision(event: dict[str, Any], trading_day: str) -> CatalystShadowDecision:
    action_class = "MANUAL_CONFIRM" if event.get("severity") == "risk" else "WATCH"
    return {
        "enabled": False,
        "human_track": "继续观察",
        "action_class": action_class,
        "severity": 2 if action_class == "MANUAL_CONFIRM" else 1,
        "confidence": 0.62 if action_class == "MANUAL_CONFIRM" else 0.5,
        "human_reason": str(event.get("detail") or "盘中急迫事件触发人工复核")[:80],
        "gates_passed": [],
        "gates_failed": [],
        "state_key": state_key_for_event(event, trading_day),
        "suppress_push": False,
    }


def decide(
    event: dict[str, Any],
    trading_day: str,
    state: dict[str, Any],
) -> CatalystShadowDecision:
    source_family = str(event.get("source_family") or "")
    if source_family != "s7_catalyst_shadow":
        return fallback_decision(event, trading_day)

    state_key = state_key_for_event(event, trading_day)
    close_at_fire = float(event.get("close_at_fire") or 0.0)
    stop_loss = float(event.get("stop_loss") or 0.0) if event.get("stop_loss") is not None else None
    entry_zone = event.get("entry_zone") if isinstance(event.get("entry_zone"), list) else []
    entry_high = float(entry_zone[1]) if len(entry_zone) >= 2 and entry_zone[1] is not None else None
    redball_band = str(event.get("redball_band") or "")
    vol_burst_ratio = float(event.get("vol_burst_ratio") or 0.0)
    source_trade_date = str(event.get("source_trade_date") or "")
    age_days = signal_age_days(trading_day, source_trade_date)
    event_type = str(event.get("event_type") or "")

    gates_passed: list[str] = []
    gates_failed: list[str] = []

    if event_type == "breakout_entry_zone_high" and entry_high is not None and close_at_fire > entry_high:
        gates_passed.append("G1_breakout_above_entry_high")
    elif event_type == "breakout_entry_zone_high":
        gates_failed.append("G1_breakout_above_entry_high")

    if vol_burst_ratio >= 2.5:
        gates_passed.append("G2_vol_burst_ge_2_5x")
    else:
        gates_failed.append("G2_vol_burst_ge_2_5x")

    if redball_band != "weak" and age_days is not None and age_days <= 1:
        gates_passed.append("G3_redball_not_weak_and_age_le_1")
    else:
        gates_failed.append("G3_redball_not_weak_and_age_le_1")

    previous_state = state.get(state_key) if isinstance(state.get(state_key), dict) else {}
    if event_type == "breakout_entry_zone_high":
        if len(gates_failed) == 0:
            return {
                "enabled": True,
                "human_track": "参与观察",
                "action_class": "MANUAL_CONFIRM",
                "severity": 2,
                "confidence": 0.62,
                "human_reason": "catalyst shadow 转强:放量上破区间",
                "gates_passed": gates_passed,
                "gates_failed": gates_failed,
                "state_key": state_key,
                "suppress_push": False,
            }
        return {
            "enabled": True,
            "human_track": "继续观察",
            "action_class": "WATCH",
            "severity": 1,
            "confidence": 0.50,
            "human_reason": "shadow 转强证据不足:keep observing",
            "gates_passed": gates_passed,
            "gates_failed": gates_failed,
            "state_key": state_key,
            "suppress_push": True,
        }

    if event_type == "break_entry_zone_low":
        return {
            "enabled": True,
            "human_track": "继续观察",
            "action_class": "WATCH",
            "severity": 1,
            "confidence": 0.50,
            "human_reason": "shadow 放量跌破区间下沿:keep observing",
            "gates_passed": gates_passed,
            "gates_failed": gates_failed,
            "state_key": state_key,
            "suppress_push": True,
        }

    if event_type == "break_stop_loss":
        first_break = previous_state.get("stop_loss_state") not in {"first_break", "persistent_break"}
        fast_fail = (
            first_break
            and (
                (vol_burst_ratio >= 2.5 and age_days is not None and age_days <= 1)
                or redball_band == "weak"
            )
        )
        if first_break and not fast_fail:
            return {
                "enabled": True,
                "human_track": "继续观察",
                "action_class": "WATCH",
                "severity": 1,
                "confidence": 0.55,
                "human_reason": "shadow 跌破止损首次:keep observing",
                "gates_passed": gates_passed,
                "gates_failed": gates_failed,
                "state_key": state_key,
                "suppress_push": True,
            }
        if fast_fail:
            reason = "shadow 放量跌破止损:从池中剔除" if vol_burst_ratio >= 2.5 else "shadow 跌破止损叠加大盘弱:从池中剔除"
        else:
            reason = "shadow 持续跌破止损 >30min:从池中剔除"
        return {
            "enabled": True,
            "human_track": "放弃观察",
            "action_class": "MANUAL_CONFIRM",
            "severity": 2,
            "confidence": 0.72,
            "human_reason": reason,
            "gates_passed": gates_passed,
            "gates_failed": gates_failed,
            "state_key": state_key,
            "suppress_push": False,
        }

    return fallback_decision(event, trading_day)
