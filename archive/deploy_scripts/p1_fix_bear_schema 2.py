#!/usr/bin/env python3
"""修复 P1-3 补丁1: 在 Brain prompt 的 JSON schema 中添加 bear_case/bear_score"""
import re

fpath = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_brain_v3.py'
with open(fpath, 'r', encoding='utf-8') as f:
    code = f.read()

if 'bear_case' in code:
    print("⏭️ bear_case 已存在，无需修复")
    exit(0)

# 用正则找 invalidation 那一行，不管精确格式
pattern = r'("invalidation":\s*"[^"]*")\s*\n(\s*\}\})'
match = re.search(pattern, code)
if match:
    old = match.group(0)
    indent = '      '
    new = (match.group(1) + ',\n'
           + indent + '"bear_case": "强制写出反面论点（为什么不应该买,至少2条理由）",\n'
           + indent + '"bear_score": "1到10整数(空头风险:1=极低 5=中等 8+=高风险)"\n'
           + match.group(2))
    code = code.replace(old, new, 1)
    with open(fpath, 'w', encoding='utf-8') as f:
        f.write(code)
    # 验证语法
    compile(code, fpath, 'exec')
    print("✅ bear_case/bear_score 已插入 JSON schema，语法验证通过")
else:
    print("❌ 仍然找不到 invalidation 行，请手动添加")
    # 打印附近内容帮助定位
    for i, line in enumerate(code.split('\n')):
        if 'invalidation' in line.lower():
            print(f"  第{i+1}行: {line.rstrip()}")
