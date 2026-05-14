#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtest post-close KPL evidence chains with read-only local artifacts."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
OUTPUT_PATH = KAIPANLA_TRACK_PATH
SCHEMA_VERSION = "kpl_key_sample_backtest_v1"
EVIDENCE_SOURCES = ("review", "historical", "auto")


class StockOutcome(TypedDict):
    code: str
    name: str
    present_in_next_limitup_pool: bool
    next_primary_sector: str
    next_concepts: str
    next_turnover_rate: float
    next_board_text: str
    next_pct_chg: float


class EventResult(TypedDict):
    event_type: str
    date: str
    next_date: str
    name: str
    code: str
    source_sector: str
    evidence: dict[str, Any]
    outcome: dict[str, Any]
    verdict: str
    reason: str


@dataclass(frozen=True)
class LimitupRow:
    code: str
    name: str
    primary_sector: str
    concepts: str
    turnover_rate: float
    board_text: str
    sector_hint: str
    latest_price: float
    pct_chg: float


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest KPL post-close key sample chains.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--source", choices=EVIDENCE_SOURCES, default="review")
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


def review_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"


def historical_evidence_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"historical_evidence_{date_key}.json"


def limitup_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json"


def available_review_dates(start: str, end: str) -> list[str]:
    dates: list[str] = []
    for path in sorted(TRACK_PATH.glob("data_harbor_daily_review_*.json")):
        date_key = path.stem.rsplit("_", 1)[-1]
        if start <= date_key <= end:
            dates.append(date_key)
    return dates


def available_historical_dates(start: str, end: str) -> list[str]:
    dates: list[str] = []
    for path in sorted(KAIPANLA_TRACK_PATH.glob("historical_evidence_*.json")):
        date_key = path.stem.rsplit("_", 1)[-1]
        if start <= date_key <= end:
            dates.append(date_key)
    return dates


def available_evidence_dates(start: str, end: str, source: str) -> list[str]:
    if source == "review":
        return available_review_dates(start, end)
    if source == "historical":
        return available_historical_dates(start, end)
    return sorted(set(available_review_dates(start, end)) | set(available_historical_dates(start, end)))


def read_evidence(date_key: str, source: str) -> dict[str, Any]:
    if source == "review":
        return read_json(review_path(date_key))
    if source == "historical":
        return read_json(historical_evidence_path(date_key))
    review = read_json(review_path(date_key))
    if review:
        return review
    return read_json(historical_evidence_path(date_key))


def historical_evidence_ready(evidence: dict[str, Any]) -> bool:
    if evidence.get("reconstruction_mode") != "historical_reconstructed":
        return True
    supplement = evidence.get("kpl_supplement", {})
    diagnostics = supplement.get("diagnostics", {}) if isinstance(supplement, dict) else {}
    if not isinstance(diagnostics, dict):
        return False
    limitup_pool = diagnostics.get("limitup_pool", {})
    morning = diagnostics.get("morning_bidding", {})
    rise_fall = diagnostics.get("rise_fall_analysis", {})
    if not isinstance(limitup_pool, dict) or not isinstance(morning, dict) or not isinstance(rise_fall, dict):
        return False
    return (
        bool(evidence.get("top_sectors"))
        and bool(limitup_pool.get("ready"))
        and bool(morning.get("ready"))
        and bool(rise_fall.get("ready"))
    )


def eligible_evidence_dates(start: str, end: str, source: str) -> list[str]:
    dates: list[str] = []
    for date_key in available_evidence_dates(start, end, source):
        evidence = read_evidence(date_key, source)
        if not evidence:
            continue
        if historical_evidence_ready(evidence):
            dates.append(date_key)
    return dates


def available_limitup_dates() -> list[str]:
    dates: list[str] = []
    for path in sorted(KAIPANLA_TRACK_PATH.glob("limitup_perf_*.json")):
        date_key = path.stem.rsplit("_", 1)[-1]
        if date_key.isdigit() and len(date_key) == 8:
            dates.append(date_key)
    return dates


