#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only YOGA data port contracts.

These types describe the Phase 0/1 data-port shape. They do not call data
providers and do not alter production routing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


JsonDict = Dict[str, Any]

PERMISSIONS: Tuple[str, ...] = ("P0", "P1", "P2", "P3", "UNKNOWN")
MAX_REACHABLE_PERMISSIONS: Tuple[str, ...] = (
    "P0",
    "P1",
    "P2",
    "P2_POST_CLOSE_ONLY",
    "P3_COMPONENT_CANDIDATE",
    "REPLAY_TRAINING_ONLY",
)
RECONCILE_RULES: Tuple[str, ...] = (
    "primary_source_wins",
    "field_union_with_conflict_reason",
    "field_intersection_strict",
    "majority_direction",
    "latest_valid_snapshot",
    "quarantine_only",
)
CAPABILITY_KINDS: Tuple[str, ...] = ("serve_capability", "infra_capability")


@dataclass(frozen=True)
class PortCapabilitySpec:
    capability_id: str
    serve_api: str
    domain: str
    source_family: str
    max_reachable_permission: str
    atomic_families: Tuple[str, ...]
    reconcile_rule: str
    window_eligibility: Tuple[str, ...]
    p3_component_conditions: Tuple[str, ...]
    ai_prompt_allowed: bool
    production_action_allowed: bool
    capability_kind: str = "serve_capability"

    def to_dict(self) -> JsonDict:
        return {
            "capability_id": self.capability_id,
            "serve_api": self.serve_api,
            "domain": self.domain,
            "source_family": self.source_family,
            "max_reachable_permission": self.max_reachable_permission,
            "atomic_families": list(self.atomic_families),
            "reconcile_rule": self.reconcile_rule,
            "window_eligibility": list(self.window_eligibility),
            "p3_component_conditions": list(self.p3_component_conditions),
            "ai_prompt_allowed": self.ai_prompt_allowed,
            "production_action_allowed": self.production_action_allowed,
            "capability_kind": self.capability_kind,
        }


@dataclass(frozen=True)
class DataPortEnvelope:
    capability_id: str
    permission: str
    max_reachable_permission: str
    p3_component_eligible: bool
    source: str
    family: str
    freshness_class: str
    produced_at: str
    valid_until: str
    degraded: bool
    degrade_reason: Optional[str]
    atomic_envelopes: Tuple[JsonDict, ...]
    warnings: Tuple[str, ...]

    def to_dict(self) -> JsonDict:
        return {
            "capability_id": self.capability_id,
            "permission": self.permission,
            "max_reachable_permission": self.max_reachable_permission,
            "p3_component_eligible": self.p3_component_eligible,
            "source": self.source,
            "family": self.family,
            "freshness_class": self.freshness_class,
            "produced_at": self.produced_at,
            "valid_until": self.valid_until,
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason,
            "atomic_envelopes": [dict(item) for item in self.atomic_envelopes],
            "warnings": list(self.warnings),
        }


def validate_port_capability_spec(spec: PortCapabilitySpec) -> List[str]:
    errors: List[str] = []
    if not spec.capability_id:
        errors.append("capability_id is required")
    if not spec.serve_api:
        errors.append(f"{spec.capability_id}: serve_api is required")
    if spec.max_reachable_permission not in MAX_REACHABLE_PERMISSIONS:
        errors.append(
            f"{spec.capability_id}: invalid max_reachable_permission={spec.max_reachable_permission}"
        )
    if not spec.atomic_families:
        errors.append(f"{spec.capability_id}: atomic_families is required")
    if spec.reconcile_rule not in RECONCILE_RULES:
        errors.append(f"{spec.capability_id}: invalid reconcile_rule={spec.reconcile_rule}")
    if spec.capability_kind not in CAPABILITY_KINDS:
        errors.append(f"{spec.capability_id}: invalid capability_kind={spec.capability_kind}")
    if spec.production_action_allowed:
        errors.append(f"{spec.capability_id}: Phase 0/1 must not allow production actions")
    return errors


def validate_atomic_permission_item(item: JsonDict) -> List[str]:
    errors: List[str] = []
    required_fields = (
        "capability",
        "family",
        "permission",
        "source",
        "transport",
        "effective_action_ceiling",
        "p3_component_eligible",
        "signature_alignment",
        "latest_sample_non_empty",
        "sample_non_empty_rate",
        "monitor_business_known_sample_count",
        "monitor_sample_min",
        "latest_sample_hint",
        "field_integrity",
        "produced_at",
        "valid_until",
        "freshness_class",
        "fallback_chain",
        "probe_status",
        "degraded",
        "degrade_reason",
        "warnings",
    )
    for field_name in required_fields:
        if field_name not in item:
            errors.append(f"{item.get('capability', '<unknown>')}: missing {field_name}")
    permission = str(item.get("permission", "UNKNOWN"))
    if permission not in PERMISSIONS:
        errors.append(f"{item.get('capability', '<unknown>')}: invalid permission={permission}")
    if item.get("p3_component_eligible") and item.get("freshness_class") != "live":
        errors.append(
            f"{item.get('capability', '<unknown>')}: p3_component_eligible requires live freshness"
        )
    return errors
