#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Replay THS watchlist on 20260615 and report first should-have-fired events."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import f4_breakout_calibration as cal
import guidance_engine_replay as replay

TRACK_DIR = BASE_DIR / "track"
WATCHLIST_PATH = TRACK_DIR / "ths_self_selected_watchlist.json"
HANDOFF_DIR = TRACK_DIR / "handoffs"
TRADE_DATE = "20260615"


def load_watchlist() -> list[dict[str, str]]:
    payload = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    rows = payload.get("items")
    if not isinstance(rows, list):
        raise TypeError(f"watchlist items must be list: {WATCHLIST_PATH}")
    result: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = cal.normalize_ts_code(row.get("code") or row.get("ts_code"))
        if not code:
            continue
        result.append({"ts_code": code, "name": str(row.get("name") or code)})
    return result


def best_blocker_summary(day_bars: list[dict[str, Any]], history_bars: list[dict[str, Any]], pre_close: float | None, limit_up: float | None) -> dict[str, Any]:
    best_pct = None
    best_vol_ratio = None
    best_time = None
    for index in range(len(day_bars)):
        now = day_bars[index]["time"] + timedelta(minutes=5, seconds=60)
        snapshot = replay.build_snapshot(day_bars, index, pre_close, limit_up, now)
        pct = replay.eng.compute_pct(snapshot)
        vol_ratio = replay.eng.cumulative_intraday_volume_ratio(replay.engine_rows(history_bars + day_bars[: index + 1]), now)
        if pct is None:
            continue
        if best_pct is None or pct > best_pct:
            best_pct = pct
            best_vol_ratio = vol_ratio
            best_time = now.strftime("%H:%M:%S")
    return {"best_pct": best_pct, "best_vol_ratio": best_vol_ratio, "best_time": best_time}


