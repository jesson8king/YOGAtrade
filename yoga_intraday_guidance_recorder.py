#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Record intraday manual-guidance artifacts for truth resolution.

Every guidance produced intraday (pushed or gated) is appended to
``track/intraday_guidance/guidance_{date}.jsonl`` together with silent
control-group snapshots, so that nightly truth resolution can measure
whether intraday guidance carries information value versus doing nothing.

Record kinds:
- ``guidance``: a signal-family guidance row (F1..F6)
- ``silent_control``: fixed-time silent snapshot of the whole universe
  (the control group; ``keep_holding_silent`` / ``keep_watching_silent``)
- ``close_supplement``: 14:58 end-of-day snapshot per guidance row so the
  defense-family truth can approximate post-guidance high/low on T+0
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
GUIDANCE_DIR = TRACK_PATH / "intraday_guidance"
SCHEMA_VERSION = "intraday_guidance_v1"

sys.path.insert(0, str(BASE_PATH))

from yoga_relay_market_context import (  # noqa: E402
    fetch_relay_snapshot_batch,
    normalize_ts_code,
    numeric,
)

JsonObject = dict[str, Any]

SIGNAL_FAMILIES = {
    "F1_hold_defense",
    "F2_hold_realization",
    "F3_hold_deterioration",
    "F4_watch_breakout_confirm",
    "F5_watch_pullback_hold",
    "F6_kpl_phase_escalation",
    "silent_control",
}
DEFENSE_FAMILIES = {"F1_hold_defense", "F2_hold_realization", "F3_hold_deterioration"}
PARTICIPATION_FAMILIES = {"F4_watch_breakout_confirm", "F5_watch_pullback_hold", "F6_kpl_phase_escalation"}
GATE_LEVELS = {"observe", "manual_review", "high_conviction"}
GUIDANCE_ACTIONS = {
    "exit_now_manual",
    "reduce_or_exit",
    "reduce_structural",
    "target_hit_consider_reduce",
    "target_hit_fading_reduce",
    "limit_up_sealing_hold",
    "limit_up_broken_reduce",
    "weakening_reduce_watch",
    "manual_entry_condition_met",
    "breakout_failed_stand_aside",
    "pullback_holding_watch",
    "momentum_lost_drop",
    "kpl_escalated_watch_upgrade",
    "keep_holding_silent",
    "keep_watching_silent",
}

NO_TRADING_FIELDS = {
    "read_only": True,
    "manual_decision_only": True,
    "auto_trade_eligible": False,
    "trading_chain_connected": False,
    "prediction_success_claimed": False,
}


def today_key() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def guidance_path(trade_date: str) -> Path:
    return GUIDANCE_DIR / f"guidance_{trade_date}.jsonl"


def build_guidance_id(trade_date: str, ts_code: str, signal_family: str, now: dt.datetime | None = None) -> str:
    stamp = (now or dt.datetime.now()).strftime("%H%M%S")
    code = normalize_ts_code(ts_code).split(".")[0]
    return f"{trade_date}_{stamp}_{code}_{signal_family}"


class GuidanceRecordError(ValueError):
    pass


