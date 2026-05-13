#!/usr/bin/env python3
"""
yoga_confluence.py — YOGA V22 三河汇流引擎
合并三条独立信号源, 交叉验证, 输出精选候选给Brain

河流1: pattern_candidates (模式扫描)
河流2: shadow_signal (龙虎榜跟单)
河流3: pipeline_report / brain_evening (原管线)

输出: confluence_candidates_{date}.json → 供Brain精评
调度: 每交易日 18:00
"""

import json, os, glob
from datetime import datetime
from collections import defaultdict
from yoga_weight_provider import WeightProvider, WeightResolution

def build_audit_summary(components):
    sources = [c["weight_sub_source"] for c in components]
    has_evo  = any(s == "evolution" for s in sources)
    has_static = any(s == "static_neutral" for s in sources)
    has_fb   = any(s.startswith("fallback") for s in sources)

    boost = sum(c["contribution"] for c in components if c["weight_sub"] > 1.05)
    drag  = sum(c["contribution"] for c in components if c["weight_sub"] < 0.95)

    return {
        "weight_sources": sources,
        "fully_dynamic": not has_fb and not has_static,
        "no_fallback": not has_fb,
        "has_fallback":  has_fb,
        "has_static_neutral": has_static,
        "has_evolution": has_evo,
        "evolution_impact": {
            "boosted_contribution": round(boost, 2),
            "dragged_contribution": round(drag, 2),
            "net": round(boost - drag, 2)
        },
        "trust_label": (
            "🟢 全动态" if not has_fb and not has_static else
            "🟢 无fallback" if not has_fb else
            "🟡 部分降级" if has_evo else
            "🔴 全部fallback"
        )
    }

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')

# 候选质量门槛 (模式扫描分 ≥ 此值才进入河流1)
PATTERN_THRESHOLD = 350  # 通常需要至少命中2个模式
MIN_ACTIVE_RIVER_COUNT = 2
MAX_ACTIVE_CANDIDATES = 8
MAX_RESEARCH_CANDIDATES = 20


def load_river1_patterns(date):
    """河流1: 模式扫描候选"""
    path = os.path.join(TRACK, f'pattern_candidates_{date}.json')
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = json.load(f)

    result = {}
    for c in data.get('candidates', []):
        # 只取高分候选 (阈值过滤)
        if c['pattern_score'] >= PATTERN_THRESHOLD:
            result[c['ts_code']] = {
                'source': 'pattern_scan',
                'name': c['name'],
                'close': c['close'],
                'pattern_score': c['pattern_score'],
                'matched_patterns': c['matched_patterns'],
                'details': c.get('details', {}),
            }
    return result


def load_river2_shadow(date):
    """河流2: 龙虎榜跟单"""
    path = os.path.join(TRACK, f'shadow_signal_{date}.json')
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = json.load(f)

    result = {}
    for s in data.get('signals', []):
        code = s['ts_code']
        result[code] = {
            'source': 'shadow_trade',
            'name': s.get('name', code),
            'seats': s.get('seats', []),
            'total_net_buy': s.get('total_net_buy', 0),
            'seat_score': s.get('seat_score', 0),
        }
    # 也加入 all_matches (即使没通过技术面过滤的)
    for m in data.get('all_matches', []):
        code = m['ts_code']
        if code not in result:
            result[code] = {
                'source': 'shadow_trade',
                'name': code,
                'seats': [{'alias': m['alias'], 'tier': m['tier']}],
                'total_net_buy': m.get('net_buy', 0),
                'seat_score': {'S': 50, 'A': 30, 'B': 15}.get(m['tier'], 5),
            }
    return result


