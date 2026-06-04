#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🚀 kpl_engine.py — YOGA KPL 数据源主引擎(HTTP + TCP/SSL)
============================================================
为 relay_server.py 提供干净、标准化的 KPL 数据接口。

组件:
  KPLClient          — HTTP 封装(复用现有 kaipanla_client)
  KPLEmotionSocket   — TCP/SSL 长连接(单例 + 自动重连 + 心跳)
  KPLNormalizer      — 字段映射与标准化
  KPLCacheLayer      — TTL 缓存 + jaeger_data_store 持久化兜底
  KPLEngine          — 统一门面(供 relay_server 调用)

设计要点:
  1. 单例 + PID 文件防护:防 Flask 多 worker 重复连接
  2. 后台 daemon 线程驻留 Socket,主进程退出自动回收
  3. 所有外部调用都是非阻塞:Socket 推送的数据存到内存快照
     HTTP 请求方有 RateLimiter + 缓存,避免封号
  4. 统一字段映射:price/amount/buy_vol/sell_vol/seal_money...
  5. Token 失效 / Socket 断开 / 缓冲溢出 → 详细日志 + 企微告警

接入示例(relay_server.py):
  from kpl_engine import get_engine
  eng = get_engine()
  data = eng.snapshot("600519")
  emo = eng.emotion()
  flow = eng.block_flow()
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import time
import ssl
import socket
import struct
import atexit
import logging
import threading
from pathlib import Path
from collections import deque
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

# ─── 项目内依赖(允许失败降级) ─────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl_http
    HAS_KPL_HTTP = True
except Exception:
    HAS_KPL_HTTP = False
    _get_kpl_http = None

try:
    import jaeger_data_store as _store
    HAS_DATA_STORE = True
except Exception:
    HAS_DATA_STORE = False
    _store = None

try:
    from jaeger_core import push_wechat as _core_push
    HAS_CORE_PUSH = True
except Exception:
    HAS_CORE_PUSH = False
    _core_push = None

# ─── 协议层 ─────────────────────────────────────────────
from kpl_codec import (
    PKT_TYPE_LOGIN, PKT_TYPE_EMOTION, PKT_TYPE_HEARTBEAT, PKT_TYPE_HEARTBEAT_ACK, PKT_TYPE_BLOCK,
    HEADER_SIZE,
    pack_packet, try_unpack_one,
    build_login_packet, build_heartbeat_packet,
    build_subscribe_emotion_packet, build_subscribe_block_packet,
    parse_emotion_packet, parse_tlv_stream, EmotionPacket,
)


# ════════════════════════════════════════════════════════════
#  日志
# ════════════════════════════════════════════════════════════

logger = logging.getLogger("KPL_ENGINE")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _fmt = logging.Formatter("%(asctime)s [%(levelname)s][KPL_ENG] %(message)s")
    _sh = logging.StreamHandler()
    _sh.setFormatter(_fmt)
    logger.addHandler(_sh)
    # 同时写文件
    _log_dir = os.path.join(BASE_PATH, "logs")
    os.makedirs(_log_dir, exist_ok=True)
    try:
        _fh = logging.FileHandler(os.path.join(_log_dir, "kpl_engine.log"), encoding="utf-8")
        _fh.setFormatter(_fmt)
        logger.addHandler(_fh)
    except Exception:
        pass


# ════════════════════════════════════════════════════════════
#  配置
# ════════════════════════════════════════════════════════════

DEFAULT_ENGINE_CONFIG = {
    "enable_socket": True,
    "socket_host": "hwsockapp.longhuvip.com",
    "socket_port": 14000,
    "socket_heartbeat_seconds": 25,
    "socket_reconnect_max_seconds": 60,
    "socket_recv_buffer": 65536,
    "socket_max_buffer_size": 1 * 1024 * 1024,   # 1 MB,溢出会强制重连
    "http_rate_limit_per_second": 4,
    "http_rate_limit_burst": 8,
    "cache_ttl": {
        "snapshot": 5,
        "emotion": 3,
        "block_flow": 30,
        "dragon_tiger": 120,
        "limit_up_pool": 10,
    },
    "max_batch_snapshot": 50,
    "alert_webhook_enabled": True,
    "pid_file": os.path.join(BASE_PATH, ".kpl_engine.pid"),
    "socket_login_hex": "",
    "socket_login_hex_file": "",
    "socket_enable_block_stream": False,
    "socket_refresh_emotion_after_heartbeat": True,
}


