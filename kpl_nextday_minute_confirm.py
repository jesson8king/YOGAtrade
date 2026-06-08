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
RECLAIM_CONFIRM_POINTS = 2
ROLE_PRIORITY_DECISION_HORIZON = "09:45"

sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_L2, KaipanlaClient


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Confirm read-only KPL next-day watchlist.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--watchlist", required=True)
    parser.add_argument("--top-per-sector", type=int, default=3)
    parser.add_argument("--auction-artifact", default="")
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


def normalize_date_key(value: Any) -> str:
    digits = "".join(char for char in str(value) if char.isdigit())
    if len(digits) < 8:
        return ""
    return digits[:8]


def minute_key(value: str) -> tuple[int, int] | None:
    parts = str(value).split(":")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def within_decision_horizon(value: str) -> bool:
    current = minute_key(value)
    horizon = minute_key(ROLE_PRIORITY_DECISION_HORIZON)
    return current is not None and horizon is not None and current <= horizon


def actionable_reclaim_time(value: str) -> str:
    text = str(value)
    if not text:
        return ""
    return text if within_decision_horizon(text) else ""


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


def trend_cache_payload(target_date: str, code: str) -> dict[str, Any]:
    normalized = str(code)
    for path in (
        KAIPANLA_TRACK_PATH / f"trend_rt_{normalized}_{target_date}.json",
        KAIPANLA_TRACK_PATH / f"stock_trend_hist_{normalized}_{target_date}.json",
    ):
        payload = read_json(path)
        if payload:
            return payload
    return {}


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


def auction_payload_day(payload: dict[str, Any]) -> str:
    if not payload:
        return ""
    return str(payload.get("day", payload.get("Day", payload.get("date", ""))))


def auction_payload_day_status(day_key: str, target_date: str) -> str:
    if not day_key:
        return "missing_payload_day"
    if day_key == target_date:
        return "matched"
    return "mismatched"


def auction_score(row: dict[str, Any]) -> float:
    return float_value(row.get("auction_pct")) * 10.0 + float_value(row.get("auction_net")) / 10000000.0 + float_value(row.get("auction_turnover_pct"))


def positive_auction(row: dict[str, Any]) -> bool:
    return float_value(row.get("auction_pct")) >= 0.0 and float_value(row.get("auction_net")) > 0.0


