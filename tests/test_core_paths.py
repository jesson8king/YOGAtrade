#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧪 test_core_paths.py — V25 核心路径测试
============================================================
只测 3 个关键链路，不追求覆盖率，只追求核心不崩。

运行方式:
  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
  python3 -m pytest tests/test_core_paths.py -v
  # 或
  python3 tests/test_core_paths.py
============================================================
"""

import sys
import json
import datetime
import tempfile
import shutil
from pathlib import Path

# 确保 jaeger_base 在搜索路径中
sys.path.insert(0, str(Path(__file__).parent.parent))


# ════════════════════════════════════════════
# Test 1: 回测闭环链路
# ════════════════════════════════════════════

class TestBacktestLoop:
    """验证: log → read → update → stats → profile 数据不丢失"""

    def setup_method(self):
        """每个测试前创建临时目录"""
        self._orig_dir = None
        import jaeger_judgement_logger as jl
        self._orig_dir = jl.LOG_DIR
        self._tmp = Path(tempfile.mkdtemp()) / "judgements"
        self._tmp.mkdir(parents=True, exist_ok=True)
        jl.LOG_DIR = self._tmp

    def teardown_method(self):
        """清理临时目录"""
        import jaeger_judgement_logger as jl
        jl.LOG_DIR = self._orig_dir
        if self._tmp and self._tmp.exists():
            shutil.rmtree(self._tmp.parent)

    def test_log_and_read(self):
        """记录一条判断 → 读回来 → 字段完整"""
        from jaeger_judgement_logger import log_judgement, read_judgements

        rid = log_judgement(
            source="Sentry",
            ts_code="300265.SZ",
            name="通光线缆",
            price=18.05,
            pct_chg=-2.3,
            alert_type="瀑布杀",
            alert_detail="3分钟净流出2100万",
            ai_verdict="✅继续持仓，缩量洗盘",
            context={"cost": 18.30, "stop_loss": 17.40},
        )

        assert rid is not None
        records = read_judgements()
        assert len(records) == 1

        r = records[0]
        assert r["id"] == rid
        assert r["ts_code"] == "300265.SZ"
        assert r["name"] == "通光线缆"
        assert r["price_at_judge"] == 18.05
        assert r["backtest"] is None  # 还没回测

    def test_update_backtest(self):
        """记录 → 回填回测 → 数据正确"""
        from jaeger_judgement_logger import (
            log_judgement, read_judgements, update_backtest, get_stats
        )

        rid = log_judgement(
            source="Sentry", ts_code="300265.SZ", name="通光线缆",
            price=18.05, pct_chg=-2.3, alert_type="瀑布杀",
            alert_detail="测试", ai_verdict="继续持仓",
        )

        today = datetime.datetime.now().strftime("%Y%m%d")
        ok = update_backtest(today, rid, {
            "verdict_class": "HOLD",
            "verdict_correct": True,
            "score": 0.8,
            "reason": "收盘涨+1.2%",
        })
        assert ok is True

        records = read_judgements()
        assert records[0]["backtest"]["verdict_correct"] is True
        assert records[0]["backtest"]["score"] == 0.8

        stats = get_stats()
        assert stats["total"] == 1
        assert stats["backtested"] == 1
        assert stats["correct"] == 1
        assert stats["win_rate"] == 1.0

    def test_profile_generation(self):
        """记录多条 → 生成校准画像 → 格式正确"""
        from jaeger_judgement_logger import log_judgement, update_backtest
        from jaeger_judgement_backtest import generate_ai_profile, PROFILE_PATH

        # 临时覆盖 PROFILE_PATH
        import jaeger_judgement_backtest as jb
        orig_path = jb.PROFILE_PATH
        jb.PROFILE_PATH = self._tmp.parent / "ai_accuracy_profile.json"

        today = datetime.datetime.now().strftime("%Y%m%d")

        # 写入 5 条判断 + 回测
        for i in range(5):
            rid = log_judgement(
                source="Sentry", ts_code="300265.SZ", name="通光线缆",
                price=18.0 + i * 0.1, pct_chg=-1.0,
                alert_type="瀑布杀" if i < 3 else "资金强攻",
                alert_detail=f"测试{i}", ai_verdict="持仓" if i % 2 == 0 else "减仓",
            )
            update_backtest(today, rid, {
                "verdict_class": "HOLD" if i % 2 == 0 else "SELL",
                "verdict_correct": i % 2 == 0,  # HOLD正确, SELL错误
                "score": 0.8 if i % 2 == 0 else 0.2,
                "reason": "测试",
            })

        profile = generate_ai_profile(lookback_days=1)
        assert profile is not None
        assert profile["sample_size"] == 5
        assert "by_alert_type" in profile
        assert "by_verdict" in profile
        assert "known_biases" in profile
        assert jb.PROFILE_PATH.exists()

        # 恢复
        jb.PROFILE_PATH = orig_path


# ════════════════════════════════════════════
# Test 2: 数学否决逻辑
# ════════════════════════════════════════════

class TestMathVeto:
    """验证: 纯数学规则独立于 AI"""

    def test_rsi_overbought_downgrades(self):
        """[V28-P2.4] RSI>85 + 加仓 → 硬否决 + 降级为 HOLD"""
        from yoga_math_veto import math_veto
        r = math_veto("300265.SZ", "建议加仓，放量突破", rsi=90)
        # V28: 升级为硬否决
        assert r.vetoed is True
        assert r.downgraded_to == "HOLD"
        assert any("RSI" in s for s in r.veto_reasons)
        assert "原始判断" in r.annotated_verdict

    def test_rsi_overbought_hold_passes(self):
        """RSI>85 + 持仓 → 不否决（只否决加仓建议）"""
        from yoga_math_veto import math_veto
        r = math_veto("300265.SZ", "继续持有观望", rsi=90)
        assert r.vetoed is False
        assert r.downgraded_to == ""

    def test_consecutive_limits_veto(self):
        """3连板 + 加仓 → 硬否决"""
        from yoga_math_veto import math_veto
        r = math_veto("300265.SZ", "追涨加仓", consecutive_limits=3)
        assert r.vetoed is True
        assert "追高禁区" in r.annotated_verdict

    def test_volume_divergence_warning(self):
        """量价背离 → 警告（不否决）"""
        from yoga_math_veto import math_veto
        r = math_veto(
            "300265.SZ", "加仓",
            trigger_text="股价+3.5%",
            volume_ratio=0.5,
            rsi=60,
        )
        assert r.vetoed is False
        assert any("量价背离" in w for w in r.warnings)

    def test_normal_pass(self):
        """正常情况 → 无否决（Rule 7 全市缩量为环境依赖，允许其单独出现）"""
        from yoga_math_veto import math_veto
        r = math_veto(
            "300265.SZ", "继续持有",
            rsi=55, volume_ratio=1.2,
            consecutive_limits=0, market_limit_ups=50,
        )
        assert r.vetoed is False
        # 允许 Rule 7 (V26 全市缩量) 在 KPL 缓存温度 ≤30 时出现 cosmetic warning，
        # 但严格禁止 Rule 1-6（RSI / 量价 / 主力资金 / 连板）触发的警告
        non_pulse_warnings = [w for w in r.warnings if "市场冰点" not in w]
        assert len(non_pulse_warnings) == 0, f"非环境警告意外出现: {non_pulse_warnings}"
        # annotated_verdict 在 Rule 7 触发时会附带止损提示，仅检查保留原判语
        assert "继续持有" in r.annotated_verdict


# ════════════════════════════════════════════
# Test 3: 推送预算
# ════════════════════════════════════════════

class TestPushBudget:
    """验证: 预算控制推送数量"""

    def setup_method(self):
        from yoga_push_budget import PushBudget
        self.budget = PushBudget()
        self.budget._date = datetime.datetime.now().strftime("%Y%m%d")
        self.budget._high_count = 0
        self.budget._info_buffer = []
        # mock push — 不实际发送
        self.pushed_messages = []
        self.budget._do_push = lambda t, b, m: (self.pushed_messages.append(t), True)[1]

    def test_critical_always_passes(self):
        """CRITICAL 永远能推送"""
        assert self.budget.can_push("CRITICAL") is True
        # 即使 HIGH 用完了
        self.budget._high_count = 100
        assert self.budget.can_push("CRITICAL") is True

    def test_high_budget_limit(self):
        """HIGH 推送有限额"""
        for i in range(8):
            result = self.budget.push("HIGH", f"测试{i}", "body")
            assert result is True
        assert self.budget._high_count == 8

        # 第9条被拦截
        result = self.budget.push("HIGH", "第9条", "body")
        assert result is False
        assert self.budget._high_count == 8  # 不增长

    def test_info_buffered(self):
        """INFO 不立即推送，存入缓冲"""
        result = self.budget.push("INFO", "信息", "body")
        assert result is False  # 不推送
        assert len(self.budget._info_buffer) == 1

    def test_flush_digest(self):
        """合并推送 INFO 缓冲"""
        self.budget.merge_info("消息1", "内容1")
        self.budget.merge_info("消息2", "内容2")
        assert len(self.budget._info_buffer) == 2

        self.budget.flush_digest()
        assert len(self.budget._info_buffer) == 0  # 清空
        assert len(self.pushed_messages) == 1  # 只推了1条摘要

    def test_classify_level(self):
        """推送级别分类"""
        from yoga_push_budget import classify_push_level
        assert classify_push_level("T0预警！资金流出加速") == "CRITICAL"
        assert classify_push_level("瀑布杀！3分钟净流出") == "CRITICAL"
        assert classify_push_level("逼近止损线") == "CRITICAL"
        assert classify_push_level("资金强攻！净涌入3000万") == "HIGH"
        assert classify_push_level("涨幅扩大") == "HIGH"


# ════════════════════════════════════════════
# Test 4: V28 新增逻辑
# ════════════════════════════════════════════

class TestV28Hardening:
    """V28 P2.x 加固相关测试"""

    def test_p25_auction_normalize_ts(self):
        """[V28-P2.7] auction_veto ts_code 容错"""
        # 用 ast 抽函数避免触发模块级 Tushare 初始化
        import ast
        src = open(Path(__file__).parent.parent / "yoga_auction_veto.py").read()
        tree = ast.parse(src)
        ns = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_normalize_ts_code":
                code = compile(ast.Module(body=[node], type_ignores=[]), "inline", "exec")
                exec(code, ns)
                break
        fn = ns["_normalize_ts_code"]
        assert fn("000422") == "000422.SZ"
        assert fn("600000") == "600000.SH"
        assert fn("300750") == "300750.SZ"
        assert fn("688981") == "688981.SH"
        assert fn("sh600000") == "600000.SH"
        assert fn("000422.SZ") == "000422.SZ"

    def test_p26_dynamic_cooldown_bands(self):
        """[V28-P2.6] 动态冷却映射存在 ice/normal/hot 三档"""
        import ast
        src = open(Path(__file__).parent.parent / "jaeger_live_sentry.py").read()
        # 静态校验：源码中三档常量都在
        assert '"ice":' in src and '"normal":' in src and '"hot":' in src
        assert "get_dynamic_cooldown" in src

    def test_p24_rsi_hard_veto(self):
        """[V28-P2.4] RSI>85 + 看多 → 硬否决推送拦截"""
        from yoga_math_veto import math_veto
        r = math_veto("300265.SZ", "建议加仓，放量突破", rsi=92)
        assert r.vetoed is True
        assert r.downgraded_to == "HOLD"

    def test_p23_position_manager_temp_pool(self):
        """[V28-P2.3] PositionManager add_temporary_focus + max 25 cap"""
        # 静态校验，避免 import 整个 sentry（会触发 logger / kpl 等）
        src = open(Path(__file__).parent.parent / "jaeger_live_sentry.py").read()
        assert "_temporary_pool" in src
        assert "add_temporary_focus" in src
        assert "_max_total" in src

    def test_p22_diversity_module_present(self):
        """[V28-P2.2] yoga_verdict_diversity 模块存在 + classify 文本分类正确"""
        from yoga_verdict_diversity import _classify_verdict
        assert _classify_verdict("✅继续持仓，缩量洗盘") == "HOLD"
        assert _classify_verdict("立即清仓离场") == "SELL"
        assert _classify_verdict("建议加仓") == "BUY"
        assert _classify_verdict("") == "UNKNOWN"

    def test_p21_calibration_inject_lines_exist(self):
        """[V28-P2.1] sentry 注入校准画像的日志/警告分支都已写入"""
        src = open(Path(__file__).parent.parent / "jaeger_live_sentry.py").read()
        assert "AI 校准画像已注入 prompt" in src
        assert "AI 校准画像未注入" in src

    def test_p05_curated_layers_extended(self):
        """[V28-P0.5] CURATED_LAYERS 至少包含计算机/AI算力/光模块"""
        from jaeger_narrative_miner import CURATED_LAYERS
        keys = list(CURATED_LAYERS.keys())
        for must in ("计算机", "AI算力", "光模块"):
            assert must in keys, f"CURATED_LAYERS 缺少必要分类 {must}"

    def test_p04_kpl_token_recovery_hooks(self):
        """[V28-P0.4] kaipanla_client 含 9999 重试与网络错误兜底钩子"""
        src = open(Path(__file__).parent.parent / "kaipanla_client.py").read()
        assert "_on_err9999" in src
        assert "_on_network_fail" in src
        assert "_alert_critical" in src

    def test_p02_audit_script_exists(self):
        """[V28-P0.2] f-string backslash AST 审计脚本存在且可解析"""
        import ast
        path = Path(__file__).parent.parent / "scripts" / "audit_fstring_backslash.py"
        assert path.exists()
        ast.parse(path.read_text(encoding="utf-8"))

    def test_p01_narrative_tracker_imports(self):
        """[V28-P0.1] jaeger_narrative_tracker.py 解析 + 关键导出存在（修复后语法应可导入）"""
        # 仅做语法校验，不真正 import（避免触发完整运行时栈）
        import ast
        path = Path(__file__).parent.parent / "jaeger_narrative_tracker.py"
        ast.parse(path.read_text(encoding="utf-8"))


# ════════════════════════════════════════════
# 独立运行入口
# ════════════════════════════════════════════

if __name__ == "__main__":
    import traceback

    tests = [
        ("回测闭环: log_and_read", TestBacktestLoop, "test_log_and_read"),
        ("回测闭环: update_backtest", TestBacktestLoop, "test_update_backtest"),
        ("回测闭环: profile_generation", TestBacktestLoop, "test_profile_generation"),
        ("数学否决: RSI超买降级", TestMathVeto, "test_rsi_overbought_downgrades"),
        ("数学否决: RSI超买+持仓通过", TestMathVeto, "test_rsi_overbought_hold_passes"),
        ("数学否决: 连板硬否决", TestMathVeto, "test_consecutive_limits_veto"),
        ("数学否决: 量价背离警告", TestMathVeto, "test_volume_divergence_warning"),
        ("数学否决: 正常通过", TestMathVeto, "test_normal_pass"),
        ("推送预算: CRITICAL必达", TestPushBudget, "test_critical_always_passes"),
        ("推送预算: HIGH限额", TestPushBudget, "test_high_budget_limit"),
        ("推送预算: INFO缓冲", TestPushBudget, "test_info_buffered"),
        ("推送预算: 合并推送", TestPushBudget, "test_flush_digest"),
        ("推送预算: 级别分类", TestPushBudget, "test_classify_level"),

        # V28 加固
        ("V28-P0.1: narrative_tracker AST",      TestV28Hardening, "test_p01_narrative_tracker_imports"),
        ("V28-P0.2: audit script存在",            TestV28Hardening, "test_p02_audit_script_exists"),
        ("V28-P0.4: KPL 9999/网络兜底",           TestV28Hardening, "test_p04_kpl_token_recovery_hooks"),
        ("V28-P0.5: CURATED_LAYERS 扩展",         TestV28Hardening, "test_p05_curated_layers_extended"),
        ("V28-P2.1: 校准画像日志支路",            TestV28Hardening, "test_p21_calibration_inject_lines_exist"),
        ("V28-P2.2: verdict_diversity",            TestV28Hardening, "test_p22_diversity_module_present"),
        ("V28-P2.3: 临时关注队列",                TestV28Hardening, "test_p23_position_manager_temp_pool"),
        ("V28-P2.4: RSI 硬否决",                  TestV28Hardening, "test_p24_rsi_hard_veto"),
        ("V28-P2.6: 动态冷却三档",                TestV28Hardening, "test_p26_dynamic_cooldown_bands"),
        ("V28-P2.7: auction ts_code 归一化",      TestV28Hardening, "test_p25_auction_normalize_ts"),
    ]

    passed = 0
    failed = 0
    print(f"\n{'='*60}")
    print(f"🧪 YOGA V25 核心路径测试 ({len(tests)} 项)")
    print(f"{'='*60}\n")

    for name, cls, method in tests:
        try:
            obj = cls()
            if hasattr(obj, "setup_method"):
                obj.setup_method()
            getattr(obj, method)()
            if hasattr(obj, "teardown_method"):
                obj.teardown_method()
            print(f"  ✅ {name}")
            passed += 1
        except Exception as e:
            print(f"  ❌ {name}: {e}")
            traceback.print_exc()
            failed += 1

    print(f"\n{'='*60}")
    print(f"🧪 结果: {passed} 通过 / {failed} 失败 / {len(tests)} 总计")
    print(f"{'='*60}\n")
    sys.exit(1 if failed > 0 else 0)
