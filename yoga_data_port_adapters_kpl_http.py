#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only KPL HTTP data port adapter.

This adapter wraps only the KPL HTTP endpoints that have live smoke evidence.
It writes track evidence and does not change strategy inputs, relay routes,
AI prompts, Socket behavior, or production decisions.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from kaipanla_client import HOST_L2, KaipanlaClient
from yoga_data_port_registry import get_port_capability_by_family


MODULE = "KPLHTTPDataPort"
TRACK_PATH = BASE_PATH / "track"
STOCK_ID_PATTERN = re.compile(r"^\d{6}$")
AUTO_STOCK_ID = "AUTO"


def suppress_kpl_client_logs() -> None:
    logging.getLogger("kaipanla").disabled = True


class EndpointSummary(TypedDict):
    label: str
    capability_id: str
    serve_api: str
    atomic_family: str
    source_family: str
    ok: bool
    degraded: bool
    row_container: str
    row_count: int
    effective_rows: int
    watermark_only: bool
    selected_stock_id: str
    freshness_class: str
    error_type: str
    error_message: str
    sample_preview: str


class SmokeAcceptance(TypedDict):
    events_path: str
    total_event_count: int
    success_count: int
    failure_count: int
    success_ratio_today: float
    latest_two_smokes_successful: bool
    latest_two_success_times: list[str]
    required_success_count: int


class AdapterReport(TypedDict):
    schema_version: int
    generated_at: str
    generated_at_epoch: int
    source_family: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    constraints: dict[str, bool]
    decision_record: str
    requested_stock_id: str
    selected_stock_id: str
    selected_stock_source: str
    endpoints: list[EndpointSummary]
    smoke_acceptance: SmokeAcceptance
    summary: dict[str, Any]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only KPL HTTP data-port evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--stock-id", required=True, help="Six-digit stock id or AUTO")
    return parser.parse_args(argv)


def normalize_stock_id(raw_stock_id: str) -> str | None:
    stock_id = raw_stock_id.strip().upper()
    if stock_id == AUTO_STOCK_ID:
        return None
    if "." in stock_id:
        stock_id = stock_id.split(".", maxsplit=1)[0]
    if not STOCK_ID_PATTERN.fullmatch(stock_id):
        raise ValueError("--stock-id must be AUTO or a six-digit stock id")
    return stock_id


def extract_rows(data: Any) -> tuple[str, list[Any]]:
    if not isinstance(data, dict):
        return "", []
    for key in ("list", "List", "info", "Info", "data", "Data", "bid", "Bid"):
        rows = data.get(key)
        if isinstance(rows, list):
            return key, rows
    return "", []


def is_watermark_row(row: Any) -> bool:
    if isinstance(row, list):
        values = {str(value).strip() for value in row if str(value).strip()}
        return bool(values) and values == {"kaipanla.com"}
    if isinstance(row, dict):
        values = {str(value).strip() for value in row.values() if str(value).strip()}
        return bool(values) and values == {"kaipanla.com"}
    return str(row).strip() == "kaipanla.com"


def count_effective_rows(rows: list[Any]) -> int:
    return sum(1 for row in rows if not is_watermark_row(row))


def string_value(value: Any) -> str:
    return str(value).strip().upper()


def extract_stock_id_from_row(row: Any) -> str | None:
    if isinstance(row, list):
        for value in row:
            text = string_value(value)
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
            if len(text) >= 6 and STOCK_ID_PATTERN.fullmatch(text[:6]):
                return text[:6]
    if isinstance(row, dict):
        for key in ("code", "Code", "StockID", "stock_id"):
            text = string_value(row.get(key, ""))
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
            if len(text) >= 6 and STOCK_ID_PATTERN.fullmatch(text[:6]):
                return text[:6]
        for value in row.values():
            text = string_value(value)
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
    return None


def pick_stock_id(rows: list[Any], source: str) -> tuple[str, str]:
    for row in rows:
        if is_watermark_row(row):
            continue
        stock_id = extract_stock_id_from_row(row)
        if stock_id:
            return stock_id, source
    return "", ""