def preferred_sample_map(watchlist: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = watchlist.get("preferred_samples", [])
    if not isinstance(rows, list):
        return {}
    mapped: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", ""))
        if not code:
            continue
        mapped[code] = row
    return mapped


def unresolved_preferred_samples(watchlist: dict[str, Any]) -> list[dict[str, Any]]:
    rows = watchlist.get("preferred_samples", [])
    if not isinstance(rows, list):
        return []
    return [
        row
        for row in rows
        if isinstance(row, dict)
        and (not str(row.get("code", "")) or str(row.get("code_resolution_status", "")) == "unresolved")
    ]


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


def reclaim_condition(row: list[Any], preclose: float, require_vwap: bool) -> bool:
    price = float_value(row[1])
    avg_price = float_value(row[2])
    if price < preclose:
        return False
    return not (require_vwap and avg_price > 0.0 and price < avg_price)


def first_touch_time(rows: list[list[Any]], preclose: float, require_vwap: bool) -> str:
    for row in rows:
        if reclaim_condition(row, preclose, require_vwap):
            return str(row[0])
    return ""


def first_reclaim_time(rows: list[list[Any]], preclose: float, require_vwap: bool) -> str:
    streak = 0
    for row in rows:
        if reclaim_condition(row, preclose, require_vwap):
            streak += 1
            if streak >= RECLAIM_CONFIRM_POINTS:
                return str(row[0])
        else:
            streak = 0
    return ""


def reclaim_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    rows = trend_rows(payload)
    preclose = float_value(payload.get("preclose_px"))
    begin_px = float_value(payload.get("begin_px"))
    if preclose <= 0.0 or not rows:
        return {"ready": False, "reason": "missing_preclose_or_trend_rows"}
    morning = [row for row in rows if "09:30" <= str(row[0]) <= "11:30"]
    if not morning:
        return {"ready": False, "reason": "missing_morning_window"}
    open_price = begin_px if begin_px > 0.0 else float_value(morning[0][1])
    prices = [float_value(row[1]) for row in morning]
    return {
        "ready": True,
        "reason": "",
        "open_pct": pct(open_price, preclose),
        "weak_open": open_price < preclose,
        "reclaim_confirm_points": RECLAIM_CONFIRM_POINTS,
        "first_touch_positive_time": first_touch_time(morning, preclose, False),
        "first_touch_positive_vwap_time": first_touch_time(morning, preclose, True),
        "first_positive_time": first_reclaim_time(morning, preclose, False),
        "first_positive_vwap_time": first_reclaim_time(morning, preclose, True),
        "morning_max_pct": pct(max(prices), preclose),
        "morning_min_pct": pct(min(prices), preclose),
        "morning_last_pct": pct(prices[-1], preclose),
        "morning_points": len(morning),
    }


def minute_locked(metrics: dict[str, Any]) -> bool:
    return bool(metrics.get("ready")) and float_value(metrics.get("min_0931_0945_pct")) >= 8.0 and float_value(metrics.get("avg_support_ratio")) >= 0.5


def build_auction_candidates(watchlist: dict[str, Any], rows: list[dict[str, Any]], top_per_sector: int) -> list[dict[str, Any]]:
    exclusions = set(str(code) for code in watchlist.get("risk_exclusion_codes", []) if str(code))
    preferred = preferred_sample_map(watchlist)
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
            sample = preferred.get(str(item.get("code", "")), {})
            item["source_sector"] = sector_name
            item["source_sector_rank"] = int(sector.get("rank", 0) or 0)
            item["source_sector_count"] = int(sector.get("count", 0) or 0)
            item["candidate_rank_in_sector"] = rank
            item["auction_score"] = round(auction_score(row), 4)
            item["candidate_source"] = "auction_candidate"
            item["preferred_role"] = str(sample.get("role", ""))
            item["preferred_selection_method"] = str(sample.get("selection_method", ""))
            for key in (
                "mainline_purity_status",
                "anchor_exception_review",
                "shadow_push_blocked",
                "shadow_push_block_reason_codes",
                "evidence_retained",
                "ledger_retained",
                "truth_loop_retained",
            ):
                if key in sample:
                    item[key] = sample[key]
            candidates.append(item)
    return candidates


def build_preferred_candidates(watchlist: dict[str, Any], rows: list[dict[str, Any]], existing_codes: set[str]) -> list[dict[str, Any]]:
    exclusions = set(str(code) for code in watchlist.get("risk_exclusion_codes", []) if str(code))
    row_by_code = {str(row.get("code", "")): row for row in rows if str(row.get("code", ""))}
    candidates: list[dict[str, Any]] = []
    for code, sample in preferred_sample_map(watchlist).items():
        if code in exclusions or code in existing_codes:
            continue
        matched = row_by_code.get(code, {})
        item: dict[str, Any] = {
            "code": code,
            "name": str(sample.get("name", "")),
            "source_sector": str(sample.get("source_sector", "")),
            "source_sector_rank": 0,
            "source_sector_count": 0,
            "candidate_rank_in_sector": 0,
            "auction_score": round(auction_score(matched), 4) if matched else None,
            "candidate_source": "preferred_sample",
            "preferred_role": str(sample.get("role", "")),
            "preferred_selection_method": str(sample.get("selection_method", "")),
            "code_resolution_status": str(sample.get("code_resolution_status", "resolved")),
            "mainline_purity_status": str(sample.get("mainline_purity_status", "")),
            "anchor_exception_review": bool(sample.get("anchor_exception_review", False)),
            "shadow_push_blocked": bool(sample.get("shadow_push_blocked", False)),
            "shadow_push_block_reason_codes": sample.get("shadow_push_block_reason_codes", []) if isinstance(sample.get("shadow_push_block_reason_codes", []), list) else [],
            "evidence_retained": bool(sample.get("evidence_retained", True)),
            "ledger_retained": bool(sample.get("ledger_retained", True)),
            "truth_loop_retained": bool(sample.get("truth_loop_retained", True)),
            "auction_row_present": bool(matched),
            "auction_positive": positive_auction(matched) if matched else False,
            "auction_required_bypassed": not bool(matched),
            "preferred_auction_quality_tier": preferred_auction_quality_tier(matched),
        }
        if matched:
            item.update(matched)
        candidates.append(item)
    return candidates


def preferred_auction_quality_tier(row: dict[str, Any]) -> str:
    if not row:
        return "no_auction_row"
    auction_pct = float_value(row.get("auction_pct"))
    auction_net = float_value(row.get("auction_net"))
    if auction_pct >= 0.0 and auction_net > 0.0:
        return "ok"
    if auction_pct > -2.0 and auction_net >= 0.0:
        return "weak"
    return "very_weak"


def confirm_candidates(candidates: list[dict[str, Any]], no_fetch: bool, target_date: str, cache_only: bool) -> list[dict[str, Any]]:
    if no_fetch:
        return [
            {
                **candidate,
                "trend_ready": False,
                "minute_locked": False,
                "minute_metrics": {"ready": False, "reason": "no_fetch"},
                "reclaim_metrics": {"ready": False, "reason": "no_fetch"},
            }
            for candidate in candidates
        ]
    client = None if cache_only else get_client()
    confirmed: list[dict[str, Any]] = []
    for candidate in candidates:
        code = str(candidate.get("code", ""))
        cached = trend_cache_payload(target_date, code)
        trend = cached if cached else ({} if cache_only or client is None else request_trend(client, code))
        metrics = minute_metrics(trend)
        reclaim = reclaim_metrics(trend)
        if not trend and cache_only:
            metrics = {"ready": False, "reason": "missing_trend_cache"}
            reclaim = {"ready": False, "reason": "missing_trend_cache"}
        confirmed.append(
            {
                **candidate,
                "trend_ready": bool(metrics.get("ready")),
                "minute_locked": minute_locked(metrics),
                "minute_metrics": metrics,
                "reclaim_metrics": reclaim,
            }
        )
    return confirmed


def preferred_role_row(confirmed: list[dict[str, Any]], role: str) -> dict[str, Any]:
    for row in confirmed:
        if str(row.get("preferred_role", "")) == role:
            return row
    return {}


def role_summary(row: dict[str, Any]) -> dict[str, Any]:
    reclaim = row.get("reclaim_metrics", {})
    return {
        "code": str(row.get("code", "")),
        "name": str(row.get("name", "")),
        "candidate_source": str(row.get("candidate_source", "")),
        "preferred_role": str(row.get("preferred_role", "")),
        "reclaim_ready": bool(reclaim.get("ready")) if isinstance(reclaim, dict) else False,
        "weak_open": bool(reclaim.get("weak_open")) if isinstance(reclaim, dict) else False,
        "first_positive_time": str(reclaim.get("first_positive_time", "")) if isinstance(reclaim, dict) else "",
        "first_positive_vwap_time": str(reclaim.get("first_positive_vwap_time", "")) if isinstance(reclaim, dict) else "",
        "first_touch_positive_time": str(reclaim.get("first_touch_positive_time", "")) if isinstance(reclaim, dict) else "",
        "first_touch_positive_vwap_time": str(reclaim.get("first_touch_positive_vwap_time", "")) if isinstance(reclaim, dict) else "",
        "research_only": {
            "morning_max_pct": reclaim.get("morning_max_pct") if isinstance(reclaim, dict) else None,
            "morning_min_pct": reclaim.get("morning_min_pct") if isinstance(reclaim, dict) else None,
            "morning_last_pct": reclaim.get("morning_last_pct") if isinstance(reclaim, dict) else None,
        },
    }


def role_priority_result(
    status: str,
    continuation_priority: str,
    anchor: dict[str, Any],
    continuation: dict[str, Any],
) -> dict[str, Any]:
    return {
        "anchor_first_reclaim_required": True,
        "decision_horizon_minute": ROLE_PRIORITY_DECISION_HORIZON,
        "status": status,
        "continuation_priority": continuation_priority,
        "anchor": anchor,
        "continuation": continuation,
    }


def role_priority_review(confirmed: list[dict[str, Any]]) -> dict[str, Any]:
    anchor = preferred_role_row(confirmed, "市场最强锚样本")
    continuation = preferred_role_row(confirmed, "持续性观察样本")
    if not anchor or not continuation:
        return role_priority_result("missing_preferred_pair", "not_evaluated", role_summary(anchor), role_summary(continuation))
    anchor_summary = role_summary(anchor)
    continuation_summary = role_summary(continuation)
    if not anchor_summary["reclaim_ready"] or not continuation_summary["reclaim_ready"]:
        return role_priority_result("insufficient_trend", "not_evaluated", anchor_summary, continuation_summary)
    if not anchor_summary["weak_open"] or not continuation_summary["weak_open"]:
        return role_priority_result("not_both_weak_open", "use_standard_minute_filters", anchor_summary, continuation_summary)
    anchor_time_raw = str(anchor_summary["first_positive_vwap_time"] or anchor_summary["first_positive_time"])
    continuation_time_raw = str(continuation_summary["first_positive_vwap_time"] or continuation_summary["first_positive_time"])
    anchor_time = actionable_reclaim_time(anchor_time_raw)
    continuation_time = actionable_reclaim_time(continuation_time_raw)
    if (anchor_time_raw or continuation_time_raw) and not anchor_time and not continuation_time:
        return role_priority_result("reclaim_after_decision_horizon", "not_actionable_within_horizon", anchor_summary, continuation_summary)
    if anchor_time and (not continuation_time or anchor_time < continuation_time):
        return role_priority_result("anchor_reclaimed_first", "blocked_until_self_reclaim", anchor_summary, continuation_summary)
    if anchor_time and continuation_time and anchor_time == continuation_time:
        return role_priority_result("tie_anchor_priority", "blocked_pending_strict_reclaim", anchor_summary, continuation_summary)
    if continuation_time and (not anchor_time or continuation_time < anchor_time):
        return role_priority_result("continuation_reclaimed_first", "allowed_if_other_filters_pass", anchor_summary, continuation_summary)
    return role_priority_result("neither_reclaimed", "blocked", anchor_summary, continuation_summary)


def summarize(
    candidates: list[dict[str, Any]],
    confirmed: list[dict[str, Any]],
    preferred_dropped_unresolved: list[dict[str, Any]],
    preferred_in_exclusion: list[dict[str, Any]],
) -> dict[str, Any]:
    auction = [row for row in candidates if str(row.get("candidate_source", "")) == "auction_candidate"]
    locked = [row for row in confirmed if row.get("minute_locked")]
    ready = [row for row in confirmed if row.get("trend_ready")]
    preferred = [row for row in candidates if str(row.get("candidate_source", "")) == "preferred_sample"]
    return {
        "candidate_count": len(candidates),
        "auction_candidate_count": len(auction),
        "preferred_candidate_count": len(preferred),
        "preferred_dropped_unresolved_count": len(preferred_dropped_unresolved),
        "preferred_in_exclusion_count": len(preferred_in_exclusion),
        "trend_ready_count": len(ready),
        "minute_locked_count": len(locked),
        "trend_ready_rate": round(len(ready) / max(len(candidates), 1), 4),
        "minute_locked_rate_on_ready": round(len(locked) / max(len(ready), 1), 4),
    }


def build_payload(watchlist_path: Path, top_per_sector: int, no_fetch: bool, auction_artifact: Path | None) -> dict[str, Any]:
    watchlist = read_json(watchlist_path)
    target_date = str(watchlist.get("target_date", ""))
    cache_only = auction_artifact is not None
    client = None if no_fetch or cache_only else get_client()
    if auction_artifact is not None:
        auction_payload = read_json(auction_artifact)
    else:
        auction_payload = {} if client is None else request_morning_bidding(client)
    raw_rows = [] if no_fetch else auction_rows(auction_payload)
    payload_day = auction_payload_day(auction_payload)
    payload_day_key = normalize_date_key(payload_day)
    payload_day_status = auction_payload_day_status(payload_day_key, target_date)
    auction_rows_used = payload_day_status == "matched"
    rows = raw_rows if auction_rows_used else []
    preferred_dropped_unresolved = unresolved_preferred_samples(watchlist)
    risk_exclusion_codes = set(str(code) for code in watchlist.get("risk_exclusion_codes", []) if str(code))
    preferred_rows = watchlist.get("preferred_samples", [])
    preferred_in_exclusion = [
        row
        for row in preferred_rows
        if isinstance(row, dict) and str(row.get("code", "")) and str(row.get("code", "")) in risk_exclusion_codes
    ] if isinstance(preferred_rows, list) else []
    auction_candidates = build_auction_candidates(watchlist, rows, top_per_sector)
    preferred_candidates = build_preferred_candidates(
        watchlist,
        rows,
        {str(row.get("code", "")) for row in auction_candidates if str(row.get("code", ""))},
    )
    candidates = auction_candidates + preferred_candidates
    confirmed = confirm_candidates(candidates, no_fetch, target_date, cache_only)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "watchlist_path": str(watchlist_path),
        "source_date": str(watchlist.get("source_date", "")),
        "target_date": target_date,
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "cache_only_replay": cache_only,
        "auction_artifact_path": str(auction_artifact) if auction_artifact is not None else "",
        "auction_payload_day": payload_day,
        "auction_payload_day_key": payload_day_key,
        "auction_payload_day_status": payload_day_status,
        "auction_payload_day_matches_target": bool(payload_day_key and payload_day_key == target_date),
        "auction_rows_used": auction_rows_used,
        "auction_row_count_raw": len(raw_rows),
        "auction_row_count": len(rows),
        "top_per_sector": top_per_sector,
        "summary": summarize(candidates, confirmed, preferred_dropped_unresolved, preferred_in_exclusion),
        "preferred_samples": watchlist.get("preferred_samples", []),
        "preferred_dropped_unresolved": preferred_dropped_unresolved,
        "preferred_in_exclusion": preferred_in_exclusion,
        "auction_candidates": auction_candidates,
        "preferred_candidates": preferred_candidates,
        "candidate_count": len(candidates),
        "confirmed": confirmed,
        "role_priority_review": role_priority_review(confirmed),
        "notes": [
            "This artifact is for observation only.",
            "Preferred samples can be preserved for minute review even when they are absent from MorningBiddingList.",
            "When both anchor and continuation open weak, continuation is not prioritized if the anchor reclaims positive/VWAP first or ties in the same minute.",
            "Reclaim timing requires consecutive confirmation points and is stricter than first touch.",
            f"Role priority review only treats reclaim times at or before {ROLE_PRIORITY_DECISION_HORIZON} as actionable.",
            "Auction rows are used only when auction_payload_day matches target_date.",
            "When auction_artifact is provided, trend confirmation is replayed from same-day local caches only.",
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
    auction_artifact_value = str(args.auction_artifact)
    auction_artifact = Path(auction_artifact_value) if auction_artifact_value else None
    payload = build_payload(watchlist_path, int(args.top_per_sector), bool(args.no_fetch), auction_artifact)
    if args.write:
        path = output_path(read_json(watchlist_path))
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
