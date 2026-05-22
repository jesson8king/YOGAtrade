#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Review execution-oriented buckets for historical KPL minute lock samples."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
OUTPUT_PATH = BASE_PATH / "output"
SCHEMA_VERSION = "kpl_minute_lock_execution_review_v1"
LIMIT_LIKE_PCT = 9.7
MIN_SAMPLE_FOR_INFERENCE = 30
OUTSTANDING_EXECUTION_EVIDENCE_GAP = [
    "limit_order_amount",
    "queue_position",
    "cancel_rate",
    "order_book_depth",
    "intraday_open_close_cycle_count",
]

sys.path.insert(0, str(BASE_PATH))

from yoga_runtime import write_task_status


class HistoricalArtifact(TypedDict):
    path: str
    top_per_group: int
    start: str
    end: str


class CompactEvent(TypedDict):
    date: str
    next_date: str
    code: str
    name: str
    source_sector: str
    open_pct: float
    min_pct: float
    close_0945_pct: float
    final_pct: float | None


class QueueFillProxyMetrics(TypedDict):
    early_volume: float
    total_volume: float
    early_volume_ratio: float


class ChaseToleranceMetrics(TypedDict):
    buffer_to_final_pct_pts_vs_preclose: float
    max_upside_after_0945_pct_pts_vs_preclose: float
    max_drawdown_after_0945_pct_pts_vs_preclose: float


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a read-only execution review for KPL minute lock samples.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(argv)


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(content, encoding="utf-8")
    temp_path.replace(path)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def parse_artifact(path: Path) -> HistoricalArtifact | None:
    match = re.fullmatch(r"minute_confirmation_backtest_top(\d+)_(historical_\d{8}_\d{8})\.json", path.name)
    if match is None:
        return None
    suffix = match.group(2)
    suffix_match = re.fullmatch(r"historical_(\d{8})_(\d{8})", suffix)
    if suffix_match is None:
        return None
    return {
        "path": str(path),
        "top_per_group": int(match.group(1)),
        "start": suffix_match.group(1),
        "end": suffix_match.group(2),
    }


def calendar_span_days(start: str, end: str) -> int:
    start_date = dt.datetime.strptime(start, "%Y%m%d").date()
    end_date = dt.datetime.strptime(end, "%Y%m%d").date()
    return (end_date - start_date).days


def select_historical_group() -> tuple[str, dict[int, HistoricalArtifact]]:
    grouped: dict[tuple[str, str], dict[int, HistoricalArtifact]] = {}
    for path in sorted(KAIPANLA_TRACK_PATH.glob("minute_confirmation_backtest_top*_historical_*.json")):
        artifact = parse_artifact(path)
        if artifact is None:
            continue
        key = (artifact["start"], artifact["end"])
        grouped.setdefault(key, {})[artifact["top_per_group"]] = artifact
    if not grouped:
        raise FileNotFoundError("no minute_confirmation_backtest_top*_historical_*.json artifacts found")
    best_key: tuple[str, str] | None = None
    best_score: tuple[str, int, int] | None = None
    for key, artifacts in grouped.items():
        score = (key[1], calendar_span_days(key[0], key[1]), len(artifacts))
        if best_score is None or score > best_score:
            best_key = key
            best_score = score
    if best_key is None:
        raise RuntimeError("failed to select historical artifact group")
    start, end = best_key
    return (f"historical_{start}_{end}", grouped[best_key])


def float_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def compact_event(event: dict[str, Any]) -> CompactEvent:
    minute_metrics = event.get("minute_metrics") or {}
    trend_outcome = event.get("trend_outcome") or {}
    return {
        "date": str(event.get("date") or ""),
        "next_date": str(event.get("next_date") or ""),
        "code": str(event.get("code") or ""),
        "name": str(event.get("name") or ""),
        "source_sector": str(event.get("source_sector") or ""),
        "open_pct": float_value(minute_metrics.get("open_pct")),
        "min_pct": float_value(minute_metrics.get("min_0931_0945_pct")),
        "close_0945_pct": float_value(minute_metrics.get("close_0945_pct")),
        "final_pct": trend_outcome.get("final_pct"),
    }


