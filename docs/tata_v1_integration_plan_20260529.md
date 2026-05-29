# TATA V1 Integration Plan

## Purpose

This document turns the TATA V1 planning draft into an executable integration plan.

TATA V1 is a read-only observation system. It does not replace the existing scheduler, rename the repository, delete legacy jobs, or authorize execution.

Canonical spine:

```text
Data Ingestion
-> Gemini Scenario Foresight
-> Intraday Alert State Machine
-> Position / KPL / catalyst_hunter Observation Lines
-> Data Harbor Review
-> Truth Validation
```

## Planning Decisions

Accepted:

- Use a TATA-only profile/view to isolate the current architecture from legacy modules.
- Keep `yoga_scheduler.py` as the runtime base.
- Treat Gemini scenario foresight plus the intraday alert state machine as the only current core collaboration chain.
- Keep position, KPL, and `catalyst_hunter` as parallel observation lines.
- Keep `catalyst_hunter` shadow-only until separate walk-forward acceptance and a design gate promote it.
- Keep all output read-only: no `BUY`, `SELL`, `AUTO_PASS`, `AUTO_REJECT`, broker routing, or position changes.

Corrected from the planning draft:

- `yoga_profile_manager.py` exists, but it is not currently a scheduler task-visibility engine. Phase 1 must inspect and adapt the existing structure before assuming a `tata_v1.task_visibility` config exists.
- Midday Data Harbor review and midday AI pushes have already been removed from scheduler scope. The scripts may remain in the repo, but they are not current TATA scheduled modules.
- `track/alert_state/strong_alert_state_YYYYMMDD.json` is write-guarded in code by the Gemini validator and intraday sentinel writer contract.
- KPL, catalyst, and position sidecar states are not a completed uniform contract. The first runtime view should aggregate existing artifacts read-only instead of requiring new sidecar state files.
- Supporting modules such as `yoga_gemini_truth_logger.py` and `yoga_position_analyst.py` should be treated as supporting/watch unless they are explicitly wired into the TATA runtime view.

## V1 Module Status

| Layer | Status | Notes |
|---|---|---|
| Data ingestion | Ready | KPL, Tushare, Kaipanla, news/feed, and watch-universe inputs are already used by downstream jobs. |
| Gemini scenario foresight | Ready | `yoga_opening_scenario_validator.py` produces scheduled phase artifacts and balanced pushes. |
| Intraday alert state machine | Ready, observe live | `yoga_alert_state.py` and `yoga_intraday_urgent_sentinel.py` now share state and dedupe successful pushes. |
| Position observation | Ready, whitelist-bound | `factor_backtest/intraday_watch.py` has multi-day artifacts and truth fill. |
| KPL observation line | Watch | Runs and records evidence, but should stay separated from core alert-state promotion. |
| `catalyst_hunter` line | Shadow | Keep shadow-only with explicit watermark until walk-forward promotion criteria are met. |
| Data Harbor review | Ready | Daily first/refresh review, evening AI observation, and accuracy report remain in TATA scope. |
| Truth validation | Ready, still accumulating | Gemini accuracy, intraday truth, KPL ledger, and catalyst replay form the validation loop. |
| Legacy experiments | Excluded | Old Top10, old watchdog, old stock pipeline, and V22/V23/V29 experiments are not current TATA core. |

## Minimum Integration Scope

TATA V1 should initially produce one read-only runtime view and one review view.

Runtime view sources:

- scheduler task definitions filtered to TATA V1 scope
- `track/opening_scenario/opening_scenario_YYYYMMDD_*.json`
- `track/alert_state/strong_alert_state_YYYYMMDD.json`
- `track/intraday_urgent/urgent_YYYYMMDD_*.jsonl`
- `factor_backtest/reports/intraday_watch/intraday_watch_YYYYMMDD_*.jsonl`
- KPL observation artifacts used by the current scheduler
- `track/catalyst_hunter_shadow_YYYYMMDD.json`

Review view sources:

- `track/data_harbor_daily_review_YYYYMMDD.json`
- `track/data_harbor_55_analysis_YYYYMMDD.json`
- `track/data_harbor_ai_accuracy_report_latest.json`
- `track/gemini_scenario_accuracy/*`
- `factor_backtest/reports/intraday_watch_truth/intraday_truth_YYYYMMDD_*.jsonl`
- catalyst replay and walk-forward artifacts

Excluded from V1 scope:

- old Top10 and stock pipeline outputs
- old watchdog alert lines
- V22/V23/V29 experiment outputs unless explicitly re-promoted
- midday Data Harbor review/AI scheduled pushes
- any execution or broker-facing module

