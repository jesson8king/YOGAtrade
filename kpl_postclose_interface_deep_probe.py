#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Probe post-close KPL interfaces without connecting them to trading paths."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_HISTORY, HOST_L2, HOST_L2_SH, KaipanlaClient


SCHEMA_VERSION = "kpl_postclose_interface_deep_probe_v1"
SENSITIVE_KEYS = {"Token", "UserID", "DeviceID"}
HISTORY_HOST_LABEL = {
    HOST_HISTORY: "history",
    HOST_L2: "l2",
    HOST_L2_SH: "l2_sh",
}


class ArtifactReference(TypedDict):
    label: str
    path: str
    exists: bool


class ProbeResult(TypedDict):
    label: str
    family: str
    host: str
    action: str
    controller: str
    params: dict[str, str]
    ok: bool
    errcode: str
    date_match: bool
    target_date_present: bool
    row_count: int
    shape_hint: str
    sample_preview: str
    ms: int


@dataclass(frozen=True)
class ProbeSpec:
    label: str
    family: str
    host: str
    params: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe read-only KPL post-close interfaces.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=True)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def resolve_date_key(raw_date: str) -> str:
    if not raw_date.isdigit() or len(raw_date) != 8:
        raise ValueError(f"invalid date key: {raw_date}")
    return raw_date


def iso_date(date_key: str) -> str:
    return f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"


def compact_or_iso_values(date_key: str) -> tuple[str, str]:
    return (date_key, iso_date(date_key))


