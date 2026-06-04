# TATA V1 Phase 11 Manual Review Board Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review acceptance: PASS
- Phase 5 push-profile acceptance: PASS
- Phase 6 dispatch-intent acceptance: PASS
- Phase 7 dispatcher acceptance: PASS
- Phase 8 routing acceptance: PASS
- Phase 9 delivery-discovery acceptance: PASS

Current baseline is now sufficient to stop adding read-only normalization layers.

The next useful step is to define the first real downstream consumer.

## Purpose

Phase 11 should define a **manual review board contract**.

This is not a push system.

This is not a delivery channel.

This is not scheduler wiring.

It is only the first explicit consumer of Phase 9 output: a machine-readable,
human-facing review surface that can later be rendered, inspected, or consumed
by UI/report tooling without reinterpreting upstream semantics.

## Why This Is the Right Next Step

Phases 5 through 9 already provide:

- advisory normalization
- intent normalization
- dispatcher lane normalization
- routing profile normalization
- delivery-discovery normalization

Another normalization-only phase would mostly rename existing states.

A manual review board is different because it introduces a real downstream
contract:

- what the user should see
- what is grouped together
- what must stay separated
- what is visible but explicitly non-actionable

That is a genuine new boundary.

## Hard Boundary

Still forbidden in Phase 11:

- scheduler rewiring
- real push dispatch
- runtime auto-send
- channel binding to 方糖 / email / webhook / app push
- choosing a real transport
- writes to `strong_alert_state`
- writes to `urgent_push_state`
- writes to `intraday_watch_push_state`
- `BUY`
- `SELL`
- `AUTO_PASS`
- `AUTO_REJECT`
- broker routing
- threshold feedback into Gemini core policy

Phase 11 remains read-only.

## Input Contract

Phase 11 should read only:

- `track/tata_v1/tata_phase9_delivery_discovery_YYYYMMDD.json`
- `track/tata_v1/tata_phase9_delivery_discovery_acceptance_YYYYMMDD.json`

Optional support input, only if explanatory metadata is needed:

- `track/tata_v1/tata_phase8_routing_contract_YYYYMMDD.json`
- `track/tata_v1/tata_phase7_dispatcher_contract_YYYYMMDD.json`

Phase 11 should not reopen runtime view, review view, or raw upstream artifacts
as its primary contract.

## Proposed Output

If implemented, Phase 11 should produce:

- `track/tata_v1/tata_phase11_manual_review_board_YYYYMMDD.json`
- `track/tata_v1/tata_phase11_manual_review_board_YYYYMMDD.md`

Optional acceptance artifact:

- `track/tata_v1/tata_phase11_manual_review_board_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase11_manual_review_board_acceptance_YYYYMMDD.md`

## Board Model

Phase 11 should not decide transport.

It should decide only how Phase 9 rows appear on a human review board.

Recommended board sections:

### 1. `urgent_review_board_section`

Allowed sources:

- `delivery_discovery_class = urgent_human_delivery_candidate`

Meaning:

- highest-priority review items
- visible as serious manual-review candidates
- still not bound to any push channel

Required display rule:

- `core_risk_confirmed_candidate` and `core_risk_warning_candidate` must remain
  visually distinguishable through `advisory_label`

### 2. `repair_review_board_section`

Allowed sources:

- `delivery_discovery_class = repair_human_delivery_candidate`

Meaning:

- dedicated board area for repair / realization semantics
- must not collapse into ordinary watch rows

### 3. `watch_review_board_section`

Allowed sources:

- `delivery_discovery_class = watch_review_discovery_only`

Meaning:

- normal manual watch-review surface
- visible, but non-delivery and non-actionable

### 4. `watch_summary_board_section`

Allowed sources:

- `delivery_discovery_class = watch_summary_archive_only`

Meaning:

- summary / archive surface only
- must remain separate from ordinary watch-review rows

### 5. `shadow_suppressed_board_section`

Allowed sources:

- `delivery_discovery_class = shadow_discovery_suppressed`

Meaning:

- visible only for audit completeness or suppression proof
- explicitly non-actionable
- must never appear in urgent/repair/watch review sections

## Planning Decision 1: consume on `(delivery_discovery_class, advisory_label)`

Downstream board consumers must group by:

- `delivery_discovery_class`
- `advisory_label`

They must not render solely by section name.

Reason:

- the section is a visibility bucket
- `advisory_label` remains the real semantic class
- otherwise urgent confirmed and urgent warning would silently collapse

## Planning Decision 2: section name is presentation, not semantics

As in earlier phases:

- board section names are display scopes
- `advisory_label` is still the semantic truth

This distinction should be explicit in both JSON and markdown.

## Recommended Section-Level Presentation Fields

Each board row should preserve:

- `source_row_key`
- `source_bucket`
- `advisory_label`
- `delivery_discovery_class`
- `board_section`
- `human_review_priority`
- `dispatch_allowed` (`false` in Phase 11)
- `delivery_bound` (`false` in Phase 11)
- `reason`

Recommended:

- `dispatch_intent`
- `dispatcher_lane`
- `routing_profile`
- `ts_code`
- `semantic_state`
- `source_delivery_discovery_path`

## Mapping Rules

- `(urgent_human_delivery_candidate, core_risk_confirmed_candidate)` ->
  `urgent_review_board_section`
- `(urgent_human_delivery_candidate, core_risk_warning_candidate)` ->
  `urgent_review_board_section`
- `(repair_human_delivery_candidate, core_repair_or_realization_candidate)` ->
  `repair_review_board_section`
- `(watch_review_discovery_only, watch_label_only)` ->
  `watch_review_board_section`
- `(watch_summary_archive_only, watch_review_summary_only)` ->
  `watch_summary_board_section`
- `(shadow_discovery_suppressed, shadow_observation_only)` ->
  `shadow_suppressed_board_section`

Any unmapped pair should hard-fail.

## Acceptance Gate

The first Phase 11 acceptance should prove only the following:

1. Phase 9 delivery-discovery acceptance is PASS before the board contract is
   built
2. consumption is explicitly based on
   `(delivery_discovery_class, advisory_label)`
3. `watch_summary_archive_only` no longer shares a board section with ordinary
   `watch_review_discovery_only`
4. `repair_human_delivery_candidate` remains separated from ordinary watch
   review
5. `shadow_discovery_suppressed` always maps to
   `shadow_suppressed_board_section`
6. `dispatch_allowed` is always `false`
7. `delivery_bound` is always `false`
8. no execution tokens appear in JSON or markdown
9. no duplicate board rows are created from the same Phase 9 source row

## Explicit Non-Goals

Out of scope for Phase 11:

- real push channel selection
- delivery throttling
- scheduler integration
- market-hours behavior
- user notification copy generation
- approval workflow
- send/no-send decisioning
- any actual notification delivery

## Implementation Rule

Phase 11 should be implemented only if we need a stable, read-only board
surface that is consumed by a real downstream UI/report layer.

If there is no such consumer yet, this design is enough and implementation
should wait.
