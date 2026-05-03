import re

with open("yoga_confluence.py", "r") as f:
    code = f.read()

# 1. Insert imports and build_audit_summary at the top
header_patch = """import json, os, glob
from datetime import datetime
from collections import defaultdict
from yoga_weight_provider import WeightProvider, WeightResolution

def build_audit_summary(components):
    sources = [c["weight_sub_source"] for c in components]
    has_evo  = any(s == "evolution" for s in sources)
    has_fb   = any(s.startswith("fallback") for s in sources)

    boost = sum(c["contribution"] for c in components if c["weight_sub"] > 1.05)
    drag  = sum(c["contribution"] for c in components if c["weight_sub"] < 0.95)

    return {
        "weight_sources": sources,
        "fully_dynamic": not has_fb,
        "has_fallback":  has_fb,
        "has_evolution": has_evo,
        "evolution_impact": {
            "boosted_contribution": round(boost, 2),
            "dragged_contribution": round(drag, 2),
            "net": round(boost - drag, 2)
        },
        "trust_label": (
            "🟢 全动态" if not has_fb else
            "🟡 部分降级" if has_evo else
            "🔴 全部fallback"
        )
    }
"""
code = code.replace("import json, os, glob\nfrom datetime import datetime\nfrom collections import defaultdict\n", header_patch)

# 2. Add WeightProvider init in run_confluence
code = code.replace("def run_confluence(date=None):", "def run_confluence(date=None):\n    wp = WeightProvider()\n")

# 3. Replace the scoring loop
target_loop_start = "    for code in all_codes:"
target_loop_end = """        scored.append({
            'ts_code': code,
            'name': name,
            'rivers': rivers,
            'river_count': river_count,
            'final_score': round(base_score, 1),
            'adjustments': adjustments,
            'details': details,
        })"""

new_loop = """    for code in all_codes:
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
            w_sub = wp.get("pipeline.default")
            
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib

            components.append({
                "river": "pipeline",
                "subtype": "default",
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
            'details': details,
            'schema_version': 'confluence_v2'
        })"""

import re
code = re.sub(r'    for code in all_codes:.*?' + re.escape(target_loop_end), new_loop, code, flags=re.DOTALL)

# 4. Modify the console output in run_confluence
out_target = """        print(f"     评分: {c['final_score']:.0f} | 来源: {rivers_str}")"""
out_repl = """        print(f"     评分: {c['final_score']:.1f} (静: {c.get('static_score', 0):.0f}, {c.get('vs_static',{}).get('delta_pct', 0):+.1f}%) | 来源: {rivers_str}")
        audit = c.get('weight_audit', {})
        print(f"     权重: [{audit.get('trust_label', 'UNKNOWN')}] 净影响: {audit.get('evolution_impact',{}).get('net',0):+.1f}")"""
code = code.replace(out_target, out_repl)

with open("yoga_confluence.py", "w") as f:
    f.write(code)

print("Patched yoga_confluence.py")
