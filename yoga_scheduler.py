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
import csv
import os, sys, time, datetime, json, signal, shlex, tempfile

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

import yoga_state
from yoga_runtime import run_python_script, resolve_python_interpreter, task_status_is_ok
from yoga_scheduler_specs import build_task_specs, make_task_id
from yoga_scheduler_store import SchedulerStore


# 本地交易日历过期时的安全覆盖。后续刷新 factor_backtest/data/trade_cal.csv 后可自然取代。
TRADING_DAY_OVERRIDES = {
    "20260101": False,
    "20260102": False,
    "20260103": False,
    "20260104": False,
    "20260214": False,
    "20260215": False,
    "20260216": False,
    "20260217": False,
    "20260218": False,
    "20260219": False,
    "20260220": False,
    "20260221": False,
    "20260222": False,
    "20260223": False,
    "20260224": True,
    "20260228": False,
    "20260404": False,
    "20260405": False,
    "20260406": False,
    "20260407": True,
    "20260501": False,
    "20260502": False,
    "20260503": False,
    "20260504": False,
    "20260505": False,
    "20260506": True,
    "20260509": False,
    "20260619": False,
    "20260620": False,
    "20260621": False,
    "20260622": True,
    "20260920": False,
    "20260925": False,
    "20260926": False,
    "20260927": False,
    "20260928": True,
    "20261001": False,
    "20261002": False,
    "20261003": False,
    "20261004": False,
    "20261005": False,
    "20261006": False,
    "20261007": False,
    "20261008": True,
    "20261010": False,
}

# ============================================================
#  时刻表：每行 = (时间, 任务名, 引擎, 方法)
# ============================================================

