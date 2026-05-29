#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for Production Signal Envelope and Gateway guardrails."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from production_gateway import evaluate_envelope
from production_data_harbor_bridge import build_data_harbor_envelope
from production_signal_envelope import FROZEN_ACTIONS, SCHEMA_VERSION, validate_envelope


def base_envelope() -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "envelope_id": "pse_20260522_093300_intraday_watch_300265",
        "source_module": "intraday_watch",
        "signal_type": "intraday_anomaly",
        "trade_date": "20260522",
        "created_at": "2026-05-22T09:33:00",
        "valid_until": "2026-05-22T09:40:00",
        "ts_code": "300265.SZ",
        "name": "通光线缆",
        "theme": "通信",
        "theme_version": "2026q2",
        "evidence_strength": 82.0,
        "data_freshness": "live",
        "freshness_age_seconds": 20,
        "sample_status": "live_verified",
        "recommended_human_action": "manual_review",
        "forbidden_actions": list(FROZEN_ACTIONS),
        "evidence_paths": ["/tmp/intraday_watch_20260522_093300.json"],
        "diagnostic_context": {"three_line_label": "shadow_watch_not_routing"},
        "metadata": {"source_run_id": "test"},
    }


class ProductionGatewayTest(unittest.TestCase):
    def test_valid_intraday_live_anomaly_reaches_l2(self):
        envelope = base_envelope()
        validation = validate_envelope(envelope)
        decision = evaluate_envelope(envelope)

        self.assertTrue(validation["ok"])
        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L2")
        self.assertIn("strong_push", decision["allowed_outputs"])
        self.assertIn("AUTO_PASS", decision["forbidden_actions"])

    def test_missing_frozen_action_fails_closed(self):
        envelope = base_envelope()
        envelope["forbidden_actions"] = ["BUY", "SELL"]
        decision = evaluate_envelope(envelope)

        self.assertTrue(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L0")
        self.assertTrue(any("AUTO_PASS" in item for item in decision["validation_errors"]))

    def test_latest_evidence_path_fails_closed(self):
        envelope = base_envelope()
        envelope["evidence_paths"] = ["/tmp/intraday_watch_latest.json"]
        decision = evaluate_envelope(envelope)

        self.assertTrue(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L0")
        self.assertIn("evidence_paths_must_point_to_immutable_snapshots", decision["validation_errors"])

    def test_intraday_stale_data_downgrades_to_l1(self):
        envelope = base_envelope()
        envelope["freshness_age_seconds"] = 90
        decision = evaluate_envelope(envelope)

        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L1")

    def test_data_harbor_is_information_only_l1(self):
        envelope = base_envelope()
        envelope["envelope_id"] = "pse_20260522_203000_data_harbor_review"
        envelope["source_module"] = "data_harbor"
        envelope["signal_type"] = "info_report"
        envelope["ts_code"] = ""
        envelope["data_freshness"] = "same_day"
        envelope["freshness_age_seconds"] = 0
        envelope["sample_status"] = "not_applicable"
        envelope["recommended_human_action"] = "read_only"
        envelope["evidence_paths"] = ["/tmp/data_harbor_daily_review_20260522.json"]
        decision = evaluate_envelope(envelope)

        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L1")
        self.assertNotIn("strong_push", decision["allowed_outputs"])

    def test_data_harbor_bridge_builds_valid_l1_envelope(self):
        envelope = build_data_harbor_envelope(
            date_key="20260522",
            session="daily_refresh",
            generated_at="2026-05-22T20:30:00",
            markdown_path="/tmp/data_harbor_daily_review_20260522.md",
            summary_path="/tmp/data_harbor_daily_review_20260522.json",
            diagnostic_context={"stage": "refresh"},
        )
        decision = evaluate_envelope(envelope)

        self.assertEqual(envelope["source_module"], "data_harbor")
        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L1")
        self.assertEqual(decision["route"], "summary_push_candidate")

    def test_catalyst_shadow_stays_l0(self):
        envelope = base_envelope()
        envelope["envelope_id"] = "pse_20260522_200100_catalyst_shadow"
        envelope["source_module"] = "catalyst_hunter"
        envelope["signal_type"] = "catalyst_observation"
        envelope["sample_status"] = "shadow_only"
        envelope["recommended_human_action"] = "observe"
        envelope["evidence_paths"] = ["/tmp/catalyst_hunter_shadow_20260522.json"]
        decision = evaluate_envelope(envelope)

        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L0")

    def test_three_line_shadow_stays_diagnostic_l0(self):
        envelope = base_envelope()
        envelope["envelope_id"] = "pse_20260522_094500_three_line_shadow"
        envelope["source_module"] = "three_line_adjudicator"
        envelope["signal_type"] = "shadow_diagnostic"
        envelope["sample_status"] = "shadow_only"
        envelope["recommended_human_action"] = "read_only"
        envelope["evidence_paths"] = ["/tmp/three_line_ai_adjudication_20260522.json"]
        decision = evaluate_envelope(envelope)

        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L0")
        self.assertIn("three_line_shadow_diagnostic_only_gateway_must_not_route", decision["reasons"])

    def test_focus_news_material_event_is_manual_review_l2(self):
        envelope = base_envelope()
        envelope["envelope_id"] = "pse_20260522_101000_focus_news_intraday"
        envelope["source_module"] = "focus_news_context"
        envelope["signal_type"] = "news_context"
        envelope["sample_status"] = "news_event_detected"
        envelope["recommended_human_action"] = "manual_review"
        envelope["evidence_strength"] = 88.0
        envelope["diagnostic_context"] = {"route_hint": "manual_review_now"}
        envelope["evidence_paths"] = [
            "/tmp/focus_news_context_20260522_intraday.json",
            "/tmp/focus_news_context_20260522_intraday.md",
        ]
        decision = evaluate_envelope(envelope)

        self.assertFalse(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L2")
        self.assertIn("focus_news_material_event_manual_review_l2", decision["reasons"])

    def test_module_cannot_self_declare_level_or_action(self):
        envelope = base_envelope()
        envelope["allowed_production_level"] = "L5"
        envelope["action"] = "BUY"
        decision = evaluate_envelope(envelope)

        self.assertTrue(decision["fail_closed"])
        self.assertEqual(decision["computed_level"], "L0")
        self.assertIn("forbidden_field:allowed_production_level", decision["validation_errors"])
        self.assertIn("forbidden_field:action", decision["validation_errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
