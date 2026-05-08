# YOGA V32 系统手册 (V32.2 - 2026.04.30)

> **核心使命**：从“规则驱动”转向“数据驱动 + 分层过滤”，在降低 AI 成本的同时显著提升封板捕获精度。

---

## 1. 系统架构全景图

V32 在 V31 的基础上引入了“分层过滤金字塔”，将原始数据流通过四级关卡进行收敛。

### 1.1 数据收敛关卡 (Waterfall Layers)

| **L-Alpha: 数据底座** | `kpl_engine` | KPL 二进制流 + HTTP 兜底 (实时快照/情绪) | - |
| **L0: 召回层** | `stock_pipeline` | 五源共振 (S1/S2/S6/S7/NR) + 全球联动 | 300~500 只 |
| **L1: 粗筛层** | `yoga_prefilter_lgbm` | LightGBM 机器学习评分 | 80~120 只 |
| **L2: 因子层** | `yoga_microstructure_factors` | LUPM 封板概率 + L2 资金背离 (KPL 特色) | 15~25 只 |
| **L3: 决策层** | `yoga_brain_v3` | AI 深度推演 + 自动买入/观察判断 | 5~8 只 |

### 1.2 成本控制中枢 (AI Control)
*   **`yoga_ai_gate.py`**: 全局 AI 预算管理器。支持“高分自动过 (Auto-Pass)”、“余额不足拒绝”以及“低分旁路模拟”模式。
*   **`yoga_signal_deduplicator.py`**: 基于 Cosine Similarity 的信号去重，防止同一标的因多源触发导致的 AI 预算浪费。

### 1.3 本地保密层
*   **`config.local.json`**: Mac 本机覆盖配置，优先级高于 `config.json`，用于存放本机私有凭据。
*   **`logs/` 与 `track/`**: 运行日志、审计、候选、推送、回填都写入这里，默认视为本机运行态，不参与共享。
*   **统一配置入口**: 核心模块已逐步切换到 `jaeger_core.get_config()` / `load_config_dict()`，减少脚本各自直读主配置文件。

---

## 2. 核心模块详解

### 2.1 LUPM 封板概率模型 (`yoga_microstructure_factors.py`)
*   **TAR (换手加速)**: 捕捉临盘放量瞬间。
*   **FCR (竞价量比)**: 识别“完美开盘”区间 (约 0.8% 流通盘)。
*   **SPI (封单压强)**: 动态评估涨停板的坚实程度。
*   **输出**: `lupm_score` (0-100)，直接影响 AI Brain 的初始信心分 (`confidence`)。

### 2.2 L1 Prefilter (`yoga_prefilter_lgbm.py`)
*   **训练来源**: `training_data/ml_samples/*.jsonl` (由 `yoga_truth_recorder` 产出)。
*   **冷启动保护**: 模型缺失或样本不足 200 时自动跳过，确保系统稳定性。
*   **动态阈值**: 根据近 14 日胜率自动调节过滤强度。

### 2.3 L2 资金背离 (`yoga_l2_divergence.py`)
*   **功能**: 识别“真出货”与“假洗盘”。
*   **V32 新特性**: 加入 VPIN (知情交易概率) 和 WTS (对倒嫌疑指数)，对潜在的瀑布跌风险进行一票否决。

### 2.4 KPL 数据底座 (`kpl_engine.py`)
*   **双规驱动**: HTTP 接口（保障性兜底）+ TCP/SSL Socket（毫秒级实时）。
*   **核心流**:
    *   **0x40 市场情绪**: 实时推送全景情绪、涨跌停统计、炸板率。
    *   **个股 X 光**: 包含 L2 逐笔、红球单、主力净流入等高阶因子。
*   **高可用**: 进程级单例保护 + PID 锁，确保多 Flask Worker 环境下连接唯一。

---

## 3. 运维与监控手册

### 3.1 每日必查指标 (Daily Checklist)
1.  **AI 预算消耗**: 查看 `track/ai_gate_status.json`，确保 `used_today` 未超出预警值。
2.  **L1 过滤质量**: 查看日志中的 `L1 粗筛: N -> M`，关注 `threshold` 是否处于合理区间 (0.4-0.65)。
3.  **LUPM 稳定性**: 检查 `lupm_data_quality`，若长期低于 0.5，说明 KPL 或 Tushare 数据源有中断风险。
4.  **KPL 数据健康**: 运行 `python3 jaeger_base/kpl_engine.py status` 确认 `connected: true` 且 `last_recv_age < 10s`。

