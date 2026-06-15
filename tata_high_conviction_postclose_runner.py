#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run post-close read-only automation for TATA high-conviction artifacts."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import tata_high_conviction_daily as daily
import tata_high_conviction_fangtang_notify as fangtang_notify
from tata_high_conviction_contracts import HighConvictionContractError
from tata_high_conviction_contracts import validate_no_trading_payload
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
SCHEMA_VERSION = "tata_high_conviction_postclose_runner_v1"
PROJECT_NAME = "TATA High-Conviction Engine"
EARLIEST_SAFE_TODAY_HOUR = 20
EARLIEST_SAFE_TODAY_MINUTE = 55


JsonObject = dict[str, Any]
NowProvider = Callable[[], dt.datetime]
PASS_ACCEPTANCE_STATUSES = {"PASS_EMPTY_POOL", "PASS_POOL_READY"}


class HighConvictionPostcloseRunnerError(RuntimeError):
    """Raised when post-close read-only automation cannot run safely."""


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run post-close read-only TATA high-conviction automation.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def resolve_requested_date(requested_date: str, now: dt.datetime) -> str:
    if requested_date == "today":
        return now.strftime("%Y%m%d")
    return normalize_date(requested_date)


def ensure_today_ready(requested_date: str, target_date: str, now: dt.datetime) -> None:
    if requested_date != "today":
        return
    safe_time = dt.time(EARLIEST_SAFE_TODAY_HOUR, EARLIEST_SAFE_TODAY_MINUTE)
    if now.strftime("%Y%m%d") != target_date:
        raise HighConvictionPostcloseRunnerError(
            f"today resolution drifted: now_date={now.strftime('%Y%m%d')}, target_date={target_date}"
        )
    if now.weekday() >= 5:
        raise HighConvictionPostcloseRunnerError(
            f"today target not allowed on weekend slot: target_date={target_date}, weekday={now.weekday()}"
        )
    if now.time() < safe_time:
        raise HighConvictionPostcloseRunnerError(
            "today target not ready for post-close high-conviction runner: "
            f"target_date={target_date}, now={now.strftime('%Y-%m-%d %H:%M:%S')}, "
            f"earliest_safe_local_time={safe_time.strftime('%H:%M')}"
        )


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def daily_acceptance_path(trade_date: str) -> Path:
    return TRACK_PATH / f"high_conviction_daily_acceptance_{trade_date}.json"


def runner_status_from_acceptance(acceptance_status: object) -> str:
    if str(acceptance_status) in PASS_ACCEPTANCE_STATUSES:
        return "RUN_OK"
    return "RUN_FAIL"


def read_only_base_payload(requested_date: str, trade_date: str, started_at: str, generated_at: str) -> JsonObject:
    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": generated_at,
        "started_at": started_at,
        "trade_date": trade_date,
        "requested_date": requested_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "production_push_changed": False,
        "trading_instruction_generated": False,
    }


