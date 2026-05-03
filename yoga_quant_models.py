#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA quant models: 8 rule-based signal functions.
"""

from __future__ import annotations

from math import exp
from typing import Dict, List, Optional


def _safe_div(a: float, b: float, default: float = 0.0) -> float:
    return a / b if b else default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def emotion_phase_transition(
    zt_count: int,
    lianban_height: int,
    lianban_count: int,
    zhaban_count: int,
    seal_rate: float,
    money_effect: float,
    hist_zt: List[float],
    hist_height: List[float],
    hist_lianban: List[float],
    hist_zhaban: List[float],
    hist_seal: List[float],
    hist_money: List[float],
) -> Dict[str, object]:
    """Prompt #1: 情绪周期相变预警"""
    yz = hist_zhaban[-1] if hist_zhaban else zhaban_count
    ym = hist_money[-1] if hist_money else money_effect
    ys = hist_seal[-1] if hist_seal else seal_rate
    yh = hist_height[-1] if hist_height else lianban_height
    yzt = hist_zt[-1] if hist_zt else zt_count

    today_touch = zt_count + zhaban_count
    y_touch = yzt + yz
    zhaban_rate = _safe_div(zhaban_count * 100.0, today_touch)
    y_zhaban_rate = _safe_div(yz * 100.0, y_touch)

    money_mom = money_effect - ym
    height_mom = lianban_height - yh
    seal_mom = seal_rate - ys
    zhaban_spike = zhaban_rate - y_zhaban_rate

    if zt_count <= 16 and lianban_height <= 2 and money_effect < 38:
        phase = "冰点"
    elif money_mom > 8 and zt_count >= 18 and seal_mom > 6:
        phase = "回暖"
    elif lianban_height >= 4 and lianban_count >= 5 and money_effect >= 48:
        phase = "发酵"
    elif lianban_height >= 6 and lianban_count >= 10 and seal_rate >= 72:
        phase = "高潮"
    elif zhaban_rate >= 38 and money_mom < -8 and height_mom < 0:
        phase = "退潮"
    else:
        phase = "混沌期"

    warning = None
    confidence = 0.58
    next_day = "延续当前周期"
    reason = "指标无显著背离。"

    peak_to_decline_score = 0.0
    if phase in ("发酵", "高潮"):
        peak_to_decline_score += _clamp((zhaban_rate - 28) / 12, 0, 1) * 0.45
        peak_to_decline_score += _clamp((-money_mom) / 12, 0, 1) * 0.30
        peak_to_decline_score += _clamp((-height_mom) / 2, 0, 1) * 0.15
        peak_to_decline_score += _clamp((58 - seal_rate) / 20, 0, 1) * 0.10

        if peak_to_decline_score >= 0.70:
            warning = "⚠️明日退潮概率>70%"
            confidence = 0.84
            next_day = "退潮"
            reason = (
                f"高位分歧上升：炸板率{zhaban_rate:.1f}%(+{zhaban_spike:.1f})，"
                f"赚钱效应{money_mom:+.1f}，连板高度{height_mom:+.0f}。"
            )
        elif peak_to_decline_score >= 0.55:
            warning = "⚠️明日退潮概率>60%"
            confidence = 0.73
            next_day = "退潮"
            reason = "高位指标出现共振转弱。"
    elif phase == "冰点":
        rebound_score = (
            _clamp((seal_mom - 8) / 10, 0, 1) * 0.45
            + _clamp((zt_count - yzt) / 8, 0, 1) * 0.30
            + _clamp((money_mom - 6) / 10, 0, 1) * 0.25
        )
        if rebound_score >= 0.75:
            warning = "🚀明日回暖概率>80%"
            confidence = 0.80
            next_day = "回暖"
            reason = "冰点修复信号同步增强。"

    return {
        "phase": phase,
        "transition_warning": warning,
        "confidence": round(confidence, 3),
        "next_day_prediction": next_day,
        "reason": reason,
    }


