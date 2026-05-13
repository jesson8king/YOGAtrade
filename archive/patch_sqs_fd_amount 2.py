#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_sqs_fd_amount.py  ──  修复 jaeger_sqs.py 中 fd_amount 单位错误
═══════════════════════════════════════════════════════════════════════
问题描述：
  Tushare stk_limit 接口返回的 fd_amount（封单金额）单位是【元】，
  但 jaeger_sqs.py 的 _sp() 评分函数直接当【万元】使用，
  导致 SP 分永远打满分（10亿元的封单看起来像1000亿万元），SQS 结果全部虚高。

修复方式：
  在 jaeger_sqs.py 中所有读取 fd_amount 的位置，统一除以 10000 转换为万元。
  同时对 lu_amount（涨停成交额）做同样处理（该字段单位同为元）。

使用方法：
  python3 patch_sqs_fd_amount.py
  
  默认扫描 /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sqs.py，自动备份后原地修改。
  也可指定路径：python3 patch_sqs_fd_amount.py /path/to/jaeger_sqs.py

原理说明：
  Tushare stk_limit 字段单位参考（官方文档）：
    fd_amount  封单金额  单位：元
    lu_amount  涨停成交额  单位：元（非万元）
    up_limit   涨停价  单位：元
    down_limit 跌停价  单位：元
  
  系统其他模块（如 jaeger_check.py）仅用 stk_limit 的价格字段（up_limit/down_limit），
  不涉及金额计算，因此不受此 bug 影响。
"""

import sys
import os
import re
import shutil
import datetime

# ─────────────────────────────────────────────
# 配置
# ─────────────────────────────────────────────
BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
DEFAULT_FILE = os.path.join(BASE_PATH, "jaeger_sqs.py")


def patch_file(filepath):
    """扫描并修复 fd_amount / lu_amount 单位问题"""
    
    if not os.path.exists(filepath):
        print(f"❌ 文件不存在: {filepath}")
        return False
    
    with open(filepath, 'r', encoding='utf-8') as f:
        original = f.read()
    
    lines = original.split('\n')
    patched_lines = []
    fix_count = 0
    
    for i, line in enumerate(lines):
        # ── 模式1：直接读取 fd_amount，未做单位转换 ──
        # 匹配类似: fd_amount = float(row.get('fd_amount', 0) or 0)
        # 或:        fd_amt = float(row.get('fd_amount', 0) or 0)
        # 或:        fd_amount = row.get('fd_amount', 0)
        # 但排除已经有 / 10000 的行（已修复过）
        if 'fd_amount' in line and '/ 10000' not in line and '/10000' not in line:
            
            # 模式1a: fd_xxx = float(row.get('fd_amount', ...))
            m = re.match(
                r'^(\s*)([\w_]+)\s*=\s*(float\(.*?fd_amount.*?\))',
                line
            )
            if m:
                indent, var, expr = m.group(1), m.group(2), m.group(3)
                new_line = f"{indent}{var} = {expr} / 10000  # FIX: 元→万元"
                patched_lines.append(new_line)
                fix_count += 1
                print(f"  [L{i+1}] 修复 fd_amount 单位: {var}")
                continue
            
            # 模式1b: 直接在表达式中使用 row.get('fd_amount', 0) 或 row['fd_amount']
            # 例如: score = ... row.get('fd_amount', 0) / circ_mv ...
            # 这种情况需要加括号
            m2 = re.search(
                r"((?:float\()?(?:row|r|item|d)(?:\.get\('fd_amount'[^)]*\)|\['fd_amount'\])(?:\s*(?:or\s*0))?\)?)",
                line
            )
            if m2 and '# FIX' not in line:
                old_expr = m2.group(1)
                # 在表达式后加 / 10000
                new_expr = f"({old_expr} / 10000)"
                new_line = line.replace(old_expr, new_expr) + "  # FIX: 元→万元"
                patched_lines.append(new_line)
                fix_count += 1
                print(f"  [L{i+1}] 修复 fd_amount 表达式内单位")
                continue
        
        # ── 模式2：lu_amount 同样需要转换 ──
        if 'lu_amount' in line and '/ 10000' not in line and '/10000' not in line:
            
            m = re.match(
                r'^(\s*)([\w_]+)\s*=\s*(float\(.*?lu_amount.*?\))',
                line
            )
            if m:
                indent, var, expr = m.group(1), m.group(2), m.group(3)
                new_line = f"{indent}{var} = {expr} / 10000  # FIX: 元→万元"
                patched_lines.append(new_line)
                fix_count += 1
                print(f"  [L{i+1}] 修复 lu_amount 单位: {var}")
                continue
            
            m2 = re.search(
                r"((?:float\()?(?:row|r|item|d)(?:\.get\('lu_amount'[^)]*\)|\['lu_amount'\])(?:\s*(?:or\s*0))?\)?)",
                line
            )
            if m2 and '# FIX' not in line:
                old_expr = m2.group(1)
                new_expr = f"({old_expr} / 10000)"
                new_line = line.replace(old_expr, new_expr) + "  # FIX: 元→万元"
                patched_lines.append(new_line)
                fix_count += 1
                print(f"  [L{i+1}] 修复 lu_amount 表达式内单位")
                continue
        
        patched_lines.append(line)
    
    if fix_count == 0:
        print(f"ℹ️  未发现需要修复的 fd_amount/lu_amount 单位问题（可能已修复或未使用）")
        print(f"   提示：如果 jaeger_sqs.py 中使用了不同的变量名读取 fd_amount，")
        print(f"   请手动检查并确保所有金额字段都除以 10000（元→万元）")
        return True
    
    # 备份原文件
    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    backup = f"{filepath}.bak_{timestamp}"
    shutil.copy2(filepath, backup)
    print(f"  📦 原文件已备份: {backup}")
    
    # 写入修复后的文件
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write('\n'.join(patched_lines))
    
    print(f"\n✅ 修复完成: {fix_count} 处 fd_amount/lu_amount 单位已从元转换为万元")
    return True


def main():
    filepath = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_FILE
    
    print("=" * 60)
    print("🔧 jaeger_sqs.py fd_amount 单位修复补丁")
    print("=" * 60)
    print(f"目标文件: {filepath}")
    print()
    
    if not patch_file(filepath):
        sys.exit(1)
    
    print()
    print("─" * 60)
    print("⚠️  重要提醒：")
    print("  如果自动修复为 0 处，请手动打开 jaeger_sqs.py，")
    print("  搜索所有使用 fd_amount 的地方，确保读取后都有 / 10000。")
    print()
    print("  验证方法：")
    print("    grep -n 'fd_amount' jaeger_sqs.py")
    print("    # 每一行都应该有 '/ 10000' 或已经是万元单位")
    print("─" * 60)


if __name__ == "__main__":
    main()
