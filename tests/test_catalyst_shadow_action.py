#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import unittest

import yoga_catalyst_shadow_action as mod


class TestCatalystShadowAction(unittest.TestCase):
    def base_event(self) -> dict:
        return {
            "ts_code": "300827.SZ",
            "source_family": "s7_catalyst_shadow",
            "event_type": "breakout_entry_zone_high",
            "severity": "breakout",
            "close_at_fire": 38.42,
            "entry_zone": [37.40, 38.17],
            "stop_loss": 36.65,
            "redball_band": "neutral",
            "vol_burst_ratio": 3.1,
            "source_trade_date": "20260528",
        }

    def test_breakout_all_gates_pass_means_participate_observe(self) -> None:
        event = self.base_event()
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "参与观察")
        self.assertEqual(result["action_class"], "MANUAL_CONFIRM")

    def test_breakout_missing_gate_means_keep_observing(self) -> None:
        event = self.base_event()
        event["redball_band"] = "weak"
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "继续观察")
        self.assertEqual(result["action_class"], "WATCH")
        self.assertTrue(result["suppress_push"])

    def test_break_entry_zone_low_means_keep_observing(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_entry_zone_low"
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "继续观察")
        self.assertEqual(result["action_class"], "WATCH")

    def test_first_break_stop_loss_means_keep_observing(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        event["vol_burst_ratio"] = 1.2
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "继续观察")
        self.assertEqual(result["action_class"], "WATCH")

    def test_repeated_break_stop_loss_means_abandon_observe(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        state = {mod.state_key_for_event(event, "20260529"): {"stop_loss_state": "first_break"}}
        result = mod.decide(event, "20260529", state)
        self.assertEqual(result["human_track"], "放弃观察")
        self.assertEqual(result["action_class"], "MANUAL_CONFIRM")

    def test_persistent_break_remains_abandon_observe(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        state = {mod.state_key_for_event(event, "20260529"): {"stop_loss_state": "persistent_break"}}
        result = mod.decide(event, "20260529", state)
        self.assertEqual(result["human_track"], "放弃观察")
        self.assertEqual(result["action_class"], "MANUAL_CONFIRM")

    def test_weak_redball_fast_fail_means_abandon_observe(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        event["redball_band"] = "weak"
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "放弃观察")

    def test_high_vol_fast_fail_means_abandon_observe(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        event["vol_burst_ratio"] = 2.6
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "放弃观察")

    def test_old_signal_high_vol_does_not_fast_fail_first_break(self) -> None:
        event = self.base_event()
        event["event_type"] = "break_stop_loss"
        event["severity"] = "risk"
        event["vol_burst_ratio"] = 2.6
        event["source_trade_date"] = "20260520"
        result = mod.decide(event, "20260529", {})
        self.assertEqual(result["human_track"], "继续观察")

    def test_non_catalyst_shadow_falls_back(self) -> None:
        event = self.base_event()
        event["source_family"] = "gemini_scenario"
        result = mod.decide(event, "20260529", {})
        self.assertFalse(result["enabled"])

    def test_signal_age_days_parses_natural_day_diff(self) -> None:
        self.assertEqual(mod.signal_age_days("20260529", "20260528"), 1)

    def test_contains_soft_forbidden(self) -> None:
        self.assertTrue(mod.contains_soft_forbidden("建议买入"))
        self.assertFalse(mod.contains_soft_forbidden("继续观察"))


if __name__ == "__main__":
    unittest.main()
