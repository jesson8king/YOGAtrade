#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only serve-shadow catalog for the YOGA data port.

This adapter merges static data-port capability definitions with the latest
shadow/runtime evidence already written by other adapters. It does not call
providers and it does not alter any production routing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from yoga_data_port_registry import list_port_capabilities


MODULE = "ServeShadowCatalog"
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
REPORT_TIMEZONE = dt.timezone(dt.timedelta(hours=8))


class CapabilityRuntimeRow(TypedDict):
    capability_id: str
    serve_api: str
    domain: str
    source_family: str
    capability_kind: str
    max_reachable_permission: str
    window_eligibility: list[str]
    ai_prompt_allowed: bool
    production_action_allowed: bool
    shadow_only: bool
    status: str
    runtime_ready: bool
    runtime_degraded: bool
    catalog_known: bool
    ready_providers: list[str]
    degraded_providers: list[str]
    catalog_labels: list[str]
    notes: list[str]


class ServeShadowReport(TypedDict):
    schema_version: int
    generated_at: str
    report_date: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    source_files: dict[str, str]
    summary: dict[str, Any]
    capabilities: list[CapabilityRuntimeRow]
    outputs: dict[str, str]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only serve shadow catalog for the data port.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Report date YYYYMMDD, default Beijing today.")
    return parser.parse_args(argv)


def beijing_today() -> str:
    return dt.datetime.now(REPORT_TIMEZONE).strftime("%Y%m%d")


def read_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def resolve_latest_dated_path(prefix: str, report_date: str) -> Path:
    direct = TRACK_PATH / f"{prefix}_{report_date}.json"
    if direct.exists():
        return direct
    dated: list[Path] = []
    for path in sorted(TRACK_PATH.glob(f"{prefix}_*.json")):
        suffix = path.stem.replace(f"{prefix}_", "", 1)
        if len(suffix) == 8 and suffix.isdigit() and suffix <= report_date:
            dated.append(path)
    if dated:
        return dated[-1]
    return direct


def kpl_http_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_http_data_port_{report_date}.json"


def kpl_catalog_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_data_port_catalog_{report_date}.json"


def resolve_kpl_catalog_path(report_date: str) -> Path:
    direct = kpl_catalog_path(report_date)
    if direct.exists():
        return direct
    candidates = sorted(TRACK_PATH.glob("kpl_data_port_catalog_*.json"))
    dated: list[Path] = []
    for path in candidates:
        suffix = path.stem.replace("kpl_data_port_catalog_", "", 1)
        if len(suffix) == 8 and suffix.isdigit() and suffix <= report_date:
            dated.append(path)
    if dated:
        return dated[-1]
    return direct


def a_stock_sidecar_path(report_date: str) -> Path:
    return TRACK_PATH / f"a_stock_data_sidecar_{report_date}.json"


def kpl_enhancement_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_enhancement_shadow_{report_date}.json"


def kpl_emotion_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_emotion_shadow_{report_date}.json"


def kpl_macro_flow_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_macro_flow_shadow_{report_date}.json"


def kpl_theme_dragon_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_theme_dragon_shadow_{report_date}.json"


def tushare_port_path(report_date: str) -> Path:
    return resolve_latest_dated_path("tushare_minute_price_volume_port", report_date)


def truth_ledger_path() -> Path:
    return TRACK_PATH / "truth_ledger_unified_latest.json"


def history_corpus_assessment_path() -> Path:
    return TRACK_PATH / "kpl_method_corpus_assessment_latest.json"


def narrative_history_path() -> Path:
    return TRACK_PATH / "narrative_history.json"


def build_catalog_labels(catalog_payload: dict[str, Any]) -> dict[str, list[str]]:
    matrix = catalog_payload.get("capability_matrix", {})
    if not isinstance(matrix, dict):
        return {}
    result: dict[str, list[str]] = {}
    for capability_id, row in matrix.items():
        if not isinstance(row, dict):
            continue
        labels = result.setdefault(str(capability_id), [])
        interface_layers = row.get("interface_layers", {})
        if isinstance(interface_layers, dict):
            for values in interface_layers.values():
                if not isinstance(values, list):
                    continue
                for value in values:
                    text = str(value).strip()
                    if text and text not in labels:
                        labels.append(text)
        method_layers = row.get("method_layers", {})
        if isinstance(method_layers, dict):
            for values in method_layers.values():
                if not isinstance(values, list):
                    continue
                for value in values:
                    text = str(value).strip()
                    if text and text not in labels:
                        labels.append(text)
    return result


