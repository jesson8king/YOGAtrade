#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only post-close review for the expanded KPL interface set."""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Any, Literal, TypedDict
from urllib.parse import parse_qs, urlparse

import requests

from jaeger_core import OUTPUT_PATH, TRACK_PATH, push_wechat, safe_json_save


MODULE = "KPL_DEEP_REVIEW"
DEFAULT_SOURCE_DIR = Path("/Users/guard-pig/Music/kpl")
DEFAULT_VENDOR_REPORT = Path("/Users/guard-pig/开盘啦/kpl_test_report.md")
SECRET_QUERY_KEYS = {"token", "deviceid", "userid"}
PUSH_STATE_PATH = Path(TRACK_PATH) / "kpl_interface_deep_review_push_state.json"


SourceName = Literal["core", "supplement"]
HeadersKind = Literal["android", "browser"]
ProbeWindow = Literal["morning_open", "afternoon_open", "post_close"]

ANDROID_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)",
}
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
    )
}


class InterfaceRecord(TypedDict):
    name: str
    source: SourceName
    host: str
    controller: str
    action: str
    category: str
    lane: str
    temporal_scope: str
    contains_secret_params: bool
    sanitized_key: str


class ApiTarget(TypedDict):
    record: InterfaceRecord
    url: str
    headers_kind: HeadersKind


class ProbeItem(TypedDict):
    name: str
    source: SourceName
    host: str
    category: str
    lane: str
    temporal_scope: str
    sanitized_key: str
    http_status: int
    http_ok: bool
    json_ok: bool
    business_ok: bool
    empty_ok: bool
    row_container: str
    row_count: int
    effective_rows: int
    watermark_only: bool
    freshness_hint: str
    errcode: str
    error_type: str
    error_message: str
    elapsed_ms: int
    sample_preview: str


class ProbeSummary(TypedDict):
    total: int
    http_200: int
    json_ok: int
    business_ok: int
    empty_ok: int
    watermark_only: int
    errcode_nonzero: int
    failed: int
    success_rate_http: float
    success_rate_business: float
    freshness_counts: dict[str, int]


class ProbeResult(TypedDict):
    schema_version: int
    generated_at: str
    trade_date: str
    window: ProbeWindow
    source_files: list[str]
    request_policy: dict[str, Any]
    summary: ProbeSummary
    items: list[ProbeItem]


class EvidenceRecord(TypedDict):
    path: str
    generated_at: str
    summary: dict[str, Any]


class VendorReport(TypedDict):
    path: str
    exists: bool
    tested_at: str
    total_interfaces: int
    success_count: int
    failure_count: int
    success_rate: str
    notes: list[str]


class ReviewResult(TypedDict):
    schema_version: int
    generated_at: str
    trade_date: str
    covered_trade_dates: list[str]
    source_files: list[str]
    interface_total: int
    host_counts: dict[str, int]
    category_counts: dict[str, int]
    lane_counts: dict[str, int]
    temporal_scope_counts: dict[str, int]
    secret_guard: dict[str, Any]
    vendor_report: VendorReport
    probes: list[dict[str, Any]]
    high_value_lanes: list[str]
    evidence: dict[str, EvidenceRecord]
    acceptance_boundary: dict[str, Any]
    interfaces: list[InterfaceRecord]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a KPL interface deep-review report.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    build = subparsers.add_parser("build", help="Build the review report.")
    build.add_argument("--date", required=False, help="Trade date in YYYYMMDD. Defaults to Beijing today.")
    build.add_argument("--source-dir", required=False, help="Directory containing test_apis.py and test_apis_2.py.")
    build.add_argument("--vendor-report", required=False, help="Markdown report from the KPL full-interface test.")
    build.add_argument("--write", action="store_true", help="Write JSON and Markdown artifacts.")
    build.add_argument("--push", action="store_true", help="Push the Markdown summary through Fangtang.")
    build.add_argument("--lookback-trade-days", type=int, default=1, help="How many recent trade dates to summarize.")
    build.add_argument("--push-min-trade-days", type=int, default=0, help="Minimum trade-day gap between pushes.")

    probe = subparsers.add_parser("probe", help="Run a full read-only probe for all configured interfaces.")
    probe.add_argument("--window", required=True, choices=["morning_open", "afternoon_open", "post_close"])
    probe.add_argument("--date", required=False, help="Trade date in YYYYMMDD. Defaults to Beijing today.")
    probe.add_argument("--source-dir", required=False, help="Directory containing test_apis.py and test_apis_2.py.")
    probe.add_argument("--write", action="store_true", help="Write JSON artifact.")
    probe.add_argument("--timeout", type=float, default=8.0, help="Per-request timeout in seconds.")
    probe.add_argument("--delay", type=float, default=0.12, help="Delay between requests in seconds.")

    return parser.parse_args()


