#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for TATA Phase 7 dispatcher acceptance."""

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


def write_contract(path: Path, include_wrong_lane: bool, include_duplicate: bool, total_override: int | None) -> None:
    repair_lane = "repair_human_review_lane"
    if include_wrong_lane:
        repair_lane = "watch_human_review_lane"
    contract = {
        "schema_version": "tata_phase7_dispatcher_contract_v1",
        "date": "20260602",
        "input_contract": {
            "phase6_dispatch_intent_path": "track/tata_v1/tata_phase6_dispatch_intent_20260602.json",
            "phase6_dispatch_acceptance_path": "track/tata_v1/tata_phase6_dispatch_acceptance_20260602.json",
        },
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "delivery_binding_allowed": False,
            "notes": [
                "dispatcher contract is routing normalization only; consumers must dispatch on dispatch_intent plus advisory_label together",
                "dispatcher_lane is the binding machine-consumption lane; dispatch_allowed and delivery_bound must remain false in phase7",
            ],
        },
        "summary": {
            "urgent_human_review_lane_count": 1,
            "repair_human_review_lane_count": 1,
            "watch_human_review_lane_count": 1,
            "shadow_suppressed_lane_count": 1,
            "total_dispatcher_rows": 4,
        },
        "urgent_human_review_lane_candidates": [
            {
                "line_key": "urgent_human_review_lane:core:300265.SZ|risk_warning|20260602",
                "source_bucket": "core",
                "dispatch_intent": "urgent_review_only",
                "advisory_label": "core_risk_warning_candidate",
                "dispatcher_lane": "urgent_human_review_lane",
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "validator_risk_warning",
                "source_dispatch_intent_path": "track/tata_v1/tata_phase6_dispatch_intent_20260602.json",
                "source_row_key": "core:300265.SZ|risk_warning|20260602",
            }
        ],
        "repair_human_review_lane_candidates": [
            {
                "line_key": "repair_human_review_lane:core:301120.SZ|repair_observe|20260602",
                "source_bucket": "core",
                "dispatch_intent": "watch_review_only",
                "advisory_label": "core_repair_or_realization_candidate",
                "dispatcher_lane": repair_lane,
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "repair_watch",
                "source_dispatch_intent_path": "track/tata_v1/tata_phase6_dispatch_intent_20260602.json",
                "source_row_key": "core:301120.SZ|repair_observe|20260602",
            }
        ],
        "watch_human_review_lane_candidates": [
            {
                "line_key": "watch_human_review_lane:watch:持仓盘中监控",
                "source_bucket": "watch",
                "dispatch_intent": "watch_review_only",
                "advisory_label": "watch_label_only",
                "dispatcher_lane": "watch_human_review_lane",
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "position observation line",
                "source_dispatch_intent_path": "track/tata_v1/tata_phase6_dispatch_intent_20260602.json",
                "source_row_key": "watch:持仓盘中监控",
            }
        ],
        "shadow_suppressed_lane_candidates": [
            {
                "line_key": "shadow_suppressed_lane:shadow:catalyst_walk_forward",
                "source_bucket": "shadow",
                "dispatch_intent": "shadow_suppressed_only",
                "advisory_label": "shadow_observation_only",
                "dispatcher_lane": "shadow_suppressed_lane",
                "human_review_priority": "suppressed",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "catalyst shadow",
                "source_dispatch_intent_path": "track/tata_v1/tata_phase6_dispatch_intent_20260602.json",
                "source_row_key": "shadow:catalyst_walk_forward",
            }
        ],
    }
    if include_duplicate:
        contract["watch_human_review_lane_candidates"].append(
            dict(contract["watch_human_review_lane_candidates"][0])
        )
        contract["summary"]["watch_human_review_lane_count"] = 2
        contract["summary"]["total_dispatcher_rows"] = 5
    if total_override is not None:
        contract["summary"]["total_dispatcher_rows"] = total_override
    write_json(path, contract)
    path.with_suffix(".md").write_text("# phase7 contract\n", encoding="utf-8")


def write_phase6_acceptance(path: Path, overall_status: str, checks_passed: bool) -> None:
    write_json(
        path,
        {
            "schema_version": "tata_phase6_dispatch_acceptance_v1",
            "overall_status": overall_status,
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


def write_phase6_intent(path: Path, schema_version: str, total_dispatch_rows: int) -> None:
    write_json(
        path,
        {
            "schema_version": schema_version,
            "summary": {
                "total_dispatch_rows": total_dispatch_rows,
            },
        },
    )


class TestTataPhase7DispatcherAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase7_dispatcher_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_build_acceptance_passes_with_clean_contract(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("PASS", acceptance["overall_status"])

    def test_build_acceptance_fails_when_phase6_acceptance_not_pass(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "FAIL",
            False,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase6_acceptance_still_pass", failed)

    def test_build_acceptance_fails_when_lane_is_wrong(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=True,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("dispatcher_rows_valid", failed)

    def test_build_acceptance_fails_when_duplicate_source_row_exists(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=True,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("no_duplicate_source_rows", failed)

    def test_build_acceptance_reports_multiple_violations_for_unknown_pair_row(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        contract_path = base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json"
        write_contract(contract_path, include_wrong_lane=False, include_duplicate=False, total_override=None)
        payload = json.loads(contract_path.read_text(encoding="utf-8"))
        row = payload["watch_human_review_lane_candidates"][0]
        row["advisory_label"] = "unknown_label"
        row["dispatch_allowed"] = True
        row["delivery_bound"] = True
        contract_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        detail = failed["dispatcher_rows_valid"]["detail"]
        self.assertIn("unknown_pair=watch_review_only|unknown_label", detail)
        self.assertIn("dispatch_allowed", detail)
        self.assertIn("delivery_bound", detail)

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase7_dispatcher_acceptance.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())

    def test_build_acceptance_fails_when_phase6_intent_schema_mismatches(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v2",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase6_intent_schema_matches", failed)

    def test_build_acceptance_fails_when_phase6_day_checks_not_all_pass(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=None,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            False,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase6_acceptance_still_pass", failed)

    def test_build_acceptance_fails_when_phase6_row_count_mismatches(self) -> None:
        import tata_phase7_dispatcher_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            include_wrong_lane=False,
            include_duplicate=False,
            total_override=3,
        )
        write_phase6_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase6_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            "tata_phase6_dispatch_intent_v1",
            4,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase6_row_count_matches_phase7_total", failed)


if __name__ == "__main__":
    unittest.main()
