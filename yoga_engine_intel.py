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
import os, time, sys, datetime, tempfile

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
THREE_LINE_QUALIFICATION_MODE = os.environ.get("YOGA_THREE_LINE_QUALIFICATION_MODE", "1") != "0"
ENABLE_NARRATIVE_MINING = False
ENABLE_GLOBAL_LINKAGE = False
sys.path.insert(0, BASE_PATH)

import yoga_state
from yoga_runtime import (
    resolve_python_interpreter,
    run_python_script,
    task_status_is_ok,
    write_task_status,
)

def _log(msg):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 📡 [Intel] {msg}", flush=True)


def _run(script, args="", timeout=300):
    """Run child module with reliable missing-script, timeout and exit-code handling."""
    status_fd, status_path = tempfile.mkstemp(prefix="yoga_task_status_", suffix=".json")
    os.close(status_fd)
    try:
        result = run_python_script(
            script,
            args,
            timeout=timeout,
            cwd=BASE_PATH,
            python=sys.executable,
            log=_log,
            task_status_file=status_path,
        )
    finally:
        if os.path.exists(status_path):
            try:
                os.remove(status_path)
            except OSError:
                pass
    ok = task_status_is_ok(result.task_status) if result.task_status else result.ok
    if result.timed_out:
        _log(f"❌ {script} 超时({timeout}s)，已终止进程组")
    elif result.missing:
        _log(f"❌ 缺少脚本: {result.missing}")
    elif not ok:
        _log(f"❌ {script} 失败 exit={result.returncode}")
    return ok


# ============================================================
#  盘前情报 (08:20-08:55)
# ============================================================

def compile_morning():
    """盘前情报编译: Feed编译 + KPL数据 + 全球联动 [V26: +12个KPL数据源]"""
    _log("盘前情报编译...")

    # [V26] KPL 12个数据源一次性采集
    kpl_intel = {}
    try:
        from kaipanla_client import get_client
        kpl = get_client()
        _log("[V26] KPL情报采集...")
        for name, fn in [
            ("hot_concepts", lambda: kpl.get_ths_hot_concepts()),
            ("hot_stocks", lambda: kpl.get_ths_hot_stocks()),  # [V26] 同花顺热股排行
            ("theme_list", lambda: kpl.get_theme_list()),
            ("northbound", lambda: kpl.get_northbound()),
            ("dragon_tiger", lambda: kpl.get_dragon_tiger_realtime()),
            ("global_indices", lambda: kpl.get_global_indices()),
            ("strength", lambda: kpl.get_comprehensive_strength()),
            ("limit_perf", lambda: kpl.get_limitup_performance()),
            ("limit_expr", lambda: kpl.get_limit_up_expression()),
            ("break_rate_h", lambda: kpl.get_break_rate_history(n=30)),
            ("sentiment_h", lambda: kpl.get_sentiment_history(n=30)),
        ]:
            try:
                kpl_intel[name] = fn()
            except Exception:
                pass
        _log(f"[V26] KPL采集完成: {len(kpl_intel)}个数据源")
    except Exception as e:
        _log(f"[V26] KPL采集失败(降级): {e}")

    # [V27] 注入前一日盘后复盘快照(供Kimi编译"昨→今"对比)
    try:
        import glob as _glob, json as _json
        prev_files = sorted(_glob.glob(os.path.join(BASE_PATH, "track", "kpl_post_review_*.json")))
        if prev_files:
            with open(prev_files[-1], 'r', encoding='utf-8') as _f:
                prev_review = _json.load(_f)
            kpl_intel["yesterday_review"] = {
                "date": prev_review.get("date", ""),
                "limitup": prev_review.get("limitup", {}),
                "money_effect": prev_review.get("money_effect", {}),
                "lianban": prev_review.get("lianban", {}),
                "hot_stocks": prev_review.get("hot_stocks", []),
                "sector_strength": prev_review.get("sector_strength", {}),
            }
            _log(f"[V27] 注入昨日复盘: {prev_review.get('date', '?')}")
    except Exception:
        pass

    # [V26] 用Kimi 200K一次编译KPL情报brief (不分片!)
    if kpl_intel:
        try:
            import json
            # Kimi 200K 窗口，给足120K token的原始数据
            kpl_text = json.dumps(kpl_intel, ensure_ascii=False, default=str)[:120000]
            kpl_prompt = f"""你是A股盘前情报分析师。以下是开盘啦12个实时数据源(含北向资金/龙虎榜/热门概念/同花顺热股/题材/综合强度/封板率历史/情绪历史/涨停表现)。
请一次性编译为今日盘前情报简报(300字以内)，必须包含：
1. 隔夜全球联动信号(1句，重大变动加⚠️)
2. 北向资金动向(1句，含金额)
3. 今日最热概念Top3 + 对应龙头票(列表)
4. 同花顺热股Top5(列表)
5. 市场情绪周期定位(高潮/退潮/冰点/回暖)及30天趋势
6. 封板率趋势(近5天)
7. 操作建议(1句，明确进攻/防守/观望)

数据: {kpl_text}"""
            # 直接调用 Kimi 长上下文链，不经业务层重复适配
            from jaeger_core import call_kimi
            kpl_brief = call_kimi(
                kpl_prompt,
                timeout=45,
                module='EngineIntel-KPLBrief',
                max_tokens=2000,
                model='moonshot-v1-128k',
            )
            if not kpl_brief:
                # 降级: 走通用路由
                _log("[V26] Kimi编译失败，降级至通用路由...")
                from yoga_ai_router import YogaAIRouter
                router = YogaAIRouter()
                kpl_brief = router.call("intel", kpl_prompt, timeout=25)
            if kpl_brief:
                yoga_state.update_intel({'kpl_morning_brief': kpl_brief})
                _log(f"[V26] KPL晨报编译完成({len(kpl_brief)}字)")
        except Exception as e:
            _log(f"[V26] KPL编译失败(降级): {e}")

    if ENABLE_GLOBAL_LINKAGE:
        try:
            _log("全球联动信号检测...")
            _run("jaeger_global_linkage.py", timeout=180)
        except Exception as e:
            _log(f"联动检测失败: {e}")
    else:
        _log("全球联动策略已停用，跳过联动检测")

    # Feed 编译
    try:
        from yoga_intel import compile_brief
        brief = compile_brief()
        _log(f"Brief 编译完成: {brief.get('compiled_at', '?')}")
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
    ok = _run("jaeger_data_hub.py", timeout=300)
    if ok:
        _log("数据刷新完成")
    return ok


