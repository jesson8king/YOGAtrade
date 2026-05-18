#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only KPL catalog adapter for the YOGA data port.

This adapter does not call providers. It reads local deep-review and alignment
artifacts, then produces two views:

1. method_layers: current wrapper/consumer reality
2. interface_layers: full 98-interface deep-review inventory for catalog truth
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import log, safe_json_save
from yoga_data_port_registry import get_port_capability_by_family, list_port_capabilities


MODULE = "KPLCatalogPort"
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"

CORE_METHOD_LAYERS: tuple[str, ...] = ("core", "enhancement", "monitor_only")
INTERFACE_LAYERS: tuple[str, ...] = (
    "core",
    "enhancement",
    "supporting",
    "evidence_intraday",
    "evidence_postclose",
    "external",
)

KNOWN_FAMILIES: set[str] = {
    family
    for capability in list_port_capabilities()
    for family in capability.atomic_families
}
KNOWN_FAMILIES.add("socket")

FAMILY_PURPOSES: dict[str, str] = {
    "emotion": "Measure market temperature, break-rate pressure, and sentiment drift.",
    "sector_strength": "Track leading sectors, intraday strength, and board-level continuation.",
    "theme": "Resolve concept ownership, theme heat, and stock-to-theme attribution.",
    "market_macro": "Provide market-wide context such as indices, volume, and northbound flow.",
    "auction": "Describe opening-auction strength, board auction structure, and early directional bias.",
    "stock_l2": "Describe stock-level microstructure, order-book pressure, and flow behavior.",
    "radar_limit": "Describe limit-up ecology, anomaly radar, and intraday break/fail risk.",
    "dragon_tiger": "Describe dragon-tiger heat and ranking-based follow-through evidence.",
    "intraday_main_flow": "Describe realtime main-flow, radar, retreat, and intraday pressure evidence.",
    "market_breadth": "Describe rise/fall breadth, new-high expansion, and market-capacity width.",
    "postclose_attribution": "Describe true post-close attribution and replay-only market interpretation.",
    "external_context": "Describe third-party context used only for cross-checks and AI-side confirmation.",
    "other": "Supplementary or pending-classification KPL data that must stay quarantined.",
    "socket": "Deprecated transport path kept only for audit visibility.",
}

LAYER_PURPOSES: dict[str, str] = {
    "core": "Already in YOGA production consumption path and suitable as core data-port inventory.",
    "enhancement": "Stable and wrapper-ready, but not yet consumed by YOGA production paths.",
    "supporting": "Deeper L2, auction, or ranking evidence that can strengthen analysis but should not stand alone.",
    "evidence_intraday": "Intraday evidence for explanation and attribution, not a standalone decision input.",
    "evidence_postclose": "Post-close attribution and replay evidence. Never use as live decision input.",
    "external": "Third-party contextual signals used only for cross-checks and AI-side confirmation.",
    "monitor_only": "Known unavailable or deprecated path. Keep only for audit visibility.",
}

ENHANCEMENT_FAMILY_OVERRIDES: dict[str, str] = {
    "raw::DiskReview::HisHomeDingPan": "emotion",
    "get_all_sector_interval": "sector_strength",
    "get_sector_pankou": "sector_strength",
    "get_auction_history": "auction",
    "get_sector_stock_auction": "auction",
    "raw::DaBanList::HomeDingPan": "radar_limit",
    "raw::GetBKJJBL::StockBidYiDong": "auction",
    "raw::GetBKJJ_W36::StockBidYiDong": "auction",
    "get_new_high_curve": "market_breadth",
}

ENHANCEMENT_NEXT_CAPABILITY: dict[str, str] = {
    "raw::DiskReview::HisHomeDingPan": "unclassified_quarantine",
    "get_all_sector_interval": "sector_strength_now",
    "get_sector_pankou": "sector_strength_now",
    "get_auction_history": "unclassified_quarantine",
    "get_sector_stock_auction": "auction_snapshot_now",
    "raw::DaBanList::HomeDingPan": "limitup_ecology_now",
    "raw::GetBKJJBL::StockBidYiDong": "auction_snapshot_now",
    "raw::GetBKJJ_W36::StockBidYiDong": "auction_snapshot_now",
    "get_new_high_curve": "unclassified_quarantine",
}

