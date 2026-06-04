# Relay Intraday C-with-Guardrails Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add relay-backed confirmation and guarded THS/TATA generated boundaries so FangTang can push only decision-grade, read-only manual-review signals.

**Architecture:** Keep Tushare/local 1min as the discovery source. Add a relay helper that normalizes snapshot, 5min kline, KPL snapshot, and emotion context; then add pure guardrail functions that decide whether generated THS/TATA boundaries are safe enough for push gate consumption. Integrate those contexts into `intraday_watch` and `urgent_sentinel` without allowing relay data to overwrite manual/Gemini boundaries.

**Tech Stack:** Python 3, stdlib `unittest`, `requests`, existing YOGA modules (`factor_backtest/intraday_watch.py`, `yoga_intraday_urgent_sentinel.py`, `yoga_decision_push_gate.py`).

**Commit policy:** Do not commit unless the user explicitly asks; the environment instruction overrides the generic skill suggestion to commit.

---

## File Map

- Create `yoga_relay_market_context.py`: relay HTTP access, schema normalization, freshness checks, THS/TATA boundary generation, structure verdicts.
- Create `tests/test_relay_market_context.py`: pure tests for missing relay, stale 5min, single ref boundary, snapshot conflict, successful guarded THS boundary.
- Modify `yoga_decision_push_gate.py`: allow prevalidated generated boundaries to feed decision verdicts while preserving source-count guardrails and manual/Gemini behavior.
- Modify `factor_backtest/intraday_watch.py`: fetch relay context only for detected alerts, attach context to records/reports, use generated THS/TATA boundaries only after relay guardrails pass.
- Modify `yoga_intraday_urgent_sentinel.py`: attach relay context to candidate push events and block THS/TATA pushes when relay guardrails fail.
- Modify `tests/test_decision_push_gate.py`: add tests proving generated boundaries can pass only with independent source guardrails.

---

### Task 1: Add Relay Context Helper Skeleton and Missing-Context Behavior

**Files:**
- Create: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_relay_market_context.py`
- Test: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_relay_market_context.py`

- [ ] **Step 1: Write failing tests for missing relay context**

Add this test file:

```python
import unittest

from yoga_relay_market_context import (
    RelayFetchResult,
    missing_context,
    relay_context_is_fresh,
)


class RelayMarketContextTest(unittest.TestCase):
    def test_missing_context_is_not_fresh(self) -> None:
        context = missing_context("snapshot", "relay_unavailable")

        self.assertEqual("missing", context["status"])
        self.assertEqual("relay_unavailable", context["reason"])
        self.assertFalse(relay_context_is_fresh(context, max_age_seconds=90))

    def test_fetch_result_defaults_to_missing(self) -> None:
        result = RelayFetchResult.missing("kline_5m", "timeout")

        self.assertEqual("kline_5m", result["kind"])
        self.assertEqual("missing", result["status"])
        self.assertEqual("timeout", result["reason"])
        self.assertEqual([], result["rows"])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: FAIL with `ModuleNotFoundError: No module named 'yoga_relay_market_context'`.

- [ ] **Step 3: Create minimal relay helper data shapes**

Create `yoga_relay_market_context.py`:

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only relay market context helpers for intraday monitors."""

from __future__ import annotations

import datetime as dt
import math
import os
import time
from typing import Any, TypedDict

import requests


DEFAULT_RELAY_BASE_URL = "http://127.0.0.1:5088"
DEFAULT_TIMEOUT_SECONDS = 2.0
SNAPSHOT_MAX_AGE_SECONDS = 90
KLINE_MAX_AGE_SECONDS = 180
KPL_MAX_AGE_SECONDS = 120


class RelayFetchResult(TypedDict):
    kind: str
    status: str
    reason: str
    source: str
    ts: str
    latency_ms: int | None
    rows: list[dict[str, Any]]
    payload: dict[str, Any]

    @classmethod
    def missing(cls, kind: str, reason: str) -> "RelayFetchResult":
        return {
            "kind": kind,
            "status": "missing",
            "reason": reason,
            "source": "relay",
            "ts": "",
            "latency_ms": None,
            "rows": [],
            "payload": {},
        }


def numeric(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def parse_time(value: Any) -> dt.datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d %H:%M:%S", "%H:%M:%S", "%H:%M"):
        try:
            parsed = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt.startswith("%H"):
            today = dt.datetime.now()
            return parsed.replace(year=today.year, month=today.month, day=today.day)
        return parsed
    return None


def relay_context_is_fresh(context: dict[str, Any], max_age_seconds: int) -> bool:
    if context.get("status") != "ok":
        return False
    ts = parse_time(context.get("ts"))
    if ts is None:
        return False
    age = (dt.datetime.now() - ts).total_seconds()
    return 0 <= age <= max_age_seconds


def missing_context(kind: str, reason: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "status": "missing",
        "reason": reason,
        "source": "relay",
        "ts": "",
        "latency_ms": None,
    }
```

