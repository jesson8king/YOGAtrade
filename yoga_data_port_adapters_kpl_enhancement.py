#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only KPL enhancement shadow adapter for the YOGA data port.

This adapter actually calls the first wave of wrapper-ready enhancement
methods and produces shadow-only digest evidence. It does NOT mutate
production strategy inputs, AI prompts, or trading actions.

Hard constraints:
    evidence_only=true
    production_behavior_changed=false
    promotion_use_allowed=false
    ai_prompt_allowed=false on every emitted row
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from kaipanla_client import KaipanlaClient
from yoga_data_port_registry import get_port_capability_by_family


MODULE = "KPLEnhancementShadow"
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"

FALLBACK_SECTOR_PLATE_ID = "886000"
FALLBACK_STOCK_ID = "600519"
AUCTION_HISTORY_SAMPLE_STOCK_IDS: tuple[str, ...] = (
    "300061",
    "600560",
    "600610",
    "603083",
    "000785",
)

ENHANCEMENT_FIRST_WAVE: tuple[str, ...] = (
    "get_sector_pankou",
    "get_all_sector_interval",
    "get_auction_history",
    "get_sector_stock_auction",
    "get_new_high_curve",
)

CAPABILITY_BY_LABEL: dict[str, str] = {
    "get_sector_pankou": "sector_strength_now",
    "get_all_sector_interval": "sector_strength_now",
    "get_auction_history": "unclassified_quarantine",
    "get_sector_stock_auction": "auction_snapshot_now",
    "get_new_high_curve": "market_breadth_now",
}

FAMILY_BY_LABEL: dict[str, str] = {
    "get_sector_pankou": "sector_strength",
    "get_all_sector_interval": "sector_strength",
    "get_auction_history": "auction",
    "get_sector_stock_auction": "auction",
    "get_new_high_curve": "market_breadth",
}

TEMPORAL_SCOPE_BY_LABEL: dict[str, str] = {
    "get_sector_pankou": "realtime",
    "get_all_sector_interval": "history_snapshot_as_proxy",
    "get_auction_history": "history",
    "get_sector_stock_auction": "realtime_auction_window",
    "get_new_high_curve": "history_rolling_curve",
}

REQUIRED_DIGEST_KEYS: dict[str, tuple[str, ...]] = {
    "get_sector_pankou": ("sector_count", "first_field_keys"),
    "get_all_sector_interval": ("sector_count", "top1_change_pct", "start_date", "end_date"),
    "get_auction_history": ("queried_day", "queried_stock_id", "row_count"),
    "get_sector_stock_auction": ("queried_plate_id", "row_count", "auction_window_open"),
    "get_new_high_curve": ("queried_plate_id", "point_count", "latest_date"),
}


class EnhancementResult(TypedDict):
    label: str
    capability_id: str
    family: str
    temporal_scope: str
    ok: bool
    degraded: bool
    row_count: int
    freshness_class: str
    latest_time: str
    key_digest: dict[str, Any]
    downgrade_reason: str
    payload_integrity_ok: bool
    family_alignment_ok: bool
    ai_prompt_allowed: bool
    production_action_allowed: bool
    error_type: str
    error_message: str


class EnhancementReport(TypedDict):
    schema_version: int
    generated_at: str
    report_date: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    inputs: dict[str, str]
    results: list[EnhancementResult]
    summary: dict[str, Any]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build KPL enhancement shadow evidence (read-only).")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Report date YYYYMMDD, default Beijing today.")
    parser.add_argument("--plate-id", default=FALLBACK_SECTOR_PLATE_ID, help="Sector plate id for sector / new-high probes.")
    parser.add_argument("--stock-id", default=FALLBACK_STOCK_ID, help="Six-digit stock id for auction history probe.")
    return parser.parse_args(argv)


def suppress_client_logs() -> None:
    for name in ("kaipanla_client", "urllib3", "urllib3.connectionpool"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.ERROR)
        logger.propagate = False


def beijing_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def beijing_today_compact() -> str:
    return beijing_now().strftime("%Y%m%d")


