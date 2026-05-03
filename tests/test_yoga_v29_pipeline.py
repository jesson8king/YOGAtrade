#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_yoga_v29_pipeline.py — V29 数据飞轮 单元/集成测试

覆盖 5 个新模块：
  - yoga_features.py            (4)
  - yoga_truth_recorder.py      (3)
  - yoga_shadow_quant_scorer.py (3)
  - yoga_xgb_trainer.py + gate  (4)
  - yoga_lora_prep.py           (2)

运行方式：
  python3 -m pytest tests/test_yoga_v29_pipeline.py -v
  或 python3 tests/test_yoga_v29_pipeline.py    (standalone)
"""
from __future__ import annotations

import os
import sys
import json
import tempfile
import unittest
from pathlib import Path

THIS_DIR = Path(__file__).parent
ROOT = THIS_DIR.parent
sys.path.insert(0, str(ROOT))


# ============================================================
# yoga_features
# ============================================================
class TestFeatures(unittest.TestCase):
    def test_full_dict_passthrough(self):
        from yoga_features import build_features, FEATURE_NAMES, FEATURE_DIM
        raw = {
            "rsi14": 70, "volume_ratio": 2.5, "consecutive_limits": 1,
            "market_temperature": 60, "emotion_phase": "fermentation",
            "seal_probability": 0.7, "fake_breakout_confidence": 0.1,
            "pullback_grade": "A", "volume_price_severity": 0.6,
            "sector_lifecycle_weight": 1.3, "dragon_tiger_seat_score": 0.8,
            "narrative_layer": "L2", "ai_bullish": 0.9,
        }
        f = build_features(raw)
        self.assertEqual(len(f), FEATURE_DIM)
        for k in FEATURE_NAMES:
            self.assertIn(k, f)
            self.assertIsInstance(f[k], float)
        self.assertEqual(f["pullback_grade"], 1.0)
        self.assertEqual(f["narrative_layer"], 2.0)
        self.assertEqual(f["emotion_phase_idx"], 2.0)

    def test_missing_fields_use_safe_defaults(self):
        from yoga_features import build_features
        f = build_features({})
        self.assertEqual(f["rsi14"], 50.0)
        self.assertEqual(f["volume_ratio"], 1.0)
        self.assertEqual(f["consecutive_limits"], 0.0)
        self.assertEqual(f["ai_bullish"], 0.5)

    def test_clip_extreme_values(self):
        from yoga_features import build_features
        f = build_features({"rsi14": 500, "volume_ratio": -3, "seal_probability": 5.0})
        self.assertLessEqual(f["rsi14"], 100)
        self.assertGreaterEqual(f["volume_ratio"], 0)
        self.assertEqual(f["seal_probability"], 1.0)

    def test_ai_verdict_mapping(self):
        from yoga_features import build_features
        bullish = build_features({"ai_verdict": "建议买入，加仓"})["ai_bullish"]
        bearish = build_features({"ai_verdict": "立刻清仓止损"})["ai_bullish"]
        hold = build_features({"ai_verdict": "继续持仓观察"})["ai_bullish"]
        self.assertGreater(bullish, 0.65)
        self.assertLess(bearish, 0.35)
        self.assertAlmostEqual(hold, 0.5, places=2)


# ============================================================
# yoga_truth_recorder
# ============================================================
class TestTruthRecorder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="yoga_truth_test_")
        os.environ["YOGA_BASE_PATH"] = self.tmp
        Path(self.tmp, "track").mkdir(parents=True, exist_ok=True)
        Path(self.tmp, "training_data").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_compute_labels_hit_3pct(self):
        # 重新 import 以刷新 BASE 引用
        for mod in list(sys.modules):
            if mod.startswith("yoga_truth_recorder"):
                del sys.modules[mod]
        from yoga_truth_recorder import _compute_labels
        truth = {
            "t1_high": 10.5, "t1_low": 9.9, "t1_pct": 5.0,
            "t2_high": 11.0, "t2_low": 10.0, "t2_pct": 10.0,
        }
        lbl = _compute_labels(truth, entry_price=10.0)
        self.assertEqual(lbl["hit_target_3pct"], 1.0)
        self.assertEqual(lbl["hit_target_5pct"], 1.0)
        self.assertEqual(lbl["hit_stop_2pct"], 0.0)
        self.assertEqual(lbl["positive_label"], 1.0)

    def test_compute_labels_stop_hit(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_truth_recorder"):
                del sys.modules[mod]
        from yoga_truth_recorder import _compute_labels
        truth = {
            "t1_high": 10.1, "t1_low": 9.5, "t1_pct": -3.0,
            "t2_high": 9.9, "t2_low": 9.4, "t2_pct": -5.0,
        }
        lbl = _compute_labels(truth, entry_price=10.0)
        self.assertEqual(lbl["hit_stop_2pct"], 1.0)
        self.assertEqual(lbl["positive_label"], 0.0)

    def test_record_no_data(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_truth_recorder"):
                del sys.modules[mod]
        from yoga_truth_recorder import record
        r = record("20990101", force=False)
        self.assertEqual(r["rows"], 0)
        self.assertEqual(r.get("reason"), "no_candidates")


# ============================================================
# yoga_shadow_quant_scorer
# ============================================================
class TestShadowQuantScorer(unittest.TestCase):
    def test_calc_basic_indicators_empty(self):
        from yoga_shadow_quant_scorer import _calc_basic_indicators
        self.assertEqual(_calc_basic_indicators([]), {})
        self.assertEqual(_calc_basic_indicators([{"close": 10}]), {})

    def test_calc_basic_indicators_normal(self):
        from yoga_shadow_quant_scorer import _calc_basic_indicators
        rows = [{"open": 10 + i*0.05, "close": 10 + i*0.1, "high": 10.5 + i*0.1,
                 "low": 9.5 + i*0.05, "vol": 100000 + i * 1000} for i in range(20)]
        ind = _calc_basic_indicators(rows)
        self.assertIn("rsi14", ind)
        self.assertIn("volume_ratio", ind)
        self.assertIn("ma60_high", ind)
        self.assertGreater(ind["close"], 0)

    def test_quant_to_features_safe_when_modules_fail(self):
        from yoga_shadow_quant_scorer import _quant_to_features
        out = _quant_to_features({})
        self.assertIsInstance(out, dict)


# ============================================================
# yoga_xgb_trainer + gate
# ============================================================
class TestXGBPipeline(unittest.TestCase):
    def test_predict_returns_none_when_no_model(self):
        from yoga_xgb_trainer import predict_proba, _BOOSTER_CACHE
        _BOOSTER_CACHE["booster"] = None
        original_path = None
        try:
            import yoga_xgb_trainer as T
            original_path = T.MODEL_PATH
            T.MODEL_PATH = "/nonexistent/foo.json"
            self.assertIsNone(predict_proba([1.0] * 13))
        finally:
            if original_path:
                T.MODEL_PATH = original_path

    def test_xgb_pipeline_synthetic_train(self):
        """合成 60 条样本验证完整 train→persist→predict 链路。"""
        import random
        random.seed(42)
        tmp = tempfile.mkdtemp(prefix="yoga_xgb_test_")

        for mod in list(sys.modules):
            if mod.startswith("yoga_xgb_trainer"):
                del sys.modules[mod]
        import yoga_xgb_trainer as T
        T.ML_DIR = os.path.join(tmp, "ml_samples")
        T.MODELS_DIR = os.path.join(tmp, "models")
        T.MODEL_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_t2_3pct.json")
        T.META_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_meta.json")
        T.CANDIDATE_MODEL_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_t2_3pct.candidate.json")
        T.CANDIDATE_META_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_candidate_meta.json")
        os.makedirs(T.ML_DIR, exist_ok=True)

        for d in range(20):
            path = os.path.join(T.ML_DIR, f"2026{d:04d}.jsonl")
            with open(path, "w") as f:
                for i in range(8):
                    rsi = random.uniform(20, 95)
                    seal = random.uniform(0, 1)
                    score = (rsi/100)*0.3 + seal*0.5 + 0.1
                    label = 1.0 if random.random() < score else 0.0
                    row = {
                        "date": f"2026{d:04d}",
                        "ts_code": f"T{i}.SZ",
                        "feature_vector": [
                            rsi, random.uniform(0.5, 3), 0,
                            50, 2, seal, 0.1, 0.5, 0,
                            1.0, 0, 1, random.uniform(0.4, 0.9),
                        ],
                        "labels": {"positive_label": label},
                    }
                    f.write(json.dumps(row) + "\n")

        r = T.train(min_samples=20, min_positive=5, min_promotion_auc=0.0)
        self.assertTrue(r["trained"])
        self.assertTrue(r["promotion"]["promoted"])
        self.assertTrue(os.path.exists(T.MODEL_PATH))
        self.assertIn("metrics", r)

        T._BOOSTER_CACHE["booster"] = None
        p = T.predict_proba([60, 1.5, 0, 60, 2, 0.7, 0.1, 0.5, 0, 1.0, 0, 1, 0.7])
        self.assertIsNotNone(p)
        self.assertGreaterEqual(p, 0.0)
        self.assertLessEqual(p, 1.0)

        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    def test_xgb_low_auc_stays_candidate(self):
        """验证低质量训练结果只落候选文件，不覆盖 active 模型。"""
        tmp = tempfile.mkdtemp(prefix="yoga_xgb_promotion_test_")

        for mod in list(sys.modules):
            if mod.startswith("yoga_xgb_trainer"):
                del sys.modules[mod]
        import yoga_xgb_trainer as T
        T.ML_DIR = os.path.join(tmp, "ml_samples")
        T.MODELS_DIR = os.path.join(tmp, "models")
        T.MODEL_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_t2_3pct.json")
        T.META_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_meta.json")
        T.CANDIDATE_MODEL_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_t2_3pct.candidate.json")
        T.CANDIDATE_META_PATH = os.path.join(T.MODELS_DIR, "yoga_xgb_candidate_meta.json")
        os.makedirs(T.ML_DIR, exist_ok=True)

        for d in range(10):
            path = os.path.join(T.ML_DIR, f"2026{d:04d}.jsonl")
            with open(path, "w") as f:
                for i in range(12):
                    label = 1.0 if i % 2 == 0 else 0.0
                    row = {
                        "date": f"2026{d:04d}",
                        "ts_code": f"T{i}.SZ",
                        "feature_vector": [float(i % 3)] * 13,
                        "labels": {"positive_label": label},
                    }
                    f.write(json.dumps(row) + "\n")

        r = T.train(min_samples=20, min_positive=5, min_promotion_auc=0.99)
        self.assertTrue(r["trained"])
        self.assertFalse(r["promotion"]["promoted"])
        self.assertTrue(os.path.exists(T.CANDIDATE_MODEL_PATH))
        self.assertTrue(os.path.exists(T.CANDIDATE_META_PATH))
        self.assertFalse(os.path.exists(T.MODEL_PATH))
        self.assertFalse(os.path.exists(T.META_PATH))

        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    def test_gate_cold_start_passes_when_ai_bullish(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_xgb_trainer") or mod.startswith("yoga_xgb_gate"):
                del sys.modules[mod]
        import yoga_xgb_trainer as T
        T.MODEL_PATH = "/nonexistent/foo.json"
        T._BOOSTER_CACHE["booster"] = None
        from yoga_xgb_gate import evaluate_buy_gate
        feats = {"rsi14": 65, "volume_ratio": 2, "consecutive_limits": 0,
                 "market_temperature": 50, "emotion_phase_idx": 2,
                 "seal_probability": 0.5, "fake_breakout_confidence": 0.1,
                 "pullback_grade": 1.0, "volume_price_severity": 0.5,
                 "sector_lifecycle_weight": 1.0, "dragon_tiger_seat_score": 0.5,
                 "narrative_layer": 1.0, "ai_bullish": 0.8}
        r = evaluate_buy_gate(feats, ai_verdict="建议买入")
        self.assertTrue(r["passed"])
        self.assertEqual(r["votes"]["xgb"], "cold_start")

    def test_gate_blocks_when_ai_bearish(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_xgb_gate"):
                del sys.modules[mod]
        from yoga_xgb_gate import evaluate_buy_gate
        feats = {"rsi14": 30, "volume_ratio": 0.5, "consecutive_limits": 0,
                 "market_temperature": 30, "emotion_phase_idx": 0,
                 "seal_probability": 0.1, "fake_breakout_confidence": 0.7,
                 "pullback_grade": 0.0, "volume_price_severity": -0.5,
                 "sector_lifecycle_weight": 0.5, "dragon_tiger_seat_score": 0.0,
                 "narrative_layer": 0.0, "ai_bullish": 0.2}
        r = evaluate_buy_gate(feats, ai_verdict="立刻止损")
        self.assertFalse(r["passed"])
        self.assertTrue(any("AI 看多" in b for b in r["blockers"]))


# ============================================================
# yoga_lora_prep
# ============================================================
class TestLoRAPrep(unittest.TestCase):
    def test_status_returns_progress_pct(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_lora_prep"):
                del sys.modules[mod]
        import yoga_lora_prep as L
        info = L.status()
        self.assertIn("progress_pct", info)
        self.assertIn("ready_to_train", info)
        self.assertFalse(info["ready_to_train"])  # 当前样本远不够

    def test_prepare_generates_config_and_script(self):
        for mod in list(sys.modules):
            if mod.startswith("yoga_lora_prep"):
                del sys.modules[mod]
        import yoga_lora_prep as L
        r = L.prepare()
        self.assertTrue(os.path.exists(r["config_path"]))
        self.assertTrue(os.path.exists(r["script_path"]))
        cfg = json.load(open(r["config_path"]))
        self.assertIn("model", cfg)
        self.assertEqual(cfg["lora_rank"], 16)


if __name__ == "__main__":
    unittest.main(verbosity=2)
