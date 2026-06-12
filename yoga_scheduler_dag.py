#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sidecar DAG evaluator for YOGA scheduler.

This module does not replace yoga_scheduler.py and does not execute tasks in
dry-run mode. It evaluates task readiness from local TaskSpec definitions,
artifact freshness, trading-day rules and dependency state.
"""

from __future__ import annotations

import argparse
from collections import Counter
import datetime
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))

TASK_NAME_ALIASES = {
    "Opus终审": "晚场终审",
}


def _load_scheduler_context():
    import yoga_scheduler as scheduler

    return scheduler


def _time_to_minutes(value: str) -> int:
    hh, mm = value.split(":", 1)
    return int(hh) * 60 + int(mm)


def _date_from_yyyymmdd(value: str) -> datetime.date:
    return datetime.datetime.strptime(value, "%Y%m%d").date()


def _canonical_task_name(name: str) -> str:
    stripped = name.strip()
    return TASK_NAME_ALIASES.get(stripped, stripped)


def _artifact_status(path_template: str, date: str) -> dict[str, Any]:
    rel = path_template.format(date=date)
    path = BASE_PATH / rel
    exists = path.exists()
    size = path.stat().st_size if exists else 0
    fresh = False
    if exists and size > 0:
        try:
            fresh = datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d") == date
        except Exception:
            fresh = False
    return {
        "path": rel,
        "exists": exists,
        "size": size,
        "fresh": fresh,
    }


def _task_artifacts_for_method(scheduler, method: str) -> List[str]:
    produced = {
        "pipeline": ["track/pipeline_report_{date}.json"],
        "brain-eve": ["track/brain_evening_{date}.json"],
        "confluence": ["track/confluence_{date}.json"],
        "schema-guard": ["logs/schema_guard_{date}.json"],
        "data": [
            "daily_cache/{date}/daily.csv",
            "daily_cache/{date}/daily_basic.csv",
            "daily_cache/{date}/moneyflow.csv",
            "daily_cache/{date}/stk_limit.csv",
        ],
        "scan": ["track/auction_veto_{date}.json"],
        "kpl-auction-judge": ["track/auction_judge_{date}.json"],
        "narrative": ["track/narrative_{date}.json"],
        "signal-track": ["track/signal_tracking_{date}.json"],
    }
    artifacts = list(produced.get(method, []))
    if method.startswith("yoga_data_port_adapters_tushare_rt.py "):
        artifacts.append("track/tushare_minute_price_volume_port_{date}.json")
    if method.startswith("yoga_data_port_observer.py "):
        artifacts.append("track/daily_market_data_port_summary_{date}.json")
    if method.startswith("jaeger_intraday_radar.py "):
        artifacts.append("track/intraday_alert_{date}.json")
    if method.startswith("kaipanla_collector.py sector_auction"):
        artifacts.append("track/kaipanla/sector_auction_{date}.json")
    if method.startswith("yoga_data_harbor_daily_review.py "):
        artifacts.extend(
            [
                "output/data_harbor_daily_review_{date}.md",
                "track/data_harbor_daily_review_{date}.json",
            ]
        )
    if method.startswith("yoga_data_harbor_midday_review.py "):
        artifacts.extend(
            [
                "output/data_harbor_midday_review_{date}.md",
                "track/data_harbor_midday_review_{date}.json",
            ]
        )
    if method.startswith("yoga_data_harbor_midday_55_analysis.py "):
        artifacts.extend(
            [
                "output/data_harbor_midday_55_analysis_{date}.md",
                "track/data_harbor_midday_55_analysis_{date}.json",
            ]
        )
    if method.startswith("yoga_kpl_interface_deep_review.py build "):
        artifacts.extend(
            [
                "output/kpl_interface_deep_review_{date}.md",
                "track/kpl_interface_deep_review_{date}.json",
            ]
        )
    if method.startswith("yoga_kpl_interface_deep_review.py probe "):
        if "--window morning_open" in method:
            artifacts.append("track/kpl_interface_full_probe_{date}_morning_open.json")
        if "--window afternoon_open" in method:
            artifacts.append("track/kpl_interface_full_probe_{date}_afternoon_open.json")
        if "--window post_close" in method:
            artifacts.append("track/kpl_interface_full_probe_{date}_post_close.json")
    if method.startswith("yoga_data_harbor_55_analysis.py "):
        artifacts.extend(
            [
                "output/data_harbor_55_analysis_{date}.md",
                "track/data_harbor_55_analysis_{date}.json",
            ]
        )
    if method.startswith("yoga_data_harbor_ai_accuracy_report.py "):
        artifacts.extend(
            [
                "output/data_harbor_ai_accuracy_report_latest.md",
                "track/data_harbor_ai_accuracy_report_latest.json",
            ]
        )
    if method.startswith("yoga_intraday_guidance_recorder.py close-supplement"):
        artifacts.append("track/intraday_guidance/guidance_{date}.jsonl")
    if method.startswith("yoga_intraday_guidance_truth_resolver.py build"):
        artifacts.append("track/intraday_guidance_truth/intraday_guidance_truth_{date}.json")
    deduped = []
    for item in artifacts:
        if item not in deduped:
            deduped.append(item)
    return deduped


def _is_task_satisfied(scheduler, method: str, date: str) -> tuple[bool, list[dict[str, Any]]]:
    artifacts = [_artifact_status(p, date) for p in _task_artifacts_for_method(scheduler, method)]
    if not artifacts:
        return False, artifacts
    return all(a["fresh"] for a in artifacts), artifacts


def _skip_reason(scheduler, *, date: str, sched_time: str, method: str) -> str:
    is_trading = scheduler._is_trading_day(date)
    if is_trading:
        return ""
    if "09:15" <= sched_time <= "15:15":
        return "non_trading_intraday"
    if "15:16" <= sched_time <= "20:30" and method in scheduler.NEEDS_MARKET_DATA:
        return "non_trading_no_market_data"
    if "08:13" <= sched_time <= "08:16" and method in scheduler.NEEDS_MARKET_DATA:
        return "non_trading_premarket"
    return ""


def evaluate_dag(date: str, *, as_of: str = "23:59") -> dict[str, Any]:
    scheduler = _load_scheduler_context()
    as_of_minutes = _time_to_minutes(as_of)
    satisfied_methods: Set[str] = set()
    results: list[dict[str, Any]] = []

    for spec in sorted(scheduler.TASK_SPECS.values(), key=lambda s: (_time_to_minutes(s.schedule_time), s.task_id)):
        if _time_to_minutes(spec.schedule_time) > as_of_minutes:
            status = "FUTURE"
            reason = f"scheduled_after_as_of:{spec.schedule_time}>{as_of}"
            artifacts: list[dict[str, Any]] = []
        else:
            skip = _skip_reason(scheduler, date=date, sched_time=spec.schedule_time, method=spec.method)
            satisfied, artifacts = _is_task_satisfied(scheduler, spec.method, date)
            if skip:
                status = "SKIPPED"
                reason = skip
            elif satisfied:
                status = "SATISFIED"
                reason = "fresh_artifacts_present"
                satisfied_methods.add(spec.method)
            else:
                missing_deps = [dep for dep in spec.deps if dep not in satisfied_methods]
                if missing_deps:
                    status = "BLOCKED"
                    reason = "missing_deps:" + ",".join(missing_deps)
                else:
                    status = "READY"
                    reason = "deps_satisfied_no_fresh_artifact"

        results.append({
            "task_id": spec.task_id,
            "time": spec.schedule_time,
            "name": spec.name,
            "engine": spec.engine,
            "method": spec.method,
            "status": status,
            "reason": reason,
            "deps": spec.deps,
            "resource_group": spec.resource_group,
            "artifacts": artifacts,
        })
        if status in {"READY", "SATISFIED"}:
            # Dry-run assumes READY tasks could complete in order, allowing downstream checks.
            satisfied_methods.add(spec.method)

    counts: Dict[str, int] = {}
    for row in results:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "mode": "dry-run",
        "date": date,
        "as_of": as_of,
        "base_path": str(BASE_PATH),
        "trading_day": scheduler._is_trading_day(date),
        "summary": counts,
        "tasks": results,
    }


def _write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_shadow_once(output: Path, *, now: datetime.datetime = None, window_minutes: int = 3) -> dict[str, Any]:
    now = now or datetime.datetime.now()
    date = now.strftime("%Y%m%d")
    as_of = now.strftime("%H:%M")
    report = evaluate_dag(date, as_of=as_of)
    current_minute = now.hour * 60 + now.minute
    rows = []
    for task in report["tasks"]:
        task_minute = _time_to_minutes(task["time"])
        if 0 <= current_minute - task_minute <= window_minutes:
            row = {
                "shadow_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "date": date,
                "as_of": as_of,
                "would_run": task["status"] in {"READY", "SATISFIED"},
                **task,
            }
            rows.append(row)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"date": date, "as_of": as_of, "written": len(rows), "output": str(output)}


def parse_scheduler_log(log_path: Path, date: str) -> dict[str, list[dict[str, Any]]]:
    """Extract old scheduler trigger/skip facts for one YYYYMMDD date."""
    iso_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    dated_line = re.compile(rf"\[{re.escape(iso_date)} (?P<logged_time>\d\d:\d\d):\d\d\]")
    trigger = re.compile(r"🔔 触发: \[(?P<scheduled_time>\d\d:\d\d)\]\s*(?P<name>.+?)\s*$")
    skipped = re.compile(r"⏭ 非交易日跳过(?:\([^)]+\))?:\s*(?P<name>.+?)\s*$")
    timeout = re.compile(r"任务超时\((?P<timeout>\d+)s\).*?:\s*(?P<target>.+?)\s*$")

    events: dict[str, list[dict[str, Any]]] = {"runs": [], "skips": [], "timeouts": []}
    if not log_path.exists():
        return events

    with log_path.open("r", encoding="utf-8", errors="replace") as f:
        for line_no, line in enumerate(f, 1):
            date_match = dated_line.search(line)
            if not date_match:
                continue
            run_match = trigger.search(line)
            if run_match:
                name = run_match.group("name").strip()
                events["runs"].append({
                    "line": line_no,
                    "logged_time": date_match.group("logged_time"),
                    "time": run_match.group("scheduled_time"),
                    "name": name,
                    "canonical_name": _canonical_task_name(name),
                })
                continue
            skip_match = skipped.search(line)
            if skip_match:
                name = skip_match.group("name").strip()
                events["skips"].append({
                    "line": line_no,
                    "logged_time": date_match.group("logged_time"),
                    "time": date_match.group("logged_time"),
                    "name": name,
                    "canonical_name": _canonical_task_name(name),
                })
                continue
            timeout_match = timeout.search(line)
            if timeout_match:
                events["timeouts"].append({
                    "line": line_no,
                    "logged_time": date_match.group("logged_time"),
                    "timeout_seconds": int(timeout_match.group("timeout")),
                    "target": timeout_match.group("target").strip(),
                })
    return events


def _task_key(row: dict[str, Any]) -> str:
    return f"{row['time']}|{_canonical_task_name(str(row['name']))}"


def _diff_rows(rows: list[dict[str, Any]], diff: Counter) -> list[dict[str, Any]]:
    out = []
    remaining = Counter(diff)
    for row in rows:
        key = _task_key(row)
        if remaining[key] <= 0:
            continue
        item = dict(row)
        item["key"] = key
        out.append(item)
        remaining[key] -= 1
    return out


def _infer_skip_schedule_times(
    actual_skips: list[dict[str, Any]],
    expected_skips: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    expected_by_name: dict[str, list[dict[str, Any]]] = {}
    for row in expected_skips:
        expected_by_name.setdefault(_canonical_task_name(str(row["name"])), []).append(row)

    used: set[str] = set()
    inferred = []
    for event in actual_skips:
        event = dict(event)
        name = event["canonical_name"]
        candidates = [row for row in expected_by_name.get(name, []) if _task_key(row) not in used]
        exact = [row for row in candidates if row["time"] == event["logged_time"]]
        if exact:
            chosen = exact[0]
        elif candidates:
            logged_minutes = _time_to_minutes(event["logged_time"])
            chosen = min(candidates, key=lambda row: abs(_time_to_minutes(row["time"]) - logged_minutes))
            if abs(_time_to_minutes(chosen["time"]) - logged_minutes) > 5:
                chosen = None
        else:
            chosen = None

        if chosen:
            event["time"] = chosen["time"]
            event["matched_schedule_time"] = chosen["time"]
            used.add(_task_key(chosen))
        inferred.append(event)
    return inferred


def _event_minute(row: dict[str, Any]) -> int:
    return _time_to_minutes(str(row.get("logged_time") or row.get("time")))


def _explain_missing_runs(
    missing_runs: list[dict[str, Any]],
    actual: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    timeline = []
    for kind in ("runs", "skips", "timeouts"):
        for row in actual.get(kind, []):
            item = dict(row)
            item["event_type"] = kind[:-1] if kind.endswith("s") else kind
            timeline.append(item)
    timeline.sort(key=lambda row: (_event_minute(row), int(row.get("line", 0))))

    explanations = []
    for missing in missing_runs:
        scheduled_minute = _time_to_minutes(missing["time"])
        before = [row for row in timeline if _event_minute(row) <= scheduled_minute]
        after = [row for row in timeline if _event_minute(row) > scheduled_minute]
        previous = before[-1] if before else None
        next_event = after[0] if after else None
        nearby_timeouts = [
            row for row in actual.get("timeouts", [])
            if 0 <= _event_minute(row) - scheduled_minute <= 15
        ]
        item = {
            "missing_task": {
                "time": missing["time"],
                "name": missing["name"],
                "method": missing.get("method"),
                "key": missing.get("key") or _task_key(missing),
            },
            "likely_cause": "unknown",
            "previous_event": previous,
            "next_event": next_event,
            "nearby_timeouts": nearby_timeouts,
        }
        if previous and next_event:
            delay_after_missing = _event_minute(next_event) - scheduled_minute
            if previous.get("event_type") == "run" and delay_after_missing > 3:
                item["likely_cause"] = "serial_scheduler_blocked_past_catchup_window"
                item["delay_after_missing_minutes"] = delay_after_missing
        if nearby_timeouts:
            item["likely_cause"] = "serial_scheduler_blocked_by_timeout"
        explanations.append(item)
    return explanations


def compare_shadow(
    date: str,
    *,
    dag_report_path: Path | None = None,
    scheduler_log_path: Path | None = None,
    as_of: str = "23:59",
) -> dict[str, Any]:
    if dag_report_path and dag_report_path.exists():
        report = json.loads(dag_report_path.read_text(encoding="utf-8"))
        dag_source = str(dag_report_path)
    else:
        report = evaluate_dag(date, as_of=as_of)
        dag_source = "generated"

    scheduler_log_path = scheduler_log_path or (BASE_PATH / "logs" / "scheduler.log")
    actual = parse_scheduler_log(scheduler_log_path, date)

    tasks = [t for t in report["tasks"] if _time_to_minutes(t["time"]) <= _time_to_minutes(as_of)]
    expected_runs = [t for t in tasks if t["status"] in {"READY", "SATISFIED"}]
    expected_skips = [t for t in tasks if t["status"] == "SKIPPED"]
    actual_runs = actual["runs"]
    actual_skips = _infer_skip_schedule_times(actual["skips"], expected_skips)

    expected_run_counter = Counter(_task_key(row) for row in expected_runs)
    actual_run_counter = Counter(_task_key(row) for row in actual_runs)
    expected_skip_counter = Counter(_task_key(row) for row in expected_skips)
    actual_skip_counter = Counter(_task_key(row) for row in actual_skips)

    missing_run_counter = expected_run_counter - actual_run_counter
    unexpected_run_counter = actual_run_counter - expected_run_counter
    missing_skip_counter = expected_skip_counter - actual_skip_counter
    unexpected_skip_counter = actual_skip_counter - expected_skip_counter

    missing_runs = _diff_rows(expected_runs, missing_run_counter)
    unexpected_runs = _diff_rows(actual_runs, unexpected_run_counter)
    missing_skips = _diff_rows(expected_skips, missing_skip_counter)
    unexpected_skips = _diff_rows(actual_skips, unexpected_skip_counter)
    drift_explanations = _explain_missing_runs(missing_runs, actual)

    ok = not any([missing_runs, unexpected_runs, missing_skips, unexpected_skips])
    return {
        "mode": "compare-shadow",
        "date": date,
        "as_of": as_of,
        "dag_source": dag_source,
        "scheduler_log": str(scheduler_log_path),
        "summary": {
            "ok": ok,
            "expected_runs": sum(expected_run_counter.values()),
            "actual_runs": sum(actual_run_counter.values()),
            "missing_runs": len(missing_runs),
            "unexpected_runs": len(unexpected_runs),
            "expected_skips": sum(expected_skip_counter.values()),
            "actual_skips": sum(actual_skip_counter.values()),
            "missing_skips": len(missing_skips),
            "unexpected_skips": len(unexpected_skips),
        },
        "missing_runs": missing_runs,
        "unexpected_runs": unexpected_runs,
        "missing_skips": missing_skips,
        "unexpected_skips": unexpected_skips,
        "drift_explanations": drift_explanations,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="YOGA DAG sidecar evaluator")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate DAG without executing tasks")
    parser.add_argument("--shadow", action="store_true", help="Append due-task decisions without executing tasks")
    parser.add_argument("--compare-shadow", action="store_true", help="Compare DAG expectation with old scheduler log")
    parser.add_argument("--date", default=datetime.datetime.now().strftime("%Y%m%d"), help="YYYYMMDD")
    parser.add_argument("--as-of", default="23:59", help="HH:MM cutoff for dry-run")
    parser.add_argument("--output", default="", help="Optional JSON output path")
    parser.add_argument("--jsonl", default="", help="Optional task-level JSONL output path")
    parser.add_argument("--dag-report", default="", help="Optional dry-run JSON report to compare")
    parser.add_argument("--scheduler-log", default="", help="Optional scheduler.log path to compare")
    parser.add_argument("--once", action="store_true", help="Run shadow once and exit")
    parser.add_argument("--interval", type=int, default=30, help="Shadow loop interval seconds")
    args = parser.parse_args()

    if args.shadow:
        output = Path(args.output or (BASE_PATH / "track" / f"scheduler_shadow_{datetime.datetime.now().strftime('%Y%m%d')}.jsonl"))
        if args.once:
            result = run_shadow_once(output)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        while True:
            result = run_shadow_once(output)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            time.sleep(args.interval)

    if args.compare_shadow:
        report = compare_shadow(
            args.date,
            dag_report_path=Path(args.dag_report) if args.dag_report else None,
            scheduler_log_path=Path(args.scheduler_log) if args.scheduler_log else None,
            as_of=args.as_of,
        )
        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            out = Path(args.output)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0

    if not args.dry_run:
        parser.error("use --dry-run, --shadow or --compare-shadow")

    report = evaluate_dag(args.date, as_of=args.as_of)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    if args.jsonl:
        _write_jsonl(Path(args.jsonl), report["tasks"])
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
