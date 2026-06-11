#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only signal family scorecard for TATA high-conviction work."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "tata_signal_family_scorecard_v2"
PROJECT_NAME = "TATA High-Conviction Engine"
ENGINEERING_READY_THRESHOLD = 80.0
# v2: family eligibility is decided by rolling truth performance, calibrated on
# 174 resolved samples (20260528~20260609). Stop rates are reported but not
# gated: every family sits near 50% close-based / 75% touch-based stop_2pct,
# so a stop gate would block all families regardless of hit quality.
TRUTH_WINDOW_TRADE_DATES = 60
MIN_FAMILY_TRUTH_SAMPLES = 30
MIN_FAMILY_HIT3_RATE = 0.55
DEMOTION_RECENT_SAMPLES = 30
DEMOTION_MIN_HIT3_RATE = 0.40
# kpl_lock_king and three_line adjudicate the same candidate list (100%
# structural overlap in truth data), so they count as one family group.
FAMILY_GROUPS = {"kpl_lock_king": "kpl_three_line", "three_line": "kpl_three_line"}
SUPPORT_ONLY_FAMILIES = {"accelerated_evolution"}

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json
from tata_high_conviction_contracts import validate_no_trading_payload


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only TATA signal family scorecard.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: path={path}")
    return data


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def artifact_status(path: Path, role: str) -> JsonObject:
    payload = read_json(path)
    generated_at = payload.get("generated_at") if isinstance(payload.get("generated_at"), str) else ""
    if not generated_at and path.exists():
        generated_at = dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    return {
        "role": role,
        "path": artifact_ref(path),
        "exists": path.exists(),
        "generated_at": generated_at,
    }


def truth_resolution_status(trade_date: str) -> JsonObject:
    path = TRACK_PATH / f"high_conviction_truth_resolution_{trade_date}.json"
    payload = read_json(path)
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    return {
        "status": "available" if path.exists() else "insufficient_truth_resolution",
        "path": artifact_ref(path),
        "exists": path.exists(),
        "summary": summary,
    }


def numeric(value: object) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def pct(value: object) -> float | None:
    number = numeric(value)
    if number is None:
        return None
    return round(number, 4)


def rolling_family_truth_stats(trade_date: str) -> dict[str, JsonObject]:
    dated_paths: list[tuple[str, Path]] = []
    for path in sorted(TRACK_PATH.glob("high_conviction_truth_resolution_*.json")):
        match = re.fullmatch(r"high_conviction_truth_resolution_(\d{8})\.json", path.name)
        if match and match.group(1) < trade_date:
            dated_paths.append((match.group(1), path))
    samples: dict[str, list[JsonObject]] = {}
    for _, path in dated_paths[-TRUTH_WINDOW_TRADE_DATES:]:
        payload = read_json(path)
        rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
        for row in rows:
            if not isinstance(row, dict) or row.get("truth_status") != "resolved":
                continue
            families = row.get("source_families") if isinstance(row.get("source_families"), list) else []
            for family in families:
                samples.setdefault(str(family), []).append(row)

    def rate(rows: list[JsonObject], key: str) -> float | None:
        if not rows:
            return None
        return round(sum(1 for row in rows if bool(row.get(key))) / len(rows), 4)

    stats: dict[str, JsonObject] = {}
    for family, rows in samples.items():
        recent = rows[-DEMOTION_RECENT_SAMPLES:]
        stats[family] = {
            "sample_count": len(rows),
            "window_trade_dates": TRUTH_WINDOW_TRADE_DATES,
            "hit_3pct_t1_t2_rate": rate(rows, "hit_3pct_t1_t2"),
            "hit_5pct_t1_t2_rate": rate(rows, "hit_5pct_t1_t2"),
            "stop_2pct_t1_t2_rate": rate(rows, "stop_2pct_t1_t2"),
            "recent_sample_count": len(recent),
            "recent_hit_3pct_rate": rate(recent, "hit_3pct_t1_t2"),
        }
    return stats


