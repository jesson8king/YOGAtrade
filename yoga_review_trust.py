#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trust boundary helpers for Data Harbor review reports."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping


class ReviewTrustLevel(str, Enum):
    L_TRUTH = "L_TRUTH"
    L_BROKER = "L_BROKER"
    L_USER_CONFIRMED = "L_USER_CONFIRMED"
    L_MARKET_AGG = "L_MARKET_AGG"
    L_CANDIDATE = "L_CANDIDATE"
    L_SHADOW = "L_SHADOW"
    L_STALE = "L_STALE"


TRUST_ORDER: dict[ReviewTrustLevel, int] = {
    ReviewTrustLevel.L_TRUTH: 6,
    ReviewTrustLevel.L_BROKER: 5,
    ReviewTrustLevel.L_USER_CONFIRMED: 4,
    ReviewTrustLevel.L_MARKET_AGG: 3,
    ReviewTrustLevel.L_CANDIDATE: 2,
    ReviewTrustLevel.L_SHADOW: 1,
    ReviewTrustLevel.L_STALE: 0,
}

FORBIDDEN_REVIEW_INPUTS: tuple[str, ...] = (
    "track/positions.json",
    "track/yoga_state.json::positions",
    "track/yoga_state.json::top10",
    "opening_manual_advice_guard",
    "opening_manual_advice_auction",
    "intraday_alert",
    "sector_auction",
    "s7_shadow",
    "gemini_scenario",
)

FORBIDDEN_OUTPUT_TERMS: tuple[str, ...] = (
    "BUY",
    "SELL",
    "broker",
    "order",
    "建议买入",
    "建议卖出",
    "建议加仓",
    "建议减仓",
    "建议清仓",
    "加仓",
    "减仓",
    "清仓",
    "增持",
    "减持",
    "止损",
    "止盈",
    "止赢",
    "入场",
    "出场",
    "进场",
    "空仓",
    "重仓",
    "轻仓",
    "T+0",
    "日内操作",
    "自动买入",
    "自动卖出",
    "立即买入",
    "立即卖出",
    "AUTO_PASS",
    "AUTO_REJECT",
)

REVIEW_TRUTH_SAMPLE_ROLES: tuple[str, ...] = (
    "市场最强锚样本",
    "锚候选对比",
    "持续性观察样本",
)
REVIEW_CANDIDATE_SAMPLE_ROLES: tuple[str, ...] = (
    "历史跟踪成功样本",
    "历史跟踪失败样本",
    "最值得跟踪样本",
)

REVIEW_SCHEMA_REQUIRED_KEYS: tuple[str, ...] = (
    "schema_version",
    "session_type",
    "generated_at",
    "data_cutoff",
    "replay_mode",
    "trading_day",
    "input_sources",
    "source_trust_summary",
    "gate_decisions",
    "position_section",
    "watch_section",
    "strongest_anchor_section",
    "diffusion_targets_section",
    "truth_loop_eligibility",
    "audit",
)


@dataclass(frozen=True)
class TrustedReviewSource:
    source_id: str
    trust_level: ReviewTrustLevel
    data_cutoff: str
    collected_at: str
    path: str
    rows: int
    health: str
    schema_hash: str


def lowest_trust_level(levels: list[ReviewTrustLevel]) -> ReviewTrustLevel:
    if not levels:
        raise ValueError("trust levels must not be empty")
    return min(levels, key=lambda level: TRUST_ORDER[level])


