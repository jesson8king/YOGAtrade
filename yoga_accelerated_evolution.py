#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only accelerated evolution ledger from data harbor picks.

This script turns the daily data harbor review into a small shadow portfolio
review. It does not route candidates to stock_pipeline, AI Gate, BUY, alerts,
or production actions.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
DAILY_DATA_PATH = BASE_PATH / "factor_backtest" / "data" / "daily_20260214_20260515.csv"
STOCK_BASIC_PATH = BASE_PATH / "factor_backtest" / "data" / "stock_basic.csv"
SCHEDULER_DB_PATH = TRACK_PATH / "scheduler.db"
SCHEMA_VERSION = "accelerated_evolution_shadow_v1"
MAX_CANDIDATES = 5
MARKET_PROXY_CODE = "510300.SH"
SOURCE_DATA_HARBOR_SAMPLE = "data_harbor_sample"
SOURCE_KPL_RESONANCE = "kpl_resonance"
SOURCE_CATALYST_HUNTER = "catalyst_hunter"
SOURCE_SECTOR_CARRY = "sector_carry"

sys.path.insert(0, str(BASE_PATH))

from yoga_runtime import write_task_status


class Candidate(TypedDict):
    name: str
    ts_code: str
    source: str
    source_tags: list[str]
    source_tag_reasons: dict[str, str]
    role: str
    sector: str
    reason: str
    confirm_condition: dict[str, str]
    invalidate_condition: dict[str, str]


class PriceRow(TypedDict):
    ts_code: str
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    pct_chg: float


class Outcome(TypedDict):
    status: str
    entry_date: str
    entry_price: float | None
    t1_date: str
    t1_high_pct: float | None
    t1_low_pct: float | None
    t1_close_pct: float | None
    t2_date: str
    t2_high_pct: float | None
    t2_low_pct: float | None
    t2_close_pct: float | None
    max_high_pct: float | None
    max_drawdown_pct: float | None
    hit_3pct: bool
    hit_5pct: bool
    hit_8pct: bool
    stop_2pct: bool


class LedgerRow(TypedDict):
    candidate: Candidate
    outcome: Outcome
    minute_confirmation_plan: dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only accelerated evolution shadow ledger.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Signal date as YYYYMMDD. Defaults to latest data harbor review.")
    parser.add_argument("--write", action="store_true", help="Write JSON/Markdown outputs under track/ and output/.")
    return parser.parse_args(argv)


def date_key(raw: str) -> str:
    value = str(raw).strip().replace("-", "")
    if not re.fullmatch(r"\d{8}", value):
        raise ValueError(f"invalid date: {raw}")
    return value


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return {}
    return data


def latest_review_date() -> str:
    paths = sorted(TRACK_PATH.glob("data_harbor_daily_review_*.json"))
    dates: list[str] = []
    for path in paths:
        match = re.search(r"data_harbor_daily_review_(\d{8})\.json$", path.name)
        if match:
            dates.append(match.group(1))
    if not dates:
        raise FileNotFoundError("no data_harbor_daily_review_YYYYMMDD.json files found")
    return dates[-1]


