#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the shadow-only open/reseal evidence field calculator.

These tests pin down the contract for yoga_lock_evidence.lock_evidence_fields():
- pure function, no I/O, no broker/order coupling
- never injects more aggressive signals than the trend data supports
- absent data => zeros / False; never speculative non-zero
- future-relative-to-generated_at minutes are ignored (no look-ahead)
- env flag LOCK_EVIDENCE_INJECT_ENABLED=0 disables injection entirely
- shadow boundary fields stay False after a real shadow record is built with injected evidence
"""

from __future__ import annotations

import importlib
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def make_trend_payload(rows: list[list[object]], preclose: float, hprice: float) -> dict[str, object]:
    return {
        "trend": rows,
        "preclose_px": preclose,
        "hprice": hprice,
        "begin_px": float(rows[0][1]) if rows else 0.0,
    }


class LockEvidenceContractTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ.pop("LOCK_EVIDENCE_INJECT_ENABLED", None)
        for module in ("yoga_lock_evidence",):
            sys.modules.pop(module, None)
        self.module = importlib.import_module("yoga_lock_evidence")

    def test_empty_trend_yields_zero_open_and_no_near_limit(self) -> None:
        payload = make_trend_payload([], preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result["open_event_count"], 0)
        self.assertFalse(result["has_open_event"])
        self.assertFalse(result["near_limit_after_open"])
        self.assertEqual(result["reseal_score"], 0)

    def test_full_seal_without_unlock_keeps_open_count_zero(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 11.0, 11.0, 100, 2],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result["open_event_count"], 0)

    def test_one_open_event_then_full_reseal_marks_first_open(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.65, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
            ["09:34", 11.0, 11.0, 100, 2],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result["open_event_count"], 1)
        self.assertTrue(result["has_open_event"])
        self.assertTrue(result["near_limit_after_open"])
        # Reseal score must be >= 3 to mean "deterministically resealed"
        self.assertGreaterEqual(result["reseal_score"], 3)

    def test_one_open_with_partial_recovery_below_threshold_stays_pending(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.45, 10.8, 500, 0],
            ["09:33", 10.85, 10.7, 200, 0],
            ["09:34", 10.86, 10.75, 200, 0],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result["open_event_count"], 1)
        self.assertTrue(result["near_limit_after_open"])
        # Pending: not enough sustained reseal evidence
        self.assertLess(result["reseal_score"], 3)

    def test_two_open_events_counted_independently(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.6, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
            ["09:34", 11.0, 11.0, 100, 2],
            ["09:35", 10.5, 10.9, 600, 0],
            ["09:36", 10.7, 10.8, 200, 0],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-37T09:40:00".replace("37", "27"))
        self.assertEqual(result["open_event_count"], 2)

    def test_future_minutes_relative_to_generated_at_are_ignored(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 11.0, 11.0, 100, 2],
            # Open at 09:36 - this minute is in the future relative to generated_at=09:33
            ["09:36", 10.5, 10.9, 600, 0],
            ["09:37", 10.6, 10.8, 200, 0],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:33:00")
        self.assertEqual(result["open_event_count"], 0)
        self.assertFalse(result["has_open_event"])

    def test_missing_hprice_returns_safe_zeros(self) -> None:
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
        ]
        payload = {"trend": rows, "preclose_px": 10.0, "hprice": 0.0, "begin_px": 11.0}
        result = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result["open_event_count"], 0)
        self.assertFalse(result["has_open_event"])
        self.assertEqual(result["reseal_score"], 0)

    def test_env_flag_disabled_returns_empty_dict(self) -> None:
        os.environ["LOCK_EVIDENCE_INJECT_ENABLED"] = "0"
        sys.modules.pop("yoga_lock_evidence", None)
        module = importlib.import_module("yoga_lock_evidence")
        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 10.5, 10.9, 500, 0],
            ["09:32", 11.0, 10.95, 200, 2],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        result = module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        self.assertEqual(result, {})

    def test_shadow_boundary_fields_remain_false_after_injection(self) -> None:
        """Sentinel: even with all injected evidence, shadow record stays shadow-only."""
        from yoga_execution_state import build_execution_shadow_record

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.6, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
            ["09:34", 11.0, 11.0, 100, 2],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        injected = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")

        row = {
            "code": "002421",
            "name": "达力普",
            "auction_pct": 9.0,
            "minute_locked": True,
            "minute_metrics": {"ready": True, "close_0945_pct": 9.5, "max_0931_0945_pct": 9.9},
            **injected,
        }
        record = build_execution_shadow_record(row, "LOCK_EXECUTION", "20260527", "2026-05-27T09:35:00", "", "")
        self.assertTrue(record["shadow_only"])
        self.assertFalse(record["main_push_allowed"])
        self.assertFalse(record["auto_trade_eligible"])
        self.assertFalse(record["external_route_connected"])

    def test_injected_evidence_can_drive_first_open_state(self) -> None:
        from yoga_execution_state import observed_state

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.45, 10.8, 500, 0],
            ["09:33", 10.85, 10.7, 200, 0],
            ["09:34", 10.86, 10.75, 200, 0],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        injected = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:35:00")
        row = {**injected, "yoga_math_veto": False}
        state = observed_state(row, "LOCK_EXECUTION", "2026-05-27T09:35:00")
        # Sustained partial recovery => RESEAL_PENDING (not FIRST_OPEN, not RESEAL_CONFIRMED)
        self.assertEqual(state, "RESEAL_PENDING")

    def test_multi_open_drives_risk_block(self) -> None:
        from yoga_execution_state import observed_state

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.6, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
            ["09:34", 11.0, 11.0, 100, 2],
            ["09:35", 10.5, 10.9, 600, 0],
            ["09:36", 10.7, 10.8, 200, 0],
        ]
        payload = make_trend_payload(rows, preclose=10.0, hprice=11.0)
        injected = self.module.lock_evidence_fields(payload, generated_at="2026-05-27T09:40:00")
        row = {**injected, "yoga_math_veto": False}
        state = observed_state(row, "LOCK_EXECUTION", "2026-05-27T09:40:00")
        self.assertEqual(state, "MULTI_OPEN_RISK")


class LockKingIntegrationTests(unittest.TestCase):
    """Verify build_execution_shadow_records actually enriches rows via lock_evidence_fields."""

    def setUp(self) -> None:
        os.environ.pop("LOCK_EVIDENCE_INJECT_ENABLED", None)
        for module in ("yoga_lock_evidence", "kpl_lock_king_live_guard"):
            sys.modules.pop(module, None)

    def _patched_trend_payload(self, monkeypatch_target, trend_payload):
        import kpl_lock_king_live_guard as guard

        def fake_trend(target_date, code):
            return trend_payload

        guard.trend_cache_payload = fake_trend  # type: ignore[assignment]
        return guard

    def test_open_reseal_event_in_trend_drives_record_state_off_lock_phase_axis(self) -> None:
        import kpl_lock_king_live_guard as guard

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.6, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
            ["09:34", 11.0, 11.0, 100, 2],
        ]
        payload = {"trend": rows, "preclose_px": 10.0, "hprice": 11.0, "begin_px": 11.0}
        original = guard.trend_cache_payload
        guard.trend_cache_payload = lambda td, code: payload
        try:
            candidates = [{
                "code": "002421",
                "name": "达力普",
                "minute_locked": True,
                "minute_metrics": {"ready": True, "close_0945_pct": 9.9, "max_0931_0945_pct": 9.9},
            }]
            records = guard.build_execution_shadow_records(
                "LOCK_EXECUTION", "20260525", candidates, "2026-05-25T09:35:00"
            )
        finally:
            guard.trend_cache_payload = original

        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertIn(
            record["state"],
            {"FIRST_OPEN", "RESEAL_PENDING", "RESEAL_CONFIRMED", "MULTI_OPEN_RISK", "LATE_CHASE_BLOCKED"},
        )
        evidence_present = record.get("evidence_present", [])
        self.assertTrue(
            any(item.startswith("open_count=") for item in evidence_present),
            f"expected open_count evidence, got {evidence_present}",
        )

    def test_env_flag_disabled_leaves_lock_king_records_in_lock_phase_axis(self) -> None:
        os.environ["LOCK_EVIDENCE_INJECT_ENABLED"] = "0"
        sys.modules.pop("yoga_lock_evidence", None)
        sys.modules.pop("kpl_lock_king_live_guard", None)
        import kpl_lock_king_live_guard as guard

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 11.0, 11.0, 100, 2],
            ["09:32", 10.6, 10.9, 500, 0],
            ["09:33", 11.0, 10.95, 200, 2],
        ]
        payload = {"trend": rows, "preclose_px": 10.0, "hprice": 11.0, "begin_px": 11.0}
        original = guard.trend_cache_payload
        guard.trend_cache_payload = lambda td, code: payload
        try:
            candidates = [{
                "code": "002421",
                "name": "达力普",
                "minute_locked": True,
                "minute_metrics": {"ready": True, "close_0945_pct": 9.9, "max_0931_0945_pct": 9.9},
            }]
            records = guard.build_execution_shadow_records(
                "LOCK_EXECUTION", "20260525", candidates, "2026-05-25T09:35:00"
            )
        finally:
            guard.trend_cache_payload = original

        self.assertEqual(len(records), 1)
        self.assertIn(records[0]["state"], {"LOCK_FORMING", "LOCK_EXECUTION", "LOCK_CONFIRMED", "PRE_LOCK_OBSERVE", "LATE_CHASE_BLOCKED"})
        evidence_present = records[0].get("evidence_present", [])
        self.assertFalse(
            any(item.startswith("open_count=") for item in evidence_present),
            f"env flag disabled but open_count appeared: {evidence_present}",
        )

    def test_lock_king_integration_preserves_boundary_fields(self) -> None:
        import kpl_lock_king_live_guard as guard

        rows = [
            ["09:30", 11.0, 11.0, 100, 1],
            ["09:31", 10.5, 10.9, 500, 0],
            ["09:32", 11.0, 10.95, 200, 2],
            ["09:33", 11.0, 11.0, 100, 2],
        ]
        payload = {"trend": rows, "preclose_px": 10.0, "hprice": 11.0, "begin_px": 11.0}
        original = guard.trend_cache_payload
        guard.trend_cache_payload = lambda td, code: payload
        try:
            candidates = [{"code": "002421", "name": "达力普", "minute_locked": True,
                            "minute_metrics": {"ready": True, "close_0945_pct": 9.9, "max_0931_0945_pct": 9.9}}]
            records = guard.build_execution_shadow_records(
                "LOCK_EXECUTION", "20260525", candidates, "2026-05-25T09:35:00"
            )
        finally:
            guard.trend_cache_payload = original

        for record in records:
            self.assertTrue(record["shadow_only"])
            self.assertFalse(record["main_push_allowed"])
            self.assertFalse(record["auto_trade_eligible"])
            self.assertFalse(record["external_route_connected"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