def run_doctor(push=False):
    """08:35/19:55 系统巡检 + V12.6 自修复"""
    _log("系统巡检...")
    flag = "--push" if push else ""
    ok = _run("jaeger_datasource_doctor.py", flag, timeout=300)
    # V12.6: 巡检后自动修复
    _log("巡检后触发自修复...")
    run_self_heal()
    return ok


def run_news_radar():
    """08:55/12:00/19:45 消息雷达"""
    _log("消息雷达扫描...")
    return _run("jaeger_news_radar.py", timeout=900)


# ============================================================
#  盘后情报 (18:00-19:55)
# ============================================================

def compile_evening():
    """盘后情报全流水线"""
    _log("盘后情报流水线启动...")
    ok = True

    # 1. Preparer + Regime
    _log("1/6 数据准备...")
    _log("ℹ️ jaeger_0_preparer.py 已停用；盘后数据刷新由 17:00 data + DataHub 承担")

    _log("2/6 Regime 评分...")
    try:
        ok = _run("jaeger_regime.py", timeout=180) and ok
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
    # os.system(f"cd {BASE_PATH} && {sys.executable} jaeger_trend_rider.py")
    # [HOTFIX] S2已由18:00调度器独立执行，此处删除重复调用
    # os.system(f"cd {BASE_PATH} && {sys.executable} jaeger_dragon_return.py")

    # 3. 聚合
    _log("4/6 聚合编排...")
    ok = _run("yoga_confluence.py", timeout=180) and ok
    ok = _run("jaeger_orchestrator.py", timeout=180) and ok

    # 4. 板块/黑天鹅/财报
    _log("5/6 板块轮动+风险预警...")
    ok = _run("jaeger_sector_rotation.py", timeout=180) and ok
    _log("ℹ️ jaeger_swan_watch.py 已停用；Brain 仅在 swan_watch_YYYYMMDD.json 存在时注入")
    ok = _run("jaeger_earnings_catalyst.py", timeout=180) and ok

    # V21: 并行预取（叙事+情绪+KPL 三路并行，消灭上下文污染）
    try:
        from yoga_parallel_fetch import ParallelFetcher
        _log("⚡ V21 并行数据预取 (叙事+情绪+KPL)...")
        fetcher = ParallelFetcher()
        fetch_results = fetcher.run()
        ctx = fetcher.aggregate(fetch_results)
        _log(f"⚡ 并行预取完成: all_success={ctx['all_success']}")
    except ImportError:
        _log("⚠️ yoga_parallel_fetch 未安装，跳过并行预取")
    except Exception as e:
        _log(f"⚠️ 并行预取异常: {e}")

    # 5. 消息+巡检
    _log("6/6 消息雷达+收盘巡检...")
    ok = _run("jaeger_news_radar.py", timeout=900) and ok
    ok = _run("jaeger_datasource_doctor.py", timeout=300) and ok

    if ENABLE_GLOBAL_LINKAGE:
        # 修复4: 盘后追加联动检测（日间新闻触发）
        _log("全球联动信号更新(盘后)...")
        ok = _run("jaeger_global_linkage.py", timeout=180) and ok
    else:
        _log("全球联动策略已停用，跳过盘后联动更新")

    # V21: 决策日志自动回测
    try:
        from yoga_intent_router import backfill_journal
        _log("📝 V21 决策日志回测...")
        backfill_journal()
    except Exception as e:
        _log(f"⚠️ 决策日志回测: {e}")

    _log("✅ 盘后情报流水线完成 (叙事推演由19:10独立任务执行)")
    return ok


