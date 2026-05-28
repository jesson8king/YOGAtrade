# catalyst_hunter Edge Audit

- As of: `20260528`
- Local truth window: next-day daily cache available through `20260514` only
- Ready sample N: `62`
- Source files scanned: `24`
- Considered signal dates: `20260506, 20260507, 20260508, 20260511, 20260512, 20260513`

## One-line Conclusion

Next-day target hit rate 32.3% < 50%; no edge, do not wire notifications.

## Aggregate Metrics

| Metric | Value |
| --- | --- |
| Next-day open hits entry_zone | 83.9% |
| Next-day intraday hits target | 32.3% |
| Next-day intraday breaks stop_loss | 3.2% |
| Next-day close >= entry_zone lower | 80.6% |

## Sector Breakdown

| Sector | N | Open In Entry Zone | Hit Target | Break Stop |
| --- | --- | --- | --- | --- |
| 芯片 | 10 | 90.0% | 40.0% | 0.0% |
| 通信 | 10 | 90.0% | 50.0% | 0.0% |
| 智能电网 | 6 | 100.0% | 16.7% | 0.0% |
| 机器人概念 | 6 | 66.7% | 50.0% | 0.0% |
| 有色金属 | 5 | 80.0% | 20.0% | 0.0% |
| 电力 | 5 | 80.0% | 20.0% | 20.0% |
| 一季报增长 | 3 | 66.7% | 0.0% | 0.0% |
| 国产软件 | 3 | 100.0% | 33.3% | 0.0% |
| 面板 | 3 | 66.7% | 33.3% | 0.0% |
| 元器件 | 2 | 100.0% | 0.0% | 0.0% |
| 地产链 | 2 | 50.0% | 50.0% | 0.0% |
| AI应用 | 1 | 100.0% | 0.0% | 0.0% |

## Audit Boundary

- Read-only audit using local `track/catalyst_hunter_202605*.json` and `track/daily_cache/daily_202605*.pkl`.
- No broker/order/push path used.
- Dates without local next-day daily truth were excluded rather than guessed.
