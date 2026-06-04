# Relay Intraday Fusion C-with-Guardrails Design 20260604

## Goal

Implement relay-backed intraday confirmation and THS/TATA auto-boundary generation while keeping FangTang pushes decision-grade, low-frequency, read-only, and manually reviewed.

## Non-negotiable Guardrails

1. Relay is a confirmation source, not the primary discovery source. Tushare/local 1min bars still trigger events.
2. THS/TATA generated boundaries may allow FangTang only when they come from at least two independent structural sources.
3. Current price, window high/low, and a single ref/limit price cannot count as sufficient boundaries.
4. Relay/KPL stale, missing, or contradictory context blocks THS/TATA FangTang pushes.
5. Manual/Gemini boundaries stay authoritative. Generated THS/TATA boundaries must be tagged separately and must not overwrite human/script boundaries.
6. All outputs remain read-only manual review. No BUY/SELL/AUTO_PASS/AUTO_REJECT or instruction-style trading wording.

## Components

### `yoga_relay_market_context.py`

A small shared read-only helper that owns relay HTTP access and normalization.

- `fetch_relay_snapshot_batch(codes)`
- `fetch_relay_kline(ts_code, klt=5, lmt=48)`
- `fetch_kpl_snapshot_batch(codes)`
- `fetch_kpl_emotion()`
- `build_relay_context(ts_code, event_time, direction)`

Each result includes status, source, timestamp, latency, freshness, and errors. Missing or invalid relay data returns explicit missing context instead of raising into the monitoring flow.

### Relay structure confirmation

For bullish THS/TATA candidates, require:

- snapshot fresh and current price still above trigger or not below invalidation;
- latest closed 5min bar confirms structure;
- KPL snapshot or emotion has no contradiction.

For risk candidates, require:

- snapshot fresh and current price still below invalidation/support;
- latest closed 5min bar confirms the break;
- KPL/emotion does not contradict risk.

Unclosed 5min bars do not confirm structure.

### THS/TATA generated boundaries

Generated only for `source_family in {"ths_self_selected", "tata_watch", "market_watch"}` when no manual/Gemini boundaries exist.

Generated fields:

- `trigger_price`
- `support_price`
- `stop_price`
- `target_price`
- `boundary_origin="relay_generated_ths"`
- `boundary_sources=[...]`

Allowed independent source names:

- `closed_5min_breakout_close`
- `closed_5min_pivot_low`
- `closed_5min_platform_low`
- `relay_limit_price`
- `kpl_money_confirmed`
- `snapshot_validated_trigger`

`relay_limit_price` and `snapshot_validated_trigger` cannot be the only two sources together; at least one closed-5min structural source is required.

### Decision gate integration

Add optional relay fields to records/events:

- `relay_context`
- `relay_structure_verdict`
- `generated_boundaries`

For THS/TATA generated-boundary push:

- `relay_structure_verdict.allow` must be true;
- `generated_boundaries.boundary_count >= 2`;
- `generated_boundaries.has_closed_5min_source` must be true;
- existing `intraday_decision_verdict` / `urgent_decision_verdict` must still pass;
- cooldown/state gates remain after candidate selection and before push state write.

### Module integration

`factor_backtest/intraday_watch.py`:

- keep discovery and reports unchanged;
- after alert detection, fetch relay context only for records that are potential push candidates;
- write context and generated boundaries to jsonl/md;
- use generated boundaries only for THS/TATA after relay guardrails pass.

`yoga_intraday_urgent_sentinel.py`:

- use relay snapshot as optional latest fallback only when fresh;
- for THS/TATA urgent events, require relay guardrails before FangTang;
- for manual/Gemini strong boundary events, relay missing can degrade but not invent new boundaries.

## Testing

Minimum tests:

1. Relay unavailable returns missing context and blocks THS/TATA push while preserving report generation.
2. Stale or unclosed 5min does not confirm structure.
3. Snapshot conflicts with Tushare trigger blocks THS/TATA push.
4. Single ref/limit price cannot satisfy generated boundary requirements.
5. Current price and window high/low never count as decision boundaries.
6. THS fast_rise with closed 5min confirmation + KPL no contradiction + two independent generated boundaries can pass gate.
7. THS fast_rise with 1min only cannot pass.
8. Manual/Gemini boundaries are not overwritten by generated boundaries.
9. Push content remains read-only and contains no forbidden wording.

## Implementation Order

1. Add relay helper and pure normalization tests.
2. Add generated-boundary and relay-structure pure functions with tests.
3. Extend decision gate inputs without changing existing manual/Gemini behavior.
4. Integrate intraday watch.
5. Integrate urgent sentinel.
6. Run syntax and targeted unit tests.
