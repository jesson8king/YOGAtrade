#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_sector_bottom_volume_break.py

SBVB shadow scanner.

This module implements the post-audit version of the sector bottom volume break
signal. It is deliberately shadow-only: it writes observations to track/ and
does not feed stock_pipeline, confluence, AI Gate, or Confirm.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from json import JSONDecodeError
from typing import Any, Dict, List, Sequence, Tuple

import pandas as pd


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
DAILY_CACHE_PATH = os.path.join(TRACK_PATH, "daily_cache")
SBVB_CACHE_PATH = os.path.join(TRACK_PATH, "sbvb_cache")
BASIC_CACHE_PATH = os.path.join(BASE_PATH, "basic_cache.csv")

SCHEMA_VERSION = "sbvb_shadow_v1"
USE_TIME_CONTRACT = "post_close_only"
AI_CONFIRM_ROUTING = "disabled"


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


def finite_int(value: Any, default: int) -> int:
    return int(finite_float(value, float(default)))


@dataclass(frozen=True)
class RuleConfig:
    sector_pct_chg_min: float
    sector_sustain_days_min: int
    bottom_return_20d_max: float
    bottom_hhv120_ratio_max: float
    bottom_llv120_ratio_max: float
    bottom_hhv60_llv60_max: float
    stock_pct_chg_min: float
    volume_ratio_min: float
    small_cap_volume_ratio_min: float
    close_near_high_ratio_min: float
    return_5d_max: float
    turnover_rate_max: float
    close_hhv20_ratio_max: float
    small_cap_circ_mv_max: float
    mid_cap_circ_mv_max: float
    small_amount_min: float
    mid_amount_min: float
    large_amount_min: float
    candidate_score_min: float


@dataclass(frozen=True)
class SectorSignal:
    name: str
    chg_pct: float
    net_flow: float
    leader: str
    leader_chg: float
    company_count: int
    rank: int
    sustain_days: int
    sector_move: bool
    tags: List[str]


@dataclass(frozen=True)
class EvaluationResult:
    code: str
    name: str
    selected_sector: str
    matched_sectors: List[str]
    sbvb_score: float
    raw_score: float
    failed_groups: List[str]
    tags: List[str]
    components: Dict[str, float]
    metrics: Dict[str, Any]


def default_rule_config() -> RuleConfig:
    return RuleConfig(
        sector_pct_chg_min=2.3,
        sector_sustain_days_min=2,
        bottom_return_20d_max=22.0,
        bottom_hhv120_ratio_max=0.78,
        bottom_llv120_ratio_max=1.35,
        bottom_hhv60_llv60_max=1.50,
        stock_pct_chg_min=4.0,
        volume_ratio_min=1.8,
        small_cap_volume_ratio_min=2.5,
        close_near_high_ratio_min=0.985,
        return_5d_max=18.0,
        turnover_rate_max=18.0,
        close_hhv20_ratio_max=1.03,
        small_cap_circ_mv_max=300000.0,
        mid_cap_circ_mv_max=1000000.0,
        small_amount_min=80000.0,
        mid_amount_min=150000.0,
        large_amount_min=350000.0,
        candidate_score_min=0.78,
    )


