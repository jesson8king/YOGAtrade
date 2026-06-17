#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for tata_daily_cache_guard (P0.2 of the A-plan)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import tata_daily_cache_guard as guard_mod


class GuardTempBase:
    def __init__(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="tata_daily_cache_guard_")
        self.base_path = Path(self.tempdir.name)
        self.track_path = self.base_path / "track"
        self.daily_cache_path = self.base_path / "daily_cache"
        self.track_path.mkdir(parents=True, exist_ok=True)
        self.daily_cache_path.mkdir(parents=True, exist_ok=True)
        self.originals = (guard_mod.BASE_PATH, guard_mod.TRACK_PATH, guard_mod.DAILY_CACHE_PATH)
        guard_mod.BASE_PATH = self.base_path
        guard_mod.TRACK_PATH = self.track_path
        guard_mod.DAILY_CACHE_PATH = self.daily_cache_path

    def cleanup(self) -> None:
        (guard_mod.BASE_PATH, guard_mod.TRACK_PATH, guard_mod.DAILY_CACHE_PATH) = self.originals
        self.tempdir.cleanup()

    def write_daily(self, trade_date: str) -> None:
        day_dir = self.daily_cache_path / trade_date
        day_dir.mkdir(parents=True, exist_ok=True)
        (day_dir / "daily.csv").write_text("ts_code,close\n000001.SZ,11.0\n", encoding="utf-8")


class TestTataDailyCacheGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = GuardTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_daily_present_when_csv_exists(self) -> None:
        self.tmp.write_daily("20260615")
        self.assertTrue(guard_mod.is_daily_present("20260615"))
        self.assertFalse(guard_mod.is_daily_present("20260616"))

    def test_is_weekend(self) -> None:
        self.assertTrue(guard_mod.is_weekend("20260613"))  # Saturday
        self.assertTrue(guard_mod.is_weekend("20260614"))  # Sunday
        self.assertFalse(guard_mod.is_weekend("20260615"))  # Monday

    def test_guard_with_csv_present_returns_clean(self) -> None:
        self.tmp.write_daily("20260615")
        result = guard_mod.guard("20260615", attempt_backfill=False)
        self.assertTrue(result["daily_present"])
        self.assertFalse(result["disabled"])
        self.assertFalse(guard_mod.is_intraday_push_disabled("20260615"))

    def test_guard_with_csv_missing_no_backfill_writes_disable_flag(self) -> None:
        result = guard_mod.guard("20260615", attempt_backfill=False)
        self.assertFalse(result["daily_present"])
        self.assertTrue(result["disabled"])
        self.assertTrue(guard_mod.is_intraday_push_disabled("20260615"))
        flag = json.loads(guard_mod.disable_flag_path("20260615").read_text(encoding="utf-8"))
        self.assertEqual(flag["reason"], "daily_csv_missing")
        self.assertEqual(flag["trade_date"], "20260615")

    def test_guard_skips_weekend(self) -> None:
        result = guard_mod.guard("20260614", attempt_backfill=False)
        self.assertTrue(result["skipped_weekend"])
        self.assertFalse(result["disabled"])
        self.assertFalse(guard_mod.is_intraday_push_disabled("20260614"))

    def test_guard_clears_flag_when_data_recovered(self) -> None:
        guard_mod.write_disable_flag("20260615", "manual_test", "fake")
        self.assertTrue(guard_mod.is_intraday_push_disabled("20260615"))
        self.tmp.write_daily("20260615")
        result = guard_mod.guard("20260615", attempt_backfill=False)
        self.assertTrue(result["daily_present"])
        self.assertFalse(guard_mod.is_intraday_push_disabled("20260615"))

    def test_backfill_failure_writes_disable_flag(self) -> None:
        def fail_backfill(trade_date: str) -> tuple[bool, str]:
            return False, "fake_tushare_quota_exhausted"

        original = guard_mod.backfill_via_data_hub
        guard_mod.backfill_via_data_hub = fail_backfill
        try:
            result = guard_mod.guard("20260615", attempt_backfill=True)
        finally:
            guard_mod.backfill_via_data_hub = original
        self.assertTrue(result["backfill_attempted"])
        self.assertFalse(result["backfill_ok"])
        self.assertEqual(result["backfill_detail"], "fake_tushare_quota_exhausted")
        self.assertTrue(result["disabled"])

    def test_backfill_success_clears_state(self) -> None:
        def succeed_backfill(trade_date: str) -> tuple[bool, str]:
            self.tmp.write_daily(trade_date)
            return True, "fake_ok"

        guard_mod.write_disable_flag("20260615", "stale", "")
        original = guard_mod.backfill_via_data_hub
        guard_mod.backfill_via_data_hub = succeed_backfill
        try:
            result = guard_mod.guard("20260615", attempt_backfill=True)
        finally:
            guard_mod.backfill_via_data_hub = original
        self.assertTrue(result["daily_present"])
        self.assertFalse(result["disabled"])
        self.assertFalse(guard_mod.is_intraday_push_disabled("20260615"))


if __name__ == "__main__":
    unittest.main()
