# TATA V1 Phase 8 Routing Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS
- Phase 6 dispatch-intent acceptance: PASS
- Phase 7 dispatcher acceptance: PASS

Current baseline is controlled, read-only, acceptance-backed, and lane-stable.

This document defines the next layer after Phase 7.

It still does not authorize real push delivery, scheduler registration, broker
routing, or execution language.

## Purpose

Phase 8 should answer one narrow question:

How should a future TATA router classify accepted dispatcher lanes into stable
delivery profiles without binding any real transport?

The immediate goal is not to send anything.

The immediate goal is to freeze the routing-facing contract so future delivery
code cannot reinterpret Phase 7 lanes ad hoc.

## Planning Decisions

### Decision 1: route on `(dispatcher_lane, advisory_label)`, not lane alone

Downstream routing consumers must classify on:

- `dispatcher_lane`
- `advisory_label`

They must not route on `dispatcher_lane` alone.

Reason:

- `watch_human_review_lane` already contains both runtime watch rows and review
  summary rows
- `urgent_human_review_lane` may later split confirmed and warning semantics
- collapsing to one dimension would silently merge review behaviors that should
  stay auditable

This rule should be treated as a contract, not a suggestion.

### Decision 2: keep `repair` isolated all the way to the routing profile

`repair_human_review_lane` must remain isolated from generic watch routing.

Phase 8 should not allow `core_repair_or_realization_candidate` to fall back
into the same route profile as `watch_label_only` or
`watch_review_summary_only`.

This is the last read-only stage where that separation can be made explicit
before any future delivery binding is discussed.

## Hard Boundary

Still forbidden in Phase 8:

- scheduler rewiring
- real push dispatch
- runtime auto-send
- channel binding to 方糖 / email / webhook / app push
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

Phase 8 may read only:

- `track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.json`
- `track/tata_v1/tata_phase7_dispatcher_acceptance_YYYYMMDD.json`

Optional support input, only if a derived explanation field is needed:

- `track/tata_v1/tata_phase6_dispatch_intent_YYYYMMDD.json`

Phase 8 should not reopen runtime view, review view, or raw upstream artifacts
as its primary contract.

## Proposed Output

Phase 8 should remain read-only and produce one routing-facing contract pair:

- `track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.json`
- `track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.md`

Optional acceptance artifact:

- `track/tata_v1/tata_phase8_routing_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase8_routing_acceptance_YYYYMMDD.md`

## Routing Contract Model

Phase 8 should not choose a transport.

It should choose only a normalized route profile.

Recommended profiles:

### 1. `urgent_manual_review_profile`

Allowed sources:

- `dispatcher_lane = urgent_human_review_lane`
- `advisory_label = core_risk_confirmed_candidate`
- `advisory_label = core_risk_warning_candidate`

Meaning:

- highest-priority manual review profile
- still not bound to any production urgent push implementation

### 2. `repair_manual_review_profile`

Allowed sources:

- `dispatcher_lane = repair_human_review_lane`
- `advisory_label = core_repair_or_realization_candidate`

Meaning:

- separate manual review profile for repair / realization semantics
- must not be merged into generic watch review

### 3. `watch_manual_review_profile`

Allowed sources:

- `dispatcher_lane = watch_human_review_lane`
- `advisory_label = watch_label_only`

Meaning:

- manual review profile for ordinary observation-only watch rows

### 4. `watch_summary_profile`

Allowed sources:

- `dispatcher_lane = watch_human_review_lane`
- `advisory_label = watch_review_summary_only`

Meaning:

- profile for summary-only watch rows
- must not be confused with actionable runtime watch rows

### 5. `shadow_suppressed_profile`

Allowed sources:

- `dispatcher_lane = shadow_suppressed_lane`
- `advisory_label = shadow_observation_only`

Meaning:

- declaration that these rows remain non-routable
- exists to preserve suppression semantics in machine-readable form

## Required Contract Fields

Each Phase 8 routing row should include:

- `source_row_key`
- `source_bucket`
- `dispatch_intent`
- `advisory_label`
- `dispatcher_lane`
- `routing_profile`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 8)
- `delivery_bound` (`false` in Phase 8)
- `reason`

Recommended:

- `ts_code`
- `semantic_state`
- `source_dispatcher_contract_path`

## Mapping Rules

### Urgent rows

- `(urgent_human_review_lane, core_risk_confirmed_candidate)` ->
  `urgent_manual_review_profile`
- `(urgent_human_review_lane, core_risk_warning_candidate)` ->
  `urgent_manual_review_profile`

### Repair rows

- `(repair_human_review_lane, core_repair_or_realization_candidate)` ->
  `repair_manual_review_profile`

### Watch rows

- `(watch_human_review_lane, watch_label_only)` ->
  `watch_manual_review_profile`
- `(watch_human_review_lane, watch_review_summary_only)` ->
  `watch_summary_profile`

### Shadow rows

- `(shadow_suppressed_lane, shadow_observation_only)` ->
  `shadow_suppressed_profile`

Any unmapped pair should hard-fail.

## Acceptance Gate

The first Phase 8 acceptance should prove only the following:

1. Phase 7 dispatcher acceptance is PASS before the routing contract is built
2. consumption is explicitly based on `(dispatcher_lane, advisory_label)`
3. `core_repair_or_realization_candidate` remains separated from generic watch
   routing
4. `watch_review_summary_only` no longer shares a routing profile with ordinary
   `watch_label_only`
5. `dispatch_allowed` is always `false`
6. `delivery_bound` is always `false`
7. shadow rows always map to `shadow_suppressed_profile`
8. no execution tokens appear in JSON or markdown
9. no duplicate routing rows are created from the same Phase 7 source row

## Explicit Non-Goals

Out of scope for Phase 8:

- selecting a real push channel
- connecting to existing urgent or watch push code
- send throttling
- market-hours runtime hooks
- user-facing copy generation
- scheduler registration
- any real notification delivery

## Next Implementation Task

Build a read-only TATA Phase 8 routing-contract generator over accepted Phase 7
dispatcher contract.

The first version should only normalize rows into routing profiles and produce
acceptance output. It should not call or modify any production push path.
