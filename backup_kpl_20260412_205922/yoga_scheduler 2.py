#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⏰ yoga_scheduler.py — V12 统一调度器
============================================================
替代 crontab 中的 40+ 条调度，用单一 Python 进程管理全天时刻表。

优势:
  1. 全部调度逻辑可见、可调试、可热更新
  2. 自动跳过非交易日
  3. 失败重试 + 微信告警
  4. 通过 yoga_state 感知当前系统状态

运行方式:
  python3 yoga_scheduler.py              # 前台运行
  python3 yoga_scheduler.py --daemon     # 后台运行
  python3 yoga_scheduler.py run <task>   # 手动执行某个任务
  python3 yoga_scheduler.py list         # 查看时刻表
  python3 yoga_scheduler.py status       # 查看系统状态
============================================================
"""
import os, sys, time, datetime, json, signal

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

import yoga_state

# ============================================================
#  时刻表：每行 = (时间, 任务名, 引擎, 方法)
# ============================================================

SCHEDULE = [
    ("03:00", "系统清理",        "intel",  "cleanup"),  # V12.6: 自动清理旧文件
    # ─────────────────────────────────────────────────────────
    # ── 盘前 (08:20 - 09:26) ──
    # ─────────────────────────────────────────────────────────
    ("07:50", "隔夜新闻采集",     "intel",  "overnight-news"),   # V13.1 隔夜新闻
    ("08:10", "晨间发酵推演(P8)", "intel",  "morning-ferment"),  # V13.1 P8
    ("08:13", "逻辑线选股(P9)", "select", "logic-screen"),      # V13.1 P9
    ("08:16", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12 盘前
    ("08:20", "盘前情报编译",    "intel",  "morning"),   # 编译前晚 feed/state 情报简报
    ("08:35", "系统巡检",        "intel",  "doctor"),    # 检查数据源/relay健康状态
    ("08:55", "消息雷达",        "intel",  "news"),      # 抓取早间快讯
    ("09:20", "竞价快照预热",    "select", "auction-warmup"),  # V12.8: 封单基线快照（供09:25对比趋势）
    ("09:25", "竞价扫描",        "select", "scan"),      # 竞价数据 → 异动预警
    ("09:25", "叙事确认(竞价)",  "intel",  "narrative-confirm"),  # V14.1: 竞价叙事确认
    ("09:26", "次日确认",        "intel",  "nextday-confirm"),   # V14.1: 昨日龙头次日确认
    ("09:26", "AI决策(早)",      "select", "brain"),     # 核心: yoga_state Top10 → 早场建仓决策

    # ─────────────────────────────────────────────────────────
    # ── 盘中监控 (09:30 - 15:00) ──
    # ─────────────────────────────────────────────────────────
    ("09:30", "开盘监控",        "trade",  "morning"),
    ("09:45", "龙头扫描",        "intel",  "leader-scan"),      # V14.1: 15min龙头扫描
    ("10:00", "龙头扫描",        "intel",  "leader-scan"),
    ("10:15", "龙头扫描",        "intel",  "leader-scan"),
    ("10:30", "龙头扫描",        "intel",  "leader-scan"),
    ("10:45", "龙头扫描",        "intel",  "leader-scan"),
    ("11:00", "龙头扫描",        "intel",  "leader-scan"),
    ("11:15", "龙头扫描",        "intel",  "leader-scan"),
    ("13:15", "龙头扫描",        "intel",  "leader-scan"),
    ("13:30", "龙头扫描",        "intel",  "leader-scan"),
    ("13:45", "龙头扫描",        "intel",  "leader-scan"),
    ("14:00", "龙头扫描",        "intel",  "leader-scan"),
    ("14:15", "龙头扫描",        "intel",  "leader-scan"),
    ("14:30", "龙头扫描",        "intel",  "leader-scan"),

    ("10:00", "盘中体检",        "trade",  "tick"),
    ("10:30", "盘中体检",        "trade",  "tick"),
    ("11:00", "盘中体检",        "trade",  "tick"),
    ("11:30", "盘中体检",        "trade",  "tick"),
    ("10:35", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++: 全市场新闻增量扫描(避开10:30龙头扫描)
    ("11:25", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++: 午休前最后一扫
    ("12:00", "午间消息雷达",    "intel",  "news"),
    ("13:30", "盘中体检",        "trade",  "tick"),
    ("14:00", "盘中体检",        "trade",  "tick"),
    ("13:45", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++: 下午开盘后扫描
    ("14:30", "盘中体检",        "trade",  "tick"),

    # ─────────────────────────────────────────────────────────
    # ── 盘后数据期 (17:00后 Tushare当日数据就绪) ──
    # ─────────────────────────────────────────────────────────
    ("16:00", "盘后新闻快采",    "intel",  "post-market-news"),  # V14.3++: 盘后全市场新闻
    ("17:10", "盘后数据刷新",    "intel",  "data"),
    ("17:13", "叙事选股挖掘",    "intel",  "narrative-mine"),  # V14.4: 预判→候选股(三层受益链)
    ("17:15", "信号验证写回",    "intel",  "pick-result"),  # V14.3++: 回填pick.json result      # Tushare 17:00后才有当日数据
    ("17:30", "S1 趋势骑手",     "select", "strategy-s1"), # jaeger_trend_rider.py
    ("18:00", "S2 龙回头",       "select", "strategy-s2"), # jaeger_dragon_return.py
    ("18:20", "情绪阶段判断",    "intel",  "emotion"),  # V12.6: 涨停/连板数 → market_regime.json emotion_phase
    ("18:25", "波动率预测(P6.3)", "intel",  "volatility"),   # P6.3: GARCH波动率
    ("14:55", "S6 猎人",         "select", "strategy-s6"), # jaeger_hunter.py
    ("19:00", "盘后情报编译",    "intel",  "evening"),   # 整合当日数据/板块/regime
    ("19:05", "新闻情绪评分(P6)", "intel",  "finbert"),    # P6.1: FinBERT预筛选
    ("19:10", "市场叙事推演",    "intel",  "narrative"), # V12.6: AI全局逻辑推演
    ("19:15", "逻辑线选股(P9)",  "select", "logic-screen"),      # V13.1 P9: 收盘后选股
    ("19:20", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12
    ("19:30", "消息雷达(晚)",    "intel",  "news"),
    ("19:35", "信号追踪(P5.1)", "intel",  "signal-track"),  # P5.1: 信号生命周期追踪
    ("19:40", "自进化分析(V13.5)", "intel",  "evolution"),  # V13.5: 自进化引擎
    ("19:55", "收盘巡检",        "intel",  "doctor"),
    ("16:35", "概念板块缓存(V14.1)", "intel",  "concept-cache"),
    ("16:30", "增减持监测(V14.1)", "intel",  "holder-monitor"),  # V14.1: 879板块成分股更新
    ("23:35", "隔夜新闻采集(晚)", "intel",  "overnight-news"),   # V13.1 隔夜新闻

    # ─────────────────────────────────────────────────────────
    # ── 夜间选股管线 (等待用户22:00投喂feed) ──
    # 顺序: 用户投喂feed → Feed编译 → Pipeline汇聚 → AI决策
    # ─────────────────────────────────────────────────────────
    # 22:00 前后: 用户手动投喂 feed 数据
    ("22:30", "Feed编译",        "intel",  "feed"),      # 处理用户投喂的feed → 更新候选
    ("22:45", "Watchlist精简",   "select", "prune"),     # AI精简watchlist
    ("23:05", "S7催化剂猎手",    "select", "s7-catalyst"), # V12.4: 热门板块补涨扫描
    ("23:10", "选股管线",        "select", "pipeline"),  # 汇聚 S1+S2+S6+S7+feed → Top10 → yoga_state
    ("23:30", "AI决策(晚)",      "select", "brain-eve"), # 集齐所有情报 → 次日战术决策
    ("23:40", "每日投研报告(P7)",  "intel",  "daily-report"),  # P7: 研报汇编
]


def _log(msg, level="INFO"):
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{ts}] [{level}] ⏰ {msg}", flush=True)


def _is_trading_day() -> bool:
    """判断是否交易日（简易版：周一到周五）"""
    wd = datetime.datetime.now().weekday()
    return wd < 5  # 0=Mon, 4=Fri


# 任务超时配置（秒）
TASK_TIMEOUT = {
    "data": 300,
    "morning": 600,     # 盘前情报含AI调用        # 数据刷新 5min
    "narrative": 600,   # 叙事引擎 10min（含AI调用）
    "emotion": 120,     # 情绪阶段判断 2min
    "auction-warmup": 60,  # V12.8 竞价预热 1min
    "brain": 600,       # AI决策 10min
    "brain-eve": 600,   # AI决策(晚) 10min
    "pipeline": 300,    # 选股管线 5min
    "evening": 600,     # 盘后情报 10min
    "feed": 300,        # Feed编译 5min
    "news": 900,        # 消息雷达 15min（含大量AI调用）
    "finbert": 120,     # FinBERT评分 2min
    "volatility": 120,  # GARCH波动率 2min
    "signal-track": 300, # 信号追踪 5min
    "evolution": 180,    # 自进化分析 3min
    "daily-report": 180,
    "morning-ferment": 180,  # P8 晨间发酵 3min
    "logic-screen": 120,
    "capital-convergence": 180,
    "overnight-news": 120,
    "narrative-confirm": 60,   # V14.1 竞价叙事确认 1min
    "nextday-confirm": 60,     # V14.1 次日确认 1min
    "leader-scan": 90,         # V14.1 龙头扫描 1.5min
    "concept-cache": 600,      # V14.1 概念板块缓存 10min
    "holder-monitor": 120,    # V14.1 增减持监测 2min      # V14.1 概念板块缓存 10min         # V14.1 龙头扫描 1.5min
      # 隔夜新闻采集 2min  # P12 资金合力 3min     # P9 逻辑线选股 2min # 研报生成 3min
}
DEFAULT_TIMEOUT = 300   # 默认 5min

# V14.3++ P2: 任务依赖关系（前置任务必须在当天已完成才触发后续任务）
TASK_DEPS = {
    "narrative": "evening",       # 叙事推演 依赖 盘后情报编译
    "brain-eve": "pipeline",      # Brain决策 依赖 选股管线
}


def _run_task(engine_name: str, method: str) -> bool:
    """执行引擎任务（带超时保护）"""
    import subprocess

    engine_map = {
        "intel":  "yoga_engine_intel.py",
        "select": "yoga_engine_select.py",
        "trade":  "yoga_engine_trade.py",
    }
    script = engine_map.get(engine_name)
    if not script:
        _log(f"未知引擎: {engine_name}", "ERROR")
        return False

    cmd = f"cd {BASE_PATH} && python3 {script} {method}"
    timeout = TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT)
    _log(f"▶ 执行: {cmd} (超时={timeout}s)")

    try:
        result = subprocess.run(
            cmd, shell=True,
            timeout=timeout,
            capture_output=False,
        )
        ok = result.returncode == 0
        if not ok:
            _log(f"❌ 任务失败 (exit={result.returncode}): {engine_name}.{method}", "ERROR")
        return ok
    except subprocess.TimeoutExpired:
        _log(f"⏰ 任务超时({timeout}s)被kill: {engine_name}.{method}", "ERROR")
        return False
    except Exception as e:
        _log(f"❌ 任务异常: {engine_name}.{method}: {e}", "ERROR")
        return False


# ============================================================
#  调度循环
# ============================================================

def run_scheduler():
    """主调度循环"""
    # PID锁：新实例自动接管旧实例（防止孤儿进程阻塞 systemd）
    import atexit, signal as _sig
    pid_file = BASE_PATH + "/.scheduler.pid"
    if os.path.exists(pid_file):
        try:
            old_pid = int(open(pid_file).read().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, 0)  # 检查旧进程是否存活
                _log(f"⚠️ 发现旧调度器(PID={old_pid})，正在接管...")
                try:
                    os.kill(old_pid, _sig.SIGTERM)
                    import time as _t
                    for _ in range(30):  # 最多等3秒
                        _t.sleep(0.1)
                        try:
                            os.kill(old_pid, 0)
                        except ProcessLookupError:
                            break
                    else:
                        os.kill(old_pid, _sig.SIGKILL)  # 3秒还没退就强杀
                except ProcessLookupError:
                    pass
                _log(f"✅ 旧调度器(PID={old_pid})已终止，新实例接管")
        except (ProcessLookupError, ValueError):
            pass
    open(pid_file, "w").write(str(os.getpid()))
    atexit.register(lambda: os.path.exists(pid_file) and os.remove(pid_file))
    _log("🧘 YOGA V12 Scheduler 启动")
    yoga_state.print_status()

    executed_today = set()

    while True:
        now = datetime.datetime.now()
        today_str = now.strftime('%Y%m%d')
        current_time = now.strftime('%H:%M')

        # 日期切换时重置
        if not any(today_str in k for k in executed_today) and executed_today:
            _log(f"📅 新的一天: {today_str}")
            executed_today.clear()

        # 非交易日跳过盘中任务
        is_trading = _is_trading_day()

        for sched_time, task_name, engine, method in SCHEDULE:
            task_key = f"{today_str}_{sched_time}_{task_name}"
            if task_key in executed_today:
                continue

            # 2026-04-01 fix: 每次重新获取当前时间，防止长耗时任务阻塞后错过后续任务
            current_time = datetime.datetime.now().strftime('%H:%M')

            # 匹配：精确匹配 或 错过后3分钟内追赶
            def _time_match(sched, cur):
                if sched == cur:
                    return True
                try:
                    sh, sm = int(sched[:2]), int(sched[3:])
                    ch, cm = int(cur[:2]), int(cur[3:])
                    diff = (ch * 60 + cm) - (sh * 60 + sm)
                    return 0 < diff <= 3  # 错过3分钟内仍可追赶
                except:
                    return False

            if _time_match(sched_time, current_time):
                # 盘中任务仅交易日运行
                if not is_trading and sched_time >= "09:20" and sched_time <= "15:00":
                    _log(f"⏭ 非交易日跳过: {task_name}")
                    executed_today.add(task_key)
                    continue

                # V14.3++ P2: 前置依赖检查
                dep_method = TASK_DEPS.get(method)
                if dep_method:
                    dep_done = any(dep_method in k for k in executed_today)
                    if not dep_done:
                        _log(f"\u23f3 \u7b49\u5f85\u524d\u7f6e\u4efb\u52a1: {task_name} \u4f9d\u8d56 {dep_method}")
                        import time as _tw
                        _tw.sleep(120)

                _log(f"🔔 触发: [{sched_time}] {task_name}")
                ok = _run_task(engine, method)
                executed_today.add(task_key)

                if not ok:
                    # V12.6: 失败自动重试（5分钟后重试1次）
                    retry_key = f"{task_key}_retry"
                    if retry_key not in executed_today:
                        _log(f"🔄 任务失败，5分钟后自动重试: {task_name}")
                        import threading
                        def _delayed_retry(eng=engine, meth=method, tname=task_name, rk=retry_key):
                            import time as _t
                            _t.sleep(300)  # 等5分钟
                            _log(f"🔄 重试中: {tname}")
                            ok2 = _run_task(eng, meth)
                            executed_today.add(rk)
                            if not ok2:
                                _log(f"❌ 重试仍失败: {tname}", "ERROR")
                                try:
                                    from jaeger_core import push_wechat
                                    push_wechat(f"🚨 YOGA | 任务重试仍失败", f"{tname} ({eng}.{meth})\n请人工检查")
                                except Exception:
                                    pass
                            else:
                                _log(f"✅ 重试成功: {tname}")
                        t = threading.Thread(target=_delayed_retry, daemon=True)
                        t.start()
                    else:
                        # 已经重试过了，推送告警
                        try:
                            from jaeger_core import push_wechat
                            push_wechat(f"⚠️ YOGA | 任务失败", f"{task_name} ({engine}.{method})")
                        except Exception:
                            pass

        time.sleep(30)  # 30秒检查一次


# ============================================================
#  CLI
# ============================================================

def list_schedule():
    """打印时刻表"""
    print(f"\n{'='*60}")
    print(f"⏰ YOGA V12 时刻表 ({len(SCHEDULE)} 个任务)")
    print(f"{'='*60}")

    current = datetime.datetime.now().strftime('%H:%M')
    for t, name, engine, method in SCHEDULE:
        marker = " 👈 NOW" if t == current else ""
        print(f"  {t}  {name:<18} → {engine}.{method}{marker}")

    print(f"{'='*60}\n")


if __name__ == '__main__':
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == 'list':
            list_schedule()
        elif cmd == 'status':
            yoga_state.print_status()
        elif cmd == 'run' and len(sys.argv) > 2:
            # 手动执行: python3 yoga_scheduler.py run select.pipeline
            parts = sys.argv[2].split('.')
            if len(parts) == 2:
                _run_task(parts[0], parts[1])
            else:
                print("格式: python3 yoga_scheduler.py run <engine>.<method>")
                print("示例: python3 yoga_scheduler.py run select.pipeline")
        elif cmd == '--daemon':
            # 后台守护模式
            _log("以守护模式启动...")
            run_scheduler()
        else:
            print("用法:")
            print("  python3 yoga_scheduler.py              # 前台运行")
            print("  python3 yoga_scheduler.py --daemon      # 后台运行")
            print("  python3 yoga_scheduler.py list           # 时刻表")
            print("  python3 yoga_scheduler.py status         # 系统状态")
            print("  python3 yoga_scheduler.py run <e>.<m>    # 手动执行")
    else:
        run_scheduler()
