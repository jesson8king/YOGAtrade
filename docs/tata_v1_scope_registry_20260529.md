---
schema_version: tata_v1_scope_registry_v1
trade_date: 2026-05-29
source: yoga_scheduler.py
status: documentation_only
---

# TATA V1 Scope Registry

## Purpose

This registry classifies the current scheduler-visible tasks into TATA V1 scope categories.

It is documentation only. It does not change `yoga_scheduler.py`, task timing, push routing, or runtime behavior.

Categories:

- `core`: part of the TATA V1 spine.
- `watch`: visible in TATA V1, but conservative or supporting.
- `shadow`: research/validation only; never treated as TATA core.
- `excluded`: not part of TATA V1 views or push budgets.

## Core Tasks

These tasks are the TATA V1 spine.

| Time | Name | Method |
|---|---|---|
| 09:26 | Gemini剧本校验基线 | `yoga_opening_scenario_validator.py run --date today --phase t0925 --write` |
| 09:36 | Gemini剧本校验快照 | `yoga_opening_scenario_validator.py run --date today --phase t0935 --fetch-live --write --push --push-policy critical` |
| 09:46 | Gemini剧本校验汇总 | `yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --push --push-policy summary` |
| 10:06 | Gemini剧本前瞻(10:05) | `yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --push --push-policy balanced` |
| 10:36 | Gemini剧本前瞻(10:35) | `yoga_opening_scenario_validator.py run --date today --phase t1035 --fetch-live --write --push --push-policy balanced` |
| 11:06 | Gemini剧本前瞻(11:05) | `yoga_opening_scenario_validator.py run --date today --phase t1105 --fetch-live --write --push --push-policy balanced` |
| 13:36 | Gemini剧本前瞻(13:35) | `yoga_opening_scenario_validator.py run --date today --phase t1335 --fetch-live --write --push --push-policy balanced` |
| 14:06 | Gemini剧本前瞻(14:05) | `yoga_opening_scenario_validator.py run --date today --phase t1405 --fetch-live --write --push --push-policy balanced` |
| 14:51 | Gemini剧本前瞻(14:50) | `yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --push --push-policy balanced` |
| 09:33 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 09:41 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 09:49 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 10:17 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 10:23 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 10:47 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 11:17 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 13:17 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 13:47 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 14:17 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 14:37 | 盘中紧急事件哨兵 | `yoga_intraday_urgent_sentinel.py run --date today --write --push` |
| 15:03 | 盘中异动真值回填 | `factor_backtest/intraday_truth_loop.py --date today` |
| 15:04 | Gemini剧本准确性追踪 | `yoga_gemini_scenario_accuracy_tracker.py build --date today --fetch-live --write` |
| 19:30 | 数据港每日复盘 | `yoga_data_harbor_daily_review.py build --stage first --write --push` |
| 20:30 | 数据港每日复盘(刷新) | `yoga_data_harbor_daily_review.py build --stage refresh --write --push` |
| 20:35 | 数据港晚间AI观察 | `yoga_data_harbor_55_analysis.py build --write --push` |
| 20:42 | 数据港AI准确率报告 | `yoga_data_harbor_ai_accuracy_report.py build --write` |

## Watch Tasks

These tasks are visible to TATA V1 but should be labeled as supporting or conservative.

