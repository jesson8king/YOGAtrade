# YOGA KPL Tushare 数据港设计 v1

生成时间：2026-05-11  
定位：这是独立于 “YOGA x KPL AI 权限托管设计” 的底座设计，目标是先把 `YOGA` 的统一取数底盘定清楚。

## 1. 目标

以后任何 `YOGA` 模块取数时，不再直连散乱源，而是统一从“数据港”按能力取数。

这里的“能力”不是接口名，而是业务能力，例如：

- `market_emotion_now`
- `sector_strength_now`
- `auction_snapshot_now`
- `stock_microstructure_now(stock_id)`
- `limitup_ecology_now`
- `dragon_tiger_snapshot_now`
- `truth_snapshot_t1(trade_date)`

## 2. 当前真实前提

- `KPL HTTP` 主面已经基本稳住，不再适合建立在“KPL 大面积不可用”的旧假设上。
- 当前真正未解的核心问题主要是 `KPL Socket` 两条链路。
- `Tushare 1万积分` 适合：
  - `T-1` 真值
  - 历史
  - 回放
  - 训练
  - 盘后校验
- `Tushare` 不适合替代盘中实时主链。
- 现有 `jaeger_data_hub.py` 只解决了日度 `Tushare` 统一预取，不是全域数据港。

## 3. 数据港的核心原则

### 3.1 按能力建港，不按源头建港

上层模块以后不应该问：

- 调哪个 `KPL` 接口？
- 还是去拉 `Tushare`？
- 还是读 `track`？

而应该只问：

- 我要哪种能力？
- 这份能力现在是否够新？
- 它能支撑什么动作？

### 3.2 KPL HTTP 是盘中主港

第一版设计里：

- `KPL HTTP` 负责盘前 / 盘中实时主链
- `Tushare` 负责 `T-1 / 历史 / 回放 / 训练`
- `track` 负责快照 / 缓存 / 审计复用
- `Socket` 先只保留 `shadow` 位置

### 3.3 所有结果都必须带统一信封

每个能力返回值都必须带：

- `source`
- `capability`
- `produced_at`
- `valid_until`
- `freshness_class`
- `permission`
- `allowed_actions`
- `fallback_chain`
- `degraded`

## 4. 第一版分层

### 4.1 Source Layer

- `kpl_http`
- `kpl_socket_shadow`
- `tushare_t1`
- `track_cache`

### 4.2 Ingest Layer

每个源头先产出原始 envelope，不允许直接把裸字典或裸 `DataFrame` 往上送。

### 4.3 Normalize Layer

把不同源头统一整理成 7 组能力：

- `market_emotion`
- `sector_strength`
- `auction_snapshot`
- `stock_microstructure`
- `limitup_ecology`
- `dragon_tiger_and_seat`
- `truth_t1_and_history`

### 4.4 Governance Layer

在能力结果上叠加：

- 权限等级
- 新鲜度
- 动作边界
- 降级链
- 过窗规则

### 4.5 Serve Layer

只对外暴露标准能力，不暴露源头接口名。

## 5. 第一版能力表

| Capability | 主源 | 备用链 |
| --- | --- | --- |
| `get_market_emotion_now()` | `kpl_http:get_emotion_metrics + get_market_sentiment + get_break_rate` | `track_cache` |
| `get_sector_strength_now()` | `kpl_http:get_sector_list + get_sector_anomaly + get_sector_top_info` | `track_cache` |
| `get_auction_snapshot_now()` | `kpl_http:get_auction_bid + get_morning_bidding_list + get_sector_auction` | `track_cache` |
| `get_stock_microstructure_now(stock_id)` | `kpl_http:get_red_ball + get_stock_trend_rt + get_stock_pankou + get_stock_main_flow + get_stock_main_monitor` | `track_cache` |
| `get_limitup_ecology_now()` | `kpl_http:get_limit_up_pool + get_limitup_performance + get_zhaban_realtime + get_radar` | `track_cache` |
| `get_dragon_tiger_snapshot_now()` | `kpl_http:get_dragon_tiger_realtime + seat family` | `track_cache` |
| `get_truth_snapshot_t1(trade_date)` | `tushare_t1 + jaeger_data_hub` | local cache |

## 6. 推荐文件结构

- `yoga_data_port_types.py`
  - 定义能力、信封、新鲜度、权限、动作边界
- `yoga_data_port_registry.py`
  - 定义每个能力的主源、降级链、交易窗口、输出 schema
- `yoga_data_port_adapters_kpl.py`
  - 封装 `KPL HTTP / KPL Engine`
- `yoga_data_port_adapters_tushare.py`
  - 封装 `Tushare`
- `yoga_data_port_adapters_track.py`
  - 封装 `track` 快照和缓存
- `yoga_data_port.py`
  - 统一对外入口

## 7. 迁移顺序

### Phase 1

先建类型、信封、注册表、三类适配器。

### Phase 2

建立统一 `yoga_data_port.py` 入口。

### Phase 3

优先迁移这几条高杠杆主链：

- `jaeger_emotion_phase.py`
- `stock_pipeline.py`
- `jaeger_live_sentry.py`
- `yoga_brain_v3.py`
- `yoga_engine_intel.py`

### Phase 4

把数据港接进后续的 AI 权限托管、回放和审计体系。

## 8. 风险

- 如果第一版能力塞得太多，数据港会退化成新的“大杂烩”。
- 如果 `track` 快照没有强制新鲜度，旧数据会被误当实时。
- 如果 `Tushare` 被放宽到盘中主链，会制造“假实时”。
- 如果 `Socket` 过早进主链，会重新把设计拉偏。
- 如果上层模块继续偷偷直连源头，数据港会变成摆设。

## 9. 这份设计的用途

这份文档不是最终定稿，而是：

1. 作为后续实现“统一数据港”的第一版骨架。
2. 作为 Claude / 其他模型做反方审计的输入。
3. 作为后续 “YOGA x KPL AI 权限托管设计” 的底座前提。
