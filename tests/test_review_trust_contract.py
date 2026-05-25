from __future__ import annotations

import unittest
from pathlib import Path

from yoga_review_trust import (
    REVIEW_CANDIDATE_SAMPLE_ROLES,
    REVIEW_TRUTH_SAMPLE_ROLES,
    ReviewTrustLevel,
    assert_review_input_allowed,
    assert_review_output_allowed,
    lowest_trust_level,
    review_schema_guard_pass,
    scan_forbidden_review_output,
    trusted_source_from_artifact,
)
from yoga_data_harbor_daily_review import mark_samples_post_close_evaluation


class ReviewTrustContractTest(unittest.TestCase):
    def test_lowest_trust_level_wins(self) -> None:
        result = lowest_trust_level(
            [
                ReviewTrustLevel.L_TRUTH,
                ReviewTrustLevel.L_MARKET_AGG,
                ReviewTrustLevel.L_SHADOW,
            ]
        )
        self.assertEqual(result, ReviewTrustLevel.L_SHADOW)

    def test_source_requires_data_cutoff(self) -> None:
        with self.assertRaises(ValueError):
            trusted_source_from_artifact(
                "kpl_http.market",
                ReviewTrustLevel.L_MARKET_AGG,
                "",
                "2026-05-25T11:30:00+08:00",
                Path("track/kpl_http_data_port_20260525.json"),
                {"summary": {}},
                "ok",
            )

    def test_forbidden_output_scan_blocks_trade_phrasing(self) -> None:
        hits = scan_forbidden_review_output("sell、Order、T＋０ 与 轻仓 都只是测试禁词。")
        self.assertIn("SELL", hits)
        self.assertIn("order", hits)
        self.assertIn("T+0", hits)
        self.assertIn("轻仓", hits)
        with self.assertRaises(ValueError):
            assert_review_output_allowed("建议卖出")

    def test_neutral_manual_review_text_passes(self) -> None:
        assert_review_output_allowed("候选池非持仓、非确认观察，禁止据此交易。")

    def test_forbidden_input_path_blocks_reads(self) -> None:
        with self.assertRaises(ValueError):
            assert_review_input_allowed("track/positions.json", "positions")

    def test_review_schema_guard_requires_v2_keys(self) -> None:
        self.assertFalse(review_schema_guard_pass({"schema_version": "review.v2.0"}))

    def test_review_schema_guard_rejects_wrong_section_types(self) -> None:
        payload = {
            "schema_version": "review.v2.0",
            "session_type": "midday",
            "generated_at": "2026-05-25T11:35:00+08:00",
            "data_cutoff": "2026-05-25T11:30:00+08:00",
            "replay_mode": "live",
            "trading_day": "2026-05-25",
            "input_sources": [],
            "source_trust_summary": {},
            "gate_decisions": {"push_allowed": False},
            "position_section": 0,
            "watch_section": {"enabled": False},
            "strongest_anchor_section": {},
            "diffusion_targets_section": {},
            "truth_loop_eligibility": {},
            "audit": {},
        }
        self.assertFalse(review_schema_guard_pass(payload))

    def test_review_schema_guard_rejects_nested_bool_strings(self) -> None:
        payload = {
            "schema_version": "review.v2.0",
            "session_type": "midday",
            "generated_at": "2026-05-25T11:35:00+08:00",
            "data_cutoff": "2026-05-25T11:30:00+08:00",
            "replay_mode": "live",
            "trading_day": "2026-05-25",
            "input_sources": [],
            "source_trust_summary": {},
            "gate_decisions": {"push_allowed": False},
            "position_section": {"enabled": False},
            "watch_section": {"enabled": False},
            "strongest_anchor_section": {"enabled": False},
            "diffusion_targets_section": {"enabled": "false"},
            "truth_loop_eligibility": {"eligible": False},
            "audit": {},
        }
        self.assertFalse(review_schema_guard_pass(payload))

    def test_post_close_sample_trust_uses_lowest_source_trust(self) -> None:
        samples = mark_samples_post_close_evaluation(
            [
                {"role": "市场最强锚样本", "name": "truth"},
                {"role": "历史跟踪成功样本", "name": "candidate"},
            ]
        )
        self.assertEqual(samples[0]["trust_level"], "L_TRUTH")
        self.assertEqual(samples[1]["trust_level"], "L_CANDIDATE")
        self.assertFalse(samples[1]["truth_loop_eligible"])

    def test_sample_role_sets_cover_known_review_roles(self) -> None:
        known_roles = {
            "市场最强锚样本",
            "锚候选对比",
            "持续性观察样本",
            "历史跟踪成功样本",
            "历史跟踪失败样本",
            "最值得跟踪样本",
        }
        covered_roles = set(REVIEW_TRUTH_SAMPLE_ROLES) | set(REVIEW_CANDIDATE_SAMPLE_ROLES)
        self.assertTrue(known_roles <= covered_roles)

    def test_unknown_sample_role_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            mark_samples_post_close_evaluation([{"role": "未知角色", "name": "x"}])


if __name__ == "__main__":
    unittest.main()
