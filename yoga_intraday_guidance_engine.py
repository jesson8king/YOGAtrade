#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure signal-family detection for intraday manual guidance (F1..F6).

All functions are side-effect free: callers (the urgent sentinel) supply
relay snapshot rows, closed 5min bars, KPL rows and per-code state, and
receive guidance dicts ready for ``yoga_intraday_guidance_recorder``.

Design contract (see Downloads/01 redesign doc):
- F1 hold defense is the only family allowed to fire without a closed bar
  and the only one exempt from session blackout zones (except staleness).
- Participation guidance (F4) requires a *closed* 5min breakout bar plus
  volume, KPL money and limit-headroom evidence; intraday touches never count.
- Gate levels: observe < manual_review < high_conviction, decided by
  prior level x confirmation evidence x hard-forbidden zones.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from yoga_relay_market_context import (
    KLINE_MAX_AGE_SECONDS,
    KPL_MAX_AGE_SECONDS,
    SNAPSHOT_MAX_AGE_SECONDS,
    closed_5m_rows,
    context_is_fresh_at,
    latest_closed_5m_is_fresh,
    numeric,
    parse_time,
)

JsonObject = dict[str, Any]

# --- calibration-phase initial thresholds (redesign doc 3.4); recalibrate
# --- from guidance truth before raising any to high_conviction defaults
F3_CONSECUTIVE_BARS_BELOW_VWAP = 3
F3_MAX_ACTIVE_BUY_RATIO = 0.45
F3_MAX_PCT = 1.0
F4_MIN_VOLUME_RATIO = 1.5
F4_MIN_ACTIVE_BUY_RATIO = 0.50
F4_MIN_LIMIT_HEADROOM_PCT = 2.0
F5_MIN_PEAK_PCT = 4.0
REALIZATION_FADE_PCT = 1.5
LIMIT_SEAL_NEAR_RATIO = 0.995

SESSION_OPENING_BLOCK_END = dt.time(9, 40)
SESSION_MIDDAY_BLOCK_START = dt.time(11, 28)
SESSION_MIDDAY_BLOCK_END = dt.time(13, 2)
SESSION_LATE_NO_ENTRY_START = dt.time(14, 45)

PRIOR_ELIGIBLE_FAMILIES_FALLBACK = {"kpl_lock_king"}
# 回放校准(guidance_replay 20260317-20260612): hunter_plan 仅 F4 有正 edge
# ths_self_selected 是用户手工筛选的高优先级池, 直接享受 prior=2 (用户主观授权,
# 不依赖历史 edge), 见 prior_level / detect_intraday_strength
F4_PRIOR2_SOURCE_FAMILIES = {"hunter_plan"}

# F4b: 不依赖闭合棒的盘面强度参与信号 (改动2; 20260615 收紧后仅 money 路径保留)
F4B_MIN_PCT = 4.0
F4B_MIN_PRICE_VS_HIGH = 0.99
F4B_MIN_INTRADAY_VOL_RATIO = 1.8
# 以下两个常量保留但已无人引用: tape-only 路径在 ths intraday replay 上 next-open
# mean -3.39%, 改动 (2026-06-15 二轮) 已在 detect_intraday_strength 删除该分支
F4B_NOMONEY_MIN_PCT = 5.5
F4B_NOMONEY_MIN_VOL_RATIO = 2.5
F4B_COOLDOWN_SECONDS = 1800

# F4b replay 度量 (track/handoffs/F4b_edge_remeasure_20260615.{md,csv})
# 窗口 20260519-20260612, n=23 但 17/23 集中在 20260612 单日, 统计基础窄
# 下次 4 周后 (~20260712) 在更长窗口重测; 重测后更新这几个常量
F4B_REPLAY_FIRE_TO_30M_PCT = 0.28
F4B_REPLAY_FIRE_TO_MAX_PCT = 1.75
F4B_REPLAY_FIRE_TO_EOD_PCT = -0.56
F4B_REPLAY_SAMPLE_N = 23
F4B_RECOMMENDED_EXIT_WINDOW_MIN = 30
F4B_RECOMMENDED_TAKE_PROFIT_PCT = 1.5

# F4 tape-only fallback (改动3): KPL+fundflow 双失时的最后兜底, 仅 prior>=2
F4_TAPE_FALLBACK_MIN_VOL_RATIO = 2.0
F4_TAPE_FALLBACK_MIN_PCT = 3.0


def session_zone(now: dt.datetime) -> str:
    moment = now.time()
    if moment < dt.time(9, 30) or moment > dt.time(15, 0):
        return "off_session"
    if moment < SESSION_OPENING_BLOCK_END:
        return "opening_block"
    if SESSION_MIDDAY_BLOCK_START <= moment <= SESSION_MIDDAY_BLOCK_END:
        return "midday_block"
    if moment >= SESSION_LATE_NO_ENTRY_START:
        return "late_no_entry"
    return "normal"


def compute_vwap(snapshot: JsonObject) -> Optional[float]:
    amount = numeric(snapshot.get("amount"))
    volume = numeric(snapshot.get("volume"))
    if amount is None or volume is None or volume <= 0:
        return None
    return round(amount * 100.0 / volume, 4)


