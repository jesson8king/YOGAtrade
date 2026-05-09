#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Search explainable catalyst_hunter T+1/T+2 filter rules.

This script is research-only. It searches simple threshold rules on existing
replay rows and validates them with time splits to reduce overfitting risk.
"""

from __future__ import annotations

import itertools
import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Sequence


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
REPLAY_PATH = os.path.join(TRACK_PATH, "catalyst_t1t2_replay_latest.json")
OUT_PATH = os.path.join(TRACK_PATH, "catalyst_rule_search_latest.json")
SCHEMA_VERSION = "catalyst_rule_search_v1"


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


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


def rule_match(row: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    pct_chg = finite_float(row.get("pct_chg"), 0.0)
    turnover_rate = finite_float(row.get("turnover_rate"), 0.0)
    avg_amplitude = finite_float(row.get("avg_amplitude"), 0.0)
    total_mv = finite_float(row.get("total_mv_yi"), 0.0)
    sector_chg = finite_float(row.get("sector_chg"), 0.0)
    if pct_chg < rule["pct_min"] or pct_chg > rule["pct_max"]:
        return False
    if turnover_rate < rule["turnover_min"] or turnover_rate > rule["turnover_max"]:
        return False
    if avg_amplitude < rule["amplitude_min"] or avg_amplitude > rule["amplitude_max"]:
        return False
    if total_mv < rule["mv_min"] or total_mv > rule["mv_max"]:
        return False
    if sector_chg < rule["sector_chg_min"] or sector_chg > rule["sector_chg_max"]:
        return False
    return True


def summarize(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    ready = [row for row in rows if row.get("status") == "ready"]
    if not ready:
        return {
            "name": name,
            "ready_count": 0,
            "hit_3pct_t2_rate": None,
            "hit_5pct_t2_rate": None,
            "stop_3pct_t2_rate": None,
            "avg_t2_high_return_pct": None,
            "avg_t2_close_return_pct": None,
        }
    high_returns = [finite_float(row.get("t2_window_high_return_pct"), math.nan) for row in ready]
    high_returns = [value for value in high_returns if math.isfinite(value)]
    close_returns = [finite_float(row.get("t2_close_return_pct"), math.nan) for row in ready]
    close_returns = [value for value in close_returns if math.isfinite(value)]
    drawdowns = [finite_float(row.get("t2_window_max_drawdown_pct"), math.nan) for row in ready]
    drawdowns = [value for value in drawdowns if math.isfinite(value)]
    dates = sorted(set(str(row.get("signal_date", "")) for row in ready))
    return {
        "name": name,
        "ready_count": len(ready),
        "date_count": len(dates),
        "date_range": [dates[0], dates[-1]] if dates else [],
        "hit_3pct_t1_rate": round(sum(1 for row in ready if row.get("hit_3pct_t1")) / len(ready), 4),
        "hit_3pct_t2_rate": round(sum(1 for row in ready if row.get("hit_3pct_t2")) / len(ready), 4),
        "hit_5pct_t2_rate": round(sum(1 for row in ready if row.get("hit_5pct_t2")) / len(ready), 4),
        "stop_2pct_t2_rate": round(sum(1 for row in ready if row.get("stop_2pct_t2")) / len(ready), 4),
        "stop_3pct_t2_rate": round(sum(1 for row in ready if row.get("stop_3pct_t2")) / len(ready), 4),
        "avg_t2_high_return_pct": round(sum(high_returns) / len(high_returns), 4) if high_returns else None,
        "avg_t2_close_return_pct": round(sum(close_returns) / len(close_returns), 4) if close_returns else None,
        "avg_t2_drawdown_pct": round(sum(drawdowns) / len(drawdowns), 4) if drawdowns else None,
    }


def split_rows(rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    dates = sorted(set(str(row.get("signal_date", "")) for row in rows))
    if not dates:
        return {"early": [], "late": [], "all": rows}
    midpoint = dates[len(dates) // 2]
    return {
        "all": rows,
        "early": [row for row in rows if str(row.get("signal_date", "")) < midpoint],
        "late": [row for row in rows if str(row.get("signal_date", "")) >= midpoint],
    }


def sector_guard(rows: List[Dict[str, Any]], max_sector_share: float) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for row in rows:
        sector = str(row.get("sector", "") or "UNKNOWN")
        counts[sector] = counts.get(sector, 0) + 1
    total = len(rows)
    if total == 0:
        return {"max_sector_share": None, "top_sector": "", "top_sector_count": 0}
    top_sector, top_count = max(counts.items(), key=lambda item: item[1])
    return {
        "max_sector_share": round(top_count / total, 4),
        "top_sector": top_sector,
        "top_sector_count": top_count,
        "passes": top_count / total <= max_sector_share,
    }


def score_candidate(summary_all: Dict[str, Any], summary_early: Dict[str, Any], summary_late: Dict[str, Any]) -> float:
    hit_all = finite_float(summary_all.get("hit_3pct_t2_rate"), 0.0)
    hit_early = finite_float(summary_early.get("hit_3pct_t2_rate"), 0.0)
    hit_late = finite_float(summary_late.get("hit_3pct_t2_rate"), 0.0)
    stop_all = finite_float(summary_all.get("stop_3pct_t2_rate"), 1.0)
    close_all = finite_float(summary_all.get("avg_t2_close_return_pct"), 0.0)
    instability = abs(hit_early - hit_late)
    return round(hit_all * 100.0 + close_all * 4.0 - stop_all * 35.0 - instability * 30.0, 4)


def build_rules() -> List[Dict[str, Any]]:
    pct_ranges = [(-6.0, 1.0), (-4.0, 1.0), (-2.0, 1.0), (-6.0, 3.0), (-2.0, 3.0), (0.0, 3.0)]
    turnover_ranges = [(1.0, 20.0), (2.0, 20.0), (3.0, 20.0), (5.0, 20.0), (2.0, 10.0), (5.0, 12.0)]
    amplitude_ranges = [(3.0, 8.0), (4.0, 8.0), (5.0, 8.0), (3.0, 6.0), (4.0, 6.0), (5.0, 12.0)]
    mv_ranges = [(100.0, 500.0), (120.0, 500.0), (200.0, 500.0), (200.0, 600.0), (300.0, 600.0)]
    sector_ranges = [(1.5, 3.0), (1.5, 5.0), (2.0, 3.0), (2.0, 5.0)]
    rules: List[Dict[str, Any]] = []
    for pct, turnover, amplitude, mv, sector in itertools.product(
        pct_ranges, turnover_ranges, amplitude_ranges, mv_ranges, sector_ranges
    ):
        rules.append(
            {
                "pct_min": pct[0],
                "pct_max": pct[1],
                "turnover_min": turnover[0],
                "turnover_max": turnover[1],
                "amplitude_min": amplitude[0],
                "amplitude_max": amplitude[1],
                "mv_min": mv[0],
                "mv_max": mv[1],
                "sector_chg_min": sector[0],
                "sector_chg_max": sector[1],
            }
        )
    return rules


def evaluate_rule(rule: Dict[str, Any], rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    selected = [row for row in rows if rule_match(row, rule)]
    splits = split_rows(selected)
    summary_all = summarize("all", splits["all"])
    summary_early = summarize("early", splits["early"])
    summary_late = summarize("late", splits["late"])
    guard = sector_guard(selected, 0.45)
    score = score_candidate(summary_all, summary_early, summary_late)
    return {
        "rule": rule,
        "score": score,
        "summary": summary_all,
        "split_summary": {
            "early": summary_early,
            "late": summary_late,
        },
        "sector_guard": guard,
    }


def passes_minimum(candidate: Dict[str, Any]) -> bool:
    summary = candidate["summary"]
    early = candidate["split_summary"]["early"]
    late = candidate["split_summary"]["late"]
    guard = candidate["sector_guard"]
    return (
        int(summary.get("ready_count", 0) or 0) >= 25
        and int(early.get("ready_count", 0) or 0) >= 8
        and int(late.get("ready_count", 0) or 0) >= 8
        and finite_float(summary.get("hit_3pct_t2_rate"), 0.0) >= 0.65
        and finite_float(early.get("hit_3pct_t2_rate"), 0.0) >= 0.55
        and finite_float(late.get("hit_3pct_t2_rate"), 0.0) >= 0.55
        and finite_float(summary.get("stop_3pct_t2_rate"), 1.0) <= 0.40
        and bool(guard.get("passes", False))
    )


def build_search() -> Dict[str, Any]:
    replay = load_json(REPLAY_PATH)
    rows = [row for row in replay.get("sample_rows", []) if isinstance(row, dict) and row.get("status") == "ready"]
    baseline = summarize("baseline_all_catalyst", rows)
    evaluated = [evaluate_rule(rule, rows) for rule in build_rules()]
    qualified = [candidate for candidate in evaluated if passes_minimum(candidate)]
    qualified.sort(key=lambda item: float(item["score"]), reverse=True)
    evaluated.sort(key=lambda item: float(item["score"]), reverse=True)
    selected_rule = qualified[0] if qualified else {}
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_rule_search",
        "objective": "Improve catalyst_hunter T+1/T+2 3%-5% hit rate while controlling pre-target drawdown.",
        "baseline": baseline,
        "search_space": {
            "rule_count": len(evaluated),
            "minimum_ready_count": 25,
            "minimum_split_ready_count": 8,
            "minimum_hit_3pct_t2_rate": 0.65,
            "maximum_stop_3pct_t2_rate": 0.40,
            "maximum_sector_share": 0.45,
        },
        "qualified_count": len(qualified),
        "selected_rule": selected_rule,
        "top_qualified_rules": qualified[:20],
        "top_scored_rules": evaluated[:20],
        "operation_decision": "research_rule_candidate_only" if selected_rule else "no_rule_candidate",
        "next_action": "Apply selected rule only to isolated shadow and validate live; do not trade from backtest search.",
    }


def main(argv: Sequence[str]) -> int:
    dry_run = "--dry-run" in argv
    payload = build_search()
    if not dry_run:
        write_json_atomic(OUT_PATH, payload)
        payload["output_path"] = OUT_PATH
    print(
        json.dumps(
            {
                "baseline": payload["baseline"],
                "qualified_count": payload["qualified_count"],
                "selected_rule": payload["selected_rule"],
                "operation_decision": payload["operation_decision"],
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
