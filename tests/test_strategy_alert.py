#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the read-only YOGA strategy alert module."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_strategy_alert as alert


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class StrategyAlertTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.track = self.base / "track"
        self.reports = self.base / "reports"
        self.track.mkdir(parents=True, exist_ok=True)
        self.reports.mkdir(parents=True, exist_ok=True)
        self.original_track = alert.TRACK_PATH
        self.original_reports = alert.REPORTS_PATH
        self.original_validated = dict(alert.VALIDATED_STRATEGIES)
        self.original_push = alert.urgent_push_wechat
        alert.TRACK_PATH = self.track
        alert.REPORTS_PATH = self.reports
        alert.VALIDATED_STRATEGIES["ai_focus"] = True
        alert.VALIDATED_STRATEGIES["catalyst_hunter"] = False
        alert.urgent_push_wechat = lambda title, content, module="": True
        self.lock_king = self.track / "lock_king_marker.json"
        self.lock_king.write_text('{"ok": true}', encoding="utf-8")
        self.yoga_state = self.track / "yoga_state.json"
        self.yoga_state.write_text('{"ok": true}', encoding="utf-8")
        write_json(
            self.track / "ai_focus.json",
            {
                "date": "20260528",
                "generated_at": "2026-05-28T19:00:00",
                "positions": [{"ts_code": "300265.SZ", "name": "通光线缆", "source": "position"}],
                "top10": [
                    {"ts_code": "600406.SH", "name": "国电南瑞", "inst_score": 80.0, "source": "intel_auto"},
                    {"ts_code": "600745.SH", "name": "闻泰科技", "inst_score": 79.0, "source": "intel_auto"},
                    {"ts_code": "601138.SH", "name": "工业富联", "inst_score": 77.0, "source": "trend_rider"},
                    {"ts_code": "000001.SZ", "name": "平安银行", "inst_score": 10.0, "source": "hunter"},
                ],
            },
        )
        write_json(
            self.track / "catalyst_t1t2_replay_latest.json",
            {
                "selected_rule": {
                    "pct_min": -2.0,
                    "pct_max": 1.0,
                    "turnover_min": 1.0,
                    "turnover_max": 20.0,
                    "amplitude_min": 4.0,
                    "amplitude_max": 8.0,
                    "mv_min": 200.0,
                    "mv_max": 500.0,
                    "sector_chg_min": 1.5,
                    "sector_chg_max": 3.0,
                }
            },
        )
        write_json(
            self.track / "catalyst_hunter_20260528.json",
            {
                "date": "20260528",
                "candidates": [
                    {
                        "ts_code": "002138.SZ",
                        "name": "顺络电子",
                        "source": "catalyst_hunter",
                        "sector": "通信",
                        "sector_chg": 2.39,
                        "turnover_rate": 7.0,
                        "avg_amplitude": 6.1,
                        "total_mv": 395.1,
                        "pct_chg": 0.82,
                        "entry_zone": [47.53, 49.49],
                        "target": 50.96,
                        "catalyst_source_score": 68.8,
                    },
                    {
                        "ts_code": "688099.SH",
                        "name": "晶晨股份",
                        "source": "catalyst_hunter",
                        "sector": "通信",
                        "sector_chg": 2.4,
                        "turnover_rate": 5.0,
                        "avg_amplitude": 5.1,
                        "total_mv": 320.0,
                        "pct_chg": 0.2,
                        "entry_zone": [111.16, 115.75],
                        "target": 119.18,
                        "catalyst_source_score": 66.6,
                    },
                    {
                        "ts_code": "688785.SH",
                        "name": "恒运昌",
                        "source": "catalyst_hunter",
                        "sector": "芯片",
                        "sector_chg": 2.0,
                        "turnover_rate": 4.0,
                        "avg_amplitude": 5.0,
                        "total_mv": 410.0,
                        "pct_chg": 0.5,
                        "entry_zone": [370.04, 383.95],
                        "target": 395.36,
                        "catalyst_source_score": 65.5,
                    },
                    {
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "source": "catalyst_hunter",
                        "sector": "银行",
                        "sector_chg": 0.5,
                        "turnover_rate": 0.8,
                        "avg_amplitude": 2.0,
                        "total_mv": 1200.0,
                        "pct_chg": 3.5,
                        "entry_zone": [10.0, 10.2],
                        "target": 10.8,
                        "catalyst_source_score": 10.0,
                    },
                ],
            },
        )

    def tearDown(self) -> None:
        alert.TRACK_PATH = self.original_track
        alert.REPORTS_PATH = self.original_reports
        alert.VALIDATED_STRATEGIES.clear()
        alert.VALIDATED_STRATEGIES.update(self.original_validated)
        alert.urgent_push_wechat = self.original_push
        self.tempdir.cleanup()

    def test_alert_only_includes_validated_strategies(self) -> None:
        text = alert.render_alert_text(
            [{"ts_code": "600406.SH", "name": "国电南瑞", "inst_score": 80.0, "source": "intel_auto"}],
            [{"ts_code": "002138.SZ", "name": "顺络电子", "sector": "通信", "entry_zone": [47.53, 49.49], "target": 50.96}],
            [],
        )

        self.assertIn("国电南瑞", text)
        self.assertIn("顺络电子", text)
        self.assertNotIn("平安银行", text)

    def test_alert_text_contains_disclaimer(self) -> None:
        text = alert.render_alert_text([], [], [])

        self.assertIn("仅供人工参考", text)
        self.assertIn("不构成投资意见", text)

    def test_alert_text_passes_forbidden_ui_scan(self) -> None:
        text = alert.render_alert_text([], [], [])

        alert.assert_ui_text_allowed(text)

    def test_alert_disabled_by_default(self) -> None:
        os.environ["YOGA_STRATEGY_ALERT_ENABLED"] = "0"
        payload = alert.build_alert_payload(alert.dt.datetime(2026, 5, 28, 9, 15, 0))

        self.assertIsNone(payload)

    def test_alert_does_not_modify_lock_king_or_yoga_state(self) -> None:
        os.environ["YOGA_STRATEGY_ALERT_ENABLED"] = "1"
        before_lock = self.lock_king.read_text(encoding="utf-8")
        before_state = self.yoga_state.read_text(encoding="utf-8")

        payload = alert.build_alert_payload(alert.dt.datetime(2026, 5, 28, 9, 15, 0))

        self.assertIsNotNone(payload)
        self.assertEqual(self.lock_king.read_text(encoding="utf-8"), before_lock)
        self.assertEqual(self.yoga_state.read_text(encoding="utf-8"), before_state)

    def test_alert_records_audit_log(self) -> None:
        os.environ["YOGA_STRATEGY_ALERT_ENABLED"] = "1"

        payload = alert.build_alert_payload(alert.dt.datetime(2026, 5, 28, 9, 15, 0))

        self.assertIsNotNone(payload)
        audit_path = self.track / "strategy_alert_audit.jsonl"
        rows = audit_path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(rows), 1)
        record = json.loads(rows[0])
        self.assertEqual(record["sent_to"], "wechat")
        self.assertIn("600406.SH", record["codes"])
        self.assertIn("intel_auto", record["source"])
        self.assertIn("position", record["source"])
        self.assertIn("trend_rider", record["source"])
        self.assertTrue(record["shadow_only"])
        self.assertFalse(record["main_push_allowed"])
        self.assertFalse(record["auto_trade_eligible"])
        self.assertFalse(record["external_route_connected"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
