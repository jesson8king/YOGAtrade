#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_opening_scenario_validator as mod
import yoga_alert_state as alert_state


class TestOpeningScenarioPushPolicy(unittest.TestCase):
    def bullish_row(self) -> dict:
        return {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "scenario": "A",
            "score_A": 0.9,
            "score_C": 0.0,
            "reason": "attack_scenario_evidence_passed",
            "evidence": [
                {"type": "price_above_resistance"},
                {"type": "attack_price_touched"},
                {"type": "above_vwap"},
            ],
            "forward_forecast": {
                "most_likely_path": "A",
                "heuristic_probabilities": {"A": 0.65, "B": 0.30, "C": 0.05},
                "reasons": ["last_window_repair_momentum"],
            },
            "kpl_redball": {"health_score": 75, "health_band": "strong", "ready": True},
            "latest_bar": {"close": 22.85},
            "trigger_spec": {"support_low": 19.9, "abort_price": 20.0},
            "vwap": 21.89,
        }

    def repair_row(self) -> dict:
        row = self.bullish_row()
        row["scenario"] = "B"
        row["score_A"] = 0.55
        row["reason"] = "volume_gate_not_confirmed"
        return row

    def risk_row(self) -> dict:
        row = self.bullish_row()
        row["ts_code"] = "688652.SH"
        row["name"] = "京仪装备"
        row["scenario"] = "C"
        row["score_A"] = 0.0
        row["score_C"] = 0.75
        row["forward_forecast"] = {
            "most_likely_path": "C",
            "heuristic_probabilities": {"A": 0.05, "B": 0.20, "C": 0.75},
            "reasons": ["below_vwap"],
        }
        row["evidence"] = [{"type": "below_stop_loss"}, {"type": "below_vwap"}]
        row["kpl_redball"] = {"health_score": 42, "health_band": "weak", "ready": True}
        return row

    def test_balanced_policy_keeps_realization_rows(self) -> None:
        rows = mod.select_push_rows({"rows": [self.bullish_row()]}, "balanced")
        self.assertEqual([row["ts_code"] for row in rows], ["300265.SZ"])

    def test_balanced_policy_keeps_repair_rows(self) -> None:
        rows = mod.select_push_rows({"rows": [self.repair_row()]}, "balanced")
        self.assertEqual([row["ts_code"] for row in rows], ["300265.SZ"])

    def test_balanced_policy_keeps_strong_artifact_repair_rows(self) -> None:
        row = self.bullish_row()
        row["ts_code"] = "600487.SH"
        row["name"] = "亨通光电"
        row["scenario"] = "B"
        row["score_A"] = 0.3
        row["evidence"] = [
            {"type": "above_vwap"},
            {"type": "opening_window_not_weak"},
        ]
        row["forward_forecast"] = {
            "most_likely_path": "A",
            "heuristic_probabilities": {"A": 0.5677, "B": 0.4063, "C": 0.026},
            "reasons": [
                "latest_above_vwap_supports_A",
                "last_window_repair_momentum",
                "volume_confirms_dominant_attack_evidence",
                "kpl_redball_health_supports_A",
            ],
        }
        row["kpl_redball"] = {"health_score": 80, "health_band": "strong", "ready": True}
        rows = mod.select_push_rows({"rows": [row]}, "balanced")
        self.assertEqual([item["ts_code"] for item in rows], ["600487.SH"])

    def test_balanced_policy_keeps_risk_rows(self) -> None:
        rows = mod.select_push_rows({"rows": [self.risk_row()]}, "balanced")
        self.assertEqual([row["ts_code"] for row in rows], ["688652.SH"])


class TestOpeningScenarioStateMachine(unittest.TestCase):
    """V2 state machine: upgrade once, dedupe repeats, share state across modules."""

    def bullish_row(self) -> dict:
        return TestOpeningScenarioPushPolicy().bullish_row()

    def repair_row(self) -> dict:
        return TestOpeningScenarioPushPolicy().repair_row()

    def risk_row(self) -> dict:
        return TestOpeningScenarioPushPolicy().risk_row()

    def mark_pushed(self, state: dict, rows: list[dict]) -> None:
        for row in rows:
            decision = row["alert_state"]
            alert_state.mark_transition_pushed(state, row["ts_code"], decision["state"])

    def test_upgrade_from_repair_to_realization_pushes_once(self) -> None:
        state = alert_state._empty_state("20260529")
        first = mod.apply_state_machine_filter([self.repair_row()], state)
        self.assertEqual([row["ts_code"] for row in first], ["300265.SZ"])
        self.assertEqual(first[0]["alert_state"]["state"], alert_state.STATE_REPAIR_CONFIRMED)
        self.mark_pushed(state, first)
        # Same repair row again -> no push (same state already pushed).
        second = mod.apply_state_machine_filter([self.repair_row()], state)
        self.assertEqual(second, [])
        # Upgrade to realization_confirmed -> push once.
        third = mod.apply_state_machine_filter([self.bullish_row()], state)
        self.assertEqual([row["alert_state"]["state"] for row in third], [alert_state.STATE_REALIZATION_CONFIRMED])
        self.mark_pushed(state, third)
        # Repeat realization -> dedupe.
        fourth = mod.apply_state_machine_filter([self.bullish_row()], state)
        self.assertEqual(fourth, [])

    def test_risk_confirmed_pre_empts_cooldown(self) -> None:
        state = alert_state._empty_state("20260529")
        first = mod.apply_state_machine_filter([self.bullish_row()], state)
        self.mark_pushed(state, first)
        # Now the same symbol drops into risk -> must push again.
        risk = self.risk_row()
        risk["ts_code"] = "300265.SZ"
        risk["name"] = "通光线缆"
        out = mod.apply_state_machine_filter([risk], state)
        self.assertEqual([row["alert_state"]["state"] for row in out], [alert_state.STATE_RISK_CONFIRMED])

    def test_same_state_repeat_does_not_push(self) -> None:
        """600487.SH 同状态重复命中时不重复推。"""
        state = alert_state._empty_state("20260529")
        first = self.bullish_row()
        first["ts_code"] = "600487.SH"
        first["name"] = "亨通光电"
        kept = mod.apply_state_machine_filter([first], state)
        self.assertEqual(len(kept), 1)
        self.mark_pushed(state, kept)
        # Second tick at next phase, same realization_confirmed signal.
        again = self.bullish_row()
        again["ts_code"] = "600487.SH"
        again["name"] = "亨通光电"
        again["latest_bar"] = {"close": 23.10}
        self.assertEqual(mod.apply_state_machine_filter([again], state), [])

    def test_strong_alert_state_rejects_unapproved_writer(self) -> None:
        state = alert_state._empty_state("20260529")
        with self.assertRaises(PermissionError):
            alert_state.save_alert_state(state, writer="catalyst_shadow")


if __name__ == "__main__":
    unittest.main()