def compute_pct(snapshot: JsonObject) -> Optional[float]:
    price = numeric(snapshot.get("price"))
    pre_close = numeric(snapshot.get("pre_close"))
    if price is None or pre_close is None or pre_close <= 0:
        return None
    return round((price - pre_close) / pre_close * 100.0, 4)


def limit_headroom_pct(snapshot: JsonObject) -> Optional[float]:
    price = numeric(snapshot.get("price"))
    limit_up = numeric(snapshot.get("limit_up"))
    if price is None or limit_up is None or price <= 0:
        return None
    return round((limit_up - price) / price * 100.0, 4)


def freshness_report(
    snapshot: JsonObject,
    kline_rows: list[JsonObject],
    kpl: JsonObject,
    now: dt.datetime,
) -> JsonObject:
    def age_seconds(context: JsonObject) -> Optional[float]:
        parsed = parse_time(context.get("ts"), reference=now)
        if parsed is None:
            return None
        reference = now
        if parsed.tzinfo and reference.tzinfo is None:
            reference = reference.replace(tzinfo=parsed.tzinfo)
        if parsed.tzinfo is None and reference.tzinfo:
            reference = reference.replace(tzinfo=None)
        return round((reference - parsed).total_seconds(), 1)

    closed = closed_5m_rows(kline_rows, now=now)
    last_closed_age: Optional[float] = None
    if closed:
        parsed = parse_time(closed[-1].get("time") or closed[-1].get("ts"), reference=now)
        if parsed is not None:
            reference = now
            if parsed.tzinfo and reference.tzinfo is None:
                reference = reference.replace(tzinfo=parsed.tzinfo)
            if parsed.tzinfo is None and reference.tzinfo:
                reference = reference.replace(tzinfo=None)
            last_closed_age = round((reference - (parsed + dt.timedelta(minutes=5))).total_seconds(), 1)
    return {
        "snapshot_age_s": age_seconds(snapshot) if isinstance(snapshot, dict) else None,
        "snapshot_fresh": bool(isinstance(snapshot, dict) and context_is_fresh_at(snapshot, SNAPSHOT_MAX_AGE_SECONDS, now=now)),
        "last_closed_5m_age_s": last_closed_age,
        "last_closed_5m_fresh": bool(closed and latest_closed_5m_is_fresh(closed[-1], now)),
        "closed_bar_count": len(closed),
        "kpl_age_s": age_seconds(kpl) if isinstance(kpl, dict) else None,
        "kpl_fresh": bool(isinstance(kpl, dict) and context_is_fresh_at(kpl, KPL_MAX_AGE_SECONDS, now=now)),
        "kline_max_age_seconds": KLINE_MAX_AGE_SECONDS,
    }


def snapshot_is_fresh(snapshot: JsonObject, now: dt.datetime) -> bool:
    return isinstance(snapshot, dict) and snapshot.get("status") == "ok" and context_is_fresh_at(snapshot, SNAPSHOT_MAX_AGE_SECONDS, now=now)


def kpl_is_fresh(kpl: JsonObject, now: dt.datetime) -> bool:
    return isinstance(kpl, dict) and kpl.get("status") == "ok" and context_is_fresh_at(kpl, KPL_MAX_AGE_SECONDS, now=now)


def fundflow_is_fresh(fundflow: JsonObject, now: dt.datetime) -> bool:
    return isinstance(fundflow, dict) and fundflow.get("status") == "ok" and context_is_fresh_at(fundflow, KPL_MAX_AGE_SECONDS, now=now)


def same_slot_volume_baseline(kline_rows: list[JsonObject], bar_time: dt.datetime, lookback_days: int = 5) -> Optional[float]:
    """Average volume of bars in the same intraday slot over previous sessions."""
    volumes: list[float] = []
    for row in kline_rows:
        parsed = parse_time(row.get("time") or row.get("ts"))
        if parsed is None or parsed.date() >= bar_time.date():
            continue
        if parsed.time() == bar_time.time():
            volume = numeric(row.get("volume"))
            if volume is not None and volume > 0:
                volumes.append(volume)
    if not volumes:
        return None
    recent = volumes[-lookback_days:]
    return sum(recent) / len(recent)


def cumulative_intraday_volume_ratio(
    kline_rows: list[JsonObject],
    now: dt.datetime,
    lookback_days: int = 5,
) -> Optional[float]:
    """Today's cumulative intraday volume (up to ``now``) vs same-time avg over prior sessions.

    Used by F4b ``detect_intraday_strength`` as an early strength proxy that does not
    require a closed 5min bar. Returns None when there is no today data or no baseline.
    """
    today = now.date()
    cutoff_time = now.time()
    today_sum = 0.0
    by_day: dict[dt.date, float] = {}
    for row in kline_rows:
        parsed = parse_time(row.get("time") or row.get("ts"), reference=now)
        if parsed is None:
            continue
        if parsed.time() > cutoff_time:
            continue
        volume = numeric(row.get("volume"))
        if volume is None or volume <= 0:
            continue
        day = parsed.date()
        if day == today:
            today_sum += volume
        elif day < today:
            by_day[day] = by_day.get(day, 0.0) + volume
    if today_sum <= 0 or not by_day:
        return None
    recent_days = sorted(by_day.keys())[-lookback_days:]
    base_avg = sum(by_day[d] for d in recent_days) / len(recent_days)
    if base_avg <= 0:
        return None
    return today_sum / base_avg