def seal_probability_model(
    pct: float,
    volume_ratio: float,
    turnover_rate: float,
    bid1_amount: float,
    ask1_amount: float,
    sector_zt_count: int,
    sector_temperature: int,
    market_emotion: float,
    time_str: str,
    circulating_mv: float,
    is_first_board: bool,
) -> Dict[str, object]:
    """Prompt #2: 封板概率精确模型"""
    bid_ask_ratio = bid1_amount / max(ask1_amount, 1e-6)
    circ_wan = max(circulating_mv * 10000.0, 1.0)
    bid_circ_ratio = bid1_amount / circ_wan * 100.0

    hh, mm = 10, 30
    try:
        hh, mm = [int(x) for x in time_str.split(":", 1)]
    except Exception:
        pass
    t = hh * 100 + mm
    time_bonus = 0.0
    if t <= 1000:
        time_bonus = 0.30
    elif 1300 <= t <= 1400:
        time_bonus = 0.50
    elif t >= 1430:
        time_bonus = 0.80

    x = -1.6
    x += _clamp((bid_circ_ratio - 1.0) / 4.0, -0.8, 1.3) * 1.2
    x += _clamp((bid_ask_ratio - 1.0) / 5.0, -0.6, 0.9) * 0.9
    x += _clamp((volume_ratio - 1.0) / 3.0, -0.4, 0.5) * 0.5
    x += _clamp((turnover_rate - 8.0) / 15.0, -0.3, 0.4) * 0.4
    x += _clamp((sector_zt_count - 2) / 8.0, -0.4, 0.6) * 0.6
    x += _clamp((sector_temperature - 50) / 50.0, -0.5, 0.5) * 0.5
    x += _clamp((market_emotion - 50) / 50.0, -0.4, 0.4) * 0.4
    x += time_bonus
    x += 0.15 if is_first_board else -0.05
    x += _clamp((pct - 8.0) / 2.0, -0.2, 0.5) * 0.35

    p = 1.0 / (1.0 + exp(-x))
    if bid_circ_ratio > 5.0:
        p = max(p, 0.92)
    if bid_circ_ratio < 1.0 and bid_ask_ratio < 1.2:
        p = min(p, 0.25)
    p = _clamp(p, 0.01, 0.99)

    if p > 0.7:
        level = "🔴高"
    elif p >= 0.4:
        level = "🟡中"
    else:
        level = "⚪低"

    key_factor = (
        "封单/流通盘比强" if bid_circ_ratio >= 2.5 else
        "尾盘时段加成" if time_bonus >= 0.8 else
        "卖压偏重"
    )
    return {
        "probability": round(p, 4),
        "level": level,
        "key_factor": key_factor,
        "confidence": round(_clamp(0.45 + abs(p - 0.5), 0.45, 0.92), 3),
    }


def fake_breakout_filter(
    prices_1min: List[float],
    volumes_1min: List[float],
    current_pct: float,
    high_pct: float,
    bid_ask_ratio: float,
    main_net_flow: float,
    upper_shadow_pct: float,
    prev_high: float,
    current_price: float,
) -> Dict[str, object]:
    """Prompt #3: 假突破识别过滤器"""
    if not prices_1min or len(prices_1min) < 8:
        return {"is_fake": False, "confidence": 0.35, "reason": "分钟数据不足"}

    recent3 = prices_1min[-3:]
    last_peak = max(prices_1min[-8:])
    drop_3m = _safe_div(last_peak - recent3[-1], last_peak) * 100
    rollback_fast = drop_3m >= 1.2

    vol_last3 = sum(volumes_1min[-3:]) if len(volumes_1min) >= 3 else 0.0
    vol_prev3 = sum(volumes_1min[-6:-3]) if len(volumes_1min) >= 6 else vol_last3
    vol_ratio_3m = _safe_div(vol_last3, vol_prev3, 1.0)

    breakout_ok = current_price > prev_high * 1.003 if prev_high > 0 else True
    fake_score = 0.0
    fake_score += 0.30 if rollback_fast else 0.0
    fake_score += 0.20 if vol_ratio_3m < 0.9 else 0.0
    fake_score += 0.18 if bid_ask_ratio < 1.0 else 0.0
    fake_score += 0.17 if main_net_flow < 0 else 0.0
    fake_score += 0.10 if upper_shadow_pct > 45 else 0.0
    fake_score += 0.08 if (high_pct - current_pct) > 1.8 else 0.0
    fake_score += 0.10 if not breakout_ok else 0.0
    fake_score = _clamp(fake_score, 0, 1)

    is_fake = fake_score >= 0.70
    reason = (
        f"3分钟回落{drop_3m:.2f}%，盘口比{bid_ask_ratio:.2f}，"
        f"主力净流{main_net_flow:.0f}万，上影{upper_shadow_pct:.0f}%"
    )
    return {"is_fake": is_fake, "confidence": round(fake_score, 3), "reason": reason}


