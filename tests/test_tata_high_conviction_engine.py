#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Acceptance tests for the read-only TATA high-conviction engine."""

from __future__ import annotations

import json
import datetime as dt
import tempfile
import unittest
from pathlib import Path

import tata_high_conviction_candidate_registry as registry
import tata_high_conviction_contracts as contracts
import tata_daily_brief as daily_brief
import tata_daily_brief_fangtang_notify as brief_notify
import tata_high_conviction_daily as daily
import tata_high_conviction_fangtang_notify as fangtang_notify
import tata_high_conviction_pool as pool
import tata_high_conviction_postclose_runner as postclose_runner
import tata_high_conviction_truth_resolver as truth_resolver
import tata_signal_family_scorecard as scorecard


def write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class HighConvictionTempBase:
    def __init__(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="tata_high_conviction_test_")
        self.base_path = Path(self.tempdir.name)
        self.track_path = self.base_path / "track"
        self.daily_cache_path = self.base_path / "daily_cache"
        self.originals = {
            "registry_base": registry.BASE_PATH,
            "registry_track": registry.TRACK_PATH,
            "truth_base": truth_resolver.BASE_PATH,
            "truth_track": truth_resolver.TRACK_PATH,
            "truth_daily_cache": truth_resolver.DAILY_CACHE_PATH,
            "pool_base": pool.BASE_PATH,
            "pool_track": pool.TRACK_PATH,
            "scorecard_base": scorecard.BASE_PATH,
            "scorecard_track": scorecard.TRACK_PATH,
            "scorecard_kaipanla": scorecard.KAIPANLA_TRACK_PATH,
            "daily_base": daily.BASE_PATH,
            "daily_track": daily.TRACK_PATH,
            "brief_base": daily_brief.BASE_PATH,
            "brief_track": daily_brief.TRACK_PATH,
            "brief_tata_v1": daily_brief.TATA_V1_PATH,
            "brief_daily_cache": daily_brief.DAILY_CACHE_PATH,
            "notify_base": fangtang_notify.BASE_PATH,
            "notify_track": fangtang_notify.TRACK_PATH,
            "brief_notify_base": brief_notify.BASE_PATH,
            "brief_notify_track": brief_notify.TRACK_PATH,
            "brief_notify_tata_v1": brief_notify.TATA_V1_PATH,
            "runner_base": postclose_runner.BASE_PATH,
            "runner_track": postclose_runner.TRACK_PATH,
            "runner_log": postclose_runner.LOG_PATH,
            "runner_daily_build_payload": postclose_runner.daily.build_payload,
            "runner_run_notification": postclose_runner.run_notification,
        }
        registry.BASE_PATH = self.base_path
        registry.TRACK_PATH = self.track_path
        truth_resolver.BASE_PATH = self.base_path
        truth_resolver.TRACK_PATH = self.track_path
        truth_resolver.DAILY_CACHE_PATH = self.daily_cache_path
        pool.BASE_PATH = self.base_path
        pool.TRACK_PATH = self.track_path
        scorecard.BASE_PATH = self.base_path
        scorecard.TRACK_PATH = self.track_path
        scorecard.KAIPANLA_TRACK_PATH = self.track_path / "kaipanla"
        daily.BASE_PATH = self.base_path
        daily.TRACK_PATH = self.track_path
        daily_brief.BASE_PATH = self.base_path
        daily_brief.TRACK_PATH = self.track_path
        daily_brief.TATA_V1_PATH = self.track_path / "tata_v1"
        daily_brief.DAILY_CACHE_PATH = self.daily_cache_path
        fangtang_notify.BASE_PATH = self.base_path
        fangtang_notify.TRACK_PATH = self.track_path
        brief_notify.BASE_PATH = self.base_path
        brief_notify.TRACK_PATH = self.track_path
        brief_notify.TATA_V1_PATH = self.track_path / "tata_v1"
        postclose_runner.BASE_PATH = self.base_path
        postclose_runner.TRACK_PATH = self.track_path
        postclose_runner.LOG_PATH = self.base_path / "logs"

        # Default to a stub so no test ever sends a real Fangtang push;
        # individual tests override with their own fakes when needed.
        def stub_run_notification(trade_date: str) -> dict[str, object]:
            return {
                "trade_date": trade_date,
                "notification_delivery_state": "dry_run_not_sent",
                "written_paths": {},
                "message": {"title": "stub"},
            }

        postclose_runner.run_notification = stub_run_notification

    def cleanup(self) -> None:
        registry.BASE_PATH = self.originals["registry_base"]
        registry.TRACK_PATH = self.originals["registry_track"]
        truth_resolver.BASE_PATH = self.originals["truth_base"]
        truth_resolver.TRACK_PATH = self.originals["truth_track"]
        truth_resolver.DAILY_CACHE_PATH = self.originals["truth_daily_cache"]
        pool.BASE_PATH = self.originals["pool_base"]
        pool.TRACK_PATH = self.originals["pool_track"]
        scorecard.BASE_PATH = self.originals["scorecard_base"]
        scorecard.TRACK_PATH = self.originals["scorecard_track"]
        scorecard.KAIPANLA_TRACK_PATH = self.originals["scorecard_kaipanla"]
        daily.BASE_PATH = self.originals["daily_base"]
        daily.TRACK_PATH = self.originals["daily_track"]
        daily_brief.BASE_PATH = self.originals["brief_base"]
        daily_brief.TRACK_PATH = self.originals["brief_track"]
        daily_brief.TATA_V1_PATH = self.originals["brief_tata_v1"]
        daily_brief.DAILY_CACHE_PATH = self.originals["brief_daily_cache"]
        fangtang_notify.BASE_PATH = self.originals["notify_base"]
        fangtang_notify.TRACK_PATH = self.originals["notify_track"]
        brief_notify.BASE_PATH = self.originals["brief_notify_base"]
        brief_notify.TRACK_PATH = self.originals["brief_notify_track"]
        brief_notify.TATA_V1_PATH = self.originals["brief_notify_tata_v1"]
        postclose_runner.BASE_PATH = self.originals["runner_base"]
        postclose_runner.TRACK_PATH = self.originals["runner_track"]
        postclose_runner.LOG_PATH = self.originals["runner_log"]
        postclose_runner.daily.build_payload = self.originals["runner_daily_build_payload"]
        postclose_runner.run_notification = self.originals["runner_run_notification"]
        self.tempdir.cleanup()


class TestTataHighConvictionRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_catalyst_raw_candidate_blocked_when_family_gate_unready(self) -> None:
        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 9,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )
        write_json(
            self.tmp.track_path / "catalyst_hunter_20260609.json",
            {"candidates": [{"ts_code": "600000.SH", "name": "raw"}]},
        )

        payload = registry.build_payload("20260609")

        self.assertEqual(payload["summary"]["eligible_evidence_row_count"], 0)
        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 0)
        rows = payload["blocked_evidence_rows"]
        self.assertEqual(len(rows), 1)
        self.assertIn("catalyst_raw_candidate_not_shadow_ready_artifact", rows[0]["blockers"])
        self.assertIn("catalyst_family_ready_count_below_threshold:0<20", rows[0]["blockers"])

    def test_kpl_non_confirmed_and_data_harbor_support_do_not_score(self) -> None:
        write_json(self.tmp.track_path / "catalyst_walk_forward_latest.json", {"summary": {}, "acceptance_thresholds": {}})
        write_json(
            self.tmp.track_path / "kpl_lock_king_live_guard_20260609_lock_execution.json",
            {
                "phase": "LOCK_EXECUTION",
                "summary": {"top_code": "600001", "top_phase_score": 95.0},
                "candidates": [{"code": "600001", "name": "kpl", "trend_ready": True, "minute_locked": True}],
            },
        )
        write_json(
            self.tmp.track_path / "accelerated_evolution_shadow_20260609.json",
            {
                "signal_date": "20260609",
                "rows": [
                    {
                        "candidate": {"ts_code": "600001.SH", "name": "ae", "signal_date": "20260609"},
                        "outcome": {"status": "evaluated"},
                    }
                ],
            },
        )

        payload = registry.build_payload("20260609")
        candidate = payload["candidates"][0]

        self.assertEqual(candidate["clean_core_source_families"], [])
        self.assertEqual(candidate["aggregate_score"], 0.0)
        self.assertFalse(candidate["pool_eligible"])
        self.assertIn("kpl_phase_not_core:lock_execution", candidate["blockers"])
        self.assertEqual(payload["summary"]["supporting_context_row_count"], 1)

    def test_hunter_latest_fallback_is_stale_diagnostic_not_candidate(self) -> None:
        write_json(self.tmp.track_path / "catalyst_walk_forward_latest.json", {"summary": {}, "acceptance_thresholds": {}})
        write_json(
            self.tmp.track_path / "hunter_v2_shadow_latest.json",
            {"date": "20260608", "rows": [{"ts_code": "600002.SH", "name": "stale", "shadow_status": "shadow_ready"}]},
        )

        payload = registry.build_payload("20260609")

        self.assertEqual(payload["summary"]["stale_diagnostic_row_count"], 1)
        self.assertEqual(payload["summary"]["registry_candidate_count"], 0)


class TestTataHighConvictionTruthResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_registry_missing_is_not_empty_pool(self) -> None:
        payload = truth_resolver.build_payload("20991231")

        self.assertEqual(payload["summary"]["registry_validation_status"], "registry_missing")
        self.assertEqual(payload["summary"]["empty_pool_count"], 0)
        self.assertEqual(payload["rows"][0]["truth_status"], "registry_missing")

    def test_valid_empty_registry_writes_empty_pool(self) -> None:
        write_json(
            self.tmp.track_path / "high_conviction_candidate_registry_20260609.json",
            {
                "schema_version": "tata_high_conviction_candidate_registry_v1",
                "trade_date": "20260609",
                "candidates": [],
                "high_conviction_pool": [],
            },
        )

        payload = truth_resolver.build_payload("20260609")

        self.assertEqual(payload["summary"]["registry_validation_status"], "ok")
        self.assertEqual(payload["summary"]["empty_pool_count"], 1)
        self.assertEqual(payload["summary"]["candidate_row_count"], 0)
        self.assertEqual(payload["rows"][0]["truth_status"], "empty_pool")

    def test_all_registry_candidates_resolved_with_in_pool_flag(self) -> None:
        write_json(
            self.tmp.track_path / "high_conviction_candidate_registry_20260609.json",
            {
                "schema_version": "tata_high_conviction_candidate_registry_v1",
                "trade_date": "20260609",
                "candidates": [
                    {"ts_code": "600000.SH", "code": "600000", "name": "甲", "source_families": ["three_line"]},
                    {"ts_code": "000001.SZ", "code": "000001", "name": "乙", "source_families": ["hunter_v2", "kpl_lock_king"]},
                ],
                "high_conviction_pool": [
                    {"ts_code": "600000.SH", "code": "600000", "name": "甲"},
                ],
            },
        )
        daily_rows = {
            "20260610": [
                "ts_code,open,high,low,close,pre_close",
                "600000.SH,10.0,10.5,9.9,10.2,9.8",
                "000001.SZ,20.0,20.4,19.3,19.5,19.9",
            ],
            "20260611": [
                "ts_code,open,high,low,close,pre_close",
                "600000.SH,10.2,10.6,10.0,10.4,10.2",
                "000001.SZ,19.5,19.8,19.0,19.2,19.5",
            ],
        }
        for trade_date, lines in daily_rows.items():
            csv_path = self.tmp.daily_cache_path / trade_date / "daily.csv"
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        payload = truth_resolver.build_payload("20260609")

        summary = payload["summary"]
        self.assertEqual(summary["registry_validation_status"], "ok")
        self.assertEqual(summary["candidate_row_count"], 2)
        self.assertEqual(summary["in_pool_row_count"], 1)
        self.assertEqual(summary["pool_candidate_count"], 1)
        self.assertEqual(summary["empty_pool_count"], 0)
        self.assertEqual(summary["resolved_count"], 2)
        rows_by_code = {row["ts_code"]: row for row in payload["rows"]}
        self.assertEqual(len(rows_by_code), 2)
        self.assertTrue(rows_by_code["600000.SH"]["in_pool"])
        self.assertFalse(rows_by_code["000001.SZ"]["in_pool"])
        self.assertEqual(rows_by_code["600000.SH"]["t1_high_pct"], 5.0)
        self.assertTrue(rows_by_code["600000.SH"]["hit_3pct_t1_t2"])
        self.assertTrue(rows_by_code["600000.SH"]["hit_5pct_t1_t2"])
        self.assertFalse(rows_by_code["600000.SH"]["stop_2pct_t1_t2"])
        self.assertFalse(rows_by_code["000001.SZ"]["hit_3pct_t1_t2"])
        self.assertTrue(rows_by_code["000001.SZ"]["stop_2pct_t1_t2"])
        self.assertEqual(rows_by_code["000001.SZ"]["source_families"], ["hunter_v2", "kpl_lock_king"])


