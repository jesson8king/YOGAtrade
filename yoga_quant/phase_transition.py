"""
yoga_quant/phase_transition.py — 情绪五阶段相变预警 (V28 模块 1) ⭐⭐⭐

目标：替换 jaeger_emotion_phase.py 的硬阈值"4 维加权打分"，升级为基于"
一阶+二阶差分 + 五阶段状态机"的相变预警，输出 0-1 连续置信度。

输入（5 天滑动窗口）：
  history: List[dict]  最旧 → 最新，每条至少含
      - zt_count        当日涨停数
      - lianban_height  当日最高连板高度（≥2板）
      - zhaban_count    当日炸板数
      - money_effect    赚钱效应分（0-100）

输出：
{
  "phase": one of [冰点, 回暖, 发酵, 高潮, 退潮],
  "phase_confidence": float 0-1,
  "transition_warning": Optional[str],
  "transition_probability": float 0-1,
  "metrics": {... 一阶差分/加速度/原始指标 ...},
  "reason": List[str]  人类可读的判定链路
}

无外部依赖，纯标准库。
"""

from __future__ import annotations

from typing import List, Dict, Any, Optional

PHASES = ("冰点", "回暖", "发酵", "高潮", "退潮")


def _get(d: Dict[str, Any], k: str, default: float = 0.0) -> float:
    try:
        return float(d.get(k, default) or 0)
    except (TypeError, ValueError):
        return default


def _diff(seq: List[float]) -> List[float]:
    return [b - a for a, b in zip(seq[:-1], seq[1:])]


def _avg(seq: List[float]) -> float:
    return sum(seq) / len(seq) if seq else 0.0


def _classify_phase(today: Dict[str, float], avg5: Dict[str, float]) -> Dict[str, float]:
    """五阶段隶属度评分（不互斥，最终取最高）"""
    zt = today["zt_count"]
    lh = today["lianban_height"]
    zb = today["zhaban_count"]
    me = today["money_effect"]
    avg_zt = avg5["zt_count"]
    avg_lh = avg5["lianban_height"]

    scores: Dict[str, float] = {p: 0.0 for p in PHASES}

    # 冰点：涨停 < 30, 连板高度 ≤2, 赚钱效应 < 30
    if zt < 30:
        scores["冰点"] += 0.4
    if lh <= 2:
        scores["冰点"] += 0.3
    if me < 30:
        scores["冰点"] += 0.3

    # 回暖：30 ≤ 涨停 < 60, 高度 3-5, 赚钱效应 30-50
    if 30 <= zt < 60:
        scores["回暖"] += 0.4
    if 3 <= lh <= 5:
        scores["回暖"] += 0.3
    if 30 <= me < 50:
        scores["回暖"] += 0.3

    # 发酵：60 ≤ 涨停 < 100, 高度 6-8, 赚钱效应 50-70
    if 60 <= zt < 100:
        scores["发酵"] += 0.4
    if 6 <= lh <= 8:
        scores["发酵"] += 0.3
    if 50 <= me < 70:
        scores["发酵"] += 0.3

    # 高潮：涨停 ≥ 100, 高度 ≥ 8, 赚钱效应 ≥ 70
    if zt >= 100:
        scores["高潮"] += 0.4
    if lh >= 8:
        scores["高潮"] += 0.3
    if me >= 70:
        scores["高潮"] += 0.3

    # 退潮：炸板率上升 + 赚钱效应回落 + 高度停滞
    zb_ratio = zb / max(zt, 1)
    if zb_ratio > 0.25:
        scores["退潮"] += 0.35
    if me < avg5["money_effect"] - 5:
        scores["退潮"] += 0.35
    if lh <= avg_lh and avg_zt > 60:
        scores["退潮"] += 0.30

    return scores