def kline60_noise_filter(klines_60m: List[Dict[str, float]]) -> Dict[str, object]:
    """Prompt #4: 60min K线杂音过滤"""
    if not klines_60m or len(klines_60m) < 6:
        return {
            "is_valid_signal": False, "noise_level": 1.0, "filtered_trend": "flat",
            "support": 0.0, "resistance": 0.0,
        }
    highs = [float(k.get("high", 0)) for k in klines_60m]
    lows = [float(k.get("low", 0)) for k in klines_60m]
    closes = [float(k.get("close", 0)) for k in klines_60m]

    tr = []
    for i in range(1, len(klines_60m)):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(tr[-14:]) / max(min(14, len(tr)), 1)
    noise_thr = atr * 0.6
    eff_moves = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    valid_moves = [m for m in eff_moves if abs(m) >= noise_thr]
    noise_level = 1.0 - _safe_div(len(valid_moves), len(eff_moves), 0.0)
    noise_level = _clamp(noise_level, 0, 1)

    trend = "flat"
    if len(valid_moves) >= 2 and valid_moves[-1] > 0 and valid_moves[-2] > 0:
        trend = "up"
    elif len(valid_moves) >= 2 and valid_moves[-1] < 0 and valid_moves[-2] < 0:
        trend = "down"

    support = round(sum(sorted(lows[-10:])[:3]) / 3, 3)
    resistance = round(sum(sorted(highs[-10:], reverse=True)[:3]) / 3, 3)
    return {
        "is_valid_signal": trend != "flat" and noise_level <= 0.6,
        "noise_level": round(noise_level, 3),
        "filtered_trend": trend,
        "support": support,
        "resistance": resistance,
    }


def pullback_entry_locator(
    closes: List[float],
    volumes: List[float],
    highs: List[float],
    lows: List[float],
    ma5: float,
    ma10: float,
    ma20: float,
    current_pct: float,
    sector_hot: bool,
) -> Dict[str, object]:
    """Prompt #5: 回调买点精确定位"""
    if min(len(closes), len(volumes), len(highs), len(lows)) < 20:
        return {
            "is_valid_pullback": False, "entry_price": 0.0, "stop_loss": 0.0,
            "target": 0.0, "pullback_quality": "C", "reason": "样本不足",
        }
    c = closes[-1]
    hi = max(highs[-20:])
    lo = min(lows[-20:])
    fib382 = hi - (hi - lo) * 0.382
    vol5 = sum(volumes[-5:]) / 5
    vol20 = sum(volumes[-20:]) / 20
    vol_shrink = _safe_div(vol5, vol20, 1.0)

    bull_arrange = ma5 >= ma10 >= ma20
    near_ma20 = abs(c - ma20) / max(ma20, 1e-6) <= 0.02
    near_ma10 = abs(c - ma10) / max(ma10, 1e-6) <= 0.015
    near_fib = abs(c - fib382) / max(fib382, 1e-6) <= 0.015

    quality = "C"
    support = ma20
    if bull_arrange and near_ma20 and near_fib and vol_shrink < 0.9 and sector_hot:
        quality = "A"
        support = max(ma20, fib382)
    elif c >= ma20 and near_ma10 and vol_shrink <= 1.1:
        quality = "B"
        support = ma10

    valid = quality in ("A", "B") and current_pct > -5
    entry = round(support * 1.003, 3) if valid else 0.0
    stop = round(support * 0.98, 3) if valid else 0.0
    target = round(entry + (entry - stop) * (2.5 if quality == "A" else 2.0), 3) if valid else 0.0
    reason = f"{quality}级回调, vol5/vol20={vol_shrink:.2f}, fib382={fib382:.2f}"
    return {
        "is_valid_pullback": valid,
        "entry_price": entry,
        "stop_loss": stop,
        "target": target,
        "pullback_quality": quality,
        "reason": reason,
    }


def atr_dynamic_stop(
    entry_price: float,
    current_price: float,
    closes: List[float],
    highs: List[float],
    lows: List[float],
    holding_days: int,
    market_volatility: float,
    is_trend_stock: bool,
) -> Dict[str, object]:
    """Prompt #6: ATR自适应动态止损计算"""
    n = min(len(closes), len(highs), len(lows))
    if n < 5:
        base_stop = round(entry_price * 0.98, 3)
        return {"stop_loss_price": base_stop, "trailing_stop": base_stop, "risk_pct": 2.0, "method": "fallback"}

    tr = []
    for i in range(1, n):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(tr[-14:]) / max(min(14, len(tr)), 1)

    n_mult = 1.8
    n_mult += 0.5 if market_volatility >= 65 else (-0.3 if market_volatility <= 30 else 0.0)
    n_mult += 0.2 if is_trend_stock else -0.2
    n_mult = _clamp(n_mult, 1.5, 2.5)

    init_stop = entry_price - n_mult * atr
    peak = max(highs[-min(holding_days + 1, len(highs)):]) if holding_days > 0 else current_price
    profit = current_price - entry_price

    trailing = init_stop
    method = f"ATRx{n_mult:.2f}"
    if profit >= atr:
        trailing = max(trailing, entry_price)
        method += "+breakeven"
    if profit >= 2 * atr:
        trailing = max(trailing, peak - atr)
        method += "+trail"
    if holding_days >= 2:
        trailing = max(trailing, entry_price * 0.985)

    stop = round(min(current_price * 0.999, trailing), 3)
    risk_pct = _safe_div((entry_price - stop) * 100, entry_price)
    return {
        "stop_loss_price": stop,
        "trailing_stop": round(trailing, 3),
        "risk_pct": round(max(risk_pct, 0.1), 3),
        "method": method,
    }


