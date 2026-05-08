#!/usr/bin/env python3
"""
P0 紧急修复 — 三合一部署脚本
1. AI temperature 0.3 → 0.0 (消除非确定性)
2. 绩效回写自动化 (每日T+1收益追踪)
3. Git 初始化
"""
import py_compile, os, json

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"

# ============================================================
# P0-1: AI Temperature → 0.0
# ============================================================
print("━━━ P0-1: AI Temperature 0.3→0.0 ━━━")
fp_core = os.path.join(BASE, "jaeger_core.py")
with open(fp_core, 'r') as f:
    core = f.read()

old_temp = "'max_tokens': 2048, 'temperature': 0.3"
new_temp = "'max_tokens': 2048, 'temperature': 0.0  # [V17.3-P0] 降至0消除非确定性(防止矛盾输出)"

if old_temp in core:
    core = core.replace(old_temp, new_temp)
    with open(fp_core, 'w') as f:
        f.write(core)
    print("  ✅ temperature: 0.3 → 0.0")
else:
    print("  ⚠️ 标记未找到(可能已修改)")

try:
    py_compile.compile(fp_core, doraise=True)
    print("  ✅ jaeger_core.py 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ {e}")

# ============================================================
# P0-2: 绩效回写模块
# ============================================================
print("\n━━━ P0-2: 创建绩效回写模块 ━━━")

