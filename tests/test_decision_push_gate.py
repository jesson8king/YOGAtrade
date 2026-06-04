import unittest

from yoga_decision_push_gate import intraday_decision_verdict, urgent_decision_verdict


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


if __name__ == "__main__":
    unittest.main()
