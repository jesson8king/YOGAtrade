#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YOGA runtime replay audit.

This is not a PnL backtest. It replays a trade date from local artifacts and
checks whether scheduled modules could hand off data to the next module.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
DAILY_CACHE = BASE_PATH / "daily_cache"


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _count_path(obj: Any, path: list[str]) -> int:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return 0
        cur = cur.get(key)
    if isinstance(cur, list):
        return len(cur)
    if isinstance(cur, dict):
        return len(cur)
    return 0


def _check_json(date: str, rel: str, required: list[str], non_empty: list[list[str]]) -> dict[str, Any]:
    path = BASE_PATH / rel.format(date=date)
    check = {
        "name": rel.format(date=date),
        "path": str(path),
        "exists": path.exists(),
        "ok": False,
        "errors": [],
        "counts": {},
    }
    if not path.exists():
        check["errors"].append("missing")
        return check
    if path.stat().st_size == 0:
        check["errors"].append("empty_file")
        return check
    try:
        obj = _load_json(path)
    except Exception as e:
        check["errors"].append(f"unreadable:{e}")
        return check
    if not isinstance(obj, dict):
        check["errors"].append("not_dict")
        return check
    for key in required:
        if key not in obj:
            check["errors"].append(f"missing_key:{key}")
    if obj.get("date") not in (None, date):
        check["errors"].append(f"date_mismatch:{obj.get('date')}")
    for path_keys in non_empty:
        label = ".".join(path_keys)
        count = _count_path(obj, path_keys)
        check["counts"][label] = count
        strict_confluence_candidates = (
            rel.startswith("track/confluence_")
            and path_keys == ["candidates"]
            and obj.get("selection_mode") == "strict_multi_river_no_fallback"
        )
        if strict_confluence_candidates:
            continue
        if count <= 0:
            check["errors"].append(f"empty:{label}")
    check["ok"] = not check["errors"]
    return check


def _check_daily_cache(date: str) -> dict[str, Any]:
    required = ["daily.csv", "daily_basic.csv", "moneyflow.csv", "stk_limit.csv"]
    cache_dir = DAILY_CACHE / date
    files = []
    errors = []
    for name in required:
        path = cache_dir / name
        exists = path.exists()
        size = path.stat().st_size if exists else 0
        files.append({"name": name, "exists": exists, "size": size})
        if not exists:
            errors.append(f"missing:{name}")
        elif size <= 32:
            errors.append(f"empty:{name}")
    return {"name": f"daily_cache/{date}", "ok": not errors, "files": files, "errors": errors}


def _scan_missing_script_calls() -> dict[str, Any]:
    missing = [
        "jaeger_0_preparer.py",
        "jaeger_confluence.py",
        "jaeger_sector.py",
        "jaeger_swan_watch.py",
        "jaeger_backtest.py",
        "jaeger_pick_result.py",
        "jaeger_holder_monitor.py",
        "yoga_kpl_archive.py",
    ]
    files = ["yoga_engine_intel.py", "yoga_engine_select.py", "yoga_engine_trade.py", "yoga_scheduler.py"]
    hits = []
    call_re = re.compile(r"(_run|run_python_script|os\.system|subprocess\.(run|Popen))")
    for rel in files:
        path = BASE_PATH / rel
        if not path.exists():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for script in missing:
                if script in line and call_re.search(line):
                    hits.append({"file": rel, "line": lineno, "script": script, "text": line.strip()})
    return {"name": "missing_script_call_sites", "ok": not hits, "hits": hits}


def _scan_logs(date: str) -> dict[str, Any]:
    patterns = [
        "can't open file",
        "No such file or directory",
        "ModuleNotFoundError",
        "address already in use",
    ]
    sources = [LOG_PATH / "scheduler_err.log", LOG_PATH / "scheduler.log", LOG_PATH / f"yoga_{date}.log"]
    hits = []
    for path in sources:
        if not path.exists():
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if date not in line and path.name not in {f"yoga_{date}.log"}:
                continue
            for pattern in patterns:
                if pattern in line:
                    hits.append({"file": path.name, "line": lineno, "pattern": pattern, "text": line[-500:]})
    return {"name": "runtime_log_breakpoints", "ok": not hits, "hits": hits[:100], "hit_count": len(hits)}


def run_audit(date: str) -> dict[str, Any]:
    checks = [
        _check_daily_cache(date),
        _check_json(date, "track/pipeline_report_{date}.json", ["date", "top_picks"], [["top_picks"]]),
        _check_json(date, "track/pick_{date}.json", ["date", "decision"], [["decision", "picks"]]),
        _check_json(date, "track/signals_{date}.json", ["date", "signals"], [["signals"]]),
        _check_json(date, "track/auction_judge_{date}.json", ["date", "brain_date", "results"], [["results"]]),
        _check_json(date, "track/confluence_{date}.json", ["date", "rivers", "candidates"], [["candidates"]]),
        _check_json(date, "track/brain_evening_{date}.json", ["date", "decision"], [["decision", "picks"]]),
        _scan_missing_script_calls(),
        _scan_logs(date),
    ]
    errors = [c for c in checks if not c.get("ok")]
    return {
        "audit_type": "runtime_replay",
        "date": date,
        "base_path": str(BASE_PATH),
        "ok": not errors,
        "summary": {"checks": len(checks), "failed": len(errors)},
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="YOGA runtime replay audit")
    parser.add_argument("--date", default="20260430", help="Replay date YYYYMMDD")
    parser.add_argument("--output", default="", help="Optional JSON report output path")
    args = parser.parse_args()

    report = run_audit(args.date)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