def build_payload(requested_date: str, write_daily: bool, now_provider: NowProvider) -> JsonObject:
    now = now_provider()
    trade_date = resolve_requested_date(requested_date, now)
    ensure_today_ready(requested_date, trade_date, now)
    started_at = now.isoformat(timespec="seconds")
    acceptance_payload = daily.build_payload(trade_date, write_daily)
    validate_no_trading_payload(acceptance_payload)
    acceptance_summary = (
        acceptance_payload.get("summary") if isinstance(acceptance_payload.get("summary"), dict) else {}
    )
    generated_at = now_provider().isoformat(timespec="seconds")
    payload = read_only_base_payload(requested_date, trade_date, started_at, generated_at)
    payload.update(
        {
        "runner_policy": {
            "postclose_only_for_today": True,
            "earliest_safe_today_time": f"{EARLIEST_SAFE_TODAY_HOUR:02d}:{EARLIEST_SAFE_TODAY_MINUTE:02d}",
            "writes_daily_acceptance": write_daily,
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "daily_acceptance": {
            "path": artifact_ref(daily_acceptance_path(trade_date)),
            "schema_version": acceptance_payload.get("schema_version"),
            "acceptance_status": acceptance_summary.get("acceptance_status"),
            "failed_check_count": acceptance_summary.get("failed_check_count"),
            "high_conviction_pool_count": acceptance_summary.get("high_conviction_pool_count"),
            "truth_status_counts": acceptance_summary.get("truth_status_counts", {}),
            "prediction_success_claimed": acceptance_summary.get("prediction_success_claimed"),
        },
        "summary": {
            "runner_status": runner_status_from_acceptance(acceptance_summary.get("acceptance_status")),
            "acceptance_status": acceptance_summary.get("acceptance_status"),
            "high_conviction_pool_count": acceptance_summary.get("high_conviction_pool_count"),
            "failed_check_count": acceptance_summary.get("failed_check_count"),
            "prediction_success_claimed": False,
        },
        }
    )
    validate_no_trading_payload(payload)
    return payload


def build_failure_payload(
    requested_date: str,
    trade_date: str,
    started_at: str,
    failure_status: str,
    failure_reason: str,
    failure_detail: str,
    now_provider: NowProvider,
) -> JsonObject:
    generated_at = now_provider().isoformat(timespec="seconds")
    payload = read_only_base_payload(requested_date, trade_date, started_at, generated_at)
    payload.update(
        {
            "runner_policy": {
                "postclose_only_for_today": True,
                "earliest_safe_today_time": f"{EARLIEST_SAFE_TODAY_HOUR:02d}:{EARLIEST_SAFE_TODAY_MINUTE:02d}",
                "writes_daily_acceptance": False,
                "production_push_changed": False,
                "trading_instruction_generated": False,
            },
            "daily_acceptance": {
                "path": artifact_ref(daily_acceptance_path(trade_date)),
                "schema_version": "",
                "acceptance_status": "",
                "failed_check_count": None,
                "high_conviction_pool_count": None,
                "truth_status_counts": {},
                "prediction_success_claimed": False,
            },
            "failure": {
                "reason": failure_reason,
                "detail": failure_detail,
            },
            "summary": {
                "runner_status": failure_status,
                "acceptance_status": "",
                "high_conviction_pool_count": None,
                "failed_check_count": None,
                "prediction_success_claimed": False,
            },
        }
    )
    validate_no_trading_payload(payload)
    return payload


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"high_conviction_daily_run_{trade_date}.json"
    latest_path = TRACK_PATH / "high_conviction_daily_run_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def append_runner_log(payload: JsonObject) -> str:
    validate_no_trading_payload(payload)
    log_path = LOG_PATH / "high_conviction_daily_runner.jsonl"
    append_jsonl(log_path, payload)
    return str(log_path)


def write_log_only(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    log_path = LOG_PATH / "high_conviction_daily_runner.jsonl"
    append_jsonl(log_path, payload)
    return {"log": str(log_path)}


def notification_failure_state(exc: Exception) -> str:
    if isinstance(exc, HighConvictionContractError):
        return "contract_validation_failed"
    return "notification_exception"


def attach_notification_result(payload: JsonObject, notification_payload: JsonObject) -> JsonObject:
    message = notification_payload.get("message") if isinstance(notification_payload.get("message"), dict) else {}
    payload["notification"] = {
        "channel": "fangtang",
        "notification_only": True,
        "delivery_state": notification_payload.get("notification_delivery_state"),
        "artifact_path": notification_payload.get("written_paths", {}).get("dated")
        if isinstance(notification_payload.get("written_paths"), dict)
        else None,
        "title": message.get("title"),
    }
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    summary["notification_delivery_state"] = notification_payload.get("notification_delivery_state")
    payload["summary"] = summary
    validate_no_trading_payload(payload)
    return payload


def attach_notification_failure(payload: JsonObject, exc: Exception) -> JsonObject:
    payload["notification"] = {
        "channel": "fangtang",
        "notification_only": True,
        "delivery_state": "send_failed",
        "failure_reason": notification_failure_state(exc),
        "failure_detail": f"{type(exc).__name__}: {exc}",
    }
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    summary["notification_delivery_state"] = "send_failed"
    payload["summary"] = summary
    validate_no_trading_payload(payload)
    return payload


def run_notification(trade_date: str) -> JsonObject:
    return fangtang_notify.run_cli_payload(trade_date, True, True, fangtang_notify.fangtang_notify)


def run_and_write(requested_date: str, now_provider: NowProvider) -> JsonObject:
    start_time = now_provider()
    started_at = start_time.isoformat(timespec="seconds")
    try:
        payload = build_payload(requested_date, True, now_provider)
        trade_date = str(payload["trade_date"])
        acceptance_payload = daily.build_payload(trade_date, False)
        daily.write_payload(acceptance_payload)
        written_paths = write_payload(payload)
        try:
            notification_payload = run_notification(trade_date)
            payload = attach_notification_result(payload, notification_payload)
        except (HighConvictionContractError, RuntimeError, TypeError, ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
            payload = attach_notification_failure(payload, exc)
        written_paths = write_payload(payload)
        written_paths["log"] = append_runner_log(payload)
        payload["written_paths"] = written_paths
        return payload
    except HighConvictionPostcloseRunnerError as exc:
        trade_date = resolve_requested_date(requested_date, start_time)
        payload = build_failure_payload(
            requested_date,
            trade_date,
            started_at,
            "RUN_BLOCKED",
            "today_guard_blocked",
            str(exc),
            now_provider,
        )
        payload["written_paths"] = write_log_only(payload)
        return payload
    except HighConvictionContractError as exc:
        trade_date = resolve_requested_date(requested_date, start_time)
        payload = build_failure_payload(
            requested_date,
            trade_date,
            started_at,
            "RUN_FAIL_CONTRACT",
            "contract_validation_failed",
            str(exc),
            now_provider,
        )
        payload["written_paths"] = write_log_only(payload)
        return payload
    except (TypeError, ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
        trade_date = resolve_requested_date(requested_date, start_time)
        payload = build_failure_payload(
            requested_date,
            trade_date,
            started_at,
            "RUN_FAIL",
            "daily_runner_exception",
            f"{type(exc).__name__}: {exc}",
            now_provider,
        )
        payload["written_paths"] = write_log_only(payload)
        return payload


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    requested_date = args.date or "today"
    if args.write:
        payload = run_and_write(requested_date, dt.datetime.now)
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    payload = build_payload(requested_date, False, dt.datetime.now)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
