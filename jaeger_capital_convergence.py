#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
💰 P12 — 资金合力检测引擎 (jaeger_capital_convergence.py)
============================================================
YOGA V13.1 Phase 2 新增模块

核心理念：
  真正能持续的叙事，背后一定有多渠道资金合力确认。
  单一渠道可以是偶然或操纵，四渠道合力极难伪造。

四渠道：
  1. 主力资金 — 板块+个股大单净流入 (blockflow + moneyflow)
  2. 北向资金 — 陆股通持仓变化 (hk_hold + moneyflow_hsgt)
  3. 融资余额 — 两融余额变化方向 (margin_detail)
  4. 散户情绪 — FinBERT/新闻情绪面 (news_sentiment)

产出：
  - track/capital_convergence_YYYYMMDD.json
  - Brain 上下文注入
  - 企微推送

调度时间：19:20（叙事推演+选股之后）、08:16（晨间推演之后）
============================================================
"""

import os
import sys
import json
import datetime
import traceback

# ============================================================
# 0. 环境兼容
# ============================================================
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, OUTPUT_PATH, LOG_DIR,
        log, log_error, safe_json_load, safe_json_save,
        push_wechat, get_today_str, get_config
    )
except ImportError:
    BASE_PATH = os.path.dirname(os.path.abspath(__file__))
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
    LOG_DIR = os.path.join(BASE_PATH, 'logs')
    for _d in [TRACK_PATH, OUTPUT_PATH, LOG_DIR]:
        os.makedirs(_d, exist_ok=True)
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw): log(f"PUSH: {t}")
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def get_config(k, d=None): return d

# [V17.3] KPL数据源
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False

# Tushare
HAS_TUSHARE = False
_ts_pro = None
try:
    import tushare as ts
    from jaeger_core import get_config
    _token = get_config('tushare_token', '')
    if _token:
        ts.set_token(_token)
        _ts_pro = ts.pro_api(_token)
        HAS_TUSHARE = True
except:
    pass

import csv

MODULE = 'CapitalConv'


# ============================================================
# 1. 基础数据加载
# ============================================================


def _prev_n_date(ds: str, n: int) -> str:
    """回退n个自然日（非交易日）"""
    if n == 0:
        return ds
    dt = datetime.datetime.strptime(ds, '%Y%m%d')
    return (dt - datetime.timedelta(days=n)).strftime('%Y%m%d')


def _prev_trading_date(today_str: str) -> str:
    dt = datetime.datetime.strptime(today_str, '%Y%m%d')
    delta = 1
    prev = dt - datetime.timedelta(days=delta)
    while prev.weekday() >= 5:
        delta += 1
        prev = dt - datetime.timedelta(days=delta)
    return prev.strftime('%Y%m%d')


def load_basic_cache() -> dict:
    """加载 basic_cache → {ts_code: {name, industry, ...}}"""
    cache_file = os.path.join(BASE_PATH, 'basic_cache.csv')
    result = {}
    try:
        with open(cache_file, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                result[row.get('ts_code', '')] = row
    except:
        pass
    return result


def get_stocks_for_sectors(sectors: list, basic_cache: dict) -> list:
    """根据板块名称列表找到匹配的股票代码"""
    matched = []
    for ts_code, info in basic_cache.items():
        industry = info.get('industry', '')
        if not industry:
            continue
        for sector in sectors:
            if sector in industry or industry in sector:
                matched.append(ts_code)
                break
    return matched


def load_narrative_logic_lines(date_str: str) -> list:
    """
    加载当前活跃叙事逻辑线。
    优先: 晨间发酵 → 收盘叙事
    """
    logic_lines = []

    # 1. 晨间发酵推演
    morning_f = os.path.join(TRACK_PATH, f'morning_narrative_{date_str}.json')
    morning_data = safe_json_load(morning_f, {})

    # 同时加载对应的原始叙事以获取板块信息
    prev_date = _prev_trading_date(date_str)
    prev_narrative = safe_json_load(
        os.path.join(TRACK_PATH, f'narrative_{prev_date}.json'), {}
    )
    prev_analysis = prev_narrative.get('analysis', prev_narrative)
    prev_lines_map = {nl.get('title', ''): nl for nl in prev_analysis.get('narrative_lines', [])}

    if morning_data and morning_data.get('fermentation'):
        for f_item in morning_data.get('fermentation', []):
            status = f_item.get('ferment_status', '')
            score = f_item.get('updated_score', 0)
            title = f_item.get('logic_line', '')
            if score >= 4:  # 包含衰减的也检测资金
                orig = prev_lines_map.get(title, {})
                logic_lines.append({
                    'title': title,
                    'related_sectors': orig.get('related_sectors', []),
                    'leader_stocks': orig.get('leader_stocks', []),
                    'sustainability_score': score,
                    'ferment_status': status,
                })

    # 2. 回退到当日收盘叙事
    if not logic_lines:
        narrative_f = os.path.join(TRACK_PATH, f'narrative_{date_str}.json')
        narrative_data = safe_json_load(narrative_f, {})
        if narrative_data:
            analysis = narrative_data.get('analysis', narrative_data)
            for nl in analysis.get('narrative_lines', []):
                logic_lines.append({
                    'title': nl.get('title', ''),
                    'related_sectors': nl.get('related_sectors', []),
                    'leader_stocks': nl.get('leader_stocks', []),
                    'sustainability_score': nl.get('sustainability_score', 0),
                    'ferment_status': nl.get('action_suggestion', ''),
                })

    return logic_lines


# ============================================================
# 2. 四渠道数据采集
# ============================================================

def channel_1_main_capital(ts_codes: list, sectors: list, date_str: str) -> dict:
    """
    渠道1: 主力资金
    - 板块级: blockflow_cache 中的板块净流入
    - 个股级: moneyflow 中目标股票的 net_mf_amount 合计
    """
    result = {
        'channel': '主力资金',
        'sector_net_inflow': 0,
        'stock_net_inflow': 0,
        'detail': '',
        'signal': 'NEUTRAL',
        'score': 50,
    }

    # [V17.3] KPL板块异动实时数据(优先于缓存文件)
    kpl_sector_inflow = 0
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            sa = _kpl.get_sector_anomaly()
            if sa and sa.get('list'):
                for item in sa['list']:
                    if isinstance(item, list) and len(item) >= 7:
                        name = str(item[1]) if len(item) > 1 else ''
                        for s in sectors:
                            if s in name or name in s:
                                net = float(item[6]) / 1e8 if item[6] else 0
                                kpl_sector_inflow += net
                                break
                if kpl_sector_inflow != 0:
                    log(f"    [KPL] 板块资金: {kpl_sector_inflow:+.1f}亿", module=MODULE)
            # [V17.4] 精选板块辅助验证
            sl = _kpl.get_sector_list()
            if sl and sl.get('list'):
                for item in sl['list']:
                    if isinstance(item, list) and len(item) >= 7:
                        name = str(item[1]) if len(item) > 1 else ''
                        for s in sectors:
                            if s in name or name in s:
                                pct = float(item[3]) if item[3] else 0
                                net = float(item[6]) / 1e8 if len(item) > 6 and item[6] else 0
                                if net > 0 and kpl_sector_inflow > 0:
                                    kpl_sector_inflow *= 1.1
                                    log(f"    [KPL] 精选板块交叉确认: {name} +{pct:.1f}% 净流入{net:.1f}亿", module=MODULE)
                                break
        except Exception:
            pass
    
    # 板块级资金(文件缓存,作为KPL的补充/验证)
    sector_inflow = kpl_sector_inflow  # KPL数据作为基础
    sector_hits = []
    for kind in ['industry', 'concept']:
        f = os.path.join(TRACK_PATH, f'blockflow_cache_{kind}.json')
        data = safe_json_load(f, {})
        if not data:
            continue
        flows = data.get('data', data.get('flows', []))
        if isinstance(flows, list):
            for item in flows:
                # blockflow_cache 来自东财，字段名: '行业', '净额'
                name = item.get('行业', item.get('name', item.get('sector', '')))
                for s in sectors:
                    if s in name or name in s:
                        net = item.get('净额', item.get('net_inflow', item.get('net_amount', 0)))
                        if isinstance(net, (int, float)):
                            sector_inflow += net
                            sector_hits.append(f"{name}:{net:.1f}亿")
                        break

    result['sector_net_inflow'] = round(sector_inflow, 2)

    # 个股级资金 (Tushare moneyflow)
    stock_inflow = 0
    if HAS_TUSHARE and ts_codes:
        try:
            for code in ts_codes[:30]:  # 最多查30只
                df = _ts_pro.moneyflow(ts_code=code, start_date=date_str, end_date=date_str,
                                       fields='ts_code,net_mf_amount')
                if df is not None and not df.empty:
                    net = df['net_mf_amount'].sum()
                    stock_inflow += net
        except:
            pass

    result['stock_net_inflow'] = round(stock_inflow, 2)

    # 评分 (blockflow '净额'单位=亿; Tushare moneyflow单位=万)
    total = sector_inflow + stock_inflow / 10000  # 统一为亿
    if total > 5:         # > 5亿
        result['score'] = 90
        result['signal'] = 'STRONG_BUY'
    elif total > 1:       # > 1亿
        result['score'] = 75
        result['signal'] = 'BUY'
    elif total > 0:
        result['score'] = 60
        result['signal'] = 'MILD_BUY'
    elif total > -1:
        result['score'] = 40
        result['signal'] = 'MILD_SELL'
    else:
        result['score'] = 20
        result['signal'] = 'STRONG_SELL'

    result['detail'] = f"板块流入{sector_inflow:.1f}亿 ({', '.join(sector_hits[:3])}); 个股流入{stock_inflow/10000:.1f}亿"

    return result


def channel_2_northbound(ts_codes: list, date_str: str) -> dict:
    """
    渠道2: 北向资金
    V14.3b: Tushare官方直连为准，向前回溯最近5个交易日
    moneyflow_hsgt 单位=万元, 需除以10000转为亿元
    AKShare已停更(2024-08后NaN)，仅作最后兜底且校验日期新鲜度
    """
    result = {
        'channel': '北向资金',
        'north_total': 0,
        'detail': '',
        'signal': 'NEUTRAL',
        'score': 50,
        'unavailable': False,
    }

    got_data = False

    # 1. Tushare 官方直连 (主路径，向前回溯5个交易日)
    if HAS_TUSHARE:
        try:
            # 计算5个交易日前的日期作为起点
            d = date_str
            for _ in range(5):
                d = _prev_trading_date(d)
            search_start = d
            df = _ts_pro.moneyflow_hsgt(start_date=search_start, end_date=date_str)
            if df is not None and not df.empty:
                # 按日期降序，取最新一条有效数据
                df = df.sort_values('trade_date', ascending=False)
                for _, row in df.iterrows():
                    north = row.get('north_money')
                    td = row.get('trade_date', '?')
                    if north is not None and not (isinstance(north, float) and north != north):
                        north_yi = round(float(north) / 10000, 2)
                        result['north_total'] = north_yi
                        result['detail'] = f"北向净流入{north_yi:.1f}亿 ({td})"
                        got_data = True
                        log(f"    tushare northbound: {td} = {north_yi:.1f}亿", module=MODULE)
                        break
        except Exception as e:
            log(f"    tushare northbound error: {e}", module=MODULE)

    # 2. relay akshare 北向 (最后兜底，校验数据新鲜度)
    if not got_data:
        try:
            import requests as _req
            resp = _req.get('http://127.0.0.1:5088/api/akshare/northbound?days=5', timeout=10)
            data = resp.json()
            if data.get('ok') and data.get('data'):
                records = data['data']
                for r in reversed(records):
                    net = r.get('当日成交净买额')
                    date_label = r.get('日期', '')
                    # 日期新鲜度校验：数据不能超过30天
                    if date_label:
                        try:
                            data_dt = datetime.datetime.strptime(str(date_label)[:10], '%Y-%m-%d')
                            today_dt = datetime.datetime.strptime(date_str, '%Y%m%d')
                            if (today_dt - data_dt).days > 30:
                                log(f"    akshare northbound 数据过旧({date_label})，丢弃", module=MODULE)
                                continue
                        except:
                            pass
                    if net is not None and not (isinstance(net, float) and net != net):
                        result['north_total'] = round(float(net), 2)
                        result['detail'] = f"北向净买入{net:.1f}亿 ({date_label})"
                        got_data = True
                        break
        except Exception as e:
            log(f"    relay northbound: {e}", module=MODULE)

    # 3. 如果都没数据 → 标记不可用，降权处理
    if not got_data:
        result['unavailable'] = True
        result['detail'] = '数据暂不可用(非交易日或接口不通)'
        result['score'] = 50
        result['signal'] = 'NEUTRAL'
        return result

    # 评分 (单位: 亿)
    north = result['north_total']
    if north > 100:
        result['score'] = 95
        result['signal'] = 'STRONG_BUY'
    elif north > 30:
        result['score'] = 80
        result['signal'] = 'BUY'
    elif north > 0:
        result['score'] = 60
        result['signal'] = 'MILD_BUY'
    elif north > -30:
        result['score'] = 40
        result['signal'] = 'MILD_SELL'
    else:
        result['score'] = 15
        result['signal'] = 'STRONG_SELL'

    return result


def channel_3_margin(ts_codes: list, date_str: str) -> dict:
    """
    渠道3: 融资余额
    - 目标股票的融资余额变化方向
    - rzye(融资余额) 上升 → 散户看多加杠杆
    """
    result = {
        'channel': '融资余额',
        'margin_change': 0,
        'stocks_increasing': 0,
        'stocks_decreasing': 0,
        'detail': '',
        'signal': 'NEUTRAL',
        'score': 50,
    }

    if not HAS_TUSHARE:
        result['detail'] = 'Tushare 不可用'
        return result

    prev = _prev_trading_date(date_str)
    total_change = 0
    increasing = 0
    decreasing = 0
    top_changes = []

    try:
        # V13.1b: 自动回退查找最近可用融资数据 (T+1延迟容错)
        df_today = None
        margin_date_used = date_str
        for delta in range(3):  # 最多回退3天
            try_date = _prev_n_date(date_str, delta)
            try:
                df_try = _ts_pro.margin_detail(trade_date=try_date, fields='ts_code,rzye')
                if df_try is not None and not df_try.empty:
                    df_today = df_try
                    margin_date_used = try_date
                    if delta > 0:
                        log(f"    融资数据T+{delta}: 使用{try_date}的数据", module='Capital')
                    break
            except:
                pass
        result['margin_date'] = margin_date_used

        prev_margin = _prev_trading_date(margin_date_used)
        df_prev = _ts_pro.margin_detail(trade_date=prev_margin, fields='ts_code,rzye')

        if df_today is not None and not df_today.empty and df_prev is not None and not df_prev.empty:
            today_map = dict(zip(df_today['ts_code'], df_today['rzye']))
            prev_map = dict(zip(df_prev['ts_code'], df_prev['rzye']))

            for code in ts_codes[:50]:
                t_rzye = today_map.get(code, 0) or 0
                p_rzye = prev_map.get(code, 0) or 0
                delta = t_rzye - p_rzye
                total_change += delta
                if delta > 0:
                    increasing += 1
                elif delta < 0:
                    decreasing += 1
                if abs(delta) > 5000000:  # > 500万
                    top_changes.append(f"{code}{'+'if delta>0 else ''}{delta/10000:.0f}万")
    except Exception as e:
        result['detail'] = f"数据获取失败: {str(e)[:50]}"
        return result

    result['margin_change'] = round(total_change, 2)
    result['stocks_increasing'] = increasing
    result['stocks_decreasing'] = decreasing

    # 评分
    if total_change > 50000000:     # > 5000万
        result['score'] = 85
        result['signal'] = 'STRONG_BUY'
    elif total_change > 10000000:   # > 1000万
        result['score'] = 70
        result['signal'] = 'BUY'
    elif total_change > 0:
        result['score'] = 55
        result['signal'] = 'MILD_BUY'
    elif total_change > -10000000:
        result['score'] = 40
        result['signal'] = 'MILD_SELL'
    else:
        result['score'] = 25
        result['signal'] = 'STRONG_SELL'

    result['detail'] = (f"融资余额变化{total_change/100000000:.2f}亿; "
                        f"增加{increasing}只 减少{decreasing}只")
    if top_changes:
        result['detail'] += f" ({', '.join(top_changes[:3])})"

    return result


def channel_4_sentiment(sectors: list, date_str: str) -> dict:
    """
    渠道4: 散户情绪
    - FinBERT 新闻情绪评分
    - 新闻密度 (相关新闻数量)
    """
    result = {
        'channel': '散户情绪',
        'sentiment_score': 0,
        'news_count': 0,
        'detail': '',
        'signal': 'NEUTRAL',
        'score': 50,
    }

    # FinBERT 情绪
    for ds in [date_str, _prev_trading_date(date_str)]:
        f = os.path.join(TRACK_PATH, f'news_sentiment_{ds}.json')
        data = safe_json_load(f, {})
        if data:
            items = data if isinstance(data, list) else data.get('items', data.get('results', []))
            if isinstance(items, list):
                related_scores = []
                for item in items:
                    title = item.get('title', item.get('stock', ''))
                    for s in sectors:
                        if s in title:
                            score = item.get('score', item.get('sentiment', 0))
                            if isinstance(score, (int, float)):
                                related_scores.append(score)
                            break
                if related_scores:
                    avg = sum(related_scores) / len(related_scores)
                    result['sentiment_score'] = round(avg, 3)
                    result['news_count'] = len(related_scores)
                    break

    # 新闻密度
    for ds in [date_str, _prev_trading_date(date_str)]:
        f = os.path.join(TRACK_PATH, f'news_brief_{ds}.json')
        data = safe_json_load(f, None)
        if data:
            items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
            if isinstance(items, list):
                count = 0
                for item in items:
                    title = item.get('title', '')
                    for s in sectors:
                        if s in title:
                            count += 1
                            break
                result['news_count'] = max(result['news_count'], count)
                break

    # 评分
    sent = result['sentiment_score']
    news = result['news_count']

    if sent > 0.3 and news >= 3:
        result['score'] = 85
        result['signal'] = 'STRONG_BUY'
    elif sent > 0.1 or news >= 5:
        result['score'] = 70
        result['signal'] = 'BUY'
    elif sent > -0.1:
        result['score'] = 50
        result['signal'] = 'NEUTRAL'
    elif sent > -0.3:
        result['score'] = 35
        result['signal'] = 'MILD_SELL'
    else:
        result['score'] = 20
        result['signal'] = 'STRONG_SELL'

    result['detail'] = f"情绪均分{sent:.3f}; 相关新闻{news}条"

    return result


# ============================================================
# 3. 合力评分汇总
# ============================================================

CONVERGENCE_LABELS = {
    (4, 4): ('🟢 强合力', '四渠道共振确认，高度可信'),
    (3, 4): ('🟡 中合力', '三渠道确认，可信度较高'),
    (3, 3): ('🟢 强合力', '三渠道全部确认，高度可信'),
    (2, 4): ('🟠 弱合力', '两渠道确认，需谨慎'),
    (2, 3): ('🟡 中合力', '三渠道中两个确认'),
    (1, 4): ('🔴 单渠道', '仅单渠道，可能是噪声'),
    (1, 3): ('🟠 弱合力', '三渠道中一个确认'),
    (0, 4): ('⚫ 无合力', '无渠道确认，不建议参与'),
    (0, 3): ('⚫ 无合力', '无渠道确认，不建议参与'),
    (0, 2): ('⚫ 无合力', '可用渠道不足，无法判断'),
}


def channel_5_kpl_emotion(date_str: str) -> dict:
    """
    [V17.3] 渠道5: KPL市场情绪（连板分布+赚钱效应+封板率）
    独立于前4个渠道，提供市场整体情绪面的量化信号
    """
    result = {
        'channel': 'KPL情绪',
        'score': 50,
        'signal': 'NEUTRAL',
        'detail': '',
        'unavailable': True,
    }
    
    if not KPL_OK:
        return result
    
    try:
        _kpl = _get_kpl()
        result['unavailable'] = False
        score = 50
        details = []
        
        # 1. 封板率
        em = _kpl.get_emotion_metrics()
        if em:
            seal = em.get('seal_rate', 50)
            if seal > 80:
                score += 20
                details.append(f"封板率{seal}%(极强)")
            elif seal > 60:
                score += 10
                details.append(f"封板率{seal}%(健康)")
            elif seal < 40:
                score -= 15
                details.append(f"封板率{seal}%(弱势)")
            else:
                details.append(f"封板率{seal}%")

        # [V17.4] 实时涨跌家数注入
        # API返回: {"info": [{"ztjs":"50","df_num":"2","strong":"58","lbgd":"6"}]}
        raw_sent = _kpl.get_market_sentiment()
        if raw_sent and raw_sent.get('info'):
            info = raw_sent['info']
            row = info[0] if isinstance(info, list) and info else info
            if isinstance(row, dict):
                strong = int(row.get('strong', 0) or 0)
                ztjs = int(row.get('ztjs', 0) or 0)
                df_num = int(row.get('df_num', 0) or 0)
                # strong=强势比例作为上涨比代理
                up_ratio = strong
                if up_ratio > 65:
                    score += 10
                    details.append(f"强势比{up_ratio}%(偏强)")
                elif up_ratio < 35:
                    score -= 15
                    details.append(f"强势比{up_ratio}%(⚠️弱势)")
                else:
                    details.append(f"强势比{up_ratio}%")
                details.append(f"涨停{ztjs}|跌停{df_num}")
                # tip情绪预警
                tip = raw_sent.get('tip', '')
                if '过高' in tip:
                    score -= 5
                    details.append("⚠️情绪过高")
        
        # 2. 连板分布
        lb = _kpl.get_lianban_distribution()
        if lb and lb.get('list'):
            details.append(f"连板数据OK")
        
        # 3. 赚钱效应 — 直接获取涨停数/强势/连板高度
        me = _kpl.get_money_effect()
        if me and me.get('info'):
            info = me['info'][0] if isinstance(me['info'], list) and me['info'] else me['info']
            if isinstance(info, dict):
                ztjs = int(info.get('ztjs', 0) or 0)   # 涨停家数
                strong = int(info.get('strong', 0) or 0)  # 强势比例
                lbgd = int(info.get('lbgd', 0) or 0)   # 连板高度
                df_num = int(info.get('df_num', 0) or 0)  # 跌幅家数
                
                # 涨停家数评分
                if ztjs > 60: score += 10
                elif ztjs > 40: score += 5
                elif ztjs < 15: score -= 10
                
                # 强势比例评分
                if strong > 50: score += 5
                elif strong < 20: score -= 10
                
                # 连板高度评分
                if lbgd >= 5: score += 5
                elif lbgd <= 2: score -= 5
                
                details.append(f"涨停{ztjs}家|强势{strong}|{lbgd}板高度|跌幅{df_num}家")
            
            # tip中的情绪指标
            tip = me.get('tip', '')
            if '过高' in tip:
                score -= 5
                details.append("⚠️情绪指标过高")
            elif '过低' in tip:
                score += 5
                details.append("↗情绪指标低位回暖")
        
        result['score'] = min(100, max(0, score))
        result['signal'] = 'BUY' if score > 65 else 'SELL' if score < 35 else 'NEUTRAL'
        result['detail'] = ' | '.join(details)
        
    except Exception as e:
        result['detail'] = f"KPL情绪获取失败: {e}"
    
    return result


def compute_convergence(channels: list) -> dict:
    """
    汇总四渠道评分，计算合力分数。
    
    合力分 = 可用渠道加权平均 × 渠道确认系数
    基础权重: 主力40% + 北向25% + 融资20% + 情绪15%
    不可用渠道的权重按比例重分配给可用渠道
    """
    base_weights = {
        '主力资金': 0.35,
        '北向资金': 0.20,
        '融资余额': 0.15,
        '散户情绪': 0.10,
        'KPL情绪': 0.20,   # [V17.3] 新增
    }

    # 区分可用/不可用渠道
    available = [ch for ch in channels if not ch.get('unavailable', False)]
    unavailable = [ch for ch in channels if ch.get('unavailable', False)]

    # 动态权重: 不可用渠道权重按比例分配给可用渠道
    avail_total_w = sum(base_weights.get(ch.get('channel', ''), 0.25) for ch in available)
    if avail_total_w > 0:
        weights = {ch.get('channel', ''): base_weights.get(ch.get('channel', ''), 0.25) / avail_total_w
                   for ch in available}
    else:
        weights = base_weights

    weighted_score = 0
    confirmed_count = 0
    total_channels = len(available)  # 只算可用渠道

    for ch in available:
        name = ch.get('channel', '')
        score = ch.get('score', 50)
        w = weights.get(name, 0.25)
        weighted_score += score * w

        # 得分 > 55 视为"确认"
        if score > 55:
            confirmed_count += 1

    # 渠道确认系数
    if confirmed_count >= 4:
        confirm_factor = 1.3
    elif confirmed_count >= 3:
        confirm_factor = 1.15
    elif confirmed_count >= 2:
        confirm_factor = 1.0
    elif confirmed_count >= 1:
        confirm_factor = 0.85
    else:
        confirm_factor = 0.6

    final_score = min(100, round(weighted_score * confirm_factor, 1))

    label_key = (min(confirmed_count, 4), total_channels)
    label, description = CONVERGENCE_LABELS.get(label_key, ('❓', '未知'))

    return {
        'convergence_score': final_score,
        'confirmed_channels': confirmed_count,
        'total_channels': total_channels,
        'label': label,
        'description': description,
        'weighted_base': round(weighted_score, 1),
        'confirm_factor': confirm_factor,
    }


# ============================================================
# 4. 主运行函数
# ============================================================

def run_capital_convergence(date_str: str = None, test_mode: bool = False) -> dict:
    """资金合力检测主入口"""
    today = date_str or get_today_str()
    log(f"💰 资金合力检测启动 | {today}", module=MODULE)

    # Step 1: 加载叙事逻辑线
    logic_lines = load_narrative_logic_lines(today)
    if not logic_lines:
        log("⚠️ 无活跃逻辑线，跳过", module=MODULE)
        return {}

    log(f"📊 检测 {len(logic_lines)} 条逻辑线", module=MODULE)

    # Step 2: 加载基础数据
    basic_cache = load_basic_cache()
    if not basic_cache:
        log_error("basic_cache 为空", module=MODULE)
        return {}

    # Step 3: 对每条逻辑线做四渠道检测
    convergence_results = []

    for ll in logic_lines:
        title = ll.get('title', '')
        sectors = ll.get('related_sectors', [])
        score = ll.get('sustainability_score', 0)

        log(f"\n🔍 逻辑线: {title}", module=MODULE)
        log(f"   板块: {', '.join(sectors)}", module=MODULE)

        # 找到目标股票
        ts_codes = get_stocks_for_sectors(sectors, basic_cache)
        log(f"   匹配个股: {len(ts_codes)} 只", module=MODULE)

        # 四渠道检测
        ch1 = channel_1_main_capital(ts_codes, sectors, today)
        log(f"   ① 主力: {ch1['signal']} ({ch1['score']}分) | {ch1['detail']}", module=MODULE)

        ch2 = channel_2_northbound(ts_codes, today)
        log(f"   ② 北向: {ch2['signal']} ({ch2['score']}分) | {ch2['detail']}", module=MODULE)

        ch3 = channel_3_margin(ts_codes, today)
        log(f"   ③ 融资: {ch3['signal']} ({ch3['score']}分) | {ch3['detail']}", module=MODULE)

        ch4 = channel_4_sentiment(sectors, today)
        
        # [V17.3] 第5渠道: KPL市场情绪
        ch5 = channel_5_kpl_emotion(today)
        log(f"  📊 渠道5 {ch5['channel']}: {ch5['score']}分 {ch5['signal']} | {ch5['detail']}", module=MODULE)
        log(f"   ④ 情绪: {ch4['signal']} ({ch4['score']}分) | {ch4['detail']}", module=MODULE)

        channels = [ch1, ch2, ch3, ch4, ch5]  # [V17.3] 新增KPL情绪渠道
        conv = compute_convergence(channels)

        log(f"   ⚡ 合力: {conv['label']} | {conv['convergence_score']}分 "
            f"({conv['confirmed_channels']}/{conv['total_channels']}渠道确认)", module=MODULE)

        convergence_results.append({
            'logic_line': title,
            'related_sectors': sectors,
            'sustainability_score': score,
            'ferment_status': ll.get('ferment_status', ''),
            'channels': {ch['channel']: {
                'score': ch['score'],
                'signal': ch['signal'],
                'detail': ch['detail'],
                'unavailable': ch.get('unavailable', False),
            } for ch in channels},
            'convergence': conv,
        })

    # Step 4: 按合力分排序
    convergence_results.sort(key=lambda x: x['convergence']['convergence_score'], reverse=True)

    # Step 5: 保存
    output = {
        'date': today,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'results': convergence_results,
    }

    out_file = os.path.join(TRACK_PATH, f'capital_convergence_{today}.json')
    safe_json_save(out_file, output)
    log(f"\n💾 保存: {out_file}", module=MODULE)

    # Step 6: 推送
    if convergence_results:
        push_text = format_push(convergence_results)
        title_str = f"💰 资金合力检测 | {len(convergence_results)}条逻辑线"
        if not test_mode:
            # [V23.1精简] 资金合力降为仅日志，数据汇入晚间战报
            log(f"📊 {title_str}\n{push_text}", module=MODULE)
        else:
            log(f"[TEST] 推送:\n{title_str}\n{push_text}", module=MODULE)

    log(f"✅ 资金合力检测完成", module=MODULE)
    return output


# ============================================================
# 5. 推送格式化
# ============================================================

def format_push(results: list) -> str:
    lines = []
    for r in results:
        conv = r.get('convergence', {})
        label = conv.get('label', '❓')
        score = conv.get('convergence_score', 0)
        confirmed = conv.get('confirmed_channels', 0)
        total = conv.get('total_channels', 4)

        lines.append(f"{label} **{r.get('logic_line', '')}** — 合力 {score:.0f}分 ({confirmed}/{total})")

        for ch_name, ch_data in r.get('channels', {}).items():
            icon = '⬜' if ch_data.get('unavailable') else ('✅' if ch_data['score'] > 55 else '❌' if ch_data['score'] < 45 else '➖')
            lines.append(f"  {icon} {ch_name}: {ch_data['score']}分 | {ch_data['detail']}")
        lines.append('')

    return '\n'.join(lines)


# ============================================================
# 6. Brain 上下文接口
# ============================================================

def get_capital_convergence_context(date_str: str = None) -> str:
    """供 yoga_brain_v3.py 调用"""
    ds = date_str or get_today_str()
    f = os.path.join(TRACK_PATH, f'capital_convergence_{ds}.json')
    data = safe_json_load(f, {})
    if not data or not data.get('results'):
        return ''

    lines = ['【P12 资金合力检测】']
    for r in data.get('results', []):
        conv = r.get('convergence', {})
        label = conv.get('label', '')
        score = conv.get('convergence_score', 0)
        confirmed = conv.get('confirmed_channels', 0)

        status = '可信' if confirmed >= 3 else '待验证' if confirmed >= 2 else '弱'
        lines.append(
            f"  {label} {r.get('logic_line', '')} | "
            f"合力{score:.0f}分 {confirmed}/4渠道确认 → 叙事{status}"
        )

        # 关键渠道信号
        for ch_name, ch_data in r.get('channels', {}).items():
            if ch_data['score'] >= 70 or ch_data['score'] <= 30:
                icon = '🔺' if ch_data['score'] >= 70 else '🔻'
                lines.append(f"    {icon} {ch_name}: {ch_data['detail'][:60]}")

    return '\n'.join(lines)


# ============================================================
# 7. CLI 入口
# ============================================================

if __name__ == '__main__':
    test = '--test' in sys.argv
    date = None
    for arg in sys.argv[1:]:
        if arg.isdigit() and len(arg) == 8:
            date = arg
            break

    result = run_capital_convergence(date_str=date, test_mode=test)
    if result and result.get('results'):
        print(f"\n{'='*60}")
        print(f"💰 资金合力检测完成 | {len(result['results'])}条逻辑线")
        for r in result['results']:
            conv = r['convergence']
            print(f"\n  {conv['label']} {r['logic_line']} — {conv['convergence_score']:.0f}分")
            for ch_name, ch_data in r.get('channels', {}).items():
                icon = '✅' if ch_data['score'] > 55 else '❌'
                print(f"    {icon} {ch_name}: {ch_data['score']}分 | {ch_data['detail']}")