def request_morning_bidding_list(client: KaipanlaClient) -> Any:
    return client._request(  # noqa: SLF001 - adapter bypasses wrapper cache for independent evidence
        HOST_L2,
        {
            "Order": "1",
            "a": "MorningBiddingList",
            "st": "60",
            "c": "HomeDingPan",
            "Index": "0",
            "PidType": "0",
            "apiv": "w41",
            "Type": "4",
        },
        cache_key=None,
        cache_ttl=0,
    )


def request_limitup_performance(client: KaipanlaClient) -> Any:
    return client._request(  # noqa: SLF001 - adapter bypasses wrapper cache for independent evidence
        HOST_L2,
        {
            "a": "DailyLimitPerformance",
            "st": "2000",
            "c": "HomeDingPan",
            "PidType": "1",
            "Type": "4",
            "Order": "0",
            "Index": "0",
            "PhoneOSNew": "1",
            "apiv": "w39",
        },
        cache_key=None,
        cache_ttl=0,
    )


def request_stock_bid(client: KaipanlaClient, stock_id: str) -> Any:
    return client._request(  # noqa: SLF001 - adapter bypasses wrapper cache for independent evidence
        HOST_L2,
        {
            "a": "GetStockBid",
            "c": "StockL2Data",
            "apiv": "w41",
            "StockID": stock_id,
        },
        cache_key=None,
        cache_ttl=0,
    )


def classify_freshness(generated_at: dt.datetime, has_effective_rows: bool) -> str:
    if not has_effective_rows:
        return "empty"
    market_open = generated_at.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = generated_at.replace(hour=15, minute=0, second=0, microsecond=0)
    if market_open <= generated_at <= market_close:
        return "live"
    if generated_at.date() == dt.datetime.now().date():
        return "same_day_closed"
    return "unknown"


def sample_preview(rows: list[Any], data: Any) -> str:
    if rows:
        return str(rows[0])[:220]
    return str(data)[:220]


def endpoint_summary(
    label: str,
    atomic_family: str,
    data: Any,
    selected_stock_id: str,
    generated_at: dt.datetime,
) -> EndpointSummary:
    capability = get_port_capability_by_family(atomic_family)
    row_container, rows = extract_rows(data)
    effective_rows = count_effective_rows(rows)
    has_effective_rows = effective_rows > 0
    is_dict = isinstance(data, dict)
    degraded = bool(data.get("_degraded", False)) if is_dict else True
    watermark_only = bool(rows) and not has_effective_rows
    error_type = "" if is_dict else type(data).__name__
    error_message = "" if is_dict else "KPL HTTP client returned non-dict payload"
    return {
        "label": label,
        "capability_id": capability.capability_id,
        "serve_api": capability.serve_api,
        "atomic_family": atomic_family,
        "source_family": capability.source_family,
        "ok": is_dict,
        "degraded": degraded,
        "row_container": row_container,
        "row_count": len(rows),
        "effective_rows": effective_rows,
        "watermark_only": watermark_only,
        "selected_stock_id": selected_stock_id,
        "freshness_class": classify_freshness(generated_at, has_effective_rows),
        "error_type": error_type,
        "error_message": error_message,
        "sample_preview": sample_preview(rows, data),
    }


def is_endpoint_payload_ready(endpoint: EndpointSummary) -> bool:
    return (
        bool(endpoint["ok"])
        and not bool(endpoint["degraded"])
        and int(endpoint["effective_rows"]) > 0
        and not bool(endpoint["watermark_only"])
    )


def is_endpoint_live_ready(endpoint: EndpointSummary) -> bool:
    return is_endpoint_payload_ready(endpoint) and str(endpoint["freshness_class"]) == "live"


def is_endpoint_same_day_closed_ready(endpoint: EndpointSummary) -> bool:
    return is_endpoint_payload_ready(endpoint) and str(endpoint["freshness_class"]) == "same_day_closed"


def today_compact(generated_at: dt.datetime) -> str:
    return generated_at.strftime("%Y%m%d")


def is_successful_smoke_event(event: dict[str, Any]) -> bool:
    diagnostics = event.get("diagnostics", [])
    if not isinstance(diagnostics, list) or not diagnostics:
        return False
    diagnostics_ok = all(
        isinstance(item, dict)
        and bool(item.get("dns_ok"))
        and bool(item.get("raw_http_ok"))
        and bool(item.get("client_ok"))
        for item in diagnostics
    )
    return diagnostics_ok and bool(event.get("all_effective", False))


