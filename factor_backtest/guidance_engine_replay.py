#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Replay intraday guidance engine families over historical relay 5min data."""

from __future__ import annotations

import argparse
import json
import pickle
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import f4_breakout_calibration as cal
import yoga_intraday_guidance_engine as eng
from jaeger_core import get_tushare_pro
from yoga_relay_market_context import generated_ths_boundaries

TRACK_DIR = BASE_DIR / "track"
HANDOFF_DIR = TRACK_DIR / "handoffs"
SBVB_CACHE_DIR = TRACK_DIR / "sbvb_cache"


@dataclass(frozen=True)
class PreparedCandidateDay:
    candidate: cal.Candidate
    item: dict[str, Any]
    trade_date: str
    day_bars: list[dict[str, Any]]
    history_bars: list[dict[str, Any]]
    next_day_bars: list[dict[str, Any]]
    pre_close: float | None
    limit_up: float | None
    kpl_truth: dict[str, Any]
    fundflow_truth: dict[str, Any]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Replay guidance engine over historical relay 5min data.")
    parser.add_argument("--start", required=False, default="20260317")
    parser.add_argument("--end", required=False, default="20260612")
    parser.add_argument("--lookback-trading-days", required=False, type=int, default=60)
    parser.add_argument("--report-prefix", required=False, default="F4b_replay_report")
    return parser.parse_args()


def engine_rows(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "time": row["time"].strftime("%Y-%m-%d %H:%M:%S"),
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
        }
        for row in bars
    ]


def build_snapshot(
    day_bars: list[dict[str, Any]],
    index: int,
    pre_close: float | None,
    limit_up: float | None,
    now: datetime,
) -> dict[str, Any]:
    upto = day_bars[: index + 1]
    cum_vol = sum(float(row["volume"]) for row in upto)
    vwap = (sum(float(row["close"]) * float(row["volume"]) for row in upto) / cum_vol) if cum_vol > 0 else None
    return {
        "status": "ok",
        "ts": now.isoformat(),
        "price": float(upto[-1]["close"]),
        "pre_close": pre_close,
        "open": float(upto[0]["open"]),
        "high": max(float(row["high"]) for row in upto),
        "limit_up": limit_up,
        "amount": (vwap * cum_vol / 100.0) if vwap is not None else None,
        "volume": cum_vol if cum_vol > 0 else None,
    }


def resolve_trade_days(start_date: str, end_date: str, lookback_trading_days: int) -> list[str]:
    if start_date > end_date:
        raise ValueError(f"start_date must be <= end_date: {start_date} > {end_date}")
    pro = get_tushare_pro()
    calendar = pro.trade_cal(exchange="", start_date=start_date, end_date=end_date, fields="cal_date,is_open")
    if calendar is None or calendar.empty:
        raise RuntimeError(f"trade_cal returned empty result: start={start_date} end={end_date}")
    open_days = sorted(str(value) for value in calendar[calendar["is_open"] == 1]["cal_date"].tolist())
    if open_days:
        return open_days
    fallback_days = cal.read_trade_days(end_date, lookback_trading_days)
    return [day for day in fallback_days if start_date <= day <= end_date]


def kpl_payload(truth: dict[str, Any], now: datetime) -> dict[str, Any]:
    if truth.get("status") != "ok":
        return {"status": "missing"}
    return {
        "status": "ok",
        "ts": now.isoformat(),
        "net_money": truth.get("net_money"),
        "active_buy_ratio": truth.get("active_buy_ratio"),
    }


