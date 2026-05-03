#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_prefilter_lgbm.py — V32 L1 LightGBM 候选粗筛器
============================================================
目的:
  在 stock_pipeline 五源召回 (S1/S2/S6/S7/NR + linkage) 之后、
  AI Brain 深度推演之前,加入一个轻量 ML 粗筛器:
    - 输入: 30+ 维特征 (含召回路径数、KPL红球、机构评分、LUPM 等)
    - 输出: prefilter_score ∈ [0,1] = P(t2_pct ≥ 3%)
    - 推理速度: <10ms/股, 完全本地, 不消耗任何 AI 预算

V31 痛点:
  - "宽进 → AI 全审"导致 Budget Block 频发
  - 重复召回的标的被多次评分,没有一阶 ML 把"陪跑股"过滤掉

V32 方案:
  采用三段式渐进过滤金字塔:
    L0 五源召回 (300~500 只)
       ↓
    L1 LightGBM 粗筛 (本模块) → 收敛至 50~80 只
       ↓
    L2 KPL + Confluence 评分 → 收敛至 15~25 只
       ↓
    L3 AI Brain 深度推演

设计要点:
  1. 训练数据直接复用 yoga_truth_recorder 已经在产出的
     training_data/ml_samples/{date}.jsonl
     (positive_label 即 t2_pct ≥ 3%)
  2. 冷启动友好: 模型不存在 / 样本 <200 条 → 返回 None
     stock_pipeline 自动旁通,不阻塞主流程
  3. 阈值动态: 根据 yoga_truth_recorder 近 N 日胜率,自动收紧/放松
  4. 召回路径数(共振强度)被显式编码为高权重特征
  5. 训练支持 CLI: python3 yoga_prefilter_lgbm.py train

接入 (stock_pipeline.filter_and_rank 之前):
  from yoga_prefilter_lgbm import apply_prefilter
  swing_scored = apply_prefilter(swing_scored, min_keep=80)
  short_scored = apply_prefilter(short_scored, min_keep=30)

CLI:
  python3 yoga_prefilter_lgbm.py status     # 模型 / 样本统计
  python3 yoga_prefilter_lgbm.py train      # 训练或重训
  python3 yoga_prefilter_lgbm.py test       # 推理自测
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import time
import logging
import glob
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("YOGA_PREFILTER")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][PREFILTER] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  配置
# ════════════════════════════════════════════════════════════

DEFAULT_CONFIG = {
    "model_dir": os.path.join(BASE_PATH, "track", "prefilter_model"),
    "model_filename": "lgbm_prefilter.txt",
    "metadata_filename": "lgbm_prefilter_meta.json",
    "ml_samples_dir": os.path.join(BASE_PATH, "training_data", "ml_samples"),

    # 训练参数
    "min_samples_to_train": 200,
    "min_positive_to_train": 30,
    "test_size": 0.2,

    # 推理时阈值
    "default_threshold": 0.50,
    "min_keep_swing": 80,
    "min_keep_short": 30,

    # 阈值自适应
    "auto_threshold": True,
    "win_rate_lookback_days": 14,
    "tighten_below": 0.45,
    "loosen_above": 0.60,
    "max_threshold": 0.65,
    "min_threshold": 0.40,
}


# ════════════════════════════════════════════════════════════
#  特征工程
# ════════════════════════════════════════════════════════════

# 特征列表(按位置固定,训练和推理保持一致)
FEATURE_COLUMNS: List[str] = [
    # —— 召回侧 (共振强度) ——
    "recall_path_count",          # 被几个子策略同时召回 (1~5)
    "is_from_trend_rider",
    "is_from_dragon_return",
    "is_from_hunter",
    "is_from_catalyst",
    "is_from_narrative",
    "is_from_global_linkage",

    # —— Pipeline 已有评分 ——
    "inst_score",                 # 机构评分
    "factor_score",               # 因子评分
    "kpl_score",                  # KPL 实时评分
    "concept_bonus",              # 概念密度
    "narrative_bonus",            # 叙事加分
    "broker_bonus",
    "fund_signal",
    "consensus_bonus",
    "chip_signal",
    "forecast_signal",
    "dividend_signal",
    "hs300_signal",

    # —— 风险标记(布尔→0/1) ——
    "has_avoid_sector_flag",
    "has_negative_sentiment_flag",
    "has_unlock_risky_flag",
    "has_overheat_flag",

    # —— 价格/量能 ——
    "pct_chg",
    "auction_amount_wan",
    "auction_turnover",
    "is_prev_zt",
    "turnover_rate_day",
    "volume_ratio",

    # —— LUPM 微观 ——
    "lupm_score",
    "lupm_overnight",
    "lupm_data_quality",

    # —— 大盘环境 ——
    "env_score",                  # 0~100
    "regime_score",               # 0~100
]

