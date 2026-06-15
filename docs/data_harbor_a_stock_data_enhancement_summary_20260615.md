# 数据港 x a-stock-data 增强总结 20260615

生成时间：2026-06-15

## 1. 结论

`simonlin1212/a-stock-data` 对当前 YOGA 数据模块的价值，不是替代 KPL，也不是替代 `relay_server`，而是作为一层 **公共数据侧车 / 稳定补盲层**，补强了 KPL 主链之外的数据底座。

它当前对数据港的增强，主要集中在 4 个方向：

- 外部语境增强
- 个股微观资金增强
- 盘后龙虎榜归因增强
- 历史语料 / 复盘语料增强

## 2. 数据港与 relay_server 的真实关系

目前本地代码里的真实关系是：

- Data Harbor 负责生成本地 `track/` 产物
- `relay_server` 负责把这些产物对外只读暴露
- 两者不是双向实时耦合

### 2.1 当前 `relay_server` 已支持的 Data Harbor 只读路由

位置：

- [/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/relay_server.py](/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/relay_server.py)

已存在接口：

- `/api/data_harbor/latest`
- `/api/data_harbor/market_intel`
- `/api/data_harbor/daily_review`
- `/api/data_harbor/55_analysis`
- `/api/data_harbor/midday_review`
- `/api/data_harbor/midday_55`

这说明：

- `relay_server` 可以读取和转发 Data Harbor 产物
- 外部模块可以通过 relay 拿到 Data Harbor 的 JSON 结果

### 2.2 当前不是双向实时调用

当前没有证据表明：

- `yoga_data_harbor_daily_review.py`
- `yoga_data_harbor_midday_review.py`
- `production_data_harbor_bridge.py`

会反向通过 `relay_server` 的 `/api/*` 路由取数来驱动自身运行。

当前更准确的结构是：

- `Data Harbor -> 本地 track/output`
- `relay_server -> 只读暴露这些 track/output`

而不是：

- `Data Harbor <-> relay_server` 双向 RPC

## 3. a-stock-data 已经带来的增强

### 3.1 已接入增强

这些能力已经通过侧车 / 影子适配器形式进入数据港：

#### A. `external_context_now`

已接入来源：

- 东财概念板块
- 东财全球资讯
- 东财个股新闻

实际意义：

- 给 KPL 主链增加外部语境交叉验证
- 给 AI 分析增加新闻、题材、板块的公共参照系
- 降低只依赖单一闭源链路的风险

#### B. `stock_microstructure_now`

已接入来源：

- 东财分钟级主力资金流 `eastmoney_fund_flow_minute`

实际意义：

- 为个股微观结构增加分钟级资金流旁证
- 在 KPL L2 / 主力流不稳时提供公共源 fallback
- 对盘中“强承接 / 假强 / 资金背离”类分析有补强价值

#### C. `postclose_attribution_context`

已接入来源：

- 东方财富龙虎榜席位
- 东方财富全市场龙虎榜

本轮新增特性：

- 当天没有盘后榜单时，自动回看最近有效交易日

实际意义：

- Data Harbor 不再只靠 KPL 盘后链路做归因
- 盘后龙虎榜归因有了稳定公共侧链

#### D. `history_corpus`

已接入来源：

- `kpl_method_corpus_assessment_latest.json`
- `narrative_history.json`

实际意义：

- 为训练、复盘、解释、样本回看提供历史语料层
- 把“方法语料”和“叙事语料”正式纳入数据港能力图谱

## 4. a-stock-data 对现有模块的结构性增强

除了已接入的 4 类能力，它还从架构层面对当前系统有 4 个明显补强：

### 4.1 多源补盲

KPL 的优点是题材、情绪、竞价、盘中结构强。

但 KPL 不是全能的：

- 新闻不是它的强项
- 公告不是它的强项
- 公共财报不是它的强项
- 公共资金面和股东结构也不是它的强项

`a-stock-data` 的意义就在于：

