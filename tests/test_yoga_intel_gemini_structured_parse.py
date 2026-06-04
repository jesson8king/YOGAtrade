from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import yoga_intel as intel
import yoga_opening_scenario_validator as validator


GEMINI_STRUCTURED_REPORT = """# 【A股持仓股夜间作战报告】通光线缆 (300265.SZ)

## 1. 外围环境结论
- 环境评级：偏危险
- 操作基调：防守为主

## 2. 个股事实卡
- 收盘价：22.68
- 涨跌幅：8.10%
- 当前量价特征：ATR14 1.84。KPL 盘口大单买入 5.38 亿，大单卖出 -4.43 亿。

## 3. 交易类型分层
- 当前更像：题材票候选

## 4. 多周期交叉验证
- 60min：4 根 K 线震荡走强。

## 5. 威科夫结构判断
- 当前主判断：**结构不清，等待确认**
- 当前阶段：无法强行收敛至特定 Phase，按规则判定为等待确认。
- 备选判断：**潜在的再派发结构（Phase C 诱多阶段候选）**
- 核心结构区间：19.90 - 26.71

## 6. 情绪、筹码、时间三要素
- 情绪：市场处于冰点环境。

## 7. 主力行为推演
- 主推演：综合人利用早盘拉高吸引跟风盘，但高位遭遇真实供应压制，属于区间内震荡诱多行为。

## 8. 次日三套剧本
### A 剧本：最强走势
- 触发条件：早盘高开并在前 30 分钟内放量站稳 23.50 压力区。
- 对应动作：已有持仓转为动态止盈观察，严禁加仓。

### B 剧本：中性走势
- 触发条件：平开或微幅低开，价格在 21.77 - 23.20 之间窄幅拉锯。

### C 剧本：失败走势
- 触发条件：放量击穿 22.34 或日线收盘跌破 21.30。
- 对应动作：持仓全面转入防守退出程序。

## 9. 持仓应对
- 当前持仓状态：6100 股（可用 6100 股），成本 20.707。
- 关键观察价位：22.34
- 关键防守价位：21.30
- 若低开应对：开在 22.34 之下则在开盘前 15 分钟的反抽中优先减仓一半。
- 若跌破防守位应对：一旦日线收盘确认跌破 21.30，持仓必须无条件退出。

## 10. 交易决策
- 当前最佳操作方向：观望 / 等待确认并保护现有利润
- 推荐方式：动态止盈
- 目标位 1：23.89
- 目标位 2：25.57

## 11. 反证与失效条件
- 若出现放量击穿 22.34 且分时无法在一阶段收回，则主判断失效。

## 12. 明日绝对不能做的动作
- 绝对不能因为早盘冲高拉升就盲目进行加仓。

## 13. 最终执行摘要
- 今晚结论一句话：偏危险环境下属于高换手无主线反弹，已有浮盈持仓必须全面进入保护利润的防御状态。
"""

GEMINI_CLEARED_POSITION_REPORT = """# 【A股持仓股夜间作战报告】通光线缆 (300265.SZ)

## 1. 外围环境结论
- 环境评级：偏危险[cite: 5]

## 2. 个股事实卡
- 收盘价：23.71[cite: 5]
- 当前量价特征：ATR14 1.73[cite: 5]。

## 3. 交易类型分层
- 当前更像：情绪高分歧个股[cite: 2, 5]

## 4. 多周期交叉验证
- 60min：缩量拉锯。

## 5. 威科夫结构判断
- 当前主判断：**结构不清，等待确认**[cite: 2]
- 核心结构区间：21.60 - 23.99（单日极值区间）/ 17.20 - 26.71（大波段区间）[cite: 5]
- 当前阶段：区间内剧烈分歧换手期，无法套用标准吸筹阶段[cite: 2]。

## 6. 情绪、筹码、时间三要素
- 情绪：偏危险。

## 7. 主力行为推演
- 主推演：高位对倒派发。

## 8. 次日三套剧本
### A 剧本：最强走势
- 触发条件：早盘竞价大幅高开（溢价超 3%），且直接放量突破前高 23.99。
- 对应动作：由于持仓已在 1 日完成清仓，严禁日内冲动接回。

### B 剧本：中性走势
- 触发条件：个股围绕 1 日均价成本区 22.96 - 23.71 之间反复震荡拉锯。

### C 剧本：失败走势
- 触发条件：竞价直接低开在今日 60min 收盘起点 23.05 之下，或平开后放量下击。
- 对应动作：坚决不入场抄底。

## 9. 持仓应对
- 当前持仓状态：**0股（已于今日不同时间点分批清仓，可用0股）**[cite: 2]。
- 关键观察价位：23.04（今日清仓均价及多空成本平衡线）[cite: 2]。
- 关键防守价位：21.60（1日分时终极支撑低点）[cite: 5]。

## 10. 交易决策
- 当前最佳操作方向：**完全空仓观望 / 不参与**[cite: 2]
- 推荐方式：观望
- 目标位 1：无[cite: 2]。
- 目标位 2：无[cite: 2]。

## 11. 反证与失效条件
- 若冲高无量，则维持不参与。

## 12. 明日绝对不能做的动作
- 绝对不能冲动接回。

## 13. 最终执行摘要
- 今晚结论一句话：**次日核心任务是持币观望、管住双手**[cite: 2, 5]。
"""


