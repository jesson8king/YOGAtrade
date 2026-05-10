#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 Jaeger Hunter V10 — 尾盘全市场狙击手
============================================================
V10 升级核心：在 AI 裁决前增加「5分钟K线动量验证」层

原版 V3 流程：
  初筛 → 板块热度 → 资金过滤 → 结构验证 → 多因子评分 → AI裁决

V10 新增步骤9.5：
  ...多因子评分 → [5分钟K线动量评分] → AI裁决（含K线摘要）

5分钟K线在尾盘（14:45）的价值：
  - break_up（连续阳线+量放大）→ 尾盘买盘真实，次日跳空概率高  → +10分
  - trend_5m=up + vol_ratio≥1.2  → 量能健康持续流入            → +5分
  - trend_5m=down + vol_ratio>1.5 → 尾盘放量杀跌，出货风险      → -10分
  - trend_5m=down                 → 方向走弱，小惩              → -3分

AI prompt 同步注入K线摘要，让AI做更精准的裁决。

[保持] V3所有逻辑（初筛/板块/资金/结构/多因子）完全不变
[保持] 输出格式（hunter_plan/hunter_candidates JSON）完全不变
[保持] Sentinel/Confirm 接口不变
============================================================
"""

import os
import sys
import json
import time
import datetime
import re

# ── 加固基础层 ────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        get_config, push_wechat, call_ai_chain,
        safe_json_save, safe_json_load, get_today_str,
        relay_post, relay_get_snapshots, relay_get_fund_flows,
        normalize_code, format_amount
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
    def relay_post(e, p, **kw): return None
    def relay_get_snapshots(c, **kw): return []
    def relay_get_fund_flows(c, **kw): return {}
    def normalize_code(c): return c
    def format_amount(v): return str(v)

# ── 5分钟K线接口（V10新增）────────────────────────────────
try:
    from jaeger_core import relay_get_kline_minute, relay_get_kline_realtime_check
    KLINE_OK = True
except ImportError:
    KLINE_OK = False
    def relay_get_kline_minute(codes, **kw): return {}
    def relay_get_kline_realtime_check(code, **kw):
        return {'code': code, 'bars': [], 'latest_close': 0,
                'vol_ratio_5m': 0, 'is_active': False, 'trend_5m': 'flat', 'break_up': False}

# ── DataHub（历史K线，供结构分析用）──────────────────────────
try:
    from jaeger_data_hub import DataHub
    _hub = DataHub()
    HUB_OK = True
except ImportError:
    HUB_OK = False
    _hub = None

# ── 可选模块 ──────────────────────────────────────────────
try:
    from jaeger_data import get_data_layer
    _dl_available = True
except ImportError:
    _dl_available = False
    def get_data_layer(): return None

try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

from yoga_hunter_v2_shadow_writer import write_tail_candidate_snapshots

try:
    import pandas as pd
    import numpy as np
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

MODULE = 'Hunter'

# ============================================================
# 策略参数
# ============================================================
def _p(key, default):
    return get_config(f'hunter_{key}', default)

# ── 动态因子驱动 (V11) ────────────────────────────────────
try:
    from dynamic_factors import get_dynamic_params, get_market_mode
    _DF = get_dynamic_params('hunter')
    _DF_OK = True
except ImportError:
    _DF = {}
    _DF_OK = False
    log("⚠️ dynamic_factors 未找到, 使用静态默认参数", module=MODULE)

MIN_PCT      = _DF.get('MIN_PCT',          1.0)
MAX_PCT      = _DF.get('MAX_PCT',          7.0)
MIN_AMOUNT   = _DF.get('MIN_AMOUNT',     5000)
MIN_TURNOVER = 3.0
MIN_CIRC_MV  = 30
MAX_CIRC_MV  = 300
FUND_NET_PCT = _DF.get('FUND_NET_PCT',     2.0)
FUND_NET_VAL = 1000
MAX_CANDIDATES = _DF.get('MAX_CANDIDATES',   5)    # V11新增: 最大候选数

W_FUND      = 30
W_STRUCTURE = 25
W_AMOUNT_MV = 15
W_TURNOVER  = 15
W_SECTOR    = 15


# ============================================================
# JSON清洗
# ============================================================

def _clean_json(text: str) -> str:
    if not text:
        return ''
    text = text.lstrip('\ufeff').strip()
    text = re.sub(r'```(?:json)?\s*', '', text)
    text = text.replace('```', '').strip()
    text = text.replace('\u201c', '"').replace('\u201d', '"')
    match = re.search(r'\{.*\}', text, re.DOTALL)
    return match.group(0) if match else text


def _safe_parse_plan(ai_result: str, today_str: str, env_score: int) -> dict:
    fallback = {
        'plan_date': today_str,
        'env_score': env_score,
        'picks': [],
        'no_trade_reason': 'AI输出解析失败'
    }
    if not ai_result:
        return fallback
    try:
        cleaned = _clean_json(ai_result)
        plan = json.loads(cleaned)
        picks = plan.get('picks', [])
        valid_picks = []
        for p in picks:
            ts_code = str(p.get('ts_code', '')).strip()
            name    = str(p.get('name', '')).strip()
            try:
                today_close = float(p.get('today_close', 0))
                entry_low   = float(p.get('entry_zone_low', 0))
                entry_high  = float(p.get('entry_zone_high', 0))
                stop_loss   = float(p.get('stop_loss', 0))
                target      = float(p.get('target', 0))
            except (ValueError, TypeError):
                continue
            if not ts_code or today_close <= 0:
                continue
            if not name or name in ('未知', '股票名', ''):
                continue
            if entry_high > today_close * 1.01:
                entry_high = round(today_close * 0.995, 2)
                entry_low  = round(entry_high * 0.99, 2)
            p.update({
                'ts_code':          normalize_code(ts_code),
                'today_close':      today_close,
                'entry_zone_low':   entry_low,
                'entry_zone_high':  entry_high,
                'stop_loss':        stop_loss,
                'target':           target,
            })
            valid_picks.append(p)
        plan['picks'] = valid_picks[:2]
        if 'plan_date' not in plan:
            plan['plan_date'] = today_str
        if 'env_score' not in plan:
            plan['env_score'] = env_score
        return plan
    except Exception as e:
        fallback['no_trade_reason'] = f'AI输出解析失败: {str(e)[:100]}'
        return fallback


# ============================================================
# V10新增：5分钟K线动量评分
# ============================================================

def kline_momentum_score(codes: list) -> dict:
    """
    批量获取5分钟K线，为每只股票计算动量评分

    返回：{code6: {'score': float, 'summary': str, 'break_up': bool, 'trend': str}}

    评分规则：
      +10：break_up（连续3阳+量放大，最强尾盘信号）
      +5 ：trend=up + vol_ratio≥1.2（量能健康流入）
      -3 ：trend=down（方向走弱）
      -10：trend=down + vol_ratio>1.5（放量下跌，出货）
    """
    if not KLINE_OK or not codes:
        return {}

    result = {}
    # 批量拉取（最多20只，Hunter候选数量可控）
    batch_codes = codes[:20]
    log(f"  📈 [5m K线] 批量拉取 {len(batch_codes)} 只尾盘动量...", module=MODULE)

    try:
        raw = relay_get_kline_minute(batch_codes, klt=5, lmt=12, module=MODULE)
        if not raw:
            log("  ⚠️ 5分钟K线批量接口无数据，逐只降级...", module=MODULE)
            for code in batch_codes:
                info = relay_get_kline_realtime_check(code, module=MODULE)
                raw[code] = info.get('bars', [])
    except Exception as e:
        log(f"  ⚠️ 5m K线批量拉取异常: {e}", module=MODULE)
        raw = {}

    for code in batch_codes:
        bars = raw.get(code, [])
        if len(bars) < 4:
            result[code] = {'score': 0, 'summary': 'K线数据不足', 'break_up': False, 'trend': 'unknown'}
            continue
        try:
            closes = [float(b.get('close', 0)) for b in bars]
            vols   = [float(b.get('volume', b.get('vol', 0)))   for b in bars]

            last_vol    = vols[-1]
            avg_vol_5   = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else (sum(vols[:-1]) / max(1, len(vols)-1))
            vol_ratio   = last_vol / avg_vol_5 if avg_vol_5 > 0 else 0

            # 5分钟趋势
            last3 = closes[-3:]
            if last3[-1] > last3[0] * 1.002:
                trend = 'up'
            elif last3[-1] < last3[0] * 0.998:
                trend = 'down'
            else:
                trend = 'flat'

            # 放量突破：最近3根均阳+量放大1.3x
            last3_bars = bars[-3:]
            all_yang   = all(float(b.get('close', 0)) >= float(b.get('open', 0)) for b in last3_bars)
            break_up   = all_yang and vol_ratio >= 1.3 and trend == 'up'

            # 评分
            score = 0
            if break_up:
                score = 10
                desc = f'放量突破🚀 量比{vol_ratio:.1f}x'
            elif trend == 'up' and vol_ratio >= 1.2:
                score = 5
                desc = f'量能健康↑ 量比{vol_ratio:.1f}x'
            elif trend == 'down' and vol_ratio > 1.5:
                score = -10
                desc = f'放量下跌⚠️ 量比{vol_ratio:.1f}x'
            elif trend == 'down':
                score = -3
                desc = f'趋势走弱↓ 量比{vol_ratio:.1f}x'
            else:
                desc = f'震荡 量比{vol_ratio:.1f}x'

            trend_emoji = '📈' if trend == 'up' else '📉' if trend == 'down' else '➡️'
            summary = f"5m:{trend_emoji}{desc}"

            result[code] = {
                'score':    score,
                'summary':  summary,
                'break_up': break_up,
                'trend':    trend,
                'vol_ratio': round(vol_ratio, 2)
            }
        except Exception as e:
            result[code] = {'score': 0, 'summary': f'解析异常:{e}', 'break_up': False, 'trend': 'unknown'}

    log(f"  ✅ 5m K线评分完成: {len(result)} 只 | "
        f"break_up: {sum(1 for v in result.values() if v.get('break_up'))} 只", module=MODULE)
    return result


# ============================================================
# Hunter主类（继承V3逻辑，注入V10 K线层）
# ============================================================

class JaegerHunterV10:

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj    = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.dl = get_data_layer() if _dl_available else None

    # ── 大盘环境评分（完全继承V3）─────────────────────────
    def check_market_env(self, snapshot_df=None) -> tuple:
        log("🌡️ [大盘体检] 三维度市场环境检测...", module=MODULE)
        total = 10
        detail_parts = []
        sh_amount = 0

        # 维度1：多指数
        idx_score = 0
        try:
            snaps = relay_get_snapshots(['000001', '399001', '399006'], module=MODULE)
            idx_map = {s['code']: s for s in snaps}
            for code, w, label in [('000001', 0.50, '上证'),
                                    ('399001', 0.30, '深成'),
                                    ('399006', 0.20, '创业板')]:
                d = idx_map.get(code, {})
                price = float(d.get('price', 0))
                pre   = float(d.get('pre_close', 0))
                if pre <= 0:
                    continue
                pct = (price - pre) / pre * 100
                s = 100 if pct >= 0.5 else 75 if pct >= 0 else 50 if pct >= -0.5 else 25 if pct >= -1 else 0
                idx_score += s * w
                detail_parts.append(f"{label}{pct:+.2f}%")
            sh_amount = float(idx_map.get('000001', {}).get('amount', 0))
            idx_score = round(idx_score * 0.40)
            log(f"  📈 指数分: {idx_score}/40", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ 指数数据: {e}", module=MODULE)
        total += idx_score

        # 维度2：市场宽度
        breadth_score = 15
        if snapshot_df is not None and HAS_PANDAS and not snapshot_df.empty:
            try:
                if 'pct_chg' in snapshot_df.columns:
                    pct_s = snapshot_df['pct_chg'].dropna()
                else:
                    pct_s = ((snapshot_df['price'] - snapshot_df['pre_close']) /
                             snapshot_df['pre_close'].replace(0, float('nan')) * 100).dropna()
                if len(pct_s) > 100:
                    up  = (pct_s > 0).sum()
                    tot = (pct_s != 0).sum()
                    ratio = up / tot if tot > 0 else 0.5
                    breadth_score = (30 if ratio >= 0.65 else 22 if ratio >= 0.55 else
                                     15 if ratio >= 0.45 else 8 if ratio >= 0.35 else 0)
                    detail_parts.append(f"涨{ratio:.0%}({up}/{tot}家)")
                    log(f"  🔢 宽度分: {breadth_score}/30", module=MODULE)
            except Exception as e:
                log(f"  ⚠️ 宽度计算: {e}", module=MODULE)
        total += breadth_score

        # 维度3：量能对比
        vol_score = 10
        try:
            if self.dl:
                df_hist = self.dl.get_index_daily('000001.SH', days=12)
                if df_hist is not None and not df_hist.empty and len(df_hist) >= 3:
                    hist_avg = df_hist['amount'].tail(5).mean()
                    if sh_amount > 0 and hist_avg > 0:
                        # 盘中时段修正：按已过交易时间比例折算为全天量
                        now = datetime.datetime.now()
                        hm = now.hour * 60 + now.minute
                        if hm < 1130:
                            elapsed = max(1, hm - 570)   # 09:30=570
                        else:
                            elapsed = min(120, hm - 570) + max(0, hm - 780)
                        trading_min = 240  # 全天240分钟
                        time_ratio = min(elapsed / trading_min, 1.0) if elapsed > 0 else 1.0
                        vol_ratio = (sh_amount / hist_avg) / time_ratio if time_ratio > 0 else 0
                        vol_score = (20 if vol_ratio >= 1.5 else 15 if vol_ratio >= 1.0 else
                                     10 if vol_ratio >= 0.7 else 5)
                        detail_parts.append(f"量比{vol_ratio:.2f}x")
                        log(f"  📊 量能分: {vol_score}/20", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ 量能数据: {e}", module=MODULE)
        total += vol_score

        env_score = max(0, min(100, total))
        detail_str = ' | '.join(detail_parts) if detail_parts else '数据缺失'
        if   env_score >= 75: env_desc = f"大盘强势({detail_str})，尾盘有力"
        elif env_score >= 55: env_desc = f"大盘偏强({detail_str})，可精选"
        elif env_score >= 35: env_desc = f"大盘中性({detail_str})，谨慎精选"
        elif env_score >= 20: env_desc = f"大盘偏弱({detail_str})，防守为主"
        else:                 env_desc = f"大盘极弱({detail_str})，建议空仓"
        log(f"  🌡️ 综合评分: {env_score}/100 — {env_desc}", module=MODULE)
        return env_score, env_desc

    # ── 结构验证（继承V3，改用DataHub优先）──────────────────
    def check_structure(self, codes: list) -> 'pd.DataFrame':
        if not codes or not HAS_PANDAS:
            return pd.DataFrame()

        ts_codes = [normalize_code(c) for c in codes]
        log(f"🔍 [结构分析] {len(ts_codes)} 只...", module=MODULE)

        result_list = []

        # V10优先：DataHub缓存批量提取
        if HUB_OK:
            try:
                hist = _hub.get_history_batch(ts_codes, days=65)
                for code, group in hist.items():
                    if len(group) < 20:
                        continue
                    group = group.sort_values('trade_date').reset_index(drop=True)
                    ma5  = group.tail(5)['close'].mean()
                    ma10 = group.tail(10)['close'].mean()
                    ma20 = group.tail(20)['close'].mean()
                    last = float(group.iloc[-1]['close'])
                    is_bullish = (ma5 > ma10 > ma20)
                    high_20 = group.tail(20)['high'].max()
                    dist_to_high = (high_20 - last) / last * 100

                    vol_5d   = group.tail(5)['vol'].mean()
                    vol_prev = group.tail(10).head(5)['vol'].mean()
                    vol_ratio = vol_5d / vol_prev if vol_prev > 0 else 1.0
                    pct_5d = (last / float(group.iloc[-5]['close']) - 1) * 100 if len(group) >= 5 else 0

                    s = 0
                    s += 25 if is_bullish else (15 if last >= ma20 else 0)
                    s += 25 if 3 <= dist_to_high <= 15 else (10 if dist_to_high < 3 else 15)
                    s += 25 if 1.2 <= vol_ratio <= 2.5 else (10 if vol_ratio > 2.5 else 15)
                    s += 25 if pct_5d <= 5 else (15 if pct_5d <= 10 else 5)

                    result_list.append({
                        'code': code.split('.')[0],
                        'MA5': round(ma5, 2), 'MA10': round(ma10, 2), 'MA20': round(ma20, 2),
                        'high_20': round(float(high_20), 2),
                        'is_bullish': is_bullish,
                        'dist_to_high': round(float(dist_to_high), 1),
                        'vol_ratio': round(float(vol_ratio), 2),
                        'pct_5d': round(float(pct_5d), 1),
                        'struct_score': s
                    })
                if result_list:
                    return pd.DataFrame(result_list)
            except Exception as e:
                log(f"  ⚠️ DataHub结构分析: {e}", module=MODULE)

        # Tushare降级
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=65)).strftime('%Y%m%d')
        end   = (now_bj - datetime.timedelta(days=1)).strftime('%Y%m%d')
        BATCH = 15
        for i in range(0, len(ts_codes), BATCH):
            batch = ts_codes[i:i + BATCH]
            try:
                from jaeger_core import safe_tushare_call
                df_hist = safe_tushare_call(
                    'daily', '批量日线', max_retries=3, module=MODULE,
                    ts_code=','.join(batch), start_date=start, end_date=end
                )
                if df_hist is None or df_hist.empty:
                    continue
                for code, group in df_hist.groupby('ts_code'):
                    if len(group) < 20:
                        continue
                    group = group.sort_values('trade_date').reset_index(drop=True)
                    ma5  = group.tail(5)['close'].mean()
                    ma10 = group.tail(10)['close'].mean()
                    ma20 = group.tail(20)['close'].mean()
                    last = float(group.iloc[-1]['close'])
                    is_bullish = (ma5 > ma10 > ma20)
                    high_20 = group.tail(20)['high'].max()
                    dist_to_high = (high_20 - last) / last * 100
                    vol_5d   = group.tail(5)['vol'].mean()
                    vol_prev = group.tail(10).head(5)['vol'].mean()
                    vol_ratio = vol_5d / vol_prev if vol_prev > 0 else 1.0
                    pct_5d = (last / float(group.iloc[-5]['close']) - 1) * 100 if len(group) >= 5 else 0
                    s = 0
                    s += 25 if is_bullish else (15 if last >= ma20 else 0)
                    s += 25 if 3 <= dist_to_high <= 15 else (10 if dist_to_high < 3 else 15)
                    s += 25 if 1.2 <= vol_ratio <= 2.5 else (10 if vol_ratio > 2.5 else 15)
                    s += 25 if pct_5d <= 5 else (15 if pct_5d <= 10 else 5)
                    result_list.append({
                        'code': code.split('.')[0],
                        'MA5': round(ma5, 2), 'MA10': round(ma10, 2), 'MA20': round(ma20, 2),
                        'high_20': round(float(high_20), 2),
                        'is_bullish': is_bullish,
                        'dist_to_high': round(float(dist_to_high), 1),
                        'vol_ratio': round(float(vol_ratio), 2),
                        'pct_5d': round(float(pct_5d), 1),
                        'struct_score': s
                    })
            except Exception as e:
                log(f"  ⚠️ 结构分析: {e}", module=MODULE)
            time.sleep(0.3)
        return pd.DataFrame(result_list) if result_list else pd.DataFrame()

    # ── 多因子评分（继承V3）──────────────────────────────────
    def calc_score(self, df: 'pd.DataFrame', hot_industries: dict) -> 'pd.DataFrame':
        scores = pd.Series(0.0, index=df.index)

        if 'main_pct' in df.columns:
            mp = df['main_pct'].fillna(0).clip(lower=0)
            if mp.max() > mp.min():
                scores += (mp - mp.min()) / (mp.max() - mp.min()) * W_FUND
            scores += df['main_net'].fillna(0).apply(lambda x: -10 if x < 0 else 0)

        if 'struct_score' in df.columns:
            scores += (df['struct_score'].fillna(30) / 100) * W_STRUCTURE

        if 'circ_mv' in df.columns:
            df = df.copy()
            df['amount_mv_ratio'] = (df['amount'] /
                                     (df['circ_mv'].replace(0, float('nan')) * 10000) * 100)
            amr = df['amount_mv_ratio'].fillna(0)
            if amr.max() > amr.min():
                scores += (amr - amr.min()) / (amr.max() - amr.min()) * W_AMOUNT_MV

        if 'turnover_rate' in df.columns:
            turn = df['turnover_rate'].fillna(0)
            if turn.max() > turn.min():
                scores += (turn - turn.min()) / (turn.max() - turn.min()) * W_TURNOVER

        # V12.7: Regime 环境感知
        _regime = safe_json_load(os.path.join(TRACK_PATH, 'regime_today.json') if os.path.exists(os.path.join(TRACK_PATH, 'regime_today.json')) else os.path.join(os.path.dirname(TRACK_PATH), 'regime_today.json'), {})
        _regime_type = _regime.get('regime', 'OSCILLATION')
        _ap = _regime.get('adaptive_params', {})
        _hunter_max = _ap.get('hunter_max_picks', 5)
        _hunter_min_amount = _ap.get('hunter_min_amount', 3000)
        if _regime_type in ('BEAR_STRONG', 'PANIC'):
            _hunter_max = min(_hunter_max, 1)
            log("  🐻 BEAR模式: max_picks=1", module=MODULE)
        elif _regime_type == 'BEAR':
            _hunter_max = min(_hunter_max, 2)
        log(f"  📊 Regime={_regime_type} max_picks={_hunter_max} min_amount={_hunter_min_amount}", module=MODULE)

        # V12.7: 避雷板块过滤
        _sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
        _avoid_sectors = set(_sf.get('avoid_sectors', []))
        if _avoid_sectors and 'industry' in df.columns:
            _before = len(df)
            df = df[~df['industry'].apply(
                lambda ind: any(_av in str(ind) or str(ind) in _av for _av in _avoid_sectors) if pd.notna(ind) else False
            )].copy()
            _removed = _before - len(df)
            if _removed > 0:
                log(f"  🛡️ 避雷板块过滤: 移除{_removed}只", module=MODULE)

        if hot_industries and 'industry' in df.columns:
            max_c = max(hot_industries.values())
            df['sector_heat'] = df['industry'].map(hot_industries).fillna(0)
            if max_c > 0:
                scores += (df['sector_heat'] / max_c) * W_SECTOR

        if INTEL_OK:
            try:
                hot = yoga_loader.get_hot_sectors()
                for i in range(len(df)):
                    code = str(df.iloc[i]['code'])
                    tc   = normalize_code(code)
                    adj  = yoga_loader.get_score_adj(tc) if hasattr(yoga_loader, 'get_score_adj') else 0
                    if adj: scores.iloc[i] += adj
                    if hot and 'industry' in df.columns:
                        ind = str(df.iloc[i].get('industry', ''))
                        if any(h in ind for h in hot):
                            scores.iloc[i] += 5
            except Exception:
                pass

        # V9 BES + HotMoney
        try:
            from jaeger_earnings_catalyst import enrich_hunter_candidates
            _df_bes = enrich_hunter_candidates(df.copy())
            if 'bes_score' in _df_bes.columns:
                scores = scores + _df_bes['bes_score'].fillna(0).values
                df['bes_tag'] = _df_bes.get('bes_tag', pd.Series('', index=df.index))
        except Exception:
            pass
        # [V17.1 停用] HotMoney游资接力 长期零确认信号, 暂停调用
        # try:
        #     from jaeger_hot_money import enrich_hunter_with_hotmoney
        #     _df_hm = enrich_hunter_with_hotmoney(df.copy())
        #     if 'hotmoney_score' in _df_hm.columns:
        #         scores = scores + _df_hm['hotmoney_score'].fillna(0).values
        #         df['hotmoney_tag'] = _df_hm.get('hotmoney_tag', pd.Series('', index=df.index))
        # except Exception:
            pass

        # 高涨幅惩罚
        penalty = pd.Series(0.0, index=df.index)
        penalty[df['pct_chg'] > 6.0] = -15
        penalty[(df['pct_chg'] > 5.0) & (df['pct_chg'] <= 6.0)] = -8
        scores += penalty

        if 'pct_5d' in df.columns:
            p5 = pd.Series(0.0, index=df.index)
            p5[df['pct_5d'] > 20] = -15
            p5[(df['pct_5d'] > 12) & (df['pct_5d'] <= 20)] = -8
            scores += p5

        df = df.copy()
        df['score'] = scores.round(2)
        return df

    # ── V10新增：5分钟K线动量评分层 ──────────────────────────
    def apply_kline_scores(self, df: 'pd.DataFrame', kline_data: dict) -> 'pd.DataFrame':
        """
        将5分钟K线评分叠加到已有 score 上
        同时写入 kline_summary 列供AI prompt使用
        """
        df = df.copy()
        if not kline_data or not HAS_PANDAS:
            df['kline_score']   = 0
            df['kline_summary'] = '5mK线不可用'
            df['kline_break_up'] = False
            df['kline_trend'] = 'unknown'
            df['kline_vol_ratio'] = None
            return df

        kline_scores   = []
        kline_summaries = []
        kline_break_ups = []
        kline_trends = []
        kline_vol_ratios = []

        for _, row in df.iterrows():
            code = str(row.get('code', ''))
            info = kline_data.get(code, {})
            k_score = info.get('score', 0)
            k_summary = info.get('summary', '')
            k_break = info.get('break_up', False)
            k_trend = info.get('trend', 'unknown')
            k_vol_ratio = info.get('vol_ratio')
            kline_scores.append(k_score)
            kline_summaries.append(k_summary)
            kline_break_ups.append(k_break)
            kline_trends.append(k_trend)
            kline_vol_ratios.append(k_vol_ratio)

        df['kline_score']    = kline_scores
        df['kline_summary']  = kline_summaries
        df['kline_break_up'] = kline_break_ups
        df['kline_trend'] = kline_trends
        df['kline_vol_ratio'] = kline_vol_ratios
        df['score']          = df['score'] + df['kline_score']

        # break_up 额外奖励：优先排序
        df.loc[df['kline_break_up'] == True, 'score'] += 5

        log(f"  📈 K线评分叠加完成 | break_up: {df['kline_break_up'].sum()}只", module=MODULE)
        return df

    # ── 主流程 ────────────────────────────────────────────────
    def hunt(self):
        log("=" * 60, module=MODULE)
        log(f"🎯 [Hunter V10] 尾盘狙击 | {self.today_str}", module=MODULE)
        log(f"⏰ {self.now_bj.strftime('%H:%M:%S')} | "
            f"5mK线={'✅' if KLINE_OK else '⚠️未加载'} | "
            f"DataHub={'✅' if HUB_OK else '⚠️降级'}", module=MODULE)
        log("=" * 60, module=MODULE)

        # 1. 股票池
        log("\n📋 [股票池] 获取...", module=MODULE)
        basic_df = pd.DataFrame()
        if self.dl:
            basic_df = self.dl.get_basic_df()
            if basic_df is not None and not basic_df.empty:
                basic_df = basic_df[~basic_df["ts_code"].str.startswith("688")]
                basic_df = basic_df[~basic_df["ts_code"].str.endswith(".BJ")]
                if "name" in basic_df.columns:
                    basic_df = basic_df[~basic_df["name"].str.contains("ST|退", na=False)]
        elif HUB_OK:
            try:
                basic_df = _hub.get_daily_basic()
                if basic_df is not None and not basic_df.empty:
                    basic_df = basic_df[~basic_df['ts_code'].str.startswith('688')]
                    basic_df = basic_df[~basic_df['ts_code'].str.endswith('.BJ')]
                    if 'name' in basic_df.columns:
                        basic_df = basic_df[~basic_df['name'].str.contains('ST|退', na=False)]
            except Exception as e:
                log(f"  ⚠️ DataHub股票池: {e}", module=MODULE)
                basic_df = pd.DataFrame()

        if basic_df is None or basic_df.empty:
            log("❌ 无可用股票池，终止", module=MODULE)
            return

        log(f"  ✅ 股票池: {len(basic_df)} 只", module=MODULE)
        symbols = basic_df['symbol'].tolist() if 'symbol' in basic_df.columns else \
                  basic_df['ts_code'].str[:6].tolist()

        # 2. 全市场快照
        log(f"\n📡 [全市场扫描] 拉取 {len(symbols)} 只行情...", module=MODULE)
        snaps = relay_get_snapshots(symbols, module=MODULE)
        if not snaps:
            log("🚨 [熔断] 未获取到实时行情，终止", module=MODULE)
            push_wechat("🎯 Hunter 异常", "实时行情获取失败，无法运行", module=MODULE)
            return

        snapshot = pd.DataFrame(snaps)
        for col in ['price', 'pre_close', 'open', 'high', 'low',
                    'volume', 'amount', 'turnover_rate', 'circ_mv']:
            if col in snapshot.columns:
                snapshot[col] = pd.to_numeric(snapshot[col], errors='coerce')

        if 'name' in snapshot.columns:
            snapshot = snapshot.rename(columns={'name': 'name_snap'})
        else:
            snapshot['name_snap'] = ''
        snapshot['symbol_match'] = snapshot['code'].str.extract(r'(\d{6})')[0]
        merge_cols = [c for c in ['symbol', 'name', 'industry'] if c in basic_df.columns]
        if merge_cols and 'symbol' in merge_cols:
            snapshot = pd.merge(snapshot, basic_df[merge_cols],
                                left_on='symbol_match', right_on='symbol', how='left')
        snapshot['name'] = (
            snapshot.get('name', pd.Series(dtype=str))
            .fillna(snapshot['name_snap'])
            .fillna(snapshot['symbol_match'])
            .fillna(snapshot['code'])
        )
        snapshot['industry'] = snapshot.get('industry', pd.Series(dtype=str)).fillna('未知')
        snapshot['pct_chg'] = (
            (snapshot['price'] - snapshot['pre_close']) / snapshot['pre_close'] * 100
        ).where(snapshot['pre_close'] > 0)

        # circ_mv 单位自适应
        if 'circ_mv' in snapshot.columns:
            circ_median = snapshot['circ_mv'].dropna().median()
            if circ_median > 0 and circ_median < 1000:
                _circ_min, _circ_max = MIN_CIRC_MV, MAX_CIRC_MV
            else:
                _circ_min, _circ_max = MIN_CIRC_MV * 10000, MAX_CIRC_MV * 10000
        else:
            _circ_min, _circ_max = MIN_CIRC_MV, MAX_CIRC_MV

        log(f"✅ 有效行情: {len(snapshot)} 条", module=MODULE)

        # 3. 大盘环境
        env_score, env_desc = self.check_market_env(snapshot_df=snapshot)
        if env_score <= 20:
            log("🚨 [熔断] 大盘极端恐慌，今日收兵！", module=MODULE)
            # [V23.1静默] 无结果类推送不打扰用户
            # push_wechat("🐺 Hunter: 今日空仓",
            #             f"大盘极端恐慌（评分{env_score}），不开新仓。\n{env_desc}",
            #             module=MODULE)
            return

        # 4. 初筛
        log("\n🔍 [初筛] 尾盘过滤条件...", module=MODULE)
        cond = ((snapshot['pct_chg'] >= MIN_PCT) &
                (snapshot['pct_chg'] <= MAX_PCT) &
                (snapshot['amount']  >= MIN_AMOUNT) &
                (snapshot['turnover_rate'] >= MIN_TURNOVER))
        if 'circ_mv' in snapshot.columns:
            cond = cond & (snapshot['circ_mv'] >= _circ_min) & (snapshot['circ_mv'] <= _circ_max)

        candidates = snapshot[cond].copy()
        if len(candidates) < 5:
            cond2 = ((snapshot['pct_chg'] >= MIN_PCT) &
                     (snapshot['pct_chg'] <= MAX_PCT) &
                     (snapshot['amount'] >= 2000))
            candidates = snapshot[cond2].copy()

        if candidates.empty:
            msg = f"大盘评分{env_score}，无标的通过初筛，建议空仓。"
            log(f"⭕ {msg}", module=MODULE)
            # [V23.1静默] push_wechat("🐺 Hunter: 今日无票", msg, module=MODULE)
            return
        log(f"  ✅ 初筛通过: {len(candidates)} 只", module=MODULE)

        # 5. 板块热度
        hot_industries = {}
        if 'industry' in candidates.columns:
            cnt = candidates['industry'].value_counts()
            hot_industries = {k: v for k, v in cnt.items() if v >= 2 and k}
            if hot_industries:
                top = max(hot_industries, key=hot_industries.get)
                log(f"  🔥 热门板块: {top} ({hot_industries[top]}只)", module=MODULE)

        # 6. 资金流（成交额前100）
        candidates = candidates.sort_values('amount', ascending=False).head(100)
        fund_data = relay_get_fund_flows(candidates['code'].tolist(), module=MODULE)

        candidates = candidates.copy()
        candidates['main_net']   = candidates['code'].map(lambda c: fund_data.get(c, {}).get('main_net', 0))
        candidates['main_pct']   = candidates['code'].map(lambda c: fund_data.get(c, {}).get('main_pct', 0))
        candidates['retail_net'] = candidates['code'].map(lambda c: fund_data.get(c, {}).get('retail_net', 0))

        # 7. 资金过滤
        fund_ok = ((candidates['main_net'] > 0) &
                   ((candidates['main_pct'] >= FUND_NET_PCT) |
                    (candidates['main_net'] >= FUND_NET_VAL)))
        fund_candidates = candidates[fund_ok].copy()
        if fund_candidates.empty:
            fund_candidates = candidates[candidates['main_net'] >= -500].copy()
            if fund_candidates.empty:
                # [V23.1静默] push_wechat("🐺 Hunter: 今日无票", ...)
                log(f"⭕ 大盘评分{env_score}，主力无明显买入意愿，建议空仓。", module=MODULE)
                return
        log(f"  ✅ 资金过滤通过: {len(fund_candidates)} 只", module=MODULE)

        # 8. 结构验证
        top30 = fund_candidates.nlargest(30, 'amount')
        struct_df = self.check_structure(top30['code'].tolist())
        if not struct_df.empty:
            fund_candidates = pd.merge(fund_candidates, struct_df, on='code', how='left')
            fund_candidates['struct_score'] = fund_candidates['struct_score'].fillna(30)
        else:
            fund_candidates = fund_candidates.copy()
            fund_candidates['struct_score'] = 30

        # 9. 多因子评分
        log("\n📐 [多因子评分]", module=MODULE)
        fund_candidates = self.calc_score(fund_candidates, hot_industries)
        if env_score <= 30:
            fund_candidates.loc[fund_candidates['pct_chg'] > 5.0, 'score'] -= 10

        # ── V10新增步骤9.5：5分钟K线动量评分 ──────────────────
        log("\n📈 [步骤9.5 | 5分钟K线动量] 尾盘量能验证...", module=MODULE)
        top20_codes = fund_candidates.nlargest(20, 'score')['code'].tolist()
        kline_data  = kline_momentum_score(top20_codes)
        fund_candidates = self.apply_kline_scores(fund_candidates, kline_data)
        # ── END V10 ────────────────────────────────────────────

        fund_candidates = fund_candidates.sort_values('score', ascending=False)
        top_picks = fund_candidates.head(8)

        # 10. 输出候选（含K线信息）
        log("\n" + "=" * 60, module=MODULE)
        log(f"🏆 [尾盘候选] 大盘评分:{env_score}/100  {env_desc}", module=MODULE)
        log("=" * 60, module=MODULE)
        for _, row in top_picks.iterrows():
            mn = row.get('main_net', 0)
            mn_tag  = f"💰+{mn:.0f}万" if mn > 0 else f"🚨{mn:.0f}万"
            k_tag   = f" | {row.get('kline_summary', '')}" if row.get('kline_summary') else ''
            bu_tag  = " 🚀" if row.get('kline_break_up') else ''
            log(f"  [{row['code']} {row.get('name','')}]{bu_tag} "
                f"涨{row.get('pct_chg',0):.1f}% | {mn_tag} | "
                f"结构{row.get('struct_score','-')}分 | 综合{row.get('score',0):.1f}分{k_tag}",
                module=MODULE)

        # 11. DataGuard校验
        valid_picks = []
        for _, s in top_picks.iterrows():
            price = float(s.get('price', 0) or s.get('pre_close', 0) or 0)
            name  = str(s.get('name', ''))
            if price > 0 and name and name not in ('股票名', 'unknown', '', 'nan'):
                valid_picks.append(s)
            else:
                log(f"⚠️ [DataGuard] 剔除 {s.get('code','')} (价格:{price}/名称:{name})",
                    module=MODULE)

        if not valid_picks:
            log("❌ [DataGuard] 无有效候选进入AI环节", module=MODULE)
            return
        log(f"🛡️ [DataGuard] 校验完成: {len(valid_picks)} 只", module=MODULE)
        write_tail_candidate_snapshots(self.today_str, [s.to_dict() for s in valid_picks], env_score)

        # 12. AI裁决（V10：prompt注入K线摘要）
        import datetime as _dt
        next_day = (self.now_bj + _dt.timedelta(days=1)).strftime('%Y%m%d')

        intel_ctx = ""
        if INTEL_OK:
            try:
                ctx = yoga_loader.get_intel_context(max_chars=600)
                if ctx:
                    intel_ctx = f"\n\n情报参考:\n{ctx}"
            except Exception:
                pass

        lines = []
        for s in valid_picks:
            price = float(s.get('price', 0) or s.get('pre_close', 0) or 0)
            k_summary = s.get('kline_summary', '')
            k_break   = '🚀放量突破' if s.get('kline_break_up') else ''
            lines.append(
                f"[{s['code']} {s.get('name','')}] "
                f"当日价格:{float(price):.2f}元 | "
                f"涨幅:{s.get('pct_chg',0):.1f}% | 换手:{s.get('turnover_rate',0):.1f}% | "
                f"主力净:{s.get('main_net',0):.0f}万(净比{s.get('main_pct',0):.1f}%) | "
                f"结构:{s.get('struct_score','-')}分 | 综合:{s.get('score',0):.1f}"
                + (f" | {k_break} {k_summary}" if k_summary else '')
            )

        prompt = f"""你是一个极度冷静的短线狙击手。风格：次日低吸T+1/T+2出，目标3%+。{intel_ctx}
