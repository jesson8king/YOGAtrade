#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🚀 yoga_daemon.py — V30 W2 常驻 HTTP 服务
============================================================
监听:  127.0.0.1:7878
启动:  launchd com.yoga.daemon.plist
作用:
  - 暴露 17 个读工具 + 6 个写工具
  - 一次性热身（import + AI 客户端 + Tushare session）
  - LRU TTL 缓存（30s/5min/1s 分级；写工具不缓存）
  - 与 yoga_hermes_tools.py 共用 _TOOL_HANDLERS（不重复实现）
  - V30 W2 新增：fact_card 包装、/verify 验证端点、近期事实滚动缓冲
============================================================
"""
import os
import sys
import time
import json
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
import uvicorn

YOGA_BASE = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, YOGA_BASE)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s [yoga-daemon] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("yoga-daemon")

import yoga_hermes_tools as ht  # 复用现有 17 个 handler

# 写工具（W2）
try:
    import yoga_hermes_writes as hw
    WRITE_HANDLERS = hw.WRITE_HANDLERS
except Exception as _e:
    log = logging.getLogger("yoga-daemon")
    log.error(f"加载 yoga_hermes_writes 失败: {_e}")
    WRITE_HANDLERS = {}

WARM_START = time.time()
HOST, PORT = "127.0.0.1", 7878
VERSION = "0.2.0-w2"

# ── 事实卡环形缓冲（用于 /verify）──
import collections
_FACT_BUFFER = collections.deque(maxlen=200)  # 近 200 条 fact_card

# ── 三层 TTL（秒）── 不同工具不同新鲜度
TTL = {
    "get_market_overview": 30,
    "get_realtime_quote":  5,
    "get_stock_snapshot":  30,
    "get_kline":           60,
    "get_my_positions":    1,
    "get_stock_news":      300,
    "get_kpl_list":        60,
    "get_kpl_concept":     60,
    "get_limit_list":      60,
    "get_limit_step":      120,
    "get_fund_flow":       60,
    "get_atr":             300,
    "get_northbound":      120,
    "get_block_flow":      120,
    "get_dragon_tiger":    600,
    "get_margin_detail":   600,
    "get_unlock_schedule": 3600,
    "_default":            30,
}

_CACHE = {}  # key=(tool, args_hash) → (ts, value)
_STATS = {"total": 0, "hits": 0, "misses": 0, "errors": 0}


def _cache_key(tool: str, args: dict):
    return (tool, json.dumps(args or {}, sort_keys=True, ensure_ascii=False))


def _cached_call(tool: str, args: dict):
    """带 TTL 的工具调用. 返回 (data, cached_bool)."""
    key = _cache_key(tool, args)
    ttl = TTL.get(tool, TTL["_default"])
    now = time.time()
    if key in _CACHE:
        ts, val = _CACHE[key]
        if now - ts < ttl:
            _STATS["hits"] += 1
            return val, True
    _STATS["misses"] += 1
    val = ht.execute_tool(tool, args, source="daemon")
    _CACHE[key] = (now, val)
    if len(_CACHE) > 500:
        oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:100]
        for k, _ in oldest:
            _CACHE.pop(k, None)
    return val, False


# ── daemon-only 工具：读持仓状态 ──
def _tool_get_my_positions(args: dict) -> str:
    p = os.path.join(YOGA_BASE, "track", "positions.json")
    if not os.path.exists(p):
        return json.dumps({"positions": [], "watch_list": []}, ensure_ascii=False)
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _fact_card(tool: str, args: dict, raw_result, cached: bool, elapsed_ms: float) -> dict:
    """把工具返回包装成「事实卡」 — Hermes 引用时必须带 fact_id"""
    import hashlib
    fact_id = "fc_" + hashlib.md5(
        f"{tool}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}|{time.time()}".encode("utf-8")
    ).hexdigest()[:12]
    card = {
        "fact_id": fact_id,
        "tool": tool,
        "args": args,
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "captured_ts": time.time(),
        "freshness_seconds": 0 if not cached else None,
        "cached": cached,
        "elapsed_ms": elapsed_ms,
        "source": _source_tag(tool),
        "data": raw_result,
    }
    _FACT_BUFFER.append(card)
    return card


def _source_tag(tool: str) -> str:
    """标注工具的真实数据来源 — 给反幻觉用"""
    if tool in ("get_realtime_quote", "get_stock_snapshot", "get_fund_flow"):
        return "腾讯行情+Relay"
    if tool in ("get_kline", "get_atr", "get_margin_detail"):
        return "Tushare"
    if tool.startswith("get_kpl"):
        return "开盘啦KPL"
    if tool == "get_market_overview":
        return "本地 brief（每30分钟编译）"
    if tool == "get_my_positions":
        return "本地 track/positions.json"
    if tool in WRITE_HANDLERS:
        return "本地 write — 已落 audit log"
    return "Relay/AkShare"


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info(f"🚀 boot v{VERSION} (warm in {time.time() - WARM_START:.2f}s)")
    log.info(f"已注册读工具: {len(ht._TOOL_HANDLERS)} + get_my_positions")
    log.info(f"已注册写工具: {len(WRITE_HANDLERS)} 个")
    log.info(f"监听 http://{HOST}:{PORT}")
    yield
    log.info("👋 shutdown")


app = FastAPI(lifespan=lifespan, title="YOGA Daemon", version=VERSION)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": VERSION,
        "uptime_sec": round(time.time() - WARM_START, 1),
        "cache_size": len(_CACHE),
        "tools_count": len(ht._TOOL_HANDLERS) + 1,
        "stats": dict(_STATS),
    }


@app.get("/tools")
def tools():
    read_names = list(ht._TOOL_HANDLERS.keys()) + ["get_my_positions"]
    write_names = list(WRITE_HANDLERS.keys())
    return {
        "count": len(read_names) + len(write_names),
        "read": read_names,
        "write": write_names,
    }


@app.post("/skill/{tool_name}")
async def skill_call(tool_name: str, request: Request):
    body = await request.body()
    args = json.loads(body) if body else {}
    if not isinstance(args, dict):
        raise HTTPException(400, "body must be json object")

    # 来源识别：默认 telegram（Hermes 调用）；scheduler 来自 launchd 任务
    source = args.pop("_source", None) or request.headers.get("X-YOGA-Source", "telegram")

    _STATS["total"] += 1
    t0 = time.time()

    try:
        if tool_name in WRITE_HANDLERS:
            # 写工具不缓存，直接走 hw.execute_write（含 CaMeL 检查 + audit）
            data = hw.execute_write(tool_name, args, source=source)
            cached = False
        elif tool_name == "get_my_positions":
            data = _tool_get_my_positions(args)
            cached = False
        elif tool_name in ht._TOOL_HANDLERS:
            data, cached = _cached_call(tool_name, args)
        else:
            raise HTTPException(404, f"unknown tool: {tool_name}")

        elapsed_ms = round((time.time() - t0) * 1000, 1)
        card = _fact_card(tool_name, args, data, cached, elapsed_ms)
        return {
            "tool": tool_name,
            "ok": True,
            "cached": cached,
            "elapsed_ms": elapsed_ms,
            "fact_id": card["fact_id"],
            "captured_at": card["captured_at"],
            "source": card["source"],
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as e:
        _STATS["errors"] += 1
        log.error(f"❌ {tool_name} 失败: {e}")
        return JSONResponse(
            {
                "tool": tool_name,
                "ok": False,
                "elapsed_ms": round((time.time() - t0) * 1000, 1),
                "error": str(e),
            },
            status_code=500,
        )


@app.get("/verify/{fact_id}")
def verify(fact_id: str):
    """让 Hermes/审计人能反查某个 fact_id 的原始数据，用于反幻觉对账"""
    for card in reversed(_FACT_BUFFER):
        if card["fact_id"] == fact_id:
            age = round(time.time() - card["captured_ts"], 1)
            return {"found": True, "age_seconds": age, **card}
    return JSONResponse({"found": False, "fact_id": fact_id}, status_code=404)


@app.get("/recent_facts")
def recent_facts(limit: int = 20):
    n = max(1, min(int(limit), 50))
    items = list(_FACT_BUFFER)[-n:]
    return {
        "count": len(items),
        "facts": [
            {
                "fact_id": c["fact_id"],
                "tool": c["tool"],
                "args": c["args"],
                "captured_at": c["captured_at"],
                "source": c["source"],
                "elapsed_ms": c["elapsed_ms"],
                "cached": c["cached"],
            }
            for c in items
        ],
    }


@app.post("/cache/clear")
def cache_clear():
    n = len(_CACHE)
    _CACHE.clear()
    return {"cleared": n}


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
