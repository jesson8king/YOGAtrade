# KPL `get_auction_history` 审计说明 20260615

生成时间：2026-06-15

## 1. 结论

`get_auction_history` 本身可用，不是废接口，也不是 wrapper 结构性错误。

它的真实命中条件是：

- 域名：`apphis.longhuvip.com`
- 参数：
  - `a=GetStockBid`
  - `c=StockL2History`
  - `StockID=<六位股票代码>`
  - `Day=<交易日>`
- `apiv`：
  - `w37` 可用
  - `w39` 可用
- `Day` 格式：
  - `YYYYMMDD` 可用
  - `YYYY-MM-DD` 可用

真正限制结果的，不是 `apiv` 和日期格式，而是：

- `StockID` 是否属于该交易日确实存在竞价逐笔历史的股票
- `Day` 是否已经完成收盘落库

## 2. 关键边界

### 可用边界

- 已完成交易日，可以拿到真实 `bid` 逐笔数组。
- 同一只股票跨多个历史交易日，可能都能返回真数据。

### 不可用边界

- 盘中查询“当天”时，当前环境下会返回空或 `errcode=1020`。
- 默认样本 `600519 + 当天日期` 不是稳定探测组合，会导致误判。

## 3. 实测证据

### 3.1 本轮自动探针实际保存的命中

来自 `track/kpl_enhancement_shadow_20260615.json` 中 `get_auction_history` 节：

- `600519 @ 20260612`
  - `row_container=bid`
  - `row_count=106`
  - `freshness_class=history_ok`

说明：本轮探针在命中 600519 后即停止扫描，因此 JSON 中只会落一条样本，这是设计意图。

### 3.2 接口可用性人工/历史验证样本

下列样本不在本轮自动探针的扫描窗口内（自动回退窗口为 `report_date` 起向前 5 个自然日），属于接口可用性的人工历史验证证据，仅用于证明 `GetStockBid` 接口本身长期可命中：

- `300061 @ 20240708`
  - `apiv=w37` -> `bid=57`
  - `apiv=w39` -> `bid=57`
- `600560 @ 20250313`
  - `apiv=w37` -> `bid=192`
  - `apiv=w39` -> `bid=192`

下列样本与本轮 `Day=20260612` 在同一交易日，但不在本轮自动候选股票池中（探针已先命中 600519 终止），属于额外人工核验：

- `603335 @ 20260612` -> `bid=200`
- `601975 @ 20260612` -> `bid=176`

### 3.3 本轮真实失败边界

- 在 `2026-06-15 11:13 CST` 盘中查询 `Day=20260615`
- 测试样本：
  - `603335`
  - `601975`
  - `601872`
  - `002915`
  - `603738`
  - `603083`
  - `600610`
  - `000785`
- 结果：
  - 全部返回空
  - 日志出现 `errcode=1020`

## 4. 本轮为什么之前会误判

之前的 `unclassified_quarantine -> get_auction_history` 被判空，不是因为接口坏了，而是两层原因叠加：

1. 探针默认用了 `600519 + report_date(当天)`，这本身就是高概率空组合。
2. 影子适配器的 `extract_rows()` 没有识别 `GetStockBid` 返回里的 `bid` 字段，导致即使命中真数据，也会被当成“无行数据”。

## 5. 当前已落地的修复

已修改文件：

- [/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_data_port_adapters_kpl_enhancement.py](/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_data_port_adapters_kpl_enhancement.py)

已落实的策略：

- `extract_rows()` 新增识别：
  - `bid`
  - `Bid`
- `get_auction_history` 探针不再直接固定使用 `600519 + 当天`
- 新逻辑：
  - 候选日期：
    - 先试 `report_date`（目标日）
    - 若目标日为空，则向前回退最近 5 个自然日
  - 候选股票，按顺序：
    1. 入口传入的 `stock_id`（默认仍是 `600519` 这一档 fallback）
    2. `morning_bidding_list` 当日竞价活跃票
    3. 已知可命中样本股 `AUCTION_HISTORY_SAMPLE_STOCK_IDS = ("300061", "600560", "600610", "603083", "000785")`
  - 只要命中任意一个 `bid` 非空组合，立即终止扫描并把该组合记为本轮有效探针样本

## 6. 当前运行结果

最新落盘结果：

- [/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/kpl_enhancement_shadow_20260615.json](/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/kpl_enhancement_shadow_20260615.json)

其中 `get_auction_history` 当前命中为：

- `queried_stock_id = 600519`
- `queried_day = 20260612`
- `row_container = bid`
- `row_count = 106`
- `freshness_class = history_ok`

## 7. 数据港影响

这次修复后，`get_auction_history` 已经不再是“伪降级项”。

对应结果：

- `unclassified_quarantine` 已进入 `ready_shadow`
- 数据港 `serve-shadow` 当前状态变为：
  - `ready=16`
  - `degraded=0`
  - `catalog_only=0`
  - `missing_runtime=0`

对应文件：

- [/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/data_port_serve_shadow_20260615.json](/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/data_port_serve_shadow_20260615.json)
- [/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/output/data_harbor_daily_review_20260615.md](/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/output/data_harbor_daily_review_20260615.md)

## 8. 后续建议

- 这条接口应继续保留在历史/盘后证据层，不应误当成盘中实时能力。
- 如果后续要把它从 `unclassified_quarantine` 升成明确业务能力，建议单独定义：
  - 使用场景
  - T+1 解释用途
  - 不得进入盘中即时决策的边界
- 如果要继续扩大稳定性，可把“最近成功样本股票池”单独缓存到 `track/`，避免每次重新试探。
