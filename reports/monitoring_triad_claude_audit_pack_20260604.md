# Monitoring Triad Claude Audit Pack 20260604

## Audit Target

Review the first hardening patch for the YOGA monitoring triad:

- `Gemini 剧本前瞻`
- `盘中异动诊断哨兵`
- `紧急事件哨兵（保守版）`

The concrete failure case is `603920.SH 世运电路` on `2026-06-04`.

The observed gap before this patch:

- Gemini opening scenario monitored the symbol.
- Intraday watch did not include it because Gemini scenario symbols were not in the watch list.
- Urgent sentinel had the symbol as a Gemini candidate but did not emit a limit-up or near-limit-up event.
- Scheduler checked at `09:49` and then `10:17`, missing the early limit-up window.

## Patch Scope

Files changed:

- `factor_backtest/intraday_watch.py`
- `yoga_intraday_urgent_sentinel.py`
- `yoga_alert_state.py`
- `yoga_scheduler.py`

Explicit non-goals:

- No automatic trading.
- No `BUY`, `SELL`, `AUTO_PASS`, or `AUTO_REJECT` output path.
- No AI Gate routing.
- No stock pipeline routing.
- No credentials or config changes.

## Key Code Pointers

### 1. Gemini Scenario Symbols Enter Intraday Watch

File: `factor_backtest/intraday_watch.py`

- Lines `131-146`: `load_watch_list()` now merges manual positions, Gemini scenario watch items, then market watch items.
- Lines `264-282`: `gemini_scenario_watch_item()` converts opening scenario rows into read-only watch items.
- Lines `1275-1278`: `should_skip_gemini_positive_diagnosis()` prevents positive Gemini structural events from invoking LLM diagnosis.
- Lines `1999-2004`: positive Gemini events are marked as rule-only with `skipped_gemini_positive_rule`.

Audit focus:

- Confirm Gemini scenario symbols cannot generate trade actions through the intraday watch diagnosis/push path.
- Check whether skipping LLM for positive Gemini events is too broad or correctly conservative.
- Check whether dedupe order should prefer manual holdings over Gemini scenario when the same symbol appears in both.

### 2. Urgent Sentinel Limit-Up Events

File: `yoga_intraday_urgent_sentinel.py`

- Lines `354-376`: `script_limit_up_ref()` and `qualifies_script_limit_up()` add `script_limit_up` and `script_limit_up_near`.
- Lines `516-560`: `detect_events()` emits the new strength event from a closed minute window.
- Lines `574-586`: `script_limit_up_broken` emits when a prior limit-up state loosens.
- Lines `621-629`: `fetch_live_daily_bars()` fetches current-day cumulative 1-minute bars when local port data is missing.
- Lines `1273-1276`: `run_once()` falls back from local port bars to live cumulative bars before latest snapshot.

Audit focus:

- Verify the limit-up price inference from first minute open is acceptable for this data source.
- Check whether 10% limit-up is valid for all covered boards or whether ST / 科创 / 创业板 edge cases need board-specific limits.
- Check whether `script_limit_up_broken` may fire too often after a near-limit event.
- Check whether live cumulative bar fetch introduces unacceptable latency or Tushare quota risk.

### 3. Alert State Mapping

File: `yoga_alert_state.py`

- Lines `103-116`: maps `script_limit_up`, `script_limit_up_near`, `script_limit_up_broken` into existing alert states.
- Lines `320-337`: scores new script events as high-weight evidence.

Audit focus:

- Confirm `script_limit_up` mapping to `acceleration_watch` and `script_limit_up_near` mapping to `realization_confirmed` is correct.
- Confirm the state machine will not suppress a later stronger `script_limit_up` after a prior `script_limit_up_near`.
- Confirm cooldown behavior avoids duplicate pushes without hiding genuine escalation.

### 4. Scheduler Dense Window

File: `yoga_scheduler.py`

- Lines `161-174`: adds urgent sentinel checks at `09:52`, `09:55`, `09:58`, `10:02`, and `10:08`.

Audit focus:

- Confirm there are no task key collisions or scheduling side effects.
- Confirm this is enough for early board-sealing events without creating excessive push noise.
- Check whether the 09:52 task sharing the same minute as KPL deep review can block or delay either job.

## Local Verification Evidence

### Syntax

Command:

```bash
python3 -m py_compile yoga_intraday_urgent_sentinel.py yoga_alert_state.py factor_backtest/intraday_watch.py yoga_scheduler.py
```

Result: pass.

### Urgent Sentinel Replay

Command:

```bash
python3 yoga_intraday_urgent_sentinel.py run --date 20260604 --cutoff-time 09:53
```

Result:

- `candidate_count=9`
- `scanned_count=9`
- `event_count=1`
- `push_candidate_count=1`
- `pushed_count=0` because this was a no-push replay.
- `degraded_latest_only_count=0`, meaning the run used usable minute bars rather than latest-snapshot fallback.

Event detail from direct detector check:

- `09:53`: `script_limit_up_near`, close `62.50`, reference limit `62.70`, day-open move `+9.65%`.

Command:

```bash
python3 yoga_intraday_urgent_sentinel.py run --date 20260604 --cutoff-time 10:02
```

Result:

- `candidate_count=9`
- `scanned_count=9`
- `event_count=1`
- `push_candidate_count=1`
- `pushed_count=0` because this was a no-push replay.
- `degraded_latest_only_count=0`.

Event detail from direct detector check:

- `10:02`: `script_limit_up`, close `62.69`, reference limit `62.70`, day-open move `+9.98%`.

### Intraday Watch Coverage

Direct watch-list check:

- `603920.SH 世运电路`
- `role=gemini_script_watch`
- `source_family=gemini_scenario`
- `note=opening_scenario:t1105; read_only; no_auto_trade`

Direct detector check by `10:02`:

- `09:31`: `fast_rise`, close `58.80`
- `09:54`: `hit_limit_up`, close `62.60`

## Required Claude Review Output

Please return findings in this structure:

1. MUST-FIX
   - Bugs that can cause missed alerts, false urgent alerts, duplicate pushes, automatic trading boundary leaks, future leakage, or schema breakage.

2. SHOULD-FIX
   - Risk reducers that are not required before shadow/manual use but should be fixed before broad production rollout.

3. OK / ACCEPTED
   - Parts that are acceptable as implemented.

4. Test Gaps
   - Minimal additional replay or smoke tests needed.

5. Final Verdict
   - One of: `PASS`, `PASS_WITH_FIXES`, `BLOCKED`.

## Questions Claude Must Answer

1. Does this patch preserve the read-only/manual-review boundary end to end?
2. Can a Gemini scenario symbol trigger any model-generated entry/add language through `intraday_watch.py` despite the rule-only skip?
3. Does the alert state mapping allow `script_limit_up_near -> script_limit_up` escalation to push once, or can the prior state suppress the stronger event?
4. Is first-minute open a safe enough proxy for the limit-up reference under current Tushare minute data?
5. Are ST / 创业板 / 科创板 limit rules a MUST-FIX now or a later hardening item?
6. Could the live cumulative bar fallback overload Tushare during the dense 09:52-10:08 window?
7. Are there failure modes where the local port has stale bars and prevents live cumulative bars from being used?
8. Does adding urgent sentinel tasks at the same minute as other direct tasks create any scheduler starvation or dependency issue?

