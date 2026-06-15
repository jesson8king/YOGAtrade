# a-stock-data 到 YOGA 数据港映射 20260615

## 结论

`simonlin1212/a-stock-data` 适合做 YOGA 的补强层，不适合替代当前 `KPL HTTP` 主链。

原因：

- 它能补足 `概念归属 / 个股分钟资金流 / 龙虎榜 / 两融 / 大宗 / 股东户数 / 新闻 / 全球资讯 / 公告`。
- 它不覆盖 YOGA 当前最依赖的 `KPL` 实时结构能力：`盘中情绪 / 涨停生态 / 竞价链 / 锁王 / 红球 / 扩散`。
- 它大量依赖东财接口，仓库作者自己也明确要求串行限流，适合作为补强和盘后证据层，不适合作为高频盘中主口。

因此推荐定位：

- `KPL HTTP`：盘中主链
- `a-stock-data`：外部补强层
- `Tushare`：`T-1 / 历史 / 回放 / 训练`

## 推荐接入清单

### P1 立即可接

#### 1. `eastmoney_concept_blocks`

- 来源能力：个股所属板块/概念/地域 + BK 码 + 当日涨跌幅 + 龙头股
- 推荐接入层：
  - `external_context_now`
  - `postclose_attribution_context`
- 推荐用途：
  - 补 `sector_concepts`
  - 补晚间复盘主线归因
  - 补锚票/扩散票题材解释
- 当前边界：
  - `evidence_only=true`
  - 不允许直接改写盘中主线判断
  - 不允许单独触发推送

#### 2. `eastmoney_fund_flow_minute`

- 来源能力：主力/超大单/大单/中单/小单分钟级净流入
- 推荐接入层：
  - `stock_microstructure_now`
  - `postclose_attribution_context`
- 推荐用途：
  - 补个股盘中资金承接确认
  - 补 `intraday_watch` 的分钟线异动后确认
  - 补晚间复盘里锚票资金解释
- 当前边界：
  - `supporting/evidence-only`
  - 必须与已有分钟线异动或 KPL 个股微观证据共振
  - 不得单独触发 LOCK / WATCH / 方糖推送

#### 3. `龙虎榜席位`

- 来源能力：个股上榜记录 + 买卖席位 TOP5 + 机构动向
- 推荐接入层：
  - `postclose_attribution_context`
- 推荐用途：
  - 盘后归因
  - 次日观察候选解释
  - 强势票席位画像
- 当前边界：
  - `postclose_only`
  - 不进入盘中决策

#### 4. `全市场龙虎榜`

- 来源能力：每日全市场上榜股票 + 净买额排名 + 上榜原因
- 推荐接入层：
  - `postclose_attribution_context`
  - `external_context_now` 的盘后部分
- 推荐用途：
  - 盘后强势股筛查
  - 夜间复盘补充
  - 次日 watchlist 解释层
- 当前边界：
  - `postclose_only`
  - 不作为盘中主触发

#### 5. `eastmoney_global_news`

- 来源能力：7x24 全球财经资讯
- 推荐接入层：
  - `external_context_now`
- 推荐用途：
  - 晚间复盘事件线
  - 叙事补充
  - 外部风险语境
- 当前边界：
  - 必须 `freshness_check`
  - 只做语境，不做核心信号

#### 6. `eastmoney_stock_news`

- 来源能力：个股新闻流
- 推荐接入层：
  - `external_context_now`
  - `postclose_attribution_context`
- 推荐用途：
  - 个股解释层
  - 锚票/高标新闻语境
  - 次日观察对象事件补充
- 当前边界：
  - `freshness_check`
  - 只做解释和交叉验证

### P2 盘后补强

#### 7. `margin_trading`

- 来源能力：融资余额/买入/偿还 + 融券余额/卖出/偿还
- 推荐接入层：
  - `postclose_attribution_context`
- 推荐用途：
  - 资金结构变化
  - 盘后验证
  - 中期筹码背景
- 当前边界：
  - `T-1 / postclose`

#### 8. `block_trade`

- 来源能力：大宗交易价格/成交量/买卖营业部/溢价率
- 推荐接入层：
  - `postclose_attribution_context`
- 推荐用途：
  - 盘后归因
  - 大额成交背景
  - 异常样本解释
- 当前边界：
  - `postclose_only`

#### 9. `holder_num_change`

- 来源能力：季度股东户数 + 环比变化 + 户均持股
- 推荐接入层：
  - `postclose_attribution_context`
