#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only high-conviction candidate registry for TATA."""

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
SCHEMA_VERSION = "tata_high_conviction_candidate_registry_v1"
PROJECT_NAME = "TATA High-Conviction Engine"
MAX_POOL_SIZE = 2
MIN_POOL_SCORE = 80.0
MIN_CORE_FAMILY_COUNT = 2
CORE_SOURCE_FAMILIES = {
    "catalyst_hunter",
    "kpl_lock_king",
    "three_line",
    "limitup_pullback",
    "hunter_v2",
}
SUPPORT_ONLY_SOURCE_FAMILIES = {"accelerated_evolution"}
FORBIDDEN_CORE_SOURCES = {
    "tushare_minute",
    "tushare_rt_min",
    "relay_5min",
    "data_harbor",
}
CORE_KPL_PHASES = {"lock_confirmed"}

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import normalize_code
from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json
from tata_high_conviction_contracts import validate_no_trading_payload


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only TATA high-conviction candidate registry.")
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


def generated_at_from_payload(payload: JsonObject, path: Path) -> str:
    value = payload.get("generated_at")
    if isinstance(value, str) and value:
        return value
    if not path.exists():
        return ""
    return dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")


def list_items(payload: JsonObject, key: str) -> list[JsonObject]:
    value = payload.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def source_scan_record(source_family: str, path: Path, expected_date: str, role: str) -> JsonObject:
    payload = read_json(path)
    count = 0
    if payload:
        for key in ("candidates", "filtered_candidates", "market_proxy_observations", "records", "rows"):
            count += len(list_items(payload, key))
    return {
        "source_family": source_family,
        "role": role,
        "path": artifact_ref(path),
        "expected_date": expected_date,
        "exists": path.exists(),
        "candidate_like_count": count,
        "generated_at": generated_at_from_payload(payload, path),
    }


def catalyst_family_blockers() -> list[str]:
    path = TRACK_PATH / "catalyst_walk_forward_latest.json"
    payload = read_json(path)
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    thresholds = payload.get("acceptance_thresholds") if isinstance(payload.get("acceptance_thresholds"), dict) else {}
    ready_count = int(summary.get("ready_count") or 0)
    live_date_count = int(summary.get("live_date_count") or 0)
    min_ready = int(thresholds.get("min_ready_samples") or thresholds.get("minimum_ready_samples") or 20)
    min_live_dates = int(thresholds.get("min_live_dates") or thresholds.get("minimum_live_dates") or 8)
    blockers: list[str] = []
    if ready_count < min_ready:
        blockers.append(f"catalyst_family_ready_count_below_threshold:{ready_count}<{min_ready}")
    if live_date_count < min_live_dates:
        blockers.append(f"catalyst_family_live_date_count_below_threshold:{live_date_count}<{min_live_dates}")
    if summary.get("hit_3pct_t2_rate") is None or summary.get("stop_3pct_t2_rate") is None:
        blockers.append("catalyst_family_t2_rates_unresolved")
    return blockers


def candidate_identity(source_family: str, source_bucket: str, ts_code: str, signal_date: str, path: Path) -> str:
    code = normalize_code(ts_code)
    return "|".join([source_family, source_bucket, code, signal_date, artifact_ref(path)])