- [ ] **Step 4: Run tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: PASS, 2 tests.

---

### Task 2: Add Relay HTTP Fetchers With Schema Normalization

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_relay_market_context.py`
- Test: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_relay_market_context.py`

- [ ] **Step 1: Add failing tests for mocked fetchers**

Append to `RelayMarketContextTest`:

```python
    def test_snapshot_batch_normalizes_rows(self) -> None:
        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {"code": "002579", "price": 20.5, "limit_up": 21.4, "ts": "2099-01-01 10:00:00"}
                    ]
                }

        calls = []

        def fake_post(url, json=None, headers=None, timeout=None):
            calls.append((url, json, timeout))
            return FakeResponse()

        from yoga_relay_market_context import fetch_relay_snapshot_batch

        result = fetch_relay_snapshot_batch(["002579.SZ"], post=fake_post, base_url="http://relay")

        self.assertEqual("ok", result["status"])
        self.assertEqual(1, len(result["rows"]))
        self.assertEqual("002579.SZ", result["rows"][0]["ts_code"])
        self.assertEqual(20.5, result["rows"][0]["price"])
        self.assertEqual(21.4, result["rows"][0]["limit_up"])
        self.assertIn("/api/snapshot/batch", calls[0][0])

    def test_kline_normalizes_rows(self) -> None:
        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {"time": "2099-01-01 10:00:00", "open": 10, "high": 11, "low": 9, "close": 10.8, "volume": 1000, "amount": 0}
                    ]
                }

        def fake_get(url, params=None, headers=None, timeout=None):
            return FakeResponse()

        from yoga_relay_market_context import fetch_relay_kline

        result = fetch_relay_kline("002579.SZ", get=fake_get, base_url="http://relay")

        self.assertEqual("ok", result["status"])
        self.assertEqual("2099-01-01 10:00:00", result["rows"][0]["time"])
        self.assertEqual(10.8, result["rows"][0]["close"])
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: FAIL because `fetch_relay_snapshot_batch` and `fetch_relay_kline` are not defined.

- [ ] **Step 3: Implement fetchers**

Append to `yoga_relay_market_context.py`:

```python

def relay_base_url() -> str:
    return os.environ.get("YOGA_RELAY_BASE_URL", DEFAULT_RELAY_BASE_URL).rstrip("/")


def relay_headers() -> dict[str, str]:
    token = os.environ.get("YOGA_RELAY_SECRET", "").strip()
    return {} if not token else {"Authorization": f"Bearer {token}"}


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if "." in text:
        return text
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) != 6:
        return text
    suffix = "SH" if digits.startswith(("5", "6", "9")) else "SZ"
    return f"{digits}.{suffix}"


def relay_code(ts_code: str) -> str:
    return normalize_ts_code(ts_code).split(".")[0]


