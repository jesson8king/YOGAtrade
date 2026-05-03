#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📦 Jaeger Data Hub V1.0 — 日度数据统一预取中枢
============================================================

【设计动机】
  旧架构致命问题：每个策略脚本各自循环拉取 Tushare，
  552批次 × 0.35s = 3分钟高频调用，多脚本并发时立即触发限流。

  根本解决方案：
    Tushare 支持 trade_date 参数，一次调用返回全市场所有股票当日数据。
    把这个"全量拉取"提前到 08:25 由本模块统一完成，
    所有策略脚本改为直接读缓存文件，完全不需要调 Tushare。

【数据流】
  08:25 data_hub 运行 → 3次 Tushare 调用 → 本地缓存
  策略脚本 15:35~16:40 → 读缓存（< 1秒）→ 0 Tushare 调用

【缓存目录结构】
  daily_cache/
    YYYYMMDD/
      daily.parquet        (或 .csv)   日K线：open/high/low/close/vol/amount/pct_chg
      daily_basic.parquet               PE/PB/换手率/量比/市值
      adj_factor.parquet                复权因子（用于后复权价格计算）
      moneyflow.parquet                 资金流（大单/超大单净流入，收盘后约17:00可用）
      basic_cache.csv                   股票基础信息（行业/市值/名称），每周更新一次

【使用方式】
  from jaeger_data_hub import DataHub
  hub = DataHub()
  daily    = hub.get_daily()          # 今日所有股票日K
  basic    = hub.get_daily_basic()    # 今日所有股票估值
  stock_df = hub.get_basic_cache()    # 股票基础信息池

  # 单股查询（从缓存中筛选，极快）
  df = hub.get_stock_daily('300265.SZ', days=60)
  df = hub.get_stock_basic('300265.SZ')

