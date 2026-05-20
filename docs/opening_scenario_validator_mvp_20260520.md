# Opening A/B/C Scenario Validator MVP

日期：2026-05-20  
适用目录：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base`

## 1. 结论

Claude 的设计方向可以采用，但落地边界需要收敛为只读 MVP：把 nightly `brief_YYYYMMDD.json` 作为次日开盘剧本源，只验证持仓股当前更贴近 `A / B / C` 哪一种状态，不接三主线裁决、不接交易主链、不输出自动动作。

## 2. MVP

当前 MVP 入口：

```bash
python3 yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write
```

调度内固定名称：`Gemini 剧本校验器`

阶段：

- `t0925`：只建立基线，不做方向分类
- `t0935`：开盘 5 分钟观察，只有 `C / CONFLICT` 才推方糖
- `t0945`：开盘 15 分钟收敛判断，统一推送方糖总结

输出：

- `track/opening_scenario/opening_scenario_YYYYMMDD_PHASE.json`
- `track/opening_scenario/opening_scenario_latest.json`
- `track/opening_scenario/YYYYMMDD/snapshot_PHASE.json`
- `output/opening_scenario/opening_scenario_YYYYMMDD_PHASE.md`

## 3. 输入边界

主输入：

- `intel/brief_YYYYMMDD.json`
- `tactics.position_tactics`
- `market_regime` 和 `sector_intel` 先保留为后续增强字段，MVP 不让它们参与打分

实时输入：

- 优先读取 `track/tushare_minute_price_volume_port_YYYYMMDD.json`
- 本地没有对应持仓分钟数据时，手动加 `--fetch-live` 从 Tushare `rt_min_daily` 拉取

## 4. A/B/C 定义

- `A`：剧本兑现。价格证据贴近 `attack_trigger` 或突破 `resistance`，并站在开盘 VWAP 上方。
- `B`：剧本未确认。A 和 C 都没有达到确认阈值，默认继续观察。
- `C`：剧本破裂。价格证据贴近 `abort_trigger`、跌穿 `stop_loss` 或跌破 `support`，并弱于开盘 VWAP。
- `CONFLICT`：A 和 C 同时过线，说明开盘剧本冲突，不强行选边。
- `INSUFFICIENT_BRIEF`：剧本字段不足，不能三选一。
- `DATA_FETCH_FAIL`：分钟数据不足，不能判定。

## 5. 安全边界

本层只写观察产物：

- `evidence_only=true`
- `manual_decision_only=true`
- `production_behavior_changed=false`
- `promotion_use_allowed=false`

本层不写策略池、裁决池、AI Gate、`stock_pipeline`、三主线产物或任何主交易链文件。

## 6. 和 Claude 方案的差异

落地版做了三处收敛：

- 剧本日和验证日分离。当前真实约定是 `brief_YYYYMMDD` 的日期等于生成日，服务次日开盘；比如 `brief_20260520.json` 是 `20260521` 开盘的剧本源。
- 分钟数据入口按当前仓库现实走 Tushare port 或 `rt_min_daily`，不把 `DataHub` 当成分钟线主来源。
- 第一版不接方糖推送、不进调度，先保证手动运行产物可信。

## 7. Claude 窄审后修正

Claude 窄审结论为 `PASS_WITH_FIXES`。当前 MVP 已按审查意见补上以下边界：

- 禁止使用晚于验证日的 `brief`
- 显式记录 `brief_date_equals_generation_day_and_targets_next_open_day`
- 早于 phase cutoff 运行会失败，不提前给 A/B/C
- `t0945` 若要出 A/C，必须读取 `t0935` 快照做同向确认
- A/C 需要量能门槛，否则分数被钳在阈值以下
- 时间解析失败会统计 `dropped_bar_count`
- 中文触发文本只在带价格上下文时抽取价位，避免把 `30分钟` 误当价格
- Markdown 输出隔离到 `output/opening_scenario/`

## 8. 调度与推送

已接入 `yoga_scheduler.py`：

- `09:26`：`Gemini剧本校验基线`，执行 `t0925`，只写留痕
- `09:36`：`Gemini剧本校验快照`，执行 `t0935`，只在高风险 `C / CONFLICT` 时方糖推送
- `09:46`：`Gemini剧本校验汇总`，执行 `t0945`，方糖推送汇总

这三个任务仍保持只读边界，只写 `track/opening_scenario/` 与 `output/opening_scenario/`。
