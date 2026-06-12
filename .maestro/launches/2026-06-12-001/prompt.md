## Task

回测校准盘中指导 F4 突破参与阈值: 用 Tushare 历史 5min 数据统计 breakout bar 量比/主动买占比/距涨停空间三个维度的分布, 评估当前初始值(1.5x/0.50/2%)的分位位置并给出建议值. 只产出报告(md+json)到 factor_backtest/reports/, 不修改 yoga_intraday_guidance_engine.py. 工作目录 /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base

## Context

- This handoff was created from the current repository state without a single active mission feature to anchor it.
- Use the task description plus the current branch and changed files to recover the exact working context.

## Relevant Files

- `maestro/tasks/tasks.jsonl` — Changed locally in the current branch; inspect it before editing related code.
- `regime_today.json` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/batches/` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/candidates/` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/continuations/active/tsk-28ffec.json` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/continuations/completed/` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/local-history/tsk-28ffec.jsonl` — Changed locally in the current branch; inspect it before editing related code.
- `.maestro/tasks/local-history/tsk-5e4f4a.jsonl` — Changed locally in the current branch; inspect it before editing related code.
- `factor_backtest/reports/intraday_watch/intraday_watch_20260612_20260612_093915.jsonl` — Changed locally in the current branch; inspect it before editing related code.
- `factor_backtest/reports/intraday_watch/intraday_watch_20260612_20260612_093915.md` — Changed locally in the current branch; inspect it before editing related code.
- `factor_backtest/reports/intraday_watch/intraday_watch_20260612_20260612_101005.jsonl` — Changed locally in the current branch; inspect it before editing related code.
- `factor_backtest/reports/intraday_watch/intraday_watch_20260612_20260612_101005.md` — Changed locally in the current branch; inspect it before editing related code.

## Current State

- engine 已落地: yoga_intraday_guidance_engine.py 行41-43 定义 F4 初始阈值 F4_MIN_VOLUME_RATIO=1.5(量比,vs 5日同时段均量), F4_MIN_ACTIVE_BUY_RATIO=0.50(KPL主动买占比), F4_MIN_LIMIT_HEADROOM_PCT=2.0(距涨停空间%). 39项冒烟测试通过. 本地仅有1只票的5min历史(factor_backtest/data/minute_5min/000006.SZ.parquet, 2025-12-16~2026-05-15)
- Next action: 用历史5min数据回测三个F4阈值的分布: 对样本池(近60交易日内出现过5min收盘突破日内前高的票) 统计 breakout bar 的量比分布/当日资金占比分布/突破时距涨停空间分布, 给出各阈值的分位数位置和建议值. 数据获取: jaeger_core.get_tushare_pro().stk_mins(ts_code,freq='5min',start_date,end_date), 注意频控(参考 factor_backtest/intraday_watch.py:561 的用法). 产出: factor_backtest/reports/ 下校准报告(md+json), 不要直接改 engine 阈值
- Git branch: codex/yoga-20260508
- Working tree: dirty (+7 -1)
- Recent commits: 4fedfb8 auto-backup: 2026-06-11 23:59:00 | 7558720 feat: add cumulative pool lift metric and trade-day snapshot staleness warning | 643a2fe feat: land TATA high-conviction v2 and daily brief
- Changed files: maestro/tasks/tasks.jsonl, regime_today.json, .maestro/tasks/batches/, .maestro/tasks/candidates/, .maestro/tasks/continuations/active/tsk-28ffec.json, .maestro/tasks/continuations/completed/, .maestro/tasks/local-history/tsk-28ffec.jsonl, .maestro/tasks/local-history/tsk-5e4f4a.jsonl

## What Was Tried

- Snapshot: Claimed by claude-intraday-redesign-20260612
- Snapshot: Started work
- Next action: Next action updated
- Decision: Decision added: 量比口径=breakout bar volume / 前5个交易日同时段bar均量(engine.same_slot_volume_baseline 同口径)
- No structured mission or agent report was available for this handoff.
- Start by inspecting the changed files and recent commits before editing.

## Decisions

- 量比口径=breakout bar volume / 前5个交易日同时段bar均量(engine.same_slot_volume_baseline 同口径)
- No prior Maestro-specific decisions were attached to this handoff.
- Preserve the current workspace intent rather than broadening scope.

## Acceptance Criteria

- [ ] Complete the task described in the Task section.
- [ ] Verify the touched surface area before stopping.

## Constraints

- The source workspace already has uncommitted changes. Preserve unrelated edits and do not revert work you did not make.
- Do not broaden scope beyond the task described above.
- Match the existing repo conventions and keep edits scoped to the task.