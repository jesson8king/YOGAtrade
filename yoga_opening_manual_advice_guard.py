#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Opening 15-minute manual advice guard for accelerated evolution samples."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
SCHEMA_VERSION = "opening_manual_advice_guard_v1"
MODEL_ID = "deterministic_opening_probability_v1"
DEFAULT_THRESHOLD = 80.0
DEFAULT_DURATION_MINUTES = 15
DEFAULT_POLL_SECONDS = 30

sys.path.insert(0, str(BASE_PATH))

from jaeger_core import get_tushare_pro, urgent_push_wechat
from kpl_nextday_minute_confirm import auction_payload_day
from kpl_nextday_minute_confirm import auction_payload_day_status
from kpl_nextday_minute_confirm import auction_rows
from kpl_nextday_minute_confirm import normalize_date_key
from kpl_nextday_minute_confirm import request_morning_bidding
from kpl_nextday_minute_confirm import get_client as get_kpl_client
from yoga_runtime import write_task_status


class Candidate(TypedDict):
    name: str
    ts_code: str
    role: str
    sector: str
    entry_price: float
    reason: str


class MinuteBar(TypedDict):
    ts_code: str
    time: str
    open: float
    high: float
    low: float
    close: float
    vol: float
    amount: float


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run opening manual advice guard for shadow candidates.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--ledger", default=str(TRACK_PATH / "accelerated_evolution_shadow_latest.json"))
    parser.add_argument("--phase", choices=("auction", "opening"), default="opening")
    parser.add_argument("--duration-minutes", type=int, default=DEFAULT_DURATION_MINUTES)
    parser.add_argument("--poll-seconds", type=int, default=DEFAULT_POLL_SECONDS)
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    parser.add_argument("--once", action="store_true")
    return parser.parse_args(list(argv))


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
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temp_path.replace(path)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def pct(price: float, base: float) -> float:
    if base <= 0.0:
        return 0.0
    return round((price / base - 1.0) * 100.0, 4)


def code6(ts_code: str) -> str:
    return str(ts_code).split(".")[0].strip()


def normalize_bar(row: Mapping[str, Any]) -> MinuteBar:
    ts_code = str(row.get("ts_code") or row.get("code") or "").strip().upper()
    if not ts_code:
        raise ValueError(f"missing ts_code/code in minute row: {row}")
    return {
        "ts_code": ts_code,
        "time": str(row.get("time") or ""),
        "open": float_value(row.get("open")),
        "high": float_value(row.get("high")),
        "low": float_value(row.get("low")),
        "close": float_value(row.get("close")),
        "vol": float_value(row.get("vol")),
        "amount": float_value(row.get("amount")),
    }


def dataframe_rows(dataframe: Any) -> list[MinuteBar]:
    if dataframe is None or bool(getattr(dataframe, "empty", True)):
        return []
    rows: list[MinuteBar] = []
    for row in dataframe.to_dict(orient="records"):
        rows.append(normalize_bar(row))
    return rows