def iso_date(report_date: str) -> str:
    if len(report_date) == 8 and report_date.isdigit():
        return f"{report_date[:4]}-{report_date[4:6]}-{report_date[6:8]}"
    return report_date


def build_client() -> KaipanlaClient:
    suppress_client_logs()
    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001
    return client


def is_auction_window_open(now: dt.datetime) -> bool:
    open_t = now.replace(hour=9, minute=15, second=0, microsecond=0)
    close_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    return open_t <= now <= close_t


def extract_rows(payload: Any) -> tuple[str, list[Any]]:
    if not isinstance(payload, dict):
        return "", []
    for key in ("list", "List", "data", "Data", "rows", "result", "bid", "Bid"):
        value = payload.get(key)
        if isinstance(value, list):
            return key, value
    return "", []


def safe_first_row_keys(rows: list[Any]) -> list[str]:
    if not rows or not isinstance(rows[0], (list, dict)):
        return []
    first = rows[0]
    if isinstance(first, dict):
        return [str(k) for k in list(first.keys())[:6]]
    return [f"col_{i}" for i in range(min(6, len(first)))]


def base_result(label: str) -> EnhancementResult:
    family = FAMILY_BY_LABEL[label]
    capability = CAPABILITY_BY_LABEL[label]
    return {
        "label": label,
        "capability_id": capability,
        "family": family,
        "temporal_scope": TEMPORAL_SCOPE_BY_LABEL[label],
        "ok": False,
        "degraded": True,
        "row_count": 0,
        "freshness_class": "empty",
        "latest_time": "",
        "key_digest": {},
        "downgrade_reason": "",
        "payload_integrity_ok": False,
        "family_alignment_ok": False,
        "ai_prompt_allowed": False,
        "production_action_allowed": False,
        "error_type": "",
        "error_message": "",
    }


def classify_freshness(label: str, now: dt.datetime, has_rows: bool, degraded: bool) -> str:
    if not has_rows:
        return "empty"
    if degraded:
        return "degraded"
    scope = TEMPORAL_SCOPE_BY_LABEL[label]
    market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if scope in {"history", "history_rolling_curve", "history_snapshot_as_proxy"}:
        return "history_ok"
    if market_open <= now <= market_close:
        return "live"
    return "same_day_closed"


def validate_family_alignment(label: str, payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    _, rows = extract_rows(payload)
    return bool(rows) or bool(payload.get("_degraded"))


def validate_payload_integrity(label: str, digest: dict[str, Any]) -> bool:
    required = REQUIRED_DIGEST_KEYS.get(label, ())
    return all(key in digest for key in required)


def digest_sector_pankou(payload: dict[str, Any]) -> dict[str, Any]:
    row_container, rows = extract_rows(payload)
    return {
        "row_container": row_container,
        "sector_count": len(rows),
        "first_field_keys": safe_first_row_keys(rows),
        "raw_keys": list(payload.keys())[:8],
    }


def digest_all_sector_interval(payload: dict[str, Any], start_date: str, end_date: str) -> dict[str, Any]:
    row_container, rows = extract_rows(payload)
    top1_change_pct = ""
    if rows:
        first = rows[0]
        if isinstance(first, list) and len(first) > 3:
            top1_change_pct = str(first[3])
        elif isinstance(first, dict):
            for key in ("change_pct", "ChangePct", "Pct", "涨幅"):
                if key in first:
                    top1_change_pct = str(first[key])
                    break
    return {
        "row_container": row_container,
        "sector_count": len(rows),
        "top1_change_pct": top1_change_pct,
        "start_date": start_date,
        "end_date": end_date,
    }


def digest_auction_history(payload: dict[str, Any], stock_id: str, day: str) -> dict[str, Any]:
    row_container, rows = extract_rows(payload)
    return {
        "row_container": row_container,
        "row_count": len(rows),
        "queried_stock_id": stock_id,
        "queried_day": day,
    }


def compact_to_iso_date(compact_day: str) -> str:
    return f"{compact_day[:4]}-{compact_day[4:6]}-{compact_day[6:8]}"


def shift_compact_day(compact_day: str, offset_days: int) -> str:
    shifted = dt.datetime.strptime(compact_day, "%Y%m%d").date() + dt.timedelta(days=offset_days)
    return shifted.strftime("%Y%m%d")


def extract_candidate_stock_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    rows = payload.get("info")
    if not isinstance(rows, list):
        return []
    stock_ids: list[str] = []
    for row in rows:
        if not isinstance(row, list) or not row:
            continue
        stock_id = str(row[0]).strip().split(".")[0]
        if stock_id and stock_id not in stock_ids:
            stock_ids.append(stock_id)
        if len(stock_ids) >= 8:
            break
    return stock_ids


def has_auction_history_rows(payload: Any) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("bid"), list) and len(payload.get("bid")) > 0