def read_trend_payload(event: dict[str, Any]) -> dict[str, Any]:
    trend_path = Path(str(event.get("trend_path") or ""))
    return read_json(trend_path)


def trend_window_rows(event: dict[str, Any]) -> list[list[Any]]:
    payload = read_trend_payload(event)
    rows = payload.get("trend")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, list) and len(row) >= 5 and "09:30" <= str(row[0]) <= "09:45"]


def all_volume_rows(event: dict[str, Any]) -> list[list[Any]]:
    payload = read_trend_payload(event)
    rows = payload.get("trend")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, list) and len(row) >= 4]


def queue_fill_proxy_metrics(event: dict[str, Any]) -> QueueFillProxyMetrics:
    rows = trend_window_rows(event)
    all_rows = all_volume_rows(event)
    early_volume = round(sum(float_value(row[3]) for row in rows), 4)
    total_volume = round(sum(float_value(row[3]) for row in all_rows), 4)
    return {
        "early_volume": early_volume,
        "total_volume": total_volume,
        "early_volume_ratio": round(early_volume / max(total_volume, 1.0), 8),
    }


def chase_tolerance_metrics(event: dict[str, Any]) -> ChaseToleranceMetrics | None:
    payload = read_trend_payload(event)
    rows = payload.get("trend")
    if not isinstance(rows, list):
        return None
    post_rows = [row for row in rows if isinstance(row, list) and len(row) >= 2 and "09:46" <= str(row[0]) <= "15:00"]
    preclose = float_value(payload.get("preclose_px"))
    if preclose <= 0.0 or not post_rows:
        return None
    close_0945_pct = float_value((event.get("minute_metrics") or {}).get("close_0945_pct"))
    post_prices = [float_value(row[1]) for row in post_rows]
    post_pcts = [round((price / preclose - 1.0) * 100.0, 4) for price in post_prices]
    final_pct = post_pcts[-1]
    post_max = max(post_pcts)
    post_min = min(post_pcts)
    return {
        "buffer_to_final_pct_pts_vs_preclose": round(final_pct - close_0945_pct, 4),
        "max_upside_after_0945_pct_pts_vs_preclose": round(post_max - close_0945_pct, 4),
        "max_drawdown_after_0945_pct_pts_vs_preclose": round(post_min - close_0945_pct, 4),
    }


def is_queue_only(event: dict[str, Any]) -> bool:
    minute_metrics = event.get("minute_metrics") or {}
    open_pct = float_value(minute_metrics.get("open_pct"))
    min_pct = float_value(minute_metrics.get("min_0931_0945_pct"))
    max_pct = float_value(minute_metrics.get("max_0931_0945_pct"))
    close_pct = float_value(minute_metrics.get("close_0945_pct"))
    return open_pct >= LIMIT_LIKE_PCT and min_pct >= LIMIT_LIKE_PCT and max_pct >= LIMIT_LIKE_PCT and close_pct >= LIMIT_LIKE_PCT


def is_opened_below_limit_like(event: dict[str, Any]) -> bool:
    minute_metrics = event.get("minute_metrics") or {}
    return float_value(minute_metrics.get("open_pct")) < LIMIT_LIKE_PCT


def execution_proxy_label(event: dict[str, Any]) -> str:
    minute_metrics = event.get("minute_metrics") or {}
    open_pct = float_value(minute_metrics.get("open_pct"))
    min_pct = float_value(minute_metrics.get("min_0931_0945_pct"))
    close_pct = float_value(minute_metrics.get("close_0945_pct"))
    if open_pct >= LIMIT_LIKE_PCT and min_pct >= LIMIT_LIKE_PCT and close_pct >= LIMIT_LIKE_PCT:
        return "one_word_queue"
    if open_pct >= LIMIT_LIKE_PCT and min_pct < LIMIT_LIKE_PCT and close_pct >= LIMIT_LIKE_PCT:
        return "relock_queue"
    if open_pct < LIMIT_LIKE_PCT and close_pct >= LIMIT_LIKE_PCT:
        return "opened_below_locked_by_0945"
    if open_pct >= LIMIT_LIKE_PCT and close_pct < LIMIT_LIKE_PCT:
        return "opened_strong_loosened_not_locked_by_0945"
    return "opened_below_not_locked_by_0945"


