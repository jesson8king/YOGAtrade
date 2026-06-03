#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for TATA Phase 8 routing acceptance."""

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


def write_contract(
    path: Path,
    include_wrong_profile: bool,
    include_duplicate: bool,
    total_override: int | None,
    mutate_dispatcher_lane: bool,
) -> None:
    summary_profile = "watch_summary_profile"
    if include_wrong_profile:
        summary_profile = "watch_manual_review_profile"
    watch_dispatcher_lane = "watch_human_review_lane"
    if mutate_dispatcher_lane:
        watch_dispatcher_lane = "urgent_human_review_lane"
    contract = {
        "schema_version": "tata_phase8_routing_contract_v1",
        "date": "20260602",
        "input_contract": {
            "phase7_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
            "phase7_dispatcher_acceptance_path": "track/tata_v1/tata_phase7_dispatcher_acceptance_20260602.json",
        },
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "delivery_binding_allowed": False,
            "notes": [
                "routing contract is profile normalization only; consumers must route on dispatcher_lane plus advisory_label together",
                "routing_profile is the binding machine-consumption profile; dispatch_allowed and delivery_bound must remain false in phase8",
            ],
        },
        "summary": {
            "urgent_manual_review_profile_count": 1,
            "repair_manual_review_profile_count": 1,
            "watch_manual_review_profile_count": 1,
            "watch_summary_profile_count": 1,
            "shadow_suppressed_profile_count": 1,
            "total_routing_rows": 5,
        },
        "urgent_manual_review_profile_candidates": [
            {
                "line_key": "urgent_manual_review_profile:core:300265.SZ|risk_warning|20260602",
                "source_bucket": "core",
                "dispatch_intent": "urgent_review_only",
                "advisory_label": "core_risk_warning_candidate",
                "dispatcher_lane": "urgent_human_review_lane",
                "routing_profile": "urgent_manual_review_profile",
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "validator_risk_warning",
                "source_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
                "source_row_key": "core:300265.SZ|risk_warning|20260602",
            }
        ],
        "repair_manual_review_profile_candidates": [
            {
                "line_key": "repair_manual_review_profile:core:301120.SZ|repair_observe|20260602",
                "source_bucket": "core",
                "dispatch_intent": "watch_review_only",
                "advisory_label": "core_repair_or_realization_candidate",
                "dispatcher_lane": "repair_human_review_lane",
                "routing_profile": "repair_manual_review_profile",
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "repair_watch",
                "source_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
                "source_row_key": "core:301120.SZ|repair_observe|20260602",
            }
        ],
        "watch_manual_review_profile_candidates": [
            {
                "line_key": "watch_manual_review_profile:watch:持仓盘中监控",
                "source_bucket": "watch",
                "dispatch_intent": "watch_review_only",
                "advisory_label": "watch_label_only",
                "dispatcher_lane": watch_dispatcher_lane,
                "routing_profile": "watch_manual_review_profile",
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "position observation line",
                "source_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
                "source_row_key": "watch:持仓盘中监控",
            }
        ],
        "watch_summary_profile_candidates": [
            {
                "line_key": "watch_summary_profile:watch:kpl_execution_ledger",
                "source_bucket": "watch",
                "dispatch_intent": "watch_review_only",
                "advisory_label": "watch_review_summary_only",
                "dispatcher_lane": "watch_human_review_lane",
                "routing_profile": summary_profile,
                "human_review_priority": "low",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "kpl ledger summary",
                "source_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
                "source_row_key": "watch:kpl_execution_ledger",
            }
        ],
        "shadow_suppressed_profile_candidates": [
            {
                "line_key": "shadow_suppressed_profile:shadow:catalyst_walk_forward",
                "source_bucket": "shadow",
                "dispatch_intent": "shadow_suppressed_only",
                "advisory_label": "shadow_observation_only",
                "dispatcher_lane": "shadow_suppressed_lane",
                "routing_profile": "shadow_suppressed_profile",
                "human_review_priority": "suppressed",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "catalyst shadow",
                "source_dispatcher_contract_path": "track/tata_v1/tata_phase7_dispatcher_contract_20260602.json",
                "source_row_key": "shadow:catalyst_walk_forward",
            }
        ],
    }
    if include_duplicate:
        contract["watch_manual_review_profile_candidates"].append(
            dict(contract["watch_manual_review_profile_candidates"][0])
        )
        contract["summary"]["watch_manual_review_profile_count"] = 2
        contract["summary"]["total_routing_rows"] = 6
    if total_override is not None:
        contract["summary"]["total_routing_rows"] = total_override
    write_json(path, contract)
    path.with_suffix(".md").write_text("# phase8 contract\n", encoding="utf-8")


