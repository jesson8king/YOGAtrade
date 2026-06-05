import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "factor_backtest"))
sys.path.insert(0, str(REPO_DIR))

from factor_backtest.intraday_watch import push_alert_if_high_signal, should_push_signal  # noqa: E402
from yoga_decision_push_gate import intraday_decision_verdict, urgent_decision_verdict  # noqa: E402
from yoga_relay_market_context import fetch_relay_snapshot_batch, generated_ths_boundaries  # noqa: E402
import yoga_intraday_urgent_sentinel as urgent_sentinel  # noqa: E402


class DecisionPushGateTest(unittest.TestCase):
    def test_intraday_allows_high_confidence_with_price_boundaries(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
                "stop_loss": 17.3,
                "target": 18.8,
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 18.25,
                "extra": {"ref_price": 18.2},
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.73,
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertTrue(verdict["allow"])
        self.assertEqual("bullish", verdict["direction"])
        self.assertGreaterEqual(verdict["boundary_count"], 2)

    def test_intraday_blocks_low_confidence(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 18.25,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.69,
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("confidence_below_decision_grade", verdict["reason"])

    def test_intraday_blocks_window_only_boundaries(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.5,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.9,
            },
            "window_summary": {
                "low": 10.1,
                "high": 10.8,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual(0, verdict["boundary_count"])

    def test_intraday_generated_boundaries_can_pass(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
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
        self.assertEqual(
            ["closed_5min_breakout_close", "kpl_money_confirmed"],
            verdict["boundary_sources"],
        )

    def test_intraday_generated_boundaries_block_without_closed_5m_source(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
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

    def test_intraday_generated_boundaries_block_missing_prices_despite_good_metadata(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 0,
                "support_price": None,
                "stop_price": "",
                "target_price": -1,
                "boundary_sources": ["closed_5min_breakout_close", "kpl_money_confirmed"],
                "has_closed_5min_source": True,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual([], verdict["boundary_sources"])

    def test_intraday_invalid_generated_boundaries_for_ths_do_not_fallback_to_legacy(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
                "entry_zone_low": 10.2,
                "entry_zone_high": 10.7,
                "target": 11.2,
                "stop_loss": 10.0,
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
                "extra": {"ref_price": 10.75, "limit_price": 11.0},
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 10.75,
                "support_price": 10.35,
                "stop_price": 10.1,
                "target_price": 11.0,
                "boundary_sources": ["closed_5min_breakout_close"],
                "has_closed_5min_source": True,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual([], verdict["boundary_sources"])

    def test_intraday_manual_source_ignores_generated_boundaries_without_legacy_boundaries(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "manual_position_snapshot",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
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

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual([], verdict["boundary_sources"])

    def test_intraday_spoofed_generated_sources_do_not_count_closed_5m_flag(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 10.75,
                "support_price": 10.35,
                "stop_price": 10.1,
                "target_price": 11.0,
                "boundary_sources": ["fake1", "fake2"],
                "has_closed_5min_source": True,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual([], verdict["boundary_sources"])

    def test_intraday_generated_boundaries_use_actual_unique_trusted_sources_not_count(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "source_family": "ths_self_selected",
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 10.8,
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
            },
            "generated_boundaries": {
                "allow": True,
                "boundary_origin": "relay_generated_ths",
                "trigger_price": 10.75,
                "support_price": 10.35,
                "stop_price": 10.1,
                "target_price": 11.0,
                "boundary_count": 9,
                "boundary_sources": [
                    "closed_5min_breakout_close",
                    "closed_5min_breakout_close",
                    "relay_generated_target",
                    "fake_source",
                ],
                "has_closed_5min_source": False,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertTrue(verdict["allow"])
        self.assertEqual(2, verdict["boundary_count"])
        self.assertEqual(
            ["closed_5min_breakout_close", "relay_generated_target"],
            verdict["boundary_sources"],
        )

    def test_intraday_watch_action_is_not_clear_direction(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
                "target": 18.8,
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 18.25,
                "extra": {"ref_price": 18.2},
            },
            "diagnosis": {
                "action": "watch",
                "confidence": 0.9,
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        verdict = intraday_decision_verdict(record, 0.65)

        self.assertFalse(verdict["allow"])
        self.assertEqual("direction_not_clear", verdict["reason"])
        self.assertEqual("mixed", verdict["direction"])

    def test_intraday_respects_runtime_confidence_threshold(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
                "target": 18.8,
            },
            "alert": {
                "sub_event": "fast_rise",
                "close": 18.25,
                "extra": {"ref_price": 18.2},
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.73,
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        verdict = intraday_decision_verdict(record, 0.75)

        self.assertFalse(verdict["allow"])
        self.assertEqual("confidence_below_decision_grade", verdict["reason"])

    def test_should_push_signal_blocks_high_confidence_watch_with_boundaries(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
                "stop_loss": 17.3,
                "target": 18.8,
            },
            "alert": {
                "time": "2026-06-04 10:00:00",
                "category": "price",
                "sub_event": "fast_rise",
                "close": 18.25,
                "extra": {"ref_price": 18.2},
            },
            "diagnosis": {
                "action": "watch",
                "confidence": 0.9,
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        self.assertFalse(should_push_signal(record, 0.65, {}))
        self.assertIn("decision_push_gate", record)
        self.assertFalse(record["decision_push_gate"]["allow"])
        self.assertEqual("direction_not_clear", record["decision_push_gate"]["reason"])

    def test_push_alert_allows_skipped_pro_review_meta_without_pro_review(self) -> None:
        record = {
            "watch_item": {
                "ts_code": "002579.SZ",
                "name": "圣阳股份",
                "source_family": "manual_position_snapshot",
                "entry_zone_low": 17.4,
                "entry_zone_high": 18.2,
                "stop_loss": 17.3,
                "target": 18.8,
                "note": "manual_position_snapshot; read_only; no_auto_trade",
            },
            "alert": {
                "time": "2026-06-04 10:00:00",
                "category": "price",
                "sub_event": "fast_rise",
                "close": 18.25,
                "pct_from_pre_close": 2.15,
                "extra": {"ref_price": 18.2},
            },
            "diagnosis": {
                "action": "enter",
                "confidence": 0.74,
                "reason": "放量突破入场区上沿",
                "risk": "回落跌破止损需退出",
            },
            "diagnosis_meta": {
                "pro_review_status": "skipped_not_push_candidate",
                "pro_review_gate": "gate_not_met",
            },
            "window_summary": {
                "low": 17.45,
                "high": 18.32,
            },
        }

        self.assertTrue(push_alert_if_high_signal(record, 0.65, {}, dry_run=True))
        self.assertIn("decision_push_gate", record)
        self.assertTrue(record["decision_push_gate"]["allow"])

    def test_urgent_blocks_incomplete_price_boundaries(self) -> None:
        event = {
            "event_type": "fast_rise",
            "severity": "strength",
            "close_at_fire": 18.25,
        }

        verdict = urgent_decision_verdict(event, 0.75)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])

    def test_urgent_ref_price_counts_once(self) -> None:
        event = {
            "event_type": "script_limit_up",
            "severity": "strength",
            "close_at_fire": 11.0,
            "ref_price": 11.0,
        }

        verdict = urgent_decision_verdict(event, 0.78)

        self.assertFalse(verdict["allow"])
        self.assertEqual("price_boundaries_incomplete", verdict["reason"])
        self.assertEqual(1, verdict["boundary_count"])

    def test_urgent_allows_risk_event_with_clear_boundaries(self) -> None:
        event = {
            "event_type": "break_stop_loss",
            "severity": "risk",
            "close_at_fire": 17.25,
            "ref_price": 17.3,
            "stop_loss": 17.3,
            "support_low": 17.5,
        }

        verdict = urgent_decision_verdict(event, 0.8)

        self.assertTrue(verdict["allow"])
        self.assertEqual("risk", verdict["direction"])

    def test_fetcher_normalized_snapshot_row_can_generate_urgent_boundaries(self) -> None:
        now = datetime.now().replace(microsecond=0)
        latest_start = now - timedelta(minutes=5)
        previous_start = latest_start - timedelta(minutes=5)

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {
                            "code": "002579",
                            "price": "18.25",
                            "limit_up": "18.8",
                            "ts": now.isoformat(sep=" "),
                        }
                    ]
                }

        snapshot_result = fetch_relay_snapshot_batch(
            ["002579.SZ"], post=lambda *_args, **_kwargs: FakeResponse(), base_url="http://relay"
        )
        snapshot_row = snapshot_result["rows"][0]

        generated = generated_ths_boundaries(
            "bullish",
            {"sub_event": "gemini_acceleration_watch", "close": 18.25},
            snapshot_row,
            [
                {"time": previous_start.isoformat(sep=" "), "open": 17.7, "high": 18.0, "low": 17.65, "close": 17.85},
                {"time": latest_start.isoformat(sep=" "), "open": 17.9, "high": 18.32, "low": 17.9, "close": 18.25},
            ],
            {
                "status": "ok",
                "ts_code": "002579.SZ",
                "ts": now.isoformat(sep=" "),
                "active_buy_ratio": 0.61,
                "net_money": 1000000,
                "source": "relay",
            },
        )

        self.assertEqual("ok", snapshot_row["status"])
        self.assertTrue(generated["allow"])
        self.assertIn("kpl_money_confirmed", generated["boundary_sources"])

    def test_urgent_push_uses_real_relay_context_for_allowed_source(self) -> None:
        now = datetime.now().replace(microsecond=0)
        latest_start = now - timedelta(minutes=5)
        previous_start = latest_start - timedelta(minutes=5)
        event = {
            "push_key": "20260604|002579.SZ|fast_rise",
            "ts_code": "002579.SZ",
            "name": "中京电子",
            "source_family": "ths_self_selected",
            "role": "watch",
            "event_type": "gemini_acceleration_watch",
            "severity": "strength",
            "detail": "盘中加速确认",
            "fire_time": (now - timedelta(seconds=30)).isoformat(sep=" "),
            "close_at_fire": 18.25,
            "ref_price": 18.2,
            "bar_mode": "minute_window",
            "entry_zone": [None, None],
            "stop_loss": None,
            "support_low": None,
            "abort_price": None,
            "target": None,
            "redball_score": 72,
            "redball_trend": "inflow",
            "redball_band": "strong",
            "confidence_override": 0.75,
            "pushed": False,
        }
        snapshot_row = {
            "status": "ok",
            "ts_code": "002579.SZ",
            "price": 18.25,
            "limit_up": 18.8,
            "ts": now.isoformat(sep=" "),
            "source": "relay",
        }
        kpl_row = {
            "status": "ok",
            "ts_code": "002579.SZ",
            "ts": now.isoformat(sep=" "),
            "active_buy_ratio": 0.61,
            "net_money": 1000000,
            "source": "relay",
        }
        kline_result = {
            "status": "ok",
            "rows": [
                {"time": previous_start.isoformat(sep=" "), "open": 17.7, "high": 18.0, "low": 17.65, "close": 17.85},
                {"time": latest_start.isoformat(sep=" "), "open": 17.9, "high": 18.32, "low": 17.9, "close": 18.25},
            ],
        }

        with patch("yoga_intraday_urgent_sentinel.fetch_relay_snapshot_batch", return_value={"status": "ok", "rows": [snapshot_row]}) as fetch_snapshot, \
             patch("yoga_intraday_urgent_sentinel.fetch_kpl_snapshot_batch", return_value={"status": "ok", "rows": [kpl_row]}) as fetch_kpl, \
             patch("yoga_intraday_urgent_sentinel.fetch_relay_kline", return_value=kline_result) as fetch_kline, \
             patch("yoga_intraday_urgent_sentinel.push_wechat", return_value=True) as push_wechat, \
             patch("yoga_intraday_urgent_sentinel.alert_state.mark_transition_pushed"):
            pushed = urgent_sentinel.push_events([event], {}, {})

        self.assertEqual(1, pushed)
        fetch_snapshot.assert_called_once_with(["002579.SZ"])
        fetch_kpl.assert_called_once_with(["002579.SZ"])
        fetch_kline.assert_called_once_with("002579.SZ", klt=5, lmt=48)
        self.assertTrue(event["generated_boundaries"]["allow"])
        self.assertIn("kpl_money_confirmed", event["generated_boundaries"]["boundary_sources"])
        self.assertEqual(snapshot_row, event["relay_context"]["snapshot"])
        self.assertEqual(kpl_row, event["relay_context"]["kpl"])
        self.assertEqual(kline_result, event["relay_context"]["kline_5m"])
        self.assertEqual({"score": 72, "trend": "inflow", "band": "strong"}, event["relay_context"]["redball"])
        self.assertEqual([17.9, 18.25], event["entry_zone"])
        self.assertEqual(17.65, event["stop_loss"])
        self.assertEqual(18.8, event["target"])
        self.assertTrue(event["decision_push_gate"]["allow"])
        push_wechat.assert_called_once()

    def test_urgent_push_blocks_allowed_source_when_kpl_missing(self) -> None:
        now = datetime.now().replace(microsecond=0)
        latest_start = now - timedelta(minutes=5)
        previous_start = latest_start - timedelta(minutes=5)
        event = {
            "push_key": "20260604|002579.SZ|fast_rise",
            "ts_code": "002579.SZ",
            "name": "中京电子",
            "source_family": "tata_watch",
            "role": "watch",
            "event_type": "gemini_acceleration_watch",
            "severity": "strength",
            "detail": "盘中加速确认",
            "fire_time": (now - timedelta(seconds=30)).isoformat(sep=" "),
            "close_at_fire": 18.25,
            "bar_mode": "minute_window",
            "entry_zone": [None, None],
            "stop_loss": None,
            "support_low": None,
            "abort_price": None,
            "target": None,
            "redball_score": 90,
            "redball_trend": "inflow",
            "redball_band": "strong",
            "confidence_override": 0.75,
            "pushed": False,
        }
        snapshot_row = {
            "status": "ok",
            "ts_code": "002579.SZ",
            "price": 18.25,
            "limit_up": 18.8,
            "ts": now.isoformat(sep=" "),
            "source": "relay",
        }
        kline_result = {
            "status": "ok",
            "rows": [
                {"time": previous_start.isoformat(sep=" "), "open": 17.7, "high": 18.0, "low": 17.65, "close": 17.85},
                {"time": latest_start.isoformat(sep=" "), "open": 17.9, "high": 18.32, "low": 17.9, "close": 18.25},
            ],
        }

        with patch("yoga_intraday_urgent_sentinel.fetch_relay_snapshot_batch", return_value={"status": "ok", "rows": [snapshot_row]}) as fetch_snapshot, \
             patch("yoga_intraday_urgent_sentinel.fetch_kpl_snapshot_batch", return_value={"status": "ok", "rows": []}) as fetch_kpl, \
             patch("yoga_intraday_urgent_sentinel.fetch_relay_kline", return_value=kline_result) as fetch_kline, \
             patch("yoga_intraday_urgent_sentinel.push_wechat", return_value=True) as push_wechat, \
             patch("yoga_intraday_urgent_sentinel.alert_state.mark_transition_pushed"):
            pushed = urgent_sentinel.push_events([event], {}, {})

        self.assertEqual(0, pushed)
        fetch_snapshot.assert_called_once_with(["002579.SZ"])
        fetch_kpl.assert_called_once_with(["002579.SZ"])
        fetch_kline.assert_called_once_with("002579.SZ", klt=5, lmt=48)
        self.assertEqual("kpl_not_confirmed", event["generated_boundaries"]["reason"])
        self.assertEqual("kpl_not_confirmed", event["decision_push_gate"]["reason"])
        self.assertEqual("missing", event["relay_context"]["kpl"]["status"])
        self.assertEqual("missing_row", event["relay_context"]["kpl"]["reason"])
        push_wechat.assert_not_called()

    def test_urgent_push_skips_relay_for_manual_source_but_keeps_decision_gate(self) -> None:
        event = {
            "push_key": "20260604|002579.SZ|manual",
            "ts_code": "002579.SZ",
            "name": "中京电子",
            "source_family": "manual_position_snapshot",
            "role": "hold",
            "event_type": "gemini_acceleration_watch",
            "severity": "strength",
            "detail": "盘中加速确认",
            "fire_time": "2026-06-04 10:05:00",
            "close_at_fire": 18.25,
            "ref_price": 18.2,
            "bar_mode": "minute_window",
            "entry_zone": [None, None],
            "stop_loss": None,
            "support_low": None,
            "abort_price": None,
            "target": None,
            "pushed": False,
        }

        with patch("yoga_intraday_urgent_sentinel.fetch_relay_snapshot_batch") as fetch_snapshot, \
             patch("yoga_intraday_urgent_sentinel.fetch_kpl_snapshot_batch") as fetch_kpl, \
             patch("yoga_intraday_urgent_sentinel.fetch_relay_kline") as fetch_kline, \
             patch("yoga_intraday_urgent_sentinel.push_wechat", return_value=True) as push_wechat, \
             patch("yoga_intraday_urgent_sentinel.alert_state.mark_transition_pushed"):
            pushed = urgent_sentinel.push_events([event], {}, {})

        self.assertEqual(0, pushed)
        fetch_snapshot.assert_not_called()
        fetch_kpl.assert_not_called()
        fetch_kline.assert_not_called()
        self.assertNotIn("relay_context", event)
        self.assertNotIn("generated_boundaries", event)
        self.assertEqual("confidence_below_decision_grade", event["decision_push_gate"]["reason"])
        push_wechat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