def evaluate(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Args:
      history: 最旧 → 最新的 5 天数据（不足 5 天会自动降级）

    Returns:
      见模块文档。所有数值都裁剪到 [0,1]。
    """
    reason: List[str] = []
    if not history:
        return {
            "phase": "冰点",
            "phase_confidence": 0.0,
            "transition_warning": None,
            "transition_probability": 0.0,
            "metrics": {},
            "reason": ["empty history → fallback 冰点"],
        }

    window = history[-5:]
    today = {
        "zt_count": _get(window[-1], "zt_count"),
        "lianban_height": _get(window[-1], "lianban_height"),
        "zhaban_count": _get(window[-1], "zhaban_count"),
        "money_effect": _get(window[-1], "money_effect"),
    }
    avg5 = {
        "zt_count": _avg([_get(w, "zt_count") for w in window]),
        "lianban_height": _avg([_get(w, "lianban_height") for w in window]),
        "zhaban_count": _avg([_get(w, "zhaban_count") for w in window]),
        "money_effect": _avg([_get(w, "money_effect") for w in window]),
    }

    # 一阶差分
    zt_seq = [_get(w, "zt_count") for w in window]
    me_seq = [_get(w, "money_effect") for w in window]
    lh_seq = [_get(w, "lianban_height") for w in window]
    zb_seq = [_get(w, "zhaban_count") for w in window]
    d_zt = _diff(zt_seq)
    d_me = _diff(me_seq)
    d_lh = _diff(lh_seq)
    d_zb = _diff(zb_seq)
    # 二阶差分（加速度）
    dd_me = _diff(d_me) if len(d_me) >= 2 else [0.0]

    # 阶段分类
    raw_scores = _classify_phase(today, avg5)
    total = sum(raw_scores.values()) or 1.0
    norm_scores = {k: v / total for k, v in raw_scores.items()}
    phase = max(norm_scores, key=norm_scores.get)
    confidence = round(norm_scores[phase], 3)
    reason.append(f"五阶段归一化得分 {norm_scores}, 选 {phase}")

    # 相变信号——核心：高潮→退潮（最危险）
    transition_prob = 0.0
    transition_warning: Optional[str] = None

    if phase == "高潮":
        # 高潮转退潮预警：炸板率上升 + 赚钱效应下降 + 连板高度停滞
        zb_ratio_today = today["zhaban_count"] / max(today["zt_count"], 1)
        zb_ratio_avg = avg5["zhaban_count"] / max(avg5["zt_count"], 1)
        zb_jump = max(0.0, zb_ratio_today - zb_ratio_avg)  # 0~0.5
        me_drop = max(0.0, -d_me[-1]) if d_me else 0.0  # 0~30
        lh_stall = 1.0 if (d_lh and d_lh[-1] <= 0) else 0.0
        me_decel = 1.0 if (dd_me and dd_me[-1] < 0) else 0.0

        # 加权：炸板跳升 0.4 + 赚钱回落 0.3 + 高度停滞 0.2 + 二阶减速 0.1
        transition_prob = (
            min(zb_jump * 4.0, 1.0) * 0.4
            + min(me_drop / 20.0, 1.0) * 0.3
            + lh_stall * 0.2
            + me_decel * 0.1
        )
        transition_prob = round(min(max(transition_prob, 0.0), 1.0), 3)

        if transition_prob >= 0.7:
            transition_warning = f"⚠️ 明日退潮概率 {int(transition_prob*100)}% (高潮→退潮拐点)"
            reason.append(f"高潮→退潮: 炸板率Δ={zb_jump:.2f}, 赚钱效应Δ={d_me[-1] if d_me else 0:.1f}")

    elif phase == "退潮":
        # 退潮中：判断是否进入冰点
        if today["money_effect"] < 30 and avg5["money_effect"] < 35:
            transition_prob = 0.6
            transition_warning = "⚠️ 退潮加速，可能进入冰点"

    elif phase == "冰点":
        # 冰点中：观察反弹苗头
        if d_me and d_me[-1] > 5 and today["zt_count"] > 30:
            transition_prob = 0.5
            transition_warning = "💡 冰点回暖信号萌芽"

    elif phase == "发酵":
        # 发酵→高潮的反向预警（看好）
        if d_zt and d_zt[-1] > 10 and d_lh and d_lh[-1] >= 1:
            transition_prob = 0.55
            transition_warning = "🚀 发酵→高潮加速"

    metrics = {
        "today": today,
        "avg5": avg5,
        "delta": {
            "zt_count": round(d_zt[-1], 2) if d_zt else 0,
            "lianban_height": round(d_lh[-1], 2) if d_lh else 0,
            "zhaban_count": round(d_zb[-1], 2) if d_zb else 0,
            "money_effect": round(d_me[-1], 2) if d_me else 0,
        },
        "accel": {
            "money_effect": round(dd_me[-1], 2) if dd_me else 0,
        },
        "phase_scores": {k: round(v, 3) for k, v in norm_scores.items()},
    }

    return {
        "phase": phase,
        "phase_confidence": confidence,
        "transition_warning": transition_warning,
        "transition_probability": transition_prob,
        "metrics": metrics,
        "reason": reason,
    }
