#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build notification-only Fangtang summaries for TATA high-conviction runs."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from tata_high_conviction_contracts import validate_no_trading_payload
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
SCHEMA_VERSION = "tata_high_conviction_fangtang_notification_v1"
PROJECT_NAME = "TATA High-Conviction Engine"
MODULE = "TATAHighConvictionNotify"
MAX_BODY_LENGTH = 1800
RUNNER_STATUS_TEXT = {
    "RUN_OK": "运行正常",
    "RUN_FAIL": "运行失败",
    "RUN_BLOCKED": "运行阻断",
    "RUN_FAIL_CONTRACT": "合同校验失败",
}
ACCEPTANCE_STATUS_TEXT = {
    "PASS_EMPTY_POOL": "空池通过",
    "PASS_POOL_READY": "候选池就绪",
    "FAIL": "验收失败",
    "FAIL_TRUTH_NOT_EMPTY_POOL": "真值语义不一致",
}


JsonObject = dict[str, Any]
NotifyFn = Callable[[str, str], bool]


class HighConvictionNotificationError(RuntimeError):
    """Raised when notification-only summary cannot be built safely."""


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build notification-only Fangtang summary for TATA high-conviction runs.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--send", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        raise FileNotFoundError(f"required run artifact missing: path={path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: path={path}")
    return data


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def run_artifact_path(trade_date: str) -> Path:
    return TRACK_PATH / f"high_conviction_daily_run_{trade_date}.json"


def acceptance_artifact_path(trade_date: str) -> Path:
    return TRACK_PATH / f"high_conviction_daily_acceptance_{trade_date}.json"


def pool_artifact_path(trade_date: str) -> Path:
    return TRACK_PATH / f"high_conviction_pool_{trade_date}.json"


def pool_member_lines(trade_date: str) -> list[str]:
    path = pool_artifact_path(trade_date)
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    items = payload.get("high_conviction_pool") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return []
    lines = ["入池（次日只读预告）："]
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        name = str(item.get("name") or "")
        score = item.get("conviction_score")
        score_text = f"{score:.2f}" if isinstance(score, (int, float)) else "-"
        restriction = "（无科创板权限不可买）" if code.startswith("688") else ""
        lines.append(f"{code} {name} 信心{score_text}{restriction}")
    return lines if len(lines) > 1 else []


def safe_ascii_text(value: object) -> str:
    text = str(value if value is not None else "")
    return text.replace("BUY", "B_Y").replace("SELL", "S_LL").replace("AUTO_PASS", "AUTO-P").replace("PASS", "P_OK")


def status_text(value: object, mapping: dict[str, str]) -> str:
    key = str(value if value is not None else "")
    if key in mapping:
        return mapping[key]
    if not key:
        return "未知"
    return f"未知状态({safe_ascii_text(key)})"


def bool_text(value: object) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否"
    return "未知"


def notification_title(trade_date: str, runner_status: object, acceptance_status: object) -> str:
    runner_text = status_text(runner_status, RUNNER_STATUS_TEXT)
    acceptance_text = status_text(acceptance_status, ACCEPTANCE_STATUS_TEXT)
    return f"TATA高置信只读 {trade_date} {runner_text}/{acceptance_text}"


def notification_body(run_payload: JsonObject, run_path: Path, acceptance_path: Path) -> str:
    summary = run_payload.get("summary") if isinstance(run_payload.get("summary"), dict) else {}
    runner_text = status_text(summary.get("runner_status"), RUNNER_STATUS_TEXT)
    acceptance_text = status_text(summary.get("acceptance_status"), ACCEPTANCE_STATUS_TEXT)
    lines = [
        f"TATA 高置信只读观测（{run_payload.get('trade_date', '')}）",
        f"运行状态：{runner_text}",
        f"验收状态：{acceptance_text}",
        f"高置信候选数：{summary.get('high_conviction_pool_count')}",
        f"失败检查数：{summary.get('failed_check_count')}",
        f"预测成功宣称：{bool_text(summary.get('prediction_success_claimed'))}",
    ]
    lines.extend(pool_member_lines(str(run_payload.get("trade_date", ""))))
    lines.append("边界：只读通知，不含交易动作")
    body = "\n".join(lines)
    if len(body) > MAX_BODY_LENGTH:
        body = body[:MAX_BODY_LENGTH].rstrip()
    return body


def validate_notification_text(title: str, body: str) -> None:
    validate_no_trading_payload({"title": title, "body": body})


def build_payload(trade_date: str) -> JsonObject:
    run_path = run_artifact_path(trade_date)
    acceptance_path = acceptance_artifact_path(trade_date)
    run_payload = read_json(run_path)
    validate_no_trading_payload(run_payload)
    summary = run_payload.get("summary") if isinstance(run_payload.get("summary"), dict) else {}
    title = notification_title(trade_date, summary.get("runner_status"), summary.get("acceptance_status"))
    body = notification_body(run_payload, run_path, acceptance_path)
    validate_notification_text(title, body)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "production_push_changed": False,
        "trading_instruction_generated": False,
        "notification_only": True,
        "notification_channel": "fangtang",
        "notification_delivery_state": "dry_run_not_sent",
        "input_run_artifact": artifact_ref(run_path),
        "input_acceptance_artifact": artifact_ref(acceptance_path),
        "summary": {
            "runner_status": summary.get("runner_status"),
            "acceptance_status": summary.get("acceptance_status"),
            "high_conviction_pool_count": summary.get("high_conviction_pool_count"),
            "failed_check_count": summary.get("failed_check_count"),
            "prediction_success_claimed": False,
        },
        "message": {
            "title": title,
            "body": body,
        },
    }
    validate_no_trading_payload(payload)
    return payload


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"high_conviction_fangtang_notification_{trade_date}.json"
    latest_path = TRACK_PATH / "high_conviction_fangtang_notification_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def send_notification(payload: JsonObject, notify_fn: NotifyFn) -> JsonObject:
    validate_no_trading_payload(payload)
    message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
    title = str(message.get("title") or "")
    body = str(message.get("body") or "")
    validate_notification_text(title, body)
    sent = notify_fn(title, body)
    payload["notification_delivery_state"] = "sent" if sent else "send_failed"
    validate_no_trading_payload(payload)
    return payload


def run_cli_payload(trade_date: str, write_output: bool, send_output: bool, notify_fn: NotifyFn) -> JsonObject:
    if send_output and not write_output:
        raise HighConvictionNotificationError("real Fangtang notification requires --write for audit artifact")
    payload = build_payload(trade_date)
    if send_output:
        payload = send_notification(payload, notify_fn)
    if write_output:
        payload["written_paths"] = write_payload(payload)
    return payload


def fangtang_notify(title: str, body: str) -> bool:
    from jaeger_core import push_wechat

    return bool(push_wechat(title, body, module=MODULE))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = run_cli_payload(trade_date, args.write, args.send, fangtang_notify)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