def quantile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    sorted_values = sorted(values)
    idx = min(len(sorted_values) - 1, max(0, math.floor((len(sorted_values) - 1) * q)))
    return float(sorted_values[idx])


def summarize_bucket(events: list[dict[str, Any]], minute_lock_count: int, candidate_count: int) -> dict[str, Any]:
    count = len(events)
    inference_ready = count >= MIN_SAMPLE_FOR_INFERENCE
    if count == 0:
        return {
            "count": 0,
            "inference_ready": False,
            "inference_reason": "empty_bucket",
            "share_on_minute_lock": 0.0,
            "share_on_candidates": 0.0,
            "full_day_limit_touch_rate": None,
            "final_ge_8_rate": None,
            "final_limit_like_rate": None,
            "hit_3pct_rate": None,
            "hit_5pct_rate": None,
            "stop_2pct_rate": None,
            "avg_next_day_max_high_pct": None,
            "avg_next_day_max_drawdown_pct": None,
            "avg_open_pct": None,
            "avg_min_pct": None,
            "avg_close_0945_pct": None,
            "examples": [],
        }
    trend_outcomes = [event.get("trend_outcome") or {} for event in events]
    minute_metrics = [event.get("minute_metrics") or {} for event in events]
    examples = [compact_event(event) for event in events[:5]]
    return {
        "count": count,
        "inference_ready": inference_ready,
        "inference_reason": "" if inference_ready else "n_too_small",
        "share_on_minute_lock": round(count / max(minute_lock_count, 1), 4),
        "share_on_candidates": round(count / max(candidate_count, 1), 4),
        "full_day_limit_touch_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("full_day_limit_touch"))) / count,
            4,
        ),
        "final_ge_8_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("final_ge_8"))) / count,
            4,
        ),
        "final_limit_like_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("final_limit_like"))) / count,
            4,
        ),
        "hit_3pct_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("hit_3pct"))) / count,
            4,
        ),
        "hit_5pct_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("hit_5pct"))) / count,
            4,
        ),
        "stop_2pct_rate": None if not inference_ready else round(
            sum(1 for item in trend_outcomes if bool(item.get("stop_2pct"))) / count,
            4,
        ),
        "avg_next_day_max_high_pct": None if not inference_ready else round(
            sum(float_value(item.get("next_day_max_high_pct")) for item in trend_outcomes) / count,
            4,
        ),
        "avg_next_day_max_drawdown_pct": None if not inference_ready else round(
            sum(float_value(item.get("next_day_max_drawdown_pct")) for item in trend_outcomes) / count,
            4,
        ),
        "avg_open_pct": round(sum(float_value(item.get("open_pct")) for item in minute_metrics) / count, 4),
        "avg_min_pct": round(sum(float_value(item.get("min_0931_0945_pct")) for item in minute_metrics) / count, 4),
        "avg_close_0945_pct": round(sum(float_value(item.get("close_0945_pct")) for item in minute_metrics) / count, 4),
        "examples": examples,
}


