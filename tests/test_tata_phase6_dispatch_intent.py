#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the read-only TATA Phase 6 dispatch-intent builder."""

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


class TestTataPhase6DispatchIntent(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase6_dispatch_intent_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_phase5_profile(self, path: Path, include_forbidden: bool) -> None:
        core_reason = "validator_risk_warning"
        if include_forbidden:
            core_reason = "BUY should fail"
        write_json(
            path,
            {
                "schema_version": "tata_phase5_push_profile_v1",
                "date": "20260602",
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
                    "core_repair_or_realization_count": 1,
                    "watch_label_only_count": 1,
                    "watch_review_summary_count": 1,
                    "total_watch_candidate_count": 2,
                    "watch_ops_filtered_count": 0,
                    "shadow_suppressed_count": 1,
                    "core_risk_confirmed_count": 0,
                    "core_risk_warning_count": 1,
                },
                "core_risk_upgrade_candidates": [
                    {
                        "ts_code": "300265.SZ",
                        "semantic_state": "risk_warning",
                        "advisory_label": "core_risk_warning_candidate",
                        "last_event": core_reason,
                        "last_source": "opening_scenario_validator",
                        "evidence_level": "low",
                        "evidence_score": 0,
                        "state_transition_key": "300265.SZ|risk_warning|20260602",
                    }
                ],
                "core_repair_or_realization_candidates": [
                    {
                        "ts_code": "301120.SZ",
                        "semantic_state": "repair_observe",
                        "advisory_label": "core_repair_or_realization_candidate",
                        "last_event": "repair_watch",
                        "last_source": "opening_scenario_validator",
                        "evidence_level": "low",
                        "evidence_score": 0,
                        "state_transition_key": "301120.SZ|repair_observe|20260602",
                    }
                ],
                "watch_label_only_candidates": [
                    {
                        "line_key": "持仓盘中监控",
                        "name": "持仓盘中监控",
                        "registry_reason": "position observation line",
                        "advisory_label": "watch_label_only",
                        "source": "runtime_watch",
                    },
                    {
                        "line_key": "kpl_execution_ledger",
                        "name": "KPL execution ledger",
                        "advisory_label": "watch_review_summary_only",
                        "source": "review_watch",
                    },
                ],
                "shadow_suppressed_candidates": [
                    {
                        "line_key": "catalyst_walk_forward",
                        "name": "catalyst_walk_forward",
                        "registry_reason": "catalyst shadow",
                        "advisory_label": "shadow_observation_only",
                        "source": "review_shadow",
                    }
                ],
            },
        )

    def write_phase5_acceptance(self, path: Path, overall_status: str) -> None:
        write_json(
            path,
            {
                "schema_version": "tata_phase5_push_profile_acceptance_v1",
                "overall_status": overall_status,
            },
        )

    def write_inputs(self, base_path: Path, include_forbidden: bool, acceptance_status: str) -> None:
        self.write_phase5_profile(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_20260602.json",
            include_forbidden,
        )
        self.write_phase5_acceptance(
            base_path / "track" / "tata_v1" / "tata_phase5_push_profile_acceptance_20260602.json",
            acceptance_status,
        )

    def test_build_intent_passes_with_clean_inputs(self) -> None:
        import tata_phase6_dispatch_intent as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        intent = mod.build_dispatch_intent(base_path, "20260602")

        self.assertEqual("tata_phase6_dispatch_intent_v1", intent["schema_version"])
        self.assertTrue(intent["boundary"]["read_only"])
        self.assertFalse(intent["boundary"]["execution_language_allowed"])
        self.assertFalse(intent["boundary"]["threshold_feedback_allowed"])
        self.assertEqual(1, intent["summary"]["urgent_review_only_count"])
        self.assertEqual(3, intent["summary"]["watch_review_only_count"])
        self.assertEqual(1, intent["summary"]["shadow_suppressed_only_count"])
        self.assertEqual("urgent_review_only", intent["urgent_review_only_candidates"][0]["dispatch_intent"])
        self.assertEqual("watch_review_only", intent["watch_review_only_candidates"][0]["dispatch_intent"])
        self.assertEqual("shadow_suppressed_only", intent["shadow_suppressed_only_candidates"][0]["dispatch_intent"])

    def test_build_intent_fails_when_phase5_acceptance_not_pass(self) -> None:
        import tata_phase6_dispatch_intent as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="FAIL")

        with self.assertRaisesRegex(mod.Phase6DispatchIntentError, "phase5 acceptance must be PASS"):
            mod.build_dispatch_intent(base_path, "20260602")

    def test_build_intent_fails_when_forbidden_token_present(self) -> None:
        import tata_phase6_dispatch_intent as mod

        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=True, acceptance_status="PASS")

        with self.assertRaisesRegex(mod.Phase6DispatchIntentError, "forbidden execution tokens found"):
            mod.build_dispatch_intent(base_path, "20260602")

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        self.write_inputs(base_path, include_forbidden=False, acceptance_status="PASS")

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase6_dispatch_intent.py"),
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase6_dispatch_intent_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
