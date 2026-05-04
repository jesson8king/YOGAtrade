#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sidecar DAG queue executor for YOGA scheduler.

This is a controlled migration path away from the old single-process minute
scanner. It can plan and execute due DAG tasks, but it does not replace
yoga_scheduler.py unless launched explicitly.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
SHADOW_DB_PATH = BASE_PATH / "track" / "scheduler_shadow.db"
SHADOW_LOG_DIR = BASE_PATH / "logs"

from yoga_scheduler_dag import evaluate_dag, _time_to_minutes
from yoga_scheduler_store import SchedulerStore


DEFAULT_RESOURCE_LIMITS = {
    "ai": 1,
    "data": 2,
    "trade": 2,
    "maintenance": 1,
    "default": 2,
}


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _lease_expiry(seconds: int) -> str:
    return (datetime.datetime.now() + datetime.timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def _task_key(date: str, task: dict[str, Any]) -> str:
    return f"{date}_{task['task_id']}"


def _group_limits(value: str) -> dict[str, int]:
    limits = dict(DEFAULT_RESOURCE_LIMITS)
    if not value:
        return limits
    for item in value.split(","):
        if not item.strip():
            continue
        name, raw_limit = item.split("=", 1)
        limits[name.strip()] = max(1, int(raw_limit))
    return limits


def _task_ready_for_queue(task: dict[str, Any]) -> bool:
    return task["status"] == "READY"


def plan_queue(
    date: str,
    *,
    as_of: str,
    store: SchedulerStore | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    if store is None:
        store = SchedulerStore(db_path) if db_path else SchedulerStore()
    dag = evaluate_dag(date, as_of=as_of)
    due = []
    skipped = []
    for task in dag["tasks"]:
        if _time_to_minutes(task["time"]) > _time_to_minutes(as_of):
            continue
        task_key = _task_key(date, task)
        if store.is_terminal(date, task_key):
            continue
        if task["status"] == "SKIPPED":
            item = dict(task)
            item["task_key"] = task_key
            skipped.append(item)
            continue
        if not _task_ready_for_queue(task):
            continue
        item = dict(task)
        item["task_key"] = task_key
        due.append(item)
    return {
        "mode": "queue-plan",
        "date": date,
        "as_of": as_of,
        "ready": len(due),
        "skipped": len(skipped),
        "tasks": due,
        "skipped_tasks": skipped,
    }


def _record_queue_task(store: SchedulerStore, date: str, task: dict[str, Any]) -> None:
    store.record_scheduled(
        date=date,
        task_key=task["task_key"],
        task_id=task["task_id"],
        task_name=task["name"],
        engine=task["engine"],
        method=task["method"],
        schedule_time=task["time"],
        scheduled_at=_now_str(),
        metadata={
            "source": "dag-queue",
            "resource_group": task["resource_group"],
            "deps": task["deps"],
        },
    )


def _run_one_task(
    task: dict[str, Any],
    *,
    date: str,
    worker_id: str,
    lease_seconds: int,
    dry_run: bool,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    store = SchedulerStore(db_path) if db_path else SchedulerStore()
    task_key = task["task_key"]
    claimed = store.try_claim_task(
        date=date,
        task_key=task_key,
        worker_id=worker_id,
        claimed_at=_now_str(),
        lease_expires_at=_lease_expiry(lease_seconds),
    )
    if claimed is None:
        return {"task_key": task_key, "name": task["name"], "status": "not_claimed"}

    if dry_run:
        store.mark_finished(
            date=date,
            task_key=task_key,
            ok=True,
            finished_at=_now_str(),
            exit_code=0,
            error="dry_run",
        )
        return {"task_key": task_key, "name": task["name"], "status": "dry_run_success", "attempt": claimed}

    try:
        import yoga_scheduler

        ok = yoga_scheduler._run_task(task["engine"], task["method"])
        store.mark_finished(
            date=date,
            task_key=task_key,
            ok=ok,
            finished_at=_now_str(),
            exit_code=0 if ok else 1,
        )
        return {
            "task_key": task_key,
            "name": task["name"],
            "status": "success" if ok else "failed",
            "attempt": claimed,
        }
    except Exception as exc:
        store.mark_finished(
            date=date,
            task_key=task_key,
            ok=False,
            finished_at=_now_str(),
            exit_code=1,
            error=repr(exc),
        )
        return {"task_key": task_key, "name": task["name"], "status": "error", "error": repr(exc), "attempt": claimed}


def execute_once(
    date: str,
    *,
    as_of: str,
    max_workers: int,
    resource_limits: dict[str, int] | None = None,
    lease_seconds: int = 900,
    dry_run: bool = False,
    db_path: str | Path | None = None,
    _preplanned: dict[str, Any] | None = None,
) -> dict[str, Any]:
    plan = _preplanned or plan_queue(date, as_of=as_of, db_path=db_path)
    store = SchedulerStore(db_path) if db_path else SchedulerStore()
    for task in plan["skipped_tasks"]:
        _record_queue_task(store, date, task)
        store.mark_skipped(date=date, task_key=task["task_key"], reason=task["reason"], finished_at=_now_str())
    for task in plan["tasks"]:
        _record_queue_task(store, date, task)
    resource_limits = resource_limits or DEFAULT_RESOURCE_LIMITS
    semaphores = {
        group: threading.Semaphore(limit)
        for group, limit in resource_limits.items()
    }
    default_sem = threading.Semaphore(resource_limits.get("default", 1))
    worker_prefix = f"dagq-{os.getpid()}"

    def guarded(task: dict[str, Any]) -> dict[str, Any]:
        group = task.get("resource_group", "default")
        sem = semaphores.get(group, default_sem)
        with sem:
            return _run_one_task(
                task,
                date=date,
                worker_id=f"{worker_prefix}-{threading.get_ident()}",
                lease_seconds=lease_seconds,
                dry_run=dry_run,
                db_path=db_path,
            )

    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(guarded, task) for task in plan["tasks"]]
        for future in as_completed(futures):
            results.append(future.result())

    counts: dict[str, int] = {}
    for row in results:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "mode": "queue-execute-once",
        "date": date,
        "as_of": as_of,
        "dry_run": dry_run,
        "planned": plan["ready"],
        "skipped": plan["skipped"],
        "summary": counts,
        "results": sorted(results, key=lambda row: row["task_key"]),
    }


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def shadow_tick(
    *,
    now: datetime.datetime | None = None,
    window_minutes: int = 3,
    max_workers: int = 4,
    resource_limits: dict[str, int] | None = None,
    lease_seconds: int = 900,
    db_path: str | Path | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    now = now or datetime.datetime.now()
    date = now.strftime("%Y%m%d")
    as_of = now.strftime("%H:%M")
    cutoff = now.hour * 60 + now.minute
    window_start = max(0, cutoff - window_minutes)
    store_db = Path(db_path) if db_path else SHADOW_DB_PATH

    plan = plan_queue(date, as_of=as_of, db_path=store_db)
    due_tasks = [
        task for task in plan["tasks"]
        if window_start <= _time_to_minutes(task["time"]) <= cutoff
    ]
    skipped_tasks = [
        task for task in plan["skipped_tasks"]
        if window_start <= _time_to_minutes(task["time"]) <= cutoff
    ]

    if due_tasks or skipped_tasks:
        scoped_plan = dict(plan)
        scoped_plan["tasks"] = due_tasks
        scoped_plan["skipped_tasks"] = skipped_tasks
        scoped_plan["ready"] = len(due_tasks)
        scoped_plan["skipped"] = len(skipped_tasks)
        report = execute_once(
            date,
            as_of=as_of,
            max_workers=max_workers,
            resource_limits=resource_limits,
            lease_seconds=lease_seconds,
            dry_run=True,
            db_path=store_db,
            _preplanned=scoped_plan,
        )
    else:
        report = {
            "mode": "queue-shadow-tick",
            "date": date,
            "as_of": as_of,
            "dry_run": True,
            "planned": 0,
            "skipped": 0,
            "summary": {},
            "results": [],
        }

    report["shadow_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    report["window_minutes"] = window_minutes
    report["db_path"] = str(store_db)
    out = Path(log_path) if log_path else SHADOW_LOG_DIR / f"scheduler_shadow_{date}.jsonl"
    report["log_path"] = str(out)
    _append_jsonl(out, report)
    return report


def shadow_daemon(
    *,
    now: datetime.datetime | None = None,
    interval: int = 30,
    window_minutes: int = 3,
    max_workers: int = 4,
    resource_limits: dict[str, int] | None = None,
    lease_seconds: int = 900,
    db_path: str | Path | None = None,
    log_path: str | Path | None = None,
    once: bool = False,
) -> dict[str, Any] | None:
    last_report = None
    while True:
        last_report = shadow_tick(
            now=now,
            window_minutes=window_minutes,
            max_workers=max_workers,
            resource_limits=resource_limits,
            lease_seconds=lease_seconds,
            db_path=db_path,
            log_path=log_path,
        )
        print(json.dumps(last_report, ensure_ascii=False), flush=True)
        if once:
            return last_report
        now = None
        time.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="YOGA DAG queue executor")
    parser.add_argument("--date", default=datetime.datetime.now().strftime("%Y%m%d"), help="YYYYMMDD")
    parser.add_argument("--as-of", default=datetime.datetime.now().strftime("%H:%M"), help="HH:MM cutoff")
    parser.add_argument("--plan", action="store_true", help="Plan due READY tasks only")
    parser.add_argument("--execute", action="store_true", help="Execute due READY tasks once")
    parser.add_argument("--shadow-daemon", action="store_true", help="Run continuous dry-run shadow queue")
    parser.add_argument("--dry-run", action="store_true", help="Claim and finish tasks without running engines")
    parser.add_argument("--once", action="store_true", help="Run one shadow tick and exit")
    parser.add_argument("--interval", type=int, default=30, help="Shadow daemon interval seconds")
    parser.add_argument("--window-minutes", type=int, default=3, help="Due window for shadow ticks")
    parser.add_argument("--max-workers", type=int, default=4)
    parser.add_argument("--lease-seconds", type=int, default=900)
    parser.add_argument("--resource-limits", default="", help="Comma list, e.g. ai=1,data=2,trade=2")
    parser.add_argument("--db-path", default="", help="Optional scheduler ledger DB path")
    parser.add_argument("--output", default="", help="Optional JSON report path")
    args = parser.parse_args()

    modes = [args.plan, args.execute, args.shadow_daemon]
    if sum(1 for mode in modes if mode) != 1:
        parser.error("use exactly one of --plan, --execute or --shadow-daemon")

    if args.shadow_daemon:
        if not args.dry_run:
            parser.error("--shadow-daemon requires --dry-run")
        shadow_now = None
        if args.once:
            shadow_now = datetime.datetime.strptime(f"{args.date} {args.as_of}", "%Y%m%d %H:%M")
        report = shadow_daemon(
            now=shadow_now,
            interval=args.interval,
            window_minutes=args.window_minutes,
            max_workers=args.max_workers,
            resource_limits=_group_limits(args.resource_limits),
            lease_seconds=args.lease_seconds,
            db_path=args.db_path or SHADOW_DB_PATH,
            log_path=args.output or None,
            once=args.once,
        )
        return 0 if report is not None else 1

    if args.plan:
        report = plan_queue(args.date, as_of=args.as_of, db_path=args.db_path or None)
    else:
        report = execute_once(
            args.date,
            as_of=args.as_of,
            max_workers=args.max_workers,
            resource_limits=_group_limits(args.resource_limits),
            lease_seconds=args.lease_seconds,
            dry_run=args.dry_run,
            db_path=args.db_path or None,
        )

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