def next_available_date(date_key: str, candidates: list[str]) -> str:
    for candidate in candidates:
        if candidate > date_key:
            return candidate
    return ""


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def parse_limitup_rows(date_key: str) -> list[LimitupRow]:
    data = read_json(limitup_path(date_key))
    info = data.get("info", [])
    if not isinstance(info, list) or not info or not isinstance(info[0], list):
        return []

    rows: list[LimitupRow] = []
    for raw_row in info[0]:
        if not isinstance(raw_row, list) or len(raw_row) < 23:
            continue
        rows.append(
            LimitupRow(
                code=str(raw_row[0]),
                name=str(raw_row[1]),
                primary_sector=str(raw_row[5]),
                concepts=str(raw_row[12]),
                turnover_rate=float_value(raw_row[14]),
                board_text=str(raw_row[18]),
                sector_hint=str(raw_row[19]),
                latest_price=float_value(raw_row[21]),
                pct_chg=float_value(raw_row[22]),
            )
        )
    return rows


def parse_limitup_pool_rows(date_key: str, source: str) -> list[LimitupRow]:
    if source != "historical":
        return parse_limitup_rows(date_key)
    evidence = read_json(historical_evidence_path(date_key))
    raw_rows = evidence.get("limitup_pool", [])
    if not isinstance(raw_rows, list):
        return parse_limitup_rows(date_key)
    rows: list[LimitupRow] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict):
            continue
        rows.append(
            LimitupRow(
                code=str(raw_row.get("code", "")),
                name=str(raw_row.get("name", "")),
                primary_sector=str(raw_row.get("primary_sector", "")),
                concepts=str(raw_row.get("concepts", "")),
                turnover_rate=float_value(raw_row.get("turnover_rate")),
                board_text=str(raw_row.get("board_text", "")),
                sector_hint=str(raw_row.get("sector_hint", "")),
                latest_price=float_value(raw_row.get("latest_price")),
                pct_chg=float_value(raw_row.get("pct_chg")),
            )
        )
    if rows:
        return rows
    return parse_limitup_rows(date_key)


def rows_by_code(rows: list[LimitupRow]) -> dict[str, LimitupRow]:
    return {row.code: row for row in rows}


def rows_by_name(rows: list[LimitupRow]) -> dict[str, LimitupRow]:
    return {row.name: row for row in rows}


def sector_rank_map(review: dict[str, Any]) -> dict[str, dict[str, int]]:
    sector_map: dict[str, dict[str, int]] = {}
    sectors = review.get("top_sectors", [])
    if not isinstance(sectors, list):
        return sector_map
    for index, row in enumerate(sectors, start=1):
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", ""))
        if not name:
            continue
        sector_map[name] = {
            "rank": index,
            "count": int(row.get("count", 0) or 0),
        }
    return sector_map


def stock_outcome(stock: LimitupRow | None, code: str, name: str) -> StockOutcome:
    if stock is None:
        return {
            "code": code,
            "name": name,
            "present_in_next_limitup_pool": False,
            "next_primary_sector": "",
            "next_concepts": "",
            "next_turnover_rate": 0.0,
            "next_board_text": "",
            "next_pct_chg": 0.0,
        }
    return {
        "code": stock.code,
        "name": stock.name,
        "present_in_next_limitup_pool": True,
        "next_primary_sector": stock.primary_sector,
        "next_concepts": stock.concepts,
        "next_turnover_rate": stock.turnover_rate,
        "next_board_text": stock.board_text,
        "next_pct_chg": stock.pct_chg,
    }


def stock_verdict(outcome: StockOutcome) -> tuple[str, str]:
    if not outcome["present_in_next_limitup_pool"]:
        return ("miss", "next_day_not_in_limitup_pool")
    if outcome["next_pct_chg"] >= 9.8:
        return ("hit", "next_day_limitup_pool_and_pct_ge_9_8")
    return ("weak_hit", "next_day_limitup_pool_but_pct_below_9_8")


def sector_verdict(source_sector: str, source_count: int, next_sector_map: dict[str, dict[str, int]]) -> tuple[dict[str, Any], str, str]:
    next_info = next_sector_map.get(source_sector, {})
    next_rank = int(next_info.get("rank", 0) or 0)
    next_count = int(next_info.get("count", 0) or 0)
    outcome = {
        "next_rank": next_rank,
        "next_count": next_count,
        "ranked_next_day": bool(next_rank),
        "source_count": source_count,
    }
    if next_rank and next_rank <= 3 and next_count >= max(3, int(source_count * 0.6)):
        return (outcome, "hit", "sector_stayed_top3_with_count_retention")
    if next_rank and next_rank <= 6:
        return (outcome, "weak_hit", "sector_stayed_top6_but_not_strong")
    return (outcome, "miss", "sector_not_sustained_in_next_review")


