#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_features.py — V29 数据飞轮 · 统一特征构造器

把原本散落在 sentry / brain / radar 各处的"打分/特征"集中到一个 13 维向量，
供 XGBoost / LoRA / shadow_trade / xgb_gate 共享。

特征清单（每维都标注 input 来源，缺失时用安全 fallback）：

  v0  rsi14                    [0..100]   缺失 → 50
  v1  volume_ratio             [0..10]    缺失 → 1.0
  v2  consecutive_limits       [0..10]    缺失 → 0
  v3  market_temperature       [0..100]   缺失 → 50
  v4  emotion_phase_idx        [0..4]     冰点/回暖/发酵/高潮/退潮  缺失→2
  v5  seal_probability         [0..1]     yoga_quant.seal_probability  缺失→0
  v6  fake_breakout_confidence [0..1]     yoga_quant.fake_breakout     缺失→0
  v7  pullback_grade           [0..1]     A=1.0 / B=0.6 / C=0.0 / -=0.5
  v8  volume_price_severity    [-0.9..0.9] +bull / -bear   缺失→0
  v9  sector_lifecycle_weight  [0..1.5]   yoga_quant.sector_lifecycle 缺失→1.0
  v10 dragon_tiger_seat_score  [0..1]     龙虎榜黄金席位匹配度  缺失→0
  v11 narrative_layer          [0..3]     L0/L1/L2/L3 策展层级  缺失→0
  v12 ai_bullish               [0..1]     AI 看多置信度  缺失→0.5