def load_fundflow_truth(ts_code: str, trade_date: str) -> dict[str, Any]:
    path = SBVB_CACHE_DIR / f"moneyflow_{trade_date}.pkl"
    if not path.exists():
        return {"status": "missing", "reason": "sbvb_cache_missing"}
    dataframe = pickle.loads(path.read_bytes())
    rows = dataframe.to_dict(orient="records") if hasattr(dataframe, "to_dict") else []
    target_code = cal.normalize_ts_code(ts_code)
    for row in rows:
        row_code = cal.normalize_ts_code(row.get("ts_code"))
        if row_code != target_code:
            continue
        main_net = cal.numeric(row.get("net_mf_amount"))
        return {
            "status": "ok",
            "source": path.name,
            "main_net": None if main_net is None else round(main_net, 4),
            "net_vol_pct": None,
            "estimated": False,
        }
    return {"status": "missing", "reason": "ts_code_not_found", "source": path.name}


def fundflow_payload(truth: dict[str, Any], now: datetime) -> dict[str, Any]:
    if truth.get("status") != "ok":
        return {"status": "missing"}
    return {
        "status": "ok",
        "ts": now.isoformat(),
        "main_net": truth.get("main_net"),
        "net_vol_pct": truth.get("net_vol_pct"),
        "estimated": bool(truth.get("estimated")),
    }


def build_item(source_family: str) -> dict[str, Any]:
    return {"source_family": source_family, "role": "market_watch"}


def outcome_labels(day_bars: list[dict[str, Any]], index: int, next_day_bars: list[dict[str, Any]]) -> dict[str, Any]:
    entry = float(day_bars[index]["close"])
    day_close = float(day_bars[-1]["close"])
    labels: dict[str, Any] = {
        "entry_price": entry,
        "ret_day_close_pct": round((day_close - entry) / entry * 100.0, 4),
        "eod_pct_from_preclose": round((day_close - float(day_bars[0]["open"])) / float(day_bars[0]["open"]) * 100.0, 4),
    }
    if next_day_bars:
        next_open = float(next_day_bars[0]["open"])
        next_close = float(next_day_bars[-1]["close"])
        labels["ret_next_open_pct"] = round((next_open - entry) / entry * 100.0, 4)
        labels["ret_next_close_pct"] = round((next_close - entry) / entry * 100.0, 4)
    else:
        labels["ret_next_open_pct"] = None
        labels["ret_next_close_pct"] = None
    return labels


def classify_event_family(record: dict[str, Any]) -> str:
    signal_family = str(record.get("signal_family") or "")
    why = str(record.get("why_not_stronger") or "")
    evidence = [str(item) for item in (record.get("evidence_sources") or [])]
    prior = int(record.get("prior") or 0)
    if signal_family == "F4_watch_breakout_confirm":
        if why == "kpl_missing_used_fundflow_fallback":
            return "F4 fundflow fallback"
        if why == "tape_only_no_money_corroboration":
            return "F4 tape-only fallback"
        if any(source.startswith("kpl_") for source in evidence):
            return "F4 main"
        return "F4 other"
    if signal_family == "F4b_intraday_strength":
        if why == "tape_only_no_money_corroboration":
            return "F4b tape-only"
        return "F4b money"
    if signal_family == "F6_kpl_phase_escalation":
        return "F6 prior2" if prior >= 2 else "F6 prior<2"
    return signal_family or "unknown"


def quantile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    sorted_values = sorted(values)
    index = int(round((len(sorted_values) - 1) * ratio))
    index = max(0, min(index, len(sorted_values) - 1))
    return round(sorted_values[index], 4)


def summarize_returns(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "p25": None, "p75": None}
    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), 4),
        "median": round(statistics.median(values), 4),
        "p25": quantile(values, 0.25),
        "p75": quantile(values, 0.75),
    }


