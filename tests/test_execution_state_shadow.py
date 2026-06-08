#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for shadow-only execution style state records."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
import json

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
from kpl_lock_king_live_guard import build_execution_shadow_records, early_confirm_rows, live_surface_gate, phase_candidates, push_body, push_if_needed, status_body, watch_rows
from kpl_lock_king_execution_ledger import discipline_review
from kpl_nextday_watchlist import emotion_cycle_gate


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

    def test_push_body_blocks_rejected_business_jargon_in_role(self) -> None:
        row = lock_king_row()
        row["preferred_role"] = "接力低吸样本"

        with self.assertRaises(ValueError):
            push_body("LOCK_EXECUTION", row, "src", Path("out"))

    def test_push_body_uses_phase_label_and_evidence_language(self) -> None:
        body = push_body("LOCK_EXECUTION", lock_king_row(), "src", Path("out"))

        self.assertIn("阶段：锁王观察复核", body)
        self.assertNotIn("LOCK_EXECUTION", body)
        self.assertNotIn("成交概率", body)

    def test_status_body_is_scanned_and_uses_observation_language(self) -> None:
        body = status_body("LOCK_EXECUTION", "20260528", [], "no_actionable_candidates", "src", Path("out"))

        self.assertIn("暂无可展示个股观察", body)
        self.assertIn("阶段：锁王观察复核", body)
        self.assertNotIn("暂无可执行候选", body)
        self.assertNotIn("LOCK_EXECUTION", body)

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
            "emotion_cycle_gate": {
                "phase": "STARTING",
                "display_policy": "individual_observation_allowed",
                "source_health": "ready",
            },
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
        self.assertFalse(rows[0]["shadow_push_blocked"])

    def test_ready_legacy_watchlist_without_emotion_gate_is_status_only_end_to_end(self) -> None:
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
        candidates = phase_candidates(rows, "LOCK_WATCH")
        pushed = push_if_needed("LOCK_WATCH", "20260526", candidates, "src", Path("out"), True)

        self.assertEqual(rows[0]["market_observation_phase"], "UNKNOWN")
        self.assertEqual(rows[0]["phase_observation_display_policy"], "status_only")
        self.assertTrue(rows[0]["shadow_push_blocked"])
        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")
        self.assertNotIn("code", pushed[0])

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

        pushed = push_if_needed("LOCK_WATCH", "20260528", [candidate], "src", Path("out"), True)

        self.assertEqual(len(pushed), 1)
        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")
        self.assertNotIn("code", pushed[0])

    def test_shadow_push_blocked_only_affects_push_surface(self) -> None:
        candidate = {
            "code": "600396",
            "name": "华电辽能",
            "shadow_push_blocked": True,
            "evidence_retained": True,
            "ledger_retained": True,
            "truth_loop_retained": True,
        }

        pushed = push_if_needed("LOCK_WATCH", "20260528", [candidate], "src", Path("out"), True)

        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")
        self.assertTrue(candidate["evidence_retained"])
        self.assertTrue(candidate["ledger_retained"])
        self.assertTrue(candidate["truth_loop_retained"])

    def test_missing_emotion_cycle_gate_degrades_to_status_only(self) -> None:
        gate = emotion_cycle_gate({})

        self.assertEqual(gate["phase"], "UNKNOWN")
        self.assertEqual(gate["display_policy"], "status_only")
        self.assertEqual(gate["source_health"], "missing")

    def test_data_harbor_20260604_can_feed_emotion_cycle_gate(self) -> None:
        path = ROOT / "track" / "data_harbor_daily_review_20260604.json"
        payload = json.loads(path.read_text(encoding="utf-8"))

        gate = emotion_cycle_gate(payload)

        self.assertIn("mood_count", gate["source_fields_present"])
        self.assertIn("sentiment_history", gate["source_fields_present"])
        self.assertIn("money_effect_hist", gate["source_fields_present"])
        self.assertIn("top_sectors", gate["source_fields_present"])

    def test_climax_live_surface_gate_blocks_individual_push(self) -> None:
        row = live_surface_gate(
            {"code": "600396", "name": "华电辽能"},
            "ready",
            {"phase": "CLIMAX", "display_policy": "individual_observation_allowed", "source_health": "ready"},
        )

        self.assertTrue(row["shadow_push_blocked"])
        self.assertIn("emotion_climax_status_only", row["shadow_push_block_reason_codes"])
        pushed = push_if_needed("LOCK_WATCH", "20260528", [row], "src", Path("out"), True)
        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")

    def test_malformed_emotion_gate_blocks_individual_push(self) -> None:
        row = live_surface_gate(
            {"code": "600396", "name": "华电辽能"},
            "ready",
            {"phase": "UNKNOWN", "display_policy": "individual_observation_allowed"},
        )

        self.assertTrue(row["shadow_push_blocked"])
        self.assertIn("emotion_not_individual_observation_allowed", row["shadow_push_block_reason_codes"])
        pushed = push_if_needed("LOCK_WATCH", "20260528", [row], "src", Path("out"), True)
        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")
        self.assertNotIn("code", pushed[0])

    def test_shadow_blocked_candidate_still_generates_execution_shadow(self) -> None:
        candidate = {
            "code": "600396",
            "name": "华电辽能",
            "shadow_push_blocked": True,
            "minute_locked": False,
        }

        pushed = push_if_needed("LOCK_WATCH", "20260528", [candidate], "src", Path("out"), True)
        records = build_execution_shadow_records("LOCK_WATCH", "20260528", [candidate], "2026-05-28T09:26:00")

        self.assertEqual(pushed[0]["reason"], "no_actionable_candidates")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["code"], "600396")

    def test_discipline_review_does_not_use_proxy_as_real_pnl(self) -> None:
        review = discipline_review(
            [
                {
                    "execution_proxy": {"would_fill_proxy": {"tier_computable": True}},
                    "strength_gate": {"minute_lock_confirmed": True},
                    "target_day_outcome": {"high_pct": 9.9},
                    "manual_execution_truth": {},
                }
            ]
        )

        self.assertFalse(review["manual_truth_ready"])
        self.assertFalse(review["drawdown_pause_evaluable"])
        self.assertFalse(review["consecutive_failure_evaluable"])
        self.assertTrue(review["proxy_metrics_not_allowed_for_pnl"])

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