EXTERNAL_HEAT_RANK_NAMES: set[str] = {
    "同花顺热榜1h",
    "同花顺热榜1d",
    "淘股吧人气榜",
    "东方财富涨幅榜",
}
EXTERNAL_LIMIT_POOL_NAMES: set[str] = {
    "选股宝曾跌停",
    "同花顺跌停池",
}
INTRADAY_MAIN_FLOW_NAMES: set[str] = {
    "主力净额",
    "主力数据监控",
    "盘中雷达实时",
    "大幅回撤实时",
    "各种主力金额实时",
    "百日新高按个股实时",
    "新高列表实时",
}
MARKET_BREADTH_NAMES: set[str] = {
    "上涨下跌数",
    "涨跌统计实时",
}
HISTORICAL_TEMPORAL_SCOPES: set[str] = {"history", "historical"}


class MethodCatalogEntry(TypedDict):
    label: str
    layer: str
    family: str
    capability_id: str
    domain: str
    transport: str
    used_by_yoga: bool
    consumer_count: int
    purpose: str
    source_hint: str
    readiness: str
    next_capability: str
    why_in_port: str


class InterfaceCatalogEntry(TypedDict):
    label: str
    layer: str
    lane: str
    category: str
    family: str
    capability_id: str
    domain: str
    transport: str
    controller: str
    action: str
    temporal_scope: str
    purpose: str
    ai_only: bool
    subclass: str
    why_in_port: str


class CatalogReport(TypedDict):
    schema_version: int
    generated_at: str
    report_date: str
    evidence_only: bool
    production_behavior_changed: bool
    promotion_use_allowed: bool
    source_files: dict[str, str]
    summary: dict[str, Any]
    method_layers: dict[str, list[MethodCatalogEntry]]
    interface_layers: dict[str, list[InterfaceCatalogEntry]]
    capability_matrix: dict[str, dict[str, Any]]
    recommended_ingest_order: list[str]
    outputs: dict[str, str]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only KPL catalog evidence for the data port.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Report date in YYYYMMDD. Defaults to Beijing today.")
    return parser.parse_args(argv)


def beijing_today() -> str:
    timezone = dt.timezone(dt.timedelta(hours=8))
    return dt.datetime.now(timezone).strftime("%Y%m%d")


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"required KPL catalog input is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object at {path}")
    return payload


def deep_review_path(report_date: str) -> Path:
    return TRACK_PATH / f"kpl_interface_deep_review_{report_date}.json"


def alignment_path() -> Path:
    return TRACK_PATH / "kpl_consumer_alignment_latest.json"


def unused_probe_path() -> Path:
    return TRACK_PATH / "kpl_unused_interface_probe_latest.json"


def latest_inventory_path() -> Path:
    return TRACK_PATH / "kpl_interface_inventory_latest.json"


def ensure_known_family(family: str) -> str:
    if family not in KNOWN_FAMILIES:
        raise ValueError(f"unknown KPL catalog family: {family}")
    return family


def capability_for_family(family: str) -> tuple[str, str]:
    ensured_family = ensure_known_family(family)
    if ensured_family == "socket":
        return "unclassified_quarantine", "quarantine"
    capability = get_port_capability_by_family(ensured_family)
    return capability.capability_id, capability.domain


def build_method_entry(
    label: str,
    layer: str,
    family: str,
    transport: str,
    used_by_yoga: bool,
    consumer_count: int,
    source_hint: str,
    readiness: str,
    next_capability: str,
) -> MethodCatalogEntry:
    capability_id, domain = capability_for_family(family)
    return {
        "label": label,
        "layer": layer,
        "family": family,
        "capability_id": capability_id,
        "domain": domain,
        "transport": transport,
        "used_by_yoga": used_by_yoga,
        "consumer_count": consumer_count,
        "purpose": FAMILY_PURPOSES[family],
        "source_hint": source_hint,
        "readiness": readiness,
        "next_capability": next_capability,
        "why_in_port": LAYER_PURPOSES[layer],
    }


