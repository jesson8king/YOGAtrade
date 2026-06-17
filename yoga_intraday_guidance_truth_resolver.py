#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Resolve T+0/T+1 read-only truth for intraday guidance records."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from typing import Sequence

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
GUIDANCE_PATH = TRACK_PATH / "intraday_guidance"
TRUTH_PATH = TRACK_PATH / "intraday_guidance_truth"
DAILY_CACHE_PATH = BASE_PATH / "daily_cache"
SCHEMA_VERSION = "intraday_guidance_truth_resolver_v1"

sys.path.insert(0, str(BASE_PATH))

import tata_a_plan_ledger  # noqa: E402
from yoga_relay_market_context import normalize_ts_code  # noqa: E402


JsonObject = dict[str, Any]
PRIMARY_RECORD_KINDS = {"guidance", "silent_control"}
NO_TRADING_FIELDS = {
    "read_only": True,
    "manual_decision_only": True,
    "auto_trade_eligible": False,
    "trading_chain_connected": False,
    "prediction_success_claimed": False,
}
_DAILY_OHLC_CACHE: dict[str, dict[str, JsonObject]] = {}


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Resolve T+0/T+1 truth for intraday guidance records.")
    parser.add_argument("command", choices=("build", "build-window"))
    parser.add_argument("--date", required=False)
    parser.add_argument("--lookback-trade-days", required=False, type=int, default=2)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def today_key() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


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


def guidance_file(trade_date: str) -> Path:
    return GUIDANCE_PATH / f"guidance_{trade_date}.jsonl"


def truth_file(trade_date: str) -> Path:
    return TRUTH_PATH / f"intraday_guidance_truth_{trade_date}.json"


def guidance_trade_dates() -> list[str]:
    dates: list[str] = []
    for path in sorted(GUIDANCE_PATH.glob("guidance_*.jsonl")):
        match = re.fullmatch(r"guidance_(\d{8})\.jsonl", path.name)
        if match:
            dates.append(match.group(1))
    return sorted(set(dates))


def read_guidance_records(trade_date: str) -> list[JsonObject]:
    path = guidance_file(trade_date)
    if not path.exists():
        return []
    rows: list[JsonObject] = []
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            payload = json.loads(line)
            if isinstance(payload, dict):
                rows.append(payload)
    return rows


def known_trade_dates() -> list[str]:
    dates: set[str] = set()
    for path in DAILY_CACHE_PATH.glob("*/daily.csv"):
        dates.add(path.parent.name)
    return sorted(dates)


def next_trade_dates(signal_date: str, count: int) -> list[str]:
    future_dates = [date for date in known_trade_dates() if date > signal_date]
    return future_dates[:count]