def load_smoke_acceptance(report_date: str) -> SmokeAcceptance:
    events_path = TRACK_PATH / f"kpl_http_realtime_smoke_events_{report_date}.jsonl"
    events: list[dict[str, Any]] = []
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise TypeError(f"expected JSON object in {events_path}")
            events.append(payload)
    statuses = [is_successful_smoke_event(event) for event in events]
    success_count = sum(1 for status in statuses if status)
    failure_count = len(statuses) - success_count
    latest_two_smokes_successful = len(statuses) >= 2 and statuses[-2:] == [True, True]
    latest_two_success_times = [
        str(event.get("generated_at", ""))
        for event in events[-2:]
        if is_successful_smoke_event(event)
    ]
    return {
        "events_path": str(events_path),
        "total_event_count": len(events),
        "success_count": success_count,
        "failure_count": failure_count,
        "success_ratio_today": round(success_count / len(statuses), 4) if statuses else 0.0,
        "latest_two_smokes_successful": latest_two_smokes_successful,
        "latest_two_success_times": latest_two_success_times,
        "required_success_count": 2,
    }


def build_summary(endpoints: list[EndpointSummary], smoke_acceptance: SmokeAcceptance) -> dict[str, Any]:
    endpoint_payload_ready = all(is_endpoint_payload_ready(endpoint) for endpoint in endpoints)
    endpoint_live_ready = all(is_endpoint_live_ready(endpoint) for endpoint in endpoints)
    endpoint_same_day_closed_ready = all(is_endpoint_same_day_closed_ready(endpoint) for endpoint in endpoints)
    latest_two_smokes_successful = bool(smoke_acceptance["latest_two_smokes_successful"])
    read_only_port_ready_live = endpoint_live_ready and latest_two_smokes_successful
    read_only_port_ready_same_day_closed = endpoint_same_day_closed_ready and latest_two_smokes_successful
    freshness_scope = "not_ready"
    if read_only_port_ready_live:
        freshness_scope = "live"
    elif read_only_port_ready_same_day_closed:
        freshness_scope = "same_day_closed"
    return {
        "read_only_port_ready": read_only_port_ready_live,
        "read_only_port_ready_live": read_only_port_ready_live,
        "read_only_port_ready_same_day_closed": read_only_port_ready_same_day_closed,
        "endpoint_ready": endpoint_live_ready,
        "endpoint_payload_ready": endpoint_payload_ready,
        "endpoint_live_ready": endpoint_live_ready,
        "endpoint_same_day_closed_ready": endpoint_same_day_closed_ready,
        "endpoint_count": len(endpoints),
        "ready_endpoint_count": sum(1 for endpoint in endpoints if is_endpoint_live_ready(endpoint)),
        "payload_ready_endpoint_count": sum(1 for endpoint in endpoints if is_endpoint_payload_ready(endpoint)),
        "live_ready_endpoint_count": sum(1 for endpoint in endpoints if is_endpoint_live_ready(endpoint)),
        "same_day_closed_ready_endpoint_count": sum(
            1 for endpoint in endpoints if is_endpoint_same_day_closed_ready(endpoint)
        ),
        "freshness_scope": freshness_scope,
        "latest_two_http_smokes_successful": latest_two_smokes_successful,
        "success_ratio_today": smoke_acceptance["success_ratio_today"],
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "socket_route_status": "paused",
        "socket_blocks_http_port": False,
    }


