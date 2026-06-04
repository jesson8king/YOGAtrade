#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_opening_scenario_validator as mod


class TestOpeningScenarioValidatorPrior(unittest.TestCase):
    def sample_bars(self) -> list[mod.MinuteBar]:
        return [
            {"time": "09:31:00", "open": 10.0, "high": 10.1, "low": 9.98, "close": 10.0, "vol": 1000.0, "amount": 10000.0},
            {"time": "09:32:00", "open": 10.0, "high": 10.2, "low": 9.99, "close": 10.15, "vol": 1400.0, "amount": 14000.0},
            {"time": "09:33:00", "open": 10.15, "high": 10.25, "low": 10.1, "close": 10.22, "vol": 1600.0, "amount": 16000.0},
            {"time": "09:34:00", "open": 10.22, "high": 10.3, "low": 10.18, "close": 10.28, "vol": 1800.0, "amount": 18000.0},
            {"time": "09:35:00", "open": 10.28, "high": 10.35, "low": 10.24, "close": 10.31, "vol": 2000.0, "amount": 20000.0},
        ]

    def sample_tactic(self) -> dict[str, object]:
        return {
            "name": "示例股",
            "support_low": 9.8,
            "stop_loss": 9.7,
            "abort_price": 9.75,
            "attack_price": 10.1,
            "resistance_high": 10.2,
            "target": 10.8,
        }

    def test_evaluate_one_applies_prior_ranking_bonus_only(self) -> None:
        row = mod.evaluate_one(
            "301205.SZ",
            self.sample_tactic(),
            self.sample_bars(),
            "20260527",
            "t1005",
            {"ready": False},
            {
                "trust_level": "L_SHADOW",
                "prior_age_days": 1,
                "runtime_boundary": {
                    "trigger_allowed": False,
                    "ranking_allowed": True,
                    "explanation_allowed": True,
                },
                "dragon_tiger_strength": 1066607867.81,
                "late_structure_prior": "late_acceleration",
            },
        )

        self.assertGreater(float(row["ranking_bonus"]), 0.0)
        self.assertIn("prior_late_acceleration_supports_ranking_only", row["ranking_reasons"])
        self.assertIn("prior_dragon_tiger_positive_supports_ranking_only", row["ranking_reasons"])
        self.assertEqual(row["market_intel_prior_context"]["trust_level"], "L_SHADOW")

    def test_evaluate_one_rejects_triggerable_prior_context(self) -> None:
        with self.assertRaises(AssertionError):
            mod.evaluate_one(
                "301205.SZ",
                self.sample_tactic(),
                self.sample_bars(),
                "20260527",
                "t1005",
                {"ready": False},
                {
                    "runtime_boundary": {
                        "trigger_allowed": True,
                        "ranking_allowed": True,
                        "explanation_allowed": True,
                    }
                },
            )

    def test_evaluate_one_allows_empty_prior_context(self) -> None:
        row = mod.evaluate_one(
            "301205.SZ",
            self.sample_tactic(),
            self.sample_bars(),
            "20260527",
            "t1005",
            {"ready": False},
            {},
        )

        self.assertEqual(row["market_intel_prior_context"], {})
        self.assertEqual(row["ranking_bonus"], 0.0)
        self.assertEqual(row["ranking_reasons"], [])

    def test_mode_output_paths_keep_without_prior_off_latest_path(self) -> None:
        paths = mod.mode_output_paths("20260527", "t1005", "without_prior")
        self.assertTrue(str(paths["json"]).endswith("opening_scenario_20260527_t1005_without_prior.json"))
        self.assertNotIn("latest", paths)

    def test_build_compare_payload_records_both_paths(self) -> None:
        payload = mod.build_compare_payload(
            {"date": "20260527", "phase": "t1005", "rows": [{"ts_code": "301205.SZ", "ranking_bonus": 0.05, "ranking_reasons": ["x"], "scenario": "A", "score_A": 0.7, "score_C": 0.1}]},
            {"date": "20260527", "phase": "t1005", "rows": [{"ts_code": "301205.SZ", "ranking_bonus": 0.0, "ranking_reasons": [], "scenario": "A", "score_A": 0.7, "score_C": 0.1}]},
            {"with_prior_json": "/tmp/with.json", "without_prior_json": "/tmp/without.json"},
        )
        self.assertEqual(payload["with_prior_path"], "/tmp/with.json")
        self.assertEqual(payload["without_prior_path"], "/tmp/without.json")
        self.assertEqual(payload["rows"][0]["with_prior_ranking_bonus"], 0.05)
        self.assertEqual(payload["rows"][0]["without_prior_ranking_bonus"], 0.0)

    def test_build_report_prefers_manual_positions_over_stale_brief_holdings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            brief_path = Path(temp_dir) / "brief_20260531.json"
            brief_path.write_text(
                json.dumps(
                    {
                        "tactics": {
                            "position_tactics": {
                                "300265.SZ": {"stock_name": "通光线缆"},
                                "600487.SH": {"stock_name": "亨通光电"},
                            }
                        },
                        "rich_analysis": {},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            old_cutoff_datetime = mod.cutoff_datetime
            old_latest_brief_path = mod.latest_brief_path
            old_load_manual_position_universe = mod.load_manual_position_universe
            old_load_market_watch_universe = mod.load_market_watch_universe
            old_load_market_intel_prior_context = mod.load_market_intel_prior_context
            old_load_local_port_bars = mod.load_local_port_bars
            old_fetch_kpl_redball_summary = mod.fetch_kpl_redball_summary
            old_evaluate_one = mod.evaluate_one
            try:
                mod.cutoff_datetime = lambda trade_date, phase: dt.datetime.now() - dt.timedelta(minutes=1)
                mod.latest_brief_path = lambda trade_date, brief_date: brief_path
                mod.load_manual_position_universe = lambda base_path, trade_date: [
                    {"ts_code": "300265.SZ", "name": "通光线缆"},
                    {"ts_code": "002185.SZ", "name": "华天科技"},
                ]
                mod.load_market_watch_universe = lambda base_path, trade_date: []
                mod.load_market_intel_prior_context = lambda base_path, trade_date: {}
                mod.load_local_port_bars = lambda ts_code, trade_date: []
                mod.fetch_kpl_redball_summary = lambda ts_code, trade_date, phase, fetch_live: {"ready": False}
                mod.evaluate_one = lambda ts_code, tactic, bars, trade_date, phase, redball_summary, prior_context: {
                    "ts_code": ts_code,
                    "name": str(tactic.get("name") or tactic.get("stock_name") or ts_code),
                    "data_rows": 0,
                    "dropped_bar_count": 0,
                    "reason": "test_only",
                    "scenario": "B",
                    "score_A": 0.0,
                    "score_C": 0.0,
                    "trigger_spec": {},
                    "evidence": [],
                }
                report = mod.build_report(
                    argparse.Namespace(
                        date="20260601",
                        phase="t0925",
                        fetch_live=False,
                        brief_date="",
                        prior_context_mode="without_prior",
                    )
                )
            finally:
                mod.cutoff_datetime = old_cutoff_datetime
                mod.latest_brief_path = old_latest_brief_path
                mod.load_manual_position_universe = old_load_manual_position_universe
                mod.load_market_watch_universe = old_load_market_watch_universe
                mod.load_market_intel_prior_context = old_load_market_intel_prior_context
                mod.load_local_port_bars = old_load_local_port_bars
                mod.fetch_kpl_redball_summary = old_fetch_kpl_redball_summary
                mod.evaluate_one = old_evaluate_one

            rows_by_code = {str(row["ts_code"]): row for row in report["rows"]}
            self.assertIn("300265.SZ", rows_by_code)
            self.assertIn("002185.SZ", rows_by_code)
            self.assertNotIn("600487.SH", rows_by_code)
            self.assertTrue(bool(rows_by_code["002185.SZ"]["manual_position_snapshot_missing_script"]))


if __name__ == "__main__":
    unittest.main()
