#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a strategy audit inventory for YOGA decision paths.

This script is read-only for strategy behavior. It scans local code/track
artifacts and writes a risk-ranked inventory showing which paths can affect
selection, alerts, or BUY/WATCH decisions before formal replay audit exists.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Tuple


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")


def load_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as file_obj:
            data = json.load(file_obj)
    except FileNotFoundError:
        return {}
    if isinstance(data, dict):
        return data
    return {}


def latest_file(pattern: str) -> str:
    files = sorted(glob.glob(os.path.join(TRACK_PATH, pattern)))
    return files[-1] if files else ""


def count_files(pattern: str) -> int:
    return len(glob.glob(os.path.join(TRACK_PATH, pattern)))


def artifact_summary() -> Dict[str, Any]:
    pipeline_path = latest_file("pipeline_report_*.json")
    brain_path = latest_file("brain_evening_20*.json")
    signals_path = latest_file("signals_*.json")
    tracking_path = latest_file("signal_tracking_*.json")
    confluence_path = latest_file("confluence_*.json")
    ai_gate_logs = sorted(glob.glob(os.path.join(TRACK_PATH, "ai_gate_logs", "ai_gate_*.jsonl")))
    brain_audit_path = os.path.join(TRACK_PATH, "brain_decision_audit_latest.json")
    pipeline_audit_path = os.path.join(TRACK_PATH, "pipeline_top_picks_audit_latest.json")
    ai_gate_audit_path = os.path.join(TRACK_PATH, "ai_gate_audit_latest.json")
    confluence_audit_path = os.path.join(TRACK_PATH, "confluence_audit_latest.json")
    catalyst_audit_path = os.path.join(TRACK_PATH, "catalyst_hunter_audit_latest.json")
    catalyst_deep_dive_path = os.path.join(TRACK_PATH, "catalyst_hunter_deep_dive_latest.json")
    catalyst_shadow_path = os.path.join(TRACK_PATH, "catalyst_hunter_shadow_latest.json")
    catalyst_t1t2_path = os.path.join(TRACK_PATH, "catalyst_t1t2_replay_latest.json")
    catalyst_rule_search_path = os.path.join(TRACK_PATH, "catalyst_rule_search_latest.json")
    catalyst_walk_forward_path = os.path.join(TRACK_PATH, "catalyst_walk_forward_latest.json")
    posture_path = os.path.join(TRACK_PATH, "yoga_operating_posture.json")

    pipeline = load_json(pipeline_path)
    brain = load_json(brain_path)
    signals = load_json(signals_path)
    tracking = load_json(tracking_path)
    confluence = load_json(confluence_path)
    brain_audit = load_json(brain_audit_path)
    pipeline_audit = load_json(pipeline_audit_path)
    ai_gate_audit = load_json(ai_gate_audit_path)
    confluence_audit = load_json(confluence_audit_path)
    catalyst_audit = load_json(catalyst_audit_path)
    catalyst_deep_dive = load_json(catalyst_deep_dive_path)
    catalyst_shadow = load_json(catalyst_shadow_path)
    catalyst_t1t2 = load_json(catalyst_t1t2_path)
    catalyst_rule_search = load_json(catalyst_rule_search_path)
    catalyst_walk_forward = load_json(catalyst_walk_forward_path)
    posture = load_json(posture_path)

    return {
        "pipeline": {
            "latest_file": pipeline_path,
            "file_count": count_files("pipeline_report_*.json"),
            "latest_date": str(pipeline.get("date", "")),
            "top_picks": int((pipeline.get("summary") or {}).get("top_picks", 0) or 0),
            "candidate_count": int((pipeline.get("summary") or {}).get("candidates_count", 0) or 0),
            "v32_audit": pipeline.get("v32_audit", {}),
        },
        "brain": {
            "latest_file": brain_path,
            "file_count": count_files("brain_evening_20*.json"),
            "latest_date": str(brain.get("date", "")),
            "model_used": str(brain.get("model_used", "")),
            "fallback": bool(brain.get("fallback", False)),
            "pick_count": len((brain.get("decision") or {}).get("picks", [])),
            "buy_count": sum(
                1
                for item in (brain.get("decision") or {}).get("picks", [])
                if isinstance(item, dict) and str(item.get("action", "")).upper() == "BUY"
            ),
        },
        "signals": {
            "latest_file": signals_path,
            "file_count": count_files("signals_*.json"),
            "latest_date": str(signals.get("date", "")),
            "total_signals": int(signals.get("total_signals", 0) or 0),
        },
        "tracking": {
            "latest_file": tracking_path,
            "file_count": count_files("signal_tracking_*.json"),
            "latest_date": str(tracking.get("date", "")),
            "total_signals": int(tracking.get("total_signals", 0) or 0),
            "calibration": tracking.get("calibration", {}),
        },
        "confluence": {
            "latest_file": confluence_path,
            "file_count": count_files("confluence_*.json"),
            "latest_date": str(confluence.get("date", "")),
            "candidate_count": len(confluence.get("candidates", [])),
            "active_count": int(confluence.get("active_count", len(confluence.get("candidates", []))) or 0),
            "research_count": int(confluence.get("research_count", 0) or 0),
            "selection_mode": str(confluence.get("selection_mode", "")),
        },
        "ai_gate": {
            "log_file_count": len(ai_gate_logs),
            "latest_log": ai_gate_logs[-1] if ai_gate_logs else "",
        },
        "ai_gate_audit": {
            "latest_file": ai_gate_audit_path if os.path.exists(ai_gate_audit_path) else "",
            "promotion_decision": str(ai_gate_audit.get("promotion_decision", "")),
            "log_summary": ai_gate_audit.get("log_summary", {}),
        },
        "brain_decision_audit": {
            "latest_file": brain_audit_path if os.path.exists(brain_audit_path) else "",
            "promotion_decision": str(brain_audit.get("promotion_decision", "")),
            "overall": (brain_audit.get("summary") or {}).get("overall", {}),
            "by_action": (brain_audit.get("summary") or {}).get("by_action", {}),
            "action_comparisons": (brain_audit.get("summary") or {}).get("action_comparisons", {}),
        },
        "pipeline_top_picks_audit": {
            "latest_file": pipeline_audit_path if os.path.exists(pipeline_audit_path) else "",
            "promotion_decision": str(pipeline_audit.get("promotion_decision", "")),
            "has_candidate_pool_lift": bool(pipeline_audit.get("has_candidate_pool_lift", False)),
            "top_vs_non_top": ((pipeline_audit.get("summary") or {}).get("top_vs_non_top", {})),
            "top_picks": ((pipeline_audit.get("summary") or {}).get("top_picks", {})),
        },
        "confluence_audit": {
            "latest_file": confluence_audit_path if os.path.exists(confluence_audit_path) else "",
            "promotion_decision": str(confluence_audit.get("promotion_decision", "")),
            "structure_summary": confluence_audit.get("structure_summary", {}),
            "strict_structure_summary": confluence_audit.get("strict_structure_summary", {}),
            "confluence_vs_pipeline": ((confluence_audit.get("summary") or {}).get("confluence_vs_pipeline", {})),
        },
        "catalyst_hunter_audit": {
            "latest_file": catalyst_audit_path if os.path.exists(catalyst_audit_path) else "",
            "promotion_decision": str(catalyst_audit.get("promotion_decision", "")),
            "all_catalyst_hunter": ((catalyst_audit.get("summary") or {}).get("all_catalyst_hunter", {})),
            "pipeline_top_catalyst": ((catalyst_audit.get("summary") or {}).get("pipeline_top_catalyst", {})),
            "pipeline_top_vs_non_top": ((catalyst_audit.get("summary") or {}).get("pipeline_top_vs_non_top", {})),
        },
        "catalyst_hunter_deep_dive": {
            "latest_file": catalyst_deep_dive_path if os.path.exists(catalyst_deep_dive_path) else "",
            "actual_outcome": ((catalyst_deep_dive.get("actual_commonality") or {}).get("outcome", {})),
            "preferred_shadow_profile": ((catalyst_deep_dive.get("research_conclusion") or {}).get("preferred_shadow_profile", {})),
            "operation_status": str((catalyst_deep_dive.get("research_conclusion") or {}).get("operation_status", "")),
        },
        "catalyst_hunter_shadow": {
            "latest_file": catalyst_shadow_path if os.path.exists(catalyst_shadow_path) else "",
            "date": str(catalyst_shadow.get("date", "")),
            "mode": str(catalyst_shadow.get("mode", "")),
            "ai_confirm_routing": str(catalyst_shadow.get("ai_confirm_routing", "")),
            "operation_status": str(catalyst_shadow.get("operation_status", "")),
            "summary": catalyst_shadow.get("summary", {}),
        },
        "catalyst_t1t2_replay": {
            "latest_file": catalyst_t1t2_path if os.path.exists(catalyst_t1t2_path) else "",
            "operation_decision": str(catalyst_t1t2.get("operation_decision", "")),
            "summary": catalyst_t1t2.get("summary", {}),
        },
        "catalyst_rule_search": {
            "latest_file": catalyst_rule_search_path if os.path.exists(catalyst_rule_search_path) else "",
            "operation_decision": str(catalyst_rule_search.get("operation_decision", "")),
            "baseline": catalyst_rule_search.get("baseline", {}),
            "selected_rule": catalyst_rule_search.get("selected_rule", {}),
        },
        "catalyst_walk_forward": {
            "latest_file": catalyst_walk_forward_path if os.path.exists(catalyst_walk_forward_path) else "",
            "operation_decision": str(catalyst_walk_forward.get("operation_decision", "")),
            "acceptance_thresholds": catalyst_walk_forward.get("acceptance_thresholds", {}),
            "summary": catalyst_walk_forward.get("summary", {}),
        },
        "operating_posture": {
            "latest_file": posture_path if os.path.exists(posture_path) else "",
            "system_operating_posture": str(posture.get("system_operating_posture", "")),
            "must_not_operate_from_yoga_outputs": bool(posture.get("must_not_operate_from_yoga_outputs", False)),
            "active_rebuild_track": posture.get("active_rebuild_track", {}),
        },
    }