def _rows_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        data = payload.get("data") or payload.get("rows") or payload.get("items")
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        if isinstance(data, dict):
            return [data]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def fetch_relay_snapshot_batch(
    ts_codes: list[str],
    *,
    post=requests.post,
    base_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResult:
    if not ts_codes:
        return RelayFetchResult.missing("snapshot_batch", "empty_codes")
    started = time.monotonic()
    try:
        response = post(
            f"{base_url or relay_base_url()}/api/snapshot/batch",
            json={"codes": [relay_code(code) for code in ts_codes]},
            headers=relay_headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return RelayFetchResult.missing("snapshot_batch", "fetch_failed")
    rows = []
    for row in _rows_from_payload(payload):
        code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not code:
            continue
        rows.append({
            "ts_code": code,
            "price": numeric(row.get("price")),
            "pre_close": numeric(row.get("pre_close")),
            "open": numeric(row.get("open")),
            "high": numeric(row.get("high")),
            "low": numeric(row.get("low")),
            "limit_up": numeric(row.get("limit_up")),
            "limit_down": numeric(row.get("limit_down")),
            "volume": numeric(row.get("volume")),
            "amount": numeric(row.get("amount")),
            "buy_vol": numeric(row.get("buy_vol")),
            "sell_vol": numeric(row.get("sell_vol")),
            "turnover_rate": numeric(row.get("turnover_rate")),
            "total_mv": numeric(row.get("total_mv")),
            "circ_mv": numeric(row.get("circ_mv")),
            "source": str(row.get("_source") or row.get("source") or "relay_snapshot"),
            "ts": str(row.get("ts") or now_iso()),
        })
    return {
        "kind": "snapshot_batch",
        "status": "ok" if rows else "missing",
        "reason": "ok" if rows else "empty_rows",
        "source": "relay",
        "ts": now_iso(),
        "latency_ms": int((time.monotonic() - started) * 1000),
        "rows": rows,
        "payload": payload if isinstance(payload, dict) else {},
    }


def fetch_relay_kline(
    ts_code: str,
    *,
    klt: int = 5,
    lmt: int = 48,
    get=requests.get,
    base_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResult:
    started = time.monotonic()
    try:
        response = get(
            f"{base_url or relay_base_url()}/api/kline/minute",
            params={"code": relay_code(ts_code), "klt": klt, "lmt": lmt},
            headers=relay_headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return RelayFetchResult.missing(f"kline_{klt}m", "fetch_failed")
    rows = []
    for row in _rows_from_payload(payload):
        time_text = str(row.get("time") or row.get("datetime") or row.get("trade_time") or "")
        if not time_text:
            continue
        rows.append({
            "time": time_text,
            "open": numeric(row.get("open")),
            "high": numeric(row.get("high")),
            "low": numeric(row.get("low")),
            "close": numeric(row.get("close")),
            "volume": numeric(row.get("volume") or row.get("vol")),
            "amount": numeric(row.get("amount")),
            "source": str(row.get("_source") or row.get("source") or f"relay_{klt}m"),
            "ts": str(row.get("ts") or time_text),
        })
    return {
        "kind": f"kline_{klt}m",
        "status": "ok" if rows else "missing",
        "reason": "ok" if rows else "empty_rows",
        "source": "relay",
        "ts": now_iso(),
        "latency_ms": int((time.monotonic() - started) * 1000),
        "rows": rows,
        "payload": payload if isinstance(payload, dict) else {},
    }
```

- [ ] **Step 4: Run tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: PASS.

---

### Task 3: Add Relay Structure Verdict and Generated Boundary Guardrails

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_relay_market_context.py`
- Test: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_relay_market_context.py`

- [ ] **Step 1: Add failing guardrail tests**

Append to `RelayMarketContextTest`:

```python
    def test_single_limit_price_cannot_generate_boundary_verdict(self) -> None:
        from yoga_relay_market_context import generated_ths_boundaries

        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "hit_limit_up", "close": 11.0, "limit_price": 11.0},
            snapshot={"status": "ok", "price": 11.0, "limit_up": 11.0, "ts": "2099-01-01 10:00:00"},
            kline_5m=[{"time": "2099-01-01 09:55:00", "open": 10.0, "high": 11.0, "low": 10.5, "close": 10.9, "volume": 1000}],
            kpl={"status": "ok", "active_buy_ratio": 0.6, "net_money": 1000000, "ts": "2099-01-01 10:00:00"},
        )

        self.assertFalse(result["allow"])
        self.assertEqual("insufficient_independent_boundaries", result["reason"])

    def test_closed_5m_structure_with_kpl_can_generate_boundaries(self) -> None:
        from yoga_relay_market_context import generated_ths_boundaries

        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "fast_rise", "close": 10.8},
            snapshot={"status": "ok", "price": 10.82, "ts": "2099-01-01 10:00:00"},
            kline_5m=[
                {"time": "2099-01-01 09:45:00", "open": 10.0, "high": 10.3, "low": 9.9, "close": 10.2, "volume": 1000},
                {"time": "2099-01-01 09:50:00", "open": 10.2, "high": 10.5, "low": 10.1, "close": 10.4, "volume": 1100},
                {"time": "2099-01-01 09:55:00", "open": 10.4, "high": 10.85, "low": 10.35, "close": 10.75, "volume": 2200},
            ],
            kpl={"status": "ok", "active_buy_ratio": 0.58, "net_money": 1000000, "ts": "2099-01-01 10:00:00"},
        )

        self.assertTrue(result["allow"])
        self.assertEqual("relay_generated_ths", result["boundary_origin"])
        self.assertTrue(result["has_closed_5min_source"])
        self.assertGreaterEqual(result["boundary_count"], 2)

    def test_snapshot_conflict_blocks_generated_boundaries(self) -> None:
        from yoga_relay_market_context import generated_ths_boundaries

        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "fast_rise", "close": 10.8},
            snapshot={"status": "ok", "price": 10.1, "ts": "2099-01-01 10:00:00"},
            kline_5m=[
                {"time": "2099-01-01 09:50:00", "open": 10.2, "high": 10.5, "low": 10.1, "close": 10.4, "volume": 1100},
                {"time": "2099-01-01 09:55:00", "open": 10.4, "high": 10.85, "low": 10.35, "close": 10.75, "volume": 2200},
            ],
            kpl={"status": "ok", "active_buy_ratio": 0.58, "net_money": 1000000, "ts": "2099-01-01 10:00:00"},
        )

        self.assertFalse(result["allow"])
        self.assertEqual("snapshot_conflicts_with_trigger", result["reason"])
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: FAIL because `generated_ths_boundaries` is undefined.