- 推荐用途：
  - 筹码集中度
  - 中期主线背景
  - AI 解释层样本标签
- 当前边界：
  - `T-1 / 低频`

#### 10. `dividend_history`

- 来源能力：每股派息/送股/转增 + 进度状态
- 推荐接入层：
  - `external_context_now`
  - `history_corpus`
- 推荐用途：
  - 长周期基本面背景
  - 训练/回放补充
- 当前边界：
  - 不参与盘中主链

#### 11. `stock_fund_flow_120d`

- 来源能力：主力/大单/中单/小单 120 日净流入
- 推荐接入层：
  - `postclose_attribution_context`
  - `history_corpus`
- 推荐用途：
  - 长周期资金风格
  - 盘后归因
  - AI 背景解释
- 当前边界：
  - `history / postclose`

### P3 可选补充

#### 12. `cninfo 公告`

- 推荐接入层：
  - `external_context_now`
  - `history_corpus`
- 推荐用途：
  - 公告语境
  - 盘后解释
- 当前边界：
  - 不做高频盘中主口

#### 13. `腾讯 quote` / `百度 K 线`

- 推荐接入层：
  - `external_context_now`
  - `history_corpus`
- 推荐用途：
  - 行情兜底
  - 均线辅助
- 当前边界：
  - 当前优先级不高
  - 不重复建设已有能力

## 与现有数据港能力映射

| a-stock-data 端点 | 建议能力位 | 权限层 | 当前建议 |
| --- | --- | --- | --- |
| `eastmoney_concept_blocks` | `external_context_now` / `postclose_attribution_context` | evidence_only | 立即接 |
| `eastmoney_fund_flow_minute` | `stock_microstructure_now` | supporting/evidence_only | 立即接 |
| `龙虎榜席位` | `postclose_attribution_context` | postclose_only | 立即接 |
| `全市场龙虎榜` | `postclose_attribution_context` | postclose_only | 立即接 |
| `eastmoney_global_news` | `external_context_now` | external_context | 立即接 |
| `eastmoney_stock_news` | `external_context_now` | external_context | 立即接 |
| `margin_trading` | `postclose_attribution_context` | T-1/postclose | 第二批 |
| `block_trade` | `postclose_attribution_context` | T-1/postclose | 第二批 |
| `holder_num_change` | `postclose_attribution_context` | T-1/postclose | 第二批 |
| `stock_fund_flow_120d` | `postclose_attribution_context` / `history_corpus` | history | 第二批 |
| `dividend_history` | `history_corpus` | history | 可选 |
| `cninfo 公告` | `external_context_now` / `history_corpus` | external/history | 可选 |

## 不建议做的事

### 不建议替代 KPL 的能力

- 不用它替代 `KPL` 的盘中情绪
- 不用它替代 `KPL` 的涨停生态
- 不用它替代 `KPL` 的竞价链
- 不用它替代 `KPL` 的锁王/红球/扩散判断

### 不建议直接高频盘中批量刷东财

原因：

- 仓库作者明确写了东财有风控
- 需要串行限流 + 抖动
- 住宅 IP 存在间歇封控

因此适用策略：

- 重点票补强
- 盘后归因
- 晚间复盘
- 外部语境补充

不适用策略：

- 全市场高频盘中扫描
- 替代 KPL 主链

## 接入顺序建议

### 第一批

1. `eastmoney_concept_blocks`
2. `eastmoney_fund_flow_minute`
3. `龙虎榜席位`
4. `全市场龙虎榜`
5. `eastmoney_global_news`
6. `eastmoney_stock_news`

### 第二批

1. `margin_trading`
2. `block_trade`
3. `holder_num_change`
4. `stock_fund_flow_120d`

### 第三批

1. `cninfo 公告`
2. `dividend_history`
3. `腾讯 quote / 百度 K 线`

## 实施建议

最小落地方式：

1. 新增 `a_stock_data` 侧车适配器，不改 KPL 主适配器。
2. 所有新端点默认：
   - `evidence_only=true`
   - `production_action_allowed=false`
   - `ai_prompt_allowed=false`，先不开给主提示词
3. 先进入 observer / daily_review / postclose_attribution，不进入盘中主触发。
4. 连续观察后，再决定是否允许：
   - `ai_prompt_allowed=true`
   - `serve_api` 升级

## 一句话判断

这个项目适合作为 `YOGA` 的外部补强仓，不适合作为 `KPL` 替代品。最值得先接的是 `概念归属 + 分钟资金流 + 龙虎榜 + 新闻/全球资讯` 四条线。
