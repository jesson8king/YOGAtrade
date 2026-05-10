# hunter_v2 Collector Gap Note

Generated: 2026-05-10

Status: replay blocked. Do not build `hunter_v2` replay from current artifacts.

## Audit Result

Artifact audit output:

- `track/hunter_v2_artifact_audit_latest.json`
- `operation_decision`: `collector_gap_do_not_replay`
- `can_build_hunter_v2_replay`: `false`

## Blockers

- `track/intraday_hunter/` has discovery files but no `signals_YYYYMMDD.json` files.
- `track/intraday_hunter/` has no `pullback_pool_YYYYMMDD.json` files.
- Intraday discovery files record newly found sectors, not repeated same-day sector anomaly confirmations.
- Tail Hunter saves AI plan rows, but not the signal-time feature snapshot used before AI.
- Tail Hunter does not persist 5-minute momentum snapshot, fund-flow snapshot, structure snapshot, VWAP/reference-level status, large-order acceptance, or index tail risk.
- Tail Hunter plan rows lack `generated_at` or tail confirmation time.
- Current tail Hunter rows cannot be joined to intraday discoveries by stock-level sector state.

## Required Shadow Collector Fields

Before replay, add a shadow-only collector that writes one row per candidate with:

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
- `tail_confirm_time`
- `shadow_status`
- `veto_reasons`

## Next Step

Build only a shadow collector first. A conservative collector now exists:

- `yoga_hunter_v2_shadow_collector.py`
- `track/hunter_v2_shadow_YYYYMMDD.json`
- `track/hunter_v2_shadow_latest.json`

Current collector behavior:

- It consolidates existing `intraday_hunter` discoveries and `hunter_candidates`.
- It marks rows with missing signal-time snapshots as `invalid_missing_snapshot`.
- It keeps sector-only discoveries as `sector_discovery_only`.
- It must produce `shadow_ready_count = 0` until real signal-time snapshots exist.

Future collector extension must keep these boundaries:

- Suggested output: `track/hunter_v2_shadow_YYYYMMDD.json`
- It must not push WeChat.
- It must not inject Top10.
- It must not inject watchlist.
- It must not call AI Gate.
- It must not affect `hunter_candidates_YYYYMMDD.json`.

Replay should start only after at least 8 trading days and 30 `shadow_ready` rows exist with complete signal-time snapshots.
