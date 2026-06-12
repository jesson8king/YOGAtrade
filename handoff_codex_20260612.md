# 交接文档：2026-06-12 盘中指导系统重构全量工作（Claude → Codex）

代码根目录：`/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base`
任务系统：`.maestro/tasks/tasks.jsonl`（今日完成 4 个任务，剩余 3 个见文末）

---

## 一、今日完成的 4 个任务

### 1. tsk-5e4f4a — 盘中指导落盘器 `yoga_intraday_guidance_recorder.py`（新建）

- 定义盘中指导记录的 schema 并落盘到 `track/intraday_guidance/`，每条记录含：
  signal_family（F1–F6）、guidance_action、gate_level、direction、confidence、
  price_at_guidance、边界价（trigger/support/stop/target）、vwap/pct/limit_headroom、
  evidence_sources、freshness、prior（prior_level + session_zone + forbidden_zones）。
- 核心设计：**静默对照**——不论 gate_level 是否可推，所有触发都落盘，
  这样被 gate 拦掉的信号也有真值可回填，用于后续验证 gate 本身是否正确。
- 配套引擎 `yoga_intraday_guidance_engine.py`（新建，约 660 行）：
  - F1 持仓防守 / F2 持仓兑现 / F3 持仓恶化 / F4 观察突破确认 / F5 观察回踩 / F6 KPL 升级。
  - 三层 gating：`prior_level`（来源先验 0/1/2）× `forbidden_zones`（硬禁区：
    数据陈旧、开盘 9:40 前、午间真空、14:45 后禁入、涨停空间<2%、scorecard not_ready）
    × `assign_gate_level`（observe / manual_review / high_conviction）。
  - F4 初始阈值（行 41–43 附近）：`F4_MIN_VOLUME_RATIO=1.5`（量比，vs 前 5 日同时段 bar 均量）、
    `F4_MIN_ACTIVE_BUY_RATIO=0.50`（KPL 主动买占比）、`F4_MIN_LIMIT_HEADROOM_PCT=2.0`（距涨停空间%）。
- 验证：39 项合成数据冒烟测试通过（脚本在 `/tmp/smoke_guidance_engine.py`，注意 /tmp 会被清理）。

### 2. tsk-bed110 — sentinel 改造 `yoga_intraday_urgent_sentinel.py`

- `run_once` 重写为 **snapshot 批量轮询驱动**：候选池 → `fetch_relay_snapshot_batch`
  + `fetch_kpl_snapshot_batch` + 每股 `fetch_relay_kline(klt=5, lmt=48)` → F1–F6 检测
  → 转成既有 event envelope → 原推送链（cooldown / alert_state / decision_push_gate /
  assist 路由）完全不动。
- 所有 guidance 触发写 recorder（含 delivery 结果：pushed / suppressed_reason）。
- 候选池三来源合并（`load_candidates`，行 269 附近）：持仓 + gemini 候选 + market_watch。
- 验证：实盘 `--write` 跑通（335 只扫描、2 个事件落盘），48 项回归测试通过。

### 3. tsk-2305c4 — 清理 Tushare 1min 链路

- 背景：当前 tushare token 的 `stk_mins` 配额 **1 次/小时**，1min 实时链路不可用。
- `factor_backtest/intraday_watch.py`：删 catalyst 评分的分钟规则与今日 fetch 路径。
- opening_guard：`fetch_minute_bars` 退役（相关评分降级 NO_DATA，待重建）。
- scenario_validator：`fetch_live_bars` 改为 relay closed 5min。
- observer / scheduler：去掉 tushare_rt 依赖。
- 验证：39 项回归通过（2 个失败为历史遗留，与本次无关）。

### 4. tsk-28ffec — F4 阈值历史回测校准 + 引擎重放 + gate 调整落地

**(a) 数据层突破（这是全天最重要的方法论结论）**
- 不等真值积累：用 relay 5min kline（`yoga_relay_market_context.fetch_relay_kline(ts_code,
  klt=5, lmt=3000)`，一次返回约 63 个交易日，东财源 fqt=0 不复权）+ 已落盘候选池
  （窗口 20260317–20260612 内有 38 个候选日），当天完成历史重放。
- pre_close 用 tushare `pro.daily` 一次区间拉取；KPL 真值用 redball 日终聚合
  （只有 17 个样本有，且存在前视偏差——日终数据喂给盘中时刻）。

**(b) F4 阈值校准 `factor_backtest/f4_breakout_calibration.py`（新建）**
- 报告：`factor_backtest/reports/f4_breakout_calibration_20260317_20260612_20260612_150553.{md,json}`
- 122 个突破样本。当前联合 gate（1.5/0.50/2.0）在 17 个三维齐备样本上：
  通过率 52.9%、日内收正率 77.8%、均收益 +1.26%、假突破率 22.2%。
- 网格搜索建议 volume_ratio 可降到 1.06，但样本太小，**决定阈值不动**，等真值积累后复核。