def load_river3_pipeline(date):
    """河流3: 原管线 (Pipeline Top18, 23:10已生成)
    
    注意: 汇合引擎在23:12执行, pipeline_report在23:10已生成,
    但brain_evening在23:30才生成, 所以必须从pipeline_report读取。
    """
    result = {}
    pipeline_file = os.path.join(TRACK, f'pipeline_report_{date}.json')
    if not os.path.exists(pipeline_file):
        return result
    
    with open(pipeline_file) as f:
        pipeline = json.load(f)
    
    for p in pipeline.get('top_picks', []):
        code = p.get('code', '')
        if not code:
            continue
        # 补全 ts_code 格式
        if '.' not in code:
            suffix = '.SH' if code.startswith(('6', '5')) else '.SZ'
            ts_code = code + suffix
        else:
            ts_code = code
        
        result[ts_code] = {
            'source': 'pipeline',
            'name': p.get('name', code),
            'inst_score': p.get('inst_score', 0),
            'factor_score': p.get('factor_score', 0),
            'factor_signal': p.get('factor_signal', ''),
            'source_strategy': p.get('source', ''),
            'theory_summary': p.get('theory_summary', ''),
        }
    return result


def _load_hot_sectors():
    """加载当日热门板块名称列表 (from yoga_state.json + sector_rotation)"""
    hot_names = set()
    # 1. yoga_state.json 中的 hot_sectors (字符串列表)
    state_path = os.path.join(TRACK, 'yoga_state.json')
    if os.path.exists(state_path):
        try:
            with open(state_path) as f:
                state = json.load(f)
            for s in state.get('intel', {}).get('hot_sectors', []):
                if isinstance(s, str):
                    hot_names.add(s)
                elif isinstance(s, dict):
                    hot_names.add(s.get('name', ''))
        except Exception:
            pass
    # 2. sector_rotation 中的 hot_sectors Top5
    today = datetime.now().strftime('%Y%m%d')
    rot_path = os.path.join(TRACK, f'sector_rotation_{today}.json')
    if os.path.exists(rot_path):
        try:
            with open(rot_path) as f:
                rot = json.load(f)
            for s in rot.get('hot_sectors', [])[:5]:
                if isinstance(s, dict):
                    hot_names.add(s.get('name', ''))
        except Exception:
            pass
    return hot_names


def _check_hot_sector_match(code, name, hot_sectors, r3_details):
    """检查候选是否属于当日热门板块 (通过pipeline的theory_summary关键词匹配)"""
    if not hot_sectors:
        return False
    # 方法1: pipeline中的theory_summary包含热门板块关键词
    theory = r3_details.get('pipeline', {}).get('theory_summary', '')
    source_strategy = r3_details.get('pipeline', {}).get('source_strategy', '')
    check_text = f"{theory} {source_strategy} {name}"
    for sector in hot_sectors:
        if sector and sector in check_text:
            return True
    # 方法2: pattern details中的信息
    pattern_details = r3_details.get('pattern', {}).get('details', {})
    for sector in hot_sectors:
        if sector and sector in str(pattern_details):
            return True
    return False


def _active_reject_reasons(candidate):
    """Return reasons that block a scored item from active confluence use."""
    reasons = []
    if int(candidate.get('river_count', 0) or 0) < MIN_ACTIVE_RIVER_COUNT:
        reasons.append('single_river')
    weight_audit = candidate.get('weight_audit', {})
    if isinstance(weight_audit, dict) and weight_audit.get('has_fallback'):
        reasons.append('fallback_weight')
    return reasons


