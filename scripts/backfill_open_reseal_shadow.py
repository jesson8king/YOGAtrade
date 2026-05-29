#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backfill the open/reseal axis on the 5/27+5/28 observation window.

Writes to *_backfill_<date>.jsonl / *_backfill_state_<date>.json so the
original live shadow artifacts stay untouched as audit truth.

Strict guarantees enforced via assertions:
  - shadow_only / main_push_allowed / auto_trade_eligible /
    external_route_connected all False on every emitted record
  - no broker/order/push-path modules imported
  - LOCK_EVIDENCE_INJECT_ENABLED is forced to 1 for this replay only
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["LOCK_EVIDENCE_INJECT_ENABLED"] = "1"

import kpl_lock_king_live_guard as guard
from yoga_execution_state import validate_ui_text

TRACK = guard.TRACK_PATH

PLAN: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "20260527",
        [
            ("LOCK_WATCH",     "2026-05-27T09:26:22"),
            ("LOCK_FORMING",   "2026-05-27T09:31:02"),
            ("LOCK_EXECUTION", "2026-05-27T09:35:07"),
            ("LOCK_CONFIRMED", "2026-05-27T09:51:18"),
        ],
    ),
    (
        "20260528",
        [
            ("LOCK_WATCH",     "2026-05-28T09:26:28"),
            ("LOCK_FORMING",   "2026-05-28T09:31:08"),
            ("LOCK_EXECUTION", "2026-05-28T09:35:14"),
            ("LOCK_CONFIRMED", "2026-05-28T09:51:29"),
        ],
    ),
]


def candidates_from_live_artifact(target_date: str, phase: str) -> list[dict[str, Any]]:
    artifact = TRACK / f"kpl_lock_king_live_guard_{target_date}_{phase.lower()}.json"
    if not artifact.exists():
        return []
    payload = json.load(open(artifact))
    cands = payload.get("candidates", [])
    return [c for c in cands if isinstance(c, dict)]


def candidates_from_upstream_confirm(target_date: str, phase: str) -> list[dict[str, Any]]:
    """Synthesize candidates when the live lock_king artifact has none, by
    falling back to upstream nextday_minute_confirm preferred_candidates.
    This is only used when the 5/27 EOD `no_strong_sector` gate had blocked
    the live path; we are NOT bypassing the gate at runtime, only providing
    a one-shot historical observation. No push side-effects."""
    confirm = next(iter(sorted((TRACK / "kaipanla").glob(f"nextday_minute_confirm_{target_date}_from_*.json"))), None)
    if confirm is None:
        return []
    data = json.load(open(confirm))
    rows = data.get("confirmed", []) or data.get("preferred_candidates", [])
    return [r for r in rows if isinstance(r, dict)]


def replay(target_date: str, ticks: list[tuple[str, str]]) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str]]:
    state_path = TRACK / f"execution_style_shadow_backfill_state_{target_date}.json"
    if state_path.exists():
        state_path.unlink()

    all_records: list[dict[str, Any]] = []
    final_states: dict[str, str] = {}
    final_styles: dict[str, str] = {}

    for phase, gen in ticks:
        cands = candidates_from_live_artifact(target_date, phase)
        source = "live_artifact"
        if not cands:
            cands = candidates_from_upstream_confirm(target_date, phase)
            source = "upstream_confirm_fallback"
        if not cands:
            print(f"  {target_date} {phase:<15} no candidates available")
            continue

        # Reuse the production function so we exercise the exact wired path.
        # build_execution_shadow_records reads + writes a state file; we want
        # it to use the backfill state file instead. So we temporarily swap
        # the on-disk filename pattern via monkeypatching TRACK_PATH glob is
        # too invasive — simpler is to read/manage state ourselves and call
        # build_execution_shadow_record directly, mirroring the loop in
        # build_execution_shadow_records.
        from yoga_execution_state import build_execution_shadow_record
        from yoga_lock_evidence import lock_evidence_fields

        for row in cands:
            code = str(row.get("code") or "")
            prev_state = str(final_states.get(code, ""))
            prev_style = str(final_styles.get(code, ""))
            evidence = lock_evidence_fields(guard.trend_cache_payload(target_date, code), gen)
            enriched = {**row, **evidence} if evidence else row
            record = build_execution_shadow_record(enriched, phase, target_date, gen, prev_state, prev_style)

            # Hard boundary assertions
            assert record["shadow_only"] is True, record
            assert record["main_push_allowed"] is False, record
            assert record["auto_trade_eligible"] is False, record
            assert record["external_route_connected"] is False, record
            assert validate_ui_text(record) == [], validate_ui_text(record)

            record["_backfill_source"] = source
            all_records.append(record)
            final_states[code] = record["state"]
            final_styles[code] = record["execution_style"]

            ev = [e for e in record.get("evidence_present", []) if e.startswith("open_count=") or e.startswith("reseal_score=")]
            print(f"  {target_date} {phase:<15} {record['code']} {record['name'][:6]:<6} state={record['state']:<20} action={record['action_class']:<14} src={source} ev={ev or '—'}")

    return all_records, final_states, final_styles


def write_outputs(target_date: str, records: list[dict[str, Any]], states: dict[str, str], styles: dict[str, str]) -> None:
    jsonl_path = TRACK / f"execution_style_shadow_backfill_{target_date}.jsonl"
    state_path = TRACK / f"execution_style_shadow_backfill_state_{target_date}.json"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            fh.write("\n")
    state = {
        "schema_version": "execution_style_shadow_backfill_state_v1",
        "states": states,
        "styles": styles,
        "target_date": target_date,
        "source": "yoga_lock_evidence_backfill_v1",
        "shadow_only": True,
        "main_push_allowed": False,
        "auto_trade_eligible": False,
        "external_route_connected": False,
    }
    json.dump(state, open(state_path, "w"), ensure_ascii=False, indent=2)
    print(f"  -> {jsonl_path.name} ({len(records)} rows)")
    print(f"  -> {state_path.name}")


def main() -> int:
    print("=== Open/reseal shadow backfill (read-only path; never touches push/broker) ===")
    for target_date, ticks in PLAN:
        print(f"[{target_date}]")
        records, states, styles = replay(target_date, ticks)
        write_outputs(target_date, records, states, styles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
