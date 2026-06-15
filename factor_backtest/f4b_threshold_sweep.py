#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sensitivity sweep for F4b thresholds on replayed candidate days."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import guidance_engine_replay as replay
import yoga_intraday_guidance_engine as eng

TRACK_DIR = BASE_DIR / "track"
HANDOFF_DIR = TRACK_DIR / "handoffs"

GRID_PCT = (3.0, 3.5, 4.0, 4.5, 5.0)
GRID_VOL = (1.5, 1.8, 2.0, 2.2, 2.5)
GRID_NEAR_HIGH = (0.985, 0.99, 0.995)
GRID_NOMONEY = ((5.0, 2.2), (5.5, 2.5), (6.0, 2.8))
DEFAULTS = (4.0, 1.8, 0.99, 5.5, 2.5)


@contextmanager
def patched_thresholds(pct: float, vol: float, near_high: float, nomoney_pct: float, nomoney_vol: float) -> Any:
    original = (
        eng.F4B_MIN_PCT,
        eng.F4B_MIN_INTRADAY_VOL_RATIO,
        eng.F4B_MIN_PRICE_VS_HIGH,
        eng.F4B_NOMONEY_MIN_PCT,
        eng.F4B_NOMONEY_MIN_VOL_RATIO,
    )
    eng.F4B_MIN_PCT = pct
    eng.F4B_MIN_INTRADAY_VOL_RATIO = vol
    eng.F4B_MIN_PRICE_VS_HIGH = near_high
    eng.F4B_NOMONEY_MIN_PCT = nomoney_pct
    eng.F4B_NOMONEY_MIN_VOL_RATIO = nomoney_vol
    try:
        yield
    finally:
        eng.F4B_MIN_PCT, eng.F4B_MIN_INTRADAY_VOL_RATIO, eng.F4B_MIN_PRICE_VS_HIGH, eng.F4B_NOMONEY_MIN_PCT, eng.F4B_NOMONEY_MIN_VOL_RATIO = original


def score_row(row: dict[str, Any]) -> float:
    sample_count = int(row["trigger_count_total"])
    median = float(row["next_open_median"] or 0.0)
    false_positive = int(row["false_positive_count"])
    return round(median * sample_count - 5.0 * false_positive, 4)


def summarize_combo(events: list[dict[str, Any]]) -> dict[str, Any]:
    f4b = [event for event in events if str(event.get("event_family")) in {"F4b money", "F4b tape-only"}]
    money = [event for event in f4b if str(event.get("event_family")) == "F4b money"]
    tape = [event for event in f4b if str(event.get("event_family")) == "F4b tape-only"]
    returns = [float(event["ret_next_open_pct"]) for event in f4b if event.get("ret_next_open_pct") is not None]
    overlap = replay.overlap_stats(events)
    return {
        "trigger_count_total": len(f4b),
        "trigger_count_money": len(money),
        "trigger_count_tape": len(tape),
        "next_open_mean": replay.summarize_returns(returns)["mean"],
        "next_open_median": replay.summarize_returns(returns)["median"],
        "next_open_p25": replay.summarize_returns(returns)["p25"],
        "next_open_p75": replay.summarize_returns(returns)["p75"],
        "hit_rate_gt_2pct": round(sum(1 for value in returns if value > 2.0) / len(returns), 4) if returns else None,
        "false_positive_rate_lt_minus_2pct": round(sum(1 for value in returns if value < -2.0) / len(returns), 4) if returns else None,
        "false_positive_count": sum(1 for value in returns if value < -2.0),
        "overlap_rate_vs_f4": overlap["overlap_rate_vs_f4b"],
    }


