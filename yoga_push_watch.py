#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V30 W3.2 — YOGA → Telegram 主动推送（定时 tick）

- 经 yoga_daemon(7878) 取数：get_market_overview、get_realtime_quote、get_my_positions
- 用 yoga_telegram_client.push_text 直发，不经过 Hermes LLM
- 状态去重：track/telegram_push_state.json

推荐：LaunchAgent 每 120s 跑一轮（见 com.yoga.telegram-push.plist）

用法:
  YOGA_BASE_PATH=... python3 yoga_push_watch.py    # 一轮
  python3 yoga_push_watch.py --dry-run            # 只打印、不发 Telegram
  python3 yoga_push_watch.py --self-test          # 发一条「心跳」到 Telegram
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

BASE = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
sys.path.insert(0, str(BASE))

from yoga_telegram_client import load_hermes_env, push_text  # noqa: E402

STATE_PATH = BASE / "track" / "telegram_push_state.json"
CONFIG_PATH = BASE / "track" / "telegram_push_config.json"
DAEMON = os.environ.get("YOGA_DAEMON_URL", "http://127.0.0.1:7878")
LOG_PATH = BASE / "logs" / "telegram_push.log"

DEFAULT_CONFIG = {
    "enabled": True,
    "retreat_warn_at": 6,
    "retreat_spike_delta": 2,
    "near_stop_pct": 0.5,
    "cooldown_same_key_sec": 600,
    "trading_only": True,  # 仅 工作日 9:00-16:00 发（北京时间）
}


def _log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    print(line.strip())


def _load_json(path: Path, default: dict) -> dict:
    if not path.is_file():
        return dict(default)
    try:
        with open(path, encoding="utf-8") as f:
            o = json.load(f)
        return {**default, **o} if isinstance(o, dict) else dict(default)
    except Exception:
        return dict(default)


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def _norm_code(ts_code: str) -> str:
    s = (ts_code or "").strip().upper()
    if "." in s:
        s = s.split(".")[0]
    s = s.replace("SH", "").replace("SZ", "").replace("BJ", "")
    return s[-6:] if len(s) >= 6 else s.zfill(6)[:6]


def _daemon_get(path: str) -> dict[str, Any] | None:
    url = f"{DAEMON.rstrip('/')}{path}"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        return json.loads(body)
    except Exception as e:
        _log(f"daemon GET {path} fail: {e}")
        return None


