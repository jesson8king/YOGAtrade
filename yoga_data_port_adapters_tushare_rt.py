#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only Tushare RT minute price/volume data port adapter.

The adapter standardizes Tushare A股分时RT output into a YOGA data-port shape.
It writes track evidence only and does not change strategy inputs, relay
routing, AI prompts, or production decisions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import get_tushare_pro, log, safe_json_save
from yoga_data_port_registry import get_port_capability_by_family


MODULE = "TushareRTMinutePort"
TRACK_PATH = BASE_PATH / "track"
VALID_FREQS = ("1MIN", "5MIN", "15MIN", "30MIN", "60MIN")
SOURCE_FAMILY = "tushare_rt_min"
ATOMIC_FAMILY = "minute_price_volume"
CLOCK_SKEW_TOLERANCE_SECONDS = 60
LIVE_LAG_TOLERANCE_SECONDS = 180
CATALYST_SHADOW_LOOKBACK_DAYS = 5


class MinuteBar(TypedDict):
    ts_code: str
    time: str
    freq: str
    open: float
    high: float
    low: float
    close: float
    vol: float
    amount: float
    source: str


class SourceSummary(TypedDict):
    api: str
    ok: bool
    rows: int
    columns: list[str]
    first_time: str
    latest_time: str
    freshness_class: str
    error_type: str
    error_message: str


class AdapterReport(TypedDict):
    schema_version: int
    generated_at: str
    generated_at_epoch: int
    capability: dict[str, Any]
    source_family: str
    atomic_family: str
    ts_codes: list[str]
    freq: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    constraints: dict[str, bool]
    rt_min_summary: SourceSummary
    rt_min_daily_summary: SourceSummary
    latest_bars: list[MinuteBar]
    daily_bars: list[MinuteBar]
    summary: dict[str, Any]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only Tushare RT minute price/volume port evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--ts-code", required=False, help="Comma-separated Tushare codes, e.g. 600000.SH,000001.SZ")
    parser.add_argument(
        "--from-accelerated-watch-set",
        action="store_true",
        help="Use accelerated minute watch set plus latest S7 catalyst shadow_ready ts_codes.",
    )
    parser.add_argument("--freq", required=True, choices=VALID_FREQS)
    return parser.parse_args(argv)


def split_ts_codes(raw_ts_code: str) -> list[str]:
    codes: list[str] = [item.strip().upper() for item in raw_ts_code.split(",") if item.strip()]
    if not codes:
        raise ValueError("--ts-code must include at least one code")
    if len(codes) > 300:
        raise ValueError("rt_min supports at most 300 codes per request")
    return codes


