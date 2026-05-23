#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only intraday urgent event sentinel.

This sidecar fills the gap between fixed checkpoint reports. It only reads
existing watch contexts and pushes urgent observation messages. It does not
write BUY/SELL/AUTO_PASS, route to stock_pipeline, or call LLMs.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

BASE_PATH = Path(__file__).resolve().parent
TRACK_DIR = BASE_PATH / "track"
URGENT_DIR = TRACK_DIR / "intraday_urgent"
LOG_PATH = BASE_PATH / "logs" / "intraday_urgent_sentinel.jsonl"
PUSH_STATE_PATH = URGENT_DIR / "urgent_push_state.json"
HEARTBEAT_PATH = URGENT_DIR / "heartbeat.jsonl"

if str(BASE_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_PATH))
if str(BASE_PATH / "factor_backtest") not in sys.path:
    sys.path.insert(0, str(BASE_PATH / "factor_backtest"))

from jaeger_core import load_positions, push_wechat
from intraday_watch import (
    fetch_minute_bars,
    fetch_redball_summary,
    load_catalyst_shadow_watch_items,
    load_opening_scenario_context,
    latest_opening_scenario_report,
    normalize_date,
    normalize_ts_code,
)


SCHEMA_VERSION = 1
VOL_BURST_RATIO = 2.5
MAX_PUSH_PER_RUN = 3
MAX_RISK_PUSH_PER_RUN = 2
MAX_BREAKOUT_PUSH_PER_RUN = 2
STOP_COOLDOWN_MINUTES = 30
BREAKOUT_COOLDOWN_MINUTES = 10
FAILURE_ALERT_THRESHOLD = 3
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only intraday urgent sentinel.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--date", default="today")
    parser.add_argument("--cutoff-time", default="", help="HH:MM for replay/dry-run; default now - 60s.")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def cutoff_timestamp(trade_date: str, cutoff_time: str) -> pd.Timestamp:
    if cutoff_time:
        return pd.Timestamp(f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} {cutoff_time}:00")
    safe_now = datetime.now() - timedelta(seconds=60)
    return pd.Timestamp(safe_now.replace(microsecond=0))


def load_hold_candidates() -> list[dict[str, Any]]:
    data = load_positions()
    rows: list[dict[str, Any]] = []
    for row in data.get("positions", []):
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        stop_loss = numeric(row.get("stop_loss"))
        if not ts_code or stop_loss is None or stop_loss <= 0:
            continue
        rows.append({
            "ts_code": ts_code,
            "name": str(row.get("name") or ""),
            "role": "hold",
            "source_family": "positions",
            "stop_loss": stop_loss,
            "entry_zone_low": None,
            "entry_zone_high": None,
            "target": numeric(row.get("target")),
            "gemini": {},
            "note": "positions.json",
        })
    return rows


def load_gemini_candidates(trade_date: str) -> list[dict[str, Any]]:
    report = latest_opening_scenario_report(trade_date)
    context = load_opening_scenario_context(trade_date)
    rows = report.get("rows")
    if not isinstance(rows, list):
        return []
    candidates: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        trigger = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
        stop_loss = numeric(trigger.get("stop_loss"))
        support_low = numeric(trigger.get("support_low"))
        abort_price = numeric(trigger.get("abort_price"))
        if not ts_code:
            continue
        candidates.append({
            "ts_code": ts_code,
            "name": str(row.get("name") or ""),
            "role": "gemini",
            "source_family": "gemini_scenario",
            "stop_loss": stop_loss,
            "support_low": support_low,
            "abort_price": abort_price,
            "entry_zone_low": None,
            "entry_zone_high": None,
            "target": None,
            "gemini": context.get(ts_code, {}),
            "note": f"opening_scenario:{report.get('phase', '-')}",
        })
    return candidates


