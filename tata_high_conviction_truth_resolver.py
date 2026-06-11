#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Resolve read-only T+1/T+2 truth for all TATA high-conviction registry candidates.

Truth is resolved for every registry candidate (not only pool members) so that
signal-family hit rates can accumulate even while the pool is empty.
Pool membership is recorded per row via ``in_pool``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
DAILY_CACHE_PATH = BASE_PATH / "daily_cache"
SCHEMA_VERSION = "tata_high_conviction_truth_resolver_v2"
PROJECT_NAME = "TATA High-Conviction Engine"

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import normalize_code
from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json
from tata_high_conviction_contracts import validate_no_trading_payload


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Resolve read-only T+1/T+2 truth for TATA high-conviction registry.")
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


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        return {}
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


def file_sha256(path: Path) -> str:
    if not path.exists():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def numeric(value: object) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def pct_change(base: float | None, value: float | None) -> float | None:
    if base is None or value is None or base <= 0:
        return None
    return round((value - base) / base * 100.0, 4)


def known_trade_dates() -> list[str]:
    # Only dates backed by daily_cache OHLC count: sbvb pkl / port summary
    # artifacts also exist on weekends, which previously pushed T1/T2 onto
    # non-trading days and made every Friday signal resolve as missing_data.
    dates: set[str] = set()
    for path in sorted(DAILY_CACHE_PATH.glob("*/daily.csv")):
        dates.add(path.parent.name)
    return sorted(dates)


def next_trade_dates(signal_date: str, count: int) -> list[str]:
    dates = known_trade_dates()
    future_dates = [date for date in dates if date > signal_date]
    return future_dates[:count]


_DAILY_OHLC_CACHE: dict[str, dict[str, JsonObject]] = {}


