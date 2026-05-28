#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import os
import unittest
from pathlib import Path

import pandas as pd

import yoga_intraday_urgent_sentinel as mod


class TestIntradayUrgentSentinelCatalystShadow(unittest.TestCase):
    def setUp(self) -> None:
        self.previous = os.environ.get("CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED")
        os.environ["CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED"] = "1"

    def tearDown(self) -> None:
        if self.previous is None:
            os.environ.pop("CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED", None)
        else:
            os.environ["CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED"] = self.previous

    def base_event(self) -> dict:
        return {
            "ts_code": "300827.SZ",
            "name": "上能电气",
            "source_family": "s7_catalyst_shadow",
            "role": "watch",
            "event_type": "breakout_entry_zone_high",
            "severity": "breakout",
            "detail": "放量突破观察区间上沿",
            "fire_time": "2026-05-29 09:47:00",
            "close_at_fire": 38.42,
            "pct_from_open": 2.1,
            "pct_chg_intra": 0.8,
            "bar_mode": "minute_window",
            "entry_zone": [37.40, 38.17],
            "stop_loss": 36.65,
            "vwap_at_fire": 38.05,
            "redball_band": "neutral",
            "redball_trend": "up",
            "redball_score": 61,
            "vol_burst_ratio": 3.1,
            "source_trade_date": "20260528",
        }

    def test_build_signal_translates_catalyst_shadow_breakout(self) -> None:
        event = self.base_event()
        mod.apply_catalyst_shadow_translation(event, "20260529", {})
        signal = mod.build_urgent_assist_signal(event, "2026-05-29", Path("track/x.jsonl"))
        self.assertEqual(signal["action_class"], "MANUAL_CONFIRM")
        self.assertEqual(event["human_track"], "参与观察")
        self.assertEqual(signal["evidence"]["evidence_present"]["human_track"], "参与观察")

    def test_title_uses_observe_prefix(self) -> None:
        event = self.base_event()
        mod.apply_catalyst_shadow_translation(event, "20260529", {})
        self.assertTrue(mod.event_title(event).startswith("[OBSERVE+]"))

    def test_translated_content_has_reason_and_passes_scan(self) -> None:
        event = self.base_event()
        mod.apply_catalyst_shadow_translation(event, "20260529", {})
        content = mod.event_content(event)
        self.assertIn("catalyst shadow 转强", content)
        self.assertNotIn("触发: None", content)
        mod.validate_no_forbidden({"title": mod.event_title(event), "content": content})

    def test_stop_loss_repeats_only_after_translator_cooldown(self) -> None:
        state: dict[str, str] = {}
        first = self.base_event()
        first["event_type"] = "break_stop_loss"
        first["severity"] = "risk"
        first["fire_time"] = "2026-05-29 09:47:00"
        first["vol_burst_ratio"] = 1.2
        mod.apply_catalyst_shadow_translation(first, "20260529", state)

        early_repeat = self.base_event()
        early_repeat["event_type"] = "break_stop_loss"
        early_repeat["severity"] = "risk"
        early_repeat["fire_time"] = "2026-05-29 10:16:00"
        early_repeat["vol_burst_ratio"] = 1.2
        mod.apply_catalyst_shadow_translation(early_repeat, "20260529", state)

        late_repeat = self.base_event()
        late_repeat["event_type"] = "break_stop_loss"
        late_repeat["severity"] = "risk"
        late_repeat["fire_time"] = "2026-05-29 10:17:00"
        late_repeat["vol_burst_ratio"] = 1.2
        mod.apply_catalyst_shadow_translation(late_repeat, "20260529", state)

        self.assertEqual(first["human_track"], "继续观察")
        self.assertEqual(early_repeat["human_track"], "继续观察")
        self.assertEqual(late_repeat["human_track"], "放弃观察")

    def test_detect_events_populates_vol_burst_ratio_for_shadow_breakout(self) -> None:
        candidate = {
            "ts_code": "300827.SZ",
            "name": "上能电气",
            "role": "watch",
            "source_family": "s7_catalyst_shadow",
            "entry_zone_low": 37.40,
            "entry_zone_high": 38.17,
            "stop_loss": 36.65,
            "source_trade_date": "20260528",
        }
        rows = []
        for minute in range(8):
            rows.append({
                "ts_code": "300827.SZ",
                "time": f"2026-05-29 09:{40 + minute:02d}:00",
                "open": 38.0,
                "high": 38.0,
                "low": 37.8,
                "close": 38.0,
                "vol": 100.0,
                "amount": 3800.0,
            })
        rows[-1]["close"] = 38.42
        rows[-1]["high"] = 38.42
        rows[-1]["vol"] = 310.0
        rows[-1]["amount"] = 11910.2
        redball = {"health_band": "neutral", "health_score": 61, "trend_direction": "up"}
        bars = pd.DataFrame(rows)
        bars["time"] = pd.to_datetime(bars["time"])
        events = mod.detect_events(candidate, bars, pd.Timestamp("2026-05-29 09:47:30"), redball)
        breakout = [event for event in events if event["event_type"] == "breakout_entry_zone_high"]
        self.assertEqual(len(breakout), 1)
        self.assertEqual(breakout[0]["vol_burst_ratio"], 3.1)


if __name__ == "__main__":
    unittest.main()
