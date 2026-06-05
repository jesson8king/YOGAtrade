#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Acceptance tests for TATA Phase 5 push-profile acceptance."""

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


def write_runtime_view(path: Path, include_filtered_ops_row: bool) -> None:
    watch_rows: list[dict[str, object]] = [
        {
            "name": "持仓盘中监控",
            "time": "10:05",
            "status": "SUCCESS",
            "engine": "direct",
            "registry_reason": "position observation line",
        }
    ]
    if include_filtered_ops_row:
        watch_rows.append(
            {
                "name": "系统巡检",
                "time": "08:35",
                "status": "SUCCESS",
                "engine": "intel",
                "registry_reason": "Data-Health",
            }
        )
    write_json(
        path,
        {
            "schema_version": "tata_runtime_view_v1",
            "date": "20260602",
            "task_sections": {"watch": watch_rows},
        },
    )


def write_profile(path: Path, include_bad_watch_reason: bool, include_bad_operation: bool, include_missing_label: bool) -> None:
    profile = {
        "schema_version": "tata_phase5_push_profile_v1",
        "date": "20260602",
        "input_contract": {
            "runtime_view_path": "track/tata_v1/tata_runtime_view_20260602.json",
            "phase3_acceptance_path": "track/tata_v1/tata_phase3_acceptance_20260602.json",
            "phase4_acceptance_path": "track/tata_v1/tata_phase4_acceptance_20260602.json",
        },
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "notes": [
                "bucket names group rows by entry source; advisory_label is the binding classification for downstream consumers"
            ],
        },
        "summary": {
            "core_risk_upgrade_count": 1,
            "core_repair_or_realization_count": 0,
            "watch_label_only_count": 1,
            "watch_review_summary_count": 0,
            "total_watch_candidate_count": 1,
            "watch_ops_filtered_count": 1,
            "shadow_suppressed_count": 1,
            "core_risk_confirmed_count": 0,
            "core_risk_warning_count": 1,
            "core_acceleration_watch_count": 0,
        },
        "core_risk_upgrade_candidates": [
            {
                "ts_code": "300265.SZ",
                "semantic_state": "risk_warning",
                "advisory_label": "core_risk_warning_candidate",
                "last_event": "validator_risk_warning",
                "last_source": "opening_scenario_validator",
                "evidence_level": "low",
                "evidence_score": 0,
                "state_transition_key": "300265.SZ|risk_warning|20260602",
            }
        ],
        "core_repair_or_realization_candidates": [],
        "watch_label_only_candidates": [
            {
                "line_key": "持仓盘中监控",
                "name": "持仓盘中监控",
                "time": "10:05",
                "status": "SUCCESS",
                "engine": "direct",
                "registry_reason": "position observation line" if not include_bad_watch_reason else "data health",
                "advisory_label": "watch_label_only",
                "source": "runtime_watch",
            }
        ],
        "shadow_suppressed_candidates": [
            {
                "line_key": "catalyst_walk_forward",
                "name": "catalyst_walk_forward",
                "source": "review_shadow",
                "shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN",
                "operation_decision": "continue_shadow_insufficient_live_samples" if not include_bad_operation else "promote_to_live",
                "advisory_label": "shadow_observation_only",
            }
        ],
    }
    if include_missing_label:
        del profile["shadow_suppressed_candidates"][0]["advisory_label"]
    write_json(path, profile)
    path.with_suffix(".md").write_text("# phase5 profile\n", encoding="utf-8")


def write_upstream_acceptances(base_path: Path, phase4_status: str) -> None:
    write_runtime_view(
        base_path / "track" / "tata_v1" / "tata_runtime_view_20260602.json",
        include_filtered_ops_row=True,
    )
    write_json(
        base_path / "track" / "tata_v1" / "tata_phase3_acceptance_20260602.json",
        {"schema_version": "tata_phase3_shadow_acceptance_v1", "overall_status": "PASS"},
    )
    write_json(
        base_path / "track" / "tata_v1" / "tata_phase4_acceptance_20260602.json",
        {"schema_version": "tata_phase4_review_acceptance_v1", "overall_status": phase4_status},
    )


class TestTataPhase5PushProfileAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase5_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_build_acceptance_passes_with_clean_profile(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("PASS", acceptance["overall_status"])

    def test_build_acceptance_fails_when_watch_contains_ops_reason(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=True,
            include_bad_operation=False,
            include_missing_label=False,
        )
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("watch_ops_filtered", failed)

    def test_build_acceptance_fails_when_operation_decision_not_whitelisted(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=False,
            include_bad_operation=True,
            include_missing_label=False,
        )
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("shadow_rows_valid", failed)

    def test_build_acceptance_fails_when_advisory_label_missing(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=True,
        )
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("advisory_labels_valid", failed)

    def test_build_acceptance_fails_when_upstream_acceptance_is_no_longer_pass(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        write_upstream_acceptances(base_path, "FAIL")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("upstream_acceptances_still_pass", failed)

    def test_build_acceptance_fails_when_summary_counts_drift(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        profile_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json"
        write_profile(
            profile_path,
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        payload = json.loads(profile_path.read_text(encoding="utf-8"))
        payload["summary"]["watch_label_only_count"] = 99
        profile_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("summary_counts_match_lists", failed)

    def test_build_acceptance_fails_when_watch_ops_filtered_count_drift(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        profile_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json"
        write_profile(
            profile_path,
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        payload = json.loads(profile_path.read_text(encoding="utf-8"))
        payload["summary"]["watch_ops_filtered_count"] = 99
        profile_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("watch_ops_filtered_count_matches_runtime", failed)

    def test_build_acceptance_fails_when_duplicate_watch_line_key_exists(self) -> None:
        import tata_phase5_push_profile_acceptance as mod

        base_path = self.make_base_path()
        profile_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json"
        write_profile(
            profile_path,
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        payload = json.loads(profile_path.read_text(encoding="utf-8"))
        payload["watch_label_only_candidates"].append(dict(payload["watch_label_only_candidates"][0]))
        payload["summary"]["watch_label_only_count"] = 2
        payload["summary"]["total_watch_candidate_count"] = 2
        profile_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_upstream_acceptances(base_path, "PASS")

        acceptance = mod.build_acceptance(base_path, "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        failed = {row["name"]: row for row in acceptance["day"]["checks"] if not row["passed"]}
        self.assertIn("no_duplicate_keys", failed)

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        write_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_bad_watch_reason=False,
            include_bad_operation=False,
            include_missing_label=False,
        )
        write_upstream_acceptances(base_path, "PASS")

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase5_push_profile_acceptance.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
