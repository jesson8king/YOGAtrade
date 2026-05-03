#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 YOGA Analyzer — 胜率反馈闭环引擎 (V6.1)
============================================================
两大功能:
  1. record()  — 每日15:30由backtest调用,记录每笔推荐的入场特征快照
  2. analyze() — 每周末运行,从战绩档案中挖掘胜率规律,生成策略调整文件

闭环:
  Scanner选股 → Brain决策 → Backtest回测
       ↑                          ↓
  strategy_adj.json  ←←  Analyzer统计

用法:
  python3 yoga_analyzer.py              # 周末分析(cron)
  python3 yoga_analyzer.py force        # 强制分析(不等周末)
  python3 yoga_analyzer.py stats        # 查看当前统计
  python3 yoga_analyzer.py reset        # 清空档案(慎用)

Crontab:
  0 16 * * 6  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python yoga_analyzer.py >> analyzer.log 2>&1
============================================================
"""

import os
import sys
import json
import glob
from datetime import datetime, timedelta
from collections import defaultdict

# ==========================================
# 配置
# ==========================================
BASE_PATH = os.environ.get('YOGA_BASE', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
ARCHIVE_FILE = os.path.join(TRACK_PATH, 'performance_archive.json')
STRATEGY_ADJ_FILE = os.path.join(TRACK_PATH, 'strategy_adj.json')
INTEL_PATH = os.path.join(BASE_PATH, 'intel')

# 最少需要多少笔BUY记录才开始生成策略调整
MIN_SAMPLES = 15

# 推送
SCT_KEY = 'SCT312120TFpI5LhMo5M48mPt9dlC3xNH0'


# ==========================================
# 1. 战绩档案: 记录入场特征快照
# ==========================================

def load_archive():
    """加载战绩档案"""
    if os.path.exists(ARCHIVE_FILE):
        try:
            with open(ARCHIVE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            pass
    return {'version': '6.1', 'records': [], 'last_update': ''}


def save_archive(archive):
    archive['last_update'] = datetime.now().strftime('%Y-%m-%d %H:%M')
    with open(ARCHIVE_FILE, 'w', encoding='utf-8') as f:
        json.dump(archive, f, ensure_ascii=False, indent=2)


def record_with_features(pick_record, backtest_results):
    """
    由backtest调用: 把每笔推荐的入场特征+结果存入档案

    参数:
      pick_record: pick_YYYYMMDD.json 的完整内容
      backtest_results: backtest计算出的结果列表

    存入字段:
      - 入场特征: env_score, composite_score, confidence, wyckoff_phase,
                  is_prev_zt, pct_chg(高开幅度), industry, hold_days
      - 盘口快照: 开盘时combat数据(如果有)
      - 情报: 基本面评分, 热点板块匹配
      - 结果: intraday_pnl, max_profit, max_drawdown, t2_pnl(后续补填)
    """
    archive = load_archive()
    date = pick_record.get('date', datetime.now().strftime('%Y%m%d'))

    # 检查是否已记录过今天
    existing_dates = {r['date'] for r in archive['records']}
    if date in existing_dates:
        return  # 幂等

    decision = pick_record.get('decision', {})
    picks = decision.get('picks', [])
    env_score = pick_record.get('env_score', 50)

    # 尝试读取情报
    intel_data = _load_today_intel(date)

    for pick in picks:
        if pick.get('action') != 'BUY':
            continue

        ts_code = pick.get('ts_code', '')

        # 找到对应的回测结果
        result = None
        for r in backtest_results:
            if r.get('ts_code') == ts_code:
                result = r
                break

        if not result or result.get('status') != 'OK':
            continue

        # 组装特征快照
        record = {
            'date': date,
            'ts_code': ts_code,
            'name': pick.get('name', ts_code),

            # ===== 入场特征 =====
            'env_score': _safe_int(env_score),
            'composite_score': _safe_float(pick.get('composite_score', 0)),
            'confidence': _safe_int(pick.get('confidence', 5)),
            'wyckoff_phase': pick.get('wyckoff_phase', ''),
            'is_prev_zt': pick.get('is_prev_zt', False),
            # BUG-10修复: open_pct = 次日开盘价相对昨日收盘的涨幅
            # pick.pct_chg在Hunter AI输出JSON里不存在(字段名不匹配)
            # result.pct_chg是次日收盘涨跌幅，含义也不对
            # 正确公式: (次日开盘 - 昨收) / 昨收 * 100
            'open_pct': _safe_float(
                (result.get('open', 0) - _safe_float(pick.get('today_close', 0)))
                / _safe_float(pick.get('today_close', 1)) * 100
                if _safe_float(pick.get('today_close', 0)) > 0
                else result.get('pct_chg', 0)
            ),
            'industry': pick.get('industry', ''),
            'hold_days': pick.get('hold_days', 'T+1'),
            'position_pct': _safe_int(pick.get('position_pct', 20)),
            # B3修复: V6.2低吸策略专属字段
            # P16: V6.2低吸策略专属字段
    # P17: V6.2低吸深度分析
            'entry_type': result.get('entry_mode', pick.get('mode', 'open_price')),
            'dip_depth': _safe_float(result.get('dip_depth', 0)),
            'wait_time_min': _safe_int(pick.get('wait_time_min', 0)),

            # ===== 情报特征 =====
            'fundamental_score': _get_fundamental_score(ts_code, intel_data),
            'in_hot_sector': _in_hot_sector(pick.get('industry', ''), intel_data),

            # ===== 结果 =====
            'intraday_pnl': result.get('intraday_pnl', 0),
            'max_profit': result.get('max_profit', 0),
            'max_drawdown': result.get('max_drawdown', 0),
            'close': result.get('close', 0),
            'open': result.get('open', 0),
            't2_pnl': None,  # 后续由t2_check补填
        }

        archive['records'].append(record)

    save_archive(archive)
    print(f"📊 [Analyzer] 已记录 {date} 战绩 (档案总计: {len(archive['records'])} 笔)")


def update_t2_result(ts_code, date, t2_pnl):
    """T+2回测后补填t2_pnl"""
    archive = load_archive()
    for r in archive['records']:
        if r['ts_code'] == ts_code and r['date'] == date:
            r['t2_pnl'] = round(t2_pnl, 2)
            break
    save_archive(archive)


# ==========================================
# 2. 周末分析: 从战绩中挖掘规律
# ==========================================

def analyze():
    """核心分析函数: 统计各维度胜率,生成策略调整"""
    archive = load_archive()
    records = archive.get('records', [])

    if len(records) < MIN_SAMPLES:
        print(f"⚠️ 样本不足: {len(records)}/{MIN_SAMPLES} 笔,暂不生成策略调整")
        print(f"   继续积累,预计还需 {MIN_SAMPLES - len(records)} 个交易日")
        return

    print(f"📊 [Analyzer] 分析 {len(records)} 笔交易记录...")

    # ===== 基础统计 =====
    buy_records = [r for r in records if r.get('intraday_pnl') is not None]
    total = len(buy_records)
    wins = [r for r in buy_records if r['intraday_pnl'] >= 3.0]
    losses = [r for r in buy_records if r['intraday_pnl'] <= -3.0]
    avg_pnl = sum(r['intraday_pnl'] for r in buy_records) / total
    win_rate = len(wins) / total * 100

    print(f"\n{'='*50}")
    print(f"  总笔数: {total} | 胜率(≥3%): {win_rate:.0f}% | 均收益: {avg_pnl:+.2f}%")
    print(f"  大赚(≥3%): {len(wins)} | 大亏(≤-3%): {len(losses)}")
    print(f"{'='*50}")

    # ===== 多维度切片分析 =====
    adj = {
        'version': '6.1',
        'generated': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'sample_count': total,
        'overall_win_rate': round(win_rate, 1),
        'overall_avg_pnl': round(avg_pnl, 2),
        'filters': {},      # 硬过滤(完全不选)
        'adjustments': {},   # 软调整(加减分)
        'insights': [],      # 人类可读的发现
    }

    # ----- 维度1: 大盘环境 -----
    env_analysis = _analyze_by_bucket(
        buy_records, 'env_score',
        buckets=[(0, 30, '恐慌'), (30, 50, '偏弱'), (50, 70, '中性'), (70, 100, '偏强')]
    )
    for bucket_name, stats in env_analysis.items():
        if stats['count'] >= 5:
            print(f"  环境[{bucket_name}]: {stats['count']}笔 胜率{stats['win_rate']:.0f}% 均{stats['avg_pnl']:+.2f}%")
            if stats['avg_pnl'] <= -2.0 and stats['count'] >= 5:
                adj['filters']['env_score_min'] = max(adj['filters'].get('env_score_min', 0),
                                                       int(bucket_name.split('-')[0]) if '-' in bucket_name else 30)
                adj['insights'].append(f"大盘{bucket_name}时平均亏{abs(stats['avg_pnl']):.1f}%,建议回避")

    # ----- 维度2: AI信心 -----
    conf_analysis = _analyze_by_bucket(
        buy_records, 'confidence',
        buckets=[(1, 5, '低信心'), (5, 7, '中信心'), (7, 10, '高信心')]
    )
    for bucket_name, stats in conf_analysis.items():
        if stats['count'] >= 3:
            print(f"  信心[{bucket_name}]: {stats['count']}笔 胜率{stats['win_rate']:.0f}% 均{stats['avg_pnl']:+.2f}%")
            if bucket_name == '低信心' and stats['avg_pnl'] < 0:
                adj['filters']['min_confidence'] = 6
                adj['insights'].append(f"AI信心<6的票均亏{abs(stats['avg_pnl']):.1f}%,自动过滤")

    # ----- 维度3: 高开幅度 -----
    open_analysis = _analyze_by_bucket(
        buy_records, 'open_pct',
        buckets=[(0, 2, '低开1-2%'), (2, 4, '中开2-4%'), (4, 7, '高开4-7%')]
    )
    best_open_range = None
    best_open_pnl = -999
    for bucket_name, stats in open_analysis.items():
        if stats['count'] >= 3:
            print(f"  高开[{bucket_name}]: {stats['count']}笔 胜率{stats['win_rate']:.0f}% 均{stats['avg_pnl']:+.2f}%")
            if stats['avg_pnl'] > best_open_pnl:
                best_open_pnl = stats['avg_pnl']
                best_open_range = bucket_name
    if best_open_range:
        adj['adjustments']['best_open_range'] = best_open_range
        adj['insights'].append(f"高开{best_open_range}区间表现最佳(均{best_open_pnl:+.1f}%)")

    # ----- 维度4: 涨停接力 -----
    zt_yes = [r for r in buy_records if r.get('is_prev_zt')]
    zt_no = [r for r in buy_records if not r.get('is_prev_zt')]
    if len(zt_yes) >= 3 and len(zt_no) >= 3:
        zt_wr = len([r for r in zt_yes if r['intraday_pnl'] >= 3]) / len(zt_yes) * 100
        no_wr = len([r for r in zt_no if r['intraday_pnl'] >= 3]) / len(zt_no) * 100
        zt_avg = sum(r['intraday_pnl'] for r in zt_yes) / len(zt_yes)
        no_avg = sum(r['intraday_pnl'] for r in zt_no) / len(zt_no)
        print(f"  涨停接力: {len(zt_yes)}笔 胜率{zt_wr:.0f}% 均{zt_avg:+.2f}%")
        print(f"  非涨停:   {len(zt_no)}笔 胜率{no_wr:.0f}% 均{no_avg:+.2f}%")
        if zt_avg > no_avg + 1.0:
            adj['adjustments']['zt_relay_bonus'] = 10
            adj['insights'].append(f"涨停接力票均收益比非涨停高{zt_avg-no_avg:.1f}%,加权+10分")
        elif no_avg > zt_avg + 1.0:
            adj['adjustments']['zt_relay_bonus'] = -10
            adj['insights'].append(f"涨停接力票反而跑输{no_avg-zt_avg:.1f}%,降权-10分")

    # ----- 维度5: 行业板块 -----
    industry_stats = defaultdict(lambda: {'pnl': [], 'count': 0})
    for r in buy_records:
        ind = r.get('industry', '未知')
        if ind:
            industry_stats[ind]['pnl'].append(r['intraday_pnl'])
            industry_stats[ind]['count'] += 1

    blacklist = []
    whitelist = []
    for ind, s in sorted(industry_stats.items(), key=lambda x: -x[1]['count']):
        if s['count'] >= 3:
            avg = sum(s['pnl']) / len(s['pnl'])
            wr = len([p for p in s['pnl'] if p >= 3]) / len(s['pnl']) * 100
            print(f"  行业[{ind}]: {s['count']}笔 胜率{wr:.0f}% 均{avg:+.2f}%")
            if avg <= -2.5 and s['count'] >= 3:
                blacklist.append(ind)
            elif avg >= 2.0 and wr >= 50:
                whitelist.append(ind)

    if blacklist:
        adj['filters']['industry_blacklist'] = blacklist
        adj['insights'].append(f"亏损行业黑名单: {', '.join(blacklist)}")
    if whitelist:
        adj['adjustments']['industry_whitelist'] = whitelist
        adj['insights'].append(f"优势行业白名单: {', '.join(whitelist)}")

    # ----- 维度6: 威科夫阶段 -----
    phase_stats = defaultdict(lambda: {'pnl': [], 'count': 0})
    for r in buy_records:
        phase = r.get('wyckoff_phase', '')
        if phase:
            # 归类: Accumulation / Distribution / Markup / Markdown / Re-accumulation
            phase_key = _simplify_phase(phase)
            phase_stats[phase_key]['pnl'].append(r['intraday_pnl'])
            phase_stats[phase_key]['count'] += 1

    for phase, s in sorted(phase_stats.items(), key=lambda x: -x[1]['count']):
        if s['count'] >= 3:
            avg = sum(s['pnl']) / len(s['pnl'])
            print(f"  威科夫[{phase}]: {s['count']}笔 均{avg:+.2f}%")
            if avg <= -2.0:
                if 'bad_phases' not in adj['filters']:
                    adj['filters']['bad_phases'] = []
                adj['filters']['bad_phases'].append(phase)
                adj['insights'].append(f"威科夫{phase}阶段平均亏{abs(avg):.1f}%,AI应REJECT")

    # ----- 维度7: 基本面评分 -----
    fund_has = [r for r in buy_records if r.get('fundamental_score', 0) > 0]
    if len(fund_has) >= 5:
        high_fund = [r for r in fund_has if r['fundamental_score'] >= 65]
        low_fund = [r for r in fund_has if r['fundamental_score'] < 50]
        if len(high_fund) >= 3 and len(low_fund) >= 3:
            hf_avg = sum(r['intraday_pnl'] for r in high_fund) / len(high_fund)
            lf_avg = sum(r['intraday_pnl'] for r in low_fund) / len(low_fund)
            print(f"  基本面≥65: {len(high_fund)}笔 均{hf_avg:+.2f}%")
            print(f"  基本面<50: {len(low_fund)}笔 均{lf_avg:+.2f}%")
            if hf_avg > lf_avg + 1.0:
                adj['adjustments']['fundamental_bonus'] = 5
                adj['insights'].append(f"基本面优质票多赚{hf_avg-lf_avg:.1f}%,Scanner加权+5分")

    # ----- 维度8-V62: 低吸深度分析 (V6.2策略专属) -----
    dip_records = [r for r in buy_records if r.get('entry_type') == 'dip_entry']
    if len(dip_records) >= 5:
        buckets_dip = [
            (-5, -1.5, '深度低吸(-5~-1.5%)'),
            (-1.5, 0.0, '浅度低吸(-1.5~0%)'),
            (0.0, 1.5, '微追高(0~+1.5%)'),
            (1.5, 5.0, '明显追高(+1.5~+5%)'),
        ]
        dip_an = _analyze_by_bucket(dip_records, 'dip_depth', buckets_dip)
        best_dip_pnl, best_dip_range = -999, None
        for bname, bstats in dip_an.items():
            if bstats['count'] >= 3:
                print(f"  低吸深度[{bname}]: {bstats['count']}笔 胜率{bstats['win_rate']:.0f}% 均{bstats['avg_pnl']:+.2f}%")
                if bstats['avg_pnl'] > best_dip_pnl:
                    best_dip_pnl = bstats['avg_pnl']
                    best_dip_range = bname
                if '追高' in bname and bstats['avg_pnl'] < -1.0:
                    adj['insights'].append(f"低吸策略中{bname}均亏{abs(bstats['avg_pnl']):.1f}%，应收紧入场纪律")
        if best_dip_range:
            adj['adjustments']['best_dip_range'] = best_dip_range
            adj['insights'].append(f"低吸最优入场区间: {best_dip_range}(均{best_dip_pnl:+.1f}%)")

    # 等候时间效率分析 (V6.2守候模块)
    wait_records = [r for r in buy_records if r.get('wait_time_min', 0) > 0]
    if len(wait_records) >= 5:
        early = [r for r in wait_records if r['wait_time_min'] <= 15]
        late = [r for r in wait_records if r['wait_time_min'] > 30]
        if len(early) >= 3 and len(late) >= 3:
            early_avg = sum(r['intraday_pnl'] for r in early) / len(early)
            late_avg = sum(r['intraday_pnl'] for r in late) / len(late)
            print(f"  早触发(≤15min): {len(early)}笔 均{early_avg:+.2f}%")
            print(f"  晚触发(>30min): {len(late)}笔 均{late_avg:+.2f}%")
            if abs(early_avg - late_avg) > 1.5:
                better = '早触发' if early_avg > late_avg else '晚触发'
                adj['insights'].append(f"{better}表现更优({max(early_avg,late_avg):+.1f}% vs {min(early_avg,late_avg):+.1f}%)")


    # ----- 维度8: 最大回撤 vs 最终收益 -----
    # 看盘中回撤超过多少后翻盘概率
    deep_dd = [r for r in buy_records if r.get('max_drawdown', 0) <= -3.0]
    if len(deep_dd) >= 3:
        recovered = [r for r in deep_dd if r['intraday_pnl'] >= 0]
        recovery_rate = len(recovered) / len(deep_dd) * 100
        print(f"  盘中回撤>3%: {len(deep_dd)}笔 翻盘率{recovery_rate:.0f}%")
        if recovery_rate <= 30:
            adj['insights'].append(f"盘中回撤超3%后仅{recovery_rate:.0f}%能翻盘,止损应更坚决")

    # ----- 维度9: 近期趋势(最近10笔 vs 历史) -----
    if len(buy_records) >= 20:
        recent_10 = buy_records[-10:]
        older = buy_records[:-10]
        recent_avg = sum(r['intraday_pnl'] for r in recent_10) / len(recent_10)
        older_avg = sum(r['intraday_pnl'] for r in older) / len(older)
        trend = "📈 改善" if recent_avg > older_avg + 0.5 else "📉 恶化" if recent_avg < older_avg - 0.5 else "➡️ 持平"
        print(f"  趋势: 近10笔{recent_avg:+.2f}% vs 早期{older_avg:+.2f}% {trend}")
        adj['insights'].append(f"策略趋势: 近10笔{recent_avg:+.2f}% vs 早期{older_avg:+.2f}% ({trend})")

    # ===== 保存策略调整文件 =====
    os.makedirs(os.path.dirname(STRATEGY_ADJ_FILE), exist_ok=True)
    with open(STRATEGY_ADJ_FILE, 'w', encoding='utf-8') as f:
        json.dump(adj, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*50}")
    print(f"  ✅ 策略调整已生成: {STRATEGY_ADJ_FILE}")
    print(f"  📋 发现 {len(adj['insights'])} 条洞察")
    for i, insight in enumerate(adj['insights'], 1):
        print(f"     {i}. {insight}")
    print(f"{'='*50}")

    # 推送
    _push_analysis_report(adj, total, win_rate, avg_pnl)

    return adj


# ==========================================
# 3. 读取接口 (供Scanner/Brain/Loader调用)
# ==========================================

def load_strategy_adj():
    """读取策略调整文件,供Scanner/Brain使用"""
    if os.path.exists(STRATEGY_ADJ_FILE):
        try:
            with open(STRATEGY_ADJ_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            pass
    return {}


def should_filter(ts_code, industry='', env_score=50, confidence=5):
    """
    Scanner/Brain调用: 检查这只票是否应被过滤
    返回: (bool, str) — (是否过滤, 原因)
    """
    adj = load_strategy_adj()
    if not adj:
        return False, ''

    filters = adj.get('filters', {})

    # 大盘环境太差
    env_min = filters.get('env_score_min', 0)
    if env_min > 0 and _safe_int(env_score) < env_min:
        return True, f"大盘环境{env_score}<{env_min}(历史亏损区)"

    # AI信心太低
    min_conf = filters.get('min_confidence', 0)
    if min_conf > 0 and _safe_int(confidence) < min_conf:
        return True, f"AI信心{confidence}<{min_conf}(历史亏损区)"

    # 行业黑名单
    blacklist = filters.get('industry_blacklist', [])
    if industry and industry in blacklist:
        return True, f"行业{industry}在黑名单(历史持续亏损)"

    return False, ''


def get_score_adjustment(ts_code='', industry='', is_prev_zt=False, fundamental_score=0):
    """
    Scanner调用: 获取评分加减分
    返回: int (加减分值)
    """
    adj = load_strategy_adj()
    if not adj:
        return 0

    adjustments = adj.get('adjustments', {})
    bonus = 0

    # 涨停接力加减分
    zt_bonus = adjustments.get('zt_relay_bonus', 0)
    if is_prev_zt and zt_bonus != 0:
        bonus += zt_bonus

    # 行业白名单加分
    whitelist = adjustments.get('industry_whitelist', [])
    if industry and industry in whitelist:
        bonus += 5

    # 基本面加分
    fund_bonus = adjustments.get('fundamental_bonus', 0)
    if fund_bonus > 0 and fundamental_score >= 65:
        bonus += fund_bonus

    return bonus


# ==========================================
# 辅助函数
# ==========================================

def _safe_int(v):
    try:
        return int(float(v))
    except:
        return 0

def _safe_float(v):
    try:
        return round(float(v), 2)
    except:
        return 0.0

def _simplify_phase(phase_str):
    """归类威科夫阶段"""
    phase = phase_str.lower()
    if 'accum' in phase:
        return 'Accumulation'
    elif 'distrib' in phase:
        return 'Distribution'
    elif 'markup' in phase or 'mark up' in phase:
        return 'Markup'
    elif 'markdown' in phase or 'mark down' in phase:
        return 'Markdown'
    elif 're-accum' in phase or 'reaccum' in phase:
        return 'Re-accumulation'
    else:
        return phase_str[:30]

def _load_today_intel(date_str):
    """读取情报简报"""
    brief_file = os.path.join(INTEL_PATH, f'brief_{date_str}.json')
    if os.path.exists(brief_file):
        try:
            with open(brief_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            pass
    return {}

def _get_fundamental_score(ts_code, intel_data):
    """从情报中提取基本面评分"""
    funds = intel_data.get('fundamentals', {})
    # 尝试多种格式
    for key in [ts_code, ts_code.split('.')[0], ts_code.replace('.SZ', '').replace('.SH', '')]:
        if key in funds:
            return _safe_int(funds[key].get('fundamental_score', 0))
    return 0

def _in_hot_sector(industry, intel_data):
    """检查行业是否在热点板块"""
    hot = intel_data.get('intelligence', {}).get('hot_sectors', [])
    if not hot or not industry:
        return False
    return any(h in industry or industry in h for h in hot)

def _analyze_by_bucket(records, field, buckets):
    """按区间分桶统计"""
    result = {}
    for low, high, name in buckets:
        bucket = [r for r in records if low <= _safe_float(r.get(field, 0)) < high]
        if bucket:
            wins = [r for r in bucket if r.get('intraday_pnl', 0) >= 3.0]
            avg = sum(r.get('intraday_pnl', 0) for r in bucket) / len(bucket)
            result[name] = {
                'count': len(bucket),
                'win_rate': len(wins) / len(bucket) * 100,
                'avg_pnl': round(avg, 2),
            }
    return result

def _push_analysis_report(adj, total, win_rate, avg_pnl):
    """推送周报"""
    import requests
    lines = [f"## 📊 YOGA周度策略分析"]
    lines.append(f"样本: {total}笔 | 胜率: {win_rate:.0f}% | 均收益: {avg_pnl:+.2f}%")
    lines.append("")

    insights = adj.get('insights', [])
    if insights:
        lines.append("### 核心发现")
        for i, s in enumerate(insights, 1):
            lines.append(f"{i}. {s}")
    lines.append("")

    filters = adj.get('filters', {})
    if filters:
        lines.append("### 已启用过滤")
        for k, v in filters.items():
            lines.append(f"- {k}: {v}")

    adjustments = adj.get('adjustments', {})
    if adjustments:
        lines.append("### 已启用调整")
        for k, v in adjustments.items():
            lines.append(f"- {k}: {v}")

    push_text = "\n".join(lines)
    try:
        requests.post(
            f"https://sctapi.ftqq.com/{SCT_KEY}.send",
            data={'title': f'📊 周策略 | 胜率{win_rate:.0f}% | 均{avg_pnl:+.1f}%', 'desp': push_text},
            timeout=15
        )
    except:
        pass


def show_stats():
    """显示当前统计概况"""
    archive = load_archive()
    records = archive.get('records', [])
    if not records:
        print("📊 档案为空,尚无交易记录")
        return

    total = len(records)
    wins = len([r for r in records if r.get('intraday_pnl', 0) >= 3.0])
    avg = sum(r.get('intraday_pnl', 0) for r in records) / total

    print(f"\n{'='*50}")
    print(f"  📊 YOGA战绩档案")
    print(f"  总笔数: {total} | 胜率(≥3%): {wins/total*100:.0f}% | 均: {avg:+.2f}%")
    print(f"  最后更新: {archive.get('last_update', '?')}")
    print(f"{'='*50}")

    # 最近5笔
    print(f"\n  最近5笔:")
    for r in records[-5:]:
        e = "🟢" if r.get('intraday_pnl', 0) > 0 else "🔴"
        print(f"    {e} {r['date']} {r['name']:10s} {r.get('intraday_pnl',0):+.2f}% "
              f"env:{r.get('env_score','?')} conf:{r.get('confidence','?')}")

    # 策略调整状态
    adj = load_strategy_adj()
    if adj:
        print(f"\n  策略调整: {adj.get('generated', '?')}")
        for s in adj.get('insights', [])[:5]:
            print(f"    → {s}")
    else:
        print(f"\n  策略调整: 未生成 (需{MIN_SAMPLES}笔数据)")


# ==========================================
# 入口
# ==========================================

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''

    if cmd == 'force':
        analyze()
    elif cmd == 'stats':
        show_stats()
    elif cmd == 'reset':
        confirm = input("⚠️ 确认清空战绩档案? (y/N): ").strip().lower()
        if confirm == 'y':
            if os.path.exists(ARCHIVE_FILE):
                os.remove(ARCHIVE_FILE)
            if os.path.exists(STRATEGY_ADJ_FILE):
                os.remove(STRATEGY_ADJ_FILE)
            print("✅ 已清空")
        else:
            print("取消")
    else:
        # 默认: 只在周六运行
        if datetime.now().weekday() == 5 or cmd == 'force':
            analyze()
        else:
            print(f"📊 今天不是周六,跳过分析 (用 'force' 强制)")