def base_row(
    source_family: str,
    source_bucket: str,
    path: Path,
    signal_date: str,
    target_window: str,
    item: JsonObject,
    source_score: float,
    blockers: list[str],
    evidence_status: str,
    core_prediction_allowed: bool,
    confirmation_only: bool,
    support_only: bool,
    stale_diagnostic: bool,
    forbidden_core_sources: list[str],
) -> JsonObject:
    raw_code = item.get("ts_code") or item.get("code")
    ts_code = normalize_ts_code(raw_code)
    code = normalize_code(ts_code)
    name = str(item.get("name", ""))
    clean_core_evidence = bool(
        core_prediction_allowed
        and not confirmation_only
        and not support_only
        and not stale_diagnostic
        and not blockers
        and not forbidden_core_sources
    )
    evidence_layer = "eligible_evidence" if clean_core_evidence else "blocked_evidence"
    if support_only:
        evidence_layer = "supporting_context"
    if stale_diagnostic:
        evidence_layer = "stale_diagnostic"
    return {
        "registry_row_id": candidate_identity(source_family, source_bucket, ts_code, signal_date, path),
        "source_family": source_family,
        "source_bucket": source_bucket,
        "code": code,
        "ts_code": ts_code,
        "name": name,
        "signal_date": signal_date,
        "target_window": target_window,
        "evidence_path": artifact_ref(path),
        "evidence_generated_at": generated_at_from_payload(read_json(path), path),
        "evidence_status": evidence_status,
        "source_score": round(source_score, 4),
        "blockers": sorted(set(blockers)),
        "evidence_layer": evidence_layer,
        "clean_core_evidence": clean_core_evidence,
        "core_prediction_allowed": core_prediction_allowed,
        "confirmation_only": confirmation_only,
        "support_only": support_only,
        "stale_diagnostic": stale_diagnostic,
        "forbidden_core_sources": sorted(set(forbidden_core_sources)),
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
    }


def catalyst_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    rows: list[JsonObject] = []
    family_blockers = catalyst_family_blockers()
    for path in (TRACK_PATH / f"catalyst_hunter_{trade_date}.json", TRACK_PATH / f"catalyst_hunter_shadow_{trade_date}.json"):
        source_scan.append(source_scan_record("catalyst_hunter", path, trade_date, "forward_catalyst_shadow"))
        payload = read_json(path)
        shadow_artifact = path.name.startswith("catalyst_hunter_shadow_")
        if not payload:
            continue
        for key in ("candidates", "filtered_candidates", "market_proxy_observations"):
            for item in list_items(payload, key):
                raw_status = item.get("shadow_status")
                status = str(raw_status or key)
                blockers = list(family_blockers)
                explicit_shadow_ready = shadow_artifact and key == "candidates" and raw_status == "shadow_ready"
                if not shadow_artifact and key == "candidates":
                    blockers.append("catalyst_raw_candidate_not_shadow_ready_artifact")
                if status != "shadow_ready":
                    blockers.append(f"catalyst_status_{status or 'unknown'}")
                if key != "candidates":
                    blockers.append(f"source_bucket_{key}_not_primary_candidate")
                score = 65.0 if status == "shadow_ready" else 25.0
                row = base_row(
                    "catalyst_hunter",
                    key,
                    path,
                    trade_date,
                    "T+1_to_T+2",
                    item,
                    score,
                    blockers,
                    status or "unknown",
                    explicit_shadow_ready and not family_blockers,
                    False,
                    False,
                    False,
                    [],
                )
                metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
                row["sector"] = str(item.get("sector") or metrics.get("sector") or "")
                row["source_metrics"] = {
                    "pct_chg": metrics.get("pct_chg"),
                    "turnover_rate": metrics.get("turnover_rate"),
                    "avg_amplitude": metrics.get("avg_amplitude"),
                    "sector_chg": metrics.get("sector_chg"),
                }
                rows.append(row)
    return rows