**(c) 引擎重放 `factor_backtest/guidance_engine_replay.py`（新建）**
- 报告：`factor_backtest/reports/guidance_replay_20260317_20260612_20260612_151528.{md,json}`
- 58 个引擎事件 + 43 个 F4 放宽探针，回答三个 gate 问题：
  1. **F4 突破确认是唯一有正 edge 的看多信号**：n=8，日内胜率 87.5%（Wilson 95% 下界 52.9%）、
     +1.54%；次日 75%、+1.52%；假突破率 25%。
  2. **F5 回踩观察无 edge**：n=44，胜率 47.7%、次日均收益 −0.97%、72.7% 随后跌破触发价。
  3. **风险向信号有防守价值**：momentum_lost_drop 触发后次日平均再跌 2.91%。
  4. **hunter_plan 仅 F4 值得解封**：F4 事件 4/4 日内胜；解封到 prior=2 后 7 个事件升
     high_conviction（85.7% 胜率）。
  5. **s7_catalyst_shadow 必须封禁**：F4 探针 0/11 胜率、次日 −4.08%；F5 事件 −5.73%。
  6. **KPL 缺失硬挡保留**：KPL 在场 88.9% 胜率 vs 缺失 47.1%（假突破 82.4%）。

**(d) gate 调整已落地（本日最后一次代码改动，15:26）**
- `yoga_intraday_guidance_engine.py`：
  - 新增 `F4_PRIOR2_SOURCE_FAMILIES = {"hunter_plan"}` 和 `effective_prior(item, detection)`
    （`prior_level` 之后）：hunter_plan **仅在** signal_family=F4_watch_breakout_confirm
    时升 prior=2；F5 及其他家族保持 0；hold/kpl_lock_king 原有 prior=2 不受影响。
  - `assign_gate_level` 新增风险向分支（defense 分支之后）：direction=="risk" 的事件
    不受 prior 限制，默认 `("manual_review", "risk_warning_default_level")`——
    即 momentum_lost_drop / breakout_failed_stand_aside 进入可推等级；
    仍受禁区约束（forbidden_zones 非空时仍 observe）。
- `yoga_intraday_urgent_sentinel.py`（行 1324 附近）：prior 从"每候选算一次
  `prior_level(candidate)`"改为"每 detection 算 `effective_prior(candidate, detection)`"。
- **不需要改动就已满足的**：F5 回踩本身 gate_cap=observe（engine 行 496）；
  KPL 硬挡在 F4 检测内部（行 413：`kpl_is_fresh` 不过直接 return None）；
  s7 不在解封名单自然 prior=0。
- 验证：39 项冒烟全过 + `tests/test_intraday_urgent_sentinel_catalyst_shadow.py`
  18 项全过（`python3 -m unittest`，本机无 pytest）+ 8 条新行为断言全过
  （hunter_plan F4=2 / F5=0、s7=0、ths 仍=1、hold 仍=2、风险向 manual_review、
  风险向遇禁区仍 observe、F4 prior2 双 bonus 仍 high_conviction）。

---

## 二、明天开盘的预期行为

- hunter_plan 候选的 F4 突破确认（量比≥1.5 + KPL 主动买≥0.50 + 涨停空间≥2% + KPL fresh）
  → prior=2 + 双 bonus 证据 → **high_conviction 推送**。
- 持仓/候选池任何票触发 momentum_lost_drop / breakout_failed_stand_aside
  → **manual_review 推送**（防守警报）。
- F5 回踩、F6 KPL 升级 → observe，只落盘不推。
- 可推等级集合：`GUIDANCE_PUSHABLE_GATE_LEVELS = {"manual_review", "high_conviction"}`
  （sentinel 行 76）。

---

## 三、剩余任务（按依赖顺序）

1. **tsk-8a489a（pending，已解锁）**：真值回填 `yoga_intraday_guidance_truth_resolver.py`
   （daily_cache 口径）。对 `track/intraday_guidance/` 的记录回填 T+0 收盘 / T+1 收盘真值。
   它 blocks tsk-d63214。
2. **tsk-d63214（pending）**：scorecard 扩展——F1–F6 家族 + defense_value_rate +
   Wilson 下界。真值积累 2–3 周后用它复核今天的解封决定（hunter_plan F4 n=4 太小，
   解封是带监控的试运行，不是统计定论）。
3. **tsk-fb8d91（in_progress，另一条线）**：TATA 生产化 MVP——剩 MVP-4（daily_brief
   join 脚本）和 MVP-5（telegram 推送）。

---

## 四、关键约束（踩过的坑）

- **tushare `stk_mins` 配额 1 次/小时**，任何批量分钟回拉必须走 relay
  （`fetch_relay_kline(ts_code, klt=5, lmt=3000)` ≈ 63 交易日/次/股）。
- relay 5min 为东财源、fqt=0 不复权；重放窗口内若有除权除息会引入价格断层（未处理）。
- KPL 真值目前只有 redball 日终聚合，盘中重放有前视偏差；recorder 上线后该偏差随真值积累消失。
- 重放的 snapshot 由 5min bar 重构（price=bar close，vwap=量加权 close），与实时 tick 有差异。
- 候选边界取当日已落盘文件（无前视）；THS 自选无边界的票被排除在 F4 校准之外。
