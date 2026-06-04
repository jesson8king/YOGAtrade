# Relay Intraday Data Fusion Design 20260604

## 结论

当前盘中模块的数据已经足够做“异动发现”，但不足以稳定支撑“高概率参与价/卖出价预测”。要达到用户要求的“高频监控、低频方糖决策级推送”，relay server 应作为第二层实时确认源接入，不替代 Tushare/KPL/Gemini/TATA，而是补实时性、多周期结构和资金盘口确认。

## 已实测 Relay 资源

实测时间：2026-06-04 晚间，本机 `127.0.0.1:5088` 在线。

### 1. `/health`

可用。返回字段包括：

- `status`
- `time`
- `tushare_ok`
- `tushare_fail_count`

用途：作为 relay 数据源健康检查，不参与交易判断。

### 2. `/api/snapshot/batch`

可用。实测 `002579/603920/300265` 均返回。

关键字段：

- `price`
- `pre_close`
- `open`
- `high`
- `low`
- `limit_up`
- `limit_down`
- `volume`
- `amount`
- `buy_vol`
- `sell_vol`
- `turnover_rate`
- `total_mv`
- `circ_mv`

用途：

- 快速确认当前价是否仍在关键位上方/下方。
- 提供涨停价/跌停价，避免模块自行猜板幅。
- 用 `buy_vol/sell_vol` 做外盘/内盘方向辅助。
- 用 `turnover_rate/amount` 过滤无量脉冲。

限制：

- snapshot 是瞬时点，不代表结构成立。
- 不应用 snapshot 单独触发方糖决策级推送。

### 3. `/api/kline/minute`

可用。支持：

- `klt=1`
- `klt=5`
- `klt=15`
- `klt=30`
- `klt=60`

实测 5min 返回每根 bar：

- `time`
- `open`
- `high`
- `low`
- `close`
- `volume`
- `amount`

用途：

- 5min 结构确认：突破是否站住、回踩是否缩量、拉升是否连续。
- 过滤 1min 噪音：1min 急拉不等于可参与。
- 生成 TATA 自选股的参与区、失效线、第一目标位。

建议优先使用：

- `klt=5, lmt=48`：覆盖全天约 4 小时交易。
- 必要时 `klt=1, lmt=30`：只做短窗复核，不替代 Tushare 主分钟线。

限制：

- `amount` 可能为 0，不能依赖其做成交额判断。
- relay 源有缓存，5min 接口 TTL 约 60 秒。
- 应记录 `source`, `ts`, `latency`, `bar_count`，避免误用陈旧数据。

### 4. `/api/kpl/snapshot`

可用。批量 POST 返回每只票 KPL 快照。

关键字段：

- `price`
- `net_money`
- `active_buy`
- `active_sell`
- `active_buy_ratio`
- `big_order_buy`
- `big_order_sell`
- `trend_points`
- `latest_amount`
- `latest_qty`
- `_source`
- `ts`

用途：

- 确认价格异动是否有资金配合。
- 对涨停/炸板/接近涨停事件做强弱判断。
- 对方糖推送置信度做加权或降权。

限制：

- KPL 可降级到 HTTP fallback，必须保留 `source_chain`。
- 不可用时不能阻塞主流程，只能降低置信度或标记 `kpl_missing`。

### 5. `/api/kpl/emotion`

可用。关键字段：

- `zt_count`
- `dt_count`
- `seal_rate`
- `break_rate`
- `_source`
- `ts`

用途：

- 市场情绪环境判断。
- 同样的个股突破，在高封板率环境中可信度更高，在高炸板率环境中需要降权。

## 当前模块数据现状

### `factor_backtest/intraday_watch.py`

当前主要使用：

- Tushare `rt_min_daily` 1min 分钟线。
- 本地历史/port minute 文件。
- KPL 红球摘要。
- 持仓/Gemini/TATA watch universe。
- 新增 decision push gate。

已能完成：

- 异动发现。
- 量能突变。
- 价格触及/跌破已有边界。
- Gemini 剧本票不调 LLM。
- 方糖推送前过决策级门禁。

不足：

- 对非持仓 THS 自选股，很多票没有天然 stop/target/entry_zone。
- 仅靠 1min window 不能生成可靠参与价。
- 1min 脉冲容易误判，需要 5min 结构确认。

