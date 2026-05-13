#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hunter_v2 shadow collector.

This collector consolidates existing intraday Hunter and tail Hunter artifacts
into an observation-only shadow file. It never calls live services, AI Gate,
Brain, alerts, watchlists, Top10, positions, or trades.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
INTRADAY_HUNTER_PATH: str = os.path.join(TRACK_PATH, "intraday_hunter")
SCHEMA_VERSION: str = "hunter_v2_shadow_collector_v1"
SHADOW_MODE: str = "shadow_only_no_routing"
LATEST_DATE_CUTOFF_HOUR: int = 15
LATEST_DATE_CUTOFF_MINUTE: int = 35
SIGNAL_TIME_FIELDS: List[str] = [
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
RAW_SOURCE_PAYLOAD_FIELDS: List[str] = [
    "ts_code",
    "code",
    "name",
    "close_price",
    "hold_days",
    "reason",
    "invalidation",
]


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def load_json_or_empty(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        return {}
    return load_json(path)


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def latest_available_date() -> str:
    paths: List[str] = []
    paths.extend(glob.glob(os.path.join(INTRADAY_HUNTER_PATH, "discoveries_*.json")))
    paths.extend(glob.glob(os.path.join(TRACK_PATH, "hunter_candidates_*.json")))
    dates: List[str] = []
    for path in paths:
        basename: str = os.path.basename(path)
        date_text: str = basename.replace("discoveries_", "").replace("hunter_candidates_", "").replace(".json", "")
        if len(date_text) == 8 and date_text.isdigit():
            dates.append(date_text)
    if not dates:
        raise FileNotFoundError("no hunter discovery or candidate artifacts found")
    return sorted(set(dates))[-1]


def reject_intraday_latest(date_text: str, now_value: datetime) -> None:
    today_text: str = now_value.strftime("%Y%m%d")
    cutoff_reached: bool = (now_value.hour, now_value.minute) >= (LATEST_DATE_CUTOFF_HOUR, LATEST_DATE_CUTOFF_MINUTE)
    if date_text == today_text and not cutoff_reached:
        raise RuntimeError(
            f"refuse implicit latest date {date_text} before "
            f"{LATEST_DATE_CUTOFF_HOUR:02d}:{LATEST_DATE_CUTOFF_MINUTE:02d}; pass --date explicitly"
        )


def load_stock_concepts() -> Dict[str, List[str]]:
    path: str = os.path.join(BASE_PATH, "concept_cache.json")
    if not os.path.exists(path):
        return {}
    data: Dict[str, Any] = load_json(path)
    raw: Any = data.get("stock_to_concepts", {})
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, List[str]] = {}
    for code, concepts in raw.items():
        if isinstance(concepts, list):
            result[str(code)] = [str(item) for item in concepts if str(item)]
    return result


def candidate_code(candidate: Mapping[str, Any]) -> str:
    code: str = str(candidate.get("ts_code") or candidate.get("code") or "").strip()
    if not code:
        return ""
    if "." in code:
        return code
    if code.startswith("6"):
        return f"{code}.SH"
    return f"{code}.SZ"


def non_empty(value: Any) -> bool:
    return value not in (None, "", [])


def filtered_source_payload(candidate: Mapping[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    for field in RAW_SOURCE_PAYLOAD_FIELDS:
        if field in candidate:
            payload[field] = candidate[field]
    return payload


def concept_match_for_candidate(
    code: str,
    discoveries: Sequence[Mapping[str, Any]],
    stock_concepts: Mapping[str, Sequence[str]],
) -> Dict[str, Any]:
    concepts: Sequence[str] = stock_concepts.get(code, [])
    if not concepts:
        return {
            "sector": "",
            "intraday_discovery_time": "",
            "sector_anomaly_count": 0,
            "sector_strength_score": None,
            "sector_match_status": "missing_stock_concepts",
        }
    concept_set: set[str] = set(str(item) for item in concepts)
    matched: List[Mapping[str, Any]] = []
    for discovery in discoveries:
        sector_name: str = str(discovery.get("sector_name", ""))
        if sector_name and sector_name in concept_set:
            matched.append(discovery)
    if not matched:
        return {
            "sector": "",
            "intraday_discovery_time": "",
            "sector_anomaly_count": 0,
            "sector_strength_score": None,
            "sector_match_status": "no_same_day_discovery_match",
        }
    best: Mapping[str, Any] = sorted(matched, key=lambda item: float(item.get("score") or 0), reverse=True)[0]
    return {
        "sector": str(best.get("sector_name", "")),
        "intraday_discovery_time": str(best.get("discovered_at", "")),
        "sector_anomaly_count": len(matched),
        "sector_strength_score": best.get("score"),
        "sector_match_status": "matched_same_day_discovery",
    }


def missing_fields_for_row(row: Mapping[str, Any], required_fields: Sequence[str]) -> List[str]:
    missing: List[str] = []
    for field in required_fields:
        if not non_empty(row.get(field)):
            missing.append(f"missing_{field}")
    return missing


def build_tail_row(
    date_text: str,
    candidate: Mapping[str, Any],
    discoveries: Sequence[Mapping[str, Any]],
    stock_concepts: Mapping[str, Sequence[str]],
) -> Dict[str, Any]:
    code: str = candidate_code(candidate)
    match: Dict[str, Any] = concept_match_for_candidate(code, discoveries, stock_concepts)
    row: Dict[str, Any] = {
        "trade_date": date_text,
        "ts_code": code,
        "name": str(candidate.get("name", "")),
        "sector": match["sector"],
        "intraday_discovery_time": match["intraday_discovery_time"],
        "sector_anomaly_count": match["sector_anomaly_count"],
        "sector_strength_score": match["sector_strength_score"],
        "stock_relative_strength": candidate.get("stock_relative_strength"),
        "vwap_position": candidate.get("vwap_position"),
        "late_volume_ratio": candidate.get("late_volume_ratio"),
        "five_min_momentum": candidate.get("five_min_momentum"),
        "tail_return_pct": candidate.get("tail_return_pct"),
        "upper_shadow_ratio": candidate.get("upper_shadow_ratio"),
        "fund_flow_score": candidate.get("fund_flow_score"),
        "large_order_acceptance": candidate.get("large_order_acceptance"),
        "index_tail_risk": candidate.get("index_tail_risk"),
        "tail_confirm_time": candidate.get("tail_confirm_time", ""),
        "entry_contract": "T+1_open_or_predeclared_low_buy_zone",
        "target_window": "T+1_to_T+2",
        "source": "hunter_candidates",
        "sector_match_status": match["sector_match_status"],
        "source_payload": filtered_source_payload(candidate),
        "source_payload_redacted_fields": [
            "entry_zone",
            "stop_loss",
            "target",
            "env_score",
            "plan_date",
            "entry_zone_low",
            "entry_zone_high",
        ],
    }
    required_existing_fields: List[str] = ["ts_code", "name"]
    missing_fields: List[str] = missing_fields_for_row(row, required_existing_fields + SIGNAL_TIME_FIELDS)
    if not match.get("sector"):
        missing_fields.append("missing_same_day_intraday_sector_match")
    if not non_empty(candidate.get("close_price")):
        missing_fields.append("missing_close_price")
    if not missing_fields:
        status: str = "shadow_ready"
    elif match.get("sector"):
        status = "discover_only"
    else:
        status = "invalid_missing_snapshot"
    row["shadow_status"] = status
    row["veto_reasons"] = missing_fields
    return row


def build_discovery_row(date_text: str, discovery: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "trade_date": date_text,
        "ts_code": "",
        "name": "",
        "sector": str(discovery.get("sector_name", "")),
        "intraday_discovery_time": str(discovery.get("discovered_at", "")),
        "sector_anomaly_count": 1,
        "sector_strength_score": discovery.get("score"),
        "stock_relative_strength": None,
        "vwap_position": None,
        "late_volume_ratio": None,
        "five_min_momentum": None,
        "tail_return_pct": None,
        "upper_shadow_ratio": None,
        "fund_flow_score": None,
        "large_order_acceptance": None,
        "index_tail_risk": None,
        "tail_confirm_time": "",
        "shadow_status": "sector_discovery_only",
        "veto_reasons": ["missing_stock_candidate_snapshot"],
        "entry_contract": "",
        "target_window": "",
        "source": "intraday_discovery",
        "sector_match_status": "sector_only",
        "source_payload": dict(discovery),
    }


def load_discoveries(date_text: str) -> List[Dict[str, Any]]:
    path: str = os.path.join(INTRADAY_HUNTER_PATH, f"discoveries_{date_text}.json")
    data: Dict[str, Any] = load_json_or_empty(path)
    rows: List[Dict[str, Any]] = []
    for item in data.get("discoveries", []):
        if isinstance(item, dict):
            rows.append(item)
    return rows


def load_candidates(date_text: str) -> List[Dict[str, Any]]:
    path: str = os.path.join(TRACK_PATH, f"hunter_candidates_{date_text}.json")
    data: Dict[str, Any] = load_json_or_empty(path)
    rows: List[Dict[str, Any]] = []
    for item in data.get("candidates", []):
        if isinstance(item, dict):
            rows.append(item)
    return rows


def summarize_rows(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    statuses: Dict[str, int] = {}
    for row in rows:
        status: str = str(row.get("shadow_status", "unknown"))
        statuses[status] = statuses.get(status, 0) + 1
    return {
        "total_rows": len(rows),
        "status_counts": statuses,
        "shadow_ready_count": statuses.get("shadow_ready", 0),
        "discover_only_count": statuses.get("discover_only", 0),
        "invalid_count": statuses.get("invalid_missing_snapshot", 0),
        "sector_discovery_only_count": statuses.get("sector_discovery_only", 0),
    }


def build_shadow(date_text: str) -> Dict[str, Any]:
    discoveries: List[Dict[str, Any]] = load_discoveries(date_text)
    candidates: List[Dict[str, Any]] = load_candidates(date_text)
    stock_concepts: Dict[str, List[str]] = load_stock_concepts()
    rows: List[Dict[str, Any]] = []
    for discovery in discoveries:
        rows.append(build_discovery_row(date_text, discovery))
    for candidate in candidates:
        rows.append(build_tail_row(date_text, candidate, discoveries, stock_concepts))
    summary: Dict[str, Any] = summarize_rows(rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": SHADOW_MODE,
        "strategy": "hunter_v2",
        "date": date_text,
        "operation_decision": "shadow_collected_not_replayable",
        "routing": {
            "stock_pipeline": "disabled",
            "ai_gate": "disabled",
            "brain": "disabled",
            "alerts": "disabled",
            "watchlist": "disabled",
            "top10": "disabled",
            "positions": "disabled",
        },
        "source_files": {
            "discoveries": os.path.join(INTRADAY_HUNTER_PATH, f"discoveries_{date_text}.json"),
            "hunter_candidates": os.path.join(TRACK_PATH, f"hunter_candidates_{date_text}.json"),
        },
        "summary": summary,
        "rows": rows,
        "next_action": "collect real signal-time snapshots before hunter_v2 replay",
    }


def main(argv: Sequence[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Build hunter_v2 shadow artifact without routing.")
    parser.add_argument("--date", default="", help="YYYYMMDD; defaults to latest existing hunter artifact date")
    parser.add_argument("--dry-run", action="store_true")
    args: argparse.Namespace = parser.parse_args(list(argv))
    explicit_date: bool = bool(args.date)
    date_text: str = str(args.date or latest_available_date())
    if not explicit_date:
        reject_intraday_latest(date_text, datetime.now())
    payload: Dict[str, Any] = build_shadow(date_text)
    if not args.dry_run:
        dated_path: str = os.path.join(TRACK_PATH, f"hunter_v2_shadow_{date_text}.json")
        latest_path: str = os.path.join(TRACK_PATH, "hunter_v2_shadow_latest.json")
        write_json_atomic(dated_path, payload)
        write_json_atomic(latest_path, payload)
        payload["output_path"] = dated_path
        payload["latest_path"] = latest_path
    print(
        json.dumps(
            {
                "operation_decision": payload["operation_decision"],
                "date": payload["date"],
                "summary": payload["summary"],
                "output_path": payload.get("output_path", ""),
                "latest_path": payload.get("latest_path", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
