# Catalyst Hunter Revenue Plan

Generated: 2026-05-13

Status: design and acceptance plan only. This document does not authorize stock_pipeline routing, AI Gate routing, alerts, watchlists, buy decisions, or position changes.

## Goal

Use the paid Tushare realtime minute capability to create visible near-term value before the next monthly renewal.

The first product target is not automated trading. The first product target is a daily high-confidence Top 1-3 observation list with explicit veto reasons, T+1/T+2 outcome tracking, and enough evidence to decide whether the 1000 RMB monthly data cost is justified.

## Current Evidence

`catalyst_hunter` remains the most promising existing YOGA strategy source, but it is not production-ready.

Verified local artifacts:

- `track/catalyst_hunter_audit_latest.json` generated at `2026-05-09T17:46:35`.
- `track/catalyst_t1t2_replay_latest.json` generated at `2026-05-13T17:31:48`.
- `track/catalyst_hunter_shadow_latest.json` generated at `2026-05-13T19:34:04`.
- `track/catalyst_walk_forward_latest.json` generated at `2026-05-13T17:33:18`.

Historical replay reading:

- Raw `all_catalyst_hunter_t1t2`: `396` ready rows, T+2 +3% hit rate `0.5505`, T+2 -3% stop rate `0.3763`.
- Filtered `activity_pullback_shadow_t1t2`: `22` ready rows, T+2 +3% hit rate `0.8636`, T+2 +5% hit rate `0.4545`, T+2 -3% stop rate `0.0909`, average T+2 high return `7.3287%`.

Live reading:

- `catalyst_hunter_shadow_latest.json` has `actual_candidate_count=0`.
- `catalyst_walk_forward_latest.json` has `live_signal_count=0`, `ready_count=0`, and `operation_decision=continue_shadow_insufficient_live_samples`.
- Recent May `track/catalyst_hunter_202605*.json` files have zero candidates.

Conclusion:

- The raw strategy is not good enough.
- The filtered rule is promising but sample size is small.
- The current live feed has an availability problem, so the strategy cannot be promoted until it produces live candidates again.

## Strategy Thesis

The best near-term model is a high-win-rate, low-frequency confirmation model:

1. `catalyst_hunter` supplies the event or sector catalyst.
2. `activity_pullback_shadow` keeps only the historical sub-pattern with strong replay evidence.
3. KPL HTTP confirms whether the market ecology supports the signal.
4. Tushare realtime minute confirms whether price and volume still support entry timing.
5. Hard vetoes reject stale data, weak regime, failed sector support, retreating minute structure, and excessive drawdown risk.

This model should intentionally refuse most days. High win rate comes from selectivity, not from predicting every stock.

## Candidate Contract

A row can become `shadow_ready` only if all required gates pass.

Required source gates:

- Source is `catalyst_hunter`, not a market-wide proxy.
- The row matches the selected `activity_pullback_shadow` rule.
- `pct_chg` is between `-2.0` and `1.0`.
- `turnover_rate` is between `1.0` and `20.0`.
- `avg_amplitude` is between `4.0` and `8.0`.
- `total_mv_yi` is between `200.0` and `500.0`.
- `sector_chg` is between `1.5` and `3.0`.
- Sector is not blocked by `track/sector_filter.json`.

Required realtime gates:

- Tushare minute port is live and fresh for the candidate.
- Latest minute price is not breaking the declared reference level.
- Minute volume supports the move without vertical blow-off.
- VWAP or equivalent intraday reference is not lost.
- Late-day structure is not a single spike.

Required ecology gates:

- KPL HTTP data port is live or explicitly same-day usable for the relevant non-trading window.
- Market sentiment and limit-up ecology are not in obvious retreat.
- Sector or theme support is visible from KPL HTTP, when available.
- Socket data is ignored because the socket route is paused.

## Vetoes

Any veto keeps the row out of Top 1-3:

- Data freshness is stale or unknown.
- Broad market regime is weak or panic.
- Sector support disappears after the initial catalyst.
- Candidate opens too high relative to the T+1 open contract.
- Minute price loses VWAP or a declared support level.
- Late volume expands while price falls.
- Candidate already hit an overheated extension state.
- Candidate is only present through a proxy row.
- More than one required data port fails in the same observation window.

## Output Contract

The first deliverable should be a shadow-only report:

- `track/catalyst_revenue_shadow_YYYYMMDD.json`
- `track/catalyst_revenue_shadow_latest.json`

Each row should include:

- `ts_code`
- `name`
- `trade_date`
- `strategy_source`
- `shadow_status`
- `candidate_rank`
- `source_rule_evidence`
- `kpl_ecology_evidence`
- `tushare_minute_evidence`
- `veto_reasons`
- `entry_contract`
- `target_window`
- `must_not_trade`
- `must_not_alert`

Allowed statuses:

- `shadow_ready`: passes all gates and may appear in Top 1-3 observation list.
- `filtered`: source row exists but fails one or more gates.
- `invalid`: missing required data or malformed source row.
- `no_candidate`: no valid catalyst source row today.

## Acceptance Gates

Do not discuss production routing until all gates pass:

- At least `8` live trading dates.
- At least `20` live `shadow_ready` rows.
- T+2 +3% hit rate at least `0.70`.
- T+2 -3% stop rate at most `0.20`.
- No single sector contributes more than `35%` of live passing rows.
- At least two automatic data-port observer runs per day show fresh Tushare minute data.
- KPL HTTP remains usable for ecology confirmation, but KPL Socket remains excluded.

Promotion after these gates means review discussion only. It still does not authorize trading.

## Next Implementation Steps

1. Fix live availability before ranking.

   Verify whether `strategy_s7_catalyst.py` stopped producing candidates because the market genuinely lacks setups, upstream sector data changed, or filters became too strict.

2. Build a shadow merger.

   Add a small read-only script that merges `catalyst_hunter_shadow`, Tushare minute data-port evidence, and KPL HTTP data-port evidence into the new `catalyst_revenue_shadow` artifact.

3. Add live labels.

   Reuse the existing T+1/T+2 replay machinery to label only live `catalyst_revenue_shadow` rows.

4. Run for one week.

   Collect automatic observation rows from `09:35`, `10:30`, `13:30`, and `14:50`.

5. Send to Claude for adversarial audit.

   Claude should review future leakage, overfitting, source availability, data freshness, accidental production routing, and whether the monthly data spend is producing actionable information.

## Claude Audit Prompt

```text
Please act as an adversarial strategy audit reviewer for the YOGA local A-share research system.

Review only:
- jaeger_base/docs/catalyst_hunter_revenue_plan_20260513.md
- jaeger_base/strategy_s7_catalyst.py
- jaeger_base/yoga_catalyst_hunter_shadow.py
- jaeger_base/yoga_catalyst_t1t2_replay.py
- jaeger_base/yoga_catalyst_walk_forward.py
- the latest local track artifacts explicitly provided for catalyst_hunter, Tushare realtime minute, and KPL HTTP data ports

Focus on:
- Whether the proposed high-win-rate model has future leakage.
- Whether historical replay evidence is overfit or too small.
- Whether the May live zero-candidate issue blocks the plan.
- Whether Tushare realtime minute data is used only for confirmation, not hindsight.
- Whether KPL HTTP evidence can safely confirm ecology while KPL Socket remains paused.
- Whether any path can accidentally route this into stock_pipeline, AI Gate, alerts, watchlists, or trades.
- Whether the acceptance gates are sufficient before discussing production routing.

Do not rewrite the whole system.
Return only concrete blockers, required fixes, and the minimum acceptance checks needed before live shadow or production discussion.
```