class TestTataHighConvictionContract(unittest.TestCase):
    def test_forbidden_trading_payload_variants_are_blocked(self) -> None:
        forbidden_payloads = [
            {"auto_pass": True},
            {"buy": True},
            {" buy ": True},
            {"sell": True},
            {"ai_gate": {"decision": "pass"}},
            {"gate_decision": "PASS"},
            {"send_push": True},
            {"rows": [{"prediction_success_claimed": True}]},
        ]

        for payload in forbidden_payloads:
            errors = contracts.collect_no_trading_payload_errors(payload, "")
            self.assertGreater(len(errors), 0, payload)


class TestTataHighConvictionScorecard(unittest.TestCase):
    def test_scorecard_eligible_path_is_reachable_without_blockers(self) -> None:
        card = scorecard.family_card(
            "test_family",
            "Test Family",
            "test_role",
            80.0,
            [],
            {},
            [],
        )

        self.assertEqual(card["readiness_status"], "eligible_for_conviction_input")
        self.assertEqual(card["prediction_performance"]["status"], "insufficient_truth_resolution")

    def test_scorecard_empty_pool_truth_sets_no_candidate_day(self) -> None:
        cards = [
            scorecard.family_card("test_family", "Test Family", "test_role", 90.0, ["blocked"], {}, []),
        ]
        updated = scorecard.apply_truth_resolution(
            cards,
            {
                "status": "available",
                "path": "track/high_conviction_truth_resolution_20260609.json",
                "summary": {"empty_pool_count": 1, "pool_candidate_count": 0},
            },
        )

        self.assertEqual(updated[0]["prediction_performance"]["status"], "no_candidate_day")


class TestTataHighConvictionPool(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_registry(self, candidates: list[dict[str, object]]) -> None:
        write_json(
            self.tmp.track_path / "high_conviction_candidate_registry_20260609.json",
            {
                "schema_version": "tata_high_conviction_candidate_registry_v1",
                "trade_date": "20260609",
                "candidates": candidates,
            },
        )

    def write_scorecard(self, family_statuses: dict[str, str], hit_rates: dict[str, float] | None = None) -> None:
        families = [
            {
                "family_id": family_id,
                "family_group": family_id,
                "readiness_status": readiness_status,
                "prediction_performance": {
                    "status": "rolling_truth_resolved",
                    "sample_count": 40,
                    "hit_3pct_t1_t2_rate": (hit_rates or {}).get(family_id, 0.6),
                    "stop_2pct_t1_t2_rate": 0.5,
                },
            }
            for family_id, readiness_status in family_statuses.items()
        ]
        write_json(
            self.tmp.track_path / "signal_family_scorecard_20260609.json",
            {
                "schema_version": "tata_signal_family_scorecard_v2",
                "trade_date": "20260609",
                "families": families,
            },
        )

    def clean_candidate(self, code: str, score: float) -> dict[str, object]:
        return {
            "code": code,
            "ts_code": f"{code}.SH",
            "name": code,
            "source_families": ["family_a", "family_b"],
            "clean_core_source_families": [],
            "aggregate_score": score,
            "pool_eligible": False,
            "blockers": [],
            "evidence_paths": [],
        }

    def test_missing_inputs_do_not_build_pool(self) -> None:
        payload = pool.build_payload("20260609")

        self.assertEqual(payload["registry_validation"]["status"], "registry_missing")
        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 0)

    def test_clean_candidates_are_limited_to_two(self) -> None:
        self.write_registry(
            [
                self.clean_candidate("600001", 95.0),
                self.clean_candidate("600002", 90.0),
                self.clean_candidate("600003", 85.0),
            ]
        )
        self.write_scorecard(
            {
                "family_a": "eligible_for_conviction_input",
                "family_b": "eligible_for_conviction_input",
            }
        )

        payload = pool.build_payload("20260609")

        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 2)
        self.assertEqual([item["code"] for item in payload["high_conviction_pool"]], ["600001", "600002"])
        self.assertEqual(payload["rejected_candidates"][0]["gate_reasons"], ["pool_size_limit_reached"])

    def test_candidate_without_eligible_family_group_is_rejected(self) -> None:
        self.write_registry([self.clean_candidate("600001", 95.0)])
        self.write_scorecard(
            {
                "family_a": "not_ready_for_high_conviction_pool",
                "family_b": "not_ready_for_high_conviction_pool",
            }
        )

        payload = pool.build_payload("20260609")

        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 0)
        self.assertIn(
            "eligible_family_group_count_below_threshold:0<1",
            payload["rejected_candidates"][0]["gate_reasons"],
        )

    def test_one_eligible_family_group_admits_and_ranks_by_hit_rate(self) -> None:
        self.write_registry(
            [
                self.clean_candidate("600001", 0.0),
                {
                    "code": "600002",
                    "ts_code": "600002.SH",
                    "name": "600002",
                    "source_families": ["family_b"],
                    "aggregate_score": 0.0,
                    "evidence_paths": [],
                },
            ]
        )
        self.write_scorecard(
            {
                "family_a": "not_ready_for_high_conviction_pool",
                "family_b": "eligible_for_conviction_input",
            },
            hit_rates={"family_b": 0.73},
        )

        payload = pool.build_payload("20260609")

        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 2)
        codes = {item["code"] for item in payload["high_conviction_pool"]}
        self.assertEqual(codes, {"600001", "600002"})
        for item in payload["high_conviction_pool"]:
            self.assertEqual(item["conviction_score"], 0.73)
            self.assertEqual(item["eligible_family_groups"], ["family_b"])