def summarize_chase_tolerance(events: list[dict[str, Any]], applicable: bool, reason: str) -> dict[str, Any]:
    if not applicable:
        return {
            "applicable": False,
            "reason": reason,
            "count": len(events),
            "avg_buffer_to_final_pct_pts_vs_preclose": None,
            "avg_max_upside_after_0945_pct_pts_vs_preclose": None,
            "avg_max_drawdown_after_0945_pct_pts_vs_preclose": None,
            "positive_buffer_rate": None,
            "positive_upside_rate": None,
        }
    metrics = [item for item in (chase_tolerance_metrics(event) for event in events) if item is not None]
    count = len(metrics)
    if count == 0 or count < MIN_SAMPLE_FOR_INFERENCE:
        return {
            "applicable": True,
            "reason": "empty_bucket" if count == 0 else "n_too_small",
            "count": count,
            "avg_buffer_to_final_pct_pts_vs_preclose": None,
            "avg_max_upside_after_0945_pct_pts_vs_preclose": None,
            "avg_max_drawdown_after_0945_pct_pts_vs_preclose": None,
            "positive_buffer_rate": None,
            "positive_upside_rate": None,
        }
    return {
        "applicable": True,
        "reason": "",
        "count": count,
        "avg_buffer_to_final_pct_pts_vs_preclose": round(
            sum(item["buffer_to_final_pct_pts_vs_preclose"] for item in metrics) / count,
            4,
        ),
        "avg_max_upside_after_0945_pct_pts_vs_preclose": round(
            sum(item["max_upside_after_0945_pct_pts_vs_preclose"] for item in metrics) / count,
            4,
        ),
        "avg_max_drawdown_after_0945_pct_pts_vs_preclose": round(
            sum(item["max_drawdown_after_0945_pct_pts_vs_preclose"] for item in metrics) / count,
            4,
        ),
        "positive_buffer_rate": round(
            sum(1 for item in metrics if item["buffer_to_final_pct_pts_vs_preclose"] > 0.0) / count,
            4,
        ),
        "positive_upside_rate": round(
            sum(1 for item in metrics if item["max_upside_after_0945_pct_pts_vs_preclose"] > 0.0) / count,
            4,
        ),
    }


