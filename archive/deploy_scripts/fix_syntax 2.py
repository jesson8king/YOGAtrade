#!/usr/bin/env python3
"""Fix syntax errors in kaipanla_client.py and jaeger_narrative_engine.py"""
import re

# Fix 1: kaipanla_client.py — get_global_indices 缩进
fp1 = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/kaipanla_client.py"
with open(fp1, 'r') as f:
    c1 = f.read()

# The issue: method was inserted with 8-space indent (inside another method)
# It should be 4-space indent (class method level)
old_global = '''        def get_global_indices(self) -> Optional[dict]:
        """
        [V17.3] 全球指数(美股/港股/欧洲/大宗商品)
        返回: 全球主要指数实时数据
        """
        return self._request(
            HOST_REALTIME,
            {"a": "GlobalCommon", "c": "GlobalIndex",
             "View": "1,2,3,4,5,6", "PhoneOSNew": "1"},
            cache_key="global_indices",
            cache_ttl=300
        )'''

new_global = '''    def get_global_indices(self) -> Optional[dict]:
        """
        [V17.3] 全球指数(美股/港股/欧洲/大宗商品)
        返回: 全球主要指数实时数据
        """
        return self._request(
            HOST_REALTIME,
            {"a": "GlobalCommon", "c": "GlobalIndex",
             "View": "1,2,3,4,5,6", "PhoneOSNew": "1"},
            cache_key="global_indices",
            cache_ttl=300
        )'''

if old_global in c1:
    c1 = c1.replace(old_global, new_global)
    print("  ✅ client: get_global_indices 缩进修复")
else:
    print("  ⚠️ client: 未找到精确匹配，尝试正则修复")
    # Try regex to fix any 8-space indented def get_global_indices to 4-space
    c1 = c1.replace("        def get_global_indices", "    def get_global_indices")

with open(fp1, 'w') as f:
    f.write(c1)

# Fix 2: narrative_engine.py — try block indentation
fp2 = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp2, 'r') as f:
    c2 = f.read()

# The AK涨停池的try块内容需要正确缩进
# 问题: "if not _kpl_zt_ok:" 后面的 try 块的内容没有缩进到 try 内
old_ak_block = """    if not _kpl_zt_ok:
        # 涨停池（增强版）— 原有AKShare逻辑
        try:
            df_zt = ak.stock_zt_pool_em(date=date_str)
        if df_zt is not None and not df_zt.empty:"""

new_ak_block = """    if not _kpl_zt_ok:
        # 涨停池（增强版）— 原有AKShare逻辑
        try:
            df_zt = ak.stock_zt_pool_em(date=date_str)
            if df_zt is not None and not df_zt.empty:"""

if old_ak_block in c2:
    c2 = c2.replace(old_ak_block, new_ak_block)
    print("  ✅ narrative: AK涨停池try块缩进修复")
else:
    print("  ⚠️ narrative: 未找到精确匹配")

# Also need to fix the rest of the AK block - the code that was inside the try
# needs to be re-indented. Let me find the pattern more broadly.
# The original code was:
#     try:
#         df_zt = ak.stock_zt_pool_em(date=date_str)
#         if df_zt is not None and not df_zt.empty:
#             ...
#         time.sleep(0.3)
#     except Exception as e:

# After our patch, it became:
#         try:
#             df_zt = ak.stock_zt_pool_em(date=date_str)
#         if df_zt ...  (outside try!)

# The fix above adds the indentation, but there might be more lines that need fixing
# Let me check the broader context
lines = c2.split('\n')
in_fix_zone = False
fixed_lines = []
for i, line in enumerate(lines):
    if 'if not _kpl_zt_ok:' in line and '涨停池' not in line:
        in_fix_zone = True
        fixed_lines.append(line)
        continue
    
    # Check if we need to add extra indentation for the AK block
    # The original AK code had 8-space indent (2 levels under try)
    # But now it's under if not _kpl_zt_ok: + try: so needs 12-space
    # However, the try/except structure should be preserved from original
    
    fixed_lines.append(line)

# Actually, let me take a different approach - detect and fix the entire block
# The simplest fix: ensure the `try:` under `if not _kpl_zt_ok:` has proper content
# Since the original code was already properly indented under try/except,
# and we just wrapped it in `if not _kpl_zt_ok:`, the try should work.
# The issue was fixed above by adding proper indentation to the first `if` inside try.

# Now let's check if there are any remaining issues in the except block
# for the wrapped AK block
with open(fp2, 'w') as f:
    f.write(c2)

# Also fix the炸板 section - we wrapped it in if/elif badly
# The original has try/except for炸板, we need to keep it inside the elif
old_zb_block = """    if _kpl_zb_ok:
        pass  # KPL已获取炸板数据
    elif HAS_AK:
      try:
        df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)"""

new_zb_block = """    if not _kpl_zb_ok and HAS_AK:
        try:
            df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)"""

with open(fp2, 'r') as f:
    c2 = f.read()

if old_zb_block in c2:
    c2 = c2.replace(old_zb_block, new_zb_block)
    print("  ✅ narrative: 炸板if/elif修复")

with open(fp2, 'w') as f:
    f.write(c2)

# Verify
import py_compile
for f in [fp1, fp2]:
    try:
        py_compile.compile(f, doraise=True)
        print(f"  ✅ {f.split('/')[-1]} 语法通过")
    except py_compile.PyCompileError as e:
        print(f"  ❌ {f.split('/')[-1]} 语法错误: {e}")