def tracking_strategy_stats(summary: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    calibration = ((summary.get("tracking") or {}).get("calibration") or {})
    stats = calibration.get("strategy_stats", {})
    if not isinstance(stats, dict):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, values in stats.items():
        if not isinstance(values, dict):
            continue
        total = int(values.get("total_recs", 0) or 0)
        raw_wins = int(values.get("raw_wins", 0) or 0)
        brain_buys = int(values.get("brain_buys", 0) or 0)
        brain_buy_wins = int(values.get("brain_buy_wins", 0) or 0)
        result[str(name)] = {
            "total_recs": total,
            "raw_wins": raw_wins,
            "raw_win_rate": round(raw_wins / total, 4) if total else None,
            "brain_buys": brain_buys,
            "brain_buy_wins": brain_buy_wins,
            "brain_buy_win_rate": round(brain_buy_wins / brain_buys, 4) if brain_buys else None,
            "evidence_level": "tracking_only_no_control",
        }
    return result


def source_count_from_latest_pipeline(summary: Dict[str, Any]) -> Dict[str, int]:
    path = str((summary.get("pipeline") or {}).get("latest_file", ""))
    pipeline = load_json(path)
    counts: Dict[str, int] = {}
    for item in pipeline.get("candidates", []):
        if not isinstance(item, dict):
            continue
        source = str(item.get("source", "") or "unknown")
        counts[source] = counts.get(source, 0) + 1
    return counts


def make_entry(
    name: str,
    component: str,
    artifacts: List[str],
    impact: str,
    risk: str,
    evidence: str,
    concerns: List[str],
    required_audit: List[str],
) -> Dict[str, Any]:
    return {
        "name": name,
        "component": component,
        "artifacts": artifacts,
        "decision_impact": impact,
        "risk_level": risk,
        "current_evidence": evidence,
        "concerns": concerns,
        "required_audit": required_audit,
    }


def build_inventory(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    stats = tracking_strategy_stats(summary)
    source_counts = source_count_from_latest_pipeline(summary)
    brain_audit = summary.get("brain_decision_audit", {})
    pipeline_audit = summary.get("pipeline_top_picks_audit", {})
    ai_gate_audit = summary.get("ai_gate_audit", {})
    confluence_audit = summary.get("confluence_audit", {})
    catalyst_audit = summary.get("catalyst_hunter_audit", {})
    catalyst_deep_dive = summary.get("catalyst_hunter_deep_dive", {})
    catalyst_shadow = summary.get("catalyst_hunter_shadow", {})
    catalyst_t1t2 = summary.get("catalyst_t1t2_replay", {})
    catalyst_rule_search = summary.get("catalyst_rule_search", {})
    catalyst_walk_forward = summary.get("catalyst_walk_forward", {})

    def evidence_for(source: str) -> str:
        stat = stats.get(source, {})
        latest_count = source_counts.get(source, 0)
        if stat:
            return (
                f"latest_pipeline_count={latest_count}; "
                f"signal_tracking total={stat.get('total_recs')} raw_win_rate={stat.get('raw_win_rate')}"
            )
        return f"latest_pipeline_count={latest_count}; no strategy-level tracking evidence found"

    return [
        make_entry(
            "stock_pipeline_top_picks",
            "stock_pipeline.py",
            ["pipeline_report_YYYYMMDD.json", "yoga_state.json", "ai_focus.json"],
            "Produces top_picks and writes unified state used by Brain and downstream alerts.",
            "P1_REVIEW" if pipeline_audit.get("has_candidate_pool_lift") else "P0_BLOCK",
            (
                "pipeline_top_picks_audit="
                f"{pipeline_audit.get('promotion_decision', 'missing')}; "
                f"top_vs_non_top={pipeline_audit.get('top_vs_non_top', {})}"
            ),
            [
                "Top-pick pool has evidence of lift, but this is not an executable BUY audit.",
                "Many additive factors and fallbacks still need per-factor lift proof.",
                "Rank order is not monotonic, so top rank cannot be trusted as position sizing.",
            ],
            ["60/90-day replay vs controls", "source attribution lift", "future-function scan", "sample concentration check"],
        ),
        make_entry(
            "ai_gate_auto_pass_and_budget_path",
            "yoga_ai_gate.py + yoga_brain_v3.py",
            ["ai_gate_logs/ai_gate_YYYYMMDD.jsonl", "brain_evening_YYYYMMDD.json"],
            "Can bypass AI deep review or downgrade/upgrade actions before final picks.",
            "P0_BLOCK",
            (
                "ai_gate_audit="
                f"{ai_gate_audit.get('promotion_decision', 'missing')}; "
                f"log_summary={ai_gate_audit.get('log_summary', {})}"
            ),
            [
                "AUTO_PASS is an action-changing path and must not be treated as only a cost-control feature.",
                "Budget state can alter decisions, which creates non-market-dependent behavior.",
                "Historical Gate logs lacked stock-level attribution before the audit fix.",
            ],
            ["action-path outcome replay", "AUTO_PASS false-positive rate", "BUDGET_BLOCK opportunity-cost audit"],
        ),
        make_entry(
            "brain_evening_decision",
            "yoga_brain_v3.py / final_review_brain.py",
            ["brain_evening_YYYYMMDD.json", "pick_YYYYMMDD.json", "signals_YYYYMMDD.json"],
            "Converts top_picks into BUY/WATCH/REJECT and investor-facing signals.",
            "P0_BLOCK",
            (
                "brain_decision_audit="
                f"{brain_audit.get('promotion_decision', 'missing')}; "
                f"action_comparisons={brain_audit.get('action_comparisons', {})}"
            ),
            [
                "AI/fallback/prompt changes can change actions without comparable replay.",
                "Rule fallback can output BUY when AI fails.",
                "Current Brain BUY/WATCH/REJECT separation has not shown promotion-grade significance.",
            ],
            ["prompt/version frozen replay", "fallback-only replay", "BUY/WATCH/REJECT calibration", "control group comparison"],
        ),
        make_entry(
            "confluence_candidates",
            "yoga_confluence.py / jaeger_orchestrator.py",
            ["confluence_YYYYMMDD.json", "confluence_today.json", "watch_list.json"],
            "Can create confluence candidates and inject watchlist/position planning candidates.",
            "P0_BLOCK",
            (
                "confluence_audit="
                f"{confluence_audit.get('promotion_decision', 'missing')}; "
                f"structure={confluence_audit.get('structure_summary', {})}; "
                f"vs_pipeline={confluence_audit.get('confluence_vs_pipeline', {})}"
            ),
            [
                "Confluence underperformed Pipeline Top controls in replay.",
                "Most candidates are single-river, not true confluence.",
                "Fallback hardcoded weights may rank candidates when learned weights are unavailable.",
                "Confluence can amplify multiple weak signals rather than validated independent evidence.",
            ],
            ["river-level attribution audit", "fallback weight block rule", "double/triple confluence replay vs single-river controls"],
        ),
        make_entry(
            "trend_rider",
            "stock_pipeline.py input source",
            ["trend_rider_YYYYMMDD.json"],
            "Feeds swing pool candidate ranking.",
            "P1_REVIEW",
            evidence_for("trend_rider"),
            ["Tracked raw wins are not a controlled audit; latest data suggests weak raw results."],
            ["strategy-specific 90-day replay", "entry/exit contract validation"],
        ),
        make_entry(
            "catalyst_hunter",
            "stock_pipeline.py input source",
            ["catalyst_hunter_YYYYMMDD.json"],
            "Feeds short-term pool and can occupy top picks.",
            "P1_REVIEW",
            (
                "catalyst_hunter_audit="
                f"{catalyst_audit.get('promotion_decision', 'missing')}; "
                f"all={catalyst_audit.get('all_catalyst_hunter', {})}; "
                f"pipeline_top={catalyst_audit.get('pipeline_top_catalyst', {})}; "
                f"top_vs_non_top={catalyst_audit.get('pipeline_top_vs_non_top', {})}; "
                f"deep_dive_preferred={catalyst_deep_dive.get('preferred_shadow_profile', {})}; "
                f"shadow={catalyst_shadow.get('summary', {})}; "
                f"t1t2={catalyst_t1t2.get('summary', {}).get('all_catalyst_hunter', {})}; "
                f"rule_candidate={catalyst_rule_search.get('selected_rule', {}).get('summary', {})}; "
                f"walk_forward={catalyst_walk_forward.get('summary', {})}"
            ),
            [
                "Historical alpha is promising, but recent catalyst files are empty.",
                "Pipeline selection over raw catalyst is not statistically significant yet.",
                "Sector-level dispersion is large; some themes are strongly negative.",
                "Isolated shadow is observation-only and must not route to Pipeline, Brain, AI Gate, alerts, or trades.",
                "Selected rule is promising but sample is small; live shadow acceptance is required before any promotion.",
            ],
            ["T+1/T+2 replay", "catalyst freshness audit", "sector concentration check", "shadow-only live acceptance", "walk-forward rule validation"],
        ),
        make_entry(
            "hunter",
            "stock_pipeline.py input source",
            ["hunter_candidates_YYYYMMDD.json", "hunter_plan_YYYYMMDD.json"],
            "Feeds strategy candidate pool.",
            "P1_REVIEW",
            evidence_for("hunter"),
            ["Low recent sample count means no reliable validation."],
            ["sample-size gate", "raw candidate replay", "Brain conversion audit"],
        ),
        make_entry(
            "narrative_mining",
            "stock_pipeline.py input source",
            ["narrative_candidates_YYYYMMDD.json"],
            "Injects narrative low-position replacement candidates.",
            "P1_REVIEW",
            evidence_for("narrative_mining"),
            ["Narrative scoring depends on generated/semantic inputs and can be stale or self-reinforcing."],
            ["freshness audit", "narrative-to-price replay", "negative-control narratives"],
        ),
        make_entry(
            "global_linkage",
            "stock_pipeline.py injected source",
            ["global_linkage_YYYYMMDD.json"],
            "Injects macro/global linkage candidates into pipeline.",
            "P1_REVIEW",
            evidence_for("global_linkage"),
            ["Cross-market linkage may be narrative-plausible but unproven as A-share T+1 signal."],
            ["event-date replay", "sector-level controls", "latency/freshness validation"],
        ),
        make_entry(
            "manual_watchlist_positions",
            "positions.json / watch_list",
            ["positions.json", "watch_list.json"],
            "Can enter pipeline and monitoring paths outside a strategy audit.",
            "P2_OBSERVE",
            evidence_for("manual"),
            ["Manual inputs are useful context but should not be counted as validated strategy edge."],
            ["separate manual-vs-system attribution", "no-auto-promotion rule"],
        ),
        make_entry(
            "auction_veto",
            "yoga_auction_veto.py",
            ["auction_veto_YYYYMMDD.json"],
            "Can veto prior BUY/WATCH candidates after auction data.",
            "P1_REVIEW",
            "veto artifacts exist; needs false-veto and false-pass audit",
            ["A veto layer can protect risk but also hide poor upstream strategy calibration."],
            ["veto confusion matrix", "next-day opportunity-cost audit"],
        ),
    ]


def policy_recommendations() -> List[Dict[str, str]]:
    return [
        {
            "policy": "freeze_unverified_strategy_promotion",
            "action": "No unaudited source may be promoted to BUY/strong alert/Confirm routing.",
        },
        {
            "policy": "treat_existing_yoga_as_research_mode",
            "action": "Existing outputs are analysis inputs unless a strategy has a controlled audit artifact.",
        },
        {
            "policy": "require_controlled_replay",
            "action": "Each source needs 60/90-day replay, controls, T3/T5, drawdown, concentration, and p-value status.",
        },
        {
            "policy": "separate_cost_gate_from_action_gate",
            "action": "AI Gate cost routing must not create BUY unless its action path has its own audit.",
        },
        {
            "policy": "block_rule_fallback_buy",
            "action": "Fallback decisions may produce WATCH/REJECT by default; BUY needs audited evidence.",
        },
    ]


def build_report() -> Dict[str, Any]:
    summary = artifact_summary()
    inventory = build_inventory(summary)
    p0_items = [item for item in inventory if item["risk_level"] == "P0_BLOCK"]
    return {
        "schema_version": "yoga_strategy_audit_inventory_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": "read_only_inventory",
        "system_operating_posture": "research_mode_until_strategy_audits_pass",
        "artifact_summary": summary,
        "strategy_inventory": inventory,
        "risk_summary": {
            "p0_block_count": len(p0_items),
            "p1_review_count": sum(1 for item in inventory if item["risk_level"] == "P1_REVIEW"),
            "p2_observe_count": sum(1 for item in inventory if item["risk_level"] == "P2_OBSERVE"),
            "must_not_operate_from_yoga_outputs": True,
            "reason": "Main BUY/WATCH decision paths lack controlled replay audits comparable to SBVB.",
        },
        "policy_recommendations": policy_recommendations(),
        "next_audit_order": [
            "brain_evening_decision",
            "stock_pipeline_top_picks",
            "ai_gate_auto_pass_and_budget_path",
            "confluence_candidates",
            "catalyst_hunter",
            "trend_rider",
            "narrative_mining",
            "global_linkage",
        ],
    }


def main() -> int:
    report = build_report()
    out_path = os.path.join(TRACK_PATH, "strategy_audit_inventory_latest.json")
    with open(out_path, "w", encoding="utf-8") as file_obj:
        json.dump(report, file_obj, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "system_operating_posture": report["system_operating_posture"],
                "risk_summary": report["risk_summary"],
                "next_audit_order": report["next_audit_order"],
                "output_path": out_path,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
