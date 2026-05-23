#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Isolated catalyst_hunter shadow layer.

This script writes observation-only artifacts. It does not feed stock_pipeline,
Confluence, Brain, AI Gate, Confirm, alerts, or positions.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Sequence

import pandas as pd

from yoga_catalyst_hunter_deep_dive import (
    build_feature_frame,
    finite_float,
    load_basic_history,
    load_daily_history,
    normalize_code,
)


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
SCHEMA_VERSION = "catalyst_hunter_shadow_v1"
SHADOW_MODE = "shadow_only"
AI_CONFIRM_ROUTING = "disabled"
RULE_SEARCH_PATH = os.path.join(TRACK_PATH, "catalyst_rule_search_latest.json")
PUSH_STATE_PATH = os.path.join(TRACK_PATH, "catalyst_hunter_shadow_push_state.json")


def default_shadow_rule() -> Dict[str, float]:
    return {
        "pct_min": -6.0,
        "pct_max": 1.0,
        "turnover_min": 3.0,
        "turnover_max": 100.0,
        "amplitude_min": 4.0,
        "amplitude_max": 100.0,
        "mv_min": 100.0,
        "mv_max": 500.0,
        "sector_chg_min": 1.5,
        "sector_chg_max": 3.0,
    }


def load_selected_rule() -> Dict[str, Any]:
    if not os.path.exists(RULE_SEARCH_PATH):
        return {"source": "default_activity_pullback_proxy", "rule": default_shadow_rule(), "evidence": {}}
    data = load_json(RULE_SEARCH_PATH)
    selected = data.get("selected_rule", {})
    if not isinstance(selected, dict):
        return {"source": "default_activity_pullback_proxy", "rule": default_shadow_rule(), "evidence": {}}
    rule = selected.get("rule", {})
    if not isinstance(rule, dict):
        return {"source": "default_activity_pullback_proxy", "rule": default_shadow_rule(), "evidence": {}}
    return {
        "source": "track/catalyst_rule_search_latest.json",
        "rule": {**default_shadow_rule(), **rule},
        "evidence": selected.get("summary", {}),
        "split_evidence": selected.get("split_summary", {}),
        "sector_guard": selected.get("sector_guard", {}),
    }


