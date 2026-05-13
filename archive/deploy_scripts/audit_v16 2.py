#!/usr/bin/env python3
"""V16.0 全系统审计脚本"""
import re, os, json, glob

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"

def audit_command_routing():
    """检查所有调度方法是否在引擎中有注册"""
    print("=== 4c. 命令路由完整性 ===")
    
    # Parse scheduled tasks
    tasks = []
    with open(os.path.join(BASE, "yoga_scheduler.py")) as f:
        for line in f:
            m = re.match(r'\s*\("(\d{2}:\d{2})",\s*"([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)', line)
            if m:
                tasks.append((m.group(1), m.group(2), m.group(3), m.group(4)))
    
    # Unique combos
    combos = set()
    for t, name, engine, method in tasks:
        combos.add((engine, method))
    
    # Parse engine command maps
    engine_cmds = {}
    for eng_name, eng_file in [
        ("intel", "yoga_engine_intel.py"),
        ("trade", "yoga_engine_trade.py"),
        ("select", "yoga_engine_select.py"),
    ]:
        cmds = set()
        fp = os.path.join(BASE, eng_file)
        if os.path.exists(fp):
            with open(fp) as f:
                content = f.read()
            # dict-style: 'method': handler
            for m2 in re.finditer(r"'([a-z][a-z0-9_-]+)'\s*:\s*\w+", content):
                cmds.add(m2.group(1))
            # if/elif style
            for m2 in re.finditer(r"(?:if|elif)\s+(?:cmd|method)\s*==\s*'([^']+)'", content):
                cmds.add(m2.group(1))
        engine_cmds[eng_name] = cmds
    
    ok = 0
    issues = []
    for engine, method in sorted(combos):
        registered = engine_cmds.get(engine, set())
        if method in registered:
            print(f"  OK {engine}.{method}")
            ok += 1
        else:
            print(f"  ?? {engine}.{method} - NOT in dispatch")
            issues.append(f"{engine}.{method}")
    
    print(f"\nRouting: {ok} confirmed, {len(issues)} unknown")
    if issues:
        print(f"  Unknown: {', '.join(issues)}")
    return issues


def audit_time_conflicts():
    """检查同时间同引擎的冲突"""
    print("\n=== 5. 时间冲突分析 ===")
    
    tasks = []
    with open(os.path.join(BASE, "yoga_scheduler.py")) as f:
        for line in f:
            m = re.match(r'\s*\("(\d{2}:\d{2})",\s*"([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)', line)
            if m:
                tasks.append((m.group(1), m.group(2), m.group(3), m.group(4)))
    
    # Group by time
    by_time = {}
    for t, name, engine, method in tasks:
        by_time.setdefault(t, []).append((name, engine, method))
    
    conflicts = []
    for t in sorted(by_time):
        group = by_time[t]
        if len(group) > 1:
            # Check same-engine conflicts
            engines = {}
            for name, engine, method in group:
                engines.setdefault(engine, []).append((name, method))
            for eng, items in engines.items():
                if len(items) > 1:
                    methods = [m for n, m in items]
                    print(f"  CONFLICT {t} | engine={eng}: {methods}")
                    conflicts.append((t, eng, methods))
    
    if not conflicts:
        print("  No same-engine same-time conflicts found")
    else:
        print(f"\n  Total: {len(conflicts)} engine-level conflicts")
    return conflicts