def build_guidance_record(
    *,
    trade_date: str,
    ts_code: str,
    name: str,
    role: str,
    source_family: str,
    signal_family: str,
    guidance_action: str,
    gate_level: str,
    direction: str,
    confidence: float | None,
    price_at_guidance: float | None,
    why_now: str,
    why_not_stronger: str = "",
    trigger_price: float | None = None,
    support_price: float | None = None,
    stop_price: float | None = None,
    target_price: float | None = None,
    boundary_sources: list[str] | None = None,
    vwap_at_guidance: float | None = None,
    pct_at_guidance: float | None = None,
    limit_headroom_pct: float | None = None,
    evidence_sources: list[str] | None = None,
    freshness: JsonObject | None = None,
    prior: JsonObject | None = None,
    delivery: JsonObject | None = None,
    now: dt.datetime | None = None,
) -> JsonObject:
    if signal_family not in SIGNAL_FAMILIES:
        raise GuidanceRecordError(f"unknown signal_family: {signal_family}")
    if guidance_action not in GUIDANCE_ACTIONS:
        raise GuidanceRecordError(f"unknown guidance_action: {guidance_action}")
    if gate_level not in GATE_LEVELS:
        raise GuidanceRecordError(f"unknown gate_level: {gate_level}")
    if direction not in {"risk", "bullish", "neutral"}:
        raise GuidanceRecordError(f"unknown direction: {direction}")
    normalized = normalize_ts_code(ts_code)
    if not normalized:
        raise GuidanceRecordError("ts_code required")
    if price_at_guidance is None or price_at_guidance <= 0:
        raise GuidanceRecordError("price_at_guidance must be positive")
    moment = now or dt.datetime.now()
    sources = [str(item) for item in (boundary_sources or [])]
    record: JsonObject = {
        "schema_version": SCHEMA_VERSION,
        "record_kind": "guidance" if signal_family != "silent_control" else "silent_control",
        "guidance_id": build_guidance_id(trade_date, normalized, signal_family, now=moment),
        "ts": moment.isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "ts_code": normalized,
        "name": str(name or ""),
        "role": str(role or ""),
        "source_family": str(source_family or ""),
        "signal_family": signal_family,
        "guidance_action": guidance_action,
        "gate_level": gate_level,
        "direction": direction,
        "confidence": numeric(confidence),
        "price_at_guidance": numeric(price_at_guidance),
        "trigger_price": numeric(trigger_price),
        "support_price": numeric(support_price),
        "stop_price": numeric(stop_price),
        "target_price": numeric(target_price),
        "boundary_sources": sources,
        "boundary_count": len(set(sources)),
        "vwap_at_guidance": numeric(vwap_at_guidance),
        "pct_at_guidance": numeric(pct_at_guidance),
        "limit_headroom_pct": numeric(limit_headroom_pct),
        "evidence_sources": [str(item) for item in (evidence_sources or [])],
        "why_now": str(why_now or ""),
        "why_not_stronger": str(why_not_stronger or ""),
        "freshness": dict(freshness or {}),
        "prior": dict(prior or {}),
        "delivery": dict(delivery or {"pushed": False, "suppressed_reason": "not_attempted"}),
    }
    record.update(NO_TRADING_FIELDS)
    return record


