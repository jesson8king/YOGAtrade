#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validate YOGA quant models with latest 5-day local data.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime

from yoga_quant_models import (
    atr_dynamic_stop,
    emotion_phase_transition,
    fake_breakout_filter,
    kline60_noise_filter,
    multi_tf_divergence,
    pullback_entry_locator,
    seal_probability_model,
    sector_lifecycle_judge,
)

BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, "track")


def _load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _latest(pattern: str):
    files = sorted(glob.glob(pattern))
    return files[-1] if files else None


def validate_emotion_5d() -> dict:
    files = sorted(glob.glob(os.path.join(TRACK_PATH, "emotion_phase_*.json")))[-6:]
    if len(files) < 2:
        return {"ok": False, "reason": "emotion_phase samples not enough"}

    rows = [_load_json(f, {}) for f in files]
    checks = []
    for i in range(1, len(rows)):
        prev = rows[i - 1]
        cur = rows[i]
        st = cur.get("stats", {})
        kp = cur.get("kpl_metrics", {})

        hist_rows = rows[max(0, i - 5):i]
        hist_zt = [r.get("stats", {}).get("kpl_rt_zt", r.get("stats", {}).get("limit_up_count", 0)) for r in hist_rows]
        hist_height = [r.get("stats", {}).get("kpl_rt_lbgd", r.get("stats", {}).get("max_streak", 0)) for r in hist_rows]
        hist_lianban = [r.get("stats", {}).get("streak_count", 0) for r in hist_rows]
        hist_zhaban = [r.get("stats", {}).get("broken_count", 0) for r in hist_rows]
        hist_seal = [r.get("kpl_metrics", {}).get("seal_rate", 0) for r in hist_rows]
        hist_money = [
            r.get("stats", {}).get("kpl_money_effect", {}).get("money_effect", r.get("stats", {}).get("kpl_up_ratio", 0))
            for r in hist_rows
        ]

        model = emotion_phase_transition(
            zt_count=int(st.get("kpl_rt_zt", st.get("limit_up_count", 0)) or 0),
            lianban_height=int(st.get("kpl_rt_lbgd", st.get("max_streak", 0)) or 0),
            lianban_count=int(st.get("streak_count", 0) or 0),
            zhaban_count=int(st.get("broken_count", 0) or 0),
            seal_rate=float(kp.get("seal_rate", 0) or 0),
            money_effect=float(st.get("kpl_up_ratio", 0) or 0),
            hist_zt=hist_zt,
            hist_height=hist_height,
            hist_lianban=hist_lianban,
            hist_zhaban=hist_zhaban,
            hist_seal=hist_seal,
            hist_money=hist_money,
        )
        actual_phase = cur.get("emotion_phase", "")
        checks.append(
            {
                "date": cur.get("trade_date"),
                "model_phase": model.get("phase"),
                "actual_phase": actual_phase,
                "phase_match": model.get("phase") == actual_phase,
                "warning": model.get("transition_warning"),
            }
        )

    acc = sum(1 for x in checks if x["phase_match"]) / max(len(checks), 1)
    return {"ok": True, "samples": len(checks), "phase_match_rate": round(acc, 3), "details": checks}


def validate_sector_lifecycle() -> dict:
    files = sorted(glob.glob(os.path.join(TRACK_PATH, "sector_rotation_*.json")))[-5:]
    if len(files) < 3:
        return {"ok": False, "reason": "sector_rotation samples not enough"}

    sector_hist = {}
    for idx, f in enumerate(files):
        d = _load_json(f, {})
        for row in d.get("hot_sectors", [])[:20]:
            name = str(row.get("name", "")).strip()
            if not name:
                continue
            sector_hist.setdefault(name, [0] * len(files))
            sector_hist[name][idx] = int(float(row.get("count", row.get("hot_count", 1)) or 1))

    lifecycle = []
    for sec, zt_counts in list(sector_hist.items())[:15]:
        days_active = sum(1 for x in zt_counts if x > 0)
        dragon = [min(6, 1 + int(x / 3)) for x in zt_counts]
        avg_pct = [float(x) * 0.35 for x in zt_counts]
        new_ratio = [0.55 if x <= 2 else 0.35 for x in zt_counts]
        lc = sector_lifecycle_judge(days_active, zt_counts, dragon, avg_pct, new_ratio)
        lifecycle.append({"sector": sec, "zt_counts": zt_counts, **lc})
    return {"ok": True, "samples": len(lifecycle), "details": lifecycle}


def validate_sanity_models() -> dict:
    # #2
    seal = seal_probability_model(9.3, 2.4, 8.8, 2200, 260, 5, 70, 58, "14:36", 120, True)
    # #3
    fake = fake_breakout_filter(
        [10, 10.1, 10.2, 10.35, 10.4, 10.31, 10.12, 10.05],
        [1, 1, 2, 2, 2, 1, 1, 1],
        2.2,
        4.0,
        0.9,
        -1000,
        50,
        10.3,
        10.05,
    )
    # #4
    bars = [{"open": 1 + i * 0.01, "high": 1.04 + i * 0.01, "low": 0.99 + i * 0.01, "close": 1.02 + i * 0.01, "volume": 1000} for i in range(20)]
    noise = kline60_noise_filter(bars)
    # #5
    pullback = pullback_entry_locator(
        closes=[10 + i * 0.05 for i in range(30)],
        volumes=[100] * 30,
        highs=[10.2 + i * 0.05 for i in range(30)],
        lows=[9.9 + i * 0.04 for i in range(30)],
        ma5=11.35,
        ma10=11.2,
        ma20=10.9,
        current_pct=-1.1,
        sector_hot=True,
    )
    # #6
    stop = atr_dynamic_stop(
        entry_price=10.0,
        current_price=10.8,
        closes=[10.0, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6],
        highs=[10.2, 10.3, 10.35, 10.4, 10.5, 10.7, 10.9],
        lows=[9.9, 10.0, 10.1, 10.2, 10.3, 10.4, 10.5],
        holding_days=2,
        market_volatility=55,
        is_trend_stock=True,
    )
    # #7
    div = multi_tf_divergence(
        daily_closes=[10, 10.2, 10.35, 10.4, 10.45, 10.5, 10.55, 10.6, 10.65, 10.7],
        daily_volumes=[100, 105, 100, 98, 95, 92, 88, 86, 84, 82],
        min60_closes=[10 + i * 0.02 for i in range(20)],
        min60_volumes=[100 - i for i in range(20)],
        min15_closes=[10 + i * 0.01 for i in range(40)],
        min15_volumes=[120 - i for i in range(40)],
    )
    return {"seal": seal, "fake_breakout": fake, "noise_60m": noise, "pullback": pullback, "atr_stop": stop, "divergence": div}


def main():
    out = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": "latest_5_days",
        "emotion_phase_validation": validate_emotion_5d(),
        "sector_lifecycle_validation": validate_sector_lifecycle(),
        "sanity_models_2_to_7": validate_sanity_models(),
    }
    day = datetime.now().strftime("%Y%m%d")
    out_file = os.path.join(TRACK_PATH, f"quant_model_validation_{day}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"[OK] quant validation saved: {out_file}")
    print(
        "emotion_match_rate=",
        out.get("emotion_phase_validation", {}).get("phase_match_rate"),
        " lifecycle_samples=",
        out.get("sector_lifecycle_validation", {}).get("samples"),
    )


if __name__ == "__main__":
    main()
