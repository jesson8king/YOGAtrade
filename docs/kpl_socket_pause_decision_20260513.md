# KPL Socket Pause Decision - 2026-05-13

## Decision

As of 2026-05-13, the KPL Socket route is paused for near-term YOGA work.

It must not block:

- Tushare realtime minute price/volume port work.
- KPL HTTP read-only data-port wrapper work.
- KPL HTTP evidence-only adapter validation.

## Current Source Split

- Tushare realtime minute: minute-level price/volume foundation.
- KPL HTTP: high-value realtime ecology supplement, including auction, limit-up ecology, and selected stock bid evidence.
- KPL Socket: paused route, retained only as historical risk context.

## Non-Goals

- Do not continue changing KPL HTTP parameters because of Socket failures.
- Do not treat Socket login failure as a blocker for KPL HTTP wrappers.
- Do not use Socket snapshots in AI prompts, strategy inputs, production actions, or permission elevation.

## Resume Conditions

Socket work may only resume as a separate protocol project after explicit user approval.

Any future Socket promotion must prove, in live windows:

- Login succeeds.
- Subscription succeeds.
- Fresh snapshots update.
- Snapshot fields are complete.
- Freshness is explicitly marked.
- HTTP cross-checks explain or confirm Socket output.

Until then, Socket remains out of the main acceptance path.
