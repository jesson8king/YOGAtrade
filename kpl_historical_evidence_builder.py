#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build reconstructed KPL post-close evidence from local limit-up pools."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_historical_evidence_v1"

sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_HISTORY, KaipanlaClient


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only reconstructed KPL historical evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--force", action="store_true")
    return parser.parse_args(list(argv))


def resolve_date_key(raw_date: str) -> str:
    if not raw_date.isdigit() or len(raw_date) != 8:
        raise ValueError(f"invalid date key: {raw_date}")
    return raw_date


def iso_date(date_key: str) -> str:
    return f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"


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


def text_at(row: list[Any], index: int) -> str:
    if index >= len(row):
        return ""
    return str(row[index])


def float_at(row: list[Any], index: int) -> float:
    if index >= len(row):
        return 0.0
    return float_value(row[index])


def limitup_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json"


def evidence_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"historical_evidence_{date_key}.json"


def available_limitup_dates(start: str, end: str) -> list[str]:
    dates: list[str] = []
    for path in sorted(KAIPANLA_TRACK_PATH.glob("limitup_perf_*.json")):
        date_key = path.stem.rsplit("_", 1)[-1]
        if date_key.isdigit() and len(date_key) == 8 and start <= date_key <= end:
            dates.append(date_key)
    return dates


def calendar_dates(start: str, end: str) -> list[str]:
    started = datetime.strptime(start, "%Y%m%d")
    ended = datetime.strptime(end, "%Y%m%d")
    dates: list[str] = []
    current = started
    while current <= ended:
        dates.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return dates


def parse_local_limitup_raw_rows(date_key: str) -> list[list[Any]]:
    data = read_json(limitup_path(date_key))
    info = data.get("info", [])
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        return []
    return [row for row in info[0] if isinstance(row, list) and len(row) >= 23]


