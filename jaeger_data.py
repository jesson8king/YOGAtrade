#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 Jaeger Data Layer V1.0 — 数据层统一加固封装
============================================================
解决问题：
  1. 全量快照（5480只股票）单次请求失败率高
     → 分批请求 + 缓存 + 失败标记
  2. Tushare 日线/基本面 频繁超时
     → 带磁盘缓存，当日缓存命中不重复拉取
  3. 基础数据（basic_cache.csv）读取失败时无兜底
     → 自动回退备份文件
  4. 数据字段缺失（name/circ_mv 为 NaN）
     → 全字段默认值填充
  5. 大盘指数实时数据拉取不稳定
     → 双源：Relay快照 + Tushare日线

用法：from jaeger_data import DataLayer
      dl = DataLayer()
      snaps = dl.get_full_snapshot()
      flows = dl.get_fund_flows(['000001', '600519'])
============================================================
"""

import os
import json
import time
import datetime
import threading
import math

try:
    import pandas as pd
    import numpy as np
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

from jaeger_core import (
    log, log_error, get_config, BASE_PATH, TRACK_PATH,
    safe_json_load, safe_json_save, get_today_str,
    relay_post, relay_get_snapshots, relay_get_fund_flows,
    safe_tushare_call, normalize_code
)

CACHE_PATH   = os.path.join(BASE_PATH, 'basic_cache.csv')
BACKUP_PATH  = os.path.join(BASE_PATH, 'basic_cache_backup.csv')
SNAP_CACHE   = os.path.join(TRACK_PATH, 'snapshot_cache.json')
DAILY_CACHE  = os.path.join(TRACK_PATH, 'daily_cache')

os.makedirs(DAILY_CACHE, exist_ok=True)

# 分批请求大小（避免单次请求过大导致超时）
BATCH_SIZE = 200
# 快照缓存有效期（秒）
SNAP_TTL = 55


class DataLayer:
    """数据层统一接口"""

    def __init__(self):
        self._snap_cache   = {}   # {code: (ts, snap_dict)}
        self._basic_df     = None
        self._basic_loaded = False
        self._lock         = threading.Lock()

    # ============================================================
    # A. 基础数据（basic_cache.csv）
    # ============================================================

    def get_basic_df(self, force_reload: bool = False):
        """获取全市场基础数据 DataFrame，带备份回退"""
        if self._basic_df is not None and not force_reload:
            return self._basic_df

        for fpath in [CACHE_PATH, BACKUP_PATH]:
            if not os.path.exists(fpath):
                continue
            try:
                df = pd.read_csv(fpath, dtype={'ts_code': str, 'symbol': str})
                if len(df) >= 3000:
                    # 填充默认值，防止 NaN 导致下游崩溃
                    df['name']     = df.get('name', pd.Series()).fillna(df.get('symbol', ''))
                    df['industry'] = df.get('industry', pd.Series()).fillna('未知')
                    df['circ_mv']  = pd.to_numeric(df.get('circ_mv', 0), errors='coerce').fillna(0)
                    df['pe']       = pd.to_numeric(df.get('pe', 0), errors='coerce').fillna(0)
                    df['pb']       = pd.to_numeric(df.get('pb', 0), errors='coerce').fillna(0)
                    df['turnover_rate'] = pd.to_numeric(
                        df.get('turnover_rate', 0), errors='coerce').fillna(0)
                    self._basic_df = df
                    log(f"✅ basic_cache 加载 {len(df)} 只（来源: {os.path.basename(fpath)}）",
                        module='DataLayer')
                    return df
                else:
                    log(f"⚠️ {fpath} 仅 {len(df)} 行，跳过", module='DataLayer')
            except Exception as e:
                log_error(f"basic_cache 读取失败 {fpath}", e, 'DataLayer')
        
        log("❌ basic_cache 无可用数据，返回空 DataFrame", module='DataLayer')
        return pd.DataFrame()

    def get_stock_info(self, code: str) -> dict:
        """获取单只股票基础信息（从缓存）"""
        df = self.get_basic_df()
        if df.empty:
            return {}
        ts_code = normalize_code(code)
        rows = df[df['ts_code'] == ts_code]
        if rows.empty:
            symbol = ts_code.split('.')[0]
            rows = df[df['symbol'] == symbol] if 'symbol' in df.columns else pd.DataFrame()
        if rows.empty:
            return {}
        row = rows.iloc[0]
        return {
            'ts_code':   ts_code,
            'name':      str(row.get('name', symbol if 'symbol' in row else '')),
            'industry':  str(row.get('industry', '未知')),
            'circ_mv':   float(row.get('circ_mv', 0)),
            'pe':        float(row.get('pe', 0)),
            'pb':        float(row.get('pb', 0)),
        }

    def get_all_codes(self) -> list:
        """获取全市场股票代码列表"""
        df = self.get_basic_df()
        if df.empty:
            return []
        if 'ts_code' in df.columns:
            return df['ts_code'].str.split('.').str[0].tolist()
        return []

    # ============================================================
    # B. 实时快照（分批 + 缓存）
    # ============================================================

    def get_snapshots(self, codes: list, use_cache: bool = True) -> list:
        """
        批量获取实时快照，分批请求避免超时
        返回 list of dict
        """
        if not codes:
            return []
        
        now = time.time()
        result = []
        miss_codes = []
        
        # 先查内存缓存
        if use_cache:
            with self._lock:
                for c in codes:
                    entry = self._snap_cache.get(c)
                    if entry and (now - entry[0]) < SNAP_TTL:
                        result.append(entry[1])
                    else:
                        miss_codes.append(c)
        else:
            miss_codes = list(codes)
        
        if not miss_codes:
            return result
        
        # 分批请求
        fetched = []
        for i in range(0, len(miss_codes), BATCH_SIZE):
            batch = miss_codes[i:i + BATCH_SIZE]
            batch_result = relay_get_snapshots(batch, module='DataLayer')
            fetched.extend(batch_result)
            if i + BATCH_SIZE < len(miss_codes):
                time.sleep(0.1)  # 批次间小停顿，避免Relay过载
        
        # 写入缓存
        with self._lock:
            for snap in fetched:
                code = snap.get('code', '')
                if code:
                    self._snap_cache[code] = (now, snap)
        
        result.extend(fetched)
        return result

    def get_full_market_snapshot(self) -> list:
        """
        获取全市场行情快照（用于盘中扫描）
        分批 + 进度日志
        """
        all_codes = self.get_all_codes()
        if not all_codes:
            log("⚠️ 无可用股票列表", module='DataLayer')
            return []
        
        log(f"📡 开始全市场快照拉取，共 {len(all_codes)} 只...", module='DataLayer')
        all_snaps = []
        total_batches = math.ceil(len(all_codes) / BATCH_SIZE)
        
        for i in range(0, len(all_codes), BATCH_SIZE):
            batch_num = i // BATCH_SIZE + 1
            batch = all_codes[i:i + BATCH_SIZE]
            batch_snaps = relay_get_snapshots(batch, module='DataLayer')
            all_snaps.extend(batch_snaps)
            
            if batch_num % 5 == 0:
                log(f"  进度 {batch_num}/{total_batches} 批次，"
                    f"已获取 {len(all_snaps)} 条", module='DataLayer')
            time.sleep(0.15)  # 限速，避免Relay服务器过载
        
        log(f"✅ 全市场快照完成：{len(all_snaps)}/{len(all_codes)} 只",
            module='DataLayer')
        return all_snaps

    # ============================================================
    # C. 日线数据（带当日磁盘缓存）
    # ============================================================

    def get_daily(self, ts_code: str, days: int = 60) -> 'pd.DataFrame':
        """
        获取日线数据，带磁盘缓存
        当日已拉取过的数据直接读缓存，不重复请求
        """
        if not HAS_PANDAS:
            return None
        
        today = get_today_str()
        cache_file = os.path.join(DAILY_CACHE, f"{ts_code.replace('.', '_')}_{today}.csv")
        
        # 缓存命中
        if os.path.exists(cache_file):
            try:
                df = pd.read_csv(cache_file)
                if not df.empty and len(df) >= min(days - 10, 10):
                    return df.sort_values('trade_date').reset_index(drop=True)
            except Exception:
                pass
        
        # 拉取
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 20)).strftime('%Y%m%d')
        
        df = safe_tushare_call(
            'daily', f'{ts_code}日线', max_retries=3,
            module='DataLayer',
            ts_code=ts_code, start_date=start, end_date=today,
            fields='trade_date,open,high,low,close,vol,amount,pct_chg'
        )
        
        if df is not None and not df.empty:
            df = df.sort_values('trade_date').reset_index(drop=True)
            # 写磁盘缓存
            try:
                df.to_csv(cache_file, index=False)
            except Exception:
                pass
            return df
        
        return pd.DataFrame()

    def get_daily_basic(self, ts_code: str, days: int = 30) -> 'pd.DataFrame':
        """获取日度基础指标（换手率/PE/PB等），带缓存"""
        if not HAS_PANDAS:
            return None
        today = get_today_str()
        cache_file = os.path.join(DAILY_CACHE,
                                  f"{ts_code.replace('.', '_')}_basic_{today}.csv")
        if os.path.exists(cache_file):
            try:
                df = pd.read_csv(cache_file)
                if not df.empty:
                    return df.sort_values('trade_date').reset_index(drop=True)
            except Exception:
                pass
        
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 10)).strftime('%Y%m%d')
        
        df = safe_tushare_call(
            'daily_basic', f'{ts_code}基础指标', max_retries=3,
            module='DataLayer',
            ts_code=ts_code, start_date=start, end_date=today,
            fields='trade_date,turnover_rate,turnover_rate_f,volume_ratio,pe,pb,circ_mv'
        )
        if df is not None and not df.empty:
            df = df.sort_values('trade_date').reset_index(drop=True)
            try:
                df.to_csv(cache_file, index=False)
            except Exception:
                pass
            return df
        return pd.DataFrame()

    def get_moneyflow(self, ts_code: str, days: int = 20) -> 'pd.DataFrame':
        """获取个股资金流向历史"""
        today = get_today_str()
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 10)).strftime('%Y%m%d')
        
        df = safe_tushare_call(
            'moneyflow', f'{ts_code}资金流', max_retries=3,
            module='DataLayer',
            ts_code=ts_code, start_date=start, end_date=today
        )
        if df is not None and not df.empty:
            return df.sort_values('trade_date').reset_index(drop=True)
        return pd.DataFrame()

    # ============================================================
    # D. 指数行情（双源降级）
    # ============================================================

    def get_index_daily(self, ts_code: str = '000300.SH', days: int = 20) -> 'pd.DataFrame':
        """
        获取指数日线，带双源降级
        主源：Tushare index_daily
        备源：Tushare daily（部分指数兼容）
        """
        today = get_today_str()
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 10)).strftime('%Y%m%d')
        
        df = safe_tushare_call(
            'index_daily', f'{ts_code}指数', max_retries=3,
            module='DataLayer',
            ts_code=ts_code, start_date=start, end_date=today,
            fields='trade_date,open,high,low,close,vol,amount,pct_chg'
        )
        if df is not None and not df.empty:
            return df.sort_values('trade_date').reset_index(drop=True)
        
        # 备源降级
        log(f"⚠️ {ts_code} index_daily 失败，尝试 daily 接口", module='DataLayer')
        df = safe_tushare_call(
            'daily', f'{ts_code}日线备源', max_retries=2,
            module='DataLayer',
            ts_code=ts_code, start_date=start, end_date=today
        )
        if df is not None and not df.empty:
            return df.sort_values('trade_date').reset_index(drop=True)
        
        return pd.DataFrame()

    def get_hs300_pct_today(self) -> float:
        """
        获取沪深300今日涨跌幅（用于 Panic Dip L1 判断）
        主源：Relay 实时快照
        备源：Tushare 最新日线
        """
        # 主源：Relay 实时快照
        snap_list = relay_get_snapshots(['000300'], module='DataLayer')
        if snap_list:
            snap = snap_list[0]
            price = float(snap.get('price', 0))
            pre   = float(snap.get('pre_close', 0))
            if price > 0 and pre > 0:
                return (price - pre) / pre * 100
        
        # 备源：Tushare 日线
        df = self.get_index_daily('000300.SH', days=3)
        if not df.empty and len(df) >= 2:
            latest = df.iloc[-1]
            return float(latest.get('pct_chg', 0))
        
        log("⚠️ 无法获取沪深300实时涨跌幅，返回 0", module='DataLayer')
        return 0.0

    # ============================================================
    # E. 交易日历
    # ============================================================

    def get_latest_trade_date(self) -> str:
        """获取最近一个已完成交易日的日期"""
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        today_str = now_bj.strftime('%Y%m%d')
        start_str = (now_bj - datetime.timedelta(days=10)).strftime('%Y%m%d')
        
        cal = safe_tushare_call(
            'trade_cal', '交易日历', max_retries=3,
            module='DataLayer',
            exchange='SSE', start_date=start_str, end_date=today_str,
            fields='cal_date,is_open'
        )
        if cal is None or (HAS_PANDAS and cal.empty):
            log("⚠️ 交易日历获取失败，使用今日日期", module='DataLayer')
            return today_str
        
        open_days = cal[cal['is_open'] == 1].sort_values('cal_date', ascending=False)
        if open_days.empty:
            return today_str
        
        latest = str(open_days.iloc[0]['cal_date'])
        # 如果今天是交易日且未收盘，回退到上一个交易日
        if latest == today_str and now_bj.hour < 16:
            if len(open_days) >= 2:
                latest = str(open_days.iloc[1]['cal_date'])
                log(f"📅 未收盘，回退至: {latest}", module='DataLayer')
        return latest

    # ============================================================
    # F. 缓存清理
    # ============================================================

    def clear_daily_cache(self, days_ago: int = 3):
        """清理超过N天的日线缓存文件"""
        cutoff = datetime.datetime.now() - datetime.timedelta(days=days_ago)
        count = 0
        for fname in os.listdir(DAILY_CACHE):
            fpath = os.path.join(DAILY_CACHE, fname)
            try:
                mtime = datetime.datetime.fromtimestamp(os.path.getmtime(fpath))
                if mtime < cutoff:
                    os.remove(fpath)
                    count += 1
            except Exception:
                pass
        if count > 0:
            log(f"🧹 清理 {count} 个过期缓存文件", module='DataLayer')


# 全局单例
_data_layer = None
_dl_lock = threading.Lock()

def get_data_layer() -> DataLayer:
    """获取 DataLayer 全局单例"""
    global _data_layer
    with _dl_lock:
        if _data_layer is None:
            _data_layer = DataLayer()
        return _data_layer
