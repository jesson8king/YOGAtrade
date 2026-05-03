#!/usr/bin/env python3
"""
composite_factors.py — YOGA V13.5 复合因子检测引擎

基于 30 个基础 Alpha 因子的极端值组合，识别 5 种高价值复合模式。
每种模式会生成：
  1. 自然语言标注（注入 Brain prompt）
  2. bear_score 修正建议
"""

import json
import pandas as pd
import numpy as np
from typing import Dict, List, Tuple, Optional


# ══════════════════════════════════════════
# 5 大复合因子定义
# ══════════════════════════════════════════


# ═══════════════════════════════════════════════
# V14.1b 筹码数据获取
# ═══════════════════════════════════════════════

def fetch_chip_indicators(ts_code: str, trade_date: str = None) -> Optional[Dict]:
    """
    从 Tushare cyq_perf 获取筹码分布指标
    
    返回:
        {
            'winner_rate': float,     # 获利比例 (%)
            'cost_5pct': float,       # 5%筹码成本线
            'cost_50pct': float,      # 中位成本线
            'cost_95pct': float,      # 95%筹码成本线
            'weight_avg': float,      # 加权平均成本
            'chip_concentration': float,  # 筹码集中度 (95%-5%)/50%
            'close': float,           # 当前收盘价
        }
    """
    try:
        import tushare as ts
        import datetime
        
        cfg = json.load(open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/config.json'))
        ts.set_token(cfg['tushare_token'])
        pro = ts.pro_api()
        
        if not trade_date:
            trade_date = datetime.datetime.now().strftime('%Y%m%d')
        
        # 获取最近5个交易日的筹码数据
        start = (datetime.datetime.strptime(trade_date, '%Y%m%d') - datetime.timedelta(days=10)).strftime('%Y%m%d')
        df = pro.cyq_perf(ts_code=ts_code, start_date=start, end_date=trade_date)
        
        if df is None or df.empty:
            return None
        
        row = df.iloc[0]  # 最新一天
        cost_5  = float(row.get('cost_5pct', 0) or 0)
        cost_50 = float(row.get('cost_50pct', 0) or 0)
        cost_95 = float(row.get('cost_95pct', 0) or 0)
        
        # 筹码集中度: (95线-5线)/50线, 越小越集中
        concentration = (cost_95 - cost_5) / cost_50 if cost_50 > 0 else 999
        
        # 获取当日收盘价
        close = 0
        try:
            daily = pro.daily(ts_code=ts_code, trade_date=trade_date)
            if daily is not None and not daily.empty:
                close = float(daily.iloc[0]['close'])
        except:
            pass
        
        return {
            'winner_rate': float(row.get('winner_rate', 0) or 0),
            'cost_5pct': cost_5,
            'cost_50pct': cost_50,
            'cost_95pct': cost_95,
            'weight_avg': float(row.get('weight_avg', 0) or 0),
            'chip_concentration': round(concentration, 4),
            'close': close,
        }
    except Exception:
        return None


COMPOSITE_FACTORS = [
    {
        "id": "oversold_bounce",
        "name": "超卖反弹",
        "icon": "🔄",
        "desc": "统计量显示该股处于极端超卖区间，且资金呈现底部吸筹特征",
        "conditions": {
            # 任一 resi 触及 P5
            "any_low": [("resi_5", 0.05), ("resi_20", 0.05), ("resi_60", 0.05)],
            # cord 触及 P95（涨量跌缩 = 吸筹）
            "any_high": [("cord_5", 0.95), ("cord_20", 0.95)],
        },
        "require": ["any_low", "any_high"],  # 两组都必须满足
        "bear_adj": -2,  # bear_score 减 2
        "confidence": "高 — 新和成案例实证(REJECT→+10%)",
        "signal": "BULLISH_REVERSAL",
    },
    {
        "id": "capitulation_bottom",
        "name": "恐慌底部",
        "icon": "💀",
        "desc": "波动率飙升+连续大跌+超卖，可能是恐慌性抛售的尾声",
        "conditions": {
            "any_low": [("resi_20", 0.05), ("resi_60", 0.05), ("cntp_20", 0.05)],
            "any_high": [("std_20", 0.95), ("std_5", 0.95)],
        },
        "require": ["any_low", "any_high"],
        "bear_adj": -1,
        "confidence": "中 — 理论模型待积累实战数据",
        "signal": "BULLISH_REVERSAL",
    },
    {
        "id": "trend_acceleration",
        "name": "趋势加速",
        "icon": "🚀",
        "desc": "短期趋势斜率极高+R²极强+涨天占比极高，强趋势可能过热",
        "conditions": {
            "all_high": [("beta_5", 0.95), ("rsqr_5", 0.90), ("cntp_5", 0.90)],
        },
        "require": ["all_high"],
        "bear_adj": 0,  # 不修正 bear，但提示过热
        "confidence": "中 — 需注意追高风险",
        "signal": "OVERBOUGHT_WARNING",
    },
    {
        "id": "volume_price_divergence",
        "name": "量价顶背离",
        "icon": "⚠️",
        "desc": "价格上行但量价相关性恶化，主力可能在出货",
        "conditions": {
            "any_high": [("beta_20", 0.90)],
            "any_low": [("corr_20", 0.10), ("cord_20", 0.10)],
        },
        "require": ["any_high", "any_low"],
        "bear_adj": +1,  # 加 1 分空头分
        "confidence": "中 — 经典量价背离信号",
        "signal": "BEARISH_DIVERGENCE",
    },
    {
        "id": "consolidation_squeeze",
        "name": "缩量蓄力",
        "icon": "🔋",
        "desc": "波动率极低+量能萎缩+价格居中，即将选择方向突破",
        "conditions": {
            "all_low": [("std_5", 0.10), ("wvma_5", 0.10)],
            "rsv_mid": [("rsv_20", 0.30, 0.70)],  # RSV 在 30%-70% 之间
        },
        "require": ["all_low", "rsv_mid"],
        "bear_adj": -1,  # 缩量盘整偏多
        "confidence": "中 — 变盘信号，方向待确认",
        "signal": "NEUTRAL_BREAKOUT",
    },

    {
        "id": "chip_breakout",
        "name": "筹码密集突破",
        "icon": "💥",
        "desc": "筹码高度集中+股价突破筹码上沿，总纳性放量突破信号",
        "conditions": {},
        "require": [],
        "bear_adj": -2,
        "confidence": "高 — 筹码密集区突破是经典主力进场信号",
        "signal": "CHIP_BREAKOUT",
        "chip_rule": "breakout",
    },
    {
        "id": "chip_digest",
        "name": "套牢盘消化",
        "icon": "🌿",
        "desc": "获利比率极低+筹码集中，套牢盘已充分换手，拜低清洗",
        "conditions": {},
        "require": [],
        "bear_adj": -2,
        "confidence": "高 — 套牢盘消化完毕是底部构建完成的关键信号",
        "signal": "CHIP_DIGEST",
        "chip_rule": "digest",
    },
]


def detect_composite_factors(
    factor_values: Dict[str, float],
    factor_history: pd.DataFrame,
    ts_code: str = None,
) -> List[Dict]:
    """
    检测复合因子

    Args:
        factor_values: 当前因子值 {name: value}
        factor_history: 历史因子 DataFrame（用于计算分位数）

    Returns:
        触发的复合因子列表 [{id, name, icon, desc, bear_adj, signal, details}]
    """
    if factor_history is None or factor_history.empty:
        return []

    triggered = []

    for cf in COMPOSITE_FACTORS:
        conditions = cf["conditions"]
        require = cf["require"]
        all_met = True

        details = []

        # V14.1b: 筹码因子特殊处理
        chip_rule = cf.get("chip_rule")
        if chip_rule:
            if ts_code is None:
                continue  # 没有 ts_code 无法获取筹码数据
            chip = fetch_chip_indicators(ts_code)
            if chip is None:
                continue
            
            if chip_rule == "breakout":
                # 筹码密集突破: 集中度<0.15 且 收盘价>95%成本线
                conc = chip['chip_concentration']
                close = chip['close']
                c95 = chip['cost_95pct']
                if conc < 0.15 and close > c95 and close > 0 and c95 > 0:
                    pct_above = (close - c95) / c95 * 100
                    details.append(f"筹码集中度={conc:.3f}")
                    details.append(f"突破{c95:.1f}元(+{pct_above:.1f}%)")
                    details.append(f"获利{chip['winner_rate']:.1f}%")
                else:
                    all_met = False
                    
            elif chip_rule == "digest":
                # 套牢盘消化: 获利比例<20% 且 筹码集中度<0.25
                wr = chip['winner_rate']
                conc = chip['chip_concentration']
                if wr < 20 and conc < 0.25:
                    details.append(f"获利仅{wr:.1f}%")
                    details.append(f"筹码集中度={conc:.3f}")
                    details.append(f"加权成本{chip['weight_avg']:.1f}")
                else:
                    all_met = False
            
            if all_met:
                triggered.append({
                    "id": cf["id"],
                    "name": cf["name"],
                    "icon": cf["icon"],
                    "desc": cf["desc"],
                    "bear_adj": cf["bear_adj"],
                    "signal": cf["signal"],
                    "confidence": cf["confidence"],
                    "details": " + ".join(details),
                })
            continue  # 筹码因子处理完毕, 跳过下面的标准条件检查

        for req_key in require:
            if req_key not in conditions:
                all_met = False
                break

            rules = conditions[req_key]

            if req_key == "any_low":
                # 任一因子 ≤ 对应分位数
                met = False
                for fname, threshold in rules:
                    val = factor_values.get(fname)
                    if val is None or np.isnan(val):
                        continue
                    col = factor_history[fname].dropna() if fname in factor_history.columns else pd.Series()
                    if len(col) < 20:
                        continue
                    pct = float(col.quantile(threshold))
                    if val <= pct:
                        met = True
                        details.append(f"{fname}={val:.3f}≤P{int(threshold*100)}")
                if not met:
                    all_met = False
                    break

            elif req_key == "any_high":
                met = False
                for fname, threshold in rules:
                    val = factor_values.get(fname)
                    if val is None or np.isnan(val):
                        continue
                    col = factor_history[fname].dropna() if fname in factor_history.columns else pd.Series()
                    if len(col) < 20:
                        continue
                    pct = float(col.quantile(threshold))
                    if val >= pct:
                        met = True
                        details.append(f"{fname}={val:.3f}≥P{int(threshold*100)}")
                if not met:
                    all_met = False
                    break

            elif req_key == "all_high":
                for fname, threshold in rules:
                    val = factor_values.get(fname)
                    if val is None or np.isnan(val):
                        all_met = False
                        break
                    col = factor_history[fname].dropna() if fname in factor_history.columns else pd.Series()
                    if len(col) < 20:
                        all_met = False
                        break
                    pct = float(col.quantile(threshold))
                    if val < pct:
                        all_met = False
                        break
                    details.append(f"{fname}={val:.3f}≥P{int(threshold*100)}")

            elif req_key == "all_low":
                for fname, threshold in rules:
                    val = factor_values.get(fname)
                    if val is None or np.isnan(val):
                        all_met = False
                        break
                    col = factor_history[fname].dropna() if fname in factor_history.columns else pd.Series()
                    if len(col) < 20:
                        all_met = False
                        break
                    pct = float(col.quantile(threshold))
                    if val > pct:
                        all_met = False
                        break
                    details.append(f"{fname}={val:.3f}≤P{int(threshold*100)}")

            elif req_key == "rsv_mid":
                for fname, lo, hi in rules:
                    val = factor_values.get(fname)
                    if val is None or np.isnan(val):
                        all_met = False
                        break
                    if not (lo <= val <= hi):
                        all_met = False
                        break
                    details.append(f"{fname}={val:.3f}在[{lo}-{hi}]")

        if all_met:
            triggered.append({
                "id": cf["id"],
                "name": cf["name"],
                "icon": cf["icon"],
                "desc": cf["desc"],
                "bear_adj": cf["bear_adj"],
                "signal": cf["signal"],
                "confidence": cf["confidence"],
                "details": " + ".join(details),
            })

    return triggered


def format_composite_annotation(triggered: List[Dict]) -> str:
    """将触发的复合因子格式化为标注文本"""
    if not triggered:
        return ""

    lines = [f"⚡ 复合因子信号({len(triggered)}项):"]
    for t in triggered:
        lines.append(
            f"{t['icon']} [{t['name']}] {t['desc']} "
            f"(bear修正:{t['bear_adj']:+d}) [{t['details']}]"
        )
    return "\n".join(lines)


def get_composite_bear_adjustment(triggered: List[Dict]) -> int:
    """计算复合因子对 bear_score 的总修正量"""
    if not triggered:
        return 0
    # 取最大修正（绝对值最大的那个）
    adjs = [t["bear_adj"] for t in triggered]
    # 负值（减分）取最小，正值（加分）取最大
    neg = min(adjs) if any(a < 0 for a in adjs) else 0
    pos = max(adjs) if any(a > 0 for a in adjs) else 0
    return neg + pos


if __name__ == "__main__":
    print(f"已定义 {len(COMPOSITE_FACTORS)} 个复合因子:")
    for cf in COMPOSITE_FACTORS:
        print(f"  {cf['icon']} {cf['name']} ({cf['id']}): bear_adj={cf['bear_adj']:+d} | {cf['confidence']}")
