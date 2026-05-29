#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtest next-day minute confirmation for read-only KPL combo candidates."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_minute_confirmation_backtest_v1"

sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_HISTORY, KaipanlaClient
from jaeger_core import is_trading_day


OUTCOME_METRIC_SCOPE = "target_day_intraday_extreme_not_entry_return"


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest read-only KPL next-day minute confirmation.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--input", required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--top-per-group", type=int, default=1)
    parser.add_argument("--limit-events", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args(list(argv))


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")
        temp_name = file_obj.name
    os.chmod(temp_name, 0o644)
    Path(temp_name).replace(path)


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def get_client() -> KaipanlaClient:
    client = getattr(get_client, "_client", None)
    if isinstance(client, KaipanlaClient):
        return client
    created = KaipanlaClient(str(BASE_PATH / "config.json"))
    setattr(get_client, "_client", created)
    return created


def trend_cache_path(code: str, date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"stock_trend_hist_{code}_{date_key}.json"


def fetch_stock_trend_history(code: str, date_key: str, force: bool) -> tuple[dict[str, Any], Path]:
    path = trend_cache_path(code, date_key)
    if path.exists() and not force:
        return (read_json(path), path)
    payload = get_client()._request(  # noqa: SLF001
        HOST_HISTORY,
        {"a": "GetStockTrend", "apiv": "w41", "c": "StockL2History", "StockID": code, "Day": date_key},
        cache_key=None,
        cache_ttl=0,
    )
    data = payload if isinstance(payload, dict) else {}
    if data:
        write_json(path, data)
    time.sleep(0.12)
    return (data, path)


def select_candidate_events(events: list[dict[str, Any]], top_per_group: int, limit_events: int) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for event in events:
        if event.get("event_type") != "combo_strong_sector_next_auction_positive":
            continue
        key = (str(event.get("date", "")), str(event.get("source_sector", "")))
        groups.setdefault(key, []).append(event)
    selected: list[dict[str, Any]] = []
    for key in sorted(groups):
        groups[key].sort(key=lambda event: event_auction_score(event), reverse=True)
        selected.extend(groups[key][:top_per_group])
    if limit_events > 0:
        return selected[:limit_events]
    return selected


def event_auction_score(event: dict[str, Any]) -> float:
    evidence = event.get("evidence")
    if not isinstance(evidence, dict):
        return 0.0
    return float_value(evidence.get("auction_score"))


def trend_rows(payload: dict[str, Any]) -> list[list[Any]]:
    rows = payload.get("trend", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, list) and len(row) >= 3]


def pct(price: float, preclose: float) -> float:
    if preclose <= 0.0:
        return 0.0
    return round((price / preclose - 1.0) * 100.0, 4)


def minute_window_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    rows = trend_rows(payload)
    preclose = float_value(payload.get("preclose_px"))
    begin_px = float_value(payload.get("begin_px"))
    window = [row for row in rows if "09:31" <= str(row[0]) <= "09:45"]
    if preclose <= 0.0 or not window:
        return {"ready": False, "reason": "missing_preclose_or_window"}
    prices = [float_value(row[1]) for row in window]
    avgs = [float_value(row[2]) for row in window]
    last_price = prices[-1]
    last_avg = avgs[-1]
    open_pct = pct(begin_px, preclose)
    close_0945_pct = pct(last_price, preclose)
    min_pct = pct(min(prices), preclose)
    max_pct = pct(max(prices), preclose)
    avg_support_count = sum(1 for price_value, avg_value in zip(prices, avgs) if avg_value <= 0.0 or price_value >= avg_value)
    avg_support_ratio = round(avg_support_count / max(len(prices), 1), 4)
    return {
        "ready": True,
        "reason": "",
        "preclose_px": preclose,
        "begin_px": begin_px,
        "open_pct": open_pct,
        "close_0945_pct": close_0945_pct,
        "min_0931_0945_pct": min_pct,
        "max_0931_0945_pct": max_pct,
        "last_price_0945": last_price,
        "last_avg_0945": last_avg,
        "avg_support_ratio": avg_support_ratio,
        "window_points": len(window),
    }


def minute_confirmed(metrics: dict[str, Any], auction_pct: float) -> tuple[bool, str]:
    if not metrics.get("ready"):
        return (False, str(metrics.get("reason", "minute_metrics_not_ready")))
    close_pct = float_value(metrics.get("close_0945_pct"))
    min_pct = float_value(metrics.get("min_0931_0945_pct"))
    avg_support = float_value(metrics.get("avg_support_ratio"))
    if close_pct >= max(2.0, auction_pct - 2.0) and min_pct >= max(-3.0, auction_pct - 5.0) and avg_support >= 0.5:
        return (True, "minute_0931_0945_confirmed")
    return (False, "minute_0931_0945_not_confirmed")


def minute_lock_confirmed(metrics: dict[str, Any]) -> tuple[bool, str]:
    if not metrics.get("ready"):
        return (False, str(metrics.get("reason", "minute_metrics_not_ready")))
    min_pct = float_value(metrics.get("min_0931_0945_pct"))
    avg_support = float_value(metrics.get("avg_support_ratio"))
    if min_pct >= 8.0 and avg_support >= 0.5:
        return (True, "minute_0931_0945_lock_confirmed")
    return (False, "minute_0931_0945_lock_not_confirmed")


def next_date_validation_status(next_date: str) -> str:
    if not next_date:
        return "missing_next_date"
    return "valid_trading_day" if is_trading_day(next_date) else "invalid_non_trading_day"


def full_day_outcome(payload: dict[str, Any]) -> dict[str, Any]:
    rows = trend_rows(payload)
    preclose = float_value(payload.get("preclose_px"))
    hprice = float_value(payload.get("hprice"))
    if preclose <= 0.0 or not rows:
        return {"ready": False, "reason": "missing_preclose_or_trend"}
    prices = [float_value(row[1]) for row in rows]
    last_price = float_value(rows[-1][1])
    high_price = max([hprice] + prices) if hprice > 0.0 else max(prices)
    low_price = min(prices)
    high_pct = pct(high_price, preclose)
    low_pct = pct(low_price, preclose)
    final_pct = pct(last_price, preclose)
    return {
        "ready": True,
        "reason": "",
        "high_pct": high_pct,
        "low_pct": low_pct,
        "final_pct": final_pct,
        "next_day_max_high_pct": high_pct,
        "next_day_max_drawdown_pct": low_pct,
        "hit_3pct": high_pct >= 3.0,
        "hit_5pct": high_pct >= 5.0,
        "hit_8pct": high_pct >= 8.0,
        "stop_2pct": low_pct <= -2.0,
        "full_day_limit_touch": high_pct >= 9.7,
        "final_ge_8": final_pct >= 8.0,
        "final_limit_like": final_pct >= 9.7,
    }


def stock_hit(event: dict[str, Any]) -> bool:
    return str(event.get("verdict", "")) == "hit"


def build_minute_event(event: dict[str, Any], force: bool) -> dict[str, Any]:
    code = str(event.get("code", ""))
    next_date = str(event.get("next_date", ""))
    validation_status = next_date_validation_status(next_date)
    trend, path = fetch_stock_trend_history(code, next_date, force)
    errcode = str(trend.get("errcode", trend.get("ErrCode", ""))) if trend else ""
    metrics = minute_window_metrics(trend)
    auction = event.get("evidence", {})
    auction_pct = float_value(auction.get("auction_pct")) if isinstance(auction, dict) else 0.0
    confirmed, reason = minute_confirmed(metrics, auction_pct)
    lock_confirmed, lock_reason = minute_lock_confirmed(metrics)
    trend_outcome = full_day_outcome(trend)
    return {
        "event_type": "combo_strong_sector_next_auction_positive_minute_confirm",
        "date": str(event.get("date", "")),
        "next_date": next_date,
        "next_date_validation_status": validation_status,
        "code": code,
        "name": str(event.get("name", "")),
        "source_sector": str(event.get("source_sector", "")),
        "trend_path": str(path),
        "trend_ready": bool(metrics.get("ready")),
        "trend_errcode": errcode,
        "minute_confirmed": confirmed,
        "minute_reason": reason,
        "minute_lock_confirmed": lock_confirmed,
        "minute_lock_reason": lock_reason,
        "minute_metrics": metrics,
        "trend_outcome": trend_outcome,
        "auction_evidence": auction,
        "outcome": event.get("outcome", {}),
        "original_verdict": str(event.get("verdict", "")),
        "verdict": "hit" if lock_confirmed and bool(trend_outcome.get("full_day_limit_touch")) else "miss",
    }


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    ready = [event for event in events if event.get("trend_ready")]
    confirmed = [event for event in ready if event.get("minute_confirmed")]
    hits = [event for event in confirmed if event.get("original_verdict") == "hit"]
    lock_confirmed = [event for event in ready if event.get("minute_lock_confirmed")]
    full_day_limit = [event for event in ready if event.get("trend_outcome", {}).get("full_day_limit_touch")]
    lock_full_day_limit = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("full_day_limit_touch")]
    lock_final_ge_8 = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("final_ge_8")]
    lock_final_limit_like = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("final_limit_like")]
    lock_hit_3pct = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("hit_3pct")]
    lock_hit_5pct = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("hit_5pct")]
    lock_stop_2pct = [event for event in lock_confirmed if event.get("trend_outcome", {}).get("stop_2pct")]
    not_lock = [event for event in ready if not event.get("minute_lock_confirmed")]
    not_lock_full_day_limit = [event for event in not_lock if event.get("trend_outcome", {}).get("full_day_limit_touch")]
    not_lock_final_ge_8 = [event for event in not_lock if event.get("trend_outcome", {}).get("final_ge_8")]
    not_lock_hit_3pct = [event for event in not_lock if event.get("trend_outcome", {}).get("hit_3pct")]
    not_lock_hit_5pct = [event for event in not_lock if event.get("trend_outcome", {}).get("hit_5pct")]
    not_lock_stop_2pct = [event for event in not_lock if event.get("trend_outcome", {}).get("stop_2pct")]
    lock_high_values = [
        float_value(event.get("trend_outcome", {}).get("next_day_max_high_pct"))
        for event in lock_confirmed
        if event.get("trend_outcome", {}).get("next_day_max_high_pct") is not None
    ]
    lock_drawdown_values = [
        float_value(event.get("trend_outcome", {}).get("next_day_max_drawdown_pct"))
        for event in lock_confirmed
        if event.get("trend_outcome", {}).get("next_day_max_drawdown_pct") is not None
    ]
    return {
        "total_candidates": len(events),
        "trend_ready": len(ready),
        "minute_confirmed": len(confirmed),
        "minute_confirmed_hit": len(hits),
        "minute_lock_confirmed": len(lock_confirmed),
        "full_day_limit_touch": len(full_day_limit),
        "minute_lock_full_day_limit_touch": len(lock_full_day_limit),
        "minute_lock_final_ge_8": len(lock_final_ge_8),
        "minute_lock_final_limit_like": len(lock_final_limit_like),
        "minute_lock_hit_3pct": len(lock_hit_3pct),
        "minute_lock_hit_5pct": len(lock_hit_5pct),
        "minute_lock_stop_2pct": len(lock_stop_2pct),
        "non_minute_lock_count": len(not_lock),
        "non_minute_lock_full_day_limit_touch": len(not_lock_full_day_limit),
        "non_minute_lock_final_ge_8": len(not_lock_final_ge_8),
        "non_minute_lock_hit_3pct": len(not_lock_hit_3pct),
        "non_minute_lock_hit_5pct": len(not_lock_hit_5pct),
        "non_minute_lock_stop_2pct": len(not_lock_stop_2pct),
        "trend_ready_rate": round(len(ready) / max(len(events), 1), 4),
        "minute_confirm_rate_on_ready": round(len(confirmed) / max(len(ready), 1), 4),
        "hit_rate_on_minute_confirmed": round(len(hits) / max(len(confirmed), 1), 4),
        "full_day_limit_rate_on_ready": round(len(full_day_limit) / max(len(ready), 1), 4),
        "minute_lock_rate_on_ready": round(len(lock_confirmed) / max(len(ready), 1), 4),
        "full_day_limit_rate_on_minute_lock": round(len(lock_full_day_limit) / max(len(lock_confirmed), 1), 4),
        "final_ge_8_rate_on_minute_lock": round(len(lock_final_ge_8) / max(len(lock_confirmed), 1), 4),
        "final_limit_like_rate_on_minute_lock": round(len(lock_final_limit_like) / max(len(lock_confirmed), 1), 4),
        "hit_3pct_rate_on_minute_lock": round(len(lock_hit_3pct) / max(len(lock_confirmed), 1), 4),
        "hit_5pct_rate_on_minute_lock": round(len(lock_hit_5pct) / max(len(lock_confirmed), 1), 4),
        "stop_2pct_rate_on_minute_lock": round(len(lock_stop_2pct) / max(len(lock_confirmed), 1), 4),
        "full_day_limit_rate_on_non_minute_lock": round(len(not_lock_full_day_limit) / max(len(not_lock), 1), 4),
        "final_ge_8_rate_on_non_minute_lock": round(len(not_lock_final_ge_8) / max(len(not_lock), 1), 4),
        "hit_3pct_rate_on_non_minute_lock": round(len(not_lock_hit_3pct) / max(len(not_lock), 1), 4),
        "hit_5pct_rate_on_non_minute_lock": round(len(not_lock_hit_5pct) / max(len(not_lock), 1), 4),
        "stop_2pct_rate_on_non_minute_lock": round(len(not_lock_stop_2pct) / max(len(not_lock), 1), 4),
        "avg_next_day_max_high_pct_on_minute_lock": round(sum(lock_high_values) / len(lock_high_values), 4)
        if lock_high_values
        else None,
        "avg_next_day_max_drawdown_pct_on_minute_lock": round(sum(lock_drawdown_values) / len(lock_drawdown_values), 4)
        if lock_drawdown_values
        else None,
        "raw_hit_rate": round(sum(1 for event in events if event.get("original_verdict") == "hit") / max(len(events), 1), 4),
    }