NUM_FEATURES = len(FEATURE_COLUMNS)


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or (isinstance(v, str) and not v.strip()):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _safe_bool(v: Any) -> float:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return 1.0 if v else 0.0
    if isinstance(v, str):
        return 1.0 if v.lower() in ("true", "yes", "1") else 0.0
    return 0.0


def build_feature_vector(
    candidate: Dict[str, Any],
    env_info: Optional[Dict[str, Any]] = None,
) -> np.ndarray:
    """
    从 stock_pipeline 标准 candidate dict 中抽取特征向量。
    缺失特征默认 0,布尔字段默认 False。
    """
    env_info = env_info or {}

    # —— 召回侧特征 ——
    src = str(candidate.get("source", "") or "")
    is_trend = float("trend_rider" in src)
    is_dragon = float("dragon_return" in src)
    is_hunter = float("hunter" in src and "catalyst" not in src)
    is_catalyst = float("catalyst" in src)
    is_narrative = float("narrative" in src)
    is_linkage = float("linkage" in src or "global" in src)
    recall_paths = int(candidate.get("recall_path_count", 0) or 0)
    if recall_paths == 0:
        recall_paths = int(is_trend + is_dragon + is_hunter + is_catalyst + is_narrative + is_linkage)

    # —— 风险标记 ——
    flags = candidate.get("inst_flags") or []
    flag_text = " ".join(str(x) for x in flags)
    has_avoid = float("避免板块" in flag_text)
    has_neg_sent = float("负面" in flag_text or "负面舆情" in flag_text)
    has_overheat = float("过热" in flag_text or "狂热" in flag_text)
    has_unlock = float(bool(candidate.get("score_detail", {}).get("unlock_risky", False)))

    # —— 信号字段(可能为 str 或数值) ——
    def _extract_first_num(s: Any) -> float:
        if s is None:
            return 0.0
        if isinstance(s, (int, float)):
            return float(s)
        import re as _re
        m = _re.search(r"[-+]?\d+\.?\d*", str(s))
        return float(m.group()) if m else 0.0

    vec = np.zeros(NUM_FEATURES, dtype=np.float32)
    vec[0]  = recall_paths
    vec[1]  = is_trend
    vec[2]  = is_dragon
    vec[3]  = is_hunter
    vec[4]  = is_catalyst
    vec[5]  = is_narrative
    vec[6]  = is_linkage

    vec[7]  = _safe_float(candidate.get("inst_score"))
    vec[8]  = _safe_float(candidate.get("factor_score"))
    vec[9]  = _safe_float(candidate.get("kpl_score"))
    vec[10] = _safe_float(candidate.get("concept_bonus"))
    vec[11] = _safe_float(candidate.get("narrative_bonus"))
    vec[12] = _extract_first_num(candidate.get("broker_bonus"))
    vec[13] = _extract_first_num(candidate.get("fund_signal"))
    vec[14] = _extract_first_num(candidate.get("consensus_bonus"))
    vec[15] = _extract_first_num(candidate.get("chip_signal"))
    vec[16] = _extract_first_num(candidate.get("forecast_signal"))
    vec[17] = _extract_first_num(candidate.get("dividend_signal"))
    vec[18] = _extract_first_num(candidate.get("hs300_signal"))

    vec[19] = has_avoid
    vec[20] = has_neg_sent
    vec[21] = has_unlock
    vec[22] = has_overheat

    vec[23] = _safe_float(candidate.get("pct_chg"))
    vec[24] = _safe_float(candidate.get("auction_amount_wan"))
    vec[25] = _safe_float(candidate.get("auction_turnover"))
    vec[26] = _safe_bool(candidate.get("is_prev_zt", False))
    vec[27] = _safe_float(candidate.get("turnover_rate") or candidate.get("turnover_rate_day"))
    vec[28] = _safe_float(candidate.get("volume_ratio"))

    vec[29] = _safe_float(candidate.get("lupm_score"))
    vec[30] = _safe_float(candidate.get("lupm_overnight"))
    vec[31] = _safe_float(candidate.get("lupm_data_quality"), default=1.0)

    vec[32] = _safe_float(env_info.get("env_score"), default=50.0)
    vec[33] = _safe_float(env_info.get("regime_score"), default=50.0)

    return vec