def sync_feed():
    """V21.1: 从 ~/Documents/投喂文件/ 同步到 intel_feed/，然后编译
    增强: 自动重命名预处理 + 文件完整性等待重试 + 降级编译 + 异常不崩溃
    """
    import shutil, glob
    FEED_SRC = os.path.expanduser('~/Documents/投喂文件')
    FEED_DST = os.path.join(BASE_PATH, 'intel_feed')

    _log("Feed Sync 同步 + 编译 (V21.1 增强)...")

    # 1. 检查源目录
    if not os.path.exists(FEED_SRC):
        _log(f"⚠️ 投喂目录不存在: {FEED_SRC}")
        return

    # 1.5 先执行投喂文件规范化重命名；失败只记日志，不阻断主流程
    try:
        from yoga_feed_rename import rename_files
        _log("📝 预处理投喂文件命名...")
        rename_rc = rename_files(apply_changes=True, forced_date=None)
        if rename_rc == 0:
            _log("✅ 投喂文件重命名预处理完成")
        else:
            _log(f"⚠️ 投喂文件重命名返回异常状态: {rename_rc}")
    except Exception as e:
        _log(f"⚠️ 投喂文件重命名预处理失败，继续原流程: {e}")

    # V21.1: 等待重试 — 如果文件数不足2个，等待30秒后重扫
    EXPECTED_MIN_FILES = 2  # 至少需要: 主题热度_.md + 高胜率个股.md
    MAX_WAIT_ROUNDS = 3
    src_files = []
    for attempt in range(MAX_WAIT_ROUNDS):
        src_files = [f for f in os.listdir(FEED_SRC)
                     if os.path.isfile(os.path.join(FEED_SRC, f))
                     and not f.startswith('.')]
        if len(src_files) >= EXPECTED_MIN_FILES:
            break
        if attempt < MAX_WAIT_ROUNDS - 1:
            _log(f"⏳ 投喂文件仅 {len(src_files)} 个(需≥{EXPECTED_MIN_FILES})，等待30秒后重扫 ({attempt+1}/{MAX_WAIT_ROUNDS})...")
            time.sleep(30)

    if not src_files:
        _log("⚠️ 投喂目录为空，无文件可同步")
        return

    # V21.1: 降级提示 — 文件不足但仍继续编译
    if len(src_files) < EXPECTED_MIN_FILES:
        _log(f"⚠️ 投喂文件仅 {len(src_files)} 个(期望≥{EXPECTED_MIN_FILES})，降级编译(用已有文件继续)")

    # 2. 清理 intel_feed/ 旧文件
    os.makedirs(FEED_DST, exist_ok=True)
    old_files = [f for f in os.listdir(FEED_DST)
                 if os.path.isfile(os.path.join(FEED_DST, f))
                 and not f.startswith('.')]
    for f in old_files:
        os.remove(os.path.join(FEED_DST, f))
    if old_files:
        _log(f"🗑️ 清理旧文件: {len(old_files)} 个")

    # 3. 复制新文件 (V22-FIX: 避免 macOS fcopyfile deadlock Errno 11)
    copied = 0
    for f in src_files:
        src = os.path.join(FEED_SRC, f)
        dst = os.path.join(FEED_DST, f)
        try:
            # 先读到内存再写，避免 shutil.copy2 的 _fcopyfile deadlock
            with open(src, 'rb') as sf:
                data = sf.read()
            with open(dst, 'wb') as df:
                df.write(data)
            _log(f"  📄 {f} ({len(data)//1024}KB)")
            copied += 1
        except Exception as _fe:
            _log(f"  ⚠️ {f} 复制失败: {_fe}")
    _log(f"✅ 同步完成: {copied} 个文件 → intel_feed/")

    # 4. 触发 Feed 编译 (V21.1: 异常不崩溃)
    try:
        compile_feed()
    except Exception as e:
        _log(f"⚠️ Feed 编译异常(降级处理): {e}")
        _log("  → 编译失败不影响后续任务，将使用T-1 brief fallback")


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
    return _run("jaeger_narrative_engine.py", timeout=600)


def run_volatility():
    """P6.3 GARCH 波动率预测"""
    _log("📈 波动率预测(P6.3)...")
    return _run("jaeger_volatility.py", timeout=120)


def run_daily_report():
    """P7 每日投研报告生成"""
    _log("📋 每日投研报告(P7)...")
    return _run("jaeger_daily_report.py", timeout=180)


def run_finbert_scorer():
    """P6.1 FinBERT 新闻情绪预筛选（进程隔离，用完释放内存）"""
    _log("🧠 FinBERT 情绪评分(P6.1)...")
    return _run("jaeger_finbert_scorer.py", timeout=120)


