#!/usr/bin/env python3
"""A6: inject涨停原因词频 into narrative prompt + restart services"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp, 'r') as f:
    content = f.read()

# Insert涨停原因词频 BEFORE the existing 涨跌停数据 section
old_marker = """    sections.append(f\"\"\"## 涨跌停数据
- 涨停家数: {limit_data.get('limit_up_count', '?')}"""

new_marker = """    # [V17.3] 涨停原因词频 — 主线判断最直接的硬证据
    if limit_data.get('top_reasons'):
        reason_lines = []
        for reason, count in limit_data['top_reasons'][:10]:
            reason_lines.append(f"  {reason}: {count}只涨停")
        sections.append(
            "## 🔥 涨停原因词频（主线判断最直接的硬证据）\\n"
            "说明: 涨停原因频次最高的=资金最认可的方向，直接决定今日主线\\n"
            + '\\n'.join(reason_lines)
        )

    sections.append(f\"\"\"## 涨跌停数据
- 涨停家数: {limit_data.get('limit_up_count', '?')}"""

if 'top_reasons' not in content.split('build_narrative_prompt')[1] if 'build_narrative_prompt' in content else '':
    if old_marker in content:
        content = content.replace(old_marker, new_marker)
        with open(fp, 'w') as f:
            f.write(content)
        print("  ✅ A6: 涨停原因词频注入 build_narrative_prompt")
    else:
        print("  ⚠️ A6: 标记未匹配")
else:
    print("  ⏭ A6: 已包含涨停原因词频")

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")
