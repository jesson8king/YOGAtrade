#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TATA A-plan append-only truth ledger (P0.3 of the A-plan).

Every executable push the A-plan emits goes into this CSV with its T+1/T+2
truth. The ledger is the SINGLE source of evidence for whether the A-plan is
producing positive lift over baseline; nothing else counts.

CLI:
    init                            create empty ledger with header
    backfill --since YYYYMMDD       import pool-overnight entries from existing
                                    high_conviction_truth_resolution_*.json
    append --json '{...}'           append a single row (used by sentinel)
    summarize [--window N]          print 30/90/all-time hit_3pct + stop_2pct
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
LEDGER_PATH = TRACK_PATH / "tata_a_plan_truth_ledger.csv"
INTRADAY_GUIDANCE_PATH = TRACK_PATH / "intraday_guidance"
INTRADAY_TRUTH_PATH = TRACK_PATH / "intraday_guidance_truth"

FIELD_NAMES = [
    "entry_date",
    "ts_code",
    "name",
    "source_family",
    "push_kind",
    "event_key",
    "entry_price",
    "t1_trade_date",
    "t1_high_pct",
    "t1_low_pct",
    "t1_close_pct",
    "t2_trade_date",
    "t2_high_pct",
    "t2_low_pct",
    "t2_close_pct",
    "hit_3pct",
    "stop_2pct",
    "truth_status",
    "generated_at",
]

ALLOWED_PUSH_KINDS = {
    "pool_overnight",          # nightly high-conviction pool entry
    "intraday_f4_entry",       # F4 from kpl_lock_king / three_line
    "intraday_f1_defense",     # F1 hold defense (existing position protection)
}
HIT3_CI95_FLOOR = 0.55
WILSON_Z_95 = 1.959963984540054
INTRADAY_LEDGER_SIGNAL_FAMILIES = {"F1_hold_defense", "F4_watch_breakout_confirm"}
INTRADAY_LEDGER_FINAL_STATUSES = {"resolved_t0_t1", "partial_t1_only"}


def ensure_header() -> None:
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not LEDGER_PATH.exists() or LEDGER_PATH.stat().st_size == 0:
        with LEDGER_PATH.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELD_NAMES)
            writer.writeheader()
        return
    with LEDGER_PATH.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    if fieldnames == FIELD_NAMES:
        return
    _rewrite_rows([_normalize_existing_row(row) for row in rows])


def _coerce_truth_flag(value: Any) -> str:
    if value is True:
        return "1"
    if value is False:
        return "0"
    return ""


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def build_event_key(entry: dict[str, Any]) -> str:
    explicit = _normalize_text(entry.get("event_key"))
    if explicit:
        return explicit
    push_kind = _normalize_text(entry.get("push_kind"))
    entry_date = _normalize_text(entry.get("entry_date"))
    ts_code = _normalize_text(entry.get("ts_code"))
    entry_price = _normalize_text(entry.get("entry_price"))
    if push_kind.startswith("intraday_"):
        generated_at = _normalize_text(entry.get("generated_at"))
        return "::".join(part for part in (push_kind, entry_date, ts_code, generated_at) if part)
    return "::".join(part for part in (push_kind, entry_date, ts_code, entry_price) if part)


def _normalize_existing_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = {field: row.get(field, "") for field in FIELD_NAMES}
    normalized["event_key"] = build_event_key({**row, "event_key": row.get("event_key", "")})
    return normalized


def _rewrite_rows(rows: list[dict[str, Any]]) -> None:
    # Atomic rewrite: write to tmp then rename. ensure_header() calls this
    # during legacy-schema migration; a crash mid-rewrite must not destroy
    # the existing ledger, which is the single source of truth for lift.
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = LEDGER_PATH.with_suffix(LEDGER_PATH.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELD_NAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in FIELD_NAMES})
    os.replace(tmp_path, LEDGER_PATH)


def append_entry(entry: dict[str, Any]) -> None:
    if entry.get("push_kind") not in ALLOWED_PUSH_KINDS:
        raise ValueError(f"push_kind not in {sorted(ALLOWED_PUSH_KINDS)}: {entry.get('push_kind')!r}")
    if not entry.get("entry_date") or not entry.get("ts_code"):
        raise ValueError("entry_date and ts_code are required")
    ensure_header()
    row = {field: entry.get(field, "") for field in FIELD_NAMES}
    row["event_key"] = build_event_key({**entry, "generated_at": row.get("generated_at", "")})
    if not row["generated_at"]:
        row["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        row["event_key"] = build_event_key({**entry, "generated_at": row["generated_at"], "event_key": row["event_key"]})
    if "hit_3pct" in entry and not isinstance(entry["hit_3pct"], str):
        row["hit_3pct"] = _coerce_truth_flag(entry["hit_3pct"])
    if "stop_2pct" in entry and not isinstance(entry["stop_2pct"], str):
        row["stop_2pct"] = _coerce_truth_flag(entry["stop_2pct"])
    with LEDGER_PATH.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELD_NAMES)
        writer.writerow(row)