输出：dict + 同维 numpy 向量
"""
from __future__ import annotations

import os
import json
from typing import Any, Dict, List, Tuple, Optional

# 13 维特征名（顺序固定，模型训练 / 推理共享）
FEATURE_NAMES: Tuple[str, ...] = (
    "rsi14",
    "volume_ratio",
    "consecutive_limits",
    "market_temperature",
    "emotion_phase_idx",
    "seal_probability",
    "fake_breakout_confidence",
    "pullback_grade",
    "volume_price_severity",
    "sector_lifecycle_weight",
    "dragon_tiger_seat_score",
    "narrative_layer",
    "ai_bullish",
)
FEATURE_DIM = len(FEATURE_NAMES)

EMOTION_PHASE_MAP = {
    "ice": 0, "冰点": 0, "❄️冰点": 0,
    "warmup": 1, "回暖": 1, "🌧️偏冷": 1,
    "fermentation": 2, "发酵": 2, "⛅中性": 2,
    "climax": 3, "高潮": 3, "☀️偏热": 3,
    "decline": 4, "退潮": 4, "🔥过热": 4,
}

PULLBACK_GRADE_MAP = {
    "A": 1.0,
    "B": 0.6,
    "C": 0.0,
    "-": 0.5,
    "": 0.5,
    None: 0.5,
}

NARRATIVE_LAYER_MAP = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _ai_verdict_to_bullish(verdict: str) -> float:
    """把 AI 自然语言判决映射到 [0..1] 看多置信度。"""
    if not verdict:
        return 0.5
    s = str(verdict)
    bullish_kw = ["买入", "加仓", "BUY", "看多", "突破", "关注", "做多"]
    bearish_kw = ["卖出", "减仓", "清仓", "SELL", "看空", "破位", "止损", "回避"]
    hold_kw = ["持有", "持仓", "观察", "继续持", "HOLD", "WATCH"]
    bull = sum(1 for k in bullish_kw if k in s)
    bear = sum(1 for k in bearish_kw if k in s)
    hold = sum(1 for k in hold_kw if k in s)
    if bull > bear and bull > 0:
        return 0.85 if "加仓" in s or "买入" in s else 0.7
    if bear > bull and bear > 0:
        return 0.15 if "清仓" in s or "止损" in s else 0.3
    if hold > 0:
        return 0.5
    return 0.5


def build_features(
    raw: Dict[str, Any],
    *,
    yoga_quant_enabled: bool = True,
) -> Dict[str, Any]:
    """
    从原始上下文 dict 构造统一特征。

    raw 期望字段（全部可选，缺啥默认啥）：
      ts_code, name,
      rsi14, volume_ratio, consecutive_limits,
      market_temperature, emotion_phase, sector_lifecycle,
      seal_probability, fake_breakout_confidence,
      pullback_grade, volume_price_severity,
      dragon_tiger_seat_score, narrative_layer,
      ai_verdict (str)
    """
    f: Dict[str, float] = {}

    f["rsi14"] = _clip(_safe_float(raw.get("rsi14"), 50.0), 0.0, 100.0)
    f["volume_ratio"] = _clip(_safe_float(raw.get("volume_ratio"), 1.0), 0.0, 10.0)
    f["consecutive_limits"] = _clip(
        _safe_float(raw.get("consecutive_limits"), 0.0), 0.0, 10.0
    )
    f["market_temperature"] = _clip(
        _safe_float(raw.get("market_temperature"), 50.0), 0.0, 100.0
    )

    ep = raw.get("emotion_phase", "")
    if isinstance(ep, str) and ep in EMOTION_PHASE_MAP:
        f["emotion_phase_idx"] = float(EMOTION_PHASE_MAP[ep])
    else:
        f["emotion_phase_idx"] = _clip(_safe_float(ep, 2.0), 0.0, 4.0)

    f["seal_probability"] = _clip(
        _safe_float(raw.get("seal_probability"), 0.0), 0.0, 1.0
    )
    f["fake_breakout_confidence"] = _clip(
        _safe_float(raw.get("fake_breakout_confidence"), 0.0), 0.0, 1.0
    )

    pg = raw.get("pullback_grade")
    if pg in PULLBACK_GRADE_MAP:
        f["pullback_grade"] = PULLBACK_GRADE_MAP[pg]
    else:
        f["pullback_grade"] = _clip(_safe_float(pg, 0.5), 0.0, 1.0)

    f["volume_price_severity"] = _clip(
        _safe_float(raw.get("volume_price_severity"), 0.0), -1.0, 1.0
    )
    f["sector_lifecycle_weight"] = _clip(
        _safe_float(raw.get("sector_lifecycle_weight"), 1.0), 0.0, 1.5
    )
    f["dragon_tiger_seat_score"] = _clip(
        _safe_float(raw.get("dragon_tiger_seat_score"), 0.0), 0.0, 1.0
    )

    nl = raw.get("narrative_layer", 0)
    if isinstance(nl, str) and nl in NARRATIVE_LAYER_MAP:
        f["narrative_layer"] = float(NARRATIVE_LAYER_MAP[nl])
    else:
        f["narrative_layer"] = _clip(_safe_float(nl, 0.0), 0.0, 3.0)

    if "ai_bullish" in raw:
        f["ai_bullish"] = _clip(_safe_float(raw.get("ai_bullish"), 0.5), 0.0, 1.0)
    else:
        f["ai_bullish"] = _ai_verdict_to_bullish(raw.get("ai_verdict", ""))

    return f


def feature_vector(raw: Dict[str, Any]) -> List[float]:
    f = build_features(raw)
    return [f[k] for k in FEATURE_NAMES]


def auto_extract_from_quant(
    history_5d: Optional[List[Dict[str, Any]]] = None,
    seal_inputs: Optional[Dict[str, Any]] = None,
    fake_inputs: Optional[Dict[str, Any]] = None,
    pullback_inputs: Optional[Dict[str, Any]] = None,
    volprice_inputs: Optional[Dict[str, Any]] = None,
    sector_inputs: Optional[Dict[str, Any]] = None,
) -> Dict[str, float]:
    """
    用现成的 yoga_quant 8 模块输入字典自动跑出 5 维 quant 特征。
    任何模块异常就 fallback，绝不抛错。
    """
    out: Dict[str, float] = {}
    try:
        if history_5d is not None:
            from yoga_quant import phase_transition as _pt
            r = _pt.evaluate(history_5d) or {}
            phase = r.get("phase", "")
            out["emotion_phase"] = phase
    except Exception:
        pass

    try:
        if seal_inputs is not None:
            from yoga_quant import seal_probability as _sp
            r = _sp.evaluate(seal_inputs) or {}
            out["seal_probability"] = r.get("probability", 0.0)
    except Exception:
        pass

    try:
        if fake_inputs is not None:
            from yoga_quant import fake_breakout as _fb
            r = _fb.evaluate(fake_inputs) or {}
            out["fake_breakout_confidence"] = r.get("confidence", 0.0)
    except Exception:
        pass

    try:
        if pullback_inputs is not None:
            from yoga_quant import pullback_locator as _pl
            r = _pl.evaluate(pullback_inputs) or {}
            out["pullback_grade"] = r.get("grade", "-")
    except Exception:
        pass

    try:
        if volprice_inputs is not None:
            from yoga_quant import volume_price as _vp
            r = _vp.evaluate(volprice_inputs) or {}
            sev = r.get("severity", 0.0)
            direction = r.get("direction", "neutral")
            sign = -1.0 if direction == "bearish" else (1.0 if direction == "bullish" else 0.0)
            out["volume_price_severity"] = sev * sign
    except Exception:
        pass

    try:
        if sector_inputs is not None:
            from yoga_quant import sector_lifecycle as _sl
            r = _sl.evaluate(sector_inputs) or {}
            out["sector_lifecycle_weight"] = r.get("weight", 1.0)
    except Exception:
        pass

    return out


if __name__ == "__main__":
    sample = {
        "ts_code": "300265.SZ",
        "rsi14": 72.5,
        "volume_ratio": 2.4,
        "market_temperature": 65,
        "emotion_phase": "fermentation",
        "seal_probability": 0.55,
        "fake_breakout_confidence": 0.2,
        "pullback_grade": "A",
        "volume_price_severity": 0.6,
        "sector_lifecycle_weight": 1.2,
        "dragon_tiger_seat_score": 0.8,
        "narrative_layer": "L2",
        "ai_verdict": "建议买入，放量突破",
    }
    f = build_features(sample)
    print(json.dumps(f, ensure_ascii=False, indent=2))
    print("vector:", feature_vector(sample))
    print("dim:", FEATURE_DIM)
