#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_opening_scenario_prior_compare_summary as mod


class TestOpeningScenarioPriorCompareSummary(unittest.TestCase):
    def test_build_summary_collects_compare_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track" / "opening_scenario"
            track.mkdir(parents=True)
            payload = {
                "date": "20260528",
                "phase": "t1005",
                "rows": [
                    {
                        "ts_code": "301205.SZ",
                        "with_prior_ranking_bonus": 0.05,
                        "without_prior_ranking_bonus": 0.0,
                        "with_prior_scenario": "A",
                        "without_prior_scenario": "B",
                    },
                    {
                        "ts_code": "600487.SH",
                        "with_prior_ranking_bonus": 0.0,
                        "without_prior_ranking_bonus": 0.0,
                        "with_prior_scenario": "DATA_FETCH_FAIL",
                        "without_prior_scenario": "DATA_FETCH_FAIL",
                    },
                ],
            }
            (track / "opening_scenario_compare_20260528_t1005.json").write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            old_track = mod.TRACK_PATH
            old_output = mod.OUTPUT_PATH
            try:
                mod.TRACK_PATH = track
                mod.OUTPUT_PATH = root / "output" / "opening_scenario"
                summary = mod.build_summary("20260530", 5, ["t1005"])
            finally:
                mod.TRACK_PATH = old_track
                mod.OUTPUT_PATH = old_output

        self.assertEqual(summary["item_count"], 1)
        item = summary["items"][0]
        self.assertEqual(item["changed_bonus_count"], 1)
        self.assertEqual(item["changed_scenario_count"], 1)
        self.assertEqual(item["symbols"], ["301205.SZ", "600487.SH"])


if __name__ == "__main__":
    unittest.main()
