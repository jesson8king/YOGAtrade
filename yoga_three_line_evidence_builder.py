#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build structured evidence packets for the three-line AI adjudication layer."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"

sys.path.insert(0, str(BASE_PATH))

from yoga_runtime import write_task_status
from yoga_three_line_contracts import DEFAULT_TRIGGER_TIME
from yoga_three_line_contracts import SCHEMA_EVIDENCE_VERSION
from yoga_three_line_contracts import VERDICT_NAMESPACE
from yoga_three_line_contracts import artifact_age_sec
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import float_value
from yoga_three_line_contracts import normalize_code
from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import now_iso
from yoga_three_line_contracts import read_json
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


FRESHNESS_SLA_SEC = {
    "auction": 30,
    "kline": 90,
    "sector_inflow": 120,
}
FRESHNESS_EXPIRED_SEC = 600
PHASE_RANK = {
    "LOCK_WATCH": 1,
    "LOCK_FORMING": 2,
    "LOCK_EXECUTION": 3,
    "LOCK_CONFIRMED": 4,
}


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build three-line adjudication evidence packets.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="")
    parser.add_argument("--trigger-time", default=DEFAULT_TRIGGER_TIME)
    parser.add_argument("--mode", choices=("live", "historical"), default="live")
    parser.add_argument("--max-candidates", type=int, default=12)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def path_age(path: Path, generated_at: dt.datetime, mode: str) -> int | None:
    return artifact_age_sec(path, generated_at, mode)


def latest_existing_path(paths: list[Path]) -> Path | None:
    existing = [path for path in paths if path.exists()]
    if not existing:
        return None
    return sorted(existing)[-1]


def read_json_any(path: Path) -> Any:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def line_template() -> dict[str, Any]:
    return {
        "present": False,
        "evidence_path": "",
        "summary": {},
    }


