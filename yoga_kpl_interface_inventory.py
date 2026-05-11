#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build a read-only inventory for KPL interface package coverage.

The scanner compares captured interface notes under an external KPL package
with YOGA's current `kaipanla_client.py` wrapper methods. It never calls remote
APIs and never writes raw captured URLs into the report, because those URLs may
contain local credentials.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import parse_qs, urlparse


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
DEFAULT_SOURCE_DIR = Path("/Users/guard-pig/Music/kpl/开盘啦接口-更新")
DEFAULT_OUTPUT_PATH = TRACK_PATH / "kpl_interface_inventory_latest.json"
CLIENT_PATH = BASE_PATH / "kaipanla_client.py"
SOURCE_SUFFIXES = {".txt", ".py", ".md", ".html"}
SENSITIVE_KEYS = {"token", "userid", "deviceid"}
ENDPOINT_FIELDS = ("host", "c", "a", "type", "apiv", "st", "stock_id", "plate_id", "date")

HOST_CONSTANTS = {
    "HOST_REALTIME": "apphq.longhuvip.com",
    "HOST_L2": "apphwhq.longhuvip.com",
    "HOST_L2_SH": "apphwshhq.longhuvip.com",
    "HOST_HISTORY": "apphis.longhuvip.com",
}

PRIORITY_RULES = (
    ("emotion", 100, ("ChangeStatistics", "RiseFallAnalysis", "MoodNumCount", "GetMoneyDate", "DiskReview")),
    ("auction", 95, ("GetStockBid", "MorningBiddingList", "GetBKJJ", "GetBKJJBL", "DaBanList", "HisDaBanList")),
    ("sector_strength", 90, ("RealRankingInfo", "GetPlate_Info_QJ", "ZhiShuStockList_W8", "SonPlate_Info", "GetPanKou")),
    ("l2_money", 88, ("GetMainMonitor", "GetMainMonitor_Trend", "StockChouMa", "GetWeiTuo", "StockDPRealData", "StockMainMonitor")),
    ("limit_up_break", 85, ("DailyLimitPerformance", "ZhangTingExpression", "GetDayZhangTing", "ZhaBan", "SharpWithdrawal")),
    ("theme", 80, ("InfoList", "InfoGet", "GetConceptJXBK", "GetBaseFaceList")),
    ("dragon_tiger", 78, ("RankingInfo", "GetYTFP_LHBDX", "LHBDX")),
    ("radar", 72, ("Radar", "YiDong", "GetPianLiZhi", "GetHotPHB")),
    ("global", 55, ("GlobalCommon",)),
)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build KPL interface package coverage inventory.")
    parser.add_argument("--source-dir", default=str(DEFAULT_SOURCE_DIR), help="External KPL interface package directory.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH), help="Output JSON path.")
    parser.add_argument("--dry-run", action="store_true", help="Print summary without writing output.")
    return parser.parse_args(argv)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def safe_relative(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def normalize_host(raw_host: str) -> str:
    host = raw_host.strip().lower()
    if not host:
        return ""
    return host.split("/")[0].split(":")[0]


def normalize_value(value: Any) -> str:
    return str(value or "").strip()


def endpoint_key(endpoint: dict[str, Any]) -> str:
    return "|".join(str(endpoint.get(field, "") or "") for field in ("host", "c", "a", "type"))


def extract_urls(text: str) -> list[str]:
    raw_urls = re.findall(r"https?://[^\s\"'<>，,；;]+", text)
    urls: list[str] = []
    for raw_url in raw_urls:
        cleaned = raw_url.rstrip(").]。；;，,")
        parsed = urlparse(cleaned)
        if parsed.scheme and parsed.netloc:
            urls.append(cleaned)
    return urls


def parse_endpoint_from_url(url: str, rel_path: str) -> dict[str, Any]:
    parsed = urlparse(url)
    params = parse_qs(parsed.query, keep_blank_values=True)

    def first_param(name: str) -> str:
        values = params.get(name)
        if not values:
            return ""
        return normalize_value(values[0])

    sensitive_present = sorted({key for key in params if key.lower() in SENSITIVE_KEYS})
    return {
        "host": normalize_host(parsed.netloc),
        "path": parsed.path,
        "c": first_param("c"),
        "a": first_param("a"),
        "type": first_param("Type"),
        "apiv": first_param("apiv"),
        "st": first_param("st"),
        "stock_id": "present" if first_param("StockID") else "",
        "plate_id": "present" if first_param("PlateID") else "",
        "date": "present" if first_param("Date") or first_param("Day") else "",
        "source_file": rel_path,
        "sensitive_keys": sensitive_present,
    }


def iter_source_files(source_dir: Path) -> list[Path]:
    if not source_dir.exists():
        raise FileNotFoundError(f"KPL source directory not found: {source_dir}")
    return sorted(path for path in source_dir.rglob("*") if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES)


def collect_source_endpoints(source_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    endpoints: list[dict[str, Any]] = []
    warnings_by_file: dict[str, set[str]] = defaultdict(set)
    source_files = iter_source_files(source_dir)
    for path in source_files:
        rel_path = safe_relative(path, source_dir)
        text = read_text(path)
        for url in extract_urls(text):
            endpoint = parse_endpoint_from_url(url, rel_path)
            endpoints.append(endpoint)
            for key in endpoint["sensitive_keys"]:
                warnings_by_file[rel_path].add(key)
        if re.search(r"\b(Token|UserID|DeviceID)=", text, re.IGNORECASE):
            warnings_by_file[rel_path].add("captured_auth_param")

    warnings = [
        {
            "source_file": source_file,
            "warning": "source_file_contains_sensitive_capture_params",
            "sensitive_keys": sorted(keys),
        }
        for source_file, keys in sorted(warnings_by_file.items())
    ]
    return endpoints, warnings, len(source_files)


def dedupe_endpoints(endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for endpoint in endpoints:
        key = endpoint_key(endpoint)
        current = grouped.setdefault(
            key,
            {
                "host": endpoint["host"],
                "c": endpoint["c"],
                "a": endpoint["a"],
                "type": endpoint["type"],
                "apiv_values": set(),
                "st_values": set(),
                "source_files": set(),
                "url_count": 0,
                "has_stock_id": False,
                "has_plate_id": False,
                "has_date": False,
            },
        )
        if endpoint["apiv"]:
            current["apiv_values"].add(endpoint["apiv"])
        if endpoint["st"]:
            current["st_values"].add(endpoint["st"])
        current["source_files"].add(endpoint["source_file"])
        current["url_count"] += 1
        current["has_stock_id"] = bool(current["has_stock_id"] or endpoint["stock_id"])
        current["has_plate_id"] = bool(current["has_plate_id"] or endpoint["plate_id"])
        current["has_date"] = bool(current["has_date"] or endpoint["date"])

    deduped: list[dict[str, Any]] = []
    for key, endpoint in sorted(grouped.items()):
        deduped.append(
            {
                "key": key,
                "host": endpoint["host"],
                "c": endpoint["c"],
                "a": endpoint["a"],
                "type": endpoint["type"],
                "apiv_values": sorted(endpoint["apiv_values"]),
                "st_values": sorted(endpoint["st_values"]),
                "source_files": sorted(endpoint["source_files"]),
                "source_file_count": len(endpoint["source_files"]),
                "url_count": endpoint["url_count"],
                "has_stock_id": bool(endpoint["has_stock_id"]),
                "has_plate_id": bool(endpoint["has_plate_id"]),
                "has_date": bool(endpoint["has_date"]),
            }
        )
    return deduped


def literal_string(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return HOST_CONSTANTS.get(node.id, node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        if len(node.args) >= 2:
            return literal_string(node.args[1])
    return ""


def normalize_host_arg(raw_value: str) -> str:
    if raw_value in HOST_CONSTANTS:
        return HOST_CONSTANTS[raw_value]
    parsed = urlparse(raw_value)
    if parsed.netloc:
        return normalize_host(parsed.netloc)
    return normalize_host(raw_value)


def dict_literal_values(node: ast.AST) -> dict[str, str]:
    values: dict[str, str] = {}
    if not isinstance(node, ast.Dict):
        return values
    for key_node, value_node in zip(node.keys, node.values):
        if key_node is None:
            continue
        key = literal_string(key_node)
        if not key:
            continue
        values[key] = literal_string(value_node)
    return values


def find_request_calls(method_node: ast.FunctionDef) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for node in ast.walk(method_node):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute) or node.func.attr != "_request":
            continue
        if len(node.args) < 2:
            continue
        host = normalize_host_arg(literal_string(node.args[0]))
        params = dict_literal_values(node.args[1])
        calls.append(
            {
                "host": host,
                "c": normalize_value(params.get("c", "")),
                "a": normalize_value(params.get("a", "")),
                "type": normalize_value(params.get("Type", "")),
                "apiv": normalize_value(params.get("apiv", "")),
                "st": normalize_value(params.get("st", "")),
            }
        )
    return calls


def find_direct_urls(method_node: ast.FunctionDef) -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = []
    for node in ast.walk(method_node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("http"):
            endpoint = parse_endpoint_from_url(node.value, "kaipanla_client.py")
            endpoints.append(
                {
                    "host": endpoint["host"],
                    "c": endpoint["c"],
                    "a": endpoint["a"],
                    "type": endpoint["type"],
                    "apiv": endpoint["apiv"],
                    "st": endpoint["st"],
                }
            )
    return endpoints


def collect_client_methods(client_path: Path) -> list[dict[str, Any]]:
    tree = ast.parse(read_text(client_path))
    methods: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if not node.name.startswith("get_") or node.name == "get_client":
            continue
        endpoints = find_request_calls(node)
        if not endpoints:
            endpoints = find_direct_urls(node)
        method = {
            "method": node.name,
            "line": int(node.lineno),
            "endpoints": [
                {
                    **endpoint,
                    "key": endpoint_key(endpoint),
                }
                for endpoint in endpoints
            ],
            "call_count": 0,
            "call_files": [],
        }
        methods.append(method)
    return sorted(methods, key=lambda item: str(item["method"]))


def iter_project_python_files() -> list[Path]:
    return sorted(path for path in BASE_PATH.glob("*.py") if path.name != "kaipanla_client.py")


def scan_method_usage(methods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    method_names = [str(method["method"]) for method in methods]
    usage: dict[str, dict[str, Any]] = {
        name: {"count": 0, "files": set()} for name in method_names
    }
    for path in iter_project_python_files():
        text = read_text(path)
        rel_path = safe_relative(path, BASE_PATH)
        for name in method_names:
            count = text.count(f".{name}(") + len(re.findall(rf"\b{name}\(", text))
            if count > 0:
                usage[name]["count"] += count
                usage[name]["files"].add(rel_path)

    updated: list[dict[str, Any]] = []
    for method in methods:
        item = dict(method)
        found = usage[str(method["method"])]
        item["call_count"] = int(found["count"])
        item["call_files"] = sorted(found["files"])
        updated.append(item)
    return updated


def build_client_endpoint_index(methods: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for method in methods:
        for endpoint in method["endpoints"]:
            index[str(endpoint["key"])].append(
                {
                    "method": method["method"],
                    "line": method["line"],
                    "call_count": method["call_count"],
                    "call_files": method["call_files"],
                }
            )
    return index


def score_priority(endpoint: dict[str, Any]) -> tuple[int, str]:
    target = " ".join(
        [
            str(endpoint.get("a", "")),
            str(endpoint.get("c", "")),
            " ".join(str(item) for item in endpoint.get("source_files", [])),
        ]
    ).lower()
    for category, score, needles in PRIORITY_RULES:
        for needle in needles:
            if needle.lower() in target:
                return score, category
    return 10, "low_signal_or_external"


def build_inventory(source_dir: Path) -> dict[str, Any]:
    source_endpoints, warnings, source_file_count = collect_source_endpoints(source_dir)
    unique_endpoints = dedupe_endpoints(source_endpoints)
    client_methods = scan_method_usage(collect_client_methods(CLIENT_PATH))
    client_endpoint_index = build_client_endpoint_index(client_methods)

    covered: list[dict[str, Any]] = []
    uncovered: list[dict[str, Any]] = []
    for endpoint in unique_endpoints:
        methods = client_endpoint_index.get(str(endpoint["key"]), [])
        if methods:
            covered.append({**endpoint, "client_methods": methods})
        else:
            priority_score, priority_category = score_priority(endpoint)
            uncovered.append(
                {
                    **endpoint,
                    "priority_score": priority_score,
                    "priority_category": priority_category,
                }
            )

    duplicate_groups = [
        endpoint
        for endpoint in unique_endpoints
        if int(endpoint.get("source_file_count", 0)) > 1 or int(endpoint.get("url_count", 0)) > 1
    ]
    priority_candidates = sorted(
        [endpoint for endpoint in uncovered if int(endpoint["priority_score"]) >= 70],
        key=lambda item: (-int(item["priority_score"]), str(item["a"]), str(item["c"])),
    )
    used_methods = [method for method in client_methods if int(method["call_count"]) > 0]
    unused_methods = [method for method in client_methods if int(method["call_count"]) == 0]

    return {
        "schema_version": "kpl_interface_inventory_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_dir": str(source_dir),
        "summary": {
            "source_file_count": source_file_count,
            "source_url_count": len(source_endpoints),
            "unique_endpoint_count": len(unique_endpoints),
            "client_method_count": len(client_methods),
            "covered_endpoint_count": len(covered),
            "uncovered_endpoint_count": len(uncovered),
            "used_method_count": len(used_methods),
            "unused_method_count": len(unused_methods),
        },
        "covered": sorted(covered, key=lambda item: str(item["key"])),
        "client_methods": client_methods,
        "uncovered_candidates": sorted(
            uncovered,
            key=lambda item: (-int(item["priority_score"]), str(item["host"]), str(item["c"]), str(item["a"])),
        ),
        "duplicate_groups": sorted(
            duplicate_groups,
            key=lambda item: (-int(item["url_count"]), str(item["host"]), str(item["c"]), str(item["a"])),
        ),
        "priority_candidates": priority_candidates[:50],
        "warnings": warnings,
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def compact_summary(payload: dict[str, Any], output_path: Path, dry_run: bool) -> dict[str, Any]:
    return {
        "schema_version": payload["schema_version"],
        "mode": "dry_run" if dry_run else "write_output",
        "output_path": "" if dry_run else str(output_path),
        "summary": payload["summary"],
        "top_priority_candidates": [
            {
                "host": item["host"],
                "c": item["c"],
                "a": item["a"],
                "type": item["type"],
                "priority_score": item["priority_score"],
                "priority_category": item["priority_category"],
                "source_files": item["source_files"][:3],
            }
            for item in payload["priority_candidates"][:10]
        ],
        "warning_file_count": len(payload["warnings"]),
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    source_dir = Path(str(args.source_dir)).expanduser().resolve()
    output_path = Path(str(args.output)).expanduser().resolve()
    payload = build_inventory(source_dir)
    if not bool(args.dry_run):
        write_json(output_path, payload)
    print(json.dumps(compact_summary(payload, output_path, bool(args.dry_run)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