- 用公共 HTTP / mootdx / 腾讯 / 东财 / 巨潮等源，把 KPL 主链之外的数据层补齐

### 4.2 降低闭源链路单点风险

当前 YOGA 的 KPL 链路，本质上仍然受：

- Token
- DeviceID
- 商家权限
- 厂商接口漂移

约束。

`a-stock-data` 的价值是：

- 把部分关键能力转移到公共数据侧车
- 让系统在 KPL 波动时，不至于整块能力直接断电

### 4.3 提供 AI 可消费的数据层

这个仓库不是简单脚本合集，而是一个结构化工具集。

README 描述的 7 层能力包括：

- 行情层
- 研报层
- 信号层
- 资金面
- 新闻层
- 基础数据
- 公告层

这对数据港的意义是：

- 可以逐步把“YOGA 想让大模型吃的数据”统一抽象进一个更完整的可消费层

### 4.4 提高公共源可维护性

该仓库最近几版的核心变化非常贴合你当前需求：

- 失效源替换
- 东财 push2 资金流替代旧源
- 东财板块归属替代百度 PAE
- 统一 `em_get()` 节流与会话复用
- 移除 akshare 依赖，改为直连 HTTP API

这意味着：

- 它不是“功能很多但不稳”的脚本堆
- 而是已经开始围绕真实失效问题做维护的公共源工具层

## 5. 当前未接入但值得继续接入的方向

基于该仓库当前结构，后续最值得继续接入数据港的方向有：

### A. 公告层

候选价值：

- 巨潮全量公告
- 公告正文 / 标题 / orgId 动态映射

适合用途：

- 利好 / 利空解释
- 事件驱动复盘
- 大模型夜间摘要

### B. 研报层

候选价值：

- 东财 reportapi
- PDF 下载
- 同花顺一致预期
- iwencai 自然语言检索

适合用途：

- 盘后研究补充
- 个股中期基本面解释
- AI 研报对齐验证

### C. 资金面 / 筹码层

候选价值：

- 融资融券
- 大宗交易
- 股东户数
- 分红送转
- 120 日资金流

适合用途：

- 中期画像
- 资金面分层
- T+1/T+N 验证

### D. 基础数据 / 财报层

候选价值：

- 财报三表
- F10 九大类
- 季报字段

适合用途：

- 长一点的 AI 画像
- 高质量个股知识底座
- “不是纯题材票”的解释增强

## 6. 暂不建议直接接入主链的部分

即便 `a-stock-data` 很有价值，也不建议把以下部分直接拉进盘中主链：

### A. 研报 / 公告 原文类

原因：

- 文本重
- 更新频率低
- 更适合夜间或盘后 AI 分析

### B. 长周期财报 / 股东结构

原因：

- 时效不适合盘中即时判断
- 更适合作为背景特征，不适合当盘中触发信号

### C. 需要高频请求的东财类接口

原因：

- 即便仓库内部已做节流，公共源仍有风控边界
- 应继续作为侧车/影子层，而不是盲目提升为高频强依赖主链

## 7. 对当前数据港的战略意义

目前数据港已经从“单 KPL 观察层”升级成了：

- KPL 主链
- KPL 影子增强链
- a-stock-data 公共侧车链
- Tushare 历史 / 真值链

这意味着数据港已经具备了你真正想要的雏形：

- 不是某一个供应商接口集合
- 而是一个分层、多源、可降级、可复盘、可供 AI 消费的数据底座

## 8. 当前最准确的一句话总结

`a-stock-data` 对当前数据模块最大的增强，不是替代 KPL，而是把 **KPL 主链之外最容易缺失、最容易不稳、但又最影响 AI 分析质量的那几块公共数据侧翼**，补进了数据港。

这些侧翼目前已经明确落在：

- 外部语境
- 微观资金
- 盘后龙虎榜归因
- 历史语料

而 `relay_server` 当前的角色，是把这些 Data Harbor / 数据港产物继续作为只读服务对外暴露，而不是反向驱动 Data Harbor 本体。