# --------------------------------------------------------------------------
# signal families
# --------------------------------------------------------------------------


def detect_hold_defense(
    item: JsonObject,
    snapshot: JsonObject,
    kline_rows: list[JsonObject],
    state: JsonObject,
    now: dt.datetime,
) -> Optional[JsonObject]:
    """F1: stop/abort breach via snapshot, structural breach via closed bars.

    ``state`` carries ``stop_breach_streak`` (consecutive fresh-snapshot
    polls at/below stop_loss with >=60s spacing managed by the caller).
    """
    if not snapshot_is_fresh(snapshot, now):
        return None
    price = numeric(snapshot.get("price"))
    if price is None or price <= 0:
        return None
    abort_price = numeric(item.get("abort_price"))
    stop_loss = numeric(item.get("stop_loss"))
    support_low = numeric(item.get("support_low"))

    if abort_price is not None and abort_price > 0 and price <= abort_price:
        return {
            "signal_family": "F1_hold_defense",
            "guidance_action": "exit_now_manual",
            "direction": "risk",
            "confidence": 0.8,
            "stop_price": abort_price,
            "evidence_sources": ["snapshot_below_abort_price"],
            "why_now": f"price {price} <= abort {abort_price} (single-poll hard floor)",
        }
    if stop_loss is not None and stop_loss > 0 and price <= stop_loss:
        streak = int(state.get("stop_breach_streak") or 0) + 1
        state["stop_breach_streak"] = streak
        if streak >= 2:
            return {
                "signal_family": "F1_hold_defense",
                "guidance_action": "reduce_or_exit",
                "direction": "risk",
                "confidence": 0.75,
                "stop_price": stop_loss,
                "evidence_sources": ["snapshot_below_stop_two_polls"],
                "why_now": f"price {price} <= stop {stop_loss} on {streak} consecutive polls",
            }
        return None
    state["stop_breach_streak"] = 0

    if support_low is not None and support_low > 0:
        closed = closed_5m_rows(kline_rows, now=now)
        if len(closed) >= 2 and latest_closed_5m_is_fresh(closed[-1], now):
            last_two = closed[-2:]
            closes = [numeric(row.get("close")) for row in last_two]
            if all(value is not None and value < support_low for value in closes):
                return {
                    "signal_family": "F1_hold_defense",
                    "guidance_action": "reduce_structural",
                    "direction": "risk",
                    "confidence": 0.7,
                    "support_price": support_low,
                    "evidence_sources": ["closed_5min_two_bars_below_support"],
                    "why_now": f"two closed 5m bars under support {support_low}",
                }
    return None


def detect_hold_realization(
    item: JsonObject,
    snapshot: JsonObject,
    kpl: JsonObject,
    kline_rows: list[JsonObject],
    now: dt.datetime,
) -> Optional[JsonObject]:
    """F2: target hit / limit-up seal handling for held positions."""
    if not snapshot_is_fresh(snapshot, now):
        return None
    price = numeric(snapshot.get("price"))
    high = numeric(snapshot.get("high"))
    limit_up = numeric(snapshot.get("limit_up"))
    target = numeric(item.get("target") or item.get("target_price"))
    if price is None or price <= 0:
        return None

    kpl_fresh = kpl_is_fresh(kpl, now)
    net_money = numeric(kpl.get("net_money")) if kpl_fresh else None
    seal_money = numeric(kpl.get("seal_money")) if kpl_fresh else None

    if limit_up is not None and limit_up > 0:
        if high is not None and high >= limit_up and price < limit_up:
            return {
                "signal_family": "F2_hold_realization",
                "guidance_action": "limit_up_broken_reduce",
                "direction": "risk",
                "confidence": 0.7,
                "target_price": limit_up,
                "evidence_sources": ["snapshot_limit_up_broken"] + (["kpl_seal_money"] if seal_money is not None else []),
                "why_now": f"limit-up broken: day high {high} == limit {limit_up}, now {price}",
            }
        if price >= limit_up * LIMIT_SEAL_NEAR_RATIO and seal_money is not None and seal_money > 0:
            return {
                "signal_family": "F2_hold_realization",
                "guidance_action": "limit_up_sealing_hold",
                "direction": "bullish",
                "confidence": 0.7,
                "target_price": limit_up,
                "evidence_sources": ["snapshot_at_limit", "kpl_seal_money_positive"],
                "why_now": f"sealing at limit {limit_up}, seal_money {seal_money}",
            }

    if target is not None and target > 0:
        if high is not None and high >= target and price < high * (1 - REALIZATION_FADE_PCT / 100.0):
            closed = closed_5m_rows(kline_rows, now=now)
            last_bar_red = False
            if closed:
                last = closed[-1]
                open_price = numeric(last.get("open"))
                close_price = numeric(last.get("close"))
                last_bar_red = open_price is not None and close_price is not None and close_price < open_price
            if last_bar_red:
                return {
                    "signal_family": "F2_hold_realization",
                    "guidance_action": "target_hit_fading_reduce",
                    "direction": "risk",
                    "confidence": 0.72,
                    "target_price": target,
                    "evidence_sources": ["snapshot_target_touched", "fade_from_high", "closed_5min_red_bar"],
                    "why_now": f"target {target} touched (high {high}), fading to {price}",
                }
        if price >= target:
            if not kpl_fresh:
                return {
                    "signal_family": "F2_hold_realization",
                    "guidance_action": "target_hit_consider_reduce",
                    "direction": "risk",
                    "confidence": 0.6,
                    "gate_cap": "observe",
                    "target_price": target,
                    "evidence_sources": ["snapshot_target_reached"],
                    "why_now": f"price {price} >= target {target}; KPL stale so observe only",
                    "why_not_stronger": "kpl_stale_no_money_evidence",
                }
            return {
                "signal_family": "F2_hold_realization",
                "guidance_action": "target_hit_consider_reduce",
                "direction": "risk",
                "confidence": 0.7,
                "target_price": target,
                "evidence_sources": ["snapshot_target_reached"] + (["kpl_net_money_positive"] if net_money is not None and net_money > 0 else ["kpl_net_money_nonpositive"]),
                "why_now": f"price {price} >= target {target}, net_money {net_money}",
            }
    return None


