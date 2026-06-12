#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_intraday_guidance_engine as eng


JsonObject = dict[str, Any]


class TestIntradayGuidanceEngineSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self.now = dt.datetime(2026, 6, 12, 10, 30, 0)

    def snap(self, price: float, overrides: JsonObject) -> JsonObject:
        snapshot = {
            "status": "ok",
            "ts": (self.now - dt.timedelta(seconds=10)).isoformat(),
            "price": price,
            "pre_close": 10.0,
            "open": 10.1,
            "high": price,
            "limit_up": 11.0,
            "amount": None,
            "volume": None,
        }
        snapshot.update(overrides)
        return snapshot

    def kpl(self, overrides: JsonObject) -> JsonObject:
        payload = {
            "status": "ok",
            "ts": (self.now - dt.timedelta(seconds=10)).isoformat(),
        }
        payload.update(overrides)
        return payload

    def bar(
        self,
        hh: int,
        mm: int,
        open_price: float,
        high_price: float,
        low_price: float,
        close_price: float,
        volume: float,
        day: int,
    ) -> JsonObject:
        return {
            "time": f"2026-06-{day:02d} {hh:02d}:{mm:02d}:00",
            "open": open_price,
            "high": high_price,
            "low": low_price,
            "close": close_price,
            "volume": volume,
        }

    def test_session_zone_mapping(self) -> None:
        self.assertEqual(eng.session_zone(self.now), "normal")
        self.assertEqual(eng.session_zone(dt.datetime(2026, 6, 12, 9, 35)), "opening_block")
        self.assertEqual(eng.session_zone(dt.datetime(2026, 6, 12, 12, 0)), "midday_block")
        self.assertEqual(eng.session_zone(dt.datetime(2026, 6, 12, 14, 50)), "late_no_entry")
        self.assertEqual(eng.session_zone(dt.datetime(2026, 6, 12, 15, 30)), "off_session")

    def test_f1_hold_defense_paths(self) -> None:
        item = {"abort_price": 9.5, "stop_loss": 9.7, "support_low": 9.8}
        guidance = eng.detect_hold_defense(item, self.snap(9.4, {}), [], {}, self.now)
        self.assertIsNotNone(guidance)
        self.assertEqual(guidance["guidance_action"], "exit_now_manual")

        state: JsonObject = {}
        guidance_1 = eng.detect_hold_defense({"stop_loss": 9.7}, self.snap(9.6, {}), [], state, self.now)
        guidance_2 = eng.detect_hold_defense({"stop_loss": 9.7}, self.snap(9.6, {}), [], state, self.now)
        self.assertIsNone(guidance_1)
        self.assertIsNotNone(guidance_2)
        self.assertEqual(guidance_2["guidance_action"], "reduce_or_exit")

        guidance_3 = eng.detect_hold_defense({"stop_loss": 9.7}, self.snap(9.9, {}), [], state, self.now)
        self.assertIsNone(guidance_3)
        self.assertEqual(state["stop_breach_streak"], 0)

        bars = [
            self.bar(10, 15, 9.9, 9.95, 9.7, 9.75, 100.0, 12),
            self.bar(10, 20, 9.75, 9.8, 9.6, 9.7, 100.0, 12),
        ]
        guidance_4 = eng.detect_hold_defense({"support_low": 9.8}, self.snap(9.9, {}), bars, {}, self.now)
        self.assertIsNotNone(guidance_4)
        self.assertEqual(guidance_4["guidance_action"], "reduce_structural")

    def test_f2_hold_realization_paths(self) -> None:
        limit_broken = eng.detect_hold_realization({}, self.snap(10.8, {"high": 11.0}), self.kpl({"seal_money": 0}), [], self.now)
        self.assertIsNotNone(limit_broken)
        self.assertEqual(limit_broken["guidance_action"], "limit_up_broken_reduce")

        sealing_hold = eng.detect_hold_realization({}, self.snap(11.0, {"high": 11.0}), self.kpl({"seal_money": 5000.0}), [], self.now)
        self.assertIsNotNone(sealing_hold)
        self.assertEqual(sealing_hold["guidance_action"], "limit_up_sealing_hold")

        bars = [self.bar(10, 20, 10.9, 10.95, 10.6, 10.65, 100.0, 12)]
        fading = eng.detect_hold_realization({"target": 10.8}, self.snap(10.6, {"high": 10.9}), self.kpl({"net_money": 100.0}), bars, self.now)
        self.assertIsNotNone(fading)
        self.assertEqual(fading["guidance_action"], "target_hit_fading_reduce")

        stale_kpl = eng.detect_hold_realization({"target": 10.5}, self.snap(10.6, {"high": 10.6}), {"status": "missing"}, [], self.now)
        self.assertIsNotNone(stale_kpl)
        self.assertEqual(stale_kpl.get("gate_cap"), "observe")

    def test_f3_hold_deterioration_paths(self) -> None:
        snapshot = self.snap(10.02, {"amount": 10050.0, "volume": 100000.0, "high": 10.1})
        bars = [
            self.bar(10, 10, 10.0, 10.05, 9.98, 10.0, 100.0, 12),
            self.bar(10, 15, 10.0, 10.04, 9.97, 10.01, 100.0, 12),
            self.bar(10, 20, 10.01, 10.03, 9.99, 10.0, 100.0, 12),
        ]
        fired = eng.detect_hold_deterioration({}, snapshot, self.kpl({"active_buy_ratio": 0.40}), bars, self.now)
        self.assertIsNotNone(fired)
        self.assertEqual(fired["guidance_action"], "weakening_reduce_watch")

        early = eng.detect_hold_deterioration(
            {},
            snapshot,
            self.kpl({"active_buy_ratio": 0.40}),
            bars,
            dt.datetime(2026, 6, 12, 9, 50),
        )
        self.assertIsNone(early)

    def test_f4_watch_breakout_paths(self) -> None:
        boundaries = {
            "allow": True,
            "trigger_price": 10.4,
            "support_price": 10.2,
            "stop_price": 10.1,
            "target_price": 10.9,
            "boundary_sources": ["closed_5min"],
        }
        bars = [
            self.bar(10, 20, 10.3, 10.35, 10.25, 10.3, 100.0, 11),
            self.bar(10, 20, 10.35, 10.55, 10.3, 10.5, 200.0, 12),
        ]
        snapshot = self.snap(10.5, {"limit_up": 11.0})
        state: JsonObject = {}
        guidance = eng.detect_watch_breakout({}, snapshot, self.kpl({"net_money": 500.0, "active_buy_ratio": 0.55}), bars, boundaries, self.now, state)
        self.assertIsNotNone(guidance)
        self.assertEqual(guidance["guidance_action"], "manual_entry_condition_met")
        self.assertTrue(state.get("f4_breakout_bar_time"))

        dedup = eng.detect_watch_breakout({}, snapshot, self.kpl({"net_money": 500.0, "active_buy_ratio": 0.55}), bars, boundaries, self.now, state)
        self.assertIsNone(dedup)

        follow_up_bars = bars + [self.bar(10, 25, 10.5, 10.5, 10.3, 10.35, 80.0, 12)]
        failed = eng.detect_watch_breakout(
            {},
            snapshot,
            self.kpl({"net_money": 500.0, "active_buy_ratio": 0.55}),
            follow_up_bars,
            boundaries,
            dt.datetime(2026, 6, 12, 10, 32, 0),
            state,
        )
        self.assertIsNotNone(failed)
        self.assertEqual(failed["guidance_action"], "breakout_failed_stand_aside")

        low_volume_state: JsonObject = {}
        low_volume_bars = [
            self.bar(10, 20, 10.3, 10.35, 10.25, 10.3, 100.0, 11),
            self.bar(10, 20, 10.35, 10.55, 10.3, 10.5, 110.0, 12),
        ]
        blocked_low_volume = eng.detect_watch_breakout(
            {},
            snapshot,
            self.kpl({"net_money": 500.0, "active_buy_ratio": 0.55}),
            low_volume_bars,
            boundaries,
            self.now,
            low_volume_state,
        )
        self.assertIsNone(blocked_low_volume)

        tight_headroom = eng.detect_watch_breakout(
            {},
            self.snap(10.85, {"limit_up": 11.0}),
            self.kpl({"net_money": 500.0, "active_buy_ratio": 0.55}),
            bars,
            boundaries,
            self.now,
            {},
        )
        self.assertIsNone(tight_headroom)

    def test_f5_watch_pullback_paths(self) -> None:
        snapshot = self.snap(10.3, {"high": 10.6, "amount": 10250.0, "volume": 100000.0})
        bars = [
            self.bar(10, 15, 10.4, 10.5, 10.3, 10.35, 100.0, 12),
            self.bar(10, 20, 10.35, 10.4, 10.28, 10.3, 100.0, 12),
        ]
        boundaries = {"allow": True, "support_price": 10.2}
        holding = eng.detect_watch_pullback({}, snapshot, self.kpl({"net_money": 100.0}), bars, boundaries, self.now)
        self.assertIsNotNone(holding)
        self.assertEqual(holding["guidance_action"], "pullback_holding_watch")

        weak_snapshot = self.snap(10.1, {"high": 10.6, "amount": 10300.0, "volume": 100000.0})
        weak_bars = [
            self.bar(10, 15, 10.4, 10.45, 10.1, 10.15, 100.0, 12),
            self.bar(10, 20, 10.15, 10.2, 10.05, 10.1, 100.0, 12),
        ]
        momentum_lost = eng.detect_watch_pullback({}, weak_snapshot, self.kpl({"net_money": -200.0}), weak_bars, boundaries, self.now)
        self.assertIsNotNone(momentum_lost)
        self.assertEqual(momentum_lost["guidance_action"], "momentum_lost_drop")

    def test_f6_kpl_escalation_paths(self) -> None:
        state: JsonObject = {}
        confirmed = eng.detect_kpl_escalation({"kpl_phase": "CONFIRMED"}, self.snap(10.5, {}), self.now, state)
        self.assertIsNotNone(confirmed)
        self.assertEqual(confirmed.get("gate_cap"), "observe")

        dedup = eng.detect_kpl_escalation({"kpl_phase": "CONFIRMED"}, self.snap(10.5, {}), self.now, state)
        self.assertIsNone(dedup)

        execution = eng.detect_kpl_escalation({"kpl_phase": "EXECUTION"}, self.snap(10.5, {}), self.now, state)
        self.assertIsNotNone(execution)

    def test_prior_and_gate_rules(self) -> None:
        self.assertEqual(eng.prior_level({"role": "hold"}), 2)
        self.assertEqual(eng.prior_level({"scorecard_family": "kpl_lock_king"}), 2)
        self.assertEqual(eng.prior_level({"source_family": "ths_self_selected"}), 1)
        self.assertEqual(eng.prior_level({}), 0)

        freshness = {"snapshot_fresh": True, "last_closed_5m_fresh": True, "closed_bar_count": 5}
        defense_detection = {
            "signal_family": "F1_hold_defense",
            "direction": "risk",
            "evidence_sources": ["closed_5min_two_bars_below_support"],
        }
        level, _ = eng.assign_gate_level(defense_detection, 2, freshness, [])
        self.assertEqual(level, "high_conviction")

        breakout_detection = {
            "signal_family": "F4_watch_breakout_confirm",
            "direction": "bullish",
            "evidence_sources": [
                "closed_5min_breakout_close",
                "volume_ratio_2.0_vs_5day_same_slot",
                "kpl_net_money_positive",
            ],
        }
        self.assertEqual(eng.assign_gate_level(breakout_detection, 2, freshness, [])[0], "high_conviction")
        self.assertEqual(eng.assign_gate_level(breakout_detection, 1, freshness, [])[0], "manual_review")
        self.assertEqual(eng.assign_gate_level(breakout_detection, 0, freshness, [])[0], "observe")
        self.assertEqual(
            eng.assign_gate_level(breakout_detection, 2, freshness, ["opening_block_before_0940"])[0],
            "observe",
        )

    def test_forbidden_zone_rules(self) -> None:
        defense_detection = {
            "signal_family": "F1_hold_defense",
            "direction": "risk",
            "evidence_sources": ["closed_5min_two_bars_below_support"],
        }
        breakout_detection = {
            "signal_family": "F4_watch_breakout_confirm",
            "direction": "bullish",
            "evidence_sources": ["closed_5min_breakout_close"],
        }
        fresh = {"snapshot_fresh": True, "last_closed_5m_fresh": True, "closed_bar_count": 5}
        stale_bars = {"snapshot_fresh": True, "last_closed_5m_fresh": False, "closed_bar_count": 0}

        self.assertEqual(eng.forbidden_zones(defense_detection, stale_bars, "opening_block", 2, {}), [])
        late_zones = eng.forbidden_zones(breakout_detection, fresh, "late_no_entry", 2, {})
        self.assertIn("late_session_no_entry_after_1445", late_zones)
        not_ready_zones = eng.forbidden_zones(
            breakout_detection,
            fresh,
            "normal",
            0,
            {"scorecard_readiness": "not_ready"},
        )
        self.assertIn("source_family_scorecard_not_ready", not_ready_zones)


if __name__ == "__main__":
    unittest.main()
