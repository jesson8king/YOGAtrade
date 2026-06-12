#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


class TestIntradayGuidanceTruthResolver(unittest.TestCase):
    def test_build_resolves_t0_t1_from_daily_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "track" / "intraday_guidance").mkdir(parents=True)
            (base / "daily_cache" / "20260612").mkdir(parents=True)
            (base / "daily_cache" / "20260613").mkdir(parents=True)

            guidance_row = {
                "schema_version": "intraday_guidance_v1",
                "record_kind": "guidance",
                "guidance_id": "20260612_103000_300265_F4_watch_breakout_confirm",
                "ts": "2026-06-12T10:30:00",
                "trade_date": "20260612",
                "ts_code": "300265.SZ",
                "name": "通光线缆",
                "role": "watch",
                "source_family": "hunter_plan",
                "signal_family": "F4_watch_breakout_confirm",
                "guidance_action": "manual_entry_condition_met",
                "gate_level": "high_conviction",
                "direction": "bullish",
                "price_at_guidance": 10.0,
            }
            supplement_row = {
                "schema_version": "intraday_guidance_v1",
                "record_kind": "close_supplement",
                "guidance_id": guidance_row["guidance_id"],
                "trade_date": "20260612",
                "ts_code": "300265.SZ",
                "t0_after_approx": True,
                "t0_close_price": 10.4,
                "t0_day_high": 10.8,
                "t0_day_low": 9.9,
            }
            guidance_path = base / "track" / "intraday_guidance" / "guidance_20260612.jsonl"
            guidance_path.write_text(
                json.dumps(guidance_row, ensure_ascii=False) + "\n" + json.dumps(supplement_row, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            daily_20260612 = textwrap.dedent(
                """\
                ts_code,open,high,low,close,pre_close
                300265.SZ,9.80,10.90,9.70,10.40,9.60
                """
            )
            daily_20260613 = textwrap.dedent(
                """\
                ts_code,open,high,low,close,pre_close
                300265.SZ,10.50,10.70,10.10,10.60,10.40
                """
            )
            (base / "daily_cache" / "20260612" / "daily.csv").write_text(daily_20260612, encoding="utf-8")
            (base / "daily_cache" / "20260613" / "daily.csv").write_text(daily_20260613, encoding="utf-8")

            env = os.environ.copy()
            env["YOGA_BASE_PATH"] = str(base)
            result = subprocess.run(
                [sys.executable, str(ROOT / "yoga_intraday_guidance_truth_resolver.py"), "build", "--date", "20260612"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(result.stdout)
            self.assertEqual(payload["record_count"], 1)
            row = payload["rows"][0]
            self.assertEqual(row["truth_status"], "resolved_t0_t1")
            self.assertEqual(row["t0_close_pct"], 4.0)
            self.assertEqual(row["t1_close_pct"], 6.0)
            self.assertTrue(row["t0_after_approx"])

    def test_build_window_writes_recent_guidance_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "track" / "intraday_guidance").mkdir(parents=True)
            (base / "daily_cache" / "20260611").mkdir(parents=True)
            (base / "daily_cache" / "20260612").mkdir(parents=True)
            (base / "daily_cache" / "20260613").mkdir(parents=True)

            row_1 = {
                "schema_version": "intraday_guidance_v1",
                "record_kind": "guidance",
                "guidance_id": "20260611_103000_300265_F4_watch_breakout_confirm",
                "ts": "2026-06-11T10:30:00",
                "trade_date": "20260611",
                "ts_code": "300265.SZ",
                "name": "通光线缆",
                "role": "watch",
                "source_family": "hunter_plan",
                "signal_family": "F4_watch_breakout_confirm",
                "guidance_action": "manual_entry_condition_met",
                "gate_level": "high_conviction",
                "direction": "bullish",
                "price_at_guidance": 10.0,
            }
            row_2 = dict(row_1)
            row_2["guidance_id"] = "20260612_103000_300265_F4_watch_breakout_confirm"
            row_2["trade_date"] = "20260612"
            row_2["ts"] = "2026-06-12T10:30:00"
            row_2["price_at_guidance"] = 10.2

            (base / "track" / "intraday_guidance" / "guidance_20260611.jsonl").write_text(
                json.dumps(row_1, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (base / "track" / "intraday_guidance" / "guidance_20260612.jsonl").write_text(
                json.dumps(row_2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            (base / "daily_cache" / "20260611" / "daily.csv").write_text(
                "ts_code,open,high,low,close,pre_close\n300265.SZ,9.8,10.9,9.7,10.4,9.6\n",
                encoding="utf-8",
            )
            (base / "daily_cache" / "20260612" / "daily.csv").write_text(
                "ts_code,open,high,low,close,pre_close\n300265.SZ,10.4,10.8,10.1,10.6,10.4\n",
                encoding="utf-8",
            )
            (base / "daily_cache" / "20260613" / "daily.csv").write_text(
                "ts_code,open,high,low,close,pre_close\n300265.SZ,10.6,10.9,10.3,10.7,10.6\n",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["YOGA_BASE_PATH"] = str(base)
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "yoga_intraday_guidance_truth_resolver.py"),
                    "build-window",
                    "--date",
                    "20260612",
                    "--lookback-trade-days",
                    "2",
                    "--write",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(result.stdout)
            self.assertEqual(payload["target_dates"], ["20260611", "20260612"])
            self.assertEqual(len(payload["written_paths"]), 2)
            written = json.loads((base / "track" / "intraday_guidance_truth" / "intraday_guidance_truth_20260611.json").read_text(encoding="utf-8"))
            self.assertEqual(written["rows"][0]["truth_status"], "resolved_t0_t1")


if __name__ == "__main__":
    unittest.main()