def load_daily_ohlc_table(trade_date: str) -> tuple[dict[str, JsonObject] | None, str]:
    csv_path = DAILY_CACHE_PATH / trade_date / "daily.csv"
    if not csv_path.exists():
        return None, f"daily_cache_missing:{artifact_ref(csv_path)}"
    cache_key = str(csv_path)
    cached = _DAILY_OHLC_CACHE.get(cache_key)
    if cached is not None:
        return cached, artifact_ref(csv_path)
    table: dict[str, JsonObject] = {}
    with csv_path.open("r", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            ts_code = normalize_ts_code(row.get("ts_code"))
            table[ts_code] = {
                "trade_date": trade_date,
                "ts_code": ts_code,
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
        return None, f"daily_cache_row_missing:{source}"
    return row, source


def primary_records(records: list[JsonObject]) -> list[JsonObject]:
    return [record for record in records if str(record.get("record_kind") or "") in PRIMARY_RECORD_KINDS]


def supplements_by_guidance_id(records: list[JsonObject]) -> dict[str, JsonObject]:
    mapping: dict[str, JsonObject] = {}
    for record in records:
        if str(record.get("record_kind") or "") != "close_supplement":
            continue
        guidance_id = str(record.get("guidance_id") or "")
        if guidance_id:
            mapping[guidance_id] = record
    return mapping


def unresolved_row(trade_date: str, record: JsonObject, reason: str, truth_status: str) -> JsonObject:
    row: JsonObject = {
        "guidance_id": str(record.get("guidance_id") or ""),
        "trade_date": trade_date,
        "ts_code": normalize_ts_code(record.get("ts_code")),
        "name": str(record.get("name") or ""),
        "record_kind": str(record.get("record_kind") or ""),
        "signal_family": str(record.get("signal_family") or ""),
        "guidance_action": str(record.get("guidance_action") or ""),
        "gate_level": str(record.get("gate_level") or ""),
        "direction": str(record.get("direction") or ""),
        "source_family": str(record.get("source_family") or ""),
        "role": str(record.get("role") or ""),
        "guidance_ts": str(record.get("ts") or ""),
        "entry_price": numeric(record.get("price_at_guidance")),
        "entry_price_source": "intraday_guidance_record",
        "t0_trade_date": trade_date,
        "t1_trade_date": "",
        "t0_close_price": None,
        "t0_close_pct": None,
        "t0_high_price": None,
        "t0_high_pct": None,
        "t0_low_price": None,
        "t0_low_pct": None,
        "t0_after_approx": False,
        "t1_close_price": None,
        "t1_close_pct": None,
        "truth_status": truth_status,
        "unresolved_reason": reason,
        "truth_data_source": "none",
        "truth_data_freshness": "pending",
    }
    row.update(NO_TRADING_FIELDS)
    return row


def resolve_truth_row(
    trade_date: str,
    record: JsonObject,
    supplement: JsonObject | None,
) -> JsonObject:
    entry_price = numeric(record.get("price_at_guidance"))
    if entry_price is None or entry_price <= 0:
        return unresolved_row(trade_date, record, "invalid_or_missing_entry_price", "invalid_entry_price")

    row: JsonObject = {
        "guidance_id": str(record.get("guidance_id") or ""),
        "trade_date": trade_date,
        "ts_code": normalize_ts_code(record.get("ts_code")),
        "name": str(record.get("name") or ""),
        "record_kind": str(record.get("record_kind") or ""),
        "signal_family": str(record.get("signal_family") or ""),
        "guidance_action": str(record.get("guidance_action") or ""),
        "gate_level": str(record.get("gate_level") or ""),
        "direction": str(record.get("direction") or ""),
        "source_family": str(record.get("source_family") or ""),
        "role": str(record.get("role") or ""),
        "guidance_ts": str(record.get("ts") or ""),
        "entry_price": entry_price,
        "entry_price_source": "intraday_guidance_record",
        "t0_trade_date": trade_date,
        "t1_trade_date": "",
        "t0_close_price": None,
        "t0_close_pct": None,
        "t0_high_price": None,
        "t0_high_pct": None,
        "t0_low_price": None,
        "t0_low_pct": None,
        "t0_after_approx": False,
        "t1_close_price": None,
        "t1_close_pct": None,
        "truth_status": "pending_future_daily_cache",
        "unresolved_reason": "",
        "truth_data_source": "daily_cache",
        "truth_data_freshness": "partial",
    }
    row.update(NO_TRADING_FIELDS)

    same_day, same_day_source = load_daily_ohlc(trade_date, row["ts_code"])
    if same_day is not None:
        row["t0_close_price"] = numeric(same_day.get("close"))
        row["t0_close_pct"] = pct_change(entry_price, row["t0_close_price"])
        row["truth_data_source"] = same_day_source
        row["truth_data_freshness"] = "t0_ready_t1_pending"
    else:
        row["unresolved_reason"] = same_day_source

    if supplement is not None:
        row["t0_after_approx"] = bool(supplement.get("t0_after_approx"))
        row["t0_high_price"] = numeric(supplement.get("t0_day_high"))
        row["t0_low_price"] = numeric(supplement.get("t0_day_low"))
        row["t0_high_pct"] = pct_change(entry_price, row["t0_high_price"])
        row["t0_low_pct"] = pct_change(entry_price, row["t0_low_price"])

    future_dates = next_trade_dates(trade_date, 1)
    if not future_dates:
        row["truth_status"] = "pending_future_daily_cache"
        if not row["unresolved_reason"]:
            row["unresolved_reason"] = "no_future_daily_cache"
        return row

    row["t1_trade_date"] = future_dates[0]
    t1_row, t1_source = load_daily_ohlc(future_dates[0], row["ts_code"])
    if t1_row is None:
        row["truth_status"] = "pending_t1_row_or_cache"
        row["unresolved_reason"] = t1_source
        row["truth_data_freshness"] = "t0_ready_t1_pending"
        return row

    row["t1_close_price"] = numeric(t1_row.get("close"))
    row["t1_close_pct"] = pct_change(entry_price, row["t1_close_price"])
    if row["t0_close_price"] is None:
        row["truth_status"] = "partial_t1_only"
        row["unresolved_reason"] = row["unresolved_reason"] or same_day_source
        row["truth_data_freshness"] = "t1_ready_t0_pending"
    else:
        row["truth_status"] = "resolved_t0_t1"
        row["unresolved_reason"] = ""
        row["truth_data_freshness"] = "t0_t1_ready"
    row["truth_data_source"] = f"{same_day_source};{t1_source}"
    return row


def build_summary(trade_date: str, rows: list[JsonObject], source_path: Path) -> JsonObject:
    by_status = {
        status: sum(1 for row in rows if row.get("truth_status") == status)
        for status in sorted({str(row.get("truth_status") or "") for row in rows})
    }
    by_family = {
        family: sum(1 for row in rows if row.get("signal_family") == family)
        for family in sorted({str(row.get("signal_family") or "") for row in rows})
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "project": "YOGA Intraday Guidance",
        "trade_date": trade_date,
        "source_artifact": artifact_ref(source_path),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "record_count": len(rows),
        "resolved_count": sum(1 for row in rows if row.get("truth_status") == "resolved_t0_t1"),
        "pending_count": sum(1 for row in rows if str(row.get("truth_status") or "").startswith("pending")),
        "by_status": by_status,
        "by_signal_family": by_family,
        "rows": rows,
    }


def write_json(path: Path, payload: JsonObject) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_truth(trade_date: str) -> JsonObject:
    source_path = guidance_file(trade_date)
    records = read_guidance_records(trade_date)
    if not records:
        return build_summary(trade_date, [], source_path)
    supplements = supplements_by_guidance_id(records)
    rows = [
        resolve_truth_row(trade_date, record, supplements.get(str(record.get("guidance_id") or "")))
        for record in primary_records(records)
    ]
    return build_summary(trade_date, rows, source_path)


def build_truth_window(anchor_date: str, lookback_trade_days: int, write: bool) -> JsonObject:
    candidate_dates = [date for date in guidance_trade_dates() if date <= anchor_date]
    target_dates = candidate_dates[-lookback_trade_days:]
    summaries: list[JsonObject] = []
    written_paths: list[str] = []
    for trade_date in target_dates:
        payload = build_truth(trade_date)
        summaries.append({
            "trade_date": trade_date,
            "record_count": payload["record_count"],
            "resolved_count": payload["resolved_count"],
            "pending_count": payload["pending_count"],
            "by_status": payload["by_status"],
            "output_path": artifact_ref(truth_file(trade_date)),
        })
        if write:
            output_path = truth_file(trade_date)
            write_json(output_path, payload)
            written_paths.append(artifact_ref(output_path))
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "build-window",
        "anchor_date": anchor_date,
        "lookback_trade_days": lookback_trade_days,
        "target_dates": target_dates,
        "written_paths": written_paths,
        "summaries": summaries,
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    if args.command == "build":
        payload = build_truth(trade_date)
        if args.write:
            write_json(truth_file(trade_date), payload)
            payload["a_plan_ledger_sync"] = tata_a_plan_ledger.sync_intraday_truth_rows(payload["rows"])
    else:
        payload = build_truth_window(trade_date, int(args.lookback_trade_days), bool(args.write))
        if args.write:
            sync_summaries: list[JsonObject] = []
            for summary in payload["summaries"]:
                sync_payload = build_truth(str(summary["trade_date"]))
                sync_summaries.append(
                    {
                        "trade_date": str(summary["trade_date"]),
                        **tata_a_plan_ledger.sync_intraday_truth_rows(sync_payload["rows"]),
                    }
                )
            payload["a_plan_ledger_sync"] = sync_summaries
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