def detect_hold_deterioration(
    item: JsonObject,
    snapshot: JsonObject,
    kpl: JsonObject,
    kline_rows: list[JsonObject],
    now: dt.datetime,
) -> Optional[JsonObject]:
    """F3: slow weakening — consecutive closed bars under VWAP + weak money."""
    if now.time() < dt.time(10, 0):
        return None
    if not snapshot_is_fresh(snapshot, now):
        return None
    vwap = compute_vwap(snapshot)
    pct = compute_pct(snapshot)
    if vwap is None or pct is None or pct >= F3_MAX_PCT:
        return None
    if not kpl_is_fresh(kpl, now):
        return None
    active_buy_ratio = numeric(kpl.get("active_buy_ratio"))
    if active_buy_ratio is None or active_buy_ratio >= F3_MAX_ACTIVE_BUY_RATIO:
        return None
    closed = closed_5m_rows(kline_rows, now=now)
    if len(closed) < F3_CONSECUTIVE_BARS_BELOW_VWAP or not latest_closed_5m_is_fresh(closed[-1], now):
        return None
    tail = closed[-F3_CONSECUTIVE_BARS_BELOW_VWAP:]
    closes = [numeric(row.get("close")) for row in tail]
    if not all(value is not None and value < vwap for value in closes):
        return None
    return {
        "signal_family": "F3_hold_deterioration",
        "guidance_action": "weakening_reduce_watch",
        "direction": "risk",
        "confidence": 0.6,
        "vwap_at_guidance": vwap,
        "evidence_sources": [
            f"closed_5min_{F3_CONSECUTIVE_BARS_BELOW_VWAP}_bars_below_vwap",
            "kpl_active_buy_ratio_weak",
            "pct_below_threshold",
        ],
        "why_now": f"{F3_CONSECUTIVE_BARS_BELOW_VWAP} closed bars < vwap {vwap}, active_buy_ratio {active_buy_ratio}",
    }


