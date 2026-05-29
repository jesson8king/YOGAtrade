#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Acceptance tests for the read-only TATA runtime view."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


REGISTRY_TEXT = """---
schema_version: tata_v1_scope_registry_v1
status: documentation_only
---

# TATA V1 Scope Registry

## Core Tasks

| Time | Name | Method |
|---|---|---|
| 09:33 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |

## Watch Tasks

| Time | Name | Method | Reason |
|---|---|---|---|
| 09:35 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |

## Shadow Tasks

| Time | Name | Method | Reason |
|---|---|---|---|
| 17:33 | 催化前向验收 | `intel.catalyst-walk-forward` | validation gate for catalyst promotion; not a catalyst signal |

## Excluded Tasks

| Time | Name | Method | Reason |
|---|---|---|---|
| 09:25 | 竞价扫描 | `select.scan` | old selection chain |
"""


SCHEDULER_TEXT = """SCHEDULE = [
    ("09:25", "竞价扫描", "select", "scan"),
    ("09:33", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:35", "持仓盘中监控", "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("17:33", "催化前向验收", "intel", "catalyst-walk-forward"),
    ("21:10", "未分类任务", "intel", "unknown-task"),
]
"""


class TestTataRuntimeView(unittest.TestCase):
    def make_base_path(self) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="tata_runtime_view_test_")
        self.addCleanup(tmp.cleanup)
        base_path = Path(tmp.name)
        (base_path / "docs").mkdir(parents=True)
        (base_path / "docs" / "tata_v1_scope_registry_20260529.md").write_text(REGISTRY_TEXT, encoding="utf-8")
        (base_path / "yoga_scheduler.py").write_text(SCHEDULER_TEXT, encoding="utf-8")
        return base_path

    def write_scheduler_db(self, base_path: Path) -> None:
        db_path = base_path / "track" / "scheduler.db"
        db_path.parent.mkdir(parents=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                """
                CREATE TABLE task_runs (
                    date TEXT NOT NULL,
                    task_key TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    task_name TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    method TEXT NOT NULL,
                    schedule_time TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    scheduled_at TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    exit_code INTEGER,
                    error TEXT,
                    metadata_json TEXT,
                    PRIMARY KEY (date, task_key)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO task_runs (
                    date, task_key, task_id, task_name, engine, method, schedule_time,
                    status, attempt, scheduled_at, started_at, finished_at, exit_code, error, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "20260529",
                    "core",
                    "core",
                    "盘中紧急事件哨兵",
                    "direct",
                    "yoga_intraday_urgent_sentinel.py run --date today --write --push",
                    "09:33",
                    "SUCCESS",
                    1,
                    "2026-05-29 09:33:00",
                    "2026-05-29 09:33:09",
                    "2026-05-29 09:33:12",
                    0,
                    "",
                    "{}",
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def write_runtime_artifacts(self, base_path: Path) -> Path:
        alert_dir = base_path / "track" / "alert_state"
        urgent_dir = base_path / "track" / "intraday_urgent"
        watch_dir = base_path / "factor_backtest" / "reports" / "intraday_watch"
        alert_dir.mkdir(parents=True)
        urgent_dir.mkdir(parents=True)
        watch_dir.mkdir(parents=True)
        alert_path = alert_dir / "strong_alert_state_20260529.json"
        alert_path.write_text(
            json.dumps(
                {
                    "schema_version": "alert_state_v2",
                    "date": "20260529",
                    "symbols": {
                        "300265.SZ": {
                            "current_state": "realization_confirmed",
                            "last_pushed_state": "realization_confirmed",
                            "last_push_at": "2026-05-29T14:50:00",
                            "last_source": "intraday_urgent_sentinel",
                            "last_event": "gemini_realization_confirmed",
                            "evidence_score": 72,
                            "evidence_level": "high",
                            "history": [],
                        },
                        "600487.SH": {
                            "current_state": "repair_confirmed",
                            "last_pushed_state": "exhaustion_watch",
                            "last_push_at": "",
                            "last_source": "opening_scenario_validator",
                            "last_event": "repair",
                            "evidence_score": 48,
                            "evidence_level": "medium",
                            "history": [
                                {
                                    "from": "exhaustion_watch",
                                    "to": "repair_confirmed",
                                    "pushed": False,
                                }
                            ],
                        },
                    },
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        (urgent_dir / "unmapped_alert_state_events_20260529.jsonl").write_text(
            json.dumps({"event_type": "new_unknown_event"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (urgent_dir / "urgent_20260529_093300.jsonl").write_text(
            json.dumps({"ts_code": "300265.SZ"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (watch_dir / "intraday_watch_20260529_093500.jsonl").write_text(
            json.dumps({"ts_code": "600487.SH"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return alert_path

    def test_build_runtime_view_separates_scope_and_watermarks_shadow(self) -> None:
        import tata_runtime_view

        base_path = self.make_base_path()
        self.write_scheduler_db(base_path)
        self.write_runtime_artifacts(base_path)

        view = tata_runtime_view.build_runtime_view(base_path, "20260529")
        tata_runtime_view.ensure_no_excluded_in_main(view)

        self.assertEqual(1, len(view["task_sections"]["core"]))
        self.assertEqual(1, len(view["task_sections"]["watch"]))
        self.assertEqual(1, len(view["task_sections"]["shadow"]))
        self.assertEqual("SHADOW_ONLY_NOT_TATA_MAIN", view["task_sections"]["shadow"][0]["shadow_watermark"])
        self.assertEqual(1, len(view["audits"]["excluded_tasks"]))
        self.assertEqual("scan", view["audits"]["excluded_tasks"][0]["method"])
        self.assertEqual(1, view["summary"]["unclassified_task_count"])
        self.assertEqual("new_unknown_event", view["audits"]["unmapped_alert_state_event_types"][0]["event_type"])
        self.assertEqual(9, view["task_sections"]["core"][0]["scheduler_latency_seconds"])

    def test_core_state_dedupes_symbols_and_explains_equal_priority_transition(self) -> None:
        import tata_runtime_view

        base_path = self.make_base_path()
        self.write_runtime_artifacts(base_path)

        view = tata_runtime_view.build_runtime_view(base_path, "20260529")
        rows_by_code = {row["ts_code"]: row for row in view["core_state"]["rows"]}

        self.assertEqual(2, len(view["core_state"]["rows"]))
        self.assertEqual([], view["core_state"]["duplicate_state_transition_keys"])
        self.assertEqual(
            "upgrade_blocked_by_equal_priority",
            rows_by_code["600487.SH"]["state_transition_kind"],
        )
        self.assertEqual("yoga_alert_state", view["core_state"]["state_priority_snapshot"]["source"])
        self.assertIn("repair_confirmed", view["core_state"]["state_priority_snapshot"]["pushable_first_entry"])

    def test_state_transition_kind_uses_priority_snapshot_not_history_pushed(self) -> None:
        import tata_runtime_view

        equal_priority_state = {
            "history": [
                {
                    "from": "exhaustion_watch",
                    "to": "repair_confirmed",
                    "pushed": False,
                }
            ]
        }
        rank_upgrade_state = {
            "history": [
                {
                    "from": "acceleration_watch",
                    "to": "risk_warning",
                    "pushed": False,
                }
            ]
        }

        self.assertEqual(
            "upgrade_blocked_by_equal_priority",
            tata_runtime_view.state_transition_kind(equal_priority_state),
        )
        self.assertEqual("state_observed", tata_runtime_view.state_transition_kind(rank_upgrade_state))

    def test_strict_registry_rejects_unclassified_scheduler_task(self) -> None:
        import tata_runtime_view

        base_path = self.make_base_path()
        view = tata_runtime_view.build_runtime_view(base_path, "20260529")

        with self.assertRaises(tata_runtime_view.RuntimeViewError):
            tata_runtime_view.enforce_registry_strict(view)

    def test_write_outputs_only_tata_v1_and_preserves_alert_state(self) -> None:
        base_path = self.make_base_path()
        alert_path = self.write_runtime_artifacts(base_path)
        before_mtime_ns = alert_path.stat().st_mtime_ns

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_runtime_view.py"),
                "build",
                "--date",
                "20260529",
                "--base-path",
                str(base_path),
                "--write",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, proc.returncode, proc.stderr)
        json_path = base_path / "track" / "tata_v1" / "tata_runtime_view_20260529.json"
        md_path = base_path / "track" / "tata_v1" / "tata_runtime_view_20260529.md"
        self.assertEqual(base_path / "track" / "tata_v1" / "tata_runtime_view_20260529.json", json_path)
        self.assertEqual(base_path / "track" / "tata_v1" / "tata_runtime_view_20260529.md", md_path)
        self.assertTrue(json_path.exists())
        self.assertTrue(md_path.exists())
        self.assertEqual(json_path.resolve(), Path(json.loads(proc.stdout)["json"]).resolve())
        markdown_text = md_path.read_text(encoding="utf-8")
        self.assertIn("### Unmapped Alert-State Event Types", markdown_text)
        self.assertIn("| new_unknown_event | 1 |", markdown_text)
        self.assertIn("### Missing Sources", markdown_text)
        self.assertNotIn("{'event_type':", markdown_text)
        self.assertNotIn("{'source':", markdown_text)
        self.assertEqual(before_mtime_ns, alert_path.stat().st_mtime_ns)

    def test_cli_dry_run_does_not_write_outputs(self) -> None:
        base_path = self.make_base_path()
        self.write_runtime_artifacts(base_path)

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tata_runtime_view.py"),
                "build",
                "--date",
                "20260529",
                "--base-path",
                str(base_path),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("tata_runtime_view_v1", json.loads(proc.stdout)["schema_version"])
        self.assertFalse((base_path / "track" / "tata_v1").exists())

    def test_runtime_view_source_has_no_push_or_execution_calls(self) -> None:
        source = (ROOT / "tata_runtime_view.py").read_text(encoding="utf-8")

        self.assertNotIn("push_wechat(", source)
        self.assertNotIn("urgent_push_wechat(", source)
        self.assertNotIn("requests.post", source)
        self.assertNotIn("subprocess.", source)
        self.assertNotIn("production_gateway", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
