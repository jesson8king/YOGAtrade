# Strategy Shadow Research Plan: trend_rider_v2 and hunter_v2

Generated: 2026-05-10

Status: research only. This plan does not authorize pipeline routing, AI Gate routing, alerts, watch decisions, buy decisions, or position changes.

## Context

The latest strategy audit left `catalyst_hunter` as the only currently promising research direction. The other strategy sources did not have enough verified edge to stay in the active candidate path.

Current posture:

- `catalyst_hunter`: keep observing in isolated shadow mode.
- `trend_rider`: rebuild as a nearly new trend-up strategy before any replay.
- `hunter`: redefine as a narrow intraday-to-tail T+1/T+2 strategy before replay.
- `narrative_mining`: stopped as an active candidate source.
- `global_linkage`: stopped as an active candidate source.

## Hard Boundaries

- Do not connect either new strategy to `stock_pipeline.py` active output until replay gates pass.
- Do not route either strategy to `yoga_brain_v3.py`, AI Gate, Confluence, Confirm, alerts, watchlists, or positions.
- Do not reuse historical audit win rate as proof of forward edge.
- Do not tune thresholds after seeing replay results without marking the replay as exploratory.
- Do not mix `catalyst_hunter` evidence into either strategy's pass/fail decision.

## trend_rider_v2

### Thesis

`trend_rider_v2` should capture stocks already in a confirmed upward structure, where a short pullback or consolidation resumes upward within T+1 to T+5.

This is not a simple moving-average cross strategy. The old S1 idea is retained only as intent: trend-up stocks, not first-day breakouts and not high-volume exhaustion.

### Candidate Contract

Required candidate state:

- Market regime is not weak.
- Sector is stronger than the broad market on the same day and over the recent short window.
- Stock has an established upward structure.
- Current day is a controlled pullback, restart, or low-volatility continuation.
- Overheat and distribution vetoes are absent.

### Required Features

- `trade_date`
- `ts_code`
- `name`
- `close`
- `pct_chg`
- `vol`
- `amount`
- `turnover_rate`
- `ma5`
- `ma10`
- `ma20`
- `ma20_slope`
- `volume_ratio_5`
- `return_5d`
- `return_20d`
- `sector`
- `sector_chg`
- `sector_return_3d`
- `index_return_1d`
- `index_return_3d`
- `upper_shadow_ratio`
- `drawdown_from_20d_high`

If a feature is unavailable, the row must be marked `invalid_missing_feature`; it must not be silently accepted.

### Shadow Rules

Positive gates:

- `ma5 > ma10 > ma20`.
- `ma20_slope > 0`.
- `close >= ma20`.
- `sector_return_3d > index_return_3d`.
- `volume_ratio_5 >= 1.1 and volume_ratio_5 <= 2.2`.
- `drawdown_from_20d_high >= 2.0`, unless the stock is in a low-volatility continuation bucket.

Veto gates:

- `return_5d > 18.0`.
- `return_20d > 45.0`.
- `upper_shadow_ratio > 0.45`.
- `turnover_rate` is extreme relative to the stock's recent baseline.
- Close is below `ma10` with volume expansion.
- Sector is fading into close.
- Market regime is weak or risk-off.

### Output

Write only shadow artifacts:

- `track/trend_rider_v2_shadow_YYYYMMDD.json`
- `track/trend_rider_v2_replay_latest.json`

Each row must include:

- `shadow_status`: `shadow_ready`, `filtered`, or `invalid`.
- `trend_score`
- `pullback_quality`
- `sector_confirm`
- `overheat_risk`
- `veto_reasons`
- `entry_contract`
- `target_window`
- `source_features`

### Replay Contract

Entry:

- Primary: T+1 open.
- Secondary: T+1 controlled pullback zone, only if that price can be reconstructed from historical OHLC without intraday future leakage.

Exit window:

- Measure T+3 and T+5.

Targets:

- Primary hit: high reaches +3.0% from entry before stop.
- Secondary hit: high reaches +5.0% from entry before stop.

Risk:

- Stop event: low reaches -3.0% from entry.
- Close-risk event: T+5 close return is negative while no +3.0% hit occurred.

Minimum evidence for promotion from research to forward shadow:

- At least 90 trading days covered.
- At least 80 `shadow_ready` rows.
- T+3 +3.0% hit rate >= 58%.
- T+5 +3.0% hit rate >= 62%.
- T+5 -3.0% stop rate <= 25%.
- No single sector contributes more than 35% of all passing rows.

Promotion after replay means live shadow only. It still does not authorize active routing.

## hunter_v2

### Thesis