def load_accelerated_watch_set() -> list[str]:
    path = TRACK_PATH / "accelerated_evolution_shadow_latest.json"
    if not path.exists():
        raise FileNotFoundError(f"missing accelerated watch set: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"accelerated watch set must be an object: {path}")
    watch_set = data.get("minute_watch_set")
    if not isinstance(watch_set, dict):
        raise ValueError(f"minute_watch_set missing in accelerated watch set: {path}")
    raw_codes = watch_set.get("ts_codes")
    if not isinstance(raw_codes, list):
        raise ValueError(f"minute_watch_set.ts_codes must be a list: {path}")
    codes = [str(item).strip().upper() for item in raw_codes if str(item).strip()]
    if not codes:
        raise ValueError(f"minute_watch_set.ts_codes is empty: {path}")
    for code in load_latest_catalyst_shadow_codes():
        if code not in codes:
            codes.append(code)
    return codes


def load_latest_catalyst_shadow_codes() -> list[str]:
    candidates: list[tuple[str, Path]] = []
    today = dt.datetime.now().strftime("%Y%m%d")
    for path in TRACK_PATH.glob("catalyst_hunter_shadow_*.json"):
        value = path.stem.replace("catalyst_hunter_shadow_", "", 1)
        if len(value) == 8 and value.isdigit() and value <= today:
            signal_age_days = (
                dt.datetime.strptime(today, "%Y%m%d") - dt.datetime.strptime(value, "%Y%m%d")
            ).days
            if signal_age_days > CATALYST_SHADOW_LOOKBACK_DAYS:
                continue
            candidates.append((value, path))
    for _, path in reversed(sorted(candidates)):
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError(f"catalyst shadow must be an object: {path}")
        rows = data.get("candidates")
        if not isinstance(rows, list) or not rows:
            continue
        codes: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = str(row.get("ts_code") or "").strip().upper()
            if code and code not in codes:
                codes.append(code)
        return codes
    return []


def resolve_ts_codes(args: argparse.Namespace) -> list[str]:
    if bool(args.from_accelerated_watch_set):
        return load_accelerated_watch_set()
    raw_ts_code = str(args.ts_code or "").strip()
    if not raw_ts_code:
        raise ValueError("--ts-code is required unless --from-accelerated-watch-set is used")
    return split_ts_codes(raw_ts_code)


def scalar_to_string(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def scalar_to_float(value: Any, field_name: str, ts_code: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be numeric for {ts_code}: {value}") from exc


def normalize_row(row: Mapping[str, Any], freq: str, source: str) -> MinuteBar:
    ts_code = str(row.get("ts_code") or row.get("code") or "").strip().upper()
    if not ts_code:
        raise ValueError(f"missing ts_code/code in {source} row")
    return {
        "ts_code": ts_code,
        "time": scalar_to_string(row.get("time")),
        "freq": str(row.get("freq") or freq),
        "open": scalar_to_float(row.get("open"), "open", ts_code),
        "high": scalar_to_float(row.get("high"), "high", ts_code),
        "low": scalar_to_float(row.get("low"), "low", ts_code),
        "close": scalar_to_float(row.get("close"), "close", ts_code),
        "vol": scalar_to_float(row.get("vol"), "vol", ts_code),
        "amount": scalar_to_float(row.get("amount"), "amount", ts_code),
        "source": source,
    }


def normalize_dataframe_rows(dataframe: Any, freq: str, source: str) -> list[MinuteBar]:
    records: list[MinuteBar] = []
    for row in dataframe.to_dict(orient="records"):
        records.append(normalize_row(row, freq, source))
    return records


def parse_bar_time(value: str) -> dt.datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(value[:19], fmt)
        except ValueError:
            continue
    return None


def classify_freshness(latest_time: str, generated_at: dt.datetime) -> str:
    latest_dt = parse_bar_time(latest_time)
    if latest_dt is None:
        return "empty"
    if latest_dt.date() != generated_at.date():
        return "stale"
    market_close_start = generated_at.replace(hour=14, minute=55, second=0, microsecond=0)
    close_dt = generated_at.replace(hour=15, minute=0, second=0, microsecond=0)
    if generated_at >= close_dt and latest_dt >= market_close_start:
        return "same_day_closed"
    lunch_start = generated_at.replace(hour=11, minute=30, second=0, microsecond=0)
    lunch_end = generated_at.replace(hour=13, minute=0, second=0, microsecond=0)
    if lunch_start <= generated_at < lunch_end and latest_dt >= lunch_start:
        return "lunch_break"
    lag_seconds = (generated_at - latest_dt).total_seconds()
    if lag_seconds < 0 and abs(lag_seconds) <= CLOCK_SKEW_TOLERANCE_SECONDS:
        return "clock_skew_or_live"
    if 0 <= lag_seconds <= LIVE_LAG_TOLERANCE_SECONDS:
        return "live"
    return "same_day_lagged"


def empty_source_summary(api: str, error_type: str, error_message: str) -> SourceSummary:
    return {
        "api": api,
        "ok": False,
        "rows": 0,
        "columns": [],
        "first_time": "",
        "latest_time": "",
        "freshness_class": "empty",
        "error_type": error_type,
        "error_message": error_message,
    }


def summarize_source(api: str, dataframe: Any, generated_at: dt.datetime) -> SourceSummary:
    rows = int(len(dataframe))
    columns = [str(column) for column in list(dataframe.columns)]
    if rows == 0:
        return {
            "api": api,
            "ok": True,
            "rows": 0,
            "columns": columns,
            "first_time": "",
            "latest_time": "",
            "freshness_class": "empty",
            "error_type": "",
            "error_message": "",
        }
    time_values = dataframe["time"] if "time" in dataframe.columns else []
    first_time = scalar_to_string(time_values.iloc[0]) if "time" in dataframe.columns else ""
    latest_time = scalar_to_string(time_values.iloc[-1]) if "time" in dataframe.columns else ""
    return {
        "api": api,
        "ok": True,
        "rows": rows,
        "columns": columns,
        "first_time": first_time,
        "latest_time": latest_time,
        "freshness_class": classify_freshness(latest_time, generated_at),
        "error_type": "",
        "error_message": "",
    }


def call_api(pro: Any, api: str, params: dict[str, str], generated_at: dt.datetime) -> tuple[SourceSummary, list[MinuteBar]]:
    try:
        dataframe = getattr(pro, api)(**params)
        summary = summarize_source(api, dataframe, generated_at)
        records = normalize_dataframe_rows(dataframe, params["freq"], api)
        return summary, records
    except Exception as exc:
        summary = empty_source_summary(api, type(exc).__name__, str(exc))
        return summary, []


def build_summary(rt_min_summary: SourceSummary, rt_min_daily_summary: SourceSummary, latest_bars: list[MinuteBar], daily_bars: list[MinuteBar]) -> dict[str, Any]:
    return {
        "capability_id": "minute_price_volume_now",
        "read_only_port_ready": (
            bool(rt_min_summary["ok"])
            and bool(rt_min_daily_summary["ok"])
            and bool(latest_bars)
            and bool(daily_bars)
        ),
        "latest_bar_count": len(latest_bars),
        "daily_bar_count": len(daily_bars),
        "latest_time": rt_min_summary["latest_time"],
        "daily_window": {
            "first_time": rt_min_daily_summary["first_time"],
            "latest_time": rt_min_daily_summary["latest_time"],
        },
        "freshness_class": rt_min_summary["freshness_class"],
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
    }


def build_report(ts_codes: list[str], freq: str) -> AdapterReport:
    generated_at_dt = dt.datetime.now()
    generated_at = generated_at_dt.isoformat(timespec="seconds")
    report_date = generated_at_dt.strftime("%Y%m%d")
    output_path = TRACK_PATH / f"tushare_minute_price_volume_port_{report_date}.json"
    audit_path = TRACK_PATH / f"tushare_minute_price_volume_port_{report_date}.jsonl"
    capability = get_port_capability_by_family(ATOMIC_FAMILY)
    pro = get_tushare_pro()

    rt_min_params = {"ts_code": ",".join(ts_codes), "freq": freq}
    rt_min_summary, latest_bars = call_api(pro, "rt_min", rt_min_params, generated_at_dt)
    time.sleep(0.2)
    rt_min_daily_params = {"ts_code": ts_codes[0], "freq": freq}
    rt_min_daily_summary, daily_bars = call_api(pro, "rt_min_daily", rt_min_daily_params, generated_at_dt)

    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "generated_at_epoch": int(time.time()),
        "capability": capability.to_dict(),
        "source_family": SOURCE_FAMILY,
        "atomic_family": ATOMIC_FAMILY,
        "ts_codes": list(ts_codes),
        "freq": freq,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "constraints": {
            "strategy_inputs_not_changed": True,
            "ai_prompts_not_changed": True,
            "relay_routes_not_changed": True,
            "not_kpl_emotion_replacement": True,
            "not_kpl_theme_replacement": True,
            "not_kpl_socket_replacement": True,
            "price_volume_only": True,
        },
        "rt_min_summary": rt_min_summary,
        "rt_min_daily_summary": rt_min_daily_summary,
        "latest_bars": latest_bars,
        "daily_bars": daily_bars,
        "summary": build_summary(rt_min_summary, rt_min_daily_summary, latest_bars, daily_bars),
        "outputs": {
            "report_json": str(output_path),
            "audit_jsonl": str(audit_path),
        },
    }


def append_audit_row(report: AdapterReport) -> None:
    audit_path = report["outputs"]["audit_jsonl"]
    row = {
        "generated_at": report["generated_at"],
        "generated_at_epoch": report["generated_at_epoch"],
        "capability_id": report["capability"]["capability_id"],
        "source_family": report["source_family"],
        "atomic_family": report["atomic_family"],
        "ts_codes": report["ts_codes"],
        "freq": report["freq"],
        "evidence_only": report["evidence_only"],
        "production_behavior_changed": report["production_behavior_changed"],
        "promotion_use_allowed": report["promotion_use_allowed"],
        "rt_min_summary": report["rt_min_summary"],
        "rt_min_daily_summary": report["rt_min_daily_summary"],
        "summary": report["summary"],
        "report_json": report["outputs"]["report_json"],
    }
    Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def save_report(report: AdapterReport) -> str:
    output_path = report["outputs"]["report_json"]
    ok = safe_json_save(output_path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save Tushare minute price/volume port report: {output_path}")
    append_audit_row(report)
    return output_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    ts_codes = resolve_ts_codes(args)
    report = build_report(ts_codes, str(args.freq))
    output_path = save_report(report)
    summary = report["summary"]
    log(
        "Tushare minute price/volume port evidence saved "
        f"output={output_path} "
        f"read_only_port_ready={summary['read_only_port_ready']} "
        f"latest_bar_count={summary['latest_bar_count']} "
        f"daily_bar_count={summary['daily_bar_count']} "
        f"freshness_class={summary['freshness_class']}",
        module=MODULE,
    )
    print(output_path)
    if not bool(summary["read_only_port_ready"]):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
