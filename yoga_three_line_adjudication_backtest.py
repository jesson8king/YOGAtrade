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
MIN_HIGH_PRIORITY_UPLIFT_PP = 0.15
MAX_ACCEPTABLE_STOP_2PCT_RATE = 0.25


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


def adjudication_rows(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for payload in payloads:
        records = payload.get("records", [])
        if not isinstance(records, list):
            continue
        for record in records:
            if isinstance(record, dict):
                rows.append(record)
    return rows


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
    watch = [record for record in records if verdict_of(record) == "WATCH"]
    invalidated = [record for record in records if verdict_of(record) == "INVALIDATED"]
    push_allowed = [
        record for record in records
        if bool((record.get("adjudication") or {}).get("fangtang_push_allowed"))
    ]
    return {
        "payload_count": len(payloads),
        "record_count": len(records),
        "shadow_effective_days": len(effective_days),
        "first_shadow_date": effective_days[0] if effective_days else "",
        "last_shadow_date": effective_days[-1] if effective_days else "",
        "high_priority_count": len(high_priority),
        "watch_count": len(watch),
        "invalidated_count": len(invalidated),
        "fangtang_push_allowed_count": len(push_allowed),
    }


def outcome_metrics_ready(records: list[dict[str, Any]]) -> dict[str, Any]:
    outcome_rows = [
        record for record in records
        if isinstance(record.get("actual_outcome"), dict) or isinstance(record.get("shadow_outcome"), dict)
    ]
    return {
        "actual_outcome_linkage_ready": len(outcome_rows) > 0,
        "linked_outcome_count": len(outcome_rows),
        "high_priority_hit_rate": None,
        "best_single_line_hit_rate": None,
        "high_priority_uplift_pp": None,
        "high_priority_stop_2pct_rate": None,
        "max_acceptable_stop_2pct_rate": MAX_ACCEPTABLE_STOP_2PCT_RATE,
    }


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
            "id": "high_priority_samples_ge_30",
            "ok": int(adjudication.get("high_priority_count", 0)) >= MIN_HIGH_PRIORITY_SAMPLES,
            "observed": adjudication.get("high_priority_count", 0),
            "required": MIN_HIGH_PRIORITY_SAMPLES,
        },
        {
            "id": "high_priority_uplift_vs_best_single_line_ge_15pp",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")) and float_value(outcomes.get("high_priority_uplift_pp")) >= MIN_HIGH_PRIORITY_UPLIFT_PP,
            "observed": outcomes.get("high_priority_uplift_pp"),
            "required": MIN_HIGH_PRIORITY_UPLIFT_PP,
        },
        {
            "id": "high_priority_stop_2pct_rate_controlled",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")) and float_value(outcomes.get("high_priority_stop_2pct_rate")) <= MAX_ACCEPTABLE_STOP_2PCT_RATE,
            "observed": outcomes.get("high_priority_stop_2pct_rate"),
            "required": f"<={MAX_ACCEPTABLE_STOP_2PCT_RATE}",
        },
        {
            "id": "actual_outcome_linkage_ready",
            "ok": bool(outcomes.get("actual_outcome_linkage_ready")),
            "observed": outcomes.get("linked_outcome_count", 0),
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
    outcomes = outcome_metrics_ready(records)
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
