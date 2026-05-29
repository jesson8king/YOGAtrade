# TATA System Architecture

## Name

TATA = Tactical Alert & Tracking Architecture.

Chinese name: TATA 战术异动追踪架构。

TATA is the new read-only observation system that separates the current active architecture from legacy YOGA-era modules.

## Current Spine

The current TATA spine is:

```text
Data Ingestion
-> Gemini Scenario Foresight
-> Intraday Alert State Machine
-> Position / KPL / catalyst_hunter Observation Lines
-> Data Harbor Review
-> Truth Validation
```

## Architecture Layers

### 1. Data Ingestion

Purpose: provide fresh and bounded inputs for all downstream observation modules.

Included inputs:

- KPL data and probes
- Tushare minute price/volume
- Kaipanla sector and auction traces
- news and feed files
- position and watch-universe inputs

### 2. Gemini Scenario Foresight

Purpose: compare the previous scenario brief with live price and evidence changes.

Primary module:

- `yoga_opening_scenario_validator.py`

Current responsibilities:

- identify breakdown risk
- identify scenario repair
- identify scenario realization
- send balanced intraday pushes for repair/realization after the opening critical window

### 3. Intraday Alert State Machine

Purpose: turn raw intraday detections into state transitions and suppress duplicate noise.

Primary modules:

- `yoga_alert_state.py`
- `yoga_intraday_urgent_sentinel.py`

Current states:

- `none`
- `watch_repair`
- `repair_confirmed`
- `realization_confirmed`
- `acceleration_watch`
- `exhaustion_watch`
- `risk_warning`
- `risk_confirmed`

State file:

- `track/alert_state/strong_alert_state_YYYYMMDD.json`
- writer guard: only `yoga_opening_scenario_validator.py` and `yoga_intraday_urgent_sentinel.py`
  may write this file

Push rule:

- repeated same-state hits do not push again
- state upgrades can push
- risk states pre-empt normal cooldowns
- `last_pushed_state` is written only after confirmed push delivery
- `exhaustion_watch` is review-only in V1; it is not a first-entry push state

Priority table:

| State | Priority | Push level | First-entry push |
|---|---:|---|---|
| `none` | 0 | `INFO` | no |
| `watch_repair` | 1 | `INFO` | no |
| `repair_confirmed` | 2 | `WATCH` | yes |
| `exhaustion_watch` | 2 | `REVIEW` | no |
| `realization_confirmed` | 3 | `WATCH` | yes |
| `acceleration_watch` | 4 | `URGENT` | yes |
| `risk_warning` | 5 | `URGENT` | yes |
| `risk_confirmed` | 6 | `URGENT` | yes |

### 4. Observation Lines

Purpose: keep active observation branches separate so evidence does not drift across modules.

Current active lines:

- Position intraday monitor: `factor_backtest/intraday_watch.py`
- KPL observation and execution line
- `catalyst_hunter` shadow line

Boundary:

- position monitoring is for held/watch names
- KPL remains an independent observation/execution evidence line
- `catalyst_hunter` remains shadow-only until walk-forward acceptance is sufficient

### 5. Data Harbor Review

Purpose: turn daily evidence into review artifacts and next-day observation context.

Current active scope:

- daily review first pass
- daily review refresh pass
- evening AI observation
- AI accuracy report
- accelerated evolution ledger and dashboard

Removed from the active TATA spine:

- midday Data Harbor review push
- midday Data Harbor AI push

### 6. Truth Validation

Purpose: verify whether the observation modules actually worked.

Current validation loops:

- Gemini scenario accuracy tracking
- intraday truth fill
- KPL execution ledger
- catalyst T+1/T+2 replay
- catalyst walk-forward acceptance
- Data Harbor AI accuracy report

## Legacy Exclusion Rule

The following modules are not part of the current TATA spine:

- old Top10 monitoring
- old watchdog line
- old stock pipeline
- legacy AI Gate automatic trading semantics
- historical V22 / V23 / V29 experiment lines unless explicitly re-promoted

They may remain in the repository or scheduler as historical, shadow, or research artifacts, but they must not be described as current TATA core architecture.

## Safety Boundary

TATA is read-only observation infrastructure.

It does not authorize:

- `BUY`
- `SELL`
- `AUTO_PASS`
- `AUTO_REJECT`
- broker routing
- automatic position changes

Any promotion from observation to execution requires separate acceptance evidence and an explicit design gate.