### `yoga_intraday_urgent_sentinel.py`

当前主要使用：

- 本地 port minute bars。
- Tushare latest snapshot fallback。
- KPL 红球摘要。
- 持仓/Gemini/TATA watch universe。
- alert_state 去重升级。
- decision push gate。

已能完成：

- 紧急事件发现。
- 持仓/Gemini 风险位保护。
- Gemini 剧本涨停/开板事件。
- 方糖推送前过决策级门禁。

不足：

- latest snapshot fallback 仍来自 Tushare，实时性可能不如 relay snapshot。
- 没有 5min 结构层确认，容易只看“瞬时事件”。

## 目标架构

```text
watch universe
  ├─ 持仓票 manual_position_snapshot
  ├─ Gemini 剧本票 opening_scenario
  └─ THS 自选股 ths_self_selected

数据层
  ├─ Tushare 1min：主异动发现
  ├─ relay snapshot：当前有效性/涨跌停/盘口快照
  ├─ relay 5min：结构确认/参与区/失效线
  ├─ KPL snapshot/redball：资金确认
  └─ KPL emotion：市场情绪确认

判断层
  ├─ 1min 异动触发
  ├─ 5min 结构确认
  ├─ snapshot 当前价未失效
  ├─ KPL 资金/情绪加权
  └─ decision push gate

输出层
  ├─ 完整报告：保留所有监控证据
  └─ 方糖推送：只发决策级结果
```

## 拟使用数据与用途

### A. relay snapshot

接入位置：

- `intraday_watch`：每轮对候选票批量取一次。
- `urgent_sentinel`：作为 latest snapshot fallback 的优先源。

使用规则：

- 只作为“当前有效性确认”。
- 不单独生成参与建议。
- 可提供真实 `limit_up/limit_down`，优先于本地板幅推算。

用于门禁：

- 当前价是否仍在触发价上方。
- 是否已跌破失效价。
- 是否接近涨停/跌停。
- 外盘/内盘是否支持。

### B. relay 5min kline

接入位置：

- 新建轻量 helper，例如 `yoga_relay_market_context.py`。
- 两个盘中模块共享，不直接散落 HTTP 逻辑。

使用规则：

- 对触发异动的票再取 5min，不对全池每分钟全量拉取。
- 默认 `klt=5, lmt=48`。
- 如果 5min 不可用，不阻塞主流程，只降级为 `five_min_missing`。

用于判断：

- 突破确认：最新 5min close 站上触发位。
- 回踩确认：5min low 接近支撑但 close 收回。
- 假突破：5min high 突破但 close 跌回触发位。
- 卖出/降权：5min close 跌破 VWAP/支撑/前一根 low。

### C. KPL snapshot

接入位置：

- 替代或增强现有 `fetch_redball_summary()`。
- 对方糖候选做资金确认。

用于判断：

- `active_buy_ratio` 高，进攻加分。
- `net_money` 正且大单买入强，进攻加分。
- `active_sell`/`big_order_sell` 强，风险加分。
- `trend_points` 过少，降低可信度。

### D. KPL emotion

接入位置：

- 每轮只取一次，作为全局 context。

用于判断：

- `seal_rate` 高：涨停/接近涨停事件可信度上调。
- `break_rate` 高：冲板/追击事件降权。
- `dt_count` 高：风险事件优先级上调。

## 决策级推送计算建议

### 1. 基础触发

仍由现有模块发现：

- fast_rise
- fast_drop
- volume burst
- hit_limit_up
- limit_up_broken
- break_stop_loss
- break_support
- breakout_entry_zone_high

### 2. Relay 结构确认

只有基础触发后才取 relay 5min/snapshot。

正向候选需要至少满足两项：

- snapshot 当前价仍在触发价上方。
- 5min close 站上触发价。
- 5min 量能高于前 3 根均量。
- KPL active_buy_ratio ≥ 0.53。
- KPL net_money > 0。
- 市场 seal_rate 不低，break_rate 不高。

风险候选需要至少满足两项：

- snapshot 当前价仍在失效价下方。
- 5min close 跌破支撑/止损。
- KPL active_sell 或 big_order_sell 明显增强。
- 市场 break_rate 高或 dt_count 上升。