def detect_watch_breakout(
    item: JsonObject,
    snapshot: JsonObject,
    kpl: JsonObject,
    fundflow: JsonObject | None,
    kline_rows: list[JsonObject],
    boundaries: JsonObject,
    now: dt.datetime,
    state: JsonObject | None = None,
) -> Optional[JsonObject]:
    """F4: closed-bar breakout confirmation — the only participation signal.

    ``boundaries`` is the output of ``generated_ths_boundaries`` computed by
    the caller for direction=bullish. ``state`` carries
    ``f4_breakout_bar_time`` for the failed-breakout follow-up.
    """
    state = state if state is not None else {}
    closed = closed_5m_rows(kline_rows, now=now)
    if not closed or not latest_closed_5m_is_fresh(closed[-1], now):
        return None
    latest = closed[-1]
    latest_close = numeric(latest.get("close"))
    latest_time = parse_time(latest.get("time") or latest.get("ts"), reference=now)
    if latest_close is None or latest_time is None:
        return None

    trigger_price = numeric(boundaries.get("trigger_price")) if isinstance(boundaries, dict) else None
    prior_breakout_time = state.get("f4_breakout_bar_time")

    # follow-up: previously confirmed breakout bar, latest bar fell back below trigger
    if prior_breakout_time and trigger_price is not None and latest_time.isoformat() != str(prior_breakout_time):
        if latest_close < trigger_price:
            state["f4_breakout_bar_time"] = None
            return {
                "signal_family": "F4_watch_breakout_confirm",
                "guidance_action": "breakout_failed_stand_aside",
                "direction": "risk",
                "confidence": 0.65,
                "trigger_price": trigger_price,
                "evidence_sources": ["closed_5min_back_below_trigger"],
                "why_now": f"closed bar {latest_close} fell back under trigger {trigger_price}",
            }

    if not isinstance(boundaries, dict) or boundaries.get("allow") is not True:
        return None
    if trigger_price is None or latest_close <= trigger_price:
        return None
    if str(latest_time.isoformat()) == str(prior_breakout_time):
        return None

    bar_volume = numeric(latest.get("volume"))
    baseline = same_slot_volume_baseline(kline_rows, latest_time)
    volume_ratio = (bar_volume / baseline) if (bar_volume and baseline and baseline > 0) else None
    if volume_ratio is None or volume_ratio < F4_MIN_VOLUME_RATIO:
        return None

    if not kpl_is_fresh(kpl, now):
        fallback = fundflow if isinstance(fundflow, dict) else {}
        fundflow_event: Optional[JsonObject] = None
        if fundflow_is_fresh(fallback, now):
            main_net = numeric(fallback.get("main_net"))
            net_vol_pct = numeric(fallback.get("net_vol_pct"))
            estimated = bool(fallback.get("estimated"))
            headroom = limit_headroom_pct(snapshot) if snapshot_is_fresh(snapshot, now) else None
            if (
                not estimated
                and main_net is not None and main_net > 0
                and net_vol_pct is not None and net_vol_pct >= 10.0
                and headroom is not None and headroom >= F4_MIN_LIMIT_HEADROOM_PCT
            ):
                fundflow_event = {
                    "signal_family": "F4_watch_breakout_confirm",
                    "guidance_action": "manual_entry_condition_met",
                    "direction": "bullish",
                    "confidence": 0.66,
                    "trigger_price": trigger_price,
                    "support_price": numeric(boundaries.get("support_price")),
                    "stop_price": numeric(boundaries.get("stop_price")),
                    "target_price": numeric(boundaries.get("target_price")),
                    "boundary_sources": list(boundaries.get("boundary_sources") or []),
                    "limit_headroom_pct": headroom,
                    "gate_cap": "manual_review",
                    "evidence_sources": [
                        "closed_5min_breakout_close",
                        f"volume_ratio_{round(volume_ratio, 2)}_vs_5day_same_slot",
                        "fundflow_main_net_positive",
                        f"fundflow_net_vol_pct_{round(net_vol_pct, 2)}",
                        "limit_headroom_ok",
                    ],
                    "why_now": f"closed bar {latest_close} > trigger {trigger_price}, vol x{round(volume_ratio, 2)}, fundflow_main_net {main_net}",
                    "why_not_stronger": "kpl_missing_used_fundflow_fallback",
                }
        if fundflow_event is not None:
            state["f4_breakout_bar_time"] = latest_time.isoformat()
            return fundflow_event
        # 改动3: prior>=2 池在 KPL+fundflow 双失时, 用闭合棒突破+盘面强度作 tape-only 兜底,
        # 强制 manual_review 上限, 不进 high_conviction
        if prior_level(item) >= 2 and volume_ratio >= F4_TAPE_FALLBACK_MIN_VOL_RATIO:
            snap_pct = compute_pct(snapshot) if snapshot_is_fresh(snapshot, now) else None
            snap_headroom = limit_headroom_pct(snapshot) if snapshot_is_fresh(snapshot, now) else None
            if (
                snap_pct is not None and snap_pct >= F4_TAPE_FALLBACK_MIN_PCT
                and snap_headroom is not None and snap_headroom >= F4_MIN_LIMIT_HEADROOM_PCT
            ):
                state["f4_breakout_bar_time"] = latest_time.isoformat()
                return {
                    "signal_family": "F4_watch_breakout_confirm",
                    "guidance_action": "manual_entry_condition_met",
                    "direction": "bullish",
                    "confidence": 0.62,
                    "gate_cap": "manual_review",
                    "trigger_price": trigger_price,
                    "support_price": numeric(boundaries.get("support_price")),
                    "stop_price": numeric(boundaries.get("stop_price")),
                    "target_price": numeric(boundaries.get("target_price")),
                    "boundary_sources": list(boundaries.get("boundary_sources") or []),
                    "limit_headroom_pct": snap_headroom,
                    "evidence_sources": [
                        "closed_5min_breakout_close",
                        f"volume_ratio_{round(volume_ratio, 2)}_vs_5day_same_slot",
                        f"intraday_pct_{round(snap_pct, 2)}",
                    ],
                    "why_now": (
                        f"closed bar {latest_close} > trigger {trigger_price}, "
                        f"vol x{round(volume_ratio, 2)}, intraday +{round(snap_pct, 2)}% (tape only)"
                    ),
                    "why_not_stronger": "tape_only_no_money_corroboration",
                }
        return None
    net_money = numeric(kpl.get("net_money"))
    active_buy_ratio = numeric(kpl.get("active_buy_ratio"))
    if net_money is None or net_money <= 0:
        return None
    if active_buy_ratio is None or active_buy_ratio < F4_MIN_ACTIVE_BUY_RATIO:
        return None

    headroom = limit_headroom_pct(snapshot) if snapshot_is_fresh(snapshot, now) else None
    if headroom is None or headroom < F4_MIN_LIMIT_HEADROOM_PCT:
        return None

    state["f4_breakout_bar_time"] = latest_time.isoformat()
    return {
        "signal_family": "F4_watch_breakout_confirm",
        "guidance_action": "manual_entry_condition_met",
        "direction": "bullish",
        "confidence": 0.72,
        "trigger_price": trigger_price,
        "support_price": numeric(boundaries.get("support_price")),
        "stop_price": numeric(boundaries.get("stop_price")),
        "target_price": numeric(boundaries.get("target_price")),
        "boundary_sources": list(boundaries.get("boundary_sources") or []),
        "limit_headroom_pct": headroom,
        "evidence_sources": [
            "closed_5min_breakout_close",
            f"volume_ratio_{round(volume_ratio, 2)}_vs_5day_same_slot",
            "kpl_net_money_positive",
            "limit_headroom_ok",
        ],
        "why_now": f"closed bar {latest_close} > trigger {trigger_price}, vol x{round(volume_ratio, 2)}, net_money {net_money}",
    }


