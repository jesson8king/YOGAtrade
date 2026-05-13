#!/usr/bin/env python3
"""V16.0 调度注册补丁 — 在VPS上执行"""
import os, sys
BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"

def patch_scheduler():
    fp = os.path.join(BASE, "yoga_scheduler.py")
    with open(fp, "r") as f:
        content = f.read()
    if "hunter-cycle" in content:
        print("  scheduler: already patched")
        return True
    
    # 添加猎手调度（在S6猎人之前）
    hunter_block = '''
    # -- V16.0: intraday hunter + live risk --
    ("09:50", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("10:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("10:50", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("11:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("13:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("13:50", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("14:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("10:05", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("10:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("11:05", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("11:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("13:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("14:05", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("14:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("15:10", "hunter-review",   "intel",  "hunter-review"),    # V16.0
'''
    
    target = '    ("14:55"'
    if target in content:
        content = content.replace(target, hunter_block + '    ("14:55"')
    else:
        print("  WARNING: cannot find S6 anchor")
        return False
    
    # 添加超时
    timeout_block = '    "hunter-cycle": 180,     # V16.0\n    "hunter-tick": 120,      # V16.0\n    "hunter-review": 60,     # V16.0\n'
    if '"kpl-collector-stop": 120' in content:
        content = content.replace(
            '"kpl-collector-stop": 120,   # V15.0',
            '"kpl-collector-stop": 120,   # V15.0\n' + timeout_block
        )
    elif '"kpl-collector-stop": 120' in content:
        content = content.replace(
            '"kpl-collector-stop": 120,',
            '"kpl-collector-stop": 120,\n' + timeout_block
        )
    
    with open(fp, "w") as f:
        f.write(content)
    print("  scheduler: DONE")
    return True


def patch_engine_intel():
    fp = os.path.join(BASE, "yoga_engine_intel.py")
    with open(fp, "r") as f:
        content = f.read()
    if "run_hunter_cycle" in content:
        print("  engine_intel: already patched")
        return True
    
    # 添加函数定义（在文件中找一个合适的位置）
    func_code = '''
# -- V16.0: intraday hunter --
def run_hunter_cycle():
    from jaeger_intraday_hunter import run_cycle
    run_cycle()

def run_hunter_review():
    from jaeger_intraday_hunter import run_daily_review
    run_daily_review()

'''
    # 在 run_kpl_collector_stop 前面添加函数
    if "def run_kpl_collector_stop" in content:
        content = content.replace(
            "def run_kpl_collector_stop",
            func_code + "def run_kpl_collector_stop"
        )
    
    # 在命令映射中注册
    if "'kpl-collector-stop'" in content:
        content = content.replace(
            "'kpl-collector-stop':",
            "'hunter-cycle': run_hunter_cycle,\n        'hunter-review': run_hunter_review,\n        'kpl-collector-stop':"
        )
    
    with open(fp, "w") as f:
        f.write(content)
    print("  engine_intel: DONE")
    return True


def patch_engine_trade():
    fp = os.path.join(BASE, "yoga_engine_trade.py")
    with open(fp, "r") as f:
        content = f.read()
    if "run_hunter_tick" in content:
        print("  engine_trade: already patched")
        return True
    
    func_code = '''
# -- V16.0: hunter tick + live risk --
def run_hunter_tick():
    """L3 pullback check + live risk shield"""
    run_intraday_tick()
    try:
        from jaeger_intraday_hunter import run_tick as hunter_check
        hunter_check()
    except Exception as e:
        print(f"[V16.0] hunter tick failed: {e}")
    try:
        from jaeger_live_risk import run_risk_check
        run_risk_check()
    except Exception as e:
        print(f"[V16.0] live risk failed: {e}")

'''
    if "def run_intraday_tick" in content:
        content = content.replace(
            "def run_intraday_tick",
            func_code + "def run_intraday_tick"
        )
    
    if "'tick':" in content:
        content = content.replace(
            "'tick':",
            "'hunter-tick': run_hunter_tick,\n        'tick':"
        )
    
    with open(fp, "w") as f:
        f.write(content)
    print("  engine_trade: DONE")
    return True


if __name__ == "__main__":
    print("=== V16.0 Schedule Registration ===")
    r1 = patch_scheduler()
    r2 = patch_engine_intel()
    r3 = patch_engine_trade()
    
    # Verify syntax
    import py_compile
    for f in ["yoga_scheduler.py", "yoga_engine_intel.py", "yoga_engine_trade.py"]:
        try:
            py_compile.compile(os.path.join(BASE, f), doraise=True)
            print(f"  SYNTAX OK: {f}")
        except py_compile.PyCompileError as e:
            print(f"  SYNTAX FAIL: {f}: {e}")
    
    print(f"\nResults: scheduler={'OK' if r1 else 'FAIL'} intel={'OK' if r2 else 'FAIL'} trade={'OK' if r3 else 'FAIL'}")
