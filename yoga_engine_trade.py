#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⚔️ yoga_engine_trade.py — V12.1 交易引擎
============================================================
合并模块: jaeger_monitor(539) + jaeger_confirm(577)
         + jaeger_sentinel(2258) + jaeger_resonance(1004)
         + jaeger_sentinel_alerts + jaeger_sentinel_kline

职责: 回答"每只股该怎么操作？" → 盘中监控+实时推送

V23.2变更: tick拆分为health/resonance/watchdog三个独立命令
============================================================
"""
import os, sys, datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

import yoga_state
from yoga_runtime import run_python_script

def _log(msg):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] ⚔️ [Trade] {msg}", flush=True)


def _run(script, args="", timeout=120):
    result = run_python_script(script, args, timeout=timeout, cwd=BASE_PATH, python=sys.executable, log=_log)
    if result.timed_out:
        _log(f"❌ {script} 超时({timeout}s)，已终止进程组")
    elif result.missing:
        _log(f"❌ 缺少脚本: {result.missing}")
    elif not result.ok:
        _log(f"❌ {script} 失败 exit={result.returncode}")
    return result.ok


# ============================================================
#  盘中监控
# ============================================================

def start_monitoring():
    """09:30 开盘监控: 读取 yoga_state 获取监控列表"""
    _log("开盘监控启动...")
    state = yoga_state.load()
    top10 = state.get('top10', [])
    positions = state.get('positions', [])
    regime = state.get('regime', {})

    _log(f"监控池: Top {len(top10)} + 持仓 {len(positions)} | "
         f"Regime: {regime.get('type','?')} ({regime.get('score','?')}分)")

    # 启动 Sentinel 和 Monitor
    return _run("jaeger_sentinel.py", timeout=300)


def run_health_check():
    """每30分钟体检"""
    _log("体检...")
    return _run("jaeger_monitor.py")


def run_resonance():
    """共振检测"""
    _log("共振信号检测...")
    return _run("jaeger_resonance.py", "--once")


# ============================================================
#  确认建仓
# ============================================================

def confirm_position(ts_code: str = None):
    """确认买入信号"""
    _log(f"建仓确认: {ts_code or '全部'}...")
    args = f"--code {ts_code}" if ts_code else ""
    return _run("jaeger_confirm.py", args)


# ============================================================
#  全流程
# ============================================================

def run_morning_session():
    """盘前交易引擎: 启动哨兵 + 监控"""
    _log("=== 盘前交易引擎 ===")
    state = yoga_state.load()
    codes = yoga_state.get_all_watch_codes()
    _log(f"监控 {len(codes)} 只: {', '.join(codes[:5])}{'...' if len(codes)>5 else ''}")
    return start_monitoring()



# -- V16.0: hunter tick + live risk --
# V23.2: hunter-tick不再内部调用tick(已拆分为独立任务)
def run_hunter_tick():
    """L3 pullback check + live risk shield (不含体检)"""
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
        return False
    return True


# -- V23.2: 看门狗独立命令 --
def run_watchdog():
    """Top10 候选股进场信号监控"""
    _log("看门狗启动...")
    try:
        import importlib.util, os
        spec = importlib.util.spec_from_file_location(
            "jaeger_watchdog",
            os.path.join(os.path.dirname(__file__), "jaeger_watchdog.py")
        )
        wd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wd)
        wd.run_watch()
        return True
    except Exception as e:
        _log(f"Watchdog 异常: {e}")
        return False


def run_intraday_tick():
    """盘中 tick: 体检 + 共振 + Top10 进场信号监控 (保留兼容，调度器不再使用)"""
    ok = run_health_check()
    ok = run_resonance() and ok
    # === Watchdog: Top10 候选股进场信号 ===
    try:
        import importlib.util, os
        spec = importlib.util.spec_from_file_location(
            "jaeger_watchdog",
            os.path.join(os.path.dirname(__file__), "jaeger_watchdog.py")
        )
        wd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wd)
        wd.run_watch()
    except Exception as e:
        _log(f"Watchdog 异常（不影响主流程）: {e}")
    return ok


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    cmds = {
        'monitor': start_monitoring,
        'health': run_health_check,
        'resonance': run_resonance,
        'watchdog': run_watchdog,
        'confirm': confirm_position,
        'morning': run_morning_session,
        'hunter-tick': run_hunter_tick,
        'tick': run_intraday_tick,   # 保留兼容，但调度器不再使用
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        ok = cmds[sys.argv[1]]()
        if ok is not True:
            raise SystemExit(1)
    else:
        print("用法: python3 yoga_engine_trade.py [monitor|health|resonance|watchdog|confirm|morning|tick]")
        raise SystemExit(2)