class TestTataHighConvictionDaily(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def artifact_path(self, role: str) -> Path:
        paths = {
            "registry": self.tmp.track_path / "high_conviction_candidate_registry_20260609.json",
            "truth": self.tmp.track_path / "high_conviction_truth_resolution_20260609.json",
            "scorecard": self.tmp.track_path / "signal_family_scorecard_20260609.json",
            "pool": self.tmp.track_path / "high_conviction_pool_20260609.json",
        }
        return paths[role]

    def valid_daily_payloads(self) -> dict[str, dict[str, object]]:
        return {
            "registry": {
                "schema_version": "tata_high_conviction_candidate_registry_v1",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "candidates": [],
                "high_conviction_pool": [],
                "summary": {"high_conviction_pool_count": 0},
            },
            "truth": {
                "schema_version": "tata_high_conviction_truth_resolver_v2",
                "signal_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "registry_validation_status": "ok",
                    "registry_candidate_count": 0,
                    "pool_candidate_count": 0,
                    "candidate_row_count": 0,
                    "in_pool_row_count": 0,
                    "empty_pool_count": 1,
                    "status_counts": {"empty_pool": 1},
                    "prediction_success_claimed": False,
                },
                "rows": [{"truth_status": "empty_pool", "prediction_success_claimed": False}],
            },
            "scorecard": {
                "schema_version": "tata_signal_family_scorecard_v2",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "truth_resolution": {"status": "available"},
                "summary": {"truth_resolution_status": "available"},
                "families": [],
            },
            "pool": {
                "schema_version": "tata_high_conviction_pool_v2",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "registry_validation": {"status": "ok"},
                "scorecard_validation": {"status": "ok"},
                "summary": {"high_conviction_pool_count": 0, "prediction_success_claimed": False},
                "high_conviction_pool": [],
            },
        }

    def write_daily_payloads(self, payloads: dict[str, dict[str, object]]) -> None:
        for role, payload in payloads.items():
            write_json(self.artifact_path(role), payload)

    def test_daily_write_chain_accepts_empty_pool(self) -> None:
        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )

        payload = daily.build_payload("20260609", True)

        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertEqual(payload["summary"]["high_conviction_pool_count"], 0)
        self.assertEqual(payload["summary"]["truth_status_counts"], {"empty_pool": 1})
        self.assertEqual(payload["summary"]["failed_check_count"], 0)
        contracts.validate_no_trading_payload(payload)

    def test_daily_write_chain_backfills_previous_truth(self) -> None:
        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )
        write_json(
            self.tmp.track_path / "high_conviction_candidate_registry_20260605.json",
            {
                "schema_version": "tata_high_conviction_candidate_registry_v1",
                "trade_date": "20260605",
                "candidates": [
                    {"ts_code": "600000.SH", "code": "600000", "name": "甲", "source_families": ["three_line"]},
                ],
                "high_conviction_pool": [],
            },
        )
        daily_rows = {
            "20260608": [
                "ts_code,open,high,low,close,pre_close",
                "600000.SH,10.0,10.5,9.9,10.2,9.8",
            ],
            "20260609": [
                "ts_code,open,high,low,close,pre_close",
                "600000.SH,10.2,10.6,10.0,10.4,10.2",
            ],
        }
        for trade_date, lines in daily_rows.items():
            csv_path = self.tmp.daily_cache_path / trade_date / "daily.csv"
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        payload = daily.build_payload("20260609", True)

        self.assertEqual(
            payload["truth_backfill"],
            [
                {
                    "signal_date": "20260605",
                    "candidate_row_count": 1,
                    "resolved_count": 1,
                    "pending_count": 0,
                    "missing_data_count": 0,
                }
            ],
        )
        backfilled = json.loads(
            (self.tmp.track_path / "high_conviction_truth_resolution_20260605.json").read_text(encoding="utf-8")
        )
        self.assertEqual(backfilled["rows"][0]["truth_status"], "resolved")
        self.assertTrue(backfilled["rows"][0]["hit_3pct_t1_t2"])
        latest = json.loads(
            (self.tmp.track_path / "high_conviction_truth_resolution_latest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(latest["signal_date"], "20260609")

    def test_daily_existing_artifact_acceptance_fails_when_registry_missing(self) -> None:
        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")
        failed_checks = [check["name"] for check in payload["checks"] if check["passed"] is not True]
        self.assertIn("truth_registry_valid", failed_checks)
        self.assertIn("pool_registry_valid", failed_checks)
        contracts.validate_no_trading_payload(payload)

    def test_daily_accepts_valid_existing_empty_pool_artifacts(self) -> None:
        self.write_daily_payloads(self.valid_daily_payloads())

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertEqual(payload["summary"]["failed_check_count"], 0)

    def test_daily_fails_when_any_single_artifact_is_missing(self) -> None:
        for role in ("registry", "truth", "scorecard", "pool"):
            with self.subTest(role=role):
                self.write_daily_payloads(self.valid_daily_payloads())
                self.artifact_path(role).unlink()

                payload = daily.build_payload("20260609", False)

                self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")

    def test_daily_fails_when_any_single_artifact_schema_is_wrong(self) -> None:
        for role in ("registry", "truth", "scorecard", "pool"):
            with self.subTest(role=role):
                payloads = self.valid_daily_payloads()
                payloads[role]["schema_version"] = "wrong_schema"
                self.write_daily_payloads(payloads)

                payload = daily.build_payload("20260609", False)

                self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")

    def test_daily_fails_when_any_single_artifact_date_mismatches(self) -> None:
        date_fields = {
            "registry": "trade_date",
            "truth": "signal_date",
            "scorecard": "trade_date",
            "pool": "trade_date",
        }
        for role, date_field in date_fields.items():
            with self.subTest(role=role):
                payloads = self.valid_daily_payloads()
                payloads[role][date_field] = "20260608"
                self.write_daily_payloads(payloads)

                payload = daily.build_payload("20260609", False)

                self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")

    def test_daily_pool_empty_requires_truth_empty_pool_semantics(self) -> None:
        payloads = self.valid_daily_payloads()
        truth_summary = payloads["truth"]["summary"]
        self.assertIsInstance(truth_summary, dict)
        truth_summary["pool_candidate_count"] = 1
        truth_summary["empty_pool_count"] = 0
        truth_summary["status_counts"] = {"pending_t1": 1}
        self.write_daily_payloads(payloads)

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "FAIL_TRUTH_NOT_EMPTY_POOL")
        failed_checks = [check["name"] for check in payload["checks"] if check["passed"] is not True]
        self.assertEqual(failed_checks, ["truth_empty_pool_semantics_when_pool_empty"])

    def test_daily_pool_empty_with_resolved_candidates_passes(self) -> None:
        payloads = self.valid_daily_payloads()
        truth_summary = payloads["truth"]["summary"]
        self.assertIsInstance(truth_summary, dict)
        truth_summary["registry_candidate_count"] = 2
        truth_summary["candidate_row_count"] = 2
        truth_summary["in_pool_row_count"] = 0
        truth_summary["empty_pool_count"] = 0
        truth_summary["resolved_count"] = 2
        truth_summary["status_counts"] = {"resolved": 2}
        payloads["truth"]["rows"] = [
            {"truth_status": "resolved", "in_pool": False, "prediction_success_claimed": False},
            {"truth_status": "resolved", "in_pool": False, "prediction_success_claimed": False},
        ]
        self.write_daily_payloads(payloads)

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertEqual(payload["summary"]["failed_check_count"], 0)
        self.assertEqual(payload["summary"]["truth_candidate_row_count"], 2)

    def test_daily_summary_includes_cumulative_pool_truth_stats(self) -> None:
        payloads = self.valid_daily_payloads()
        truth_summary = payloads["truth"]["summary"]
        self.assertIsInstance(truth_summary, dict)
        truth_summary["registry_candidate_count"] = 2
        truth_summary["candidate_row_count"] = 2
        truth_summary["in_pool_row_count"] = 1
        truth_summary["empty_pool_count"] = 0
        truth_summary["resolved_count"] = 2
        truth_summary["status_counts"] = {"resolved": 2}
        payloads["truth"]["rows"] = [
            {"truth_status": "resolved", "in_pool": True, "hit_3pct_t1_t2": True, "prediction_success_claimed": False},
            {"truth_status": "resolved", "in_pool": False, "hit_3pct_t1_t2": False, "prediction_success_claimed": False},
        ]
        self.write_daily_payloads(payloads)
        write_json(
            self.tmp.track_path / "high_conviction_truth_resolution_20260608.json",
            {
                "schema_version": "tata_high_conviction_truth_resolver_v2",
                "signal_date": "20260608",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "registry_validation_status": "ok",
                    "registry_candidate_count": 1,
                    "pool_candidate_count": 1,
                    "candidate_row_count": 1,
                    "in_pool_row_count": 1,
                    "empty_pool_count": 0,
                    "status_counts": {"resolved": 1},
                    "prediction_success_claimed": False,
                },
                "rows": [
                    {
                        "truth_status": "resolved",
                        "in_pool": True,
                        "hit_3pct_t1_t2": True,
                        "prediction_success_claimed": False,
                    }
                ],
            },
        )

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["pool_truth_stats"]["pool"]["sample_count"], 2)
        self.assertEqual(payload["pool_truth_stats"]["pool"]["hit3_count"], 2)
        self.assertEqual(payload["pool_truth_stats"]["pool"]["hit3_rate"], 1.0)
        self.assertEqual(payload["pool_truth_stats"]["registry_baseline"]["sample_count"], 3)
        self.assertEqual(payload["pool_truth_stats"]["registry_baseline"]["hit3_count"], 2)
        self.assertEqual(payload["pool_truth_stats"]["registry_baseline"]["hit3_rate"], 0.6667)
        self.assertEqual(payload["pool_truth_stats"]["hit3_rate_lift_vs_registry"], 0.3333)
        self.assertEqual(payload["summary"]["pool_truth_stats"]["pool"]["sample_count"], 2)

    def test_daily_fails_when_truth_does_not_cover_all_candidates(self) -> None:
        payloads = self.valid_daily_payloads()
        truth_summary = payloads["truth"]["summary"]
        self.assertIsInstance(truth_summary, dict)
        truth_summary["registry_candidate_count"] = 3
        truth_summary["candidate_row_count"] = 1
        truth_summary["empty_pool_count"] = 0
        truth_summary["status_counts"] = {"resolved": 1}
        self.write_daily_payloads(payloads)

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")
        failed_checks = [check["name"] for check in payload["checks"] if check["passed"] is not True]
        self.assertIn("truth_covers_all_registry_candidates", failed_checks)

    def test_daily_fails_on_nested_prediction_success_claim(self) -> None:
        payloads = self.valid_daily_payloads()
        payloads["scorecard"]["families"] = [{"prediction_success_claimed": True}]
        self.write_daily_payloads(payloads)

        payload = daily.build_payload("20260609", False)

        self.assertEqual(payload["summary"]["acceptance_status"], "FAIL")
        failed_checks = [check["name"] for check in payload["checks"] if check["passed"] is not True]
        self.assertIn("scorecard_no_trading_contract", failed_checks)
        self.assertIn("scorecard_prediction_success_not_claimed", failed_checks)


class TestTataHighConvictionPostcloseRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_postclose_runner_writes_read_only_run_artifact(self) -> None:
        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )

        payload = postclose_runner.build_payload("20260609", True, dt.datetime.now)
        written_paths = postclose_runner.write_payload(payload)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_OK")
        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertTrue(Path(written_paths["dated"]).exists())
        self.assertTrue(Path(written_paths["latest"]).exists())
        contracts.validate_no_trading_payload(payload)

    def test_postclose_runner_daily_fail_becomes_run_fail(self) -> None:
        def failing_daily_payload(trade_date: str, write_chain: bool) -> dict[str, object]:
            return {
                "schema_version": "tata_high_conviction_daily_acceptance_v1",
                "trade_date": trade_date,
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "acceptance_status": "FAIL_TRUTH_NOT_EMPTY_POOL",
                    "failed_check_count": 1,
                    "high_conviction_pool_count": 0,
                    "prediction_success_claimed": False,
                },
            }

        postclose_runner.daily.build_payload = failing_daily_payload

        payload = postclose_runner.build_payload("20260609", True, dt.datetime.now)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_FAIL")
        self.assertEqual(payload["summary"]["acceptance_status"], "FAIL_TRUTH_NOT_EMPTY_POOL")

    def test_postclose_runner_unknown_pass_status_is_run_fail(self) -> None:
        def unknown_pass_daily_payload(trade_date: str, write_chain: bool) -> dict[str, object]:
            return {
                "schema_version": "tata_high_conviction_daily_acceptance_v1",
                "trade_date": trade_date,
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "acceptance_status": "PASS_UNKNOWN",
                    "failed_check_count": 0,
                    "high_conviction_pool_count": 0,
                    "prediction_success_claimed": False,
                },
            }

        postclose_runner.daily.build_payload = unknown_pass_daily_payload

        payload = postclose_runner.build_payload("20260609", True, dt.datetime.now)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_FAIL")

    def test_postclose_runner_exception_writes_log_failure_row(self) -> None:
        def broken_daily_payload(trade_date: str, write_chain: bool) -> dict[str, object]:
            raise ValueError(f"daily failed for {trade_date}")

        postclose_runner.daily.build_payload = broken_daily_payload

        payload = postclose_runner.run_and_write("20260609", dt.datetime.now)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_FAIL")
        self.assertEqual(payload["failure"]["reason"], "daily_runner_exception")
        self.assertIn("log", payload["written_paths"])
        self.assertTrue((self.tmp.base_path / "logs" / "high_conviction_daily_runner.jsonl").exists())
        self.assertFalse((self.tmp.track_path / "high_conviction_daily_run_20260609.json").exists())
        contracts.validate_no_trading_payload(payload)

    def test_postclose_runner_today_before_safe_time_blocks_and_logs(self) -> None:
        def before_safe_time() -> dt.datetime:
            return dt.datetime(2026, 6, 9, 20, 54, 0)

        payload = postclose_runner.run_and_write("today", before_safe_time)

        self.assertEqual(payload["trade_date"], "20260609")
        self.assertEqual(payload["summary"]["runner_status"], "RUN_BLOCKED")
        self.assertEqual(payload["failure"]["reason"], "today_guard_blocked")
        self.assertTrue((self.tmp.base_path / "logs" / "high_conviction_daily_runner.jsonl").exists())

    def test_postclose_runner_today_weekend_blocks_and_logs(self) -> None:
        def weekend_time() -> dt.datetime:
            return dt.datetime(2026, 6, 13, 21, 5, 0)

        payload = postclose_runner.run_and_write("today", weekend_time)

        self.assertEqual(payload["trade_date"], "20260613")
        self.assertEqual(payload["summary"]["runner_status"], "RUN_BLOCKED")
        self.assertEqual(payload["failure"]["reason"], "today_guard_blocked")

    def test_postclose_runner_explicit_date_bypasses_today_guard(self) -> None:
        def unsafe_time() -> dt.datetime:
            return dt.datetime(2026, 6, 9, 20, 54, 0)

        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )

        payload = postclose_runner.run_and_write("20260609", unsafe_time)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_OK")
        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertTrue((self.tmp.track_path / "high_conviction_daily_acceptance_20260609.json").exists())

    def test_postclose_runner_sends_fangtang_and_records_result(self) -> None:
        def unsafe_time() -> dt.datetime:
            return dt.datetime(2026, 6, 9, 21, 6, 0)

        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )

        def fake_run_notification(trade_date: str) -> dict[str, object]:
            write_json(
                self.tmp.track_path / f"high_conviction_fangtang_notification_{trade_date}.json",
                {
                    "trade_date": trade_date,
                    "notification_delivery_state": "sent",
                    "written_paths": {
                        "dated": str(self.tmp.track_path / f"high_conviction_fangtang_notification_{trade_date}.json"),
                    },
                    "message": {"title": "notify"},
                },
            )
            return {
                "trade_date": trade_date,
                "notification_delivery_state": "sent",
                "written_paths": {
                    "dated": str(self.tmp.track_path / f"high_conviction_fangtang_notification_{trade_date}.json"),
                },
                "message": {"title": "notify"},
            }

        postclose_runner.run_notification = fake_run_notification

        payload = postclose_runner.run_and_write("20260609", unsafe_time)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_OK")
        self.assertEqual(payload["summary"]["notification_delivery_state"], "sent")
        self.assertEqual(payload["notification"]["delivery_state"], "sent")
        self.assertTrue((self.tmp.track_path / "high_conviction_daily_acceptance_20260609.json").exists())
        self.assertTrue(Path(payload["written_paths"]["dated"]).exists())
        self.assertTrue(Path(payload["written_paths"]["log"]).exists())

    def test_postclose_runner_notification_failure_does_not_hide_run_result(self) -> None:
        def unsafe_time() -> dt.datetime:
            return dt.datetime(2026, 6, 9, 21, 6, 0)

        write_json(
            self.tmp.track_path / "catalyst_walk_forward_latest.json",
            {
                "summary": {
                    "ready_count": 0,
                    "live_date_count": 0,
                    "hit_3pct_t2_rate": None,
                    "stop_3pct_t2_rate": None,
                },
                "acceptance_thresholds": {"min_ready_samples": 20, "min_live_dates": 8},
            },
        )

        def broken_run_notification(trade_date: str) -> dict[str, object]:
            raise OSError(f"notify failed for {trade_date}")

        postclose_runner.run_notification = broken_run_notification

        payload = postclose_runner.run_and_write("20260609", unsafe_time)

        self.assertEqual(payload["summary"]["runner_status"], "RUN_OK")
        self.assertEqual(payload["summary"]["notification_delivery_state"], "send_failed")
        self.assertEqual(payload["notification"]["failure_reason"], "notification_exception")
        self.assertTrue(Path(payload["written_paths"]["dated"]).exists())
        self.assertTrue(Path(payload["written_paths"]["log"]).exists())