def build_interface_entry(
    label: str,
    layer: str,
    lane: str,
    category: str,
    family: str,
    controller: str,
    action: str,
    temporal_scope: str,
    ai_only: bool,
    subclass: str,
) -> InterfaceCatalogEntry:
    capability_id, domain = capability_for_family(family)
    return {
        "label": label,
        "layer": layer,
        "lane": lane,
        "category": category,
        "family": family,
        "capability_id": capability_id,
        "domain": domain,
        "transport": "http_wrapper",
        "controller": controller,
        "action": action,
        "temporal_scope": temporal_scope,
        "purpose": FAMILY_PURPOSES[family],
        "ai_only": ai_only,
        "subclass": subclass,
        "why_in_port": LAYER_PURPOSES[layer],
    }


def add_method_layers(
    method_layers: dict[str, list[MethodCatalogEntry]],
    alignment: dict[str, Any],
    unused_probe: dict[str, Any],
) -> None:
    readiness_map: dict[str, str] = {}
    for item in unused_probe.get("results", []):
        if isinstance(item, dict):
            readiness_map[str(item.get("label", ""))] = str(item.get("integration_readiness", "unknown"))
    for item in alignment.get("production_candidates", []):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        family = ensure_known_family(str(item.get("family", "other")))
        method_layers["core"].append(
            build_method_entry(
                label,
                "core",
                family,
                str(item.get("transport", "")),
                True,
                int(item.get("call_count", 0)),
                ",".join(str(part) for part in item.get("call_files", [])[:5]),
                f"success_ratio={item.get('success_ratio', 0)}",
                get_port_capability_by_family(family).capability_id,
            )
        )
    for item in alignment.get("good_but_unused", []):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        family = ensure_known_family(ENHANCEMENT_FAMILY_OVERRIDES.get(label, str(item.get("family", "other"))))
        method_layers["enhancement"].append(
            build_method_entry(
                label,
                "enhancement",
                family,
                str(item.get("transport", "")),
                False,
                0,
                str(item.get("last_hint", "")),
                readiness_map.get(label, "stable_unused"),
                ENHANCEMENT_NEXT_CAPABILITY.get(label, get_port_capability_by_family(family).capability_id),
            )
        )
    for item in alignment.get("failed_but_not_used", []):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        family = ensure_known_family(str(item.get("family", "other")))
        method_layers["monitor_only"].append(
            build_method_entry(
                label,
                "monitor_only",
                family,
                str(item.get("transport", "")),
                False,
                0,
                str(item.get("last_hint", "")),
                f"success_ratio={item.get('success_ratio', 0)}",
                get_port_capability_by_family(family).capability_id,
            )
        )


def classify_external_subclass(label: str) -> str:
    if label in EXTERNAL_HEAT_RANK_NAMES:
        return "heat_rank"
    if label in EXTERNAL_LIMIT_POOL_NAMES:
        return "limit_pool_xref"
    return "misc_external"


def family_for_supporting_signal(label: str, category: str) -> str:
    if category == "ranking_heat":
        return "dragon_tiger"
    if "竞价" in label:
        return "auction"
    return "stock_l2"


def family_for_core_interface(label: str, category: str, action: str) -> str:
    if category == "market_emotion":
        return "emotion"
    if category == "auction":
        return "auction"
    if category == "limitup_ecology":
        return "radar_limit"
    if category == "ranking_heat":
        return "dragon_tiger"
    if category == "l2_microstructure":
        return "stock_l2"
    if category == "sector_theme":
        if action in {"RealRankingInfo", "SonPlate_Info"}:
            return "sector_strength"
        return "theme"
    if category == "misc_market_data":
        return "market_macro"
    return "other"


def family_for_postclose_interface(label: str) -> str:
    if label in INTRADAY_MAIN_FLOW_NAMES:
        return "intraday_main_flow"
    if label in MARKET_BREADTH_NAMES:
        return "market_breadth"
    return "postclose_attribution"


def subclass_for_postclose_interface(label: str) -> str:
    if label in INTRADAY_MAIN_FLOW_NAMES:
        return "intraday_main_flow"
    if label in MARKET_BREADTH_NAMES:
        return "market_breadth"
    return "postclose_attribution"


def layer_for_core_interface(label: str) -> str:
    if label in {"历史竞价", "综合强度历史", "板块竞价个股实时", "百日新高曲线"}:
        return "enhancement"
    return "core"


