#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 P9 — 逻辑线选股推荐引擎 (jaeger_logic_screener.py)
============================================================
YOGA V13.1 新增模块

功能：
  1. 读取当前活跃叙事（晨间发酵推演 or 收盘叙事）
  2. 对可操作逻辑线（持续性≥5 且非假主线），自动筛选匹配行业的优质个股
  3. 多维评分：技术(40%) + 资金(30%) + 基本面(20%) + 板块匹配度(10%)
  4. 每条逻辑线输出 Top3~5 推荐
  5. 产出 logic_picks_YYYYMMDD.json + 企微推送

调度时间：08:13（P8之后）、19:15（收盘叙事之后）
依赖：jaeger_core, basic_cache.csv, Tushare daily 数据
特点：纯规则筛选，无 LLM 调用，零额外 API 成本
============================================================
"""

import os
import sys
import json
import csv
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
    def safe_json_save(f, d, **kw):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw): log(f"PUSH: {t}")
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def get_config(k, d=None): return d

# Tushare 导入（可选，用于拉取近期行情）
HAS_TUSHARE = False
try:
    import tushare as ts
    cfg_file = os.path.join(BASE_PATH, 'config.json')
    if os.path.exists(cfg_file):
        with open(cfg_file) as f:
            _cfg = json.load(f)
        ts.set_token(_cfg.get('tushare_token', ''))
        _ts_pro = ts.pro_api(_cfg.get('tushare_token', ''))
        # [V14.1-fix] 官方token直连不需要覆盖URL # _ts_pro._DataApi__http_url = _cfg.get('tushare_url', '')
        HAS_TUSHARE = True
except:
    pass

MODULE = 'LogicScreener'


# ============================================================
# 1. 逻辑线 → 板块映射（硬编码 + LLM 兜底）
# ============================================================

LOGIC_SECTOR_MAP = {
    # ─── 能源 / 资源 ───
    '油气':     ['石油开采', '油服工程', '天然气', '油气装备', '页岩气', '石油石化', '油田服务', '炼化及贸'],
    '油服':     ['油服工程', '油田服务', '油气装备'],
    '石油':     ['石油开采', '石油石化', '油服工程', '炼化及贸'],
    '煤炭':     ['煤炭开采', '焦煤加工', '煤化工'],
    '黄金':     ['贵金属', '黄金', '金属非金属新材料'],
    '有色':     ['有色金属', '工业金属', '稀有金属', '小金属'],
    '锂':       ['锂电池', '锂矿', '电池化学品'],
    '稀土':     ['稀有金属', '稀土', '磁性材料'],

    # ─── 电力 / 新能源 ───
    '电网':     ['电网设备', '输配电气', '特高压', '智能电网', '电力'],
    '电力':     ['火电', '水电', '核电', '新能源发电', '电力'],
    '光伏':     ['光伏设备', '光伏建筑', '硅料硅片', '逆变器', '太阳能'],
    '风电':     ['风电设备', '风电', '风力发电'],
    '储能':     ['储能', '电池', '氢能源'],
    '核电':     ['核电', '核能', '核电设备'],

    # ─── 科技 ───
    '半导体':   ['芯片', '半导体设备', '第三代半导体', 'EDA', '半导体', '集成电路'],
    'AI':       ['人工智能', 'AI应用', '算力', '大模型', '机器人', 'CPO'],
    '算力':     ['算力', '服务器', '光模块', 'CPO', '液冷'],
    '机器人':   ['机器人', '减速器', '传感器', '工业自动化'],
    '消费电子': ['消费电子', '苹果产业链', '折叠屏', '面板'],
    '软件':     ['软件服务', '信创', '国产软件', '网络安全'],
    '通信':     ['通信设备', '5G', '光通信', '卫星导航'],

    # ─── 医药 ───
    '医药':     ['化学制药', '中药', '医药商业', '生物制品', '医疗器械', '医疗服务'],
    '中药':     ['中药', '中药Ⅱ'],
    '创新药':   ['创新药', '化学制药', '生物制品', 'CXO'],
    '医疗器械': ['医疗器械', '体外诊断', '医疗设备'],

    # ─── 军工 ───
    '军工':     ['航空装备', '航天装备', '军工电子', '船舶', '国防军工'],
    '航空':     ['航空装备', '飞机制造', '航空发动机'],
    '船舶':     ['船舶', '航运'],

    # ─── 新能源车 ───
    '新能源车': ['锂电池', '汽车零部件', '充电桩', '电驱动', '新能源汽车'],
    '汽车':     ['汽车零部件', '乘用车', '汽车服务', '商用车'],
    '充电桩':   ['充电桩', '新能源汽车'],

    # ─── 消费 ───
    '白酒':     ['白酒', '酿酒', '食品饮料'],
    '食品':     ['食品加工', '预制菜', '乳品', '食品饮料'],
    '家电':     ['白色家电', '小家电', '家电'],
    '旅游':     ['旅游', '酒店餐饮', '免税'],

    # ─── 金融 / 地产 ───
    '银行':     ['银行', '国有银行', '股份制银行'],
    '证券':     ['证券', '券商', '保险'],
    '地产':     ['全国地产', '区域地产', '房地产开发'],

    # ─── 基建 / 周期 ───
    '基建':     ['基建', '水泥', '钢铁', '建筑材料'],
    '钢铁':     ['钢铁', '特钢'],
    '化工':     ['化工', '化学原料', '化学制品', '农药', '化肥'],
    '农业':     ['农业', '种业', '养殖', '饲料'],

    # ─── 其它热门 ───
    '数据要素': ['数据要素', '大数据', '云计算', '数字经济'],
    '低空经济': ['低空经济', '通用航空', '无人机'],
    '华为':     ['华为概念', '鸿蒙', '华为汽车'],
    '国企改革': ['国企改革', '央企重组'],
}

# 反向索引：行业名 → 关键词列表（用于匹配叙事标题）
_INDUSTRY_KEYWORDS = {}
for kw, sectors in LOGIC_SECTOR_MAP.items():
    for s in sectors:
        if s not in _INDUSTRY_KEYWORDS:
            _INDUSTRY_KEYWORDS[s] = []
        _INDUSTRY_KEYWORDS[s].append(kw)


def match_sectors_for_logic(logic_title: str, related_sectors: list) -> list:
    """
    根据逻辑线标题和相关板块，匹配 basic_cache 中的行业名。
    
    策略：
    1. 直接使用叙事报告中的 related_sectors
    2. 通过 LOGIC_SECTOR_MAP 关键词匹配扩展
    3. 合并去重
    """
    matched = set()
    
    # 直接用叙事给出的 related_sectors
    for s in related_sectors:
        matched.add(s)
    
    # 关键词匹配扩展
    title_lower = logic_title.lower()
    for keyword, sectors in LOGIC_SECTOR_MAP.items():
        if keyword in title_lower:
            matched.update(sectors)
    
    return list(matched)


# ============================================================
# 2. 加载基础数据
# ============================================================

def load_basic_cache() -> list:
    """加载 basic_cache.csv 全市场股票基础数据"""
    cache_file = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(cache_file):
        log_error(f"basic_cache.csv 不存在: {cache_file}", module=MODULE)
        return []
    
    stocks = []
    try:
        with open(cache_file, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                stocks.append(row)
    except Exception as e:
        log_error(f"读取 basic_cache 失败: {e}", module=MODULE)
        return []
    
    log(f"📦 basic_cache: {len(stocks)} 只股票", module=MODULE)
    return stocks


def filter_universe(stocks: list) -> list:
    """基础筛选：排除 ST / 新股 / 北交所 / 低流动性"""
    filtered = []
    for s in stocks:
        name = s.get('name', '')
        ts_code = s.get('ts_code', '')
        
        # 排除 ST
        if 'ST' in name or 'st' in name:
            continue
        # 排除北交所
        if ts_code.endswith('.BJ') or ts_code.startswith('8') or ts_code.startswith('4'):
            continue
        # 排除低价 / 低市值
        try:
            circ_mv = float(s.get('circ_mv', 0))
            if circ_mv < 3000000:  # 30亿（单位：万元）
                continue
        except:
            continue
        
        filtered.append(s)
    
    return filtered


def load_sector_fund_flow(date_str: str) -> dict:
    """加载板块资金流数据"""
    result = {}
    for kind in ['concept', 'industry']:
        f = os.path.join(TRACK_PATH, f'blockflow_cache_{kind}.json')
        data = safe_json_load(f, None)
        if data and isinstance(data, dict):
            flows = data.get('data', data.get('flows', []))
            if isinstance(flows, list):
                for item in flows:
                    sector_name = item.get('name', item.get('sector', ''))
                    if sector_name:
                        result[sector_name] = {
                            'change_pct': item.get('change_pct', item.get('pct_change', 0)),
                            'net_inflow': item.get('net_inflow', item.get('net_amount', 0)),
                        }
    log(f"💰 板块资金流: {len(result)} 个板块", module=MODULE)
    return result


def load_recent_daily(ts_codes: list, days: int = 20) -> dict:
    """
    通过 Tushare 拉取近 N 日日K线数据。
    返回 {ts_code: [{'close':..., 'vol':..., 'pct_chg':..., 'amount':...}, ...]}
    """
    if not HAS_TUSHARE or not ts_codes:
        return {}
    
    result = {}
    # 计算起始日期
    end_dt = datetime.datetime.now()
    start_dt = end_dt - datetime.timedelta(days=days + 15)  # 多拉一些防止节假日
    start_str = start_dt.strftime('%Y%m%d')
    end_str = end_dt.strftime('%Y%m%d')
    
    # 分批拉取（每批最多20只，避免超时）
    batch_size = 20
    for i in range(0, len(ts_codes), batch_size):
        batch = ts_codes[i:i+batch_size]
        for code in batch:
            try:
                df = _ts_pro.daily(ts_code=code, start_date=start_str, end_date=end_str,
                                   fields='trade_date,close,vol,amount,pct_chg,turnover_rate')
                if df is not None and not df.empty:
                    records = df.sort_values('trade_date').tail(days).to_dict('records')
                    result[code] = records
            except Exception as e:
                pass  # 静默失败，不中断整体流程
    
    log(f"📈 日K数据: {len(result)}/{len(ts_codes)} 只成功", module=MODULE)
    return result


# ============================================================
# 3. 多维评分
# ============================================================

def score_stock(stock: dict, daily_data: list, sector_fund: dict,
                target_sectors: list) -> dict:
    """
    综合评分 = 技术(40%) + 资金(30%) + 基本面(20%) + 板块匹配(10%)
    """
    scores = {
        'technical': 0,
        'capital': 0,
        'fundamental': 0,
        'sector_match': 0,
        'total': 0,
        'details': {},
    }
    
    industry = stock.get('industry', '')
    
    # ── 技术面评分 (满分100) ──
    tech = 0
    if daily_data and len(daily_data) >= 5:
        recent = daily_data[-5:]
        
        # 近5日涨幅（适度为佳, 0~15%最好, >30%过热）
        pct_5d = sum(d.get('pct_chg', 0) for d in recent)
        if pct_5d > 30:
            tech -= 20  # 过热扣分
            scores['details']['5d_hot'] = True
        elif 5 <= pct_5d <= 20:
            tech += 30  # 适度上涨加分
        elif 0 <= pct_5d < 5:
            tech += 20  # 温和启动
        elif pct_5d < -10:
            tech -= 10  # 下跌中
        scores['details']['pct_5d'] = round(pct_5d, 2)
        
        # 量比（近5日均量 vs 近20日均量）
        if len(daily_data) >= 10:
            vol_5 = sum(d.get('vol', 0) for d in daily_data[-5:]) / 5
            vol_20 = sum(d.get('vol', 0) for d in daily_data[-min(20, len(daily_data)):]) / min(20, len(daily_data))
            if vol_20 > 0:
                vol_ratio = vol_5 / vol_20
                if vol_ratio >= 1.5:
                    tech += 25  # 明显放量
                elif vol_ratio >= 1.2:
                    tech += 15  # 温和放量
                elif vol_ratio < 0.7:
                    tech -= 10  # 缩量
                scores['details']['vol_ratio'] = round(vol_ratio, 2)
        
        # 均线方向（简易版：5日均线 vs 20日均线）
        if len(daily_data) >= 20:
            ma5 = sum(d.get('close', 0) for d in daily_data[-5:]) / 5
            ma20 = sum(d.get('close', 0) for d in daily_data[-20:]) / 20
            if ma5 > ma20:
                tech += 20  # 多头排列
                scores['details']['ma_bullish'] = True
            else:
                tech -= 5
        
        # 换手率（适中为佳）
        last_turnover = recent[-1].get('turnover_rate', 0) or 0
        if 3 <= last_turnover <= 15:
            tech += 15  # 适中换手
        elif last_turnover > 25:
            tech -= 10  # 过热
        scores['details']['turnover'] = round(last_turnover, 2)
        
        # 排除连续跌停
        if all(d.get('pct_chg', 0) < -9.5 for d in recent[-2:]):
            tech -= 50  # 连续跌停重大扣分
    
    scores['technical'] = max(0, min(100, tech + 50))  # 基准50分
    
    # ── 资金面评分 (满分100) ──
    cap = 50  # 基准
    # 检查该行业在板块资金流中的表现
    for sector_name, flow in sector_fund.items():
        if industry and industry in sector_name:
            net = flow.get('net_inflow', 0)
            if isinstance(net, (int, float)):
                if net > 0:
                    cap += 25
                elif net < -5000:
                    cap -= 15
            pct = flow.get('change_pct', 0)
            if isinstance(pct, (int, float)) and pct > 3:
                cap += 15
            break
    
    # 个股成交额
    if daily_data and len(daily_data) >= 1:
        last_amount = daily_data[-1].get('amount', 0) or 0
        if last_amount > 100000:   # >10亿（单位：千元）
            cap += 10
        elif last_amount < 30000:  # <3000万
            cap -= 20
    
    scores['capital'] = max(0, min(100, cap))
    
    # ── 基本面评分 (满分100) ──
    fund = 50  # 基准
    try:
        pe = float(stock.get('pe', 0) or 0)
        pb = float(stock.get('pb', 0) or 0)
        circ_mv = float(stock.get('circ_mv', 0) or 0)
        
        # PE 适中 (10~50)
        if 0 < pe <= 30:
            fund += 20
        elif 30 < pe <= 60:
            fund += 10
        elif pe > 100 or pe < 0:
            fund -= 10
        
        # PB 适中 (1~5)
        if 0 < pb <= 3:
            fund += 15
        elif pb > 10:
            fund -= 10
        
        # 市值（中盘优先: 50~500亿）
        mv_yi = circ_mv / 10000  # 转亿
        if 50 <= mv_yi <= 500:
            fund += 15
        elif mv_yi > 1000:
            fund += 5   # 大盘弹性差
        
    except:
        pass
    
    scores['fundamental'] = max(0, min(100, fund))
    
    # ── 板块匹配度评分 (满分100) ──
    match_score = 0
    if industry:
        # 精确匹配目标板块列表
        for target in target_sectors:
            if target in industry or industry in target:
                match_score = 100
                break
        if match_score == 0:
            # 模糊匹配
            for target in target_sectors:
                if any(kw in industry for kw in target[:2]):
                    match_score = 60
                    break
    
    scores['sector_match'] = match_score
    
    # ── 综合分 ──
    scores['total'] = round(
        scores['technical'] * 0.40 +
        scores['capital'] * 0.30 +
        scores['fundamental'] * 0.20 +
        scores['sector_match'] * 0.10,
        1
    )
    
    return scores


# ============================================================
# 4. 主筛选逻辑
# ============================================================

def screen_for_logic_line(logic_line: dict, all_stocks: list,
                           daily_cache: dict, sector_fund: dict,
                           max_picks: int = 5) -> list:
    """对单条逻辑线进行选股筛选"""
    
    title = logic_line.get('title', '')
    related_sectors = logic_line.get('related_sectors', [])
    leader_stocks = logic_line.get('leader_stocks', [])
    
    # Step 1: 匹配目标板块
    target_sectors = match_sectors_for_logic(title, related_sectors)
    if not target_sectors:
        log(f"  ⚠️ 无法匹配板块: {title}", module=MODULE)
        return []
    
    log(f"  🔍 目标板块: {', '.join(target_sectors[:8])}", module=MODULE)
    
    # Step 2: 筛选匹配行业的股票
    candidates = []
    for s in all_stocks:
        industry = s.get('industry', '')
        if not industry:
            continue
        # 检查是否在目标板块中
        matched = False
        for target in target_sectors:
            if target in industry or industry in target:
                matched = True
                break
        if matched:
            candidates.append(s)
    
    log(f"  📊 行业匹配: {len(candidates)} 只候选", module=MODULE)
    
    if not candidates:
        return []
    
    # Step 3: 拉取近期行情（如果还没有在缓存中）
    need_daily = [s['ts_code'] for s in candidates if s['ts_code'] not in daily_cache]
    if need_daily and HAS_TUSHARE:
        new_daily = load_recent_daily(need_daily[:50], days=20)  # 最多拉50只
        daily_cache.update(new_daily)
    
    # Step 4: 评分
    scored = []
    # 提取龙头代码（排除龙头，它们已经涨过了）
    leader_codes = set()
    for ls in leader_stocks:
        # "贝肯能源(002828)" → "002828"
        import re as _re
        m = _re.search(r'\((\d{6})\)', ls)
        if m:
            code6 = m.group(1)
            leader_codes.add(code6)
    
    for s in candidates:
        ts_code = s.get('ts_code', '')
        code6 = ts_code.split('.')[0]
        
        # 排除龙头（已大幅拉升）
        if code6 in leader_codes:
            continue
        
        daily = daily_cache.get(ts_code, [])
        score_result = score_stock(s, daily, sector_fund, target_sectors)
        
        # 排除过热（近5日涨幅>30%）
        if score_result.get('details', {}).get('5d_hot'):
            continue
        
        # 排除板块不匹配
        if score_result['sector_match'] < 50:
            continue
        
        scored.append({
            'ts_code': ts_code,
            'name': s.get('name', ''),
            'industry': s.get('industry', ''),
            'score': score_result['total'],
            'score_detail': {
                'technical': score_result['technical'],
                'capital': score_result['capital'],
                'fundamental': score_result['fundamental'],
                'sector_match': score_result['sector_match'],
            },
            'pct_5d': score_result.get('details', {}).get('pct_5d', 0),
            'vol_ratio': score_result.get('details', {}).get('vol_ratio', 0),
            'turnover': score_result.get('details', {}).get('turnover', 0),
            'circ_mv_yi': round(float(s.get('circ_mv', 0) or 0) / 10000, 1),
            'pe': s.get('pe', ''),
            'pb': s.get('pb', ''),
        })
    
    # Step 5: 排序取 Top N
    scored.sort(key=lambda x: x['score'], reverse=True)
    picks = scored[:max_picks]
    
    log(f"  🏆 筛选结果: {len(picks)}/{len(scored)} 只", module=MODULE)
    return picks


# ============================================================
# 5. Brain 上下文接口
# ============================================================

def get_logic_picks_context(date_str: str = None) -> str:
    """
    供 yoga_brain_v3.py 调用，注入 prompt。
    读取 logic_picks_YYYYMMDD.json 返回简洁摘要。
    """
    ds = date_str or get_today_str()
    f = os.path.join(TRACK_PATH, f'logic_picks_{ds}.json')
    data = safe_json_load(f, {})
    if not data or not data.get('logic_picks'):
        return ''
    
    lines = ['【P9 逻辑线选股推荐】']
    
    for lp in data.get('logic_picks', []):
        logic = lp.get('logic_line', '')
        status = lp.get('ferment_status', lp.get('action', ''))
        lines.append(f"  逻辑线: {logic} | {status}")
        
        for pick in lp.get('picks', [])[:3]:
            lines.append(
                f"    📌 {pick.get('name', '')}({pick.get('ts_code', '')}) "
                f"综合分={pick.get('score', 0)} "
                f"5日涨幅={pick.get('pct_5d', 0):.1f}% "
                f"量比={pick.get('vol_ratio', 0):.1f} "
                f"市值={pick.get('circ_mv_yi', 0)}亿"
            )
    
    return '\n'.join(lines)


# ============================================================
# 6. 企微推送
# ============================================================

def format_push(result: dict) -> str:
    """格式化企微推送"""
    lines = []
    
    for lp in result.get('logic_picks', []):
        logic = lp.get('logic_line', '')
        status = lp.get('ferment_status', lp.get('action', ''))
        score_val = lp.get('sustainability_score', '')
        
        lines.append(f"**{logic}** {status}")
        if score_val:
            lines.append(f"持续性: {score_val}/10")
        
        for i, pick in enumerate(lp.get('picks', [])[:5], 1):
            name = pick.get('name', '')
            code = pick.get('ts_code', '').split('.')[0]
            score = pick.get('score', 0)
            pct = pick.get('pct_5d', 0)
            mv = pick.get('circ_mv_yi', 0)
            vol = pick.get('vol_ratio', 0)
            
            lines.append(
                f"  {i}. {name}({code}) "
                f"评{score:.0f} | 5日{pct:+.1f}% | "
                f"量比{vol:.1f} | {mv}亿"
            )
        lines.append('')
    
    return '\n'.join(lines)


# ============================================================
# 7. 主运行函数
# ============================================================

def run_logic_screen(date_str: str = None, test_mode: bool = False,
                      source: str = 'auto') -> dict:
    """
    逻辑线选股推荐主入口。
    
    Args:
        date_str: 日期字符串
        test_mode: 测试模式
        source: 叙事来源
            'auto' - 优先晨间发酵，其次收盘叙事
            'morning' - 仅晨间发酵
            'evening' - 仅收盘叙事
    
    Returns:
        推荐结果 dict
    """
    today = date_str or get_today_str()
    log(f"🎯 逻辑线选股推荐启动 | {today} | source={source}", module=MODULE)
    
    # Step 1: 加载叙事数据
    logic_lines = []
    narrative_source = ''
    
    # 尝试晨间发酵推演
    if source in ('auto', 'morning'):
        morning_f = os.path.join(TRACK_PATH, f'morning_narrative_{today}.json')
        morning_data = safe_json_load(morning_f, {})
        if morning_data and morning_data.get('fermentation'):
            narrative_source = 'morning_ferment'
            # 从发酵推演提取活跃逻辑线
            prev_date = morning_data.get('base_narrative_date', '')
            prev_narrative = safe_json_load(
                os.path.join(TRACK_PATH, f'narrative_{prev_date}.json'), {}
            )
            prev_analysis = prev_narrative.get('analysis', prev_narrative)
            prev_lines = {nl.get('title', ''): nl for nl in prev_analysis.get('narrative_lines', [])}
            
            for f_item in morning_data.get('fermentation', []):
                status = f_item.get('ferment_status', '')
                updated_score = f_item.get('updated_score', 0)
                title = f_item.get('logic_line', '')
                
                # 只选可操作的逻辑线（发酵中 + 持续性≥5）
                if status in ('加速发酵', '继续发酵') and updated_score >= 5:
                    # 合并原始逻辑线的详细数据
                    orig = prev_lines.get(title, {})
                    logic_lines.append({
                        **orig,
                        'title': title,
                        'sustainability_score': updated_score,
                        'ferment_status': status,
                        'action_suggestion': f'{status} ({updated_score}/10)',
                    })
            
            # 新逻辑线
            for nl in morning_data.get('new_logic_lines', []):
                if nl.get('initial_score', 0) >= 5:
                    logic_lines.append({
                        'title': nl.get('logic_line', ''),
                        'related_sectors': nl.get('related_sectors', []),
                        'leader_stocks': [],
                        'sustainability_score': nl.get('initial_score', 5),
                        'ferment_status': '新逻辑',
                        'action_suggestion': f"新逻辑 ({nl.get('initial_score', 5)}/10)",
                    })
            
            log(f"📊 晨间发酵数据: {len(logic_lines)} 条可操作逻辑线", module=MODULE)
    
    # 回退到收盘叙事
    if not logic_lines and source in ('auto', 'evening'):
        # 尝试今日叙事，然后前日叙事
        for ds in [today, _prev_trading_date(today) if hasattr(sys.modules[__name__], '_prev_trading_date') else today]:
            narrative_f = os.path.join(TRACK_PATH, f'narrative_{ds}.json')
            narrative_data = safe_json_load(narrative_f, {})
            if narrative_data:
                narrative_source = f'narrative_{ds}'
                analysis = narrative_data.get('analysis', narrative_data)
                for nl in analysis.get('narrative_lines', []):
                    score = nl.get('sustainability_score', 0)
                    is_fake = nl.get('is_institutional_play', False)
                    # 可操作: 持续性≥5 且非假主线
                    if score >= 5 and not is_fake:
                        logic_lines.append({
                            **nl,
                            'ferment_status': nl.get('action_suggestion', '').split('|')[0].strip(),
                        })
                if logic_lines:
                    log(f"📊 收盘叙事数据({ds}): {len(logic_lines)} 条可操作逻辑线", module=MODULE)
                    break
    
    if not logic_lines:
        log("⚠️ 无可操作逻辑线，跳过选股", module=MODULE)
        return {}
    
    # Step 2: 加载基础数据
    all_stocks = filter_universe(load_basic_cache())
    if not all_stocks:
        log_error("basic_cache 为空", module=MODULE)
        return {}
    
    sector_fund = load_sector_fund_flow(today)
    daily_cache = {}
    
    # Step 3: 对每条逻辑线筛选
    logic_picks = []
    for ll in logic_lines:
        title = ll.get('title', '')
        log(f"\n🔍 筛选逻辑线: {title}", module=MODULE)
        
        picks = screen_for_logic_line(ll, all_stocks, daily_cache, sector_fund, max_picks=5)
        
        if picks:
            logic_picks.append({
                'logic_line': title,
                'sustainability_score': ll.get('sustainability_score', 0),
                'ferment_status': ll.get('ferment_status', ''),
                'action': ll.get('action_suggestion', ''),
                'related_sectors': ll.get('related_sectors', []),
                'picks': picks,
            })
    
    # Step 4: 保存结果
    output = {
        'date': today,
        'source': narrative_source,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'logic_picks': logic_picks,
        'total_picks': sum(len(lp['picks']) for lp in logic_picks),
    }
    
    out_file = os.path.join(TRACK_PATH, f'logic_picks_{today}.json')
    safe_json_save(out_file, output)
    log(f"\n💾 保存: {out_file}", module=MODULE)
    
    # Step 5: 企微推送
    if logic_picks and not test_mode:
        push_text = format_push(output)
        total = output['total_picks']
        title = f"🎯 逻辑线推荐 | {len(logic_picks)}条线 {total}只票"
        push_wechat(title, push_text, module=MODULE)
    elif logic_picks and test_mode:
        push_text = format_push(output)
        log(f"[TEST] 推送内容:\n{push_text}", module=MODULE)
    
    log(f"✅ 逻辑线选股完成 | {len(logic_picks)}条线 {output['total_picks']}只推荐", module=MODULE)
    return output


def _prev_trading_date(today_str: str) -> str:
    """获取前一个交易日"""
    dt = datetime.datetime.strptime(today_str, '%Y%m%d')
    delta = 1
    prev = dt - datetime.timedelta(days=delta)
    while prev.weekday() >= 5:
        delta += 1
        prev = dt - datetime.timedelta(days=delta)
    return prev.strftime('%Y%m%d')


# ============================================================
# 8. CLI 入口
# ============================================================

if __name__ == '__main__':
    test = '--test' in sys.argv
    source = 'auto'
    if '--morning' in sys.argv:
        source = 'morning'
    elif '--evening' in sys.argv:
        source = 'evening'
    
    date = None
    for arg in sys.argv[1:]:
        if arg.isdigit() and len(arg) == 8:
            date = arg
            break
    
    result = run_logic_screen(date_str=date, test_mode=test, source=source)
    if result and result.get('logic_picks'):
        print(f"\n{'='*60}")
        print(f"🎯 推荐结果 | {len(result['logic_picks'])}条逻辑线 {result['total_picks']}只票")
        for lp in result['logic_picks']:
            print(f"\n  📌 {lp['logic_line']} ({lp.get('ferment_status', '')})")
            for i, p in enumerate(lp['picks'], 1):
                print(f"    {i}. {p['name']}({p['ts_code']}) "
                      f"评分={p['score']:.0f} "
                      f"5日={p.get('pct_5d', 0):+.1f}% "
                      f"量比={p.get('vol_ratio', 0):.1f} "
                      f"市值={p.get('circ_mv_yi', 0)}亿")
    else:
        print("⚠️ 无推荐结果")
