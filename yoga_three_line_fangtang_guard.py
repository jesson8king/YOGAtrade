#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fangtang guard for promoted three-line AI adjudication records."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"

sys.path.insert(0, str(BASE_PATH))

from yoga_push_budget import push_budget
from yoga_runtime import write_task_status
from yoga_three_line_contracts import SCHEMA_FANGTANG_GUARD_VERSION
from yoga_three_line_contracts import VERDICT_NAMESPACE
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import now_iso
from yoga_three_line_contracts import read_json
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


COOLDOWN_SEC = 1800
DAILY_PUSH_LIMIT = 3


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run three-line Fangtang guard.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--date", default="")
    parser.add_argument("--trigger-time", default="09:35")
    parser.add_argument("--adjudication", default="")
    parser.add_argument("--allow-push", action="store_true")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def load_adjudication(path_value: str, trade_date: str, trigger_time: str) -> dict[str, Any]:
    if path_value:
        return read_json(Path(path_value))
    trigger_key = trigger_time.replace(":", "")
    dated = read_json(TRACK_PATH / f"three_line_ai_adjudication_{trade_date}_{trigger_key}.json")
    if dated:
        return dated
    return read_json(TRACK_PATH / "three_line_ai_adjudication_latest.json")


def promotion_gate() -> dict[str, Any]:
    path = TRACK_PATH / "three_line_promotion_gate_latest.json"
    payload = read_json(path)
    if not payload:
        return {
            "promotion_gate_ready": False,
            "fangtang_production_enabled": False,
            "source": str(path),
            "reason": "missing_promotion_gate_artifact",
        }
    return {
        "promotion_gate_ready": bool(payload.get("promotion_gate_ready")),
        "fangtang_production_enabled": bool(payload.get("fangtang_production_enabled")),
        "source": str(path),
        "summary": payload.get("summary", {}),
    }


def read_state(trade_date: str) -> dict[str, Any]:
    return read_json(TRACK_PATH / f"three_line_fangtang_guard_state_{trade_date}.json")


def write_state(trade_date: str, state: dict[str, Any]) -> None:
    write_json(TRACK_PATH / f"three_line_fangtang_guard_state_{trade_date}.json", state)


def cooldown_allowed(record: dict[str, Any], state: dict[str, Any], generated_at: dt.datetime) -> bool:
    code = str(record.get("code", ""))
    last_pushes = state.get("last_pushes", {})
    if not isinstance(last_pushes, dict):
        return True
    last_ts = str(last_pushes.get(code, ""))
    if not last_ts:
        return True
    try:
        last_dt = dt.datetime.fromisoformat(last_ts)
    except ValueError:
        return True
    return (generated_at - last_dt).total_seconds() >= COOLDOWN_SEC


def push_body(record: dict[str, Any]) -> str:
    adjudication = record.get("adjudication") if isinstance(record.get("adjudication"), dict) else {}
    hard_filter = record.get("hard_filter") if isinstance(record.get("hard_filter"), dict) else {}
    reasons = adjudication.get("reasons", [])
    lines = [
        "三主线AI裁决：高优先级人工观察",
        "人工拍板提醒，不自动下单。",
        f"标的：{record.get('name')} {record.get('ts_code')}",
        f"裁决：{adjudication.get('adjudication_verdict')}",
        f"历史相似命中率：{adjudication.get('historical_analog_hit_rate')}",
        f"硬规则状态：{hard_filter.get('state')}",
        "理由：",
    ]
    if isinstance(reasons, list):
        for reason in reasons[:3]:
            lines.append(f"- {reason}")
    lines.extend(
        [
            "失效条件：以产物 invalidation_conditions 为准。",
            "边界：manual_decision_only=true；不连接自动交易。",
        ]
    )
    return "\n".join(lines)


def push_records(payload: dict[str, Any], allow_push: bool) -> dict[str, Any]:
    trade_date = str(payload.get("trade_date") or today_key())
    records = payload.get("records", [])
    if not isinstance(records, list):
        records = []
    gate = promotion_gate()
    state = read_state(trade_date)
    generated_at = dt.datetime.now()
    daily_count = int(state.get("daily_push_count", 0) or 0)
    pushed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        adjudication = record.get("adjudication") if isinstance(record.get("adjudication"), dict) else {}
        code = str(record.get("code", ""))
        if adjudication.get("adjudication_verdict") != "HIGH_PRIORITY":
            skipped.append({"code": code, "reason": "not_high_priority"})
            continue
        if not bool(adjudication.get("fangtang_push_allowed")):
            skipped.append({"code": code, "reason": "adjudication_push_not_allowed"})
            continue
        if not (bool(gate.get("promotion_gate_ready")) and bool(gate.get("fangtang_production_enabled"))):
            skipped.append({"code": code, "reason": "promotion_gate_not_ready"})
            continue
        if not allow_push:
            skipped.append({"code": code, "reason": "cli_allow_push_false"})
            continue
        if daily_count >= DAILY_PUSH_LIMIT:
            skipped.append({"code": code, "reason": "daily_push_limit_reached"})
            continue
        if not cooldown_allowed(record, state, generated_at):
            skipped.append({"code": code, "reason": "cooldown_active"})
            continue
        ok = push_budget.push("HIGH", f"三主线AI裁决 {record.get('name')}", push_body(record), module="ThreeLineAI")
        pushed.append({"code": code, "name": record.get("name"), "push_ok": ok})
        if ok:
            daily_count += 1
            last_pushes = state.get("last_pushes", {})
            if not isinstance(last_pushes, dict):
                last_pushes = {}
            last_pushes[code] = generated_at.isoformat(timespec="seconds")
            state["last_pushes"] = last_pushes
            state["daily_push_count"] = daily_count
            write_state(trade_date, state)
        break
    return {
        "schema_version": SCHEMA_FANGTANG_GUARD_VERSION,
        "generated_at": now_iso(),
        "verdict_namespace": VERDICT_NAMESPACE,
        "trade_date": trade_date,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "promotion_gate": gate,
        "allow_push": allow_push,
        "daily_push_limit": DAILY_PUSH_LIMIT,
        "cooldown_sec": COOLDOWN_SEC,
        "summary": {
            "record_count": len(records),
            "pushed_count": len(pushed),
            "skipped_count": len(skipped),
            "promotion_gate_ready": bool(gate.get("promotion_gate_ready")),
            "fangtang_production_enabled": bool(gate.get("fangtang_production_enabled")),
        },
        "pushed": pushed,
        "skipped": skipped[:20],
    }


def write_result(payload: dict[str, Any]) -> None:
    trade_date = str(payload["trade_date"])
    trigger_time = str(payload.get("trigger_time", "")).replace(":", "")
    write_json(TRACK_PATH / "three_line_fangtang_guard_latest.json", payload)
    if trigger_time:
        write_json(TRACK_PATH / f"three_line_fangtang_guard_{trade_date}_{trigger_time}.json", payload)
    write_json(TRACK_PATH / f"three_line_fangtang_guard_{trade_date}.json", payload)
    append_jsonl(TRACK_PATH / f"three_line_fangtang_guard_{trade_date}.jsonl", payload)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = str(args.date or today_key())
    adjudication = load_adjudication(str(args.adjudication), trade_date, str(args.trigger_time))
    payload = push_records(adjudication, bool(args.allow_push))
    payload["trigger_time"] = str(args.trigger_time)
    if bool(args.write):
        write_result(payload)
    write_task_status("success", "three_line_fangtang_guard_checked", summary=payload["summary"])
    print(json.dumps({"summary": payload["summary"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