- [ ] **Step 3: Implement generated boundary guardrails**

Append to `yoga_relay_market_context.py`:

```python

def closed_5m_rows(rows: list[dict[str, Any]], *, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    now = now or dt.datetime.now()
    closed = []
    for row in rows:
        parsed = parse_time(row.get("time"))
        if parsed is None:
            continue
        if parsed + dt.timedelta(minutes=5) <= now:
            closed.append(row)
    return closed


def generated_boundary_missing(reason: str) -> dict[str, Any]:
    return {
        "allow": False,
        "reason": reason,
        "boundary_origin": "relay_generated_ths",
        "trigger_price": None,
        "support_price": None,
        "stop_price": None,
        "target_price": None,
        "boundary_sources": [],
        "boundary_count": 0,
        "has_closed_5min_source": False,
    }


def kpl_has_no_contradiction(direction: str, kpl: dict[str, Any]) -> bool:
    if kpl.get("status") != "ok":
        return False
    active_buy_ratio = numeric(kpl.get("active_buy_ratio"))
    net_money = numeric(kpl.get("net_money"))
    active_sell = numeric(kpl.get("active_sell"))
    big_order_sell = numeric(kpl.get("big_order_sell"))
    if direction == "bullish":
        if active_buy_ratio is not None and active_buy_ratio < 0.50:
            return False
        if net_money is not None and net_money < 0:
            return False
        return active_buy_ratio is not None or net_money is not None
    if direction == "risk":
        return bool((active_sell or 0.0) > 0 or (big_order_sell or 0.0) > 0 or (net_money is not None and net_money < 0))
    return False


def generated_ths_boundaries(
    *,
    direction: str,
    alert: dict[str, Any],
    snapshot: dict[str, Any],
    kline_5m: list[dict[str, Any]],
    kpl: dict[str, Any],
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    if direction not in {"bullish", "risk"}:
        return generated_boundary_missing("direction_not_clear")
    if snapshot.get("status") != "ok":
        return generated_boundary_missing("snapshot_missing")
    snapshot_price = numeric(snapshot.get("price"))
    alert_close = numeric(alert.get("close") or alert.get("close_at_fire"))
    if snapshot_price is None or alert_close is None:
        return generated_boundary_missing("missing_current_price")
    if direction == "bullish" and snapshot_price < alert_close * 0.995:
        return generated_boundary_missing("snapshot_conflicts_with_trigger")
    if direction == "risk" and snapshot_price > alert_close * 1.005:
        return generated_boundary_missing("snapshot_conflicts_with_trigger")
    closed = closed_5m_rows(kline_5m, now=now)
    if len(closed) < 2:
        return generated_boundary_missing("closed_5min_missing")
    latest = closed[-1]
    previous = closed[-2]
    latest_close = numeric(latest.get("close"))
    latest_low = numeric(latest.get("low"))
    latest_high = numeric(latest.get("high"))
    previous_high = numeric(previous.get("high"))
    previous_low = numeric(previous.get("low"))
    if latest_close is None or latest_low is None or latest_high is None:
        return generated_boundary_missing("closed_5min_incomplete")
    sources: list[str] = []
    trigger = None
    support = None
    stop = None
    target = None
    if direction == "bullish":
        if previous_high is None or latest_close <= previous_high:
            return generated_boundary_missing("five_min_not_confirmed")
        trigger = latest_close
        support = latest_low
        stop = previous_low or latest_low
        limit_up = numeric(snapshot.get("limit_up"))
        target = limit_up if limit_up is not None and limit_up > latest_close else latest_high
        sources.extend(["closed_5min_breakout_close", "closed_5min_pivot_low"])
        if limit_up is not None:
            sources.append("relay_limit_price")
    else:
        if previous_low is None or latest_close >= previous_low:
            return generated_boundary_missing("five_min_not_confirmed")
        trigger = latest_close
        support = previous_low
        stop = latest_high
        target = numeric(snapshot.get("limit_down")) or latest_low
        sources.extend(["closed_5min_breakdown_close", "closed_5min_platform_low"])
    if not kpl_has_no_contradiction(direction, kpl):
        return generated_boundary_missing("kpl_contradiction_or_missing")
    sources.append("kpl_money_confirmed")
    independent = []
    for source in sources:
        if source not in independent:
            independent.append(source)
    if len(independent) < 2 or not any(source.startswith("closed_5min") for source in independent):
        return generated_boundary_missing("insufficient_independent_boundaries")
    return {
        "allow": True,
        "reason": "relay_generated_boundary_ok",
        "boundary_origin": "relay_generated_ths",
        "trigger_price": trigger,
        "support_price": support,
        "stop_price": stop,
        "target_price": target,
        "boundary_sources": independent,
        "boundary_count": len(independent),
        "has_closed_5min_source": True,
    }
```

