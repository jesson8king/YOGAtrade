#!/usr/bin/env python3
"""紧急修复：补全 yoga_engine_intel.py 中缺失的6个函数定义"""
import os

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_engine_intel.py"

with open(fp, "r") as f:
    content = f.read()

# Check which functions are missing
missing = []
needed = {
    "run_kpl_auction_warmup": '''def run_kpl_auction_warmup():
    """[V15.0] KPL竞价预热"""
    try:
        from kaipanla_client import get_client
        kpl = get_client()
        if kpl:
            health = kpl.health_check()
            print(f"[KPL] Warmup health: {health}")
        else:
            print("[KPL] Client not available")
    except Exception as e:
        print(f"[KPL] Warmup error: {e}")
''',
    "run_kpl_auction_snapshot": '''def run_kpl_auction_snapshot():
    """[V15.0] KPL竞价快照"""
    try:
        from kaipanla_collector import run_auction_snapshot
        run_auction_snapshot()
    except Exception as e:
        print(f"[KPL] Auction snapshot error: {e}")
''',
    "run_kpl_collector_start": '''def run_kpl_collector_start():
    """[V15.0] KPL采集守护启动"""
    try:
        from kaipanla_collector import start_collector
        start_collector()
    except Exception as e:
        print(f"[KPL] Collector start error: {e}")
''',
    "run_kpl_collector_stop": '''def run_kpl_collector_stop():
    """[V15.0] KPL采集汇总停止"""
    try:
        from kaipanla_collector import stop_collector
        stop_collector()
    except Exception as e:
        print(f"[KPL] Collector stop error: {e}")
''',
    "run_hunter_cycle": '''def run_hunter_cycle():
    """[V16.0] 盘中猎手L1+L2"""
    try:
        from jaeger_intraday_hunter import run_cycle
        run_cycle()
    except Exception as e:
        print(f"[V16.0] Hunter cycle error: {e}")
''',
    "run_hunter_review": '''def run_hunter_review():
    """[V16.0] 猎手日终复盘"""
    try:
        from jaeger_intraday_hunter import run_review
        run_review()
    except Exception as e:
        print(f"[V16.0] Hunter review error: {e}")
''',
}

# Find insertion point: before the `if __name__` or before the cmds dict
# Insert before run_capital_convergence (last existing function)
insert_marker = "def run_capital_convergence():"

for fname, fcode in needed.items():
    if f"def {fname}(" not in content:
        missing.append(fname)
        # Insert before the marker
        if insert_marker in content:
            content = content.replace(insert_marker, fcode + "\n" + insert_marker)
            print(f"  ADDED: {fname}")
        else:
            print(f"  ERROR: cannot find insertion point for {fname}")

if not missing:
    print("  All functions already defined")
else:
    with open(fp, "w") as f:
        f.write(content)
    print(f"\n  Total added: {len(missing)} functions")

# Syntax check
import py_compile
try:
    py_compile.compile(fp, doraise=True)
    print("  SYNTAX: OK")
except py_compile.PyCompileError as e:
    print(f"  SYNTAX FAIL: {e}")
    os.system(f"cp {fp}.bak_v16 {fp}")
    print("  Restored backup!")
