#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 yoga_engine_intel.py — V12 情报引擎
============================================================
合并模块: yoga_intel(1990) + yoga_feed(551) + jaeger_regime(457)
         + jaeger_news_radar(582) + factor_scorer(373)
         + jaeger_stock_analyzer(469) + jaeger_sector(860)
         + jaeger_data_hub(798) + jaeger_0_preparer
         + jaeger_earnings_catalyst + jaeger_swan_watch
         + jaeger_datasource_doctor

职责: 回答"大盘环境如何？有什么情报？" → 写入 yoga_state
============================================================
"""
import os, time, sys, datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

import yoga_state

def _log(msg):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 📡 [Intel] {msg}", flush=True)


# ============================================================
#  盘前情报 (08:20-08:55)
# ============================================================

def compile_morning():
    """盘前情报编译: Feed编译 + 数据刷新 + 全球联动"""
    _log("盘前情报编译...")

    # 全球联动检测 (美股收盘后第一时间)
    try:
        _log("全球联动信号检测...")
        os.system(f"cd {BASE_PATH} && python3 jaeger_global_linkage.py")
    except Exception as e:
        _log(f"联动检测失败: {e}")

    # 1. Feed 编译 (确保 brief 就绪)
    try:
        from yoga_intel import compile_brief
        brief = compile_brief()
        _log(f"Brief 编译完成: {brief.get('compiled_at', '?')}")

        # 将 intel 写入 state
        intel_data = brief.get('intelligence', {})
        yoga_state.update_intel({
            'hot_sectors': intel_data.get('hot_sectors', []),
            'weak_sectors': intel_data.get('weak_sectors', []),
            'risk_warnings': intel_data.get('risk_warnings', []),
            'opportunities': intel_data.get('opportunities', []),
            'ai_summary': intel_data.get('ai_summary', ''),
        })
    except Exception as e:
        _log(f"Brief 编译失败: {e}")


def run_data_refresh():
    """08:25 数据刷新"""
    _log("数据刷新...")
    try:
        os.system(f"cd {BASE_PATH} && python3 jaeger_data_hub.py")
        _log("数据刷新完成")
    except Exception as e:
        _log(f"数据刷新失败: {e}")


def run_doctor(push=True):
    """08:35/19:55 系统巡检 + V12.6 自修复"""
    _log("系统巡检...")
    flag = "--push" if push else ""
    os.system(f"cd {BASE_PATH} && python3 jaeger_datasource_doctor.py {flag}")
    # V12.6: 巡检后自动修复
    _log("巡检后触发自修复...")
    run_self_heal()


def run_news_radar():
    """08:55/12:00/19:45 消息雷达"""
    _log("消息雷达扫描...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_news_radar.py")


# ============================================================
#  盘后情报 (18:00-19:55)
# ============================================================

def compile_evening():
    """盘后情报全流水线"""
    _log("盘后情报流水线启动...")

    # 1. Preparer + Regime
    _log("1/6 数据准备...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_0_preparer.py")

    _log("2/6 Regime 评分...")
    try:
        os.system(f"cd {BASE_PATH} && python3 jaeger_regime.py")
        # 读取 regime 并写入 state
        regime_data = yoga_state._safe_read(os.path.join(BASE_PATH, 'regime_today.json'), {})
        if regime_data:
            score = regime_data.get('score', 50)
            rtype = regime_data.get('regime_type', 'OSCILLATION')
            yoga_state.update_regime({
                'score': score,
                'type': rtype,
                'desc': regime_data.get('description', ''),
                'max_position': 0.6 if score >= 65 else (0.2 if score < 45 else 0.4),
                'single_max': 0.3 if score >= 65 else (0.1 if score < 45 else 0.2),
            })
            _log(f"Regime: {rtype} ({score}分)")
    except Exception as e:
        _log(f"Regime 失败: {e}")

    # 2. 策略扫描
    _log("3/6 策略扫描 (TrendRider/DragonReturn)...")
    # [HOTFIX] S1已由17:30调度器独立执行，此处删除重复调用
    # os.system(f"cd {BASE_PATH} && python3 jaeger_trend_rider.py")
    # [HOTFIX] S2已由18:00调度器独立执行，此处删除重复调用
    # os.system(f"cd {BASE_PATH} && python3 jaeger_dragon_return.py")

    # 3. 聚合
    _log("4/6 聚合编排...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_confluence.py")
    os.system(f"cd {BASE_PATH} && python3 jaeger_orchestrator.py")

    # 4. 板块/黑天鹅/财报
    _log("5/6 板块轮动+风险预警...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_sector.py")
    os.system(f"cd {BASE_PATH} && python3 jaeger_swan_watch.py")
    os.system(f"cd {BASE_PATH} && python3 jaeger_earnings_catalyst.py")

    # 5. 消息+巡检
    _log("6/6 消息雷达+收盘巡检...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_news_radar.py")
    os.system(f"cd {BASE_PATH} && python3 jaeger_datasource_doctor.py --push")

    # 修复4: 盘后追加联动检测（日间新闻触发）
    _log("全球联动信号更新(盘后)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_global_linkage.py")

    _log("✅ 盘后情报流水线完成 (叙事推演由19:10独立任务执行)")


def compile_feed():
    """22:30 Feed AI 编译"""
    _log("Feed AI 编译...")
    try:
        from yoga_intel import compile_brief
        brief = compile_brief()
        intel_data = brief.get('intelligence', {})
        yoga_state.update_intel({
            'hot_sectors': intel_data.get('hot_sectors', []),
            'risk_warnings': intel_data.get('risk_warnings', []),
            'opportunities': intel_data.get('opportunities', []),
            'ai_summary': intel_data.get('ai_summary', ''),
        })
        _log(f"✅ Feed 编译完成")
    except Exception as e:
        _log(f"Feed 编译失败: {e}")


# ============================================================
#  CLI
# ============================================================



def run_narrative():
    """V12.6 市场叙事推演（独立任务）"""
    _log("市场叙事推演(V2.0 AI全局逻辑)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_narrative_engine.py")


def run_volatility():
    """P6.3 GARCH 波动率预测"""
    _log("📈 波动率预测(P6.3)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_volatility.py")


def run_daily_report():
    """P7 每日投研报告生成"""
    _log("📋 每日投研报告(P7)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_daily_report.py")


def run_finbert_scorer():
    """P6.1 FinBERT 新闻情绪预筛选（进程隔离，用完释放内存）"""
    _log("🧠 FinBERT 情绪评分(P6.1)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_finbert_scorer.py")


def run_signal_tracker():
    """P5.1 信号生命周期追踪（叙事推演之后）"""
    _log("📡 信号追踪(P5.1)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_signal_tracker.py")


def run_evolution():
    """V13.5 自进化引擎（信号追踪之后）"""
    _log("🧬 自进化分析(V13.5)...")
    os.system(f"cd {BASE_PATH} && python3 yoga_evolution.py --lookback 14")



def run_pick_result():
    """V14.3++ 信号验证: 回填 pick.json 的 result"""
    _log("📊 信号验证写回...")
    ret = os.system(f"cd {BASE_PATH} && python3 jaeger_pick_result.py")
    ok = (ret == 0)
    if ok:
        _log("✅ 信号验证完成")
    return ok

def run_narrative_mine():
    """V14.4 叙事选股: 从消息预判中挖掘候选股"""
    _log("🔮 叙事选股挖掘...")
    ret = os.system(f"cd {BASE_PATH} && python3 jaeger_narrative_miner.py")
    ok = (ret == 0)
    if ok:
        _log("✅ 叙事选股完成")
    return ok

def run_cleanup():
    """V12.6 系统自动清理（凌晨3点运行）"""
    import glob
    _log("🧹 系统自动清理开始...")

    cleaned = 0
    cutoff = time.time() - 30 * 86400  # 30天前

    # 清理 track 目录旧文件
    track_path = os.path.join(BASE_PATH, 'track')
    for pattern in ['*_2025*.json', '*_2026*.json']:  # V14.3++ 全量日期文件清理
        for f in glob.glob(os.path.join(track_path, pattern)):
            if os.path.getmtime(f) < cutoff:
                os.remove(f)
                cleaned += 1

    # 清理旧日志（保留最近7天）
    log_cutoff = time.time() - 7 * 86400
    log_path = os.path.join(BASE_PATH, 'logs')
    if os.path.isdir(log_path):
        for f in glob.glob(os.path.join(log_path, 'yoga_*.log')):
            if os.path.getmtime(f) < log_cutoff:
                size_mb = os.path.getsize(f) / 1024 / 1024
                os.remove(f)
                cleaned += 1
                _log(f"  🗑️ 删除旧日志: {os.path.basename(f)} ({size_mb:.1f}MB)")

    # 裁剪过大的日志文件（>50MB截断保留最后10MB）
    for logfile in ['scheduler.log', 'sentinel_service.log', 'sentinel.log']:
        lf = os.path.join(log_path, logfile)
        if os.path.exists(lf) and os.path.getsize(lf) > 50 * 1024 * 1024:
            _log(f"  ✂️ 日志过大，截断: {logfile}")
            with open(lf, 'rb') as fh:
                fh.seek(-10 * 1024 * 1024, 2)  # 保留最后10MB
                tail = fh.read()
            with open(lf, 'wb') as fh:
                fh.write(tail)
            cleaned += 1

    _log(f"🧹 清理完成: 清理了 {cleaned} 个文件/日志")


def run_self_heal():
    """V12.6 自修复巡检（由 doctor 触发）"""
    import subprocess as sp
    _log("🔧 自修复巡检...")
    healed = 0
    issues = []

    # 1. 检查 relay_server 进程
    try:
        result = sp.run(['pgrep', '-f', 'relay_server.py'],
                        capture_output=True, text=True, timeout=5)
        if not result.stdout.strip():
            _log("  🔧 relay_server 未运行，自动重启...")
            sp.Popen(
                f"cd {BASE_PATH} && nohup python3 relay_server.py > /dev/null 2>&1 &",
                shell=True
            )
            time.sleep(3)
            # 验证
            result2 = sp.run(['pgrep', '-f', 'relay_server.py'],
                             capture_output=True, text=True, timeout=5)
            if result2.stdout.strip():
                _log("  ✅ relay_server 重启成功")
                healed += 1
            else:
                _log("  ❌ relay_server 重启失败")
                issues.append("relay_server 重启失败")
        else:
            _log(f"  ✅ relay_server 正常 (PID={result.stdout.strip()})")
    except Exception as e:
        _log(f"  ⚠️ relay检查异常: {e}")

    # 2. 检查关键文件新鲜度（如 sector_filter 超过24h没更新 → 重跑 evening）
    track_path = os.path.join(BASE_PATH, 'track')
    today = datetime.datetime.now().strftime('%Y%m%d')
    stale_files = {
        'market_regime.json': ('intel', 'evening'),
        'sector_filter.json': ('intel', 'evening'),
    }
    for fname, (eng, method) in stale_files.items():
        fpath = os.path.join(track_path, fname)
        if os.path.exists(fpath):
            age_hours = (time.time() - os.path.getmtime(fpath)) / 3600
            if age_hours > 28:  # 超过28小时（交易日间隔）
                _log(f"  🔧 {fname} 已过期({age_hours:.0f}h)，触发重跑 {eng}.{method}")
                os.system(f"cd {BASE_PATH} && python3 yoga_engine_intel.py {method}")
                healed += 1
        else:
            _log(f"  ⚠️ {fname} 不存在")
            issues.append(f"{fname} 不存在")

    # 3. 检查磁盘空间
    stat = os.statvfs(BASE_PATH)
    free_gb = stat.f_frsize * stat.f_bavail / 1024**3
    if free_gb < 5:
        _log(f"  🔧 磁盘空间不足({free_gb:.1f}GB)，触发紧急清理")
        run_cleanup()
        healed += 1

    # 推送修复结果
    if healed > 0 or issues:
        try:
            from jaeger_core import push_wechat
            msg = f"修复了 {healed} 项问题"
            if issues:
                msg += f"\n未能修复: {', '.join(issues)}"
            push_wechat("🔧 YOGA 自修复报告", msg)
        except Exception:
            pass

    _log(f"🔧 自修复完成: 修复 {healed} 项, 遗留 {len(issues)} 项")

def run_emotion_phase():
    """情绪阶段判断 — 写入 track/market_regime.json emotion_phase 字段"""
    _log("情绪阶段判断...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_emotion_phase.py")

def run_linkage():
    """全球联动信号检测"""
    _log("全球联动信号检测...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_global_linkage.py")







def run_narrative_confirm():
    """V14.1: 09:25 竞价叙事确认"""
    _log("🔮 竞价叙事确认...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_narrative_tracker.py confirm")

def run_leader_scan():
    """V14.1: 盘中龙头扫描(15min)"""
    _log("👑 龙头扫描...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_narrative_tracker.py scan")

def run_nextday_confirm():
    """V14.1: 09:26 次日确认"""
    _log("📋 次日确认...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_narrative_tracker.py nextday")

def run_holder_monitor():
    """V14.1: 增减持/回购监测"""
    os.system(f"cd {BASE_PATH} && python3 jaeger_holder_monitor.py")

def run_concept_cache():
    """V14.1: 更新概念板块缓存"""
    os.system(f"cd {BASE_PATH} && python3 jaeger_concept_cache.py")

def run_intraday_radar():
    """V14.3++ 盘中快讯雷达（10:30/11:25/13:45）"""
    _log("📡 盘中快讯雷达...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_intraday_radar.py")


def run_post_market_news():
    """V14.3++ 盘后新闻快采（16:00）"""
    _log("📰 盘后新闻快采...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_intraday_radar.py --post-market")


def run_overnight_news():
    _log('隔夜新闻采集...')
    os.system(f'cd {BASE_PATH} && python3 jaeger_overnight_news.py')



def run_morning_ferment():
    """P8 晨间发酵推演（V13.1新增）"""
    _log("🌅 晨间发酵推演(P8)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_morning_narrative.py")


def run_capital_convergence():
    """P12 资金合力检测（V13.1新增）"""
    _log("💰 资金合力检测(P12)...")
    os.system(f"cd {BASE_PATH} && python3 jaeger_capital_convergence.py")

if __name__ == '__main__':
    import sys
    cmds = {
        'morning': compile_morning,
        'evening': compile_evening,
        'feed': compile_feed,
        'news': run_news_radar,
        'doctor': run_doctor,
        'data': run_data_refresh,
        'linkage': run_linkage,
        'narrative': run_narrative,
        'volatility': run_volatility,
        'daily-report': run_daily_report,
        'finbert': run_finbert_scorer,
        'signal-track': run_signal_tracker,
        'evolution': run_evolution,
        'emotion': run_emotion_phase,
        'cleanup': run_cleanup,
        'pick-result': run_pick_result,
        'narrative-mine': run_narrative_mine,
        'self-heal': run_self_heal,
        'intraday-radar': run_intraday_radar,
        'post-market-news': run_post_market_news,
        'overnight-news': run_overnight_news,
        'morning-ferment': run_morning_ferment,
        'capital-convergence': run_capital_convergence,
        'concept-cache': run_concept_cache,
        'holder-monitor': run_holder_monitor,
        'narrative-confirm': run_narrative_confirm,
        'leader-scan': run_leader_scan,
        'nextday-confirm': run_nextday_confirm,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        cmds[sys.argv[1]]()
    else:
        print("用法: python3 yoga_engine_intel.py [morning|evening|feed|news|doctor|data|narrative|emotion|linkage|cleanup|self-heal]")



