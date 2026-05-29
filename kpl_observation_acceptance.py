#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Schedule-safe read-only acceptance for KPL next-day observation."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_observation_acceptance_v1"

sys.path.insert(0, str(BASE_PATH))

import kpl_nextday_minute_confirm
import kpl_nextday_watchlist
from yoga_runtime import write_task_status


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run read-only KPL observation acceptance.")
    parser.add_argument("command", choices=("build-watchlist", "confirm"))
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"), help="Target observation date.")
    parser.add_argument("--source-date", default="", help="Review evidence date. Defaults to latest review before target.")
    parser.add_argument("--stage", choices=("watchlist", "auction", "minute", "minute-late"), default="watchlist")
    parser.add_argument("--top-per-sector", type=int, default=3)
    parser.add_argument("--min-sector-count", type=int, default=8)
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def date_key(value: str) -> str:
    if not value.isdigit() or len(value) != 8:
        raise ValueError(f"invalid date key: {value}")
    return value


def compact_date(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) >= 8:
        return digits[:8]
    return ""


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file_obj:
        file_obj.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        file_obj.write("\n")


def review_dates_before(target_date: str) -> list[str]:
    dates: list[str] = []
    pattern = re.compile(r"data_harbor_daily_review_(\d{8})\.json$")
    for path in TRACK_PATH.glob("data_harbor_daily_review_*.json"):
        match = pattern.search(path.name)
        if not match:
            continue
        candidate = match.group(1)
        if candidate < target_date:
            dates.append(candidate)
    return sorted(dates)


def resolve_source_date(target_date: str, raw_source_date: str) -> str:
    if raw_source_date:
        return date_key(raw_source_date)
    dates = review_dates_before(target_date)
    if not dates:
        return ""
    return dates[-1]


def watchlist_path_for(target_date: str, source_date: str) -> Path:
    return kpl_nextday_watchlist.output_path(target_date, source_date)


def find_watchlist_path(target_date: str, source_date: str) -> Path:
    expected = watchlist_path_for(target_date, source_date)
    if expected.exists():
        return expected
    matches = sorted(KAIPANLA_TRACK_PATH.glob(f"nextday_watchlist_{target_date}_from_*.json"))
    if matches:
        return matches[-1]
    return expected


def write_watchlist(target_date: str, source_date: str, min_sector_count: int, write: bool) -> tuple[dict[str, Any], Path]:
    payload = kpl_nextday_watchlist.build_payload(source_date, target_date, "review", min_sector_count)
    path = watchlist_path_for(target_date, source_date)
    if write:
        kpl_nextday_watchlist.write_json(path, payload)
    return payload, path


def write_confirmation(watchlist_path: Path, top_per_sector: int, no_fetch: bool, write: bool) -> tuple[dict[str, Any], Path]:
    payload = kpl_nextday_minute_confirm.build_payload(watchlist_path, top_per_sector, no_fetch, None)
    output_path = kpl_nextday_minute_confirm.output_path(read_json(watchlist_path))
    if write:
        kpl_nextday_minute_confirm.write_json(output_path, payload)
    return payload, output_path


def count_ready_window_points(payload: dict[str, Any]) -> int:
    confirmed = payload.get("confirmed", [])
    if not isinstance(confirmed, list):
        return 0
    count = 0
    for row in confirmed:
        if not isinstance(row, dict):
            continue
        metrics = row.get("minute_metrics", {})
        if not isinstance(metrics, dict):
            continue
        if bool(metrics.get("ready")) and int(metrics.get("window_points", 0) or 0) >= 10:
            count += 1
    return count


def acceptance_checks(payload: dict[str, Any], target_date: str, stage: str) -> dict[str, Any]:
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    auction_day = compact_date(str(payload.get("auction_payload_day", "")))
    candidate_count = int(summary.get("auction_candidate_count", 0) or 0)
    trend_ready_count = int(summary.get("trend_ready_count", 0) or 0)
    minute_locked_count = int(summary.get("minute_locked_count", 0) or 0)
    return {
        "stage": stage,
        "target_date": target_date,
        "auction_payload_day": auction_day,
        "auction_day_matches_target": bool(auction_day and auction_day == target_date),
        "auction_row_count": int(payload.get("auction_row_count", 0) or 0),
        "auction_candidate_count": candidate_count,
        "trend_ready_count": trend_ready_count,
        "minute_locked_count": minute_locked_count,
        "ready_window_points_count": count_ready_window_points(payload),
    }