def prepared_days_for_window(trade_days: list[str]) -> tuple[list[PreparedCandidateDay], list[dict[str, Any]]]:
    fetch_bars = cal.build_kline_fetcher()
    fetch_pre_close = cal.build_pre_close_fetcher(trade_days[0], trade_days[-1])
    prepared: list[PreparedCandidateDay] = []
    missing: list[dict[str, Any]] = []
    for day_index, trade_date in enumerate(trade_days):
        candidates, _ = cal.load_candidates_for_day(trade_date)
        if not candidates:
            continue
        next_days = trade_days[day_index + 1 : day_index + 3]
        for candidate in candidates:
            try:
                day_bars = fetch_bars(candidate.ts_code, trade_date)
            except Exception as exc:
                missing.append({"trade_date": trade_date, "ts_code": candidate.ts_code, "reason": f"day_bars:{type(exc).__name__}"})
                continue
            if not day_bars:
                missing.append({"trade_date": trade_date, "ts_code": candidate.ts_code, "reason": "day_bars_missing"})
                continue
            history_bars: list[dict[str, Any]] = []
            for prev_date in cal.previous_trade_days(trade_days, trade_date, 5):
                history_bars.extend(fetch_bars(candidate.ts_code, prev_date))
            next_day_bars: list[dict[str, Any]] = []
            for next_day in next_days:
                next_day_bars = fetch_bars(candidate.ts_code, next_day)
                if next_day_bars:
                    break
            pre_close = fetch_pre_close(candidate.ts_code, trade_date)
            limit_pct = cal.stock_limit_pct(candidate.ts_code, candidate.name)
            limit_up = round(pre_close * (1.0 + limit_pct), 2) if (pre_close and limit_pct) else None
            prepared.append(
                PreparedCandidateDay(
                    candidate=candidate,
                    item=build_item(candidate.source_family),
                    trade_date=trade_date,
                    day_bars=day_bars,
                    history_bars=history_bars,
                    next_day_bars=next_day_bars,
                    pre_close=pre_close,
                    limit_up=limit_up,
                    kpl_truth=cal.load_kpl_truth(candidate.ts_code, trade_date),
                    fundflow_truth=load_fundflow_truth(candidate.ts_code, trade_date),
                )
            )
    return prepared, missing


def detections_for_context(
    item: dict[str, Any],
    snapshot: dict[str, Any],
    kpl: dict[str, Any],
    fundflow: dict[str, Any],
    kline_rows: list[dict[str, Any]],
    boundaries: dict[str, Any],
    now: datetime,
    state: dict[str, Any],
) -> tuple[dict[str, Any] | None, ...]:
    return (
        eng.detect_watch_breakout(item, snapshot, kpl, fundflow, kline_rows, boundaries, now, state),
        eng.detect_watch_pullback(item, snapshot, kpl, kline_rows, boundaries, now),
        eng.detect_intraday_strength(item, snapshot, kpl, fundflow, kline_rows, now, state),
        eng.detect_kpl_escalation(item, snapshot, now, state),
    )


