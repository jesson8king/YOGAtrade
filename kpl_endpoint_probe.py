#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KPL 接口探针 — 交易时段周期性探测「盘中预警类」与主干接口是否返回可用 JSON。

输出：
  logs/kpl_probe.jsonl        每次探测一行 JSON（append）
  logs/kpl_probe_launchd.log  launchd stdout（人类可读摘要）

告警（可选）：
  config.json 配置 wechat_webhook 时：
    · 连续 ALERT_STREAK_THRESHOLD 次「YiDong + ZhaBan + DaFuHuiChe」三者均无可用响应 → 推送企微
    · baseline_sentiment 连续 BASELINE_STREAK_THRESHOLD 次失败 → 推送企微（主干疑似不可用）
  同类告警最短间隔 ALERT_COOLDOWN_SEC，防止刷屏。

用法：
  YOGA_BASE_PATH=/path/to/jaeger_base python3 kpl_endpoint_probe.py
 launchd：见 ~/Library/LaunchAgents/com.yoga.kpl-probe.plist
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, time as dtime
from typing import Any, Dict, List, Optional, Tuple

BASE = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

LOG_DIR = os.path.join(BASE, "logs")
TRACK_DIR = os.path.join(BASE, "track")
STATE_PATH = os.path.join(TRACK_DIR, "kpl_probe_state.json")
JSONL_PATH = os.path.join(LOG_DIR, "kpl_probe.jsonl")

ALERT_STREAK_THRESHOLD = 3
BASELINE_STREAK_THRESHOLD = 2
ALERT_COOLDOWN_SEC = 1800


def _in_cn_session(dt: datetime | None = None) -> bool:
    dt = dt or datetime.now()
    if dt.weekday() >= 5:
        return False
    t = dt.time()
    am = dtime(9, 30) <= t <= dtime(11, 30)
    pm = dtime(13, 0) <= t <= dtime(15, 0)
    return am or pm


def _payload_ok(data: Any) -> Tuple[bool, str]:
    if data is None:
        return False, "none"
    if not isinstance(data, dict):
        return True, type(data).__name__
    ec = str(data.get("errcode", data.get("ErrCode", "0")))
    if ec not in ("0", "", "None"):
        return False, f"errcode={ec}"
    for k in ("list", "info", "data", "List"):
        v = data.get(k)
        if isinstance(v, list):
            return True, f"{k}[{len(v)}]"
        if isinstance(v, dict) and len(v) > 0:
            return True, f"{k}{{n={len(v)}}}"
    return True, "empty_ok"


def _load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st: dict) -> None:
    os.makedirs(TRACK_DIR, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


def _push_wechat(webhook: str, title: str, body: str) -> None:
    import requests

    content = f"🩺 [KPL探针] {title}\n\n{body}\n\n时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    requests.post(
        webhook,
        json={"msgtype": "text", "text": {"content": content}},
        timeout=8,
    )


