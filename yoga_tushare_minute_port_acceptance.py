#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
One-day acceptance check for the read-only Tushare minute price/volume port.

This validates scheduler success and artifact semantics after a live trading
day. It does not call Tushare and does not change production behavior.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
METHOD_PREFIX = "yoga_data_port_adapters_tushare_rt.py "


class AcceptanceResult(TypedDict):
    ok: bool
    date: str
    scheduler_success_count: int
    scheduler_required_success_count: int
    jsonl_row_count: int
    jsonl_required_row_count: int
    report_json: str
    audit_jsonl: str
    errors: list[str]
    summary: dict[str, Any]


def today_compact() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate one-day Tushare minute port audit acceptance.")
    parser.add_argument("--date", default=today_compact(), help="Trading date in YYYYMMDD format.")
    parser.add_argument("--required-success", type=int, default=3)
    parser.add_argument("--required-jsonl-rows", type=int, default=3)
    return parser.parse_args(argv)


def scheduler_success_count(report_date: str) -> int:
    db_path = TRACK_PATH / "scheduler.db"
    if not db_path.exists():
        return 0
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM task_runs
            WHERE date=? AND status='SUCCESS' AND method LIKE ?
            """,
            (report_date, METHOD_PREFIX + "%"),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else 0


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"missing acceptance artifact: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"acceptance artifact must be a JSON object: {path}")
    return payload


def jsonl_row_count(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def build_result(report_date: str, required_success: int, required_jsonl_rows: int) -> AcceptanceResult:
    report_path = TRACK_PATH / f"tushare_minute_price_volume_port_{report_date}.json"
    audit_path = TRACK_PATH / f"tushare_minute_price_volume_port_{report_date}.jsonl"
    errors: list[str] = []
    success_count = scheduler_success_count(report_date)
    row_count = jsonl_row_count(audit_path)
    summary: dict[str, Any] = {}

    if success_count < required_success:
        errors.append(f"scheduler_success_count<{required_success}: {success_count}")
    if row_count < required_jsonl_rows:
        errors.append(f"jsonl_row_count<{required_jsonl_rows}: {row_count}")

    try:
        report = load_json(report_path)
        rt_min = report.get("rt_min_summary", {})
        rt_min_daily = report.get("rt_min_daily_summary", {})
        summary = dict(report.get("summary", {})) if isinstance(report.get("summary", {}), dict) else {}
        if not bool(rt_min.get("ok", False)):
            errors.append("rt_min_summary.ok is false")
        if int(rt_min.get("rows", 0)) <= 0:
            errors.append("rt_min_summary.rows is empty")
        if not bool(rt_min_daily.get("ok", False)):
            errors.append("rt_min_daily_summary.ok is false")
        if int(rt_min_daily.get("rows", 0)) <= 0:
            errors.append("rt_min_daily_summary.rows is empty")
        if not bool(summary.get("read_only_port_ready", False)):
            errors.append("summary.read_only_port_ready is false")
        if str(summary.get("freshness_class", "")) in {"empty", "stale"}:
            errors.append(f"freshness_class is not acceptable: {summary.get('freshness_class', '')}")
    except Exception as exc:
        errors.append(f"failed_to_read_report: {type(exc).__name__}: {exc}")

    return {
        "ok": not errors,
        "date": report_date,
        "scheduler_success_count": success_count,
        "scheduler_required_success_count": required_success,
        "jsonl_row_count": row_count,
        "jsonl_required_row_count": required_jsonl_rows,
        "report_json": str(report_path),
        "audit_jsonl": str(audit_path),
        "errors": errors,
        "summary": summary,
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    result = build_result(str(args.date), int(args.required_success), int(args.required_jsonl_rows))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