def schema_hash(payload: Mapping[str, Any]) -> str:
    keys = sorted(str(key) for key in payload.keys())
    digest = hashlib.sha256("|".join(keys).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def source_rows(payload: Mapping[str, Any]) -> int:
    for key in ("daily_bars", "signals", "alerts", "items", "list", "rows"):
        value = payload.get(key)
        if isinstance(value, list):
            return len(value)
    return 1 if payload else 0


def trusted_source_from_artifact(
    source_id: str,
    trust_level: ReviewTrustLevel,
    data_cutoff: str,
    collected_at: str,
    path: Path,
    payload: Mapping[str, Any],
    health: str,
) -> TrustedReviewSource:
    if not source_id:
        raise ValueError("source_id is required")
    if not data_cutoff:
        raise ValueError(f"data_cutoff is required for review source: {source_id}")
    if not collected_at:
        raise ValueError(f"collected_at is required for review source: {source_id}")
    return TrustedReviewSource(
        source_id=source_id,
        trust_level=trust_level,
        data_cutoff=data_cutoff,
        collected_at=collected_at,
        path=str(path),
        rows=source_rows(payload),
        health=health,
        schema_hash=schema_hash(payload),
    )


def trusted_source_to_dict(source: TrustedReviewSource) -> dict[str, Any]:
    row = asdict(source)
    row["trust_level"] = source.trust_level.value
    return row


def trust_summary(sources: list[TrustedReviewSource]) -> dict[str, int]:
    summary = {level.value: 0 for level in ReviewTrustLevel}
    for source in sources:
        summary[source.trust_level.value] += 1
    return summary


def normalize_review_text(text: str) -> str:
    full_width_digits = str.maketrans("０１２３４５６７８９", "0123456789")
    return text.lower().replace("＋", "+").translate(full_width_digits)


def scan_forbidden_review_output(text: str) -> list[str]:
    normalized_text = normalize_review_text(text)
    hits: list[str] = []
    for term in FORBIDDEN_OUTPUT_TERMS:
        normalized_term = normalize_review_text(term)
        if re.fullmatch(r"[a-z_]+", normalized_term):
            if re.search(rf"\b{re.escape(normalized_term)}\b", normalized_text):
                hits.append(term)
            continue
        if normalized_term in normalized_text:
            hits.append(term)
    return hits


def assert_review_output_allowed(text: str) -> None:
    hits = scan_forbidden_review_output(text)
    if hits:
        raise ValueError(f"review output contains forbidden terms: {hits}")


def assert_review_input_allowed(path: Path | str, source_id: str) -> None:
    path_text = str(path)
    source_text = source_id.lower()
    combined = f"{path_text}::{source_text}".lower()
    for forbidden in FORBIDDEN_REVIEW_INPUTS:
        if forbidden.lower() in combined:
            raise ValueError(f"review input is forbidden: source_id={source_id} path={path_text}")


def review_schema_guard_pass(payload: Mapping[str, Any]) -> bool:
    if not all(key in payload for key in REVIEW_SCHEMA_REQUIRED_KEYS):
        return False
    position_section = payload.get("position_section")
    watch_section = payload.get("watch_section")
    gate_decisions = payload.get("gate_decisions")
    strongest_anchor_section = payload.get("strongest_anchor_section")
    diffusion_targets_section = payload.get("diffusion_targets_section")
    truth_loop_eligibility = payload.get("truth_loop_eligibility")
    if not isinstance(position_section, Mapping):
        return False
    if not isinstance(watch_section, Mapping):
        return False
    if not isinstance(gate_decisions, Mapping):
        return False
    if not isinstance(strongest_anchor_section, Mapping):
        return False
    if not isinstance(diffusion_targets_section, Mapping):
        return False
    if not isinstance(truth_loop_eligibility, Mapping):
        return False
    strongest_enabled = strongest_anchor_section.get("enabled")
    if strongest_enabled is None:
        intraday_anchor = strongest_anchor_section.get("intraday_observable_anchor")
        full_day_anchor = strongest_anchor_section.get("full_day_truth_anchor")
        strongest_enabled_ok = (
            isinstance(intraday_anchor, Mapping)
            and isinstance(full_day_anchor, Mapping)
            and isinstance(intraday_anchor.get("enabled"), bool)
            and isinstance(full_day_anchor.get("enabled"), bool)
        )
    else:
        strongest_enabled_ok = isinstance(strongest_enabled, bool)
    return (
        isinstance(position_section.get("enabled"), bool)
        and isinstance(watch_section.get("enabled"), bool)
        and isinstance(gate_decisions.get("push_allowed"), bool)
        and strongest_enabled_ok
        and isinstance(diffusion_targets_section.get("enabled"), bool)
        and isinstance(truth_loop_eligibility.get("eligible"), bool)
    )
