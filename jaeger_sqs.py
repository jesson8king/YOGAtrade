#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⭐ jaeger_sqs.py  —  封板质量评分库 (S1 SQS)
YOGA V9.0
============================================================

## SQS 计算公式
SQS = STP×50 + min(VI,3)/3×30 + SP×20

  STP  封板时间分 (Seal Time Points): 封板越早分越高
       11:30之前 → 1.0 | 13:00前 → 0.8 | 14:00前 → 0.6 | 其他 → 0.3
  VI   封单振动次数分 (Vibration Index): 振动越少越坚定
       0次=3, 1次=2, 2次=1, ≥3次=0
  SP   封单比例分 (Seal Proportion): 封单量/流通股比
       >3% → 1.0 | >1.5% → 0.7 | >0.8% → 0.4 | 其他 → 0.1

## 等级
  A级: SQS ≥ 75  （机构/游资主导，趋势性强）
  B级: SQS 50~74 （混合封板，需结合市场体制）
  C级: SQS < 50  （散户主导/假涨停，谨慎）

## 数据来源
  stk_limit.csv → seal_time, sell_vol, fd_amount, up_stat 等

## 对外接口
  get_sqs(ts_code, trade_date) -> dict
  enrich_dragon_return_with_sqs(candidates) -> list
  batch_score(ts_codes, trade_date) -> dict
