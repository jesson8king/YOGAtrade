#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧪 test_overnight_news_guardrails.py — 隔夜新闻防污染回归测试
============================================================
目标:
  1. 泛政治标题不能误打成 global_market
  2. AI 摘要脏输出不能落盘
  3. 外盘摘要不能把分化行情写成“平盘”
  4. 大宗下跌不能误推成利好叙事

运行方式:
  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
  python3 -m pytest tests/test_overnight_news_guardrails.py -v
============================================================
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

THIS_DIR = Path(__file__).parent
ROOT = THIS_DIR.parent
sys.path.insert(0, str(ROOT))


class TestNewsCategorizationGuardrails(unittest.TestCase):
    def test_geopolitical_noise_stays_finance_news(self):
        from jaeger_news_multi_source import smart_categorize

        item = {
            "title": "特朗普在肯塔基州第六选区支持拉尔夫·阿尔瓦拉多",
            "content": "政治表态新闻，无明确市场联动信息。",
        }
        self.assertEqual(smart_categorize(item), "finance_news")

    def test_geopolitical_with_market_linkage_becomes_global_market(self):
        from jaeger_news_multi_source import smart_categorize

        item = {
            "title": "特朗普称将扩大对伊朗制裁，WTI原油与美股期货同步波动",
            "content": "霍尔木兹航运风险升温，市场担忧能源冲击。",
        }
        self.assertEqual(smart_categorize(item), "global_market")


class TestOvernightSummaryGuardrails(unittest.TestCase):
    def test_split_us_market_summary_is_not_flat(self):
        from jaeger_overnight_news import _build_global_summary

        global_idx = [
            {"title": "道琼斯(美股) -0.31%", "market": "美股", "index_code": "DJI", "pct_chg": -0.31},
            {"title": "纳斯达克(美股) +0.89%", "market": "美股", "index_code": "IXIC", "pct_chg": 0.89},
            {"title": "标普500(美股) +0.29%", "market": "美股", "index_code": "SPX", "pct_chg": 0.29},
            {"title": "恒生指数(港股) -1.28%", "market": "港股", "index_code": "HSI", "pct_chg": -1.28},
        ]
        commodities = [
            {"title": "WTI原油 -2.45%", "pct_chg": -2.45},
            {"title": "纽约铜 -1.06%", "pct_chg": -1.06},
        ]

        summary = _build_global_summary(global_idx, commodities)
        self.assertIn("美股分化", summary)
        self.assertIn("道琼斯-0.31%", summary)
        self.assertIn("纳斯达克+0.89%", summary)
        self.assertNotIn("美股平盘", summary)

    def test_filter_news_for_ai_drops_generic_noise(self):
        from jaeger_overnight_news import _filter_news_for_ai

        filtered = _filter_news_for_ai([
            {
                "category": "finance_news",
                "title": "特朗普在肯塔基州第六选区支持拉尔夫·阿尔瓦拉多",
                "content": "政治表态，无市场关联。",
                "_resonance_score": 0,
            },
            {
                "category": "finance_news",
                "title": "美国4月PMI低于预期，美债收益率回落",
                "content": "美元走弱，市场重估降息预期。",
                "_resonance_score": 0,
            },
        ])

        self.assertEqual(len(filtered), 1)
        self.assertIn("PMI", filtered[0]["title"])

    def test_sanitize_ai_summary_blocks_action_and_probability_output(self):
        from jaeger_overnight_news import _sanitize_ai_summary

        bad = """【诊断】
1. 美股上涨
【行动】
建议减仓
【概率预测】
成功率80%"""
        good = "市场主线聚焦AI芯片；外盘美股分化、纳指偏强；商品铜价走弱；A股映射关注半导体与算力。"

        self.assertEqual(_sanitize_ai_summary(bad), "")
        self.assertEqual(_sanitize_ai_summary(good), good)

    def test_sanitize_ai_summary_blocks_generic_iran_empty_talk(self):
        from jaeger_overnight_news import _sanitize_ai_summary

        bad = "今晚/隔夜市场要闻：美国总统特朗普与伊朗官员进行了通话。这些 news 对A股特定板块的行业事件可能产生影响，特别是与伊朗相关的公司和行业。"
        self.assertEqual(_sanitize_ai_summary(bad), "")

    def test_sanitize_ai_summary_blocks_broadcast_style_and_truncated_tail(self):
        from jaeger_overnight_news import _sanitize_ai_summary

        bad = "美伊局势持续紧张，标普再创新高，原油价格波动，AI领域持续火热，伯克希尔股东大会召开。这些因素可能对A股中的军工、科技及AI"
        self.assertEqual(_sanitize_ai_summary(bad), "")

    def test_sanitize_ai_summary_requires_compact_segmented_trade_style(self):
        from jaeger_overnight_news import _sanitize_ai_summary

        good = "市场主线聚焦AI芯片与军工链；外盘美股分化、纳指偏强；商品原油回落、铜价偏弱；A股映射关注半导体、军工与算力。"
        self.assertEqual(_sanitize_ai_summary(good), good)


