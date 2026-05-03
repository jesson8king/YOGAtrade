#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔀 yoga_hermes_bridge.py — V30 W1 双轨切换层
============================================================
统一入口，优先走 daemon HTTP 快路径(50ms);
daemon 不可用时自动 fallback 到 yoga_hermes_tools.execute_tool 老路径.

调用方:
    from yoga_hermes_bridge import call_tool
    out = call_tool("get_market_overview", {"market": "all"})
============================================================
"""
import os
import json
import urllib.request
import urllib.error

DAEMON_URL = os.environ.get("YOGA_DAEMON_URL", "http://127.0.0.1:7878")
DAEMON_TIMEOUT_MS = int(os.environ.get("YOGA_DAEMON_TIMEOUT_MS", "3000"))


def call_tool(tool: str, args: dict, source: str = "operator") -> str:
    """
    统一工具调用. 返回 JSON 字符串.
    daemon 通则走 daemon, 故障/超时自动回退原 import 路径.
    """
    try:
        req = urllib.request.Request(
            f"{DAEMON_URL}/skill/{tool}",
            data=json.dumps(args or {}, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Source": source,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=DAEMON_TIMEOUT_MS / 1000) as r:
            payload = json.loads(r.read())
            if payload.get("ok"):
                d = payload["data"]
                return d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)
    except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
        pass

    # daemon 故障 → 走老路径; daemon-only 工具本地兜底
    if tool == "get_my_positions":
        import os as _os
        p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "track", "positions.json")
        if _os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return f.read()
        return json.dumps({"positions": [], "watch_list": []}, ensure_ascii=False)

    import yoga_hermes_tools as ht
    return ht.execute_tool(tool, args, source=source)


def daemon_health() -> dict:
    """探活 daemon 状态(给 sentry/调度器使用)."""
    try:
        with urllib.request.urlopen(f"{DAEMON_URL}/health", timeout=2) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"status": "down", "error": str(e)}


if __name__ == "__main__":
    import sys
    print("daemon health:", daemon_health())
    if len(sys.argv) > 1:
        tool = sys.argv[1]
        args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
        print(call_tool(tool, args)[:500])
