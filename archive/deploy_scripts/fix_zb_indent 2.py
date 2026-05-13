#!/usr/bin/env python3
"""Fix remaining indentation in narrative_engine.py - zhaban block"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp, 'r') as f:
    content = f.read()

# Fix the zhaban AK block: the try/except need consistent indentation
# The content inside try should be indented relative to try
old_zb = """    if not _kpl_zb_ok and HAS_AK:
        try:
            df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)
        if df_zb is not None and not df_zb.empty:
            result['broken_board_count'] = len(df_zb)
            for _, row in df_zb.head(10).iterrows():
                result['broken_board_stocks'].append({
                    'name': str(row.get('名称', '')),
                    'code': str(row.get('代码', '')),
                    'change_pct': float(row.get('涨跌幅', 0) or 0),
                })
            log(f"  🥊 炸板: {result['broken_board_count']}家", module=MODULE)
        time.sleep(0.3)
    except Exception as e:
        log(f"  ⚠️ 炸板池: {e}", module=MODULE)"""

new_zb = """    if not _kpl_zb_ok and HAS_AK:
        try:
            df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)
            if df_zb is not None and not df_zb.empty:
                result['broken_board_count'] = len(df_zb)
                for _, row in df_zb.head(10).iterrows():
                    result['broken_board_stocks'].append({
                        'name': str(row.get('名称', '')),
                        'code': str(row.get('代码', '')),
                        'change_pct': float(row.get('涨跌幅', 0) or 0),
                    })
                log(f"  🥊 炸板: {result['broken_board_count']}家", module=MODULE)
            time.sleep(0.3)
        except Exception as e:
            log(f"  ⚠️ 炸板池: {e}", module=MODULE)"""

if old_zb in content:
    content = content.replace(old_zb, new_zb)
    print("  ✅ 炸板块缩进修复")
else:
    # The emoji might have been garbled, try without it
    print("  ⚠️ 精确匹配失败，尝试逐行修复...")
    lines = content.split('\n')
    fixed = []
    in_zb_block = False
    zb_try_line = -1
    
    for i, line in enumerate(lines):
        if 'not _kpl_zb_ok and HAS_AK' in line:
            in_zb_block = True
            fixed.append(line)
            continue
        
        if in_zb_block and line.strip().startswith('try:'):
            zb_try_line = i
            fixed.append(line)
            continue
        
        if in_zb_block and zb_try_line > 0:
            # We're inside the wrapped try block
            # Need to re-indent: original 8-space → 12-space
            stripped = line.lstrip()
            
            if stripped.startswith('except Exception') and 'module=MODULE' in lines[i+1] if i+1 < len(lines) else '':
                # This is the except for the try, needs same indent as try
                fixed.append('        except Exception as e:')
                in_zb_block = False
                zb_try_line = -1
                continue
            
            if stripped and not stripped.startswith('#'):
                # Calculate current indent
                curr_indent = len(line) - len(stripped)
                # Add 4 spaces (to go from 8→12 for content, 4→8 for if/for)
                if curr_indent == 8:  # Was at function body level
                    fixed.append('            ' + stripped)
                    continue
                elif curr_indent == 12:  # Was inside an if
                    fixed.append('                ' + stripped)
                    continue
                elif curr_indent == 16:
                    fixed.append('                    ' + stripped)
                    continue
                elif curr_indent == 20:
                    fixed.append('                        ' + stripped)
                    continue
        
        fixed.append(line)
    
    content = '\n'.join(fixed)

with open(fp, 'w') as f:
    f.write(content)

# Also fix the涨停池 AK except block if needed
with open(fp, 'r') as f:
    content = f.read()

# Fix涨停池: ensure except matches the try indent
old_zt_except = """        time.sleep(0.3)
    except Exception as e:
        log(f"  ⚠️ 涨停池: {e}", module=MODULE)

    # 跌停池"""

new_zt_except = """          time.sleep(0.3)
      except Exception as e:
        log(f"  ⚠️ 涨停池: {e}", module=MODULE)

    # 跌停池"""

if old_zt_except in content:
    content = content.replace(old_zt_except, new_zt_except)
    print("  ✅ 涨停池except缩进修复")

with open(fp, 'w') as f:
    f.write(content)

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ jaeger_narrative_engine.py 语法通过!")
except py_compile.PyCompileError as e:
    print(f"  ❌ 仍有语法错误: {e}")
    import re
    m = re.search(r'line (\d+)', str(e))
    if m:
        ln = int(m.group(1))
        with open(fp, 'r') as f:
            lines = f.readlines()
        print(f"  问题区域:")
        for i in range(max(0,ln-4), min(len(lines),ln+4)):
            marker = ">>>" if i == ln-1 else "   "
            print(f"  {marker} L{i+1}: {repr(lines[i].rstrip())}")
