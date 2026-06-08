#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only KPL Lock King execution evidence ledger."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
OUTPUT_PATH = BASE_PATH / "output"
SCHEMA_VERSION = "kpl_lock_king_execution_ledger_v2"
STRATEGY_NAME = "KPL 锁王执行线"
STRATEGY_ID = "kpl_lock_king_execution_line"
MIN_SAMPLE_FOR_INFERENCE = 30
EXECUTION_EVIDENCE_GAP = [
    "limit_order_amount",
    "queue_position",
    "cancel_rate",
    "order_book_depth",
    "intraday_open_close_cycle_count",
    "actual_order_fill",
]

sys.path.insert(0, str(BASE_PATH))

from kpl_minute_lock_execution_review import execution_proxy_label
from kpl_minute_lock_execution_review import is_queue_only
from kpl_minute_lock_execution_review import quantile
from kpl_minute_lock_execution_review import queue_fill_proxy_metrics
from kpl_nextday_watchlist import external_material_absorption_policy
from yoga_runtime import write_task_status


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build KPL Lock King read-only execution evidence ledger.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--input", default="")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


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


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def atomic_write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def latest_top1_artifact() -> Path:
    candidates = sorted(KAIPANLA_TRACK_PATH.glob("minute_confirmation_backtest_top1_historical_*.json"))
    if not candidates:
        raise FileNotFoundError("no minute_confirmation_backtest_top1_historical_*.json artifact found")
    ranked: list[tuple[str, int, Path]] = []
    for path in candidates:
        match = re.fullmatch(r"minute_confirmation_backtest_top1_historical_(\d{8})_(\d{8})\.json", path.name)
        if match is None:
            continue
        start, end = match.group(1), match.group(2)
        span = (dt.datetime.strptime(end, "%Y%m%d") - dt.datetime.strptime(start, "%Y%m%d")).days
        ranked.append((end, span, path))
    if ranked:
        return sorted(ranked)[-1][2]
    return candidates[-1]


def artifact_suffix(path: Path) -> str:
    match = re.fullmatch(r"minute_confirmation_backtest_top1_(.+)\.json", path.name)
    if match is None:
        return dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return match.group(1)


def manual_execution_truth_template() -> dict[str, Any]:
    return {
        "attempted": None,
        "attempt_time": "",
        "attempt_price": None,
        "order_type": "",
        "filled": None,
        "fill_time": "",
        "fill_price": None,
        "fill_ratio": None,
        "cancel_time": "",
        "max_drawdown_after_fill_pct": None,
        "max_profit_after_fill_pct": None,
        "manual_note": "",
    }


def execution_bucket(event: dict[str, Any]) -> str:
    if not bool(event.get("minute_lock_confirmed")):
        return "not_minute_lock"
    if is_queue_only(event):
        return "queue_buy_uncertain_fill"
    return "openable_pool"


def safe_queue_fill_proxy_metrics(event: dict[str, Any]) -> dict[str, float]:
    trend_path = str(event.get("trend_path") or "")
    if not trend_path:
        return {}
    return dict(queue_fill_proxy_metrics(event))


def queue_proxy_thresholds(events: list[dict[str, Any]]) -> dict[str, Any]:
    ratios: list[float] = []
    for event in events:
        if not bool(event.get("minute_lock_confirmed")) or not is_queue_only(event):
            continue
        metrics = safe_queue_fill_proxy_metrics(event)
        if "early_volume_ratio" in metrics:
            ratios.append(float_value(metrics["early_volume_ratio"]))
    return {
        "one_word_queue_p25": round(quantile(ratios, 0.25), 8),
        "one_word_queue_p75": round(quantile(ratios, 0.75), 8),
        "sample_count": len(ratios),
        "min_sample_for_inference": MIN_SAMPLE_FOR_INFERENCE,
    }


def one_word_turnover_bucket(ratio: float | None, thresholds: dict[str, Any]) -> str:
    if ratio is None:
        return "one_word_missing_volume"
    p25 = float_value(thresholds.get("one_word_queue_p25"))
    p75 = float_value(thresholds.get("one_word_queue_p75"))
    if ratio < p25:
        return "one_word_low_turnover"
    if ratio < p75:
        return "one_word_medium_turnover"
    return "one_word_high_turnover"


def would_fill_proxy(event: dict[str, Any], bucket: str, proxy_label: str, thresholds: dict[str, Any]) -> dict[str, Any]:
    metrics = safe_queue_fill_proxy_metrics(event)
    ratio = metrics.get("early_volume_ratio")
    if bucket == "not_minute_lock":
        fill_proxy_tier = "not_minute_lock"
        tier_computable = False
        reason = "minute_lock_not_confirmed"
    elif bucket == "openable_pool":
        fill_proxy_tier = "openable_pool"
        tier_computable = True
        reason = "opened_or_loosened_below_limit_like_by_0945"
    elif proxy_label == "one_word_queue":
        fill_proxy_tier = one_word_turnover_bucket(ratio, thresholds)
        tier_computable = ratio is not None
        reason = "one_word_queue_requires_order_book_for_actual_fill"
    else:
        fill_proxy_tier = f"{proxy_label}_proxy"
        tier_computable = ratio is not None
        reason = "queue_proxy_lacks_order_book_and_actual_fill"
    return {
        "schema_version": "kpl_would_fill_proxy_v1",
        "proxy_only": True,
        "not_actual_fill": True,
        "inference_allowed": False,
        "would_fill": None,
        "tier_computable": tier_computable,
        "fill_proxy_tier": fill_proxy_tier,
        "execution_proxy_label": proxy_label,
        "early_volume": metrics.get("early_volume"),
        "total_volume": metrics.get("total_volume"),
        "early_volume_ratio": ratio,
        "thresholds": thresholds,
        "method": "09:30-09:45 early_volume_ratio tier; no order book, queue position, cancel data, or actual order fill.",
        "reason": reason,
        "missing_evidence": EXECUTION_EVIDENCE_GAP,
    }


