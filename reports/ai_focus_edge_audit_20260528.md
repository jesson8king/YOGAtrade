# ai_focus Edge Audit

- As of: `20260528`
- Local truth window: next-day daily cache available through `20260514` only
- Ready sample N: `58`
- Snapshot files scanned: `18`
- Considered signal dates: `20260506, 20260507, 20260508, 20260511, 20260512, 20260512`

## One-line Conclusion

Next-day close positive rate 56.9% with N=58; edge exists on the audited local-truth window.

## Aggregate Metrics

| Metric | Value |
| --- | --- |
| Next-day open positive rate | 27.6% |
| Next-day close positive rate | 56.9% |
| Average next-day open return | 0.09% |
| Average next-day close return | 1.02% |

## Source Breakdown

| Source | N | Open Positive | Close Positive | Avg Open Return | Avg Close Return |
| --- | --- | --- | --- | --- | --- |
| intel_auto | 36 | 25.0% | 44.4% | 0.03% | 0.74% |
| trend_rider | 9 | 44.4% | 66.7% | 0.12% | 0.24% |
| hunter | 8 | 0.0% | 75.0% | -0.99% | 0.90% |
| global_linkage | 5 | 60.0% | 100.0% | 2.20% | 4.63% |

## Audit Boundary

- Read-only audit using local `track/snapshots/yoga_state_202605*.json` and `track/daily_cache/daily_202605*.pkl`.
- No broker/order/push path used.
- Dates without local next-day daily truth were excluded rather than guessed.