def add_interface_layers(interface_layers: dict[str, list[InterfaceCatalogEntry]], review: dict[str, Any]) -> None:
    interfaces = review.get("interfaces", [])
    if not isinstance(interfaces, list):
        return
    for item in interfaces:
        if not isinstance(item, dict):
            continue
        label = str(item.get("name", ""))
        lane = str(item.get("lane", ""))
        category = str(item.get("category", ""))
        controller = str(item.get("controller", ""))
        action = str(item.get("action", ""))
        temporal_scope = str(item.get("temporal_scope", ""))
        if lane == "supporting_signal":
            family = family_for_supporting_signal(label, category)
            interface_layers["supporting"].append(
                build_interface_entry(
                    label,
                    "supporting",
                    lane,
                    category,
                    family,
                    controller,
                    action,
                    temporal_scope,
                    False,
                    category,
                )
            )
            continue
        if lane == "external_context":
            interface_layers["external"].append(
                build_interface_entry(
                    label,
                    "external",
                    lane,
                    category,
                    "external_context",
                    controller,
                    action,
                    temporal_scope,
                    True,
                    classify_external_subclass(label),
                )
            )
            continue
        if lane == "postclose_attribution":
            is_historical = temporal_scope in HISTORICAL_TEMPORAL_SCOPES
            family = "postclose_attribution" if is_historical else family_for_postclose_interface(label)
            layer = "evidence_postclose" if (is_historical or family == "postclose_attribution") else "evidence_intraday"
            subclass = "postclose_attribution_historical" if is_historical else subclass_for_postclose_interface(label)
            interface_layers[layer].append(
                build_interface_entry(
                    label,
                    layer,
                    lane,
                    category,
                    family,
                    controller,
                    action,
                    temporal_scope,
                    family == "postclose_attribution",
                    subclass,
                )
            )
            continue
        if lane == "core_data_port":
            layer = layer_for_core_interface(label)
            family = family_for_core_interface(label, category, action)
            target_layer = "enhancement" if layer == "enhancement" else "core"
            interface_layers[target_layer].append(
                build_interface_entry(
                    label,
                    target_layer,
                    lane,
                    category,
                    family,
                    controller,
                    action,
                    temporal_scope,
                    False,
                    category,
                )
            )
            continue
        raise ValueError(f"unexpected KPL interface lane: {lane}")


def sort_method_entries(entries: list[MethodCatalogEntry]) -> list[MethodCatalogEntry]:
    return sorted(entries, key=lambda item: (item["capability_id"], item["label"]))


def sort_interface_entries(entries: list[InterfaceCatalogEntry]) -> list[InterfaceCatalogEntry]:
    return sorted(entries, key=lambda item: (item["capability_id"], item["label"]))


def build_capability_matrix(
    method_layers: dict[str, list[MethodCatalogEntry]],
    interface_layers: dict[str, list[InterfaceCatalogEntry]],
) -> dict[str, dict[str, Any]]:
    matrix: dict[str, dict[str, Any]] = {}
    for layer_name, items in method_layers.items():
        for item in items:
            bucket = matrix.setdefault(
                item["capability_id"],
                {
                    "domain": item["domain"],
                    "method_layers": {name: [] for name in CORE_METHOD_LAYERS},
                    "interface_layers": {name: [] for name in INTERFACE_LAYERS},
                    "families": [],
                },
            )
            bucket["method_layers"][layer_name].append(item["label"])
            if item["family"] not in bucket["families"]:
                bucket["families"].append(item["family"])
    for layer_name, items in interface_layers.items():
        for item in items:
            bucket = matrix.setdefault(
                item["capability_id"],
                {
                    "domain": item["domain"],
                    "method_layers": {name: [] for name in CORE_METHOD_LAYERS},
                    "interface_layers": {name: [] for name in INTERFACE_LAYERS},
                    "families": [],
                },
            )
            bucket["interface_layers"][layer_name].append(item["label"])
            if item["family"] not in bucket["families"]:
                bucket["families"].append(item["family"])
    return matrix


def list_duplicate_labels(interface_layers: dict[str, list[InterfaceCatalogEntry]]) -> list[str]:
    seen: dict[str, str] = {}
    duplicates: set[str] = set()
    for layer_name, items in interface_layers.items():
        for item in items:
            label = item["label"]
            previous = seen.get(label)
            if previous is not None and previous != layer_name:
                duplicates.add(label)
            seen[label] = layer_name
    return sorted(duplicates)