def opening_sources(trade_date: str, generated_at: dt.datetime, mode: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    rows_by_code: dict[str, dict[str, Any]] = {}
    source_files: list[dict[str, Any]] = []
    guard_path = TRACK_PATH / f"opening_manual_advice_guard_{trade_date}.json"
    auction_path = TRACK_PATH / f"opening_manual_advice_auction_{trade_date}.json"
    guard = read_json(guard_path)
    auction = read_json(auction_path)
    if guard:
        source_files.append({"line": "anchor_diffusion", "path": str(guard_path), "age_sec": path_age(guard_path, generated_at, mode)})
    if auction:
        source_files.append({"line": "anchor_diffusion_auction", "path": str(auction_path), "age_sec": path_age(auction_path, generated_at, mode)})

    auction_rows = auction.get("scored", [])
    auction_by_code: dict[str, dict[str, Any]] = {}
    if isinstance(auction_rows, list):
        for row in auction_rows:
            if not isinstance(row, dict):
                continue
            code = normalize_code(row.get("ts_code"))
            if code:
                auction_by_code[code] = row

    guard_rows = guard.get("scored", [])
    if isinstance(guard_rows, list):
        for row in guard_rows:
            if not isinstance(row, dict):
                continue
            code = normalize_code(row.get("ts_code"))
            if not code:
                continue
            auction_row = auction_by_code.get(code, {})
            rows_by_code[code] = {
                "present": True,
                "evidence_path": str(guard_path),
                "role": str(row.get("role", "")),
                "sector": str(row.get("sector", "")),
                "score": float_value(row.get("score")),
                "status": str(row.get("status", "")),
                "manual_advice": str(row.get("manual_advice", "")),
                "entry_close": row.get("entry_close"),
                "latest_time": str(row.get("latest_time", "")),
                "latest_pct_vs_entry_close": row.get("latest_pct_vs_entry_close"),
                "intraday_high_pct_vs_entry_close": row.get("intraday_high_pct_vs_entry_close"),
                "intraday_low_pct_vs_entry_close": row.get("intraday_low_pct_vs_entry_close"),
                "above_entry_close": bool(row.get("above_entry_close")),
                "above_vwap": bool(row.get("above_vwap")),
                "first_reclaim_entry_close_time": str(row.get("first_reclaim_entry_close_time", "")),
                "first_reclaim_vwap_time": str(row.get("first_reclaim_vwap_time", "")),
                "failure_conditions": row.get("failure_conditions", []),
                "auction_context": row.get("auction_context") if isinstance(row.get("auction_context"), dict) else auction_row,
            }

    for code, row in auction_by_code.items():
        if code in rows_by_code:
            continue
        rows_by_code[code] = {
            "present": bool(row.get("opening_watch_qualified")),
            "evidence_path": str(auction_path),
            "role": str(row.get("role", "")),
            "sector": str(row.get("sector", "")),
            "score": float_value(row.get("auction_score")),
            "status": "AUCTION_ONLY",
            "manual_advice": str(row.get("manual_advice", "")),
            "entry_close": row.get("entry_price"),
            "latest_time": "",
            "latest_pct_vs_entry_close": None,
            "intraday_high_pct_vs_entry_close": None,
            "intraday_low_pct_vs_entry_close": None,
            "above_entry_close": False,
            "above_vwap": False,
            "first_reclaim_entry_close_time": "",
            "first_reclaim_vwap_time": "",
            "failure_conditions": row.get("failure_conditions", []),
            "auction_context": row,
        }
    return rows_by_code, source_files


def kpl_sources(trade_date: str, generated_at: dt.datetime, mode: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    rows_by_code: dict[str, dict[str, Any]] = {}
    source_files: list[dict[str, Any]] = []
    paths = sorted(TRACK_PATH.glob(f"kpl_lock_king_live_guard_{trade_date}_*.json"))
    if not paths:
        fallback = TRACK_PATH / f"kpl_lock_king_live_guard_{trade_date}.json"
        if fallback.exists():
            paths = [fallback]
    for path in paths:
        payload = read_json(path)
        if not payload:
            continue
        phase = str(payload.get("phase", ""))
        source_files.append({"line": "kpl_lock_king", "path": str(path), "age_sec": path_age(path, generated_at, mode), "phase": phase})
        candidates = payload.get("candidates", [])
        if not isinstance(candidates, list):
            continue
        for row in candidates:
            if not isinstance(row, dict):
                continue
            code = normalize_code(row.get("code") or row.get("ts_code"))
            if not code:
                continue
            previous = rows_by_code.get(code, {})
            previous_phase = str(previous.get("phase", ""))
            if PHASE_RANK.get(phase, 0) < PHASE_RANK.get(previous_phase, 0):
                continue
            metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
            rows_by_code[code] = {
                "present": True,
                "evidence_path": str(path),
                "phase": phase,
                "name": str(row.get("name", "")),
                "source_sector": str(row.get("source_sector", "")),
                "preferred_role": str(row.get("preferred_role", "")),
                "candidate_source": str(row.get("candidate_source", "")),
                "auction_score": row.get("auction_score"),
                "auction_positive": bool(row.get("auction_positive")),
                "minute_locked": bool(row.get("minute_locked")),
                "minute_metrics": metrics,
                "phase_rank": PHASE_RANK.get(phase, 0),
            }
    return rows_by_code, source_files


def catalyst_sources(trade_date: str, generated_at: dt.datetime, mode: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    rows_by_code: dict[str, dict[str, Any]] = {}
    source_files: list[dict[str, Any]] = []
    shadow_path = TRACK_PATH / f"catalyst_hunter_shadow_{trade_date}.json"
    raw_path = TRACK_PATH / f"catalyst_hunter_{trade_date}.json"
    shadow = read_json(shadow_path)
    raw = read_json(raw_path)
    if shadow:
        source_files.append({"line": "catalyst_hunter_shadow", "path": str(shadow_path), "age_sec": path_age(shadow_path, generated_at, mode)})
    if raw:
        source_files.append({"line": "catalyst_hunter", "path": str(raw_path), "age_sec": path_age(raw_path, generated_at, mode)})

    raw_candidates = raw.get("candidates", [])
    if isinstance(raw_candidates, list):
        for row in raw_candidates:
            if not isinstance(row, dict):
                continue
            code = normalize_code(row.get("ts_code") or row.get("code"))
            if not code:
                continue
            rows_by_code[code] = {
                "present": True,
                "evidence_path": str(raw_path),
                "shadow_status": "raw_candidate",
                "name": str(row.get("name", "")),
                "sector": str(row.get("sector", "")),
                "industry": str(row.get("industry", "")),
                "metrics": {},
                "reasons": ["raw_catalyst_hunter_candidate"],
                "blocks": [],
            }

    for bucket in ("filtered_candidates", "candidates"):
        rows = shadow.get(bucket, [])
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = normalize_code(row.get("ts_code") or row.get("code"))
            if not code:
                continue
            rows_by_code[code] = {
                "present": bucket == "candidates",
                "evidence_path": str(shadow_path),
                "shadow_status": str(row.get("shadow_status", "")),
                "name": str(row.get("name", "")),
                "sector": str(row.get("sector", "")),
                "industry": str(row.get("industry", "")),
                "metrics": row.get("metrics") if isinstance(row.get("metrics"), dict) else {},
                "reasons": row.get("reasons", []),
                "blocks": row.get("blocks", []),
                "rule_source": str(row.get("rule_source", "")),
            }
    return rows_by_code, source_files


def kpl_historical_analogs() -> dict[str, Any]:
    payload = read_json(KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json")
    rows = payload.get("rows", [])
    if not isinstance(rows, list) or not rows:
        return {"source": "kpl_lock_king_execution_ledger", "k": 0}
    ready_rows = [row for row in rows if isinstance(row, dict)]
    hit_rows = [
        row for row in ready_rows
        if float_value(((row.get("target_day_outcome") or {}).get("high_pct"))) >= 3.0
    ]
    stop_rows = [
        row for row in ready_rows
        if bool((row.get("target_day_outcome") or {}).get("stop_2pct"))
    ]
    minute_lock_rows = [
        row for row in ready_rows
        if bool((row.get("strength_gate") or {}).get("minute_lock_confirmed"))
    ]
    return {
        "source": "kpl_lock_king_execution_ledger",
        "k": len(ready_rows),
        "hit_rate_t1": round(len(hit_rows) / len(ready_rows), 4),
        "hit_rate_t1t2": round(len(hit_rows) / len(ready_rows), 4),
        "stop_2pct_rate": round(len(stop_rows) / len(ready_rows), 4),
        "minute_lock_rate": round(len(minute_lock_rows) / len(ready_rows), 4),
        "selection_induced_caveat": True,
    }


def catalyst_historical_analogs() -> dict[str, Any]:
    payload = read_json(TRACK_PATH / "catalyst_t1t2_replay_latest.json")
    summary = payload.get("summary", {})
    if not isinstance(summary, dict):
        return {"source": "catalyst_t1t2_replay", "k": 0}
    selected = summary.get("activity_pullback_shadow") or summary.get("all_catalyst_hunter") or {}
    if not isinstance(selected, dict):
        return {"source": "catalyst_t1t2_replay", "k": 0}
    return {
        "source": "catalyst_t1t2_replay",
        "k": int(float_value(selected.get("ready_count") or selected.get("total_count"))),
        "hit_rate_t1": float_value(selected.get("hit_3pct_t1_rate")),
        "hit_rate_t1t2": float_value(selected.get("hit_3pct_t2_rate")),
        "stop_2pct_rate": float_value(selected.get("stop_2pct_t2_rate")),
        "selection_induced_caveat": True,
    }


def anchor_historical_analogs() -> dict[str, Any]:
    payload = read_json_any(TRACK_PATH / "accelerated_evolution_dashboard_latest.json")
    windows = payload if isinstance(payload, list) else payload.get("windows", [])
    if not isinstance(windows, list) or not windows:
        return {"source": "accelerated_evolution_dashboard", "k": 0}
    window = windows[0] if isinstance(windows[0], dict) else {}
    summary = window.get("summary", {}) if isinstance(window, dict) else {}
    if not isinstance(summary, dict):
        return {"source": "accelerated_evolution_dashboard", "k": 0}
    return {
        "source": "accelerated_evolution_dashboard",
        "k": int(float_value(summary.get("evaluated_count"))),
        "hit_rate_t1": float_value(summary.get("hit_3pct_rate")),
        "hit_rate_t1t2": float_value(summary.get("hit_3pct_rate")),
        "stop_2pct_rate": float_value(summary.get("stop_2pct_rate")),
        "selection_induced_caveat": True,
    }


def combine_historical_analogs(source_lines: dict[str, Any], independent_count: int) -> dict[str, Any]:
    breakdown: list[dict[str, Any]] = []
    if bool(source_lines["anchor_diffusion"]["present"]):
        breakdown.append(anchor_historical_analogs())
    if bool(source_lines["kpl_lock_king"]["present"]):
        breakdown.append(kpl_historical_analogs())
    if bool(source_lines["catalyst_hunter"]["present"]):
        breakdown.append(catalyst_historical_analogs())
    valid = [row for row in breakdown if int(float_value(row.get("k"))) > 0]
    if not valid:
        return {"k": 0, "hit_rate_t1": 0.0, "hit_rate_t1t2": 0.0, "stop_2pct_rate": 1.0, "source_breakdown": breakdown, "selection_induced_caveat": True}
    selected = valid[: max(1, independent_count)]
    return {
        "k": sum(int(float_value(row.get("k"))) for row in selected),
        "hit_rate_t1": round(sum(float_value(row.get("hit_rate_t1")) for row in selected) / len(selected), 4),
        "hit_rate_t1t2": round(sum(float_value(row.get("hit_rate_t1t2")) for row in selected) / len(selected), 4),
        "stop_2pct_rate": round(sum(float_value(row.get("stop_2pct_rate")) for row in selected) / len(selected), 4),
        "source_breakdown": breakdown,
        "selection_induced_caveat": True,
    }


def cross_line_overlap(source_lines: dict[str, dict[str, Any]]) -> dict[str, Any]:
    present = [name for name, row in source_lines.items() if bool(row.get("present"))]
    highly_correlated_pairs: list[list[str]] = []
    independent_count = len(present)
    if "anchor_diffusion" in present and "kpl_lock_king" in present:
        highly_correlated_pairs.append(["anchor_diffusion", "kpl_lock_king"])
        independent_count -= 1
    return {
        "overlap_count": len(present),
        "present_lines": present,
        "independent_evidence_count": max(0, independent_count),
        "highly_correlated_pairs": highly_correlated_pairs,
    }


def build_invalidation_predicates(code: str, source_lines: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    anchor_code = code
    anchor = source_lines.get("anchor_diffusion", {})
    if isinstance(anchor.get("auction_context"), dict):
        anchor_code = normalize_code(anchor["auction_context"].get("ts_code") or anchor["auction_context"].get("code")) or code
    return [
        {"type": "vwap_break", "window": "09:31-09:45", "consecutive_bars": 2},
        {"type": "sector_inflow_flip", "threshold": 0},
        {"type": "anchor_lose_limit", "anchor_code": anchor_code, "window": "09:30-09:45"},
        {"type": "observe_close_break", "code": code, "consecutive_bars": 1},
    ]


def data_freshness(source_files: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    if mode == "historical":
        return {
            "mode": mode,
            "auction_age_sec": 0,
            "kline_age_sec": 0,
            "sector_inflow_age_sec": 0,
            "all_within_sla": bool(source_files),
            "freshness_grade": "fresh" if source_files else "missing",
            "max_age_sec": 0 if source_files else None,
            "expired_after_sec": FRESHNESS_EXPIRED_SEC,
            "source_files": source_files,
        }
    ages = [item.get("age_sec") for item in source_files if item.get("age_sec") is not None]
    max_age = max([int(age) for age in ages], default=None)
    all_within = bool(ages) and max_age is not None and max_age <= max(FRESHNESS_SLA_SEC.values())
    if not ages or max_age is None:
        freshness_grade = "missing"
    elif all_within:
        freshness_grade = "fresh"
    elif max_age <= FRESHNESS_EXPIRED_SEC:
        freshness_grade = "stale"
    else:
        freshness_grade = "expired"
    return {
        "mode": mode,
        "auction_age_sec": max_age,
        "kline_age_sec": max_age,
        "sector_inflow_age_sec": max_age,
        "all_within_sla": all_within,
        "freshness_grade": freshness_grade,
        "max_age_sec": max_age,
        "expired_after_sec": FRESHNESS_EXPIRED_SEC,
        "source_files": source_files,
    }


def evidence_for_code(
    code: str,
    name: str,
    trade_date: str,
    trigger_ts: str,
    mode: str,
    generated_at: dt.datetime,
    line_maps: dict[str, dict[str, dict[str, Any]]],
    source_files: list[dict[str, Any]],
) -> dict[str, Any]:
    source_lines = {
        "anchor_diffusion": {**line_template(), **line_maps["anchor_diffusion"].get(code, {})},
        "kpl_lock_king": {**line_template(), **line_maps["kpl_lock_king"].get(code, {})},
        "catalyst_hunter": {**line_template(), **line_maps["catalyst_hunter"].get(code, {})},
    }
    overlap = cross_line_overlap(source_lines)
    analogs = combine_historical_analogs(source_lines, int(overlap["independent_evidence_count"]))
    anchor = source_lines["anchor_diffusion"]
    kpl = source_lines["kpl_lock_king"]
    metrics = kpl.get("minute_metrics") if isinstance(kpl.get("minute_metrics"), dict) else {}
    auction_context = anchor.get("auction_context") if isinstance(anchor.get("auction_context"), dict) else {}
    below_vwap = bool(anchor.get("present")) and not bool(anchor.get("above_vwap")) and str(anchor.get("status", "")) == "READY"
    execution_gap = []
    if bool(kpl.get("minute_locked")):
        execution_gap = ["limit_order_amount", "queue_position", "cancel_rate", "order_book_depth", "intraday_open_close_cycle_count", "actual_order_fill"]
    return {
        "schema_version": SCHEMA_EVIDENCE_VERSION,
        "verdict_namespace": VERDICT_NAMESPACE,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "code": code,
        "ts_code": normalize_ts_code(code),
        "name": name,
        "trade_date": trade_date,
        "trigger_ts": trigger_ts,
        "mode": mode,
        "source_lines": source_lines,
        "cross_line_overlap": overlap,
        "auction_evidence": {
            "auction_score": auction_context.get("auction_score") or kpl.get("auction_score"),
            "auction_pct": auction_context.get("auction_pct"),
            "auction_positive": bool(kpl.get("auction_positive")),
            "auction_payload_day_status": auction_context.get("auction_payload_day_status", "unknown"),
        },
        "minute_evidence": {
            "window": "09:31-09:45",
            "min_pct": metrics.get("min_0931_0945_pct") or anchor.get("intraday_low_pct_vs_entry_close"),
            "max_pct": metrics.get("max_0931_0945_pct") or anchor.get("intraday_high_pct_vs_entry_close"),
            "close_0945_pct": metrics.get("close_0945_pct"),
            "avg_support_ratio": metrics.get("avg_support_ratio"),
            "latest_pct_vs_entry_close": anchor.get("latest_pct_vs_entry_close"),
        },
        "vwap_state": {
            "above_vwap": bool(anchor.get("above_vwap")),
            "vwap_break_consecutive_bars": 2 if below_vwap else 0,
            "below_vwap_count": 1 if below_vwap else 0,
        },
        "sector_evidence": {
            "sector": anchor.get("sector") or kpl.get("source_sector") or source_lines["catalyst_hunter"].get("sector"),
            "inflow_direction": "unknown",
            "inflow_strength_quantile": None,
            "anchor_diffusion_relative_strength": None,
        },
        "catalyst_evidence": {
            "shadow_status": source_lines["catalyst_hunter"].get("shadow_status", ""),
            "matched_keyword": None,
            "news_score": None,
            "reasons": source_lines["catalyst_hunter"].get("reasons", []),
        },
        "historical_analogs": analogs,
        "execution_difficulty": {
            "label": "one_word_queue" if bool(kpl.get("minute_locked")) else "unknown",
            "fill_probability_proxy": "experimental_unverified",
            "inference_allowed": False,
            "outstanding_execution_evidence_gap": execution_gap,
        },
        "invalidation_predicates": build_invalidation_predicates(code, source_lines),
        "data_freshness": data_freshness(source_files, mode),
        "ai_input_allowed": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "promotion_gate_ready": False,
    }


def candidate_name(code: str, line_maps: dict[str, dict[str, dict[str, Any]]]) -> str:
    for line_name in ("anchor_diffusion", "kpl_lock_king", "catalyst_hunter"):
        row = line_maps[line_name].get(code, {})
        name = str(row.get("name", ""))
        if name:
            return name
    return ""


def build_payload(trade_date: str, trigger_time: str, mode: str, max_candidates: int) -> dict[str, Any]:
    generated_at = dt.datetime.now()
    trigger_ts = f"{trade_date}T{trigger_time.replace(':', '')}"
    opening_map, opening_files = opening_sources(trade_date, generated_at, mode)
    kpl_map, kpl_files = kpl_sources(trade_date, generated_at, mode)
    catalyst_map, catalyst_files = catalyst_sources(trade_date, generated_at, mode)
    line_maps = {
        "anchor_diffusion": opening_map,
        "kpl_lock_king": kpl_map,
        "catalyst_hunter": catalyst_map,
    }
    all_codes = sorted(set(opening_map) | set(kpl_map) | set(catalyst_map))
    ranked_codes = sorted(
        all_codes,
        key=lambda code: (
            int(bool(opening_map.get(code, {}).get("present")))
            + int(bool(kpl_map.get(code, {}).get("present")))
            + int(bool(catalyst_map.get(code, {}).get("present"))),
            float_value(opening_map.get(code, {}).get("score")) + float_value(kpl_map.get(code, {}).get("auction_score")),
        ),
        reverse=True,
    )[:max_candidates]
    source_files = opening_files + kpl_files + catalyst_files
    evidences = [
        evidence_for_code(
            code,
            candidate_name(code, line_maps),
            trade_date,
            trigger_ts,
            mode,
            generated_at,
            line_maps,
            source_files,
        )
        for code in ranked_codes
    ]
    return {
        "schema_version": SCHEMA_EVIDENCE_VERSION,
        "verdict_namespace": VERDICT_NAMESPACE,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "trigger_time": trigger_time,
        "mode": mode,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "promotion_gate_ready": False,
        "summary": {
            "candidate_count": len(evidences),
            "anchor_diffusion_count": sum(1 for row in evidences if row["source_lines"]["anchor_diffusion"]["present"]),
            "kpl_lock_king_count": sum(1 for row in evidences if row["source_lines"]["kpl_lock_king"]["present"]),
            "catalyst_hunter_count": sum(1 for row in evidences if row["source_lines"]["catalyst_hunter"]["present"]),
            "all_source_file_count": len(source_files),
        },
        "evidences": evidences,
        "notes": [
            "Evidence builder is read-only and does not call an LLM.",
            "This packet is the only allowed input to three-line AI adjudication.",
            "No BUY, AUTO_PASS, AI Gate action, broker action, or automated trading path is connected.",
        ],
    }


def write_payload(payload: dict[str, Any]) -> None:
    trade_date = str(payload["trade_date"])
    trigger_time = str(payload["trigger_time"]).replace(":", "")
    base_dir = TRACK_PATH / "three_line_evidence" / trade_date
    for evidence in payload.get("evidences", []):
        if not isinstance(evidence, dict):
            continue
        code = str(evidence.get("code", ""))
        if not code:
            continue
        write_json(base_dir / f"{code}_{trigger_time}.json", evidence)
    latest_path = TRACK_PATH / "three_line_evidence_latest.json"
    dated_path = TRACK_PATH / f"three_line_evidence_{trade_date}_{trigger_time}.json"
    jsonl_path = TRACK_PATH / f"three_line_evidence_{trade_date}.jsonl"
    write_json(latest_path, payload)
    write_json(dated_path, payload)
    append_jsonl(jsonl_path, payload)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = str(args.date or today_key())
    payload = build_payload(trade_date, str(args.trigger_time), str(args.mode), int(args.max_candidates))
    if bool(args.write):
        write_payload(payload)
    write_task_status("success", "three_line_evidence_built", summary=payload["summary"])
    print(json.dumps({"summary": payload["summary"], "trade_date": trade_date}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
