#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only daily observer for YOGA data-port foundations.

Runs the KPL HTTP/catalog/enhancement adapters, then writes a compact summary
for live observation. It does not change strategy inputs, AI prompts, relay
routes, or production actions. (Tushare 1min port retired 2026-06.)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from yoga_data_port_adapters_a_stock_sidecar import build_report as build_a_stock_sidecar_report
from yoga_data_port_adapters_a_stock_sidecar import save_report as save_a_stock_sidecar_report
from yoga_data_port_adapters_kpl_catalog import build_report as build_kpl_catalog_report
from yoga_data_port_adapters_kpl_catalog import save_report as save_kpl_catalog_report
from yoga_data_port_adapters_kpl_emotion_shadow import build_report as build_kpl_emotion_shadow_report
from yoga_data_port_adapters_kpl_emotion_shadow import save_report as save_kpl_emotion_shadow_report
from yoga_data_port_adapters_kpl_enhancement import build_report as build_kpl_enhancement_report
from yoga_data_port_adapters_kpl_enhancement import save_report as save_kpl_enhancement_report
from yoga_data_port_adapters_kpl_enhancement import FALLBACK_SECTOR_PLATE_ID, FALLBACK_STOCK_ID
from yoga_data_port_adapters_kpl_http import build_report as build_kpl_http_report
from yoga_data_port_adapters_kpl_http import save_report as save_kpl_http_report
from yoga_data_port_adapters_kpl_macro_flow_shadow import build_report as build_kpl_macro_flow_shadow_report
from yoga_data_port_adapters_kpl_macro_flow_shadow import save_report as save_kpl_macro_flow_shadow_report
from yoga_data_port_adapters_kpl_theme_dragon_shadow import build_report as build_kpl_theme_dragon_shadow_report
from yoga_data_port_adapters_kpl_theme_dragon_shadow import save_report as save_kpl_theme_dragon_shadow_report
from yoga_data_port_adapters_serve_shadow import build_report as build_serve_shadow_report
from yoga_data_port_adapters_serve_shadow import save_report as save_serve_shadow_report


def split_ts_codes(raw_ts_code: str) -> list[str]:
    codes: list[str] = [item.strip().upper() for item in raw_ts_code.split(",") if item.strip()]
    if not codes:
        raise ValueError("--ts-code must include at least one code")
    return codes


MODULE = "DataPortObserver"
TRACK_PATH = BASE_PATH / "track"
DEFAULT_TS_CODES = "AUTO"
DEFAULT_FREQ = "1MIN"
DEFAULT_STOCK_ID = "AUTO"
AUTO_TS_CODES = "AUTO"
MIDDAY_MARKET_PROXY_CODES: tuple[str, ...] = ("510300.SH",)


class ComponentStatus(TypedDict):
    name: str
    generated_at: str
    ready: bool
    freshness_class: str
    production_behavior_changed: bool
    promotion_use_allowed: bool
    output_path: str
    error_type: str
    error_message: str
    summary: dict[str, Any]


class ObserverReport(TypedDict):
    schema_version: int
    generated_at: str
    generated_at_epoch: int
    observer_window: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    constraints: dict[str, bool]
    inputs: dict[str, str]
    components: list[ComponentStatus]
    summary: dict[str, Any]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only daily market data-port observer summary.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--ts-code", default=DEFAULT_TS_CODES, help="Comma-separated Tushare codes.")
    parser.add_argument("--freq", default=DEFAULT_FREQ)
    parser.add_argument("--stock-id", default=DEFAULT_STOCK_ID, help="Six-digit KPL stock id or AUTO.")
    parser.add_argument("--observer-window", required=True)
    return parser.parse_args(argv)


def report_date(generated_at: dt.datetime) -> str:
    return generated_at.strftime("%Y%m%d")


def load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return payload if isinstance(payload, dict) else {}


def resolve_catalog_track_path(date_key: str) -> Path:
    direct_path = TRACK_PATH / f"kpl_data_port_catalog_{date_key}.json"
    if direct_path.exists():
        return direct_path
    dated_paths: list[Path] = []
    for path in sorted(TRACK_PATH.glob("kpl_data_port_catalog_*.json")):
        suffix = path.stem.replace("kpl_data_port_catalog_", "", 1)
        if len(suffix) == 8 and suffix.isdigit() and suffix <= date_key:
            dated_paths.append(path)
    if dated_paths:
        return dated_paths[-1]
    return direct_path