def audit_timeout_vs_gap():
    """检查任务超时是否会侵入下一个任务的时间"""
    print("\n=== 6. 超时窗口 vs 任务间隔 ===")
    
    timeouts = {}
    with open(os.path.join(BASE, "yoga_scheduler.py")) as f:
        in_timeout = False
        brace_depth = 0
        for line in f:
            if "TASK_TIMEOUT" in line and "=" in line and "{" in line:
                in_timeout = True
                brace_depth = 1
                continue
            if in_timeout:
                brace_depth += line.count("{") - line.count("}")
                m = re.match(r'\s*"([^"]+)":\s*(\d+)', line)
                if m:
                    timeouts[m.group(1)] = int(m.group(2))
                if brace_depth <= 0:
                    in_timeout = False
    
    default_timeout = 300

    tasks = []
    with open(os.path.join(BASE, "yoga_scheduler.py")) as f:
        for line in f:
            m = re.match(r'\s*\("(\d{2}:\d{2})",\s*"([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)', line)
            if m:
                tasks.append((m.group(1), m.group(2), m.group(3), m.group(4)))
    
    # Group by engine, sort by time
    by_engine = {}
    for t, name, engine, method in tasks:
        by_engine.setdefault(engine, []).append((t, name, method))
    
    issues = []
    for eng in sorted(by_engine):
        sorted_tasks = sorted(by_engine[eng])
        for i in range(len(sorted_tasks) - 1):
            t1, n1, m1 = sorted_tasks[i]
            t2, n2, m2 = sorted_tasks[i + 1]
            
            # Calculate gap in seconds
            h1, min1 = map(int, t1.split(":"))
            h2, min2 = map(int, t2.split(":"))
            gap = (h2 * 60 + min2 - h1 * 60 - min1) * 60
            
            timeout1 = timeouts.get(m1, default_timeout)
            
            if gap > 0 and timeout1 > gap:
                issues.append((eng, t1, m1, timeout1, t2, m2, gap))
                print(f"  RISK {eng} | {t1} {m1}(timeout={timeout1}s) -> {t2} {m2}(gap={gap}s) | overflow={timeout1-gap}s")
    
    if not issues:
        print("  All timeouts fit within task gaps")
    else:
        print(f"\n  Total: {len(issues)} potential overflow risks")
    return issues


def audit_data_flow():
    """检查关键数据文件的产生和消费关系"""
    print("\n=== 7. 关键数据流检查 ===")
    
    # Check which files are produced and consumed
    checks = [
        ("KPL client import", "from kaipanla_client import", [
            "jaeger_intraday_hunter.py",
            "jaeger_live_risk.py",
            "stock_pipeline.py",
            "jaeger_emotion_phase.py",
            "jaeger_watchdog.py",
            "yoga_brain_v3.py",
            "jaeger_narrative_tracker.py",
        ]),
        ("yoga_state import", "import yoga_state\|from yoga_state\|yoga_state\.", [
            "jaeger_intraday_hunter.py",
            "yoga_brain_v3.py",
            "stock_pipeline.py",
        ]),
        ("relay snapshot", "relay\|5088", [
            "jaeger_intraday_hunter.py",
            "jaeger_watchdog.py",
        ]),
        ("signal_tracker hunter", "track_hunter_signals", [
            "jaeger_signal_tracker.py",
            "yoga_evolution.py",
            "yoga_engine_intel.py",
        ]),
    ]
    
    issues = []
    for label, pattern, files in checks:
        print(f"\n  [{label}]")
        for fn in files:
            fp = os.path.join(BASE, fn)
            if not os.path.exists(fp):
                print(f"    MISSING: {fn}")
                issues.append(f"{fn} missing")
                continue
            with open(fp) as f:
                content = f.read()
            # Simple check
            found = False
            for p in pattern.split(r"\|"):
                if p in content:
                    found = True
                    break
            if found:
                print(f"    OK: {fn}")
            else:
                print(f"    NOT_FOUND: {fn} does not contain '{pattern}'")
                issues.append(f"{fn} missing {label}")
    
    return issues


