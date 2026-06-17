#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for tata_a_plan_ledger (P0.3 ledger of the A-plan)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import tata_a_plan_ledger as ledger


class LedgerTempBase:
    def __init__(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="tata_a_plan_ledger_")
        self.base_path = Path(self.tempdir.name)
        self.track_path = self.base_path / "track"
        self.track_path.mkdir(parents=True, exist_ok=True)
        self.originals = (
            ledger.BASE_PATH,
            ledger.TRACK_PATH,
            ledger.LEDGER_PATH,
            ledger.INTRADAY_GUIDANCE_PATH,
            ledger.INTRADAY_TRUTH_PATH,
        )
        ledger.BASE_PATH = self.base_path
        ledger.TRACK_PATH = self.track_path
        ledger.LEDGER_PATH = self.track_path / "tata_a_plan_truth_ledger.csv"
        ledger.INTRADAY_GUIDANCE_PATH = self.track_path / "intraday_guidance"
        ledger.INTRADAY_TRUTH_PATH = self.track_path / "intraday_guidance_truth"
        ledger.INTRADAY_GUIDANCE_PATH.mkdir(parents=True, exist_ok=True)
        ledger.INTRADAY_TRUTH_PATH.mkdir(parents=True, exist_ok=True)

    def cleanup(self) -> None:
        (
            ledger.BASE_PATH,
            ledger.TRACK_PATH,
            ledger.LEDGER_PATH,
            ledger.INTRADAY_GUIDANCE_PATH,
            ledger.INTRADAY_TRUTH_PATH,
        ) = self.originals
        self.tempdir.cleanup()


class TestTataAplanLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = LedgerTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_creates_header_only(self) -> None:
        ledger.ensure_header()
        self.assertTrue(ledger.LEDGER_PATH.exists())
        rows = ledger.read_entries()
        self.assertEqual(rows, [])

    def test_append_rejects_unknown_push_kind(self) -> None:
        with self.assertRaises(ValueError):
            ledger.append_entry({"entry_date": "20260611", "ts_code": "603938.SH", "push_kind": "anything"})

    def test_append_persists_row(self) -> None:
        ledger.append_entry(
            {
                "entry_date": "20260611",
                "ts_code": "603938.SH",
                "name": "三孚股份",
                "source_family": "kpl_lock_king",
                "push_kind": "pool_overnight",
                "entry_price": 58.17,
                "t1_trade_date": "20260612",
                "t1_high_pct": 1.2378,
                "t1_low_pct": -8.7674,
                "t1_close_pct": -8.7674,
                "hit_3pct": False,
                "stop_2pct": True,
                "truth_status": "resolved",
            }
        )
        rows = ledger.read_entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ts_code"], "603938.SH")
        self.assertTrue(rows[0]["event_key"])
        self.assertEqual(rows[0]["hit_3pct"], "0")
        self.assertEqual(rows[0]["stop_2pct"], "1")
        self.assertEqual(rows[0]["truth_status"], "resolved")

    def test_backfill_from_truth_resolutions_extracts_pool_members_only(self) -> None:
        with (self.tmp.track_path / "high_conviction_truth_resolution_20260611.json").open("w", encoding="utf-8") as fh:
            json.dump(
                {
                    "trade_date": "20260611",
                    "rows": [
                        {
                            "ts_code": "603938.SH",
                            "name": "三孚股份",
                            "entry_price": 58.17,
                            "t1_trade_date": "20260612",
                            "t1_high_pct": 1.24,
                            "t1_low_pct": -8.77,
                            "t1_close_pct": -8.77,
                            "t2_trade_date": "20260615",
                            "t2_high_pct": 1.22,
                            "t2_low_pct": -7.94,
                            "t2_close_pct": -1.19,
                            "hit_3pct_t1_t2": False,
                            "stop_2pct_t1_t2": True,
                            "truth_status": "resolved",
                            "source_families": ["kpl_lock_king"],
                        },
                        {
                            "ts_code": "000050.SZ",
                            "name": "noise",
                            "truth_status": "resolved",
                            "hit_3pct_t1_t2": True,
                            "stop_2pct_t1_t2": False,
                            "source_families": ["accelerated_evolution"],
                        },
                    ],
                },
                fh,
            )
        with (self.tmp.track_path / "high_conviction_pool_20260611.json").open("w", encoding="utf-8") as fh:
            json.dump(
                {
                    "high_conviction_pool": [
                        {"code": "603938", "ts_code": "603938.SH", "name": "三孚股份"},
                    ]
                },
                fh,
            )
        added = ledger.backfill_from_truth_resolutions("20260601")
        self.assertEqual(added, 1)
        rows = ledger.read_entries()
        self.assertEqual([r["ts_code"] for r in rows], ["603938.SH"])
        self.assertEqual(rows[0]["hit_3pct"], "0")
        self.assertEqual(rows[0]["stop_2pct"], "1")
        # idempotency
        again = ledger.backfill_from_truth_resolutions("20260601")
        self.assertEqual(again, 0)
        self.assertEqual(len(ledger.read_entries()), 1)

    def test_summarize_rolling_window(self) -> None:
        for idx, code in enumerate(["A.SZ", "B.SZ", "C.SZ", "D.SZ"]):
            ledger.append_entry(
                {
                    "entry_date": f"2026061{idx}",
                    "ts_code": code,
                    "name": code,
                    "source_family": "kpl_lock_king",
                    "push_kind": "pool_overnight",
                    "hit_3pct": (idx % 2 == 0),
                    "stop_2pct": False,
                    "truth_status": "resolved",
                }
            )
        result = ledger.summarize()
        self.assertEqual(result["n"], 4)
        self.assertAlmostEqual(result["hit_3pct_rate"], 0.5)
        self.assertLess(result["hit_3pct_ci95_lower"], result["hit_3pct_rate"])
        self.assertGreater(result["hit_3pct_ci95_upper"], result["hit_3pct_rate"])
        self.assertFalse(result["hit_3pct_ci95_floor_passed"])
        windowed = ledger.summarize(window=2)
        self.assertEqual(windowed["n"], 2)

    def test_summarize_reports_ci95_floor_pass_when_sample_is_large_enough(self) -> None:
        for idx in range(100):
            ledger.append_entry(
                {
                    "entry_date": f"202607{idx + 1:02d}",
                    "ts_code": f"{idx:06d}.SZ",
                    "name": str(idx),
                    "source_family": "kpl_lock_king",
                    "push_kind": "pool_overnight",
                    "hit_3pct": idx < 70,
                    "stop_2pct": False,
                    "truth_status": "resolved",
                }
            )
        result = ledger.summarize()
        self.assertEqual(result["n"], 100)
        self.assertAlmostEqual(result["hit_3pct_rate"], 0.7)
        self.assertTrue(result["hit_3pct_ci95_floor_passed"])
        self.assertGreaterEqual(result["hit_3pct_ci95_lower"], ledger.HIT3_CI95_FLOOR)

    def test_summarize_uses_latest_row_per_event_key(self) -> None:
        ledger.append_entry(
            {
                "entry_date": "20260617",
                "ts_code": "603938.SH",
                "name": "三孚股份",
                "source_family": "kpl_lock_king",
                "push_kind": "intraday_f4_entry",
                "event_key": "g1",
                "entry_price": 58.17,
                "truth_status": "pending_intraday_guidance_truth",
            }
        )
        ledger.append_entry(
            {
                "entry_date": "20260617",
                "ts_code": "603938.SH",
                "name": "三孚股份",
                "source_family": "kpl_lock_king",
                "push_kind": "intraday_f4_entry",
                "event_key": "g1",
                "entry_price": 58.17,
                "t1_high_pct": 3.5,
                "t1_low_pct": -1.0,
                "t1_close_pct": 2.0,
                "t2_trade_date": "20260618",
                "t2_close_pct": 1.5,
                "hit_3pct": True,
                "stop_2pct": False,
                "truth_status": "resolved",
            }
        )
        result = ledger.summarize()
        self.assertEqual(result["total_pushes_logged"], 1)
        self.assertEqual(result["total_ledger_rows"], 2)
        self.assertEqual(result["n"], 1)
        self.assertAlmostEqual(result["hit_3pct_rate"], 1.0)

    def test_sync_intraday_truth_rows_appends_resolution_for_matching_f4_pending_entry(self) -> None:
        ledger.append_entry(
            {
                "entry_date": "20260617",
                "ts_code": "603938.SH",
                "name": "三孚股份",
                "source_family": "kpl_lock_king",
                "push_kind": "intraday_f4_entry",
                "event_key": "20260617_101500_603938_F4_watch_breakout_confirm",
                "entry_price": 58.17,
                "truth_status": "pending_intraday_guidance_truth",
            }
        )
        audit = ledger.sync_intraday_truth_rows(
            [
                {
                    "guidance_id": "20260617_101500_603938_F4_watch_breakout_confirm",
                    "trade_date": "20260617",
                    "ts_code": "603938.SH",
                    "signal_family": "F4_watch_breakout_confirm",
                    "truth_status": "resolved_t0_t1",
                    "t0_high_pct": 3.2,
                    "t0_low_pct": -1.5,
                    "t0_close_pct": 1.1,
                    "t1_trade_date": "20260618",
                    "t1_close_pct": 2.0,
                }
            ]
        )
        rows = ledger.read_entries()
        latest = ledger.latest_entries_by_event_key(rows)["20260617_101500_603938_F4_watch_breakout_confirm"]
        self.assertEqual(audit["matched_pending_entries"], 1)
        self.assertEqual(audit["appended_count"], 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(latest["truth_status"], "resolved")
        self.assertEqual(latest["hit_3pct"], "1")
        self.assertEqual(latest["stop_2pct"], "0")
        self.assertEqual(latest["t2_trade_date"], "20260618")

    def test_backfill_intraday_pushes_imports_pushed_guidance_and_syncs_truth(self) -> None:
        guidance_path = ledger.INTRADAY_GUIDANCE_PATH / "guidance_20260615.jsonl"
        guidance_path.write_text(
            json.dumps(
                {
                    "guidance_id": "20260615_093308_603596_F1_hold_defense",
                    "record_kind": "guidance",
                    "ts_code": "603596.SH",
                    "name": "伯特利",
                    "signal_family": "F1_hold_defense",
                    "source_family": "gemini_scenario",
                    "price_at_guidance": 27.7,
                    "delivery": {"pushed": True, "suppressed_reason": ""},
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        with (ledger.INTRADAY_TRUTH_PATH / "intraday_guidance_truth_20260615.json").open("w", encoding="utf-8") as fh:
            json.dump(
                {
                    "rows": [
                        {
                            "guidance_id": "20260615_093308_603596_F1_hold_defense",
                            "trade_date": "20260615",
                            "ts_code": "603596.SH",
                            "signal_family": "F1_hold_defense",
                            "truth_status": "resolved_t0_t1",
                            "t0_high_pct": 1.5,
                            "t0_low_pct": -2.2,
                            "t0_close_pct": -1.1,
                            "t1_trade_date": "20260616",
                            "t1_close_pct": 0.8,
                        }
                    ]
                },
                fh,
                ensure_ascii=False,
            )
        payload = ledger.backfill_intraday_pushes("20260615")
        rows = ledger.read_entries()
        latest = ledger.latest_entries_by_event_key(rows)["20260615_093308_603596_F1_hold_defense"]
        self.assertEqual(payload["pending_added"], 1)
        self.assertEqual(payload["truth_sync_summary"][0]["appended_count"], 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(latest["truth_status"], "resolved_protective")
        self.assertEqual(latest["stop_2pct"], "1")
        self.assertEqual(latest["hit_3pct"], "")

    def test_ensure_header_migrates_legacy_ledger_to_event_key_schema(self) -> None:
        legacy_header = [field for field in ledger.FIELD_NAMES if field != "event_key"]
        with ledger.LEDGER_PATH.open("w", encoding="utf-8", newline="") as fh:
            fh.write(",".join(legacy_header) + "\n")
            fh.write("20260611,603938.SH,三孚股份,kpl_lock_king,pool_overnight,58.17,20260612,1.0,-1.0,0.5,20260613,2.0,-2.0,1.2,0,1,resolved,2026-06-17T22:33:38\n")
        rows = ledger.read_entries()
        self.assertEqual(len(rows), 1)
        self.assertIn("event_key", rows[0])
        self.assertTrue(rows[0]["event_key"])


if __name__ == "__main__":
    unittest.main()