def detect_watch_pullback(
    item: JsonObject,
    snapshot: JsonObject,
    kpl: JsonObject,
    kline_rows: list[JsonObject],
    boundaries: JsonObject,
    now: dt.datetime,
) -> Optional[JsonObject]:
    """F5: surged earlier, pulling back but structure intact (or lost)."""
    if not snapshot_is_fresh(snapshot, now):
        return None
    price = numeric(snapshot.get("price"))
    high = numeric(snapshot.get("high"))
    pre_close = numeric(snapshot.get("pre_close"))
    if price is None or high is None or pre_close is None or pre_close <= 0:
        return None
    peak_pct = (high - pre_close) / pre_close * 100.0
    if peak_pct < F5_MIN_PEAK_PCT:
        return None
    if price >= high * 0.995:
        return None
    vwap = compute_vwap(snapshot)
    closed = closed_5m_rows(kline_rows, now=now)
    if not closed or not latest_closed_5m_is_fresh(closed[-1], now):
        return None
    latest = closed[-1]
    latest_low = numeric(latest.get("low"))
    latest_close = numeric(latest.get("close"))
    support = numeric(boundaries.get("support_price")) if isinstance(boundaries, dict) else None
    kpl_fresh = kpl_is_fresh(kpl, now)
    net_money = numeric(kpl.get("net_money")) if kpl_fresh else None

    if vwap is not None and latest_close is not None and latest_close < vwap and net_money is not None and net_money < 0:
        return {
            "signal_family": "F5_watch_pullback_hold",
            "guidance_action": "momentum_lost_drop",
            "direction": "risk",
            "confidence": 0.6,
            "vwap_at_guidance": vwap,
            "evidence_sources": ["closed_5min_below_vwap", "kpl_net_money_negative"],
            "why_now": f"pullback lost vwap {vwap} with net_money {net_money}",
        }
    if support is not None and latest_low is not None and latest_low > support and vwap is not None and price > vwap and (net_money is None or net_money >= 0):
        return {
            "signal_family": "F5_watch_pullback_hold",
            "guidance_action": "pullback_holding_watch",
            "direction": "bullish",
            "confidence": 0.6,
            "gate_cap": "observe",
            "support_price": support,
            "vwap_at_guidance": vwap,
            "evidence_sources": ["pullback_above_pivot_low", "above_vwap"] + (["kpl_not_outflowing"] if net_money is not None else []),
            "why_now": f"peak {round(peak_pct, 2)}% pullback holding above support {support} and vwap {vwap}",
            "why_not_stronger": "observation_only_await_F4_reconfirmation",
        }
    return None


def detect_kpl_escalation(
    item: JsonObject,
    snapshot: JsonObject,
    now: dt.datetime,
    state: JsonObject | None = None,
) -> Optional[JsonObject]:
    """F6: KPL dynamic-pool phase escalated to CONFIRMED+ with consistent tape."""
    state = state if state is not None else {}
    phase = str(item.get("kpl_phase") or item.get("phase") or "").upper()
    if phase not in {"CONFIRMED", "EXECUTION"}:
        return None
    if state.get("f6_last_phase") == phase:
        return None
    if not snapshot_is_fresh(snapshot, now):
        return None
    price = numeric(snapshot.get("price"))
    open_price = numeric(snapshot.get("open"))
    pct = compute_pct(snapshot)
    if price is None or pct is None or pct <= 0:
        return None
    if open_price is not None and price <= open_price:
        return None
    state["f6_last_phase"] = phase
    # 改动4: prior>=2 池(用户高优先级)摘掉硬 observe cap, 升至 manual_review;
    # 其他池保持原 observe 行为
    item_prior = prior_level(item)
    gate_cap = "manual_review" if item_prior >= 2 else "observe"
    why_not = (
        "pool_upgrade_observation_only"
        if item_prior < 2
        else "pool_upgrade_pre_F4_confirmation"
    )
    return {
        "signal_family": "F6_kpl_phase_escalation",
        "guidance_action": "kpl_escalated_watch_upgrade",
        "direction": "bullish",
        "confidence": 0.6,
        "gate_cap": gate_cap,
        "evidence_sources": [f"kpl_phase_{phase.lower()}", "snapshot_consistent_positive"],
        "why_now": f"KPL phase escalated to {phase}, pct {pct}, above open",
        "why_not_stronger": why_not,
    }