class TestTataHighConvictionFangtangNotify(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_run_artifact(self) -> None:
        write_json(
            self.tmp.track_path / "high_conviction_daily_run_20260609.json",
            {
                "schema_version": "tata_high_conviction_postclose_runner_v1",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "production_push_changed": False,
                "trading_instruction_generated": False,
                "summary": {
                    "runner_status": "RUN_OK",
                    "acceptance_status": "PASS_EMPTY_POOL",
                    "high_conviction_pool_count": 0,
                    "failed_check_count": 0,
                    "prediction_success_claimed": False,
                },
            },
        )
        write_json(
            self.tmp.track_path / "high_conviction_daily_acceptance_20260609.json",
            {
                "schema_version": "tata_high_conviction_daily_acceptance_v1",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "acceptance_status": "PASS_EMPTY_POOL",
                    "failed_check_count": 0,
                    "prediction_success_claimed": False,
                },
            },
        )

    def test_fangtang_notification_dry_run_is_contract_safe(self) -> None:
        self.write_run_artifact()

        payload = fangtang_notify.build_payload("20260609")
        paths = fangtang_notify.write_payload(payload)

        self.assertEqual(payload["notification_delivery_state"], "dry_run_not_sent")
        self.assertEqual(payload["summary"]["runner_status"], "RUN_OK")
        self.assertEqual(payload["summary"]["acceptance_status"], "PASS_EMPTY_POOL")
        self.assertIn("运行状态：运行正常", payload["message"]["body"])
        self.assertIn("验收状态：空池通过", payload["message"]["body"])
        self.assertIn("高置信候选数：0", payload["message"]["body"])
        self.assertNotIn("runner_status:", payload["message"]["body"])
        self.assertNotIn("acceptance_status:", payload["message"]["body"])
        self.assertNotIn("BUY", payload["message"]["body"])
        self.assertNotIn("SELL", payload["message"]["body"])
        self.assertTrue(Path(paths["dated"]).exists())
        contracts.validate_no_trading_payload(payload)

    def test_fangtang_notification_body_includes_pool_preview_with_restriction(self) -> None:
        self.write_run_artifact()
        write_json(
            self.tmp.track_path / "high_conviction_pool_20260609.json",
            {
                "high_conviction_pool": [
                    {"code": "603938", "name": "三孚股份", "conviction_score": 0.7333},
                    {"code": "688256", "name": "寒武纪", "conviction_score": 0.7},
                ],
            },
        )

        payload = fangtang_notify.build_payload("20260609")
        body = payload["message"]["body"]

        self.assertIn("入池（次日只读预告）：", body)
        self.assertIn("603938 三孚股份 信心0.73\n", body)
        self.assertIn("688256 寒武纪 信心0.70（无科创板权限不可买）", body)
        self.assertIn("边界：只读通知，不含交易动作", body)
        contracts.validate_no_trading_payload(payload)

    def test_fangtang_notification_send_uses_injected_notifier(self) -> None:
        self.write_run_artifact()
        calls: list[tuple[str, str]] = []

        def fake_notify(title: str, body: str) -> bool:
            calls.append((title, body))
            return True

        payload = fangtang_notify.build_payload("20260609")
        sent_payload = fangtang_notify.send_notification(payload, fake_notify)

        self.assertEqual(sent_payload["notification_delivery_state"], "sent")
        self.assertEqual(len(calls), 1)
        contracts.validate_no_trading_payload(sent_payload)

    def test_fangtang_notification_send_without_write_is_rejected(self) -> None:
        self.write_run_artifact()

        def fake_notify(title: str, body: str) -> bool:
            raise AssertionError("notifier must not be called without write")

        with self.assertRaises(fangtang_notify.HighConvictionNotificationError):
            fangtang_notify.run_cli_payload("20260609", False, True, fake_notify)

    def test_fangtang_notification_send_success_writes_artifact(self) -> None:
        self.write_run_artifact()
        calls: list[tuple[str, str]] = []

        def fake_notify(title: str, body: str) -> bool:
            calls.append((title, body))
            return True

        payload = fangtang_notify.run_cli_payload("20260609", True, True, fake_notify)

        self.assertEqual(payload["notification_delivery_state"], "sent")
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["input_run_artifact"], "track/high_conviction_daily_run_20260609.json")
        self.assertEqual(payload["input_acceptance_artifact"], "track/high_conviction_daily_acceptance_20260609.json")
        self.assertTrue(Path(payload["written_paths"]["dated"]).exists())
        contracts.validate_no_trading_payload(payload)

    def test_fangtang_notification_send_failure_writes_artifact(self) -> None:
        self.write_run_artifact()

        def fake_notify(title: str, body: str) -> bool:
            return False

        payload = fangtang_notify.run_cli_payload("20260609", True, True, fake_notify)

        self.assertEqual(payload["notification_delivery_state"], "send_failed")
        self.assertTrue(Path(payload["written_paths"]["dated"]).exists())
        contracts.validate_no_trading_payload(payload)


