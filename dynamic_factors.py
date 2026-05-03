#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 dynamic_factors.py — YOGA V11 动态因子引擎
============================================================
核心设计：
  基于 jaeger_regime.py 的市场体制评分(0-100)，将大盘状态
  简化为三档：OFFENSE(进攻) / BALANCED(均衡) / DEFENSE(防守)，
  为三大策略(TrendRider/DragonReturn/Hunter)输出对应的参数集。

  大盘好 → OFFENSE  → 放宽条件，多出票，抓趋势行情
  大盘中 → BALANCED → 标准条件，选精品
  大盘差 → DEFENSE  → 收紧条件，宁空仓不亏钱

使用方式：
  from dynamic_factors import get_dynamic_params, get_market_mode
  mode   = get_market_mode()           # 'OFFENSE' / 'BALANCED' / 'DEFENSE'
  params = get_dynamic_params('trend_rider')  # 返回当前档位的参数dict

命令行：
  python3 dynamic_factors.py --show               # 显示当前档位和参数
  python3 dynamic_factors.py --force-regime OFFENSE # 模拟指定档位
============================================================
"""

import os
import sys
import json
import datetime

# ── 路径 ──────────────────────────────────────────────────
try:
    from jaeger_core import BASE_PATH, TRACK_PATH, log, safe_json_load
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                return json.load(fh)
        except Exception:
            return d

MODULE = 'DynamicFactors'

# ============================================================
# Regime → 三档映射
# ============================================================
# Regime 五档阈值（与 jaeger_regime.py 一致）:
#   BULL_STRONG ≥80, BULL_WEAK ≥60, OSCILLATION 26-59
#   BEAR_WEAK ≥25, BEAR_STRONG <25

REGIME_FILE = os.path.join(BASE_PATH, 'regime_today.json')

def _load_regime() -> dict:
    """读取当日 regime 评分"""
    data = safe_json_load(REGIME_FILE, {})
    if not data:
        # 兜底：从 tuned_params.json 读取 regime 字段
        tuned = safe_json_load(os.path.join(TRACK_PATH, 'tuned_params.json'), {})
        regime_type = tuned.get('regime', 'OSCILLATION')
        # 反推近似分数
        score_map = {
            'BULL_STRONG': 85, 'BULL_WEAK': 65,
            'OSCILLATION': 45,
            'BEAR_WEAK': 30, 'BEAR_STRONG': 15,
        }
        return {
            'regime_score': score_map.get(regime_type, 45),
            'regime_type': regime_type,
        }
    return data



def _is_trading_hours() -> bool:
    """判断当前是否在盘中时段 (09:25 ~ 15:30)"""
    now = datetime.datetime.now()
    t = now.hour * 100 + now.minute
    return 925 <= t <= 1530


def _score_to_mode(score: float, regime_type: str = '') -> str:
    """将分数映射为三档模式"""
    if regime_type in ('BULL_STRONG', 'BULL_WEAK') or score >= 60:
        return 'OFFENSE'
    elif regime_type in ('BEAR_WEAK', 'BEAR_STRONG') or score < 26:
        return 'DEFENSE'
    else:
        return 'BALANCED'


def get_market_mode(force_mode: str = None) -> str:
    """
    返回三档市场模式: OFFENSE / BALANCED / DEFENSE

    盘中 (09:25-15:30): 使用 live_score（静态+实时加权分）
    盘后: 使用 regime_score（纯静态分）

    force_mode: 强制指定模式（用于测试）
    """
    if force_mode and force_mode.upper() in ('OFFENSE', 'BALANCED', 'DEFENSE'):
        return force_mode.upper()

    regime = _load_regime()

    # --- 盘中实时模式 ---
    intraday = regime.get('intraday_live', {})
    if _is_trading_hours() and intraday.get('live_score') is not None:
        live_score = intraday['live_score']
        live_regime = intraday.get('live_regime', '')
        mode = _score_to_mode(live_score, live_regime)
        return mode

    # --- 盘后静态模式 ---
    regime_type = regime.get('regime_type', 'OSCILLATION')
    score = regime.get('regime_score', 45)
    return _score_to_mode(score, regime_type)



# ============================================================
# 三档参数矩阵
# ============================================================

FACTOR_MATRIX = {
    # ──────────────────────────────────────────────────────
    # S1 趋势骑手
    # ──────────────────────────────────────────────────────
    'trend_rider': {
        'OFFENSE': {
            'MIN_CIRC_MV':      20,      # 牛市允许小盘
            'MIN_AVG_AMOUNT':   2000,    # 万
            'MAX_PCT_TODAY':    7.0,
            'MIN_PCT_TODAY':    -3.0,
            'MA20_SLOPE_MIN':   1.0,     # 斜率要求放宽
            'MA20_SLOPE_MAX':   20.0,
            'PULLBACK_MAX':     7.0,     # 回踩距离放宽
            'PULLBACK_BEST':    3.0,
            'VOL_RATIO_MIN':    0.5,
            'VOL_RATIO_MAX':    3.0,
            'MIN_TREND_SCORE':  30,      # 总分门槛放宽
        },
        'BALANCED': {
            'MIN_CIRC_MV':      30,
            'MIN_AVG_AMOUNT':   3000,
            'MAX_PCT_TODAY':    5.0,
            'MIN_PCT_TODAY':    -3.0,
            'MA20_SLOPE_MIN':   2.0,
            'MA20_SLOPE_MAX':   15.0,
            'PULLBACK_MAX':     5.0,
            'PULLBACK_BEST':    2.0,
            'VOL_RATIO_MIN':    0.6,
            'VOL_RATIO_MAX':    2.5,
            'MIN_TREND_SCORE':  40,
        },
        'DEFENSE': {
            'MIN_CIRC_MV':      50,      # 熊市只做大盘
            'MIN_AVG_AMOUNT':   5000,
            'MAX_PCT_TODAY':    4.0,
            'MIN_PCT_TODAY':    -2.0,
            'MA20_SLOPE_MIN':   3.0,     # 要更强趋势
            'MA20_SLOPE_MAX':   12.0,
            'PULLBACK_MAX':     3.0,     # 要贴均线
            'PULLBACK_BEST':    1.0,
            'VOL_RATIO_MIN':    0.7,
            'VOL_RATIO_MAX':    2.0,
            'MIN_TREND_SCORE':  50,      # 高门槛
        },
    },

    # ──────────────────────────────────────────────────────
    # S2 龙回头
    # ──────────────────────────────────────────────────────
    'dragon_return': {
        'OFFENSE': {
            'DRAGON_RISE_MIN':   10,     # 牛市小龙也算龙
            'DRAGON_LIMIT_MIN':  1,
            'PULLBACK_MIN':      3,      # 浅回调也看
            'PULLBACK_MAX':      30,
            'ADJUST_DAYS_MIN':   3,      # 回调周期短
            'ADJUST_DAYS_MAX':   25,
            'VOL_SHRINK':        0.70,
            'RESTART_VOL_RATIO': 1.1,    # ★ 放量要求降低=预判型
            'RESTART_RISE_MIN':  0.5,    # ★ 微涨也算重启
            'MIN_AVG_AMOUNT':    3000,
            'MIN_CIRC_MV':       30,
        },
        'BALANCED': {
            'DRAGON_RISE_MIN':   15,
            'DRAGON_LIMIT_MIN':  1,
            'PULLBACK_MIN':      5,
            'PULLBACK_MAX':      25,
            'ADJUST_DAYS_MIN':   5,
            'ADJUST_DAYS_MAX':   20,
            'VOL_SHRINK':        0.85,   # ★ 放宽: 回测发现0.60在震荡市几乎无票通过
            'RESTART_VOL_RATIO': 1.1,    # ★ 放宽: 配合首阴逻辑，1.1足够判断重启
            'RESTART_RISE_MIN':  0.8,    # ★ 放宽: 0.8%涨幅即视为重启信号
            'MIN_AVG_AMOUNT':    5000,
            'MIN_CIRC_MV':       50,
        },
        'DEFENSE': {
            'DRAGON_RISE_MIN':   25,     # 熊市大龙才看
            'DRAGON_LIMIT_MIN':  2,      # 至少2个涨停
            'PULLBACK_MIN':      8,      # 要充分回调
            'PULLBACK_MAX':      20,
            'ADJUST_DAYS_MIN':   7,
            'ADJUST_DAYS_MAX':   15,
            'VOL_SHRINK':        0.50,   # 更充分缩量
            'RESTART_VOL_RATIO': 1.5,
            'RESTART_RISE_MIN':  2.0,
            'MIN_AVG_AMOUNT':    8000,
            'MIN_CIRC_MV':       80,     # 只做大盘
        },
    },

    # ──────────────────────────────────────────────────────
    # S6 尾盘狙击
    # ──────────────────────────────────────────────────────
    'hunter': {
        'OFFENSE': {
            'MIN_PCT':           0.5,
            'MAX_PCT':           8.0,
            'MIN_AMOUNT':        4000,   # 万
            'FUND_NET_PCT':      1.5,
            'MIN_ENV_SCORE':     20,     # 环境分门槛低
            'MIN_STRUCT_SCORE':  40,
            'MAX_CANDIDATES':    8,
        },
        'BALANCED': {
            'MIN_PCT':           1.0,
            'MAX_PCT':           7.0,
            'MIN_AMOUNT':        6000,
            'FUND_NET_PCT':      2.5,
            'MIN_ENV_SCORE':     35,
            'MIN_STRUCT_SCORE':  50,
            'MAX_CANDIDATES':    5,
        },
        'DEFENSE': {
            'MIN_PCT':           2.0,
            'MAX_PCT':           5.0,
            'MIN_AMOUNT':        8000,
            'FUND_NET_PCT':      4.0,    # 熊市资金流入要求高
            'MIN_ENV_SCORE':     50,     # ★ 环境分高门槛
            'MIN_STRUCT_SCORE':  65,
            'MAX_CANDIDATES':    3,
        },
    },
}


# ============================================================
# 公共接口
# ============================================================

def get_dynamic_params(strategy: str, force_mode: str = None) -> dict:
    """
    获取指定策略在当前市场模式下的动态参数

    Args:
        strategy: 'trend_rider' / 'dragon_return' / 'hunter'
        force_mode: 强制指定模式（用于测试）

    Returns:
        dict: 参数字典
    """
    mode = get_market_mode(force_mode)
    matrix = FACTOR_MATRIX.get(strategy, {})
    params = matrix.get(mode, matrix.get('BALANCED', {}))

    log(f"📊 [{strategy}] 市场模式={mode} → 加载 {len(params)} 个动态参数", module=MODULE)
    return params


def get_all_params(force_mode: str = None) -> dict:
    """获取所有策略在当前模式下的参数"""
    mode = get_market_mode(force_mode)
    result = {'market_mode': mode}
    for strategy in FACTOR_MATRIX:
        result[strategy] = FACTOR_MATRIX[strategy].get(mode, {})
    return result


def get_regime_summary() -> dict:
    """获取当前 regime 摘要"""
    regime = _load_regime()
    mode = get_market_mode()
    mode_emoji = {'OFFENSE': '🟢进攻', 'BALANCED': '🟡均衡', 'DEFENSE': '🔴防守'}
    return {
        'regime_score': regime.get('regime_score', '?'),
        'regime_type': regime.get('regime_type', '?'),
        'market_mode': mode,
        'mode_label': mode_emoji.get(mode, mode),
    }


# ============================================================
# 命令行入口
# ============================================================

def _show():
    """显示当前档位和所有参数"""
    summary = get_regime_summary()
    print(f"\n{'='*60}")
    print(f"  📊 YOGA V11 动态因子引擎")
    print(f"{'='*60}")
    print(f"  Regime 评分: {summary['regime_score']}")
    print(f"  Regime 类型: {summary['regime_type']}")
    print(f"  市场模式:    {summary['mode_label']}")
    print(f"{'='*60}")

    all_params = get_all_params()
    for strategy, params in all_params.items():
        if strategy == 'market_mode':
            continue
        print(f"\n  📋 {strategy.upper()}")
        print(f"  {'─'*40}")
        for k, v in params.items():
            print(f"    {k:25s} = {v}")

    print(f"\n{'='*60}\n")


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='YOGA V11 动态因子引擎')
    parser.add_argument('--show', action='store_true', help='显示当前参数')
    parser.add_argument('--force-regime', type=str, help='强制指定模式: OFFENSE/BALANCED/DEFENSE')
    parser.add_argument('--json', action='store_true', help='JSON输出')
    args = parser.parse_args()

    if args.force_regime:
        os.environ['YOGA_FORCE_REGIME'] = args.force_regime

    if args.json:
        result = get_all_params(args.force_regime)
        result['summary'] = get_regime_summary()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.show or not any([args.json]):
        if args.force_regime:
            print(f"\n  ⚠️  强制模式: {args.force_regime}")
            all_params = get_all_params(args.force_regime)
            summary = get_regime_summary()
            summary['market_mode'] = args.force_regime
            mode_emoji = {'OFFENSE': '🟢进攻', 'BALANCED': '🟡均衡', 'DEFENSE': '🔴防守'}
            summary['mode_label'] = mode_emoji.get(args.force_regime, args.force_regime)

            print(f"\n{'='*60}")
            print(f"  📊 YOGA V11 动态因子引擎 (强制: {args.force_regime})")
            print(f"{'='*60}")
            for strategy, params in all_params.items():
                if strategy == 'market_mode':
                    continue
                print(f"\n  📋 {strategy.upper()}")
                print(f"  {'─'*40}")
                for k, v in params.items():
                    print(f"    {k:25s} = {v}")
            print(f"\n{'='*60}\n")
        else:
            _show()
