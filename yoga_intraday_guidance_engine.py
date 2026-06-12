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
# 回放校准(guidance_replay 20260317-20260612): hunter_plan 仅 F4 有正 edge, 其余家族保持 prior=0
F4_PRIOR2_SOURCE_FAMILIES = {"hunter_plan"}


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
    return {
        "signal_family": "F6_kpl_phase_escalation",
        "guidance_action": "kpl_escalated_watch_upgrade",
        "direction": "bullish",
        "confidence": 0.6,
        "gate_cap": "observe",
        "evidence_sources": [f"kpl_phase_{phase.lower()}", "snapshot_consistent_positive"],
        "why_now": f"KPL phase escalated to {phase}, pct {pct}, above open",
        "why_not_stronger": "pool_upgrade_only_participation_requires_F4",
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
        return 1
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
    is_participation = direction == "bullish" and family != "F2_hold_realization"
    zones: list[str] = []
    if not freshness.get("snapshot_fresh"):
        zones.append("snapshot_stale")
    if is_defense:
        return zones  # defense exempt from everything except snapshot staleness
    if not freshness.get("last_closed_5m_fresh"):
        zones.append("closed_5min_stale_or_missing")
    if int(freshness.get("closed_bar_count") or 0) < 2:
        zones.append("insufficient_closed_bars")
    if is_participation:
        if zone == "opening_block":
            zones.append("opening_block_before_0940")
        if zone == "late_no_entry":
            zones.append("late_session_no_entry_after_1445")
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