def audit_hunter_tick_data_deps():
    """验证hunter-tick能否获取到所需数据"""
    print("\n=== 8. Hunter-tick 实时数据源检查 ===")
    
    # Check relay is running
    import subprocess
    try:
        r = subprocess.run(["curl", "-s", "http://127.0.0.1:5088/health"],
                          capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and ("ok" in r.stdout.lower() or "200" in r.stdout):
            print("  Relay: UP")
        else:
            print(f"  Relay: ??? ({r.stdout[:80]})")
    except Exception as e:
        print(f"  Relay: ERROR: {e}")
    
    # Check KPL client
    try:
        import sys
        sys.path.insert(0, BASE)
        from kaipanla_client import get_client
        kpl = get_client()
        if kpl:
            print("  KPL client: OK")
            # Quick test
            mood = kpl.get_mood_count()
            print(f"  KPL mood test: {'OK' if mood else 'EMPTY (maybe non-trading hours)'}")
        else:
            print("  KPL client: FAILED to initialize")
    except Exception as e:
        print(f"  KPL client: ERROR: {e}")
    
    # Check hunter data dirs
    dirs = ["track/intraday_hunter", "track/live_risk", "track/kaipanla"]
    for d in dirs:
        dp = os.path.join(BASE, d)
        if os.path.isdir(dp):
            files = os.listdir(dp)
            print(f"  {d}: OK ({len(files)} files)")
        else:
            print(f"  {d}: MISSING!")


def audit_evolution_chain():
    """验证进化链的数据完整性"""
    print("\n=== 9. 进化闭环数据链 ===")
    
    # signal_tracking files
    sig_files = sorted(glob.glob(os.path.join(BASE, "track/signal_tracking_*.json")))
    print(f"  Signal tracking files: {len(sig_files)} (latest: {os.path.basename(sig_files[-1]) if sig_files else 'NONE'})")
    
    # evolution rules
    rules_file = os.path.join(BASE, "track/evolution_rules.json")
    if os.path.exists(rules_file):
        with open(rules_file) as f:
            rules = json.load(f)
        print(f"  Evolution rules: {len(rules.get('rules',[]))} rules, version={rules.get('version')}")
    else:
        print("  Evolution rules: NOT FOUND")
    
    # hunter tracking files (will exist after first trading day)
    ht_files = glob.glob(os.path.join(BASE, "track/intraday_hunter/tracking_*.json"))
    print(f"  Hunter tracking files: {len(ht_files)} (expected: 0 until first trading day)")
    
    # risk tracking files
    rt_files = glob.glob(os.path.join(BASE, "track/live_risk/tracking_*.json"))
    print(f"  Risk tracking files: {len(rt_files)} (expected: 0 until first trading day)")
    
    # Check if track_hunter_signals is callable from evolution
    try:
        import sys
        sys.path.insert(0, BASE)
        # Just verify import chain
        content = open(os.path.join(BASE, "yoga_evolution.py")).read()
        if "track_hunter_signals" in content:
            print("  Evolution -> track_hunter_signals: LINKED")
        else:
            print("  Evolution -> track_hunter_signals: MISSING LINK!")
        
        if "track_risk_alerts" in content:
            print("  Evolution -> track_risk_alerts: LINKED")
        else:
            print("  Evolution -> track_risk_alerts: MISSING LINK!")
    except Exception as e:
        print(f"  Evolution chain check error: {e}")


if __name__ == "__main__":
    print("=" * 60)
    print("YOGA V16.0 Full System Audit")
    print("=" * 60)
    
    r1 = audit_command_routing()
    r2 = audit_time_conflicts()
    r3 = audit_timeout_vs_gap()
    r4 = audit_data_flow()
    audit_hunter_tick_data_deps()
    audit_evolution_chain()
    
    print("\n" + "=" * 60)
    print("AUDIT SUMMARY")
    print("=" * 60)
    total_issues = len(r1) + len(r2) + len(r3) + len(r4)
    print(f"  Command routing unknowns: {len(r1)}")
    print(f"  Time conflicts (same engine): {len(r2)}")
    print(f"  Timeout overflow risks: {len(r3)}")
    print(f"  Data flow issues: {len(r4)}")
    print(f"  TOTAL ISSUES: {total_issues}")
