#!/bin/bash
# ============================================================
# YOGA V7.0 — 完整Crontab配置
# ============================================================

# ===== 前一日（选股阶段）=====

# 08:30 弹药准备（日线基础数据缓存）
30 8 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_0_preparer.py >> run.log 2>&1

# ===== 当日（执行阶段）=====

# 09:25 Scanner (V7 竞价扫描)
25 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_v28_scanner.py >> run.log 2>&1

# 09:15 Strategy Alert（仅人工参考，默认需 STRATEGY_ALERT_ENABLED=1 才会发送）
15 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 yoga_strategy_alert.py >> run.log 2>&1

# 09:30 Confirm V7 (实时监控入场)
30 9 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_confirm.py >> run.log 2>&1

# 11:25 午盘体检
25 11 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_monitor.py >> run.log 2>&1

# 14:50 尾盘决策（是否持仓过夜）
50 14 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_monitor.py >> run.log 2>&1

# 15:30 Backtest（T+2结算）
30 15 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_backtest.py >> run.log 2>&1

# 16:00 V7 Pipeline 收盘流水线 (Confluence -> VP验证 -> Orchestrator -> 生成计划)
0 16 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_v7_pipeline.py --phase close >> run.log 2>&1

# 21:00 V7 Pipeline 调谐流水线 (Tuner 自适应调参)
0 21 * * 1-5  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 jaeger_v7_pipeline.py --phase tune >> run.log 2>&1

# ===== 周末（策略反馈）=====

# 周六16:00 反馈闭环大盘算
0 16 * * 6  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /usr/bin/python3 yoga_analyzer.py >> analyzer.log 2>&1