def candidate_rows(ledger: dict[str, Any]) -> list[Candidate]:
    rows = ledger.get("rows", [])
    if not isinstance(rows, list):
        return []
    candidates: list[Candidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        candidate = row.get("candidate", {})
        outcome = row.get("outcome", {})
        if not isinstance(candidate, dict) or not isinstance(outcome, dict):
            continue
        ts_code = str(candidate.get("ts_code", "")).strip().upper()
        name = str(candidate.get("name", ""))
        entry_price = float_value(outcome.get("entry_price"))
        if not ts_code or not name or entry_price <= 0.0:
            continue
        candidates.append(
            {
                "name": name,
                "ts_code": ts_code,
                "role": str(candidate.get("role", "")),
                "sector": str(candidate.get("sector", "")),
                "entry_price": entry_price,
                "reason": str(candidate.get("reason", "")),
            }
        )
    return candidates


def role_weight(role: str) -> float:
    if "市场最强锚样本" in role:
        return 14.0
    if "持续性观察样本" in role:
        return 12.0
    return 6.0


def cumulative_vwap(rows: list[MinuteBar]) -> float:
    amount = sum(float_value(row.get("amount")) for row in rows)
    volume = sum(float_value(row.get("vol")) for row in rows)
    if volume <= 0.0:
        return 0.0
    return round(amount / volume, 4)


def first_time_above(rows: list[MinuteBar], price_line: float) -> str:
    for row in rows:
        if float_value(row.get("close")) >= price_line:
            return str(row.get("time", ""))[11:16]
    return ""


def first_time_above_vwap(rows: list[MinuteBar]) -> str:
    amount = 0.0
    volume = 0.0
    for row in rows:
        amount += float_value(row.get("amount"))
        volume += float_value(row.get("vol"))
        if volume <= 0.0:
            continue
        if float_value(row.get("close")) >= amount / volume:
            return str(row.get("time", ""))[11:16]
    return ""


def volume_ratio(rows: list[MinuteBar]) -> float | None:
    if len(rows) < 4:
        return None
    latest_window = rows[-2:]
    previous_window = rows[-4:-2]
    previous = sum(float_value(row.get("vol")) for row in previous_window)
    latest = sum(float_value(row.get("vol")) for row in latest_window)
    if previous <= 0.0:
        return None
    return round(latest / previous, 4)


def latest_by_code(bars: list[MinuteBar]) -> dict[str, MinuteBar]:
    latest: dict[str, MinuteBar] = {}
    for row in bars:
        latest[str(row["ts_code"])] = row
    return latest


def group_daily_bars(rows: list[MinuteBar]) -> dict[str, list[MinuteBar]]:
    grouped: dict[str, list[MinuteBar]] = {}
    for row in rows:
        grouped.setdefault(str(row["ts_code"]), []).append(row)
    return {key: sorted(value, key=lambda item: str(item.get("time", ""))) for key, value in grouped.items()}


def fetch_minute_bars(ts_codes: list[str]) -> tuple[list[MinuteBar], list[MinuteBar]]:
    pro = get_tushare_pro()
    latest_dataframe = pro.rt_min(ts_code=",".join(ts_codes), freq="1MIN")
    latest_rows = dataframe_rows(latest_dataframe)
    daily_rows: list[MinuteBar] = []
    for ts_code in ts_codes:
        dataframe = pro.rt_min_daily(ts_code=ts_code, freq="1MIN")
        daily_rows.extend(dataframe_rows(dataframe))
        time.sleep(0.12)
    return latest_rows, daily_rows


def latest_auction_path(target_date: str) -> Path:
    return TRACK_PATH / f"opening_manual_advice_auction_{target_date}.json"


def fetch_auction_payload() -> dict[str, Any]:
    client = get_kpl_client()
    return request_morning_bidding(client)


def auction_score(candidate: Candidate, row: dict[str, Any]) -> float:
    if not row:
        return 0.0
    auction_pct = float_value(row.get("auction_pct"))
    auction_net = float_value(row.get("auction_net"))
    auction_amount = float_value(row.get("auction_amount"))
    limit_buy_amount = float_value(row.get("limit_buy_amount"))
    score = 32.0 + role_weight(candidate["role"])
    if auction_pct >= 0.0:
        score += 14.0
    if auction_pct >= 2.0:
        score += 7.0
    if auction_net > 0.0:
        score += 13.0
    if auction_amount >= 20000000.0:
        score += 6.0
    if limit_buy_amount > 0.0:
        score += 8.0
    if auction_pct < -2.0:
        score -= 18.0
    if auction_net < 0.0:
        score -= 16.0
    return round(max(0.0, min(100.0, score)), 2)


def evaluate_auction_once(ledger_path: Path, write: bool, no_push: bool) -> dict[str, Any]:
    ledger = read_json(ledger_path)
    candidates = candidate_rows(ledger)
    target_date = dt.datetime.now().strftime("%Y%m%d")
    checkpoint = dt.datetime.now().strftime("%H%M")
    output_path = latest_auction_path(target_date)
    audit_path = TRACK_PATH / f"opening_manual_advice_auction_{target_date}.jsonl"
    if not candidates:
        result = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "phase": "auction",
            "model_id": MODEL_ID,
            "source_ledger": str(ledger_path),
            "signal_date": str(ledger.get("signal_date", "")),
            "target_date": target_date,
            "checkpoint": checkpoint,
            "manual_decision_only": True,
            "auto_trade_eligible": False,
            "trading_action_connected": False,
            "push_enabled": not bool(no_push),
            "auction_payload_day": "",
            "auction_payload_day_key": "",
            "auction_payload_day_status": "not_requested_no_candidates",
            "threshold": 65.0,
            "output_path": str(output_path),
            "summary": {
                "candidate_count": 0,
                "auction_row_count": 0,
                "qualified_count": 0,
                "top_name": "",
                "top_score": 0.0,
            },
            "scored": [],
            "pushed": [],
            "notes": [
                "No accelerated-evolution candidates were available; empty evidence was written for downstream freshness.",
                "Auction phase is a qualification filter only; pushed status is not participation advice.",
            ],
        }
        if write:
            write_json(output_path, result)
            append_jsonl(audit_path, result)
        result["pushed"] = [
            push_status_notice(result, "auction_no_candidates", bool(no_push)),
        ]
        if write:
            write_json(output_path, result)
            append_jsonl(audit_path, result)
        ensure_push_delivery(result["pushed"], bool(no_push))
        return result
    payload = fetch_auction_payload()
    payload_day = auction_payload_day(payload)
    payload_day_key = normalize_date_key(payload_day)
    payload_day_state = auction_payload_day_status(payload_day_key, target_date)
    rows = auction_rows(payload) if payload_day_state == "matched" else []
    row_by_code = {str(row.get("code", "")): row for row in rows if str(row.get("code", ""))}
    scored: list[dict[str, Any]] = []
    for candidate in candidates:
        row = row_by_code.get(code6(candidate["ts_code"]), {})
        score = auction_score(candidate, row)
        scored.append(
            {
                **candidate,
                "phase": "auction",
                "auction_row_present": bool(row),
                "auction_score": score,
                "opening_watch_qualified": bool(row) and score >= 65.0,
                "manual_advice": "进入开盘盯盘" if bool(row) and score >= 65.0 else "等待",
                "auction_pct": row.get("auction_pct") if row else None,
                "auction_net": row.get("auction_net") if row else None,
                "auction_amount": row.get("auction_amount") if row else None,
                "limit_buy_amount": row.get("limit_buy_amount") if row else None,
                "board_text": str(row.get("board_text", "")) if row else "",
                "failure_conditions": [
                    "竞价净额为负且开盘无法快速收回观察日收盘价",
                    "高开后第一分钟跌破 VWAP",
                    "锚样本竞价弱于扩散样本且开盘不能修复",
                ],
            }
        )
    scored.sort(key=lambda item: float_value(item.get("auction_score")), reverse=True)
    result = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "phase": "auction",
        "model_id": MODEL_ID,
        "source_ledger": str(ledger_path),
        "signal_date": str(ledger.get("signal_date", "")),
        "target_date": target_date,
        "checkpoint": checkpoint,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_action_connected": False,
        "push_enabled": not bool(no_push),
        "auction_payload_day": payload_day,
        "auction_payload_day_key": payload_day_key,
        "auction_payload_day_status": payload_day_state,
        "output_path": str(output_path),
        "summary": {
            "candidate_count": len(candidates),
            "auction_row_count": len(rows),
            "qualified_count": sum(1 for row in scored if bool(row.get("opening_watch_qualified"))),
            "top_name": str(scored[0].get("name", "")) if scored else "",
            "top_score": float_value(scored[0].get("auction_score")) if scored else 0.0,
        },
        "scored": scored,
        "pushed": [],
        "notes": [
            "Auction phase is a qualification filter only; pushed status is not participation advice.",
            "Opening phase still requires realtime minute confirmation before Fangtang push.",
        ],
    }
    reason = "auction_qualified" if int(result["summary"]["qualified_count"]) > 0 else "auction_no_qualified"
    if write:
        write_json(output_path, result)
        append_jsonl(audit_path, result)
    result["pushed"] = [
        push_status_notice(result, reason, bool(no_push)),
    ]
    if write:
        write_json(output_path, result)
        append_jsonl(audit_path, result)
    ensure_push_delivery(result["pushed"], bool(no_push))
    write_task_status("success", "auction_qualification_built", summary=result["summary"])
    return result


