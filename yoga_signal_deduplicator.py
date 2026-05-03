#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧹 yoga_signal_deduplicator.py — V32 信号语义聚类中间件
============================================================
目的:
  在新闻雷达 / 盘中异动 / 板块共振等高频信号送入 AI Brain 之前,
  做语义级去重,把"同一事件的多种表述"合并为一个簇,只放行 1 条。

预期收益:
  - AI Brain 调用量下降 50%~70%
  - 解决 V31 频发的 "Budget Block" 问题
  - 推送侧也能直接复用 (避免重复推送同一异动)

设计原则:
  1. 永不阻塞主流程: 编码器加载失败 → 自动降级到关键词去重
  2. 全部本地推理: 默认 bge-small-zh (97MB), 不调用任何远端 API
  3. 状态自管理: deque 滑窗 + 自动 GC, 内存占用恒定
  4. 接口最小化: should_forward(signal) → Optional[signal]

接入位置 (建议):
  - yoga_engine_intel.run_news_radar 前置
  - yoga_engine_intel.run_intraday_radar 前置
  - jaeger_live_sentry 中 KPL 雷达事件去重
  - yoga_brain_v3 中 alert 信号合并

CLI:
  python3 yoga_signal_deduplicator.py test       # 自测
  python3 yoga_signal_deduplicator.py status     # 查看缓冲区状态
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import time
import logging
import hashlib
import re
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("YOGA_SIG_DEDUP")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][SIG_DEDUP] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  配置
# ════════════════════════════════════════════════════════════

DEFAULT_CONFIG = {
    # 语义相似度门槛
    "similarity_threshold": 0.82,
    # 滑窗保留时长(分钟)
    "window_minutes": 15,
    # 最大缓冲条数(防内存溢出)
    "max_buffer_size": 300,
    # 编码器模型
    "encoder_model": "BAAI/bge-small-zh-v1.5",
    # 编码器降级文本长度阈值(字符)
    "encode_max_chars": 512,
    # 持久化路径
    "stats_path": os.path.join(BASE_PATH, "track", "signal_dedup_stats.json"),
    # 关键词降级模式 (encoder 不可用时使用)
    "fallback_keyword_overlap_ratio": 0.55,
}


# ════════════════════════════════════════════════════════════
#  编码器封装 (懒加载 + 自动降级)
# ════════════════════════════════════════════════════════════

class _Encoder:
    """语义编码器,优先 sentence-transformers, 不可用时降级为关键词向量"""

    def __init__(self, model_name: str = DEFAULT_CONFIG["encoder_model"]):
        self.model_name = model_name
        self._st_model = None
        self._mode = "lazy"   # lazy | sentence_transformers | keyword_fallback
        self._loaded_at = None

    def _try_load_st(self) -> bool:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            logger.warning("sentence-transformers 未安装,降级到关键词模式")
            return False
        try:
            self._st_model = SentenceTransformer(self.model_name)
            self._mode = "sentence_transformers"
            self._loaded_at = time.time()
            logger.info(f"✅ 语义编码器已加载: {self.model_name}")
            return True
        except Exception as e:
            logger.warning(f"语义编码器加载失败({e}),降级到关键词模式")
            return False

    def _ensure_loaded(self):
        if self._mode == "lazy":
            ok = self._try_load_st()
            if not ok:
                self._mode = "keyword_fallback"

    @property
    def mode(self) -> str:
        self._ensure_loaded()
        return self._mode

    def encode(self, text: str) -> np.ndarray:
        """返回 L2 归一化向量"""
        self._ensure_loaded()
        text = (text or "").strip()[:DEFAULT_CONFIG["encode_max_chars"]]
        if not text:
            return np.zeros(384, dtype=np.float32)

        if self._mode == "sentence_transformers":
            try:
                vec = self._st_model.encode(text, normalize_embeddings=True)
                return np.asarray(vec, dtype=np.float32)
            except Exception as e:
                logger.warning(f"st 编码失败,本次降级到 keyword: {e}")

        # 关键词向量 (降级)
        return self._keyword_vector(text)

    @staticmethod
    def _keyword_vector(text: str, dim: int = 384) -> np.ndarray:
        """
        关键词降级:抽取关键词 → 哈希散列到 dim 维 → L2 归一化
        虽然语义能力远弱于 sentence-transformer, 但对"几乎相同标题"
        类型的去重(实际场景中占 70%+) 仍然有效。
        """
        # 简易中文分词:抽取 2-4 字短语 + 数字 + 英文
        tokens = re.findall(r"[\u4e00-\u9fa5]{2,4}|[a-zA-Z]{2,}|\d+", text)
        if not tokens:
            return np.zeros(dim, dtype=np.float32)
        vec = np.zeros(dim, dtype=np.float32)
        for tok in tokens:
            h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
            idx = h % dim
            sign = 1.0 if (h >> 16) % 2 == 0 else -1.0
            vec[idx] += sign
        norm = np.linalg.norm(vec)
        if norm > 1e-9:
            vec /= norm
        return vec