def simulate_prepared_day(prepared: PreparedCandidateDay) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    item = dict(prepared.item)
    prior = eng.prior_level(item)
    state: dict[str, Any] = {}
    seen_keys: set[tuple[str, str]] = set()
    for index in range(len(prepared.day_bars)):
        now = prepared.day_bars[index]["time"] + timedelta(minutes=5, seconds=60)
        kline_rows = engine_rows(prepared.history_bars + prepared.day_bars[: index + 1])
        snapshot = build_snapshot(prepared.day_bars, index, prepared.pre_close, prepared.limit_up, now)
        kpl = kpl_payload(prepared.kpl_truth, now)
        fundflow = fundflow_payload(prepared.fundflow_truth, now)
        fresh = eng.freshness_report(snapshot, kline_rows, kpl, now)
        zone = eng.session_zone(now)
        closed = eng.closed_5m_rows(kline_rows, now=now)
        alert_close = closed[-1].get("close") if closed else None
        try:
            boundaries = generated_ths_boundaries(
                "bullish",
                {"close": alert_close, "sub_event": "guidance_watch_breakout"},
                snapshot,
                kline_rows,
                kpl,
                now=now,
            )
        except Exception as exc:
            boundaries = {"allow": False, "reason": f"boundary_failed:{type(exc).__name__}"}
        for detection in detections_for_context(item, snapshot, kpl, fundflow, kline_rows, boundaries, now, state):
            if not detection:
                continue
            action = str(detection.get("guidance_action") or "")
            signal_family = str(detection.get("signal_family") or "")
            dedupe_key = (signal_family, action)
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            zones = eng.forbidden_zones(detection, fresh, zone, prior, item)
            level, why = eng.assign_gate_level(detection, prior, fresh, zones)
            zones_p2 = eng.forbidden_zones(detection, fresh, zone, 2, item)
            level_p2, _ = eng.assign_gate_level(detection, 2, fresh, zones_p2)
            record: dict[str, Any] = {
                "trade_date": prepared.trade_date,
                "ts_code": prepared.candidate.ts_code,
                "name": prepared.candidate.name,
                "source_family": prepared.candidate.source_family,
                "signal_family": signal_family,
                "guidance_action": action,
                "direction": detection.get("direction"),
                "time": now.strftime("%H:%M:%S"),
                "gate_level": level,
                "why_not_stronger": why,
                "gate_level_if_prior2": level_p2,
                "prior": prior,
                "evidence_sources": list(detection.get("evidence_sources") or []),
                "boundary_reason": boundaries.get("reason"),
                "boundary_allow": boundaries.get("allow"),
                "kpl_status": kpl.get("status"),
                "fundflow_status": fundflow.get("status"),
            }
            record.update(outcome_labels(prepared.day_bars, index, prepared.next_day_bars))
            record["event_family"] = classify_event_family(record)
            events.append(record)
    return events


