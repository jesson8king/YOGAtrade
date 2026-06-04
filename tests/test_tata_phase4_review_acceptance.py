#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Acceptance tests for TATA Phase 4 review-view acceptance."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def write_review_view(path: Path, trade_date: str, include_forbidden_markdown: bool, include_forbidden_json: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "tata_review_view_v1",
        "date": trade_date,
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
        },
        "summary": {
            "source_count": 8,
            "found_source_count": 8,
            "missing_source_warning_count": 0,
            "core_sections_ready": 5,
            "watch_sections_ready": 1,
            "shadow_sections_ready": 2,
        },
        "sources": [
            {"name": "daily_review", "required": True, "found": True},
            {"name": "evening_analysis", "required": True, "found": True},
            {"name": "ai_accuracy_report", "required": True, "found": True},
        ],
        "core_review": {
            "data_harbor_daily_review": {},
            "data_harbor_evening_analysis": {},
            "data_harbor_ai_accuracy_report": {},
        },
        "watch_review": {"kpl_execution_ledger": {}},
        "shadow_review": {
            "catalyst_walk_forward": {"shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN"},
            "catalyst_t1t2_replay": {"shadow_watermark": "SHADOW_ONLY_NOT_TATA_MAIN"},
        },
    }
    if include_forbidden_json:
        payload["shadow_review"]["catalyst_walk_forward"]["next_action"] = "BUY not allowed"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path = path.with_suffix(".md")
    text = "# review\n"
    if include_forbidden_markdown:
        text += "BUY\n"
    md_path.write_text(text, encoding="utf-8")


class TestTataPhase4ReviewAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase4_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_build_acceptance_passes_when_review_views_are_clean(self) -> None:
        import tata_phase4_review_acceptance as mod

        base_path = self.make_base_path()
        write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260529.json", "20260529", False, False)
        write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260601.json", "20260601", False, False)

        acceptance = mod.build_acceptance(base_path, ["20260529", "20260601"], "20260602")

        self.assertEqual("PASS", acceptance["overall_status"])
        self.assertEqual(2, acceptance["window"]["passed_view_count"])

    def test_build_acceptance_fails_when_markdown_contains_forbidden_execution_token(self) -> None:
        import tata_phase4_review_acceptance as mod

        base_path = self.make_base_path()
        write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260601.json", "20260601", True, False)

        acceptance = mod.build_acceptance(base_path, ["20260601"], "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        checks = acceptance["days"][0]["checks"]
        failed = {row["name"]: row for row in checks if not row["passed"]}
        self.assertIn("forbidden_execution_tokens_absent", failed)

    def test_build_acceptance_fails_when_json_contains_forbidden_execution_token(self) -> None:
        import tata_phase4_review_acceptance as mod

        base_path = self.make_base_path()
        write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260601.json", "20260601", False, True)

        acceptance = mod.build_acceptance(base_path, ["20260601"], "20260602")

        self.assertEqual("FAIL", acceptance["overall_status"])
        checks = acceptance["days"][0]["checks"]
        failed = {row["name"]: row for row in checks if not row["passed"]}
        self.assertIn("forbidden_execution_tokens_absent_json", failed)

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        write_review_view(base_path / "track" / "tata_v1" / "tata_review_view_20260529.json", "20260529", False, False)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase4_review_acceptance.py"),
                "build",
                "--dates",
                "20260529",
                "--as-of",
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
        json_path = base_path / "track" / "tata_v1" / "tata_phase4_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase4_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
