#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_truth_recorder.py — V29 数据飞轮 · 真值回填管线

核心目的：
  把每日 brain_evening + judgement_log + pick result 的所有候选股，
  打成 (features_13d, ai_verdict, math_veto, opus_review, t1/t2/t3 实测涨跌, hit_target/stop)
  的标准 ML 样本，存到 training_data/ml_samples/{date}.jsonl，供 XGBoost / LoRA 共享。

调度：
  每日 17:25 调用 record(today)         — 当日盘后立刻把 t0/t1 真值写入
  每日 17:25 调用 record(today-1)        — T+2 真值补全
  每日 17:25 调用 record(today-3)        — T+3 真值补全（最终标签）

标签定义（与 yoga 终极目标对齐：T+1/T+2 拿 3-5%）：
  hit_target_3pct: t1_high 或 t2_high 触及 entry_price * 1.03  → 1.0
  hit_target_5pct: t1_high 或 t2_high 触及 entry_price * 1.05  → 1.0
  hit_stop_2pct  : t1_low  或 t2_low  跌破 entry_price * 0.98  → 1.0
  positive_label : t2_pct  >= 3.0                              → 1.0  (XGBoost 主标签)

输出：
  training_data/ml_samples/{date}.jsonl     — 每日 ML 训练样本
  training_data/ml_samples/_summary.json    — 累计样本统计

CLI:
  python3 yoga_truth_recorder.py record [date]    单日回填
  python3 yoga_truth_recorder.py backfill [N]     回填最近 N 天
  python3 yoga_truth_recorder.py status           查看累计样本量
