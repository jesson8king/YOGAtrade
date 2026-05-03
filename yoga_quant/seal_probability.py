"""
yoga_quant/seal_probability.py — Logistic 封板概率模型 (V28 模块 2) ⭐⭐⭐

目标：替换 kpl_convergence_radar.py 的三档(🔴/🟡/⚪)硬阈值判定，
升级为可解释、可校准的 Logistic 概率模型。

特征 → logit:
  x1 = clip(seal_amount / float_market_cap, 0, 0.10) / 0.05  # 封单/流通市值，5%为强信号
  x2 = clip(sector_temperature / 100, 0, 1)                  # 板块温度
  x3 = time_bonus                                             # 时段加成 0/0.3/0.5/0.8
  x4 = clip(1 - float_market_cap / 100e8, 0, 1)               # 小盘易封
  x5 = clip(volume_ratio / 3, 0, 1)                           # 量比 / 3

logit = b0 + Σ wi * xi
p = sigmoid(logit)

权重经"先验+少量人工标注"标定，可在 risk_params.json 覆盖。

输入 dict：
  - seal_amount: 封单金额（元）
  - float_market_cap: 流通市值（元）
  - sector_temperature: 0-100
  - now_hhmm: "HH:MM" 字符串（可选，未提供时跳过 time_bonus）
  - volume_ratio: 量比
  - already_sealed: bool 当前是否已涨停（封板维持概率会更高）

输出：{ probability, level, key_factor, contributions, reason }
"""
from __future__ import annotations

import math
from typing import Dict, Any, List

# 默认权重（可被 risk_params.json 覆盖）
DEFAULT_WEIGHTS = {
    "b0": -1.6,    # 偏置
    "w1_seal_ratio": 3.5,
    "w2_sector_temp": 1.4,
    "w3_time_bonus": 1.2,
    "w4_smallcap": 1.0,
    "w5_volume": 0.8,
    "w6_already_sealed": 1.6,  # 已封板维持加成
}


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _time_bonus(now_hhmm: str) -> float:
    """中国 A 股时段加成：14:30 后 0.8、13:00-14:30 0.5、10:30-13:00 0.3、其他 0"""
    if not now_hhmm:
        return 0.0
    try:
        h, m = now_hhmm.split(":")
        t = int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return 0.0
    # 09:30-10:30 → 0.3 早盘
    # 10:30-13:00 → 0.3 (午前)
    # 13:00-14:30 → 0.5
    # 14:30-15:00 → 0.8 (尾盘抢筹)
    if 9 * 60 + 30 <= t < 10 * 60 + 30:
        return 0.3
    if 10 * 60 + 30 <= t < 13 * 60:
        return 0.3
    if 13 * 60 <= t < 14 * 60 + 30:
        return 0.5
    if 14 * 60 + 30 <= t <= 15 * 60:
        return 0.8
    return 0.0


def evaluate(
    features: Dict[str, Any],
    weights: Dict[str, float] = None,
) -> Dict[str, Any]:
    weights = {**DEFAULT_WEIGHTS, **(weights or {})}
    reason: List[str] = []

    seal_amount = float(features.get("seal_amount", 0) or 0)
    float_mc = float(features.get("float_market_cap", 0) or 0)
    sector_temp = float(features.get("sector_temperature", 0) or 0)
    now_hhmm = features.get("now_hhmm", "")
    volume_ratio = float(features.get("volume_ratio", 0) or 0)
    already_sealed = bool(features.get("already_sealed", False))

    # 特征工程
    if float_mc <= 0:
        seal_ratio = 0.0
    else:
        seal_ratio = _clip(seal_amount / float_mc, 0.0, 0.10) / 0.05  # 0..2，5%截断
    sector_norm = _clip(sector_temp / 100.0, 0.0, 1.0)
    tb = _time_bonus(str(now_hhmm))
    smallcap = _clip(1.0 - float_mc / 100e8, 0.0, 1.0) if float_mc > 0 else 0.5
    vol_norm = _clip(volume_ratio / 3.0, 0.0, 1.0)
    sealed_flag = 1.0 if already_sealed else 0.0

    contributions = {
        "seal_ratio":     weights["w1_seal_ratio"]    * seal_ratio,
        "sector_temp":    weights["w2_sector_temp"]   * sector_norm,
        "time_bonus":     weights["w3_time_bonus"]    * tb,
        "smallcap":       weights["w4_smallcap"]      * smallcap,
        "volume_ratio":   weights["w5_volume"]        * vol_norm,
        "already_sealed": weights["w6_already_sealed"] * sealed_flag,
    }

    logit = weights["b0"] + sum(contributions.values())
    p = round(_sigmoid(logit), 4)

    # 关键因子（贡献最大的特征）
    key_factor = max(contributions, key=lambda k: abs(contributions[k]))

    if p >= 0.7:
        level = "🔴高"
    elif p >= 0.4:
        level = "🟡中"
    else:
        level = "⚪低"

    reason.append(
        f"logit={logit:.2f}, p={p}, top={key_factor}({contributions[key_factor]:.2f})"
    )
    if seal_ratio >= 1.0:
        reason.append("封单/流通≥5%，几乎必封")

    return {
        "probability": p,
        "level": level,
        "key_factor": key_factor,
        "contributions": {k: round(v, 3) for k, v in contributions.items()},
        "logit": round(logit, 3),
        "reason": reason,
    }