- [ ] **Step 4: Run tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: PASS.

---

### Task 4: Extend Decision Gate to Consume Generated Boundaries Safely

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_decision_push_gate.py`
- Test: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_decision_push_gate.py`

- [ ] **Step 1: Add failing generated-boundary tests**

Append to `DecisionPushGateTest`:

```python
    def test_intraday_generated_boundaries_can_pass_with_guardrails(self) -> None:
        record = {
            "watch_item": {"ts_code": "002579.SZ", "source_family": "ths_self_selected"},
            "alert": {"sub_event": "fast_rise", "close": 10.8},
            "diagnosis": {"action": "enter", "confidence": 0.74},
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 10.75,
                "support_price": 10.35,
                "stop_price": 10.1,
                "target_price": 11.0,
                "boundary_sources": ["closed_5min_breakout_close", "kpl_money_confirmed"],
                "has_closed_5min_source": True,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertTrue(verdict["allow"])
        self.assertIn("closed_5min_breakout_close", verdict["boundary_sources"])

    def test_intraday_generated_boundaries_block_without_closed_5m_source(self) -> None:
        record = {
            "watch_item": {"ts_code": "002579.SZ", "source_family": "ths_self_selected"},
            "alert": {"sub_event": "fast_rise", "close": 10.8},
            "diagnosis": {"action": "enter", "confidence": 0.74},
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 10.75,
                "support_price": 10.35,
                "stop_price": 10.1,
                "target_price": 11.0,
                "boundary_sources": ["snapshot_validated_trigger", "relay_limit_price"],
                "has_closed_5min_source": False,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_decision_push_gate
```

Expected: first generated-boundary test fails because decision gate ignores `generated_boundaries`.

- [ ] **Step 3: Update `intraday_decision_verdict` generated boundary candidates**

In `yoga_decision_push_gate.py`, inside `intraday_decision_verdict` after `extra = ...`, add:

