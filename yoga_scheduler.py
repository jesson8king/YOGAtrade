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
    ("23:48", "系统清理",        "intel",  "cleanup"),  # V20: 全部任务后清理(23:50前)
    # ─────────────────────────────────────────────────────────
    # ── 盘前 (08:20 - 09:26) ──
    # ─────────────────────────────────────────────────────────
    ("07:50", "隔夜新闻采集",     "intel",  "overnight-news"),   # V13.1 隔夜新闻
    ("07:55", "晨间预判(P2)",    "intel",  "overnight-predict"),  # V17.3-P2: 领先指标预判(美股收盘后)
    ("08:10", "晨间发酵推演(P8)", "intel",  "morning-ferment"),  # V13.1 P8
    ("08:13", "逻辑线选股(P9)", "select", "logic-screen"),      # V13.1 P9
    ("08:16", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12 盘前
    ("08:20", "盘前情报编译",    "intel",  "morning"),   # 编译前晚 feed/state 情报简报
    ("08:35", "系统巡检",        "intel",  "doctor"),    # 检查数据源/relay健康状态
    ("08:55", "消息雷达",        "intel",  "news"),      # 抓取早间快讯
    ("09:20", "竞价快照预热",    "select", "auction-warmup"),  # V12.8: 封单基线快照（供09:25对比趋势）
    ("09:25", "竞价扫描",        "select", "scan"),      # 竞价数据 → 异动预警
    ("09:24", "叙事确认(竞价)",  "intel",  "narrative-confirm"),  # V14.1: 竞价叙事确认
    ("09:26", "次日确认",        "intel",  "nextday-confirm"),   # V14.1: 昨日龙头次日确认
    ("09:26", "KPL竞价裁决",       "intel",  "kpl-auction-judge"),    # V17.0: 与brain同slot但列表靠前确保先执行
    ("09:27", "AI决策(早)",      "select", "brain"),    # V17.3fix: 等KPL裁决完成后再跑brain

    # ─────────────────────────────────────────────────────────
    # ── 盘中监控 (09:30 - 15:00) ──
    # ─────────────────────────────────────────────────────────

    # ── V15.0: 开盘啦盘中数据采集 ──
    ("09:15", "KPL竞价预热",       "intel",  "kpl-auction-warmup"),   # V15.0
    ("09:23", "KPL竞价快照",       "intel",  "kpl-auction-snapshot"), # V15.0
    ("09:30", "KPL采集启动",       "intel",  "kpl-collector-start"),  # V15.0
    ("15:05", "KPL采集汇总",       "intel",  "kpl-collector-stop"),   # V15.0
    ("15:10", "盘后复盘(V27)",      "direct", "kpl_post_review.py"),    # V27: 采集11源→倒喂8消费者
    ("15:15", "KPL数据归档",       "intel",  "kpl-archive"),           # V18.1: KPL历史归档
    ("15:20", "共振雷达验证(V26)",  "direct", "kpl_intraday_tracker.py verify"),  # V26: 收盘验证命中率
    ("15:10", "每日状态快照",       "intel",  "state-snapshot"),        # V20.1: 快照yoga_state+positions

    ("09:30", "开盘监控",        "trade",  "morning"),
    # [V23.1精简] 龙头扫描: 14次→7次 (30min间隔足够)
    ("10:00", "龙头扫描",        "intel",  "leader-scan"),
    ("10:30", "龙头扫描",        "intel",  "leader-scan"),
    ("11:00", "龙头扫描",        "intel",  "leader-scan"),
    ("13:15", "龙头扫描",        "intel",  "leader-scan"),
    ("13:45", "龙头扫描",        "intel",  "leader-scan"),
    ("14:15", "龙头扫描",        "intel",  "leader-scan"),
    ("14:45", "龙头扫描",        "intel",  "leader-scan"),

    # [V23.2修复] 盘中体检: 原tick串行调用monitor+resonance+watchdog导致超时(18次/天)
    # 拆分为3个独立任务并行调度，各自超时互不影响
    ("10:00", "盘中监控",        "trade",  "health"),
    ("11:00", "盘中监控",        "trade",  "health"),
    ("13:30", "盘中监控",        "trade",  "health"),
    ("14:30", "盘中监控",        "trade",  "health"),
    ("10:02", "共振检测",        "trade",  "resonance"),
    ("11:02", "共振检测",        "trade",  "resonance"),
    ("13:32", "共振检测",        "trade",  "resonance"),
    ("14:32", "共振检测",        "trade",  "resonance"),
    ("10:04", "看门狗",          "trade",  "watchdog"),
    ("11:04", "看门狗",          "trade",  "watchdog"),
    ("13:34", "看门狗",          "trade",  "watchdog"),
    ("14:34", "看门狗",          "trade",  "watchdog"),
    ("10:35", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++
    ("11:25", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++
    # [V23.1删除] 午间消息雷达 — 已有intraday-radar覆盖
    ("13:42", "盘中快讯雷达",    "intel",  "intraday-radar"),  # V14.3++

    # ─────────────────────────────────────────────────────────
    # ── 盘后数据期 (17:00后 Tushare当日数据就绪) ──
    # ─────────────────────────────────────────────────────────
    ("16:00", "盘后新闻快采",    "intel",  "post-market-news"),  # V14.3++: 盘后全市场新闻
    # V18.1: rsync 同步 VPS 数据到 Mac
    ("07:48", "rsync盘前同步",     "intel",  "rsync-vps"),          # V18.1
    ("15:10", "rsync收盘同步",     "intel",  "rsync-vps"),          # V18.1
    ("17:00", "盘后数据刷新",    "intel",  "data"),
    ("17:18", "叙事选股挖掘",    "intel",  "narrative-mine"),  # V14.4: 预判→候选股(三层受益链)
    ("17:23", "信号验证写回",    "intel",  "pick-result"),  # V14.3++: 回填pick.json result      # Tushare 17:00后才有当日数据
    ("17:30", "S1 趋势骑手",     "select", "strategy-s1"), # jaeger_trend_rider.py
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
    ("10:05", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("10:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("13:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("14:05", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("14:35", "hunter-tick",     "trade",  "hunter-tick"),      # V16.0
    ("15:10", "hunter-review",   "intel",  "hunter-review"),    # V16.0
    ("14:55", "S6 猎人",         "select", "strategy-s6"), # jaeger_hunter.py
    ("19:00", "盘后情报编译",    "intel",  "evening"),   # 整合当日数据/板块/regime
    ("19:12", "新闻情绪评分(P6)", "intel",  "finbert"),    # P6.1: FinBERT预筛选
    ("19:18", "市场叙事推演",    "intel",  "narrative"), # V12.6: AI全局逻辑推演
    ("19:22", "逻辑线选股(P9)",  "select", "logic-screen"),      # V13.1 P9: 收盘后选股
    ("19:27", "资金合力检测(P12)", "intel",  "capital-convergence"),  # V13.1 P12
    ("19:35", "消息雷达(晚)",    "intel",  "news"),
    ("19:55", "信号追踪(P5.1)", "intel",  "signal-track"),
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
    ("20:20", "晚间战报(V17.2)",  "intel",  "evening-report"),  # V17.2: 晚间战报汇总推送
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
    ("23:05", "S7催化剂猎手",    "select", "s7-catalyst"), # V12.4: 热门板块补涨扫描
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
    ("10:30", "Copilot盯盘摘要",  "intel",  "copilot-summary"),    # V20.0
    ("14:00", "Copilot盯盘摘要",  "intel",  "copilot-summary"),    # V20.0
    ("17:15", "预测验证(V20)",   "intel",  "prediction-verify"),  # V20.0 Phase3
    # [V23.1删除] Copilot收盘复盘 — 与晚间战报重复
    ("23:00", "训练数据编译(V20)",  "intel",  "training-compile"),   # V20: 等投喂文件就位后编译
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
    "confluence": 120,         # V22 三河汇流（读多源候选，偶发I/O抖动）
    "distill-correct": 300,    # V23 蒸馏纠偏 5min
    "distill-cross": 300,      # V23 交叉验证 5min
    "distill-verify": 120,     # V23 真值验证 2min
    "auction-veto": 120,       # V23 竞价否决 2min
    "signal-enrich": 600,      # V23 信号富化 10min
    "schema-guard": 90,        # P0 数据契约校验 1.5min
    "kpl_intraday_tracker.py verify": 120,  # V26 共振雷达验证 2min

      # 隔夜新闻采集 2min  # P12 资金合力 3min     # P9 逻辑线选股 2min # 研报生成 3min
}
DEFAULT_TIMEOUT = 300   # 默认 5min

# V14.3++ P2: 任务依赖关系（前置任务必须在当天已完成才触发后续任务）
TASK_DEPS = {
    "narrative": "evening",       # 叙事推演 依赖 盘后情报编译
    "brain-eve": "pipeline",      # Brain决策 依赖 选股管线
    "opus-brain": "pipeline",      # V22.1: 晚场终审 依赖 管线
    "confluence": "pipeline",      # V22: 汇合引擎 依赖 管线(河流3)
    "distill-correct": "brain-eve",  # V23: 纠偏依赖晚场决策完成
}


def _run_task(engine_name: str, method: str) -> bool:
    """执行引擎任务（带超时保护）"""
    import subprocess

    engine_map = {
        "intel":  "yoga_engine_intel.py",
        "select": "yoga_engine_select.py",
        "trade":  "yoga_engine_trade.py",
    }
    # V24: direct 引擎 — 直接执行脚本
    if engine_name == "direct":
        script = method
        cmd = f"cd {BASE_PATH} && python3 {script}"
        timeout = TASK_TIMEOUT.get(method, DEFAULT_TIMEOUT)
        _log(f"▶ 直接执行: {cmd} (超时={timeout}s)")
        try:
            result = subprocess.run(cmd, shell=True, timeout=timeout, capture_output=False)
            return result.returncode == 0
        except subprocess.TimeoutExpired:
            _log(f"⏰ 直接脚本超时({timeout}s): {script}", "ERROR")
            return False
        except Exception as e:
            _log(f"❌ 直接脚本异常: {script}: {e}", "ERROR")
            return False

    script = engine_map.get(engine_name)
    if not script:
        _log(f"未知引擎: {engine_name}", "ERROR")
        return False

    cmd = f"cd {BASE_PATH} && {sys.executable} {script} {method}"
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
                # V20.3-FIX: 非交易日跳过逻辑（扩大范围）
                # 需要当日行情数据的任务method列表
                _NEEDS_MARKET_DATA = {
                    'strategy-s1', 'strategy-s2', 'strategy-s6',
                    'data', 'emotion', 'volatility', 'evening',
                    'finbert', 'pick-result', 'performance',
                    'paper-trading', 'signal-track', 'evolution',
                    'kline-render', 'evening-report', 'prediction-verify',
                    'training-compile', 'capital-convergence',
                    'logic-screen', 'narrative',
                    'pattern-scan', 'shadow-trade', 'confluence',  # V22: 三河汇流
                    'auction-veto', 'signal-enrich',               # V23: 量化进化
                }
                if not is_trading:
                    # 1) 盘中任务(09:15-15:15): 全部跳过, 含 KPL 竞价预热
                    if sched_time >= "09:15" and sched_time <= "15:15":
                        _log(f"⏭ 非交易日跳过(盘中): {task_name}")
                        executed_today.add(task_key)
                        continue
                    # 2) 盘后任务(15:16-20:30): 需行情数据的跳过
                    if sched_time >= "15:16" and sched_time <= "20:30" and method in _NEEDS_MARKET_DATA:
                        _log(f"⏭ 非交易日跳过(盘后无数据): {task_name}")
                        executed_today.add(task_key)
                        continue
                    # 3) 盘前选股(08:13-08:16): 需行情数据的跳过
                    if sched_time >= "08:13" and sched_time <= "08:16" and method in _NEEDS_MARKET_DATA:
                        _log(f"⏭ 非交易日跳过(盘前无数据): {task_name}")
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
