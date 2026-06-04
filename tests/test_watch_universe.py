#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the shared manual copilot stock universe."""

from __future__ import annotations

import json
import tempfile
import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "factor_backtest"))

import factor_backtest.intraday_watch as intraday_watch
import yoga_intraday_urgent_sentinel as urgent_sentinel
from yoga_watch_universe import (
    load_manual_position_universe,
    load_market_watch_universe,
    load_market_intel_prior_context,
    manual_position_coverage,
)


def write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def make_snapshot(root: Path) -> None:
    write_json(
        root / "track" / "manual_position_snapshot_20260526.json",
        {
            "snapshot_date": "20260526",
            "source": "broker_position_screenshot",
            "read_only": True,
            "trading_chain_connected": False,
            "positions_json_updated": False,
            "positions": [
                {"ts_code": "603005.SH", "name": "晶方科技", "quantity": 200, "available_quantity": 0, "cost_price": 47.065},
                {"ts_code": "601609.SH", "name": "金田股份", "quantity": 3000, "cost_price": 13.799},
            ],
        },
    )


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


class WatchUniverseTest(unittest.TestCase):
    def test_manual_position_universe_uses_latest_snapshot_and_brief_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            make_snapshot(root)
            write_json(
                root / "intel" / "brief_20260526.json",
                {
                    "tactics": {
                        "position_tactics": {
                            "601609.SH": {
                                "stock_name": "金田股份",
                                "support": "13.20",
                                "stop_loss": "12.90",
                                "target": "14.50",
                            }
                        }
                    },
                    "rich_analysis": {},
                },
            )

            rows = load_manual_position_universe(root, "20260527")
            by_code = {str(row["ts_code"]): row for row in rows}
            coverage = manual_position_coverage(root, "20260527")

            self.assertEqual(sorted(by_code), ["601609.SH", "603005.SH"])
            self.assertEqual(by_code["603005.SH"]["available_quantity"], 0)
            self.assertFalse(bool(by_code["603005.SH"]["script_covered"]))
            self.assertTrue(bool(by_code["601609.SH"]["script_covered"]))
            self.assertEqual(by_code["601609.SH"]["support_low"], 13.2)
            self.assertEqual(coverage["uncovered_codes"], ["603005.SH"])

    def test_urgent_sentinel_hold_candidates_include_manual_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            make_snapshot(root)
            old_base_path = urgent_sentinel.BASE_PATH
            old_load_positions = urgent_sentinel.load_positions
            try:
                urgent_sentinel.BASE_PATH = root
                urgent_sentinel.load_positions = lambda: {"positions": []}
                rows = urgent_sentinel.load_hold_candidates("20260527")
            finally:
                urgent_sentinel.BASE_PATH = old_base_path
                urgent_sentinel.load_positions = old_load_positions

            self.assertEqual([row["ts_code"] for row in rows], ["603005.SH", "601609.SH"])
            self.assertEqual({row["source_family"] for row in rows}, {"manual_position_snapshot"})

    def test_intraday_watch_list_starts_with_manual_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            make_snapshot(root)
            old_repo_dir = intraday_watch.cfg.REPO_DIR
            try:
                intraday_watch.cfg.REPO_DIR = root
                rows = intraday_watch.load_manual_position_watch_items("20260527")
            finally:
                intraday_watch.cfg.REPO_DIR = old_repo_dir

            self.assertEqual([row["ts_code"] for row in rows], ["603005.SH", "601609.SH"])
            self.assertEqual({row["role"] for row in rows}, {"hold"})

    def test_market_universe_filters_weak_lock_king_preferred_samples(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_jsonl(
                root / "track" / "kpl_lock_king_live_guard_20260527.jsonl",
                [
                    {
                        "phase": "LOCK_WATCH",
                        "candidates": [
                            {
                                "code": "601600",
                                "name": "中国铝业",
                                "candidate_source": "preferred_sample",
                                "minute_locked": False,
                                "auction_positive": False,
                                "auction_score": None,
                            },
                            {
                                "code": "002741",
                                "name": "光华科技",
                                "candidate_source": "auction_candidate",
                                "minute_locked": True,
                                "auction_positive": True,
                                "auction_score": 100.0,
                            },
                        ],
                    }
                ],
            )

            rows = load_market_watch_universe(root, "20260527")
            by_code = {str(row.get("ts_code")): row for row in rows if row.get("ts_code")}

            self.assertNotIn("601600.SH", by_code)
            self.assertEqual(by_code["002741.SZ"]["source_family"], "kpl_lock_king_shadow")

    def test_market_universe_keeps_catalyst_and_post_close_anchor_separate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "catalyst_hunter_shadow_20260526.json",
                {
                    "date": "20260526",
                    "candidates": [
                        {
                            "ts_code": "603175.SH",
                            "name": "超颖电子",
                            "sector": "通信",
                            "source_payload": {
                                "ts_code": "603175.SH",
                                "name": "超颖电子",
                                "sector": "通信",
                                "reason": "测试催化",
                            },
                        }
                    ],
                },
            )
            write_json(
                root / "track" / "data_harbor_daily_review_20260526.json",
                {
                    "date": "20260526",
                    "strongest_anchor_section": {
                        "full_day_truth_anchor": {
                            "anchors": [{"theme": "有色金属", "trust_level": "L_TRUTH"}]
                        }
                    },
                    "diffusion_targets_section": {
                        "groups": [
                            {
                                "anchor_ref": "anc_1",
                                "items": [{"theme": "新材料概念", "trust_level": "L_CANDIDATE", "reason": "扩散测试"}],
                            }
                        ]
                    },
                },
            )

            rows = load_market_watch_universe(root, "20260527")
            families = [str(row.get("source_family")) for row in rows]

            self.assertIn("s7_catalyst_shadow", families)
            self.assertIn("opening_anchor_post_close", families)
            self.assertIn("opening_anchor_diffusion_post_close", families)
            self.assertTrue(any(bool(row.get("post_close_evaluation_only")) for row in rows))

    def test_market_intel_prior_context_requires_t1_and_lshadow_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "data_harbor_daily_review_20260526.json",
                {
                    "date": "20260526",
                    "market_intel": {
                        "dragon_tiger": [{"ts_code": "301205.SZ", "net_amount": 1066607867.81}],
                        "minute_kline_digest": [{"ts_code": "301205.SZ", "trend": "late_acceleration", "late_return_pct": 2.1}],
                    },
                },
            )

            rows = load_market_intel_prior_context(root, "20260527")

            self.assertIn("301205.SZ", rows)
            self.assertEqual(rows["301205.SZ"]["trust_level"], "L_SHADOW")
            self.assertEqual(rows["301205.SZ"]["prior_age_days"], 1)
            self.assertFalse(rows["301205.SZ"]["runtime_boundary"]["trigger_allowed"])

    def test_market_intel_prior_context_drops_older_than_t1(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "data_harbor_daily_review_20260524.json",
                {
                    "date": "20260524",
                    "market_intel": {
                        "dragon_tiger": [{"ts_code": "301205.SZ", "net_amount": 1.0}],
                    },
                },
            )

            rows = load_market_intel_prior_context(root, "20260527")

            self.assertEqual(rows, {})

    def test_same_day_snapshot_is_not_used_for_intraday_universe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "manual_position_snapshot_20260527.json",
                {
                    "snapshot_date": "20260527",
                    "source": "broker_position_screenshot",
                    "read_only": True,
                    "positions": [{"ts_code": "603005.SH", "name": "晶方科技", "quantity": 200}],
                },
            )

            rows = load_manual_position_universe(root, "20260527")

            self.assertEqual(rows, [])

    def test_expired_catalyst_shadow_is_not_used(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "catalyst_hunter_shadow_20260420.json",
                {
                    "date": "20260420",
                    "candidates": [
                        {
                            "ts_code": "603175.SH",
                            "name": "超颖电子",
                            "source_payload": {"ts_code": "603175.SH", "name": "超颖电子"},
                        }
                    ],
                },
            )

            rows = load_market_watch_universe(root, "20260527")

            self.assertEqual(rows, [])

    def test_latest_empty_catalyst_shadow_does_not_fall_back_to_older_ready_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "catalyst_hunter_shadow_20260525.json",
                {
                    "date": "20260525",
                    "candidates": [
                        {
                            "ts_code": "603175.SH",
                            "name": "超颖电子",
                            "source_payload": {"ts_code": "603175.SH", "name": "超颖电子"},
                        }
                    ],
                },
            )
            write_json(
                root / "track" / "catalyst_hunter_shadow_20260527.json",
                {
                    "date": "20260527",
                    "operation_status": "not_operation_ready",
                    "candidates": [],
                    "filtered_candidates": [
                        {
                            "ts_code": "002015.SZ",
                            "name": "协鑫能科",
                            "shadow_status": "filtered",
                        }
                    ],
                    "summary": {"must_not_alert": True, "must_not_trade": True},
                },
            )

            rows = load_market_watch_universe(root, "20260528")

            self.assertEqual(rows, [])

    def test_post_close_anchor_with_code_does_not_enter_intraday_or_urgent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_json(
                root / "track" / "data_harbor_daily_review_20260526.json",
                {
                    "date": "20260526",
                    "strongest_anchor_section": {
                        "full_day_truth_anchor": {
                            "anchors": [
                                {
                                    "theme": "有色金属",
                                    "representative_code": "600000.SH",
                                    "trust_level": "L_TRUTH",
                                }
                            ]
                        }
                    },
                    "diffusion_targets_section": {"groups": []},
                },
            )
            old_repo_dir = intraday_watch.cfg.REPO_DIR
            old_base_path = urgent_sentinel.BASE_PATH
            old_load_positions = urgent_sentinel.load_positions
            try:
                intraday_watch.cfg.REPO_DIR = root
                urgent_sentinel.BASE_PATH = root
                urgent_sentinel.load_positions = lambda: {"positions": []}
                intraday_rows = intraday_watch.load_market_watch_items("20260527")
                urgent_rows = urgent_sentinel.load_market_watch_candidates("20260527")
            finally:
                intraday_watch.cfg.REPO_DIR = old_repo_dir
                urgent_sentinel.BASE_PATH = old_base_path
                urgent_sentinel.load_positions = old_load_positions

            self.assertNotIn("600000.SH", [row.get("ts_code") for row in intraday_rows])
            self.assertNotIn("600000.SH", [row.get("ts_code") for row in urgent_rows])


if __name__ == "__main__":
    unittest.main()
