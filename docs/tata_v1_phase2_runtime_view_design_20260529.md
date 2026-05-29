# TATA V1 Phase 2 Runtime View Design

## Purpose

Phase 2 produces a read-only shadow view under `track/tata_v1/`.

It is a filter membrane over existing YOGA artifacts. It is not a scheduler replacement, a push router, a truth scorer, or an execution module.

## Generator

Initial process:

```text
tata_runtime_view.py build --date YYYYMMDD --write
```

Run mode:

- manual or ad-hoc after the current scheduler artifacts exist
- not scheduled during the first implementation
- deterministic for the same trade date and source files

## Inputs

The generator reads only existing artifacts:

- TATA scope registry: `docs/tata_v1_scope_registry_20260529.md`
- scheduler definitions and execution ledger: `yoga_scheduler.py`, `track/scheduler.db`
- Gemini scenario reports: `track/opening_scenario/opening_scenario_YYYYMMDD_*.json`
- alert-state sidecar: `track/alert_state/strong_alert_state_YYYYMMDD.json`
- unmapped sentinel audit: `track/intraday_urgent/unmapped_alert_state_events_YYYYMMDD.jsonl`
- intraday urgent outputs: `track/intraday_urgent/urgent_YYYYMMDD_*.jsonl`
- position observation outputs: `factor_backtest/reports/intraday_watch/intraday_watch_YYYYMMDD_*.jsonl`
- KPL observation artifacts used by the current scheduler
- catalyst shadow and validation artifacts, including walk-forward acceptance

Missing optional sources must be represented as warnings, not silently ignored.

## Outputs

Write only:

- `track/tata_v1/tata_runtime_view_YYYYMMDD.json`
- `track/tata_v1/tata_runtime_view_YYYYMMDD.md`

Allowed derived fields:

- `scope_category`: `core`, `watch`, `shadow`, `excluded`
- `scheduler_latency_seconds`
- `missing_source_warnings`
- `unmapped_alert_state_event_types`
- `shadow_watermark`
- `state_transition_key`: `ts_code + state + date`
- `state_transition_kind`: include `upgrade_blocked_by_equal_priority` when a
  later review-only state and repair state share priority and therefore do not
  emit a push

## Non-Writes

The generator must not write:

- `track/alert_state/strong_alert_state_YYYYMMDD.json`
- `track/intraday_urgent/urgent_push_state.json`
- any `factor_backtest/reports/intraday_watch/_push_state.json`
- any Server酱, 微信, broker, BUY/SELL/AUTO, or push channel artifact

The generator must not call push functions or execution-facing modules.

## View Rules

- Core Gemini and sentinel rows are deduped by symbol, state, and trade date.
- Watch rows are visible but cannot upgrade Gemini alert state.
- Shadow rows are watermarked and separated from watch/core.
- Excluded rows are hidden from the main view and may appear only in an audit appendix.
- Catalyst walk-forward is a validation gate, not a catalyst signal.
- Unknown sentinel event types remain visible through the unmapped alert-state audit section.

## Acceptance

Phase 2 starts only when a generated view can prove:

- no excluded task appears in the main view
- no same-symbol same-state duplicate appears in the core state section
- no source outside the two allowed writers changed `strong_alert_state`
- scheduler latency drift is recorded for dense morning windows
- shadow rows are watermarked
- missing sources are listed with file paths and reasons
