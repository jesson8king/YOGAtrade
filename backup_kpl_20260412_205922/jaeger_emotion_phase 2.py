#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🌡️ Jaeger Emotion Phase — 情绪周期判断器 V1.0
============================================================
基于龙头战法量化回测结论（2025Q4-2026Q1，4097个样本）：

  情绪阶段     持有5天收益   胜率    系统动作
  ─────────────────────────────────────────
  冰点/退潮    N/A（无样本） N/A     禁止推荐连板股
  混沌期       -1.96%       38%     禁止推荐连板股（样本358个）
  启动期       +0.71%       46%     正常推荐（样本103个）
  发酵/高潮    -2.82%       34%     谨慎，持仓不超3天

判断指标：
  - limit_up_count: 当日涨停股数量
  - streak_count:   当日连板股数量（≥2板）
  - max_streak:     当日市场最高连板数
  - broken_count:   当日炸板数（情绪分歧信号）

输出：
  track/emotion_phase_YYYYMMDD.json
  同时扩展写入 track/market_regime.json 的 emotion_phase 字段

调用时序：
  盘后数据就绪后（17:10 data任务之后）运行
  在 stock_pipeline.py 评分前读取，用于 S2 龙回头候选过滤
============================================================
"""

import os
import sys
import json
import logging
import datetime

import pandas as pd
import numpy as np

# ── 基础设施层 ─────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        get_config, safe_json_save, safe_json_load, get_today_str
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    os.makedirs(TRACK_PATH, exist_ok=True)
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][EmotionPhase] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def get_config(k, d=None): return d
    def safe_json_save(f, d, **kw):
        import json as _j
        os.makedirs(os.path.dirname(os.path.abspath(f)), exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh:
            _j.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                return json.load(fh)
        except Exception:
            return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')

# ── DataHub ────────────────────────────────────────────────
try:
    from jaeger_data_hub import DataHub
    _hub = DataHub()
    HUB_OK = True
except ImportError:
    HUB_OK = False
    _hub = None

MODULE = 'EmotionPhase'

# ============================================================
# 阈值定义（来自回测标定）
# ============================================================
# 情绪分类标准（可随3年回测完成后调整）
THRESHOLDS = {
    # 启动期必须满足：最高连板 >= 4 AND 连板股数 >= 5
    'start_max_streak_min':  4,
    'start_streak_count_min': 5,
    # 发酵/高潮：最高连板 > 4 AND 连板股数 >= 10
    'hot_max_streak_min':    5,
    'hot_streak_count_min':  10,
    # 涨停总数下限：低于此值判定为冰点/退潮
    'cold_limit_up_max':     30,
}

# S2 策略在不同情绪阶段的建议
PHASE_POLICY = {
    '冰点退潮': {
        'allow_dragon':      False,   # 禁止推荐连板股
        'allow_first_yin':   False,   # 禁止首阴预警（退潮中首阴也没用）
        'position_scale':    0.0,     # 仓位缩放系数
        'note': '市场极度低迷，涨停股稀少，禁止追龙头',
    },
    '混沌期': {
        'allow_dragon':      False,   # 回测：胜率38%，期望值-1.96%，禁止
        'allow_first_yin':   True,    # 首阴仍可标记（但仓位缩减）
        'position_scale':    0.5,
        'note': '情绪混乱，连板股买入负期望，減半仓位观望',
    },
    '启动期': {
        'allow_dragon':      True,    # 回测：胜率46%，期望值+0.71%，放行
        'allow_first_yin':   True,
        'position_scale':    1.0,
        'note': '情绪启动，唯一正收益窗口，正常仓位操作',
    },
    '发酵高潮': {
        'allow_dragon':      True,    # 允许但需控制持有时间
        'allow_first_yin':   True,
        'position_scale':    0.8,     # 略减：高潮期持仓>3天亏-2.82%
        'note': '情绪亢奋，允许但持仓不超3天，谨防高位接盘',
    },
}


# ============================================================
# 核心计算函数
# ============================================================
def _calc_limit_up_threshold(ts_code: str) -> float:
    """涨停幅度判断"""
    if ts_code.startswith('688') or ts_code.startswith('300'):
        return 19.5
    return 9.5


def _count_streaks(daily_df: pd.DataFrame, limit_df: pd.DataFrame = None,
                   lookback_days: int = 5) -> dict:
    """
    计算近N天的情绪指标：
    - 当日涨停数
    - 连板股数（≥2板）
    - 最高连板数
    - 5日均涨停数（趋势方向）
    """
    if daily_df is None or daily_df.empty:
        return {}

    dates = sorted(daily_df['trade_date'].unique())
    if not dates:
        return {}

    today = dates[-1]
    recent_dates = dates[-lookback_days:] if len(dates) >= lookback_days else dates

    # 计算每日涨停
    daily_stats = {}
    for d in recent_dates:
        day = daily_df[daily_df['trade_date'] == d].copy()
        if day.empty:
            continue

        # 涨停判断
        def is_lu(row):
            return row['pct_chg'] >= _calc_limit_up_threshold(str(row['ts_code']))

        day['is_lu'] = day.apply(is_lu, axis=1)
        lu_count = int(day['is_lu'].sum())

        # 炸板（开盘涨停但收盘未涨停）：需要开盘价数据
        broken = 0
        if 'open' in day.columns and 'high' in day.columns:
            # 高点曾达涨停但收盘未涨停
            day['high_lu'] = day.apply(
                lambda r: r['high'] >= r['pre_close'] * (1 + _calc_limit_up_threshold(str(r['ts_code'])) / 100 - 0.001)
                if 'pre_close' in r.index and r['pre_close'] > 0 else False, axis=1
            )
            broken = int((day['high_lu'] & ~day['is_lu']).sum())

        daily_stats[d] = {
            'limit_up_count': lu_count,
            'broken_count': broken,
        }

    # 连板数计算（今日）：需要最近N天的涨停记录
    # 简化版：用recent_dates里每天都涨停的股票算连板
    streak_stats = _calc_streak_today(daily_df, today)

    today_stats = daily_stats.get(today, {'limit_up_count': 0, 'broken_count': 0})
    lu_5d_avg = np.mean([v['limit_up_count'] for v in daily_stats.values()]) if daily_stats else 0

    return {
        'trade_date': today,
        'limit_up_count': today_stats['limit_up_count'],
        'broken_count': today_stats['broken_count'],
        'lu_5d_avg': round(float(lu_5d_avg), 1),
        'streak_count': streak_stats.get('streak_count', 0),
        'max_streak': streak_stats.get('max_streak', 0),
        'daily_detail': daily_stats,
    }


def _calc_streak_today(daily_df: pd.DataFrame, today: str) -> dict:
    """
    计算今日市场的连板情况
    策略：对每只票，往前追溯连续涨停天数
    """
    dates = sorted(daily_df['trade_date'].unique())
    date_idx = {d: i for i, d in enumerate(dates)}

    today_idx = date_idx.get(today)
    if today_idx is None:
        return {'streak_count': 0, 'max_streak': 0}

    # 今日涨停的票
    today_df = daily_df[daily_df['trade_date'] == today].copy()
    today_lu = set(
        today_df[today_df.apply(
            lambda r: r['pct_chg'] >= _calc_limit_up_threshold(str(r['ts_code'])),
            axis=1
        )]['ts_code'].tolist()
    )

    # 对今日涨停的每只票，往前数连续涨停天数
    streak_map = {}
    all_lu_by_date = {}
    for d in dates:
        day = daily_df[daily_df['trade_date'] == d]
        all_lu_by_date[d] = set(
            day[day.apply(
                lambda r: r['pct_chg'] >= _calc_limit_up_threshold(str(r['ts_code'])),
                axis=1
            )]['ts_code'].tolist()
        )

    for code in today_lu:
        streak = 1
        idx = today_idx - 1
        while idx >= 0:
            prev_date = dates[idx]
            if code in all_lu_by_date.get(prev_date, set()):
                streak += 1
                idx -= 1
            else:
                break
        streak_map[code] = streak

    streak_count_2plus = sum(1 for s in streak_map.values() if s >= 2)
    max_streak = max(streak_map.values()) if streak_map else 0

    return {
        'streak_count': streak_count_2plus,
        'max_streak': max_streak,
        'streak_distribution': {
            f'{i}板+': sum(1 for s in streak_map.values() if s >= i)
            for i in [2, 3, 4, 5, 6, 7]
        }
    }


def classify_emotion_phase(stats: dict) -> tuple[str, dict]:
    """
    根据统计指标分类情绪阶段

    Returns:
        (phase_name, policy_dict)
    """
    lu_count    = stats.get('limit_up_count', 0)
    max_streak  = stats.get('max_streak', 0)
    streak_cnt  = stats.get('streak_count', 0)
    lu_5d_avg   = stats.get('lu_5d_avg', 0)

    t = THRESHOLDS

    # 优先判断冰点（涨停股太少）
    if lu_count < t['cold_limit_up_max']:
        phase = '冰点退潮'

    # 发酵/高潮：高连板 + 多连板股
    elif (max_streak >= t['hot_max_streak_min'] and
          streak_cnt >= t['hot_streak_count_min']):
        phase = '发酵高潮'

    # 启动期：连板≥4 且有一定连板股数
    elif (max_streak >= t['start_max_streak_min'] and
          streak_cnt >= t['start_streak_count_min']):
        phase = '启动期'

    # 其余情况：混沌期
    else:
        phase = '混沌期'

    policy = PHASE_POLICY[phase].copy()
    return phase, policy


# ============================================================
# 主扫描函数
# ============================================================
def run(today_str: str = None) -> dict:
    """
    计算当日情绪阶段，输出结构化结果

    Returns:
        {
          'trade_date': '20260327',
          'emotion_phase': '启动期',
          'allow_dragon': True,
          'allow_first_yin': True,
          'position_scale': 1.0,
          'stats': {...},
          'policy': {...},
        }
    """
    today = today_str or get_today_str()
    log(f"🌡️ 情绪周期计算 | {today}", module=MODULE)

    # 1. 获取数据
    if HUB_OK and _hub is not None:
        daily = _hub.get_daily()
        log(f"  DataHub日线: {len(daily) if daily is not None else 0}只", module=MODULE)
    else:
        log("  ⚠️ DataHub不可用，尝试Tushare直接拉取", module=MODULE)
        daily = _fallback_fetch_daily(today)

    if daily is None or daily.empty:
        log("  ❌ 无日线数据，返回默认混沌期", module=MODULE)
        return _default_result(today, '混沌期', '数据不足')

    # 2. 计算情绪指标（用近10天数据）
    stats = _count_streaks(daily, lookback_days=10)
    if not stats:
        return _default_result(today, '混沌期', '计算失败')

    # 3. 情绪分类
    phase, policy = classify_emotion_phase(stats)

    # 4. 构建结果
    result = {
        'trade_date':      today,
        'generated_at':    datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'emotion_phase':   phase,
        'allow_dragon':    policy['allow_dragon'],
        'allow_first_yin': policy['allow_first_yin'],
        'position_scale':  policy['position_scale'],
        'stats': {
            'limit_up_count': stats.get('limit_up_count', 0),
            'broken_count':   stats.get('broken_count', 0),
            'lu_5d_avg':      stats.get('lu_5d_avg', 0),
            'streak_count':   stats.get('streak_count', 0),
            'max_streak':     stats.get('max_streak', 0),
            'streak_dist':    stats.get('streak_distribution', {}),
        },
        'policy_note': policy['note'],
    }

    # 5. 保存到 track/
    out_path = os.path.join(TRACK_PATH, f'emotion_phase_{today}.json')
    safe_json_save(out_path, result)
    log(f"  💾 保存: {out_path}", module=MODULE)

    # 6. 扩展写入 market_regime.json（供其他模块读取）
    _patch_market_regime(today, result)

    # 7. 日志
    _log_result(result)

    return result


def _patch_market_regime(today: str, emotion_result: dict):
    """将情绪阶段注入 market_regime.json"""
    regime_path = os.path.join(TRACK_PATH, 'market_regime.json')
    regime = safe_json_load(regime_path, {})
    if regime.get('date') == today or regime.get('updated_at', '').startswith(today[:8]):
        regime['emotion_phase']   = emotion_result['emotion_phase']
        regime['allow_dragon']    = emotion_result['allow_dragon']
        regime['allow_first_yin'] = emotion_result['allow_first_yin']
        regime['position_scale']  = emotion_result['position_scale']
        regime['limit_up_count']  = emotion_result['stats']['limit_up_count']
        regime['max_streak']      = emotion_result['stats']['max_streak']
        regime['streak_count']    = emotion_result['stats']['streak_count']
        safe_json_save(regime_path, regime)
        log(f"  📝 market_regime.json 已更新 emotion_phase={emotion_result['emotion_phase']}", module=MODULE)


def _log_result(result: dict):
    phase = result['emotion_phase']
    icons = {
        '冰点退潮': '🧊',
        '混沌期':   '🌫️',
        '启动期':   '🚀',
        '发酵高潮': '🔥',
    }
    icon = icons.get(phase, '📊')
    stats = result['stats']
    log(f"\n  {icon} 情绪阶段: {phase}", module=MODULE)
    log(f"  涨停: {stats['limit_up_count']} | 炸板: {stats['broken_count']} | "
        f"5日均: {stats['lu_5d_avg']}", module=MODULE)
    log(f"  连板股数(≥2板): {stats['streak_count']} | 最高连板: {stats['max_streak']}板",
        module=MODULE)
    log(f"  策略指引: allow_dragon={result['allow_dragon']} | "
        f"position_scale={result['position_scale']}", module=MODULE)
    log(f"  📌 {result['policy_note']}", module=MODULE)


def _default_result(today: str, phase: str, reason: str) -> dict:
    policy = PHASE_POLICY[phase]
    return {
        'trade_date':      today,
        'generated_at':    datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'emotion_phase':   phase,
        'allow_dragon':    policy['allow_dragon'],
        'allow_first_yin': policy['allow_first_yin'],
        'position_scale':  policy['position_scale'],
        'stats':           {},
        'policy_note':     f"[降级] {reason} → 使用默认{phase}策略",
    }


def _fallback_fetch_daily(today: str) -> pd.DataFrame:
    """DataHub不可用时的降级：从Tushare直接拉"""
    try:
        import tushare as ts
        import json as _j
        cfg_path = os.path.join(BASE_PATH, 'config.json')
        with open(cfg_path) as f:
            cfg = _j.load(f)
        ts.set_token(cfg['tushare_token'])
        pro = ts.pro_api(cfg['tushare_token'])
        # [V14.1-fix] 官方token直连, 不再覆盖URL
        # if cfg.get('tushare_url'): pro._DataApi__http_url = cfg['tushare_url']
        # 拉近10天
        import time
        frames = []
        # 只拉今天即可
        df = pro.daily(trade_date=today,
                       fields='ts_code,trade_date,pct_chg,open,high,low,close,pre_close')
        if df is not None and len(df) > 0:
            frames.append(df)
        return pd.concat(frames) if frames else pd.DataFrame()
    except Exception as e:
        log_error(f"fallback Tushare拉取失败", exc=e)
        return pd.DataFrame()


# ============================================================
# 供其他模块读取的便捷函数
# ============================================================
def get_today_phase(today_str: str = None) -> dict:
    """
    S2、pipeline 等模块调用入口
    优先读取当日缓存，没有才重新计算

    Usage:
        from jaeger_emotion_phase import get_today_phase
        ep = get_today_phase()
        if not ep.get('allow_dragon'):
            log("情绪混沌，跳过龙回头扫描")
            return []
    """
    today = today_str or get_today_str()
    cache_path = os.path.join(TRACK_PATH, f'emotion_phase_{today}.json')

    if os.path.exists(cache_path):
        cached = safe_json_load(cache_path, {})
        if cached.get('trade_date') == today:
            return cached

    # 缓存不存在，实时计算
    return run(today)


def should_allow_dragon(today_str: str = None) -> bool:
    """快速查询：当前情绪阶段是否允许推荐龙头/连板股"""
    ep = get_today_phase(today_str)
    return ep.get('allow_dragon', True)  # 默认允许（保守降级）


def get_position_scale(today_str: str = None) -> float:
    """获取当前情绪对应的仓位缩放系数"""
    ep = get_today_phase(today_str)
    return ep.get('position_scale', 1.0)


# ============================================================
# 主入口
# ============================================================
if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='情绪周期判断器')
    parser.add_argument('--date', type=str, default=None, help='指定日期 YYYYMMDD')
    args = parser.parse_args()

    result = run(args.date)
    print(f"\n最终结果: {result['emotion_phase']} | allow_dragon={result['allow_dragon']}")