def normalize_local_limitup_rows(raw_rows: list[list[Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in raw_rows:
        rows.append(
            {
                "code": text_at(row, 0),
                "name": text_at(row, 1),
                "primary_sector": text_at(row, 5),
                "concepts": text_at(row, 12),
                "turnover_rate": float_at(row, 14),
                "board_text": text_at(row, 18),
                "sector_hint": text_at(row, 19),
                "latest_price": float_at(row, 21),
                "pct_chg": float_at(row, 22),
            }
        )
    return rows


def extract_pct_from_his_daban(row: list[Any]) -> float:
    for index in (19, 22, 29, 31):
        value = float_at(row, index)
        if 9.7 <= value <= 20.5:
            return value
    return 10.0


def normalize_his_daban_rows(raw_rows: list[list[Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for row in raw_rows:
        code = text_at(row, 0)
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        rows.append(
            {
                "code": code,
                "name": text_at(row, 1),
                "primary_sector": text_at(row, 16),
                "concepts": text_at(row, 11),
                "turnover_rate": 0.0,
                "board_text": text_at(row, 9),
                "sector_hint": text_at(row, 26),
                "latest_price": float_at(row, 14),
                "pct_chg": extract_pct_from_his_daban(row),
            }
        )
    return rows


def fetch_his_daban_limitup_pool(date_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    attempts = (
        {"Type": "6", "PidType": "1"},
        {"Type": "4", "PidType": "1"},
        {"Type": "18", "PidType": "1"},
    )
    diagnostics: dict[str, Any] = {"ready": False, "attempts": []}
    for attempt in attempts:
        payload = request_history(
            {
                "Order": "1",
                "a": "HisDaBanList",
                "st": "60",
                "c": "HisHomeDingPan",
                "Index": "0",
                "Is_st": "1",
                "PidType": attempt["PidType"],
                "apiv": "w39",
                "Type": attempt["Type"],
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
                "Day": date_key,
            }
        )
        raw_rows = payload.get("list", []) if isinstance(payload, dict) else []
        if not isinstance(raw_rows, list) and isinstance(payload, dict):
            raw_rows = payload.get("List", [])
        if not isinstance(raw_rows, list):
            raw_rows = []
        rows = normalize_his_daban_rows([row for row in raw_rows if isinstance(row, list)])
        ok = payload_day_matches(payload, date_key) and bool(rows)
        diagnostics["attempts"].append(
            {
                "type": attempt["Type"],
                "pid_type": attempt["PidType"],
                "ok": ok,
                "row_count": len(rows),
            }
        )
        if ok:
            diagnostics["ready"] = True
            diagnostics["source"] = "kpl_his_daban"
            diagnostics["row_count"] = len(rows)
            return (rows, diagnostics)
        time.sleep(0.15)
    diagnostics["row_count"] = 0
    return ([], diagnostics)


def build_limitup_pool(date_key: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    local_rows = parse_local_limitup_raw_rows(date_key)
    if local_rows:
        return (
            normalize_local_limitup_rows(local_rows),
            {"ready": True, "source": "local_limitup_perf", "row_count": len(local_rows)},
            "local_limitup_perf",
        )
    rows, diagnostics = fetch_his_daban_limitup_pool(date_key)
    return (rows, diagnostics, "kpl_his_daban")


def build_top_sectors(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sectors: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for row in rows:
        name = str(row.get("primary_sector", ""))
        if not name:
            continue
        bucket = sectors.setdefault(
            name,
            {
                "name": name,
                "plate_id": str(row.get("sector_hint", "")),
                "count": 0,
                "stocks": [],
            },
        )
        bucket["count"] = int(bucket["count"]) + 1
        stocks = bucket["stocks"]
        if isinstance(stocks, list) and len(stocks) < 8:
            stocks.append(str(row.get("name", "")))
    return sorted(sectors.values(), key=lambda item: int(item["count"]), reverse=True)[:10]


def build_limitup_samples(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return rows[:20]


def get_client() -> KaipanlaClient:
    client = getattr(get_client, "_client", None)
    if isinstance(client, KaipanlaClient):
        return client
    created = KaipanlaClient(str(BASE_PATH / "config.json"))
    setattr(get_client, "_client", created)
    return created


def request_history(params: dict[str, str]) -> dict[str, Any]:
    data = get_client()._request(HOST_HISTORY, params, cache_key=None, cache_ttl=0)  # noqa: SLF001
    return data if isinstance(data, dict) else {}


def payload_day_matches(payload: dict[str, Any], date_key: str) -> bool:
    raw_day = str(payload.get("Day", "") or payload.get("day", "") or payload.get("Date", "") or payload.get("date", ""))
    if not raw_day:
        return True
    return raw_day in (date_key, iso_date(date_key))


def fetch_morning_bidding(date_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    diagnostics: dict[str, Any] = {"pages": [], "ready": False}
    for index in ("0", "20", "40", "60"):
        payload = request_history(
            {
                "Order": "1",
                "a": "MorningBiddingList",
                "st": "20",
                "c": "HisHomeDingPan",
                "Index": index,
                "PidType": "0",
                "Date": iso_date(date_key),
                "apiv": "w41",
                "Type": "4",
            }
        )
        raw_rows = payload.get("info", []) if isinstance(payload, dict) else []
        if not isinstance(raw_rows, list):
            raw_rows = []
        ok = payload_day_matches(payload, date_key) and bool(raw_rows)
        diagnostics["pages"].append({"index": index, "ok": ok, "row_count": len(raw_rows)})
        if not ok:
            continue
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
        time.sleep(0.15)
    diagnostics["ready"] = bool(rows)
    diagnostics["row_count"] = len(rows)
    return (rows[:20], diagnostics)


def fetch_sharp_withdrawal(date_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    payload = request_history(
        {
            "Order": "0",
            "a": "SharpWithdrawalList",
            "st": "20",
            "apiv": "w37",
            "Type": "5",
            "c": "HisHomeDingPan",
            "Index": "0",
            "Day": date_key,
        }
    )
    raw_rows = payload.get("info", []) if isinstance(payload, dict) else []
    if not isinstance(raw_rows, list) or not payload_day_matches(payload, date_key):
        return ([], {"ready": False, "row_count": 0})
    rows: list[dict[str, Any]] = []
    for raw_row in raw_rows[:10]:
        if not isinstance(raw_row, list) or len(raw_row) < 7:
            continue
        rows.append(
            {
                "code": text_at(raw_row, 0),
                "name": text_at(raw_row, 1),
                "high_pct": float_at(raw_row, 4),
                "retreat_pct": float_at(raw_row, 5),
                "close_pct": float_at(raw_row, 6),
            }
        )
    return (rows, {"ready": bool(rows), "row_count": len(rows)})


def fetch_market_capacity(date_key: str) -> tuple[dict[str, str], dict[str, Any]]:
    payload = request_history(
        {
            "a": "MarketCapacity",
            "apiv": "w34",
            "Type": "0",
            "c": "HisHomeDingPan",
            "Date": iso_date(date_key),
        }
    )
    info = payload.get("info", {}) if isinstance(payload, dict) else {}
    if not isinstance(info, dict):
        info = {}
    summary = {
        "yclnstr": str(info.get("yclnstr", "")),
        "last": str(info.get("last", "")),
        "s_zrcs": str(info.get("s_zrcs", "")),
        "s_zrtj": str(info.get("s_zrtj", "")),
    }
    return (summary, {"ready": bool(info), "row_count": len(info)})


def fetch_rise_fall_rollup() -> dict[str, Any]:
    return request_history(
        {
            "a": "RiseFallAnalysis",
            "st": "250",
            "apiv": "w43",
            "c": "HisHomeDingPan",
            "Index": "0",
        }
    )


def summarize_rise_fall(payload: dict[str, Any], date_key: str) -> dict[str, Any]:
    rows = payload.get("info", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return {"row": [], "row_count": 0, "target_date_present": False}
    target_date = iso_date(date_key)
    for row in rows:
        if isinstance(row, list) and target_date in [str(item) for item in row]:
            return {"row": row, "row_count": len(rows), "target_date_present": True}
    return {"row": [], "row_count": len(rows), "target_date_present": False}


def build_evidence(date_key: str, rise_fall_rollup: dict[str, Any]) -> dict[str, Any]:
    limitup_pool, limitup_diagnostics, limitup_source = build_limitup_pool(date_key)
    morning, morning_diagnostics = fetch_morning_bidding(date_key)
    withdrawals, withdrawal_diagnostics = fetch_sharp_withdrawal(date_key)
    market_capacity, capacity_diagnostics = fetch_market_capacity(date_key)
    rise_fall = summarize_rise_fall(rise_fall_rollup, date_key)
    return {
        "schema_version": SCHEMA_VERSION,
        "date": date_key,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "reconstruction_mode": "historical_reconstructed",
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "source_artifacts": {
            "limitup_perf": str(limitup_path(date_key)),
        },
        "limitup_source": limitup_source,
        "top_sectors": build_top_sectors(limitup_pool),
        "limitup_pool": limitup_pool,
        "limitup_samples": build_limitup_samples(limitup_pool),
        "kpl_supplement": {
            "morning_bidding": morning,
            "rise_fall_analysis": rise_fall,
            "sharp_withdrawal": withdrawals,
            "market_capacity": market_capacity,
            "diagnostics": {
                "limitup_pool": limitup_diagnostics,
                "morning_bidding": morning_diagnostics,
                "rise_fall_analysis": {
                    "ready": bool(rise_fall.get("target_date_present")),
                    "row_count": int(rise_fall.get("row_count", 0) or 0),
                },
                "sharp_withdrawal": withdrawal_diagnostics,
                "market_capacity": capacity_diagnostics,
            },
        },
    }


def build_range(start: str, end: str, write: bool, force: bool) -> dict[str, Any]:
    dates = calendar_dates(start, end)
    rise_fall_rollup = fetch_rise_fall_rollup()
    built: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for date_key in dates:
        path = evidence_path(date_key)
        if path.exists() and not force:
            skipped.append({"date": date_key, "reason": "exists", "path": str(path)})
            continue
        evidence = build_evidence(date_key, rise_fall_rollup)
        if write:
            write_json(path, evidence)
        supplement = evidence.get("kpl_supplement", {})
        diagnostics = supplement.get("diagnostics", {}) if isinstance(supplement, dict) else {}
        built.append(
            {
                "date": date_key,
                "path": str(path),
                "top_sector_count": len(evidence.get("top_sectors", [])),
                "limitup_ready": bool(diagnostics.get("limitup_pool", {}).get("ready")) if isinstance(diagnostics, dict) else False,
                "limitup_source": str(evidence.get("limitup_source", "")),
                "morning_ready": bool(diagnostics.get("morning_bidding", {}).get("ready")) if isinstance(diagnostics, dict) else False,
                "withdrawal_ready": bool(diagnostics.get("sharp_withdrawal", {}).get("ready")) if isinstance(diagnostics, dict) else False,
                "capacity_ready": bool(diagnostics.get("market_capacity", {}).get("ready")) if isinstance(diagnostics, dict) else False,
                "rise_fall_ready": bool(diagnostics.get("rise_fall_analysis", {}).get("ready")) if isinstance(diagnostics, dict) else False,
            }
        )
        time.sleep(0.25)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": start,
        "end": end,
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "dates": dates,
        "built": built,
        "skipped": skipped,
        "summary": {
            "candidate_dates": len(dates),
            "built_count": len(built),
            "skipped_count": len(skipped),
        },
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    start = resolve_date_key(str(args.start))
    end = resolve_date_key(str(args.end))
    if end < start:
        raise ValueError(f"end before start: {start} > {end}")
    payload = build_range(start, end, bool(args.write), bool(args.force))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
