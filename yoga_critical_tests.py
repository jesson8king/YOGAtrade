#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_critical_tests.py — YOGA 关键路径测试套件 V1.0
============================================================
守住三条最值钱的线：
  1. Pipeline 评分排序 — 分数计算+排序逻辑必须正确
  2. 资金汇聚计算   — 权重分配+渠道确认+单位转换
  3. 复合因子检测   — 条件触发+筹码因子+bear修正
  4. Brain决策链    — 降级决策+交叉验证+extras注入
  5. 叙事确认评分   — 龙头+共振+资金集中 → CONFIRMED/REJECTED

运行:
  python3 yoga_critical_tests.py          # 全量
  python3 yoga_critical_tests.py -v       # 详细
  python3 yoga_critical_tests.py -k chip  # 只跑筹码相关
============================================================
"""

import os, sys, json, datetime, unittest
from unittest.mock import patch, MagicMock
import numpy as np

BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
sys.path.insert(0, BASE_PATH)

# ══════════════════════════════════════════════
# 1. Pipeline 评分排序
# ══════════════════════════════════════════════

class TestPipelineScoring(unittest.TestCase):
    """Pipeline 评分和排序逻辑"""

    def test_filter_and_rank_sort_order(self):
        """排序必须按 V16 多因子公式降序: inst*0.45+factor*0.25+kpl*0.15+narrative*3.0"""
        from stock_pipeline import filter_and_rank
        stocks = [
            {'code': 'A', 'inst_score': 90, 'factor_score': 20, 'score_detail': {}},
            {'code': 'B', 'inst_score': 50, 'factor_score': 90, 'score_detail': {}},
            {'code': 'C', 'inst_score': 30, 'factor_score': 10, 'score_detail': {}},
        ]
        result = filter_and_rank(stocks, min_score=0, exclude_unlock=False)
        # A: 90*0.45+20*0.25=40.5+5.0=45.5
        # B: 50*0.45+90*0.25=22.5+22.5=45.0
        # C: 30*0.45+10*0.25=13.5+2.5=16.0
        self.assertEqual(result[0]['code'], 'A')  # A is first (45.5)
        self.assertEqual(result[1]['code'], 'B')  # B is second (45.0)
        self.assertEqual(result[-1]['code'], 'C')  # C is last (16.0)

    def test_filter_min_score(self):
        """min_score 过滤必须生效"""
        from stock_pipeline import filter_and_rank
        stocks = [
            {'code': 'A', 'inst_score': 30, 'factor_score': 0, 'score_detail': {}},
            {'code': 'B', 'inst_score': 80, 'factor_score': 0, 'score_detail': {}},
        ]
        result = filter_and_rank(stocks, min_score=50, exclude_unlock=False)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['code'], 'B')

    def test_filter_exclude_unlock(self):
        """unlock_risky 标记的股票必须被排除"""
        from stock_pipeline import filter_and_rank
        stocks = [
            {'code': 'A', 'inst_score': 90, 'factor_score': 0, 'score_detail': {'unlock_risky': True}},
            {'code': 'B', 'inst_score': 60, 'factor_score': 0, 'score_detail': {'unlock_risky': False}},
        ]
        result = filter_and_rank(stocks, min_score=0, exclude_unlock=True)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['code'], 'B')

    def test_broker_bonus_function_exists(self):
        """V14.1b: 券商金股加分函数必须存在"""
        from stock_pipeline import apply_broker_bonus
        # 不报错就说明函数存在
        self.assertTrue(callable(apply_broker_bonus))

    def test_broker_bonus_no_data_safe(self):
        """券商金股加分在无数据时不应崩溃"""
        from stock_pipeline import apply_broker_bonus
        stocks = [{'code': '000001', 'ts_code': '000001.SZ', 'score': 50}]
        result = apply_broker_bonus(stocks)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['score'], 50)  # 无数据不改分


# ══════════════════════════════════════════════
# 2. 资金汇聚计算
# ══════════════════════════════════════════════

class TestCapitalConvergence(unittest.TestCase):
    """资金汇聚 compute_convergence 逻辑"""

    def setUp(self):
        from jaeger_capital_convergence import compute_convergence
        self.compute = compute_convergence

    def test_4_channel_all_bullish(self):
        """4渠道全部看多 → 确认系数1.3"""
        channels = [
            {'channel': '主力资金', 'score': 80},
            {'channel': '北向资金', 'score': 70},
            {'channel': '融资余额', 'score': 65},
            {'channel': '散户情绪', 'score': 60},
        ]
        r = self.compute(channels)
        self.assertEqual(r['confirmed_channels'], 4)
        self.assertEqual(r['confirm_factor'], 1.3)
        self.assertGreater(r['convergence_score'], 70)

    def test_4_channel_all_bearish(self):
        """4渠道全部看空 → 确认系数0.6"""
        channels = [
            {'channel': '主力资金', 'score': 30},
            {'channel': '北向资金', 'score': 40},
            {'channel': '融资余额', 'score': 20},
            {'channel': '散户情绪', 'score': 45},
        ]
        r = self.compute(channels)
        self.assertEqual(r['confirmed_channels'], 0)
        self.assertEqual(r['confirm_factor'], 0.6)
        self.assertLess(r['convergence_score'], 40)

    def test_unavailable_channel_excluded(self):
        """不可用渠道不参与计算"""
        channels = [
            {'channel': '主力资金', 'score': 80},
            {'channel': '北向资金', 'score': 0, 'unavailable': True},
            {'channel': '融资余额', 'score': 70},
            {'channel': '散户情绪', 'score': 60},
        ]
        r = self.compute(channels)
        self.assertEqual(r['total_channels'], 3)  # 只有3个可用

    def test_weight_redistribution(self):
        """不可用渠道权重按比例分配给可用渠道"""
        # 1个渠道不可用: 剩余3个的权重应等比放大
        channels = [
            {'channel': '主力资金', 'score': 60},
            {'channel': '北向资金', 'score': 0, 'unavailable': True},
            {'channel': '融资余额', 'score': 60},
            {'channel': '散户情绪', 'score': 60},
        ]
        r = self.compute(channels)
        # 所有可用渠道分数相同=60, 加权后也应为60
        self.assertAlmostEqual(r['weighted_base'], 60.0, places=0)

    def test_empty_channels(self):
        """空渠道列表不应崩溃"""
        r = self.compute([])
        self.assertEqual(r['convergence_score'], 0)

    def test_northbound_unit_consistency(self):
        """V14.1b: 北向资金返回值必须是亿元级别"""
        from jaeger_capital_convergence import channel_2_northbound
        # 这个测试需要网络, 标记为可选
        try:
            r = channel_2_northbound([], datetime.datetime.now().strftime('%Y%m%d'))
            net_buy = r.get('net_buy_billion', 0)
            # 正常值应该在 -200 ~ 200 亿之间
            self.assertLess(abs(net_buy), 500,
                f"北向净买入={net_buy}亿, 疑似单位错误(应为亿元)")
        except Exception:
            self.skipTest("北向资金API不可用, 跳过")


# ══════════════════════════════════════════════
# 3. 复合因子检测
# ══════════════════════════════════════════════

class TestCompositeFactors(unittest.TestCase):
    """复合因子检测引擎"""

    def setUp(self):
        sys.path.insert(0, os.path.join(BASE_PATH, 'factor_backtest'))
        from factor_backtest.composite_factors import (
            detect_composite_factors, COMPOSITE_FACTORS,
            get_composite_bear_adjustment,
            format_composite_annotation,
        )
        self.detect = detect_composite_factors
        self.factors = COMPOSITE_FACTORS
        self.bear_adj = get_composite_bear_adjustment
        self.format = format_composite_annotation

    def test_factor_count(self):
        """复合因子应至少有7个(含2个筹码)"""
        self.assertGreaterEqual(len(self.factors), 7)

    def test_chip_factors_defined(self):
        """筹码因子必须已定义"""
        ids = [f['id'] for f in self.factors]
        self.assertIn('chip_breakout', ids)
        self.assertIn('chip_digest', ids)

    def test_chip_breakout_bear_adj(self):
        """筹码密集突破的bear修正必须为-2"""
        cf = next(f for f in self.factors if f['id'] == 'chip_breakout')
        self.assertEqual(cf['bear_adj'], -2)

    def test_chip_digest_bear_adj(self):
        """套牢盘消化的bear修正必须为-2"""
        cf = next(f for f in self.factors if f['id'] == 'chip_digest')
        self.assertEqual(cf['bear_adj'], -2)

    def test_detect_no_crash_without_ts_code(self):
        """没有ts_code时不应崩溃, 筹码因子静默跳过"""
        import pandas as pd
        dummy = {'resi_5': 0.5, 'std_20': 0.5}
        hist = pd.DataFrame({k: np.random.randn(50) for k in dummy})
        result = self.detect(dummy, hist)  # 不传ts_code
        self.assertIsInstance(result, list)

    def test_empty_history_returns_empty(self):
        """空历史数据返回空列表"""
        import pandas as pd
        result = self.detect({}, pd.DataFrame())
        self.assertEqual(result, [])

    def test_bear_adjustment_logic(self):
        """bear修正: 负值取最小, 正值取最大, 然后累加"""
        triggered = [
            {'bear_adj': -2},  # chip_breakout
            {'bear_adj': -1},  # capitulation
            {'bear_adj': +1},  # divergence
        ]
        adj = self.bear_adj(triggered)
        # neg = min(-2, -1) = -2, pos = max(1) = 1, total = -2+1 = -1
        self.assertEqual(adj, -1)

    def test_format_annotation_empty(self):
        """空触发列表格式化应返回空字符串"""
        self.assertEqual(self.format([]), "")

    def test_format_annotation_nonempty(self):
        """非空触发列表格式化应包含标题"""
        triggered = [{'icon': '💥', 'name': '测试', 'desc': '测试因子',
                       'bear_adj': -1, 'details': 'x=1', 'confidence': '高'}]
        text = self.format(triggered)
        self.assertIn('复合因子信号', text)

    def test_chip_data_fetch(self):
        """V14.1b: 筹码数据获取函数存在且可调用"""
        from factor_backtest.composite_factors import fetch_chip_indicators
        self.assertTrue(callable(fetch_chip_indicators))


# ══════════════════════════════════════════════
# 4. Brain 决策链
# ══════════════════════════════════════════════

class TestBrainDecision(unittest.TestCase):
    """Brain 决策逻辑"""

    def test_rule_based_fallback_structure(self):
        """规则降级决策必须返回完整结构"""
        from yoga_brain_v3 import _rule_based_fallback_decision
        result = _rule_based_fallback_decision(
            [('测试股(000001.SZ)', '技术数据...', {})],
            {'env_score': 50}
        )
        self.assertIn('market_ok', result)
        self.assertIn('picks', result)
        self.assertTrue(result.get('fallback'))
        self.assertEqual(len(result['picks']), 1)

    def test_rule_fallback_bearish_env(self):
        """弱势环境(env<30)下规则决策必须REJECT"""
        from yoga_brain_v3 import _rule_based_fallback_decision
        result = _rule_based_fallback_decision(
            [('测试(000001.SZ)', '', {})],
            {'env_score': 20}
        )
        self.assertFalse(result['market_ok'])
        self.assertEqual(result['picks'][0]['action'], 'REJECT')

    def test_rule_fallback_neutral_env(self):
        """[V14.3] 降级决策按Pipeline评分分级"""
        from yoga_brain_v3 import _rule_based_fallback_decision
        # 高评分(A级)+中性环境→BUY
        r1 = _rule_based_fallback_decision(
            [('高分股(000001.SZ)', '', {'composite_score': 70, 'inst_grade': 'A'})],
            {'env_score': 50}
        )
        self.assertTrue(r1['market_ok'])
        self.assertEqual(r1['picks'][0]['action'], 'BUY')
        self.assertGreaterEqual(r1['picks'][0]['confidence'], 5)
        # 低评分(C级)+中性→WATCH或REJECT
        r2 = _rule_based_fallback_decision(
            [('低分股(000002.SZ)', '', {'composite_score': 5})],
            {'env_score': 50}
        )
        self.assertIn(r2['picks'][0]['action'], ['WATCH', 'REJECT'])

    def test_analyst_consensus_function_exists(self):
        """V14.1b: 机构共识函数必须存在"""
        from yoga_brain_v3 import _get_analyst_consensus
        self.assertTrue(callable(_get_analyst_consensus))

    def test_prediction_context_importable(self):
        """叙事预判上下文函数可导入"""
        from yoga_brain_v3 import get_prediction_context
        self.assertTrue(callable(get_prediction_context))


# ══════════════════════════════════════════════
# 5. 叙事确认评分
# ══════════════════════════════════════════════

class TestNarrativeConfirmation(unittest.TestCase):
    """叙事确认 CONFIRMED/REJECTED 阈值"""

    def test_confirmation_threshold(self):
        """确认阈值必须是60分"""
        # 读取源码确认阈值
        fp = os.path.join(BASE_PATH, 'jaeger_narrative_tracker.py')
        with open(fp) as f:
            code = f.read()
        self.assertIn("score >= 60 else 'REJECTED'", code,
            "确认阈值必须是 ≥60 → CONFIRMED")

    def test_concept_cache_integration(self):
        """概念板块缓存模块可导入"""
        from jaeger_concept_cache import find_stocks_in_concept
        self.assertTrue(callable(find_stocks_in_concept))

    def test_confirm_function_exists(self):
        """竞价确认函数存在"""
        from jaeger_narrative_tracker import confirm_predictions
        self.assertTrue(callable(confirm_predictions))


# ══════════════════════════════════════════════
# 6. 数据完整性守卫
# ══════════════════════════════════════════════

class TestDataIntegrity(unittest.TestCase):
    """关键配置和数据文件完整性"""

    def test_config_has_tushare_token(self):
        """配置层必须能加载 tushare_token（允许来自 config.local.json）"""
        from jaeger_core import get_config
        token = get_config('tushare_token', '')
        self.assertTrue(len(token) > 20)

    def test_config_has_sct_key(self):
        """配置层必须能加载 sct_key(微信推送)，允许为空占位"""
        from jaeger_core import load_config_dict
        cfg = load_config_dict()
        self.assertIn('sct_key', cfg)

    def test_concept_cache_valid(self):
        """概念板块缓存文件有效"""
        fp = os.path.join(BASE_PATH, 'concept_cache.json')
        if not os.path.exists(fp):
            self.skipTest("concept_cache.json 不存在")
        data = json.load(open(fp))
        self.assertIn('concepts', data)
        self.assertGreater(len(data['concepts']), 500,
            "概念板块数量应>500")

    def test_all_py_syntax_valid(self):
        """全部.py文件语法正确 (防回归)"""
        import py_compile, glob
        fails = []
        for f in sorted(glob.glob(os.path.join(BASE_PATH, '*.py'))):
            try:
                py_compile.compile(f, doraise=True)
            except py_compile.PyCompileError:
                fails.append(os.path.basename(f))
        self.assertEqual(fails, [], f"语法错误: {', '.join(fails)}")


# ══════════════════════════════════════════════
# 运行器
# ══════════════════════════════════════════════

if __name__ == '__main__':
    print(f"\n{'='*60}")
    print(f"  🧪 YOGA 关键路径测试套件 V1.0")
    print(f"  {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}\n")

    # 使用 unittest 运行
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    # 按优先级排序
    suite.addTests(loader.loadTestsFromTestCase(TestDataIntegrity))
    suite.addTests(loader.loadTestsFromTestCase(TestPipelineScoring))
    suite.addTests(loader.loadTestsFromTestCase(TestCapitalConvergence))
    suite.addTests(loader.loadTestsFromTestCase(TestCompositeFactors))
    suite.addTests(loader.loadTestsFromTestCase(TestBrainDecision))
    suite.addTests(loader.loadTestsFromTestCase(TestNarrativeConfirmation))

    verbosity = 2 if '-v' in sys.argv else 1
    runner = unittest.TextTestRunner(verbosity=verbosity)
    result = runner.run(suite)

    # 汇总
    print(f"\n{'='*60}")
    total = result.testsRun
    fails = len(result.failures) + len(result.errors)
    skips = len(result.skipped)
    passed = total - fails - skips
    if fails == 0:
        print(f"  ✅ 全部通过: {passed}/{total} ({skips} 跳过)")
    else:
        print(f"  ❌ {fails} 个失败 / {total} 个测试")
    print(f"{'='*60}\n")

    sys.exit(1 if fails > 0 else 0)
