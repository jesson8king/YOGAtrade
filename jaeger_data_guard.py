#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
jaeger_data_guard.py  ── 数据访问兼容层
为加固版策略脚本（dragon_return / panic_dip 等）提供统一数据接口。
底层复用 jaeger_core.get_tushare_pro / safe_tushare_call。
"""

import os
import datetime
import pandas as pd
import numpy as np

from yoga_config import CFG
from jaeger_core import get_tushare_pro, safe_tushare_call

# ── 基础缓存路径 ──
_BASIC_CACHE = os.path.join(CFG.BASE_PATH, 'basic_cache.csv')
_DAILY_CACHE = os.path.join(CFG.TRACK_PATH, 'daily_cache')
os.makedirs(_DAILY_CACHE, exist_ok=True)

# ─────────────────────────────────────────────
# get_pro
# ─────────────────────────────────────────────
def get_pro():
    """返回 tushare pro 对象，失败返回 None"""
    try:
        return get_tushare_pro()
    except Exception:
        return None


# ─────────────────────────────────────────────
# load_basic_cache
# ─────────────────────────────────────────────
_BASIC_CACHE_DF: pd.DataFrame = None

def load_basic_cache() -> pd.DataFrame:
    global _BASIC_CACHE_DF
    if _BASIC_CACHE_DF is not None and not _BASIC_CACHE_DF.empty:
        return _BASIC_CACHE_DF
    """
    读取 basic_cache.csv，返回 DataFrame。
    失败或为空时返回 empty DataFrame（调用方检查 .empty）。
    """
    try:
        if not os.path.exists(_BASIC_CACHE):
            backup = _BASIC_CACHE.replace('.csv', '_backup.csv')
            if os.path.exists(backup):
                df = pd.read_csv(backup, dtype=str)
            else:
                return pd.DataFrame()
        else:
            df = pd.read_csv(_BASIC_CACHE, dtype=str)
        if df.empty:
            return pd.DataFrame()
        _BASIC_CACHE_DF = df
        return df
    except Exception:
        return pd.DataFrame()


# ─────────────────────────────────────────────
# get_latest_trade_date
# ─────────────────────────────────────────────
def get_latest_trade_date() -> str:
    """
    返回最近交易日字符串 YYYYMMDD。
    优先从 tushare trade_cal 查询，降级返回今日。
    """
    try:
        pro = get_pro()
        if pro is None:
            raise RuntimeError("pro is None")
        today = datetime.datetime.now().strftime('%Y%m%d')
        df = pro.trade_cal(exchange='SSE', end_date=today, is_open='1', fields='cal_date')
        if df is not None and not df.empty:
            return df['cal_date'].max()
    except Exception:
        pass
    return datetime.datetime.now().strftime('%Y%m%d')


# ─────────────────────────────────────────────
# fetch_daily
# ─────────────────────────────────────────────
def fetch_daily(ts_code: str, days: int = 65) -> pd.DataFrame:
    """
    获取单只股票日线数据，含本地缓存（当日有效）。
    返回按 trade_date 升序排列的 DataFrame，失败返回 empty DataFrame。
    列：trade_date, open, high, low, close, vol, amount, pct_chg, pre_close
    """
    # 本地缓存路径
    today_str = datetime.datetime.now().strftime('%Y%m%d')
    cache_file = os.path.join(_DAILY_CACHE, f"{ts_code}_{today_str}.csv")

    if os.path.exists(cache_file):
        try:
            df = pd.read_csv(cache_file)
            if not df.empty:
                return df
        except Exception:
            pass

    try:
        start = (datetime.datetime.now() - datetime.timedelta(days=int(days * 1.6))).strftime('%Y%m%d')
        end   = today_str
        df = safe_tushare_call(
            'daily',
            desc=f'fetch_daily {ts_code}',
            ts_code=ts_code,
            start_date=start,
            end_date=end,
            fields='trade_date,open,high,low,close,vol,amount,pct_chg,pre_close'
        )
        if df is None or df.empty:
            return pd.DataFrame()

        # 数值转换
        for col in ['open', 'high', 'low', 'close', 'vol', 'amount', 'pct_chg', 'pre_close']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        df = df.sort_values('trade_date').reset_index(drop=True)
        df = df.tail(days).reset_index(drop=True)

        # 写缓存
        try:
            df.to_csv(cache_file, index=False)
        except Exception:
            pass

        return df
    except Exception:
        return pd.DataFrame()


# ─────────────────────────────────────────────
# calc_ma
# ─────────────────────────────────────────────
def calc_ma(series: pd.Series, n: int) -> pd.Series:
    """简单移动平均"""
    return series.rolling(window=n, min_periods=n).mean()


# ─────────────────────────────────────────────
# calc_atr
# ─────────────────────────────────────────────
def calc_atr(df: pd.DataFrame, period: int = 14) -> float:
    """
    计算 ATR（平均真实波幅），返回最新一期 float。
    需要 df 含 high / low / close 列。
    """
    try:
        high  = pd.to_numeric(df['high'],  errors='coerce')
        low   = pd.to_numeric(df['low'],   errors='coerce')
        close = pd.to_numeric(df['close'], errors='coerce')
        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low  - prev_close).abs(),
        ], axis=1).max(axis=1)
        atr = tr.rolling(window=period, min_periods=1).mean()
        val = atr.iloc[-1]
        return float(val) if not pd.isna(val) else 0.0
    except Exception:
        return 0.0


# ─────────────────────────────────────────────
# is_st
# ─────────────────────────────────────────────
def is_st(ts_code: str) -> bool:
    """
    判断是否 ST / *ST 股票。
    直接从 basic_cache name 字段判断，无需网络请求。
    """
    try:
        df = load_basic_cache()
        if df.empty:
            return False
        row = df[df['ts_code'] == ts_code]
        if row.empty:
            return False
        name = str(row['name'].values[0]).upper()
        return 'ST' in name
    except Exception:
        return False


# ─────────────────────────────────────────────
# is_kcb  (科创板)
# ─────────────────────────────────────────────
def is_kcb(ts_code: str) -> bool:
    """判断是否科创板（688 开头）"""
    return ts_code.startswith('688')


# ─────────────────────────────────────────────
# get_csi300_today_chg  (Bug fix 2026-03-18)
# ─────────────────────────────────────────────
def get_csi300_today_chg() -> float:
    """
    获取沪深300当日涨跌幅(%)。
    优先 tushare index_daily，降级返回 0.0。
    """
    try:
        today = get_latest_trade_date()
        df = safe_tushare_call(
            'index_daily',
            desc='csi300_chg',
            ts_code='000300.SH',
            start_date=today,
            end_date=today,
            fields='trade_date,pct_chg'
        )
        if df is not None and not df.empty:
            return float(df['pct_chg'].iloc[0])
    except Exception:
        pass
    return 0.0


# ─────────────────────────────────────────────
# get_stock_name  (Bug fix 2026-03-18)
# ─────────────────────────────────────────────
def get_stock_name(ts_code: str) -> str:
    """从 basic_cache 读取股票名称，失败返回 ts_code 本身"""
    try:
        df = load_basic_cache()
        if df.empty:
            return ts_code
        row = df[df['ts_code'] == ts_code]
        if row.empty:
            return ts_code
        return str(row['name'].values[0])
    except Exception:
        return ts_code
