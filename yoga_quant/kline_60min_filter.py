"""
yoga_quant/kline_60min_filter.py — 60min ATR 杂音过滤 (V28 模块 4) ⭐⭐

目标：在模式扫描器进入"多源匹配"前增加 60min 趋势确认门禁，
过滤掉震荡/横盘股，避免 K 线毛刺被当成趋势信号。

核心算法：
  1) ATR(14) 自适应噪音带：单根 60min K 线波动 < 0.5×ATR 视为杂音
  2) 连续 2 根有效 K 线同方向 = 趋势确认
  3) 高/低点聚类 = 支撑/压力位（取最近 N 根的局部 high/low）

输入 dict：
  - bars_60min: List[dict]  最旧 → 最新，每条至少含 high/low/close/open
  - atr_period: int 默认 14
  - cluster_n: int 高低点聚类窗口 (默认 5)

输出：
  {
    direction: "up" / "down" / "noise",
    confirmed: bool,                # 趋势是否确认
    atr: float,
    support: float,                  # 最近 cluster_n 根 low 聚类
    resistance: float,
    last_valid_bar: dict,
    reason: List[str]
  }
"""
from __future__ import annotations

from typing import Dict, Any, List


def _atr(bars: List[Dict[str, Any]], period: int = 14) -> float:
    """简化 ATR：(high-low + |high-prev_close| + |low-prev_close|) 三者最大值的 SMA"""
    if len(bars) < period + 1:
        return 0.0
    trs: List[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i].get("high", 0))
        l = float(bars[i].get("low", 0))
        pc = float(bars[i - 1].get("close", 0))
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    if len(trs) < period:
        return 0.0
    last = trs[-period:]
    return sum(last) / period


def _bar_direction(bar: Dict[str, Any], atr_val: float, ratio: float = 0.5) -> str:
    """单根 K 线方向：noise / up / down"""
    o = float(bar.get("open", 0))
    c = float(bar.get("close", 0))
    if atr_val <= 0:
        if c > o:
            return "up"
        if c < o:
            return "down"
        return "noise"
    if abs(c - o) < ratio * atr_val:
        return "noise"
    return "up" if c > o else "down"


def _cluster(values: List[float], n: int) -> float:
    if not values:
        return 0.0
    take = values[-n:] if len(values) >= n else values
    return sum(take) / len(take)


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    bars: List[Dict[str, Any]] = features.get("bars_60min", []) or []
    atr_period = int(features.get("atr_period", 14))
    cluster_n = int(features.get("cluster_n", 5))
    reason: List[str] = []

    if len(bars) < atr_period + 2:
        return {
            "direction": "noise",
            "confirmed": False,
            "atr": 0.0,
            "support": 0.0,
            "resistance": 0.0,
            "last_valid_bar": None,
            "reason": [f"60min K线数量不足 {len(bars)}/{atr_period+2}"],
        }

    atr_val = _atr(bars, atr_period)
    last = bars[-1]
    prev = bars[-2]
    last_dir = _bar_direction(last, atr_val)
    prev_dir = _bar_direction(prev, atr_val)

    confirmed = (last_dir != "noise" and last_dir == prev_dir)

    direction = last_dir
    if last_dir == "noise":
        # 退一步看连续 noise → 横盘
        reason.append("当前 60min K 线波动 < 0.5×ATR，判为杂音")
    elif not confirmed:
        reason.append(f"趋势未确认：上一根={prev_dir}, 当前={last_dir}")
    else:
        reason.append(f"60min 连续 2 根 {direction}, 趋势确认")

    highs = [float(b.get("high", 0)) for b in bars if b.get("high") is not None]
    lows = [float(b.get("low", 0)) for b in bars if b.get("low") is not None]
    resistance = _cluster(highs, cluster_n)
    support = _cluster(lows, cluster_n)

    return {
        "direction": direction,
        "confirmed": confirmed,
        "atr": round(atr_val, 4),
        "support": round(support, 4),
        "resistance": round(resistance, 4),
        "last_valid_bar": last,
        "reason": reason,
    }
