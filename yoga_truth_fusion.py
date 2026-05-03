#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔗 yoga_truth_fusion.py — 核心反馈真值融合引擎
============================================================
[HP-4] Telegram 反馈闭环与真值合成
将用户的 Telegram 主观反馈与次日的客观价格走势进行“真值合成 (Fused Truth)”，
并将高权重的观测值回馈给 EWMA 演化引擎。
============================================================
"""

import os
import sqlite3
import time
import logging
from typing import Dict, Any

logger = logging.getLogger("yoga.truth_fusion")

BASE_PATH = os.environ.get('YOGA_BASE_PATH', os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_PATH, "data")
DB_PATH = os.path.join(DATA_DIR, "judgement_feedback.db")
ALPHA_SIG = 0.0341

class UserFeedback:
    def __init__(self, verdict: str, user_id: int, ts: int, revised_count: int):
        self.verdict = verdict
        self.user_id = user_id
        self.ts = ts
        self.revised_count = revised_count

def load_user_trust(user_id: int) -> float:
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.execute("SELECT S FROM user_trust WHERE user_id = ?", (user_id,))
            row = cursor.fetchone()
            if row:
                return row[0]
    except Exception as e:
        logger.error(f"Failed to load user trust: {e}")
    return 0.5

def save_user_trust(user_id: int, trust_score: float):
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("""
                INSERT INTO user_trust (user_id, S, n_total, updated)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    S = excluded.S,
                    n_total = n_total + 1,
                    updated = excluded.updated
            """, (user_id, trust_score, int(time.time())))
            conn.commit()
    except Exception as e:
        logger.error(f"Failed to save user trust: {e}")

def update_user_trust(user_id: int, fb_score: float, auto_score: float):
    """每次有自动真值时回过头校准用户的可信度，EWMA"""
    alpha = 0.1  # 半衰期 ~7 次反馈
    agree = 1.0 if fb_score * auto_score > 0 else 0.0
    trust = load_user_trust(user_id)
    new_trust = (1 - alpha) * trust + alpha * agree
    save_user_trust(user_id, new_trust)

def get_user_feedback(signal_id: str) -> UserFeedback | None:
    try:
        with sqlite3.connect(DB_PATH) as conn:
            # 简化：取最新的一条记录，如果不止一个用户，可以加权，此处单用户优先
            cursor = conn.execute(
                "SELECT verdict, user_id, ts, revised_count FROM judgement_feedback WHERE signal_id = ? ORDER BY ts DESC LIMIT 1",
                (signal_id,)
            )
            row = cursor.fetchone()
            if row:
                return UserFeedback(verdict=row[0], user_id=row[1], ts=row[2], revised_count=row[3])
    except Exception:
        pass
    return None

def get_auto_truth(signal_id: str) -> Dict[str, Any]:
    """
    Mock / Fetch auto truth based on T+1 closing price.
    In a real scenario, this reads from judgement_log.
    """
    # TODO: 实现自动真值从 judgement_log 读取
    return {"score": 0.0, "confidence": 0.0, "source": "auto_mock"}

def load_signal(signal_id: str) -> Dict[str, Any]:
    """
    Load original signal details from judgement_log or mock.
    """
    return {"action": "BUY", "strategy_id": "v30_main"}

def resolve_conflict(auto: dict, user_score: float, user_conf: float, fb: UserFeedback, signal_id: str) -> dict:
    sig = load_signal(signal_id)
    
    # 规则 1: 时间窗口 - 用户当日内反馈才有效
    age_hours = (time.time() - fb.ts) / 3600
    if age_hours > 24:
        auto_copy = auto.copy()
        auto_copy.update({"source": "auto_user_too_late", "agree": False})
        return auto_copy

    # 规则 2: 行动信号（买/卖）以收盘价为准，但记录分歧
    if sig.get("action") in ("BUY", "SELL", "CLEAR"):
        return {
            "score": auto.get("score", 0) * 0.7,
            "confidence": auto.get("confidence", 0),
            "source": "auto_priority",
            "agree": False,
            "user_disagree_logged": True,
        }

    # 规则 3: 持有/观察类信号 → 用户视角更准
    if sig.get("action") in ("HOLD", "WATCH"):
        return {
            "score": user_score * 0.8,
            "confidence": user_conf,
            "source": "user_priority",
            "agree": False,
        }

    # 规则 4: 系统性分歧检测
    user_trust = load_user_trust(fb.user_id)
    if user_trust < 0.3:
        auto_copy = auto.copy()
        auto_copy.update({"source": "auto_user_untrusted", "agree": False})
        return auto_copy

    # 默认：加权但标记冲突
    auto_score = auto.get("score", 0)
    avg_score = (auto_score + user_score * user_conf * user_trust) / 2
    return {"score": avg_score, "confidence": 0.5, "source": "conflict_avg", "agree": False}

def fuse_truth(signal_id: str) -> Dict[str, Any]:
    auto = get_auto_truth(signal_id)
    fb = get_user_feedback(signal_id)

    if fb is None or fb.verdict == "skip":
        return auto

    user_score_map = {"correct": 1.0, "wrong": -1.0}
    user_score = user_score_map.get(fb.verdict, 0.0)

    user_conf = 0.9 * (0.7 ** fb.revised_count)

    auto_score = auto.get("score", 0.0)
    conflict = (auto_score * user_score < 0) and (abs(auto_score) > 0.3)

    if conflict:
        return resolve_conflict(auto, user_score, user_conf, fb, signal_id)

    w_a = auto.get("confidence", 0.5)
    w_u = user_conf
    fused = 0.0
    if w_a + w_u > 0:
        fused = (auto_score * w_a + user_score * w_u) / (w_a + w_u)
    
    return {"score": fused, "confidence": min(w_a + w_u, 1.0), "source": "fused", "agree": True}

def feed_to_evolution_engine(signal_id: str):
    try:
        from yoga_strategy_evolution import ewma_update, load_ewma_state, save_ewma_state
        from jaeger_core import today
    except ImportError as e:
        logger.error(f"Cannot import evolution engine modules: {e}")
        return

    fused = fuse_truth(signal_id)
    sig = load_signal(signal_id)
    stg = sig.get("strategy_id", "default")
    
    obs_weight = 1.0
    source = fused.get("source", "")
    if source == "fused":
        obs_weight = 1.3
    elif source == "user_priority":
        obs_weight = 1.2
    elif source.startswith("auto"):
        obs_weight = 1.0

    if not fused.get("agree", True):
        obs_weight *= 0.6

    new_obs = {
        "value": fused.get("score", 0.0),
        "weight_raw": obs_weight,
        "meta": {
            "signal_id": signal_id,
            "fusion_source": source,
            "has_user_fb": source != "auto_mock",
        }
    }

    # 读取旧状态
    track_state = load_ewma_state(stg, "signal_track")
    ts_last = track_state.get("ts", "")
    ts_now = today()
    if not ts_last:
        ts_last = ts_now

    # 更新 EWMA
    new_state = ewma_update(
        state=track_state,
        new_obs=new_obs,
        alpha=ALPHA_SIG,
        ts_now=ts_now,
        ts_last=ts_last
    )

    save_ewma_state(stg, "signal_track", new_state)
    logger.info(f"Signal {signal_id} fused & fed to EWMA. New S: {new_state.get('S', 0):.3f}")

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        feed_to_evolution_engine(sys.argv[1])
