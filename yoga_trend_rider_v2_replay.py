#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trend_rider_v2 read-only replay.

This script evaluates a rebuilt trend-up shadow strategy from local daily
artifacts only. It does not route candidates to stock_pipeline, AI Gate, Brain,
alerts, watchlists, positions, or trades.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence

import pandas as pd


BASE_PATH: str = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH: str = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH: str = os.path.join(TRACK_PATH, "daily_cache")
BASIC_CACHE_PATH: str = os.path.join(TRACK_PATH, "sbvb_cache")
SCHEMA_VERSION: str = "trend_rider_v2_replay_v1"
NON_ACTIONABLE_SECTOR_PROXIES: set[str] = {
    "ST板块",
    "MSCI概念",
    "富时罗素",
    "沪股通",
    "深股通",
    "融资融券",
    "证金持股",
    "转融券标的",
    "标普道琼斯A股",
}


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data: Any = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path: str = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def finite_float(value: Any, fallback: float) -> float:
    if value is None:
        return fallback
    try:
        parsed: float = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(parsed):
        return fallback
    return parsed


def load_pickle_history(path_pattern: str, label: str) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for path in sorted(glob.glob(path_pattern)):
        frames.append(pd.read_pickle(path))
    if not frames:
        raise FileNotFoundError(f"no {label} cache matched {path_pattern}")
    frame: pd.DataFrame = pd.concat(frames, ignore_index=True)
    frame["trade_date"] = frame["trade_date"].astype(str)
    return frame.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def load_daily_history() -> pd.DataFrame:
    return load_pickle_history(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"), "daily")


def load_basic_history() -> pd.DataFrame:
    return load_pickle_history(os.path.join(BASIC_CACHE_PATH, "daily_basic_*.pkl"), "daily_basic")


def load_stock_concepts() -> Dict[str, List[str]]:
    path: str = os.path.join(BASE_PATH, "concept_cache.json")
    if not os.path.exists(path):
        return {}
    data: Dict[str, Any] = load_json(path)
    raw: Any = data.get("stock_to_concepts", {})
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, List[str]] = {}
    for code, concepts in raw.items():
        if isinstance(concepts, list):
            result[str(code)] = [str(item) for item in concepts if str(item)]
    return result


def load_sector_rotation_by_date() -> Dict[str, Dict[str, float]]:
    result: Dict[str, Dict[str, float]] = {}
    for path in sorted(glob.glob(os.path.join(TRACK_PATH, "sector_rotation_*.json"))):
        date_text: str = os.path.basename(path).replace("sector_rotation_", "").replace(".json", "")
        if len(date_text) != 8 or not date_text.isdigit():
            continue
        data: Dict[str, Any] = load_json(path)
        sector_map: Any = data.get("sector_map", {})
        if not isinstance(sector_map, dict):
            continue
        values: Dict[str, float] = {}
        for name, payload in sector_map.items():
            if not isinstance(payload, dict):
                continue
            chg_pct: float = finite_float(payload.get("chg_pct"), math.nan)
            if math.isfinite(chg_pct):
                values[str(name)] = chg_pct
        result[date_text] = values
    return result


def market_return_by_date(daily: pd.DataFrame) -> pd.DataFrame:
    values: pd.DataFrame = (
        daily.groupby("trade_date")["pct_chg"]
        .mean()
        .reset_index()
        .rename(columns={"pct_chg": "index_return_1d"})
    )
    values["index_return_3d"] = values["index_return_1d"].rolling(window=3, min_periods=3).sum()
    return values


