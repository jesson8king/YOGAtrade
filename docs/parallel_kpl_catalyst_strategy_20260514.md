# Parallel KPL and Catalyst Strategy

Date: 2026-05-14

Status: strategic direction only. This document does not authorize stock_pipeline routing, AI Gate routing, alerts, watchlists, buy decisions, or position changes.

## Core Direction

`KPL observation acceptance` and `catalyst_hunter` must be treated as two parallel primary lines, not a strict serial chain.

## Line A: KPL Observation Acceptance

Purpose:

- confirm the same-day strongest mainline
- verify whether capital expansion is actually happening
- confirm auction and `09:31-09:45` minute structure with read-only evidence

Current role:

- same-day ecology confirmation
- same-day expansion validation
- live evidence accumulation through scheduler-driven read-only acceptance

## Line B: Catalyst Hunter

Purpose:

- discover forward-looking catalyst-driven observation candidates
- keep only high-selectivity, low-frequency rows with replay support

Current role:

- pre-market or next-day observation source
- independent shadow research line
- not blocked by KPL disagreement

## Shared Confirmation Layer

`Tushare minute` is a shared confirmation layer for both lines.

It is not a parent strategy and it must not force either line into a strict dependency on the other.

## Decision Rule

- resonance between `KPL observation acceptance` and `catalyst_hunter` is a confidence boost
- lack of resonance does not invalidate either line by itself
- each line can remain independently actionable within its own read-only or shadow boundary

## Current Practical Meaning

- `KPL observation acceptance` is the active live evidence line
- `catalyst_hunter` remains a promising shadow line that still needs live candidate availability to recover
- future planning and summaries should preserve the parallel-line framing