def paired_role_boost(candidate: Candidate, scored: list[dict[str, Any]]) -> float:
    role = candidate["role"]
    if "持续性观察样本" not in role:
        return 0.0
    anchor_rows = [row for row in scored if "市场最强锚样本" in str(row.get("role", ""))]
    if not anchor_rows:
        return 0.0
    anchor = anchor_rows[0]
    if bool(anchor.get("above_entry_close")) and float_value(anchor.get("score")) >= 72.0:
        return 8.0
    if not bool(anchor.get("above_entry_close")) and bool(anchor.get("above_vwap")):
        return 3.0
    return -6.0


def auction_context_by_code(target_date: str) -> dict[str, dict[str, Any]]:
    payload = read_json(latest_auction_path(target_date))
    rows = payload.get("scored", []) if payload else []
    if not isinstance(rows, list):
        return {}
    return {str(row.get("ts_code", "")): row for row in rows if isinstance(row, dict) and str(row.get("ts_code", ""))}


def bar_date_key(row: MinuteBar | None) -> str:
    if row is None:
        return ""
    return str(row.get("time", ""))[:10].replace("-", "")


def score_candidate(
    candidate: Candidate,
    daily_rows: list[MinuteBar],
    latest: MinuteBar | None,
    target_date: str,
    threshold: float,
    auction_context: dict[str, Any],
) -> dict[str, Any]:
    if latest is None or not daily_rows or bar_date_key(latest) != target_date:
        return {
            **candidate,
            "status": "NO_DATA",
            "score": 0.0,
            "manual_advice": "等待",
            "reason": "缺少当日实时分钟价量",
            "latest_time": str(latest.get("time", "")) if latest else "",
            "failure_conditions": ["当日实时数据缺失或过期，不能给人工参与建议"],
        }
    entry_price = float_value(candidate["entry_price"])
    latest_price = float_value(latest.get("close"))
    intraday_vwap = cumulative_vwap(daily_rows)
    latest_pct = pct(latest_price, entry_price)
    high_pct = pct(max([float_value(row.get("high")) for row in daily_rows] or [latest_price]), entry_price)
    low_pct = pct(min([float_value(row.get("low")) for row in daily_rows] or [latest_price]), entry_price)
    above_entry_close = latest_price >= entry_price
    above_vwap = intraday_vwap <= 0.0 or latest_price >= intraday_vwap
    vol_ratio = volume_ratio(daily_rows)
    reclaim_time = first_time_above(daily_rows, entry_price)
    vwap_reclaim_time = first_time_above_vwap(daily_rows)

    score = 35.0 + role_weight(candidate["role"])
    if above_entry_close:
        score += 16.0
    if above_vwap:
        score += 14.0
    if latest_pct >= 2.0:
        score += 8.0
    elif latest_pct >= 0.8:
        score += 5.0
    if high_pct >= 4.0:
        score += 6.0
    if vol_ratio is not None and vol_ratio >= 1.25:
        score += 5.0
    if low_pct <= -2.0:
        score -= 22.0
    if latest_pct < 0.0 and not above_vwap:
        score -= 18.0
    if auction_context:
        if bool(auction_context.get("opening_watch_qualified")):
            score += 5.0
        elif bool(auction_context.get("auction_row_present")):
            score -= 8.0
    score = round(max(0.0, min(100.0, score)), 2)

    failure_conditions = [
        f"跌破观察日收盘价 {entry_price:.2f} 且无法收回",
        "跌破日内 VWAP 后两根 1MIN 不能重新站回",
        "开盘 15 分钟内最大回撤触及 -2%",
        "锚样本走弱时扩散票不得强行水下低吸",
    ]
    return {
        **candidate,
        "status": "READY",
        "score": score,
        "manual_advice": "可考虑人工参与" if score >= threshold else "等待",
        "latest_time": str(latest.get("time", "")),
        "latest_price": latest_price,
        "entry_close": entry_price,
        "latest_pct_vs_entry_close": latest_pct,
        "intraday_high_pct_vs_entry_close": high_pct,
        "intraday_low_pct_vs_entry_close": low_pct,
        "intraday_vwap": intraday_vwap,
        "above_entry_close": above_entry_close,
        "above_vwap": above_vwap,
        "first_reclaim_entry_close_time": reclaim_time,
        "first_reclaim_vwap_time": vwap_reclaim_time,
        "last2_volume_vs_prev2": vol_ratio,
        "auction_context": auction_context,
        "failure_conditions": failure_conditions,
    }