### 3. 价格边界生成

持仓/Gemini 票：

- 优先用剧本里的 `stop_loss/support/abort/target/entry_zone`。
- relay snapshot 只校验是否触发，不生成主边界。

THS 自选股：

- 参与触发价：5min 突破位、当日高点附近、涨停前关键价。
- 支撑价：最近 5min 回踩低点、VWAP、前一结构平台。
- 失效价：5min 突破前平台低点或放量突破 K 线低点。
- 第一目标：当日高点、涨停价前一档、5min measured move。

注意：

- 当前价不能当作参与价。
- 日内 high/low 不能单独当作独立边界。
- 单一 ref_price 不能重复算多个边界。

## 方糖推送规则

必须同时满足：

- 基础异动已触发。
- relay snapshot 当前状态未失效。
- 5min 结构确认通过，或持仓/Gemini 已有强边界事件。
- KPL 资金或市场情绪没有明显反证。
- `decision_push_gate` 通过。
- 未被 alert_state/cooldown 去重拦截。

推送内容：

```text
【TATA 决策候选】002579 中京电子

方向：偏进攻
概率：0.74
触发价：20.50
参与区：20.35-20.55 回踩不破
失效价：20.18
第一目标：21.00 / 涨停 21.40
确认：5min 收在突破位上方，snapshot 当前未失效，KPL 主动买入占优
边界：仅人工复核，不自动交易
```

不推送：

- 只有 1min 脉冲。
- 只有当前价上涨。
- 只有 window high/low。
- action=watch。
- 只有单一 ref_price。
- relay/KPL 数据不可用且没有其他强边界。

## 实施分期

### Phase 1：只读接入与报告，不改变推送

新增 helper：

- `yoga_relay_market_context.py`

能力：

- 读取 relay secret，但不打印。
- `fetch_relay_snapshot_batch(codes)`
- `fetch_relay_kline(codes, klt, lmt)`
- `fetch_kpl_snapshot_batch(codes)`
- `fetch_kpl_emotion()`
- 标准化输出 `RelayMarketContext`

验证：

- relay 健康检查。
- 3 只样例票返回 schema。
- relay 不可用时返回明确 missing context。

### Phase 2：接入候选增强，不改变 FangTang

在 `intraday_watch` 与 `urgent_sentinel` 中：

- 只对已触发异动的票补 relay context。
- 把 relay context 写入 jsonl/md report。
- assist evidence 增加 `relay_snapshot`, `relay_5min`, `kpl_snapshot`, `kpl_emotion`。

验证：

- `--no-push` 回放报告能看到 relay context。
- relay 不可用不影响原有报告生成。

### Phase 3：结构确认影响 decision gate

新增 `relay_structure_score`：

- `five_min_confirmed`
- `snapshot_still_valid`
- `kpl_money_confirmed`
- `market_emotion_supportive`
- `relay_context_fresh`

只有 score 达标才允许 THS 自选股进入方糖推送。

验证：

- 1min fast_rise 但 5min 未站稳：不推。
- 1min fast_rise + 5min 站稳 + KPL 买压：可推。
- 风险跌破 + snapshot 确认 + 5min 收破：可推。

### Phase 4：自动生成 THS 自选股价格边界

只对非持仓 THS 自选股启用。

生成：

- trigger
- support
- invalidation
- first_target
- limit_up_distance

仍然只读，不生成 BUY/SELL。

## 风险与防线

- relay 不能成为单点阻塞源。
- relay snapshot 只能确认当前状态，不能单独给参与价。
- 5min K 线 amount 可能为 0，不能依赖其做资金判断。
- KPL snapshot 可能 fallback，必须写 source。
- 方糖推送仍由 decision gate 最后把关。
- 所有推送必须保持人工复核、不自动交易边界。

## 建议最终采用

采用 relay 数据，但按“确认源”而不是“主数据源”接入：

```text
Tushare 1min 负责发现
Relay snapshot 负责实时有效性
Relay 5min 负责结构确认
KPL snapshot 负责资金确认
KPL emotion 负责市场环境
Decision gate 负责最后推送门槛
```

这样最符合用户目标：模块后台可以高频扫，但方糖只推经过多数据交叉确认、价格边界清楚、概率足够高的决策级信息。
