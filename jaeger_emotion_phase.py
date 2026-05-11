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
from yoga_quant_models import emotion_phase_transition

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

# ── V15.0: 开盘啦实时数据 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None


# ============================================================
# S2 策略在不同情绪阶段的建议 (V28 Opus进化版)
# ============================================================
PHASE_POLICY = {
    '冰点': {
        'allow_dragon':      False,
        'allow_first_yin':   False,
        'position_scale':    0.0,
        'note': '市场极度低迷，涨停股稀少，空仓防守',
    },
    '退潮': {
        'allow_dragon':      False,
        'allow_first_yin':   False,
        'position_scale':    0.0,
        'note': '情绪退潮，亏钱效应放大，空仓防守',
    },
    '混沌期': {
        'allow_dragon':      False,
        'allow_first_yin':   True,
        'position_scale':    0.5,
        'note': '情绪混乱，连板股买入负期望，減半仓位观望',
    },
    '回暖': {
        'allow_dragon':      True,
        'allow_first_yin':   True,
        'position_scale':    1.0,
        'note': '情绪回暖，首板和低位连板试错，正常仓位操作',
    },
    '发酵': {
        'allow_dragon':      True,
        'allow_first_yin':   True,
        'position_scale':    1.0,
        'note': '情绪发酵扩散，主升浪阶段，正常仓位操作',
    },
    '高潮': {
        'allow_dragon':      True,
        'allow_first_yin':   True,
        'position_scale':    0.8,
        'note': '情绪亢奋，允许但持仓不超3天，谨慎高位接盘',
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


def _get_historical_metrics() -> dict:
    """读取过去5天的情绪状态历史数据"""
    import glob
    files = glob.glob(os.path.join(TRACK_PATH, 'emotion_phase_*.json'))
    valid_files = []
    for f in files:
        fname = os.path.basename(f)
        if len(fname) == 27 and fname.startswith('emotion_phase_') and fname.endswith('.json'):
            valid_files.append(f)
    valid_files.sort()
    
    today = get_today_str()
    valid_files = [f for f in valid_files if not f.endswith(f'{today}.json')]
    recent_files = valid_files[-5:]
    
    hist = {
        'zt_count': [],
        'height': [],
        'lianban_count': [],
        'zhaban_count': [],
        'seal_rate': [],
        'money_effect': []
    }
    
    for f in recent_files:
        d = safe_json_load(f, {})
        st = d.get('stats', {})
        kp = d.get('kpl_metrics', {})
        
        zt = st.get('kpl_rt_zt') or kp.get('zt_count') or st.get('limit_up_count', 0)
        height = st.get('kpl_rt_lbgd') or st.get('max_streak', 0)
        lb_cnt = st.get('streak_count', 0)
        zb = st.get('broken_count', 0)
        seal = kp.get('seal_rate') or st.get('kpl_seal_rate', 0.0)
        money = kp.get('money_effect', {}).get('money_effect', 0.0) or st.get('kpl_up_ratio', 0.0)
        
        hist['zt_count'].append(zt)
        hist['height'].append(height)
        hist['lianban_count'].append(lb_cnt)
        hist['zhaban_count'].append(zb)
        hist['seal_rate'].append(seal)
        hist['money_effect'].append(money)
        
    return hist


def _extract_money_effect_history_stats(data: dict) -> dict:
    """从 GetMoneyDate 历史接口提取最小统计字段。"""
    rows = data.get('ZY', []) if isinstance(data, dict) else []
    if not isinstance(rows, list) or not rows:
        return {}

    cgl_series = []
    yll_series = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            cgl_series.append(float(row.get('CGL', 0) or 0))
        except (TypeError, ValueError):
            pass
        try:
            yll_series.append(float(row.get('YLL', 0) or 0))
        except (TypeError, ValueError):
            pass

    if not cgl_series and not yll_series:
        return {}

    latest = rows[0] if isinstance(rows[0], dict) else {}
    return {
        'count': len(rows),
        'latest_day': latest.get('Day'),
        'latest_cgl': cgl_series[0] if cgl_series else None,
        'latest_yll': yll_series[0] if yll_series else None,
        'avg_cgl': round(sum(cgl_series) / len(cgl_series), 2) if cgl_series else None,
        'avg_yll': round(sum(yll_series) / len(yll_series), 2) if yll_series else None,
    }

def _predict_emotion_transition(
    zt_count: int,
    lianban_height: int,
    lianban_count: int,
    zhaban_count: int,
    seal_rate: float,
    money_effect: float,
    hist_zt: list,
    hist_height: list,
    hist_lianban: list,
    hist_zhaban: list,
    hist_seal: list,
    hist_money: list
) -> dict:
    """情绪周期相变预警器 (Prompt #1 规则引擎)"""
    return emotion_phase_transition(
        zt_count=zt_count,
        lianban_height=lianban_height,
        lianban_count=lianban_count,
        zhaban_count=zhaban_count,
        seal_rate=seal_rate,
        money_effect=money_effect,
        hist_zt=hist_zt,
        hist_height=hist_height,
        hist_lianban=hist_lianban,
        hist_zhaban=hist_zhaban,
        hist_seal=hist_seal,
        hist_money=hist_money,
    )

def classify_emotion_phase(stats: dict, kpl_metrics: dict) -> tuple:
    """
    根据统计指标分类情绪阶段，融合 Opus 4.7 引擎
    Returns:
        (phase_name, policy_dict, prediction_dict)
    """
    zt_count    = stats.get('kpl_rt_zt') or kpl_metrics.get('zt_count') or stats.get('limit_up_count', 0)
    max_streak  = stats.get('kpl_rt_lbgd') or stats.get('max_streak', 0)
    streak_cnt  = stats.get('streak_count', 0)
    broken_cnt  = stats.get('broken_count', 0)
    seal_rate   = kpl_metrics.get('seal_rate') or stats.get('kpl_seal_rate', 0.0)
    money_effect= stats.get('kpl_money_effect', {}).get('money_effect', 0.0) or stats.get('kpl_up_ratio', 0.0)
    
    hist = _get_historical_metrics()
    
    prediction = _predict_emotion_transition(
        zt_count=zt_count, lianban_height=max_streak, lianban_count=streak_cnt,
        zhaban_count=broken_cnt, seal_rate=seal_rate, money_effect=money_effect,
        hist_zt=hist['zt_count'], hist_height=hist['height'], hist_lianban=hist['lianban_count'],
        hist_zhaban=hist['zhaban_count'], hist_seal=hist['seal_rate'], hist_money=hist['money_effect']
    )
    
    phase = prediction['phase']
    policy = PHASE_POLICY.get(phase, PHASE_POLICY['混沌期']).copy()
    
    # [V17.4] KPL情绪基底修正
    if stats.get('kpl_icepoint_divergence'):
        if phase not in ['冰点', '退潮']:
            phase = '冰点'
            policy = PHASE_POLICY[phase].copy()
            policy['note'] += ' [KPL冰点背离触发]'

    if stats.get('kpl_overheat') and phase in ['发酵', '高潮']:
        policy['position_scale'] = max(0.3, policy['position_scale'] - 0.3)
        policy['note'] += ' [KPL过热P95压仓]'

    prediction['phase'] = phase
    return phase, policy, prediction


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


    # [V15.0] 开盘啦实时情绪增强
    kpl_metrics = {}
    if KPL_OK:
        try:
            kpl = _get_kpl()
            em = kpl.get_emotion_metrics()
            if em:
                kpl_metrics = em
                # 用开盘啦实时数据覆盖/增强统计
                if 'seal_rate' in em:
                    stats['kpl_seal_rate'] = em['seal_rate']       # 封板率
                    stats['kpl_break_rate'] = em['break_rate']     # 破板率
                if 'zt_count' in em:
                    stats['kpl_zt_count'] = em['zt_count']         # 开盘啦涨停数
                    stats['kpl_dt_count'] = em['dt_count']         # 开盘啦跌停数
                # [V17.2+] 连板分布注入
                try:
                    lb = kpl.get_lianban_distribution()
                    if lb:
                        stats['kpl_lianban_data'] = lb
                        # 解析连板高度
                        lb_list = lb.get('list', lb.get('List', []))
                        if isinstance(lb_list, list):
                            stats['kpl_lianban_height'] = len(lb_list)
                except Exception:
                    pass
                # [V17.2+] 赚钱效应注入
                try:
                    me = kpl.get_money_effect()
                    if me:
                        stats['kpl_money_effect'] = me
                except Exception:
                    pass
                try:
                    me_hist = kpl.get_money_effect_history(30)
                    me_hist_stats = _extract_money_effect_history_stats(me_hist)
                    if me_hist_stats:
                        stats['kpl_money_effect_hist'] = me_hist_stats
                except Exception:
                    pass
                if 'limit_up' in em:
                    stats['kpl_limit_up'] = em['limit_up']
                    stats['kpl_limit_down'] = em.get('limit_down', 0)
                log(f"  🔗 KPL情绪增强: 封板率={em.get('seal_rate','?')}% 涨停={em.get('zt_count','?')}", module=MODULE)
        except Exception as _ke:
            log(f"  ⚠️ KPL情绪获取失败: {_ke}", module=MODULE)

    # ---------- [V17.4] 市场情绪基底注入 ----------
    if KPL_OK:
        try:
            kpl = _get_kpl()
            # P1-A: 实时涨跌家数直注入
            # API返回格式: {"info": [{"ztjs":"50","df_num":"2","strong":"58","lbgd":"6"}], "tip":"..."}
            raw_sent = kpl.get_market_sentiment()
            if raw_sent and raw_sent.get('info'):
                info = raw_sent['info']
                row = info[0] if isinstance(info, list) and info else info
                if isinstance(row, dict):
                    # 字典格式: ztjs=涨停家数, df_num=跌停家数, strong=强势比例, lbgd=连板高度
                    stats['kpl_rt_zt']     = int(row.get('ztjs', 0) or 0)
                    stats['kpl_rt_dt']     = int(row.get('df_num', 0) or 0)
                    stats['kpl_rt_strong'] = int(row.get('strong', 0) or 0)
                    stats['kpl_rt_lbgd']   = int(row.get('lbgd', 0) or 0)
                    # 强势比例作为上涨比代理(strong=上涨占比)
                    stats['kpl_up_ratio'] = stats['kpl_rt_strong']
                    log(f"  🌡️ KPL情绪基底: 涨停{stats['kpl_rt_zt']} 跌停{stats['kpl_rt_dt']} "
                        f"强势{stats['kpl_rt_strong']} 连板高度{stats['kpl_rt_lbgd']} "
                        f"上涨比={stats['kpl_up_ratio']}%", module=MODULE)
                    # tip中的情绪指标
                    tip = raw_sent.get('tip', '')
                    if '过高' in tip:
                        stats['kpl_emotion_tip'] = 'overheat'
                    elif '过低' in tip:
                        stats['kpl_emotion_tip'] = 'icepoint'

            # P1-B: 情绪历史百分位 + 冰点背离检测
            # API返回: {"info": [{"ztjs":"57","df_num":"7","strong":"46","lbgd":"5","Day":"2026-04-15"}, ...]}
            sent_hist = kpl.get_sentiment_history(n=30)
            if sent_hist and sent_hist.get('info'):
                hist_rows = sent_hist['info']
                if isinstance(hist_rows, list) and len(hist_rows) >= 5:
                    dt_series = []   # 跌停家数序列
                    zt_series = []   # 涨停家数序列
                    for hr in hist_rows:
                        if isinstance(hr, dict):
                            dt_series.append(int(hr.get('df_num', 0) or 0))
                            zt_series.append(int(hr.get('ztjs', 0) or 0))

                    today_dt = stats.get('kpl_rt_dt', 0)
                    if dt_series and today_dt > 0:
                        sorted_dt = sorted(dt_series)
                        rank = sum(1 for x in sorted_dt if x <= today_dt)
                        percentile = round(rank / len(sorted_dt) * 100, 1)
                        stats['kpl_dt_percentile'] = percentile
                        if percentile >= 90:
                            stats['kpl_icepoint_divergence'] = True
                            log(f"  🧊 冰点背离检测: 跌停{today_dt}家 达P{percentile} → 触发冰点信号", module=MODULE)

                    today_zt = stats.get('kpl_rt_zt', 0)
                    if zt_series and today_zt > 0:
                        sorted_zt = sorted(zt_series)
                        zt_rank = sum(1 for x in sorted_zt if x <= today_zt)
                        zt_pct = round(zt_rank / len(sorted_zt) * 100, 1)
                        stats['kpl_zt_percentile'] = zt_pct
                        if zt_pct >= 95:
                            stats['kpl_overheat'] = True
                            log(f"  🔥 过热预警: 涨停{today_zt}家 达P{zt_pct}", module=MODULE)
                    
                    # tip辅助: 情绪指标过高/过低也触发信号
                    if stats.get('kpl_emotion_tip') == 'overheat' and not stats.get('kpl_overheat'):
                        stats['kpl_overheat'] = True
                        log(f"  🔥 过热预警(tip): KPL情绪指标过高", module=MODULE)
                    elif stats.get('kpl_emotion_tip') == 'icepoint' and not stats.get('kpl_icepoint_divergence'):
                        stats['kpl_icepoint_divergence'] = True
                        log(f"  🧊 冰点信号(tip): KPL情绪指标过低", module=MODULE)
        except Exception as _ke2:
            log(f"  ⚠️ KPL情绪基底注入失败: {_ke2}", module=MODULE)

    # 3. 情绪分类
    phase, policy, prediction = classify_emotion_phase(stats, kpl_metrics)

    # 4. 构建结果
    result = {
        'trade_date':      today,
        'generated_at':    datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'emotion_phase':   phase,
        'transition_warning': prediction.get('transition_warning'),
        'confidence':      prediction.get('confidence'),
        'prediction_reason': prediction.get('reason'),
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
            # [V17.4] KPL情绪基底
            'kpl_rt_zt':              stats.get('kpl_rt_zt'),
            'kpl_rt_dt':              stats.get('kpl_rt_dt'),
            'kpl_rt_strong':          stats.get('kpl_rt_strong'),
            'kpl_rt_lbgd':            stats.get('kpl_rt_lbgd'),
            'kpl_up_ratio':           stats.get('kpl_up_ratio'),
            'kpl_zt_percentile':      stats.get('kpl_zt_percentile'),
            'kpl_dt_percentile':      stats.get('kpl_dt_percentile'),
            'kpl_overheat':           stats.get('kpl_overheat', False),
            'kpl_icepoint_divergence': stats.get('kpl_icepoint_divergence', False),
            'kpl_emotion_tip':        stats.get('kpl_emotion_tip'),
            'kpl_money_effect_hist_count': stats.get('kpl_money_effect_hist', {}).get('count'),
            'kpl_money_effect_hist_day': stats.get('kpl_money_effect_hist', {}).get('latest_day'),
            'kpl_money_effect_hist_cgl': stats.get('kpl_money_effect_hist', {}).get('latest_cgl'),
            'kpl_money_effect_hist_yll': stats.get('kpl_money_effect_hist', {}).get('latest_yll'),
            'kpl_money_effect_hist_avg_cgl': stats.get('kpl_money_effect_hist', {}).get('avg_cgl'),
            'kpl_money_effect_hist_avg_yll': stats.get('kpl_money_effect_hist', {}).get('avg_yll'),
        },
        'policy_note': policy['note'],
        'kpl_metrics': kpl_metrics,  # [V15.0] 开盘啦实时指标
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
    # V20.1: 始终更新，不再要求 regime 日期严格匹配
    regime['date'] = today
    regime['updated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    regime['emotion_phase']   = emotion_result['emotion_phase']
    regime['allow_dragon']    = emotion_result['allow_dragon']
    regime['allow_first_yin'] = emotion_result['allow_first_yin']
    regime['position_scale']  = emotion_result['position_scale']
    regime['transition_warning'] = emotion_result.get('transition_warning')
    regime['limit_up_count']  = emotion_result['stats'].get('limit_up_count', 0)
    regime['max_streak']      = emotion_result['stats'].get('max_streak', 0)
    regime['streak_count']    = emotion_result['stats'].get('streak_count', 0)
    # [V15.0] 开盘啦实时指标注入
    if emotion_result.get('kpl_metrics'):
        regime['kpl_seal_rate'] = emotion_result['kpl_metrics'].get('seal_rate')
        regime['kpl_break_rate'] = emotion_result['kpl_metrics'].get('break_rate')
    # [V17.4] KPL情绪基底注入regime
    _em_stats = emotion_result.get('stats', {})
    regime['kpl_up_ratio']    = _em_stats.get('kpl_up_ratio')
    regime['kpl_dt_pct']      = _em_stats.get('kpl_dt_percentile')
    regime['kpl_zt_pct']      = _em_stats.get('kpl_zt_percentile')
    regime['kpl_icepoint']    = _em_stats.get('kpl_icepoint_divergence', False)
    regime['kpl_overheat']    = _em_stats.get('kpl_overheat', False)
    safe_json_save(regime_path, regime)
    log(f"  📝 market_regime.json 已更新 emotion_phase={emotion_result['emotion_phase']}", module=MODULE)



def _log_result(result: dict):
    phase = result['emotion_phase']
    icons = {
        '冰点': '🧊',
        '退潮': '🌊',
        '混沌期': '🌫️',
        '回暖': '🚀',
        '发酵': '🔥',
        '高潮': '🌋',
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
    warning = result.get('transition_warning')
    if warning:
        log(f"  🚨 预警: {warning}", module=MODULE)
        log(f"  💡 逻辑: {result.get('prediction_reason')}", module=MODULE)


    # [V15.0] KPL指标日志
    kpl = result.get('kpl_metrics', {})
    if kpl:
        log(f"  🔗 KPL | 封板率: {kpl.get('seal_rate','?')}% | "
            f"涨停: {kpl.get('zt_count','?')} | 跌停: {kpl.get('dt_count','?')}", module=MODULE)
    hist = result.get('stats', {})
    if hist.get('kpl_money_effect_hist_count'):
        log(
            f"  📚 KPL赚钱效应历史 | {hist.get('kpl_money_effect_hist_day')} "
            f"CGL={hist.get('kpl_money_effect_hist_cgl','?')} "
            f"YLL={hist.get('kpl_money_effect_hist_yll','?')} "
            f"avgCGL={hist.get('kpl_money_effect_hist_avg_cgl','?')}",
            module=MODULE
        )
def _default_result(today: str, phase: str, reason: str) -> dict:
    policy = PHASE_POLICY.get(phase, PHASE_POLICY['混沌期'])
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
        from jaeger_core import get_config
        token = get_config('tushare_token', '')
        if not token:
            return pd.DataFrame()
        ts.set_token(token)
        pro = ts.pro_api(token)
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
