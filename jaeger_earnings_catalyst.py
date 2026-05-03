#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📢 jaeger_earnings_catalyst.py  —  业绩超预期催化剂过滤器 (S5)
YOGA V9.0
============================================================

## 核心逻辑
A股业绩预告公告后，符合条件的强催化剂标的在
「公告后≤10个交易日、价格响应<15%」窗口内存在高胜率
短线机会。本模块从 forecast/express 数据中精确识别
BES_A（强催化剂）、BES_B（中等催化剂）、BES_NEG（否定因子）
并向 Hunter 和 Confluence 注入评分加权。

## BES 分类标准
  BES_A（+20分，Confluence+8%）：
    - 预增≥50% 或 扭亏为盈
    - 公告距今≤10交易日
    - 当前价格响应（股价涨幅）<15%

  BES_B（+12分，Confluence+4%）：
    - 预增20%~50%
    - 同上时间+价格条件

  BES_NEG（否定，直接过滤）：
    - 预减 / 首亏 / 续亏
    - Panic Dip L7 直接排除

## 对外接口（供其他模块调用）
  get_bes_score(ts_code) -> dict          单只评分
  enrich_hunter_candidates(df) -> df      Hunter集成
  get_bes_neg_set(date)  -> set           否定因子股票集合
============================================================
"""

import os
import json
import datetime

import pandas as pd

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str,
        safe_tushare_call
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[BES] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): print(f"❌ {msg}: {exc}", flush=True)
    def safe_json_save(fp, d, **kw):
        os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)
        with open(fp + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(fp + '.tmp', fp)
    def safe_json_load(fp, d=None):
        try:
            with open(fp, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def safe_tushare_call(fn, **kw): return pd.DataFrame()

try:
    from jaeger_data_guard import fetch_daily
except ImportError:
    def fetch_daily(c, days=20): return pd.DataFrame()

MODULE = 'BES'

# 业绩窗口（公告后多少交易日内有效）
BES_WINDOW_DAYS = 10
# 价格响应上限（已涨超此幅度则视为反应充分）
PRICE_RESPONSE_MAX = 0.15


# ══════════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════════

def _trade_days_between(d1: str, d2: str) -> int:
    """估算两个日期间的交易日数（近似：自然日×5/7）"""
    try:
        dt1 = datetime.datetime.strptime(str(d1), '%Y%m%d')
        dt2 = datetime.datetime.strptime(str(d2), '%Y%m%d')
        days = abs((dt2 - dt1).days)
        return int(days * 5 / 7)
    except Exception:
        return 999


def _parse_forecast_type(fc_type: str) -> str:
    """解析业绩预告类型 → BES_A/BES_B/BES_NEG/NEUTRAL"""
    t = str(fc_type or '').lower()
    if any(k in t for k in ['预减', '首亏', '续亏', '亏损加大']):
        return 'BES_NEG'
    if '扭亏' in t or '转盈' in t:
        return 'BES_A'
    if '预增' in t or '增长' in t:
        return 'GROWTH'
    if '续盈' in t:
        return 'BES_B'
    return 'NEUTRAL'


def _classify_growth(p_min: float, p_max: float) -> str:
    """按预增幅度细分"""
    avg = (p_min + p_max) / 2 if p_max > p_min else p_min
    if avg >= 50:
        return 'BES_A'
    elif avg >= 20:
        return 'BES_B'
    else:
        return 'NEUTRAL'


def _calc_price_response(ts_code: str, ann_date: str) -> float:
    """计算公告日起至今的价格响应幅度"""
    try:
        daily = fetch_daily(ts_code, days=25)
        if daily.empty:
            return 0.0
        daily = daily.sort_values('trade_date')
        daily['close'] = pd.to_numeric(daily['close'], errors='coerce')
        ann_rows = daily[daily['trade_date'] >= str(ann_date)]
        if ann_rows.empty or len(ann_rows) < 2:
            return 0.0
        p0 = float(ann_rows.iloc[0]['close'])
        p1 = float(ann_rows.iloc[-1]['close'])
        return (p1 - p0) / p0 if p0 > 0 else 0.0
    except Exception:
        return 0.0


# ══════════════════════════════════════════════════════════
# 核心评分
# ══════════════════════════════════════════════════════════

def _score_forecast_record(record: dict, today: str) -> dict:
    """
    对单条业绩预告记录评分。
    Returns: {bes_class, bes_score, tag, ann_date, p_change_min}
    """
    ann_date = str(record.get('ann_date', '') or '')
    fc_type  = str(record.get('type', '') or '')
    p_min    = float(record.get('p_change_min', 0) or 0)
    p_max    = float(record.get('p_change_max', p_min) or p_min)
    ts_code  = str(record.get('ts_code', '') or '')

    # 时间窗口检查
    td = _trade_days_between(ann_date, today)
    if td > BES_WINDOW_DAYS:
        return {'bes_class': 'EXPIRED', 'bes_score': 0, 'tag': '', 'ann_date': ann_date}

    # 类型分类
    base_class = _parse_forecast_type(fc_type)
    if base_class == 'BES_NEG':
        return {'bes_class': 'BES_NEG', 'bes_score': -30, 'tag': '⚠️业绩负面', 'ann_date': ann_date}
    if base_class == 'NEUTRAL':
        return {'bes_class': 'NEUTRAL', 'bes_score': 0, 'tag': '', 'ann_date': ann_date}

    if base_class == 'GROWTH':
        base_class = _classify_growth(p_min, p_max)

    if base_class not in ('BES_A', 'BES_B'):
        return {'bes_class': 'NEUTRAL', 'bes_score': 0, 'tag': '', 'ann_date': ann_date}

    # 价格响应检查（避免追已反应充分的）
    price_resp = _calc_price_response(ts_code, ann_date) if ts_code else 0.0
    if price_resp > PRICE_RESPONSE_MAX:
        return {'bes_class': 'RESPONDED', 'bes_score': 0,
                'tag': f'已涨{price_resp:.0%}', 'ann_date': ann_date}

    # 最终评分
    if base_class == 'BES_A':
        score = 20
        tag   = f'⭐扭亏' if '扭亏' in fc_type or '转盈' in fc_type else f'⭐预增≥50%'
    else:
        score = 12
        tag   = f'📈预增{p_min:.0f}%'

    # 新鲜度加成（越近公告分越高）
    freshness = max(0, (BES_WINDOW_DAYS - td) / BES_WINDOW_DAYS)
    score = round(score * (0.7 + 0.3 * freshness), 1)

    return {
        'bes_class':    base_class,
        'bes_score':    score,
        'tag':          tag,
        'ann_date':     ann_date,
        'p_change_min': p_min,
        'price_resp':   round(price_resp, 3),
        'days_since':   td,
    }


def _fetch_forecast_tushare(ts_code: str) -> list:
    try:
        df = safe_tushare_call(
            'forecast', desc=f'预告{ts_code}', module=MODULE,
            ts_code=ts_code, limit=3,
            fields='ts_code,ann_date,end_date,type,p_change_min,p_change_max,summary'
        )
        if df is None or df.empty:
            return []
        return df.sort_values('ann_date', ascending=False).to_dict('records')
    except Exception:
        return []


def _fetch_express_tushare(ts_code: str) -> list:
    """快报（express）也是催化剂来源"""
    try:
        df = safe_tushare_call(
            'express', desc=f'快报{ts_code}', module=MODULE,
            ts_code=ts_code, limit=2,
            fields='ts_code,ann_date,end_date,revenue_yoy,profit_yoy'
        )
        if df is None or df.empty:
            return []
        # 转为 forecast 格式
        records = []
        for _, row in df.iterrows():
            pct = float(row.get('profit_yoy', 0) or 0)
            records.append({
                'ts_code':      ts_code,
                'ann_date':     str(row.get('ann_date', '')),
                'type':         '预增' if pct >= 0 else '预减',
                'p_change_min': pct,
                'p_change_max': pct,
            })
        return records
    except Exception:
        return []


# ══════════════════════════════════════════════════════════
# 对外接口
# ══════════════════════════════════════════════════════════

# 模块级评分缓存（当日有效）
_bes_cache: dict = {}
_cache_date: str = ''


def _refresh_cache_if_needed():
    global _cache_date
    today = get_today_str()
    if _cache_date != today:
        _bes_cache.clear()
        _cache_date = today


def get_bes_score(ts_code: str) -> dict:
    """
    获取单只股票 BES 评分（带缓存）。
    返回: {bes_class, bes_score, tag, ann_date}
    """
    _refresh_cache_if_needed()
    if ts_code in _bes_cache:
        return _bes_cache[ts_code]

    today   = get_today_str()
    records = _fetch_forecast_tushare(ts_code)
    if not records:
        records = _fetch_express_tushare(ts_code)

    if not records:
        result = {'bes_class': 'NONE', 'bes_score': 0, 'tag': ''}
    else:
        best = max(
            [_score_forecast_record(r, today) for r in records],
            key=lambda x: x.get('bes_score', 0)
        )
        result = best

    _bes_cache[ts_code] = result
    return result


def get_bes_neg_set(trade_date: str = None) -> set:
    """
    返回当日 BES_NEG 否定因子股票集合（供 Panic Dip L7 过滤使用）。
    从缓存文件中读取，避免重复API调用。
    """
    fp   = os.path.join(TRACK_PATH, f'bes_neg_{trade_date or get_today_str()}.json')
    data = safe_json_load(fp, [])
    return set(data)


def enrich_hunter_candidates(df: pd.DataFrame) -> pd.DataFrame:
    """
    Hunter 集成接口：给候选 DataFrame 注入 bes_score / bes_tag 列。
    输入：含 ts_code 列的 DataFrame
    输出：新增 bes_score、bes_tag 列（不改变行序）
    """
    if df.empty or 'ts_code' not in df.columns:
        return df

    scores = []
    tags   = []
    neg_codes = []

    for ts_code in df['ts_code']:
        result = get_bes_score(str(ts_code))
        scores.append(result.get('bes_score', 0))
        tags.append(result.get('tag', ''))
        if result.get('bes_class') == 'BES_NEG':
            neg_codes.append(ts_code)

    df = df.copy()
    df['bes_score'] = scores
    df['bes_tag']   = tags

    # 更新否定因子缓存
    if neg_codes:
        fp = os.path.join(TRACK_PATH, f'bes_neg_{get_today_str()}.json')
        existing = safe_json_load(fp, [])
        safe_json_save(fp, list(set(existing) | set(neg_codes)))

    return df


# ══════════════════════════════════════════════════════════
# 入口（批量扫描最新业绩预告）
# ══════════════════════════════════════════════════════════

def scan_today_forecasts() -> dict:
    """扫描今日及近期业绩预告，生成BES评分报告"""
    today = get_today_str()
    log(f"📢 BES业绩催化剂扫描 [{today}]", module=MODULE)

    # 拉取近期批量预告
    # Tushare forecast API 只接受 ann_date 单日查询，循环查近 5 个交易日
    dfs = []
    for offset in range(0, 5):
        try:
            d = _trade_date_offset(today, -offset)
            part = safe_tushare_call(
                'forecast', desc=f'批量业绩预告{d}', module=MODULE,
                ann_date=d,
                fields='ts_code,ann_date,end_date,type,p_change_min,p_change_max'
            )
            if part is not None and not part.empty:
                dfs.append(part)
        except Exception:
            pass
    try:
        df = pd.concat(dfs, ignore_index=True).drop_duplicates(subset=['ts_code','ann_date']) if dfs else pd.DataFrame()
    except Exception:
        df = pd.DataFrame()

    if df is None or df.empty:
        log("  无预告数据", module=MODULE)
        return {}

    results = {'BES_A': [], 'BES_B': [], 'BES_NEG': []}
    for _, row in df.iterrows():
        record  = row.to_dict()
        scoring = _score_forecast_record(record, today)
        cls     = scoring.get('bes_class', 'NEUTRAL')
        if cls in results:
            results[cls].append({**record, **scoring})

    log(f"  BES_A:{len(results['BES_A'])} BES_B:{len(results['BES_B'])} "
        f"BES_NEG:{len(results['BES_NEG'])}", module=MODULE)

    # 保存否定因子集合
    neg_codes = [r['ts_code'] for r in results['BES_NEG']]
    if neg_codes:
        fp = os.path.join(TRACK_PATH, f'bes_neg_{today}.json')
        safe_json_save(fp, neg_codes)

    data = {
        'scan_date': today,
        'BES_A':     results['BES_A'],
        'BES_B':     results['BES_B'],
        'BES_NEG_count': len(results['BES_NEG']),
    }
    safe_json_save(os.path.join(TRACK_PATH, f'bes_report_{today}.json'), data)
    return data


def _trade_date_offset(d: str, delta: int) -> str:
    try:
        dt = datetime.datetime.strptime(d, '%Y%m%d') + datetime.timedelta(days=int(delta * 7 / 5))
        return dt.strftime('%Y%m%d')
    except Exception:
        return d


if __name__ == '__main__':
    import traceback
    try:
        data = scan_today_forecasts()
        print(f"\nBES_A: {len(data.get('BES_A', []))}只")
        for r in data.get('BES_A', [])[:5]:
            print(f"  {r['ts_code']} {r.get('tag','')} "
                  f"bes_score={r.get('bes_score',0):.1f}")
        print(f"BES_B: {len(data.get('BES_B', []))}只")
        print(f"BES_NEG: {data.get('BES_NEG_count', 0)}只")
    except Exception as e:
        log_error("BES 异常", e)
        traceback.print_exc()
