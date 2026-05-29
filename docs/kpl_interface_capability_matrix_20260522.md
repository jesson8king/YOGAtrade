# KPL 接口能力表 20260522

生成时间: 2026-05-22T20:47:54

## 判定规则

- HTTP 200 不等于可用。
- 空数组、水印、非 0 errcode、付费/Token 提示，都不得进入业务。
- `business_ok=true` 是进入候选武器库的最低门槛。
- `EMPTY_LIKELY_PERMISSION` 表示接口依赖 Token/DeviceID 且本次为空，优先视为权限/付费灰名单，不作为业务结论。
- `supporting_signal` 只能做 confirm-only 旁证，必须与核心信号共振，不能单独触发推送或锁定动作。
- `postclose_attribution` 只用于盘后归因、复盘、标签验证，不能用于盘中决策。
- 红球降为 `TARGET_POOL_PROVISIONAL`：只允许在已验证目标票白名单内、且已有分钟线异动 evidence 的同票查询。
- 历史接口默认走 `T-1_BACKFILL_ONLY`，不得直接拼装成当日盘中候选。
- 所有接口默认只读，不允许直接交易，不允许绕过 AI Gate。

## 汇总

- Probe 总接口: 98
- HTTP 200: 97
- JSON 正常: 97
- 有业务数据: 25
- 空数据但连通: 66
- 业务有效率: 25.51%

能力状态 | 数量
--- | ---:
BLOCKED_OR_ERROR | 4
EMPTY_LIKELY_PERMISSION | 64
EMPTY_NO_BUSINESS_DATA | 1
EXTERNAL_CONTEXT_ONLY | 5
POSTCLOSE_ONLY | 4
STABLE_CANDIDATE | 12
SUPPORTING_ONLY | 4
TARGET_POOL_PROVISIONAL | 1
UNAVAILABLE | 1
UNUSABLE_WATERMARK | 2

## 红球目标池边界

- 证据文件: `factor_backtest/reports/intraday_watch/intraday_watch_20260522_20260522_194938.jsonl`
- 今日异动数: 28
- 红球有效异动数: 27
- 当前 symbol_scope: 002703.SZ, 003007.SZ, 301013.SZ, 603186.SH
- 允许条件: `requested_symbol == alert_symbol` 且存在 `trigger_evidence_id`。
- 降级条件: 当日观察池 redball-ready 占比 < 50%，自动降级为 `SUPPORTING_ONLY`。
- 升级条件: 连续不少于 3 个交易日达标后，才可从 `TARGET_POOL_PROVISIONAL` 升为 `TARGET_POOL_VERIFIED`。

## 模块武器选择

模块 | 可用武器 | confirm-only 旁证 | 禁止
--- | --- | --- | ---
intraday_watch.py | 红球目标池临时验证 | 无；保持分钟线异动 + 红球同票确认 | 不接盘中雷达实时、量能接口、主力净额、5档盘口、大单成交量
KPL 锁王 | 精选板块列表实时、行业涨幅排名、涨停表现实时、断板实时、连板统计实时 | 竞价分时未匹配、竞价分笔实时；必须与至少 2 个 core_data_port 或主锁王信号共振 | 不允许 supporting_signal 单独产生锁定/推送
KPL 观察验收线 | 历史竞价、历史涨停、涨停表现历史、炸板历史 | 竞价分笔历史、龙虎榜历史0930；只作 T+1 标签和解释 | 不把历史接口结果拼装成 T 日盘中候选
Gemini 三主线 | 情绪值强度值实时、连板统计实时、涨停表现实时 | 市场情绪值历史、连板统计历史只做盘后/历史校准 | 不直接产出交易动作；不上涨下跌数盘中化
盘后复盘/归因 | 历史涨停、炸板历史、盘中雷达历史、涨停表现历史、龙虎榜历史0930 | 量能接口、上涨下跌数 | 不参与盘中推送
外部语境 | 同花顺热榜、东方财富涨幅榜、选股宝曾跌停、同花顺跌停池 | 只做热度/风险交叉验证，必须 freshness check | 不作为核心信号

## 完整接口表

