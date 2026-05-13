#!/usr/bin/env python3
"""
Final fix: narrative_engine.py AK block gating
Strategy: Instead of wrapping the original AK code (which breaks indentation),
use a simple "if kpl_done: goto return" pattern at the very end.
"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp, 'r') as f:
    content = f.read()

# Strategy: The KPL code block is already prepended before "if not HAS_AK: return".
# We just need to SKIP the AK涨停池 and AK炸板池 when KPL succeeded.
#
# Current structure after patch:
#   [KPL涨停代码]  ← already added, sets _kpl_zt_ok = True
#   [KPL炸板代码]  ← already added, sets _kpl_zb_ok = True  
#   if not HAS_AK: return result
#   [AK涨停池 try/except]  ← NEEDS TO BE GATED
#   [AK跌停池 try/except]  ← KEEP AS-IS (KPL无替代)
#   [AK炸板池 try/except]  ← NEEDS TO BE GATED
#   return result
#
# Fix: Replace "if not HAS_AK: return result" with proper gating

# Step 1: Remove the bad wrappers from first attempt
# The problematic wrappers we need to remove:
bad1 = """    if _kpl_zt_ok:
        pass  # KPL已获取涨停数据，跳过AK涨停池
    elif HAS_AK:
        pass  # 进入下面的AK原有逻辑

    if not _kpl_zt_ok:
        # 涨停池（增强版）— 原有AKShare逻辑
        try:
            df_zt = ak.stock_zt_pool_em(date=date_str)"""

if bad1 in content:
    content = content.replace(bad1, """    # 涨停池（增强版）— AKShare路径 (KPL已获取时跳过)
    if not _kpl_zt_ok and HAS_AK:
     try:
        df_zt = ak.stock_zt_pool_em(date=date_str)""")
    print("  ✅ Fix1: 涨停池wrapper简化")

# Remove the second bad wrapper  
bad2_marker = "    if _kpl_zb_ok:\n        pass  # KPL已获取炸板数据\n    elif HAS_AK:\n      try:\n        df_zb"
if bad2_marker in content:
    content = content.replace(
        "    if _kpl_zb_ok:\n        pass  # KPL已获取炸板数据\n    elif HAS_AK:\n      try:\n        df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)",
        "    if not _kpl_zb_ok and HAS_AK:\n     try:\n        df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)"
    )
    print("  ✅ Fix2: 炸板池wrapper简化")

# Check if the old wrappers still there
if "if not _kpl_zt_ok:" in content:
    # Remove it
    content = content.replace(
        "    if not _kpl_zt_ok:\n        # 涨停池（增强版）— 原有AKShare逻辑\n        try:\n            df_zt",
        "    # 涨停池（增强版）— AKShare路径 (KPL已获取时跳过)\n    if not _kpl_zt_ok and HAS_AK:\n     try:\n        df_zt"
    )

# Also need to remove the "if not HAS_AK: return" that's now redundant
# because we gate each section independently
old_gate = """    if not _kpl_zt_ok and not HAS_AK:
        return result
    
    if _kpl_zt_ok:
        pass  # KPL已获取涨停数据，跳过AK涨停池
    elif HAS_AK:
        pass  # 进入下面的AK原有逻辑"""
if old_gate in content:
    content = content.replace(old_gate, "")
    print("  ✅ Fix3: 移除冗余gate")

with open(fp, 'w') as f:
    f.write(content)

# Now the real problem: the AK try/except blocks have 4-space indent (original level),
# but we're wrapping them in "if not _kpl_zt_ok and HAS_AK:" which needs them to be 
# indented MORE. 
#
# FINAL SOLUTION: Use "if _kpl_zt_ok: pass" BEFORE each AK block, so the AK block
# stays at its original indent level inside a simple else clause. Actually, even simpler:
# Just add "if _kpl_zt_ok: return result" right after the KPL block, BEFORE the
# "if not HAS_AK: return result" check. Then the AK block will never be reached
# if KPL succeeded.
#
# Wait, we can't return early because we still need the 跌停池 from AK.
#
# TRULY FINAL SOLUTION: Put the KPL gating INSIDE each AK try block as the first line.

with open(fp, 'r') as f:
    content = f.read()

# Remove all our wrappers and use inline gating instead
# Pattern: inside the try block, right after the AK call, add "if _kpl_zt_ok: raise StopIteration"
# Actually, simplest: don't wrap at all. Just check at the TOP of each AK section.

# Remove wrapper from涨停池
content = content.replace(
    "    if not _kpl_zt_ok and HAS_AK:\n     try:\n        df_zt",
    "    # 涨停池（增强版）\n    try:\n        df_zt = None\n        if not _kpl_zt_ok and HAS_AK:\n            df_zt"
)

# Remove wrapper from炸板池  
content = content.replace(
    "    if not _kpl_zb_ok and HAS_AK:\n     try:\n        df_zb",
    "    # V2.0 炸板池\n    try:\n        df_zb = None\n        if not _kpl_zb_ok and HAS_AK:\n            df_zb"
)

# Also ensure "if not HAS_AK: return result" is preserved for early exit
# when neither KPL nor AK is available

with open(fp, 'w') as f:
    f.write(content)

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ jaeger_narrative_engine.py 语法通过!")
except py_compile.PyCompileError as e:
    print(f"  ❌ 仍有错误: {e}")
    import re
    m = re.search(r'line (\d+)', str(e))
    if m:
        ln = int(m.group(1))
        with open(fp, 'r') as f:
            lines = f.readlines()
        for i in range(max(0,ln-3), min(len(lines),ln+3)):
            marker = ">>>" if i == ln-1 else "   "
            print(f"  {marker} L{i+1}: {repr(lines[i].rstrip())}")