def truth_gate(family_id: str, stats: JsonObject | None) -> JsonObject:
    thresholds = {
        "min_samples": MIN_FAMILY_TRUTH_SAMPLES,
        "min_hit_3pct_rate": MIN_FAMILY_HIT3_RATE,
        "demotion_recent_samples": DEMOTION_RECENT_SAMPLES,
        "demotion_min_recent_hit_3pct_rate": DEMOTION_MIN_HIT3_RATE,
        "stop_rate_reported_not_gated": True,
    }
    result = {"passed": False, "thresholds": thresholds}
    if family_id in SUPPORT_ONLY_FAMILIES:
        result["status"] = "support_only_family_policy_excluded"
        return result
    sample_count = int((stats or {}).get("sample_count") or 0)
    if sample_count < MIN_FAMILY_TRUTH_SAMPLES:
        result["status"] = f"insufficient_truth_samples:{sample_count}<{MIN_FAMILY_TRUTH_SAMPLES}"
        return result
    hit3 = float((stats or {}).get("hit_3pct_t1_t2_rate") or 0.0)
    if hit3 < MIN_FAMILY_HIT3_RATE:
        result["status"] = f"hit_3pct_rate_below_threshold:{hit3}<{MIN_FAMILY_HIT3_RATE}"
        return result
    recent_count = int((stats or {}).get("recent_sample_count") or 0)
    recent_hit3 = (stats or {}).get("recent_hit_3pct_rate")
    if recent_count >= DEMOTION_RECENT_SAMPLES and float(recent_hit3 or 0.0) < DEMOTION_MIN_HIT3_RATE:
        result["status"] = f"demoted_recent_hit_3pct_below_threshold:{recent_hit3}<{DEMOTION_MIN_HIT3_RATE}"
        return result
    result["passed"] = True
    result["status"] = "passed"
    return result


def apply_rolling_truth(cards: list[JsonObject], stats: dict[str, JsonObject]) -> list[JsonObject]:
    for card in cards:
        family_id = str(card.get("family_id"))
        family_stats = stats.get(family_id)
        gate = truth_gate(family_id, family_stats)
        eligible = bool(gate.get("passed"))
        card["family_group"] = FAMILY_GROUPS.get(family_id, family_id)
        card["truth_gate"] = gate
        card["readiness_status"] = (
            "eligible_for_conviction_input" if eligible else "not_ready_for_high_conviction_pool"
        )
        if family_stats:
            card["prediction_performance"] = {"status": "rolling_truth_resolved", **family_stats}
        else:
            card["prediction_performance"] = {
                "status": "insufficient_truth_resolution",
                "hit_3pct_t1_t2_rate": None,
                "hit_5pct_t1_t2_rate": None,
                "stop_2pct_t1_t2_rate": None,
            }
    return cards


def family_card(
    family_id: str,
    display_name: str,
    role: str,
    readiness_score: float,
    blockers: list[str],
    metrics: JsonObject,
    artifacts: list[JsonObject],
) -> JsonObject:
    eligible = readiness_score >= ENGINEERING_READY_THRESHOLD and not blockers
    return {
        "family_id": family_id,
        "display_name": display_name,
        "role": role,
        "readiness_status": "eligible_for_conviction_input" if eligible else "not_ready_for_high_conviction_pool",
        "readiness_score": round(readiness_score, 4),
        "score_semantics": "engineering_evidence_readiness_not_prediction_probability",
        "engineering_readiness": {
            "status": "ready" if eligible else "blocked",
            "score": round(readiness_score, 4),
            "threshold": ENGINEERING_READY_THRESHOLD,
        },
        "truth_evidence_readiness": {
            "status": "insufficient_truth_resolution",
            "required_artifact": "track/high_conviction_truth_resolution_YYYYMMDD.json",
        },
        "prediction_performance": {
            "status": "insufficient_truth_resolution",
            "hit_3pct_t1_t2_rate": None,
            "hit_5pct_t1_t2_rate": None,
            "stop_2pct_t1_t2_rate": None,
        },
        "promotion_allowed": False,
        "blockers": sorted(set(blockers)),
        "metrics": metrics,
        "source_artifacts": artifacts,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
    }