def kpl_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    rows: list[JsonObject] = []
    paths = sorted(TRACK_PATH.glob(f"kpl_lock_king_live_guard_{trade_date}_*.json"))
    for path in paths:
        if path.name.endswith("_state.json"):
            continue
        source_scan.append(source_scan_record("kpl_lock_king", path, trade_date, "intraday_confirmation_line"))
        payload = read_json(path)
        summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
        phase = str(payload.get("phase") or path.stem.rsplit("_", 1)[-1])
        phase_key = phase.lower()
        for item in list_items(payload, "candidates"):
            blockers = []
            if phase_key not in CORE_KPL_PHASES:
                blockers.append(f"kpl_phase_not_core:{phase_key}")
            if not bool(item.get("trend_ready")):
                blockers.append("kpl_trend_not_ready")
            if not bool(item.get("minute_locked")):
                blockers.append("kpl_minute_lock_not_confirmed")
            if bool(item.get("shadow_push_blocked")):
                blockers.extend(str(value) for value in item.get("shadow_push_block_reason_codes", []) if value)
            minute_metrics = item.get("minute_metrics") if isinstance(item.get("minute_metrics"), dict) else {}
            if minute_metrics and not bool(minute_metrics.get("ready")):
                blockers.append(str(minute_metrics.get("reason") or "kpl_minute_metrics_not_ready"))
            top_code = normalize_code(summary.get("top_code"))
            code = normalize_code(item.get("code") or item.get("ts_code"))
            phase_score = float(summary.get("top_phase_score") or 0.0) if code == top_code else 45.0
            row = base_row(
                "kpl_lock_king",
                phase_key,
                path,
                trade_date,
                "same_day_confirmation_for_T+1_T+2",
                item,
                phase_score,
                blockers,
                phase,
                phase_key in CORE_KPL_PHASES,
                phase_key not in CORE_KPL_PHASES,
                False,
                False,
                ["relay_5min"] if phase_key not in CORE_KPL_PHASES else [],
            )
            row["sector"] = str(item.get("source_sector", ""))
            row["source_metrics"] = {
                "phase": phase,
                "trend_ready": item.get("trend_ready"),
                "minute_locked": item.get("minute_locked"),
                "auction_positive": item.get("auction_positive"),
                "reclaim_ready": (item.get("reclaim_metrics") or {}).get("ready") if isinstance(item.get("reclaim_metrics"), dict) else None,
            }
            rows.append(row)
    return rows


def three_line_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    path = TRACK_PATH / f"three_line_ai_adjudication_{trade_date}_0945.json"
    if not path.exists():
        path = TRACK_PATH / f"three_line_ai_adjudication_{trade_date}.json"
    source_scan.append(source_scan_record("three_line", path, trade_date, "three_line_ai_adjudication_shadow"))
    payload = read_json(path)
    rows: list[JsonObject] = []
    for item in list_items(payload, "records"):
        adjudication = item.get("adjudication") if isinstance(item.get("adjudication"), dict) else {}
        verdict = str(adjudication.get("adjudication_verdict") or "")
        blockers = []
        if verdict != "HIGH_PRIORITY":
            blockers.append(f"three_line_verdict_{verdict or 'unknown'}")
        hard_filter = item.get("hard_filter") if isinstance(item.get("hard_filter"), dict) else {}
        hard_state = str(hard_filter.get("state") or "")
        if hard_state == "MUST_BLOCK":
            blockers.append("three_line_hard_filter_must_block")
        freshness = ((item.get("evidence_ref") or {}).get("data_freshness") or {}) if isinstance(item.get("evidence_ref"), dict) else {}
        freshness_grade = str(freshness.get("freshness_grade") or "")
        if freshness_grade in {"expired", "stale"}:
            blockers.append(f"three_line_freshness_{freshness_grade}")
        score = 85.0 if verdict == "HIGH_PRIORITY" else 45.0 if verdict == "WATCH" else 5.0
        row = base_row(
            "three_line",
            "adjudication",
            path,
            trade_date,
            "T+1_to_T+2_review",
            item,
            score,
            blockers,
            verdict,
            True,
            False,
            False,
            False,
            [],
        )
        row["sector"] = ""
        row["source_metrics"] = {
            "verdict": verdict,
            "hard_filter_state": hard_state,
            "freshness_grade": freshness_grade,
            "historical_analog_hit_rate": adjudication.get("historical_analog_hit_rate"),
        }
        rows.append(row)
    return rows