def append_records(records: Sequence[JsonObject], trade_date: str) -> Path:
    path = guidance_path(trade_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return path


def record_guidance(record: JsonObject) -> Path:
    return append_records([record], str(record["trade_date"]))


def read_records(trade_date: str) -> list[JsonObject]:
    path = guidance_path(trade_date)
    if not path.exists():
        return []
    records: list[JsonObject] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                records.append(payload)
    return records


def compute_vwap(snapshot: JsonObject) -> float | None:
    # snapshot units: amount = 万元, volume = 手(100 shares)
    amount = numeric(snapshot.get("amount"))
    volume = numeric(snapshot.get("volume"))
    if amount is None or volume is None or volume <= 0:
        return None
    return round(amount * 100.0 / volume, 4)


def compute_pct(snapshot: JsonObject) -> float | None:
    price = numeric(snapshot.get("price"))
    pre_close = numeric(snapshot.get("pre_close"))
    if price is None or pre_close is None or pre_close <= 0:
        return None
    return round((price - pre_close) / pre_close * 100.0, 4)


def load_universe_items() -> list[JsonObject]:
    from yoga_watch_universe import load_manual_position_universe, load_market_watch_universe

    items: list[JsonObject] = []
    items.extend(load_manual_position_universe())
    for item in load_market_watch_universe():
        if item.get("post_close_evaluation_only") is True:
            continue
        items.append(item)
    return items


def silent_control_records(
    trade_date: str,
    universe_items: Sequence[JsonObject],
    snapshot_rows: Sequence[JsonObject],
    now: dt.datetime | None = None,
) -> list[JsonObject]:
    by_code = {normalize_ts_code(row.get("ts_code") or row.get("code")): row for row in snapshot_rows}
    records: list[JsonObject] = []
    seen: set[str] = set()
    for item in universe_items:
        ts_code = normalize_ts_code(item.get("ts_code") or item.get("code"))
        if not ts_code or ts_code in seen:
            continue
        seen.add(ts_code)
        snapshot = by_code.get(ts_code)
        if not snapshot:
            continue
        price = numeric(snapshot.get("price"))
        if price is None or price <= 0:
            continue
        role = str(item.get("role") or "")
        is_hold = role == "hold"
        records.append(
            build_guidance_record(
                trade_date=trade_date,
                ts_code=ts_code,
                name=str(item.get("name") or snapshot.get("name") or ""),
                role=role or "market_watch",
                source_family=str(item.get("source_family") or ""),
                signal_family="silent_control",
                guidance_action="keep_holding_silent" if is_hold else "keep_watching_silent",
                gate_level="observe",
                direction="neutral",
                confidence=None,
                price_at_guidance=price,
                why_now="fixed_time_silent_control_snapshot",
                vwap_at_guidance=compute_vwap(snapshot),
                pct_at_guidance=compute_pct(snapshot),
                delivery={"pushed": False, "suppressed_reason": "silent_control_never_pushed"},
                now=now,
            )
        )
    return records


def run_silent_snapshot(trade_date: str, write: bool) -> JsonObject:
    items = load_universe_items()
    ts_codes = sorted({normalize_ts_code(item.get("ts_code") or item.get("code")) for item in items if item.get("ts_code") or item.get("code")})
    snapshot_result = fetch_relay_snapshot_batch(ts_codes)
    records = silent_control_records(trade_date, items, snapshot_result.get("rows") or [])
    summary: JsonObject = {
        "command": "silent-snapshot",
        "trade_date": trade_date,
        "universe_count": len(ts_codes),
        "snapshot_status": snapshot_result.get("status"),
        "record_count": len(records),
        "written": False,
    }
    if write and records:
        path = append_records(records, trade_date)
        summary["written"] = True
        summary["path"] = str(path)
    return summary


def close_supplement_records(
    trade_date: str,
    guidance_records: Sequence[JsonObject],
    snapshot_rows: Sequence[JsonObject],
    now: dt.datetime | None = None,
) -> list[JsonObject]:
    by_code = {normalize_ts_code(row.get("ts_code") or row.get("code")): row for row in snapshot_rows}
    moment = now or dt.datetime.now()
    already = {
        str(record.get("guidance_id"))
        for record in guidance_records
        if record.get("record_kind") == "close_supplement"
    }
    records: list[JsonObject] = []
    for record in guidance_records:
        if record.get("record_kind") not in {"guidance", "silent_control"}:
            continue
        guidance_id = str(record.get("guidance_id") or "")
        if not guidance_id or guidance_id in already:
            continue
        snapshot = by_code.get(normalize_ts_code(record.get("ts_code")))
        if not snapshot:
            continue
        supplement: JsonObject = {
            "schema_version": SCHEMA_VERSION,
            "record_kind": "close_supplement",
            "guidance_id": guidance_id,
            "ts": moment.isoformat(timespec="seconds"),
            "trade_date": trade_date,
            "ts_code": normalize_ts_code(record.get("ts_code")),
            # day-level high/low cannot be split around guidance time from a
            # snapshot; truth resolver must treat these as approximations
            "t0_after_approx": True,
            "t0_close_price": numeric(snapshot.get("price")),
            "t0_day_high": numeric(snapshot.get("high")),
            "t0_day_low": numeric(snapshot.get("low")),
        }
        supplement.update(NO_TRADING_FIELDS)
        records.append(supplement)
    return records


def run_close_supplement(trade_date: str, write: bool) -> JsonObject:
    existing = read_records(trade_date)
    ts_codes = sorted(
        {
            normalize_ts_code(record.get("ts_code"))
            for record in existing
            if record.get("record_kind") in {"guidance", "silent_control"}
        }
    )
    summary: JsonObject = {
        "command": "close-supplement",
        "trade_date": trade_date,
        "guidance_record_count": len(existing),
        "distinct_codes": len(ts_codes),
        "record_count": 0,
        "written": False,
    }
    if not ts_codes:
        summary["snapshot_status"] = "skipped_no_records"
        return summary
    snapshot_result = fetch_relay_snapshot_batch([code for code in ts_codes if code])
    records = close_supplement_records(trade_date, existing, snapshot_result.get("rows") or [])
    summary["snapshot_status"] = snapshot_result.get("status")
    summary["record_count"] = len(records)
    if write and records:
        path = append_records(records, trade_date)
        summary["written"] = True
        summary["path"] = str(path)
    return summary


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record intraday guidance artifacts (silent control / close supplement).")
    parser.add_argument("command", choices=("silent-snapshot", "close-supplement"))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    if args.command == "silent-snapshot":
        summary = run_silent_snapshot(trade_date, args.write)
    else:
        summary = run_close_supplement(trade_date, args.write)
    json.dump(summary, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
