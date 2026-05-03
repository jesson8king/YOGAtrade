"""
yoga_quant/sector_lifecycle.py — 板块 5 阶段生命周期 (V28 模块 8) ⭐

替换 kpl_market_pulse.py 4 维等权线性叠加，引入板块状态机：

  birth (首日)        → weight=1.3 (重看龙头封板力度)
  growth (2-3 天)      → weight=1.5 (最佳参与窗口)
  peak (4 天高潮)      → weight=0.8 (只追龙头)
  decline (5 天+)      → weight=0.5
  death (连续 2 天缩水) → weight=0

  核心信号：
    新进涨停股占比 ↓ + 龙头高度停滞 → peak → decline

输入 dict：
  history: List[dict] 板块每日数据，最旧 → 最新，每条 {
    date: str, zt_count: int, leader_height: int,
    new_zt_pct: float (新进涨停股占比 0-1),
    fund_inflow: float (亿元), turnover_ratio: float
  }

输出：{ stage, day_in_stage, weight, reason, metrics }
"""
from __future__ import annotations

from typing import Dict, Any, List


WEIGHTS = {
    "birth":   1.3,
    "growth":  1.5,
    "peak":    0.8,
    "decline": 0.5,
    "death":   0.0,
}


def _get(d: Dict[str, Any], k: str, default=0.0) -> float:
    try:
        return float(d.get(k, default) or 0)
    except (TypeError, ValueError):
        return default


def evaluate(features: Dict[str, Any]) -> Dict[str, Any]:
    history: List[Dict[str, Any]] = features.get("history", []) or []
    reason: List[str] = []

    if not history:
        return {
            "stage": "birth",
            "day_in_stage": 0,
            "weight": WEIGHTS["birth"],
            "metrics": {},
            "reason": ["empty history → birth"],
        }

    # 计算每日热度
    daily_heat = []
    for d in history:
        zt = _get(d, "zt_count")
        h = _get(d, "leader_height")
        f = _get(d, "fund_inflow")
        new_pct = _get(d, "new_zt_pct")
        # 简化热度公式
        heat = zt * 0.4 + h * 5 + f * 2 + new_pct * 50
        daily_heat.append(heat)

    n = len(history)
    today = history[-1]
    last_zt = _get(today, "zt_count")
    last_height = _get(today, "leader_height")
    last_new_pct = _get(today, "new_zt_pct")

    # 阶段判定逻辑
    # 1) 死亡：最近 2 天热度连续下降 ≥ 50% / 连板高度归 0 / 涨停数 < 3
    if n >= 2:
        d1 = daily_heat[-1]
        d2 = daily_heat[-2]
        if (last_height <= 1 and last_zt < 3) or (d2 > 0 and d1 / d2 < 0.3):
            reason.append("热度大幅缩水 / 连板归零 → death")
            return {
                "stage": "death",
                "day_in_stage": _count_decline_days(daily_heat),
                "weight": WEIGHTS["death"],
                "metrics": {"heat_seq": [round(h, 1) for h in daily_heat[-5:]]},
                "reason": reason,
            }

    # 2) 衰退：连续 ≥2 天热度下行
    decline_days = _count_decline_days(daily_heat)
    if decline_days >= 2:
        reason.append(f"连续 {decline_days} 天热度下行 → decline")
        return {
            "stage": "decline",
            "day_in_stage": decline_days,
            "weight": WEIGHTS["decline"],
            "metrics": {"heat_seq": [round(h, 1) for h in daily_heat[-5:]]},
            "reason": reason,
        }

    # 3) 高潮：4+ 天高位 + 新进占比下降
    if n >= 4 and daily_heat[-1] >= max(daily_heat[:-1]) * 0.9:
        if last_new_pct < 0.30 and last_height > 0:
            reason.append(f"4天高位+新进涨停占比{last_new_pct:.2f}<30% → peak")
            return {
                "stage": "peak",
                "day_in_stage": n - _stage1_start(daily_heat),
                "weight": WEIGHTS["peak"],
                "metrics": {"heat_seq": [round(h, 1) for h in daily_heat[-5:]]},
                "reason": reason,
            }

    # 4) 成长：2-3 天连续上行
    if n >= 2 and daily_heat[-1] > daily_heat[-2]:
        reason.append("热度连续上行 → growth")
        return {
            "stage": "growth",
            "day_in_stage": _count_growth_days(daily_heat),
            "weight": WEIGHTS["growth"],
            "metrics": {"heat_seq": [round(h, 1) for h in daily_heat[-5:]]},
            "reason": reason,
        }

    # 5) 默认 birth
    reason.append("初日或不足 2 天数据 → birth")
    return {
        "stage": "birth",
        "day_in_stage": 1,
        "weight": WEIGHTS["birth"],
        "metrics": {"heat_seq": [round(h, 1) for h in daily_heat[-5:]]},
        "reason": reason,
    }


def _count_decline_days(heat_seq: List[float]) -> int:
    cnt = 0
    for i in range(len(heat_seq) - 1, 0, -1):
        if heat_seq[i] < heat_seq[i - 1]:
            cnt += 1
        else:
            break
    return cnt


def _count_growth_days(heat_seq: List[float]) -> int:
    cnt = 0
    for i in range(len(heat_seq) - 1, 0, -1):
        if heat_seq[i] > heat_seq[i - 1]:
            cnt += 1
        else:
            break
    return cnt


def _stage1_start(heat_seq: List[float]) -> int:
    """首次显著启动日索引（粗糙估计）"""
    if not heat_seq:
        return 0
    base = sum(heat_seq[:1]) / 1
    for i, h in enumerate(heat_seq):
        if h > base * 1.5:
            return i
    return 0
