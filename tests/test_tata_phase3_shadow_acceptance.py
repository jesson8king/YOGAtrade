#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for compressed TATA Phase 3 shadow acceptance."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


class TestTataPhase3ShadowAcceptance(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_phase3_acceptance_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_view(self, base_path: Path, trade_date: str, *, shadow_watermark: str) -> Path:
        view_dir = base_path / "track" / "tata_v1"
        view_dir.mkdir(parents=True, exist_ok=True)
        path = view_dir / f"tata_runtime_view_{trade_date}.json"
        payload = {
            "schema_version": "tata_runtime_view_v1",
            "date": trade_date,
            "boundary": {
                "read_only": True,
                "push_allowed": False,
                "scheduler_integration": False,
                "forbidden_actions": ["BUY", "SELL", "AUTO_PASS", "AUTO_REJECT"],
            },
            "summary": {
                "task_counts": {"core": 2, "watch": 3, "shadow": 1},
                "excluded_task_count": 1,
                "unclassified_task_count": 0,
                "missing_source_warning_count": 0,
                "core_state_count": 1,
                "dense_morning_latency_count": 1,
            },
            "task_sections": {
                "core": [{"scope_category": "core", "method": "core"}],
                "watch": [{"scope_category": "watch", "method": "watch"}],
                "shadow": [
                    {
                        "scope_category": "shadow",
                        "method": "shadow",
                        "shadow_watermark": shadow_watermark,
                    }
                ],
            },
        }
        path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def write_three_views(self, base_path: Path) -> None:
        for trade_date in ("20260529", "20260601", "20260602"):
            self.write_view(base_path, trade_date, shadow_watermark="SHADOW_ONLY_NOT_TATA_MAIN")

    def test_three_day_acceptance_passes_when_all_views_pass(self) -> None:
        import tata_phase3_shadow_acceptance as mod

        base_path = self.make_base_path()
        self.write_three_views(base_path)

        report = mod.build_acceptance(base_path, ["20260529", "20260601", "20260602"], "20260602")

        self.assertEqual("PASS", report["overall_status"])
        self.assertEqual(3, report["window"]["passed_view_count"])
        self.assertTrue(all(day["status"] == "PASS" for day in report["days"]))

    def test_missing_runtime_view_fails_acceptance(self) -> None:
        import tata_phase3_shadow_acceptance as mod

        base_path = self.make_base_path()
        self.write_view(base_path, "20260529", shadow_watermark="SHADOW_ONLY_NOT_TATA_MAIN")
        self.write_view(base_path, "20260601", shadow_watermark="SHADOW_ONLY_NOT_TATA_MAIN")

        report = mod.build_acceptance(base_path, ["20260529", "20260601", "20260602"], "20260602")

        self.assertEqual("FAIL", report["overall_status"])
        self.assertEqual("FAIL", report["days"][2]["status"])
        self.assertEqual("runtime_view_exists", report["days"][2]["checks"][0]["name"])

    def test_missing_shadow_watermark_fails_acceptance(self) -> None:
        import tata_phase3_shadow_acceptance as mod

        base_path = self.make_base_path()
        self.write_view(base_path, "20260529", shadow_watermark="SHADOW_ONLY_NOT_TATA_MAIN")
        self.write_view(base_path, "20260601", shadow_watermark="")
        self.write_view(base_path, "20260602", shadow_watermark="SHADOW_ONLY_NOT_TATA_MAIN")

        report = mod.build_acceptance(base_path, ["20260529", "20260601", "20260602"], "20260602")

        self.assertEqual("FAIL", report["overall_status"])
        failed_checks = [check["name"] for check in report["days"][1]["checks"] if not check["passed"]]
        self.assertIn("shadow_rows_watermarked", failed_checks)

    def test_cli_write_outputs_only_acceptance_summary(self) -> None:
        base_path = self.make_base_path()
        self.write_three_views(base_path)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_phase3_shadow_acceptance.py"),
                "build",
                "--dates",
                "20260529,20260601,20260602",
                "--as-of",
                "20260602",
                "--base-path",
                str(base_path),
                "--write",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, proc.returncode, proc.stderr)
        result = json.loads(proc.stdout)
        json_path = base_path / "track" / "tata_v1" / "tata_phase3_acceptance_20260602.json"
        md_path = base_path / "track" / "tata_v1" / "tata_phase3_acceptance_20260602.md"
        self.assertEqual(json_path.resolve(), Path(result["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(result["md"]).resolve())
        self.assertEqual("PASS", result["status"])
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())
        self.assertIn("TATA Phase 3 Shadow Acceptance", md_path.read_text(encoding="utf-8"))

    def test_requires_exactly_three_unique_dates(self) -> None:
        import tata_phase3_shadow_acceptance as mod

        with self.assertRaises(ValueError):
            mod.parse_dates("20260529,20260601")
        with self.assertRaises(ValueError):
            mod.parse_dates("20260529,20260601,20260601")


if __name__ == "__main__":
    unittest.main(verbosity=2)
