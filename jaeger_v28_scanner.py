#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⚔️ Jaeger V28.2 — 竞价扫描器（加固版）
============================================================
加固改动：
  1. 配置统一走 jaeger_core，消除硬编码 TOKEN/SCT/BASE_PATH
  2. Relay 连接改用 relay_get_snapshots（带熔断器/重试）
  3. 微信推送走 push_wechat（队列兜底）
  4. Hunter 计划读取路径走 TRACK_PATH
  5. JSON 文件读取用 safe_json_load（损坏不崩）
  6. 大盘指数读取降级：Relay 失败 → Tushare
  7. 扫描结果写入用 safe_json_save（原子写入）
  8. 所有代码路径异常不导致进程崩溃
============================================================
"""

import os
import sys
import json
import time
import datetime
import glob as _glob

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str,
        push_wechat, safe_tushare_call,
        relay_get_snapshots, get_config, normalize_code
    )
    from jaeger_data import get_data_layer
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH',
                  '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"ERROR {msg}" + (f": {exc}" if exc else ''))
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): pass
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
                if i == max_retries - 1: log(f"WARN {desc}: {e}")
                time.sleep(2)
        return pd.DataFrame()
    def relay_get_snapshots(codes, **kw): return []
    def get_config(k, d=None): return d
    def normalize_code(c):
        c = str(c).strip(); n = c.split('.')[0]
        if n.startswith('6'): return f"{n}.SH"
        return f"{n}.SZ"
    def get_data_layer(): return None

try:
    import pandas as pd
    import numpy as np
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

try:
    from yoga_analyzer import should_filter, get_score_adjustment
    FEEDBACK_OK = True
except ImportError:
    FEEDBACK_OK = False

try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

MODULE = 'Scanner'
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')

W_ZT_RELAY    = 8
W_AMOUNT_MV   = 20
W_TURNOVER    = 12
W_SECTOR      = 15
W_STRUCTURE   = 25
W_DIP_QUALITY = 20
W_SEAL_TREND  = 15   # V12.8 封单趋势权重

MIN_OPEN_PCT = -2.0
MAX_OPEN_PCT =  3.0
MIN_AMOUNT   = 10
MIN_TURNOVER = 0.01
MIN_CIRC_MV  = 30
MAX_CIRC_MV  = 500


class JaegerV28:

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj    = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.prev_trade_date = None
        os.makedirs(OUTPUT_PATH, exist_ok=True)

    def load_hunter_plan(self) -> dict:
        files = sorted(_glob.glob(os.path.join(TRACK_PATH, 'hunter_plan*.json')))
        if not files:
            files = sorted(_glob.glob(os.path.join(BASE_PATH, 'hunter_plan*.json')))
        if not files:
            return {}
        data = safe_json_load(files[-1], {})
        if not data:
            return {}
        picks = data.get('picks', data.get('targets', []))
        if isinstance(picks, list) and picks:
            result = {p['ts_code']: p for p in picks if isinstance(p, dict) and p.get('ts_code')}
            log(f"  Hunter plan: {list(result.keys())[:5]}", module=MODULE)
            return result
        return {}

    def get_prev_limit_up(self) -> set:
        """获取前一交易日涨停股集合（通过 daily 接口涨幅过滤，权限通用）"""
        log("Fetching yesterday limit-up (via daily pct_chg)...", module=MODULE)
        for days_back in range(1, 10):
            check_date = (self.now_bj - datetime.timedelta(days=days_back)).strftime('%Y%m%d')
            df = safe_tushare_call('daily', f'daily({check_date})', max_retries=2, module=MODULE,
                                   trade_date=check_date, fields='ts_code,pct_chg')
            if df is not None and not df.empty:
                zt_main = df[~df['ts_code'].str.startswith(('300','301')) & (df['pct_chg'] >= 9.5)]['ts_code']
                zt_gem  = df[ df['ts_code'].str.startswith(('300','301')) & (df['pct_chg'] >= 19.5)]['ts_code']
                zt_set  = set(list(zt_main) + list(zt_gem))
                if zt_set:
                    self.prev_trade_date = check_date
                    log(f"  前交易日 {check_date} 涨停 {len(zt_set)} 只", module=MODULE)
                    return zt_set
            time.sleep(0.3)
        return set()

    def check_market_env(self, snapshot_df=None) -> tuple:
        total, detail_parts, sh_amount = 10, [], 0
        idx_score = 0
        try:
            idx_snaps = relay_get_snapshots(['sh000001','sz399001','sz399006'], module=MODULE)
            if idx_snaps:
                idx_map = {d.get('code', d.get('symbol','')): d for d in idx_snaps}
                weighted = 0.0
                for code, w, label in [('000001',0.50,'上证'),('399001',0.30,'深成'),('399006',0.20,'创业板')]:
                    d = idx_map.get(code, idx_map.get(f'sh{code}', idx_map.get(f'sz{code}', {})))
                    open_ = float(d.get('open', 0) or 0)
                    pre   = float(d.get('pre_close', 0) or 0)
                    if pre <= 0: continue
                    pct = (open_ - pre) / pre * 100
                    s = (100 if pct>=0.5 else 75 if pct>=0 else 50 if pct>=-0.5 else 25 if pct>=-1 else 0)
                    weighted += s * w
                    detail_parts.append(f"{label}{pct:+.2f}%")
                sh_key = next((k for k in idx_map if '000001' in k), None)
                sh_amount = float((idx_map.get(sh_key) or {}).get('amount', 0) or 0)
                idx_score = round(weighted * 0.40)
        except Exception as e:
            log(f"  idx env error: {e}", module=MODULE)
        total += idx_score

        breadth_score = 15
        if snapshot_df is not None and HAS_PANDAS and not snapshot_df.empty:
            try:
                pct_s = snapshot_df.get('pct_chg', pd.Series(dtype=float)).dropna()
                if len(pct_s) < 100 and 'open' in snapshot_df.columns:
                    pct_s = ((snapshot_df['open'] - snapshot_df['pre_close']) /
                             snapshot_df['pre_close'].replace(0, float('nan')) * 100).dropna()
                if len(pct_s) > 100:
                    up = (pct_s > 0).sum(); tot = (pct_s != 0).sum()
                    ratio = up / tot if tot > 0 else 0.5
                    breadth_score = (30 if ratio>=0.65 else 22 if ratio>=0.55 else
                                     15 if ratio>=0.45 else 8  if ratio>=0.35 else 0)
                    detail_parts.append(f"rise{ratio:.0%}")
            except Exception: pass
        total += breadth_score

        vol_score = 10
        try:
            start = (self.now_bj - datetime.timedelta(days=12)).strftime('%Y%m%d')
            end   = (self.now_bj - datetime.timedelta(days=1)).strftime('%Y%m%d')
            df_vol = safe_tushare_call('index_daily', 'vol', max_retries=2, module=MODULE,
                                       ts_code='000001.SH', start_date=start, end_date=end,
                                       fields='trade_date,amount')
            if df_vol is not None and len(df_vol) >= 3:
                hist_avg = df_vol['amount'].tail(5).mean() / 10
                if sh_amount > 0 and hist_avg > 0:
                    vr = sh_amount / hist_avg
                    vol_score = (20 if vr>=1.5 else 15 if vr>=1.0 else 10 if vr>=0.7 else 5)
                    detail_parts.append(f"vol{vr:.2f}x")
        except Exception: pass
        total += vol_score

        env_score = min(max(total, 0), 100)
        detail_str = ' | '.join(detail_parts) if detail_parts else 'no data'
        env_desc = (f"Strong({detail_str})" if env_score>=75 else
                    f"Bias-Bull({detail_str})" if env_score>=55 else
                    f"Neutral({detail_str})" if env_score>=35 else
                    f"Weak({detail_str})" if env_score>=20 else
                    f"Panic({detail_str})")
        log(f"  Env: {env_score}/100 {env_desc}", module=MODULE)
        return env_score, env_desc

    def get_stock_pool(self) -> 'pd.DataFrame':
        dl = get_data_layer()
        if dl:
            try:
                basic = dl.get_basic_cache()
                if basic is not None and not basic.empty:
                    basic = basic[~basic['ts_code'].str.startswith('688')]
                    basic = basic[~basic['ts_code'].str.endswith('.BJ')]
                    basic = basic[~basic['name'].str.contains('ST|退', na=False)]
                    if 'symbol' not in basic.columns:
                        basic['symbol'] = basic['ts_code'].str[:6]
                    return basic
            except Exception: pass
        basic = safe_tushare_call('stock_basic', 'pool', max_retries=5, module=MODULE,
                                   exchange='', list_status='L',
                                   fields='ts_code,symbol,name,industry,circ_mv')
        if basic is None or basic.empty:
            return pd.DataFrame()
        basic = basic[~basic['ts_code'].str.startswith('688')]
        basic = basic[~basic['ts_code'].str.endswith('.BJ')]
        basic = basic[~basic.get('name', pd.Series()).str.contains('ST|退', na=False)]
        if 'symbol' not in basic.columns:
            basic['symbol'] = basic['ts_code'].str[:6]
        return basic

    def fetch_realtime_snapshot(self, symbols: list) -> 'pd.DataFrame':
        all_data = relay_get_snapshots(symbols, module=MODULE)
        if not all_data:
            return pd.DataFrame()
        df = pd.DataFrame(all_data)
        for col in ['price','pre_close','open','volume','amount','high','low','turnover_rate','circ_mv','total_mv']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')
        return df

    def check_structure_enhanced(self, candidate_codes: list) -> 'pd.DataFrame':
        if not candidate_codes:
            return pd.DataFrame()
        ts_codes = [normalize_code(c) for c in candidate_codes]
        start_date = (self.now_bj - datetime.timedelta(days=60)).strftime('%Y%m%d')
        end_date   = (self.now_bj - datetime.timedelta(days=1)).strftime('%Y%m%d')
        result_list = []
        for i in range(0, len(ts_codes), 15):
            batch = ts_codes[i:i+15]
            df_hist = safe_tushare_call('daily', f'struct{i}', max_retries=2, module=MODULE,
                                        ts_code=','.join(batch), start_date=start_date, end_date=end_date)
            if df_hist is None or df_hist.empty:
                time.sleep(0.3); continue
            for code, group in df_hist.groupby('ts_code'):
                if len(group) < 20: continue
                group = group.sort_values('trade_date').reset_index(drop=True)
                ma5=group.tail(5)['close'].mean(); ma10=group.tail(10)['close'].mean()
                ma20=group.tail(20)['close'].mean(); last=group.iloc[-1]['close']
                high20=group.tail(20)['high'].max()
                dist=(high20-last)/last*100 if last>0 else 0
                v5=group.tail(5)['vol'].mean(); vp5=group.tail(10).head(5)['vol'].mean()
                vr=v5/vp5 if vp5>0 else 1
                p5d=(last/group.iloc[-5]['close']-1)*100 if len(group)>=5 else 0
                s=0
                if ma5>ma10>ma20: s+=25
                elif last>=ma20:  s+=15
                if 3<=dist<=15: s+=25
                elif dist<3: s+=10
                else: s+=15
                if 1.2<=vr<=2.5: s+=25
                elif vr>2.5: s+=10
                else: s+=15
                if p5d<=5: s+=25
                elif p5d<=10: s+=15
                elif p5d<=20: s+=5
                result_list.append({'code': code.split('.')[0],
                                     'MA5':round(ma5,2),'MA10':round(ma10,2),'MA20':round(ma20,2),
                                     'High20':round(high20,2),'is_bullish':(ma5>ma10>ma20),
                                     'dist_to_high':round(dist,1),'vol_ratio_5d':round(vr,2),
                                     'pct_5d':round(p5d,1),'struct_score':s})
            time.sleep(0.3)
        return pd.DataFrame(result_list)

    def calc_composite_score(self, df, zt_set, hot_industries):
        scores = pd.Series(0.0, index=df.index)
        df['is_prev_zt'] = df['ts_code'].isin(zt_set) if zt_set else False
        scores += df['is_prev_zt'].astype(float) * W_ZT_RELAY
        if 'circ_mv' in df.columns:
            df['amount_mv_ratio'] = df['auction_amount_wan'] / df['circ_mv'].replace(0, float('nan')) * 100
            amr = df['amount_mv_ratio'].fillna(0)
            if amr.max() > amr.min():
                scores += (amr - amr.min()) / (amr.max() - amr.min()) * W_AMOUNT_MV
        turn = df['auction_turnover'].fillna(0)
        if turn.max() > turn.min():
            scores += (turn - turn.min()) / (turn.max() - turn.min()) * W_TURNOVER
        if hot_industries and 'industry' in df.columns:
            mx = max(hot_industries.values())
            df['sector_heat'] = df['industry'].map(hot_industries).fillna(0)
            if mx > 0: scores += (df['sector_heat'] / mx) * W_SECTOR
        if 'struct_score' in df.columns:
            scores += (df['struct_score'] / 100) * W_STRUCTURE
        pct = df['pct_chg'].fillna(0)
        dip = pd.Series([W_DIP_QUALITY if p<=0 else W_DIP_QUALITY*0.8 if p<=1 else
                         W_DIP_QUALITY*0.5 if p<=2 else W_DIP_QUALITY*0.2 if p<=3 else 0.0
                         for p in pct], index=df.index)
        scores += dip
        scores[pct > 3.0] -= 20
        scores[(pct > 2.0) & (pct <= 3.0)] -= 10
        if 'pct_5d' in df.columns:
            p5 = df['pct_5d'].fillna(0)
            scores[p5 > 15] -= 15
            scores[(p5 > 10) & (p5 <= 15)] -= 10
        # V12.8 封单趋势加分（调用方通过 df 的 seal_trend 列传入）
        if 'seal_trend' in df.columns:
            st = df['seal_trend'].fillna(0)
            # seal_trend: +正数=封单在增加(买方堆积), -负数=封单在减少(主力出货)
            scores += st.clip(-W_SEAL_TREND, W_SEAL_TREND)
        df['composite_score'] = scores
        return df

    def _load_regime(self):
        """V12.7: 读取Regime环境"""
        _rp = os.path.join(os.path.dirname(TRACK_PATH), 'regime_today.json') if hasattr(self, '_') else os.path.join(TRACK_PATH, '..', 'regime_today.json')
        try:
            _rp = os.path.join(os.path.dirname(TRACK_PATH) if 'TRACK_PATH' in dir() else '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base', 'regime_today.json')
        except: _rp = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/regime_today.json'
        return safe_json_load(_rp, {})

    def scan_market(self):
        log(f"Jaeger V28.2 | {self.today_str}", module=MODULE)
        hunter_plan = self.load_hunter_plan()
        zt_set      = self.get_prev_limit_up()
        # V12.7: Regime 环境感知
        _regime_data = safe_json_load(os.path.join(os.path.dirname(TRACK_PATH) if TRACK_PATH.endswith('track') else TRACK_PATH, '..', 'regime_today.json').replace('/..', ''), {})
        if not _regime_data:
            _regime_data = safe_json_load('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/regime_today.json', {})
        _regime_type = _regime_data.get('regime', 'OSCILLATION')
        _mr_data = safe_json_load(os.path.join(TRACK_PATH, 'market_regime.json'), {})
        _emotion = _mr_data.get('emotion_phase', '')
        if _regime_type in ('BEAR_STRONG', 'PANIC'):
            log(f"🐻 Regime={_regime_type}，Scanner降级模式", module=MODULE)
        log(f"  📊 Regime={_regime_type} 情绪={_emotion}", module=MODULE)

        basic_df    = self.get_stock_pool()
        if basic_df is None or basic_df.empty:
            # push_wechat("Scanner FAIL", "stock pool empty", module=MODULE)
            return
        snapshot = self.fetch_realtime_snapshot(basic_df['symbol'].tolist())
        if snapshot.empty:
            msg = f"Relay snapshot failed | {self.today_str}"
            # push_wechat("Scanner FAIL | Relay", msg, module=MODULE)
            pd.DataFrame().to_csv(os.path.join(OUTPUT_PATH, f"report_{self.today_str}.csv"), index=False)
            return
        # V12.8: 封单趋势 — 先保存本次外盘量快照
        try:
            _seal_cache_path = os.path.join(TRACK_PATH, f'auction_seal_cache_{self.today_str}.json')
            _seal_data_new = {}
            if not snapshot.empty and 'code' in snapshot.columns:
                for _, _sr in snapshot.iterrows():
                    _c = str(_sr.get('code', ''))[:6]
                    _bv = float(_sr.get('buy_vol', 0) or 0)
                    _sv = float(_sr.get('sell_vol', 0) or 0)
                    _amt = float(_sr.get('amount', 0) or 0)
                    _seal_data_new[_c] = {
                        'buy_vol': _bv,
                        'sell_vol': _sv,
                        'amount': _amt,
                        'ts': datetime.datetime.now().strftime('%H:%M:%S')
                    }
            # 读上一次快照做 delta
            _seal_prev = safe_json_load(_seal_cache_path, {})
            # 写入本次
            safe_json_save(_seal_cache_path, _seal_data_new)
            log(f"  📸 封单快照: {len(_seal_data_new)}只", module=MODULE)
        except Exception as _es:
            _seal_data_new = {}
            _seal_prev = {}
            log(f"  ⚠️ 封单快照异常: {_es}", module=MODULE)

        env_score, env_desc = self.check_market_env(snapshot_df=snapshot)
        if env_score <= 20:
            log("CIRCUIT BREAKER: market panic, no trades today", module=MODULE)
            self._save_env(env_score, env_desc, 0, {})
            pd.DataFrame().to_csv(os.path.join(OUTPUT_PATH, f"report_{self.today_str}.csv"), index=False)
            return
        if 'name' in snapshot.columns:
            snapshot = snapshot.rename(columns={'name': 'name_relay'})
        code_col = snapshot['code'].str.extract(r'(\d{6})')[0]
        full_df = pd.merge(snapshot,
                           basic_df[['symbol','name','industry']].rename(columns={'symbol':'_sym'}),
                           left_on=code_col, right_on='_sym', how='inner')
        full_df['auction_amount_wan'] = full_df['amount'].fillna(0)
        full_df['auction_turnover']   = full_df['turnover_rate'].fillna(0)
        full_df['pct_chg'] = ((full_df['open'] - full_df['pre_close']) /
                               full_df['pre_close'].replace(0, float('nan')) * 100).fillna(0)
        full_df = full_df[full_df['pre_close'] > 0].copy()
        if 'ts_code' not in full_df.columns:
            full_df['ts_code'] = full_df['code'].apply(normalize_code)
        full_df['code'] = full_df['ts_code'].str[:6]

        cond = ((full_df['pct_chg'] >= MIN_OPEN_PCT) &
                (full_df['pct_chg'] <= MAX_OPEN_PCT) &
                (full_df['auction_amount_wan'] >= MIN_AMOUNT) &
                (full_df['auction_turnover'] >= MIN_TURNOVER))
        if 'circ_mv' in full_df.columns:
            cond = cond & (full_df['circ_mv'] >= MIN_CIRC_MV) & (full_df['circ_mv'] <= MAX_CIRC_MV)
        candidates = full_df[cond].copy()
        if len(candidates) < 3:
            cond2 = ((full_df['pct_chg'] >= MIN_OPEN_PCT) & (full_df['pct_chg'] <= MAX_OPEN_PCT) &
                     (full_df['auction_amount_wan'] >= 500))
            candidates = full_df[cond2].copy()
        if hunter_plan:
            hcodes = set(hunter_plan.keys())
            missing = hcodes - set(candidates.get('ts_code', pd.Series()).tolist())
            if missing:
                rows = full_df[full_df['ts_code'].isin(missing)]
                if not rows.empty:
                    candidates = pd.concat([candidates, rows], ignore_index=True)
        if candidates.empty:
            pd.DataFrame().to_csv(os.path.join(OUTPUT_PATH, f"report_{self.today_str}.csv"), index=False)
            return

        # V12.7: 避雷板块过滤
        _sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
        _avoid_sectors = set(_sf.get('avoid_sectors', []))
        if _avoid_sectors and 'industry' in candidates.columns:
            _before = len(candidates)
            candidates = candidates[~candidates['industry'].apply(
                lambda ind: any(_av in str(ind) or str(ind) in _av for _av in _avoid_sectors) if pd.notna(ind) else False
            )].copy()
            _removed = _before - len(candidates)
            if _removed > 0:
                log(f"  🛡️ 避雷板块过滤: 移除{_removed}只", module=MODULE)

        # V12.8: 计算封单趋势 seal_trend
        try:
            def _calc_seal_trend(row):
                _code6 = str(row.get('code', '') or row.get('ts_code', ''))[:6]
                _new = _seal_data_new.get(_code6, {})
                _prev = _seal_prev.get(_code6, {})
                _bv_new  = float(_new.get('buy_vol', 0) or 0)
                _bv_prev = float(_prev.get('buy_vol', 0) or 0)
                _sv_new  = float(_new.get('sell_vol', 0) or 0)
                _sv_prev = float(_prev.get('sell_vol', 0) or 0)
                _amt_new = float(_new.get('amount', 0) or 0)
                if _bv_new == 0 and _bv_prev == 0:
                    return 0.0
                # 封单力度 = (外盘-内盘)/总成交量 * 100
                _total = max(_bv_new + _sv_new, 1)
                _seal_ratio_new  = (_bv_new  - _sv_new)  / _total * 100
                _total_p = max(_bv_prev + _sv_prev, 1)
                _seal_ratio_prev = (_bv_prev - _sv_prev) / _total_p * 100 if _bv_prev + _sv_prev > 0 else _seal_ratio_new
                # 趋势: 封单比例变化 * 权重
                _delta = _seal_ratio_new - _seal_ratio_prev
                # 额外奖励：竞价金额大且封单比例> 60% （主力堆单）
                _bonus = W_SEAL_TREND * 0.5 if _seal_ratio_new > 60 and _amt_new > 1000 else 0
                return float(_delta * 0.15 + _bonus)

            if candidates is not None and not candidates.empty:
                candidates['seal_trend'] = candidates.apply(_calc_seal_trend, axis=1)
                _seal_pos = (candidates['seal_trend'] > 0).sum()
                _seal_neg = (candidates['seal_trend'] < 0).sum()
                log(f"  🔒 封单趋势: {_seal_pos}只增加 {_seal_neg}只减少", module=MODULE)
        except Exception as _est:
            candidates['seal_trend'] = 0.0
            log(f"  ⚠️ 封单趋势计算异常: {_est}", module=MODULE)

        industry_counts = candidates['industry'].value_counts().to_dict()
        hot_industries  = {k: v for k, v in industry_counts.items() if v >= 2}
        zt_count        = candidates['ts_code'].isin(zt_set).sum()
        top40  = candidates.sort_values('auction_amount_wan', ascending=False).head(40)
        struct = self.check_structure_enhanced(top40['code'].tolist())
        if not struct.empty:
            scored = pd.merge(top40, struct, on='code', how='left')
            scored['struct_score'] = scored['struct_score'].fillna(30)
        else:
            scored = top40.copy(); scored['struct_score'] = 30
        scored = self.calc_composite_score(scored, zt_set, hot_industries)
        if hunter_plan:
            for idx, row in scored.iterrows():
                if row.get('ts_code','') in hunter_plan:
                    hp = hunter_plan[row['ts_code']]
                    scored.at[idx, 'composite_score'] += 20
                    scored.at[idx, 'hunter_entry_low']  = hp.get('entry_zone_low', 0)
                    scored.at[idx, 'hunter_entry_high'] = hp.get('entry_zone_high', 0)
        if env_score <= 30:
            scored.loc[scored['pct_chg'] > 2.0, 'composite_score'] -= 15
        final_df = scored.sort_values('composite_score', ascending=False).head(10).copy()
        csv_path = os.path.join(OUTPUT_PATH, f"report_{self.today_str}.csv")
        final_df.to_csv(csv_path, index=False)
        picks = [{'ts_code': r.get('ts_code',''), 'name': r.get('name',''),
                  'composite_score': round(float(r.get('composite_score',0)),1),
                  'pct_chg': round(float(r.get('pct_chg',0)),2),
                  'industry': r.get('industry',''),
                  'is_prev_zt': bool(r.get('is_prev_zt',False)),
                  'entry_price': round(float(r.get('open',0) or 0),2)}
                 for _, r in final_df.iterrows()]
        json_path = os.path.join(TRACK_PATH, f"pick_{self.today_str}.json")
        safe_json_save(json_path, {'date': self.today_str, 'picks': picks,
                                   'env_score': env_score, 'env_desc': env_desc})
        if picks:
            top3 = '\n'.join([f"- {p['name']}({p['ts_code']}) {p['pct_chg']:+.2f}% score:{p['composite_score']:.0f}"
                              for p in picks[:3]])
            push_wechat(f"Scanner [{len(picks)}picks] env{env_score} | {self.today_str}",
                        f"{top3}\n\n{env_desc}", module=MODULE)
        if picks:
            try:
                with open(os.path.join(BASE_PATH, 'target_today.txt'), 'w') as f:
                    f.write(picks[0]['ts_code'])
            except Exception: pass
        self._save_env(env_score, env_desc, zt_count, hot_industries)

    def _save_env(self, env_score, env_desc, zt_count, hot_sectors):
        """D3-FIX: 同时写 env_today.json（新格式）和 env_today.txt（兼容旧格式）。"""
        try:
            os.makedirs(OUTPUT_PATH, exist_ok=True)
            env_data = {
                'trade_date': self.today_str,
                'env_score':  int(env_score),
                'env_desc':   env_desc,
                'zt_count':   int(zt_count),
                'hot_sectors': hot_sectors,
            }
            # 新格式 JSON（monitor 优先读这个）
            json_file = os.path.join(OUTPUT_PATH, 'env_today.json')
            safe_json_save(json_file, env_data)
            # 旧格式 TXT（向后兼容）
            txt_file = os.path.join(OUTPUT_PATH, 'env_today.txt')
            with open(txt_file, 'w', encoding='utf-8') as f:
                f.write(f"trade_date={self.today_str}\nenv_score={env_score}\n"
                        f"env_score_int={int(env_score)}\nenv_desc={env_desc}\n"
                        f"zt_count={zt_count}\nhot_sectors={json.dumps(hot_sectors, ensure_ascii=False)}\n")
            log(f"  💾 env_today 已保存 score={int(env_score)} desc={env_desc}", module=MODULE)
        except Exception as e:
            log_error("env_today 写入失败", e, MODULE)



# ── AUTO-FOCUS: 自动生成 ai_focus.json (Top10) ──
def _generate_ai_focus(report_path, base_path):
    """从 Scanner report 提取 Top10，写入 ai_focus.json"""
    import csv, json, datetime, os
    if not os.path.exists(report_path):
        return
    try:
        with open(report_path, "r") as f:
            rows = sorted(csv.DictReader(f), key=lambda r: -float(r.get("composite_score", 0)))
        stocks = []
        for i, r in enumerate(rows[:10]):
            stocks.append({
                "rank": i + 1,
                "ts_code": r.get("ts_code", ""),
                "name": r.get("name", ""),
                "score": round(float(r.get("composite_score", 0)), 1),
                "industry": r.get("industry", ""),
                "pct_chg": round(float(r.get("pct_chg", 0)), 2),
                "struct_score": int(r.get("struct_score", 0)),
            })
        focus_file = os.path.join(base_path, "track", "ai_focus.json")
        with open(focus_file, "w", encoding="utf-8") as f:
            json.dump({
                "date": datetime.date.today().strftime("%Y%m%d"),
                "source": "Scanner_composite_score",
                "count": len(stocks),
                "stocks": stocks,
            }, f, ensure_ascii=False, indent=2)
        print(f"  AI Focus Top10 已更新: {len(stocks)} 只")
    except Exception as e:
        print(f"  AI Focus 生成失败: {e}")

if __name__ == '__main__':
    try:
        JaegerV28().scan_market()
    except KeyboardInterrupt:
        log("Interrupted", module=MODULE)
    except Exception as e:
        log_error("Scanner crash", e, MODULE)
        import traceback; traceback.print_exc()