```python
    generated = record.get("generated_boundaries") if isinstance(record.get("generated_boundaries"), dict) else {}
    generated_ok = (
        bool(generated.get("allow"))
        and generated.get("boundary_origin") == "relay_generated_ths"
        and bool(generated.get("has_closed_5min_source"))
        and len(generated.get("boundary_sources") if isinstance(generated.get("boundary_sources"), list) else []) >= 2
    )
```

Then replace candidate definitions with:

```python
    if generated_ok:
        trigger_candidates = (("closed_5min_breakout_close", generated.get("trigger_price")),)
        support_candidates = (("closed_5min_pivot_low", generated.get("support_price")),)
        resistance_candidates = (("relay_generated_target", generated.get("target_price")),)
        stop_candidates = (("relay_generated_stop", generated.get("stop_price")),)
        target_candidates = (("relay_generated_target", generated.get("target_price")),)
    else:
        trigger_candidates = (("event_ref", extra.get("ref_price")), ("limit_price", extra.get("limit_price")), ("buy_price", watch_item.get("buy_price")))
        support_candidates = (("support_low", watch_item.get("support_low")), ("entry_zone_low", watch_item.get("entry_zone_low")))
        resistance_candidates = (("entry_zone_high", watch_item.get("entry_zone_high")), ("target", watch_item.get("target")), ("limit_price", extra.get("limit_price")))
        stop_candidates = (("stop_loss", watch_item.get("stop_loss")), ("abort_price", watch_item.get("abort_price")), ("entry_zone_low", watch_item.get("entry_zone_low")))
        target_candidates = (("target", watch_item.get("target")), ("limit_price", extra.get("limit_price")))
```

Do not change `urgent_decision_verdict` in this task.

- [ ] **Step 4: Run tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_decision_push_gate
```

Expected: PASS.

---

### Task 5: Integrate Relay Context Into Intraday Watch Records

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/factor_backtest/intraday_watch.py`
- Test: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_decision_push_gate.py` and `tests/test_relay_market_context.py`

- [ ] **Step 1: Add pure helper imports**

At the import block in `factor_backtest/intraday_watch.py`, add:

```python
from yoga_relay_market_context import (
    fetch_relay_snapshot_batch,
    fetch_relay_kline,
    fetch_kpl_snapshot_batch,
    generated_ths_boundaries,
)
```

- [ ] **Step 2: Add helper functions near `should_skip_gemini_diagnosis`**

Add:

```python

def source_allows_relay_generated_boundaries(watch_item: dict[str, Any]) -> bool:
    source_family = str(watch_item.get("source_family") or "")
    return source_family in {"ths_self_selected", "tata_watch", "market_watch"}


def direction_for_relay_generation(record: dict[str, Any]) -> str:
    diagnosis = record.get("diagnosis") if isinstance(record.get("diagnosis"), dict) else {}
    action = str(diagnosis.get("action") or "").lower()
    direction = action_direction(action)
    if direction != "mixed":
        return direction
    return alert_direction(record.get("alert") or {})


def attach_relay_generated_boundaries(record: dict[str, Any], snapshot_by_code: dict[str, dict[str, Any]], kpl_by_code: dict[str, dict[str, Any]]) -> None:
    watch_item = record.get("watch_item") if isinstance(record.get("watch_item"), dict) else {}
    if not source_allows_relay_generated_boundaries(watch_item):
        return
    ts_code = str(watch_item.get("ts_code") or "")
    snapshot = snapshot_by_code.get(ts_code, {"status": "missing"})
    kpl = kpl_by_code.get(ts_code, {"status": "missing"})
    kline_result = fetch_relay_kline(ts_code, klt=5, lmt=48)
    relay_context = {
        "snapshot": snapshot,
        "kline_5m": kline_result,
        "kpl_snapshot": kpl,
    }
    direction = direction_for_relay_generation(record)
    generated = generated_ths_boundaries(
        direction=direction,
        alert=record.get("alert") or {},
        snapshot=snapshot,
        kline_5m=kline_result.get("rows", []),
        kpl=kpl,
    )
    record["relay_context"] = relay_context
    record["generated_boundaries"] = generated
