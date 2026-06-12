#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from dataclasses import asdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jaeger_core import get_tushare_pro
from yoga_relay_market_context import fetch_relay_kline


BASE_DIR = Path(__file__).resolve().parents[1]
TRACK_DIR = BASE_DIR / "track"
OPENING_SCENARIO_DIR = TRACK_DIR / "opening_scenario"
KPL_TRACK_DIR = TRACK_DIR / "kaipanla"
REPORT_DIR = BASE_DIR / "factor_backtest" / "reports"
CURRENT_THRESHOLDS = {
    "volume_ratio": 1.5,
    "active_buy_ratio": 0.50,
    "limit_headroom_pct": 2.0,
}
OFFLINE_PROXY_PERCENTILES = {
    "volume_ratio": 36.7,
    "active_buy_ratio": "41-47",
    "limit_headroom_pct": "16-23",
}
KLINE_SLEEP_SECONDS = 0.12
KLINE_RETRY_SECONDS = (1.0, 2.0, 4.0)
# relay 5min kline: 3000 bars ≈ 63 个交易日，绕开 tushare stk_mins 1次/小时配额
RELAY_KLINE_LMT = 3000
VOLUME_BUCKETS = (1.0, 1.2, 1.5, 2.0, 3.0)
ACTIVE_BUY_BUCKETS = (0.45, 0.50, 0.55, 0.60)
HEADROOM_BUCKETS = (1.0, 2.0, 3.0, 5.0)


@dataclass(frozen=True)
class Candidate:
    trade_date: str
    ts_code: str
    name: str
    source_family: str
    candidate_source: str
    trigger_price: float
    support_price: float | None
    stop_price: float | None
    target_price: float | None


@dataclass(frozen=True)
class BreakoutEvent:
    trade_date: str
    ts_code: str
    name: str
    source_family: str
    candidate_source: str
    breakout_time: str
    breakout_close: float
    trigger_price: float
    support_price: float | None
    stop_price: float | None
    target_price: float | None
    volume_ratio: float | None
    baseline_days: int
    active_buy_ratio: float | None
    net_money: float | None
    limit_headroom_pct: float | None
    ret_close_pct: float
    failed_breakout: bool


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Calibrate F4 breakout thresholds with real 5min Tushare history.")
    parser.add_argument("--end-date", required=False, default=datetime.now().strftime("%Y%m%d"))
    parser.add_argument("--lookback-trading-days", required=False, type=int, default=60)
    parser.add_argument("--smoke-symbol", required=False, default="600000.SH")
    parser.add_argument("--smoke-date", required=False, default="20260611")
    return parser.parse_args()


def numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if "." in text:
        return text
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) != 6:
        return text
    suffix = "SH" if digits.startswith(("5", "6", "9")) else "SZ"
    return f"{digits}.{suffix}"


def stock_limit_pct(ts_code: str, name: str) -> float | None:
    normalized_name = str(name or "").strip().upper()
    digits = normalize_ts_code(ts_code).split(".")[0]
    suffix = normalize_ts_code(ts_code).split(".")[-1]
    if normalized_name.startswith(("N", "C")):
        return None
    if normalized_name.startswith(("*ST", "ST")):
        return 0.05
    if suffix == "BJ":
        return 0.30
    if digits.startswith(("300", "301", "688", "689")):
        return 0.20
    if suffix in {"SH", "SZ"}:
        return 0.10
    return None


