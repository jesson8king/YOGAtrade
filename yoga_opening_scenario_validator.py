#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Forecast next-morning A/B/C paths from the nightly Gemini brief.

This module is read-only. It writes observation artifacts only and does not
touch strategy pools, AI Gate, stock_pipeline, or trading actions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
INTEL_PATH = BASE_PATH / "intel"
SCHEMA_VERSION = "opening_scenario_forecast_v1"

sys.path.insert(0, str(BASE_PATH))

from jaeger_core import push_wechat, urgent_push_wechat
from yoga_relay_market_context import fetch_relay_kline
from yoga_runtime import write_task_status
from yoga_watch_universe import load_manual_position_universe, load_market_watch_universe, load_market_intel_prior_context
import yoga_alert_state as alert_state


PHASE_CUTOFF = {
    "t0925": "09:25:30",
    "t0935": "09:35:00",
    "t0945": "09:45:00",
    "t1005": "10:05:00",
    "t1035": "10:35:00",
    "t1105": "11:05:00",
    "t1335": "13:35:00",
    "t1405": "14:05:00",
    "t1450": "14:50:00",
}
SCENARIO_LABELS = {
    "A": "剧本兑现",
    "B": "剧本未确认",
    "C": "剧本破裂",
    "BASELINE": "集合竞价基线",
    "CONFLICT": "剧本冲突",
    "INSUFFICIENT_BRIEF": "剧本字段不足",
    "DATA_FETCH_FAIL": "分钟数据不足",
    "EARLY_PHASE_RUN": "阶段过早运行",
}
PATH_LABELS = {
    "A": "修复/兑现",
    "B": "未确认",
    "C": "破裂风险",
    "CONFLICT": "多空冲突",
    "BASELINE": "竞价基线",
    "INSUFFICIENT_BRIEF": "剧本字段不足",
    "DATA_FETCH_FAIL": "分钟数据不足",
}
REASON_LABELS = {
    "phase_t0925_builds_baseline_only": "竞价阶段只建立基线，不做方向确认",
    "minute_bar_time_parse_failed": "分钟数据时间无法解析",
    "no_minute_bars_before_phase_cutoff": "当前检查点前没有可用分钟数据",
    "brief_trigger_fields_empty": "剧本触发价位字段不足",
    "both_attack_and_breakdown_evidence_present": "修复与破裂证据同时出现，方向冲突",
    "attack_scenario_evidence_passed": "修复剧本证据达到确认条件",
    "breakdown_scenario_evidence_passed": "破裂剧本证据达到确认条件",
    "volume_gate_not_confirmed": "量能没有确认，方向暂不能定",
    "no_direction_reached_confirmation_threshold": "没有任何方向达到确认阈值",
    "t0935_same_direction_confirmed": "早盘同方向确认通过",
    "t0935_same_direction_score_low": "早盘同方向分数不足",
    "t0935_same_direction_missing": "早盘缺少同方向确认",
    "t0935_snapshot_invalid": "早盘快照不可用",
    "t0935_snapshot_code_missing": "早盘快照缺少该标的",
}
FORECAST_REASON_LABELS = {
    "latest_above_vwap_supports_A": "站上 VWAP，修复剧本仍有支撑",
    "latest_below_vwap_pressures_C": "低于 VWAP，破裂风险上升",
    "last_window_repair_momentum": "最近窗口有修复动能",
    "last_window_downside_momentum": "最近窗口有下行动能",
    "near_support_keeps_repair_or_range_live": "靠近支撑，仍可能修复或震荡",
    "below_support_keeps_breakdown_risk_high": "低于支撑，破裂风险偏高",
    "above_resistance_keeps_continuation_live": "站上压力位，延续修复仍可观察",
    "intraday_recovery_from_low_reduces_breakdown_certainty": "从低点回升，破裂并未完全确认",
    "drawdown_from_opening_high_warns_against_A": "较开盘高点回落，修复剧本需谨慎",
    "volume_confirms_dominant_breakdown_evidence": "量能确认破裂方向",
    "volume_confirms_dominant_attack_evidence": "量能确认修复方向",
    "volume_not_confirmed_keeps_forecast_probabilistic": "量能未确认，只能按概率观察",
    "opening_range_still_unresolved": "开盘区间仍未解决方向",
    "abort_trigger_area_has_been_touched": "已触及剧本防守区域，风险需要优先看",
    "stop_loss_area_has_been_touched": "已触及防守区域，风险需要优先看",
    "kpl_redball_health_supports_A": "红球资金健康，修复剧本获得资金共振",
    "kpl_redball_health_pressures_C": "红球资金转弱，破裂风险获得资金共振",
    "kpl_redball_mixed_keeps_forecast_probabilistic": "红球资金分歧，仍按概率观察",
}
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")
BRIEF_NAMING_CONVENTION = "brief_date_equals_generation_day_and_targets_next_open_day"
KPL_REDBALL_FRESHNESS_SECONDS = 180
KPL_REDBALL_RECENT_ROWS = 3


class MinuteBar(TypedDict):
    ts_code: str
    time: str
    open: float
    high: float
    low: float
    close: float
    vol: float
    amount: float


