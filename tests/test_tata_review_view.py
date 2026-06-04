#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Acceptance tests for the read-only TATA review view."""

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


class TestTataReviewView(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_review_view_test_")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def write_sources(self, base_path: Path) -> None:
        write_json(
            base_path / "track" / "data_harbor_daily_review_20260601.json",
            {
                "date": "20260601",
                "stage": "daily_refresh",
                "degradation_level": "degraded",
                "replay_mode": "live",
                "market_summary_lines": ["market line 1", "market line 2"],
                "warnings": ["warning 1"],
                "position_section": {"enabled": True},
                "watch_section": {"enabled": False},
                "shadow_section": {"enabled": False},
                "truth_replay_section": {"enabled": False},
                "gate_decisions": {"push_allowed": False},
            },
        )
        write_json(
            base_path / "track" / "data_harbor_55_analysis_20260601.json",
            {
                "date": "20260601",
                "analysis_status": "usable_for_observation",
                "accuracy_mode": "abstain",
                "confidence_grade": "low",
                "market_read": {"label": "neutral", "conclusion": "stay conservative"},
                "continuation_judgments": [{"name": "AI应用"}],
                "risk_controls": ["control 1"],
                "input_warnings": [],
            },
        )
        write_json(
            base_path / "track" / "data_harbor_ai_accuracy_report_latest.json",
            {
                "midday_summary": {"abstain_correct_rate": 1.0},
                "evening_summary": {"average_score": 12.5, "theme_hit_rate": 0.5},
                "midday_rows": [{"date": "20260601", "analysis_status": "success"}],
                "evening_rows": [{"date": "20260601", "analysis_status": "usable_for_observation"}],
            },
        )
        write_json(
            base_path / "track" / "gemini_scenario_accuracy" / "gemini_scenario_accuracy_20260601.json",
            {
                "date": "20260601",
                "brief_date": "20260531",
                "row_count": 2,
                "evidence_only": True,
                "manual_decision_only": True,
                "alignment_counts": {"match": 1},
            },
        )
        truth_dir = base_path / "factor_backtest" / "reports" / "intraday_watch_truth"
        truth_dir.mkdir(parents=True, exist_ok=True)
        (truth_dir / "intraday_truth_20260601_20260601_150311.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "watch_item": {"ts_code": "300265.SZ", "source_family": "manual_position_snapshot"},
                            "alert": {"category": "price"},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "watch_item": {"ts_code": "300265.SZ", "source_family": "kpl_lock_king_shadow"},
                            "alert": {"category": "volume"},
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        write_json(
            base_path / "track" / "kaipanla" / "lock_king_execution_ledger_latest.json",
            {
                "read_only": True,
                "manual_decision_only": True,
                "promotion_gate_ready": False,
                "outstanding_execution_evidence_gap": True,
                "summary": {
                    "total_candidates": 10,
                    "minute_lock_count": 8,
                    "openable_pool_count": 2,
                    "queue_buy_uncertain_fill_count": 6,
                },
            },
        )
        write_json(
            base_path / "track" / "catalyst_walk_forward_latest.json",
            {
                "operation_decision": "continue_shadow_insufficient_live_samples",
                "summary": {"live_signal_count": 5},
                "next_action": "continue shadow",
            },
        )
        write_json(
            base_path / "track" / "catalyst_t1t2_replay_latest.json",
            {
                "operation_decision": "shadow_only_keep_observing",
                "selected_rule": {"mv_min": 200.0},
                "selected_summary": {
                    "name": "activity_pullback_shadow_t1t2",
                    "total_count": 20,
                    "ready_count": 15,
                    "hit_3pct_t2_rate": 0.7,
                    "stop_3pct_t2_rate": 0.2,
                },
                "next_action": "keep observing",
            },
        )

    def test_build_review_view_aggregates_core_watch_shadow_sections(self) -> None:
        import tata_review_view

        base_path = self.make_base_path()
        self.write_sources(base_path)

        view = tata_review_view.build_review_view(base_path, "20260601")

        self.assertEqual("tata_review_view_v1", view["schema_version"])
        self.assertTrue(view["boundary"]["read_only"])
        self.assertFalse(view["boundary"]["execution_language_allowed"])
        self.assertEqual("usable_for_observation", view["core_review"]["data_harbor_evening_analysis"]["analysis_status"])
        self.assertEqual(2, view["core_review"]["intraday_truth"]["row_count"])
        self.assertEqual(10, view["watch_review"]["kpl_execution_ledger"]["total_candidates"])
        self.assertEqual("SHADOW_ONLY_NOT_TATA_MAIN", view["shadow_review"]["catalyst_walk_forward"]["shadow_watermark"])
        self.assertEqual(0, view["summary"]["missing_source_warning_count"])
        self.assertTrue(view["core_review"]["data_harbor_ai_accuracy_report"]["midday_row_present_for_today"])
        self.assertTrue(view["core_review"]["data_harbor_ai_accuracy_report"]["evening_row_present_for_today"])

    def test_build_review_view_reports_optional_missing_sources(self) -> None:
        import tata_review_view

        base_path = self.make_base_path()
        self.write_sources(base_path)
        (base_path / "track" / "gemini_scenario_accuracy" / "gemini_scenario_accuracy_20260601.json").unlink()

        view = tata_review_view.build_review_view(base_path, "20260601")

        self.assertIsNone(view["core_review"]["gemini_scenario_accuracy"])
        self.assertEqual(1, view["summary"]["missing_source_warning_count"])
        self.assertEqual("gemini_scenario_accuracy", view["audits"]["missing_source_warnings"][0]["name"])

    def test_build_review_view_flags_missing_accuracy_row_for_today(self) -> None:
        import tata_review_view

        base_path = self.make_base_path()
        self.write_sources(base_path)
        write_json(
            base_path / "track" / "data_harbor_ai_accuracy_report_latest.json",
            {
                "midday_summary": {"abstain_correct_rate": 1.0},
                "evening_summary": {"average_score": 12.5, "theme_hit_rate": 0.5},
                "midday_rows": [{"date": "20260531", "analysis_status": "success"}],
                "evening_rows": [{"date": "20260531", "analysis_status": "usable_for_observation"}],
            },
        )

        view = tata_review_view.build_review_view(base_path, "20260601")

        self.assertFalse(view["core_review"]["data_harbor_ai_accuracy_report"]["midday_row_present_for_today"])
        self.assertFalse(view["core_review"]["data_harbor_ai_accuracy_report"]["evening_row_present_for_today"])

    def test_cli_build_write_emits_json_and_markdown(self) -> None:
        base_path = self.make_base_path()
        self.write_sources(base_path)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_review_view.py"),
                "build",
                "--date",
                "20260601",
                "--write",
                "--base-path",
                str(base_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

        payload = json.loads(proc.stdout)
        json_path = base_path / "track" / "tata_v1" / "tata_review_view_20260601.json"
        md_path = base_path / "track" / "tata_v1" / "tata_review_view_20260601.md"

        self.assertEqual(json_path.resolve(), Path(payload["json"]).resolve())
        self.assertEqual(md_path.resolve(), Path(payload["md"]).resolve())
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()
