#!/usr/bin/env python3
"""V16.0 Pipeline KPL scoring upgrade patch"""
import os, sys, py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/stock_pipeline.py"

# backup
os.system(f"cp {fp} {fp}.bak_v16")

with open(fp, "r") as f:
    content = f.read()

changes = 0

# 1. Upgrade func docstring
old_doc = '    [V15.0] 开盘啦实时数据加分\n    - 红球大单连续净流入 → +2.0\n    - L2大单主动买入占比>70% → +1.5\n    - KPL涨停池中 → +1.0'
new_doc = '    [V16.0] 开盘啦独立评分维度 kpl_score (0~100)\n    V15.0: +1~+2 微调 -> V16.0: 独立评分维度15%权重\n    红球大单净流入0~40 + 主动买占比0~30 + 涨停池0~15 + 板块净流入0~15'

if old_doc in content:
    content = content.replace(old_doc, new_doc)
    changes += 1
    print("  1. docstring upgraded")

# 2. Add sector_inflows prefetch after limitup_pool
old_prefetch_end = "                    limitup_pool.add(str(item[0]))"
new_prefetch_end = """                    limitup_pool.add(str(item[0]))
        
        # [V16.0] prefetch sector net inflow for kpl_score
        sector_inflows = {}
        try:
            sa = kpl.get_sector_anomaly()
            if sa and 'list' in sa:
                for row in sa['list']:
                    if isinstance(row, list) and len(row) > 6:
                        sector_inflows[str(row[1])] = float(row[6] or 0)
        except Exception:
            pass"""

if "sector_inflows" not in content and old_prefetch_end in content:
    content = content.replace(old_prefetch_end, new_prefetch_end, 1)
    changes += 1
    print("  2. sector_inflows prefetch added")

# 3. Replace scoring logic
old_scoring = "            kpl_adj = 0.0\n            kpl_reasons = []"
new_scoring = "            kpl_score = 0\n            kpl_reasons = []"

if old_scoring in content:
    content = content.replace(old_scoring, new_scoring)
    changes += 1
    print("  3a. kpl_adj -> kpl_score")

# Replace red ball scoring
old_rb1 = """                    if net > 0:
                        kpl_adj += 2.0
                        kpl_reasons.append(f"KPL大单净流入{round(net/10000)}万")"""
new_rb1 = """                    net_yi = net / 1e8
                    if net_yi > 5:
                        kpl_score += 40
                        kpl_reasons.append(f"红球净入{net_yi:.1f}亿(强)")
                    elif net_yi > 1:
                        kpl_score += 30
                        kpl_reasons.append(f"红球净入{net_yi:.1f}亿")
                    elif net_yi > 0:
                        kpl_score += 15
                        kpl_reasons.append(f"红球净入{net_yi:.2f}亿")"""

if old_rb1 in content:
    content = content.replace(old_rb1, new_rb1)
    changes += 1
    print("  3b. redball scoring upgraded 0~40")

# Replace active buy scoring  
old_ab = """                        if pct > 70:
                            kpl_adj += 1.5
                            kpl_reasons.append(f"主动买{pct:.0f}%")"""
new_ab = """                        if pct > 70:
                            kpl_score += 30
                            kpl_reasons.append(f"主动买{pct:.0f}%(强)")
                        elif pct > 60:
                            kpl_score += 20
                            kpl_reasons.append(f"主动买{pct:.0f}%")
                        elif pct > 50:
                            kpl_score += 10
                            kpl_reasons.append(f"主动买{pct:.0f}%")"""

if old_ab in content:
    content = content.replace(old_ab, new_ab)
    changes += 1
    print("  3c. active buy scoring upgraded 0~30")

# Replace limitup scoring
old_lt = """            if stock_id in limitup_pool:
                kpl_adj += 1.0
                kpl_reasons.append("KPL涨停池")"""
new_lt = """            if stock_id in limitup_pool:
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
                        break"""

if old_lt in content:
    content = content.replace(old_lt, new_lt)
    changes += 1
    print("  3d. limitup + sector inflow scoring added 0~15+0~15")

# Replace output block
old_out = """            if kpl_adj > 0:
                old = s.get('score', s.get('composite_score', 0))
                s['score'] = float(old or 0) + kpl_adj
                s['kpl_boost'] = kpl_adj
                s['kpl_reasons'] = kpl_reasons
                s.setdefault('adjustments', []).append(
                    f"[V15.0 KPL] +{kpl_adj:.1f} ({', '.join(kpl_reasons)})"
                )
                boosted += 1"""
new_out = """            s['kpl_score'] = kpl_score
            s['kpl_reasons'] = kpl_reasons
            if kpl_score > 0:
                s.setdefault('adjustments', []).append(
                    f"[V16.0 KPL] score={kpl_score} ({', '.join(kpl_reasons)})"
                )
                boosted += 1"""

if old_out in content:
    content = content.replace(old_out, new_out)
    changes += 1
    print("  3e. output block upgraded to kpl_score")

# 4. Upgrade sort formula
old_sort = "x.get('inst_score', 0) * 0.5 + x.get('factor_score', 0) * 0.5"
new_sort = "x.get('inst_score', 0) * 0.45 + x.get('factor_score', 0) * 0.25 + x.get('kpl_score', 0) * 0.15 + x.get('narrative_bonus', 0) * 3.0"

if old_sort in content:
    content = content.replace(old_sort, new_sort)
    changes += 1
    print("  4. sort formula: inst*0.45 + factor*0.25 + kpl*0.15 + narrative*3.0")
else:
    # try V14.3 version
    old_sort2 = "x.get('inst_score', 0) * 0.7 + x.get('factor_score', 0) * 3.0"
    if old_sort2 in content:
        content = content.replace(old_sort2, new_sort)
        changes += 1
        print("  4. sort formula upgraded from V14.3")
    else:
        print("  4. SKIP - sort formula not found")

with open(fp, "w") as f:
    f.write(content)

try:
    py_compile.compile(fp, doraise=True)
    print(f"\nSYNTAX: OK | Changes: {changes}")
except py_compile.PyCompileError as e:
    print(f"\nSYNTAX FAIL: {e}")
    # restore backup
    os.system(f"cp {fp}.bak_v16 {fp}")
    print("Restored from backup!")
