#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-mile action safety boundary for YOGA decision artifacts."""

from __future__ import annotations

import copy
import datetime
import json
import os
import re
from typing import Any, Dict, List

from yoga_kill_switch import sanitize_decision_actions


BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
TRACK_PATH = os.path.join(BASE_PATH, "track")
AUDIT_FILE = os.path.join(TRACK_PATH, "action_boundary_events.jsonl")


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_float(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        numbers = re.findall(r"[\d.]+", value)
        if numbers:
            try:
                return float(numbers[0])
            except ValueError:
                return 0.0
    return 0.0


def _safe_int(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    if isinstance(value, str):
        numbers = re.findall(r"\d+", value)
        if numbers:
            try:
                return int(numbers[0])
            except ValueError:
                return 0
    return 0


def _current_position_pct(positions: List[Dict[str, Any]]) -> int:
    total = 0
    for position in positions:
        total += max(_safe_int(position.get("position_pct", 0)), 0)
    return total


def _append_note(pick: Dict[str, Any], note: str) -> None:
    notes = pick.get("action_boundary_notes", [])
    if not isinstance(notes, list):
        notes = [str(notes)]
    notes.append(note)
    pick["action_boundary_notes"] = notes


def _record_event(method: str, audit: Dict[str, Any]) -> None:
    try:
        os.makedirs(TRACK_PATH, exist_ok=True)
        payload = {"ts": _now(), "method": method, **audit}
        with open(AUDIT_FILE, "a", encoding="utf-8") as file_obj:
            file_obj.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        return


def apply_action_boundary(method: str, decision: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    """Apply trading safety constraints to a decision artifact."""
    if not isinstance(decision, dict):
        return decision

    bounded = copy.deepcopy(decision)
    bounded = sanitize_decision_actions(method, bounded, log=print)

    regime = state.get("regime", {}) if isinstance(state, dict) else {}
    positions = state.get("positions", []) if isinstance(state, dict) else []
    picks = bounded.get("picks", [])
    if not isinstance(picks, list):
        return bounded

    max_total_pct = int(round(float(regime.get("max_position", 0) or 0) * 100))
    single_max_pct = int(round(float(regime.get("single_max", 0) or 0) * 100))
    current_total_pct = _current_position_pct(positions if isinstance(positions, list) else [])
    planned_total_pct = current_total_pct
    downgraded = 0
    clamped = 0
    stoploss_blocked = 0

    sorted_picks = sorted(
        picks,
        key=lambda item: _safe_int(item.get("confidence", 0)),
        reverse=True,
    )
    for pick in sorted_picks:
        action = str(pick.get("action", "WATCH") or "WATCH").upper()
        pick["action"] = action
        if action != "BUY":
            continue

        position_pct = _safe_int(pick.get("position_pct", 0))
        if position_pct <= 0:
            position_pct = single_max_pct
            pick["position_pct"] = position_pct

        if single_max_pct > 0 and position_pct > single_max_pct:
            pick["position_pct"] = single_max_pct
            position_pct = single_max_pct
            clamped += 1
            _append_note(pick, f"single_position_cap:{single_max_pct}")

        entry_price = _safe_float(pick.get("entry_price_num", pick.get("entry_price", 0)))
        stop_loss = _safe_float(pick.get("stop_loss_num", pick.get("stop_loss", 0)))
        if entry_price > 0 and stop_loss > 0:
            min_stop = entry_price * 0.85
            max_stop = entry_price * 0.97
            if stop_loss <= min_stop or stop_loss >= max_stop:
                pick["action"] = "WATCH"
                pick["position_pct"] = 0
                pick["best_pick_blocked"] = "stop_loss_out_of_range"
                stoploss_blocked += 1
                downgraded += 1
                _append_note(
                    pick,
                    f"stop_loss_range_violation:{stop_loss:.2f}_not_in_({min_stop:.2f},{max_stop:.2f})",
                )
                continue

        if max_total_pct > 0 and planned_total_pct + position_pct > max_total_pct:
            pick["action"] = "WATCH"
            pick["position_pct"] = 0
            pick["best_pick_blocked"] = "total_position_cap"
            downgraded += 1
            _append_note(
                pick,
                f"total_position_cap:{planned_total_pct}+{position_pct}>{max_total_pct}",
            )
            continue

        planned_total_pct += position_pct

    bounded["picks"] = picks
    buy_picks = [pick for pick in picks if str(pick.get("action", "")).upper() == "BUY"]
    buy_picks.sort(key=lambda item: _safe_int(item.get("confidence", 0)), reverse=True)
    bounded["best_pick"] = buy_picks[0].get("ts_code") if buy_picks else None
    bounded["total_position"] = planned_total_pct

    summary = bounded.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    summary["action_boundary"] = {
        "current_position_pct": current_total_pct,
        "planned_total_pct": planned_total_pct,
        "max_total_pct": max_total_pct,
        "single_max_pct": single_max_pct,
        "downgraded": downgraded,
        "clamped": clamped,
        "stoploss_blocked": stoploss_blocked,
    }
    bounded["summary"] = summary

    _record_event(
        method,
        {
            "current_position_pct": current_total_pct,
            "planned_total_pct": planned_total_pct,
            "max_total_pct": max_total_pct,
            "single_max_pct": single_max_pct,
            "downgraded": downgraded,
            "clamped": clamped,
            "stoploss_blocked": stoploss_blocked,
            "pick_count": len(picks),
        },
    )
    return bounded
