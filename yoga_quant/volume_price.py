"""
yoga_quant/volume_price.py — 三级共振量价背离 (V28 模块 7) ⭐

升级 yoga_math_veto Rule 2 单维度量价检测为日/60m/15m 三级共振判定。

四种关键模式：
  - bullish_low : 缩量上涨（低位）→ 多
  - bearish_high: 缩量冲高（高位）→ 空（最危险）
  - bearish_dump: 放量下跌 → 空
  - bullish_pull: 缩量回调（趋势中）→ 多

高位定义：close 处于近 60 日 [low, high] 通道的上 30%（>=0.7）

输入 dict（每级独立给）：
  - day:    {close, open, ma60_low, ma60_high, volume_ratio, prev_close}
  - h60:    同上（60min）
  - m15:    同上（15min）

输出：
  {
    severity: 0.0~0.9,
    direction: "bullish"/"bearish"/"neutral",
    pattern: 详细模式字典 {day:.., h60:.., m15:..},
    resonance_levels: int 0..3,
    reason: List[str]
  }
"""
from __future__ import annotations

from typing import Dict, Any, List, Optional


def _classify_one(level: Dict[str, Any]) -> str:
    """单级量价分类：bullish_low / bearish_high / bearish_dump / bullish_pull / neutral"""
    if not level:
        return "neutral"
    close = float(level.get("close", 0) or 0)
    open_ = float(level.get("open", close) or close)
    prev_close = float(level.get("prev_close", open_) or open_)
    lo = float(level.get("ma60_low", close) or close)
    hi = float(level.get("ma60_high", close) or close)
    vr = float(level.get("volume_ratio", 1.0) or 0)

    if hi <= lo:
        position = 0.5
    else:
        position = max(0.0, min(1.0, (close - lo) / (hi - lo)))

    pct = (close - prev_close) / prev_close * 100.0 if prev_close > 0 else 0.0

    if pct > 0.5 and vr < 0.85:
        if position < 0.3:
            return "bullish_low"   # 低位缩量上涨
        if position > 0.7:
            return "bearish_high"  # 高位缩量冲高 → 危险
        return "bullish_pull"      # 中位缩量
    if pct < -0.5 and vr > 1.3:
        return "bearish_dump"      # 放量下跌
    if -0.5 <= pct <= 0.5 and vr < 0.85:
        return "bullish_pull"      # 趋势中缩量回调
    return "neutral"


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    day = features.get("day", {}) or {}
    h60 = features.get("h60", {}) or {}
    m15 = features.get("m15", {}) or {}

    pat_day = _classify_one(day)
    pat_60 = _classify_one(h60)
    pat_15 = _classify_one(m15)
    patterns = {"day": pat_day, "h60": pat_60, "m15": pat_15}

    bearish_count = sum(1 for p in patterns.values() if p.startswith("bearish"))
    bullish_count = sum(1 for p in patterns.values() if p.startswith("bullish"))

    # 共振等级 (取占优方向的级数)
    if bearish_count > bullish_count:
        direction = "bearish"
        levels = bearish_count
    elif bullish_count > bearish_count:
        direction = "bullish"
        levels = bullish_count
    else:
        direction = "neutral"
        levels = 0

    severity_map = {0: 0.0, 1: 0.3, 2: 0.6, 3: 0.9}
    severity = severity_map.get(levels, 0.0)
    reason: List[str] = [f"day={pat_day}, h60={pat_60}, m15={pat_15} → 共振 {levels} 级"]

    if direction == "bearish" and levels == 3:
        reason.append("⚠️ 三级共振 bearish — 强建议 HOLD/减仓")
    elif direction == "bullish" and levels >= 2:
        reason.append("✅ 多级 bullish 共振 — 趋势确认")

    return {
        "severity": severity,
        "direction": direction,
        "resonance_levels": levels,
        "pattern": patterns,
        "reason": reason,
    }
