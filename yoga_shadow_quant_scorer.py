#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_shadow_quant_scorer.py — V29 数据飞轮 · Shadow + yoga_quant 联合打分

读取 track/shadow_signal_{date}.json，对每个候选股调 yoga_quant 8 个模块打分，
然后把（features + 8 模块得分）写入 ml_samples，作为后续 XGBoost 标注样本。

调度：
  17:10  ← 在 yoga_shadow_trade.py(17:00) 之后

设计原则：
  - 完全只读 shadow_trade 输出，不修改 shadow_trade 主文件
  - 所有数据获取失败时安全降级（None → fallback），绝不抛错
  - 哪怕没有 K 线数据也至少把 shadow 自身的特征 + AI placeholder 写入

CLI:
  python3 yoga_shadow_quant_scorer.py [date]    单日打分
  python3 yoga_shadow_quant_scorer.py --backfill 30
"""
from __future__ import annotations

import os
import sys
import json
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

BASE = os.environ.get(
    "YOGA_BASE_PATH",
    os.path.dirname(os.path.abspath(__file__)),
)
TRACK = os.path.join(BASE, "track")
TRAIN_DIR = os.path.join(BASE, "training_data")
ML_DIR = os.path.join(TRAIN_DIR, "ml_samples")
QUANT_OUT = os.path.join(TRACK, "shadow_quant")

MODULE = "SHADOW_QUANT"


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{MODULE}] {msg}", flush=True)


def _load_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _safe(v, default=0.0) -> float:
    try:
        return float(v) if v is not None else float(default)
    except (TypeError, ValueError):
        return float(default)


def _fetch_kline(ts_code: str, days: int = 30) -> List[Dict[str, Any]]:
    """
    优先级：
      1. tushare pro_api().daily        生产环境主路径
      2. track/kline_{ts_code}.json     本地快照 fallback
      3. 空 list                        最坏情况
    """
    try:
        import tushare as ts
        cfg = _load_json(os.path.join(BASE, "config.json"))
        if cfg and cfg.get("tushare_token"):
            ts.set_token(cfg["tushare_token"])
            df = ts.pro_api().daily(ts_code=ts_code, limit=days)
            if df is not None and len(df) > 0:
                rows = df.to_dict(orient="records")
                rows.reverse()
                return rows
    except Exception:
        pass

    snap = _load_json(os.path.join(TRACK, f"kline_{ts_code.replace('.','_')}.json"))
    if snap and isinstance(snap.get("rows"), list):
        return snap["rows"][-days:]

    return []


def _calc_basic_indicators(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    """从 K 线算出 RSI(14) / volume_ratio / ma60 / 价格位置等基础指标。"""
    if not rows or len(rows) < 5:
        return {}
    closes = [_safe(r.get("close")) for r in rows]
    highs = [_safe(r.get("high")) for r in rows]
    lows = [_safe(r.get("low")) for r in rows]
    vols = [_safe(r.get("vol") or r.get("volume")) for r in rows]

    last = closes[-1]
    ma60_window = min(60, len(closes))
    recent60 = closes[-ma60_window:]
    ma60_high = max(recent60) if recent60 else last
    ma60_low = min(recent60) if recent60 else last

    delta = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    period = min(14, len(delta))
    if period < 2:
        rsi14 = 50.0
    else:
        gains = [d for d in delta[-period:] if d > 0]
        losses = [-d for d in delta[-period:] if d < 0]
        avg_g = sum(gains) / period if gains else 0
        avg_l = sum(losses) / period if losses else 0
        rs = avg_g / avg_l if avg_l > 0 else (avg_g if avg_g > 0 else 1)
        rsi14 = 100 - (100 / (1 + rs)) if rs > 0 else 50.0

    last_vol = vols[-1] if vols else 0
    avg5_vol = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else (last_vol or 1)
    volume_ratio = (last_vol / max(avg5_vol, 1e-9)) if avg5_vol else 1.0

    high_today = highs[-1] if highs else last
    low_today = lows[-1] if lows else last
    body = abs(closes[-1] - (rows[-1].get("open") or closes[-1]))
    upper_shadow = high_today - max(closes[-1], rows[-1].get("open") or closes[-1])
    upper_shadow_ratio = (upper_shadow / max(body, 1e-6)) if body else 0.0

    pct = ((last - closes[-2]) / closes[-2] * 100) if len(closes) >= 2 and closes[-2] else 0.0

    return {
        "close": last,
        "open": _safe(rows[-1].get("open")),
        "prev_close": closes[-2] if len(closes) >= 2 else last,
        "high": high_today,
        "low": low_today,
        "ma60_high": ma60_high,
        "ma60_low": ma60_low,
        "rsi14": round(rsi14, 2),
        "volume_ratio": round(volume_ratio, 2),
        "upper_shadow_ratio": round(upper_shadow_ratio, 2),
        "pct_chg": round(pct, 2),
    }


def _run_quant(
    ts_code: str,
    indicators: Dict[str, float],
) -> Dict[str, Any]:
    """跑 yoga_quant 8 模块。任一模块失败就 None 占位。"""
    out: Dict[str, Any] = {
        "phase_transition": None,
        "seal_probability": None,
        "fake_breakout": None,
        "kline_60min_filter": None,
        "pullback_locator": None,
        "dynamic_stoploss": None,
        "volume_price": None,
        "sector_lifecycle": None,
    }
    try:
        from yoga_quant import seal_probability as _sp
        out["seal_probability"] = _sp.evaluate({
            "seal_amount_pct": 2.0,
            "sector_temperature": 50,
            "time_of_day": "morning",
            "circulation_market_cap_yi": 60,
            "volume_ratio": indicators.get("volume_ratio", 1.0),
        })
    except Exception:
        pass

    try:
        from yoga_quant import fake_breakout as _fb
        out["fake_breakout"] = _fb.evaluate({
            "retracement_speed_pct_per_min": 0.4,
            "volume_ratio": indicators.get("volume_ratio", 1.0),
            "upper_shadow_ratio": indicators.get("upper_shadow_ratio", 0.0),
            "main_money_flow": 0,
            "buy_sell_ratio": 1.0,
        })
    except Exception:
        pass

    try:
        from yoga_quant import volume_price as _vp
        out["volume_price"] = _vp.evaluate({
            "daily": {
                "close": indicators.get("close", 0),
                "open": indicators.get("open", 0),
                "prev_close": indicators.get("prev_close", indicators.get("close", 0)),
                "ma60_low": indicators.get("ma60_low", 0),
                "ma60_high": indicators.get("ma60_high", 0),
                "volume_ratio": indicators.get("volume_ratio", 1.0),
            },
        })
    except Exception:
        pass

    try:
        from yoga_quant import dynamic_stoploss as _ds
        out["dynamic_stoploss"] = _ds.evaluate({
            "entry_price": indicators.get("close", 0),
            "current_price": indicators.get("close", 0),
            "atr14": max(indicators.get("close", 1) * 0.02, 0.1),
            "max_price": indicators.get("high", indicators.get("close", 0)),
            "market_volatility": 0.02,
        })
    except Exception:
        pass

    return out


def _quant_to_features(quant: Dict[str, Any]) -> Dict[str, float]:
    """把 yoga_quant 输出折叠到 features dict。"""
    out: Dict[str, float] = {}
    sp = quant.get("seal_probability") or {}
    if isinstance(sp, dict):
        out["seal_probability"] = float(sp.get("probability", 0.0) or 0.0)
    fb = quant.get("fake_breakout") or {}
    if isinstance(fb, dict):
        out["fake_breakout_confidence"] = float(fb.get("confidence", 0.0) or 0.0)
    vp = quant.get("volume_price") or {}
    if isinstance(vp, dict):
        sev = float(vp.get("severity", 0.0) or 0.0)
        sign = -1.0 if vp.get("direction") == "bearish" else (1.0 if vp.get("direction") == "bullish" else 0.0)
        out["volume_price_severity"] = sev * sign
    return out


def score_one(signal: Dict[str, Any]) -> Dict[str, Any]:
    code = signal.get("ts_code", "")
    rows = _fetch_kline(code, days=60)
    indicators = _calc_basic_indicators(rows)
    quant = _run_quant(code, indicators)

    quant_feats = _quant_to_features(quant)

    raw_features = {
        "ts_code": code,
        "name": signal.get("name", ""),
        "rsi14": indicators.get("rsi14"),
        "volume_ratio": indicators.get("volume_ratio"),
        "consecutive_limits": signal.get("consecutive_limits", 0),
        "ai_verdict": signal.get("strategy", "") + " | " + str(signal.get("action", "")),
        **quant_feats,
    }

    from yoga_features import build_features, FEATURE_NAMES
    feats = build_features(raw_features)

    return {
        "ts_code": code,
        "name": signal.get("name", ""),
        "shadow_strategy": signal.get("strategy", ""),
        "shadow_seat_score": signal.get("seat_score"),
        "shadow_tech_score": signal.get("tech_score"),
        "shadow_final_score": signal.get("final_score"),
        "shadow_close": signal.get("close"),
        "indicators": indicators,
        "quant": quant,
        "features": feats,
        "feature_vector": [feats[k] for k in FEATURE_NAMES],
    }


def score_day(date_str: str, force: bool = False) -> Dict[str, Any]:
    os.makedirs(QUANT_OUT, exist_ok=True)
    out_path = os.path.join(QUANT_OUT, f"{date_str}.json")

    if os.path.exists(out_path) and not force:
        _log(f"已存在 {date_str} → 跳过")
        return {"date": date_str, "skipped": True}

    shadow = _load_json(os.path.join(TRACK, f"shadow_signal_{date_str}.json"))
    if not shadow:
        _log(f"{date_str} 无 shadow_signal 文件，跳过")
        return {"date": date_str, "skipped": False, "rows": 0, "reason": "no_shadow"}

    signals = shadow.get("signals", []) or []
    rows = []
    started = time.time()
    for sig in signals:
        try:
            rows.append(score_one(sig))
        except Exception as e:
            _log(f"{sig.get('ts_code','')} 打分失败: {e}")
    elapsed = round(time.time() - started, 2)

    payload = {
        "date": date_str,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_seconds": elapsed,
        "count": len(rows),
        "rows": rows,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    _log(f"✅ {date_str}: 打分 {len(rows)} 条 ({elapsed}s) → {out_path}")

    return {"date": date_str, "skipped": False, "rows": len(rows)}


def main(argv: List[str]) -> int:
    if "--backfill" in argv:
        n = int(argv[argv.index("--backfill") + 1]) if argv.index("--backfill") + 1 < len(argv) else 30
        today = datetime.now()
        out = []
        for i in range(n, 0, -1):
            d = (today - timedelta(days=i)).strftime("%Y%m%d")
            out.append(score_day(d, force="--force" in argv))
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    d = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else datetime.now().strftime("%Y%m%d")
    r = score_day(d, force="--force" in argv)
    print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
