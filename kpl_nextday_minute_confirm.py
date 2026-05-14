#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Confirm a KPL next-day watchlist with read-only realtime auction and minute data."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_nextday_minute_confirm_v1"

sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_L2, KaipanlaClient


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Confirm read-only KPL next-day watchlist.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--watchlist", required=True)
    parser.add_argument("--top-per-sector", type=int, default=3)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-fetch", action="store_true")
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


def request_morning_bidding(client: KaipanlaClient) -> dict[str, Any]:
    payload = client._request(  # noqa: SLF001
        HOST_L2,
        {
            "Order": "1",
            "a": "MorningBiddingList",
            "st": "120",
            "c": "HomeDingPan",
            "Index": "0",
            "PidType": "0",
            "apiv": "w41",
            "Type": "4",
        },
        cache_key=None,
        cache_ttl=0,
    )
    return payload if isinstance(payload, dict) else {}


def request_trend(client: KaipanlaClient, code: str) -> dict[str, Any]:
    payload = client.get_stock_trend_rt(code)
    return payload if isinstance(payload, dict) else {}


def text_at(row: list[Any], index: int) -> str:
    if index >= len(row):
        return ""
    return str(row[index])


def float_at(row: list[Any], index: int) -> float:
    if index >= len(row):
        return 0.0
    return float_value(row[index])


def auction_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_rows = payload.get("info", [])
    if not isinstance(raw_rows, list):
        raw_rows = []
    rows: list[dict[str, Any]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) < 12:
            continue
        rows.append(
            {
                "code": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "auction_pct": float_at(raw_row, 3),
                "limit_buy_amount": float_at(raw_row, 4),
                "auction_net": float_at(raw_row, 6),
                "auction_turnover_pct": float_at(raw_row, 7),
                "auction_amount": float_at(raw_row, 8),
                "concepts": text_at(raw_row, 11),
                "board_text": text_at(raw_row, 16),
            }
        )
    return rows


def auction_score(row: dict[str, Any]) -> float:
    return float_value(row.get("auction_pct")) * 10.0 + float_value(row.get("auction_net")) / 10000000.0 + float_value(row.get("auction_turnover_pct"))


def positive_auction(row: dict[str, Any]) -> bool:
    return float_value(row.get("auction_pct")) >= 0.0 and float_value(row.get("auction_net")) > 0.0


def stock_matches_sector(row: dict[str, Any], sector: str) -> bool:
    concepts = str(row.get("concepts", ""))
    return bool(sector and sector in concepts)


def trend_rows(payload: dict[str, Any]) -> list[list[Any]]:
    rows = payload.get("trend", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, list) and len(row) >= 3]


def pct(price: float, preclose: float) -> float:
    if preclose <= 0.0:
        return 0.0
    return round((price / preclose - 1.0) * 100.0, 4)


def minute_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    rows = trend_rows(payload)
    preclose = float_value(payload.get("preclose_px"))
    begin_px = float_value(payload.get("begin_px"))
    window = [row for row in rows if "09:31" <= str(row[0]) <= "09:45"]
    if preclose <= 0.0 or not window:
        return {"ready": False, "reason": "missing_preclose_or_0931_0945_window"}
    prices = [float_value(row[1]) for row in window]
    avgs = [float_value(row[2]) for row in window]
    support = sum(1 for price_value, avg_value in zip(prices, avgs) if avg_value <= 0.0 or price_value >= avg_value)
    return {
        "ready": True,
        "reason": "",
        "open_pct": pct(begin_px, preclose),
        "close_0945_pct": pct(prices[-1], preclose),
        "min_0931_0945_pct": pct(min(prices), preclose),
        "max_0931_0945_pct": pct(max(prices), preclose),
        "avg_support_ratio": round(support / max(len(prices), 1), 4),
        "window_points": len(window),
    }


def minute_locked(metrics: dict[str, Any]) -> bool:
    return bool(metrics.get("ready")) and float_value(metrics.get("min_0931_0945_pct")) >= 8.0 and float_value(metrics.get("avg_support_ratio")) >= 0.5