def status_from_watchlist(payload: dict[str, Any]) -> tuple[str, str]:
    sectors = payload.get("strong_sectors", [])
    if not isinstance(sectors, list) or not sectors:
        return "skipped", "no strong sector watchlist"
    return "success", f"watchlist ready: {len(sectors)} strong sectors"


def status_from_confirmation(checks: dict[str, Any], stage: str) -> tuple[str, str]:
    if not checks["auction_day_matches_target"]:
        return "partial_success", "KPL auction payload day does not match target date"
    if checks["auction_row_count"] <= 0:
        return "partial_success", "KPL auction rows unavailable"
    if checks["auction_candidate_count"] <= 0:
        return "success", "auction rows ready, no positive watchlist candidate"
    if stage == "auction":
        return "success", f"auction candidates ready: {checks['auction_candidate_count']}"
    if checks["trend_ready_count"] <= 0:
        return "partial_success", "minute trend data unavailable for candidates"
    return "success", (
        f"minute confirmation ready: "
        f"{checks['minute_locked_count']}/{checks['trend_ready_count']} locked"
    )


def ledger_path(target_date: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"observation_acceptance_{target_date}.jsonl"


def record_acceptance(
    target_date: str,
    source_date: str,
    stage: str,
    status: str,
    message: str,
    watchlist_path: Path,
    confirm_path: Path | None,
    checks: dict[str, Any],
    write: bool,
) -> dict[str, Any]:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "target_date": target_date,
        "source_date": source_date,
        "stage": stage,
        "status": status,
        "message": message,
        "watchlist_path": str(watchlist_path),
        "confirm_path": str(confirm_path) if confirm_path else "",
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "checks": checks,
    }
    path = ledger_path(target_date)
    if write:
        append_jsonl(path, payload)
    write_task_status(
        status,
        message,
        ledger_path=str(path),
        watchlist_path=str(watchlist_path),
        confirm_path=str(confirm_path) if confirm_path else "",
        read_only=True,
        production_behavior_changed=False,
        trading_chain_connected=False,
    )
    return payload


def build_watchlist_command(args: argparse.Namespace) -> dict[str, Any]:
    target_date = date_key(str(args.date))
    source_date = resolve_source_date(target_date, str(args.source_date))
    if not source_date:
        status = "skipped"
        message = "no prior data_harbor_daily_review artifact"
        path = watchlist_path_for(target_date, "unknown")
        return record_acceptance(target_date, "", "watchlist", status, message, path, None, {}, bool(args.write))
    payload, path = write_watchlist(target_date, source_date, int(args.min_sector_count), bool(args.write))
    status, message = status_from_watchlist(payload)
    checks = {
        "strong_sector_count": len(payload.get("strong_sectors", [])) if isinstance(payload.get("strong_sectors", []), list) else 0,
        "risk_exclusion_count": len(payload.get("risk_exclusions", [])) if isinstance(payload.get("risk_exclusions", []), list) else 0,
    }
    return record_acceptance(target_date, source_date, "watchlist", status, message, path, None, checks, bool(args.write))


def confirm_command(args: argparse.Namespace) -> dict[str, Any]:
    target_date = date_key(str(args.date))
    source_date = resolve_source_date(target_date, str(args.source_date))
    if not source_date:
        path = watchlist_path_for(target_date, "unknown")
        return record_acceptance(
            target_date,
            "",
            str(args.stage),
            "skipped",
            "no prior data_harbor_daily_review artifact",
            path,
            None,
            {},
            bool(args.write),
        )
    watchlist_path = find_watchlist_path(target_date, source_date)
    if not watchlist_path.exists():
        write_watchlist(target_date, source_date, int(args.min_sector_count), bool(args.write))
    payload, confirm_path = write_confirmation(watchlist_path, int(args.top_per_sector), bool(args.no_fetch), bool(args.write))
    checks = acceptance_checks(payload, target_date, str(args.stage))
    status, message = status_from_confirmation(checks, str(args.stage))
    return record_acceptance(
        target_date,
        source_date,
        str(args.stage),
        status,
        message,
        watchlist_path,
        confirm_path,
        checks,
        bool(args.write),
    )


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command == "build-watchlist":
        payload = build_watchlist_command(args)
    else:
        payload = confirm_command(args)
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