def resolve_auction_history_probe(client: KaipanlaClient, stock_id: str, report_date: str) -> tuple[str, str, Any]:
    candidate_stock_ids = [stock_id]
    bidding_payload, _, _ = call_with_guard("morning_bidding_list", client.get_morning_bidding_list)
    for candidate in extract_candidate_stock_ids(bidding_payload):
        if candidate not in candidate_stock_ids:
            candidate_stock_ids.append(candidate)
    for candidate in AUCTION_HISTORY_SAMPLE_STOCK_IDS:
        if candidate not in candidate_stock_ids:
            candidate_stock_ids.append(candidate)

    candidate_days = [report_date]
    for offset_days in range(1, 6):
        shifted = shift_compact_day(report_date, -offset_days)
        if shifted not in candidate_days:
            candidate_days.append(shifted)

    for candidate_day in candidate_days:
        for candidate_stock_id in candidate_stock_ids:
            payload = client.get_auction_history(candidate_stock_id, candidate_day)
            if has_auction_history_rows(payload):
                return candidate_stock_id, candidate_day, payload
    return stock_id, report_date, client.get_auction_history(stock_id, report_date)


def digest_sector_stock_auction(payload: dict[str, Any], plate_id: str, window_open: bool) -> dict[str, Any]:
    row_container, rows = extract_rows(payload)
    return {
        "row_container": row_container,
        "row_count": len(rows),
        "queried_plate_id": plate_id,
        "auction_window_open": window_open,
    }


def digest_new_high_curve(payload: dict[str, Any], plate_id: str) -> dict[str, Any]:
    row_container, rows = extract_rows(payload)
    latest_date = ""
    latest_value = ""
    if rows:
        last = rows[-1]
        if isinstance(last, list):
            if len(last) > 0:
                latest_date = str(last[0])
            if len(last) > 1:
                latest_value = str(last[1])
        elif isinstance(last, dict):
            latest_date = str(last.get("date", last.get("Date", "")))
            latest_value = str(last.get("new_high", last.get("NewHigh", "")))
    return {
        "row_container": row_container,
        "point_count": len(rows),
        "queried_plate_id": plate_id,
        "latest_date": latest_date,
        "latest_value": latest_value,
    }


def call_with_guard(label: str, fn) -> tuple[Any, str, str]:
    try:
        return fn(), "", ""
    except Exception as exc:  # noqa: BLE001 - shadow adapter must isolate failures
        return None, type(exc).__name__, str(exc)


def fill_result(
    label: str,
    payload: Any,
    digest: dict[str, Any],
    now: dt.datetime,
    error_type: str,
    error_message: str,
    extra_downgrade_reason: str = "",
) -> EnhancementResult:
    result = base_result(label)
    if error_type:
        result["error_type"] = error_type
        result["error_message"] = error_message
        result["downgrade_reason"] = "exception"
        return result
    if not isinstance(payload, dict):
        result["error_type"] = "BadPayloadType"
        result["error_message"] = f"expected dict, got {type(payload).__name__}"
        result["downgrade_reason"] = "non_dict_payload"
        return result
    row_container, rows = extract_rows(payload)
    has_rows = bool(rows)
    degraded = bool(payload.get("_degraded", False))
    note = str(payload.get("_note", "")) if degraded else ""
    if extra_downgrade_reason and not note:
        note = extra_downgrade_reason
    result["ok"] = True
    result["degraded"] = degraded
    result["row_count"] = len(rows)
    result["freshness_class"] = classify_freshness(label, now, has_rows, degraded)
    result["key_digest"] = digest
    result["downgrade_reason"] = note
    result["payload_integrity_ok"] = validate_payload_integrity(label, digest)
    result["family_alignment_ok"] = validate_family_alignment(label, payload)
    return result