def apply_truth_resolution(cards: list[JsonObject], truth_status: JsonObject) -> list[JsonObject]:
    summary = truth_status.get("summary") if isinstance(truth_status.get("summary"), dict) else {}
    status = str(truth_status.get("status", ""))
    if status != "available":
        return cards
    if int(summary.get("empty_pool_count") or 0) > 0 and int(summary.get("pool_candidate_count") or 0) == 0:
        for card in cards:
            card["truth_evidence_readiness"] = {
                "status": "truth_resolution_available_empty_pool",
                "artifact": truth_status.get("path"),
            }
            card["prediction_performance"] = {
                "status": "no_candidate_day",
                "hit_3pct_t1_t2_rate": None,
                "hit_5pct_t1_t2_rate": None,
                "stop_2pct_t1_t2_rate": None,
            }
        return cards
    if int(summary.get("resolved_count") or 0) > 0:
        for card in cards:
            card["truth_evidence_readiness"] = {
                "status": "truth_resolution_available",
                "artifact": truth_status.get("path"),
            }
            card["prediction_performance"] = {
                "status": "resolved_candidate_truth_available",
                "hit_3pct_t1_t2_rate": None,
                "hit_5pct_t1_t2_rate": None,
                "stop_2pct_t1_t2_rate": None,
            }
    return cards


def catalyst_card(trade_date: str) -> JsonObject:
    walk_path = TRACK_PATH / "catalyst_walk_forward_latest.json"
    shadow_path = TRACK_PATH / f"catalyst_hunter_shadow_{trade_date}.json"
    raw_path = TRACK_PATH / f"catalyst_hunter_{trade_date}.json"
    walk = read_json(walk_path)
    summary = walk.get("summary") if isinstance(walk.get("summary"), dict) else {}
    thresholds = walk.get("acceptance_thresholds") if isinstance(walk.get("acceptance_thresholds"), dict) else {}
    ready_count = int(summary.get("ready_count") or 0)
    live_date_count = int(summary.get("live_date_count") or 0)
    blockers = []
    min_ready = int(thresholds.get("min_ready_samples") or thresholds.get("minimum_ready_samples") or 20)
    min_live_dates = int(thresholds.get("min_live_dates") or thresholds.get("minimum_live_dates") or 8)
    if ready_count < min_ready:
        blockers.append(f"catalyst_ready_count_below_threshold:{ready_count}<{min_ready}")
    if live_date_count < min_live_dates:
        blockers.append(f"catalyst_live_date_count_below_threshold:{live_date_count}<{min_live_dates}")
    if not shadow_path.exists():
        blockers.append("target_date_catalyst_shadow_missing")
    score = min(100.0, ready_count / max(min_ready, 1) * 55.0 + live_date_count / max(min_live_dates, 1) * 30.0)
    if summary.get("hit_3pct_t2_rate") is not None and summary.get("stop_3pct_t2_rate") is not None:
        score = min(100.0, score + 15.0)
    return family_card(
        "catalyst_hunter",
        "Catalyst Hunter",
        "forward_looking_T1_T2_catalyst_line",
        score,
        blockers,
        {
            "live_signal_count": summary.get("live_signal_count"),
            "ready_count": ready_count,
            "pending_count": summary.get("pending_count"),
            "live_date_count": live_date_count,
            "hit_3pct_t2_rate": summary.get("hit_3pct_t2_rate"),
            "stop_3pct_t2_rate": summary.get("stop_3pct_t2_rate"),
        },
        [
            artifact_status(walk_path, "acceptance_walk_forward"),
            artifact_status(shadow_path, "target_date_shadow"),
            artifact_status(raw_path, "target_date_raw"),
        ],
    )


