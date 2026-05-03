"""
yoga_quant/dynamic_stoploss.py — ATR 三段式动态止损 (V28 模块 6) ⭐⭐

替换原"固定 -2% 止损"。引入波动率自适应 + 三段式纪律：

  阶段 1：建仓后 → stop = entry - N * ATR  (N 由近 5 日年化波动率自适应 1.5~2.5)
  阶段 2：浮盈达到 1*ATR → 止损上移到保本位 (entry)
  阶段 3：浮盈达到 2*ATR → 移动止损 = max(stop_prev, max_close_since_entry - ATR)

T+2 纪律仍是硬兜底（由调用方决定，不在本模块强制）。

输入 dict：
  - entry_price: float
  - last_close:  float
  - max_close_since_entry: float (持仓以来的最高收盘价)
  - atr14: float (日线 ATR)
  - volatility_5d: float 近 5 日年化波动率（小数, 如 0.35 = 35%）
  - prev_stop: float 上一次止损值（启动时传 0）

输出：{ stop_loss, stage, n_atr, floating_pnl_pct, reason }
"""
from __future__ import annotations

from typing import Dict, Any, List


def _adaptive_n_atr(volatility_5d: float) -> float:
    """波动率越高 N 越大（防止被洗），越低 N 越小（紧贴止损）。
    映射区间：vol ≤ 0.20 → 1.5；vol ≥ 0.60 → 2.5；中间线性插值。
    """
    v = max(0.0, min(volatility_5d, 1.0))
    lo, hi = 0.20, 0.60
    if v <= lo:
        return 1.5
    if v >= hi:
        return 2.5
    return 1.5 + (v - lo) / (hi - lo) * 1.0


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    entry = float(features.get("entry_price", 0) or 0)
    close = float(features.get("last_close", 0) or 0)
    max_close = float(features.get("max_close_since_entry", close) or close)
    atr = float(features.get("atr14", 0) or 0)
    vol5 = float(features.get("volatility_5d", 0.30) or 0.30)
    prev_stop = float(features.get("prev_stop", 0) or 0)
    reason: List[str] = []

    if entry <= 0 or atr <= 0:
        return {
            "stop_loss": prev_stop,
            "stage": "init",
            "n_atr": 0,
            "floating_pnl_pct": 0.0,
            "reason": ["输入非法（entry/atr 为 0）"],
        }

    n = round(_adaptive_n_atr(vol5), 2)
    floating_pnl = (close - entry) / entry * 100.0
    floating_atr = (close - entry) / atr

    # 计算各阶段建议止损
    initial = entry - n * atr
    breakeven = entry
    trailing = max_close - atr

    if floating_atr < 1.0:
        stage = "stage1_initial"
        new_stop = initial
        reason.append(f"浮盈 {floating_atr:.2f}×ATR < 1，初始止损 {new_stop:.2f}")
    elif floating_atr < 2.0:
        stage = "stage2_breakeven"
        new_stop = max(prev_stop, breakeven)
        reason.append(f"浮盈 {floating_atr:.2f}×ATR ∈ [1,2)，止损上移到保本位 {new_stop:.2f}")
    else:
        stage = "stage3_trailing"
        new_stop = max(prev_stop, breakeven, trailing)
        reason.append(f"浮盈 {floating_atr:.2f}×ATR ≥ 2，移动止损 {new_stop:.2f}")

    # 单调性约束：止损只能上移
    if prev_stop > 0:
        new_stop = max(new_stop, prev_stop)

    return {
        "stop_loss": round(new_stop, 3),
        "stage": stage,
        "n_atr": n,
        "floating_pnl_pct": round(floating_pnl, 2),
        "floating_atr": round(floating_atr, 2),
        "atr14": round(atr, 4),
        "reason": reason,
    }
