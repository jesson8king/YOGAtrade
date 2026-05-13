#!/usr/bin/env python3
"""Fix narrative_engine.py syntax: the AK涨停池 block indentation"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"

with open(fp, 'r') as f:
    lines = f.readlines()

# Strategy: The original AK code was at base indent (4 spaces inside function).
# We wrapped it in "if not _kpl_zt_ok:" which adds one level.
# But the original code's indentation was NOT adjusted.
# Solution: Find the "if not _kpl_zt_ok:" line, then re-indent 
# the entire original AK block by adding 4 more spaces.

# Find the critical zone
start_idx = None
end_idx = None
for i, line in enumerate(lines):
    if 'if not _kpl_zt_ok:' in line and '涨停池' not in line:
        start_idx = i
    # The zone ends at the "跌停池" comment (original separate section)
    if start_idx and '跌停池' in line and 'AKShare' not in line:
        end_idx = i
        break

if start_idx is None:
    print("  ⚠️ 找不到 _kpl_zt_ok 块")
else:
    print(f"  找到 AK涨停池块: 行 {start_idx+1} ~ {end_idx+1 if end_idx else '?'}")
    
    # The simplest fix: wrap the entire AK block differently.
    # Instead of trying to re-indent 50+ lines, replace the AK block wrapper.
    
    # Read the full content as string
    with open(fp, 'r') as f:
        content = f.read()
    
    # The problem is the original AK code was at 4-space indent.
    # After wrapping in "if not _kpl_zt_ok: try:", it needs 12-space indent.
    # But re-indenting 50 lines is error-prone.
    
    # Better approach: Keep the wrapper simple and just gate it at entry
    # Replace the complex wrapper with a simple skip-if-done pattern
    
    old_wrapper = """    if not _kpl_zt_ok:
        # 涨停池（增强版）— 原有AKShare逻辑
        try:
            df_zt = ak.stock_zt_pool_em(date=date_str)
            if df_zt is not None and not df_zt.empty:
            result['limit_up_count'] = len(df_zt)"""
    
    # Use the "goto next section" pattern instead
    new_wrapper = """    if _kpl_zt_ok:
        log("  ✅ [KPL] 涨停数据已获取，跳过AKShare", module=MODULE)
    elif HAS_AK:
      try:
        df_zt = ak.stock_zt_pool_em(date=date_str)
        if df_zt is not None and not df_zt.empty:
            result['limit_up_count'] = len(df_zt)"""
    
    if old_wrapper in content:
        content = content.replace(old_wrapper, new_wrapper)
        print("  ✅ 替换方案1成功")
    else:
        # Try without the extra indent on "if df_zt"
        old2 = """    if not _kpl_zt_ok and HAS_AK:
      # 涨停池（增强版）— 原有AKShare逻辑
      try:
        df_zt = ak.stock_zt_pool_em(date=date_str)
        if df_zt is not None and not df_zt.empty:
            result['limit_up_count'] = len(df_zt)"""
        
        new2 = """    if _kpl_zt_ok:
        log("  ✅ [KPL] 涨停数据已获取，跳过AKShare", module=MODULE)
    elif HAS_AK:
      try:
        df_zt = ak.stock_zt_pool_em(date=date_str)
        if df_zt is not None and not df_zt.empty:
            result['limit_up_count'] = len(df_zt)"""
        
        if old2 in content:
            content = content.replace(old2, new2)
            print("  ✅ 替换方案2成功")
        else:
            print("  ❌ 未找到匹配，打印问题行附近内容:")
            for i, line in enumerate(lines[start_idx:start_idx+8], start_idx+1):
                print(f"    L{i}: {repr(line.rstrip())}")
    
    # Also fix: the except/time.sleep for the AK涨停池 try block
    # The original except was indented at 4 spaces, now it needs to match
    # the new try at 6 spaces
    content = content.replace(
        "    except Exception as e:\n        log(f\"  ⚠️ 涨停池: {e}\", module=MODULE)\n\n    # 跌停池",
        "      except Exception as e:\n        log(f\"  ⚠️ 涨停池: {e}\", module=MODULE)\n\n    # 跌停池"
    )
    
    # Fix the time.sleep in the AK block too
    content = content.replace(
        "        time.sleep(0.3)\n    except Exception as e:\n        log(f\"  ⚠️ 涨停池:",
        "        time.sleep(0.3)\n      except Exception as e:\n        log(f\"  ⚠️ 涨停池:"
    )

    with open(fp, 'w') as f:
        f.write(content)

# Verify syntax
try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ jaeger_narrative_engine.py 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")
    # Show the problematic area
    with open(fp, 'r') as f:
        lines = f.readlines()
    # Extract line number from error
    import re
    m = re.search(r'line (\d+)', str(e))
    if m:
        ln = int(m.group(1))
        print(f"  问题区域 (行{ln-3}~{ln+3}):")
        for i in range(max(0,ln-4), min(len(lines),ln+4)):
            marker = " >>>" if i == ln-1 else "    "
            print(f"  {marker} L{i+1}: {lines[i].rstrip()}")
