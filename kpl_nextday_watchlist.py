#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only KPL next-day observation watchlist."""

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
SCHEMA_VERSION = "kpl_nextday_watchlist_v1"


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only KPL next-day observation watchlist.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=True)
    parser.add_argument("--next-date", required=True)
    parser.add_argument("--source", choices=("review", "historical"), default="review")
    parser.add_argument("--min-sector-count", type=int, default=8)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def resolve_date_key(raw_date: str) -> str:
    if not raw_date.isdigit() or len(raw_date) != 8:
        raise ValueError(f"invalid date key: {raw_date}")
    return raw_date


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


def evidence_path(date_key: str, source: str) -> Path:
    if source == "review":
        return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"
    return KAIPANLA_TRACK_PATH / f"historical_evidence_{date_key}.json"


def kpl_supplement(evidence: dict[str, Any]) -> dict[str, Any]:
    supplement = evidence.get("kpl_supplement", {})
    return supplement if isinstance(supplement, dict) else {}


def strong_sectors(evidence: dict[str, Any], min_sector_count: int) -> list[dict[str, Any]]:
    sectors = evidence.get("top_sectors", [])
    if not isinstance(sectors, list):
        return []
    selected: list[dict[str, Any]] = []
    for rank, row in enumerate(sectors[:3], start=1):
        if not isinstance(row, dict):
            continue
        count = int(row.get("count", 0) or 0)
        if count < min_sector_count:
            continue
        selected.append(
            {
                "rank": rank,
                "name": str(row.get("name", "")),
                "count": count,
                "stocks": row.get("stocks", []) if isinstance(row.get("stocks", []), list) else [],
            }
        )
    return selected


def risk_exclusions(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = kpl_supplement(evidence).get("sharp_withdrawal", [])
    if not isinstance(rows, list):
        return []
    exclusions: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", ""))
        if not code:
            continue
        exclusions.append(
            {
                "code": code,
                "name": str(row.get("name", "")),
                "high_pct": row.get("high_pct"),
                "retreat_pct": row.get("retreat_pct"),
                "close_pct": row.get("close_pct"),
            }
        )
    return exclusions


def build_payload(date_key: str, next_date: str, source: str, min_sector_count: int) -> dict[str, Any]:
    path = evidence_path(date_key, source)
    evidence = read_json(path)
    sectors = strong_sectors(evidence, min_sector_count)
    exclusions = risk_exclusions(evidence)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_date": date_key,
        "target_date": next_date,
        "source": source,
        "source_path": str(path),
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "rule": {
            "min_sector_count": min_sector_count,
            "next_auction_positive_required": True,
            "risk_exclusion_applied": True,
            "minute_lock_rule": "09:31-09:45 min_pct >= 8 and avg_support_ratio >= 0.5",
        },
        "strong_sectors": sectors,
        "risk_exclusions": exclusions,
        "risk_exclusion_codes": [row["code"] for row in exclusions],
        "status": "ready" if sectors else "no_strong_sector",
        "notes": [
            "This artifact is an observation watchlist only.",
            "No trading action, AI Gate path, BUY, AUTO_PASS, or production decision path is connected.",
        ],
    }


def output_path(next_date: str, source_date: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"nextday_watchlist_{next_date}_from_{source_date}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(str(args.date))
    next_date = resolve_date_key(str(args.next_date))
    payload = build_payload(date_key, next_date, str(args.source), int(args.min_sector_count))
    if args.write:
        path = output_path(next_date, date_key)
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "status": payload["status"], "strong_sectors": payload["strong_sectors"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