============================================================
"""

import os
import json
import datetime

import pandas as pd
import numpy as np

# ── 依赖（带 fallback） ────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str,
        push_wechat, safe_tushare_call
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')

    def log(msg, **kw): print(f"[SQS] {msg}", flush=True)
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
    def get_today_str():
        return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): pass
    def safe_tushare_call(fn, **kw): return pd.DataFrame()

try:
    from jaeger_data_guard import load_basic_cache
except ImportError:
    def load_basic_cache(): return pd.DataFrame()

MODULE = 'SQS'

# ══════════════════════════════════════════════════════════
# 核心评分函数
# ══════════════════════════════════════════════════════════

def _stp(seal_time_str: str) -> float:
    """封板时间分：越早分越高"""
    if not seal_time_str:
        return 0.3
    try:
        t = str(seal_time_str).replace(':', '').strip()
        hhmm = int(t[:4]) if len(t) >= 4 else int(t)
        if hhmm <= 1130:
            return 1.0
        elif hhmm <= 1300:
            return 0.8
        elif hhmm <= 1400:
            return 0.6
        else:
            return 0.3
    except Exception:
        return 0.3


def _vi(vibration_count: int) -> float:
    """振动次数分（封板被砸次数）"""
    vi_map = {0: 3, 1: 2, 2: 1}
    return float(vi_map.get(int(vibration_count or 0), 0))


def _sp(seal_amount_wan: float, circ_mv_wan: float) -> float:
    """封单比例分"""
    if circ_mv_wan <= 0 or seal_amount_wan <= 0:
        return 0.1
    ratio = seal_amount_wan / circ_mv_wan
    if ratio > 0.03:
        return 1.0
    elif ratio > 0.015:
        return 0.7
    elif ratio > 0.008:
        return 0.4
    else:
        return 0.1


def calc_sqs(
    seal_time: str,
    vibration_count: int,
    seal_amount_wan: float,
    circ_mv_wan: float,
) -> dict:
    """计算单只股票 SQS 封板质量评分"""
    stp = _stp(seal_time)
    vi  = _vi(vibration_count)
    sp  = _sp(seal_amount_wan, circ_mv_wan)

    sqs_raw = stp * 50 + (min(vi, 3) / 3) * 30 + sp * 20
    sqs     = round(min(100.0, sqs_raw), 1)

    grade = 'A' if sqs >= 75 else ('B' if sqs >= 50 else 'C')

    return {
        'sqs':       sqs,
        'sqs_grade': grade,
        'stp':       round(stp, 2),
        'vi_raw':    int(vibration_count or 0),
        'vi_score':  round(vi / 3, 2),
        'sp':        round(sp, 2),
        'seal_time': str(seal_time or ''),
    }


# ══════════════════════════════════════════════════════════
# 数据获取
# ══════════════════════════════════════════════════════════

def _load_stk_limit(trade_date: str) -> pd.DataFrame:
    """加载涨停数据（Tushare stk_limit）"""
    try:
        df = safe_tushare_call(
            'stk_limit', desc=f'涨停数据{trade_date}', module=MODULE,
            trade_date=trade_date,
            fields='ts_code,trade_date,up_limit,seal_time,fd_amount,first_time,open_times'
        )
        return df if df is not None else pd.DataFrame()
    except Exception as e:
        log(f"⚠️ stk_limit 获取失败: {e}", module=MODULE)
        return pd.DataFrame()


def _load_top_list(trade_date: str) -> pd.DataFrame:
    """加载龙虎榜数据用于振动次数估算"""
    try:
        df = safe_tushare_call(
            'top_list', desc=f'龙虎榜{trade_date}', module=MODULE,
            trade_date=trade_date,
            fields='ts_code,trade_date,net_amount,buy,sell,reason'
        )
        return df if df is not None else pd.DataFrame()
    except Exception as e:
        return pd.DataFrame()


# ══════════════════════════════════════════════════════════
# 主评分接口
# ══════════════════════════════════════════════════════════

def get_sqs(ts_code: str, trade_date: str = None) -> dict:
    """获取单只股票当日SQS评分（优先读缓存）"""
    trade_date = trade_date or get_today_str()
    cache_fp   = os.path.join(TRACK_PATH, f'sqs_{trade_date}.json')
    cache      = safe_json_load(cache_fp, {})
    if ts_code in cache:
        return cache[ts_code]
    return {'sqs': 50, 'sqs_grade': 'B', 'stp': 0.5, 'vi_score': 0.5, 'sp': 0.4}


def batch_score(ts_codes: list, trade_date: str = None) -> dict:
    """批量获取SQS评分，返回 {ts_code: sqs_dict}"""
    trade_date = trade_date or get_today_str()
    cache_fp   = os.path.join(TRACK_PATH, f'sqs_{trade_date}.json')
    cache      = safe_json_load(cache_fp, {})

    missing = [c for c in ts_codes if c not in cache]
    if not missing:
        return {c: cache[c] for c in ts_codes if c in cache}

    # 拉取数据
    limit_df = _load_stk_limit(trade_date)
    basic    = load_basic_cache()

    circ_mv_map = {}
    if not basic.empty and 'circ_mv' in basic.columns:
        for _, row in basic.iterrows():
            circ_mv_map[row['ts_code']] = float(row.get('circ_mv', 0) or 0) / 10000

    results = {}
    if not limit_df.empty:
        for _, row in limit_df.iterrows():
            tc = str(row.get('ts_code', ''))
            if not tc:
                continue

            seal_time    = str(row.get('seal_time',  row.get('first_time', '')) or '')
            fd_amount = float(row.get('fd_amount', 0) or 0) / 10000  # FIX: 元→万元
            open_times   = int(row.get('open_times', 0) or 0)   # 炸板次数（振动）
            circ_mv_wan  = circ_mv_map.get(tc, 0)

            sqs_dict = calc_sqs(seal_time, open_times, fd_amount, circ_mv_wan)
            results[tc] = sqs_dict

    # 合并进缓存
    cache.update(results)
    safe_json_save(cache_fp, cache)

    return {c: cache.get(c, {'sqs': 50, 'sqs_grade': 'B'}) for c in ts_codes}


def enrich_dragon_return_with_sqs(candidates: list, trade_date: str = None) -> list:
    """
    Dragon Return 调用接口：
    给候选列表注入 sqs / sqs_grade 字段，并按 sqs_grade 排序。
    """
    if not candidates:
        return candidates

    trade_date = trade_date or get_today_str()
    ts_codes   = [c.get('ts_code', '') for c in candidates if isinstance(c, dict)]
    score_map  = batch_score(ts_codes, trade_date)

    for item in candidates:
        tc  = item.get('ts_code', '')
        sqs = score_map.get(tc, {'sqs': 50, 'sqs_grade': 'B', 'stp': 0.5})
        item.update(sqs)

    grade_order = {'A': 0, 'B': 1, 'C': 2}
    candidates.sort(key=lambda x: (
        grade_order.get(x.get('sqs_grade', 'C'), 2),
        -x.get('sqs', 0)
    ))
    return candidates


# ══════════════════════════════════════════════════════════
# 主扫描：评分今日全量涨停
# ══════════════════════════════════════════════════════════

def scan(trade_date: str = None) -> list:
    """
    扫描并评分今日全量涨停股，保存评分结果。
    运行时机：16:30（收盘后数据稳定）
    """
    trade_date = trade_date or get_today_str()
    log(f"⭐ SQS 封板质量评分 [{trade_date}]", module=MODULE)

    limit_df = _load_stk_limit(trade_date)
    if limit_df.empty:
        log("  今日无涨停数据", module=MODULE)
        return []

    basic       = load_basic_cache()
    circ_mv_map = {}
    name_map    = {}
    if not basic.empty:
        for _, row in basic.iterrows():
            circ_mv_map[row['ts_code']] = float(row.get('circ_mv', 0) or 0) / 10000
            name_map[row['ts_code']]    = str(row.get('name', ''))

    results = []
    for _, row in limit_df.iterrows():
        tc = str(row.get('ts_code', ''))
        if not tc:
            continue

        seal_time  = str(row.get('seal_time', row.get('first_time', '')) or '')
        fd_amount = float(row.get('fd_amount', 0) or 0) / 10000  # FIX: 元→万元
        open_times = int(row.get('open_times', 0) or 0)
        circ_mv    = circ_mv_map.get(tc, 0)

        sqs_dict = calc_sqs(seal_time, open_times, fd_amount, circ_mv)
        sqs_dict.update({
            'ts_code':    tc,
            'name':       name_map.get(tc, tc[:6]),
            'trade_date': trade_date,
        })
        results.append(sqs_dict)

    results.sort(key=lambda x: -x['sqs'])

    # 保存
    cache_fp = os.path.join(TRACK_PATH, f'sqs_{trade_date}.json')
    cache = {r['ts_code']: r for r in results}
    safe_json_save(cache_fp, cache)

    data = {
        'scan_date': trade_date,
        'count':     len(results),
        'A':         sum(1 for r in results if r['sqs_grade'] == 'A'),
        'B':         sum(1 for r in results if r['sqs_grade'] == 'B'),
        'C':         sum(1 for r in results if r['sqs_grade'] == 'C'),
        'picks':     results[:50],
    }
    fp = os.path.join(TRACK_PATH, f'sqs_report_{trade_date}.json')
    safe_json_save(fp, data)

    log(f"  总涨停: {len(results)}只 | A:{data['A']} B:{data['B']} C:{data['C']}", module=MODULE)
    log(f"  Top3: " + ", ".join(
        f"{r['name']}({r['sqs']:.0f}/{r['sqs_grade']})" for r in results[:3]
    ), module=MODULE)

    return results


if __name__ == '__main__':
    import traceback
    try:
        results = scan()
        print(f"\n完成: {len(results)}只涨停评分")
        for r in results[:5]:
            print(f"  [{r['sqs_grade']}] {r['name']} SQS={r['sqs']:.1f} "
                  f"封板:{r['seal_time']} 振:{r['vi_raw']}次")
    except Exception as e:
        log_error("SQS 异常", e)
        traceback.print_exc()