def build_top_summary(payload: dict[str, Any]) -> dict[str, Any]:
    events = payload.get("events")
    if not isinstance(events, list):
        events = []
    typed_events = [event for event in events if isinstance(event, dict)]
    minute_lock_events = [event for event in typed_events if bool(event.get("minute_lock_confirmed"))]
    queue_only = [event for event in minute_lock_events if is_queue_only(event)]
    opened_below = [event for event in minute_lock_events if is_opened_below_limit_like(event)]
    opened_limit_then_loosened = [
        event for event in minute_lock_events if not is_queue_only(event) and not is_opened_below_limit_like(event)
    ]
    openable = opened_below + opened_limit_then_loosened
    execution_proxy_groups: dict[str, list[dict[str, Any]]] = {
        "one_word_queue": [],
        "relock_queue": [],
        "opened_below_locked_by_0945": [],
        "opened_strong_loosened_not_locked_by_0945": [],
        "opened_below_not_locked_by_0945": [],
    }
    for event in minute_lock_events:
        execution_proxy_groups[execution_proxy_label(event)].append(event)
    one_word_fill_metrics = [queue_fill_proxy_metrics(event) for event in execution_proxy_groups["one_word_queue"]]
    one_word_turnover_ratios = [item["early_volume_ratio"] for item in one_word_fill_metrics]
    one_word_ratio_p25 = quantile(one_word_turnover_ratios, 0.25)
    one_word_ratio_p75 = quantile(one_word_turnover_ratios, 0.75)
    one_word_low_fill: list[dict[str, Any]] = []
    one_word_medium_fill: list[dict[str, Any]] = []
    one_word_high_fill: list[dict[str, Any]] = []
    for event in execution_proxy_groups["one_word_queue"]:
        metrics = queue_fill_proxy_metrics(event)
        ratio = metrics["early_volume_ratio"]
        if ratio < one_word_ratio_p25:
            one_word_low_fill.append(event)
        elif ratio < one_word_ratio_p75:
            one_word_medium_fill.append(event)
        else:
            one_word_high_fill.append(event)
    candidate_count = len(typed_events)
    minute_lock_count = len(minute_lock_events)
    return {
        "input_path": str(payload.get("input_path") or ""),
        "top_per_group": int(payload.get("top_per_group") or 0),
        "candidate_count": candidate_count,
        "minute_lock_count": minute_lock_count,
        "minute_lock_rate_on_candidates": round(minute_lock_count / max(candidate_count, 1), 4),
        "raw_summary": payload.get("summary") or {},
        "queue_buy_uncertain_fill": summarize_bucket(queue_only, minute_lock_count, candidate_count),
        "openable_pool": summarize_bucket(openable, minute_lock_count, candidate_count),
        "openable_breakdown": {
            "opened_below_limit_like": summarize_bucket(opened_below, minute_lock_count, candidate_count),
            "opened_limit_then_loosened": summarize_bucket(
                opened_limit_then_loosened,
                minute_lock_count,
                candidate_count,
            ),
        },
        "execution_difficulty_breakdown": {
            "one_word_queue": summarize_bucket(
                execution_proxy_groups["one_word_queue"],
                minute_lock_count,
                candidate_count,
            ),
            "relock_queue": summarize_bucket(
                execution_proxy_groups["relock_queue"],
                minute_lock_count,
                candidate_count,
            ),
            "opened_below_limit_like": summarize_bucket(
                execution_proxy_groups["opened_below_locked_by_0945"],
                minute_lock_count,
                candidate_count,
            ),
            "opened_strong_loosened_not_locked_by_0945": summarize_bucket(
                execution_proxy_groups["opened_strong_loosened_not_locked_by_0945"],
                minute_lock_count,
                candidate_count,
            ),
            "opened_below_not_locked_by_0945": summarize_bucket(
                execution_proxy_groups["opened_below_not_locked_by_0945"],
                minute_lock_count,
                candidate_count,
            ),
        },
        "fill_probability_proxy": {
            "method": "Experimental only: one_word_queue is tiered by 09:30-09:45 early_volume_ratio quartiles. This is a buyability proxy, not actual order-fill probability.",
            "status": "experimental_unverified",
            "inference_allowed": False,
            "caveat": "Tier statistics are not statistically separable yet and must not be used as queue-buy rules.",
            "one_word_volume_ratio_thresholds": {
                "p25": round(one_word_ratio_p25, 8),
                "p75": round(one_word_ratio_p75, 8),
            },
            "queue_pool_tiers": {
                "one_word_low_turnover": summarize_bucket(one_word_low_fill, minute_lock_count, candidate_count),
                "one_word_medium_turnover": summarize_bucket(one_word_medium_fill, minute_lock_count, candidate_count),
                "one_word_high_turnover": summarize_bucket(one_word_high_fill, minute_lock_count, candidate_count),
                "relock_queue_elevated": summarize_bucket(
                    execution_proxy_groups["relock_queue"],
                    minute_lock_count,
                    candidate_count,
                ),
            },
        },
        "chase_tolerance_proxy": {
            "method": "Measure remaining edge after 09:45 confirmation in pct points versus preclose. Not applicable to buckets already capped near limit-like by 09:45.",
            "by_execution_bucket": {
                "one_word_queue": summarize_chase_tolerance(
                    execution_proxy_groups["one_word_queue"],
                    False,
                    "not_applicable_when_bucket_is_already_limit_capped",
                ),
                "relock_queue": summarize_chase_tolerance(
                    execution_proxy_groups["relock_queue"],
                    False,
                    "not_applicable_when_bucket_is_already_limit_capped",
                ),
                "opened_below_limit_like": summarize_chase_tolerance(
                    execution_proxy_groups["opened_below_locked_by_0945"],
                    True,
                    "",
                ),
                "opened_strong_loosened_not_locked_by_0945": summarize_chase_tolerance(
                    execution_proxy_groups["opened_strong_loosened_not_locked_by_0945"],
                    True,
                    "",
                ),
            },
        },
    }


