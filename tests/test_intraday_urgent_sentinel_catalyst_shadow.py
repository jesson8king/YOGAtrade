#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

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
        for phrase in ("买卖", "买入", "卖出", "自动买卖"):
            self.assertNotIn(phrase, content)

    def test_generic_urgent_content_passes_forbidden_wording_boundary(self) -> None:
        event = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "event_type": "gemini_acceleration_watch",
            "detail": "盘中加速观察",
            "fire_time": "2026-06-02 10:17:00",
            "close_at_fire": 22.85,
            "bar_mode": "latest_snapshot",
            "role": "gemini",
            "source_family": "gemini_scenario",
        }
        content = mod.event_content(event)
        mod.validate_no_forbidden({"title": mod.event_title(event), "content": content})
        for phrase in ("买卖", "买入", "卖出", "自动买卖"):
            self.assertNotIn(phrase, content)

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

    def test_merge_candidates_enriches_hold_with_live_gemini_context(self) -> None:
        rows = [
            {
                "ts_code": "600487.SH",
                "name": "亨通光电",
                "role": "hold",
                "source_family": "manual_position_snapshot",
                "target": 72.0,
                "gemini": {"source_path": "brief_20260528.json", "target": 72.0},
            },
            {
                "ts_code": "600487.SH",
                "name": "亨通光电",
                "role": "gemini",
                "source_family": "gemini_scenario",
                "support_low": 65.62,
                "abort_price": 66.31,
                "gemini": {"most_likely_path": "A", "phase": "t1105", "scenario": "B", "scenario_label": "剧本未确认"},
            },
        ]
        merged = mod.merge_candidates(rows)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["role"], "hold")
        self.assertEqual(merged[0]["gemini"]["most_likely_path"], "A")
        self.assertEqual(merged[0]["support_low"], 65.62)
        self.assertEqual(merged[0]["abort_price"], 66.31)

    def test_detect_events_emits_hold_realization_confirmation(self) -> None:
        candidate = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "role": "hold",
            "source_family": "manual_position_snapshot",
            "entry_zone_low": None,
            "entry_zone_high": None,
            "stop_loss": 19.85,
            "support_low": 19.9,
            "abort_price": 20.0,
            "target": 19.28,
            "gemini": {
                "most_likely_path": "A",
                "phase": "t1005",
                "scenario": "A",
                "scenario_label": "剧本兑现",
                "resistance_high": 21.0,
            },
        }
        rows = []
        for minute in range(8):
            rows.append({
                "ts_code": "300265.SZ",
                "time": f"2026-05-29 10:{10 + minute:02d}:00",
                "open": 22.0,
                "high": 22.2,
                "low": 21.9,
                "close": 22.1,
                "vol": 100.0,
                "amount": 2210.0,
            })
        rows[-1]["open"] = 22.2
        rows[-1]["close"] = 22.85
        rows[-1]["high"] = 22.85
        rows[-1]["vol"] = 240.0
        rows[-1]["amount"] = 5484.0
        redball = {"health_band": "strong", "health_score": 78, "trend_direction": "inflow"}
        bars = pd.DataFrame(rows)
        bars["time"] = pd.to_datetime(bars["time"])
        events = mod.detect_events(candidate, bars, pd.Timestamp("2026-05-29 10:17:30"), redball)
        self.assertIn("gemini_realization_confirmed", [event["event_type"] for event in events])

    def test_realization_event_uses_strength_cooldown(self) -> None:
        self.assertEqual(mod.event_cooldown_minutes("gemini_realization_confirmed"), 60)

    def test_detect_latest_snapshot_emits_hold_realization_confirmation(self) -> None:
        candidate = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "role": "hold",
            "source_family": "positions",
            "stop_loss": 17.81,
            "target": 19.28,
            "gemini": {
                "most_likely_path": "A",
                "phase": "t1105",
                "scenario": "B",
                "scenario_label": "剧本未确认",
                "resistance_high": 21.0,
            },
        }
        latest = pd.Series({
            "ts_code": "300265.SZ",
            "time": "2026-05-29 11:05:00",
            "open": 22.2,
            "high": 22.85,
            "low": 22.2,
            "close": 22.85,
            "vol": 370800.0,
            "amount": 8448178.0,
        })
        redball = {"health_band": "strong", "health_score": 78, "trend_direction": "inflow"}
        events = mod.detect_latest_risk_events(candidate, latest, redball)
        self.assertIn("gemini_realization_confirmed", [event["event_type"] for event in events])
        self.assertEqual(events[0]["bar_mode"], "latest_snapshot")

    def test_latest_snapshot_does_not_forge_vwap_confirmation(self) -> None:
        candidate = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "role": "hold",
            "source_family": "positions",
            "target": 19.28,
            "gemini": {},
        }
        latest = pd.Series({
            "ts_code": "300265.SZ",
            "time": "2026-05-29 11:05:00",
            "open": 22.2,
            "high": 22.85,
            "low": 22.2,
            "close": 22.85,
            "vol": 370800.0,
            "amount": 8448178.0,
        })
        events = mod.detect_latest_risk_events(candidate, latest, {})
        self.assertNotIn("gemini_realization_confirmed", [event["event_type"] for event in events])

    def test_hold_realization_allows_gemini_a_context_when_redball_missing(self) -> None:
        candidate = {
            "ts_code": "600487.SH",
            "name": "亨通光电",
            "role": "hold",
            "source_family": "manual_position_snapshot",
            "target": 72.0,
            "gemini": {"most_likely_path": "A", "phase": "t1105"},
        }
        latest = pd.Series({
            "ts_code": "600487.SH",
            "time": "2026-05-29 11:05:00",
            "open": 70.0,
            "high": 72.5,
            "low": 70.0,
            "close": 72.3,
            "vol": 100000.0,
            "amount": 7230000.0,
        })
        events = mod.detect_latest_risk_events(candidate, latest, {})
        self.assertIn("gemini_realization_confirmed", [event["event_type"] for event in events])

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

    def test_gemini_flat_abnormal_surge_emits_observe_event(self) -> None:
        candidate = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "role": "gemini",
            "source_family": "gemini_scenario",
            "entry_zone_low": None,
            "entry_zone_high": None,
            "stop_loss": 21.6,
            "support_low": 23.04,
            "abort_price": None,
            "target": None,
            "gemini": {
                "semantic_action": "WATCH_FLAT",
                "trade_mode": "不出手",
                "position_state": {"is_flat": True},
            },
        }
        rows = []
        for minute in range(8):
            rows.append({
                "ts_code": "300265.SZ",
                "time": f"2026-06-02 11:{minute:02d}:00",
                "open": 22.8,
                "high": 22.9,
                "low": 22.7,
                "close": 22.8,
                "vol": 100.0,
                "amount": 2280.0,
            })
        rows[-1]["open"] = 22.9
        rows[-1]["close"] = 23.74
        rows[-1]["high"] = 23.74
        rows[-1]["vol"] = 310.0
        rows[-1]["amount"] = 7359.4
        redball = {"health_band": "mixed", "health_score": 45, "trend_direction": "inflow"}
        bars = pd.DataFrame(rows)
        bars["time"] = pd.to_datetime(bars["time"])
        events = mod.detect_events(candidate, bars, pd.Timestamp("2026-06-02 11:07:30"), redball)
        observe = [event for event in events if event["event_type"] == "gemini_watch_flat_abnormal_surge"]
        self.assertEqual(len(observe), 1)
        self.assertEqual(observe[0]["severity"], "observe")
        self.assertEqual(observe[0]["detail"], "Gemini空仓/退出票异常拉升观察")

    def test_latest_gemini_flat_abnormal_surge_emits_observe_event(self) -> None:
        candidate = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "role": "gemini",
            "source_family": "gemini_scenario",
            "support_low": 23.04,
            "gemini": {
                "semantic_action": "WATCH_FLAT",
                "position_state": {"is_flat": True},
            },
        }
        latest = pd.Series({
            "ts_code": "300265.SZ",
            "time": "2026-06-02 11:07:00",
            "open": 22.9,
            "high": 23.74,
            "low": 22.9,
            "close": 23.74,
            "vol": 310000.0,
            "amount": 7359400.0,
        })
        redball = {"health_band": "mixed", "health_score": 45, "trend_direction": "inflow"}
        events = mod.detect_latest_risk_events(candidate, latest, redball)
        observe = [event for event in events if event["event_type"] == "gemini_watch_flat_abnormal_surge"]
        self.assertEqual(len(observe), 1)
        self.assertEqual(observe[0]["bar_mode"], "latest_snapshot")

    def test_gemini_held_exit_context_still_emits_risk_events(self) -> None:
        candidate = {
            "ts_code": "300136.SZ",
            "name": "信维通信",
            "role": "gemini",
            "source_family": "gemini_scenario",
            "stop_loss": 88.0,
            "support_low": 91.44,
            "abort_price": 88.0,
            "gemini": {
                "semantic_action": "REDUCE_EXIT",
                "position_state": {"has_position": True, "is_flat": False, "shares": 800},
            },
        }
        latest = pd.Series({
            "ts_code": "300136.SZ",
            "time": "2026-06-03 09:35:00",
            "open": 91.0,
            "high": 91.0,
            "low": 87.8,
            "close": 87.9,
            "vol": 1000.0,
            "amount": 87900.0,
        })
        redball = {"health_band": "weak", "health_score": 20, "trend_direction": "outflow"}
        events = mod.detect_latest_risk_events(candidate, latest, redball)
        event_types = {event["event_type"] for event in events}
        self.assertIn("break_stop_loss", event_types)
        self.assertIn("break_gemini_abort", event_types)
        self.assertIn("break_support_latest", event_types)

    def test_latest_market_watch_strong_surge_uses_pre_close_not_open(self) -> None:
        candidate = {
            "ts_code": "601888.SH",
            "name": "中国中免",
            "role": "watch",
            "source_family": "ths_self_selected",
        }
        redball = {"health_band": "strong", "health_score": 80, "trend_direction": "inflow"}
        high_open_latest = pd.Series({
            "ts_code": "601888.SH",
            "time": "2026-06-05 09:35:00",
            "open": 100.0,
            "high": 104.2,
            "low": 100.0,
            "close": 104.1,
            "vol": 1000.0,
            "amount": 104100.0,
        })
        low_open_latest = pd.Series({
            "ts_code": "601888.SH",
            "time": "2026-06-05 09:35:00",
            "open": 100.0,
            "high": 105.2,
            "low": 100.0,
            "close": 105.1,
            "vol": 1000.0,
            "amount": 105100.0,
        })

        with patch("yoga_intraday_urgent_sentinel.fetch_pre_close", return_value=103.0):
            high_open_events = mod.detect_latest_risk_events(candidate, high_open_latest, redball)
        with patch("yoga_intraday_urgent_sentinel.fetch_pre_close", return_value=100.0):
            low_open_events = mod.detect_latest_risk_events(candidate, low_open_latest, redball)

        self.assertNotIn("market_watch_strong_surge", [event["event_type"] for event in high_open_events])
        strong = [event for event in low_open_events if event["event_type"] == "market_watch_strong_surge"]
        self.assertEqual(len(strong), 1)
        self.assertEqual(strong[0]["pct_from_open"], 5.1)

    def test_decision_gate_prevents_non_relay_blocked_events_from_using_slots(self) -> None:
        blocked_events = []
        for idx in range(5):
            blocked_events.append({
                "ts_code": f"30000{idx}.SZ",
                "name": f"低置信{idx}",
                "source_family": "gemini_scenario",
                "role": "gemini",
                "event_type": "gemini_acceleration_watch",
                "severity": "strength",
                "detail": "低置信加速",
                "fire_time": "2026-06-05 09:35:00",
                "close_at_fire": 10.0,
                "bar_mode": "minute_window",
            })
        good_event = {
            "ts_code": "601888.SH",
            "name": "中国中免",
            "source_family": "ths_self_selected",
            "role": "watch",
            "event_type": "market_watch_strong_surge",
            "severity": "strength",
            "detail": "自选股强势拉升",
            "fire_time": "2026-06-05 09:35:00",
            "close_at_fire": 58.8,
            "pct_from_open": 5.0,
            "bar_mode": "minute_window",
        }

        def attach(event: dict, confidence: float) -> bool:
            event["decision_push_gate"] = {
                "allow": True,
                "reason": "decision_grade",
                "confidence": confidence,
                "direction": "bullish",
                "current_price": event["close_at_fire"],
                "trigger_price": 58.78,
                "support_price": 58.66,
                "resistance_price": None,
                "stop_price": 58.57,
                "target_price": 61.15,
                "boundary_count": 4,
                "boundary_sources": ["snapshot_validated_trigger", "closed_5min_pivot_low", "relay_limit_price", "kpl_money_confirmed"],
                "summary": "ok",
            }
            return True

        with patch("yoga_intraday_urgent_sentinel.attach_relay_guardrails_for_urgent_event", side_effect=attach):
            ready = mod.attach_push_decision_gate(blocked_events + [good_event])
        selected = mod.select_push_events(ready)

        self.assertEqual([event["ts_code"] for event in selected], ["601888.SH"])

    def test_market_watch_limit_up_saturated_does_not_emit_participation_push(self) -> None:
        event = {
            "ts_code": "003036.SZ",
            "name": "泰坦股份",
            "source_family": "ths_self_selected",
            "role": "watch",
            "event_type": "market_watch_strong_surge",
            "severity": "strength",
            "detail": "自选股强势拉升",
            "fire_time": "2026-06-05 09:35:00",
            "close_at_fire": 82.35,
            "pct_from_open": 10.0,
            "bar_mode": "minute_window",
            "relay_context": {"snapshot": {"status": "ok", "price": 82.35, "limit_up": 82.35}},
        }

        self.assertTrue(mod.market_watch_limit_up_saturated(event))

        def attach(limit_event: dict, confidence: float) -> bool:
            limit_event["generated_boundaries"] = {
                "allow": True,
                "reason": "ok",
                "trigger_price": 80.71,
                "support_price": 79.99,
                "stop_price": 81.0,
                "target_price": 82.35,
                "boundary_sources": ["snapshot_validated_trigger", "closed_5min_pivot_low", "relay_limit_price", "kpl_money_confirmed"],
                "boundary_count": 4,
            }
            limit_event["decision_push_gate"] = {
                "allow": False,
                "reason": "limit_up_already_saturated",
                "confidence": confidence,
                "direction": "bullish",
                "current_price": 82.35,
                "trigger_price": 80.71,
                "support_price": 79.99,
                "resistance_price": None,
                "stop_price": 81.0,
                "target_price": 82.35,
                "boundary_count": 4,
                "boundary_sources": ["snapshot_validated_trigger", "closed_5min_pivot_low", "relay_limit_price", "kpl_money_confirmed"],
                "summary": "blocked",
            }
            return False

        with patch("yoga_intraday_urgent_sentinel.attach_relay_guardrails_for_urgent_event", side_effect=attach):
            ready = mod.attach_push_decision_gate([event])

        self.assertEqual(ready, [])
        self.assertEqual(event["decision_push_gate"]["reason"], "limit_up_already_saturated")


