#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Track schema guard: validate critical JSON contracts.
"""

from __future__ import annotations

import datetime
import glob
import json
import os
from typing import Any, Dict, List

BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, "track")


def _load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _has_keys(obj: Dict[str, Any], keys: List[str]) -> List[str]:
    return [k for k in keys if k not in obj]


def _today() -> str:
    return datetime.datetime.now().strftime("%Y%m%d")


def _count_path(obj: Any, path: List[str]) -> int:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return 0
        cur = cur.get(key)
    if isinstance(cur, list):
        return len(cur)
    return 0


def _validate_sbvb_moneyflow(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    paths = sorted(glob.glob(os.path.join(TRACK_PATH, "sbvb_log_*.json")))
    if not paths:
        checks.append({"file": "sbvb_log_*.json", "ok": True, "missing_keys": [], "warn_only": True})
        return
    latest_path = paths[-1]
    latest_file = os.path.basename(latest_path)
    try:
        obj = _load(latest_path)
    except Exception as e:
        warns.append(f"{latest_file} unreadable: {e}")
        checks.append({"file": latest_file, "ok": True, "missing_keys": [], "warn_only": True})
        return
    candidates = obj.get("candidates", []) if isinstance(obj, dict) else []
    suspicious = []
    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        metrics = item.get("metrics", {})
        if isinstance(metrics, dict) and metrics.get("moneyflow_suspicious"):
            suspicious.append(str(item.get("code", "")))
    if suspicious:
        warns.append(f"{latest_file} SBVB moneyflow suspicious: {','.join(suspicious[:10])}")
    checks.append(
        {
            "file": latest_file,
            "ok": True,
            "missing_keys": [],
            "warn_only": True,
            "sbvb_moneyflow_suspicious_count": len(suspicious),
        }
    )


def _validate_strategy_audit_inventory(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "strategy_audit_inventory_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; strategy promotion posture unknown")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    posture = str(obj.get("system_operating_posture", ""))
    risk = obj.get("risk_summary", {})
    p0_count = risk.get("p0_block_count") if isinstance(risk, dict) else None
    if posture != "research_mode_until_strategy_audits_pass" or p0_count:
        warns.append(f"{fname} posture={posture} p0_block_count={p0_count}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["system_operating_posture", "risk_summary"]),
            "warn_only": True,
            "posture": posture,
            "p0_block_count": p0_count,
        }
    )


def _validate_operating_posture(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "yoga_operating_posture.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; old YOGA chain may not be explicitly frozen")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    posture = str(obj.get("system_operating_posture", ""))
    must_not_operate = bool(obj.get("must_not_operate_from_yoga_outputs", False))
    active = obj.get("active_rebuild_track", {}) if isinstance(obj, dict) else {}
    may_trade = bool(active.get("may_trade", True)) if isinstance(active, dict) else True
    if posture != "research_mode_until_strategy_audits_pass" or not must_not_operate or may_trade:
        warns.append(f"{fname} unsafe posture={posture} must_not_operate={must_not_operate} may_trade={may_trade}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["system_operating_posture", "must_not_operate_from_yoga_outputs", "active_rebuild_track"]),
            "warn_only": True,
            "posture": posture,
            "must_not_operate_from_yoga_outputs": must_not_operate,
            "active_rebuild_may_trade": may_trade,
        }
    )


def _validate_brain_decision_audit(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "brain_decision_audit_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; Brain action replay audit not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("promotion_decision", ""))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    by_action = summary.get("by_action", {}) if isinstance(summary, dict) else {}
    buy = by_action.get("BUY", {}) if isinstance(by_action, dict) else {}
    buy_ready = buy.get("ready_count") if isinstance(buy, dict) else None
    if decision != "pass_promotion":
        warns.append(f"{fname} promotion_decision={decision} buy_ready_count={buy_ready}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["promotion_decision", "summary"]),
            "warn_only": True,
            "promotion_decision": decision,
            "buy_ready_count": buy_ready,
        }
    )


def _validate_pipeline_top_picks_audit(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "pipeline_top_picks_audit_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; Pipeline top-pick replay audit not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("promotion_decision", ""))
    has_lift = bool(obj.get("has_candidate_pool_lift", False))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    top_vs_non_top = summary.get("top_vs_non_top", {}) if isinstance(summary, dict) else {}
    if decision != "pass_promotion":
        warns.append(f"{fname} promotion_decision={decision} has_candidate_pool_lift={has_lift}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["promotion_decision", "summary"]),
            "warn_only": True,
            "promotion_decision": decision,
            "has_candidate_pool_lift": has_lift,
            "top_vs_non_top": top_vs_non_top,
        }
    )


def _validate_ai_gate_audit(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "ai_gate_audit_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; AI Gate action-path audit not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("promotion_decision", ""))
    log_summary = obj.get("log_summary", {}) if isinstance(obj, dict) else {}
    unattributed = log_summary.get("unattributed_row_count") if isinstance(log_summary, dict) else None
    if decision != "pass_promotion":
        warns.append(f"{fname} promotion_decision={decision} unattributed_row_count={unattributed}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["promotion_decision", "log_summary"]),
            "warn_only": True,
            "promotion_decision": decision,
            "unattributed_row_count": unattributed,
        }
    )


def _validate_confluence_audit(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "confluence_audit_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; confluence replay audit not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("promotion_decision", ""))
    structure = obj.get("structure_summary", {}) if isinstance(obj, dict) else {}
    multi_river = structure.get("multi_river_count") if isinstance(structure, dict) else None
    fallback = structure.get("fallback_weight_count") if isinstance(structure, dict) else None
    if decision != "pass_promotion":
        warns.append(f"{fname} promotion_decision={decision} multi_river_count={multi_river} fallback_weight_count={fallback}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["promotion_decision", "summary", "structure_summary"]),
            "warn_only": True,
            "promotion_decision": decision,
            "multi_river_count": multi_river,
            "fallback_weight_count": fallback,
        }
    )


def _validate_catalyst_hunter_audit(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "catalyst_hunter_audit_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; catalyst hunter replay audit not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("promotion_decision", ""))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    all_catalyst = summary.get("all_catalyst_hunter", {}) if isinstance(summary, dict) else {}
    pipeline_top = summary.get("pipeline_top_catalyst", {}) if isinstance(summary, dict) else {}
    top_vs_non_top = summary.get("pipeline_top_vs_non_top", {}) if isinstance(summary, dict) else {}
    ready_count = all_catalyst.get("ready_count") if isinstance(all_catalyst, dict) else None
    top_ready_count = pipeline_top.get("ready_count") if isinstance(pipeline_top, dict) else None
    p_value = top_vs_non_top.get("p_value") if isinstance(top_vs_non_top, dict) else None
    if decision != "pass_promotion":
        warns.append(
            f"{fname} promotion_decision={decision} ready_count={ready_count} "
            f"top_ready_count={top_ready_count} top_vs_non_top_p={p_value}"
        )
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["promotion_decision", "summary"]),
            "warn_only": True,
            "promotion_decision": decision,
            "ready_count": ready_count,
            "top_ready_count": top_ready_count,
            "top_vs_non_top_p": p_value,
        }
    )


def _validate_catalyst_hunter_shadow(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "catalyst_hunter_shadow_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; catalyst hunter isolated shadow not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    mode = str(obj.get("mode", ""))
    routing = str(obj.get("ai_confirm_routing", ""))
    operation_status = str(obj.get("operation_status", ""))
    operation_decision = str(obj.get("operation_decision", ""))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    must_not_route = bool(summary.get("must_not_route_to_pipeline", False)) if isinstance(summary, dict) else False
    must_not_trade = bool(summary.get("must_not_trade", False)) if isinstance(summary, dict) else False
    ready_count = summary.get("shadow_ready_count") if isinstance(summary, dict) else None
    proxy_count = summary.get("proxy_observe_count") if isinstance(summary, dict) else None
    if mode != "shadow_only" or routing != "disabled" or not must_not_route or not must_not_trade:
        warns.append(
            f"{fname} unsafe shadow contract mode={mode} routing={routing} "
            f"must_not_route={must_not_route} must_not_trade={must_not_trade}"
        )
    if operation_status != "not_operation_ready":
        warns.append(f"{fname} operation_status={operation_status}")
    if operation_decision != "shadow_only_observe":
        warns.append(f"{fname} operation_decision={operation_decision}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["trade_date", "mode", "ai_confirm_routing", "operation_status", "operation_decision", "summary"]),
            "warn_only": True,
            "mode": mode,
            "ai_confirm_routing": routing,
            "operation_status": operation_status,
            "operation_decision": operation_decision,
            "shadow_ready_count": ready_count,
            "proxy_observe_count": proxy_count,
        }
    )


def _validate_catalyst_t1t2_replay(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "catalyst_t1t2_replay_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; catalyst T+1/T+2 target replay not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("operation_decision", ""))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    all_summary = summary.get("all_catalyst_hunter", {}) if isinstance(summary, dict) else {}
    selected_summary = obj.get("selected_summary", {}) if isinstance(obj, dict) else {}
    if not isinstance(selected_summary, dict):
        selected_summary = {}
    hit_3_t2 = selected_summary.get("hit_3pct_t2_rate")
    stop_3_t2 = selected_summary.get("stop_3pct_t2_rate")
    raw_hit_3_t2 = all_summary.get("hit_3pct_t2_rate") if isinstance(all_summary, dict) else None
    raw_stop_3_t2 = all_summary.get("stop_3pct_t2_rate") if isinstance(all_summary, dict) else None
    if decision != "pass_operation":
        warns.append(
            f"{fname} operation_decision={decision} selected_hit_3pct_t2_rate={hit_3_t2} "
            f"selected_stop_3pct_t2_rate={stop_3_t2}"
        )
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["operation_decision", "selected_rule", "selected_summary", "summary", "target_return_pct", "target_window"]),
            "warn_only": True,
            "operation_decision": decision,
            "selected_hit_3pct_t2_rate": hit_3_t2,
            "selected_stop_3pct_t2_rate": stop_3_t2,
            "raw_hit_3pct_t2_rate": raw_hit_3_t2,
            "raw_stop_3pct_t2_rate": raw_stop_3_t2,
        }
    )


def _validate_catalyst_rule_search(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "catalyst_rule_search_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; catalyst rule search not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("operation_decision", ""))
    selected = obj.get("selected_rule", {}) if isinstance(obj, dict) else {}
    summary = selected.get("summary", {}) if isinstance(selected, dict) else {}
    ready_count = summary.get("ready_count") if isinstance(summary, dict) else None
    hit_3_t2 = summary.get("hit_3pct_t2_rate") if isinstance(summary, dict) else None
    stop_3_t2 = summary.get("stop_3pct_t2_rate") if isinstance(summary, dict) else None
    if decision != "research_rule_candidate_only":
        warns.append(f"{fname} operation_decision={decision}")
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["operation_decision", "selected_rule", "baseline"]),
            "warn_only": True,
            "operation_decision": decision,
            "selected_ready_count": ready_count,
            "selected_hit_3pct_t2_rate": hit_3_t2,
            "selected_stop_3pct_t2_rate": stop_3_t2,
        }
    )


def _validate_catalyst_walk_forward(warns: List[str], checks: List[Dict[str, Any]]) -> None:
    fname = "catalyst_walk_forward_latest.json"
    path = os.path.join(TRACK_PATH, fname)
    if not os.path.exists(path):
        warns.append(f"{fname} missing; catalyst walk-forward acceptance not available")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    try:
        obj = _load(path)
    except Exception as e:
        warns.append(f"{fname} unreadable: {e}")
        checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
        return
    decision = str(obj.get("operation_decision", ""))
    summary = obj.get("summary", {}) if isinstance(obj, dict) else {}
    ready_count = summary.get("ready_count") if isinstance(summary, dict) else None
    live_date_count = summary.get("live_date_count") if isinstance(summary, dict) else None
    hit_3_t2 = summary.get("hit_3pct_t2_rate") if isinstance(summary, dict) else None
    stop_3_t2 = summary.get("stop_3pct_t2_rate") if isinstance(summary, dict) else None
    if decision != "eligible_for_promotion_discussion_not_trade":
        warns.append(
            f"{fname} operation_decision={decision} ready_count={ready_count} "
            f"live_date_count={live_date_count} hit_3pct_t2_rate={hit_3_t2} stop_3pct_t2_rate={stop_3_t2}"
        )
    checks.append(
        {
            "file": fname,
            "ok": True,
            "missing_keys": _has_keys(obj, ["operation_decision", "acceptance_thresholds", "summary"]),
            "warn_only": True,
            "operation_decision": decision,
            "ready_count": ready_count,
            "live_date_count": live_date_count,
            "hit_3pct_t2_rate": hit_3_t2,
            "stop_3pct_t2_rate": stop_3_t2,
        }
    )


def validate() -> Dict[str, Any]:
    checks = []
    errors = []
    warns = []

    required_files = [
        ("yoga_state.json", ["date", "top10"]),
        ("market_regime.json", ["date"]),
        ("positions.json", ["positions", "watch_list"]),
        ("sector_filter.json", ["avoid_sectors", "watch_sectors"]),
    ]
    for fname, keys in required_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            errors.append(f"{fname} missing")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})
            continue
        try:
            obj = _load(p)
            if not isinstance(obj, dict):
                errors.append(f"{fname} not dict")
                checks.append({"file": fname, "ok": False, "missing_keys": keys})
                continue
            miss = _has_keys(obj, keys)
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing keys: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss})
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    # dated artifacts
    today = _today()
    dated_files = [
        (f"emotion_phase_{today}.json", ["emotion_phase", "stats"]),
        (f"pipeline_report_{today}.json", ["summary", "top_picks"]),
    ]
    for fname, keys in dated_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            warns.append(f"{fname} not generated yet")
            checks.append({"file": fname, "ok": True, "missing_keys": [], "warn_only": True})
            continue
        try:
            obj = _load(p)
            miss = _has_keys(obj, keys) if isinstance(obj, dict) else keys
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing keys: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss})
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    # Runtime replay contracts: catch broken cross-module handoffs, not just JSON shape.
    runtime_files = [
        (f"pick_{today}.json", ["date", "decision"], [["decision", "picks"]], "warn"),
        (f"signals_{today}.json", ["date", "signals"], [["signals"]], "warn"),
        (f"auction_judge_{today}.json", ["date", "brain_date", "results"], [["results"]], "warn"),
        (f"confluence_{today}.json", ["date", "candidates", "rivers"], [["candidates"]], "warn"),
        (f"brain_evening_{today}.json", ["date", "decision"], [["decision", "picks"]], "warn"),
    ]
    for fname, keys, non_empty_paths, severity in runtime_files:
        p = os.path.join(TRACK_PATH, fname)
        if not os.path.exists(p):
            msg = f"{fname} not generated yet"
            (errors if severity == "error" else warns).append(msg)
            checks.append({"file": fname, "ok": severity != "error", "missing_keys": keys, "warn_only": severity != "error"})
            continue
        try:
            obj = _load(p)
            if not isinstance(obj, dict):
                errors.append(f"{fname} not dict")
                checks.append({"file": fname, "ok": False, "missing_keys": keys})
                continue
            miss = _has_keys(obj, keys)
            if obj.get("date") not in (None, today):
                miss.append("date_mismatch")
            strict_confluence = (
                fname.startswith("confluence_")
                and obj.get("selection_mode") == "strict_multi_river_no_fallback"
            )
            active_non_empty_paths = [
                path
                for path in non_empty_paths
                if not (strict_confluence and path == ["candidates"])
            ]
            empty_paths = [".".join(path) for path in active_non_empty_paths if _count_path(obj, path) == 0]
            if empty_paths:
                warns.append(f"{fname} empty runtime lists: {','.join(empty_paths)}")
            ok = len(miss) == 0
            if not ok:
                errors.append(f"{fname} missing/mismatch: {','.join(miss)}")
            checks.append({"file": fname, "ok": ok, "missing_keys": miss, "empty_paths": empty_paths})
            if fname.startswith("auction_judge_") and obj.get("brain_date") != today:
                warns.append(f"{fname} brain_date={obj.get('brain_date')} != today={today}")
        except Exception as e:
            errors.append(f"{fname} unreadable: {e}")
            checks.append({"file": fname, "ok": False, "missing_keys": keys})

    _validate_sbvb_moneyflow(warns, checks)
    _validate_strategy_audit_inventory(warns, checks)
    _validate_operating_posture(warns, checks)
    _validate_brain_decision_audit(warns, checks)
    _validate_pipeline_top_picks_audit(warns, checks)
    _validate_ai_gate_audit(warns, checks)
    _validate_confluence_audit(warns, checks)
    _validate_catalyst_hunter_audit(warns, checks)
    _validate_catalyst_hunter_shadow(warns, checks)
    _validate_catalyst_t1t2_replay(warns, checks)
    _validate_catalyst_rule_search(warns, checks)
    _validate_catalyst_walk_forward(warns, checks)

    result = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warns,
        "checks": checks,
    }
    out = os.path.join(TRACK_PATH, "schema_guard_latest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return result


def main():
    res = validate()
    if res["ok"]:
        print(f"[SCHEMA_GUARD] OK warnings={len(res['warnings'])}")
    else:
        print(f"[SCHEMA_GUARD] FAIL errors={len(res['errors'])}")
        for e in res["errors"][:10]:
            print(" -", e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