def limitup_pullback_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    path = TRACK_PATH / f"limitup_pullback_forward_candidates_{trade_date}.json"
    source_scan.append(source_scan_record("limitup_pullback", path, trade_date, "forward_second_entry_candidates"))
    payload = read_json(path)
    selected_codes = {normalize_code(item.get("ts_code")) for item in list_items(payload, "selected_candidates")}
    rows: list[JsonObject] = []
    for item in list_items(payload, "candidates"):
        code = normalize_code(item.get("ts_code"))
        blockers = []
        if code not in selected_codes:
            blockers.append("limitup_pullback_not_selected")
        if str(item.get("entry_gap_status", "")) == "pending_until_next_open_snapshot":
            blockers.append("limitup_pullback_entry_gap_pending")
        if not str(item.get("planned_entry_date", "")):
            blockers.append("limitup_pullback_missing_planned_entry_date")
        row = base_row(
            "limitup_pullback",
            "forward_candidates",
            path,
            trade_date,
            "T+1_entry_gap_verification",
            item,
            55.0,
            blockers,
            str(item.get("entry_gap_status", "")),
            True,
            False,
            False,
            False,
            [],
        )
        row["sector"] = str(item.get("sector_proxy", ""))
        row["planned_entry_date"] = str(item.get("planned_entry_date", ""))
        row["source_metrics"] = {
            "signal_pct_chg": item.get("signal_pct_chg"),
            "confirm_volume_ratio": item.get("confirm_volume_ratio"),
            "pullback_depth_pct": item.get("pullback_depth_pct"),
            "entry_gap_status": item.get("entry_gap_status"),
        }
        rows.append(row)
    return rows


def hunter_v2_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    exact_path = TRACK_PATH / f"hunter_v2_shadow_{trade_date}.json"
    path = exact_path if exact_path.exists() else TRACK_PATH / "hunter_v2_shadow_latest.json"
    role = "hunter_v2_shadow_exact" if exact_path.exists() else "hunter_v2_shadow_latest_stale_support"
    source_scan.append(source_scan_record("hunter_v2", path, trade_date, role))
    payload = read_json(path)
    stale_diagnostic = not exact_path.exists()
    rows: list[JsonObject] = []
    for item in list_items(payload, "rows"):
        signal_date = str(item.get("trade_date") or payload.get("date") or "")
        blockers = []
        if signal_date != trade_date:
            blockers.append(f"hunter_v2_not_target_date_{signal_date or 'unknown'}")
        if not normalize_code(item.get("ts_code")):
            blockers.append("hunter_v2_missing_ts_code")
        status = str(item.get("shadow_status") or "")
        if status != "shadow_ready":
            blockers.append(f"hunter_v2_status_{status or 'unknown'}")
        row = base_row(
            "hunter_v2",
            "shadow_rows",
            path,
            signal_date or trade_date,
            "T+1_to_T+2",
            item,
            40.0 if status == "shadow_ready" else 10.0,
            blockers,
            status,
            not stale_diagnostic,
            False,
            False,
            stale_diagnostic,
            [],
        )
        row["sector"] = str(item.get("sector", ""))
        row["source_metrics"] = {
            "sector_strength_score": item.get("sector_strength_score"),
            "stock_relative_strength": item.get("stock_relative_strength"),
            "vwap_position": item.get("vwap_position"),
        }
        rows.append(row)
    return rows


def accelerated_evolution_rows(trade_date: str, source_scan: list[JsonObject]) -> list[JsonObject]:
    exact_path = TRACK_PATH / f"accelerated_evolution_shadow_{trade_date}.json"
    path = exact_path if exact_path.exists() else TRACK_PATH / "accelerated_evolution_shadow_latest.json"
    role = "accelerated_evolution_exact" if exact_path.exists() else "accelerated_evolution_latest_support"
    source_scan.append(source_scan_record("accelerated_evolution", path, trade_date, role))
    payload = read_json(path)
    stale_diagnostic = not exact_path.exists()
    rows: list[JsonObject] = []
    for item in list_items(payload, "rows"):
        candidate = item.get("candidate") if isinstance(item.get("candidate"), dict) else {}
        signal_date = str(payload.get("signal_date") or candidate.get("signal_date") or "")
        blockers = ["data_harbor_derived_intelligence_review_only"]
        if signal_date != trade_date:
            blockers.append(f"accelerated_evolution_not_target_date_{signal_date or 'unknown'}")
        outcome = item.get("outcome") if isinstance(item.get("outcome"), dict) else {}
        if str(outcome.get("status") or "") != "evaluated":
            blockers.append(f"accelerated_evolution_truth_{str(outcome.get('status') or 'unknown')}")
        row = base_row(
            "accelerated_evolution",
            "shadow_rows",
            path,
            signal_date or trade_date,
            "T+1_to_T+2_supporting_review",
            candidate,
            35.0,
            blockers,
            str(outcome.get("status") or "unknown"),
            False,
            False,
            True,
            stale_diagnostic,
            ["data_harbor"],
        )
        row["sector"] = str(candidate.get("sector", ""))
        row["source_metrics"] = {
            "hit_3pct": outcome.get("hit_3pct"),
            "hit_5pct": outcome.get("hit_5pct"),
            "max_high_pct": outcome.get("max_high_pct"),
            "max_drawdown_pct": outcome.get("max_drawdown_pct"),
            "source_tags": candidate.get("source_tags"),
        }
        rows.append(row)
    return rows


