#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Point-in-time style replay for strict Confluence.

This script is intentionally isolated from production confluence artifacts:
it reads historical track inputs and writes only under track/confluence_pit_replay.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Sequence, Set

from yoga_confluence import (
    MAX_ACTIVE_CANDIDATES,
    MAX_RESEARCH_CANDIDATES,
    MIN_ACTIVE_RIVER_COUNT,
    _active_reject_reasons,
    _check_hot_sector_match,
    build_audit_summary,
    load_river1_patterns,
    load_river2_shadow,
    load_river3_pipeline,
)
from yoga_confluence_audit import (
    collect_pipeline_top_for_date,
    confluence_vs_pipeline,
    load_daily_history,
    replay_item,
    summarize_group,
)
from yoga_weight_provider import WeightResolution


BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
OUT_DIR = os.path.join(TRACK_PATH, "confluence_pit_replay")
SELECTION_MODE = "strict_multi_river_no_fallback"


class NeutralWeightProvider:
    """Use neutral weights to avoid leaking current trained weights into replay."""

    def get(self, strategy_id: str) -> WeightResolution:
        return WeightResolution(
            value=1.0,
            source="static_neutral",
            confidence=0.7,
            raw_evolution=1.0,
            raw_fallback=1.0,
            blend_ratio=0.0,
            reason=f"{strategy_id} neutral PIT replay weight",
        )


def _date_from_name(path: str) -> str:
    match = re.search(r"(\d{8})", os.path.basename(path))
    return match.group(1) if match else ""


def _dates_for(pattern: str) -> Set[str]:
    return {date for date in (_date_from_name(path) for path in glob.glob(os.path.join(TRACK_PATH, pattern))) if date}


def available_replay_dates() -> List[str]:
    pattern_dates = _dates_for("pattern_candidates_*.json")
    pipeline_dates = _dates_for("pipeline_report_*.json")
    daily_dates = _dates_for(os.path.join("daily_cache", "daily_*.pkl"))
    return sorted(pattern_dates & pipeline_dates & daily_dates)


def _load_hot_sectors_for_date(date: str) -> Set[str]:
    path = os.path.join(TRACK_PATH, f"sector_rotation_{date}.json")
    if not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as file_obj:
            data = json.load(file_obj)
    except (OSError, json.JSONDecodeError):
        return set()
    sectors: Set[str] = set()
    for item in data.get("hot_sectors", [])[:5]:
        if isinstance(item, dict) and item.get("name"):
            sectors.add(str(item["name"]))
        elif isinstance(item, str):
            sectors.add(item)
    return sectors