def merge_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    priority = {"hold": 3, "gemini": 2, "watch": 1}
    for row in rows:
        ts_code = str(row.get("ts_code") or "")
        if not ts_code:
            continue
        existing = merged.get(ts_code)
        if existing is None or priority.get(str(row.get("role")), 0) > priority.get(str(existing.get("role")), 0):
            merged[ts_code] = dict(row)
            continue
        for key in ("stop_loss", "support_low", "abort_price", "entry_zone_low", "entry_zone_high", "target"):
            if existing.get(key) is None and row.get(key) is not None:
                existing[key] = row[key]
        if not existing.get("gemini") and row.get("gemini"):
            existing["gemini"] = row["gemini"]
    return list(merged.values())


def load_candidates(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rows.extend(load_hold_candidates())
    rows.extend(load_gemini_candidates(trade_date))
    rows.extend(load_catalyst_shadow_watch_items(trade_date))
    return merge_candidates(rows)


def select_closed_bars(bars: pd.DataFrame, cutoff: pd.Timestamp) -> pd.DataFrame:
    if bars.empty:
        return bars
    selected = bars[bars["time"] <= cutoff].copy()
    return selected.sort_values("time").reset_index(drop=True)


def vwap_for_bars(bars: pd.DataFrame) -> float | None:
    total_vol = float(bars["vol"].sum()) if "vol" in bars else 0.0
    total_amount = float(bars["amount"].sum()) if "amount" in bars else 0.0
    if total_vol <= 0 or total_amount <= 0:
        return None
    return total_amount / total_vol


def pct_text(value: Any) -> str:
    number = numeric(value)
    return "n/a" if number is None else f"{number:+.2f}%"


def redball_label(summary: dict[str, Any]) -> str:
    if not summary.get("ready"):
        return f"未就绪/{summary.get('status', 'missing')}"
    return f"{summary.get('health_band')}/{summary.get('trend_direction')} 分{summary.get('health_score')}"


def gemini_line(context: dict[str, Any]) -> str:
    if not context:
        return "—"
    return f"{context.get('scenario_label') or context.get('scenario')} / 下一段 {context.get('most_likely_path') or '-'} / {context.get('phase') or '-'}"


def make_event(
    candidate: dict[str, Any],
    event_type: str,
    severity: str,
    latest: pd.Series,
    previous: pd.Series | None,
    ref_price: float | None,
    vwap: float | None,
    redball: dict[str, Any],
    detail: str,
) -> dict[str, Any]:
    previous_close = None if previous is None else numeric(previous.get("close"))
    close = numeric(latest.get("close")) or 0.0
    first_open = numeric(latest.get("open")) or close
    pct_chg_intra = None
    if previous_close is not None and previous_close > 0:
        pct_chg_intra = (close - previous_close) / previous_close * 100.0
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "ts_code": candidate["ts_code"],
        "name": candidate.get("name", ""),
        "role": candidate.get("role", "watch"),
        "source_family": candidate.get("source_family", ""),
        "fire_time": str(latest.get("time")),
        "event_type": event_type,
        "severity": severity,
        "detail": detail,
        "ref_price": ref_price,
        "close_at_fire": close,
        "pct_from_open": None if first_open <= 0 else round((close - first_open) / first_open * 100.0, 2),
        "pct_chg_intra": None if pct_chg_intra is None else round(pct_chg_intra, 2),
        "vwap_at_fire": None if vwap is None else round(vwap, 4),
        "redball_band": redball.get("health_band"),
        "redball_score": redball.get("health_score"),
        "redball_trend": redball.get("trend_direction"),
        "gemini": candidate.get("gemini") or {},
        "entry_zone": [candidate.get("entry_zone_low"), candidate.get("entry_zone_high")],
        "stop_loss": candidate.get("stop_loss"),
        "support_low": candidate.get("support_low"),
        "abort_price": candidate.get("abort_price"),
        "target": candidate.get("target"),
        "pushed": False,
        "cooldown_state": "new",
        "push_key": "",
    }


