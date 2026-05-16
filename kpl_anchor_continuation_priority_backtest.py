#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build read-only evidence for anchor-led continuation priority samples."""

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
SCHEMA_VERSION = "kpl_anchor_continuation_priority_backtest_v1"
MIN_EFFECTIVE_PAIR_COUNT = 30
LIMIT_LIKE_PCT = 9.7
ANCHOR_ROLE = "市场最强锚样本"
CONTINUATION_ROLE = "持续性观察样本"
PRIORITY_EFFECTIVE_STATUSES = {
    "anchor_reclaimed_first",
    "continuation_reclaimed_first",
    "tie_anchor_priority",
    "reclaim_after_decision_horizon",
    "neither_reclaimed",
}

sys.path.insert(0, str(BASE_PATH))

from kpl_minute_confirmation_backtest import fetch_stock_trend_history, full_day_outcome
from kpl_nextday_minute_confirm import ROLE_PRIORITY_DECISION_HORIZON, actionable_reclaim_time, float_value, reclaim_metrics, role_priority_review
from kpl_nextday_watchlist import anchor_sample_from_evidence as review_anchor_sample_from_evidence
from kpl_nextday_watchlist import continuation_sample_from_bridge as review_continuation_sample_from_bridge
from kpl_nextday_watchlist import preferred_samples as review_preferred_samples
from kpl_nextday_watchlist import strong_sectors as review_strong_sectors


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest read-only anchor/continuation priority evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--min-sector-count", type=int, default=8)
    parser.add_argument("--fetch-missing", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--write", action="store_true")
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


def resolve_date_key(raw_date: str) -> str:
    if not raw_date:
        return ""
    if not raw_date.isdigit() or len(raw_date) != 8:
        raise ValueError(f"invalid date key: {raw_date}")
    return raw_date


def in_date_range(date_key: str, start_date: str, end_date: str) -> bool:
    if start_date and date_key < start_date:
        return False
    if end_date and date_key > end_date:
        return False
    return True


def watchlist_paths() -> list[Path]:
    return sorted(KAIPANLA_TRACK_PATH.glob("nextday_watchlist_*_from_*.json"))


def review_paths() -> list[Path]:
    return sorted(TRACK_PATH.glob("data_harbor_daily_review_*.json"))


def historical_paths() -> list[Path]:
    return sorted(KAIPANLA_TRACK_PATH.glob("historical_evidence_*.json"))


def date_from_review_path(path: Path) -> str:
    stem = path.stem
    prefix = "data_harbor_daily_review_"
    if not stem.startswith(prefix):
        return ""
    return stem[len(prefix) :]


def date_from_historical_path(path: Path) -> str:
    stem = path.stem
    prefix = "historical_evidence_"
    if not stem.startswith(prefix):
        return ""
    return stem[len(prefix) :]


def active_historical_paths(paths: list[Path]) -> list[Path]:
    active: list[Path] = []
    for path in paths:
        payload = read_json(path)
        sectors = payload.get("top_sectors", [])
        pool = payload.get("limitup_pool", [])
        if isinstance(sectors, list) and sectors and isinstance(pool, list) and pool:
            active.append(path)
    return active


def next_review_date_map(paths: list[Path]) -> dict[str, str]:
    dates = [date_from_review_path(path) for path in paths]
    clean_dates = sorted(date_key for date_key in dates if date_key)
    return {date_key: clean_dates[index + 1] for index, date_key in enumerate(clean_dates[:-1])}


def next_historical_date_map(paths: list[Path]) -> dict[str, str]:
    dates = [date_from_historical_path(path) for path in active_historical_paths(paths)]
    clean_dates = sorted(date_key for date_key in dates if date_key)
    return {date_key: clean_dates[index + 1] for index, date_key in enumerate(clean_dates[:-1])}


def sample_by_role(samples: list[dict[str, Any]], role: str) -> dict[str, Any]:
    for sample in samples:
        if str(sample.get("role", "")) == role:
            return sample
    return {}


def sample_with_selection_context(sample: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    if not sample:
        return {}
    return {
        **sample,
        "sample_selection_chain": str(sample.get("sample_selection_chain", row.get("sample_selection_chain", ""))),
        "live_selection_equivalence": str(sample.get("live_selection_equivalence", row.get("live_selection_equivalence", ""))),
    }


def normalized_sample(sample: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(sample.get("name", "")),
        "code": str(sample.get("code", "")),
        "code_resolution_status": str(sample.get("code_resolution_status", "resolved" if str(sample.get("code", "")) else "unresolved")),
        "role": str(sample.get("role", "")),
        "source_sector": str(sample.get("source_sector", "")),
        "selection_method": str(sample.get("selection_method", "")),
        "sample_selection_chain": str(sample.get("sample_selection_chain", "")),
        "live_selection_equivalence": str(sample.get("live_selection_equivalence", "")),
    }


def resolved_pair(anchor: dict[str, Any], continuation: dict[str, Any]) -> bool:
    return (
        bool(anchor.get("code"))
        and bool(continuation.get("code"))
        and str(anchor.get("code_resolution_status", "")) != "unresolved"
        and str(continuation.get("code_resolution_status", "")) != "unresolved"
    )


def trend_cache_result(code: str, target_date: str) -> dict[str, Any]:
    if not code or not target_date:
        return {"ready": False, "path": "", "payload": {}, "reason": "missing_code_or_target_date"}
    for path in (
        KAIPANLA_TRACK_PATH / f"trend_rt_{code}_{target_date}.json",
        KAIPANLA_TRACK_PATH / f"stock_trend_hist_{code}_{target_date}.json",
    ):
        payload = read_json(path)
        if payload:
            return {"ready": True, "path": str(path), "payload": payload, "reason": ""}
    return {"ready": False, "path": "", "payload": {}, "reason": "missing_trend_cache"}


def sample_evidence(sample: dict[str, Any], target_date: str) -> dict[str, Any]:
    normalized = normalized_sample(sample)
    trend = trend_cache_result(str(normalized.get("code", "")), target_date)
    payload = trend.get("payload", {})
    trend_payload = payload if isinstance(payload, dict) else {}
    reclaim = reclaim_metrics(trend_payload) if trend.get("ready") else {"ready": False, "reason": str(trend.get("reason", ""))}
    outcome = full_day_outcome(trend_payload) if trend.get("ready") else {"ready": False, "reason": str(trend.get("reason", ""))}
    return {
        **normalized,
        "target_date": target_date,
        "trend_cache_ready": bool(trend.get("ready")),
        "trend_cache_path": str(trend.get("path", "")),
        "trend_cache_reason": str(trend.get("reason", "")),
        "reclaim_metrics": reclaim,
        "target_day_outcome": outcome,
    }


def confirmed_row(evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": str(evidence.get("code", "")),
        "name": str(evidence.get("name", "")),
        "candidate_source": str(evidence.get("selection_method", "")),
        "preferred_role": str(evidence.get("role", "")),
        "reclaim_metrics": evidence.get("reclaim_metrics", {}),
    }


def pair_status(anchor: dict[str, Any], continuation: dict[str, Any], priority: dict[str, Any], target_date: str) -> str:
    if not target_date:
        return "missing_target_date"
    if not anchor or not continuation:
        return "missing_preferred_pair"
    if not resolved_pair(anchor, continuation):
        return "unresolved_pair"
    return str(priority.get("status", "unknown"))


def role_metrics(role: dict[str, Any]) -> dict[str, Any]:
    metrics = role.get("reclaim_metrics", {})
    return metrics if isinstance(metrics, dict) else {}


def role_outcome(role: dict[str, Any]) -> dict[str, Any]:
    outcome = role.get("target_day_outcome", {})
    return outcome if isinstance(outcome, dict) else {}


def reclaim_time_raw(role: dict[str, Any]) -> str:
    metrics = role_metrics(role)
    return str(metrics.get("first_positive_vwap_time", "") or metrics.get("first_positive_time", ""))


def limit_like_locked(role: dict[str, Any]) -> bool:
    metrics = role_metrics(role)
    if not bool(metrics.get("ready")):
        return False
    open_pct = float_value(metrics.get("open_pct"))
    morning_min_pct = float_value(metrics.get("morning_min_pct"))
    return open_pct >= LIMIT_LIKE_PCT and morning_min_pct >= LIMIT_LIKE_PCT


def execution_branch(anchor: dict[str, Any], continuation: dict[str, Any]) -> str:
    if not bool(anchor.get("trend_cache_ready")) or not bool(continuation.get("trend_cache_ready")):
        return "insufficient_trend"
    anchor_time = reclaim_time_raw(anchor)
    continuation_time = reclaim_time_raw(continuation)
    continuation_weak = bool(role_metrics(continuation).get("weak_open"))
    if limit_like_locked(anchor):
        if continuation_time:
            return "anchor_locked_continuation_repaired"
        if continuation_weak:
            return "anchor_locked_continuation_failed"
        return "anchor_locked_continuation_open_strong"
    if anchor_time and continuation_time:
        if anchor_time < continuation_time:
            return "anchor_repaired_first"
        if anchor_time == continuation_time:
            return "exec_tie_anchor_priority"
        return "continuation_repaired_first"
    if anchor_time:
        return "anchor_repaired_only"
    if continuation_time:
        return "continuation_repaired_only"
    return "neither_repaired"


def anchor_strength_guided_execution(anchor: dict[str, Any], continuation: dict[str, Any]) -> dict[str, Any]:
    anchor_time = reclaim_time_raw(anchor)
    continuation_time = reclaim_time_raw(continuation)
    anchor_time_by_horizon = actionable_reclaim_time(anchor_time)
    continuation_time_by_horizon = actionable_reclaim_time(continuation_time)
    return {
        "branch": execution_branch(anchor, continuation),
        "decision_horizon_minute": ROLE_PRIORITY_DECISION_HORIZON,
        "actionable_within_horizon": bool(anchor_time_by_horizon or continuation_time_by_horizon),
        "anchor_limit_like_locked": limit_like_locked(anchor),
        "anchor_reclaim_time_morning": anchor_time,
        "continuation_reclaim_time_morning": continuation_time,
        "anchor_reclaim_time_by_horizon": anchor_time_by_horizon,
        "continuation_reclaim_time_by_horizon": continuation_time_by_horizon,
        "anchor_open_pct": role_metrics(anchor).get("open_pct"),
        "continuation_open_pct": role_metrics(continuation).get("open_pct"),
        "anchor_next_day_max_high_pct": role_outcome(anchor).get("next_day_max_high_pct"),
        "continuation_next_day_max_high_pct": role_outcome(continuation).get("next_day_max_high_pct"),
        "anchor_stop_2pct": role_outcome(anchor).get("stop_2pct"),
        "continuation_stop_2pct": role_outcome(continuation).get("stop_2pct"),
    }


def pair_event(row: dict[str, Any]) -> dict[str, Any]:
    samples = row.get("preferred_samples", [])
    sample_rows = samples if isinstance(samples, list) else []
    anchor_sample = sample_with_selection_context(sample_by_role(sample_rows, ANCHOR_ROLE), row)
    continuation_sample = sample_with_selection_context(sample_by_role(sample_rows, CONTINUATION_ROLE), row)
    target_date = str(row.get("target_date", ""))
    anchor = sample_evidence(anchor_sample, target_date) if anchor_sample else {}
    continuation = sample_evidence(continuation_sample, target_date) if continuation_sample else {}
    priority = role_priority_review([confirmed_row(anchor), confirmed_row(continuation)])
    status = pair_status(anchor, continuation, priority, target_date)
    effective = status in PRIORITY_EFFECTIVE_STATUSES
    return {
        "source_date": str(row.get("source_date", "")),
        "target_date": target_date,
        "pair_source": str(row.get("pair_source", "")),
        "sample_selection_chain": str(row.get("sample_selection_chain", "")),
        "live_selection_equivalence": str(row.get("live_selection_equivalence", "")),
        "source_path": str(row.get("source_path", "")),
        "anchor": anchor,
        "continuation": continuation,
        "resolved_pair": resolved_pair(anchor, continuation) if anchor and continuation else False,
        "trend_ready_pair": bool(anchor.get("trend_cache_ready")) and bool(continuation.get("trend_cache_ready")),
        "weak_open_pair": bool((anchor.get("reclaim_metrics") or {}).get("weak_open")) and bool((continuation.get("reclaim_metrics") or {}).get("weak_open")),
        "role_priority_status": status,
        "role_priority_review": priority,
        "anchor_strength_guided_execution": anchor_strength_guided_execution(anchor, continuation),
        "effective_for_priority_rule": effective,
    }


def watchlist_rows(start_date: str, end_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in watchlist_paths():
        payload = read_json(path)
        source_date = str(payload.get("source_date", ""))
        if not source_date or not in_date_range(source_date, start_date, end_date):
            continue
        rows.append(
            {
                "source_date": source_date,
                "target_date": str(payload.get("target_date", "")),
                "pair_source": "nextday_watchlist",
                "sample_selection_chain": "nextday_watchlist_precomputed",
                "live_selection_equivalence": "live_output",
                "source_path": str(path),
                "preferred_samples": payload.get("preferred_samples", []),
            }
        )
    return rows


def review_rows(start_date: str, end_date: str, min_sector_count: int, known_targets: dict[str, str]) -> list[dict[str, Any]]:
    paths = review_paths()
    next_dates = next_review_date_map(paths)
    rows: list[dict[str, Any]] = []
    for path in paths:
        source_date = date_from_review_path(path)
        if not source_date or not in_date_range(source_date, start_date, end_date):
            continue
        payload = read_json(path)
        sectors = review_strong_sectors(payload, min_sector_count)
        samples = review_preferred_samples(payload, sectors, source_date)
        rows.append(
            {
                "source_date": source_date,
                "target_date": known_targets.get(source_date, next_dates.get(source_date, "")),
                "pair_source": "data_harbor_review",
                "sample_selection_chain": "data_harbor_review_preferred_samples",
                "live_selection_equivalence": "live_equivalent",
                "source_path": str(path),
                "preferred_samples": samples,
            }
        )
    return rows


def historical_stock_rows(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key in ("limitup_pool", "limitup_samples"):
        values = evidence.get(key, [])
        if not isinstance(values, list):
            continue
        for row in values:
            if isinstance(row, dict) and str(row.get("name", "")):
                rows.append(row)
    supplement = evidence.get("kpl_supplement", {})
    if isinstance(supplement, dict):
        morning = supplement.get("morning_bidding", [])
        if isinstance(morning, list):
            for row in morning:
                if isinstance(row, dict) and str(row.get("name", "")):
                    rows.append(row)
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = str(row.get("name", ""))
        if name and name not in deduped:
            deduped[name] = row
    return list(deduped.values())


def resolved_code_status(code: str) -> str:
    return "resolved" if code else "unresolved"


def historical_review_samples(evidence: dict[str, Any], stock_by_name: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    samples = evidence.get("samples", [])
    if not isinstance(samples, list):
        return []
    selected: list[dict[str, Any]] = []
    used_roles: set[str] = set()
    used_names: set[str] = set()
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        role = str(sample.get("role", ""))
        name = str(sample.get("name", ""))
        if role not in {ANCHOR_ROLE, CONTINUATION_ROLE} or not name or role in used_roles or name in used_names:
            continue
        stock = stock_by_name.get(name, {})
        code = str(sample.get("code", stock.get("code", "")))
        selected.append(
            {
                "name": name,
                "code": code,
                "code_resolution_status": resolved_code_status(code),
                "role": role,
                "source_sector": str(stock.get("primary_sector", "")),
                "selection_method": "historical_review_samples",
                "sample_selection_chain": "historical_review_samples",
                "live_selection_equivalence": "review_samples_equivalent",
            }
        )
        used_roles.add(role)
        used_names.add(name)
    return selected


def annotate_historical_sample(sample: dict[str, Any], selection_chain: str, equivalence: str) -> dict[str, Any]:
    return {
        **sample,
        "sample_selection_chain": selection_chain,
        "live_selection_equivalence": equivalence,
    }


def historical_preferred_samples(evidence: dict[str, Any], sectors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stock_rows = historical_stock_rows(evidence)
    stock_by_name = {str(row.get("name", "")): row for row in stock_rows if str(row.get("name", ""))}
    explicit_samples = historical_review_samples(evidence, stock_by_name)
    if explicit_samples:
        return explicit_samples
    selected: list[dict[str, Any]] = []
    used_names: set[str] = set()
    anchor = review_anchor_sample_from_evidence(sectors, stock_by_name)
    if anchor is not None:
        selected.append(annotate_historical_sample(anchor, "historical_reconstruction_fallback", "fallback_equivalent"))
        used_names.add(str(anchor.get("name", "")))
    continuation = review_continuation_sample_from_bridge(sectors, stock_rows, used_names)
    if continuation is not None:
        selected.append(annotate_historical_sample(continuation, "historical_reconstruction_fallback", "fallback_equivalent"))
    return selected


def historical_rows(start_date: str, end_date: str, min_sector_count: int, known_targets: dict[str, str]) -> list[dict[str, Any]]:
    paths = historical_paths()
    next_dates = next_historical_date_map(paths)
    rows: list[dict[str, Any]] = []
    for path in active_historical_paths(paths):
        source_date = date_from_historical_path(path)
        if not source_date or not in_date_range(source_date, start_date, end_date):
            continue
        payload = read_json(path)
        sectors = review_strong_sectors(payload, min_sector_count)
        samples = historical_preferred_samples(payload, sectors)
        if not samples:
            continue
        rows.append(
            {
                "source_date": source_date,
                "target_date": known_targets.get(source_date, next_dates.get(source_date, "")),
                "pair_source": "historical_evidence",
                "sample_selection_chain": str(samples[0].get("sample_selection_chain", "historical_reconstruction_fallback")),
                "live_selection_equivalence": str(samples[0].get("live_selection_equivalence", "fallback_equivalent")),
                "source_path": str(path),
                "preferred_samples": samples,
            }
        )
    return rows


def pair_rows(start_date: str, end_date: str, min_sector_count: int) -> list[dict[str, Any]]:
    watchlists = watchlist_rows(start_date, end_date)
    known_targets = {str(row.get("source_date", "")): str(row.get("target_date", "")) for row in watchlists}
    deduped: dict[str, dict[str, Any]] = {str(row.get("source_date", "")): row for row in watchlists}
    for row in review_rows(start_date, end_date, min_sector_count, known_targets):
        source_date = str(row.get("source_date", ""))
        if source_date and source_date not in deduped:
            deduped[source_date] = row
    for row in historical_rows(start_date, end_date, min_sector_count, known_targets):
        source_date = str(row.get("source_date", ""))
        if source_date and source_date not in deduped:
            deduped[source_date] = row
    return [deduped[key] for key in sorted(deduped)]


def missing_trend_requests(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    requests: dict[tuple[str, str], dict[str, str]] = {}
    for row in rows:
        target_date = str(row.get("target_date", ""))
        samples = row.get("preferred_samples", [])
        sample_rows = samples if isinstance(samples, list) else []
        for role in (ANCHOR_ROLE, CONTINUATION_ROLE):
            sample = sample_by_role(sample_rows, role)
            normalized = normalized_sample(sample) if sample else {}
            code = str(normalized.get("code", ""))
            if not code or not target_date:
                continue
            if trend_cache_result(code, target_date).get("ready"):
                continue
            key = (code, target_date)
            requests[key] = {
                "source_date": str(row.get("source_date", "")),
                "target_date": target_date,
                "role": role,
                "name": str(normalized.get("name", "")),
                "code": code,
            }
    return [requests[key] for key in sorted(requests)]


def backfill_missing_trends(rows: list[dict[str, Any]], force: bool) -> dict[str, Any]:
    requests = missing_trend_requests(rows)
    fetched: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    for request in requests:
        code = request["code"]
        target_date = request["target_date"]
        try:
            payload, path = fetch_stock_trend_history(code, target_date, force)
        except Exception as exc:
            failed.append({**request, "error": str(exc)})
            continue
        if payload:
            fetched.append({**request, "path": str(path)})
        else:
            failed.append({**request, "error": "empty_payload"})
    return {
        "requested_count": len(requests),
        "fetched_count": len(fetched),
        "failed_count": len(failed),
        "requested": requests,
        "fetched": fetched,
        "failed": failed,
    }


def count_by_status(events: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        status = str(event.get("role_priority_status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return dict(sorted(counts.items()))


def count_by_source(events: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        source = str(event.get("pair_source", "unknown"))
        counts[source] = counts.get(source, 0) + 1
    return dict(sorted(counts.items()))


def count_by_event_field(events: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        value = str(event.get(field, "unknown"))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def missing_trend_cache_rows(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for event in events:
        for role_key in ("anchor", "continuation"):
            role = event.get(role_key, {})
            if not isinstance(role, dict):
                continue
            if bool(role.get("trend_cache_ready")):
                continue
            reason = str(role.get("trend_cache_reason", ""))
            if reason not in {"missing_trend_cache", "missing_code_or_target_date"}:
                continue
            rows.append(
                {
                    "source_date": str(event.get("source_date", "")),
                    "target_date": str(event.get("target_date", "")),
                    "role": str(role.get("role", "")),
                    "name": str(role.get("name", "")),
                    "code": str(role.get("code", "")),
                    "reason": reason,
                }
            )
    return rows


def outcome_values(events: list[dict[str, Any]], role_key: str, field: str) -> list[float]:
    values: list[float] = []
    for event in events:
        role = event.get(role_key, {})
        outcome = role.get("target_day_outcome", {}) if isinstance(role, dict) else {}
        if not isinstance(outcome, dict) or not outcome.get("ready"):
            continue
        value = outcome.get(field)
        if isinstance(value, (int, float)):
            values.append(float(value))
    return values


def outcome_count(events: list[dict[str, Any]], role_key: str, field: str) -> int:
    count = 0
    for event in events:
        role = event.get(role_key, {})
        outcome = role.get("target_day_outcome", {}) if isinstance(role, dict) else {}
        if isinstance(outcome, dict) and bool(outcome.get(field)):
            count += 1
    return count


def average(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def role_outcome_summary(events: list[dict[str, Any]], role_key: str) -> dict[str, Any]:
    ready_count = len(outcome_values(events, role_key, "next_day_max_high_pct"))
    inference_ready = ready_count >= MIN_EFFECTIVE_PAIR_COUNT
    hit3_count = outcome_count(events, role_key, "hit_3pct")
    hit5_count = outcome_count(events, role_key, "hit_5pct")
    stop2_count = outcome_count(events, role_key, "stop_2pct")
    return {
        "outcome_metric_scope": "target_day_intraday_extreme_not_entry_return",
        "auto_trade_eligible": False,
        "outcome_ready_count": ready_count,
        "inference_ready": inference_ready,
        "raw_hit_3pct_count": hit3_count,
        "raw_hit_5pct_count": hit5_count,
        "raw_stop_2pct_count": stop2_count,
        "hit_3pct_rate": round(hit3_count / ready_count, 4) if inference_ready else None,
        "hit_5pct_rate": round(hit5_count / ready_count, 4) if inference_ready else None,
        "stop_2pct_rate": round(stop2_count / ready_count, 4) if inference_ready else None,
        "avg_next_day_max_high_pct": average(outcome_values(events, role_key, "next_day_max_high_pct")) if inference_ready else None,
        "avg_next_day_max_drawdown_pct": average(outcome_values(events, role_key, "next_day_max_drawdown_pct")) if inference_ready else None,
    }


def branch_outcome_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_branch: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        branch = str(event.get("role_priority_status", "unknown"))
        by_branch.setdefault(branch, []).append(event)
    return {
        branch: {
            "pair_count": len(rows),
            "effective_for_priority_rule_count": sum(1 for row in rows if bool(row.get("effective_for_priority_rule"))),
            "f4_promotion_gate_evidence": branch in PRIORITY_EFFECTIVE_STATUSES,
            "anchor": role_outcome_summary(rows, "anchor"),
            "continuation": role_outcome_summary(rows, "continuation"),
        }
        for branch, rows in sorted(by_branch.items())
    }


def execution_branch_counts(events: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        execution = event.get("anchor_strength_guided_execution", {})
        branch = str(execution.get("branch", "unknown")) if isinstance(execution, dict) else "unknown"
        counts[branch] = counts.get(branch, 0) + 1
    return dict(sorted(counts.items()))


def execution_branch_outcome_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_branch: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        execution = event.get("anchor_strength_guided_execution", {})
        branch = str(execution.get("branch", "unknown")) if isinstance(execution, dict) else "unknown"
        by_branch.setdefault(branch, []).append(event)
    return {
        branch: {
            "pair_count": len(rows),
            "anchor": role_outcome_summary(rows, "anchor"),
            "continuation": role_outcome_summary(rows, "continuation"),
        }
        for branch, rows in sorted(by_branch.items())
    }


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    resolved_count = sum(1 for event in events if bool(event.get("resolved_pair")))
    trend_ready_count = sum(1 for event in events if bool(event.get("trend_ready_pair")))
    weak_open_count = sum(1 for event in events if bool(event.get("weak_open_pair")))
    effective_count = sum(1 for event in events if bool(event.get("effective_for_priority_rule")))
    return {
        "total_pair_count": len(events),
        "resolved_pair_count": resolved_count,
        "trend_ready_pair_count": trend_ready_count,
        "weak_open_pair_count": weak_open_count,
        "effective_pair_count": effective_count,
        "pair_source_counts": count_by_source(events),
        "sample_selection_chain_counts": count_by_event_field(events, "sample_selection_chain"),
        "live_selection_equivalence_counts": count_by_event_field(events, "live_selection_equivalence"),
        "status_counts": count_by_status(events),
        "anchor_strength_guided_execution_counts": execution_branch_counts(events),
        "missing_trend_cache": missing_trend_cache_rows(events),
        "promotion_gate_ready": effective_count >= MIN_EFFECTIVE_PAIR_COUNT,
        "promotion_gate_required_effective_count": MIN_EFFECTIVE_PAIR_COUNT,
        "branch_outcomes": branch_outcome_summary(events),
        "anchor_strength_guided_execution_outcomes": execution_branch_outcome_summary(events),
    }


def build_payload(start_date: str, end_date: str, min_sector_count: int, fetch_missing: bool, force: bool) -> dict[str, Any]:
    rows = pair_rows(start_date, end_date, min_sector_count)
    backfill = backfill_missing_trends(rows, force) if fetch_missing else {
        "requested_count": 0,
        "fetched_count": 0,
        "failed_count": 0,
        "requested": [],
        "fetched": [],
        "failed": [],
    }
    events = [pair_event(row) for row in rows]
    source_dates = [str(event.get("source_date", "")) for event in events if str(event.get("source_date", ""))]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start_date": min(source_dates) if source_dates else start_date,
        "end_date": max(source_dates) if source_dates else end_date,
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "decision_horizon_minute": ROLE_PRIORITY_DECISION_HORIZON,
        "sample_sources": ["nextday_watchlist", "data_harbor_review", "historical_evidence"],
        "min_sector_count_for_review_fallback": min_sector_count,
        "metric_definitions": {
            "role_priority_status": "Strict F4 decision status. Only effective_for_priority_rule rows can support the F4 promotion gate.",
            "anchor_strength_guided_execution.branch": "Research-only execution classification. It is not the same namespace as role_priority_status.",
            "anchor_strength_guided_execution.actionable_within_horizon": "True when anchor or continuation has a reclaim time at or before the 09:45 decision horizon.",
            "raw_hit_3pct_count": "Target-day intraday high touched +3% versus preclose. Not an entry-point win rate.",
            "raw_hit_5pct_count": "Target-day intraday high touched +5% versus preclose. Not an entry-point win rate.",
            "raw_stop_2pct_count": "Target-day intraday low touched -2% versus preclose. Not an entry-point stop-loss rate.",
            "not_both_weak_open": "Research branch for anchor-strength-guided execution only. It is not F4 promotion-gate evidence.",
            "sample_selection_chain": "Records whether samples came from live watchlist/review logic, historical review samples, or historical reconstruction fallback.",
            "live_selection_equivalence": "live_output/live_equivalent are closest to production selection; fallback_equivalent is historical reconstruction and must be sliced separately.",
            "sample_selection_chain.allowed_values": [
                "nextday_watchlist_precomputed",
                "data_harbor_review_preferred_samples",
                "historical_review_samples",
                "historical_reconstruction_fallback",
            ],
            "live_selection_equivalence.allowed_values": [
                "live_output",
                "live_equivalent",
                "review_samples_equivalent",
                "fallback_equivalent",
            ],
        },
        "trend_backfill": backfill,
        "summary": summarize(events),
        "events": events,
        "notes": [
            "This artifact is research-only evidence for anchor-led continuation priority.",
            "No trading action, AI Gate path, BUY, AUTO_PASS, or production decision path is connected.",
            "Priority status reuses kpl_nextday_minute_confirm.role_priority_review and its 09:45 decision horizon.",
            "anchor_strength_guided_execution is a separate research classification for anchor-locked and morning-repair execution patterns.",
            "Execution branch names are not F4 status names; execution tie uses exec_tie_anchor_priority to avoid namespace collision.",
            "hit_* and stop_* fields are target-day intraday extremes versus preclose, not entry-point win rate, stop-loss rate, slippage, or fill probability.",
            "not_both_weak_open outcome statistics can inform anchor-strength research but must not be counted as F4 promotion-gate evidence.",
            "Historical reconstruction samples are marked with live_selection_equivalence so live-equivalent slices can be separated from fallback reconstruction slices.",
            "historical_review_samples is reserved for future artifacts that carry explicit review samples; it is review-sample equivalent, not reconstruction fallback.",
            "Outcome fields are target-day intraday outcomes from local trend cache only; T+2 is not included in this first pass.",
            "Rates remain null until the relevant outcome pool reaches the minimum effective sample threshold.",
        ],
    }


def output_path(payload: dict[str, Any]) -> Path:
    start_date = str(payload.get("start_date", "unknown"))
    end_date = str(payload.get("end_date", "unknown"))
    return KAIPANLA_TRACK_PATH / f"anchor_continuation_priority_evidence_{start_date}_{end_date}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    start_date = resolve_date_key(str(args.start_date))
    end_date = resolve_date_key(str(args.end_date))
    payload = build_payload(start_date, end_date, int(args.min_sector_count), bool(args.fetch_missing), bool(args.force))
    if args.write:
        path = output_path(payload)
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "summary": payload["summary"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