def write_phase7_acceptance(path: Path, overall_status: str, checks_passed: bool) -> None:
    write_json(
        path,
        {
            "schema_version": "tata_phase7_dispatcher_acceptance_v1",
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


def write_phase7_contract(path: Path, schema_version: str, total_dispatcher_rows: int) -> None:
    write_json(
        path,
        {
            "schema_version": schema_version,
            "summary": {
                "total_dispatcher_rows": total_dispatcher_rows,
            },
            "urgent_human_review_lane_candidates": [
                {
                    "source_row_key": "core:300265.SZ|risk_warning|20260602",
                    "advisory_label": "core_risk_warning_candidate",
                    "dispatcher_lane": "urgent_human_review_lane",
                }
            ],
            "repair_human_review_lane_candidates": [
                {
                    "source_row_key": "core:301120.SZ|repair_observe|20260602",
                    "advisory_label": "core_repair_or_realization_candidate",
                    "dispatcher_lane": "repair_human_review_lane",
                }
            ],
            "watch_human_review_lane_candidates": [
                {
                    "source_row_key": "watch:持仓盘中监控",
                    "advisory_label": "watch_label_only",
                    "dispatcher_lane": "watch_human_review_lane",
                },
                {
                    "source_row_key": "watch:kpl_execution_ledger",
                    "advisory_label": "watch_review_summary_only",
                    "dispatcher_lane": "watch_human_review_lane",
                },
            ],
            "shadow_suppressed_lane_candidates": [
                {
                    "source_row_key": "shadow:catalyst_walk_forward",
                    "advisory_label": "shadow_observation_only",
                    "dispatcher_lane": "shadow_suppressed_lane",
                }
            ],
        },
    )


class TestTataPhase8RoutingAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase8_routing_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_build_acceptance_passes_with_clean_contract(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("PASS", acceptance["overall_status"])

    def test_build_acceptance_fails_when_phase7_acceptance_not_pass(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "FAIL",
            False,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase7_acceptance_still_pass", failed)

    def test_build_acceptance_fails_when_profile_is_wrong(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=True,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("routing_rows_valid", failed)

    def test_build_acceptance_fails_when_duplicate_source_row_exists(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=True,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            6,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("no_duplicate_source_rows", failed)

    def test_build_acceptance_reports_multiple_violations_for_unknown_pair_row(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        contract_path = base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json"
        write_contract(
            contract_path,
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        payload = json.loads(contract_path.read_text(encoding="utf-8"))
        row = payload["watch_manual_review_profile_candidates"][0]
        row["advisory_label"] = "unknown_label"
        row["dispatch_allowed"] = True
        row["delivery_bound"] = True
        contract_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        detail = failed["routing_rows_valid"]["detail"]
        self.assertIn("unknown_pair=watch_human_review_lane|unknown_label", detail)
        self.assertIn("dispatch_allowed", detail)
        self.assertIn("delivery_bound", detail)

    def test_build_acceptance_fails_when_phase7_contract_schema_mismatches(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v2",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase7_contract_schema_matches", failed)

    def test_build_acceptance_fails_when_phase7_row_count_mismatches(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=4,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase7_row_count_matches_phase8_total", failed)

    def test_build_acceptance_fails_when_phase7_day_checks_not_all_pass(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            False,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase7_acceptance_still_pass", failed)

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=False,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase8_routing_acceptance.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase8_routing_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase8_routing_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())

    def test_build_acceptance_fails_when_phase7_row_fields_drift(self) -> None:
        import tata_phase8_routing_acceptance as mod

        base_path = self.make_base_path()
        write_contract(
            base_path / "track" / "tata_v1" / "tata_phase8_routing_contract_20260602.json",
            include_wrong_profile=False,
            include_duplicate=False,
            total_override=None,
            mutate_dispatcher_lane=True,
        )
        write_phase7_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_acceptance_20260602.json",
            "PASS",
            True,
        )
        write_phase7_contract(
            base_path / "track" / "tata_v1" / "tata_phase7_dispatcher_contract_20260602.json",
            "tata_phase7_dispatcher_contract_v1",
            5,
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase7_to_phase8_row_keys_consistent", failed)


if __name__ == "__main__":
    unittest.main()