### 3.2 模型训练流程 (每周日执行)
当 `training_data/ml_samples/` 积累超过 200 条记录后，运行：
```bash
python3 jaeger_base/yoga_prefilter_lgbm.py train
```
成功后，系统会自动更新 `track/prefilter_model/` 下的模型文件。

### 3.3 紧急降级操作
若新增模块导致 Pipeline 挂起或报错，可修改 `stock_pipeline.py` 顶部的 `V32_P1_OK = False` 强制回滚到 V31 模式。

### 3.4 本机保密约定
1.  `config.json` 只保留非敏感默认值，真正的本机密钥放在 `config.local.json`。
2.  `jaeger_base/logs/`、`jaeger_base/track/`、`*.log`、`*.err`、`*.bak` 默认不纳入共享或备份流程。
3.  新增脚本若需要配置，优先调用 `jaeger_core.get_config()`，不要直接硬编码 token 或 secret。
4.  如果需要查看凭据状态，只检查文件是否存在与是否加载成功，不记录明文内容。

---

## 4. P2 演进建议 (观察期后执行)

### 4.1 观察期 (3-4 周) 重点记录
*   **误伤分析**: 记录被 L1 Prefilter 刷掉但实际封板的股票。
*   **虚假信号**: 记录 LUPM 给高分但封板失败的股票。
*   **预算闲置**: 若日均预算剩余过多，可调低 `auto_pass_score`。

### 4.2 P2 预告
*   **`yoga_lupm_calibrator.py`**: 基于真实封板结果自动拟合 LUPM 的 3 维权重。
*   **`yoga_meta_router.py`**: 根据当前行情风格 (如：高标断板期 vs 普涨期) 动态切换不同的 AI 推演模板。

---

## 5. 系统定位与设计哲学

### 5.1 定位
YOGA 不是单一策略执行器，而是一个有机闭环的交易认知系统。
*   数据层: Tushare + KPL/开盘啦 + 新闻爬虫 + 投喂文件
*   决策层: 多模型路由 + Brain V3 推演
*   执行层: 盘中哨兵、周期监控、推送通知
*   反馈层: 真值回填、样本编译、模型重训
*   防御层: 数据源自检、自修复、备份与降级

### 5.2 七条铁律
1.  永不阻塞主流程。
2.  降级优于停摆。
3.  昂贵算力只用在边界决策上。
4.  真值数据驱动优化。
5.  状态层是唯一真理源。
6.  推送是稀缺资源。
7.  Read, Critique, Evolve。

## 6. 全天候调度时间轴

### 6.1 盘前与开盘
*   07:50 隔夜新闻采集
*   08:20 盘前情报编译
*   08:35 系统巡检
*   09:15 KPL 竞价预热
*   09:25 竞价扫描
*   09:27 AI 决策(早)

### 6.2 盘中
*   10:00 / 10:30 / 11:00 / 13:15 / 13:45 / 14:15 / 14:45 龙头扫描
*   10:00 / 11:00 / 13:30 / 14:30 盘中监控
*   10:02 / 11:02 / 13:32 / 14:32 共振检测
*   10:04 / 11:04 / 13:34 / 14:34 看门狗
*   11:25 盘中快讯雷达

### 6.3 盘后
*   17:00 盘后数据刷新
*   17:18 叙事选股挖掘
*   17:23 信号验证写回
*   19:10 叙事推演
*   19:20 资金合力检测
*   19:30 信号追踪
*   23:10 选股管线
*   23:25 Opus 终审
*   23:30 AI 决策(晚)

## 7. AI 模型分级路由

### 7.1 角色与默认模型
*   `intel` -> Kimi 优先
*   `speed` -> 豆包优先
*   `deep` -> DeepSeek 优先
*   `balanced` -> Qwen 优先
*   `backtest` -> DeepSeek 优先
*   `premarket` -> DeepSeek / 豆包 / Qwen 递进

### 7.2 AI Gate 策略
*   `AUTO_PASS`: 强信号直接放行
*   `AUTO_REJECT`: 强否信号直接拒绝
*   `AI_SPEED`: 简单边界，走速报
*   `AI_BALANCED`: 中等不确定，走均衡模型
*   `AI_DEEP`: 高分歧或高赔率，走深度模型
*   `BUDGET_BLOCK`: 预算耗尽，降级为 WATCH