现在是 {self.now_bj.strftime('%H:%M')} 尾盘时段，候选标的（含5分钟K线动量）：

{chr(10).join(lines)}

大盘环境：{env_desc}（评分{env_score}/100）
5分钟K线说明：🚀放量突破=次日跳空概率高 | ↑量能健康=趋势延续 | ⚠️放量下跌=慎入

## 任务：制定次日低吸入场计划（不追今日高开）
优先选择「5m放量突破」或「量能健康向上」的标的，回避「放量下跌」的标的。

## 严格只输出以下JSON（不要markdown代码块，不要其他文字）：
{{
  "plan_date": "{next_day}",
  "env_score": {env_score},
  "picks": [
    {{
      "ts_code": "股票代码(带后缀.SZ或.SH)",
      "name": "股票真实名称",
      "today_close": 当日收盘价纯数字,
      "entry_zone_low": 明日入场下沿纯数字,
      "entry_zone_high": 明日入场上沿纯数字,
      "stop_loss": 止损价纯数字,
      "target": 目标价纯数字,
      "hold_days": "T+1",
      "reason": "理由30字内",
      "invalidation": "放弃条件10字内"
    }}
  ],
  "no_trade_reason": null
}}

规则：picks最多2只；entry_zone_high <= today_close；env_score<40时picks必须为空。"""

        log("\n🧠 AI终极裁决...", module=MODULE)
        ai_result = call_ai_chain(prompt, module=MODULE)
        hunter_plan = _safe_parse_plan(ai_result, self.today_str, env_score)

        # 13. 保存计划
        plan_file      = os.path.join(TRACK_PATH, f'hunter_plan_{self.today_str}.json')
        plan_file_link = os.path.join(TRACK_PATH, 'hunter_plan.json')
        safe_json_save(plan_file, hunter_plan)
        safe_json_save(plan_file_link, hunter_plan)

        # V11.2: 注入 Watchlist
        try:
            from jaeger_core import inject_watchlist
            if hunter_plan.get("picks"):
                inject_watchlist(hunter_plan["picks"], source="hunter", max_inject=3)
        except Exception as e:
            log(f"⚠️ Hunter Watchlist注入失败: {e}", module=MODULE)

        log(f"💾 猎杀计划: {plan_file}", module=MODULE)

        candidates_data = {
            'date': self.today_str, 'env_score': env_score, 'candidates': []
        }
        for p in hunter_plan.get('picks', []):
            candidates_data['candidates'].append({
                'ts_code':    p.get('ts_code', ''),
                'code':       p.get('ts_code', '').split('.')[0],
                'name':       p.get('name', ''),
                'close_price': float(p.get('today_close', 0)),
                'entry_zone': [float(p.get('entry_zone_low', 0)), float(p.get('entry_zone_high', 0))],
                'stop_loss':  float(p.get('stop_loss', 0)),
                'target':     float(p.get('target', 0)),
                'hold_days':  p.get('hold_days', 'T+1'),
                'reason':     p.get('reason', ''),
                'invalidation': p.get('invalidation', ''),
            })
        safe_json_save(os.path.join(TRACK_PATH, f'hunter_candidates_{self.today_str}.json'),
                       candidates_data)

        # 14. 微信推送（含K线标记）
        cand_text = "\n".join([f"- {l}" for l in lines])
        if hunter_plan.get('picks'):
            plan_lines = ["### 📍 明日低吸等待区间"]
            for p in hunter_plan['picks']:
                plan_lines.append(
                    f"**{p['name']}** ({p['ts_code']})\n"
                    f"入场: {p['entry_zone_low']}-{p['entry_zone_high']} | "
                    f"止损: {p['stop_loss']} | 目标: {p['target']}\n"
                    f"理由: {p['reason']} | 放弃: {p['invalidation']}"
                )
            plan_text = "\n\n".join(plan_lines)
        else:
            reason = hunter_plan.get('no_trade_reason', '') or 'AI无响应'
            plan_text = f"### 💤 今日无票\n{reason}"

        push_wechat(
            f"🎯 Hunter V10 [{len(hunter_plan.get('picks',[]))}只明日计划] | {self.now_bj.strftime('%H:%M')}",
            f"## 🌡️ 大盘环境\n{env_desc}（评分{env_score}/100）\n\n"
            f"## 📊 候选 TOP（含5m K线动量）\n{cand_text}\n\n---\n{plan_text}",
            module=MODULE
        )

        log("\n" + "=" * 60, module=MODULE)
        log(f"✅ [Hunter V10] 狙击完毕 | {self.now_bj.strftime('%H:%M:%S')}", module=MODULE)
        log("=" * 60, module=MODULE)


# ============================================================
# 入口
# ============================================================
if __name__ == '__main__':
    try:
        hunter = JaegerHunterV10()
        hunter.hunt()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Hunter V10 异常退出", e, MODULE)
        import traceback
        traceback.print_exc()