# ════════════════════════════════════════════════════════════
#  主中间件
# ════════════════════════════════════════════════════════════

class SignalDeduplicator:
    """
    信号语义去重中间件

    使用方式:
        dedup = SignalDeduplicator()
        result = dedup.should_forward({
            "id": "news_001",
            "headline": "光伏板块集体拉升",
            "category": "sector_anomaly",
            "symbol": "",                # 可选
        })
        if result is None:
            # 该信号被去重抑制,跳过 AI 调用
            continue
        # 否则 result 是带 cluster_size 等元信息的原 signal
        ai_call(result)
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = {**DEFAULT_CONFIG, **(config or {})}
        self.threshold = float(self.config["similarity_threshold"])
        self.window = timedelta(minutes=int(self.config["window_minutes"]))
        self.max_buffer = int(self.config["max_buffer_size"])

        self._encoder = _Encoder(self.config["encoder_model"])
        # 缓冲区:每条 = (ts: datetime, sid: str, emb: np.ndarray, payload: dict)
        self._buffer: deque = deque()

        # 统计
        self._stats = {
            "total_in": 0,
            "forwarded": 0,
            "suppressed": 0,
            "cluster_count": 0,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # ─── 内部工具 ──────────────────────────────────────────

    @staticmethod
    def _cosine(a: np.ndarray, b: np.ndarray) -> float:
        denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9
        return float(np.dot(a, b) / denom)

    def _gc(self, now: datetime):
        """滑窗清理 + 容量裁剪"""
        while self._buffer and (now - self._buffer[0][0]) > self.window:
            self._buffer.popleft()
        # 容量裁剪
        while len(self._buffer) > self.max_buffer:
            self._buffer.popleft()

    @staticmethod
    def _build_text(signal: Dict[str, Any]) -> str:
        """从信号中拼出待编码的核心文本"""
        parts = []
        for key in ("headline", "title", "summary", "content", "message"):
            v = signal.get(key)
            if v:
                parts.append(str(v))
        # 个股相关信号补上 symbol/name 增强区分度
        sym = signal.get("symbol") or signal.get("ts_code") or signal.get("code")
        name = signal.get("name")
        if sym:
            parts.append(str(sym))
        if name:
            parts.append(str(name))
        cat = signal.get("category") or signal.get("type") or signal.get("alert_type")
        if cat:
            parts.append(str(cat))
        text = " | ".join(p for p in parts if p)
        return text or json.dumps(signal, ensure_ascii=False)[:200]

    @staticmethod
    def _signal_id(signal: Dict[str, Any], text: str) -> str:
        sid = signal.get("id")
        if sid:
            return str(sid)
        return hashlib.md5(text.encode("utf-8")).hexdigest()[:16]

    # ─── 公开 API ──────────────────────────────────────────

    def should_forward(self, signal: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        判断信号是否应送入下游(AI Brain / 推送)。
        - 返回 None  : 被去重抑制(下游不应再处理)
        - 返回 dict  : 原 signal + 附加 _dedup_meta 字段
        """
        if not isinstance(signal, dict):
            return None

        self._stats["total_in"] += 1

        text = self._build_text(signal)
        if not text.strip():
            # 空文本不去重,直接放行
            self._stats["forwarded"] += 1
            return signal

        now = datetime.now()
        self._gc(now)

        try:
            emb = self._encoder.encode(text)
        except Exception as e:
            logger.warning(f"编码失败,降级直接放行: {e}")
            self._stats["forwarded"] += 1
            return signal

        # 在窗口内查找最相似簇代表
        best_sim = -1.0
        best_idx = -1
        for i, (_ts, _sid, prev_emb, _payload) in enumerate(self._buffer):
            sim = self._cosine(emb, prev_emb)
            if sim > best_sim:
                best_sim = sim
                best_idx = i

        if best_idx >= 0 and best_sim >= self.threshold:
            # 命中已有簇 → 抑制
            ts, sid, prev_emb, payload = self._buffer[best_idx]
            payload["cluster_size"] = int(payload.get("cluster_size", 1)) + 1
            payload["last_seen"] = now.isoformat()
            payload["last_member_text"] = text[:120]
            self._stats["suppressed"] += 1
            logger.info(
                f"🧹 [SUPPRESS] sim={best_sim:.3f} cluster={payload['cluster_size']} | "
                f"head={text[:60]}"
            )
            return None

        # 新簇 → 放行
        sid = self._signal_id(signal, text)
        meta = {
            "cluster_id": sid,
            "cluster_size": 1,
            "first_seen": now.isoformat(),
            "encoder_mode": self._encoder.mode,
            "best_sim_to_existing": round(best_sim, 3) if best_idx >= 0 else None,
        }
        payload = {**signal, "_dedup_meta": meta, "cluster_size": 1}
        self._buffer.append((now, sid, emb, payload))
        self._stats["forwarded"] += 1
        self._stats["cluster_count"] += 1
        return payload

    def filter_batch(
        self, signals: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        批处理: 返回 (forwarded, suppressed_originals)
        suppressed_originals 仅用于审计,不再下发。
        """
        forwarded: List[Dict[str, Any]] = []
        suppressed: List[Dict[str, Any]] = []
        for sig in signals or []:
            r = self.should_forward(sig)
            if r is None:
                suppressed.append(sig)
            else:
                forwarded.append(r)
        return forwarded, suppressed

    # ─── 状态 / 持久化 ────────────────────────────────────

    def stats(self) -> Dict[str, Any]:
        s = dict(self._stats)
        s.update({
            "buffer_size": len(self._buffer),
            "encoder_mode": self._encoder.mode,
            "threshold": self.threshold,
            "window_minutes": int(self.config["window_minutes"]),
            "suppression_rate": round(
                self._stats["suppressed"] / max(self._stats["total_in"], 1), 4
            ),
        })
        return s

    def save_stats(self, path: Optional[str] = None) -> bool:
        path = path or self.config["stats_path"]
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.stats(), f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            logger.warning(f"保存统计失败: {e}")
            return False

    def reset(self):
        self._buffer.clear()
        self._stats = {
            "total_in": 0,
            "forwarded": 0,
            "suppressed": 0,
            "cluster_count": 0,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }


# ════════════════════════════════════════════════════════════
#  全局单例 (推荐使用)
# ════════════════════════════════════════════════════════════

_singleton: Optional[SignalDeduplicator] = None


def get_deduplicator(config: Optional[Dict[str, Any]] = None) -> SignalDeduplicator:
    global _singleton
    if _singleton is None:
        _singleton = SignalDeduplicator(config)
    return _singleton


# 便捷函数 (供其他模块直接调用)
def should_forward(signal: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return get_deduplicator().should_forward(signal)


def filter_batch(signals: List[Dict[str, Any]]):
    return get_deduplicator().filter_batch(signals)


# ════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════

def _self_test():
    print("=" * 60)
    print("  YOGA SignalDeduplicator 自测")
    print("=" * 60)
    dedup = SignalDeduplicator({"similarity_threshold": 0.75})

    samples = [
        {"id": "n1", "headline": "光伏板块今日大幅拉升,隆基绿能涨停"},
        {"id": "n2", "headline": "光伏概念股集体爆发,通威股份冲高"},
        {"id": "n3", "headline": "光伏龙头隆基绿能封板"},
        {"id": "n4", "headline": "央行下调MLF利率10个基点"},
        {"id": "n5", "headline": "MLF利率下调10BP,流动性趋于宽松"},
        {"id": "n6", "headline": "新能源汽车销量超预期"},
    ]

    for s in samples:
        r = dedup.should_forward(s)
        verdict = "✅ FWD" if r else "🧹 SUP"
        print(f"  {verdict}  {s['headline']}")

    print("\n--- 统计 ---")
    print(json.dumps(dedup.stats(), ensure_ascii=False, indent=2))


def main(argv: List[str]) -> int:
    if len(argv) < 2 or argv[1] == "test":
        _self_test()
        return 0
    if argv[1] == "status":
        print(json.dumps(get_deduplicator().stats(), ensure_ascii=False, indent=2))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