def main() -> int:
    os.makedirs(LOG_DIR, exist_ok=True)

    now = datetime.now()
    if not _in_cn_session(now):
        print(f"[kpl-probe] skip (outside A-share session) {now.isoformat(timespec='seconds')}")
        return 0

    logging.getLogger("kaipanla").setLevel(logging.WARNING)

    from kaipanla_client import HOST_HISTORY, HOST_L2, HOST_REALTIME, KaipanlaClient

    cfg_path = os.path.join(BASE, "config.json")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        print(f"[kpl-probe] ERROR no config.json: {e}")
        return 1

    webhook = (cfg.get("wechat_webhook") or "").strip()

    # (label, host, params) — cache_key=None 强制不走磁盘缓存
    probes: List[Tuple[str, str, dict]] = [
        (
            "baseline_sentiment",
            HOST_REALTIME,
            {"a": "ChangeStatistics", "apiv": "w33", "c": "HomeDingPan"},
        ),
        (
            "YiDong_90",
            HOST_REALTIME,
            {
                "a": "YiDong",
                "st": "200",
                "c": "HomeDingPan",
                "Type": "90",
                "PhoneOSNew": "1",
            },
        ),
        (
            "ZhaBan",
            HOST_REALTIME,
            {"a": "ZhaBan", "st": "200", "c": "HomeDingPan", "PhoneOSNew": "1"},
        ),
        (
            "DaFuHuiChe",
            HOST_REALTIME,
            {
                "a": "DaFuHuiChe",
                "st": "200",
                "c": "HomeDingPan",
                "Type": "1",
                "PhoneOSNew": "1",
            },
        ),
        (
            "JJZT_THS",
            HOST_REALTIME,
            {"a": "JJZT_THS", "st": "200", "c": "HomeDingPan", "PhoneOSNew": "1"},
        ),
        (
            "GetBKJJ_W36",
            HOST_L2,
            {"a": "GetBKJJ_W36", "apiv": "w41", "c": "ZhiShuL2Data"},
        ),
        (
            "Radar",
            HOST_REALTIME,
            {
                "a": "Radar",
                "st": "100",
                "apiv": "w33",
                "c": "HomeDingPan",
                "Index": "0",
                "PhoneOSNew": "1",
            },
        ),
        (
            "DLHBBoard",
            HOST_REALTIME,
            {
                "a": "DLHBBoard",
                "st": "100",
                "apiv": "w33",
                "c": "HomeDingPan",
                "Index": "0",
            },
        ),
        (
            "theme_InfoList",
            "https://applhb.longhuvip.com",
            {"a": "InfoList", "c": "Theme", "apiv": "w43"},
        ),
        (
            "hist_ChangeStatistics",
            HOST_HISTORY,
            {
                "a": "ChangeStatistics",
                "st": "100",
                "apiv": cfg.get("kaipanla", {}).get("apiv", "w44"),
                "c": "HisHomeDingPan",
                "Index": "0",
            },
        ),
    ]

    client = KaipanlaClient(cfg_path)
    row: Dict[str, Any] = {
        "ts": now.isoformat(timespec="seconds"),
        "session": "open",
        "results": {},
    }

    for label, host, params in probes:
        t0 = time.perf_counter()
        try:
            data = client._request(host, params, cache_key=None, cache_ttl=60)
            ms = round((time.perf_counter() - t0) * 1000)
            ok, hint = _payload_ok(data)
            row["results"][label] = {"ok": ok, "hint": hint, "ms": ms}
        except Exception as e:
            ms = round((time.perf_counter() - t0) * 1000)
            row["results"][label] = {"ok": False, "hint": f"exc:{e}", "ms": ms}

    alert_triple_bad = all(
        not row["results"].get(k, {}).get("ok", False)
        for k in ("YiDong_90", "ZhaBan", "DaFuHuiChe")
    )
    baseline_bad = not row["results"].get("baseline_sentiment", {}).get("ok", False)

    st = _load_state()
    epoch = time.time()

    if alert_triple_bad:
        st["alert_streak"] = int(st.get("alert_streak", 0)) + 1
    else:
        st["alert_streak"] = 0

    if baseline_bad:
        st["baseline_streak"] = int(st.get("baseline_streak", 0)) + 1
    else:
        st["baseline_streak"] = 0

    row["derived"] = {
        "alert_triple_bad": alert_triple_bad,
        "baseline_bad": baseline_bad,
        "alert_streak": st["alert_streak"],
        "baseline_streak": st["baseline_streak"],
    }

    with open(JSONL_PATH, "a", encoding="utf-8") as jf:
        jf.write(json.dumps(row, ensure_ascii=False) + "\n")

    summary_parts = [
        f"{k}:{'✓' if v.get('ok') else '✗'}{v.get('hint','')}"
        for k, v in row["results"].items()
    ]
    print(f"[kpl-probe] {row['ts']} " + " | ".join(summary_parts[:6]) + " …")

    # 企微告警
    if webhook:
        last_alert = float(st.get("last_alert_epoch", 0))
        cool_ok = epoch - last_alert >= ALERT_COOLDOWN_SEC

        if st["alert_streak"] >= ALERT_STREAK_THRESHOLD and cool_ok:
            body = (
                f"YiDong/ZhaBan/DaFuHuiChe 已连续 {st['alert_streak']} 次同时不可用。\n"
                f"详见 JSONL: kpl_probe.jsonl\n"
                f"本轮 derived={row['derived']}"
            )
            try:
                _push_wechat(webhook, "盘中预警三条主干道疑似失效", body)
                st["last_alert_epoch"] = epoch
                st["last_alert_reason"] = "alert_triple"
            except Exception as e:
                print(f"[kpl-probe] wechat push failed: {e}")

        elif st["baseline_streak"] >= BASELINE_STREAK_THRESHOLD and cool_ok:
            body = (
                f"baseline_sentiment 已连续 {st['baseline_streak']} 次失败。\n"
                f"可能 Token/DNS/主干网关异常。\n"
                f"本轮 derived={row['derived']}"
            )
            try:
                _push_wechat(webhook, "KPL 主干接口疑似不可用", body)
                st["last_alert_epoch"] = epoch
                st["last_alert_reason"] = "baseline"
            except Exception as e:
                print(f"[kpl-probe] wechat push failed: {e}")

    _save_state(st)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