```

- [ ] **Step 3: Attach relay context after records are finalized**

In `main()`, after the loop that finalizes diagnoses:

```python
    relay_candidate_records = [
        record for record in all_records
        if source_allows_relay_generated_boundaries(record.get("watch_item") or {})
    ]
    if relay_candidate_records:
        relay_codes = [str((record.get("watch_item") or {}).get("ts_code") or "") for record in relay_candidate_records]
        snapshot_result = fetch_relay_snapshot_batch(relay_codes)
        snapshot_by_code = {str(row.get("ts_code") or ""): row for row in snapshot_result.get("rows", [])}
        kpl_result = fetch_kpl_snapshot_batch(relay_codes)
        kpl_by_code = {str(row.get("ts_code") or ""): row for row in kpl_result.get("rows", [])}
        for record in relay_candidate_records:
            attach_relay_generated_boundaries(record, snapshot_by_code, kpl_by_code)
```

Place this before writing `jsonl_path`.

- [ ] **Step 4: Implement `fetch_kpl_snapshot_batch` minimal helper**

Add to `yoga_relay_market_context.py`:

```python

def fetch_kpl_snapshot_batch(
    ts_codes: list[str],
    *,
    post=requests.post,
    base_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResult:
    if not ts_codes:
        return RelayFetchResult.missing("kpl_snapshot", "empty_codes")
    started = time.monotonic()
    try:
        response = post(
            f"{base_url or relay_base_url()}/api/kpl/snapshot",
            json={"codes": [relay_code(code) for code in ts_codes]},
            headers=relay_headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return RelayFetchResult.missing("kpl_snapshot", "fetch_failed")
    rows = []
    for row in _rows_from_payload(payload):
        code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not code:
            continue
        rows.append({
            "ts_code": code,
            "status": "ok",
            "price": numeric(row.get("price")),
            "net_money": numeric(row.get("net_money")),
            "active_buy": numeric(row.get("active_buy")),
            "active_sell": numeric(row.get("active_sell")),
            "active_buy_ratio": numeric(row.get("active_buy_ratio")),
            "big_order_buy": numeric(row.get("big_order_buy")),
            "big_order_sell": numeric(row.get("big_order_sell")),
            "trend_points": row.get("trend_points"),
            "source": str(row.get("_source") or row.get("source") or "relay_kpl_snapshot"),
            "ts": str(row.get("ts") or now_iso()),
        })
    return {
        "kind": "kpl_snapshot",
        "status": "ok" if rows else "missing",
        "reason": "ok" if rows else "empty_rows",
        "source": "relay",
        "ts": now_iso(),
        "latency_ms": int((time.monotonic() - started) * 1000),
        "rows": rows,
        "payload": payload if isinstance(payload, dict) else {},
    }
```

- [ ] **Step 5: Run syntax/tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m py_compile yoga_relay_market_context.py factor_backtest/intraday_watch.py && python3 -m unittest tests.test_relay_market_context tests.test_decision_push_gate
```

Expected: compile succeeds and tests pass.

---

### Task 6: Integrate Relay Guardrails Into Urgent Sentinel THS/TATA Pushes

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_intraday_urgent_sentinel.py`

- [ ] **Step 1: Add imports**

Add near other imports:

```python
from yoga_relay_market_context import fetch_relay_kline, generated_ths_boundaries
```

- [ ] **Step 2: Add source helper near `confidence_for_event`**

```python

def source_allows_relay_generated_boundaries(event: dict[str, Any]) -> bool:
    return str(event.get("source_family") or "") in {"ths_self_selected", "tata_watch", "market_watch"}
```

- [ ] **Step 3: Gate THS/TATA urgent pushes before `urgent_decision_verdict`**

Inside `push_events()`, after confidence calculation and before `urgent_decision_verdict(event, confidence)`, add:

```python
        if source_allows_relay_generated_boundaries(event):
            kline_result = fetch_relay_kline(str(event.get("ts_code") or ""), klt=5, lmt=48)
            snapshot = {
                "status": "ok",
                "price": event.get("close_at_fire"),
                "limit_up": event.get("ref_price") if event.get("event_type") in {"script_limit_up", "script_limit_up_near"} else None,
                "ts": event.get("fire_time"),
            }
            kpl = {
                "status": "ok" if event.get("redball_score") is not None else "missing",
                "active_buy_ratio": None,
                "net_money": event.get("redball_score"),
                "ts": event.get("fire_time"),
            }
            generated = generated_ths_boundaries(
                direction="risk" if event.get("severity") == "risk" else "bullish" if event.get("severity") in {"strength", "breakout"} else "mixed",
                alert={"close": event.get("close_at_fire"), "sub_event": event.get("event_type")},
                snapshot=snapshot,
                kline_5m=kline_result.get("rows", []),
                kpl=kpl,
            )
            event["relay_context"] = {"kline_5m": kline_result}
            event["generated_boundaries"] = generated
            if not bool(generated.get("allow")):
                event["decision_push_gate"] = {"allow": False, "reason": generated.get("reason", "relay_guardrail_blocked")}
                continue
            event["entry_zone"] = [generated.get("support_price"), generated.get("trigger_price")]
            event["stop_loss"] = generated.get("stop_price")
            event["target"] = generated.get("target_price")
```

This is intentionally conservative: urgent sentinel only uses generated boundaries when relay 5min and existing event/KPL-like evidence pass guardrails. It does not change manual/Gemini events.

- [ ] **Step 4: Run compile**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m py_compile yoga_intraday_urgent_sentinel.py yoga_relay_market_context.py
```

Expected: compile succeeds.

---

### Task 7: Add Push Wording Guard Test

**Files:**
- Modify: `/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/tests/test_relay_market_context.py`

- [ ] **Step 1: Add forbidden wording test for generated boundary summary values**

Append:

```python
    def test_generated_boundary_payload_has_no_forbidden_trading_words(self) -> None:
        from yoga_relay_market_context import generated_ths_boundaries

        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "fast_rise", "close": 10.8},
            snapshot={"status": "ok", "price": 10.82, "ts": "2099-01-01 10:00:00"},
            kline_5m=[
                {"time": "2099-01-01 09:45:00", "open": 10.0, "high": 10.3, "low": 9.9, "close": 10.2, "volume": 1000},
                {"time": "2099-01-01 09:50:00", "open": 10.2, "high": 10.5, "low": 10.1, "close": 10.4, "volume": 1100},
                {"time": "2099-01-01 09:55:00", "open": 10.4, "high": 10.85, "low": 10.35, "close": 10.75, "volume": 2200},
            ],
            kpl={"status": "ok", "active_buy_ratio": 0.58, "net_money": 1000000, "ts": "2099-01-01 10:00:00"},
        )

        text = str(result)
        for word in ("BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "买入", "加仓", "进场"):
            self.assertNotIn(word, text)
```

- [ ] **Step 2: Run tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context
```

Expected: PASS.

---

### Task 8: Final Verification

**Files:**
- Verify only.

- [ ] **Step 1: Run syntax check**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m py_compile yoga_relay_market_context.py yoga_decision_push_gate.py factor_backtest/intraday_watch.py yoga_intraday_urgent_sentinel.py tests/test_relay_market_context.py tests/test_decision_push_gate.py
```

Expected: exit 0.

- [ ] **Step 2: Run targeted tests**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 -m unittest tests.test_relay_market_context tests.test_decision_push_gate
```

Expected: all tests pass.

- [ ] **Step 3: Run a no-push smoke replay if local data is present**

Run:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && python3 factor_backtest/intraday_watch.py --date 20260604 --cutoff-time 10:00 --no-push --no-llm
```

Expected: command exits 0 or reports missing local data without sending FangTang. If it fails due external credentials/data absence, capture the exact error and do not claim replay success.

---

## Self-Review

Spec coverage:

- Relay helper: Tasks 1-2.
- Freshness/missing context: Tasks 1 and 3.
- THS/TATA generated boundaries: Tasks 3-5.
- Decision gate integration: Task 4.
- Intraday watch integration: Task 5.
- Urgent sentinel integration: Task 6.
- Read-only/no forbidden wording: Task 7.
- Verification: Task 8.

No placeholders remain. Function names are consistent across tasks: `generated_ths_boundaries`, `fetch_relay_snapshot_batch`, `fetch_relay_kline`, `fetch_kpl_snapshot_batch`.
