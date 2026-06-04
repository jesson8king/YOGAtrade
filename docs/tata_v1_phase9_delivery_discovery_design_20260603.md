# TATA V1 Phase 9 Delivery Discovery Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS
- Phase 6 dispatch-intent acceptance: PASS
- Phase 7 dispatcher acceptance: PASS
- Phase 8 routing acceptance: PASS

Current baseline is controlled, read-only, acceptance-backed, lane-stable, and
profile-stable.

This document defines the next layer after Phase 8.

It still does not authorize real push delivery, scheduler registration, broker
routing, or execution language.

## Purpose

Phase 9 should answer one narrow question:

How should a future TATA delivery layer distinguish between rows that are merely
routeable for human review and rows that are only discoverable, archivable, or
suppressed?

The immediate goal is still not to send anything.

The immediate goal is to freeze a delivery-discovery contract so future delivery
code does not reinterpret Phase 8 routing profiles ad hoc.

## Planning Decisions

### Decision 1: classify on `(routing_profile, advisory_label)`, not profile alone

Downstream discovery consumers must classify on:

- `routing_profile`
- `advisory_label`

They must not classify on `routing_profile` alone.

Reason:

- `urgent_manual_review_profile` may later split into separate delivery
  discovery behaviors by advisory label
- `watch_manual_review_profile` and `watch_summary_profile` already encode
  distinct semantics that must not collapse back together
- relying on one dimension would silently erase auditability at the last
  read-only layer before any future delivery discussion

This rule should be treated as a contract, not a suggestion.

### Decision 2: separate “delivery candidate” from “discovery only”

Phase 9 should not yet pick a channel.

Phase 9 should only decide whether a row is:

- a possible future human-delivery candidate
- a review-only discovery artifact
- a summary/archive artifact
- a permanently suppressed artifact

This keeps transport discussion out of scope while still making the next layer
more delivery-adjacent than Phase 8.

## Hard Boundary

Still forbidden in Phase 9:

- scheduler rewiring
- real push dispatch
- runtime auto-send
- channel binding to 方糖 / email / webhook / app push
- selecting a concrete transport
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

Phase 9 may read only:

- `track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.json`
- `track/tata_v1/tata_phase8_routing_acceptance_YYYYMMDD.json`

Optional support input, only if a derived explanation field is needed:

- `track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.json`

Phase 9 should not reopen runtime view, review view, or raw upstream artifacts
as its primary contract.

## Proposed Output

Phase 9 should remain read-only and produce one delivery-discovery contract
pair:

- `track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.json`
- `track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.md`

Optional acceptance artifact:

- `track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.md`

## Delivery Discovery Contract Model

Phase 9 should not choose a transport.

It should choose only a normalized delivery-discovery class.

Recommended classes:

### 1. `urgent_human_delivery_candidate`

Allowed sources:

- `routing_profile = urgent_manual_review_profile`
- `advisory_label = core_risk_confirmed_candidate`
- `advisory_label = core_risk_warning_candidate`

Meaning:

- highest-priority future human-delivery candidate
- still not bound to any production urgent push implementation

### 2. `repair_human_delivery_candidate`

Allowed sources:

- `routing_profile = repair_manual_review_profile`
- `advisory_label = core_repair_or_realization_candidate`

Meaning:

- future human-delivery candidate for repair / realization semantics
- must not be merged into generic watch or summary discovery

### 3. `watch_review_discovery_only`

Allowed sources:

- `routing_profile = watch_manual_review_profile`
- `advisory_label = watch_label_only`

Meaning:

- still reviewable by humans
- not yet eligible for any delivery binding discussion

### 4. `watch_summary_archive_only`

Allowed sources:

- `routing_profile = watch_summary_profile`
- `advisory_label = watch_review_summary_only`

Meaning:

- summary/archive artifact only
- must not be confused with runtime watch review candidates

### 5. `shadow_discovery_suppressed`

Allowed sources:

- `routing_profile = shadow_suppressed_profile`
- `advisory_label = shadow_observation_only`

Meaning:

- remains permanently non-deliverable
- exists only to preserve suppression semantics in machine-readable form

## Required Contract Fields

Each Phase 9 discovery row should include:

- `source_row_key`
- `source_bucket`
- `dispatch_intent`
- `advisory_label`
- `dispatcher_lane`
- `routing_profile`
- `delivery_discovery_class`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 9)
- `delivery_bound` (`false` in Phase 9)
- `reason`

Recommended:

- `ts_code`
- `semantic_state`
- `source_routing_contract_path`

## Mapping Rules

### Urgent rows

- `(urgent_manual_review_profile, core_risk_confirmed_candidate)` ->
  `urgent_human_delivery_candidate`
- `(urgent_manual_review_profile, core_risk_warning_candidate)` ->
  `urgent_human_delivery_candidate`

### Repair rows

- `(repair_manual_review_profile, core_repair_or_realization_candidate)` ->
  `repair_human_delivery_candidate`

### Watch rows

- `(watch_manual_review_profile, watch_label_only)` ->
  `watch_review_discovery_only`

### Watch summary rows

- `(watch_summary_profile, watch_review_summary_only)` ->
  `watch_summary_archive_only`

### Shadow rows

- `(shadow_suppressed_profile, shadow_observation_only)` ->
  `shadow_discovery_suppressed`

Any unmapped pair should hard-fail.

## Acceptance Gate

The first Phase 9 acceptance should prove only the following:

1. Phase 8 routing acceptance is PASS before the delivery-discovery contract is
   built
2. consumption is explicitly based on `(routing_profile, advisory_label)`
3. `watch_summary_profile` no longer shares a delivery-discovery class with
   ordinary `watch_manual_review_profile`
4. `repair_manual_review_profile` remains separated from generic watch discovery
5. `dispatch_allowed` is always `false`
6. `delivery_bound` is always `false`
7. shadow rows always map to `shadow_discovery_suppressed`
8. no execution tokens appear in JSON or markdown
9. no duplicate discovery rows are created from the same Phase 8 source row

## Explicit Non-Goals

Out of scope for Phase 9:

- selecting a real push channel
- connecting to existing urgent or watch push code
- send throttling
- market-hours runtime hooks
- user-facing copy generation
- scheduler registration
- any real notification delivery

## Next Implementation Task

Build a read-only TATA Phase 9 delivery-discovery generator over accepted Phase
8 routing contract.

The first version should only normalize rows into delivery-discovery classes
and produce acceptance output. It should not call or modify any production push
path.