def run_signal_tracker():
    """P5.1 信号生命周期追踪（叙事推演之后）"""
    _log("📡 信号追踪(P5.1)...")
    ok = _run("jaeger_signal_tracker.py", timeout=300)

    # [V16.0] Hunter + Risk tracking
    try:
        from jaeger_signal_tracker import track_hunter_signals, track_risk_alerts
        track_hunter_signals()
        track_risk_alerts()
    except Exception as e:
        print(f"[V16.0] Hunter/Risk tracking in signal-track: {e}")
        ok = False
    return ok


def run_position_backtest():
    """[V20.2] 持仓周期回测（持仓闭合后自动回测）"""
    _log("📊 持仓周期回测已合并到 BacktestHub...")
    return _run("yoga_backtest_hub.py", timeout=180)


def run_backtest_hub():
    """[V20.2] 回测聚合引擎 — 统一三源数据，生成策略权重"""
    _log("🎯 回测聚合(V20.2)...")
    return _run("yoga_backtest_hub.py", timeout=120)


def run_evolution():
    """V13.5 自进化引擎（信号追踪之后）"""
    _log("🧬 自进化分析(V13.5)...")
    return _run("yoga_evolution.py", "--lookback 14", timeout=180)



def run_evening_report():
    """[V17.2] 晚间战报汇总推送"""
    _log("📋 晚间战报(V17.2)...")
    return _run("yoga_evening_report.py", timeout=60)


def run_pick_result():
    """V14.3++ 信号验证: 回填 pick.json 的 result"""
    _log("📊 信号真值写回...")
    ok = _run("yoga_truth_recorder.py", "record", timeout=120)
    if ok:
        _log("✅ 信号真值写回完成")
    return ok

def run_narrative_mine():
    """V14.4 叙事选股: 从消息预判中挖掘候选股"""
    if not ENABLE_NARRATIVE_MINING:
        _log("叙事选股策略已停用，跳过挖掘")
        return True
    _log("🔮 叙事选股挖掘...")
    ok = _run("jaeger_narrative_miner.py", timeout=300)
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

    # 1. 检查 relay 通道（兼容 relay_server / relay-tunnel）
    try:
        result = sp.run(
            ['pgrep', '-f', 'relay_server.py'],
            capture_output=True, text=True, timeout=5
        )
        relay_server_pids = result.stdout.strip()

        tunnel = sp.run(
            ['pgrep', '-f', r'/usr/bin/ssh -N .* -L 5088:127.0.0.1:5088'],
            capture_output=True, text=True, timeout=5
        )
        relay_tunnel_pids = tunnel.stdout.strip()

        if not relay_server_pids and not relay_tunnel_pids:
            _log("  🔧 relay 通道未运行，优先拉起 relay-tunnel...")
            uid = os.getuid()
            sp.run(
                ['launchctl', 'kickstart', '-k', f'gui/{uid}/com.yoga.relay-tunnel'],
                capture_output=True, text=True, timeout=8
            )
            time.sleep(2)

            # 再次验证：relay-tunnel 或 relay_server 任一可用即可
            tunnel2 = sp.run(
                ['pgrep', '-f', r'/usr/bin/ssh -N .* -L 5088:127.0.0.1:5088'],
                capture_output=True, text=True, timeout=5
            )
            result2 = sp.run(
                ['pgrep', '-f', 'relay_server.py'],
                capture_output=True, text=True, timeout=5
            )
            if tunnel2.stdout.strip():
                _log(f"  ✅ relay-tunnel 拉起成功 (PID={tunnel2.stdout.strip()})")
                healed += 1
            elif result2.stdout.strip():
                _log(f"  ✅ relay_server 已恢复 (PID={result2.stdout.strip()})")
                healed += 1
            else:
                _log("  ❌ relay 通道恢复失败")
                issues.append("relay 通道恢复失败")
        else:
            if relay_tunnel_pids:
                _log(f"  ✅ relay-tunnel 正常 (PID={relay_tunnel_pids})")
            else:
                _log(f"  ✅ relay_server 正常 (PID={relay_server_pids})")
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
                if _run("yoga_engine_intel.py", method, timeout=600):
                    healed += 1
                else:
                    issues.append(f"{fname} 自修复重跑失败")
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
            # push_wechat("🔧 YOGA 自修复报告", msg)
        except Exception:
            pass

    _log(f"🔧 自修复完成: 修复 {healed} 项, 遗留 {len(issues)} 项")

def run_emotion_phase():
    """情绪阶段判断 — 写入 track/market_regime.json emotion_phase 字段"""
    _log("情绪阶段判断...")
    return _run("jaeger_emotion_phase.py", timeout=120)

def run_linkage():
    """全球联动信号检测"""
    if not ENABLE_GLOBAL_LINKAGE:
        _log("全球联动策略已停用，跳过检测")
        return True
    _log("全球联动信号检测...")
    return _run("jaeger_global_linkage.py", timeout=180)







def run_narrative_confirm():
    """V14.1: 09:25 竞价叙事确认"""
    _log("🔮 竞价叙事确认...")
    return _run("jaeger_narrative_tracker.py", "confirm", timeout=30)

