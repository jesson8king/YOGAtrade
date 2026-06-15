import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "factor_backtest"))
sys.path.insert(0, str(REPO_DIR))

from factor_backtest.intraday_watch import (  # noqa: E402
    attach_relay_generated_boundaries,
    direction_for_relay_generation,
    source_allows_relay_generated_boundaries,
)
from yoga_relay_market_context import (  # noqa: E402
    RelayFetchResult,
    closed_5m_rows,
    fetch_relay_fundflow_batch,
    fetch_kpl_snapshot_batch,
    fetch_relay_kline,
    fetch_relay_snapshot_batch,
    generated_ths_boundaries,
    kpl_has_no_contradiction,
    missing_context,
    relay_context_is_fresh,
)


class RelayMarketContextTest(unittest.TestCase):
    def boundary_inputs(self, *, now=None, direction="bullish", snapshot=None, kpl=None, kline_5m=None):
        reference = now or datetime(2099, 1, 1, 10, 1, 0)
        if direction == "risk":
            default_alert = {"sub_event": "breakdown", "close": 10.0}
            default_snapshot = {
                "status": "ok",
                "price": 9.95,
                "limit_down": 9.1,
                "ts": reference.isoformat(),
            }
            default_kpl = {
                "status": "ok",
                "active_buy_ratio": 0.45,
                "net_money": -1000000,
                "active_sell": 1,
                "ts": reference.isoformat(),
            }
            default_kline = [
                {"time": "2099-01-01 09:50:00", "open": 10.5, "high": 10.7, "low": 10.0, "close": 10.2, "volume": 1000},
                {"time": "2099-01-01 09:55:00", "open": 10.2, "high": 10.3, "low": 9.6, "close": 9.7, "volume": 1200},
            ]
        else:
            default_alert = {"sub_event": "breakout", "close": 10.8}
            default_snapshot = {
                "status": "ok",
                "price": 10.85,
                "limit_up": 11.2,
                "ts": reference.isoformat(),
            }
            default_kpl = {
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": reference.isoformat(),
            }
            default_kline = [
                {"time": "2099-01-01 09:50:00", "open": 10.1, "high": 10.5, "low": 10.0, "close": 10.4, "volume": 1200},
                {"time": "2099-01-01 09:55:00", "open": 10.4, "high": 10.9, "low": 10.3, "close": 10.8, "volume": 1500},
            ]
        return {
            "direction": direction,
            "alert": default_alert,
            "snapshot": default_snapshot if snapshot is None else snapshot,
            "kline_5m": default_kline if kline_5m is None else kline_5m,
            "kpl": default_kpl if kpl is None else kpl,
            "now": reference,
        }

    def test_missing_context_is_not_fresh(self) -> None:
        context = missing_context("snapshot", "relay_unavailable")

        self.assertEqual("missing", context["status"])
        self.assertEqual("relay_unavailable", context["reason"])
        self.assertFalse(relay_context_is_fresh(context, max_age_seconds=90))

    def test_ok_context_with_fresh_timestamp_is_fresh(self) -> None:
        context = {
            "status": "ok",
            "ts": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
        }

        self.assertTrue(relay_context_is_fresh(context, max_age_seconds=90))

    def test_ok_context_with_stale_timestamp_is_not_fresh(self) -> None:
        context = {
            "status": "ok",
            "ts": (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat(),
        }

        self.assertFalse(relay_context_is_fresh(context, max_age_seconds=90))

    def test_ok_context_with_future_timestamp_is_not_fresh(self) -> None:
        context = {
            "status": "ok",
            "ts": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
        }

        self.assertFalse(relay_context_is_fresh(context, max_age_seconds=90))

    def test_ok_context_with_invalid_timestamp_is_not_fresh(self) -> None:
        context = {"status": "ok", "ts": "not-a-timestamp"}

        self.assertFalse(relay_context_is_fresh(context, max_age_seconds=90))

    def test_fetch_result_defaults_to_missing(self) -> None:
        result = RelayFetchResult.missing("kline_5m", "timeout")

        self.assertEqual("kline_5m", result["kind"])
        self.assertEqual("missing", result["status"])
        self.assertEqual("timeout", result["reason"])
        self.assertEqual([], result["rows"])

    def test_snapshot_batch_normalizes_rows(self) -> None:
        calls = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {
                            "code": "002579",
                            "price": 20.5,
                            "limit_up": 21.4,
                            "ts": "2099-01-01 10:00:00",
                        }
                    ]
                }

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()

        result = fetch_relay_snapshot_batch(
            ["002579.SZ"], post=fake_post, base_url="http://relay"
        )

        self.assertEqual("ok", result["status"])
        self.assertEqual(1, len(result["rows"]))
        self.assertEqual("002579.SZ", result["rows"][0]["ts_code"])
        self.assertEqual("ok", result["rows"][0]["status"])
        self.assertEqual(20.5, result["rows"][0]["price"])
        self.assertEqual(21.4, result["rows"][0]["limit_up"])
        self.assertIn("/api/snapshot/batch", calls[0][0])

    def test_kline_normalizes_rows(self) -> None:
        calls = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": {
                        "002579": [
                            {
                                "time": "2099-01-01 10:00:00",
                                "open": 10,
                                "high": 11,
                                "low": 9,
                                "close": 10.8,
                                "volume": 1000,
                                "amount": 0,
                            }
                        ]
                    }
                }

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()

        result = fetch_relay_kline("002579.SZ", post=fake_post, base_url="http://relay")

        self.assertEqual("ok", result["status"])
        self.assertEqual("2099-01-01 10:00:00", result["rows"][0]["time"])
        self.assertEqual(10.8, result["rows"][0]["close"])
        self.assertIn("/api/kline/minute", calls[0][0])
        self.assertEqual(
            {"codes": ["002579"], "klt": 5, "lmt": 48, "fqt": 0},
            calls[0][1]["json"],
        )

    def test_kpl_snapshot_batch_normalizes_rows(self) -> None:
        calls = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {
                            "code": "002579",
                            "price": "10.8",
                            "net_money": "1200000",
                            "active_buy": "300",
                            "active_sell": "100",
                            "active_buy_ratio": "0.62",
                            "big_order_buy": "20",
                            "big_order_sell": "5",
                            "trend_points": [{"time": "10:00", "net": 100}],
                            "source": "kpl_relay",
                            "ts": "2099-01-01 10:00:00",
                        }
                    ]
                }

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()

        result = fetch_kpl_snapshot_batch(["002579.SZ"], post=fake_post, base_url="http://relay")

        self.assertEqual("ok", result["status"])
        self.assertIn("/api/kpl/snapshot", calls[0][0])
        self.assertEqual({"codes": ["002579"]}, calls[0][1]["json"])
        row = result["rows"][0]
        self.assertEqual("002579.SZ", row["ts_code"])
        self.assertEqual("ok", row["status"])
        self.assertEqual(10.8, row["price"])
        self.assertEqual(1200000.0, row["net_money"])
        self.assertEqual(0.62, row["active_buy_ratio"])
        self.assertEqual("kpl_relay", row["source"])
        self.assertEqual("2099-01-01 10:00:00", row["ts"])

    def test_kpl_snapshot_batch_retries_once_before_success(self) -> None:
        calls = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {
                            "code": "002579",
                            "price": "10.8",
                            "net_money": "1200000",
                            "active_buy_ratio": "0.62",
                            "source": "kpl_relay",
                            "ts": "2099-01-01 10:00:00",
                        }
                    ]
                }

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            if len(calls) == 1:
                raise RuntimeError("temporary relay timeout")
            return FakeResponse()

        result = fetch_kpl_snapshot_batch(["002579.SZ"], post=fake_post, base_url="http://relay")

        self.assertEqual("ok", result["status"])
        self.assertEqual(2, len(calls))
        self.assertEqual("002579.SZ", result["rows"][0]["ts_code"])

    def test_kpl_snapshot_batch_failure_keeps_error_context(self) -> None:
        calls = []

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            raise RuntimeError("relay 500")

        result = fetch_kpl_snapshot_batch(["002579.SZ"], post=fake_post, base_url="http://relay")

        self.assertEqual("missing", result["status"])
        self.assertEqual("fetch_failed", result["reason"])
        self.assertEqual(2, len(calls))
        self.assertEqual(
            {
                "error_type": "RuntimeError",
                "error_message": "relay 500",
                "attempts": 2,
            },
            result["payload"],
        )

    def test_fundflow_batch_normalizes_rows(self) -> None:
        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "time": "2099-01-01 10:00:00",
                    "data": [
                        {
                            "code": "002579",
                            "main_net": "12345.6",
                            "main_pct": "0.88",
                            "net_vol_pct": "12.5",
                            "estimated": False,
                        }
                    ],
                }

        result = fetch_relay_fundflow_batch(
            ["002579.SZ"],
            post=lambda url, **kwargs: FakeResponse(),
            base_url="http://relay",
        )

        self.assertEqual("ok", result["status"])
        row = result["rows"][0]
        self.assertEqual("002579.SZ", row["ts_code"])
        self.assertEqual(12345.6, row["main_net"])
        self.assertEqual(0.88, row["main_pct"])
        self.assertEqual(12.5, row["net_vol_pct"])
        self.assertEqual("2099-01-01 10:00:00", row["ts"])

    def test_relay_generation_source_gate_allows_only_generated_watch_families(self) -> None:
        self.assertTrue(source_allows_relay_generated_boundaries({"source_family": "ths_self_selected"}))
        self.assertTrue(source_allows_relay_generated_boundaries({"source_family": "tata_watch"}))
        self.assertTrue(source_allows_relay_generated_boundaries({"source_family": "market_watch"}))
        self.assertFalse(source_allows_relay_generated_boundaries({"source_family": "manual_position_snapshot"}))
        self.assertFalse(source_allows_relay_generated_boundaries({"source_family": "s7_catalyst_shadow"}))

    def test_direction_for_relay_generation_prefers_action_then_alert(self) -> None:
        self.assertEqual(
            "bullish",
            direction_for_relay_generation({
                "diagnosis": {"action": "enter"},
                "alert": {"sub_event": "fast_drop", "pct_chg_intra": -2.5},
            }),
        )
        self.assertEqual(
            "risk",
            direction_for_relay_generation({
                "diagnosis": {"action": "wait"},
                "alert": {"sub_event": "fast_drop", "pct_chg_intra": -2.5},
            }),
        )

    def test_attach_relay_generated_boundaries_allowed_source_only(self) -> None:
        record = {
            "watch_item": {"ts_code": "002579.SZ", "source_family": "ths_self_selected"},
            "alert": {"sub_event": "fast_rise", "close": 10.8},
            "diagnosis": {"action": "enter"},
        }
        snapshot = {"status": "ok", "ts_code": "002579.SZ", "price": 10.85}
        kpl = {"status": "ok", "ts_code": "002579.SZ", "active_buy_ratio": 0.6}
        kline_result = {"status": "ok", "rows": [{"time": "2099-01-01 10:00:00", "close": 10.8}]}
        generated = {"allow": False, "reason": "closed_5min_missing"}

        with patch("factor_backtest.intraday_watch.fetch_relay_kline", return_value=kline_result) as fetch_kline, \
             patch("factor_backtest.intraday_watch.generated_ths_boundaries", return_value=generated) as generate:
            attach_relay_generated_boundaries(record, {"002579.SZ": snapshot}, {"002579.SZ": kpl})

        fetch_kline.assert_called_once_with("002579.SZ", klt=5, lmt=48)
        generate.assert_called_once_with("bullish", record["alert"], snapshot, kline_result["rows"], kpl)
        self.assertEqual(kline_result, record["relay_context"]["kline_5m"])
        self.assertEqual(snapshot, record["relay_context"]["snapshot"])
        self.assertEqual(kpl, record["relay_context"]["kpl"])
        self.assertEqual(generated, record["generated_boundaries"])

    def test_attach_relay_generated_boundaries_skips_manual_without_mutating_fields(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "manual_position_snapshot",
                "stop_loss": 9.8,
                "target": 11.2,
            },
            "alert": {"sub_event": "fast_rise", "close": 10.8},
            "diagnosis": {"action": "enter"},
        }
        original_watch_item = dict(record["watch_item"])

        with patch("factor_backtest.intraday_watch.fetch_relay_kline") as fetch_kline:
            attach_relay_generated_boundaries(record, {"002579.SZ": {"status": "ok"}}, {"002579.SZ": {"status": "ok"}})

        fetch_kline.assert_not_called()
        self.assertNotIn("relay_context", record)
        self.assertNotIn("generated_boundaries", record)
        self.assertEqual(original_watch_item, record["watch_item"])

    def test_single_limit_ref_only_cannot_generate_boundary_verdict(self) -> None:
        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "hit_limit_up", "close": 11.0, "limit_price": 11.0},
            snapshot={
                "status": "ok",
                "price": 11.0,
                "limit_up": 11.0,
                "ts": "2099-01-01 10:00:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.6,
                    "high": 11.0,
                    "low": 10.5,
                    "close": 10.9,
                    "volume": 1000,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.9,
                    "high": 11.0,
                    "low": 10.8,
                    "close": 11.0,
                    "volume": 1000,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:00:00",
            },
            now=datetime(2099, 1, 1, 10, 1, 0),
        )

        self.assertFalse(result["allow"])
        self.assertEqual("insufficient_independent_boundaries", result["reason"])

    def test_closed_5m_structure_and_kpl_can_generate_boundaries(self) -> None:
        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "breakout", "close": 10.8},
            snapshot={
                "status": "ok",
                "price": 10.85,
                "limit_up": 11.2,
                "ts": "2099-01-01 10:00:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:45:00",
                    "open": 10.0,
                    "high": 10.2,
                    "low": 9.9,
                    "close": 10.1,
                    "volume": 1000,
                },
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.1,
                    "high": 10.5,
                    "low": 10.0,
                    "close": 10.4,
                    "volume": 1200,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.4,
                    "high": 10.9,
                    "low": 10.3,
                    "close": 10.8,
                    "volume": 1500,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:00:00",
            },
            now=datetime(2099, 1, 1, 10, 1, 0),
        )

        self.assertTrue(result["allow"])
        self.assertEqual("relay_generated_ths", result["boundary_origin"])
        self.assertTrue(result["has_closed_5min_source"])
        self.assertGreaterEqual(result["boundary_count"], 2)

    def test_peak_surge_pullback_still_high_can_generate_boundaries(self) -> None:
        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "market_watch_strong_surge", "close": 10.47},
            snapshot={
                "status": "ok",
                "price": 10.47,
                "pre_close": 10.0,
                "high": 10.84,
                "limit_up": 11.0,
                "ts": "2099-01-01 10:00:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.3,
                    "high": 10.8,
                    "low": 10.2,
                    "close": 10.7,
                    "volume": 1200,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.55,
                    "high": 10.6,
                    "low": 10.45,
                    "close": 10.48,
                    "volume": 1500,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:00:00",
            },
            now=datetime(2099, 1, 1, 10, 1, 0),
        )

        self.assertTrue(result["allow"])
        self.assertIn("snapshot_validated_trigger", result["boundary_sources"])
        self.assertIn("closed_5min_pivot_low", result["boundary_sources"])
        self.assertIn("kpl_money_confirmed", result["boundary_sources"])

    def test_peak_surge_obvious_pullback_blocks_boundaries(self) -> None:
        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "market_watch_strong_surge", "close": 10.4},
            snapshot={
                "status": "ok",
                "price": 10.4,
                "pre_close": 10.0,
                "high": 10.9,
                "limit_up": 11.0,
                "ts": "2099-01-01 10:00:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.3,
                    "high": 10.8,
                    "low": 10.2,
                    "close": 10.7,
                    "volume": 1200,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.55,
                    "high": 10.6,
                    "low": 10.38,
                    "close": 10.4,
                    "volume": 1500,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:00:00",
            },
            now=datetime(2099, 1, 1, 10, 1, 0),
        )

        self.assertFalse(result["allow"])
        self.assertEqual("insufficient_independent_boundaries", result["reason"])

    def test_generated_boundary_payload_has_no_forbidden_trading_words(self) -> None:
        now = datetime(2099, 1, 1, 10, 10, 0)

        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "breakout", "close": 10.8},
            snapshot={
                "status": "ok",
                "price": 10.85,
                "limit_up": 11.2,
                "ts": "2099-01-01 10:09:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.0,
                    "high": 10.3,
                    "low": 9.9,
                    "close": 10.2,
                    "volume": 1000,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.2,
                    "high": 10.5,
                    "low": 10.1,
                    "close": 10.4,
                    "volume": 1200,
                },
                {
                    "time": "2099-01-01 10:00:00",
                    "open": 10.4,
                    "high": 10.9,
                    "low": 10.3,
                    "close": 10.8,
                    "volume": 1500,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:09:00",
            },
            now=now,
        )

        self.assertTrue(result["allow"])
        payload = str(result)
        for forbidden_word in ["BUY", "SELL", "AUTO_PASS", "AUTO_REJECT", "买入", "加仓", "进场"]:
            self.assertNotIn(forbidden_word, payload)

    def test_snapshot_conflict_blocks_generated_boundaries(self) -> None:
        result = generated_ths_boundaries(
            direction="bullish",
            alert={"sub_event": "breakout", "close": 10.8},
            snapshot={
                "status": "ok",
                "price": 10.1,
                "limit_up": 11.2,
                "ts": "2099-01-01 10:00:00",
            },
            kline_5m=[
                {
                    "time": "2099-01-01 09:45:00",
                    "open": 10.0,
                    "high": 10.2,
                    "low": 9.9,
                    "close": 10.1,
                    "volume": 1000,
                },
                {
                    "time": "2099-01-01 09:50:00",
                    "open": 10.1,
                    "high": 10.5,
                    "low": 10.0,
                    "close": 10.4,
                    "volume": 1200,
                },
                {
                    "time": "2099-01-01 09:55:00",
                    "open": 10.4,
                    "high": 10.9,
                    "low": 10.3,
                    "close": 10.8,
                    "volume": 1500,
                },
            ],
            kpl={
                "status": "ok",
                "active_buy_ratio": 0.6,
                "net_money": 1000000,
                "ts": "2099-01-01 10:00:00",
            },
            now=datetime(2099, 1, 1, 10, 1, 0),
        )

        self.assertFalse(result["allow"])
        self.assertEqual("snapshot_conflicts_with_trigger", result["reason"])

    def test_bullish_kpl_rejects_any_contradictory_available_metric(self) -> None:
        self.assertFalse(
            kpl_has_no_contradiction(
                "bullish",
                {"status": "ok", "active_buy_ratio": 0.6, "net_money": -1},
            )
        )
        self.assertFalse(
            kpl_has_no_contradiction(
                "bullish",
                {"status": "ok", "active_buy_ratio": 0.49, "net_money": 1000000},
            )
        )
        self.assertFalse(
            kpl_has_no_contradiction(
                "bullish",
                {"status": "ok", "active_buy_ratio": 1.2, "net_money": 1000000},
            )
        )

    def test_risk_kpl_rejects_bullish_contradictions_unless_sell_confirms(self) -> None:
        self.assertFalse(
            kpl_has_no_contradiction(
                "risk",
                {"status": "ok", "active_buy_ratio": 0.56, "net_money": -1},
            )
        )
        self.assertFalse(
            kpl_has_no_contradiction(
                "risk",
                {"status": "ok", "active_buy_ratio": 0.45, "net_money": 1},
            )
        )
        self.assertTrue(
            kpl_has_no_contradiction(
                "risk",
                {"status": "ok", "active_buy_ratio": 0.45, "net_money": 1, "active_sell": 100},
            )
        )

    def test_generated_boundaries_require_fresh_snapshot_and_kpl_ts(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        stale_snapshot = dict(self.boundary_inputs(now=now)["snapshot"])
        stale_snapshot["ts"] = (now - timedelta(seconds=91)).isoformat()
        result = generated_ths_boundaries(**self.boundary_inputs(now=now, snapshot=stale_snapshot))
        self.assertFalse(result["allow"])
        self.assertEqual("snapshot_stale", result["reason"])

        future_kpl = dict(self.boundary_inputs(now=now)["kpl"])
        future_kpl["ts"] = (now + timedelta(seconds=1)).isoformat()
        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kpl=future_kpl))
        self.assertFalse(result["allow"])
        self.assertEqual("kpl_stale", result["reason"])

        missing_kpl = dict(self.boundary_inputs(now=now)["kpl"])
        missing_kpl.pop("ts")
        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kpl=missing_kpl))
        self.assertFalse(result["allow"])
        self.assertEqual("kpl_stale", result["reason"])

    def test_closed_5m_rows_sorts_by_time_and_generated_boundaries_accept_reverse_rows(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        rows = list(reversed(self.boundary_inputs(now=now)["kline_5m"]))

        closed = closed_5m_rows(rows, now=now)
        self.assertEqual(["2099-01-01 09:50:00", "2099-01-01 09:55:00"], [row["time"] for row in closed])

        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kline_5m=rows))
        self.assertTrue(result["allow"])

    def test_time_only_kline_uses_explicit_now_date(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        rows = [
            {"time": "09:50:00", "open": 10.1, "high": 10.5, "low": 10.0, "close": 10.4, "volume": 1200},
            {"time": "09:55:00", "open": 10.4, "high": 10.9, "low": 10.3, "close": 10.8, "volume": 1500},
        ]

        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kline_5m=rows))

        self.assertTrue(result["allow"])

    def test_generated_boundaries_reject_stale_latest_closed_kline(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        stale_rows = [
            {"time": "2099-01-01 09:35:00", "open": 10.1, "high": 10.5, "low": 10.0, "close": 10.4, "volume": 1200},
            {"time": "2099-01-01 09:40:00", "open": 10.4, "high": 10.9, "low": 10.3, "close": 10.8, "volume": 1500},
        ]

        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kline_5m=stale_rows))

        self.assertFalse(result["allow"])
        self.assertEqual("closed_5min_stale", result["reason"])

    def test_generated_boundaries_reject_invalid_ohlc_and_negative_price(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        negative_snapshot = dict(self.boundary_inputs(now=now)["snapshot"])
        negative_snapshot["price"] = -10.85
        result = generated_ths_boundaries(**self.boundary_inputs(now=now, snapshot=negative_snapshot))
        self.assertFalse(result["allow"])
        self.assertEqual("snapshot_price_missing", result["reason"])

        invalid_rows = [
            {"time": "2099-01-01 09:50:00", "open": 10.1, "high": 10.5, "low": 10.0, "close": 10.4, "volume": 1200},
            {"time": "2099-01-01 09:55:00", "open": 10.4, "high": 10.6, "low": 10.3, "close": 10.8, "volume": 1500},
        ]
        result = generated_ths_boundaries(**self.boundary_inputs(now=now, kline_5m=invalid_rows))
        self.assertFalse(result["allow"])
        self.assertEqual("closed_5min_missing", result["reason"])

    def test_risk_generated_boundaries_can_be_generated(self) -> None:
        result = generated_ths_boundaries(**self.boundary_inputs(direction="risk"))

        self.assertTrue(result["allow"])
        self.assertEqual("relay_generated_ths", result["boundary_origin"])
        self.assertIn("closed_5min_breakdown_close", result["boundary_sources"])

    def test_risk_generated_boundaries_ignore_negative_limit_down(self) -> None:
        now = datetime(2099, 1, 1, 10, 1, 0)
        snapshot = dict(self.boundary_inputs(now=now, direction="risk")["snapshot"])
        snapshot["limit_down"] = -9.1

        result = generated_ths_boundaries(
            **self.boundary_inputs(now=now, direction="risk", snapshot=snapshot)
        )

        self.assertTrue(result["allow"])
        self.assertEqual(9.6, result["target_price"])
        self.assertGreater(result["target_price"], 0)


if __name__ == "__main__":
    unittest.main()
