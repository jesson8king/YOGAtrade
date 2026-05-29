#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for manual-only assist signal contract and gates."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "factor_backtest"))

from yoga_assist_boundary_enforcer import (
    DEFAULT_MANIFEST_PATH,
    load_manifest,
    validate_manifest,
    validate_signal_against_manifest,
)
from yoga_assist_freshness_gate import FreshnessDecision
from yoga_assist_signal_bus import SCHEMA_VERSION, route_signals, validate_assist_signal
from factor_backtest.intraday_watch import push_run_degradation_summary


def base_signal() -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "signal_id": "as_test_intraday_watch_300265",
        "ts_event": "2026-05-25T09:34:12+08:00",
        "ts_emit": "2026-05-25T09:34:14+08:00",
        "trading_day": "20260525",
        "session_phase": "am",
        "symbol": "300265.SZ",
        "name": "通光线缆",
        "current_price": 21.2,
        "change_pct": -3.1,
        "module": "intraday_watch",
        "action_class": "MANUAL_CONFIRM",
        "severity": 2,
        "confidence": 0.72,
        "reason_code": "position_drawdown_manual_confirm",
        "human_reason": "持仓跌幅触及人工复核阈值",
        "evidence": {
            "data_freshness_sec": 12,
            "source_chain": ["tushare_rt@09:34:10", "positions@20260525"],
            "fallback_used": False,
            "non_trading_day": False,
            "snapshot_refs": ["track/intraday_snap/300265_20260525_093412.json"],
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": "2026-05-25T09:39:14+08:00",
        "manual_action_required": True,
        "shadow_or_assist": "assist",
    }


def trading_decision() -> FreshnessDecision:
    return {
        "trading_day": "20260525",
        "is_trading_day": True,
        "max_freshness_sec": 30,
        "fallback_used": False,
        "reason": "test",
    }


def temp_output_path(temp_dir: str, name: str) -> Path:
    return Path(temp_dir) / name


