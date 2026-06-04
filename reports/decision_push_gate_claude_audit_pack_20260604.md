# Decision Push Gate Claude Audit Pack 20260604

## User Goal

High-frequency monitoring should continue for manual positions, Gemini script tickets, and THS self-selected watchlist tickets. ServerChan/FangTang push should be low-frequency and only emit decision-grade information:

- high probability prediction
- clear direction
- clear price boundaries such as trigger, support, resistance, stop/invalid, target
- no auto-trade, no BUY/SELL/AUTO_PASS wording

## Changed Files

- `yoga_decision_push_gate.py`
- `factor_backtest/intraday_watch.py`
- `yoga_intraday_urgent_sentinel.py`
- `tests/test_decision_push_gate.py`

Related previous watch-universe change:

- `yoga_watch_universe.py`
- `tests/test_ths_self_selected_universe.py`
- local runtime list: `track/ths_self_selected_watchlist.json`

## Intended Logic

`yoga_decision_push_gate.py` is the shared gate.

Intraday diagnosis path:

1. Continue scanning all watch items.
2. Continue writing reports and assist signals.
3. Before FangTang push, call `intraday_decision_verdict(record, min_conf)`.
4. Push only if:
   - confidence >= `max(0.70, --push-min-conf)`
   - action/event direction is bullish or risk, not mixed
   - current price exists
   - at least two price boundaries exist among trigger/support/resistance/stop/target

Urgent sentinel path:

1. Continue detecting urgent events.
2. Continue cooldown/state filtering.
3. Before FangTang push, call `urgent_decision_verdict(event, confidence)`.
4. Confidence comes from `confidence_override` if present, otherwise `confidence_for_event(event)`.
5. Push only if the same decision-grade checks pass.

## Audit Focus

Please review for MUST-FIX issues only unless a SHOULD-FIX is materially relevant:

1. False negatives: could high-quality urgent risk/strength events be blocked because price boundary extraction is too strict?
2. False positives: can low-confidence/redball-only/no-boundary events still reach FangTang?
3. Runtime threshold: does intraday path really honor `max(0.70, --push-min-conf)`?
4. Existing Gemini boundary: Gemini scenario tickets should not call LLM in `intraday_watch`; urgent rule events can still push if they meet decision-grade price/probability checks.
5. Self-selected watchlist: THS tickets should be monitored as `ths_self_selected`/`market_watch`/read-only, but FangTang should only push decision-grade events.
6. Safety wording: no BUY/SELL/AUTO_PASS/AUTO_REJECT or automatic trading implication should be emitted.
7. State/cooldown: new gate should not break existing duplicate suppression.

## Verification Already Run

```bash
python3 -m py_compile yoga_decision_push_gate.py factor_backtest/intraday_watch.py yoga_intraday_urgent_sentinel.py tests/test_decision_push_gate.py tests/test_ths_self_selected_universe.py
```

Passed.

```bash
python3 -m unittest tests.test_decision_push_gate tests.test_ths_self_selected_universe
```

Passed: 6 tests.

```bash
python3 - <<'PY'
from pathlib import Path
from yoga_watch_universe import load_ths_self_selected_universe
from yoga_intraday_urgent_sentinel import load_candidates
watch = load_ths_self_selected_universe(Path('.'), '20260604')
cands = load_candidates('20260604')
ths = [r for r in cands if r.get('source_family') == 'ths_self_selected']
print('ths_watchlist_count', len(watch))
print('urgent_sentinel_ths_count', len(ths))
PY
```

Output:

```text
ths_watchlist_count 36
urgent_sentinel_ths_count 33
```

The other three THS screenshots names are covered by higher-priority sources:

- `300265.SZ` manual position
- `603920.SH` Gemini scenario
- `300136.SZ` manual position

```bash
PYTHONPATH=.:factor_backtest python3 - <<'PY'
from factor_backtest.intraday_watch import should_push_signal
base = {
    'watch_item': {'ts_code': '002579.SZ', 'entry_zone_low': 17.4, 'entry_zone_high': 18.2, 'target': 18.8},
    'alert': {'time': '2026-06-04 10:00:00', 'category': 'structure', 'sub_event': 'fast_rise', 'close': 18.25, 'extra': {'ref_price': 18.2}},
    'diagnosis': {'action': 'enter', 'confidence': 0.73},
    'window_summary': {'low': 17.45, 'high': 18.32},
}
print('allow_high_conf', should_push_signal(dict(base), 0.65, {}))
low = dict(base)
low['diagnosis'] = {'action': 'enter', 'confidence': 0.69}
print('block_low_conf', should_push_signal(low, 0.65, {}))
PY
```

Output:

```text
allow_high_conf True
block_low_conf False
```

## Expected Review Output

Use this structure:

- MUST-FIX
- SHOULD-FIX
- OK
- Test Gaps
- Final Verdict: PASS or BLOCKED