def dedupe_codes(codes: Sequence[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw_code in codes:
        code = str(raw_code).strip().upper()
        if not code or code in seen:
            continue
        ordered.append(code)
        seen.add(code)
    return ordered


def extract_ts_codes(rows: Any, limit: int) -> list[str]:
    if not isinstance(rows, list):
        return []
    codes: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code", "")).strip().upper()
        if code:
            codes.append(code)
        if len(codes) >= limit:
            break
    return codes


def load_midday_pre_review_ts_codes(date_key: str) -> list[str]:
    all_codes = [
        *MIDDAY_MARKET_PROXY_CODES,
    ]
    deduped = dedupe_codes(all_codes)
    if not deduped:
        raise ValueError("midday_pre_review ts_codes resolved empty")
    return deduped


def resolve_observer_ts_codes(raw_ts_code: str, observer_window: str, date_key: str) -> list[str]:
    normalized = str(raw_ts_code or "").strip().upper()
    if observer_window == "midday_pre_review" and normalized == AUTO_TS_CODES:
        return load_midday_pre_review_ts_codes(date_key)
    if not normalized:
        raise ValueError("--ts-code is required")
    return split_ts_codes(normalized)


def kpl_http_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    freshness_class = str(summary.get("freshness_scope", "unknown"))
    return {
        "name": "kpl_http_ecology",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("read_only_port_ready", False)),
        "freshness_class": freshness_class,
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def failed_component(name: str, exc: Exception) -> ComponentStatus:
    return {
        "name": name,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "ready": False,
        "freshness_class": "error",
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "output_path": "",
        "error_type": type(exc).__name__,
        "error_message": str(exc),
        "summary": {
            "read_only_port_ready": False,
            "production_behavior_changed": False,
            "promotion_use_allowed": False,
        },
    }


def kpl_catalog_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "kpl_catalog_layer",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("catalog_contract_ok", False)),
        "freshness_class": "catalog",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def kpl_enhancement_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "kpl_enhancement_shadow",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("enhancement_contract_ok", False)),
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def a_stock_sidecar_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "a_stock_data_sidecar",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("sidecar_contract_ok", False)) and int(summary.get("ready_count", 0)) > 0,
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": {
            **summary,
            "family_status": summary.get("family_status", {}),
        },
    }


def kpl_macro_flow_shadow_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "kpl_macro_flow_shadow",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("shadow_contract_ok", False)) and int(summary.get("ready_count", 0)) > 0,
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def kpl_emotion_shadow_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "kpl_emotion_shadow",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("shadow_contract_ok", False)) and int(summary.get("ready_count", 0)) > 0,
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def kpl_theme_dragon_shadow_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "kpl_theme_dragon_shadow",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("shadow_contract_ok", False)) and int(summary.get("ready_count", 0)) > 0,
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def serve_shadow_component(report: dict[str, Any], output_path: str) -> ComponentStatus:
    summary = dict(report.get("summary", {}))
    return {
        "name": "data_port_serve_shadow",
        "generated_at": str(report.get("generated_at", "")),
        "ready": bool(summary.get("shadow_contract_ok", False)) and int(summary.get("ready_shadow_count", 0)) > 0,
        "freshness_class": "shadow",
        "production_behavior_changed": bool(report.get("production_behavior_changed", True)),
        "promotion_use_allowed": bool(report.get("promotion_use_allowed", True)),
        "output_path": output_path,
        "error_type": "",
        "error_message": "",
        "summary": summary,
    }


def build_summary(components: list[ComponentStatus]) -> dict[str, Any]:
    unsafe_components = [
        component["name"]
        for component in components
        if component["production_behavior_changed"] or component["promotion_use_allowed"]
    ]
    ready_components = [component["name"] for component in components if component["ready"]]
    failed_components = [component["name"] for component in components if component["error_type"]]
    return {
        "ready_component_count": len(ready_components),
        "component_count": len(components),
        "ready_components": ready_components,
        "failed_component_count": len(failed_components),
        "failed_components": failed_components,
        "unsafe_component_count": len(unsafe_components),
        "unsafe_components": unsafe_components,
        "all_components_safe": not unsafe_components,
        "all_components_ready_live": len(ready_components) == len(components),
        "observation_ready": len(ready_components) > 0 and not unsafe_components,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "socket_route_status": "paused",
    }


