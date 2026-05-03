"""
yoga_quant/pullback_locator.py — 斐波那契回调买点 (V28 模块 5) ⭐⭐

目标：替换 kpl_convergence_radar.py gate_mode_a() 的 0~5% 粗糙阈值，
精确识别 A/B/C 三档回调买点，并输出 entry/stop_loss/target 三元组。

输入 dict：
  - high_recent: float  最近一波上涨高点
  - low_recent: float   高点之前的启动低点
  - last_close: float   当前价
  - ma20: float
  - ma10: float
  - ma60: float (可选)
  - volume_ratio: float 当前量比 (用于"缩量回踩"判断)
  - bullish_alignment: bool 多头排列 (MA5>MA10>MA20)，可选

斐波那契回撤位：
  retr_38 = high - 0.382 * (high - low)
  retr_50 = high - 0.5   * (high - low)
  retr_61 = high - 0.618 * (high - low)

A 级（最优）：缩量(vr<0.8) + 多头排列 + 触及 38.2% / MA20
B 级（中性）：触及 MA10 + 量能中性(0.8≤vr≤1.5)
C 级（放弃）：跌破 MA20 / 跌破 61.8% 回撤

输出 grade + entry / stop_loss / target / risk_reward
"""
from __future__ import annotations

from typing import Dict, Any, List


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    high = float(features.get("high_recent", 0) or 0)
    low = float(features.get("low_recent", 0) or 0)
    close = float(features.get("last_close", 0) or 0)
    ma20 = float(features.get("ma20", 0) or 0)
    ma10 = float(features.get("ma10", 0) or 0)
    ma60 = float(features.get("ma60", 0) or 0)
    vr = float(features.get("volume_ratio", 1.0) or 0)
    bullish = bool(features.get("bullish_alignment", False))
    reason: List[str] = []

    if high <= 0 or low <= 0 or close <= 0 or high <= low:
        return {
            "grade": "X",
            "entry": 0.0,
            "stop_loss": 0.0,
            "target": 0.0,
            "risk_reward": 0.0,
            "fib_levels": {},
            "reason": ["输入价位异常，无法定位回调买点"],
        }

    span = high - low
    fib = {
        "38.2": round(high - 0.382 * span, 3),
        "50.0": round(high - 0.500 * span, 3),
        "61.8": round(high - 0.618 * span, 3),
    }

    grade = "X"
    entry = 0.0
    stop_loss = 0.0
    target = 0.0

    # C 级：先判定淘汰
    if ma20 > 0 and close < ma20 * 0.99:
        reason.append(f"close<MA20*0.99 ({close:.2f}<{ma20:.2f})")
        grade = "C"
    elif close < fib["61.8"]:
        reason.append(f"跌破 61.8% 回撤位 {fib['61.8']}")
        grade = "C"
    else:
        # 评估 A / B
        near_38 = abs(close - fib["38.2"]) / fib["38.2"] < 0.02
        near_ma20 = ma20 > 0 and abs(close - ma20) / ma20 < 0.015
        near_ma10 = ma10 > 0 and abs(close - ma10) / ma10 < 0.015

        if (near_38 or near_ma20) and bullish and vr < 0.8:
            grade = "A"
            entry = round(close, 3)
            stop_loss = round(min(fib["61.8"], ma20 * 0.97 if ma20 > 0 else fib["61.8"]), 3)
            # target: 反弹到前高 → 回到 0.382 之上看 1.618 投射
            target = round(high + 0.382 * span, 3)
            reason.append("缩量回踩+多头排列+38.2%/MA20 → A 级")
        elif near_ma10 and 0.8 <= vr <= 1.5:
            grade = "B"
            entry = round(close, 3)
            stop_loss = round(fib["61.8"], 3)
            target = round(high, 3)
            reason.append("回踩 MA10+量能中性 → B 级")
        else:
            grade = "B-"
            entry = round(close, 3)
            stop_loss = round(min(fib["61.8"], (ma20 * 0.97) if ma20 > 0 else fib["61.8"]), 3)
            target = round(high, 3)
            reason.append("普通回撤区间，标记 B- (观察)")

    risk = max(entry - stop_loss, 0.0)
    reward = max(target - entry, 0.0)
    rr = round(reward / risk, 2) if risk > 0 else 0.0

    return {
        "grade": grade,
        "entry": entry,
        "stop_loss": stop_loss,
        "target": target,
        "risk_reward": rr,
        "fib_levels": fib,
        "reason": reason,
    }