def beijing_today() -> str:
    timezone = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(timezone).strftime("%Y%m%d")


def read_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"source file missing: {path}")
    return path.read_text(encoding="utf-8")


def extract_first(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    if not match:
        return ""
    return match.group(1).strip()


def extract_int(pattern: str, text: str) -> int:
    value = extract_first(pattern, text)
    if not value:
        return 0
    return int(value)


def read_vendor_report(path: Path) -> VendorReport:
    if not path.exists():
        return {
            "path": str(path),
            "exists": False,
            "tested_at": "",
            "total_interfaces": 0,
            "success_count": 0,
            "failure_count": 0,
            "success_rate": "",
            "notes": ["vendor report missing"],
        }

    text = read_text(path)
    tested_at = extract_first(r"测试时间：([^\n]+)", text)
    total = extract_int(r"总计接口数：\*\*(\d+)\s*个\*\*", text)
    success = extract_int(r"成功：\*\*(\d+)\*\*", text)
    failure = extract_int(r"失败：\*\*(\d+)\*\*", text)
    success_rate = extract_first(r"综合成功率：([^\n]+)", text).replace("*", "")
    notes: list[str] = []
    if "errcode 1001/1018" in text:
        notes.append("赚钱效应/主力数据监控存在 Token 失效或付费订阅提示，连通性正常但不能视作有效业务数据。")
    if "errcode 9999" in text:
        notes.append("题材库存在远端类方法不存在提示，外层响应正常但需单独降级。")
    if "非交易时段" in text:
        notes.append("报告采样在非交易时段，实时接口仍需交易日多窗口验收。")
    if "Token 与 Session" in text:
        notes.append("高阶 L2/主力接口依赖 Token、DeviceID 与移动端 User-Agent。")

    return {
        "path": str(path),
        "exists": True,
        "tested_at": tested_at,
        "total_interfaces": total,
        "success_count": success,
        "failure_count": failure,
        "success_rate": success_rate,
        "notes": notes,
    }


def const_string(node: ast.AST, source_path: Path) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise ValueError(f"expected literal string in {source_path}")


def find_apis_assignment(tree: ast.Module, source_path: Path) -> ast.AST:
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "APIS":
                return node.value
    raise ValueError(f"APIS assignment missing: {source_path}")


def extract_core_interfaces(source_path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(read_text(source_path), filename=str(source_path))
    value = find_apis_assignment(tree, source_path)
    if not isinstance(value, ast.Dict):
        raise ValueError(f"APIS must be a dict: {source_path}")

    pairs: list[tuple[str, str]] = []
    for key_node, value_node in zip(value.keys, value.values):
        if key_node is None:
            raise ValueError(f"dict unpacking is not supported: {source_path}")
        name = const_string(key_node, source_path)
        url = const_string(value_node, source_path)
        pairs.append((name, url))
    return pairs


def extract_supplement_interfaces(source_path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(read_text(source_path), filename=str(source_path))
    value = find_apis_assignment(tree, source_path)
    if not isinstance(value, ast.List):
        raise ValueError(f"APIS must be a list: {source_path}")

    pairs: list[tuple[str, str]] = []
    for item in value.elts:
        if not isinstance(item, ast.Tuple) or len(item.elts) < 2:
            raise ValueError(f"APIS item must be a tuple with name and url: {source_path}")
        name = const_string(item.elts[0], source_path)
        url = const_string(item.elts[1], source_path)
        pairs.append((name, url))
    return pairs


def headers_kind_for_url(url: str) -> HeadersKind:
    host = urlparse(url).netloc
    if "longhuvip.com" in host:
        return "android"
    return "browser"


def load_targets(source_dir: Path) -> list[ApiTarget]:
    core_path = source_dir / "test_apis.py"
    supplement_path = source_dir / "test_apis_2.py"
    targets: list[ApiTarget] = []
    for name, url in extract_core_interfaces(core_path):
        targets.append({"record": build_record(name, url, "core"), "url": url, "headers_kind": "android"})
    for name, url in extract_supplement_interfaces(supplement_path):
        targets.append(
            {
                "record": build_record(name, url, "supplement"),
                "url": url,
                "headers_kind": headers_kind_for_url(url),
            }
        )
    return targets


def first_query_value(query: dict[str, list[str]], key: str) -> str:
    values = query.get(key, [])
    if not values:
        return ""
    return values[0]


def detect_temporal_scope(host: str, action: str, name: str) -> str:
    text = f"{host} {action} {name}"
    if "历史" in text or "apphis" in text or action.startswith("His"):
        return "history"
    if "实时" in text or "apphq" in text or "apphwhq" in text or "apphwshhq" in text:
        return "realtime"
    return "third_party_or_context"


def detect_category(host: str, controller: str, action: str, name: str) -> str:
    text = f"{host} {controller} {action} {name}".lower()
    if "10jqka" in text or "taoguba" in text or "eastmoney" in text or "xuangubao" in text:
        return "third_party_context"
    if "l2" in text or "盘口" in name or "委托" in name or "分时" in name or "大单" in name:
        return "l2_microstructure"
    if "bid" in text or "竞价" in name:
        return "auction"
    if "daban" in text or "limit" in text or "涨停" in name or "连板" in name or "断板" in name:
        return "limitup_ecology"
    if "emotion" in text or "情绪" in name or "强度" in name or "赚钱效应" in name:
        return "market_emotion"
    if "zhishu" in text or "plate" in text or "板块" in name or "题材" in name:
        return "sector_theme"
    if "ranking" in text or "龙虎榜" in name or "人气" in name or "热榜" in name:
        return "ranking_heat"
    return "misc_market_data"


def detect_lane(category: str) -> str:
    if category in {"auction", "limitup_ecology", "market_emotion", "sector_theme"}:
        return "core_data_port"
    if category in {"l2_microstructure", "ranking_heat"}:
        return "supporting_signal"
    if category == "third_party_context":
        return "external_context"
    return "postclose_attribution"


def build_sanitized_key(host: str, path: str, query: dict[str, list[str]]) -> str:
    kept_keys = ["c", "a", "Type", "PidType", "PlateID", "StockID", "ZSType"]
    parts: list[str] = []
    for key in kept_keys:
        value = first_query_value(query, key)
        if value:
            parts.append(f"{key}={value}")
    suffix = "&".join(parts)
    if suffix:
        return f"{host}{path}?{suffix}"
    return f"{host}{path}"


def build_record(name: str, url: str, source: SourceName) -> InterfaceRecord:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    host = parsed.netloc
    controller = first_query_value(query, "c")
    action = first_query_value(query, "a")
    category = detect_category(host, controller, action, name)
    return {
        "name": name,
        "source": source,
        "host": host,
        "controller": controller,
        "action": action,
        "category": category,
        "lane": detect_lane(category),
        "temporal_scope": detect_temporal_scope(host, action, name),
        "contains_secret_params": any(key.lower() in SECRET_QUERY_KEYS for key in query.keys()),
        "sanitized_key": build_sanitized_key(host, parsed.path, query),
    }


def load_interfaces(source_dir: Path) -> list[InterfaceRecord]:
    return [target["record"] for target in load_targets(source_dir)]


def headers_for_kind(kind: HeadersKind) -> dict[str, str]:
    if kind == "android":
        return dict(ANDROID_HEADERS)
    if kind == "browser":
        return dict(BROWSER_HEADERS)
    raise ValueError(f"unsupported headers kind: {kind}")


def is_watermark_row(row: Any) -> bool:
    if isinstance(row, str):
        return "kaipanla.com" in row.lower()
    if isinstance(row, list):
        return bool(row) and all(is_watermark_row(item) for item in row if isinstance(item, str))
    return False


def count_effective_rows(rows: list[Any]) -> int:
    effective = 0
    for row in rows:
        if not is_watermark_row(row):
            effective += 1
    return effective


def find_row_container(data: Any) -> tuple[str, int, int, bool]:
    if isinstance(data, list):
        effective_rows = count_effective_rows(data)
        return "root", len(data), effective_rows, len(data) > 0 and effective_rows == 0
    if not isinstance(data, dict):
        return "", 0, 0, False

    preferred_keys = ["info", "list", "data", "bid", "result", "stocks", "items"]
    for key in preferred_keys:
        value = data.get(key)
        if isinstance(value, list):
            effective_rows = count_effective_rows(value)
            return key, len(value), effective_rows, len(value) > 0 and effective_rows == 0
        if isinstance(value, dict):
            return key, len(value), len(value), False
    return "", 0, 0, False


def compact_preview(data: Any, text: str) -> str:
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
    else:
        raw = text
    raw = " ".join(raw.split())
    return raw[:240]


def normalize_date_text(value: Any) -> str:
    return str(value).replace("-", "").replace("/", "")[:8]


def extract_freshness_hint(data: Any, trade_date: str, row_count: int) -> str:
    if row_count == 0:
        return "empty_payload"
    if not isinstance(data, dict):
        return "unknown"
    for key in ["day", "Day", "date", "Date", "trade_date"]:
        value = data.get(key)
        if value is None or value == "":
            continue
        normalized = normalize_date_text(value)
        if normalized == trade_date:
            return "same_day"
        if len(normalized) == 8 and normalized.isdigit():
            return "dated_snapshot"
    if data.get("time") or data.get("ttag"):
        return "time_marked"
    return "unknown"


def probe_target(target: ApiTarget, trade_date: str, timeout_seconds: float) -> ProbeItem:
    record = target["record"]
    start = time.monotonic()
    data: Any = None
    response_text = ""
    http_status = 0
    json_ok = False
    error_type = ""
    error_message = ""
    try:
        response = requests.get(target["url"], headers=headers_for_kind(target["headers_kind"]), timeout=timeout_seconds)
        http_status = response.status_code
        response_text = response.text
        try:
            data = response.json()
            json_ok = True
        except ValueError as exc:
            error_type = type(exc).__name__
            error_message = "non-json response"
    except requests.RequestException as exc:
        error_type = type(exc).__name__
        error_message = str(exc)[:240]

    elapsed_ms = int((time.monotonic() - start) * 1000)
    row_container, row_count, effective_rows, watermark_only = find_row_container(data)
    freshness_hint = extract_freshness_hint(data, trade_date, row_count)
    errcode = ""
    if isinstance(data, dict):
        errcode = str(data.get("errcode", data.get("error_code", data.get("code", ""))))
    http_ok = http_status == 200
    business_ok = http_ok and json_ok and effective_rows > 0
    empty_ok = http_ok and json_ok and row_count == 0 and errcode in {"", "0", "None"}
    if http_ok and not json_ok and response_text:
        business_ok = len(response_text.strip()) > 10

    return {
        "name": record["name"],
        "source": record["source"],
        "host": record["host"],
        "category": record["category"],
        "lane": record["lane"],
        "temporal_scope": record["temporal_scope"],
        "sanitized_key": record["sanitized_key"],
        "http_status": http_status,
        "http_ok": http_ok,
        "json_ok": json_ok,
        "business_ok": business_ok,
        "empty_ok": empty_ok,
        "row_container": row_container,
        "row_count": row_count,
        "effective_rows": effective_rows,
        "watermark_only": watermark_only,
        "freshness_hint": freshness_hint,
        "errcode": errcode,
        "error_type": error_type,
        "error_message": error_message,
        "elapsed_ms": elapsed_ms,
        "sample_preview": compact_preview(data, response_text),
    }


def summarize_probe_items(items: list[ProbeItem]) -> ProbeSummary:
    total = len(items)
    http_200 = sum(1 for item in items if item["http_ok"])
    json_ok = sum(1 for item in items if item["json_ok"])
    business_ok = sum(1 for item in items if item["business_ok"])
    empty_ok = sum(1 for item in items if item["empty_ok"])
    watermark_only = sum(1 for item in items if item["watermark_only"])
    errcode_nonzero = sum(1 for item in items if item["errcode"] not in {"", "0", "None"})
    failed = total - http_200
    freshness_counts: dict[str, int] = {}
    for item in items:
        freshness = item["freshness_hint"]
        freshness_counts[freshness] = freshness_counts.get(freshness, 0) + 1
    return {
        "total": total,
        "http_200": http_200,
        "json_ok": json_ok,
        "business_ok": business_ok,
        "empty_ok": empty_ok,
        "watermark_only": watermark_only,
        "errcode_nonzero": errcode_nonzero,
        "failed": failed,
        "success_rate_http": round(http_200 / total * 100, 2) if total else 0.0,
        "success_rate_business": round(business_ok / total * 100, 2) if total else 0.0,
        "freshness_counts": dict(sorted(freshness_counts.items())),
    }


def build_probe(
    trade_date: str,
    source_dir: Path,
    window: ProbeWindow,
    timeout_seconds: float,
    delay_seconds: float,
) -> ProbeResult:
    targets = load_targets(source_dir)
    items: list[ProbeItem] = []
    for index, target in enumerate(targets):
        items.append(probe_target(target, trade_date, timeout_seconds))
        if index < len(targets) - 1:
            time.sleep(delay_seconds)
    return {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "window": window,
        "source_files": [str(source_dir / "test_apis.py"), str(source_dir / "test_apis_2.py")],
        "request_policy": {
            "read_only": True,
            "headers": {"longhuvip": "android_app", "third_party": "browser"},
            "full_urls_written": False,
            "timeout_seconds": timeout_seconds,
            "delay_seconds": delay_seconds,
        },
        "summary": summarize_probe_items(items),
        "items": items,
    }


def write_probe(probe: ProbeResult) -> Path:
    path = Path(TRACK_PATH) / f"kpl_interface_full_probe_{probe['trade_date']}_{probe['window']}.json"
    ok = safe_json_save(str(path), probe, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to write probe result: {path}")
    return path


def load_probe_results(trade_date: str) -> list[dict[str, Any]]:
    probes: list[dict[str, Any]] = []
    for path in sorted(Path(TRACK_PATH).glob(f"kpl_interface_full_probe_{trade_date}_*.json")):
        payload = load_json_file(path)
        summary = payload.get("summary", {})
        probes.append(
            {
                "path": str(path),
                "generated_at": str(payload.get("generated_at", "")),
                "window": str(payload.get("window", "")),
                "summary": summary if isinstance(summary, dict) else {},
            }
        )
    return probes


def available_probe_trade_dates() -> list[str]:
    dates: set[str] = set()
    for path in Path(TRACK_PATH).glob("kpl_interface_full_probe_*_*.json"):
        match = re.match(r"^kpl_interface_full_probe_(\d{8})_(morning_open|afternoon_open|post_close)\.json$", path.name)
        if match:
            dates.add(match.group(1))
    return sorted(dates)


def recent_trade_dates(report_date: str, lookback_trade_days: int) -> list[str]:
    if lookback_trade_days <= 0:
        raise ValueError(f"lookback_trade_days must be positive: {lookback_trade_days}")
    dates = [date for date in available_probe_trade_dates() if date <= report_date]
    if not dates:
        return []
    return dates[-lookback_trade_days:]


def count_by(records: list[InterfaceRecord], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records:
        value = str(record[key])
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def latest_file(pattern: str) -> Path | None:
    matches = [path for path in Path(TRACK_PATH).glob(pattern) if path.is_file()]
    if not matches:
        return None
    return max(matches, key=lambda item: item.stat().st_mtime)


def load_json_file(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file_obj:
        payload = json.load(file_obj)
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


def latest_jsonl_record(pattern: str) -> tuple[Path, dict[str, Any]] | None:
    matches = [path for path in Path(TRACK_PATH).glob(pattern) if path.is_file()]
    if not matches:
        return None
    path = max(matches, key=lambda item: item.stat().st_mtime)
    rows = path.read_text(encoding="utf-8").splitlines()
    for line in reversed(rows):
        if line.strip():
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError(f"JSONL row must be an object: {path}")
            return path, payload
    return None


def compact_summary(payload: dict[str, Any]) -> dict[str, Any]:
    summary = payload.get("summary")
    if isinstance(summary, dict):
        return summary
    keys = [
        "generated_at",
        "trade_date",
        "all_effective",
        "any_effective",
        "realtime_effective",
        "history_effective",
        "selected_stock_id",
    ]
    return {key: payload.get(key) for key in keys if key in payload}


def load_evidence() -> dict[str, EvidenceRecord]:
    evidence: dict[str, EvidenceRecord] = {}
    json_sources = {
        "kpl_http_data_port": "kpl_http_data_port_*.json",
        "kpl_http_realtime_smoke": "kpl_http_realtime_smoke_latest.json",
        "kpl_dabanlist_smoke": "kpl_dabanlist_smoke_latest.json",
    }
    for label, pattern in json_sources.items():
        path = latest_file(pattern)
        if path is None:
            continue
        payload = load_json_file(path)
        evidence[label] = {
            "path": str(path),
            "generated_at": str(payload.get("generated_at", "")),
            "summary": compact_summary(payload),
        }

    latest_acceptance = latest_jsonl_record("kaipanla/observation_acceptance_*.jsonl")
    if latest_acceptance is not None:
        path, payload = latest_acceptance
        evidence["kpl_observation_acceptance"] = {
            "path": str(path),
            "generated_at": str(payload.get("generated_at", payload.get("ts", ""))),
            "summary": compact_summary(payload),
        }
    return evidence


def build_review(report_date: str, covered_trade_dates: list[str], source_dir: Path, vendor_report_path: Path) -> ReviewResult:
    interfaces = load_interfaces(source_dir)
    source_files = [str(source_dir / "test_apis.py"), str(source_dir / "test_apis_2.py")]
    secret_count = sum(1 for item in interfaces if item["contains_secret_params"])
    probes: list[dict[str, Any]] = []
    for trade_date in covered_trade_dates:
        for probe in load_probe_results(trade_date):
            probe_copy = dict(probe)
            probe_copy["trade_date"] = trade_date
            probes.append(probe_copy)
    return {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "trade_date": report_date,
        "covered_trade_dates": covered_trade_dates,
        "source_files": source_files,
        "interface_total": len(interfaces),
        "host_counts": count_by(interfaces, "host"),
        "category_counts": count_by(interfaces, "category"),
        "lane_counts": count_by(interfaces, "lane"),
        "temporal_scope_counts": count_by(interfaces, "temporal_scope"),
        "secret_guard": {
            "source_contains_secret_params": secret_count > 0,
            "secret_param_interface_count": secret_count,
            "report_writes_full_urls": False,
            "blocked_params": sorted(SECRET_QUERY_KEYS),
        },
        "vendor_report": read_vendor_report(vendor_report_path),
        "probes": probes,
        "high_value_lanes": [
            "core_data_port: auction, limit-up ecology, sector/theme, market emotion",
            "supporting_signal: L2 order-book, big-order flow, ranking heat",
            "external_context: THS, Taoguba, Eastmoney, Xuangubao cross-checks",
            "postclose_attribution: history endpoints for replay and label verification",
        ],
        "evidence": load_evidence(),
        "acceptance_boundary": {
            "read_only": True,
            "trading_action_allowed": False,
            "ai_gate_linked": False,
            "auto_pass_allowed": False,
            "stock_pipeline_changed": False,
            "postclose_push_is_live_acceptance": False,
            "next_live_acceptance_need_multi_window_sampling": True,
        },
        "interfaces": interfaces,
    }


def format_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "- 无"
    return "\n".join(f"- {key}: {value}" for key, value in counts.items())


def format_evidence(evidence: dict[str, EvidenceRecord]) -> str:
    if not evidence:
        return "- 暂无本地 YOGA 运行证据"
    lines: list[str] = []
    for label, record in evidence.items():
        summary = json.dumps(record["summary"], ensure_ascii=False, sort_keys=True)
        lines.append(f"- {label}: {record['generated_at']} {summary}")
    return "\n".join(lines)


def format_probe_results(probes: list[dict[str, Any]]) -> str:
    if not probes:
        return "- 尚未发现当日 98 接口全量盘中探针结果"
    lines: list[str] = []
    for probe in probes:
        summary = probe.get("summary", {})
        if not isinstance(summary, dict):
            summary = {}
        lines.append(
            "- "
            f"{probe.get('trade_date', '')} / "
            f"{probe.get('window', '')}: "
            f"HTTP 200 {summary.get('http_200', 0)}/{summary.get('total', 0)}, "
            f"业务有效 {summary.get('business_ok', 0)}, "
            f"空载正常 {summary.get('empty_ok', 0)}, "
            f"watermark {summary.get('watermark_only', 0)}, "
            f"非零errcode {summary.get('errcode_nonzero', 0)}, "
            f"freshness {summary.get('freshness_counts', {})}"
        )
    return "\n".join(lines)


def build_markdown(review: ReviewResult) -> str:
    vendor = review["vendor_report"]
    covered_trade_dates = review.get("covered_trade_dates", [])
    covered_label = "、".join(covered_trade_dates) if covered_trade_dates else review["trade_date"]
    report_title = "KPL接口两日汇总" if len(covered_trade_dates) > 1 else "KPL接口收盘汇总"
    if vendor["exists"]:
        vendor_lines = [
            f"- 报告路径: {vendor['path']}",
            f"- 报告结论: {vendor['total_interfaces']} 个接口，成功 {vendor['success_count']}，失败 {vendor['failure_count']}，成功率 {vendor['success_rate']}",
            f"- 测试时间: {vendor['tested_at']}",
        ]
        vendor_lines.extend(f"- 边界: {note}" for note in vendor["notes"])
        vendor_block = "\n".join(vendor_lines)
    else:
        vendor_block = f"- 未找到完整测试报告: {vendor['path']}"

    return "\n".join(
        [
            f"# {report_title} {review['trade_date']}",
            "",
            "## 覆盖区间",
            f"- 汇总交易日: {covered_label}",
            "",
            "## 结论",
            f"- 已纳入接口清单: {review['interface_total']} 个，报告不写入完整 URL、Token、DeviceID、UserID。",
            "- 当前用途限定为只读证据、接口资产分层和盘后复核；不接入 BUY、AUTO_PASS、AI Gate 或选股流水线。",
            "- HTTP 200 只证明可达；是否有交易价值继续按实盘时段有效行数、freshness、watermark、字段稳定性验收。",
            "",
            "## 汇总探针结果",
            format_probe_results(review["probes"]),
            "",
            "## 完整测试报告基线",
            vendor_block,
            "",
            "## 接口分层",
            format_counts(review["lane_counts"]),
            "",
            "## 数据类型",
            format_counts(review["category_counts"]),
            "",
            "## 域名覆盖",
            format_counts(review["host_counts"]),
            "",
            "## 本地运行证据",
            format_evidence(review["evidence"]),
            "",
            "## 下一步验收",
            "- 交易日分窗口采样: 上午开盘、下午开盘、收盘后。",
            "- 每个接口记录 row_count、effective_rows、freshness、watermark_only、errcode、核心字段样例。",
            "- 把接口分成 core_data_port、supporting_signal、postclose_attribution、external_context、unstable_or_paid。",
        ]
    )


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def write_outputs(review: ReviewResult) -> tuple[Path, Path]:
    json_path = Path(TRACK_PATH) / f"kpl_interface_deep_review_{review['trade_date']}.json"
    markdown_path = Path(OUTPUT_PATH) / f"kpl_interface_deep_review_{review['trade_date']}.md"
    ok = safe_json_save(str(json_path), review, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to write JSON report: {json_path}")
    write_text(markdown_path, build_markdown(review))
    return json_path, markdown_path


def read_push_state() -> dict[str, Any]:
    if not PUSH_STATE_PATH.exists():
        return {}
    try:
        payload = json.loads(PUSH_STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def write_push_state(payload: dict[str, Any]) -> None:
    ok = safe_json_save(str(PUSH_STATE_PATH), payload, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to write push state: {PUSH_STATE_PATH}")


def should_push_report(report_date: str, min_trade_days: int) -> tuple[bool, str]:
    if min_trade_days <= 0:
        return True, "push_interval_disabled"
    state = read_push_state()
    last_trade_date = str(state.get("last_pushed_trade_date", ""))
    dates = available_probe_trade_dates()
    if not dates:
        return False, "no_probe_trade_dates"
    if not last_trade_date:
        return len(dates) >= min_trade_days, "initial_interval_gate"
    since_last = [date for date in dates if last_trade_date < date <= report_date]
    return len(since_last) >= min_trade_days, f"since_last_push_trade_days={len(since_last)}"


def mark_report_pushed(report_date: str, covered_trade_dates: list[str]) -> None:
    write_push_state(
        {
            "last_pushed_trade_date": report_date,
            "last_pushed_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
            "covered_trade_dates": covered_trade_dates,
        }
    )


def push_report(review: ReviewResult) -> bool:
    content = build_markdown(review)
    covered_trade_dates = review.get("covered_trade_dates", [])
    day_count = len(covered_trade_dates) or 1
    short = f"KPL接口{review['interface_total']}个，近{day_count}个交易日只读汇总"
    return push_wechat("KPL接口情况汇总", content, module=MODULE, retry=True, short=short)


def main() -> int:
    args = parse_args()
    trade_date = str(args.date) if args.date else beijing_today()
    source_dir = Path(str(args.source_dir)) if args.source_dir else DEFAULT_SOURCE_DIR

    if args.command == "probe":
        probe = build_probe(
            trade_date,
            source_dir,
            args.window,
            float(args.timeout),
            float(args.delay),
        )
        if args.write:
            path = write_probe(probe)
            print(f"wrote {path}")
        else:
            print(json.dumps(probe["summary"], ensure_ascii=False, indent=2))
        return 0

    if args.command != "build":
        raise ValueError(f"unsupported command: {args.command}")

    vendor_report_path = Path(str(args.vendor_report)) if args.vendor_report else DEFAULT_VENDOR_REPORT
    covered_trade_dates = recent_trade_dates(trade_date, int(args.lookback_trade_days))
    review = build_review(trade_date, covered_trade_dates, source_dir, vendor_report_path)

    if args.write:
        json_path, markdown_path = write_outputs(review)
        print(f"wrote {json_path}")
        print(f"wrote {markdown_path}")
    else:
        print(build_markdown(review))

    if args.push:
        should_push, reason = should_push_report(trade_date, int(args.push_min_trade_days))
        if not should_push:
            print(f"push_skipped={reason}")
            return 0
        pushed = push_report(review)
        print(f"push_ok={str(pushed).lower()}")
        if not pushed:
            return 1
        mark_report_pushed(trade_date, covered_trade_dates)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
