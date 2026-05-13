#!/usr/bin/env python3
"""
V16.0 进化模块升级补丁 — 在VPS上执行

新增两大进化数据源：
1. 猎手信号胜率追踪：盘中发现→推送→次日涨跌→胜率
2. 风控告警有效性：风控告警→后续走势→准确率

在 signal_tracker 和 evolution 中分别注入新逻辑。
"""
import os, sys, py_compile
BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"

def patch_signal_tracker():
    """在 signal_tracker 尾部追加猎手信号追踪函数"""
    fp = os.path.join(BASE, "jaeger_signal_tracker.py")
    with open(fp, "r") as f:
        content = f.read()
    
    if "track_hunter_signals" in content:
        print("  signal_tracker: already patched")
        return True
    
    append_code = '''

# ══════════════════════════════════════════════════════
# V16.0: Hunter Signal Tracking
# ══════════════════════════════════════════════════════

def track_hunter_signals(date_str=None):
    """
    [V16.0] 追踪盘中猎手信号的后续表现
    读取 track/intraday_hunter/signals_*.json → 获取次日价格 → 评估胜率
    """
    import glob
    from datetime import datetime, timedelta
    
    today = date_str or datetime.now().strftime("%Y%m%d")
    hunter_dir = os.path.join(os.path.dirname(__file__), "track", "intraday_hunter")
    review_dir = hunter_dir  # review also stored here
    
    # Find signal files from past 5 trading days
    signal_files = sorted(glob.glob(os.path.join(hunter_dir, "signals_*.json")))
    if not signal_files:
        return {"status": "no_hunter_signals"}
    
    # Only process files older than 1 day (need next-day price)
    results = []
    for sf in signal_files[-10:]:
        try:
            basename = os.path.basename(sf)
            sig_date = basename.replace("signals_", "").replace(".json", "")
            
            # Skip today's signals (no next-day data yet)
            if sig_date >= today:
                continue
            
            data = safe_json_load(sf, {})
            signals = data.get("signals", [])
            if not signals:
                continue
            
            for sig in signals:
                ts_code = sig.get("ts_code", "")
                trigger_price = sig.get("trigger_price", 0)
                
                if not ts_code or trigger_price <= 0:
                    continue
                
                # Get next-day price
                prices = get_stock_price(ts_code, sig_date)
                if not prices:
                    sig["hunter_tracking"] = "NO_DATA"
                    continue
                
                sorted_dates = sorted(prices.keys())
                future = [d for d in sorted_dates if d > sig_date]
                
                if not future:
                    sig["hunter_tracking"] = "TOO_RECENT"
                    continue
                
                # Calculate 1-day and 3-day return from trigger_price
                d1_close = prices[future[0]].get("close", 0) if len(future) >= 1 else 0
                d3_close = prices[future[min(2, len(future)-1)]].get("close", 0) if len(future) >= 3 else d1_close
                
                if d1_close > 0:
                    d1_return = (d1_close - trigger_price) / trigger_price * 100
                else:
                    d1_return = 0
                
                if d3_close > 0:
                    d3_return = (d3_close - trigger_price) / trigger_price * 100
                else:
                    d3_return = d1_return
                
                sig["hunter_tracking"] = {
                    "trigger_price": trigger_price,
                    "d1_close": round(d1_close, 2),
                    "d1_return_pct": round(d1_return, 2),
                    "d3_close": round(d3_close, 2),
                    "d3_return_pct": round(d3_return, 2),
                    "signal_date": sig_date,
                    "joined_top10": sig.get("joined_top10", False),
                }
                
                # Classification
                if d1_return >= 2:
                    sig["hunter_verdict"] = "WIN"
                elif d1_return <= -2:
                    sig["hunter_verdict"] = "LOSS"
                else:
                    sig["hunter_verdict"] = "FLAT"
                
                results.append(sig)
        except Exception as e:
            log(f"[V16.0] hunter tracking error for {sf}: {e}")
    
    # Calculate aggregate stats
    if results:
        wins = sum(1 for r in results if r.get("hunter_verdict") == "WIN")
        losses = sum(1 for r in results if r.get("hunter_verdict") == "LOSS")
        flats = sum(1 for r in results if r.get("hunter_verdict") == "FLAT")
        total = len(results)
        win_rate = round(wins / max(total, 1) * 100, 1)
        avg_d1 = round(sum(r.get("hunter_tracking", {}).get("d1_return_pct", 0) for r in results) / max(total, 1), 2)
        
        summary = {
            "date": today,
            "total_signals": total,
            "wins": wins,
            "losses": losses,
            "flats": flats,
            "win_rate_pct": win_rate,
            "avg_d1_return_pct": avg_d1,
            "signals": results,
        }
        
        # Save
        out_path = os.path.join(hunter_dir, f"tracking_{today}.json")
        safe_json_save(out_path, summary)
        log(f"[V16.0] Hunter tracking: {total} signals, win_rate={win_rate}%, avg_d1={avg_d1}%")
        
        return summary
    
    return {"status": "no_trackable_signals"}


def track_risk_alerts(date_str=None):
    """
    [V16.0] 追踪风控告警的后续有效性
    读取 track/live_risk/alerts_*.json → 获取后续价格 → 验证预警是否准确
    """
    import glob
    from datetime import datetime, timedelta
    
    today = date_str or datetime.now().strftime("%Y%m%d")
    risk_dir = os.path.join(os.path.dirname(__file__), "track", "live_risk")
    
    alert_files = sorted(glob.glob(os.path.join(risk_dir, "alerts_*.json")))
    if not alert_files:
        return {"status": "no_risk_alerts"}
    
    results = []
    for af in alert_files[-10:]:
        try:
            basename = os.path.basename(af)
            alert_date = basename.replace("alerts_", "").replace(".json", "")
            
            if alert_date >= today:
                continue
            
            data = safe_json_load(af, {})
            alerts = data.get("alerts", [])
            
            for alert in alerts:
                ts_code = alert.get("code", "")
                if not ts_code or alert.get("layer") == "L3":  # Market-level, no single stock
                    continue
                
                prices = get_stock_price(ts_code, alert_date)
                if not prices:
                    continue
                
                sorted_dates = sorted(prices.keys())
                future = [d for d in sorted_dates if d > alert_date]
                if not future:
                    continue
                
                d1_data = prices.get(future[0], {})
                d1_close = d1_data.get("close", 0)
                alert_close = prices.get(alert_date, {}).get("close", 0)
                
                if alert_close > 0 and d1_close > 0:
                    d1_return = (d1_close - alert_close) / alert_close * 100
                    
                    # For risk alerts, a drop validates the warning
                    if d1_return <= -2:
                        verdict = "VALID"  # Warning was correct
                    elif d1_return >= 2:
                        verdict = "FALSE_ALARM"  # Warning was wrong
                    else:
                        verdict = "NEUTRAL"
                    
                    alert["risk_tracking"] = {
                        "alert_date": alert_date,
                        "d1_return_pct": round(d1_return, 2),
                        "verdict": verdict,
                    }
                    results.append(alert)
        except Exception:
            continue
    
    if results:
        valid = sum(1 for r in results if r.get("risk_tracking", {}).get("verdict") == "VALID")
        false_alarm = sum(1 for r in results if r.get("risk_tracking", {}).get("verdict") == "FALSE_ALARM")
        total = len(results)
        accuracy = round(valid / max(total, 1) * 100, 1)
        
        summary = {
            "date": today,
            "total_alerts": total,
            "valid_warnings": valid,
            "false_alarms": false_alarm,
            "neutral": total - valid - false_alarm,
            "accuracy_pct": accuracy,
        }
        
        out_path = os.path.join(risk_dir, f"tracking_{today}.json")
        safe_json_save(out_path, summary)
        log(f"[V16.0] Risk tracking: {total} alerts, accuracy={accuracy}%, false_alarm={false_alarm}")
        
        return summary
    
    return {"status": "no_trackable_alerts"}
'''
    
    content += append_code
    
    with open(fp, "w") as f:
        f.write(content)
    
    print("  signal_tracker: DONE (added track_hunter_signals + track_risk_alerts)")
    return True


