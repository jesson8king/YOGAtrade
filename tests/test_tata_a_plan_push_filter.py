#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the A-plan P0.1 push filter inside yoga_intraday_urgent_sentinel."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import tata_a_plan_ledger as ledger_mod
import yoga_intraday_urgent_sentinel as sentinel
import tata_daily_cache_guard as guard_mod


class APlanFilterTempBase:
    def __init__(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="tata_a_plan_filter_")
        self.base_path = Path(self.tempdir.name)
        self.track_path = self.base_path / "track"
        self.track_path.mkdir(parents=True, exist_ok=True)
        self.daily_cache_path = self.base_path / "daily_cache"
        self.daily_cache_path.mkdir(parents=True, exist_ok=True)
        self.originals = (
            sentinel.BASE_PATH,
            sentinel.TRACK_DIR,
            guard_mod.BASE_PATH,
            guard_mod.TRACK_PATH,
            guard_mod.DAILY_CACHE_PATH,
            ledger_mod.BASE_PATH,
            ledger_mod.TRACK_PATH,
            ledger_mod.LEDGER_PATH,
        )
        sentinel.BASE_PATH = self.base_path
        sentinel.TRACK_DIR = self.track_path
        guard_mod.BASE_PATH = self.base_path
        guard_mod.TRACK_PATH = self.track_path
        guard_mod.DAILY_CACHE_PATH = self.daily_cache_path
        ledger_mod.BASE_PATH = self.base_path
        ledger_mod.TRACK_PATH = self.track_path
        ledger_mod.LEDGER_PATH = self.track_path / "tata_a_plan_truth_ledger.csv"

    def cleanup(self) -> None:
        (
            sentinel.BASE_PATH,
            sentinel.TRACK_DIR,
            guard_mod.BASE_PATH,
            guard_mod.TRACK_PATH,
            guard_mod.DAILY_CACHE_PATH,
            ledger_mod.BASE_PATH,
            ledger_mod.TRACK_PATH,
            ledger_mod.LEDGER_PATH,
        ) = self.originals
        self.tempdir.cleanup()


