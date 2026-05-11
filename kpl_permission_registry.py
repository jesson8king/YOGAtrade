#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only KPL permission registry for Phase 0.

This script reads existing KPL track artifacts and emits a permission report.
It does not call KPL, change production routing, or alter AI Gate decisions.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


JsonDict = Dict[str, Any]

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
ALIGNMENT_PATH = TRACK_PATH / "kpl_consumer_alignment_latest.json"
ASSESSMENT_PATH = TRACK_PATH / "kpl_full_monitor_assessment.json"
UNUSED_PROBE_PATH = TRACK_PATH / "kpl_unused_interface_probe_latest.json"
CORPUS_ASSESSMENT_PATH = TRACK_PATH / "kpl_method_corpus_assessment_latest.json"
THRESHOLDS_PATH = TRACK_PATH / "kpl_permission_thresholds.json"
EMPTY_SEMANTICS_PATH = TRACK_PATH / "kpl_empty_semantics.json"
MONITOR_JSONL_PATH = LOG_PATH / "kpl_full_monitor.jsonl"

PERMISSION_ORDER = {
    "P0": 0,
    "P1": 1,
    "UNKNOWN": 1,
    "P2": 2,
    "P3": 3,
}


def read_json(path: Path) -> JsonDict:
    if not path.exists():
        raise FileNotFoundError(f"required KPL permission input is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def write_json(path: Path, payload: JsonDict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def parse_args(argv: List[str]) -> Tuple[str, str]:
    if len(argv) == 2 and argv[1] == "status":
        return "status", today_compact()
    if len(argv) == 4 and argv[1] == "status" and argv[2] == "--date":
        report_date = argv[3]
        if not re.fullmatch(r"\d{8}", report_date):
            raise ValueError("--date must use YYYYMMDD format")
        return "status", report_date
    raise ValueError("usage: python3 kpl_permission_registry.py status [--date YYYYMMDD]")


def path_mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def compact_date_from_iso(value: str) -> str:
    match = re.match(r"(\d{4})-?(\d{2})-?(\d{2})", value)
    if not match:
        return ""
    return "".join(match.groups())


def parse_timestamp(value: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value[:19], fmt)
        except ValueError:
            continue
    return None


def classify_freshness(produced_at: str, report_date: str, generated_at: str, max_age_seconds: int) -> str:
    produced_date = compact_date_from_iso(produced_at)
    if not produced_date:
        return "stale_unknown"
    produced_dt = parse_timestamp(produced_at)
    generated_dt = parse_timestamp(generated_at)
    if produced_date == report_date:
        if produced_dt is not None and generated_dt is not None:
            age_seconds = (generated_dt - produced_dt).total_seconds()
            if age_seconds <= max_age_seconds:
                return "live"
            return "intraday_stale"
        return "fresh"
    try:
        produced_dt = datetime.strptime(produced_date, "%Y%m%d")
        report_dt = datetime.strptime(report_date, "%Y%m%d")
    except ValueError:
        return "stale_unknown"
    gap_days = (report_dt.date() - produced_dt.date()).days
    if gap_days <= 0:
        return "fresh"
    if gap_days == 1:
        return "stale_t1"
    if gap_days <= 3:
        return "stale_t3"
    return "stale_legacy"


def normalize_permission(value: str) -> str:
    if value in PERMISSION_ORDER:
        return value
    return "UNKNOWN"


def cap_permission(permission: str, cap_value: str) -> str:
    normalized_permission = normalize_permission(permission)
    normalized_cap = normalize_permission(cap_value)
    if PERMISSION_ORDER[normalized_permission] <= PERMISSION_ORDER[normalized_cap]:
        return normalized_permission
    return normalized_cap


def collect_alignment_items(alignment: JsonDict) -> JsonDict:
    items: JsonDict = {}
    for group_name in ("production_candidates", "good_but_unused", "failed_but_not_used"):
        group = alignment.get(group_name, [])
        if not isinstance(group, list):
            continue
        for raw_item in group:
            if not isinstance(raw_item, dict):
                continue
            label = str(raw_item.get("label", "")).strip()
            if not label:
                continue
            item = dict(raw_item)
            item["alignment_group"] = group_name
            items[label] = item
    return items


def collect_assessment_items(assessment: JsonDict) -> JsonDict:
    layers = assessment.get("reliability_layers", {})
    if not isinstance(layers, dict):
        return {}
    items: JsonDict = {}
    for layer_name in ("stable_whitelist", "graylist", "blacklist"):
        layer = layers.get(layer_name, [])
        if not isinstance(layer, list):
            continue
        for raw_item in layer:
            if not isinstance(raw_item, dict):
                continue
            label = str(raw_item.get("label", "")).strip()
            if not label:
                continue
            item = dict(raw_item)
            item["assessment_layer"] = layer_name
            items[label] = item
    return items


def collect_unused_probe_items(unused_probe: JsonDict) -> JsonDict:
    results = unused_probe.get("results", [])
    if not isinstance(results, list):
        return {}
    items: JsonDict = {}
    for raw_item in results:
        if not isinstance(raw_item, dict):
            continue
        label = str(raw_item.get("label", "")).strip()
        if not label:
            continue
        items[label] = dict(raw_item)
    return items


def collect_signature_findings(corpus_assessment: JsonDict) -> Dict[str, str]:
    findings = corpus_assessment.get("comparison_findings", [])
    result: Dict[str, str] = {}
    if not isinstance(findings, list):
        return result
    for raw_item in findings:
        if not isinstance(raw_item, dict):
            continue
        label = str(raw_item.get("label", "")).strip()
        finding = str(raw_item.get("finding", "")).strip()
        if label and finding:
            result[label] = finding
    return result


def merge_capability(label: str, alignment_items: JsonDict, assessment_items: JsonDict, unused_items: JsonDict) -> JsonDict:
    merged: JsonDict = {"label": label}
    has_primary_source = False
    for source_name, source_items in (
        ("alignment", alignment_items),
        ("assessment", assessment_items),
        ("unused_probe", unused_items),
    ):
        source_item = source_items.get(label, {})
        if not isinstance(source_item, dict) or not source_item:
            continue
        has_primary_source = True
        for key, value in source_item.items():
            if key not in merged or merged.get(key) in ("", None, [], {}):
                merged[key] = value
        merged[f"has_{source_name}"] = True
    if not has_primary_source:
        merged["monitor_only"] = True
    return merged


def collect_labels(
    alignment_items: JsonDict,
    assessment_items: JsonDict,
    unused_items: JsonDict,
    monitor_stats: JsonDict,
) -> List[str]:
    labels = set(alignment_items.keys())
    labels.update(assessment_items.keys())
    labels.update(unused_items.keys())
    labels.update(monitor_stats.keys())
    return sorted(labels)


def analyze_hint(hint: str) -> JsonDict:
    if hint in ("none", "empty_dict", ""):
        return {
            "sample_non_empty": False,
            "sample_empty": True,
            "field_integrity": "empty_payload",
            "hint_count": 0,
            "hint_kind": hint or "empty_hint",
        }
    match = re.fullmatch(r"(list|List|info|data)\[(\d+)\]", hint)
    if match:
        count = int(match.group(2))
        return {
            "sample_non_empty": count > 0,
            "sample_empty": count == 0,
            "field_integrity": "non_empty_payload" if count > 0 else "empty_payload",
            "hint_count": count,
            "hint_kind": match.group(1),
        }
    match = re.fullmatch(r"(list|List|info|data)\{n=(\d+)\}", hint)
    if match:
        count = int(match.group(2))
        return {
            "sample_non_empty": count > 0,
            "sample_empty": count == 0,
            "field_integrity": "non_empty_payload" if count > 0 else "empty_payload",
            "hint_count": count,
            "hint_kind": f"{match.group(1)}_dict",
        }
    match = re.fullmatch(r"dict\{n=(\d+)\}", hint)
    if match:
        count = int(match.group(1))
        if count == 0:
            return {
                "sample_non_empty": False,
                "sample_empty": True,
                "field_integrity": "empty_payload",
                "hint_count": count,
                "hint_kind": "dict_shell",
            }
        return {
            "sample_non_empty": None,
            "sample_empty": False,
            "field_integrity": "dict_shell_unknown_inner",
            "hint_count": count,
            "hint_kind": "dict_shell",
        }
    return {
        "sample_non_empty": None,
        "sample_empty": False,
        "field_integrity": "unknown",
        "hint_count": None,
        "hint_kind": "unknown",
    }


def is_empty_hint(hint: str) -> bool:
    return bool(analyze_hint(hint).get("sample_empty"))


def latest_sample_non_empty_from_hint(hint: str) -> Optional[bool]:
    value = analyze_hint(hint).get("sample_non_empty")
    if isinstance(value, bool):
        return value
    return None


def collect_monitor_sample_stats(path: Path) -> JsonDict:
    if not path.exists():
        return {}
    stats: JsonDict = {}
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            results = entry.get("results", {})
            if not isinstance(results, dict):
                continue
            ts_value = str(entry.get("ts", ""))
            for label, raw_result in results.items():
                if not isinstance(raw_result, dict):
                    continue
                item = stats.setdefault(
                    str(label),
                    {
                        "sample_count": 0,
                        "ok_sample_count": 0,
                        "business_known_sample_count": 0,
                        "business_non_empty_sample_count": 0,
                        "business_empty_sample_count": 0,
                        "dict_shell_unknown_inner_count": 0,
                        "latest_sample_ts": "",
                        "latest_sample_hint": "",
                        "latest_sample_ok": False,
                        "latest_sample_non_empty": None,
                        "latest_sample_field_integrity": "unknown",
                        "latest_sample_family": "unknown",
                        "latest_sample_transport": "unknown",
                        "latest_sample_ms": None,
                    },
                )
                item["sample_count"] = int(item["sample_count"]) + 1
                ok = bool(raw_result.get("ok", False))
                if ok:
                    item["ok_sample_count"] = int(item["ok_sample_count"]) + 1
                hint = str(raw_result.get("hint", "") or "")
                hint_info = analyze_hint(hint)
                sample_non_empty = hint_info.get("sample_non_empty")
                if sample_non_empty is True:
                    item["business_known_sample_count"] = int(item["business_known_sample_count"]) + 1
                    item["business_non_empty_sample_count"] = int(item["business_non_empty_sample_count"]) + 1
                elif sample_non_empty is False:
                    item["business_known_sample_count"] = int(item["business_known_sample_count"]) + 1
                    item["business_empty_sample_count"] = int(item["business_empty_sample_count"]) + 1
                elif hint_info.get("field_integrity") == "dict_shell_unknown_inner":
                    item["dict_shell_unknown_inner_count"] = int(item["dict_shell_unknown_inner_count"]) + 1
                item["latest_sample_ts"] = ts_value
                item["latest_sample_hint"] = hint
                item["latest_sample_ok"] = ok
                item["latest_sample_non_empty"] = sample_non_empty
                item["latest_sample_field_integrity"] = hint_info.get("field_integrity", "unknown")
                item["latest_sample_family"] = str(raw_result.get("family", "unknown") or "unknown")
                item["latest_sample_transport"] = str(raw_result.get("transport", "unknown") or "unknown")
                item["latest_sample_ms"] = raw_result.get("ms")

    for item in stats.values():
        known_count = int(item.get("business_known_sample_count", 0))
        non_empty_count = int(item.get("business_non_empty_sample_count", 0))
        if known_count > 0:
            item["sample_non_empty_rate"] = round(non_empty_count / known_count, 4)
        else:
            item["sample_non_empty_rate"] = None
    return stats


def empty_semantics_for(label: str, empty_semantics: JsonDict) -> JsonDict:
    items = empty_semantics.get("items", {})
    if isinstance(items, dict):
        item = items.get(label)
        if isinstance(item, dict):
            return dict(item)
    default_value = empty_semantics.get("default", {})
    if isinstance(default_value, dict):
        return dict(default_value)
    return {
        "empty_means": "unknown",
        "empty_permission_cap": "P1",
        "reason": "No empty semantics config found.",
    }


def infer_base_permission(item: JsonDict) -> str:
    label = str(item.get("label", ""))
    family = str(item.get("family", ""))
    transport = str(item.get("transport", ""))
    alignment_group = str(item.get("alignment_group", ""))
    assessment_layer = str(item.get("assessment_layer", ""))
    readiness = str(item.get("integration_readiness", ""))
    used_by_yoga = bool(item.get("used_by_yoga", False))

    if label.startswith("raw::") or transport == "http_raw":
        return "P0"
    if label.startswith("socket_") or transport == "socket" or family == "socket":
        return "P0"
    if assessment_layer == "blacklist" or alignment_group == "failed_but_not_used":
        return "P0"
    if readiness == "raw_ready":
        return "P0"
    if readiness == "wrapper_ready":
        return "P1"
    if family == "theme" or label.startswith("get_ths_"):
        return "P1"
    if alignment_group == "good_but_unused":
        return "P1"
    if assessment_layer == "graylist":
        return "P1"
    if alignment_group == "production_candidates" and used_by_yoga:
        return "P2"
    if assessment_layer == "stable_whitelist":
        return "P2"
    return "UNKNOWN"


def build_permission_item(
    item: JsonDict,
    signature_findings: Dict[str, str],
    monitor_stats: JsonDict,
    thresholds: JsonDict,
    empty_semantics: JsonDict,
    report_date: str,
    source_ts: str,
    generated_at: str,
) -> JsonDict:
    label = str(item.get("label", ""))
    sample_stats = monitor_stats.get(label, {})
    if not isinstance(sample_stats, dict):
        sample_stats = {}
    family = str(item.get("family", sample_stats.get("latest_sample_family", "unknown")) or "unknown")
    transport = str(item.get("transport", sample_stats.get("latest_sample_transport", "unknown")) or "unknown")
    hint = str(item.get("last_hint", item.get("hint", "")) or "")
    base_permission = infer_base_permission(item)
    permission = base_permission
    reasons: List[str] = [f"base_permission={base_permission}"]
    degraded = False
    degrade_reasons: List[str] = []
    signature_alignment = signature_findings.get(label, "direct")
    monitor_has_sample = bool(sample_stats.get("latest_sample_ts"))
    latest_sample_hint = str(sample_stats.get("latest_sample_hint", "") or hint)
    latest_sample_ts = str(sample_stats.get("latest_sample_ts", "") or source_ts)
    hint_info = analyze_hint(latest_sample_hint)
    latest_sample_non_empty = sample_stats.get("latest_sample_non_empty")
    if not isinstance(latest_sample_non_empty, bool):
        latest_sample_non_empty = latest_sample_non_empty_from_hint(latest_sample_hint)
    field_integrity = str(sample_stats.get("latest_sample_field_integrity", "") or hint_info.get("field_integrity", "unknown"))
    sample_non_empty_rate = sample_stats.get("sample_non_empty_rate")
    if not isinstance(sample_non_empty_rate, (int, float)):
        sample_non_empty_rate = None
    monitor_business_known_count = int(sample_stats.get("business_known_sample_count", 0) or 0)

    if label.startswith("raw::") or transport == "http_raw":
        permission = cap_permission(permission, str(thresholds.get("raw_unwrapped_max_permission", "P0")))
        reasons.append("raw_unwrapped_cap")
        degraded = True
        degrade_reasons.append("raw_unwrapped")

    if label.startswith("socket_") or transport == "socket" or family == "socket":
        permission = "P0"
        reasons.append("socket_currently_p0")
        degraded = True
        degrade_reasons.append("socket_not_trusted")

    if signature_alignment == "signature_mismatch":
        permission = cap_permission(permission, str(thresholds.get("signature_mismatch_max_permission", "P1")))
        reasons.append("signature_mismatch_cap")
        degraded = True
        degrade_reasons.append("signature_mismatch")
    elif signature_alignment == "version_drift_possible":
        permission = cap_permission(permission, str(thresholds.get("version_drift_max_permission", "P1")))
        reasons.append("version_drift_cap")
        degraded = True
        degrade_reasons.append("version_drift_possible")
    elif signature_alignment not in ("direct", "partially_aligned"):
        permission = cap_permission(permission, str(thresholds.get("unknown_max_permission", "P1")))
        reasons.append("unknown_signature_cap")
        degraded = True
        degrade_reasons.append("unknown_signature_alignment")

    empty_semantics_item = empty_semantics_for(label, empty_semantics)
    if is_empty_hint(latest_sample_hint):
        cap_value = str(empty_semantics_item.get("empty_permission_cap", "P1"))
        permission = cap_permission(permission, cap_value)
        reasons.append(f"empty_payload_cap={cap_value}")
        degraded = True
        degrade_reasons.append(f"empty_payload:{empty_semantics_item.get('empty_means', 'unknown')}")

    minimum_sample_non_empty_rate = float(
        thresholds.get("sample_non_empty_rate_min", thresholds.get("non_empty_rate_min", 0.7))
    )
    monitor_sample_min = int(thresholds.get("monitor_sample_min", 2))
    if monitor_business_known_count < monitor_sample_min:
        sample_non_empty_rate = None
        permission = cap_permission(permission, "P1")
        reasons.append("insufficient_monitor_known_samples")
        degraded = True
        degrade_reasons.append("insufficient_monitor_known_samples")
    if isinstance(sample_non_empty_rate, (int, float)) and sample_non_empty_rate < minimum_sample_non_empty_rate:
        permission = cap_permission(permission, "P1")
        reasons.append("sample_non_empty_rate_below_threshold")
        degraded = True
        degrade_reasons.append("sample_non_empty_rate_below_threshold")

    success_ratio = item.get("success_ratio")
    if isinstance(success_ratio, (int, float)) and success_ratio < minimum_sample_non_empty_rate:
        permission = cap_permission(permission, "P1")
        reasons.append("success_ratio_below_threshold")
        degraded = True
        degrade_reasons.append("success_ratio_below_threshold")

    avg_ms = item.get("avg_ms", sample_stats.get("latest_sample_ms"))
    warnings: List[str] = []
    if isinstance(avg_ms, (int, float)):
        avg_ms_warning_threshold = float(thresholds.get("avg_ms_warning_threshold", 3000))
        if float(avg_ms) >= avg_ms_warning_threshold:
            warnings.append("avg_ms_above_warning_threshold")
    avg_ms_p3_component_max = float(thresholds.get("avg_ms_p3_component_max", 3000))
    latency_allows_p3_component = not isinstance(avg_ms, (int, float)) or float(avg_ms) < avg_ms_p3_component_max
    if not latency_allows_p3_component:
        warnings.append("avg_ms_blocks_p3_component")

    if permission == "UNKNOWN":
        reasons.append("unknown_permission_treated_as_p1_or_lower")

    produced_at = latest_sample_ts or source_ts
    max_age_seconds = int(thresholds.get("intraday_stale_seconds", 300))
    produced_dt = parse_timestamp(produced_at)
    if produced_dt is not None:
        valid_until_dt = produced_dt.timestamp() + max_age_seconds
        valid_until = datetime.fromtimestamp(valid_until_dt).isoformat(timespec="seconds")
    else:
        valid_until = ""
    freshness_class = classify_freshness(produced_at, report_date, generated_at, max_age_seconds)
    p3_component_eligible = (
        permission == "P2"
        and not degraded
        and signature_alignment == "direct"
        and latest_sample_non_empty is True
        and isinstance(sample_non_empty_rate, (int, float))
        and sample_non_empty_rate >= minimum_sample_non_empty_rate
        and latency_allows_p3_component
        and freshness_class == "live"
    )

    return {
        "source": "kpl_track",
        "family": family,
        "capability": label,
        "transport": transport,
        "permission": permission,
        "base_permission": base_permission,
        "effective_action_ceiling": "P1" if permission == "UNKNOWN" else permission,
        "p3_component_eligible": p3_component_eligible,
        "permission_reason": ";".join(reasons),
        "signature_alignment": signature_alignment,
        "latest_sample_non_empty": latest_sample_non_empty,
        "latest_sample_non_empty_source": str(MONITOR_JSONL_PATH) if monitor_has_sample else "alignment_hint",
        "sample_non_empty_rate": sample_non_empty_rate,
        "sample_non_empty_rate_source": str(MONITOR_JSONL_PATH) if monitor_has_sample else "unavailable",
        "monitor_sample_count": sample_stats.get("sample_count", 0),
        "monitor_business_known_sample_count": monitor_business_known_count,
        "monitor_sample_min": monitor_sample_min,
        "monitor_dict_shell_unknown_inner_count": sample_stats.get("dict_shell_unknown_inner_count", 0),
        "field_integrity": field_integrity,
        "last_hint": hint,
        "latest_sample_hint": latest_sample_hint,
        "success_ratio": success_ratio,
        "avg_ms": avg_ms,
        "used_by_yoga": bool(item.get("used_by_yoga", False)),
        "monitor_only": bool(item.get("monitor_only", False)),
        "alignment_group": item.get("alignment_group", ""),
        "assessment_layer": item.get("assessment_layer", ""),
        "integration_readiness": item.get("integration_readiness", ""),
        "empty_semantics": empty_semantics_item,
        "produced_at": produced_at,
        "valid_until": valid_until,
        "freshness_class": freshness_class,
        "fallback_chain": [f"kpl_track:{label}"],
        "probe_status": "monitor_only" if item.get("monitor_only", False) else item.get("assessment_layer", item.get("alignment_group", "")),
        "degraded": degraded,
        "degrade_reason": ";".join(degrade_reasons) if degrade_reasons else None,
        "warnings": warnings,
    }


def permission_counts(items: List[JsonDict]) -> JsonDict:
    counts: JsonDict = {"P0": 0, "P1": 0, "P2": 0, "P3": 0, "UNKNOWN": 0}
    for item in items:
        permission = normalize_permission(str(item.get("permission", "UNKNOWN")))
        counts[permission] = int(counts.get(permission, 0)) + 1
    return counts


def summarize_windows(items: List[JsonDict], thresholds: JsonDict) -> List[JsonDict]:
    windows = thresholds.get("windows", [])
    if not isinstance(windows, list):
        return []
    result: List[JsonDict] = []
    for raw_window in windows:
        if not isinstance(raw_window, dict):
            continue
        families = raw_window.get("families", [])
        if not isinstance(families, list):
            families = []
        family_set = {str(family) for family in families}
        relevant = [item for item in items if str(item.get("family", "")) in family_set]
        p2_items = [item for item in relevant if item.get("permission") == "P2"]
        degraded_items = [item for item in relevant if item.get("degraded")]
        p1_or_below = [item for item in relevant if item.get("permission") != "P2"]
        result.append(
            {
                "name": raw_window.get("name", ""),
                "start": raw_window.get("start", ""),
                "end": raw_window.get("end", ""),
                "families": sorted(family_set),
                "relevant_count": len(relevant),
                "p2_count": len(p2_items),
                "p1_or_below_count": len(p1_or_below),
                "degraded_count": len(degraded_items),
                "p2_labels": [str(item.get("capability", "")) for item in p2_items],
                "degraded_labels": [str(item.get("capability", "")) for item in degraded_items],
            }
        )
    return result


def build_report(report_date: str) -> JsonDict:
    alignment = read_json(ALIGNMENT_PATH)
    assessment = read_json(ASSESSMENT_PATH)
    unused_probe = read_json(UNUSED_PROBE_PATH)
    corpus_assessment = read_json(CORPUS_ASSESSMENT_PATH)
    thresholds = read_json(THRESHOLDS_PATH)
    empty_semantics = read_json(EMPTY_SEMANTICS_PATH)
    monitor_stats = collect_monitor_sample_stats(MONITOR_JSONL_PATH)

    alignment_items = collect_alignment_items(alignment)
    assessment_items = collect_assessment_items(assessment)
    unused_items = collect_unused_probe_items(unused_probe)
    signature_findings = collect_signature_findings(corpus_assessment)
    labels = collect_labels(alignment_items, assessment_items, unused_items, monitor_stats)
    source_ts = str(alignment.get("ts", "")) or path_mtime_iso(ALIGNMENT_PATH)
    generated_at = now_iso()

    permissions: List[JsonDict] = []
    for label in labels:
        merged_item = merge_capability(label, alignment_items, assessment_items, unused_items)
        permission_item = build_permission_item(
            merged_item,
            signature_findings,
            monitor_stats,
            thresholds,
            empty_semantics,
            report_date,
            source_ts,
            generated_at,
        )
        permissions.append(permission_item)

    counts = permission_counts(permissions)
    p3_component_eligible = [item for item in permissions if item.get("p3_component_eligible")]
    degraded = [item for item in permissions if item.get("degraded")]
    signature_capped = [
        item for item in permissions
        if item.get("signature_alignment") in ("signature_mismatch", "version_drift_possible")
    ]
    empty_capped = [
        item for item in permissions
        if "empty_payload" in str(item.get("degrade_reason", ""))
    ]
    socket_p0 = [
        item for item in permissions
        if item.get("transport") == "socket" or str(item.get("capability", "")).startswith("socket_")
    ]
    raw_p0 = [
        item for item in permissions
        if item.get("transport") == "http_raw" or str(item.get("capability", "")).startswith("raw::")
    ]
    monitor_only = [
        item for item in permissions
        if item.get("monitor_only")
    ]

    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "report_date": report_date,
        "mode": "read_only",
        "source_files": {
            "alignment": str(ALIGNMENT_PATH),
            "assessment": str(ASSESSMENT_PATH),
            "unused_probe": str(UNUSED_PROBE_PATH),
            "corpus_assessment": str(CORPUS_ASSESSMENT_PATH),
            "thresholds": str(THRESHOLDS_PATH),
            "empty_semantics": str(EMPTY_SEMANTICS_PATH),
            "monitor_jsonl": str(MONITOR_JSONL_PATH),
        },
        "summary": {
            "total_capabilities": len(permissions),
            "permission_counts": counts,
            "p3_permission_count": 0,
            "p3_component_eligible_count": len(p3_component_eligible),
            "degraded_count": len(degraded),
            "socket_p0_count": len(socket_p0),
            "raw_p0_count": len(raw_p0),
            "monitor_only_count": len(monitor_only),
            "monitor_only_capabilities": [str(item.get("capability", "")) for item in monitor_only],
            "signature_capped_count": len(signature_capped),
            "empty_capped_count": len(empty_capped),
            "unknown_or_below_p1_count": counts["P0"] + counts["P1"] + counts["UNKNOWN"],
            "p3_policy": {
                "min_p2_items": thresholds.get("p3_min_p2_items"),
                "unknown_p0_p1_count_toward_p3": false_value(),
                "single_capability_can_create_p3": false_value(),
            },
        },
        "window_summary": summarize_windows(permissions, thresholds),
        "permissions": permissions,
    }


def false_value() -> bool:
    return False


def run_status(report_date: str) -> int:
    report = build_report(report_date)
    output_path = TRACK_PATH / f"kpl_permission_report_{report_date}.json"
    write_json(output_path, report)
    payload = {
        "output_path": str(output_path),
        "summary": report["summary"],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def main(argv: List[str]) -> int:
    command, report_date = parse_args(argv)
    if command == "status":
        return run_status(report_date)
    raise ValueError(f"unsupported command: {command}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
