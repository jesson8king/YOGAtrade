#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only KPL market-macro and intraday-main-flow shadow adapter.

This adapter probes a small set of existing KaipanlaClient wrappers and writes
shadow evidence only. It does not alter strategy inputs, AI prompts, relay
routing, or production decisions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from kaipanla_client import KaipanlaClient


MODULE = "KPLMacroFlowShadow"
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
FALLBACK_STOCK_ID = "600519"

CAPABILITY_BY_LABEL: dict[str, str] = {
    "get_global_indices": "market_macro_now",
    "get_market_volume": "market_macro_now",
    "get_northbound": "market_macro_now",
    "get_stock_main_flow": "intraday_main_flow_now",
    "get_stock_main_monitor": "intraday_main_flow_now",
    "get_red_ball": "intraday_main_flow_now",
}

FAMILY_BY_LABEL: dict[str, str] = {
    "get_global_indices": "market_macro",
    "get_market_volume": "market_macro",
    "get_northbound": "market_macro",
    "get_stock_main_flow": "intraday_main_flow",
    "get_stock_main_monitor": "intraday_main_flow",
    "get_red_ball": "intraday_main_flow",
}

TEMPORAL_SCOPE_BY_LABEL: dict[str, str] = {
    "get_global_indices": "realtime",
    "get_market_volume": "same_day_context",
    "get_northbound": "realtime",
    "get_stock_main_flow": "realtime",
    "get_stock_main_monitor": "realtime",
    "get_red_ball": "realtime",
}


class ShadowResult(TypedDict):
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
    ai_prompt_allowed: bool
    production_action_allowed: bool
    error_type: str
    error_message: str


class ShadowReport(TypedDict):
    schema_version: int
    generated_at: str
    report_date: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    inputs: dict[str, str]
    results: list[ShadowResult]
    summary: dict[str, Any]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build KPL market-macro and main-flow shadow evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Report date YYYYMMDD, default Beijing today.")
    parser.add_argument("--stock-id", default=FALLBACK_STOCK_ID, help="Six-digit stock id.")
    return parser.parse_args(argv)


def beijing_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def beijing_today_compact() -> str:
    return beijing_now().strftime("%Y%m%d")


def suppress_client_logs() -> None:
    for name in ("kaipanla_client", "urllib3", "urllib3.connectionpool"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.ERROR)
        logger.propagate = False


def build_client() -> KaipanlaClient:
    suppress_client_logs()
    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001
    return client


def base_result(label: str) -> ShadowResult:
    return {
        "label": label,
        "capability_id": CAPABILITY_BY_LABEL[label],
        "family": FAMILY_BY_LABEL[label],
        "temporal_scope": TEMPORAL_SCOPE_BY_LABEL[label],
        "ok": False,
        "degraded": True,
        "row_count": 0,
        "freshness_class": "empty",
        "latest_time": "",
        "key_digest": {},
        "downgrade_reason": "",
        "payload_integrity_ok": False,
        "ai_prompt_allowed": False,
        "production_action_allowed": False,
        "error_type": "",
        "error_message": "",
    }


def call_guard(fn: Any) -> tuple[Any, str, str]:
    try:
        return fn(), "", ""
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__, str(exc)


