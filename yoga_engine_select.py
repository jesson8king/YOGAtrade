#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_engine_select.py — V12 选股引擎
============================================================
合并模块: stock_pipeline(484) + yoga_brain_v3(955)
         + jaeger_v28_scanner(494)
         + jaeger_trend_rider(1177) + jaeger_dragon_return(817)
         + jaeger_hunter(976) + watchlist_pruner(601)

职责: 回答"监控哪些股票？" → 写入 yoga_state.top10
============================================================
"""
import os, sys, datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

import yoga_state
from yoga_runtime import run_python_script

def _log(msg):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 🎯 [Select] {msg}", flush=True)


def _run(script, args="", timeout=180):
    """运行子模块，捕获退出码"""
    result = run_python_script(script, args, timeout=timeout, cwd=BASE_PATH, python=sys.executable, log=_log)
    if result.timed_out:
        _log(f"❌ {script} 超时({timeout}s)，已终止进程组")
    elif result.missing:
        _log(f"❌ 缺少脚本: {result.missing}")
    elif not result.ok:
        _log(f"❌ {script} 失败 exit={result.returncode}")
    return result.ok


def _s7_cache_file_exists(trade_date, name):
    day_dir = os.path.join(BASE_PATH, "daily_cache", trade_date)
    return any(os.path.exists(os.path.join(day_dir, f"{name}.{ext}")) for ext in ("parquet", "csv"))


def _ensure_s7_daily_cache():
    trade_date = datetime.datetime.now().strftime("%Y%m%d")
    if _s7_cache_file_exists(trade_date, "daily") and _s7_cache_file_exists(trade_date, "daily_basic"):
        _log(f"S7 日级真值缓存已就绪: {trade_date}")
        return
    try:
        from jaeger_data_hub import prefetch_daily

        ok = prefetch_daily(trade_date)
        _log(f"S7 日级真值缓存预取: {'ok' if ok else 'not_ready'} date={trade_date}")
    except Exception as exc:
        _log(f"⚠️ S7 日级真值缓存预取失败: {exc}")


# ============================================================
#  选股管线 (21:50)
# ============================================================

def run_pipeline(top_n=10, push=True):
    """盘后选股管线: 三源汇聚 → 评分 → Top 10 → yoga_state"""
    _log(f"选股管线启动 (Top {top_n})...")

    # Pipeline 内部已通过 yoga_state 写入
    push_flag = "--push" if push else ""
    ok = _run("stock_pipeline.py", f"--top {top_n} {push_flag}")

    if ok:
        state = yoga_state.load()
        _log(f"✅ 管线完成: Top {len(state.get('top10',[]))} + 持仓 {len(state.get('positions',[]))}")
    else:
        _log("❌ 管线执行失败")
    return ok


# ============================================================
#  盘前扫描 (09:25)
# ============================================================

def auction_warmup():
    """V12.8 竞价快照预热: 09:20 运行，为封单趋势提供基线快照"""
    _log("竞价快照预热 (09:20)...")
    ok = _run("jaeger_auction_warmup.py", timeout=45)
    if ok:
        _log("✅ 竞价预热完成，封单基线已存储")
    return ok


def scan_auction():
    """竞价扫描: 09:25 竞价结束后立即运行"""
    _log("竞价扫描...")
    ok = _run("jaeger_v28_scanner.py", timeout=60)
    if ok:
        _log("✅ 竞价扫描完成")
    return ok


# ============================================================
#  AI 决策 (09:26 + 22:00)
# ============================================================

def run_s7_catalyst():
    """V12.4: S7催化剂猎手 — 热门板块补涨扫描"""
    _ensure_s7_daily_cache()
    args = "--push"
    ok = _run("strategy_s7_catalyst.py", args, timeout=180)
    if ok:
        _log("✅ S7 催化剂猎手完成")
    return ok


def brain_morning():
    """早场 AI 决策: 读取 scanner 结果 + yoga_state Top 10 → 生成买入建议"""
    _log("早场 AI 决策...")
    ok = _run("yoga_brain_v3.py", timeout=600)
    if ok:
        _log("✅ 早场决策完成")
    return ok


def brain_evening():
    """V21.1: 晚场 AI 决策 — 终审文件优先 + 主 Brain 降级"""
    import json
    _log("晚场 AI 决策 (V21.1 终审文件优先)...")
    today = datetime.datetime.now().strftime('%Y%m%d')
    review_file = os.path.join(BASE_PATH, 'track', f'brain_evening_{today}_review.json')
    legacy_opus_file = os.path.join(BASE_PATH, 'track', f'brain_evening_{today}_opus.json')
    main_file = os.path.join(BASE_PATH, 'track', f'brain_evening_{today}.json')

    # 1. 优先检查终审决策文件
    selected_review_file = review_file if os.path.exists(review_file) else legacy_opus_file
    if os.path.exists(selected_review_file):
        try:
            with open(selected_review_file, 'r', encoding='utf-8') as f:
                review_data = json.load(f)
            if review_data.get('success') is False:
                _log(f"⚠️ 终审文件存在但失败: {review_data.get('failure_reason', '?')}，降级到主 Brain")
                raise ValueError(f"final review unavailable: {review_data.get('failure_reason', '?')}")
            picks = review_data.get('decision', {}).get('picks', [])
            if picks:
                review_data['activated_by'] = 'brain_evening'
                with open(main_file, 'w', encoding='utf-8') as f:
                    json.dump(review_data, f, ensure_ascii=False, indent=2)
                _log(f"✅ 晚场终审决策激活! {len(picks)}只候选 → {main_file}")
                try:
                    from jaeger_core import push_wechat
                    ai_result = review_data.get('ai_result', '')[:500]
                    push_wechat("🧠 晚场终审决策", ai_result)
                except Exception:
                    pass
                return True
        except Exception as e:
            _log(f"⚠️ 终审文件读取失败: {e}，降级到主 Brain")

    # 2. 降级: Qwen-Max
    _log("📡 终审决策不可用，降级到主 Brain...")
    ok = _run("yoga_brain_v3.py", "--mode=evening", timeout=600)
    if ok:
        _log("✅ 晚场决策完成 (DeepSeek降级)")
    else:
        _log("❌ DeepSeek/Qwen 也失败，今日无AI决策")
    return ok


def opus_brain_generate():
    """V22.1: 晚场终审生成器，在 brain-eve 之前产出终审文件。"""
    _log("🧠 晚场终审启动 (V22.1)...")
    try:
        from final_review_brain import generate_final_review_decision
        ok = generate_final_review_decision()
        if ok:
            _log("✅ 晚场终审决策已生成")
        else:
            _log("⚠️ 晚场终审失败（API/网络），23:30 brain-eve 将降级到主 Brain")
        return ok
    except Exception as e:
        _log(f"❌ 晚场终审异常: {e}")
        return False



# ============================================================
#  策略扫描 (17:30 / 18:00 / 18:30) — Tushare 17:00后数据就绪
# ============================================================

def run_strategy_s1():
    """S1 趋势骑手: 趋势多头 + 均线排列选股"""
    _log("S1 TrendRider 扫描...")
    ok = _run("jaeger_trend_rider.py", timeout=300)
    if ok:
        _log("✅ S1 TrendRider 完成")
    return ok


def run_strategy_s2():
    """S2 龙回头: 强势回踩 + 缩量反弹选股"""
    _log("S2 DragonReturn 扫描...")
    ok = _run("jaeger_dragon_return.py", timeout=300)
    if ok:
        _log("✅ S2 DragonReturn 完成")
    return ok


def run_strategy_s6():
    """S6 猎人: 尾盘异动 + 涨停预判选股"""
    _log("S6 Hunter 扫描...")
    ok = _run("jaeger_hunter.py", timeout=300)
    if ok:
        _log("✅ S6 Hunter 完成")
    return ok


# ============================================================
#  候选精简 (22:45)
# ============================================================

def prune_watchlist():
    """精简 Watchlist: AI 六维度评分 → TOP 10"""
    _log("Watchlist 精简...")
    ok = _run("watchlist_pruner.py", timeout=600)
    if ok:
        _log("✅ Watchlist 精简完成")
    return ok


# ============================================================
#  全流程 (一键执行)
# ============================================================

def run_evening_full():
    """盘后全流程: pipeline → brain → pruner"""
    _log("=== 盘后选股全流程 ===")
    if not run_pipeline(top_n=10, push=True):
        return False
    if not brain_evening():
        return False
    if not prune_watchlist():
        return False
    _log("=== 盘后选股全流程完成 ===")
    return True


def run_morning_full():
    """盘前全流程: scanner → brain"""
    _log("=== 盘前决策全流程 ===")
    if not scan_auction():
        return False
    if not brain_morning():
        return False
    _log("=== 盘前决策全流程完成 ===")
    return True


# ============================================================
#  CLI
# ============================================================


def run_logic_screen():
    """P9 逻辑线选股推荐（V13.1新增）"""
    _log("🎯 逻辑线选股推荐(P9)...")
    return _run("jaeger_logic_screener.py", timeout=120)

if __name__ == '__main__':
    cmds = {
        'strategy-s1': run_strategy_s1,
        'strategy-s2': run_strategy_s2,
        'strategy-s6': run_strategy_s6,
        'pipeline': lambda: run_pipeline(),
        's7-catalyst': run_s7_catalyst,
        'auction-warmup': auction_warmup,
        'scan': scan_auction,
        'brain': brain_morning,
        'brain-eve': brain_evening,
        'opus-brain': opus_brain_generate,
        'prune': prune_watchlist,
        'evening': run_evening_full,
        'morning': run_morning_full,
        'logic-screen': run_logic_screen,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        ok = cmds[sys.argv[1]]()
        if ok is False:
            raise SystemExit(1)
    else:
        print("用法: python3 yoga_engine_select.py [pipeline|scan|brain|brain-eve|prune|evening|morning]")
        raise SystemExit(2)
