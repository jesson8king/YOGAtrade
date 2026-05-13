#!/usr/bin/env python3
"""Fix Phase1 patch: replace self._cfg["host_hq"] with HOST_REALTIME"""
import re

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/kaipanla_client.py"
with open(fp, 'r') as f:
    content = f.read()

# Fix all host references in Phase1 methods
replacements = [
    ('self._cfg["host_hq"]', 'HOST_REALTIME'),
    ("self._cfg['host_hq']", 'HOST_REALTIME'),
    ('self._cfg.get("host_hq_sh", self._cfg["host_hq"])', 'HOST_L2_SH'),
    ('self._cfg.get("host_hq", HOST_REALTIME)', 'HOST_REALTIME'),
]

for old, new in replacements:
    if old in content:
        content = content.replace(old, new)
        print(f"  ✅ 替换: {old} → {new}")

with open(fp, 'w') as f:
    f.write(content)

# Verify syntax
import py_compile
try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ 语法检查通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")

# Quick method count verify
method_count = content.count('def get_severe_anomaly') + content.count('def get_zhaban') + \
    content.count('def get_big_retreat') + content.count('def get_about_to_limit_up') + \
    content.count('def get_lianban_distribution') + content.count('def get_money_effect') + \
    content.count('def get_limitup_performance') + content.count('def get_interval_stats') + \
    content.count('def get_hot_list')
print(f"  新方法数: {method_count}")
