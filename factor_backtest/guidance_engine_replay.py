#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Replay yoga_intraday_guidance_engine (F4/F5) over relay 5min history.

产出导向：用已有 63 个交易日 relay 历史 + 已落盘候选池，今天就回答三个 gate 问题——
1) F4/F5 各 guidance_action 的历史胜率/收益；
2) hunter_plan 等 prior=0 来源若解封到 prior=2，会放出什么质量的推送；
3) KPL 缺失硬挡（F4 必须 kpl fresh）拦掉的"放宽探针"样本质量如何。
不改 engine，只读历史，只写报告。
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import yoga_intraday_guidance_engine as eng
import f4_breakout_calibration as cal

REPORT_DIR = BASE_DIR / "factor_backtest" / "reports"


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


def build_snapshot(day_bars: list[dict[str, Any]], index: int, pre_close: float | None, limit_up: float | None, now: datetime) -> dict[str, Any]:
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
        # engine compute_vwap = amount*100/volume；构造 amount 使其还原成交量加权均价
        "amount": (vwap * cum_vol / 100.0) if vwap is not None else None,
        "volume": cum_vol if cum_vol > 0 else None,
    }


def kpl_payload(ts_code: str, trade_date: str, now: datetime) -> dict[str, Any]:
    truth = cal.load_kpl_truth(ts_code, trade_date)
    if truth.get("status") != "ok":
        return {"status": "missing"}
    return {
        "status": "ok",
        "ts": now.isoformat(),
        "net_money": truth.get("net_money"),
        "active_buy_ratio": truth.get("active_buy_ratio"),
    }


