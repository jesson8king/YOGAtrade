#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_xgb_trainer.py — V29 数据飞轮 · XGBoost 训练 + 持久化

目标：
  从 training_data/ml_samples/*.jsonl 训练一个 P(t2_pct >= 3%) 二分类模型，
  作为 BUY 门禁的额外一道闸门（与 math_veto / AI 看多 共同投票）。

输入：13 维特征向量（FEATURE_NAMES 来自 yoga_features.py）
标签：positive_label = 1.0  (T+2 真实涨幅 ≥ 3%)
      positive_label = 0.0  (其它)

模型存放：
  models/yoga_xgb_t2_3pct.json     — XGBoost booster 序列化
  models/yoga_xgb_meta.json        — 元数据（训练时间/特征名/cv 指标）

训练 pipeline：
  1. load_dataset()      — 拼接 ml_samples 全部带 positive_label 的样本
  2. _split()            — 80/20 时间序列拆分（避免未来信息泄漏）
  3. train()             — XGBoost 二分类
  4. evaluate()          — 输出 AUC / acc / win_rate@P>0.6 / 样本量
  5. _persist()          — 保存 booster + meta

CLI:
  python3 yoga_xgb_trainer.py train [--min-samples N]
  python3 yoga_xgb_trainer.py status
  python3 yoga_xgb_trainer.py predict <ts_code>   # 用最新一条 shadow_quant 测一发
"""
from __future__ import annotations

import os
import sys
import json
import glob
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from yoga_runtime import write_task_status

BASE = os.environ.get(
    "YOGA_BASE_PATH",
    os.path.dirname(os.path.abspath(__file__)),
)
TRAIN_DIR = os.path.join(BASE, "training_data")
ML_DIR = os.path.join(TRAIN_DIR, "ml_samples")
MODELS_DIR = os.path.join(BASE, "models")
MODEL_PATH = os.path.join(MODELS_DIR, "yoga_xgb_t2_3pct.json")
META_PATH = os.path.join(MODELS_DIR, "yoga_xgb_meta.json")
CANDIDATE_MODEL_PATH = os.path.join(MODELS_DIR, "yoga_xgb_t2_3pct.candidate.json")
CANDIDATE_META_PATH = os.path.join(MODELS_DIR, "yoga_xgb_candidate_meta.json")
TRACK = os.path.join(BASE, "track")
SHADOW_QUANT_DIR = os.path.join(TRACK, "shadow_quant")

MIN_SAMPLES_DEFAULT = 30
MIN_POSITIVE_DEFAULT = 5
THRESHOLD_DEFAULT = 0.6  # P(t2≥3%) 触发 BUY 门禁的阈值
MIN_PROMOTION_AUC = 0.55  # 低于该验证 AUC 的模型只落候选, 不接管 BUY 门禁

MODULE = "XGB"


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{MODULE}] {msg}", flush=True)


def _load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows


def load_dataset() -> Tuple[List[List[float]], List[float], List[Dict[str, Any]]]:
    """汇总 ml_samples 全部带 positive_label 的样本。"""
    files = sorted(glob.glob(os.path.join(ML_DIR, "*.jsonl")))
    X: List[List[float]] = []
    y: List[float] = []
    meta_rows: List[Dict[str, Any]] = []
    for f in files:
        for r in _load_jsonl(f):
            label = r.get("labels", {}).get("positive_label")
            if label is None:
                continue
            vec = r.get("feature_vector")
            if not vec or not isinstance(vec, list):
                continue
            X.append([float(v) for v in vec])
            y.append(float(label))
            meta_rows.append({
                "date": r.get("date", os.path.basename(f).replace(".jsonl", "")),
                "ts_code": r.get("ts_code"),
                "name": r.get("name"),
                "t1_pct": r.get("labels", {}).get("t1_pct"),
                "t2_pct": r.get("labels", {}).get("t2_pct"),
            })
    return X, y, meta_rows


def _time_series_split(
    X: List[List[float]],
    y: List[float],
    meta: List[Dict[str, Any]],
    test_ratio: float = 0.2,
) -> Tuple[Any, Any, Any, Any]:
    """按 date 升序时间序列拆分（避免未来泄漏）。"""
    import numpy as np
    order = sorted(range(len(meta)), key=lambda i: str(meta[i].get("date", "")))
    Xs = [X[i] for i in order]
    ys = [y[i] for i in order]
    cut = int(len(Xs) * (1 - test_ratio))
    if cut < 1:
        cut = max(1, len(Xs) - 1)
    return (
        np.asarray(Xs[:cut], dtype=np.float32),
        np.asarray(ys[:cut], dtype=np.float32),
        np.asarray(Xs[cut:], dtype=np.float32),
        np.asarray(ys[cut:], dtype=np.float32),
    )


def train(
    min_samples: int = MIN_SAMPLES_DEFAULT,
    min_positive: int = MIN_POSITIVE_DEFAULT,
    min_promotion_auc: float = MIN_PROMOTION_AUC,
) -> Dict[str, Any]:
    """训练 XGBoost 二分类。"""
    X, y, meta = load_dataset()
    n_total = len(X)
    n_pos = int(sum(y))
    _log(f"载入样本: {n_total} (正 {n_pos} / 负 {n_total - n_pos})")

    if n_total < min_samples:
        msg = f"样本不足 {n_total} < {min_samples}, 跳过训练"
        _log(f"⚠️ {msg}")
        return {"trained": False, "reason": msg, "samples": n_total}
    if n_pos < min_positive:
        msg = f"正例不足 {n_pos} < {min_positive}, 跳过训练（避免类别极度不均衡导致预测器恒返回 0）"
        _log(f"⚠️ {msg}")
        return {"trained": False, "reason": msg, "samples": n_total, "positive": n_pos}

    import xgboost as xgb
    import numpy as np
    from sklearn.metrics import roc_auc_score, accuracy_score

    Xtr, ytr, Xte, yte = _time_series_split(X, y, meta, test_ratio=0.2)

    pos_count = max(int(ytr.sum()), 1)
    neg_count = max(len(ytr) - pos_count, 1)
    spw = float(neg_count) / float(pos_count)

    params = {
        "objective": "binary:logistic",
        "eval_metric": "auc",
        "max_depth": 4,
        "eta": 0.08,
        "subsample": 0.85,
        "colsample_bytree": 0.85,
        "scale_pos_weight": spw,
        "verbosity": 0,
        "tree_method": "hist",
    }
    dtrain = xgb.DMatrix(Xtr, label=ytr)
    if len(Xte) > 0:
        dtest = xgb.DMatrix(Xte, label=yte)
        evals = [(dtrain, "train"), (dtest, "test")]
    else:
        evals = [(dtrain, "train")]

    started = time.time()
    booster = xgb.train(
        params,
        dtrain,
        num_boost_round=300,
        evals=evals,
        early_stopping_rounds=30,
        verbose_eval=False,
    )
    elapsed = round(time.time() - started, 2)

    metrics: Dict[str, Any] = {"train_size": int(len(Xtr)), "test_size": int(len(Xte))}
    try:
        if len(Xte) > 0 and len(set(yte.tolist())) > 1:
            yp_te = booster.predict(dtest)
            metrics["auc_test"] = round(float(roc_auc_score(yte, yp_te)), 4)
            metrics["acc_test"] = round(float(accuracy_score(yte, (yp_te > 0.5).astype(int))), 4)

            mask = yp_te > THRESHOLD_DEFAULT
            if mask.any():
                metrics[f"winrate@P>{THRESHOLD_DEFAULT}_test"] = round(float(yte[mask].mean()), 4)
                metrics[f"hits@P>{THRESHOLD_DEFAULT}_test"] = int(mask.sum())
            else:
                metrics[f"winrate@P>{THRESHOLD_DEFAULT}_test"] = None
                metrics[f"hits@P>{THRESHOLD_DEFAULT}_test"] = 0
        else:
            metrics["auc_test"] = None
    except Exception as e:
        metrics["eval_error"] = str(e)

    from yoga_features import FEATURE_NAMES
    auc_test = metrics.get("auc_test")
    promoted = auc_test is not None and float(auc_test) >= float(min_promotion_auc)
    meta_out = {
        "trained_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "samples": n_total,
        "positive": n_pos,
        "feature_names": list(FEATURE_NAMES),
        "params": params,
        "metrics": metrics,
        "elapsed_seconds": elapsed,
        "version": "V29-XGB-1.0",
        "threshold_default": THRESHOLD_DEFAULT,
        "promotion": {
            "promoted": promoted,
            "min_auc": float(min_promotion_auc),
            "reason": (
                f"auc_test={auc_test} >= {min_promotion_auc}"
                if promoted
                else f"auc_test={auc_test} below promotion floor {min_promotion_auc}"
            ),
        },
    }

    os.makedirs(MODELS_DIR, exist_ok=True)
    booster.save_model(CANDIDATE_MODEL_PATH)
    with open(CANDIDATE_META_PATH, "w", encoding="utf-8") as f:
        json.dump(meta_out, f, ensure_ascii=False, indent=2)

    if promoted:
        booster.save_model(MODEL_PATH)
        with open(META_PATH, "w", encoding="utf-8") as f:
            json.dump(meta_out, f, ensure_ascii=False, indent=2)
    else:
        _log(
            f"⚠️ 候选模型未晋升: AUC={auc_test} < {min_promotion_auc}; "
            f"保留现有 active 模型, 候选写入 {CANDIDATE_MODEL_PATH}"
        )

    _log(
        f"✅ 训练完成 ({elapsed}s) AUC={metrics.get('auc_test')} acc={metrics.get('acc_test')} "
        f"winrate@P>{THRESHOLD_DEFAULT}={metrics.get(f'winrate@P>{THRESHOLD_DEFAULT}_test')} "
        f"promoted={promoted}"
    )
    return {"trained": True, **meta_out}


def status() -> Dict[str, Any]:
    if not os.path.exists(META_PATH):
        out = {"trained": False}
        if os.path.exists(CANDIDATE_META_PATH):
            with open(CANDIDATE_META_PATH, "r", encoding="utf-8") as f:
                out["candidate"] = json.load(f)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return out
    with open(META_PATH, "r", encoding="utf-8") as f:
        m = json.load(f)
    if os.path.exists(CANDIDATE_META_PATH):
        try:
            with open(CANDIDATE_META_PATH, "r", encoding="utf-8") as f:
                m["latest_candidate"] = json.load(f)
        except Exception:
            pass
    print(json.dumps(m, ensure_ascii=False, indent=2))
    return m


_BOOSTER_CACHE: Dict[str, Any] = {"booster": None, "loaded_at": 0.0}


def _load_booster():
    """惰性加载 xgboost booster（缓存避免每次磁盘 IO）。"""
    if _BOOSTER_CACHE["booster"] is not None and time.time() - _BOOSTER_CACHE["loaded_at"] < 600:
        return _BOOSTER_CACHE["booster"]
    if not os.path.exists(MODEL_PATH):
        return None
    import xgboost as xgb
    b = xgb.Booster()
    b.load_model(MODEL_PATH)
    _BOOSTER_CACHE["booster"] = b
    _BOOSTER_CACHE["loaded_at"] = time.time()
    return b


def predict_proba(feature_vector: List[float]) -> Optional[float]:
    """对一个 13 维特征向量返回 P(t2_pct ≥ 3%)。模型未训练 → None。"""
    b = _load_booster()
    if b is None:
        return None
    try:
        import numpy as np
        import xgboost as xgb
        d = xgb.DMatrix(np.asarray([feature_vector], dtype=np.float32))
        p = b.predict(d)
        return float(p[0])
    except Exception as e:
        _log(f"predict 失败: {e}")
        return None


def predict_from_shadow(ts_code: str, date: Optional[str] = None) -> Dict[str, Any]:
    """工具方法：从 shadow_quant/{date}.json 拿到向量并预测。"""
    if date is None:
        files = sorted(glob.glob(os.path.join(SHADOW_QUANT_DIR, "*.json")))
        if not files:
            return {"error": "no shadow_quant files"}
        date = os.path.basename(files[-1]).replace(".json", "")
    path = os.path.join(SHADOW_QUANT_DIR, f"{date}.json")
    if not os.path.exists(path):
        return {"error": f"no shadow_quant {date}"}
    with open(path) as f:
        d = json.load(f)
    for r in d.get("rows", []):
        if r.get("ts_code") == ts_code:
            p = predict_proba(r.get("feature_vector"))
            return {
                "date": date,
                "ts_code": ts_code,
                "name": r.get("name"),
                "feature_vector": r.get("feature_vector"),
                "P(t2>=3%)": p,
                "passes_gate": (p or 0.0) >= THRESHOLD_DEFAULT,
            }
    return {"error": f"{ts_code} not in shadow_quant {date}"}


def main(argv: List[str]) -> int:
    try:
        if len(argv) < 2:
            print(__doc__)
            write_task_status("failed", "missing command")
            return 1
        cmd = argv[1]
        if cmd == "train":
            min_s = MIN_SAMPLES_DEFAULT
            min_auc = MIN_PROMOTION_AUC
            if "--min-samples" in argv:
                min_s = int(argv[argv.index("--min-samples") + 1])
            if "--min-promotion-auc" in argv:
                min_auc = float(argv[argv.index("--min-promotion-auc") + 1])
            result = train(min_samples=min_s, min_promotion_auc=min_auc)
            promoted = bool(((result.get("promotion") or {}).get("promoted")))
            trained = bool(result.get("trained"))
            if trained and promoted:
                write_task_status("success", "xgb trainer promoted model", result=result)
            elif trained:
                write_task_status("partial_success", "xgb trainer produced candidate_only model", result=result)
            else:
                write_task_status("skipped", "xgb trainer skipped due to insufficient data", result=result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if cmd == "status":
            result = status()
            write_task_status("success", "xgb status generated", result=result)
            return 0
        if cmd == "predict":
            if len(argv) < 3:
                write_task_status("failed", "missing ts_code for predict")
                print("usage: predict <ts_code> [date]")
                return 1
            date = argv[3] if len(argv) > 3 else None
            result = predict_from_shadow(argv[2], date)
            status_name = "failed" if result.get("error") else "success"
            write_task_status(status_name, "xgb predict completed", result=result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if status_name == "success" else 1
        print(__doc__)
        write_task_status("failed", f"unknown command: {cmd}")
        return 1
    except Exception as exc:
        _log(f"❌ xgb_trainer main 异常: {exc}")
        write_task_status("failed", f"xgb_trainer exception: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