接口 | 状态 | lane | 类别 | 时效 | 有效行 | errcode | 盘中允许 | 决策窗口 | 允许用途 | 禁止用途
--- | --- | --- | --- | --- | ---: | --- | --- | --- | --- | ---
情绪值强度值实时 | STABLE_CANDIDATE | core_data_port | market_emotion | realtime | 1 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
市场情绪指标实时 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
综合强度实时 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
综合强度历史 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
涨跌统计实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
涨跌统计历史 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
情绪北向资金 | UNUSABLE_WATERMARK | core_data_port | market_emotion | realtime | 0 | 0 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
人气榜 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
全球指数 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
实时涨停1板 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
实时涨停2板 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
精选板块列表实时 | STABLE_CANDIDATE | core_data_port | sector_theme | realtime | 60 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
行业涨幅排名 | STABLE_CANDIDATE | core_data_port | sector_theme | realtime | 80 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
个股排名 | EMPTY_LIKELY_PERMISSION | supporting_signal | ranking_heat | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
主力净额 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
主力数据监控 | BLOCKED_OR_ERROR | postclose_attribution | misc_market_data | realtime | 0 | 1018 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
盘中雷达实时 | POSTCLOSE_ONLY | postclose_attribution | misc_market_data | realtime | 15 | 0 | N | postclose,T-1_BACKFILL | 盘后归因、复盘、标签验证 | 不得用于盘中决策或即时推送触发
盘面亮点 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
复盘啦亏钱效应 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
复盘啦市场动向 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
复盘啦龙虎榜动向 | EMPTY_LIKELY_PERMISSION | supporting_signal | ranking_heat | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
赚钱效应 | BLOCKED_OR_ERROR | core_data_port | market_emotion | realtime | 0 | 1001 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
炸板实时 | UNUSABLE_WATERMARK | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
多日统计 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
效应历史 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
市场情绪值历史 | STABLE_CANDIDATE | core_data_port | market_emotion | history | 2 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
严重异动实时 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
大单成交量 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
大幅回撤实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
破板率涨停表现实时 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
量能接口 | POSTCLOSE_ONLY | postclose_attribution | misc_market_data | history | 9 | 0 | N | postclose,T-1_BACKFILL | 盘后归因、复盘、标签验证 | 不得用于盘中决策或即时推送触发
f10概念题材 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | third_party_or_context | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
个股历史涨幅 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
历史涨停 | STABLE_CANDIDATE | core_data_port | limitup_ecology | history | 35 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
历史竞价 | STABLE_CANDIDATE | core_data_port | auction | history | 10 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
涨停原因 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
涨停表现历史 | STABLE_CANDIDATE | core_data_port | limitup_ecology | history | 1 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
龙虎榜历史 | EMPTY_LIKELY_PERMISSION | supporting_signal | ranking_heat | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
日K线 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
板块历史分时 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
子版块强度 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
股票单个指标 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
题材库 | BLOCKED_OR_ERROR | core_data_port | sector_theme | third_party_or_context | 0 | 9999 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
爆发原因历史 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
爆发原因实时 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
炸板历史 | STABLE_CANDIDATE | core_data_port | limitup_ecology | history | 15 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
市场情绪指标2历史 | EMPTY_LIKELY_PERMISSION | core_data_port | market_emotion | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
盘中雷达历史 | POSTCLOSE_ONLY | postclose_attribution | misc_market_data | history | 30 | 0 | N | postclose,T-1_BACKFILL | 盘后归因、复盘、标签验证 | 不得用于盘中决策或即时推送触发
打板所属板块 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
成分股实时 | BLOCKED_OR_ERROR | core_data_port | sector_theme | realtime | 0 | 1020 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
精选历史 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
大面历史 | EMPTY_NO_BUSINESS_DATA | postclose_attribution | misc_market_data | history | 0 | 0 | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
严重异动历史 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
百日新高曲线 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
L2大单委托 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
所属板块 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
5档盘口 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
涨停委买额 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
分时与涨幅 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
各种主力金额实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
大单净额指标 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
红球大单净额实时 | TARGET_POOL_PROVISIONAL | supporting_signal | l2_microstructure | realtime | 0 | 0 | Y | intraday | 仅限已验证 symbol_scope 内 KPL 观察池目标票；必须先有 intraday_watch 分钟线异动 trigger_evidence_id；同票查询确认资金方向 | 不得全市场扫描；不得跨票查询；不得脱离分钟线异动单独触发；当日 redball-ready 低于阈值自动降级
竞价分时未匹配 | SUPPORTING_ONLY | supporting_signal | l2_microstructure | realtime | 36 | 0 | Y | intraday,postclose | confirm-only 旁证；必须与 core_data_port 或主模块信号共振，不得单独触发 | 不得单独触发推送或交易
个股竞价实时 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
个股竞价历史 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
竞价分笔历史 | SUPPORTING_ONLY | supporting_signal | l2_microstructure | history | 192 | 0 | N | postclose,T-1_BACKFILL | confirm-only 旁证；必须与 core_data_port 或主模块信号共振，不得单独触发 | 不得单独触发推送或交易
竞价分笔实时 | SUPPORTING_ONLY | supporting_signal | l2_microstructure | realtime | 101 | 0 | Y | intraday,postclose | confirm-only 旁证；必须与 core_data_port 或主模块信号共振，不得单独触发 | 不得单独触发推送或交易
板块竞价实时 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
板块竞价历史 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
板块竞价个股实时 | EMPTY_LIKELY_PERMISSION | core_data_port | auction | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
板块涨停数 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
涨停表现实时 | STABLE_CANDIDATE | core_data_port | limitup_ecology | realtime | 1 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
断板实时 | STABLE_CANDIDATE | core_data_port | limitup_ecology | realtime | 1 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
最强风口实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
最强风口历史 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
各种主力金额历史 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
大红球历史净额 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
分时历史某天 | EMPTY_LIKELY_PERMISSION | supporting_signal | l2_microstructure | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
风向标 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
百日新高按个股实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
百日新高按板块实时 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
新高列表实时 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
新高列表历史 | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | history | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
连板统计实时 | STABLE_CANDIDATE | core_data_port | limitup_ecology | realtime | 1 | 0 | Y | intraday,postclose | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
连板统计历史 | STABLE_CANDIDATE | core_data_port | limitup_ecology | history | 250 | 0 | N | postclose,T-1_BACKFILL | 只读核心数据源；可进入模块候选武器库，仍需模块级验收 | 不得直接交易；不得绕过 AI Gate/推送门槛
上涨下跌数 | POSTCLOSE_ONLY | postclose_attribution | misc_market_data | realtime | 8 | 0 | N | postclose,T-1_BACKFILL | 盘后归因、复盘、标签验证 | 不得用于盘中决策或即时推送触发
昨日涨停表现 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
昨日连板表现 | EMPTY_LIKELY_PERMISSION | core_data_port | limitup_ecology | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
昨日破板表现 | EMPTY_LIKELY_PERMISSION | core_data_port | sector_theme | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
风口最强wsh | EMPTY_LIKELY_PERMISSION | postclose_attribution | misc_market_data | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
龙虎榜历史0930 | SUPPORTING_ONLY | supporting_signal | ranking_heat | history | 60 | 0 | N | postclose,T-1_BACKFILL | confirm-only 旁证；必须与 core_data_port 或主模块信号共振，不得单独触发 | 不得单独触发推送或交易
实时龙虎榜所有 | EMPTY_LIKELY_PERMISSION | supporting_signal | ranking_heat | realtime | 0 | 0 | N |  | 不接入业务；只进入权限恢复后的重新验收队列 | 不得进入推送、AI Gate、交易、观察池扩展或评分
同花顺热榜1h | EXTERNAL_CONTEXT_ONLY | external_context | third_party_context | third_party_or_context | 1 |  | N | context_crosscheck | 外部语境交叉验证、热度解释 | 不得作为 YOGA 内部核心信号或交易触发
同花顺热榜1d | EXTERNAL_CONTEXT_ONLY | external_context | third_party_context | third_party_or_context | 1 |  | N | context_crosscheck | 外部语境交叉验证、热度解释 | 不得作为 YOGA 内部核心信号或交易触发
淘股吧人气榜 | UNAVAILABLE | external_context | third_party_context | third_party_or_context | 0 |  | N |  | 不接入业务；只保留为后续重新验收对象 | 不得进入推送、AI Gate、交易、观察池扩展或评分
东方财富涨幅榜 | EXTERNAL_CONTEXT_ONLY | external_context | third_party_context | third_party_or_context | 2 |  | N | context_crosscheck | 外部语境交叉验证、热度解释 | 不得作为 YOGA 内部核心信号或交易触发
选股宝曾跌停 | EXTERNAL_CONTEXT_ONLY | external_context | third_party_context | third_party_or_context | 13 | 20000 | N | context_crosscheck | 外部语境交叉验证、热度解释 | 不得作为 YOGA 内部核心信号或交易触发
同花顺跌停池 | EXTERNAL_CONTEXT_ONLY | external_context | third_party_context | third_party_or_context | 7 |  | N | context_crosscheck | 外部语境交叉验证、热度解释 | 不得作为 YOGA 内部核心信号或交易触发