def build_observer_report(ts_codes: list[str], freq: str, stock_id: str, observer_window: str) -> ObserverReport:
    generated_at_dt = dt.datetime.now()
    generated_at = generated_at_dt.isoformat(timespec="seconds")
    date_key = report_date(generated_at_dt)
    output_path = TRACK_PATH / f"daily_market_data_port_summary_{date_key}.json"
    audit_path = TRACK_PATH / f"daily_market_data_port_summary_{date_key}.jsonl"

    components: list[ComponentStatus] = []
    try:
        kpl_report = build_kpl_http_report(stock_id)
        kpl_output = save_kpl_http_report(kpl_report)
        components.append(kpl_http_component(dict(kpl_report), kpl_output))
    except Exception as exc:
        components.append(failed_component("kpl_http_ecology", exc))

    try:
        catalog_track_path = resolve_catalog_track_path(date_key)
        if catalog_track_path.exists():
            kpl_catalog_report = load_json_dict(catalog_track_path)
            kpl_catalog_output = str(catalog_track_path)
        else:
            kpl_catalog_report = build_kpl_catalog_report(date_key)
            kpl_catalog_output, _ = save_kpl_catalog_report(kpl_catalog_report)
        components.append(kpl_catalog_component(dict(kpl_catalog_report), kpl_catalog_output))
    except Exception as exc:
        components.append(failed_component("kpl_catalog_layer", exc))

    try:
        emotion_shadow_report = build_kpl_emotion_shadow_report(date_key)
        emotion_shadow_output, _ = save_kpl_emotion_shadow_report(emotion_shadow_report)
        components.append(kpl_emotion_shadow_component(dict(emotion_shadow_report), emotion_shadow_output))
    except Exception as exc:
        components.append(failed_component("kpl_emotion_shadow", exc))

    try:
        kpl_enhancement_report = build_kpl_enhancement_report(date_key, FALLBACK_SECTOR_PLATE_ID, FALLBACK_STOCK_ID)
        kpl_enhancement_output, _ = save_kpl_enhancement_report(kpl_enhancement_report)
        components.append(kpl_enhancement_component(dict(kpl_enhancement_report), kpl_enhancement_output))
    except Exception as exc:
        components.append(failed_component("kpl_enhancement_shadow", exc))

    try:
        a_stock_sidecar_report = build_a_stock_sidecar_report(date_key, FALLBACK_STOCK_ID)
        a_stock_sidecar_output, _ = save_a_stock_sidecar_report(a_stock_sidecar_report)
        components.append(a_stock_sidecar_component(dict(a_stock_sidecar_report), a_stock_sidecar_output))
    except Exception as exc:
        components.append(failed_component("a_stock_data_sidecar", exc))

    try:
        macro_flow_report = build_kpl_macro_flow_shadow_report(date_key, FALLBACK_STOCK_ID)
        macro_flow_output, _ = save_kpl_macro_flow_shadow_report(macro_flow_report)
        components.append(kpl_macro_flow_shadow_component(dict(macro_flow_report), macro_flow_output))
    except Exception as exc:
        components.append(failed_component("kpl_macro_flow_shadow", exc))

    try:
        theme_dragon_report = build_kpl_theme_dragon_shadow_report(date_key, FALLBACK_STOCK_ID)
        theme_dragon_output, _ = save_kpl_theme_dragon_shadow_report(theme_dragon_report)
        components.append(kpl_theme_dragon_shadow_component(dict(theme_dragon_report), theme_dragon_output))
    except Exception as exc:
        components.append(failed_component("kpl_theme_dragon_shadow", exc))

    try:
        serve_shadow_report = build_serve_shadow_report(date_key)
        serve_shadow_output, _ = save_serve_shadow_report(serve_shadow_report)
        components.append(serve_shadow_component(dict(serve_shadow_report), serve_shadow_output))
    except Exception as exc:
        components.append(failed_component("data_port_serve_shadow", exc))

    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "generated_at_epoch": int(time.time()),
        "observer_window": observer_window,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "constraints": {
            "strategy_inputs_not_changed": True,
            "ai_prompts_not_changed": True,
            "relay_routes_not_changed": True,
            "production_actions_not_changed": True,
            "socket_route_paused": True,
            "kpl_http_ecology_only": True,
            "kpl_catalog_track_only": True,
            "kpl_emotion_shadow_only": True,
            "kpl_enhancement_shadow_only": True,
            "a_stock_sidecar_shadow_only": True,
            "kpl_macro_flow_shadow_only": True,
            "kpl_theme_dragon_shadow_only": True,
            "data_port_serve_shadow_only": True,
        },
        "inputs": {
            "ts_codes": ",".join(ts_codes),
            "freq": freq,
            "stock_id": stock_id,
        },
        "components": components,
        "summary": build_summary(components),
        "outputs": {
            "report_json": str(output_path),
            "audit_jsonl": str(audit_path),
        },
    }


def append_audit_row(report: ObserverReport) -> None:
    audit_path = report["outputs"]["audit_jsonl"]
    row = {
        "generated_at": report["generated_at"],
        "generated_at_epoch": report["generated_at_epoch"],
        "observer_window": report["observer_window"],
        "evidence_only": report["evidence_only"],
        "production_behavior_changed": report["production_behavior_changed"],
        "promotion_use_allowed": report["promotion_use_allowed"],
        "components": report["components"],
        "summary": report["summary"],
        "report_json": report["outputs"]["report_json"],
    }
    Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def save_observer_report(report: ObserverReport) -> str:
    output_path = report["outputs"]["report_json"]
    ok = safe_json_save(output_path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save daily data-port observer report: {output_path}")
    append_audit_row(report)
    return output_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = report_date(dt.datetime.now())
    ts_codes = resolve_observer_ts_codes(str(args.ts_code), str(args.observer_window), date_key)
    report = build_observer_report(ts_codes, str(args.freq), str(args.stock_id), str(args.observer_window))
    output_path = save_observer_report(report)
    summary = report["summary"]
    log(
        "Daily data-port observer summary saved "
        f"output={output_path} "
        f"observation_ready={summary['observation_ready']} "
        f"ready_component_count={summary['ready_component_count']} "
        f"all_components_ready_live={summary['all_components_ready_live']}",
        module=MODULE,
    )
    print(output_path)
    if not bool(summary["observation_ready"]):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
