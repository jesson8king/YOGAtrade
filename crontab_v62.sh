#!/bin/bash
# ============================================================
# YOGA V6.2 — 完整Crontab配置
# ============================================================
# 与V6.1的核心区别:
#   1. 14:45 Hunter成为主策略入口（不再是辅助）
#   2. 09:35 Confirm改为低吸等入场（不再追高开）
#   3. 09:25 Scanner改为候选核验（不再是选股主力）
#
# 部署步骤:
#   crontab -e
#   然后替换为以下内容
# ============================================================

# ===== 前一日（选股阶段）=====

# 08:30 弹药准备（日线基础数据缓存）
30 8 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_0_preparer.py >> run.log 2>&1

# 14:45 Hunter尾盘扫描 ← V6.2 主策略入口
# 产出: hunter_candidates_YYYYMMDD.json（次日低吸候选+入场区间）
45 14 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_hunter.py >> run.log 2>&1

# 15:30 Backtest（T+2结算）
30 15 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_backtest.py >> run.log 2>&1

# ===== 当日（执行阶段）=====

# 09:25 Scanner（环境核验模式，不再追高开）
# V6.2参数: MAX_OPEN_PCT=2.0, MIN_OPEN_PCT=-2.0, W_ZT_RELAY=8
25 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_v28_scanner.py >> run.log 2>&1

# 09:26 Brain（辅助分析，不做主决策）
26 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 yoga_brain_v3.py >> run.log 2>&1

# 09:15 Strategy Alert（仅人工参考，默认需 STRATEGY_ALERT_ENABLED=1 才会发送）
15 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 yoga_strategy_alert.py >> run.log 2>&1

# 09:35 Confirm V6.2 ← 低吸等入场（持续监控到10:30）
35 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_confirm_v62.py >> run.log 2>&1

# 11:25 午盘体检
25 11 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_monitor.py >> run.log 2>&1

# 14:50 尾盘决策（是否持仓过夜）
50 14 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_monitor.py >> run.log 2>&1

# ===== 周末（策略反馈）=====

# 周六16:00 反馈闭环大盘算
0 16 * * 6  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 yoga_analyzer.py >> analyzer.log 2>&1