def apply_pair_context(scored: list[dict[str, Any]], threshold: float) -> list[dict[str, Any]]:
    adjusted: list[dict[str, Any]] = []
    for row in scored:
        candidate: Candidate = {
            "name": str(row.get("name", "")),
            "ts_code": str(row.get("ts_code", "")),
            "role": str(row.get("role", "")),
            "sector": str(row.get("sector", "")),
            "entry_price": float_value(row.get("entry_price")),
            "reason": str(row.get("reason", "")),
        }
        boost = paired_role_boost(candidate, scored)
        updated = dict(row)
        updated["pair_context_score_adjustment"] = boost
        updated["score"] = round(max(0.0, min(100.0, float_value(row.get("score")) + boost)), 2)
        updated["manual_advice"] = "可考虑人工参与" if float_value(updated["score"]) >= threshold else "等待"
        adjusted.append(updated)
    return sorted(adjusted, key=lambda item: float_value(item.get("score")), reverse=True)


def build_push_body(row: dict[str, Any], payload: dict[str, Any]) -> str:
    lines = [
        "人工拍板建议，不自动下单。",
        f"模型：{MODEL_ID}",
        f"标的：{row.get('name')} {row.get('ts_code')}",
        f"角色：{row.get('role')}",
        f"分数：{row.get('score')}/100",
        f"最新：{row.get('latest_price')}，较观察日收盘 {row.get('latest_pct_vs_entry_close')}%",
        f"VWAP：{row.get('intraday_vwap')}，站上VWAP={row.get('above_vwap')}",
        f"收回观察日收盘：{row.get('first_reclaim_entry_close_time') or '未确认'}",
        f"建议：{row.get('manual_advice')}，最终由你决定是否买入。",
        "失效条件：",
    ]
    for condition in row.get("failure_conditions", []):
        lines.append(f"- {condition}")
    lines.append(f"证据文件：{payload.get('output_path', '')}")
    return "\n".join(lines)