class TestTataDailyBriefFangtangNotify(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_brief_notification_body_includes_pool_preview_with_restriction(self) -> None:
        write_json(
            self.tmp.track_path / "tata_v1" / "tata_daily_brief_20260609.json",
            {
                "schema_version": "tata_daily_brief_v1",
                "trade_date": "20260609",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
                "summary": {
                    "high_conviction_pool_count": 2,
                    "holding_count": 1,
                    "holding_risk_flag_count": 1,
                    "watch_count": 10,
                    "watch_signal_hit_count": 0,
                    "watch_invalidated_count": 0,
                    "new_candidate_count": 1,
                    "prediction_success_claimed": False,
                },
                "high_conviction_pool": [
                    {"code": "603938", "name": "三孚股份", "conviction_score": 0.7333, "tradable_restriction": None},
                    {"code": "688256", "name": "寒武纪", "conviction_score": 0.7, "tradable_restriction": "no_star_market_permission"},
                ],
                "holdings": [
                    {
                        "ts_code": "600000.SH",
                        "name": "浦发银行",
                        "close": 10.5,
                        "pct_chg": -1.2,
                        "gain_pct": 3.4,
                        "risk_flags": ["stale_snapshot"],
                    },
                ],
                "watchlist": [],
                "new_candidates": [
                    {
                        "ts_code": "000001.SZ",
                        "name": "平安银行",
                        "close": 12.0,
                        "pct_chg": 2.1,
                        "signal_families": ["kpl_three_line"],
                    },
                ],
            },
        )

        payload = brief_notify.build_payload("20260609")
        body = payload["message"]["body"]

        self.assertEqual(
            payload["message"]["title"],
            "TATA简报 20260609 池2|持仓1(风险1)|命中0|新候选1",
        )
        self.assertEqual(payload["notification_delivery_state"], "dry_run_not_sent")
        self.assertIn("高置信池（次日只读预告）：", body)
        self.assertIn("603938 三孚股份 信心0.73\n", body)
        self.assertIn("688256 寒武纪 信心0.70（无科创板权限不可买）", body)
        self.assertIn("600000.SH 浦发银行 收10.50 日-1.20% 浮3.40% [stale_snapshot]", body)
        self.assertIn("今日无信号命中/状态变化", body)
        self.assertIn("000001.SZ 平安银行 收12.00 日2.10% 家族:kpl_three_line", body)
        self.assertIn("边界：只读简报，仅供人工决策，不含交易动作", body)
        contracts.validate_no_trading_payload(payload)


class TestTataDailyBrief(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = HighConvictionTempBase()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_daily_csv(self, trade_date: str) -> None:
        csv_path = self.tmp.daily_cache_path / trade_date / "daily.csv"
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        csv_path.write_text(
            "\n".join(
                [
                    "ts_code,open,high,low,close,pct_chg",
                    "600000.SH,10.0,10.5,9.9,10.2,1.0",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    def test_holding_row_uses_trade_day_snapshot_age(self) -> None:
        for trade_date in ("20260602", "20260603", "20260604", "20260605", "20260608"):
            self.write_daily_csv(trade_date)

        row = daily_brief.holding_row(
            {
                "ts_code": "600000.SH",
                "name": "甲",
                "quantity": 100,
                "cost_price": 10.0,
                "source_trade_date": "20260602",
            },
            {"close": 10.2, "pct_chg": 1.0},
            [],
            None,
            "20260608",
        )

        self.assertEqual(row["snapshot_age_trade_days"], 4)
        self.assertEqual(row["snapshot_age_text"], "券商快照过期 4 交易日")
        self.assertTrue(row["snapshot_warning"])
        self.assertIn("snapshot_stale_4td", row["risk_flags"])

    def test_render_markdown_adds_snapshot_warning_line(self) -> None:
        markdown = daily_brief.render_markdown(
            {
                "trade_date": "20260608",
                "holdings": [
                    {
                        "ts_code": "600000.SH",
                        "name": "甲",
                        "snapshot_date": "20260602",
                        "snapshot_age_trade_days": 4,
                        "snapshot_age_text": "券商快照过期 4 交易日",
                        "snapshot_warning": True,
                        "close": 10.2,
                        "pct_chg": 1.0,
                        "gain_pct": 2.0,
                        "to_stop_pct": None,
                        "to_target_pct": None,
                        "risk_flags": ["snapshot_stale_4td"],
                        "board_hits": [],
                        "signal_families": [],
                    }
                ],
                "watchlist": [],
                "new_candidates": [],
                "summary": {
                    "holding_count": 1,
                    "holding_risk_flag_count": 1,
                    "watch_count": 0,
                    "watch_invalidated_count": 0,
                    "watch_signal_hit_count": 0,
                    "new_candidate_count": 0,
                    "prediction_success_claimed": False,
                },
            }
        )

        self.assertIn("警示：券商快照过期超过 3 个交易日：600000.SH(4交易日)", markdown)
        self.assertIn("| 代码 | 名称 | 快照日 | 快照状态 | 收盘 |", markdown)
        self.assertIn("券商快照过期 4 交易日", markdown)


if __name__ == "__main__":
    unittest.main(verbosity=2)