SCHEDULE = [
    ("23:48", "系统清理",        "intel",  "cleanup"),  # V20: 全部任务后清理(23:50前)
    # ─────────────────────────────────────────────────────────
    # ── 盘前 (08:20 - 09:26) ──
    # ─────────────────────────────────────────────────────────
    ("07:50", "隔夜新闻采集",     "intel",  "overnight-news"),   # V13.1 隔夜新闻
    ("07:55", "晨间预判(P2)",    "intel",  "overnight-predict"),  # V17.3-P2: 领先指标预判(美股收盘后)
    # ("08:10", "晨间发酵推演(P8)", "intel",  "morning-ferment"),  # Disabled by user: reduce Fangtang push noise.
    # ("08:13", "逻辑线选股(P9)", "select", "logic-screen"),      # Disabled by user: reduce Fangtang push noise.
    ("08:16", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12 盘前
    ("08:20", "盘前情报编译",    "intel",  "morning"),   # 编译前晚 feed/state 情报简报
    ("08:35", "系统巡检",        "intel",  "doctor"),    # 检查数据源/relay健康状态
    # ("08:55", "消息雷达",        "intel",  "news"),      # Disabled by user: reduce Fangtang push noise.
    ("09:20", "竞价快照预热",    "select", "auction-warmup"),  # V12.8: 封单基线快照（供09:25对比趋势）
    ("09:25", "竞价扫描",        "select", "scan"),      # 竞价数据 → 异动预警
    ("09:24", "叙事确认(竞价)",  "intel",  "narrative-confirm"),  # V14.1: 竞价叙事确认
    ("09:24", "DaBanList探针",    "direct", "kpl_dabanlist_smoke.py"),
    # Critical open-window manual alerts: keep enabled and first within same-minute slots.
    ("09:26", "KPL锁王预警", "direct", "kpl_lock_king_live_guard.py run --phase LOCK_WATCH --write"),
    ("09:26", "次日确认",        "intel",  "nextday-confirm"),   # V14.1: 昨日龙头次日确认
    ("09:26", "KPL竞价裁决",       "intel",  "kpl-auction-judge"),    # V17.0: 与brain同slot但列表靠前确保先执行
    ("09:26", "KPL观察验收(竞价)", "direct", "kpl_observation_acceptance.py confirm --stage auction --write"),
    ("09:26", "DaBanList探针",    "direct", "kpl_dabanlist_smoke.py"),
    ("09:27", "AI决策(早)",      "select", "brain"),    # V17.3fix: 等KPL裁决完成后再跑brain
    ("09:28", "DaBanList探针",    "direct", "kpl_dabanlist_smoke.py"),

    # ─────────────────────────────────────────────────────────
    # ── 盘中监控 (09:30 - 15:00) ──
    # ─────────────────────────────────────────────────────────

    # ── V15.0: 开盘啦盘中数据采集 ──
    ("09:15", "KPL竞价预热",       "intel",  "kpl-auction-warmup"),   # V15.0
    ("09:16", "KPL观察清单",       "direct", "kpl_observation_acceptance.py build-watchlist --write"),
    ("09:23", "KPL竞价快照",       "intel",  "kpl-auction-snapshot"), # V15.0
    ("09:30", "开盘人工建议守护", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:30", "KPL采集启动",       "intel",  "kpl-collector-start"),  # V15.0
    ("15:05", "KPL采集汇总",       "intel",  "kpl-collector-stop"),   # V15.0
    ("15:10", "盘后复盘(V27)",      "direct", "kpl_post_review.py"),
    ("15:15", "KPL数据归档",       "intel",  "kpl-archive"),           # V18.1: KPL历史归档
    ("15:23", "KPL全量接口探针(收盘后)", "direct", "yoga_kpl_interface_deep_review.py probe --window post_close --write"),
    ("15:36", "KPL接口两日汇总", "direct", "yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2"),
    # ("15:20", "共振雷达验证(V26)",  "direct", "kpl_intraday_tracker.py verify"),  # Disabled by user: reduce Fangtang push noise.
    ("15:10", "每日状态快照",       "intel",  "state-snapshot"),        # V20.1: 快照yoga_state+positions

    ("09:20", "开盘人工建议竞价预判", "direct", "yoga_opening_manual_advice_guard.py run --phase auction --write"),
    ("09:25", "开盘人工建议竞价定稿", "direct", "yoga_opening_manual_advice_guard.py run --phase auction --write"),
    ("09:26", "Gemini剧本校验基线", "direct", "yoga_opening_scenario_validator.py run --date today --phase t0925 --write"),
    # ("09:30", "开盘监控",        "trade",  "morning"),  # 停用: 旧 Sentinel 推送噪音，保留开盘人工建议/KPL锁王
    ("09:31", "KPL锁王形成提醒", "direct", "kpl_lock_king_live_guard.py run --phase LOCK_FORMING --write"),
    ("09:32", "开盘人工建议守护(2)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:33", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:33", "三主线证据包(早)", "direct", "yoga_three_line_evidence_builder.py build --trigger-time 09:33 --write"),
    ("09:34", "三主线AI裁决(早shadow)", "direct", "yoga_three_line_adjudicator.py run --trigger-time 09:33 --write"),
    ("09:34", "开盘人工建议守护(3)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:35", "KPL锁王执行提醒", "direct", "kpl_lock_king_live_guard.py run --phase LOCK_EXECUTION --write"),
    ("09:35", "三主线方糖闸门(早shadow)", "direct", "yoga_three_line_fangtang_guard.py run --trigger-time 09:33 --allow-push --write"),
    ("09:36", "开盘人工建议守护(4)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:36", "Gemini剧本校验快照", "direct", "yoga_opening_scenario_validator.py run --date today --phase t0935 --fetch-live --write --push --push-policy critical"),
    ("09:37", "三主线证据包(执行)", "direct", "yoga_three_line_evidence_builder.py build --trigger-time 09:37 --write"),
    ("09:38", "三主线AI裁决(执行shadow)", "direct", "yoga_three_line_adjudicator.py run --trigger-time 09:37 --write"),
    ("09:38", "开盘人工建议守护(5)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:39", "三主线方糖闸门(执行shadow)", "direct", "yoga_three_line_fangtang_guard.py run --trigger-time 09:37 --allow-push --write"),
    ("09:40", "开盘人工建议守护(6)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:41", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:42", "开盘人工建议守护(7)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:44", "开盘人工建议守护(8)", "direct", "yoga_opening_manual_advice_guard.py run --phase opening --write --once"),
    ("09:45", "三主线证据包(收束)", "direct", "yoga_three_line_evidence_builder.py build --trigger-time 09:45 --write"),
    ("09:46", "KPL观察验收(分时)", "direct", "kpl_observation_acceptance.py confirm --stage minute --write"),
    ("09:46", "Gemini剧本校验汇总", "direct", "yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --push --push-policy summary"),
    ("09:47", "Gemini剧本先验对比(09:45)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --compare-prior-context"),
    ("09:46", "三主线AI裁决(收束shadow)", "direct", "yoga_three_line_adjudicator.py run --trigger-time 09:45 --write"),
    ("09:47", "KPL锁王确认提醒", "direct", "kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write"),
    ("09:48", "三主线方糖闸门(收束shadow)", "direct", "yoga_three_line_fangtang_guard.py run --trigger-time 09:45 --allow-push --write"),
    ("09:49", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:50", "KPL观察验收(补跑)", "direct", "kpl_observation_acceptance.py confirm --stage minute-late --write"),
    ("09:51", "KPL锁王确认补提醒", "direct", "kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write"),
    ("09:52", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:55", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:58", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("09:58", "关注股消息证据层", "direct", "yoga_focus_news_context.py build --date today --session morning --write --gateway"),
    # [V23.1精简] 龙头扫描: 14次→7次 (30min间隔足够)
    ("10:00", "龙头扫描",        "intel",  "leader-scan"),
    ("10:02", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("10:06", "Gemini剧本前瞻(10:05)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --push --push-policy balanced"),
    ("10:07", "Gemini剧本先验对比(10:05)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --compare-prior-context"),
    ("10:08", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("10:10", "KPL全量接口探针(上午开盘)", "direct", "yoga_kpl_interface_deep_review.py probe --window morning_open --write"),
    ("10:17", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("10:23", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("10:30", "龙头扫描",        "intel",  "leader-scan"),
    ("10:36", "Gemini剧本前瞻(10:35)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1035 --fetch-live --write --push --push-policy balanced"),
    ("10:47", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("11:00", "龙头扫描",        "intel",  "leader-scan"),
    ("11:06", "Gemini剧本前瞻(11:05)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1105 --fetch-live --write --push --push-policy balanced"),
    ("11:17", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("13:15", "龙头扫描",        "intel",  "leader-scan"),
    ("13:17", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("13:45", "龙头扫描",        "intel",  "leader-scan"),
    ("13:47", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("14:15", "龙头扫描",        "intel",  "leader-scan"),
    ("14:17", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("14:37", "盘中紧急事件哨兵", "direct", "yoga_intraday_urgent_sentinel.py run --date today --write --push"),
    ("14:45", "龙头扫描",        "intel",  "leader-scan"),

    # [V28.0 持仓盘中异动监控] factor_backtest sidecar, 接 DeepSeek + 方糖推送
    # 推送门槛 conf>=0.65 且 action ∈ {exit,reduce,add,enter,drop};跨进程去重保证同票同异动当日只推 1 次
    # 极度防噪:3 只持仓预计每天 0~2 次推送。如果某日推送 >3 条,先排查门槛是否被改。
    ("09:35", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --push-watch-summary --auto-pro-review"),
    ("10:05", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("10:35", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("11:05", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("13:35", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("13:36", "Gemini剧本前瞻(13:35)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1335 --fetch-live --write --push --push-policy balanced"),
    ("14:05", "持仓盘中监控",     "direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("14:06", "Gemini剧本前瞻(14:05)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1405 --fetch-live --write --push --push-policy balanced"),
    ("14:50", "持仓盘中监控(尾盘)","direct", "factor_backtest/intraday_watch.py --date today --auto-pro-review"),
    ("14:51", "Gemini剧本前瞻(14:50)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --push --push-policy balanced"),
    ("14:52", "Gemini剧本先验对比(14:50)", "direct", "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context"),
    ("15:03", "盘中异动真值回填", "direct", "factor_backtest/intraday_truth_loop.py --date today"),
    ("15:04", "Gemini剧本准确性追踪", "direct", "yoga_gemini_scenario_accuracy_tracker.py build --date today --fetch-live --write"),
    ("15:06", "Gemini剧本先验汇总(5日)", "direct", "yoga_opening_scenario_prior_compare_summary.py build --date today --lookback-days 5 --write"),

    # [V23.2修复] 盘中体检: 原tick串行调用monitor+resonance+watchdog导致超时(18次/天)
    # 拆分为3个独立任务并行调度，各自超时互不影响
    # ("10:00", "盘中监控",        "trade",  "health"),  # 停用: 监控类方糖降噪
    # ("11:00", "盘中监控",        "trade",  "health"),  # 停用: 监控类方糖降噪
    # ("13:30", "盘中监控",        "trade",  "health"),  # 停用: 监控类方糖降噪
    # ("14:30", "盘中监控",        "trade",  "health"),  # 停用: 监控类方糖降噪
    ("10:02", "共振检测",        "trade",  "resonance"),
    ("11:02", "共振检测",        "trade",  "resonance"),
    ("13:32", "共振检测",        "trade",  "resonance"),
    ("14:32", "共振检测",        "trade",  "resonance"),
    # ("10:04", "看门狗",          "trade",  "watchdog"),  # 停用: 旧 Top10 监控线，避免重复提醒
    # ("11:04", "看门狗",          "trade",  "watchdog"),  # 停用: 旧 Top10 监控线，避免重复提醒
    # ("13:34", "看门狗",          "trade",  "watchdog"),  # 停用: 旧 Top10 监控线，避免重复提醒
    # ("14:34", "看门狗",          "trade",  "watchdog"),  # 停用: 旧 Top10 监控线，避免重复提醒
    # ("10:35", "盘中快讯雷达",    "intel",  "intraday-radar"),  # Disabled by user: reduce Fangtang push noise.
    # ("11:25", "盘中快讯雷达",    "intel",  "intraday-radar"),  # Disabled by user: reduce Fangtang push noise.
    # [V23.1删除] 午间消息雷达 — 已有intraday-radar覆盖
    # ("13:42", "盘中快讯雷达",    "intel",  "intraday-radar"),  # Disabled by user: reduce Fangtang push noise.

    # ─────────────────────────────────────────────────────────
    # ── 盘后数据期 (17:00后 Tushare当日数据就绪) ──
    # ─────────────────────────────────────────────────────────
    ("16:00", "盘后新闻快采",    "intel",  "post-market-news"),  # V14.3++: 盘后全市场新闻
    # V18.1: rsync 同步 VPS 数据到 Mac
    ("07:48", "rsync盘前同步",     "intel",  "rsync-vps"),          # V18.1
    ("15:10", "rsync收盘同步",     "intel",  "rsync-vps"),          # V18.1
    ("17:00", "盘后数据刷新",    "intel",  "data"),
    # ("17:18", "叙事选股挖掘",    "intel",  "narrative-mine"),  # 停用: narrative_mining 策略下线
    ("17:23", "信号验证写回",    "intel",  "pick-result"),  # V14.3++: 回填pick.json result      # Tushare 17:00后才有当日数据
    ("17:29", "SBVB真值回放",     "intel",  "sbvb-replay"),       # SBVB: shadow T+1/T+3/T+5 回放
    ("17:31", "催化T1T2回放",     "intel",  "catalyst-t1t2-replay"),  # Catalyst: T+1/T+2 shadow replay
    ("17:33", "催化前向验收",     "intel",  "catalyst-walk-forward"),  # Catalyst: walk-forward acceptance
    # ("17:30", "S1 趋势骑手",     "select", "strategy-s1"), # 停用: trend_rider 高胜率可行性不足
    # [V17.1 停用] S2龙回头 震荡市长期零产出，暂停调度
    # ("18:00", "S2 龙回头",       "select", "strategy-s2"), # jaeger_dragon_return.py
    ("18:20", "情绪阶段判断",    "intel",  "emotion"),  # V12.6: 涨停/连板数 → market_regime.json emotion_phase
    ("18:25", "波动率预测(P6.3)", "intel",  "volatility"),   # P6.3: GARCH波动率
    ("18:35", "AI判断回测(V24)",  "direct", "jaeger_judgement_backtest.py"),  # V24: 回测闭环   # P6.3: GARCH波动率

    # -- V16.0: intraday hunter + live risk --
    # [V23.1精简] hunter-cycle: 7次→5次 (去掉09:50开盘太早+11:20午休前)
    ("10:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("10:50", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("13:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("13:50", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    ("14:20", "hunter-cycle",    "intel",  "hunter-cycle"),     # V16.0
    # [V23.1精简] hunter-tick: 7次→5次
    # ("10:05", "hunter-tick",     "trade",  "hunter-tick"),      # 停用: Hunter/LiveRisk 推送降噪
    # ("10:35", "hunter-tick",     "trade",  "hunter-tick"),      # 停用: Hunter/LiveRisk 推送降噪
    # ("13:35", "hunter-tick",     "trade",  "hunter-tick"),      # 停用: Hunter/LiveRisk 推送降噪
    # ("14:05", "hunter-tick",     "trade",  "hunter-tick"),      # 停用: Hunter/LiveRisk 推送降噪
    # ("14:35", "hunter-tick",     "trade",  "hunter-tick"),      # 停用: Hunter/LiveRisk 推送降噪
    ("15:10", "hunter-review",   "intel",  "hunter-review"),    # V16.0
    ("14:55", "S6 猎人",         "select", "strategy-s6"), # jaeger_hunter.py
    ("19:00", "盘后情报编译",    "intel",  "evening"),   # 整合当日数据/板块/regime
    ("19:12", "新闻情绪评分(P6)", "intel",  "finbert"),    # P6.1: FinBERT预筛选
    ("19:14", "关注股消息证据层(盘后)", "direct", "yoga_focus_news_context.py build --date today --session postclose --write --gateway"),
    ("19:18", "市场叙事推演",    "intel",  "narrative"), # V12.6: AI全局逻辑推演
    # ("19:22", "逻辑线选股(P9)",  "select", "logic-screen"),      # Disabled by user: reduce Fangtang push noise.
    ("19:27", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12
    # ("19:35", "消息雷达(晚)",    "intel",  "news"),  # Disabled by user: reduce Fangtang push noise.
    ("19:55", "信号追踪(P5.1)", "intel",  "signal-track"),
    # Critical evening catalyst push: keep before 20:00+ lower-priority evening tasks.
    ("19:58", "S7催化剂猎手",    "select", "s7-catalyst"), # V12.4: 热门板块补涨扫描
    ("20:01", "催化影子扫描",     "intel",  "catalyst-shadow"),    # Catalyst: run after S7 raw artifact refresh.
    ("17:12", "绩效回写(V17.3)", "intel",  "performance"),   # V17.3-P0: 信号T+1/T+3收益自动追踪
    ("17:22", "模拟盘更新(P2)", "intel",  "paper-trading"),  # V17.3-P2: 信号孵化器  # P5.1: 信号生命周期追踪
    ("17:25", "V23真值验证",       "intel",  "distill-verify"),  # V23: T+3纠偏验证
    ("20:00", "K线图渲染(V18.1)",  "intel",  "kline-render"),       # V18.1: 持仓+Top10 K线图
    ("20:05", "自进化分析(V16.0)", "intel",  "evolution"),  # V13.5: 自进化引擎
    ("20:08", "Hermes认知维护",   "intel",  "hermes-daily"),  # V19.0: 决策反思+记忆蒸馏
    ("20:10", "收盘巡检",        "intel",  "doctor"),
    ("20:12", "持仓回测(V20.2)",  "intel",  "position-backtest"),  # V20.2: 持仓周期回测
    ("20:17", "回测聚合(V20.2)",  "intel",  "backtest-hub"),        # V20.2: 统一聚合+策略权重
    ("20:19", "数据契约校验(P0)",  "intel",  "schema-guard"),        # P0: track schema contract guard
    ("19:26", "数据港市场情报(首版)", "direct", "yoga_data_harbor_market_intel.py build --stage first --write"),
    ("19:30", "数据港每日复盘",    "direct", "yoga_data_harbor_daily_review.py build --stage first --write --push"),  # 准时首版；允许缺少后续晚到证据
    # ("20:20", "晚间战报(V17.2)",  "intel",  "evening-report"),  # 停用: 用户要求关闭 20:20 evening-report
    ("20:22", "SBVB影子扫描",     "intel",  "sbvb-shadow"),       # SBVB: after sector_rotation is available
    ("20:26", "数据港市场情报(刷新)", "direct", "yoga_data_harbor_market_intel.py build --stage refresh --write"),
    ("20:30", "数据港每日复盘(刷新)", "direct", "yoga_data_harbor_daily_review.py build --stage refresh --write --push"),  # 晚到证据补齐后覆盖同日复盘
    ("20:32", "加速进化影子账本",  "direct", "yoga_accelerated_evolution.py build --write"),  # 数据港样本 → T+1/T+2 影子收益闭环
    ("20:34", "加速进化验收看板",  "direct", "yoga_accelerated_evolution_dashboard.py build --write"),  # 多日汇总胜率/回撤/来源有效性
    ("20:35", "数据港晚间AI观察",  "direct", "yoga_data_harbor_55_analysis.py build --write --push"),  # 读取 refresh 复盘，输出次日观察与方糖推送
    ("20:36", "KPL锁王执行线账本", "direct", "kpl_lock_king_execution_ledger.py build --write"),  # 锁王执行证据/成交真值待回填
    ("20:37", "三主线统一真值账本", "direct", "yoga_truth_ledger.py build --write"),
    ("20:38", "三主线AI裁决验收", "direct", "yoga_three_line_adjudication_backtest.py build --write"),
    ("20:42", "数据港AI准确率报告", "direct", "yoga_data_harbor_ai_accuracy_report.py build --write"),  # 聚合午间/晚间真实留样，自动更新只读评分面板
    ("16:35", "概念板块缓存(V14.1)", "intel",  "concept-cache"),
    ("16:30", "增减持监测(V14.1)", "intel",  "holder-monitor"),  # V14.1: 879板块成分股更新
    ("23:35", "隔夜新闻采集(晚)", "intel",  "overnight-news"),   # V13.1 隔夜新闻
    ("23:45", "隔夜预判(P2)",    "intel",  "overnight-predict"),  # V17.3-P2: 领先指标预判(美股盘中)

    # ─────────────────────────────────────────────────────────
    # ── 夜间选股管线 (等待用户22:00投喂feed) ──
    # 顺序: 用户投喂feed → Feed编译 → Pipeline汇聚 → AI决策
    # ─────────────────────────────────────────────────────────
    # 22:00 前后: 用户手动投喂 feed 数据
    ("22:30", "Feed编译",        "intel",  "feed-sync"), # V20.3-FIX: 先同步投喂文件再编译(原feed不同步)
    ("22:35", "威科夫锚点(V24)", "direct", "yoga_wyckoff_anchor.py"),  # V24: 解析报告→锚点注入
    ("22:45", "Watchlist精简",   "select", "prune"),     # AI精简watchlist
    # [V28-P3.1] yoga_quant 8 模块预热（在 23:10 pipeline / 23:25 Opus 终审前）
    ("23:08", "V28量化预热",        "direct", "yoga_quant_warmup.py"),  # V28: 8 个纯数学模块预热
    # ── V22: 三河汇流新任务 (Tushare 17:00后才有当日数据) ──
    ("17:08", "V22模式扫描",       "intel",  "pattern-scan"),  # V22: 全A股模式扫描(需17:00后日线数据)
    ("17:35", "V22龙虎榜跟单",     "intel",  "shadow-trade"),  # V22: 黄金席位跟单(龙虎榜~17:30发布)
    ("18:30", "V22龙虎榜重试",     "intel",  "shadow-trade"),  # V22: 龙虎榜数据常延迟到18:00+
    ("23:12", "V22三河汇流",       "intel",  "confluence"),     # V22: 汇合三条河流(pipeline之后)

    # ── [V29 数据飞轮] 真值闭环 + 量化打分 + 模型重训 ──
    ("17:25", "V29真值回填",       "direct", "yoga_truth_recorder.py record"),  # V29-①: 把当日候选股+T+1/T+2真值写入 ml_samples
    ("17:40", "V29 Shadow 打分",   "direct", "yoga_shadow_quant_scorer.py"),    # V29-②: shadow 候选 × yoga_quant 8模块（默认今天）
    ("23:50", "V29 XGBoost 重训", "direct", "yoga_xgb_trainer.py train"),       # V29-④b: 每晚刷新 P(t2≥3%) 模型

    ("23:10", "选股管线",        "select", "pipeline"),  # 汇聚 S1+S2+S6+S7+feed → Top10 → yoga_state
    ("23:25", "晚场终审",          "select", "opus-brain"),  # V22.1: 晚场终审(GPT 5.5主审 / DeepSeek V4 Flash降级)
    ("23:30", "AI决策(晚)",      "select", "brain-eve"), # V22.1: 检测opus→降级DeepSeek
    ("23:40", "V23蒸馏纠偏",       "intel",  "distill-correct"),  # V23: Opus审查DeepSeek
    ("23:50", "V23交叉验证",       "intel",  "distill-cross"),    # V23: 3模型交叉
    ("23:55", "每日投研报告(P7)",  "intel",  "daily-report"),  # P7: 研报汇编(后移5min)

    # ── V23: 量化进化任务 ──
    ("09:25", "V23竞价否决",        "intel",  "auction-veto"),    # V23: 竞价质量网关
    ("20:03", "V23信号富化",        "intel",  "signal-enrich"),   # V23: 日常增量富化(自进化前)

    # ── V25: 因子回测半月重跑(脚本内部判断1号/15号才执行) ──
    ("21:00", "V25因子回测",        "direct", "yoga_factor_monthly.py"),  # V25: 每月1/15号重跑29因子IC/IR+同步权重

    # ── V20.0: Copilot 主动推送 + 预测验证 ──
    # [V23.1精简] Copilot盯盘: 4次→2次 (10:30+14:00足够)
    # ("10:30", "Copilot盯盘摘要",  "intel",  "copilot-summary"),    # 停用: 摘要类方糖降噪
    # ("14:00", "Copilot盯盘摘要",  "intel",  "copilot-summary"),    # 停用: 摘要类方糖降噪
    ("10:33", "Tushare分钟价量确认", "direct", "yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN"),
    ("11:28", "KPL HTTP午间探针", "direct", "kpl_http_realtime_smoke.py"),
    ("11:29", "KPL HTTP午间探针(复验)", "direct", "kpl_http_realtime_smoke.py"),
    ("11:31", "数据港午间数据口刷新", "direct", "yoga_data_port_observer.py build --observer-window midday_pre_review --ts-code AUTO --freq 1MIN --stock-id AUTO"),
    ("11:33", "午间快讯雷达留痕", "direct", "jaeger_intraday_radar.py --no-push"),
    ("11:34", "KPL板块竞价午间留痕", "direct", "kaipanla_collector.py sector_auction"),
    ("11:46", "关注股消息证据层(午间)", "direct", "yoga_focus_news_context.py build --date today --session midday --write --gateway"),
    ("13:05", "KPL全量接口探针(下午开盘)", "direct", "yoga_kpl_interface_deep_review.py probe --window afternoon_open --write"),
    ("14:33", "Tushare分钟价量确认", "direct", "yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN"),
    ("15:02", "Tushare分钟价量确认", "direct", "yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN"),
    ("17:15", "预测验证(V20)",   "intel",  "prediction-verify"),  # V20.0 Phase3
    # [V23.1删除] Copilot收盘复盘 — 与晚间战报重复
    ("23:00", "训练数据编译(V20)",  "intel",  "training-compile"),   # V20: 等投喂文件就位后编译
]


def _log(msg, level="INFO"):
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[{ts}] [{level}] ⏰ {msg}", flush=True)


def _date_str(value=None) -> str:
    if value is None:
        value = datetime.datetime.now()
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, datetime.date):
        return value.strftime("%Y%m%d")
    return str(value).replace("-", "")


def _daily_cache_has_market_data(day: str) -> bool:
    cache_dir = os.path.join(BASE_PATH, "daily_cache", day)
    required = ["daily.csv", "daily_basic.csv"]
    for name in required:
        path = os.path.join(cache_dir, name)
        if not os.path.exists(path) or os.path.getsize(path) <= 32:
            return False
    return True


def _trade_calendar_status(day: str):
    """Return True/False from local trade calendar, or None when calendar is unavailable/stale."""
    if day in TRADING_DAY_OVERRIDES:
        return TRADING_DAY_OVERRIDES[day]
    cal_path = os.path.join(BASE_PATH, "factor_backtest", "data", "trade_cal.csv")
    if not os.path.exists(cal_path):
        return None
    try:
        latest = ""
        found = None
        with open(cal_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                cal_date = str(row.get("cal_date", "")).replace("-", "")
                if not cal_date:
                    continue
                latest = max(latest, cal_date)
                if cal_date == day:
                    found = str(row.get("is_open", "")).strip() == "1"
        if found is not None:
            return found
        # 避免用过期日历误判未来日期；例如当前本地日历只到 20260324。
        if latest and day > latest:
            return None
    except Exception as e:
        _log(f"⚠️ 读取交易日历失败，降级使用本地行情缓存: {e}", "WARN")
    return None


def _is_trading_day(value=None) -> bool:
    """按本地真实运行数据判断 A 股交易日；优先行情缓存，其次交易日历，最后周内降级。"""
    day = _date_str(value)
    if _daily_cache_has_market_data(day):
        return True
    cal_status = _trade_calendar_status(day)
    if cal_status is not None:
        return cal_status
    try:
        dt = datetime.datetime.strptime(day, "%Y%m%d")
    except ValueError:
        dt = datetime.datetime.now()
    is_weekday = dt.weekday() < 5
    if is_weekday:
        _log(f"⚠️ {day} 无本地交易日历/行情缓存，按工作日降级判断为交易日", "WARN")
    return is_weekday


# 任务超时配置（秒）
TASK_TIMEOUT = {
    "data": 300,
    "morning": 600,     # 盘前情报含AI调用        # 数据刷新 5min
    "narrative": 600,   # 叙事引擎 10min（含AI调用）
    "emotion": 120,     # 情绪阶段判断 2min
    "auction-warmup": 60,  # V12.8 竞价预热 1min
    "scan": 30,                # V17.3fix: 竞价扫描 30s
    "brain": 600,       # AI决策 10min
    "brain-eve": 600,   # AI决策(晚) 10min
    "opus-brain": 300,   # V22.1 晚场终审 5min
    "pipeline": 300,    # 选股管线 5min
    "evening": 600,     # 盘后情报 10min
    "feed": 300,        # Feed编译 5min
    "feed-sync": 300,   # Feed同步+编译 5min
    "news": 900,        # 消息雷达 15min（含大量AI调用）
    "finbert": 120,     # FinBERT评分 2min
    "volatility": 120,  # GARCH波动率 2min
    "signal-track": 300, # 信号追踪 5min
    "evolution": 180,
    "evening-report": 60,    # 晚间战报 1min
    "daily-report": 180,
    "morning-ferment": 300,  # P8 晨间发酵 5min（晨间网络抖动时避免误杀）
    "logic-screen": 120,
    "capital-convergence": 180,
    "overnight-news": 360,   # 隔夜新闻 6min（多源抓取+AI摘要）
    "narrative-confirm": 30,   # V17.3fix: 竞价叙事确认 30s(避免堵塞09:26)
    "nextday-confirm": 30,     # V17.3fix: 次日确认 30s
    "leader-scan": 90,         # V14.1 龙头扫描 1.5min
    "concept-cache": 600,      # V14.1 概念板块缓存 10min
    "holder-monitor": 120,    # V14.1 增减持监测 2min      # V14.1 概念板块缓存 10min         # V14.1 龙头扫描 1.5min
    "kpl-auction-warmup": 60,    # V15.0
    "kpl-auction-snapshot": 120,  # V15.0
    "kpl-auction-judge": 120,     # V17.0
    "kpl_dabanlist_smoke.py": 60,
    "kpl-collector-start": 60,   # V15.0（仅启动）
    "kpl-collector-stop": 120,   # V15.0
    "hunter-cycle": 180,     # V16.0
    "hunter-tick": 180,      # V23.2: 网络抖动时留缓冲，减少误报重试
    "health": 180,           # V23.2: 独立monitor体检（含AI推演）
    "resonance": 120,        # V23.2: 独立共振检测
    "watchdog": 120,         # V23.2: 独立看门狗，避免偶发DNS抖动误超时
    "hunter-review": 60,     # V16.0
    "jaeger_judgement_backtest.py": 120,  # V24: 判断回测 2min     # V16.0
    "yoga_wyckoff_anchor.py": 60,         # V24: 锚点解析 1min
    "yoga_quant_warmup.py": 30,           # V28-P3.1: 8 模块 import 预热 ≤30s
    "yoga_truth_recorder.py record": 60,         # V29-①: 当日真值回填 1min
    "yoga_shadow_quant_scorer.py": 120,          # V29-②: shadow×yoga_quant 打分 2min
    "yoga_xgb_trainer.py train": 120,            # V29-④b: XGBoost 二分类重训 ≤2min
    "kpl-archive": 120,      # V18.1 KPL归档
    "kline-render": 180,     # V18.1 K线渲染
    "rsync-vps": 120,        # V18.1 rsync同步
    "copilot-summary": 120,  # V20.0 Copilot盯盘摘要（含AI调用）
    "copilot-evening": 180,  # V20.0 Copilot收盘复盘（含AI调用）
    "prediction-verify": 120, # V20.0 预测验证
    "training-compile": 120,   # V20 训练数据编译（I/O抖动时留缓冲）
    "position-backtest": 180,  # V20.2 持仓周期回测
    "backtest-hub": 120,       # V20.2 回测聚合引擎
    "pattern-scan": 60,        # V22 全A股模式扫描(~26s)
    "shadow-trade": 120,       # V22 龙虎榜跟单
    "sbvb-shadow": 180,        # SBVB shadow-only 扫描
    "sbvb-replay": 120,        # SBVB shadow 真值回放
    "confluence": 120,         # V22 三河汇流（读多源候选，偶发I/O抖动）
    "distill-correct": 300,    # V23 蒸馏纠偏 5min
    "distill-cross": 300,      # V23 交叉验证 5min
    "distill-verify": 120,     # V23 真值验证 2min
    "auction-veto": 120,       # V23 竞价否决 2min
    "signal-enrich": 600,      # V23 信号富化 10min
    "schema-guard": 90,        # P0 数据契约校验 1.5min
    "kpl_intraday_tracker.py verify": 120,  # V26 共振雷达验证 2min
    "yoga_data_harbor_daily_review.py build --stage first --write --push": 120,
    "yoga_data_harbor_daily_review.py build --stage refresh --write --push": 120,
    "yoga_data_harbor_market_intel.py build --stage first --write": 180,
    "yoga_data_harbor_market_intel.py build --stage refresh --write": 180,
    "kpl_http_realtime_smoke.py": 90,
    "yoga_kpl_interface_deep_review.py probe --window morning_open --write": 1200,
    "yoga_kpl_interface_deep_review.py probe --window afternoon_open --write": 1200,
    "yoga_kpl_interface_deep_review.py probe --window post_close --write": 1200,
    "yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2": 180,
    "yoga_data_port_observer.py build --observer-window midday_pre_review --ts-code AUTO --freq 1MIN --stock-id AUTO": 150,
    "jaeger_intraday_radar.py --no-push": 120,
    "kaipanla_collector.py sector_auction": 60,
    "yoga_data_harbor_55_analysis.py build --write --push": 180,
    "yoga_data_harbor_ai_accuracy_report.py build --write": 120,
    "yoga_accelerated_evolution.py build --write": 120,
    "yoga_accelerated_evolution_dashboard.py build --write": 120,
    "kpl_lock_king_execution_ledger.py build --write": 90,
    "yoga_truth_ledger.py build --write": 120,
    "yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN": 90,
    "factor_backtest/intraday_truth_loop.py --date today": 120,
    "yoga_gemini_scenario_accuracy_tracker.py build --date today --fetch-live --write": 120,
    "yoga_opening_scenario_prior_compare_summary.py build --date today --lookback-days 5 --write": 60,
    "yoga_opening_manual_advice_guard.py run --phase auction --write": 120,
    "yoga_opening_manual_advice_guard.py run --phase opening --write": 1080,
    "yoga_opening_manual_advice_guard.py run --phase opening --write --once": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t0925 --write": 90,
    "yoga_opening_scenario_validator.py run --date today --phase t0935 --fetch-live --write --push --push-policy critical": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --push --push-policy summary": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --compare-prior-context": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --compare-prior-context": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1035 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1105 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1335 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1405 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --push --push-policy balanced": 120,
    "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context": 120,
    "yoga_three_line_evidence_builder.py build --trigger-time 09:33 --write": 90,
    "yoga_three_line_adjudicator.py run --trigger-time 09:33 --write": 90,
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:33 --allow-push --write": 60,
    "yoga_three_line_evidence_builder.py build --trigger-time 09:37 --write": 90,
    "yoga_three_line_adjudicator.py run --trigger-time 09:37 --write": 90,
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:37 --allow-push --write": 60,
    "yoga_three_line_evidence_builder.py build --trigger-time 09:45 --write": 90,
    "yoga_three_line_adjudicator.py run --trigger-time 09:45 --write": 90,
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:45 --allow-push --write": 60,
    "factor_backtest/intraday_watch.py --date today --push-watch-summary --auto-pro-review": 360,
    "factor_backtest/intraday_watch.py --date today --auto-pro-review": 360,
    "yoga_intraday_urgent_sentinel.py run --date today --write --push": 120,
    "yoga_focus_news_context.py build --date today --session morning --write --gateway": 120,
    "yoga_focus_news_context.py build --date today --session midday --write --gateway": 120,
    "yoga_focus_news_context.py build --date today --session postclose --write --gateway": 120,
    "yoga_three_line_adjudication_backtest.py build --write": 90,
    "kpl_observation_acceptance.py build-watchlist --write": 90,
    "kpl_observation_acceptance.py confirm --stage auction --write": 120,
    "kpl_observation_acceptance.py confirm --stage minute --write": 120,
    "kpl_observation_acceptance.py confirm --stage minute-late --write": 120,
    "kpl_lock_king_live_guard.py run --phase LOCK_WATCH --write": 90,
    "kpl_lock_king_live_guard.py run --phase LOCK_FORMING --write": 90,
    "kpl_lock_king_live_guard.py run --phase LOCK_EXECUTION --write": 90,
    "kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write": 90,

      # 隔夜新闻采集 2min  # P12 资金合力 3min     # P9 逻辑线选股 2min # 研报生成 3min
}
DEFAULT_TIMEOUT = 300   # 默认 5min

# V14.3++ P2: 任务依赖关系（前置任务必须在当天已完成才触发后续任务）
TASK_DEPS = {
    "narrative": "evening",       # 叙事推演 依赖 盘后情报编译
    "sbvb-shadow": "sbvb-sector",  # SBVB 依赖当日 sector_rotation
    "brain-eve": "pipeline",      # Brain决策 依赖 选股管线
    "opus-brain": "pipeline",      # V22.1: 晚场终审 依赖 管线
    "confluence": "pipeline",      # V22: 汇合引擎 依赖 管线(河流3)
    "distill-correct": "brain-eve",  # V23: 纠偏依赖晚场决策完成
    "yoga_accelerated_evolution.py build --write": "yoga_data_harbor_daily_review.py build --stage refresh --write --push",
    "yoga_data_harbor_55_analysis.py build --write --push": "yoga_data_harbor_daily_review.py build --stage refresh --write --push",
    "yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2": "yoga_kpl_interface_deep_review.py probe --window post_close --write",
    "yoga_accelerated_evolution_dashboard.py build --write": "yoga_accelerated_evolution.py build --write",
    "kpl_lock_king_execution_ledger.py build --write": "yoga_accelerated_evolution_dashboard.py build --write",
    "yoga_truth_ledger.py build --write": "kpl_lock_king_execution_ledger.py build --write",
    "yoga_three_line_adjudicator.py run --trigger-time 09:33 --write": "yoga_three_line_evidence_builder.py build --trigger-time 09:33 --write",
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:33 --allow-push --write": "yoga_three_line_adjudicator.py run --trigger-time 09:33 --write",
    "yoga_three_line_adjudicator.py run --trigger-time 09:37 --write": "yoga_three_line_evidence_builder.py build --trigger-time 09:37 --write",
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:37 --allow-push --write": "yoga_three_line_adjudicator.py run --trigger-time 09:37 --write",
    "yoga_three_line_adjudicator.py run --trigger-time 09:45 --write": "yoga_three_line_evidence_builder.py build --trigger-time 09:45 --write",
    "yoga_three_line_fangtang_guard.py run --trigger-time 09:45 --allow-push --write": "yoga_three_line_adjudicator.py run --trigger-time 09:45 --write",
    "yoga_three_line_adjudication_backtest.py build --write": "yoga_truth_ledger.py build --write",
    "yoga_opening_scenario_prior_compare_summary.py build --date today --lookback-days 5 --write": "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context",
}

TASK_DEP_ARTIFACTS = {
    "pipeline": ["track/pipeline_report_{date}.json", "track/ai_focus.json"],
    "brain-eve": ["track/brain_evening_{date}.json"],
    "evening": ["regime_today.json", "track/sector_filter.json"],
    "sbvb-sector": ["track/sector_rotation_{date}.json"],
    "yoga_data_port_observer.py build --observer-window midday_pre_review --ts-code AUTO --freq 1MIN --stock-id AUTO": ["track/daily_market_data_port_summary_{date}.json"],
    "jaeger_intraday_radar.py --no-push": ["track/intraday_alert_{date}.json"],
    "kaipanla_collector.py sector_auction": ["track/kaipanla/sector_auction_{date}.json"],
    "yoga_data_harbor_daily_review.py build --stage refresh --write --push": ["track/data_harbor_daily_review_{date}.json"],
    "yoga_data_harbor_market_intel.py build --stage first --write": ["track/data_harbor_market_intel_{date}.json"],
    "yoga_data_harbor_market_intel.py build --stage refresh --write": ["track/data_harbor_market_intel_{date}.json"],
    "yoga_data_harbor_55_analysis.py build --write --push": ["track/data_harbor_55_analysis_{date}.json"],
    "yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context": ["track/opening_scenario/opening_scenario_compare_{date}_t1450.json"],
    "yoga_opening_scenario_prior_compare_summary.py build --date today --lookback-days 5 --write": ["track/opening_scenario/opening_scenario_prior_compare_summary_{date}.json"],
    "yoga_focus_news_context.py build --date today --session morning --write --gateway": ["track/focus_news_context_{date}_morning.json"],
    "yoga_focus_news_context.py build --date today --session midday --write --gateway": ["track/focus_news_context_{date}_midday.json"],
    "yoga_focus_news_context.py build --date today --session postclose --write --gateway": ["track/focus_news_context_{date}_postclose.json"],
    "yoga_kpl_interface_deep_review.py probe --window morning_open --write": ["track/kpl_interface_full_probe_{date}_morning_open.json"],
    "yoga_kpl_interface_deep_review.py probe --window afternoon_open --write": ["track/kpl_interface_full_probe_{date}_afternoon_open.json"],
    "yoga_kpl_interface_deep_review.py probe --window post_close --write": ["track/kpl_interface_full_probe_{date}_post_close.json"],
    "yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2": ["track/kpl_interface_deep_review_{date}.json"],
}

ACCELERATION_PAUSED_METHODS = {
    "daily-report": "replaced_by_data_harbor_review",
    "sbvb-shadow": "blocked_and_not_in_acceleration_loop",
    "yoga_factor_monthly.py": "heavy_monthly_backtest_not_needed_for_daily_shadow_revenue",
    "kline-render": "visual_output_not_needed_for_daily_shadow_revenue",
}

THREE_LINE_QUALIFICATION_PAUSED_METHODS: dict[str, str] = {
    "brain": "main_brain_waiting_for_three_line_promotion",
    "brain-eve": "main_brain_waiting_for_three_line_promotion",
    "opus-brain": "final_review_waiting_for_three_line_promotion",
    "overnight-predict": "legacy_prediction_waiting_for_three_line_promotion",
    "auction-warmup": "legacy_auction_scan_waiting_for_three_line_promotion",
    "scan": "legacy_auction_scan_waiting_for_three_line_promotion",
    "narrative-confirm": "legacy_narrative_confirm_waiting_for_three_line_promotion",
    "nextday-confirm": "legacy_nextday_confirm_waiting_for_three_line_promotion",
    "kpl-auction-judge": "legacy_kpl_auction_judge_waiting_for_three_line_promotion",
    "leader-scan": "legacy_leader_scan_waiting_for_three_line_promotion",
    "pipeline": "legacy_selection_chain_waiting_for_three_line_promotion",
    "prune": "legacy_watchlist_chain_waiting_for_three_line_promotion",
    "feed-sync": "legacy_feed_pipeline_waiting_for_three_line_promotion",
    "yoga_wyckoff_anchor.py": "legacy_feed_pipeline_waiting_for_three_line_promotion",
    "strategy-s6": "legacy_hunter_selection_waiting_for_three_line_promotion",
    "hunter-cycle": "legacy_hunter_intraday_waiting_for_three_line_promotion",
    "hunter-review": "legacy_hunter_review_waiting_for_three_line_promotion",
    "resonance": "trade_resonance_waiting_for_three_line_promotion",
    "shadow-trade": "legacy_shadow_trade_waiting_for_three_line_promotion",
    "pattern-scan": "legacy_pattern_scan_waiting_for_three_line_promotion",
    "confluence": "legacy_confluence_waiting_for_three_line_promotion",
    "paper-trading": "legacy_paper_trading_waiting_for_three_line_promotion",
    "pick-result": "legacy_pick_feedback_waiting_for_three_line_promotion",
    "performance": "legacy_performance_tracking_waiting_for_three_line_promotion",
    "signal-track": "legacy_signal_lifecycle_waiting_for_three_line_promotion",
    "distill-verify": "legacy_distill_chain_waiting_for_three_line_promotion",
    "distill-correct": "legacy_distill_chain_waiting_for_three_line_promotion",
    "distill-cross": "legacy_distill_chain_waiting_for_three_line_promotion",
    "capital-convergence": "legacy_capital_signal_waiting_for_three_line_promotion",
    "finbert": "legacy_news_sentiment_waiting_for_three_line_promotion",
    "narrative": "legacy_narrative_ai_waiting_for_three_line_promotion",
    "volatility": "legacy_volatility_model_waiting_for_three_line_promotion",
    "evolution": "legacy_evolution_report_waiting_for_three_line_promotion",
    "hermes-daily": "legacy_memory_maintenance_waiting_for_three_line_promotion",
    "position-backtest": "legacy_position_backtest_waiting_for_three_line_promotion",
    "backtest-hub": "legacy_backtest_hub_waiting_for_three_line_promotion",
    "auction-veto": "legacy_auction_veto_waiting_for_three_line_promotion",
    "signal-enrich": "legacy_signal_enrichment_waiting_for_three_line_promotion",
    "prediction-verify": "legacy_prediction_verify_waiting_for_three_line_promotion",
    "training-compile": "legacy_training_compile_waiting_for_three_line_promotion",
    "jaeger_judgement_backtest.py": "legacy_ai_judgement_backtest_waiting_for_three_line_promotion",
    "jaeger_intraday_radar.py --no-push": "legacy_intraday_radar_waiting_for_three_line_promotion",
    "yoga_truth_recorder.py record": "legacy_training_sample_write_waiting_for_three_line_promotion",
    "yoga_shadow_quant_scorer.py": "legacy_shadow_quant_waiting_for_three_line_promotion",
    "yoga_xgb_trainer.py train": "legacy_model_training_waiting_for_three_line_promotion",
    "yoga_quant_warmup.py": "legacy_quant_warmup_waiting_for_three_line_promotion",
    "yoga_factor_monthly.py": "legacy_factor_backtest_waiting_for_three_line_promotion",
}

NEEDS_MARKET_DATA = {
    'strategy-s2', 'strategy-s6',
    'data', 'emotion', 'volatility', 'evening',
    'finbert', 'pick-result', 'performance',
    'paper-trading', 'signal-track', 'evolution',
    'kline-render', 'evening-report', 'prediction-verify',
    'training-compile', 'capital-convergence',
    'logic-screen', 'narrative',
    'pattern-scan', 'shadow-trade', 'sbvb-shadow', 'sbvb-replay', 'confluence',
    'auction-veto', 'signal-enrich',
    'kpl_http_realtime_smoke.py',
    'yoga_data_port_observer.py build --observer-window midday_pre_review --ts-code AUTO --freq 1MIN --stock-id AUTO',
    'jaeger_intraday_radar.py --no-push',
    'kaipanla_collector.py sector_auction',
    'yoga_kpl_interface_deep_review.py probe --window morning_open --write',
    'yoga_kpl_interface_deep_review.py probe --window afternoon_open --write',
    'yoga_kpl_interface_deep_review.py probe --window post_close --write',
    'yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2',
    'yoga_data_harbor_55_analysis.py build --write --push',
    'yoga_data_harbor_market_intel.py build --stage first --write',
    'yoga_data_harbor_market_intel.py build --stage refresh --write',
    'yoga_data_harbor_daily_review.py build --stage first --write --push',
    'yoga_data_harbor_daily_review.py build --stage refresh --write --push',
    'kpl_observation_acceptance.py build-watchlist --write',
    'kpl_observation_acceptance.py confirm --stage auction --write',
    'kpl_observation_acceptance.py confirm --stage minute --write',
    'kpl_observation_acceptance.py confirm --stage minute-late --write',
    'kpl_lock_king_live_guard.py run --phase LOCK_WATCH --write',
    'kpl_lock_king_live_guard.py run --phase LOCK_FORMING --write',
    'kpl_lock_king_live_guard.py run --phase LOCK_EXECUTION --write',
    'kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write',
    'yoga_accelerated_evolution.py build --write',
    'kpl_lock_king_execution_ledger.py build --write',
    'yoga_truth_ledger.py build --write',
    'yoga_opening_manual_advice_guard.py run --phase auction --write',
    'yoga_opening_manual_advice_guard.py run --phase opening --write',
    'yoga_opening_manual_advice_guard.py run --phase opening --write --once',
    'yoga_opening_scenario_validator.py run --date today --phase t0925 --write',
    'yoga_opening_scenario_validator.py run --date today --phase t0935 --fetch-live --write --push --push-policy critical',
    'yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --push --push-policy summary',
    'yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --compare-prior-context',
    'yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --compare-prior-context',
    'yoga_opening_scenario_validator.py run --date today --phase t1035 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1105 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1335 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1405 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --push --push-policy balanced',
    'yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context',
    'yoga_gemini_scenario_accuracy_tracker.py build --date today --fetch-live --write',
    'yoga_three_line_evidence_builder.py build --trigger-time 09:33 --write',
    'yoga_three_line_adjudicator.py run --trigger-time 09:33 --write',
    'yoga_three_line_fangtang_guard.py run --trigger-time 09:33 --allow-push --write',
    'yoga_three_line_evidence_builder.py build --trigger-time 09:37 --write',
    'yoga_three_line_adjudicator.py run --trigger-time 09:37 --write',
    'yoga_three_line_fangtang_guard.py run --trigger-time 09:37 --allow-push --write',
    'yoga_three_line_evidence_builder.py build --trigger-time 09:45 --write',
    'yoga_three_line_adjudicator.py run --trigger-time 09:45 --write',
    'yoga_three_line_fangtang_guard.py run --trigger-time 09:45 --allow-push --write',
    'yoga_three_line_adjudication_backtest.py build --write',
}

TASK_SPECS = build_task_specs(
    SCHEDULE,
    TASK_TIMEOUT,
    DEFAULT_TIMEOUT,
    TASK_DEPS,
    TASK_DEP_ARTIFACTS,
    NEEDS_MARKET_DATA,
)


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _schedule_task_key(today: str, sched_time: str, task_name: str, engine: str, method: str) -> str:
    task_id = make_task_id(sched_time, engine, method, task_name)
    return f"{today}_{task_id}"


def _task_key_contains_method(task_key: str, method: str) -> bool:
    return task_key.endswith(f"_{method}") or f"_{method}_" in task_key


def _artifact_fresh(path_template: str, today: str) -> bool:
    path = os.path.join(BASE_PATH, path_template.format(date=today))
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    try:
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path))
        return mtime.strftime("%Y%m%d") == today
    except Exception:
        return False


def _record_artifact_check(store: SchedulerStore, today: str, task_key: str, path_template: str) -> bool:
    rel = path_template.format(date=today)
    path = os.path.join(BASE_PATH, rel)
    exists_flag = os.path.exists(path)
    size_bytes = os.path.getsize(path) if exists_flag else 0
    fresh_flag = _artifact_fresh(path_template, today)
    store.record_artifact(
        date=today,
        task_key=task_key,
        path=rel,
        exists_flag=exists_flag,
        fresh_flag=fresh_flag,
        size_bytes=size_bytes,
        checked_at=_now_str(),
    )
    return fresh_flag


def _dependency_satisfied(method: str, executed_today: set, today: str, store: SchedulerStore = None, task_key: str = "") -> bool:
    dep_method = TASK_DEPS.get(method)
    if not dep_method:
        return True
    dep_done = any(_task_key_contains_method(k, dep_method) for k in executed_today)
    if store is not None:
        dep_done = dep_done or dep_method in store.successful_methods(today)
    artifacts = TASK_DEP_ARTIFACTS.get(dep_method, [])
    if store is not None and task_key:
        artifacts_ok = all(_record_artifact_check(store, today, task_key, p) for p in artifacts) if artifacts else True
    else:
        artifacts_ok = all(_artifact_fresh(p, today) for p in artifacts) if artifacts else True
    return dep_done and artifacts_ok


def _wait_for_dependency(method: str, executed_today: set, today: str, timeout_seconds: int = 180,
                         store: SchedulerStore = None, task_key: str = "") -> bool:
    dep_method = TASK_DEPS.get(method)
    if not dep_method:
        return True
    deadline = time.time() + timeout_seconds
    while time.time() <= deadline:
        if _dependency_satisfied(method, executed_today, today, store=store, task_key=task_key):
            return True
        time.sleep(10)
    return False


def _run_task(engine_name: str, method: str) -> dict:
    """执行引擎任务（带超时保护）"""
    def _finalize_result(result, target: str, kind: str) -> dict:
        task_status = result.task_status or {}
        status_name = str(task_status.get("status", "")).strip().lower()
        ok = task_status_is_ok(task_status) if task_status else result.ok
        message = str(task_status.get("message", "")).strip()

        if result.timed_out:
            _log(f"⏰ {kind}超时且已终止进程组: {target}", "ERROR")
            return {"ok": False, "status": "failed", "exit_code": result.returncode, "error": f"timeout:{target}"}
        if result.missing:
            _log(f"❌ {kind}不存在: {result.missing}", "ERROR")
            return {"ok": False, "status": "failed", "exit_code": result.returncode, "error": f"missing:{result.missing}"}
        if not ok:
            _log(f"❌ {kind}失败 (exit={result.returncode}): {target}", "ERROR")
            return {
                "ok": False,
                "status": status_name or "failed",
                "exit_code": result.returncode if result.returncode is not None else 1,
                "error": message or f"failed:{target}",
            }

        if status_name in {"partial_success", "budget_completed", "skipped", "deferred"}:
            _log(f"ℹ️ {target} 状态={status_name}: {message or 'non-blocking'}")
        return {
            "ok": True,
            "status": status_name or "success",
            "exit_code": result.returncode if result.returncode is not None else 0,
            "error": message,
        }

    engine_map = {
        "intel":  "yoga_engine_intel.py",
        "select": "yoga_engine_select.py",
        "trade":  "yoga_engine_trade.py",
    }
    # V24: direct 引擎 — 直接执行脚本
    if engine_name == "direct":
        parts = shlex.split(method)
        if not parts:
            _log("direct 任务为空", "ERROR")
            return {"ok": False, "status": "failed", "exit_code": 1, "error": "direct task empty"}
        script = parts[0]
        args = parts[1:]
        timeout = TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT)
        arg_text = " ".join(args)
        runtime_python = resolve_python_interpreter("python3", BASE_PATH)
        _log(f"▶ 直接执行: {runtime_python} {script} {arg_text} (超时={timeout}s)")
        status_fd, status_path = tempfile.mkstemp(prefix="yoga_sched_status_", suffix=".json")
        os.close(status_fd)
        try:
            result = run_python_script(
                script,
                args,
                timeout=timeout,
                cwd=BASE_PATH,
                python=runtime_python,
                log=lambda m: _log(m, "ERROR"),
                task_status_file=status_path,
            )
        finally:
            if os.path.exists(status_path):
                try:
                    os.remove(status_path)
                except OSError:
                    pass
        return _finalize_result(result, script, "直接脚本")

    script = engine_map.get(engine_name)
    if not script:
        _log(f"未知引擎: {engine_name}", "ERROR")
        return {"ok": False, "status": "failed", "exit_code": 1, "error": f"unknown engine:{engine_name}"}

    timeout = TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT)
    runtime_python = resolve_python_interpreter(sys.executable, BASE_PATH)
    _log(f"▶ 执行: {runtime_python} {script} {method} (超时={timeout}s)")
    status_fd, status_path = tempfile.mkstemp(prefix="yoga_sched_status_", suffix=".json")
    os.close(status_fd)
    try:
        result = run_python_script(
            script,
            [method],
            timeout=timeout,
            cwd=BASE_PATH,
            python=runtime_python,
            log=lambda m: _log(m, "ERROR"),
            task_status_file=status_path,
        )
    finally:
        if os.path.exists(status_path):
            try:
                os.remove(status_path)
            except OSError:
                pass
    return _finalize_result(result, f"{engine_name}.{method}", "任务")


def _run_task_with_ledger(engine_name: str, method: str, task_name: str = "manual-run",
                          sched_time: str = "manual") -> bool:
    today = datetime.datetime.now().strftime("%Y%m%d")
    task_id = make_task_id(sched_time, engine_name, method, task_name)
    task_key = _schedule_task_key(today, sched_time, task_name, engine_name, method)
    store = SchedulerStore()
    store.record_scheduled(
        date=today,
        task_key=task_key,
        task_id=task_id,
        task_name=task_name,
        engine=engine_name,
        method=method,
        schedule_time=sched_time,
        scheduled_at=_now_str(),
        metadata={"manual": True, "timeout": TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT)},
    )
    store.mark_started(date=today, task_key=task_key, started_at=_now_str())
    task_result = _run_task(engine_name, method)
    if task_result["status"] == "skipped":
        store.mark_skipped(date=today, task_key=task_key, reason=task_result.get("error", "skipped"), finished_at=_now_str())
    else:
        store.mark_finished(
            date=today,
            task_key=task_key,
            ok=task_result["ok"],
            finished_at=_now_str(),
            exit_code=task_result["exit_code"],
            error=task_result.get("error", ""),
        )
    return task_result["ok"]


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
    store = SchedulerStore()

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
            task_id = make_task_id(sched_time, engine, method, task_name)
            task_key = _schedule_task_key(today_str, sched_time, task_name, engine, method)
            spec = TASK_SPECS.get(task_id)
            if task_key in executed_today or store.is_terminal(today_str, task_key):
                executed_today.add(task_key)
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
                store.record_scheduled(
                    date=today_str,
                    task_key=task_key,
                    task_id=task_id,
                    task_name=task_name,
                    engine=engine,
                    method=method,
                    schedule_time=sched_time,
                    scheduled_at=_now_str(),
                    metadata={
                        "timeout": spec.timeout if spec else TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT),
                        "resource_group": spec.resource_group if spec else "default",
                        "deps": spec.deps if spec else [],
                    },
                )
                if method in ACCELERATION_PAUSED_METHODS:
                    reason = f"acceleration_focus_pause:{ACCELERATION_PAUSED_METHODS[method]}"
                    _log(f"⏭ 加速模式暂停旧链路: {task_name} ({reason})")
                    executed_today.add(task_key)
                    store.mark_skipped(date=today_str, task_key=task_key, reason=reason, finished_at=_now_str())
                    continue
                if method in THREE_LINE_QUALIFICATION_PAUSED_METHODS:
                    reason = f"three_line_qualification_pause:{THREE_LINE_QUALIFICATION_PAUSED_METHODS[method]}"
                    _log(f"⏭ 三主线合格前暂停旧业务: {task_name} ({reason})")
                    executed_today.add(task_key)
                    store.mark_skipped(date=today_str, task_key=task_key, reason=reason, finished_at=_now_str())
                    continue
                if not is_trading:
                    # 1) 盘中任务(09:15-15:15): 全部跳过, 含 KPL 竞价预热
                    if sched_time >= "09:15" and sched_time <= "15:15":
                        _log(f"⏭ 非交易日跳过(盘中): {task_name}")
                        executed_today.add(task_key)
                        store.mark_skipped(date=today_str, task_key=task_key, reason="non_trading_intraday", finished_at=_now_str())
                        continue
                    # 2) 盘后任务(15:16-20:45): 需行情数据的跳过
                    if sched_time >= "15:16" and sched_time <= "20:45" and method in NEEDS_MARKET_DATA:
                        _log(f"⏭ 非交易日跳过(盘后无数据): {task_name}")
                        executed_today.add(task_key)
                        store.mark_skipped(date=today_str, task_key=task_key, reason="non_trading_no_market_data", finished_at=_now_str())
                        continue
                    # 3) 盘前选股(08:13-08:16): 需行情数据的跳过
                    if sched_time >= "08:13" and sched_time <= "08:16" and method in NEEDS_MARKET_DATA:
                        _log(f"⏭ 非交易日跳过(盘前无数据): {task_name}")
                        executed_today.add(task_key)
                        store.mark_skipped(date=today_str, task_key=task_key, reason="non_trading_premarket", finished_at=_now_str())
                        continue

                # V14.3++ P2: 前置依赖检查
                dep_method = TASK_DEPS.get(method)
                if dep_method:
                    if not _dependency_satisfied(method, executed_today, today_str, store=store, task_key=task_key):
                        _log(f"⏳ 等待前置任务/产物: {task_name} 依赖 {dep_method}")
                        if not _wait_for_dependency(method, executed_today, today_str, store=store, task_key=task_key):
                            _log(f"❌ 前置依赖未满足，跳过任务: {task_name} 依赖 {dep_method}", "ERROR")
                            executed_today.add(task_key)
                            store.mark_blocked(date=today_str, task_key=task_key, reason=f"dependency_not_satisfied:{dep_method}", finished_at=_now_str())
                            continue

                _log(f"🔔 触发: [{sched_time}] {task_name}")
                store.mark_started(date=today_str, task_key=task_key, started_at=_now_str())
                task_result = _run_task(engine, method)
                ok = task_result["ok"]
                if task_result["status"] == "skipped":
                    store.mark_skipped(
                        date=today_str,
                        task_key=task_key,
                        reason=task_result.get("error", "skipped"),
                        finished_at=_now_str(),
                    )
                else:
                    store.mark_finished(
                        date=today_str,
                        task_key=task_key,
                        ok=ok,
                        finished_at=_now_str(),
                        exit_code=task_result["exit_code"],
                        error=task_result.get("error", ""),
                    )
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
                            retry_result = _run_task(eng, meth)
                            ok2 = retry_result["ok"]
                            executed_today.add(rk)
                            if not ok2:
                                _log(f"❌ 重试仍失败: {tname}", "ERROR")
                                try:
                                    from jaeger_core import push_wechat
                                    failed_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                    push_wechat(
                                        "🚨 YOGA | 任务重试仍失败",
                                        f"{tname} ({eng}.{meth})\n失败时间: {failed_at}\n请人工检查",
                                    )
                                except Exception:
                                    pass
                            else:
                                _log(f"✅ 重试成功: {tname}")
                        t = threading.Thread(target=_delayed_retry, daemon=True)
                        t.start()
                    else:
                        # [V23.1精简] 首次失败不推送，重试逻辑会自动处理
                        _log(f"⚠️ 任务已重试过仍失败: {task_name} ({engine}.{method})", "ERROR")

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


def print_ledger(limit: int = 20):
    today = datetime.datetime.now().strftime("%Y%m%d")
    rows = SchedulerStore().recent_runs(today, limit=limit)
    print(f"\n{'='*80}")
    print(f"⏰ YOGA Scheduler Ledger {today} 最近 {len(rows)} 条")
    print(f"{'='*80}")
    for row in rows:
        started = row.get("started_at") or row.get("scheduled_at") or ""
        print(
            f"{started:<19} {row.get('status',''):<8} "
            f"{row.get('engine','')}.{row.get('method','')} "
            f"attempt={row.get('attempt')} exit={row.get('exit_code')}"
        )
        if row.get("error"):
            print(f"  reason: {row['error']}")
    print(f"{'='*80}\n")


if __name__ == '__main__':
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == 'list':
            list_schedule()
        elif cmd == 'ledger':
            limit = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 20
            print_ledger(limit=limit)
        elif cmd == 'status':
            yoga_state.print_status()
        elif cmd == 'run' and len(sys.argv) > 2:
            # 手动执行: python3 yoga_scheduler.py run select.pipeline
            parts = sys.argv[2].split('.')
            if parts[0] == 'direct' and len(parts) >= 2:
                direct_method = '.'.join(parts[1:])
                if len(sys.argv) > 3:
                    direct_method = ' '.join([direct_method] + sys.argv[3:])
                ok = _run_task_with_ledger('direct', direct_method)
                raise SystemExit(0 if ok else 1)
            elif len(parts) == 2:
                ok = _run_task_with_ledger(parts[0], parts[1])
                raise SystemExit(0 if ok else 1)
            else:
                print("格式: python3 yoga_scheduler.py run <engine>.<method>")
                print("示例: python3 yoga_scheduler.py run select.pipeline")
                print("示例: python3 yoga_scheduler.py run direct.kpl_intraday_tracker.py verify")
                raise SystemExit(2)
        elif cmd == '--daemon':
            # 后台守护模式
            _log("以守护模式启动...")
            run_scheduler()
        else:
            print("用法:")
            print("  python3 yoga_scheduler.py              # 前台运行")
            print("  python3 yoga_scheduler.py --daemon      # 后台运行")
            print("  python3 yoga_scheduler.py list           # 时刻表")
            print("  python3 yoga_scheduler.py ledger [n]     # 查看任务账本")
            print("  python3 yoga_scheduler.py status         # 系统状态")
            print("  python3 yoga_scheduler.py run <e>.<m>    # 手动执行")
    else:
        run_scheduler()
