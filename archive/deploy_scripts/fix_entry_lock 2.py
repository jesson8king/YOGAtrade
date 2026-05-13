#!/usr/bin/env python3
"""Fix: Add push lock at run_narrative entry"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp, 'r') as f:
    content = f.read()

# Exact match with -> dict
old = '''def run_narrative(date_str: str = None, test_mode: bool = False) -> dict:
    """主流程：8大数据聚合 → AI推演 → 保存 → 推送"""
    ds = date_str or _today()'''

new = '''def run_narrative(date_str: str = None, test_mode: bool = False) -> dict:
    """主流程：8大数据聚合 → AI推演 → 保存 → 推送"""
    ds = date_str or _today()
    
    # [V17.3] 推送去重锁: 防止超时重试产生矛盾的双重推送
    import os as _os
    _push_lock = f"{BASE_PATH}/track/.narrative_push_lock_{ds}"
    if not test_mode and _os.path.exists(_push_lock):
        log(f"⏭ 叙事推演已推送过({ds}), 跳过重复执行(防止AI非确定性产生矛盾结果)", module=MODULE)
        return {}'''

if old in content:
    content = content.replace(old, new)
    with open(fp, 'w') as f:
        f.write(content)
    print("  ✅ run_narrative 入口添加push lock检查")
else:
    print("  ⚠️ 未找到精确匹配")

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")
