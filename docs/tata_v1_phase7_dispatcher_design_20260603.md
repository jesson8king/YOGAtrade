# TATA V1 Phase 7 Dispatcher Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS
- Phase 6 dispatch-intent acceptance: PASS

Current baseline is controlled, read-only, and acceptance-backed.

This document defines the next layer after Phase 6.

It does not authorize real push dispatch, scheduler integration, broker routing,
or execution language.

## Purpose

Phase 7 should answer one narrow question:

How should a future TATA dispatcher consume accepted Phase 6 dispatch intent
without collapsing conservative review lanes into a single generic bucket?

The immediate goal is still not to send anything.

The immediate goal is to freeze the dispatcher-facing consumption contract so
future routing code does not reinterpret Phase 6 rows ad hoc.

## Planning Decisions

### Decision 1: consume on two dimensions, not one

Downstream consumers must dispatch on:

- `dispatch_intent`
- `advisory_label`

They must not dispatch on `dispatch_intent` alone.

Reason:

- `watch_review_only` already contains more than one semantic class
- `urgent_review_only` may later contain multiple urgency sources
- collapsing to one dimension would silently merge lanes that should stay
  auditable

This rule should be treated as a contract, not a suggestion.

### Decision 2: separate `core_repair` from generic watch semantics

`core_repair_or_realization_candidate` should not remain indistinguishable from
generic runtime watch rows at dispatcher-consumption time.

Phase 7 should separate it before any delivery binding is discussed.

Smallest acceptable split:

- keep `dispatch_intent = watch_review_only`
- add a distinct `human_review_priority = repair_review`

Cleaner but slightly larger split:

- `core_repair_or_realization_candidate -> dispatch_intent = repair_review_only`

Phase 7 should decide one of these paths explicitly before any dispatcher code
is allowed to consume live artifacts.

## Hard Boundary

Still forbidden in Phase 7:

- scheduler rewiring
- real push dispatch
- runtime auto-send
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

Phase 7 may read only:

- `track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.json`
- `track/tata_v1/tata_phase6_dispatch_acceptance_YYYYMMDD.json`

Optional support input, only if a derived explanation field is needed:

- `track/tata_v1/tata_phase5_push_profile_YYYYMMDD.json`

Phase 7 should not reopen runtime view or raw upstream artifacts as its primary
contract.

## Proposed Output

Phase 7 should remain read-only and produce one dispatcher-facing contract pair:

- `track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.json`
- `track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.md`

Optional acceptance artifact:

- `track/tata_v1/tata_phase7_dispatcher_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase7_dispatcher_acceptance_YYYYMMDD.md`

## Dispatcher Contract Model

Phase 7 should not choose a transport.

It should choose only a normalized dispatch lane.

Recommended lanes:

### 1. `urgent_human_review_lane`

Allowed sources:

- `dispatch_intent = urgent_review_only`
- `advisory_label = core_risk_confirmed_candidate`
- `advisory_label = core_risk_warning_candidate`

Meaning:

- top-priority manual review lane
- no binding to any existing urgent push implementation yet

### 2. `repair_human_review_lane`

Allowed sources:

- `advisory_label = core_repair_or_realization_candidate`

Meaning:

- separate lane for repair / realization semantics
- must not be merged into generic watch review

### 3. `watch_human_review_lane`

Allowed sources:

- `advisory_label = watch_label_only`
- `advisory_label = watch_review_summary_only`

Meaning:

- conservative review lane for observation-only rows
- may still carry multiple priorities, but not repair semantics

### 4. `shadow_suppressed_lane`

Allowed sources:

- `advisory_label = shadow_observation_only`

Meaning:

- declaration that these rows remain non-dispatchable
- this lane exists to preserve suppression semantics in machine-readable form

## Required Contract Fields

Each Phase 7 dispatcher row should include:

- `source_row_key`
- `source_bucket`
- `dispatch_intent`
- `advisory_label`
- `dispatcher_lane`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 7)
- `delivery_bound` (`false` in Phase 7)
- `reason`

Recommended:

- `ts_code`
- `semantic_state`
- `source_dispatch_intent_path`

## Mapping Rules

### Urgent rows

- `(urgent_review_only, core_risk_confirmed_candidate)` -> `urgent_human_review_lane`
- `(urgent_review_only, core_risk_warning_candidate)` -> `urgent_human_review_lane`

### Repair rows

- `core_repair_or_realization_candidate` -> `repair_human_review_lane`

### Watch rows

- `watch_label_only` -> `watch_human_review_lane`
- `watch_review_summary_only` -> `watch_human_review_lane`

### Shadow rows

- `shadow_observation_only` -> `shadow_suppressed_lane`

Any unmapped pair should hard-fail.

## Acceptance Gate

The first Phase 7 acceptance should prove only the following:

1. Phase 6 dispatch acceptance is PASS before the dispatcher contract is built
2. consumption is explicitly based on `(dispatch_intent, advisory_label)`
3. `core_repair_or_realization_candidate` is no longer merged with generic
   watch rows into the same dispatcher lane
4. `dispatch_allowed` is always `false`
5. `delivery_bound` is always `false`
6. shadow rows always map to `shadow_suppressed_lane`
7. no execution tokens appear in JSON or markdown
8. no duplicate dispatcher rows are created from the same Phase 6 source row

## Explicit Non-Goals

Out of scope for Phase 7:

- selecting a real push channel
- connecting to existing urgent or watch push code
- send throttling
- market-hours runtime hooks
- user-facing copy generation
- scheduler registration
- any real notification delivery

## Next Implementation Task

Build a read-only TATA Phase 7 dispatcher-contract generator over accepted Phase
6 dispatch intent.

The first version should only normalize rows into dispatcher lanes and produce
acceptance output. It should not call or modify any production push path.