def detect_events(candidate: dict[str, Any], bars: pd.DataFrame, cutoff: pd.Timestamp, redball: dict[str, Any]) -> list[dict[str, Any]]:
    selected = select_closed_bars(bars, cutoff)
    if len(selected) < 2:
        return []
    latest = selected.iloc[-1]
    previous = selected.iloc[-2]
    close = numeric(latest.get("close"))
    prev_close = numeric(previous.get("close"))
    if close is None or prev_close is None:
        return []
    vwap = vwap_for_bars(selected)
    events: list[dict[str, Any]] = []
    role = str(candidate.get("role") or "watch")
    source = str(candidate.get("source_family") or "")
    stop_loss = numeric(candidate.get("stop_loss"))
    abort_price = numeric(candidate.get("abort_price"))
    support_low = numeric(candidate.get("support_low"))
    entry_low = numeric(candidate.get("entry_zone_low"))
    entry_high = numeric(candidate.get("entry_zone_high"))

    if stop_loss is not None and close <= stop_loss and role in {"hold", "gemini", "watch"}:
        events.append(make_event(candidate, "break_stop_loss", "risk", latest, previous, stop_loss, vwap, redball, "跌破止损/失效位"))
    if abort_price is not None and close <= abort_price and source == "gemini_scenario":
        events.append(make_event(candidate, "break_gemini_abort", "risk", latest, previous, abort_price, vwap, redball, "跌破 Gemini 剧本防守位"))
    if support_low is not None and len(selected) >= 2 and source == "gemini_scenario":
        prev2_close = numeric(selected.iloc[-2].get("close"))
        if prev2_close is not None and close < support_low and prev2_close < support_low:
            events.append(make_event(candidate, "break_support_two_bars", "risk", latest, previous, support_low, vwap, redball, "连续两根收在支撑下方"))

    vol_ma = float(selected["vol"].tail(8).iloc[:-1].mean()) if len(selected) >= 8 else 0.0
    last_vol = numeric(latest.get("vol")) or 0.0
    pct_chg = (close - prev_close) / prev_close * 100.0 if prev_close > 0 else 0.0
    vol_burst = vol_ma > 0 and last_vol / vol_ma >= VOL_BURST_RATIO
    if entry_high is not None and close > entry_high and vol_burst and pct_chg > 0 and role == "watch":
        events.append(make_event(candidate, "breakout_entry_zone_high", "breakout", latest, previous, entry_high, vwap, redball, "放量突破观察区间上沿"))
    if entry_low is not None and close < entry_low and vol_burst and pct_chg < 0 and role == "watch":
        events.append(make_event(candidate, "break_entry_zone_low", "breakout", latest, previous, entry_low, vwap, redball, "放量跌破观察区间下沿"))
    return events


def event_cooldown_minutes(event_type: str) -> int:
    if event_type in {"break_stop_loss", "break_gemini_abort", "break_support_two_bars"}:
        return STOP_COOLDOWN_MINUTES
    return BREAKOUT_COOLDOWN_MINUTES


def load_push_state() -> dict[str, str]:
    data = read_json(PUSH_STATE_PATH, {})
    return data if isinstance(data, dict) else {}


def save_push_state(state: dict[str, str]) -> None:
    write_json(PUSH_STATE_PATH, state)


def apply_cooldown(events: list[dict[str, Any]], state: dict[str, str]) -> list[dict[str, Any]]:
    ready: list[dict[str, Any]] = []
    now = datetime.now()
    for event in events:
        key = f"{event['ts_code']}|{event['event_type']}"
        event["push_key"] = key
        last_text = state.get(key)
        if last_text:
            try:
                last_dt = datetime.fromisoformat(last_text)
            except ValueError:
                last_dt = None
            if last_dt is not None and (now - last_dt).total_seconds() < event_cooldown_minutes(str(event["event_type"])) * 60:
                event["cooldown_state"] = "cooldown_skip"
                continue
        ready.append(event)
    return ready