class TestAplanEventDecision(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = APlanFilterTempBase()
        os.environ.pop("TATA_A_PLAN_PUSH_FILTER_ENABLED", None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_f1_hold_defense_always_allowed(self) -> None:
        event = {"signal_family": "F1_hold_defense", "ts_code": "603596.SH"}
        allow, reason = sentinel.a_plan_event_decision(event, set())
        self.assertTrue(allow)
        self.assertEqual(reason, "protective_signal_family")

    def test_break_stop_loss_always_allowed(self) -> None:
        event = {"event_type": "break_stop_loss", "ts_code": "603596.SH"}
        allow, reason = sentinel.a_plan_event_decision(event, set())
        self.assertTrue(allow)
        self.assertEqual(reason, "protective_event_type")

    def test_f4_entry_blocked_when_code_not_eligible(self) -> None:
        event = {"signal_family": "F4_watch_breakout_confirm", "ts_code": "300265.SZ"}
        allow, reason = sentinel.a_plan_event_decision(event, set())
        self.assertFalse(allow)
        self.assertEqual(reason, "a_plan_filter:entry_ts_code_not_in_kpl_or_three_line_eligible")

    def test_f4_entry_allowed_when_code_eligible(self) -> None:
        event = {"signal_family": "F4_watch_breakout_confirm", "ts_code": "300265.SZ"}
        allow, reason = sentinel.a_plan_event_decision(event, {"300265.SZ"})
        self.assertTrue(allow)
        self.assertEqual(reason, "entry_from_eligible_family")

    def test_f2_f3_f4b_f5_f6_all_blocked(self) -> None:
        for family in ("F2_hold_realization", "F3_hold_deterioration", "F4b_intraday_strength", "F5_watch_pullback_hold", "F6_kpl_phase_escalation"):
            event = {"signal_family": family, "ts_code": "000001.SZ"}
            allow, reason = sentinel.a_plan_event_decision(event, {"000001.SZ"})
            self.assertFalse(allow, f"{family} should be blocked")
            self.assertTrue(reason.startswith("a_plan_filter:family_not_in_scope:"))

    def test_market_watch_strong_surge_blocked(self) -> None:
        event = {"event_type": "market_watch_strong_surge", "ts_code": "000001.SZ"}
        allow, reason = sentinel.a_plan_event_decision(event, set())
        self.assertFalse(allow)
        self.assertTrue(reason.startswith("a_plan_filter:event_type_not_in_scope:"))


class TestAplanEligibleCodes(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = APlanFilterTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_eligible_codes_union_from_kpl_and_three_line(self) -> None:
        (self.tmp.track_path / "kpl_lock_king_live_guard_20260617_lock_confirmed.json").write_text(
            json.dumps({"candidates": [{"ts_code": "603938.SH"}, {"code": "688456"}]}),
            encoding="utf-8",
        )
        (self.tmp.track_path / "three_line_ai_adjudication_20260617_0945.json").write_text(
            json.dumps({"records": [{"ts_code": "300567.SZ", "priority": "high"}, {"ts_code": "000001.SZ", "priority": "low"}]}),
            encoding="utf-8",
        )
        codes = sentinel.a_plan_eligible_codes("20260617")
        self.assertIn("603938.SH", codes)
        self.assertIn("688456.SH", codes)
        self.assertIn("300567.SZ", codes)
        self.assertNotIn("000001.SZ", codes)

    def test_eligible_codes_empty_when_artifacts_missing(self) -> None:
        codes = sentinel.a_plan_eligible_codes("20260617")
        self.assertEqual(codes, set())


class TestAplanApplyFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = APlanFilterTempBase()
        os.environ.pop("TATA_A_PLAN_PUSH_FILTER_ENABLED", None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_apply_filter_blocks_non_protective_families(self) -> None:
        events = [
            {"signal_family": "F1_hold_defense", "ts_code": "603596.SH"},
            {"signal_family": "F2_hold_realization", "ts_code": "300265.SZ"},
            {"signal_family": "F4_watch_breakout_confirm", "ts_code": "603938.SH"},
            {"event_type": "break_stop_loss", "ts_code": "000050.SZ"},
        ]
        (self.tmp.track_path / "kpl_lock_king_live_guard_20260617_lock_confirmed.json").write_text(
            json.dumps({"candidates": [{"ts_code": "603938.SH"}]}),
            encoding="utf-8",
        )
        audit = sentinel.a_plan_apply_filter(events, "20260617")
        self.assertEqual(audit["events_allowed"], 3)
        self.assertEqual(audit["events_blocked"], 1)
        self.assertIsNone(events[0].get(sentinel.A_PLAN_BLOCKED_REASON_KEY))
        self.assertEqual(
            events[1].get(sentinel.A_PLAN_BLOCKED_REASON_KEY),
            "a_plan_filter:family_not_in_scope:F2_hold_realization",
        )
        self.assertIsNone(events[2].get(sentinel.A_PLAN_BLOCKED_REASON_KEY))
        self.assertIsNone(events[3].get(sentinel.A_PLAN_BLOCKED_REASON_KEY))

    def test_disable_flag_blocks_everything(self) -> None:
        guard_mod.write_disable_flag("20260617", "test", "fake")
        events = [
            {"signal_family": "F1_hold_defense", "ts_code": "603596.SH"},
            {"signal_family": "F4_watch_breakout_confirm", "ts_code": "603938.SH"},
        ]
        audit = sentinel.a_plan_apply_filter(events, "20260617")
        self.assertTrue(audit["disabled_by_flag"])
        self.assertEqual(audit["events_blocked"], 2)
        for event in events:
            self.assertEqual(
                event.get(sentinel.A_PLAN_BLOCKED_REASON_KEY),
                "a_plan_filter:daily_cache_disable_flag",
            )

    def test_env_kill_switch_bypasses_filter(self) -> None:
        os.environ["TATA_A_PLAN_PUSH_FILTER_ENABLED"] = "0"
        events = [{"signal_family": "F5_watch_pullback_hold", "ts_code": "300265.SZ"}]
        try:
            audit = sentinel.a_plan_apply_filter(events, "20260617")
        finally:
            os.environ.pop("TATA_A_PLAN_PUSH_FILTER_ENABLED", None)
        self.assertFalse(audit["filter_enabled"])
        self.assertEqual(audit["events_allowed"], 1)
        self.assertIsNone(events[0].get(sentinel.A_PLAN_BLOCKED_REASON_KEY))


class TestAplanGuardAndLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = APlanFilterTempBase()
        os.environ.pop("TATA_A_PLAN_PUSH_FILTER_ENABLED", None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_guard_result_skips_historical_trade_date(self) -> None:
        result = sentinel.a_plan_guard_result("20260615", should_mutate=True, current_trade_date="20260617")
        self.assertFalse(result["guard_triggered"])
        self.assertEqual(result["skipped_reason"], "historical_trade_date")

    def test_guard_result_runs_guard_for_current_trade_date(self) -> None:
        calls: list[tuple[str, bool]] = []

        def fake_guard(trade_date: str, attempt_backfill: bool) -> dict[str, object]:
            calls.append((trade_date, attempt_backfill))
            return {"trade_date": trade_date, "daily_present": True}

        original = guard_mod.guard
        guard_mod.guard = fake_guard
        try:
            result = sentinel.a_plan_guard_result("20260617", should_mutate=True, current_trade_date="20260617")
        finally:
            guard_mod.guard = original
        self.assertTrue(result["guard_triggered"])
        self.assertEqual(calls, [("20260617", True)])
        self.assertTrue(result["result"]["daily_present"])

    def test_append_pushed_events_to_ledger_persists_allowed_events(self) -> None:
        events = [
            {
                "pushed": True,
                "ts_code": "603938.SH",
                "name": "三孚股份",
                "source_family": "kpl_lock_king",
                "signal_family": "F4_watch_breakout_confirm",
                "close_at_fire": 58.17,
            },
            {
                "pushed": True,
                "ts_code": "603596.SH",
                "name": "伯特利",
                "source_family": "positions",
                "signal_family": "F1_hold_defense",
                "close_at_fire": 34.21,
            },
        ]

        audit = sentinel.a_plan_append_pushed_events_to_ledger(events, "20260617")
        rows = ledger_mod.read_entries()

        self.assertTrue(audit["append_attempted"])
        self.assertEqual(audit["appended_count"], 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["push_kind"], "intraday_f4_entry")
        self.assertEqual(rows[0]["truth_status"], "pending_intraday_guidance_truth")
        self.assertEqual(rows[1]["push_kind"], "intraday_f1_defense")


class TestGuidanceDeliveryReportsAplanReason(unittest.TestCase):
    def test_guidance_delivery_surfaces_blocked_reason(self) -> None:
        event = {
            "gate_level": "manual_review",
            sentinel.A_PLAN_BLOCKED_REASON_KEY: "a_plan_filter:family_not_in_scope:F2_hold_realization",
        }
        delivery = sentinel.guidance_delivery(event)
        self.assertFalse(delivery["pushed"])
        self.assertEqual(delivery["suppressed_reason"], "a_plan_filter:family_not_in_scope:F2_hold_realization")


if __name__ == "__main__":
    unittest.main()
