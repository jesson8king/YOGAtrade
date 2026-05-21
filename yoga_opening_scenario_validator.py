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

from jaeger_core import get_tushare_pro, push_wechat, urgent_push_wechat
from yoga_runtime import write_task_status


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
FORBIDDEN_OUTPUT_VALUES = ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT")
BRIEF_NAMING_CONVENTION = "brief_date_equals_generation_day_and_targets_next_open_day"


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
    parser.add_argument("--push-policy", choices=("critical", "summary"), default="summary")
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
        r"(\d+(?:\.\d+)?)\s*(?:元|价|位|收盘|颈线|关口|低点|高点|上影线|防线|铁顶)",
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
        "abort_price": text_price(abort_trigger),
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
    pro = get_tushare_pro()
    dataframe = pro.rt_min_daily(ts_code=ts_code, freq="1MIN")
    if dataframe is None or bool(getattr(dataframe, "empty", True)):
        return []
    rows: list[MinuteBar] = []
    for row in dataframe.to_dict(orient="records"):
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


def evaluate_one(ts_code: str, tactic: Mapping[str, Any], bars: list[MinuteBar], trade_date: str, phase: str) -> dict[str, Any]:
    spec = build_trigger_spec(tactic)
    if phase == "t0925":
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "scenario": "BASELINE",
            "label": SCENARIO_LABELS["BASELINE"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "phase_t0925_builds_baseline_only",
            "trigger_spec": spec,
            "evidence": [],
            "data_rows": len(bars),
        }
    selected, dropped_bars = bars_until_phase(bars, trade_date, phase)
    if not selected:
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "scenario": "DATA_FETCH_FAIL",
            "label": SCENARIO_LABELS["DATA_FETCH_FAIL"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "minute_bar_time_parse_failed" if dropped_bars else "no_minute_bars_before_phase_cutoff",
            "trigger_spec": spec,
            "evidence": [],
            "data_rows": 0,
            "dropped_bar_count": dropped_bars,
        }
    latest = selected[-1]
    latest_close = latest["close"]
    if spec["completeness"] == "EMPTY":
        return {
            "ts_code": ts_code,
            "name": str(tactic.get("name") or ""),
            "scenario": "INSUFFICIENT_BRIEF",
            "label": SCENARIO_LABELS["INSUFFICIENT_BRIEF"],
            "score_A": 0.0,
            "score_C": 0.0,
            "reason": "brief_trigger_fields_empty",
            "trigger_spec": spec,
            "evidence": [{"type": "brief_missing", "missing_fields": spec["missing_fields"]}],
            "data_rows": len(selected),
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

    forecast = forward_forecast(selected, spec, score_a, score_c, window_vwap, has_volume, phase)

    return {
        "ts_code": ts_code,
        "name": str(tactic.get("name") or ""),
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
        "## 持仓剧本状态",
        "",
    ]
    for row in report["rows"]:
        lines.append(f"### {row['ts_code']} {row.get('name') or ''}".strip())
        lines.append(f"- 场景：`{row['scenario']}` {row['label']}")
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
    tactics = brief.get("tactics", {}).get("position_tactics", {})
    if not isinstance(tactics, dict) or not tactics:
        raise ValueError(f"brief has no tactics.position_tactics: {brief_path}")

    rows: list[dict[str, Any]] = []
    data_sources: dict[str, dict[str, Any]] = {}
    for raw_code, tactic in sorted(tactics.items()):
        if not isinstance(tactic, dict):
            continue
        ts_code = normalize_ts_code(raw_code)
        bars = load_local_port_bars(ts_code, trade_date)
        source = "local_tushare_port"
        if not bars and bool(args.fetch_live):
            bars = fetch_live_bars(ts_code)
            source = "tushare_rt_min_daily_live"
        row = evaluate_one(ts_code, tactic, bars, trade_date, str(args.phase))
        data_sources[ts_code] = {
            "source": source if bars else "missing",
            "raw_bar_count": len(bars),
            "selected_bar_count": row.get("data_rows", 0),
            "dropped_bar_count": row.get("dropped_bar_count", 0),
            "status": "ready" if row.get("data_rows", 0) else "missing_or_unusable",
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
        "data_sources": data_sources,
        "rows": rows,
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


def write_outputs(report: dict[str, Any]) -> dict[str, str]:
    paths = output_paths(str(report["date"]), str(report["phase"]))
    write_json(paths["json"], report)
    write_json(paths["latest"], report)
    write_json(paths["snapshot"], report)
    atomic_write_text(paths["md"], render_markdown(report))
    return {key: str(path) for key, path in paths.items()}


def row_push_line(row: Mapping[str, Any]) -> str:
    score_a = row.get("score_A")
    score_c = row.get("score_C")
    forecast = row.get("forward_forecast") if isinstance(row.get("forward_forecast"), dict) else {}
    probabilities = (
        forecast.get("heuristic_probabilities")
        if isinstance(forecast.get("heuristic_probabilities"), dict)
        else {}
    )
    forecast_text = ""
    if probabilities:
        forecast_text = (
            f" heuristic_P(A/B/C)={probabilities.get('A')}/{probabilities.get('B')}/{probabilities.get('C')}"
            f" most={forecast.get('most_likely_path')}"
            f" dominance={forecast.get('heuristic_top_share_band')}(uncalibrated)"
        )
    latest = row.get("latest_bar") if isinstance(row.get("latest_bar"), dict) else {}
    close_text = ""
    if latest:
        close_text = f" close={latest.get('close')}"
    return (
        f"{row.get('ts_code')} {row.get('scenario')}({row.get('label')}) "
        f"A={score_a} C={score_c}{forecast_text}{close_text} reason={row.get('reason')}"
    )


def push_report(report: dict[str, Any], outputs: dict[str, str], push_policy: str) -> dict[str, Any]:
    rows = [row for row in report.get("rows", []) if isinstance(row, dict)]
    if push_policy == "critical":
        rows = [
            row
            for row in rows
            if row.get("scenario") in {"C", "CONFLICT"}
            or (
                isinstance(row.get("forward_forecast"), dict)
                and row["forward_forecast"].get("most_likely_path") == "C"
            )
        ]
        if not rows:
            return {"attempted": False, "ok": True, "reason": "no_critical_scenario"}
        title = "Gemini剧本前瞻 C风险"
        sender = urgent_push_wechat
    else:
        title = "Gemini剧本校验"
        sender = push_wechat

    lines = [
        f"日期: {report.get('date')} phase={report.get('phase')}",
        f"brief: {report.get('brief_date')} ({report.get('brief_naming_convention')})",
        "",
    ]
    lines.extend(row_push_line(row) for row in rows)
    if outputs.get("md"):
        lines.extend(["", f"报告: {outputs['md']}"])
    content = "\n".join(lines)
    validate_no_forbidden_values({"title": title, "content": content})
    ok = bool(sender(title, content, module="GeminiScenario"))
    return {"attempted": True, "ok": ok, "reason": "sent" if ok else "send_failed", "policy": push_policy}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    try:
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