def build_feature_frame(daily: pd.DataFrame, basic: pd.DataFrame) -> pd.DataFrame:
    work: pd.DataFrame = daily.copy()
    group = work.groupby("ts_code")
    work["ma5"] = group["close"].rolling(window=5, min_periods=5).mean().reset_index(level=0, drop=True)
    work["ma10"] = group["close"].rolling(window=10, min_periods=10).mean().reset_index(level=0, drop=True)
    work["ma20"] = group["close"].rolling(window=20, min_periods=20).mean().reset_index(level=0, drop=True)
    work["ma20_slope"] = (work["ma20"] / group["ma20"].shift(5) - 1.0) * 100.0
    work["return_5d"] = (work["close"] / group["close"].shift(5) - 1.0) * 100.0
    work["return_20d"] = (work["close"] / group["close"].shift(20) - 1.0) * 100.0
    work["high_20d"] = group["high"].rolling(window=20, min_periods=20).max().reset_index(level=0, drop=True)
    work["drawdown_from_20d_high"] = (work["high_20d"] - work["close"]) / work["high_20d"] * 100.0
    work["avg_vol_5"] = group["vol"].rolling(window=5, min_periods=5).mean().reset_index(level=0, drop=True)
    work["volume_ratio_5"] = work["vol"] / work["avg_vol_5"]
    work["price_range"] = work["high"] - work["low"]
    work["upper_shadow_ratio"] = (work["high"] - work[["open", "close"]].max(axis=1)) / work["price_range"]
    work.loc[work["price_range"] <= 0, "upper_shadow_ratio"] = 0.0
    work["amplitude_pct"] = work["price_range"] / work["pre_close"].where(work["pre_close"] > 0, work["open"]) * 100.0

    future_highs: List[pd.Series] = [group["high"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    future_lows: List[pd.Series] = [group["low"].shift(-idx) for idx in [1, 2, 3, 4, 5]]
    work["entry_open_t1"] = group["open"].shift(-1)
    work["entry_date_t1"] = group["trade_date"].shift(-1)
    work["t3_high_max"] = pd.concat(future_highs[:3], axis=1).max(axis=1)
    work["t5_high_max"] = pd.concat(future_highs, axis=1).max(axis=1)
    work["t5_low_min"] = pd.concat(future_lows, axis=1).min(axis=1)
    work["t5_close"] = group["close"].shift(-5)

    basic_keep: pd.DataFrame = basic[["ts_code", "trade_date", "turnover_rate", "volume_ratio", "circ_mv"]].copy()
    merged: pd.DataFrame = work.merge(basic_keep, on=["ts_code", "trade_date"], how="left")
    merged["circ_mv_yi"] = merged["circ_mv"] / 10000.0
    merged = merged.merge(market_return_by_date(work), on="trade_date", how="left")
    return merged.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def sector_proxy_for_row(
    code: str,
    trade_date: str,
    stock_concepts: Mapping[str, List[str]],
    sector_by_date: Mapping[str, Dict[str, float]],
    prior_dates_by_date: Mapping[str, List[str]],
) -> Dict[str, Any]:
    concepts: List[str] = stock_concepts.get(code, [])
    if not concepts:
        return {
            "sector_proxy": "",
            "sector_chg": math.nan,
            "sector_return_3d": math.nan,
            "sector_proxy_status": "missing_concepts",
            "has_st_concept": False,
        }
    today_map: Dict[str, float] = sector_by_date.get(trade_date, {})
    matched: List[Dict[str, Any]] = []
    for concept in concepts:
        if concept in NON_ACTIONABLE_SECTOR_PROXIES:
            continue
        if concept in today_map:
            matched.append({"name": concept, "chg_pct": today_map[concept]})
    has_st_concept: bool = any("ST" in concept for concept in concepts)
    if not matched:
        return {
            "sector_proxy": "",
            "sector_chg": math.nan,
            "sector_return_3d": math.nan,
            "sector_proxy_status": "no_hot_sector_match",
            "has_st_concept": has_st_concept,
        }
    best: Dict[str, Any] = sorted(matched, key=lambda item: float(item["chg_pct"]), reverse=True)[0]
    sector_name: str = str(best["name"])
    sector_values: List[float] = []
    for date_text in prior_dates_by_date.get(trade_date, []):
        value: float = finite_float(sector_by_date.get(date_text, {}).get(sector_name), math.nan)
        if math.isfinite(value):
            sector_values.append(value)
    sector_return_3d: float = sum(sector_values) if len(sector_values) >= 3 else math.nan
    return {
        "sector_proxy": sector_name,
        "sector_chg": round(float(best["chg_pct"]), 4),
        "sector_return_3d": round(sector_return_3d, 4) if math.isfinite(sector_return_3d) else math.nan,
        "sector_proxy_status": "matched_hot_sector",
        "has_st_concept": has_st_concept,
    }


def prior_dates_map(dates: Sequence[str]) -> Dict[str, List[str]]:
    sorted_dates: List[str] = sorted(set(str(item) for item in dates))
    result: Dict[str, List[str]] = {}
    for index, date_text in enumerate(sorted_dates):
        result[date_text] = sorted_dates[max(0, index - 2) : index + 1]
    return result


def missing_feature_reasons(row: Mapping[str, Any]) -> List[str]:
    required: List[str] = [
        "close",
        "ma5",
        "ma10",
        "ma20",
        "ma20_slope",
        "volume_ratio_5",
        "return_5d",
        "return_20d",
        "drawdown_from_20d_high",
        "upper_shadow_ratio",
        "turnover_rate",
        "sector_return_3d",
        "index_return_3d",
        "entry_open_t1",
        "t5_close",
    ]
    missing: List[str] = []
    for key in required:
        value: float = finite_float(row.get(key), math.nan)
        if not math.isfinite(value):
            missing.append(f"missing_{key}")
    return missing


def score_candidate(row: Mapping[str, Any]) -> Dict[str, Any]:
    missing: List[str] = missing_feature_reasons(row)
    code: str = str(row.get("ts_code", ""))
    if code.startswith("688") or code.endswith(".BJ"):
        missing.append("unsupported_board")
    if bool(row.get("has_st_concept")):
        missing.append("unsupported_st_concept")
    if missing:
        return {
            "shadow_status": "invalid",
            "trend_score": 0,
            "pullback_quality": 0,
            "sector_confirm": False,
            "overheat_risk": 100,
            "veto_reasons": missing,
        }

    close: float = finite_float(row.get("close"), 0.0)
    ma5: float = finite_float(row.get("ma5"), 0.0)
    ma10: float = finite_float(row.get("ma10"), 0.0)
    ma20: float = finite_float(row.get("ma20"), 0.0)
    ma20_slope: float = finite_float(row.get("ma20_slope"), 0.0)
    volume_ratio_5: float = finite_float(row.get("volume_ratio_5"), 0.0)
    return_5d: float = finite_float(row.get("return_5d"), 0.0)
    return_20d: float = finite_float(row.get("return_20d"), 0.0)
    drawdown: float = finite_float(row.get("drawdown_from_20d_high"), 0.0)
    upper_shadow_ratio: float = finite_float(row.get("upper_shadow_ratio"), 0.0)
    turnover_rate: float = finite_float(row.get("turnover_rate"), 0.0)
    sector_return_3d: float = finite_float(row.get("sector_return_3d"), 0.0)
    index_return_3d: float = finite_float(row.get("index_return_3d"), 0.0)
    amplitude_pct: float = finite_float(row.get("amplitude_pct"), 0.0)
    pct_chg: float = finite_float(row.get("pct_chg"), 0.0)

    low_volatility_continuation: bool = close >= ma5 and upper_shadow_ratio <= 0.2 and amplitude_pct <= 3.0
    positive_blocks: List[str] = []
    veto_reasons: List[str] = []

    if not (ma5 > ma10 > ma20):
        positive_blocks.append("reject_ma_alignment")
    if ma20_slope <= 0:
        positive_blocks.append("reject_ma20_slope")
    if close < ma20:
        positive_blocks.append("reject_close_below_ma20")
    if sector_return_3d <= index_return_3d:
        positive_blocks.append("reject_sector_not_stronger_than_market_proxy")
    if volume_ratio_5 < 1.1 or volume_ratio_5 > 2.2:
        positive_blocks.append("reject_volume_ratio_outside_rule")
    if drawdown < 2.0 and not low_volatility_continuation:
        positive_blocks.append("reject_no_controlled_pullback")

    if return_5d > 18.0:
        veto_reasons.append("veto_return_5d_overheat")
    if return_20d > 45.0:
        veto_reasons.append("veto_return_20d_overheat")
    if upper_shadow_ratio > 0.45:
        veto_reasons.append("veto_upper_shadow")
    if turnover_rate > 20.0:
        veto_reasons.append("veto_extreme_turnover")
    if close < ma10 and volume_ratio_5 > 1.5:
        veto_reasons.append("veto_below_ma10_with_volume")
    if sector_return_3d < 0:
        veto_reasons.append("veto_sector_fading_proxy")
    if index_return_3d < -2.0:
        veto_reasons.append("veto_market_weak_proxy")

    trend_score: int = 0
    trend_score += 25 if ma5 > ma10 > ma20 else 0
    trend_score += 20 if ma20_slope > 0 else 0
    trend_score += 15 if close >= ma20 else 0
    trend_score += 15 if sector_return_3d > index_return_3d else 0
    trend_score += 10 if 1.1 <= volume_ratio_5 <= 2.2 else 0
    trend_score += 10 if drawdown >= 2.0 or low_volatility_continuation else 0
    trend_score += 5 if pct_chg <= 5.0 else 0
    pullback_quality: int = 100 if drawdown >= 2.0 else 65 if low_volatility_continuation else 0
    overheat_risk: int = int(min(100.0, max(0.0, return_5d * 3.0 + return_20d)))
    status: str = "shadow_ready" if not positive_blocks and not veto_reasons else "filtered"
    return {
        "shadow_status": status,
        "trend_score": int(trend_score),
        "pullback_quality": int(pullback_quality),
        "sector_confirm": bool(sector_return_3d > index_return_3d),
        "overheat_risk": int(overheat_risk),
        "veto_reasons": positive_blocks + veto_reasons,
    }


def replay_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    entry_price: float = finite_float(row.get("entry_open_t1"), math.nan)
    t3_high: float = finite_float(row.get("t3_high_max"), math.nan)
    t5_high: float = finite_float(row.get("t5_high_max"), math.nan)
    t5_low: float = finite_float(row.get("t5_low_min"), math.nan)
    t5_close: float = finite_float(row.get("t5_close"), math.nan)
    if not math.isfinite(entry_price) or entry_price <= 0:
        return {"future_status": "pending", "future_reason": "missing_entry_open_t1"}
    if not math.isfinite(t5_close):
        return {"future_status": "pending", "future_reason": "missing_t5_close"}
    return {
        "future_status": "ready",
        "entry_date": str(row.get("entry_date_t1", "")),
        "entry_price": round(entry_price, 4),
        "t3_high_return_pct": round((t3_high / entry_price - 1.0) * 100.0, 4),
        "t5_high_return_pct": round((t5_high / entry_price - 1.0) * 100.0, 4),
        "t5_max_drawdown_pct": round((t5_low / entry_price - 1.0) * 100.0, 4),
        "t5_close_return_pct": round((t5_close / entry_price - 1.0) * 100.0, 4),
        "hit_3pct_t3": bool(t3_high >= entry_price * 1.03),
        "hit_3pct_t5": bool(t5_high >= entry_price * 1.03),
        "hit_5pct_t5": bool(t5_high >= entry_price * 1.05),
        "stop_3pct_t5": bool(t5_low <= entry_price * 0.97),
        "close_risk_t5": bool(t5_high < entry_price * 1.03 and t5_close <= entry_price),
    }


def build_rows(features: pd.DataFrame) -> List[Dict[str, Any]]:
    stock_concepts: Dict[str, List[str]] = load_stock_concepts()
    sector_by_date: Dict[str, Dict[str, float]] = load_sector_rotation_by_date()
    prior_dates_by_date: Dict[str, List[str]] = prior_dates_map(sorted(features["trade_date"].dropna().unique()))
    rows: List[Dict[str, Any]] = []
    for raw_row in features.to_dict("records"):
        code: str = str(raw_row.get("ts_code", ""))
        trade_date: str = str(raw_row.get("trade_date", ""))
        sector_proxy: Dict[str, Any] = sector_proxy_for_row(
            code,
            trade_date,
            stock_concepts,
            sector_by_date,
            prior_dates_by_date,
        )
        merged: Dict[str, Any] = {**raw_row, **sector_proxy}
        score: Dict[str, Any] = score_candidate(merged)
        replay: Dict[str, Any] = replay_row(merged)
        rows.append(
            {
                "trade_date": trade_date,
                "ts_code": code,
                "shadow_status": score["shadow_status"],
                "trend_score": score["trend_score"],
                "pullback_quality": score["pullback_quality"],
                "sector_confirm": score["sector_confirm"],
                "overheat_risk": score["overheat_risk"],
                "veto_reasons": score["veto_reasons"],
                "sector_proxy": str(merged.get("sector_proxy", "")),
                "sector_proxy_status": str(merged.get("sector_proxy_status", "")),
                "sector_chg": finite_float(merged.get("sector_chg"), math.nan),
                "sector_return_3d": finite_float(merged.get("sector_return_3d"), math.nan),
                "index_return_3d": finite_float(merged.get("index_return_3d"), math.nan),
                "entry_contract": "T+1_open",
                "target_window": "T+1_to_T+5",
                "source_features": {
                    "close": finite_float(merged.get("close"), math.nan),
                    "pct_chg": finite_float(merged.get("pct_chg"), math.nan),
                    "ma5": finite_float(merged.get("ma5"), math.nan),
                    "ma10": finite_float(merged.get("ma10"), math.nan),
                    "ma20": finite_float(merged.get("ma20"), math.nan),
                    "ma20_slope": finite_float(merged.get("ma20_slope"), math.nan),
                    "volume_ratio_5": finite_float(merged.get("volume_ratio_5"), math.nan),
                    "return_5d": finite_float(merged.get("return_5d"), math.nan),
                    "return_20d": finite_float(merged.get("return_20d"), math.nan),
                    "drawdown_from_20d_high": finite_float(merged.get("drawdown_from_20d_high"), math.nan),
                    "upper_shadow_ratio": finite_float(merged.get("upper_shadow_ratio"), math.nan),
                    "turnover_rate": finite_float(merged.get("turnover_rate"), math.nan),
                    "circ_mv_yi": finite_float(merged.get("circ_mv_yi"), math.nan),
                },
                **replay,
            }
        )
    return rows


def numeric_values(rows: Sequence[Mapping[str, Any]], key: str) -> List[float]:
    values: List[float] = []
    for row in rows:
        parsed: float = finite_float(row.get(key), math.nan)
        if math.isfinite(parsed):
            values.append(parsed)
    return values


def summarize_rows(name: str, rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    ready: List[Mapping[str, Any]] = [row for row in rows if row.get("future_status") == "ready"]
    shadow_ready: List[Mapping[str, Any]] = [row for row in rows if row.get("shadow_status") == "shadow_ready"]
    shadow_future_ready: List[Mapping[str, Any]] = [
        row for row in shadow_ready if row.get("future_status") == "ready"
    ]
    t3_returns: List[float] = numeric_values(shadow_future_ready, "t3_high_return_pct")
    t5_returns: List[float] = numeric_values(shadow_future_ready, "t5_high_return_pct")
    drawdowns: List[float] = numeric_values(shadow_future_ready, "t5_max_drawdown_pct")
    close_returns: List[float] = numeric_values(shadow_future_ready, "t5_close_return_pct")
    return {
        "name": name,
        "raw_count": len(rows),
        "ready_count": len(ready),
        "invalid_count": sum(1 for row in rows if row.get("shadow_status") == "invalid"),
        "filtered_count": sum(1 for row in rows if row.get("shadow_status") == "filtered"),
        "shadow_ready_count": len(shadow_ready),
        "shadow_future_ready_count": len(shadow_future_ready),
        "hit_3pct_t3_rate": round(sum(1 for row in shadow_future_ready if row.get("hit_3pct_t3")) / len(shadow_future_ready), 4)
        if shadow_future_ready
        else None,
        "hit_3pct_t5_rate": round(sum(1 for row in shadow_future_ready if row.get("hit_3pct_t5")) / len(shadow_future_ready), 4)
        if shadow_future_ready
        else None,
        "hit_5pct_t5_rate": round(sum(1 for row in shadow_future_ready if row.get("hit_5pct_t5")) / len(shadow_future_ready), 4)
        if shadow_future_ready
        else None,
        "stop_3pct_t5_rate": round(sum(1 for row in shadow_future_ready if row.get("stop_3pct_t5")) / len(shadow_future_ready), 4)
        if shadow_future_ready
        else None,
        "close_risk_t5_rate": round(sum(1 for row in shadow_future_ready if row.get("close_risk_t5")) / len(shadow_future_ready), 4)
        if shadow_future_ready
        else None,
        "avg_t3_high_return_pct": round(sum(t3_returns) / len(t3_returns), 4) if t3_returns else None,
        "avg_t5_high_return_pct": round(sum(t5_returns) / len(t5_returns), 4) if t5_returns else None,
        "avg_t5_max_drawdown_pct": round(sum(drawdowns) / len(drawdowns), 4) if drawdowns else None,
        "avg_t5_close_return_pct": round(sum(close_returns) / len(close_returns), 4) if close_returns else None,
    }


def sector_concentration(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    shadow_ready: List[Mapping[str, Any]] = [
        row for row in rows if row.get("shadow_status") == "shadow_ready" and row.get("future_status") == "ready"
    ]
    counts: Dict[str, int] = {}
    for row in shadow_ready:
        sector: str = str(row.get("sector_proxy", "") or "UNKNOWN")
        counts[sector] = counts.get(sector, 0) + 1
    total: int = len(shadow_ready)
    ranked: List[Dict[str, Any]] = []
    for sector, count in sorted(counts.items(), key=lambda item: item[1], reverse=True)[:12]:
        ranked.append({"sector": sector, "count": count, "share": round(count / total, 4) if total else None})
    max_share: float = max((item["share"] for item in ranked if item["share"] is not None), default=0.0)
    return {"top_sectors": ranked, "max_sector_share": max_share}


def sample_rows(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    samples: List[Dict[str, Any]] = []
    for status in ["shadow_ready", "filtered", "invalid"]:
        selected: List[Mapping[str, Any]] = [row for row in rows if row.get("shadow_status") == status][:20]
        for row in selected:
            samples.append(dict(row))
    return samples


def decide_operation(summary: Mapping[str, Any], concentration: Mapping[str, Any]) -> Dict[str, Any]:
    ready_count: int = int(summary.get("shadow_future_ready_count", 0) or 0)
    hit_t3: float = finite_float(summary.get("hit_3pct_t3_rate"), 0.0)
    hit_t5: float = finite_float(summary.get("hit_3pct_t5_rate"), 0.0)
    stop_t5: float = finite_float(summary.get("stop_3pct_t5_rate"), 1.0)
    max_sector_share: float = finite_float(concentration.get("max_sector_share"), 1.0)
    pass_replay: bool = ready_count >= 80 and hit_t3 >= 0.58 and hit_t5 >= 0.62 and stop_t5 <= 0.25 and max_sector_share <= 0.35
    reasons: List[str] = [
        "Read-only replay; active routing remains disabled regardless of result.",
        "Sector is a concept/sector_rotation proxy, not a verified historical industry label.",
        "Daily OHLC cannot determine intraday target-before-stop ordering.",
    ]
    if ready_count < 80:
        reasons.append("shadow_future_ready_count below 80")
    if hit_t3 < 0.58:
        reasons.append("T+3 +3pct hit rate below 58pct")
    if hit_t5 < 0.62:
        reasons.append("T+5 +3pct hit rate below 62pct")
    if stop_t5 > 0.25:
        reasons.append("T+5 -3pct stop rate above 25pct")
    if max_sector_share > 0.35:
        reasons.append("sector concentration above 35pct")
    return {
        "operation_decision": "forward_shadow_candidate_not_active" if pass_replay else "research_replay_failed_or_incomplete",
        "reject_reasons": reasons,
    }


def build_replay() -> Dict[str, Any]:
    daily: pd.DataFrame = load_daily_history()
    basic: pd.DataFrame = load_basic_history()
    features: pd.DataFrame = build_feature_frame(daily, basic)
    rows: List[Dict[str, Any]] = build_rows(features)
    summary: Dict[str, Any] = summarize_rows("trend_rider_v2", rows)
    concentration: Dict[str, Any] = sector_concentration(rows)
    decision: Dict[str, Any] = decide_operation(summary, concentration)
    trade_dates: List[str] = sorted(str(value) for value in features["trade_date"].dropna().unique())
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_replay",
        "entry_contract": "T+1_open",
        "target_window": "T+1_to_T+5",
        "target_return_pct": [3.0, 5.0],
        "max_pre_target_drawdown_pct": 3.0,
        "operation_decision": decision["operation_decision"],
        "reject_reasons": decision["reject_reasons"],
        "data_lineage": {
            "daily_cache_path": DAILY_CACHE_PATH,
            "basic_cache_path": BASIC_CACHE_PATH,
            "concept_cache": os.path.join(BASE_PATH, "concept_cache.json"),
            "sector_rotation_glob": os.path.join(TRACK_PATH, "sector_rotation_YYYYMMDD.json"),
            "date_range": [trade_dates[0], trade_dates[-1]] if trade_dates else [],
            "trade_date_count": len(trade_dates),
        },
        "summary": summary,
        "sector_concentration": concentration,
        "sample_rows": sample_rows(rows),
        "next_action": "audit replay assumptions before any live shadow collector is added",
    }
    return payload


def main(argv: Sequence[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Replay trend_rider_v2 in read-only mode.")
    parser.add_argument("--dry-run", action="store_true")
    args: argparse.Namespace = parser.parse_args(list(argv))
    payload: Dict[str, Any] = build_replay()
    if not args.dry_run:
        out_path: str = os.path.join(TRACK_PATH, "trend_rider_v2_replay_latest.json")
        write_json_atomic(out_path, payload)
        payload["output_path"] = out_path
    print(
        json.dumps(
            {
                "operation_decision": payload["operation_decision"],
                "summary": payload["summary"],
                "sector_concentration": payload["sector_concentration"],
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
