# YOGA V17.0 系统手册

> 版本：V17.0 | 最后更新：2026-04-13 | 实地验证：2026-04-13 SSH 登录 VPS 核实 | 发布日期：2026-04-13
> 基站：tencent (49.235.122.74) | 项目根目录：`/root/jaeger_base/`

---

## 一、系统架构总览

YOGA V17.0 是部署在腾讯云 VPS 上的全自动 A 股量化交易系统。
**V13.0 核心升级：系统韧性三连升 + AlphaEar 智能全链路**；
**V13.5 核心升级：Alpha因子决策增强（基础因子异常标注+复合因子检测 + 信号追踪闭环）**；
**V14.0 核心升级：消息驱动架构转型（隔夜新闻→消息预判层 + LLM关键词 + 多Agent交叉验证）**；
**V14.1 核心升级：叙事确认+龙头追踪（竞价叙事确认 + 盘中龙头识别 + 次日确认信号）**；
**V14.3 核心升级：AI决策降级修复 + 选股管线多维排序重构（智能分级保护 + 排序权重修复 + 消息中间件重修 + 深度推理限流兜底）**；
**V14.3b 核心升级：数据源迁移（AKShare→Tushare主路径） + 金额单位校准 + Brain资金超大单/大单拆分**；
**V14.4 核心升级：S8 叙事选股桥接（三层受益链选股 + 利空方向过滤 + 竞价反馈降权闭环）**；
**V15.0 核心升级：开盘啦实时数据整合（L2大单/竞价逐笔/封板率/盘中雷达/红球大单 → 六模块注入 + 盘中采集守护）**；
**V17.0 核心升级：开盘啦深度融合（竞价裁决→今日作战清单 + LiveRisk红球健康度 + Brain KPL注入修复 + Pipeline缓存兜底）**。
**2026-05-08 更新：Phase 2 收口推进中，新增 freshness 显式化契约与统一 `ts_code` 入口；盘中雷达与实时兜底链路做了稳定性修补。**

```
┌──────────────────────────────────────────────────────────────┐
│                      数据层 (Data Layer)                      │
│   Tushare Pro API  →  relay_server (127.0.0.1:5088)         │
│   官方直连: api.waditu.com/dataapi（1万积分token，V14.1起）   │
│   实时行情: 腾讯行情 qt.gtimg.cn | AKShare（龙虎榜/涨停池）   │
│   V14.3b: 北向/指数等核心数据 Tushare主路径, AKShare降为兜底  │
│   ⭐V15.0: 开盘啦API (kaipanla_client.py) — 15个实时接口      │
│           L2大单/竞价逐笔/红球大单/封板率/盘中雷达/板块异动    │
└─────────────────────────┬────────────────────────────────────┘
                          │
┌─────────────────────────▼────────────────────────────────────┐
│                    引擎层 (Engine Layer)                       │
│  yoga_engine_intel.py   情报与巡检引擎                        │
│  yoga_engine_select.py  选股与 AI 决策引擎                    │
│  yoga_engine_trade.py   盘中交易监控引擎                      │
└─────────────────────────┬────────────────────────────────────┘
                          │
┌─────────────────────────▼────────────────────────────────────┐
│               核心模块层 (Core Modules)                        │
│  jaeger_regime.py       六维市场状态识别（牛/震荡/熊）+子状态  │
│  stock_pipeline.py      五源汇聚选股管线（S1+S2+S6+S7+S8+Feed）│
│  yoga_brain_v3.py       Qwen/DeepSeek AI决策引擎（含空头层）  │
│  factor_scorer.py       五理论信号 + 因子评分（14因子加权）    │
│  jaeger_global_linkage.py 全球联动引擎（V12.5新增）           │
│  jaeger_news_sentiment.py 舆情情感分析（V12.2新增·DeepEar）   │
│  jaeger_narrative_engine.py AI叙事推演+社媒情绪+Mermaid(V12.6) │
│  jaeger_emotion_phase.py  情绪阶段识别（V12.7+V15.0 KPL增强） │
│  jaeger_signal_tracker.py 信号生命周期追踪（V13.0 P5.1改造）  │
│  jaeger_cross_validator.py 因子×Brain交叉验证（V13.0 P5.2新增）│
│  jaeger_finbert_scorer.py  FinBERT/ONNX情绪评分（V13.0 P6.1） │
│  jaeger_volatility.py     GARCH波动率预测（V13.0 P6.3新增）   │
│  jaeger_daily_report.py   每日投研报告编译（V13.0 P7新增）    │
│  yoga_evolution.py       🧬 自进化引擎（V13.5新增）           │
│  jaeger_keyword_optimizer.py LLM关键词扩展中间件（V14.0新增）  │
│  jaeger_news_predictor.py   消息预判层（V14.0新增）           │
│  jaeger_narrative_tracker.py 叙事确认+龙头追踪（V14.1+V15.0）  │
│  kaipanla_client.py      ⭐开盘啦统一客户端（V15.0新增）       │
│  kaipanla_collector.py   ⭐盘中数据采集守护（V15.0新增）       │
│  kpl_auction_judge.py    ⭐竞价裁决·今日作战清单（V17.0新增）  │
│  jaeger_intraday_hunter.py ⭐盘中热点猎手·三层漏斗（V16.0新增）│
│  jaeger_live_risk.py     ⭐实时风控盾·红球健康度（V16.0+V17.0）│
│  jaeger_trend_rider.py  S1 趋势骑手策略                       │
│  jaeger_dragon_return.py S2 龙回头策略                        │
│  jaeger_hunter.py       S6 猎手策略                           │
│  strategy_s7_catalyst.py S7 催化剂猎手策略（V12.4新增）       │
│  jaeger_narrative_miner.py S8 叙事选股（三层受益链，V14.4新增）│
└─────────────────────────┬────────────────────────────────────┘
                          │
┌─────────────────────────▼────────────────────────────────────┐
│               状态与数据层 (State Layer)                       │
│  yoga_state.py          全局状态管理（top10/positions/regime） │
│  jaeger_data_store.py   SQLite持久化引擎（WAL+连接池，V13.5） │
│  track/                 运行数据目录（pipeline报告/候选池）    │
│  track/evolution_rules.json 自进化规则（自动生成，V13.5）     │
│  output/                分析输出目录（env/intel/report）       │
│  data/yoga_store.db     SQLite数据库（因子缓存+分位数基准）   │
│  logs/                  全系统日志                            │
└─────────────────────────┬────────────────────────────────────┘
                          │
┌─────────────────────────▼────────────────────────────────────┐
│         量化因子层 (Factor Engine, V13.5 升级)                  │
│  factor_backtest/alpha_factors.py      30基础因子表达式引擎   │
│  factor_backtest/alpha_annotator.py    异常标注层(P5/P95极端) │
│  factor_backtest/composite_factors.py  5复合因子检测引擎      │
│  factor_backtest/                      因子回测系统（按需）   │
└──────────────────────────────────────────────────────────────┘
```

---

## 二、VPS 基础设施

### 服务器信息

| 项目 | 内容 |
|---|---|
| SSH 别名 | `tencent` |
| IP | `49.235.122.74` |
| 用户 | `root` |
| 快捷登录 | `ssh tencent` |
| 项目根目录 | `/root/jaeger_base/` |
| OS | Ubuntu 24.04 LTS |
| 套餐 | 腾讯云轻量 4核4GB 60GB SSD（V12.8升配，2026-03-29） |
| 磁盘 | 60GB（实测使用约 14%，约8GB） |

### SSH 配置（~/.ssh/config）

```ssh-config
Host tencent
    HostName 49.235.122.74
    User root
    IdentityFile ~/.ssh/id_rsa
    ServerAliveInterval 60
```

### 关键配置文件

**`/root/jaeger_base/config.json`**

```json
{
  "relay_url": "http://127.0.0.1:5088",
  "relay_secret": "jaeger_2026_zygz",
  "tushare_token": "177eb967...",
  "tushare_url": "http://api.tushare.pro",
  "qwen_key": "sk-...",
  "deepseek_key": "sk-...",
  "kaipanla": {
    "user_id": "xxxxxx",
    "token": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "device_id": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
  }
}
```

> ⚠️ V14.1 起 Tushare 使用官方 1万积分 token 直连（`api.waditu.com/dataapi`），不再依赖第三方代理节点。所有模块的 `__http_url` 覆盖已注释，SDK 默认直连官方 API。
> ⚠️ AI 密钥（Qwen/DeepSeek）目前硬编码在 `yoga_brain_v3.py` 顶部，后续建议统一迁移至 `config.json`。
> ⭐ V15.0 新增 `kaipanla` 配置节点，含用户ID/Token/设备ID，用于开盘啦APP接口认证。Token失效时自动推送企微告警。

### 目录结构（关键文件）

```
/root/jaeger_base/
├── config.json                  全局配置（relay/APIkey/token）
├── yoga_scheduler.py            统一调度器（systemd 管理）
├── yoga_brain_v3.py             AI 决策引擎
├── yoga_state.py                全局状态管理器
├── stock_pipeline.py            夜间选股管线主程序
├── factor_scorer.py             五理论信号计算
├── relay_server.py              Tushare 代理服务（含单实例防护）
├── yoga_engine_intel.py         情报引擎入口
├── yoga_engine_select.py        选股引擎入口
├── yoga_engine_trade.py         交易监控引擎入口
├── jaeger_regime.py             市场状态识别
├── jaeger_trend_rider.py        S1 趋势骑手
├── jaeger_dragon_return.py      S2 龙回头
├── jaeger_hunter.py             S6 猎手
├── strategy_s7_catalyst.py      S7 催化剂猎手（V12.4新增）
├── jaeger_narrative_miner.py    S8 叙事选股·三层受益链（V14.4新增）
├── jaeger_global_linkage.py     全球联动引擎（V12.5新增）
├── jaeger_signal_tracker.py     信号生命周期追踪（V13.0 P5.1改造）
├── jaeger_cross_validator.py    因子×Brain交叉验证（V13.0 P5.2新增）
├── jaeger_finbert_scorer.py     FinBERT/ONNX情绪评分（V13.0 P6.1新增）
├── jaeger_volatility.py         GARCH波动率预测（V13.0 P6.3新增）
├── jaeger_daily_report.py       每日投研报告（V13.0 P7新增）
├── jaeger_keyword_optimizer.py  LLM关键词扩展中间件（V14.0新增）
├── jaeger_news_predictor.py     消息预判层（V14.0新增）
├── jaeger_narrative_tracker.py  叙事确认+龙头追踪（V14.1+V15.0增强）
├── kaipanla_client.py           ⭐开盘啦统一客户端（V15.0新增，15个API）
├── kaipanla_collector.py        ⭐盘中数据采集守护（V15.0新增）
├── kpl_auction_judge.py         ⭐竞价裁决模块（V17.0新增，09:27→今日作战清单）
├── jaeger_pick_result.py        信号验证写回（V14.3++新增）
├── basic_cache.csv              股票基础数据缓存（111个行业分类）
├── regime_today.json            当日市场状态（含substate子状态）
├── models/
│   └── finbert_zh/              ONNX量化情绪模型（130MB, INT8）
│       ├── model_quantized.onnx DistilBERT多语言情感模型
│       └── tokenizer.json       分词器配置
├── reports/
│   └── daily_report_YYYYMMDD.md 每日投研报告（P7产出）
├── output/
│   ├── env_today.txt            当日环境评分
│   └── ...                      各类分析报告
├── track/
│   ├── yoga_state.json          全局运行状态（top10/positions/regime）
│   ├── pipeline_report_YYYYMMDD.json  夜间选股报告
│   ├── trend_rider_YYYYMMDD.json      S1 结果
│   ├── dragon_return_YYYYMMDD.json    S2 结果
│   ├── hunter_candidates_YYYYMMDD.json S6 结果
│   ├── catalyst_hunter_YYYYMMDD.json  S7 结果
│   ├── global_linkage_YYYYMMDD.json   联动信号（V12.5新增）
│   ├── sector_rotation_YYYYMMDD.json  板块轮动（V12.5新增）
│   ├── blockflow_cache_concept.json   板块资金流磁盘缓存（V13.0 P0）
│   ├── blockflow_cache_industry.json  行业资金流磁盘缓存（V13.0 P0）
│   ├── sector_filter.json       板块风控（避免板块/隔夜风险）
│   ├── news_sentiment_YYYYMMDD.json   FinBERT情绪评分（P6.1产出）
│   ├── signals_YYYYMMDD.json          结构化投资信号（P4.3产出）
│   ├── signal_tracking_YYYYMMDD.json  信号追踪报告（P5.1产出）
│   ├── volatility_YYYYMMDD.json       波动率预测（P6.3产出）
│   ├── narrative_mermaid_YYYYMMDD.md  传导链可视化（P5.3产出）
│   ├── news_prediction_YYYYMMDD.json  消息预判结果（V14.0产出）
│   ├── prediction_confirmed_YYYYMMDD.json 叙事确认结果（V14.1产出）
│   ├── narrative_leaders_YYYYMMDD.json    盘中龙头追踪（V14.1产出）
│   ├── nextday_confirm_YYYYMMDD.json     次日确认结果（V14.1产出）
│   ├── narrative_candidates_YYYYMMDD.json S8叙事选股候选（V14.4产出）
│   ├── kaipanla/                    ⭐开盘啦实时数据缓存（V15.0新增）
│   │   ├── auction_snapshot_YYYYMMDD.json  竞价快照
│   │   ├── market_snapshot_YYYYMMDD_HHMM.json  市场快照
│   │   ├── l2_*.json                      L2大单缓存
│   │   ├── redball_*_YYYYMMDD.json        红球大单缓存
│   │   └── daily_summary_YYYYMMDD.json    日终汇总
│   ├── auction_judge_YYYYMMDD.json  ⭐竞价裁决结果（V17.0新增）
│   ├── live_risk/                   ⭐实时风控数据（V16.0新增）
│   │   ├── alerts_YYYYMMDD.json           风控告警（含V17.0健康度）
│   │   └── mood_snapshots_YYYYMMDD.json   情绪快照
│   ├── watchlist_triggers.json  蓄能哨兵触发记录
│   ├── ai_focus.json            AI 决策关注池
│   └── positions.json           当前持仓
├── logs/
│   ├── scheduler.log            调度器全日日志
│   └── datasource_report_YYYYMMDD.json
└── factor_backtest/             量化因子研究子系统
```

---

## 三、数据层

### Tushare 接入架构

```
系统脚本
  └─→ relay_server.py (127.0.0.1:5088)
         └─→ Tushare SDK (pro_api)
                └─→ Tushare 官方 API (api.waditu.com/dataapi)
```

> ✅ V14.1 起使用官方 1万积分 token 直连，不再依赖第三方代理节点。
>
> ✅ **V14.3b 数据源优先级规范**：Tushare 为绝对主路径，AKShare 仅作为带严格新鲜度校验（30天）的兜底。已迁移模块：北向资金（`moneyflow_hsgt`）、指数日线（`index_daily`）、共振北向（`moneyflow_hsgt`）、信号追踪。
>
> ⚠️ **未迁移模块（AKShare 仍为主）**：叙事引擎（`jaeger_narrative_engine.py`，涨停池/龙虎榜/板块资金流，Tushare无等价接口）、全球联动（`jaeger_global_linkage.py`，美股指数/汇率）。

### 开盘啦接入架构（V15.0 新增）

```
系统模块 (情绪/竞价/Brain/Watchdog/Pipeline)
  └─→ kaipanla_client.py (KaipanlaClient单例)
         ├─→ Token管理 (config.json 读取 + 健康检测 + 失效告警)
         ├─→ 磁盘缓存 (track/kaipanla/ 目录, TTL可配)
         ├─→ 频率控制 (默认间隔 0.5s)
         └─→ 开盘啦API服务器 (quant.kaipanla.com)
               └─→ 15个接口 (市场情绪/涨停池/破板率/L2大单/红球大单/竞价/雷达/板块...)
```

**15 个 API 接口清单**：

| 接口 | 描述 | 注入模块 | 平均延迟 |
|------|------|----------|:--------:|
| `get_market_sentiment()` | 市场情绪(涨跌家数/涨停跌停数) | 情绪引擎 | 0ms(缓存) |
| `get_sentiment_history(N)` | N日情绪历史 | 情绪引擎 | 0ms |
| `get_limit_up_pool()` | 涨停池详情 | Pipeline | ~100ms |
| `get_break_rate()` | 实时破板率 | 情绪引擎 | ~100ms |
| `get_break_rate_history(N)` | N日破板率历史 | 情绪引擎 | 0ms |
| `get_radar()` | 盘中雷达(封涨大减/炒板等) | Watchdog | ~160ms |
| `get_sector_anomaly()` | 板块异动排名 | Brain/叙事 | ~120ms |
| `get_sector_list()` | 精选板块涨跌 | Brain | ~200ms |
| `get_northbound()` | 北向资金 | Brain | ~150ms |
| `get_l2_big_orders(code)` | L2大单明细 | Watchdog | ~200ms |
| `get_red_ball(code)` | 红球大单(分时级) | Brain/Pipeline | ~400ms |
| `get_auction_bid(code)` | 竞价逐笔 | 叙事确认 | ~40ms |
| `get_dragon_tiger_auction()` | 龙虎榜竞价联动 | Brain | ~260ms |
| `get_emotion_metrics()` | 情绪综合指标 | 情绪引擎 | ~190ms |
| `summarize_red_ball(code)` | 红球大单摘要 | Brain | ~1ms(缓存) |

**健康检测机制**：`health_check()` 检测4个核心接口（情绪/涨停池/破板率/L2），连续3次失败自动推送企微告警。

**关键初始化代码模式（所有模块必须遵守）：**

```python
import tushare as ts, json

with open("/root/jaeger_base/config.json") as f:
    cfg = json.load(f)

ts.set_token(cfg["tushare_token"])
pro = ts.pro_api(cfg["tushare_token"])
# ⚠️ V14.1起不再覆盖 __http_url，SDK默认直连官方API (waditu.com/dataapi)
# 旧代码: pro._DataApi__http_url = cfg["tushare_url"]  # 已注释
```

> ⚠️ **已知陷阱**：`relay_server.py` 中 `_ts_pro` 是单例，若首次创建时网络异常，后续所有 `/api/tushare` 请求均返回 500。V13.5c 已修复：连续 3 次失败自动重建单例。

### relay_server 管理

```bash
# 查看状态
pgrep -fa relay_server
curl -s http://127.0.0.1:5088/health

# 重启
kill $(pgrep -f relay_server)
cd /root/jaeger_base
nohup python3 relay_server.py >> /root/relay.log 2>&1 </dev/null & disown

# 测试 Tushare 代理
curl -s -X POST http://127.0.0.1:5088/api/tushare \
  -H 'Content-Type: application/json' \
  -H 'X-Auth-Token: jaeger_2026_zygz' \
  -d '{"api_name":"daily","params":{"trade_date":"20260327","ts_code":"600519.SH"},"fields":"ts_code,close"}'
```

### relay_server 路由一览

| 路由 | 说明 |
|---|---|
| `GET /health` | 健康检查，返回 `{"status":"ok"}` |
| `POST /api/tushare` | Tushare API 透传代理 |
| `POST /api/snapshot/batch` | 实时行情（腾讯源） |
| `POST /api/fundflow/batch` | 实时资金流（腾讯源） |
| `POST /api/kline/minute` | 分钟 K 线（东财源） |
| `GET /api/akshare/block_flow` | 板块资金流（AKShare）**[V13.0 P0] 成功时写入磁盘缓存，AKShare超时时自动读4小时内缓存兜底，响应带 `fallback:true` 标识** |
| `GET /api/akshare/northbound` | 北向资金（AKShare） |
| `GET /api/akshare/dragon_tiger` | 龙虎榜（AKShare） |

---

## 四、调度器系统

### 统一调度器架构

V12.1 已废除 crontab，全部由 `yoga_scheduler.py` 统一管理，通过 **systemd** 保活。

### systemd 服务全貌（V13.0 更新）

| 服务 | 用途 | 单实例防护 | 配置文件 |
|------|------|-----------|----------|
| `yoga-scheduler.service` | 统一调度器 | PID 文件锁 | `/etc/systemd/system/yoga-scheduler.service` |
| `jaeger-relay.service` | 数据网关 (5088) | 端口检测 + PID 锁双保险 | `/etc/systemd/system/jaeger-relay.service` |
| `yoga-sentinel.service` | 盘中哨兵 | - | `/etc/systemd/system/yoga-sentinel.service` |

```bash
# systemd 服务管理
systemctl status yoga-scheduler      # 查看调度器状态
systemctl restart yoga-scheduler     # 重启调度器（改配置后必须）
systemctl status jaeger-relay        # 查看数据网关状态
systemctl restart jaeger-relay       # 重启数据网关
systemctl status yoga-sentinel       # 查看哨兵状态

# 查看调度日志（实时）
tail -f /root/jaeger_base/logs/scheduler.log

# 查看时刻表
python3 /root/jaeger_base/yoga_scheduler.py list

# 手动触发单个任务
python3 /root/jaeger_base/yoga_scheduler.py run select.pipeline
python3 /root/jaeger_base/yoga_scheduler.py run select.brain-eve
python3 /root/jaeger_base/yoga_scheduler.py run intel.doctor
```

> PID 锁：调度器启动时在 `.scheduler.pid` 写入 PID，防止双实例。
>
> Relay 单实例防护（V13.0 新增）：`relay_server.py` 启动时先检测端口 5088 是否已被占用 + PID 文件锁双保险，无论手动启动还是 systemd 启动，都不会产生多余进程。

### 全日调度时刻表（工作日，实地验证于 2026-04-13，89 个任务）

