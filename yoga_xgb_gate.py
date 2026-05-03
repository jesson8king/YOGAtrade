#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_xgb_gate.py — V29 数据飞轮 · BUY 门禁三票投票

调用三道门：
  1. P(t2 >= 3%) >= 0.6   ← yoga_xgb_trainer.predict_proba
  2. math_veto.vetoed == False
  3. AI 看多 (verdict_to_bullish >= 0.55)

任意一道挂掉 → BUY 被拒。

接入点（建议）：
  - jaeger_live_sentry.py 在推送 BUY 类异动前调用 evaluate_buy_gate(...)
  - kpl_convergence_radar.py Mode B 推送前调用
  - yoga_brain_v3 / yoga_opus_brain 终审时把 P 写到 reason 链路

模型未训练时（cold-start）:
  自动降级为 2 票投票（math_veto + AI），并在 reason 注明 "xgb=cold_start"

API:
  evaluate_buy_gate(features, ai_verdict, math_veto_result=None) -> dict

返回 dict 字段:
  {
    "passed": bool,
    "votes": {"xgb":..., "math_veto":..., "ai":...},
    "P(t2>=3%)": float|None,
    "threshold": 0.6,
    "blockers": [str, ...],
    "reason": "可读说明"
  }
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

XGB_THRESHOLD_DEFAULT = 0.6
AI_BULLISH_THRESHOLD = 0.55
MIN_USABLE_AUC = 0.55


def _ai_bullish_from(features: Dict[str, Any], ai_verdict: Optional[str]) -> float:
    """优先 features['ai_bullish']，缺失就根据 verdict 推断。"""
    if "ai_bullish" in features:
        try:
            return float(features["ai_bullish"])
        except (TypeError, ValueError):
            pass
    try:
        from yoga_features import _ai_verdict_to_bullish
        return _ai_verdict_to_bullish(ai_verdict or "")
    except Exception:
        return 0.5


def _xgb_predict(features: Dict[str, Any]) -> Optional[float]:
    """惰性引入 XGBoost；模型不存在/未训练 → None。"""
    try:
        import json
        import os
        from yoga_features import FEATURE_NAMES
        from yoga_xgb_trainer import META_PATH, predict_proba

        if os.path.exists(META_PATH):
            with open(META_PATH, "r", encoding="utf-8") as f:
                meta = json.load(f)
            auc = meta.get("metrics", {}).get("auc_test")
            if auc is not None and float(auc) < MIN_USABLE_AUC:
                return None

        vec = [float(features.get(k, 0.0)) for k in FEATURE_NAMES]
        return predict_proba(vec)
    except Exception:
        return None


def evaluate_buy_gate(
    features: Dict[str, Any],
    ai_verdict: Optional[str] = None,
    math_veto_result: Optional[Any] = None,
    *,
    xgb_threshold: float = XGB_THRESHOLD_DEFAULT,
    ai_threshold: float = AI_BULLISH_THRESHOLD,
) -> Dict[str, Any]:
    """
    三票投票门禁。

    features: 13 维特征 dict（必须含 FEATURE_NAMES 全部键，可缺，缺则用 fallback）
    ai_verdict: 可选；若 features 缺 ai_bullish，会用 verdict 推断
    math_veto_result: 可选；yoga_math_veto.math_veto(...) 的返回，含 .vetoed
    """
    blockers: List[str] = []
    votes: Dict[str, str] = {}

    # Vote 1: XGBoost
    p = _xgb_predict(features)
    if p is None:
        votes["xgb"] = "cold_start"
        xgb_passed = True  # 冷启动期不阻断，让 math+AI 双票主导
    else:
        xgb_passed = p >= xgb_threshold
        votes["xgb"] = f"P={p:.3f} {'≥' if xgb_passed else '<'}{xgb_threshold}"
        if not xgb_passed:
            blockers.append(f"XGBoost P={p:.3f} 低于阈值 {xgb_threshold}")

    # Vote 2: math veto
    if math_veto_result is None:
        votes["math_veto"] = "skipped"
        math_passed = True
    else:
        vetoed = bool(getattr(math_veto_result, "vetoed", False))
        math_passed = not vetoed
        if vetoed:
            reasons = getattr(math_veto_result, "veto_reasons", [])
            votes["math_veto"] = f"vetoed: {reasons}"
            blockers.append(f"math_veto 否决: {reasons}")
        else:
            votes["math_veto"] = "pass"

    # Vote 3: AI 看多
    bullish = _ai_bullish_from(features, ai_verdict)
    ai_passed = bullish >= ai_threshold
    votes["ai"] = f"bullish={bullish:.2f} {'≥' if ai_passed else '<'}{ai_threshold}"
    if not ai_passed:
        blockers.append(f"AI 看多置信度 {bullish:.2f} 低于阈值 {ai_threshold}")

    passed = xgb_passed and math_passed and ai_passed
    if passed:
        reason = "✅ 三票通过 → BUY 放行"
    else:
        reason = "🚫 BUY 被拦截 | " + " ; ".join(blockers)

    return {
        "passed": passed,
        "votes": votes,
        "P(t2>=3%)": p,
        "ai_bullish": round(bullish, 3),
        "threshold": xgb_threshold,
        "blockers": blockers,
        "reason": reason,
    }


if __name__ == "__main__":
    sample = {
        "rsi14": 65,
        "volume_ratio": 2.1,
        "consecutive_limits": 0,
        "market_temperature": 60,
        "emotion_phase_idx": 2,
        "seal_probability": 0.55,
        "fake_breakout_confidence": 0.15,
        "pullback_grade": 1.0,
        "volume_price_severity": 0.5,
        "sector_lifecycle_weight": 1.2,
        "dragon_tiger_seat_score": 0.7,
        "narrative_layer": 2,
        "ai_bullish": 0.8,
    }
    import json
    print(json.dumps(evaluate_buy_gate(sample, ai_verdict="建议买入"), ensure_ascii=False, indent=2))