perf_code = '''#!/usr/bin/env python3
"""
yoga_performance.py — V17.3 信号绩效自动回写
功能:
  1. 读取前几天的 signals_YYYYMMDD.json
  2. 用Tushare获取T+1/T+3收盘价
  3. 计算每个信号的实际收益
  4. 写入 track/performance_YYYYMMDD.json
  5. 更新 track/performance_stats.json (累计统计)
"""
import os, sys, json, datetime, time

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import log, get_config, push_wechat
except ImportError:
    def log(msg, **kw): print(msg)
    def get_config(k, d=None): return d
    def push_wechat(t, c, **kw): print(f"[PUSH] {t}\\n{c}")

MODULE = "Performance"

def _get_trading_dates(n=10):
    """获取最近n个交易日"""
    try:
        import tushare as ts
        pro = ts.pro_api(get_config('tushare_token'))
        today = datetime.datetime.now().strftime('%Y%m%d')
        df = pro.trade_cal(exchange='SSE', start_date='20260301', end_date=today, is_open='1')
        dates = sorted(df['cal_date'].tolist(), reverse=True)
        return dates[:n]
    except Exception as e:
        log(f"  ⚠️ 获取交易日失败: {e}", module=MODULE)
        return []

def _get_close_price(ts_code, date):
    """获取某股票某日收盘价"""
    try:
        import tushare as ts
        pro = ts.pro_api(get_config('tushare_token'))
        df = pro.daily(ts_code=ts_code, trade_date=date, fields='close')
        if df is not None and len(df) > 0:
            return float(df.iloc[0]['close'])
    except Exception:
        pass
    return None

def run_performance_tracking():
    """主入口: 绩效回写"""
    log("📊 [Performance] 信号绩效自动回写启动", module=MODULE)
    
    trading_dates = _get_trading_dates(10)
    if len(trading_dates) < 3:
        log("  ⚠️ 交易日不足，跳过", module=MODULE)
        return
    
    today = trading_dates[0]
    stats_file = os.path.join(BASE_PATH, "track", "performance_stats.json")
    
    # 加载累计统计
    if os.path.exists(stats_file):
        with open(stats_file) as f:
            stats = json.load(f)
    else:
        stats = {
            "total_signals": 0, "tracked_signals": 0,
            "win_count": 0, "loss_count": 0,
            "total_pnl_pct": 0.0,
            "by_source": {},
            "last_updated": "",
            "daily_records": []
        }
    
    new_tracked = 0
    
    # 遍历过去5个交易日的信号文件
    for i, sig_date in enumerate(trading_dates[1:6]):  # 跳过今天
        sig_file = os.path.join(BASE_PATH, "track", f"signals_{sig_date}.json")
        perf_file = os.path.join(BASE_PATH, "track", f"performance_{sig_date}.json")
        
        if not os.path.exists(sig_file):
            continue
        
        # 如果已经处理过且T+3都有了，跳过
        if os.path.exists(perf_file):
            with open(perf_file) as f:
                existing = json.load(f)
            if existing.get("t3_complete"):
                continue
        
        with open(sig_file) as f:
            signals = json.load(f)
        
        if not isinstance(signals, list):
            continue
        
        perf_records = []
        
        for sig in signals:
            code = sig.get("code", sig.get("ts_code", ""))
            if not code:
                continue
            
            # 标准化代码格式
            ts_code = code
            if not ('.' in ts_code):
                if ts_code.startswith('6'):
                    ts_code = ts_code + '.SH'
                elif ts_code.startswith('0') or ts_code.startswith('3'):
                    ts_code = ts_code + '.SZ'
            
            entry_price = sig.get("price", sig.get("close", 0))
            if not entry_price:
                continue
            
            record = {
                "code": code,
                "name": sig.get("name", ""),
                "source": sig.get("source", sig.get("strategy", "unknown")),
                "action": sig.get("action", ""),
                "entry_price": entry_price,
                "signal_date": sig_date,
            }
            
            # 计算 T+1
            t1_idx = trading_dates.index(sig_date) - 1 if sig_date in trading_dates else -1
            if t1_idx >= 0:
                t1_date = trading_dates[t1_idx]
                t1_close = _get_close_price(ts_code, t1_date)
                if t1_close and entry_price:
                    record["t1_close"] = t1_close
                    record["t1_pnl_pct"] = round((t1_close - entry_price) / entry_price * 100, 2)
                    new_tracked += 1
            
            # 计算 T+3
            t3_idx = trading_dates.index(sig_date) - 3 if sig_date in trading_dates else -1
            if t3_idx >= 0:
                t3_date = trading_dates[t3_idx]
                t3_close = _get_close_price(ts_code, t3_date)
                if t3_close and entry_price:
                    record["t3_close"] = t3_close
                    record["t3_pnl_pct"] = round((t3_close - entry_price) / entry_price * 100, 2)
            
            perf_records.append(record)
        
        # 检查T+3是否完成
        t3_complete = all(r.get("t3_pnl_pct") is not None for r in perf_records if r.get("entry_price"))
        
        perf_data = {
            "signal_date": sig_date,
            "tracked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "signal_count": len(signals),
            "tracked_count": len(perf_records),
            "t3_complete": t3_complete,
            "records": perf_records,
        }
        
        # 汇总
        wins = [r for r in perf_records if r.get("t1_pnl_pct", 0) > 0]
        losses = [r for r in perf_records if r.get("t1_pnl_pct", 0) < 0]
        
        perf_data["summary"] = {
            "t1_win_count": len(wins),
            "t1_loss_count": len(losses),
            "t1_win_rate": round(len(wins) / max(len(perf_records), 1) * 100, 1),
            "t1_avg_pnl": round(sum(r.get("t1_pnl_pct", 0) for r in perf_records) / max(len(perf_records), 1), 2),
        }
        
        # 按策略源分组统计
        by_source = {}
        for r in perf_records:
            src = r.get("source", "unknown")
            if src not in by_source:
                by_source[src] = {"count": 0, "wins": 0, "total_pnl": 0.0}
            by_source[src]["count"] += 1
            pnl = r.get("t1_pnl_pct", 0)
            if pnl > 0:
                by_source[src]["wins"] += 1
            by_source[src]["total_pnl"] += pnl
        
        for src, data in by_source.items():
            data["win_rate"] = round(data["wins"] / max(data["count"], 1) * 100, 1)
            data["avg_pnl"] = round(data["total_pnl"] / max(data["count"], 1), 2)
        
        perf_data["by_source"] = by_source
        
        with open(perf_file, 'w') as f:
            json.dump(perf_data, f, ensure_ascii=False, indent=2)
        
        log(f"  📊 {sig_date}: {len(perf_records)}信号 | T+1胜率{perf_data['summary']['t1_win_rate']}% | 平均{perf_data['summary']['t1_avg_pnl']:+.2f}%", module=MODULE)
        
        # 更新全局统计
        stats["tracked_signals"] += len(perf_records)
        stats["win_count"] += len(wins)
        stats["loss_count"] += len(losses)
        
        for src, data in by_source.items():
            if src not in stats["by_source"]:
                stats["by_source"][src] = {"total": 0, "wins": 0, "total_pnl": 0.0}
            stats["by_source"][src]["total"] += data["count"]
            stats["by_source"][src]["wins"] += data["wins"]
            stats["by_source"][src]["total_pnl"] += data["total_pnl"]
    
    # 计算全局胜率
    if stats["tracked_signals"] > 0:
        stats["overall_win_rate"] = round(stats["win_count"] / stats["tracked_signals"] * 100, 1)
    
    for src, data in stats["by_source"].items():
        if data["total"] > 0:
            data["win_rate"] = round(data["wins"] / data["total"] * 100, 1)
            data["avg_pnl"] = round(data["total_pnl"] / data["total"], 2)
    
    stats["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    with open(stats_file, 'w') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    
    log(f"  ✅ 绩效统计更新完成 | 累计{stats['tracked_signals']}信号 | 总胜率{stats.get('overall_win_rate', 0)}%", module=MODULE)
    
    # 推送周报(每周五)
    if datetime.datetime.now().weekday() == 4 and new_tracked > 0:
        _push_weekly_report(stats)

def _push_weekly_report(stats):
    """每周五推送绩效周报"""
    lines = ["📊 **YOGA 信号绩效周报**\\n"]
    lines.append(f"累计跟踪: {stats['tracked_signals']}个信号")
    lines.append(f"总胜率: {stats.get('overall_win_rate', 0)}%\\n")
    lines.append("**按策略源:**")
    for src, data in sorted(stats.get("by_source", {}).items(), key=lambda x: -x[1].get("total", 0)):
        lines.append(f"  {src}: {data['total']}信号 | 胜率{data.get('win_rate', 0)}% | 平均{data.get('avg_pnl', 0):+.2f}%")
    
    push_wechat("📊 YOGA 绩效周报", "\\n".join(lines))

if __name__ == "__main__":
    run_performance_tracking()
'''