def build_status_push_title(payload: dict[str, Any], reason: str) -> str:
    phase = str(payload.get("phase", "opening"))
    if phase == "auction":
        if reason == "auction_no_candidates":
            return "开盘锚竞价 无候选"
        if reason == "auction_qualified":
            return "开盘锚竞价 有资格样本"
        return "开盘锚竞价 无资格样本"
    if reason == "opening_no_candidates":
        return "开盘锚开盘 无候选"
    return "开盘锚开盘 暂无高概率"


def build_status_push_body(payload: dict[str, Any], reason: str) -> str:
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    phase = str(payload.get("phase", "opening"))
    lines = [
        "开盘锚状态通知，不自动下单。",
        f"模型：{MODEL_ID}",
        f"日期：{payload.get('target_date', '')}",
        f"阶段：{phase}",
        f"检查点：{payload.get('checkpoint', '')}",
        f"状态：{reason}",
        f"候选数：{summary.get('candidate_count', 0)}",
    ]
    if phase == "auction":
        lines.extend(
            [
                f"竞价样本数：{summary.get('auction_row_count', 0)}",
                f"资格样本数：{summary.get('qualified_count', 0)}",
            ]
        )
    else:
        lines.extend(
            [
                f"竞价上下文数：{summary.get('auction_context_count', 0)}",
                f"高概率数：{summary.get('high_probability_count', 0)}",
            ]
        )
    lines.extend(
        [
            f"最高标的：{summary.get('top_name', '') or '无'}",
            f"最高分：{summary.get('top_score', 0.0)}",
            "边界：人工决策建议；不接 BUY / AUTO_PASS / 自动交易。",
            f"证据文件：{payload.get('output_path', '')}",
        ]
    )
    return "\n".join(lines)


def push_state_path(target_date: str) -> Path:
    return TRACK_PATH / f"opening_manual_advice_guard_state_{target_date}.json"


