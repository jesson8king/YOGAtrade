# TATA V1 Phase 10 Delivery Readiness Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS
- Phase 6 dispatch-intent acceptance: PASS
- Phase 7 dispatcher acceptance: PASS
- Phase 8 routing acceptance: PASS
- Phase 9 delivery-discovery acceptance: PASS

Current baseline is read-only, acceptance-backed, discovery-stable, and already
close to future delivery semantics.

## Why Phase 10 Should Not Be Another Pure Renaming Layer

Phase 9 already answers:

- which rows are future human-delivery candidates
- which rows are discovery-only
- which rows are summary/archive only
- which rows are permanently suppressed

If Phase 10 simply maps:

- `urgent_human_delivery_candidate` -> another urgent label
- `repair_human_delivery_candidate` -> another repair label
- `watch_review_discovery_only` -> another watch label
- `watch_summary_archive_only` -> another summary label
- `shadow_discovery_suppressed` -> another shadow label

then the system gains no new machine constraint.

That would be extra surface area without extra control.

So Phase 10 should exist only if it introduces a real new invariant that Phase 9
cannot already express.

## Purpose

Phase 10 should answer one narrower and more valuable question:

Which Phase 9 rows are even allowed to participate in any future delivery
binding discussion, and which rows must remain permanently outside that
discussion?

This is still not real delivery.

This is only a readiness contract that freezes the boundary between:

- rows that may later be considered for human delivery design
- rows that must remain non-delivery artifacts

## Hard Boundary

Still forbidden in Phase 10:

- scheduler rewiring
- real push dispatch
- channel binding to 方糖 / email / webhook / app push
- runtime auto-send
- selecting a concrete transport
- writes to `strong_alert_state`
- writes to `urgent_push_state`
- writes to `intraday_watch_push_state`
- `BUY`
- `SELL`
- `AUTO_PASS`
- `AUTO_REJECT`
- broker routing
- threshold feedback into Gemini core policy

## Input Contract

Phase 10 should read only:

- `track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.json`
- `track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.json`

Optional support input, only if an explanatory field is needed:

- `track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.json`

Phase 10 should not reopen runtime view, review view, or lower-level raw
artifacts as its primary contract.

## Proposed Output

If implemented, Phase 10 should produce:

- `track/tata_v1/tata_phase10_delivery_readiness_YYYYMMDD.json`
- `track/tata_v1/tata_phase10_delivery_readiness_YYYYMMDD.md`

Optional acceptance artifact:

- `track/tata_v1/tata_phase10_delivery_readiness_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase10_delivery_readiness_acceptance_YYYYMMDD.md`

## Planning Decision 1: classify on `(delivery_discovery_class, advisory_label)`

Downstream readiness consumers must classify on:

- `delivery_discovery_class`
- `advisory_label`

They must not classify on `delivery_discovery_class` alone.

Reason:

- future urgent and repair readiness policies may diverge
- a delivery candidate class should not silently erase the underlying advisory
  semantics that produced it

## Planning Decision 2: readiness must mean “may be discussed”, not “may be sent”

Phase 10 must not imply:

- channel eligibility
- market-hours eligibility
- batching eligibility
- throttling policy
- final delivery approval

Phase 10 should only indicate whether a row is:

- ready for future human-delivery design discussion
- retained as non-delivery discovery
- retained as summary/archive only
- permanently suppressed

## Recommended Readiness States

### 1. `delivery_design_review_ready`

Allowed sources:

- `delivery_discovery_class = urgent_human_delivery_candidate`
- `delivery_discovery_class = repair_human_delivery_candidate`

Meaning:

- eligible to participate in future delivery design discussion
- still not bound to any actual transport

Required companion rule:

- downstream consumers must still inspect `advisory_label`
- urgent and repair must not collapse into one runtime lane by accident

### 2. `discovery_only_non_delivery`

Allowed sources:

- `delivery_discovery_class = watch_review_discovery_only`

Meaning:

- human-reviewable discovery artifact
- not eligible for delivery binding discussion

### 3. `summary_archive_non_delivery`

Allowed sources:

- `delivery_discovery_class = watch_summary_archive_only`

Meaning:

- summary/archive only
- must remain separate from discovery-only watch rows

### 4. `permanently_suppressed_non_delivery`

Allowed sources:

- `delivery_discovery_class = shadow_discovery_suppressed`

Meaning:

- forever excluded from delivery discussion
- exists only to preserve suppression semantics in machine-readable form

## Why urgent and repair should not be split into separate readiness states yet

Phase 9 already keeps them separated by:

- `delivery_discovery_class`
- `advisory_label`

If Phase 10 creates:

- `urgent_delivery_design_review_ready`
- `repair_delivery_design_review_ready`

without introducing a new downstream rule, it is only renaming existing
separation.

So the more conservative choice is:

- one shared readiness state
- plus a hard downstream rule that consumers must read `advisory_label`

That is a real simplification, not a loss of safety.

## Required Contract Fields

Each Phase 10 row should include:

- `source_row_key`
- `source_bucket`
- `advisory_label`
- `routing_profile`
- `delivery_discovery_class`
- `delivery_readiness_state`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 10)
- `delivery_bound` (`false` in Phase 10)
- `reason`

Recommended:

- `dispatch_intent`
- `dispatcher_lane`
- `ts_code`
- `semantic_state`
- `source_delivery_discovery_path`

## Mapping Rules

- `(urgent_human_delivery_candidate, core_risk_confirmed_candidate)` ->
  `delivery_design_review_ready`
- `(urgent_human_delivery_candidate, core_risk_warning_candidate)` ->
  `delivery_design_review_ready`
- `(repair_human_delivery_candidate, core_repair_or_realization_candidate)` ->
  `delivery_design_review_ready`
- `(watch_review_discovery_only, watch_label_only)` ->
  `discovery_only_non_delivery`
- `(watch_summary_archive_only, watch_review_summary_only)` ->
  `summary_archive_non_delivery`
- `(shadow_discovery_suppressed, shadow_observation_only)` ->
  `permanently_suppressed_non_delivery`

Any unmapped pair should hard-fail.

## Acceptance Gate

The first Phase 10 acceptance should prove only the following:

1. Phase 9 delivery-discovery acceptance is PASS before the readiness contract
   is built
2. consumption is explicitly based on
   `(delivery_discovery_class, advisory_label)`
3. `watch_summary_archive_only` no longer shares a readiness state with
   ordinary `watch_review_discovery_only`
4. `shadow_discovery_suppressed` always maps to
   `permanently_suppressed_non_delivery`
5. `dispatch_allowed` is always `false`
6. `delivery_bound` is always `false`
7. no execution tokens appear in JSON or markdown
8. no duplicate readiness rows are created from the same Phase 9 source row

## Explicit Non-Goals

Out of scope for Phase 10:

- choosing a real push channel
- binding to any existing urgent or watch push code
- send throttling
- schedule policy
- market-hours hooks
- delivery copy generation
- any real notification delivery

## Next Implementation Rule

Phase 10 should be implemented only if we need a machine-readable contract for
"may enter future delivery design discussion" versus "must remain non-delivery".

If that distinction is not yet needed by a real downstream consumer, we should
stop at Phase 9 and avoid adding a redundant code layer.
