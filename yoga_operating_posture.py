#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA operating posture lock.

The current audited posture freezes the old mixed decision chain as research
output only. Catalyst hunter is allowed only through its isolated shadow path.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
POSTURE_PATH = os.path.join(TRACK_PATH, "yoga_operating_posture.json")

POSTURE_RESEARCH_ONLY = "research_mode_until_strategy_audits_pass"


def default_posture() -> Dict[str, Any]:
    return {
        "schema_version": "yoga_operating_posture_v1",
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "system_operating_posture": POSTURE_RESEARCH_ONLY,
        "old_yoga_main_chain": {
            "status": "frozen_research_only",
            "blocked_action_outputs": ["BUY", "WATCH"],
            "blocked_components": [
                "stock_pipeline_top_picks",
                "brain_evening_decision",
                "confluence_candidates",
                "ai_gate_auto_pass_and_budget_path",
            ],
        },
        "active_rebuild_track": {
            "name": "catalyst_hunter_t1_t2_shadow",
            "mode": "shadow_only",
            "target_return_pct": [3.0, 5.0],
            "hold_window": "T+1_to_T+2",
            "max_pre_target_drawdown_pct": 3.0,
            "may_route_to_pipeline": False,
            "may_route_to_brain": False,
            "may_route_to_ai_gate": False,
            "may_alert": False,
            "may_trade": False,
        },
        "allowed_system_roles": ["data_base", "cache_builder", "replay_audit", "truth_recorder", "schema_guard"],
        "must_not_operate_from_yoga_outputs": True,
        "reason": "Audits rejected old mixed BUY/WATCH chain; catalyst_hunter remains shadow-only until T+1/T+2 acceptance passes.",
    }


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def load_posture() -> Dict[str, Any]:
    if not os.path.exists(POSTURE_PATH):
        return default_posture()
    with open(POSTURE_PATH, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"posture root must be object: {POSTURE_PATH}")
    return data


def is_research_only() -> bool:
    posture = load_posture()
    return str(posture.get("system_operating_posture", "")) == POSTURE_RESEARCH_ONLY


def action_outputs_blocked() -> bool:
    posture = load_posture()
    return bool(posture.get("must_not_operate_from_yoga_outputs", False))


def ensure_default_posture(write_output: bool) -> Dict[str, Any]:
    posture = default_posture()
    if write_output:
        write_json_atomic(POSTURE_PATH, posture)
    return posture


def main() -> int:
    posture = ensure_default_posture(True)
    print(json.dumps(posture, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