def _load_config() -> Dict[str, Any]:
    cfg_path = os.path.join(BASE_PATH, "config.json")
    local_cfg_path = os.path.join(BASE_PATH, "config.local.json")
    base = dict(DEFAULT_ENGINE_CONFIG)
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if os.path.exists(local_cfg_path):
            with open(local_cfg_path, "r", encoding="utf-8") as f:
                local_cfg = json.load(f)
        else:
            local_cfg = {}
        engine_cfg = cfg.get("kpl_engine", {})
        engine_cfg = {**engine_cfg, **local_cfg.get("kpl_engine", {})}
        # 浅合并(cache_ttl 单独深合并)
        ttl_merged = {**base["cache_ttl"], **engine_cfg.get("cache_ttl", {})}
        base.update(engine_cfg)
        base["cache_ttl"] = ttl_merged
        auth = {**cfg.get("kaipanla", {}), **local_cfg.get("kaipanla", {})}
        auth["user_id"] = os.environ.get("YOGA_KPL_USER_ID", auth.get("user_id", ""))
        auth["token"] = os.environ.get("YOGA_KPL_TOKEN", auth.get("token", ""))
        auth["device_id"] = os.environ.get("YOGA_KPL_DEVICE_ID", auth.get("device_id", ""))
        base["_kpl_auth"] = auth
    except Exception as e:
        logger.warning(f"配置加载失败,使用默认: {e}")
        base["_kpl_auth"] = {}
    return base


# ════════════════════════════════════════════════════════════
#  RateLimiter (令牌桶)
# ════════════════════════════════════════════════════════════

class _TokenBucket:
    def __init__(self, rate_per_second: float, burst: int):
        self.rate = float(rate_per_second)
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self.last
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                self.last = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return True
                deficit = 1.0 - self.tokens
                wait = deficit / self.rate
            if time.monotonic() + wait > deadline:
                return False
            time.sleep(min(wait, 0.5))


# ════════════════════════════════════════════════════════════
#  缓存层
# ════════════════════════════════════════════════════════════

class KPLCacheLayer:
    """
    TTL 内存缓存 + jaeger_data_store 持久化兜底
    """

    def __init__(self):
        self._mem: Dict[str, tuple] = {}     # key -> (expire_at, payload)
        self._lock = threading.Lock()

    def get(self, key: str, ttl: int) -> Optional[Any]:
        now = time.time()
        with self._lock:
            v = self._mem.get(key)
        if v and v[0] > now:
            return v[1]

        # 兜底:从持久化存储读最近一条
        if HAS_DATA_STORE and _store and hasattr(_store, "kv_get"):
            try:
                cached = _store.kv_get(f"kpl:{key}")
                if cached:
                    if isinstance(cached, str):
                        cached = json.loads(cached)
                    if cached.get("ts", 0) + ttl * 4 > now:  # 持久化用 4倍 TTL 兜底
                        return cached.get("payload")
            except Exception:
                pass
        return None

    def set(self, key: str, payload: Any, ttl: int):
        now = time.time()
        with self._lock:
            self._mem[key] = (now + ttl, payload)

        if HAS_DATA_STORE and _store and hasattr(_store, "kv_set"):
            try:
                _store.kv_set(
                    f"kpl:{key}",
                    json.dumps({"ts": now, "payload": payload}, ensure_ascii=False),
                )
            except Exception:
                pass


# ════════════════════════════════════════════════════════════
#  KPL HTTP 客户端门面
# ════════════════════════════════════════════════════════════