def _daemon_post(tool: str, args: dict) -> dict[str, Any] | None:
    url = f"{DAEMON.rstrip('/')}/skill/{tool}"
    data = json.dumps(args or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST", headers={"Content-Type": "application/json", "X-YOGA-Source": "push-watch"}
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        return json.loads(body)
    except urllib.error.HTTPError as e:
        _log(f"daemon HTTP {e.code} {tool}")
        return None
    except Exception as e:
        _log(f"daemon fail {tool}: {e}")
        return None


def _parse_overview_data(card: dict) -> dict[str, Any]:
    """从 /skill/get_market_overview 的 data 里抽 regime / 退潮数"""
    out: dict[str, Any] = {
        "regime": "",
        "retreat_n": 0,
        "retreat_list": [],
        "pos_limit": "",
    }
    raw = card.get("data")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = None
    if not isinstance(raw, dict):
        return out
    ms = raw.get("市场状态") or {}
    out["regime"] = (ms.get("regime") or ms.get("bucket") or "") or ""
    warn = ms.get("退潮预警")
    if isinstance(warn, list):
        out["retreat_n"] = len(warn)
        out["retreat_list"] = warn[:8]
    out["pos_limit"] = str(ms.get("仓位上限", ""))
    return out


def _in_trading_window(cfg: dict) -> bool:
    if not cfg.get("trading_only"):
        return True
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    h, m, s = now.hour, now.minute, now.second
    sec = h * 3600 + m * 60 + s
    o = 9 * 3600
    c = 16 * 3600
    return o <= sec < c


def _can_send(state: dict, key: str, cooldown: int) -> bool:
    last = (state.get("last_sent") or {}).get(key, 0)
    return (time.time() - float(last)) >= cooldown


def _mark_sent(state: dict, key: str) -> None:
    st = state.setdefault("last_sent", {})
    st[key] = time.time()


def run_tick(dry_run: bool = False) -> int:
    cfg = _load_json(CONFIG_PATH, DEFAULT_CONFIG)
    if not cfg.get("enabled", True):
        _log("push disabled in config; exit 0")
        return 0

    if not _in_trading_window(cfg) and not dry_run:
        _log("outside trading window; skip (use trading_only=false to always run)")
        return 0

    state = _load_json(STATE_PATH, {
        "last_regime": None,
        "last_retreat_n": None,
        "last_sent": {},
        "stop_notified": {},
    })

    alerts: list[str] = []
    now_str = datetime.now().strftime("%H:%M")

    # 0) daemon 健康（/health）
    health = _daemon_get("/health")
    if not health or health.get("status") != "ok":
        if _can_send(state, "daemon_down", 3600 * 4):
            alerts.append(
                f"🚨 YOGA daemon 无响应 {now_str} — 请检查 127.0.0.1:7878 与 launchd com.yoga.daemon"
            )
            _mark_sent(state, "daemon_down")
    # 拉 overview
    mo = _daemon_post("get_market_overview", {})
    if mo and mo.get("ok"):
        info = _parse_overview_data(mo)
        regime = info["regime"] or "未知"
        rn = int(info["retreat_n"] or 0)
        th = int(cfg.get("retreat_warn_at", 6))
        delta = int(cfg.get("retreat_spike_delta", 2))
        last_r = state.get("last_regime")
        last_rn = state.get("last_retreat_n")

        if last_r and regime and regime != last_r:
            k = f"regime:{regime}"
            if _can_send(state, k, int(cfg.get("cooldown_same_key_sec", 600))):
                alerts.append(
                    f"📊 大盘 Regime 变化\n{last_r!r} → {regime!r}\n仓位上限提示: {info.get('pos_limit', '')}"
                )
                _mark_sent(state, k)

        if last_rn is not None:
            if rn >= th and (rn - int(last_rn)) >= delta and rn > int(last_rn):
                k = f"retreat_spike:{date.today().isoformat()}"
                if _can_send(state, k, int(cfg.get("cooldown_same_key_sec", 600))):
                    lst = "\n".join(f"  - {x}" for x in (info.get("retreat_list") or [])[:6])
                    alerts.append(
                        f"🌊 退潮预警加重 {int(last_rn)} → {rn} 条 (≥{th})\n{lst}"
                    )
                    _mark_sent(state, k)

        state["last_regime"] = regime
        state["last_retreat_n"] = rn

    # 1) 持仓：止损/临近止损
    pos = _daemon_post("get_my_positions", {})
    codes: list[str] = []
    positions: list[dict] = []
    if pos and pos.get("ok"):
        data = pos.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = None
        if isinstance(data, str):
            data = None
        if isinstance(data, dict):
            raw = data.get("positions", [])
            if isinstance(raw, list):
                positions = raw
        for p in positions:
            c = _norm_code(p.get("ts_code", ""))
            if c and c.isdigit():
                codes.append(c)

    price_map: dict[str, dict] = {}
    if codes:
        q = _daemon_post("get_realtime_quote", {"codes": codes})
        if q and q.get("ok"):
            qd = q.get("data")
            if isinstance(qd, str):
                try:
                    qd = json.loads(qd)
                except Exception:
                    qd = None
            rows: list[dict] = []
            if isinstance(qd, dict) and "data" in qd and isinstance(qd["data"], list):
                rows = qd["data"]
            elif isinstance(qd, list):
                rows = qd
            for r in rows:
                if isinstance(r, dict):
                    c0 = str(r.get("code", "") or "").zfill(6)
                    if c0.isdigit():
                        price_map[c0] = r

    for p in positions:
        code = _norm_code(p.get("ts_code", ""))
        name = p.get("name", code)
        stop = p.get("stop_loss")
        row = price_map.get(code, {})
        price = float(row.get("price") or 0) or 0.0
        if not price:
            price = float(row.get("last") or 0) or 0.0
        if not price or stop is None:
            continue
        stop_f = float(stop)
        near_pct = float(cfg.get("near_stop_pct", 0.5))
        n_key = f"near_stop:{code}:{date.today().isoformat()}"

        if price <= stop_f + 1e-6:
            if not state.get("stop_notified", {}).get(code):
                alerts.append(
                    f"⛔ 止损触发 {name}({code}) 现价 {price:.2f} ≤ 止损 {stop_f:.2f}"
                )
                state.setdefault("stop_notified", {})[code] = time.time()
        elif stop_f > 0 and price <= stop_f * (1 + near_pct / 100.0) and _can_send(
            state, n_key, 3600 * 3
        ):
            alerts.append(
                f"⚠️ 接近止损 {name}({code}) 现价 {price:.2f} 距止损 {stop_f:.2f} 在 {near_pct}% 内"
            )
            _mark_sent(state, n_key)

    if price_map and state.get("stop_notified"):
        for c in list((state.get("stop_notified") or {}).keys()):
            row = price_map.get(c, {})
            pr = float(row.get("price") or row.get("last") or 0) or 0.0
            for p in positions:
                if _norm_code(p.get("ts_code", "")) == c and p.get("stop_loss") is not None:
                    if pr > float(p["stop_loss"]) + 1e-3:
                        state["stop_notified"].pop(c, None)

    if not alerts:
        _log("tick ok, no alerts")
        _save_json(STATE_PATH, state)
        return 0

    body = "━━ YOGA 主动推送 ━━\n" + "\n\n".join(alerts)
    _log(f"alerts: {len(alerts)}")
    for a in alerts:
        _log(f"  {a[:80]}")

    if dry_run:
        print(body)
        _save_json(STATE_PATH, state)
        return 0

    r = push_text(body)
    if r.get("ok"):
        _log("telegram sent ok")
    else:
        _log(f"telegram send fail: {r.get('error')}")
        return 1

    _save_json(STATE_PATH, state)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="send a single test message and exit")
    args = ap.parse_args()

    if args.self_test:
        env = load_hermes_env()
        t = f"🧪 YOGA push self-test {datetime.now().isoformat()}"
        r = push_text(t)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    return run_tick(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