def run_leader_scan():
    """V14.1: 盘中龙头扫描(15min)"""
    _log("👑 龙头扫描...")
    return _run("jaeger_narrative_tracker.py", "scan", timeout=90)

def run_nextday_confirm():
    """V14.1: 09:26 次日确认"""
    _log("📋 次日确认...")
    return _run("jaeger_narrative_tracker.py", "nextday", timeout=30)

def run_holder_monitor():
    """V14.1: 增减持/回购监测"""
    _log("ℹ️ holder-monitor 已停用；增减持/股东人数特征由 feature-enrich 和 Brain 基本面通道采集")
    return True

def run_concept_cache():
    """V14.1: 更新概念板块缓存"""
    return _run("jaeger_concept_cache.py", timeout=600)

def run_intraday_radar():
    """V14.3++ 盘中快讯雷达（10:30/11:25/13:45）"""
    _log("📡 盘中快讯雷达...")
    return _run("jaeger_intraday_radar.py", timeout=120)


def run_post_market_news():
    """V14.3++ 盘后新闻快采（16:00）"""
    _log("📰 盘后新闻快采...")
    return _run("jaeger_intraday_radar.py", "--post-market", timeout=120)


def run_overnight_news():
    _log('隔夜新闻采集...')
    return _run("jaeger_overnight_news.py", timeout=360)



def run_morning_ferment():
    """P8 晨间发酵推演（V13.1新增）"""
    _log("🌅 晨间发酵推演(P8)...")
    return _run("jaeger_morning_narrative.py", timeout=300)


def run_kpl_auction_warmup():
    """[V15.0] KPL竞价预热"""
    ok = True
    try:
        from kaipanla_client import get_client
        kpl = get_client()
        if kpl:
            health = kpl.health_check()
            print(f"[KPL] Warmup health: {health}")
        else:
            print("[KPL] Client not available")
            ok = False
    except Exception as e:
        print(f"[KPL] Warmup error: {e}")
        ok = False
    return ok

def run_kpl_auction_snapshot():
    """[V15.0] KPL竞价快照"""
    ok = True
    try:
        from kaipanla_collector import run_auction_snapshot
        run_auction_snapshot()
    except Exception as e:
        print(f"[KPL] Auction snapshot error: {e}")
        ok = False
    return ok

def run_kpl_auction_judge():
    """[V17.0] 竞价裁决 → 推送今日作战清单"""
    _log("KPL竞价裁决...")
    ok = _run("kpl_auction_judge.py", timeout=120)
    if ok:
        _log("✅ 竞价裁决完成")
    return ok


def run_kpl_collector_start():
    """[V15.0] KPL采集守护启动 — V17.2fix: 后台子进程+单实例防护"""
    import subprocess, os, signal
    ok = True
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        pid_file = os.path.join(base_dir, ".kpl_collector.pid")
        # --- 单实例防护: 检查是否已有collector在跑 ---
        if os.path.exists(pid_file):
            try:
                old_pid = int(open(pid_file).read().strip())
                os.kill(old_pid, 0)  # 检查进程是否存活
                print(f"[KPL] Collector 已在运行 (PID={old_pid})，跳过启动")
                return True
            except (ProcessLookupError, ValueError):
                pass  # 进程已死或PID文件损坏，继续启动新实例
        # --- 后台启动 ---
        log_path = os.path.join(base_dir, "logs", "kpl_collector.log")
        runtime_python = resolve_python_interpreter(sys.executable, cwd=base_dir)
        with open(log_path, "a") as log_f:
            proc = subprocess.Popen(
                [runtime_python, "kaipanla_collector.py"],
                cwd=base_dir,
                stdout=log_f, stderr=subprocess.STDOUT,
                start_new_session=True  # 脱离父进程组,不被scheduler kill
            )
        # 写入PID文件
        with open(pid_file, "w") as f:
            f.write(str(proc.pid))
        print(f"[KPL] Collector 后台启动成功 PID={proc.pid}")
    except Exception as e:
        print(f"[KPL] Collector start error: {e}")
        ok = False
    return ok

def run_kpl_collector_stop():
    """[V15.0] KPL采集汇总停止"""
    ok = True
    try:
        from kaipanla_collector import stop_collector
        stop_collector()
    except Exception as e:
        print(f"[KPL] Collector stop error: {e}")
        ok = False
    return ok

def run_hunter_cycle():
    """[V16.0] 盘中猎手L1+L2"""
    ok = True
    try:
        from jaeger_intraday_hunter import run_cycle
        run_cycle()
    except Exception as e:
        print(f"[V16.0] Hunter cycle error: {e}")
        ok = False
    return ok

def run_hunter_review():
    """[V16.0] 猎手日终复盘"""
    ok = True
    try:
        from jaeger_intraday_hunter import run_daily_review
        run_daily_review()
    except Exception as e:
        print(f"[V16.0] Hunter review error: {e}")
        ok = False
    return ok

