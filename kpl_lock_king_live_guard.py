#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Push read-only live alerts for KPL Lock King minute-lock candidates."""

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
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_lock_king_live_guard_v1"
STRATEGY_NAME = "KPL 锁王执行线"
STRATEGY_ID = "kpl_lock_king_execution_line"
MODEL_ID = "deterministic_minute_lock_strength_v1"

sys.path.insert(0, str(BASE_PATH))

from jaeger_core import urgent_push_wechat
from yoga_runtime import write_task_status


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run KPL Lock King live manual alert guard.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--target-date", default="")
    parser.add_argument("--confirm-artifact", default="")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    return parser.parse_args(list(argv))


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    temp_path.replace(path)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def today_key() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def latest_confirm_artifact(target_date: str) -> Path:
    candidates = sorted(KAIPANLA_TRACK_PATH.glob(f"nextday_minute_confirm_{target_date}_from_*.json"))
    if not candidates:
        raise FileNotFoundError(f"no nextday_minute_confirm artifact for target_date={target_date}")
    return candidates[-1]


def role_boost(role: str) -> float:
    if "市场最强锚样本" in role:
        return 8.0
    if "持续性观察样本" in role:
        return 5.0
    return 0.0


def strength_score(row: dict[str, Any]) -> float:
    metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
    score = 76.0
    score += min(8.0, max(0.0, float_value(row.get("auction_score")) / 20.0))
    score += role_boost(str(row.get("preferred_role", "")))
    score += min(5.0, max(0.0, float_value(metrics.get("min_0931_0945_pct")) - 8.0))
    score += min(3.0, max(0.0, float_value(metrics.get("avg_support_ratio")) * 3.0))
    return round(max(0.0, min(100.0, score)), 2)


def locked_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("confirmed", [])
    if not isinstance(rows, list):
        return []
    locked = [row for row in rows if isinstance(row, dict) and bool(row.get("minute_locked"))]
    return sorted(locked, key=strength_score, reverse=True)


def push_body(row: dict[str, Any], payload: dict[str, Any], output_path: Path) -> str:
    metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
    lines = [
        "人工拍板提醒，不自动下单。",
        f"策略：{STRATEGY_NAME}",
        f"模型：{MODEL_ID}",
        f"标的：{row.get('name')} {row.get('code')}",
        f"角色：{row.get('preferred_role') or row.get('candidate_source')}",
        f"板块：{row.get('source_sector')}",
        f"强度分：{strength_score(row)}/100",
        f"09:31-09:45最低涨幅：{metrics.get('min_0931_0945_pct')}%",
        f"09:45涨幅：{metrics.get('close_0945_pct')}%",
        f"均价支撑比例：{metrics.get('avg_support_ratio')}",
        f"竞价分：{row.get('auction_score')}",
        "执行解释：minute_lock 已成立，属于最强票强度门；排板/成交仍需你人工判断。",
        "失效条件：",
        "- 封单明显撤弱或反复开板不能回封",
        "- 跌破 09:45 附近均价支撑后不能快速收回",
        "- 板块主买转负或锚样本先掉队",
        "- 你无法确认排队位置/成交概率时不按确定成交处理",
        f"证据文件：{output_path}",
        f"源确认文件：{payload.get('output_path') or payload.get('watchlist_path')}",
    ]
    return "\n".join(lines)


def push_if_needed(payload: dict[str, Any], output_path: Path, no_push: bool) -> list[dict[str, Any]]:
    target_date = str(payload.get("target_date", today_key()))
    state_path = TRACK_PATH / f"kpl_lock_king_live_guard_state_{target_date}.json"
    state = read_json(state_path)
    pushed_keys = set(str(item) for item in state.get("pushed_keys", []) if str(item)) if state else set()
    pushed: list[dict[str, Any]] = []
    for row in locked_rows(payload):
        key = f"{target_date}:{row.get('code')}:minute_lock"
        if key in pushed_keys:
            continue
        title = f"KPL锁王提醒 {row.get('name')}"
        body = push_body(row, payload, output_path)
        push_ok = False if no_push else urgent_push_wechat(title, body, module="KPLLockKing")
        if not no_push:
            pushed_keys.add(key)
            write_json(state_path, {"target_date": target_date, "pushed_keys": sorted(pushed_keys)})
        pushed.append({"key": key, "code": row.get("code"), "name": row.get("name"), "push_ok": push_ok})
        break
    return pushed


def build_payload(confirm_path: Path, no_push: bool) -> dict[str, Any]:
    source = read_json(confirm_path)
    target_date = str(source.get("target_date", today_key()))
    output_path = TRACK_PATH / f"kpl_lock_king_live_guard_{target_date}.json"
    locked = locked_rows(source)
    pushed = push_if_needed(source, output_path, no_push)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "strategy_id": STRATEGY_ID,
        "strategy_name": STRATEGY_NAME,
        "model_id": MODEL_ID,
        "target_date": target_date,
        "source_confirm_artifact": str(confirm_path),
        "output_path": str(output_path),
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "trading_chain_connected": False,
        "push_enabled": not no_push,
        "summary": {
            "locked_count": len(locked),
            "pushed_count": len(pushed),
            "top_name": str(locked[0].get("name", "")) if locked else "",
            "top_code": str(locked[0].get("code", "")) if locked else "",
            "top_strength_score": strength_score(locked[0]) if locked else 0.0,
        },
        "locked_candidates": locked,
        "pushed": pushed,
        "notes": [
            "This is a Fangtang manual alert only.",
            "No BUY, AUTO_PASS, AI Gate, broker action, or automated trading path is connected.",
        ],
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    target_date = str(args.target_date or today_key())
    confirm_path = Path(str(args.confirm_artifact)) if str(args.confirm_artifact) else latest_confirm_artifact(target_date)
    payload = build_payload(confirm_path, bool(args.no_push))
    output_path = Path(str(payload["output_path"]))
    if bool(args.write):
        write_json(output_path, payload)
        append_jsonl(TRACK_PATH / f"kpl_lock_king_live_guard_{target_date}.jsonl", payload)
    status = "success" if payload["summary"]["pushed_count"] else "partial_success"
    message = "lock_king_push_sent" if payload["summary"]["pushed_count"] else "no_new_lock_king_push"
    write_task_status(status, message, summary=payload["summary"])
    print(json.dumps({"summary": payload["summary"], "pushed": payload["pushed"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
