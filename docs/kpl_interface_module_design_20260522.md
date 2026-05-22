# KPL 接口能力表与模块接入设计 20260522

## 目标

建立 KPL 接口准入规则，先判断哪些接口能稳定使用，再从稳定接口里选择对 YOGA 模块有帮助的武器。核心原则是运行证据优先，不把供应商连通性测试等同于业务可用。

## 审计后准入规则

1. HTTP 200 只证明连通，不证明可用。
2. JSON 正常但返回空数组、水印、非 0 errcode、付费/Token 提示，均不得进入业务。
3. `business_ok=true` 是进入候选武器库的最低门槛。
4. `EMPTY_LIKELY_PERMISSION` 与 `EMPTY_NO_BUSINESS_DATA` 分开，前者进入权限恢复复测队列，不能被当成业务空信号。
5. `core_data_port` 可以作为只读核心数据源候选，但必须模块级验收后才可参与评分。
6. `supporting_signal` 只能做 confirm-only 旁证、加权、解释，不能单独触发推送或锁定动作。
7. `postclose_attribution` 只用于盘后归因、复盘、标签验证，不能用于盘中决策。
8. `external_context` 只做外部热度和风险语境交叉验证，必须 freshness check，不能成为核心信号。
9. 红球是目标池临时例外：状态为 `TARGET_POOL_PROVISIONAL`，只允许用于已验证 symbol_scope 内目标票，在同票分钟线异动已经触发后确认资金方向。
10. 历史接口默认 `T-1_BACKFILL_ONLY`，返回日期不等于决策日期时，不得参与 T 日盘中候选构造。
11. 所有接口默认只读，不允许直接交易，不允许绕过 AI Gate，不允许 `AUTO_PASS`。

## 推荐模块接入

### intraday_watch.py

当前保留：分钟线异动 + 红球目标池临时确认。

红球边界：
- symbol_scope 只包含今日验证过的 `002703.SZ`、`003007.SZ`、`301013.SZ`、`603186.SH`。
- 调用时 `requested_symbol` 必须等于分钟线异动票。
- 必须携带 `trigger_evidence_id`，即 intraday_watch.py 已触发的分钟线异动证据。
- 当日 watch 池 redball-ready 占比低于 50%，自动降级为 `SUPPORTING_ONLY`。
- 连续不少于 3 个交易日达标后，才可考虑升为 `TARGET_POOL_VERIFIED`。

禁止：
- 不接盘中雷达实时、量能接口、主力净额、5 档盘口、大单成交量、大单净额指标。
- 不允许红球全市场扫描。
- 不允许红球脱离分钟线异动单独推送。

### KPL 锁王

核心候选武器：
- 精选板块列表实时
- 行业涨幅排名
- 涨停表现实时
- 断板实时
- 连板统计实时

confirm-only 旁证：
- 竞价分时未匹配
- 竞价分笔实时

使用规则：
- supporting_signal 只能在已有主锁王信号或至少 2 个 core_data_port 共振时加权。
- supporting_signal 不得单独产生 LOCK_WATCH、LOCK_FORMING、LOCK_EXECUTION 或方糖推送。
- 所有锁王输出必须保留 core evidence 与 confirm evidence 的来源字段。

### KPL 观察验收线

核心候选武器：
- 历史竞价
- 历史涨停
- 涨停表现历史
- 炸板历史

confirm-only 旁证：
- 竞价分笔历史
- 龙虎榜历史0930

使用规则：
- 只用于次日验证、样本确认、T+1 归因。
- 历史接口必须标注 `record_trade_date`，若与 `decision_trade_date` 不一致，只能进入 `T-1_BACKFILL_ONLY` 通道。
- 不得把历史接口结果拼装成 T 日盘中候选。

### Gemini 三主线/剧本层

实时环境武器：
- 情绪值强度值实时
- 连板统计实时
- 涨停表现实时

盘后校准武器：
- 市场情绪值历史
- 连板统计历史

使用规则：
- 只参与解释和概率校准，不给买卖动作。
- 不允许外部语境或 postclose_attribution 直接改写 A/B/C 剧本结论。

### 盘后复盘与归因

可用武器：
- 历史涨停
- 炸板历史
- 盘中雷达历史
- 涨停表现历史
- 龙虎榜历史0930
- 量能接口
- 上涨下跌数

使用规则：
- 只解释当日成败、校验标签。
- 不参与盘中触发。

### 外部语境

可用武器：
- 同花顺热榜1h
- 同花顺热榜1d
- 东方财富涨幅榜
- 选股宝曾跌停
- 同花顺跌停池

使用规则：
- 必须设置 `requires_freshness_check=true` 和最大年龄。
- `选股宝曾跌停` 的 `errcode=20000` 是供应商正常语义，必须在 `errcode_semantics` 中显式标注。
- 外部语境不得作为核心信号或推送触发。

## 必须落地的运行时白名单

能力表是输入，不是硬约束。必须新增运行时白名单/网关，让所有 KPL HTTP 调用经过统一准入判断。未注册、状态禁止、模块未授权、决策窗口不匹配、symbol_scope 越界、历史日期不匹配、payload 签名不通过时，必须抛出显式异常，不能返回空数组或 None。