def patch_evolution():
    """在 evolution run_evolution 中注入猎手+风控追踪"""
    fp = os.path.join(BASE, "yoga_evolution.py")
    with open(fp, "r") as f:
        content = f.read()
    
    if "hunter_stats" in content:
        print("  evolution: already patched")
        return True
    
    # 1. Update version string
    content = content.replace(
        '"version": "V13.5"',
        '"version": "V16.0"'
    )
    
    # 2. Add hunter+risk tracking call at end of run_evolution
    old_return = '''    return {
        "status": "ok",
        "stats": stats,
        "rules_count": len(rules),
        "cases_analyzed": len(case_details),
    }'''
    
    new_return = '''    # [V16.0] Hunter signal tracking + Risk alert validation
    hunter_stats = {}
    risk_stats = {}
    try:
        from jaeger_signal_tracker import track_hunter_signals, track_risk_alerts
        hunter_stats = track_hunter_signals() or {}
        risk_stats = track_risk_alerts() or {}
        
        h_total = hunter_stats.get("total_signals", 0)
        h_wr = hunter_stats.get("win_rate_pct", 0)
        r_total = risk_stats.get("total_alerts", 0)
        r_acc = risk_stats.get("accuracy_pct", 0)
        
        if h_total > 0:
            log(f"  \\U0001f3af [V16.0] Hunter: {h_total} signals, win_rate={h_wr}%")
        if r_total > 0:
            log(f"  \\U0001f6e1 [V16.0] Risk: {r_total} alerts, accuracy={r_acc}%")
    except Exception as e:
        log(f"  \\u26a0\\ufe0f [V16.0] Hunter/Risk tracking error: {e}")

    return {
        "status": "ok",
        "stats": stats,
        "rules_count": len(rules),
        "cases_analyzed": len(case_details),
        "hunter_stats": hunter_stats,
        "risk_stats": risk_stats,
    }'''
    
    if old_return in content:
        content = content.replace(old_return, new_return)
        print("  evolution: hunter+risk tracking injected into run_evolution")
    else:
        print("  evolution: WARNING - could not find return block to patch")
    
    # 3. Update report generation to include V16 stats
    old_report_sig = 'def generate_report(rules, case_details, stats):'
    new_report_sig = 'def generate_report(rules, case_details, stats, hunter_stats=None, risk_stats=None):'
    
    if old_report_sig in content and 'hunter_stats=None' not in content:
        content = content.replace(old_report_sig, new_report_sig)
        print("  evolution: report signature updated")
    
    with open(fp, "w") as f:
        f.write(content)
    
    print("  evolution: DONE")
    return True