def payload_errcode(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    value = payload.get("errcode", payload.get("ErrorCode", ""))
    return str(value).strip()


def payload_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("msg", "message", "reason", "_note"):
        value = payload.get(key)
        if value is not None:
            text = str(value).strip()
            if text:
                return text
    return ""


def extract_rows(payload: Any) -> tuple[str, list[Any]]:
    if not isinstance(payload, dict):
        return "", []
    for key in ("list", "List", "data", "Data", "info", "Info", "trend", "bid"):
        value = payload.get(key)
        if isinstance(value, list):
            return key, value
    return "", []


def safe_first_row_keys(rows: list[Any]) -> list[str]:
    if not rows:
        return []
    first = rows[0]
    if isinstance(first, dict):
        return [str(key) for key in list(first.keys())[:6]]
    if isinstance(first, list):
        return [f"col_{index}" for index in range(min(6, len(first)))]
    return []


def infer_latest_time(payload: Any, rows: list[Any]) -> str:
    if isinstance(payload, dict):
        for key in ("time", "Time", "date", "Date", "_date"):
            value = payload.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    if rows:
        first = rows[-1]
        if isinstance(first, dict):
            for key in ("time", "Time", "date", "Date"):
                value = first.get(key)
                if value is not None and str(value).strip():
                    return str(value).strip()
        if isinstance(first, list) and first:
            text = str(first[0]).strip()
            if text:
                return text
    return ""


def classify_freshness(now: dt.datetime, payload: Any, row_count: int, degraded: bool) -> str:
    if row_count <= 0 and not isinstance(payload, dict):
        return "empty"
    if degraded:
        if isinstance(payload, dict) and str(payload.get("_date", "")).strip():
            return "same_day_closed"
        return "degraded"
    market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if market_open <= now <= market_close:
        return "live"
    return "same_day_closed"


def digest_global_indices(payload: Any) -> tuple[int, dict[str, Any]]:
    _, rows = extract_rows(payload)
    return len(rows), {
        "row_container": "list",
        "row_count": len(rows),
        "first_field_keys": safe_first_row_keys(rows),
    }


def digest_market_volume(payload: Any) -> tuple[int, dict[str, Any]]:
    if not isinstance(payload, dict):
        return 0, {}
    return 1, {
        "raw_keys": list(payload.keys())[:8],
        "date": str(payload.get("_date", payload.get("Date", ""))),
        "note": str(payload.get("_note", "")),
    }


def digest_northbound(payload: Any) -> tuple[int, dict[str, Any]]:
    _, rows = extract_rows(payload)
    if rows:
        return len(rows), {
            "row_container": "list",
            "row_count": len(rows),
            "first_field_keys": safe_first_row_keys(rows),
        }
    if isinstance(payload, dict):
        return 1, {"raw_keys": list(payload.keys())[:8]}
    return 0, {}


def digest_stock_main_flow(payload: Any) -> tuple[int, dict[str, Any]]:
    if not isinstance(payload, dict):
        return 0, {}
    _, rows = extract_rows(payload)
    return len(rows), {
        "row_count": len(rows),
        "raw_keys": list(payload.keys())[:8],
        "first_field_keys": safe_first_row_keys(rows),
    }


def digest_stock_main_monitor(payload: Any) -> tuple[int, dict[str, Any]]:
    _, rows = extract_rows(payload)
    return len(rows), {
        "row_count": len(rows),
        "first_field_keys": safe_first_row_keys(rows),
    }


def digest_red_ball(payload: Any) -> tuple[int, dict[str, Any]]:
    if not isinstance(payload, dict):
        return 0, {}
    _, rows = extract_rows(payload)
    return len(rows), {
        "row_count": len(rows),
        "raw_keys": list(payload.keys())[:8],
        "first_field_keys": safe_first_row_keys(rows),
    }


def fill_result(label: str, payload: Any, row_count: int, digest: dict[str, Any], now: dt.datetime, error_type: str, error_message: str) -> ShadowResult:
    result = base_result(label)
    if error_type:
        result["error_type"] = error_type
        result["error_message"] = error_message
        result["downgrade_reason"] = "exception"
        return result
    errcode = payload_errcode(payload)
    degraded_reasons: list[str] = []
    if errcode not in ("", "0", "None"):
        degraded_reasons.append(f"errcode:{errcode}")
    if isinstance(payload, dict) and bool(payload.get("_degraded", False)):
        degraded_reasons.append("provider_marked_degraded")
    if row_count <= 0:
        degraded_reasons.append("no_rows")
    message = payload_message(payload)
    if message:
        lowered = message.lower()
        if "token" in lowered or "付费" in message or "订阅" in message:
            degraded_reasons.append("permission_or_token")
    degraded = bool(degraded_reasons)
    result["ok"] = True
    result["degraded"] = degraded
    result["row_count"] = row_count
    result["freshness_class"] = classify_freshness(now, payload, row_count, degraded)
    result["latest_time"] = infer_latest_time(payload, extract_rows(payload)[1])
    result["key_digest"] = digest
    result["downgrade_reason"] = ",".join(degraded_reasons)
    result["payload_integrity_ok"] = bool(digest)
    return result


def run_global_indices(client: KaipanlaClient, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(client.get_global_indices)
    row_count, digest = digest_global_indices(payload)
    return fill_result("get_global_indices", payload, row_count, digest, now, error_type, error_message)


def run_market_volume(client: KaipanlaClient, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(client.get_market_volume)
    row_count, digest = digest_market_volume(payload)
    return fill_result("get_market_volume", payload, row_count, digest, now, error_type, error_message)


def run_northbound(client: KaipanlaClient, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(client.get_northbound)
    row_count, digest = digest_northbound(payload)
    return fill_result("get_northbound", payload, row_count, digest, now, error_type, error_message)


def run_stock_main_flow(client: KaipanlaClient, stock_id: str, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(lambda: client.get_stock_main_flow(stock_id))
    row_count, digest = digest_stock_main_flow(payload)
    return fill_result("get_stock_main_flow", payload, row_count, digest, now, error_type, error_message)


def run_stock_main_monitor(client: KaipanlaClient, stock_id: str, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(lambda: client.get_stock_main_monitor(stock_id))
    row_count, digest = digest_stock_main_monitor(payload)
    return fill_result("get_stock_main_monitor", payload, row_count, digest, now, error_type, error_message)


def run_red_ball(client: KaipanlaClient, stock_id: str, now: dt.datetime) -> ShadowResult:
    payload, error_type, error_message = call_guard(lambda: client.get_red_ball(stock_id))
    row_count, digest = digest_red_ball(payload)
    return fill_result("get_red_ball", payload, row_count, digest, now, error_type, error_message)


def build_summary(results: list[ShadowResult]) -> dict[str, Any]:
    ready = [item for item in results if item["ok"] and not item["degraded"] and not item["error_type"]]
    degraded = [item for item in results if item["ok"] and item["degraded"] and not item["error_type"]]
    failed = [item for item in results if item["error_type"]]
    capability_buckets: dict[str, dict[str, int]] = {}
    for item in results:
        bucket = capability_buckets.setdefault(item["capability_id"], {"ready": 0, "degraded": 0, "failed": 0})
        if item["error_type"]:
            bucket["failed"] += 1
        elif item["degraded"]:
            bucket["degraded"] += 1
        else:
            bucket["ready"] += 1
    return {
        "ready_count": len(ready),
        "degraded_count": len(degraded),
        "failed_count": len(failed),
        "labels_total": len(results),
        "labels_ready": [item["label"] for item in ready],
        "labels_degraded": [item["label"] for item in degraded],
        "labels_failed": [item["label"] for item in failed],
        "capability_status": capability_buckets,
        "shadow_contract_ok": all(not item["ai_prompt_allowed"] and not item["production_action_allowed"] for item in results),
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
    }


def build_markdown(report: ShadowReport) -> str:
    summary = report["summary"]
    lines = [
        f"# KPL Macro Flow Shadow {report['report_date']}",
        "",
        "## Summary",
        f"- ready=`{summary['ready_count']}` degraded=`{summary['degraded_count']}` failed=`{summary['failed_count']}` total=`{summary['labels_total']}`",
        f"- shadow_contract_ok=`{summary['shadow_contract_ok']}`",
        "",
        "## Results",
    ]
    for item in report["results"]:
        lines.append(
            f"- {item['label']} | capability={item['capability_id']} | ok={item['ok']} | degraded={item['degraded']} | rows={item['row_count']} | freshness={item['freshness_class']} | downgrade={item['downgrade_reason']}"
        )
    return "\n".join(lines)


def build_report(report_date: str, stock_id: str) -> ShadowReport:
    now = beijing_now()
    client = build_client()
    results = [
        run_global_indices(client, now),
        run_market_volume(client, now),
        run_northbound(client, now),
        run_stock_main_flow(client, stock_id, now),
        run_stock_main_monitor(client, stock_id, now),
        run_red_ball(client, stock_id, now),
    ]
    return {
        "schema_version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "report_date": report_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "inputs": {
            "stock_id": stock_id,
        },
        "results": results,
        "summary": build_summary(results),
        "outputs": {
            "json": str(TRACK_PATH / f"kpl_macro_flow_shadow_{report_date}.json"),
            "markdown": str(OUTPUT_PATH / f"kpl_macro_flow_shadow_{report_date}.md"),
        },
    }


def save_report(report: ShadowReport) -> tuple[str, str]:
    json_path = report["outputs"]["json"]
    markdown_path = report["outputs"]["markdown"]
    if not safe_json_save(json_path, report, atomic=True):
        raise RuntimeError(f"failed to save macro-flow shadow report: {json_path}")
    markdown_target = Path(markdown_path)
    markdown_target.parent.mkdir(parents=True, exist_ok=True)
    markdown_tmp = markdown_target.with_suffix(markdown_target.suffix + ".tmp")
    markdown_tmp.write_text(build_markdown(report), encoding="utf-8")
    markdown_tmp.replace(markdown_target)
    return json_path, markdown_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    report_date = str(args.date) if args.date else beijing_today_compact()
    report = build_report(report_date, str(args.stock_id))
    json_path, markdown_path = save_report(report)
    summary = report["summary"]
    log(
        "kpl macro-flow shadow saved "
        f"json={json_path} markdown={markdown_path} "
        f"ready={summary['ready_count']} degraded={summary['degraded_count']} failed={summary['failed_count']}",
        module=MODULE,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
