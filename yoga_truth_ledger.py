#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a unified read-only truth ledger for the three primary YOGA lines."""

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
from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import float_value
from yoga_three_line_contracts import normalize_code
from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import read_json
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


SCHEMA_VERSION = "yoga_truth_ledger_unified_v1"
LINES = ("opening_anchor", "kpl_lock_king", "catalyst_hunter")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build unified read-only truth ledger for three-line acceleration.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="")
    parser.add_argument("--from-date", default="")
    parser.add_argument("--to-date", default="")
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


def manual_execution_truth_rows(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(TRACK_PATH.glob(f"manual_execution_truth_{trade_date}*.jsonl")):
        rows.extend(read_jsonl(path))
    return rows


def trade_fill_truth_by_code(trade_date: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in manual_execution_truth_rows(trade_date):
        if str(row.get("reported_action", "")).upper() not in {"BUY", "SELL"}:
            continue
        truth = row.get("manual_execution_truth") if isinstance(row.get("manual_execution_truth"), dict) else {}
        if not bool(truth.get("filled")):
            continue
        code = normalize_code(row.get("code") or row.get("ts_code"))
        if not code:
            continue
        grouped.setdefault(code, []).append(row)
    return grouped


def attach_manual_execution_truth(row: dict[str, Any], truth_by_code: dict[str, list[dict[str, Any]]]) -> None:
    matched = truth_by_code.get(str(row.get("code", "")), [])
    row["manual_execution_truth_matches"] = matched
    row["manual_execution_truth_ready"] = bool(matched)


def freshness_grade_from_payload(payload: dict[str, Any]) -> str:
    freshness = payload.get("data_freshness") if isinstance(payload.get("data_freshness"), dict) else {}
    grade = str(freshness.get("freshness_grade", ""))
    if grade:
        return grade
    source_meta = payload.get("source_meta") if isinstance(payload.get("source_meta"), dict) else {}
    if str(source_meta.get("status", "")) == "data_stale":
        return "expired"
    return "unknown"


def artifact_ref(path: Path) -> str:
    return str(path.relative_to(BASE_PATH)) if path.is_relative_to(BASE_PATH) else str(path)


def empty_intraday_outcome() -> dict[str, Any]:
    return {
        "opened": None,
        "max_high_pct": None,
        "max_drawdown_pct": None,
        "hit_3pct": None,
        "stop_2pct": None,
        "tail_drift_pct": None,
    }


def empty_next_day_outcome() -> dict[str, Any]:
    return {
        "open_pct": None,
        "high_pct": None,
        "close_pct": None,
        "hit_3pct_t1": None,
        "stop_2pct_t1": None,
    }


def truth_grade(intraday: dict[str, Any], next_day: dict[str, Any]) -> dict[str, str]:
    intraday_known = any(value is not None for value in intraday.values())
    nextday_known = any(value is not None for value in next_day.values())
    return {
        "intraday": "ok" if intraday_known else "missing",
        "nextday": "ok" if nextday_known else "missing",
    }


def threshold_bool(value: Any, threshold: float, operator: str) -> bool | None:
    if value is None:
        return None
    number = float_value(value)
    if operator == ">=":
        return number >= threshold
    if operator == "<=":
        return number <= threshold
    raise ValueError(f"unsupported threshold operator: {operator}")


def boolean_or_none(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)


def base_row(
    line: str,
    code: str,
    name: str,
    signal_date: str,
    target_date: str,
    source_path: Path,
    freshness_grade: str,
) -> dict[str, Any]:
    intraday = empty_intraday_outcome()
    next_day = empty_next_day_outcome()
    return {
        "schema_version": SCHEMA_VERSION,
        "line": line,
        "code": normalize_code(code),
        "ts_code": normalize_ts_code(code),
        "name": name,
        "signal_date": signal_date,
        "target_date": target_date,
        "candidate_payload_ref": artifact_ref(source_path),
        "intraday_outcome": intraday,
        "next_day_outcome": next_day,
        "truth_grade": truth_grade(intraday, next_day),
        "freshness_grade": freshness_grade,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "trading_chain_connected": False,
    }


def opening_rows(trade_date: str, truth_by_code: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in (TRACK_PATH / f"opening_manual_advice_guard_{trade_date}.json", TRACK_PATH / f"opening_manual_advice_auction_{trade_date}.json"):
        payload = read_json(path)
        scored = payload.get("scored", []) if isinstance(payload.get("scored"), list) else []
        for item in scored:
            if not isinstance(item, dict):
                continue
            code = normalize_code(item.get("ts_code") or item.get("code"))
            if not code:
                continue
            row = base_row(
                "opening_anchor",
                code,
                str(item.get("name", "")),
                str(payload.get("signal_date") or trade_date),
                str(payload.get("target_date") or trade_date),
                path,
                freshness_grade_from_payload(payload),
            )
            row["intraday_outcome"] = {
                "opened": bool(item.get("above_entry_close")) if item.get("above_entry_close") is not None else None,
                "max_high_pct": item.get("intraday_high_pct_vs_entry_close"),
                "max_drawdown_pct": item.get("intraday_low_pct_vs_entry_close"),
                "hit_3pct": float_value(item.get("intraday_high_pct_vs_entry_close")) >= 3.0 if item.get("intraday_high_pct_vs_entry_close") is not None else None,
                "stop_2pct": float_value(item.get("intraday_low_pct_vs_entry_close")) <= -2.0 if item.get("intraday_low_pct_vs_entry_close") is not None else None,
                "tail_drift_pct": item.get("latest_pct_vs_entry_close"),
            }
            row["truth_grade"] = truth_grade(row["intraday_outcome"], row["next_day_outcome"])
            row["source_role"] = str(item.get("role", ""))
            row["source_status"] = str(item.get("status") or item.get("manual_advice", ""))
            attach_manual_execution_truth(row, truth_by_code)
            rows.append(row)
    return rows


def kpl_rows(trade_date: str, include_historical_ledger: bool, truth_by_code: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    live_paths = sorted(TRACK_PATH.glob(f"kpl_lock_king_live_guard_{trade_date}_*.json"))
    for path in live_paths:
        payload = read_json(path)
        candidates = payload.get("candidates", []) if isinstance(payload.get("candidates"), list) else []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            code = normalize_code(item.get("code") or item.get("ts_code"))
            if not code:
                continue
            row = base_row(
                "kpl_lock_king",
                code,
                str(item.get("name", "")),
                trade_date,
                str(payload.get("target_date") or trade_date),
                path,
                "unknown",
            )
            metrics = item.get("minute_metrics") if isinstance(item.get("minute_metrics"), dict) else {}
            minute_locked = item.get("minute_locked")
            row["intraday_outcome"] = {
                "opened": None if minute_locked is None else not bool(minute_locked),
                "max_high_pct": metrics.get("max_0931_0945_pct"),
                "max_drawdown_pct": metrics.get("min_0931_0945_pct"),
                "hit_3pct": threshold_bool(metrics.get("max_0931_0945_pct"), 3.0, ">="),
                "stop_2pct": threshold_bool(metrics.get("min_0931_0945_pct"), -2.0, "<="),
                "tail_drift_pct": metrics.get("close_0945_pct"),
            }
            row["truth_grade"] = truth_grade(row["intraday_outcome"], row["next_day_outcome"])
            row["phase"] = str(payload.get("phase", ""))
            row["candidate_source"] = str(item.get("candidate_source", ""))
            row["promotion_blockers"] = [
                "auto_trade_eligible_false",
                "promotion_gate_ready_false",
                "actual_order_fill_missing",
            ]
            attach_manual_execution_truth(row, truth_by_code)
            rows.append(row)

    if not include_historical_ledger:
        return rows

    ledger_path = KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json"
    ledger = read_json(ledger_path)
    ledger_rows = ledger.get("rows", []) if isinstance(ledger.get("rows"), list) else []
    for item in ledger_rows:
        if not isinstance(item, dict):
            continue
        signal_date = str(item.get("signal_date", ""))
        target_date = str(item.get("target_date", ""))
        if trade_date not in {signal_date, target_date}:
            continue
        code = normalize_code(item.get("code") or item.get("ts_code"))
        if not code:
            continue
        row = base_row(
            "kpl_lock_king",
            code,
            str(item.get("name", "")),
            signal_date,
            target_date,
            ledger_path,
            "historical",
        )
        outcome = item.get("target_day_outcome") if isinstance(item.get("target_day_outcome"), dict) else {}
        row["next_day_outcome"] = {
            "open_pct": None,
            "high_pct": outcome.get("high_pct"),
            "close_pct": outcome.get("final_pct"),
            "hit_3pct_t1": threshold_bool(outcome.get("high_pct"), 3.0, ">="),
            "stop_2pct_t1": boolean_or_none(outcome.get("stop_2pct")),
        }
        row["truth_grade"] = truth_grade(row["intraday_outcome"], row["next_day_outcome"])
        execution_proxy = item.get("execution_proxy") if isinstance(item.get("execution_proxy"), dict) else {}
        manual_truth = item.get("manual_execution_truth") if isinstance(item.get("manual_execution_truth"), dict) else {}
        row["execution_proxy_label"] = str(execution_proxy.get("execution_proxy_label", ""))
        row["execution_bucket"] = str(execution_proxy.get("execution_bucket", ""))
        would_fill_proxy = execution_proxy.get("would_fill_proxy") if isinstance(execution_proxy.get("would_fill_proxy"), dict) else {}
        row["would_fill_proxy"] = would_fill_proxy
        row["fill_proxy_tier"] = str(would_fill_proxy.get("fill_proxy_tier", ""))
        row["fill_proxy_tier_computable"] = bool(would_fill_proxy.get("tier_computable"))
        row["promotion_blockers"] = item.get("promotion_blockers") if isinstance(item.get("promotion_blockers"), list) else []
        attach_manual_execution_truth(row, truth_by_code)
        if not bool(row.get("manual_execution_truth_ready")):
            row["manual_execution_truth_ready"] = bool(manual_truth.get("attempted")) or bool(manual_truth.get("filled"))
        rows.append(row)
    return rows


def catalyst_rows(trade_date: str, truth_by_code: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in (TRACK_PATH / f"catalyst_hunter_{trade_date}.json", TRACK_PATH / f"catalyst_hunter_shadow_{trade_date}.json"):
        payload = read_json(path)
        freshness = freshness_grade_from_payload(payload)
        for key in ("candidates", "filtered_candidates", "market_proxy_observations"):
            candidates = payload.get(key, []) if isinstance(payload.get(key), list) else []
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                code = normalize_code(item.get("ts_code") or item.get("code"))
                if not code:
                    continue
                row = base_row(
                    "catalyst_hunter",
                    code,
                    str(item.get("name", "")),
                    trade_date,
                    trade_date,
                    path,
                    freshness,
                )
                row["source_bucket"] = key
                row["shadow_status"] = str(item.get("shadow_status", ""))
                attach_manual_execution_truth(row, truth_by_code)
                rows.append(row)
    return rows


def dedupe_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for row in rows:
        key = (
            str(row.get("line", "")),
            str(row.get("code", "")),
            str(row.get("signal_date", "")),
            str(row.get("target_date", "")),
            str(row.get("candidate_payload_ref", "")),
        )
        selected[key] = row
    return list(selected.values())


def available_dates() -> list[str]:
    dates: set[str] = set()
    for pattern in (
        "opening_manual_advice_guard_*.json",
        "opening_manual_advice_auction_*.json",
        "kpl_lock_king_live_guard_*_*.json",
        "catalyst_hunter_*.json",
        "catalyst_hunter_shadow_*.json",
    ):
        for path in TRACK_PATH.glob(pattern):
            parts = path.stem.split("_")
            for part in parts:
                if len(part) == 8 and part.isdigit():
                    dates.add(part)
    ledger = read_json(KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json")
    ledger_rows = ledger.get("rows", []) if isinstance(ledger.get("rows"), list) else []
    for row in ledger_rows:
        if isinstance(row, dict):
            for key in ("signal_date", "target_date"):
                value = str(row.get(key, ""))
                if len(value) == 8 and value.isdigit():
                    dates.add(value)
    return sorted(dates)


def selected_dates(date: str, from_date: str, to_date: str) -> list[str]:
    if date:
        return [date]
    all_dates = available_dates()
    start = from_date or (all_dates[0] if all_dates else today_key())
    end = to_date or (all_dates[-1] if all_dates else today_key())
    return [item for item in all_dates if start <= item <= end]


def build_payload(trade_dates: list[str]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for trade_date in trade_dates:
        truth_by_code = trade_fill_truth_by_code(trade_date)
        rows.extend(
            opening_rows(trade_date, truth_by_code)
            + kpl_rows(trade_date, include_historical_ledger=len(trade_dates) == 1, truth_by_code=truth_by_code)
            + catalyst_rows(trade_date, truth_by_code)
        )
    if len(trade_dates) > 1:
        truth_by_date = {trade_date: trade_fill_truth_by_code(trade_date) for trade_date in trade_dates}
        ledger = read_json(KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json")
        ledger_rows = ledger.get("rows", []) if isinstance(ledger.get("rows"), list) else []
        for item in ledger_rows:
            if not isinstance(item, dict):
                continue
            signal_date = str(item.get("signal_date", ""))
            target_date = str(item.get("target_date", ""))
            if signal_date not in trade_dates and target_date not in trade_dates:
                continue
            code = normalize_code(item.get("code") or item.get("ts_code"))
            if not code:
                continue
            row = base_row(
                "kpl_lock_king",
                code,
                str(item.get("name", "")),
                signal_date,
                target_date,
                KAIPANLA_TRACK_PATH / "lock_king_execution_ledger_latest.json",
                "historical",
            )
            outcome = item.get("target_day_outcome") if isinstance(item.get("target_day_outcome"), dict) else {}
            row["next_day_outcome"] = {
                "open_pct": None,
                "high_pct": outcome.get("high_pct"),
                "close_pct": outcome.get("final_pct"),
                "hit_3pct_t1": threshold_bool(outcome.get("high_pct"), 3.0, ">="),
                "stop_2pct_t1": boolean_or_none(outcome.get("stop_2pct")),
            }
            row["truth_grade"] = truth_grade(row["intraday_outcome"], row["next_day_outcome"])
            execution_proxy = item.get("execution_proxy") if isinstance(item.get("execution_proxy"), dict) else {}
            manual_truth = item.get("manual_execution_truth") if isinstance(item.get("manual_execution_truth"), dict) else {}
            row["execution_proxy_label"] = str(execution_proxy.get("execution_proxy_label", ""))
            row["execution_bucket"] = str(execution_proxy.get("execution_bucket", ""))
            would_fill_proxy = execution_proxy.get("would_fill_proxy") if isinstance(execution_proxy.get("would_fill_proxy"), dict) else {}
            row["would_fill_proxy"] = would_fill_proxy
            row["fill_proxy_tier"] = str(would_fill_proxy.get("fill_proxy_tier", ""))
            row["fill_proxy_tier_computable"] = bool(would_fill_proxy.get("tier_computable"))
            row["promotion_blockers"] = item.get("promotion_blockers") if isinstance(item.get("promotion_blockers"), list) else []
            historical_truth_by_code: dict[str, list[dict[str, Any]]] = {}
            for truth_date in (signal_date, target_date):
                for truth_code, truth_rows in truth_by_date.get(truth_date, {}).items():
                    historical_truth_by_code.setdefault(truth_code, []).extend(truth_rows)
            attach_manual_execution_truth(row, historical_truth_by_code)
            if not bool(row.get("manual_execution_truth_ready")):
                row["manual_execution_truth_ready"] = bool(manual_truth.get("attempted")) or bool(manual_truth.get("filled"))
            rows.append(row)

    raw_row_count = len(rows)
    rows = dedupe_rows(rows)
    line_counts: dict[str, int] = {line: 0 for line in LINES}
    freshness_counts: dict[str, int] = {}
    truth_grade_counts: dict[str, int] = {}
    fill_proxy_tier_counts: dict[str, int] = {}
    unique_code_day_keys: set[tuple[str, str, str]] = set()
    manual_execution_truth_match_count = 0
    for row in rows:
        line = str(row.get("line", ""))
        line_counts[line] = line_counts.get(line, 0) + 1
        freshness = str(row.get("freshness_grade", "unknown"))
        freshness_counts[freshness] = freshness_counts.get(freshness, 0) + 1
        grade = row.get("truth_grade") if isinstance(row.get("truth_grade"), dict) else {}
        key = f"intraday={grade.get('intraday', 'missing')}|nextday={grade.get('nextday', 'missing')}"
        truth_grade_counts[key] = truth_grade_counts.get(key, 0) + 1
        if line == "kpl_lock_king":
            proxy_tier = str(row.get("fill_proxy_tier", ""))
            if proxy_tier:
                fill_proxy_tier_counts[proxy_tier] = fill_proxy_tier_counts.get(proxy_tier, 0) + 1
            unique_code_day_keys.add((line, str(row.get("code", "")), str(row.get("signal_date", ""))))
        if bool(row.get("manual_execution_truth_ready")):
            manual_execution_truth_match_count += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_dates[-1] if trade_dates else today_key(),
        "date_range": {
            "from": trade_dates[0] if trade_dates else "",
            "to": trade_dates[-1] if trade_dates else "",
            "count": len(trade_dates),
        },
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "trading_chain_connected": False,
        "summary": {
            "row_count": len(rows),
            "raw_row_count_before_dedupe": raw_row_count,
            "deduped_row_count": len(rows),
            "no_source_data": len(rows) == 0,
            "line_counts": dict(sorted(line_counts.items())),
            "freshness_counts": dict(sorted(freshness_counts.items())),
            "truth_grade_counts": dict(sorted(truth_grade_counts.items())),
            "kpl_fill_proxy_tier_counts": dict(sorted(fill_proxy_tier_counts.items())),
            "kpl_lock_king_unique_code_day_count": len(unique_code_day_keys),
            "manual_execution_truth_match_count": manual_execution_truth_match_count,
        },
        "rows": rows,
    }


def write_payload(payload: dict[str, Any]) -> dict[str, str]:
    trade_date = str(payload["trade_date"])
    date_range = payload.get("date_range") if isinstance(payload.get("date_range"), dict) else {}
    suffix = trade_date
    if int(date_range.get("count", 1)) > 1:
        suffix = f"{date_range.get('from')}_{date_range.get('to')}"
    latest_path = TRACK_PATH / "truth_ledger_unified_latest.json"
    dated_path = TRACK_PATH / f"truth_ledger_unified_{suffix}.json"
    jsonl_path = TRACK_PATH / f"truth_ledger_unified_{suffix}.jsonl"
    write_json(latest_path, payload)
    write_json(dated_path, payload)
    if jsonl_path.exists():
        jsonl_path.unlink()
    for row in payload.get("rows", []):
        if isinstance(row, dict):
            append_jsonl(jsonl_path, row)
    return {
        "latest": str(latest_path),
        "dated": str(dated_path),
        "jsonl": str(jsonl_path),
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_dates = selected_dates(str(args.date), str(args.from_date), str(args.to_date))
    payload = build_payload(trade_dates)
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = write_payload(payload)
    write_task_status("success", "truth_ledger_unified_built", outputs=outputs, summary=payload["summary"])
    print(json.dumps({"ok": True, "summary": payload["summary"], "outputs": outputs}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