def build_auction_candidates(watchlist: dict[str, Any], rows: list[dict[str, Any]], top_per_sector: int) -> list[dict[str, Any]]:
    exclusions = set(str(code) for code in watchlist.get("risk_exclusion_codes", []) if str(code))
    candidates: list[dict[str, Any]] = []
    sectors = watchlist.get("strong_sectors", [])
    if not isinstance(sectors, list):
        return candidates
    for sector in sectors:
        if not isinstance(sector, dict):
            continue
        sector_name = str(sector.get("name", ""))
        matched = [
            row
            for row in rows
            if stock_matches_sector(row, sector_name) and positive_auction(row) and str(row.get("code", "")) not in exclusions
        ]
        matched.sort(key=auction_score, reverse=True)
        for rank, row in enumerate(matched[:top_per_sector], start=1):
            item = dict(row)
            item["source_sector"] = sector_name
            item["source_sector_rank"] = int(sector.get("rank", 0) or 0)
            item["source_sector_count"] = int(sector.get("count", 0) or 0)
            item["candidate_rank_in_sector"] = rank
            item["auction_score"] = round(auction_score(row), 4)
            candidates.append(item)
    return candidates


def confirm_candidates(candidates: list[dict[str, Any]], no_fetch: bool) -> list[dict[str, Any]]:
    if no_fetch:
        return [
            {
                **candidate,
                "trend_ready": False,
                "minute_locked": False,
                "minute_metrics": {"ready": False, "reason": "no_fetch"},
            }
            for candidate in candidates
        ]
    client = get_client()
    confirmed: list[dict[str, Any]] = []
    for candidate in candidates:
        code = str(candidate.get("code", ""))
        trend = request_trend(client, code)
        metrics = minute_metrics(trend)
        confirmed.append(
            {
                **candidate,
                "trend_ready": bool(metrics.get("ready")),
                "minute_locked": minute_locked(metrics),
                "minute_metrics": metrics,
            }
        )
    return confirmed


def summarize(candidates: list[dict[str, Any]], confirmed: list[dict[str, Any]]) -> dict[str, Any]:
    locked = [row for row in confirmed if row.get("minute_locked")]
    ready = [row for row in confirmed if row.get("trend_ready")]
    return {
        "auction_candidate_count": len(candidates),
        "trend_ready_count": len(ready),
        "minute_locked_count": len(locked),
        "trend_ready_rate": round(len(ready) / max(len(candidates), 1), 4),
        "minute_locked_rate_on_ready": round(len(locked) / max(len(ready), 1), 4),
    }


def build_payload(watchlist_path: Path, top_per_sector: int, no_fetch: bool) -> dict[str, Any]:
    watchlist = read_json(watchlist_path)
    client = None if no_fetch else get_client()
    auction_payload = {} if client is None else request_morning_bidding(client)
    rows = [] if no_fetch else auction_rows(auction_payload)
    candidates = build_auction_candidates(watchlist, rows, top_per_sector)
    confirmed = confirm_candidates(candidates, no_fetch)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "watchlist_path": str(watchlist_path),
        "source_date": str(watchlist.get("source_date", "")),
        "target_date": str(watchlist.get("target_date", "")),
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "auction_payload_day": str(auction_payload.get("day", auction_payload.get("Day", ""))) if auction_payload else "",
        "auction_row_count": len(rows),
        "top_per_sector": top_per_sector,
        "summary": summarize(candidates, confirmed),
        "auction_candidates": candidates,
        "confirmed": confirmed,
        "notes": [
            "This artifact is for observation only.",
            "No trading action, AI Gate path, BUY, AUTO_PASS, or production decision path is connected.",
        ],
    }


def output_path(watchlist: dict[str, Any]) -> Path:
    target_date = str(watchlist.get("target_date", "unknown"))
    source_date = str(watchlist.get("source_date", "unknown"))
    return KAIPANLA_TRACK_PATH / f"nextday_minute_confirm_{target_date}_from_{source_date}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    watchlist_path = Path(str(args.watchlist))
    payload = build_payload(watchlist_path, int(args.top_per_sector), bool(args.no_fetch))
    if args.write:
        path = output_path(read_json(watchlist_path))
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
