# catalyst_hunter Win-Rate Playbook

## Scope

This playbook applies only to the `catalyst_hunter` line and only to the proven replay contract below.
It does not authorize BUY, broker routing, automated execution, or reuse of old mixed-chain modules.

## Fixed Contract

- Signal is generated on `T`.
- Entry contract is `T+1 open`.
- Evaluation window is `T+1` to `T+2`.
- Primary success target is `+3%`.
- Secondary stretch target is `+5%`.
- Drawdown must be judged before target is reached.

## Why This Contract Stays Fixed

- The strongest historical evidence is the `activity_pullback_shadow` subset under the `T+1/T+2` replay contract.
- Do not switch to intraday chase, tail chase, entry-zone dip buying, or same-day follow-up logic.
- Changing the contract means reopening validation from zero.

## Fastest Win-Rate Improvements

1. Use only the replay-selected shadow subset, not all raw `catalyst_hunter` candidates.
2. Keep the proven rule box unchanged:
   - `pct_chg`: `-2.0` to `+1.0`
   - `turnover_rate`: `1.0` to `20.0`
   - `avg_amplitude`: `4.0` to `8.0`
   - `total_mv`: `200` to `500`
   - `sector_chg`: `1.5` to `3.0`
3. Judge the line first by `T+2 hit +3%`, not by `+5%`.
4. Reduce use during weaker late-phase market conditions instead of widening the rule box.
5. Prefer sector white-listing over adding more names. Cut weak sectors before changing stock-level logic.

## Anti-Drift Rules

- Do not widen filters because a theme feels strong on a given day.
- Do not mix `intel_auto`, `feed-sync`, old `ai_focus`, or `stock_pipeline` outputs into this line.
- Do not use old mixed-chain Top10 as evidence for `catalyst_hunter`.
- Do not treat replay strength as live acceptance. Live walk-forward remains separate.

## Operating Interpretation

- `activity_pullback_shadow` replay strength means the filtered subset is promising.
- It does not mean the full raw `catalyst_hunter` universe is strong.
- It does not mean the strategy is accepted for automated operation.
- Current operational stance remains `shadow_only_keep_observing`.

## Current Evidence Snapshot

- Full raw `catalyst_hunter`:
  - `ready_count = 460`
  - `hit_3pct_t2_rate = 55.87%`
  - `hit_5pct_t2_rate = 34.57%`
  - `avg_t2_close_return_pct = 1.50%`
- `activity_pullback_shadow` subset:
  - `ready_count = 39`
  - `hit_3pct_t2_rate = 76.92%`
  - `hit_5pct_t2_rate = 41.03%`
  - `avg_t2_close_return_pct = 3.13%`
  - `avg_t2_window_max_drawdown_pct = -2.07%`

## Default Decision

If the goal is to raise win rate quickly, narrow the sample before changing the strategy.
