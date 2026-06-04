#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the read-only TATA Phase 7 dispatcher contract builder."""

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


class TestTataPhase7DispatcherContract(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase7_dispatcher_contract_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_phase6_intent(self, path: Path, include_forbidden: bool) -> None:
        reason = "validator_risk_warning"
        if include_forbidden:
            reason = "SELL should fail"
        write_json(
            path,
            {
                "schema_version": "tata_phase6_dispatch_intent_v1",
                "date": "20260602",
                "boundary": {
                    "read_only": True,
                    "scheduler_integration": False,
                    "push_allowed": False,
                    "execution_language_allowed": False,
                    "threshold_feedback_allowed": False,
                    "delivery_binding_allowed": False,
                    "notes": [
                        "dispatch intent is routing classification only; dispatch_allowed and delivery_bound must remain false in phase6"
                    ],
                },
                "summary": {
                    "urgent_review_only_count": 1,
                    "watch_review_only_count": 3,
                    "shadow_suppressed_only_count": 1,
                    "total_dispatch_rows": 5,
                },
                "urgent_review_only_candidates": [
                    {
                        "line_key": "core:300265.SZ|risk_warning|20260602",
                        "source_bucket": "core",
                        "advisory_label": "core_risk_warning_candidate",
                        "dispatch_intent": "urgent_review_only",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": reason,
                        "ts_code": "300265.SZ",
                        "semantic_state": "risk_warning",
                        "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                        "source_row_key": "core:300265.SZ|risk_warning|20260602",
                    }
                ],
                "watch_review_only_candidates": [
                    {
                        "line_key": "core:301120.SZ|repair_observe|20260602",
                        "source_bucket": "core",
                        "advisory_label": "core_repair_or_realization_candidate",
                        "dispatch_intent": "watch_review_only",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "repair_watch",
                        "ts_code": "301120.SZ",
                        "semantic_state": "repair_observe",
                        "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                        "source_row_key": "core:301120.SZ|repair_observe|20260602",
                    },
                    {
                        "line_key": "watch:持仓盘中监控",
                        "source_bucket": "watch",
                        "advisory_label": "watch_label_only",
                        "dispatch_intent": "watch_review_only",
                        "human_review_priority": "medium",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "position observation line",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                        "source_row_key": "watch:持仓盘中监控",
                    },
                    {
                        "line_key": "watch:kpl_execution_ledger",
                        "source_bucket": "watch",
                        "advisory_label": "watch_review_summary_only",
                        "dispatch_intent": "watch_review_only",
                        "human_review_priority": "low",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "kpl ledger summary",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                        "source_row_key": "watch:kpl_execution_ledger",
                    },
                ],
                "shadow_suppressed_only_candidates": [
                    {
                        "line_key": "shadow:catalyst_walk_forward",
                        "source_bucket": "shadow",
                        "advisory_label": "shadow_observation_only",
                        "dispatch_intent": "shadow_suppressed_only",
                        "human_review_priority": "suppressed",
                        "dispatch_allowed": False,
                        "delivery_bound": False,
                        "reason": "catalyst shadow",
                        "ts_code": "",
                        "semantic_state": "",
                        "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                        "source_row_key": "shadow:catalyst_walk_forward",
                    }
                ],
            },
        )

    def write_phase6_acceptance(self, path: Path, overall_status: str) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_phase6_dispatch_acceptance_v1",
                "overall_status": overall_status,
            },
        )

    def write_inputs(self, base_path: Path, include_forbidden: bool, acceptance_status: str) -> None:
        self.write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_forbidden,
        )
        self.write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            acceptance_status,
        )

    def test_build_contract_passes_with_clean_inputs(self) -> None:
        import tata_phase7_dispatcher_contract as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        contract = mod.build_dispatcher_contract(base_path, "20260602")

        self.assertEqual("tata_phase7_dispatcher_contract_v1", contract["schema_version"])
        self.assertFalse(contract["boundary"]["execution_language_allowed"])
        self.assertFalse(contract["boundary"]["threshold_feedback_allowed"])
        self.assertEqual(1, contract["summary"]["urgent_human_review_lane_count"])
        self.assertEqual(1, contract["summary"]["repair_human_review_lane_count"])
        self.assertEqual(2, contract["summary"]["watch_human_review_lane_count"])
        self.assertEqual(1, contract["summary"]["shadow_suppressed_lane_count"])
        self.assertEqual(
            "repair_human_review_lane",
            contract["repair_human_review_lane_candidates"][0]["dispatcher_lane"],
        )

    def test_build_contract_fails_when_phase6_acceptance_not_pass(self) -> None:
        import tata_phase7_dispatcher_contract as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="FAIL")

        with self.assertRaisesRegex(mod.Phase7DispatcherContractError, "phase6 acceptance must be PASS"):
            mod.build_dispatcher_contract(base_path, "20260602")

    def test_build_contract_fails_when_forbidden_token_present(self) -> None:
        import tata_phase7_dispatcher_contract as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=True, acceptance_status="PASS")

        with self.assertRaisesRegex(mod.Phase7DispatcherContractError, "forbidden execution tokens found"):
            mod.build_dispatcher_contract(base_path, "20260602")

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase7_dispatcher_contract.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