def build_review() -> dict[str, Any]:
    suffix, artifacts = select_historical_group()
    tops: list[dict[str, Any]] = []
    for top_per_group in sorted(artifacts):
        artifact = artifacts[top_per_group]
        payload = read_json(Path(artifact["path"]))
        tops.append(
            {
                "top_per_group": top_per_group,
                "artifact": artifact,
                "review": build_top_summary(payload),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "artifact_suffix": suffix,
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "evaluation_mode": "in_sample_descriptive",
        "out_of_sample_validation": False,
        "holdout_required_before_inference": True,
        "execution_proxy_only": True,
        "outstanding_execution_evidence_gap": OUTSTANDING_EXECUTION_EVIDENCE_GAP,
        "evaluation_time": "T+1 09:45 close for bucket labels; post-09:45 outcomes for outcome summaries",
        "min_sample_for_inference": MIN_SAMPLE_FOR_INFERENCE,
        "boundary": "This report classifies minute-lock samples by post-09:45 buyability proxy, not by actual order fill replay.",
        "bucket_caveats": {
            "one_word_queue": "Outcome rates are conditional on assumed fill; they are not realistic buy probability.",
            "queue_fill_tiers": "Experimental only; early_volume_ratio is not actual fill probability.",
            "queue_fill_missing_fields": "No limit order amount, queue position, cancel rate, order book depth, or actual fill replay is available.",
            "execution_cycles": "execution_difficulty_breakdown does not count intraday open-close cycles.",
            "pre_0930_queue_buy": "Bucket labels require 09:31-09:45 data and must not be used as pre-09:30 queue-buy decisions.",
            "next_day_metrics": "Aligned hit_3pct/hit_5pct/stop_2pct fields are T+1 only and do not include T+2.",
        },
        "minute_lock_definition": {
            "window": "09:31-09:45",
            "min_pct_threshold": 8.0,
            "avg_support_ratio_threshold": 0.5,
            "limit_like_pct_threshold": LIMIT_LIKE_PCT,
        },
        "tops": tops,
    }


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value * 100:.2f}%"


def fmt_num(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value:.2f}"


def render_markdown(review: dict[str, Any]) -> str:
    lines = [
        f"# KPL Minute Lock Execution Review | {review['artifact_suffix']}",
        "",
        "## Boundary",
        f"- {review['boundary']}",
        f"- Evaluation time: `{review['evaluation_time']}`.",
        "- Bucket labels require 09:31-09:45 data; do not use them as pre-09:30 queue-buy rules.",
        "- One-word queue outcome rates are conditional on assumed fill, not realistic buy probability.",
        "- Queue fill proxy lacks limit order amount, queue position, cancel rate, order book depth, and actual fill replay.",
        "- Execution buckets do not count intraday open-close cycles.",
        f"- Bucket rates require at least `{review['min_sample_for_inference']}` samples; smaller buckets show `NA` for inference rates.",
        "- This is a read-only historical review. No BUY / AUTO_PASS / trading action is connected.",
        "",
    ]
    for top in review["tops"]:
        summary = top["review"]
        queue_pool = summary["queue_buy_uncertain_fill"]
        openable_pool = summary["openable_pool"]
        opened_below = summary["openable_breakdown"]["opened_below_limit_like"]
        loosened = summary["openable_breakdown"]["opened_limit_then_loosened"]
        execution = summary["execution_difficulty_breakdown"]
        fill_proxy = summary["fill_probability_proxy"]
        queue_tiers = fill_proxy["queue_pool_tiers"]
        thresholds = fill_proxy["one_word_volume_ratio_thresholds"]
        chase_proxy = summary["chase_tolerance_proxy"]["by_execution_bucket"]
        lines.extend(
            [
                f"## Top{top['top_per_group']}",
                f"- Candidates `{summary['candidate_count']}`; minute_lock `{summary['minute_lock_count']}`; lock share `{fmt_pct(summary['minute_lock_rate_on_candidates'])}`.",
                f"- Queue-buy uncertain fill: `{queue_pool['count']}` ({fmt_pct(queue_pool['share_on_minute_lock'])} of minute_lock) ; "
                f"final >=8% `{fmt_pct(queue_pool['final_ge_8_rate'])}` ; final limit-like `{fmt_pct(queue_pool['final_limit_like_rate'])}`.",
                f"- Openable pool: `{openable_pool['count']}` ({fmt_pct(openable_pool['share_on_minute_lock'])} of minute_lock) ; "
                f"final >=8% `{fmt_pct(openable_pool['final_ge_8_rate'])}` ; final limit-like `{fmt_pct(openable_pool['final_limit_like_rate'])}`.",
                f"- Shadow-aligned T+1 metrics: queue hit3 `{fmt_pct(queue_pool['hit_3pct_rate'])}` / "
                f"hit5 `{fmt_pct(queue_pool['hit_5pct_rate'])}` / stop2 `{fmt_pct(queue_pool['stop_2pct_rate'])}` / "
                f"avg high `{fmt_num(queue_pool['avg_next_day_max_high_pct'])}` / avg drawdown `{fmt_num(queue_pool['avg_next_day_max_drawdown_pct'])}`; "
                f"openable hit3 `{fmt_pct(openable_pool['hit_3pct_rate'])}` / hit5 `{fmt_pct(openable_pool['hit_5pct_rate'])}` / stop2 `{fmt_pct(openable_pool['stop_2pct_rate'])}`.",
                f"- Openable breakdown: opened below limit-like `{opened_below['count']}` ; opened strong then loosened `{loosened['count']}`.",
                f"- Execution difficulty: one-word queue `{execution['one_word_queue']['count']}` ; "
                f"relock queue `{execution['relock_queue']['count']}` ; "
                f"opened below limit-like `{execution['opened_below_limit_like']['count']}` ; "
                f"opened strong then loosened without re-lock by 09:45 `{execution['opened_strong_loosened_not_locked_by_0945']['count']}`.",
                f"- Queue fill proxy: `{fill_proxy['status']}`; early-volume-ratio p25 `{thresholds['p25']:.6f}` ; p75 `{thresholds['p75']:.6f}` ; "
                f"low-turnover one-word `{queue_tiers['one_word_low_turnover']['count']}` ; "
                f"medium-turnover one-word `{queue_tiers['one_word_medium_turnover']['count']}` ; "
                f"high-turnover one-word `{queue_tiers['one_word_high_turnover']['count']}` ; "
                f"relock queue elevated `{queue_tiers['relock_queue_elevated']['count']}`.",
                f"- 09:45 chase tolerance: one-word `{chase_proxy['one_word_queue']['reason']}` ; "
                f"relock `{chase_proxy['relock_queue']['reason']}` ; "
                f"opened-below avg upside `{fmt_num(chase_proxy['opened_below_limit_like']['avg_max_upside_after_0945_pct_pts_vs_preclose'])}` pct-pts ; "
                f"opened-strong-loosened avg upside `{fmt_num(chase_proxy['opened_strong_loosened_not_locked_by_0945']['avg_max_upside_after_0945_pct_pts_vs_preclose'])}` pct-pts.",
            ]
        )
        examples = openable_pool["examples"]
        if examples:
            lines.append("- Openable examples:")
            for item in examples:
                lines.append(
                    f"  - `{item['next_date']} {item['code']} {item['name']}` "
                    f"open `{fmt_num(item['open_pct'])}` / min `{fmt_num(item['min_pct'])}` / "
                    f"09:45 `{fmt_num(item['close_0945_pct'])}` / final `{fmt_num(item['final_pct'])}`."
                )
        lines.append("")
    return "\n".join(lines)