def build_kpl_http_ready_map(kpl_http_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    endpoints = kpl_http_payload.get("endpoints", [])
    if not isinstance(endpoints, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in endpoints:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)):
            bucket["ready"].append(label)
        elif bool(row.get("ok", False)):
            bucket["degraded"].append(label)
    return result


def build_a_stock_ready_map(sidecar_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = sidecar_payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)) and not str(row.get("error_type", "")).strip():
            bucket["ready"].append(label)
        else:
            bucket["degraded"].append(label)
    return result


def build_tushare_ready_map(tushare_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    summary = tushare_payload.get("summary", {})
    if not isinstance(summary, dict):
        return {}
    if str(summary.get("capability_id", "")).strip() != "minute_price_volume_now":
        return {}
    if bool(summary.get("read_only_port_ready", False)):
        return {"minute_price_volume_now": {"ready": ["rt_min+rt_min_daily"], "degraded": []}}
    freshness = str(summary.get("freshness_class", "unknown"))
    return {"minute_price_volume_now": {"ready": [], "degraded": [f"rt_min+rt_min_daily:{freshness}"]}}


def build_truth_ready_map(truth_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if not truth_payload:
        return {}
    rows = truth_payload.get("rows")
    summary = truth_payload.get("summary", {})
    row_count = len(rows) if isinstance(rows, list) else int(summary.get("row_count", 0) or 0)
    if row_count > 0 and bool(truth_payload.get("read_only", False)):
        return {"truth_t1_reconcile": {"ready": ["truth_ledger_unified_latest"], "degraded": []}}
    return {"truth_t1_reconcile": {"ready": [], "degraded": ["truth_ledger_unified_latest:empty_or_not_read_only"]}}


def build_history_ready_map(history_payload: dict[str, Any], narrative_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    ready: list[str] = []
    degraded: list[str] = []
    comparison_findings = history_payload.get("comparison_findings")
    if isinstance(comparison_findings, list) and comparison_findings:
        ready.append("kpl_method_corpus_assessment_latest")
    elif history_payload:
        degraded.append("kpl_method_corpus_assessment_latest:missing_findings")
    narratives = narrative_payload.get("narratives")
    if isinstance(narratives, list) and narratives:
        ready.append("narrative_history")
    elif narrative_payload:
        degraded.append("narrative_history:empty_narratives")
    if not ready and not degraded:
        return {}
    return {"history_corpus": {"ready": ready, "degraded": degraded}}


def build_enhancement_ready_map(enhancement_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = enhancement_payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)) and not str(row.get("error_type", "")).strip():
            bucket["ready"].append(label)
        else:
            bucket["degraded"].append(label)
    return result


def build_emotion_ready_map(emotion_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = emotion_payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)) and not str(row.get("error_type", "")).strip():
            bucket["ready"].append(label)
        else:
            bucket["degraded"].append(label)
    return result


def build_macro_flow_ready_map(macro_flow_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = macro_flow_payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)) and not str(row.get("error_type", "")).strip():
            bucket["ready"].append(label)
        else:
            bucket["degraded"].append(label)
    return result


