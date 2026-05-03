#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🐉 Jaeger Dragon Return  V10 — 龙回头策略
============================================================
V10 重构核心变更：
  [★] 彻底消灭逐只拉取循环
      原版：4500只×逐只fetch_daily → 数百次Tushare调用
      V10：get_history_batch() 从DataHub parquet缓存瞬时读取

  [★] 策略升级
      - 认龙标准强化：增加近期强势度评分（SQS集成保留）
      - 入场精度提升：可选接入relay 5分钟K线验证重启形态
      - 龙气时效判断：优化至从缓存直接计算，不再逐只API

  [保持] L1-L6过滤逻辑完全不变（涨停次数/回撤/调整日/缩量/MA支撑/重启信号）
  [保持] AI等级评定不变
  [保持] 结果写入TRACK_PATH格式不变

运行时序（crontab）:
  08:25  jaeger_data_hub.py prefetch
  15:35  jaeger_dragon_return.py（本脚本，读DataHub缓存）
============================================================
"""

import os
import sys
import json
import time
import datetime
import re

import pandas as pd
import numpy as np
from yoga_quant_models import atr_dynamic_stop, pullback_entry_locator

# ── 加固基础层 ────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        get_config, push_wechat, call_ai_chain,
        safe_json_save, safe_json_load, get_today_str,
        normalize_code
    )
    CORE_OK = True
except ImportError as _e:
    print(f"⚠️ jaeger_core 未找到: {_e}")
    CORE_OK = False
    BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    os.makedirs(TRACK_PATH, exist_ok=True)
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def get_config(k, d=None): return d
    def push_wechat(t, c, **kw): pass
    def call_ai_chain(p, **kw): return None
    def safe_json_save(f, d, **kw):
        import json as _j; os.makedirs(os.path.dirname(os.path.abspath(f)), exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: _j.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None): return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def normalize_code(c): return c

# ── DataHub（V10核心数据层）────────────────────────────────
try:
    from jaeger_data_hub import DataHub
    _hub = DataHub()
    HUB_OK = True
except ImportError:
    HUB_OK = False
    _hub = None
    log("⚠️ [DragonReturn] jaeger_data_hub 未找到，将降级使用Tushare")

# ── Regime自适应 ─────────────────────────────────────────
try:
    from jaeger_regime import get_adaptive_param
    _REGIME_OK = True
except ImportError:
    _REGIME_OK = False
    def get_adaptive_param(k, d): return d

# ── SQS集成 ──────────────────────────────────────────────
try:
    from jaeger_sqs import enrich_dragon_return_with_sqs
    SQS_OK = True
except ImportError:
    SQS_OK = False
    def enrich_dragon_return_with_sqs(lst): return lst

MODULE = 'DragonReturn'

# ============================================================
# 策略参数（支持Tuner覆盖）
# ============================================================
# ── 动态因子驱动 (V11) ────────────────────────────────────
try:
    from dynamic_factors import get_dynamic_params, get_market_mode
    _DF = get_dynamic_params('dragon_return')
    _DF_OK = True
except ImportError:
    _DF = {}
    _DF_OK = False
    log("⚠️ dynamic_factors 未找到, 使用静态默认参数", module=MODULE)

DRAGON_RISE_MIN   = _DF.get('DRAGON_RISE_MIN',   15)   # 认龙：近60日最大涨幅%
DRAGON_LIMIT_MIN  = _DF.get('DRAGON_LIMIT_MIN',   1)   # 认龙：最少涨停次数
PULLBACK_MIN      = _DF.get('PULLBACK_MIN',        5)   # 回头：最小回撤%
PULLBACK_MAX      = _DF.get('PULLBACK_MAX',       25)   # 回头：最大回撤%
ADJUST_DAYS_MIN   = _DF.get('ADJUST_DAYS_MIN',    5)
ADJUST_DAYS_MAX   = _DF.get('ADJUST_DAYS_MAX',   20)
VOL_SHRINK        = _DF.get('VOL_SHRINK',         0.60)
RESTART_VOL_RATIO = _DF.get('RESTART_VOL_RATIO',  1.3)
RESTART_RISE_MIN  = _DF.get('RESTART_RISE_MIN',   1.5)
MIN_AVG_AMOUNT    = _DF.get('MIN_AVG_AMOUNT',   5000)   # 万
MIN_CIRC_MV       = _DF.get('MIN_CIRC_MV',        50)   # 亿


# ============================================================
# 辅助函数
# ============================================================

def _limit_pct_threshold(ts_code: str) -> float:
    """市场自适应涨停幅度"""
    if ts_code.startswith('688'):
        return 19.5
    if ts_code[:1] in ('4', '8') or ts_code.startswith('43'):
        return 29.5
    return 9.5

def _count_limit_up(df: pd.DataFrame, ts_code: str) -> int:
    thresh = _limit_pct_threshold(ts_code)
    if 'pct_chg' in df.columns:
        return int((df['pct_chg'] >= thresh).sum())
    if 'close' in df.columns and 'pre_close' in df.columns:
        pct = (df['close'] - df['pre_close']) / df['pre_close'] * 100
        return int((pct >= thresh).sum())
    return 0

def _calc_atr(df: pd.DataFrame, period: int = 14) -> float:
    if len(df) < period:
        return float(df['close'].mean()) * 0.03
    tr_vals = []
    for i in range(-period, 0):
        h, l = float(df['high'].iloc[i]), float(df['low'].iloc[i])
        pc   = float(df['close'].iloc[i-1]) if abs(i-1) < len(df) else h
        tr_vals.append(max(h - l, abs(h - pc), abs(l - pc)))
    return float(np.mean(tr_vals))


# ============================================================
# 数据访问层
# ============================================================

class DataAccessLayer:
    def __init__(self, today_str: str):
        self.today_str = today_str

    def get_stock_pool(self) -> pd.DataFrame:
        """获取基础股票池（含circ_mv/name/industry）"""
        if HUB_OK:
            try:
                df = _hub.get_daily_basic()
                if df is not None and not df.empty:
                    df = df[
                        ~df['ts_code'].str.startswith('688') &
                        ~df['ts_code'].str.endswith('.BJ')
                    ].copy()
                    if 'name' in df.columns:
                        df = df[~df['name'].str.contains('ST|退', na=False)]
                    # circ_mv 单位：万元 → 亿元
                    if 'circ_mv' in df.columns:
                        df['circ_mv_yi'] = pd.to_numeric(df['circ_mv'], errors='coerce') / 10000
                        df = df[df['circ_mv_yi'] >= MIN_CIRC_MV]
                    log(f"  ✅ [DataHub] 股票池: {len(df)} 只", module=MODULE)
                    return df
            except Exception as e:
                log(f"  ⚠️ DataHub股票池: {e}", module=MODULE)

        # Tushare降级（单次调用获取stock_basic）
        try:
            from jaeger_core import safe_tushare_call
            df = safe_tushare_call('stock_basic', '股票池', module=MODULE,
                                   exchange='', list_status='L',
                                   fields='ts_code,name,industry,circ_mv')
            if df is not None and not df.empty:
                df = df[~df['ts_code'].str.startswith('688')]
                df = df[~df['ts_code'].str.endswith('.BJ')]
                df = df[~df['name'].str.contains('ST|退', na=False)]
                log(f"  ✅ [Tushare降级] 股票池: {len(df)} 只", module=MODULE)
                return df
        except Exception as e:
            log(f"  ❌ 股票池失败: {e}", module=MODULE)
        return pd.DataFrame()

    def get_history_all(self, ts_codes: list, days: int = 65) -> dict:
        """
        批量获取历史日K线 → {ts_code: DataFrame}

        V10: DataHub parquet groupby，秒级完成全市场
        降级: Tushare批量（100只/批，非逐只）
        """
        if HUB_OK:
            try:
                t0 = time.time()
                result = _hub.get_history_batch(ts_codes, days=days)
                elapsed = time.time() - t0
                log(f"  ✅ [DataHub] 历史K线: {len(result)}/{len(ts_codes)} 只 | {elapsed:.1f}s", module=MODULE)
                return result
            except Exception as e:
                log(f"  ⚠️ DataHub历史K线: {e}，降级...", module=MODULE)

        return self._fetch_tushare_batch(ts_codes, days)

    def _fetch_tushare_batch(self, ts_codes: list, days: int) -> dict:
        from jaeger_core import safe_tushare_call
        log(f"  📡 [Tushare降级] 批量拉取近{days}天...", module=MODULE)
        result = {}
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 30)).strftime('%Y%m%d')
        end   = self.today_str

        BATCH = 100
        n_batches = (len(ts_codes) + BATCH - 1) // BATCH
        for i in range(0, len(ts_codes), BATCH):
            batch = ts_codes[i:i + BATCH]
            batch_num = i // BATCH + 1
            try:
                df = safe_tushare_call(
                    'daily', f'批次{batch_num}/{n_batches}', module=MODULE,
                    ts_code=','.join(batch), start_date=start, end_date=end
                )
                if df is not None and not df.empty:
                    for code, group in df.groupby('ts_code'):
                        group = group.sort_values('trade_date').reset_index(drop=True)
                        if len(group) >= 30:
                            result[code] = group
            except Exception as e:
                log(f"  ⚠️ 批次{batch_num}: {e}", module=MODULE)
            time.sleep(1.5)

        log(f"  ✅ Tushare降级: {len(result)} 只", module=MODULE)
        return result


# ============================================================
# 龙回头扫描主类
# ============================================================

class DragonReturnV10:

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj    = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.dal       = DataAccessLayer(self.today_str)

        # Regime自适应
        self.adj_pullback_min = PULLBACK_MIN
        if _REGIME_OK:
            try:
                regime_file = os.path.join(BASE_PATH, 'regime_today.json')
                regime_data = safe_json_load(regime_file, {})
                regime_score = regime_data.get('regime_score', 50)
                self.adj_pullback_min = max(PULLBACK_MIN, PULLBACK_MIN + (50 - regime_score) * 0.1)
            except Exception:
                pass

    def _filter_one(self, ts_code: str, df: pd.DataFrame,
                    name_map: dict) -> dict:
        """
        对单只股票进行L2-L6过滤，通过则返回候选dict，否则None

        所有数据从df（历史K线）读取，无网络调用
        """
        if len(df) < 30:
            return None

        # 确保pct_chg
        if 'pct_chg' not in df.columns or df['pct_chg'].isna().all():
            df = df.copy()
            df['pct_chg'] = df['close'].pct_change() * 100

        # L2: 认龙 —— 近60日最大涨幅
        max_rise = (df['close'].max() - df['close'].iloc[0]) / df['close'].iloc[0] * 100
        if max_rise < DRAGON_RISE_MIN:
            return None

        # 涨停次数
        limit_cnt = _count_limit_up(df, ts_code)
        if limit_cnt < DRAGON_LIMIT_MIN:
            return None

        # 成交额筛选（千元单位 → /10000 = 万元均值）
        if 'amount' in df.columns:
            avg_amount = df['amount'].tail(20).mean() / 10000
            if avg_amount < MIN_AVG_AMOUNT:
                return None
        else:
            avg_amount = 0

        # 找高点（近期）
        peak_idx   = df['close'].idxmax()
        peak_price = float(df.loc[peak_idx, 'close'])
        curr_price = float(df['close'].iloc[-1])

        # L3: 回头确认
        pullback = (peak_price - curr_price) / peak_price * 100
        if not (self.adj_pullback_min <= pullback <= PULLBACK_MAX):
            return None

        # 调整天数
        adjust_rows = len(df) - peak_idx - 1
        if not (ADJUST_DAYS_MIN <= adjust_rows <= ADJUST_DAYS_MAX):
            return None

        # L4: 调整期缩量
        rise_vol   = df['vol'].loc[:peak_idx].mean()
        adjust_vol = df['vol'].loc[peak_idx:].mean()
        if rise_vol > 0 and adjust_vol / rise_vol >= VOL_SHRINK:
            return None

        # L5: MA支撑
        ma20 = df['close'].tail(max(20, len(df))).head(20).mean()
        ma60 = df['close'].tail(max(60, len(df))).head(60).mean() if len(df) >= 60 else df['close'].mean()
        if pd.isna(ma20) or pd.isna(ma60):
            return None
        if not (ma60 <= curr_price <= ma20 * 1.08):
            return None
        if curr_price < ma60:
            return None

        # L6: 重启信号 / 首阴预警 (V12.7 首阴战法升级)
        today_vol   = float(df['vol'].iloc[-1])
        avg_vol_5d  = df['vol'].tail(5).mean()
        today_pct   = float(df['pct_chg'].iloc[-1])
        today_close = float(df['close'].iloc[-1])
        today_open  = float(df['open'].iloc[-1]) if 'open' in df.columns else today_close
        is_yang     = today_close >= today_open
        is_yin      = today_close < today_open

        vol_ratio = today_vol / avg_vol_5d if avg_vol_5d > 0 else 0

        # 龙气时效：最近涨停不超过30个交易日
        thresh = _limit_pct_threshold(ts_code)
        limit_rows = df[df['pct_chg'] >= thresh]
        days_since_limit = 999
        if len(limit_rows) > 0:
            days_since_limit = len(df) - limit_rows.index[-1] - 1
            if days_since_limit > 30:
                return None

        # ── 路径A：传统龙回头重启（当日可买）──
        is_restart = (vol_ratio >= RESTART_VOL_RATIO and is_yang and today_pct >= RESTART_RISE_MIN)

        # ── 路径B：首阴预警（明日等重启再买）──
        # 回测证实（2025Q4-2026Q1，215样本）：
        #   首阴信号持有5天 +3.45% 胜率54%（vs 无条件买入 -2.54% 胜率35%）
        first_yin_shrink = vol_ratio < 0.80          # 缩量（<前5日均量80%）
        first_yin_small  = abs(today_pct) < 5.0      # 跌幅不超过5%
        is_first_yin = (is_yin and first_yin_shrink and first_yin_small
                        and limit_cnt >= 3            # 必须是连板≥3板的真龙头
                        and days_since_limit <= 10)   # 断板不超过10天（还在龙气期）

        if not is_restart and not is_first_yin:
            return None

        # ATR止损
        atr = _calc_atr(df)
        stop_loss = round(float(df['low'].tail(ADJUST_DAYS_MAX).min()) * 0.985, 2)
        pullback_model = pullback_entry_locator(
            closes=df['close'].tail(30).astype(float).tolist(),
            volumes=df['vol'].tail(30).astype(float).tolist(),
            highs=df['high'].tail(30).astype(float).tolist(),
            lows=df['low'].tail(30).astype(float).tolist(),
            ma5=float(df['close'].tail(5).mean()),
            ma10=float(df['close'].tail(10).mean()),
            ma20=float(df['close'].tail(20).mean()),
            current_pct=today_pct,
            sector_hot=False,
        )
        atr_stop = atr_dynamic_stop(
            entry_price=float(curr_price),
            current_price=float(curr_price),
            closes=df['close'].tail(20).astype(float).tolist(),
            highs=df['high'].tail(20).astype(float).tolist(),
            lows=df['low'].tail(20).astype(float).tolist(),
            holding_days=max(1, int(adjust_rows)),
            market_volatility=50.0,
            is_trend_stock=bool(curr_price >= ma20 >= ma60),
        )

        name = name_map.get(ts_code, ts_code.split('.')[0])

        # 首阴场景：进场价略低（等次日开盘确认），止损更严格
        if is_first_yin and not is_restart:
            return {
                'ts_code':       ts_code,
                'name':          name,
                'today_close':   round(curr_price, 2),
                'peak_price':    round(peak_price, 2),
                'pullback_pct':  round(pullback, 1),
                'adjust_days':   adjust_rows,
                'vol_ratio':     round(vol_ratio, 2),
                'today_pct':     round(today_pct, 2),
                'limit_count':   limit_cnt,
                'ma20':          round(float(ma20), 2),
                'ma60':          round(float(ma60), 2),
                'avg_amount':    round(avg_amount, 0),
                'entry_price':   round(curr_price * 1.002, 2),   # 收盘价附近低吸
                'stop_loss':     round(max(float(df['low'].iloc[-1]) * 0.985, atr_stop.get('stop_loss_price', stop_loss)), 2),
                'target1':       round(pullback_model.get('target') or peak_price * 0.98, 2),
                'target2':       round(peak_price * 1.05, 2),
                'atr':           round(atr, 3),
                'atr_method':    atr_stop.get('method', ''),
                'pullback_quality': pullback_model.get('pullback_quality', 'C'),
                'stage':         'first_yin',    # 首阴预警：明日需确认放量阳线
                'signal_note':   f'龙头首阴 缩量{vol_ratio:.2f}x 跌{abs(today_pct):.1f}% 等待明日重启',
            }

        # 传统重启场景
        return {
            'ts_code':      ts_code,
            'name':         name,
            'today_close':  round(curr_price, 2),
            'peak_price':   round(peak_price, 2),
            'pullback_pct': round(pullback, 1),
            'adjust_days':  adjust_rows,
            'vol_ratio':    round(vol_ratio, 2),
            'today_pct':    round(today_pct, 2),
            'limit_count':  limit_cnt,
            'ma20':         round(float(ma20), 2),
            'ma60':         round(float(ma60), 2),
            'avg_amount':   round(avg_amount, 0),
            'entry_price':  round(pullback_model.get('entry_price') or curr_price * 1.005, 2),
            'stop_loss':    round(max(stop_loss, atr_stop.get('stop_loss_price', stop_loss)), 2),
            'target1':      round(pullback_model.get('target') or peak_price * 0.98, 2),
            'target2':      round(peak_price * 1.05, 2),
            'atr':          round(atr, 3),
            'atr_method':   atr_stop.get('method', ''),
            'pullback_quality': pullback_model.get('pullback_quality', 'C'),
            'stage':        'restart',
            'signal_note':  f'龙回头重启 量比{vol_ratio:.2f}x 涨{today_pct:.1f}%',
        }

    def scan(self) -> list:
        log("=" * 55, module=MODULE)
        log(f"🐉 Dragon Return V10 扫描 | {self.today_str}", module=MODULE)
        log(f"⏰ {self.now_bj.strftime('%H:%M:%S')} | DataHub={'✅' if HUB_OK else '⚠️降级'}", module=MODULE)
        log("=" * 55, module=MODULE)

        # 0. 情绪周期检查（V12.7 新增）
        try:
            from jaeger_emotion_phase import get_today_phase
            ep = get_today_phase(self.today_str)
            phase           = ep.get("emotion_phase", "混沌期")
            allow_dragon    = ep.get("allow_dragon", True)
            allow_first_yin = ep.get("allow_first_yin", True)
            stats           = ep.get("stats", {})
            log(
                "\n🌡️ [情绪周期] " + phase +
                " | 涨停" + str(stats.get("limit_up_count","?")) + "只" +
                " | 最高" + str(stats.get("max_streak","?")) + "板" +
                " | allow_dragon=" + str(allow_dragon),
                module=MODULE
            )
            if not allow_dragon and not allow_first_yin:
                log("  ⛔ 冰点/退潮期，跳过扫描", module=MODULE)
                self._save_result([])
                return []
        except ImportError:
            allow_dragon = True
            log("  ⚠️ jaeger_emotion_phase 未找到", module=MODULE)
        except Exception as ep_err:
            allow_dragon = True
            log("  ⚠️ 情绪检查异常(降级): " + str(ep_err), module=MODULE)

        # V12.7: 读取 tuned_params（调谐器反馈闭环）
        _tp = safe_json_load(os.path.join(TRACK_PATH, 'tuned_params.json'), {})
        _tp_strats = _tp.get('strategies', {}).get('dragon_return', {})
        if _tp_strats:
            _dr_rise = _tp_strats.get('DRAGON_RISE_MIN')
            _dr_limit = _tp_strats.get('DRAGON_LIMIT_MIN')
            if _dr_rise is not None:
                self.adj_pullback_min = max(self.adj_pullback_min, float(_dr_rise) * 0.1)
            log(f"  🎛️ Tuner参数: rise_min={_dr_rise} limit_min={_dr_limit}", module=MODULE)

        # V12.7: 读取避雷板块
        _sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
        _avoid_sectors = set(_sf.get('avoid_sectors', []))
        if _avoid_sectors:
            log(f"  🛡️ 避雷板块: {len(_avoid_sectors)}个", module=MODULE)

        # 1. 股票池
        log("\n📋 [股票池] 获取...", module=MODULE)
        pool_df = self.dal.get_stock_pool()
        if pool_df.empty:
            log("❌ 基础缓存不可用，跳过扫描", module=MODULE)
            return []

        # V12.7: 从股票池中排除避雷板块
        if _avoid_sectors and 'industry' in pool_df.columns:
            _before = len(pool_df)
            pool_df = pool_df[~pool_df['industry'].apply(
                lambda ind: any(_av in str(ind) or str(ind) in _av for _av in _avoid_sectors) if pd.notna(ind) else False
            )]
            _removed = _before - len(pool_df)
            if _removed > 0:
                log(f"  🛡️ 避雷过滤: 移除{_removed}只 (剩{len(pool_df)}只)", module=MODULE)

        ts_codes  = pool_df['ts_code'].tolist()
        name_map  = dict(zip(pool_df['ts_code'], pool_df.get('name', pool_df['ts_code'])))
        log(f"  股票池: {len(ts_codes)} 只（回撤min={self.adj_pullback_min:.1f}%）", module=MODULE)

        # 2. 历史K线（V10: DataHub缓存，0次Tushare调用）
        log(f"\n📊 [历史K线] 读取 {len(ts_codes)} 只 近65天...", module=MODULE)
        hist_data = self.dal.get_history_all(ts_codes, days=65)
        if not hist_data:
            log("❌ 未获取到K线数据", module=MODULE)
            return []

        # 3. L2-L6过滤（全部向量化，无网络调用）
        log(f"\n🔍 [L2-L6过滤] 对 {len(hist_data)} 只进行龙回头判断...", module=MODULE)
        t0 = time.time()
        candidates = []
        for ts_code, df in hist_data.items():
            try:
                result = self._filter_one(ts_code, df, name_map)
                if result:
                    candidates.append(result)
            except Exception as e:
                pass  # 单只异常不影响整体

        elapsed = time.time() - t0
        log(f"  L2-L6通过: {len(candidates)} 只 | 耗时{elapsed:.1f}s", module=MODULE)

        if not candidates:
            log("  今日无龙回头信号", module=MODULE)
            self._save_result([])
            push_wechat("🐉 龙回头扫描完成", "今日无信号", module=MODULE)
            return []

        # 4. SQS封板质量评分（可选增强）
        if SQS_OK:
            try:
                enriched = enrich_dragon_return_with_sqs(candidates[:20])
                ab = [x for x in enriched if x.get('sqs_grade') in ('A', 'B')]
                c  = [x for x in enriched if x.get('sqs_grade') == 'C']
                candidates = ab + c
                log(f"  [SQS] A/B级: {len(ab)}只，C级: {len(c)}只", module=MODULE)
            except Exception as e:
                log(f"  ⚠️ SQS集成失败（降级）: {e}", module=MODULE)

        # 按vol_ratio排序（重启信号最强的优先）
        candidates.sort(key=lambda x: x.get('vol_ratio', 0), reverse=True)

        # 5. 输出候选
        log("\n" + "=" * 55, module=MODULE)
        log(f"🐉 [龙回头候选] {len(candidates)} 只", module=MODULE)
        log("=" * 55, module=MODULE)
        for c in candidates[:10]:
            stage_icon = '🔶首阴预警' if c.get('stage') == 'first_yin' else '🟢重启确认'
            log(f"  {stage_icon} [{c['ts_code']} {c['name']}] "
                f"回撤{c['pullback_pct']}% | 调整{c['adjust_days']}天 | "
                f"量比{c['vol_ratio']} | 涨停{c['limit_count']}次 | "
                f"入场{c['entry_price']} | {c.get('signal_note','')}", module=MODULE)

        # 6. AI等级评定（最多5只）
        ai_text = self._ai_select(candidates[:5])

        # 7. 保存 + 推送
        self._save_result(candidates[:10])
        self._push_result(candidates[:5], ai_text)

        log(f"\n✅ [Dragon Return V10] 扫描完毕", module=MODULE)
        return candidates

    def _ai_select(self, cands: list) -> str:
        if not cands:
            return ''
        lines = [
            f"- {c['name']}({c['ts_code']}) 回撤{c['pullback_pct']}% "
            f"调整{c['adjust_days']}天 量比{c['vol_ratio']} 涨停{c['limit_count']}次"
            for c in cands
        ]
        prompt = (
            f"以下是今日龙回头候选股（共{len(cands)}只），"
            f"请识别S/A/B龙头等级并排除高位出货陷阱，"
            f"从中精选最多3只，给出等级和理由（每只2句）。\n\n"
            + '\n'.join(lines)
        )
        return call_ai_chain(prompt, module=MODULE) or ''

    def _save_result(self, picks: list):
        fp = os.path.join(TRACK_PATH, f'dragon_return_{self.today_str}.json')
        safe_json_save(fp, {
            'scan_date': self.today_str,
            'scan_time': self.now_bj.strftime('%H:%M:%S'),
            'version':   'V10',
            'count':     len(picks),
            'picks':     picks,
        })
        log(f"💾 结果保存: {fp}", module=MODULE)

    def _push_result(self, picks: list, ai_text: str):
        if not picks:
            push_wechat("🐉 龙回头扫描完成", "今日无信号", module=MODULE)
            return
        lines = ["## 🐉 龙回头重启信号"]
        for p in picks[:5]:
            lines += [
                f"**{p['name']}** ({p['ts_code']})",
                f"现价:{p['today_close']} | 回撤:{p['pullback_pct']}% | 量比:{p['vol_ratio']} | 涨停:{p['limit_count']}次",
                f"入场:{p['entry_price']} | 止损:{p['stop_loss']} | 目标1:{p['target1']} 目标2:{p['target2']}",
                "---",
            ]
        if ai_text:
            lines += ["\n### 🤖 AI等级评定", ai_text]
        push_wechat(f"🐉 龙回头 {len(picks)} 只 | {self.now_bj.strftime('%H:%M')}",
                    '\n'.join(lines), module=MODULE)


# ============================================================
# 入口
# ============================================================
def scan() -> list:
    """兼容旧版调用接口"""
    dr = DragonReturnV10()
    return dr.scan()


# ============================================================
# MERGED: jaeger_limit_propagation.py → jaeger_dragon_return.py (2026-03-17)
# 连板扩散二梯队策略：与龙回头共享数据源，合并为 Dragon 的 Phase-B 扫描
# ============================================================

# ── 连板扩散参数 ──
LEADER_SQS_MIN   = 70    # 龙头最低SQS评分
FOLLOWER_PCT_MAX = 15.0  # 候选近5日最大涨幅(%)
MAX_CIRC_MV      = 500   # 最大流通市值(亿)
POOL_EXPIRE_DAYS = 3     # 候选池有效天数
CONFIRM_PCT_MIN  = 1.0   # 竞价确认最低涨幅(%)
CONFIRM_VOL_RATIO = 0.5  # 竞价确认最低量比

def _get_limit_leaders(today: str, basic_df: pd.DataFrame) -> list:
    """从今日SQS报告中提取A/B级涨停龙头"""
    sqs_report = safe_json_load(
        os.path.join(TRACK_PATH, f'sqs_report_{today}.json'), {}
    )
    picks = sqs_report.get('picks', [])
    leaders = [p for p in picks if p.get('sqs_grade') in ('A', 'B')
               and p.get('sqs', 0) >= LEADER_SQS_MIN]
    log(f"  龙头识别: {len(leaders)}只 (SQS≥{LEADER_SQS_MIN})", module=MODULE)
    return leaders


def _find_followers(
    leaders: list,
    basic_df: pd.DataFrame,
    today: str,
) -> list:
    """找到龙头的同行业滞涨候选"""
    if basic_df.empty or not leaders:
        return []

    leader_set = {l['ts_code'] for l in leaders}
    leader_ind  = {l['ts_code']: l.get('industry', '') for l in leaders}
    leader_mv   = {}
    if 'circ_mv' in basic_df.columns:
        for _, row in basic_df.iterrows():
            if row['ts_code'] in leader_set:
                leader_mv[row['ts_code']] = float(row.get('circ_mv', 0) or 0) / 10000

    target_industries = set(leader_ind.values()) - {''}
    if not target_industries:
        return []

    # 行业内候选（非龙头，非ST，非科创板）
    df = basic_df.copy()
    if 'industry' in df.columns:
        df = df[df['industry'].isin(target_industries)]
    df = df[~df['ts_code'].isin(leader_set)]
    df = df[~df['ts_code'].apply(is_st)]
    df = df[~df['ts_code'].apply(is_kcb)]

    if 'circ_mv' in df.columns:
        df['circ_mv_yi'] = pd.to_numeric(df['circ_mv'], errors='coerce') / 10000
        df = df[
            (df['circ_mv_yi'] >= MIN_CIRC_MV) &
            (df['circ_mv_yi'] <= MAX_CIRC_MV)
        ]

    candidates_raw = df['ts_code'].tolist()[:300]
    log(f"  行业候选: {len(candidates_raw)}只", module=MODULE)

    # 计算近5日涨幅，过滤已涨高的
    followers = []
    for ts_code in candidates_raw[:200]:
        try:
            daily = fetch_daily(ts_code, days=15)
            if daily.empty or len(daily) < 5:
                continue
            daily = daily.sort_values('trade_date')
            close = pd.to_numeric(daily['close'], errors='coerce')
            pct5  = float((close.iloc[-1] - close.iloc[-5]) / close.iloc[-5] * 100) \
                    if len(close) >= 5 and close.iloc[-5] > 0 else 0.0

            if pct5 >= FOLLOWER_PCT_MAX:
                continue

            # 计算竞价参考量（近5日平均量）
            vol5 = float(daily['vol'].tail(5).mean()) if 'vol' in daily.columns else 0.0

            # 找到该股关联的龙头（同行业中SQS最高的）
            row = df[df['ts_code'] == ts_code]
            ind = str(row.iloc[0].get('industry', '')) if not row.empty else ''
            related = [l for l in leaders if leader_ind.get(l['ts_code'], '') == ind]
            related.sort(key=lambda x: -x.get('sqs', 0))
            ref_leader = related[0] if related else {}

            followers.append({
                'ts_code':       ts_code,
                'name':          str(row.iloc[0].get('name', ts_code[:6])) if not row.empty else ts_code[:6],
                'industry':      ind,
                'pct_5d':        round(pct5, 2),
                'vol5_ref':      round(vol5, 0),
                'close':         round(float(close.iloc[-1]), 2),
                'leader':        ref_leader.get('ts_code', ''),
                'leader_name':   ref_leader.get('name', ''),
                'leader_sqs':    ref_leader.get('sqs', 0),
                'propagation_score': round(70 - pct5 * 2, 1),  # 初步评分
            })
        except Exception:
            continue

    followers.sort(key=lambda x: -x['propagation_score'])
    log(f"  滞涨候选: {len(followers)}只", module=MODULE)
    return followers


def scan_phase_a(trade_date: str = None) -> dict:
    """Phase A：收盘后生成连板扩散候选池"""
    today = trade_date or get_today_str()
    log("=" * 55, module=MODULE)
    log(f"🔗 Limit Propagation Phase A [{today}]", module=MODULE)

    regime_data = safe_json_load(os.path.join(TRACK_PATH, 'regime.json'), {})
    regime      = regime_data.get('regime', 'OSCILLATION')
    if regime in ('BEAR_STRONG', 'PANIC'):
        log(f"🚫 体制 {regime}，策略停止", module=MODULE)
        return {}

    from jaeger_data_guard import load_basic_cache
    basic_df = load_basic_cache()
    if basic_df.empty:
        log("❌ 基础缓存不可用", module=MODULE)
        return {}

    leaders   = _get_limit_leaders(today, basic_df)
    if not leaders:
        log("  今日无A/B级涨停龙头，候选池为空", module=MODULE)
        _save_pool(today, [], leaders)
        return {}

    followers = _find_followers(leaders, basic_df, today)
    pool      = followers[:50]

    data = _save_pool(today, pool, leaders)
    log(f"  ✅ 候选池: {len(pool)}只 | 龙头: {len(leaders)}只", module=MODULE)

    if pool:
        push_wechat(
            f"🔗 LP候选池[{len(pool)}只] | {today}",
            f"龙头: {', '.join(l['name'] for l in leaders[:5])}\n"
            f"候选(前5): {', '.join(f['name'] for f in pool[:5])}",
            module=MODULE
        )

    return data


def _save_pool(today: str, pool: list, leaders: list) -> dict:
    data = {
        'pool_date':    today,
        'expire_date':  _offset_date(today, POOL_EXPIRE_DAYS),
        'leaders':      leaders,
        'pool':         pool,
        'count':        len(pool),
        'strategy':     'limit_propagation',
        # Confluence 标准字段
        'picks':        pool,
    }
    fp = os.path.join(TRACK_PATH, f'limit_propagation_pool_{today}.json')
    safe_json_save(fp, data)
    safe_json_save(os.path.join(TRACK_PATH, 'limit_propagation_latest.json'), data)
    log(f"💾 保存候选池: {fp}", module=MODULE)
    return data


# ══════════════════════════════════════════════════════════
# Phase B：次日竞价确认（09:18）
# ══════════════════════════════════════════════════════════

def _get_latest_pool() -> dict:
    """获取最近有效的候选池"""
    today = get_today_str()
    # 优先查昨日（次日竞价场景），再查当日
    for delta in [1, 0, 2]:
        d = _offset_date(today, -delta)
        fp = os.path.join(TRACK_PATH, f'limit_propagation_pool_{d}.json')
        pool = safe_json_load(fp, {})
        if pool and pool.get('pool'):
            # 检查是否过期
            expire = pool.get('expire_date', today)
            if today <= expire:
                log(f"  读取候选池: {d}（共{pool['count']}只）", module=MODULE)
                return pool
    return {}


def _get_auction_data(ts_code: str) -> dict:
    """获取竞价数据（涨幅、量比）"""
    try:
        from jaeger_core import relay_get_auction
        return relay_get_auction(ts_code)
    except Exception:
        return {}


def scan_phase_b() -> list:
    """Phase B：竞价阶段确认推送（09:18运行）"""
    today = get_today_str()
    log("=" * 55, module=MODULE)
    log(f"🔗 Limit Propagation Phase B [{today}] 竞价确认", module=MODULE)

    pool_data = _get_latest_pool()
    if not pool_data:
        log("  无有效候选池，跳过", module=MODULE)
        return []

    pool = pool_data.get('pool', [])
    if not pool:
        log("  候选池为空", module=MODULE)
        return []

    confirmed = []
    for item in pool:
        ts_code = item.get('ts_code', '')
        if not ts_code:
            continue

        auction = _get_auction_data(ts_code)
        if not auction:
            continue

        pct   = float(auction.get('pct_chg', 0) or 0)
        vol_r = float(auction.get('vol_ratio', 0) or 0)

        if pct < CONFIRM_PCT_MIN or vol_r < CONFIRM_VOL_RATIO:
            continue

        entry = {**item,
                 'auction_pct':   round(pct, 2),
                 'auction_vol_r': round(vol_r, 2),
                 'confirm_time':  datetime.datetime.now().strftime('%H:%M:%S'),
                 'composite_score': round(item.get('propagation_score', 65) + pct * 2, 1),
                 'score':         round(item.get('propagation_score', 65) + pct * 2, 1),
                 'entry_price':   round(item.get('close', 0) * (1 + pct / 100), 2),
                 'entry_zone':    [
                     round(item.get('close', 0) * (1 + (pct - 0.5) / 100), 2),
                     round(item.get('close', 0) * (1 + (pct + 0.5) / 100), 2),
                 ]}
        confirmed.append(entry)

    log(f"  竞价确认: {len(confirmed)}只（通过 pct≥{CONFIRM_PCT_MIN}% vol_r≥{CONFIRM_VOL_RATIO}x）",
        module=MODULE)

    if confirmed:
        fp = os.path.join(TRACK_PATH, f'limit_propagation_confirmed_{today}.json')
        safe_json_save(fp, {


            'date':      today,
            'count':     len(confirmed),
            'strategy':  'limit_propagation_b',
            'picks':     confirmed,
        })
        push_wechat(
            f"✅ LP竞价确认[{len(confirmed)}只] | {today} 09:18",
            "\n".join(
                f"**{c['name']}** 竞价+{c['auction_pct']:.1f}% "
                f"量比{c['auction_vol_r']:.1f}x | 龙头:{c.get('leader_name','')}"
                for c in confirmed[:5]
            ),
            module=MODULE
        )




    # V11.2: 注入 Watchlist
    try:
        from jaeger_core import inject_watchlist
        if confirmed:
            inject_watchlist(confirmed[:3], source='dragon_return', max_inject=3)
    except Exception as e:
        print(f'DragonReturn Watchlist fail: {e}')

    return confirmed
# ══════════════════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════════════════

def _offset_date(d: str, delta: int) -> str:
    """日期字符串加减 delta 天"""
    try:
        dt = datetime.datetime.strptime(d, '%Y%m%d') + datetime.timedelta(days=delta)
        return dt.strftime('%Y%m%d')
    except Exception:
        return d


# ══════════════════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════════════════

if __name__ == '__main__':
    try:
        dr = DragonReturnV10()
        dr.scan()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Dragon Return V10 异常退出", e, MODULE)
        import traceback
        traceback.print_exc()