def detect_intraday_strength(
    item: JsonObject,
    snapshot: JsonObject,
    kpl: JsonObject,
    fundflow: JsonObject | None,
    kline_rows: list[JsonObject],
    now: dt.datetime,
    state: JsonObject | None = None,
) -> Optional[JsonObject]:
    """F4b: intraday strength early-tip (manual_review only, never high_conviction).

    校准回顾 (THS intraday replay 20260519-20260612, 23 fires F4b money / 5 fires F4b tape):
      - F4b money next-open mean -2.15%, median -1.49% (与 F4 重叠 0, 是独立信号但未验证正 edge)
      - F4b tape-only next-open mean -3.39%, median -2.13% (5 样本, 方向明确差) → 直接砍

    因此当前定位收紧为:
      1) 强制 prior>=2 (positions / ths_self_selected / kpl_lock_king 等用户高优先池)
      2) 必须 KPL 或 fundflow money 双确认 (tape-only 路径删除)
      3) 永远 gate_cap=manual_review, 不允许进 high_conviction
         理由: high_conviction 在系统里表示"最高确信推送", F4b 没有闭合棒确认,
         也没有 F4 主路径的 KPL active_buy_ratio>=0.5 结构强度, 不应占用该层级.
      4) 功能定位是"F4 主路径之前的早期 manual_review 提示", 给 5-15 分钟提前量,
         如果后续 fire->EOD 校准也跑出负 edge, 整族该砍.

    Limit-headroom intentionally NOT enforced — covers near-limit-up cases.
    """
    state = state if state is not None else {}
    if not snapshot_is_fresh(snapshot, now):
        return None
    item_prior = prior_level(item)
    if item_prior < 2:
        return None
    price = numeric(snapshot.get("price"))
    high = numeric(snapshot.get("high"))
    open_price = numeric(snapshot.get("open"))
    pct = compute_pct(snapshot)
    if price is None or high is None or open_price is None or pct is None:
        return None
    if pct < F4B_MIN_PCT:
        return None
    if price <= open_price:
        return None
    if high <= 0 or price < high * F4B_MIN_PRICE_VS_HIGH:
        return None
    vol_ratio = cumulative_intraday_volume_ratio(kline_rows, now)
    if vol_ratio is None or vol_ratio < F4B_MIN_INTRADAY_VOL_RATIO:
        return None

    last_fire = state.get("f4b_last_fire")
    if last_fire:
        try:
            elapsed = (now - dt.datetime.fromisoformat(str(last_fire))).total_seconds()
        except ValueError:
            elapsed = None
        if elapsed is not None and elapsed < F4B_COOLDOWN_SECONDS:
            return None

    money_evidence: list[str] = []
    if kpl_is_fresh(kpl, now):
        net_money = numeric(kpl.get("net_money"))
        if net_money is not None and net_money > 0:
            money_evidence.append("kpl_net_money_positive")
    if not money_evidence:
        ff = fundflow if isinstance(fundflow, dict) else {}
        if fundflow_is_fresh(ff, now):
            main_net = numeric(ff.get("main_net"))
            estimated = bool(ff.get("estimated"))
            if not estimated and main_net is not None and main_net > 0:
                money_evidence.append("fundflow_main_net_positive")

    # tape-only 路径砍掉: 5 样本 next-open mean -3.39%, 无 money 直接拒触发
    if not money_evidence:
        return None

    state["f4b_last_fire"] = now.isoformat()

    evidence_sources = [
        f"intraday_pct_{round(pct, 2)}",
        f"price_near_high_{round(price / high, 3)}",
        f"volume_ratio_intraday_{round(vol_ratio, 2)}",
    ] + money_evidence

    return {
        "signal_family": "F4b_intraday_strength",
        "guidance_action": "intraday_strength_confirm",
        "direction": "bullish",
        "confidence": 0.62,
        # 强制 manual_review: replay edge 未验证前不允许 high_conviction
        "gate_cap": "manual_review",
        "evidence_sources": evidence_sources,
        # why_now 带上 replay 度量 + 退场建议, 让推送本身就传达"短脉冲"性质
        "why_now": (
            f"intraday +{round(pct, 2)}% near high {high}, "
            f"vol_ratio x{round(vol_ratio, 2)}, money corroborated; "
            f"replay: 30m{F4B_REPLAY_FIRE_TO_30M_PCT:+.2f}%/"
            f"max{F4B_REPLAY_FIRE_TO_MAX_PCT:+.2f}%/"
            f"EOD{F4B_REPLAY_FIRE_TO_EOD_PCT:+.2f}% "
            f"(n={F4B_REPLAY_SAMPLE_N} 短脉冲); "
            f"建议 {F4B_RECOMMENDED_EXIT_WINDOW_MIN}min 内决策或 "
            f"+{F4B_RECOMMENDED_TAKE_PROFIT_PCT}% 止盈"
        ),
        "why_not_stronger": "short_pulse_signal_exit_within_30min",
    }


# --------------------------------------------------------------------------
# three-layer gating
# --------------------------------------------------------------------------