def find_stock_by_name(name: str, current_rows: dict[str, LimitupRow], next_rows: dict[str, LimitupRow]) -> tuple[str, LimitupRow | None]:
    current = current_rows.get(name)
    if current is not None:
        return (current.code, next_rows.get(current.code))
    next_row = next_rows.get(name)
    if next_row is not None:
        return (next_row.code, next_row)
    return ("", None)


def board_strength(board_text: str) -> int:
    days_boards = re.search(r"\d+天(\d+)板", board_text)
    if days_boards:
        return int(days_boards.group(1))
    straight_boards = re.search(r"(\d+)连板", board_text)
    if straight_boards:
        return int(straight_boards.group(1))
    plain_boards = re.search(r"(\d+)板", board_text)
    if plain_boards:
        return int(plain_boards.group(1))
    if "首板" in board_text:
        return 1
    return 0


def carry_candidate_score(row: LimitupRow, sector: str) -> float:
    concept_bonus = 5.0 if sector and sector in row.concepts else 0.0
    turnover_bonus = min(max(row.turnover_rate, 0.0), 30.0) / 10.0
    return board_strength(row.board_text) * 10.0 + concept_bonus + turnover_bonus


def select_carry_candidates(rows: list[LimitupRow], sector: str, limit: int) -> list[LimitupRow]:
    candidates = [row for row in rows if row.primary_sector == sector or (sector and sector in row.concepts)]
    candidates.sort(key=lambda row: carry_candidate_score(row, sector), reverse=True)
    return candidates[:limit]


def kpl_supplement(review: dict[str, Any]) -> dict[str, Any]:
    supplement = review.get("kpl_supplement", {})
    return supplement if isinstance(supplement, dict) else {}


