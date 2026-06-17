#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TATA daily_cache guard + self-heal (P0.2 of the A-plan).

Hard contract: any time the A-plan would emit an intraday push, the guard must
have confirmed daily_cache/{today}/daily.csv exists. Missing daily.csv means
T+1 truth cannot be resolved, which means push lift cannot be verified — so
the push gets blocked, NOT downgraded.

CLI:
    check    --date YYYYMMDD|today      check daily.csv presence only
    backfill --date YYYYMMDD            run jaeger_data_hub.prefetch_daily once
    guard    --date YYYYMMDD|today      check + backfill + write disable flag

The flag file is `track/tata_disable_intraday_push_<YYYYMMDD>.flag` and contains
the reason. Other modules (sentinel, postclose runner) call
`is_intraday_push_disabled(trade_date)` to know whether to skip pushes.
"""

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
DAILY_CACHE_PATH = BASE_PATH / "daily_cache"
DISABLE_FLAG_TEMPLATE = "tata_disable_intraday_push_{trade_date}.flag"
SCHEMA_VERSION = "tata_daily_cache_guard_v1"


def daily_csv_path(trade_date: str) -> Path:
    return DAILY_CACHE_PATH / trade_date / "daily.csv"


def daily_parquet_path(trade_date: str) -> Path:
    return DAILY_CACHE_PATH / trade_date / "daily.parquet"


def is_daily_present(trade_date: str) -> bool:
    csv_path = daily_csv_path(trade_date)
    if csv_path.exists() and csv_path.stat().st_size > 0:
        return True
    pq_path = daily_parquet_path(trade_date)
    if pq_path.exists() and pq_path.stat().st_size > 0:
        return True
    return False


def disable_flag_path(trade_date: str) -> Path:
    return TRACK_PATH / DISABLE_FLAG_TEMPLATE.format(trade_date=trade_date)


def is_intraday_push_disabled(trade_date: str) -> bool:
    return disable_flag_path(trade_date).exists()


def write_disable_flag(trade_date: str, reason: str, detail: str = "") -> Path:
    TRACK_PATH.mkdir(parents=True, exist_ok=True)
    path = disable_flag_path(trade_date)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "trade_date": trade_date,
        "reason": reason,
        "detail": detail,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "read_only": True,
        "manual_decision_only": True,
    }
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def clear_disable_flag(trade_date: str) -> bool:
    path = disable_flag_path(trade_date)
    if path.exists():
        path.unlink()
        return True
    return False


def is_weekend(trade_date: str) -> bool:
    parsed = dt.datetime.strptime(trade_date, "%Y%m%d").date()
    return parsed.weekday() >= 5


def backfill_via_data_hub(trade_date: str) -> tuple[bool, str]:
    """Try to fetch missing daily.csv via jaeger_data_hub.prefetch_daily.

    Returns (ok, detail). Wraps all exceptions so callers can still decide
    whether to write a disable flag.
    """
    try:
        sys.path.insert(0, str(BASE_PATH))
        import jaeger_data_hub
    except ImportError as exc:
        return False, f"jaeger_data_hub_import_failed:{exc}"
    try:
        ok = bool(jaeger_data_hub.prefetch_daily(trade_date=trade_date))
    except Exception as exc:
        return False, f"prefetch_exception:{type(exc).__name__}:{exc}"
    if not ok:
        return False, "prefetch_returned_false"
    if not is_daily_present(trade_date):
        return False, "prefetch_returned_true_but_csv_missing"
    return True, "prefetch_ok"


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.date.today().strftime("%Y%m%d")
    if len(value) == 8 and value.isdigit():
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def guard(trade_date: str, attempt_backfill: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "trade_date": trade_date,
        "daily_present": False,
        "backfill_attempted": False,
        "backfill_ok": False,
        "backfill_detail": "",
        "disabled": False,
        "disable_flag_path": "",
        "skipped_weekend": False,
    }
    if is_weekend(trade_date):
        result["skipped_weekend"] = True
        return result
    if is_daily_present(trade_date):
        result["daily_present"] = True
        if clear_disable_flag(trade_date):
            result["disable_flag_cleared"] = True
        return result
    if attempt_backfill:
        result["backfill_attempted"] = True
        ok, detail = backfill_via_data_hub(trade_date)
        result["backfill_ok"] = ok
        result["backfill_detail"] = detail
        if ok and is_daily_present(trade_date):
            result["daily_present"] = True
            if clear_disable_flag(trade_date):
                result["disable_flag_cleared"] = True
            return result
    path = write_disable_flag(
        trade_date,
        reason="daily_csv_missing",
        detail=result.get("backfill_detail") or "no_backfill_attempted",
    )
    result["disabled"] = True
    result["disable_flag_path"] = str(path)
    return result


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TATA daily_cache guard.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check")
    p_check.add_argument("--date", required=True)
    p_back = sub.add_parser("backfill")
    p_back.add_argument("--date", required=True)
    p_guard = sub.add_parser("guard")
    p_guard.add_argument("--date", required=True)
    p_guard.add_argument("--no-backfill", action="store_true")
    p_status = sub.add_parser("status")
    p_status.add_argument("--date", required=True)
    return parser.parse_args(list(argv))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date)
    if args.cmd == "check":
        present = is_daily_present(trade_date)
        json.dump({"trade_date": trade_date, "daily_present": present}, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if present else 2
    if args.cmd == "backfill":
        ok, detail = backfill_via_data_hub(trade_date)
        json.dump({"trade_date": trade_date, "ok": ok, "detail": detail}, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if ok else 1
    if args.cmd == "guard":
        result = guard(trade_date, attempt_backfill=not args.no_backfill)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if result["daily_present"] or result["skipped_weekend"] else 1
    if args.cmd == "status":
        result = {
            "trade_date": trade_date,
            "daily_present": is_daily_present(trade_date),
            "intraday_push_disabled": is_intraday_push_disabled(trade_date),
            "flag_path": str(disable_flag_path(trade_date)),
            "is_weekend": is_weekend(trade_date),
        }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