def aggregate_candidates(rows: list[JsonObject]) -> list[JsonObject]:
    grouped: dict[str, list[JsonObject]] = {}
    for row in rows:
        if str(row.get("evidence_layer")) == "stale_diagnostic":
            continue
        code = str(row.get("code", ""))
        if not code:
            continue
        grouped.setdefault(code, []).append(row)

    candidates: list[JsonObject] = []
    for code, code_rows in grouped.items():
        source_families = sorted({str(row.get("source_family", "")) for row in code_rows if row.get("source_family")})
        clean_rows = [row for row in code_rows if bool(row.get("clean_core_evidence"))]
        blocked_rows = [row for row in code_rows if str(row.get("evidence_layer")) == "blocked_evidence"]
        support_rows = [row for row in code_rows if str(row.get("evidence_layer")) == "supporting_context"]
        clean_core_families = sorted(
            {
                str(row.get("source_family", ""))
                for row in clean_rows
                if str(row.get("source_family", "")) in CORE_SOURCE_FAMILIES
            }
        )
        blocked_families = sorted({str(row.get("source_family", "")) for row in blocked_rows if row.get("source_family")})
        support_families = sorted({str(row.get("source_family", "")) for row in support_rows if row.get("source_family")})
        blockers = sorted({str(blocker) for row in code_rows for blocker in row.get("blockers", []) if blocker})
        max_source_score = max((float(row.get("source_score") or 0.0) for row in clean_rows), default=0.0)
        aggregate_score = min(100.0, max_source_score + max(0, len(clean_core_families) - 1) * 10.0)
        pool_eligible = (
            len(clean_core_families) >= MIN_CORE_FAMILY_COUNT
            and aggregate_score >= MIN_POOL_SCORE
            and not blockers
        )
        best_row = sorted(clean_rows or code_rows, key=lambda row: float(row.get("source_score") or 0.0), reverse=True)[0]
        candidates.append(
            {
                "code": code,
                "ts_code": normalize_ts_code(code),
                "name": str(best_row.get("name", "")),
                "source_families": source_families,
                "clean_core_source_families": clean_core_families,
                "blocked_source_families": blocked_families,
                "support_only_source_families": support_families,
                "evidence_count": len(code_rows),
                "clean_evidence_count": len(clean_rows),
                "blocked_evidence_count": len(blocked_rows),
                "supporting_context_count": len(support_rows),
                "aggregate_score": round(aggregate_score, 4),
                "score_semantics": "aggregation_score_from_clean_core_evidence_only_not_prediction_probability",
                "pool_eligible": pool_eligible,
                "blockers": blockers,
                "evidence_paths": sorted({str(row.get("evidence_path", "")) for row in code_rows if row.get("evidence_path")}),
                "target_window": "T+1/T+2 verification",
                "read_only": True,
                "manual_decision_only": True,
                "auto_trade_eligible": False,
                "trading_chain_connected": False,
            }
        )
    return sorted(candidates, key=lambda item: (bool(item.get("pool_eligible")), float(item.get("aggregate_score") or 0.0), str(item.get("code", ""))), reverse=True)


