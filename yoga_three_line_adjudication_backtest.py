#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the promotion-gate report for the three-line AI adjudication layer."""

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
OUTPUT_PATH = BASE_PATH / "output"

sys.path.insert(0, str(BASE_PATH))

from yoga_runtime import write_task_status
from yoga_three_line_contracts import SCHEMA_BACKTEST_VERSION
from yoga_three_line_contracts import VERDICT_NAMESPACE
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import float_value
from yoga_three_line_contracts import now_iso
from yoga_three_line_contracts import read_json
from yoga_three_line_contracts import require_three_line_contracts
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import validate_no_trading_payload
from yoga_three_line_contracts import write_json


MIN_HISTORICAL_TRADE_DAYS = 120
MIN_REALTIME_EFFECTIVE_DAYS = 30
MIN_HIGH_PRIORITY_SAMPLES = 30
MIN_BASELINE_SAMPLES = 10
MIN_HIGH_PRIORITY_UPLIFT_PP = 0.15
MAX_ACCEPTABLE_STOP_2PCT_RATE = 0.25


def percent(value: Any) -> float | None:
    if value is None:
        return None
    return float_value(value)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build three-line adjudication promotion-gate report.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            data = json.loads(text)
            if not isinstance(data, dict):
                raise TypeError(f"jsonl row must be object: {path}:{line_no}")
            rows.append(data)
    return rows


def all_adjudication_payloads() -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for path in sorted(TRACK_PATH.glob("three_line_ai_adjudication_*.jsonl")):
        payloads.extend(read_jsonl(path))
    latest = read_json(TRACK_PATH / "three_line_ai_adjudication_latest.json")
    if latest:
        latest_key = str(latest.get("generated_at", "")) + str(latest.get("trade_date", ""))
        seen = {str(row.get("generated_at", "")) + str(row.get("trade_date", "")) for row in payloads}
        if latest_key not in seen:
            payloads.append(latest)
    return payloads


