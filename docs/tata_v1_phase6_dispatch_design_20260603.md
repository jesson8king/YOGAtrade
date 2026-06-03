# TATA V1 Phase 6 Dispatch Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS

Current baseline is controlled and read-only.

This document defines the next design layer after Phase 5.

It does not authorize real push dispatch, scheduler integration, broker routing,
or execution language.

## Purpose

Phase 6 should answer one narrow question:

How should TATA consume the accepted Phase 5 profile if routing is ever added,
without breaking the existing read-only boundary prematurely?

The immediate goal is not to send anything.

The immediate goal is to define a routing contract and a dispatcher simulation
surface that can be tested without touching production push chains.

## Planning Decision

Do not connect Phase 5 directly to any existing push script.

That shortcut would blur three different concerns:

1. profile generation
2. routing classification
3. runtime delivery

Phase 6 should add only concern 2 first.

In other words:

- Phase 5 remains the source profile
- Phase 6 may add a routing-intent artifact
- actual delivery remains out of scope

## Hard Boundary

Still forbidden in Phase 6:

- scheduler rewiring
- real push dispatch
- `BUY`
- `SELL`
- `AUTO_PASS`
- `AUTO_REJECT`
- broker routing
- writes to `strong_alert_state`
- writes to `urgent_push_state`
- writes to `intraday_watch_push_state`
- threshold feedback into Gemini core policy

## Input Contract

Phase 6 may read only:

- `track/tata_v1/tata_phase5_push_profile_YYYYMMDD.json`
- `track/tata_v1/tata_phase5_push_profile_acceptance_YYYYMMDD.json`

Optional read-only support inputs, only if needed for explanation fields:

- `track/tata_v1/tata_runtime_view_YYYYMMDD.json`
- `track/tata_v1/tata_review_view_YYYYMMDD.json`

Phase 6 should not reopen raw upstream artifacts as its primary contract.

## Proposed Output

Add one new artifact pair:

- `track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.json`
- `track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.md`

Optional acceptance artifact after the first implementation:

- `track/tata_v1/tata_phase6_dispatch_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase6_dispatch_acceptance_YYYYMMDD.md`

## Dispatch Intent Model

Phase 6 should not emit delivery actions.

It should emit routing intent only.

Recommended intent classes:

### 1. `urgent_review_only`

Allowed source:

- `core_risk_confirmed_candidate`
- `core_risk_warning_candidate`

Meaning:

- this row would be eligible for the most urgent human review surface
- still no runtime send
- still no direct binding to the current urgent push scripts

### 2. `watch_review_only`

Allowed source:

- `core_repair_or_realization_candidate`
- `watch_label_only`
- `watch_review_summary_only`

Meaning:

- this row belongs to a lower-pressure review lane
- still no runtime send

### 3. `shadow_suppressed_only`

Allowed source:

- `shadow_observation_only`

Meaning:

- must never be promoted to runtime main push in Phase 6
- survives only as a routing-suppression declaration

## Required Row Fields

Each Phase 6 dispatch-intent row should include:

- `line_key`
- `source_bucket`
- `advisory_label`
- `dispatch_intent`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 6)
- `delivery_bound` (`false` in Phase 6)
- `reason`

Recommended:

- `ts_code` when present
- `semantic_state` when present
- `source_profile_path`

## Mapping Rules

### Core rows

- `core_risk_confirmed_candidate` -> `urgent_review_only`
- `core_risk_warning_candidate` -> `urgent_review_only`
- `core_repair_or_realization_candidate` -> `watch_review_only`

### Watch rows

- `watch_label_only` -> `watch_review_only`
- `watch_review_summary_only` -> `watch_review_only`

### Shadow rows

- `shadow_observation_only` -> `shadow_suppressed_only`

Any unmapped `advisory_label` should hard-fail.

## Why this split

This is the smallest next step that creates future routing structure without
creating current routing behavior.

It gives three things:

1. a machine-readable contract for later dispatcher work
2. a place to validate row-to-intent mapping
3. a clean rollback point, because no delivery is attached yet

## Acceptance Gate

The first Phase 6 acceptance should prove only the following:

1. Phase 5 profile acceptance is PASS before dispatch intent is built
2. every row in dispatch intent comes from a valid Phase 5 advisory label
3. `dispatch_allowed` is always `false`
4. `delivery_bound` is always `false`
5. no execution tokens appear in JSON or markdown
6. `shadow_observation_only` rows always map to `shadow_suppressed_only`
7. no duplicate dispatch rows are created from the same Phase 5 source row

## Explicit Non-Goals

Out of scope for Phase 6:

- selecting a real push channel
- connecting to current urgent or watch push code
- changing existing push counts
- dedupe against production push history
- day-level send throttling
- market-hours runtime behavior
- user notification copywriting

## Next Implementation Task

Build a read-only TATA Phase 6 dispatch-intent generator over accepted Phase 5
profiles.

The first version should only classify rows into intent classes and produce
acceptance output. It should not call or modify any production push path.