def build_payload(trade_date: str) -> JsonObject:
    source_scan: list[JsonObject] = []
    rows: list[JsonObject] = []
    rows.extend(catalyst_rows(trade_date, source_scan))
    rows.extend(kpl_rows(trade_date, source_scan))
    rows.extend(three_line_rows(trade_date, source_scan))
    rows.extend(limitup_pullback_rows(trade_date, source_scan))
    rows.extend(hunter_v2_rows(trade_date, source_scan))
    rows.extend(accelerated_evolution_rows(trade_date, source_scan))
    candidates = aggregate_candidates(rows)
    high_conviction_pool = [item for item in candidates if bool(item.get("pool_eligible"))][:MAX_POOL_SIZE]
    source_family_counts: dict[str, int] = {}
    evidence_layer_counts: dict[str, int] = {}
    blocker_counts: dict[str, int] = {}
    for row in rows:
        family = str(row.get("source_family", ""))
        source_family_counts[family] = source_family_counts.get(family, 0) + 1
        layer = str(row.get("evidence_layer", "unknown"))
        evidence_layer_counts[layer] = evidence_layer_counts.get(layer, 0) + 1
        for blocker in row.get("blockers", []):
            key = str(blocker)
            blocker_counts[key] = blocker_counts.get(key, 0) + 1
    eligible_rows = [row for row in rows if str(row.get("evidence_layer")) == "eligible_evidence"]
    blocked_rows = [row for row in rows if str(row.get("evidence_layer")) == "blocked_evidence"]
    support_rows = [row for row in rows if str(row.get("evidence_layer")) == "supporting_context"]
    stale_rows = [row for row in rows if str(row.get("evidence_layer")) == "stale_diagnostic"]
    return {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "max_daily_pool_size": MAX_POOL_SIZE,
        "architecture": {
            "flow": [
                "Signal Producers",
                "Candidate Registry",
                "Conviction Engine",
                "High-Conviction Pool",
                "T+1/T+2 Truth Resolver",
                "Signal Family Scorecard",
            ]
        },
        "data_policy": {
            "tushare_minute": "excluded_from_core_prediction_chain",
            "relay_5min": "confirmation_data_only",
            "data_harbor": "intelligence_review_only",
            "production_push_changed": False,
            "trading_instruction_generated": False,
        },
        "provenance_policy": {
            "core_score_uses_clean_evidence_only": True,
            "blocked_rows_contribute_to_score": False,
            "support_only_rows_contribute_to_score": False,
            "stale_latest_rows_enter_candidate_aggregation": False,
            "forbidden_core_sources": sorted(FORBIDDEN_CORE_SOURCES),
        },
        "summary": {
            "producer_evidence_row_count": len(rows),
            "eligible_evidence_row_count": len(eligible_rows),
            "blocked_evidence_row_count": len(blocked_rows),
            "supporting_context_row_count": len(support_rows),
            "stale_diagnostic_row_count": len(stale_rows),
            "registry_candidate_count": len(candidates),
            "high_conviction_pool_count": len(high_conviction_pool),
            "source_family_counts": dict(sorted(source_family_counts.items())),
            "evidence_layer_counts": dict(sorted(evidence_layer_counts.items())),
            "blocker_counts": dict(sorted(blocker_counts.items())),
            "empty_pool_reason": "no_candidate_met_min_core_family_count_score_and_blocker_gates" if not high_conviction_pool else "",
        },
        "source_scan": source_scan,
        "producer_rows": rows,
        "eligible_evidence_rows": eligible_rows,
        "blocked_evidence_rows": blocked_rows,
        "supporting_context_rows": support_rows,
        "stale_diagnostic_rows": stale_rows,
        "candidates": candidates,
        "high_conviction_pool": high_conviction_pool,
    }


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"high_conviction_candidate_registry_{trade_date}.json"
    latest_path = TRACK_PATH / "high_conviction_candidate_registry_latest.json"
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
