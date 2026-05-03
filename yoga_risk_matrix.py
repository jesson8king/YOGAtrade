#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧊 yoga_risk_matrix.py — 双因子风险矩阵
============================================================
[HP-5] 基于 KPL 市场温度与个股技术得分的非线性风险映射。
============================================================
"""

def score_to_risk(score: float, regime: str) -> str:
    """
    五档风险评级映射表
    同样 75 分的个股：
      - 过热(OVERHEATED)：ELEVATED（怕退潮拍死）
      - 主升(HOT)：       LOW       （强势可追）
      - 中性(NEUTRAL)：   MEDIUM
      - 弱势(COLD)：      HIGH      （独苗不持续）
      - 冰点(FROZEN)：    EXTREME   （强势股最后一棒）
    """
    matrix = {
        # score 区间:    [OVER, HOT,  NEU,  COLD, FROZ]
        (85, 200): ["ELEVATED","LOW",     "LOW",     "MEDIUM",  "HIGH"],
        (70,  85): ["HIGH",    "LOW",     "MEDIUM",  "HIGH",    "EXTREME"],
        (55,  70): ["EXTREME", "MEDIUM",  "MEDIUM",  "HIGH",    "EXTREME"],
        (40,  55): ["EXTREME", "HIGH",    "HIGH",    "HIGH",    "EXTREME"],
        (-100, 40): ["EXTREME", "EXTREME", "HIGH",    "HIGH",    "EXTREME"],
    }
    
    regimes = ["OVERHEATED", "HOT", "NEUTRAL", "COLD", "FROZEN"]
    if regime not in regimes:
        regime = "NEUTRAL"
    regime_idx = regimes.index(regime)
    
    for (lo, hi), row in matrix.items():
        if lo <= score < hi:
            return row[regime_idx]
            
    return "HIGH"

def compute_risk_level(stock_tech_score: float, market_temp: float, auction_strength: float = None) -> dict:
    """
    stock_tech_score: 个股技术面得分 0~100
    market_temp:      KPL 市场温度 0~100
    auction_strength: 竞价强度 -1.0~+1.0（可选，Phase2 才有）
    """
    # 1) 温度分档
    if   market_temp >= 80: regime = "OVERHEATED"   # 过热，谨防退潮
    elif market_temp >= 60: regime = "HOT"          # 主升
    elif market_temp >= 40: regime = "NEUTRAL"      # 震荡
    elif market_temp >= 20: regime = "COLD"         # 弱势
    else:                   regime = "FROZEN"       # 冰点

    # 2) 温度对个股得分的调制（非线性）
    # 过热时高分股放大风险（追高）；冰点时低分股放大风险（接刀）
    temp_factor = (market_temp - 50) / 50           # -1 ~ +1
    adjusted_score = stock_tech_score + temp_factor * 15

    explain_str = f"技术分{stock_tech_score:.1f} + 温度{market_temp:.1f}({regime}{temp_factor*15:+.1f})"

    # 3) 竞价强度修正（Phase2）
    if auction_strength is not None:
        # 竞价与温度同向 → 加强；反向 → 警示分歧
        if auction_strength * temp_factor > 0:
            adj = auction_strength * 8
            adjusted_score += adj
            explain_str += f" + 竞价同向({adj:+.1f})"
        else:
            adj = abs(auction_strength) * 5
            adjusted_score -= adj
            explain_str += f" - 竞价分歧({-adj:+.1f})"

    # 4) 五级风险映射
    risk_level = score_to_risk(adjusted_score, regime)
    
    explain_str += f" → {risk_level}"

    return {
        "level": risk_level,            # LOW / MEDIUM / ELEVATED / HIGH / EXTREME
        "regime": regime,
        "adjusted_score": round(adjusted_score, 2),
        "temp_factor": round(temp_factor, 2),
        "explain": explain_str
    }
