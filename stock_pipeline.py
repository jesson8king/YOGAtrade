#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 Stock Pipeline — 统一选股管道 v1.0
============================================================
汇聚三大来源 → 机构行为评分 → 过滤排序 → 输出日报

来源:
  1. 持仓股 (positions.json → positions)
  2. 策略选股 (S1/S2/S6 全部候选 → candidates)
  3. Watchlist (positions.json → watch_list)

用法:
  python3 stock_pipeline.py                 # 运行管道
  python3 stock_pipeline.py --push          # 运行并推送微信
  python3 stock_pipeline.py --min-score 0   # 设置最低分数
  python3 stock_pipeline.py --top 5         # 只取前N个
============================================================
"""

import os
import sys
import json
import math
import datetime
import argparse
from functools import lru_cache
from typing import Any, Dict, List, Tuple
from yoga_quant_models import sector_lifecycle_judge
from yoga_data_contracts import attach_data_freshness, build_daily_freshness, build_empty_freshness

# 路径
BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
ENABLE_TREND_RIDER_SOURCE = False
ENABLE_NARRATIVE_MINING_SOURCE = False
ENABLE_GLOBAL_LINKAGE_SOURCE = False

# 导入评分模块
sys.path.insert(0, BASE_PATH)
from institutional_scorer import get_composite_score, batch_score
try:
    import yoga_state
    HAS_STATE = True
except ImportError:
    HAS_STATE = False
try:
    from factor_scorer import batch_factor_score, five_theory_signal
    FACTOR_SCORER_OK = True
except ImportError:
    FACTOR_SCORER_OK = False

# [V32] LUPM & L1 Prefilter
try:
    from yoga_microstructure_factors import apply_lupm_to_candidates
    from yoga_prefilter_lgbm import apply_prefilter
    V32_P1_OK = True
except ImportError:
    V32_P1_OK = False

# 尝试导入 jaeger_core 工具
try:
    from jaeger_core import safe_json_load, safe_json_save, push_wechat, log
    from jaeger_core import to_ts_code
    HAS_CORE = True
except ImportError:
    HAS_CORE = False
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def push_wechat(t, c, **kw): pass
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)



# ── V15.0: 开盘啦数据加分 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

def _today() -> str:
    return datetime.datetime.now().strftime('%Y%m%d')


def _produced_at_from_trade_date(trade_date: str) -> str:
    try:
        return datetime.datetime.strptime(trade_date, '%Y%m%d').strftime('%Y-%m-%d 00:00:00')
    except ValueError:
        return ''


def _build_market_regime_freshness(now_value: datetime.datetime) -> Dict[str, Any]:
    regime_path = os.path.join(TRACK_PATH, 'market_regime.json')
    regime_data = safe_json_load(regime_path, {})
    if not isinstance(regime_data, dict) or not regime_data:
        return build_empty_freshness(now_value, ['market_regime.json', 'empty_default'])

    trade_date = str(regime_data.get('date', '') or _today())
    produced_at = str(regime_data.get('generated_at', '') or _produced_at_from_trade_date(trade_date))
    return build_daily_freshness(trade_date, produced_at, now_value, ['market_regime.json'])


def _build_candidate_pool_freshness(candidates: List[Dict], now_value: datetime.datetime) -> Dict[str, Any]:
    scan_dates = sorted({
        str(candidate.get('scan_date', '') or '')
        for candidate in candidates
        if str(candidate.get('scan_date', '') or '')
    })
    if scan_dates:
        oldest_scan_date = scan_dates[0]
        freshness = build_daily_freshness(
            oldest_scan_date,
            _produced_at_from_trade_date(oldest_scan_date),
            now_value,
            [f'scan_date:{scan_date}' for scan_date in scan_dates],
        )
        freshness['scan_dates'] = scan_dates
        return freshness

    if candidates:
        return build_daily_freshness(
            _today(),
            now_value.strftime('%Y-%m-%d %H:%M:%S'),
            now_value,
            ['live_candidates_without_scan_date'],
        )

    return build_empty_freshness(
        now_value,
        ['hunter_candidates', 'dragon_return'],
    )


def _summarize_v32_audit(candidates: List[Dict[str, Any]], top_picks: List[Dict[str, Any]]) -> Dict[str, Any]:
    prefilter_status_counts: Dict[str, int] = {}
    l2_risk_counts: Dict[str, int] = {}
    lupm_factor_ready_counts: Dict[str, int] = {"tar": 0, "fcr": 0, "spi": 0}
    prefilter_sources = set()
    lupm_ready = 0
    lupm_low_quality = 0
    l2_veto_count = 0

    for candidate in candidates:
        status = str(candidate.get('prefilter_status', '') or '')
        if status:
            prefilter_status_counts[status] = prefilter_status_counts.get(status, 0) + 1
            if status in ('passed', 'rejected'):
                prefilter_sources.add('lightgbm')
            elif '_' in status:
                prefilter_sources.add(status.split('_', 1)[1])

        try:
            dq = float(candidate.get('lupm_data_quality', 0) or 0)
        except (TypeError, ValueError):
            dq = 0.0
        if dq >= 0.5:
            lupm_ready += 1
        elif 'lupm_score' in candidate:
            lupm_low_quality += 1

        factor_availability = candidate.get('lupm_factor_availability', {})
        if isinstance(factor_availability, dict):
            for factor_name in ("tar", "fcr", "spi"):
                if factor_availability.get(factor_name):
                    lupm_factor_ready_counts[factor_name] += 1

        risk_label = str(candidate.get('l2_risk_label', '') or '')
        if risk_label:
            l2_risk_counts[risk_label] = l2_risk_counts.get(risk_label, 0) + 1
        if candidate.get('l2_veto'):
            l2_veto_count += 1

    top_codes = [str(item.get('ts_code', '') or to_ts_code(str(item.get('code', '') or ''))) for item in top_picks]
    return {
        'prefilter_status_counts': prefilter_status_counts,
        'prefilter_runtime_sources': sorted(prefilter_sources),
        'lupm_ready_candidates': lupm_ready,
        'lupm_low_quality_candidates': lupm_low_quality,
        'lupm_factor_ready_counts': lupm_factor_ready_counts,
        'l2_risk_counts': l2_risk_counts,
        'l2_veto_count': l2_veto_count,
        'top_pick_codes': top_codes,
    }


def _normalize_code(raw: str) -> str:
    """提取6位纯数字代码"""
    s = str(raw).strip()
    if '.' in s:
        s = s.split('.')[0]
    return s.zfill(6) if s.isdigit() else ''


def _code_to_ts_code(code: str) -> str:
    """把6位代码转为Tushare ts_code。"""
    code = _normalize_code(code)
    if not code:
        return ''
    suffix = '.SH' if code.startswith(('5', '6', '9')) else '.SZ'
    return f'{code}{suffix}'


def _normalize_ts_code(raw: str) -> str:
    """统一 ts_code，兼容纯代码和已带交易所后缀的输入。"""
    s = str(raw or '').strip().upper()
    if not s:
        return ''
    if '.' in s:
        code, suffix = s.split('.', 1)
        code = _normalize_code(code)
        if code and suffix in ('SH', 'SZ', 'BJ'):
            return f'{code}.{suffix}'
    return _code_to_ts_code(s)


@lru_cache(maxsize=1)
def _load_basic_lookup() -> Dict[str, Dict[str, str]]:
    """读取本地基础资料缓存，供候选统一补齐行业/名称。"""
    lookup: Dict[str, Dict[str, str]] = {}
    basic_cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(basic_cache):
        return lookup
    try:
        import pandas as pd
        df_basic = pd.read_csv(basic_cache, dtype=str)
        for _, row in df_basic.iterrows():
            ts_code = _normalize_ts_code(row.get('ts_code', ''))
            code = _normalize_code(ts_code)
            if not code:
                continue
            lookup[code] = {
                'ts_code': ts_code,
                'name': str(row.get('name', '') or ''),
                'industry': str(row.get('industry', '') or ''),
            }
    except Exception as e:
        log(f"基础资料缓存读取失败: {e}")
    return lookup


def _enrich_identity(item: Dict) -> Dict:
    """保证候选至少带 code、ts_code、name、industry 四个字段。"""
    raw_code = item.get('ts_code') or item.get('code') or item.get('symbol') or ''
    code = _normalize_code(raw_code)
    if not code:
        return item

    basic = _load_basic_lookup().get(code, {})
    item['code'] = code
    item['ts_code'] = _normalize_ts_code(item.get('ts_code') or basic.get('ts_code') or code)
    if not item.get('name') and basic.get('name'):
        item['name'] = basic['name']
    if not item.get('industry') and basic.get('industry'):
        item['industry'] = basic['industry']
    item.setdefault('data_quality', {})
    item['data_quality']['identity'] = bool(item.get('ts_code') and item.get('industry'))
    return item


def _enrich_identities(items: List[Dict]) -> List[Dict]:
    return [_enrich_identity(i) for i in (items or [])]


def _extract_market_fields(source: Dict) -> Dict:
    fields = {}
    for key in (
        'pct_chg',
        'turnover_rate',
        'volume_ratio',
        'auction_amount_wan',
        'auction_volume',
        'close',
        'circ_mv',
        'float_share_volume',
        'seal_buy_qty',
        'vol_5min_pre_seal',
        'open_count_today',
        'is_limit_up',
        'seal_minutes_to_close',
    ):
        if key in source and source.get(key) is not None:
            fields[key] = source.get(key)
    return fields


def _normalize_numeric(value):
    try:
        if value is None:
            return None
        numeric = float(value)
        if math.isnan(numeric):
            return None
        return numeric
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=1)
def _get_data_hub():
    from jaeger_data_hub import DataHub
    return DataHub()


@lru_cache(maxsize=1)
def _load_market_lookup() -> Dict[str, Dict[str, float]]:
    lookup: Dict[str, Dict[str, float]] = {}
    try:
        hub = _get_data_hub()
        merged = hub.get_merged()
        if merged is None or merged.empty:
            return lookup
        for _, row in merged.iterrows():
            ts_code = _normalize_ts_code(row.get('ts_code', ''))
            code = _normalize_code(ts_code)
            if not code:
                continue
            lookup[code] = {
                'pct_chg': _normalize_numeric(row.get('pct_chg')),
                'turnover_rate': _normalize_numeric(row.get('turnover_rate')),
                'volume_ratio': _normalize_numeric(row.get('volume_ratio')),
                'close': _normalize_numeric(row.get('close')),
                'circ_mv': _normalize_numeric(row.get('circ_mv')),
                'float_share_volume': (
                    float(row.get('float_share') or 0) * 10_000
                    if row.get('float_share') is not None else None
                ),
            }
    except Exception as e:
        log(f"市场快照缓存读取失败: {e}")
    return lookup


def _enrich_market_snapshot(item: Dict) -> Dict:
    code = _normalize_code(item.get('code') or item.get('ts_code') or '')
    if not code:
        return item
    market = _load_market_lookup().get(code, {})
    for key, value in market.items():
        if item.get(key) is None and value is not None:
            item[key] = value
    if item.get('volume_ratio') is None:
        volume_ratio = _estimate_volume_ratio(item.get('ts_code') or _code_to_ts_code(code))
        if volume_ratio is not None:
            item['volume_ratio'] = volume_ratio
    return item


def _enrich_market_snapshots(items: List[Dict]) -> List[Dict]:
    return [_enrich_market_snapshot(i) for i in (items or [])]


@lru_cache(maxsize=512)
def _estimate_volume_ratio(ts_code: str):
    normalized = _normalize_ts_code(ts_code)
    if not normalized:
        return None
    try:
        hub = _get_data_hub()
        df = hub.get_stock_daily(normalized, days=6)
        if df is None or df.empty or len(df) < 2 or 'vol' not in df.columns:
            return None
        volumes = [float(v) for v in df['vol'].tolist() if v is not None]
        if len(volumes) < 2:
            return None
        latest = volumes[-1]
        prev = volumes[:-1][-5:]
        if not prev:
            return None
        baseline = sum(prev) / len(prev)
        if baseline <= 0:
            return None
        return round(latest / baseline, 4)
    except Exception:
        return None


# ============================================================
#  1. 收集三大来源
# ============================================================

def collect_positions() -> List[Dict]:
    """收集持仓股"""
    data = safe_json_load(os.path.join(TRACK_PATH, 'positions.json'), {})
    positions = data.get('positions', [])
    result = []
    for p in positions:
        code = _normalize_code(p.get('ts_code', p.get('code', '')))
        if code:
            result.append({
                'code': code,
                'ts_code': _code_to_ts_code(code),
                'name': p.get('name', ''),
                'industry': p.get('industry', ''),
                'source': 'position',
                'buy_price': p.get('buy_price', 0),
                'stop_loss': p.get('stop_loss', 0),
                'target': p.get('target', 0),
            })
    return result


def collect_strategy_candidates() -> List[Dict]:
    """收集全部策略选股: S1(TrendRider) + S2(DragonReturn) + S6(Hunter)"""
    result = []
    seen_codes = set()

    # ── V12.6 情绪阶段读取 ─────────────────────────────────
    _mr_data      = safe_json_load(os.path.join(TRACK_PATH, 'market_regime.json'), {})
    _emotion_phase = _mr_data.get('emotion_phase', '')
    _allow_dragon  = _mr_data.get('allow_dragon', True)
    _CHAOTIC       = {'混沌期', '冰点', '退潮'}
    _is_chaotic    = (not _allow_dragon) or (_emotion_phase in _CHAOTIC)
    if _is_chaotic:
        log(f"🌡️ 情绪={_emotion_phase} allow_dragon={_allow_dragon} → S2/连板候选跳过")
    # ───────────────────────────────────────────────────────

    for offset in range(0, 3):
        dt = datetime.datetime.now() - datetime.timedelta(days=offset)
        date_str = dt.strftime('%Y%m%d')
        found_any = False

        # --- S6 Hunter ---
        data = safe_json_load(os.path.join(TRACK_PATH, f'hunter_candidates_{date_str}.json'), None)
        if data and data.get('candidates'):
            for c in data['candidates']:
                code = _normalize_code(c.get('ts_code', c.get('code', '')))
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    result.append({
                        'code': code,
                        'ts_code': _normalize_ts_code(c.get('ts_code') or code),
                        'name': c.get('name', ''),
                        'industry': c.get('industry', ''),
                        'source': 'hunter',
                        'entry_zone': c.get('entry_zone', []),
                        'stop_loss': c.get('stop_loss', 0),
                        'target': c.get('target', 0),
                        'reason': c.get('reason', ''),
                        'scan_date': date_str,
                        **_extract_market_fields(c),
                    })
            found_any = True

        if ENABLE_TREND_RIDER_SOURCE:
            # --- S1 TrendRider ---
            data = safe_json_load(os.path.join(TRACK_PATH, f'trend_rider_{date_str}.json'), None)
            if data and data.get('candidates'):
                for c in data['candidates']:
                    code = _normalize_code(c.get('ts_code', c.get('code', '')))
                    if code and code not in seen_codes:
                        seen_codes.add(code)
                        result.append({
                            'code': code,
                            'ts_code': _normalize_ts_code(c.get('ts_code') or code),
                            'name': c.get('name', ''),
                            'industry': c.get('industry', ''),
                            'source': 'trend_rider',
                            'entry_zone': [c.get('entry_zone', [None, None])[0] or 0,
                                           c.get('entry_zone', [None, None])[1] or 0]
                                           if isinstance(c.get('entry_zone'), list) else [],
                            'stop_loss': c.get('stop_loss', 0),
                            'target': c.get('target_1', c.get('target', 0)),
                            'reason': c.get('ai_reason', c.get('reason', '')),
                            'scan_date': date_str,
                            **_extract_market_fields(c),
                        })
                found_any = True

        # --- S2 DragonReturn ---
        # V12.6: 混沌期/退潮/allow_dragon=False → 跳过连板候选
        if _is_chaotic:
            log(f"⛔ S2 DragonReturn 跳过（情绪={_emotion_phase}，allow_dragon={_allow_dragon}）")
        else:
            data = safe_json_load(os.path.join(TRACK_PATH, f'dragon_return_{date_str}.json'), None)
            if data and data.get('picks'):
                for c in data['picks']:
                    code = _normalize_code(c.get('ts_code', c.get('code', '')))
                    if code and code not in seen_codes:
                        seen_codes.add(code)
                        result.append({
                            'code': code,
                            'ts_code': _normalize_ts_code(c.get('ts_code') or code),
                            'name': c.get('name', ''),
                            'industry': c.get('industry', ''),
                            'source': 'dragon_return',
                            'entry_zone': [c.get('entry_price', 0), c.get('entry_price', 0)],
                            'stop_loss': c.get('stop_loss', 0),
                            'target': c.get('target1', c.get('target', 0)),
                            'reason': c.get('reason', ''),
                            'scan_date': date_str,
                            **_extract_market_fields(c),
                        })
                found_any = True

        # --- S7 CatalystHunter (V12.4) ---
        data = safe_json_load(os.path.join(TRACK_PATH, f'catalyst_hunter_{date_str}.json'), None)
        if data and data.get('candidates'):
            for c in data['candidates']:
                code = _normalize_code(c.get('ts_code', c.get('code', '')))
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    result.append({
                        'code': code,
                        'ts_code': _normalize_ts_code(c.get('ts_code') or code),
                        'name': c.get('name', ''),
                        'industry': c.get('industry', ''),
                        'source': 'catalyst_hunter',
                        'trade_style': 'short_term',
                        'sector': c.get('sector', ''),
                        'sector_chg': c.get('sector_chg', 0),
                        'is_sector_leader': c.get('is_sector_leader', False),
                        'entry_zone': c.get('entry_zone', []),
                        'stop_loss': c.get('stop_loss', 0),
                        'target': c.get('target', 0),
                        'reason': c.get('reason', ''),
                        'scan_date': date_str,
                        **_extract_market_fields(c),
                    })
            found_any = True

        if found_any:
            break  # 找到当天/近日数据就停

    if ENABLE_NARRATIVE_MINING_SOURCE:
        # --- V12.6 叙事挖掘候选（从真主线板块挖掘的低位补涨） ---
        # V32.3: 重新接入，但只放行有持续性、低风险、可成交的结构化候选。
        today = datetime.datetime.now().strftime('%Y%m%d')
        nr_data = safe_json_load(os.path.join(TRACK_PATH, f'narrative_candidates_{today}.json'), None)
        if nr_data and nr_data.get('candidates'):
            for c in nr_data['candidates'][:12]:
                code = _normalize_code(c.get('ts_code', c.get('code', '')))
                sustainability = float(c.get('sustainability', 0) or 0)
                risk_level = str(c.get('risk_level', '') or '').lower()
                avg_amount = float(c.get('avg_amount', 0) or 0)
                if sustainability < 6 or risk_level in ('high', '高') or avg_amount < 100_000_000:
                    continue
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    result.append({
                        'code': code,
                        'ts_code': _normalize_ts_code(c.get('ts_code') or code),
                        'name': c.get('name', ''),
                        'industry': c.get('industry', ''),
                        'source': 'narrative_mining',
                        'trade_style': 'swing',
                        'sector': c.get('from_sector', ''),
                        'sector_chg': c.get('change_pct', 0),
                        'is_sector_leader': False,
                        'narrative_layer': c.get('layer', 0),
                        'narrative_bonus': c.get('score', 0),
                        'reason': f"叙事主线:{c.get('from_line', '')} 持续性:{c.get('sustainability', '?')}/10",
                        'scan_date': today,
                        **_extract_market_fields(c),
                    })

    log(f"📦 策略候选汇聚: S1={sum(1 for r in result if r['source']=='trend_rider')} "
        f"S2={sum(1 for r in result if r['source']=='dragon_return')} "
        f"S6={sum(1 for r in result if r['source']=='hunter')} "
        f"S7={sum(1 for r in result if r['source']=='catalyst_hunter')} "
        f"NR={sum(1 for r in result if r['source']=='narrative_mining')} 共{len(result)}只")
    return result


def collect_watchlist() -> List[Dict]:
    """收集 Watchlist"""
    data = safe_json_load(os.path.join(TRACK_PATH, 'positions.json'), {})
    watch = data.get('watch_list', [])
    result = []
    for w in watch:
        code = _normalize_code(w.get('ts_code', w.get('code', '')))
        if code:
            result.append({
                'code': code,
                'ts_code': _normalize_ts_code(w.get('ts_code') or code),
                'name': w.get('name', ''),
                'industry': w.get('industry', ''),
                'source': w.get('source', 'watchlist'),
                'watch_price': w.get('watch_price', 0),
                'stop_loss': w.get('stop_loss', 0),
                'target': w.get('target', 0),
                'trend_score': w.get('trend_score', 0),
                **_extract_market_fields(w),
            })
    return result


def collect_all_sources() -> Dict[str, List[Dict]]:
    """
    汇聚三大来源，返回分组结果
    """
    positions = collect_positions()
    candidates = collect_strategy_candidates()
    watchlist = collect_watchlist()

    log(f"📋 来源汇总: 持仓={len(positions)}, 策略={len(candidates)}, Watchlist={len(watchlist)}")

    # P2: 注入全球联动候选
    linkage_candidates = []
    if ENABLE_GLOBAL_LINKAGE_SOURCE:
        try:
            _lk_file = os.path.join(TRACK_PATH, f'global_linkage_{_today()}.json')
            _lk_data = safe_json_load(_lk_file, {})
            for _sig in _lk_data.get('triggered_signals', []):
                _impact = _sig.get('impact_type', '')
                if _impact == 'negative':
                    continue  # 利空板块不注入
                for _sector, _stocks in _sig.get('affected_stocks', {}).items():
                    for _s in _stocks[:3]:
                        _code = _normalize_code(_s.get('ts_code', _s.get('code', '')))
                        if _code:
                            linkage_candidates.append({
                                'code': _code,
                                'ts_code': _normalize_ts_code(_s.get('ts_code') or _code),
                                'name': _s.get('name', ''),
                                'industry': _s.get('industry', _sector),
                                'source': 'global_linkage',
                                'trade_style': 'swing',
                                'reason': f"联动: {_sig.get('label','')} → {_sector}",
                            })
            if linkage_candidates:
                log(f"🌐 联动候选注入: {len(linkage_candidates)}只")
        except Exception as _e:
            log(f"⚠️ 联动候选加载失败: {_e}")

    return {
        'positions': _enrich_market_snapshots(_enrich_identities(positions)),
        'candidates': _enrich_market_snapshots(_enrich_identities(candidates + linkage_candidates)),
        'watchlist': _enrich_market_snapshots(_enrich_identities(watchlist)),
    }


# ============================================================
#  2. 评分 & 过滤
# ============================================================

def score_stocks(stocks: List[Dict]) -> List[Dict]:
    """
    对股票列表批量评分
    返回带评分的股票列表
    """
    if not stocks:
        return []

    codes = list(set(s['code'] for s in stocks))
    scores = batch_score(codes)

    # 因子评分（增量叠加，不影响现有逻辑）
    factor_scores = {}
    if FACTOR_SCORER_OK:
        try:
            factor_scores = batch_factor_score(codes)
        except Exception as e:
            log(f"因子评分异常: {e}")

    for s in stocks:
        result = scores.get(s['code'], {})
        s['inst_score'] = result.get('score', 0)
        s['inst_grade'] = result.get('grade', '?')
        s['inst_flags'] = result.get('flags', [])
        s['active_dims'] = result.get('active_dimensions', [])
        # 保留关键组件分数
        comps = result.get('components', {})
        s['score_detail'] = {
            # northbound 已删除 (v2.1)
            'dragon_tiger': comps.get('dragon_tiger', {}).get('score', 0),
            'margin': comps.get('margin', {}).get('score', 0),
            'holder': comps.get('holder', {}).get('score', 0),
            'unlock_risky': comps.get('unlock', {}).get('risky', False),
        }
        # 叠加因子分
        fr = factor_scores.get(s['code'], {})
        s['factor_score'] = fr.get('factor_score', 0)
        s['factor_grade'] = fr.get('factor_grade', '?')
        s['factor_signal'] = fr.get('signal', '')
        # 五理论信号
        try:
            _theory = five_theory_signal(s['code'])
            s['theory_summary'] = _theory.get('summary', '')
            s['theory_detail'] = f"斐:{_theory.get('fibonacci','')} | 缠:{_theory.get('chan_theory','')} | 利:{_theory.get('livermore','')}"
        except Exception:
            s['theory_summary'] = ''
            s['theory_detail'] = ''

    return stocks


def apply_theme_penalty(stocks: List[Dict]) -> List[Dict]:
    """
    P0: 避免主题自动降权
    读取 sector_filter.json，命中避免板块 → inst_score *= 0.7
    隔夜风险惩罚 < -3.0 → 额外 inst_score *= 0.8
    """
    sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
    avoid = sf.get('avoid_sectors', [])
    overnight = sf.get('overnight_risk', {})
    if not avoid:
        return stocks

    basic_cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    industry_map = {}
    if os.path.exists(basic_cache):
        try:
            import pandas as pd
            df_basic = pd.read_csv(basic_cache, dtype=str)
            industry_map = dict(zip(
                df_basic['ts_code'].apply(lambda x: str(x).split('.')[0]),
                df_basic['industry']
            ))
        except Exception:
            pass

    pos_data = safe_json_load(os.path.join(TRACK_PATH, 'positions.json'), {})
    for w in pos_data.get('watch_list', []) + pos_data.get('positions', []):
        tc = str(w.get('ts_code', '')).split('.')[0]
        ind = w.get('industry', '')
        if tc and ind:
            industry_map[tc] = ind

    penalized = 0
    for s in stocks:
        code = s.get('code', '')
        industry = industry_map.get(code, '')
        if not industry:
            continue

        is_avoid = False
        matched_sector = ''
        for avoid_name in avoid:
            if industry in avoid_name or avoid_name in industry:
                is_avoid = True
                matched_sector = avoid_name
                break

        if is_avoid:
            old_score = s.get('inst_score', 0)
            s['inst_score'] = round(old_score * 0.7, 1)

            overnight_penalty = 0
            for okey, oval in overnight.items():
                if industry in okey or okey in industry:
                    overnight_penalty = oval
                    break
            if overnight_penalty < -3.0:
                s['inst_score'] = round(s['inst_score'] * 0.8, 1)

            flags = s.get('inst_flags', [])
            flags.append(f'\u26a0\ufe0f避免板块({matched_sector[:8]})')
            if overnight_penalty < -3.0:
                flags.append(f'\U0001f319隔夜惩罚({overnight_penalty:+.1f})')
            s['inst_flags'] = flags
            penalized += 1

    if penalized:
        log(f"P0降权: {penalized}只候选命中避免板块")
    return stocks





# ══════════════════════════════════════════════════════════
# [V14.3++] Tushare 数据增强：筹码因子 + 盈利预测共识
# ══════════════════════════════════════════════════════════

def _get_tushare_pro():
    """获取 tushare pro 实例（带缓存）"""
    try:
        import tushare as ts
        cfg = json.load(open(os.path.join(BASE_PATH, 'config.json')))
        ts.set_token(cfg['tushare_token'])
        return ts.pro_api()
    except:
        return None



# ══════════════════════════════════════════════════════════
# [V14.3++ P0] 批量预取：替代逐股API，120次→8次
# 设计原则: 盘中用快照，收盘(17:00+)用Tushare
# ══════════════════════════════════════════════════════════

_PREFETCH_CACHE = {}

def prefetch_tushare_data(date_str: str = None) -> dict:
    """管线开头统一预取全市场Tushare数据，供所有apply_*使用"""
    global _PREFETCH_CACHE
    if _PREFETCH_CACHE.get('date') == date_str:
        return _PREFETCH_CACHE

    import time as _time
    pro = _get_tushare_pro()
    if not pro:
        return {}

    if not date_str:
        date_str = datetime.datetime.now().strftime('%Y%m%d')

    cache = {'date': date_str}
    _30d_ago = (datetime.datetime.now() - datetime.timedelta(days=30)).strftime('%Y%m%d')

    # 1. cyq_perf 筹码因子 — 全市场按日期
    try:
        _time.sleep(0.15)
        df = pro.cyq_perf(trade_date=date_str)
        cache['cyq_perf'] = {}
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                cache['cyq_perf'][r['ts_code']] = r
        log(f"[prefetch] cyq_perf: {len(cache['cyq_perf'])}只")
    except Exception as e:
        cache['cyq_perf'] = {}
        log(f"[prefetch] cyq_perf 失败: {e}")

    # 2. forecast 业绩预告 — 近30天全部
    try:
        _time.sleep(0.15)
        cache['forecast'] = {}
        for delta in [0, 7, 14, 21, 28]:
            d = (datetime.datetime.now() - datetime.timedelta(days=delta)).strftime('%Y%m%d')
            df = pro.forecast(ann_date=d)
            if df is not None and not df.empty:
                for _, r in df.iterrows():
                    ts = r.get('ts_code', '')
                    if ts and ts not in cache['forecast']:
                        cache['forecast'][ts] = str(r.get('type', ''))
            _time.sleep(0.12)
        log(f"[prefetch] forecast: {len(cache['forecast'])}只有预告")
    except Exception as e:
        cache['forecast'] = {}
        log(f"[prefetch] forecast 失败: {e}")

    # 3. block_trade 大宗交易 — 全市场按日期(近5天)
    try:
        _time.sleep(0.15)
        cache['block_trade'] = {}
        _5d_ago = (datetime.datetime.now() - datetime.timedelta(days=8)).strftime('%Y%m%d')
        df = pro.block_trade(start_date=_5d_ago, end_date=date_str)
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                ts = r.get('ts_code', '')
                if ts:
                    cache['block_trade'].setdefault(ts, []).append({
                        'price': float(r.get('price', 0) or 0),
                        'close': float(r.get('close', 0) or 0),
                    })
        log(f"[prefetch] block_trade: {len(cache['block_trade'])}只有大宗")
    except Exception as e:
        cache['block_trade'] = {}
        log(f"[prefetch] block_trade 失败: {e}")

    # 4. report_rc 盈利预测 — 按日期不太好批量，用 ts_code 方式保留逐股但在这里做
    # (report_rc 不支持 trade_date 批量, 保持逐股但集中到 prefetch)
    cache['report_rc'] = {}  # 延迟加载

    # 5. stk_holdernumber — 也不支持批量, 标记为延迟
    cache['holdernumber'] = {}  # 延迟加载

    # 6. dividend — 不支持批量, 标记为延迟
    cache['dividend'] = {}  # 延迟加载

    _PREFETCH_CACHE = cache
    log(f"[prefetch] 批量预取完成: cyq={len(cache['cyq_perf'])}, forecast={len(cache['forecast'])}, block={len(cache['block_trade'])}")
    return cache


def apply_chip_factor(candidates: list) -> list:
    """
    V14.3++: 筹码因子加分/减分
    使用 cyq_perf 获取筹码集中度和获利盘比例：
    - 筹码集中(cost_5/cost_95 > 0.75) → +5 分
    - 筹码极度分散(ratio < 0.45) → -3 分
    - 获利盘过高(winner_rate > 85%) → -5 分（抛压风险）
    - 底部筹码多(winner_rate < 25%) → +5 分（惜售）
    """
    # V14.3++ P0: 从批量预取缓存读取（替代逐股API）
    cache = _PREFETCH_CACHE.get('cyq_perf', {})
    boosted = 0

    for c in candidates:
        ts_code = c.get('ts_code', '')
        if not ts_code:
            continue
        try:
            row = cache.get(ts_code)
            if row is None:
                continue
            cost_5 = float(row.get('cost_5pct', 0) or 0)
            cost_95 = float(row.get('cost_95pct', 0) or 0)
            winner_rate = float(row.get('winner_rate', 50) or 50)

            chip_score = 0
            chip_detail = []

            # 筹码集中度
            if cost_95 > 0:
                ratio = cost_5 / cost_95
                if ratio > 0.75:
                    chip_score += 5
                    chip_detail.append(f"集中{ratio:.2f}")
                elif ratio < 0.45:
                    chip_score -= 3
                    chip_detail.append(f"分散{ratio:.2f}")

            # 获利盘比例
            if winner_rate > 85:
                chip_score -= 5
                chip_detail.append(f"获利盘{winner_rate:.0f}%⚠️")
            elif winner_rate < 25:
                chip_score += 5
                chip_detail.append(f"底部筹码{winner_rate:.0f}%")

            if chip_score != 0:
                c['score'] = c.get('score', 0) + chip_score
                c['chip_signal'] = f"{'+'if chip_score>0 else ''}{chip_score}({', '.join(chip_detail)})"
                boosted += 1

        except Exception:
            pass  # 单只查询失败时静默跳过

    if boosted:
        log(f"[V14.3++] 筹码因子: {boosted}只候选获得加/减分")
    return candidates


def apply_consensus_bonus(candidates: list) -> list:
    """
    V14.3++: 盈利预测共识加分
    使用 report_rc 获取机构评级：
    - ≥10 家覆盖 + 买入/增持 ≥ 80% → +8 分
    - ≥5  家覆盖 + 买入/增持 ≥ 60% → +5 分
    - 存在减持/卖出 → -3 分
    """
    import time
    pro = _get_tushare_pro()
    if not pro:
        return candidates

    # 买入类评级（中文+英文）
    _buy_ratings = {'买入', '增持', '强烈推荐', '推荐', '强推',
                    'Buy', 'Overweight', 'Outperform', 'Strong Buy'}
    _sell_ratings = {'减持', '卖出', '回避',
                     'Sell', 'Underweight', 'Underperform'}

    boosted = 0
    for c in candidates:
        ts_code = c.get('ts_code', '')
        if not ts_code:
            continue
        try:
            time.sleep(0.12)
            df = pro.report_rc(ts_code=ts_code)
            if df is None or df.empty:
                continue

            # 只看最近 6 个月的评级
            total = len(df)
            buy_count = sum(1 for _, r in df.head(50).iterrows()
                           if r.get('rating', '') in _buy_ratings)
            sell_count = sum(1 for _, r in df.head(50).iterrows()
                            if r.get('rating', '') in _sell_ratings)
            orgs = df['org_name'].nunique() if 'org_name' in df.columns else 0
            sample = min(total, 50)
            buy_pct = buy_count / sample * 100 if sample > 0 else 0

            if orgs >= 10 and buy_pct >= 80:
                c['score'] = c.get('score', 0) + 8
                c['consensus_bonus'] = f"+8(共识强买{orgs}家/{buy_pct:.0f}%)"
                boosted += 1
            elif orgs >= 5 and buy_pct >= 60:
                c['score'] = c.get('score', 0) + 5
                c['consensus_bonus'] = f"+5(共识偏多{orgs}家/{buy_pct:.0f}%)"
                boosted += 1
            elif sell_count >= 2:
                c['score'] = c.get('score', 0) - 3
                c['consensus_bonus'] = f"-3(机构减持{sell_count}家)"
                boosted += 1

        except Exception:
            pass

    if boosted:
        log(f"[V14.3++] 盈利共识: {boosted}只候选获得加/减分")
    return candidates


def apply_institutional_signal(candidates: list) -> list:
    """
    V14.3++: 大宗交易 + 股东户数 信号
    - block_trade: 近5日有溢价大宗 → +5, 折价大宗 → -3
    - stk_holdernumber: 户数连续2季减少(筹码集中) → +3
    """
    import time
    pro = _get_tushare_pro()
    # pro 仍需要用于 stk_holdernumber（不支持批量）
    boosted = 0

    for c in candidates:
        ts_code = c.get('ts_code', '')
        if not ts_code:
            continue
        inst_score = 0
        inst_detail = []

        # 大宗交易 (P0: 从批量预取缓存读取)
        bt_list = _PREFETCH_CACHE.get('block_trade', {}).get(ts_code, [])
        for bt in bt_list:
            price = bt.get('price', 0)
            close = bt.get('close', 0)
            if close > 0 and price > 0:
                premium = (price - close) / close
                if premium > 0.01:
                    inst_score += 5
                    inst_detail.append(f"大宗溢价{premium*100:.1f}%")
                    break
                elif premium < -0.05:
                    inst_score -= 3
                    inst_detail.append(f"大宗折价{premium*100:.1f}%")
                    break

        # 股东户数
        try:
            time.sleep(0.12)
            df_hn = pro.stk_holdernumber(ts_code=ts_code)
            if df_hn is not None and len(df_hn) >= 3:
                h0 = int(df_hn.iloc[0].get('holder_num', 0) or 0)
                h1 = int(df_hn.iloc[1].get('holder_num', 0) or 0)
                h2 = int(df_hn.iloc[2].get('holder_num', 0) or 0)
                if h0 > 0 and h1 > 0 and h2 > 0:
                    if h0 < h1 < h2:  # 连续2期减少
                        pct = (h2 - h0) / h2 * 100
                        inst_score += 3
                        inst_detail.append(f"户数连降{pct:.0f}%")
                    elif h0 > h1 * 1.15:  # 户数激增15%+
                        inst_score -= 2
                        inst_detail.append(f"户数激增")
        except:
            pass

        if inst_score != 0:
            c['score'] = c.get('score', 0) + inst_score
            c['inst_signal'] = f"{'+'if inst_score>0 else ''}{inst_score}({', '.join(inst_detail)})"
            boosted += 1

    if boosted:
        log(f"[V14.3++] 机构信号: {boosted}只候选获得加/减分")
    return candidates



# ══════════════════════════════════════════════════════════
# [V14.3++] Tushare 深度开发：6个新数据因子
# 设计原则：盘中用快照，收盘后(17:00+)用Tushare
# ══════════════════════════════════════════════════════════

def apply_forecast_signal(candidates: list) -> list:
    """
    V14.3++: 业绩预告信号（防踩雷第一防线）
    forecast.type:
    - 预增/扭亏/续盈 → +8 分
    - 略增 → +3 分
    - 预减/首亏/续亏 → -10 分（硬杀）
    - 略减 → -5 分
    """
    # V14.3++ P0: 从批量预取缓存读取
    cache = _PREFETCH_CACHE.get('forecast', {})
    boosted = 0

    for c in candidates:
        ts_code = c.get('ts_code', '')
        if not ts_code:
            continue
        try:
            fc_type = cache.get(ts_code, '')
            if not fc_type:
                continue

            if fc_type in ('预增', '扭亏', '续盈'):
                c['score'] = c.get('score', 0) + 8
                c['forecast_signal'] = f"+8({fc_type})"
                boosted += 1
            elif fc_type == '略增':
                c['score'] = c.get('score', 0) + 3
                c['forecast_signal'] = f"+3({fc_type})"
                boosted += 1
            elif fc_type in ('预减', '首亏', '续亏'):
                c['score'] = c.get('score', 0) - 10
                c['forecast_signal'] = f"-10({fc_type})⚠️"
                boosted += 1
            elif fc_type == '略减':
                c['score'] = c.get('score', 0) - 5
                c['forecast_signal'] = f"-5({fc_type})"
                boosted += 1
        except:
            pass

    if boosted:
        log(f"[V14.3++] 业绩预告: {boosted}只候选获得加/减分")
    return candidates


# ── 基金持仓缓存 ──

_FUND_HOLDING_CACHE = None
_FUND_HOLDING_DATE = None

def _load_fund_holding_cache() -> dict:
    """加载或构建基金持仓缓存（每季度更新，缓存到文件）"""
    global _FUND_HOLDING_CACHE, _FUND_HOLDING_DATE
    import datetime as _dt

    cache_file = os.path.join(BASE_PATH, 'track', 'fund_holding_cache.json')

    # 内存缓存有效
    today = _dt.datetime.now().strftime('%Y%m%d')
    if _FUND_HOLDING_CACHE and _FUND_HOLDING_DATE == today:
        return _FUND_HOLDING_CACHE

    # 文件缓存30天有效
    if os.path.exists(cache_file):
        try:
            data = json.load(open(cache_file))
            cache_date = data.get('date', '')
            if cache_date and (_dt.datetime.now() - _dt.datetime.strptime(cache_date, '%Y%m%d')).days < 30:
                _FUND_HOLDING_CACHE = data.get('holdings', {})
                _FUND_HOLDING_DATE = today
                return _FUND_HOLDING_CACHE
        except:
            pass

    # 重建缓存：查询Top200 ETF的持仓
    import time
    pro = _get_tushare_pro()
    if not pro:
        return {}

    try:
        # 获取主要ETF基金列表
        fund_list = pro.fund_basic(market='E')
        if fund_list is None or fund_list.empty:
            return {}

        # 按规模排序取Top50
        holdings = {}
        checked = 0
        for _, fund in fund_list.head(50).iterrows():
            ts_code = fund.get('ts_code', '')
            if not ts_code:
                continue
            try:
                time.sleep(0.2)
                pf = pro.fund_portfolio(ts_code=ts_code)
                if pf is not None and not pf.empty:
                    for _, row in pf.iterrows():
                        stk = str(row.get('symbol', ''))
                        if len(stk) == 6:
                            stk_code = to_ts_code(stk)
                            holdings[stk_code] = holdings.get(stk_code, 0) + 1
                checked += 1
            except:
                pass

        # 保存缓存
        if holdings:
            with open(cache_file, 'w') as f:
                json.dump({'date': today, 'holdings': holdings, 'funds_checked': checked}, f, ensure_ascii=False)
            _FUND_HOLDING_CACHE = holdings
            _FUND_HOLDING_DATE = today
            log(f"[V14.3++] 基金持仓缓存重建: {len(holdings)}只股票, {checked}只基金")

        return holdings
    except:
        return {}


def apply_fund_holding_signal(candidates: list) -> list:
    """
    V14.3++: 基金持仓加分
    - ≥30只基金持有 → +5 (超级重仓)
    - ≥15只基金持有 → +3 (机构共识)
    """
    holdings = _load_fund_holding_cache()
    if not holdings:
        return candidates

    boosted = 0
    for c in candidates:
        ts_code = c.get('ts_code', '')
        count = holdings.get(ts_code, 0)
        if count >= 30:
            c['score'] = c.get('score', 0) + 5
            c['fund_signal'] = f"+5(基金重仓x{count})"
            boosted += 1
        elif count >= 15:
            c['score'] = c.get('score', 0) + 3
            c['fund_signal'] = f"+3(基金持仓x{count})"
            boosted += 1

    if boosted:
        log(f"[V14.3++] 基金持仓: {boosted}只候选获得加分")
    return candidates


# ── 沪深300成分缓存 ──

_HS300_CACHE = None

def _load_hs300_cache() -> set:
    """加载沪深300成分股（每月更新）"""
    global _HS300_CACHE
    if _HS300_CACHE:
        return _HS300_CACHE

    cache_file = os.path.join(BASE_PATH, 'track', 'hs300_members.json')
    import datetime as _dt

    if os.path.exists(cache_file):
        try:
            data = json.load(open(cache_file))
            if (_dt.datetime.now() - _dt.datetime.strptime(data.get('date','20200101'), '%Y%m%d')).days < 30:
                _HS300_CACHE = set(data.get('members', []))
                return _HS300_CACHE
        except:
            pass

    pro = _get_tushare_pro()
    if not pro:
        return set()

    try:
        import time
        time.sleep(0.15)
        df = pro.index_weight(index_code='399300.SZ', start_date=(_dt.datetime.now() - _dt.timedelta(days=30)).strftime('%Y%m%d'))
        if df is not None and not df.empty:
            members = list(df['con_code'].unique())
            with open(cache_file, 'w') as f:
                json.dump({'date': _dt.datetime.now().strftime('%Y%m%d'), 'members': members}, f)
            _HS300_CACHE = set(members)
            log(f"[V14.3++] 沪深300缓存: {len(members)}只成分股")
            return _HS300_CACHE
    except:
        pass
    return set()


def apply_index_member_signal(candidates: list) -> list:
    """
    V14.3++: 沪深300成分加分
    - 属于沪深300 → +3 分（稳健标的）
    """
    hs300 = _load_hs300_cache()
    if not hs300:
        return candidates

    boosted = 0
    for c in candidates:
        ts_code = c.get('ts_code', '')
        if ts_code in hs300:
            c['score'] = c.get('score', 0) + 3
            c['hs300_signal'] = "+3(沪深300)"
            boosted += 1

    if boosted:
        log(f"[V14.3++] 沪深300: {boosted}只候选获得加分")
    return candidates


def apply_dividend_signal(candidates: list) -> list:
    """
    V14.3++: 分红信号（高股息策略）
    - 近1年有分红 + 股息率>3% → +3
    - 连续3年分红 → 标记'高股息'
    """
    import time
    pro = _get_tushare_pro()
    if not pro:
        return candidates

    boosted = 0
    for c in candidates:
        ts_code = c.get('ts_code', '')
        if not ts_code:
            continue
        try:
            time.sleep(0.12)
            df = pro.dividend(ts_code=ts_code)
            if df is None or df.empty:
                continue

            # 近1年有实施分红
            recent = df[df['div_proc'].str.contains('实施', na=False)].head(3)
            if len(recent) >= 1:
                # 简单估算股息率（用总分红/当前价格近似）
                dv = float(recent.iloc[0].get('cash_div_tax', 0) or 0)
                price = float(c.get('close', c.get('price', 0)) or 0)
                if dv > 0 and price > 0:
                    div_yield = dv / price * 10 * 100  # 每10股 → 每股
                    if div_yield > 3:
                        c['score'] = c.get('score', 0) + 3
                        c['dividend_signal'] = f"+3(股息率{div_yield:.1f}%)"
                        boosted += 1

                if len(recent) >= 3:
                    c['dividend_tag'] = '高股息(连续3年)'
        except:
            pass

    if boosted:
        log(f"[V14.3++] 分红信号: {boosted}只候选获得加分")
    return candidates


def _get_broker_recommend_set() -> set:
    """V14.1: 获取当月券商金股集合"""
    try:
        import tushare as ts
        cfg = json.load(open(os.path.join(BASE_PATH, 'config.json')))
        ts.set_token(cfg['tushare_token'])
        pro = ts.pro_api()
        import datetime
        month = datetime.datetime.now().strftime('%Y%m')
        df = pro.broker_recommend(month=month)
        if df is not None and not df.empty:
            # 统计每只股票被推荐的次数
            counts = df['ts_code'].value_counts().to_dict()
            return counts
    except:
        pass
    return {}


def apply_broker_bonus(candidates: list) -> list:
    """V14.1: 券商金股加分 — ≥ 3家推荐+5分, ≥5家+8分"""
    broker_counts = _get_broker_recommend_set()
    if not broker_counts:
        return candidates
    boosted = 0
    for c in candidates:
        ts_code = c.get('ts_code', '')
        count = broker_counts.get(ts_code, 0)
        if count >= 5:
            c['score'] = c.get('score', 0) + 8
            c['broker_bonus'] = f"+8(券商金股x{count})"
            boosted += 1
        elif count >= 3:
            c['score'] = c.get('score', 0) + 5
            c['broker_bonus'] = f"+5(券商金股x{count})"
            boosted += 1
        elif count >= 1:
            c['broker_bonus'] = f"券商推荐x{count}"
    if boosted:
        log(f"  💼 券商金股加分: {boosted}只候选股命中", module='Pipeline')
    return candidates

def apply_narrative_prediction_bonus(stocks: List[Dict]) -> List[Dict]:
    """
    [V14.0-P+V14.1] 消息预判加分
    V14.1: 只有经过竞价确认(CONFIRMED)的板块才加分。
    未确认或被否决的板块不加分。
    预判信心8-10 → +5分, 6-7 → +3分, 3-5 → +1.5分
    """
    try:
        from jaeger_news_predictor import get_prediction_sectors
        pred_sectors = get_prediction_sectors()
    except Exception:
        return stocks
    
    if not pred_sectors:
        return stocks
    
    # V14.1: 过滤只保留确认的板块
    try:
        from jaeger_narrative_tracker import get_confirmed_sectors
        confirmed = get_confirmed_sectors()
        if confirmed is not None:  # 如果有确认数据，只保留确认的
            filtered = {}
            for sector, conf in pred_sectors.items():
                for c_sector in confirmed:
                    if sector in c_sector or c_sector in sector:
                        filtered[sector] = conf
                        break
            if filtered:
                pred_sectors = filtered
                log(f"🔮 预判加分: 仅对确认板块 {list(filtered.keys())}")
            else:
                log(f"🔮 预判加分: 无确认板块，跳过加分")
                return stocks
    except ImportError:
        pass  # 没有确认模块，用原始预判
    
    basic_cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    industry_map = {}
    if os.path.exists(basic_cache):
        try:
            import pandas as pd
            df_basic = pd.read_csv(basic_cache, dtype=str)
            industry_map = dict(zip(
                df_basic['ts_code'].apply(lambda x: str(x).split('.')[0]),
                df_basic['industry']
            ))
        except Exception:
            pass
    
    boosted = 0
    for s in stocks:
        industry = industry_map.get(s.get('code', ''), '')
        if not industry:
            continue
        
        best_conf = 0
        matched_sector = ''
        for pred_sector, conf in pred_sectors.items():
            if pred_sector in industry or industry in pred_sector:
                if conf > best_conf:
                    best_conf = conf
                    matched_sector = pred_sector
        
        if best_conf > 0:
            if best_conf >= 8:
                bonus = 5.0
            elif best_conf >= 6:
                bonus = 3.0
            else:
                bonus = 1.5
            s['inst_score'] = round(s.get('inst_score', 0) + bonus, 1)
            flags = s.get('inst_flags', [])
            flags.append(f'🔮预判热点({matched_sector},+{bonus})')
            s['inst_flags'] = flags
            s['narrative_prediction_match'] = True
            s['narrative_prediction_sector'] = matched_sector
            s['narrative_prediction_confidence'] = best_conf
            boosted += 1
    
    if boosted:
        log(f"🔮 消息预判加分: {boosted}只候选命中预判板块 (预判板块: {list(pred_sectors.keys())[:5]})")
    return stocks


def apply_sector_heat_bonus(stocks: List[Dict]) -> List[Dict]:
    """
    断点修复1: 读取 sector_rotation 板块热度数据，为热门板块候选加分
    热门板块 Top10 → inst_score += 板块涨幅 * 2 (上限+6)
    冷门板块 Bottom10 → inst_score -= 1.5
    """
    today = _today()
    sr_file = None
    for offset in range(3):
        dt = datetime.datetime.now() - datetime.timedelta(days=offset)
        f = os.path.join(TRACK_PATH, f"sector_rotation_{dt.strftime('%Y%m%d')}.json")
        if os.path.exists(f):
            sr_file = f
            break
    if not sr_file:
        return stocks

    sr = safe_json_load(sr_file, {})
    hot_sectors = sr.get('hot_sectors', [])
    cold_sectors = sr.get('cold_sectors', sr.get('weak_sectors', []))

    if not hot_sectors:
        return stocks

    # 构建板块名 → 涨幅映射
    hot_map = {}
    for s in hot_sectors[:15]:
        name = s.get('name', '')
        chg = float(s.get('chg_pct', 0) or 0)
        if name:
            hot_map[name] = chg
    cold_names = set(s.get('name', '') for s in cold_sectors[:10])

    # 加载行业映射 (复用 basic_cache)
    basic_cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    industry_map = {}
    if os.path.exists(basic_cache):
        try:
            import pandas as pd
            df_basic = pd.read_csv(basic_cache, dtype=str)
            industry_map = dict(zip(
                df_basic['ts_code'].apply(lambda x: str(x).split('.')[0]),
                df_basic['industry']
            ))
        except Exception:
            pass

    # 还需要 concept 映射 — 从 sector_rotation 的 leader/name 反推
    # 先做行业级匹配
    boosted = penalized = 0
    for s in stocks:
        code = s.get('code', '')
        industry = industry_map.get(code, '')
        if not industry:
            continue

        # 热门板块加分（模糊匹配）
        for sector_name, sector_chg in hot_map.items():
            if industry in sector_name or sector_name in industry:
                bonus = min(6.0, max(1.0, sector_chg * 2))
                s['inst_score'] = round(s.get('inst_score', 0) + bonus, 1)
                flags = s.get('inst_flags', [])
                flags.append(f'🔥热门板块({sector_name[:6]} +{sector_chg:.1f}%)')
                s['inst_flags'] = flags
                s['sector_heat_bonus'] = round(bonus, 1)
                boosted += 1
                break

        # 冷门板块减分
        for cold_name in cold_names:
            if industry in cold_name or cold_name in industry:
                s['inst_score'] = round(s.get('inst_score', 0) - 1.5, 1)
                flags = s.get('inst_flags', [])
                flags.append(f'❄️冷门板块({cold_name[:6]})')
                s['inst_flags'] = flags
                penalized += 1
                break

    if boosted or penalized:
        log(f"🔥 板块热度: {boosted}只加分, {penalized}只减分")
    return stocks


def apply_sector_lifecycle_weight(stocks: List[Dict]) -> List[Dict]:
    """
    Prompt #8: 板块生命周期加权
    根据近5日 sector_rotation + 最新盘后复盘的涨停扩散，动态调节板块相关个股评分。
    """
    if not stocks:
        return stocks

    try:
        import glob
        files = sorted(glob.glob(os.path.join(TRACK_PATH, "sector_rotation_*.json")))
        if len(files) < 2:
            return stocks
        recent = files[-5:]

        # 每日热板块统计: {sector: [count_day1...count_day5]}
        sector_hist = {}
        for f in recent:
            d = safe_json_load(f, {})
            hot = d.get("hot_sectors", []) or []
            day_map = {}
            for item in hot[:20]:
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                day_map[name] = int(float(item.get("hot_count", item.get("count", 1)) or 1))
            for s in day_map:
                sector_hist.setdefault(s, [0] * len(recent))
            idx = recent.index(f)
            for s, cnt in day_map.items():
                sector_hist[s][idx] = cnt

        # 补充今日盘后Top板块涨停数作为 zt_counts 最新值
        post_files = sorted(glob.glob(os.path.join(TRACK_PATH, "kpl_post_review_*.json")))
        top_sector_count = {}
        if post_files:
            post = safe_json_load(post_files[-1], {})
            for x in post.get("limitup", {}).get("top_sectors", [])[:20]:
                n = str(x.get("name", "")).strip()
                if n:
                    top_sector_count[n] = int(x.get("count", 0) or 0)

        lifecycle_map = {}
        for sec, zt_counts in sector_hist.items():
            zt_series = zt_counts[-5:]
            if sec in top_sector_count:
                zt_series[-1] = max(zt_series[-1], top_sector_count[sec])
            days_active = sum(1 for x in zt_series if x > 0)
            # 缺少龙头连板与新进占比细粒度，先用近似代理防止误伤
            dragon_boards = [min(6, 1 + int(_safe(v, 0) / 3)) for v in zt_series]
            avg_pct = [float(_safe(v, 0)) * 0.35 for v in zt_series]
            new_ratio = [0.55 if v <= 2 else 0.35 for v in zt_series]
            lifecycle_map[sec] = sector_lifecycle_judge(
                days_active=days_active,
                zt_counts=zt_series,
                dragon_boards=dragon_boards,
                avg_pct=avg_pct,
                new_stock_ratio=new_ratio,
            )

        adjusted = 0
        for s in stocks:
            ind = str(s.get("industry", "") or "")
            if not ind:
                continue
            matched = None
            for sec_name, lc in lifecycle_map.items():
                if sec_name in ind or ind in sec_name:
                    matched = (sec_name, lc)
                    break
            if not matched:
                continue

            sec_name, lc = matched
            w = float(lc.get("weight_adjustment", 1.0))
            old = float(s.get("inst_score", 0))
            s["inst_score"] = round(old * w, 1)
            s["sector_lifecycle"] = lc.get("lifecycle", "growth")
            flags = s.get("inst_flags", [])
            flags.append(f"🧭板块{lc.get('lifecycle','?')}({sec_name[:6]}x{w:.2f})")
            s["inst_flags"] = flags
            adjusted += 1

        if adjusted:
            log(f"🧭 生命周期加权: {adjusted}只候选已按板块阶段调权")
    except Exception as e:
        log(f"⚠️ 生命周期加权异常: {e}")

    return stocks


def _safe(v, d):
    try:
        return float(v)
    except Exception:
        return d


def apply_sentry_boost(stocks: List[Dict]) -> List[Dict]:
    """
    断点修复2: 读取 watchlist_sentry 触发记录，为蓄能突破票加分
    最近触发过的票 → inst_score += 3.0
    """
    trigger_paths = [
        os.path.join(TRACK_PATH, 'watchlist_triggers.json'),
        os.path.join(BASE_PATH, 'watchlist_triggers.json'),
    ]
    triggers = None
    for tp in trigger_paths:
        if os.path.exists(tp):
            try:
                with open(tp, 'r', encoding='utf-8') as f:
                    content = f.read().strip()
                    # 尝试修复常见 JSON 问题
                    if content:
                        content = content.replace("'", '"')
                        import json as _json
                        triggers = _json.loads(content)
            except Exception:
                pass
            break
    if not triggers:
        return stocks

    # 从 triggers 中提取活跃票
    active_codes = set()
    if isinstance(triggers, dict):
        for code, cfg in triggers.items():
            if isinstance(cfg, dict) and cfg.get('enabled', True):
                c = str(code).split('.')[0]
                if c:
                    active_codes.add(c)
    elif isinstance(triggers, list):
        for item in triggers:
            c = str(item.get('ts_code', item.get('code', ''))).split('.')[0]
            if c:
                active_codes.add(c)

    if not active_codes:
        return stocks

    boosted = 0
    for s in stocks:
        code = s.get('code', '')
        if code in active_codes:
            s['inst_score'] = round(s.get('inst_score', 0) + 3.0, 1)
            flags = s.get('inst_flags', [])
            flags.append('⚡蓄能关注')
            s['inst_flags'] = flags
            boosted += 1

    if boosted:
        log(f"⚡ 蓄能加分: {boosted}只匹配触发记录")
    return stocks


def apply_sentiment_penalty(stocks: List[Dict]) -> List[Dict]:
    """
    断点修复3: 读取 news_sentiment 舆情数据，负面舆情降权
    score < -5 → inst_score *= 0.8 (显著负面)
    score < -3 → inst_score *= 0.9 (轻微负面)
    score > 5  → inst_score += 1.5 (正面加分)
    """
    today = _today()
    sent_file = None
    for offset in range(2):
        dt = datetime.datetime.now() - datetime.timedelta(days=offset)
        f = os.path.join(TRACK_PATH, f"news_sentiment_{dt.strftime('%Y%m%d')}.json")
        if os.path.exists(f):
            sent_file = f
            break
    if not sent_file:
        return stocks

    sent_data = safe_json_load(sent_file, {})
    results = sent_data.get('results', {})
    if not results:
        return stocks

    adjusted = 0
    for s in stocks:
        code = s.get('code', '')
        # sentiment 用 ts_code 作为 key
        ts_code = to_ts_code(code)

        sent = results.get(ts_code, {})
        score = float(sent.get('score', 0) or 0)
        label = sent.get('label', '')
        summary = sent.get('summary', '')[:30]

        if score < -5:
            s['inst_score'] = round(s.get('inst_score', 0) * 0.8, 1)
            flags = s.get('inst_flags', [])
            flags.append(f'📰负面舆情({score:+.0f})')
            s['inst_flags'] = flags
            adjusted += 1
        elif score < -3:
            s['inst_score'] = round(s.get('inst_score', 0) * 0.9, 1)
            flags = s.get('inst_flags', [])
            flags.append(f'📰偏负舆情({score:+.0f})')
            s['inst_flags'] = flags
            adjusted += 1
        elif score > 5:
            s['inst_score'] = round(s.get('inst_score', 0) + 1.5, 1)
            flags = s.get('inst_flags', [])
            flags.append(f'📰正面舆情({score:+.0f})')
            s['inst_flags'] = flags

    if adjusted:
        log(f"📰 舆情调整: {adjusted}只候选受负面舆情影响")
    return stocks



def apply_narrative_adjustment(stocks: List[Dict]) -> List[Dict]:
    """
    V12.6 叙事评分调整
    根据叙事引擎的逻辑线判断，对相关板块候选股加分/降权
    """
    import glob
    today = datetime.datetime.now().strftime('%Y%m%d')
    narrative_file = os.path.join(TRACK_PATH, f'narrative_{today}.json')
    if not os.path.exists(narrative_file):
        return stocks

    try:
        with open(narrative_file, 'r', encoding='utf-8') as f:
            data = json.load(f)

        analysis = data.get('analysis', data)
        if not analysis or analysis.get('parse_error'):
            return stocks

        # 提取各逻辑线的板块和持续性评分
        fake_sectors = set()    # 假主线/机构套利的板块 → 降权
        real_sectors = set()    # 真主线的板块 → 加分
        fragile_sectors = set() # 脆弱逻辑的板块 → 轻微降权

        for nl in analysis.get('narrative_lines', []):
            sectors = nl.get('related_sectors', [])
            score = nl.get('sustainability_score', 5)
            is_fake = nl.get('is_institutional_play', False)

            for s in sectors:
                if is_fake or score <= 3:
                    fake_sectors.add(s)
                elif score >= 7:
                    real_sectors.add(s)
                elif score <= 5:
                    fragile_sectors.add(s)

        # 全局判断：无主线混沌时整体降权
        verdict = analysis.get('overall_verdict', {})
        no_mainline = not verdict.get('has_real_mainline', True)

        adjusted = 0
        for s in stocks:
            industry = s.get('industry', '')
            concept = s.get('concept', '')
            name = s.get('name', '')

            # 检查是否命中
            matched_fake = any(fs in industry or fs in concept or fs in name for fs in fake_sectors)
            matched_real = any(rs in industry or rs in concept or rs in name for rs in real_sectors)
            matched_fragile = any(fs in industry or fs in concept or fs in name for fs in fragile_sectors)

            if matched_fake:
                s['inst_score'] = s.get('inst_score', 0) * 0.6
                s['narrative_tag'] = '⚠️假主线降权'
                adjusted += 1
            elif matched_real:
                s['inst_score'] = s.get('inst_score', 0) + 2.0
                s['narrative_tag'] = '✅真主线加分'
                adjusted += 1
            elif matched_fragile:
                s['inst_score'] = s.get('inst_score', 0) * 0.85
                s['narrative_tag'] = '⚡逻辑脆弱'
                adjusted += 1
            elif no_mainline:
                # 无主线时整体轻微降权
                s['inst_score'] = s.get('inst_score', 0) * 0.9
                s['narrative_tag'] = '无主线谨慎'

        if adjusted > 0:
            print(f"  🧩 叙事调整: {adjusted}只候选股评分已调整")

    except Exception as e:
        print(f"  ⚠️ 叙事调整异常: {e}")

    return stocks




def apply_kaipanla_boost(stocks: List[Dict]) -> List[Dict]:
    """
    [V16.0] 开盘啦独立评分维度 kpl_score (0~100)
    V15.0: +1~+2 微调 -> V16.0: 独立评分维度15%权重
    红球大单净流入0~40 + 主动买占比0~30 + 涨停池0~15 + 板块净流入0~15
    """
    if not KPL_OK or not stocks:
        return stocks
    
    try:
        kpl = _get_kpl()
        
        # 预取涨停池
        limitup_pool = set()
        lt_data = kpl.get_limit_up_pool()
        if lt_data and lt_data.get('info'):
            for item in lt_data['info']:
                if isinstance(item, list) and len(item) > 0:
                    limitup_pool.add(str(item[0]))
        
        # [V16.0] prefetch sector net inflow for kpl_score
        sector_inflows = {}
        try:
            sa = kpl.get_sector_anomaly()
            if sa and 'list' in sa:
                for row in sa['list']:
                    if isinstance(row, list) and len(row) > 6:
                        sector_inflows[str(row[1])] = float(row[6] or 0)
        except Exception:
            pass
        
        boosted = 0
        for s in stocks:
            ts_code = s.get('ts_code', '')
            stock_id = ts_code.split('.')[0]
            if not stock_id:
                continue
            
            kpl_score = 0
            kpl_reasons = []
            
            # (1) 红球大单净额 [V17.0: 读取当天缓存, 23:10也能用]
            try:
                # 优先API实时, 失败则读当天缓存文件
                rb = kpl.get_red_ball(stock_id)
                if not rb:
                    import glob
                    _rb_files = glob.glob(os.path.join(TRACK_PATH, f'kaipanla/redball_{stock_id}_*.json'))
                    if _rb_files:
                        _rb_file = sorted(_rb_files)[-1]
                        with open(_rb_file) as _rf:
                            rb = json.load(_rf)
                if rb:
                    zjb = rb.get('ZJB', 0)
                    zjs = rb.get('ZJS', 0)
                    net = zjb + zjs
                    net_yi = net / 1e8
                    if net_yi > 5:
                        kpl_score += 40
                        kpl_reasons.append(f"红球净入{net_yi:.1f}亿(强)")
                    elif net_yi > 1:
                        kpl_score += 30
                        kpl_reasons.append(f"红球净入{net_yi:.1f}亿")
                    elif net_yi > 0:
                        kpl_score += 15
                        kpl_reasons.append(f"红球净入{net_yi:.2f}亿")
                    
                    # 主动买占比
                    active = rb.get('activeBuy', 0)
                    passive = rb.get('passiveBuy', 0)
                    total = active + passive
                    if total > 0:
                        pct = active / total * 100
                        if pct > 70:
                            kpl_score += 30
                            kpl_reasons.append(f"主动买{pct:.0f}%(强)")
                        elif pct > 60:
                            kpl_score += 20
                            kpl_reasons.append(f"主动买{pct:.0f}%")
                        elif pct > 50:
                            kpl_score += 10
                            kpl_reasons.append(f"主动买{pct:.0f}%")
            except Exception:
                pass
            
            # (2) 涨停池加分
            if stock_id in limitup_pool:
                kpl_score += 15
                kpl_reasons.append("涨停池")
            
            # [V16.0] (4) sector net inflow -> 0~15
            if sector_inflows:
                s_ind = s.get('industry', '')
                for sname, sflow in sector_inflows.items():
                    if sname in s_ind or s_ind in sname:
                        if sflow > 5e8:
                            kpl_score += 15
                            kpl_reasons.append(f"板块净入{sflow/1e8:.0f}亿")
                        elif sflow > 1e8:
                            kpl_score += 10
                        break
            
            s['kpl_score'] = kpl_score
            s['kpl_reasons'] = kpl_reasons
            if kpl_score > 0:
                s.setdefault('adjustments', []).append(
                    f"[V16.0 KPL] score={kpl_score} ({', '.join(kpl_reasons)})"
                )
                boosted += 1
        
        if boosted > 0:
            log(f"  🔗 [KPL加分] {boosted}只获得加分", module='Pipeline')
    
    except Exception as e:
        log(f"  ⚠️ [KPL加分] 异常: {e}", module='Pipeline')
    
    return stocks


def filter_and_rank(stocks: List[Dict],
                    min_score: float = 0,
                    exclude_unlock: bool = True) -> List[Dict]:
    """
    过滤 + 按评分降序排列
    V20.2: 引入动态策略权重（由 backtest_hub 根据历史胜率生成）
    """
    filtered = []
    for s in stocks:
        if s.get('inst_score', 0) < min_score:
            continue
        if exclude_unlock and s.get('score_detail', {}).get('unlock_risky'):
            continue
        filtered.append(s)

    # [V20.2] 加载策略动态权重
    strategy_weights = {}
    try:
        sw_file = os.path.join(TRACK_PATH, 'strategy_weights.json')
        if os.path.exists(sw_file):
            sw_data = safe_json_load(sw_file, {})
            strategy_weights = sw_data.get('weights', {})
            if strategy_weights:
                log(f"⚖️ [V20.2] 策略权重已加载: {strategy_weights}", module='Pipeline')
    except Exception:
        pass

    def _weighted_score(x):
        lupm_component = 0.0
        try:
            lupm_quality = float(x.get('lupm_data_quality', 0) or 0)
            if lupm_quality >= 0.5:
                lupm_component = (float(x.get('lupm_effective_score', x.get('lupm_score', 50)) or 50) - 50.0) * 0.10
        except Exception:
            lupm_component = 0.0

        base = (x.get('inst_score', 0) * 0.40
                + x.get('factor_score', 0) * 0.20
                + x.get('kpl_score', 0) * 0.15
                + lupm_component                         # [V32.3] 仅高质量LUPM参与加减分
                + x.get('narrative_bonus', 0) * 3.0
                + x.get('concept_bonus', 0) * 0.15)  # [V25.1] 概念密度维度
        # V20.2: 乘以策略来源权重
        src = x.get('source', '')
        sw = strategy_weights.get(src, 1.0)
        return base * sw

    # [V25.1] 概念密度加分（回测结论：3-8概念最优）
    try:
        from kpl_concept_map import get_concept_map
        cmap = get_concept_map()
        if cmap.loaded:
            for s in filtered:
                code = s.get('code', '')
                concepts = cmap.get_stock_concepts(code)
                cc = len(concepts)
                if 3 <= cc <= 8:
                    s['concept_bonus'] = 8.0
                    s.setdefault('inst_flags', []).append(f'🔬精准概念({cc})')
                elif 9 <= cc <= 14:
                    s['concept_bonus'] = 3.0
                elif cc >= 15:
                    s['concept_bonus'] = -2.0
                    s.setdefault('inst_flags', []).append(f'⚠️概念泛滥({cc})')
                else:
                    s['concept_bonus'] = 0
    except Exception:
        pass

    filtered.sort(key=_weighted_score, reverse=True)
    return filtered


# ============================================================
#  3. 生成报告
# ============================================================

def generate_report(sources: Dict[str, List[Dict]],
                    min_score: float = 0,
                    top_n: int = 5) -> Dict:
    """
    生成每日管道报告
    """
    # 评分持仓股 (只评分，不过滤)
    positions = score_stocks(sources['positions'])

    # 修复2: 持仓股风控标记（只标记不降权，因为已经持有）
    _sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
    _avoid = _sf.get('avoid_sectors', [])
    _overnight = _sf.get('overnight_risk', {})
    _basic_cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    _ind_map = {}
    if os.path.exists(_basic_cache):
        try:
            import pandas as pd
            _df = pd.read_csv(_basic_cache, dtype=str)
            _ind_map = dict(zip(_df['ts_code'].apply(lambda x: str(x).split('.')[0]), _df['industry']))
        except Exception:
            pass
    for p in positions:
        _ind = _ind_map.get(p.get('code', ''), '')
        if not _ind:
            continue
        for _av in _avoid:
            if _ind in _av or _av in _ind:
                flags = p.get('inst_flags', [])
                flags.append(f'⚠️持仓在避免板块({_av[:8]})')
                p['inst_flags'] = flags
                p['position_risk_flags'] = True
                break

    # V12.4: 分池评分 — 波段池(S1/S2/S6) + 短线池(S7) 独立排序
    all_candidates = sources['candidates'] + sources['watchlist']

    # 去重
    seen = set(p['code'] for p in positions)
    unique = []
    for c in all_candidates:
        if c['code'] not in seen:
            seen.add(c['code'])
            unique.append(c)

    # 分池
    swing_pool = [c for c in unique if c.get('source') != 'catalyst_hunter']
    short_pool = [c for c in unique if c.get('source') == 'catalyst_hunter']

    # 波段池: 机构评分 + 因子评分
    swing_scored = score_stocks(swing_pool)
    # [V14.3++ P0] 批量预取Tushare数据（120次API→8次）
    prefetch_tushare_data()
    # 先加分（热度/蓄能），再降权（板块避雷/舆情），确保降权不被稀释
    swing_scored = apply_sector_heat_bonus(swing_scored)  # 板块热度加分
    swing_scored = apply_sector_lifecycle_weight(swing_scored)  # 板块生命周期调权
    swing_scored = apply_sentry_boost(swing_scored)       # 蓄能突破加分
    swing_scored = apply_narrative_prediction_bonus(swing_scored)  # [V14.0-P] 消息预判加分
    swing_scored = apply_chip_factor(swing_scored)                # [V14.3++] 筹码因子
    swing_scored = apply_consensus_bonus(swing_scored)            # [V14.3++] 盈利预测共识
    swing_scored = apply_institutional_signal(swing_scored)       # [V14.3++] 大宗+股东户数
    swing_scored = apply_forecast_signal(swing_scored)            # [V14.3++] 业绩预告防踩雷
    swing_scored = apply_fund_holding_signal(swing_scored)        # [V14.3++] 基金持仓
    swing_scored = apply_index_member_signal(swing_scored)        # [V14.3++] 沪深300成分
    swing_scored = apply_dividend_signal(swing_scored)            # [V14.3++] 高股息
    swing_scored = apply_broker_bonus(swing_scored)               # [V14.1] 券商金股

    swing_scored = apply_kaipanla_boost(swing_scored)      # [V15.0] 开盘啦数据加分
    swing_scored = apply_theme_penalty(swing_scored)      # 板块降权（降权在加分之后）
    swing_scored = apply_sentiment_penalty(swing_scored)   # 舆情调整（负面降权最后执行）
    swing_scored = apply_narrative_adjustment(swing_scored)  # V12.6 叙事调整

    # [V32-P1] LUPM 微观因子与 L1 粗筛
    if V32_P1_OK:
        swing_scored = apply_lupm_to_candidates(swing_scored)
        # 粗筛保留 80~120 只，避免下游 AI 大脑过载
        swing_scored = apply_prefilter(swing_scored, env_info={
            "env_score": 50, # 动态 env_score 需从 state 获取
        }, min_keep=80, max_keep=120)

    swing_ranked = filter_and_rank(swing_scored, min_score=min_score)

    # 短线池: 按板块涨幅×振幅评分（不依赖机构分）
    short_scored = score_stocks(short_pool)
    # 先加分再降权
    short_scored = apply_sector_heat_bonus(short_scored)  # 板块热度加分
    short_scored = apply_sector_lifecycle_weight(short_scored)  # 板块生命周期调权
    short_scored = apply_theme_penalty(short_scored)      # 板块降权
    short_scored = apply_sentiment_penalty(short_scored)   # 舆情调整
    short_scored = apply_narrative_adjustment(short_scored)  # V12.6 叙事调整

    # [V32-P1] LUPM 微观因子
    if V32_P1_OK:
        short_scored = apply_lupm_to_candidates(short_scored)
    for s in short_scored:
        # S7 专用排序分: 板块热度 + 振幅 + 换手适中
        sector_chg = float(s.get('sector_chg', 0) or 0)
        amplitude = float(s.get('avg_amplitude', 0) or 0)
        turnover = float(s.get('turnover_rate', 0) or 0)
        # 换手在2-5%最优，过高过低扣分
        turnover_bonus = 2.0 if 2 <= turnover <= 5 else (1.0 if 1 <= turnover <= 8 else 0.5)
        s['catalyst_score'] = round(sector_chg * 3 + amplitude * 2 + turnover_bonus * 5, 1)
        s['trade_style'] = 'short_term'
    short_scored.sort(key=lambda x: x.get('catalyst_score', 0), reverse=True)

    # V12.9: 短线池也过滤负分
    short_scored = [s for s in short_scored if s.get("inst_score", 0) >= min_score]
    # 合并: 波段Top5 + 短线Top5 = Top10
    swing_top = swing_ranked[:top_n]
    short_top = short_scored[:top_n]

    # 标记交易风格
    for s in swing_top:
        s['trade_style'] = s.get('trade_style', 'swing')
    for s in short_top:
        s['trade_style'] = 'short_term'

    top_picks = swing_top + short_top
    ranked = swing_ranked + short_scored  # 全量排序结果

    log(f"📊 分池评分: 波段={len(swing_ranked)}只(取{len(swing_top)}) "
        f"短线={len(short_scored)}只(取{len(short_top)}) → Top{len(top_picks)}")

    report = {
        'date': _today(),
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'summary': {
            'total_collected': len(positions) + len(unique),
            'positions_count': len(positions),
            'candidates_count': len(unique),
            'after_filter': len(ranked),
            'top_picks': len(top_picks),
        },
        'v32_audit': _summarize_v32_audit(ranked, top_picks),
        'positions': positions,
        'candidates': ranked,
        'top_picks': top_picks,
    }

    now_value = datetime.datetime.now()
    return attach_data_freshness(
        report,
        {
            'market_regime': _build_market_regime_freshness(now_value),
            'candidate_pool': _build_candidate_pool_freshness(unique, now_value),
        },
    )


def format_wechat_msg(report: Dict) -> Tuple[str, str]:
    """格式化微信推送消息"""
    s = report['summary']
    title = f"📊 选股日报 ({report['date']})"

    lines = [
        f"汇聚 {s['total_collected']} 只 → 过滤后 {s['after_filter']} 只",
        "",
        "**📌 持仓监控:**",
    ]
    for p in report['positions']:
        grade = p.get('inst_grade', '?')
        score = p.get('inst_score', 0)
        flags = ', '.join(p.get('inst_flags', [])) or '-'
        lines.append(f"  {p['name']}({p['code']}) {score:+.1f}/{grade} {flags}")

    lines.append("")
    lines.append("**🎯 精选候选 (Top):**")

    if report['top_picks']:
        for i, t in enumerate(report['top_picks'], 1):
            grade = t.get('inst_grade', '?')
            score = t.get('inst_score', 0)
            src = t.get('source', '?')
            flags = ', '.join(t.get('inst_flags', [])) or '-'
            lines.append(f"  {i}. {t['name']}({t['code']}) {score:+.1f}/{grade}")
            lines.append(f"     来源:{src} | {flags}")
    else:
        lines.append("  (无符合条件的候选)")

    body = '\n'.join(lines)
    return title, body


# ============================================================
#  4. 主流程
# ============================================================

def run_pipeline(min_score: float = 0,
                 top_n: int = 5,
                 push: bool = False) -> Dict:
    """
    一键执行选股管道

    返回: 报告 dict
    """
    log("🚀 选股管道启动")

    try:
        return _run_pipeline_inner(min_score, top_n, push)
    except Exception as e:
        import traceback
        log(f"❌ 选股管道异常崩溃: {e}")
        traceback.print_exc()
        try:
            from yoga_push import push_wechat
            push_wechat("❌ Pipeline崩溃", f"{e}")
        except Exception:
            pass
        return {}


def _run_pipeline_inner(min_score: float = 0,
                        top_n: int = 5,
                        push: bool = False) -> Dict:
    # 1. 收集
    sources = collect_all_sources()

    # 2. 评分 & 报告
    report = generate_report(sources, min_score=min_score, top_n=top_n)

    # 3. 持久化
    report_file = os.path.join(TRACK_PATH, f"pipeline_report_{_today()}.json")
    safe_json_save(report_file, report)
    log(f"💾 报告已保存: {report_file}")

    # 3.1 通过 yoga_state 写入统一状态 (V12 统一状态层)
    if HAS_STATE:
        _top10_state = [
            {
                "ts_code": to_ts_code(t.get("code", "")),  # V12.9
                "name": t.get("name", ""),
                "rank": i + 1,
                "inst_score": round(float(t.get("inst_score", 0)), 1),
                "inst_grade": t.get("inst_grade", ""),
                "factor_score": round(float(t.get("factor_score", 0)), 1),
                "factor_signal": t.get("factor_signal", ""),
                "theory_summary": t.get("theory_summary", ""),
                "theory_detail": t.get("theory_detail", ""),
                "source": t.get("source", ""),
                "trade_style": t.get("trade_style", "swing"),
                "sector": t.get("sector", ""),
                "sector_chg": t.get("sector_chg", 0),
                "catalyst_score": t.get("catalyst_score", 0),
                "prefilter_score": t.get("prefilter_score"),
                "prefilter_status": t.get("prefilter_status", ""),
                "lupm_score": t.get("lupm_score"),
                "lupm_data_quality": t.get("lupm_data_quality"),
                "lupm_snapshot_source": t.get("lupm_snapshot_source", ""),
                "lupm_snapshot_collected_at": t.get("lupm_snapshot_collected_at", ""),
                "lupm_quality_mode": t.get("lupm_quality_mode", ""),
                "lupm_spi_mode": t.get("lupm_spi_mode", "none"),
                "lupm_factor_availability": t.get("lupm_factor_availability", {}),
                "lupm_factor_reasons": t.get("lupm_factor_reasons", {}),
                "l2_risk_label": t.get("l2_risk_label", ""),
                "l2_veto": bool(t.get("l2_veto", False)),
                "entry_zone": t.get("entry_zone", []),
                "stop_loss": t.get("stop_loss", 0),
                "target": t.get("target", 0),
            }
            for i, t in enumerate(report.get("top_picks", [])[:10])
        ]
        _pos_state = [
            {
                "ts_code": p.get("code", ""),
                "name": p.get("name", ""),
                "inst_score": round(float(p.get("inst_score", 0)), 1),
                "factor_score": round(float(p.get("factor_score", 0)), 1),
                "source": "position",
            }
            for p in report.get("positions", [])
        ]
        yoga_state.update_top10_and_positions(_top10_state, _pos_state)
        log(f"🎯 yoga_state 已更新: {len(_top10_state)} 只Top + {len(_pos_state)} 只持仓 → ai_focus.json 同步")
    else:
        # 降级：直接写 ai_focus.json
        ai_focus = {
            "date": _today(),
            "generated_at": datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            "version": "v2.0",
            "source": "stock_pipeline",
            "top10": [{"ts_code": t.get("code",""), "name": t.get("name",""), "rank": i+1,
                       "inst_score": round(float(t.get("inst_score",0)),1)}
                      for i, t in enumerate(report.get("top_picks",[])[:10])],
            "stocks": [{"ts_code": t.get("code",""), "name": t.get("name",""), "rank": i+1,
                        "score": round(float(t.get("inst_score",0)),1)}
                       for i, t in enumerate(report.get("top_picks",[])[:10])],
        }
        safe_json_save(os.path.join(TRACK_PATH, "ai_focus.json"), ai_focus)
        log(f"🎯 ai_focus.json 降级写入: {len(ai_focus['top10'])} 只")

    # 4. 控制台输出
    s = report['summary']
    log(f"📊 汇总: 收集{s['total_collected']}只, 过滤后{s['after_filter']}只, Top{s['top_picks']}只")

    print("\n📌 持仓监控:")
    for p in report['positions']:
        print(f"  {p['name']:>6}({p['code']}) score={p.get('inst_score',0):>6.1f} "
              f"grade={p.get('inst_grade','?')} flags={p.get('inst_flags',[])}")

    print("\n🎯 候选排名:")
    for i, c in enumerate(report['candidates'][:10], 1):
        print(f"  {i:>2}. {c['name']:>6}({c['code']}) score={c.get('inst_score',0):>6.1f} "
              f"grade={c.get('inst_grade','?')} src={c.get('source','')} "
              f"flags={c.get('inst_flags',[])}")

    if report['top_picks']:
        print(f"\n⭐ Top {len(report['top_picks'])} 精选:")
        for t in report['top_picks']:
            print(f"  → {t['name']}({t['code']}) {t.get('inst_score',0):+.1f}/{t.get('inst_grade','?')} "
                  f"[{t.get('source','')}]")

    # 5. 微信推送
    if push:
        title, body = format_wechat_msg(report)
        push_wechat(title, body)
        log("📱 已推送微信")

    log("✅ 选股管道完成")
    return report


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='选股策略自动化管道')
    parser.add_argument('--min-score', type=float, default=0,
                        help='最低机构评分 (默认-100，不过滤)')
    parser.add_argument('--top', type=int, default=5,
                        help='精选数量 (默认5)')
    parser.add_argument('--push', action='store_true',
                        help='推送微信日报')
    args = parser.parse_args()

    run_pipeline(
        min_score=args.min_score,
        top_n=args.top,
        push=args.push,
    )