def main() -> None:
    replay_json = HANDOFF_DIR / "F4b_replay_report_latest.json"
    trade_days = replay.resolve_trade_days("20260317", "20260612", 60)
    prepared_days, missing = replay.prepared_days_for_window(trade_days)
    baseline_events = replay.replay_prepared_days(prepared_days)
    baseline_money = [float(event["ret_next_open_pct"]) for event in baseline_events if str(event.get("event_family")) == "F4b money" and event.get("ret_next_open_pct") is not None]
    baseline_tape = [float(event["ret_next_open_pct"]) for event in baseline_events if str(event.get("event_family")) == "F4b tape-only" and event.get("ret_next_open_pct") is not None]
    baseline_edge = (sum(baseline_money) / len(baseline_money)) if baseline_money else None
    if baseline_edge is None or baseline_edge <= 0:
        lines = [
            "# F4b threshold sweep skipped",
            "",
            f"- generated_at: `{datetime.now().isoformat(timespec='seconds')}`",
            f"- reason: `baseline replay shows no positive F4b money edge: {baseline_edge}`",
            f"- baseline_tape_mean: `{round(sum(baseline_tape) / len(baseline_tape), 4) if baseline_tape else None}`",
            f"- missing_records: `{len(missing)}`",
        ]
        md_path = HANDOFF_DIR / "F4b_threshold_sweep.md"
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(json.dumps({"md_path": str(md_path), "skipped": True}, ensure_ascii=False))
        return
    rows: list[dict[str, Any]] = []
    for pct in GRID_PCT:
        for vol in GRID_VOL:
            for near_high in GRID_NEAR_HIGH:
                for nomoney_pct, nomoney_vol in GRID_NOMONEY:
                    with patched_thresholds(pct, vol, near_high, nomoney_pct, nomoney_vol):
                        events = replay.replay_prepared_days(prepared_days)
                    summary = summarize_combo(events)
                    summary.update(
                        {
                            "F4B_MIN_PCT": pct,
                            "F4B_MIN_INTRADAY_VOL_RATIO": vol,
                            "F4B_MIN_PRICE_VS_HIGH": near_high,
                            "F4B_NOMONEY_MIN_PCT": nomoney_pct,
                            "F4B_NOMONEY_MIN_VOL_RATIO": nomoney_vol,
                        }
                    )
                    summary["score"] = score_row(summary)
                    rows.append(summary)
    top_rows = sorted(rows, key=lambda item: float(item["score"]), reverse=True)[:5]
    default_row = next(
        row for row in rows
        if (
            row["F4B_MIN_PCT"],
            row["F4B_MIN_INTRADAY_VOL_RATIO"],
            row["F4B_MIN_PRICE_VS_HIGH"],
            row["F4B_NOMONEY_MIN_PCT"],
            row["F4B_NOMONEY_MIN_VOL_RATIO"],
        ) == DEFAULTS
    )
    best_row = top_rows[0]
    lines = [
        "# F4b threshold sweep",
        "",
        f"- generated_at: `{datetime.now().isoformat(timespec='seconds')}`",
        f"- trade_days: `{len(trade_days)}`",
        f"- prepared_candidate_days: `{len(prepared_days)}`",
        f"- combinations: `{len(rows)}`",
        f"- default_row: `{json.dumps(default_row, ensure_ascii=False)}`",
        f"- recommended_row: `{json.dumps(best_row, ensure_ascii=False)}`",
        "",
        "## Top 5",
        "",
    ]
    for row in top_rows:
        lines.append(f"- {json.dumps(row, ensure_ascii=False)}")
    lines.extend(["", "## All combinations", ""])
    for row in rows:
        lines.append(json.dumps(row, ensure_ascii=False))
    lines.extend(
        [
            "",
            "## Recommendation",
            "",
            (
                f"- 推荐生产值 = ({best_row['F4B_MIN_PCT']}, {best_row['F4B_MIN_INTRADAY_VOL_RATIO']}, "
                f"{best_row['F4B_MIN_PRICE_VS_HIGH']}, {best_row['F4B_NOMONEY_MIN_PCT']}, {best_row['F4B_NOMONEY_MIN_VOL_RATIO']})"
            ),
            f"- 与默认值相比，next_open_mean 差异 = {round((best_row['next_open_mean'] or 0.0) - (default_row['next_open_mean'] or 0.0), 4)}",
            f"- 与默认值相比，false_positive_rate 差异 = {round((best_row['false_positive_rate_lt_minus_2pct'] or 0.0) - (default_row['false_positive_rate_lt_minus_2pct'] or 0.0), 4)}",
        ]
    )
    md_path = HANDOFF_DIR / "F4b_threshold_sweep.md"
    json_path = HANDOFF_DIR / "F4b_threshold_sweep.json"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps({"rows": rows, "top_rows": top_rows, "default_row": default_row, "recommended_row": best_row}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"md_path": str(md_path), "json_path": str(json_path), "combinations": len(rows)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
