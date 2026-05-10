#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit confluence candidates against cached daily bars.

Read-only replay audit. It checks whether confluence improves over pipeline
top picks, and whether river_count/fallback weights are adding signal or noise.
"""

from __future__ import annotations

import glob
import json
import math
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Sequence, Tuple

import pandas as pd


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH = os.path.join(TRACK_PATH, "daily_cache")


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json(path: str, payload: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)


def finite_float(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return parsed


def normalize_code(code: Any) -> str:
    clean = str(code or "").strip()
    if not clean:
        return ""
    if "." in clean:
        return clean
    if clean.startswith("6"):
        return f"{clean}.SH"
    return f"{clean}.SZ"


def load_daily_history() -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no daily cache under {DAILY_CACHE_PATH}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def future_rows_for_code(daily: pd.DataFrame, code: str, signal_date: str) -> pd.DataFrame:
    rows = daily[(daily["ts_code"] == code) & (daily["trade_date"] > signal_date)].copy()
    return rows.sort_values("trade_date").head(5).reset_index(drop=True)


def replay_item(item: Dict[str, Any], signal_date: str, daily: pd.DataFrame, bucket: str) -> Dict[str, Any]:
    code = normalize_code(item.get("ts_code") or item.get("code"))
    rivers = item.get("rivers", [])
    if not isinstance(rivers, list):
        rivers = []
    weight_audit = item.get("weight_audit", {})
    if not isinstance(weight_audit, dict):
        weight_audit = {}
    base: Dict[str, Any] = {
        "signal_date": signal_date,
        "code": code,
        "name": str(item.get("name", "")),
        "bucket": bucket,
        "river_count": int(item.get("river_count", len(rivers)) or 0),
        "rivers": [str(river) for river in rivers],
        "final_score": finite_float(item.get("final_score"), 0.0),
        "trust_label": str(weight_audit.get("trust_label", "")),
        "has_fallback_weight": bool(weight_audit.get("has_fallback", False)),
        "entry_contract": "T+1_open",
    }
    if not code:
        return {**base, "status": "invalid", "reason": "missing_code"}
    future = future_rows_for_code(daily, code, signal_date)
    if future.empty:
        return {**base, "status": "pending", "reason": "no_future_daily_cache"}
    entry = future.iloc[0]
    entry_price = finite_float(entry.get("open"), 0.0)
    if entry_price <= 0:
        return {**base, "status": "invalid", "reason": "invalid_t1_open"}

    t3_rows = future.head(3)
    t5_rows = future.head(5)
    t3_max_close = finite_float(t3_rows["close"].max(), 0.0)
    t3_max_high = finite_float(t3_rows["high"].max(), 0.0)
    t3_min_low = finite_float(t3_rows["low"].min(), 0.0)
    t5_min_low = finite_float(t5_rows["low"].min(), 0.0)
    t5_close = finite_float(t5_rows.iloc[-1].get("close"), 0.0)
    return {
        **base,
        "status": "ready" if len(future) >= 5 else "partial",
        "entry_date": str(entry.get("trade_date")),
        "entry_price": round(entry_price, 4),
        "future_days": int(len(future)),
        "t3_close_max_gain_pct": round((t3_max_close / entry_price - 1.0) * 100.0, 4),
        "t3_intraday_max_gain_pct": round((t3_max_high / entry_price - 1.0) * 100.0, 4),
        "t3_max_drawdown_pct": round((t3_min_low / entry_price - 1.0) * 100.0, 4),
        "t5_max_drawdown_pct": round((t5_min_low / entry_price - 1.0) * 100.0, 4),
        "t5_close_return_pct": round((t5_close / entry_price - 1.0) * 100.0, 4) if t5_close > 0 else None,
        "t5_fail_5pct": bool(t5_min_low <= entry_price * 0.95),
    }


def confluence_files() -> List[str]:
    files = []
    for path in sorted(glob.glob(os.path.join(TRACK_PATH, "confluence_*.json"))):
        if not re.fullmatch(r"confluence_\d{8}\.json", os.path.basename(path)):
            continue
        files.append(path)
    return files


def collect_pipeline_top_for_date(date_str: str, daily: pd.DataFrame, exclude_codes: set[str]) -> List[Dict[str, Any]]:
    path = os.path.join(TRACK_PATH, f"pipeline_report_{date_str}.json")
    if not os.path.exists(path):
        return []
    data = load_json(path)
    rows = []
    for item in data.get("top_picks", []):
        if not isinstance(item, dict):
            continue
        code = normalize_code(item.get("ts_code") or item.get("code"))
        if code in exclude_codes:
            continue
        rows.append(replay_item(item, date_str, daily, "pipeline_top_excluding_confluence"))
    return rows


def collect_rows(daily: pd.DataFrame) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    rows: List[Dict[str, Any]] = []
    day_reports: List[Dict[str, Any]] = []
    for path in confluence_files():
        data = load_json(path)
        date_str = str(data.get("date", ""))
        candidates = data.get("candidates", [])
        if not isinstance(candidates, list):
            candidates = []
        research_candidates = data.get("research_candidates", [])
        if not isinstance(research_candidates, list):
            research_candidates = []
        confluence_rows = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            replay = replay_item(item, date_str, daily, "confluence_candidate")
            replay["source_file"] = os.path.basename(path)
            replay["selection_mode"] = str(data.get("selection_mode", ""))
            rows.append(replay)
            confluence_rows.append(replay)
        confluence_codes = {str(row.get("code", "")) for row in confluence_rows}
        control_rows = collect_pipeline_top_for_date(date_str, daily, confluence_codes)
        for replay in control_rows:
            replay["source_file"] = os.path.basename(path)
            replay["selection_mode"] = str(data.get("selection_mode", ""))
            rows.append(replay)
        selection_mode = str(data.get("selection_mode", ""))
        historical_active_contract_violations = active_contract_violation_count(confluence_rows)
        strict_active_contract_violations = (
            historical_active_contract_violations
            if selection_mode == "strict_multi_river_no_fallback"
            else 0
        )
        day_reports.append(
            {
                "date": date_str,
                "source_file": os.path.basename(path),
                "selection_mode": selection_mode,
                "candidate_count": len(candidates),
                "research_count": len(research_candidates),
                "control_count": len(control_rows),
                "single_river_count": sum(1 for row in confluence_rows if row.get("river_count") == 1),
                "multi_river_count": sum(1 for row in confluence_rows if int(row.get("river_count", 0) or 0) >= 2),
                "fallback_weight_count": sum(1 for row in confluence_rows if row.get("has_fallback_weight")),
                "historical_active_contract_violations": historical_active_contract_violations,
                "strict_active_contract_violations": strict_active_contract_violations,
                "active_contract_violations": historical_active_contract_violations,
            }
        )
    return rows, day_reports


def numeric_values(rows: List[Dict[str, Any]], key: str) -> List[float]:
    values = []
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        parsed = finite_float(value, math.nan)
        if math.isfinite(parsed):
            values.append(parsed)
    return values


def summarize_group(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    partial = [row for row in rows if row.get("status") == "partial"]
    pending = [row for row in rows if row.get("status") == "pending"]
    t3_values = numeric_values(ready, "t3_close_max_gain_pct")
    t5_dd_values = numeric_values(ready, "t5_max_drawdown_pct")
    t5_return_values = numeric_values(ready, "t5_close_return_pct")
    return {
        "name": name,
        "total_count": len(rows),
        "ready_count": len(ready),
        "partial_count": len(partial),
        "pending_count": len(pending),
        "avg_t3_close_max_gain_pct": round(sum(t3_values) / len(t3_values), 4) if t3_values else None,
        "positive_t3_rate": round(sum(1 for value in t3_values if value > 0) / len(t3_values), 4) if t3_values else None,
        "avg_t5_max_drawdown_pct": round(sum(t5_dd_values) / len(t5_dd_values), 4) if t5_dd_values else None,
        "avg_t5_close_return_pct": round(sum(t5_return_values) / len(t5_return_values), 4) if t5_return_values else None,
        "t5_fail_5pct_rate": round(sum(1 for row in ready if row.get("t5_fail_5pct")) / len(ready), 4) if ready else None,
    }


def group_by(rows: List[Dict[str, Any]], key: str) -> Dict[str, List[Dict[str, Any]]]:
    result: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        name = str(row.get(key, "") or "UNKNOWN")
        result.setdefault(name, []).append(row)
    return result


def river_count_bucket(row: Dict[str, Any]) -> str:
    count = int(row.get("river_count", 0) or 0)
    return "multi_river" if count >= 2 else "single_river"


def fallback_bucket(row: Dict[str, Any]) -> str:
    return "fallback_weight" if row.get("has_fallback_weight") else "non_fallback_or_unknown"


def active_contract_violation_count(rows: List[Dict[str, Any]]) -> int:
    return sum(
        1
        for row in rows
        if int(row.get("river_count", 0) or 0) < 2 or row.get("has_fallback_weight")
    )


def mann_whitney_two_sided_p_value(left: List[float], right: List[float]) -> float | None:
    if len(left) < 5 or len(right) < 5:
        return None
    combined = [(value, 0) for value in left] + [(value, 1) for value in right]
    combined.sort(key=lambda item: item[0])
    ranks: List[Tuple[Tuple[float, int], float]] = []
    idx = 0
    while idx < len(combined):
        end = idx + 1
        while end < len(combined) and combined[end][0] == combined[idx][0]:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for current in range(idx, end):
            ranks.append((combined[current], avg_rank))
        idx = end
    rank_sum_left = sum(rank for item, rank in ranks if item[1] == 0)
    n_left = float(len(left))
    n_right = float(len(right))
    variance_u = n_left * n_right * (n_left + n_right + 1.0) / 12.0
    if variance_u <= 0:
        return None
    u_left = rank_sum_left - n_left * (n_left + 1.0) / 2.0
    mean_u = n_left * n_right / 2.0
    z_score = (u_left - mean_u) / math.sqrt(variance_u)
    return round(math.erfc(abs(z_score) / math.sqrt(2.0)), 6)


def confluence_vs_pipeline(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    conf = [row for row in ready if row.get("bucket") == "confluence_candidate"]
    control = [row for row in ready if row.get("bucket") == "pipeline_top_excluding_confluence"]
    conf_values = numeric_values(conf, "t3_close_max_gain_pct")
    control_values = numeric_values(control, "t3_close_max_gain_pct")
    return {
        "metric": "t3_close_max_gain_pct",
        "confluence_ready_n": len(conf_values),
        "pipeline_control_ready_n": len(control_values),
        "confluence_avg": round(sum(conf_values) / len(conf_values), 4) if conf_values else None,
        "pipeline_control_avg": round(sum(control_values) / len(control_values), 4) if control_values else None,
        "p_value": mann_whitney_two_sided_p_value(conf_values, control_values),
        "status": "computed" if len(conf_values) >= 5 and len(control_values) >= 5 else "insufficient_samples",
    }


def derived_bucket_summaries(rows: List[Dict[str, Any]], bucket_name: str) -> Dict[str, Dict[str, Any]]:
    augmented = []
    for row in rows:
        if row.get("bucket") != "confluence_candidate":
            continue
        copy = dict(row)
        if bucket_name == "river_count_bucket":
            copy[bucket_name] = river_count_bucket(row)
        elif bucket_name == "fallback_bucket":
            copy[bucket_name] = fallback_bucket(row)
        else:
            raise ValueError(f"unsupported bucket: {bucket_name}")
        augmented.append(copy)
    return {
        name: summarize_group(name, group_rows)
        for name, group_rows in sorted(group_by(augmented, bucket_name).items())
    }


def build_audit(write_output: bool) -> Dict[str, Any]:
    daily = load_daily_history()
    rows, day_reports = collect_rows(daily)
    conf_rows = [row for row in rows if row.get("bucket") == "confluence_candidate"]
    strict_conf_rows = [
        row
        for row in conf_rows
        if row.get("selection_mode") == "strict_multi_river_no_fallback"
    ]
    strict_source_files = {str(row.get("source_file", "")) for row in strict_conf_rows}
    strict_rows = [
        row
        for row in rows
        if str(row.get("source_file", "")) in strict_source_files
    ]
    control_rows = [row for row in rows if row.get("bucket") == "pipeline_top_excluding_confluence"]
    comparison = confluence_vs_pipeline(rows)
    multi_ready = [
        row
        for row in conf_rows
        if row.get("status") == "ready" and int(row.get("river_count", 0) or 0) >= 2
    ]
    single_count = sum(1 for row in conf_rows if int(row.get("river_count", 0) or 0) == 1)
    fallback_count = sum(1 for row in conf_rows if row.get("has_fallback_weight"))
    active_contract_violations = active_contract_violation_count(conf_rows)
    strict_active_contract_violations = active_contract_violation_count(strict_conf_rows)
    reject_reasons = []
    if single_count > 0:
        reject_reasons.append(
            "Active Confluence candidates include single-river rows, so the module is not acting as true multi-source confluence."
        )
    if fallback_count > 0:
        reject_reasons.append("Active Confluence candidates include fallback weights; isolate them before promotion.")
    if len(multi_ready) < 20:
        reject_reasons.append("Multi-river ready sample is too small for promotion-grade evidence.")
    if comparison.get("p_value") is None or finite_float(comparison.get("p_value"), 1.0) >= 0.1:
        reject_reasons.append("Confluence does not show statistically significant lift versus Pipeline Top controls.")
    payload: Dict[str, Any] = {
        "schema_version": "confluence_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "promotion_decision": "reject_promotion",
        "reject_reasons": reject_reasons,
        "entry_contract": "T+1_open",
        "source_files": {
            "confluence_file_count": len(confluence_files()),
            "daily_cache_count": len(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))),
        },
        "structure_summary": {
            "candidate_count": len(conf_rows),
            "single_river_count": single_count,
            "multi_river_count": sum(1 for row in conf_rows if int(row.get("river_count", 0) or 0) >= 2),
            "fallback_weight_count": fallback_count,
            "active_contract_violations": active_contract_violations,
        },
        "strict_structure_summary": {
            "candidate_count": len(strict_conf_rows),
            "single_river_count": sum(1 for row in strict_conf_rows if int(row.get("river_count", 0) or 0) == 1),
            "multi_river_count": sum(1 for row in strict_conf_rows if int(row.get("river_count", 0) or 0) >= 2),
            "fallback_weight_count": sum(1 for row in strict_conf_rows if row.get("has_fallback_weight")),
            "active_contract_violations": strict_active_contract_violations,
        },
        "day_reports": day_reports,
        "summary": {
            "confluence_candidates": summarize_group("confluence_candidates", conf_rows),
            "strict_confluence_candidates": summarize_group("strict_confluence_candidates", strict_conf_rows),
            "pipeline_top_excluding_confluence": summarize_group("pipeline_top_excluding_confluence", control_rows),
            "confluence_vs_pipeline": comparison,
            "strict_confluence_vs_pipeline": confluence_vs_pipeline(strict_rows),
            "by_river_count": derived_bucket_summaries(rows, "river_count_bucket"),
            "by_fallback": derived_bucket_summaries(rows, "fallback_bucket"),
        },
        "sample_rows": rows,
        "next_action": "treat confluence as research-only; require multi-river sample and no-fallback replay before promotion",
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "confluence_audit_latest.json")
        write_json(out_path, payload)
        payload["output_path"] = out_path
    return payload


def main(argv: Sequence[str]) -> int:
    write_output = "--dry-run" not in argv
    payload = build_audit(write_output)
    print(
        json.dumps(
            {
                "promotion_decision": payload["promotion_decision"],
                "structure_summary": payload["structure_summary"],
                "strict_structure_summary": payload["strict_structure_summary"],
                "summary": payload["summary"],
                "output_path": payload.get("output_path", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