def replay_prepared_days(prepared_days: list[PreparedCandidateDay]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for prepared in prepared_days:
        events.extend(simulate_prepared_day(prepared))
    return events


def family_summary(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    families = sorted({str(event.get("event_family") or "") for event in events})
    rows: list[dict[str, Any]] = []
    for family in families:
        members = [event for event in events if str(event.get("event_family") or "") == family]
        gate_distribution: dict[str, int] = {}
        for event in members:
            gate = str(event.get("gate_level") or "")
            gate_distribution[gate] = gate_distribution.get(gate, 0) + 1
        next_open_returns = [float(event["ret_next_open_pct"]) for event in members if event.get("ret_next_open_pct") is not None]
        rows.append(
            {
                "family": family,
                "trigger_count": len(members),
                "unique_codes": len({str(event.get("ts_code") or "") for event in members}),
                "gate_distribution": gate_distribution,
                "ret_next_open": summarize_returns(next_open_returns),
            }
        )
    return rows


def overlap_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    f4_pairs = {(str(event.get("trade_date")), str(event.get("ts_code"))) for event in events if str(event.get("event_family")) in {"F4 main", "F4 fundflow fallback", "F4 tape-only fallback"}}
    f4b_pairs = {(str(event.get("trade_date")), str(event.get("ts_code"))) for event in events if str(event.get("event_family")) in {"F4b money", "F4b tape-only"}}
    overlap = f4_pairs & f4b_pairs
    return {
        "f4_pairs": len(f4_pairs),
        "f4b_pairs": len(f4b_pairs),
        "overlap_pairs": len(overlap),
        "overlap_rate_vs_f4b": round(len(overlap) / len(f4b_pairs), 4) if f4b_pairs else None,
    }


def f4b_edge_conclusion(events: list[dict[str, Any]]) -> str:
    money = [float(event["ret_next_open_pct"]) for event in events if str(event.get("event_family")) == "F4b money" and event.get("ret_next_open_pct") is not None]
    tape = [float(event["ret_next_open_pct"]) for event in events if str(event.get("event_family")) == "F4b tape-only" and event.get("ret_next_open_pct") is not None]
    money_mean = round(sum(money) / len(money), 4) if money else None
    tape_mean = round(sum(tape) / len(tape), 4) if tape else None
    if money_mean is not None and money_mean > 0 and tape_mean is not None and tape_mean > 0:
        return f"F4b money/tape-only both show positive next-open edge: money={money_mean}%, tape-only={tape_mean}%."
    if money_mean is not None and money_mean > 0 and (tape_mean is None or tape_mean <= -1.0):
        return f"F4b money shows positive edge ({money_mean}%), but tape-only is weak ({tape_mean}%). Suggest disabling or tightening tape-only."
    if money_mean is not None and money_mean > 0:
        return f"F4b money shows positive edge ({money_mean}%), tape-only is inconclusive ({tape_mean})."
    return f"F4b does not show a clear positive edge on next-open returns: money={money_mean}%, tape-only={tape_mean}%."


def markdown_report(
    trade_days: list[str],
    prepared_days: list[PreparedCandidateDay],
    events: list[dict[str, Any]],
    missing: list[dict[str, Any]],
) -> list[str]:
    summary_rows = family_summary(events)
    overlap = overlap_stats(events)
    lines = [
        f"# F4b Replay Report {trade_days[0]}-{trade_days[-1]}",
        "",
        f"- generated_at: `{datetime.now().isoformat(timespec='seconds')}`",
        f"- trade_days: `{len(trade_days)}`",
        f"- prepared_candidate_days: `{len(prepared_days)}`",
        f"- total_events: `{len(events)}`",
        f"- missing_records: `{len(missing)}`",
        "",
        "## Family Summary",
        "",
        "| family | triggers | unique_codes | gates | next_open_mean | next_open_median | p25 | p75 |",
        "|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    for row in summary_rows:
        next_open = row["ret_next_open"]
        lines.append(
            f"| {row['family']} | {row['trigger_count']} | {row['unique_codes']} | "
            f"`{json.dumps(row['gate_distribution'], ensure_ascii=False)}` | "
            f"{next_open['mean']} | {next_open['median']} | {next_open['p25']} | {next_open['p75']} |"
        )
    lines.extend(
        [
            "",
            "## F4 vs F4b Overlap",
            "",
            f"- F4 same-code same-day pairs: {overlap['f4_pairs']}",
            f"- F4b same-code same-day pairs: {overlap['f4b_pairs']}",
            f"- overlap pairs: {overlap['overlap_pairs']}",
            f"- overlap rate vs F4b: {overlap['overlap_rate_vs_f4b']}",
            "",
            "## Conclusion",
            "",
            f"- {f4b_edge_conclusion(events)}",
            "",
            "## Missing Data",
            "",
        ]
    )
    if not missing:
        lines.append("- none")
    else:
        for row in missing[:200]:
            lines.append(f"- {row}")
    return lines


def write_report(report_prefix: str, lines: list[str], payload: dict[str, Any]) -> tuple[Path, Path]:
    HANDOFF_DIR.mkdir(parents=True, exist_ok=True)
    runtime = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = HANDOFF_DIR / f"{report_prefix}_{runtime}.md"
    json_path = HANDOFF_DIR / f"{report_prefix}_{runtime}.json"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return md_path, json_path


def main() -> None:
    args = parse_args()
    trade_days = resolve_trade_days(str(args.start), str(args.end), int(args.lookback_trading_days))
    if not trade_days:
        raise RuntimeError(f"no trade days resolved: start={args.start} end={args.end}")
    prepared_days, missing = prepared_days_for_window(trade_days)
    events = replay_prepared_days(prepared_days)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": trade_days[0], "end": trade_days[-1], "trade_days": len(trade_days)},
        "prepared_candidate_days": len(prepared_days),
        "events_total": len(events),
        "family_summary": family_summary(events),
        "overlap": overlap_stats(events),
        "missing": missing,
        "events": events,
    }
    lines = markdown_report(trade_days, prepared_days, events, missing)
    md_path, json_path = write_report(str(args.report_prefix), lines, payload)
    print(json.dumps({"md_path": str(md_path), "json_path": str(json_path), "events": len(events)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