def main() -> None:
    watchlist = load_watchlist()
    trade_days = replay.resolve_trade_days("20260606", TRADE_DATE, 10)
    fetch_bars = cal.build_kline_fetcher()
    fetch_pre_close = cal.build_pre_close_fetcher(trade_days[0], trade_days[-1])
    results: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for row in watchlist:
        ts_code = str(row["ts_code"])
        name = str(row["name"])
        try:
            day_bars = fetch_bars(ts_code, TRADE_DATE)
        except Exception as exc:
            missing.append({"ts_code": ts_code, "name": name, "reason": f"day_bars:{type(exc).__name__}"})
            continue
        if not day_bars:
            missing.append({"ts_code": ts_code, "name": name, "reason": "day_bars_missing"})
            continue
        history_bars: list[dict[str, Any]] = []
        for prev_date in cal.previous_trade_days(trade_days, TRADE_DATE, 5):
            history_bars.extend(fetch_bars(ts_code, prev_date))
        pre_close = fetch_pre_close(ts_code, TRADE_DATE)
        limit_pct = cal.stock_limit_pct(ts_code, name)
        limit_up = round(pre_close * (1.0 + limit_pct), 2) if (pre_close and limit_pct) else None
        prepared = replay.PreparedCandidateDay(
            candidate=cal.Candidate(
                trade_date=TRADE_DATE,
                ts_code=ts_code,
                name=name,
                source_family="ths_self_selected",
                candidate_source=str(WATCHLIST_PATH.relative_to(BASE_DIR)),
                trigger_price=0.0,
                support_price=None,
                stop_price=None,
                target_price=None,
            ),
            item={"source_family": "ths_self_selected", "role": "market_watch"},
            trade_date=TRADE_DATE,
            day_bars=day_bars,
            history_bars=history_bars,
            next_day_bars=[],
            pre_close=pre_close,
            limit_up=limit_up,
            kpl_truth=cal.load_kpl_truth(ts_code, TRADE_DATE),
            fundflow_truth=replay.load_fundflow_truth(ts_code, TRADE_DATE),
        )
        events = replay.simulate_prepared_day(prepared)
        day_open = float(day_bars[0]["open"])
        day_close = float(day_bars[-1]["close"])
        eod_pct = round((day_close - day_open) / day_open * 100.0, 4) if day_open > 0 else None
        if events:
            first = min(events, key=lambda item: str(item.get("time") or ""))
            results.append(
                {
                    "ts_code": ts_code,
                    "name": name,
                    "trigger_time": first.get("time"),
                    "family": first.get("event_family"),
                    "gate_level": first.get("gate_level"),
                    "why_not_stronger": first.get("why_not_stronger"),
                    "trigger_close": first.get("entry_price"),
                    "eod_close": day_close,
                    "eod_pct": eod_pct,
                    "trigger_to_eod_pct": round((day_close - float(first.get("entry_price") or 0.0)) / float(first.get("entry_price") or 1.0) * 100.0, 4),
                    "evidence_sources": first.get("evidence_sources"),
                }
            )
        else:
            blocker = best_blocker_summary(day_bars, history_bars, pre_close, limit_up)
            results.append(
                {
                    "ts_code": ts_code,
                    "name": name,
                    "trigger_time": None,
                    "family": None,
                    "gate_level": None,
                    "why_not_stronger": "no_detection",
                    "trigger_close": None,
                    "eod_close": day_close,
                    "eod_pct": eod_pct,
                    "trigger_to_eod_pct": None,
                    "evidence_sources": [],
                    "best_pct": blocker["best_pct"],
                    "best_vol_ratio": blocker["best_vol_ratio"],
                    "best_time": blocker["best_time"],
                }
            )
    rows_sorted = sorted(results, key=lambda item: (item.get("eod_pct") is None, -(item.get("eod_pct") or -9999.0)))
    should_push = [row for row in rows_sorted if row.get("gate_level") in {"manual_review", "high_conviction"}]
    actual_ths_pushes = 0
    hit_count = sum(1 for row in should_push if (row.get("eod_pct") or 0.0) > 5.0)
    false_positive_count = sum(1 for row in should_push if (row.get("eod_pct") or 0.0) < 0.0)
    lines = [
        "# F4b should-have-fired 20260615",
        "",
        f"- generated_at: `{datetime.now().isoformat(timespec='seconds')}`",
        f"- watchlist_count: `{len(watchlist)}`",
        f"- actual_ths_pushes_today: `{actual_ths_pushes}`",
        f"- should_push_after_changes: `{len(should_push)}`",
        f"- hit_count_eod_gt_5pct: `{hit_count}`",
        f"- false_positive_eod_lt_0: `{false_positive_count}`",
        f"- missing_data_count: `{len(missing)}`",
        "",
        "| ts_code | name | trigger_time | family | gate | eod_pct | trigger_to_eod_pct | note |",
        "|---|---|---|---|---|---:|---:|---|",
    ]
    for row in rows_sorted:
        note = ""
        if row.get("gate_level") in {"manual_review", "high_conviction"} and (row.get("eod_pct") or 0.0) < 0.0:
            note = "FALSE_POSITIVE_EOD_LT_0"
        elif row.get("gate_level") in {"manual_review", "high_conviction"} and (row.get("eod_pct") or 0.0) > 5.0:
            note = "HIT_EOD_GT_5"
        elif row.get("family") is None:
            note = f"NO_TRIGGER best_pct={row.get('best_pct')} best_vol={row.get('best_vol_ratio')} best_time={row.get('best_time')}"
        lines.append(
            f"| {row['ts_code']} | {row['name']} | {row.get('trigger_time')} | {row.get('family')} | "
            f"{row.get('gate_level')} | {row.get('eod_pct')} | {row.get('trigger_to_eod_pct')} | {note} |"
        )
    lines.extend(["", "## Missing Data", ""])
    if not missing:
        lines.append("- none")
    else:
        for row in missing:
            lines.append(f"- {row}")
    HANDOFF_DIR.mkdir(parents=True, exist_ok=True)
    md_path = HANDOFF_DIR / "F4b_should_have_fired_20260615.md"
    json_path = HANDOFF_DIR / "F4b_should_have_fired_20260615.json"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "watchlist_count": len(watchlist),
        "actual_ths_pushes_today": actual_ths_pushes,
        "should_push_after_changes": len(should_push),
        "hit_count_eod_gt_5pct": hit_count,
        "false_positive_eod_lt_0": false_positive_count,
        "missing": missing,
        "rows": rows_sorted,
    }
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"md_path": str(md_path), "json_path": str(json_path), "should_push": len(should_push)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