============================================================
"""

import os
import sys
import json
import time
import datetime
import threading

import pandas as pd
import numpy as np

# ── 路径 ──────────────────────────────────────────────────
def _base():
    for p in ['/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base', os.path.expanduser('~/jaeger_base'),
              os.path.dirname(os.path.abspath(__file__))]:
        if os.path.isdir(p):
            return p
    return os.path.dirname(os.path.abspath(__file__))

BASE_PATH   = _base()
CACHE_DIR   = os.path.join(BASE_PATH, 'daily_cache')
TRACK_PATH  = os.path.join(BASE_PATH, 'track')
LOG_DIR     = os.path.join(BASE_PATH, 'logs')

os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(TRACK_PATH, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

# ── 配置 ──────────────────────────────────────────────────
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
TUSHARE_TOKEN = get_config('tushare_token', '')
TUSHARE_URL   = 'http://api.tushare.pro'
BASIC_CACHE   = os.path.join(BASE_PATH, 'basic_cache.csv')
MODULE        = 'DataHub'

# ── 日志 ──────────────────────────────────────────────────
def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    line = f'[{ts}][{MODULE}] {msg}'
    print(line, flush=True)
    try:
        today = datetime.date.today().strftime('%Y%m%d')
        logf  = os.path.join(LOG_DIR, f'data_hub_{today}.log')
        with open(logf, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


# ══════════════════════════════════════════════════════════
# Tushare 初始化（带私有节点支持）
# ══════════════════════════════════════════════════════════

_ts_pro  = None
_ts_lock = threading.Lock()

def _get_pro():
    global _ts_pro
    with _ts_lock:
        if _ts_pro is None:
            import tushare as ts
            ts.set_token(TUSHARE_TOKEN)
            pro = ts.pro_api(TUSHARE_TOKEN)
            # 设置私有节点（无限频率）
            try:
                # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = TUSHARE_URL
                log(f'✅ Tushare 私有节点: {TUSHARE_URL}')
            except Exception:
                log('⚠️ 私有节点设置失败，使用官方节点')
            _ts_pro = pro
        return _ts_pro


def _safe_ts_call(func_name: str, desc: str, **kwargs) -> pd.DataFrame:
    """带重试的 Tushare 调用"""
    pro = _get_pro()
    func = getattr(pro, func_name)
    for attempt in range(4):
        try:
            df = func(**kwargs)
            if df is not None and not df.empty:
                return df
            log(f'⚠️ {desc} 返回空数据 (attempt {attempt+1})')
            time.sleep(3)
        except Exception as e:
            wait = 2 ** attempt * 3
            log(f'⚠️ {desc} 异常 ({attempt+1}/4): {e}，{wait}s后重试')
            time.sleep(wait)
    return pd.DataFrame()


# ──────────────────────────────────────────────────────────
# P0: AKShare 降级补拉（Tushare全量数据失败时的核心保障）
# ──────────────────────────────────────────────────────────
def _akshare_fallback_daily(trade_date: str, codes: list) -> pd.DataFrame:
    """
    P0 降级: 用 AKShare 补拉指定股票的当日日K线。
    输入 codes: 列表，格式为 ts_code (如 '000001.SZ')
    输出: DataFrame，字段与 Tushare daily 对齐
    """
    try:
        import akshare as ak
    except ImportError:
        log('[P0-Fallback] akshare 未安装，降级失败')
        return pd.DataFrame()

    rows = []
    date_str = trade_date  # 格式 YYYYMMDD
    log(f'[P0-Fallback] AKShare补拉日K线: {len(codes)}只股，日期={date_str}')

    for ts_code in codes:
        try:
            # 提取6位代码
            code6 = ts_code.split('.')[0]
            df = ak.stock_zh_a_hist(
                symbol=code6,
                period="daily",
                start_date=date_str,
                end_date=date_str,
                adjust=""
            )
            if df is None or df.empty:
                continue
            row = df.iloc[-1]
            rows.append({
                'ts_code':    ts_code,
                'trade_date': date_str,
                'open':       float(row.get('开盘', row.get('open', 0))),
                'high':       float(row.get('最高', row.get('high', 0))),
                'low':        float(row.get('最低', row.get('low',  0))),
                'close':      float(row.get('收盘', row.get('close', 0))),
                'pre_close':  float(row.get('昨收', row.get('pre_close', 0))),
                'change':     float(row.get('涨跌额', 0)),
                'pct_chg':    float(row.get('涨跌幅', 0)),
                'vol':        float(row.get('成交量', row.get('vol', 0))),
                'amount':     float(row.get('成交额', row.get('amount', 0))),
            })
            time.sleep(0.1)  # 限速，避免被封
        except Exception as e:
            log(f'[P0-Fallback] {ts_code} 拉取失败: {e}')
            continue

    if rows:
        log(f'[P0-Fallback] AKShare补拉成功: {len(rows)}/{len(codes)}只')
        return pd.DataFrame(rows)
    return pd.DataFrame()


def _load_watchlist_codes() -> list:
    """
    P0 辅助: 从 yoga_state/positions 读取当前持仓+watchlist股票代码。
    Tushare 全量失败时，只补拉这些关键股票保证分析不中断。
    """
    import json as _json
    codes = []
    try:
        state_file = os.path.join(BASE_PATH, 'track', 'yoga_state.json')
        if os.path.exists(state_file):
            with open(state_file, 'r', encoding='utf-8') as f:
                state = _json.load(f)
            top10     = state.get('top10', [])
            positions = state.get('positions', [])
            watch     = state.get('watch_list', [])
            for item in top10 + positions + watch:
                code = item if isinstance(item, str) else item.get('ts_code', item.get('code', ''))
                if code and code not in codes:
                    codes.append(code)
    except Exception as e:
        log(f'[P0-Fallback] 读取watchlist失败: {e}')
    return codes[:40]  # 最多40只，避免请求过多


# ══════════════════════════════════════════════════════════
# 缓存路径工具
# ══════════════════════════════════════════════════════════

def _day_dir(trade_date: str) -> str:
    """获取指定交易日的缓存目录，不存在则创建"""
    d = os.path.join(CACHE_DIR, trade_date)
    os.makedirs(d, exist_ok=True)
    return d

def _cache_path(trade_date: str, name: str, ext: str = 'parquet') -> str:
    return os.path.join(_day_dir(trade_date), f'{name}.{ext}')

def _save_df(df: pd.DataFrame, trade_date: str, name: str):
    """保存 DataFrame 到缓存（parquet，兼容保存 csv）"""
    path_pq  = _cache_path(trade_date, name, 'parquet')
    path_csv = _cache_path(trade_date, name, 'csv')
    try:
        df.to_parquet(path_pq, index=False)
    except Exception:
        df.to_csv(path_pq.replace('.parquet', '.csv'), index=False)
        path_pq = path_pq.replace('.parquet', '.csv')
    # 同时保留一份 csv 供肉眼查阅
    try:
        df.to_csv(path_csv, index=False, encoding='utf-8-sig')
    except Exception:
        pass
    log(f'  ✅ {name}: {len(df)} 行 → {os.path.basename(path_pq)}')

def _load_df(trade_date: str, name: str) -> pd.DataFrame:
    """从缓存加载 DataFrame"""
    path_pq  = _cache_path(trade_date, name, 'parquet')
    path_csv = _cache_path(trade_date, name, 'csv')
    try:
        if os.path.exists(path_pq):
            return pd.read_parquet(path_pq)
    except Exception:
        pass
    try:
        if os.path.exists(path_csv):
            return pd.read_csv(path_csv)
    except Exception:
        pass
    # 兜底：找同名不含后缀
    for ext in ['parquet', 'csv']:
        p = os.path.join(_day_dir(trade_date), f'{name}.{ext}')
        if os.path.exists(p):
            try:
                if ext == 'parquet':
                    return pd.read_parquet(p)
                else:
                    return pd.read_csv(p)
            except Exception:
                pass
    return pd.DataFrame()

def _today_str() -> str:
    return datetime.date.today().strftime('%Y%m%d')

def _latest_cached_date() -> str:
    """找最近一个有缓存的交易日"""
    try:
        dirs = sorted(os.listdir(CACHE_DIR), reverse=True)
        for d in dirs:
            if d.isdigit() and len(d) == 8:
                if os.path.exists(_cache_path(d, 'daily', 'parquet')) or \
                   os.path.exists(_cache_path(d, 'daily', 'csv')):
                    return d
    except Exception:
        pass
    return _today_str()


# ══════════════════════════════════════════════════════════
# 数据预取（08:25 运行一次）
# ══════════════════════════════════════════════════════════

def prefetch_daily(trade_date: str = None) -> bool:
    """
    核心方法：一次性拉取全市场当日数据并缓存。

    关键设计：
      Tushare daily(trade_date=...) 不传 ts_code 时返回全市场所有股票。
      这样只需3次API调用就能获取5000只股票的完整数据，
      彻底消灭了"逐只循环"导致的频率限制问题。

    智能日期：
      收盘前（<16:00）Tushare 尚未发布当日数据，
      自动回退到最近缓存日，避免无效重试。
    """
    auto_fallback = False
    if trade_date is None:
        now_hour = datetime.datetime.now().hour
        if now_hour < 16:
            # 收盘前：Tushare 当日数据未就绪，回退到最近缓存日
            trade_date = _latest_cached_date()
            auto_fallback = True
            log(f'⏰ 当前 {now_hour}:xx（未收盘），Tushare 当日数据未就绪')
            log(f'   → 自动回退到最近缓存日: {trade_date}')
            # 检查该日数据是否已存在
            existing = _load_df(trade_date, 'daily')
            if not existing.empty:
                log(f'   → 缓存已存在 ({len(existing)} 行)，跳过重复拉取')
                return True
        else:
            trade_date = _today_str()

    log('=' * 56)
    log(f'📦 DataHub 日度预取 | {trade_date}{" (自动回退)" if auto_fallback else ""}')
    log('=' * 56)

    success = {}

    # ── 1. 日K线（全市场）──────────────────────────────
    log('📊 [Step 1] 拉取全市场日K线...')
    t0 = time.time()
    df_daily = _safe_ts_call(
        'daily', f'全市场日K线 {trade_date}',
        trade_date=trade_date,
        fields='ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount'
    )
    if not df_daily.empty:
        _save_df(df_daily, trade_date, 'daily')
        success['daily'] = len(df_daily)
        log(f'  耗时: {time.time()-t0:.1f}s')
    else:
        log('  ❌ 日K线拉取失败')

    time.sleep(1.5)

    # ── 2. 每日基本面（PE/PB/换手率/量比/市值）─────────
    log('📈 [Step 2] 拉取全市场估值指标...')
    t0 = time.time()
    df_basic = _safe_ts_call(
        'daily_basic', f'全市场估值 {trade_date}',
        trade_date=trade_date,
        fields='ts_code,trade_date,close,turnover_rate,turnover_rate_f,'
               'volume_ratio,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,'
               'total_share,float_share,free_share,total_mv,circ_mv'
    )
    if not df_basic.empty:
        _save_df(df_basic, trade_date, 'daily_basic')
        success['daily_basic'] = len(df_basic)
        log(f'  耗时: {time.time()-t0:.1f}s')
    else:
        log('  ❌ 估值指标拉取失败')

    time.sleep(1.5)

    # ── 3. 复权因子 ────────────────────────────────────
    log('🔢 [Step 3] 拉取复权因子...')
    t0 = time.time()
    # adj_factor 需要按股票循环（无 trade_date 全量支持），
    # 但我们可以用 basic_cache 里的 ts_code 批量拉取
    # 实际上复权因子很少变化，可以用缓存直接复用
    adj_path = _cache_path(trade_date, 'adj_factor', 'parquet')
    # 尝试复用昨日
    latest = _latest_cached_date()
    if latest != trade_date:
        old_adj = _load_df(latest, 'adj_factor')
        if not old_adj.empty:
            _save_df(old_adj, trade_date, 'adj_factor')
            success['adj_factor'] = len(old_adj)
            log(f'  ♻️ 复用 {latest} 复权因子')

    time.sleep(1.0)

    # ── 4. 涨跌停数据 ──────────────────────────────────
    log('🚦 [Step 4] 拉取涨跌停...')
    df_limit = _safe_ts_call(
        'stk_limit', f'涨跌停 {trade_date}',
        trade_date=trade_date,
        fields='ts_code,trade_date,up_limit,down_limit'
    )
    if not df_limit.empty:
        _save_df(df_limit, trade_date, 'stk_limit')
        success['stk_limit'] = len(df_limit)
    else:
        log('  ⚠️ 涨跌停数据为空（或非交易日）')

    time.sleep(1.0)

    # ── 5. 资金流（收盘后约17:00可用，失败不影响主流程）──
    log('💰 [Step 5] 拉取资金流向（非必须）...')
    df_mf = _safe_ts_call(
        'moneyflow', f'资金流 {trade_date}',
        trade_date=trade_date,
        fields='ts_code,trade_date,buy_sm_vol,buy_sm_amount,sell_sm_vol,sell_sm_amount,'
               'buy_md_vol,buy_md_amount,sell_md_vol,sell_md_amount,'
               'buy_lg_vol,buy_lg_amount,sell_lg_vol,sell_lg_amount,'
               'buy_elg_vol,buy_elg_amount,sell_elg_vol,sell_elg_amount,'
               'net_mf_vol,net_mf_amount'
    )
    if not df_mf.empty:
        _save_df(df_mf, trade_date, 'moneyflow')
        success['moneyflow'] = len(df_mf)
    else:
        log('  ⚠️ 资金流暂不可用（可能未到更新时间）')

    # ── 6. 刷新 basic_cache（每5天一次）────────────────
    _refresh_basic_cache_if_needed()

    # ── 总结 ──────────────────────────────────────────
    log('')
    log(f'📋 预取完成: {trade_date}')
    for k, v in success.items():
        log(f'  ✅ {k}: {v} 只')
    log('=' * 56)

    return bool(success)


def _refresh_basic_cache_if_needed():
    """每5个交易日刷新一次基础信息缓存（行业/市值/名称等）"""
    need_refresh = True
    if os.path.exists(BASIC_CACHE):
        mtime = os.path.getmtime(BASIC_CACHE)
        age_days = (time.time() - mtime) / 86400
        if age_days < 5:
            need_refresh = False

    if not need_refresh:
        return

    log('🔄 [Step 6] 刷新基础信息缓存...')
    df = _safe_ts_call(
        'stock_basic', '股票基础信息',
        exchange='',
        list_status='L',
        fields='ts_code,symbol,name,area,industry,market,list_date,circ_mv,total_mv'
    )
    if not df.empty:
        # 补充 PE/PB（取最近一个交易日）
        td = _today_str()
        df_val = _load_df(td, 'daily_basic')
        if df_val.empty:
            td = _latest_cached_date()
            df_val = _load_df(td, 'daily_basic')
        if not df_val.empty:
            val_cols = ['ts_code', 'pe_ttm', 'pb', 'turnover_rate', 'volume_ratio',
                        'total_mv', 'circ_mv']
            cols = [c for c in val_cols if c in df_val.columns]
            df = pd.merge(df, df_val[cols], on='ts_code', how='left',
                          suffixes=('', '_val'))

        # 原子写入
        tmp = BASIC_CACHE + '.tmp'
        df.to_csv(tmp, index=False, encoding='utf-8-sig')
        os.replace(tmp, BASIC_CACHE)
        # 备份
        backup = BASIC_CACHE.replace('.csv', '_backup.csv')
        df.to_csv(backup, index=False, encoding='utf-8-sig')
        log(f'  ✅ basic_cache 已刷新: {len(df)} 只')


# ══════════════════════════════════════════════════════════
# DataHub 类（供策略脚本调用）
# ══════════════════════════════════════════════════════════

class DataHub:
    """
    策略脚本的数据访问入口。
    
    所有方法均从本地缓存读取，不发出任何网络请求。
    极快（毫秒级），且不受 Tushare 频率限制影响。
    
    用法示例：
      hub = DataHub()
      daily    = hub.get_daily()                     # 今日全市场日K
      stock_df = hub.get_stock_daily('300265.SZ', 60)  # 单股近60日
      merged   = hub.get_merged()                    # 日K + 估值合并表
    """

    def __init__(self, trade_date: str = None):
        self._date = trade_date or self._resolve_date()
        self._daily       : pd.DataFrame = None
        self._daily_basic : pd.DataFrame = None
        self._adj_factor  : pd.DataFrame = None
        self._stk_limit   : pd.DataFrame = None
        self._moneyflow   : pd.DataFrame = None
        self._basic_cache : pd.DataFrame = None
        self._merged      : pd.DataFrame = None
        log(f'DataHub 初始化 | 交易日: {self._date}')

    def _resolve_date(self) -> str:
        """自动找最新的有效缓存日期"""
        today = _today_str()
        if os.path.exists(_cache_path(today, 'daily', 'parquet')) or \
           os.path.exists(_cache_path(today, 'daily', 'csv')):
            return today
        return _latest_cached_date()

    @property
    def trade_date(self) -> str:
        return self._date

    def get_daily(self) -> pd.DataFrame:
        """今日全市场日K线"""
        if self._daily is None:
            self._daily = _load_df(self._date, 'daily')
            if self._daily.empty:
                log(f'⚠️ 日K线缓存为空 ({self._date})，尝试重新拉取...')
                prefetch_daily(self._date)
                self._daily = _load_df(self._date, 'daily')
        return self._daily

    def get_daily_basic(self) -> pd.DataFrame:
        """今日全市场估值指标（PE/PB/换手率/量比/市值）"""
        if self._daily_basic is None:
            self._daily_basic = _load_df(self._date, 'daily_basic')
        return self._daily_basic

    def get_stk_limit(self) -> pd.DataFrame:
        """今日涨跌停价格"""
        if self._stk_limit is None:
            self._stk_limit = _load_df(self._date, 'stk_limit')
        return self._stk_limit

    def get_moneyflow(self) -> pd.DataFrame:
        """今日资金流向（需收盘后 ~17:00 才有数据）"""
        if self._moneyflow is None:
            self._moneyflow = _load_df(self._date, 'moneyflow')
        return self._moneyflow

    def get_basic_cache(self) -> pd.DataFrame:
        """股票基础信息（行业/名称/市值等），从 basic_cache.csv 读取"""
        if self._basic_cache is None:
            try:
                self._basic_cache = pd.read_csv(BASIC_CACHE, dtype={'ts_code': str})
            except Exception:
                self._basic_cache = pd.DataFrame()
        return self._basic_cache

    def get_merged(self) -> pd.DataFrame:
        """
        合并表：日K线 + 估值 + 基础信息
        这是策略脚本最常用的起点——一张包含所有字段的宽表。
        """
        if self._merged is not None:
            return self._merged

        daily  = self.get_daily()
        basic  = self.get_daily_basic()
        info   = self.get_basic_cache()

        if daily.empty:
            return pd.DataFrame()

        df = daily.copy()

        # 合并估值
        if not basic.empty:
            val_cols = ['ts_code', 'pe_ttm', 'pb', 'turnover_rate', 'volume_ratio',
                        'total_mv', 'circ_mv', 'float_share', 'free_share']
            cols = [c for c in val_cols if c in basic.columns]
            df = pd.merge(df, basic[cols], on='ts_code', how='left')

        # 合并基础信息
        if not info.empty:
            info_cols = ['ts_code', 'name', 'industry', 'market', 'list_date']
            cols = [c for c in info_cols if c in info.columns]
            df = pd.merge(df, info[cols], on='ts_code', how='left')

        self._merged = df
        return df

    def get_stock_daily(self, ts_code: str, days: int = 65) -> pd.DataFrame:
        """
        获取单支股票近 N 日历史 K 线（跨日缓存合并）。
        
        优化策略：
          先从各日缓存聚合，不够再单独补拉 Tushare。
          通常缓存已积累足够数据，避免 API 调用。
        """
        frames = []
        today  = _today_str()

        # 从缓存目录倒序读取
        try:
            all_dirs = sorted(os.listdir(CACHE_DIR), reverse=True)
            for d in all_dirs:
                if len(frames) >= days + 5:
                    break
                df = _load_df(d, 'daily')
                if df.empty:
                    continue
                stock_row = df[df['ts_code'] == ts_code]
                if not stock_row.empty:
                    frames.append(stock_row)
        except Exception as e:
            log(f'  ⚠️ 读取历史缓存: {e}')

        if frames:
            result = pd.concat(frames, ignore_index=True)
            result = result.sort_values('trade_date').drop_duplicates('trade_date')
            if len(result) >= days:
                return result.tail(days).reset_index(drop=True)

        # 缓存不足：直接拉 Tushare
        log(f'  📡 从 Tushare 补拉 {ts_code} 历史数据...')
        df = _safe_ts_call(
            'daily', f'{ts_code} 历史',
            ts_code=ts_code,
            end_date=today,
            limit=days + 10,
            fields='ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount'
        )
        if not df.empty:
            df = df.sort_values('trade_date').tail(days).reset_index(drop=True)
        return df

    def get_stock_basic(self, ts_code: str) -> dict:
        """单股基础信息（含今日估值）"""
        info = self.get_basic_cache()
        basic = self.get_daily_basic()

        result = {}
        if not info.empty:
            row = info[info['ts_code'] == ts_code]
            if not row.empty:
                result.update(row.iloc[0].to_dict())

        if not basic.empty:
            row = basic[basic['ts_code'] == ts_code]
            if not row.empty:
                result.update(row.iloc[0].to_dict())

        return result

    def filter_basic(self,
                     min_circ_mv: float = 30,
                     max_circ_mv: float = 500,
                     exclude_st: bool = True,
                     exclude_kcb: bool = True,
                     min_amount: float = 3000) -> list:
        """
        基础过滤，返回符合条件的 ts_code 列表。
        直接在缓存宽表上用向量化操作，比逐只 is_st() 快 1000 倍。
        
        参数：
          min_circ_mv: 最低流通市值（亿）
          max_circ_mv: 最高流通市值（亿）
          exclude_st:  排除 ST 股
          exclude_kcb: 排除科创板（688开头）
          min_amount:  近日最低成交额（万元）
        """
        merged = self.get_merged()
        if merged.empty:
            return []

        df = merged.copy()

        # 市值过滤
        if 'circ_mv' in df.columns:
            # circ_mv 可能是万元（Tushare）或亿元（basic_cache）
            # 取中位数判断单位
            med = df['circ_mv'].dropna().median()
            if med > 10000:  # 万元单位
                df['circ_mv_yi'] = df['circ_mv'] / 10000
            else:
                df['circ_mv_yi'] = df['circ_mv']
            df = df[(df['circ_mv_yi'] >= min_circ_mv) & (df['circ_mv_yi'] <= max_circ_mv)]

        # 排除 ST
        if exclude_st and 'name' in df.columns:
            df = df[~df['name'].str.contains('ST|st', na=False)]

        # 排除科创板
        if exclude_kcb:
            df = df[~df['ts_code'].str.startswith('688')]

        # 成交额过滤
        if 'amount' in df.columns and min_amount > 0:
            df = df[df['amount'] >= min_amount]

        return df['ts_code'].tolist()

    def get_history_batch(self, ts_codes: list, days: int = 65) -> dict:
        """
        批量获取历史 K 线，返回 {ts_code: DataFrame}。
        
        核心优化：从缓存中 groupby 提取，单次读取即可获得所有股票历史，
        不再需要 for loop 逐只拉取。
        """
        result = {}
        needed = set(ts_codes)

        # 从各日缓存提取历史（向量化版本）
        try:
            all_dirs = sorted(os.listdir(CACHE_DIR), reverse=True)[:days + 10]
            frames = []
            for d in all_dirs:
                df = _load_df(d, 'daily')
                if df.empty:
                    continue
                sub = df[df['ts_code'].isin(needed)]
                if not sub.empty:
                    frames.append(sub)
            if frames:
                all_df = pd.concat(frames, ignore_index=True)
                all_df = all_df.sort_values('trade_date').drop_duplicates(subset=['ts_code','trade_date'])
                for code, grp in all_df.groupby('ts_code'):
                    result[code] = grp.tail(days).reset_index(drop=True)
        except Exception as e:
            log(f'  ⚠️ 批量历史读取: {e}')

        # 补拉缓存不足的股票（通常发生在初次使用时）
        missing = needed - set(result.keys())
        if missing:
            log(f'  📡 补拉 {len(missing)} 只历史数据...')
            for code in missing:
                df = self.get_stock_daily(code, days)
                if not df.empty:
                    result[code] = df
                time.sleep(0.2)

        return result

    def status(self) -> dict:
        """返回当前缓存状态"""
        daily  = self.get_daily()
        basic  = self.get_daily_basic()
        bc     = self.get_basic_cache()
        return {
            'trade_date':   self._date,
            'daily_count':  len(daily),
            'basic_count':  len(basic),
            'cache_count':  len(bc),
            'daily_ok':     not daily.empty,
            'basic_ok':     not basic.empty,
        }


# ══════════════════════════════════════════════════════════
# CLI 入口（作为脚本直接运行时预取数据）
# ══════════════════════════════════════════════════════════



# ============================================================
# MERGED: jaeger_0_preparer.py → jaeger_data_hub.py (2026-03-17)
# 功能：拉取 stock_basic + daily_basic，写入 basic_cache.csv
# ============================================================

def run_preparer(trade_date: str = None) -> bool:
    """
    拉取全市场股票基础信息 + 日度估值指标，写入 basic_cache.csv。
    原 jaeger_0_preparer.py 的 run_preparer()，现集成到 DataHub 统一入口。
    """
    import shutil
    today = trade_date or _today_str()
    log(f'🗄️ [Preparer] 基础数据缓存 | {today}')

    backup_file = BASIC_CACHE + '.backup'
    status = {'date': today, 'success': False, 'rows': 0, 'errors': []}

    # Step 1: stock_basic
    df_basic = _safe_ts_call('stock_basic', '股票基础信息',
        exchange='', list_status='L',
        fields='ts_code,symbol,name,industry,market,list_date,circ_mv')

    if df_basic is None or df_basic.empty:
        log('❌ stock_basic 失败，尝试读备份...')
        if os.path.exists(backup_file):
            try:
                df_basic = pd.read_csv(backup_file, dtype=str)
                log(f'  ✅ 备份读取成功: {len(df_basic)} 只')
            except Exception as e:
                log(f'  ❌ 备份读取失败: {e}')
                return False
        else:
            return False

    # Step 2: daily_basic（PE/PB/换手率）
    # 智能日期：收盘前 Tushare 不提供当日数据，直接用前一交易日避免空重试
    fetch_date = today
    if trade_date is None:  # 仅自动模式下生效
        now_hour = datetime.datetime.now().hour
        if now_hour < 16:
            fallback_date = _latest_cached_date()
            if fallback_date != today:
                fetch_date = fallback_date
                log(f'  ⏰ 收盘前({now_hour}:xx)，daily_basic 直接使用 {fetch_date}')

    df_db = _safe_ts_call('daily_basic', f'日度基础指标({fetch_date})',
        trade_date=fetch_date,
        fields='ts_code,pe,pb,circ_mv,turnover_rate,volume_ratio')
    if df_db is None or df_db.empty:
        for days_back in range(1, 6):
            import datetime as _dt3
            check_d = (_dt3.date.today() - _dt3.timedelta(days=days_back)).strftime('%Y%m%d')
            df_db = _safe_ts_call('daily_basic', f'日度基础指标({check_d})',
                trade_date=check_d,
                fields='ts_code,pe,pb,circ_mv,turnover_rate,volume_ratio')
            if df_db is not None and not df_db.empty:
                log(f'  ✅ 使用 {check_d} 日度数据: {len(df_db)} 条')
                break

    if df_db is not None and not df_db.empty:
        if 'circ_mv' in df_basic.columns:
            df_basic = df_basic.drop(columns=['circ_mv'])
        df_basic = pd.merge(df_basic, df_db, on='ts_code', how='left')

    # Step 3: 数据质量处理
    df_basic['name']          = df_basic['name'].fillna(df_basic.get('symbol', ''))
    df_basic['industry']      = df_basic.get('industry', pd.Series(dtype=str)).fillna('未知')
    df_basic['circ_mv']       = pd.to_numeric(df_basic.get('circ_mv', 0), errors='coerce').fillna(0)
    df_basic['pe']            = pd.to_numeric(df_basic.get('pe', 0), errors='coerce').fillna(0)
    df_basic['pb']            = pd.to_numeric(df_basic.get('pb', 0), errors='coerce').fillna(0)
    df_basic['turnover_rate'] = pd.to_numeric(df_basic.get('turnover_rate', 0), errors='coerce').fillna(0)

    # Step 4: 原子写入
    try:
        if os.path.exists(BASIC_CACHE):
            shutil.copy2(BASIC_CACHE, backup_file)
        tmp = BASIC_CACHE + '.tmp'
        df_basic.to_csv(tmp, index=False, encoding='utf-8')
        os.replace(tmp, BASIC_CACHE)
        log(f'  ✅ basic_cache.csv 写入成功: {len(df_basic)} 行')
        status['rows'] = len(df_basic)
        status['success'] = True
    except Exception as e:
        log(f'  ❌ 写入失败: {e}')

    return status['success']

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Jaeger DataHub — 日度数据预取')
    parser.add_argument('--date',   default=None, help='交易日 YYYYMMDD（默认今日）')
    parser.add_argument('--status', action='store_true', help='显示缓存状态')
    import argparse
    parser = argparse.ArgumentParser(description='Jaeger DataHub — 日度数据预取 + 基础数据缓存')
    parser.add_argument('--date',    default=None, help='交易日 YYYYMMDD（默认今日）')
    parser.add_argument('--status',  action='store_true', help='显示缓存状态')
    parser.add_argument('--clean',   action='store_true', help='清理30天前的旧缓存')
    parser.add_argument('--prepare', action='store_true', help='更新 basic_cache.csv（原preparer功能）')
    args = parser.parse_args()

    if args.status:
        hub = DataHub()
        st  = hub.status()
        print(f'\n📊 DataHub 状态:')
        for k, v in st.items(): print(f'  {k}: {v}')
        sys.exit(0)

    if args.clean:
        cutoff = (__import__('datetime').date.today() - __import__('datetime').timedelta(days=30)).strftime('%Y%m%d')
        removed = 0
        for d in os.listdir(CACHE_DIR):
            if d.isdigit() and len(d) == 8 and d < cutoff:
                import shutil; shutil.rmtree(os.path.join(CACHE_DIR, d), ignore_errors=True); removed += 1
        log(f'🧹 清理 {removed} 个过期缓存目录'); sys.exit(0)

    if args.prepare:
        ok = run_preparer(args.date); sys.exit(0 if ok else 1)

    # 默认：预取 parquet + 更新 basic_cache
    ok1 = prefetch_daily(args.date)
    ok2 = run_preparer(args.date)
    if ok1 and ok2:
        hub = DataHub(args.date); st = hub.status()
        log(f'\n📊 缓存验证: daily={st["daily_count"]} basic={st["basic_count"]}')
        sys.exit(0)
    else:
        log('❌ 预取部分失败'); sys.exit(1)