def prior_level(item: JsonObject, eligible_families: set[str] | None = None) -> int:
    eligible = eligible_families if eligible_families is not None else PRIOR_ELIGIBLE_FAMILIES_FALLBACK
    if str(item.get("role") or "") == "hold":
        return 2
    source_family = str(item.get("source_family") or "")
    scorecard_family = str(item.get("scorecard_family") or "")
    if scorecard_family in eligible:
        return 2
    if source_family in {"kpl_lock_king_shadow"} and "kpl_lock_king" in eligible:
        return 2
    if source_family == "ths_self_selected":
        # 用户手工自选池: 直接享受 prior=2, 与 positions/hunter_plan/kpl_lock_king 同级
        return 2
    return 0


def effective_prior(item: JsonObject, detection: JsonObject, eligible_families: set[str] | None = None) -> int:
    base = prior_level(item, eligible_families)
    if base >= 2:
        return base
    if (
        str(detection.get("signal_family") or "") == "F4_watch_breakout_confirm"
        and str(item.get("source_family") or "") in F4_PRIOR2_SOURCE_FAMILIES
    ):
        return 2
    return base


def forbidden_zones(
    detection: JsonObject,
    freshness: JsonObject,
    zone: str,
    prior: int,
    item: JsonObject,
) -> list[str]:
    family = str(detection.get("signal_family") or "")
    direction = str(detection.get("direction") or "")
    is_defense = family in {"F1_hold_defense", "F2_hold_realization", "F3_hold_deterioration"}
    # 改动2/4: tape-only 家族不依赖闭合棒, 不查 limit_headroom (允许靠近涨停)
    is_tape_only = family in {"F4b_intraday_strength", "F6_kpl_phase_escalation"}
    is_participation = direction == "bullish" and family != "F2_hold_realization"
    zones: list[str] = []
    if not freshness.get("snapshot_fresh"):
        zones.append("snapshot_stale")
    if is_defense:
        return zones  # defense exempt from everything except snapshot staleness
    if not is_tape_only:
        if not freshness.get("last_closed_5m_fresh"):
            zones.append("closed_5min_stale_or_missing")
        if int(freshness.get("closed_bar_count") or 0) < 2:
            zones.append("insufficient_closed_bars")
    if is_participation:
        if zone == "opening_block":
            zones.append("opening_block_before_0940")
        if zone == "late_no_entry":
            zones.append("late_session_no_entry_after_1445")
        if not is_tape_only:
            headroom = numeric(detection.get("limit_headroom_pct"))
            if headroom is not None and headroom < F4_MIN_LIMIT_HEADROOM_PCT:
                zones.append("limit_headroom_below_2pct")
        readiness = str(item.get("scorecard_readiness") or "")
        if readiness == "not_ready" and prior < 2:
            zones.append("source_family_scorecard_not_ready")
    if zone == "midday_block":
        zones.append("midday_data_vacuum")
    if zone == "off_session":
        zones.append("off_session")
    return zones


def assign_gate_level(
    detection: JsonObject,
    prior: int,
    freshness: JsonObject,
    zones: list[str],
) -> tuple[str, str]:
    """Returns (gate_level, why_not_stronger)."""
    cap = str(detection.get("gate_cap") or "")
    family = str(detection.get("signal_family") or "")
    is_defense = family in {"F1_hold_defense", "F2_hold_realization", "F3_hold_deterioration"}

    if zones:
        return "observe", "forbidden_zones:" + ",".join(zones)
    if cap == "observe":
        return "observe", str(detection.get("why_not_stronger") or "detection_capped_observe")
    if cap == "manual_review":
        return "manual_review", str(detection.get("why_not_stronger") or "detection_capped_manual_review")

    core_ok = bool(freshness.get("snapshot_fresh"))
    if not is_defense:
        core_ok = core_ok and bool(freshness.get("last_closed_5m_fresh")) and int(freshness.get("closed_bar_count") or 0) >= 2

    if not core_ok:
        return "observe", "core_confirmation_incomplete"

    evidence = [str(item) for item in (detection.get("evidence_sources") or [])]
    has_money_bonus = any(source.startswith("kpl_") for source in evidence)
    has_volume_bonus = any(source.startswith("volume_ratio") for source in evidence)

    if is_defense:
        # defense: hold prior is implicit; manual_review by default,
        # high_conviction when money/structure evidence corroborates
        if prior >= 2 and (has_money_bonus or any(source.startswith("closed_5min") for source in evidence)):
            return "high_conviction", ""
        return "manual_review", "defense_without_corroborating_evidence"

    # 回放校准: 风险向警报(momentum_lost_drop 次日均-2.91%)有防守价值, 不受 prior 限制
    if str(detection.get("direction") or "") == "risk":
        return "manual_review", "risk_warning_default_level"

    if prior >= 2 and (has_money_bonus or has_volume_bonus):
        if has_money_bonus and has_volume_bonus:
            return "high_conviction", ""
        return "manual_review", "single_bonus_evidence_only"
    if prior >= 1:
        return "manual_review", "prior_level_below_high_conviction"
    return "observe", "no_prior_support"