def load_daily_ohlc_table(trade_date: str) -> tuple[dict[str, JsonObject] | None, str]:
    csv_path = DAILY_CACHE_PATH / trade_date / "daily.csv"
    if not csv_path.exists():
        return None, f"postclose_daily_ohlc_missing:{artifact_ref(csv_path)}"
    cache_key = str(csv_path)
    cached = _DAILY_OHLC_CACHE.get(cache_key)
    if cached is not None:
        return cached, artifact_ref(csv_path)
    import csv

    table: dict[str, JsonObject] = {}
    # utf-8-sig: daily.csv may carry a BOM, which would corrupt the first fieldname
    with csv_path.open("r", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            row_ts_code = normalize_ts_code(row.get("ts_code"))
            table[row_ts_code] = {
                "trade_date": trade_date,
                "ts_code": row_ts_code,
                "open": numeric(row.get("open")),
                "high": numeric(row.get("high")),
                "low": numeric(row.get("low")),
                "close": numeric(row.get("close")),
                "pre_close": numeric(row.get("pre_close")),
            }
    _DAILY_OHLC_CACHE[cache_key] = table
    return table, artifact_ref(csv_path)


def load_daily_ohlc(trade_date: str, ts_code: str) -> tuple[JsonObject | None, str]:
    table, source = load_daily_ohlc_table(trade_date)
    if table is None:
        return None, source
    row = table.get(normalize_ts_code(ts_code))
    if row is None:
        return None, f"postclose_daily_ohlc_row_missing:{source}"
    return row, source


def empty_pool_row(signal_date: str) -> JsonObject:
    return {
        "registry_row_id": "",
        "candidate_key": "empty_pool",
        "in_pool": False,
        "source_families": [],
        "signal_date": signal_date,
        "t1_trade_date": "",
        "t2_trade_date": "",
        "entry_reference_policy": "no_entry_empty_high_conviction_pool",
        "entry_price": None,
        "entry_price_source": "postclose_daily_ohlc",
        "t1_high_pct": None,
        "t1_low_pct": None,
        "t1_close_pct": None,
        "t2_high_pct": None,
        "t2_low_pct": None,
        "t2_close_pct": None,
        "max_high_pct_t1_t2": None,
        "max_drawdown_pct_t1_t2": None,
        "hit_3pct_t1_t2": False,
        "hit_5pct_t1_t2": False,
        "stop_2pct_t1_t2": False,
        "truth_status": "empty_pool",
        "unresolved_reason": "registry_candidates_empty",
        "truth_data_source": "none",
        "truth_data_freshness": "not_applicable",
        "prediction_success_claimed": False,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
    }


def registry_error_row(signal_date: str, truth_status: str, reason: str) -> JsonObject:
    return {
        "registry_row_id": "",
        "candidate_key": truth_status,
        "in_pool": False,
        "source_families": [],
        "signal_date": signal_date,
        "t1_trade_date": "",
        "t2_trade_date": "",
        "entry_reference_policy": "registry_validation_failed_no_measurement",
        "entry_price": None,
        "entry_price_source": "postclose_daily_ohlc",
        "t1_high_pct": None,
        "t1_low_pct": None,
        "t1_close_pct": None,
        "t2_high_pct": None,
        "t2_low_pct": None,
        "t2_close_pct": None,
        "max_high_pct_t1_t2": None,
        "max_drawdown_pct_t1_t2": None,
        "hit_3pct_t1_t2": False,
        "hit_5pct_t1_t2": False,
        "stop_2pct_t1_t2": False,
        "truth_status": truth_status,
        "unresolved_reason": reason,
        "truth_data_source": "none",
        "truth_data_freshness": "not_applicable",
        "prediction_success_claimed": False,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
    }


def validate_registry(registry_path: Path, registry: JsonObject, signal_date: str) -> tuple[str, str]:
    if not registry_path.exists():
        return "registry_missing", f"registry file missing: {artifact_ref(registry_path)}"
    if registry.get("schema_version") != "tata_high_conviction_candidate_registry_v1":
        return "registry_invalid", f"unsupported registry schema: {registry.get('schema_version')}"
    if registry.get("trade_date") != signal_date:
        return "registry_date_mismatch", f"registry trade_date={registry.get('trade_date')} signal_date={signal_date}"
    if not isinstance(registry.get("high_conviction_pool"), list):
        return "registry_invalid", "high_conviction_pool must be list"
    if not isinstance(registry.get("candidates"), list):
        return "registry_invalid", "candidates must be list"
    return "ok", ""


def resolve_candidate(signal_date: str, candidate: JsonObject, trade_dates: list[str], in_pool: bool) -> JsonObject:
    ts_code = normalize_ts_code(candidate.get("ts_code") or candidate.get("code"))
    code = normalize_code(ts_code)
    t1_date = trade_dates[0] if len(trade_dates) >= 1 else ""
    t2_date = trade_dates[1] if len(trade_dates) >= 2 else ""
    base = {
        "registry_row_id": "",
        "candidate_key": f"{signal_date}:{code}",
        "code": code,
        "ts_code": ts_code,
        "name": str(candidate.get("name", "")),
        "in_pool": in_pool,
        "source_families": list(candidate.get("source_families", [])) if isinstance(candidate.get("source_families"), list) else [],
        "signal_date": signal_date,
        "t1_trade_date": t1_date,
        "t2_trade_date": t2_date,
        "entry_reference_policy": "t1_open_for_measurement_only",
        "entry_price": None,
        "entry_price_source": "postclose_daily_ohlc",
        "t1_high_pct": None,
        "t1_low_pct": None,
        "t1_close_pct": None,
        "t2_high_pct": None,
        "t2_low_pct": None,
        "t2_close_pct": None,
        "max_high_pct_t1_t2": None,
        "max_drawdown_pct_t1_t2": None,
        "hit_3pct_t1_t2": False,
        "hit_5pct_t1_t2": False,
        "stop_2pct_t1_t2": False,
        "truth_status": "missing_data",
        "unresolved_reason": "",
        "truth_data_source": "postclose_daily_ohlc",
        "truth_data_freshness": "missing",
        "prediction_success_claimed": False,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
    }
    if not t1_date:
        base["truth_status"] = "pending_t1"
        base["unresolved_reason"] = "t1_trade_date_not_known"
        return base
    t1_row, t1_source = load_daily_ohlc(t1_date, ts_code)
    if t1_row is None:
        base["truth_status"] = "missing_data"
        base["unresolved_reason"] = t1_source
        return base
    entry_price = numeric(t1_row.get("open"))
    base["entry_price"] = entry_price
    base["t1_high_pct"] = pct_change(entry_price, numeric(t1_row.get("high")))
    base["t1_low_pct"] = pct_change(entry_price, numeric(t1_row.get("low")))
    base["t1_close_pct"] = pct_change(entry_price, numeric(t1_row.get("close")))
    if not t2_date:
        base["truth_status"] = "pending_t2"
        base["truth_data_freshness"] = "t1_only"
        base["unresolved_reason"] = "t2_trade_date_not_known"
        return base
    t2_row, t2_source = load_daily_ohlc(t2_date, ts_code)
    if t2_row is None:
        base["truth_status"] = "missing_data"
        base["truth_data_freshness"] = "t1_only"
        base["unresolved_reason"] = t2_source
        return base
    base["t2_high_pct"] = pct_change(entry_price, numeric(t2_row.get("high")))
    base["t2_low_pct"] = pct_change(entry_price, numeric(t2_row.get("low")))
    base["t2_close_pct"] = pct_change(entry_price, numeric(t2_row.get("close")))
    high_values = [value for value in (base["t1_high_pct"], base["t2_high_pct"]) if isinstance(value, float)]
    low_values = [value for value in (base["t1_low_pct"], base["t2_low_pct"]) if isinstance(value, float)]
    base["max_high_pct_t1_t2"] = max(high_values) if high_values else None
    base["max_drawdown_pct_t1_t2"] = min(low_values) if low_values else None
    max_high = numeric(base["max_high_pct_t1_t2"])
    max_drawdown = numeric(base["max_drawdown_pct_t1_t2"])
    base["hit_3pct_t1_t2"] = bool(max_high is not None and max_high >= 3.0)
    base["hit_5pct_t1_t2"] = bool(max_high is not None and max_high >= 5.0)
    base["stop_2pct_t1_t2"] = bool(max_drawdown is not None and max_drawdown <= -2.0)
    base["truth_status"] = "resolved"
    base["truth_data_freshness"] = "complete_t1_t2"
    base["unresolved_reason"] = ""
    base["truth_data_sources"] = sorted({t1_source, t2_source})
    return base


def build_payload(signal_date: str) -> JsonObject:
    registry_path = TRACK_PATH / f"high_conviction_candidate_registry_{signal_date}.json"
    registry = read_json(registry_path)
    registry_status, registry_error = validate_registry(registry_path, registry, signal_date)
    # The authoritative pool is the pool artifact (truth-gated, v2); the
    # registry's internal preview uses legacy engineering gates and stays as
    # fallback only.
    pool_artifact_path = TRACK_PATH / f"high_conviction_pool_{signal_date}.json"
    pool_artifact = read_json(pool_artifact_path)
    if registry_status == "ok" and isinstance(pool_artifact.get("high_conviction_pool"), list):
        pool = pool_artifact["high_conviction_pool"]
        in_pool_source = artifact_ref(pool_artifact_path)
    elif registry_status == "ok" and isinstance(registry.get("high_conviction_pool"), list):
        pool = registry["high_conviction_pool"]
        in_pool_source = "registry_preview_fallback"
    else:
        pool = []
        in_pool_source = "none"
    candidates = registry.get("candidates") if registry_status == "ok" and isinstance(registry.get("candidates"), list) else []
    pool_ts_codes = {
        normalize_ts_code(item.get("ts_code") or item.get("code"))
        for item in pool
        if isinstance(item, dict)
    }
    trade_dates = next_trade_dates(signal_date, 2)
    candidate_rows = [
        resolve_candidate(
            signal_date,
            candidate,
            trade_dates,
            normalize_ts_code(candidate.get("ts_code") or candidate.get("code")) in pool_ts_codes,
        )
        for candidate in candidates
        if isinstance(candidate, dict)
    ]
    if registry_status != "ok":
        rows = [registry_error_row(signal_date, registry_status, registry_error)]
    elif not candidate_rows:
        rows = [empty_pool_row(signal_date)]
    else:
        rows = candidate_rows
    status_counts: dict[str, int] = {}
    for row in rows:
        status = str(row.get("truth_status", "unknown"))
        status_counts[status] = status_counts.get(status, 0) + 1
    resolved_rows = [row for row in rows if str(row.get("truth_status")) == "resolved"]
    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "input_registry_path": artifact_ref(registry_path),
        "input_registry_hash": file_sha256(registry_path),
        "data_policy": {
            "uses_postclose_daily_only": True,
            "uses_tushare_minute": False,
            "uses_relay_5min": False,
            "uses_data_harbor_for_truth": False,
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "summary": {
            "registry_candidate_count": len(registry.get("candidates", [])) if isinstance(registry.get("candidates"), list) else 0,
            "registry_validation_status": registry_status,
            "registry_validation_error": registry_error,
            "pool_candidate_count": len(pool),
            "in_pool_source": in_pool_source,
            "candidate_row_count": len(candidate_rows),
            "in_pool_row_count": sum(1 for row in candidate_rows if row.get("in_pool") is True),
            "resolved_count": len(resolved_rows),
            "pending_count": sum(1 for row in rows if str(row.get("truth_status", "")).startswith("pending")),
            "missing_data_count": sum(1 for row in rows if str(row.get("truth_status")) == "missing_data"),
            "empty_pool_count": sum(1 for row in rows if str(row.get("truth_status")) == "empty_pool"),
            "status_counts": dict(sorted(status_counts.items())),
            "prediction_success_claimed": False,
        },
        "rows": rows,
    }


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    signal_date = str(payload["signal_date"])
    dated_path = TRACK_PATH / f"high_conviction_truth_resolution_{signal_date}.json"
    latest_path = TRACK_PATH / "high_conviction_truth_resolution_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    signal_date = normalize_date(args.date or "today")
    payload = build_payload(signal_date)
    if args.write:
        payload["written_paths"] = write_payload(payload)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