def run_capital_convergence():
    """P12 资金合力检测（V13.1新增）"""
    _log("💰 资金合力检测(P12)...")
    return _run("jaeger_capital_convergence.py", timeout=180)


def run_kpl_archive():
    """[V18.1] KPL 历史数据归档 (每日15:15)"""
    _log("📦 KPL历史归档已停用：当前 kaipanla_collector.stop_collector 为 no-op，占位成功")
    return True


def run_kline_render():
    """[V18.1] K线图自动渲染 (每日20:00)"""
    _log("📊 K线图渲染(V18.1)...")
    return _run("yoga_kline_renderer.py", "--positions --top10", timeout=180)


def run_state_snapshot():
    """[V20.1] 每日状态快照 — 保存 yoga_state 和 positions 的历史副本"""
    import shutil
    today = datetime.datetime.now().strftime('%Y%m%d')
    snap_dir = os.path.join(BASE_PATH, 'track', 'snapshots')
    os.makedirs(snap_dir, exist_ok=True)
    files = [
        ('yoga_state.json', f'yoga_state_{today}.json'),
        ('positions.json', f'positions_{today}.json'),
    ]
    for src_name, dst_name in files:
        src = os.path.join(BASE_PATH, 'track', src_name)
        dst = os.path.join(snap_dir, dst_name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            _log(f"  📸 快照: {dst_name}")
    _log("✅ 每日状态快照完成")


def run_rsync_vps():
    """[V18.1] rsync VPS数据同步到Mac"""
    import subprocess
    _log("🔄 rsync VPS数据同步(V18.1)...")
    try:
        # 同步 track 目录（增量）
        result = subprocess.run(
            ['rsync', '-az', '--timeout=60',
             'tencent:/root/jaeger_base/track/',
             os.path.join(BASE_PATH, 'track/')],
            capture_output=True, text=True, timeout=120
        )
        if result.returncode == 0:
            _log("✅ rsync 同步完成")
        else:
            _log(f"⚠️ rsync 失败: {result.stderr[:200]}")
    except subprocess.TimeoutExpired:
        _log("⚠️ rsync 超时(120s)")
    except Exception as e:
        _log(f"⚠️ rsync 异常: {e}")


# ============================================================
#  V20.0: Copilot 主动推送 + 预测验证
# ============================================================

def run_copilot_summary():
    """[V20.0] Copilot 盯盘摘要（盘中4次推送）"""
    _log("🤖 Copilot 盯盘摘要(V20)...")
    try:
        from yoga_copilot_push import run_intraday_summary
        run_intraday_summary()
        _log("✅ Copilot 盯盘摘要完成")
    except Exception as e:
        _log(f"⚠️ Copilot 盯盘摘要失败: {e}")


def run_copilot_evening():
    """[V20.0] Copilot 收盘复盘（晚间推送）"""
    _log("🤖 Copilot 收盘复盘(V20)...")
    try:
        from yoga_copilot_push import run_evening_review
        run_evening_review()
        _log("✅ Copilot 收盘复盘完成")
    except Exception as e:
        _log(f"⚠️ Copilot 收盘复盘失败: {e}")


def run_prediction_verify():
    """[V20.0] 预测验证（数据闭环飞轮）"""
    _log("📊 预测验证(V20)...")
    try:
        from yoga_prediction_tracker import verify_predictions
        result = verify_predictions()
        _log(f"✅ 预测验证完成: {result}")
    except Exception as e:
        _log(f"⚠️ 预测验证失败: {e}")


def _run_v21_status():
    """[V21] Hermes 生态系统状态总览"""
    _log("🏛️ V21 Hermes 生态状态总览...")
    print("=" * 50)
    print("🏛️ YOGA V21 Hermes 生态系统状态")
    print("=" * 50)

    # 1. CaMeL Guard
    try:
        from camel_guard import get_guard
        guard = get_guard()
        summary = guard.get_session_summary()
        print(f"\n🛡️ CaMeL Guard: ✅ 已加载\n  {summary}")
    except ImportError:
        print("\n🛡️ CaMeL Guard: ❌ 未安装")

    # 2. Memory 容量
    try:
        from yoga_hermes_memory import check_memory_capacity
        cap = check_memory_capacity()
        print(f"📝 Memory: {cap['message']}")
    except ImportError:
        print("📝 Memory: ❌ 容量检查未安装")

    # 3. Incident Commander
    try:
        from yoga_incident_commander import IncidentCommander
        ic = IncidentCommander()
        print(f"🏥 Incident Commander: ✅ 就绪")
    except ImportError:
        print("🏥 Incident Commander: ❌ 未安装")

    # 4. Overseer
    try:
        from yoga_overseer import Overseer
        ov = Overseer()
        assessment = ov.assess_hunter_performance(days=7)
        print(f"🏛️ Overseer: 近7天 {assessment['total_trades']}笔交易, "
              f"胜率 {assessment['win_rate']:.0%}")
    except ImportError:
        print("🏛️ Overseer: ❌ 未安装")

    # 5. Parallel Fetch
    try:
        from yoga_parallel_fetch import ParallelFetcher
        print("⚡ 并行抓取: ✅ 就绪")
    except ImportError:
        print("⚡ 并行抓取: ❌ 未安装")

    print("=" * 50)

# ── V23: 量化进化模块 ────────────────────────────────

def run_auction_veto():
    """[V23] 09:25 竞价否决网关"""
    _log("🚦 V23 竞价否决...")
    try:
        from yoga_auction_veto import run_auction_veto as _veto
        _veto()
        _log("✅ 竞价否决完成")
    except Exception as e:
        _log(f"⚠️ 竞价否决失败: {e}")


def run_signal_enrich():
    """[V23] 信号特征增量富化 (自进化之前)"""
    _log("💎 V23 信号富化...")
    try:
        from yoga_feature_enricher import run_enrichment
        result = run_enrichment()
        if isinstance(result, dict):
            status_name = str(result.get("status", "success"))
            message = (
                f"signal enrich status={status_name} "
                f"processed={result.get('processed', 0)} remaining={result.get('remaining', 0)}"
            )
            write_task_status(status_name, message, result=result)
            if status_name == "budget_completed":
                _log("✅ 信号富化本轮预算完成，等待下轮续跑")
            elif status_name == "skipped":
                _log("✅ 无新增信号需要富化")
            else:
                _log("✅ 信号富化完成")
        else:
            write_task_status("skipped", "signal enrich skipped with no new signals")
            _log("✅ 无新增信号需要富化")
        return True
    except Exception as e:
        write_task_status("failed", f"signal enrich failed: {e}")
        _log(f"⚠️ 信号富化失败: {e}")
        return False

def run_schema_guard():
    """P0 数据契约校验: 关键track文件schema检查"""
    _log("🛡️ 数据契约校验(P0)...")
    return _run("yoga_track_schema_guard.py", timeout=90)


def run_sbvb_shadow():
    """SBVB: post-close shadow-only signal log."""
    from datetime import datetime
    from yoga_sector_bottom_volume_break import run_shadow

    now = datetime.now()
    target_date = now.strftime("%Y%m%d")
    is_weekday = now.weekday() < 5
    payload = run_shadow(target_date if is_weekday else "", True, strict_date=is_weekday)
    counters = payload.get("counters", {})
    print(
        "[sbvb-shadow] "
        f"date={payload.get('date')} "
        f"candidates={counters.get('candidate_count', 0)} "
        f"near_misses={counters.get('near_miss_count', 0)} "
        f"output={payload.get('output_path', '')}"
    )
    return True


def run_sbvb_replay():
    """SBVB: replay shadow candidates once future daily bars exist."""
    from yoga_sector_bottom_volume_break import run_replay

    payload = run_replay("", True)
    print(
        "[sbvb-replay] "
        f"date={payload.get('date')} "
        f"ready={payload.get('ready_count', 0)} "
        f"partial={payload.get('partial_count', 0)} "
        f"pending={payload.get('pending_count', 0)} "
        f"output={payload.get('output_path', '')}"
    )
    return True


def run_catalyst_shadow():
    """Catalyst hunter selected-rule shadow observations."""
    from yoga_catalyst_hunter_shadow import push_shadow_ready, run_shadow

    payload = run_shadow("", True, 15)
    if THREE_LINE_QUALIFICATION_MODE:
        _log("[catalyst-shadow] Three-line qualification mode: push disabled")
    else:
        push_shadow_ready(payload)
    summary = payload.get("summary", {})
    print(
        "[catalyst-shadow] "
        f"date={payload.get('date')} "
        f"ready={summary.get('shadow_ready_count', 0)} "
        f"filtered={summary.get('filtered_count', 0)} "
        f"proxy={summary.get('proxy_observe_count', 0)} "
        f"output={payload.get('output_path', '')}"
    )
    return True


def run_catalyst_t1t2_replay():
    """Catalyst hunter T+1/T+2 target replay."""
    from yoga_catalyst_t1t2_replay import build_replay, write_json_atomic

    payload = build_replay()
    track_path = os.path.join(BASE_PATH, "track")
    out_path = os.path.join(track_path, "catalyst_t1t2_replay_latest.json")
    write_json_atomic(out_path, payload)
    payload["output_path"] = out_path
    shadow = (payload.get("summary") or {}).get("activity_pullback_shadow", {})
    print(
        "[catalyst-t1t2-replay] "
        f"ready={shadow.get('ready_count', 0)} "
        f"hit3_t2={shadow.get('hit_3pct_t2_rate')} "
        f"stop3_t2={shadow.get('stop_3pct_t2_rate')} "
        f"output={out_path}"
    )
    return True


def run_catalyst_walk_forward():
    """Catalyst hunter walk-forward acceptance monitor."""
    from yoga_catalyst_walk_forward import build_report, write_json_atomic

    payload = build_report()
    track_path = os.path.join(BASE_PATH, "track")
    out_path = os.path.join(track_path, "catalyst_walk_forward_latest.json")
    write_json_atomic(out_path, payload)
    payload["output_path"] = out_path
    summary = payload.get("summary", {})
    print(
        "[catalyst-walk-forward] "
        f"decision={payload.get('operation_decision')} "
        f"ready={summary.get('ready_count', 0)} "
        f"live_dates={summary.get('live_date_count', 0)} "
        f"output={out_path}"
    )
    return True


if __name__ == '__main__':
    import sys
    cmds = {
        'morning': compile_morning,
        'evening': compile_evening,
        'feed': compile_feed,
        'feed-sync': sync_feed,
        'news': run_news_radar,
        'doctor': run_doctor,
        'data': run_data_refresh,
        'linkage': run_linkage,
        'narrative': run_narrative,
        'volatility': run_volatility,
        'daily-report': run_daily_report,
        'finbert': run_finbert_scorer,
        'signal-track': run_signal_tracker,
        'evolution': run_evolution,        'evening-report': run_evening_report,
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
        'kpl-auction-warmup': run_kpl_auction_warmup,
        'kpl-auction-snapshot': run_kpl_auction_snapshot,
        'kpl-auction-judge': run_kpl_auction_judge,    # V17.0
        'kpl-collector-start': run_kpl_collector_start,
        'hunter-cycle': run_hunter_cycle,
        'hunter-review': run_hunter_review,
        'kpl-collector-stop': run_kpl_collector_stop,
        'kpl-archive': run_kpl_archive,             # V18.1
        'kline-render': run_kline_render,            # V18.1
        'rsync-vps': run_rsync_vps,                  # V18.1
        'performance': lambda: __import__('yoga_performance').run_performance_tracking(),  # V17.3-P0
        'overnight-predict': lambda: __import__('yoga_overnight_predictor').run_overnight_prediction(),  # V17.3-P2
        'paper-trading': lambda: __import__('yoga_paper_trading').run_paper_trading(),  # V17.3-P2
        'hermes-daily': lambda: __import__('yoga_hermes').run_daily_hermes(),  # V19.0: Hermes认知维护
        # V20.0: Copilot 主动推送 + 预测验证
        'copilot-summary': run_copilot_summary,
        'copilot-evening': run_copilot_evening,
        'prediction-verify': run_prediction_verify,
        'state-snapshot': run_state_snapshot,          # V20.1: 每日状态快照
        'training-compile': lambda: __import__('yoga_training_compiler').compile_today(),  # V20: 训练数据飞轮
        'position-backtest': run_position_backtest,     # V20.2: 持仓周期回测
        'backtest-hub': run_backtest_hub,               # V20.2: 回测聚合引擎
        # V21: Hermes 生态
        'hermes-v21-status': lambda: _run_v21_status(),
        'skill-audit': lambda: print(__import__('yoga_skill_audit').SkillAuditor().generate_report()),
        'profile-status': lambda: __import__('yoga_profile_manager').show_status(),
        'profile-validate': lambda: __import__('yoga_profile_manager').run_validation(),
        'hud': lambda: print(__import__('yoga_hud').YogaHUD().render()),
        # V22: 三河汇流
        'pattern-scan': lambda: __import__('yoga_pattern_scanner').scan(),  # V22: 全A股模式扫描
        'confluence': lambda: __import__('yoga_confluence').run_confluence(),  # V22: 三河汇流
        'shadow-trade': lambda: __import__('yoga_shadow_trade').scan_shadow_signals(),  # V22: 龙虎榜跟单
        'sbvb-shadow': run_sbvb_shadow,  # SBVB: 板块底部倍量 shadow-only
        'sbvb-replay': run_sbvb_replay,  # SBVB: T+1/T+3/T+5 shadow replay
        'catalyst-shadow': run_catalyst_shadow,  # Catalyst: selected-rule shadow-only
        'catalyst-t1t2-replay': run_catalyst_t1t2_replay,  # Catalyst: T+1/T+2 target replay
        'catalyst-walk-forward': run_catalyst_walk_forward,  # Catalyst: live shadow acceptance
        # V23: 高阶蒸馏
        'distill-correct': lambda: __import__('yoga_distill_engine').run_correction(),
        'distill-cross': lambda: __import__('yoga_distill_engine').run_cross_validation(),
        'distill-verify': lambda: __import__('yoga_distill_engine').run_verify(),
        'distill-analyze': lambda: __import__('yoga_distill_engine').run_analyze(),
        # V23: 量化进化
        'auction-veto': run_auction_veto,
        'signal-enrich': run_signal_enrich,
        # P0: track schema guard
        'schema-guard': run_schema_guard,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        ok = cmds[sys.argv[1]]()
        if ok is False:
            raise SystemExit(1)
    else:
        print("用法: python3 yoga_engine_intel.py [morning|evening|feed|news|doctor|data|narrative|emotion|linkage|cleanup|self-heal]")
        raise SystemExit(2)