class TestIntradayUrgentSentinelAlertStateMachine(unittest.TestCase):
    """V2 state machine sharing between sentinel and opening scenario validator."""

    def realization_event(self) -> dict:
        return {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "source_family": "manual_position_snapshot",
            "role": "hold",
            "event_type": "gemini_realization_confirmed",
            "severity": "strength",
            "detail": "持仓剧本兑现确认",
            "fire_time": "2026-05-29 10:17:00",
            "close_at_fire": 22.85,
            "vol_burst_ratio": 2.4,
            "redball_band": "strong",
            "redball_score": 78,
            "redball_trend": "inflow",
            "bar_mode": "minute_window",
        }

    def acceleration_event(self) -> dict:
        event = self.realization_event()
        event["event_type"] = "gemini_acceleration_watch"
        event["detail"] = "盘中加速确认"
        event["fire_time"] = "2026-05-29 10:35:00"
        return event

    def market_watch_event(self) -> dict:
        event = self.realization_event()
        event["ts_code"] = "601888.SH"
        event["name"] = "中国中免"
        event["source_family"] = "ths_self_selected"
        event["role"] = "watch"
        event["event_type"] = "market_watch_strong_surge"
        event["detail"] = "自选股强势拉升"
        return event

    def risk_event(self) -> dict:
        event = self.realization_event()
        event["event_type"] = "break_gemini_abort"
        event["severity"] = "risk"
        event["detail"] = "跌破 Gemini 剧本防守位"
        event["fire_time"] = "2026-05-29 14:05:00"
        return event

    def mark_pushed(self, state: dict, events: list[dict]) -> None:
        import yoga_alert_state as alert_state
        for event in events:
            decision = event["alert_state"]
            alert_state.mark_transition_pushed(state, event["ts_code"], decision["state"])

    def test_realization_pushes_once_then_dedupes(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260529")
        kept = mod.apply_alert_state_filter(
            [self.realization_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.assertEqual([event["event_type"] for event in kept], ["gemini_realization_confirmed"])
        self.mark_pushed(state, kept)
        # Same event again -> dedupe (suppress_push gets set).
        repeat = self.realization_event()
        repeat["fire_time"] = "2026-05-29 10:25:00"
        kept2 = mod.apply_alert_state_filter(
            [repeat],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.assertEqual(kept2, [])
        self.assertTrue(repeat.get("suppress_push"))
        self.assertEqual(repeat["alert_state"]["reason"], "duplicate_state_already_pushed")

    def test_market_watch_strong_surge_uses_alert_state_v2_dedupe(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260605")
        first = mod.apply_alert_state_filter(
            [self.market_watch_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260605",
            audit_unmapped=False,
        )
        self.assertEqual([event["alert_state"]["state"] for event in first], [alert_state.STATE_ACCELERATION_WATCH])
        self.mark_pushed(state, first)

        repeat = self.market_watch_event()
        repeat["fire_time"] = "2026-06-05 09:45:00"
        second = mod.apply_alert_state_filter(
            [repeat],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260605",
            audit_unmapped=False,
        )

        self.assertEqual(second, [])
        self.assertTrue(repeat.get("suppress_push"))
        self.assertEqual(repeat["alert_state"]["reason"], "duplicate_state_already_pushed")

    def test_duplicate_limit_up_state_is_filtered_before_selection_slots(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260605")
        duplicate = self.market_watch_event()
        first = mod.apply_alert_state_filter(
            [duplicate],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260605",
            audit_unmapped=False,
        )
        self.mark_pushed(state, first)

        repeat = self.market_watch_event()
        repeat["pct_from_open"] = 10.0
        fresh = self.market_watch_event()
        fresh["ts_code"] = "600552.SH"
        fresh["name"] = "凯盛科技"
        fresh["pct_from_open"] = 6.0
        state_ready = mod.apply_alert_state_filter(
            [repeat, fresh],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260605",
            audit_unmapped=False,
        )
        selected = mod.select_push_events(state_ready)

        self.assertEqual([event["ts_code"] for event in selected], ["600552.SH"])

    def test_acceleration_upgrade_after_realization_repushes(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260529")
        first = mod.apply_alert_state_filter(
            [self.realization_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.mark_pushed(state, first)
        kept = mod.apply_alert_state_filter(
            [self.acceleration_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.assertEqual([event["alert_state"]["state"] for event in kept], [alert_state.STATE_ACCELERATION_WATCH])

    def test_risk_confirmed_breaks_cooldown(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260529")
        first = mod.apply_alert_state_filter(
            [self.realization_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.mark_pushed(state, first)
        second = mod.apply_alert_state_filter(
            [self.acceleration_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.mark_pushed(state, second)
        kept = mod.apply_alert_state_filter(
            [self.risk_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.assertEqual([event["alert_state"]["state"] for event in kept], [alert_state.STATE_RISK_CONFIRMED])

    def test_shared_state_dedupes_across_modules(self) -> None:
        """如果 Gemini 前瞻已推过 realization_confirmed, 盘中哨兵不能重复推同一状态."""
        import yoga_alert_state as alert_state
        import yoga_opening_scenario_validator as validator
        state = alert_state._empty_state("20260529")
        validator_row = {
            "ts_code": "300265.SZ",
            "name": "通光线缆",
            "scenario": "A",
            "score_A": 0.9,
            "evidence": [{"type": "price_above_resistance"}, {"type": "above_vwap"}],
            "forward_forecast": {
                "most_likely_path": "A",
                "heuristic_probabilities": {"A": 0.66, "B": 0.30, "C": 0.04},
                "reasons": ["latest_above_vwap_supports_A"],
            },
            "kpl_redball": {"health_score": 75, "health_band": "strong", "ready": True},
            "latest_bar": {"close": 22.85},
            "trigger_spec": {"support_low": 19.9, "abort_price": 20.0},
            "vwap": 21.89,
        }
        kept_validator = validator.apply_state_machine_filter([validator_row], state)
        self.assertEqual(len(kept_validator), 1)
        self.mark_pushed(state, kept_validator)
        # Now the sentinel sees the same symbol entering realization_confirmed.
        kept_sentinel = mod.apply_alert_state_filter(
            [self.realization_event()],
            state,
            source="intraday_urgent_sentinel",
            trade_date="20260529",
            audit_unmapped=False,
        )
        self.assertEqual(kept_sentinel, [])

    def test_state_file_round_trip_in_track_alert_state(self) -> None:
        """State path must live under track/alert_state/strong_alert_state_YYYYMMDD.json."""
        import yoga_alert_state as alert_state
        path = alert_state.alert_state_path("20260529")
        self.assertEqual(path.parent.name, "alert_state")
        self.assertEqual(path.parent.parent.name, "track")
        self.assertEqual(path.name, "strong_alert_state_20260529.json")

    def test_unmapped_event_type_is_audited_but_kept(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260529")
        event = self.realization_event()
        event["event_type"] = "new_unmapped_strength_event"
        original_urgent_dir = mod.URGENT_DIR
        with tempfile.TemporaryDirectory() as temp_dir:
            mod.URGENT_DIR = Path(temp_dir)
            try:
                kept = mod.apply_alert_state_filter(
                    [event],
                    state,
                    source="intraday_urgent_sentinel",
                    trade_date="20260529",
                    audit_unmapped=True,
                )
            finally:
                mod.URGENT_DIR = original_urgent_dir
            self.assertEqual(kept, [event])
            audit_path = Path(temp_dir) / "unmapped_alert_state_events_20260529.jsonl"
            self.assertTrue(audit_path.exists())
            audit_line = audit_path.read_text(encoding="utf-8")
            self.assertIn("new_unmapped_strength_event", audit_line)
            self.assertIn("event_type_not_mapped_to_alert_state", audit_line)

    def test_unmapped_event_type_dry_run_does_not_write_audit(self) -> None:
        import yoga_alert_state as alert_state
        state = alert_state._empty_state("20260529")
        event = self.realization_event()
        event["event_type"] = "new_unmapped_strength_event"
        original_urgent_dir = mod.URGENT_DIR
        with tempfile.TemporaryDirectory() as temp_dir:
            mod.URGENT_DIR = Path(temp_dir)
            try:
                kept = mod.apply_alert_state_filter(
                    [event],
                    state,
                    source="intraday_urgent_sentinel",
                    trade_date="20260529",
                    audit_unmapped=False,
                )
            finally:
                mod.URGENT_DIR = original_urgent_dir
            self.assertEqual(kept, [event])
            audit_path = Path(temp_dir) / "unmapped_alert_state_events_20260529.jsonl"
            self.assertFalse(audit_path.exists())
