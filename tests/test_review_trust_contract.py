from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import yoga_data_harbor_midday_review as midday_review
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
from yoga_data_harbor_daily_review import LoadedArtifact


def make_loaded(label: str, path: Path, data: dict) -> LoadedArtifact:
    return LoadedArtifact(
        label=label,
        path=path,
        exists=True,
        data=data,
        text=None,
        generated_at="2026-05-26T11:30:00",
    )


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
        with self.assertRaises(ValueError):
            assert_review_input_allowed("track/sector_auction_20260526.json", "sector_auction")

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

    def test_position_truth_aggregation_uses_historical_statements(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track"
            intel = root / "intel"
            track.mkdir()
            intel.mkdir()
            (track / "manual_execution_truth_20260520.jsonl").write_text(
                json.dumps(
                    {
                        "trade_date": "20260520",
                        "ts_code": "000001.SZ",
                        "name": "测试股",
                        "manual_execution_truth": {
                            "filled": True,
                            "signed_quantity": 100,
                            "fill_price": 10.0,
                            "fill_time": "2026-05-20 10:00:00",
                            "broker_sequence": "1",
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (track / "manual_execution_truth_20260525.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "trade_date": "20260525",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": 50,
                                    "fill_price": 12.0,
                                    "fill_time": "2026-05-25 09:35:00",
                                    "broker_sequence": "2",
                                },
                            },
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            {
                                "trade_date": "20260525",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": -30,
                                    "fill_price": 13.0,
                                    "fill_time": "2026-05-25 14:00:00",
                                    "broker_sequence": "3",
                                },
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (intel / "brief_20260525.json").write_text(
                json.dumps({"tactics": {"position_tactics": {}}, "rich_analysis": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            old_track = midday_review.TRACK_PATH
            old_cwd = Path.cwd()
            try:
                midday_review.TRACK_PATH = track
                os.chdir(root)
                context = midday_review.MiddayContext(
                    date_key="20260526",
                    generated_at="2026-05-26T11:35:00",
                    data_port_summary=make_loaded("summary", track / "summary.json", {}),
                    tushare_port=make_loaded("tushare", track / "tushare.json", {"daily_bars": []}),
                    kpl_http_port=make_loaded("kpl", track / "kpl.json", {}),
                )
                section = midday_review.build_user_confirmed_position_section(context)
            finally:
                os.chdir(old_cwd)
                midday_review.TRACK_PATH = old_track
            self.assertTrue(section["enabled"])
            self.assertEqual(section["items"][0]["quantity"], 120)
            self.assertEqual(section["items"][0]["recent_weighted_buy_price"], 10.667)
            self.assertEqual(len(section["source_paths"]), 2)

    def test_position_truth_clamps_negative_lot_before_new_buys(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track"
            intel = root / "intel"
            track.mkdir()
            intel.mkdir()
            (track / "manual_execution_truth_20260525.jsonl").write_text(
                json.dumps(
                    {
                        "trade_date": "20260525",
                        "ts_code": "000001.SZ",
                        "name": "测试股",
                        "manual_execution_truth": {
                            "filled": True,
                            "signed_quantity": -1500,
                            "fill_price": 10.0,
                            "fill_time": "2026-05-25 09:30:00",
                            "broker_sequence": "1",
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (track / "manual_execution_truth_20260526.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "trade_date": "20260526",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": 1000,
                                    "fill_price": 20.42,
                                    "fill_time": "2026-05-26 09:59:15",
                                    "broker_sequence": "2",
                                },
                            },
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            {
                                "trade_date": "20260526",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": 1000,
                                    "fill_price": 20.14,
                                    "fill_time": "2026-05-26 13:59:02",
                                    "broker_sequence": "3",
                                },
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (intel / "brief_20260526.json").write_text(
                json.dumps({"tactics": {"position_tactics": {}}, "rich_analysis": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            old_track = midday_review.TRACK_PATH
            old_cwd = Path.cwd()
            try:
                midday_review.TRACK_PATH = track
                os.chdir(root)
                context = midday_review.MiddayContext(
                    date_key="20260527",
                    generated_at="2026-05-27T11:35:00",
                    data_port_summary=make_loaded("summary", track / "summary.json", {}),
                    tushare_port=make_loaded("tushare", track / "tushare.json", {"daily_bars": []}),
                    kpl_http_port=make_loaded("kpl", track / "kpl.json", {}),
                )
                section = midday_review.build_user_confirmed_position_section(context)
            finally:
                os.chdir(old_cwd)
                midday_review.TRACK_PATH = old_track
            self.assertTrue(section["enabled"])
            self.assertEqual(section["items"][0]["quantity"], 2000)
            self.assertEqual(section["items"][0]["recent_weighted_buy_price"], 20.28)
            self.assertEqual(section["ledger_anomalies"][0]["policy"], "clamped_to_zero_no_short_position_assumed")

    def test_position_truth_resets_recent_buy_price_after_flattening(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track"
            intel = root / "intel"
            track.mkdir()
            intel.mkdir()
            (track / "manual_execution_truth_20260525.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "trade_date": "20260525",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": 1000,
                                    "fill_price": 30.0,
                                    "fill_time": "2026-05-25 09:30:00",
                                    "broker_sequence": "1",
                                },
                            },
                            ensure_ascii=False,
                        ),
                        json.dumps(
                            {
                                "trade_date": "20260525",
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "manual_execution_truth": {
                                    "filled": True,
                                    "signed_quantity": -1000,
                                    "fill_price": 31.0,
                                    "fill_time": "2026-05-25 14:30:00",
                                    "broker_sequence": "2",
                                },
                            },
                            ensure_ascii=False,
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (track / "manual_execution_truth_20260526.jsonl").write_text(
                json.dumps(
                    {
                        "trade_date": "20260526",
                        "ts_code": "000001.SZ",
                        "name": "测试股",
                        "manual_execution_truth": {
                            "filled": True,
                            "signed_quantity": 1000,
                            "fill_price": 20.0,
                            "fill_time": "2026-05-26 09:30:00",
                            "broker_sequence": "3",
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (intel / "brief_20260526.json").write_text(
                json.dumps({"tactics": {"position_tactics": {}}, "rich_analysis": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            old_track = midday_review.TRACK_PATH
            old_cwd = Path.cwd()
            try:
                midday_review.TRACK_PATH = track
                os.chdir(root)
                context = midday_review.MiddayContext(
                    date_key="20260527",
                    generated_at="2026-05-27T11:35:00",
                    data_port_summary=make_loaded("summary", track / "summary.json", {}),
                    tushare_port=make_loaded("tushare", track / "tushare.json", {"daily_bars": []}),
                    kpl_http_port=make_loaded("kpl", track / "kpl.json", {}),
                )
                section = midday_review.build_user_confirmed_position_section(context)
            finally:
                os.chdir(old_cwd)
                midday_review.TRACK_PATH = old_track
            self.assertEqual(section["items"][0]["quantity"], 1000)
            self.assertEqual(section["items"][0]["recent_weighted_buy_price"], 20.0)

    def test_position_snapshot_overrides_reconstructed_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track"
            intel = root / "intel"
            track.mkdir()
            intel.mkdir()
            (track / "manual_execution_truth_20260526.jsonl").write_text(
                json.dumps(
                    {
                        "trade_date": "20260526",
                        "ts_code": "000001.SZ",
                        "name": "测试股",
                        "manual_execution_truth": {
                            "filled": True,
                            "signed_quantity": 100,
                            "fill_price": 10.0,
                            "fill_time": "2026-05-26 09:30:00",
                            "broker_sequence": "1",
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (track / "manual_position_snapshot_20260526.json").write_text(
                json.dumps(
                    {
                        "snapshot_date": "20260526",
                        "source": "broker_position_screenshot",
                        "read_only": True,
                        "trading_chain_connected": False,
                        "positions_json_updated": False,
                        "positions": [
                            {
                                "ts_code": "000001.SZ",
                                "name": "测试股",
                                "quantity": 300,
                                "cost_price": 12.34,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (intel / "brief_20260526.json").write_text(
                json.dumps({"tactics": {"position_tactics": {}}, "rich_analysis": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            old_track = midday_review.TRACK_PATH
            old_cwd = Path.cwd()
            try:
                midday_review.TRACK_PATH = track
                os.chdir(root)
                context = midday_review.MiddayContext(
                    date_key="20260527",
                    generated_at="2026-05-27T11:35:00",
                    data_port_summary=make_loaded("summary", track / "summary.json", {}),
                    tushare_port=make_loaded("tushare", track / "tushare.json", {"daily_bars": []}),
                    kpl_http_port=make_loaded("kpl", track / "kpl.json", {}),
                )
                section = midday_review.build_user_confirmed_position_section(context)
            finally:
                os.chdir(old_cwd)
                midday_review.TRACK_PATH = old_track
            self.assertEqual(section["items"][0]["quantity"], 300)
            self.assertEqual(section["items"][0]["recent_weighted_buy_price"], 12.34)
            self.assertEqual(section["items"][0]["price_label"], "快照成本")
            self.assertIn("manual_position_snapshot", section["source_path"])

    def test_brief_supporting_context_does_not_promote_position_fact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            track = root / "track"
            intel = root / "intel"
            track.mkdir()
            intel.mkdir()
            (intel / "brief_20260525.json").write_text(
                json.dumps(
                    {
                        "tactics": {
                            "position_tactics": {
                                "000001.SZ": {
                                    "stock_name": "测试股",
                                    "wyckoff_phase": "Phase D",
                                    "support": "10.00",
                                    "resistance": "12.00",
                                    "action": "SHOULD_NOT_APPEAR",
                                    "target": "99.00",
                                    "entry_zone": "11.00",
                                }
                            }
                        },
                        "rich_analysis": {},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            old_track = midday_review.TRACK_PATH
            old_cwd = Path.cwd()
            try:
                midday_review.TRACK_PATH = track
                os.chdir(root)
                context = midday_review.MiddayContext(
                    date_key="20260526",
                    generated_at="2026-05-26T11:35:00",
                    data_port_summary=make_loaded("summary", track / "summary.json", {}),
                    tushare_port=make_loaded("tushare", track / "tushare.json", {"daily_bars": []}),
                    kpl_http_port=make_loaded("kpl", track / "kpl.json", {}),
                )
                section = midday_review.build_user_confirmed_position_section(context)
                scripts = midday_review.load_user_position_scripts("20260526")
            finally:
                os.chdir(old_cwd)
                midday_review.TRACK_PATH = old_track
            self.assertFalse(section["enabled"])
            self.assertEqual(section["supporting_trust_level"], ReviewTrustLevel.L_CANDIDATE.value)
            self.assertNotIn("SHOULD_NOT_APPEAR", scripts["000001.SZ"]["note"])
            self.assertNotIn("99.00", scripts["000001.SZ"]["note"])
            self.assertNotIn("11.00", scripts["000001.SZ"]["note"])

    def test_holding_windows_minute_missing_still_reports_confirmed_position(self) -> None:
        context = midday_review.MiddayContext(
            date_key="20260526",
            generated_at="2026-05-26T11:35:00",
            data_port_summary=make_loaded("summary", Path("summary.json"), {}),
            tushare_port=make_loaded("tushare", Path("tushare.json"), {"daily_bars": []}),
            kpl_http_port=make_loaded("kpl", Path("kpl.json"), {}),
        )
        section = {
            "enabled": True,
            "items": [
                {
                    "code": "000001.SZ",
                    "name": "测试股",
                    "quantity": 100,
                    "recent_weighted_buy_price": 10.0,
                    "source_path": "track/manual_execution_truth_20260525.jsonl",
                    "source_trade_date": "20260525",
                    "script_covered": True,
                    "script_source_path": "intel/brief_20260525.json",
                    "script_note": "Phase D",
                }
            ],
        }
        holding_windows, _ = midday_review.build_tracked_windows(context, midday_review.load_extras("20260526"), section)
        text = midday_review.format_tracked_window(holding_windows[0])
        self.assertIn("分钟样本未覆盖", text)
        self.assertIn("确认数量=`100`", text)
        self.assertNotIn("暂无可用持仓分钟样本", text)


if __name__ == "__main__":
    unittest.main()
