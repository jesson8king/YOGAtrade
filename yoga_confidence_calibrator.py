#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_confidence_calibrator.py — V25.1 置信度校准引擎
============================================================
核心设计:
  将 AI 原始置信度 × 因子评分 × 市场体制 → 校准后置信度

  这不是简单的加权平均，而是贝叶斯更新的思路:
  - AI 给出先验判断（confidence 1-10）
  - 因子评分提供量化证据（更新先验）
  - 市场体制决定信谁多一点（动态权重）

使用方式:
  from yoga_confidence_calibrator import calibrate, format_calibration_context

  # 注入 Brain prompt（每只候选股附加校准上下文）
  ctx = format_calibration_context(ts_code, factor_score, factor_percentile)

  # 校准 AI 输出的置信度
  calibrated = calibrate(ai_confidence, factor_percentile, regime)
============================================================
"""

import os
import json
import logging
from datetime import datetime

logger = logging.getLogger("yoga.calibrator")

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, "track")

# ============================================================
#  历史置信度校准表（来自 backtest_hub.confidence_calibration）
#  key = AI 原始置信度, value = 历史实际胜率
# ============================================================
CONFIDENCE_CALIBRATION = {
    1: {"win_rate": 39.8, "avg_pnl": -0.82, "sample": 83},
    2: {"win_rate": 50.7, "avg_pnl": 0.54, "sample": 211},
    3: {"win_rate": 56.4, "avg_pnl": 0.46, "sample": 289},
    4: {"win_rate": 50.5, "avg_pnl": 1.18, "sample": 218},
    5: {"win_rate": 42.1, "avg_pnl": 0.11, "sample": 159},
    6: {"win_rate": 47.9, "avg_pnl": 0.00, "sample": 73},
    7: {"win_rate": 86.7, "avg_pnl": 3.92, "sample": 15},
}


def _load_calibration_table():
    """从 backtest_hub.json 加载最新校准表（如有则覆盖默认值）"""
    try:
        hub_path = os.path.join(TRACK, "backtest_hub.json")
        if os.path.exists(hub_path):
            with open(hub_path, "r", encoding="utf-8") as f:
                hub = json.load(f)
            cal = hub.get("confidence_calibration", {})
            if cal:
                table = {}
                for k, v in cal.items():
                    table[int(k)] = v
                return table
    except Exception as e:
        logger.warning(f"加载校准表失败: {e}")
    return CONFIDENCE_CALIBRATION


def _get_regime():
    """获取当前市场体制（复用 dynamic_factors）"""
    try:
        from dynamic_factors import get_market_mode
        return get_market_mode()  # 'OFFENSE' / 'BALANCED' / 'DEFENSE'
    except Exception:
        return "BALANCED"


# ============================================================
#  因子分位 → 调整幅度
# ============================================================
# factor_percentile: 0-100, 表示该股在全部候选中因子评分的百分位

FACTOR_ADJUSTMENT = {
    # percentile 区间 → confidence 调整值
    "top_10":    +2,   # Top 10%: 量化强力支撑
    "top_20":    +1,   # Top 20%: 量化正面
    "middle":     0,   # 20%-80%: 不调整
    "bottom_20": -1,   # Bottom 20%: 量化警告
    "bottom_10": -2,   # Bottom 10%: 量化强力反对
}


def _factor_bucket(percentile: float) -> str:
    """因子百分位 → 分桶"""
    if percentile >= 90:
        return "top_10"
    elif percentile >= 80:
        return "top_20"
    elif percentile <= 10:
        return "bottom_10"
    elif percentile <= 20:
        return "bottom_20"
    return "middle"


# ============================================================
#  市场体制 → 因子可信度权重
# ============================================================
REGIME_FACTOR_TRUST = {
    "OFFENSE":  0.7,   # 趋势市: 因子有效性最高
    "BALANCED": 1.0,   # 均衡市: 因子调整幅度=标准值
    "DEFENSE":  0.5,   # 防守市: 因子可信度降低(事件驱动为主)
}


# ============================================================
#  核心校准函数
# ============================================================
def calibrate(ai_confidence: int, factor_percentile: float,
              regime: str = None) -> dict:
    """
    校准 AI 置信度

    参数:
      ai_confidence:     AI 原始置信度 (1-10)
      factor_percentile: 因子评分百分位 (0-100)
      regime:            市场体制 ('OFFENSE'/'BALANCED'/'DEFENSE')

    返回:
      {
        'original': 5,
        'calibrated': 4,
        'adjustment': -1,
        'factor_bucket': 'bottom_20',
        'regime': 'BALANCED',
        'historical_winrate': 42.1,
        'reason': '因子Bottom 20%降级, 历史置信度5胜率仅42.1%'
      }
    """
    if regime is None:
        regime = _get_regime()

    cal_table = _load_calibration_table()

    # Step 1: 因子分桶 → 基础调整
    bucket = _factor_bucket(factor_percentile)
    base_adj = FACTOR_ADJUSTMENT.get(bucket, 0)

    # Step 2: 市场体制 → 调整幅度缩放
    trust = REGIME_FACTOR_TRUST.get(regime, 1.0)
    scaled_adj = round(base_adj * trust)

    # Step 3: 过度自信修正
    # 如果 AI 置信度 ≥ 5 但历史胜率 < 50%，额外 -1
    overconfidence_penalty = 0
    hist = cal_table.get(ai_confidence, {})
    hist_wr = hist.get("win_rate", 50)
    if ai_confidence >= 5 and hist_wr < 50:
        overconfidence_penalty = -1

    # Step 4: 最终校准
    total_adj = scaled_adj + overconfidence_penalty
    calibrated = max(1, min(10, ai_confidence + total_adj))

    # 生成原因描述
    reasons = []
    if scaled_adj != 0:
        reasons.append(f"因子{bucket}{'加持' if scaled_adj > 0 else '降级'}({scaled_adj:+d})")
    if overconfidence_penalty != 0:
        reasons.append(f"历史置信度{ai_confidence}胜率仅{hist_wr}%,过度自信修正({overconfidence_penalty:+d})")
    if not reasons:
        reasons.append("无调整")

    return {
        "original": ai_confidence,
        "calibrated": calibrated,
        "adjustment": total_adj,
        "factor_bucket": bucket,
        "factor_percentile": factor_percentile,
        "regime": regime,
        "regime_trust": trust,
        "historical_winrate": hist_wr,
        "reason": ", ".join(reasons),
    }


# ============================================================
#  格式化 → 注入 Brain prompt
# ============================================================
def format_calibration_context(candidates: list) -> str:
    """
    为 Brain prompt 生成校准上下文

    参数:
      candidates: [
        {"ts_code": "300265.SZ", "name": "通光线缆", "factor_score": 72, "factor_percentile": 85},
        ...
      ]

    返回: 可直接拼入 prompt 的文本块
    """
    cal_table = _load_calibration_table()
    regime = _get_regime()

    lines = [
        "【V25.1 量化校准系统 — 你必须使用以下数据修正你的置信度】",
        "",
        "▎历史置信度校准表（你过去的实际表现）:",
    ]

    # 校准表
    for conf in sorted(cal_table.keys()):
        data = cal_table[conf]
        wr = data["win_rate"]
        sample = data.get("sample", data.get("sample_count", 0))
        warning = ""
        if conf >= 5 and wr < 50:
            warning = " ⚠️过度自信!"
        elif wr >= 70:
            warning = " ✅高可信"
        lines.append(
            f"  置信度={conf}: 历史胜率{wr}% (样本{sample}){warning}"
        )

    lines.append(f"\n▎当前市场体制: {regime}")
    trust = REGIME_FACTOR_TRUST.get(regime, 1.0)
    if regime == "OFFENSE":
        lines.append("  → 趋势市，量化因子有效性高，因子评分可信度×0.7")
    elif regime == "DEFENSE":
        lines.append("  → 防守市，事件驱动为主，因子评分可信度×0.5")
    else:
        lines.append("  → 均衡市，因子评分标准权重")

    # 每只候选的因子评分
    if candidates:
        lines.append("\n▎候选股因子评分（基于29因子IC/IR回测验证）:")
        for c in candidates:
            name = c.get("name", "")
            ts = c.get("ts_code", "")
            fs = c.get("factor_score", 0)
            fp = c.get("factor_percentile", 50)
            bucket = _factor_bucket(fp)
            adj = round(FACTOR_ADJUSTMENT.get(bucket, 0) * trust)

            # 因子明细（如果有）
            detail = c.get("factor_detail", "")

            emoji = "🟢" if fp >= 80 else "🟡" if fp >= 40 else "🔴"
            adj_text = f"confidence{adj:+d}" if adj != 0 else "不调整"
            lines.append(
                f"  {emoji} {name}({ts[:6]}): 因子分={fs}/100 "
                f"百分位={fp}% ({bucket}) → {adj_text}"
            )
            if detail:
                lines.append(f"     └ {detail}")

    lines.append(
        "\n▎校准规则（必须执行）:"
        "\n  1. 你的 confidence 输出 = 原始判断 + 因子调整 + 过度自信修正"
        "\n  2. 若你想给 confidence=5，但历史胜率仅42.1% → 自动-1 → 输出4"
        "\n  3. 因子 Top 20% 且你的判断是 BUY → confidence +1（共振加持）"
        "\n  4. 因子 Bottom 20% 且你想 BUY → 降级为 WATCH（量化不支持）"
        "\n  5. 因子不能推翻你的 REJECT（安全优先）"
        "\n  6. 输出 JSON 时增加 'calibrated_confidence' 字段 = 校准后值"
    )

    return "\n".join(lines)


def compute_factor_percentiles(stock_list: list) -> list:
    """
    为一组候选股计算因子百分位

    参数:
      stock_list: [{"ts_code": "xxx", "name": "xxx", "factor_score": 72}, ...]

    返回: 同结构列表，附加 factor_percentile 字段
    """
    scores = [s.get("factor_score", 0) or 0 for s in stock_list]
    if not scores or max(scores) == min(scores):
        for s in stock_list:
            s["factor_percentile"] = 50
        return stock_list

    sorted_scores = sorted(scores)
    n = len(sorted_scores)
    for s in stock_list:
        fs = s.get("factor_score", 0) or 0
        rank = sum(1 for x in sorted_scores if x <= fs)
        s["factor_percentile"] = round(rank / n * 100, 1)

    return stock_list


# ============================================================
#  独立测试
# ============================================================
if __name__ == "__main__":
    print("=" * 60)
    print("🎯 YOGA V25.1 置信度校准引擎 — 自测")
    print("=" * 60)

    # 测试校准
    test_cases = [
        (5, 85, "BALANCED", "AI=5, 因子Top20%, 均衡 → 应升级"),
        (5, 15, "BALANCED", "AI=5, 因子Bottom20%, 均衡 → 应降级"),
        (3, 90, "OFFENSE",  "AI=3, 因子Top10%, 进攻 → 应大幅升级"),
        (7, 50, "DEFENSE",  "AI=7, 因子中等, 防守 → 不变"),
        (5, 50, "BALANCED", "AI=5, 因子中等, 均衡 → 过度自信修正"),
    ]

    for ai_conf, fp, regime, desc in test_cases:
        result = calibrate(ai_conf, fp, regime)
        print(f"\n  {desc}")
        print(f"    原始={result['original']} → 校准={result['calibrated']} "
              f"(调整{result['adjustment']:+d}) | {result['reason']}")

    # 测试 prompt 生成
    print("\n" + "=" * 60)
    candidates = [
        {"ts_code": "300265.SZ", "name": "通光线缆", "factor_score": 72, "factor_percentile": 85},
        {"ts_code": "603659.SH", "name": "璞泰来", "factor_score": 45, "factor_percentile": 40},
        {"ts_code": "000830.SZ", "name": "鲁西化工", "factor_score": 22, "factor_percentile": 12},
    ]
    ctx = format_calibration_context(candidates)
    print(ctx)