## Phase Plan

### Phase 0: Documentation Freeze

Goal: freeze naming, boundaries, and module status.

Deliverables:

- `docs/tata_system_architecture_20260529.md`
- this integration plan
- explicit excluded-module policy

Acceptance:

- TATA spine is documented.
- Legacy modules are not described as TATA core.
- No runtime behavior changes are introduced.

### Phase 1: TATA Scope Registry

Goal: create a static, auditable mapping from scheduler methods/scripts to TATA categories.

Categories:

- `core`: direct TATA spine tasks
- `watch`: visible but conservative
- `shadow`: research/validation only
- `excluded`: not shown in main TATA views

Recommended output:

- `docs/tata_v1_scope_registry_20260529.md` first, then a machine-readable file only if needed.

Acceptance:

- Every TATA-relevant scheduler task has one category.
- Excluded tasks are listed explicitly.
- No scheduler behavior changes.

### Phase 2: TATA Runtime View Shadow Output

Goal: generate read-only TATA view artifacts without push.

Recommended artifacts:

- `track/tata_v1/tata_runtime_view_YYYYMMDD.json`
- `track/tata_v1/tata_runtime_view_YYYYMMDD.md`

Rules:

- Only aggregate existing artifacts.
- Do not create new push routes.
- Do not write to `strong_alert_state_YYYYMMDD.json`.
- Do not require KPL/catalyst/position sidecar state standardization yet.
- Treat the Phase 2 generator as a single read-only process first; do not add it to scheduler until the design is reviewed.

Acceptance:

- View can be regenerated deterministically for a trade date.
- Gemini and sentinel state transitions appear once per symbol/state.
- Position, KPL, and catalyst sections are visually separated.
- Excluded modules do not appear.
- Unknown sentinel `event_type` rows are visible through the unmapped alert-state audit file.
- Dense morning scheduler windows include latency drift in the view.

### Phase 3: Five-Day Shadow Acceptance

Goal: prove the runtime view is clean before any push integration.

Window:

- at least 5 trading days

Checks:

- no core TATA task is missing from the view
- no excluded task appears in the view
- no same-symbol same-state duplicate appears in the TATA state section
- catalyst remains shadow-watermarked
- KPL and position evidence do not upgrade Gemini alert-state directly

Acceptance:

- all five days pass, or failures are explained and fixed
- no push routing changes yet

### Phase 4: Review View Integration

Goal: align evening Data Harbor and truth validation under TATA wording.

Rules:

- Review view is allowed to summarize watch/shadow results.
- Watch/shadow truth must not update core thresholds automatically.
- Any threshold change requires a separate design gate.

Acceptance:

- Data Harbor, Gemini accuracy, intraday truth, KPL ledger, and catalyst replay are visible in one review artifact.
- Shadow lines are clearly marked.
- No execution language is introduced.

### Phase 5: Optional Push Profile

Goal: only after Phase 3 and Phase 4 pass, consider TATA-specific push routing.

Rules:

- Core risk upgrades may use urgent routing.
- Core repair/realization may use watch routing.
- Watch lines need conservative labels.
- Shadow lines do not use TATA main push.

Acceptance:

- push count does not increase versus the current equivalent observation scope
- same symbol/state is not pushed twice per day
- failures can be rolled back by disabling the TATA profile/view

## Risks

| Risk | Mitigation |
|---|---|
| Treating scheduler inventory as current architecture | Use the scope registry and excluded list. |
| Over-trusting `yoga_profile_manager.py` before inspection | Inspect current implementation before adding any TATA behavior. |
| KPL/catalyst/position evidence contaminating Gemini state | Keep `strong_alert_state` owned by Gemini + sentinel only. |
| `catalyst_hunter` promoted too early | Keep shadow watermark until walk-forward and design-gate promotion. |
| Old modules reappearing through push paths | Runtime view excludes them; push profile waits until later phases. |
| Midday Data Harbor reintroduced accidentally | Keep midday scheduled pushes out of TATA scope. |
| Truth validation back-feeds shadow lines into core thresholds | Treat watch/shadow truth as display-only unless promoted by design gate. |

## First Implementation Task

Do not start with push routing.

Start with:

```text
Build a read-only TATA scope registry and runtime-view generator.
```

Minimum expected output:

- a static TATA scope registry
- a `track/tata_v1/` JSON/Markdown view for one date
- tests or smoke validation that excluded tasks do not appear

This keeps the integration reversible and prevents legacy modules from being promoted by accident.