class GeminiStructuredParseTest(unittest.TestCase):
    def test_structured_gemini_report_parses_without_ai(self) -> None:
        old_call_ai = intel.call_ai
        try:
            intel.call_ai = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("call_ai should not run"))
            parsed = intel._parse_single_tactic(
                "gemini-code-1780227142784.md",
                GEMINI_STRUCTURED_REPORT,
                ["300265.SZ"],
                [],
            )
        finally:
            intel.call_ai = old_call_ai

        self.assertEqual(parsed["ts_code"], "300265.SZ")
        self.assertEqual(parsed["stock_name"], "通光线缆")
        self.assertTrue(bool(parsed["is_position"]))
        self.assertEqual(parsed["wyckoff_phase"], "无法强行收敛至特定 Phase，按规则判定为等待确认。")
        self.assertEqual(parsed["support"], "22.34")
        self.assertEqual(parsed["stop_loss"], "21.30")
        self.assertEqual(parsed["target_1"], "23.89")
        self.assertEqual(parsed["target_2"], "25.57")
        self.assertIn("23.50", str(parsed["attack_trigger"]))
        self.assertIn("22.34", str(parsed["abort_trigger_space"]))
        self.assertTrue(bool(parsed["battle_summary"]))
        self.assertEqual(parsed["action"], "WATCH")
        self.assertEqual(parsed["semantic_action"], "PROTECT_PROFIT")
        self.assertEqual(parsed["position_state"]["shares"], 6100)
        self.assertEqual(parsed["position_state"]["cost"], "20.707")
        self.assertEqual(parsed["key_lines"]["observe"], "22.34")
        self.assertEqual(parsed["key_lines"]["defense"], "21.30")
        self.assertIn("22.34", parsed["execution_rules"]["low_open"])
        self.assertTrue(any("加仓" in item for item in parsed["forbidden_actions"]))

    def test_structured_gemini_report_feeds_opening_trigger_spec(self) -> None:
        parsed = intel._fallback_parse(
            "gemini-code-1780227142784.md",
            GEMINI_STRUCTURED_REPORT,
            ["300265.SZ"],
        )
        tactic = {
            "name": parsed["stock_name"],
            "support": parsed["support"],
            "resistance": parsed["resistance"],
            "stop_loss": parsed["stop_loss"],
            "attack_trigger": parsed["attack_trigger"],
            "abort_trigger": parsed["abort_trigger_space"],
            "watching_trigger": parsed["watching_trigger"],
            "target": parsed["target_1"],
            "target_2": parsed["target_2"],
            "atr_14": parsed["atr_14"],
        }
        spec = validator.build_trigger_spec(tactic)
        self.assertNotEqual(spec["completeness"], "EMPTY")
        self.assertEqual(spec["support_low"], 22.34)
        self.assertEqual(spec["stop_loss"], 21.30)
        self.assertEqual(spec["attack_price"], 23.50)
        self.assertEqual(spec["abort_price"], 22.34)

    def test_structured_gemini_report_generic_c_trigger_uses_invalidation_price(self) -> None:
        generic_c_report = GEMINI_STRUCTURED_REPORT.replace(
            "放量击穿 22.34 或日线收盘跌破 21.30。",
            "大幅低开，或开盘放量下击破位。",
            1,
        )
        parsed = intel._fallback_parse(
            "gemini-code-1780227142784.md",
            generic_c_report,
            ["300265.SZ"],
        )
        tactic = {
            "support": parsed["support"],
            "resistance": parsed["resistance"],
            "stop_loss": parsed["stop_loss"],
            "attack_trigger": parsed["attack_trigger"],
            "abort_trigger": parsed["abort_trigger_space"],
            "watching_trigger": parsed["watching_trigger"],
            "atr_14": parsed["atr_14"],
        }
        spec = validator.build_trigger_spec(tactic)
        self.assertIn("22.34", str(parsed["abort_trigger_space"]))
        self.assertEqual(spec["abort_price"], 22.34)

    def test_cleared_position_report_does_not_compile_cite_ids_as_prices(self) -> None:
        parsed = intel._fallback_parse(
            "178031_Gemini_持仓战术_20260601.md",
            GEMINI_CLEARED_POSITION_REPORT,
            ["300265.SZ"],
        )

        self.assertEqual(parsed["ts_code"], "300265.SZ")
        self.assertEqual(parsed["stock_name"], "通光线缆")
        self.assertFalse(bool(parsed["is_position"]))
        self.assertEqual(parsed["action"], "WATCH")
        self.assertEqual(parsed["semantic_action"], "WATCH_FLAT")
        self.assertTrue(bool(parsed["position_state"]["is_flat"]))
        self.assertEqual(parsed["support"], "23.04")
        self.assertEqual(parsed["stop_loss"], "21.60")
        self.assertIsNone(parsed["target_1"])
        self.assertIsNone(parsed["target_2"])
        self.assertIsNone(parsed["resistance"])
        self.assertNotIn("cite", str(parsed["battle_summary"]))

    def test_held_exit_report_does_not_compile_as_flat_watch(self) -> None:
        held_exit_report = GEMINI_STRUCTURED_REPORT.replace(
            "- 当前持仓状态：6100 股（可用 6100 股），成本 20.707。",
            "- 当前持仓状态：800 股，持仓成本 90.613 元，账面微幅浮盈 1.50%。",
        ).replace(
            "- 当前最佳操作方向：观望 / 等待确认并保护现有利润",
            "- 当前最佳操作方向：逢高减仓 / 破位全面清仓退出",
        ).replace(
            "- 推荐方式：动态止盈",
            "- 推荐方式：利用分时反抽启动利润保护程序全面退出",
        ).replace(
            "- 关键观察价位：22.34",
            "- 关键观察价位：91.44",
        ).replace(
            "- 关键防守价位：21.30",
            "- 关键防守价位：88.00",
        )
        parsed = intel._fallback_parse(
            "300136_Gemini_持仓战术_20260602.md",
            held_exit_report,
            [],
        )

        self.assertTrue(bool(parsed["is_position"]))
        self.assertEqual(parsed["action"], "REDUCE/EXIT")
        self.assertEqual(parsed["semantic_action"], "REDUCE_EXIT")
        self.assertTrue(bool(parsed["position_state"]["has_position"]))
        self.assertFalse(bool(parsed["position_state"]["is_flat"]))
        self.assertEqual(parsed["position_state"]["shares"], 800)

    def test_parse_tactics_with_ai_preserves_report_semantics_for_downstream(self) -> None:
        old_call_ai = intel.call_ai
        try:
            intel.call_ai = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("call_ai should not run"))
            parsed = intel.parse_tactics_with_ai(
                [{"filename": "gemini-code-1780227142784.md", "content": GEMINI_STRUCTURED_REPORT}],
                ["300265.SZ"],
                [],
            )
        finally:
            intel.call_ai = old_call_ai

        tactic = parsed["position_tactics"]["300265.SZ"]
        self.assertEqual(tactic["action"], "WATCH")
        self.assertEqual(tactic["semantic_action"], "PROTECT_PROFIT")
        self.assertEqual(tactic["report_semantics"]["semantic_action"], "PROTECT_PROFIT")
        self.assertEqual(tactic["position_state"]["shares"], 6100)
        self.assertIn("加仓", " ".join(tactic["forbidden_actions"]))


if __name__ == "__main__":
    unittest.main()