def multi_tf_divergence(
    daily_closes: List[float],
    daily_volumes: List[float],
    min60_closes: List[float],
    min60_volumes: List[float],
    min15_closes: List[float],
    min15_volumes: List[float],
) -> Dict[str, object]:
    """Prompt #7: 多周期量价协同分析器"""
    def _div(closes: List[float], vols: List[float]) -> Optional[str]:
        if len(closes) < 6 or len(vols) < 6:
            return None
        p_chg = _safe_div(closes[-1] - closes[-6], closes[-6]) * 100
        v_chg = _safe_div(sum(vols[-3:]) - sum(vols[-6:-3]), max(sum(vols[-6:-3]), 1e-6)) * 100
        if p_chg > 2 and v_chg < -20:
            return "bearish"
        if p_chg < -2 and v_chg > 20:
            return "bearish"
        if p_chg > 1 and -35 < v_chg < -10:
            return "bullish"
        if p_chg < 0 and -30 < v_chg < -5:
            return "bullish"
        return None

    sigs = [
        ("daily", _div(daily_closes, daily_volumes)),
        ("60m", _div(min60_closes, min60_volumes)),
        ("15m", _div(min15_closes, min15_volumes)),
    ]
    bear_cnt = sum(1 for _, s in sigs if s == "bearish")
    bull_cnt = sum(1 for _, s in sigs if s == "bullish")

    if bear_cnt == 0 and bull_cnt == 0:
        return {"divergence_type": "none", "severity": 0.0, "timeframe": "-", "detail": "无明显背离"}
    if bear_cnt >= bull_cnt:
        typ = "bearish"
        cnt = bear_cnt
    else:
        typ = "bullish"
        cnt = bull_cnt

    sev = 0.3 if cnt == 1 else (0.6 if cnt == 2 else 0.9)
    tfs = ",".join(tf for tf, s in sigs if s == typ)
    return {"divergence_type": typ, "severity": sev, "timeframe": tfs, "detail": f"{typ} 共振 {tfs}"}


def sector_lifecycle_judge(
    days_active: int,
    zt_counts: List[int],
    dragon_boards: List[int],
    avg_pct: List[float],
    new_stock_ratio: List[float],
) -> Dict[str, object]:
    """Prompt #8: 板块生命周期阶段判定器"""
    if not zt_counts or not dragon_boards or not new_stock_ratio:
        return {"lifecycle": "death", "weight_adjustment": 0.0, "action": "禁止参与", "reason": "数据不足"}

    zt_now = zt_counts[-1]
    zt_prev = zt_counts[-2] if len(zt_counts) >= 2 else zt_now
    dragon_now = dragon_boards[-1]
    dragon_prev = dragon_boards[-2] if len(dragon_boards) >= 2 else dragon_now
    new_now = new_stock_ratio[-1]
    new_prev = new_stock_ratio[-2] if len(new_stock_ratio) >= 2 else new_now
    avg_now = avg_pct[-1] if avg_pct else 0.0

    shrinking_2d = len(zt_counts) >= 3 and zt_counts[-1] < zt_counts[-2] < zt_counts[-3]
    if shrinking_2d and dragon_now <= 2:
        return {"lifecycle": "death", "weight_adjustment": 0.0, "action": "禁止参与", "reason": "连缩两天且龙头塌陷"}
    if days_active <= 1 and zt_now >= 4:
        return {"lifecycle": "birth", "weight_adjustment": 1.3, "action": "轻仓试错龙头", "reason": "首日爆发"}
    if 2 <= days_active <= 3 and zt_now >= zt_prev:
        return {"lifecycle": "growth", "weight_adjustment": 1.5, "action": "主参与窗口", "reason": "扩散加速"}
    if days_active >= 4 and dragon_now >= dragon_prev and new_now >= 0.35 and avg_now > 1.5:
        return {"lifecycle": "peak", "weight_adjustment": 0.8, "action": "只做龙头", "reason": "高位博弈"}
    if days_active >= 5 and (new_now < new_prev - 0.12 or dragon_now <= dragon_prev):
        return {"lifecycle": "decline", "weight_adjustment": 0.5, "action": "减仓撤退", "reason": "新进占比下降+龙头停滞"}
    return {"lifecycle": "growth", "weight_adjustment": 1.0, "action": "择强参与", "reason": "中性扩散"}