| 时间 | 引擎调用 | 功能 | 版本 |
|---|---|---|---|
| **盘前** | | | |
| 03:00 | `intel.cleanup` | 系统清理 | |
| 07:50 | `intel.overnight-news` | 隔夜新闻补采（→自动触发消息预判） | V13.1b |
| 08:20 | `intel.morning` | 盘前情报编译 | |
| 08:35 | `intel.doctor` | 系统巡检（推送企微） | |
| 08:55 | `intel.news` | 盘前消息雷达 | |
| **09:15** | **`intel.kpl-auction-warmup`** | **⭐ KPL竞价预热（市场情绪+竞价数据预加载）** | **V15.0** |
| 09:20 | `select.auction-warmup` | 竞价快照预热 | V12.8 |
| **09:25** | **`intel.narrative-confirm`** | **🔮 竞价叙事确认（CONFIRMED/REJECTED，+KPL竞价逐笔）** | **V14.1+V15.0** |
| **09:25** | **`intel.kpl-auction-snapshot`** | **⭐ KPL竞价快照（top10竞价逐笔+未匹配量）** | **V15.0** |
| 09:25 | `select.scan` | 竞价扫描 | |
| **09:26** | **`intel.nextday-confirm`** | **📋 次日确认（昨日龙头是否持续）** | **V14.1** |
| 09:26 | `select.brain` | AI 早盘决策（含叙事确认上下文注入） | V14.1 |
| **09:30** | **`intel.kpl-collector-start`** | **⭐ KPL采集守护启动（每5min市场快照+L2大单）** | **V15.0** |
| 09:30 | `trade.morning` | 开盘监控启动 | |
| **盘中** | | | |
| **09:45~14:30** | **`intel.leader-scan` ×13** | **👑 盘中龙头扫描+回踩买点（每15min）** | **V14.1** |
| 10:00~14:30 | `trade.tick` ×7 | 盘中体检+持仓监控 | |
| **09:50~14:20** | **`intel.hunter-cycle` ×7** | **🔍 盘中猎手L1板块发现+L2个股筛选（每30min）** | **V16.0** |
| **10:05~14:35** | **`trade.hunter-tick` ×7** | **🎯 L3回踩检查+⭐实时风控盾·红球健康度（每30min）** | **V16.0+V17.0** |
| **15:10** | **`intel.hunter-review`** | **📊 猎手日终复盘（发现→信号→胜率）** | **V16.0** |
| 12:00 | `intel.news` | 午间消息雷达 | |
| **14:55** | `select.strategy-s6` | **S6 猎手尾盘选股** | V12.9 |
| **盘后情报链** | | | |
| **15:05** | **`intel.kpl-collector-stop`** | **⭐ KPL采集汇总（停止守护+生成daily_summary）** | **V15.0** |
| 17:10 | `intel.data` | 盘后数据刷新 | |
| **17:13** | **`intel.narrative-mine`** | **🔮 S8 叙事选股（三层受益链）** | **V14.4** |
| 17:30 | `select.strategy-s1` | S1 趋势骑手选股 | |
| 18:00 | `select.strategy-s2` | S2 龙回头选股 | |
| 18:20 | `intel.emotion` | 情绪阶段判断 | V12.7 |
| **18:25** | **`intel.volatility`** | **📈 GARCH 波动率预测** | **V13.0 P6.3** |
| 19:00 | `intel.evening` | 盘后情报编译 | |
| **19:05** | **`intel.finbert`** | **🧠 FinBERT/ONNX 新闻情绪评分** | **V13.0 P6.1** |
| 19:10 | `intel.narrative` | AI 叙事推演（+社媒情绪+Mermaid传导链） | V12.6+P4.1+P5.3 |
| 19:30 | `intel.news` | 消息雷达（晚） | |
| **19:35** | **`intel.signal-track`** | **📡 信号生命周期追踪** | **V13.0 P5.1** |
| **19:40** | **`intel.evolution`** | **🧬 自进化分析（误判挖掘+规则生成）** | **V13.5** |
| 19:55 | `intel.doctor` | 收盘巡检 | |
| **夜间管线** | | | |
| 22:30 | `intel.feed` | Feed 编译 | |
| 22:45 | `select.prune` | Watchlist AI 精简 | |
| 23:05 | `select.s7-catalyst` | S7 催化剂猎手 | |
| 23:10 | `select.pipeline` | 选股管线 → Top10（仅CONFIRMED板块加分） | V14.1 |
| 23:30 | `select.brain-eve` | AI 夜间决策（含叙事确认+龙头上下文） | V14.1 |
| **23:35** | **`intel.overnight-news`** | **🌙 隔夜新闻采集（→自动触发消息预判）** | **V14.0** |
| **23:40** | **`intel.daily-report`** | **📋 每日投研报告编译** | **V13.0 P7** |

**周末**：非交易日 09:25~15:00 的任务自动跳过，其余照常运行。

> ⚠️ **V14.1 消息驱动决策链**：`隔夜新闻(23:35)` → `消息预判(自动触发)` → `竞价确认(09:25)` → `Brain注入(09:26, 仅CONFIRMED叙事)` → `龙头扫描(09:45~14:30, 每15min)` → `回踩/次日确认(推送微信)` → `Pipeline加分(23:10, 仅CONFIRMED板块)`
>
> ⭐ **V15.0 KPL采集链**：`KPL竞价预热(09:15)` → `KPL竞价快照(09:25)` → **`⭐V17.0 KPL竞价裁决(09:27, →“今日作战清单”推送)`** → `KPL采集守护启动(09:30, 每5min快照)` → `KPL采集汇总(15:05, daily_summary)`
>
> ⚠️ **V14.4 叙事选股桥接链**：`消息预判(23:35)` → `17:13 S8叙事选股(三层受益链：L1券商制度/L2硬科技微盘/L3并购重组)` → `利空方向过滤 + 竞价REJECTED降权` → `narrative_candidates.json` → `23:10 Pipeline自动汇聚` → `Brain决策`
>
> ⚠️ **V13.5 盘后情报链时序**：`GARCH(18:25)` → `FinBERT(19:05)` → `叙事推演(19:10)` → `消息雷达(19:30)` → `信号追踪(19:35)` → `自进化(19:40)` → 数据依赖层层递进。
>
> ⚠️ **V14.1 Brain 上下文自动注入**：09:26/23:30 AI 决策时自动加载 **叙事确认结果（CONFIRMED/REJECTED）+ 盘中龙头追踪** + P5.1 信号追踪反馈 + P5.2 因子交叉验证 + P6.1 FinBERT + P6.3 GARCH + Alpha 因子标注。

### 任务超时配置（V14.1 更新）

| 任务方法 | 超时(秒) | 说明 |
|---|---|---|
| `data` | 300 | 数据刷新 5min |
| `narrative` | 600 | 叙事引擎 10min（含AI调用） |
| `emotion` | 120 | 情绪阶段判断 2min |
| `auction-warmup` | 60 | 竞价预热 1min |
| `narrative-confirm` | 60 | 竞价叙事确认 1min |
| `nextday-confirm` | 60 | 次日确认 1min |
| `leader-scan` | 90 | 龙头扫描 1.5min |
| `brain` / `brain-eve` | 600 | AI决策 10min |
| `pipeline` | 300 | 选股管线 5min |
| `evening` | 600 | 盘后情报 10min |
| `feed` | 300 | Feed编译 5min |
| `news` | 900 | 消息雷达 15min |
| `overnight-news` | 120 | 隔夜新闻 2min |
| `finbert` | 120 | FinBERT评分 2min |
| `volatility` | 120 | GARCH波动率 2min |
| `signal-track` | 300 | 信号追踪 5min |
| `evolution` | 180 | 自进化分析 3min |
| `daily-report` | 180 | 研报生成 3min |
| 其他 | 300 | 默认 5min |

---

## 五、夜间管线详解（23:10~23:30）

### 数据流架构

```
用户 22:00 手工投喂 feed
        ↓
22:30  Feed 编译（yoga_engine_intel.py feed）
        ↓ intel_auto 候选
22:45  Watchlist 精简（去掉不合格候选）
        ↓
23:05  S7 催化剂猎手（热门板块补涨扫描）
        ↓
23:10  stock_pipeline.py（选股管线主程序）
        ├── S1 candidates (trend_rider_YYYYMMDD.json)
        ├── S2 candidates (dragon_return_YYYYMMDD.json)
        ├── S6 candidates (hunter_candidates_YYYYMMDD.json)
        ├── S7 candidates (catalyst_hunter_YYYYMMDD.json)  ← V12.4新增
        ├── S8 candidates (narrative_candidates_YYYYMMDD.json) ← V14.4新增
        ├── Feed candidates (intel_auto)
        └── 全球联动候选 (global_linkage_YYYYMMDD.json)    ← V12.5新增
          ↓ 汇聚 → 分池(波段/短线) → 去重
          ↓ 评分: inst_score(机构评分) + factor_score(因子分)  
          ↓ V12.6 评分调整链 (顺序：先加分再降权):
          │   ① apply_sector_heat_bonus     板块热度加分 (+1~6 / -1.5)
          │   ② apply_sentry_boost          蓄能突破加分 (+3.0)
          │   ③ apply_theme_penalty         板块降权 (×0.7 / ×0.8)
          │   ④ apply_sentiment_penalty      舆情调整 (×0.8 / ×0.9 / +1.5)
          │   ⑤ apply_narrative_adjustment   叙事调整 (假主线×0.6/真主线+2/脆弱×0.85) ← V12.6
          │   ⑥ apply_narrative_prediction_bonus 叙事预判加分 (CONFIRMED板块: +1.5~5) ← V14.1
          │   ⭐⑦ apply_kaipanla_boost        KPL实时加分 (红球大单净流入+2/主动买>70%+1.5/涨停池+1) ← V15.0
          ↓ filter_and_rank (min_score=0, 负分淘汰)
          ↓ 波段Top5 + 短线Top5 = Top10
          ↓ 持仓股风控标记（避免板块 ⚠️ 标记）
          ↓ 写入 pipeline_report_YYYYMMDD.json + yoga_state.json
        ↓
23:30  yoga_brain_v3.py（AI 夜间决策）
        ├── 读取 top10（来自 yoga_state.json）
        ├── 读取 regime_today.json（含 V12.5 substate 子状态）
        ├── 读取 global_linkage 上下文 + linkage_warning 持仓预警  ← V12.5
        ├── 【舆情采集】jaeger_news_sentiment.py ← V12.2新增
        │     └── NewsNow API(cls+xueqiu) → Qwen情感评分 → extras注入
        ├── 拉取 Tushare 全量数据（日K/基本面/资金流）
        │     └── V12.3新增: fina_indicator(ROE/营收增速) + 乖离率计算 + 情绪阶段量化
        ├── 构建 extras（含 theory + sentiment + linkage + bear_case ← V12.5）
        ├── 空头对抗层: bear_case/bear_score 写入JSON schema, ≥7→WATCH, ≥9→REJECT ← V12.5
        │     └── [V13.0 P2] 代码层强制执行（不依赖LLM自觉）：JSON解析后立即校验bear_score
        └── ISQ三层分析(Map-Reduce) → qwen3-max(Thinking) → HOLD/WATCH/REJECT + 传导链 + 定价判断 + 六项检查清单(V12.3)
```

### pipeline_report 结构（关键字段）

```json
{
  "scan_date": "20260327",
  "top_picks": [
    {
      "ts_code": "600019.SH",
      "name": "宝钢股份",
      "inst_score": 82.5,
      "factor_score": 75.0,
      "factor_signal": "LONG",
      "source": "S1",
      "entry_zone": [5.2, 5.4],
      "stop_loss": 4.9,
      "target": 6.0,
      "theory_summary": "1看多/2中性/2看空",
      "theory_detail": "斐:回调中(0.382支撑5.21) | 缠:中枢内(震荡) | 量能正常..."
    }
  ],
  "theory_summary": "0看多/5中性/0看空",
  "theory_detail": "市场整体五理论汇总..."
}
```

---

## 六、五理论信号（V12.1 核心升级）

`factor_scorer.py` 中实现 `five_theory_signal(ts_code)` 函数，为每只候选股计算五维信号：

| 理论 | 实现 | 信号含义 |
|---|---|---|
| **斐波那契** | 识别回调位置（0.382/0.618/深回调） | 标注支撑/压力位 |
| **缠论** | 识别中枢位置（内/上/下） | 判断趋势阶段 |
| **利弗莫尔** | 量能背驰检测 | 量价配合质量 |
| **均线** | MA 多空排列 | 趋势方向确认 |
| **量价关系** | 价量相关性 | 主力行为判断 |

**输出格式示例**：

```
theory_summary: "1看多/2中性/2看空"
theory_detail:  "斐:深回调(0.618支撑29.31) | 缠:中枢下方(空头) | 量能减弱(有背驰) | 均线:空头 | 量价:背离"
```

**数据链路验证（2026-03-28）**：

- Pipeline (`stock_pipeline.py`) → 正确调用 `five_theory_signal` ✅
- Pipeline report → 包含 `theory_detail`/`theory_summary` 字段 ✅（10/10覆盖）
- Brain (`yoga_brain_v3.py`) → extras 正确注入（V12.1 修复后）✅

---

## 七、AI 决策引擎（yoga_brain_v3.py）

### 工作模式

| 模式 | 触发时间 | 触发方式 |
|---|---|---|
| 早盘决策 | 09:26 | `yoga_engine_select.py brain` |
| 夜间决策 | 23:30 | `yoga_engine_select.py brain-eve` |

### 决策流程

```
1. 读取 top10 候选（yoga_state.load().get("top10")）
2. 读取市场环境（output/env_today.txt → 自动校验日期）
3. 对每只股票：
   a. Tushare 拉取全量数据（日K 120天 + 基本面 + 资金流）
   a'. [V14.3b] 资金流拆分: moneyflow → 超大单(buy/sell_elg_amount) + 大单(buy/sell_lg_amount)
        10日/3日趋势 + 超大单占比 → 区分机构行为 vs 游资炒作
   b. 构建 extras 字典（score + factor + entry_zone + theory_detail + theory_summary）
   c. 调用 ai_decision()：qwen3-max-thinking(主力,budget=8192) → DeepSeek(备用)
   d. JSON解析后 [V13.0 P2] bear_score 代码强制校验：≥9→REJECT，≥7→BUY降WATCH
   e. 输出：BUY / WATCH / REJECT + bear_case + bear_score + 理由
4. 结果写入 logs/brain_YYYYMMDD.log + 推送企微
```

### env_today.txt 格式

```
trade_date=20260327
env_score=45
env_desc=⚪震荡OSCILLATION(44分)...
regime_type=OSCILLATION
```

> ⚠️ **日期校验**（V12.1 修复）：Brain 读取时自动检查日期差，超过 2 天（非跨日）自动降级为中性环境（score=50），防止使用过期数据做决策。

---

## 八、市场状态识别（Regime）

`jaeger_regime.py` 六维评分模型：

| 维度 | 满分 | 说明 |
|---|---|---|
| D1 指数趋势 | 20 | 主要指数MA趋势强度 |
| D2 宽度趋势 | 20 | 上涨家数占比 |
| D3 量能趋势 | 15 | 市场成交活跃度 |
| D4 波动率 | 15 | 市场波动水平 |
| D5 板块轮动 | 15 | 主题持续性 |
| D6 资金流 | 15 | 融资/大单资金方向 |

| 总分 | 状态 | 仓位上限 | 单票上限 |
|---|---|---|---|
| ≥ 80 | BULL_STRONG（强牛） | 80% | 25% |
| ≥ 60 | BULL_WEAK（弱牛） | 60% | 20% |
| ≥ 40 | OSCILLATION（震荡） | 30% | 15% |
| ≥ 25 | BEAR_WEAK（弱熊） | 10% | 5% |
| < 25 | BEAR_STRONG（强熊） | 0% | 0% |

### Regime 子状态（V12.5 新增）

当 Regime 处于 OSCILLATION/BEAR_WEAK 时，`_detect_substate()` 方法进一步细分市场状态：

| 子状态 | 识别特征 | 策略含义 |
|---|---|---|
| 退潮反抽 | 指数反弹但宽度走弱 | 假反弹，不追高 |
| 震荡蓄力 | 窄幅震荡+量能萎缩 | 等方向，轻仓试探 |
| 分化轮动 | 板块轮动加速+涨跌分化 | 做切换，快进快出 |
| 磨底筑底 | 多数维度低位+量能极缩 | 底部信号，可布局 |

子状态写入 `regime_today.json` 的 `substate` 字段，并通过 Brain 的 `env_info` 注入 AI prompt。

---

## 九、四大选股策略

### S1 — 趋势骑手（Trend Rider）

- **脚本**：`jaeger_trend_rider.py`
- **运行时间**：17:30
- **核心逻辑**：多均线多头排列 + 量能配合，捕捉趋势启动
- **适用市场**：趋势行情（牛市/单边上涨）
- **输出**：`track/trend_rider_YYYYMMDD.json`
- **关键参数**：MIN_CIRC_MV=30亿 | MIN_AVG_AMOUNT=3000万 | MAX_PCT=+5% | MIN_TREND_SCORE=40
- **V12.7 环境感知**：读取 `regime_today.json` adaptive_params 动态调阈值 + 读取 `sector_filter.json` 池级过滤避雷板块

### S2 — 龙回头（Dragon Return）

- **脚本**：`jaeger_dragon_return.py`
- **运行时间**：18:00
- **核心逻辑**：前期龙头高位调整后二次启动信号
- **适用市场**：结构性行情、主题轮动
- **输出**：`track/dragon_return_YYYYMMDD.json`
- **关键参数**：MIN_CIRC_MV=50亿 | MIN_AVG_AMOUNT=5000万
- **V12.7 环境感知**：读取 `tuned_params.json` 动态调参 + 读取 `sector_filter.json` 池级过滤 + 情绪周期冰点/退潮期自动跳过
- ⚠️ 震荡市下容易输出 0 候选（正常现象）

### S6 — 猎手（Hunter）

- **脚本**：`jaeger_hunter.py`（V10 版本）
- **运行时间**：**14:55**（V12.9 从 18:30 盘后提前至盘中尾盘，约 14:56 推送微信）
- **核心逻辑**：全市场尾盘扫描 → 初筛(涨幅+成交额+换手) → 板块热度 → 资金流过滤 → 结构验证 → 多因子评分 → **5分钟K线动量评分**(V10新增) → **AI裁决**(Qwen-Max) → 推送明日低吸入场计划
- **适用市场**：全市场
- **输出**：`track/hunter_plan_YYYYMMDD.json`（AI裁决后的入场计划）+ `track/hunter_candidates_YYYYMMDD.json`（候选明细）
- **关键参数**：MIN_CIRC_MV=30亿 | MAX_CIRC_MV=300亿（中小盘定位）| MIN_TURNOVER=3% | MAX_CANDIDATES=5 | MAX_PICKS=2（AI输出上限）
- **V10 5分钟K线动量**：14:55 触发时读取已收盘的 14:50-14:55 K线，识别尾盘放量突破(+10分)/量能健康(+5分)/放量杀跌(-10分)，注入 AI prompt
- **AI裁决输出**：JSON 格式含 `entry_zone_low/high`(入场区间)、`stop_loss`(止损)、`target`(目标价)、`reason`(理由)，为可直接执行的次日低吸计划
- **V12.7 环境感知**：读取 `regime_today.json` → BEAR时max_picks=2/PANIC时=1 + 读取 `sector_filter.json` 过滤避雷板块
- **V12.9 盘中化优势**：14:56 收到推送后，剩余约 4 分钟窗口可在尾盘直接下单，无需等到次日开盘

### S7 — 催化剂猎手（Catalyst Hunter，V12.4 新增）

- **脚本**：`strategy_s7_catalyst.py`
- **运行时间**：23:05
- **核心逻辑**：热门板块 → 行业 → 同行业补涨股扫描（未涨停 + 振幅≥3% + 换手适中）
- **适用市场**：板块轮动行情
- **输出**：`track/catalyst_hunter_YYYYMMDD.json`
- **关键参数**：热门板块阈值≥3% | 换手率≥1% | MIN_CIRC_MV=30亿（V12.5修复） | 连续涨停排除
- **V12.7 环境感知**：读取 `regime_today.json` → BEAR_STRONG/PANIC直接返回空 + 读取 `sector_filter.json` 过滤避雷板块

---

## 十、yoga_state 全局状态

`yoga_state.py` 是系统的核心状态中枢，管理 `track/yoga_state.json`。

### 核心字段

```json
{
  "date": "20260328",
  "updated_at": "2026-03-28 08:21:00",
  "regime": {
    "score": 44,
    "regime_type": "OSCILLATION",
    "max_position": 0.2,
    "single_max": 0.1
  },
  "top10": [...],
  "positions": [...],
  "intel": {}
}
```

### 跨日机制（V12.1 修复）

Pipeline 在 T 日 23:10 写入 top10，Brain 在 T+1 日 09:26 读取，存在日期差。
`load()` 已修复：若今日 state 不存在但昨日 state 有 top10，自动保留候选池并标记 `_top10_from_prev_day`。

### 常用接口

```python
import yoga_state

# 读取状态
state = yoga_state.load()
top10 = yoga_state.get_top10()
regime = yoga_state.get_regime()

# 更新
yoga_state.update_top10(picks_list)
yoga_state.update_regime({"score": 55, "regime_type": "NEUTRAL"})
yoga_state.print_status()  # 打印格式化状态
```

---

## 十一、量化因子系统

### 11A — 因子回测研究系统（Factor Lab，按需运行）

#### 目录结构

```
/root/jaeger_base/factor_backtest/
├── __init__.py             包入口
├── alpha_factors.py        30基础Alpha因子表达式引擎（V13.5新增）
├── alpha_annotator.py      异常标注层（P5/P95极端值→自然语言，V13.5新增）
├── composite_factors.py    5复合因子检测引擎（V13.5新增）
├── factor_config.py        全局配置、因子列表定义
├── factor_data_fetcher.py  Tushare 数据下载与缓存
├── factor_engine.py        因子计算引擎（29个因子实现）
├── factor_backtester.py    IC/IR/胜率/分组回测
├── factor_analyzer.py      因子筛选、去冗余、组合构建
├── factor_report.py        Markdown 报告生成
├── run_factor_backtest.py  一键运行入口
├── data/                   本地数据缓存
└── reports/                历史回测报告
```

#### 常用命令

```bash
cd /root/jaeger_base/factor_backtest

# 使用缓存完整回测
python3 run_factor_backtest.py --skip-fetch --start 20251224 --end 20260327

# 先更新数据再回测
python3 run_factor_backtest.py --start 20251224 --end 20260327

# 单因子回测
python3 run_factor_backtest.py --skip-fetch --factor atr_pct
```

#### 因子分类（29个实现）

| 类型 | 因子 |
|---|---|
| **技术**（17个） | `macd_diff`, `macd_golden_cross`, `kdj_golden_cross`, `rsi_14`, `boll_position`, `ma5_above_ma20`, `ma_convergence`, `ma_trend_score`, `volume_ratio`, `price_volume_corr`, `atr_pct`, `close_change_5d`, `close_change_20d`, `high_from_peak`, `low_bounce`, `gap_up`, `consecutive_up` |
| **基本面**（6个） | `pe_ttm`, `pb`, `total_mv_log`, `circ_mv_log`, `turnover_rate`, `turnover_rate_5d` |
| **资金面**（2个） | `net_mf_amount`, `net_mf_pct` *(注：`margin_balance_change` 已注释，未实现)* |
| **情绪**（4个） | `limit_up_count`, `limit_down_count`, `up_pct_market`, `avg_turnover_market` *(情绪因子为截面常数，IC=N/A 属设计特性)* |

#### 最新回测结论（2026-03-27 实测）

> 区间：2025-12-24 ~ 2026-03-27（60个交易日，5497只股票）