def push_status_notice(payload: dict[str, Any], reason: str, no_push: bool) -> dict[str, Any]:
    target_date = str(payload.get("target_date", ""))
    phase = str(payload.get("phase", "opening"))
    checkpoint = str(payload.get("checkpoint", dt.datetime.now().strftime("%H%M")))
    key = f"{target_date}:{phase}:{checkpoint}:{reason}"
    if reason in {
        "auction_no_candidates",
        "auction_no_qualified",
        "auction_qualified",
        "opening_no_candidates",
        "opening_no_high_probability",
    }:
        return {"key": key, "reason": reason, "push_ok": False, "skipped_status_only": True}
    if no_push:
        return {"key": key, "reason": reason, "push_ok": False, "skipped_no_push": True}
    state_path = push_state_path(target_date)
    state = read_json(state_path)
    pushed_keys = set(str(item) for item in state.get("pushed_keys", []) if str(item)) if state else set()
    if key in pushed_keys:
        return {"key": key, "reason": reason, "push_ok": True, "duplicate": True}
    title = build_status_push_title(payload, reason)
    body = build_status_push_body(payload, reason)
    push_ok = urgent_push_wechat(title, body, module="OpeningAdvice")
    if push_ok:
        pushed_keys.add(key)
        write_json(state_path, {"target_date": target_date, "pushed_keys": sorted(pushed_keys)})
    return {"key": key, "reason": reason, "push_ok": bool(push_ok)}


def push_if_needed(scored: list[dict[str, Any]], payload: dict[str, Any], threshold: float, no_push: bool) -> list[dict[str, Any]]:
    pushed: list[dict[str, Any]] = []
    state_path = push_state_path(str(payload["target_date"]))
    state = read_json(state_path)
    pushed_keys = set(str(item) for item in state.get("pushed_keys", []) if str(item)) if state else set()
    for row in scored:
        if float_value(row.get("score")) < threshold:
            continue
        key = f"{payload['target_date']}:{row.get('ts_code')}"
        if key in pushed_keys:
            pushed.append({"key": key, "name": row.get("name"), "ts_code": row.get("ts_code"), "push_ok": True, "duplicate": True})
            break
        if no_push:
            pushed.append({"key": key, "name": row.get("name"), "ts_code": row.get("ts_code"), "push_ok": False, "skipped_no_push": True})
            break
        title = f"开盘人工建议 {row.get('name')}"
        body = build_push_body(row, payload)
        push_ok = urgent_push_wechat(title, body, module="OpeningAdvice")
        if push_ok:
            pushed_keys.add(key)
            write_json(state_path, {"target_date": payload["target_date"], "pushed_keys": sorted(pushed_keys)})
        pushed.append({"key": key, "name": row.get("name"), "ts_code": row.get("ts_code"), "push_ok": bool(push_ok)})
        break
    return pushed


def ensure_push_delivery(pushed: list[dict[str, Any]], no_push: bool) -> None:
    if no_push:
        return
    actionable = [item for item in pushed if not bool(item.get("skipped_status_only"))]
    if not actionable:
        return
    if not pushed:
        raise RuntimeError("OpeningAdvice FangTang push missing")
    failed = [item for item in actionable if not bool(item.get("push_ok"))]
    if failed:
        raise RuntimeError(f"OpeningAdvice FangTang push failed: {failed}")


