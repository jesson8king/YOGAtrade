#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit YOGA Brain action decisions against cached daily bars.

This is a read-only replay audit for brain_evening decisions. It does not
change pipeline, Brain, AI Gate, Confirm, or notification behavior.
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
    if isinstance(value, str):
        numbers = re.findall(r"-?\d+(?:\.\d+)?", value)
        if not numbers:
            return default
        value = numbers[0]
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return parsed


def normalize_code(code: str) -> str:
    clean = str(code or "").strip()
    if not clean:
        return ""
    if "." in clean:
        return clean
    if clean.startswith("6"):
        return f"{clean}.SH"
    return f"{clean}.SZ"


def normalize_action(action: Any) -> str:
    value = str(action or "UNKNOWN").upper()
    if value.startswith("REJECT"):
        return "REJECT"
    if value in {"BUY", "WATCH", "HOLD"}:
        return value
    return value or "UNKNOWN"


def group_value(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    text = str(value or "")
    return text if text else "UNKNOWN"


def canonical_brain_files() -> List[str]:
    files = []
    for path in sorted(glob.glob(os.path.join(TRACK_PATH, "brain_evening_20*.json"))):
        base = os.path.basename(path)
        if "_opus" in base or "_review" in base:
            continue
        files.append(path)
    return files


def load_daily_history() -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))):
        frame = pd.read_pickle(path)
        frames.append(frame)
    if not frames:
        raise FileNotFoundError(f"no daily cache under {DAILY_CACHE_PATH}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def future_rows_for_code(daily: pd.DataFrame, code: str, signal_date: str) -> pd.DataFrame:
    rows = daily[(daily["ts_code"] == code) & (daily["trade_date"] > signal_date)].copy()
    return rows.sort_values("trade_date").head(5).reset_index(drop=True)


def replay_pick(pick: Dict[str, Any], signal_date: str, daily: pd.DataFrame) -> Dict[str, Any]:
    code = normalize_code(str(pick.get("ts_code", "") or pick.get("code", "")))
    raw_action = str(pick.get("action", "UNKNOWN") or "UNKNOWN")
    action = normalize_action(raw_action)
    future = future_rows_for_code(daily, code, signal_date)
    base: Dict[str, Any] = {
        "signal_date": signal_date,
        "code": code,
        "name": str(pick.get("name", "")),
        "action": action,
        "raw_action": raw_action,
        "confidence": finite_float(pick.get("confidence"), 0.0),
        "bear_score": finite_float(pick.get("bear_score"), 0.0),
        "entry_contract": "T+1_open",
    }
    if not code:
        return {**base, "status": "invalid", "reason": "missing_code"}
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
    t3_close_gain = (t3_max_close / entry_price - 1.0) * 100.0
    t3_intraday_gain = (t3_max_high / entry_price - 1.0) * 100.0
    t3_drawdown = (t3_min_low / entry_price - 1.0) * 100.0
    t5_drawdown = (t5_min_low / entry_price - 1.0) * 100.0
    t5_close_return = (t5_close / entry_price - 1.0) * 100.0 if t5_close > 0 else None
    return {
        **base,
        "status": "ready" if len(future) >= 5 else "partial",
        "entry_date": str(entry.get("trade_date")),
        "entry_price": round(entry_price, 4),
        "future_days": int(len(future)),
        "t3_close_max_gain_pct": round(t3_close_gain, 4),
        "t3_intraday_max_gain_pct": round(t3_intraday_gain, 4),
        "t3_max_drawdown_pct": round(t3_drawdown, 4),
        "t5_max_drawdown_pct": round(t5_drawdown, 4),
        "t5_close_return_pct": round(t5_close_return, 4) if t5_close_return is not None else None,
        "t5_fail_5pct": bool(t5_min_low <= entry_price * 0.95),
    }


def collect_decisions(daily: pd.DataFrame) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    files = canonical_brain_files()
    day_reports: List[Dict[str, Any]] = []
    rows: List[Dict[str, Any]] = []
    for path in files:
        data = load_json(path)
        date_str = str(data.get("date", ""))
        decision = data.get("decision", {})
        if not isinstance(decision, dict):
            decision = {}
        picks = decision.get("picks", [])
        if not isinstance(picks, list):
            picks = []
        day_rows = []
        for pick in picks:
            if not isinstance(pick, dict):
                continue
            replay = replay_pick(pick, date_str, daily)
            replay["source_file"] = os.path.basename(path)
            replay["model_used"] = str(data.get("model_used", ""))
            replay["fallback"] = bool(data.get("fallback", False))
            replay["engine"] = str(data.get("engine", ""))
            rows.append(replay)
            day_rows.append(replay)
        day_reports.append(
            {
                "date": date_str,
                "source_file": os.path.basename(path),
                "model_used": str(data.get("model_used", "")),
                "fallback": bool(data.get("fallback", False)),
                "pick_count": len(day_rows),
                "ready_count": sum(1 for row in day_rows if row.get("status") == "ready"),
                "partial_count": sum(1 for row in day_rows if row.get("status") == "partial"),
                "pending_count": sum(1 for row in day_rows if row.get("status") == "pending"),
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
        name = group_value(row.get(key, ""))
        result.setdefault(name, []).append(row)
    return result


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


def action_comparisons(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    groups = group_by(ready, "action")
    buy_values = numeric_values(groups.get("BUY", []), "t3_close_max_gain_pct")
    watch_values = numeric_values(groups.get("WATCH", []), "t3_close_max_gain_pct")
    reject_values = numeric_values(groups.get("REJECT", []), "t3_close_max_gain_pct")
    return {
        "metric": "t3_close_max_gain_pct",
        "buy_vs_watch_p_value": mann_whitney_two_sided_p_value(buy_values, watch_values),
        "buy_vs_reject_p_value": mann_whitney_two_sided_p_value(buy_values, reject_values),
        "buy_n": len(buy_values),
        "watch_n": len(watch_values),
        "reject_n": len(reject_values),
        "status": "computed_where_both_sides_n_ge_5",
    }


def build_audit(write_output: bool) -> Dict[str, Any]:
    daily = load_daily_history()
    rows, day_reports = collect_decisions(daily)
    action_groups = group_by(rows, "action")
    model_groups = group_by(rows, "model_used")
    fallback_groups = group_by(rows, "fallback")
    summaries_by_action = {
        name: summarize_group(name, group_rows)
        for name, group_rows in sorted(action_groups.items())
    }
    summaries_by_model = {
        name: summarize_group(name or "EMPTY_MODEL", group_rows)
        for name, group_rows in sorted(model_groups.items())
    }
    summaries_by_fallback = {
        name: summarize_group(f"fallback={name}", group_rows)
        for name, group_rows in sorted(fallback_groups.items())
    }
    buy_summary = summaries_by_action.get("BUY", {})
    reject_reasons = [
        "Brain action layer has not passed controlled replay audit.",
        "BUY ready sample is too small for promotion-grade confidence.",
        "Existing signal_tracking is observational and lacks frozen prompt/control replay.",
    ]
    if buy_summary.get("avg_t3_close_max_gain_pct") is not None and buy_summary.get("avg_t3_close_max_gain_pct", 0) <= 0:
        reject_reasons.append("BUY average T3 close max gain is non-positive.")

    payload: Dict[str, Any] = {
        "schema_version": "brain_decision_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "promotion_decision": "reject_promotion",
        "reject_reasons": reject_reasons,
        "entry_contract": "T+1_open",
        "source_files": {
            "brain_evening_canonical_count": len(canonical_brain_files()),
            "daily_cache_count": len(glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))),
        },
        "day_reports": day_reports,
        "summary": {
            "overall": summarize_group("overall", rows),
            "by_action": summaries_by_action,
            "by_model": summaries_by_model,
            "by_fallback": summaries_by_fallback,
            "action_comparisons": action_comparisons(rows),
        },
        "sample_rows": rows,
        "next_action": "keep Brain outputs as research-only until action-level replay and control audit pass",
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "brain_decision_audit_latest.json")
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
                "source_files": payload["source_files"],
                "overall": payload["summary"]["overall"],
                "by_action": payload["summary"]["by_action"],
                "action_comparisons": payload["summary"]["action_comparisons"],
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