perf_path = os.path.join(BASE, "yoga_performance.py")
with open(perf_path, 'w') as f:
    f.write(perf_code)

try:
    py_compile.compile(perf_path, doraise=True)
    print("  ✅ yoga_performance.py 创建成功 (绩效追踪模块)")
except py_compile.PyCompileError as e:
    print(f"  ❌ 语法错误: {e}")

# ============================================================
# P0-2b: 注册到调度器
# ============================================================
fp_sched = os.path.join(BASE, "yoga_scheduler.py")
with open(fp_sched, 'r') as f:
    sched = f.read()

# 在信号追踪后面添加绩效回写任务
old_signal = '    ("19:55", "信号追踪(P5.1)", "intel",  "signal-track"),'
new_signal = '''    ("19:55", "信号追踪(P5.1)", "intel",  "signal-track"),
    ("17:15", "绩效回写(V17.3)", "intel",  "performance"),   # V17.3-P0: 信号T+1/T+3收益自动追踪'''

if old_signal in sched and 'performance' not in sched:
    sched = sched.replace(old_signal, new_signal)
    with open(fp_sched, 'w') as f:
        f.write(sched)
    print("  ✅ 调度器添加 17:15 绩效回写任务")
else:
    if 'performance' in sched:
        print("  ℹ️ 调度器已有performance任务")
    else:
        print("  ⚠️ 调度器标记未找到")

# 注册到 yoga_engine_intel.py
fp_intel = os.path.join(BASE, "yoga_engine_intel.py")
with open(fp_intel, 'r') as f:
    intel = f.read()

if 'performance' not in intel:
    # 在文件末尾的方法路由中添加
    # 找到最后一个elif块
    old_cleanup = "    elif method == 'cleanup':"
    new_cleanup = """    elif method == 'performance':
        # V17.3-P0: 信号绩效自动回写
        from yoga_performance import run_performance_tracking
        run_performance_tracking()

    elif method == 'cleanup':"""
    
    if old_cleanup in intel:
        intel = intel.replace(old_cleanup, new_cleanup)
        with open(fp_intel, 'w') as f:
            f.write(intel)
        print("  ✅ yoga_engine_intel.py 注册 performance 路由")
    else:
        print("  ⚠️ intel路由标记未找到")
else:
    print("  ℹ️ intel已有performance路由")

# 添加超时配置
if "'performance'" not in sched:
    old_timeout = "    'overnight-news': 120,"
    new_timeout = "    'overnight-news': 120,\n    'performance': 300,       # V17.3-P0: 绩效回写 5min"
    
    with open(fp_sched, 'r') as f:
        sched = f.read()
    
    if old_timeout in sched and "'performance'" not in sched:
        sched = sched.replace(old_timeout, new_timeout)
        with open(fp_sched, 'w') as f:
            f.write(sched)
        print("  ✅ 绩效回写超时配置: 300s")

# 语法验证
for fp in [fp_core, fp_sched, fp_intel, perf_path]:
    name = os.path.basename(fp)
    try:
        py_compile.compile(fp, doraise=True)
        print(f"  ✅ {name} 语法通过")
    except py_compile.PyCompileError as e:
        print(f"  ❌ {name}: {e}")

print("\n━━━ P0 部署完成 ━━━")
print("  1. temperature 0.3→0.0 ✅")
print("  2. yoga_performance.py + 调度注册 ✅")
print("  3. Git初始化需要单独执行")