def load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def write_json_atomic(path: str, payload: Dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def read_push_state() -> Dict[str, Any]:
    if not os.path.exists(PUSH_STATE_PATH):
        return {"pushed_keys": []}
    return load_json(PUSH_STATE_PATH)


def write_push_state(payload: Dict[str, Any]) -> None:
    write_json_atomic(PUSH_STATE_PATH, payload)


def available_daily_dates() -> List[str]:
    dates: List[str] = []
    for path in glob.glob(os.path.join(TRACK_PATH, "daily_cache", "daily_*.pkl")):
        date_str = os.path.basename(path).replace("daily_", "").replace(".pkl", "")
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return sorted(set(dates))


def available_catalyst_dates() -> List[str]:
    dates: List[str] = []
    for path in glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_*.json")):
        date_str = os.path.basename(path).replace("catalyst_hunter_", "").replace(".json", "")
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return sorted(set(dates))


def resolve_target_date(requested_date: str) -> str:
    if requested_date:
        return requested_date
    catalyst_dates = available_catalyst_dates()
    if catalyst_dates:
        return catalyst_dates[-1]
    dates = available_daily_dates()
    if not dates:
        raise FileNotFoundError("no catalyst_hunter or daily cache dates available")
    return dates[-1]


def latest_catalyst_path(target_date: str) -> str:
    exact = os.path.join(TRACK_PATH, f"catalyst_hunter_{target_date}.json")
    if os.path.exists(exact):
        return exact
    paths = sorted(glob.glob(os.path.join(TRACK_PATH, "catalyst_hunter_*.json")))
    dated_paths = []
    for path in paths:
        date_str = os.path.basename(path).replace("catalyst_hunter_", "").replace(".json", "")
        if len(date_str) == 8 and date_str.isdigit() and date_str <= target_date:
            dated_paths.append(path)
    return dated_paths[-1] if dated_paths else ""


def load_sector_filter() -> Dict[str, Any]:
    path = os.path.join(TRACK_PATH, "sector_filter.json")
    if not os.path.exists(path):
        return {}
    return load_json(path)


def sector_blocked(sector: str, industry: str, sector_filter: Dict[str, Any]) -> bool:
    avoid = sector_filter.get("avoid_sectors", [])
    if not isinstance(avoid, list):
        return False
    sector_text = str(sector)
    industry_text = str(industry)
    for item in avoid:
        avoid_text = str(item)
        if not avoid_text:
            continue
        if avoid_text in sector_text or sector_text in avoid_text:
            return True
        if avoid_text in industry_text or industry_text in avoid_text:
            return True
    return False


def feature_for_code(features: pd.DataFrame, code: str, signal_date: str) -> Dict[str, Any]:
    rows = features[(features["ts_code"] == code) & (features["trade_date"] <= signal_date)]
    if rows.empty:
        return {}
    return rows.sort_values("trade_date").iloc[-1].to_dict()


def score_actual_candidate(
    item: Dict[str, Any],
    feature: Dict[str, Any],
    sector_filter: Dict[str, Any],
    selected_rule: Dict[str, Any],
) -> Dict[str, Any]:
    code = normalize_code(item.get("ts_code") or item.get("code"))
    sector = str(item.get("sector", ""))
    industry = str(item.get("industry", ""))
    pct_chg = finite_float(item.get("pct_chg"), finite_float(feature.get("pct_chg"), 0.0))
    turnover_rate = finite_float(item.get("turnover_rate"), finite_float(feature.get("turnover_rate"), 0.0))
    avg_amplitude = finite_float(item.get("avg_amplitude"), finite_float(feature.get("avg_amplitude_5"), 0.0))
    volume_ratio = finite_float(item.get("volume_ratio"), finite_float(feature.get("volume_ratio"), 0.0))
    total_mv = finite_float(item.get("total_mv"), finite_float(feature.get("circ_mv_yi"), 0.0))
    sector_chg = finite_float(item.get("sector_chg"), 0.0)
    feature_date = str(item.get("feature_date") or feature.get("trade_date", ""))
    rule = selected_rule.get("rule", default_shadow_rule())

    reasons: List[str] = []
    blocks: List[str] = []
    if pct_chg < float(rule["pct_min"]) or pct_chg > float(rule["pct_max"]):
        blocks.append("reject_pct_chg_outside_rule")
    if turnover_rate < float(rule["turnover_min"]) or turnover_rate > float(rule["turnover_max"]):
        blocks.append("reject_turnover_outside_rule")
    if avg_amplitude < float(rule["amplitude_min"]) or avg_amplitude > float(rule["amplitude_max"]):
        blocks.append("reject_amplitude_outside_rule")
    if "volume_ratio_min" in rule and volume_ratio < float(rule["volume_ratio_min"]):
        blocks.append("reject_volume_ratio_lt_rule")
    if total_mv < float(rule["mv_min"]) or total_mv > float(rule["mv_max"]):
        blocks.append("reject_total_mv_outside_rule")
    if sector_chg < float(rule["sector_chg_min"]) or sector_chg > float(rule["sector_chg_max"]):
        blocks.append("reject_sector_chg_outside_rule")
    if sector_blocked(sector, industry, sector_filter):
        blocks.append("reject_sector_filter_avoid")

    if not blocks:
        reasons.append("matches_selected_catalyst_rule_candidate")
    else:
        reasons.append("kept_for_observation_but_not_shadow_ready")

    return {
        "ts_code": code,
        "name": str(item.get("name", "")),
        "sector": sector,
        "industry": industry,
        "shadow_status": "shadow_ready" if not blocks else "filtered",
        "blocks": blocks,
        "reasons": reasons,
        "metrics": {
            "pct_chg": round(pct_chg, 4),
            "turnover_rate": round(turnover_rate, 4),
            "avg_amplitude": round(avg_amplitude, 4),
            "volume_ratio": round(volume_ratio, 4),
            "total_mv_yi": round(total_mv, 4),
            "sector_chg": round(sector_chg, 4),
            "feature_date": feature_date,
        },
        "rule_source": str(selected_rule.get("source", "")),
        "source_payload": item,
    }


def market_proxy_candidates(features: pd.DataFrame, target_date: str, limit: int) -> List[Dict[str, Any]]:
    rows = features[features["trade_date"] == target_date].copy()
    if rows.empty:
        return []
    mask = (
        rows["avg_amplitude_5"].ge(4.0)
        & rows["turnover_rate"].ge(3.0)
        & rows["volume_ratio"].ge(1.0)
        & rows["circ_mv_yi"].ge(100.0)
        & rows["circ_mv_yi"].le(500.0)
        & rows["pct_chg"].le(1.0)
        & rows["pct_chg"].le(9.5)
        & ~rows["is_double_limit_up"]
    )
    selected = rows[mask].copy()
    if selected.empty:
        return []
    selected["activity_score"] = (
        selected["turnover_rate_pctile"].fillna(0.0)
        + selected["volume_ratio_pctile"].fillna(0.0)
        + selected["avg_amplitude_5_pctile"].fillna(0.0)
        - selected["pct_chg"].clip(lower=0.0).fillna(0.0) / 20.0
    )
    ranked = selected.sort_values("activity_score", ascending=False).head(limit)
    output: List[Dict[str, Any]] = []
    for item in ranked.to_dict("records"):
        output.append(
            {
                "ts_code": str(item.get("ts_code", "")),
                "shadow_status": "proxy_observe_only",
                "reason": "market_wide_activity_pullback_proxy_without_catalyst_source",
                "activity_score": round(finite_float(item.get("activity_score"), 0.0), 4),
                "metrics": {
                    "pct_chg": round(finite_float(item.get("pct_chg"), 0.0), 4),
                    "turnover_rate": round(finite_float(item.get("turnover_rate"), 0.0), 4),
                    "avg_amplitude_5": round(finite_float(item.get("avg_amplitude_5"), 0.0), 4),
                    "volume_ratio": round(finite_float(item.get("volume_ratio"), 0.0), 4),
                    "circ_mv_yi": round(finite_float(item.get("circ_mv_yi"), 0.0), 4),
                },
            }
        )
    return output


def ready_push_key(payload: Dict[str, Any]) -> str:
    source_contract = payload.get("source_contract", {})
    if not isinstance(source_contract, dict):
        source_contract = {}
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        candidates = []
    codes = sorted(str(row.get("ts_code") or "") for row in candidates if isinstance(row, dict))
    source_name = os.path.basename(str(source_contract.get("source_file") or ""))
    return "|".join([str(payload.get("date") or ""), source_name, ",".join(codes)])


def observation_push_key(payload: Dict[str, Any]) -> str:
    source_contract = payload.get("source_contract", {})
    if not isinstance(source_contract, dict):
        source_contract = {}
    source_name = os.path.basename(str(source_contract.get("source_file") or ""))
    return "|".join(["observation", str(payload.get("date") or ""), source_name])


def ready_push_line(rank: int, row: Dict[str, Any]) -> str:
    metrics = row.get("metrics", {})
    if not isinstance(metrics, dict):
        metrics = {}
    source_payload = row.get("source_payload", {})
    if not isinstance(source_payload, dict):
        source_payload = {}
    entry_zone = source_payload.get("entry_zone", [])
    if isinstance(entry_zone, list) and len(entry_zone) >= 2:
        entry_text = f"{entry_zone[0]}-{entry_zone[1]}"
    else:
        entry_text = "unknown"
    return (
        f"{rank}. {row.get('name')} {row.get('ts_code')} | {row.get('sector')} | "
        f"涨幅{finite_float(metrics.get('pct_chg'), 0.0):+.2f}% | "
        f"换手{finite_float(metrics.get('turnover_rate'), 0.0):.2f}% | "
        f"振幅{finite_float(metrics.get('avg_amplitude'), 0.0):.1f}% | "
        f"市值{finite_float(metrics.get('total_mv_yi'), 0.0):.1f}亿 | "
        f"入场{entry_text} | 止损{source_payload.get('stop_loss')} | 目标{source_payload.get('target')}"
    )


def format_ready_push_payload(payload: Dict[str, Any]) -> tuple[str, str, str]:
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    source_contract = payload.get("source_contract", {})
    if not isinstance(source_contract, dict):
        source_contract = {}
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        candidates = []
    date_key = str(payload.get("date") or "")
    ready_count = len(candidates)
    filtered_count = int(summary.get("filtered_count", 0) or 0)
    title = f"S7 shadow_ready | {date_key} | {ready_count}只"
    short = f"S7 shadow_ready {ready_count}只，filtered {filtered_count}，观察不交易"
    lines = [
        f"## S7 catalyst_hunter shadow_ready {date_key}",
        "",
        f"- shadow_ready: {ready_count}",
        f"- filtered: {filtered_count}",
        f"- 来源: {source_contract.get('source_file', '')}",
        "- 边界: 观察数据，不触发 BUY / AUTO_PASS / 告警 / 交易动作",
        "",
        "### Ready 明细",
    ]
    for rank, row in enumerate(candidates, start=1):
        if isinstance(row, dict):
            lines.append(ready_push_line(rank, row))
            reasons = row.get("reasons", [])
            if isinstance(reasons, list) and reasons:
                lines.append(f"   reason: {', '.join(str(item) for item in reasons)}")
    return title, "\n".join(lines), short


def format_observation_push_payload(payload: Dict[str, Any]) -> tuple[str, str, str]:
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    source_contract = payload.get("source_contract", {})
    if not isinstance(source_contract, dict):
        source_contract = {}
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        candidates = []
    filtered = payload.get("filtered_candidates", [])
    if not isinstance(filtered, list):
        filtered = []
    date_key = str(payload.get("date") or "")
    ready_count = int(summary.get("shadow_ready_count", 0) or 0)
    filtered_count = int(summary.get("filtered_count", 0) or 0)
    proxy_count = int(summary.get("proxy_observe_count", 0) or 0)
    actual_count = int(source_contract.get("actual_candidate_count", 0) or 0)
    title = f"S7 shadow观察 | {date_key} | ready={ready_count}"
    short = f"S7 shadow观察 ready={ready_count} filtered={filtered_count} actual={actual_count}"
    lines = [
        f"## S7 catalyst_hunter shadow 观察 {date_key}",
        "",
        f"- shadow_ready: {ready_count}",
        f"- filtered: {filtered_count}",
        f"- actual_candidate_count: {actual_count}",
        f"- proxy_observe: {proxy_count}",
        f"- 来源: {source_contract.get('source_file', '')}",
        "- 边界: 观察数据，不触发 BUY / AUTO_PASS / 告警 / 交易动作",
    ]
    if candidates:
        lines.extend(["", "### Ready 明细"])
        for rank, row in enumerate(candidates[:10], start=1):
            if isinstance(row, dict):
                lines.append(ready_push_line(rank, row))
    elif filtered:
        lines.extend(["", "### Filtered 样例"])
        for rank, row in enumerate(filtered[:5], start=1):
            if not isinstance(row, dict):
                continue
            blocks = row.get("blocks", [])
            block_text = ", ".join(str(item) for item in blocks) if isinstance(blocks, list) else str(blocks)
            lines.append(f"{rank}. {row.get('name')} {row.get('ts_code')} | {row.get('sector')} | {block_text}")
    else:
        lines.extend(["", "本次没有可评估的 catalyst_hunter 源候选。"])
    return title, "\n".join(lines), short


def push_shadow_observation(payload: Dict[str, Any]) -> bool:
    key = observation_push_key(payload)
    state = read_push_state()
    pushed_keys = state.get("observation_pushed_keys", [])
    if not isinstance(pushed_keys, list):
        raise TypeError(f"observation_pushed_keys must be list: {PUSH_STATE_PATH}")
    if key in pushed_keys:
        print("[catalyst-shadow] 方糖推送跳过: duplicate observation")
        return True

    from jaeger_core import push_wechat

    title, body, short = format_observation_push_payload(payload)
    ok = push_wechat(title, body, module="S7CatalystShadow", short=short)
    if ok:
        pushed_keys.append(key)
        state["observation_pushed_keys"] = pushed_keys[-200:]
        state["last_pushed_at"] = datetime.now().isoformat(timespec="seconds")
        state["last_observation_pushed_at"] = state["last_pushed_at"]
        state["last_observation_key"] = key
        write_push_state(state)
    print(f"[catalyst-shadow] 观察方糖推送: {'ok' if ok else 'failed'}")
    return bool(ok)


def push_shadow_ready(payload: Dict[str, Any]) -> bool:
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list) or not candidates:
        print("[catalyst-shadow] 方糖推送跳过: no shadow_ready")
        return False

    key = ready_push_key(payload)
    state = read_push_state()
    pushed_keys = state.get("pushed_keys", [])
    if not isinstance(pushed_keys, list):
        raise TypeError(f"pushed_keys must be list: {PUSH_STATE_PATH}")
    if key in pushed_keys:
        print("[catalyst-shadow] 方糖推送跳过: duplicate shadow_ready")
        return False

    from jaeger_core import push_wechat

    title, body, short = format_ready_push_payload(payload)
    ok = push_wechat(title, body, module="S7CatalystShadow", short=short)
    if ok:
        pushed_keys.append(key)
        state["pushed_keys"] = pushed_keys[-200:]
        state["last_pushed_at"] = datetime.now().isoformat(timespec="seconds")
        state["last_key"] = key
        write_push_state(state)
    print(f"[catalyst-shadow] 方糖推送: {'ok' if ok else 'failed'}")
    return bool(ok)