# ════════════════════════════════════════════════════════════
#  样本加载 (从 truth_recorder)
# ════════════════════════════════════════════════════════════

def _load_truth_samples(samples_dir: str) -> Tuple[np.ndarray, np.ndarray, List[Dict[str, Any]]]:
    """
    从 yoga_truth_recorder 产出的 ml_samples/{date}.jsonl 加载样本。
    返回:
      X: (N, NUM_FEATURES)
      y: (N,) ∈ {0, 1}
      raw_rows: 原始字典列表(用于审计)
    """
    files = sorted(glob.glob(os.path.join(samples_dir, "*.jsonl")))
    X_list: List[np.ndarray] = []
    y_list: List[int] = []
    raw: List[Dict[str, Any]] = []
    for f in files:
        try:
            with open(f, "r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    label = row.get("labels", {}).get("positive_label")
                    if label is None:
                        continue
                    # V32.3: truth_recorder 新增 candidate_features，保留 pipeline/KPL/LUPM
                    # 等可交易特征；旧样本只有 13 维 features 时继续兼容。
                    feats = {}
                    if isinstance(row.get("features"), dict):
                        feats.update(row.get("features") or {})
                    if isinstance(row.get("candidate_features"), dict):
                        feats.update(row.get("candidate_features") or {})
                    feats.setdefault("ts_code", row.get("ts_code"))
                    feats.setdefault("name", row.get("name"))
                    feats.setdefault("source", row.get("source"))
                    vec = build_feature_vector(feats, env_info=None)
                    X_list.append(vec)
                    y_list.append(1 if float(label) >= 1.0 else 0)
                    raw.append({
                        "date": row.get("date"),
                        "ts_code": row.get("ts_code"),
                        "name": row.get("name", ""),
                        "label": int(y_list[-1]),
                    })
        except Exception as e:
            logger.warning(f"加载 {f} 失败: {e}")

    if not X_list:
        return np.zeros((0, NUM_FEATURES), dtype=np.float32), np.zeros((0,), dtype=np.int32), []

    X = np.vstack(X_list).astype(np.float32)
    y = np.asarray(y_list, dtype=np.int32)
    return X, y, raw


# ════════════════════════════════════════════════════════════
#  训练器 (CLI 用)
# ════════════════════════════════════════════════════════════

def train_model(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    训练 LightGBM 二分类模型。
    样本来源: training_data/ml_samples/*.jsonl
    返回训练摘要 dict。
    """
    cfg = {**DEFAULT_CONFIG, **(config or {})}

    try:
        import lightgbm as lgb
    except ImportError:
        return {"ok": False, "reason": "lightgbm 未安装,请 pip install lightgbm"}

    X, y, raw = _load_truth_samples(cfg["ml_samples_dir"])
    n = len(y)
    n_pos = int(y.sum())
    n_neg = n - n_pos

    summary: Dict[str, Any] = {
        "samples": int(n),
        "positive": n_pos,
        "negative": n_neg,
        "trained_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    if n < cfg["min_samples_to_train"]:
        summary["ok"] = False
        summary["reason"] = f"样本不足 {n}<{cfg['min_samples_to_train']}, 跳过训练"
        logger.warning(summary["reason"])
        return summary

    if n_pos < cfg["min_positive_to_train"]:
        summary["ok"] = False
        summary["reason"] = f"正样本不足 {n_pos}<{cfg['min_positive_to_train']}, 跳过训练"
        logger.warning(summary["reason"])
        return summary

    # ── 时间序列切分: 后 20% 做验证 ──
    split_idx = int(n * (1 - cfg["test_size"]))
    X_train, X_val = X[:split_idx], X[split_idx:]
    y_train, y_val = y[:split_idx], y[split_idx:]

    # 类别不平衡处理
    pos_weight = max(1.0, n_neg / max(n_pos, 1))

    train_data = lgb.Dataset(X_train, label=y_train, feature_name=FEATURE_COLUMNS)
    val_data = lgb.Dataset(X_val, label=y_val, reference=train_data, feature_name=FEATURE_COLUMNS)

    params = {
        "objective": "binary",
        "metric": ["binary_logloss", "auc"],
        "learning_rate": 0.05,
        "num_leaves": 31,
        "min_data_in_leaf": max(10, n // 50),
        "feature_fraction": 0.85,
        "bagging_fraction": 0.85,
        "bagging_freq": 5,
        "scale_pos_weight": pos_weight,
        "verbose": -1,
    }

    booster = lgb.train(
        params,
        train_data,
        num_boost_round=300,
        valid_sets=[train_data, val_data],
        valid_names=["train", "val"],
        callbacks=[
            lgb.early_stopping(stopping_rounds=20, verbose=False),
            lgb.log_evaluation(period=0),
        ],
    )

    # 评估
    y_pred_val = booster.predict(X_val, num_iteration=booster.best_iteration)
    try:
        from sklearn.metrics import roc_auc_score, average_precision_score
        auc = float(roc_auc_score(y_val, y_pred_val)) if len(set(y_val)) > 1 else None
        ap = float(average_precision_score(y_val, y_pred_val)) if len(set(y_val)) > 1 else None
    except ImportError:
        auc = ap = None

    # 保存
    os.makedirs(cfg["model_dir"], exist_ok=True)
    model_path = os.path.join(cfg["model_dir"], cfg["model_filename"])
    meta_path = os.path.join(cfg["model_dir"], cfg["metadata_filename"])
    booster.save_model(model_path)
    meta = {
        "trained_at": summary["trained_at"],
        "samples": int(n),
        "positive": n_pos,
        "negative": n_neg,
        "best_iteration": int(booster.best_iteration or 0),
        "feature_columns": FEATURE_COLUMNS,
        "val_auc": auc,
        "val_ap": ap,
        "params": params,
        "version": "v32.0",
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    summary.update({
        "ok": True,
        "model_path": model_path,
        "best_iteration": int(booster.best_iteration or 0),
        "val_auc": auc,
        "val_ap": ap,
    })
    logger.info(
        f"✅ 模型训练完成: 样本={n} 正/负={n_pos}/{n_neg} | "
        f"AUC={auc} AP={ap} | 保存到 {model_path}"
    )
    return summary


# ════════════════════════════════════════════════════════════
#  推理器 (主接口)
# ════════════════════════════════════════════════════════════

class YogaPreFilter:
    """L1 LightGBM 粗筛器主接口"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.cfg = {**DEFAULT_CONFIG, **(config or {})}
        self._booster = None
        self._meta: Dict[str, Any] = {}
        self._threshold = float(self.cfg["default_threshold"])
        self._loaded = False
        self._tried_load = False
        self._last_predict_source = "neutral"

    # ─── 模型加载 (懒加载 + 失败旁通) ─────────────────

    def _ensure_loaded(self) -> bool:
        if self._loaded:
            return True
        if self._tried_load:
            return False
        self._tried_load = True

        try:
            import lightgbm as lgb
        except ImportError:
            logger.warning("lightgbm 未安装,L1 粗筛旁通")
            return False

        model_path = os.path.join(self.cfg["model_dir"], self.cfg["model_filename"])
        meta_path = os.path.join(self.cfg["model_dir"], self.cfg["metadata_filename"])

        if not os.path.exists(model_path):
            logger.info("L1 模型尚未训练,粗筛旁通(此为冷启动正常状态)")
            return False

        try:
            self._booster = lgb.Booster(model_file=model_path)
        except Exception as e:
            logger.warning(f"L1 模型加载失败,旁通: {e}")
            return False

        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                self._meta = json.load(f)
        except Exception:
            self._meta = {}

        # 校验特征数
        try:
            n_feat = self._booster.num_feature()
            if n_feat != NUM_FEATURES:
                logger.warning(
                    f"特征数不匹配 (model={n_feat}, code={NUM_FEATURES}),需要重新训练。L1 暂时旁通。"
                )
                return False
        except Exception:
            pass

        # 阈值动态调整
        if self.cfg.get("auto_threshold"):
            self._threshold = self._compute_dynamic_threshold()

        self._loaded = True
        logger.info(
            f"✅ L1 模型已加载: AUC={self._meta.get('val_auc')} | "
            f"threshold={self._threshold:.3f} | trained_at={self._meta.get('trained_at')}"
        )
        return True

    def _compute_dynamic_threshold(self) -> float:
        """根据近 N 日 truth 胜率动态调整阈值"""
        cfg = self.cfg
        try:
            files = sorted(glob.glob(os.path.join(cfg["ml_samples_dir"], "*.jsonl")))
            cutoff = (date.today() - timedelta(days=cfg["win_rate_lookback_days"])).strftime("%Y%m%d")
            recent_pos = recent_total = 0
            for f in files:
                d = os.path.basename(f).replace(".jsonl", "")
                if d < cutoff:
                    continue
                with open(f, "r", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            row = json.loads(line)
                            label = row.get("labels", {}).get("positive_label")
                            if label is None:
                                continue
                            recent_total += 1
                            if float(label) >= 1.0:
                                recent_pos += 1
                        except Exception:
                            continue
            if recent_total < 30:
                return float(cfg["default_threshold"])

            win_rate = recent_pos / recent_total
            base = float(cfg["default_threshold"])
            if win_rate < cfg["tighten_below"]:
                base = min(cfg["max_threshold"], base + 0.05)
            elif win_rate > cfg["loosen_above"]:
                base = max(cfg["min_threshold"], base - 0.03)
            logger.info(
                f"🌡️ 阈值自适应: 近{cfg['win_rate_lookback_days']}天胜率={win_rate:.2%}, "
                f"threshold→{base:.3f}"
            )
            return base
        except Exception as e:
            logger.warning(f"动态阈值计算失败,用默认: {e}")
            return float(self.cfg["default_threshold"])

    @property
    def is_ready(self) -> bool:
        return self._ensure_loaded()

    # ─── 推理 ─────────────────────────────────────────

    def predict(
        self,
        candidates: List[Dict[str, Any]],
        env_info: Optional[Dict[str, Any]] = None,
    ) -> List[float]:
        """对候选股列表打分。模型不可用时全部返回 0.5(中性)"""
        if not candidates:
            return []
        if not self._ensure_loaded():
            xgb_scores = self._predict_with_xgb_fallback(candidates, env_info)
            if xgb_scores is not None:
                self._last_predict_source = "xgb_fallback"
                return xgb_scores
            heuristic_scores = self._predict_with_heuristic_fallback(candidates, env_info)
            self._last_predict_source = "heuristic_fallback"
            return heuristic_scores

        X = np.vstack([build_feature_vector(c, env_info) for c in candidates])
        try:
            best_iter = self._meta.get("best_iteration") or 0
            if best_iter > 0:
                preds = self._booster.predict(X, num_iteration=best_iter)
            else:
                preds = self._booster.predict(X)
            self._last_predict_source = "lightgbm"
            return [float(p) for p in preds]
        except Exception as e:
            logger.warning(f"推理失败,全部旁通(中性0.5): {e}")
            self._last_predict_source = "neutral"
            return [0.5] * len(candidates)

    def _predict_with_xgb_fallback(
        self,
        candidates: List[Dict[str, Any]],
        env_info: Optional[Dict[str, Any]] = None,
    ) -> Optional[List[float]]:
        """LightGBM 不可用时，用已训练 XGBoost 门禁模型承担冷启动粗筛。"""
        try:
            import json as _json
            from yoga_xgb_trainer import META_PATH
            if os.path.exists(META_PATH):
                with open(META_PATH, "r", encoding="utf-8") as f:
                    meta = _json.load(f)
                auc = meta.get("metrics", {}).get("auc_test")
                if auc is not None and float(auc) < 0.55:
                    return None
            from yoga_features import build_features, FEATURE_NAMES
            from yoga_xgb_trainer import predict_proba
        except Exception:
            return None

        scores: List[float] = []
        for c in candidates:
            try:
                dq = _safe_float(c.get("lupm_data_quality"), 0.0)
                feats = build_features({
                    "ts_code": c.get("ts_code"),
                    "name": c.get("name"),
                    "volume_ratio": c.get("volume_ratio"),
                    "consecutive_limits": c.get("consecutive_limits"),
                    "market_temperature": (env_info or {}).get("env_score") or (env_info or {}).get("regime_score"),
                    "seal_probability": _safe_float(c.get("lupm_score"), 0.0) / 100.0 if dq >= 0.5 else 0.0,
                    "dragon_tiger_seat_score": _safe_float((c.get("score_detail") or {}).get("dragon_tiger"), 0.0) / 100.0,
                    "narrative_layer": c.get("narrative_layer"),
                    "ai_verdict": c.get("action") or c.get("source") or "",
                })
                p = predict_proba([feats[k] for k in FEATURE_NAMES])
                if p is None:
                    return None
                scores.append(float(p))
            except Exception:
                return None
        return scores

    def _predict_with_heuristic_fallback(
        self,
        candidates: List[Dict[str, Any]],
        env_info: Optional[Dict[str, Any]] = None,
    ) -> List[float]:
        """模型不可用或质量不足时的透明本地分数，避免 L1 完全空转。"""
        scores: List[float] = []
        for c in candidates:
            inst = _safe_float(c.get("inst_score"), 0.0)
            factor = _safe_float(c.get("factor_score"), 0.0)
            kpl = _safe_float(c.get("kpl_score"), 0.0)
            narrative = _safe_float(c.get("narrative_bonus"), 0.0)
            concept = _safe_float(c.get("concept_bonus"), 0.0)
            prefilter = _safe_float(c.get("prefilter_score"), 0.5)
            if prefilter > 1:
                prefilter = prefilter / 100.0

            dq = _safe_float(c.get("lupm_data_quality"), 0.0)
            lupm_adj = 0.0
            if dq >= 0.5:
                lupm_adj = (_safe_float(c.get("lupm_score"), 50.0) - 50.0) / 100.0

            flags = " ".join(str(x) for x in (c.get("inst_flags") or []))
            penalty = 0.0
            if c.get("lupm_veto"):
                penalty += 0.25
            if c.get("score_detail", {}).get("unlock_risky"):
                penalty += 0.15
            if "负面" in flags or "避免板块" in flags or "过热" in flags:
                penalty += 0.10

            raw = (
                0.35 * max(0.0, min(inst / 100.0, 1.0))
                + 0.15 * max(0.0, min(factor / 30.0, 1.0))
                + 0.15 * max(0.0, min(kpl / 100.0, 1.0))
                + 0.10 * max(-0.2, min(lupm_adj, 0.3))
                + 0.10 * max(-0.2, min(narrative / 10.0, 0.5))
                + 0.05 * max(-0.1, min(concept / 10.0, 0.5))
                + 0.10 * max(0.0, min(prefilter, 1.0))
                - penalty
            )
            scores.append(float(max(0.05, min(0.95, raw))))
        return scores

    def filter(
        self,
        candidates: List[Dict[str, Any]],
        env_info: Optional[Dict[str, Any]] = None,
        min_keep: Optional[int] = None,
        max_keep: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        粗筛:
          - 写入 prefilter_score 到每个 candidate
          - 按 score 降序排,score >= threshold 的全留
          - 保底 min_keep (即使全部低于阈值,也保留 Top min_keep)
          - 上限 max_keep (避免阈值过松导致候选爆炸)
        """
        if not candidates:
            return []

        scores = self.predict(candidates, env_info)
        for c, s in zip(candidates, scores):
            c["prefilter_score"] = round(float(s), 4)

        if self._last_predict_source == "neutral":
            # 模型未就绪,直接旁通
            for c in candidates:
                c.setdefault("prefilter_status", "bypass_no_model")
            return candidates

        ranked = sorted(candidates, key=lambda x: x.get("prefilter_score", 0.5), reverse=True)
        threshold = self._threshold

        survived = [c for c in ranked if c.get("prefilter_score", 0) >= threshold]

        # 保底 / 上限
        keep_min = int(min_keep if min_keep is not None else self.cfg["min_keep_swing"])
        if len(survived) < keep_min:
            survived = ranked[:keep_min]
        if max_keep is not None and len(survived) > max_keep:
            survived = survived[:max_keep]

        for c in survived:
            if self._last_predict_source == "lightgbm":
                c["prefilter_status"] = "passed"
            elif self._last_predict_source == "xgb_fallback":
                c["prefilter_status"] = "passed_xgb_fallback"
            else:
                c["prefilter_status"] = "passed_heuristic_fallback"
        rejected = [c for c in ranked if c not in survived]
        for c in rejected:
            if self._last_predict_source == "lightgbm":
                c["prefilter_status"] = "rejected"
            elif self._last_predict_source == "xgb_fallback":
                c["prefilter_status"] = "rejected_xgb_fallback"
            else:
                c["prefilter_status"] = "rejected_heuristic_fallback"

        n_in = len(candidates)
        n_out = len(survived)
        avg_in = float(np.mean([c.get("prefilter_score", 0.5) for c in candidates]))
        avg_out = float(np.mean([c.get("prefilter_score", 0.5) for c in survived])) if survived else 0
        logger.info(
            f"🎯 L1 粗筛: {n_in} → {n_out} | threshold={threshold:.3f} | "
            f"source={self._last_predict_source} | score 均值 全体={avg_in:.3f} 留下={avg_out:.3f}"
        )
        return survived

    # ─── 状态 ─────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        return {
            "ready": self.is_ready,
            "model_path": os.path.join(self.cfg["model_dir"], self.cfg["model_filename"]),
            "threshold": self._threshold,
            "metadata": self._meta,
            "feature_count": NUM_FEATURES,
            "last_predict_source": self._last_predict_source,
            "xgb_fallback_available": os.path.exists(os.path.join(BASE_PATH, "models", "yoga_xgb_t2_3pct.json")),
        }


# ════════════════════════════════════════════════════════════
#  全局单例 + Pipeline 接入
# ════════════════════════════════════════════════════════════

_singleton: Optional[YogaPreFilter] = None


def get_prefilter() -> YogaPreFilter:
    global _singleton
    if _singleton is None:
        _singleton = YogaPreFilter()
    return _singleton


def apply_prefilter(
    candidates: List[Dict[str, Any]],
    env_info: Optional[Dict[str, Any]] = None,
    min_keep: Optional[int] = None,
    max_keep: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """供 stock_pipeline.filter_and_rank 直接调用"""
    return get_prefilter().filter(candidates, env_info=env_info,
                                   min_keep=min_keep, max_keep=max_keep)


# ════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════

def _cli_status():
    pf = get_prefilter()
    st = pf.status()
    print(json.dumps(st, ensure_ascii=False, indent=2))

    # 样本统计
    samples_dir = DEFAULT_CONFIG["ml_samples_dir"]
    summary_path = os.path.join(samples_dir, "_summary.json")
    if os.path.exists(summary_path):
        with open(summary_path, "r", encoding="utf-8") as f:
            print("\n--- 样本汇总 ---")
            print(f.read())


def _cli_train():
    summary = train_model()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def _cli_test():
    print("=" * 60)
    print("  YOGA Pre-Filter 自测")
    print("=" * 60)

    pf = get_prefilter()
    print(f"模型就绪: {pf.is_ready}")

    samples = [
        {
            "ts_code": "TEST.A.SH",
            "name": "强共振+高分",
            "source": "trend_rider_hunter_catalyst_hunter",
            "recall_path_count": 3,
            "inst_score": 78,
            "factor_score": 12,
            "kpl_score": 60,
            "lupm_score": 70,
            "lupm_data_quality": 0.9,
            "pct_chg": 5.2,
            "is_prev_zt": True,
            "turnover_rate": 6.0,
            "volume_ratio": 1.8,
        },
        {
            "ts_code": "TEST.B.SH",
            "name": "单源 + 风险标记",
            "source": "narrative_mining",
            "recall_path_count": 1,
            "inst_score": 30,
            "factor_score": 0,
            "kpl_score": 5,
            "lupm_score": 25,
            "inst_flags": ["⚠️避免板块(光伏)", "📰负面舆情(-6)"],
            "pct_chg": 8.5,
            "turnover_rate": 12.0,
        },
        {
            "ts_code": "TEST.C.SH",
            "name": "中等",
            "source": "hunter",
            "recall_path_count": 1,
            "inst_score": 55,
            "factor_score": 4,
            "kpl_score": 20,
            "lupm_score": 50,
            "pct_chg": 2.1,
            "turnover_rate": 3.0,
        },
    ]
    env = {"env_score": 65, "regime_score": 60}
    survived = pf.filter(samples, env_info=env, min_keep=2, max_keep=3)
    for c in samples:
        print(f"\n  📌 {c['name']} ({c['ts_code']})")
        print(f"     prefilter_score={c.get('prefilter_score')} status={c.get('prefilter_status')}")
    print(f"\n留下 {len(survived)} 只: {[c['name'] for c in survived]}")


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "status":
        _cli_status()
        return 0
    if cmd == "train":
        _cli_train()
        return 0
    if cmd == "test":
        _cli_test()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