`hunter_v2` should be a narrow intraday-to-tail strategy:

1. Intraday module discovers real-time sector or stock strength.
2. Tail module confirms whether the setup still has T+1/T+2 continuation potential.
3. Only tail-confirmed rows enter replay as `shadow_ready`.

The original S6 Hunter and `jaeger_intraday_hunter.py` should not be treated as interchangeable. The new design uses intraday discovery as a precondition and tail confirmation as the executable research signal.

### Candidate Contract

Required candidate state:

- Intraday sector anomaly exists before tail confirmation.
- Stock participates in the sector move and does not show late-day distribution.
- Pullback or consolidation holds a meaningful intraday reference level.
- Tail strength appears after 14:30 and does not rely on a one-minute spike.
- Signal is intended for T+1 to T+2 only.

### Required Features

- `trade_date`
- `ts_code`
- `name`
- `sector`
- `intraday_discovery_time`
- `sector_anomaly_count`
- `sector_strength_score`
- `stock_relative_strength`
- `vwap_position`
- `late_volume_ratio`
- `five_min_momentum`
- `tail_return_pct`
- `upper_shadow_ratio`
- `fund_flow_score`
- `large_order_acceptance`
- `index_tail_risk`

If intraday features are missing, the row must be `discover_only` or `invalid_missing_intraday`; it cannot be promoted to `shadow_ready`.

### Shadow Rules

Discovery gates:

- Sector anomaly appears at least twice, separated by time.
- Sector strength is confirmed by more than one stock.
- Stock is in the leading or first-following group within the sector.

Tail confirmation gates:

- Confirmation time is after 14:30.
- Stock holds VWAP or another declared intraday reference level.
- Five-minute momentum turns positive into tail.
- Late volume is supportive but not a vertical blow-off.
- Fund flow or large-order acceptance is positive.

Veto gates:

- Sector fades after 14:30.
- Index turns sharply weak after 14:30.
- Stock prints a long upper shadow into close.
- Late volume expands while price falls.
- Signal is based on a single spike without sustained participation.

### Output

Write only shadow artifacts:

- `track/hunter_v2_discoveries_YYYYMMDD.json`
- `track/hunter_v2_shadow_YYYYMMDD.json`
- `track/hunter_v2_replay_latest.json`

Statuses:

- `discover_only`: interesting intraday discovery but not tail-confirmed.
- `tail_confirmed`: tail setup passed structure checks.
- `shadow_ready`: tail-confirmed and replay-eligible.
- `filtered`: failed one or more gates.
- `invalid`: missing required data.

Each `shadow_ready` row must include:

- `discovery_reason`
- `tail_confirm_reason`
- `entry_contract`
- `target_window`
- `veto_reasons`
- `intraday_feature_snapshot`
- `tail_feature_snapshot`

### Replay Contract

Entry:

- Primary: T+1 open.
- Secondary: T+1 low-buy zone only if defined before replay and reconstructable from daily or intraday history.

Exit window:

- T+1 to T+2.

Targets:

- Primary hit: high reaches +3.0% from entry before stop.
- Secondary hit: high reaches +5.0% from entry before stop.

Risk:

- Stop event: low reaches -3.0% from entry.
- Failure event: no +3.0% hit by T+2 and T+2 close return <= 0.

Minimum evidence for forward shadow:

- At least 8 trading days with valid intraday discovery artifacts.
- At least 30 `shadow_ready` rows.
- T+2 +3.0% hit rate >= 65%.
- T+2 -3.0% stop rate <= 25%.
- At least 60% of `shadow_ready` rows have complete intraday feature snapshots.

Promotion after replay means live shadow only. It still does not authorize active routing.

## Shared Acceptance Rules

Replay passes only if:

- Data lineage is explicit.
- Entry price can be reconstructed without future leakage.
- All missing required features are counted.
- Results include raw, filtered, invalid, and shadow-ready counts.
- Sample rows are retained for manual inspection.
- Sector concentration is reported.
- A failed replay does not delete the strategy; it freezes it until design revision.

Replay fails immediately if:

- Any target or stop is calculated from data unavailable at signal time.
- Missing features are treated as passing defaults.
- Strategy rows are routed into active pipeline output.
- A single sector or theme explains most of the apparent edge.
- Results cannot be reproduced from local artifacts.

## Next Implementation Step

The next code step should be a read-only replay scaffold for one strategy at a time:

1. Build `trend_rider_v2` feature extraction and replay first if daily data is enough.
2. Build `hunter_v2` only after confirming intraday artifacts contain the required timestamps and feature snapshots.

Do not implement both scripts in one large patch.