def load_name_to_code() -> dict[str, str]:
    out: dict[str, str] = {}
    if not STOCK_BASIC_PATH.exists():
        return out
    with STOCK_BASIC_PATH.open("r", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            name = str(row.get("name") or "").strip()
            ts_code = str(row.get("ts_code") or "").strip().upper()
            if name and ts_code:
                out[name] = ts_code
    return out


def safe_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def load_price_rows() -> tuple[dict[str, dict[str, PriceRow]], list[str]]:
    by_code: dict[str, dict[str, PriceRow]] = {}
    dates: set[str] = set()
    if not DAILY_DATA_PATH.exists():
        return by_code, []
    with DAILY_DATA_PATH.open("r", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            ts_code = str(row.get("ts_code") or "").strip().upper()
            trade_date = str(row.get("trade_date") or "").strip()
            if not ts_code or not trade_date:
                continue
            open_price = safe_float(row.get("open"))
            high = safe_float(row.get("high"))
            low = safe_float(row.get("low"))
            close = safe_float(row.get("close"))
            pct_chg = safe_float(row.get("pct_chg"))
            if open_price is None or high is None or low is None or close is None or pct_chg is None:
                continue
            dates.add(trade_date)
            by_code.setdefault(ts_code, {})[trade_date] = {
                "ts_code": ts_code,
                "trade_date": trade_date,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                "pct_chg": pct_chg,
            }
    return by_code, sorted(dates)


def next_trade_date(trade_dates: list[str], current_date: str, offset: int) -> str:
    later = [item for item in trade_dates if item > current_date]
    if len(later) < offset:
        return ""
    return later[offset - 1]


def pct_return(price: float | None, entry_price: float | None) -> float | None:
    if price is None or entry_price is None or entry_price <= 0:
        return None
    return round((price - entry_price) / entry_price * 100.0, 2)


def outcome_for(ts_code: str, signal_date: str, price_index: dict[str, dict[str, PriceRow]], trade_dates: list[str]) -> Outcome:
    code_rows = price_index.get(ts_code, {})
    entry = code_rows.get(signal_date)
    entry_price = entry["close"] if entry else None
    t1_date = next_trade_date(trade_dates, signal_date, 1)
    t2_date = next_trade_date(trade_dates, signal_date, 2)
    t1 = code_rows.get(t1_date) if t1_date else None
    t2 = code_rows.get(t2_date) if t2_date else None

    t1_high = pct_return(t1["high"] if t1 else None, entry_price)
    t1_low = pct_return(t1["low"] if t1 else None, entry_price)
    t1_close = pct_return(t1["close"] if t1 else None, entry_price)
    t2_high = pct_return(t2["high"] if t2 else None, entry_price)
    t2_low = pct_return(t2["low"] if t2 else None, entry_price)
    t2_close = pct_return(t2["close"] if t2 else None, entry_price)
    high_values = [item for item in (t1_high, t2_high) if item is not None]
    low_values = [item for item in (t1_low, t2_low) if item is not None]
    max_high = max(high_values) if high_values else None
    max_drawdown = min(low_values) if low_values else None
    status = "pending"
    if entry_price is None:
        status = "missing_entry_price"
    elif t1 is not None or t2 is not None:
        status = "evaluated"
    return {
        "status": status,
        "entry_date": signal_date,
        "entry_price": round(entry_price, 3) if entry_price is not None else None,
        "t1_date": t1_date,
        "t1_high_pct": t1_high,
        "t1_low_pct": t1_low,
        "t1_close_pct": t1_close,
        "t2_date": t2_date,
        "t2_high_pct": t2_high,
        "t2_low_pct": t2_low,
        "t2_close_pct": t2_close,
        "max_high_pct": max_high,
        "max_drawdown_pct": max_drawdown,
        "hit_3pct": bool(max_high is not None and max_high >= 3.0),
        "hit_5pct": bool(max_high is not None and max_high >= 5.0),
        "hit_8pct": bool(max_high is not None and max_high >= 8.0),
        "stop_2pct": bool(max_drawdown is not None and max_drawdown <= -2.0),
    }


def sector_for_stock(review: dict[str, Any], stock_name: str) -> str:
    for sector in review.get("top_sectors") or []:
        if not isinstance(sector, dict):
            continue
        stocks = sector.get("stocks") or []
        if stock_name in stocks:
            return str(sector.get("name") or "")
    return ""


def add_candidate(candidates: list[Candidate], seen_names: set[str], candidate: Candidate) -> None:
    if not candidate["name"] or candidate["name"] in seen_names:
        return
    candidates.append(candidate)
    seen_names.add(candidate["name"])


def catalyst_candidates(signal_date: str) -> dict[str, dict[str, Any]]:
    path = TRACK_PATH / f"catalyst_hunter_{signal_date}.json"
    payload = read_json(path)
    rows = payload.get("candidates") or []
    if not isinstance(rows, list):
        return {}
    by_code: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = str(row.get("ts_code") or "").strip().upper()
        name = str(row.get("name") or "").strip()
        if ts_code:
            by_code[ts_code] = row
        if name and name not in by_code:
            by_code[name] = row
    return by_code


def confluence_candidates(signal_date: str) -> dict[str, dict[str, Any]]:
    path = TRACK_PATH / f"confluence_{signal_date}.json"
    payload = read_json(path)
    rows = payload.get("candidates") or []
    if not isinstance(rows, list):
        return {}
    by_code: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = str(row.get("ts_code") or "").strip().upper()
        name = str(row.get("name") or "").strip()
        if ts_code:
            by_code[ts_code] = row
        if name and name not in by_code:
            by_code[name] = row
    return by_code


def build_kpl_resonance_index(review: dict[str, Any], signal_date: str) -> dict[str, set[str]]:
    stock_names: set[str] = set()
    sector_names: set[str] = set()
    supplement = review.get("kpl_supplement")
    if isinstance(supplement, dict):
        morning_bidding = supplement.get("morning_bidding") or []
        for row in morning_bidding:
            if isinstance(row, dict):
                name = str(row.get("name") or "").strip()
                if name:
                    stock_names.add(name)
        sector_stock_auction = supplement.get("sector_stock_auction") or []
        for sector_row in sector_stock_auction:
            if not isinstance(sector_row, dict):
                continue
            sector_name = str(sector_row.get("name") or "").strip()
            if sector_name:
                sector_names.add(sector_name)
            for stock_row in sector_row.get("rows") or []:
                if isinstance(stock_row, dict):
                    name = str(stock_row.get("name") or "").strip()
                    if name:
                        stock_names.add(name)
        sector_pankou = supplement.get("sector_pankou") or []
        for row in sector_pankou:
            if isinstance(row, dict):
                sector_name = str(row.get("name") or "").strip()
                if sector_name:
                    sector_names.add(sector_name)
        sector_concepts = supplement.get("sector_concepts") or []
        for row in sector_concepts:
            if isinstance(row, dict):
                sector_name = str(row.get("sector_name") or "").strip()
                if sector_name:
                    sector_names.add(sector_name)
    post_review = read_json(TRACK_PATH / f"kpl_post_review_{signal_date}.json")
    sector_dragons = post_review.get("sector_dragons")
    if isinstance(sector_dragons, dict):
        for key in sector_dragons:
            sector_name = str(key).strip()
            if sector_name:
                sector_names.add(sector_name)
    confluence = confluence_candidates(signal_date)
    stock_names.update(name for name in confluence if "." not in name)
    return {"stock_names": stock_names, "sector_names": sector_names}


def append_source_tag(candidate: Candidate, tag: str, reason: str) -> None:
    if tag not in candidate["source_tags"]:
        candidate["source_tags"].append(tag)
    candidate["source_tag_reasons"][tag] = reason


def enrich_candidate_sources(candidate: Candidate, signal_date: str, kpl_index: dict[str, set[str]], catalyst_index: dict[str, dict[str, Any]]) -> Candidate:
    name = candidate["name"]
    ts_code = candidate["ts_code"]
    sector = candidate["sector"]
    if candidate["source"] == "data_harbor_sample":
        append_source_tag(candidate, SOURCE_DATA_HARBOR_SAMPLE, "selected from data_harbor_daily_review samples")
    if candidate["source"] in {"data_harbor_continuation", "data_harbor_top_sector"}:
        append_source_tag(candidate, SOURCE_SECTOR_CARRY, "selected from continuation/top sector carry context")
    stock_names = kpl_index.get("stock_names") or set()
    sector_names = kpl_index.get("sector_names") or set()
    if name in stock_names:
        append_source_tag(candidate, SOURCE_KPL_RESONANCE, "matched KPL stock-level evidence")
    elif sector and sector in sector_names:
        append_source_tag(candidate, SOURCE_KPL_RESONANCE, "matched KPL sector-level evidence")
    catalyst_row = catalyst_index.get(ts_code) or catalyst_index.get(name)
    if isinstance(catalyst_row, dict):
        append_source_tag(candidate, SOURCE_CATALYST_HUNTER, "matched catalyst_hunter same-day candidate list")
    return candidate


def extract_candidates(review: dict[str, Any], name_to_code: dict[str, str], signal_date: str) -> list[Candidate]:
    candidates: list[Candidate] = []
    seen_names: set[str] = set()
    kpl_index = build_kpl_resonance_index(review, signal_date)
    catalyst_index = catalyst_candidates(signal_date)
    samples = review.get("samples") or []
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        name = str(sample.get("name") or "").strip()
        if name not in name_to_code:
            continue
        add_candidate(
            candidates,
            seen_names,
            enrich_candidate_sources(
                {
                "name": name,
                "ts_code": name_to_code[name],
                "source": SOURCE_DATA_HARBOR_SAMPLE,
                "source_tags": [],
                "source_tag_reasons": {},
                "role": str(sample.get("role") or "数据港关键样本"),
                "sector": sector_for_stock(review, name),
                "reason": str(sample.get("trigger") or sample.get("close") or ""),
                "confirm_condition": {},
                "invalidate_condition": {},
                },
                signal_date,
                kpl_index,
                catalyst_index,
            ),
        )

    continuation = review.get("continuation") or []
    for item in continuation:
        if not isinstance(item, dict):
            continue
        sector_name = str(item.get("name") or "")
        top_stocks: list[str] = []
        for sector in review.get("top_sectors") or []:
            if isinstance(sector, dict) and str(sector.get("name") or "") == sector_name:
                top_stocks = [str(stock) for stock in (sector.get("stocks") or [])]
                break
        for stock_name in top_stocks[:2]:
            if stock_name not in name_to_code:
                continue
            add_candidate(
                candidates,
                seen_names,
                enrich_candidate_sources(
                    {
                    "name": stock_name,
                    "ts_code": name_to_code[stock_name],
                    "source": "data_harbor_continuation",
                    "source_tags": [],
                    "source_tag_reasons": {},
                    "role": f"{sector_name} 次日观察样本",
                    "sector": sector_name,
                    "reason": str(item.get("reason") or item.get("anchor") or ""),
                    "confirm_condition": item.get("confirm_condition") if isinstance(item.get("confirm_condition"), dict) else {},
                    "invalidate_condition": item.get("invalidate_condition") if isinstance(item.get("invalidate_condition"), dict) else {},
                    },
                    signal_date,
                    kpl_index,
                    catalyst_index,
                ),
            )
            if len(candidates) >= MAX_CANDIDATES:
                return candidates

    for sector in review.get("top_sectors") or []:
        if not isinstance(sector, dict):
            continue
        sector_name = str(sector.get("name") or "")
        for stock_name in [str(stock) for stock in (sector.get("stocks") or [])[:2]]:
            if stock_name not in name_to_code:
                continue
            add_candidate(
                candidates,
                seen_names,
                enrich_candidate_sources(
                    {
                    "name": stock_name,
                    "ts_code": name_to_code[stock_name],
                    "source": "data_harbor_top_sector",
                    "source_tags": [],
                    "source_tag_reasons": {},
                    "role": f"{sector_name} 主线锚点",
                    "sector": sector_name,
                    "reason": f"{sector_name} 收盘涨停家数 {sector.get('count', '未知')}，用于次日承接验证。",
                    "confirm_condition": {},
                    "invalidate_condition": {},
                    },
                    signal_date,
                    kpl_index,
                    catalyst_index,
                ),
            )
            if len(candidates) >= MAX_CANDIDATES:
                return candidates
    return candidates[:MAX_CANDIDATES]


def minute_plan(candidate: Candidate) -> dict[str, Any]:
    return {
        "ts_code": candidate["ts_code"],
        "pull_policy": "targeted_only",
        "checkpoints": ["09:45", "10:30", "14:30"],
        "questions": [
            "是否站上观察日收盘价并维持 VWAP 上方",
            "是否放量承接而不是冲高回落",
            "是否强于所属板块与数据港主线",
        ],
        "must_not_pull_full_market": True,
    }


def summarize_rows(rows: list[LedgerRow]) -> dict[str, Any]:
    evaluated = [row for row in rows if row["outcome"]["status"] == "evaluated"]
    pending = [row for row in rows if row["outcome"]["status"] == "pending"]
    hit_3 = [row for row in evaluated if row["outcome"]["hit_3pct"]]
    hit_5 = [row for row in evaluated if row["outcome"]["hit_5pct"]]
    stopped = [row for row in evaluated if row["outcome"]["stop_2pct"]]
    max_high_values = [row["outcome"]["max_high_pct"] for row in evaluated if row["outcome"]["max_high_pct"] is not None]
    drawdown_values = [row["outcome"]["max_drawdown_pct"] for row in evaluated if row["outcome"]["max_drawdown_pct"] is not None]
    return {
        "candidate_count": len(rows),
        "evaluated_count": len(evaluated),
        "pending_count": len(pending),
        "hit_3pct_count": len(hit_3),
        "hit_5pct_count": len(hit_5),
        "stop_2pct_count": len(stopped),
        "hit_3pct_rate": round(len(hit_3) / len(evaluated), 4) if evaluated else None,
        "hit_5pct_rate": round(len(hit_5) / len(evaluated), 4) if evaluated else None,
        "stop_2pct_rate": round(len(stopped) / len(evaluated), 4) if evaluated else None,
        "avg_max_high_pct": round(sum(max_high_values) / len(max_high_values), 2) if max_high_values else None,
        "avg_max_drawdown_pct": round(sum(drawdown_values) / len(drawdown_values), 2) if drawdown_values else None,
    }


def scheduler_pressure(signal_date: str) -> list[dict[str, Any]]:
    if not SCHEDULER_DB_PATH.exists():
        return []
    conn = sqlite3.connect(str(SCHEDULER_DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT date, schedule_time, task_name, engine, method, status, exit_code, error
            FROM task_runs
            WHERE date >= ? AND status IN ('FAILED', 'BLOCKED')
            ORDER BY date DESC, schedule_time DESC
            LIMIT 30
            """,
            (signal_date,),
        ).fetchall()
    finally:
        conn.close()
    findings: list[dict[str, Any]] = []
    for row in rows:
        method = str(row["method"])
        task_name = str(row["task_name"])
        findings.append(
            {
                "date": row["date"],
                "schedule_time": row["schedule_time"],
                "task_name": task_name,
                "engine": row["engine"],
                "method": method,
                "status": row["status"],
                "exit_code": row["exit_code"],
                "error": row["error"],
                "action": "review_or_pause_if_not_used_by_acceleration_loop",
            }
        )
    return findings


def catalyst_pressure(signal_date: str) -> dict[str, Any]:
    path = TRACK_PATH / f"catalyst_hunter_{signal_date}.json"
    data = read_json(path)
    count = data.get("count")
    candidates = data.get("candidates") if isinstance(data.get("candidates"), list) else []
    candidate_count = int(count) if isinstance(count, int) else len(candidates)
    return {
        "source_file": str(path),
        "candidate_count": candidate_count,
        "action": "diagnose_strategy_s7_catalyst_before_spending_more_shadow_cycles" if candidate_count == 0 else "keep_in_parallel_observation",
    }


def build_ledger(signal_date: str) -> dict[str, Any]:
    review_path = TRACK_PATH / f"data_harbor_daily_review_{signal_date}.json"
    review = read_json(review_path)
    if not review:
        raise FileNotFoundError(f"missing data harbor review: {review_path}")
    name_to_code = load_name_to_code()
    price_index, trade_dates = load_price_rows()
    candidates = extract_candidates(review, name_to_code, signal_date)
    rows: list[LedgerRow] = []
    for candidate in candidates:
        outcome = outcome_for(candidate["ts_code"], signal_date, price_index, trade_dates)
        rows.append(
            {
                "candidate": candidate,
                "outcome": outcome,
                "minute_confirmation_plan": minute_plan(candidate),
            }
        )
    minute_codes = [MARKET_PROXY_CODE]
    for row in rows:
        code = str(row["candidate"]["ts_code"])
        if code and code not in minute_codes:
            minute_codes.append(code)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "trading_action_allowed": False,
        "source_review": str(review_path),
        "summary": summarize_rows(rows),
        "minute_watch_set": {
            "policy": "targeted_only",
            "ts_codes": minute_codes,
            "max_codes": len(minute_codes),
            "reason": "Use paid Tushare realtime minute on the HS300 market proxy plus data-harbor-selected samples.",
        },
        "rows": rows,
        "acceleration_pressure": {
            "scheduler_failed_or_blocked": scheduler_pressure(signal_date),
            "catalyst_hunter": catalyst_pressure(signal_date),
        },
        "next_action": "Use this ledger as the daily T+1/T+2 truth loop before promoting any signal to production.",
    }


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, text + "\n")


def render_markdown(ledger: dict[str, Any]) -> str:
    summary = ledger["summary"]
    lines = [
        f"# 加速进化影子账本 | {ledger['signal_date']}",
        "",
        "## 结论",
        f"- 候选数：`{summary['candidate_count']}`，已完成 T+1/T+2 评估：`{summary['evaluated_count']}`，待评估：`{summary['pending_count']}`。",
        f"- T+1/T+2 触及 3%：`{summary['hit_3pct_count']}`，触及 5%：`{summary['hit_5pct_count']}`，触发 -2% 回撤：`{summary['stop_2pct_count']}`。",
        "- 边界：只读影子账本，不接 BUY / AUTO_PASS / AI Gate / stock_pipeline。",
        "",
        "## Tushare 分钟线使用清单",
        f"- 只拉这批样本：`{', '.join(ledger['minute_watch_set']['ts_codes']) or '无'}`。",
        "- 盘中只回答承接、失效、是否强于板块，不做全市场泛拉。",
        "",
        "## 候选与真值",
    ]
    for row in ledger["rows"]:
        candidate = row["candidate"]
        outcome = row["outcome"]
        lines.extend(
            [
                f"### {candidate['name']} | {candidate['ts_code']}",
                f"- 来源：`{candidate['source']}`；角色：{candidate['role']}；板块：`{candidate['sector'] or '未知'}`。",
                f"- 入选理由：{candidate['reason'] or '未记录'}",
                f"- 状态：`{outcome['status']}`；入场参考价：`{outcome['entry_price']}`。",
                f"- T+1：`{outcome['t1_date']}` high `{outcome['t1_high_pct']}` low `{outcome['t1_low_pct']}` close `{outcome['t1_close_pct']}`。",
                f"- T+2：`{outcome['t2_date']}` high `{outcome['t2_high_pct']}` low `{outcome['t2_low_pct']}` close `{outcome['t2_close_pct']}`。",
                f"- 命中：3%=`{outcome['hit_3pct']}`，5%=`{outcome['hit_5pct']}`，8%=`{outcome['hit_8pct']}`，-2%止损=`{outcome['stop_2pct']}`。",
                "",
            ]
        )
    pressure = ledger["acceleration_pressure"]
    lines.extend(
        [
            "## 空转压力",
            f"- catalyst_hunter 当日候选数：`{pressure['catalyst_hunter']['candidate_count']}`；建议：`{pressure['catalyst_hunter']['action']}`。",
            f"- 近期失败/阻塞任务数：`{len(pressure['scheduler_failed_or_blocked'])}`。",
        ]
    )
    for item in pressure["scheduler_failed_or_blocked"][:8]:
        lines.append(
            f"- `{item['date']} {item['schedule_time']}` {item['task_name']} "
            f"`{item['status']}`：{item.get('error') or '无错误文本'}"
        )
    lines.extend(["", "## 下一步", f"- {ledger['next_action']}", ""])
    return "\n".join(lines)


def save_outputs(ledger: dict[str, Any]) -> dict[str, str]:
    signal_date = str(ledger["signal_date"])
    json_path = TRACK_PATH / f"accelerated_evolution_shadow_{signal_date}.json"
    latest_json_path = TRACK_PATH / "accelerated_evolution_shadow_latest.json"
    md_path = OUTPUT_PATH / f"accelerated_evolution_shadow_{signal_date}.md"
    audit_path = TRACK_PATH / f"accelerated_evolution_shadow_{signal_date}.jsonl"
    atomic_write_json(json_path, ledger)
    atomic_write_json(latest_json_path, ledger)
    atomic_write_text(md_path, render_markdown(ledger))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(ledger, ensure_ascii=False, sort_keys=True) + "\n")
    return {"json": str(json_path), "latest_json": str(latest_json_path), "markdown": str(md_path), "audit_jsonl": str(audit_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    signal_date = date_key(str(args.date)) if args.date else latest_review_date()
    ledger = build_ledger(signal_date)
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = save_outputs(ledger)
    summary = ledger["summary"]
    message = (
        f"accelerated evolution shadow built for {signal_date}: "
        f"candidates={summary['candidate_count']} evaluated={summary['evaluated_count']} pending={summary['pending_count']}"
    )
    write_task_status("success", message, outputs=outputs, summary=summary)
    print(json.dumps({"ok": True, "message": message, "outputs": outputs, "summary": summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