def load_json_file(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"required json file not found: {path}") from exc
    except JSONDecodeError as exc:
        raise ValueError(f"invalid json file: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"json root must be object: {path}")
    return data


def write_json_file(path: str, payload: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def ensure_dirs() -> None:
    os.makedirs(DAILY_CACHE_PATH, exist_ok=True)
    os.makedirs(SBVB_CACHE_PATH, exist_ok=True)


def available_daily_dates() -> List[str]:
    files = glob.glob(os.path.join(DAILY_CACHE_PATH, "daily_*.pkl"))
    dates = []
    for path in files:
        base = os.path.basename(path)
        date_str = base.replace("daily_", "").replace(".pkl", "")
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return sorted(set(dates))


def available_sector_dates() -> List[str]:
    files = glob.glob(os.path.join(TRACK_PATH, "sector_rotation_*.json"))
    dates = []
    for path in files:
        base = os.path.basename(path)
        date_str = base.replace("sector_rotation_", "").replace(".json", "")
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return sorted(set(dates))


def get_tushare_pro() -> Any:
    try:
        import tushare as ts
        from jaeger_core import get_config
    except ImportError as exc:
        raise RuntimeError(f"tushare dependencies unavailable: {exc}") from exc
    token = get_config("tushare_token", "")
    if not token:
        raise RuntimeError("tushare_token is missing from config")
    ts.set_token(token)
    return ts.pro_api(token)


def fetch_trade_dates(end_date: str, trade_days: int, warmup_days: int) -> List[str]:
    pro = get_tushare_pro()
    start = (
        datetime.strptime(end_date, "%Y%m%d") - timedelta(days=(trade_days + warmup_days) * 2)
    ).strftime("%Y%m%d")
    cal = pro.trade_cal(exchange="SSE", start_date=start, end_date=end_date, is_open="1")
    if cal is None or cal.empty:
        raise RuntimeError(f"Tushare trade_cal returned no open days: {start}..{end_date}")
    dates = sorted(cal["cal_date"].astype(str).tolist())
    required = trade_days + warmup_days
    if len(dates) < required:
        raise RuntimeError(f"not enough trade dates: got={len(dates)} required={required}")
    return dates[-required:]


def fetch_daily_cache_for_date(date_str: str, force: bool) -> int:
    ensure_dirs()
    path = os.path.join(DAILY_CACHE_PATH, f"daily_{date_str}.pkl")
    if os.path.exists(path) and not force:
        return int(len(pd.read_pickle(path)))
    pro = get_tushare_pro()
    daily = pro.daily(trade_date=date_str)
    if daily is None or daily.empty:
        raise RuntimeError(f"Tushare daily returned empty for {date_str}")
    daily.to_pickle(path)
    return int(len(daily))


def fetch_basic_cache_for_date(date_str: str, force: bool) -> int:
    ensure_dirs()
    path = os.path.join(SBVB_CACHE_PATH, f"daily_basic_{date_str}.pkl")
    if os.path.exists(path) and not force:
        return int(len(pd.read_pickle(path)))
    pro = get_tushare_pro()
    fields = "ts_code,trade_date,turnover_rate,volume_ratio,circ_mv"
    daily_basic = pro.daily_basic(trade_date=date_str, fields=fields)
    if daily_basic is None or daily_basic.empty:
        raise RuntimeError(f"Tushare daily_basic returned empty for {date_str}")
    daily_basic.to_pickle(path)
    return int(len(daily_basic))


def fetch_moneyflow_cache_for_date(date_str: str, force: bool) -> int:
    ensure_dirs()
    path = os.path.join(SBVB_CACHE_PATH, f"moneyflow_{date_str}.pkl")
    if os.path.exists(path) and not force:
        return int(len(pd.read_pickle(path)))
    pro = get_tushare_pro()
    fields = "ts_code,trade_date,net_mf_amount,buy_lg_amount,buy_elg_amount,sell_lg_amount,sell_elg_amount"
    moneyflow = pro.moneyflow(trade_date=date_str, fields=fields)
    if moneyflow is None:
        raise RuntimeError(f"Tushare moneyflow returned None for {date_str}")
    moneyflow.to_pickle(path)
    return int(len(moneyflow))


def fetch_ths_daily_cache_for_date(date_str: str, force: bool) -> int:
    ensure_dirs()
    path = os.path.join(SBVB_CACHE_PATH, f"ths_daily_{date_str}.pkl")
    if os.path.exists(path) and not force:
        return int(len(pd.read_pickle(path)))
    pro = get_tushare_pro()
    ths_daily = pro.ths_daily(trade_date=date_str)
    if ths_daily is None or ths_daily.empty:
        raise RuntimeError(f"Tushare ths_daily returned empty for {date_str}")
    ths_daily.to_pickle(path)
    return int(len(ths_daily))


def fetch_ths_index_cache(force: bool) -> int:
    ensure_dirs()
    path = os.path.join(SBVB_CACHE_PATH, "ths_index.pkl")
    if os.path.exists(path) and not force:
        return int(len(pd.read_pickle(path)))
    pro = get_tushare_pro()
    ths_index = pro.ths_index(exchange="A", type="N")
    if ths_index is None or ths_index.empty:
        raise RuntimeError("Tushare ths_index returned empty")
    ths_index.to_pickle(path)
    return int(len(ths_index))


def load_ths_index_map() -> Dict[str, Dict[str, Any]]:
    path = os.path.join(SBVB_CACHE_PATH, "ths_index.pkl")
    if not os.path.exists(path):
        return {}
    df = pd.read_pickle(path)
    result: Dict[str, Dict[str, Any]] = {}
    for row in df.to_dict("records"):
        result[str(row.get("ts_code", ""))] = row
    return result


def build_sector_rotation_from_ths(date_str: str, force: bool) -> str:
    ensure_dirs()
    out_path = os.path.join(TRACK_PATH, f"sector_rotation_{date_str}.json")
    if os.path.exists(out_path) and not force:
        return out_path
    ths_daily_path = os.path.join(SBVB_CACHE_PATH, f"ths_daily_{date_str}.pkl")
    if not os.path.exists(ths_daily_path):
        raise FileNotFoundError(f"ths_daily cache missing: {ths_daily_path}")
    ths_daily = pd.read_pickle(ths_daily_path)
    ths_index_map = load_ths_index_map()
    rows = []
    for row in ths_daily.to_dict("records"):
        ts_code = str(row.get("ts_code", ""))
        meta = ths_index_map.get(ts_code, {})
        name = str(meta.get("name", "") or ts_code)
        count = finite_int(meta.get("count", 0), 0)
        rows.append(
            {
                "name": name,
                "chg_pct": finite_float(row.get("pct_change", 0.0), 0.0),
                "net_flow": 0.0,
                "leader": "",
                "leader_chg": 0.0,
                "company_count": count,
                "source": "tushare_ths_daily",
            }
        )
    rows.sort(key=lambda item: item["chg_pct"], reverse=True)
    hot_sectors = rows[:10]
    cold_sectors = rows[-5:]
    result = {
        "date": date_str,
        "total_sectors": len(rows),
        "hot_sectors": hot_sectors,
        "cold_sectors": cold_sectors,
        "fund_flow_top": [],
        "leaders": {item["name"]: item.get("leader", "") for item in rows},
        "sector_map": {item["name"]: item for item in rows},
        "summary": ",".join(f"{item['name']}({item['chg_pct']:+.1f}%)" for item in hot_sectors[:3]),
        "source": "tushare_ths_daily",
        "warning": "net_flow and leader fields are unavailable in ths_daily fallback",
    }
    write_json_file(out_path, result)
    return out_path


def run_fetch_history(end_date: str, trade_days: int, warmup_days: int, force: bool) -> Dict[str, Any]:
    ensure_dirs()
    resolved_end = end_date or datetime.now().strftime("%Y%m%d")
    dates = fetch_trade_dates(resolved_end, trade_days, warmup_days)
    fetch_ths_index_cache(force)
    results = []
    for date_str in dates:
        entry = {"date": date_str}
        entry["daily_rows"] = fetch_daily_cache_for_date(date_str, force)
        entry["daily_basic_rows"] = fetch_basic_cache_for_date(date_str, force)
        entry["moneyflow_rows"] = fetch_moneyflow_cache_for_date(date_str, force)
        entry["ths_daily_rows"] = fetch_ths_daily_cache_for_date(date_str, force)
        entry["sector_rotation"] = build_sector_rotation_from_ths(date_str, force)
        results.append(entry)
        time.sleep(0.12)
    payload = {
        "schema_version": "sbvb_fetch_history_v1",
        "end_date": resolved_end,
        "trade_days": trade_days,
        "warmup_days": warmup_days,
        "fetched_dates": dates,
        "result_count": len(results),
        "results": results,
    }
    out_path = os.path.join(TRACK_PATH, f"sbvb_fetch_history_{dates[-1]}.json")
    write_json_file(out_path, payload)
    payload["output_path"] = out_path
    return payload


def resolve_trade_date(requested_date: str, strict_date: bool) -> str:
    daily_dates = set(available_daily_dates())
    sector_dates = set(available_sector_dates())
    common_dates = sorted(daily_dates.intersection(sector_dates))
    if not common_dates:
        raise FileNotFoundError(
            f"no common daily cache and sector_rotation files under {TRACK_PATH}"
        )
    if requested_date:
        if strict_date and requested_date not in common_dates:
            raise FileNotFoundError(
                f"strict date has no complete daily cache and sector_rotation files: {requested_date}"
            )
        candidates = [d for d in common_dates if d <= requested_date]
        if not candidates:
            raise FileNotFoundError(
                f"no cached trade date at or before requested date: {requested_date}"
            )
        return candidates[-1]
    return common_dates[-1]


def load_daily_history(target_date: str) -> pd.DataFrame:
    frames: List[pd.DataFrame] = []
    for date_str in available_daily_dates():
        if date_str > target_date:
            continue
        path = os.path.join(DAILY_CACHE_PATH, f"daily_{date_str}.pkl")
        frame = pd.read_pickle(path)
        frames.append(frame)
    if not frames:
        raise FileNotFoundError(f"no daily cache available at or before {target_date}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def load_basic_cache() -> pd.DataFrame:
    try:
        basic = pd.read_csv(BASIC_CACHE_PATH, dtype={"ts_code": str, "symbol": str})
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"required basic cache not found: {BASIC_CACHE_PATH}") from exc
    required = {"ts_code", "name", "industry", "circ_mv", "turnover_rate", "volume_ratio"}
    missing = sorted(required.difference(set(basic.columns)))
    if missing:
        raise ValueError(f"basic cache missing columns: {missing}")
    return basic


def load_basic_cache_for_date(target_date: str) -> pd.DataFrame:
    base = load_basic_cache()
    daily_basic_path = os.path.join(SBVB_CACHE_PATH, f"daily_basic_{target_date}.pkl")
    if not os.path.exists(daily_basic_path):
        return base
    daily_basic = pd.read_pickle(daily_basic_path)
    if daily_basic.empty:
        return base
    merged = base.drop(columns=["circ_mv", "turnover_rate", "volume_ratio"], errors="ignore").merge(
        daily_basic[["ts_code", "circ_mv", "turnover_rate", "volume_ratio"]],
        on="ts_code",
        how="left",
    )
    for col in ["circ_mv", "turnover_rate", "volume_ratio"]:
        if col not in merged.columns:
            merged[col] = 0.0
        merged[col] = merged[col].fillna(0.0)
    return merged


def load_moneyflow_map_for_date(target_date: str) -> Dict[str, Dict[str, float]]:
    path = os.path.join(SBVB_CACHE_PATH, f"moneyflow_{target_date}.pkl")
    if not os.path.exists(path):
        return {}
    flow = pd.read_pickle(path)
    result: Dict[str, Dict[str, float]] = {}
    for row in flow.to_dict("records"):
        code = str(row.get("ts_code", ""))
        result[code] = {
            "net_mf_amount": finite_float(row.get("net_mf_amount", 0.0), 0.0),
            "buy_lg_amount": finite_float(row.get("buy_lg_amount", 0.0), 0.0),
            "buy_elg_amount": finite_float(row.get("buy_elg_amount", 0.0), 0.0),
            "sell_lg_amount": finite_float(row.get("sell_lg_amount", 0.0), 0.0),
            "sell_elg_amount": finite_float(row.get("sell_elg_amount", 0.0), 0.0),
        }
    return result


def load_sector_rotation(target_date: str) -> Dict[str, Any]:
    path = os.path.join(TRACK_PATH, f"sector_rotation_{target_date}.json")
    return load_json_file(path)


def load_concept_map() -> Tuple[Dict[str, List[str]], str]:
    try:
        from kpl_concept_map import get_concept_map
    except ImportError:
        return {}, "missing:kpl_concept_map"

    primary_csv = os.path.join(BASE_PATH, "data", "kpl_concepts.csv")
    alternate_csv = os.path.join(BASE_PATH, "data", "kpl_concepts 2.csv")
    csv_path = primary_csv if os.path.exists(primary_csv) else alternate_csv
    concept_map = get_concept_map(csv_path)
    stock_to_concepts = getattr(concept_map, "_stock_to_concepts", {})
    if not isinstance(stock_to_concepts, dict):
        return {}, "invalid:kpl_concept_map"
    normalized: Dict[str, List[str]] = {}
    for code, concepts in stock_to_concepts.items():
        if isinstance(code, str) and isinstance(concepts, list):
            normalized[code] = [str(c) for c in concepts if str(c).strip()]
    if not normalized:
        return {}, f"empty:kpl_concept_map:{csv_path}"
    return normalized, f"kpl_concept_map:{csv_path}"


def latest_rows_by_code(daily: pd.DataFrame, target_date: str) -> pd.DataFrame:
    scoped = daily[daily["trade_date"] <= target_date].copy()
    if scoped.empty:
        raise ValueError(f"daily history has no rows at or before {target_date}")
    return scoped.sort_values(["ts_code", "trade_date"]).groupby("ts_code").tail(1)


def build_basic_map(basic: pd.DataFrame) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for row in basic.to_dict("records"):
        code = str(row["ts_code"])
        result[code] = row
    return result


def normalize_sector_item(item: Dict[str, Any], rank: int) -> SectorSignal:
    name = str(item.get("name", "")).strip()
    return SectorSignal(
        name=name,
        chg_pct=finite_float(item.get("chg_pct", 0.0), 0.0),
        net_flow=finite_float(item.get("net_flow", 0.0), 0.0),
        leader=str(item.get("leader", "") or ""),
        leader_chg=finite_float(item.get("leader_chg", 0.0), 0.0),
        company_count=finite_int(item.get("company_count", 0), 0),
        rank=rank,
        sustain_days=0,
        sector_move=False,
        tags=[],
    )


def sector_history_counts(target_date: str) -> Dict[str, int]:
    dates = [d for d in available_sector_dates() if d <= target_date][-3:]
    counts: Dict[str, int] = {}
    for date_str in dates:
        path = os.path.join(TRACK_PATH, f"sector_rotation_{date_str}.json")
        data = load_json_file(path)
        hot_sectors = data.get("hot_sectors", [])
        if not isinstance(hot_sectors, list):
            continue
        for item in hot_sectors[:30]:
            if isinstance(item, dict):
                name = str(item.get("name", "")).strip()
                if name:
                    counts[name] = counts.get(name, 0) + 1
    return counts


def build_sector_signals(
    sector_rotation: Dict[str, Any],
    history_counts: Dict[str, int],
    config: RuleConfig,
) -> Dict[str, SectorSignal]:
    hot_sectors = sector_rotation.get("hot_sectors", [])
    if not isinstance(hot_sectors, list):
        raise TypeError("sector_rotation.hot_sectors must be list")

    signals: Dict[str, SectorSignal] = {}
    source = str(sector_rotation.get("source", "") or "")
    requires_net_flow = source != "tushare_ths_daily"
    for idx, item in enumerate(hot_sectors[:30], start=1):
        if not isinstance(item, dict):
            continue
        base = normalize_sector_item(item, idx)
        if not base.name:
            continue
        sustain_days = history_counts.get(base.name, 0)
        tags = ["sector_hot_rank"]
        if sustain_days >= config.sector_sustain_days_min:
            tags.append("sector_sustained")
        if base.net_flow > 0 or not requires_net_flow:
            tags.append("sector_net_inflow")
        if base.company_count >= 20:
            tags.append("sector_diffusion_proxy")
        sector_move = (
            base.chg_pct >= config.sector_pct_chg_min
            and (base.net_flow > 0 or not requires_net_flow)
            and sustain_days >= config.sector_sustain_days_min
            and base.company_count >= 20
        )
        signals[base.name] = SectorSignal(
            name=base.name,
            chg_pct=base.chg_pct,
            net_flow=base.net_flow,
            leader=base.leader,
            leader_chg=base.leader_chg,
            company_count=base.company_count,
            rank=base.rank,
            sustain_days=sustain_days,
            sector_move=sector_move,
            tags=tags,
        )
    return signals


def concepts_for_code(code: str, stock_to_concepts: Dict[str, List[str]]) -> List[str]:
    short_code = code.split(".")[0]
    concepts = stock_to_concepts.get(short_code, [])
    return [c for c in concepts if c]


def matched_sectors_for_stock(
    code: str,
    industry: str,
    stock_to_concepts: Dict[str, List[str]],
    sector_signals: Dict[str, SectorSignal],
) -> List[str]:
    tokens = [industry] + concepts_for_code(code, stock_to_concepts)
    matches: List[str] = []
    for sector_name in sector_signals:
        for token in tokens:
            clean_token = str(token).strip()
            if clean_token and (clean_token in sector_name or sector_name in clean_token):
                matches.append(sector_name)
                break
    return sorted(set(matches))


def rolling_ratio(series: pd.Series, window: int, mode: str) -> float:
    scoped = series.tail(window)
    if scoped.empty:
        return 0.0
    if mode == "max":
        return float(scoped.max())
    if mode == "min":
        return float(scoped.min())
    if mode == "mean":
        return float(scoped.mean())
    raise ValueError(f"unsupported rolling mode: {mode}")


def has_reversal_candle(df: pd.DataFrame) -> bool:
    recent = df.tail(10)
    if len(recent) < 2:
        return False
    records = recent.to_dict("records")
    for idx in range(1, len(records)):
        prev = records[idx - 1]
        row = records[idx]
        if (
            float(prev.get("pct_chg", 0.0) or 0.0) < 0.0
            and float(row.get("pct_chg", 0.0) or 0.0) >= 3.0
            and float(row.get("close", 0.0) or 0.0) > float(prev.get("open", 0.0) or 0.0)
        ):
            return True
    return False


def liquidity_floor(circ_mv: float, config: RuleConfig) -> float:
    if circ_mv < config.small_cap_circ_mv_max:
        return config.small_amount_min
    if circ_mv < config.mid_cap_circ_mv_max:
        return config.mid_amount_min
    return config.large_amount_min


def volume_ratio_floor(circ_mv: float, config: RuleConfig) -> float:
    if circ_mv < config.small_cap_circ_mv_max:
        return config.small_cap_volume_ratio_min
    return config.volume_ratio_min


def percentile_rank(value: float, values: List[float], reverse: bool) -> float:
    if not values:
        return 1.0
    sorted_values = sorted(values, reverse=reverse)
    for idx, current in enumerate(sorted_values, start=1):
        if value >= current if reverse else value <= current:
            return idx / len(sorted_values)
    return 1.0


def build_sector_member_stats(
    latest_rows: pd.DataFrame,
    basic_map: Dict[str, Dict[str, Any]],
    stock_to_concepts: Dict[str, List[str]],
    sector_signals: Dict[str, SectorSignal],
) -> Dict[str, Dict[str, List[float]]]:
    stats: Dict[str, Dict[str, List[float]]] = {}
    for row in latest_rows.to_dict("records"):
        code = str(row.get("ts_code", ""))
        basic = basic_map.get(code, {})
        industry = str(basic.get("industry", "") or "")
        matched = matched_sectors_for_stock(code, industry, stock_to_concepts, sector_signals)
        if not matched:
            continue
        pct_chg = float(row.get("pct_chg", 0.0) or 0.0)
        vol = float(row.get("vol", 0.0) or 0.0)
        for sector in matched:
            bucket = stats.setdefault(sector, {"pct_chg": [], "vol": []})
            bucket["pct_chg"].append(pct_chg)
            bucket["vol"].append(vol)
    return stats


def stock_history(daily: pd.DataFrame, code: str, target_date: str) -> pd.DataFrame:
    df = daily[(daily["ts_code"] == code) & (daily["trade_date"] <= target_date)].copy()
    return df.sort_values("trade_date").reset_index(drop=True)


def evaluate_stock(
    df: pd.DataFrame,
    basic: Dict[str, Any],
    moneyflow: Dict[str, float],
    matched_sectors: List[str],
    sector_signals: Dict[str, SectorSignal],
    sector_member_stats: Dict[str, Dict[str, List[float]]],
    config: RuleConfig,
) -> EvaluationResult:
    row = df.iloc[-1]
    code = str(row["ts_code"])
    name = str(basic.get("name", "") or "")
    circ_mv = float(basic.get("circ_mv", 0.0) or 0.0)
    turnover_rate = float(basic.get("turnover_rate", 0.0) or 0.0)
    close = float(row["close"])
    high = float(row["high"])
    open_price = float(row["open"])
    pct_chg = float(row["pct_chg"])
    amount = float(row["amount"])
    vol = float(row["vol"])

    selected_sector = sorted(
        matched_sectors,
        key=lambda s: (
            sector_signals[s].sector_move,
            sector_signals[s].sustain_days,
            sector_signals[s].chg_pct,
        ),
        reverse=True,
    )[0]
    sector = sector_signals[selected_sector]

    hhv120 = rolling_ratio(df["high"], 120, "max")
    llv120 = rolling_ratio(df["low"], 120, "min")
    hhv60 = rolling_ratio(df["high"], 60, "max")
    llv60 = rolling_ratio(df["low"], 60, "min")
    hhv20 = rolling_ratio(df["high"], 20, "max")
    llv20 = rolling_ratio(df["low"], 20, "min")
    vol_ma20 = rolling_ratio(df["vol"], 20, "mean")
    ma20 = rolling_ratio(df["close"], 20, "mean")
    ma20_prev5 = rolling_ratio(df["close"].iloc[:-5], 20, "mean") if len(df) >= 25 else 0.0

    return_20d = ((close / float(df.iloc[-21]["close"])) - 1.0) * 100.0 if len(df) >= 21 else 999.0
    return_5d = ((close / float(df.iloc[-6]["close"])) - 1.0) * 100.0 if len(df) >= 6 else 999.0
    volume_ratio = vol / vol_ma20 if vol_ma20 > 0 else 0.0

    bottom_checks = [
        close <= llv120 * config.bottom_llv120_ratio_max if llv120 > 0 else False,
        close <= hhv120 * config.bottom_hhv120_ratio_max if hhv120 > 0 else False,
        return_20d <= config.bottom_return_20d_max,
        (hhv60 / llv60) <= config.bottom_hhv60_llv60_max if llv60 > 0 else False,
    ]
    stop_down = (ma20 >= ma20_prev5 and ma20_prev5 > 0) or has_reversal_candle(df)
    bottom_state = sum(1 for item in bottom_checks if item) >= 3 and stop_down

    required_volume_ratio = volume_ratio_floor(circ_mv, config)
    volume_break = (
        pct_chg >= config.stock_pct_chg_min
        and volume_ratio >= required_volume_ratio
        and close > open_price
        and close >= high * config.close_near_high_ratio_min
        and close > ma20
        and amount >= liquidity_floor(circ_mv, config)
    )

    sector_stats = sector_member_stats.get(selected_sector, {"pct_chg": [], "vol": []})
    pct_rank = percentile_rank(pct_chg, sector_stats["pct_chg"], True)
    vol_rank = percentile_rank(vol, sector_stats["vol"], True)
    relative_outperform = (
        pct_chg - sector.chg_pct >= 1.5
        or pct_rank <= 0.25
        or vol_rank <= 0.20
    )

    not_overextended = (
        return_5d <= config.return_5d_max
        and turnover_rate <= config.turnover_rate_max
        and (close / hhv20 <= config.close_hhv20_ratio_max if hhv20 > 0 else False)
    )

    net_mf_amount = finite_float(moneyflow.get("net_mf_amount", 0.0), 0.0)
    buy_large = finite_float(moneyflow.get("buy_lg_amount", 0.0), 0.0) + finite_float(moneyflow.get("buy_elg_amount", 0.0), 0.0)
    sell_large = finite_float(moneyflow.get("sell_lg_amount", 0.0), 0.0) + finite_float(moneyflow.get("sell_elg_amount", 0.0), 0.0)
    moneyflow_confirm = net_mf_amount > 0 or (buy_large > sell_large and buy_large > 0)
    moneyflow_suspicious = abs(net_mf_amount) < 1e-9 and amount > 500000.0

    failed_groups: List[str] = []
    if not sector.sector_move:
        failed_groups.append("sector_move")
    if not bottom_state:
        failed_groups.append("bottom_state")
    if not volume_break:
        failed_groups.append("volume_break")
    if not relative_outperform:
        failed_groups.append("relative_outperform")
    if not not_overextended:
        failed_groups.append("not_overextended")

    sector_score = 0.0
    sector_score += 10.0 if sector.chg_pct >= config.sector_pct_chg_min else max(0.0, sector.chg_pct / config.sector_pct_chg_min * 10.0)
    sector_score += 10.0 if sector.net_flow > 0 else 0.0
    sector_score += 10.0 if sector.sustain_days >= config.sector_sustain_days_min else 0.0
    sector_score += 10.0 if sector.company_count >= 20 else 0.0

    stock_score = 0.0
    stock_score += 15.0 if bottom_state else sum(1 for item in bottom_checks if item) / 4.0 * 10.0
    stock_score += 15.0 if volume_break else min(12.0, max(0.0, volume_ratio / max(required_volume_ratio, 0.01) * 8.0))
    stock_score += 10.0 if close > open_price and close >= high * config.close_near_high_ratio_min else 0.0
    stock_score += 10.0 if relative_outperform else 0.0
    stock_score += 10.0 if moneyflow_confirm else 0.0

    raw_score = min(100.0, sector_score + stock_score)
    sbvb_score = round(raw_score / 100.0, 4)
    tags: List[str] = []
    tags.extend(sector.tags)
    if bottom_state:
        tags.append("bottom_with_stop_down")
    if volume_break:
        tags.append("volume_break_qualified")
    if relative_outperform:
        tags.append("relative_outperform")
    if not_overextended:
        tags.append("not_overextended")
    if moneyflow_suspicious:
        tags.append("moneyflow_missing_large_amount")

    metrics: Dict[str, Any] = {
        "trade_date": str(row["trade_date"]),
        "history_days": int(len(df)),
        "history_degraded": bool(len(df) < 120),
        "pct_chg": round(pct_chg, 4),
        "sector_pct_chg": round(sector.chg_pct, 4),
        "return_5d": round(return_5d, 4),
        "return_20d": round(return_20d, 4),
        "volume_ratio": round(volume_ratio, 4),
        "required_volume_ratio": round(required_volume_ratio, 4),
        "amount": round(amount, 4),
        "liquidity_floor": round(liquidity_floor(circ_mv, config), 4),
        "llv20": round(llv20, 4),
        "turnover_rate": round(turnover_rate, 4),
        "pct_rank_in_sector": round(pct_rank, 4),
        "volume_rank_in_sector": round(vol_rank, 4),
        "moneyflow_confirm": moneyflow_confirm,
        "moneyflow_suspicious": moneyflow_suspicious,
        "net_mf_amount": round(net_mf_amount, 4),
    }

    components = {
        "sector_score": round(sector_score, 4),
        "stock_score": round(stock_score, 4),
        "bottom_state": 1.0 if bottom_state else 0.0,
        "volume_break": 1.0 if volume_break else 0.0,
        "relative_outperform": 1.0 if relative_outperform else 0.0,
        "not_overextended": 1.0 if not_overextended else 0.0,
        "moneyflow_soft_bonus": 0.0,
    }

    return EvaluationResult(
        code=code,
        name=name,
        selected_sector=selected_sector,
        matched_sectors=matched_sectors,
        sbvb_score=sbvb_score,
        raw_score=round(raw_score, 4),
        failed_groups=failed_groups,
        tags=tags,
        components=components,
        metrics=metrics,
    )


def is_excluded_stock(code: str, basic: Dict[str, Any]) -> bool:
    short_code = code.split(".")[0]
    name = str(basic.get("name", "") or "")
    if "ST" in name or "退" in name:
        return True
    return short_code.startswith("688") or short_code.startswith("8") or short_code.startswith("4")


def run_shadow(target_date: str, write_output: bool, strict_date: bool = False) -> Dict[str, Any]:
    config = default_rule_config()
    resolved_date = resolve_trade_date(target_date, strict_date)
    daily = load_daily_history(resolved_date)
    latest = latest_rows_by_code(daily, resolved_date)
    basic = load_basic_cache_for_date(resolved_date)
    basic_map = build_basic_map(basic)
    moneyflow_map = load_moneyflow_map_for_date(resolved_date)
    sector_rotation = load_sector_rotation(resolved_date)
    history_counts = sector_history_counts(resolved_date)
    sector_signals = build_sector_signals(sector_rotation, history_counts, config)
    stock_to_concepts, concept_source = load_concept_map()
    sector_member_stats = build_sector_member_stats(latest, basic_map, stock_to_concepts, sector_signals)

    candidates: List[EvaluationResult] = []
    near_misses: List[EvaluationResult] = []
    evaluated_count = 0
    matched_sector_count = 0
    excluded_count = 0

    for row in latest.to_dict("records"):
        code = str(row.get("ts_code", ""))
        basic_row = basic_map.get(code, {})
        if not basic_row:
            continue
        if is_excluded_stock(code, basic_row):
            excluded_count += 1
            continue
        industry = str(basic_row.get("industry", "") or "")
        matched = matched_sectors_for_stock(code, industry, stock_to_concepts, sector_signals)
        if not matched:
            continue
        matched_sector_count += 1
        df = stock_history(daily, code, resolved_date)
        if len(df) < 25:
            continue
        evaluated_count += 1
        result = evaluate_stock(
            df,
            basic_row,
            moneyflow_map.get(code, {}),
            matched,
            sector_signals,
            sector_member_stats,
            config,
        )
        if len(result.failed_groups) == 0 and result.sbvb_score >= config.candidate_score_min:
            candidates.append(result)
        elif len(result.failed_groups) == 1:
            near_misses.append(result)

    candidates.sort(key=lambda item: item.raw_score, reverse=True)
    near_misses.sort(key=lambda item: item.raw_score, reverse=True)

    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "date": resolved_date,
        "requested_date": target_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "shadow_only",
        "use_time_contract": USE_TIME_CONTRACT,
        "ai_confirm_routing": AI_CONFIRM_ROUTING,
        "rules": asdict(config),
        "data_sources": {
            "daily_cache": DAILY_CACHE_PATH,
            "sector_rotation": f"sector_rotation_{resolved_date}.json",
            "basic_cache": BASIC_CACHE_PATH,
            "concept_source": concept_source,
            "moneyflow_cache": f"moneyflow_{resolved_date}.pkl" if moneyflow_map else "",
        },
        "sector_signals": [asdict(s) for s in sector_signals.values()],
        "candidates": [asdict(c) for c in candidates],
        "near_misses": [asdict(c) for c in near_misses[:100]],
        "counters": {
            "latest_rows": int(len(latest)),
            "excluded_count": excluded_count,
            "matched_sector_count": matched_sector_count,
            "evaluated_count": evaluated_count,
            "candidate_count": len(candidates),
            "near_miss_count": len(near_misses),
        },
        "warnings": [
            "SBVB is shadow-only and must not route directly to AI/Confirm.",
            "moneyflow is soft-scored as unavailable unless an explicit source is wired.",
            "history_degraded=true means fewer than 120 cached trading days were available.",
        ],
    }

    if write_output:
        out_path = os.path.join(TRACK_PATH, f"sbvb_log_{resolved_date}.json")
        write_json_file(out_path, payload)
        payload["output_path"] = out_path

    return payload


def available_sbvb_log_dates() -> List[str]:
    files = glob.glob(os.path.join(TRACK_PATH, "sbvb_log_*.json"))
    dates = []
    for path in files:
        base = os.path.basename(path)
        date_str = base.replace("sbvb_log_", "").replace(".json", "")
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return sorted(set(dates))


def resolve_replay_date(requested_date: str) -> str:
    dates = available_sbvb_log_dates()
    if not dates:
        raise FileNotFoundError(f"no sbvb_log files under {TRACK_PATH}")
    if requested_date:
        if requested_date not in dates:
            raise FileNotFoundError(f"sbvb log not found for replay date: {requested_date}")
        return requested_date
    return dates[-1]


def future_rows_for_code(daily: pd.DataFrame, code: str, signal_date: str) -> pd.DataFrame:
    rows = daily[(daily["ts_code"] == code) & (daily["trade_date"] > signal_date)].copy()
    return rows.sort_values("trade_date").head(5).reset_index(drop=True)


def replay_candidate(candidate: Dict[str, Any], future_rows: pd.DataFrame) -> Dict[str, Any]:
    code = str(candidate.get("code", ""))
    name = str(candidate.get("name", ""))
    metrics = candidate.get("metrics", {})
    if not isinstance(metrics, dict):
        metrics = {}
    if future_rows.empty:
        return {
            "code": code,
            "name": name,
            "status": "pending",
            "reason": "no_future_daily_cache",
        }

    entry = future_rows.iloc[0]
    entry_price = float(entry["open"])
    if entry_price <= 0:
        return {
            "code": code,
            "name": name,
            "status": "invalid",
            "reason": "invalid_t1_open",
        }

    t3_rows = future_rows.head(3)
    t5_rows = future_rows.head(5)
    t3_max_high = float(t3_rows["high"].max())
    t3_max_close = float(t3_rows["close"].max())
    t3_min_low = float(t3_rows["low"].min())
    t5_min_low = float(t5_rows["low"].min())
    t5_min_close = float(t5_rows["close"].min())
    llv20 = float(metrics.get("llv20", 0.0) or 0.0)

    t3_intraday_max_gain = (t3_max_high / entry_price - 1.0) * 100.0
    t3_close_max_gain = (t3_max_close / entry_price - 1.0) * 100.0
    t3_max_drawdown = (t3_min_low / entry_price - 1.0) * 100.0
    t5_max_drawdown = (t5_min_low / entry_price - 1.0) * 100.0
    t5_fail_5pct = t5_min_low <= entry_price * 0.95
    t3_risk_ratio = (
        t3_close_max_gain / abs(t3_max_drawdown)
        if t3_max_drawdown < 0
        else None
    )

    return {
        "code": code,
        "name": name,
        "status": "ready" if len(future_rows) >= 5 else "partial",
        "entry_date": str(entry["trade_date"]),
        "entry_price": round(entry_price, 4),
        "future_days": int(len(future_rows)),
        "t3_close_max_gain_pct": round(t3_close_max_gain, 4),
        "t3_intraday_max_gain_pct": round(t3_intraday_max_gain, 4),
        "t3_max_drawdown_pct": round(t3_max_drawdown, 4),
        "t3_gain_drawdown_ratio": round(t3_risk_ratio, 4) if t3_risk_ratio is not None else None,
        "t5_max_drawdown_pct": round(t5_max_drawdown, 4),
        "t5_fail_5pct": bool(t5_fail_5pct),
        "t5_break_20d_low": bool(llv20 > 0 and t5_min_low < llv20),
        "signal_llv20": round(llv20, 4),
        "t5_min_close": round(t5_min_close, 4),
    }


def replay_from_log_data(replay_date: str, log_data: Dict[str, Any], source_log: str, write_output: bool) -> Dict[str, Any]:
    daily = load_daily_history("99991231")

    candidates = log_data.get("candidates", [])
    if not isinstance(candidates, list):
        raise TypeError(f"sbvb log candidates must be list: {source_log}")

    results: List[Dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        code = str(candidate.get("code", ""))
        future_rows = future_rows_for_code(daily, code, replay_date)
        replay = replay_candidate(candidate, future_rows)
        replay["signal_date"] = replay_date
        replay["selected_sector"] = candidate.get("selected_sector", "")
        replay["sbvb_score"] = candidate.get("sbvb_score", 0)
        results.append(replay)

    ready = [item for item in results if item.get("status") == "ready"]
    pending = [item for item in results if item.get("status") == "pending"]
    partial = [item for item in results if item.get("status") == "partial"]

    payload: Dict[str, Any] = {
        "schema_version": "sbvb_replay_v1",
        "date": replay_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_log": source_log,
        "entry_contract": "T+1_open",
        "candidate_count": len(candidates),
        "ready_count": len(ready),
        "partial_count": len(partial),
        "pending_count": len(pending),
        "results": results,
        "summary": {
            "avg_t3_close_max_gain_pct": round(sum(float(x["t3_close_max_gain_pct"]) for x in ready) / len(ready), 4) if ready else None,
            "avg_t5_max_drawdown_pct": round(sum(float(x["t5_max_drawdown_pct"]) for x in ready) / len(ready), 4) if ready else None,
            "t5_fail_5pct_count": sum(1 for x in ready if x.get("t5_fail_5pct")),
            "t5_break_20d_low_count": sum(1 for x in ready if x.get("t5_break_20d_low")),
        },
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, f"sbvb_replay_{replay_date}.json")
        write_json_file(out_path, payload)
        payload["output_path"] = out_path
    return payload


def run_replay(target_date: str, write_output: bool) -> Dict[str, Any]:
    replay_date = resolve_replay_date(target_date)
    log_path = os.path.join(TRACK_PATH, f"sbvb_log_{replay_date}.json")
    log_data = load_json_file(log_path)
    return replay_from_log_data(replay_date, log_data, log_path, write_output)


def load_codes_from_confluence(date_str: str) -> List[str]:
    path = os.path.join(TRACK_PATH, f"confluence_{date_str}.json")
    if not os.path.exists(path):
        return []
    data = load_json_file(path)
    candidates = data.get("candidates", [])
    if not isinstance(candidates, list):
        return []
    codes = []
    for item in candidates:
        if isinstance(item, dict):
            code = str(item.get("ts_code", "") or item.get("code", ""))
            if code:
                codes.append(code)
    return codes


def normalize_code(code: str) -> str:
    clean = str(code).strip()
    if "." in clean:
        return clean
    if clean.startswith("6"):
        return f"{clean}.SH"
    return f"{clean}.SZ"


def load_codes_from_ai_focus(date_str: str) -> List[str]:
    dated = os.path.join(TRACK_PATH, f"pipeline_report_{date_str}.json")
    fallback = os.path.join(TRACK_PATH, "ai_focus.json")
    path = dated if os.path.exists(dated) else fallback
    if not os.path.exists(path):
        return []
    data = load_json_file(path)
    items = data.get("top_picks") or data.get("top10") or data.get("stocks") or []
    if not isinstance(items, list):
        return []
    codes = []
    for item in items:
        if isinstance(item, dict):
            code = str(item.get("ts_code", "") or item.get("code", ""))
            if code:
                codes.append(normalize_code(code))
    return codes


def build_control_rows(date_str: str, sbvb_codes: set[str], source: str) -> List[Dict[str, Any]]:
    if source == "confluence":
        codes = load_codes_from_confluence(date_str)
    elif source == "ai_focus":
        codes = load_codes_from_ai_focus(date_str)
    else:
        raise ValueError(f"unsupported control source: {source}")
    rows = []
    for code in codes:
        normalized = normalize_code(code)
        if normalized not in sbvb_codes:
            rows.append({"code": normalized, "source": source})
    return rows


def replay_control(date_str: str, control: Dict[str, Any], daily: pd.DataFrame) -> Dict[str, Any]:
    candidate = {"code": control["code"], "name": "", "metrics": {}}
    replay = replay_candidate(candidate, future_rows_for_code(daily, control["code"], date_str))
    replay["signal_date"] = date_str
    replay["source"] = control["source"]
    return replay


def numeric_values(rows: List[Dict[str, Any]], key: str) -> List[float]:
    values = []
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        parsed = finite_float(value, math.nan)
        if math.isfinite(parsed):
            values.append(parsed)
    return values


def mann_whitney_two_sided_p_value(left: List[float], right: List[float]) -> float | None:
    if len(left) < 5 or len(right) < 5:
        return None
    combined = [(value, 0) for value in left] + [(value, 1) for value in right]
    combined.sort(key=lambda item: item[0])
    ranks: List[Tuple[Tuple[float, int], float]] = []
    idx = 0
    while idx < len(combined):
        end = idx + 1
        while end < len(combined) and combined[end][0] == combined[idx][0]:
            end += 1
        avg_rank = (idx + 1 + end) / 2.0
        for current in range(idx, end):
            ranks.append((combined[current], avg_rank))
        idx = end
    rank_sum_left = sum(rank for item, rank in ranks if item[1] == 0)
    n_left = float(len(left))
    n_right = float(len(right))
    u_left = rank_sum_left - n_left * (n_left + 1.0) / 2.0
    mean_u = n_left * n_right / 2.0
    variance_u = n_left * n_right * (n_left + n_right + 1.0) / 12.0
    if variance_u <= 0:
        return None
    z_score = (u_left - mean_u) / math.sqrt(variance_u)
    return round(math.erfc(abs(z_score) / math.sqrt(2.0)), 6)


def compare_ready_samples(
    left: List[Dict[str, Any]],
    right: List[Dict[str, Any]],
    metric: str,
) -> Dict[str, Any]:
    left_values = numeric_values(left, metric)
    right_values = numeric_values(right, metric)
    p_value = mann_whitney_two_sided_p_value(left_values, right_values)
    return {
        "metric": metric,
        "left_n": len(left_values),
        "right_n": len(right_values),
        "left_avg": round(sum(left_values) / len(left_values), 4) if left_values else None,
        "right_avg": round(sum(right_values) / len(right_values), 4) if right_values else None,
        "p_value": p_value,
        "status": "computed" if p_value is not None else "insufficient_samples",
    }


def collect_ready_candidate_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for date_str in available_sbvb_log_dates():
        log_path = os.path.join(TRACK_PATH, f"sbvb_log_{date_str}.json")
        replay_path = os.path.join(TRACK_PATH, f"sbvb_replay_{date_str}.json")
        if not os.path.exists(replay_path):
            continue
        log = load_json_file(log_path)
        replay = load_json_file(replay_path)
        replay_by_code = {
            str(item.get("code", "")): item
            for item in replay.get("results", [])
            if isinstance(item, dict)
        }
        for candidate in log.get("candidates", []):
            if not isinstance(candidate, dict):
                continue
            code = str(candidate.get("code", ""))
            replay_row = replay_by_code.get(code, {})
            if replay_row.get("status") != "ready":
                continue
            metrics = candidate.get("metrics", {})
            if not isinstance(metrics, dict):
                metrics = {}
            rows.append(
                {
                    "date": date_str,
                    "code": code,
                    "name": str(candidate.get("name", "")),
                    "sector": str(candidate.get("selected_sector", "")),
                    "score": finite_float(candidate.get("sbvb_score", 0.0), 0.0),
                    "metrics": metrics,
                    "replay": replay_row,
                }
            )
    return rows


def summarize_ready_rows(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    t3_values = numeric_values([row["replay"] for row in rows], "t3_close_max_gain_pct")
    t5_values = numeric_values([row["replay"] for row in rows], "t5_max_drawdown_pct")
    return {
        "name": name,
        "ready_count": len(rows),
        "avg_t3_close_max_gain_pct": round(sum(t3_values) / len(t3_values), 4) if t3_values else None,
        "avg_t5_max_drawdown_pct": round(sum(t5_values) / len(t5_values), 4) if t5_values else None,
        "positive_t3_count": sum(1 for value in t3_values if value > 0),
        "codes": [str(row["code"]) for row in rows],
    }


def variant_rows(rows: List[Dict[str, Any]], variant_name: str) -> List[Dict[str, Any]]:
    if variant_name == "ret5_le_10":
        return [row for row in rows if finite_float(row["metrics"].get("return_5d"), 999.0) <= 10.0]
    if variant_name == "ret5_le_10_pct_lt_9_8":
        return [
            row
            for row in rows
            if finite_float(row["metrics"].get("return_5d"), 999.0) <= 10.0
            and finite_float(row["metrics"].get("pct_chg"), 999.0) < 9.8
        ]
    if variant_name == "turnover_le_8":
        return [row for row in rows if finite_float(row["metrics"].get("turnover_rate"), 999.0) <= 8.0]
    if variant_name == "amount_ge_500k":
        return [row for row in rows if finite_float(row["metrics"].get("amount"), 0.0) >= 500000.0]
    if variant_name == "top1_per_date_sector":
        selected: List[Dict[str, Any]] = []
        seen: set[Tuple[str, str]] = set()
        for row in sorted(
            rows,
            key=lambda item: (
                str(item["date"]),
                str(item["sector"]),
                -finite_float(item.get("score"), 0.0),
                -finite_float(item["metrics"].get("amount"), 0.0),
            ),
        ):
            key = (str(row["date"]), str(row["sector"]))
            if key in seen:
                continue
            seen.add(key)
            selected.append(row)
        return selected
    raise ValueError(f"unsupported audit variant: {variant_name}")


def run_reverse_audit(write_output: bool) -> Dict[str, Any]:
    eval_payload = run_evaluate(False)
    ready_rows = collect_ready_candidate_rows()
    date_counts: Dict[str, int] = {}
    sector_counts: Dict[str, int] = {}
    for row in ready_rows:
        date_counts[str(row["date"])] = date_counts.get(str(row["date"]), 0) + 1
        sector_counts[str(row["sector"])] = sector_counts.get(str(row["sector"]), 0) + 1

    variants = [
        summarize_ready_rows("base", ready_rows),
        summarize_ready_rows("ret5_le_10", variant_rows(ready_rows, "ret5_le_10")),
        summarize_ready_rows("ret5_le_10_pct_lt_9_8", variant_rows(ready_rows, "ret5_le_10_pct_lt_9_8")),
        summarize_ready_rows("turnover_le_8", variant_rows(ready_rows, "turnover_le_8")),
        summarize_ready_rows("amount_ge_500k", variant_rows(ready_rows, "amount_ge_500k")),
        summarize_ready_rows("top1_per_date_sector", variant_rows(ready_rows, "top1_per_date_sector")),
    ]
    best_variant = max(
        variants,
        key=lambda item: finite_float(item.get("avg_t3_close_max_gain_pct"), -999.0),
    )
    reject_reasons = [
        "90-day backfill underperforms both controls on T3 close max gain.",
        "Ready samples are concentrated by date and sector rather than independent opportunities.",
        "Best simple variant remains too small to promote without fresh shadow evidence.",
    ]
    payload: Dict[str, Any] = {
        "schema_version": "sbvb_reverse_audit_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "shadow_only",
        "promotion_decision": "reject_promotion",
        "reject_reasons": reject_reasons,
        "eval_summary": eval_payload["summary"],
        "p_values": eval_payload.get("p_values", {}),
        "ready_distribution": {
            "ready_count": len(ready_rows),
            "by_date": dict(sorted(date_counts.items())),
            "by_sector": dict(sorted(sector_counts.items(), key=lambda item: item[1], reverse=True)),
        },
        "variant_replays": variants,
        "best_variant_observed": best_variant,
        "next_action": "keep SBVB shadow-only; redesign sector/member confirmation before any promotion",
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "sbvb_reverse_audit_latest.json")
        write_json_file(out_path, payload)
        payload["output_path"] = out_path
    return payload


def run_evaluate(write_output: bool) -> Dict[str, Any]:
    dates = available_sbvb_log_dates()
    daily = load_daily_history("99991231")
    day_reports = []
    all_sbvb_ready = []
    all_confluence_ready = []
    all_ai_focus_ready = []
    moneyflow_suspicious = 0
    moneyflow_total = 0

    for date_str in dates:
        log = load_json_file(os.path.join(TRACK_PATH, f"sbvb_log_{date_str}.json"))
        candidates = log.get("candidates", [])
        if not isinstance(candidates, list):
            continue
        sbvb_codes = {str(item.get("code", "")) for item in candidates if isinstance(item, dict)}
        for item in candidates:
            if not isinstance(item, dict):
                continue
            metrics = item.get("metrics", {})
            if isinstance(metrics, dict):
                moneyflow_total += 1
                if bool(metrics.get("moneyflow_suspicious")):
                    moneyflow_suspicious += 1

        replay_path = os.path.join(TRACK_PATH, f"sbvb_replay_{date_str}.json")
        replay = load_json_file(replay_path) if os.path.exists(replay_path) else run_replay(date_str, True)
        sbvb_ready = [x for x in replay.get("results", []) if isinstance(x, dict) and x.get("status") == "ready"]
        all_sbvb_ready.extend(sbvb_ready)

        confluence_controls = build_control_rows(date_str, sbvb_codes, "confluence")
        ai_focus_controls = build_control_rows(date_str, sbvb_codes, "ai_focus")
        confluence_replay = [replay_control(date_str, c, daily) for c in confluence_controls]
        ai_focus_replay = [replay_control(date_str, c, daily) for c in ai_focus_controls]
        confluence_ready = [x for x in confluence_replay if x.get("status") == "ready"]
        ai_focus_ready = [x for x in ai_focus_replay if x.get("status") == "ready"]
        all_confluence_ready.extend(confluence_ready)
        all_ai_focus_ready.extend(ai_focus_ready)

        day_reports.append(
            {
                "date": date_str,
                "sbvb_candidates": len(candidates),
                "sbvb_ready": len(sbvb_ready),
                "control_a_confluence": len(confluence_controls),
                "control_a_ready": len(confluence_ready),
                "control_b_ai_focus": len(ai_focus_controls),
                "control_b_ready": len(ai_focus_ready),
            }
        )

    def avg(rows: List[Dict[str, Any]], key: str) -> float | None:
        vals = numeric_values(rows, key)
        return round(sum(vals) / len(vals), 4) if vals else None

    p_values = {
        "significance_gate": "p_lt_0.1",
        "sbvb_vs_control_a_t3_close_max_gain_pct": compare_ready_samples(all_sbvb_ready, all_confluence_ready, "t3_close_max_gain_pct"),
        "sbvb_vs_control_b_t3_close_max_gain_pct": compare_ready_samples(all_sbvb_ready, all_ai_focus_ready, "t3_close_max_gain_pct"),
        "sbvb_vs_control_a_t5_max_drawdown_pct": compare_ready_samples(all_sbvb_ready, all_confluence_ready, "t5_max_drawdown_pct"),
        "sbvb_vs_control_b_t5_max_drawdown_pct": compare_ready_samples(all_sbvb_ready, all_ai_focus_ready, "t5_max_drawdown_pct"),
    }
    computed_p_values = [
        item
        for item in p_values.values()
        if isinstance(item, dict) and item.get("status") == "computed"
    ]

    payload = {
        "schema_version": "sbvb_eval_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "shadow_days": len(dates),
        "shadow_days_target": 60,
        "formal_eval_days_target": 90,
        "sample_gap_days": max(0, 60 - len(dates)),
        "day_reports": day_reports,
        "summary": {
            "sbvb_ready_count": len(all_sbvb_ready),
            "control_a_ready_count": len(all_confluence_ready),
            "control_b_ready_count": len(all_ai_focus_ready),
            "sbvb_avg_t3_close_max_gain_pct": avg(all_sbvb_ready, "t3_close_max_gain_pct"),
            "control_a_avg_t3_close_max_gain_pct": avg(all_confluence_ready, "t3_close_max_gain_pct"),
            "control_b_avg_t3_close_max_gain_pct": avg(all_ai_focus_ready, "t3_close_max_gain_pct"),
            "sbvb_avg_t5_max_drawdown_pct": avg(all_sbvb_ready, "t5_max_drawdown_pct"),
            "control_a_avg_t5_max_drawdown_pct": avg(all_confluence_ready, "t5_max_drawdown_pct"),
            "control_b_avg_t5_max_drawdown_pct": avg(all_ai_focus_ready, "t5_max_drawdown_pct"),
            "moneyflow_suspicious_rate": round(moneyflow_suspicious / moneyflow_total, 4) if moneyflow_total else None,
            "p_value_status": "computed" if computed_p_values else "insufficient_samples",
        },
        "p_values": p_values,
        "controls": {
            "A": "confluence candidates excluding SBVB",
            "B": "ai_focus/pipeline candidates excluding SBVB",
        },
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "sbvb_eval_latest.json")
        write_json_file(out_path, payload)
        payload["output_path"] = out_path
    return payload


def run_backfill(limit: int, write_output: bool) -> Dict[str, Any]:
    common_dates = sorted(set(available_daily_dates()).intersection(set(available_sector_dates())))
    if limit > 0:
        common_dates = common_dates[-limit:]
    results = []
    for date_str in common_dates:
        shadow = run_shadow(date_str, write_output, strict_date=True)
        replay = replay_from_log_data(date_str, shadow, shadow.get("output_path", "memory"), write_output)
        results.append(
            {
                "date": date_str,
                "candidate_count": shadow["counters"]["candidate_count"],
                "near_miss_count": shadow["counters"]["near_miss_count"],
                "replay_ready": replay["ready_count"],
                "replay_pending": replay["pending_count"],
            }
        )
    eval_payload = run_evaluate(write_output)
    payload = {
        "schema_version": "sbvb_backfill_v1",
        "dates": common_dates,
        "result_count": len(results),
        "results": results,
        "eval_summary": eval_payload["summary"],
        "eval_output_path": eval_payload.get("output_path", ""),
    }
    if write_output:
        out_path = os.path.join(TRACK_PATH, "sbvb_backfill_latest.json")
        write_json_file(out_path, payload)
        payload["output_path"] = out_path
    return payload


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run SBVB shadow scanner.")
    parser.add_argument("command", choices=["shadow", "status", "replay", "fetch-history", "backfill", "evaluate", "audit"])
    parser.add_argument("--date", required=False, help="YYYYMMDD target date; falls back to latest cached trade date.")
    parser.add_argument("--dry-run", action="store_true", help="Run without writing track/sbvb_log_<date>.json.")
    parser.add_argument("--strict-date", action="store_true", help="Fail if --date is not fully available.")
    parser.add_argument("--trade-days", type=int, default=90, help="Number of target trade days for fetch-history.")
    parser.add_argument("--warmup-days", type=int, default=120, help="Warmup days for rolling windows.")
    parser.add_argument("--limit", type=int, default=0, help="Limit recent dates for backfill; 0 means all.")
    parser.add_argument("--force", action="store_true", help="Overwrite cached Tushare artifacts.")
    return parser.parse_args(argv)


def print_status() -> None:
    daily_dates = available_daily_dates()
    sector_dates = available_sector_dates()
    common_dates = sorted(set(daily_dates).intersection(set(sector_dates)))
    status = {
        "schema_version": SCHEMA_VERSION,
        "daily_cache_count": len(daily_dates),
        "sector_rotation_count": len(sector_dates),
        "latest_common_date": common_dates[-1] if common_dates else "",
        "mode": "shadow_only",
        "ai_confirm_routing": AI_CONFIRM_ROUTING,
    }
    print(json.dumps(status, ensure_ascii=False, indent=2))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command == "status":
        print_status()
        return 0
    if args.command == "fetch-history":
        payload = run_fetch_history(str(args.date or ""), int(args.trade_days), int(args.warmup_days), bool(args.force))
        print(
            json.dumps(
                {
                    "end_date": payload["end_date"],
                    "result_count": payload["result_count"],
                    "first_date": payload["fetched_dates"][0],
                    "last_date": payload["fetched_dates"][-1],
                    "output_path": payload["output_path"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "backfill":
        payload = run_backfill(int(args.limit), not bool(args.dry_run))
        print(
            json.dumps(
                {
                    "result_count": payload["result_count"],
                    "first_date": payload["dates"][0] if payload["dates"] else "",
                    "last_date": payload["dates"][-1] if payload["dates"] else "",
                    "eval_summary": payload["eval_summary"],
                    "output_path": payload.get("output_path", ""),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "evaluate":
        payload = run_evaluate(not bool(args.dry_run))
        print(
            json.dumps(
                {
                    "shadow_days": payload["shadow_days"],
                    "sample_gap_days": payload["sample_gap_days"],
                    "summary": payload["summary"],
                    "output_path": payload.get("output_path", ""),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "audit":
        payload = run_reverse_audit(not bool(args.dry_run))
        print(
            json.dumps(
                {
                    "promotion_decision": payload["promotion_decision"],
                    "ready_count": payload["ready_distribution"]["ready_count"],
                    "best_variant_observed": payload["best_variant_observed"],
                    "output_path": payload.get("output_path", ""),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "replay":
        payload = run_replay(str(args.date or ""), not bool(args.dry_run))
        print(
            json.dumps(
                {
                    "date": payload["date"],
                    "candidate_count": payload["candidate_count"],
                    "ready_count": payload["ready_count"],
                    "partial_count": payload["partial_count"],
                    "pending_count": payload["pending_count"],
                    "output_path": payload.get("output_path", ""),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    target_date = str(args.date or "")
    payload = run_shadow(target_date, not bool(args.dry_run), bool(args.strict_date))
    print(
        json.dumps(
            {
                "date": payload["date"],
                "candidate_count": payload["counters"]["candidate_count"],
                "near_miss_count": payload["counters"]["near_miss_count"],
                "output_path": payload.get("output_path", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