def event_row(event: dict[str, Any], source_path: Path, thresholds: dict[str, Any]) -> dict[str, Any]:
    minute_metrics = event.get("minute_metrics") if isinstance(event.get("minute_metrics"), dict) else {}
    trend_outcome = event.get("trend_outcome") if isinstance(event.get("trend_outcome"), dict) else {}
    locked = bool(event.get("minute_lock_confirmed"))
    bucket = execution_bucket(event)
    proxy_label = execution_proxy_label(event) if locked else "not_minute_lock"
    return {
        "strategy_id": STRATEGY_ID,
        "strategy_name": STRATEGY_NAME,
        "source_artifact": str(source_path),
        "signal_date": str(event.get("date", "")),
        "target_date": str(event.get("next_date", "")),
        "next_date_validation_status": str(event.get("next_date_validation_status", "")),
        "code": str(event.get("code", "")),
        "name": str(event.get("name", "")),
        "source_sector": str(event.get("source_sector", "")),
        "strength_gate": {
            "top_per_group": 1,
            "minute_confirmed": bool(event.get("minute_confirmed")),
            "minute_lock_confirmed": locked,
            "minute_lock_reason": str(event.get("minute_lock_reason", "")),
            "min_0931_0945_pct": minute_metrics.get("min_0931_0945_pct"),
            "max_0931_0945_pct": minute_metrics.get("max_0931_0945_pct"),
            "close_0945_pct": minute_metrics.get("close_0945_pct"),
            "avg_support_ratio": minute_metrics.get("avg_support_ratio"),
            "window_points": minute_metrics.get("window_points"),
        },
        "execution_proxy": {
            "execution_bucket": bucket,
            "execution_proxy_label": proxy_label,
            "would_fill_proxy": would_fill_proxy(event, bucket, proxy_label, thresholds),
            "queue_fill_inference_allowed": False,
            "openable_inference_ready": False,
            "evidence_gap": EXECUTION_EVIDENCE_GAP,
        },
        "opening_window": {
            "open_pct": minute_metrics.get("open_pct"),
            "min_pct": minute_metrics.get("min_0931_0945_pct"),
            "max_pct": minute_metrics.get("max_0931_0945_pct"),
            "close_0945_pct": minute_metrics.get("close_0945_pct"),
            "last_price_0945": minute_metrics.get("last_price_0945"),
            "last_avg_0945": minute_metrics.get("last_avg_0945"),
        },
        "target_day_outcome": {
            "outcome_metric_scope": "target_day_intraday_extreme_not_entry_return",
            "high_pct": trend_outcome.get("high_pct"),
            "low_pct": trend_outcome.get("low_pct"),
            "final_pct": trend_outcome.get("final_pct"),
            "full_day_limit_touch": bool(trend_outcome.get("full_day_limit_touch")),
            "final_ge_8": bool(trend_outcome.get("final_ge_8")),
            "stop_2pct": bool(trend_outcome.get("stop_2pct")),
        },
        "manual_execution_truth": manual_execution_truth_template(),
        "promotion_blockers": [
            "auto_trade_eligible_false",
            "promotion_gate_ready_false",
            "queue_fill_inference_allowed_false",
            "actual_order_fill_missing",
            "execution_evidence_gap_non_empty",
        ],
    }


def count_by(rows: list[dict[str, Any]], key_path: tuple[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    outer, inner = key_path
    for row in rows:
        value = row.get(outer, {})
        label = str(value.get(inner, "unknown")) if isinstance(value, dict) else "unknown"
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))


