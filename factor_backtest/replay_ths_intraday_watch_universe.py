#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Replay guidance engine on historical THS intraday-watch universe."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import f4_breakout_calibration as cal
import guidance_engine_replay as replay

REPORT_DIR = BASE_DIR / "track" / "handoffs"
INTRADAY_WATCH_DIR = BASE_DIR / "factor_backtest" / "reports" / "intraday_watch"


@dataclass(frozen=True)
class WatchUniverseRow:
    trade_date: str
    ts_code: str
    name: str


def load_trade_day_rows(start_date: str, end_date: str) -> list[WatchUniverseRow]:
    rows: dict[tuple[str, str], WatchUniverseRow] = {}
    for path in sorted(INTRADAY_WATCH_DIR.glob("intraday_watch_*.jsonl")):
        name = path.name
        parts = name.replace(".jsonl", "").split("_")
        if len(parts) < 4:
            continue
        trade_date = parts[2]
        if trade_date < start_date or trade_date > end_date:
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                obj = json.loads(line)
                watch_item = obj.get("watch_item") if isinstance(obj.get("watch_item"), dict) else {}
                if str(watch_item.get("source_family") or "") != "ths_self_selected":
                    continue
                ts_code = cal.normalize_ts_code(watch_item.get("ts_code"))
                if not ts_code:
                    continue
                key = (trade_date, ts_code)
                if key in rows:
                    continue
                rows[key] = WatchUniverseRow(trade_date=trade_date, ts_code=ts_code, name=str(watch_item.get("name") or ts_code))
    return sorted(rows.values(), key=lambda item: (item.trade_date, item.ts_code))


def prepare_days(rows: list[WatchUniverseRow], trade_days: list[str]) -> tuple[list[replay.PreparedCandidateDay], list[dict[str, str]]]:
    fetch_bars = cal.build_kline_fetcher()
    fetch_pre_close = cal.build_pre_close_fetcher(trade_days[0], trade_days[-1])
    prepared: list[replay.PreparedCandidateDay] = []
    missing: list[dict[str, str]] = []
    for row in rows:
        try:
            day_bars = fetch_bars(row.ts_code, row.trade_date)
        except Exception as exc:
            missing.append({"trade_date": row.trade_date, "ts_code": row.ts_code, "reason": f"day_bars:{type(exc).__name__}"})
            continue
        if not day_bars:
            missing.append({"trade_date": row.trade_date, "ts_code": row.ts_code, "reason": "day_bars_missing"})
            continue
        history_bars: list[dict[str, float]] = []
        for prev_date in cal.previous_trade_days(trade_days, row.trade_date, 5):
            history_bars.extend(fetch_bars(row.ts_code, prev_date))
        next_day_bars: list[dict[str, float]] = []
        row_index = trade_days.index(row.trade_date)
        for next_day in trade_days[row_index + 1 : row_index + 3]:
            next_day_bars = fetch_bars(row.ts_code, next_day)
            if next_day_bars:
                break
        pre_close = fetch_pre_close(row.ts_code, row.trade_date)
        limit_pct = cal.stock_limit_pct(row.ts_code, row.name)
        limit_up = round(pre_close * (1.0 + limit_pct), 2) if (pre_close and limit_pct) else None
        prepared.append(
            replay.PreparedCandidateDay(
                candidate=cal.Candidate(
                    trade_date=row.trade_date,
                    ts_code=row.ts_code,
                    name=row.name,
                    source_family="ths_self_selected",
                    candidate_source="historical_intraday_watch",
                    trigger_price=0.0,
                    support_price=None,
                    stop_price=None,
                    target_price=None,
                ),
                item={"source_family": "ths_self_selected", "role": "market_watch"},
                trade_date=row.trade_date,
                day_bars=day_bars,
                history_bars=history_bars,
                next_day_bars=next_day_bars,
                pre_close=pre_close,
                limit_up=limit_up,
                kpl_truth=cal.load_kpl_truth(row.ts_code, row.trade_date),
                fundflow_truth=replay.load_fundflow_truth(row.ts_code, row.trade_date),
            )
        )
    return prepared, missing


def main() -> None:
    start_date = "20260519"
    end_date = "20260612"
    rows = load_trade_day_rows(start_date, end_date)
    trade_days = replay.resolve_trade_days(start_date, end_date, 30)
    prepared, missing = prepare_days(rows, trade_days)
    events = replay.replay_prepared_days(prepared)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": start_date, "end": end_date},
        "watch_universe_candidate_days": len(rows),
        "prepared_candidate_days": len(prepared),
        "missing": missing,
        "family_summary": replay.family_summary(events),
        "overlap": replay.overlap_stats(events),
        "events_total": len(events),
        "events": events,
    }
    lines = replay.markdown_report(trade_days, prepared, events, missing)
    lines.insert(0, "# THS intraday-watch universe replay")
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = REPORT_DIR / f"F4b_replay_ths_intraday_watch_{stamp}.md"
    json_path = REPORT_DIR / f"F4b_replay_ths_intraday_watch_{stamp}.json"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"md_path": str(md_path), "json_path": str(json_path), "events_total": len(events), "prepared_candidate_days": len(prepared)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
