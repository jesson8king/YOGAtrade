#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused runtime/scheduler reliability checks."""

from __future__ import annotations

import datetime
import os
import re
import sys
import unittest
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


class TestRuntimeScheduler(unittest.TestCase):
    def test_run_python_script_missing_file_reports_failure(self):
        from yoga_runtime import run_python_script

        result = run_python_script("definitely_missing_yoga_script.py", cwd=str(ROOT), timeout=1)

        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, 127)
        self.assertTrue(result.missing and result.missing.endswith("definitely_missing_yoga_script.py"))

    def test_task_status_helpers_roundtrip(self):
        from yoga_runtime import TASK_STATUS_ENV_VAR, load_task_status, task_status_is_ok, write_task_status

        with tempfile.TemporaryDirectory(prefix="yoga_status_test_") as tmp:
            status_path = os.path.join(tmp, "status.json")
            old_value = os.environ.get(TASK_STATUS_ENV_VAR)
            os.environ[TASK_STATUS_ENV_VAR] = status_path
            try:
                write_task_status("partial_success", "truth recorded with partial labels", rows=11)
                payload = load_task_status(status_path)
            finally:
                if old_value is None:
                    os.environ.pop(TASK_STATUS_ENV_VAR, None)
                else:
                    os.environ[TASK_STATUS_ENV_VAR] = old_value

        self.assertEqual(payload["status"], "partial_success")
        self.assertTrue(task_status_is_ok(payload))

    def test_scheduler_trading_day_uses_local_market_cache_and_overrides(self):
        import yoga_scheduler

        self.assertTrue(yoga_scheduler._is_trading_day("20260430"))
        self.assertFalse(yoga_scheduler._is_trading_day("20260501"))
        self.assertFalse(yoga_scheduler._is_trading_day("20260504"))
        self.assertTrue(yoga_scheduler._is_trading_day("20260506"))
        self.assertFalse(yoga_scheduler._is_trading_day("20261001"))
        self.assertTrue(yoga_scheduler._is_trading_day("20261008"))

    def test_scheduler_direct_task_splits_script_args(self):
        import yoga_scheduler

        calls = []

        def fake_run_python_script(script, args=None, **kwargs):
            calls.append((script, args, kwargs))

            class Result:
                ok = True
                timed_out = False
                missing = None
                returncode = 0
                task_status = None

            return Result()

        orig_runner = yoga_scheduler.run_python_script
        yoga_scheduler.run_python_script = fake_run_python_script
        try:
            result = yoga_scheduler._run_task("direct", "kpl_intraday_tracker.py verify")
        finally:
            yoga_scheduler.run_python_script = orig_runner

        self.assertTrue(result["ok"])
        self.assertEqual(calls[0][0], "kpl_intraday_tracker.py")
        self.assertEqual(calls[0][1], ["verify"])

    def test_scheduler_daytime_opening_scenarios_use_balanced_policy(self):
        import yoga_scheduler

        target_times = {"10:06", "10:36", "11:06", "13:36", "14:06", "14:51"}
        methods = [entry[3] for entry in yoga_scheduler.SCHEDULE if entry[0] in target_times and entry[1].startswith("Gemini剧本前瞻")]
        self.assertTrue(methods)
        self.assertTrue(all("--push-policy balanced" in method for method in methods))

    def test_tata_scope_registry_covers_current_scheduler_methods(self):
        import yoga_scheduler

        registry_path = ROOT / "docs" / "tata_v1_scope_registry_20260529.md"
        registry_text = registry_path.read_text(encoding="utf-8")
        registry_methods = set(re.findall(r"`([^`]+)`", registry_text))
        normalized_methods = set(registry_methods)
        for method in registry_methods:
            for prefix in ("intel.", "select.", "trade."):
                if method.startswith(prefix):
                    normalized_methods.add(method[len(prefix):])

        scheduler_methods = {entry[3] for entry in yoga_scheduler.SCHEDULE}
        missing_methods = sorted(method for method in scheduler_methods if method not in normalized_methods)

        self.assertEqual([], missing_methods)

    def test_scheduler_run_task_accepts_non_blocking_task_status(self):
        import yoga_scheduler

        def fake_run_python_script(script, args=None, **kwargs):
            class Result:
                ok = False
                timed_out = False
                missing = None
                returncode = 1
                task_status = {"status": "deferred", "message": "bridge unavailable"}

            return Result()

        orig_runner = yoga_scheduler.run_python_script
        yoga_scheduler.run_python_script = fake_run_python_script
        try:
            result = yoga_scheduler._run_task("intel", "distill-cross")
        finally:
            yoga_scheduler.run_python_script = orig_runner

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "deferred")

    def test_dependency_requires_executed_task_and_fresh_artifacts(self):
        import yoga_scheduler

        with tempfile.TemporaryDirectory(prefix="yoga_sched_test_") as tmp:
            orig_base = yoga_scheduler.BASE_PATH
            yoga_scheduler.BASE_PATH = tmp
            try:
                track = Path(tmp) / "track"
                track.mkdir()
                for name in ["pipeline_report_20260430.json", "ai_focus.json"]:
                    path = track / name
                    path.write_text("{}", encoding="utf-8")
                    fresh_ts = datetime.datetime(2026, 4, 30, 23, 10).timestamp()
                    os.utime(path, (fresh_ts, fresh_ts))

                self.assertFalse(yoga_scheduler._dependency_satisfied("brain-eve", set(), "20260430"))
                self.assertTrue(
                    yoga_scheduler._dependency_satisfied(
                        "brain-eve", {"20260430_23:10_选股管线_pipeline"}, "20260430"
                    )
                )
            finally:
                yoga_scheduler.BASE_PATH = orig_base

    def test_scheduler_store_status_flow(self):
        from yoga_scheduler_store import SchedulerStore

        with tempfile.TemporaryDirectory(prefix="yoga_store_test_") as tmp:
            store = SchedulerStore(Path(tmp) / "scheduler.db")
            store.record_scheduled(
                date="20260430",
                task_key="20260430_manual_direct_test",
                task_id="manual_direct_test",
                task_name="manual",
                engine="direct",
                method="kpl_intraday_tracker.py verify",
                schedule_time="manual",
                scheduled_at="2026-04-30 15:20:00",
            )
            attempt = store.mark_started(
                date="20260430",
                task_key="20260430_manual_direct_test",
                started_at="2026-04-30 15:20:01",
            )
            self.assertEqual(attempt, 1)
            store.mark_finished(
                date="20260430",
                task_key="20260430_manual_direct_test",
                ok=True,
                finished_at="2026-04-30 15:20:02",
                exit_code=0,
            )

            self.assertTrue(store.is_terminal("20260430", "20260430_manual_direct_test"))
            self.assertIn("kpl_intraday_tracker.py verify", store.successful_methods("20260430"))

            store.record_scheduled(
                date="20260430",
                task_key="20260430_blocked_test",
                task_id="blocked_test",
                task_name="blocked",
                engine="select",
                method="brain-eve",
                schedule_time="23:30",
                scheduled_at="2026-04-30 23:30:00",
            )
            store.mark_blocked(
                date="20260430",
                task_key="20260430_blocked_test",
                reason="dependency_not_satisfied:pipeline",
                finished_at="2026-04-30 23:33:00",
            )
            self.assertFalse(store.is_terminal("20260430", "20260430_blocked_test"))

    def test_task_specs_are_generated_from_current_schedule(self):
        import yoga_scheduler

        self.assertTrue(yoga_scheduler.TASK_SPECS)
        pipeline_specs = [s for s in yoga_scheduler.TASK_SPECS.values() if s.method == "pipeline"]
        self.assertTrue(pipeline_specs)
        self.assertTrue(any(s.resource_group == "ai" for s in yoga_scheduler.TASK_SPECS.values()))
        self.assertTrue(any(s.resource_group == "trade" for s in yoga_scheduler.TASK_SPECS.values()))

    def test_dag_dry_run_uses_20260430_artifacts(self):
        from yoga_scheduler_dag import evaluate_dag

        report = evaluate_dag("20260430", as_of="23:59")
        self.assertEqual(report["mode"], "dry-run")
        self.assertTrue(report["trading_day"])
        self.assertGreater(report["summary"].get("SATISFIED", 0), 0)
        self.assertTrue(any(t["method"] == "pipeline" and t["status"] == "SATISFIED" for t in report["tasks"]))
        self.assertTrue(any(t["method"] == "brain-eve" and t["status"] == "SATISFIED" for t in report["tasks"]))

    def test_dag_dry_run_skips_non_trading_day_intraday(self):
        from yoga_scheduler_dag import evaluate_dag

        report = evaluate_dag("20260504", as_of="15:00")
        self.assertFalse(report["trading_day"])
        self.assertTrue(any(t["status"] == "SKIPPED" and t["reason"] == "non_trading_intraday" for t in report["tasks"]))

    def test_dag_shadow_once_writes_jsonl(self):
        from yoga_scheduler_dag import run_shadow_once

        with tempfile.TemporaryDirectory(prefix="yoga_shadow_test_") as tmp:
            out = Path(tmp) / "shadow.jsonl"
            result = run_shadow_once(out, now=datetime.datetime(2026, 4, 30, 23, 10), window_minutes=0)
            self.assertGreaterEqual(result["written"], 1)
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertTrue(any("pipeline" in line for line in lines))

    def test_compare_shadow_parses_scheduler_log_and_reports_drift(self):
        from yoga_scheduler_dag import compare_shadow, parse_scheduler_log

        with tempfile.TemporaryDirectory(prefix="yoga_compare_test_") as tmp:
            tmp_path = Path(tmp)
            dag_report = tmp_path / "dag.json"
            sched_log = tmp_path / "scheduler.log"
            dag_report.write_text(
                """
{
  "mode": "dry-run",
  "date": "20260504",
  "as_of": "09:30",
  "trading_day": false,
  "tasks": [
    {"time": "07:50", "name": "隔夜新闻采集", "method": "overnight-news", "status": "READY"},
    {"time": "09:20", "name": "竞价快照预热", "method": "auction-warmup", "status": "SKIPPED"},
    {"time": "23:25", "name": "晚场终审", "method": "opus-brain", "status": "FUTURE"}
  ]
}
""".strip(),
                encoding="utf-8",
            )
            sched_log.write_text(
                "\n".join([
                    "[2026-05-04 07:50:06] [INFO] ⏰ 🔔 触发: [07:50] 隔夜新闻采集",
                    "[2026-05-04 09:21:22] [INFO] ⏰ ⏭ 非交易日跳过(盘中): 竞价快照预热",
                    "[2026-05-04 09:30:06] [INFO] ⏰ 🔔 触发: [09:30] 不应触发任务",
                    "",
                ]),
                encoding="utf-8",
            )

            parsed = parse_scheduler_log(sched_log, "20260504")
            self.assertEqual(len(parsed["runs"]), 2)
            self.assertEqual(len(parsed["skips"]), 1)
            self.assertEqual(len(parsed["timeouts"]), 0)

            report = compare_shadow("20260504", dag_report_path=dag_report, scheduler_log_path=sched_log, as_of="09:30")
            self.assertFalse(report["summary"]["ok"])
            self.assertEqual(report["summary"]["missing_runs"], 0)
            self.assertEqual(report["summary"]["missing_skips"], 0)
            self.assertEqual(report["summary"]["unexpected_runs"], 1)
            self.assertEqual(report["unexpected_runs"][0]["name"], "不应触发任务")

    def test_compare_shadow_accepts_known_task_name_aliases(self):
        from yoga_scheduler_dag import compare_shadow

        with tempfile.TemporaryDirectory(prefix="yoga_compare_alias_test_") as tmp:
            tmp_path = Path(tmp)
            dag_report = tmp_path / "dag.json"
            sched_log = tmp_path / "scheduler.log"
            dag_report.write_text(
                """
{
  "mode": "dry-run",
  "date": "20260430",
  "as_of": "23:30",
  "trading_day": true,
  "tasks": [
    {"time": "23:25", "name": "晚场终审", "method": "opus-brain", "status": "READY"}
  ]
}
""".strip(),
                encoding="utf-8",
            )
            sched_log.write_text(
                "[2026-04-30 23:27:28] [INFO] ⏰ 🔔 触发: [23:25] Opus终审\n",
                encoding="utf-8",
            )

            report = compare_shadow("20260430", dag_report_path=dag_report, scheduler_log_path=sched_log, as_of="23:30")
            self.assertTrue(report["summary"]["ok"])

    def test_compare_shadow_explains_missing_runs_after_timeout(self):
        from yoga_scheduler_dag import compare_shadow

        with tempfile.TemporaryDirectory(prefix="yoga_compare_timeout_test_") as tmp:
            tmp_path = Path(tmp)
            dag_report = tmp_path / "dag.json"
            sched_log = tmp_path / "scheduler.log"
            dag_report.write_text(
                """
{
  "mode": "dry-run",
  "date": "20260430",
  "as_of": "20:10",
  "trading_day": true,
  "tasks": [
    {"time": "20:03", "name": "V23信号富化", "method": "signal-enrich", "status": "READY"},
    {"time": "20:05", "name": "自进化分析(V16.0)", "method": "evolution", "status": "READY"}
  ]
}
""".strip(),
                encoding="utf-8",
            )
            sched_log.write_text(
                "\n".join([
                    "[2026-04-30 20:03:28] [INFO] ⏰ 🔔 触发: [20:03] V23信号富化",
                    "[2026-04-30 20:13:28] [ERROR] ⏰ ⏰ 任务超时(600s)被kill: intel.signal-enrich",
                    "",
                ]),
                encoding="utf-8",
            )

            report = compare_shadow("20260430", dag_report_path=dag_report, scheduler_log_path=sched_log, as_of="20:10")
            self.assertEqual(report["summary"]["missing_runs"], 1)
            self.assertEqual(report["drift_explanations"][0]["likely_cause"], "serial_scheduler_blocked_by_timeout")

    def test_queue_plan_and_execute_dry_run(self):
        from yoga_scheduler_queue import plan_queue, execute_once
        from yoga_scheduler_store import SchedulerStore

        with tempfile.TemporaryDirectory(prefix="yoga_queue_test_") as tmp:
            db_path = Path(tmp) / "scheduler.db"
            report = plan_queue("20260430", as_of="08:20", db_path=db_path)
            self.assertEqual(report["mode"], "queue-plan")
            self.assertGreaterEqual(report["ready"], 1)
            self.assertEqual(SchedulerStore(db_path).recent_runs("20260430"), [])

            exec_report = execute_once("20260430", as_of="08:20", max_workers=2, dry_run=True, db_path=db_path)
            self.assertEqual(exec_report["mode"], "queue-execute-once")
            self.assertGreaterEqual(exec_report["planned"], 1)
            self.assertIn("dry_run_success", exec_report["summary"])

    def test_shadow_tick_writes_jsonl_and_uses_dry_run(self):
        from yoga_scheduler_queue import shadow_tick

        with tempfile.TemporaryDirectory(prefix="yoga_shadow_queue_test_") as tmp:
            tmp_path = Path(tmp)
            report = shadow_tick(
                now=datetime.datetime(2026, 4, 30, 8, 20),
                window_minutes=0,
                max_workers=2,
                db_path=tmp_path / "shadow.db",
                log_path=tmp_path / "shadow.jsonl",
            )
            self.assertEqual(report["dry_run"], True)
            self.assertEqual(report["planned"], 1)
            self.assertIn("dry_run_success", report["summary"])
            lines = (tmp_path / "shadow.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("盘前情报编译", lines[0])

    def test_shadow_daemon_cli_requires_dry_run(self):
        import subprocess

        proc = subprocess.run(
            [sys.executable, str(ROOT / "yoga_scheduler_queue.py"), "--shadow-daemon", "--once"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--shadow-daemon requires --dry-run", proc.stderr)

    def test_shadow_daemon_once_cli_honors_date_and_as_of(self):
        import subprocess

        with tempfile.TemporaryDirectory(prefix="yoga_shadow_cli_test_") as tmp:
            tmp_path = Path(tmp)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "yoga_scheduler_queue.py"),
                    "--shadow-daemon",
                    "--dry-run",
                    "--once",
                    "--date",
                    "20260430",
                    "--as-of",
                    "08:20",
                    "--window-minutes",
                    "0",
                    "--db-path",
                    str(tmp_path / "shadow.db"),
                    "--output",
                    str(tmp_path / "shadow.jsonl"),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('"date": "20260430"', proc.stdout)
            self.assertIn('"planned": 1', proc.stdout)
            self.assertIn("盘前情报编译", proc.stdout)

    def test_task_specs_do_not_classify_intel_morning_as_trade(self):
        import yoga_scheduler

        morning = [s for s in yoga_scheduler.TASK_SPECS.values() if s.engine == "intel" and s.method == "morning"]
        self.assertTrue(morning)
        self.assertNotEqual(morning[0].resource_group, "trade")

    def test_store_try_claim_task_is_atomic_and_rejects_double_claim(self):
        from yoga_scheduler_store import SchedulerStore

        with tempfile.TemporaryDirectory(prefix="yoga_lease_test_") as tmp:
            store = SchedulerStore(Path(tmp) / "scheduler.db")
            store.record_scheduled(
                date="20260430",
                task_key="20260430_task",
                task_id="task",
                task_name="task",
                engine="intel",
                method="news",
                schedule_time="08:55",
                scheduled_at="2026-04-30 08:55:00",
            )
            first = store.try_claim_task(
                date="20260430",
                task_key="20260430_task",
                worker_id="worker-a",
                claimed_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                lease_expires_at=(datetime.datetime.now() + datetime.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
            )
            second = store.try_claim_task(
                date="20260430",
                task_key="20260430_task",
                worker_id="worker-b",
                claimed_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                lease_expires_at=(datetime.datetime.now() + datetime.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
            )
            self.assertEqual(first, 1)
            self.assertIsNone(second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
