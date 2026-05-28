#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shadow-only open/reseal evidence calculator.

Pure function. No I/O, no broker/order, no main-push side effects.

Reads a KaiPanLa trend payload (already cached on disk by upstream) and produces
four deterministic evidence fields that yoga_execution_state.observed_state()
already consumes:

    open_event_count: int       -- 0/1/2/...  drives FIRST_OPEN / MULTI_OPEN_RISK
    has_open_event:   bool      -- derived
    near_limit_after_open: bool -- drives RESEAL_PENDING
    reseal_score:     int       -- 0..3       drives RESEAL_CONFIRMED at >=3

Hard rules (audit-driven):
  - Absent data -> zeros / False, never speculative non-zero.
  - Minutes >= generated_at are ignored (no look-ahead).
  - LOCK_EVIDENCE_INJECT_ENABLED=0 short-circuits to {} so the caller treats
    the row as un-injected.
  - This module never touches shadow_only / main_push_allowed /
    auto_trade_eligible / external_route_connected. Those stay hard-coded
    False in yoga_execution_state.build_execution_shadow_record().
"""

from __future__ import annotations

import datetime as dt
import os
from typing import Any


def _float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _is_enabled() -> bool:
    raw = os.environ.get("LOCK_EVIDENCE_INJECT_ENABLED", "1").strip()
    return raw not in {"0", "false", "False", ""}


def _minute_cutoff(generated_at: str) -> str:
    try:
        moment = dt.datetime.fromisoformat(generated_at)
    except ValueError:
        return "23:59"
    return moment.strftime("%H:%M")


def _at_limit(price: float, hprice: float) -> bool:
    if hprice <= 0.0:
        return False
    return price >= hprice - 1e-6


def _near_limit(price: float, hprice: float, preclose: float) -> bool:
    if hprice <= 0.0 or preclose <= 0.0:
        return False
    if price >= hprice - 1e-6:
        return True
    pct = (price / preclose - 1.0) * 100.0
    return pct >= 8.0


def lock_evidence_fields(payload: dict[str, Any], generated_at: str) -> dict[str, Any]:
    if not _is_enabled():
        return {}

    rows = payload.get("trend") if isinstance(payload, dict) else None
    preclose = _float(payload.get("preclose_px") if isinstance(payload, dict) else 0.0)
    hprice = _float(payload.get("hprice") if isinstance(payload, dict) else 0.0)

    zeros = {
        "open_event_count": 0,
        "has_open_event": False,
        "near_limit_after_open": False,
        "reseal_score": 0,
    }

    if not isinstance(rows, list) or hprice <= 0.0 or preclose <= 0.0:
        return zeros

    cutoff = _minute_cutoff(generated_at)
    open_events = 0
    near_after_open = False
    seen_limit = False
    prev_at_limit = False
    reseal_streak = 0
    longest_reseal_streak = 0
    saw_open = False

    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        minute = str(row[0])
        if minute >= cutoff:
            break
        price = _float(row[1])
        at_lim = _at_limit(price, hprice)

        if at_lim:
            seen_limit = True
            if saw_open:
                reseal_streak += 1
                longest_reseal_streak = max(longest_reseal_streak, reseal_streak)
                near_after_open = True
        else:
            if prev_at_limit and seen_limit:
                open_events += 1
                saw_open = True
                reseal_streak = 0
            if saw_open:
                if _near_limit(price, hprice, preclose):
                    near_after_open = True
                reseal_streak = 0

        prev_at_limit = at_lim

    reseal_score = 0
    if saw_open:
        score = longest_reseal_streak
        if prev_at_limit:
            score += 1
        reseal_score = min(3, score)

    return {
        "open_event_count": open_events,
        "has_open_event": open_events > 0,
        "near_limit_after_open": bool(near_after_open),
        "reseal_score": int(reseal_score),
    }