def validate_enhancement_families(method_layers: dict[str, list[MethodCatalogEntry]]) -> bool:
    for item in method_layers["enhancement"]:
        expected = ENHANCEMENT_FAMILY_OVERRIDES.get(item["label"])
        if expected is None:
            return False
        if item["family"] != expected:
            return False
    return True


def consumer_count_distribution(method_layers: dict[str, list[MethodCatalogEntry]]) -> dict[str, int]:
    distribution: dict[str, int] = {"one_consumer": 0, "two_or_three_consumers": 0, "four_plus_consumers": 0}
    for item in method_layers["core"]:
        count = int(item["consumer_count"])
        if count <= 1:
            distribution["one_consumer"] += 1
        elif count <= 3:
            distribution["two_or_three_consumers"] += 1
        else:
            distribution["four_plus_consumers"] += 1
    return distribution


def interface_total(interface_layers: dict[str, list[InterfaceCatalogEntry]]) -> int:
    return sum(len(items) for items in interface_layers.values())


def build_summary(
    method_layers: dict[str, list[MethodCatalogEntry]],
    interface_layers: dict[str, list[InterfaceCatalogEntry]],
    inventory: dict[str, Any],
    review: dict[str, Any],
) -> dict[str, Any]:
    deep_review_total = int(review.get("interface_total", 0))
    interface_count = interface_total(interface_layers)
    duplicates = list_duplicate_labels(interface_layers)
    external_ai_only = all(item["ai_only"] for item in interface_layers["external"])
    postclose_capability_ids = {"intraday_main_flow_now", "market_breadth_now", "postclose_attribution_context"}
    postclose_seen: set[str] = set()
    for layer in ("evidence_intraday", "evidence_postclose"):
        for item in interface_layers[layer]:
            if item["capability_id"] in postclose_capability_ids:
                postclose_seen.add(item["capability_id"])
    postclose_split_done = postclose_seen == postclose_capability_ids
    return {
        "method_core_count": len(method_layers["core"]),
        "method_enhancement_count": len(method_layers["enhancement"]),
        "method_monitor_only_count": len(method_layers["monitor_only"]),
        "supporting_count": len(interface_layers["supporting"]),
        "interface_enhancement_count": len(interface_layers["enhancement"]),
        "interface_core_count": len(interface_layers["core"]),
        "evidence_intraday_count": len(interface_layers["evidence_intraday"]),
        "evidence_postclose_count": len(interface_layers["evidence_postclose"]),
        "external_count": len(interface_layers["external"]),
        "interface_total": interface_count,
        "deep_review_total": deep_review_total,
        "catalog_total_matches_deep_review": interface_count == deep_review_total,
        "no_label_in_two_layers": not duplicates,
        "duplicate_labels": duplicates,
        "enhancement_family_calibrated": validate_enhancement_families(method_layers),
        "postclose_subcapability_split_done": postclose_split_done,
        "postclose_capability_coverage": sorted(postclose_seen),
        "external_ai_prompt_only_flag": external_ai_only,
        "core_consumer_count_distribution": consumer_count_distribution(method_layers),
        "covered_endpoint_count": int(inventory.get("summary", {}).get("covered_endpoint_count", 0)),
        "unique_endpoint_count": int(inventory.get("summary", {}).get("unique_endpoint_count", 0)),
        "used_method_count": int(inventory.get("summary", {}).get("used_method_count", 0)),
        "unused_method_count": int(inventory.get("summary", {}).get("unused_method_count", 0)),
        "catalog_contract_ok": (
            interface_count == deep_review_total
            and not duplicates
            and validate_enhancement_families(method_layers)
            and postclose_split_done
            and external_ai_only
        ),
        "data_port_goal": "catalog_first_then_ingest",
    }