**有效因子（8个，|IC|≥0.02 且 IR≥0.3）**：

| 排名 | 因子 | 方向 | 含义 |
|---|---|---|---|
| 1 | `atr_pct` | 低值优先 | 低波动股表现更好 |
| 2 | `turnover_rate` | 低值优先 | 低换手股表现更好 |
| 3 | `pb` | 低值优先 | 低估值（价值股）更好 |
| 4 | `high_from_peak` | 高值优先 | 接近前高弹性更强 |
| 5 | `low_bounce` | 低值优先 | 底部反弹少的反而更强 |
| 6 | `ma_convergence` | 低值优先 | 均线收敛（趋势明确）更好 |
| 7 | `price_volume_corr` | 低值优先 | 价量负相关（主力控盘）更好 |
| 8 | `volume_ratio` | 低值优先 | 低量比（无散户追捧）更好 |

**当前市场风格判断**：防御性/价值风格（2025Q4-2026Q1），MACD金叉/RSI 本期无效（震荡特征）。

**主策略适用建议**：回测结论作**候选股二次过滤参考**（低PB/低波动优先），样本不足 3 个月不调整主策略权重。

---

### 11B — Alpha 因子决策增强引擎（V13.5 新增，实时生产）

#### 概述

30 个 Alpha 因子基于 Pandas 表达式引擎实时计算（使用 180 天日K历史），仅在极端值（P5/P95 分位）时生成自然语言标注注入 Brain prompt，避免信息过载。

#### 30 基础因子

| 类别 | 因子（5/20/60日三档） | 含义 |
|------|----------------------|------|
| **线性回归** | `beta`, `rsqr`, `resi`, `beta_diverge` | 趋势斜率、趋势确定性、超买超卖偏离、长短趋势背离 |
| **量价相关** | `corr`, `cord` | 量价同步性、涨量跌缩健康度 |
| **涨跌统计** | `cntp`, `cntd`, `sumd` | 涨天占比、多空主导、动量强度 |
| **波动率** | `std`, `wvma` | 价格波动率、量价联合波动率 |
| **相对位置** | `rsv`, `rank` | 区间位置、价格排名 |

#### 5 复合因子

| 复合因子 | 触发条件 | bear修正 | 验证状态 |
|----------|---------|:--------:|:--------:|
| 🔄 **超卖反弹** | `resi ≤ P5` + `cord ≥ P95` | **-2** | ✅ 实证（新和成+10%） |
| 💀 **恐慌底部** | `resi ≤ P5` + `std ≥ P95` + `cntp ≤ P5` | -1 | ⏳ 待验证 |
| 🚀 **趋势加速** | `beta ≥ P95` + `rsqr ≥ P90` + `cntp ≥ P90` | 0（仅提示） | ⏳ 待验证 |
| ⚠️ **量价顶背离** | `beta ≥ P90` + `corr/cord ≤ P10` | +1 | ⏳ 待验证 |
| 🔋 **缩量蓄力** | `std ≤ P10` + `wvma ≤ P10` + `rsv` 居中 | -1 | ⏳ 待验证 |

#### 数据流架构

```
Brain 拉取 180 天日K
    ↓
alpha_factors.compute_alpha_factors() → 30 因子矩阵
    ↓
alpha_annotator.annotate() → P5/P95 异常标注（自然语言）
    ↓                         ┌── evolution_rules.json 胜率注入
composite_factors.detect() → 复合因子检测 + bear_adj 修正建议
    ↓
注入 Brain prompt extras['alpha_warning'] → AI 可见（含胜率）
    ↓
[V13.5-B] bear_score 修正（复合因子优先，基础因子兜底）
    ↓
[V13.5-C] 进化规则自动修正（命中≥2条高频规则时生效）
    ↓
[V13.5-D] 组合层风控（BUY数量>3提醒 + 板块集中度检查）
    ↓
[P2] 红蓝对抗强制执行（最终 bear_score 参与校验）
```

#### 手动测试

```bash
cd /root/jaeger_base

# 测试单股因子标注
python3 -c "
from factor_backtest.alpha_annotator import get_alpha_annotation
import tushare as ts, json
cfg = json.load(open('config.json'))
ts.set_token(cfg['tushare_token'])
pro = ts.pro_api(cfg['tushare_token'])
pro._DataApi__http_url = 'http://lianghua.nanyangqiankun.top'
df = pro.daily(ts_code='002001.SZ',start_date='20250901',end_date='20260407')
df = df.sort_values('trade_date')
print(get_alpha_annotation('002001.SZ', df))
"
```

---

### 11C — 自进化引擎（V13.5 新增）

#### 概述

每天 19:40 自动运行（信号追踪之后），扫描近 14 天信号追踪数据，提取 WRONG_REJECT / MISSED_OPPORTUNITY 案例，回测其 Alpha 因子特征，挖掘共性 → 生成动态修正规则 → 下次 Brain 自动加载。

#### 自进化闭环（已打通全链路 ✅）

```
Brain 决策 → 信号追踪验证(19:35) → 发现误判
                                      ↓
              自进化引擎(19:40) ← 扫描 WRONG/MISSED
                  ↓
         Alpha 因子回测每个误判案例
                  ↓
         统计因子出现频率 → 发现共性
                  ↓
         生成 evolution_rules.json
                  ↓
         Brain 自动加载规则 ← get_evolution_bear_adjustment()
           ├─ bear_score 修正（V13.5-C，命中≥2条规则时-1~-2）
           └─ 胜率注入标注文本（AI可见: "历史误判共性: 5/8命中, 胜率62%"）

[V16.0 扩展]
         信号追踪(19:35) <- 新增 track_hunter_signals()
           |- 盘中猎手信号 -> 次日涨跌 -> WIN/LOSS/FLAT -> 胜率
           '- 风控告警 -> 次日走势 -> VALID/FALSE_ALARM -> 准确率
                  |
         进化引擎(19:40) <- hunter_stats + risk_stats
           |- 猎手胜率追踪 -> 动态调整L1/L2/L3阈值
           '- 风控准确率 -> 动态调整告警灵敏度
```

#### 首次进化发现（2026-04-07）

| 高频因子 | 方向 | 在误判案例中命中率 | 含义 |
|----------|:----:|:-----------------:|------|
| `beta_20` | 偏低 | **62%** | 20日下行趋势 → 但后续反弹 |
| `resi_60` | 偏低 | **62%** | 60日长期超卖 → 均值回归 |
| `cntp_20` | 偏低 | **50%** | 20日几乎全跌 → 极端超卖 |
| `cntd_20` | 偏低 | **50%** | 20日空头主导 → 物极必反 |
| `cord_5` | 偏高 | **38%** | 涨量跌缩 → 主力吸筹 |

> **校准汇总**：324 条信号，正确 115，误判 15，准确率 **88.5%**

#### 输出文件

| 文件 | 位置 | 说明 |
|------|------|------|
| `evolution_rules.json` | `track/` | 自动生成的修正规则（Brain 运行时读取） |
| `evolution_report_YYYYMMDD.txt` | `output/` | 人类可读的进化报告 |

#### 手动运行

```bash
# 常规运行（扫描14天）
python3 yoga_evolution.py --lookback 14

# 通过调度器运行
python3 yoga_scheduler.py run intel.evolution
```

---

### 11D — 信号追踪反馈闭环（V13.5 方案A）

#### 概述

自动读取最近一期信号追踪校准数据，将 WRONG_REJECT 历史提炼为自然语言提醒，注入 Brain prompt。AI 在做下一次决策时会看到类似：

```
⚠️ 历史误判提醒: 近5天有3次REJECT后大涨≥5%的案例(新和成(+10.22%))。
请注意识别「极端超卖后反弹」模式——当resi因子触及P5超卖区间且cord因子显示吸筹特征时，不宜简单REJECT。
```

#### Bear Score 四层修正链

```
AI 返回 bear_score
    ↓
[V13.5-B] 复合因子检测 → 超卖反弹(-2) / 恐慌底部(-1) / 量价背离(+1)
    ↓ （兜底）基础因子超卖检测 → 超卖(-1) / 超卖+吸筹(-2)
    ↓
[V13.5-C] 进化规则自动修正 → 读取 evolution_rules.json → 命中≥2条高频规则 → bear-1~-2
    ↓ （仅当复合因子和基础因子均未修正时生效，防止重复修正）
    ↓
[V13.5-D] 组合层风控 →
    • BUY 数量提醒: >3只时警告精选、分散建仓
    • 板块集中度检查: 同板块≥2只BUY时提示集中度风险
    ↓
[P2] 红蓝对抗强制执行 → bear≥9 强制REJECT / bear≥7 降级WATCH
```

**进化规则修正逻辑** (`get_evolution_bear_adjustment()`):

1. 读取 `track/evolution_rules.json` 中的自动生成规则
2. 仅信任 **命中率≥40% + 频次≥3** 的高频规则
3. 匹配 `alpha_warning` 中的因子方向（偏低/偏高）
4. 至少命中 **2条** 规则才生效（防单因子噪音），上限 `-2`
5. 日志标记 `🧬 [V13.5-C]`，便于追踪

**胜率注入**：当 evolution_rules 存在命中因子时，标注文本自动追加历史胜率：

```
📈 beta_20=-0.005 → 20日下行趋势（极端偏低）（历史误判共性: 5/8案例命中, 胜率62%）
📈 resi_60=-0.03 → 60日长期超卖（极端偏低）（历史误判共性: 5/8案例命中, 胜率62%）
```

实际效果（2026-04-07 晚场）：

| 股票 | AI原始bear | Alpha修正后 | 说明 |
|------|:---------:|:----------:|------|
| 宁德时代 | 8 | **7** | 超卖修正-1，脱离强制REJECT线 |
| 北陆药业 | 9 | **8** | 超卖修正-1 |
| 璞泰来 | 7 | **6** | 超卖修正-1，BUY不再被降级 |
| 明阳智能 | 10 | **8** | 超卖+吸筹修正-2 |
| 德业股份 | 8 | **7** | 超卖修正-1 |

---

## 十二、股票池过滤规则

```python
UNIVERSE_FILTER = {
    "exclude_st": True,         # 排除 ST/*ST
    "exclude_new": True,        # 排除上市不满60天新股
    "exclude_bse": True,        # 排除北交所（8开头/BJ结尾）
    "min_amount": 500,          # 日均成交额 >= 500万元
    "min_close": 2.0,           # 股价 >= 2元
    "new_days_threshold": 60,   # 上市天数门槛
}
```

### Pipeline 评分调整链（V12.5 修正）

评分调整按以下顺序执行（**先加分再降权，确保降权效果不被稀释**）：

| 顺序 | 调整函数 | 数据源 | 规则 |
|---|---|---|---|
| ① | `apply_sector_heat_bonus` | `sector_rotation_YYYYMMDD.json` | 热门Top15: +涨幅×2(上限+6)；冷门Bottom10: -1.5 |
| ② | `apply_sentry_boost` | `watchlist_triggers.json` | 蓄能活跃票: +3.0 |
| ③ | `apply_theme_penalty` | `sector_filter.json` | 避免板块: ×0.7；隔夜风险>3: 再×0.8 |
| ④ | `apply_sentiment_penalty` | `news_sentiment_YYYYMMDD.json` | score<-5: ×0.8；<-3: ×0.9；>5: +1.5 |
| ⑤ | `apply_narrative_adjustment` | `narrative_YYYYMMDD.json` | 假主线: ×0.6；真主线: +2.0；脆弱逻辑: ×0.85；无主线: ×0.9 |
| ⑥ | `apply_narrative_prediction_bonus` | `prediction_confirmed_YYYYMMDD.json` | [V14.0+V14.1] CONFIRMED板块: +1.5~5(按信心)；REJECTED: 不加分 |
| ⭐⑦ | `apply_kaipanla_boost` | `kaipanla_client` 实时/缓存 | [V16.0+V17.0] kpl_score独立评分(0~100): 红球净入(0~40)+主动买(0~30)+涨停池(0~15)+板块净入(0~15)。**V17.0: 23:10执行时增加缓存文件兜底(redball_*_YYYYMMDD.json)** |

**最终排序分** = `inst_score * 0.45 + factor_score * 0.25 + kpl_score * 0.15 + narrative_bonus * 3.0`

**min_score = 0**：负分候选直接淘汰（V12.5 修复，原为-100无门槛）

### 持仓股风控标记（V12.5 新增）

持仓股不做评分降权（已持有），但会标记风控 flag：

- 持仓在避免板块 → ⚠️ 标记（推送中可见）
- 联动利空持仓 → `linkage_warning` 字段注入 Brain

---

## 十三、Watchdog — Top10 候选股盘中进场监控

`jaeger_watchdog.py` 新增于 2026-03-28，每次 tick（每30分钟）自动扫描 top10 候选股，发现进场机会或风险立即推送企微。

### 信号类型

| 信号 | 图标 | 触发条件 | 频率 |
|---|---|---|---|
| 进场信号 | 🚨 | 当前价在 entry_zone 内 + 当日最低触及 entry_zone 下沿 ± 0.5% + 从低点反弹 ≥ 0.5% | 每只每日1次 |
| 放弃信号 | ⚠️ | 当前价跌破 entry_zone 下沿超过 1%（趋势更弱，本轮放弃）| 每只每日1次 |
| 逻辑失效 | ⚡ | DeepSeek 判断昨晚选股逻辑被今日新消息 Falsified（V12.2新增）| **每日仅首tick** |
| 逻辑削弱 | ⚠️ | DeepSeek 判断逻辑 Weakened（仍可关注但需谨慎）（V12.2新增）| **每日仅首tick** |
| ⭐L2大单扫货 | 🔴 | 近20笔L2大单中≥**12笔为买入**（主力连续扫货）（V15.0新增）| 每次tick检测 |
| ⭐L2大单出逃 | 🟡 | 近20笔L2大单中≥**12笔为卖出**（主力持续出货）（V15.0新增）| 每次tick检测 |
| ⭐盘中雷达 | 📡 | 候选股出现在KPL盘中雷达中（封涨大减/炒板等）（V15.0新增）| 每次tick检测 |

### LiveRisk 实时风控盾（V16.0+V17.0）

`jaeger_live_risk.py` 每30分钟执行一次（集成在 `hunter-tick` 中），对持仓+观察池进行实时风控。

**V17.0 健康度评估（替代旧的L2方向误判逻辑）**：

| 维度 | 分值范围 | 数据源 | 说明 |
|------|:--------:|--------|------|
| 红球净额方向 | 0~40 | `get_red_ball()` ZJB+ZJS | 净流入>5亿=40, >0=25, 小额流出=10, 大额流出=0 |
| 主动买占比 | 0~30 | `get_red_ball()` activeBuy | >60%=30, >50%=20, <50%=5 |
| 趋势斜率 | 0~30 | `get_red_ball()` trend | 尾部流入=30, 流出减缓=20, 持续流出=5 |

**信号阈值体系**：

| 健康度 | 信号 | 动作 | 推送级别 |
|--------|------|------|:-------:|
| 80~100 | 🟢 STRONG | 可加仓 | 不推送 |
| 60~79 | 🟡 HOLD | 继续持有 | 不推送 |
| 40~59 | 🟠 CAUTION | 收紧止损 | 不推送 |
| 20~39 | 🔴 REDUCE | 减仓至半仓 | 🚨 RED告警推送 |
| 0~19 | ⛔ EXIT | 立即止损 | 🚨 RED紧急推送 |

> ℹ️ **V17.0 Bug修复说明**：V16.0原版LiveRisk的L2大单方向判断有误——字段0实际是金额级别(30万/50万/100万/300万/1000万)而非买卖方向。V17.0改为基于红球数据的健康度评估，利用 `ActiveSell/PassiveSell/ZJB/ZJS/trend` 等字段精准判断资金流向。

### 防重复机制

每只股票每种信号**当日只推送一次**，记录在 `track/watchdog_fired_YYYYMMDD.json`。

### 推送格式示例

```
🚨 进场信号 | 贵州茅台(600519.SH)

📍 当前价: 1416.00 元
🎯 进场区间: 1410.00 ~ 1430.00
🛡️ 止损: 1380.00 元
🎯 目标: 1480.00 元
📊 五理论: 0看多/4中性/1看空
💡 AI判断: WATCH（AI昨晚）
⭐ 综合评分: 88.5

盈亏比: 1:1.8 | 触发: 10:30
```

### 手动触发（测试）

```bash
cd /root/jaeger_base && python3 jaeger_watchdog.py
# 非交易日 top10 为空会直接跳过，不推送
```

### 调度集成

已集成至 `yoga_engine_trade.py` 的 `run_intraday_tick()` 末尾，每30分钟由调度器自动触发，**不影响原有 health_check 和 resonance 流程**（异常时仅打印日志，不中断）。

信号追踪（V12.2新增）在每日首次 tick 时自动执行，调用 `jaeger_signal_tracker.py` 判断昨晚选股逻辑是否因今日新消息失效。

---

## 十三B、舆情情感分析 — DeepEar 集成（V12.2新增）

### 概述