class TriggerSpec(TypedDict):
    support_low: float | None
    support_high: float | None
    resistance_low: float | None
    resistance_high: float | None
    stop_loss: float | None
    attack_price: float | None
    abort_price: float | None
    atr_14: float | None
    watching_trigger: str
    attack_trigger: str
    abort_trigger: str
    completeness: str
    missing_fields: list[str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only opening A/B/C scenario validator.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--date", default="", help="Validation trade date YYYYMMDD; default today.")
    parser.add_argument("--brief-date", default="", help="Nightly brief date YYYYMMDD; default latest <= --date.")
    parser.add_argument("--phase", choices=tuple(PHASE_CUTOFF), default="t0945")
    parser.add_argument("--fetch-live", action="store_true", help="Fetch same-day 1MIN bars from Tushare when local port data is missing.")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--push-policy", choices=("critical", "summary", "balanced"), default="summary")
    parser.add_argument("--prior-context-mode", choices=("with_prior", "without_prior"), default="with_prior")
    parser.add_argument("--compare-prior-context", action="store_true")
    return parser.parse_args(list(argv))


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def normalize_date(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return dt.datetime.now().strftime("%Y%m%d")
    if text.lower() == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    compact = text.replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"invalid date: {value}")
    return compact


def normalize_ts_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    if not raw:
        return ""
    if "." in raw:
        return raw
    if raw.startswith(("6", "9")):
        return f"{raw}.SH"
    return f"{raw}.SZ"


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    temp_path.replace(path)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(text, encoding="utf-8")
    temp_path.replace(path)


def latest_brief_path(validation_date: str, brief_date: str) -> Path:
    if brief_date:
        normalized_brief_date = normalize_date(brief_date)
        if normalized_brief_date >= validation_date:
            raise ValueError(
                "brief_date must be earlier than validation date under the nightly Gemini/feed-sync convention: "
                f"{normalized_brief_date} >= {validation_date}"
            )
        path = INTEL_PATH / f"brief_{normalized_brief_date}.json"
        if not path.exists():
            raise FileNotFoundError(f"brief file missing: {path}")
        return path
    paths = sorted(INTEL_PATH.glob("brief_*.json"))
    dated: list[tuple[str, Path]] = []
    for path in paths:
        match = re.search(r"brief_(\d{8})\.json$", path.name)
        if match:
            dated.append((match.group(1), path))
    candidates = [(date_key, path) for date_key, path in dated if date_key < validation_date]
    if candidates:
        return candidates[-1][1]
    raise FileNotFoundError(f"no nightly brief_YYYYMMDD.json files < {validation_date} under {INTEL_PATH}")


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def price_band(value: Any) -> tuple[float | None, float | None]:
    text = str(value or "")
    nums = [float(item) for item in re.findall(r"\d+(?:\.\d+)?", text)]
    if not nums:
        return None, None
    if len(nums) == 1:
        return nums[0], nums[0]
    return min(nums[0], nums[1]), max(nums[0], nums[1])


def text_price(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    contextual = re.findall(
        r"(\d+(?:\.\d+)?)\s*(?:元|价|位|收盘|颈线|关口|低点|高点|上影线|防线|铁顶|压力区|支撑区)",
        text,
    )
    if contextual:
        return float(contextual[-1])
    suffix_context = re.findall(
        r"(?:突破|反包|站上|跌破|跌穿|回升至|触及|收复|失守|破)\s*(\d+(?:\.\d+)?)",
        text,
    )
    if suffix_context:
        return float(suffix_context[-1])
    any_number = re.findall(r"(\d+(?:\.\d+)?)", text)
    if len(any_number) == 1:
        return float(any_number[0])
    return None


def abort_text_price(value: Any) -> float | None:
    text = re.sub(r"\s*\\?\[cite:\s*\d+(?:\s*,\s*\d+)*\]", "", str(value or "")).strip()
    if not text:
        return None
    contextual = re.findall(
        r"(?:击穿|跌破|失守|开在)\s*(\d+(?:\.\d+)?)",
        text,
    )
    if contextual:
        return float(contextual[0])
    any_number = re.findall(r"(\d+(?:\.\d+)?)", text)
    if len(any_number) == 1:
        return float(any_number[0])
    return None


def build_trigger_spec(tactic: Mapping[str, Any]) -> TriggerSpec:
    support_low, support_high = price_band(tactic.get("support"))
    resistance_low, resistance_high = price_band(tactic.get("resistance"))
    attack_trigger = str(tactic.get("attack_trigger") or "")
    abort_trigger = str(tactic.get("abort_trigger") or "")
    watching_trigger = str(tactic.get("watching_trigger") or "")
    stop_loss = float_or_none(tactic.get("stop_loss"))
    atr_14 = float_or_none(tactic.get("atr_14"))

    missing: list[str] = []
    if atr_14 is None or atr_14 <= 0:
        missing.append("atr_14")
    if stop_loss is None and support_low is None:
        missing.append("stop_or_support")
    if resistance_high is None and not attack_trigger:
        missing.append("resistance_or_attack_trigger")
    if not abort_trigger and stop_loss is None:
        missing.append("abort_trigger_or_stop_loss")

    completeness = "FULL"
    if missing:
        completeness = "PARTIAL" if len(missing) <= 2 else "EMPTY"

    return {
        "support_low": support_low,
        "support_high": support_high,
        "resistance_low": resistance_low,
        "resistance_high": resistance_high,
        "stop_loss": stop_loss,
        "attack_price": text_price(attack_trigger),
        "abort_price": abort_text_price(abort_trigger),
        "atr_14": atr_14,
        "watching_trigger": watching_trigger,
        "attack_trigger": attack_trigger,
        "abort_trigger": abort_trigger,
        "completeness": completeness,
        "missing_fields": missing,
    }


def normalize_bar(row: Mapping[str, Any], fallback_ts_code: str) -> MinuteBar:
    return {
        "ts_code": normalize_ts_code(row.get("ts_code") or row.get("code") or fallback_ts_code),
        "time": str(row.get("time") or row.get("trade_time") or row.get("datetime") or ""),
        "open": float(row.get("open") or 0.0),
        "high": float(row.get("high") or 0.0),
        "low": float(row.get("low") or 0.0),
        "close": float(row.get("close") or 0.0),
        "vol": float(row.get("vol") or 0.0),
        "amount": float(row.get("amount") or 0.0),
    }


def parse_bar_datetime(value: str, trade_date: str) -> dt.datetime | None:
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            return dt.datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = dt.datetime.strptime(text[:8], fmt)
            date_part = dt.datetime.strptime(trade_date, "%Y%m%d")
            return date_part.replace(hour=parsed.hour, minute=parsed.minute, second=parsed.second)
        except ValueError:
            continue
    return None


def load_local_port_bars(ts_code: str, trade_date: str) -> list[MinuteBar]:
    path = TRACK_PATH / f"tushare_minute_price_volume_port_{trade_date}.json"
    payload = read_json(path)
    raw_rows = list(payload.get("daily_bars", [])) + list(payload.get("latest_bars", []))
    rows: list[MinuteBar] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        bar = normalize_bar(row, ts_code)
        if bar["ts_code"] == ts_code:
            rows.append(bar)
    return sorted(rows, key=lambda item: item["time"])


def fetch_live_bars(ts_code: str) -> list[MinuteBar]:
    """当日实时验证走 relay closed 5min bars（Tushare 1min 链路已退役 2026-06）。"""
    result = fetch_relay_kline(ts_code, klt=5, lmt=48)
    if str(result.get("status") or "") != "ok":
        return []
    rows: list[MinuteBar] = []
    for row in result.get("rows", []):
        if not isinstance(row, dict):
            continue
        if "vol" not in row and "volume" in row:
            row = {**row, "vol": row.get("volume")}
        rows.append(normalize_bar(row, ts_code))
    return sorted(rows, key=lambda item: item["time"])


def cutoff_datetime(trade_date: str, phase: str) -> dt.datetime:
    cutoff = PHASE_CUTOFF[phase]
    return dt.datetime.strptime(f"{trade_date} {cutoff}", "%Y%m%d %H:%M:%S")


def bars_until_phase(bars: list[MinuteBar], trade_date: str, phase: str) -> tuple[list[MinuteBar], int]:
    cutoff = cutoff_datetime(trade_date, phase)
    selected: list[MinuteBar] = []
    dropped = 0
    for bar in bars:
        parsed = parse_bar_datetime(bar["time"], trade_date)
        if parsed is None:
            dropped += 1
            continue
        if parsed <= cutoff:
            selected.append(bar)
    return selected, dropped


def numeric_or_zero(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_redball_row_datetime(row: Any, trade_date: str) -> dt.datetime | None:
    if not isinstance(row, list) or not row:
        return None
    text = str(row[0] or "").strip()
    if re.fullmatch(r"\d{2}:\d{2}", text):
        return dt.datetime.strptime(f"{trade_date} {text}:00", "%Y%m%d %H:%M:%S")
    if re.fullmatch(r"\d{2}:\d{2}:\d{2}", text):
        return dt.datetime.strptime(f"{trade_date} {text}", "%Y%m%d %H:%M:%S")
    return None


def redball_row_value(row: list[Any], index: int) -> float:
    if len(row) <= index:
        return 0.0
    return numeric_or_zero(row[index])


def redball_cache_path(ts_code: str, trade_date: str) -> Path:
    stock_id = normalize_ts_code(ts_code).split(".")[0]
    return TRACK_PATH / "kaipanla" / f"redball_{stock_id}_{trade_date}.json"


def read_local_redball_payload(ts_code: str, trade_date: str) -> dict[str, Any] | None:
    path = redball_cache_path(ts_code, trade_date)
    if not path.exists():
        return None
    payload = read_json(path)
    return payload if isinstance(payload, dict) else None


def health_band(score: int) -> str:
    if score >= 70:
        return "strong"
    if score >= 45:
        return "mixed"
    return "weak"


def summarize_redball_payload(
    payload: Mapping[str, Any],
    trade_date: str,
    phase: str,
    source: str,
) -> dict[str, Any]:
    cutoff = cutoff_datetime(trade_date, phase)
    raw_trend = payload.get("trend")
    trend = raw_trend if isinstance(raw_trend, list) else []
    selected_rows: list[list[Any]] = []
    dropped_rows = 0
    for row in trend:
        parsed = parse_redball_row_datetime(row, trade_date)
        if parsed is None:
            dropped_rows += 1
            continue
        if parsed <= cutoff and isinstance(row, list):
            selected_rows.append(row)
    if not selected_rows:
        return {
            "ready": False,
            "status": "empty_before_cutoff",
            "source": source,
            "cutoff_time": PHASE_CUTOFF[phase],
            "raw_trend_rows": len(trend),
            "selected_trend_rows": 0,
            "dropped_trend_rows": dropped_rows,
        }

    last_seen = parse_redball_row_datetime(selected_rows[-1], trade_date)
    age_seconds = None if last_seen is None else int((cutoff - last_seen).total_seconds())
    total_buy = sum(max(0.0, redball_row_value(row, 3)) for row in selected_rows)
    total_sell = sum(abs(min(0.0, redball_row_value(row, 4))) for row in selected_rows)
    total_net = sum(redball_row_value(row, 2) for row in selected_rows)
    denominator = total_buy + total_sell
    buy_pressure_pct = 50.0 if denominator <= 0 else total_buy / denominator * 100.0

    recent_rows = selected_rows[-KPL_REDBALL_RECENT_ROWS:]
    previous_rows = selected_rows[-KPL_REDBALL_RECENT_ROWS * 2:-KPL_REDBALL_RECENT_ROWS]
    recent_net = sum(redball_row_value(row, 2) for row in recent_rows)
    previous_net = sum(redball_row_value(row, 2) for row in previous_rows)
    if recent_net > 0 and recent_net >= previous_net:
        trend_direction = "inflow"
    elif recent_net < 0 and recent_net <= previous_net:
        trend_direction = "outflow"
    elif recent_net > previous_net:
        trend_direction = "outflow_slowing"
    else:
        trend_direction = "mixed"

    score = 0
    if total_net > 50_000_000:
        score += 40
    elif total_net > 0:
        score += 25
    elif total_net > -50_000_000:
        score += 10

    if buy_pressure_pct >= 60.0:
        score += 30
    elif buy_pressure_pct >= 50.0:
        score += 20
    else:
        score += 5

    if trend_direction == "inflow":
        score += 30
    elif trend_direction in {"outflow_slowing", "mixed"}:
        score += 20
    else:
        score += 5

    is_fresh = age_seconds is not None and 0 <= age_seconds <= KPL_REDBALL_FRESHNESS_SECONDS
    return {
        "ready": bool(is_fresh and denominator > 0),
        "status": "ready" if is_fresh and denominator > 0 else "stale_or_empty",
        "source": source,
        "cutoff_time": PHASE_CUTOFF[phase],
        "last_time": "" if last_seen is None else last_seen.strftime("%H:%M"),
        "age_seconds_at_cutoff": age_seconds,
        "raw_trend_rows": len(trend),
        "selected_trend_rows": len(selected_rows),
        "dropped_trend_rows": dropped_rows,
        "net_amount": round(total_net, 2),
        "net_amount_wan": round(total_net / 10_000.0, 1),
        "buy_pressure_pct": round(buy_pressure_pct, 1),
        "recent_net_wan": round(recent_net / 10_000.0, 1),
        "previous_net_wan": round(previous_net / 10_000.0, 1),
        "trend_direction": trend_direction,
        "health_score": min(100, score),
        "health_band": health_band(min(100, score)),
    }


def fetch_kpl_redball_summary(
    ts_code: str,
    trade_date: str,
    phase: str,
    allow_live: bool,
) -> dict[str, Any]:
    live_error: dict[str, str] | None = None
    if allow_live:
        try:
            from kaipanla_client import get_client

            stock_id = normalize_ts_code(ts_code).split(".")[0]
            payload = get_client().get_red_ball(stock_id)
            if isinstance(payload, dict) and payload:
                return summarize_redball_payload(payload, trade_date, phase, "kpl_http_live_redball")
        except Exception as exc:
            live_error = {"type": type(exc).__name__, "message": str(exc)}

    local_payload = read_local_redball_payload(ts_code, trade_date)
    if isinstance(local_payload, dict):
        summary = summarize_redball_payload(local_payload, trade_date, phase, "kpl_local_redball_cache")
        if live_error is not None:
            summary["live_error"] = live_error
        return summary

    result: dict[str, Any] = {
        "ready": False,
        "status": "missing",
        "source": "none",
        "cutoff_time": PHASE_CUTOFF[phase],
    }
    if live_error is not None:
        result["live_error"] = live_error
    return result


def vwap(bars: list[MinuteBar]) -> float | None:
    total_vol = sum(max(0.0, bar["vol"]) for bar in bars)
    if total_vol <= 0:
        return None
    return sum(bar["close"] * max(0.0, bar["vol"]) for bar in bars) / total_vol


def pct_change(start: float, end: float) -> float:
    if start <= 0:
        return 0.0
    return (end - start) / start * 100.0


def normalize_path_likelihoods(raw: Mapping[str, float]) -> dict[str, float]:
    cleaned = {key: max(0.05, float(value)) for key, value in raw.items()}
    total = sum(cleaned.values())
    if total <= 0:
        return {"A": 0.0, "B": 0.0, "C": 0.0}
    rounded = {key: round(value / total, 4) for key, value in cleaned.items()}
    drift = round(1.0 - sum(rounded.values()), 4)
    top_key = max(rounded, key=lambda item: rounded[item])
    rounded[top_key] = round(rounded[top_key] + drift, 4)
    return rounded


def next_phase_after(phase: str) -> str:
    phases = list(PHASE_CUTOFF)
    if phase not in phases:
        return ""
    index = phases.index(phase)
    if index + 1 >= len(phases):
        return "close_review"
    return phases[index + 1]


def forecast_window_for_phase(phase: str) -> str:
    if phase in {"t1005", "t1035"}:
        return "next_30_to_90_minutes"
    if phase == "t1105":
        return "lunch_break_then_next_30_minutes"
    if phase in {"t1335", "t1405"}:
        return "next_30_to_85_minutes"
    if phase == "t1450":
        return "pre_close_10_minutes"
    return "opening_confirmation_window"


def forward_forecast(
    selected: list[MinuteBar],
    spec: TriggerSpec,
    score_a: float,
    score_c: float,
    window_vwap: float | None,
    has_volume: bool,
    phase: str,
    redball_summary: Mapping[str, Any],
) -> dict[str, Any]:
    latest = selected[-1]
    latest_close = latest["close"]
    first_open = selected[0]["open"]
    last_window = selected[-3:] if len(selected) >= 3 else selected
    last_window_return_pct = pct_change(last_window[0]["open"], latest_close)
    opening_return_pct = pct_change(first_open, latest_close)
    high_since_open = max(bar["high"] for bar in selected)
    low_since_open = min(bar["low"] for bar in selected)
    drawdown_from_high_pct = pct_change(high_since_open, latest_close)
    recovery_from_low_pct = pct_change(low_since_open, latest_close)

    raw_a = 0.30 + score_a * 0.70
    raw_b = 0.60
    raw_c = 0.30 + score_c * 0.70
    reasons: list[str] = []

    if window_vwap is not None:
        if latest_close > window_vwap:
            raw_a += 0.18
            raw_c -= 0.08
            reasons.append("latest_above_vwap_supports_A")
        elif latest_close < window_vwap:
            raw_c += 0.16
            raw_a -= 0.06
            reasons.append("latest_below_vwap_pressures_C")

    if last_window_return_pct >= 0.35:
        raw_a += 0.16
        raw_c -= 0.05
        reasons.append("last_window_repair_momentum")
    elif last_window_return_pct <= -0.35:
        raw_c += 0.16
        raw_a -= 0.05
        reasons.append("last_window_downside_momentum")

    support_low = spec.get("support_low")
    resistance_high = spec.get("resistance_high")
    stop_loss = spec.get("stop_loss")
    abort_price = spec.get("abort_price")

    if support_low is not None:
        distance_to_support_pct = pct_change(support_low, latest_close)
        if latest_close >= support_low and 0.0 <= distance_to_support_pct <= 1.0:
            raw_b += 0.16
            reasons.append("near_support_keeps_repair_or_range_live")

    downside_hits: dict[float, tuple[int, float, float, str]] = {}
    if support_low is not None and latest_close < support_low:
        downside_hits[round(support_low, 4)] = (1, 0.24, 0.08, "below_support_keeps_breakdown_risk_high")
    if abort_price is not None and latest_close <= abort_price:
        downside_hits[round(abort_price, 4)] = max(
            downside_hits.get(round(abort_price, 4), (0, 0.0, 0.0, "")),
            (2, 0.18, 0.0, "abort_trigger_area_has_been_touched"),
        )
    if stop_loss is not None and latest_close <= stop_loss:
        downside_hits[round(stop_loss, 4)] = max(
            downside_hits.get(round(stop_loss, 4), (0, 0.0, 0.0, "")),
            (3, 0.28, 0.0, "stop_loss_area_has_been_touched"),
        )
    for _rank, c_weight, b_weight, reason_text in downside_hits.values():
        raw_c += c_weight
        raw_b += b_weight
        reasons.append(reason_text)

    if resistance_high is not None and latest_close >= resistance_high:
        raw_a += 0.24
        reasons.append("above_resistance_keeps_continuation_live")

    if recovery_from_low_pct >= 0.55:
        raw_b += 0.18
        raw_c -= 0.07
        reasons.append("intraday_recovery_from_low_reduces_breakdown_certainty")
    if drawdown_from_high_pct <= -1.0:
        raw_c += 0.12
        reasons.append("drawdown_from_opening_high_warns_against_A")

    if has_volume:
        if score_c > score_a:
            raw_c += 0.10
            reasons.append("volume_confirms_dominant_breakdown_evidence")
        elif score_a > score_c:
            raw_a += 0.10
            reasons.append("volume_confirms_dominant_attack_evidence")
    else:
        raw_a -= 0.06
        raw_c -= 0.06
        raw_b += 0.10
        reasons.append("volume_not_confirmed_keeps_forecast_probabilistic")

    if abs(opening_return_pct) <= 0.35:
        raw_b += 0.10
        reasons.append("opening_range_still_unresolved")

    if bool(redball_summary.get("ready")):
        redball_health = numeric_or_zero(redball_summary.get("health_score"))
        if redball_health >= 70.0:
            raw_a += 0.14
            raw_c -= 0.06
            reasons.append("kpl_redball_health_supports_A")
        elif redball_health <= 35.0:
            raw_c += 0.14
            raw_a -= 0.05
            reasons.append("kpl_redball_health_pressures_C")
        else:
            raw_b += 0.06
            reasons.append("kpl_redball_mixed_keeps_forecast_probabilistic")

    heuristic_probabilities = normalize_path_likelihoods({"A": raw_a, "B": raw_b, "C": raw_c})
    most_likely = max(heuristic_probabilities, key=lambda key: heuristic_probabilities[key])
    top_probability = heuristic_probabilities[most_likely]
    top_share_band = "high" if top_probability >= 0.60 else ("medium" if top_probability >= 0.45 else "low")
    next_phase = next_phase_after(phase)
    invalidation: list[str] = []
    if most_likely == "A":
        invalidation = ["跌回 VWAP 下方并连续两根分钟不能收回", "跌破昨夜剧本支撑/防守位"]
    elif most_likely == "C":
        invalidation = ["重新站回 VWAP 上方并维持 2 根分钟", "缩量回抽支撑位上方且不再创新低"]
    else:
        invalidation = ["放量突破上沿则转 A 概率上升", "跌破防守位且放量则转 C 概率上升"]

    return {
        "heuristic_probabilities": heuristic_probabilities,
        "probability_calibration": "uncalibrated_heuristic_score_normalized_to_1",
        "most_likely_path": most_likely,
        "heuristic_top_share_band": top_share_band,
        "forecast_window": forecast_window_for_phase(phase),
        "next_check_phase": next_phase,
        "features": {
            "opening_return_pct": round(opening_return_pct, 4),
            "last_window_return_pct": round(last_window_return_pct, 4),
            "drawdown_from_high_pct": round(drawdown_from_high_pct, 4),
            "recovery_from_low_pct": round(recovery_from_low_pct, 4),
            "latest_vs_vwap_pct": None if window_vwap is None else round(pct_change(window_vwap, latest_close), 4),
            "volume_gate_ready": has_volume,
            "kpl_redball_ready": bool(redball_summary.get("ready")),
            "kpl_redball_health_score": redball_summary.get("health_score"),
            "kpl_redball_net_wan": redball_summary.get("net_amount_wan"),
            "kpl_redball_buy_pressure_pct": redball_summary.get("buy_pressure_pct"),
            "kpl_redball_trend_direction": redball_summary.get("trend_direction"),
            "kpl_redball_last_time": redball_summary.get("last_time"),
        },
        "reasons": reasons[:6],
        "invalidation_conditions": invalidation,
        "advisory_boundary": "probability_forecast_only_manual_decision_required",
    }


def atr_noise(spec: TriggerSpec, latest_price: float) -> float:
    atr = spec.get("atr_14")
    if atr is not None and atr > 0:
        return max(0.01, atr * math.sqrt(15.0 / 240.0) * 0.5)
    return max(0.01, latest_price * 0.003)


def volume_ready(selected: list[MinuteBar]) -> bool:
    if len(selected) < 5:
        return False
    recent = selected[-5:]
    previous = selected[:-5]
    if not previous:
        return sum(bar["vol"] for bar in recent) > 0
    previous_avg = sum(bar["vol"] for bar in previous) / max(len(previous), 1)
    if previous_avg <= 0:
        return sum(bar["vol"] for bar in recent) > 0
    return sum(bar["vol"] for bar in recent) >= previous_avg * 5.0 * 1.3


def previous_phase_confirmation(trade_date: str, ts_code: str, target: str) -> dict[str, Any]:
    path = TRACK_PATH / "opening_scenario" / trade_date / "snapshot_t0935.json"
    payload = read_json(path)
    rows = payload.get("rows", [])
    if not isinstance(rows, list):
        return {"ready": False, "reason": "t0935_snapshot_invalid", "path": str(path)}
    for row in rows:
        if not isinstance(row, dict) or str(row.get("ts_code")) != ts_code:
            continue
        if target == "A":
            return {
                "ready": float(row.get("score_A") or 0.0) >= 0.5,
                "reason": "t0935_same_direction_confirmed" if float(row.get("score_A") or 0.0) >= 0.5 else "t0935_same_direction_score_low",
                "path": str(path),
                "score": row.get("score_A"),
            }
        if target == "C":
            return {
                "ready": float(row.get("score_C") or 0.0) >= 0.5,
                "reason": "t0935_same_direction_confirmed" if float(row.get("score_C") or 0.0) >= 0.5 else "t0935_same_direction_score_low",
                "path": str(path),
                "score": row.get("score_C"),
            }
    return {"ready": False, "reason": "t0935_snapshot_code_missing", "path": str(path)}


def evaluate_one(
    ts_code: str,
    tactic: Mapping[str, Any],
    bars: list[MinuteBar],
    trade_date: str,
    phase: str,
    redball_summary: Mapping[str, Any],
    prior_context: Mapping[str, Any],
) -> dict[str, Any]:
    spec = build_trigger_spec(tactic)
    runtime_boundary = prior_context.get("runtime_boundary") if isinstance(prior_context.get("runtime_boundary"), dict) else {}
    prior_boundary_evidence: list[dict[str, Any]] = []
    effective_prior_context = prior_context
    if prior_context and runtime_boundary.get("trigger_allowed") is not False:
        prior_boundary_evidence.append({"type": "prior_context_boundary_violation", "ts_code": ts_code})
        effective_prior_context = {}
    report_semantics = tactic.get("report_semantics") if isinstance(tactic.get("report_semantics"), dict) else {}
    position_state = tactic.get("position_state") if isinstance(tactic.get("position_state"), dict) else {}
    execution_rules = tactic.get("execution_rules") if isinstance(tactic.get("execution_rules"), dict) else {}
    forbidden_actions = tactic.get("forbidden_actions") if isinstance(tactic.get("forbidden_actions"), list) else []
    if phase == "t0925":
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "semantic_action": tactic.get("semantic_action"),
            "trade_mode": tactic.get("trade_mode"),
            "position_state": position_state,
            "execution_rules": execution_rules,
            "forbidden_actions": forbidden_actions,
            "report_semantics": report_semantics,
            "scenario": "BASELINE",
            "label": SCENARIO_LABELS["BASELINE"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "phase_t0925_builds_baseline_only",
            "trigger_spec": spec,
            "evidence": prior_boundary_evidence,
            "data_rows": len(bars),
            "kpl_redball": redball_summary,
            "market_intel_prior_context": dict(effective_prior_context),
        }
    selected, dropped_bars = bars_until_phase(bars, trade_date, phase)
    if not selected:
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "semantic_action": tactic.get("semantic_action"),
            "trade_mode": tactic.get("trade_mode"),
            "position_state": position_state,
            "execution_rules": execution_rules,
            "forbidden_actions": forbidden_actions,
            "report_semantics": report_semantics,
            "scenario": "DATA_FETCH_FAIL",
            "label": SCENARIO_LABELS["DATA_FETCH_FAIL"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "minute_bar_time_parse_failed" if dropped_bars else "no_minute_bars_before_phase_cutoff",
            "trigger_spec": spec,
            "evidence": prior_boundary_evidence,
            "data_rows": 0,
            "dropped_bar_count": dropped_bars,
            "kpl_redball": redball_summary,
            "market_intel_prior_context": dict(effective_prior_context),
        }
    latest = selected[-1]
    latest_close = latest["close"]
    if spec["completeness"] == "EMPTY":
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "semantic_action": tactic.get("semantic_action"),
            "trade_mode": tactic.get("trade_mode"),
            "position_state": position_state,
            "execution_rules": execution_rules,
            "forbidden_actions": forbidden_actions,
            "report_semantics": report_semantics,
            "scenario": "INSUFFICIENT_BRIEF",
            "label": SCENARIO_LABELS["INSUFFICIENT_BRIEF"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "brief_trigger_fields_empty",
            "trigger_spec": spec,
            "evidence": prior_boundary_evidence + [{"type": "brief_missing", "missing_fields": spec["missing_fields"]}],
            "data_rows": len(selected),
            "kpl_redball": redball_summary,
            "market_intel_prior_context": dict(effective_prior_context),
        }

    window_vwap = vwap(selected)
    noise = atr_noise(spec, latest_close)
    has_volume = volume_ready(selected)
    score_a = 0.0
    score_c = 0.0
    evidence: list[dict[str, Any]] = []

    resistance_high = spec["resistance_high"]
    if resistance_high is not None and latest_close >= resistance_high + noise:
        score_a += 0.4
        evidence.append({"type": "price_above_resistance", "ref": resistance_high, "actual": latest_close, "noise": round(noise, 4)})
    attack_price = spec["attack_price"]
    if attack_price is not None and latest_close >= attack_price + noise:
        score_a += 0.2
        evidence.append({"type": "attack_price_touched", "ref": attack_price, "actual": latest_close})
    if window_vwap is not None and latest_close > window_vwap:
        score_a += 0.2
        evidence.append({"type": "above_vwap", "ref": round(window_vwap, 4), "actual": latest_close})
    if len(selected) >= 5 and latest_close >= selected[0]["open"]:
        score_a += 0.1
        evidence.append({"type": "opening_window_not_weak", "ref": selected[0]["open"], "actual": latest_close})

    stop_loss = spec["stop_loss"]
    support_low = spec["support_low"]
    if stop_loss is not None and latest_close <= stop_loss - noise:
        score_c += 0.45
        evidence.append({"type": "below_stop_loss", "ref": stop_loss, "actual": latest_close, "noise": round(noise, 4)})
    if support_low is not None and latest_close <= support_low - noise:
        score_c += 0.3
        evidence.append({"type": "below_support", "ref": support_low, "actual": latest_close, "noise": round(noise, 4)})
    abort_price = spec["abort_price"]
    if abort_price is not None and latest_close <= abort_price - noise:
        score_c += 0.2
        evidence.append({"type": "abort_price_touched", "ref": abort_price, "actual": latest_close})
    if window_vwap is not None and latest_close < window_vwap:
        score_c += 0.15
        evidence.append({"type": "below_vwap", "ref": round(window_vwap, 4), "actual": latest_close})

    score_a = min(1.0, round(score_a, 4))
    score_c = min(1.0, round(score_c, 4))
    volume_limited = False
    if not has_volume and max(score_a, score_c) >= 0.6:
        score_a = min(score_a, 0.55)
        score_c = min(score_c, 0.55)
        volume_limited = True
        evidence.append({"type": "volume_gate_not_confirmed", "score_cap": 0.55})

    if score_a >= 0.6 and score_c >= 0.6:
        scenario = "CONFLICT"
        reason = "both_attack_and_breakdown_evidence_present"
    elif score_a >= 0.6:
        scenario = "A"
        reason = "attack_scenario_evidence_passed"
    elif score_c >= 0.6:
        scenario = "C"
        reason = "breakdown_scenario_evidence_passed"
    else:
        scenario = "B"
        reason = "volume_gate_not_confirmed" if volume_limited else "no_direction_reached_confirmation_threshold"

    prior_confirmation: dict[str, Any] = {}
    if phase == "t0945" and scenario in {"A", "C"}:
        prior_confirmation = previous_phase_confirmation(trade_date, ts_code, scenario)
        if not bool(prior_confirmation.get("ready")):
            scenario = "B"
            reason = str(prior_confirmation.get("reason") or "t0935_same_direction_missing")

    forecast = forward_forecast(selected, spec, score_a, score_c, window_vwap, has_volume, phase, redball_summary)
    evidence = prior_boundary_evidence + evidence
    prior_reasons: list[str] = []
    if str(effective_prior_context.get("late_structure_prior") or "") == "late_acceleration":
        prior_reasons.append("prior_late_acceleration_supports_ranking_only")
    if float(effective_prior_context.get("dragon_tiger_strength") or 0.0) > 0:
        prior_reasons.append("prior_dragon_tiger_positive_supports_ranking_only")
    ranking_bonus = 0.0
    if str(effective_prior_context.get("late_structure_prior") or "") == "late_acceleration":
        ranking_bonus += 0.03
    if float(effective_prior_context.get("dragon_tiger_strength") or 0.0) > 0:
        ranking_bonus += 0.02
    ranking_bonus = round(ranking_bonus, 4)

    return {
        "ts_code": ts_code,
        "name": str(tactic.get("name") or ""),
        "semantic_action": tactic.get("semantic_action"),
        "trade_mode": tactic.get("trade_mode"),
        "position_state": position_state,
        "execution_rules": execution_rules,
        "forbidden_actions": forbidden_actions,
        "report_semantics": report_semantics,
        "scenario": scenario,
        "label": SCENARIO_LABELS[scenario],
        "score_A": score_a,
        "score_C": score_c,
        "reason": reason,
        "trigger_spec": spec,
        "evidence": evidence,
        "data_rows": len(selected),
        "dropped_bar_count": dropped_bars,
        "volume_gate_ready": has_volume,
        "prior_confirmation": prior_confirmation,
        "forward_forecast": forecast,
        "latest_bar": latest,
        "vwap": None if window_vwap is None else round(window_vwap, 4),
        "kpl_redball": redball_summary,
        "market_intel_prior_context": dict(effective_prior_context),
        "ranking_bonus": ranking_bonus,
        "ranking_reasons": prior_reasons,
    }


def validate_no_forbidden_values(payload: Any) -> None:
    if isinstance(payload, dict):
        payload = {key: value for key, value in payload.items() if key != "forbidden_outputs"}
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    hits = [value for value in FORBIDDEN_OUTPUT_VALUES if value in text]
    if hits:
        raise AssertionError(f"forbidden output values found: {hits}")


def render_markdown(report: dict[str, Any]) -> str:
    title = "盘中 A/B/C 剧本前瞻" if str(report["phase"]) not in {"t0925", "t0935", "t0945"} else "开盘 A/B/C 剧本验证"
    lines = [
        f"# {title} {report['date']} {report['phase']}",
        "",
        f"- 剧本来源：`{report['brief_path']}`",
        f"- 剧本日期：`{report['brief_date']}`，验证日期：`{report['date']}`",
        f"- 命名约定：`{report['brief_naming_convention']}`",
        f"- 生成时间：`{report['generated_at']}`",
        "- 边界：只读观察；不接交易主链、不接 AI Gate、不输出自动交易动作。",
        "",
        "## 最新持仓名单覆盖",
        "",
    ]
    coverage = report.get("manual_position_coverage") if isinstance(report.get("manual_position_coverage"), dict) else {}
    if coverage:
        lines.append(
            f"- 真实持仓快照：count=`{coverage.get('count')}` covered=`{coverage.get('covered_count')}` "
            f"uncovered=`{coverage.get('uncovered_count')}`"
        )
        uncovered_codes = coverage.get("uncovered_codes") if isinstance(coverage.get("uncovered_codes"), list) else []
        if uncovered_codes:
            lines.append(f"- 缺 Gemini 剧本覆盖：`{', '.join(str(code) for code in uncovered_codes)}`")
        lines.append("")
    market_coverage = report.get("market_watch_coverage") if isinstance(report.get("market_watch_coverage"), dict) else {}
    if market_coverage:
        families = market_coverage.get("source_family_counts") if isinstance(market_coverage.get("source_family_counts"), dict) else {}
        lines.append(
            f"- 市场观察池：count=`{market_coverage.get('count')}` coded=`{market_coverage.get('coded_count')}` "
            f"post_close_only=`{market_coverage.get('post_close_only_count')}` families=`{families}`"
        )
        lines.append("")
    lines.extend([
        "## 持仓剧本状态",
        "",
    ])
    for row in report["rows"]:
        lines.append(f"### {row['ts_code']} {row.get('name') or ''}".strip())
        lines.append(f"- 场景：`{row['scenario']}` {row['label']}")
        if row.get("semantic_action") or row.get("trade_mode"):
            lines.append(
                f"- Gemini语义：semantic_action=`{row.get('semantic_action') or '-'}` "
                f"trade_mode=`{row.get('trade_mode') or '-'}`"
            )
        lines.append(f"- 分数：A=`{row['score_A']}` C=`{row['score_C']}`")
        forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
        if forecast:
            probabilities = (
                forecast.get("heuristic_probabilities")
                if isinstance(forecast.get("heuristic_probabilities"), dict)
                else {}
            )
            lines.append(
                f"- 前瞻启发式概率：A=`{probabilities.get('A')}` B=`{probabilities.get('B')}` "
                f"C=`{probabilities.get('C')}` most=`{forecast.get('most_likely_path')}` "
                f"dominance=`{forecast.get('heuristic_top_share_band')}` "
                f"calibration=`{forecast.get('probability_calibration')}`"
            )
            invalidation = forecast.get("invalidation_conditions")
            if isinstance(invalidation, list) and invalidation:
                lines.append(f"- 推翻条件：{'；'.join(str(item) for item in invalidation[:2])}")
        lines.append(f"- 原因：{row['reason']}")
        lines.append(f"- 分钟样本：`{row['data_rows']}`")
        source = report.get("data_sources", {}).get(row["ts_code"], {})
        if source:
            lines.append(
                f"- 数据源：`{source.get('source')}` raw=`{source.get('raw_bar_count')}` "
                f"selected=`{source.get('selected_bar_count')}` dropped=`{source.get('dropped_bar_count')}`"
            )
        redball = row.get("kpl_redball") if isinstance(row.get("kpl_redball"), dict) else {}
        if redball:
            lines.append(
                f"- KPL红球：ready=`{redball.get('ready')}` status=`{redball.get('status')}` "
                f"health=`{redball.get('health_score')}` net_wan=`{redball.get('net_amount_wan')}` "
                f"buy_pressure=`{redball.get('buy_pressure_pct')}` last=`{redball.get('last_time')}`"
            )
        prior_context = row.get("market_intel_prior_context") if isinstance(row.get("market_intel_prior_context"), dict) else {}
        if prior_context:
            lines.append(
                f"- MarketIntel先验：trust=`{prior_context.get('trust_level')}` "
                f"age=`{prior_context.get('prior_age_days')}` "
                f"late=`{prior_context.get('late_structure_prior') or '-'}` "
                f"dragon_tiger=`{prior_context.get('dragon_tiger_strength') or 0.0:.0f}` "
                f"ranking_bonus=`{row.get('ranking_bonus') or 0.0}`"
            )
            if row.get("ranking_reasons"):
                lines.append(f"- 先验说明：{'；'.join(str(item) for item in row['ranking_reasons'])}")
        if row.get("latest_bar"):
            bar = row["latest_bar"]
            lines.append(f"- 最新分钟：`{bar['time']}` close=`{bar['close']}` vwap=`{row.get('vwap')}`")
        missing = row.get("trigger_spec", {}).get("missing_fields", [])
        if missing:
            lines.append(f"- 剧本缺口：`{', '.join(missing)}`")
        if row.get("evidence"):
            evidence_text = "; ".join(str(item.get("type")) for item in row["evidence"][:4])
            lines.append(f"- 证据：{evidence_text}")
        lines.append("")
    return "\n".join(lines)


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    trade_date = normalize_date(args.date)
    today = dt.datetime.now().strftime("%Y%m%d")
    if bool(args.fetch_live) and trade_date != today:
        raise ValueError(f"--fetch-live only supports today's date: trade_date={trade_date} today={today}")
    if dt.datetime.now() < cutoff_datetime(trade_date, str(args.phase)) - dt.timedelta(seconds=30):
        raise RuntimeError(f"phase run is too early for {trade_date} {args.phase}")
    brief_path = latest_brief_path(trade_date, str(args.brief_date or ""))
    brief = read_json(brief_path)
    tactics_payload = brief.get("tactics") if isinstance(brief.get("tactics"), dict) else {}
    position_tactics = tactics_payload.get("position_tactics") if isinstance(tactics_payload.get("position_tactics"), dict) else {}
    new_stock_tactics = tactics_payload.get("new_stock_tactics") if isinstance(tactics_payload.get("new_stock_tactics"), dict) else {}
    tactics = dict(position_tactics)
    tactics.update({code: tactic for code, tactic in new_stock_tactics.items() if code not in tactics})
    if not isinstance(tactics, dict) or not tactics:
        raise ValueError(f"brief has no tactics for opening scenario: {brief_path}")

    rows: list[dict[str, Any]] = []
    data_sources: dict[str, dict[str, Any]] = {}
    manual_items = load_manual_position_universe(BASE_PATH, trade_date)
    market_items = load_market_watch_universe(BASE_PATH, trade_date)
    market_intel_prior = load_market_intel_prior_context(BASE_PATH, trade_date) if str(args.prior_context_mode) == "with_prior" else {}
    manual_codes = {str(item.get("ts_code") or "") for item in manual_items}
    selected_tactics = tactics
    selected_tactic_codes = {normalize_ts_code(code) for code in selected_tactics}
    manual_only_tactic_codes = selected_tactic_codes & manual_codes
    tactic_codes = {normalize_ts_code(code) for code in selected_tactics}
    for raw_code, tactic in sorted(selected_tactics.items()):
        if not isinstance(tactic, dict):
            continue
        ts_code = normalize_ts_code(raw_code)
        enriched_tactic = dict(tactic)
        enriched_tactic["name"] = brief_stock_name(brief, ts_code, tactic)
        bars = load_local_port_bars(ts_code, trade_date)
        source = "local_tushare_port"
        if not bars and bool(args.fetch_live):
            bars = fetch_live_bars(ts_code)
            source = "relay_closed_5min_live"
        redball_summary = fetch_kpl_redball_summary(
            ts_code,
            trade_date,
            str(args.phase),
            bool(args.fetch_live) and trade_date == today,
        )
        row = evaluate_one(
            ts_code,
            enriched_tactic,
            bars,
            trade_date,
            str(args.phase),
            redball_summary,
            market_intel_prior.get(ts_code, {}),
        )
        data_sources[ts_code] = {
            "source": source if bars else "missing",
            "raw_bar_count": len(bars),
            "selected_bar_count": row.get("data_rows", 0),
            "dropped_bar_count": row.get("dropped_bar_count", 0),
            "status": "ready" if row.get("data_rows", 0) else "missing_or_unusable",
            "kpl_redball_source": redball_summary.get("source"),
            "kpl_redball_status": redball_summary.get("status"),
            "kpl_redball_ready": redball_summary.get("ready"),
        }
        rows.append(row)
    for item in manual_items:
        ts_code = str(item.get("ts_code") or "")
        if not ts_code or ts_code in tactic_codes:
            continue
        enriched_tactic = {"name": str(item.get("name") or ts_code)}
        bars = load_local_port_bars(ts_code, trade_date)
        source = "local_tushare_port"
        if not bars and bool(args.fetch_live):
            bars = fetch_live_bars(ts_code)
            source = "relay_closed_5min_live"
        redball_summary = fetch_kpl_redball_summary(
            ts_code,
            trade_date,
            str(args.phase),
            bool(args.fetch_live) and trade_date == today,
        )
        row = evaluate_one(
            ts_code,
            enriched_tactic,
            bars,
            trade_date,
            str(args.phase),
            redball_summary,
            market_intel_prior.get(ts_code, {}),
        )
        row["manual_position_snapshot_missing_script"] = True
        row["source_family"] = "manual_position_snapshot"
        row["source_path"] = str(item.get("source_path") or "")
        data_sources[ts_code] = {
            "source": source if bars else "missing",
            "raw_bar_count": len(bars),
            "selected_bar_count": row.get("data_rows", 0),
            "dropped_bar_count": row.get("dropped_bar_count", 0),
            "status": "ready" if row.get("data_rows", 0) else "missing_or_unusable",
            "kpl_redball_source": redball_summary.get("source"),
            "kpl_redball_status": redball_summary.get("status"),
            "kpl_redball_ready": redball_summary.get("ready"),
        }
        rows.append(row)

    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "date": trade_date,
        "brief_date": re.search(r"(\d{8})", brief_path.name).group(1),
        "brief_naming_convention": BRIEF_NAMING_CONVENTION,
        "brief_targets_next_open_day": True,
        "phase": str(args.phase),
        "cutoff_time": PHASE_CUTOFF[str(args.phase)],
        "brief_path": str(brief_path),
        "evidence_only": True,
        "manual_decision_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "forbidden_outputs_checked": True,
        "manual_position_coverage": {
            "source_family": "manual_position_snapshot",
            "read_only": True,
            "manual_decision_only": True,
            "count": len(manual_items),
            "covered_count": len(manual_only_tactic_codes),
            "uncovered_count": len(manual_codes - selected_tactic_codes),
            "uncovered_codes": sorted(manual_codes - tactic_codes),
            "scope": "all_gemini_tactics",
            "non_manual_tactic_count": len(selected_tactic_codes - manual_codes),
        },
        "market_watch_coverage": {
            "read_only": True,
            "manual_decision_only": True,
            "count": len(market_items),
            "coded_count": sum(1 for item in market_items if bool(item.get("ts_code"))),
            "post_close_only_count": sum(1 for item in market_items if bool(item.get("post_close_evaluation_only"))),
            "source_family_counts": {
                family: sum(1 for item in market_items if str(item.get("source_family") or "") == family)
                for family in sorted({str(item.get("source_family") or "") for item in market_items})
            },
        },
        "data_sources": data_sources,
        "market_intel_prior_context_enabled": str(args.prior_context_mode) == "with_prior",
        "prior_context_mode": str(args.prior_context_mode),
        "rows": sorted(
            rows,
            key=lambda row: (
                float(row.get("ranking_bonus") or 0.0),
                float(row.get("score_A") or 0.0),
                -float(row.get("score_C") or 0.0),
            ),
            reverse=True,
        ),
    }
    validate_no_forbidden_values(report)
    return report


def output_paths(trade_date: str, phase: str) -> dict[str, Path]:
    return {
        "json": TRACK_PATH / "opening_scenario" / f"opening_scenario_{trade_date}_{phase}.json",
        "latest": TRACK_PATH / "opening_scenario" / "opening_scenario_latest.json",
        "snapshot": TRACK_PATH / "opening_scenario" / trade_date / f"snapshot_{phase}.json",
        "md": OUTPUT_PATH / "opening_scenario" / f"opening_scenario_{trade_date}_{phase}.md",
    }


def mode_output_paths(trade_date: str, phase: str, prior_context_mode: str) -> dict[str, Path]:
    suffix = f"{phase}_{prior_context_mode}"
    return {
        "json": TRACK_PATH / "opening_scenario" / f"opening_scenario_{trade_date}_{suffix}.json",
        "snapshot": TRACK_PATH / "opening_scenario" / trade_date / f"snapshot_{suffix}.json",
        "md": OUTPUT_PATH / "opening_scenario" / f"opening_scenario_{trade_date}_{suffix}.md",
    }


def write_outputs(report: dict[str, Any]) -> dict[str, str]:
    prior_context_mode = str(report.get("prior_context_mode") or "with_prior")
    if prior_context_mode == "with_prior":
        paths = output_paths(str(report["date"]), str(report["phase"]))
    else:
        paths = mode_output_paths(str(report["date"]), str(report["phase"]), prior_context_mode)
    write_json(paths["json"], report)
    if "latest" in paths:
        write_json(paths["latest"], report)
    write_json(paths["snapshot"], report)
    atomic_write_text(paths["md"], render_markdown(report))
    return {key: str(path) for key, path in paths.items()}


def compare_output_path(trade_date: str, phase: str) -> Path:
    return TRACK_PATH / "opening_scenario" / f"opening_scenario_compare_{trade_date}_{phase}.json"


def build_compare_payload(with_prior: dict[str, Any], without_prior: dict[str, Any], outputs: dict[str, str]) -> dict[str, Any]:
    with_rows = {str(row.get("ts_code") or ""): row for row in with_prior.get("rows", []) if isinstance(row, dict)}
    without_rows = {str(row.get("ts_code") or ""): row for row in without_prior.get("rows", []) if isinstance(row, dict)}
    compared_rows: list[dict[str, Any]] = []
    for ts_code in sorted(set(with_rows) | set(without_rows)):
        with_row = with_rows.get(ts_code, {})
        without_row = without_rows.get(ts_code, {})
        compared_rows.append(
            {
                "ts_code": ts_code,
                "name": with_row.get("name") or without_row.get("name") or "",
                "with_prior_ranking_bonus": with_row.get("ranking_bonus"),
                "without_prior_ranking_bonus": without_row.get("ranking_bonus"),
                "with_prior_ranking_reasons": with_row.get("ranking_reasons"),
                "without_prior_ranking_reasons": without_row.get("ranking_reasons"),
                "with_prior_scenario": with_row.get("scenario"),
                "without_prior_scenario": without_row.get("scenario"),
                "with_prior_score_A": with_row.get("score_A"),
                "without_prior_score_A": without_row.get("score_A"),
                "with_prior_score_C": with_row.get("score_C"),
                "without_prior_score_C": without_row.get("score_C"),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "date": with_prior.get("date") or without_prior.get("date"),
        "phase": with_prior.get("phase") or without_prior.get("phase"),
        "mode": "prior_context_compare",
        "comparison_scope": "ranking_and_explanation_only",
        "with_prior_path": outputs.get("with_prior_json", ""),
        "without_prior_path": outputs.get("without_prior_json", ""),
        "rows": compared_rows,
    }


def display_date(value: Any) -> str:
    text = str(value or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def display_phase(value: Any) -> str:
    text = str(value or "")
    if re.fullmatch(r"t\d{4}", text):
        return f"{text[1:3]}:{text[3:5]}"
    return text


def display_price(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{number:.2f}"


def display_probability(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{number * 100:.0f}%"


def display_reason(value: Any) -> str:
    text = str(value or "")
    return REASON_LABELS.get(text, FORECAST_REASON_LABELS.get(text, text.replace("_", " ")))


def display_path(value: Any) -> str:
    text = str(value or "")
    return PATH_LABELS.get(text, text or "-")


def brief_stock_name(brief: Mapping[str, Any], ts_code: str, tactic: Mapping[str, Any]) -> str:
    tactic_name = tactic.get("name")
    if tactic_name:
        return str(tactic_name)
    rich_analysis = brief.get("rich_analysis")
    if isinstance(rich_analysis, dict):
        rich_item = rich_analysis.get(ts_code)
        if isinstance(rich_item, dict) and rich_item.get("stock_name"):
            return str(rich_item["stock_name"])
    fundamentals = brief.get("fundamentals")
    if isinstance(fundamentals, dict):
        fundamental_item = fundamentals.get(ts_code)
        if isinstance(fundamental_item, dict) and fundamental_item.get("name"):
            return str(fundamental_item["name"])
    return ""


def concise_file_path(path_text: str) -> str:
    if not path_text:
        return ""
    return Path(path_text).name


def display_redball_direction(value: Any) -> str:
    text = str(value or "")
    return {
        "inflow": "近端流入",
        "outflow": "近端流出",
        "outflow_slowing": "流出放缓",
        "mixed": "分歧",
    }.get(text, text or "-")


def display_redball_money(value: Any) -> str:
    amount = numeric_or_zero(value)
    label = "净入" if amount >= 0 else "净出"
    return f"{label}{abs(amount):.1f}万"


def display_redball_line(row: Mapping[str, Any]) -> str:
    redball = row.get("kpl_redball") if isinstance(row.get("kpl_redball"), dict) else {}
    if not redball:
        return "未接入"
    if not bool(redball.get("ready")):
        return f"未参与前瞻（{redball.get('status') or '不可用'}）"
    return (
        f"健康度 {redball.get('health_score')}；"
        f"{display_redball_money(redball.get('net_amount_wan'))}；"
        f"买压 {numeric_or_zero(redball.get('buy_pressure_pct')):.1f}%；"
        f"{display_redball_direction(redball.get('trend_direction'))}；"
        f"{redball.get('last_time') or '-'}"
    )


def row_push_line(row: Mapping[str, Any]) -> str:
    forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
    probabilities = (
        forecast.get("heuristic_probabilities")
        if isinstance(forecast.get("heuristic_probabilities"), dict)
        else {}
    )
    latest = row.get("latest_bar") if isinstance(row.get("latest_bar"), dict) else {}
    trigger_spec = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
    most_likely = forecast.get("most_likely_path") or row.get("scenario")
    invalidation = forecast.get("invalidation_conditions")
    reasons = forecast.get("reasons") if isinstance(forecast.get("reasons"), list) else []
    reason_texts = [display_reason(item) for item in reasons[:2]]
    if not reason_texts:
        reason_texts = [display_reason(row.get("reason"))]
    probability_text = "-"
    if probabilities:
        probability_text = (
            f"修复 {display_probability(probabilities.get('A'))} / "
            f"未确认 {display_probability(probabilities.get('B'))} / "
            f"破裂 {display_probability(probabilities.get('C'))}"
        )
    observation_text = ""
    if isinstance(invalidation, list) and invalidation:
        observation_text = str(invalidation[0])
    else:
        observation_text = str(trigger_spec.get("watching_trigger") or "继续等下一检查点确认")

    header = f"{row.get('ts_code')}"
    if row.get("name"):
        header = f"{header} {row.get('name')}"
    prices = (
        f"最新 {display_price(latest.get('close'))} / "
        f"VWAP {display_price(row.get('vwap'))} / "
        f"支撑 {display_price(trigger_spec.get('support_low'))} / "
        f"防守 {display_price(trigger_spec.get('abort_price') or trigger_spec.get('stop_loss'))}"
    )
    return "\n".join(
        [
            f"### {header}",
            f"- 判断：{display_path(row.get('scenario'))} -> {display_path(most_likely)}",
            f"- 价格：{prices}",
            f"- 红球：{display_redball_line(row)}",
            f"- 概率：{probability_text}",
            f"- 原因：{'；'.join(reason_texts)}",
            f"- 观察：{observation_text}",
        ]
    )


def is_risk_push_row(row: Mapping[str, Any]) -> bool:
    return row.get("scenario") in {"C", "CONFLICT"} or (
        isinstance(row.get("forward_forecast"), dict)
        and row["forward_forecast"].get("most_likely_path") == "C"
    )


def bullish_push_category(row: Mapping[str, Any]) -> str | None:
    forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
    probabilities = forecast.get("heuristic_probabilities") if isinstance(forecast.get("heuristic_probabilities"), dict) else {}
    evidence = row.get("evidence") if isinstance(row.get("evidence"), list) else []
    evidence_types = {str(item.get("type")) for item in evidence if isinstance(item, dict)}
    reasons = forecast.get("reasons") if isinstance(forecast.get("reasons"), list) else []
    redball = row.get("kpl_redball") if isinstance(row.get("kpl_redball"), dict) else {}
    strong_signals = 0
    for signal in ("price_above_resistance", "attack_price_touched", "above_vwap"):
        if signal in evidence_types:
            strong_signals += 1
    if float(redball.get("health_score") or 0.0) >= 70:
        strong_signals += 1
    for reason in (
        "last_window_repair_momentum",
        "kpl_redball_health_supports_A",
        "latest_above_vwap_supports_A",
        "volume_confirms_dominant_attack_evidence",
    ):
        if reason in [str(item) for item in reasons]:
            strong_signals += 1
    if row.get("scenario") == "A":
        return "realization"
    repair_score_ok = float(row.get("score_A") or 0.0) >= 0.55
    repair_probability_ok = float(probabilities.get("A") or 0.0) >= 0.56
    strong_repair_ok = float(probabilities.get("A") or 0.0) >= 0.50 and strong_signals >= 4
    if (
        row.get("scenario") == "B"
        and forecast.get("most_likely_path") == "A"
        and strong_signals >= 3
        and (repair_score_ok or repair_probability_ok or strong_repair_ok)
    ):
        return "repair"
    return None


def select_push_rows(report: dict[str, Any], push_policy: str) -> list[dict[str, Any]]:
    rows = [row for row in report.get("rows", []) if isinstance(row, dict)]
    if push_policy == "critical":
        return [row for row in rows if is_risk_push_row(row)]
    if push_policy == "balanced":
        return [row for row in rows if is_risk_push_row(row) or bullish_push_category(row) is not None]
    return rows


def apply_state_machine_filter(
    rows: list[dict[str, Any]],
    state: dict[str, Any],
    *,
    source: str = "opening_scenario_validator",
) -> list[dict[str, Any]]:
    """Drop rows whose current state has already been pushed today.

    Annotates each kept row with ``alert_state`` so the caller can render the
    push level / evidence band without re-scoring. Mutates ``state`` so the
    next caller in the same run inherits the updated transitions.
    """
    kept: list[dict[str, Any]] = []
    for row in rows:
        ts_code = str(row.get("ts_code") or "")
        if not ts_code:
            continue
        next_state = alert_state.classify_validator_next_state(row)
        if next_state == alert_state.STATE_NONE:
            continue
        score, band = alert_state.score_validator_row(row)
        decision = alert_state.evaluate_transition(
            state,
            ts_code,
            next_state,
            source=source,
            event=f"validator_{next_state}",
            evidence_score=score,
            evidence_band=band,
        )
        if decision["push"]:
            row["alert_state"] = decision
            kept.append(row)
    return kept


def push_report(report: dict[str, Any], outputs: dict[str, str], push_policy: str) -> dict[str, Any]:
    rows = select_push_rows(report, push_policy)
    if push_policy == "critical":
        if not rows:
            return {"attempted": False, "ok": True, "reason": "no_critical_scenario"}
    elif push_policy == "balanced":
        if not rows:
            return {"attempted": False, "ok": True, "reason": "no_balanced_scenario"}

    trade_date = str(report.get("date") or "")
    state = alert_state.load_alert_state(trade_date) if trade_date else alert_state._empty_state("")
    filtered = apply_state_machine_filter(rows, state)
    if not filtered:
        if trade_date:
            alert_state.save_alert_state(state, writer="opening_scenario_validator")
        return {
            "attempted": False,
            "ok": True,
            "reason": "no_state_upgrade",
            "policy": push_policy,
        }
    rows = filtered

    if push_policy == "critical":
        title = "Gemini剧本前瞻：破裂风险"
        sender = urgent_push_wechat
    elif push_policy == "balanced":
        has_risk = any(is_risk_push_row(row) for row in rows)
        has_bullish = any(bullish_push_category(row) is not None for row in rows)
        if has_risk and has_bullish:
            title = "Gemini剧本前瞻：风险与兑现"
            sender = urgent_push_wechat
        elif has_risk:
            title = "Gemini剧本前瞻：破裂风险"
            sender = urgent_push_wechat
        else:
            title = "Gemini剧本前瞻：剧本兑现/修复"
            sender = push_wechat
    else:
        title = "Gemini剧本校验"
        sender = push_wechat

    lines = [
        f"日期：{display_date(report.get('date'))}",
        f"检查点：{display_phase(report.get('phase'))} | 剧本：{display_date(report.get('brief_date'))}",
        "边界：只读观察，不自动交易",
        "",
    ]
    for row in rows:
        lines.extend([row_push_line(row), ""])
    if outputs.get("md"):
        lines.append(f"报告：{concise_file_path(outputs['md'])}")
    content = "\n".join(lines)
    validate_no_forbidden_values({"title": title, "content": content})
    ok = bool(sender(title, content, module="GeminiScenario"))
    if ok and trade_date:
        for row in rows:
            decision = row.get("alert_state") if isinstance(row.get("alert_state"), dict) else {}
            alert_state.mark_transition_pushed(
                state,
                str(row.get("ts_code") or ""),
                str(decision.get("state") or ""),
            )
        alert_state.save_alert_state(state, writer="opening_scenario_validator")
    elif trade_date:
        alert_state.save_alert_state(state, writer="opening_scenario_validator")
    return {
        "attempted": True,
        "ok": ok,
        "reason": "sent" if ok else "send_failed",
        "policy": push_policy,
        "state_transitions": [
            {"ts_code": row.get("ts_code"), **row.get("alert_state", {})} for row in rows
        ],
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    try:
        if bool(args.compare_prior_context):
            compare_args_with = argparse.Namespace(**{**vars(args), "compare_prior_context": False, "prior_context_mode": "with_prior"})
            compare_args_without = argparse.Namespace(**{**vars(args), "compare_prior_context": False, "prior_context_mode": "without_prior"})
            with_prior_report = build_report(compare_args_with)
            without_prior_report = build_report(compare_args_without)
            outputs: dict[str, str] = {}
            if bool(args.write):
                outputs["with_prior_json"] = write_outputs(with_prior_report)["json"]
                outputs["without_prior_json"] = write_outputs(without_prior_report)["json"]
                compare_payload = build_compare_payload(with_prior_report, without_prior_report, outputs)
                compare_path = compare_output_path(str(compare_payload["date"]), str(compare_payload["phase"]))
                write_json(compare_path, compare_payload)
                outputs["compare_json"] = str(compare_path)
            print(json.dumps({"ok": True, "rows": len(with_prior_report["rows"]), "outputs": outputs}, ensure_ascii=False, sort_keys=True))
            write_task_status(
                "success",
                f"built opening scenario compare report for {with_prior_report['date']} {with_prior_report['phase']}",
                date=str(with_prior_report["date"]),
                phase=str(with_prior_report["phase"]),
                prior_compare=True,
            )
            return 0
        report = build_report(args)
        outputs: dict[str, str] = {}
        if bool(args.write):
            outputs = write_outputs(report)
        push_result = {"attempted": False, "ok": True, "reason": "push_disabled"}
        if bool(args.push):
            push_result = push_report(report, outputs, str(args.push_policy))
            report["push_result"] = push_result
            if bool(args.write):
                outputs = write_outputs(report)
            if bool(push_result.get("attempted")) and not bool(push_result.get("ok")):
                raise RuntimeError(f"opening scenario push failed: {push_result.get('reason')}")
        print(json.dumps({"ok": True, "rows": len(report["rows"]), "outputs": outputs}, ensure_ascii=False, sort_keys=True))
        write_task_status(
            "success",
            f"built opening scenario validator for {report['date']} {report['phase']}",
            date=str(report["date"]),
            phase=str(report["phase"]),
            push=push_result,
        )
        return 0
    except Exception as exc:
        write_task_status("failed", str(exc))
        raise


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
