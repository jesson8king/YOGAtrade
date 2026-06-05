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
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

BASE_PATH = Path(__file__).resolve().parent
TRACK_DIR = BASE_PATH / "track"
URGENT_DIR = TRACK_DIR / "intraday_urgent"
ASSIST_DIR = TRACK_DIR / "assist"
LOG_PATH = BASE_PATH / "logs" / "intraday_urgent_sentinel.jsonl"
PUSH_STATE_PATH = URGENT_DIR / "urgent_push_state.json"
HEARTBEAT_PATH = URGENT_DIR / "heartbeat.jsonl"

if str(BASE_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_PATH))
if str(BASE_PATH / "factor_backtest") not in sys.path:
    sys.path.insert(0, str(BASE_PATH / "factor_backtest"))

from jaeger_core import get_tushare_pro, is_trading_day, load_positions, push_wechat
from yoga_assist_freshness_gate import FreshnessDecision
from yoga_assist_signal_bus import accepted_signal_ids, build_signal_id, route_signals
from yoga_catalyst_shadow_action import bool_env as catalyst_bool_env
from yoga_catalyst_shadow_action import contains_soft_forbidden, decide as decide_catalyst_shadow_action
from yoga_decision_push_gate import urgent_decision_verdict
from yoga_relay_market_context import (
    fetch_kpl_snapshot_batch,
    fetch_relay_kline,
    fetch_relay_snapshot_batch,
    generated_ths_boundaries,
)
from intraday_watch import (
    fetch_redball_summary,
    load_opening_scenario_context,
    latest_opening_scenario_report,
    normalize_date,
    normalize_ts_code,
)
from yoga_watch_universe import load_manual_position_universe, load_market_watch_universe
import yoga_alert_state as alert_state


SCHEMA_VERSION = 1
VOL_BURST_RATIO = 2.5
MAX_PUSH_PER_RUN = 5
MAX_RISK_PUSH_PER_RUN = 2
MAX_BREAKOUT_PUSH_PER_RUN = 2
MAX_STRENGTH_PUSH_PER_RUN = 5
STOP_COOLDOWN_MINUTES = 30
BREAKOUT_COOLDOWN_MINUTES = 10
REALIZATION_COOLDOWN_MINUTES = 60
ACCELERATION_COOLDOWN_MINUTES = 45
STRENGTH_EVENT_TYPES = (
    "gemini_realization_confirmed",
    "gemini_acceleration_watch",
    "script_limit_up",
    "script_limit_up_near",
    "script_limit_up_broken",
)
FAILURE_ALERT_THRESHOLD = 3
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")
CATALYST_TRANSLATOR_ENV = "CATALYST_SHADOW_ACTION_TRANSLATOR_ENABLED"
TRANSLATOR_AUDIT_LOG = BASE_PATH / "logs" / "catalyst_shadow_action_translator.jsonl"


def unmapped_alert_state_audit_path(trade_date: str) -> Path:
    suffix = str(trade_date or "unknown")
    return URGENT_DIR / f"unmapped_alert_state_events_{suffix}.jsonl"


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