def evaluate_once(ledger_path: Path, threshold: float, write: bool, no_push: bool) -> dict[str, Any]:
    ledger = read_json(ledger_path)
    candidates = candidate_rows(ledger)
    target_date = dt.datetime.now().strftime("%Y%m%d")
    checkpoint = dt.datetime.now().strftime("%H%M")
    output_path = TRACK_PATH / f"opening_manual_advice_guard_{target_date}.json"
    audit_path = TRACK_PATH / f"opening_manual_advice_guard_{target_date}.jsonl"
    if not candidates:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "phase": "opening",
            "model_id": MODEL_ID,
            "source_ledger": str(ledger_path),
            "signal_date": str(ledger.get("signal_date", "")),
            "target_date": target_date,
            "checkpoint": checkpoint,
            "manual_decision_only": True,
            "auto_trade_eligible": False,
            "trading_action_connected": False,
            "push_enabled": not bool(no_push),
            "threshold": threshold,
            "output_path": str(output_path),
            "summary": {
                "candidate_count": 0,
                "auction_context_count": 0,
                "high_probability_count": 0,
                "top_name": "",
                "top_score": 0.0,
            },
            "scored": [],
            "pushed": [],
            "notes": [
                "No accelerated-evolution candidates were available; empty evidence was written for downstream freshness.",
                "This is a manual decision advice guard. It never places orders.",
            ],
        }
        if write:
            write_json(output_path, payload)
            append_jsonl(audit_path, payload)
        payload["pushed"] = [
            push_status_notice(payload, "opening_no_candidates", bool(no_push)),
        ]
        if write:
            write_json(output_path, payload)
            append_jsonl(audit_path, payload)
        ensure_push_delivery(payload["pushed"], bool(no_push))
        return payload
    latest_rows, daily_rows = fetch_minute_bars([row["ts_code"] for row in candidates])
    latest_map = latest_by_code(latest_rows)
    daily_map = group_daily_bars(daily_rows)
    auction_map = auction_context_by_code(target_date)
    raw_scored = [
        score_candidate(
            candidate,
            daily_map.get(candidate["ts_code"], []),
            latest_map.get(candidate["ts_code"]),
            target_date,
            threshold,
            auction_map.get(candidate["ts_code"], {}),
        )
        for candidate in candidates
    ]
    scored = apply_pair_context(raw_scored, threshold)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "phase": "opening",
        "model_id": MODEL_ID,
        "source_ledger": str(ledger_path),
        "signal_date": str(ledger.get("signal_date", "")),
        "target_date": target_date,
        "checkpoint": checkpoint,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_action_connected": False,
        "push_enabled": not bool(no_push),
        "threshold": threshold,
        "output_path": str(output_path),
        "summary": {
            "candidate_count": len(candidates),
            "auction_context_count": len(auction_map),
            "high_probability_count": sum(1 for row in scored if float_value(row.get("score")) >= threshold),
            "top_name": str(scored[0].get("name", "")) if scored else "",
            "top_score": float_value(scored[0].get("score")) if scored else 0.0,
        },
        "scored": scored,
        "notes": [
            "This is a manual decision advice guard. It never places orders.",
            "Push messages are prompts for user review, not BUY/AUTO_PASS/trading execution.",
            "The model is deterministic for open-window latency and auditability.",
        ],
    }
    pushed = push_if_needed(scored, payload, threshold, no_push)
    if not pushed:
        pushed = [
            push_status_notice(payload, "opening_no_high_probability", bool(no_push)),
        ]
    payload["pushed"] = pushed
    if write:
        write_json(output_path, payload)
        append_jsonl(audit_path, payload)
    ensure_push_delivery(payload["pushed"], bool(no_push))
    return payload


def run_loop(args: argparse.Namespace) -> dict[str, Any]:
    ledger_path = Path(str(args.ledger))
    if str(args.phase) == "auction":
        return evaluate_auction_once(ledger_path, bool(args.write), bool(args.no_push))
    deadline = time.time() + max(0, int(args.duration_minutes)) * 60
    last_payload: dict[str, Any] = {}
    while True:
        last_payload = evaluate_once(ledger_path, float(args.threshold), bool(args.write), bool(args.no_push))
        if last_payload.get("pushed"):
            break
        if bool(args.once) or time.time() >= deadline:
            break
        time.sleep(max(5, int(args.poll_seconds)))
    pushed_rows = last_payload.get("pushed", [])
    actual_push_recorded = any(
        bool(item.get("push_ok")) and not bool(item.get("skipped_status_only"))
        for item in pushed_rows
        if isinstance(item, dict)
    ) if isinstance(pushed_rows, list) else False
    status = "success"
    message = "fangtang_push_recorded" if actual_push_recorded else "opening_advice_checked_no_push"
    write_task_status(status, message, summary=last_payload.get("summary", {}))
    return last_payload


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    payload = run_loop(args)
    print(json.dumps({"summary": payload.get("summary", {}), "pushed": payload.get("pushed", [])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