class TestNewsPredictionGuardrails(unittest.TestCase):
    def test_commodity_drop_does_not_generate_bullish_sector_prediction(self):
        from jaeger_news_predictor import _rule_based_prediction

        news = [
            {"category": "commodity", "title": "WTI原油 -2.45%", "pct_chg": -2.45},
            {"category": "commodity", "title": "纽约铜 -1.06%", "pct_chg": -1.06},
        ]
        predictions = _rule_based_prediction(news, "美股分化；大宗走弱")

        sectors = [sector for p in predictions for sector in p.get("sectors", [])]
        self.assertNotIn("石油", sectors)
        self.assertNotIn("化工", sectors)
        self.assertNotIn("有色金属", sectors)

    def test_commodity_rally_can_generate_directional_prediction(self):
        from jaeger_news_predictor import _rule_based_prediction

        news = [
            {"category": "commodity", "title": "WTI原油 +2.60%", "pct_chg": 2.60},
            {"category": "commodity", "title": "布伦特原油 +2.10%", "pct_chg": 2.10},
        ]
        predictions = _rule_based_prediction(news, "原油显著走强")

        narratives = [p.get("narrative", "") for p in predictions]
        sectors = [sector for p in predictions for sector in p.get("sectors", [])]
        self.assertTrue(any("原油上行" in text for text in narratives))
        self.assertIn("石油", sectors)

    def test_resonance_filters_out_political_and_negative_commodity_keywords(self):
        from jaeger_news_predictor import _resolve_resonance_sectors

        self.assertEqual(_resolve_resonance_sectors("伊朗", []), [])
        self.assertEqual(
            _resolve_resonance_sectors("原油", [
                {"category": "commodity", "title": "WTI原油 -2.45%", "pct_chg": -2.45},
                {"category": "commodity", "title": "布伦特原油 -1.09%", "pct_chg": -1.09},
            ]),
            [],
        )

    def test_global_mood_uses_pct_not_title_keywords(self):
        from jaeger_news_predictor import _assess_global_mood

        news = [
            {"category": "global_market", "title": "道琼斯(美股) -0.80%", "pct_chg": -0.80, "impact": ""},
            {"category": "global_market", "title": "纳斯达克(美股) -0.70%", "pct_chg": -0.70, "impact": ""},
            {"category": "commodity", "title": "WTI原油 -2.45%", "pct_chg": -2.45},
            {"category": "commodity", "title": "纽约铜 -1.06%", "pct_chg": -1.06},
        ]
        self.assertEqual(_assess_global_mood(news), "bearish")

    def test_extract_ai_prediction_items_supports_json_object_wrapper(self):
        from jaeger_news_predictor import _extract_ai_prediction_items

        raw = """
        {
          "predictions": [
            {
              "narrative": "国产AI芯片龙头集体迎来业绩兑现",
              "confidence": 9,
              "sectors": ["科技", "半导体"],
              "direction": "bullish",
              "catalysts": ["国产AI芯片龙头集体迎来业绩兑现"],
              "stock_hints": []
            }
          ]
        }
        """
        items = _extract_ai_prediction_items(raw)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["direction"], "bullish")

    def test_normalize_ai_prediction_item_rejects_low_quality_shape(self):
        from jaeger_news_predictor import _normalize_ai_prediction_item

        item = {
            "narrative": "AI芯片制造商Cerebras的IPO目标融资40亿美元",
            "confidence": 1,
            "sectors": "半导体",
            "direction": "bullish",
            "catalysts": "Cerebras IPO",
            "stock_hints": "AI芯片龙头",
        }
        normalized = _normalize_ai_prediction_item(item)
        self.assertEqual(normalized["sectors"], ["半导体"])
        self.assertEqual(normalized["confidence"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