def historical_kpl_days() -> dict[str, Any]:
    payload = read_json(KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json")
    rows = payload.get("rows", [])
    if not isinstance(rows, list):
        rows = []
    dates = sorted(
        {
            str(row.get("signal_date", "") or row.get("target_date", ""))
            for row in rows
            if isinstance(row, dict) and str(row.get("signal_date", "") or row.get("target_date", ""))
        }
    )
    return {
        "source": str(KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json"),
        "trade_day_count": len(dates),
        "sample_count": len(rows),
        "first_date": dates[0] if dates else "",
        "last_date": dates[-1] if dates else "",
    }


def catalyst_days() -> dict[str, Any]:
    dates: list[str] = []
    for path in TRACK_PATH.glob("catalyst_hunter_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].json"):
        dates.append(path.stem.rsplit("_", 1)[-1])
    unique_dates = sorted(set(dates))
    replay = read_json(TRACK_PATH / "catalyst_t1t2_replay_latest.json")
    summary = replay.get("summary", {}) if isinstance(replay.get("summary"), dict) else {}
    return {
        "source": str(TRACK_PATH / "catalyst_hunter_YYYYMMDD.json"),
        "trade_day_count": len(unique_dates),
        "sample_count": int(float_value(summary.get("all_ready_count") or summary.get("ready_count"))),
        "first_date": unique_dates[0] if unique_dates else "",
        "last_date": unique_dates[-1] if unique_dates else "",
    }


def adjudication_record_key(record: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(record.get("trade_date", "")),
        str(record.get("trigger_ts", "")),
        str(record.get("code", "")),
    )


def adjudication_rows(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[tuple[str, str, str], dict[str, Any]] = {}
    for payload in payloads:
        records = payload.get("records", [])
        if not isinstance(records, list):
            continue
        for record in records:
            if isinstance(record, dict):
                selected[adjudication_record_key(record)] = record
    return list(selected.values())


def record_lookup(records: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    selected: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        key = (str(record.get("trade_date", "")), str(record.get("code", "")))
        selected.setdefault(key, []).append(record)
    return selected


def verdict_of(record: dict[str, Any]) -> str:
    adjudication = record.get("adjudication")
    if not isinstance(adjudication, dict):
        return ""
    return str(adjudication.get("adjudication_verdict", ""))


def validate_contracts(records: list[dict[str, Any]]) -> dict[str, Any]:
    errors: list[str] = []
    try:
        require_three_line_contracts()
    except Exception as exc:
        errors.append(f"namespace_contract_failed:{exc}")
    for record in records:
        try:
            validate_no_trading_payload(record)
            adjudication = record.get("adjudication")
            if isinstance(adjudication, dict):
                validate_no_trading_payload(adjudication)
        except Exception as exc:
            errors.append(f"{record.get('code', '')}:{exc}")
    return {
        "ok": not errors,
        "error_count": len(errors),
        "errors": errors[:20],
    }


def adjudication_summary(payloads: list[dict[str, Any]], records: list[dict[str, Any]]) -> dict[str, Any]:
    effective_days = sorted(
        {
            str(payload.get("trade_date", ""))
            for payload in payloads
            if isinstance(payload.get("records"), list) and len(payload.get("records", [])) > 0
        }
    )
    high_priority = [record for record in records if verdict_of(record) == "HIGH_PRIORITY"]
    shadow_priority = [
        record for record in records
        if bool(((record.get("adjudication") or {}).get("shadow_priority_candidate") or {}).get("eligible"))
    ]
    shadow_priority_unique_code_days = {
        (str(record.get("code", "")), str(record.get("trade_date", "")))
        for record in shadow_priority
    }
    shadow_priority_tiers: dict[str, int] = {}
    for record in shadow_priority:
        candidate = (record.get("adjudication") or {}).get("shadow_priority_candidate")
        tier = str(candidate.get("tier", "unknown")) if isinstance(candidate, dict) else "unknown"
        shadow_priority_tiers[tier] = shadow_priority_tiers.get(tier, 0) + 1
    watch = [record for record in records if verdict_of(record) == "WATCH"]
    invalidated = [record for record in records if verdict_of(record) == "INVALIDATED"]
    push_allowed = [
        record for record in records
        if bool((record.get("adjudication") or {}).get("fangtang_push_allowed"))
    ]
    freshness_grade_counts: dict[str, int] = {}
    for record in records:
        evidence_ref = record.get("evidence_ref") if isinstance(record.get("evidence_ref"), dict) else {}
        freshness = evidence_ref.get("data_freshness") if isinstance(evidence_ref.get("data_freshness"), dict) else {}
        grade = str(freshness.get("freshness_grade", "unknown"))
        freshness_grade_counts[grade] = freshness_grade_counts.get(grade, 0) + 1
    return {
        "payload_count": len(payloads),
        "record_count": len(records),
        "shadow_effective_days": len(effective_days),
        "first_shadow_date": effective_days[0] if effective_days else "",
        "last_shadow_date": effective_days[-1] if effective_days else "",
        "high_priority_count": len(high_priority),
        "official_high_priority_count": len(high_priority),
        "shadow_priority_candidate_count": len(shadow_priority),
        "shadow_priority_unique_code_day_count": len(shadow_priority_unique_code_days),
        "shadow_priority_candidate_tier_counts": dict(sorted(shadow_priority_tiers.items())),
        "watch_count": len(watch),
        "invalidated_count": len(invalidated),
        "fangtang_push_allowed_count": len(push_allowed),
        "freshness_grade_counts": dict(sorted(freshness_grade_counts.items())),
    }


def truth_ledger_rows(trade_date: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    latest = read_json(TRACK_PATH / "truth_ledger_unified_latest.json")
    if isinstance(latest.get("rows"), list):
        summary = latest.get("summary") if isinstance(latest.get("summary"), dict) else {}
        return [row for row in latest["rows"] if isinstance(row, dict)], summary
    rows = read_jsonl(TRACK_PATH / f"truth_ledger_unified_{trade_date}.jsonl")
    summary = read_json(TRACK_PATH / f"truth_ledger_unified_{trade_date}.json").get("summary", {})
    return rows, summary if isinstance(summary, dict) else {}


def truth_outcome_value(row: dict[str, Any]) -> float | None:
    next_day = row.get("next_day_outcome") if isinstance(row.get("next_day_outcome"), dict) else {}
    intraday = row.get("intraday_outcome") if isinstance(row.get("intraday_outcome"), dict) else {}
    for value in (next_day.get("high_pct"), next_day.get("close_pct"), intraday.get("max_high_pct")):
        result = percent(value)
        if result is not None:
            return result
    return None


def truth_stop_value(row: dict[str, Any]) -> bool | None:
    next_day = row.get("next_day_outcome") if isinstance(row.get("next_day_outcome"), dict) else {}
    intraday = row.get("intraday_outcome") if isinstance(row.get("intraday_outcome"), dict) else {}
    for value in (next_day.get("stop_2pct_t1"), intraday.get("stop_2pct")):
        if value is not None:
            return bool(value)
    return None


def matched_actual_fill_keys(row: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    matches = row.get("manual_execution_truth_matches") if isinstance(row.get("manual_execution_truth_matches"), list) else []
    for match in matches:
        if not isinstance(match, dict):
            continue
        truth = match.get("manual_execution_truth") if isinstance(match.get("manual_execution_truth"), dict) else {}
        key = "|".join(
            [
                str(match.get("trade_date", "")),
                str(match.get("code", "")),
                str(match.get("reported_action", "")),
                str(truth.get("fill_time", "")),
                str(truth.get("fill_price", "")),
                str(truth.get("signed_quantity", truth.get("quantity", ""))),
                str(truth.get("broker_sequence", "")),
            ]
        )
        keys.add(key)
    return keys


def outcome_metrics_from_truth(records: list[dict[str, Any]], truth_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_record = record_lookup(records)
    actual_fill_keys: set[str] = set()
    linked_truth_rows: list[dict[str, Any]] = []
    matched_outcomes: dict[str, dict[str, Any]] = {}
    for row in truth_rows:
        if isinstance(row.get("truth_grade"), dict) and (
            str(row["truth_grade"].get("intraday")) in {"ok", "partial"}
            or str(row["truth_grade"].get("nextday")) in {"ok", "partial"}
        ):
            linked_truth_rows.append(row)
        if not bool(row.get("manual_execution_truth_ready")):
            continue
        keys = matched_actual_fill_keys(row)
        actual_fill_keys.update(keys)
        outcome = truth_outcome_value(row)
        if outcome is None:
            continue
        records_for_truth = by_record.get((str(row.get("signal_date", "")), str(row.get("code", ""))), [])
        if not records_for_truth:
            continue
        for key in keys:
            matched_outcomes[key] = {
                "outcome_pct": outcome,
                "stop_2pct": truth_stop_value(row),
                "shadow_priority_candidate": any(
                    bool(((record.get("adjudication") or {}).get("shadow_priority_candidate") or {}).get("eligible"))
                    for record in records_for_truth
                ),
                "official_high_priority": any(verdict_of(record) == "HIGH_PRIORITY" for record in records_for_truth),
            }
    actual_fill_outcomes = list(matched_outcomes.values())
    priority_outcomes = [
        item for item in actual_fill_outcomes
        if bool(item.get("shadow_priority_candidate")) or bool(item.get("official_high_priority"))
    ]
    priority_keys = {
        key for key, item in matched_outcomes.items()
        if bool(item.get("shadow_priority_candidate")) or bool(item.get("official_high_priority"))
    }
    baseline_outcomes = [
        item for key, item in matched_outcomes.items()
        if key not in priority_keys
    ]
    high_priority_hit_rate = None
    best_single_line_hit_rate = None
    high_priority_uplift_pp = None
    high_priority_stop_2pct_rate = None
    if priority_outcomes:
        priority_hit_count = sum(1 for item in priority_outcomes if float_value(item.get("outcome_pct")) >= 3.0)
        high_priority_hit_rate = round(priority_hit_count / len(priority_outcomes), 6)
        known_stops = [item for item in priority_outcomes if item.get("stop_2pct") is not None]
        if known_stops:
            stop_count = sum(1 for item in known_stops if bool(item.get("stop_2pct")))
            high_priority_stop_2pct_rate = round(stop_count / len(known_stops), 6)
    if len(baseline_outcomes) >= MIN_BASELINE_SAMPLES:
        baseline_hit_count = sum(1 for item in baseline_outcomes if float_value(item.get("outcome_pct")) >= 3.0)
        best_single_line_hit_rate = round(baseline_hit_count / len(baseline_outcomes), 6)
    if high_priority_hit_rate is not None and best_single_line_hit_rate is not None:
        high_priority_uplift_pp = round(high_priority_hit_rate - best_single_line_hit_rate, 6)
    return {
        "outcome_linkage_ready": len(linked_truth_rows) > 0,
        "actual_outcome_linkage_ready": len(actual_fill_keys) > 0,
        "actual_fill_linkage_ready": len(actual_fill_keys) > 0,
        "linked_outcome_count": len(linked_truth_rows),
        "actual_linked_outcome_count": len(actual_fill_keys),
        "actual_fill_outcome_count": len(actual_fill_outcomes),
        "high_priority_actual_fill_outcome_count": len(priority_outcomes),
        "baseline_actual_fill_outcome_count": len(baseline_outcomes),
        "min_baseline_samples": MIN_BASELINE_SAMPLES,
        "truth_ledger_linked_count": len(linked_truth_rows),
        "truth_ledger_actual_fill_count": len(actual_fill_keys),
        "truth_ledger_actual_fill_matched_row_count": sum(1 for row in truth_rows if bool(row.get("manual_execution_truth_ready"))),
        "high_priority_hit_rate": high_priority_hit_rate,
        "best_single_line_hit_rate": best_single_line_hit_rate,
        "high_priority_uplift_pp": high_priority_uplift_pp,
        "high_priority_stop_2pct_rate": high_priority_stop_2pct_rate,
        "max_acceptable_stop_2pct_rate": MAX_ACCEPTABLE_STOP_2PCT_RATE,
    }


def outcome_metrics_ready(records: list[dict[str, Any]], trade_date: str) -> dict[str, Any]:
    record_attached_outcome_rows = [
        record for record in records
        if isinstance(record.get("actual_outcome"), dict) or isinstance(record.get("shadow_outcome"), dict)
    ]
    truth_rows, truth_summary = truth_ledger_rows(trade_date)
    metrics = outcome_metrics_from_truth(records, truth_rows)
    metrics.update({
        "record_attached_outcome_count": len(record_attached_outcome_rows),
        "truth_ledger_date_summary": truth_summary,
    })
    return metrics


def gate_checks(
    historical: dict[str, Any],
    adjudication: dict[str, Any],
    outcomes: dict[str, Any],
    contracts: dict[str, Any],
) -> list[dict[str, Any]]:
    historical_days = max(
        int(historical["kpl_lock_king"].get("trade_day_count", 0)),
        int(historical["catalyst_hunter"].get("trade_day_count", 0)),
    )
    high_priority_uplift_pp = outcomes.get("high_priority_uplift_pp")
    high_priority_stop_2pct_rate = outcomes.get("high_priority_stop_2pct_rate")
    checks = [
        {
            "id": "historical_trade_days_ge_120",
            "ok": historical_days >= MIN_HISTORICAL_TRADE_DAYS,
            "observed": historical_days,
            "required": MIN_HISTORICAL_TRADE_DAYS,
        },
        {
            "id": "realtime_effective_adjudication_days_ge_30",
            "ok": int(adjudication.get("shadow_effective_days", 0)) >= MIN_REALTIME_EFFECTIVE_DAYS,
            "observed": adjudication.get("shadow_effective_days", 0),
            "required": MIN_REALTIME_EFFECTIVE_DAYS,
        },
        {
            "id": "shadow_priority_unique_code_days_ge_30",
            "ok": int(adjudication.get("shadow_priority_unique_code_day_count", 0)) >= MIN_HIGH_PRIORITY_SAMPLES,
            "observed": adjudication.get("shadow_priority_unique_code_day_count", 0),
            "required": MIN_HIGH_PRIORITY_SAMPLES,
        },
        {
            "id": "high_priority_uplift_vs_best_single_line_ge_15pp",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")) and high_priority_uplift_pp is not None and float_value(high_priority_uplift_pp) >= MIN_HIGH_PRIORITY_UPLIFT_PP,
            "observed": high_priority_uplift_pp,
            "required": MIN_HIGH_PRIORITY_UPLIFT_PP,
        },
        {
            "id": "high_priority_stop_2pct_rate_controlled",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")) and high_priority_stop_2pct_rate is not None and float_value(high_priority_stop_2pct_rate) <= MAX_ACCEPTABLE_STOP_2PCT_RATE,
            "observed": high_priority_stop_2pct_rate,
            "required": f"<={MAX_ACCEPTABLE_STOP_2PCT_RATE}",
        },
        {
            "id": "actual_outcome_linkage_ready",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")),
            "observed": outcomes.get("actual_linked_outcome_count", 0),
            "required": ">0",
        },
        {
            "id": "namespace_and_no_trading_payload_contracts",
            "ok": bool(contracts.get("ok")),
            "observed": contracts.get("error_count", 0),
            "required": 0,
        },
        {
            "id": "shadow_fangtang_disabled",
            "ok": int(adjudication.get("fangtang_push_allowed_count", 0)) == 0,
            "observed": adjudication.get("fangtang_push_allowed_count", 0),
            "required": 0,
        },
    ]
    return checks


def markdown_report(payload: dict[str, Any]) -> str:
    lines = [
        "# 三主线 AI 裁决层验收",
        "",
        f"- generated_at: {payload['generated_at']}",
        f"- promotion_gate_ready: {payload['promotion_gate_ready']}",
        f"- fangtang_production_enabled: {payload['fangtang_production_enabled']}",
        f"- shadow_effective_days: {payload['summary']['shadow_effective_days']}",
        f"- high_priority_count: {payload['summary']['high_priority_count']}",
        f"- shadow_priority_candidate_count: {payload['summary'].get('shadow_priority_candidate_count', 0)}",
        "",
        "## Gate Checks",
    ]
    for check in payload.get("checks", []):
        status = "OK" if bool(check.get("ok")) else "BLOCKED"
        lines.append(f"- {status} {check.get('id')}: observed={check.get('observed')} required={check.get('required')}")
    lines.extend(
        [
            "",
            "## Boundary",
            "- Shadow only.",
            "- No BUY, AUTO_PASS, AI Gate action, broker action, or production Fangtang push is enabled.",
            "- Fangtang production can only be enabled by a future promotion artifact with all checks passing.",
        ]
    )
    return "\n".join(lines) + "\n"


def build_payload(trade_date: str) -> dict[str, Any]:
    payloads = all_adjudication_payloads()
    records = adjudication_rows(payloads)
    historical = {
        "kpl_lock_king": historical_kpl_days(),
        "catalyst_hunter": catalyst_days(),
    }
    adjudication = adjudication_summary(payloads, records)
    outcomes = outcome_metrics_ready(records, trade_date)
    contracts = validate_contracts(records)
    checks = gate_checks(historical, adjudication, outcomes, contracts)
    blocked = [check for check in checks if not bool(check.get("ok"))]
    summary = {
        **adjudication,
        "historical_days_max": max(
            int(historical["kpl_lock_king"].get("trade_day_count", 0)),
            int(historical["catalyst_hunter"].get("trade_day_count", 0)),
        ),
        "blocked_check_count": len(blocked),
        "contract_error_count": int(contracts.get("error_count", 0)),
    }
    return {
        "schema_version": SCHEMA_BACKTEST_VERSION,
        "generated_at": now_iso(),
        "trade_date": trade_date,
        "verdict_namespace": VERDICT_NAMESPACE,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "gate_decision_disabled": True,
        "shadow_mode": True,
        "fangtang_production_enabled": False,
        "promotion_gate_ready": False,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "summary": summary,
        "historical_baseline": historical,
        "outcome_metrics": outcomes,
        "contract_validation": contracts,
        "checks": checks,
        "hard_blockers": [str(check.get("id", "")) for check in blocked],
        "notes": [
            "This artifact is the single Fangtang promotion gate consumed by yoga_three_line_fangtang_guard.py.",
            "The current gate remains closed until historical, realtime, high-priority, uplift, drawdown, and outcome-linkage checks pass.",
            "No production push or trading chain is enabled by this report.",
        ],
    }


def write_payload(payload: dict[str, Any]) -> dict[str, str]:
    trade_date = str(payload["trade_date"])
    latest_path = TRACK_PATH / "three_line_promotion_gate_latest.json"
    dated_path = TRACK_PATH / f"three_line_promotion_gate_{trade_date}.json"
    backtest_latest = TRACK_PATH / "three_line_adjudication_backtest_latest.json"
    backtest_dated = TRACK_PATH / f"three_line_adjudication_backtest_{trade_date}.json"
    jsonl_path = TRACK_PATH / f"three_line_adjudication_backtest_{trade_date}.jsonl"
    report_path = OUTPUT_PATH / f"three_line_adjudication_gate_{trade_date}.md"
    write_json(latest_path, payload)
    write_json(dated_path, payload)
    write_json(backtest_latest, payload)
    write_json(backtest_dated, payload)
    append_jsonl(jsonl_path, payload)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = report_path.with_suffix(report_path.suffix + ".tmp")
    temp_path.write_text(markdown_report(payload), encoding="utf-8")
    temp_path.replace(report_path)
    return {
        "promotion_latest": str(latest_path),
        "promotion_dated": str(dated_path),
        "backtest_latest": str(backtest_latest),
        "backtest_dated": str(backtest_dated),
        "jsonl": str(jsonl_path),
        "report": str(report_path),
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = str(args.date or today_key())
    payload = build_payload(trade_date)
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = write_payload(payload)
    write_task_status("success", "three_line_promotion_gate_built", outputs=outputs, summary=payload["summary"])
    print(json.dumps({"ok": True, "summary": payload["summary"], "outputs": outputs}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