def build_theme_dragon_ready_map(theme_dragon_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = theme_dragon_payload.get("results", [])
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        capability_id = str(row.get("capability_id", "")).strip()
        label = str(row.get("label", "")).strip()
        if not capability_id or not label:
            continue
        bucket = result.setdefault(capability_id, {"ready": [], "degraded": []})
        if bool(row.get("ok", False)) and not bool(row.get("degraded", False)) and not str(row.get("error_type", "")).strip():
            bucket["ready"].append(label)
        else:
            bucket["degraded"].append(label)
    return result


def build_capability_row(
    capability: Any,
    catalog_labels: dict[str, list[str]],
    kpl_http_ready: dict[str, dict[str, Any]],
    emotion_ready: dict[str, dict[str, Any]],
    enhancement_ready: dict[str, dict[str, Any]],
    macro_flow_ready: dict[str, dict[str, Any]],
    theme_dragon_ready: dict[str, dict[str, Any]],
    a_stock_ready: dict[str, dict[str, Any]],
    tushare_ready: dict[str, dict[str, Any]],
    truth_ready: dict[str, dict[str, Any]],
    history_ready: dict[str, dict[str, Any]],
) -> CapabilityRuntimeRow:
    capability_id = str(capability.capability_id)
    ready_providers: list[str] = []
    degraded_providers: list[str] = []
    notes: list[str] = []
    for source_map in (
        kpl_http_ready,
        emotion_ready,
        enhancement_ready,
        macro_flow_ready,
        theme_dragon_ready,
        a_stock_ready,
        tushare_ready,
        truth_ready,
        history_ready,
    ):
        bucket = source_map.get(capability_id, {})
        if not isinstance(bucket, dict):
            continue
        for label in bucket.get("ready", []):
            text = str(label).strip()
            if text and text not in ready_providers:
                ready_providers.append(text)
        for label in bucket.get("degraded", []):
            text = str(label).strip()
            if text and text not in degraded_providers:
                degraded_providers.append(text)
    catalog_known = capability_id in catalog_labels
    labels = list(catalog_labels.get(capability_id, []))
    if capability.source_family == "kpl_http_external":
        notes.append("shadow providers may come from a-stock-data external context sidecar")
    if capability.source_family == "tushare_rt_min":
        notes.append("runtime evidence depends on same-day Tushare minute artifacts")
    if capability_id == "postclose_attribution_context":
        notes.append("ready status remains post-close only even when catalog is known")

    if ready_providers:
        status = "ready_shadow"
    elif degraded_providers:
        status = "degraded_shadow"
    elif catalog_known:
        status = "catalog_only"
    else:
        status = "missing_runtime_evidence"

    return {
        "capability_id": capability_id,
        "serve_api": str(capability.serve_api),
        "domain": str(capability.domain),
        "source_family": str(capability.source_family),
        "capability_kind": str(capability.capability_kind),
        "max_reachable_permission": str(capability.max_reachable_permission),
        "window_eligibility": list(capability.window_eligibility),
        "ai_prompt_allowed": bool(capability.ai_prompt_allowed),
        "production_action_allowed": bool(capability.production_action_allowed),
        "shadow_only": True,
        "status": status,
        "runtime_ready": bool(ready_providers),
        "runtime_degraded": (not bool(ready_providers)) and bool(degraded_providers),
        "catalog_known": catalog_known,
        "ready_providers": ready_providers,
        "degraded_providers": degraded_providers,
        "catalog_labels": labels,
        "notes": notes,
    }


def build_summary(rows: list[CapabilityRuntimeRow]) -> dict[str, Any]:
    ready_ids = [row["capability_id"] for row in rows if row["status"] == "ready_shadow"]
    degraded_ids = [row["capability_id"] for row in rows if row["status"] == "degraded_shadow"]
    catalog_only_ids = [row["capability_id"] for row in rows if row["status"] == "catalog_only"]
    missing_ids = [row["capability_id"] for row in rows if row["status"] == "missing_runtime_evidence"]
    return {
        "total_capabilities": len(rows),
        "ready_shadow_count": len(ready_ids),
        "degraded_shadow_count": len(degraded_ids),
        "catalog_only_count": len(catalog_only_ids),
        "missing_runtime_evidence_count": len(missing_ids),
        "ready_shadow_ids": ready_ids,
        "degraded_shadow_ids": degraded_ids,
        "catalog_only_ids": catalog_only_ids,
        "missing_runtime_evidence_ids": missing_ids,
        "shadow_contract_ok": all(row["shadow_only"] and not row["production_action_allowed"] for row in rows),
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
    }


def build_markdown(report: ServeShadowReport) -> str:
    summary = report["summary"]
    lines = [
        f"# Data Port Serve Shadow Catalog {report['report_date']}",
        "",
        "## Summary",
        f"- ready_shadow=`{summary['ready_shadow_count']}` degraded_shadow=`{summary['degraded_shadow_count']}` catalog_only=`{summary['catalog_only_count']}` missing_runtime_evidence=`{summary['missing_runtime_evidence_count']}` total=`{summary['total_capabilities']}`",
        f"- shadow_contract_ok=`{summary['shadow_contract_ok']}`",
        "",
        "## Ready Shadow",
    ]
    for row in report["capabilities"]:
        if row["status"] != "ready_shadow":
            continue
        lines.append(
            f"- {row['capability_id']} | serve_api={row['serve_api']} | providers={','.join(row['ready_providers'])}"
        )
    lines.extend(["", "## Degraded Shadow"])
    for row in report["capabilities"]:
        if row["status"] != "degraded_shadow":
            continue
        lines.append(
            f"- {row['capability_id']} | serve_api={row['serve_api']} | degraded={','.join(row['degraded_providers'])}"
        )
    lines.extend(["", "## Catalog Only"])
    for row in report["capabilities"]:
        if row["status"] != "catalog_only":
            continue
        label_preview = ",".join(row["catalog_labels"][:3])
        lines.append(
            f"- {row['capability_id']} | serve_api={row['serve_api']} | labels={label_preview}"
        )
    return "\n".join(lines)


def build_report(report_date: str) -> ServeShadowReport:
    kpl_http_payload = read_json_if_exists(kpl_http_path(report_date))
    catalog_resolved_path = resolve_kpl_catalog_path(report_date)
    catalog_payload = read_json_if_exists(catalog_resolved_path)
    emotion_payload = read_json_if_exists(kpl_emotion_path(report_date))
    enhancement_payload = read_json_if_exists(kpl_enhancement_path(report_date))
    macro_flow_payload = read_json_if_exists(kpl_macro_flow_path(report_date))
    theme_dragon_payload = read_json_if_exists(kpl_theme_dragon_path(report_date))
    sidecar_payload = read_json_if_exists(a_stock_sidecar_path(report_date))
    tushare_payload = read_json_if_exists(tushare_port_path(report_date))
    truth_payload = read_json_if_exists(truth_ledger_path())
    history_payload = read_json_if_exists(history_corpus_assessment_path())
    narrative_payload = read_json_if_exists(narrative_history_path())
    catalog_labels = build_catalog_labels(catalog_payload)
    kpl_http_ready = build_kpl_http_ready_map(kpl_http_payload)
    emotion_ready = build_emotion_ready_map(emotion_payload)
    enhancement_ready = build_enhancement_ready_map(enhancement_payload)
    macro_flow_ready = build_macro_flow_ready_map(macro_flow_payload)
    theme_dragon_ready = build_theme_dragon_ready_map(theme_dragon_payload)
    a_stock_ready = build_a_stock_ready_map(sidecar_payload)
    tushare_ready = build_tushare_ready_map(tushare_payload)
    truth_ready = build_truth_ready_map(truth_payload)
    history_ready = build_history_ready_map(history_payload, narrative_payload)
    rows = [
        build_capability_row(
            capability,
            catalog_labels,
            kpl_http_ready,
            emotion_ready,
            enhancement_ready,
            macro_flow_ready,
            theme_dragon_ready,
            a_stock_ready,
            tushare_ready,
            truth_ready,
            history_ready,
        )
        for capability in list_port_capabilities()
    ]
    rows.sort(key=lambda item: item["capability_id"])
    return {
        "schema_version": 1,
        "generated_at": dt.datetime.now(REPORT_TIMEZONE).isoformat(timespec="seconds"),
        "report_date": report_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "source_files": {
            "kpl_http_port": str(kpl_http_path(report_date)),
            "kpl_catalog": str(catalog_resolved_path),
            "kpl_emotion": str(kpl_emotion_path(report_date)),
            "kpl_enhancement": str(kpl_enhancement_path(report_date)),
            "kpl_macro_flow": str(kpl_macro_flow_path(report_date)),
            "kpl_theme_dragon": str(kpl_theme_dragon_path(report_date)),
            "a_stock_sidecar": str(a_stock_sidecar_path(report_date)),
            "tushare_port": str(tushare_port_path(report_date)),
            "truth_ledger": str(truth_ledger_path()),
            "history_corpus_assessment": str(history_corpus_assessment_path()),
            "narrative_history": str(narrative_history_path()),
        },
        "summary": build_summary(rows),
        "capabilities": rows,
        "outputs": {
            "json": str(TRACK_PATH / f"data_port_serve_shadow_{report_date}.json"),
            "markdown": str(OUTPUT_PATH / f"data_port_serve_shadow_{report_date}.md"),
        },
    }


def save_report(report: ServeShadowReport) -> tuple[str, str]:
    json_path = report["outputs"]["json"]
    markdown_path = report["outputs"]["markdown"]
    if not safe_json_save(json_path, report, atomic=True):
        raise RuntimeError(f"failed to save serve shadow catalog: {json_path}")
    markdown_target = Path(markdown_path)
    markdown_target.parent.mkdir(parents=True, exist_ok=True)
    markdown_tmp = markdown_target.with_suffix(markdown_target.suffix + ".tmp")
    markdown_tmp.write_text(build_markdown(report), encoding="utf-8")
    markdown_tmp.replace(markdown_target)
    return json_path, markdown_path


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    report_date = str(args.date) if args.date else beijing_today()
    report = build_report(report_date)
    json_path, markdown_path = save_report(report)
    summary = report["summary"]
    log(
        "serve shadow catalog saved "
        f"json={json_path} markdown={markdown_path} "
        f"ready_shadow={summary['ready_shadow_count']} "
        f"degraded_shadow={summary['degraded_shadow_count']}",
        module=MODULE,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
