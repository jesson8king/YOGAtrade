# Data Harbor Daily Review Baseline

日期：2026-05-20  
适用目录：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base`

## 1. 目的

把本轮修复后的数据港每日复盘固定为后续默认基线，避免之后的脚本修改把已经修回来的完整度、字段口径、降级边界和证据面板再次退化。

## 2. 基线锚点

当前后续开发、修复、验收统一以以下 3 个锚点为准：

- 代码基线：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_data_harbor_daily_review.py`
- 报告样式与证据密度基线：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/output/data_harbor_daily_review_20260520.md`
- 摘要结构基线：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/data_harbor_daily_review_20260520.json`

## 3. 不可回退项

后续如果继续调整数据港复盘，默认不允许退回到以下问题状态：

- 把收评文案中的 `平盘报收`、`上涨股票数量超过...`、`近...只股票涨停` 重新解析成 `未知`
- `first` 阶段明明已有本地 `track/kaipanla/*.json` 证据，却因为只在 `refresh` 读取而被误判缺失
- `first` 阶段把 `kpl_http_data_port` 按 `same_day_closed` 去卡 ready，导致首版被不必要降级
- 主体报告已具备确定性主干，但 `deterministic_baseline_ready`、`degradation_level` 或来源可靠性面板被回退成更弱口径

## 4. 当前基线要求

后续版本至少要保持以下性质：

- 能稳定产出 `first` 与 `refresh` 两阶段复盘
- `source_reliability`、`warnings`、`degradation_level`、`deterministic_baseline_ready` 的语义保持一致
- 主干字段缺失时必须明确降级，不能把缺失伪装成正常
- 证据面板要继续把 `KPL`、`HTTP`、`RiseFallAnalysis`、`MarketCapacity`、板块盘口、竞价样本等可用性边界说清楚
- 盘后复盘继续保持只读观察边界，不接 `BUY`、`AUTO_PASS`、`AI Gate`、`stock_pipeline`

## 5. 当前认可状态

本基线对应的 `20260520` 刷新版复盘已确认达到当前标准，后续若要替换基线，必须以新的明确日期产物替换本文件中的 3 个锚点，而不是口头默认漂移。
