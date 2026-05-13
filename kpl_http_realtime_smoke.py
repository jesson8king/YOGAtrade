#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KPL HTTP realtime smoke probe for high-value market interfaces.

Goal:
- verify MorningBiddingList, DailyLimitPerformance, and GetStockBid with live HTTP responses
- reuse existing KaipanlaClient wrappers and auth flow
- persist evidence under track/ only
- avoid touching any strategy, AI, or production routing logic
"""

from __future__ import annotations

import datetime
import json
import os
import re
import socket
import tempfile
import time
from typing import Any, Dict, List, Optional, TypedDict
from urllib.parse import urlparse

import requests

from kaipanla_client import BASE_PATH as KPL_API_PATH, HEADERS, HOST_L2, KaipanlaClient
from yoga_runtime import write_task_status


BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_DIR = os.path.join(BASE_PATH, "track")
STOCK_ID_PATTERN = re.compile(r"^\d{6}$")


class ProbeResult(TypedDict):
    label: str
    ok: bool
    degraded: bool
    note: str
    failure_layer: str
    error_type: str
    error_message: str
    row_container: str
    row_count: int
    effective_rows: int
    watermark_only: bool
    errcode: Optional[str]
    top_keys: List[str]
    sample_preview: Optional[str]
    selected_stock_id: Optional[str]
    selected_stock_source: Optional[str]


class DiagnosticResult(TypedDict):
    label: str
    host: str
    dns_ok: bool
    dns_error_type: str
    dns_error_message: str
    dns_addresses: List[str]
    raw_http_ok: bool
    raw_http_status_code: int
    raw_http_body_kind: str
    raw_http_errcode: str
    raw_http_error_type: str
    raw_http_error_message: str
    client_ok: bool
    client_returned_none: bool
    client_error_type: str
    client_error_message: str


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _today() -> str:
    return _now().strftime("%Y%m%d")


def _output_path() -> str:
    return os.path.join(TRACK_DIR, f"kpl_http_realtime_smoke_{_today()}.json")


def _events_path() -> str:
    return os.path.join(TRACK_DIR, f"kpl_http_realtime_smoke_events_{_today()}.jsonl")


def _sample_preview(rows: List[Any], data: Dict[str, Any]) -> Optional[str]:
    if rows:
        return str(rows[0])[:220]
    return str(data)[:220]


def _extract_rows(data: Dict[str, Any]) -> tuple[str, List[Any]]:
    for key in ("list", "List", "info", "Info", "data", "Data", "bid", "Bid"):
        rows = data.get(key)
        if isinstance(rows, list):
            return key, rows
    return "", []


def _host_name(host: str) -> str:
    return str(urlparse(host).hostname or host.replace("https://", "").replace("http://", ""))


def _dns_probe(host: str) -> tuple[bool, str, str, List[str]]:
    try:
        infos = socket.getaddrinfo(_host_name(host), 443, proto=socket.IPPROTO_TCP)
        addresses = sorted({str(item[4][0]) for item in infos})
        return True, "", "", addresses
    except Exception as exc:
        return False, type(exc).__name__, str(exc), []


def _raw_http_probe(client: KaipanlaClient, host: str, params: Dict[str, str]) -> tuple[bool, int, str, str, str, str]:
    param_str = "&".join(f"{key}={value}" for key, value in params.items())
    url = f"{host}{KPL_API_PATH}?{param_str}&{client._auth_params()}&"  # noqa: SLF001 - smoke bypasses client cache
    try:
        response = requests.post(url, headers=HEADERS, timeout=5)
    except Exception as exc:
        return False, 0, "", "", type(exc).__name__, _sanitize_error_message(exc)

    raw_body = (response.text or "").strip()
    if not raw_body:
        return False, int(response.status_code), "empty", "", "", ""
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return False, int(response.status_code), "non_json", "", "", ""
    if not isinstance(payload, dict):
        return False, int(response.status_code), type(payload).__name__, "", "", ""
    errcode = str(payload.get("errcode", payload.get("ErrCode", "")) or "")
    rows_key, rows = _extract_rows(payload)
    body_kind = f"{rows_key}[{len(rows)}]" if rows_key else "dict"
    return errcode in ("", "0"), int(response.status_code), body_kind, errcode, "", ""


def _sanitize_error_message(exc: Exception) -> str:
    message = str(exc)
    lowered = message.lower()
    if "failed to resolve" in lowered or "nameresolutionerror" in lowered:
        return "name_resolution_error"
    if "timed out" in lowered or "timeout" in lowered:
        return "timeout"
    if "connection refused" in lowered:
        return "connection_refused"
    return type(exc).__name__


def _diagnose_endpoint(
    client: KaipanlaClient,
    label: str,
    host: str,
    params: Dict[str, str],
    client_data: Any,
) -> DiagnosticResult:
    dns_ok, dns_error_type, dns_error_message, dns_addresses = _dns_probe(host)
    raw_ok, status_code, body_kind, errcode, raw_error_type, raw_error_message = _raw_http_probe(client, host, params)
    return {
        "label": label,
        "host": _host_name(host),
        "dns_ok": dns_ok,
        "dns_error_type": dns_error_type,
        "dns_error_message": dns_error_message,
        "dns_addresses": dns_addresses,
        "raw_http_ok": raw_ok,
        "raw_http_status_code": status_code,
        "raw_http_body_kind": body_kind,
        "raw_http_errcode": errcode,
        "raw_http_error_type": raw_error_type,
        "raw_http_error_message": raw_error_message,
        "client_ok": isinstance(client_data, dict),
        "client_returned_none": client_data is None,
        "client_error_type": "",
        "client_error_message": "",
    }


def _failure_layer(data: Any, diagnostic: Optional[DiagnosticResult]) -> tuple[str, str, str]:
    if isinstance(data, dict):
        return "", "", ""
    if diagnostic and not diagnostic["dns_ok"]:
        return "network_error", diagnostic["dns_error_type"], diagnostic["dns_error_message"]
    if diagnostic and diagnostic["raw_http_error_type"]:
        return "network_error", diagnostic["raw_http_error_type"], diagnostic["raw_http_error_message"]
    if diagnostic and diagnostic["raw_http_status_code"] != 0 and diagnostic["raw_http_body_kind"] in {"empty", "non_json"}:
        return "http_non_dict", "", diagnostic["raw_http_body_kind"]
    if data is None:
        return "client_returned_none", "NoneType", "KaipanlaClient returned None"
    return "http_non_dict", type(data).__name__, str(data)[:220]


def _is_watermark_row(row: Any) -> bool:
    if isinstance(row, list):
        values = {str(value).strip() for value in row if str(value).strip()}
        return bool(values) and values == {"kaipanla.com"}
    if isinstance(row, dict):
        values = {str(value).strip() for value in row.values() if str(value).strip()}
        return bool(values) and values == {"kaipanla.com"}
    return str(row).strip() == "kaipanla.com"


def _effective_rows(rows: List[Any]) -> int:
    return sum(1 for row in rows if not _is_watermark_row(row))


def _string_value(value: Any) -> str:
    return str(value).strip().upper()


def _extract_stock_id_from_row(row: Any) -> Optional[str]:
    if isinstance(row, list):
        for value in row:
            text = _string_value(value)
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
            if len(text) >= 6 and STOCK_ID_PATTERN.fullmatch(text[:6]):
                return text[:6]
    if isinstance(row, dict):
        for key in ("code", "Code", "StockID", "stock_id"):
            text = _string_value(row.get(key, ""))
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
            if len(text) >= 6 and STOCK_ID_PATTERN.fullmatch(text[:6]):
                return text[:6]
        for value in row.values():
            text = _string_value(value)
            if STOCK_ID_PATTERN.fullmatch(text):
                return text
    return None


def _pick_stock_id(rows: List[Any], source: str) -> tuple[Optional[str], Optional[str]]:
    for row in rows:
        if _is_watermark_row(row):
            continue
        stock_id = _extract_stock_id_from_row(row)
        if stock_id:
            return stock_id, source
    return None, None


def _build_result(
    label: str,
    data: Any,
    selected_stock_id: Optional[str],
    selected_stock_source: Optional[str],
    diagnostic: Optional[DiagnosticResult],
) -> ProbeResult:
    failure_layer, error_type, error_message = _failure_layer(data, diagnostic)
    result: ProbeResult = {
        "label": label,
        "ok": isinstance(data, dict),
        "degraded": False,
        "note": "",
        "failure_layer": failure_layer,
        "error_type": error_type,
        "error_message": error_message,
        "row_container": "",
        "row_count": 0,
        "effective_rows": 0,
        "watermark_only": False,
        "errcode": None,
        "top_keys": [],
        "sample_preview": None,
        "selected_stock_id": selected_stock_id,
        "selected_stock_source": selected_stock_source,
    }
    if not isinstance(data, dict):
        result["sample_preview"] = str(data)[:220]
        result["note"] = failure_layer or "non_dict_response"
        return result

    row_container, rows = _extract_rows(data)
    effective_rows = _effective_rows(rows)
    result["degraded"] = bool(data.get("_degraded", False))
    result["note"] = str(data.get("_note", ""))
    result["row_container"] = row_container
    result["row_count"] = len(rows)
    result["effective_rows"] = effective_rows
    result["watermark_only"] = bool(rows) and effective_rows == 0
    result["errcode"] = str(data.get("errcode", data.get("ErrCode", "")) or "")
    result["top_keys"] = sorted(str(key) for key in data.keys())
    result["sample_preview"] = _sample_preview(rows, data)
    return result


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def main() -> int:
    os.makedirs(TRACK_DIR, exist_ok=True)
    client = KaipanlaClient(os.path.join(BASE_PATH, "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001 - keep smoke bounded
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001 - avoid long stalls

    morning_data = client.get_morning_bidding_list()
    morning_params: Dict[str, str] = {
        "Order": "1",
        "a": "MorningBiddingList",
        "st": "60",
        "c": "HomeDingPan",
        "Index": "0",
        "PidType": "0",
        "apiv": "w41",
        "Type": "4",
    }
    morning_diagnostic = _diagnose_endpoint(client, "morning_bidding_list", HOST_L2, morning_params, morning_data)
    morning_container, morning_rows = _extract_rows(morning_data if isinstance(morning_data, dict) else {})
    selected_stock_id, selected_stock_source = _pick_stock_id(morning_rows, f"morning_bidding:{morning_container}")

    limitup_data = client.get_limitup_performance()
    limitup_params: Dict[str, str] = {
        "a": "DailyLimitPerformance",
        "st": "2000",
        "c": "HomeDingPan",
        "PidType": "1",
        "Type": "4",
        "Order": "0",
        "Index": "0",
        "PhoneOSNew": "1",
        "apiv": "w39",
    }
    limitup_diagnostic = _diagnose_endpoint(client, "daily_limit_performance", HOST_L2, limitup_params, limitup_data)
    if not selected_stock_id:
        limitup_container, limitup_rows = _extract_rows(limitup_data if isinstance(limitup_data, dict) else {})
        selected_stock_id, selected_stock_source = _pick_stock_id(limitup_rows, f"limitup_performance:{limitup_container}")

    if selected_stock_id:
        auction_data = client.get_auction_bid(selected_stock_id)
        auction_params: Dict[str, str] = {
            "a": "GetStockBid",
            "c": "StockL2Data",
            "apiv": "w41",
            "StockID": selected_stock_id,
        }
        auction_diagnostic: Optional[DiagnosticResult] = _diagnose_endpoint(
            client,
            "get_stock_bid",
            HOST_L2,
            auction_params,
            auction_data,
        )
    else:
        auction_data = {"bid": [], "_degraded": True, "_note": "stock_id_not_available_from_previous_payloads"}
        auction_diagnostic = None

    checks: List[ProbeResult] = [
        _build_result("morning_bidding_list", morning_data, None, None, morning_diagnostic),
        _build_result("daily_limit_performance", limitup_data, None, None, limitup_diagnostic),
        _build_result("get_stock_bid", auction_data, selected_stock_id, selected_stock_source, auction_diagnostic),
    ]
    payload: Dict[str, Any] = {
        "generated_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
        "generated_at_epoch": int(time.time()),
        "trade_date": _today(),
        "checks": checks,
        "diagnostics": [item for item in (morning_diagnostic, limitup_diagnostic, auction_diagnostic) if item],
        "selected_stock_id": selected_stock_id,
        "selected_stock_source": selected_stock_source,
    }
    payload["all_effective"] = all(
        item["ok"] and item["effective_rows"] > 0 and not item["watermark_only"] and not item["degraded"]
        for item in checks
    )
    payload["any_effective"] = any(
        item["ok"] and item["effective_rows"] > 0 and not item["watermark_only"] and not item["degraded"]
        for item in checks
    )

    latest_path = os.path.join(TRACK_DIR, "kpl_http_realtime_smoke_latest.json")
    events_path = _events_path()
    for path in (_output_path(), latest_path):
        _atomic_write_json(path, payload)
    with open(events_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    status = "success" if payload["all_effective"] else "partial_success"
    write_task_status(
        status,
        "KPL HTTP realtime smoke completed",
        output_path=latest_path,
        events_path=events_path,
        all_effective=payload["all_effective"],
        any_effective=payload["any_effective"],
        selected_stock_id=selected_stock_id,
        selected_stock_source=selected_stock_source,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