def kpl_card(trade_date: str) -> JsonObject:
    ledger_path = KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json"
    backtest_path = KAIPANLA_TRACK_PATH / "minute_confirmation_backtest_top1_historical_20251101_20260514.json"
    live_path = TRACK_PATH / f"kpl_lock_king_live_guard_{trade_date}_lock_confirmed.json"
    ledger = read_json(ledger_path)
    backtest = read_json(backtest_path)
    live = read_json(live_path)
    ledger_summary = ledger.get("summary") if isinstance(ledger.get("summary"), dict) else {}
    backtest_summary = backtest.get("summary") if isinstance(backtest.get("summary"), dict) else {}
    live_summary = live.get("summary") if isinstance(live.get("summary"), dict) else {}
    blockers = []
    if ledger_summary.get("actual_fill_truth_ready") is not True:
        blockers.append("kpl_actual_fill_truth_not_ready")
    if ledger_summary.get("promotion_gate_ready") is not True:
        blockers.append("kpl_promotion_gate_not_ready")
    if int(live_summary.get("candidate_count") or 0) == 0:
        blockers.append("target_date_lock_confirmed_candidate_count_zero")
    score = 65.0
    if pct(backtest_summary.get("minute_lock_hit_3pct")) is not None:
        score += 15.0
    if int(ledger_summary.get("openable_pool_count") or 0) > 0:
        score += 10.0
    if ledger_summary.get("actual_fill_truth_ready") is True and ledger_summary.get("promotion_gate_ready") is True:
        score += 10.0
    return family_card(
        "kpl_lock_king",
        "KPL Lock King",
        "mainline_strength_and_confirmation_line",
        min(score, 100.0),
        blockers,
        {
            "historical_total_candidates": ledger_summary.get("total_candidates"),
            "minute_lock_count": ledger_summary.get("minute_lock_count"),
            "openable_pool_count": ledger_summary.get("openable_pool_count"),
            "actual_fill_truth_ready": ledger_summary.get("actual_fill_truth_ready"),
            "minute_lock_hit_3pct_rate": backtest_summary.get("hit_3pct_rate_on_minute_lock"),
            "minute_lock_stop_2pct_rate": backtest_summary.get("stop_2pct_rate_on_minute_lock"),
            "target_date_lock_confirmed_candidate_count": live_summary.get("candidate_count"),
        },
        [
            artifact_status(ledger_path, "execution_ledger"),
            artifact_status(backtest_path, "historical_minute_confirmation_backtest"),
            artifact_status(live_path, "target_date_lock_confirmed"),
        ],
    )


def three_line_card(trade_date: str) -> JsonObject:
    backtest_path = TRACK_PATH / "three_line_adjudication_backtest_latest.json"
    current_path = TRACK_PATH / f"three_line_ai_adjudication_{trade_date}_0945.json"
    backtest = read_json(backtest_path)
    current = read_json(current_path)
    backtest_summary = backtest.get("summary") if isinstance(backtest.get("summary"), dict) else {}
    current_summary = current.get("summary") if isinstance(current.get("summary"), dict) else {}
    blockers = []
    if int(backtest_summary.get("official_high_priority_count") or 0) == 0:
        blockers.append("three_line_official_high_priority_count_zero")
    if int(current_summary.get("invalidated_count") or 0) > 0:
        blockers.append("target_date_three_line_records_invalidated")
    if int(current_summary.get("high_priority_count") or 0) == 0:
        blockers.append("target_date_three_line_high_priority_count_zero")
    score = 55.0
    if int(backtest_summary.get("shadow_priority_candidate_count") or 0) > 0:
        score += 20.0
    if int(current_summary.get("high_priority_count") or 0) > 0:
        score += 25.0
    return family_card(
        "three_line",
        "Three-Line Adjudication",
        "cross_line_shadow_adjudication",
        min(score, 100.0),
        blockers,
        {
            "historical_record_count": backtest_summary.get("record_count"),
            "historical_shadow_priority_candidate_count": backtest_summary.get("shadow_priority_candidate_count"),
            "historical_official_high_priority_count": backtest_summary.get("official_high_priority_count"),
            "target_date_record_count": current_summary.get("record_count"),
            "target_date_invalidated_count": current_summary.get("invalidated_count"),
            "target_date_high_priority_count": current_summary.get("high_priority_count"),
            "target_date_freshness_grade_counts": current_summary.get("freshness_grade_counts"),
        },
        [
            artifact_status(backtest_path, "shadow_backtest"),
            artifact_status(current_path, "target_date_adjudication"),
        ],
    )


