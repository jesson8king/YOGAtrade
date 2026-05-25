#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Freshness gate for production-assist manual decision signals."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from jaeger_core import is_trading_day


ActionClass = Literal["WATCH", "MANUAL_CONFIRM", "REJECT", "RISK_BLOCK", "INFO"]


class FreshnessDecision(TypedDict):
    trading_day: str
    is_trading_day: bool
    max_freshness_sec: int
    fallback_used: bool
    reason: str


def build_freshness_decision(
    trading_day: str,
    max_freshness_sec: int,
    fallback_used: bool,
) -> FreshnessDecision:
    normalized_day = trading_day.replace("-", "")
    return {
        "trading_day": normalized_day,
        "is_trading_day": is_trading_day(normalized_day),
        "max_freshness_sec": max_freshness_sec,
        "fallback_used": fallback_used,
        "reason": "configured",
    }


def apply_freshness_gate(signal: dict[str, Any], decision: FreshnessDecision) -> dict[str, Any]:
    gated = dict(signal)
    evidence = gated.get("evidence")
    if not isinstance(evidence, dict):
        evidence = {}
    else:
        evidence = dict(evidence)
    evidence["non_trading_day"] = not decision["is_trading_day"]
    evidence["fallback_used"] = bool(evidence.get("fallback_used")) or decision["fallback_used"]
    gated["evidence"] = evidence

    action_class = str(gated.get("action_class", "INFO"))
    freshness_sec = int_value(evidence.get("data_freshness_sec"), 10**9)
    if not decision["is_trading_day"]:
        gated["action_class"] = "INFO"
        gated["severity"] = 0
        gated["manual_action_required"] = False
        gated["reason_code"] = "non_trading_day_info_only"
        gated["shadow_or_assist"] = "shadow"
        return gated
    if freshness_sec > int(decision["max_freshness_sec"]):
        gated["action_class"] = "INFO"
        gated["severity"] = 0
        gated["manual_action_required"] = False
        gated["reason_code"] = "stale_data_info_only"
        gated["shadow_or_assist"] = "shadow"
        return gated
    if evidence["fallback_used"] and action_class in {"REJECT", "RISK_BLOCK"}:
        gated["action_class"] = "MANUAL_CONFIRM"
        gated["severity"] = 2
        gated["manual_action_required"] = True
        gated["reason_code"] = "fallback_caps_hard_action"
    return gated


def int_value(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback
