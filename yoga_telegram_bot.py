#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🤖 yoga_telegram_bot.py — Telegram Long Polling 守护进程
============================================================
[HP-4] Telegram 反馈闭环
负责监听 Telegram 频道的 Inline Keyboard 回调事件，
实现幂等处理并写入 judgement_feedback.db。
============================================================
"""

import os
import sys
import json
import time
import logging
import sqlite3
import requests
from threading import Lock
from pathlib import Path

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s - %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger("tg_bot")

BASE_PATH = os.environ.get('YOGA_BASE_PATH', os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_PATH, "data")
DB_PATH = os.path.join(DATA_DIR, "judgement_feedback.db")
OFFSET_FILE = os.path.join(DATA_DIR, "tg_offset.json")

# 内存去重，防止 TG 异常重投
processed_callbacks = set()
db_lock = Lock()

# 读取配置
_DEFAULT_ENV = Path.home() / ".hermes" / ".env"

def load_hermes_env() -> dict:
    p = _DEFAULT_ENV
    out = {}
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

env_config = load_hermes_env()
TOKEN = env_config.get("TELEGRAM_BOT_TOKEN", "").strip()
allowed_users_raw = env_config.get("TELEGRAM_ALLOWED_USERS", "")
try:
    ALLOWED_USER_IDS = [int(x.strip()) for x in allowed_users_raw.split(",") if x.strip().isdigit()]
except Exception:
    ALLOWED_USER_IDS = []

def get_proxy():
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    if proxy:
        return {"https": proxy, "http": proxy}
    return None

def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    with db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS judgement_feedback (
                signal_id      TEXT NOT NULL,
                user_id        INTEGER NOT NULL,
                verdict        TEXT NOT NULL CHECK(verdict IN ('correct','wrong','skip')),
                username       TEXT,
                ts             INTEGER NOT NULL,
                revised_count  INTEGER DEFAULT 0,
                PRIMARY KEY (signal_id, user_id)
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS feedback_history (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id    TEXT, 
                user_id      INTEGER, 
                verdict      TEXT, 
                ts           INTEGER
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_trust (
                user_id  INTEGER PRIMARY KEY,
                S        REAL DEFAULT 0.5,
                n_total  INTEGER DEFAULT 0,
                updated  INTEGER
            );
        """)
        conn.commit()

def load_offset():
    if os.path.exists(OFFSET_FILE):
        try:
            with open(OFFSET_FILE, "r") as f:
                data = json.load(f)
                return data.get("offset", 0)
        except Exception:
            pass
    return 0

def save_offset(offset):
    try:
        with open(OFFSET_FILE, "w") as f:
            json.dump({"offset": offset}, f)
    except Exception:
        pass

def answer_callback(cb_id, text, alert=False):
    try:
        url = f"https://api.telegram.org/bot{TOKEN}/answerCallbackQuery"
        proxies = get_proxy()
        requests.post(url, json={"callback_query_id": cb_id, "text": text, "show_alert": alert}, proxies=proxies, timeout=10)
    except Exception as e:
        log.error(f"Failed to answer callback {cb_id}: {e}")

def edit_keyboard_lock(msg, sid, verdict, user_id, username):
    try:
        icon = {"correct": "✅", "wrong": "❌", "skip": "🤷"}[verdict]
        label = username if username else str(user_id)
        new_kb = {"inline_keyboard": [[
            {"text": f"{icon} 已标记 ({verdict}) by {label}", "callback_data": "noop"}
        ]]}
        url = f"https://api.telegram.org/bot{TOKEN}/editMessageReplyMarkup"
        payload = {
            "chat_id": msg["chat"]["id"],
            "message_id": msg["message_id"],
            "reply_markup": new_kb
        }
        proxies = get_proxy()
        requests.post(url, json=payload, proxies=proxies, timeout=10)
    except Exception as e:
        log.error(f"Failed to edit keyboard for msg {msg.get('message_id')}: {e}")

def write_feedback(sid, user_id, verdict, username, ts):
    with db_lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT INTO judgement_feedback
                (signal_id, user_id, verdict, username, ts, revised_count)
            VALUES (?, ?, ?, ?, ?, 0)
            ON CONFLICT(signal_id, user_id) DO UPDATE SET
                verdict       = excluded.verdict,
                ts            = excluded.ts,
                revised_count = revised_count + 1
        """, (sid, user_id, verdict, username, ts))
        conn.execute("""
            INSERT INTO feedback_history(signal_id, user_id, verdict, ts)
            VALUES (?, ?, ?, ?)
        """, (sid, user_id, verdict, ts))
        conn.commit()

def handle_callback(cb):
    cb_id   = cb["id"]
    user_id = cb["from"]["id"]
    data    = cb.get("data", "")
    username = cb["from"].get("username", str(user_id))

    if data == "noop":
        answer_callback(cb_id, "已记录，无需重复点击")
        return

    # === 幂等层 1 ===
    if cb_id in processed_callbacks:
        answer_callback(cb_id, "已收到，无需重复")
        return
    processed_callbacks.add(cb_id)
    # 限制集合大小
    if len(processed_callbacks) > 10000:
        processed_callbacks.clear()

    # 权限白名单
    if ALLOWED_USER_IDS and user_id not in ALLOWED_USER_IDS:
        answer_callback(cb_id, f"无权限 (UID:{user_id})", alert=True)
        return

    if not data.startswith("fb:"):
        answer_callback(cb_id, "非反馈按钮")
        return

    try:
        parts = data.split(":")
        if len(parts) == 3:
            _, sid, v_code = parts
        elif len(parts) > 3:
            # 兼容带有更多参数的情况
            sid = parts[1]
            v_code = parts[2]
        else:
            answer_callback(cb_id, "格式错误")
            return
    except ValueError:
        answer_callback(cb_id, "解析错误")
        return

    verdict_map = {"1": "correct", "0": "wrong", "s": "skip"}
    verdict = verdict_map.get(v_code)
    if not verdict:
        answer_callback(cb_id, "无效操作")
        return

    # 落库
    write_feedback(sid, user_id, verdict, username, int(time.time()))

    # UI反馈
    answer_callback(cb_id, f"已记录: {verdict}")
    if "message" in cb:
        edit_keyboard_lock(cb["message"], sid, verdict, user_id, username)

    log.info(f"User {username}({user_id}) voted {verdict} for signal {sid}")

def telegram_long_poll():
    if not TOKEN:
        log.error("TELEGRAM_BOT_TOKEN missing in ~/.hermes/.env. Exiting.")
        sys.exit(1)
        
    init_db()
    log.info(f"Bot started. Allowed users: {ALLOWED_USER_IDS}")
    offset = load_offset()
    proxies = get_proxy()

    while True:
        try:
            r = requests.get(
                f"https://api.telegram.org/bot{TOKEN}/getUpdates",
                params={"offset": offset, "timeout": 50, "allowed_updates": '["callback_query"]'},
                proxies=proxies,
                timeout=60
            )
            data = r.json()
            if not data.get("ok"):
                log.error(f"Telegram API Error: {data}")
                time.sleep(5)
                continue
                
            updates = data.get("result", [])
            for upd in updates:
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    handle_callback(upd["callback_query"])
            
            if updates:
                save_offset(offset)
        except requests.exceptions.Timeout:
            continue
        except requests.exceptions.RequestException as e:
            log.error(f"Network error: {e}")
            time.sleep(5)
        except Exception as e:
            log.error(f"Poll error: {e}")
            time.sleep(5)

if __name__ == "__main__":
    telegram_long_poll()
