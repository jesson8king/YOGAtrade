#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only Tushare A-share realtime minute permission probe.

This script verifies the newly purchased A股分时RT permission through:
- rt_min: latest realtime minute rows, batch-capable
- rt_min_daily: current-day accumulated intraday minute rows for one symbol

It writes an evidence-only report under track/ and does not change production
routing, promotion rules, or strategy inputs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import get_tushare_pro, log, safe_json_save


MODULE = "TushareRTMinProbe"
VALID_FREQS = ("1MIN", "5MIN", "15MIN", "30MIN", "60MIN")
TRACK_PATH = BASE_PATH / "track"


class ApiErrorReport(TypedDict):
    error_type: str
    error_message: str


class ApiProbeReport(TypedDict, total=False):
    ok: bool
    api: str
    request_params: dict[str, str]
    rows: int
    columns: list[str]
    first_time: str
    latest_time: str
    sample: dict[str, Any]
    error: ApiErrorReport


class ProbeReport(TypedDict):
    schema_version: int
    generated_at: str
    generated_at_epoch: int
    source: str
    ts_codes: list[str]
    freq: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    constraints: dict[str, bool]
    quota_note: str
    outputs: dict[str, str]
    rt_min: ApiProbeReport
    rt_min_daily: ApiProbeReport
    summary: dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Tushare rt_min and rt_min_daily without changing production behavior.")
    parser.add_argument("--ts-code", required=True, help="Comma-separated Tushare codes, e.g. 600000.SH,000001.SZ")
    parser.add_argument("--freq", required=True, choices=VALID_FREQS, help="Minute frequency: 1MIN,5MIN,15MIN,30MIN,60MIN")
    return parser.parse_args(argv)


def split_ts_codes(raw_ts_code: str) -> list[str]:
    codes: list[str] = [item.strip().upper() for item in raw_ts_code.split(",") if item.strip()]
    if not codes:
        raise ValueError("--ts-code must include at least one non-empty Tushare code")
    return codes


def normalize_timestamp(value: Any) -> str:
    if value is None:
        return ""
    try:
        if hasattr(value, "isoformat"):
            return str(value.isoformat())
    except ValueError:
        return str(value)
    return str(value)


def row_to_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in row.items():
        if value is None:
            result[str(key)] = None
        elif hasattr(value, "item"):
            result[str(key)] = value.item()
        elif hasattr(value, "isoformat"):
            result[str(key)] = value.isoformat()
        else:
            result[str(key)] = value
    return result


def summarize_dataframe(api_name: str, params: dict[str, str], dataframe: Any) -> ApiProbeReport:
    columns: list[str] = [str(column) for column in list(dataframe.columns)]
    rows = int(len(dataframe))
    report: ApiProbeReport = {
        "ok": True,
        "api": api_name,
        "request_params": dict(params),
        "rows": rows,
        "columns": columns,
    }
    if rows == 0:
        report["first_time"] = ""
        report["latest_time"] = ""
        report["sample"] = {}
        return report

    time_column = "time" if "time" in dataframe.columns else ""
    if time_column:
        report["first_time"] = normalize_timestamp(dataframe.iloc[0][time_column])
        report["latest_time"] = normalize_timestamp(dataframe.iloc[-1][time_column])
    else:
        report["first_time"] = ""
        report["latest_time"] = ""
    report["sample"] = row_to_dict(dataframe.iloc[-1].to_dict())
    return report


def call_tushare_api(callable_api: Callable[..., Any], api_name: str, params: dict[str, str]) -> ApiProbeReport:
    try:
        dataframe = callable_api(**params)
        return summarize_dataframe(api_name, params, dataframe)
    except Exception as exc:
        return {
            "ok": False,
            "api": api_name,
            "request_params": dict(params),
            "error": {
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        }


def build_summary(rt_min: ApiProbeReport, rt_min_daily: ApiProbeReport) -> dict[str, Any]:
    rt_min_ok = bool(rt_min.get("ok", False))
    rt_min_daily_ok = bool(rt_min_daily.get("ok", False))
    rt_min_rows = int(rt_min.get("rows", 0))
    rt_min_daily_rows = int(rt_min_daily.get("rows", 0))
    return {
        "rt_min_permission_looks_active": rt_min_ok and rt_min_rows > 0,
        "rt_min_daily_permission_looks_active": rt_min_daily_ok and rt_min_daily_rows > 0,
        "all_calls_completed": rt_min_ok and rt_min_daily_ok,
        "any_rows_returned": rt_min_rows > 0 or rt_min_daily_rows > 0,
        "latest_rt_min_time": str(rt_min.get("latest_time", "")),
        "latest_rt_min_daily_time": str(rt_min_daily.get("latest_time", "")),
    }


def build_report(ts_codes: list[str], freq: str) -> ProbeReport:
    pro = get_tushare_pro()
    joined_codes = ",".join(ts_codes)
    rt_min_params = {"ts_code": joined_codes, "freq": freq}
    rt_min_daily_params = {"ts_code": ts_codes[0], "freq": freq}

    rt_min = call_tushare_api(pro.rt_min, "rt_min", rt_min_params)
    time.sleep(0.2)
    rt_min_daily = call_tushare_api(pro.rt_min_daily, "rt_min_daily", rt_min_daily_params)

    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    report_date = dt.datetime.now().strftime("%Y%m%d")
    output_path = TRACK_PATH / f"tushare_rt_min_probe_{report_date}.json"
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "generated_at_epoch": int(time.time()),
        "source": "tushare_a_share_realtime_minute",
        "ts_codes": list(ts_codes),
        "freq": freq,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "constraints": {
            "do_not_use_as_kpl_emotion_replacement": True,
            "do_not_use_as_kpl_theme_replacement": True,
            "do_not_use_as_socket_replacement": True,
            "price_volume_only": True,
        },
        "quota_note": "A股分时RT: 500 calls/minute, up to 300 symbols per rt_min request.",
        "outputs": {
            "report_json": str(output_path),
        },
        "rt_min": rt_min,
        "rt_min_daily": rt_min_daily,
        "summary": build_summary(rt_min, rt_min_daily),
    }


def save_report(report: ProbeReport) -> str:
    path = str(report["outputs"]["report_json"])
    ok = safe_json_save(path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save Tushare RT minute probe report: {path}")
    return path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    ts_codes = split_ts_codes(str(args.ts_code))
    report = build_report(ts_codes, str(args.freq))
    output_path = save_report(report)
    summary = report["summary"]
    log(
        "Tushare RT minute probe saved "
        f"output={output_path} "
        f"rt_min_rows={report['rt_min'].get('rows', 0)} "
        f"rt_min_daily_rows={report['rt_min_daily'].get('rows', 0)} "
        f"all_calls_completed={summary['all_calls_completed']}",
        module=MODULE,
    )
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
