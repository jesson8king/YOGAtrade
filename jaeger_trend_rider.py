#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🏄 Jaeger Trend Rider  V10 — 均线趋势骑行选股
============================================================
V10 重构核心变更：
  [★] 彻底消灭批次拉取
      原版：562批次×0.35s×n个并发脚本 → 触发Tushare限流
      V10：0 次Tushare调用，全部从DataHub日缓存读取
      DataHub在08:25预取一次（3次API调用），覆盖全系统

  [★] 数据流重构
      jaeger_data_hub.py → 预取 → daily_cache/YYYYMMDD/*.parquet
      TrendRider         → get_history_batch() → 瞬时读取

  [★] 策略层升级
      L6新增：5日动量因子（DataHub merged层已含daily_basic）
      L7 AI精选：提供行业热度、资金流向辅助信息

  [保持] 7层漏斗逻辑完全不变（L1-L7）
  [保持] 入场/止损/三级目标价计算不变
  [保持] Sentinel注入接口不变

运行时序（crontab）:
  08:25  jaeger_data_hub.py prefetch（预取当日数据）
  15:35  jaeger_trend_rider.py（本脚本，读缓存 0ms I/O）
============================================================
"""

import os
import sys
import json
import time
import datetime

import pandas as pd

try:
    from jaeger_stock_analyzer import batch_analysis_reports, format_report_text
    ANALYZER_OK = True
except ImportError:
    ANALYZER_OK = False
    def batch_analysis_reports(*a, **kw): return {}
    def format_report_text(r): return ''
import numpy as np

# ── 加固基础层 ────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        get_config, push_wechat, call_ai_chain,
        safe_json_save, safe_json_load, get_today_str,
        relay_post, normalize_code, format_amount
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
    def normalize_code(c): return c
    def format_amount(v): return str(v)

# ── DataHub（V10核心数据层）────────────────────────────────
try:
    from jaeger_data_hub import DataHub
    _hub = DataHub()
    HUB_OK = True
except ImportError:
    HUB_OK = False
    _hub = None
    log("⚠️ [TrendRider] jaeger_data_hub 未找到，将降级使用Tushare")

# ── 可选模块 ──────────────────────────────────────────────
try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

MODULE = 'TrendRider'

# ============================================================
# 策略参数 — 动态因子驱动 (V11)
# ============================================================
try:
    from dynamic_factors import get_dynamic_params, get_market_mode
    _DF = get_dynamic_params('trend_rider')
    _DF_OK = True
except ImportError:
    _DF = {}
    _DF_OK = False
    log("⚠️ dynamic_factors 未找到, 使用静态默认参数", module=MODULE)

MIN_CIRC_MV    = _DF.get('MIN_CIRC_MV',      30)     # 最低流通市值(亿)
MIN_AVG_AMOUNT = _DF.get('MIN_AVG_AMOUNT',  3000)     # 近20日日均成交额(万)
MAX_PCT_TODAY  = _DF.get('MAX_PCT_TODAY',     5.0)     # 当日最大涨幅(%)
MIN_PCT_TODAY  = _DF.get('MIN_PCT_TODAY',    -3.0)     # 当日最小涨跌幅

MA20_SLOPE_MIN = _DF.get('MA20_SLOPE_MIN',    2.0)    # 10日MA20最低斜率(%)
MA20_SLOPE_MAX = _DF.get('MA20_SLOPE_MAX',   15.0)    # 10日MA20最高斜率(%)

PULLBACK_MAX   = _DF.get('PULLBACK_MAX',      5.0)    # 距MA20最大距离(%)
PULLBACK_BEST  = _DF.get('PULLBACK_BEST',     2.0)    # 距MA20最佳距离(%)
MIN_TREND_SCORE = _DF.get('MIN_TREND_SCORE', 40)      # 趋势总分门槛(V11新增)

W_RIDING_DAYS  = 25
W_SLOPE_STABLE = 20
W_PULLBACK     = 20
W_NEW_HIGH     = 15
W_VOL_PRICE    = 10
W_MA60_DIST    = 10


# ============================================================
# 数据访问层（DataHub优先 → Tushare降级）
# ============================================================

class DataAccessLayer:
    """统一数据访问：DataHub(缓存) / Tushare(降级)"""

    def __init__(self, today_str: str):
        self.today_str = today_str
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj = datetime.datetime.now(tz_bj)

    def get_stock_pool(self) -> pd.DataFrame:
        """获取过滤后的股票池（排除ST/科创/北交所）"""
        if HUB_OK:
            try:
                df = _hub.get_daily_basic()   # 含流通市值/行业
                if df is not None and not df.empty:
                    # [修复] 合并basic_cache的name字段，确保ST过滤生效
                    # get_daily_basic()不含name列，需从basic_cache补充
                    try:
                        basic = _hub.get_basic_cache()
                        if not basic.empty and 'name' in basic.columns:
                            df = df.merge(basic[['ts_code','name']], on='ts_code', how='left')
                    except Exception:
                        pass
                    # 过滤
                    mask = (
                        ~df['ts_code'].str.startswith('688') &
                        ~df['ts_code'].str.endswith('.BJ') &
                        ~df.get('name', pd.Series(dtype=str)).str.contains('ST|退', na=False)
                    )
                    df = df[mask].copy()
                    # circ_mv 单位处理（DataHub返回万元）
                    if 'circ_mv' in df.columns:
                        df['circ_mv_yi'] = pd.to_numeric(df['circ_mv'], errors='coerce') / 10000
                        df = df[df['circ_mv_yi'] >= MIN_CIRC_MV]
                    log(f"  ✅ [DataHub] 股票池: {len(df)} 只", module=MODULE)
                    return df
            except Exception as e:
                log(f"  ⚠️ DataHub股票池失败: {e}", module=MODULE)

        # Tushare降级
        try:
            from jaeger_core import safe_tushare_call
            df = safe_tushare_call('stock_basic', '股票池', module=MODULE,
                                   exchange='', list_status='L',
                                   fields='ts_code,symbol,name,industry,circ_mv')
            if df is not None and not df.empty:
                df = df[~df['ts_code'].str.startswith('688')]
                df = df[~df['ts_code'].str.endswith('.BJ')]
                df = df[~df['name'].str.contains('ST|退', na=False)]
                log(f"  ✅ [Tushare降级] 股票池: {len(df)} 只", module=MODULE)
                return df
        except Exception as e:
            log(f"  ❌ 股票池获取失败: {e}", module=MODULE)
        return pd.DataFrame()

    def get_history_batch(self, ts_codes: list, days: int = 80) -> dict:
        """
        批量获取历史日K线 → {ts_code: DataFrame}

        V10核心：DataHub路径=零Tushare调用，从parquet groupby瞬时提取
        降级路径：单次Tushare batch调用（trade_date参数，非逐只拉取）
        """
        if HUB_OK:
            try:
                t0 = time.time()
                result = _hub.get_history_batch(ts_codes, days=days)
                elapsed = time.time() - t0
                log(f"  ✅ [DataHub] 历史K线: {len(result)}/{len(ts_codes)} 只 | {elapsed:.1f}s", module=MODULE)
                return result
            except Exception as e:
                log(f"  ⚠️ DataHub历史K线失败: {e}，降级拉取...", module=MODULE)

        # 降级：Tushare批量（仍比逐只好得多）
        return self._fetch_history_tushare(ts_codes, days)

    def _fetch_history_tushare(self, ts_codes: list, days: int) -> dict:
        """Tushare批量降级拉取（一次trade_date覆盖多天，不是逐只循环）"""
        from jaeger_core import safe_tushare_call
        log(f"  📡 [Tushare降级] 批量拉取近{days}天日线...", module=MODULE)
        result = {}
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start_date = (now_bj - datetime.timedelta(days=days + 30)).strftime('%Y%m%d')
        end_date = self.today_str

        # 分批但每批更大（100只），减少请求次数
        BATCH = 100
        total_batches = (len(ts_codes) + BATCH - 1) // BATCH
        for i in range(0, len(ts_codes), BATCH):
            batch = ts_codes[i:i + BATCH]
            batch_num = i // BATCH + 1
            try:
                df = safe_tushare_call(
                    'daily', f'批次{batch_num}/{total_batches}', module=MODULE,
                    ts_code=','.join(batch),
                    start_date=start_date, end_date=end_date
                )
                if df is not None and not df.empty:
                    for code, group in df.groupby('ts_code'):
                        group = group.sort_values('trade_date').reset_index(drop=True)
                        if len(group) >= 30:
                            result[code] = group
                if batch_num % 5 == 0 or batch_num == total_batches:
                    log(f"  [{batch_num}/{total_batches}] 已获取{len(result)}只", module=MODULE)
            except Exception as e:
                log(f"  ⚠️ 批次{batch_num}: {e}", module=MODULE)
            time.sleep(1.5)  # 多进程保护：1.5s间隔

        log(f"  ✅ Tushare降级: {len(result)} 只", module=MODULE)
        return result


# ============================================================
# 主策略类
# ============================================================

class TrendRiderV10:

    def __init__(self, dry_run: bool = False):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj   = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.dry_run  = dry_run
        self.dal      = DataAccessLayer(self.today_str)

    # ── L1: 基础过滤 ─────────────────────────────────────

    def _get_regime(self) -> str:
        if not hasattr(self, '_regime_cache'):
            import json as _j
            try:
                with open(TRACK_PATH+'/regime.json') as _f: self._regime_cache = _j.load(_f).get('regime','OSCILLATION')
            except: self._regime_cache = 'OSCILLATION'
        return self._regime_cache

    def filter_L1(self, hist_data: dict, pool_df: pd.DataFrame) -> list:
        """基础过滤：成交额/当日涨跌幅，流通市值已在get_stock_pool预过滤"""
        passed = []
        for ts_code, df in hist_data.items():
            if len(df) < 20:
                continue
            last = df.iloc[-1]
            pct_chg = float(last.get('pct_chg', 0) or 0)
            if pct_chg > MAX_PCT_TODAY or pct_chg < MIN_PCT_TODAY:
                continue
            # 近20日日均成交额（amount单位：千元 → /10=万元）
            avg_amount = df.tail(20)['amount'].mean() / 10
            if avg_amount < MIN_AVG_AMOUNT:
                continue
            passed.append(ts_code)
        log(f"  L1 基础过滤: {len(passed)} 只通过", module=MODULE)
        return passed

    # ── L2: 均线多头排列 ─────────────────────────────────
    def filter_L2(self, ts_codes: list, hist_data: dict) -> list:
        """MA5 > MA10 > MA20 > MA60 且 close > MA5"""
        passed = []
        for code in ts_codes:
            df = hist_data[code]
            if len(df) < 60:
                continue
            c = df['close'].values
            ma5, ma10, ma20 = c[-5:].mean(), c[-10:].mean(), c[-20:].mean()
            ma60 = c[-60:].mean()
            _osc = self._get_regime() in ('OSCILLATION','BEAR_WEAK')
            if (_osc and ma5>ma10>ma20 and c[-1]>=ma5*0.99) or (not _osc and ma5>ma10>ma20>ma60 and c[-1]>ma5):
                passed.append(code)
        log(f"  L2 均线多头排列: {len(passed)} 只通过", module=MODULE)
        return passed

    # ── L3: MA20斜率 ────────────────────────────────────
    def calc_ma20_slope(self, df: pd.DataFrame) -> dict:
        c = df['close'].values
        if len(c) < 30:
            return None
        ma20_now  = c[-20:].mean()
        ma20_10ag = c[-30:-10].mean()
        ma20_5ag  = c[-25:-5].mean()
        if ma20_10ag <= 0:
            return None
        slope_10d = (ma20_now - ma20_10ag) / ma20_10ag * 100
        slope_5d  = (ma20_now - ma20_5ag) / ma20_5ag * 100

        daily_slopes = []
        for i in range(10):
            if len(c) >= 21 + i:
                ma_t = c[-(20+i):len(c)-i].mean() if i > 0 else c[-20:].mean()
                ma_y = c[-(21+i):len(c)-1-i].mean()
                if ma_y > 0:
                    daily_slopes.append((ma_t - ma_y) / ma_y * 100)
        slope_std = float(np.std(daily_slopes)) if daily_slopes else 999.0

        return {
            'slope_10d': round(slope_10d, 2),
            'slope_5d':  round(slope_5d, 2),
            'slope_std': round(slope_std, 4),
            'ma20':      round(float(ma20_now), 2),
            'slope_not_declining': slope_5d >= slope_10d * 0.7
        }

    def filter_L3(self, ts_codes: list, hist_data: dict) -> tuple:
        passed, slope_info = [], {}
        for code in ts_codes:
            info = self.calc_ma20_slope(hist_data[code])
            if info is None:
                continue
            _smin=1.0 if self._get_regime() in ('OSCILLATION','BEAR_WEAK') else MA20_SLOPE_MIN
            if _smin <= info['slope_10d'] <= MA20_SLOPE_MAX and info['slope_not_declining']:
                passed.append(code)
                slope_info[code] = info
        log(f"  L3 MA20斜率检测: {len(passed)} 只通过", module=MODULE)
        return passed, slope_info

    # ── L4: 回踩买点 ────────────────────────────────────
    def filter_L4(self, ts_codes: list, hist_data: dict, slope_info: dict) -> tuple:
        passed, pullback_info = [], {}
        for code in ts_codes:
            df = hist_data[code]
            ma20 = slope_info[code]['ma20']
            last_close = float(df.iloc[-1]['close'])
            last_low   = float(df.iloc[-1]['low'])
            dist_pct   = (last_close - ma20) / ma20 * 100

            if dist_pct < -1.0 or dist_pct > PULLBACK_MAX:
                continue
            intraday_touch = abs(last_low - ma20) / ma20 * 100 <= 1.5

            if 0 <= dist_pct <= PULLBACK_BEST:
                pb_score = 20
            elif dist_pct <= 3.0:
                pb_score = 15
            elif intraday_touch and last_close > ma20:
                pb_score = 10
            else:
                pb_score = 5

            passed.append(code)
            pullback_info[code] = {
                'dist_pct':       round(dist_pct, 2),
                'intraday_touch': intraday_touch,
                'pb_score':       pb_score
            }
        log(f"  L4 回踩买点识别: {len(passed)} 只通过", module=MODULE)
        return passed, pullback_info

    # ── L5: 量价健康度 ────────────────────────────────────
    def filter_L5(self, ts_codes: list, hist_data: dict) -> tuple:
        passed, vol_info = [], {}
        for code in ts_codes:
            df = hist_data[code]
            if len(df) < 20:
                continue
            vol   = df['vol'].values
            close = df['close'].values
            pct   = df['pct_chg'].values if 'pct_chg' in df.columns else np.diff(close) / close[:-1] * 100

            vol_5d, vol_20d = vol[-5:].mean(), vol[-20:].mean()
            if vol_20d <= 0:
                continue
            vol_ratio = vol_5d / vol_20d
            if vol_ratio < 0.6 or vol_ratio > 2.5:
                continue

            pct_20d = pct[-20:] if len(pct) >= 20 else pct
            if float(np.min(pct_20d)) < -7.0:
                continue

            up_vols = [vol[j] for j in range(-20, 0) if abs(j) <= len(pct) and pct[j] > 0]
            dn_vols = [vol[j] for j in range(-20, 0) if abs(j) <= len(pct) and pct[j] < 0]
            vp_score = 0
            if up_vols and dn_vols:
                if np.mean(up_vols) > np.mean(dn_vols) * 1.2:
                    vp_score = 10
                elif np.mean(up_vols) > np.mean(dn_vols):
                    vp_score = 5

            passed.append(code)
            vol_info[code] = {
                'vol_ratio': round(float(vol_ratio), 2),
                'max_drop':  round(float(np.min(pct_20d)), 1),
                'vp_score':  vp_score
            }
        log(f"  L5 量价健康度: {len(passed)} 只通过", module=MODULE)
        return passed, vol_info

    # ── L6: 趋势综合评分 ────────────────────────────────
    def score_trend(self, code: str, hist_data: dict,
                    slope_info: dict, pullback_info: dict, vol_info: dict) -> tuple:
        df = hist_data[code]
        close       = df['close'].values
        high_prices = df['high'].values
        score = 0

        # 因子1：MA20骑行天数 (25分)
        riding_days = 0
        for i in range(1, min(len(close), 60) + 1):
            idx = -i
            if abs(idx) + 19 <= len(close):
                ma20_at = close[idx-19:idx+1].mean() if idx != -1 else close[-20:].mean()
                if close[idx] >= ma20_at * 0.98:
                    riding_days += 1
                else:
                    break
        score += 25 if riding_days >= 40 else (20 if riding_days >= 30 else
                 15 if riding_days >= 20 else 8 if riding_days >= 10 else 0)

        # 因子2：斜率稳定性 (20分)
        std = slope_info.get(code, {}).get('slope_std', 999)
        score += 20 if std < 0.03 else (15 if std < 0.06 else 10 if std < 0.10 else 5 if std < 0.15 else 0)

        # 因子3：回踩精度 (20分)
        score += pullback_info.get(code, {}).get('pb_score', 0)

        # 因子4：新高频率 (15分)
        if len(close) >= 20:
            h20 = high_prices[-20:].max()
            ratio = sum(1 for i in range(-20, 0) if high_prices[i] >= h20 * 0.98) / 20
            score += 15 if ratio >= 0.3 else 10 if ratio >= 0.2 else 5 if ratio >= 0.1 else 0

        # 因子5：量价配合 (10分)
        score += vol_info.get(code, {}).get('vp_score', 0)

        # 因子6：离MA60距离 (10分)
        if len(close) >= 60:
            ma60 = close[-60:].mean()
            dist = (close[-1] - ma60) / ma60 * 100
            score += 10 if dist <= 15 else 7 if dist <= 25 else 3 if dist <= 35 else 0

        # V10新增因子7：5日动量（DataHub merged层含pct_chg）
        if len(close) >= 5:
            mom_5d = (close[-1] / close[-5] - 1) * 100
            # 强势但未过热（+2%~+8%）加分
            if 2.0 <= mom_5d <= 8.0:
                score += 5
            elif mom_5d > 8.0:
                score -= 5  # 短期过热惩罚

        return score, riding_days

    # ── 入场/止损/目标价精算 ─────────────────────────────
    def calc_trade_plan(self, code: str, hist_data: dict, slope_info: dict) -> dict:
        df    = hist_data[code]
        close = df['close'].values
        highs = df['high'].values
        lows  = df['low'].values
        last_close = float(close[-1])
        ma20       = slope_info[code]['ma20']

        # ATR14
        atr_vals = []
        for i in range(-14, 0):
            if abs(i) < len(close):
                h, l, pc = float(highs[i]), float(lows[i]), float(close[i-1]) if abs(i-1) < len(close) else float(close[i])
                atr_vals.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr14 = float(np.mean(atr_vals)) if atr_vals else last_close * 0.03

        entry_high = round(min(ma20 * 1.02, last_close * 1.02), 2)
        entry_low  = round(ma20 * 0.99, 2)
        stop_loss  = round(ma20 - atr14 * 1.5, 2)
        entry_mid  = (entry_high + entry_low) / 2
        target_1   = round(entry_mid + atr14 * 2, 2)
        target_2   = round(entry_mid + atr14 * 3.5, 2)
        target_3   = round(float(highs[-60:].max()) if len(highs) >= 60 else float(highs.max()), 2)
        if target_3 <= target_2:
            target_3 = round(target_2 * 1.03, 2)

        return {
            'entry_zone':   [entry_low, entry_high],
            'stop_loss':    stop_loss,
            'target_1':     target_1,
            'target_2':     target_2,
            'target_3':     target_3,
            'trailing_pct': 5,
            'atr14':        round(atr14, 2),
            'ma20':         ma20,
            'last_close':   round(last_close, 2)
        }

    # ── L7: AI精选 ──────────────────────────────────────
    def ai_select(self, candidates: list) -> list:
        if not candidates:
            return candidates

        intel_ctx = ""
        if INTEL_OK:
            try:
                ctx = yoga_loader.get_intel_context(max_chars=400)
                if ctx:
                    intel_ctx = f"\n\n情报参考:\n{ctx}"
            except Exception:
                pass

        # ── 批量生成结构化技术分析报告 ──
        analysis_reports = {}
        if ANALYZER_OK:
            try:
                codes = [c['ts_code'] for c in candidates]
                analysis_reports = batch_analysis_reports(codes, _hub)
                log(f"  \U0001f4ca 结构化报告生成: {len(analysis_reports)} 只", module=MODULE)
            except Exception as e:
                log(f"  \u26a0\ufe0f 结构化分析异常: {e}", module=MODULE)

        lines = []
        for c in candidates:
            base = (f"[{c['ts_code']} {c['name']}] "
                    f"趋势:{c['trend_score']}分 | 骑行{c['riding_days']}天 | "
                    f"MA20斜率:{c['slope_10d']}% | 回踩:{c['dist_pct']}% | "
                    f"量比:{c['vol_ratio']} | 入场:{c['entry_zone'][0]}-{c['entry_zone'][1]} | "
                    f"止损:{c['stop_loss']} | 目标1:{c['target_1']} 目标2:{c['target_2']}")
            report = analysis_reports.get(c['ts_code'], {})
            tech_text = format_report_text(report)
            if tech_text:
                base += '\n' + tech_text
            lines.append(base)

        nl = chr(10)
        prompt = f"""你是专注趋势交易的量化分析师。以下是通过7层漏斗筛选的「沿MA20稳步上涨」趋势股：{intel_ctx}

{nl.join(lines)}

请精选3~5只最优标的，评估维度：
1. 技术形态（MACD/KDJ/RSI共振确认，金叉+偏强=加分）
2. 量价配合（放量突破优先，缩量上涨需警惕背离）
3. 趋势健康度（均线多头排列+高低点上升优先）
4. 买点时机（回踩支撑位+布林中下轨优先）
5. 止损合理性（止损位应在关键支撑下方）

严格输出JSON（不要markdown）：
{{
  "selected": [
    {{"ts_code": "代码", "reason": "理由30字内", "confidence": "high/medium/low", "hold_days": "5-10天"}}
  ],
  "dropped": ["被淘汰代码"],
  "summary": "整体评价20字内"
}}"""

        log("🧠 [L7 AI精选] 调用中...", module=MODULE)
        ai_result = call_ai_chain(prompt, module=MODULE)

        if ai_result:
            try:
                import re
                clean = re.sub(r'```(?:json)?', '', ai_result).replace('```', '').strip()
                m = re.search(r'\{.*\}', clean, re.DOTALL)
                ai_json = json.loads(m.group(0)) if m else json.loads(clean)
                selected_codes = {s['ts_code'] for s in ai_json.get('selected', [])}
                ai_reasons     = {s['ts_code']: s for s in ai_json.get('selected', [])}

                log(f"  ✅ AI精选 {len(selected_codes)} 只", module=MODULE)
                final = [c for c in candidates if c['ts_code'] in selected_codes]
                for f in final:
                    info = ai_reasons.get(f['ts_code'], {})
                    f['ai_reason']     = info.get('reason', '')
                    f['ai_confidence'] = info.get('confidence', 'medium')
                    f['hold_days']     = info.get('hold_days', '5-10天')
                return final if final else candidates[:5]
            except Exception as e:
                log(f"  ⚠️ AI JSON解析失败: {e}", module=MODULE)

        return candidates[:5]

    # ── 注入 Sentinel watch_list ─────────────────────────
    def inject_sentinel(self, candidates: list):
        if self.dry_run:
            return
        pos_file = os.path.join(TRACK_PATH, 'positions.json')
        try:
            data = safe_json_load(pos_file, {'positions': [], 'watch_list': []})
            watch = data.get('watch_list', [])
            existing = {w.get('ts_code', '') for w in watch}
            added = 0
            # ⭐ 质量门槛过滤：trend_score < 60 不写入
            qualified = [
                c for c in candidates
                if c.get('trend_score', 0) >= (50 if self._get_regime() in ('OSCILLATION','BEAR_WEAK') else 60)
            ]
            skipped = len(candidates) - len(qualified)
            if skipped:
                log(f"  ⚠️  质量过滤: 跳过{skipped}只(trend_score<60)", module=MODULE)
            for c in qualified:
                entry = {
                    'ts_code':          c['ts_code'],
                    'name':             c['name'],
                    'source':           'trend_rider',
                    'scan_date':        self.today_str,
                    'watch_price':      c['entry_zone'][1],
                    'entry_zone_low':   c['entry_zone'][0],
                    'entry_zone_high':  c['entry_zone'][1],
                    'stop_loss':        c['stop_loss'],
                    'target':           c['target_1'],
                    'target_2':         c['target_2'],
                    'target_3':         c['target_3'],
                    'trailing_pct':     c['trailing_pct'],
                    'ma20':             c['ma20'],
                    'trend_score':      c['trend_score'],
                }
                if c['ts_code'] in existing:
                    for w in watch:
                        if w.get('ts_code') == c['ts_code']:
                            w.update(entry)
                else:
                    watch.append(entry)
                    added += 1
            data['watch_list'] = watch
            safe_json_save(pos_file, data)
            log(f"  ✅ Sentinel注入: 新增{added}只, 更新{len(candidates)-added}只", module=MODULE)
        except Exception as e:
            log(f"  ❌ Sentinel注入失败: {e}", module=MODULE)

    # ── 主流程 ────────────────────────────────────────────
    def scan(self):
        log("=" * 60, module=MODULE)
        log(f"🏄 [Trend Rider V10] 均线趋势骑行扫描 | {self.today_str}", module=MODULE)
        log(f"⏰ {self.now_bj.strftime('%H:%M:%S')} | DataHub={'✅' if HUB_OK else '⚠️降级'}", module=MODULE)
        if self.dry_run:
            log("🔧 [DRY-RUN模式] 不推送微信、不写入Sentinel", module=MODULE)
        log("=" * 60, module=MODULE)

        # 1. 股票池
        log("\n📋 [股票池] 获取...", module=MODULE)
        pool_df = self.dal.get_stock_pool()
        if pool_df.empty:
            log("❌ 无法获取股票池，退出", module=MODULE)
            return

        ts_codes   = pool_df['ts_code'].tolist()
        name_map   = dict(zip(pool_df['ts_code'], pool_df.get('name', pool_df['ts_code'])))
        indus_map  = dict(zip(pool_df['ts_code'], pool_df.get('industry', '')))

        # 2. 历史K线（V10: 从DataHub缓存读取，0次Tushare调用）
        log(f"\n📊 [历史K线] 读取 {len(ts_codes)} 只 近80天...", module=MODULE)
        hist_data = self.dal.get_history_batch(ts_codes, days=80)
        if not hist_data:
            log("❌ 未获取到K线数据，退出", module=MODULE)
            return
        log(f"  有效K线: {len(hist_data)} 只", module=MODULE)

        # 3. 七层漏斗
        log("\n🔍 [七层漏斗过滤]", module=MODULE)

        l1_codes = self.filter_L1(hist_data, pool_df)
        l2_codes = self.filter_L2(l1_codes, hist_data)
        l3_codes, slope_info = self.filter_L3(l2_codes, hist_data)
        l4_codes, pullback_info = self.filter_L4(l3_codes, hist_data, slope_info)
        l5_codes, vol_info = self.filter_L5(l4_codes, hist_data)

        if not l5_codes:
            msg = f"全市场{len(hist_data)}只扫描完毕，无标的通过趋势过滤。"
            log(f"⭕ {msg}", module=MODULE)
            if not self.dry_run:
                # push_wechat("🏄 Trend Rider: 今日无票", msg, module=MODULE)
                pass
            self._save_result([])
            return

        # L6: 趋势评分
        log(f"\n📐 [L6 趋势评分] {len(l5_codes)} 只...", module=MODULE)
        scored = []
        for code in l5_codes:
            trend_score, riding_days = self.score_trend(
                code, hist_data, slope_info, pullback_info, vol_info)
            if trend_score < (30 if self._get_regime() in ('OSCILLATION','BEAR_WEAK') else 40):
                continue
            plan = self.calc_trade_plan(code, hist_data, slope_info)
            si, pi, vi = slope_info.get(code, {}), pullback_info.get(code, {}), vol_info.get(code, {})
            scored.append({
                'ts_code':     code,
                'name':        name_map.get(code, code[:6]),
                'industry':    indus_map.get(code, ''),
                'trend_score': trend_score,
                'riding_days': riding_days,
                'slope_10d':   si.get('slope_10d', 0),
                'slope_std':   si.get('slope_std', 0),
                'dist_pct':    pi.get('dist_pct', 0),
                'vol_ratio':   vi.get('vol_ratio', 0),
                **plan
            })

        scored.sort(key=lambda x: x['trend_score'], reverse=True)
        top_candidates = scored[:15]
        log(f"  L6 评分≥40: {len(scored)} 只，取前{len(top_candidates)}只进入AI精选", module=MODULE)

        for c in top_candidates[:8]:
            log(f"    [{c['ts_code']} {c['name']}] "
                f"评分:{c['trend_score']} | 骑行:{c['riding_days']}天 | "
                f"斜率:{c['slope_10d']}% | 回踩:{c['dist_pct']}% | "
                f"入场:{c['entry_zone'][0]}-{c['entry_zone'][1]}", module=MODULE)

        # L7: AI精选
        final = self.ai_select(top_candidates)

        # 输出
        log("\n" + "=" * 60, module=MODULE)
        log(f"🏆 [最终结果] 趋势骑行候选 {len(final)} 只", module=MODULE)
        log("=" * 60, module=MODULE)
        for c in final:
            log(f"  🏄 [{c['ts_code']} {c['name']}] "
                f"评分:{c['trend_score']} | 骑行:{c['riding_days']}天 | MA20斜率:{c['slope_10d']}%",
                module=MODULE)
            log(f"     📍 入场:{c['entry_zone'][0]}-{c['entry_zone'][1]} | "
                f"🛑 止损:{c['stop_loss']} | 🎯 目标1:{c['target_1']} 目标2:{c['target_2']}",
                module=MODULE)
            if c.get('ai_reason'):
                log(f"     💡 {c['ai_reason']}", module=MODULE)

        # 保存 + Sentinel + 推送
        self._save_result(final)
        self.inject_sentinel(final)
        if not self.dry_run and final:
            self._push_result(final)
            # 注入 watchlist 供 stock_pipeline 消费
            try:
                from jaeger_core import inject_watchlist
                inject_watchlist(final[:3], source='trend_rider', max_inject=3)
            except Exception as e:
                log(f"⚠️ Watchlist注入失败: {e}", module=MODULE)

        log("\n" + "=" * 60, module=MODULE)
        log(f"✅ [Trend Rider V10] 扫描完毕 | {self.now_bj.strftime('%H:%M:%S')}", module=MODULE)
        log("=" * 60, module=MODULE)

    def _save_result(self, candidates: list):
        result = {
            'scan_date':   self.today_str,
            'scan_time':   self.now_bj.strftime('%H:%M:%S'),
            'version':     'V10',
            'data_source': 'DataHub' if HUB_OK else 'Tushare降级',
            'count':       len(candidates),
            'candidates':  candidates
        }
        path = os.path.join(TRACK_PATH, f'trend_rider_{self.today_str}.json')
        safe_json_save(path, result)
        log(f"💾 结果保存: {path}", module=MODULE)

    def _push_result(self, candidates: list):
        lines = []
        for c in candidates:
            entry_mid = (c['entry_zone'][0] + c['entry_zone'][1]) / 2
            gain_1 = round((c['target_1'] / entry_mid - 1) * 100, 1)
            gain_2 = round((c['target_2'] / entry_mid - 1) * 100, 1)
            sl_pct = round((entry_mid - c['stop_loss']) / entry_mid * 100, 1)
            lines.append(
                f"### 🏄 {c['name']} ({c['ts_code']})\n"
                f"- **趋势评分**: {c['trend_score']} | 骑行{c['riding_days']}天\n"
                f"- **MA20斜率**: {c['slope_10d']}% | 现价: {c['last_close']}\n"
                f"- 📍 **入场区间**: {c['entry_zone'][0]} - {c['entry_zone'][1]}\n"
                f"- 🛑 **止损**: {c['stop_loss']}(-{sl_pct}%)\n"
                f"- 🎯 **目标1**: {c['target_1']}(+{gain_1}%) | **目标2**: {c['target_2']}(+{gain_2}%)\n"
                f"- 💡 {c.get('ai_reason', '均线趋势骑行标的')}\n"
            )
        nl = chr(10)
        push_wechat(
            f"🏄 趋势骑行 [{len(candidates)}只] | {self.now_bj.strftime('%H:%M')}",
            f"## 🏄 均线趋势骑行 | {self.today_str}\n\n"
            f"扫描全市场，精选{len(candidates)}只沿MA20稳步上涨的趋势股\n\n---\n\n"
            f"{(nl + nl).join(lines)}\n\n---\n"
            f"⚡ 以上标的已自动加入 Sentinel 监控\n"
            f"📊 数据源: {'DataHub缓存' if HUB_OK else 'Tushare降级'}",
            module=MODULE
        )


# ============================================================
# 入口
# ============================================================

# ============================================================
# MERGED: jaeger_ma_convergence.py → jaeger_trend_rider.py (2026-03-17)
# MAC 均线收口策略：相同数据源，作为 TrendRider 的第二扫描模式
# ============================================================

# ── MAC 策略参数读取（来自 tuned_params.json）──────────────
try:
    _tuned = safe_json_load(
        os.path.join(TRACK_PATH, 'tuned_params.json'), {}
    ).get('ma_convergence', {})
except Exception:
    _tuned = {}

MIN_AVG_AMOUNT      = _tuned.get('MIN_AVG_AMOUNT',       3000)  # 万
MIN_CIRC_MV         = 30    # 亿
MAX_CIRC_MV         = 500   # 亿


def _calc_ma(series: pd.Series, n: int) -> pd.Series:
    return series.rolling(window=n, min_periods=max(1, n // 2)).mean()


# ============================================================
# 核心分析函数（纯计算，无I/O，无网络）
# ============================================================

def analyze_one(ts_code: str, daily_df: pd.DataFrame) -> dict:
    """
    对单只股票分析均线收口突破信号。

    入参：已排好序的近N天日K DataFrame
    出参：信号字典（通过）或 None（未通过）
    """
    if daily_df is None or daily_df.empty or len(daily_df) < 25:
        return None

    df = daily_df.copy()
    for col in ['open', 'high', 'low', 'close', 'vol', 'amount']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    df = df.sort_values('trade_date').reset_index(drop=True)

    close = float(df['close'].iloc[-1])
    vol   = float(df['vol'].iloc[-1])
    if close <= 0 or vol <= 0:
        return None

    # MA序列
    ma5  = _calc_ma(df['close'], 5)
    ma10 = _calc_ma(df['close'], 10)
    ma20 = _calc_ma(df['close'], 20)

    v5, v10, v20 = float(ma5.iloc[-1]), float(ma10.iloc[-1]), float(ma20.iloc[-1])
    if any(pd.isna([v5, v10, v20])) or min(v5, v10, v20) <= 0:
        return None

    # ── 条件1：均线收口 MCI ─────────────────────────────────
    ma_max = max(v5, v10, v20)
    ma_min = min(v5, v10, v20)
    mci    = ma_max / ma_min - 1
    if mci >= MCI_THRESHOLD:
        return None

    # ── 条件2：量能萎缩 ─────────────────────────────────────
    vol_3   = float(df['vol'].tail(3).mean())
    vol_ref = float(df['vol'].iloc[-16:-1].mean()) if len(df) >= 16 else vol_3
    vol_ratio_shrink = vol_3 / vol_ref if vol_ref > 0 else 1.0
    if not (vol_ratio_shrink < VOL_SHRINK_RATIO):
        return None

    # ── 条件3：突破确认 ─────────────────────────────────────
    breakout_price = v20 * (1 + BREAKOUT_MA_PCT)
    vol_benchmark  = float(df['vol'].iloc[-21:-1].mean()) if len(df) >= 21 else vol
    breakout_vol   = vol_benchmark * BREAKOUT_VOL_RATIO

    if not (close > breakout_price and vol > breakout_vol):
        return None

    # ── 评分 ─────────────────────────────────────────────────
    vol_ratio = vol / vol_benchmark if vol_benchmark > 0 else 1.0
    break_pct = (close - v20) / v20 * 100

    score = 60.0
    if mci < MCI_STRONG:
        score += 10
    else:
        score += max(0, (MCI_THRESHOLD - mci) / MCI_THRESHOLD * 10)
    if break_pct > 2.0 and vol_ratio > 2.0:
        score += 8
    elif break_pct > 1.5:
        score += 5
    if vol_ratio_shrink < 0.5:
        score += 5

    # V10新增：MA多头排列加分
    if v5 > v10 > v20:
        score += 5

    composite_score = round(min(100.0, score), 1)

    # 止损/目标
    stop_loss = round(v20 * 0.97, 2)
    high_60d  = float(df['high'].tail(60).max()) if 'high' in df.columns else close * 1.15
    target    = round(min(high_60d, close * 1.12), 2)
    avg_amount = float(df['amount'].tail(20).mean() / 10000) if 'amount' in df.columns else 0.0

    return {
        'ts_code':             ts_code,
        'today_close':         round(close, 2),
        'mci':                 round(mci, 4),
        'mci_pct':             round(mci * 100, 2),
        'strong_convergence':  mci < MCI_STRONG,
        'ma5':                 round(v5,  2),
        'ma10':                round(v10, 2),
        'ma20':                round(v20, 2),
        'vol_shrink_ratio':    round(vol_ratio_shrink, 3),
        'vol_ratio':           round(vol_ratio, 2),
        'break_pct':           round(break_pct, 2),
        'composite_score':     composite_score,
        'entry_price':         round(close * 1.002, 2),
        'stop_loss':           stop_loss,
        'target_price':        target,
        'avg_amount_wan':      round(avg_amount, 0),
        # Confluence标准字段
        'score':               composite_score,
        'entry_zone':          [round(close * 0.99, 2), round(close * 1.01, 2)],
    }


# ============================================================
# 数据访问层
# ============================================================

class DataAccessLayer:
    def __init__(self, today_str: str):
        self.today_str = today_str

    def get_stock_pool(self) -> pd.DataFrame:
        """
        获取基础股票池并做向量化基础过滤（V10修复：无逐行is_st调用）

        原版卡死原因：is_st(ts_code) 内部每次读取 basic_cache 文件
                    apply() 触发4500次文件I/O → 系统卡死
        V10修复：一次性加载 → vectorized字符串过滤 → O(n)向量操作
        """
        if HUB_OK:
            try:
                df = _hub.get_daily_basic()
                if df is not None and not df.empty:
                    # [修复] 合并basic_cache的name/industry字段（get_daily_basic不含这些列）
                    try:
                        basic = _hub.get_basic_cache()
                        if not basic.empty:
                            cols = [c for c in ["name","industry"] if c in basic.columns]
                            if cols:
                                df = df.merge(basic[["ts_code"]+cols], on="ts_code", how="left")
                    except Exception:
                        pass
                    return self._filter_pool(df)
            except Exception as e:
                log(f"  ⚠️ DataHub股票池: {e}", module=MODULE)

        # 降级：Tushare单次调用
        try:
            from jaeger_core import safe_tushare_call
            df = safe_tushare_call('stock_basic', '股票池', module=MODULE,
                                   exchange='', list_status='L',
                                   fields='ts_code,name,industry,circ_mv')
            if df is not None and not df.empty:
                return self._filter_pool(df)
        except Exception as e:
            log(f"  ❌ 股票池失败: {e}", module=MODULE)

        return pd.DataFrame()

    def _filter_pool(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        向量化过滤（V10核心修复，替代逐行is_st/is_kcb）
        一次性计算：ST集合 + 科创板集合 + 市值区间
        """
        # [修复] vectorized ST/退市过滤（非逐行apply）
        name_col = df.get('name', pd.Series(dtype=str))
        is_st_mask = name_col.str.contains('ST|退', na=False) if 'name' in df.columns \
                     else pd.Series(False, index=df.index)

        # 科创板/北交所
        is_kcb_mask = (
            df['ts_code'].str.startswith('688') |
            df['ts_code'].str.endswith('.BJ')
        )

        df = df[~is_st_mask & ~is_kcb_mask].copy()

        # 市值过滤（circ_mv单位：万元）
        if 'circ_mv' in df.columns:
            df['circ_mv_yi'] = pd.to_numeric(df['circ_mv'], errors='coerce') / 10000
            df = df[
                (df['circ_mv_yi'] >= MIN_CIRC_MV) &
                (df['circ_mv_yi'] <= MAX_CIRC_MV)
            ]

        log(f"  ✅ 股票池过滤: {len(df)} 只", module=MODULE)
        return df

    def get_history_batch(self, ts_codes: list, days: int = 65) -> dict:
        """
        批量获取历史K线 → {ts_code: DataFrame}
        V10: DataHub parquet groupby，秒级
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

        return self._fetch_tushare(ts_codes, days)

    def _fetch_tushare(self, ts_codes: list, days: int) -> dict:
        """Tushare降级批量拉取（100只/批，1.5s间隔）"""
        from jaeger_core import safe_tushare_call
        result = {}
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        now_bj = datetime.datetime.now(tz_bj)
        start = (now_bj - datetime.timedelta(days=days + 30)).strftime('%Y%m%d')
        end   = self.today_str

        BATCH = 100
        n_batches = (len(ts_codes) + BATCH - 1) // BATCH
        log(f"  📡 [Tushare降级] {n_batches}批次...", module=MODULE)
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
                        if len(group) >= 25:
                            result[code] = group
            except Exception as e:
                log(f"  ⚠️ 批次{batch_num}: {e}", module=MODULE)
            time.sleep(1.5)
        log(f"  ✅ 降级获取: {len(result)} 只", module=MODULE)
        return result


# ============================================================
# 主扫描
# ============================================================

def scan() -> list:
    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    now_bj = datetime.datetime.now(tz_bj)
    today_str = now_bj.strftime('%Y%m%d')

    log("=" * 55, module=MODULE)
    log("📐 MA Convergence V10 均线收口突破扫描", module=MODULE)
    log(f"⏰ {now_bj.strftime('%Y-%m-%d %H:%M:%S')} | DataHub={'✅' if HUB_OK else '⚠️降级'}", module=MODULE)
    log("=" * 55, module=MODULE)

    # Regime过滤
    # V12.7: 读 regime_today.json（含 adaptive_params）
    regime_data = safe_json_load(os.path.join(os.path.dirname(TRACK_PATH), 'regime_today.json'), {})
    if not regime_data:
        regime_data = safe_json_load(os.path.join(TRACK_PATH, 'regime.json'), {})
    regime = regime_data.get('regime', 'OSCILLATION')
    _s1_ap = regime_data.get('adaptive_params', {})
    _s1_min_score = _s1_ap.get('trend_rider_min_score', 35)
    log(f"  📊 adaptive_params: min_score={_s1_min_score}", module=MODULE)
    if regime == 'BEAR_STRONG':
        log(f"🚫 体制 {regime}，策略停止", module=MODULE)
        _save_result([], today_str)
        return []
    log(f"  📊 体制: {regime}", module=MODULE)

    dal = DataAccessLayer(today_str)

    # V12.7: 读取避雷板块（sector_filter）
    _sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
    _avoid_sectors = set(_sf.get('avoid_sectors', []))
    if _avoid_sectors:
        log(f"  🛡️ 避雷板块: {len(_avoid_sectors)}个", module=MODULE)

    # 1. 股票池（向量化过滤，无逐行is_st）
    log("\n📋 [股票池] 获取...", module=MODULE)
    pool_df = dal.get_stock_pool()
    if pool_df.empty:
        log("❌ 股票池不可用", module=MODULE)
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
    ind_map   = dict(zip(pool_df['ts_code'], pool_df.get('industry', pd.Series('', index=pool_df.index))))

    # 2. 历史K线（V10: DataHub parquet，秒级读取）
    log(f"\n📊 [历史K线] 读取 {len(ts_codes)} 只 近65天...", module=MODULE)
    hist_data = dal.get_history_batch(ts_codes, days=65)
    if not hist_data:
        log("❌ 未获取到K线数据", module=MODULE)
        return []

    # 3. 成交额预过滤 + 均线分析（全向量化，无I/O）
    log(f"\n🔍 [信号扫描] 对 {len(hist_data)} 只进行MAC分析...", module=MODULE)
    t0 = time.time()
    l2_pass = []

    for ts_code, df in hist_data.items():
        try:
            # 成交额快速预过滤（减少进入analyze_one的数量）
            if 'amount' in df.columns:
                avg_amt = float(df['amount'].tail(20).mean() / 10000)
                if avg_amt < MIN_AVG_AMOUNT:
                    continue

            result = analyze_one(ts_code, df)
            if result is None:
                continue

            result['name']     = str(name_map.get(ts_code, ts_code[:6]))
            result['industry'] = str(ind_map.get(ts_code, ''))
            l2_pass.append(result)

        except Exception as e:
            pass  # 单只异常不影响整体

    elapsed = time.time() - t0
    log(f"  均线收口突破通过: {len(l2_pass)} 只 | 耗时{elapsed:.1f}s", module=MODULE)

    l2_pass.sort(key=lambda x: -x['composite_score'])
    final = l2_pass[:20]

    _save_result(final, today_str)
    if final:
        _push_result(final, regime)

    log(f"\n✅ [MAC V10] 扫描完毕 ({len(final)}只信号)", module=MODULE)
    return final


def _save_result(picks: list, today_str: str = None):
    if not today_str:
        today_str = get_today_str()
    data = {
        'scan_date': today_str,
        'scan_time': datetime.datetime.now().strftime('%H:%M:%S'),
        'strategy':  'ma_convergence',
        'version':   'V10',
        'count':     len(picks),
        'picks':     picks,
    }
    fp = os.path.join(TRACK_PATH, f'ma_convergence_{today_str}.json')
    safe_json_save(fp, data)
    safe_json_save(os.path.join(TRACK_PATH, 'ma_convergence_latest.json'), data)
    log(f"💾 保存: {fp}（{len(picks)}只）", module=MODULE)


def _push_result(picks: list, regime: str):
    if not picks:
        return
    lines = []
    for p in picks[:5]:
        strong = "⚡强收口 " if p.get('strong_convergence') else ""
        lines.append(
            f"**{p['name']}** ({p['ts_code']}) {strong}\n"
            f"MCI={p['mci_pct']:.2f}% | 量比={p['vol_ratio']:.1f}x | "
            f"突破={p['break_pct']:+.1f}%\n"
            f"入场:{p['entry_price']} | 止损:{p['stop_loss']} | 目标:{p['target_price']}\n"
            f"综合分:{p['composite_score']}"
        )
    push_wechat(
        f"📐 MAC [{len(picks)}只突破] | {datetime.datetime.now().strftime('%H:%M')}",
        f"## 体制: {regime}\n\n" + "\n\n---\n".join(lines),
        module=MODULE
    )

if __name__ == '__main__':
    dry_run = '--dry-run' in sys.argv or '--dry' in sys.argv
    try:
        rider = TrendRiderV10(dry_run=dry_run)
        rider.scan()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Trend Rider V10 异常退出", e, MODULE)
        import traceback
        traceback.print_exc()
