#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for Data Harbor market-intel sidecar integration."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_data_harbor_market_intel as market_intel


class DataHarborMarketIntelTest(unittest.TestCase):
    def test_build_review_highlights_prioritizes_flow_news_and_kline(self) -> None:
        news_digest: market_intel.NewsDigest = {
            "policy": ["政策利好A"],
            "finance": [],
            "global_market": [],
            "stock_specific": [],
        }
        concept_rows: list[market_intel.BlockFlowRow] = [
            {"name": "零售", "pct": 3.2, "main_net": 12.0, "leader": "中央商场"}
        ]
        industry_rows: list[market_intel.BlockFlowRow] = [
            {"name": "电力", "pct": 2.1, "main_net": 21.0, "leader": "晋控电力"}
        ]
        northbound = {"net_buy": 35.5, "hs300_pct": -0.8}
        kline_rows: list[market_intel.KlineDigest] = [
            {
                "ts_code": "000001.SZ",
                "name": "示例股",
                "bars": 12,
                "latest_close": 10.0,
                "session_return_pct": 2.1,
                "late_return_pct": 1.7,
                "late_amount_total": 123456.0,
                "trend": "late_acceleration",
                "summary": "示例股 000001.SZ 日内+2.10% 尾段+1.70% 近三段成交额123456 trend=late_acceleration",
            }
        ]

        highlights = market_intel.build_review_highlights(
            news_digest,
            concept_rows,
            industry_rows,
            northbound,
            kline_rows,
        )

        self.assertEqual("政策催化: 政策利好A", highlights[0])
        self.assertIn("概念资金: 零售", highlights[1])
        self.assertIn("行业资金: 电力", highlights[2])
        self.assertIn("北向资金: 当日净买额35.50", highlights[3])
        self.assertIn("尾盘结构: 示例股 000001.SZ", highlights[4])

    def test_summarize_kline_detects_late_acceleration(self) -> None:
        bars: list[dict[str, Any]] = [
            {"close": 10.0, "amount": 1000.0},
            {"close": 10.2, "amount": 1100.0},
            {"close": 10.4, "amount": 1200.0},
            {"close": 10.6, "amount": 1300.0},
            {"close": 10.8, "amount": 1400.0},
        ]
        digest = market_intel.summarize_kline("000001.SZ", "示例股", bars)
        self.assertIsNotNone(digest)
        assert digest is not None
        self.assertEqual("late_acceleration", digest["trend"])
        self.assertGreater(digest["late_return_pct"], 1.5)

    def test_summarize_holder_count_uses_latest_row(self) -> None:
        rows = market_intel.summarize_holder_count(
            {
                "002251": [
                    {"变动期间": "2019.10.15-2019.10.15", "变动股东": "A"},
                    {"变动期间": "2026.05.20-2026.05.20", "变动股东": "B"},
                ]
            }
        )
        self.assertEqual(rows[0]["latest_event"], "2026.05.20-2026.05.20")
        self.assertEqual(rows[0]["holder"], "B")

    def test_summarize_dragon_tiger_accepts_amount_fields(self) -> None:
        rows = market_intel.summarize_dragon_tiger(
            [
                {
                    "代码": "90",
                    "名称": "天健集团",
                    "买入金额": 12345,
                    "卖出金额": 2345,
                    "净买额": 10000,
                    "上榜原因": "日涨幅偏离值达7%",
                }
            ]
        )
        self.assertEqual(rows[0]["ts_code"], "000090.SZ")
        self.assertEqual(rows[0]["buy_amount"], 12345.0)
        self.assertEqual(rows[0]["sell_amount"], 2345.0)
        self.assertEqual(rows[0]["net_amount"], 10000.0)

    def test_summarize_dragon_tiger_orders_by_net_amount(self) -> None:
        rows = market_intel.summarize_dragon_tiger(
            [
                {"代码": "000151", "名称": "中成股份", "龙虎榜净买额": 16823900.0},
                {"代码": "000090", "名称": "天健集团", "龙虎榜净买额": 85534641.02},
            ]
        )
        self.assertEqual(rows[0]["name"], "天健集团")
        self.assertEqual(rows[1]["name"], "中成股份")

    def test_summarize_northbound_drops_stale_trade_date(self) -> None:
        result = market_intel.summarize_northbound(
            [{"日期": "2024-08-16", "当日成交净买额": -67.75, "沪深300-涨跌幅": 0.07}],
            "20260529",
        )
        self.assertEqual(result, {})

    def test_summarize_northbound_keeps_t1_trade_date(self) -> None:
        result = market_intel.summarize_northbound(
            [{"日期": "2026-05-28", "当日成交净买额": 12.5, "沪深300-涨跌幅": 0.18}],
            "20260529",
        )
        self.assertEqual(result["trade_date"], "2026-05-28")
        self.assertEqual(result["lag_days"], 1)

    def test_block_flow_rows_parse_pct_text(self) -> None:
        rows = market_intel.block_flow_rows(
            [{"行业": "零售", "涨跌幅": "+1.23%", "主力净流入-净额": 12.0, "领涨股": "东百集团"}]
        )
        self.assertEqual(rows[0]["pct"], 1.23)

    def test_block_flow_rows_accept_industry_pct_field(self) -> None:
        rows = market_intel.block_flow_rows(
            [{"行业": "免税店", "行业-涨跌幅": 2.4, "净额": 12.17, "领涨股": "东百集团"}]
        )
        self.assertEqual(rows[0]["pct"], 2.4)

    def test_summarize_kline_drops_zero_signal_rows(self) -> None:
        bars: list[dict[str, Any]] = [
            {"close": 4.88, "amount": 0.0},
            {"close": 4.88, "amount": 0.0},
            {"close": 4.88, "amount": 0.0},
            {"close": 4.88, "amount": 0.0},
        ]
        digest = market_intel.summarize_kline("002251.SZ", "步步高", bars)
        self.assertIsNone(digest)

    def test_selected_key_stocks_limits_per_sector(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            track = base / "track"
            track.mkdir()
            (track / "kpl_post_review_20260529.json").write_text(
                json.dumps({"compiled_at": "2026-05-29T19:30:00", "sectors": [{"name": "零售"}, {"name": "电力"}]}, ensure_ascii=False),
                encoding="utf-8",
            )

            original_base = market_intel.BASE_PATH
            original_track = market_intel.TRACK_PATH
            original_top = market_intel.top_sectors
            original_perf = market_intel.limitup_perf_rows
            try:
                market_intel.BASE_PATH = base
                market_intel.TRACK_PATH = track
                market_intel.top_sectors = lambda artifact, date_key: [  # type: ignore[assignment]
                    {"name": "零售"},
                    {"name": "电力"},
                ]
                market_intel.limitup_perf_rows = lambda date_key: [  # type: ignore[assignment]
                    {"code": "002251", "name": "A", "primary_sector": "零售", "concepts": "", "turnover_rate": 10.0, "board_text": "4板", "pct_chg": 9.9},
                    {"code": "600693", "name": "B", "primary_sector": "零售", "concepts": "", "turnover_rate": 9.0, "board_text": "3板", "pct_chg": 9.8},
                    {"code": "600857", "name": "C", "primary_sector": "零售", "concepts": "", "turnover_rate": 8.0, "board_text": "2板", "pct_chg": 9.7},
                    {"code": "600744", "name": "D", "primary_sector": "电力", "concepts": "", "turnover_rate": 7.0, "board_text": "2板", "pct_chg": 9.6},
                ]
                stocks, status = market_intel.selected_key_stocks("20260529")
            finally:
                market_intel.BASE_PATH = original_base
                market_intel.TRACK_PATH = original_track
                market_intel.top_sectors = original_top  # type: ignore[assignment]
                market_intel.limitup_perf_rows = original_perf  # type: ignore[assignment]

        self.assertTrue(status["ready"])
        retail_names = [row["name"] for row in stocks if row["sector_name"] == "零售"]
        self.assertEqual(retail_names, ["A", "B"])
        self.assertEqual(len(stocks), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