| Time | Name | Method | Reason |
|---|---|---|---|
| 07:48 | rsync盘前同步 | `intel.rsync-vps` | data sync |
| 07:50 | 隔夜新闻采集 | `intel.overnight-news` | data/brief context only |
| 07:55 | 晨间预判(P2) | `intel.overnight-predict` | context, not an alert source |
| 08:16 | 资金合力检测(P12) | `intel.capital-convergence` | context |
| 08:20 | 盘前情报编译 | `intel.morning` | context |
| 08:35 | 系统巡检 | `intel.doctor` | runtime/data health |
| 09:15 | KPL竞价预热 | `intel.kpl-auction-warmup` | KPL context |
| 09:16 | KPL观察清单 | `kpl_observation_acceptance.py build-watchlist --write` | KPL observation line |
| 09:23 | KPL竞价快照 | `intel.kpl-auction-snapshot` | KPL context |
| 09:24 | DaBanList探针 | `kpl_dabanlist_smoke.py` | KPL data health |
| 09:20 | 开盘人工建议竞价预判 | `yoga_opening_manual_advice_guard.py run --phase auction --write` | manual guard qualification only |
| 09:26 | KPL锁王预警 | `kpl_lock_king_live_guard.py run --phase LOCK_WATCH --write` | manual-only KPL execution watch |
| 09:26 | KPL观察验收(竞价) | `kpl_observation_acceptance.py confirm --stage auction --write` | KPL observation line |
| 09:30 | 开盘人工建议守护 | `yoga_opening_manual_advice_guard.py run --phase opening --write --once` | position/manual guard context |
| 09:30 | KPL采集启动 | `intel.kpl-collector-start` | KPL data collection |
| 09:31 | KPL锁王形成提醒 | `kpl_lock_king_live_guard.py run --phase LOCK_FORMING --write` | manual-only KPL execution watch |
| 09:35 | KPL锁王执行提醒 | `kpl_lock_king_live_guard.py run --phase LOCK_EXECUTION --write` | manual-only KPL execution watch |
| 09:35 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --push-watch-summary --auto-pro-review` | position observation line |
| 10:05 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 10:35 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 11:05 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 13:35 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 14:05 | 持仓盘中监控 | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 14:50 | 持仓盘中监控(尾盘) | `factor_backtest/intraday_watch.py --date today --auto-pro-review` | position observation line |
| 09:46 | KPL观察验收(分时) | `kpl_observation_acceptance.py confirm --stage minute --write` | KPL observation line |
| 09:47 | KPL锁王确认提醒 | `kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write` | manual-only KPL execution watch |
| 09:50 | KPL观察验收(补跑) | `kpl_observation_acceptance.py confirm --stage minute-late --write` | KPL observation line |
| 09:51 | KPL锁王确认补提醒 | `kpl_lock_king_live_guard.py run --phase LOCK_CONFIRMED --write` | manual-only KPL execution watch |
| 15:01 | 盘中指导收盘补写 | `yoga_intraday_guidance_recorder.py close-supplement --date today --write` | intraday guidance end-of-day supplement |
| 09:52 | KPL全量接口探针(上午开盘) | `yoga_kpl_interface_deep_review.py probe --window morning_open --write` | data health |
| 09:58 | 关注股消息证据层 | `yoga_focus_news_context.py build --date today --session morning --write --gateway` | context |
| 09:47 | Gemini剧本先验对比(09:45) | `yoga_opening_scenario_validator.py run --date today --phase t0945 --fetch-live --write --compare-prior-context` | prior-context validation support |
| 10:07 | Gemini剧本先验对比(10:05) | `yoga_opening_scenario_validator.py run --date today --phase t1005 --fetch-live --write --compare-prior-context` | prior-context validation support |
| 10:33 | Tushare分钟价量确认 | `yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN` | data health |
| 11:28 | KPL HTTP午间探针 | `kpl_http_realtime_smoke.py` | data health |
| 11:29 | KPL HTTP午间探针(复验) | `kpl_http_realtime_smoke.py` | data health |
| 11:31 | 数据港午间数据口刷新 | `yoga_data_port_observer.py build --observer-window midday_pre_review --ts-code AUTO --freq 1MIN --stock-id AUTO` | data health only |
| 11:34 | KPL板块竞价午间留痕 | `kaipanla_collector.py sector_auction` | data trace |
| 11:46 | 关注股消息证据层(午间) | `yoga_focus_news_context.py build --date today --session midday --write --gateway` | context |
| 13:05 | KPL全量接口探针(下午开盘) | `yoga_kpl_interface_deep_review.py probe --window afternoon_open --write` | data health |
| 14:33 | Tushare分钟价量确认 | `yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN` | data health |
| 14:52 | Gemini剧本先验对比(14:50) | `yoga_opening_scenario_validator.py run --date today --phase t1450 --fetch-live --write --compare-prior-context` | prior-context validation support |
| 15:02 | Tushare分钟价量确认 | `yoga_data_port_adapters_tushare_rt.py build --from-accelerated-watch-set --freq 1MIN` | data health |
| 15:06 | Gemini剧本先验汇总(5日) | `yoga_opening_scenario_prior_compare_summary.py build --date today --lookback-days 5 --write` | prior-context validation support |
| 15:05 | KPL采集汇总 | `intel.kpl-collector-stop` | KPL data collection |
| 15:10 | 盘后复盘(V27) | `kpl_post_review.py` | KPL review |
| 15:10 | 每日状态快照 | `intel.state-snapshot` | state/position context |
| 15:10 | rsync收盘同步 | `intel.rsync-vps` | data sync |
| 15:15 | KPL数据归档 | `intel.kpl-archive` | KPL data archive |
| 15:23 | KPL全量接口探针(收盘后) | `yoga_kpl_interface_deep_review.py probe --window post_close --write` | data health |
| 15:36 | KPL接口两日汇总 | `yoga_kpl_interface_deep_review.py build --write --push --lookback-trade-days 2 --push-min-trade-days 2` | data health/review |
| 16:00 | 盘后新闻快采 | `intel.post-market-news` | context |
| 16:30 | 增减持监测(V14.1) | `intel.holder-monitor` | fundamental context placeholder |
| 16:35 | 概念板块缓存(V14.1) | `intel.concept-cache` | data/context cache |
| 17:00 | 盘后数据刷新 | `intel.data` | data refresh |
| 17:06 | 盘中指导真值回填 | `yoga_intraday_guidance_truth_resolver.py build-window --date today --lookback-trade-days 2 --write` | intraday guidance truth backfill |
| 18:20 | 情绪阶段判断 | `intel.emotion` | market context |
| 18:25 | 波动率预测(P6.3) | `intel.volatility` | market context |
| 19:00 | 盘后情报编译 | `intel.evening` | context |
| 19:12 | 新闻情绪评分(P6) | `intel.finbert` | news sentiment context |
| 19:14 | 关注股消息证据层(盘后) | `yoga_focus_news_context.py build --date today --session postclose --write --gateway` | context |
| 19:18 | 市场叙事推演 | `intel.narrative` | market narrative context |
| 19:26 | 数据港市场情报(首版) | `yoga_data_harbor_market_intel.py build --stage first --write` | Data Harbor market intel support |
| 19:27 | 资金合力检测(P12) | `intel.capital-convergence` | context |
| 20:10 | 收盘巡检 | `intel.doctor` | runtime/data health |
| 20:19 | 数据契约校验(P0) | `intel.schema-guard` | data contract health |
| 20:26 | 数据港市场情报(刷新) | `yoga_data_harbor_market_intel.py build --stage refresh --write` | Data Harbor market intel support |
| 20:32 | 加速进化影子账本 | `yoga_accelerated_evolution.py build --write` | review support |
| 20:34 | 加速进化验收看板 | `yoga_accelerated_evolution_dashboard.py build --write` | review support |
| 20:36 | KPL锁王执行线账本 | `kpl_lock_king_execution_ledger.py build --write` | KPL review |
| 23:48 | 系统清理 | `intel.cleanup` | runtime hygiene |

## Shadow Tasks

These tasks are research or validation lines. They may appear in TATA review views with shadow labels, but they must not be treated as core TATA alerts.

| Time | Name | Method | Reason |
|---|---|---|---|
| 09:33 | 三主线证据包(早) | `yoga_three_line_evidence_builder.py build --trigger-time 09:33 --write` | trial evidence |
| 09:34 | 三主线AI裁决(早shadow) | `yoga_three_line_adjudicator.py run --trigger-time 09:33 --write` | shadow |
| 09:35 | 三主线方糖闸门(早shadow) | `yoga_three_line_fangtang_guard.py run --trigger-time 09:33 --allow-push --write` | shadow channel only; never TATA main push |
| 09:37 | 三主线证据包(执行) | `yoga_three_line_evidence_builder.py build --trigger-time 09:37 --write` | trial evidence |
| 09:38 | 三主线AI裁决(执行shadow) | `yoga_three_line_adjudicator.py run --trigger-time 09:37 --write` | shadow |
| 09:39 | 三主线方糖闸门(执行shadow) | `yoga_three_line_fangtang_guard.py run --trigger-time 09:37 --allow-push --write` | shadow channel only; never TATA main push |
| 09:45 | 三主线证据包(收束) | `yoga_three_line_evidence_builder.py build --trigger-time 09:45 --write` | trial evidence |
| 09:46 | 三主线AI裁决(收束shadow) | `yoga_three_line_adjudicator.py run --trigger-time 09:45 --write` | shadow |
| 09:48 | 三主线方糖闸门(收束shadow) | `yoga_three_line_fangtang_guard.py run --trigger-time 09:45 --allow-push --write` | shadow channel only; never TATA main push |
| 10:20 | hunter-cycle | `intel.hunter-cycle` | research |
| 10:50 | hunter-cycle | `intel.hunter-cycle` | research |
| 13:20 | hunter-cycle | `intel.hunter-cycle` | research |
| 13:50 | hunter-cycle | `intel.hunter-cycle` | research |
| 14:20 | hunter-cycle | `intel.hunter-cycle` | research |
| 15:10 | hunter-review | `intel.hunter-review` | research |
| 17:29 | SBVB真值回放 | `intel.sbvb-replay` | SBVB shadow validation |
| 18:35 | AI判断回测(V24) | `jaeger_judgement_backtest.py` | AI judgement validation |
| 17:31 | 催化T1T2回放 | `intel.catalyst-t1t2-replay` | catalyst validation |
| 17:33 | 催化前向验收 | `intel.catalyst-walk-forward` | validation gate for catalyst promotion; not a catalyst signal |
| 19:58 | S7催化剂猎手 | `select.s7-catalyst` | catalyst raw source, shadow only |
| 20:01 | 催化影子扫描 | `intel.catalyst-shadow` | catalyst shadow |
| 20:22 | SBVB影子扫描 | `intel.sbvb-shadow` | SBVB shadow-only scan |
| 20:37 | 三主线统一真值账本 | `yoga_truth_ledger.py build --write` | trial validation |
| 20:38 | 三主线AI裁决验收 | `yoga_three_line_adjudication_backtest.py build --write` | trial validation |

## Excluded Tasks

These tasks are not part of TATA V1 core/watch/shadow views. They may remain in scheduler, but TATA V1 should not use them for main views, push budgets, or core truth scoring.

| Time | Name | Method | Reason |
|---|---|---|---|
| 09:20 | 竞价快照预热 | `select.auction-warmup` | old selection chain |
| 09:24 | 叙事确认(竞价) | `intel.narrative-confirm` | legacy narrative chain |
| 09:25 | 竞价扫描 | `select.scan` | old selection chain |
| 09:25 | V23竞价否决 | `intel.auction-veto` | V23 experiment |
| 09:26 | 次日确认 | `intel.nextday-confirm` | legacy next-day confirmation |
| 09:26 | KPL竞价裁决 | `intel.kpl-auction-judge` | legacy KPL auction decision |
| 09:27 | AI决策(早) | `select.brain` | legacy decision chain |
| 10:00 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 10:30 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 11:00 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 13:15 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 13:45 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 14:15 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 14:45 | 龙头扫描 | `intel.leader-scan` | legacy scan |
| 10:02 | 共振检测 | `trade.resonance` | legacy trade line |
| 11:02 | 共振检测 | `trade.resonance` | legacy trade line |
| 13:32 | 共振检测 | `trade.resonance` | legacy trade line |
| 14:32 | 共振检测 | `trade.resonance` | legacy trade line |
| 14:55 | S6 猎人 | `select.strategy-s6` | old hunter selection |
| 17:08 | V22模式扫描 | `intel.pattern-scan` | V22 experiment |
| 17:12 | 绩效回写(V17.3) | `intel.performance` | legacy performance tracking |
| 17:15 | 预测验证(V20) | `intel.prediction-verify` | legacy prediction validation |
| 17:22 | 模拟盘更新(P2) | `intel.paper-trading` | legacy paper-trading line |
| 17:23 | 信号验证写回 | `intel.pick-result` | legacy pick feedback |
| 17:35 | V22龙虎榜跟单 | `intel.shadow-trade` | V22 experiment |
| 18:30 | V22龙虎榜重试 | `intel.shadow-trade` | V22 experiment |
| 19:55 | 信号追踪(P5.1) | `intel.signal-track` | legacy signal lifecycle |
| 20:00 | K线图渲染(V18.1) | `intel.kline-render` | legacy visual support |
| 20:05 | 自进化分析(V16.0) | `intel.evolution` | legacy evolution report |
| 20:08 | Hermes认知维护 | `intel.hermes-daily` | legacy memory maintenance |
| 20:12 | 持仓回测(V20.2) | `intel.position-backtest` | legacy position backtest |
| 20:17 | 回测聚合(V20.2) | `intel.backtest-hub` | legacy backtest hub |
| 20:03 | V23信号富化 | `intel.signal-enrich` | V23 experiment |
| 22:30 | Feed编译 | `intel.feed-sync` | legacy feed pipeline |
| 22:35 | 威科夫锚点(V24) | `yoga_wyckoff_anchor.py` | legacy feed pipeline |
| 22:45 | Watchlist精简 | `select.prune` | legacy watchlist chain |
| 23:00 | 训练数据编译(V20) | `intel.training-compile` | legacy training compiler |
| 23:08 | V28量化预热 | `yoga_quant_warmup.py` | legacy quant warmup |
| 23:12 | V22三河汇流 | `intel.confluence` | V22 experiment |
| 17:25 | V29真值回填 | `yoga_truth_recorder.py record` | V29 experiment |
| 17:40 | V29 Shadow 打分 | `yoga_shadow_quant_scorer.py` | V29 experiment |
| 23:50 | V29 XGBoost 重训 | `yoga_xgb_trainer.py train` | V29 experiment |
| 23:10 | 选股管线 | `select.pipeline` | old stock pipeline |
| 23:25 | 晚场终审 | `select.opus-brain` | legacy decision chain |
| 23:30 | AI决策(晚) | `select.brain-eve` | legacy decision chain |
| 17:25 | V23真值验证 | `intel.distill-verify` | V23 experiment |
| 23:40 | V23蒸馏纠偏 | `intel.distill-correct` | V23 experiment |
| 23:50 | V23交叉验证 | `intel.distill-cross` | V23 experiment |
| 23:55 | 每日投研报告(P7) | `intel.daily-report` | replaced by Data Harbor review |
| 11:33 | 午间快讯雷达留痕 | `jaeger_intraday_radar.py --no-push` | legacy radar, retained as trace only |
| 21:00 | V25因子回测 | `yoga_factor_monthly.py` | offline research |

## Explicitly Removed From TATA Scheduled Scope

These modules may exist in the repository, but their scheduled midday pushes are not current TATA V1 tasks:

- `yoga_data_harbor_midday_review.py build --write --push`
- `yoga_data_harbor_midday_55_analysis.py build --write --push`

## First Runtime View Rule

The first `track/tata_v1/` runtime view should:

- include `core`, `watch`, and `shadow` sections separately
- hide `excluded` tasks from the main view
- never write to `track/alert_state/strong_alert_state_YYYYMMDD.json`
- never send push notifications
- watermark all `shadow` rows
- state that KPL, position, and catalyst observations do not upgrade Gemini alert-state directly
- record scheduler latency drift for dense morning windows before any push-profile decision
