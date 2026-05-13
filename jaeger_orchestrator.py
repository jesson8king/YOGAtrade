#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
💰 Jaeger Orchestrator V2 — 智能仓位编排器（加固版）
============================================================
加固改动：
  1. 路径/配置走 jaeger_core，消除硬编码
  2. 文件读取全部用 safe_json_load（损坏不崩）
  3. plan 输出用 safe_json_save（原子写入）
  4. load_context 中持仓文件兼容 list/dict 两种格式
  5. basic_cache 读取失败时 industry_map 回退为空 dict
  6. Kelly 公式增加边界保护（仓位 clip 到合理范围）
============================================================
"""

import os
import json
import time
import datetime
import numpy as np

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str, push_wechat, normalize_code
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH',
                  '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): pass

try:
    import pandas as pd
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

MODULE = 'Orchestrator'

ORCHESTRATOR_FILE = os.path.join(TRACK_PATH, 'position_plan.json')
REGIME_FILE       = os.path.join(BASE_PATH,  'regime_today.json')
CONFLUENCE_FILE   = os.path.join(TRACK_PATH, 'position_confluence_today.json')
POSITIONS_FILE    = os.path.join(TRACK_PATH, 'positions.json')
CACHE_FILE        = os.path.join(BASE_PATH,  'basic_cache.csv')

TOTAL_CAPITAL        = 100000
DEFAULT_WIN_RATE     = 0.45
DEFAULT_WIN_LOSS_RATIO = 1.5
MAX_TOTAL_POSITION   = 0.80
MAX_SINGLE_POSITION  = 0.30
MIN_SINGLE_POSITION  = 0.05
MAX_SAME_INDUSTRY    = 0.40
DEFAULT_STOP_LOSS    = 0.05
DEFAULT_TAKE_PROFIT  = 0.08


class PositionOrchestrator:

    def __init__(self, total_capital: int = TOTAL_CAPITAL):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.total_capital = total_capital
        self.regime = {}
        self.confluence = {}
        self.current_positions = []
        self.current_position_pct = 0.0
        self.industry_map = {}

    def load_context(self):
        """加载上下文，文件损坏不崩溃"""
        self.regime     = safe_json_load(REGIME_FILE, {}) or {}
        self.confluence = safe_json_load(CONFLUENCE_FILE, {}) or {}

        pos_data = safe_json_load(POSITIONS_FILE, {}) or {}
        if isinstance(pos_data, list):
            self.current_positions = pos_data
        elif isinstance(pos_data, dict):
            self.current_positions = pos_data.get('positions', list(pos_data.values()))
        else:
            self.current_positions = []

        for p in self.current_positions:
            if isinstance(p, dict):
                cost = p.get('cost_amount', p.get('amount', 0))
                self.current_position_pct += float(cost or 0) / self.total_capital if self.total_capital > 0 else 0

        if HAS_PANDAS and os.path.exists(CACHE_FILE):
            try:
                basic = pd.read_csv(CACHE_FILE, dtype=str)
                if 'ts_code' in basic.columns and 'industry' in basic.columns:
                    self.industry_map = dict(zip(basic['ts_code'], basic['industry']))
            except Exception as e:
                log(f"  ⚠️ basic_cache 读取: {e}", module=MODULE)

        log(f"  📋 已用仓位: {self.current_position_pct:.1%} | 持仓: {len(self.current_positions)}只", module=MODULE)

    def _kelly_position(self, win_rate: float, win_loss_ratio: float) -> float:
        """Kelly 公式计算最优仓位，加边界保护"""
        if win_rate <= 0 or win_loss_ratio <= 0:
            return MIN_SINGLE_POSITION
        kelly = (win_rate * win_loss_ratio - (1 - win_rate)) / win_loss_ratio
        half_kelly = kelly * 0.5   # 保守型：半Kelly
        return max(MIN_SINGLE_POSITION, min(MAX_SINGLE_POSITION, half_kelly))

    def _get_win_rate(self, strategy: str, regime_type: str) -> float:
        # FIX-T3: 优先从 backtest_stats.json 读取真实历史胜率
        # 硬编码值仅作为冷启动兜底（无历史数据时使用）
        FALLBACK = {'scanner': 0.45, 'hunter': 0.48, 'dragon_return': 0.42,
                    'trend_rider': 0.50, 'manual': 0.46}
        fallback = FALLBACK.get(strategy, DEFAULT_WIN_RATE)
        try:
            stats_file = os.path.join(TRACK_PATH, 'backtest_stats.json')
            raw = safe_json_load(stats_file, {}) or {}
            per_strat = raw.get('per_strategy', {})
            records   = per_strat.get(strategy, []) or per_strat.get('manual', [])
            if len(records) >= 5:   # 至少5笔才信任真实胜率
                wins = sum(1 for r in records
                           if isinstance(r, dict) and
                           float(r.get('pnl', r.get('actual_pnl', 0)) or 0) > 0)
                real_wr = wins / len(records)
                # 真实胜率与体制叠加，但不超过合理区间
                regime_adj = {'BULL_STRONG': 0.03, 'BULL_WEAK': 0.01, 'OSCILLATION': 0,
                              'BEAR_WEAK': -0.02, 'BEAR_STRONG': -0.05, 'PANIC': -0.08}.get(regime_type, 0)
                result = max(0.25, min(0.72, real_wr + regime_adj))
                log(f"  📊 {strategy} 真实胜率: {real_wr:.1%}({len(records)}笔) → {result:.1%}", module=MODULE)
                return result
        except Exception as e:
            log(f"  ⚠️ 胜率读取失败，使用默认: {e}", module=MODULE)
        # 兜底：硬编码 + 体制修正
        regime_adj = {'BULL_STRONG': 0.05, 'BULL_WEAK': 0.02, 'OSCILLATION': 0,
                      'BEAR_WEAK': -0.03, 'BEAR_STRONG': -0.06, 'PANIC': -0.08}.get(regime_type, 0)
        return max(0.25, min(0.70, fallback + regime_adj))

    def _confidence_adjust(self, base_pct: float, confluence_level: str, vp_score: float = 50) -> float:
        conf_adj = {'TRIPLE': 1.30, 'DOUBLE': 1.15, 'SINGLE': 1.00}.get(confluence_level, 1.0)
        vp_adj   = 1.10 if vp_score >= 70 else 0.90 if vp_score <= 30 else 1.0
        return max(MIN_SINGLE_POSITION, min(MAX_SINGLE_POSITION, base_pct * conf_adj * vp_adj))

    def _industry_decay(self, industry: str, industry_alloc: dict) -> float:
        current = industry_alloc.get(industry, 0.0)
        if current >= MAX_SAME_INDUSTRY: return 0.0
        decay = max(0.3, 1.0 - (current / MAX_SAME_INDUSTRY) * 0.5)
        return decay

    def plan(self, candidates: list) -> dict:
        """生成仓位计划"""
        log("=" * 60, module=MODULE)
        log(f"💰 [Orchestrator V2] 仓位编排 | {self.today_str}", module=MODULE)
        log("=" * 60, module=MODULE)

        self.load_context()

        regime_type  = self.regime.get('regime_type', 'OSCILLATION')
        regime_score = self.regime.get('regime_score', 45)
        max_total    = self.regime.get('adaptive_params', {}).get('max_total_position', 40) / 100
        max_total    = min(max_total, MAX_TOTAL_POSITION)

        available_pct = max(0.0, max_total - self.current_position_pct)
        log(f"  📊 体制: {regime_type}({regime_score}) | 可用仓位: {available_pct:.1%}", module=MODULE)

        if available_pct < MIN_SINGLE_POSITION:
            log("  ⚠️ 可用仓位不足，不增仓", module=MODULE)
            return {'positions': [], 'total_new_pct': 0, 'regime': regime_type}

        positions = []
        total_new  = 0.0
        industry_alloc: dict = {}

        for c in sorted(candidates, key=lambda x: -x.get('confluence_score', x.get('score', 50))):
            ts_code  = c.get('ts_code', '')
            name     = c.get('name', ts_code[:6])
            industry = self.industry_map.get(ts_code, c.get('industry', 'unknown'))
            conf_lvl = c.get('confluence_level', 'SINGLE')
            vp_score = c.get('vp_score', 50)
            entry_price = c.get('entry_price', 0)

            strategy = (c.get('strategies', ['scanner'])[0] if c.get('strategies') else 'scanner')
            wr  = self._get_win_rate(strategy, regime_type)
            wlr = DEFAULT_WIN_LOSS_RATIO
            kelly_pct = self._kelly_position(wr, wlr)
            adj_pct   = self._confidence_adjust(kelly_pct, conf_lvl, vp_score)
            decay     = self._industry_decay(industry, industry_alloc)
            final_pct = round(adj_pct * decay, 3)

            if final_pct < MIN_SINGLE_POSITION:
                log(f"  ⏭️ {name}({ts_code}) 仓位{final_pct:.1%} 不足最小值，跳过", module=MODULE)
                continue

            if total_new + final_pct > available_pct:
                final_pct = available_pct - total_new
                if final_pct < MIN_SINGLE_POSITION:
                    log("  ✋ 总仓位已满", module=MODULE); break

            stop_loss   = round(entry_price * (1 - DEFAULT_STOP_LOSS), 2) if entry_price > 0 else 0
            take_profit = round(entry_price * (1 + DEFAULT_TAKE_PROFIT), 2) if entry_price > 0 else 0

            positions.append({
                'ts_code':        ts_code,
                'name':           name,
                'industry':       industry,
                'position_pct':   round(final_pct * 100, 1),
                'entry_price':    entry_price,
                'stop_loss':      stop_loss,
                'take_profit':    take_profit,
                'confidence':     c.get('confidence', 60),
                'confluence_level': conf_lvl,
                'vp_score':       vp_score,
                'win_rate':       round(wr, 3),
                'kelly_raw':      round(kelly_pct, 3),
            })

            industry_alloc[industry] = industry_alloc.get(industry, 0) + final_pct
            total_new += final_pct
            log(f"  ✅ {name}({ts_code}) [{conf_lvl}] → 仓位{final_pct:.1%} 止损{stop_loss}", module=MODULE)

            if total_new >= available_pct: break

        result = {
            'date': self.today_str,
            'regime': regime_type,
            'regime_score': regime_score,
            'max_total_pct': round(max_total * 100, 1),
            'current_pct': round(self.current_position_pct * 100, 1),
            'new_pct': round(total_new * 100, 1),
            'positions': positions,
        }
        safe_json_save(ORCHESTRATOR_FILE, result)
        log(f"\n  💾 仓位计划已保存: {ORCHESTRATOR_FILE}", module=MODULE)
        log(f"  📊 新增仓位: {total_new:.1%} | {len(positions)}只", module=MODULE)


# ============================================================
# MERGED: jaeger_confluence.py → jaeger_orchestrator.py (2026-03-17)
# 跨策略信号共振引擎，内联后消灭中间文件依赖
# ============================================================

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False
    class np:
        @staticmethod
        def mean(a): return sum(a)/len(a) if a else 0
        @staticmethod
        def std(a):
            if len(a) < 2: return 0
            m = sum(a)/len(a)
            return (sum((x-m)**2 for x in a)/len(a))**0.5

CONFLUENCE_FILE = os.path.join(TRACK_PATH, 'position_confluence_today.json')
WATCH_LIST_FILE = os.path.join(TRACK_PATH, 'watch_list.json')

SIGNAL_SOURCES = {
    'scanner':      {'pattern': os.path.join(TRACK_PATH, 'pick_{date}.json'),          'score_key': 'composite_score', 'entry_key': 'entry_price'},
    'hunter':       {'pattern': os.path.join(TRACK_PATH, 'hunter_plan.json'),           'score_key': 'score',           'entry_key': 'entry_zone'},
    'trend_rider':  {'pattern': os.path.join(TRACK_PATH, 'trend_rider_{date}.json'),   'score_key': 'composite_score', 'entry_key': 'entry_price'},
    'dragon_return':{'pattern': os.path.join(TRACK_PATH, 'dragon_return_{date}.json'), 'score_key': 'composite_score', 'entry_key': 'entry_price'},
}

CONFLUENCE_BOOST = {'TRIPLE': 1.50, 'DOUBLE': 1.25, 'SINGLE': 1.00}
CONFIDENCE_MAP   = {'TRIPLE': 95,   'DOUBLE': 80,   'SINGLE': 60}


class ConfluenceEngine:

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.now_bj    = datetime.datetime.now(tz_bj)
        self.today_str = self.now_bj.strftime('%Y%m%d')
        self.signals   = {}
        self.code_map  = {}
        self.existing_positions = set()

    # ── 持仓加载 ──────────────────────────────────────────

    def load_positions(self):
        data = safe_json_load(POSITIONS_FILE, {})
        if isinstance(data, list):
            for p in data:
                code = p.get('ts_code', p.get('code', ''))
                if code: self.existing_positions.add(code)
        elif isinstance(data, dict):
            # positions.json 格式：{positions: [...], watch_list: [...]}
            for p in data.get('positions', []):
                code = p.get('ts_code', p.get('code', ''))
                if code: self.existing_positions.add(code)
            # 也加上 key 形式
            for code in data.keys():
                if '.' in code or len(code) == 6:
                    self.existing_positions.add(code)
        log(f"  📋 当前持仓: {len(self.existing_positions)}只", module=MODULE)

    # ── 信号源加载 ────────────────────────────────────────

    def load_signal_source(self, strategy_name: str, config: dict) -> list:
        today = self.today_str
        pattern = config['pattern'].replace('{date}', today)
        score_key = config['score_key']
        entry_key = config['entry_key']

        # 也尝试昨日文件（盘后可能日期对不上）
        files_to_try = [pattern]
        if '{date}' in config['pattern']:
            import datetime as _dt
            tz_bj = datetime.timezone(datetime.timedelta(hours=8))
            yesterday = (_dt.datetime.now(tz_bj) - _dt.timedelta(days=1)).strftime('%Y%m%d')
            files_to_try.append(config['pattern'].replace('{date}', yesterday))

        signals = []
        for fpath in files_to_try:
            if not os.path.exists(fpath):
                continue
            data = safe_json_load(fpath, None)
            if data is None:
                log(f"  ⚠️ {strategy_name} 文件损坏: {fpath}", module=MODULE)
                continue

            items = []
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict):
                for key in ('targets', 'picks', 'results', 'candidates'):
                    if key in data:
                        items = data[key]
                        break
                else:
                    for k, v in data.items():
                        if isinstance(v, dict):
                            # 只接受合法股票代码格式（6位数字.SZ/.SH/.BJ）
                            import re as _re
                            if _re.match(r'^\d{6}\.(SZ|SH|BJ)$', str(k).upper()):
                                v['ts_code'] = k
                                items.append(v)

            for item in items:
                if not isinstance(item, dict):
                    continue
                ts_code = (item.get('ts_code') or item.get('code') or item.get('symbol') or '')
                if not ts_code:
                    continue
                ts_code = normalize_code(ts_code)
                name = item.get('name', item.get('stock_name', ts_code[:6]))
                score = float(item.get(score_key, item.get('score', 50)) or 50)

                entry = item.get(entry_key)
                if isinstance(entry, dict):
                    entry_price = float(entry.get('low', entry.get('min', 0)) or 0)
                elif isinstance(entry, (list, tuple)) and len(entry) >= 1:
                    entry_price = float(entry[0] or 0)
                elif isinstance(entry, (int, float)):
                    entry_price = float(entry)
                else:
                    entry_price = float(item.get('close', item.get('price', 0)) or 0)

                signals.append({
                    'ts_code':     ts_code,
                    'name':        name,
                    'score':       score,
                    'entry_price': entry_price,
                    'strategy':    strategy_name,
                    'raw_data':    item,
                })
            break  # 找到就不尝试昨日文件

        return signals

    def collect_all_signals(self) -> int:
        log("📡 收集各策略信号...", module=MODULE)
        total = 0
        for name, config in SIGNAL_SOURCES.items():
            sigs = self.load_signal_source(name, config)
            self.signals[name] = sigs
            total += len(sigs)
            if sigs:
                codes = [s['ts_code'][:6] for s in sigs[:5]]
                log(f"  ✅ {name}: {len(sigs)}个信号 ({', '.join(codes)})", module=MODULE)
            else:
                log(f"  ⬜ {name}: 无信号", module=MODULE)
        log(f"  📊 共收集 {total} 个原始信号", module=MODULE)
        return total

    def build_code_map(self):
        self.code_map = {}
        for strategy, sigs in self.signals.items():
            for sig in sigs:
                code = sig['ts_code']
                if code not in self.code_map:
                    self.code_map[code] = {}
                self.code_map[code][strategy] = sig
        multi  = sum(1 for v in self.code_map.values() if len(v) >= 2)
        triple = sum(1 for v in self.code_map.values() if len(v) >= 3)
        log(f"  🔀 唯一标的: {len(self.code_map)} | 双共振: {multi} | 三共振: {triple}", module=MODULE)

    def compute_confluence_score(self, code: str, strategy_signals: dict) -> dict:
        n = len(strategy_signals)
        level      = 'TRIPLE' if n >= 3 else 'DOUBLE' if n >= 2 else 'SINGLE'
        boost      = CONFLUENCE_BOOST[level]
        confidence = CONFIDENCE_MAP[level]

        scores, entry_prices, strategy_names = [], [], []
        for strat, sig in strategy_signals.items():
            raw = sig.get('score', 50)
            norm = min(100, raw * (1.2 if strat == 'scanner' else 1.0))
            scores.append(norm)
            strategy_names.append(strat)
            ep = sig.get('entry_price', 0)
            if ep and ep > 0:
                entry_prices.append(float(ep))

        avg_score = np.mean(scores) if scores else 50

        consistency_bonus = 0
        if len(entry_prices) >= 2 and HAS_NUMPY:
            mean_ep = np.mean(entry_prices)
            if mean_ep > 0:
                cv = np.std(entry_prices) / mean_ep
                consistency_bonus = (10 if cv < 0.02 else 5 if cv < 0.05 else 2 if cv < 0.10 else 0)

        confluence_score = min(100, (avg_score + consistency_bonus) * boost)
        best_entry = min(entry_prices) if entry_prices else 0

        return {
            'ts_code':         code,
            'name':            next(iter(strategy_signals.values())).get('name', code[:6]),
            'confluence_level': level,
            'n_strategies':    n,
            'strategies':      strategy_names,
            'raw_avg_score':   round(float(avg_score), 1),
            'consistency_bonus': consistency_bonus,
            'boost_factor':    boost,
            'confluence_score': round(float(confluence_score), 1),
            'confidence':      confidence,
            'entry_price':     round(best_entry, 2),
            'entry_prices_by_strategy': {
                k: round(v.get('entry_price', 0), 2)
                for k, v in strategy_signals.items()
            },
        }

    def detect_confluence(self) -> list:
        results = []
        for code, strat_sigs in self.code_map.items():
            if code in self.existing_positions or code[:6] in self.existing_positions:
                continue
            results.append(self.compute_confluence_score(code, strat_sigs))
        results.sort(key=lambda x: (-x['n_strategies'], -x['confluence_score']))
        results = self._apply_bes_confidence_bonus(results)
        return results

    def generate_sentinel_inject(self, results: list) -> list:
        inject = []
        for r in results:
            if r['n_strategies'] < 2:
                continue
            ep = r['entry_price']
            inject.append({
                'ts_code':        r['ts_code'],
                'name':           r['name'],
                'source':         f"confluence_{r['confluence_level']}",
                'entry_price':    ep,
                'stop_loss':      round(ep * 0.95, 2) if ep > 0 else 0,
                'target_price':   round(ep * 1.08, 2) if ep > 0 else 0,
                'confidence':     r['confidence'],
                'confluence_score': r['confluence_score'],
                'strategies':     r['strategies'],
                'priority':       'HIGH' if r['confluence_level'] == 'TRIPLE' else 'MEDIUM',
            })
        return inject

    def _inject_to_sentinel(self, inject_items: list):
        existing = safe_json_load(WATCH_LIST_FILE, [])
        if not isinstance(existing, list):
            existing = []
        existing_codes = {item.get('ts_code', '') for item in existing}
        added = 0
        for item in inject_items:
            if item['ts_code'] not in existing_codes:
                existing.append(item)
                existing_codes.add(item['ts_code'])
                added += 1
        if added > 0:
            safe_json_save(WATCH_LIST_FILE, existing)
            log(f"  📌 注入Sentinel watch_list: {added}只", module=MODULE)


    def _apply_bes_confidence_bonus(self, results: list) -> list:
        """V9-BES: 对共振结果追加业绩催化剂信心分加成"""
        try:
            from jaeger_earnings_catalyst import get_bes_score
            for r in results:
                ts_code = r.get('ts_code', '')
                if not ts_code:
                    continue
                bes = get_bes_score(ts_code)
                bonus = {'BES_A': 8, 'BES_B': 4}.get(bes.get('bes_class', ''), 0)
                if bonus > 0:
                    r['confidence'] = min(100, r.get('confidence', 60) + bonus)
                    r['bes_tag']    = bes.get('tag', '')
        except Exception:
            pass
        return results

    def run(self) -> dict:
        log("=" * 60, module=MODULE)
        log(f"🔀 [Confluence V2] 跨策略信号共振 | {self.today_str}", module=MODULE)
        log("=" * 60, module=MODULE)

        self.load_positions()
        total = self.collect_all_signals()
        if total == 0:
            log("  ⚠️ 无任何策略信号，跳过共振分析", module=MODULE)
            empty = {'confluence': [], 'inject': [], 'date': self.today_str,
                     'summary': {'total_signals': 0, 'unique_codes': 0,
                                 'triple_confluence': 0, 'double_confluence': 0}}
            safe_json_save(CONFLUENCE_FILE, empty)
            return empty

        self.build_code_map()
        results = self.detect_confluence()
        triples = [r for r in results if r['confluence_level'] == 'TRIPLE']
        doubles = [r for r in results if r['confluence_level'] == 'DOUBLE']

        log(f"\n{'=' * 60}", module=MODULE)
        log(f"🎯 共振检测结果:", module=MODULE)
        for lvl, lst in [('🔴 TRIPLE', triples), ('🟡 DOUBLE', doubles)]:
            if lst:
                log(f"  {lvl} — {len(lst)}只:", module=MODULE)
                for r in lst:
                    log(f"    {r['name']}({r['ts_code']}) 共振分{r['confluence_score']} "
                        f"信心{r['confidence']}% [{'+'.join(r['strategies'])}]", module=MODULE)
        if not triples and not doubles:
            log("  ⬜ 今日无共振标的", module=MODULE)

        inject = self.generate_sentinel_inject(results)
        output = {
            'date': self.today_str,
            'time': self.now_bj.strftime('%H:%M:%S'),
            'summary': {
                'total_signals':     total,
                'unique_codes':      len(self.code_map),
                'triple_confluence': len(triples),
                'double_confluence': len(doubles),
            },
            'confluence': results,
            'sentinel_inject': inject,
        }
        safe_json_save(CONFLUENCE_FILE, output)
        if inject:
            self._inject_to_sentinel(inject)
        log(f"{'=' * 60}", module=MODULE)
        return output


# ── 对外API ───────────────────────────────────────────────

def get_confluence(date_str: str = None) -> dict | None:
    today = date_str or get_today_str()
    data  = safe_json_load(CONFLUENCE_FILE, None)
    if data and data.get('date') == today:
        return data
    return None


def is_confluence_stock(ts_code: str) -> tuple:
    data = get_confluence()
    if not data:
        return False, 'SINGLE'
    for r in data.get('confluence', []):
        if r.get('ts_code') == ts_code:
            return True, r.get('confluence_level', 'SINGLE')
    return False, 'SINGLE'



# ── 命令行入口 ──────────────────────────────────────────
if __name__ == '__main__':
    import sys

    try:
        today = get_today_str()

        # ── 第一阶段：严格 V22 Confluence 已接管时，不再运行旧共振注入 ──
        v22_file = os.path.join(TRACK_PATH, f'confluence_{today}.json')
        v22_conf = safe_json_load(v22_file, {})
        if v22_conf.get('selection_mode') != 'strict_multi_river_no_fallback':
            log("  ⚠️ strict V22 confluence 缺失，跳过旧共振注入，交由 Pipeline 回退", module=MODULE)
            sys.exit(0)

        log("  ✅ strict V22 confluence 已接管，跳过旧共振注入", module=MODULE)
        conf_data = {'date': today, 'confluence': []}

        # ── 第二阶段：仓位编排 ──
        log("=" * 60, module=MODULE)
        log(f"💰 [Phase 2] 仓位编排 | {today}", module=MODULE)
        log("=" * 60, module=MODULE)

        # 从 confluence 结果提取候选
        candidates = []
        for r in conf_data.get('confluence', []):
            if r.get('n_strategies', 0) >= 2:
                candidates.append({
                    'ts_code':          r['ts_code'],
                    'name':             r.get('name', r['ts_code'][:6]),
                    'strategy':         '+'.join(r.get('strategies', [])),
                    'confluence_level': r.get('confluence_level', 'SINGLE'),
                    'confluence_score': r.get('confluence_score', 50),
                    'confidence':       r.get('confidence', 60),
                    'entry_price':      r.get('entry_price', 0),
                })

        # 读取 VP 分析结果加持
        vp_file = os.path.join(TRACK_PATH, 'vp_analysis_' + today + '.json')
        vp_data = safe_json_load(vp_file, {})
        vp_map = {}
        if isinstance(vp_data, dict):
            for res in vp_data.get('results', []):
                vp_map[res.get('ts_code', '')] = res.get('vp_score', 50)

        for c in candidates:
            c['vp_score'] = vp_map.get(c['ts_code'], 50)

        if not candidates:
            log("  ⚠️ 无双共振以上候选，跳过仓位编排", module=MODULE)
            sys.exit(0)

        log(f"  📋 候选: {len(candidates)}只（双共振+）", module=MODULE)

        orch = PositionOrchestrator()
        orch.load_context()
        plan = orch.plan(candidates)

        log("=" * 60, module=MODULE)
        log("✅ 仓位编排完成", module=MODULE)
        positions = plan.get('positions', [])
        for p in positions:
            pct = p.get('position_pct', 0)
            amt = p.get('amount', 0)
            name = p.get('name', '?')
            code = p.get('ts_code', '?')
            log(f"  📌 {name}({code}) 仓位{pct:.1%} 金额{amt:.0f}", module=MODULE)

        # 推送微信
        try:
            msg_lines = [
                "💰 明日仓位方案 | " + today,
                "候选" + str(len(candidates)) + "只 → 建仓" + str(len(positions)) + "只"
            ]
            for p in positions[:5]:
                pct = p.get('position_pct', 0)
                msg_lines.append("  " + p.get('name', '?') + " " + f"{pct:.1%}")
            push_wechat("仓位编排", "\n".join(msg_lines))
        except Exception:
            pass

    except Exception as e:
        log_error(f"Orchestrator 运行异常: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
