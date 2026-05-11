#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hunter_v2 shadow snapshot writer.

This module only writes observation artifacts. It never routes rows to pipeline,
AI Gate, Brain, alerts, watchlists, Top10, positions, or trades.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
INTRADAY_HUNTER_PATH: str = os.path.join(TRACK_PATH, "intraday_hunter")
SCHEMA_VERSION: str = "hunter_v2_shadow_snapshot_v1"
SIGNAL_TIME_FIELDS: List[str] = [
    "intraday_discovery_time",
    "sector_anomaly_count",
    "sector_strength_score",
    "stock_relative_strength",
    "vwap_position",
    "late_volume_ratio",
    "five_min_momentum",
    "tail_return_pct",
    "upper_shadow_ratio",
    "fund_flow_score",
    "large_order_acceptance",
    "index_tail_risk",
    "tail_confirm_time",
]


def today_text() -> str:
    return datetime.now().strftime("%Y%m%d")


def non_empty(value: Any) -> bool:
    return value not in (None, "", [])


def json_safe(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [json_safe(item) for item in value]
    try:
        if hasattr(value, "item"):
            return json_safe(value.item())
    except (TypeError, ValueError):
        return str(value)
    return str(value)


def load_json_or_empty(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def normalize_code(code: Any) -> str:
    clean: str = str(code or "").strip()
    if not clean:
        return ""
    if "." in clean:
        return clean
    if clean.startswith("6"):
        return f"{clean}.SH"
    return f"{clean}.SZ"


def finite_float(value: Any) -> float | None:
    try:
        result: float = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result):
        return None
    return result


def calculate_upper_shadow_ratio(row: Mapping[str, Any]) -> float | None:
    high: float | None = finite_float(row.get("high"))
    low: float | None = finite_float(row.get("low"))
    open_price: float | None = finite_float(row.get("open"))
    close_price: float | None = finite_float(row.get("price") or row.get("close"))
    if high is None or low is None or open_price is None or close_price is None:
        return None
    price_range: float = high - low
    if price_range <= 0:
        return 0.0
    upper_shadow: float = high - max(open_price, close_price)
    return round(max(upper_shadow, 0.0) / price_range, 4)


def calculate_vwap_position(row: Mapping[str, Any]) -> str:
    price: float | None = finite_float(row.get("price") or row.get("close"))
    vwap: float | None = finite_float(row.get("vwap"))
    if price is not None and vwap is not None and vwap > 0:
        if price >= vwap:
            return "above_vwap"
        return "below_vwap"
    high: float | None = finite_float(row.get("high"))
    low: float | None = finite_float(row.get("low"))
    if price is None or high is None or low is None or high <= low:
        return ""
    midpoint: float = (high + low) / 2
    if price >= midpoint:
        return "above_intraday_midpoint_proxy"
    return "below_intraday_midpoint_proxy"


def load_intraday_discoveries(date_text: str) -> List[Dict[str, Any]]:
    path: str = os.path.join(INTRADAY_HUNTER_PATH, f"discoveries_{date_text}.json")
    payload: Dict[str, Any] = load_json_or_empty(path)
    discoveries: List[Dict[str, Any]] = []
    for item in payload.get("discoveries", []):
        if isinstance(item, dict):
            discoveries.append(item)
    return discoveries


def normalize_sector_name(value: Any) -> str:
    text: str = str(value or "").strip()
    return text.replace("概念", "").replace("板块", "")


def time_sort_key(value: Any) -> str:
    text: str = str(value or "").strip()
    if len(text) >= 5:
        return text
    return ""


def discovery_matches_sector(discovery: Mapping[str, Any], sector: str, tail_confirm_time: Any) -> bool:
    sector_name: str = str(discovery.get("sector_name", ""))
    if not normalize_sector_name(sector) or normalize_sector_name(sector) != normalize_sector_name(sector_name):
        return False
    discovery_time: str = time_sort_key(discovery.get("discovered_at"))
    tail_time: str = time_sort_key(tail_confirm_time)
    if discovery_time and tail_time and discovery_time > tail_time:
        return False
    return True


def enrich_intraday_discovery_fields(row: Dict[str, Any], discoveries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    sector: str = str(row.get("sector", ""))
    if not sector:
        return row
    tail_confirm_time: Any = row.get("tail_confirm_time")
    matches: List[Mapping[str, Any]] = [
        item for item in discoveries if discovery_matches_sector(item, sector, tail_confirm_time)
    ]
    if not matches:
        return row
    best: Mapping[str, Any] = sorted(matches, key=lambda item: float(item.get("score") or 0), reverse=True)[0]
    if not non_empty(row.get("intraday_discovery_time")):
        row["intraday_discovery_time"] = best.get("discovered_at")
    if not non_empty(row.get("sector_anomaly_count")):
        row["sector_anomaly_count"] = len(matches)
    if not non_empty(row.get("sector_strength_score")):
        row["sector_strength_score"] = best.get("score")
    row["sector_match_status"] = "matched_same_day_discovery"
    return row


def missing_fields(row: Mapping[str, Any]) -> List[str]:
    required_fields: List[str] = ["trade_date", "ts_code", "name", "sector", *SIGNAL_TIME_FIELDS]
    missing: List[str] = []
    for field in required_fields:
        if not non_empty(row.get(field)):
            missing.append(f"missing_{field}")
    return missing


def shadow_status(row: Mapping[str, Any]) -> str:
    missing: List[str] = missing_fields(row)
    if not missing:
        return "shadow_ready"
    if non_empty(row.get("sector")) and non_empty(row.get("intraday_discovery_time")):
        return "tail_confirmed_incomplete"
    if non_empty(row.get("sector")):
        return "discover_only"
    return "invalid_missing_snapshot"


def row_key(row: Mapping[str, Any]) -> str:
    return "|".join(
        [
            str(row.get("trade_date", "")),
            str(row.get("ts_code", "")),
            str(row.get("source", "")),
            str(row.get("tail_confirm_time") or row.get("intraday_discovery_time") or ""),
        ]
    )


def summarize(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    statuses: Dict[str, int] = {}
    for row in rows:
        status: str = str(row.get("shadow_status", "unknown"))
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "total_rows": len(rows),
        "status_counts": statuses,
        "shadow_ready_count": statuses.get("shadow_ready", 0),
    }


def upsert_shadow_rows(date_text: str, new_rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    path: str = os.path.join(TRACK_PATH, f"hunter_v2_shadow_{date_text}.json")
    latest_path: str = os.path.join(TRACK_PATH, "hunter_v2_shadow_latest.json")
    payload: Dict[str, Any] = load_json_or_empty(path)
    rows_by_key: Dict[str, Dict[str, Any]] = {}
    for row in payload.get("rows", []):
        if isinstance(row, dict):
            rows_by_key[row_key(row)] = row
    discoveries: List[Dict[str, Any]] = load_intraday_discoveries(date_text)
    for source_row in new_rows:
        row: Dict[str, Any] = dict(source_row)
        row["trade_date"] = str(row.get("trade_date") or date_text)
        row["ts_code"] = normalize_code(row.get("ts_code") or row.get("code"))
        row = enrich_intraday_discovery_fields(row, discoveries)
        row["veto_reasons"] = missing_fields(row)
        row["shadow_status"] = shadow_status(row)
        row["entry_contract"] = "T+1_open_or_predeclared_low_buy_zone"
        row["target_window"] = "T+1_to_T+2"
        rows_by_key[row_key(row)] = json_safe(row)
    rows: List[Dict[str, Any]] = sorted(rows_by_key.values(), key=row_key)
    next_payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "shadow_only_no_routing",
        "strategy": "hunter_v2",
        "date": date_text,
        "operation_decision": "shadow_snapshot_collected",
        "routing": {
            "stock_pipeline": "disabled",
            "ai_gate": "disabled",
            "brain": "disabled",
            "alerts": "disabled",
            "watchlist": "disabled",
            "top10": "disabled",
            "positions": "disabled",
        },
        "summary": summarize(rows),
        "rows": rows,
        "next_action": "wait for at least 8 trading days and 30 complete shadow_ready rows before replay",
    }
    safe_payload: Dict[str, Any] = json_safe(next_payload)
    write_json_atomic(path, safe_payload)
    write_json_atomic(latest_path, safe_payload)
    return safe_payload


def write_intraday_discovery_snapshots(date_text: str, discoveries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for discovery in discoveries:
        rows.append(
            {
                "trade_date": date_text,
                "ts_code": "",
                "name": "",
                "sector": str(discovery.get("sector_name", "")),
                "intraday_discovery_time": str(discovery.get("discovered_at", "")),
                "sector_anomaly_count": 1,
                "sector_strength_score": discovery.get("score"),
                "source": "intraday_discovery",
                "source_payload": {
                    "sector_code": discovery.get("sector_code"),
                    "sector_name": discovery.get("sector_name"),
                    "pct": discovery.get("pct"),
                    "net_inflow": discovery.get("net_inflow"),
                    "score": discovery.get("score"),
                    "source": discovery.get("source"),
                },
            }
        )
    return upsert_shadow_rows(date_text, rows)


def write_intraday_pool_snapshots(date_text: str, candidates: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for candidate in candidates:
        rows.append(
            {
                "trade_date": date_text,
                "ts_code": candidate.get("ts_code"),
                "name": candidate.get("name"),
                "sector": candidate.get("sector"),
                "intraday_discovery_time": candidate.get("discovered_at"),
                "sector_anomaly_count": 1,
                "sector_strength_score": candidate.get("sector_score"),
                "stock_relative_strength": candidate.get("l2_score"),
                "fund_flow_score": candidate.get("active_buy_pct"),
                "large_order_acceptance": candidate.get("active_buy_pct"),
                "source": "intraday_l2_pool",
                "source_payload": {
                    "ts_code": candidate.get("ts_code"),
                    "name": candidate.get("name"),
                    "sector": candidate.get("sector"),
                    "pct": candidate.get("pct"),
                    "amount": candidate.get("amount"),
                    "active_buy_pct": candidate.get("active_buy_pct"),
                    "l2_score": candidate.get("l2_score"),
                    "open_price": candidate.get("open_price"),
                    "high_price": candidate.get("high_price"),
                    "current_price": candidate.get("current_price"),
                },
            }
        )
    return upsert_shadow_rows(date_text, rows)


def write_tail_candidate_snapshots(
    date_text: str,
    candidates: Sequence[Mapping[str, Any]],
    env_score: Any,
) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for candidate in candidates:
        code: str = normalize_code(candidate.get("ts_code") or candidate.get("code"))
        rows.append(
            {
                "trade_date": date_text,
                "ts_code": code,
                "name": candidate.get("name"),
                "sector": candidate.get("industry"),
                "intraday_discovery_time": candidate.get("discovered_at"),
                "sector_anomaly_count": candidate.get("sector_anomaly_count"),
                "sector_strength_score": candidate.get("sector_heat"),
                "stock_relative_strength": candidate.get("score"),
                "vwap_position": candidate.get("vwap_position") or calculate_vwap_position(candidate),
                "late_volume_ratio": candidate.get("kline_vol_ratio"),
                "five_min_momentum": candidate.get("kline_trend"),
                "tail_return_pct": candidate.get("pct_chg"),
                "upper_shadow_ratio": candidate.get("upper_shadow_ratio") or calculate_upper_shadow_ratio(candidate),
                "fund_flow_score": candidate.get("main_pct"),
                "large_order_acceptance": candidate.get("main_net"),
                "index_tail_risk": env_score,
                "tail_confirm_time": datetime.now().strftime("%H:%M:%S"),
                "source": "tail_hunter_pre_ai",
                "source_payload": {
                    "ts_code": code,
                    "name": candidate.get("name"),
                    "industry": candidate.get("industry"),
                    "price": candidate.get("price"),
                    "open": candidate.get("open"),
                    "high": candidate.get("high"),
                    "low": candidate.get("low"),
                    "pre_close": candidate.get("pre_close"),
                    "volume": candidate.get("volume"),
                    "pct_chg": candidate.get("pct_chg"),
                    "turnover_rate": candidate.get("turnover_rate"),
                    "amount": candidate.get("amount"),
                    "main_net": candidate.get("main_net"),
                    "main_pct": candidate.get("main_pct"),
                    "struct_score": candidate.get("struct_score"),
                    "score": candidate.get("score"),
                    "kline_score": candidate.get("kline_score"),
                    "kline_summary": candidate.get("kline_summary"),
                    "kline_break_up": candidate.get("kline_break_up"),
                    "vwap_position_method": "vwap_or_intraday_midpoint_proxy",
                },
            }
        )
    return upsert_shadow_rows(date_text, rows)
