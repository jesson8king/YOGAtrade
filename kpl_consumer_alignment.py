#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Align KPL interface stability with actual YOGA code consumers.

This script reads:
  - track/kpl_full_monitor_assessment.json
  - yoga_kpl_interface_inventory.py coverage view

It outputs:
  - track/kpl_consumer_alignment_latest.json

Goal:
  1. Show which stable KPL methods are already consumed by YOGA.
  2. Show which failed KPL methods are currently used and therefore risky.
  3. Clarify where Tushare can help and where it cannot.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from yoga_kpl_interface_inventory import build_inventory, DEFAULT_SOURCE_DIR


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
ASSESSMENT_PATH = TRACK_PATH / "kpl_full_monitor_assessment.json"
OUTPUT_PATH = TRACK_PATH / "kpl_consumer_alignment_latest.json"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def family_rank(family: str) -> int:
    ranks = {
        "emotion": 100,
        "sector_strength": 95,
        "stock_l2": 92,
        "auction": 90,
        "radar_limit": 88,
        "theme": 84,
        "dragon_tiger": 80,
        "market_macro": 70,
        "other": 50,
        "socket": 10,
    }
    return ranks.get(family, 0)


def build_method_index(inventory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for method in inventory.get("client_methods", []):
        index[str(method.get("method", ""))] = method
    return index


def attach_consumers(entries: list[dict[str, Any]], method_index: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for entry in entries:
        label = str(entry.get("label", ""))
        method = method_index.get(label)
        enriched_entry = dict(entry)
        if method:
            enriched_entry["call_count"] = int(method.get("call_count", 0))
            enriched_entry["call_files"] = list(method.get("call_files", []))
            enriched_entry["used_by_yoga"] = int(method.get("call_count", 0)) > 0
        else:
            enriched_entry["call_count"] = 0
            enriched_entry["call_files"] = []
            enriched_entry["used_by_yoga"] = False
        enriched.append(enriched_entry)
    return enriched


def sort_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        entries,
        key=lambda item: (
            -family_rank(str(item.get("family", ""))),
            -int(item.get("call_count", 0)),
            str(item.get("label", "")),
        ),
    )


def build_summary(stable: list[dict[str, Any]], failed: list[dict[str, Any]]) -> dict[str, Any]:
    stable_used = [item for item in stable if item.get("used_by_yoga")]
    stable_unused = [item for item in stable if not item.get("used_by_yoga")]
    failed_used = [item for item in failed if item.get("used_by_yoga")]
    failed_unused = [item for item in failed if not item.get("used_by_yoga")]
    return {
        "stable_used_count": len(stable_used),
        "stable_unused_count": len(stable_unused),
        "failed_used_count": len(failed_used),
        "failed_unused_count": len(failed_unused),
    }


def main() -> int:
    assessment = read_json(ASSESSMENT_PATH)
    inventory = build_inventory(DEFAULT_SOURCE_DIR)
    method_index = build_method_index(inventory)

    stable = attach_consumers(
        list(assessment.get("reliability_layers", {}).get("stable_whitelist", [])),
        method_index,
    )
    failed = attach_consumers(
        list(assessment.get("reliability_layers", {}).get("blacklist", [])),
        method_index,
    )

    stable = sort_entries(stable)
    failed = sort_entries(failed)

    stable_used = [item for item in stable if item.get("used_by_yoga")]
    stable_unused = [item for item in stable if not item.get("used_by_yoga")]
    failed_used = [item for item in failed if item.get("used_by_yoga")]
    failed_unused = [item for item in failed if not item.get("used_by_yoga")]

    payload = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "summary": build_summary(stable, failed),
        "production_candidates": stable_used,
        "good_but_unused": stable_unused,
        "risk_paths": failed_used,
        "failed_but_not_used": failed_unused,
        "tushare_role": {
            "suitable_for": [
                "T-1 truth data",
                "post-close validation",
                "historical factor backfill",
                "replay and calibration inputs",
            ],
            "not_suitable_for": [
                "intraday real-time replacement for KPL",
                "live auction decisions",
                "live board flow or radar substitution",
            ],
        },
        "recommended_next_actions": [
            "Move intraday production paths onto stable_used KPL methods first",
            "Audit and downgrade any module that still depends on risk_paths",
            "Use Tushare only for T-1 truth, replay, and historical enrichment",
        ],
    }
    write_json(OUTPUT_PATH, payload)
    print(json.dumps({
        "ts": payload["ts"],
        "output_path": str(OUTPUT_PATH),
        "summary": payload["summary"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
