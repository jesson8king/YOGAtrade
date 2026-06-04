#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Decision-grade push gate for read-only monitoring modules."""

from __future__ import annotations

import math
from typing import Any, TypedDict

DECISION_MIN_CONFIDENCE = 0.70
DECISION_ACTIONS = {"enter", "add", "exit", "reduce", "drop", "hold", "watch"}
BULLISH_ACTIONS = {"enter", "add", "hold"}
RISK_ACTIONS = {"exit", "reduce", "drop"}
BULLISH_EVENTS = {
    "hit_limit_up",
    "touch_target",
    "fast_rise",
    "script_limit_up",
    "script_limit_up_near",
    "gemini_realization_confirmed",
    "breakout_entry_zone_high",
}
RISK_EVENTS = {
    "hit_limit_down",
    "break_stop_loss",
    "fast_drop",
    "limit_up_broken",
    "script_limit_up_broken",
    "break_gemini_abort",
    "break_support_two_bars",
    "break_support_latest",
    "break_entry_zone_low",
}


class DecisionPushVerdict(TypedDict):
    allow: bool
    reason: str
    confidence: float | None
    direction: str
    current_price: float | None
    trigger_price: float | None
    support_price: float | None
    resistance_price: float | None
    stop_price: float | None
    target_price: float | None
    boundary_count: int
    boundary_sources: list[str]
    summary: str


def safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def action_direction(action: str) -> str:
    if action in BULLISH_ACTIONS:
        return "bullish"
    if action in RISK_ACTIONS:
        return "risk"
    return "mixed"


def event_direction(event_type: str) -> str:
    if event_type in BULLISH_EVENTS:
        return "bullish"
    if event_type in RISK_EVENTS:
        return "risk"
    return "mixed"


def first_price(*values: tuple[str, Any]) -> float | None:
    for _, value in values:
        number = safe_float(value)
        if number is not None and number > 0:
            return number
    return None


def first_source(*values: tuple[str, Any]) -> str:
    for source, value in values:
        number = safe_float(value)
        if number is not None and number > 0:
            return source
    return ""


