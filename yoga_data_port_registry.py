#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Static Phase 0 YOGA data port registry.

The registry maps KPL permission-report families into data-port domains. It is
contract-only and does not read providers.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from yoga_data_port_types import PortCapabilitySpec, validate_port_capability_spec


P3_COMPONENT_CONDITIONS: Tuple[str, ...] = (
    "permission == P2",
    "latest_sample_non_empty == true",
    "sample_non_empty_rate >= 0.7",
    "field_integrity not empty_or_unknown",
    "freshness_class == live",
    "signature_alignment not in signature_mismatch_or_version_drift_possible",
    "degraded == false",
    "transport != http_raw",
    "source != kpl_socket_shadow",
)

PENDING_CLASSIFICATION_CAPABILITIES: Tuple[str, ...] = (
    "get_comprehensive_strength",
    "get_l2_big_orders",
    "get_lianban_distribution",
    "get_limitup_performance",
    "get_money_effect",
    "get_zhangfu_detail",
)

DATA_PORT_CAPABILITIES: Tuple[PortCapabilitySpec, ...] = (
    PortCapabilitySpec(
        capability_id="market_emotion_now",
        serve_api="get_market_emotion_now",
        domain="emotion",
        source_family="kpl_http",
        max_reachable_permission="P3_COMPONENT_CANDIDATE",
        atomic_families=("emotion",),
        reconcile_rule="majority_direction",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=P3_COMPONENT_CONDITIONS,
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="sector_strength_now",
        serve_api="get_sector_strength_now",
        domain="sector",
        source_family="kpl_http",
        max_reachable_permission="P3_COMPONENT_CANDIDATE",
        atomic_families=("sector_strength",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen"),
        p3_component_conditions=P3_COMPONENT_CONDITIONS,
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="theme_heat_now",
        serve_api="get_theme_heat_now",
        domain="theme",
        source_family="kpl_http_ths_sidecar",
        max_reachable_permission="P2",
        atomic_families=("theme",),
        reconcile_rule="primary_source_wins",
        window_eligibility=("morning_confirmation", "afternoon_reopen"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="market_macro_now",
        serve_api="get_market_macro_now",
        domain="market_macro",
        source_family="kpl_http",
        max_reachable_permission="P2",
        atomic_families=("market_macro",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("afternoon_reopen", "late_risk"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="auction_snapshot_now",
        serve_api="get_auction_snapshot_now",
        domain="auction",
        source_family="kpl_http",
        max_reachable_permission="P3_COMPONENT_CANDIDATE",
        atomic_families=("auction",),
        reconcile_rule="field_intersection_strict",
        window_eligibility=("auction_open", "morning_confirmation"),
        p3_component_conditions=P3_COMPONENT_CONDITIONS,
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="stock_microstructure_now",
        serve_api="get_stock_microstructure_now",
        domain="stock_microstructure",
        source_family="kpl_http",
        max_reachable_permission="P3_COMPONENT_CANDIDATE",
        atomic_families=("stock_l2",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=P3_COMPONENT_CONDITIONS,
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="limitup_ecology_now",
        serve_api="get_limitup_ecology_now",
        domain="limitup_ecology",
        source_family="kpl_http",
        max_reachable_permission="P3_COMPONENT_CANDIDATE",
        atomic_families=("radar_limit",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=P3_COMPONENT_CONDITIONS,
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="dragon_tiger_snapshot_now",
        serve_api="get_dragon_tiger_snapshot_now",
        domain="dragon_tiger",
        source_family="kpl_http",
        max_reachable_permission="P2",
        atomic_families=("dragon_tiger",),
        reconcile_rule="latest_valid_snapshot",
        window_eligibility=("late_risk",),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="intraday_main_flow_now",
        serve_api="get_intraday_main_flow_now",
        domain="intraday_main_flow",
        source_family="kpl_http_track",
        max_reachable_permission="P2",
        atomic_families=("intraday_main_flow",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="market_breadth_now",
        serve_api="get_market_breadth_now",
        domain="market_breadth",
        source_family="kpl_http_track",
        max_reachable_permission="P2",
        atomic_families=("market_breadth",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk", "post_close"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="postclose_attribution_context",
        serve_api="get_postclose_attribution_context",
        domain="postclose_attribution",
        source_family="kpl_http_track",
        max_reachable_permission="P2_POST_CLOSE_ONLY",
        atomic_families=("postclose_attribution",),
        reconcile_rule="latest_valid_snapshot",
        window_eligibility=("post_close", "replay"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="external_context_now",
        serve_api="get_external_context_now",
        domain="external_context",
        source_family="kpl_http_external",
        max_reachable_permission="P2",
        atomic_families=("external_context",),
        reconcile_rule="field_union_with_conflict_reason",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=(),
        ai_prompt_allowed=True,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="minute_price_volume_now",
        serve_api="get_minute_price_volume_now",
        domain="price_volume",
        source_family="tushare_rt_min",
        max_reachable_permission="P2",
        atomic_families=("minute_price_volume",),
        reconcile_rule="latest_valid_snapshot",
        window_eligibility=("morning_confirmation", "afternoon_reopen", "late_risk"),
        p3_component_conditions=(),
        ai_prompt_allowed=False,
        production_action_allowed=False,
    ),
    PortCapabilitySpec(
        capability_id="truth_t1_reconcile",
        serve_api="get_truth_t1_reconcile",
        domain="truth_t1",
        source_family="tushare_t1_track",
        max_reachable_permission="P2_POST_CLOSE_ONLY",
        atomic_families=("truth_t1",),
        reconcile_rule="latest_valid_snapshot",
        window_eligibility=("post_close",),
        p3_component_conditions=(),
        ai_prompt_allowed=False,
        production_action_allowed=False,
        capability_kind="infra_capability",
    ),
    PortCapabilitySpec(
        capability_id="history_corpus",
        serve_api="get_history_corpus",
        domain="history_corpus",
        source_family="tushare_history_cache",
        max_reachable_permission="REPLAY_TRAINING_ONLY",
        atomic_families=("history_corpus",),
        reconcile_rule="latest_valid_snapshot",
        window_eligibility=("replay", "training"),
        p3_component_conditions=(),
        ai_prompt_allowed=False,
        production_action_allowed=False,
        capability_kind="infra_capability",
    ),
    PortCapabilitySpec(
        capability_id="unclassified_quarantine",
        serve_api="get_unclassified_quarantine",
        domain="quarantine",
        source_family="permission_report_track",
        max_reachable_permission="P0",
        atomic_families=("other",),
        reconcile_rule="quarantine_only",
        window_eligibility=("audit",),
        p3_component_conditions=(),
        ai_prompt_allowed=False,
        production_action_allowed=False,
        capability_kind="infra_capability",
    ),
)

FAMILY_TO_PORT_CAPABILITY: Dict[str, str] = {
    family: capability.capability_id
    for capability in DATA_PORT_CAPABILITIES
    for family in capability.atomic_families
}
SOCKET_FAMILY = "socket"


def list_port_capabilities() -> List[PortCapabilitySpec]:
    return list(DATA_PORT_CAPABILITIES)


def get_port_capability_by_family(family: str) -> PortCapabilitySpec:
    capability_id = FAMILY_TO_PORT_CAPABILITY.get(family, "unclassified_quarantine")
    for capability in DATA_PORT_CAPABILITIES:
        if capability.capability_id == capability_id:
            return capability
    raise KeyError(f"missing port capability for family: {family}")


def list_pending_classification_capabilities() -> List[str]:
    return list(PENDING_CLASSIFICATION_CAPABILITIES)


def validate_registry() -> List[str]:
    errors: List[str] = []
    seen_ids: set[str] = set()
    for capability in DATA_PORT_CAPABILITIES:
        if capability.capability_id in seen_ids:
            errors.append(f"duplicate capability_id: {capability.capability_id}")
        seen_ids.add(capability.capability_id)
        errors.extend(validate_port_capability_spec(capability))
    if "other" not in FAMILY_TO_PORT_CAPABILITY:
        errors.append("family=other must map to unclassified_quarantine")
    if FAMILY_TO_PORT_CAPABILITY.get("other") != "unclassified_quarantine":
        errors.append("family=other must not map into a business capability")
    if len(set(PENDING_CLASSIFICATION_CAPABILITIES)) != len(PENDING_CLASSIFICATION_CAPABILITIES):
        errors.append("pending classification capabilities must be unique")
    return errors
