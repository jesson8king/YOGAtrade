#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Track schema guard: validate critical JSON contracts.
"""

from __future__ import annotations

import datetime
import json
import os
from typing import Any, Dict, List

BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, "track")


def _load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _has_keys(obj: Dict[str, Any], keys: List[str]) -> List[str]:
    return [k for k in keys if k not in obj]


def _today() -> str:
    return datetime.datetime.now().strftime("%Y%m%d")


def _count_path(obj: Any, path: List[str]) -> int:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return 0
        cur = cur.get(key)
    if isinstance(cur, list):
        return len(cur)
    return 0


def validate() -> Dict[str, Any]:
    checks = []
    errors = []
    warns = []

    required_files = [
        ("yoga_state.json", ["date", "top10"]),
        ("market_regime.json", ["date"]),
        ("positions.json", ["positions", "watch_list"]),
        ("sector_filter.json", ["avoid_sectors", "watch_sectors"]),
    ]
    for fname, keys in required_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            errors.append(f"{fname} missing")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})
            continue
        try:
            obj = _load(p)
            if not isinstance(obj, dict):
                errors.append(f"{fname} not dict")
                checks.append({"file": fname, "ok": False, "missing_keys": keys})
                continue
            miss = _has_keys(obj, keys)
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing keys: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss})
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    # dated artifacts
    today = _today()
    dated_files = [
        (f"emotion_phase_{today}.json", ["emotion_phase", "stats"]),
        (f"pipeline_report_{today}.json", ["summary", "top_picks"]),
    ]
    for fname, keys in dated_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            warns.append(f"{fname} not generated yet")
            checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
            continue
        try:
            obj = _load(p)
            miss = _has_keys(obj, keys) if isinstance(obj, dict) else keys
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing keys: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss})
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    # Runtime replay contracts: catch broken cross-module handoffs, not just JSON shape.
    runtime_files = [
        (f"pick_{today}.json", ["date", "decision"], [["decision", "picks"]], "warn"),
        (f"signals_{today}.json", ["date", "signals"], [["signals"]], "warn"),
        (f"auction_judge_{today}.json", ["date", "brain_date", "results"], [["results"]], "warn"),
        (f"confluence_{today}.json", ["date", "candidates", "rivers"], [["candidates"]], "warn"),
        (f"brain_evening_{today}.json", ["date", "decision"], [["decision", "picks"]], "warn"),
    ]
    for fname, keys, non_empty_paths, severity in runtime_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            msg = f"{fname} not generated yet"
            (errors if severity == "error" else warns).append(msg)
            checks.append({"file": fname, "ok": severity != "error", "missing_keys": keys, "warn_only": severity != "error"})
            continue
        try:
            obj = _load(p)
            if not isinstance(obj, dict):
                errors.append(f"{fname} not dict")
                checks.append({"file": fname, "ok": False, "missing_keys": keys})
                continue
            miss = _has_keys(obj, keys)
            if obj.get("date") not in (None, today):
                miss.append("date_mismatch")
            empty_paths = [".".join(path) for path in non_empty_paths if _count_path(obj, path) == 0]
            if empty_paths:
                warns.append(f"{fname} empty runtime lists: {','.join(empty_paths)}")
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing/mismatch: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss, "empty_paths": empty_paths})
            if fname.startswith("auction_judge_") and obj.get("brain_date") != today:
                warns.append(f"{fname} brain_date={obj.get('brain_date')} != today={today}")
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    result = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warns,
        "checks": checks,
    }
    out = os.path.join(TRACK_PATH, "schema_guard_latest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return result


def main():
    res = validate()
    if res["ok"]:
        print(f"[SCHEMA_GUARD] OK warnings={len(res['warnings'])}")
    else:
        print(f"[SCHEMA_GUARD] FAIL errors={len(res['errors'])}")
        for e in res["errors"][:10]:
            print(" -", e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
