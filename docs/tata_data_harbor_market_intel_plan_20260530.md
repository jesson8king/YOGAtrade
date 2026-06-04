# TATA Data Harbor Market Intel Plan

## Goal

Add a read-only `market_intel` sidecar to Data Harbor so TATA gains richer post-close context without changing any execution boundary.

## Scope

The sidecar includes:

- concept block flow
- industry block flow
- northbound daily flow
- dragon tiger list
- key-stock margin detail
- key-stock holder-count changes
- key-stock unlock schedule
- key-stock news
- Eastmoney minute-kline structure digest for key stocks

Current excluded item:

- `mootdx` microstructure
  - reason: project environment does not currently include `mootdx`; this remains an explicit follow-up instead of a silent partial implementation.

## Data Harbor Usage

`yoga_data_harbor_daily_review.py` should use the sidecar in three ways:

1. Add a `市场情报补充` section in markdown.
   - Purpose: explain why the close looked this way.
   - Source fields: `review_highlights`, `news_digest`, `concept_block_flow`, `industry_block_flow`, `northbound`, `dragon_tiger`, `minute_kline_digest`.

2. Add structured summary fields.
   - New summary fields:
     - `market_intel`
     - `market_intel_highlights`
   - Purpose: let downstream TATA modules consume the same data without reparsing markdown.

3. Extend evidence and trust surfaces.
   - Add the sidecar to `input_sources`, `source_reliability`, and `evidence_index`.
   - Boundary: supporting-only, never core close truth.

## TATA Usage

### 1. Data Harbor Review

Use the sidecar to improve review explanation quality:

- concept/industry flow -> explain sector ranking and rotation
- northbound -> explain whether the day had broad external funding support
- dragon tiger -> explain whether leading names received institutional-style attention
- key-stock news -> explain catalyst alignment for strongest samples
- key-stock minute kline digest -> explain whether the strongest sample closed with late acceleration or late fade

### 2. Evening 5.5 Observation

Use only compressed highlights in `yoga_data_harbor_55_analysis.py`:

- add market-intel lines to `evidence_digest.close_summary`
- add sample-level late-structure lines to `evidence_digest.minute_rhythm`
- add catalyst/flow lines to `market_strength.drivers`

Boundary:

- no new action semantics
- no automatic promotion to truth loop
- no position or broker routing effects

### 3. Opening Scenario Validator

Planned next-step consumption:

- previous-night key-stock news and late-structure digest become opening priors
- use for `repair / realization / exhaustion` explanation only
- do not bypass existing Tushare/KPL evidence checks

### 4. Intraday Watch

Planned next-step consumption:

- prior-day dragon-tiger / margin / holder / unlock data become stock-level risk or support context
- treat as static daily context, not live trigger input

### 5. Truth Validation

Planned next-step consumption:

- compare evening continuation candidates against next-day realized top sectors
- compare late-structure labels (`late_acceleration`, `late_fade`) against next-day opening follow-through

## Safety Boundary

This sidecar is strictly:

- read-only
- review-only
- observation-only

It must not authorize:

- BUY
- SELL
- AUTO_PASS
- broker routing
- position mutation

## Follow-Up

1. Add optional `mootdx` microstructure sidecar after dependency approval.
2. Feed key-stock late-structure and catalyst context into `yoga_opening_scenario_validator.py`.
3. Add accuracy hooks so TATA can evaluate whether these new context fields improve next-day observation quality.