def run_sector_pankou(client: KaipanlaClient, plate_id: str, now: dt.datetime) -> EnhancementResult:
    payload, et, em = call_with_guard("get_sector_pankou", lambda: client.get_sector_pankou(plate_id))
    digest = digest_sector_pankou(payload) if isinstance(payload, dict) else {}
    return fill_result("get_sector_pankou", payload, digest, now, et, em)


def run_all_sector_interval(client: KaipanlaClient, report_date: str, now: dt.datetime) -> EnhancementResult:
    start_date = iso_date(report_date)
    end_date = iso_date(report_date)
    payload, et, em = call_with_guard(
        "get_all_sector_interval",
        lambda: client.get_all_sector_interval(start_date, end_date),
    )
    digest = digest_all_sector_interval(payload, start_date, end_date) if isinstance(payload, dict) else {}
    return fill_result("get_all_sector_interval", payload, digest, now, et, em)


def run_auction_history(client: KaipanlaClient, stock_id: str, report_date: str, now: dt.datetime) -> EnhancementResult:
    try:
        resolved_stock_id, resolved_day, payload = resolve_auction_history_probe(client, stock_id, report_date)
        et = ""
        em = ""
    except Exception as exc:  # noqa: BLE001 - shadow adapter must isolate failures
        payload = None
        resolved_stock_id = stock_id
        resolved_day = report_date
        et = type(exc).__name__
        em = str(exc)
    digest = digest_auction_history(payload, resolved_stock_id, resolved_day) if isinstance(payload, dict) else {}
    return fill_result("get_auction_history", payload, digest, now, et, em)


def run_sector_stock_auction(client: KaipanlaClient, plate_id: str, now: dt.datetime) -> EnhancementResult:
    window_open = is_auction_window_open(now)
    payload, et, em = call_with_guard(
        "get_sector_stock_auction",
        lambda: client.get_sector_stock_auction(plate_id),
    )
    digest = digest_sector_stock_auction(payload, plate_id, window_open) if isinstance(payload, dict) else {}
    extra = "" if window_open else "outside_auction_window"
    return fill_result("get_sector_stock_auction", payload, digest, now, et, em, extra_downgrade_reason=extra)


def run_new_high_curve(client: KaipanlaClient, plate_id: str, now: dt.datetime) -> EnhancementResult:
    payload, et, em = call_with_guard(
        "get_new_high_curve",
        lambda: client.get_new_high_curve(plate_id, 360),
    )
    digest = digest_new_high_curve(payload, plate_id) if isinstance(payload, dict) else {}
    return fill_result("get_new_high_curve", payload, digest, now, et, em)


def run_all(client: KaipanlaClient, plate_id: str, stock_id: str, report_date: str, now: dt.datetime) -> list[EnhancementResult]:
    return [
        run_sector_pankou(client, plate_id, now),
        run_all_sector_interval(client, report_date, now),
        run_auction_history(client, stock_id, report_date, now),
        run_sector_stock_auction(client, plate_id, now),
        run_new_high_curve(client, plate_id, now),
    ]


