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
import datetime
import argparse
from typing import List, Dict, Tuple

# 路径
BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')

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

# 尝试导入 jaeger_core 工具
try:
    from jaeger_core import safe_json_load, safe_json_save, push_wechat, log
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


def _today() -> str:
    return datetime.datetime.now().strftime('%Y%m%d')


def _normalize_code(raw: str) -> str:
    """提取6位纯数字代码"""
    s = str(raw).strip()
    if '.' in s:
        s = s.split('.')[0]
    return s.zfill(6) if s.isdigit() else ''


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
                'name': p.get('name', ''),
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
                        'name': c.get('name', ''),
                        'source': 'hunter',
                        'entry_zone': c.get('entry_zone', []),
                        'stop_loss': c.get('stop_loss', 0),
                        'target': c.get('target', 0),
                        'reason': c.get('reason', ''),
                        'scan_date': date_str,
                    })
            found_any = True

        # --- S1 TrendRider ---
        data = safe_json_load(os.path.join(TRACK_PATH, f'trend_rider_{date_str}.json'), None)
        if data and data.get('candidates'):
            for c in data['candidates']:
                code = _normalize_code(c.get('ts_code', c.get('code', '')))
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    result.append({
                        'code': code,
                        'name': c.get('name', ''),
                        'source': 'trend_rider',
                        'entry_zone': [c.get('entry_zone', [None, None])[0] or 0,
                                       c.get('entry_zone', [None, None])[1] or 0]
                                       if isinstance(c.get('entry_zone'), list) else [],
                        'stop_loss': c.get('stop_loss', 0),
                        'target': c.get('target_1', c.get('target', 0)),
                        'reason': c.get('ai_reason', c.get('reason', '')),
                        'scan_date': date_str,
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
                            'name': c.get('name', ''),
                            'source': 'dragon_return',
                            'entry_zone': [c.get('entry_price', 0), c.get('entry_price', 0)],
                            'stop_loss': c.get('stop_loss', 0),
                            'target': c.get('target1', c.get('target', 0)),
                            'reason': c.get('reason', ''),
                            'scan_date': date_str,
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
                        'name': c.get('name', ''),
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
                    })
            found_any = True

        if found_any:
            break  # 找到当天/近日数据就停

    # --- V12.6 叙事挖掘候选（从真主线板块挖掘的低位补涨） ---
    today = datetime.datetime.now().strftime('%Y%m%d')
    nr_data = safe_json_load(os.path.join(TRACK_PATH, f'narrative_candidates_{today}.json'), None)
    if nr_data and nr_data.get('candidates'):
        for c in nr_data['candidates']:
            code = _normalize_code(c.get('code', ''))
            if code and code not in seen_codes:
                seen_codes.add(code)
                result.append({
                    'code': code,
                    'name': c.get('name', ''),
                    'source': 'narrative_mining',
                    'trade_style': 'swing',
                    'sector': c.get('from_sector', ''),
                    'sector_chg': c.get('change_pct', 0),
                    'is_sector_leader': False,
                    'reason': f"叙事主线:{c.get('from_line', '')} 持续性:{c.get('sustainability', '?')}/10",
                    'scan_date': today,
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
                'name': w.get('name', ''),
                'source': w.get('source', 'watchlist'),
                'watch_price': w.get('watch_price', 0),
                'stop_loss': w.get('stop_loss', 0),
                'target': w.get('target', 0),
                'trend_score': w.get('trend_score', 0),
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
                            'name': _s.get('name', ''),
                            'source': 'global_linkage',
                            'trade_style': 'swing',
                            'reason': f"联动: {_sig.get('label','')} → {_sector}",
                        })
        if linkage_candidates:
            log(f"🌐 联动候选注入: {len(linkage_candidates)}只")
    except Exception as _e:
        log(f"⚠️ 联动候选加载失败: {_e}")

    return {
        'positions': positions,
        'candidates': candidates + linkage_candidates,
        'watchlist': watchlist,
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



def apply_narrative_prediction_bonus(stocks: List[Dict]) -> List[Dict]:
    """
    [V14.0-P] 消息预判加分：命中预判热点板块的候选股额外加分
    预判信心8-10 → +5分, 6-7 → +3分, 3-5 → +1.5分
    """
    try:
        from jaeger_news_predictor import get_prediction_sectors
        pred_sectors = get_prediction_sectors()
    except Exception:
        return stocks
    
    if not pred_sectors:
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
        suffix = '.SH' if code.startswith('6') else '.SZ'
        ts_code = code + suffix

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


def filter_and_rank(stocks: List[Dict],
                    min_score: float = 0,
                    exclude_unlock: bool = True) -> List[Dict]:
    """
    过滤 + 按评分降序排列
    """
    filtered = []
    for s in stocks:
        if s.get('inst_score', 0) < min_score:
            continue
        if exclude_unlock and s.get('score_detail', {}).get('unlock_risky'):
            continue
        filtered.append(s)

    filtered.sort(key=lambda x: x.get('inst_score', 0) * 0.5 + x.get('factor_score', 0) * 0.5, reverse=True)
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
    # 先加分（热度/蓄能），再降权（板块避雷/舆情），确保降权不被稀释
    swing_scored = apply_sector_heat_bonus(swing_scored)  # 板块热度加分
    swing_scored = apply_sentry_boost(swing_scored)       # 蓄能突破加分
    swing_scored = apply_narrative_prediction_bonus(swing_scored)  # [V14.0-P] 消息预判加分

    swing_scored = apply_theme_penalty(swing_scored)      # 板块降权（降权在加分之后）
    swing_scored = apply_sentiment_penalty(swing_scored)   # 舆情调整（负面降权最后执行）
    swing_scored = apply_narrative_adjustment(swing_scored)  # V12.6 叙事调整
    swing_ranked = filter_and_rank(swing_scored, min_score=min_score)

    # 短线池: 按板块涨幅×振幅评分（不依赖机构分）
    short_scored = score_stocks(short_pool)
    # 先加分再降权
    short_scored = apply_sector_heat_bonus(short_scored)  # 板块热度加分
    short_scored = apply_theme_penalty(short_scored)      # 板块降权
    short_scored = apply_sentiment_penalty(short_scored)   # 舆情调整
    short_scored = apply_narrative_adjustment(short_scored)  # V12.6 叙事调整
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
        'positions': positions,
        'candidates': ranked,
        'top_picks': top_picks,
    }

    return report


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
                "ts_code": (_normalize_code(t.get("code","")) + (".SH" if _normalize_code(t.get("code","")).startswith(("6","5")) else ".SZ")),  # V12.9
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