`jaeger_news_sentiment.py` 基于开源 [DeepEar](https://github.com/HKUSTDial/DeepEar) 框架理念，在 Brain 夜间决策前为每只 Top10 候选股采集相关新闻并进行 LLM 情感评分。

### 数据流

```
NewsNow API（cls财联社 + xueqiu雪球）
    ↓ 40条热点新闻
按股票名匹配 → 每只0~5条相关新闻
    ↓
Qwen-Max 情感分析 → {score: -1~1, label, summary}
    ↓
注入 Brain prompt extras['news_sentiment_text']
    ↓
保存 track/news_sentiment_YYYYMMDD.json
```

### 情感评分标准

| 范围 | 标签 | 含义 |
|---|---|---|
| 0.1 ~ 1.0 | positive (偏正面) | 利好消息、业绩增长、政策支持 |
| -0.1 ~ 0.1 | neutral (中性) | 中性报道、无明确方向 |
| -1.0 ~ -0.1 | negative (偏负面) | 利空消息、业绩下滑、监管处罚 |

### 手动测试

```bash
# 采集新闻测试（不调用LLM）
cd /root/jaeger_base && python3 jaeger_news_sentiment.py

# 完整测试（含LLM情感分析）
python3 jaeger_news_sentiment.py --test

# 查看最新舆情结果
cat track/news_sentiment_$(date +%Y%m%d).json | python3 -m json.tool
```

---

## 十三C、信号逻辑追踪 — DeepEar 集成（V12.2新增）

### 概述

`jaeger_signal_tracker.py` 在每日首次盘中 tick 时，用 DeepSeek-R1 判断昨晚 Brain 的选股逻辑是否因今日新消息而失效。

### 信号演变分类

| 状态 | 含义 | 动作 |
|---|---|---|
| Strengthened | 新消息支持/加强了原有逻辑 | 无推送（利好确认）|
| Unchanged | 新消息无明显影响 | 无推送 |
| Weakened | 新消息部分削弱了原有逻辑 | ⚠️ 推送提醒谨慎 |
| Falsified | 新消息直接否定/推翻了原有逻辑 | ⚡ 推送建议放弃 |

### 推送格式示例

```
⚡ 逻辑失效 | 1只信号被推翻

以下候选股昨晚的选股逻辑已被今日新消息否定:

⚡ 平安银行(000001.SZ)
   理由: 大股东减持和监管罚单削弱资金流入及看多趋势

建议: 这些票即使到了进场区间也不要轻易进场
触发: 10:00
```

### 执行频率

**每日仅在首次 tick 执行一次**（通常 10:00），通过 `watchdog_fired_YYYYMMDD.json` 中的 `logic_checked` 键防重复。

### 手动测试

```bash
# 仅测试新闻采集
python3 jaeger_signal_tracker.py
```

---

## 十四、Transport 工具（单股全量数据导出）

```bash
cd /root/jaeger_base
python3 jaeger_transport_csv.py 300265      # 6位代码
python3 jaeger_transport_csv.py 600519.SH  # 带后缀代码
# 输出：/root/jaeger_base/output/transport/<CODE>_<DATE>.tar.gz

# 下载到本地
scp tencent:/root/jaeger_base/output/transport/300265_20260327.tar.gz ~/Downloads/
```

导出内容：日K/基本面/资金流/财务报表/融资融券/龙虎榜/股东/质押等 15 个 CSV。

---

## 十五、常用运维命令

```bash
# ─── 进程检查（三大守护进程各应只有1个PID）───
pgrep -fa yoga_scheduler          # 调度器
pgrep -fa relay_server            # 数据网关
pgrep -fa jaeger_sentinel         # 哨兵进程

# ─── 服务管理（统一用 systemd）───
systemctl status yoga-scheduler   # 调度器状态
systemctl restart yoga-scheduler  # 重启调度器（改配后必须）
systemctl status jaeger-relay     # Relay 状态
systemctl restart jaeger-relay    # 重启 Relay
curl -s http://127.0.0.1:5088/health  # Relay 健康检查

# ─── 系统巡检（含推送企微）───
cd /root/jaeger_base && python3 yoga_engine_intel.py doctor

# ─── 一键恢复（V13.0c 新增）───
# 基准：2026-04-01 全链路验证通过的正常状态
# 6层诊断：配置→核心文件→服务进程→数据源→Track文件→硬编码扫描
python3 /root/jaeger_base/yoga_recovery.py --check  # 仅诊断，不修改
python3 /root/jaeger_base/yoga_recovery.py           # 诊断 + 自动修复 + 推送报告
python3 /root/jaeger_base/yoga_recovery.py --force   # 强制重启所有服务

# ─── 查看今日状态 ───
python3 /root/jaeger_base/yoga_scheduler.py status

# ─── 查看选股结果 ───
python3 -c "
import json,glob
f = sorted(glob.glob('/root/jaeger_base/track/pipeline_report_*.json'))[-1]
d = json.load(open(f))
print(f'报告: {f}')
for p in d.get('top_picks',[]):
    print(f'  {p[\"name\"]} {p[\"ts_code\"]} score={p[\"inst_score\"]} src={p[\"source\"]}')
"

# ─── 手动触发各管线（不等调度自动运行）───
cd /root/jaeger_base
python3 yoga_scheduler.py run intel.doctor       # 系统巡检
python3 yoga_scheduler.py run select.pipeline    # 选股管线
python3 yoga_scheduler.py run select.brain-eve   # AI 夜间决策
python3 yoga_scheduler.py run select.strategy-s1 # S1 趋势骑手
python3 yoga_scheduler.py run intel.volatility   # GARCH 波动率
python3 yoga_scheduler.py run intel.finbert      # FinBERT 情绪
python3 yoga_scheduler.py run intel.signal-track # 信号追踪

# ─── V14.1 消息驱动+龙头追踪 ───
python3 jaeger_news_predictor.py                   # 消息预判（手动触发）
python3 jaeger_narrative_tracker.py confirm         # 竞价叙事确认
python3 jaeger_narrative_tracker.py scan            # 盘中龙头扫描
python3 jaeger_narrative_tracker.py nextday         # 次日确认
python3 yoga_scheduler.py run intel.daily-report # 研报生成

# ─── V14.4 叙事选股 ───
python3 jaeger_narrative_miner.py                   # S8 叙事选股（手动）
python3 jaeger_narrative_miner.py --date=20260411   # 指定日期
python3 yoga_engine_intel.py narrative-mine          # 通过引擎入口

# ─── V15.0 开盘啦(KPL) ───
python3 kaipanla_client.py                            # KPL客户端自测（15个API）
python3 kaipanla_collector.py                         # 手动运行采集守护
python3 yoga_scheduler.py run intel.kpl-auction-warmup  # KPL竞价预热
python3 yoga_scheduler.py run intel.kpl-auction-snapshot # KPL竞价快照
python3 yoga_scheduler.py run intel.kpl-collector-start  # KPL采集启动
python3 yoga_scheduler.py run intel.kpl-collector-stop   # KPL采集汇总
# 查看KPL缓存数据
ls -lt /root/jaeger_base/track/kaipanla/
cat /root/jaeger_base/logs/kpl_collector.log | tail -50

# ─── V17.0 竞价裁决 ───
python3 kpl_auction_judge.py                           # 手动运行竞价裁决
python3 yoga_scheduler.py run intel.kpl-auction-judge   # 通过调度器运行
# 查看竞价裁决结果
cat /root/jaeger_base/track/auction_judge_$(date +%Y%m%d).json | python3 -m json.tool
# 查看LiveRisk风控告警
cat /root/jaeger_base/track/live_risk/alerts_$(date +%Y%m%d).json | python3 -m json.tool

# ─── 日志查看 ───
tail -100 /root/jaeger_base/logs/scheduler.log
ls -lt /root/jaeger_base/logs/ | head -10

# ─── 查看今日研报 ───
cat /root/jaeger_base/reports/daily_report_$(date +%Y%m%d).md
```

---

## 十六、变更日志与已知问题

### V17.0 开盘啦深度融合（2026-04-13 20:21 部署）

**核心升级**：将开盘啦（KPL）数据从「采集了但用不好」进化为「深度融合到决策每一环」。修复6个P0级Bug，新建竞价裁决模块，LiveRisk从L2误判升级为红球健康度精准评估。

**问题背景**：V15.0/V16.0虽然接入了KPL 15个API，但深度审计发现数据注入存在严重的「静默失败」——Brain的KPL注入因`except:pass`和`ts_code`字段缺失完全失效，LiveRisk的L2大单方向判断因字段含义误读产生误报，系统在竞价阶段缺乏决策能力。

**P0 Bug修复（6处）**：

| # | 文件 | 问题 | 修复 |
|:-:|------|------|------|
| 1 | `jaeger_narrative_tracker.py` | `sorted_codes`变量作用域错误 | 增加`and high_open_stocks`守卫 |
| 2 | `yoga_brain_v3.py` | 个股KPL注入`except:pass`静默吞掉错误 | 改为`except Exception as _ke`打印日志 |
| 3 | `yoga_brain_v3.py` | 市场级KPL注入同样静默失败 | 同上 |
| 4 | `yoga_brain_v3.py` | `extras`字典缺少`ts_code`字段，KPL无法获取股票代码 | 新增`'ts_code': ts_code` |
| 5 | `jaeger_live_risk.py` | L2大单字段0是金额级别(30万/50万等)而非买卖方向，导致方向判断全部误报 | 替换为红球健康度评估（ZJB/ZJS/activeBuy/trend） |
| 6 | `stock_pipeline.py` | 23:10执行时KPL红球API缓存已过期返回空 | 增加`redball_*_YYYYMMDD.json`磁盘缓存文件兜底 |

**新增功能**：

| 功能 | 文件 | 说明 |
|------|------|------|
| 🎯 竞价裁决 | `kpl_auction_judge.py`（新建） | 09:27执行：对Top10+持仓做竞价强度评分(0~100)，推送"今日作战清单" |
| 🩺 红球健康度 | `jaeger_live_risk.py`（改造） | 红球净额(0~40)+主动买(0~30)+趋势斜率(0~30)=健康度(0~100)，<20=⛔EXIT，<40=🔴REDUCE |

**竞价裁决评分维度（4维100分制）**：

| 维度 | 满分 | 数据来源 | 评估逻辑 |
|------|:----:|----------|----------|
| 竞价笔数 | 30 | `get_auction_bid()` len(bid) | ≥100笔=30, ≥60=20, ≥30=10, <30=0 |
| 价格趋势 | 25 | bid列表早晚对比 | 尾部拉升=25, 走强=15, ⚠️尾部砸盘=0 |
| 开盘价 | 25 | openpx vs preclose | 高开≥3%=25, ≥1%=15, 平开=10, 低开=0 |
| 量能趋势 | 20 | bid累计量变化 | 量能加速=20, 平稳=10, 萎缩=5 |

**判定标准**：≥70分✅可操作 | 50~69分👀观望 | <50分❌放弃

**调度新增**：1个V17.0任务（09:27竞价裁决），总计89个任务

**KPL数据流升级（V15.0→V17.0）**：

```
09:15 KPL预热（health_check）
  ↓
09:25 KPL竞价快照（top10逐笔数据）→ 叙事确认增强
  ↓
09:26 Brain早盘 → ⭐V17.0: KPL红球+竞价正确注入（修复ts_code+except日志）
  ↓
⭐09:27 竞价裁决 → "今日作战清单"推送（✅可操作/👀观望/❌放弃）
  ↓
09:30~14:57 采集守护运行中
  ├─ 每5min: 市场快照
  ├─ 每10min: Top5 L2大单
  └─ 每30min: ⭐V17.0 LiveRisk红球健康度评估（替代L2方向误判）
  ↓
15:05 采集汇总 → daily_summary.json + 红球缓存文件
  ↓
23:10 Pipeline（⭐V17.0: kpl_score从缓存文件兜底，23:10也能读红球数据）
  ↓
23:30 Brain夜间（⭐V17.0: KPL上下文正确注入）
```

**首次烟雾测试（2026-04-13 20:21）**：

| 标的 | 竞价分 | 判定 | 备注 |
|------|:------:|------|------|
| 明阳智能 | 85 | ✅可操作 | 量能加速+高开 |
| 招商南油 | 75 | ✅可操作 | 竞价笔数高 |
| 中国银行 | 70 | ✅可操作 | 价格平稳 |
| 工业富联 | 60 | 👀观望 | 红球净出10亿 |
| 宁波东力 | 40 | ❌放弃 | 竞价笔数低+尾部砸盘 |
| 通光线缆(持仓) | 50 | 👀观望 | 量能一般 |

**验证**：33/33测试通过，烟雾测试推送成功，调度注册确认。

---

### V16.0 盘中实时决策引擎（2026-04-12 22:50 正式发布）

**核心升级**：构建三大盘中引擎 — 盘中热点猎手（L1板块发现→L2个股筛选→L3回踩等待）+ 实时风控盾（个股L2/板块sector/市场mood三层）+ 动态战场（回踩确认自动替换Top10最弱REJECT票），将YOGA从「盘后批处理+盘中被动看」进化为「盘中主动狩猎+实时风控」。

**关键设计决策**：
- 回踩确认后**自动加入Top10**（替换最弱REJECT票，BUY票不可替换，最多2只/日，14:00冻结）
- 风控只做**出场提醒推送**，不做自动交易指令
- KPL API 调用间隔 200ms，先观察一周是否触发频率限制

**新增文件**：
- `jaeger_intraday_hunter.py` — 盘中热点猎手（三层漏斗：L1发现→L2筛选→L3回踩等待）
- `jaeger_live_risk.py` — 实时风控盾（三层：个股大单出逃/板块溃败/市场变脸）
- `track/intraday_hunter/` — 猎手数据（discoveries/pullback_pool/signals/review）
- `track/live_risk/` — 风控数据（alerts/mood_snapshots/sector_drift）

**Pipeline评分改革**：
- KPL数据从 V15.0 的 +1~+2 微调 → V16.0 独立评分维度 kpl_score (0~100)
- 排序公式：`inst*0.45 + factor*0.25 + kpl*0.15 + narrative*3.0`（KPL占15%权重）
- kpl_score = 红球净流入(0~40) + 主动买占比(0~30) + 涨停池(0~15) + 板块净流入(0~15)

**调度新增**：15个V16.0任务（7个hunter-cycle + 7个hunter-tick + 1个hunter-review），总计88个任务

**KPL 15接口利用率**：从V15.0约6~7个高频使用 → V16.0全部15个接口均有盘中消费者

**进化闭环升级**：
- `jaeger_signal_tracker.py` 新增 `track_hunter_signals()` — 追踪猎手信号次日表现(WIN/LOSS/FLAT)，每日19:35自动计算胜率
- `jaeger_signal_tracker.py` 新增 `track_risk_alerts()` — 验证风控告警有效性(VALID/FALSE_ALARM)，防止狼来了
- `yoga_evolution.py` V13.5 -> V16.0 — 主函数注入猎手+风控追踪，输出hunter_stats和risk_stats

---

### V16.0.1 Hotfix（2026-04-13 12:45 部署）

**修复背景**：V16.0 发布后运行一上午，发现多个集成问题导致 KPL 采集链、消息雷达、叙事引擎异常。

**修复清单**：

| # | 级别 | 问题 | 文件 | 修复方式 |
|:-:|:----:|------|------|----------|
| 1 | P1 | KPL collector 函数名不匹配（3处） | `kaipanla_collector.py` | 文件末尾添加函数别名：`run_auction_snapshot = collect_auction_snapshot`、`start_collector = run_collector`、新增 `stop_collector()` 函数 |
| 2 | P1 | `_KW_OPT_AVAILABLE` 变量未定义 | `jaeger_news_radar.py` | 第47行后添加 `try/except` 导入 `jaeger_keyword_optimizer`，设置 `_KW_OPT_AVAILABLE` 标志 |
| 3 | P1 | `top_lines` 变量未绑定 | `jaeger_narrative_engine.py` | 第639行（`# 2. 板块轮动` 之后）添加 `top_lines = []` 默认初始化 |
| 4 | P0→自愈 | `jaeger_news_predictor.py` SyntaxError 导致 Brain 导入失败 | `jaeger_news_predictor.py` | 排查时已自愈（`.pyc` 缓存问题），清理 `__pycache__` 确认 |

**受影响的调度任务恢复情况**：
- ✅ `intel.feed`（Feed编译）— BUG-1/2 级联导致失败，现已恢复
- ✅ `intel.overnight-news`（隔夜新闻）— 同上
- ✅ `intel.daily-report`（每日投研报告）— 同上
- ✅ `kpl-auction-snapshot`（KPL竞价快照）— BUG-3 修复
- ✅ `kpl-collector-start`（KPL采集守护）— BUG-3 修复
- ✅ `kpl-collector-stop`（KPL采集汇总）— BUG-3 修复
- ✅ `intel.news`（消息雷达）— BUG-4 修复
- ✅ `select.narrative`（叙事引擎）— BUG-5 修复

**验证通过**：调度器已重启（PID=830301），KPL 15接口自测全部通过，`__pycache__` 已清理。

---

### V16.0.2 Hotfix（2026-04-13 17:18 部署）

**修复背景**：V16.0.1 中午修复后，下午盘中系统稳定运行（13:00~15:00 零 ERROR），但通过日志深度审计发现 2 个隐藏 Bug。这两个 Bug 均被 try/except 静默吞掉，不影响主流程，但导致对应功能完全失效。

**下午运行总体评估**：
- ✅ Scheduler 下午调度 20+ 个任务，**零 ERROR、零超时、零重试失败**
- ✅ 核心管线全链路跑通：Brain 决策 → 选股 → 信号跟踪 → 哨兵盯盘 → 风控 → 尾盘猎手 → 盘后新闻
- ✅ V16.0.1 修复的 5 个 Bug 全部确认不再复现
- ⚠️ 以下 2 个新 Bug 属隐蔽变量引用错误，之前被错误地静默降级

**修复清单**：

| # | 级别 | 问题 | 文件 | 修复方式 |
|:-:|:----:|------|------|----------|
| 1 | P1 | `result` 变量未定义，消息预判数据无法注入输出 | `jaeger_overnight_news.py:590` | `result['prediction']` → `output['prediction']`（函数内返回变量名为 `output`） |
| 2 | P1 | `sorted_codes` 变量从未赋值，KPL 竞价逐笔增强完全失效 | `jaeger_narrative_tracker.py:311` | 在第311行前添加 `sorted_codes = [s["code"] for s in sorted(high_open_stocks, key=lambda x: x.get("pct", 0), reverse=True)]` |

**Bug详情**：

**BUG N1 — `jaeger_overnight_news.py` result→output**

`run_overnight_news()` 函数中，数据保存变量名为 `output`（第524行赋值），但消息预判注入点（第590行）错误引用了 `result`：
```python
# 第590行（修复前）
result['prediction'] = pred_result   # ❌ NameError
# 第590行（修复后）
output['prediction'] = pred_result   # ✅
```
影响：`jaeger_news_predictor.run_prediction()` 成功执行（日志可见 `🔮 消息预判完成: 10条叙事线`），但预判结果无法嵌入 `overnight_news_YYYYMMDD.json` 输出，下游 Brain 决策缺失消息预判上下文。每次调用必触发，被 except 静默吞掉。

**BUG N2 — `jaeger_narrative_tracker.py` sorted_codes 未定义**

`confirm_predictions()` 函数中，V15.0 KPL竞价数据增强代码块引用 `sorted_codes[:3]` 获取板块内 top3 高开股的竞价逐笔，但该变量从未被赋值（grep 整个文件仅第311行引用，无赋值）。
```python
# 第311行（修复前）
for _sc in sorted_codes[:3]:   # ❌ NameError: sorted_codes 从未定义

# 第310~311行（修复后）
sorted_codes = [s["code"] for s in sorted(high_open_stocks, key=lambda x: x.get("pct", 0), reverse=True)]
for _sc in sorted_codes[:3]:   # ✅ 按涨幅降序取 top3 高开股代码
```
影响：竞价确认时 KPL 竞价逐笔数据增强完全失效（V15.0 P3 功能），叙事评分缺失 `KPL竞价N笔` 加分项。09:25 触发 5 次，每个叙事板块各 1 次。被 try/except 静默吞掉。

**验证通过**：两个文件 `py_compile` 语法检查通过 + 模块导入成功。无需重启 scheduler，明日自动生效（首次验证点：00:00 `overnight-news` + 09:25 `narrative-confirm`）。

**设计观察**：
- 盘中猎手 L1 全天 8 轮扫描 `found: 0`（大盘评分 58/100，上证仅 +0.01%），需持续观察异动阈值是否偏严
- `intraday_hunter/` 目录仅有 `discoveries` 文件，`pullback_pool`/`signals` 因 L1 无发现而不产出（正常行为）
- 尾盘 S6 猎手正常产出候选（通达股份、大东南），说明非 KPL 链路的选股正常

---

### V15.0 开盘啦实时数据整合（2026-04-12 21:50 正式发布）

**核心升级**：将开盘啦APP（KPL）15个实时数据接口全面整合到YOGA系统六大核心模块，实现从「收盘后数据决策」到「盘中实时数据驱动」的关键跨越。

#### 新增文件

| 文件 | 说明 |
|------|------|
| `kaipanla_client.py` | 统一数据客户端（15个API，三域名路由，Token健康监测，磁盘缓存） |
| `kaipanla_collector.py` | 盘中数据采集守护（09:30~15:00，每5min市场快照+每10min L2大单）。V16.0.1补丁：添加 `run_auction_snapshot`/`start_collector`/`stop_collector` 函数别名兼容engine调用 |
| `deploy_kpl_patches.py` | 一键部署补丁脚本（Phase 2~6 六模块批量改造） |

#### 六模块注入

| Phase | 模块 | 注入内容 | 升级效果 |
|:-----:|------|----------|----------|
| P2 | `jaeger_emotion_phase.py` | KPL封板率/涨停跌停数实时覆盖 | 情绪判断从T+1延迟→实时 |
| P3 | `jaeger_narrative_tracker.py` | KPL竞价逐笔（top3高开股） | 竞价确认精度提升，笔数≥20加5分 |
| P4 | `yoga_brain_v3.py` | 红球大单摘要+竞价摘要+市场级情绪+盘中雷达 | AI决策可见分时级主力行为 |
| P5 | `jaeger_watchdog.py` | L2大单扫货/出逃（≥12/20笔）+盘中雷达异动 | 新增3类盘中信号 |
| P6a | `stock_pipeline.py` | 红球大单净流入+2/主动买>70%+1.5/涨停池+1 | 选股评分第⑦层调整 |
| P6b | `kaipanla_collector.py` | 采集守护（市场快照+L2大单+竞价快照+日终汇总） | 全天数据持续积累 |

#### 调度新增（4个任务）

| 时间 | 任务ID | 说明 | 超时 |
|:----:|--------|------|:----:|
| 09:15 | `intel.kpl-auction-warmup` | KPL竞价预热+健康检查 | 60s |
| 09:25 | `intel.kpl-auction-snapshot` | Top10竞价逐笔快照 | 120s |
| 09:30 | `intel.kpl-collector-start` | 采集守护启动（后台进程） | 60s |
| 15:05 | `intel.kpl-collector-stop` | 采集汇总+daily_summary | 120s |

#### 15个API接口清单

| # | 接口 | 描述 | 域名 | 注入目标 |
|:-:|------|------|------|----------|
| 1 | `get_market_sentiment()` | 涨跌家数/涨停跌停 | 实时 | 情绪引擎 |
| 2 | `get_sentiment_history(N)` | N日情绪历史 | 历史 | 情绪引擎 |
| 3 | `get_limit_up_pool()` | 涨停池详情 | L2 | Pipeline |
| 4 | `get_break_rate()` | 实时破板率/封板率 | L2沪 | 情绪引擎 |
| 5 | `get_break_rate_history(N)` | N日破板率历史 | 历史 | 情绪引擎 |
| 6 | `get_radar()` | 盘中雷达异动 | 实时 | Watchdog |
| 7 | `get_sector_anomaly()` | 板块异动排名 | 实时 | Brain/叙事 |
| 8 | `get_sector_list()` | 精选板块涨跌 | 实时 | Brain |
| 9 | `get_northbound()` | 北向资金实时 | 实时 | Brain |
| 10 | `get_l2_big_orders(code)` | L2大单明细 | 实时 | Watchdog |
| 11 | `get_red_ball(code)` | 红球大单分时 | L2 | Brain/Pipeline |
| 12 | `get_auction_bid(code)` | 竞价逐笔 | L2 | 叙事确认 |
| 13 | `get_dragon_tiger_auction()` | 龙虎榜竞价联动 | 实时 | Brain |
| 14 | `get_emotion_metrics()` | 情绪综合指标 | 聚合 | 情绪引擎 |
| 15 | `summarize_red_ball(code)` | 红球大单摘要 | 缓存 | Brain |

#### 安全机制

| 层 | 机制 | 效果 |
|:--:|------|------|
| 1 | Token健康监测 | 连续3次失败→企微告警推送 |
| 2 | 磁盘缓存+TTL | 请求失败→10倍TTL过期缓存兜底 |
| 3 | 频率控制 | 默认200ms间隔，防触发风控 |
| 4 | 单例模式 | `get_client()` 全局单例，避免重复初始化 |
| 5 | 模块隔离 | 每个Phase独立try/except，KPL故障不影响主流程 |

#### config.json 新增配置

```json
{
  "kaipanla": {
    "user_id": "xxxxxx",
    "token": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "device_id": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
  }
}
```

#### 数据流全链路

```
09:15 KPL预热（health_check 4核心接口）
  ↓
09:25 KPL竞价快照（top10逐笔数据）→ 叙事确认增强（+5分/高竞价笔数）
  ↓
09:26 Brain早盘（+红球大单摘要+竞价摘要+市场情绪+盘中雷达）
  ↓
09:30~14:57 采集守护运行中
  ├─ 每5min: 市场快照（情绪+涨停池+雷达+板块）
  ├─ 每10min: Top5 L2大单
  └─ tick: Watchdog L2扫货/出逃检测 + 雷达异动
  ↓
15:05 采集汇总 → daily_summary.json
  ↓
18:20 情绪引擎（KPL封板率/涨停数覆盖Tushare）
  ↓
23:10 Pipeline（+⑦KPL实时加分: 红球+2/主动买+1.5/涨停池+1）
  ↓
23:30 Brain夜间（+KPL市场级+个股级Context）
```

*V15.0 开盘啦实时数据整合：2026-04-12 21:50 kaipanla_client/collector/deploy_patches + 六模块注入 + 4调度任务 全部VPS部署验证通过（健康检查4/4 PASS，语法检查9/9通过，KPL缓存15文件，调度器active 75→88任务[V16.0]）*

---

### V14.4 S8 叙事选股桥接模块（2026-04-11 21:18）

**核心价值**：解决「消息预判与选股管线脱节」的结构性盲区。系统能识别高置信度叙事（如创业板改革），但无法自动将叙事转化为候选股注入 Pipeline。S8 补上了这个缺口。

#### 三层受益链选股

| 层级 | 政策驱动 | 选股逻辑 | 市值区间 | 风险 |
|:----:|---------|---------|:--------:|:----:|
| L1 | 股指期货/做市商 | 券商/期货，大市值制度受益 | ≥200亿 | 低 |
| L2 | 第四套上市标准 | 创业板硬科技，营收增长+研发占比 | 30~200亿 | 中 |
| L3 | 并购重组加码 | 创业板小壳，事件驱动 | ≤50亿 | 高 |

#### 精准模式（方案B）

**原则：宁可少做，不多做。** L1 默认开启，L2/L3 必须在 `CURATED_LAYERS` 策展表中明确注册且写清受益逻辑才会触发。

```python
# jaeger_narrative_miner.py 中的策展表
CURATED_LAYERS = {
    '创业板改革': {'layers': [2], 'reason': '第四套标准估值重塑 → 30亿市值锚'},
    '上市标准':   {'layers': [2], 'reason': '新增上市标准 → 科技公司估值提升'},
    '并购重组':   {'layers': [3], 'reason': '并购政策放宽 → 壳价值提升'},
    '借壳':       {'layers': [3], 'reason': '借壳上市松绑 → 小市值壳资源受益'},
    # 未来新增叙事在此添加
}
```

> 如需新增策展条目，只需在 `CURATED_LAYERS` 中添加一行即可。未注册的叙事会在日志中显示 `⏸️ L2 有叙事但未策展，跳过`。

#### 安全层

| 层 | 机制 | 防护目标 |
|:--:|------|----------|
| 1 | 利空方向过滤 | 防止利空消息被当利好选股 |
| 2 | 竞价 REJECTED 反馈降权 | 近期被竞价否定的板块自动降低置信度 |
| 3 | 策展门控 | L2/L3 必须人工注册受益逻辑才开启 |

#### 数据流

```
23:35 隔夜新闻(258条) → 消息预判(7条叙事)
  ↓ 置信度 ≥ 8 → 4条
  ↓ 利空方向过滤（安全层1）
  ↓ 竞价REJECTED降权（安全层2）
  ↓
17:13 S8叙事选股
  ├── L1: Tushare行业='证券/期货' + 市值≥200亿 + 成交≥5000万
  ├── L2: 创业板(30x) + 营收同比(tr_yoy) + 研发占比(income.rd_exp)
  └── L3: 创业板(30x) + 市值≤50亿 + 非ST
  ↓ 去重 → narrative_candidates_YYYYMMDD.json
  ↓
23:10 Pipeline 自动读取 S8 候选 → 参与评分排序 → Top10
```

#### 文件与调度

| 文件 | 说明 |
|------|------|
| `jaeger_narrative_miner.py` | 新建，S8 叙事选股核心（三层受益链） |
| `jaeger_news_predictor.py` | 修改，POLICY_SECTOR_MAP 扩充（做市商/期权/并购重组等） |
| `yoga_engine_intel.py` | 新增 `narrative-mine` 方法路由 |
| `yoga_scheduler.py` | 新增 17:13 定时任务 |

#### 命令

```bash
python3 jaeger_narrative_miner.py                # 挖掘今天
python3 jaeger_narrative_miner.py --date=20260411 # 指定日期
python3 yoga_engine_intel.py narrative-mine       # 通过引擎入口
```

#### 首次实测结果（2026-04-11）

| 层级 | 标的 | 市值 | 周涨幅 | 核心指标 |
|:----:|------|:----:|:------:|----------|
| L1 | 中信证券 | 3838亿 | +5.86% | 做市商+衍生品 |
| L1 | 东方财富 | 3122亿 | +3.25% | 做市商+衍生品 |
| L1 | 中油资本 | 1297亿 | +4.78% | 制度受益 |
| L1 | 中国人寿 | 10675亿 | +2.23% | 制度受益 |
| L2 | 航宇微 | 122亿 | +4.07% | 营收+30.7% 研发29% |
| L2 | 科泰电源 | 85亿 | +4.33% | 营收+64.6% |
| L2 | 朗科科技 | 94亿 | +9.58% | 营收+49.5% |
| L2 | 世纪鼎利 | 42亿 | +15.75% | 研发7% |
| L2 | 合康新能 | 76亿 | +1.30% | 营收+55.9% |
| L2 | 高新兴 | 93亿 | +1.37% | 研发13.2% |

#### 关键依赖

| Tushare 接口 | 用途 |
|-------------|------|
| `daily_basic` | 市值/换手率筛选 |
| `daily` | 近5日涨幅/成交额 |
| `fina_indicator` | 营收同比增长率(tr_yoy) |
| `income` | 营收(revenue)/研发费用(rd_exp) |
| `trade_cal` | 交易日历（非交易日回退） |

---

### V14.3++ 信号验证写回模块（2026-04-10 22:46）

**核心价值**：补全"推荐→结果"闭环。`pick.json` 的 `result` 字段从诞生以来一直是 `None`，现在自动回填实际表现。

#### 数据流闭环

```
09:26 Brain早盘 → pick_DATE.json (result=None)
         ↓
17:15 jaeger_pick_result.py 自动运行
         ↓ 拉取 Tushare 当日行情
pick_DATE.json (result = {
  verified_at, picks[{actual_pct, hit}], summary{hit_rate}
})
```

#### 文件与调度

| 文件 | 说明 |
|------|------|
| `jaeger_pick_result.py` | 新建，信号验证写回核心 |
| `yoga_engine_intel.py` | 新增 `pick-result` 方法路由 |
| `yoga_scheduler.py` | 新增 17:15 定时任务 |

#### 命令

```bash
python3 jaeger_pick_result.py                # 回填今天
python3 jaeger_pick_result.py --date=20260409 # 指定日期
python3 jaeger_pick_result.py --all           # 批量回填所有历史
python3 jaeger_pick_result.py --all --force   # 强制覆盖已有结果
```

#### 历史数据回填结果

已批量回填 19 天（17 个有决策数据）。初步发现：Brain 以 WATCH/REJECT 为主，BUY 信号极少且保守。此数据将为后续"胜率追踪→因子权重自进化"提供基础。

---

### V14.3++ 静默失败深度排查与修复（2026-04-10 22:38）

**核心价值**：2 轮自动扫描 + 手动代码路径追踪，根除系统中"字段名不匹配导致静默失败"类问题。

#### 修复 1：yoga_brain_v3.py — 29 处 KeyError 风险清零

Brain 决策核心中对 LLM 输出使用 `pick['field']` 直接下标访问，当 LLM 未返回某字段时会崩溃。全部改为 `.get('field', default)`：

```python
# 修复前 (崩溃风险)
if pick['action'] != 'REJECT':     # LLM没返回action → KeyError
    pick['xv_override'] = '...'

# 修复后 (安全)
if pick.get('action', '') != 'REJECT':
    pick['xv_override'] = '...'
```

涉及字段：`action`、`bear_score`、`confidence`、`xv_adj`、`bear_score_alpha_adj`、`p2_override` 等。

#### 修复 2：watchlist_triggers.json 损坏

文件包含 JS 风格 `//` 注释导致 JSON 解析失败，已重建为合法 JSON。

#### 修复 3：cleanup 扩展至 39 种文件类型

原清理只覆盖 7 种 JSON 文件（pick、narrative 等），遗漏了 trend_rider(26个)、dragon_return(25个)、swan_watch(24个) 等 39 种。改为通配 `*_2025*.json` / `*_2026*.json` 全量清理。

#### 排除误报

- `pick.json` 的 `result=None`：设计如此（`# 收盘后由回测模块填入`），Brain 早盘读的是 `yoga_state.json` 不是 `pick.json`
- `capital_convergence` 字段名：已有三重 fallback `.get('行业', .get('name', .get('sector')))`，安全

---

### V14.3++ 数据传输架构优化（2026-04-10 22:16）

**核心价值**：解决 14 个因子模块间数据传输的 N+1 性能问题、时序竞态风险和静默失败隐患。

#### P0: 批量预取（性能提升 11 倍）

| 指标 | 优化前 | 优化后 |
|------|:------:|:------:|
| API 调用次数(20只候选) | **120 次** | **~8 次** |
| 管线因子耗时 | **~30 秒** | **~2.6 秒** |
| Tushare 限流风险 | 高 | 极低 |

实现方式：在 `run_pipeline()` 开头调用 `prefetch_tushare_data()`，一次性批量拉取全市场的 `cyq_perf`、`forecast`、`block_trade` 数据到内存缓存，所有 `apply_*` 因子直接从缓存读取。

#### P1: 数据合约校验

在 `jaeger_narrative_engine.py` 的 `gather_sector_rotation()` 中添加字段名断言，防止类似 `chg_pct ≠ change_pct` 的静默数据断裂。

#### P2: 调度依赖链保护

```python
TASK_DEPS = {
    "narrative": "evening",   # 叙事推演 等待 盘后情报编译
    "brain-eve": "pipeline",  # Brain决策 等待 选股管线
}
```

当前置任务未完成时，后续任务自动延迟 2 分钟等待，避免 19:00→19:10 仅 10 分钟间隔导致的数据过期问题。

#### P3: track/ 自动清理

`track_cleanup.py` 自动删除 30 天前的日期文件，控制磁盘膨胀（当前 499 文件 19.2 MB → 月增约 60 MB）。

---

### V14.3++ Tushare 深度开发 — 6因子全量释放（2026-04-10 21:53）

**核心价值**：Tushare 1万积分 33个可用API全面审计后，深度开发 6 个高价值因子，目标直指提高系统胜率。

**数据时效性原则**：

- 盘中（09:30-15:00）→ 东方财富快照为准（relay_server）
- 收盘后（17:00+）→ Tushare 为准（权威、完整、结构化）

#### P0-A: 业绩预告 `forecast` → 防踩雷第一防线

| 预告类型 | 加分 | 逻辑 |
|---------|:----:|------|
| 预增/扭亏/续盈 | **+8** | 业绩确定性催化 |
| 略增 | **+3** | 温和利好 |
| 略减 | **-5** | 警告 |
| 预减/首亏/续亏 | **-10** | 硬杀，直接排雷 |

#### P0-B: 基金持仓 `fund_portfolio` → 机构共识

| 条件 | 加分 | 逻辑 |
|------|:----:|------|
| ≥30只基金持有 | **+5** | 超级重仓，下跌有底 |
| ≥15只基金持有 | **+3** | 机构共识 |

缓存策略：`track/fund_holding_cache.json`，30天更新一次

#### P0-C: 沪深300成分 `index_weight` → 稳健性

属于沪深300成分 → **+3**（大盘蓝筹标记）

#### P1-D: 全球指数 `index_global` → 叙事推演上下文

19个全球指数注入叙事推演 Prompt（纳斯达克/恒生/日经等），为 LLM 提供全球联动视角

#### P1-E: 汇率 `fx_daily` → 叙事推演上下文

`USDCNH` 离岸人民币汇率注入叙事推演，贬值/升值影响北向资金判断

#### P1-F: 分红 `dividend` → 高股息策略

| 条件 | 加分 | 逻辑 |
|------|:----:|------|
| 近1年分红 + 股息率>3% | **+3** | 弱势市场超额收益 |
| 连续3年分红 | 标记 | 高股息标签 |

#### 管线调用顺序（最终版）

```
score_stocks → sector_heat → sentry_boost → narrative_prediction
  → chip_factor → consensus → institutional_signal
  → forecast(NEW) → fund_holding(NEW) → hs300(NEW) → dividend(NEW)
  → broker_bonus → theme_penalty → sentiment_penalty → narrative_adjustment
```

---

### V14.3++ 叙事管线修复 + 闲置API集成（2026-04-10 21:27）

**核心价值**：修复叙事推演引擎无法读取板块轮动数据的严重数据流断点，并集成 2 个此前完全闲置的 Tushare API。

#### 修复 D：叙事管线数据流断点 → `jaeger_narrative_engine.py`

**问题**：`gather_sector_rotation()` 读取 `sector_rotation.json` 时，代码期望 `data.get('sectors')` 但文件实际结构是 `{hot_sectors: [...], cold_sectors: [...]}`。同时字段名 `chg_pct`（实际）≠ `change_pct`（代码）。

**后果**：`sector_count: 0` → 叙事推演完全没有板块数据参考 → LLM 在「盲推」叙事。

**修复**：

- 兼容 `hot_sectors` / `cold_sectors` / `sectors` / `items` 四种格式
- 字段读取优先级：`chg_pct` → `change_pct` → `涨跌幅`

**验证**：修复后 `sector_count: 15`，Top5：一季报预增(+1.53%) / 大基金(+1.16%) / EDR概念(+1.07%)

#### 增强 E：大宗交易 `block_trade` → `stock_pipeline.py`

新增 `apply_institutional_signal()`（大宗交易部分）：

| 信号 | 条件 | 加分 |
|------|------|:----:|
| 溢价大宗 | 近5日大宗成交价/收盘价 > 1% | **+5** |
| 折价大宗 | 成交价/收盘价 < -5% | **-3** |

#### 增强 F：股东户数 `stk_holdernumber` → `stock_pipeline.py`

| 信号 | 条件 | 加分 |
|------|------|:----:|
| 户数连降 | 连续2期减少（筹码集中） | **+3** |
| 户数激增 | 最新期 > 上期×1.15 | **-2** |

#### 管线调用顺序（更新后）

```
score_stocks → sector_heat → sentry_boost → narrative_prediction
  → chip_factor → consensus → institutional_signal(new) → broker_bonus
  → theme_penalty → sentiment_penalty → narrative_adjustment
```

---

### V14.3++ Tushare 数据增强（2026-04-10 20:44）

**核心价值**：释放 Tushare 1万积分的 3 个高价值 API，为选股管线增加筹码和机构共识两个新维度，为竞价确认补充量比数据。

#### 审计结论

7 项计划中 4 项已在线工作（北向资金/879概念/券商金股/增减持监测），本次实施剩余 3 项：

#### 增强 A：筹码因子 `cyq_perf` → `stock_pipeline.py`

新增 `apply_chip_factor()`：

| 信号 | 条件 | 加分 |
|------|------|:----:|
| 筹码集中 | cost_5pct / cost_95pct > 0.75 | **+5** |
| 筹码分散 | ratio < 0.45 | **-3** |
| 底部筹码 | winner_rate < 25% | **+5** |
| 获利盘过高 | winner_rate > 85%（抛压风险） | **-5** |

验证：平安银行(集中0.83→+5) | 宁德时代(获利盘97%→-5) | 立讯精密(集中+5但获利盘-5→中性)

#### 增强 B：盈利预测 `report_rc` → `stock_pipeline.py`

新增 `apply_consensus_bonus()`：

| 信号 | 条件 | 加分 |
|------|------|:----:|
| 共识强买 | ≥10家覆盖 + 买入≥80% | **+8** |
| 共识偏多 | ≥5家覆盖 + 买入≥60% | **+5** |
| 机构看空 | 减持/卖出≥2家 | **-3** |

#### 增强 C：竞价增强 `stk_auction` → `jaeger_narrative_tracker.py`

竞价确认时对 Top3 高开股查询 `stk_auction`：量比>3 → +15分确认加分（封顶25分）。

#### 管线调用顺序

```
score_stocks → sector_heat → sentry_boost → narrative_prediction
  → chip_factor(new) → consensus(new) → broker_bonus
  → theme_penalty → sentiment_penalty → narrative_adjustment
```

---

### V14.3++ 全天信息管线覆盖（2026-04-10 20:26）

**核心价值**：解决盘中 5.5 小时 + 盘后 8.5 小时的全市场新闻「失聪」问题。新增 4 个采集时点，实现全天无死角信息覆盖。

#### 问题诊断

盘中（09:30-15:00）消息雷达仅看持仓 ~20 只个股新闻，龙头扫描仅看已确认板块 —— 全市场级别的政策/事件完全不被捕获。如果盘中突发「创业板改革」但预判中无「创业板」，系统对当日最大热点完全无感。

#### 新增文件

| 文件 | 说明 |
|------|------|
| `jaeger_intraday_radar.py`（新建） | 盘中快讯雷达 + 盘后新闻快采，复用多源 API + 共振检测 |

#### 新增调度时点

| 时间 | 任务 | 功能 |
|------|------|------|
| **10:30** | 盘中快讯雷达 | 开盘 1 小时后，捕获早盘政策/事件的深度报道 |
| **11:25** | 盘中快讯雷达 | 午休前最后一扫，捕获上午收盘前的突发主题 |
| **13:45** | 盘中快讯雷达 | 下午开盘 45 分钟后，捕获午间发布的政策 |
| **16:00** | 盘后新闻快采 | 全市场采集（6h），供 19:05 FinBERT + 19:10 叙事推演消费 |

#### 工作流

```
盘中快讯雷达（3秒/次）:
  多源采集(70条) → 2h过滤 → 隔夜去重(增量) → 共振检测 → 与预判对比
  → 发现新兴主题 → 推送微信 + 写入 intraday_alert.json
                                    ↓
  龙头扫描(14:xx) ← 读取盘中雷达板块 → 扩大扫描范围
```

#### 修改的现有文件

| 文件 | 改动 |
|------|------|
| `yoga_scheduler.py` | 新增 4 个调度时点 |
| `yoga_engine_intel.py` | 注册 `intraday-radar` + `post-market-news` |
| `jaeger_narrative_tracker.py` | `scan_leaders()` 纳入盘中雷达发现的新兴板块 |

---

### V14.3++ 新闻信号提纯增强（2026-04-10 20:06）

**核心价值**：解决「信息量大但精华提取不足」问题。通过多源共振检测 + 智能分类 + 预判排序重构，预判覆盖率从 1/5 → 4/5。

#### 问题诊断

| 问题 | 现象 | 影响 |
|------|------|------|
| AI 预判截断 | 260 条新闻中 LLM 只消费前 25 条（按原始顺序） | 88% 新闻被丢弃，东方财富和华尔街见闻的深度报道被完全忽略 |
| 多源共振未识别 | 「创业板改革」在 3 个源出现 15 次 | 今日最强热点（+3.78%）完全未被预判 |
| 类别缺失 | 多源新闻 202 条全标记为 `finance_news`（优先级 2） | AI 摘要只看到 `global_market`(7) + `commodity`(5) 的数据 |

#### 三层修复

##### 第一层：信号提纯 — `jaeger_news_multi_source.py`

| 新增函数 | 功能 |
|---------|------|
| `detect_cross_source_resonance()` | 双轨共振检测：预定义高价值关键词直接匹配 + 正则分词兜底，统计跨源命中 |
| `smart_categorize()` | 基于关键词把 `finance_news` 精分为 `policy`/`global_market`/`commodity` |
| `enrich_news()` | 主入口：对全部新闻做共振检测 + 类别标注 + 共振分数注入 |

##### 第二层：预判层增强 — `jaeger_news_predictor.py`

| 改动 | Before | After |
|------|--------|-------|
| 关键词映射 | 50+ 个传统关键词 | +17 个高频遗漏（创业板/科创板/机器人/固态电池/光模块等） |
| LLM 喂入 | 前 25 条（按原始顺序） | 前 50 条（按 共振分×10+类别优先级 排序） |
| 共振注入 | 无 | Step 0 直接将高价值共振信号转为高信心预判（信心 8-9/10） |
| 合并排序 | rule > ai | resonance > rule > concept > ai |
| 预判上限 | 5 条 | 7 条 |

##### 第三层：AI 摘要升级 — `jaeger_overnight_news.py`

| 改动 | Before | After |
|------|--------|-------|
| 摘要排序 | 按 category 优先级取前 30 条 | 按 共振分×10+类别优先级 取前 50 条 |
| 共振标记 | 无 | 🔥 标记高共振新闻，让 LLM 优先关注 |
| 输出数据 | 无 | `resonance_signals` 字段记录 Top10 共振信号 |

#### 测试结果

预判 Before/After 对比（2026-04-10 数据）：

| # | Before | After | 今日实际 |
|:-:|--------|-------|:-------:|
| 1 | 银行（rule, 信心6） | 🔥 AI 共振（3源/21次, 信心9） | ⚠️ |
| 2 | 有色金属（rule, 信心6） | 🔥 黄金 共振（3源/15次, 信心9） | ✅ 贵金属活跃 |
| 3 | 半导体（rule, 信心6） | 🔥 伊朗 地缘共振（3源/12次, 信心9） | ✅ 石油+军工 |
| 4 | 地产（rule, 信心5） | 🔥 银行 共振（4源/7次, 信心9） | ⚠️ |
| 5 | 券商（rule, 信心5） | 券商+**创业板**(x28)+改革(x9)（rule, 信心7）| ✅ 券商+创业板暴涨 |
| 6 | — | 半导体（rule, 信心6） | ⚠️ |
| 7 | — | 储能（rule, 信心6） | ✅ 动力电池领涨 |

---

### V14.3+ 多源新闻采集增强（2026-04-10 18:15）

**核心价值**：从 `scrapy_finance_nlp` 项目提取 3 个高价值 API 逆向成果，以轻量 `requests` 方式新增 3 个新闻源，隔夜新闻采集量从 ~78 条提升至 **~260 条（+3.3倍）**。

#### 新增文件

| 文件 | 说明 |
|------|------|
| `jaeger_news_multi_source.py`（新建） | 3 源轻量采集模块：东方财富导读 API + 新浪滚动新闻 API + 华尔街见闻全球资讯 API |

#### 3 个新数据源

| 来源 | API 端点 | 增量 | 核心价值 |
|------|---------|:----:|---------|
| 东方财富·财经导读 | `np-listapi.eastmoney.com` (JSONP) | ~50条 | 机构视角深度文章 |
| 新浪财经·滚动新闻 | `feed.mix.sina.com.cn` (JSON) | ~50条 | 全市场政策+宏观+行业 |
| 华尔街见闻·全球资讯 | `api-one-wscn.awtmt.com` (JSON) | ~100条 | 全球宏观+大宗+外盘联动 |

#### 集成点

| 文件 | 改动 |
|------|------|
| `jaeger_overnight_news.py` | `run_overnight_news()` 第 5 步后新增第 6 步「多源新闻增强」，调用 `jaeger_news_multi_source.fetch_all_sources()`，按 title 前 20 字与现有新闻去重，失败不影响主流程 |
| `jaeger_overnight_news.py` | `by_source` 统计新增 `multi_source` 字段 |

#### 设计决策

- **不引入 Scrapy/Selenium**：纯 `requests` + JSON 解析，VPS 资源友好（<50MB 内存，<5 秒完成）
- **不引入 SnowNLP/jieba**：情感分析沿用现有 FinBERT + Qwen LLM（远优于 SnowNLP）
- **只取列表页摘要**：不爬详情页正文，避免触发反爬 + 节省时间
- **单源失败隔离**：每个源独立 try/except，华尔街见闻挂了不影响东方财富和新浪

#### 手动测试

```bash
# 测试多源模块（独立）
python3 jaeger_news_multi_source.py --test

# 测试隔夜新闻全链路
python3 jaeger_overnight_news.py --test
```

---

### V14.1b Tushare官方直连 + 数据增强（2026-04-08 21:56）

**核心价值**：从第三方代理节点切换到 Tushare 官方 1 万积分 token 直连，并利用新增API权限实施 7 项系统增强。

#### 基础切换

| # | 操作 | 范围 |
|---|------|------|
| 1 | config.json token + URL 更新 | `177eb967...` / `api.tushare.pro` |
| 2 | 旧 token 批量替换 | 13 个 `.py` 文件 |
| 3 | 旧代理 URL 替换 | 16 个 `.py` 文件 |
| 4 | `__http_url` 覆盖注释 | 20 处（V14.1-fix 标记） |
| 5 | relay `_create_ts_pro()` 改造 | 读 config + 不覆盖 URL（SDK 默认 `waditu.com/dataapi`） |

> ⚠️ Tushare SDK 默认直连 `http://api.waditu.com/dataapi`，手动覆盖 `__http_url` 为 `api.tushare.pro` 会导致数据返回空。

#### API 权限验证（43/44 通过）

| 类别 | 通过 | 关键接口 |
|------|:----:|----------|
| 基础数据 | 3/3 | stock_basic(5499), fund_basic(2560), opt_basic |
| 低频行情 | 4/4 | daily, weekly, monthly, daily_basic |
| 财务数据 | 7/7 | income, balancesheet, cashflow, fina_indicator, forecast, express, dividend |
| 宏观经济 | 4/4 | shibor, cn_gdp, cn_cpi, cn_m |
| 参考数据 | 6/6 | pledge_stat, share_float, repurchase, stk_holdernumber, margin, margin_detail |
| 沪港通 | 2/2 | hs_const(581), moneyflow_hsgt |
| 龙虎榜 | 2/2 | top_list(61), top_inst(650) |
| 特色数据 | 15/16 | concept(879), moneyflow, cyq_perf/chips, stk_factor_pro, broker_recommend, report_rc, stk_auction |

#### 7 项数据增强

| # | 增强 | 模块 | 描述 |
|---|------|------|------|
| P0-1 | **北向资金直连修复** | `jaeger_capital_convergence.py` | Tushare 主路径 + 单位修正(万元÷10000→亿元)，P12 从 3/4 恢复至 **4/4 满负荷** |
| P0-2 | **概念板块缓存** | `jaeger_concept_cache.py`(新建) | 879 板块 + 34444 成分股，`narrative_tracker` 板块回退 + `news_predictor` 概念匹配 |
| P1-3 | **竞价Tushare增强** | `jaeger_narrative_tracker.py` | `stk_auction` 量比>2 +10分 / 换手率>0.5% +5分 |
| P1-4 | **筹码因子集成** | `composite_factors.py` | `cyq_perf` → 2个复合因子: 筹码密集突破(bear-2) + 套牢盘消化(bear-2) |
| P1-5 | **券商金股加分** | `stock_pipeline.py` | `broker_recommend` ≥3家+5 / ≥5家+8 |
| P1-6 | **盈利预测注入** | `yoga_brain_v3.py` | `report_rc` 机构共识评级注入 `extras['analyst_consensus']` |
| P2-7 | **增减持/回购监测** | `jaeger_holder_monitor.py`(新建) | 16:30 每日扫描，持仓股减持→微信预警 |
| 调度 | **+2 任务** | `yoga_scheduler.py` | 16:30 增减持监测 + 16:35 概念缓存更新 |

**验证结果**：`yoga check 300750`(宁德时代) 全链路成功 + 微信推送 ✅；`transport 600519` 15/15 CSV ✅

#### 语法安全网（V14.1b-fix）

批量代码修改引入了 **10 个语法错误**（空 try/if 块、孤立 except、函数插入打断 try/except 链）。已全部修复并建立防护机制：

| 修复 | 文件 | 原因 |
|------|------|------|
| brain try/except 重建 | `yoga_brain_v3.py` | P1-6 补丁将函数插入 try 块中间 |
| 空 try 块加 pass | `jaeger_backtest.py`, `yoga_intel.py` | 注释 `__http_url` 后 try 内无语句 |
| 删除孤立 except | `jaeger_regime/tuner/v28_scanner/vp_engine/volatility.py` | 注释了 try 行但留下 except |
| 空 if 块注释 | `yoga_data_adapter.py`, `jaeger_emotion_phase.py` | 注释 if 内唯一语句 |
| 引号修复 | `yoga_data_adapter.py` | 历史遗留 |

**防护**: `jaeger_datasource_doctor.py` 新增两层自动化防线，每日 19:55 收盘巡检时执行：

1. `check_syntax()` — `py_compile` 全量扫描 121 个 `.py` 文件，防止语法错误进入生产
2. `check_critical_tests()` — 运行 `yoga_critical_tests.py` 33 项关键路径测试，覆盖：

| 测试模块 | 测试数 | 守护内容 |
|---------|:-----:|---------|
| `TestDataIntegrity` | 4 | config 完整性、概念缓存、全量语法 |
| `TestPipelineScoring` | 5 | 排序逻辑、min_score 过滤、unlock 排除、券商金股 |
| `TestCapitalConvergence` | 6 | 4渠道评分、权重分配、不可用渠道、北向单位 |
| `TestCompositeFactors` | 10 | 7 因子定义、筹码因子阈值、bear 修正、空数据安全 |
| `TestBrainDecision` | 5 | 规则降级、弱势 REJECT、中性 WATCH、共识函数 |
| `TestNarrativeConfirmation` | 3 | 60 分阈值、概念缓存导入、竞价确认函数 |

**运行方式**：`python3 yoga_critical_tests.py -v`（手动）/ 每日 19:55 doctor 自动运行

---

### V14.2 决策绩效闭环修复（2026-04-08 23:02）

**核心价值**：解决系统「只要安全不要收益」的过度保守问题 + 修复绩效反馈链的三个断裂点。

#### 问题诊断

17天 59 条 Brain 决策中：REJECT 69%、WATCH 20%、**BUY 仅 5%**（3 条）。原因：

1. **惩罚>奖励**：prompt 中 14 个扣分项（总扣 -28 分）vs 16 个加分项（总加 +17 分），且扣分条件门槛低
2. **confidence ≥6 才能 BUY** + **bear ≥7 自动 WATCH**，大多数股票会被双杀
3. **晚场 JSON 解析失败**：AI 返回 markdown 而非 JSON → `decision=null` → signals 文件不生成
4. **signal_tracker 用 akshare 获取股价**：akshare 超时连接失败，Tushare 被搁置为 fallback

#### 修复内容

| 文件 | 修复 | 效果 |
|------|------|------|
| `yoga_brain_v3.py` | 5个高权重惩罚项降低力度（-3→-1, -2→-1） | 减少误杀 |
| `yoga_brain_v3.py` | BUY门槛从 confidence≥6 降至 ≥5 | 通过率提升 |
| `yoga_brain_v3.py` | bear自动WATCH 从 ≥7 调至 ≥8 | 减少保守降级 |
| `yoga_brain_v3.py` | 新增 V14.2 BUY鼓励板块（ISQ三正+2, 吸筹SOS+2） | 主动进攻 |
| `yoga_brain_v3.py` | 晚场JSON解析增强（从markdown提取JSON块） | 修复signals断档 |
| `yoga_brain_v3.py` | 白天pick流程也调用 `save_investment_signals` | 双路保障 |
| `jaeger_signal_tracker.py` | 数据源优先级：Tushare官方 > akshare | 解决获取失败 |

---

### V14.1 叙事确认 + 龙头追踪 + 调度冲突修复（2026-04-08 20:22）

**核心价值**：让系统学会说「不」—— 没有资金确认的叙事直接否决，不再注入 Brain 和 Pipeline。

#### 叙事确认模块 `jaeger_narrative_tracker.py`（新建）

| 功能 | 触发时间 | 工作原理 |
|------|---------|----------|
| **竞价叙事确认** | 09:25 | 拉取预判板块内股票竞价快照 → 检查高开幅度+共振数+资金集中度 → CONFIRMED(≥60分)/REJECTED |
| **盘中龙头扫描** | 09:45~14:30 每15min | 确认板块内谁率先涨停/涨幅最大 → 标记龙头 |
| **回踩买点** | 同上 | 龙头确认后，跟涨股从高点回落≥3%且不破开盘价 → 推送「回踩可接」|
| **次日确认** | 09:26 | 检查昨日龙头竞价是否继续强势 → SUSTAINED/WEAKENING/DEAD |

**确认规则**：龙头高开≥2%(40分) + 板块≥3只高开≥1%(30分) + 高开股资金集中(30分)，综合≥60→CONFIRMED

**推送样例**：

```
🔮 叙事确认 | 09:25
✅ 机械 CONFIRMED (85分) — 龙头冰轮环境+10.03%, 46只共振
❌ 有色金属 REJECTED (35分) — 资金未进场

👑 龙头确认 | 10:15
板块: 有色金属 | 龙头: 山东黄金 涨停

🎯 回踩可接 | 10:45 | 中金黄金 涨+4.2% 高点回落3.1% 开盘价17.80未破

📋 次日确认 | 09:26
✅ 山东黄金 连板确认 → 叙事持续
❌ 华脉科技 低开-2% → 叙事一日游
```

**集成点**：

| 位置 | 变化 |
|------|------|
| `yoga_scheduler.py` | +narrative-confirm(09:25) +nextday-confirm(09:26) +leader-scan×13(09:45~14:30) |
| `yoga_brain_v3.py` | `get_prediction_context()` 优先使用确认后上下文，REJECTED叙事不注入 |
| `stock_pipeline.py` | `apply_narrative_prediction_bonus()` 仅CONFIRMED板块加分 |

#### 调度冲突修复

**问题**：V14.1 新增的 `intel.narrative-confirm` 与原有的 `select.scan` 都注册在 09:25，`intel.nextday-confirm` 与 `select.brain` 都注册在 09:26。调度器按顺序执行同时刻任务，但若两个任务竞争相同资源（如竞价快照 API），可能产生时序干扰。

**修复方案**：

| 时间 | 任务1 | 任务2 | 执行策略 |
|:----:|-------|-------|:---------:|
| 09:25 | `intel.narrative-confirm` | `select.scan` | 叙事确认先执行，scan 紧随（同时刻内顺序保障） |
| 09:26 | `intel.nextday-confirm` | `select.brain` | 次日确认先执行（秒级完成），Brain 紧随（可读取确认结果） |

调度器内部按 `task_list` 注册顺序串行执行同一时间槽的任务，确保 `narrative-confirm` 的产出文件 `prediction_confirmed_*.json` 在 `brain` 读取前已写入。

**实测结果**（2026-04-08 20:22 收盘后数据测试）：机械板块 CONFIRMED(85分)，龙头冰轮环境+10.03%，46只共振高开。

---

### V14.0 消息驱动架构转型（2026-04-08 17:13~19:54）

**核心升级**：从「板块涨跌→事后归因」的被动逻辑，转向「消息搜集→事前预判→板块映射」的主动逻辑。

#### 消息预判层 `jaeger_news_predictor.py`（新建）

| 项目 | 内容 |
|------|------|
| **双轨预判** | 规则匹配（50+个政策关键词→板块硬编码表）+ AI 补充（LLM捕获规则遗漏的逻辑） |
| **输出** | `track/news_prediction_YYYYMMDD.json` |
| **集成** | 隔夜新闻采集后自动触发 → Pipeline加分 → Brain prompt注入 |

#### LLM 关键词优化中间件 `jaeger_keyword_optimizer.py`（新建）

| 项目 | 内容 |
|------|------|
| **功能** | 将股票名称扩展为散户/博主真实用语（如 宁德时代→宁王/CATL/电池茅） |
| **3级降级** | LLM扩展 → 规则拆解 → 原始名称 |
| **接入** | NewsRadar + 隔夜新闻 |

#### Brain 交叉验证 + 3级Fallback

| 功能 | 描述 |
|------|------|
| **交叉验证** | 疑点候选 → 关键词扩展 → 新浪搜索最新新闻 → LLM判断 → 修正 confidence/bear_score |
| **3级Fallback** | `call_ai_with_fallback()`: L1基础LLM → L2升级LLM → L3规则降级 |

#### 数据源全面修复

| 数据源 | 旧方案(失效) | 新方案 | 效果 |
|--------|-------------|--------|:----:|
| 全球指数 | Tushare `index_global` | 新浪行情 `hq.sinajs.cn` | 7条 ✅ |
| 大宗商品 | Tushare `fut_daily` | 新浪国际期货 | 5条 ✅ |
| 政策新闻 | Tushare `cctv_news` | 新浪7×24快讯 + 同花顺新闻 | 40条 ✅ |
| 东方财富 | 公告API（无过滤） | 公告API + 垃圾公告过滤 | 7条 ✅ |
| 合计 | 40条(全是ST年报公告) | **79条有效新闻** | 📈 |

---

### V13.5c Relay Tushare 韧性增强 + Alpha注入修复 + 数据入库（2026-04-08 12:46）

**根因1**：`relay_server.py` 中 `_ts_pro` 为全局单例，一旦 Tushare 代理节点 `lianghua.nanyangqiankun.top` 网络波动导致内部连接异常，单例进入死锁状态，后续所有 `/api/tushare` 请求返回 500。此前唯一修复方式为手动重启 relay。

**根因2**：Brain V13.5 Alpha 因子注入代码尝试复用 `daily_df` 变量，但该变量在 Brain 的数据拉取作用域中不存在（晚场路径数据存储在不同变量名中），导致 Alpha 标注静默失败（`if 'daily_df' in dir()` 永远为 False）。早场路径完全缺失 Alpha 注入代码。

| # | 修复 | 描述 | 文件 |
|---|------|------|------|
| 1 | **Tushare 单例自动重建** | 新增 `_rebuild_ts_pro()` 函数，连续 3 次 500 后自动销毁并重建 `_ts_pro` 对象；连接类错误（Connection/Timeout/refused）立即重建重试 | `relay_server.py` |
| 2 | **tushare_proxy 失败重试** | API 调用失败后，判断错误类型，达到阈值或连接错误时自动重建单例并重试一次，对调用方透明 | `relay_server.py` |
| 3 | **`/health` 增强** | 健康检查返回 `tushare_fail_count` 和 `tushare_ok` 字段，失败计数>0 时主动探测 Tushare 可用性 | `relay_server.py` |
| 4 | **yoga check 缺失检测** | Tushare 数据大面积缺失（≥4/6为空）时输出修复提示 `systemctl restart jaeger-relay` | `jaeger_check.py` |
| 5 | **Alpha 注入K线源修复（晚场）** | Alpha 注入从 `daily_df`（不存在的变量）改为 `pro.daily` 独立拉取 180 天 K 线，确保因子标注不依赖主流程数据变量 | `yoga_brain_v3.py` |
| 6 | **Alpha 注入补充（早场）** | 09:26 早场 Brain 路径补充完整的 Alpha 因子注入代码（拉取180天K线→标注→extras注入），与晚场逻辑保持一致 | `yoga_brain_v3.py` |
| 7 | **Relay SQLite 异步入库钩子** | relay_server 新增 `_v135_cache_tushare_result()` 钩子，Tushare 代理返回 `daily`/`daily_basic` 数据时异步写入 SQLite（失败不影响主流程） | `relay_server.py` |

**Relay 防护机制**：重建冷却 30 秒（防高频重建）；每次成功调用重置失败计数；日志标记 `[Tushare] 🔄 单例已重建`。

**Alpha 注入修复前后对比**：

| 路径 | 修复前 | 修复后 |
|------|--------|--------|
| 晚场(23:30) | `daily_df` 不存在→Alpha静默跳过 | `pro.daily` 独立拉取180天→标注正常 |
| 早场(09:26) | 无Alpha注入代码 | 补充完整注入→早晚场一致 |

**验证结果**：`/health` 返回 `{tushare_ok: true, tushare_fail_count: 0}`，`yoga check 300265` 全量数据获取+AI分析正常；Alpha标注 5/5 候选股全覆盖。

---

### V13.5 Phase 2 — 进化闭环打通 + 组合风控 + 胜率注入（2026-04-07 22:40）

| # | 模块 | 描述 | 文件 |
|---|------|------|------|
| 10 | **V13.5-C 进化规则自动加载** | Brain 运行时自动读取 `evolution_rules.json`，命中≥2条高频规则（命中率≥40%+频次≥3）→ bear修正-1~-2。闭环最后一公里打通 | `yoga_brain_v3.py` |
| 11 | **V13.5-D 组合层风控** | BUY>3只时提醒精选分散；同板块≥2只BUY时高亮集中度风险 | `yoga_brain_v3.py` |
| 12 | **因子标注胜率注入** | alpha_annotator 自动追加进化规则的历史胜率（如"5/8案例命中, 胜率62%"），AI 有量化判断依据 | `factor_backtest/alpha_annotator.py` |

**验证结果**：进化规则修正测试 `beta_20偏低+resi_60偏低+cntp_20偏低 → bear-2`（命中3条规则），胜率注入标注文本正确追加。

---

### V13.5 Alpha 因子决策增强 + 自进化引擎（2026-04-07 晚间）

**核心升级**：为 Brain 决策引入统计量化维度，实现「AI 形态学判断 + 量化因子交叉验证 + 历史误判自学习」三位一体。

| # | 模块 | 描述 | 文件 |
|---|------|------|------|
| 1 | **30 基础 Alpha 因子** | 线性回归/量价相关/涨跌统计/波动率/相对位置 5 大类 × 5/20/60 日三档，共 30 个因子。仅极端值（P5/P95）时标注 | `factor_backtest/alpha_factors.py` |
| 2 | **异常标注层** | 将极端因子值转化为中文自然语言标注注入 Brain prompt extras | `factor_backtest/alpha_annotator.py` |
| 3 | **5 复合因子** | 超卖反弹/恐慌底部/趋势加速/量价顶背离/缩量蓄力 — 基础因子组合触发，bear_score 修正-2~+1 | `factor_backtest/composite_factors.py` |
| 4 | **Brain Alpha 注入** | 早场+晚场决策路径均集成 Alpha 因子标注注入 | `yoga_brain_v3.py` |
| 5 | **方案 A：信号校准反馈** | 读取 signal_tracking 校准数据，将 WRONG_REJECT 历史误判提炼为提醒注入 prompt | `yoga_brain_v3.py` |
| 6 | **方案 B：bear_score 修正** | 复合因子驱动修正（优先）+ 基础因子兜底，修正后再执行 P2 红蓝对抗 | `yoga_brain_v3.py` |
| 7 | **自进化引擎** | 每天 19:40 自动扫描信号追踪→回测误判案例因子→挖掘共性→生成规则→下次自动加载 | `yoga_evolution.py` |
| 8 | **SQLite 持久化** | WAL 模式 + 连接池，因子分位数缓存 + relay 异步入库 | `jaeger_data_store.py` |
| 9 | **调度注册** | `intel.evolution` 注册到 19:40，超时 180s | `yoga_scheduler.py`, `yoga_engine_intel.py` |

**首次进化发现**：14 天 324 条信号中 15 条误判，62% 的误判案例共享 `beta_20 偏低 + resi_60 偏低` 特征（深度超卖后 V 型反转的量化指纹）。

**实战验证**：2026-04-07 晚场 5 只候选股全部成功注入 Alpha 标注，3 只触发 bear_score 修正（明阳智能 10→8），校准反馈 135 字注入 prompt。

---

### V13.1d 消息雷达反幻觉 + Monitor 超时 + 异动汇总修复（2026-04-07）

**根因诊断**：

1. 消息雷达（`jaeger_news_radar.py`）调用 Qwen-Max 对新闻进行 AI 摘要时，AI 在 `summary` 字段中编造「涨停」「跌停」等价格走势描述。实际案例：国际复材仅涨3.8%，AI 生成「国际复材涨停，带动相关板块多股涨停」；铜牛信息仅涨0.3%，AI 生成「铜牛信息涨停」。根因是 `_ai_rate_news()` 的 prompt 中只有新闻标题/内容，未传入实际涨跌幅数据，AI 脑补了价格走势。
2. Monitor 模块（`jaeger_monitor.py`）盘中体检调用 `call_ai_chain()` 默认超时60秒，但 Monitor 的 prompt 包含多只股票全量行情数据，Qwen-Max 推理经常超过60秒导致连续超时降级。2026-04-07 全天5次体检中4次 Qwen-Max 超时。
3. 关注股异动汇总推送中，部分股票只显示 `## 👁️ 关注股大资金异动` 标题而无具体资金数据。根因是 `fa` 告警入队时存储了多行推送内容（`'\n'.join(lines)`），但汇总渲染时只取第一行（`msg.split('\n')[0]`），资金数据在第4行被截断。
4. Hunter V10 的尾盘5分钟K线量比全部0.0x。根因是 V13.0c 将K线源从东财切换为QQ/新浪后，relay 返回字段名从 `vol` 变为 `volume`，但 Hunter 代码仍用 `b.get('vol', 0)` 读取，永远返回0。

| # | 修复 | 描述 | 文件 |
|---|------|------|------|
| 1 | **AI prompt 反幻觉约束** | `AI_SYSTEM_PROMPT` 末尾新增【严禁事项】：禁止在 summary 中编造涨停/跌停，涨幅不足9.5%绝不能说「涨停」，summary 必须基于新闻事实 | `jaeger_news_radar.py` |
| 2 | **实际涨跌幅注入** | `_ai_rate_news()` 新增 `change_pct` 参数；`tick()` 从 positions/watch_list 提取涨跌幅写入 meta；AI prompt 中注入「当前实际涨跌幅：+3.80%（以此为准，禁止编造涨停跌停）」 | `jaeger_news_radar.py` |
| 3 | **后置幻觉自动修正** | AI 返回后校验：若 summary 含「涨停」但 `change_pct < 9.5%`，自动替换为实际涨幅（如「涨停」→「涨3.8%」），日志输出 `⚠️ AI幻觉修正:` 供追踪 | `jaeger_news_radar.py` |
| 4 | **Monitor AI 超时提升** | `call_ai_chain(prompt, module=MODULE, timeout=120)` 从默认60秒提升至120秒，减少 Qwen-Max 不必要降级 | `jaeger_monitor.py` |
| 5 | **关注股异动汇总补全资金数据** | `fa` 告警入队改为构建简洁单行摘要（含主力净流入/净流出金额+净比+触发信号名），汇总不再显示无意义的 `##` 标题 | `jaeger_sentinel.py` |
| 6 | **Hunter 5mK线量比字段修复** | `b.get('vol', 0)` 改为 `b.get('volume', b.get('vol', 0))`，兼容 relay 返回的 `volume` 和旧式 `vol` 两种字段名，修复量比永远为0的问题 | `jaeger_hunter.py` |
| 7 | **Prompt反幻觉约束扩展** | 【严禁事项】从4条扩展至7条：新增禁止编造具体涨跌幅数字、禁止编造资金流向描述、summary只描述新闻事件不描述股价/资金 | `jaeger_news_radar.py` |

**消息雷达三层防护架构**：

```
新闻原文 → AI评级(Qwen-Max/DeepSeek-V3)
              ↓ 第1层：prompt约束（7条严禁规则）
              ↓   │ 禁止编造涨停/跌停
              ↓   │ 禁止编造具体涨跌幅数字
              ↓   └ 禁止编造资金流向描述
              ↓ 第2层：注入实际涨跌幅（AI可见真实行情）
              ↓ 第3层：后置校验（涨幅<9.5%自动修正「涨停」→实际数值）
              → summary（三层过滤后输出）
```

*V13.1d：2026-04-07 16:14 全部7项修复部署完成*

---

### V13.0c 紧急修复（2026-04-01 20:18-21:12）

**根因**：Tushare 代理节点 `139.196.25.182` 完全失联，12个模块硬编码该地址绕过 relay 直连，导致 5 个调度任务级联超时失败。

| # | 修复 | 描述 | 文件 |
|---|------|------|------|
| 1 | **config.json URL 更新** | `tushare_url` 从死亡节点 `139.196.25.182` 更新为 `lianghua.nanyangqiankun.top` | `config.json` |
| 2 | **12模块 Tushare URL 修复** | sed 批量替换所有硬编码的 `139.196.25.182` 为新可用节点（11个文件13处） | `jaeger_data_hub.py` 等12个文件 |
| 3 | **调度器时序追赶修复** | `_run_task()` 同步阻塞导致后续任务窗口被错过（finbert 19:05 静默跳过）；修复：每任务重取时间 + 3分钟追赶窗口 | `yoga_scheduler.py` |
| 4 | **波动率模块 token 修复** | `pro = ts.pro_api()` 无 token 参数，备用路径静默失败；修复：从 config.json 读取 | `jaeger_volatility.py` |
| 5 | **position_plan.json 创建** | 消除 doctor 巡检每次报 WARN | `track/position_plan.json` |
| 6 | **GlobalLinkage 板块成分本地化** | akshare 东财接口被限流（9板块全失败）；改用本地 basic_cache + daily_cache 匹配行业，零网络请求 | `jaeger_global_linkage.py` |
| 7 | **分钟K线新浪源回退** | 东财 `push2.eastmoney.com` 被封导致 S6 猎手动量评分缺失；relay 新增 `fetch_qq_kline_minute()` 调用新浪财经分钟K线 API 作为回退源 | `relay_server.py` |

**修复效果验证**：

| 指标 | 修复前 | 修复后 |
|------|--------|--------|
| intel.data 数据刷新 | ❌ 超时300s×2 | ✅ 0.5秒 |
| intel.finbert | ❌ 完全未触发 | ✅ 正常评分 |
| intel.signal-track | ❌ 24/24无数据 | ✅ 39/39有数据 |
| intel.evening | ❌ 超时600s×2 | ✅ 2.5分钟 |
| GlobalLinkage 板块成分 | ❌ 9/9失败 | ✅ 毫秒级返回 |
| S6 猎手5min动量评分 | ❌ K线数据不足 | ✅ 新浪源6条/只 |
| doctor 巡检 | ✅23 ❌0 ⚠️1 | ✅23 ❌0 ⚠️1 |

### V13.1 叙事推演框架升级（2026-04-02 晚间）

围绕「A股叙事定价」核心理念，构建从叙事识别→发酵推演→选股推荐→资金验证→生命周期追踪的完整闭环。

#### P8 — 晨间发酵推演引擎（08:10调度）

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_morning_narrative.py`（新增） |
| **功能** | 读取前日叙事+隔夜新闻+外盘联动→LLM推演逻辑线发酵状态 |
| **产出** | `track/morning_narrative_YYYYMMDD.json` + 企微推送 |
| **五级判定** | 🔥加速发酵 / ⚡继续发酵 / ➖无变化 / ⚠️边际衰减 / ❌逻辑否定 |
| **成本** | ~0.1元/次 (Qwen-Max，~13秒) |

#### P9 — 逻辑线选股推荐引擎（08:13+19:15调度）

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_logic_screener.py`（新增） |
| **功能** | 对可操作逻辑线(持续性≥5)自动匹配行业→多维评分→Top5推荐 |
| **评分** | 技术面(40%) + 资金面(30%) + 基本面(20%) + 板块匹配度(10%) |
| **映射表** | 30+关键词覆盖全部主流板块(LOGIC_SECTOR_MAP硬编码) |
| **成本** | 0元（纯规则筛选，复用 basic_cache + Tushare daily） |

#### P10 — 叙事生命周期追踪（嵌入叙事引擎尾部自动调用）

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_narrative_lifecycle.py`（新增） |
| **功能** | 跨日追踪每条叙事从诞生→加速→高潮→衰减→死亡的完整生命周期 |
| **存储** | `track/narrative_history.json` 持久化历史库 |
| **匹配算法** | 标题相似度(30%)+板块重叠度(50%)+龙头重合度(20%)，阈值0.45 |
| **催化分类** | 顶层政策/部委政策/地缘政治/价格驱动/行业事件/财报/情绪 7类 |

#### P12 — 资金合力检测（08:16+19:20调度）

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_capital_convergence.py`（新增） |
| **功能** | 四渠道资金汇聚验证叙事可信度，不可用渠道自动降级权重重分配（V13.1c） |
| **四渠道** | ①主力资金(基础40%) ②北向资金(基础25%,可降级) ③融资余额(基础20%) ④散户情绪(基础15%) |
| **合力判定** | 🟢强合力(全部确认) / 🟡中合力(多数确认) / 🟠弱合力(部分确认) / 🔴单渠道 / ⚫无合力 |
| **动态权重** | 不可用渠道标记`unavailable`，权重按比例重分配给可用渠道（V13.1c新增） |
| **数据源** | ①blockflow_cache(东财板块流向) ②relay akshare northbound→Tushare回退 ③Tushare margin_detail(自动回退3天) ④FinBERT+news_brief |

#### 系统集成变更

| 文件 | 变更 |
|------|------|
| `yoga_engine_intel.py` | +`run_morning_ferment()` +`run_capital_convergence()` |
| `yoga_engine_select.py` | +`run_logic_screen()` |
| `yoga_scheduler.py` | 调度表33→39任务，新增P8/P9/P12共5个时间槽，超时配置+3项 |
| `yoga_brain_v3.py` | import+加载+prompt注入×4模块，总注入约1163字 |
| `jaeger_narrative_engine.py` | run_narrative尾部自动调用P10生命周期更新 |

*V13.1 叙事推演框架：2026-04-02 22:15 P8(发酵推演)/P9(逻辑选股)/P10(生命周期)/P12(资金合力)全部部署通过*

### V13.1b 隔夜新闻增强 + P12 评分优化（2026-04-02 22:50）

#### P14 — 隔夜新闻增强采集器（07:50+23:35调度）

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_overnight_news.py`（新增） |
| **问题** | P8 晨间发酵的「隔夜消息」源极窄（仅2条个股公告），LLM 只能靠常识推理 |
| **五源汇聚** | ①CCTV新闻联播(政策) ②全球指数(美/日/韩/港) ③东方财富公告 ④新浪财经要闻 ⑤国内期货夜盘 |
| **产出** | `track/overnight_news_YYYYMMDD.json`（56条/次实测） + 企微推送 |
| **外盘摘要** | 纯规则生成（零LLM成本），如「美股大涨+1.5%利好科技; 恒指-0.7%偏空; 日经-2.38%」 |
| **AI摘要** | 可选，调用 `call_ai_chain_fast` 精炼200字要闻摘要 |
| **调度** | 23:35 晚间采集 + 07:50 次日补采，确保08:10发酵前数据就绪 |

**实测效果对比**：

| 维度 | 增强前 | 增强后 |
|------|--------|--------|
| 隔夜新闻条数 | 2条（个股公告） | **60条**（5源汇聚） |
| LLM推理依据 | 纯常识推理 | 引用纳斯达克+1.16%、恒指-0.7%等真实数据 |
| 通信线判断示例 | ⚡继续发酵（盲猜） | ⚠️边际衰减（依据亚洲市场下跌） |

#### P8 增强源注入

| 项目 | 内容 |
|------|------|
| **文件** | `jaeger_morning_narrative.py`（修改） |
| **变更** | `gather_overnight_news()` 新增读取 `overnight_news_*.json`，自动合并5源数据 |
| **优先级** | 政策(policy)+全球指数(global_market)标记为 HIGH，其余 MEDIUM |
| **外盘摘要置顶** | `global_summary` 插入新闻列表首位，确保LLM最先看到外盘环境 |
| **容量** | 从40条上限扩至60条 |

#### P12 评分优化（V13.1b）

**修复1：北向资金评分权重重构**

| 项目 | 旧逻辑 | 新逻辑 |
|------|--------|--------|
| 评分依据 | 全市场总量(100%) + 个股bonus(+10) | **个股持仓变化(60%) + 总量(40%)**（V13.1b）→ 降级为纯总量评分+unavailable标记（V13.1c） |
| 问题 | 北向+50亿全入白酒，CXO线照拿80分 | Tushare hsgt/hk_hold 不可用；改用 relay akshare 总量 |
| 降级策略 | 无 | 数据不可用时标记`unavailable`，权重重分配给其他渠道（V13.1c） |
| 信号判定 | 由总量单独决定 | >100亿=95, >30亿=80, >0=60, >-30亿=40, 其他=15 |

**修复2：融资余额日期自动回退**

| 项目 | 旧逻辑 | 新逻辑 |
|------|--------|--------|
| 取数逻辑 | `margin_detail(trade_date=today)` 硬取 | 自动回退3天查找最近可用数据 |
| T+1问题 | today为空→算出0变化→误判 | 回退到有数据的日期，日志标注`T+N` |
| 新增字段 | 无 | `margin_date` 记录实际使用的数据日期 |
| **Bug修复** | `_prev_n_date` 未定义（V13.1c） | patch_p12.py 逻辑缺陷：替换文本中先写入调用后检测函数存在性→误判已存在，函数定义从未被注入 |

**修复3：主力资金板块匹配（V13.1c 新增）**

| 项目 | 旧逻辑 | 新逻辑 |
|------|--------|--------|
| 字段读取 | `item.get('name')` + `item.get('net_inflow')` | `item.get('行业')` + `item.get('净额')` |
| 问题 | blockflow_cache 来自东财，字段名是中文，代码用英文读取→永远匹配不上 | 修正后通信设备=101.5亿、医药商业=-10.5亿等正确读取 |
| 单位 | 阈值50000（万）与实际亿元单位不匹配 | 统一为亿元：>5亿=90分, >1亿=75分 |

**修复4：动态权重合力评分（V13.1c 新增）**

| 项目 | 旧逻辑 | 新逻辑 |
|------|--------|--------|
| 渠道权重 | 固定4渠道(40%+25%+20%+15%) | 不可用渠道权重按比例重分配给可用渠道 |
| 合力标签 | 仅支持(n/4) | 支持(n/3)、(n/2)等动态渠道数 |
| 推送格式 | ✅/❌/➖ | +⬜不可用标记 |

#### 系统集成变更

| 文件 | 变更 |
|------|------|
| `yoga_engine_intel.py` | +`run_overnight_news()` 函数 + cmds 注册 `'overnight-news'` |
| `yoga_scheduler.py` | 调度表39→41任务：+07:50隔夜新闻(补采) +23:35隔夜新闻(晚间) |
| `yoga_scheduler.py` | TASK_TIMEOUT +`overnight-news: 120s` |
| `jaeger_capital_convergence.py` | 北向评分权重重构 + 融资日期回退 + `_prev_n_date()` 工具函数 |

*V13.1b 隔夜新闻增强+P12优化：2026-04-02 22:50 全部部署验证通过*
*V13.1c P12三轮数据源修复：2026-04-05 20:01 融资函数注入+主力字段对齐+北向降级+动态权重 全部部署验证通过*

---

### V13.0b 巡检修复（2026-03-31 21:25-21:57）

| 修复 | 描述 | 文件 |
|------|------|------|
| **Relay 单实例防护** | 启动时端口 5088 检测 + `.relay.pid` PID 锁双保险，根除历史上 relay 多实例问题 | `relay_server.py` |
| **调度器超时补齐** | 新增 finbert(120s)/volatility(120s)/signal-track(300s)/daily-report(180s) 4项超时 | `yoga_scheduler.py` |
| **叙事引擎 GARCH 注入** | `build_narrative_prompt()` 新增 `garch_ctx` 参数，18:25 GARCH 数据自动注入叙事 prompt | `jaeger_narrative_engine.py` |
| **叙事封板率板块级区分** | Prompt 新增硬规则：要求区分板块级封板率和全市场封板率 | `jaeger_narrative_engine.py` |
| **调度器 systemd 重启** | 通过 `systemctl restart yoga-scheduler` 重启，新超时配置生效 | - |

---

### V13.0 AlphaEar 智能全链路（2026-03-31 晚间）

借鉴开源项目 [RKiding/Awesome-finance-skills](https://github.com/RKiding/Awesome-finance-skills) 的「金融分析全链路思维」，补齐 YOGA 系统从情报采集到研报输出的完整闭环。

#### P4 — 社媒情绪 + 信号结构化（低成本/高回报）

| 功能 | 描述 | 文件 |
|---|---|---|
| **P4.1 社媒情绪雷达** | `jaeger_narrative_engine.py` 新增 `gather_social_sentiment()`，接入新浪财经热榜 API 采集散户关注度+情绪面，注入叙事推演 prompt | `jaeger_narrative_engine.py` |
| **P4.2 sentiment_score 标准化** | Brain JSON Schema 新增 `sentiment_score (-1.0~1.0)` 字段，强制 LLM 输出标准化情绪评分 | `yoga_brain_v3.py` |
| **P4.3 InvestmentSignal 持久化** | 新增 `save_investment_signals()`，Brain 决策后自动将结构化信号存储到 `track/signals_YYYYMMDD.json` | `yoga_brain_v3.py` |

#### P5 — 信号追踪 + 交叉验证（中等投入/高价值）

| 功能 | 描述 | 文件 |
|---|---|---|
| **P5.1 信号生命周期追踪** | 改造 `jaeger_signal_tracker.py`：自动回溯前 N 日信号的实际价格表现，标记 STRENGTHENED/WEAKENED/FALSIFIED/CORRECT_REJECT，生成 Brain 校准统计 | `jaeger_signal_tracker.py`（改造） |
| **P5.2 因子×Brain 交叉验证** | 新增 `jaeger_cross_validator.py`：读取 Pipeline 因子评分，与 Brain 判断交叉对比，一致→confidence+2，冲突→预警，注入 Brain prompt | `jaeger_cross_validator.py`（新增） |
| **P5.3 传导链 Mermaid 可视化** | `jaeger_narrative_engine.py` 新增 `generate_transmission_mermaid()`，叙事推演后自动生成 `narrative_mermaid_YYYYMMDD.md` | `jaeger_narrative_engine.py` |
| **P5 Brain 上下文注入** | `yoga_brain_v3.py` 导入 P5.1/P5.2 模块，在 `ai_decision()` 中自动获取校准反馈+交叉验证上下文，注入两段 prompt | `yoga_brain_v3.py` |

#### P6.1 — FinBERT/ONNX 新闻情绪预筛选

| 功能 | 描述 | 文件 |
|---|---|---|
| **混合评分器** | ONNX 量化模型(50%) + 中文金融关键词词典(50%) 混合评分，10/10 测试准确率 | `jaeger_finbert_scorer.py`（新增） |
| **内存优化** | 进程隔离运行（subprocess），峰值 ~250MB，完成后全释放；`enable_cpu_mem_arena=False` 关闭 ONNX 内存池 | `jaeger_finbert_scorer.py` |
| **模型配置** | DistilBERT-Multilingual INT8 量化 (130MB)，via `hf-mirror.com` 下载，存储在 `models/finbert_zh/` | VPS `/root/jaeger_base/models/` |
| **Brain 注入** | `get_sentiment_summary()` 接口供 Brain 读取当日情绪面摘要（正面/负面/中性占比+强信号列表） | `yoga_brain_v3.py` |

#### P6.3 — GARCH 波动率预测

| 功能 | 描述 | 文件 |
|---|---|---|
| **GARCH(1,1) 预测** | 纯 numpy 实现，网格搜索校准参数 → 3 日前瞻波动率预测（上证/深成/创业板） | `jaeger_volatility.py`（新增） |
| **EWMA 实时波动率** | RiskMetrics (λ=0.94) 指数加权移动平均，毫秒级计算 | `jaeger_volatility.py` |
| **历史分位数** | 当前波动率在过去 250 个交易日中的分位（极低/正常/偏高/极端），含仓位建议 | `jaeger_volatility.py` |
| **Brain 注入** | `get_volatility_context()` 接口输出「上证14.3% 分位92% 极端 → 暂停操作」| `yoga_brain_v3.py` |
| **首次实测** | 2026-03-31：上证92%分位(极端)、深成83%(偏高)、创业板68%(正常)，与 Brain env_score=46 高度一致 | — |

#### P7 — 每日投研报告

| 功能 | 描述 | 文件 |
|---|---|---|
| **报告编译** | 23:40 自动汇编当日全部数据（叙事+FinBERT+信号追踪+Mermaid+Brain决策+波动率），生成结构化 Markdown 研报 | `jaeger_daily_report.py`（新增） |
| **微信推送** | 精简版日报摘要自动推送微信 | `jaeger_daily_report.py` |
| **输出** | `reports/daily_report_YYYYMMDD.md` | — |

#### AlphaEar 全链路对标（6/6 ✅）

```
新闻采集 → 情绪打分 → 信号生成 → 信号追踪 → 传导链可视化 → 研报输出
  P4.1      P6.1/P4.2   P4.3        P5.1         P5.3          P7
   ✅          ✅         ✅          ✅            ✅           ✅
```

---

### V13.0 系统韧性三连升（2026-03-30 晚间）

#### Bug 修复

| 修复 | 描述 | 文件 |
|---|---|---|
| **Resonance 僵尸进程修复** | `yoga_engine_trade.py` 调用 `jaeger_resonance.py` 时未传 `--once`，导致每次触发都启动永不退出的循环进程（最多堆积5个）。修复：`_run("jaeger_resonance.py", "--once")` | `yoga_engine_trade.py` |

#### P0 — 数据高可用降级链

| 功能 | 描述 | 文件 |
|---|---|---|
| **block_flow 磁盘缓存兜底** | `ak_block_flow` 接口成功时自动写入 `track/blockflow_cache_{sector}.json`；AKShare超时/失败时读取4小时内磁盘缓存自动兜底 | `relay_server.py` |
| **Tushare→AKShare 降级链** | `_safe_ts_call` 4次重试全失败后，自动调用 AKShare 补拉核心股日K线 | `jaeger_data_hub.py` |
| **日度估值缓存复用** | `daily_basic` Tushare 失败时自动复用最近一次成功的缓存 | `jaeger_data_hub.py` |

#### P1 — 快慢 LLM 路由

| 功能 | 描述 | 文件 |
|---|---|---|
| **`call_ai_chain_fast()` 新增** | DeepSeek-V3（快+便宜）→ Qwen-Max（兜底），适合简单任务 | `jaeger_core.py` |
| **NewsRadar/Sentinel/Confirm 切快链** | 从 Qwen-Max 60s/次 → V3 约3s/次 | `jaeger_news_radar.py` 等 |

#### P2 — Brain 红蓝对抗代码强制执行

| 功能 | 描述 | 文件 |
|---|---|---|
| **JSON Schema 补全 + 代码强制** | bear_score `≥9` → 强制 REJECT；`≥7 且 BUY` → 降级 WATCH，标记 `p2_override` | `yoga_brain_v3.py` |

---

### 数据管线修复 + S6盘中化（V12.9，2026-03-30）

| 功能/修复 | 描述 | 文件 |
|---|---|---|
| **S6 猎人盘中实时化** | 调度时间从 18:30 盘后提前至 14:55 盘中尾盘，利用14:55收完的5分钟K线动量+AI裁决，约14:56推送微信 | `yoga_scheduler.py` |
| **datetime 三重嵌套修复** | 上一轮 `sed` 全局替换将已有的 `datetime.datetime.now()` 错误替换为 `datetime.datetime.datetime.now()`，导致管线报告生成崩溃 | `stock_pipeline.py` |
| **market_regime 正则兼容** | `parse_theme_report()` 正则只匹配 `=` 无法匹配中文 `达`（如 `above_ma5_ratio_pct达81.31%`），导致 `above_ma5_ratio` 永远为 0，仓位上限计算偏差 | `yoga_intel.py` |
| **板块映射修复** | 全球联动引擎 `SECTOR_NAME_MAP` 中 `互联网服务→互联网`（不存在）改为 `互联网服务→互联网服务`（概念板块），`保险→保险`（不存在）改为 `保险→保险Ⅱ`（东财行业板块名） | `jaeger_global_linkage.py` |
| **Resonance 超时提升** | `concept_flow`/`industry` 拉取超时从默认 8s 提升至 15s，解决大盘繁忙时 akshare 响应慢导致的间歇性失败 | `jaeger_resonance.py` |
| **消息雷达超时配置** | `news` 任务未在 `TASK_TIMEOUT` 中配置，走默认 300s 频繁被杀，新增 `news: 900s` | `yoga_scheduler.py` |
| **AI 决策超时扩容** | Brain V3 Qwen3-Thinking+Qwen-Max 双模型推理需 ~130s，将 `brain`/`brain-eve` 超时从 120s 提升至 600s | `yoga_engine_select.py` |

### 新增功能（V12.8，2026-03-29）

| 功能 | 描述 | 文件 |
|---|---|---|
| **封单趋势识别** | Scanner评分新增 `seal_trend`维度(W=15)，利用外盘量变化识别竞价诱空/真跌 | `jaeger_v28_scanner.py` |
| **封单快照缓存** | 每次扫描保存`auction_seal_cache_YYYYMMDD.json`，下次扫描读取对比计算封单变化趋势 | `jaeger_v28_scanner.py` |
| **竞价预热（09:20）** | 新建`jaeger_auction_warmup.py`，09:20独立运行存快照基线；09:25扫描时计算5分钟封单变化delta | `jaeger_auction_warmup.py`（新增）、`yoga_engine_select.py`、`yoga_scheduler.py` |

### 新增功能（V12.7，2026-03-29）

| 功能 | 描述 | 文件 |
|---|---|---|
| **情绪阶段联动** | 18:20独立调度→写入market_regime.json；Pipeline混沌期跳过S2；Brain注入emotion_phase | `jaeger_emotion_phase.py`、`stock_pipeline.py`、`yoga_brain_v3.py`、`yoga_scheduler.py` |
| **避雷板块闭环** | 5个选股器(S1/S2/S6/S7/Scanner)全部读取sector_filter.json，入口级过滤避雷板块 | `jaeger_trend_rider.py`、`jaeger_dragon_return.py`、`jaeger_hunter.py`、`strategy_s7_catalyst.py`、`jaeger_v28_scanner.py` |
| **Regime环境感知** | S6/S7/Scanner读取regime_today.json，BEAR/PANIC自动收紧或停止；S1读adaptive_params替代硬编码 | 同上 |
| **Tuner反馈闭环** | S2读取tuned_params.json中dragon_return专项参数，调谐器反馈覆盖S2 | `jaeger_dragon_return.py` |
| **黑天鹅预警注入** | Brain读取swan_watch(红/黄预警)注入env_desc，AI决策可见持仓风险事件 | `yoga_brain_v3.py` |
| **财报催化注入** | Brain读取bes_report(A级催化目标)注入env_desc，AI决策可见财报催化标的 | `yoga_brain_v3.py` |

### 新增功能（2026-03-28）

| 功能 | 描述 | 文件 |
|---|---|---|
| **Top10 进场信号监控** | Watchdog 每30分钟扫描候选股，进场/放弃信号推企微，防重复 | `jaeger_watchdog.py`（新增）、`yoga_engine_trade.py`（修改）|
| **舆情情感分析（V12.2）** | Brain 夜间决策前自动采集 cls+xueqiu 新闻，Qwen 情感评分注入 prompt | `jaeger_news_sentiment.py`（新增）、`yoga_brain_v3.py`（修改）|
| **信号逻辑追踪（V12.2）** | 每日首tick DeepSeek 评估选股逻辑是否因新消息失效，失效/削弱推送告警 | `jaeger_signal_tracker.py`（新增）、`jaeger_watchdog.py`（修改）|
| **ISQ结构化分析（V12.2）** | Brain prompt 升级为 ISQ 三层框架（信息→结构→定价）+ 传导链 + 定价判断 + 逐只分析后汇总 | `yoga_brain_v3.py`（修改）|
| **基本面数据聚合（V12.3）** | fetch_stock_data 新增 fina_indicator(ROE/营收增速/净利增速)，显式注入 AI prompt | `yoga_brain_v3.py`（修改）|
| **乖离率硬门槛（V12.3）** | 计算 MA5/MA10/MA20 乖离率，>8%自动REJECT，>5%降confidence；prompt 硬规则 | `yoga_brain_v3.py`（修改）|
| **情绪周期量化（V12.3）** | 换手率→五阶段情绪(冷淡底部/平稳/升温/过热/狂热)，量化后注入prompt | `yoga_brain_v3.py`（修改）|
| **六项决策检查清单（V12.3）** | 每只股票输出趋势/乖离/量能/基本面/情绪/板块六项✅⚠️❌检查，3项❌强制REJECT | `yoga_brain_v3.py`（修改）|
| **板块轮动+龙头识别（V12.3）** | AKShare block_flow 387个板块涨跌排行+资金流+龙头股，注入Brain prompt供checklist.sector判断 | `jaeger_sector_rotation.py`（新增）、`yoga_brain_v3.py`（修改）|
| **S7 催化剂猎手（V12.4）** | 热门板块→行业→同行业补涨股扫描，市值100-500亿+振幅≥3%+未涨停，输出短线T+1候选 | `strategy_s7_catalyst.py`（新增）、`stock_pipeline.py`（修改）|
| **Brain 双模式分析（V12.4）** | 候选标注[短线T+1]或[波段T+3~10]，AI按模式切换分析标准（乖离/威科夫/基本面权重） | `yoga_brain_v3.py`（修改）|
| **加分规则+最小输出（V12.4）** | 板块龙头+催化剂新鲜+低吸区等加分项，震荡市至少输出1只WATCH | `yoga_brain_v3.py`（修改）|
| **全球联动引擎（V12.5）** | 美股三大指数+新闻语义+汇率三通道联动→板块映射→成分股扫描，盘前+盘后双调度 | `jaeger_global_linkage.py`（新增）、`yoga_engine_intel.py`（修改）|
| **板块热度评分（V12.5）** | Pipeline读取sector_rotation，热门板块候选+涨幅×2(上限+6)，冷门板块-1.5 | `stock_pipeline.py`（修改）|
| **蓄能突破加分（V12.5）** | 读取watchlist_triggers.json，蓄能活跃票+3.0分 | `stock_pipeline.py`（修改）|
| **舆情降权（V12.5）** | 读取news_sentiment，负面score<-5→×0.8，<-3→×0.9，正面>5→+1.5 | `stock_pipeline.py`（修改）|
| **Regime子状态（V12.5）** | _detect_substate()识别退潮反抽/震荡蓄力/分化轮动/磨底筑底，注入Brain env_info | `jaeger_regime.py`（修改）、`yoga_brain_v3.py`（修改）|
| **空头对抗层（V12.5）** | Brain Prompt 规则层：bear_case/bear_score规则定义；[V13.0 P2] Schema补全+代码层强制执行 | `yoga_brain_v3.py`（修改）|
| **联动持仓预警（V12.5）** | linkage利空信号精准匹配持仓板块 → linkage_warning 字段注入Brain | `yoga_brain_v3.py`（修改）|
| **持仓风控标记（V12.5）** | 持仓在避免板块→⚠️标记（只标记不降权） | `stock_pipeline.py`（修改）|
| **筛选标准优化（V12.5）** | min_score=0(淘汰负分) + 先加分再降权 + ma5_above_ma20方向修正 + S7市值过滤 | `stock_pipeline.py`、`factor_scorer.py`、`strategy_s7_catalyst.py`（修改）|

### 已解决问题（2026-03-28 修复）

| 问题描述 | 修复内容 | 修复文件 |
|---|---|---|
| 调度器双实例运行（孤儿 nohup 进程）| 加入 PID 文件锁，启动时检测已运行实例 | `yoga_scheduler.py` |
| Brain 夜间未注入五理论信号 | extras 字典补充 `theory_detail`/`theory_summary` | `yoga_brain_v3.py` |
| yoga_state 跨日 top10 被清空 | V12.2 彻底修复：load()快速返回+跨日+legacy三层兜底，从 pipeline_report 恢复 | `yoga_state.py` |
| env_today.txt 无日期校验 | 读取时自动计算日期差，>2天降级中性环境 | `yoga_brain_v3.py` |
| factor_config 含未实现因子 | `margin_balance_change` 已注释 | `factor_backtest/factor_config.py` |

### 待处理/已知限制

| 问题 | 影响 | 备注 |
|---|---|---|
| ~~relay_server Tushare 单例代理偶发失效~~ | ~~所有接口 500~~ | V13.5c 已修复：自动重建单例+失败重试（连续3次500或连接错误触发） |
| factor_backtest 预热数据实际只有 1 天 | MA60/ATR14 等指标初期精度低 | 需重跑更长周期补数据 |
| ~~情绪因子 IC=N/A~~ | ~~无法用于个股 IC 分析~~ | V12.2 已由 DeepEar 舆情替代 |
| S2 龙回头在震荡市频繁输出 0 候选 | 候选池依赖 Feed 补充 | 震荡市正常，无需干预 |
| AI 密钥硬编码在 brain 文件顶部 | 安全风险 | 建议迁移至 config.json |
| ~~消息雷达 AI 幻觉编造涨停~~ | ~~推送错误价格走势~~ | V13.1d 已修复：三层防护（prompt约束+实际涨跌幅注入+后置自动修正） |
| ~~Monitor AI 每小时体检 Qwen-Max 超时~~ | ~~4/5次被迫降级 DeepSeek-R1~~ | V13.1d 已修复：timeout 60s→120s |
| ~~SQS 报告自 3/25 断流~~ | ~~封板质量评分缺失~~ | 已排查：S2 近期无龙回头信号时 SQS 不触发，属正常行为 |
| ~~Tushare 代理 139.196.25.182 死亡~~ | ~~12模块级联失败~~ | V13.0c 已修复：全局替换为 lianghua.nanyangqiankun.top |
| ~~调度器 finbert 19:05 被静默跳过~~ | ~~P6.1 上下文链断裂~~ | V13.0c 已修复：每任务重取时间 + 3分钟追赶窗口 |
| ~~GlobalLinkage 板块成分 akshare 被限流~~ | ~~9板块成分全空~~ | V13.0c 已修复：改用本地 basic_cache 查询 |
| akshare 东财直连被限流 | SignalTracker 备用源不可用 | 仅影响回退路径，Tushare 主路径已通 |
| Tushare 北向资金接口(`moneyflow_hsgt`/`hk_hold`)不可用 | P12 北向渠道数据为空 | V13.1c 已降级：relay akshare 回退+unavailable标记+权重重分配 |
| akshare `stock_hsgt_hist_em` 净买额全NaN(2026年) | 北向总量数据缺失 | relay缓存有旧数据时使用；无数据时自动跳过该渠道 |
| ~~P12 `_prev_n_date` 未定义~~ | ~~融资渠道永远报错~~ | V13.1c 已修复：patch_p12.py 注入逻辑缺陷 |
| ~~P12 主力资金字段名不匹配~~ | ~~板块流入永远为0~~ | V13.1c 已修复：`name`→`行业`，`net_inflow`→`净额` |
| ~~Brain Alpha 因子早晚场注入静默失败~~ | ~~Alpha标注从未生效~~ | V13.5c 已修复：晚场 `daily_df`(不存在)→`pro.daily` 独立拉取；早场补充完整注入代码 |
| ~~隔夜新闻3源完全失效(CCTV/全球指数/大宗商品=0条)~~ | ~~消息预判无数据~~ | V14.0 已修复：Tushare→新浪行情+新浪国际期货+新浪7×24快讯+同花顺(0→79条) |

---

## 十七、全球联动引擎（V12.5 新增）

### 概述

`jaeger_global_linkage.py` 实现三通道联动信号检测，自动将外围市场变动映射到 A 股板块和个股。

### 三通道信号源

| 通道 | 数据源 | 触发条件 | 联动映射 |
|---|---|---|---|
| 美股指数 | 新浪实时(道/纳/标普) | 涨跌幅 ≥ 2% | 纳暴跌→半导体/消费电子/软件/AI利空 |
| 新闻语义 | 消息雷达已有数据 | 关键词匹配(战争/制裁/降息等) | 规则映射到受影响板块 |
| 汇率变动 | 新浪美元兑人民币 | 单日波动 ≥ 0.5% | 美元涨→出口利好/进口利空 |

### 联动信号处理

- **利好信号**：受益板块 Top3 个股注入 Pipeline 候选池
- **利空信号**：不注入候选池，但作为 Brain 上下文和持仓预警
- **联动检测时机**：盘前 08:20 + 盘后 19:00（双调度）

### 信号传导路径

```
美股暴跌 → 联动引擎 → global_linkage.json
  → Pipeline: 利好板块成分股注入候选
  → Brain: market_section 追加联动上下文
  → Brain: linkage_warning 精准预警持仓
```

### 手动测试

```bash
cd /root/jaeger_base && python3 jaeger_global_linkage.py --test
cat track/global_linkage_$(date +%Y%m%d).json | python3 -m json.tool | head -40
```

---

## 十八、消息驱动决策全链路（V14.0+V14.1 新增）

### 概述

基于「A股本质是消息/政策驱动的市场」核心理念，构建从消息采集→叙事预判→竞价验证→龙头追踪→回踩信号的完整决策链。

### 全链路架构

```
23:35 隔夜新闻采集（5源汇聚，79条）
        ↓ 自动触发
23:36 消息预判（规则50+关键词 + AI补充）
        ↓ news_prediction_YYYYMMDD.json
        ↓ 预判板块: 有色金属(黄金催化), 机械(机器人催化)...
        ↓
09:25 竞价叙事确认                          ← V14.1 核心
        ├─ 拉取预判板块内股票竞价快照
        ├─ 龙头高开≥2% → 40分
        ├─ ≥3只共振高开 → 30分
        ├─ 资金集中 → 30分
        ├─ ≥60分 → CONFIRMED (资金已进场)
        └─ <60分 → REJECTED (伪催化)
        ↓ prediction_confirmed_YYYYMMDD.json
        ↓
09:26 Brain 决策（仅CONFIRMED叙事注入）
        ↓
09:26 次日确认（昨日龙头是否继续强势）
        ↓
09:45~14:30 龙头扫描（每15分钟）            ← V14.1 核心
        ├─ 板块内谁率先涨停 → 标记龙头
        ├─ 封板坚决 → 确认龙头
        └─ 跟涨股从高点回落≥3%且不破开盘价 → 推送「回踩可接」
        ↓ narrative_leaders_YYYYMMDD.json
        ↓
23:10 Pipeline 选股（仅CONFIRMED板块候选加分）
```

### 行业粒度

`basic_cache.csv` 提供 111 个行业分类，主要细分举例：

| 大类 | 细分行业 | 个股数 |
|------|---------|:------:|
| 有色 | 黄金/铜/铝/小金属 | 10/18/30/66 |
| 机械 | 专用机械/工程机械/机械基件/农用机械 | 285/38/135/13 |
| 半导体 | 半导体 | 193 |
| 软件 | 软件服务 | 281 |

### 手动测试

```bash
# V14.0 消息预判
python3 jaeger_news_predictor.py
cat track/news_prediction_$(date +%Y%m%d).json | python3 -m json.tool

# V14.1 竞价叙事确认
python3 jaeger_narrative_tracker.py confirm
cat track/prediction_confirmed_$(date +%Y%m%d).json | python3 -m json.tool

# V14.1 龙头扫描
python3 jaeger_narrative_tracker.py scan
cat track/narrative_leaders_$(date +%Y%m%d).json | python3 -m json.tool

# V14.1 次日确认
python3 jaeger_narrative_tracker.py nextday
```

---

*手册维护原则：每次 VPS 实地验证、重大版本变更后更新 | 当前数据基准日：2026-04-12*
*V16.0 盘中实时决策引擎：2026-04-12 22:50 intraday_hunter(三层漏斗)+live_risk(三层风控)+Pipeline kpl_score独立维度(0~100)+15调度任务注册 全部VPS部署验证通过（语法6/6 PASS，调度器active 88任务）*
*V15.0 开盘啦实时数据整合：2026-04-12 21:50 kaipanla_client(15个API)+kaipanla_collector(盘中守护)+deploy_kpl_patches(六模块注入)+4调度任务 全部VPS部署验证通过*
*V14.3 彻底修复选股逻辑与AI决策降级：2026-04-09 00:50 修复Pipeline排序因子权重/AI数据降级逻辑(按分级)/Qwen3超时/微信推送等5大问题 全部部署验证通过*
*V14.1 叙事确认+龙头追踪+调度冲突修复：2026-04-08 20:48 竞价确认(85分CONFIRMED)+龙头扫描+回踩3%阈值+次日确认+09:25/09:26时间槽冲突修复 全部VPS部署验证通过*
*V14.0 消息驱动架构：2026-04-08 19:54 消息预判层+LLM关键词+交叉验证+3级Fallback+数据源修复(0→79条) 全部VPS部署验证通过*
*V13.5c Relay韧性+Alpha注入修复+入库钩子：2026-04-08 12:46 Tushare单例自动重建+失败重试+Alpha晚场K线源修复(daily_df→pro.daily)+早场Alpha补充+relay SQLite异步入库 全部VPS部署验证通过*
*V13.1d 消息雷达反幻觉+Monitor超时：2026-04-07 15:21 三层防护(prompt约束+涨跌幅注入+后置修正)+Monitor timeout 60→120s 全部VPS部署验证通过*
*V13.1c P12数据源修复：2026-04-05 20:01 融资函数注入+主力字段对齐+北向降级+动态权重 全部VPS部署验证通过*
*V13.0 AlphaEar全链路：2026-03-31 21:03 P4(社媒+信号结构化)/P5(追踪+交叉验证+Mermaid)/P6.1(FinBERT 10/10准确)/P6.3(GARCH 上证92%分位验证)/P7(研报自动编译)全部部署通过*
*V13.0 系统韧性三连升：2026-03-30 22:06 P0(磁盘兜底+AKShare降级)/P1(快慢LLM路由)/P2(Bear代码强制)全部验证通过*
*V12.9 数据管线修复+S6盘中化：2026-03-30 11:28 修复7项*
*V12.9b Watchdog进场提醒全链路修复：2026-03-30 14:30 修复4项*
*V12.8 竞价封单趋势+VPS扩容：2026-03-29 22:10*
*V12.7 全系统联动断点修复：2026-03-29 20:47 16条联动验证通过*

### V12.9b 修复内容（2026-03-30 盘中热修复）

| # | 问题 | 根因 | 修复 | 文件 |
|---|------|------|------|------|
| 1 | Watchdog 盘中进场提醒从未触发 | `importlib.util.load_from_spec()` API 不存在（笔误） | 改为 `module_from_spec()` | `yoga_engine_trade.py:101` |
| 2 | Brain 决策价位不传导到 Watchdog | `save_track_record()` 只写 `pick_*.json`，不回写 `yoga_state` 的 `entry_zone` | 在 `save_track_record()` 后新增 Brain→State 回写逻辑 | `yoga_brain_v3.py:1278+` |
| 3 | Pipeline Top10 实际有20只票 | 短线池 `short_scored` 没过 `filter_and_rank`，负分票（-80分）入池 | 短线池增加 `inst_score >= min_score` 过滤 | `stock_pipeline.py:803` |
| 4 | `yoga_state` 的 `ts_code` 缺后缀 | `_normalize_code()` 只取6位数字，不加 `.SH`/`.SZ` | 写入时自动拼接交易所后缀 | `stock_pipeline.py:902` |

### Brain→State 价位回写机制（V12.9b 新增）

```
Brain 早场决策 (09:26)
  ├→ save_track_record() → track/pick_YYYYMMDD.json（已有）
  └→ [新增] Brain→State 回写:
       for pick in decision.picks:
         if pick.action in (BUY/WATCH) and entry_price > 0:
           yoga_state.top10[ts_code].entry_zone = [price*0.995, price*1.005]
           yoga_state.top10[ts_code].stop_loss = pick.stop_loss
       → yogastate.update_top10()

Watchdog 盘中 tick (每30分钟)
  ├→ 读 yoga_state top10.entry_zone
  ├→ 实时行情 vs entry_zone → 触及 → 微信推送
  └→ entry_zone=None 的票跳过（REJECT票不报警）
```

### Pipeline 分池逻辑（V12.9b 修正后）

```
collect_all_sources()
  ├ 持仓股 (positions.json)
  ├ 策略候选 (S1趋势 + S2价值 + S6猎人 + S7催化 + NR叙事)
  └ 观察列表 (watchlist)

分池评分:
  波段池 (S1/S2/S6/NR)
    → score_stocks → 板块加分 → 降权 → 舆情 → 叙事
    → filter_and_rank(min_score≥0) → 按 inst×0.5+factor×0.5 排序
    → 取 Top5

  短线池 (S7)
    → score_stocks → 板块加分 → 降权 → 舆情 → 叙事
    → [V12.9b] 过滤 inst_score < 0 的负分票
    → catalyst_score = 板块涨幅×3 + 振幅×2 + 换手适宜×5
    → 取 Top5

  合并 → 波段 Top5 + 短线 Top5 = Top10 → yoga_state
```

### V14.3 彻底修复选股逻辑与AI决策降级（2026-04-09 凌晨热修复）

| # | 问题 | 根因 | 修复 | 文件 |
|---|------|------|------|------|
| 1 | AI 降级“一刀切” | Qwen3 JSON解析失败触发兜底时，无论分数直接给 WATCH/REJECT | 利用 Pipeline 传入的 `inst_score`，按照分数智能分级判定 BUY/WATCH | `yoga_brain_v3.py` |
| 2 | Qwen3 频繁超时（Timeout） | Qwen3 深度推理 14 只候选股耗时在 3 分钟以上，原 120s 超时不够 | `timeout` 配置从 `120` 延长到 `300` | `jaeger_core.py`, `yoga_brain_v3.py` |
| 3 | Pipeline排序偏科（忽略因子） | 排序公式 `score*0.5 + factor*0.5` 导致 factor 权重不到10%被淹没 | 修正归一化权重：`score*0.7 + factor*3.0` | `stock_pipeline.py` |
| 4 | 推送报错 Http 400 | Brain 独立的推送函数硬编码了失效的旧方糖 Key | 统一跳转使用 `jaeger_core.py` 读取的 `config.json` | `yoga_brain_v3.py` |
| 5 | P2 空头防御红蓝对抗冲突 | Prompt 规定 `bear_score≥8` 降为 WATCH，而代码写的是 `≥7` | 将代码阈值由 `<7` 统一修正为 `8` | `yoga_brain_v3.py` |
| 6 | pipeline 的 source 字段丢失 | 当向后兼容写 `ai_focus.json` 时丢了关键字段 | 增加写入 `source`、`inst_grade`、`factor_score` 等 | `yoga_state.py` |

### V14.3b 数据源迁移 + 资金颗粒度升级（2026-04-11）

#### 数据源迁移（AKShare → Tushare 主路径）

| # | 模块 | 迁移内容 | 文件 |
|---|------|---------|------|
| 1 | 北向资金（资本汇聚） | AKShare `stock_hsgt_north_net_flow_in_em` → Tushare `moneyflow_hsgt`，AKShare 降为带30天新鲜度校验的兜底 | `jaeger_capital_convergence.py` |
| 2 | 北向资金（共振） | 同上，NorthboundCache 迁移至 Tushare 10日lookback | `jaeger_resonance.py` |
| 3 | 指数日线 | AKShare `stock_zh_index_daily_em` → Tushare `index_daily`，AKShare 降为兜底 | `jaeger_volatility.py` |
| 4 | 信号追踪 | 确认已以 Tushare 为主，无需改动 | `jaeger_signal_tracker.py` |

#### 金额单位 Bug 修复

| # | 问题 | 根因 | 修复 | 文件 |
|---|------|------|------|------|
| 1 | `yoga_intel` 主力净流入金额偏小1万倍 | Tushare `moneyflow.net_mf_amount` 已是万元单位，代码多除了一次10000 | 移除多余的 `/10000` | `yoga_intel.py` |

#### Brain 资金超大单/大单拆分

| # | 改动 | 说明 | 文件 |
|---|------|------|------|
| 1 | 资金流拆分展示 | `moneyflow` 接口的 `buy/sell_elg_amount`（超大单>100万/笔）和 `buy/sell_lg_amount`（大单20-100万/笔）分别计算净值和占比 | `yoga_brain_v3.py` |

**Brain 资金描述改动前后对比**：

```diff
- 【资金】10日主力净流入:-13939万 | 3日:-16207万 | 主力流出
+ 【资金】10日主力净:-13939万 | 超大单:-11044万(79%) 大单:-2895万 | 3日:-16207万(超大-7145/大-9063) | 主力流出
```

> ⚠️ 超大单/大单拆分仅用于**选股报告**（Tushare 收盘后数据），盘中哨兵实时推送仍使用腾讯行情外盘/内盘估算（无法分档）。

#### Tushare 金额单位速查（V14.3b 整理）

| 接口 | 字段 | 单位 | 备注 |
|------|------|:----:|------|
| `moneyflow` | `buy_elg_amount`, `net_mf_amount` 等 | **万元** | 超大/大/中/小单 |
| `moneyflow_hsgt` | `north_money`, `south_money` | **百万元** | 北向/南向 |
| `margin_detail` | `rzye`, `rqye` | **元** | 融资融券余额 |
| `daily_basic` | `total_mv`, `circ_mv` | **万元** | 市值 |
| `top_list` | `amount`, `buy`, `sell` | **万元** | 龙虎榜 |
