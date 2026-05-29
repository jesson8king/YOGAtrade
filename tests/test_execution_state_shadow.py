#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for shadow-only execution style state records."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from yoga_execution_state import (
    assert_ui_text_allowed,
    build_execution_shadow_record,
    execution_style,
    merge_forward_style,
    merge_forward_state,
    observed_state,
)
from kpl_lock_king_live_guard import early_confirm_rows, phase_candidates, push_body, push_if_needed, watch_rows


def lock_king_row() -> dict[str, object]:
    return {
        "code": "002741",
        "name": "光华科技",
        "auction_pct": 10.02,
        "auction_score": 101.8598,
        "minute_locked": True,
        "minute_metrics": {
            "ready": True,
            "close_0945_pct": 9.7003,
            "max_0931_0945_pct": 9.7003,
        },
    }


class ExecutionStateShadowTest(unittest.TestCase):
    def test_lock_execution_maps_to_high_pressure_shadow_manual_confirm(self) -> None:
        row = lock_king_row()
        record = build_execution_shadow_record(row, "LOCK_EXECUTION", "20260525", "2026-05-25T09:35:06", "", "")

        self.assertEqual(record["execution_style"], "HIGH_PRESSURE")
        self.assertEqual(record["state"], "LOCK_EXECUTION")
        self.assertEqual(record["action_class"], "MANUAL_CONFIRM")
        self.assertTrue(record["shadow_only"])
        self.assertFalse(record["main_push_allowed"])
        self.assertFalse(record["auto_trade_eligible"])
        self.assertFalse(record["external_route_connected"])
        self.assertTrue(record["manual_precommit_required"])

    def test_budgetless_comfort_shape_stays_comfort(self) -> None:
        row = {
            "code": "002244",
            "name": "滨江集团",
            "auction_pct": 0.0,
            "pct_from_pre_close": 0.0,
            "minute_locked": False,
        }

        style = execution_style(row, "2026-05-25T09:30:00")
        state = observed_state(row, "LOCK_WATCH", "2026-05-25T09:30:00")

        self.assertEqual(style, "COMFORT")
        self.assertEqual(state, "PRE_LOCK_OBSERVE")

    def test_state_machine_does_not_regress_from_absorbing_state(self) -> None:
        merged = merge_forward_state("MULTI_OPEN_RISK", "LOCK_CONFIRMED")

        self.assertEqual(merged, "MULTI_OPEN_RISK")

    def test_first_open_with_weak_reseal_stays_pending(self) -> None:
        row = lock_king_row()
        row["has_open_event"] = True
        row["near_limit_after_open"] = True
        row["reseal_score"] = 2

        state = observed_state(row, "LOCK_CONFIRMED", "2026-05-25T09:40:00")

        self.assertEqual(state, "RESEAL_PENDING")

    def test_multiple_open_events_become_risk_block_shadow(self) -> None:
        row = lock_king_row()
        row["open_event_count"] = 2
        record = build_execution_shadow_record(row, "LOCK_CONFIRMED", "20260525", "2026-05-25T10:20:00", "", "")

        self.assertEqual(record["state"], "MULTI_OPEN_RISK")
        self.assertEqual(record["action_class"], "RISK_BLOCK")
        self.assertTrue(record["shadow_only"])

    def test_late_chase_blocks_shadow_record(self) -> None:
        row = lock_king_row()
        record = build_execution_shadow_record(row, "LOCK_EXECUTION", "20260525", "2026-05-25T09:51:00", "", "")

        self.assertEqual(record["state"], "LATE_CHASE_BLOCKED")
        self.assertEqual(record["action_class"], "RISK_BLOCK")
        self.assertTrue(record["shadow_only"])

    def test_abstain_observe_blocks_shadow_record(self) -> None:
        row = lock_king_row()
        row["yoga_math_veto"] = True
        record = build_execution_shadow_record(row, "LOCK_EXECUTION", "20260525", "2026-05-25T09:35:06", "", "")

        self.assertEqual(record["state"], "ABSTAIN_OBSERVE")
        self.assertEqual(record["action_class"], "RISK_BLOCK")
        self.assertTrue(record["shadow_only"])

    def test_forbidden_ui_text_blocks_trade_phrasing(self) -> None:
        with self.assertRaises(ValueError):
            assert_ui_text_allowed("首板可买")

    def test_high_pressure_style_does_not_regress(self) -> None:
        self.assertEqual(merge_forward_style("HIGH_PRESSURE", "COMFORT"), "HIGH_PRESSURE")
        self.assertEqual(merge_forward_style("COMFORT", "HIGH_PRESSURE"), "HIGH_PRESSURE")

    def test_push_body_does_not_crash_on_business_jargon_in_role(self) -> None:
        row = lock_king_row()
        row["preferred_role"] = "接力低吸样本"

        body = push_body("LOCK_EXECUTION", row, "src", Path("out"))

        self.assertIn("接力低吸样本", body)

    def test_review_sample_without_live_lock_evidence_is_not_push_candidate(self) -> None:
        row = {
            "code": "601600",
            "name": "中国铝业",
            "preferred_role": "市场最强锚样本",
            "candidate_source": "preferred_sample",
            "auction_positive": False,
            "auction_row_present": False,
            "auction_score": None,
            "minute_locked": False,
            "reclaim_metrics": {
                "ready": True,
                "open_pct": 0.4136,
                "morning_last_pct": 0.4136,
                "reclaim_confirm_points": 2,
            },
        }

        self.assertEqual(phase_candidates([row], "LOCK_EXECUTION"), [])

    def test_no_strong_sector_watchlist_still_emits_shadow_only_watch_rows(self) -> None:
        watchlist = {
            "status": "no_strong_sector",
            "preferred_samples": [
                {
                    "code": "601600",
                    "name": "中国铝业",
                    "role": "市场最强锚样本",
                    "source_sector": "有色金属",
                }
            ],
        }

        rows = watch_rows(watchlist, "20260527")

        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["shadow_push_blocked"])
        self.assertEqual(rows[0]["watchlist_status"], "no_strong_sector")

    def test_ready_watchlist_can_emit_preopen_watch_rows(self) -> None:
        watchlist = {
            "status": "ready",
            "preferred_samples": [
                {
                    "code": "603005",
                    "name": "晶方科技",
                    "role": "市场最强锚样本",
                    "source_sector": "芯片",
                }
            ],
        }

        rows = watch_rows(watchlist, "20260526")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "晶方科技")

    def test_strong_reclaim_evidence_can_still_enter_execution_candidates(self) -> None:
        row = {
            "code": "002741",
            "name": "光华科技",
            "preferred_role": "市场最强锚样本",
            "candidate_source": "preferred_sample",
            "auction_positive": False,
            "auction_row_present": False,
            "auction_score": None,
            "minute_locked": False,
            "reclaim_metrics": {
                "ready": True,
                "open_pct": 6.2,
                "morning_last_pct": 7.1,
                "reclaim_confirm_points": 2,
            },
        }

        self.assertEqual(phase_candidates([row], "LOCK_EXECUTION"), [row])

    def test_shadow_push_blocked_candidate_never_pushes(self) -> None:
        candidate = {
            "code": "600396",
            "name": "华电辽能",
            "shadow_push_blocked": True,
        }

        pushed = push_if_needed("LOCK_WATCH", "20260528", [candidate], "src", Path("out"), False)

        self.assertEqual(pushed, [])

    def test_no_strong_sector_early_confirm_rows_still_emit_shadow_only_candidates(self) -> None:
        rows = early_confirm_rows(
            Path("track/kaipanla/nextday_watchlist_20260528_from_20260527.json"),
            "20260528",
        )

        self.assertEqual(len(rows), 2)
        self.assertTrue(all(bool(row.get("shadow_push_blocked")) for row in rows))
        self.assertTrue(all(str(row.get("watchlist_status")) == "no_strong_sector" for row in rows))


if __name__ == "__main__":
    unittest.main(verbosity=2)