def unique_sources(*sources: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for source in sources:
        if source and source not in seen:
            seen.add(source)
            result.append(source)
    return result


def verdict_summary(verdict: DecisionPushVerdict) -> str:
    direction_text = {
        "bullish": "偏进攻",
        "risk": "偏防守",
        "mixed": "方向不明",
    }.get(verdict["direction"], "方向不明")
    confidence = verdict["confidence"]
    conf_text = "n/a" if confidence is None else f"{confidence:.2f}"
    parts = [
        f"预测: {direction_text}; 概率 {conf_text}",
        f"触发价 {price_text(verdict['trigger_price'])}",
        f"支撑 {price_text(verdict['support_price'])}",
        f"压力 {price_text(verdict['resistance_price'])}",
        f"止损/失效 {price_text(verdict['stop_price'])}",
        f"目标 {price_text(verdict['target_price'])}",
    ]
    return "；".join(parts)


def price_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def final_verdict(
    confidence: float | None,
    min_confidence: float,
    direction: str,
    current_price: float | None,
    trigger_price: float | None,
    support_price: float | None,
    resistance_price: float | None,
    stop_price: float | None,
    target_price: float | None,
    boundary_sources: list[str],
) -> DecisionPushVerdict:
    count = len(boundary_sources)
    allow = True
    reason = "decision_grade"
    threshold = max(DECISION_MIN_CONFIDENCE, min_confidence)
    if confidence is None or confidence < threshold:
        allow = False
        reason = "confidence_below_decision_grade"
    elif direction == "mixed":
        allow = False
        reason = "direction_not_clear"
    elif current_price is None:
        allow = False
        reason = "missing_current_price"
    elif count < 2:
        allow = False
        reason = "price_boundaries_incomplete"
    verdict: DecisionPushVerdict = {
        "allow": allow,
        "reason": reason,
        "confidence": confidence,
        "direction": direction,
        "current_price": current_price,
        "trigger_price": trigger_price,
        "support_price": support_price,
        "resistance_price": resistance_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "boundary_count": count,
        "boundary_sources": boundary_sources,
        "summary": "",
    }
    verdict["summary"] = verdict_summary(verdict)
    return verdict


def intraday_decision_verdict(record: dict[str, Any], min_conf: float) -> DecisionPushVerdict:
    alert = record.get("alert") if isinstance(record.get("alert"), dict) else {}
    watch_item = record.get("watch_item") if isinstance(record.get("watch_item"), dict) else {}
    diagnosis = record.get("diagnosis") if isinstance(record.get("diagnosis"), dict) else {}
    window = record.get("window_summary") if isinstance(record.get("window_summary"), dict) else {}
    extra = alert.get("extra") if isinstance(alert.get("extra"), dict) else {}
    action = str(diagnosis.get("action") or "").lower()
    confidence = safe_float(diagnosis.get("confidence"))
    direction = action_direction(action)
    sub_event = str(alert.get("sub_event") or "")
    if not action and direction == "mixed":
        direction = event_direction(sub_event)
    trigger_candidates = (("event_ref", extra.get("ref_price")), ("limit_price", extra.get("limit_price")), ("buy_price", watch_item.get("buy_price")))
    support_candidates = (("support_low", watch_item.get("support_low")), ("entry_zone_low", watch_item.get("entry_zone_low")))
    resistance_candidates = (("entry_zone_high", watch_item.get("entry_zone_high")), ("target", watch_item.get("target")), ("limit_price", extra.get("limit_price")))
    stop_candidates = (("stop_loss", watch_item.get("stop_loss")), ("abort_price", watch_item.get("abort_price")), ("entry_zone_low", watch_item.get("entry_zone_low")))
    target_candidates = (("target", watch_item.get("target")), ("limit_price", extra.get("limit_price")))
    trigger_price = first_price(*trigger_candidates)
    support_price = first_price(*support_candidates)
    resistance_price = first_price(*resistance_candidates)
    stop_price = first_price(*stop_candidates)
    target_price = first_price(*target_candidates)
    boundary_sources = unique_sources(
        first_source(*trigger_candidates),
        first_source(*support_candidates),
        first_source(*resistance_candidates),
        first_source(*stop_candidates),
        first_source(*target_candidates),
    )
    return final_verdict(
        confidence,
        min_conf,
        direction,
        first_price(("current_price", alert.get("close"))),
        trigger_price,
        support_price,
        resistance_price,
        stop_price,
        target_price,
        boundary_sources,
    )


def urgent_decision_verdict(event: dict[str, Any], confidence: float) -> DecisionPushVerdict:
    event_type = str(event.get("event_type") or "")
    direction = event_direction(event_type)
    if direction == "mixed":
        direction = "risk" if event.get("severity") == "risk" else "bullish" if event.get("severity") in {"breakout", "strength"} else "mixed"
    entry_zone = event.get("entry_zone") if isinstance(event.get("entry_zone"), list) else []
    entry_low = entry_zone[0] if len(entry_zone) > 0 else None
    entry_high = entry_zone[1] if len(entry_zone) > 1 else None
    trigger_candidates = (("event_ref", event.get("ref_price")),)
    support_candidates = (("support_low", event.get("support_low")), ("abort_price", event.get("abort_price")), ("entry_zone_low", entry_low), ("vwap", event.get("vwap_at_fire")))
    resistance_candidates = (("entry_zone_high", entry_high), ("target", event.get("target")))
    stop_candidates = (("stop_loss", event.get("stop_loss")), ("abort_price", event.get("abort_price")), ("entry_zone_low", entry_low))
    target_candidates = (("target", event.get("target")),)
    trigger_price = first_price(*trigger_candidates)
    support_price = first_price(*support_candidates)
    resistance_price = first_price(*resistance_candidates)
    stop_price = first_price(*stop_candidates)
    target_price = first_price(*target_candidates)
    boundary_sources = unique_sources(
        first_source(*trigger_candidates),
        first_source(*support_candidates),
        first_source(*resistance_candidates),
        first_source(*stop_candidates),
        first_source(*target_candidates),
    )
    return final_verdict(
        confidence,
        DECISION_MIN_CONFIDENCE,
        direction,
        first_price(("current_price", event.get("close_at_fire"))),
        trigger_price,
        support_price,
        resistance_price,
        stop_price,
        target_price,
        boundary_sources,
    )
