#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the TATA Phase 11 manual review board HTML view."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class TestTataPhase11ManualReviewBoardView(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase11_manual_review_board_view_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_board(self, path: Path) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_phase11_manual_review_board_v1",
                "date": "20260602",
                "summary": {
                    "urgent_review_board_section_count": 1,
                    "repair_review_board_section_count": 0,
                    "watch_review_board_section_count": 1,
                    "watch_summary_board_section_count": 1,
                    "shadow_suppressed_board_section_count": 1,
                    "total_board_rows": 4,
                },
                "urgent_review_board_section_rows": [
                    {
                        "source_bucket": "core",
                        "dispatch_intent": "urgent_review_only",
                        "advisory_label": "core_risk_warning_candidate",
                        "dispatcher_lane": "urgent_human_review_lane",
                        "routing_profile": "urgent_manual_review_profile",
                        "delivery_discovery_class": "urgent_human_delivery_candidate",
                        "board_section": "urgent_review_board_section",
                        "human_review_priority": "high",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "break_stop_loss",
                        "ts_code": "300265.SZ",
                        "semantic_state": "risk_warning",
                        "source_delivery_discovery_path": "track/tata_v1/tata_phase9_delivery_discovery_20260602.json",
                        "source_row_key": "core:300265.SZ|risk_warning|20260602",
                    }
                ],
                "repair_review_board_section_rows": [],
                "watch_review_board_section_rows": [
                    {
                        "source_bucket": "watch",
                        "dispatch_intent": "watch_review_only",
                        "advisory_label": "watch_label_only",
                        "dispatcher_lane": "watch_human_review_lane",
                        "routing_profile": "watch_manual_review_profile",
                        "delivery_discovery_class": "watch_review_discovery_only",
                        "board_section": "watch_review_board_section",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "KPL observation line",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_delivery_discovery_path": "track/tata_v1/tata_phase9_delivery_discovery_20260602.json",
                        "source_row_key": "watch:KPL观察清单",
                    }
                ],
                "watch_summary_board_section_rows": [
                    {
                        "source_bucket": "watch",
                        "dispatch_intent": "watch_review_only",
                        "advisory_label": "watch_review_summary_only",
                        "dispatcher_lane": "watch_human_review_lane",
                        "routing_profile": "watch_summary_profile",
                        "delivery_discovery_class": "watch_summary_archive_only",
                        "board_section": "watch_summary_board_section",
                        "human_review_priority": "low",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "KPL execution ledger",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_delivery_discovery_path": "track/tata_v1/tata_phase9_delivery_discovery_20260602.json",
                        "source_row_key": "watch:kpl_execution_ledger",
                    }
                ],
                "shadow_suppressed_board_section_rows": [
                    {
                        "source_bucket": "shadow",
                        "dispatch_intent": "shadow_suppressed_only",
                        "advisory_label": "shadow_observation_only",
                        "dispatcher_lane": "shadow_suppressed_lane",
                        "routing_profile": "shadow_suppressed_profile",
                        "delivery_discovery_class": "shadow_discovery_suppressed",
                        "board_section": "shadow_suppressed_board_section",
                        "human_review_priority": "suppressed",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "trial evidence",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_delivery_discovery_path": "track/tata_v1/tata_phase9_delivery_discovery_20260602.json",
                        "source_row_key": "shadow:三主线证据包(早)",
                    }
                ],
            },
        )

    def write_acceptance(self, path: Path, checks_passed: bool) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_phase11_manual_review_board_acceptance_v1",
                "overall_status": "PASS",
                "day": {
                    "checks": [
                        {
                            "name": "stub",
                            "passed": checks_passed,
                            "detail": "stub",
                        }
                    ]
                },
            },
        )

    def write_inputs(self, base_path: Path, checks_passed: bool) -> None:
        self.write_board(
            base_path / "track" / "tata_v1" / "tata_phase11_manual_review_board_20260602.json"
        )
        self.write_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase11_manual_review_board_acceptance_20260602.json",
            checks_passed,
        )

    def test_build_view_passes_with_clean_inputs(self) -> None:
        import tata_phase11_manual_review_board_view as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, checks_passed=True)

        view = mod.build_view(base_path, "20260602")

        self.assertEqual("tata_phase11_manual_review_board_view_v1", view["schema_version"])
        self.assertEqual(4, view["summary"]["total_board_rows"])
        self.assertEqual(5, len(view["sections"]))

    def test_build_view_fails_when_board_acceptance_checks_not_all_pass(self) -> None:
        import tata_phase11_manual_review_board_view as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, checks_passed=False)

        with self.assertRaisesRegex(mod.Phase11ManualReviewBoardViewError, "checks_all_pass=False"):
            mod.build_view(base_path, "20260602")

    def test_cli_build_write_emits_html(self) -> None:
        base_path = self.make_base_path()
        self.write_inputs(base_path, checks_passed=True)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase11_manual_review_board_view.py"),
                "build",
                "--date",
                "20260602",
                "--write",
                "--base-path",
                str(base_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

        payload = json.loads(proc.stdout)
        html_path = base_path / "track" / "tata_v1" / "tata_phase11_manual_review_board_view_20260602.html"
        self.assertEqual(html_path.resolve(), Path(payload["html"]).resolve())
        self.assertTrue(html_path.exists())
        html_text = html_path.read_text(encoding="utf-8")
        self.assertIn("TATA 人工复核看板", html_text)
        self.assertIn("观察摘要", html_text)
        self.assertIn("300265.SZ / risk_warning", html_text)


if __name__ == "__main__":
    unittest.main()
