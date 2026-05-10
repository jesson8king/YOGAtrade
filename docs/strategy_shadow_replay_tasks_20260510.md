# Strategy Shadow Replay Task Cards

Generated: 2026-05-10

Status: planning task cards. No production routing is approved by this file.

## Task 1: Freeze Removed Sources

Goal: keep `narrative_mining` and `global_linkage` out of active candidate generation.

Verification:

- `stock_pipeline.py` does not inject `source=narrative_mining`.
- `stock_pipeline.py` does not inject `source=global_linkage`.
- `yoga_engine_intel.py` skips narrative mining and global linkage generation.
- `yoga_scheduler.py` does not schedule `narrative-mine`.

Do not remove old files yet. Historical artifacts can remain for audit and replay.

## Task 2: trend_rider_v2 Replay Scaffold

Goal: create a read-only replay script for the rebuilt trend-up strategy.

Suggested file:

- `yoga_trend_rider_v2_replay.py`

Inputs:

- Daily price cache.
- Daily basic or turnover cache.
- Sector strength data.
- Index or market regime data.

Outputs:

- `track/trend_rider_v2_replay_latest.json`

Implementation constraints:

- Read-only except for the replay artifact.
- No scheduler entry.
- No AI Gate call.
- No alert or watchlist write.
- No reuse of `catalyst_hunter` selected rows.

Acceptance:

- Script supports `--dry-run`.
- Output includes `schema_version`, `generated_at`, `mode`, `entry_contract`, `target_window`, `operation_decision`, `reject_reasons`, `summary`, and `sample_rows`.
- Summary reports raw count, invalid count, filtered count, `shadow_ready` count, hit rates, stop rates, average returns, and sector concentration.
- Missing required features are explicit invalid rows, not silent defaults.

Stop condition:

- If daily data cannot reconstruct the required features, stop after writing an audit note. Do not invent proxy features unless approved.

## Task 3: hunter_v2 Artifact Audit

Goal: confirm whether existing intraday artifacts are sufficient before writing replay code.

Inspect:

- `jaeger_intraday_hunter.py`
- `jaeger_hunter.py`
- `track/intraday_hunter/`
- Current `hunter` output files if present.

Questions to answer:

- Do artifacts include discovery timestamps?
- Do artifacts include sector anomaly recurrence?
- Do artifacts include VWAP or intraday reference-level status?
- Do artifacts include five-minute momentum into tail?
- Do artifacts include tail confirmation after 14:30?
- Can T+1/T+2 entry and outcome be reconstructed without future leakage?

Acceptance:

- If yes, create `yoga_hunter_v2_replay.py`.
- If no, create only a collector gap note and do not replay.

## Task 4: hunter_v2 Replay Scaffold

Goal: create a read-only replay script only after Task 3 passes.

Suggested file:

- `yoga_hunter_v2_replay.py`

Inputs:

- Intraday discovery artifacts.
- Tail confirmation artifacts.
- Daily price cache for T+1/T+2 outcomes.

Outputs:

- `track/hunter_v2_replay_latest.json`

Implementation constraints:

- Read-only except for the replay artifact.
- No scheduler entry.
- No active pipeline routing.
- No alert or watchlist write.
- Missing intraday state cannot be filled from future daily outcomes.

Acceptance:

- Script supports `--dry-run`.
- Output separates `discover_only`, `tail_confirmed`, `shadow_ready`, `filtered`, and `invalid`.
- Output reports T+2 +3% hit rate, T+2 +5% hit rate, T+2 -3% stop rate, failure rate, sample rows, and missing-feature counts.

## Claude Audit Prompt

Use this prompt after the local design or replay scaffold exists:

```text
Please act as an adversarial strategy audit reviewer for the YOGA local A-share research system.

Review only these files:
- jaeger_base/docs/strategy_shadow_research_plan_20260510.md
- jaeger_base/docs/strategy_shadow_replay_tasks_20260510.md
- Any replay scaffold explicitly provided later.

Focus on:
- Future leakage.
- Sample leakage.
- Overfitting.
- Silent missing-feature defaults.
- False high win rate from sector concentration.
- Whether replay entry and exit contracts are reconstructable from local artifacts.
- Whether any path can accidentally route trend_rider_v2 or hunter_v2 into active pipeline, AI Gate, alerts, watchlists, or trades.

Do not rewrite the whole system.
Do not propose broad architecture changes.
Return only concrete blockers, required fixes, and the minimum acceptance checks needed before live shadow.
```

## Recommended Execution Order

1. Verify stopped-source diff.
2. Build `trend_rider_v2` replay because it can probably use daily data first.
3. Audit existing intraday hunter artifacts.
4. Build `hunter_v2` replay only if the artifact audit passes.
5. Send the design and scaffold to Claude for adversarial review.