def limitup_pullback_card(trade_date: str) -> JsonObject:
    backtest_path = TRACK_PATH / "limitup_pullback_backtest_20260606.json"
    forward_path = TRACK_PATH / f"limitup_pullback_forward_candidates_{trade_date}.json"
    status_path = TRACK_PATH / "limitup_pullback_forward_shadow_status_latest.json"
    backtest = read_json(backtest_path)
    forward = read_json(forward_path)
    status = read_json(status_path)
    backtest_summary = backtest.get("summary") if isinstance(backtest.get("summary"), dict) else {}
    blockers = []
    if int(forward.get("selected_candidate_count") or 0) == 0:
        blockers.append("target_date_selected_forward_candidate_count_zero")
    if status.get("status") not in {"ok", "clean"}:
        blockers.append(f"forward_shadow_status_{str(status.get('status') or 'unknown')}")
    if pct(backtest_summary.get("win_rate")) is not None and float(backtest_summary.get("win_rate") or 0.0) < 50.0:
        blockers.append("limitup_pullback_win_rate_below_50pct")
    score = 55.0
    if float(backtest_summary.get("profit_factor") or 0.0) > 1.0:
        score += 15.0
    if int(forward.get("candidate_count") or 0) > 0:
        score += 10.0
    return family_card(
        "limitup_pullback",
        "Limit-Up Pullback",
        "second_entry_forward_shadow",
        min(score, 100.0),
        blockers,
        {
            "backtest_total_trades": backtest_summary.get("total_trades"),
            "backtest_win_rate": backtest_summary.get("win_rate"),
            "backtest_profit_factor": backtest_summary.get("profit_factor"),
            "target_date_candidate_count": forward.get("candidate_count"),
            "target_date_selected_candidate_count": forward.get("selected_candidate_count"),
            "planned_entry_date": forward.get("planned_entry_date"),
            "snapshot_coverage_pct": status.get("snapshot_coverage_pct"),
        },
        [
            artifact_status(backtest_path, "backtest"),
            artifact_status(forward_path, "target_date_forward_candidates"),
            artifact_status(status_path, "forward_shadow_status"),
        ],
    )


def hunter_v2_card(trade_date: str) -> JsonObject:
    target_path = TRACK_PATH / f"hunter_v2_shadow_{trade_date}.json"
    latest_path = TRACK_PATH / "hunter_v2_shadow_latest.json"
    payload = read_json(target_path if target_path.exists() else latest_path)
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    blockers = []
    if not target_path.exists():
        blockers.append("target_date_hunter_v2_shadow_missing")
    if int(summary.get("shadow_ready_count") or 0) == 0:
        blockers.append("hunter_v2_shadow_ready_count_zero")
    return family_card(
        "hunter_v2",
        "Hunter V2",
        "intraday_discovery_shadow",
        15.0 if blockers else 85.0,
        blockers,
        {
            "total_rows": summary.get("total_rows"),
            "status_counts": summary.get("status_counts"),
            "shadow_ready_count": summary.get("shadow_ready_count"),
        },
        [
            artifact_status(target_path, "target_date_shadow"),
            artifact_status(latest_path, "latest_shadow"),
        ],
    )