def select_push_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    severity_rank = {"risk": 3, "breakout": 2}
    type_rank = {
        "break_stop_loss": 5,
        "break_gemini_abort": 5,
        "break_support_two_bars": 4,
        "breakout_entry_zone_high": 2,
        "break_entry_zone_low": 2,
    }
    by_code: dict[str, dict[str, Any]] = {}
    for event in events:
        current = by_code.get(event["ts_code"])
        if current is None:
            by_code[event["ts_code"]] = event
            continue
        if (severity_rank.get(str(event["severity"]), 0), type_rank.get(str(event["event_type"]), 0)) > (
            severity_rank.get(str(current["severity"]), 0),
            type_rank.get(str(current["event_type"]), 0),
        ):
            by_code[event["ts_code"]] = event
    selected: list[dict[str, Any]] = []
    risk_count = 0
    breakout_count = 0
    for event in sorted(by_code.values(), key=lambda row: (severity_rank.get(str(row["severity"]), 0), type_rank.get(str(row["event_type"]), 0)), reverse=True):
        if len(selected) >= MAX_PUSH_PER_RUN:
            break
        if event["severity"] == "risk":
            if risk_count >= MAX_RISK_PUSH_PER_RUN:
                continue
            risk_count += 1
        elif event["severity"] == "breakout":
            if breakout_count >= MAX_BREAKOUT_PUSH_PER_RUN:
                continue
            breakout_count += 1
        selected.append(event)
    return selected


def event_title(event: dict[str, Any]) -> str:
    label = {
        "break_stop_loss": "破位",
        "break_gemini_abort": "失守剧本",
        "break_support_two_bars": "失守支撑",
        "breakout_entry_zone_high": "催化突破",
        "break_entry_zone_low": "催化失效",
    }.get(str(event["event_type"]), "紧急")
    return f"[URGENT·{label}] {event.get('name') or event['ts_code']} {event['close_at_fire']:.2f}"


def event_content(event: dict[str, Any]) -> str:
    gemini = event.get("gemini") if isinstance(event.get("gemini"), dict) else {}
    return "\n".join([
        f"## {event.get('name') or ''} ({event['ts_code']})",
        f"- 时间: {event['fire_time']}",
        f"- 紧急事件: {event['detail']}",
        f"- 当前价: {event['close_at_fire']:.2f} (开盘后 {pct_text(event.get('pct_from_open'))}; 较上一根 {pct_text(event.get('pct_chg_intra'))})",
        f"- 关键位: 止损 {event.get('stop_loss') or '—'} | 防守 {event.get('support_low') or event.get('abort_price') or '—'} | 区间 {event.get('entry_zone') or '—'} | VWAP {event.get('vwap_at_fire') or '—'}",
        f"- 池子: {event.get('role')} <- {event.get('source_family')}",
        f"- Gemini剧本: {gemini_line(gemini)}",
        f"- S7 shadow: {'有' if event.get('source_family') == 's7_catalyst_shadow' else '—'}",
        f"- 红球: {event.get('redball_band') or '—'}/{event.get('redball_trend') or '—'} (健康分 {event.get('redball_score') or '—'})",
        "- 建议: 紧急观察；等下一个 checkpoint 复核",
        "- 边界: 只读观察，不自动交易；不进入自动买卖或自动通过链路",
    ])