def build_report(raw_stock_id: str) -> AdapterReport:
    generated_at_dt = dt.datetime.now()
    generated_at = generated_at_dt.isoformat(timespec="seconds")
    report_date = today_compact(generated_at_dt)
    output_path = TRACK_PATH / f"kpl_http_data_port_{report_date}.json"
    audit_path = TRACK_PATH / f"kpl_http_data_port_{report_date}.jsonl"
    requested_stock_id = raw_stock_id.strip().upper()
    requested_normalized_stock_id = normalize_stock_id(requested_stock_id)

    suppress_kpl_client_logs()
    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001 - keep adapter bounded
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001 - avoid long stalls

    morning_data = request_morning_bidding_list(client)
    morning_container, morning_rows = extract_rows(morning_data)
    selected_stock_id = requested_normalized_stock_id or ""
    selected_stock_source = "argument" if selected_stock_id else ""
    if not selected_stock_id:
        selected_stock_id, selected_stock_source = pick_stock_id(
            morning_rows,
            f"morning_bidding_list:{morning_container}",
        )

    limitup_data = request_limitup_performance(client)
    if not selected_stock_id:
        limitup_container, limitup_rows = extract_rows(limitup_data)
        selected_stock_id, selected_stock_source = pick_stock_id(
            limitup_rows,
            f"daily_limit_performance:{limitup_container}",
        )

    if selected_stock_id:
        stock_bid_data: Any = request_stock_bid(client, selected_stock_id)
    else:
        stock_bid_data = {
            "bid": [],
            "_degraded": True,
            "_note": "stock_id_not_available_from_http_payloads",
        }

    endpoints = [
        endpoint_summary("morning_bidding_list", "auction", morning_data, "", generated_at_dt),
        endpoint_summary("daily_limit_performance", "radar_limit", limitup_data, "", generated_at_dt),
        endpoint_summary("get_stock_bid", "auction", stock_bid_data, selected_stock_id, generated_at_dt),
    ]
    smoke_acceptance = load_smoke_acceptance(report_date)
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "generated_at_epoch": int(time.time()),
        "source_family": "kpl_http",
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "constraints": {
            "strategy_inputs_not_changed": True,
            "ai_prompts_not_changed": True,
            "relay_routes_not_changed": True,
            "socket_route_paused": True,
            "socket_not_acceptance_blocker": True,
            "socket_not_used_as_source": True,
            "http_parameters_not_changed": True,
            "adapter_cache_bypassed": True,
            "read_only_port_ready_requires_live_freshness": True,
            "same_day_closed_has_separate_ready_flag": True,
        },
        "decision_record": str(BASE_PATH / "docs" / "kpl_socket_pause_decision_20260513.md"),
        "requested_stock_id": requested_stock_id,
        "selected_stock_id": selected_stock_id,
        "selected_stock_source": selected_stock_source,
        "endpoints": endpoints,
        "smoke_acceptance": smoke_acceptance,
        "summary": build_summary(endpoints, smoke_acceptance),
        "outputs": {
            "report_json": str(output_path),
            "audit_jsonl": str(audit_path),
        },
    }


def append_audit_row(report: AdapterReport) -> None:
    audit_path = report["outputs"]["audit_jsonl"]
    row = {
        "generated_at": report["generated_at"],
        "generated_at_epoch": report["generated_at_epoch"],
        "source_family": report["source_family"],
        "evidence_only": report["evidence_only"],
        "production_behavior_changed": report["production_behavior_changed"],
        "promotion_use_allowed": report["promotion_use_allowed"],
        "requested_stock_id": report["requested_stock_id"],
        "selected_stock_id": report["selected_stock_id"],
        "selected_stock_source": report["selected_stock_source"],
        "smoke_acceptance": report["smoke_acceptance"],
        "summary": report["summary"],
        "endpoint_labels": [endpoint["label"] for endpoint in report["endpoints"]],
        "report_json": report["outputs"]["report_json"],
    }
    Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def save_report(report: AdapterReport) -> str:
    output_path = report["outputs"]["report_json"]
    ok = safe_json_save(output_path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save KPL HTTP data port report: {output_path}")
    append_audit_row(report)
    return output_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    report = build_report(str(args.stock_id))
    output_path = save_report(report)
    summary = report["summary"]
    log(
        "KPL HTTP data port evidence saved "
        f"output={output_path} "
        f"read_only_port_ready={summary['read_only_port_ready']} "
        f"read_only_port_ready_same_day_closed={summary['read_only_port_ready_same_day_closed']} "
        f"ready_endpoint_count={summary['ready_endpoint_count']} "
        f"socket_route_status={summary['socket_route_status']}",
        module=MODULE,
    )
    print(output_path)
    if not bool(summary["read_only_port_ready"]) and not bool(summary["read_only_port_ready_same_day_closed"]):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
