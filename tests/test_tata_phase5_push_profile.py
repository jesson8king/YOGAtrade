#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the read-only TATA Phase 5 push profile builder."""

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


class TestTataPhase5PushProfile(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase5_push_profile_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_runtime_view(self, path: Path, include_forbidden: bool) -> None:
        core_row = {
            "ts_code": "300265.SZ",
            "current_state": "risk_warning",
            "last_event": "validator_risk_warning",
            "last_source": "opening_scenario_validator",
            "evidence_level": "low",
            "evidence_score": 0,
            "state_transition_key": "300265.SZ|risk_warning|20260602",
        }
        if include_forbidden:
            core_row["last_event"] = "BUY not allowed"
        write_json(
            path,
            {
                "schema_version": "tata_runtime_view_v1",
                "date": "20260602",
                "core_state": {"rows": [core_row], "duplicate_state_transition_keys": [], "state_priority_snapshot": {}},
                "task_sections": {
                    "core": [],
                    "watch": [
                        {
                            "name": "持仓盘中监控",
                            "time": "10:05",
                            "status": "SUCCESS",
                            "engine": "direct",
                            "registry_reason": "position monitoring",
                        }
                    ],
                    "shadow": [
                        {
                            "name": "三主线AI裁决(早shadow)",
                            "time": "09:34",
                            "status": "SUCCESS",
                            "registry_reason": "shadow",
                            "shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN",
                        }
                    ],
                },
            },
        )

    def write_review_view(self, path: Path) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_review_view_v1",
                "date": "20260602",
                "watch_review": {
                    "kpl_execution_ledger": {
                        "manual_decision_only": True,
                        "promotion_gate_ready": False,
                        "total_candidates": 18,
                        "minute_lock_count": 10,
                        "openable_pool_count": 3,
                    }
                },
                "shadow_review": {
                    "catalyst_walk_forward": {
                        "shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN",
                        "operation_decision": "continue_shadow_insufficient_live_samples",
                        "summary": {"live_signal_count": 5, "ready_count": 0, "pending_count": 5},
                    },
                    "catalyst_t1t2_replay": {
                        "shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN",
                        "operation_decision": "shadow_only_keep_observing",
                        "selected_summary": {"name": "activity_pullback_shadow_t1t2", "ready_count": 3, "total_count": 8},
                    },
                },
            },
        )

    def write_phase_acceptance(self, path: Path, schema_version: str, overall_status: str) -> None:
        write_json(path, {"schema_version": schema_version, "overall_status": overall_status})

    def write_inputs(self, base_path: Path, include_forbidden: bool, phase4_status: str) -> None:
        self.write_runtime_view(base_path / "track" / "tata_v1" / "tata_runtime_view_20260602.json", include_forbidden)
        self.write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260602.json")
        self.write_phase_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase3_acceptance_20260602.json",
            "tata_phase3_shadow_acceptance_v1",
            "PASS",
        )
        self.write_phase_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase4_acceptance_20260602.json",
            "tata_phase4_review_acceptance_v1",
            phase4_status,
        )

    def test_build_profile_passes_with_clean_inputs(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="PASS")

        profile = mod.build_push_profile(base_path, "20260602")

        self.assertEqual("tata_phase5_push_profile_v1", profile["schema_version"])
        self.assertTrue(profile["boundary"]["read_only"])
        self.assertEqual(
            [
                "bucket names group rows by entry source; advisory_label is the binding classification for downstream consumers"
            ],
            profile["boundary"]["notes"],
        )
        self.assertEqual(1, profile["summary"]["core_risk_upgrade_count"])
        self.assertEqual(0, profile["summary"]["watch_ops_filtered_count"])
        self.assertEqual("core_risk_warning_candidate", profile["core_risk_upgrade_candidates"][0]["advisory_label"])
        self.assertEqual(0, profile["summary"]["core_repair_or_realization_count"])
        self.assertEqual(1, profile["summary"]["watch_label_only_count"])
        self.assertEqual(1, profile["summary"]["watch_review_summary_count"])
        self.assertEqual(2, profile["summary"]["total_watch_candidate_count"])
        self.assertEqual("watch_review_summary_only", profile["watch_label_only_candidates"][1]["advisory_label"])
        self.assertEqual(3, profile["summary"]["shadow_suppressed_count"])
        self.assertEqual(0, profile["summary"]["core_acceleration_watch_count"])

    def test_build_profile_accepts_acceleration_watch_as_urgent_candidate(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="PASS")
        runtime_path = base_path / "track" / "tata_v1" / "tata_runtime_view_20260602.json"
        runtime_view = json.loads(runtime_path.read_text(encoding="utf-8"))
        runtime_view["core_state"]["rows"] = [
            {
                "ts_code": "002036.SZ",
                "current_state": "acceleration_watch",
                "last_event": "market_watch_strong_surge",
                "last_source": "intraday_urgent_sentinel",
                "evidence_level": "medium",
                "evidence_score": 36,
                "state_transition_key": "002036.SZ|acceleration_watch|20260602",
            }
        ]
        runtime_path.write_text(json.dumps(runtime_view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        profile = mod.build_push_profile(base_path, "20260602")

        self.assertEqual(1, profile["summary"]["core_risk_upgrade_count"])
        self.assertEqual(1, profile["summary"]["core_acceleration_watch_count"])
        self.assertEqual(
            "core_acceleration_watch_candidate",
            profile["core_risk_upgrade_candidates"][0]["advisory_label"],
        )

    def test_build_profile_filters_ops_watch_lines_and_keeps_evidence_context_allowlist(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="PASS")
        runtime_path = base_path / "track" / "tata_v1" / "tata_runtime_view_20260602.json"
        runtime_view = json.loads(runtime_path.read_text(encoding="utf-8"))
        runtime_view["task_sections"]["watch"].extend(
            [
                {
                    "name": "系统巡检",
                    "time": "08:35",
                    "status": "SUCCESS",
                    "engine": "intel",
                    "registry_reason": "runtime/data health",
                },
                {
                    "name": "关注股消息证据层",
                    "time": "09:58",
                    "status": "SUCCESS",
                    "engine": "direct",
                    "registry_reason": "context",
                },
            ]
        )
        runtime_path.write_text(json.dumps(runtime_view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        profile = mod.build_push_profile(base_path, "20260602")

        watch_names = {row["name"] for row in profile["watch_label_only_candidates"]}
        self.assertNotIn("系统巡检", watch_names)
        self.assertIn("关注股消息证据层", watch_names)
        self.assertEqual(1, profile["summary"]["watch_ops_filtered_count"])

    def test_build_profile_filters_normalized_ops_watch_reason(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="PASS")
        runtime_path = base_path / "track" / "tata_v1" / "tata_runtime_view_20260602.json"
        runtime_view = json.loads(runtime_path.read_text(encoding="utf-8"))
        runtime_view["task_sections"]["watch"].extend(
            [
                {
                    "name": "HTTP探针",
                    "time": "11:31",
                    "status": "SUCCESS",
                    "engine": "direct",
                    "registry_reason": " Data-Health ",
                }
            ]
        )
        runtime_path.write_text(json.dumps(runtime_view, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        profile = mod.build_push_profile(base_path, "20260602")

        watch_names = {row["name"] for row in profile["watch_label_only_candidates"]}
        self.assertNotIn("HTTP探针", watch_names)
        self.assertEqual(1, profile["summary"]["watch_ops_filtered_count"])

    def test_build_profile_fails_when_phase4_not_pass(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="FAIL")

        with self.assertRaisesRegex(mod.Phase5ProfileError, "phase4 acceptance must be PASS"):
            mod.build_push_profile(base_path, "20260602")

    def test_build_profile_fails_when_candidate_contains_forbidden_execution_token(self) -> None:
        import tata_phase5_push_profile as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=True, phase4_status="PASS")

        with self.assertRaisesRegex(mod.Phase5ProfileError, "forbidden execution tokens found"):
            mod.build_push_profile(base_path, "20260602")

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, phase4_status="PASS")

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase5_push_profile.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.md"

        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