def run_confluence(date=None):
    wp = WeightProvider()

    """三河汇流主流程"""
    if not date:
        date = datetime.now().strftime('%Y%m%d')

    print(f"\n{'='*55}")
    print(f"  🌊 YOGA V22.2 三河汇流引擎 — {date}")
    print(f"{'='*55}\n")

    # 加载三条河流
    r1 = load_river1_patterns(date)
    r2 = load_river2_shadow(date)
    r3 = load_river3_pipeline(date)

    print(f"  河流1 (模式扫描):   {len(r1)} 只 (≥{PATTERN_THRESHOLD}分)")
    print(f"  河流2 (龙虎榜):     {len(r2)} 只")
    print(f"  河流3 (Brain管线):  {len(r3)} 只")

    # 加载热门板块 (V22.2)
    hot_sectors = _load_hot_sectors()
    if hot_sectors:
        print(f"  🔥 当日热门板块:    {', '.join(list(hot_sectors)[:5])}")

    # [V25.1] 加载概念映射
    concept_info = {}  # code → {count, aligned, top_concepts}
    try:
        from kpl_concept_map import get_concept_map
        cmap = get_concept_map()
        if cmap.loaded:
            all_candidates = set(list(r1.keys()) + list(r2.keys()) + list(r3.keys()))
            for code in all_candidates:
                stock_code = code.split('.')[0] if '.' in code else code
                concepts = cmap.get_stock_concepts(stock_code)
                cc = len(concepts)
                # 检查概念是否与热门板块对齐
                aligned = False
                concept_names = [c.get('name', c) if isinstance(c, dict) else str(c) for c in concepts]
                for cn in concept_names:
                    for hs in hot_sectors:
                        if hs and (hs in cn or cn in hs):
                            aligned = True
                            break
                    if aligned:
                        break
                concept_info[code] = {
                    'count': cc,
                    'aligned': aligned,
                    'top_concepts': concept_names[:3],
                }
            print(f"  🔬 概念映射:       {len(concept_info)} 只已索引")
    except Exception as e:
        print(f"  ⚠️ 概念映射加载失败: {e}")

    # 合并所有出现过的股票
    all_codes = set(list(r1.keys()) + list(r2.keys()) + list(r3.keys()))
    print(f"  合并去重:           {len(all_codes)} 只")

    # 评分
    scored = []
    for code in all_codes:
        if code.startswith(('688', '8', '4')):
            continue

        rivers = []
        components = []
        adjustments = []
        details = {}
        static_base_score = 0
        dynamic_base_score = 0

        # 河流1: 模式扫描
        if code in r1:
            rivers.append('pattern_scan')
            ps = r1[code]['pattern_score']
            raw_score = min(40, ps / 10)
            if '缩量回踩均线' in r1[code].get('matched_patterns', []):
                raw_score += 10
                adjustments.append('+10 冠军策略')
                
            w_top = wp.get("pattern_scanner")
            # We map pattern subtype from matched_patterns or use default
            pats = r1[code].get('matched_patterns', [])
            subtype = pats[0] if pats else "default"
            w_sub = wp.get(f"pattern.{subtype}")
            
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib
            
            components.append({
                "river": "pattern",
                "subtype": subtype,
                "raw_score": raw_score,
                "weight_top": w_top.value,
                "weight_sub": w_sub.value,
                "weight_top_source": w_top.source,
                "weight_sub_source": w_sub.source,
                "contribution": contrib,
                "note": w_sub.reason
            })
            details['pattern'] = r1[code]

        # 河流2: 龙虎榜
        if code in r2:
            rivers.append('shadow_trade')
            seat_score = r2[code].get('seat_score', 0)
            raw_score = min(40, seat_score)
            
            seats = r2[code].get('seats', [])
            if any(s.get('tier') == 'S' for s in seats):
                raw_score += 15
                adjustments.append('+15 S级席位')

            w_top = wp.get("shadow_trade")
            # Usually shadow details might have subtype
            subtype = "dark_inflow" # Hardcoded proxy or extract
            w_sub = wp.get(f"shadow.{subtype}")
            
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib
            
            components.append({
                "river": "shadow",
                "subtype": subtype,
                "raw_score": raw_score,
                "weight_top": w_top.value,
                "weight_sub": w_sub.value,
                "weight_top_source": w_top.source,
                "weight_sub_source": w_sub.source,
                "contribution": contrib,
                "note": w_sub.reason
            })
            details['shadow'] = r2[code]

        # 河流3: Pipeline管线
        if code in r3:
            rivers.append('pipeline')
            inst = r3[code].get('inst_score', 0)
            factor = r3[code].get('factor_score', 0)
            raw_score = min(30, inst / 3) + min(15, factor / 3)
            
            if inst >= 60:
                raw_score += 10
                adjustments.append(f'+10 Pipeline inst={inst:.0f}')

            w_top = wp.get("pipeline")
            source_strategy = r3[code].get('source_strategy', '')
            w_sub = wp.get(source_strategy) if source_strategy else wp.get("pipeline.default")
            
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib

            components.append({
                "river": "pipeline",
                "subtype": source_strategy or "default",
                "raw_score": raw_score,
                "weight_top": w_top.value,
                "weight_sub": w_sub.value,
                "weight_top_source": w_top.source,
                "weight_sub_source": w_sub.source,
                "contribution": contrib,
                "note": w_sub.reason
            })
            details['pipeline'] = r3[code]

        river_count = len(rivers)
        resonance_bonus_x = 1.0
        if river_count >= 2:
            resonance_bonus_x = 1 + (river_count - 1) * 0.25 # Equivalent to the previous logic of adding cross_bonus, but as a multiplier logic
            adjustments.append(f'x{resonance_bonus_x} {river_count}河共振')
            
        # V22.2: 热门板块加分
        name = (r1.get(code, {}).get('name') or
                r2.get(code, {}).get('name') or
                r3.get(code, {}).get('name') or code)
        sector_bonus = 0
        if _check_hot_sector_match(code, name, hot_sectors, details):
            sector_bonus = 8
            adjustments.append('+8 热门板块')

        concept_count = concept_info.get(code, {}).get('count', -1)
        concept_aligned = concept_info.get(code, {}).get('aligned', False)
        concept_bonus = 0
        if concept_count >= 0:
            if 3 <= concept_count <= 8 and concept_aligned:
                concept_bonus = 10
                adjustments.append(f'+10 精准概念({concept_count})对齐热门')
            elif 3 <= concept_count <= 8:
                concept_bonus = 5
                adjustments.append(f'+5 精准概念({concept_count})')
            elif concept_count >= 15:
                concept_bonus = -3
                adjustments.append(f'-3 概念泛滥({concept_count})')

        # V22.2 original math translated:
        # Before: final = base_score + (river_count-1)*25 + sector + concept
        # Now: final = dynamic_base_score * resonance_bonus_x + sector + concept

        # [V32] L2 资金背离审计 (D+3 旁路模式)
        # tracker 在 sentry 中维护, 汇流阶段可能需要 mock 或从 state 加载
        # 这里先预留逻辑，打印审计日志
        try:
            from yoga_l2_divergence import evaluate_for_sentry, confluence_risk_multiplier
            # 在汇流离线模式下，我们可能没有实时 tracker，此处作为后续扩展接口
            # mult = confluence_risk_multiplier(evaluate_for_sentry(None, code)) 
            # final_score *= mult 
        except Exception:
            pass

        # Wait, the user's design states: base = sum(contributions) * resonance_bonus. final_score = base + sector_bonus
        # I'll stick to that. We also want to compute static_final_score for the vs_static metric.
        static_final_score = static_base_score + ((river_count - 1) * 25 if river_count >= 2 else 0) + sector_bonus + concept_bonus
        
        dynamic_base = dynamic_base_score * resonance_bonus_x
        final_score = dynamic_base + sector_bonus + concept_bonus

        weight_audit = build_audit_summary(components)
        delta = final_score - static_final_score

        scored.append({
            'ts_code': code,
            'name': name,
            'rivers': rivers,
            'river_count': river_count,
            'final_score': round(final_score, 1),
            'static_score': round(static_final_score, 1),
            'base_score': round(dynamic_base_score, 1),
            'resonance_bonus_x': resonance_bonus_x,
            'components': components,
            'weight_audit': weight_audit,
            'vs_static': {
                "static_score": round(static_final_score, 1),
                "delta": round(delta, 1),
                "delta_pct": round(delta / static_final_score * 100, 1) if static_final_score > 0 else 0.0
            },
            'adjustments': adjustments,
            'v32_audit': {
                'prefilter_score': details.get('pipeline', {}).get('prefilter_score'),
                'prefilter_status': details.get('pipeline', {}).get('prefilter_status', ''),
                'lupm_score': details.get('pipeline', {}).get('lupm_score'),
                'lupm_data_quality': details.get('pipeline', {}).get('lupm_data_quality'),
                'l2_risk_label': details.get('pipeline', {}).get('l2_risk_label', ''),
                'l2_veto': bool(details.get('pipeline', {}).get('l2_veto', False)),
                'source': details.get('pipeline', {}).get('source', ''),
                'trade_style': details.get('pipeline', {}).get('trade_style', ''),
            },
            'details': details,
            'schema_version': 'confluence_v2'
        })

    # 排序
    scored.sort(key=lambda x: (-x['river_count'], -x['final_score']))

    active_candidates = []
    research_candidates = []
    blocked_summary = defaultdict(int)
    for item in scored:
        reject_reasons = _active_reject_reasons(item)
        item['eligibility'] = {
            'active': not reject_reasons,
            'reject_reasons': reject_reasons,
        }
        if reject_reasons:
            for reason in reject_reasons:
                blocked_summary[reason] += 1
            research_candidates.append(item)
        else:
            active_candidates.append(item)

    # Active confluence is a verified multi-source signal, never a score fallback.
    top = active_candidates[:MAX_ACTIVE_CANDIDATES]
    research_top = research_candidates[:MAX_RESEARCH_CANDIDATES]
    selection_mode = 'strict_multi_river_no_fallback'
    mode_label = '严格多河无fallback'
    print(f"\n  {'='*55}")
    print(f"  📋 汇合候选 ({len(top)}只, {mode_label}) → 送往 Brain 精评")
    print(f"  {'='*55}\n")
    if blocked_summary:
        blocked_text = ', '.join(f"{k}={v}" for k, v in sorted(blocked_summary.items()))
        print(f"  研究池阻断: {blocked_text}")
    if not top:
        print("  无合格多河无fallback候选, Brain应回退到原Pipeline")

    for i, c in enumerate(top, 1):
        rc = c['river_count']
        emoji = '⚡' * rc if rc >= 2 else '📊'
        rivers_str = ' + '.join(c['rivers'])
        adj_str = ' | '.join(c['adjustments']) if c['adjustments'] else ''

        print(f"  {i}. {emoji} {c['name']:8s} ({c['ts_code']})")
        print(f"     评分: {c['final_score']:.1f} (静: {c.get('static_score', 0):.0f}, {c.get('vs_static',{}).get('delta_pct', 0):+.1f}%) | 来源: {rivers_str}")
        audit = c.get('weight_audit', {})
        print(f"     权重: [{audit.get('trust_label', 'UNKNOWN')}] 净影响: {audit.get('evolution_impact',{}).get('net',0):+.1f}")
        if adj_str:
            print(f"     加分: {adj_str}")

        # 打印关键详情
        if 'pattern' in c['details']:
            patterns = c['details']['pattern'].get('matched_patterns', [])
            pat_str = ' + '.join(patterns)
            print(f"     模式: {pat_str}")
        if 'shadow' in c['details']:
            seats = c['details']['shadow'].get('seats', [])
            if seats:
                seat_str = ', '.join([f"{s.get('alias','')}({s.get('tier','')})" for s in seats[:3]])
                print(f"     席位: {seat_str}")
        if 'brain' in c['details']:
            b = c['details']['brain']
            print(f"     Brain: {b.get('action')} conf={b.get('confidence')} ({b.get('engine','')})")
        print()

    # 保存
    output = {
        'date': date,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'selection_mode': selection_mode,  # V22.2: 标记筛选模式
        'active_policy': {
            'min_river_count': MIN_ACTIVE_RIVER_COUNT,
            'allow_fallback_weight': False,
            'max_candidates': MAX_ACTIVE_CANDIDATES,
            'usage': 'active candidates are eligible for Brain; research_candidates are audit-only',
        },
        'rivers': {
            'pattern_scan': len(r1),
            'shadow_trade': len(r2),
            'brain_pipeline': len(r3),
        },
        'hot_sectors': list(hot_sectors),  # V22.2
        'total_merged': len(all_codes),
        'candidates': top,
        'research_candidates': research_top,
        'blocked_summary': dict(blocked_summary),
        'active_count': len(top),
        'research_count': len(research_candidates),
        'all_scored_count': len(scored),
    }
    out_path = os.path.join(TRACK, f'confluence_{date}.json')
    with open(out_path, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2, default=str)

    # 维护 today 别名，供下游固定路径消费（datasource_doctor / brain fallback）
    # 采用同目录原子替换，避免消费者读到半文件。
    today_alias = os.path.join(TRACK, 'confluence_today.json')
    alias_tmp = today_alias + '.tmp'
    with open(alias_tmp, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2, default=str)
    os.replace(alias_tmp, today_alias)

    print(f"  💾 {out_path}")
    print(f"  🔁 {today_alias}")

    return output


if __name__ == '__main__':
    import sys
    run_confluence(sys.argv[1] if len(sys.argv) > 1 else None)