def build_summary(results: list[EnhancementResult]) -> dict[str, Any]:
    ready = [r for r in results if r["ok"] and not r["error_type"]]
    failed = [r for r in results if r["error_type"]]
    payload_integrity_ok = all(r["payload_integrity_ok"] for r in results)
    family_alignment_ok = all(r["family_alignment_ok"] for r in ready) if ready else False
    freshness_classes = {r["freshness_class"] for r in results}
    valid_freshness = {"live", "same_day_closed", "history_ok", "degraded", "empty"}
    freshness_consistency_ok = freshness_classes.issubset(valid_freshness)
    ai_prompt_locked = all(not r["ai_prompt_allowed"] for r in results)
    production_locked = all(not r["production_action_allowed"] for r in results)
    capability_calibrated = all(
        r["capability_id"] == CAPABILITY_BY_LABEL.get(r["label"], "") for r in results
    )
    family_calibrated = all(
        r["family"] == FAMILY_BY_LABEL.get(r["label"], "") for r in results
    )
    return {
        "ready_count": len(ready),
        "blocked_count": 0,
        "failed_count": len(failed),
        "labels_total": len(results),
        "labels_ok": [r["label"] for r in ready],
        "labels_failed": [r["label"] for r in failed],
        "freshness_distribution": sorted(freshness_classes),
        "freshness_consistency_ok": freshness_consistency_ok,
        "payload_integrity_ok": payload_integrity_ok,
        "family_alignment_ok": family_alignment_ok,
        "capability_calibrated": capability_calibrated,
        "family_calibrated": family_calibrated,
        "ai_prompt_locked": ai_prompt_locked,
        "production_locked": production_locked,
        "enhancement_contract_ok": (
            capability_calibrated
            and family_calibrated
            and ai_prompt_locked
            and production_locked
            and freshness_consistency_ok
        ),
    }


def build_report(report_date: str, plate_id: str, stock_id: str) -> EnhancementReport:
    now = beijing_now()
    client = build_client()
    results = run_all(client, plate_id, stock_id, report_date, now)
    return {
        "schema_version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "report_date": report_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "inputs": {
            "plate_id": plate_id,
            "stock_id": stock_id,
        },
        "results": results,
        "summary": build_summary(results),
        "outputs": {
            "json": str(TRACK_PATH / f"kpl_enhancement_shadow_{report_date}.json"),
            "markdown": str(OUTPUT_PATH / f"kpl_enhancement_shadow_{report_date}.md"),
        },
    }


def build_markdown(report: EnhancementReport) -> str:
    s = report["summary"]
    lines = [
        f"# KPL Enhancement Shadow {report['report_date']}",
        "",
        "## 结论",
        f"- ready=`{s['ready_count']}` failed=`{s['failed_count']}` total=`{s['labels_total']}`",
        f"- enhancement_contract_ok=`{s['enhancement_contract_ok']}`",
        f"- payload_integrity_ok=`{s['payload_integrity_ok']}` family_alignment_ok=`{s['family_alignment_ok']}` freshness_consistency_ok=`{s['freshness_consistency_ok']}`",
        f"- ai_prompt_locked=`{s['ai_prompt_locked']}` production_locked=`{s['production_locked']}`",
        f"- freshness_distribution=`{','.join(s['freshness_distribution'])}`",
        "",
        "## 接口逐项",
    ]
    for r in report["results"]:
        lines.append(
            f"- {r['label']} | {r['capability_id']} | family={r['family']} | "
            f"ok={r['ok']} | degraded={r['degraded']} | rows={r['row_count']} | "
            f"freshness={r['freshness_class']} | downgrade={r['downgrade_reason']} | "
            f"payload_ok={r['payload_integrity_ok']}"
        )
    return "\n".join(lines)


def save_report(report: EnhancementReport) -> tuple[str, str]:
    json_path = report["outputs"]["json"]
    markdown_path = report["outputs"]["markdown"]
    ok = safe_json_save(json_path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save enhancement shadow report: {json_path}")
    markdown_target = Path(markdown_path)
    markdown_target.parent.mkdir(parents=True, exist_ok=True)
    markdown_tmp = markdown_target.with_suffix(markdown_target.suffix + ".tmp")
    markdown_tmp.write_text(build_markdown(report), encoding="utf-8")
    markdown_tmp.replace(markdown_target)
    return json_path, markdown_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    report_date = str(args.date) if args.date else beijing_today_compact()
    report = build_report(report_date, str(args.plate_id), str(args.stock_id))
    json_path, markdown_path = save_report(report)
    s = report["summary"]
    log(
        "KPL enhancement shadow saved "
        f"json={json_path} markdown={markdown_path} "
        f"ready={s['ready_count']}/{s['labels_total']} "
        f"contract_ok={s['enhancement_contract_ok']}",
        module=MODULE,
    )
    print(json_path)
    print(markdown_path)
    return 0 if s["enhancement_contract_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