def count_would_fill_buckets(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        execution_proxy = row.get("execution_proxy") if isinstance(row.get("execution_proxy"), dict) else {}
        proxy = execution_proxy.get("would_fill_proxy") if isinstance(execution_proxy.get("would_fill_proxy"), dict) else {}
        label = str(proxy.get("fill_proxy_tier", "unknown"))
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    locked = [row for row in rows if bool((row.get("strength_gate") or {}).get("minute_lock_confirmed"))]
    openable = [row for row in rows if (row.get("execution_proxy") or {}).get("execution_bucket") == "openable_pool"]
    queue = [row for row in rows if (row.get("execution_proxy") or {}).get("execution_bucket") == "queue_buy_uncertain_fill"]
    actual_attempts = [
        row for row in rows
        if (row.get("manual_execution_truth") or {}).get("attempted") is not None
    ]
    proxy_ready = [
        row for row in rows
        if bool((((row.get("execution_proxy") or {}).get("would_fill_proxy") or {}).get("tier_computable")))
    ]
    return {
        "total_candidates": len(rows),
        "minute_lock_count": len(locked),
        "queue_buy_uncertain_fill_count": len(queue),
        "openable_pool_count": len(openable),
        "openable_inference_ready": len(openable) >= MIN_SAMPLE_FOR_INFERENCE,
        "would_fill_proxy_tier_computable_count": len(proxy_ready),
        "would_fill_proxy_tier_counts": count_would_fill_buckets(rows),
        "manual_attempt_truth_count": len(actual_attempts),
        "actual_fill_truth_ready": False,
        "execution_bucket_counts": count_by(rows, ("execution_proxy", "execution_bucket")),
        "execution_proxy_label_counts": count_by(rows, ("execution_proxy", "execution_proxy_label")),
        "promotion_gate_ready": False,
        "promotion_gate_required_openable_count": MIN_SAMPLE_FOR_INFERENCE,
    }


def manual_truth_recorded(row: dict[str, Any]) -> bool:
    truth = row.get("manual_execution_truth", {})
    if not isinstance(truth, dict):
        return False
    return (
        truth.get("filled") is not None
        and truth.get("fill_price") is not None
        and bool(str(truth.get("fill_time", "")))
        and truth.get("fill_ratio") is not None
    )


def discipline_review(rows: list[dict[str, Any]]) -> dict[str, Any]:
    manual_truth_count = sum(1 for row in rows if manual_truth_recorded(row))
    return {
        "manual_truth_ready": False,
        "manual_truth_record_count": manual_truth_count,
        "row_count": len(rows),
        "drawdown_pause_evaluable": False,
        "consecutive_failure_evaluable": False,
        "queue_probability_evaluable": False,
        "proxy_metrics_not_allowed_for_pnl": True,
        "reason": "missing_actual_fill_or_equity_curve",
        "blocked_proxy_fields": [
            "would_fill_proxy",
            "minute_lock_confirmed",
            "target_day_outcome.high_pct",
            "target_day_outcome.final_pct",
        ],
        "required_before_evaluation": [
            "manual_execution_truth.filled",
            "manual_execution_truth.fill_price",
            "manual_execution_truth.fill_time",
            "manual_execution_truth.fill_ratio",
            "equity_curve",
        ],
    }


def build_payload(input_path: Path) -> dict[str, Any]:
    source = read_json(input_path)
    events = source.get("events")
    if not isinstance(events, list):
        events = []
    typed_events = [event for event in events if isinstance(event, dict)]
    thresholds = queue_proxy_thresholds(typed_events)
    rows = [event_row(event, input_path, thresholds) for event in typed_events]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "strategy_id": STRATEGY_ID,
        "strategy_name": STRATEGY_NAME,
        "source_artifact": str(input_path),
        "source_schema_version": str(source.get("schema_version", "")),
        "read_only": True,
        "manual_decision_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "evaluation_mode": "execution_truth_collection",
        "external_material_absorption_policy": external_material_absorption_policy(),
        "outstanding_execution_evidence_gap": EXECUTION_EVIDENCE_GAP,
        "discipline_review": discipline_review(rows),
        "summary": summarize(rows),
        "rows": rows,
        "notes": [
            "This ledger records KPL Lock King execution evidence only.",
            "manual_execution_truth is intentionally empty until the user records actual order attempts and fills.",
            "queue_buy_uncertain_fill is not actual fill probability.",
            "would_fill_proxy is a per-row buyability proxy and must not be treated as actual fill truth.",
            "No BUY, AUTO_PASS, AI Gate, or broker action is connected.",
        ],
    }


def output_paths(suffix: str) -> dict[str, Path]:
    return {
        "json": KAIPANLA_TRACK_PATH / f"lock_king_execution_ledger_{suffix}.json",
        "latest_json": KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json",
        "jsonl": KAIPANLA_TRACK_PATH / f"lock_king_execution_ledger_{suffix}.jsonl",
    }


def save_payload(payload: dict[str, Any], suffix: str) -> dict[str, str]:
    paths = output_paths(suffix)
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    atomic_write_json(paths["json"], payload)
    atomic_write_json(paths["latest_json"], payload)
    atomic_write_jsonl(paths["jsonl"], [row for row in rows if isinstance(row, dict)])
    return {key: str(value) for key, value in paths.items()}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    input_path = Path(str(args.input)).expanduser() if str(args.input) else latest_top1_artifact()
    payload = build_payload(input_path)
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = save_payload(payload, artifact_suffix(input_path))
    summary = payload["summary"]
    message = (
        "lock king execution ledger built: "
        f"minute_lock={summary['minute_lock_count']} "
        f"queue={summary['queue_buy_uncertain_fill_count']} "
        f"openable={summary['openable_pool_count']}"
    )
    write_task_status("success", message, outputs=outputs, summary=summary)
    print(json.dumps({"ok": True, "message": message, "outputs": outputs, "summary": summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