def load_hold_candidates(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in load_manual_position_universe(BASE_PATH, trade_date):
        rows.append({
            "ts_code": str(item.get("ts_code") or ""),
            "name": str(item.get("name") or ""),
            "role": "hold",
            "source_family": "manual_position_snapshot",
            "stop_loss": item.get("stop_loss"),
            "support_low": item.get("support_low"),
            "abort_price": item.get("abort_price"),
            "entry_zone_low": item.get("entry_zone_low"),
            "entry_zone_high": item.get("entry_zone_high"),
            "target": item.get("target"),
            "gemini": item.get("gemini") if isinstance(item.get("gemini"), dict) else {},
            "note": str(item.get("note") or ""),
        })
    data = load_positions()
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


def load_market_watch_candidates(trade_date: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for item in load_market_watch_universe(BASE_PATH, trade_date):
        if bool(item.get("post_close_evaluation_only")):
            continue
        ts_code = normalize_ts_code(item.get("ts_code") or item.get("code"))
        if not ts_code:
            continue
        source_family = str(item.get("source_family") or "")
        candidates.append({
            "ts_code": ts_code,
            "name": str(item.get("name") or ""),
            "role": "watch",
            "source_family": source_family,
            "stop_loss": item.get("stop_loss"),
            "support_low": item.get("support_low"),
            "abort_price": item.get("abort_price"),
            "entry_zone_low": item.get("entry_zone_low"),
            "entry_zone_high": item.get("entry_zone_high"),
            "target": item.get("target"),
            "gemini": {},
            "note": str(item.get("note") or ""),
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
        row_gemini = row.get("gemini") if isinstance(row.get("gemini"), dict) else {}
        existing_gemini = existing.get("gemini") if isinstance(existing.get("gemini"), dict) else {}
        if row_gemini:
            merged_gemini = dict(existing_gemini)
            merged_gemini.update({key: value for key, value in row_gemini.items() if value not in (None, "", [], {})})
            existing["gemini"] = merged_gemini
    return list(merged.values())


def load_candidates(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rows.extend(load_hold_candidates(trade_date))
    rows.extend(load_gemini_candidates(trade_date))
    rows.extend(load_market_watch_candidates(trade_date))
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
    semantic = context.get("semantic_action") or context.get("trade_mode") or "-"
    return f"{context.get('scenario_label') or context.get('scenario')} / 下一段 {context.get('most_likely_path') or '-'} / {context.get('phase') or '-'} / 语义 {semantic}"


def gemini_context_path(context: dict[str, Any]) -> str:
    return str(context.get("most_likely_path") or "").upper()


def gemini_context_resistance_high(context: dict[str, Any]) -> float | None:
    return numeric(context.get("resistance_high") or context.get("trigger_spec", {}).get("resistance_high") if isinstance(context.get("trigger_spec"), dict) else context.get("resistance_high"))


def gemini_semantics_blocks_strength(context: dict[str, Any]) -> bool:
    semantic_action = str(context.get("semantic_action") or "").upper()
    position_state = context.get("position_state") if isinstance(context.get("position_state"), dict) else {}
    return semantic_action in {"WATCH_FLAT", "REDUCE_EXIT"} or bool(position_state.get("is_flat"))


def gemini_context_is_flat(context: dict[str, Any]) -> bool:
    semantic_action = str(context.get("semantic_action") or "").upper()
    position_state = context.get("position_state") if isinstance(context.get("position_state"), dict) else {}
    shares = numeric(position_state.get("shares"))
    if shares is not None and shares > 0:
        return False
    return semantic_action == "WATCH_FLAT" or bool(position_state.get("is_flat"))


def qualifies_gemini_observe_surge(
    candidate: dict[str, Any],
    latest: pd.Series,
    previous: pd.Series | None,
    vwap: float | None,
    redball: dict[str, Any],
    vol_burst_ratio: float | None,
) -> tuple[bool, float | None, str]:
    if str(candidate.get("source_family") or "") != "gemini_scenario":
        return False, None, ""
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    if not gemini_semantics_blocks_strength(gemini):
        return False, None, ""
    close = numeric(latest.get("close"))
    open_price = numeric(latest.get("open"))
    if close is None or open_price is None or open_price <= 0:
        return False, None, ""
    pct_from_open = (close - open_price) / open_price * 100.0
    pct_chg_intra = 0.0
    if previous is not None:
        previous_close = numeric(previous.get("close"))
        if previous_close is not None and previous_close > 0:
            pct_chg_intra = (close - previous_close) / previous_close * 100.0
    redball_ok = redball_supports_strength(redball) or str(redball.get("trend_direction") or "") == "inflow"
    volume_ok = vol_burst_ratio is not None and vol_burst_ratio >= 1.8
    price_ok = pct_from_open >= 3.0 or pct_chg_intra >= 1.0 or (vwap is not None and close > vwap and pct_from_open >= 1.5)
    if not (price_ok and (volume_ok or redball_ok)):
        return False, None, ""
    return True, close, "Gemini空仓/退出票异常拉升观察"


def redball_supports_strength(redball: dict[str, Any]) -> bool:
    return str(redball.get("health_band") or "") == "strong" or float(redball.get("health_score") or 0.0) >= 70.0


PRE_CLOSE_CACHE: dict[tuple[str, str], float | None] = {}


def stock_limit_pct(ts_code: str, name: str) -> float | None:
    clean_name = str(name or "").strip().upper()
    if clean_name.startswith(("N", "C")):
        return None
    if clean_name.startswith(("*ST", "ST")):
        return 0.05
    code = normalize_ts_code(ts_code)
    digits = code.split(".")[0]
    suffix = code.split(".")[-1] if "." in code else ""
    if suffix == "BJ":
        return 0.30
    if digits.startswith(("300", "301", "688", "689")):
        return 0.20
    if suffix in {"SH", "SZ"}:
        return 0.10
    return None


def fetch_pre_close(ts_code: str, trade_date: str) -> float | None:
    key = (normalize_ts_code(ts_code), trade_date)
    if key in PRE_CLOSE_CACHE:
        return PRE_CLOSE_CACHE[key]
    pro = get_tushare_pro()
    start_date = (datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    dataframe = pro.daily(
        ts_code=key[0],
        start_date=start_date,
        end_date=trade_date,
        fields="ts_code,trade_date,close,pre_close",
    )
    result = None
    if dataframe is not None and not dataframe.empty:
        rows = dataframe.copy()
        rows["trade_date"] = rows["trade_date"].astype(str)
        today_rows = rows[rows["trade_date"] == trade_date]
        if not today_rows.empty:
            result = numeric(today_rows.iloc[0].get("pre_close"))
        if result is None:
            previous_rows = rows[rows["trade_date"] < trade_date].sort_values("trade_date")
            if not previous_rows.empty:
                result = numeric(previous_rows.iloc[-1].get("close"))
    PRE_CLOSE_CACHE[key] = result
    return result


def script_limit_up_ref(pre_close: float | None, limit_pct: float | None) -> float | None:
    if pre_close is None or pre_close <= 0 or limit_pct is None or limit_pct <= 0:
        return None
    return round(pre_close * (1.0 + limit_pct), 2)


def qualifies_script_limit_up(candidate: dict[str, Any], latest: pd.Series, pre_close: float | None, limit_pct: float | None) -> tuple[str, float | None, str]:
    source = str(candidate.get("source_family") or "")
    if source != "gemini_scenario":
        return "", None, ""
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    if gemini_context_path(gemini) != "A":
        return "", None, ""
    close = numeric(latest.get("close"))
    limit_price = script_limit_up_ref(pre_close, limit_pct)
    if close is None or pre_close is None or pre_close <= 0 or limit_price is None:
        return "", None, ""
    pct_from_pre_close = (close - pre_close) / pre_close * 100.0
    if close >= limit_price * 0.997:
        return "script_limit_up", limit_price, "Gemini A剧本票触及涨停/封板"
    near_threshold = max(limit_pct * 100.0 - 1.5, limit_pct * 100.0 * 0.85)
    if pct_from_pre_close >= near_threshold:
        return "script_limit_up_near", limit_price, "Gemini A剧本票临近涨停"
    return "", None, ""


def qualifies_realization(candidate: dict[str, Any], latest: pd.Series, previous: pd.Series, vwap: float | None, redball: dict[str, Any], vol_burst_ratio: float | None) -> tuple[bool, float | None, str]:
    close = numeric(latest.get("close"))
    prev_close = numeric(previous.get("close"))
    if close is None or prev_close is None or prev_close <= 0 or vwap is None or close <= vwap:
        return False, None, ""
    pct_from_open = numeric((close - (numeric(latest.get("open")) or close)) / (numeric(latest.get("open")) or close) * 100.0)
    pct_chg_intra = (close - prev_close) / prev_close * 100.0
    redball_ok = redball_supports_strength(redball)
    if pct_chg_intra <= 0 or not redball_ok:
        return False, None, ""
    role = str(candidate.get("role") or "watch")
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    if gemini_semantics_blocks_strength(gemini):
        return False, None, ""
    target = numeric(candidate.get("target"))
    resistance_high = gemini_context_resistance_high(gemini)
    path = gemini_context_path(gemini)
    if role == "hold":
        if target is not None and close >= target:
            return True, target, "持仓目标位兑现确认"
        if path == "A" and pct_from_open is not None and pct_from_open >= 4.0:
            return True, resistance_high or target, "持仓剧本兑现确认"
        return False, None, ""
    if role == "gemini":
        if path == "A" and ((resistance_high is not None and close >= resistance_high) or (pct_from_open is not None and pct_from_open >= 3.0)):
            return True, resistance_high, "Gemini剧本兑现确认"
        return False, None, ""
    entry_high = numeric(candidate.get("entry_zone_high"))
    if entry_high is not None and close > entry_high and (vol_burst_ratio or 0.0) >= 1.5 and (pct_from_open or 0.0) >= 2.5:
        return True, entry_high, "观察池强势兑现确认"
    return False, None, ""


def qualifies_latest_realization(candidate: dict[str, Any], latest: pd.Series, redball: dict[str, Any]) -> tuple[bool, float | None, str]:
    close = numeric(latest.get("close"))
    open_price = numeric(latest.get("open"))
    if close is None or open_price is None or open_price <= 0 or close <= open_price:
        return False, None, ""
    pct_from_open = (close - open_price) / open_price * 100.0
    role = str(candidate.get("role") or "watch")
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    if gemini_semantics_blocks_strength(gemini):
        return False, None, ""
    path = gemini_context_path(gemini)
    target = numeric(candidate.get("target"))
    resistance_high = gemini_context_resistance_high(gemini)
    redball_ok = redball_supports_strength(redball)
    if role == "hold":
        if target is not None and close >= target and (redball_ok or path == "A"):
            return True, target, "持仓目标位兑现确认"
        if path == "A" and resistance_high is not None and close >= resistance_high:
            return True, resistance_high, "持仓剧本兑现确认"
        return False, None, ""
    if role == "gemini" and path == "A" and resistance_high is not None and close >= resistance_high:
        return True, resistance_high, "Gemini剧本兑现确认"
    entry_high = numeric(candidate.get("entry_zone_high"))
    if role == "watch" and redball_ok and entry_high is not None and close > entry_high and pct_from_open >= 2.5:
        return True, entry_high, "观察池强势兑现确认"
    return False, None, ""


def qualifies_acceleration(candidate: dict[str, Any], latest: pd.Series, previous: pd.Series, vwap: float | None, redball: dict[str, Any], vol_burst_ratio: float | None) -> tuple[bool, float | None, str]:
    close = numeric(latest.get("close"))
    prev_close = numeric(previous.get("close"))
    if close is None or prev_close is None or prev_close <= 0 or vwap is None or close <= vwap:
        return False, None, ""
    pct_chg_intra = (close - prev_close) / prev_close * 100.0
    if (vol_burst_ratio or 0.0) < 1.8 or pct_chg_intra < 1.0 or str(redball.get("trend_direction") or "") != "inflow":
        return False, None, ""
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    if gemini_semantics_blocks_strength(gemini):
        return False, None, ""
    target = numeric(candidate.get("target"))
    entry_high = numeric(candidate.get("entry_zone_high"))
    path = gemini_context_path(gemini)
    if path == "A":
        return True, gemini_context_resistance_high(gemini), "盘中加速确认"
    if target is not None and close >= target:
        return True, target, "盘中加速确认"
    if entry_high is not None and close > entry_high:
        return True, entry_high, "盘中加速确认"
    return False, None, ""


def make_event(
    candidate: dict[str, Any],
    event_type: str,
    severity: str,
    latest: pd.Series,
    previous: pd.Series | None,
    ref_price: float | None,
    vol_burst_ratio: float | None,
    vwap: float | None,
    redball: dict[str, Any],
    detail: str,
    bar_mode: str,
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
        "bar_mode": bar_mode,
        "ref_price": ref_price,
        "close_at_fire": close,
        "vol_burst_ratio": None if vol_burst_ratio is None else round(vol_burst_ratio, 4),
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
        "source_trade_date": candidate.get("source_trade_date"),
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
    vol_ma = float(selected["vol"].tail(8).iloc[:-1].mean()) if len(selected) >= 8 else 0.0
    last_vol = numeric(latest.get("vol")) or 0.0
    vol_burst_ratio = last_vol / vol_ma if vol_ma > 0 else None
    vol_burst = vol_burst_ratio is not None and vol_burst_ratio >= VOL_BURST_RATIO
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    gemini_blocks_position_risk = source == "gemini_scenario" and gemini_context_is_flat(gemini)
    pre_close = fetch_pre_close(str(candidate["ts_code"]), cutoff.strftime("%Y%m%d"))
    limit_pct = stock_limit_pct(str(candidate["ts_code"]), str(candidate.get("name") or ""))

    if stop_loss is not None and close <= stop_loss and role in {"hold", "gemini", "watch"} and not gemini_blocks_position_risk:
        events.append(make_event(candidate, "break_stop_loss", "risk", latest, previous, stop_loss, vol_burst_ratio, vwap, redball, "跌破止损/失效位", "minute_window"))
    if abort_price is not None and close <= abort_price and source == "gemini_scenario" and not gemini_blocks_position_risk:
        events.append(make_event(candidate, "break_gemini_abort", "risk", latest, previous, abort_price, vol_burst_ratio, vwap, redball, "跌破 Gemini 剧本防守位", "minute_window"))
    if support_low is not None and len(selected) >= 2 and source == "gemini_scenario" and not gemini_blocks_position_risk:
        prev2_close = numeric(selected.iloc[-2].get("close"))
        if prev2_close is not None and close < support_low and prev2_close < support_low:
            events.append(make_event(candidate, "break_support_two_bars", "risk", latest, previous, support_low, vol_burst_ratio, vwap, redball, "连续两根收在支撑下方", "minute_window"))
    observe_ok, observe_ref, observe_detail = qualifies_gemini_observe_surge(candidate, latest, previous, vwap, redball, vol_burst_ratio)
    if observe_ok:
        events.append(make_event(candidate, "gemini_watch_flat_abnormal_surge", "observe", latest, previous, observe_ref, vol_burst_ratio, vwap, redball, observe_detail, "minute_window"))

    script_limit_event, script_limit_ref, script_limit_detail = qualifies_script_limit_up(candidate, latest, pre_close, limit_pct)
    if script_limit_event:
        event = make_event(candidate, script_limit_event, "strength", latest, previous, script_limit_ref, vol_burst_ratio, vwap, redball, script_limit_detail, "minute_window")
        if pre_close is not None and pre_close > 0:
            event["pct_from_open"] = round((close - pre_close) / pre_close * 100.0, 2)
            event["pre_close"] = pre_close
            event["limit_pct"] = limit_pct
        events.append(event)

    if source_allows_relay_generated_boundaries(candidate) and pre_close is not None and pre_close > 0:
        pct_from_pre_close = (close - pre_close) / pre_close * 100.0
        if pct_from_pre_close >= 5.0 and (vwap is None or close >= vwap):
            event = make_event(candidate, "market_watch_strong_surge", "strength", latest, previous, close, vol_burst_ratio, vwap, redball, "自选股强势拉升，等待relay结构确认", "minute_window")
            event["pct_from_open"] = round(pct_from_pre_close, 2)
            event["pre_close"] = pre_close
            events.append(event)
        else:
            intraday_high = numeric(selected["high"].max()) if "high" in selected.columns else None
            peak_pct = (intraday_high - pre_close) / pre_close * 100.0 if intraday_high is not None else None
            if peak_pct is not None and peak_pct >= 5.0 and pct_from_pre_close >= 4.0:
                event = make_event(candidate, "market_watch_strong_surge", "strength", latest, previous, close, vol_burst_ratio, vwap, redball, "自选股盘中强拉后仍在高位，等待relay结构确认", "minute_window")
                event["pct_from_open"] = round(pct_from_pre_close, 2)
                event["peak_pct_from_pre_close"] = round(peak_pct, 2)
                event["pre_close"] = pre_close
                events.append(event)

    pct_chg = (close - prev_close) / prev_close * 100.0 if prev_close > 0 else 0.0
    if entry_high is not None and close > entry_high and vol_burst and pct_chg > 0 and role == "watch":
        events.append(make_event(candidate, "breakout_entry_zone_high", "breakout", latest, previous, entry_high, vol_burst_ratio, vwap, redball, "放量突破观察区间上沿", "minute_window"))
    if entry_low is not None and close < entry_low and vol_burst and pct_chg < 0 and role == "watch":
        events.append(make_event(candidate, "break_entry_zone_low", "breakout", latest, previous, entry_low, vol_burst_ratio, vwap, redball, "放量跌破观察区间下沿", "minute_window"))

    realization_ok, realization_ref, realization_detail = qualifies_realization(candidate, latest, previous, vwap, redball, vol_burst_ratio)
    if realization_ok:
        events.append(make_event(candidate, "gemini_realization_confirmed", "strength", latest, previous, realization_ref, vol_burst_ratio, vwap, redball, realization_detail, "minute_window"))
    acceleration_ok, acceleration_ref, acceleration_detail = qualifies_acceleration(candidate, latest, previous, vwap, redball, vol_burst_ratio)
    if acceleration_ok:
        events.append(make_event(candidate, "gemini_acceleration_watch", "strength", latest, previous, acceleration_ref, vol_burst_ratio, vwap, redball, acceleration_detail, "minute_window"))
    if source == "gemini_scenario":
        limit_price = script_limit_up_ref(pre_close, limit_pct)
        if limit_price is not None:
            prior_hit = False
            for _, row in selected.iloc[:-1].iterrows():
                row_close = numeric(row.get("close"))
                if row_close is not None and row_close >= limit_price * 0.997:
                    prior_hit = True
                    break
            if prior_hit and close < limit_price * 0.997:
                event = make_event(candidate, "script_limit_up_broken", "risk", latest, previous, limit_price, vol_burst_ratio, vwap, redball, "Gemini A剧本票涨停打开/封板松动", "minute_window")
                if pre_close is not None and pre_close > 0:
                    event["pct_from_open"] = round((close - pre_close) / pre_close * 100.0, 2)
                    event["pre_close"] = pre_close
                    event["limit_pct"] = limit_pct
                events.append(event)
    return events


def bars_from_records(records: list[dict[str, Any]], ts_code: str) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    dataframe = pd.DataFrame(records).copy()
    if "ts_code" not in dataframe.columns:
        dataframe["ts_code"] = ts_code
    if "time" not in dataframe.columns:
        for column in ("trade_time", "datetime"):
            if column in dataframe.columns:
                dataframe["time"] = dataframe[column]
                break
    required = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
    missing = [column for column in required if column not in dataframe.columns]
    if missing:
        raise KeyError(f"minute bars missing required columns: {missing}; columns={list(dataframe.columns)}; ts_code={ts_code}")
    dataframe = dataframe[required].copy()
    dataframe["ts_code"] = dataframe["ts_code"].astype(str).str.upper()
    if ts_code:
        dataframe = dataframe[dataframe["ts_code"] == ts_code].copy()
    if dataframe.empty:
        return pd.DataFrame()
    dataframe["time"] = pd.to_datetime(dataframe["time"])
    return dataframe.sort_values("time").reset_index(drop=True)


def load_port_bars(ts_code: str, trade_date: str) -> pd.DataFrame:
    port_path = TRACK_DIR / f"tushare_minute_price_volume_port_{trade_date}.json"
    if not port_path.exists():
        return pd.DataFrame()
    data = read_json(port_path, {})
    if not isinstance(data, dict):
        return pd.DataFrame()
    daily_bars = data.get("daily_bars")
    if not isinstance(daily_bars, list):
        return pd.DataFrame()
    records = [row for row in daily_bars if isinstance(row, dict) and str(row.get("ts_code") or "").upper() == ts_code]
    return bars_from_records(records, ts_code)


def fetch_live_daily_bars(ts_code: str, trade_date: str) -> pd.DataFrame:
    if trade_date != datetime.now().strftime("%Y%m%d"):
        return pd.DataFrame()
    pro = get_tushare_pro()
    dataframe = pro.rt_min_daily(ts_code=ts_code, freq="1MIN")
    if dataframe is None or dataframe.empty:
        return pd.DataFrame()
    return bars_from_records(dataframe.to_dict(orient="records"), ts_code)


def bars_are_stale(bars: pd.DataFrame, cutoff: pd.Timestamp, max_age_seconds: int) -> bool:
    if bars.empty:
        return True
    last_time = pd.Timestamp(bars.iloc[-1]["time"])
    return (cutoff - last_time).total_seconds() > max_age_seconds


def fetch_latest_snapshots(ts_codes: list[str], trade_date: str) -> dict[str, pd.Series]:
    if trade_date != datetime.now().strftime("%Y%m%d"):
        return {}
    if not ts_codes:
        return {}
    pro = get_tushare_pro()
    dataframe = pro.rt_min(ts_code=",".join(ts_codes), freq="1MIN")
    if dataframe is None or dataframe.empty:
        return {}
    bars = bars_from_records(dataframe.to_dict(orient="records"), "")
    snapshots: dict[str, pd.Series] = {}
    for ts_code, group in bars.groupby("ts_code"):
        snapshots[str(ts_code)] = group.sort_values("time").iloc[-1]
    return snapshots


def detect_latest_risk_events(candidate: dict[str, Any], latest: pd.Series, redball: dict[str, Any]) -> list[dict[str, Any]]:
    close = numeric(latest.get("close"))
    if close is None:
        return []
    events: list[dict[str, Any]] = []
    source = str(candidate.get("source_family") or "")
    stop_loss = numeric(candidate.get("stop_loss"))
    abort_price = numeric(candidate.get("abort_price"))
    support_low = numeric(candidate.get("support_low"))
    gemini = candidate.get("gemini") if isinstance(candidate.get("gemini"), dict) else {}
    gemini_blocks_position_risk = source == "gemini_scenario" and gemini_context_is_flat(gemini)
    if source_allows_relay_generated_boundaries(candidate):
        pre_close = fetch_pre_close(str(candidate["ts_code"]), pd.Timestamp(latest.get("time")).strftime("%Y%m%d"))
        if pre_close is not None and pre_close > 0:
            high_price = numeric(latest.get("high"))
            pct_from_pre_close = (close - pre_close) / pre_close * 100.0
            peak_pct = (high_price - pre_close) / pre_close * 100.0 if high_price is not None else None
            if pct_from_pre_close >= 5.0:
                event = make_event(candidate, "market_watch_strong_surge", "strength", latest, None, close, None, None, redball, "自选股强势拉升，等待relay结构确认", "latest_snapshot")
                event["pct_from_open"] = round(pct_from_pre_close, 2)
                event["pre_close"] = pre_close
                events.append(event)
            elif peak_pct is not None and peak_pct >= 5.0 and pct_from_pre_close >= 4.0:
                event = make_event(candidate, "market_watch_strong_surge", "strength", latest, None, close, None, None, redball, "自选股盘中强拉后仍在高位，等待relay结构确认", "latest_snapshot")
                event["pct_from_open"] = round(pct_from_pre_close, 2)
                event["peak_pct_from_pre_close"] = round(peak_pct, 2)
                event["pre_close"] = pre_close
                events.append(event)
    if stop_loss is not None and close <= stop_loss and not gemini_blocks_position_risk:
        events.append(make_event(candidate, "break_stop_loss", "risk", latest, None, stop_loss, None, None, redball, "跌破止损/失效位", "latest_snapshot"))
    if abort_price is not None and close <= abort_price and source == "gemini_scenario" and not gemini_blocks_position_risk:
        events.append(make_event(candidate, "break_gemini_abort", "risk", latest, None, abort_price, None, None, redball, "跌破 Gemini 剧本防守位", "latest_snapshot"))
    if support_low is not None and close < support_low and source == "gemini_scenario" and not gemini_blocks_position_risk:
        events.append(make_event(candidate, "break_support_latest", "risk", latest, None, support_low, None, None, redball, "最新快照跌破 Gemini 支撑位", "latest_snapshot"))
    observe_ok, observe_ref, observe_detail = qualifies_gemini_observe_surge(candidate, latest, None, None, redball, None)
    if observe_ok:
        events.append(make_event(candidate, "gemini_watch_flat_abnormal_surge", "observe", latest, None, observe_ref, None, None, redball, observe_detail, "latest_snapshot"))
    realization_ok, realization_ref, realization_detail = qualifies_latest_realization(candidate, latest, redball)
    if realization_ok:
        events.append(make_event(candidate, "gemini_realization_confirmed", "strength", latest, None, realization_ref, None, None, redball, realization_detail, "latest_snapshot"))
    return events


def event_cooldown_minutes(event_type: str) -> int:
    if event_type in {"break_stop_loss", "break_gemini_abort", "break_support_two_bars", "break_support_latest"}:
        return STOP_COOLDOWN_MINUTES
    if event_type in {"gemini_realization_confirmed", "script_limit_up", "script_limit_up_near"}:
        return REALIZATION_COOLDOWN_MINUTES
    if event_type in {"gemini_acceleration_watch", "script_limit_up_broken"}:
        return ACCELERATION_COOLDOWN_MINUTES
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
    severity_rank = {"risk": 4, "strength": 3, "observe": 2, "breakout": 1}
    type_rank = {
        "break_stop_loss": 7,
        "break_gemini_abort": 7,
        "break_support_two_bars": 6,
        "break_support_latest": 5,
        "script_limit_up_broken": 6,
        "script_limit_up": 6,
        "script_limit_up_near": 5,
        "market_watch_strong_surge": 5,
        "gemini_realization_confirmed": 4,
        "gemini_acceleration_watch": 3,
        "gemini_watch_flat_abnormal_surge": 3,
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
    strength_count = 0
    breakout_count = 0
    for event in sorted(
        by_code.values(),
        key=lambda row: (
            severity_rank.get(str(row["severity"]), 0),
            type_rank.get(str(row["event_type"]), 0),
            numeric(row.get("pct_from_open")) or 0.0,
            numeric(row.get("redball_score")) or 0.0,
        ),
        reverse=True,
    ):
        if len(selected) >= MAX_PUSH_PER_RUN:
            break
        if event["severity"] == "risk":
            if risk_count >= MAX_RISK_PUSH_PER_RUN:
                continue
            risk_count += 1
        elif event["severity"] == "strength":
            if strength_count >= MAX_STRENGTH_PUSH_PER_RUN:
                continue
            strength_count += 1
        elif event["severity"] == "observe":
            strength_count += 1
        elif event["severity"] == "breakout":
            if breakout_count >= MAX_BREAKOUT_PUSH_PER_RUN:
                continue
            breakout_count += 1
        selected.append(event)
    return selected


def apply_alert_state_filter(
    events: list[dict[str, Any]],
    state: dict[str, Any],
    *,
    source: str,
    trade_date: str,
    audit_unmapped: bool,
) -> list[dict[str, Any]]:
    """Drop events whose alert state was already pushed today.

    Mutates ``state`` so subsequent runs (and the opening scenario validator
    sharing the same file) inherit the new transitions. Risk states keep
    their pre-emption behavior — already covered by ``should_push_state_transition``.
    """
    kept: list[dict[str, Any]] = []
    for event in events:
        ts_code = str(event.get("ts_code") or "")
        if not ts_code:
            continue
        next_state = alert_state.classify_sentinel_next_state(event)
        if next_state == alert_state.STATE_NONE:
            if audit_unmapped:
                append_jsonl(unmapped_alert_state_audit_path(trade_date), {
                    "ts": now_iso(),
                    "source": source,
                    "trade_date": str(trade_date or ""),
                    "ts_code": ts_code,
                    "name": str(event.get("name") or ""),
                    "event_type": str(event.get("event_type") or ""),
                    "severity": str(event.get("severity") or ""),
                    "fire_time": str(event.get("fire_time") or ""),
                    "action": "kept_by_legacy_cooldown",
                    "reason": "event_type_not_mapped_to_alert_state",
                })
            kept.append(event)
            continue
        score, band = alert_state.score_sentinel_event(event)
        decision = alert_state.evaluate_transition(
            state,
            ts_code,
            next_state,
            source=source,
            event=str(event.get("event_type") or ""),
            evidence_score=score,
            evidence_band=band,
        )
        if decision["push"]:
            event["alert_state"] = decision
            kept.append(event)
        else:
            event["alert_state"] = decision
            event["suppress_push"] = True
            event["cooldown_state"] = decision["reason"]
    return kept


def event_title(event: dict[str, Any]) -> str:
    if event.get("source_family") == "s7_catalyst_shadow" and event.get("human_track"):
        prefix = {
            "参与观察": "[OBSERVE+]",
            "继续观察": "[OBSERVE=]",
            "放弃观察": "[OBSERVE-]",
        }.get(str(event.get("human_track")), "[OBSERVE]")
        return f"{prefix} {event.get('name') or event['ts_code']} {event['close_at_fire']:.2f}"
    label = {
        "break_stop_loss": "破位",
        "break_gemini_abort": "失守剧本",
        "break_support_two_bars": "失守支撑",
        "break_support_latest": "失守支撑",
        "gemini_realization_confirmed": "剧本兑现",
        "gemini_acceleration_watch": "盘中加速",
        "script_limit_up": "剧本涨停",
        "script_limit_up_near": "临近涨停",
        "script_limit_up_broken": "涨停打开",
        "market_watch_strong_surge": "自选强拉",
        "gemini_watch_flat_abnormal_surge": "空仓异动",
        "breakout_entry_zone_high": "催化突破",
        "break_entry_zone_low": "催化失效",
    }.get(str(event["event_type"]), "紧急")
    return f"[URGENT·{label}] {event.get('name') or event['ts_code']} {event['close_at_fire']:.2f}"


def event_content(event: dict[str, Any]) -> str:
    gemini = event.get("gemini") if isinstance(event.get("gemini"), dict) else {}
    price_move_label = "开盘后" if event.get("bar_mode") == "minute_window" else "本分钟"
    assist_signal = event.get("assist_signal") if isinstance(event.get("assist_signal"), dict) else {}
    decision_gate = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else {}
    if event.get("source_family") == "s7_catalyst_shadow" and event.get("human_track"):
        gates_passed = event.get("gates_passed") if isinstance(event.get("gates_passed"), list) else []
        gates_failed = event.get("gates_failed") if isinstance(event.get("gates_failed"), list) else []
        return "\n".join([
            f"## {event.get('name') or ''} ({event['ts_code']})",
            f"- 时间: {event['fire_time']}",
            f"- 人工动作: {event.get('human_track')}（仅人工参考，非操作指令）",
            f"- 触发: {event.get('human_reason')}",
            f"- 证据通过: {' / '.join(gates_passed) if gates_passed else '—'}",
            f"- 证据未过: {' / '.join(gates_failed) if gates_failed else '—'}",
            f"- 当前价: {event['close_at_fire']:.2f} ({price_move_label} {pct_text(event.get('pct_from_open'))}; 较上一根 {pct_text(event.get('pct_chg_intra'))})",
            f"- 决策级预测: {decision_gate.get('summary', '—')}",
            f"- 关键位: 止损 {event.get('stop_loss') or '—'} | 区间 {event.get('entry_zone') or '—'} | VWAP {event.get('vwap_at_fire') or '—'}",
            f"- 池子归属: {event.get('role')} <- {event.get('source_family')} (shadow_only_observe 仍生效)",
            f"- 红球: {event.get('redball_band') or '—'}/{event.get('redball_trend') or '—'} (健康分 {event.get('redball_score') or '—'})",
            render_assist_card_block(assist_signal),
            "- 人工边界: 仅人工复核提示；不进交易链路；不构成投资意见。",
        ])
    return "\n".join([
        f"## {event.get('name') or ''} ({event['ts_code']})",
        f"- 时间: {event['fire_time']}",
        render_assist_card_block(assist_signal),
        f"- 紧急事件: {event['detail']}",
        f"- 当前价: {event['close_at_fire']:.2f} ({price_move_label} {pct_text(event.get('pct_from_open'))}; 较上一根 {pct_text(event.get('pct_chg_intra'))})",
        f"- 决策级预测: {decision_gate.get('summary', '—')}",
        f"- 数据模式: {event.get('bar_mode')}",
        f"- 关键位: 止损 {event.get('stop_loss') or '—'} | 防守 {event.get('support_low') or event.get('abort_price') or '—'} | 区间 {event.get('entry_zone') or '—'} | VWAP {event.get('vwap_at_fire') or '—'}",
        f"- 池子: {event.get('role')} <- {event.get('source_family')}",
        f"- Gemini剧本: {gemini_line(gemini)}",
        f"- S7 shadow: {'有' if event.get('source_family') == 's7_catalyst_shadow' else '—'}",
        f"- 红球: {event.get('redball_band') or '—'}/{event.get('redball_trend') or '—'} (健康分 {event.get('redball_score') or '—'})",
        "- 人工边界: 仅提示人工复核，不进入任何执行链路",
    ])


def render_assist_card_block(signal: dict[str, Any]) -> str:
    evidence = signal.get("evidence") if isinstance(signal.get("evidence"), dict) else {}
    source_chain = evidence.get("source_chain") if isinstance(evidence.get("source_chain"), list) else []
    snapshot_refs = evidence.get("snapshot_refs") if isinstance(evidence.get("snapshot_refs"), list) else []
    source_text = " / ".join(str(item) for item in source_chain) or "missing"
    refs_text = " / ".join(str(item) for item in snapshot_refs) or "missing"
    freshness = evidence.get("data_freshness_sec", "missing")
    fallback = evidence.get("fallback_used", "missing")
    non_trading = evidence.get("non_trading_day", "missing")
    return "\n".join([
        f"- action_class: **{signal.get('action_class', 'INFO')}**",
        f"- freshness: {freshness}s; fallback={fallback}; non_trading_day={non_trading}",
        f"- source_chain: {source_text}",
        f"- expires_at: {signal.get('expires_at', 'missing')}",
        f"- evidence_refs: {refs_text}",
    ])


def validate_no_forbidden(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for value in FORBIDDEN_OUTPUT_VALUES:
        if value in text:
            raise ValueError(f"forbidden output value detected: {value}")
    if contains_soft_forbidden(text):
        raise ValueError("soft forbidden trading phrase detected")


def translator_state_key(event: dict[str, Any], trade_date: str) -> str:
    return f"translator::{event.get('ts_code')}::{trade_date}"


def parse_translator_state(value: str | None) -> dict[str, str]:
    if not value:
        return {}
    if value in {"first_break", "persistent_break"}:
        return {"stop_loss_state": value}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    parsed: dict[str, str] = {}
    for key, item in data.items():
        if isinstance(key, str) and isinstance(item, str):
            parsed[key] = item
    return parsed


def dump_translator_state(data: dict[str, str]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def source_allows_relay_generated_boundaries(event: dict[str, Any]) -> bool:
    return str(event.get("source_family") or "") in {"ths_self_selected", "tata_watch", "market_watch"}


def relay_generation_direction(event: dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type in {"break_stop_loss", "break_entry_zone_low", "fast_drop"} or event.get("severity") == "risk":
        return "risk"
    if event.get("severity") in {"breakout", "strength"}:
        return "bullish"
    return "mixed"


def first_context_row(result: Any, ts_code: str, kind: str) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {"status": "missing", "reason": "fetch_invalid", "ts_code": ts_code, "kind": kind}
    rows = result.get("rows")
    if not isinstance(rows, list):
        return {"status": "missing", "reason": "rows_missing", "ts_code": ts_code, "kind": kind}
    normalized_ts_code = normalize_ts_code(ts_code)
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not row_ts_code or row_ts_code == normalized_ts_code:
            return row
    return {"status": "missing", "reason": "missing_row", "ts_code": ts_code, "kind": kind}


def relay_redball_context_for_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "score": event.get("redball_score"),
        "trend": event.get("redball_trend"),
        "band": event.get("redball_band"),
    }


def market_watch_limit_up_saturated(event: dict[str, Any]) -> bool:
    if event.get("event_type") != "market_watch_strong_surge":
        return False
    relay_context = event.get("relay_context") if isinstance(event.get("relay_context"), dict) else {}
    snapshot = relay_context.get("snapshot") if isinstance(relay_context.get("snapshot"), dict) else {}
    limit_up = numeric(snapshot.get("limit_up"))
    current_price = numeric(snapshot.get("price"))
    if current_price is None:
        current_price = numeric(event.get("close_at_fire"))
    if limit_up is None or limit_up <= 0 or current_price is None:
        return False
    return current_price >= limit_up * 0.998


def attach_relay_guardrails_for_urgent_event(event: dict[str, Any], confidence: float) -> bool:
    if not source_allows_relay_generated_boundaries(event):
        return True
    ts_code = normalize_ts_code(event.get("ts_code"))
    if not ts_code:
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": "missing_ts_code"})
        return False
    try:
        snapshot_result = fetch_relay_snapshot_batch([ts_code])
    except Exception as exc:
        snapshot_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    try:
        kpl_result = fetch_kpl_snapshot_batch([ts_code])
    except Exception as exc:
        kpl_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    try:
        kline_5m = fetch_relay_kline(ts_code, klt=5, lmt=48)
    except Exception as exc:
        kline_5m = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    kline_rows = kline_5m.get("rows") if isinstance(kline_5m, dict) and isinstance(kline_5m.get("rows"), list) else []
    snapshot = first_context_row(snapshot_result, ts_code, "snapshot")
    kpl = first_context_row(kpl_result, ts_code, "kpl_snapshot")
    event["relay_context"] = {
        "snapshot": snapshot,
        "snapshot_fetch": snapshot_result,
        "kline_5m": kline_5m,
        "kpl": kpl,
        "kpl_fetch": kpl_result,
        "redball": relay_redball_context_for_event(event),
    }
    try:
        generated = generated_ths_boundaries(
            relay_generation_direction(event),
            {"close": event.get("close_at_fire"), "sub_event": event.get("event_type")},
            snapshot,
            kline_rows,
            kpl,
        )
    except Exception as exc:
        generated = {
            "allow": False,
            "reason": "relay_generated_boundary_failed",
            "error": type(exc).__name__,
            "boundary_origin": None,
            "trigger_price": None,
            "support_price": None,
            "stop_price": None,
            "target_price": None,
            "boundary_sources": [],
            "boundary_count": 0,
            "has_closed_5min_source": False,
        }
    event["generated_boundaries"] = generated
    if generated.get("allow") is not True:
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": str(generated.get("reason") or "relay_generated_boundary_blocked")})
        return False
    if market_watch_limit_up_saturated(event):
        event["decision_push_gate"] = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"].update({"allow": False, "reason": "limit_up_already_saturated"})
        return False
    support_price = numeric(generated.get("support_price"))
    trigger_price = numeric(generated.get("trigger_price"))
    stop_price = numeric(generated.get("stop_price"))
    target_price = numeric(generated.get("target_price"))
    if support_price is not None and support_price > 0 and trigger_price is not None and trigger_price > 0:
        event["entry_zone"] = [support_price, trigger_price]
        event["support_low"] = support_price
        event["ref_price"] = trigger_price
    if stop_price is not None and stop_price > 0:
        event["stop_loss"] = stop_price
    if target_price is not None and target_price > 0:
        event["target"] = target_price
    return True


def translator_cooldown_elapsed(event: dict[str, Any], stored: dict[str, str]) -> bool:
    first_fire_time = stored.get("first_fire_time")
    if not first_fire_time:
        return True
    try:
        current_dt = datetime.fromisoformat(iso_from_fire_time(str(event.get("fire_time") or "")))
        first_dt = datetime.fromisoformat(iso_from_fire_time(first_fire_time))
    except ValueError:
        return False
    return (current_dt - first_dt).total_seconds() >= STOP_COOLDOWN_MINUTES * 60


def apply_catalyst_shadow_translation(event: dict[str, Any], trade_date: str, state: dict[str, str]) -> None:
    if event.get("source_family") != "s7_catalyst_shadow":
        return
    if not catalyst_bool_env(os.environ.get, CATALYST_TRANSLATOR_ENV):
        return
    try:
        key = translator_state_key(event, trade_date)
        stored = parse_translator_state(state.get(key))
        previous_state = {}
        if stored.get("stop_loss_state") == "persistent_break":
            previous_state = {"catalyst_shadow|" + str(event.get("ts_code")) + "|" + trade_date: {"stop_loss_state": "persistent_break"}}
        elif stored.get("stop_loss_state") == "first_break" and translator_cooldown_elapsed(event, stored):
            previous_state = {"catalyst_shadow|" + str(event.get("ts_code")) + "|" + trade_date: {"stop_loss_state": "first_break"}}
        decision = decide_catalyst_shadow_action(event, trade_date, previous_state)
        event["human_track"] = decision["human_track"]
        event["gates_passed"] = decision["gates_passed"]
        event["gates_failed"] = decision["gates_failed"]
        event["action_decision_enabled"] = decision["enabled"]
        event["human_reason"] = decision["human_reason"]
        event["detail"] = decision["human_reason"]
        event["severity"] = "risk" if decision["action_class"] == "MANUAL_CONFIRM" else "breakout"
        event["manual_action_required_override"] = decision["action_class"] == "MANUAL_CONFIRM"
        event["confidence_override"] = decision["confidence"]
        event["action_class_override"] = decision["action_class"]
        event["severity_override"] = decision["severity"]
        event["suppress_push"] = decision["suppress_push"]
        if event.get("event_type") == "break_stop_loss":
            first_fire_time = stored.get("first_fire_time") or str(event.get("fire_time") or "")
            next_state = {
                "stop_loss_state": "first_break" if decision["human_track"] == "继续观察" else "persistent_break",
                "first_fire_time": first_fire_time,
                "last_fire_time": str(event.get("fire_time") or ""),
            }
            state[key] = dump_translator_state(next_state)
    except Exception as exc:
        append_jsonl(TRANSLATOR_AUDIT_LOG, {
            "generated_at": now_iso(),
            "trade_date": trade_date,
            "ts_code": event.get("ts_code"),
            "source_family": event.get("source_family"),
            "error_type": type(exc).__name__,
            "message": str(exc),
            "fallback": "original_sentinel_behavior",
        })


def push_events(events: list[dict[str, Any]], state: dict[str, str], alert_state_payload: dict[str, Any]) -> int:
    pushed = 0
    for event in events:
        if event.get("suppress_push"):
            continue
        confidence = numeric(event.get("confidence_override"))
        if confidence is None:
            confidence = confidence_for_event(event)
        if source_allows_relay_generated_boundaries(event):
            if not isinstance(event.get("decision_push_gate"), dict) and not attach_relay_guardrails_for_urgent_event(event, confidence):
                continue
            verdict = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else urgent_decision_verdict(event, confidence)
            event["decision_push_gate"] = verdict
        else:
            verdict = urgent_decision_verdict(event, confidence)
            event["decision_push_gate"] = verdict
        if not bool(verdict["allow"]):
            continue
        title = event_title(event)
        content = event_content(event)
        validate_no_forbidden({"title": title, "content": content})
        ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
        if ok:
            event["pushed"] = True
            decision = event.get("alert_state") if isinstance(event.get("alert_state"), dict) else {}
            alert_state.mark_transition_pushed(
                alert_state_payload,
                str(event.get("ts_code") or ""),
                str(decision.get("state") or ""),
            )
            state[str(event["push_key"])] = datetime.now().isoformat(timespec="seconds")
            pushed += 1
    return pushed


def attach_push_decision_gate(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ready: list[dict[str, Any]] = []
    for event in events:
        confidence = numeric(event.get("confidence_override"))
        if confidence is None:
            confidence = confidence_for_event(event)
        if source_allows_relay_generated_boundaries(event):
            if not attach_relay_guardrails_for_urgent_event(event, confidence):
                continue
            verdict = event.get("decision_push_gate") if isinstance(event.get("decision_push_gate"), dict) else urgent_decision_verdict(event, confidence)
        else:
            verdict = urgent_decision_verdict(event, confidence)
        event["decision_push_gate"] = verdict
        if not bool(verdict["allow"]):
            continue
        ready.append(event)
    return ready


def build_urgent_assist_signal(event: dict[str, Any], trade_date: str, evidence_path: Path) -> dict[str, Any]:
    action_class = "MANUAL_CONFIRM" if event.get("severity") == "risk" else "WATCH"
    if event.get("action_class_override") in {"WATCH", "MANUAL_CONFIRM", "RISK_BLOCK"}:
        action_class = str(event.get("action_class_override"))
    fire_time = str(event.get("fire_time") or "")
    signal = {
        "ts_event": iso_from_fire_time(fire_time),
        "ts_emit": datetime.now().isoformat(timespec="seconds"),
        "trading_day": trade_date.replace("-", ""),
        "session_phase": session_phase_from_fire_time(fire_time),
        "symbol": str(event.get("ts_code") or ""),
        "name": str(event.get("name") or ""),
        "current_price": event.get("close_at_fire"),
        "change_pct": event.get("pct_from_open"),
        "module": "urgent_sentinel",
        "action_class": action_class,
        "severity": int(event.get("severity_override")) if event.get("severity_override") is not None else (2 if action_class == "MANUAL_CONFIRM" else 1),
        "confidence": float(event.get("confidence_override")) if event.get("confidence_override") is not None else confidence_for_event(event),
        "reason_code": f"urgent_{event.get('event_type')}",
        "human_reason": str(event.get("detail") or "盘中急迫事件触发人工复核")[:80],
        "evidence": {
            "data_freshness_sec": freshness_seconds(fire_time),
            "source_chain": source_chain_for_event(event),
            "fallback_used": event.get("bar_mode") == "latest_snapshot",
            "non_trading_day": not is_trading_day(trade_date.replace("-", "")),
            "snapshot_refs": [str(evidence_path)],
            "evidence_present": {
                "human_track": event.get("human_track"),
                "gates_passed": event.get("gates_passed", []),
                "gates_failed": event.get("gates_failed", []),
            },
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_fire_time(fire_time, 5),
        "manual_action_required": bool(event.get("manual_action_required_override")) if event.get("manual_action_required_override") is not None else (action_class == "MANUAL_CONFIRM"),
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = build_signal_id(signal)
    return signal


def route_urgent_assist_events(events: list[dict[str, Any]], trade_date: str, output_path: Path, state: dict[str, str]) -> set[str]:
    raw_signals: list[dict[str, Any]] = []
    event_by_id: dict[str, dict[str, Any]] = {}
    for event in events:
        apply_catalyst_shadow_translation(event, trade_date, state)
        signal = build_urgent_assist_signal(event, trade_date, output_path)
        event["assist_signal"] = signal
        raw_signals.append(signal)
        event_by_id[str(signal["signal_id"])] = event
    decision: FreshnessDecision = {
        "trading_day": trade_date.replace("-", ""),
        "is_trading_day": is_trading_day(trade_date.replace("-", "")),
        "max_freshness_sec": 180,
        "fallback_used": False,
        "reason": "urgent_sentinel_push_gate",
    }
    result = route_signals(raw_signals, decision, output_path)
    ids = accepted_signal_ids(result)
    for signal_id, event in event_by_id.items():
        event["assist_gate_status"] = "accepted" if signal_id in ids else "blocked"
    return ids


def source_chain_for_event(event: dict[str, Any]) -> list[str]:
    chain = [f"{event.get('bar_mode', 'unknown')}@{event.get('fire_time', '')}"]
    source_family = str(event.get("source_family") or "")
    if source_family:
        chain.append(f"candidate_source@{source_family}")
    if event.get("redball_band"):
        chain.append("kpl_redball_context")
    if isinstance(event.get("gemini"), dict) and event["gemini"]:
        chain.append("gemini_script_context")
    return chain


def confidence_for_event(event: dict[str, Any]) -> float:
    if event.get("event_type") in {"break_stop_loss", "break_gemini_abort"}:
        return 0.8
    if event.get("event_type") in {"script_limit_up", "script_limit_up_broken"}:
        return 0.78
    if event.get("event_type") in {"break_support_two_bars", "break_support_latest"}:
        return 0.72
    if event.get("event_type") in {"gemini_realization_confirmed", "script_limit_up_near"}:
        return 0.7
    if event.get("event_type") == "market_watch_strong_surge":
        return 0.72
    if event.get("event_type") == "gemini_acceleration_watch":
        return 0.66
    return 0.62


def iso_from_fire_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").isoformat(timespec="seconds")
        except ValueError:
            return datetime.now().isoformat(timespec="seconds")


def expires_at_from_fire_time(value: str, minutes: int) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        event_dt = datetime.now()
    return (event_dt + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def freshness_seconds(value: str) -> int:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        return 10**9
    return max(0, int((datetime.now() - event_dt).total_seconds()))


def session_phase_from_fire_time(value: str) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_fire_time(value))
    except ValueError:
        return "after_close"
    hhmm = event_dt.hour * 100 + event_dt.minute
    if hhmm < 925:
        return "pre_open"
    if hhmm < 930:
        return "call_auction"
    if hhmm <= 1130:
        return "am"
    if hhmm < 1300:
        return "noon"
    if hhmm <= 1500:
        return "pm"
    return "after_close"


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
    assist_signal = build_failure_assist_signal(heartbeat)
    assist_path = ASSIST_DIR / f"urgent_sentinel_failure_assist_{heartbeat['date']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
    decision: FreshnessDecision = {
        "trading_day": str(heartbeat["date"]).replace("-", ""),
        "is_trading_day": is_trading_day(str(heartbeat["date"]).replace("-", "")),
        "max_freshness_sec": 90,
        "fallback_used": False,
        "reason": "urgent_sentinel_failure_push_gate",
    }
    result = route_signals([assist_signal], decision, assist_path)
    if str(assist_signal["signal_id"]) not in accepted_signal_ids(result):
        return False
    title = "[URGENT·哨兵失联] 紧急事件哨兵连续失败"
    content = (
        f"## 紧急事件哨兵连续失败\n\n"
        f"{render_assist_card_block(assist_signal)}\n"
        f"- 日期: {heartbeat['date']}\n"
        f"- 连续失败阈值: {FAILURE_ALERT_THRESHOLD}\n"
        f"- 本轮错误: {heartbeat.get('errors')}\n"
        f"- 人工边界: 仅提示人工复核，不自动交易\n"
    )
    ok = push_wechat(title=title, content=content, module="IntradayUrgentSentinel", retry=True)
    if ok:
        state[key] = datetime.now().isoformat(timespec="seconds")
    return bool(ok)


def build_failure_assist_signal(heartbeat: dict[str, Any]) -> dict[str, Any]:
    event_time = datetime.now().isoformat(timespec="seconds")
    trade_date = str(heartbeat.get("date") or datetime.now().strftime("%Y%m%d")).replace("-", "")
    signal = {
        "ts_event": event_time,
        "ts_emit": event_time,
        "trading_day": trade_date,
        "session_phase": session_phase_from_fire_time(event_time),
        "symbol": "system",
        "name": "紧急哨兵故障",
        "current_price": None,
        "change_pct": None,
        "module": "urgent_sentinel",
        "action_class": "RISK_BLOCK",
        "severity": 4,
        "confidence": 1.0,
        "reason_code": "sentinel_heartbeat_failure",
        "human_reason": "紧急事件哨兵连续失败",
        "evidence": {
            "data_freshness_sec": 0,
            "source_chain": ["urgent_sentinel_heartbeat", "scheduler_heartbeat"],
            "fallback_used": True,
            "non_trading_day": not is_trading_day(trade_date),
            "snapshot_refs": [str(HEARTBEAT_PATH)],
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_fire_time(event_time, 5),
        "manual_action_required": True,
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = build_signal_id(signal)
    return signal


def run_once(args: argparse.Namespace) -> dict[str, Any]:
    trade_date = normalize_date(str(args.date))
    cutoff = cutoff_timestamp(trade_date, str(args.cutoff_time or ""))
    state = load_push_state()
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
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
        "missing_bar_count": 0,
        "latest_snapshot_count": 0,
        "degraded_latest_only_count": 0,
        "stale_port_live_fallback_count": 0,
        "errors": [],
    }
    all_events: list[dict[str, Any]] = []
    try:
        candidates = load_candidates(trade_date)
        heartbeat["candidate_count"] = len(candidates)
        try:
            latest_snapshots = fetch_latest_snapshots([str(row["ts_code"]) for row in candidates], trade_date)
            heartbeat["latest_snapshot_count"] = len(latest_snapshots)
        except Exception as exc:
            latest_snapshots = {}
            heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc), "scope": "latest_snapshots"})
        for candidate in candidates:
            try:
                ts_code = str(candidate["ts_code"])
                bars = load_port_bars(ts_code, trade_date)
                if bars.empty:
                    bars = fetch_live_daily_bars(ts_code, trade_date)
                elif bars_are_stale(bars, cutoff, 90):
                    live_bars = fetch_live_daily_bars(ts_code, trade_date)
                    if not live_bars.empty:
                        bars = live_bars
                        heartbeat["stale_port_live_fallback_count"] += 1
                selected = select_closed_bars(bars, cutoff)
                if not selected.empty:
                    heartbeat["scanned_count"] += 1
                    alert_time = pd.Timestamp(selected.iloc[-1]["time"])
                    redball = fetch_redball_summary(ts_code, trade_date, alert_time, False)
                    all_events.extend(detect_events(candidate, selected, cutoff, redball))
                    continue
                latest = latest_snapshots.get(ts_code)
                if latest is None:
                    heartbeat["missing_bar_count"] += 1
                    continue
                heartbeat["scanned_count"] += 1
                heartbeat["degraded_latest_only_count"] += 1
                alert_time = pd.Timestamp(latest["time"])
                redball = fetch_redball_summary(ts_code, trade_date, alert_time, False)
                all_events.extend(detect_latest_risk_events(candidate, latest, redball))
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
        decision_ready_events = attach_push_decision_gate(ready_events)
        alert_state_payload = alert_state.load_alert_state(trade_date)
        state_ready_events = apply_alert_state_filter(
            decision_ready_events,
            alert_state_payload,
            source="intraday_urgent_sentinel",
            trade_date=trade_date,
            audit_unmapped=bool(args.write) or bool(args.push),
        )
        push_events_selected = select_push_events(state_ready_events)
        heartbeat["push_candidate_count"] = len(push_events_selected)
        accepted_assist_ids: set[str] = set()
        if bool(args.write) or bool(args.push):
            assist_path = ASSIST_DIR / f"urgent_sentinel_assist_{trade_date}_{run_stamp}.jsonl"
            accepted_assist_ids = route_urgent_assist_events(push_events_selected, trade_date, assist_path, state)
        if bool(args.push):
            routed_events = [
                event for event in push_events_selected
                if str((event.get("assist_signal") or {}).get("signal_id")) in accepted_assist_ids
            ]
            heartbeat["pushed_count"] = push_events(routed_events, state, alert_state_payload)
        if bool(args.write) or bool(args.push):
            alert_state.save_alert_state(alert_state_payload, writer="intraday_urgent_sentinel")
        for event in push_events_selected:
            event["selected_for_push"] = True
    except Exception as exc:
        heartbeat["ok"] = False
        heartbeat["errors"].append({"type": type(exc).__name__, "message": str(exc)})

    if bool(args.write):
        output_path = URGENT_DIR / f"urgent_{trade_date}_{run_stamp}.jsonl"
        for event in all_events:
            append_jsonl(output_path, event)
        append_jsonl(HEARTBEAT_PATH, heartbeat)
        append_jsonl(LOG_PATH, heartbeat)
        heartbeat["output_path"] = str(output_path)
    if bool(args.push):
        push_failure_if_needed(heartbeat, state)
    if bool(args.write) or bool(args.push):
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