def relaxed_f4_probe(day_bars: list[dict[str, Any]], index: int, trigger: float, kline_rows: list[dict[str, Any]], snapshot: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """engine F4 去掉 KPL 硬挡后的探针（量比/突破/涨停空间逻辑与 engine 一致）。"""
    bar = day_bars[index]
    close = float(bar["close"])
    prev_close = float(day_bars[index - 1]["close"]) if index > 0 else float(bar["open"])
    if prev_close > trigger or close <= trigger:
        return None
    bar_time = bar["time"]
    baseline = eng.same_slot_volume_baseline(kline_rows, bar_time)
    if not baseline or baseline <= 0:
        return None
    ratio = float(bar["volume"]) / baseline
    if ratio < eng.F4_MIN_VOLUME_RATIO:
        return None
    headroom = eng.limit_headroom_pct(snapshot)
    if headroom is None or headroom < eng.F4_MIN_LIMIT_HEADROOM_PCT:
        return None
    return {"volume_ratio": round(ratio, 2), "limit_headroom_pct": headroom}


def outcome_labels(day_bars: list[dict[str, Any]], index: int, trigger: float | None, next_day_bars: list[dict[str, Any]]) -> dict[str, Any]:
    entry = float(day_bars[index]["close"])
    later = day_bars[index + 1 :]
    day_close = float(day_bars[-1]["close"])
    result: dict[str, Any] = {
        "entry_price": entry,
        "ret_day_close_pct": round((day_close - entry) / entry * 100.0, 4),
        "failed_breakout": bool(trigger is not None and any(float(row["close"]) < trigger for row in later)),
    }
    if next_day_bars:
        nd_close = float(next_day_bars[-1]["close"])
        result["ret_next_close_pct"] = round((nd_close - entry) / entry * 100.0, 4)
    return result


def aggregate(events: list[dict[str, Any]], key_fields: tuple[str, ...]) -> list[dict[str, Any]]:
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for event in events:
        groups.setdefault(tuple(str(event.get(field)) for field in key_fields), []).append(event)
    rows = []
    for key, members in sorted(groups.items()):
        day_rets = [float(m["ret_day_close_pct"]) for m in members]
        next_rets = [float(m["ret_next_close_pct"]) for m in members if m.get("ret_next_close_pct") is not None]
        row = dict(zip(key_fields, key))
        row.update(
            {
                "n": len(members),
                "win_rate_day_close": round(sum(1 for r in day_rets if r > 0) / len(day_rets), 4),
                "avg_ret_day_close_pct": round(sum(day_rets) / len(day_rets), 4),
                "failed_breakout_rate": round(sum(1 for m in members if m.get("failed_breakout")) / len(members), 4),
            }
        )
        if next_rets:
            row["n_next"] = len(next_rets)
            row["win_rate_next_close"] = round(sum(1 for r in next_rets if r > 0) / len(next_rets), 4)
            row["avg_ret_next_close_pct"] = round(sum(next_rets) / len(next_rets), 4)
        rows.append(row)
    return rows


def main() -> None:
    end_date = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    trade_days = cal.read_trade_days(end_date, 60)
    fetch_bars = cal.build_kline_fetcher()
    fetch_pre_close = cal.build_pre_close_fetcher(trade_days[0], trade_days[-1])

    events: list[dict[str, Any]] = []
    probes: list[dict[str, Any]] = []
    covered_days = 0

    for trade_date in trade_days:
        candidates, _ = cal.load_candidates_for_day(trade_date)
        if not candidates:
            continue
        covered_days += 1
        day_index = trade_days.index(trade_date)
        next_days = trade_days[day_index + 1 : day_index + 3]
        for candidate in candidates:
            try:
                day_bars = fetch_bars(candidate.ts_code, trade_date)
            except Exception:
                continue
            if not day_bars:
                continue
            history_bars: list[dict[str, Any]] = []
            for prev_date in cal.previous_trade_days(trade_days, trade_date, 5):
                history_bars.extend(fetch_bars(candidate.ts_code, prev_date))
            next_day_bars: list[dict[str, Any]] = []
            for nd in next_days:
                next_day_bars = fetch_bars(candidate.ts_code, nd)
                if next_day_bars:
                    break
            pre_close = fetch_pre_close(candidate.ts_code, trade_date)
            limit_pct = cal.stock_limit_pct(candidate.ts_code, candidate.name)
            limit_up = round(pre_close * (1.0 + limit_pct), 2) if (pre_close and limit_pct) else None
            boundaries = {
                "allow": True,
                "trigger_price": candidate.trigger_price,
                "support_price": candidate.support_price,
                "stop_price": candidate.stop_price,
                "target_price": candidate.target_price,
                "boundary_sources": ["candidate_file"],
            }
            item = {"source_family": candidate.source_family}
            prior = eng.prior_level(item)
            state: dict[str, Any] = {}
            seen_actions: set[str] = set()
            probe_done = False

            for index in range(len(day_bars)):
                now = day_bars[index]["time"] + timedelta(minutes=5, seconds=60)
                kline_rows = engine_rows(history_bars + day_bars[: index + 1])
                snapshot = build_snapshot(day_bars, index, pre_close, limit_up, now)
                kpl = kpl_payload(candidate.ts_code, trade_date, now)
                fresh = eng.freshness_report(snapshot, kline_rows, kpl, now)
                zone = eng.session_zone(now)

                for detection in (
                    eng.detect_watch_breakout(item, snapshot, kpl, kline_rows, boundaries, now, state),
                    eng.detect_watch_pullback(item, snapshot, kpl, kline_rows, boundaries, now),
                ):
                    if not detection:
                        continue
                    action = str(detection.get("guidance_action"))
                    if action in seen_actions:
                        continue
                    seen_actions.add(action)
                    zones = eng.forbidden_zones(detection, fresh, zone, prior, item)
                    level, why = eng.assign_gate_level(detection, prior, fresh, zones)
                    zones2 = eng.forbidden_zones(detection, fresh, zone, 2, item)
                    level_p2, _ = eng.assign_gate_level(detection, 2, fresh, zones2)
                    record = {
                        "trade_date": trade_date,
                        "ts_code": candidate.ts_code,
                        "name": candidate.name,
                        "source_family": candidate.source_family,
                        "signal_family": detection.get("signal_family"),
                        "guidance_action": action,
                        "direction": detection.get("direction"),
                        "time": now.strftime("%H:%M:%S"),
                        "gate_level": level,
                        "why_not_stronger": why,
                        "gate_level_if_prior2": level_p2,
                        "prior": prior,
                    }
                    record.update(outcome_labels(day_bars, index, candidate.trigger_price, next_day_bars))
                    events.append(record)

                if not probe_done:
                    probe = relaxed_f4_probe(day_bars, index, candidate.trigger_price, kline_rows, snapshot, now)
                    if probe is not None:
                        probe_done = True
                        record = {
                            "trade_date": trade_date,
                            "ts_code": candidate.ts_code,
                            "source_family": candidate.source_family,
                            "kpl_available": kpl.get("status") == "ok",
                            "time": now.strftime("%H:%M:%S"),
                            **probe,
                        }
                        record.update(outcome_labels(day_bars, index, candidate.trigger_price, next_day_bars))
                        probes.append(record)

    payload = {
        "report_type": "guidance_engine_replay",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": trade_days[0], "end": trade_days[-1], "covered_candidate_days": covered_days},
        "engine_events_total": len(events),
        "by_action": aggregate(events, ("signal_family", "guidance_action", "direction")),
        "by_action_and_source": aggregate(events, ("guidance_action", "source_family")),
        "by_gate_level": aggregate(events, ("guidance_action", "gate_level")),
        "by_gate_level_if_prior2": aggregate(events, ("guidance_action", "gate_level_if_prior2")),
        "relaxed_f4_probe": {
            "description": "engine F4 去掉 KPL 硬挡后的探针：closed bar 突破 + 量比>=1.5 + 涨停空间>=2%",
            "n": len(probes),
            "by_kpl_availability": aggregate(probes, ("kpl_available",)),
            "by_source": aggregate(probes, ("source_family",)),
        },
        "limitations": [
            "KPL 用 redball 日终聚合喂给盘中（前视），仅 17 个样本可用；真值积累后该偏差消失。",
            "snapshot 由 5min bar 重构（price=bar close，vwap=量加权 close），与实时 tick 有差异。",
            "候选边界来自当日已落盘文件，无前视；trigger 缺失的候选被排除。",
        ],
        "engine_events": events,
        "relaxed_probe_events": probes,
    }

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = REPORT_DIR / f"guidance_replay_{trade_days[0]}_{trade_days[-1]}_{timestamp}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"json_path": str(json_path), "events": len(events), "probes": len(probes)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