def morning_bidding_rows(review: dict[str, Any]) -> list[dict[str, Any]]:
    rows = kpl_supplement(review).get("morning_bidding", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def sharp_withdrawal_codes(review: dict[str, Any]) -> set[str]:
    rows = kpl_supplement(review).get("sharp_withdrawal", [])
    if not isinstance(rows, list):
        return set()
    return {str(row.get("code", "")) for row in rows if isinstance(row, dict) and str(row.get("code", ""))}


def auction_score(row: dict[str, Any]) -> float:
    auction_pct = float_value(row.get("auction_pct"))
    auction_net = float_value(row.get("auction_net"))
    turnover_pct = float_value(row.get("auction_turnover_pct"))
    return auction_pct * 10.0 + auction_net / 10000000.0 + turnover_pct


def auction_matches_sector(row: dict[str, Any], sector: str) -> bool:
    concepts = str(row.get("concepts", ""))
    return bool(sector and sector in concepts)


def positive_auction_confirmation(row: dict[str, Any]) -> bool:
    return float_value(row.get("auction_pct")) >= 0.0 and float_value(row.get("auction_net")) > 0.0


def build_composite_auction_events(
    date_key: str,
    next_date: str,
    review: dict[str, Any],
    next_review: dict[str, Any],
    next_rows_by_code: dict[str, LimitupRow],
) -> list[EventResult]:
    events: list[EventResult] = []
    sectors = review.get("top_sectors", [])
    if not isinstance(sectors, list):
        return events
    excluded_codes = sharp_withdrawal_codes(review)
    next_morning = morning_bidding_rows(next_review)
    for sector_index, sector_row in enumerate(sectors[:3], start=1):
        if not isinstance(sector_row, dict):
            continue
        sector = str(sector_row.get("name", ""))
        count = int(sector_row.get("count", 0) or 0)
        if count < 8:
            continue
        matched = [
            row
            for row in next_morning
            if auction_matches_sector(row, sector) and str(row.get("code", "")) not in excluded_codes
        ]
        matched.sort(key=auction_score, reverse=True)
        for row in matched[:5]:
            code = str(row.get("code", ""))
            name = str(row.get("name", ""))
            outcome = stock_outcome(next_rows_by_code.get(code), code, name)
            verdict, reason = stock_verdict(outcome)
            events.append(
                {
                    "event_type": "combo_strong_sector_next_auction_watchlist",
                    "date": date_key,
                    "next_date": next_date,
                    "name": name,
                    "code": code,
                    "source_sector": sector,
                    "evidence": {
                        "sector": sector,
                        "sector_rank": sector_index,
                        "source_count": count,
                        "auction_pct": row.get("auction_pct"),
                        "auction_net": row.get("auction_net"),
                        "auction_turnover_pct": row.get("auction_turnover_pct"),
                        "concepts": row.get("concepts"),
                        "auction_score": round(auction_score(row), 4),
                        "risk_exclusion_applied": True,
                    },
                    "outcome": dict(outcome),
                    "verdict": verdict,
                    "reason": reason,
                }
            )
        positive_matched = [row for row in matched if positive_auction_confirmation(row)]
        for row in positive_matched[:5]:
            code = str(row.get("code", ""))
            name = str(row.get("name", ""))
            outcome = stock_outcome(next_rows_by_code.get(code), code, name)
            verdict, reason = stock_verdict(outcome)
            events.append(
                {
                    "event_type": "combo_strong_sector_next_auction_positive",
                    "date": date_key,
                    "next_date": next_date,
                    "name": name,
                    "code": code,
                    "source_sector": sector,
                    "evidence": {
                        "sector": sector,
                        "sector_rank": sector_index,
                        "source_count": count,
                        "auction_pct": row.get("auction_pct"),
                        "auction_net": row.get("auction_net"),
                        "auction_turnover_pct": row.get("auction_turnover_pct"),
                        "concepts": row.get("concepts"),
                        "auction_score": round(auction_score(row), 4),
                        "risk_exclusion_applied": True,
                    },
                    "outcome": dict(outcome),
                    "verdict": verdict,
                    "reason": reason,
                }
            )
    return events


def build_sector_events(date_key: str, next_date: str, review: dict[str, Any], next_review: dict[str, Any]) -> list[EventResult]:
    events: list[EventResult] = []
    next_sector_map = sector_rank_map(next_review)
    sectors = review.get("top_sectors", [])
    if not isinstance(sectors, list):
        return events
    for row in sectors[:3]:
        if not isinstance(row, dict):
            continue
        sector = str(row.get("name", ""))
        count = int(row.get("count", 0) or 0)
        outcome, verdict, reason = sector_verdict(sector, count, next_sector_map)
        events.append(
            {
                "event_type": "sector_continuation",
                "date": date_key,
                "next_date": next_date,
                "name": sector,
                "code": "",
                "source_sector": sector,
                "evidence": {"source_count": count, "source_rank": len(events) + 1},
                "outcome": outcome,
                "verdict": verdict,
                "reason": reason,
            }
        )
    return events


def build_strong_sector_carry_events(
    date_key: str,
    next_date: str,
    review: dict[str, Any],
    current_rows: list[LimitupRow],
    next_rows_by_code: dict[str, LimitupRow],
) -> list[EventResult]:
    events: list[EventResult] = []
    sectors = review.get("top_sectors", [])
    if not isinstance(sectors, list):
        return events
    for sector_index, sector_row in enumerate(sectors[:3], start=1):
        if not isinstance(sector_row, dict):
            continue
        sector = str(sector_row.get("name", ""))
        count = int(sector_row.get("count", 0) or 0)
        if count < 8:
            continue
        for candidate in select_carry_candidates(current_rows, sector, 3):
            outcome = stock_outcome(next_rows_by_code.get(candidate.code), candidate.code, candidate.name)
            verdict, reason = stock_verdict(outcome)
            events.append(
                {
                    "event_type": "strong_sector_carry_candidate",
                    "date": date_key,
                    "next_date": next_date,
                    "name": candidate.name,
                    "code": candidate.code,
                    "source_sector": sector,
                    "evidence": {
                        "sector": sector,
                        "sector_rank": sector_index,
                        "source_count": count,
                        "board_text": candidate.board_text,
                        "concepts": candidate.concepts,
                        "candidate_score": round(carry_candidate_score(candidate, sector), 4),
                    },
                    "outcome": dict(outcome),
                    "verdict": verdict,
                    "reason": reason,
                }
            )
    return events


def build_stock_events(
    date_key: str,
    next_date: str,
    review: dict[str, Any],
    current_rows_by_name: dict[str, LimitupRow],
    next_rows_by_code: dict[str, LimitupRow],
    next_rows_by_name: dict[str, LimitupRow],
) -> list[EventResult]:
    events: list[EventResult] = []
    morning = morning_bidding_rows(review)
    if isinstance(morning, list):
        for row in morning[:10]:
            if not isinstance(row, dict):
                continue
            code = str(row.get("code", ""))
            name = str(row.get("name", ""))
            next_stock = next_rows_by_code.get(code)
            outcome = stock_outcome(next_stock, code, name)
            verdict, reason = stock_verdict(outcome)
            events.append(
                {
                    "event_type": "morning_bidding_top",
                    "date": date_key,
                    "next_date": next_date,
                    "name": name,
                    "code": code,
                    "source_sector": "",
                    "evidence": {
                        "auction_pct": row.get("auction_pct"),
                        "auction_net": row.get("auction_net"),
                        "auction_turnover_pct": row.get("auction_turnover_pct"),
                        "concepts": row.get("concepts"),
                    },
                    "outcome": dict(outcome),
                    "verdict": verdict,
                    "reason": reason,
                }
            )

    sectors = review.get("top_sectors", [])
    if isinstance(sectors, list):
        for row in sectors[:3]:
            if not isinstance(row, dict):
                continue
            sector = str(row.get("name", ""))
            stocks = row.get("stocks", [])
            if not isinstance(stocks, list) or not stocks:
                continue
            name = str(stocks[0])
            code, next_stock = find_stock_by_name(name, current_rows_by_name, next_rows_by_name)
            outcome = stock_outcome(next_stock, code, name)
            verdict, reason = stock_verdict(outcome)
            events.append(
                {
                    "event_type": "sector_representative_stock",
                    "date": date_key,
                    "next_date": next_date,
                    "name": name,
                    "code": code,
                    "source_sector": sector,
                    "evidence": {"sector": sector, "sector_rank": sectors.index(row) + 1},
                    "outcome": dict(outcome),
                    "verdict": verdict,
                    "reason": reason,
                }
            )
    return events


def build_risk_events(
    date_key: str,
    next_date: str,
    review: dict[str, Any],
    next_rows_by_code: dict[str, LimitupRow],
) -> list[EventResult]:
    events: list[EventResult] = []
    withdrawals = kpl_supplement(review).get("sharp_withdrawal", [])
    if not isinstance(withdrawals, list):
        return events
    for row in withdrawals:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", ""))
        name = str(row.get("name", ""))
        next_stock = next_rows_by_code.get(code)
        outcome = stock_outcome(next_stock, code, name)
        if outcome["present_in_next_limitup_pool"]:
            verdict = "risk_failed"
            reason = "withdrawal_sample_returned_to_next_day_limitup_pool"
        else:
            verdict = "risk_hit"
            reason = "withdrawal_sample_not_in_next_day_limitup_pool"
        events.append(
            {
                "event_type": "sharp_withdrawal_risk",
                "date": date_key,
                "next_date": next_date,
                "name": name,
                "code": code,
                "source_sector": "",
                "evidence": {
                    "high_pct": row.get("high_pct"),
                    "retreat_pct": row.get("retreat_pct"),
                    "close_pct": row.get("close_pct"),
                },
                "outcome": dict(outcome),
                "verdict": verdict,
                "reason": reason,
            }
        )
    return events


def summarize_events(events: list[EventResult]) -> dict[str, Any]:
    by_type: dict[str, dict[str, Any]] = {}
    for event in events:
        bucket = by_type.setdefault(
            event["event_type"],
            {"total": 0, "hit": 0, "weak_hit": 0, "miss": 0, "risk_hit": 0, "risk_failed": 0},
        )
        bucket["total"] += 1
        verdict = event["verdict"]
        bucket[verdict] = int(bucket.get(verdict, 0)) + 1
    for bucket in by_type.values():
        total = max(int(bucket["total"]), 1)
        positive = int(bucket.get("hit", 0)) + int(bucket.get("weak_hit", 0)) + int(bucket.get("risk_hit", 0))
        bucket["positive_rate"] = round(positive / total, 4)
    return {
        "total_events": len(events),
        "by_type": by_type,
    }


def verdict_counter(events: list[EventResult]) -> dict[str, Any]:
    counts = {"total": len(events), "hit": 0, "weak_hit": 0, "miss": 0, "risk_hit": 0, "risk_failed": 0}
    for event in events:
        verdict = event["verdict"]
        counts[verdict] = int(counts.get(verdict, 0)) + 1
    total = max(int(counts["total"]), 1)
    positive = int(counts.get("hit", 0)) + int(counts.get("weak_hit", 0)) + int(counts.get("risk_hit", 0))
    counts["positive_rate"] = round(positive / total, 4)
    return counts


def summarize_ranked_groups(events: list[EventResult], event_type: str) -> dict[str, Any]:
    grouped: dict[tuple[str, str], list[EventResult]] = {}
    for event in events:
        if event["event_type"] != event_type:
            continue
        key = (event["date"], event["source_sector"])
        grouped.setdefault(key, []).append(event)
    summary: dict[str, Any] = {}
    for limit in (1, 2, 3, 5):
        selected: list[EventResult] = []
        for group_events in grouped.values():
            selected.extend(group_events[:limit])
        summary[f"top_{limit}"] = verdict_counter(selected)
    summary["group_count"] = len(grouped)
    return summary


def summarize_sector_continuation_edges(events: list[EventResult]) -> dict[str, Any]:
    sector_events = [event for event in events if event["event_type"] == "sector_continuation"]
    by_rank: dict[str, Any] = {}
    for rank in (1, 2, 3):
        rank_events = [event for event in sector_events if int(event["evidence"].get("source_rank", 0) or 0) == rank]
        by_rank[str(rank)] = verdict_counter(rank_events)
    strong_events = [event for event in sector_events if int(event["evidence"].get("source_count", 0) or 0) >= 8]
    return {
        "rank": by_rank,
        "source_count_ge_8": verdict_counter(strong_events),
    }


def summarize_derived_metrics(events: list[EventResult]) -> dict[str, Any]:
    return {
        "sector_continuation": summarize_sector_continuation_edges(events),
        "combo_strong_sector_next_auction_watchlist_ranked": summarize_ranked_groups(
            events,
            "combo_strong_sector_next_auction_watchlist",
        ),
        "combo_strong_sector_next_auction_positive_ranked": summarize_ranked_groups(
            events,
            "combo_strong_sector_next_auction_positive",
        ),
    }


def build_backtest(start: str, end: str, source: str) -> dict[str, Any]:
    evidence_dates = available_evidence_dates(start, end, source)
    eligible_dates = eligible_evidence_dates(start, end, source)
    limitup_dates = available_limitup_dates()
    next_date_candidates = limitup_dates if source == "review" else eligible_dates
    events: list[EventResult] = []
    skipped: list[dict[str, Any]] = []
    for date_key in evidence_dates:
        review = read_evidence(date_key, source)
        if source != "review" and not historical_evidence_ready(review):
            skipped.append({"date": date_key, "reason": "historical_evidence_not_ready"})
            continue
        next_date = next_available_date(date_key, next_date_candidates)
        if not next_date:
            skipped.append({"date": date_key, "reason": "missing_next_limitup_perf"})
            continue
        next_review = read_evidence(next_date, source)
        if not next_review:
            skipped.append({"date": date_key, "next_date": next_date, "reason": "missing_next_evidence"})
        current_rows = parse_limitup_pool_rows(date_key, source)
        next_rows = parse_limitup_pool_rows(next_date, source)
        if not current_rows or not next_rows:
            skipped.append({"date": date_key, "next_date": next_date, "reason": "missing_limitup_rows"})
            continue
        current_by_name = rows_by_name(current_rows)
        next_by_code = rows_by_code(next_rows)
        next_by_name = rows_by_name(next_rows)
        if next_review:
            events.extend(build_sector_events(date_key, next_date, review, next_review))
            events.extend(build_composite_auction_events(date_key, next_date, review, next_review, next_by_code))
        events.extend(build_strong_sector_carry_events(date_key, next_date, review, current_rows, next_by_code))
        events.extend(build_stock_events(date_key, next_date, review, current_by_name, next_by_code, next_by_name))
        events.extend(build_risk_events(date_key, next_date, review, next_by_code))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": start,
        "end": end,
        "source": source,
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "evidence_dates": evidence_dates,
        "eligible_evidence_dates": eligible_dates,
        "skipped": skipped,
        "summary": summarize_events(events),
        "derived_metrics": summarize_derived_metrics(events),
        "events": events,
    }


def output_path(start: str, end: str, source: str) -> Path:
    if source == "review":
        return OUTPUT_PATH / f"key_sample_backtest_{start}_{end}.json"
    return OUTPUT_PATH / f"key_sample_backtest_{source}_{start}_{end}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    start = resolve_date_key(str(args.start))
    end = resolve_date_key(str(args.end))
    if end < start:
        raise ValueError(f"end before start: {start} > {end}")
    source = str(args.source)
    payload = build_backtest(start, end, source)
    if args.write:
        path = output_path(start, end, source)
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"], "skipped": payload["skipped"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