def read_json_path(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json_path(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")
        temp_name = file_obj.name
    os.chmod(temp_name, 0o644)
    Path(temp_name).replace(path)


def sanitize_params(params: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in params.items() if key not in SENSITIVE_KEYS}


def extract_rows(payload: dict[str, Any]) -> list[Any]:
    for key in ("info", "Info", "list", "List", "List1", "List2", "data", "Data", "ZY"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


def shape_hint(payload: Any) -> str:
    if payload is None:
        return "none"
    if isinstance(payload, list):
        return f"list[{len(payload)}]"
    if not isinstance(payload, dict):
        return type(payload).__name__
    errcode = str(payload.get("errcode", payload.get("ErrCode", "")))
    if errcode not in ("", "0", "None"):
        return f"errcode={errcode}"
    hints: list[str] = []
    for key in ("info", "Info", "list", "List", "List1", "List2", "List3", "data", "Data", "ZY"):
        value = payload.get(key)
        if isinstance(value, list):
            hints.append(f"{key}[{len(value)}]")
        elif isinstance(value, dict):
            hints.append(f"{key}{{n={len(value)}}}")
    return ",".join(hints) if hints else f"dict{{n={len(payload)}}}"


def payload_day_value(payload: dict[str, Any]) -> str:
    return str(
        payload.get("Day", "")
        or payload.get("day", "")
        or payload.get("Date", "")
        or payload.get("date", "")
    )


def payload_day_matches(payload: dict[str, Any], date_key: str) -> bool:
    raw_day = payload_day_value(payload)
    if not raw_day:
        return False
    return raw_day in compact_or_iso_values(date_key)


def payload_has_target_date(payload: Any, date_key: str) -> bool:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    compact_date, formatted_date = compact_or_iso_values(date_key)
    return compact_date in text or formatted_date in text


def result_ok(payload: Any, date_key: str) -> bool:
    if not isinstance(payload, dict):
        return False
    errcode = str(payload.get("errcode", payload.get("ErrCode", "")))
    if errcode not in ("", "0", "None"):
        return False
    if payload_day_value(payload) and not payload_day_matches(payload, date_key):
        return False
    return len(extract_rows(payload)) > 0 or bool(payload.get("info")) or bool(payload.get("pankou"))


def sample_preview(payload: Any) -> str:
    if not isinstance(payload, dict):
        return str(payload)[:240]
    rows = extract_rows(payload)
    if rows:
        return str(rows[0])[:240]
    return str({key: payload.get(key) for key in list(payload.keys())[:6]})[:240]


def load_top_sector_plate_ids(date_key: str) -> list[tuple[str, str]]:
    summary = read_json_path(TRACK_PATH / f"data_harbor_daily_review_{date_key}.json")
    sectors = summary.get("top_sectors", [])
    sector_names = [str(row.get("name", "")) for row in sectors if isinstance(row, dict)]
    perf = read_json_path(KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json")
    info = perf.get("info", [])
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        return []
    mapping: dict[str, str] = {}
    for row in info[0]:
        if not isinstance(row, list) or len(row) < 20:
            continue
        name = str(row[5])
        plate_id = str(row[19])
        if name and plate_id and name not in mapping:
            mapping[name] = plate_id
    return [(name, mapping[name]) for name in sector_names[:5] if name in mapping]


def load_sample_stock_ids(date_key: str) -> list[tuple[str, str]]:
    perf = read_json_path(KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json")
    info = perf.get("info", [])
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        return []
    rows: list[tuple[float, str, str]] = []
    for row in info[0]:
        if not isinstance(row, list) or len(row) < 23:
            continue
        try:
            turnover = float(row[14] or 0.0)
            pct_chg = float(row[22] or 0.0)
        except (TypeError, ValueError):
            continue
        rows.append((pct_chg + turnover * 0.02, str(row[0]), str(row[1])))
    rows.sort(reverse=True)
    selected = [(code, name) for _, code, name in rows[:5]]
    return selected


def append_paged_morning_bidding(specs: list[ProbeSpec], date_key: str) -> None:
    for index in ("0", "20", "40", "60"):
        specs.append(
            ProbeSpec(
                label=f"morning_bidding_hist_index_{index}",
                family="auction_history",
                host=HOST_HISTORY,
                params={
                    "Order": "1",
                    "a": "MorningBiddingList",
                    "st": "20",
                    "c": "HisHomeDingPan",
                    "Index": index,
                    "PidType": "0",
                    "Date": iso_date(date_key),
                    "apiv": "w41",
                    "Type": "4",
                },
            )
        )


def append_his_daban_variants(specs: list[ProbeSpec], date_key: str) -> None:
    for type_value in ("4", "6", "18"):
        for pid_type in ("1", "2", "8"):
            specs.append(
                ProbeSpec(
                    label=f"his_daban_type_{type_value}_pid_{pid_type}",
                    family="limitup_break_history",
                    host=HOST_HISTORY,
                    params={
                        "Order": "1",
                        "a": "HisDaBanList",
                        "st": "60",
                        "c": "HisHomeDingPan",
                        "Index": "0",
                        "Is_st": "1",
                        "PidType": pid_type,
                        "apiv": "w39",
                        "Type": type_value,
                        "FilterMotherboard": "0",
                        "Filter": "0",
                        "FilterTIB": "0",
                        "FilterGem": "0",
                        "Day": date_key,
                    },
                )
            )


def append_market_emotion_specs(specs: list[ProbeSpec], date_key: str) -> None:
    specs.extend(
        [
            ProbeSpec(
                label="zhangting_expression_hist",
                family="emotion_history",
                host=HOST_HISTORY,
                params={"a": "ZhangTingExpression", "apiv": "w37", "c": "HisHomeDingPan", "Day": date_key},
            ),
            ProbeSpec(
                label="rise_fall_analysis_hist",
                family="emotion_history",
                host=HOST_HISTORY,
                params={"a": "RiseFallAnalysis", "st": "250", "apiv": "w43", "c": "HisHomeDingPan", "Index": "0"},
            ),
            ProbeSpec(
                label="sharp_withdrawal_hist",
                family="risk_history",
                host=HOST_HISTORY,
                params={
                    "Order": "0",
                    "a": "SharpWithdrawalList",
                    "st": "20",
                    "apiv": "w37",
                    "Type": "5",
                    "c": "HisHomeDingPan",
                    "Index": "0",
                    "Day": date_key,
                },
            ),
            ProbeSpec(
                label="market_capacity_hist",
                family="capacity_history",
                host=HOST_HISTORY,
                params={"a": "MarketCapacity", "apiv": "w34", "Type": "0", "c": "HisHomeDingPan", "Date": iso_date(date_key)},
            ),
            ProbeSpec(
                label="daily_limit_performance2_hist",
                family="limitup_break_history",
                host=HOST_HISTORY,
                params={
                    "Order": "1",
                    "a": "DailyLimitPerformance2",
                    "st": "20",
                    "c": "HisHomeDingPan",
                    "Index": "0",
                    "PidType": "3",
                    "apiv": "w40",
                    "Type": "5",
                    "Day": iso_date(date_key),
                },
            ),
        ]
    )


def append_sector_auction_specs(specs: list[ProbeSpec], date_key: str, sector_ids: list[tuple[str, str]]) -> None:
    specs.append(
        ProbeSpec(
            label="sector_auction_l2_day",
            family="sector_auction",
            host=HOST_L2,
            params={"a": "GetBKJJ_W36", "c": "StockBidYiDong", "apiv": "w41", "Day": iso_date(date_key)},
        )
    )
    specs.append(
        ProbeSpec(
            label="sector_auction_history_day",
            family="sector_auction",
            host=HOST_HISTORY,
            params={"a": "GetBKJJ_W36", "c": "StockBidYiDong", "apiv": "w41", "Day": iso_date(date_key)},
        )
    )
    for sector_name, plate_id in sector_ids:
        specs.append(
            ProbeSpec(
                label=f"sector_stock_auction_l2_{sector_name}_{plate_id}",
                family="sector_stock_auction",
                host=HOST_L2,
                params={
                    "Order": "1",
                    "a": "GetBKJJBL",
                    "st": "20",
                    "IsLB": "0",
                    "c": "StockBidYiDong",
                    "IsZT": "0",
                    "Isst": "1",
                    "Index": "0",
                    "filter": "1",
                    "apiv": "w41",
                    "Type": "1",
                    "StockID": plate_id,
                    "Day": iso_date(date_key),
                },
            )
        )


def append_stock_history_specs(specs: list[ProbeSpec], date_key: str, stock_ids: list[tuple[str, str]]) -> None:
    for stock_id, stock_name in stock_ids:
        specs.extend(
            [
                ProbeSpec(
                    label=f"stock_bid_hist_{stock_name}_{stock_id}",
                    family="stock_auction_history",
                    host=HOST_HISTORY,
                    params={"a": "GetStockBid", "apiv": "w39", "c": "StockL2History", "StockID": stock_id, "Day": date_key},
                ),
                ProbeSpec(
                    label=f"stock_trend_hist_{stock_name}_{stock_id}",
                    family="stock_trend_history",
                    host=HOST_HISTORY,
                    params={"a": "GetStockTrend", "apiv": "w41", "c": "StockL2History", "StockID": stock_id, "Day": date_key},
                ),
                ProbeSpec(
                    label=f"stock_main_monitor_hist_{stock_name}_{stock_id}",
                    family="stock_money_history",
                    host=HOST_HISTORY,
                    params={
                        "a": "GetMainMonitor_Trend_w30",
                        "c": "StockL2History",
                        "Date": iso_date(date_key),
                        "Money": "0",
                        "apiv": "w41",
                        "StockID": stock_id,
                        "IsBS": "0",
                    },
                ),
            ]
        )


def build_probe_specs(date_key: str) -> tuple[list[ProbeSpec], list[tuple[str, str]], list[tuple[str, str]]]:
    sector_ids = load_top_sector_plate_ids(date_key)
    stock_ids = load_sample_stock_ids(date_key)
    specs: list[ProbeSpec] = []
    append_paged_morning_bidding(specs, date_key)
    append_sector_auction_specs(specs, date_key, sector_ids)
    append_his_daban_variants(specs, date_key)
    append_market_emotion_specs(specs, date_key)
    append_stock_history_specs(specs, date_key, stock_ids)
    return (specs, sector_ids, stock_ids)


def run_probe(client: KaipanlaClient, spec: ProbeSpec, date_key: str) -> ProbeResult:
    started = time.perf_counter()
    data = client._request(spec.host, spec.params, cache_key=None, cache_ttl=0)  # noqa: SLF001
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if isinstance(data, dict):
        rows = extract_rows(data)
        errcode = str(data.get("errcode", data.get("ErrCode", "")))
        day_match = payload_day_matches(data, date_key)
        target_date_present = payload_has_target_date(data, date_key)
    else:
        rows = []
        errcode = ""
        day_match = False
        target_date_present = False
    return {
        "label": spec.label,
        "family": spec.family,
        "host": HISTORY_HOST_LABEL.get(spec.host, spec.host),
        "action": spec.params.get("a", ""),
        "controller": spec.params.get("c", ""),
        "params": sanitize_params(spec.params),
        "ok": result_ok(data, date_key),
        "errcode": errcode,
        "date_match": day_match,
        "target_date_present": target_date_present,
        "row_count": len(rows),
        "shape_hint": shape_hint(data),
        "sample_preview": sample_preview(data),
        "ms": elapsed_ms,
    }


def summarize_results(results: list[ProbeResult]) -> dict[str, Any]:
    ready = [item for item in results if item["ok"]]
    blocked = [item for item in results if not item["ok"]]
    by_family: dict[str, dict[str, int]] = {}
    for item in results:
        family = by_family.setdefault(item["family"], {"ready": 0, "blocked": 0, "total": 0})
        family["total"] += 1
        if item["ok"]:
            family["ready"] += 1
        else:
            family["blocked"] += 1
    return {
        "total": len(results),
        "ready_count": len(ready),
        "blocked_count": len(blocked),
        "ready_labels": [item["label"] for item in ready],
        "blocked_labels": [item["label"] for item in blocked],
        "by_family": by_family,
    }


def evidence_index(date_key: str) -> list[ArtifactReference]:
    return [
        {
            "label": "data_harbor_daily_review_summary",
            "path": str(TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"),
            "exists": (TRACK_PATH / f"data_harbor_daily_review_{date_key}.json").exists(),
        },
        {
            "label": "limitup_perf",
            "path": str(KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json"),
            "exists": (KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json").exists(),
        },
    ]


def output_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"postclose_deep_probe_{date_key}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(str(args.date))
    specs, sector_ids, stock_ids = build_probe_specs(date_key)
    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001
    results = [run_probe(client, spec, date_key) for spec in specs]
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "date": date_key,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "sector_ids": [{"name": name, "plate_id": plate_id} for name, plate_id in sector_ids],
        "stock_ids": [{"code": code, "name": name} for code, name in stock_ids],
        "summary": summarize_results(results),
        "results": results,
        "evidence_index": evidence_index(date_key),
    }
    if args.write:
        path = output_path(date_key)
        write_json_path(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
