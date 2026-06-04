#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for TATA Phase 6 dispatch-intent acceptance."""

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


def write_intent(path: Path, include_bad_intent: bool, include_duplicate: bool, include_wrong_bucket: bool) -> None:
    watch_dispatch_intent = "watch_review_only"
    if include_bad_intent:
        watch_dispatch_intent = "urgent_review_only"
    intent = {
        "schema_version": "tata_phase6_dispatch_intent_v1",
        "date": "20260602",
        "input_contract": {
            "phase5_acceptance_path": "track/tata_v1/tata_phase5_push_profile_acceptance_20260602.json",
        },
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
            "watch_review_only_count": 1,
            "shadow_suppressed_only_count": 1,
            "total_dispatch_rows": 3,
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
                "reason": "validator_risk_warning",
                "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                "source_row_key": "core:300265.SZ|risk_warning|20260602",
            }
        ],
        "watch_review_only_candidates": [
            {
                "line_key": "watch:持仓盘中监控",
                "source_bucket": "watch",
                "advisory_label": "watch_label_only",
                "dispatch_intent": watch_dispatch_intent,
                "human_review_priority": "medium",
                "dispatch_allowed": False,
                "delivery_bound": False,
                "reason": "position observation line",
                "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                "source_row_key": "watch:持仓盘中监控",
            }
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
                "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
                "source_row_key": "shadow:catalyst_walk_forward",
            }
        ],
    }
    if include_duplicate:
        intent["watch_review_only_candidates"].append(dict(intent["watch_review_only_candidates"][0]))
        intent["summary"]["watch_review_only_count"] = 2
        intent["summary"]["total_dispatch_rows"] = 4
    if include_wrong_bucket:
        wrong_shadow = {
            "line_key": "shadow:wrong_bucket_shadow",
            "source_bucket": "shadow",
            "advisory_label": "shadow_observation_only",
            "dispatch_intent": "shadow_suppressed_only",
            "human_review_priority": "suppressed",
            "dispatch_allowed": False,
            "delivery_bound": False,
            "reason": "shadow in wrong list",
            "source_profile_path": "track/tata_v1/tata_phase5_push_profile_20260602.json",
            "source_row_key": "shadow:wrong_bucket_shadow",
        }
        intent["watch_review_only_candidates"].append(wrong_shadow)
        intent["summary"]["watch_review_only_count"] += 1
        intent["summary"]["total_dispatch_rows"] += 1
    write_json(path, intent)
    path.with_suffix(".md").write_text("# phase6 intent\n", encoding="utf-8")


def write_phase5_acceptance(path: Path, overall_status: str) -> None:
    write_json(
        path,
        {
            "schema_version": "tata_phase5_push_profile_acceptance_v1",
            "overall_status": overall_status,
        },
    )


class TestTataPhase6DispatchAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase6_dispatch_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_build_acceptance_passes_with_clean_intent(self) -> None:
        import tata_phase6_dispatch_acceptance as mod

        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=False,
            include_duplicate=False,
            include_wrong_bucket=False,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "PASS",
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("PASS", acceptance["overall_status"])

    def test_build_acceptance_fails_when_phase5_acceptance_not_pass(self) -> None:
        import tata_phase6_dispatch_acceptance as mod

        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=False,
            include_duplicate=False,
            include_wrong_bucket=False,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "FAIL",
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("phase5_acceptance_still_pass", failed)

    def test_build_acceptance_fails_when_dispatch_mapping_is_wrong(self) -> None:
        import tata_phase6_dispatch_acceptance as mod

        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=True,
            include_duplicate=False,
            include_wrong_bucket=False,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "PASS",
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("dispatch_rows_valid", failed)

    def test_build_acceptance_fails_when_duplicate_source_row_exists(self) -> None:
        import tata_phase6_dispatch_acceptance as mod

        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=False,
            include_duplicate=True,
            include_wrong_bucket=False,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "PASS",
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("no_duplicate_source_rows", failed)

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=False,
            include_duplicate=False,
            include_wrong_bucket=False,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "PASS",
        )

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase6_dispatch_acceptance.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase6_dispatch_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())

    def test_build_acceptance_fails_when_row_is_placed_in_wrong_list(self) -> None:
        import tata_phase6_dispatch_acceptance as mod

        base_path = self.make_base_path()
        write_intent(
            base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json",
            include_bad_intent=False,
            include_duplicate=False,
            include_wrong_bucket=True,
        )
        write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            "PASS",
        )

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("dispatch_rows_valid", failed)


if __name__ == "__main__":
    unittest.main()
