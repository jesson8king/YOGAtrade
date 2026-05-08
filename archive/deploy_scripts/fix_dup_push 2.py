#!/usr/bin/env python3
"""
Fix: 叙事引擎重复推送 — 添加推送去重锁
问题: AI超时前已推送 → scheduler kill后重试 → 再次推送不同结果
解决: 推送前写入lock文件, 重试时检查lock是否已存在
"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp, 'r') as f:
    content = f.read()

# 1. 在 run_narrative 开头添加 lock 检查
old_run_start = """def run_narrative(date_str: str = None, test_mode: bool = False):
    \"\"\"主入口: 市场叙事推演 V2.0\"\"\""""

new_run_start = """def run_narrative(date_str: str = None, test_mode: bool = False):
    \"\"\"主入口: 市场叙事推演 V2.0\"\"\"
    # [V17.3] 推送去重锁: 防止超时重试导致重复推送不同结果
    import os as _os
    _ds_for_lock = date_str or datetime.datetime.now().strftime('%Y%m%d')
    _push_lock = f"{BASE_PATH}/track/.narrative_push_lock_{_ds_for_lock}"
    if not test_mode and _os.path.exists(_push_lock):
        log(f"⏭ 叙事推演已推送过({_ds_for_lock}), 跳过重复执行", module=MODULE)
        return"""

if old_run_start in content:
    content = content.replace(old_run_start, new_run_start)
    print("  ✅ 1/2: run_narrative 入口添加lock检查")
else:
    print("  ⚠️ 1/2: 入口标记未找到")

# 2. 在 push_wechat 调用前写入 lock
old_push = """        push_wechat(f"🧩 市场叙事V2 | {ds}", push_text)"""

new_push = """        # [V17.3] 写入推送锁(防止超时重试导致重复推送)
        _lock_path = f"{BASE_PATH}/track/.narrative_push_lock_{ds}"
        with open(_lock_path, 'w') as _lf:
            _lf.write(datetime.datetime.now().strftime('%H:%M:%S'))
        push_wechat(f"🧩 市场叙事V2 | {ds}", push_text)"""

if old_push in content:
    content = content.replace(old_push, new_push)
    print("  ✅ 2/2: push前写入lock文件")
else:
    # Try different emoji encoding
    for push_line in content.split('\n'):
        if '市场叙事V2' in push_line and 'push_wechat' in push_line:
            old_exact = push_line.rstrip()
            indent = len(push_line) - len(push_line.lstrip())
            pad = ' ' * indent
            new_exact = (f"{pad}# [V17.3] 写入推送锁(防止超时重试导致重复推送)\n"
                       f"{pad}_lock_path = f\"{{BASE_PATH}}/track/.narrative_push_lock_{{ds}}\"\n"
                       f"{pad}with open(_lock_path, 'w') as _lf:\n"
                       f"{pad}    _lf.write(datetime.datetime.now().strftime('%H:%M:%S'))\n"
                       f"{old_exact}")
            content = content.replace(old_exact, new_exact, 1)
            print("  ✅ 2/2: push前写入lock文件(encoding workaround)")
            break
    else:
        print("  ⚠️ 2/2: push_wechat标记未找到")

with open(fp, 'w') as f:
    f.write(content)

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")