def build_replay_payload(date: str) -> Dict[str, Any]:
    wp = NeutralWeightProvider()
    r1 = load_river1_patterns(date)
    r2 = load_river2_shadow(date)
    r3 = load_river3_pipeline(date)
    hot_sectors = _load_hot_sectors_for_date(date)
    all_codes = set(r1) | set(r2) | set(r3)

    scored: List[Dict[str, Any]] = []
    for code in all_codes:
        if code.startswith(("688", "8", "4")):
            continue

        rivers: List[str] = []
        components: List[Dict[str, Any]] = []
        adjustments: List[str] = []
        details: Dict[str, Any] = {}
        static_base_score = 0.0
        dynamic_base_score = 0.0

        if code in r1:
            rivers.append("pattern_scan")
            ps = r1[code]["pattern_score"]
            raw_score = min(40, ps / 10)
            if "缩量回踩均线" in r1[code].get("matched_patterns", []):
                raw_score += 10
                adjustments.append("+10 champion_pattern")
            w_top = wp.get("pattern_scanner")
            pats = r1[code].get("matched_patterns", [])
            subtype = pats[0] if pats else "default"
            w_sub = wp.get(f"pattern.{subtype}")
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib
            components.append(
                {
                    "river": "pattern",
                    "subtype": subtype,
                    "raw_score": raw_score,
                    "weight_top": w_top.value,
                    "weight_sub": w_sub.value,
                    "weight_top_source": w_top.source,
                    "weight_sub_source": w_sub.source,
                    "contribution": contrib,
                    "note": w_sub.reason,
                }
            )
            details["pattern"] = r1[code]

        if code in r2:
            rivers.append("shadow_trade")
            seat_score = r2[code].get("seat_score", 0)
            raw_score = min(40, seat_score)
            seats = r2[code].get("seats", [])
            if any(s.get("tier") == "S" for s in seats):
                raw_score += 15
                adjustments.append("+15 S_seat")
            w_top = wp.get("shadow_trade")
            subtype = "dark_inflow"
            w_sub = wp.get(f"shadow.{subtype}")
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib
            components.append(
                {
                    "river": "shadow",
                    "subtype": subtype,
                    "raw_score": raw_score,
                    "weight_top": w_top.value,
                    "weight_sub": w_sub.value,
                    "weight_top_source": w_top.source,
                    "weight_sub_source": w_sub.source,
                    "contribution": contrib,
                    "note": w_sub.reason,
                }
            )
            details["shadow"] = r2[code]

        if code in r3:
            rivers.append("pipeline")
            inst = r3[code].get("inst_score", 0)
            factor = r3[code].get("factor_score", 0)
            raw_score = min(30, inst / 3) + min(15, factor / 3)
            if inst >= 60:
                raw_score += 10
                adjustments.append(f"+10 pipeline_inst={inst:.0f}")
            w_top = wp.get("pipeline")
            source_strategy = r3[code].get("source_strategy", "")
            w_sub = wp.get(source_strategy) if source_strategy else wp.get("pipeline.default")
            contrib = raw_score * w_top.value * w_sub.value
            static_base_score += raw_score
            dynamic_base_score += contrib
            components.append(
                {
                    "river": "pipeline",
                    "subtype": source_strategy or "default",
                    "raw_score": raw_score,
                    "weight_top": w_top.value,
                    "weight_sub": w_sub.value,
                    "weight_top_source": w_top.source,
                    "weight_sub_source": w_sub.source,
                    "contribution": contrib,
                    "note": w_sub.reason,
                }
            )
            details["pipeline"] = r3[code]

        river_count = len(rivers)
        resonance_bonus_x = 1 + (river_count - 1) * 0.25 if river_count >= 2 else 1.0
        if river_count >= 2:
            adjustments.append(f"x{resonance_bonus_x} {river_count}_river")

        name = r1.get(code, {}).get("name") or r2.get(code, {}).get("name") or r3.get(code, {}).get("name") or code
        sector_bonus = 8 if _check_hot_sector_match(code, name, hot_sectors, details) else 0
        if sector_bonus:
            adjustments.append("+8 hot_sector")

        static_final_score = static_base_score + ((river_count - 1) * 25 if river_count >= 2 else 0) + sector_bonus
        dynamic_base = dynamic_base_score * resonance_bonus_x
        final_score = dynamic_base + sector_bonus
        weight_audit = build_audit_summary(components)
        delta = final_score - static_final_score

        scored.append(
            {
                "ts_code": code,
                "name": name,
                "rivers": rivers,
                "river_count": river_count,
                "final_score": round(final_score, 1),
                "static_score": round(static_final_score, 1),
                "base_score": round(dynamic_base_score, 1),
                "resonance_bonus_x": resonance_bonus_x,
                "components": components,
                "weight_audit": weight_audit,
                "vs_static": {
                    "static_score": round(static_final_score, 1),
                    "delta": round(delta, 1),
                    "delta_pct": round(delta / static_final_score * 100, 1) if static_final_score > 0 else 0.0,
                },
                "adjustments": adjustments,
                "details": details,
                "schema_version": "confluence_pit_replay_v1",
            }
        )

    scored.sort(key=lambda item: (-item["river_count"], -item["final_score"]))
    active_candidates: List[Dict[str, Any]] = []
    research_candidates: List[Dict[str, Any]] = []
    blocked_summary: Dict[str, int] = {}
    for item in scored:
        reject_reasons = _active_reject_reasons(item)
        item["eligibility"] = {"active": not reject_reasons, "reject_reasons": reject_reasons}
        if reject_reasons:
            for reason in reject_reasons:
                blocked_summary[reason] = blocked_summary.get(reason, 0) + 1
            research_candidates.append(item)
        else:
            active_candidates.append(item)

    top = active_candidates[:MAX_ACTIVE_CANDIDATES]
    return {
        "date": date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "selection_mode": SELECTION_MODE,
        "replay_mode": "pit_neutral_no_current_weights_no_current_concepts",
        "active_policy": {
            "min_river_count": MIN_ACTIVE_RIVER_COUNT,
            "allow_fallback_weight": False,
            "max_candidates": MAX_ACTIVE_CANDIDATES,
        },
        "rivers": {
            "pattern_scan": len(r1),
            "shadow_trade": len(r2),
            "brain_pipeline": len(r3),
        },
        "hot_sectors": sorted(hot_sectors),
        "total_merged": len(all_codes),
        "candidates": top,
        "research_candidates": research_candidates[:MAX_RESEARCH_CANDIDATES],
        "blocked_summary": blocked_summary,
        "active_count": len(top),
        "research_count": len(research_candidates),
        "all_scored_count": len(scored),
    }