def save_outputs(review: dict[str, Any]) -> dict[str, str]:
    suffix = str(review["artifact_suffix"])
    json_path = KAIPANLA_TRACK_PATH / f"minute_lock_execution_review_{suffix}.json"
    latest_json_path = KAIPANLA_TRACK_PATH / "minute_lock_execution_review_latest.json"
    md_path = OUTPUT_PATH / f"minute_lock_execution_review_{suffix}.md"
    atomic_write_json(json_path, review)
    atomic_write_json(latest_json_path, review)
    atomic_write_text(md_path, render_markdown(review))
    return {
        "json": str(json_path),
        "latest_json": str(latest_json_path),
        "markdown": str(md_path),
    }


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    review = build_review()
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = save_outputs(review)
    top1 = next((item for item in review["tops"] if int(item["top_per_group"]) == 1), None)
    if top1 is None:
        raise RuntimeError("top1 historical review missing")
    queue_count = ((top1.get("review") or {}).get("queue_buy_uncertain_fill") or {}).get("count")
    openable_count = ((top1.get("review") or {}).get("openable_pool") or {}).get("count")
    message = f"minute lock execution review built: top1 queue={queue_count} openable={openable_count}"
    write_task_status("success", message, outputs=outputs, summary={"top1_queue_count": queue_count, "top1_openable_count": openable_count})
    print(json.dumps({"ok": True, "message": message, "outputs": outputs}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
