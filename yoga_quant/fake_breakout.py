"""
yoga_quant/fake_breakout.py — 假突破 5 维识别 (V28 模块 3) ⭐⭐⭐

目标：在 Mode B 推送之前拦截"假突破"信号，避免追高被埋。

5 维特征加权：
  1) 3 分钟回落速度 (核心)：> 1%/min 视为假突破
  2) 量比 < 1（缩量冲高）
  3) 上影线/实体 > 60%
  4) 主力资金净流出
  5) 买卖盘口比 < 1（卖压堆积）

输入 dict：
  - bars_3min: List[(t_idx, high, low, close)]  最近若干 3 分钟 K 线，最新在最后
  - last_high: float 突破后最高价
  - last_close: float 当前价
  - bar_open: float 当前 3 分钟 K 线开盘
  - bar_high: float 当前 3 分钟 K 线最高
  - bar_low: float 当前 3 分钟 K 线最低
  - volume_ratio: float
  - main_money_net: float （元，正=净流入）
  - bid_ask_ratio: float 买盘/卖盘量

输出：{ is_fake, confidence, dims, reason }
"""
from __future__ import annotations

from typing import Dict, Any, List, Tuple


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _retrace_speed_pct_per_min(bars_3min: List[Tuple], last_high: float) -> float:
    """从最高点回落速度（pct/分钟）。
    用最后一根 3min 的高点 → 现在收盘价的回落 / 3 分钟。
    """
    if not bars_3min or last_high <= 0:
        return 0.0
    last = bars_3min[-1]
    close_now = float(last[3]) if len(last) >= 4 else float(last[-1])
    drop_pct = (last_high - close_now) / last_high * 100.0
    if drop_pct <= 0:
        return 0.0
    # bars_3min 视为 3 分钟一根，估算斜率
    return drop_pct / 3.0


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    reason: List[str] = []

    bars_3min: List[Tuple] = features.get("bars_3min", []) or []
    last_high = float(features.get("last_high", 0) or 0)
    bar_open = float(features.get("bar_open", 0) or 0)
    bar_high = float(features.get("bar_high", 0) or 0)
    bar_low = float(features.get("bar_low", 0) or 0)
    last_close = float(features.get("last_close", 0) or 0)

    volume_ratio = float(features.get("volume_ratio", 1.0) or 0)
    main_money_net = float(features.get("main_money_net", 0) or 0)
    bid_ask_ratio = float(features.get("bid_ask_ratio", 1.0) or 0)

    # ---- 维度 1：3 分钟回落速度 ----
    retrace = _retrace_speed_pct_per_min(bars_3min, last_high)
    d1 = _clip(retrace / 1.0, 0.0, 1.0)  # 1%/min 满分
    if retrace > 1.0:
        reason.append(f"3min回落速度={retrace:.2f}%/min 超阈值1.0")

    # ---- 维度 2：量比 < 1 ----
    d2 = _clip((1.0 - volume_ratio), 0.0, 1.0) if volume_ratio < 1 else 0.0
    if volume_ratio < 1:
        reason.append(f"缩量冲高: vr={volume_ratio:.2f}")

    # ---- 维度 3：上影线/实体 > 60% ----
    body = abs(last_close - bar_open)
    upper_shadow = max(0.0, bar_high - max(last_close, bar_open))
    if body > 0:
        ratio = upper_shadow / body
    else:
        ratio = upper_shadow / max(bar_high - bar_low, 1e-6)
    d3 = _clip((ratio - 0.6) / 0.6, 0.0, 1.0)  # 0.6→0, 1.2+→1
    if ratio > 0.6:
        reason.append(f"上影/实体={ratio:.2f}")

    # ---- 维度 4：主力净流出 ----
    if main_money_net < 0:
        d4 = _clip(-main_money_net / 5e7, 0.0, 1.0)  # 5000 万为满
        reason.append(f"主力净流出 {main_money_net/1e4:.0f}万")
    else:
        d4 = 0.0

    # ---- 维度 5：买卖盘口比 < 1 ----
    if bid_ask_ratio < 1:
        d5 = _clip((1.0 - bid_ask_ratio), 0.0, 1.0)
        reason.append(f"卖压堆积 bid/ask={bid_ask_ratio:.2f}")
    else:
        d5 = 0.0

    # 加权组合（核心维度 1 权重最高）
    weights = {"d1": 0.40, "d2": 0.15, "d3": 0.20, "d4": 0.15, "d5": 0.10}
    confidence = (
        d1 * weights["d1"]
        + d2 * weights["d2"]
        + d3 * weights["d3"]
        + d4 * weights["d4"]
        + d5 * weights["d5"]
    )
    confidence = round(_clip(confidence, 0.0, 1.0), 3)
    is_fake = confidence >= 0.7

    return {
        "is_fake": is_fake,
        "confidence": confidence,
        "dims": {
            "retrace_speed": round(d1, 3),
            "shrink_volume": round(d2, 3),
            "upper_shadow":  round(d3, 3),
            "money_outflow": round(d4, 3),
            "bid_ask":       round(d5, 3),
        },
        "reason": reason or ["未触发任何假突破特征"],
    }