def run_shadow(target_date: str, write_output: bool, proxy_limit: int) -> Dict[str, Any]:
    resolved_date = resolve_target_date(target_date)
    daily = load_daily_history()
    basic = load_basic_history()
    features = build_feature_frame(daily, basic)
    sector_filter = load_sector_filter()
    selected_rule = load_selected_rule()
    catalyst_path = latest_catalyst_path(resolved_date)
    catalyst_data = load_json(catalyst_path) if catalyst_path else {}
    candidates = catalyst_data.get("candidates", []) if isinstance(catalyst_data, dict) else []
    if not isinstance(candidates, list):
        candidates = []

    actual_rows: List[Dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        code = normalize_code(item.get("ts_code") or item.get("code"))
        feature = feature_for_code(features, code, resolved_date)
        actual_rows.append(score_actual_candidate(item, feature, sector_filter, selected_rule))

    proxy_rows = market_proxy_candidates(features, resolved_date, proxy_limit) if not actual_rows else []
    ready_rows = [row for row in actual_rows if row.get("shadow_status") == "shadow_ready"]
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "date": resolved_date,
        "trade_date": resolved_date,
        "mode": SHADOW_MODE,
        "ai_confirm_routing": AI_CONFIRM_ROUTING,
        "operation_status": "not_operation_ready",
        "operation_decision": "shadow_only_observe",
        "source_contract": {
            "source_file": catalyst_path,
            "actual_candidate_count": len(actual_rows),
            "proxy_candidate_count": len(proxy_rows),
            "proxy_used": bool(proxy_rows),
            "proxy_note": "proxy rows are not catalyst_hunter picks and must stay observation-only",
        },
        "rule_profile": {
            "name": "selected_catalyst_rule_candidate",
            "source": selected_rule.get("source", ""),
            "gates": selected_rule.get("rule", {}),
            "audit_evidence": selected_rule.get("evidence", {}),
            "split_evidence": selected_rule.get("split_evidence", {}),
            "sector_guard": selected_rule.get("sector_guard", {}),
        },
        "candidates": ready_rows,
        "filtered_candidates": [row for row in actual_rows if row.get("shadow_status") == "filtered"],
        "market_proxy_observations": proxy_rows,
        "summary": {
            "shadow_ready_count": len(ready_rows),
            "filtered_count": len(actual_rows) - len(ready_rows),
            "proxy_observe_count": len(proxy_rows),
            "must_not_route_to_pipeline": True,
            "must_not_alert": True,
            "must_not_trade": True,
        },
        "next_action": "observe only; replay T+1/T+2/T+5 before any promotion decision",
    }
    if write_output:
        dated_path = os.path.join(TRACK_PATH, f"catalyst_hunter_shadow_{resolved_date}.json")
        latest_path = os.path.join(TRACK_PATH, "catalyst_hunter_shadow_latest.json")
        write_json_atomic(dated_path, payload)
        write_json_atomic(latest_path, payload)
        payload["output_path"] = latest_path
    return payload


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Run isolated catalyst_hunter shadow observation.")
    parser.add_argument("--date", type=str, required=False)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--proxy-limit", type=int, required=False)
    parser.add_argument("--push", action="store_true")
    args = parser.parse_args(list(argv))
    target_date = str(args.date or "")
    proxy_limit = int(args.proxy_limit or 15)
    payload = run_shadow(target_date, not bool(args.dry_run), proxy_limit)
    if bool(args.push) and not bool(args.dry_run):
        push_shadow_observation(payload)
    print(
        json.dumps(
            {
                "date": payload["date"],
                "source_contract": payload["source_contract"],
                "summary": payload["summary"],
                "candidates": payload["candidates"][:5],
                "market_proxy_observations": payload["market_proxy_observations"][:5],
                "output_path": payload.get("output_path", ""),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
