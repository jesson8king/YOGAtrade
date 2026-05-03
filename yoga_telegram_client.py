#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V30 W3.2 — 最小 Telegram 推送客户端（不依赖 Hermes 进程内 send_message）。

- 从 ~/.hermes/.env 读取 TELEGRAM_BOT_TOKEN + TELEGRAM_HOME_CHANNEL
- 走 HTTPS_PROXY/HTTP_PROXY（与 Gateway 一致，出墙到 api.telegram.org）
- 单函数 push_text() 供 watch 与 cron 复用
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_DEFAULT_ENV = Path.home() / ".hermes" / ".env"


def load_hermes_env(path: Path | None = None) -> dict[str, str]:
    p = path or _DEFAULT_ENV
    out: dict[str, str] = {}
    if not p.is_file():
        return out
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            v = v[1:-1]
        out[k] = v
    return out


def _build_url_opener() -> urllib.request.OpenerDirector:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": proxy, "http": proxy})
        )
    return urllib.request.build_opener()


def push_text(
    text: str,
    *,
    env: dict[str, str] | None = None,
    timeout: int = 30,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    发送纯文本。成功返回 {"ok": True, "result": ...}；失败返回 {"ok": False, "error": "..."}
    """
    env = env or load_hermes_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = env.get("TELEGRAM_HOME_CHANNEL", env.get("TELEGRAM_ALLOWED_USERS", "")).split(",")[0].strip()
    if not token or not chat:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN or TELEGRAM_HOME_CHANNEL missing in ~/.hermes/.env"}

    # chat may be username @xxx — Telegram sendMessage 支持 chat_id 数字或 @username
    payload = {
        "chat_id": chat,
        "text": text[:4000],  # Telegram 硬上限
        "disable_web_page_preview": "true",
    }
    if reply_markup is not None:
        payload["reply_markup"] = json.dumps(reply_markup)

    data = urllib.parse.urlencode(payload).encode("utf-8")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})

    opener = _build_url_opener()
    try:
        # 使用 opener.open；勿传 context=（与 ProxyHandler 组合时部分 Python 版本会报错）
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(body)
        if parsed.get("ok"):
            return {"ok": True, "result": parsed.get("result")}
        return {"ok": False, "error": json.dumps(parsed, ensure_ascii=False)[:500]}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read()[:200]!r}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

import hashlib

def push_signal_to_telegram(pick: dict, signal_id: str = ""):
    """
    推送个股决策信号至 Telegram，附带 Feedback Inline Keyboard (HP-4)
    """
    action = pick.get('action', 'WATCH')
    if action not in ('BUY', 'WATCH', 'SELL'):
        return

    code = pick.get('ts_code', '?')
    name = pick.get('name', '?')
    score = pick.get('scoring', {}).get('final_score', pick.get('confidence', 0))
    consensus_label = pick.get('consensus', {}).get('label', 'N/A')
    reason = pick.get('reason', '')[:100]
    
    # Generate signal_id if not provided
    if not signal_id:
        raw_str = f"{code}-{action}-{score}-{reason}"
        signal_id = hashlib.sha1(raw_str.encode()).hexdigest()

    short_id = signal_id[:8]

    text = (
        f"📊 *{action}* `{code}` {name}\n"
        f"评分: {score:.1f}  共识: {consensus_label}\n"
        f"理由: {reason}\n"
        f"`#sig:{short_id}`"
    )

    keyboard = {
        "inline_keyboard": [[
            {"text": "✅ 正确", "callback_data": f"fb:{short_id}:1"},
            {"text": "❌ 错误", "callback_data": f"fb:{short_id}:0"},
            {"text": "🤷 跳过", "callback_data": f"fb:{short_id}:s"},
        ]]
    }

    push_text(text, reply_markup=keyboard)