### 7.3 每日预算
*   DeepSeek、Qwen、Kimi、豆包分开计数
*   预算状态落盘到 `track/ai_gate_budget.json`

## 8. 风险防御与降级机制

### 8.1 数据源降级链
*   KPL 不可用 -> Tushare
*   DeepSeek 不可用 -> Qwen
*   模型未训练 -> 中性分
*   Relay 不可用 -> 本地缓存 / 读 track

### 8.2 自动修复
*   数据源异常时优先旁通，不把异常抛到主流程
*   统一用原子写入，避免半文件污染
*   `jaeger_datasource_doctor` 与 `run_self_heal` 负责巡检与修复

### 8.3 一票否决
*   资金背离触发 ACTIVE_DUMP
*   风险过热 / VPIN / WTS 异常直接否决
*   竞价质量不足时，禁止继续推进

## 9. 真值回填与自进化飞轮

### 9.1 数据飞轮
1.  盘前/盘中/盘后产生候选与决策。
2.  `yoga_truth_recorder` 写入真值样本。
3.  `yoga_prefilter_lgbm` 训练粗筛模型。
4.  `yoga_xgb_trainer` / `yoga_shadow_quant_scorer` 做权重演化。
5.  次日再用新模型接管。

### 9.2 关键标签
*   `positive_label`: 未来收益达标
*   `WRONG_REJECT`: 误杀
*   `MISSED_OPPORTUNITY`: 漏判
*   `STRENGTHENED / WEAKENED / FALSIFIED`: 信号演化结果

## 10. 部署与运维

### 10.1 环境
*   主控在 Mac 本地
*   VPS 提供远端节点与同步
*   常驻服务由 `launchd` 管理

### 10.2 启动顺序
*   先起 relay
*   再起 daemon / scheduler / sentry
*   最后检查数据源与推送

### 10.3 健康检查
*   检查 scheduler 进程
*   检查 relay 端口
*   检查 `track/` 与 `logs/` 最新输出
*   检查 `yoga_ai_gate.py budget`
*   检查 `yoga_signal_deduplicator.py status`

### 10.4 常见故障
*   配置缺失 -> 先看 `config.local.json`
*   数据源超时 -> 看 relay / KPL / Tushare
*   AI 不回复 -> 看路由预算与降级链

### 10.5 灾备
*   Git 自动备份
*   本机日志与轨迹文件默认不共享
*   私有凭据只放 `config.local.json`

## 11. 观察期监控指标

### 11.1 核心 KPI
*   L1 误伤率
*   LUPM 命中率
*   AI 调用量下降幅度
*   去重抑制率
*   数据源健康度

### 11.2 周复盘
*   周日复盘模型阈值
*   观察边界信号质量
*   修正 `auto_pass_score` 与过滤阈值

## 12. 未来路线图

### 12.1 P2
*   LUPM 校准器
*   Meta Router
*   更细的行情风格切换

### 12.2 V33
*   更强的多模态推演
*   更细的样本飞轮
*   更稳的本机 / VPS 协同

## 13. 哲学小结
*   这是一个不断被真值磨出来的系统。
*   不是追求“看起来完整”，而是追求“每天都能稳定运行”。
*   保密、降级、反馈、演化，四件事要同时成立。

## 附录 A: 改动文件清单
*   `jaeger_core.py`
*   `yoga_prefilter_lgbm.py`
*   `yoga_ai_gate.py`
*   `yoga_signal_deduplicator.py`
*   `yoga_brain_v3.py`
*   `yoga_intel.py`
*   `jaeger_data_hub.py`
*   `yoga_kline_renderer.py`

## 附录 B: 关键命令速查
```bash
python3 jaeger_base/yoga_prefilter_lgbm.py status
python3 jaeger_base/yoga_prefilter_lgbm.py train
python3 jaeger_base/yoga_ai_gate.py budget
python3 jaeger_base/yoga_signal_deduplicator.py status
python3 jaeger_base/kpl_engine.py status
```

> **系统格言**：好的系统不是一行代码写就的，而是由成百上千次的真值反馈打磨出来的。进入观察期，用数据说话。