class AssistCopilotContractTest(unittest.TestCase):
    def test_valid_manual_confirm_signal_passes_contract_and_manifest(self):
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        signal = base_signal()

        self.assertTrue(validate_manifest(manifest)["ok"])
        self.assertTrue(validate_assist_signal(signal)["ok"])
        self.assertTrue(validate_signal_against_manifest(signal, manifest)["ok"])

    def test_forbidden_buy_token_fails_closed(self):
        signal = base_signal()
        signal["human_reason"] = "BUY now"

        validation = validate_assist_signal(signal)

        self.assertFalse(validation["ok"])
        self.assertIn("forbidden_action_token:human_reason", validation["errors"])

    def test_compliance_boundary_text_with_forbidden_words_passes(self):
        signal = base_signal()
        signal["human_reason"] = "此推送不产生 BUY/AUTO_PASS"

        validation = validate_assist_signal(signal)

        self.assertTrue(validation["ok"])

    def test_forbidden_action_class_fails_closed(self):
        signal = base_signal()
        signal["action_class"] = "BUY"

        validation = validate_assist_signal(signal)

        self.assertFalse(validation["ok"])
        self.assertIn("invalid_action_class:BUY", validation["errors"])

    def test_non_trading_day_forces_info_and_blocks_assist_route(self):
        decision: FreshnessDecision = {
            "trading_day": "20260524",
            "is_trading_day": False,
            "max_freshness_sec": 30,
            "fallback_used": False,
            "reason": "weekend",
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            result = route_signals([base_signal()], decision, temp_output_path(temp_dir, "assist.jsonl"))

        self.assertEqual(result["accepted"], [])
        self.assertEqual(len(result["blocked"]), 1)
        blocked_signal = result["blocked"][0]["signal"]
        self.assertEqual(blocked_signal["action_class"], "INFO")
        self.assertEqual(blocked_signal["shadow_or_assist"], "shadow")
        self.assertEqual(blocked_signal["reason_code"], "non_trading_day_info_only")

    def test_stale_data_forces_info_and_blocks_assist_route(self):
        signal = base_signal()
        signal["evidence"] = dict(signal["evidence"])
        signal["evidence"]["data_freshness_sec"] = 91

        with tempfile.TemporaryDirectory() as temp_dir:
            result = route_signals([signal], trading_decision(), temp_output_path(temp_dir, "assist.jsonl"))

        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["blocked"][0]["signal"]["reason_code"], "stale_data_info_only")

    def test_fallback_caps_reject_to_manual_confirm(self):
        signal = base_signal()
        signal["action_class"] = "REJECT"
        signal["severity"] = 3
        signal["reason_code"] = "weak_intraday_structure"
        signal["evidence"] = dict(signal["evidence"])
        signal["evidence"]["fallback_used"] = True

        with tempfile.TemporaryDirectory() as temp_dir:
            result = route_signals([signal], trading_decision(), temp_output_path(temp_dir, "assist.jsonl"))

        self.assertEqual(len(result["accepted"]), 1)
        self.assertEqual(result["accepted"][0]["action_class"], "MANUAL_CONFIRM")
        self.assertEqual(result["accepted"][0]["reason_code"], "fallback_caps_hard_action")

    def test_signal_bus_keeps_stronger_signal_for_same_symbol(self):
        watch = base_signal()
        watch["signal_id"] = "as_watch"
        watch["action_class"] = "WATCH"
        watch["severity"] = 1
        confirm = base_signal()
        confirm["signal_id"] = "as_confirm"

        with tempfile.TemporaryDirectory() as temp_dir:
            result = route_signals([watch, confirm], trading_decision(), temp_output_path(temp_dir, "assist.jsonl"))

        self.assertEqual(len(result["accepted"]), 1)
        self.assertEqual(result["accepted"][0]["signal_id"], "as_confirm")
        self.assertEqual(result["accepted"][0]["supersedes"], ["as_watch"])

    def test_three_line_cannot_emit_assist(self):
        manifest = load_manifest(DEFAULT_MANIFEST_PATH)
        signal = base_signal()
        signal["module"] = "three_line"
        signal["action_class"] = "INFO"
        signal["severity"] = 0

        validation = validate_signal_against_manifest(signal, manifest)

        self.assertFalse(validation["ok"])
        self.assertIn("module_may_not_emit_assist:three_line", validation["errors"])

    def test_manifest_file_is_valid_json(self):
        payload = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))

        self.assertEqual(payload["schema_version"], "assist_boundary_manifest_v1")

    def test_intraday_watch_budget_skip_does_not_push_degradation_summary(self):
        records = [{"diagnosis_meta": {"status": "skipped_budget"}}]
        pro_review_stats = {"failed": 0, "skipped_budget": 3, "disagreement": 0}

        pushed = push_run_degradation_summary(
            records,
            pro_review_stats,
            "20260525",
            {},
            Path("/tmp/intraday_watch_budget_skip.jsonl"),
            "20260525_145354",
        )

        self.assertFalse(pushed)

    def test_intraday_watch_flash_failure_pushes_degradation_summary(self):
        records = [
            {"diagnosis_meta": {"status": "failed_or_empty"}},
            {"diagnosis_meta": {"status": "skipped_budget"}},
        ]
        pro_review_stats = {"failed": 0, "skipped_budget": 3, "disagreement": 0}

        with (
            patch("factor_backtest.intraday_watch.summary_signal_is_accepted", return_value=True),
            patch("factor_backtest.intraday_watch.push_wechat", return_value=True) as push_mock,
        ):
            pushed = push_run_degradation_summary(
                records,
                pro_review_stats,
                "20260525",
                {},
                Path("/tmp/intraday_watch_flash_failure.jsonl"),
                "20260525_145354",
            )

        self.assertTrue(pushed)
        _, kwargs = push_mock.call_args
        self.assertIn("盘中复核链路降级", kwargs["title"])
        self.assertNotIn("哨兵", kwargs["title"])
        self.assertIn("Flash 失败: 1", kwargs["content"])
        self.assertNotIn("预算跳过", kwargs["content"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