def patch_scheduler_signal_track():
    """更新signal-track任务，在19:35也执行hunter tracking"""
    fp = os.path.join(BASE, "yoga_engine_intel.py")
    with open(fp, "r") as f:
        content = f.read()
    
    if "track_hunter_signals" in content:
        print("  engine_intel signal-track: already patched")
        return True
    
    # Find the signal-track command handler
    # It should call track_signals or similar
    old_sig = "'signal-track'"
    if old_sig in content:
        # Find the function that handles it
        # Add hunter tracking after signal tracking
        import re
        # Find the function registered for signal-track
        match = re.search(r"'signal-track'\s*:\s*(\w+)", content)
        if match:
            func_name = match.group(1)
            # Find the function and add hunter tracking at the end
            func_pattern = f"def {func_name}("
            if func_pattern in content:
                # Find the end of the function body
                lines = content.split('\n')
                func_start = None
                for i, line in enumerate(lines):
                    if func_pattern in line:
                        func_start = i
                        break
                
                if func_start is not None:
                    # Insert hunter tracking call before the function ends
                    # Find next def or end of indented block
                    insert_at = func_start + 1
                    for i in range(func_start + 1, len(lines)):
                        if lines[i].strip() and not lines[i].startswith('    ') and not lines[i].startswith('\t'):
                            insert_at = i
                            break
                        insert_at = i + 1
                    
                    hunter_call = '''
    # [V16.0] Hunter + Risk tracking
    try:
        from jaeger_signal_tracker import track_hunter_signals, track_risk_alerts
        track_hunter_signals()
        track_risk_alerts()
    except Exception as e:
        print(f"[V16.0] Hunter/Risk tracking in signal-track: {e}")

'''
                    lines.insert(insert_at, hunter_call)
                    content = '\n'.join(lines)
    
    with open(fp, "w") as f:
        f.write(content)
    
    print("  engine_intel signal-track: DONE")
    return True


if __name__ == "__main__":
    print("=== V16.0 Evolution Module Upgrade ===")
    
    r1 = patch_signal_tracker()
    r2 = patch_evolution()
    r3 = patch_scheduler_signal_track()
    
    # Verify syntax
    for f in ["jaeger_signal_tracker.py", "yoga_evolution.py", "yoga_engine_intel.py"]:
        try:
            py_compile.compile(os.path.join(BASE, f), doraise=True)
            print(f"  SYNTAX OK: {f}")
        except py_compile.PyCompileError as e:
            print(f"  SYNTAX FAIL: {f}: {e}")
    
    print(f"\nResults: tracker={'OK' if r1 else 'FAIL'} evolution={'OK' if r2 else 'FAIL'} scheduler={'OK' if r3 else 'FAIL'}")