def output_path(input_path: Path, top_per_group: int) -> Path:
    suffix = input_path.stem.replace("key_sample_backtest_", "")
    return KAIPANLA_TRACK_PATH / f"minute_confirmation_backtest_top{top_per_group}_{suffix}.json"


def build_payload(input_path: Path, top_per_group: int, limit_events: int, force: bool) -> dict[str, Any]:
    source = read_json(input_path)
    raw_events = source.get("events", [])
    if not isinstance(raw_events, list):
        raw_events = []
    selected = select_candidate_events(
        [event for event in raw_events if isinstance(event, dict)],
        top_per_group,
        limit_events,
    )
    minute_events = [build_minute_event(event, force) for event in selected]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "input_path": str(input_path),
        "top_per_group": top_per_group,
        "limit_events": limit_events,
        "selection_sort_key": "evidence.auction_score desc within date/source_sector group",
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "outcome_metric_scope": OUTCOME_METRIC_SCOPE,
        "evaluation_mode": "in_sample_descriptive",
        "out_of_sample_validation": False,
        "holdout_required_before_inference": True,
        "selection_induced_caveat": True,
        "metric_definitions": {
            "minute_lock_confirmed": "True when 09:31-09:45 min_pct >= 8.0 and avg_support_ratio >= 0.5.",
            "hit_3pct_rate_on_minute_lock": "T+1 full-day high touched +3% after the sample already satisfied minute_lock; not entry-point win rate.",
            "hit_5pct_rate_on_minute_lock": "T+1 full-day high touched +5% after the sample already satisfied minute_lock; not entry-point win rate.",
            "full_day_limit_rate_on_minute_lock": "T+1 full-day high touched limit-like after minute_lock; not an order-fill or entry-return metric.",
            "stop_2pct_rate_on_minute_lock": "T+1 full-day low touched -2%; not slippage, order-fill loss, or an entry stop-loss rate.",
            "non_minute_lock_*": "Control group for trend-ready candidates that did not satisfy minute_lock.",
            "selection_induced_caveat": "minute_lock requires +8% support by 09:45, so +3%/+5% lock rates are conditional descriptive outcomes, not independent predictive lift.",
        },
        "summary": summarize(minute_events),
        "events": minute_events,
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    input_path = Path(str(args.input))
    payload = build_payload(input_path, int(args.top_per_group), int(args.limit_events), bool(args.force))
    if args.write:
        path = output_path(input_path, int(args.top_per_group))
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