def validate_no_forbidden(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for value in FORBIDDEN_OUTPUT_VALUES:
        if value in text:
            raise ValueError(f"forbidden output value detected: {value}")


def push_events(events: list[dict[str, Any]], state: dict[str, str]) -> int:
    pushed = 0
    for event in events:
        title = event_title(event)
        content = event_content(event)
        validate_no_forbidden({"title": title, "content": content})
        ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
        if ok:
            event["pushed"] = True
            state[str(event["push_key"])] = datetime.now().isoformat(timespec="seconds")
            pushed += 1
    return pushed


def recent_heartbeat_failures() -> int:
    if not HEARTBEAT_PATH.exists():
        return 0
    rows = []
    for line in HEARTBEAT_PATH.read_text(encoding="utf-8").splitlines()[-FAILURE_ALERT_THRESHOLD:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return sum(1 for row in rows if not row.get("ok"))


def push_failure_if_needed(heartbeat: dict[str, Any], state: dict[str, str]) -> bool:
    if heartbeat.get("ok"):
        return False
    if recent_heartbeat_failures() < FAILURE_ALERT_THRESHOLD:
        return False
    key = f"{heartbeat['date']}|urgent_sentinel_failure"
    if key in state:
        return False
    title = "[URGENT·哨兵失联] 紧急事件哨兵连续失败"
    content = (
        f"## 紧急事件哨兵连续失败\n\n"
        f"- 日期: {heartbeat['date']}\n"
        f"- 连续失败阈值: {FAILURE_ALERT_THRESHOLD}\n"
        f"- 本轮错误: {heartbeat.get('errors')}\n"
        f"- 边界: 只读观察，不自动交易\n"
    )
    ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
    if ok:
        state[key] = datetime.now().isoformat(timespec="seconds")
    return bool(ok)


def run_once(args: argparse.Namespace) -> dict[str, Any]:
    trade_date = normalize_date(str(args.date))
    cutoff = cutoff_timestamp(trade_date, str(args.cutoff_time or ""))
    state = load_push_state()
    heartbeat: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "date": trade_date,
        "cutoff": cutoff.isoformat(),
        "ok": True,
        "candidate_count": 0,
        "scanned_count": 0,
        "event_count": 0,
        "push_candidate_count": 0,
        "pushed_count": 0,
        "errors": [],
    }
    all_events: list[dict[str, Any]] = []
    try:
        candidates = load_candidates(trade_date)
        heartbeat["candidate_count"] = len(candidates)
        for candidate in candidates:
            try:
                bars = fetch_minute_bars(str(candidate["ts_code"]), trade_date)
                selected = select_closed_bars(bars, cutoff)
                if selected.empty:
                    continue
                heartbeat["scanned_count"] += 1
                alert_time = pd.Timestamp(selected.iloc[-1]["time"])
                redball = fetch_redball_summary(str(candidate["ts_code"]), trade_date, alert_time, trade_date == datetime.now().strftime("%Y%m%d"))
                all_events.extend(detect_events(candidate, selected, cutoff, redball))
            except Exception as exc:
                heartbeat["errors"].append({
                    "ts_code": candidate.get("ts_code"),
                    "type": type(exc).__name__,
                    "message": str(exc),
                })
        heartbeat["event_count"] = len(all_events)
        if heartbeat["candidate_count"] > 0 and heartbeat["scanned_count"] == 0:
            heartbeat["ok"] = False
            heartbeat["errors"].append({
                "type": "NoUsableMinuteBars",
                "message": "candidate pool was non-empty but no stock had usable closed minute bars",
            })
        ready_events = apply_cooldown(all_events, state)
        push_events_selected = select_push_events(ready_events)
        heartbeat["push_candidate_count"] = len(push_events_selected)
        if bool(args.push):
            heartbeat["pushed_count"] = push_events(push_events_selected, state)
        for event in push_events_selected:
            event["selected_for_push"] = True
    except Exception as exc:
        heartbeat["ok"] = False
        heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc)})

    if bool(args.write):
        run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = URGENT_DIR / f"urgent_{trade_date}_{run_stamp}.jsonl"
        for event in all_events:
            append_jsonl(output_path, event)
        append_jsonl(HEARTBEAT_PATH, heartbeat)
        append_jsonl(LOG_PATH, heartbeat)
        heartbeat["output_path"] = str(output_path)
    if bool(args.push):
        push_failure_if_needed(heartbeat, state)
        save_push_state(state)
    return heartbeat


def main() -> None:
    args = parse_args()
    heartbeat = run_once(args)
    print(json.dumps(heartbeat, ensure_ascii=False, indent=2, default=str))
    if not heartbeat.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