def build_markdown(report: CatalogReport) -> str:
    summary = report["summary"]
    lines = [
        f"# KPL数据港目录层接入报告 {report['report_date']}",
        "",
        "## 结论",
        f"- method_core=`{summary['method_core_count']}` enhancement=`{summary['method_enhancement_count']}` monitor_only=`{summary['method_monitor_only_count']}`",
        f"- interface_core=`{summary['interface_core_count']}` interface_enhancement=`{summary['interface_enhancement_count']}` supporting=`{summary['supporting_count']}` evidence_intraday=`{summary['evidence_intraday_count']}` evidence_postclose=`{summary['evidence_postclose_count']}` external=`{summary['external_count']}`",
        f"- interface_total=`{summary['interface_total']}` deep_review_total=`{summary['deep_review_total']}` matches=`{summary['catalog_total_matches_deep_review']}`",
        f"- catalog_contract_ok=`{summary['catalog_contract_ok']}`",
        "",
        "## 推荐接入顺序",
    ]
    for item in report["recommended_ingest_order"]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## 方法层")
    for layer_name in CORE_METHOD_LAYERS:
        lines.append(f"### {layer_name}")
        for item in report["method_layers"][layer_name]:
            lines.append(
                f"- {item['label']} | {item['capability_id']} | family={item['family']} | consumer_count={item['consumer_count']} | next={item['next_capability']}"
            )
        lines.append("")
    lines.append("## 接口层")
    for layer_name in INTERFACE_LAYERS:
        lines.append(f"### {layer_name}")
        for item in report["interface_layers"][layer_name]:
            lines.append(
                f"- {item['label']} | {item['capability_id']} | family={item['family']} | subclass={item['subclass']} | ai_only={item['ai_only']}"
            )
        lines.append("")
    return "\n".join(lines)


def build_report(report_date: str) -> CatalogReport:
    review = read_json(deep_review_path(report_date))
    alignment = read_json(alignment_path())
    unused_probe = read_json(unused_probe_path())
    inventory = read_json(latest_inventory_path())

    method_layers: dict[str, list[MethodCatalogEntry]] = {name: [] for name in CORE_METHOD_LAYERS}
    interface_layers: dict[str, list[InterfaceCatalogEntry]] = {name: [] for name in INTERFACE_LAYERS}
    add_method_layers(method_layers, alignment, unused_probe)
    add_interface_layers(interface_layers, review)
    for key in method_layers:
        method_layers[key] = sort_method_entries(method_layers[key])
    for key in interface_layers:
        interface_layers[key] = sort_interface_entries(interface_layers[key])

    report: CatalogReport = {
        "schema_version": 2,
        "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds"),
        "report_date": report_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "source_files": {
            "deep_review": str(deep_review_path(report_date)),
            "alignment": str(alignment_path()),
            "unused_probe": str(unused_probe_path()),
            "inventory": str(latest_inventory_path()),
        },
        "summary": build_summary(method_layers, interface_layers, inventory, review),
        "method_layers": method_layers,
        "interface_layers": interface_layers,
        "capability_matrix": build_capability_matrix(method_layers, interface_layers),
        "recommended_ingest_order": [
            "get_sector_pankou",
            "get_all_sector_interval",
            "get_auction_history",
            "get_sector_stock_auction",
            "get_new_high_curve",
        ],
        "outputs": {
            "json": str(TRACK_PATH / f"kpl_data_port_catalog_{report_date}.json"),
            "markdown": str(OUTPUT_PATH / f"kpl_data_port_catalog_{report_date}.md"),
        },
    }
    return report


def save_report(report: CatalogReport) -> tuple[str, str]:
    json_path = report["outputs"]["json"]
    markdown_path = report["outputs"]["markdown"]
    ok = safe_json_save(json_path, report, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save KPL catalog report: {json_path}")
    markdown_target = Path(markdown_path)
    markdown_target.parent.mkdir(parents=True, exist_ok=True)
    markdown_tmp = markdown_target.with_suffix(markdown_target.suffix + ".tmp")
    markdown_tmp.write_text(build_markdown(report), encoding="utf-8")
    markdown_tmp.replace(markdown_target)
    return json_path, markdown_path


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    report_date = str(args.date) if args.date else beijing_today()
    report = build_report(report_date)
    json_path, markdown_path = save_report(report)
    summary = report["summary"]
    log(
        "KPL data-port catalog saved "
        f"json={json_path} markdown={markdown_path} "
        f"interface_total={summary['interface_total']} "
        f"catalog_contract_ok={summary['catalog_contract_ok']}",
        module=MODULE,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