def json_object(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return payload


def read_trade_days(end_date: str, lookback_trading_days: int) -> list[str]:
    pro = get_tushare_pro()
    calendar = pro.trade_cal(exchange="", start_date="20260301", end_date=end_date, fields="cal_date,is_open")
    if calendar is None or calendar.empty:
        raise RuntimeError("trade_cal returned empty result")
    # trade_cal 返回降序（新→旧），必须升序排好再切片，否则窗口和同时段基线日序全错
    open_days = sorted(str(value) for value in calendar[calendar["is_open"] == 1]["cal_date"].tolist())
    if len(open_days) < lookback_trading_days:
        return open_days
    return open_days[-lookback_trading_days:]


def smoke_test_relay(smoke_symbol: str, smoke_date: str) -> dict[str, Any]:
    result = fetch_relay_kline(smoke_symbol, klt=5, lmt=RELAY_KLINE_LMT)
    if str(result.get("status") or "") != "ok":
        raise RuntimeError(f"relay kline smoke test failed: ts_code={smoke_symbol} reason={result.get('reason')}")
    all_rows = [row for row in result.get("rows", []) if isinstance(row, dict)]
    day_rows = [row for row in all_rows if str(row.get("time", ""))[:10].replace("-", "") == smoke_date]
    if not day_rows:
        raise RuntimeError(f"relay smoke test returned no 5min rows: ts_code={smoke_symbol} date={smoke_date}")
    distinct_days = sorted({str(row.get("time", ""))[:10] for row in all_rows})
    return {
        "ts_code": smoke_symbol,
        "trade_date": smoke_date,
        "rows": len(day_rows),
        "source": "relay_kline_5m",
        "history_total_rows": len(all_rows),
        "history_distinct_days": len(distinct_days),
        "history_earliest_day": distinct_days[0],
        "history_latest_day": distinct_days[-1],
    }


def load_hunter_plan_candidates(trade_date: str) -> list[Candidate]:
    path = TRACK_DIR / f"hunter_plan_{trade_date}.json"
    if not path.exists():
        return []
    payload = json_object(path)
    rows = payload.get("picks")
    if not isinstance(rows, list):
        return []
    candidates: list[Candidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        trigger_price = numeric(row.get("entry_zone_high"))
        if not ts_code or trigger_price is None or trigger_price <= 0:
            continue
        candidates.append(
            Candidate(
                trade_date=trade_date,
                ts_code=ts_code,
                name=str(row.get("name") or ts_code),
                source_family="hunter_plan",
                candidate_source=path.name,
                trigger_price=trigger_price,
                support_price=numeric(row.get("entry_zone_low")),
                stop_price=numeric(row.get("stop_loss")),
                target_price=numeric(row.get("target")),
            )
        )
    return candidates


def latest_opening_scenario_path(trade_date: str) -> Path | None:
    day_dir = OPENING_SCENARIO_DIR / trade_date
    if not day_dir.exists():
        return None
    preferred = day_dir / "snapshot_t0925.json"
    if preferred.exists():
        return preferred
    snapshots = sorted(day_dir.glob("snapshot_*.json"))
    if not snapshots:
        return None
    return snapshots[0]


def load_opening_scenario_candidates(trade_date: str) -> list[Candidate]:
    path = latest_opening_scenario_path(trade_date)
    if path is None:
        return []
    payload = json_object(path)
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return []
    candidates: list[Candidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        trigger_spec = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
        trigger_price = numeric(trigger_spec.get("resistance_high") or trigger_spec.get("attack_price"))
        if trigger_price is None or trigger_price <= 0:
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        if not ts_code:
            continue
        candidates.append(
            Candidate(
                trade_date=trade_date,
                ts_code=ts_code,
                name=str(row.get("name") or ts_code),
                source_family=str(row.get("source_family") or "opening_scenario"),
                candidate_source=str(path.relative_to(BASE_DIR)),
                trigger_price=trigger_price,
                support_price=numeric(trigger_spec.get("support_low")),
                stop_price=numeric(trigger_spec.get("stop_loss") or trigger_spec.get("abort_price")),
                target_price=numeric(trigger_spec.get("resistance_high")),
            )
        )
    return candidates


def load_catalyst_shadow_candidates(trade_date: str) -> list[Candidate]:
    path = TRACK_DIR / f"catalyst_hunter_shadow_{trade_date}.json"
    if not path.exists():
        return []
    payload = json_object(path)
    rows = payload.get("candidates")
    if not isinstance(rows, list):
        return []
    candidates: list[Candidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        source_payload = row.get("source_payload") if isinstance(row.get("source_payload"), dict) else {}
        entry_zone = source_payload.get("entry_zone")
        entry_high = None
        entry_low = None
        if isinstance(entry_zone, list) and len(entry_zone) >= 2:
            entry_low = numeric(entry_zone[0])
            entry_high = numeric(entry_zone[1])
        if entry_high is None or entry_high <= 0:
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or source_payload.get("ts_code"))
        if not ts_code:
            continue
        candidates.append(
            Candidate(
                trade_date=trade_date,
                ts_code=ts_code,
                name=str(row.get("name") or source_payload.get("name") or ts_code),
                source_family="s7_catalyst_shadow",
                candidate_source=path.name,
                trigger_price=entry_high,
                support_price=entry_low,
                stop_price=numeric(source_payload.get("stop_loss")),
                target_price=numeric(source_payload.get("target")),
            )
        )
    return candidates


def merge_candidates(candidates: list[Candidate]) -> tuple[list[Candidate], int]:
    merged: dict[str, Candidate] = {}
    replaced = 0
    priority = {
        "hunter_plan": 3,
        "manual_position_snapshot": 2,
        "opening_scenario": 2,
        "s7_catalyst_shadow": 1,
    }
    for candidate in candidates:
        key = candidate.ts_code
        previous = merged.get(key)
        if previous is None:
            merged[key] = candidate
            continue
        prev_score = priority.get(previous.source_family, 0)
        curr_score = priority.get(candidate.source_family, 0)
        if curr_score > prev_score:
            merged[key] = candidate
            replaced += 1
            continue
    return list(merged.values()), replaced


def load_candidates_for_day(trade_date: str) -> tuple[list[Candidate], dict[str, Any]]:
    raw_candidates: list[Candidate] = []
    source_counts: dict[str, int] = {}
    for loader in (
        load_hunter_plan_candidates,
        load_opening_scenario_candidates,
        load_catalyst_shadow_candidates,
    ):
        rows = loader(trade_date)
        source_counts[loader.__name__] = len(rows)
        raw_candidates.extend(rows)
    merged, replaced = merge_candidates(raw_candidates)
    coverage = {
        "trade_date": trade_date,
        "source_counts": source_counts,
        "candidate_count_raw": len(raw_candidates),
        "candidate_count_merged": len(merged),
        "duplicate_codes_replaced": replaced,
    }
    return merged, coverage


def build_kline_fetcher() -> Any:
    # 每股只调一次 relay（3000 根 5min 覆盖全部回看窗口），按日分组缓存
    stock_cache: dict[str, dict[str, list[dict[str, Any]]]] = {}

    def fetch(ts_code: str, trade_date: str) -> list[dict[str, Any]]:
        if ts_code not in stock_cache:
            last_reason = ""
            for wait_seconds in (0.0, *KLINE_RETRY_SECONDS):
                if wait_seconds > 0:
                    time.sleep(wait_seconds)
                result = fetch_relay_kline(ts_code, klt=5, lmt=RELAY_KLINE_LMT)
                if str(result.get("status") or "") == "ok":
                    by_date: dict[str, list[dict[str, Any]]] = {}
                    for row in result.get("rows", []):
                        if not isinstance(row, dict):
                            continue
                        time_text = str(row.get("time") or "")[:19]
                        try:
                            parsed_time = datetime.strptime(time_text, "%Y-%m-%d %H:%M:%S")
                        except ValueError:
                            continue
                        by_date.setdefault(parsed_time.strftime("%Y%m%d"), []).append(
                            {
                                "ts_code": ts_code,
                                "time": parsed_time,
                                "open": float(row.get("open") or 0.0),
                                "high": float(row.get("high") or 0.0),
                                "low": float(row.get("low") or 0.0),
                                "close": float(row.get("close") or 0.0),
                                "volume": float(row.get("volume") or 0.0),
                                "amount": float(row.get("amount") or 0.0),
                            }
                        )
                    for day_rows in by_date.values():
                        day_rows.sort(key=lambda item: item["time"])
                    stock_cache[ts_code] = by_date
                    time.sleep(KLINE_SLEEP_SECONDS)
                    break
                last_reason = str(result.get("reason") or "relay_fetch_failed")
            else:
                raise RuntimeError(f"relay kline fetch failed: ts_code={ts_code} reason={last_reason}")
        return stock_cache[ts_code].get(trade_date, [])

    return fetch


def build_pre_close_fetcher(start_date: str, end_date: str) -> Any:
    # 每股一次 pro.daily 区间拉取（避免按 stock×date 的高频小调用触发限频）
    pro = get_tushare_pro()
    cache: dict[str, dict[str, float | None]] = {}

    def fetch(ts_code: str, trade_date: str) -> float | None:
        if ts_code not in cache:
            by_date: dict[str, float | None] = {}
            dataframe = pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date, fields="ts_code,trade_date,pre_close,close")
            if dataframe is not None and not dataframe.empty:
                for row in dataframe.to_dict(orient="records"):
                    value = numeric(row.get("pre_close"))
                    if value is None:
                        value = numeric(row.get("close"))
                    by_date[str(row.get("trade_date"))] = value
            cache[ts_code] = by_date
            time.sleep(KLINE_SLEEP_SECONDS)
        return cache[ts_code].get(trade_date)

    return fetch


def load_kpl_truth(ts_code: str, trade_date: str) -> dict[str, Any]:
    stock_id = normalize_ts_code(ts_code).split(".")[0]
    path = KPL_TRACK_DIR / f"redball_{stock_id}_{trade_date}.json"
    if not path.exists():
        return {"status": "missing", "source": "none"}
    payload = json_object(path)
    active_buy = numeric(payload.get("activeBuy"))
    active_sell_raw = numeric(payload.get("ActiveSell"))
    active_sell = None if active_sell_raw is None else abs(active_sell_raw)
    ratio = None
    if active_buy is not None and active_sell is not None and active_buy + active_sell > 0:
        ratio = round(active_buy / (active_buy + active_sell), 4)
    big_order_buy = numeric(payload.get("ZJB"))
    big_order_sell = numeric(payload.get("ZJS"))
    net_money = None
    if big_order_buy is not None and big_order_sell is not None:
        net_money = round(big_order_buy + big_order_sell, 2)
    return {
        "status": "ok",
        "source": path.name,
        "active_buy_ratio": ratio,
        "net_money": net_money,
        "active_buy": active_buy,
        "active_sell": active_sell_raw,
        "big_order_buy": big_order_buy,
        "big_order_sell": big_order_sell,
        "time2": payload.get("time2"),
    }


def previous_trade_days(trade_days: list[str], trade_date: str, count: int) -> list[str]:
    if trade_date not in trade_days:
        return []
    index = trade_days.index(trade_date)
    start_index = max(0, index - count)
    return trade_days[start_index:index]


def same_slot_volume_ratio(
    ts_code: str,
    trade_date: str,
    breakout_time: datetime,
    trade_days: list[str],
    fetch_bars: Any,
    breakout_bar_volume: float,
) -> tuple[float | None, int]:
    slot = breakout_time.strftime("%H:%M:%S")
    previous_days = previous_trade_days(trade_days, trade_date, 5)
    slot_volumes: list[float] = []
    for prev_date in previous_days:
        rows = fetch_bars(ts_code, prev_date)
        for row in rows:
            if row["time"].strftime("%H:%M:%S") == slot:
                slot_volumes.append(float(row["volume"]))
                break
    if not slot_volumes:
        return None, 0
    baseline = sum(slot_volumes) / len(slot_volumes)
    if baseline <= 0:
        return None, len(slot_volumes)
    return round(breakout_bar_volume / baseline, 4), len(slot_volumes)


def compute_limit_headroom_pct(close_price: float, pre_close: float | None, ts_code: str, name: str) -> float | None:
    limit_pct = stock_limit_pct(ts_code, name)
    if pre_close is None or pre_close <= 0 or limit_pct is None or limit_pct <= 0:
        return None
    limit_up = round(pre_close * (1.0 + limit_pct), 2)
    if close_price <= 0:
        return None
    return round((limit_up - close_price) / close_price * 100.0, 4)


def detect_breakout_events(
    candidate: Candidate,
    bars: list[dict[str, Any]],
    trade_days: list[str],
    fetch_bars: Any,
    fetch_pre_close: Any,
) -> list[BreakoutEvent]:
    if len(bars) < 1:
        return []
    kpl_truth = load_kpl_truth(candidate.ts_code, candidate.trade_date)
    pre_close = fetch_pre_close(candidate.ts_code, candidate.trade_date)
    events: list[BreakoutEvent] = []
    for index, row in enumerate(bars):
        close_price = float(row["close"])
        previous_close = float(bars[index - 1]["close"]) if index > 0 else float(row["open"])
        if previous_close > candidate.trigger_price or close_price <= candidate.trigger_price:
            continue
        breakout_time = row["time"]
        breakout_volume = float(row["volume"])
        volume_ratio, baseline_days = same_slot_volume_ratio(
            candidate.ts_code,
            candidate.trade_date,
            breakout_time,
            trade_days,
            fetch_bars,
            breakout_volume,
        )
        limit_headroom = compute_limit_headroom_pct(close_price, pre_close, candidate.ts_code, candidate.name)
        later_rows = bars[index + 1 :]
        last_close = float(bars[-1]["close"])
        failed_breakout = any(float(item["close"]) < candidate.trigger_price for item in later_rows)
        ret_close_pct = round((last_close - close_price) / close_price * 100.0, 4)
        events.append(
            BreakoutEvent(
                trade_date=candidate.trade_date,
                ts_code=candidate.ts_code,
                name=candidate.name,
                source_family=candidate.source_family,
                candidate_source=candidate.candidate_source,
                breakout_time=breakout_time.strftime("%Y-%m-%d %H:%M:%S"),
                breakout_close=close_price,
                trigger_price=candidate.trigger_price,
                support_price=candidate.support_price,
                stop_price=candidate.stop_price,
                target_price=candidate.target_price,
                volume_ratio=volume_ratio,
                baseline_days=baseline_days,
                active_buy_ratio=numeric(kpl_truth.get("active_buy_ratio")),
                net_money=numeric(kpl_truth.get("net_money")),
                limit_headroom_pct=limit_headroom,
                ret_close_pct=ret_close_pct,
                failed_breakout=failed_breakout,
            )
        )
    return events


def percentile_rank(values: list[float], threshold: float) -> float | None:
    if not values:
        return None
    less_or_equal = sum(1 for value in values if value <= threshold)
    return round(less_or_equal / len(values) * 100.0, 1)


def bucket_label(value: float, edges: tuple[float, ...]) -> str:
    if value < edges[0]:
        return f"<{edges[0]}"
    for left, right in zip(edges, edges[1:]):
        if left <= value < right:
            return f"{left}-{right}"
    return f">={edges[-1]}"


def summarize_bucketed_metric(events: list[BreakoutEvent], feature_name: str, bucket_edges: tuple[float, ...]) -> list[dict[str, Any]]:
    buckets: dict[str, list[BreakoutEvent]] = {}
    for event in events:
        feature_value = getattr(event, feature_name)
        if feature_value is None:
            continue
        label = bucket_label(float(feature_value), bucket_edges)
        buckets.setdefault(label, []).append(event)
    summary: list[dict[str, Any]] = []
    for label, rows in sorted(buckets.items(), key=lambda item: item[0]):
        returns = [row.ret_close_pct for row in rows]
        summary.append(
            {
                "bucket": label,
                "n": len(rows),
                "hit_positive_close_rate": round(sum(1 for row in rows if row.ret_close_pct > 0) / len(rows), 4),
                "avg_ret_close_pct": round(sum(returns) / len(returns), 4),
                "median_ret_close_pct": round(statistics.median(returns), 4),
                "failed_breakout_rate": round(sum(1 for row in rows if row.failed_breakout) / len(rows), 4),
            }
        )
    return summary


def current_gate_passes(event: BreakoutEvent, volume_ratio: float, active_buy_ratio: float, headroom_pct: float) -> bool:
    if event.volume_ratio is None or event.active_buy_ratio is None or event.limit_headroom_pct is None:
        return False
    if event.volume_ratio < volume_ratio:
        return False
    if event.active_buy_ratio < active_buy_ratio:
        return False
    if event.limit_headroom_pct < headroom_pct:
        return False
    if event.net_money is None or event.net_money <= 0:
        return False
    return True


def gate_metrics(events: list[BreakoutEvent], volume_ratio: float, active_buy_ratio: float, headroom_pct: float) -> dict[str, Any]:
    passed = [event for event in events if current_gate_passes(event, volume_ratio, active_buy_ratio, headroom_pct)]
    if not passed:
        return {
            "pass_count": 0,
            "pass_rate": 0.0,
            "hit_positive_close_rate": None,
            "avg_ret_close_pct": None,
            "failed_breakout_rate": None,
        }
    returns = [event.ret_close_pct for event in passed]
    return {
        "pass_count": len(passed),
        "pass_rate": round(len(passed) / len(events), 4) if events else 0.0,
        "hit_positive_close_rate": round(sum(1 for event in passed if event.ret_close_pct > 0) / len(passed), 4),
        "avg_ret_close_pct": round(sum(returns) / len(returns), 4),
        "failed_breakout_rate": round(sum(1 for event in passed if event.failed_breakout) / len(passed), 4),
    }


def rounded_quantiles(values: list[float], multipliers: tuple[float, ...], digits: int) -> list[float]:
    if not values:
        return []
    sorted_values = sorted(values)
    result: set[float] = set()
    for multiplier in multipliers:
        index = int(round((len(sorted_values) - 1) * multiplier))
        index = max(0, min(index, len(sorted_values) - 1))
        result.add(round(sorted_values[index], digits))
    return sorted(result)


def choose_thresholds(events: list[BreakoutEvent]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    current_metrics = gate_metrics(
        events,
        CURRENT_THRESHOLDS["volume_ratio"],
        CURRENT_THRESHOLDS["active_buy_ratio"],
        CURRENT_THRESHOLDS["limit_headroom_pct"],
    )
    volume_values = [float(event.volume_ratio) for event in events if event.volume_ratio is not None]
    active_values = [float(event.active_buy_ratio) for event in events if event.active_buy_ratio is not None]
    headroom_values = [float(event.limit_headroom_pct) for event in events if event.limit_headroom_pct is not None]
    volume_candidates = sorted(set([CURRENT_THRESHOLDS["volume_ratio"], *rounded_quantiles(volume_values, (0.35, 0.45, 0.5, 0.6, 0.7), 2)]))
    active_candidates = sorted(set([CURRENT_THRESHOLDS["active_buy_ratio"], *rounded_quantiles(active_values, (0.35, 0.45, 0.5, 0.6, 0.7), 2)]))
    headroom_candidates = sorted(set([CURRENT_THRESHOLDS["limit_headroom_pct"], *rounded_quantiles(headroom_values, (0.1, 0.16, 0.2, 0.25, 0.33, 0.4), 2)]))

    primary_choice: tuple[float, float, float, dict[str, Any], float] | None = None
    observe_choice: tuple[float, float, float, dict[str, Any], float] | None = None
    min_primary_n = max(8, min(15, len(events) // 5 if events else 8))
    min_observe_n = max(10, min(18, len(events) // 4 if events else 10))

    for volume_ratio in volume_candidates:
        for active_buy_ratio in active_candidates:
            for headroom_pct in headroom_candidates:
                metrics = gate_metrics(events, volume_ratio, active_buy_ratio, headroom_pct)
                pass_count = int(metrics["pass_count"])
                hit_rate = float(metrics["hit_positive_close_rate"] or 0.0)
                avg_ret = float(metrics["avg_ret_close_pct"] or 0.0)
                fail_rate = float(metrics["failed_breakout_rate"] or 0.0)
                primary_score = hit_rate * 100.0 + avg_ret * 8.0 - fail_rate * 35.0 + min(pass_count, 20) * 0.4
                observe_score = pass_count * 0.8 + hit_rate * 35.0 + avg_ret * 5.0 - fail_rate * 20.0
                if pass_count >= min_primary_n:
                    if primary_choice is None or primary_score > primary_choice[4]:
                        primary_choice = (volume_ratio, active_buy_ratio, headroom_pct, metrics, primary_score)
                if pass_count >= min_observe_n:
                    if observe_choice is None or observe_score > observe_choice[4]:
                        observe_choice = (volume_ratio, active_buy_ratio, headroom_pct, metrics, observe_score)

    if primary_choice is None:
        primary_choice = (
            CURRENT_THRESHOLDS["volume_ratio"],
            CURRENT_THRESHOLDS["active_buy_ratio"],
            CURRENT_THRESHOLDS["limit_headroom_pct"],
            current_metrics,
            0.0,
        )
    if observe_choice is None:
        observe_choice = primary_choice

    primary = {
        "volume_ratio": primary_choice[0],
        "active_buy_ratio": primary_choice[1],
        "limit_headroom_pct": primary_choice[2],
        "decision": "data_driven_grid_search",
        "gate_metrics": primary_choice[3],
    }
    observe_only = {
        "volume_ratio": observe_choice[0],
        "active_buy_ratio": observe_choice[1],
        "limit_headroom_pct": observe_choice[2],
        "decision": "higher_recall_grid_search",
        "gate_metrics": observe_choice[3],
    }
    current = {
        "volume_ratio": CURRENT_THRESHOLDS["volume_ratio"],
        "active_buy_ratio": CURRENT_THRESHOLDS["active_buy_ratio"],
        "limit_headroom_pct": CURRENT_THRESHOLDS["limit_headroom_pct"],
        "gate_metrics": current_metrics,
    }
    return current, primary, observe_only


def report_status(candidate_days_covered: int) -> str:
    if candidate_days_covered <= 0:
        raise RuntimeError("no candidate days covered; cannot produce full_history calibration report")
    return "full_history"


def write_report_files(payload: dict[str, Any], markdown_lines: list[str], start_date: str, end_date: str) -> tuple[Path, Path]:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = REPORT_DIR / f"f4_breakout_calibration_{start_date}_{end_date}_{timestamp}.json"
    md_path = REPORT_DIR / f"f4_breakout_calibration_{start_date}_{end_date}_{timestamp}.md"
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text("\n".join(markdown_lines) + "\n", encoding="utf-8")
    return json_path, md_path


def build_markdown(payload: dict[str, Any]) -> list[str]:
    lines = [
        f"# F4 breakout calibration {payload['start_date']} - {payload['end_date']}",
        "",
        f"- status: `{payload['status']}`",
        f"- generated_at: `{payload['generated_at']}`",
        f"- smoke_test: `{payload['smoke_test']['ts_code']}` {payload['smoke_test']['trade_date']} rows={payload['smoke_test']['rows']}",
        "",
        "## Coverage",
        "",
        f"- requested_trade_days: {payload['coverage']['requested_trade_days']}",
        f"- covered_candidate_days: {payload['coverage']['covered_candidate_days']}",
        f"- skipped_trade_days: {payload['coverage']['skipped_trade_days']}",
        f"- breakout_samples_total: {payload['coverage']['breakout_samples_total']}",
        f"- breakout_samples_with_volume_baseline: {payload['coverage']['breakout_samples_with_volume_baseline']}",
        f"- breakout_samples_with_kpl_truth: {payload['coverage']['breakout_samples_with_kpl_truth']}",
        f"- breakout_samples_missing_kpl_truth: {payload['coverage']['breakout_samples_missing_kpl_truth']}",
        f"- breakout_samples_all_three_dimensions: {payload['coverage']['breakout_samples_all_three_dimensions']}",
        "",
        "## Threshold Percentiles",
        "",
        f"- volume_ratio @1.5: {payload['current_threshold_percentiles']['volume_ratio']}% vs offline proxy {OFFLINE_PROXY_PERCENTILES['volume_ratio']}%",
        f"- active_buy_ratio @0.50: {payload['current_threshold_percentiles']['active_buy_ratio']}% vs offline proxy {OFFLINE_PROXY_PERCENTILES['active_buy_ratio']}%",
        f"- limit_headroom_pct @2.0: {payload['current_threshold_percentiles']['limit_headroom_pct']}% vs offline proxy {OFFLINE_PROXY_PERCENTILES['limit_headroom_pct']}%",
        "",
        "## Recommended Values",
        "",
        f"- primary: {json.dumps(payload['recommended_values_primary'], ensure_ascii=False)}",
        f"- observe_only: {json.dumps(payload['recommended_values_observe_only'], ensure_ascii=False)}",
        "",
        "## Joint Gate",
        "",
        f"- current: {json.dumps(payload['joint_gate']['current_thresholds'], ensure_ascii=False)}",
        f"- primary: {json.dumps(payload['joint_gate']['recommended_primary'], ensure_ascii=False)}",
        f"- observe_only: {json.dumps(payload['joint_gate']['recommended_observe_only'], ensure_ascii=False)}",
        "",
        "## Limitations",
    ]
    for note in payload["limitations"]:
        lines.append(f"- {note}")
    return lines


def main() -> None:
    args = parse_args()
    trade_days = read_trade_days(str(args.end_date), int(args.lookback_trading_days))
    if not trade_days:
        raise RuntimeError("no trading days resolved")
    smoke = smoke_test_relay(str(args.smoke_symbol), str(args.smoke_date))
    fetch_bars = build_kline_fetcher()
    fetch_pre_close = build_pre_close_fetcher(trade_days[0], trade_days[-1])

    coverage_days: list[dict[str, Any]] = []
    skipped_days: list[dict[str, Any]] = []
    kline_fetch_errors: list[dict[str, Any]] = []
    all_events: list[BreakoutEvent] = []

    for trade_date in trade_days:
        candidates, day_coverage = load_candidates_for_day(trade_date)
        if not candidates:
            skipped_days.append({"trade_date": trade_date, "reason": "no_candidate_files_with_boundaries"})
            continue
        coverage_days.append(day_coverage)
        for candidate in candidates:
            try:
                bars = fetch_bars(candidate.ts_code, candidate.trade_date)
            except Exception as exc:
                kline_fetch_errors.append(
                    {
                        "trade_date": trade_date,
                        "ts_code": candidate.ts_code,
                        "candidate_source": candidate.candidate_source,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )
                continue
            if not bars:
                continue
            all_events.extend(detect_breakout_events(candidate, bars, trade_days, fetch_bars, fetch_pre_close))

    volume_ready_events = [event for event in all_events if event.volume_ratio is not None]
    kpl_ready_events = [event for event in all_events if event.active_buy_ratio is not None and event.net_money is not None]
    consistent_events = [
        event
        for event in all_events
        if event.volume_ratio is not None and event.active_buy_ratio is not None and event.net_money is not None and event.limit_headroom_pct is not None
    ]

    volume_percentile = percentile_rank([float(event.volume_ratio) for event in volume_ready_events], CURRENT_THRESHOLDS["volume_ratio"])
    active_percentile = percentile_rank([float(event.active_buy_ratio) for event in kpl_ready_events], CURRENT_THRESHOLDS["active_buy_ratio"])
    headroom_percentile = percentile_rank([float(event.limit_headroom_pct) for event in consistent_events], CURRENT_THRESHOLDS["limit_headroom_pct"])

    current_gate, primary_gate, observe_gate = choose_thresholds(consistent_events)
    payload = {
        "report_type": "f4_breakout_threshold_calibration",
        "status": report_status(len(coverage_days)),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start_date": trade_days[0],
        "end_date": trade_days[-1],
        "smoke_test": smoke,
        "current_thresholds": CURRENT_THRESHOLDS,
        "current_threshold_percentiles": {
            "volume_ratio": volume_percentile,
            "active_buy_ratio": active_percentile,
            "limit_headroom_pct": headroom_percentile,
            "offline_proxy_reference": OFFLINE_PROXY_PERCENTILES,
        },
        "recommended_values_primary": {
            "volume_ratio": primary_gate["volume_ratio"],
            "active_buy_ratio": primary_gate["active_buy_ratio"],
            "limit_headroom_pct": primary_gate["limit_headroom_pct"],
            "decision": primary_gate["decision"],
        },
        "recommended_values_observe_only": {
            "volume_ratio": observe_gate["volume_ratio"],
            "active_buy_ratio": observe_gate["active_buy_ratio"],
            "limit_headroom_pct": observe_gate["limit_headroom_pct"],
            "decision": observe_gate["decision"],
        },
        "coverage": {
            "requested_trade_days": len(trade_days),
            "covered_candidate_days": len(coverage_days),
            "skipped_trade_days": len(skipped_days),
            "skipped_day_details": skipped_days,
            "candidate_day_details": coverage_days,
            "breakout_samples_total": len(all_events),
            "breakout_samples_with_volume_baseline": len(volume_ready_events),
            "breakout_samples_with_kpl_truth": len(kpl_ready_events),
            "breakout_samples_missing_kpl_truth": len(all_events) - len(kpl_ready_events),
            "breakout_samples_all_three_dimensions": len(consistent_events),
            "kline_fetch_errors": kline_fetch_errors,
            "breakout_by_trade_date": {
                trade_date: sum(1 for event in all_events if event.trade_date == trade_date)
                for trade_date in sorted({event.trade_date for event in all_events})
            },
            "breakout_by_source_family": {
                source_family: sum(1 for event in all_events if event.source_family == source_family)
                for source_family in sorted({event.source_family for event in all_events})
            },
            "baseline_days_distribution": {
                str(days): sum(1 for event in volume_ready_events if event.baseline_days == days)
                for days in sorted({event.baseline_days for event in volume_ready_events})
            },
        },
        "limitations": [
            "5min bars sourced from relay kline (EM, lmt=3000 ≈ 63 trading days, fqt=0) because tushare stk_mins is quota-limited to 1 call/hour on the current token; pre_close from tushare pro.daily.",
            "Only daily candidate files with explicit trigger boundaries were included; THS self-selected names without boundaries were excluded by design.",
            "opening_scenario used the earliest intraday snapshot file for each day to avoid forward-looking trigger leakage.",
            "KPL truth uses redball daily cache top-level activeBuy/ActiveSell/ZJB/ZJS when available; samples without those files stay in a missing-KPL bucket.",
            "The requested 60-trading-day window reaches further back than current dated watchlist artifacts; missing trade days are reported in coverage.",
        ],
        "metrics": {
            "volume_ratio_buckets": summarize_bucketed_metric(volume_ready_events, "volume_ratio", VOLUME_BUCKETS),
            "active_buy_ratio_buckets": summarize_bucketed_metric(kpl_ready_events, "active_buy_ratio", ACTIVE_BUY_BUCKETS),
            "limit_headroom_buckets": summarize_bucketed_metric(consistent_events, "limit_headroom_pct", HEADROOM_BUCKETS),
        },
        "joint_gate": {
            "consistent_sample_n": len(consistent_events),
            "current_thresholds": current_gate,
            "recommended_primary": primary_gate,
            "recommended_observe_only": observe_gate,
        },
        "sample_examples": [asdict(event) for event in all_events[:20]],
    }
    markdown_lines = build_markdown(payload)
    json_path, md_path = write_report_files(payload, markdown_lines, trade_days[0], trade_days[-1])
    json.loads(json_path.read_text(encoding="utf-8"))
    print(json.dumps({"json_path": str(json_path), "md_path": str(md_path), "status": payload["status"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
