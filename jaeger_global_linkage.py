#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🌐 jaeger_global_linkage.py — 全球联动信号引擎 V1.0
============================================================
核心逻辑:
  通道1: 美股三大指数隔夜涨跌 → 映射A股受影响板块
  通道2: 新闻语义分析 → AI识别受益/受损板块
  通道3: 美元汇率变动 → 影响资源/出口板块

输出:
  → track/global_linkage_YYYYMMDD.json    联动信号
  → 注入 Brain prompt (通过 yoga_loader)
  → 企微推送联动预警

调度:
  08:20 盘前 (美股收盘后)
  19:00 盘后 (日间新闻汇总)

用法:
  python3 jaeger_global_linkage.py              # 完整运行
  python3 jaeger_global_linkage.py --test        # 仅检测不推送
  python3 jaeger_global_linkage.py --scan 贵金属  # 扫描指定板块
============================================================
"""

import os
import sys
import json
import time
import datetime
import traceback

BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
sys.path.insert(0, BASE_PATH)

MODULE = 'GlobalLinkage'

# ── 工具函数 ──────────────────────────────────────────────
try:
    from jaeger_core import log, safe_json_save, safe_json_load, push_wechat
except ImportError:
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def push_wechat(t, c, **kw): pass

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False

# [V17.3] KPL全球指数
KPL_GLOBAL = True
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False

def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


# ============================================================
#  1. 全球联动规则库
# ============================================================

# 外围信号 → A股板块映射（threshold 为触发阈值，单位 %）
LINKAGE_RULES = {
    # ── 美股指数 ──
    'nasdaq_crash': {
        'source': 'nasdaq',
        'condition': 'drop',
        'threshold': -2.0,
        'label': '🔴 纳斯达克暴跌',
        'impact_sectors': ['半导体', '消费电子', '软件开发', '互联网服务', '人工智能'],
        'impact_type': 'negative',
        'description': '纳斯达克大跌，A股科技板块承压',
    },
    'nasdaq_surge': {
        'source': 'nasdaq',
        'condition': 'rise',
        'threshold': 2.0,
        'label': '🟢 纳斯达克大涨',
        'impact_sectors': ['半导体', '消费电子', '软件开发', '互联网服务', '人工智能'],
        'impact_type': 'positive',
        'description': '纳斯达克大涨，A股科技板块有望跟涨',
    },
    'dow_crash': {
        'source': 'dow',
        'condition': 'drop',
        'threshold': -2.0,
        'label': '🔴 道琼斯暴跌',
        'impact_sectors': ['银行', '保险', '工程机械', '家用电器'],
        'impact_type': 'negative',
        'description': '道琼斯大跌，A股蓝筹权重承压',
    },
    'dow_surge': {
        'source': 'dow',
        'condition': 'rise',
        'threshold': 2.0,
        'label': '🟢 道琼斯大涨',
        'impact_sectors': ['银行', '保险', '工程机械', '家用电器'],
        'impact_type': 'positive',
        'description': '道琼斯大涨，蓝筹权重有望受提振',
    },
    'sp500_crash': {
        'source': 'sp500',
        'condition': 'drop',
        'threshold': -1.5,
        'label': '🔴 标普500下跌',
        'impact_sectors': ['证券', '银行', '保险'],
        'impact_type': 'negative',
        'description': '标普500下跌，全球风险偏好下降',
    },
    # ── 美元汇率 ──
    'usd_strong': {
        'source': 'usd_cny',
        'condition': 'rise',
        'threshold': 0.3,
        'label': '💵 美元走强',
        'impact_sectors': ['贵金属', '有色金属'],
        'impact_type': 'negative',
        'description': '美元走强，贵金属和有色承压',
    },
    'usd_weak': {
        'source': 'usd_cny',
        'condition': 'drop',
        'threshold': -0.3,
        'label': '💵 美元走弱',
        'impact_sectors': ['贵金属', '有色金属', '黄金'],
        'impact_type': 'positive',
        'description': '美元走弱，贵金属和有色受益',
    },
    # ── 港股 ──（V17.2 新增）
    'hsi_crash': {
        'source': 'hsi',
        'condition': 'drop',
        'threshold': -2.0,
        'label': '🔴 恒生指数暴跌',
        'impact_sectors': ['互联网服务', '消费电子', '证券'],
        'impact_type': 'negative',
        'description': '港股科技大跌，AH联动承压',
    },
    'hsi_surge': {
        'source': 'hsi',
        'condition': 'rise',
        'threshold': 2.0,
        'label': '🟢 恒生指数大涨',
        'impact_sectors': ['互联网服务', '消费电子', '证券'],
        'impact_type': 'positive',
        'description': '港股科技大涨，AH联动受益',
    },
    # ── 日本 ──（V17.2 新增）
    'n225_crash': {
        'source': 'n225',
        'condition': 'drop',
        'threshold': -2.5,
        'label': '🔴 日经暴跌',
        'impact_sectors': ['半导体', '消费电子', '汽车零部件'],
        'impact_type': 'negative',
        'description': '日股暴跌，电子产业链承压',
    },
    'n225_surge': {
        'source': 'n225',
        'condition': 'rise',
        'threshold': 2.5,
        'label': '🟢 日经大涨',
        'impact_sectors': ['半导体', '消费电子', '汽车零部件'],
        'impact_type': 'positive',
        'description': '日股大涨，电子产业链受益',
    },
    # ── 欧洲 ──（V17.2 新增）
    'eu_crash': {
        'source': 'gdaxi',
        'condition': 'drop',
        'threshold': -2.0,
        'label': '🔴 欧股暴跌',
        'impact_sectors': ['工程机械', '化工', '家用电器'],
        'impact_type': 'negative',
        'description': '欧股大跌，出口链承压',
    },
    'eu_surge': {
        'source': 'gdaxi',
        'condition': 'rise',
        'threshold': 2.0,
        'label': '🟢 欧股大涨',
        'impact_sectors': ['工程机械', '化工', '家用电器'],
        'impact_type': 'positive',
        'description': '欧股大涨，出口链受益',
    },
    # ── 人民币 ──（V17.2 新增，双向）
    'cny_depreciate': {
        'source': 'usdcnh',
        'condition': 'rise',
        'threshold': 0.5,
        'label': '💵 人民币贬值',
        'impact_sectors': ['纺织服装', '家用电器', '工程机械'],
        'impact_type': 'positive',  # 出口受益
        'description': '人民币贬值，出口型企业受益',
    },
    'cny_appreciate': {
        'source': 'usdcnh',
        'condition': 'drop',
        'threshold': -0.5,
        'label': '💵 人民币升值',
        'impact_sectors': ['航空运输', '造纸'],
        'impact_type': 'positive',  # 进口成本下降
        'description': '人民币升值，进口型企业受益',
    },
}

# 概念名 → 东方财富行业板块精确名称（用于 stock_board_industry_cons_em）
SECTOR_NAME_MAP = {
    '半导体': '半导体',
    '消费电子': '消费电子',
    '软件开发': '软件开发',
    '互联网服务': '互联网服务',  # 概念板块直接用原名
    '人工智能': 'AI应用',
    '证券': '券商概念',
    '银行': '银行',
    '保险': '保险Ⅱ',  # 东财行业板块名为 保险Ⅱ
    '贵金属': '贵金属',
    '有色金属': '有色金属',
    '石油石化': '石油行业',
    '化工': '化工',
    '煤炭开采': '煤炭行业',
    '工程机械': '工程机械',
    '家用电器': '家用电器',
    '锂电池': '锂电池',
    '新能源': '新能源',
    '芯片': '芯片概念',
    '黄金概念': '黄金概念',
    '铜': '有色金属',
    '汽车零部件': '汽车零部件',
    '纺织服装': '纺织服装',
    '航空运输': '航空运输',
    '造纸': '造纸',
}

# 新闻关键词 → 板块映射（通道2: 从新闻中提取大宗商品信号）
NEWS_COMMODITY_KEYWORDS = {
    '黄金': {
        'keywords': ['黄金', 'COMEX金', '金价', '避险情绪', '伦敦金'],
        'sectors': ['贵金属', '黄金概念'],
    },
    '原油': {
        'keywords': ['原油', 'WTI', '布伦特', 'OPEC', '油价'],
        'sectors': ['石油石化', '化工', '煤炭开采'],
    },
    '铜': {
        'keywords': ['铜价', 'LME铜', '智利铜'],
        'sectors': ['有色金属', '铜'],
    },
    '锂': {
        'keywords': ['碳酸锂', '锂价', '锂矿'],
        'sectors': ['锂电池', '新能源'],
    },
    '芯片': {
        'keywords': ['英伟达', 'NVIDIA', '台积电', 'ASML', '芯片禁令', '半导体制裁'],
        'sectors': ['半导体', '芯片', '半导体设备'],
    },
    # V17.2 新增 ↓
    '关税': {
        'keywords': ['关税', '加征关税', '豁免关税', '贸易摩擦', '贸易战', '301调查'],
        'sectors': ['纺织服装', '家用电器', '消费电子'],
        'impact_type': 'mixed',  # 需根据上下文判断
    },
    '地缘冲突': {
        'keywords': ['军事冲突', '制裁', '中东局势', '台海', '俄乌', '朝鲜', '伊朗'],
        'sectors': ['军工', '石油石化', '贵金属', '黄金概念'],
        'impact_type': 'mixed',
    },
    '天然气': {
        'keywords': ['天然气', 'LNG', '液化天然气', 'Henry Hub', '管道气'],
        'sectors': ['石油石化', '化工'],
    },
    '政策利好': {
        'keywords': ['国务院', '降准', '降息', '刺激政策', '宽松', '扩大内需', '转融通'],
        'sectors': ['证券', '银行', '保险'],
        'impact_type': 'positive',
    },
}


# ============================================================
#  2. 数据采集
# ============================================================

def fetch_us_indices() -> dict:
    """获取美股三大指数隔夜涨跌"""
    # [V17.3] KPL全球指数优先 — 超丰富数据源
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            data = _kpl.get_global_indices()
            if data and isinstance(data, dict):
                result = {}
                # KPL返回: CYWWZS(全球指数), QQSP(商品), HLZS(汇率)
                name_map = {
                    '道琼斯': 'dow', '纳斯达克': 'nasdaq', '标普500': 'sp500',
                    '恒生指数': 'hsi', '日经225': 'n225', '英国富时100': 'ftse',
                }
                for item in data.get('CYWWZS', []):
                    prod = item.get('prod_name', '')
                    key = name_map.get(prod)
                    if not key:
                        continue
                    close_val = float(item.get('last_px', 0))
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    result[key] = {
                        'name': prod,
                        'close': close_val,
                        'prev_close': round(close_val / (1 + chg/100), 2) if chg != 0 else close_val,
                        'change_pct': round(chg, 2),
                        'date': '',
                    }
                    log(f"  [KPL] {prod}: {close_val} ({chg:+.2f}%)", module=MODULE)
                
                # 大宗商品(黄金/原油/铜)
                commodities = {}
                for item in data.get('QQSP', []):
                    prod = item.get('prod_name', '')
                    price = float(item.get('last_px', 0))
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    commodities[prod] = {'price': price, 'change_pct': round(chg, 2)}
                if commodities:
                    result['_commodities'] = commodities
                
                # 汇率
                for item in data.get('HLZS', []):
                    prod = item.get('prod_name', '')
                    if '人民币' in prod:
                        rate = float(item.get('last_px', 0))
                        chg_str = item.get('increase_rate', '0%').replace('%', '')
                        chg = float(chg_str) if chg_str else 0
                        result['usd_cny_rate'] = rate
                        result['usd_cny_chg'] = round(chg, 2)
                        log(f"  [KPL] {prod}: {rate} ({chg:+.2f}%)", module=MODULE)
                
                # 美股异动(含A股板块关联——极有价值!)
                us_movers = []
                for item in data.get('WWYD', []):
                    prod = item.get('prod_name', '')
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    a_sectors = [b.get('prod_name', '') for b in item.get('banKuai', [])]
                    explanation = item.get('explanation', '')
                    if abs(chg) > 3 and a_sectors:  # 大幅异动且有A股关联
                        us_movers.append({
                            'name': prod, 'change_pct': round(chg, 2),
                            'a_sectors': a_sectors, 'reason': explanation[:100],
                        })
                if us_movers:
                    result['_us_movers'] = us_movers
                    log(f"  [KPL] 美股异动: {len(us_movers)}只大幅波动(关联A股板块)", module=MODULE)
                
                if result:
                    return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 全球指数失败: {e}, 降级AKShare", module=MODULE)
    
    if not HAS_AK:
        return {}
    result = {}
    indices = [
        ('.DJI',  'dow',     '道琼斯'),
        ('.IXIC', 'nasdaq',  '纳斯达克'),
        ('.INX',  'sp500',   '标普500'),
    ]
    for symbol, key, name in indices:
        try:
            df = ak.index_us_stock_sina(symbol=symbol)
            df = df.sort_values('date')
            last = df.iloc[-1]
            prev = df.iloc[-2]
            chg = (float(last['close']) - float(prev['close'])) / float(prev['close']) * 100
            result[key] = {
                'name': name,
                'close': float(last['close']),
                'prev_close': float(prev['close']),
                'change_pct': round(chg, 2),
                'date': str(last['date']),
            }
            log(f"  {name}: {last['close']} ({chg:+.2f}%)", module=MODULE)
            time.sleep(0.3)
        except Exception as e:
            log(f"  ⚠️ {name}: {e}", module=MODULE)
    return result


def fetch_usd_rate() -> dict:
    """获取美元兑人民币汇率变动"""
    if not HAS_AK:
        return {}
    try:
        end = datetime.datetime.now().strftime('%Y%m%d')
        start = (datetime.datetime.now() - datetime.timedelta(days=10)).strftime('%Y%m%d')
        df = ak.currency_boc_sina(symbol="美元", start_date=start, end_date=end)
        if df is None or df.empty or len(df) < 2:
            return {}
        # 用中行折算价
        col = '中行折算价' if '中行折算价' in df.columns else df.columns[-1]
        df = df.dropna(subset=[col]).sort_values('日期')
        last = float(df.iloc[-1][col])
        prev = float(df.iloc[-2][col])
        chg = (last - prev) / prev * 100
        result = {
            'name': '美元/人民币',
            'rate': last,
            'prev_rate': prev,
            'change_pct': round(chg, 2),
        }
        log(f"  美元汇率: {last} ({chg:+.2f}%)", module=MODULE)
        return {'usd_cny': result}
    except Exception as e:
        log(f"  ⚠️ 汇率: {e}", module=MODULE)
        return {}



def fetch_tushare_global() -> dict:
    """[V17.2] 通过 Tushare index_global 获取港股/日欧/大宗商品"""
    result = {}
    try:
        import tushare as ts
        from jaeger_core import get_config
        token = get_config('tushare_token', '')
        if not token:
            return result
        pro = ts.pro_api(token)

        import datetime as _dt
        end = _dt.datetime.now().strftime('%Y%m%d')
        start = (_dt.datetime.now() - _dt.timedelta(days=7)).strftime('%Y%m%d')

        indices = [
            ('HSI',   'hsi',   '恒生指数'),
            ('N225',  'n225',  '日经225'),
            ('GDAXI', 'gdaxi', '德国DAX'),
            ('FTSE',  'ftse',  '英国FTSE'),
        ]
        for ts_code, key, name in indices:
            try:
                df = pro.index_global(ts_code=ts_code, start_date=start, end_date=end)
                if df is not None and len(df) >= 1:
                    row = df.iloc[0]
                    result[key] = {
                        'name': name,
                        'close': float(row['close']),
                        'prev_close': float(row['pre_close']),
                        'change_pct': round(float(row['pct_chg']), 2),
                        'date': str(row['trade_date']),
                    }
                    log(f"  {name}: {row['close']} ({row['pct_chg']:+.2f}%)", module=MODULE)
                time.sleep(0.2)
            except Exception as e:
                log(f"  ⚠️ {name}: {e}", module=MODULE)

        # USDCNH 汇率（Tushare版，补充/替代 AKShare 版）
        try:
            df = pro.fx_daily(ts_code='USDCNH.FXCM', start_date=start, end_date=end)
            if df is not None and len(df) >= 2:
                df = df.sort_values('trade_date')
                last = df.iloc[-1]
                prev = df.iloc[-2]
                # fx_daily 的列名: bid_open, bid_close, bid_high, bid_low
                close_col = 'bid_close' if 'bid_close' in df.columns else 'close'
                last_rate = float(last[close_col])
                prev_rate = float(prev[close_col])
                chg = (last_rate - prev_rate) / prev_rate * 100
                result['usdcnh'] = {
                    'name': '离岸人民币',
                    'rate': last_rate,
                    'prev_rate': prev_rate,
                    'change_pct': round(chg, 2),
                }
                log(f"  USDCNH: {last_rate} ({chg:+.2f}%)", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ USDCNH: {e}", module=MODULE)

    except Exception as e:
        log(f"  ⚠️ Tushare全球数据异常: {e}", module=MODULE)

    return result


def scan_news_for_commodities() -> list:
    """
    通道2: 从已有新闻中扫描大宗商品关键词
    返回触发的信号列表
    """
    signals = []
    # 加载最新新闻
    import glob
    files = sorted(glob.glob(os.path.join(TRACK_PATH, 'news_brief_*.json')))
    if not files:
        return signals
    latest = files[-1]
    data = safe_json_load(latest, [])
    items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
    if not items:
        return signals

    for commodity, config in NEWS_COMMODITY_KEYWORDS.items():
        hit_count = 0
        hit_titles = []
        for item in items:
            title = item.get('title', '')
            for kw in config['keywords']:
                if kw in title:
                    hit_count += 1
                    hit_titles.append(title[:40])
                    break

        if hit_count >= 2:  # 同一商品至少2条新闻才触发
            signals.append({
                'commodity': commodity,
                'hit_count': hit_count,
                'titles': hit_titles[:3],
                'sectors': config['sectors'],
                'impact_type': 'attention',  # 新闻只能给"关注"，不能判断涨跌
            })
            log(f"  📰 {commodity}: {hit_count}条相关新闻 → {config['sectors']}", module=MODULE)

    return signals


# ============================================================
#  3. 板块成分股扫描
# ============================================================

def scan_sector_stocks(sector_name: str, top_n: int = 5) -> list:
    """
    扫描指定板块的成分股，返回 Top N
    2026-04-01 fix: 改用本地 basic_cache + daily_cache 查询，避免 akshare 东财接口被限流
    """
    import pandas as pd
    try:
        basic_path = os.path.join(BASE_PATH, 'basic_cache.csv')
        if not os.path.exists(basic_path):
            log(f"  ⚠️ basic_cache.csv 不存在，跳过板块扫描", module=MODULE)
            return []
        basic = pd.read_csv(basic_path)
        if 'industry' not in basic.columns:
            return []
        mapped_name = SECTOR_NAME_MAP.get(sector_name, sector_name)
        sector_stocks = basic[basic['industry'].str.contains(mapped_name, na=False)]
        if sector_stocks.empty:
            sector_stocks = basic[basic['industry'].str.contains(sector_name, na=False)]
        if sector_stocks.empty:
            log(f"  ℹ️ 板块[{sector_name}]未在 basic_cache 中找到匹配", module=MODULE)
            return []
        daily_path = os.path.join(BASE_PATH, 'daily_cache', 'daily.csv')
        if os.path.exists(daily_path):
            daily = pd.read_csv(daily_path)
            merged = sector_stocks.merge(daily[['ts_code', 'close', 'pct_chg', 'amount']], on='ts_code', how='left')
            merged = merged.sort_values('amount', ascending=False)
        else:
            merged = sector_stocks
            merged['close'] = 0
            merged['pct_chg'] = 0
            merged['amount'] = 0
        result = []
        for _, row in merged.head(top_n).iterrows():
            ts_code_val = str(row.get('ts_code', ''))
            code = ts_code_val.split('.')[0] if '.' in ts_code_val else ts_code_val
            result.append({
                'ts_code': ts_code_val,
                'code': code,
                'name': str(row.get('name', '')),
                'price': float(row.get('close', 0)) if pd.notna(row.get('close')) else 0,
                'change_pct': float(row.get('pct_chg', 0)) if pd.notna(row.get('pct_chg')) else 0,
                'amount': float(row.get('amount', 0)) if pd.notna(row.get('amount')) else 0,
            })
        return result
    except Exception as e:
        log(f"  ⚠️ 板块[{sector_name}]成分股: {e}", module=MODULE)
        return []


# ============================================================
#  4. 联动信号生成
# ============================================================

def generate_linkage_signals() -> dict:
    """主流程：采集数据 → 匹配规则 → 扫描板块 → 输出信号"""
    log("=" * 50, module=MODULE)
    log("🌐 [GlobalLinkage] 全球联动信号检测", module=MODULE)
    log("=" * 50, module=MODULE)

    # 1. 采集外围数据
    log("\n[1/4] 采集外围数据...", module=MODULE)
    us_data = fetch_us_indices()
    fx_data = fetch_usd_rate()
    # V17.2: Tushare 全球数据源（港股/日欧/USDCNH）
    tushare_data = fetch_tushare_global()
    all_market_data = {**us_data, **fx_data, **tushare_data}

    # 2. 匹配联动规则
    log("\n[2/4] 匹配联动规则...", module=MODULE)
    triggered = []
    for rule_id, rule in LINKAGE_RULES.items():
        source_key = rule['source']
        if source_key not in all_market_data:
            continue
        mkt = all_market_data[source_key]
        chg = mkt.get('change_pct', 0)
        threshold = rule['threshold']

        hit = False
        if rule['condition'] == 'drop' and chg <= threshold:
            hit = True
        elif rule['condition'] == 'rise' and chg >= threshold:
            hit = True

        if hit:
            triggered.append({
                'rule_id': rule_id,
                'label': rule['label'],
                'description': rule['description'],
                'source_name': mkt.get('name', source_key),
                'change_pct': chg,
                'threshold': threshold,
                'impact_sectors': rule['impact_sectors'],
                'impact_type': rule['impact_type'],
            })
            log(f"  🔔 触发: {rule['label']} | {mkt.get('name','')} {chg:+.2f}% → {rule['impact_sectors']}", module=MODULE)

    # 3. 新闻通道
    log("\n[3/4] 新闻大宗商品扫描...", module=MODULE)
    news_signals = scan_news_for_commodities()
    for ns in news_signals:
        triggered.append({
            'rule_id': f'news_{ns["commodity"]}',
            'label': f'📰 {ns["commodity"]}新闻密集',
            'description': f'{ns["commodity"]}相关新闻{ns["hit_count"]}条',
            'source_name': '新闻雷达',
            'change_pct': 0,
            'threshold': 0,
            'impact_sectors': ns['sectors'],
            'impact_type': ns['impact_type'],
            'news_titles': ns.get('titles', []),
        })

    if not triggered:
        log("\n  ℹ️ 未触发任何联动信号（外围平稳）", module=MODULE)

    # 4. 扫描受影响板块的成分股
    log(f"\n[4/4] 扫描受影响板块成分股...", module=MODULE)
    scanned_sectors = set()
    for signal in triggered:
        for sector in signal['impact_sectors']:
            if sector in scanned_sectors:
                continue
            scanned_sectors.add(sector)
            stocks = scan_sector_stocks(sector, top_n=5)
            signal.setdefault('affected_stocks', {})
            if stocks:
                signal['affected_stocks'][sector] = stocks
                log(f"  📊 {sector}: {len(stocks)}只 → {', '.join(s['name'] for s in stocks[:3])}", module=MODULE)
            time.sleep(0.5)

    # 5. 汇总输出
    result = {
        'date': _today(),
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'market_data': all_market_data,
        'triggered_signals': triggered,
        'signal_count': len(triggered),
        'summary': _build_summary(triggered, all_market_data),
    }

    # 保存
    out_file = os.path.join(TRACK_PATH, f'global_linkage_{_today()}.json')
    safe_json_save(out_file, result)
    log(f"\n💾 已保存: {out_file}", module=MODULE)

    return result


def _build_summary(triggered: list, market_data: dict) -> str:
    """生成文本摘要（用于 Brain prompt 和推送）"""
    lines = ['【全球联动信号】']

    # 外围概览
    for key in ['dow', 'nasdaq', 'sp500', 'hsi', 'n225', 'gdaxi']:
        if key in market_data:
            m = market_data[key]
            emoji = '🟢' if m['change_pct'] > 0 else '🔴' if m['change_pct'] < -1 else '⚪'
            lines.append(f"  {emoji} {m['name']}: {m['change_pct']:+.2f}%")
    if 'usd_cny' in market_data:
        m = market_data['usd_cny']
        lines.append(f"  💵 美元: {m['rate']} ({m['change_pct']:+.2f}%)")

    if not triggered:
        lines.append('  → 外围平稳，无显著联动信号')
        return '\n'.join(lines)

    lines.append('')
    for sig in triggered:
        lines.append(f"  {sig['label']}: {sig['description']}")
        sectors = sig.get('impact_sectors', [])
        impact = '利好' if sig['impact_type'] == 'positive' else '利空' if sig['impact_type'] == 'negative' else '关注'
        lines.append(f"    → {impact}板块: {', '.join(sectors)}")

        # 成分股
        for sector, stocks in sig.get('affected_stocks', {}).items():
            top3 = stocks[:3]
            stock_str = ', '.join(f"{s['name']}({s['change_pct']:+.1f}%)" for s in top3)
            lines.append(f"    → {sector}联动: {stock_str}")

    return '\n'.join(lines)


def push_linkage_alert(result: dict, test_mode: bool = False):
    """推送联动预警到企微"""
    triggered = result.get('triggered_signals', [])
    if not triggered:
        return

    summary = result.get('summary', '')
    title = f"🌐 联动预警 | {len(triggered)}个信号"
    if not test_mode:
        # [V23.1精简] 全球联动降为仅日志，数据汇入晚间战报
        log(f"📊 {title}\n{summary}", module=MODULE)
        log(f"📱 联动预警已推送", module=MODULE)
    else:
        log(f"[测试] 推送内容:\n{summary}", module=MODULE)


# ============================================================
#  5. 与 Brain 集成
# ============================================================

def get_linkage_context() -> str:
    """
    供 yoga_loader / yoga_brain_v3 调用
    返回今日联动信号的文本摘要，注入 Brain prompt
    """
    today = _today()
    data = safe_json_load(os.path.join(TRACK_PATH, f'global_linkage_{today}.json'), {})
    if not data:
        return ''
    return data.get('summary', '')


def get_linkage_affected_codes() -> list:
    """
    供 stock_pipeline 调用
    返回今日联动命中的个股代码列表（可注入候选池）
    """
    today = _today()
    data = safe_json_load(os.path.join(TRACK_PATH, f'global_linkage_{today}.json'), {})
    if not data:
        return []
    codes = []
    for sig in data.get('triggered_signals', []):
        for sector, stocks in sig.get('affected_stocks', {}).items():
            for s in stocks[:3]:  # 每板块取 Top3
                if s.get('ts_code'):
                    codes.append({
                        'ts_code': s['ts_code'],
                        'code': s['code'],
                        'name': s['name'],
                        'source': 'global_linkage',
                        'linkage_sector': sector,
                        'linkage_type': sig.get('impact_type', ''),
                        'linkage_label': sig.get('label', ''),
                    })
    return codes


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    test_mode = '--test' in sys.argv

    # 单板块扫描模式
    if '--scan' in sys.argv:
        idx = sys.argv.index('--scan')
        if idx + 1 < len(sys.argv):
            sector = sys.argv[idx + 1]
            print(f"\n🔍 扫描板块: {sector}")
            stocks = scan_sector_stocks(sector, top_n=10)
            for s in stocks:
                print(f"  {s['name']}({s['code']}) {s['change_pct']:+.1f}% 成交:{s['amount']:.0f}")
            sys.exit(0)

    try:
        result = generate_linkage_signals()
        push_linkage_alert(result, test_mode=test_mode)

        print(f"\n{'=' * 50}")
        print(result.get('summary', '无摘要'))
        print(f"{'=' * 50}")
        print(f"✅ 信号数: {result.get('signal_count', 0)}")

    except Exception as e:
        log(f"❌ 联动引擎异常: {e}", module=MODULE)
        traceback.print_exc()