def read_entries() -> list[dict[str, Any]]:
    if not LEDGER_PATH.exists():
        return []
    ensure_header()
    with LEDGER_PATH.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def backfill_from_truth_resolutions(since_date: str) -> int:
    existing = {
        (r.get("entry_date"), r.get("ts_code"), r.get("push_kind"))
        for r in read_entries()
    }
    files = sorted(glob.glob(str(TRACK_PATH / "high_conviction_truth_resolution_*.json")))
    added = 0
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        trade_date = str(doc.get("trade_date") or doc.get("signal_date") or "")
        if not trade_date or trade_date < since_date:
            continue
        rows = doc.get("rows") or doc.get("candidates") or []
        if not isinstance(rows, list):
            continue
        pool_path = TRACK_PATH / f"high_conviction_pool_{trade_date}.json"
        if not pool_path.exists():
            continue
        try:
            with open(pool_path, "r", encoding="utf-8") as fh:
                pool_payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        pool_codes = {
            str(item.get("ts_code") or item.get("code") or "")
            for item in (pool_payload.get("high_conviction_pool") or [])
            if isinstance(item, dict)
        }
        if not pool_codes:
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            ts_code = str(row.get("ts_code") or "")
            if ts_code not in pool_codes:
                continue
            key = (trade_date, ts_code, "pool_overnight")
            if key in existing:
                continue
            source_families = row.get("source_families")
            if isinstance(source_families, list):
                source_family = ",".join(str(x) for x in source_families) or "pool"
            else:
                source_family = "pool"
            entry = {
                "entry_date": trade_date,
                "ts_code": ts_code,
                "name": row.get("name", ""),
                "source_family": source_family,
                "push_kind": "pool_overnight",
                "entry_price": row.get("entry_price", ""),
                "t1_trade_date": row.get("t1_trade_date", ""),
                "t1_high_pct": row.get("t1_high_pct", ""),
                "t1_low_pct": row.get("t1_low_pct", ""),
                "t1_close_pct": row.get("t1_close_pct", ""),
                "t2_trade_date": row.get("t2_trade_date", ""),
                "t2_high_pct": row.get("t2_high_pct", ""),
                "t2_low_pct": row.get("t2_low_pct", ""),
                "t2_close_pct": row.get("t2_close_pct", ""),
                "hit_3pct": _coerce_truth_flag(row.get("hit_3pct_t1_t2")),
                "stop_2pct": _coerce_truth_flag(row.get("stop_2pct_t1_t2")),
                "truth_status": row.get("truth_status", ""),
                "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            }
            append_entry(entry)
            existing.add(key)
            added += 1
    return added


def _normalize_guidance_push_kind(signal_family: str) -> str | None:
    if signal_family == "F4_watch_breakout_confirm":
        return "intraday_f4_entry"
    if signal_family == "F1_hold_defense":
        return "intraday_f1_defense"
    return None


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _guidance_dates_since(since_date: str) -> list[str]:
    dates: list[str] = []
    for path in sorted(INTRADAY_GUIDANCE_PATH.glob("guidance_*.jsonl")):
        stem = path.stem
        if not stem.startswith("guidance_"):
            continue
        trade_date = stem.split("_")[-1]
        if len(trade_date) == 8 and trade_date >= since_date:
            dates.append(trade_date)
    return dates


def backfill_intraday_pushes(since_date: str) -> dict[str, Any]:
    ensure_header()
    existing_latest = latest_entries_by_event_key(read_entries())
    pending_added = 0
    truth_sync_summary: list[dict[str, Any]] = []
    guidance_dates = _guidance_dates_since(since_date)
    for trade_date in guidance_dates:
        guidance_path = INTRADAY_GUIDANCE_PATH / f"guidance_{trade_date}.jsonl"
        if not guidance_path.exists():
            continue
        with guidance_path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                guidance_id = _normalize_text(row.get("guidance_id"))
                signal_family = _normalize_text(row.get("signal_family"))
                push_kind = _normalize_guidance_push_kind(signal_family)
                if not guidance_id or push_kind is None:
                    continue
                delivery = row.get("delivery")
                if not isinstance(delivery, dict) or not bool(delivery.get("pushed")):
                    continue
                if guidance_id in existing_latest:
                    continue
                append_entry(
                    {
                        "entry_date": trade_date,
                        "ts_code": _normalize_text(row.get("ts_code")),
                        "name": _normalize_text(row.get("name")),
                        "source_family": _normalize_text(row.get("source_family")),
                        "push_kind": push_kind,
                        "event_key": guidance_id,
                        "entry_price": row.get("price_at_guidance", ""),
                        "truth_status": "pending_intraday_guidance_truth",
                    }
                )
                existing_latest[guidance_id] = {"event_key": guidance_id, "truth_status": "pending_intraday_guidance_truth"}
                pending_added += 1
        truth_path = INTRADAY_TRUTH_PATH / f"intraday_guidance_truth_{trade_date}.json"
        truth_payload = _read_json_file(truth_path)
        if truth_payload is None:
            truth_sync_summary.append(
                {
                    "trade_date": trade_date,
                    "truth_file": str(truth_path),
                    "truth_rows_seen": 0,
                    "matched_pending_entries": 0,
                    "appended_count": 0,
                    "skipped_count": 0,
                    "status": "truth_file_missing_or_invalid",
                }
            )
            continue
        rows = truth_payload.get("rows")
        if not isinstance(rows, list):
            truth_sync_summary.append(
                {
                    "trade_date": trade_date,
                    "truth_file": str(truth_path),
                    "truth_rows_seen": 0,
                    "matched_pending_entries": 0,
                    "appended_count": 0,
                    "skipped_count": 0,
                    "status": "truth_rows_missing",
                }
            )
            continue
        audit = sync_intraday_truth_rows(rows)
        truth_sync_summary.append(
            {
                "trade_date": trade_date,
                "truth_file": str(truth_path),
                "truth_rows_seen": len(rows),
                **audit,
                "status": "ok",
            }
        )
    return {
        "since_date": since_date,
        "guidance_dates": guidance_dates,
        "pending_added": pending_added,
        "truth_sync_summary": truth_sync_summary,
    }


def _rolling_slice(entries: list[dict[str, Any]], window: int | None) -> list[dict[str, Any]]:
    if window is None or window <= 0:
        return entries
    sorted_entries = sorted(entries, key=lambda r: r.get("entry_date") or "")
    return sorted_entries[-window:]


def latest_entries_by_event_key(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for row in entries:
        latest[build_event_key(row)] = row
    return latest


def wilson_interval(success_count: int, sample_count: int, z: float = WILSON_Z_95) -> tuple[float | None, float | None]:
    if sample_count <= 0:
        return None, None
    phat = success_count / sample_count
    z2_over_n = (z * z) / sample_count
    denominator = 1.0 + z2_over_n
    center = (phat + z2_over_n / 2.0) / denominator
    margin = (
        z
        * math.sqrt((phat * (1.0 - phat) / sample_count) + ((z * z) / (4.0 * sample_count * sample_count)))
        / denominator
    )
    lower = max(0.0, center - margin)
    upper = min(1.0, center + margin)
    return round(lower, 4), round(upper, 4)


def summarize(window: int | None = None) -> dict[str, Any]:
    entries = read_entries()
    latest_entries = list(latest_entries_by_event_key(entries).values())
    resolved = [r for r in latest_entries if str(r.get("truth_status")) == "resolved"]
    sliced = _rolling_slice(resolved, window)
    n = len(sliced)
    if n == 0:
        return {
            "window": window,
            "n": 0,
            "hit_3pct_rate": None,
            "hit_3pct_ci95_lower": None,
            "hit_3pct_ci95_upper": None,
            "hit_3pct_ci95_floor": HIT3_CI95_FLOOR,
            "hit_3pct_ci95_floor_passed": None,
            "stop_2pct_rate": None,
            "stop_2pct_ci95_lower": None,
            "stop_2pct_ci95_upper": None,
            "total_pushes_logged": len(latest_entries),
            "total_ledger_rows": len(entries),
            "total_resolved": len(resolved),
        }
    hit3 = sum(1 for r in sliced if str(r.get("hit_3pct")) == "1")
    stop2 = sum(1 for r in sliced if str(r.get("stop_2pct")) == "1")
    hit3_lower, hit3_upper = wilson_interval(hit3, n)
    stop2_lower, stop2_upper = wilson_interval(stop2, n)
    return {
        "window": window,
        "n": n,
        "hit_3pct_rate": round(hit3 / n, 4),
        "hit_3pct_ci95_lower": hit3_lower,
        "hit_3pct_ci95_upper": hit3_upper,
        "hit_3pct_ci95_floor": HIT3_CI95_FLOOR,
        "hit_3pct_ci95_floor_passed": bool(hit3_lower is not None and hit3_lower >= HIT3_CI95_FLOOR),
        "stop_2pct_rate": round(stop2 / n, 4),
        "stop_2pct_ci95_lower": stop2_lower,
        "stop_2pct_ci95_upper": stop2_upper,
        "total_pushes_logged": len(latest_entries),
        "total_ledger_rows": len(entries),
        "total_resolved": len(resolved),
    }


def _intraday_hit_stop(entry: dict[str, Any]) -> tuple[str, str]:
    pct_values_for_hit = [
        entry.get("t1_high_pct"),
        entry.get("t1_close_pct"),
        entry.get("t2_close_pct"),
    ]
    pct_values_for_stop = [
        entry.get("t1_low_pct"),
        entry.get("t1_close_pct"),
        entry.get("t2_close_pct"),
    ]
    hit = any(isinstance(value, (int, float)) and float(value) >= 3.0 for value in pct_values_for_hit)
    stop = any(isinstance(value, (int, float)) and float(value) <= -2.0 for value in pct_values_for_stop)
    return _coerce_truth_flag(hit), _coerce_truth_flag(stop)


def sync_intraday_truth_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    entries = read_entries()
    latest = latest_entries_by_event_key(entries)
    audit = {
        "rows_seen": len(rows),
        "matched_pending_entries": 0,
        "appended_count": 0,
        "skipped_count": 0,
    }
    for row in rows:
        guidance_id = _normalize_text(row.get("guidance_id"))
        signal_family = _normalize_text(row.get("signal_family"))
        truth_status = _normalize_text(row.get("truth_status"))
        if not guidance_id or signal_family not in INTRADAY_LEDGER_SIGNAL_FAMILIES:
            audit["skipped_count"] += 1
            continue
        latest_entry = latest.get(guidance_id)
        if latest_entry is None:
            audit["skipped_count"] += 1
            continue
        if _normalize_text(latest_entry.get("truth_status")) != "pending_intraday_guidance_truth":
            audit["skipped_count"] += 1
            continue
        if truth_status not in INTRADAY_LEDGER_FINAL_STATUSES:
            audit["skipped_count"] += 1
            continue
        audit["matched_pending_entries"] += 1
        resolved_entry = dict(latest_entry)
        resolved_entry["event_key"] = guidance_id
        resolved_entry["t1_trade_date"] = row.get("trade_date", "")
        resolved_entry["t1_high_pct"] = row.get("t0_high_pct", "")
        resolved_entry["t1_low_pct"] = row.get("t0_low_pct", "")
        resolved_entry["t1_close_pct"] = row.get("t0_close_pct", "")
        resolved_entry["t2_trade_date"] = row.get("t1_trade_date", "")
        resolved_entry["t2_high_pct"] = ""
        resolved_entry["t2_low_pct"] = ""
        resolved_entry["t2_close_pct"] = row.get("t1_close_pct", "")
        resolved_entry["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        if signal_family == "F4_watch_breakout_confirm":
            resolved_entry["truth_status"] = "resolved"
            resolved_entry["hit_3pct"], resolved_entry["stop_2pct"] = _intraday_hit_stop(resolved_entry)
        else:
            resolved_entry["truth_status"] = "resolved_protective"
            resolved_entry["hit_3pct"] = ""
            resolved_entry["stop_2pct"] = _coerce_truth_flag(
                isinstance(row.get("t0_low_pct"), (int, float)) and float(row["t0_low_pct"]) <= -2.0
            )
        append_entry(resolved_entry)
        latest[guidance_id] = resolved_entry
        audit["appended_count"] += 1
    return audit


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TATA A-plan truth ledger.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    p_back = sub.add_parser("backfill")
    p_back.add_argument("--since", required=True, help="YYYYMMDD")
    p_back_intraday = sub.add_parser("backfill-intraday")
    p_back_intraday.add_argument("--since", required=True, help="YYYYMMDD")
    p_sum = sub.add_parser("summarize")
    p_sum.add_argument("--window", type=int, default=None)
    p_app = sub.add_parser("append")
    p_app.add_argument("--json", required=True, help="JSON entry as string")
    return parser.parse_args(list(argv))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.cmd == "init":
        ensure_header()
        print(f"ledger ready at {LEDGER_PATH}")
        return 0
    if args.cmd == "backfill":
        added = backfill_from_truth_resolutions(args.since)
        print(f"backfilled {added} rows into {LEDGER_PATH}")
        return 0
    if args.cmd == "backfill-intraday":
        payload = backfill_intraday_pushes(args.since)
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0
    if args.cmd == "summarize":
        result = summarize(args.window)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0
    if args.cmd == "append":
        entry = json.loads(args.json)
        append_entry(entry)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
