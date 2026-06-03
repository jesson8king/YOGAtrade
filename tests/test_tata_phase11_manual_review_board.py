#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the read-only TATA Phase 11 manual review board builder."""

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


class TestTataPhase11ManualReviewBoard(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase11_manual_review_board_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_phase9_contract(self, path: Path, include_forbidden: bool) -> None:
        reason = "validator_risk_warning"
        if include_forbidden:
            reason = "SELL should fail"
        write_json(
            path,
            {
                "schema_version": "tata_phase9_delivery_discovery_v1",
                "date": "20260602",
                "boundary": {
                    "read_only": True,
                    "scheduler_integration": False,
                    "push_allowed": False,
                    "execution_language_allowed": False,
                    "threshold_feedback_allowed": False,
                    "delivery_binding_allowed": False,
                    "notes": [
                        "delivery discovery contract is classification only; consumers must classify on routing_profile plus advisory_label together",
                        "delivery_discovery_class is the binding machine-consumption class; dispatch_allowed and delivery_bound must remain false in phase9",
                    ],
                },
                "summary": {
                    "urgent_human_delivery_candidate_count": 1,
                    "repair_human_delivery_candidate_count": 1,
                    "watch_review_discovery_only_count": 1,
                    "watch_summary_archive_only_count": 1,
                    "shadow_discovery_suppressed_count": 1,
                    "total_discovery_rows": 5,
                },
                "urgent_human_delivery_candidate_rows": [
                    {
                        "line_key": "urgent_human_delivery_candidate:core:300265.SZ|risk_warning|20260602",
                        "source_bucket": "core",
                        "dispatch_intent": "urgent_review_only",
                        "advisory_label": "core_risk_warning_candidate",
                        "dispatcher_lane": "urgent_human_review_lane",
                        "routing_profile": "urgent_manual_review_profile",
                        "delivery_discovery_class": "urgent_human_delivery_candidate",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": reason,
                        "ts_code": "300265.SZ",
                        "semantic_state": "risk_warning",
                        "source_routing_contract_path": "track/tata_v1/tata_phase8_routing_contract_20260602.json",
                        "source_row_key": "core:300265.SZ|risk_warning|20260602",
                    }
                ],
                "repair_human_delivery_candidate_rows": [
                    {
                        "line_key": "repair_human_delivery_candidate:core:301120.SZ|repair_observe|20260602",
                        "source_bucket": "core",
                        "dispatch_intent": "watch_review_only",
                        "advisory_label": "core_repair_or_realization_candidate",
                        "dispatcher_lane": "repair_human_review_lane",
                        "routing_profile": "repair_manual_review_profile",
                        "delivery_discovery_class": "repair_human_delivery_candidate",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "repair_watch",
                        "ts_code": "301120.SZ",
                        "semantic_state": "repair_observe",
                        "source_routing_contract_path": "track/tata_v1/tata_phase8_routing_contract_20260602.json",
                        "source_row_key": "core:301120.SZ|repair_observe|20260602",
                    }
                ],
                "watch_review_discovery_only_rows": [
                    {
                        "line_key": "watch_review_discovery_only:watch:持仓盘中监控",
                        "source_bucket": "watch",
                        "dispatch_intent": "watch_review_only",
                        "advisory_label": "watch_label_only",
                        "dispatcher_lane": "watch_human_review_lane",
                        "routing_profile": "watch_manual_review_profile",
                        "delivery_discovery_class": "watch_review_discovery_only",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "position observation line",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_routing_contract_path": "track/tata_v1/tata_phase8_routing_contract_20260602.json",
                        "source_row_key": "watch:持仓盘中监控",
                    }
                ],
                "watch_summary_archive_only_rows": [
                    {
                        "line_key": "watch_summary_archive_only:watch:kpl_execution_ledger",
                        "source_bucket": "watch",
                        "dispatch_intent": "watch_review_only",
                        "advisory_label": "watch_review_summary_only",
                        "dispatcher_lane": "watch_human_review_lane",
                        "routing_profile": "watch_summary_profile",
                        "delivery_discovery_class": "watch_summary_archive_only",
                        "human_review_priority": "low",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "kpl ledger summary",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_routing_contract_path": "track/tata_v1/tata_phase8_routing_contract_20260602.json",
                        "source_row_key": "watch:kpl_execution_ledger",
                    }
                ],
                "shadow_discovery_suppressed_rows": [
                    {
                        "line_key": "shadow_discovery_suppressed:shadow:catalyst_walk_forward",
                        "source_bucket": "shadow",
                        "dispatch_intent": "shadow_suppressed_only",
                        "advisory_label": "shadow_observation_only",
                        "dispatcher_lane": "shadow_suppressed_lane",
                        "routing_profile": "shadow_suppressed_profile",
                        "delivery_discovery_class": "shadow_discovery_suppressed",
                        "human_review_priority": "suppressed",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "catalyst shadow",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_routing_contract_path": "track/tata_v1/tata_phase8_routing_contract_20260602.json",
                        "source_row_key": "shadow:catalyst_walk_forward",
                    }
                ],
            },
        )

    def write_phase9_acceptance(self, path: Path, overall_status: str) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_phase9_delivery_discovery_acceptance_v1",
                "overall_status": overall_status,
            },
        )

    def write_inputs(self, base_path: Path, include_forbidden: bool, acceptance_status: str) -> None:
        self.write_phase9_contract(
            base_path / "track" / "tata_v1" / "tata_phase9_delivery_discovery_20260602.json",
            include_forbidden,
        )
        self.write_phase9_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase9_delivery_discovery_acceptance_20260602.json",
            acceptance_status,
        )

    def test_build_board_passes_with_clean_inputs(self) -> None:
        import tata_phase11_manual_review_board as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        board = mod.build_manual_review_board(base_path, "20260602")

        self.assertEqual("tata_phase11_manual_review_board_v1", board["schema_version"])
        self.assertFalse(board["boundary"]["execution_language_allowed"])
        self.assertFalse(board["boundary"]["threshold_feedback_allowed"])
        self.assertEqual(1, board["summary"]["urgent_review_board_section_count"])
        self.assertEqual(1, board["summary"]["repair_review_board_section_count"])
        self.assertEqual(1, board["summary"]["watch_review_board_section_count"])
        self.assertEqual(1, board["summary"]["watch_summary_board_section_count"])
        self.assertEqual(1, board["summary"]["shadow_suppressed_board_section_count"])

    def test_build_board_fails_when_phase9_acceptance_not_pass(self) -> None:
        import tata_phase11_manual_review_board as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="FAIL")

        with self.assertRaisesRegex(mod.Phase11ManualReviewBoardError, "phase9 acceptance must be PASS"):
            mod.build_manual_review_board(base_path, "20260602")

    def test_build_board_fails_when_forbidden_token_present(self) -> None:
        import tata_phase11_manual_review_board as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=True, acceptance_status="PASS")

        with self.assertRaisesRegex(mod.Phase11ManualReviewBoardError, "forbidden execution tokens found"):
            mod.build_manual_review_board(base_path, "20260602")

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase11_manual_review_board.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase11_manual_review_board_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase11_manual_review_board_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