"""
from __future__ import annotations

import os
import sys
import json
import glob
import csv
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from yoga_runtime import write_task_status

BASE = os.environ.get(
    "YOGA_BASE_PATH",
    os.path.dirname(os.path.abspath(__file__)),
)
TRACK = os.path.join(BASE, "track")
TRAIN_DIR = os.path.join(BASE, "training_data")
ML_DIR = os.path.join(TRAIN_DIR, "ml_samples")

MODULE = "TRUTH_REC"


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{MODULE}] {msg}", flush=True)


def _load_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        _log(f"读取失败 {path}: {e}")
        return None


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        if isinstance(v, (list, tuple)):
            for item in v:
                parsed = _safe_float(item, None)
                if parsed is not None and parsed > 0:
                    return parsed
            return default
        if isinstance(v, str):
            m = re.search(r"[-+]?\d+(?:\.\d+)?", v.replace(",", ""))
            if m:
                return float(m.group())
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _normalize_code(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if "." in s:
        s = s.split(".")[0]
    return s.zfill(6) if s.isdigit() else ""


def _normalize_ts_code(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if "." in s:
        code, suffix = s.split(".", 1)
        code = _normalize_code(code)
        if code and suffix in ("SH", "SZ", "BJ"):
            return f"{code}.{suffix}"
    code = _normalize_code(s)
    if not code:
        return ""
    suffix = ".SH" if code.startswith(("5", "6", "9")) else ".SZ"
    return f"{code}{suffix}"


def _code_key(raw: Any) -> str:
    return _normalize_code(raw)


def _entry_price_from(row: Dict[str, Any]) -> float:
    for key in ("entry_price_num", "entry_price", "watch_price", "buy_price", "close", "t0_close"):
        value = _safe_float(row.get(key), 0.0)
        if value > 0:
            return value
    zone = row.get("entry_zone")
    value = _safe_float(zone, 0.0)
    if value > 0:
        return value
    return 0.0


def _merge_row(base: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """合并候选字段：已有非空值优先，新增字段补齐。"""
    for k, v in incoming.items():
        if k == "_pick_truth":
            truth = base.setdefault("_pick_truth", {})
            if isinstance(v, dict):
                for tk, tv in v.items():
                    if tv not in (None, ""):
                        truth[tk] = tv
            continue
        if (
            k not in base
            or base.get(k) in (None, "", [], {})
            or (k in ("entry_price", "entry_price_num", "watch_price", "buy_price")
                and _safe_float(base.get(k), 0.0) <= 0
                and _safe_float(v, 0.0) > 0)
        ):
            base[k] = v
    return base


def _pick_truth_from(p: Dict[str, Any]) -> Dict[str, Any]:
    keys = (
        "t0_pct", "t0_close",
        "t1_open", "t1_close", "t1_high", "t1_low", "t1_pct",
        "t2_open", "t2_close", "t2_high", "t2_low", "t2_pct",
        "actual_pct", "hit",
    )
    return {k: p.get(k) for k in keys if p.get(k) is not None}


def _candidate_from_raw(p: Dict[str, Any], source: str) -> Optional[Dict[str, Any]]:
    if not isinstance(p, dict):
        return None
    ts_code = _normalize_ts_code(p.get("ts_code") or p.get("code") or p.get("symbol"))
    if not ts_code:
        return None
    action = p.get("action") or p.get("brain_action") or p.get("ai_verdict") or ""
    row = {
        "ts_code": ts_code,
        "code": _normalize_code(ts_code),
        "name": p.get("name", ""),
        "source": p.get("source", source),
        "action": action,
        "brain_action": p.get("brain_action") or action,
        "ai_verdict": p.get("ai_verdict") or action,
        "entry_price": _entry_price_from(p),
        "confidence": p.get("confidence"),
        "bear_score": p.get("bear_score"),
        "_pick_truth": _pick_truth_from(p),
    }
    for key in (
        "industry", "sector", "trade_style", "inst_score", "factor_score", "kpl_score",
        "lupm_score", "lupm_overnight", "lupm_data_quality", "concept_bonus",
        "narrative_bonus", "prefilter_score", "prefilter_status", "source",
        "pct_chg", "auction_amount_wan", "auction_turnover", "is_prev_zt",
        "turnover_rate", "volume_ratio", "sector_chg", "recall_path_count",
        "chip_signal", "consensus_bonus", "forecast_signal", "fund_signal",
        "hs300_signal", "dividend_signal", "broker_bonus", "narrative_layer",
        "score_detail", "inst_flags",
    ):
        if key in p:
            row[key] = p.get(key)
    return row


def _load_pipeline_index(date_str: str) -> Dict[str, Dict[str, Any]]:
    path = os.path.join(TRACK, f"pipeline_report_{date_str}.json")
    data = _load_json(path) or {}
    index: Dict[str, Dict[str, Any]] = {}
    for section in ("top_picks", "candidates", "positions"):
        for p in data.get(section, []) or []:
            row = _candidate_from_raw(p, f"pipeline_{section}")
            if not row:
                continue
            key = _code_key(row["ts_code"])
            existing = index.setdefault(key, {})
            _merge_row(existing, row)
    return index


_TRADE_DATES_CACHE: Optional[List[str]] = None
_DAILY_CACHE: Dict[str, Dict[str, Dict[str, Any]]] = {}
_BASIC_LOOKUP_CACHE: Optional[Dict[str, Dict[str, str]]] = None


def _basic_lookup() -> Dict[str, Dict[str, str]]:
    global _BASIC_LOOKUP_CACHE
    if _BASIC_LOOKUP_CACHE is not None:
        return _BASIC_LOOKUP_CACHE
    out: Dict[str, Dict[str, str]] = {}
    path = os.path.join(BASE, "basic_cache.csv")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    ts_code = _normalize_ts_code(row.get("ts_code"))
                    code = _normalize_code(ts_code)
                    if code:
                        out[code] = {
                            "ts_code": ts_code,
                            "name": row.get("name", "") or "",
                            "industry": row.get("industry", "") or "",
                        }
        except Exception as e:
            _log(f"基础资料缓存读取失败 {path}: {e}")
    _BASIC_LOOKUP_CACHE = out
    return out


def _available_daily_dates() -> List[str]:
    global _TRADE_DATES_CACHE
    if _TRADE_DATES_CACHE is not None:
        return _TRADE_DATES_CACHE
    dates = []
    daily_root = os.path.join(BASE, "daily_cache")
    for path in glob.glob(os.path.join(daily_root, "*", "daily.csv")):
        d = os.path.basename(os.path.dirname(path))
        if d.isdigit() and len(d) == 8:
            dates.append(d)
    _TRADE_DATES_CACHE = sorted(set(dates))
    return _TRADE_DATES_CACHE


def _load_daily_market(date_str: str) -> Dict[str, Dict[str, Any]]:
    if date_str in _DAILY_CACHE:
        return _DAILY_CACHE[date_str]
    out: Dict[str, Dict[str, Any]] = {}
    path = os.path.join(BASE, "daily_cache", date_str, "daily.csv")
    if not os.path.exists(path):
        _DAILY_CACHE[date_str] = out
        return out
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                ts_code = _normalize_ts_code(row.get("ts_code"))
                if ts_code:
                    out[ts_code] = row
    except Exception as e:
        _log(f"日线缓存读取失败 {path}: {e}")
    _DAILY_CACHE[date_str] = out
    return out


def _next_trade_dates(date_str: str, count: int = 2) -> List[str]:
    return [d for d in _available_daily_dates() if d > date_str][:count]


def _fill_truth_from_daily_cache(date_str: str, row: Dict[str, Any]) -> None:
    ts_code = _normalize_ts_code(row.get("ts_code"))
    if not ts_code:
        return
    truth = row.setdefault("_pick_truth", {})
    t0 = _load_daily_market(date_str).get(ts_code)
    if t0:
        truth.setdefault("t0_close", _safe_float(t0.get("close"), 0.0))
        truth.setdefault("t0_pct", _safe_float(t0.get("pct_chg"), 0.0))
        if _safe_float(row.get("entry_price"), 0.0) <= 0:
            row["entry_price"] = _safe_float(t0.get("close"), 0.0)
        row.setdefault("pct_chg", _safe_float(t0.get("pct_chg"), 0.0))

    for idx, d in enumerate(_next_trade_dates(date_str, 2), start=1):
        day = _load_daily_market(d).get(ts_code)
        if not day:
            continue
        prefix = f"t{idx}"
        truth.setdefault(f"{prefix}_open", _safe_float(day.get("open"), 0.0))
        truth.setdefault(f"{prefix}_close", _safe_float(day.get("close"), 0.0))
        truth.setdefault(f"{prefix}_high", _safe_float(day.get("high"), 0.0))
        truth.setdefault(f"{prefix}_low", _safe_float(day.get("low"), 0.0))
        truth.setdefault(f"{prefix}_pct", _safe_float(day.get("pct_chg"), 0.0))


def _enumerate_candidates(date_str: str) -> List[Dict[str, Any]]:
    """
    枚举当日的所有候选股，统一返回 [{ts_code, name, source, ai_verdict, raw_features}]
    数据源优先级：
      1. pick_{date}.json   ← 最权威（含 t1/t2 真值）
      2. brain_evening_{date}.json  ← 决策来源
      3. judgements/judgement_log_{date}.jsonl  ← AI 推送过的标的
    """
    out: Dict[str, Dict[str, Any]] = {}
    pipeline_index = _load_pipeline_index(date_str)

    pick = _load_json(os.path.join(TRACK, f"pick_{date_str}.json"))
    if pick:
        pick_lists = [
            ("pick_result", (pick.get("result") or {}).get("picks") or []),
            ("pick_top", pick.get("picks") or []),
            ("pick_decision", (pick.get("decision") or {}).get("picks") or []),
            ("pick_attack", (pick.get("decision") or {}).get("attack_plans") or []),
        ]
        for source, rows in pick_lists:
            for p in rows:
                row = _candidate_from_raw(p, source)
                if not row:
                    continue
                key = _code_key(row["ts_code"])
                out.setdefault(key, {"ts_code": row["ts_code"], "source": source})
                _merge_row(out[key], row)

    brain = _load_json(os.path.join(TRACK, f"brain_evening_{date_str}.json"))
    if brain:
        decision = brain.get("decision") or {}
        plans = (decision.get("attack_plans") or decision.get("picks") or [])
        for p in plans:
            row = _candidate_from_raw(p, "brain")
            if not row:
                continue
            key = _code_key(row["ts_code"])
            out.setdefault(key, {"ts_code": row["ts_code"], "source": "brain"})
            row["brain_reason"] = p.get("reason", "") or p.get("note", "")
            _merge_row(out[key], row)

    jpath = os.path.join(TRACK, "judgements", f"judgement_log_{date_str}.jsonl")
    if os.path.exists(jpath):
        try:
            with open(jpath, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    ts_code = _normalize_ts_code(rec.get("ts_code") or rec.get("code"))
                    if not ts_code:
                        continue
                    key = _code_key(ts_code)
                    row = out.setdefault(key, {"ts_code": ts_code, "source": "judgement"})
                    row["name"] = row.get("name") or rec.get("name", "")
                    row["ai_verdict"] = rec.get("ai_verdict") or rec.get("verdict") or ""
                    row["alert_type"] = rec.get("alert_type") or rec.get("trigger", "")
                    row["math_veto"] = bool(rec.get("math_veto") or rec.get("vetoed"))
                    row["opus_review"] = rec.get("opus_review") or rec.get("opus_action", "")
                    if "rsi14" in rec:
                        row["rsi14"] = rec["rsi14"]
                    if "volume_ratio" in rec:
                        row["volume_ratio"] = rec["volume_ratio"]
        except Exception as e:
            _log(f"judgement_log 解析失败: {e}")

    # pipeline_report 包含最完整的排序/数据源特征，即使没有进入 Brain 也要进真值样本。
    for key, row in pipeline_index.items():
        out.setdefault(key, {"ts_code": row.get("ts_code"), "source": row.get("source", "pipeline")})
        _merge_row(out[key], row)

    for key, row in list(out.items()):
        _merge_row(row, pipeline_index.get(key, {}))
        row["ts_code"] = _normalize_ts_code(row.get("ts_code") or key)
        row["code"] = _normalize_code(row["ts_code"])
        basic = _basic_lookup().get(row["code"], {})
        if not row.get("name") and basic.get("name"):
            row["name"] = basic["name"]
        if not row.get("industry") and basic.get("industry"):
            row["industry"] = basic["industry"]
        row["entry_price"] = _entry_price_from(row)
        _fill_truth_from_daily_cache(date_str, row)

    return list(out.values())


def _compute_labels(pick_truth: Dict[str, Any], entry_price: float) -> Dict[str, Any]:
    """从 pick truth 字段算出 hit_target/hit_stop/positive_label。"""
    t1_high = _safe_float(pick_truth.get("t1_high"), 0.0)
    t1_low = _safe_float(pick_truth.get("t1_low"), 0.0)
    t2_high = _safe_float(pick_truth.get("t2_high"), 0.0)
    t2_low = _safe_float(pick_truth.get("t2_low"), 0.0)
    t1_pct = _safe_float(pick_truth.get("t1_pct"), 0.0)
    t2_pct = _safe_float(pick_truth.get("t2_pct"), 0.0)
    actual_pct = _safe_float(pick_truth.get("actual_pct"), max(t1_pct, t2_pct))

    if entry_price <= 0:
        return {
            "t1_pct": t1_pct,
            "t2_pct": t2_pct,
            "actual_pct": actual_pct,
            "hit_target_3pct": None,
            "hit_target_5pct": None,
            "hit_stop_2pct": None,
            "positive_label": None,
            "label_reason": "entry_price 缺失",
        }

    target_3 = entry_price * 1.03
    target_5 = entry_price * 1.05
    stop_2 = entry_price * 0.98

    highs = [h for h in (t1_high, t2_high) if h > 0]
    lows = [l for l in (t1_low, t2_low) if l > 0]

    hit_3 = 1.0 if highs and max(highs) >= target_3 else 0.0
    hit_5 = 1.0 if highs and max(highs) >= target_5 else 0.0
    hit_stop = 1.0 if lows and min(lows) <= stop_2 else 0.0

    positive = 1.0 if hit_3 or max(t1_pct, t2_pct, actual_pct) >= 3.0 else 0.0
    if not highs and not lows:
        positive = None

    return {
        "t1_pct": round(t1_pct, 3),
        "t2_pct": round(t2_pct, 3),
        "actual_pct": round(actual_pct, 3),
        "hit_target_3pct": hit_3,
        "hit_target_5pct": hit_5,
        "hit_stop_2pct": hit_stop,
        "positive_label": positive,
        "label_reason": "ok" if highs or lows else "无 t1/t2 行情",
    }


def record(date_str: str, force: bool = False) -> Dict[str, Any]:
    """
    回填指定交易日的 ML 样本到 training_data/ml_samples/{date}.jsonl
    """
    os.makedirs(ML_DIR, exist_ok=True)
    out_path = os.path.join(ML_DIR, f"{date_str}.jsonl")

    if os.path.exists(out_path) and not force:
        existing_lines = sum(1 for _ in open(out_path, "r", encoding="utf-8"))
        if existing_lines > 0:
            _log(f"已存在 {date_str} ({existing_lines} 条) → 跳过 (force=False)")
            return {"date": date_str, "skipped": True, "rows": existing_lines}

    candidates = _enumerate_candidates(date_str)
    if not candidates:
        _log(f"无候选股: {date_str}")
        return {"date": date_str, "skipped": False, "rows": 0, "reason": "no_candidates"}

    from yoga_features import build_features, feature_vector, FEATURE_NAMES

    rows = []
    full_truth_count = 0
    partial_count = 0

    for c in candidates:
        truth = c.pop("_pick_truth", {}) or {}
        entry_price = _safe_float(c.get("entry_price"), 0.0)
        labels = _compute_labels(truth, entry_price)
        score_detail = c.get("score_detail") or {}
        if not isinstance(score_detail, dict):
            score_detail = {}
        ai_text = c.get("ai_verdict") or c.get("brain_action") or c.get("action")
        confidence = _safe_float(c.get("confidence"), 0.0)

        candidate_features = {
            "ts_code": c.get("ts_code"),
            "code": c.get("code"),
            "name": c.get("name"),
            "source": c.get("source"),
            "industry": c.get("industry"),
            "sector": c.get("sector"),
            "trade_style": c.get("trade_style"),
            "inst_score": c.get("inst_score"),
            "factor_score": c.get("factor_score"),
            "kpl_score": c.get("kpl_score"),
            "lupm_score": c.get("lupm_score"),
            "lupm_overnight": c.get("lupm_overnight"),
            "lupm_data_quality": c.get("lupm_data_quality"),
            "concept_bonus": c.get("concept_bonus"),
            "narrative_bonus": c.get("narrative_bonus"),
            "prefilter_score": c.get("prefilter_score"),
            "prefilter_status": c.get("prefilter_status"),
            "pct_chg": c.get("pct_chg") or truth.get("t0_pct"),
            "auction_amount_wan": c.get("auction_amount_wan"),
            "auction_turnover": c.get("auction_turnover"),
            "is_prev_zt": c.get("is_prev_zt"),
            "turnover_rate": c.get("turnover_rate"),
            "volume_ratio": c.get("volume_ratio"),
            "recall_path_count": c.get("recall_path_count"),
            "chip_signal": c.get("chip_signal"),
            "consensus_bonus": c.get("consensus_bonus"),
            "forecast_signal": c.get("forecast_signal"),
            "fund_signal": c.get("fund_signal"),
            "hs300_signal": c.get("hs300_signal"),
            "dividend_signal": c.get("dividend_signal"),
            "broker_bonus": c.get("broker_bonus"),
            "narrative_layer": c.get("narrative_layer"),
            "inst_flags": c.get("inst_flags"),
            "score_detail": score_detail,
        }

        feats = build_features({
            "ts_code": c.get("ts_code"),
            "name": c.get("name"),
            "rsi14": c.get("rsi14"),
            "volume_ratio": c.get("volume_ratio"),
            "consecutive_limits": c.get("consecutive_limits"),
            "market_temperature": c.get("env_score") or c.get("regime_score"),
            "seal_probability": (
                _safe_float(c.get("lupm_score"), 0.0) / 100.0
                if _safe_float(c.get("lupm_data_quality"), 0.0) >= 0.5 else 0.0
            ),
            "dragon_tiger_seat_score": _safe_float(score_detail.get("dragon_tiger"), 0.0) / 100.0,
            "narrative_layer": c.get("narrative_layer"),
            "ai_bullish": confidence / 10.0 if confidence > 0 else None,
            "ai_verdict": ai_text,
        })

        row = {
            "date": date_str,
            "ts_code": c.get("ts_code"),
            "name": c.get("name", ""),
            "source": c.get("source", ""),
            "action": c.get("action") or c.get("brain_action", ""),
            "ai_verdict": c.get("ai_verdict", ""),
            "alert_type": c.get("alert_type", ""),
            "math_veto": bool(c.get("math_veto", False)),
            "opus_review": c.get("opus_review", ""),
            "entry_price": entry_price,
            "features": feats,
            "candidate_features": candidate_features,
            "feature_vector": [feats[k] for k in FEATURE_NAMES],
            "labels": labels,
            "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        rows.append(row)

        if labels["positive_label"] is not None:
            full_truth_count += 1
        elif labels["t1_pct"] != 0 or labels["t2_pct"] != 0:
            partial_count += 1

    tmp_path = f"{out_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp_path, out_path)

    _log(
        f"✅ {date_str}: 写入 {len(rows)} 条 → 真值 {full_truth_count} / 部分 {partial_count} / 缺 {len(rows)-full_truth_count-partial_count}"
    )

    _refresh_summary()

    return {
        "date": date_str,
        "skipped": False,
        "rows": len(rows),
        "full_truth": full_truth_count,
        "partial": partial_count,
    }


def _refresh_summary() -> None:
    files = sorted(glob.glob(os.path.join(ML_DIR, "*.jsonl")))
    total = 0
    full_truth = 0
    by_date: Dict[str, int] = {}
    pos = 0
    neg = 0
    for f in files:
        d = os.path.basename(f).replace(".jsonl", "")
        n = 0
        for line in open(f, "r", encoding="utf-8"):
            try:
                row = json.loads(line)
            except Exception:
                continue
            n += 1
            total += 1
            lbl = row.get("labels", {}).get("positive_label")
            if lbl is not None:
                full_truth += 1
                if lbl >= 1.0:
                    pos += 1
                else:
                    neg += 1
        by_date[d] = n

    summary = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_samples": total,
        "full_truth": full_truth,
        "positive": pos,
        "negative": neg,
        "positive_rate": round(pos / max(full_truth, 1), 4),
        "by_date": by_date,
        "days": len(files),
    }
    summary_path = os.path.join(ML_DIR, "_summary.json")
    tmp_path = f"{summary_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, summary_path)


def backfill(n_days: int = 7) -> List[Dict[str, Any]]:
    """回填最近 N 天的 ML 样本（自动跳过周末，但因为没数据自然 skip）。"""
    today = datetime.now()
    out = []
    for i in range(n_days, 0, -1):
        d = (today - timedelta(days=i)).strftime("%Y%m%d")
        out.append(record(d, force=False))
    return out


def status() -> Dict[str, Any]:
    s_path = os.path.join(ML_DIR, "_summary.json")
    s = _load_json(s_path) or {}
    print(json.dumps(s, ensure_ascii=False, indent=2))
    return s


def _result_status(result: Dict[str, Any]) -> str:
    if result.get("error"):
        return "failed"
    if result.get("skipped"):
        return "skipped"
    if result.get("reason") == "no_candidates":
        return "skipped"
    rows = int(result.get("rows", 0) or 0)
    full_truth = int(result.get("full_truth", 0) or 0)
    if rows > 0 and full_truth < rows:
        return "partial_success"
    return "success"


def _aggregate_results(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts: Dict[str, int] = {
        "success": 0,
        "partial_success": 0,
        "skipped": 0,
        "failed": 0,
    }
    for result in results:
        counts[_result_status(result)] += 1

    if counts["failed"] > 0:
        status = "failed"
    elif counts["partial_success"] > 0:
        status = "partial_success"
    elif counts["success"] > 0:
        status = "success"
    else:
        status = "skipped"

    message = (
        f"record summary: success={counts['success']} "
        f"partial={counts['partial_success']} skipped={counts['skipped']} failed={counts['failed']}"
    )
    return {"status": status, "message": message, "counts": counts}


def _safe_record(date_str: str, force: bool) -> Dict[str, Any]:
    try:
        return record(date_str, force=force)
    except Exception as exc:
        _log(f"❌ {date_str}: 回填异常 {exc}")
        return {"date": date_str, "rows": 0, "error": str(exc)}


def rolling_backfill_today() -> List[Dict[str, Any]]:
    """
    被调度器 17:25 调用：
      - 今天: force 写入 (含 T+0 真值)
      - T-2, T-3, T-5: force 重写以补全 T+1/T+2/T+3 真值
      避免 "skipped" 让旧样本永远停在 NULL 标签。
    """
    today = datetime.now()
    targets = [0, 2, 3, 5]
    out = []
    for k in targets:
        d = (today - timedelta(days=k)).strftime("%Y%m%d")
        out.append(_safe_record(d, force=True))
    return out


def main(argv: List[str]) -> int:
    try:
        if len(argv) < 2:
            print(__doc__)
            write_task_status("failed", "missing command")
            return 1
        cmd = argv[1]
        if cmd == "record":
            if len(argv) > 2 and not argv[2].startswith("--"):
                result = _safe_record(argv[2], force="--force" in argv)
                aggregate = _aggregate_results([result])
                write_task_status(aggregate["status"], aggregate["message"], result=result)
                print(json.dumps(result, ensure_ascii=False))
                return 0 if aggregate["status"] != "failed" else 1
            results = rolling_backfill_today()
            aggregate = _aggregate_results(results)
            write_task_status(aggregate["status"], aggregate["message"], results=results)
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0 if aggregate["status"] != "failed" else 1
        if cmd == "backfill":
            n = int(argv[2]) if len(argv) > 2 else 14
            results = []
            for item in backfill(n):
                results.append(item)
            aggregate = _aggregate_results(results)
            write_task_status(aggregate["status"], aggregate["message"], results=results)
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0 if aggregate["status"] != "failed" else 1
        if cmd == "status":
            result = status()
            write_task_status("success", "status generated", summary=result)
            return 0
        print(__doc__)
        write_task_status("failed", f"unknown command: {cmd}")
        return 1
    except Exception as exc:
        _log(f"❌ truth_recorder main 异常: {exc}")
        write_task_status("failed", f"truth_recorder exception: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
