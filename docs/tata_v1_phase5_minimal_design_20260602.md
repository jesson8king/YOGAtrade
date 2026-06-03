# TATA V1 Phase 5 Minimal Design

## Status

- Phase 3 shadow acceptance: PASS
- Phase 4 review view integration: PASS
- Remaining pre-Phase-5 hardening adopted from Phase 4 narrow audit:
  - P1: forbid execution tokens in review-view JSON as well as markdown
  - P2: mark whether AI accuracy report has a row for the current trade date

## Purpose

Phase 5 is not a trading rollout.

Its only purpose is to define a conservative TATA-specific push profile over
already accepted read-only artifacts, while preserving the existing hard
boundary:

- no scheduler rewiring
- no BUY / SELL / AUTO_PASS / AUTO_REJECT
- no broker routing
- no threshold feedback from watch/shadow review
- no promotion of shadow lines into core behavior

## Inputs

Phase 5 may read only the already accepted TATA artifacts:

- `track/tata_v1/tata_runtime_view_YYYYMMDD.json`
- `track/tata_v1/tata_review_view_YYYYMMDD.json`
- `track/tata_v1/tata_phase3_acceptance_YYYYMMDD.json`
- `track/tata_v1/tata_phase4_acceptance_YYYYMMDD.json`

It must not read raw upstream artifacts as its main contract once these TATA
views exist. The views are the membrane.

## Output Boundary

Phase 5 output, if added, must remain read-only and advisory.

Allowed:

- one TATA push-profile JSON artifact
- one TATA push-profile markdown artifact
- one acceptance/diagnostic artifact for the profile itself

Not allowed:

- writing `strong_alert_state`
- writing `urgent_push_state`
- writing `intraday_watch_push_state`
- mutating scheduler inventory
- direct push dispatch during initial implementation

## Minimal Scope

Phase 5 should start as a profile builder, not a dispatcher.

Recommended first artifact:

- `track/tata_v1/tata_phase5_push_profile_YYYYMMDD.json`

The first version should only classify already accepted rows into:

- `core_risk_upgrade_candidates`
- `core_repair_or_realization_candidates`
- `watch_label_only_candidates`
- `shadow_suppressed_candidates`

## Selection Rules

### 1. Core risk upgrade candidates

May come only from `tata_runtime_view.core_state.rows`.

Constraints:

- must already be in core state
- must not be duplicated by symbol+state
- must not originate from watch/shadow-only rows
- output label remains advisory, not executable

### 2. Core repair / realization candidates

May come only from `tata_runtime_view.core_state.rows`.

Constraints:

- same-symbol same-state only once per day
- no cross-promotion from review summaries

### 3. Watch label only candidates

May come only from `tata_runtime_view.task_sections.watch`.

Constraints:

- label must stay conservative
- never escalates into core risk semantics

### 4. Shadow suppressed candidates

Must include all shadow lines from runtime/review views:

- catalyst walk-forward
- catalyst replay
- any other shadow-watermarked line

Constraints:

- preserve `SHADOW_ONLY_NOT_TATA_MAIN`
- never enter TATA main push

## Required Guards

Phase 5 must hard-fail if any of these are violated:

1. Phase 3 acceptance is not PASS
2. Phase 4 acceptance is not PASS
3. runtime view or review view schema version mismatches
4. any candidate text contains `BUY`, `SELL`, `AUTO_PASS`, `AUTO_REJECT`
5. any shadow row loses its watermark
6. same symbol + same semantic state appears more than once in one profile

## Acceptance Criteria

Phase 5 initial acceptance should prove only the following:

1. push profile is generated deterministically from accepted TATA views
2. no shadow row enters core or watch dispatch buckets
3. no execution language appears in JSON or markdown outputs
4. no new write path touches scheduler or push-state files
5. disabling the Phase 5 profile builder removes all new behavior cleanly

## Explicit Non-Goals

These are out of scope for the first Phase 5 step:

- real push dispatch
- scheduler integration
- runtime auto-send
- strategy threshold tuning
- watch/shadow truth feedback into core policy
- replacing existing YOGA push chains

## Next Implementation Task

Do not implement dispatch first.

Start with:

`Build a read-only TATA Phase 5 push-profile generator over accepted runtime/review views.`
