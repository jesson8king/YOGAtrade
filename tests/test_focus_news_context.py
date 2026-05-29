#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for focused stock-news evidence sources."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_focus_news_context as focus_news


class FakeFrame:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.empty = len(rows) == 0

    def to_dict(self, orient: str) -> list[dict[str, Any]]:
        if orient != "records":
            raise ValueError(f"unsupported orient: {orient}")
        return self._rows


class FocusNewsContextTest(unittest.TestCase):
    def test_tushare_news_pool_requires_stock_identity_match(self):
        target: focus_news.FocusTarget = {
            "ts_code": "300265.SZ",
            "code6": "300265",
            "name": "通光线缆",
            "sources": ["position"],
            "themes": ["AI"],
        }

        self.assertTrue(focus_news.news_matches_target("通光线缆签订重大合同", "", target))
        self.assertTrue(focus_news.news_matches_target("300265收到问询函", "", target))
        self.assertFalse(focus_news.news_matches_target("AI行业战略合作升温", "", target))

    def test_build_payload_merges_tushare_sources_without_changing_boundary(self):
        original_load_position_targets = focus_news.load_position_targets
        original_relay_post = focus_news.relay_post
        original_safe_tushare_call = focus_news.safe_tushare_call
        target: focus_news.FocusTarget = {
            "ts_code": "300265.SZ",
            "code6": "300265",
            "name": "通光线缆",
            "sources": ["position"],
            "themes": ["通信"],
        }

        def fake_load_position_targets(date_key: str) -> dict[str, focus_news.FocusTarget]:
            self.assertEqual(date_key, "20260524")
            return {target["ts_code"]: target}

        def fake_relay_post(endpoint: str, payload: dict[str, Any], timeout: int, module: str) -> dict[str, Any]:
            self.assertEqual(endpoint, "/api/akshare/news")
            return {"ok": True, "data": {}}

        def fake_safe_tushare_call(func_name: str, **kwargs: Any) -> FakeFrame:
            if func_name == "anns_d":
                self.assertEqual(kwargs["ts_code"], "300265.SZ")
                return FakeFrame([
                    {
                        "ann_date": "20260524",
                        "title": "通光线缆签订重大合同",
                        "url": "https://example.test/ann.pdf",
                    }
                ])
            if func_name == "news":
                return FakeFrame([
                    {
                        "datetime": "2026-05-24 09:30:00",
                        "title": "通光线缆收到监管处罚问询函",
                        "content": "公司公告相关事项。",
                        "src": "财联社",
                    }
                ])
            if func_name == "major_news":
                return FakeFrame([
                    {
                        "datetime": "2026-05-24 10:30:00",
                        "title": "AI行业战略合作升温",
                        "content": "未点名具体上市公司。",
                        "src": "Tushare通讯",
                    }
                ])
            return FakeFrame([])

        try:
            focus_news.load_position_targets = fake_load_position_targets
            focus_news.relay_post = fake_relay_post
            focus_news.safe_tushare_call = fake_safe_tushare_call
            payload = focus_news.build_payload("20260524", "test", 5, 5)
        finally:
            focus_news.load_position_targets = original_load_position_targets
            focus_news.relay_post = original_relay_post
            focus_news.safe_tushare_call = original_safe_tushare_call

        self.assertEqual(payload["target_count"], 1)
        self.assertEqual(payload["news_count"], 2)
        self.assertTrue(payload["runtime_boundary"]["read_only"])
        self.assertFalse(payload["runtime_boundary"]["auto_trade_eligible"])
        self.assertEqual(payload["datasource_status"]["status"], "ok")
        self.assertIn("tushare_anns_d", payload["datasource_status"]["sources"])
        self.assertIn("tushare_news_pool", payload["datasource_status"]["sources"])
        titles = {row["title"] for row in payload["evidences"]}
        self.assertIn("通光线缆签订重大合同", titles)
        self.assertIn("通光线缆收到监管处罚问询函", titles)
        self.assertNotIn("AI行业战略合作升温", titles)
        self.assertEqual(len(payload["risk_review"]), 1)

    def test_module_targets_merge_three_intraday_sources(self):
        targets: dict[str, focus_news.FocusTarget] = {}
        focus_news.add_target(targets, "300265.SZ", "通光线缆", "gemini_scenario_forecast", "B")
        focus_news.add_target(targets, "300265.SZ", "通光线缆", "intraday_watch_diagnostic", "burst")
        focus_news.add_target(targets, "601678.SH", "滨化股份", "intraday_urgent_sentinel", "break_stop_loss")

        self.assertEqual(len(targets), 2)
        self.assertIn("gemini_scenario_forecast", targets["300265.SZ"]["sources"])
        self.assertIn("intraday_watch_diagnostic", targets["300265.SZ"]["sources"])
        self.assertIn("intraday_urgent_sentinel", targets["601678.SH"]["sources"])
        self.assertIn("burst", targets["300265.SZ"]["themes"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