def evaluate_payloads(payloads: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    daily = load_daily_history()
    rows: List[Dict[str, Any]] = []
    day_reports: List[Dict[str, Any]] = []
    for payload in payloads:
        date = str(payload["date"])
        candidates = [item for item in payload.get("candidates", []) if isinstance(item, dict)]
        confluence_rows = []
        for item in candidates:
            replay = replay_item(item, date, daily, "strict_pit_confluence_candidate")
            replay["source_file"] = f"confluence_pit_{date}.json"
            replay["selection_mode"] = SELECTION_MODE
            rows.append(replay)
            confluence_rows.append(replay)
        confluence_codes = {str(row.get("code", "")) for row in confluence_rows}
        control_rows = collect_pipeline_top_for_date(date, daily, confluence_codes)
        for row in control_rows:
            row["source_file"] = f"confluence_pit_{date}.json"
            row["selection_mode"] = SELECTION_MODE
            rows.append(row)
        day_reports.append(
            {
                "date": date,
                "active_count": len(candidates),
                "research_count": int(payload.get("research_count", 0) or 0),
                "control_count": len(control_rows),
                "blocked_summary": payload.get("blocked_summary", {}),
            }
        )

    confluence_rows = [row for row in rows if row.get("bucket") == "strict_pit_confluence_candidate"]
    control_rows = [row for row in rows if row.get("bucket") == "pipeline_top_excluding_confluence"]
    comparison_rows = []
    for row in rows:
        if row.get("bucket") == "strict_pit_confluence_candidate":
            comparison_rows.append({**row, "bucket": "confluence_candidate"})
        else:
            comparison_rows.append(row)
    return {
        "day_reports": day_reports,
        "summary": {
            "strict_pit_confluence_candidates": summarize_group("strict_pit_confluence_candidates", confluence_rows),
            "pipeline_top_excluding_confluence": summarize_group("pipeline_top_excluding_confluence", control_rows),
            "strict_pit_confluence_vs_pipeline": confluence_vs_pipeline(comparison_rows),
        },
    }


def write_json(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2, default=str)


def parse_dates(raw_dates: Sequence[str]) -> List[str]:
    if raw_dates:
        return sorted(set(raw_dates))
    return available_replay_dates()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Strict Confluence point-in-time style replay")
    parser.add_argument("--date", action="append", default=[], help="Replay one YYYYMMDD date; repeatable")
    parser.add_argument("--no-write", action="store_true", help="Do not write replay JSON artifacts")
    args = parser.parse_args(argv)

    dates = parse_dates(args.date)
    payloads = [build_replay_payload(date) for date in dates]
    evaluation = evaluate_payloads(payloads)
    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "replay_mode": "pit_neutral_no_current_weights_no_current_concepts",
        "date_count": len(dates),
        "dates": dates,
        "total_active": sum(int(payload.get("active_count", 0) or 0) for payload in payloads),
        "total_research": sum(int(payload.get("research_count", 0) or 0) for payload in payloads),
        **evaluation,
    }
    if not args.no_write:
        for payload in payloads:
            write_json(os.path.join(OUT_DIR, f"confluence_pit_{payload['date']}.json"), payload)
        write_json(os.path.join(OUT_DIR, "confluence_pit_summary.json"), summary)
        summary["output_dir"] = OUT_DIR
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
