#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🌡️ Jaeger Regime Detector V2 — 多维市场体制探测器（加固版）
============================================================
加固改动：
  1. 配置统一走 jaeger_core，消除硬编码路径
  2. 所有 Tushare 调用用 safe_tushare_call 封装（重试/降级）
  3. basic_cache 读取用 DataLayer 双保险
  4. REGIME_FILE 原子写入（safe_json_save）
  5. get_regime() 缓存有效期：今日文件存在即用，不重新探测
  6. get_adaptive_param() 增加 None 安全判断
============================================================
"""

import os
import json
import time
import datetime
import re
import numpy as np

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str,
        safe_tushare_call, relay_get_snapshots
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH',
                  '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None): return d
    def safe_tushare_call(fn, desc='', max_retries=3, module='', **kw):
        import tushare as ts, pandas as pd
        from jaeger_core import get_config
        _token = get_config('tushare_token', '')
        _url   = 'http://api.tushare.pro'
        _pro = ts.pro_api(_token)
        # [V14.1-fix] 官方token直连不需要覆盖URL
        for i in range(max_retries):
            try:
                df = getattr(_pro, fn)(**kw)
                return df if df is not None and not df.empty else pd.DataFrame()
            except Exception as e:
                if i == max_retries - 1: log(f"⚠️ {desc}: {e}")
                time.sleep(2)
        return pd.DataFrame()
    def relay_get_snapshots(codes, **kw): return []

try:
    import pandas as pd
    import tushare as ts
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False
    pd = None

REGIME_FILE = os.path.join(BASE_PATH, 'regime_today.json')
MODULE = 'Regime'

# ── 体制分类 ──────────────────────────────────────────────
REGIME_THRESHOLDS = {
    'BULL_STRONG': 80,
    'BULL_WEAK':   60,
    'OSCILLATION': 40,
    'BEAR_WEAK':   25,
    'BEAR_STRONG': 10,
    'PANIC':        0,
}

ADAPTIVE_PARAMS = {
    'BULL_STRONG': {
        'hunter_max_picks': 3, 'hunter_min_amount': 3000, 'hunter_fund_net_pct': 1.0,
        'confirm_skip_above_pct': 0.025, 'trend_rider_min_score': 35,
        'dragon_return_min_score': 30, 'max_total_position': 80,
        'single_position_max': 30, 'stop_loss_atr_mult': 2.0, 'env_desc_prefix': '🟢强势',
    },
    'BULL_WEAK': {
        'hunter_max_picks': 2, 'hunter_min_amount': 4000, 'hunter_fund_net_pct': 1.5,
        'confirm_skip_above_pct': 0.02, 'trend_rider_min_score': 40,
        'dragon_return_min_score': 35, 'max_total_position': 60,
        'single_position_max': 25, 'stop_loss_atr_mult': 1.8, 'env_desc_prefix': '🟡偏多',
    },
    'OSCILLATION': {
        'hunter_max_picks': 2, 'hunter_min_amount': 5000, 'hunter_fund_net_pct': 2.0,
        'confirm_skip_above_pct': 0.015, 'trend_rider_min_score': 35,
        'dragon_return_min_score': 30, 'max_total_position': 40,
        'single_position_max': 20, 'stop_loss_atr_mult': 1.5, 'env_desc_prefix': '⚪震荡',
    },
    'BEAR_WEAK': {
        'hunter_max_picks': 1, 'hunter_min_amount': 6000, 'hunter_fund_net_pct': 3.0,
        'confirm_skip_above_pct': 0.01, 'trend_rider_min_score': 55,
        'dragon_return_min_score': 50, 'max_total_position': 25,
        'single_position_max': 15, 'stop_loss_atr_mult': 1.3, 'env_desc_prefix': '🟠偏空',
    },
    'BEAR_STRONG': {
        'hunter_max_picks': 0, 'hunter_min_amount': 99999, 'hunter_fund_net_pct': 5.0,
        'confirm_skip_above_pct': 0.005, 'trend_rider_min_score': 70,
        'dragon_return_min_score': 65, 'max_total_position': 10,
        'single_position_max': 10, 'stop_loss_atr_mult': 1.0, 'env_desc_prefix': '🔴强空',
    },
    'PANIC': {
        'hunter_max_picks': 0, 'hunter_min_amount': 99999, 'hunter_fund_net_pct': 99.0,
        'confirm_skip_above_pct': 0.0, 'trend_rider_min_score': 99,
        'dragon_return_min_score': 99, 'max_total_position': 15,
        'single_position_max': 10, 'stop_loss_atr_mult': 1.0, 'env_desc_prefix': '🚨恐慌',
    },
}

_DEFAULT_REGIME = {
    'regime_score': 45,
    'regime_type': 'OSCILLATION',
    'regime': 'OSCILLATION',
    'score': 45,
    'adaptive_params': ADAPTIVE_PARAMS['OSCILLATION'],
    'detect_date': '',
    'detect_time': '',
    'dimensions': {},
    'dimension_details': {},
}


class RegimeDetector:
    """多维市场体制探测器（加固版）"""

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj    = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.start_90  = (self.now_bj - datetime.timedelta(days=90)).strftime('%Y%m%d')
        self.start_35  = (self.now_bj - datetime.timedelta(days=35)).strftime('%Y%m%d')
        self.dimension_scores  = {}
        self.dimension_details = {}

    def _fetch_index(self, ts_code: str, desc: str, days: int = 90,
                     fields: str = 'trade_date,close,high,low') -> 'pd.DataFrame':
        start = (self.now_bj - datetime.timedelta(days=days + 5)).strftime('%Y%m%d')
        return safe_tushare_call(
            'index_daily', desc, max_retries=3, module=MODULE,
            ts_code=ts_code, start_date=start, end_date=self.today_str, fields=fields
        )

    def _fetch_market_daily(self, trade_date: str) -> 'pd.DataFrame':
        return safe_tushare_call(
            'daily', f'全市场{trade_date}', max_retries=2, module=MODULE,
            trade_date=trade_date, fields='ts_code,pct_chg'
        )

    # ── D1: 多指数趋势 (最高20分) ─────────────────────────

    def dim1_index_trend(self):
        score  = 0
        detail = []
        indices = [('000001.SH', '上证', 0.45), ('399001.SZ', '深成', 0.30), ('399006.SZ', '创业板', 0.25)]
        for ts_code, name, weight in indices:
            df = self._fetch_index(ts_code, f'{name}日线', days=90)
            if df is None or df.empty or len(df) < 60:
                score += 45 * weight  # 无数据给中性分
                continue
            df = df.sort_values('trade_date')
            close = df['close'].values
            ma5, ma20, ma60 = close[-5:].mean(), close[-20:].mean(), close[-60:].mean()
            last = close[-1]
            if   ma5 > ma20 > ma60 and last > ma5: s = 100
            elif ma5 > ma20 > ma60:                 s = 85
            elif ma5 > ma20 and last > ma20:        s = 65
            elif last > ma60:                       s = 45
            elif last > ma60 * 0.97:                s = 30
            elif ma5 < ma20 < ma60:                 s = 10
            else:                                   s = 25
            slope_base = close[-30:-10].mean() if len(close) >= 30 else ma20
            slope = (ma20 - slope_base) / slope_base * 100 if slope_base > 0 else 0
            s = min(100, s + 10) if slope > 1.0 else max(0, s - 10) if slope < -1.0 else s
            score += s * weight
            detail.append(f"{name}:{s}(斜率{slope:+.1f}%)")
            time.sleep(0.2)
        final = min(20, max(0, round(score * 0.20)))
        self.dimension_scores['index_trend']  = final
        self.dimension_details['index_trend'] = ' | '.join(detail)
        log(f"  D1 指数趋势: {final}/20", module=MODULE)

    # ── D2: 市场宽度趋势 (最高20分) ───────────────────────

    def dim2_breadth_trend(self):
        score, detail = 10, "数据缺失"
        try:
            ratios = []
            for days_back in range(1, 6):
                check_date = (self.now_bj - datetime.timedelta(days=days_back)).strftime('%Y%m%d')
                df = self._fetch_market_daily(check_date)
                if df is None or df.empty or len(df) < 100:
                    time.sleep(0.2); continue
                up    = (df['pct_chg'] > 0).sum()
                total = (df['pct_chg'] != 0).sum()
                if total > 100:
                    ratios.append(up / total)
                time.sleep(0.3)
            if ratios:
                avg   = float(np.mean(ratios))
                trend = ratios[0] - ratios[-1] if len(ratios) >= 2 else 0
                score = (18 if avg >= 0.60 else 15 if avg >= 0.55 else 12 if avg >= 0.50 else
                         8  if avg >= 0.45 else 5  if avg >= 0.40 else 2)
                score = min(20, score + 3) if trend > 0.05 else max(0, score - 3) if trend < -0.05 else score
                detail = f"均比{avg:.0%} 趋势{'↑' if trend > 0 else '↓'}"
        except Exception as e:
            log(f"  ⚠️ 宽度趋势: {e}", module=MODULE)
        self.dimension_scores['breadth_trend']  = min(20, max(0, score))
        self.dimension_details['breadth_trend'] = detail
        log(f"  D2 宽度趋势: {self.dimension_scores['breadth_trend']}/20 ({detail})", module=MODULE)

    # ── D3: 量能趋势 (最高15分) ───────────────────────────

    def dim3_volume_trend(self):
        score, detail = 7, "数据缺失"
        try:
            df = self._fetch_index('000001.SH', '上证量能', days=35, fields='trade_date,amount')
            if df is not None and not df.empty and len(df) >= 20:
                df = df.sort_values('trade_date')
                amounts = df['amount'].values
                v5, v20 = amounts[-5:].mean(), amounts[-20:].mean()
                if v20 > 0:
                    ratio = v5 / v20
                    score = (15 if ratio >= 1.5 else 12 if ratio >= 1.2 else
                             8  if ratio >= 0.9 else 5  if ratio >= 0.7 else 2)
                    v2 = amounts[-2:].mean()
                    mom = v2 / v5 if v5 > 0 else 1.0
                    score = min(15, score + 2) if mom > 1.15 else max(0, score - 2) if mom < 0.85 else score
                    detail = f"量比{ratio:.2f}x"
        except Exception as e:
            log(f"  ⚠️ 量能趋势: {e}", module=MODULE)
        self.dimension_scores['volume_trend']  = min(15, max(0, score))
        self.dimension_details['volume_trend'] = detail
        log(f"  D3 量能趋势: {self.dimension_scores['volume_trend']}/15 ({detail})", module=MODULE)

    # ── D4: 波动率 (最高15分) ─────────────────────────────

    def dim4_volatility(self):
        score, detail = 7, "数据缺失"
        try:
            df = self._fetch_index('000001.SH', '上证波动', days=40, fields='trade_date,high,low,close')
            if df is not None and not df.empty and len(df) >= 20:
                df   = df.sort_values('trade_date')
                high, low, close = df['high'].values, df['low'].values, df['close'].values
                tr_list = [max(high[i]-low[i], abs(high[i]-close[i-1]), abs(low[i]-close[i-1]))
                           for i in range(1, len(close))]
                if len(tr_list) >= 20:
                    atr5, atr20 = np.mean(tr_list[-5:]), np.mean(tr_list[-20:])
                    norm  = atr5 / close[-1] * 100 if close[-1] > 0 else 2.0
                    ratio = atr5 / atr20 if atr20 > 0 else 1.0
                    score = (15 if norm <= 1.0 and ratio <= 1.0 else 12 if norm <= 1.5 else
                             8  if norm <= 2.0 else 5 if norm <= 3.0 else 2)
                    score = min(15, score + 2) if ratio < 0.75 else max(0, score - 2) if ratio > 1.5 else score
                    detail = f"ATR%:{norm:.1f}% 收膨比:{ratio:.2f}"
        except Exception as e:
            log(f"  ⚠️ 波动率: {e}", module=MODULE)
        self.dimension_scores['volatility']  = min(15, max(0, score))
        self.dimension_details['volatility'] = detail
        log(f"  D4 波动率: {self.dimension_scores['volatility']}/15 ({detail})", module=MODULE)

    # ── D5: 板块轮动 (最高15分) ───────────────────────────

    def dim5_sector_rotation(self):
        score, detail = 7, "数据缺失"
        try:
            df = pd.DataFrame()
            for days_back in range(0, 4):
                check_date = (self.now_bj - datetime.timedelta(days=days_back)).strftime('%Y%m%d')
                df = self._fetch_market_daily(check_date)
                if df is not None and not df.empty and len(df) > 500:
                    break
                time.sleep(0.2)
            if df is not None and not df.empty and len(df) > 500:
                cache_file = os.path.join(BASE_PATH, 'basic_cache.csv')
                if os.path.exists(cache_file):
                    try:
                        basic = pd.read_csv(cache_file, dtype=str)
                        ind_map = dict(zip(basic.get('ts_code', []), basic.get('industry', [])))
                        df['industry'] = df['ts_code'].map(ind_map)
                        threshold = df['pct_chg'].quantile(0.80)
                        top_df = df[df['pct_chg'] >= threshold]
                        if 'industry' in top_df.columns and len(top_df) > 0:
                            cnt = top_df['industry'].dropna().value_counts()
                            top3_pct = cnt.head(3).sum() / len(top_df)
                            score = (15 if top3_pct >= 0.40 else 12 if top3_pct >= 0.30 else
                                     8  if top3_pct >= 0.20 else 5  if top3_pct >= 0.15 else 3)
                            detail = f"集中度{top3_pct:.0%} 热点:{'/'.join(list(cnt.head(2).index))}"
                    except Exception as e:
                        log(f"  ⚠️ 板块读取: {e}", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ 板块轮动: {e}", module=MODULE)
        self.dimension_scores['sector_rotation']  = min(15, max(0, score))
        self.dimension_details['sector_rotation'] = detail
        log(f"  D5 板块轮动: {self.dimension_scores['sector_rotation']}/15 ({detail})", module=MODULE)

    # ── D6: 资金流向 (最高15分) ───────────────────────────

    def dim6_fund_flow(self):
        """
        FIX-D6: 北向资金（moneyflow_hsgt）自2024年起停止公开披露，不再使用。
        替换为两个可持续获取的替代指标（满分15分）：

          融资余额趋势（8分）：
            margin financing 余额近5日变化 → 杠杆资金进出是持续可用的市场情绪指标

          指数量价综合（7分）：
            上证近5日 涨幅×成交额 正贡献天数 → 反映主动买入方向
        """
        score, detail = 7, "数据缺失"
        try:
            detail_parts = []

            # ── 子维度1：融资余额趋势（满8分）──────────────────────
            margin_score = 4  # 中性默认
            try:
                start = (self.now_bj - datetime.timedelta(days=14)).strftime('%Y%m%d')
                mg_df = safe_tushare_call(
                    'margin', '融资余额', max_retries=2, module=MODULE,
                    start_date=start, end_date=self.today_str,
                    fields='trade_date,rzye'          # rzye=融资余额（元）
                )
                time.sleep(0.3)
                if mg_df is not None and not mg_df.empty and 'rzye' in mg_df.columns:
                    mg_df = mg_df.sort_values('trade_date').tail(6)
                    vals  = pd.to_numeric(mg_df['rzye'], errors='coerce').dropna()
                    if len(vals) >= 3:
                        # 近3日 vs 前3日均值对比
                        recent_avg = vals.tail(3).mean()
                        prev_avg   = vals.head(3).mean()
                        chg_pct    = (recent_avg - prev_avg) / prev_avg * 100 if prev_avg > 0 else 0
                        # 趋势方向（近2日变化）
                        trend_up   = vals.iloc[-1] > vals.iloc[-2] if len(vals) >= 2 else False
                        if   chg_pct >= 1.5:  margin_score = 8
                        elif chg_pct >= 0.5:  margin_score = 6
                        elif chg_pct >= 0.0:  margin_score = 5
                        elif chg_pct >= -1.0: margin_score = 3
                        else:                 margin_score = 1
                        margin_score = min(8, margin_score + 1) if trend_up else margin_score
                        rzye_yi = recent_avg / 1e8  # 元→亿
                        detail_parts.append(f"融资{rzye_yi:.0f}亿({chg_pct:+.1f}%近5日)")
            except Exception as e:
                log(f"  ⚠️ 融资余额: {e}", module=MODULE)

            # ── 子维度2：指数量价综合（满7分）──────────────────────
            main_score = 0
            try:
                idx_df = self._fetch_index('000001.SH', '上证量价', days=12,
                                           fields='trade_date,pct_chg,amount')
                time.sleep(0.3)
                if idx_df is not None and not idx_df.empty:
                    idx_df = idx_df.sort_values('trade_date').tail(5).copy()
                    idx_df['est'] = idx_df['pct_chg'] * idx_df['amount'] / 100
                    pos_days = int((idx_df['est'] > 0).sum())
                    main_score = (7 if pos_days >= 4 else 5 if pos_days >= 3 else
                                  3 if pos_days >= 2 else 1)
                    detail_parts.append(f"量价{pos_days}/5日偏多")
            except Exception as e:
                log(f"  ⚠️ 量价综合: {e}", module=MODULE)

            score  = min(15, margin_score + main_score)
            detail = ' | '.join(detail_parts) if detail_parts else '数据缺失'

        except Exception as e:
            log(f"  ⚠️ 资金流向(D6): {e}", module=MODULE)

        self.dimension_scores['fund_flow']  = min(15, max(0, score))
        self.dimension_details['fund_flow'] = detail
        log(f"  D6 资金流向: {self.dimension_scores['fund_flow']}/15 ({detail})", module=MODULE)

    # ── 体制分类 ──────────────────────────────────────────

    # ── P1: 子状态识别 ────────────────────────────────────────

    def _detect_substate(self, regime: str) -> str:
        """在主状态确定后，用已有维度数据判断子状态"""
        if regime not in ('OSCILLATION', 'BEAR_WEAK'):
            return ''

        breadth = self.dimension_details.get('breadth_trend', '')
        volume  = self.dimension_details.get('volume_trend', '')
        sector  = self.dimension_details.get('sector_rotation', '')

        # 解析宽度趋势方向和比率
        breadth_up = '↑' in breadth
        breadth_ratio = 0.5
        m = re.search(r'均比(\d+)%', breadth)
        if m:
            breadth_ratio = int(m.group(1)) / 100

        # 解析量比
        vol_ratio = 1.0
        m = re.search(r'量比([\d.]+)x', volume)
        if m:
            vol_ratio = float(m.group(1))

        # 解析板块集中度
        sector_conc = 0.2
        m = re.search(r'集中度(\d+)%', sector)
        if m:
            sector_conc = int(m.group(1)) / 100

        if regime == 'OSCILLATION':
            if breadth_ratio < 0.40 and vol_ratio < 0.85:
                return '磨底筑底'
            elif not breadth_up and vol_ratio < 0.9:
                return '退潮反抽'
            elif breadth_up and vol_ratio > 1.2 and sector_conc > 0.30:
                return '震荡蓄力'
            elif sector_conc < 0.20:
                return '分化轮动'
            return '一般震荡'

        elif regime == 'BEAR_WEAK':
            if vol_ratio > 1.3 and breadth_ratio < 0.35:
                return '恐慌出清'
            return '抵抗下跌'

        return ''

    def classify_regime(self, total: int) -> str:

        for regime, threshold in sorted(REGIME_THRESHOLDS.items(), key=lambda x: -x[1]):
            if total >= threshold:
                return regime
        return 'PANIC'

    # ── 主探测流程 ────────────────────────────────────────

    def detect(self) -> dict:
        log("=" * 60, module=MODULE)
        log(f"🌡️ [Regime V2] 多维市场体制探测 | {self.today_str}", module=MODULE)
        log("=" * 60, module=MODULE)

        self.dim1_index_trend()
        self.dim2_breadth_trend()
        self.dim3_volume_trend()
        self.dim4_volatility()
        self.dim5_sector_rotation()
        self.dim6_fund_flow()

        total  = sum(self.dimension_scores.values())
        regime = self.classify_regime(total)
        params = ADAPTIVE_PARAMS.get(regime, ADAPTIVE_PARAMS['OSCILLATION'])

        result = {
            'detect_date': self.today_str,
            'detect_time': self.now_bj.strftime('%H:%M:%S'),
            'regime_score': total,
            'regime_type':  regime,
            # 向后兼容别名
            'regime':       regime,
            'score':        total,
            'dimensions':   dict(self.dimension_scores),
            'dimension_details': dict(self.dimension_details),
            'adaptive_params': params,
        }
        result['substate'] = self._detect_substate(regime)
        result['substate_desc'] = f"{regime}/{result['substate']}" if result.get('substate') else regime
        log(f"  🏷️ 子状态: {result.get('substate', '无')}", module=MODULE)
        safe_json_save(REGIME_FILE, result)

        # === V11.3 FIX: 同步将收盘 Regime 结论写入 env_today.txt，覆盖 Scanner 竞价期旧数据 ===
        try:
            _r2s = {
                'BULL_STRONG': 85, 'BULL_WEAK': 65, 'BALANCED': 55,
                'OSCILLATION': 45, 'BEAR_WEAK': 30, 'BEAR_STRONG': 15, 'PANIC': 5
            }
            _env_s = _r2s.get(regime, 50)
            _prefix_text = ADAPTIVE_PARAMS.get(regime, {}).get('env_desc_prefix', '')
            # 尝试从 dim1 明细中提取指数涨跌（dim1_index_trend 已获取各指数数据）
            _idx_str = self.dimension_details.get('index_trend', '')
            _env_desc = f"{_prefix_text}{regime}({_idx_str + ' | ' if _idx_str else ''}score:{total}/100)"
            _env_file = os.path.join(BASE_PATH, 'output', 'env_today.txt')
            os.makedirs(os.path.dirname(_env_file), exist_ok=True)
            with open(_env_file, 'w', encoding='utf-8') as _ef:
                _ef.write(f"trade_date={self.today_str}\n")
                _ef.write(f"env_score={_env_s}\n")
                _ef.write(f"env_score_int={_env_s}\n")
                _ef.write(f"env_desc={_env_desc}\n")
                _ef.write(f"zt_count=0\n")
                _ef.write(f"hot_sectors={self.dimension_details.get('sector_rotation', '{}')}\n")
            log(f"\u2705 env_today.txt \u540c\u6b65: score={_env_s} | {_env_desc}", module=MODULE)
        except Exception as _e:
            log(f"\u26a0\ufe0f env_today.txt \u540c\u6b65\u5931\u8d25: {_e}", module=MODULE)
        # === END V11.3 FIX ===

        prefix = params.get('env_desc_prefix', '')
        log(f"\n{'=' * 60}", module=MODULE)
        log(f"🏷️ 市场体制: {prefix} {regime} (总分{total}/100)", module=MODULE)
        for k, v in self.dimension_scores.items():
            log(f"   {k}: {v}", module=MODULE)
        log(f"{'=' * 60}", module=MODULE)
        return result


# ============================================================
# 对外API
# ============================================================

def get_regime() -> dict:
    """获取当日市场体制（优先缓存，过期重探测）"""
    today = get_today_str()
    cached = safe_json_load(REGIME_FILE, {})
    if cached.get('detect_date') == today:
        return cached
    try:
        return RegimeDetector().detect()
    except Exception as e:
        log_error("体制探测失败，返回默认OSCILLATION", e, MODULE)
        return {**_DEFAULT_REGIME, 'detect_date': today}


def get_adaptive_param(param_name: str, default=None):
    """快捷获取单个自适应参数"""
    try:
        regime = get_regime()
        return regime.get('adaptive_params', {}).get(param_name, default)
    except Exception:
        return default


if __name__ == '__main__':
    import traceback
    try:
        result = RegimeDetector().detect()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as e:
        log_error("体制探测异常", e, MODULE)
        traceback.print_exc()