def accelerated_evolution_card(trade_date: str) -> JsonObject:
    target_path = TRACK_PATH / f"accelerated_evolution_shadow_{trade_date}.json"
    latest_path = TRACK_PATH / "accelerated_evolution_shadow_latest.json"
    payload = read_json(target_path if target_path.exists() else latest_path)
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    blockers = ["data_harbor_derived_intelligence_review_only"]
    if not target_path.exists():
        blockers.append("target_date_accelerated_evolution_missing")
    if int(summary.get("evaluated_count") or 0) == 0:
        blockers.append("accelerated_evolution_evaluated_count_zero")
    return family_card(
        "accelerated_evolution",
        "Accelerated Evolution",
        "data_harbor_intelligence_review_shadow",
        30.0,
        blockers,
        {
            "candidate_count": summary.get("candidate_count"),
            "evaluated_count": summary.get("evaluated_count"),
            "hit_3pct_rate": summary.get("hit_3pct_rate"),
            "stop_2pct_rate": summary.get("stop_2pct_rate"),
            "pending_count": summary.get("pending_count"),
        },
        [
            artifact_status(target_path, "target_date_shadow"),
            artifact_status(latest_path, "latest_shadow"),
        ],
    )


def build_payload(trade_date: str) -> JsonObject:
    truth_status = truth_resolution_status(trade_date)
    cards = [
        catalyst_card(trade_date),
        kpl_card(trade_date),
        three_line_card(trade_date),
        limitup_pullback_card(trade_date),
        hunter_v2_card(trade_date),
        accelerated_evolution_card(trade_date),
    ]
    cards = apply_truth_resolution(cards, truth_status)
    cards = apply_rolling_truth(cards, rolling_family_truth_stats(trade_date))
    blocker_counts: dict[str, int] = {}
    for card in cards:
        for blocker in card.get("blockers", []):
            key = str(blocker)
            blocker_counts[key] = blocker_counts.get(key, 0) + 1
    eligible_count = sum(1 for card in cards if str(card.get("readiness_status")) == "eligible_for_conviction_input")
    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "data_policy": {
            "tushare_minute": "excluded_from_core_prediction_chain",
            "relay_5min": "confirmation_data_only",
            "data_harbor": "intelligence_review_only",
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "truth_resolution": truth_status,
        "truth_gate_policy": {
            "eligibility_source": "rolling_truth_performance",
            "window_trade_dates": TRUTH_WINDOW_TRADE_DATES,
            "min_samples": MIN_FAMILY_TRUTH_SAMPLES,
            "min_hit_3pct_rate": MIN_FAMILY_HIT3_RATE,
            "demotion_recent_samples": DEMOTION_RECENT_SAMPLES,
            "demotion_min_recent_hit_3pct_rate": DEMOTION_MIN_HIT3_RATE,
            "stop_rate_reported_not_gated": True,
            "family_groups": dict(sorted(FAMILY_GROUPS.items())),
            "support_only_families": sorted(SUPPORT_ONLY_FAMILIES),
            "engineering_blockers_informational_only": True,
        },
        "summary": {
            "family_count": len(cards),
            "eligible_for_conviction_input_count": eligible_count,
            "blocked_family_count": len(cards) - eligible_count,
            "blocker_counts": dict(sorted(blocker_counts.items())),
            "engineering_ready_is_not_prediction_success": True,
            "truth_resolution_status": truth_status["status"],
        },
        "families": cards,
    }


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"signal_family_scorecard_{trade_date}.json"
    latest_path = TRACK_PATH / "signal_family_scorecard_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = build_payload(trade_date)
    if args.write:
        payload["written_paths"] = write_payload(payload)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