class KPLClient:
    """
    HTTP 数据获取门面,内部复用现有 kaipanla_client。
    在其基础上加:
      - 令牌桶限速
      - 缓存包装
      - 字段标准化
    """

    def __init__(self, engine_cfg: Dict[str, Any], cache: KPLCacheLayer):
        self.cfg = engine_cfg
        self.cache = cache
        self.bucket = _TokenBucket(
            rate_per_second=engine_cfg["http_rate_limit_per_second"],
            burst=engine_cfg["http_rate_limit_burst"],
        )
        self._kpl = _get_kpl_http() if HAS_KPL_HTTP else None

    @property
    def is_ready(self) -> bool:
        return self._kpl is not None

    def _rate(self) -> bool:
        ok = self.bucket.acquire(timeout=5.0)
        if not ok:
            logger.warning("HTTP 限流: 令牌获取超时")
        return ok

    # ─── 个股快照 ───────────────────────────────────────

    def snapshot(self, stock_id: str, force_refresh: bool = False) -> Dict[str, Any]:
        """
        单股实时快照(L2 大单 + 红球 + 竞价)
        返回 KPLNormalizer 标准化后的 dict
        """
        stock_id = str(stock_id).split(".")[0]
        cache_key = f"snap:{stock_id}"
        ttl = self.cfg["cache_ttl"]["snapshot"]

        if not force_refresh:
            cached = self.cache.get(cache_key, ttl)
            if cached:
                cached["_cache_hit"] = True
                return cached

        if not self.is_ready:
            return KPLNormalizer.empty_snapshot(stock_id, reason="kpl_client_unavailable")

        if not self._rate():
            return KPLNormalizer.empty_snapshot(stock_id, reason="rate_limited")

        try:
            l2 = self._kpl.get_l2_big_orders(stock_id, top=20)
            rb = self._kpl.get_red_ball(stock_id)
            au = self._kpl.get_auction_bid(stock_id)
        except Exception as e:
            logger.warning(f"snapshot {stock_id} 获取失败: {e}")
            return KPLNormalizer.empty_snapshot(stock_id, reason=f"http_error: {e}")

        result = KPLNormalizer.normalize_snapshot(stock_id, l2=l2, redball=rb, auction=au)
        self.cache.set(cache_key, result, ttl)
        return result

    def batch_snapshot(self, stock_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        max_n = int(self.cfg["max_batch_snapshot"])
        stock_ids = [str(s).split(".")[0] for s in stock_ids][:max_n]
        out: Dict[str, Dict[str, Any]] = {}
        for sid in stock_ids:
            out[sid] = self.snapshot(sid)
        return out

    # ─── 板块流向 ───────────────────────────────────────

    def block_flow(self) -> Dict[str, Any]:
        cache_key = "block_flow"
        ttl = self.cfg["cache_ttl"]["block_flow"]
        cached = self.cache.get(cache_key, ttl)
        if cached:
            cached["_cache_hit"] = True
            return cached

        if not self.is_ready:
            return {"ok": False, "reason": "kpl_client_unavailable", "data": []}

        if not self._rate():
            return {"ok": False, "reason": "rate_limited", "data": []}

        try:
            anomaly = self._kpl.get_sector_anomaly()
            sector_list = self._kpl.get_sector_list()
        except Exception as e:
            logger.warning(f"block_flow 获取失败: {e}")
            return {"ok": False, "reason": f"http_error: {e}", "data": []}

        result = KPLNormalizer.normalize_block_flow(anomaly, sector_list)
        self.cache.set(cache_key, result, ttl)
        return result

    # ─── 龙虎榜 ─────────────────────────────────────────

    def dragon_tiger(self) -> Dict[str, Any]:
        cache_key = "dragon_tiger"
        ttl = self.cfg["cache_ttl"]["dragon_tiger"]
        cached = self.cache.get(cache_key, ttl)
        if cached:
            cached["_cache_hit"] = True
            return cached

        if not self.is_ready:
            return {"ok": False, "data": []}
        if not self._rate():
            return {"ok": False, "reason": "rate_limited", "data": []}

        try:
            dt = self._kpl.get_dragon_tiger_realtime()
        except Exception as e:
            logger.warning(f"dragon_tiger 失败: {e}")
            return {"ok": False, "reason": f"http_error: {e}", "data": []}

        result = KPLNormalizer.normalize_dragon_tiger(dt)
        self.cache.set(cache_key, result, ttl)
        return result

    # ─── 涨停池 ─────────────────────────────────────────

    def limit_up_pool(self) -> Dict[str, Any]:
        cache_key = "limit_up_pool"
        ttl = self.cfg["cache_ttl"]["limit_up_pool"]
        cached = self.cache.get(cache_key, ttl)
        if cached:
            cached["_cache_hit"] = True
            return cached

        if not self.is_ready:
            return {"ok": False, "data": []}
        if not self._rate():
            return {"ok": False, "reason": "rate_limited", "data": []}

        try:
            pool = self._kpl.get_limit_up_pool()
        except Exception as e:
            return {"ok": False, "reason": f"http_error: {e}", "data": []}

        result = KPLNormalizer.normalize_limit_up_pool(pool)
        self.cache.set(cache_key, result, ttl)
        return result

    def stock_f10_concepts(self, stock_id: str) -> Dict[str, Any]:
        sid = str(stock_id).split(".")[0]
        cache_key = f"stock_f10_concepts:{sid}"
        cached = self.cache.get(cache_key, 3600)
        if cached:
            cached["_cache_hit"] = True
            return cached

        if not self.is_ready:
            return {"ok": False, "stock_id": sid, "reason": "kpl_client_unavailable", "concepts": []}
        if not self._rate():
            return {"ok": False, "stock_id": sid, "reason": "rate_limited", "concepts": []}

        try:
            raw = self._kpl.get_stock_f10_concepts(sid)
        except Exception as e:
            logger.warning(f"stock_f10_concepts {sid} 获取失败: {e}")
            return {"ok": False, "stock_id": sid, "reason": f"http_error: {e}", "concepts": []}

        result = KPLNormalizer.normalize_f10_concepts(sid, raw)
        self.cache.set(cache_key, result, 3600)
        return result


# ════════════════════════════════════════════════════════════
#  字段标准化器
# ════════════════════════════════════════════════════════════

class KPLNormalizer:
    """
    把 KPL 异构字段映射为 YOGA 统一格式:
      price / amount / buy_vol / sell_vol / seal_money / sentiment ...
    """

    @staticmethod
    def empty_snapshot(stock_id: str, reason: str = "") -> Dict[str, Any]:
        return {
            "ok": False,
            "stock_id": stock_id,
            "ts": datetime.now().isoformat(),
            "reason": reason,
            "price": None, "amount": None,
            "buy_vol": None, "sell_vol": None,
            "active_buy": None, "active_sell": None,
            "seal_money": None,
            "auction": None,
            "_source": "kpl",
        }

    @staticmethod
    def normalize_snapshot(stock_id: str, l2: Any, redball: Any, auction: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": True,
            "stock_id": stock_id,
            "ts": datetime.now().isoformat(),
            "_source": "kpl",
        }

        # L2 最新成交价
        try:
            if l2 and l2.get("List"):
                latest = l2["List"][0]
                if isinstance(latest, list) and len(latest) >= 5:
                    out["price"] = float(latest[4])
                    out["latest_qty"] = float(latest[2] or 0)
                    out["latest_amount"] = float(latest[3] or 0)
            out["l2_count"] = len(l2.get("List", [])) if l2 else 0
        except Exception as e:
            logger.debug(f"L2 解析失败: {e}")

        # 红球 → 主动买卖
        try:
            if redball:
                out["active_buy"] = float(redball.get("activeBuy", 0) or 0)
                out["active_sell"] = float(redball.get("ActiveSell", 0) or 0)
                out["passive_buy"] = float(redball.get("passiveBuy", 0) or 0)
                out["passive_sell"] = float(redball.get("PassiveSell", 0) or 0)
                out["big_order_buy"] = float(redball.get("ZJB", 0) or 0)
                out["big_order_sell"] = float(redball.get("ZJS", 0) or 0)
                out["net_money"] = out["big_order_buy"] + out["big_order_sell"]
                out["buy_avg_price"] = float(redball.get("BuyAvgPrice", 0) or 0)
                out["sell_avg_price"] = float(redball.get("SellAvgPrice", 0) or 0)
                trend = redball.get("trend", []) or []
                out["trend_points"] = len(trend)
                # 衍生:主动买占比
                ab = abs(out.get("active_buy") or 0)
                as_ = abs(out.get("active_sell") or 0)
                if ab + as_ > 0:
                    out["active_buy_ratio"] = round(ab / (ab + as_), 4)
        except Exception as e:
            logger.debug(f"redball 解析失败: {e}")

        # 竞价数据
        try:
            if auction:
                bid = auction.get("bid", []) or []
                total_vol = 0.0
                for b in bid:
                    if isinstance(b, dict):
                        total_vol += float(b.get("vol", b.get("v", 0)) or 0)
                last_p = 0.0
                if bid and isinstance(bid[-1], dict):
                    last_p = float(bid[-1].get("price", bid[-1].get("p", 0)) or 0)
                preclose = float(auction.get("preclose_px", 0) or 0)
                openpx = float(auction.get("openpx", 0) or 0)
                out["auction"] = {
                    "preclose": preclose,
                    "open_px": openpx,
                    "last_price": last_p,
                    "total_vol": total_vol,
                    "tick_count": len(bid),
                    "pct_chg": (
                        round((last_p - preclose) / preclose * 100, 2)
                        if preclose > 0 and last_p > 0 else None
                    ),
                }
        except Exception as e:
            logger.debug(f"auction 解析失败: {e}")

        return out

    @staticmethod
    def normalize_block_flow(anomaly: Any, sector_list: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": True,
            "ts": datetime.now().isoformat(),
            "_source": "kpl",
            "anomaly": [],
            "ranking": [],
        }
        try:
            for row in (anomaly or {}).get("list", []):
                if isinstance(row, list) and len(row) >= 7:
                    out["anomaly"].append({
                        "block_id": str(row[0]),
                        "block_name": str(row[1]),
                        "pct_chg": float(row[3] or 0) if len(row) > 3 else None,
                        "net_inflow": float(row[6] or 0) if len(row) > 6 else None,
                    })
        except Exception as e:
            logger.debug(f"anomaly 解析失败: {e}")

        try:
            for row in (sector_list or {}).get("list", []):
                if isinstance(row, list) and len(row) >= 4:
                    out["ranking"].append({
                        "block_id": str(row[0]),
                        "block_name": str(row[1]),
                        "pct_chg": float(row[3] or 0) if len(row) > 3 else None,
                    })
        except Exception as e:
            logger.debug(f"sector_list 解析失败: {e}")

        return out

    @staticmethod
    def normalize_dragon_tiger(dt: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": True, "ts": datetime.now().isoformat(),
            "_source": "kpl", "data": [],
        }
        try:
            for row in (dt or {}).get("info", []):
                if isinstance(row, list) and len(row) >= 4:
                    out["data"].append({
                        "stock_id": str(row[0]),
                        "name": str(row[1]) if len(row) > 1 else "",
                        "pct_chg": float(row[3] or 0) if len(row) > 3 else None,
                    })
        except Exception as e:
            logger.debug(f"dragon_tiger 解析失败: {e}")
        return out

    @staticmethod
    def normalize_limit_up_pool(pool: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": True, "ts": datetime.now().isoformat(),
            "_source": "kpl", "data": [],
        }
        try:
            for group in (pool or {}).get("info", []):
                if isinstance(group, list):
                    for item in group:
                        if isinstance(item, list) and len(item) >= 7:
                            out["data"].append({
                                "stock_id": str(item[0]),
                                "name": str(item[1]) if len(item) > 1 else "",
                                "seal_money": float(item[6] or 0),
                                "limit_reason": str(item[5]) if len(item) > 5 else "",
                            })
        except Exception as e:
            logger.debug(f"limit_up_pool 解析失败: {e}")
        return out

    @staticmethod
    def normalize_f10_concepts(stock_id: str, raw: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": False,
            "stock_id": stock_id,
            "ts": datetime.now().isoformat(),
            "_source": "kpl_f10",
            "concepts": [],
            "raw_shape": type(raw).__name__,
        }
        if not isinstance(raw, dict):
            out["reason"] = "empty_or_invalid_payload"
            return out

        raw_items = raw.get("List")
        if not isinstance(raw_items, list):
            raw_items = raw.get("list")
        if not isinstance(raw_items, list):
            raw_items = raw.get("concepts")
        if not isinstance(raw_items, list):
            out["reason"] = "concept_list_missing"
            out["_degraded"] = bool(raw.get("_degraded", False))
            out["_note"] = raw.get("_note", "")
            return out

        concepts: List[Dict[str, Any]] = []
        for item in raw_items:
            if isinstance(item, dict):
                name = str(item.get("CName") or item.get("name") or item.get("Name") or "").strip()
                code = str(item.get("CCode") or item.get("code") or item.get("Code") or "").strip()
                reason = str(item.get("Analysis") or item.get("reason") or item.get("Reason") or "").strip()
                source = str(item.get("source") or "kpl_f10").strip()
            elif isinstance(item, list):
                name = str(item[1] if len(item) > 1 else item[0] if item else "").strip()
                code = str(item[0] if item else "").strip()
                reason = str(item[2] if len(item) > 2 else "").strip()
                source = "kpl_f10"
            else:
                continue
            if not name:
                continue
            concepts.append({
                "name": name,
                "code": code,
                "reason": reason,
                "source": source,
            })

        out["concepts"] = concepts
        out["ok"] = bool(concepts)
        out["count"] = len(concepts)
        out["_degraded"] = bool(raw.get("_degraded", False))
        out["_note"] = raw.get("_note", "")
        if not concepts:
            out["reason"] = "no_concepts"
        return out


# ════════════════════════════════════════════════════════════
#  KPL Emotion Socket (TCP/SSL 长连接, 单例)
# ════════════════════════════════════════════════════════════

@dataclass
class _SocketState:
    connected: bool = False
    logged_in: bool = False
    last_recv_at: float = 0.0
    last_sent_at: float = 0.0
    reconnect_count: int = 0
    started_at: Optional[float] = None
    err_count: int = 0
    last_error: Optional[str] = None


class KPLEmotionSocket:
    """
    与 hwsockapp.longhuvip.com:14000 的 SSL 长连接
    后台 daemon 线程驻留, 进程级单例, 自动重连 + 心跳
    """

    _INSTANCE: Optional["KPLEmotionSocket"] = None
    _LOCK = threading.Lock()

    def __init__(self, engine_cfg: Dict[str, Any]):
        self.cfg = engine_cfg
        auth = engine_cfg.get("_kpl_auth", {})
        self.user_id = auth.get("user_id", "")
        self.token = auth.get("token", "")
        self.device_id = auth.get("device_id", "")

        self.host = engine_cfg["socket_host"]
        self.port = int(engine_cfg["socket_port"])

        self._sock: Optional[ssl.SSLSocket] = None
        self._buf = bytearray()
        self._state = _SocketState()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None

        # 实时数据快照(供外部读取)
        self._latest_emotion: Optional[Dict[str, Any]] = None
        self._latest_block: Optional[Dict[str, Any]] = None
        self._snap_lock = threading.Lock()

        # 自定义包处理回调(可选)
        self._handlers: Dict[int, List[Callable[[bytes], None]]] = {}
        self._market_cmd = build_subscribe_emotion_packet()
        self._block_cmd = build_subscribe_block_packet()

    # ─── 单例 ───────────────────────────────────────────

    @classmethod
    def instance(cls, engine_cfg: Dict[str, Any]) -> "KPLEmotionSocket":
        with cls._LOCK:
            if cls._INSTANCE is None:
                cls._INSTANCE = cls(engine_cfg)
            return cls._INSTANCE

    # ─── 启停 ───────────────────────────────────────────

    def start(self):
        if self._thread and self._thread.is_alive():
            logger.info("Socket 线程已在运行,跳过 start()")
            return

        # PID 文件防护(防 Flask 多 worker)
        if not self._acquire_pid_lock():
            logger.warning("KPL Socket 已在另一进程运行,本进程不再启动")
            return

        self._stop_evt.clear()
        self._state.started_at = time.time()
        self._thread = threading.Thread(target=self._run_loop, name="KPLSocket", daemon=True)
        self._thread.start()
        atexit.register(self.stop)
        logger.info("✅ KPL Emotion Socket 启动")

    def stop(self):
        if self._stop_evt.is_set():
            return
        self._stop_evt.set()
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._release_pid_lock()
        logger.info("🛑 KPL Emotion Socket 已停止")

    def _acquire_pid_lock(self) -> bool:
        path = self.cfg.get("pid_file")
        if not path:
            return True
        try:
            if os.path.exists(path):
                try:
                    old_pid = int(open(path).read().strip())
                    os.kill(old_pid, 0)   # 检查进程存活
                    return False         # 已在运行
                except (ProcessLookupError, ValueError, PermissionError):
                    pass   # 旧进程已死,可以接管
            with open(path, "w") as f:
                f.write(str(os.getpid()))
            return True
        except Exception as e:
            logger.warning(f"PID 锁获取失败,容忍继续: {e}")
            return True

    def _release_pid_lock(self):
        try:
            path = self.cfg.get("pid_file")
            if path and os.path.exists(path):
                pid = int(open(path).read().strip() or "0")
                if pid == os.getpid():
                    os.remove(path)
        except Exception:
            pass

    # ─── 主循环(后台线程) ─────────────────────────────

    def _run_loop(self):
        backoff = 1.0
        while not self._stop_evt.is_set():
            try:
                self._connect_and_login()
                self._subscribe_initial()
                self._main_recv_loop()
            except Exception as e:
                self._state.err_count += 1
                self._state.last_error = str(e)
                logger.warning(f"Socket 异常: {e},{backoff:.1f}s 后重连")
                self._on_disconnect()
            if self._stop_evt.is_set():
                break
            time.sleep(backoff)
            backoff = min(self.cfg["socket_reconnect_max_seconds"], backoff * 1.6)
        logger.info("Socket 主循环退出")

    def _connect_and_login(self):
        ctx = ssl.create_default_context()
        # KPL 偶有自签名/中间证书问题,放宽校验(生产可改为 True)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        raw = socket.create_connection((self.host, self.port), timeout=10)
        self._sock = ctx.wrap_socket(raw, server_hostname=self.host)
        self._sock.settimeout(self.cfg["socket_heartbeat_seconds"] + 10)
        self._buf.clear()
        self._state.connected = True
        self._state.reconnect_count += 1
        logger.info(f"✅ TCP/SSL 已连接 {self.host}:{self.port}")

        # 登录
        login = self._build_login_packet()
        self._send_raw(login)
        self._wait_for_login_response()

    def _build_login_packet(self) -> bytes:
        raw_hex = self._load_login_hex()
        if raw_hex:
            return bytes.fromhex(raw_hex.replace(" ", "").replace("\n", ""))
        return build_login_packet(self.user_id, self.token, self.device_id, self.cfg.get("_kpl_auth", {}).get("version", "5.23.0.4"))

    def _load_login_hex(self) -> str:
        explicit_hex = str(self.cfg.get("socket_login_hex", "") or "").strip()
        if explicit_hex:
            return explicit_hex

        explicit_file = str(self.cfg.get("socket_login_hex_file", "") or "").strip()
        if explicit_file:
            path = Path(explicit_file)
            if path.exists():
                return path.read_text(encoding="utf-8").strip()

        project_root = Path(BASE_PATH).parent
        auto_candidates = [
            project_root / "temp_kpl" / "rar_content" / "开盘啦接口-更新" / "题材库接口" / "题材库接口" / "log.txt",
        ]
        for path in auto_candidates:
            if path.exists():
                try:
                    return path.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
        return ""

    def _wait_for_login_response(self):
        deadline = time.time() + 12.0
        while time.time() < deadline:
            pkt = self._recv_one_packet(timeout_seconds=max(0.2, deadline - time.time()))
            if pkt is None:
                continue
            pkt_type, body = pkt
            notice = self._decode_socket_text(body)
            if self._is_socket_error_notice(notice):
                self._state.logged_in = False
                self._state.last_error = f"login_rejected:{notice}"
                raise RuntimeError(f"login rejected by socket server: {notice}")
            if pkt_type in (PKT_TYPE_LOGIN, 0x60):
                self._state.logged_in = True
                self._state.last_error = None
                logger.info("✅ login response received")
                return
            self._dispatch_packet(pkt_type, body)
        raise RuntimeError("login response timeout")

    def _decode_socket_text(self, body: bytes) -> str:
        return body.decode("utf-8", errors="ignore").replace("\x00", "").strip()

    def _is_socket_error_notice(self, text: str) -> bool:
        lowered = text.lower()
        return "错误" in text or "error" in lowered

    def _subscribe_initial(self):
        if self._sock is None:
            return
        try:
            self._request_emotion_snapshot()
            if self.cfg.get("socket_enable_block_stream", False):
                self._send_raw(self._block_cmd)
                logger.info("已请求: emotion + block")
            else:
                logger.info("已请求: emotion")
        except Exception as e:
            logger.warning(f"订阅失败: {e}")

    def _main_recv_loop(self):
        last_hb = time.time()
        hb_interval = self.cfg["socket_heartbeat_seconds"]

        while not self._stop_evt.is_set():
            now = time.time()
            # 心跳
            if now - last_hb >= hb_interval:
                try:
                    self._send_raw(build_heartbeat_packet())
                    if self.cfg.get("socket_refresh_emotion_after_heartbeat", True):
                        self._request_emotion_snapshot()
                    last_hb = now
                except Exception as e:
                    raise RuntimeError(f"heartbeat 发送失败: {e}")

            try:
                pkt = self._recv_one_packet(timeout_seconds=1.0)
            except socket.timeout:
                # 长时间无数据 → 主动重连
                if self._state.last_recv_at and now - self._state.last_recv_at > hb_interval * 3:
                    raise RuntimeError("recv timeout > 3 hb intervals, reconnect")
                continue
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                continue
            except Exception as e:
                raise RuntimeError(f"recv 异常: {e}")

            if pkt is None:
                continue
            pkt_type, body = pkt
            self._dispatch_packet(pkt_type, body)

    def _recv_exact(self, length: int, timeout_seconds: float) -> bytes:
        if self._sock is None:
            raise RuntimeError("socket not connected")
        self._sock.settimeout(timeout_seconds)
        chunks = bytearray()
        while len(chunks) < length:
            chunk = self._sock.recv(length - len(chunks))
            if not chunk:
                raise RuntimeError("peer closed (recv empty)")
            chunks.extend(chunk)
        return bytes(chunks)

    def _recv_one_packet(self, timeout_seconds: float) -> Optional[tuple[int, bytes]]:
        header = self._recv_exact(HEADER_SIZE, timeout_seconds)
        pkt_type = header[0]
        body_length = struct.unpack(">H", header[1:3])[0]
        if body_length < 0 or body_length > self.cfg["socket_max_buffer_size"]:
            raise RuntimeError(f"abnormal packet size: {body_length}")
        body = self._recv_exact(body_length, timeout_seconds) if body_length else b""
        self._state.last_recv_at = time.time()
        return pkt_type, body

    def _send_raw(self, data: bytes):
        if not self._sock:
            raise RuntimeError("socket not connected")
        self._sock.sendall(data)
        self._state.last_sent_at = time.time()

    def _request_emotion_snapshot(self):
        self._send_raw(self._market_cmd)

    def _on_disconnect(self):
        self._state.connected = False
        self._state.logged_in = False
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None
        self._buf.clear()

    # ─── 包分发 ─────────────────────────────────────────

    def _dispatch_packet(self, pkt_type: int, body: bytes):
        try:
            if pkt_type == PKT_TYPE_EMOTION:
                pkt = parse_emotion_packet(body)
                snapshot = pkt.to_dict()
                snapshot["ts"] = datetime.now().isoformat()
                with self._snap_lock:
                    self._latest_emotion = snapshot
                logger.debug(
                    f"📊 emotion: ZT={pkt.limit_up_count} DT={pkt.limit_down_count} "
                    f"seal={pkt.seal_rate} sentiment={pkt.sentiment_score}"
                )
            elif pkt_type == PKT_TYPE_BLOCK:
                fields = parse_tlv_stream(body)
                with self._snap_lock:
                    self._latest_block = {
                        "ts": datetime.now().isoformat(),
                        "raw_field_count": len(fields),
                        "_note": "block 详细解析待实测后补充",
                    }
            elif pkt_type == PKT_TYPE_HEARTBEAT_ACK:
                logger.debug("💓 heartbeat ack")
            elif pkt_type == 0x20:
                try:
                    logger.warning(f"socket server notice: {body.decode('utf-8', errors='ignore')}")
                except Exception:
                    logger.warning(f"socket server notice raw: {body.hex()}")
            else:
                logger.debug(f"未识别包 type={pkt_type:#x} len={len(body)}")
        except Exception as e:
            logger.warning(f"dispatch 异常 type={pkt_type:#x}: {e}")

        # 自定义 handler
        for cb in self._handlers.get(pkt_type, []):
            try:
                cb(body)
            except Exception as e:
                logger.warning(f"handler 异常: {e}")

    def add_handler(self, pkt_type: int, cb: Callable[[bytes], None]):
        self._handlers.setdefault(pkt_type, []).append(cb)

    # ─── 对外接口 ───────────────────────────────────────

    def get_latest_emotion(self) -> Optional[Dict[str, Any]]:
        with self._snap_lock:
            return dict(self._latest_emotion) if self._latest_emotion else None

    def get_latest_block(self) -> Optional[Dict[str, Any]]:
        with self._snap_lock:
            return dict(self._latest_block) if self._latest_block else None

    def status(self) -> Dict[str, Any]:
        return {
            "connected": self._state.connected,
            "logged_in": self._state.logged_in,
            "reconnect_count": self._state.reconnect_count,
            "err_count": self._state.err_count,
            "buffer_size": len(self._buf),
            "started_at": self._state.started_at,
            "last_recv_age": (
                round(time.time() - self._state.last_recv_at, 1)
                if self._state.last_recv_at else None
            ),
            "has_emotion_snapshot": self._latest_emotion is not None,
            "has_block_snapshot": self._latest_block is not None,
            "last_error": self._state.last_error,
        }


# ════════════════════════════════════════════════════════════
#  统一门面
# ════════════════════════════════════════════════════════════

class KPLEngine:
    """供 relay_server.py 调用的唯一入口"""

    def __init__(self):
        self.cfg = _load_config()
        self.cache = KPLCacheLayer()
        self.http = KPLClient(self.cfg, self.cache)
        self.socket: Optional[KPLEmotionSocket] = None
        if self.cfg.get("enable_socket", True):
            self.socket = KPLEmotionSocket.instance(self.cfg)
            self.socket.start()

    # ─── HTTP 接口 ──────────────────────────────────────

    def snapshot(self, stock_id: str, force: bool = False) -> Dict[str, Any]:
        return self.http.snapshot(stock_id, force_refresh=force)

    def batch_snapshot(self, stock_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        return self.http.batch_snapshot(stock_ids)

    def block_flow(self) -> Dict[str, Any]:
        return self.http.block_flow()

    def dragon_tiger(self) -> Dict[str, Any]:
        return self.http.dragon_tiger()

    def limit_up_pool(self) -> Dict[str, Any]:
        return self.http.limit_up_pool()

    def stock_f10_concepts(self, stock_id: str) -> Dict[str, Any]:
        return self.http.stock_f10_concepts(stock_id)

    # ─── Socket 接口(实时情绪) ────────────────────────

    def emotion(self, fallback_http: bool = True) -> Dict[str, Any]:
        """
        实时情绪:
          1. 优先返回 Socket 推送的最新快照
          2. 退化:走 HTTP get_emotion_metrics
        """
        if self.socket:
            snap = self.socket.get_latest_emotion()
            if snap:
                snap["_source"] = "kpl_socket"
                return {"ok": True, **snap}

        if fallback_http and self.http.is_ready:
            try:
                em = self.http._kpl.get_emotion_metrics()
                if em:
                    return {"ok": True, "_source": "kpl_http_fallback",
                            "ts": datetime.now().isoformat(), **em}
            except Exception as e:
                logger.warning(f"emotion HTTP fallback 失败: {e}")

        return {"ok": False, "reason": "no_data", "ts": datetime.now().isoformat()}

    def realtime_block(self) -> Optional[Dict[str, Any]]:
        if self.socket:
            return self.socket.get_latest_block()
        return None

    # ─── 状态 ───────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        return {
            "http_ready": self.http.is_ready,
            "socket_enabled": self.socket is not None,
            "socket_status": self.socket.status() if self.socket else None,
            "config": {
                "enable_socket": self.cfg["enable_socket"],
                "rate_limit": self.cfg["http_rate_limit_per_second"],
                "cache_ttl": self.cfg["cache_ttl"],
            },
        }


# ════════════════════════════════════════════════════════════
#  单例 + 便捷函数
# ════════════════════════════════════════════════════════════

_engine_singleton: Optional[KPLEngine] = None
_engine_lock = threading.Lock()


def get_engine() -> KPLEngine:
    global _engine_singleton
    with _engine_lock:
        if _engine_singleton is None:
            _engine_singleton = KPLEngine()
        return _engine_singleton


def shutdown_engine():
    global _engine_singleton
    with _engine_lock:
        if _engine_singleton and _engine_singleton.socket:
            _engine_singleton.socket.stop()
        _engine_singleton = None


# ════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════

def _cli_status():
    eng = get_engine()
    time.sleep(2)
    print(json.dumps(eng.status(), ensure_ascii=False, indent=2))


def _cli_test():
    eng = get_engine()
    print("--- snapshot 600519 ---")
    print(json.dumps(eng.snapshot("600519"), ensure_ascii=False, indent=2))
    print("\n--- block_flow ---")
    print(json.dumps(eng.block_flow(), ensure_ascii=False, indent=2)[:800])
    print("\n--- emotion (等 5s 让 socket 收数据) ---")
    time.sleep(5)
    print(json.dumps(eng.emotion(), ensure_ascii=False, indent=2))
    print("\n--- engine status ---")
    print(json.dumps(eng.status(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        _cli_status()
    else:
        _cli_test()
