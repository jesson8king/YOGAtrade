#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only next-day observation from Data Harbor daily review."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict

from jaeger_core import KIMI_URL, QWEN_URL, call_kimi, get_config, push_wechat, safe_json_save, _call_json_model
from production_data_harbor_bridge import write_data_harbor_gateway_outputs
from yoga_runtime import write_task_status
from final_review_brain import (
    DEEPSEEK_REVIEW_URL,
    _post_review_request,
)
from yoga_data_harbor_daily_review import OUTPUT_PATH, TRACK_PATH, atomic_write_text, iso_date, resolve_date_key
from yoga_review_trust import assert_review_output_allowed, scan_forbidden_review_output


SCHEMA_VERSION = "data_harbor_55_analysis_v1"
MODULE = "DataHarbor55Analysis"
EVENING_MODEL_CHAIN: tuple[tuple[str, str], ...] = (
    ("deepseek", "deepseek-chat"),
    ("qwen", "qwen-max"),
    ("kimi", "kimi-k2.5"),
)


class MarketRead(TypedDict):
    label: str
    score: float
    drivers: list[str]
    conclusion: str


class ContinuationJudgment(TypedDict):
    name: str
    classification: str
    confidence: float
    priority: str
    positive_evidence: list[str]
    negative_evidence: list[str]
    confirm_condition: dict[str, str]
    invalidate_condition: dict[str, str]


class KeySample(TypedDict):
    name: str
    role: str
    source_role: str
    confidence: float
    use: str
    limitation: str
    confirm_condition: str
    invalidate_condition: str


class Checkpoint(TypedDict):
    time: str
    check: str


class EvidenceDigest(TypedDict):
    close_summary: list[str]
    diffusion_focus: list[str]
    minute_rhythm: list[str]
    position_context: list[str]
    data_health: list[str]


class Evening55Output(TypedDict):
    schema_version: str
    date: str
    generated_at: str
    model: str
    execution: str
    input_path: str
    input_stage: str
    input_degradation_level: str
    deterministic_baseline_ready: bool
    analysis_status: str
    accuracy_mode: str
    confidence_grade: str
    abstain_reason: list[str]
    action_boundary: dict[str, Any]
    market_read: MarketRead
    evidence_digest: EvidenceDigest
    continuation_judgments: list[ContinuationJudgment]
    key_samples: list[KeySample]
    next_day_checkpoints: list[Checkpoint]
    risk_controls: list[str]
    input_warnings: list[str]


@dataclass(frozen=True)
class Evening55Context:
    date_key: str
    generated_at: str
    input_path: Path
    payload: dict[str, Any]


@dataclass(frozen=True)
class EveningAccuracyProfile:
    mode: str
    confidence_grade: str
    constraint_reason: list[str]
    max_confidence: float


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build DeepSeek V4 Pro next-day observation from Data Harbor daily review.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args(list(argv))


def daily_review_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"


def markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_55_analysis_{date_key}.md"


def summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_55_analysis_{date_key}.json"


def load_context(date_key: str) -> Evening55Context:
    input_path = daily_review_path(date_key)
    if not input_path.exists():
        raise FileNotFoundError(f"missing daily review input: {input_path}")
    with input_path.open("r", encoding="utf-8") as file_obj:
        payload = json.load(file_obj)
    if not isinstance(payload, dict):
        raise ValueError(f"invalid daily review payload: {input_path}")
    return Evening55Context(
        date_key=date_key,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        input_path=input_path,
        payload=payload,
    )


def normalize_object_like(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {"text": value}
            if isinstance(parsed, dict):
                return parsed
        return {"text": value}
    return {}


def normalize_string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return [text]
            if isinstance(parsed, list):
                return [str(item) for item in parsed if str(item).strip()]
        return [text]
    return []


def normalize_object_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [normalize_object_like(item) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return []
            if isinstance(parsed, list):
                return [normalize_object_like(item) for item in parsed]
    return []


def safe_float_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def daily_stage(payload: dict[str, Any]) -> str:
    stage = payload.get("stage")
    if isinstance(stage, str) and stage.strip():
        return stage
    return "legacy_unknown"


def baseline_ready(payload: dict[str, Any]) -> bool:
    explicit = payload.get("deterministic_baseline_ready")
    if isinstance(explicit, bool):
        return explicit
    return False


def is_legacy_daily_review(payload: dict[str, Any]) -> bool:
    required = ("stage", "deterministic_baseline_ready", "degradation_level", "market_strength")
    return any(key not in payload for key in required)


def derived_market_strength(payload: dict[str, Any]) -> MarketRead:
    explicit = normalize_object_like(payload.get("market_strength", {}))
    explicit_score = safe_float_value(explicit.get("score", 0.0))
    explicit_drivers = normalize_string_list(explicit.get("drivers", []))
    if explicit_score > 0 or explicit_drivers:
        label = str(explicit.get("label", "中性"))
        conclusion = str(explicit.get("conclusion", "selective_continuation_only"))
        if not conclusion:
            conclusion = "selective_continuation_only"
        return {
            "label": label,
            "score": explicit_score,
            "drivers": explicit_drivers,
            "conclusion": conclusion,
        }

    continuation_rows = payload.get("continuation", [])
    top_sectors = payload.get("top_sectors", [])
    warnings = [str(item) for item in payload.get("warnings", [])]
    continuation_count = len(continuation_rows) if isinstance(continuation_rows, list) else 0
    top_sector_count = len(top_sectors) if isinstance(top_sectors, list) else 0
    base_score = 25.0 + min(continuation_count, 3) * 10.0 + min(top_sector_count, 3) * 4.0 - len(warnings) * 5.0
    score = max(0.0, min(75.0, base_score))
    if score >= 55:
        label = "中性"
        conclusion = "selective_continuation_only"
    elif score >= 35:
        label = "弱"
        conclusion = "no_strong_continuation_claim"
    else:
        label = "证据不足"
        conclusion = "risk_only"
    drivers: list[str] = []
    for row in continuation_rows[:3]:
        item = normalize_object_like(row)
        name = str(item.get("name", "")).strip()
        reason = str(item.get("reason", "")).strip()
        if name and reason:
            drivers.append(f"{name}: {reason}")
    if not drivers:
        for row in top_sectors[:3]:
            item = normalize_object_like(row)
            name = str(item.get("name", "")).strip()
            count = str(item.get("count", "")).strip()
            if name and count:
                drivers.append(f"{name} 涨停家数 {count}")
    if warnings:
        drivers.append(f"风险提示 {len(warnings)} 条，次日判断需收缩。")
    return {
        "label": label,
        "score": score,
        "drivers": drivers[:5],
        "conclusion": conclusion,
    }


def evening_accuracy_profile(payload: dict[str, Any]) -> EveningAccuracyProfile:
    warnings = [str(item) for item in payload.get("warnings", [])]
    reasons: list[str] = []
    degradation_level = str(payload.get("degradation_level", "unknown"))
    market_strength = derived_market_strength(payload)
    score = market_strength["score"]
    continuation_rows = payload.get("continuation", [])
    if is_legacy_daily_review(payload):
        reasons.append("legacy_daily_review_missing_readiness_fields")
    if not baseline_ready(payload):
        reasons.append("deterministic_baseline_ready=false")
    if degradation_level in {"degraded", "partial_success"}:
        reasons.append(f"degradation={degradation_level}")
    if score < 20:
        reasons.append(f"market_strength.score={score:.1f} 偏低")
    if not continuation_rows:
        reasons.append("缺少稳定的持续性候选")
    if len(warnings) >= 4:
        reasons.append("输入警告过多")
    if reasons:
        return EveningAccuracyProfile(
            mode="abstain",
            confidence_grade="low",
            constraint_reason=reasons,
            max_confidence=0.35,
        )
    if score < 35 or len(warnings) >= 2:
        return EveningAccuracyProfile(
            mode="guarded",
            confidence_grade="medium",
            constraint_reason=["市场偏弱或证据不够整齐，只保留选择性观察。"],
            max_confidence=0.5,
        )
    return EveningAccuracyProfile(
        mode="normal",
        confidence_grade="high",
        constraint_reason=[],
        max_confidence=0.75,
    )


def fallback_market_read(payload: dict[str, Any]) -> MarketRead:
    return derived_market_strength(payload)


def fallback_continuation(payload: dict[str, Any]) -> list[ContinuationJudgment]:
    rows: list[ContinuationJudgment] = []
    for index, raw in enumerate(payload.get("continuation", [])[:3]):
        item = normalize_object_like(raw)
        classification = str(item.get("classification", "risk_candidate"))
        if classification in {"主线候选", "强延续候选"}:
            normalized_classification = "continuation_candidate"
        elif classification in {"分歧候选", "divergence_candidate"}:
            normalized_classification = "divergence_candidate"
        else:
            normalized_classification = "risk_candidate"
        priority = "primary_watch" if index == 0 else ("bridge_watch" if index == 1 else "risk_watch")
        rows.append(
            {
                "name": str(item.get("name", "未命名方向")),
                "classification": normalized_classification,
                "confidence": max(0.0, min(1.0, safe_float_value(item.get("confidence", 0.0)) or (0.55 if index == 0 else 0.45))),
                "priority": priority,
                "positive_evidence": [str(item.get("reason", "证据不足"))],
                "negative_evidence": [str(item.get("risk", "风险未明"))],
                "confirm_condition": normalize_condition_set(item.get("confirm_condition", {})),
                "invalidate_condition": normalize_condition_set(item.get("invalidate_condition", {})),
            }
        )
    return rows


def fallback_key_samples(payload: dict[str, Any]) -> list[KeySample]:
    raw_samples = [normalize_object_like(raw) for raw in payload.get("samples", [])]
    selected_samples: list[dict[str, Any]] = []

    anchor_sample = next(
        (
            item
            for item in raw_samples
            if "最强锚" in str(item.get("role", "")) or "市场最强锚" in str(item.get("role", ""))
        ),
        None,
    )
    if anchor_sample is not None:
        selected_samples.append(anchor_sample)

    diffusion_sample = next(
        (
            item
            for item in raw_samples
            if "持续性观察" in str(item.get("role", "")) or "扩散" in str(item.get("trigger", "")) or "扩散" in str(item.get("intraday", ""))
        ),
        None,
    )
    if diffusion_sample is not None and diffusion_sample is not anchor_sample:
        selected_samples.append(diffusion_sample)

    for item in raw_samples:
        if item not in selected_samples:
            selected_samples.append(item)
        if len(selected_samples) >= 2:
            break

    rows: list[KeySample] = []
    for item in selected_samples[:2]:
        role_text = str(item.get("role", "观察样本"))
        if "最强" in role_text:
            role = "market_anchor"
        elif "风险" in role_text:
            role = "risk_sample"
        else:
            role = "bridge_sample"
        rows.append(
            {
                "name": str(item.get("name", "未命名样本")),
                "role": role,
                "source_role": role_text,
                "confidence": 0.45,
                "use": str(item.get("trigger", "用于次日观察。")),
                "limitation": str(item.get("intraday", "盘中归因有限。")),
                "confirm_condition": str(item.get("close", "待次日开盘验证。")),
                "invalidate_condition": "若样本先于所在主线掉队，则观察失效。",
            }
        )
    return rows


def select_brief_samples(payload: dict[str, Any]) -> list[dict[str, str]]:
    selected = fallback_key_samples(payload)
    rows: list[dict[str, str]] = []
    for item in selected[:2]:
        rows.append(
            {
                "name": str(item.get("name", "")),
                "role": str(item.get("source_role", item.get("role", ""))),
                "trigger": str(item.get("use", "")),
                "close": str(item.get("confirm_condition", "")),
            }
        )
    return rows


def ensure_anchor_and_diffusion_samples(
    current_samples: list[KeySample],
    payload: dict[str, Any],
) -> list[KeySample]:
    fallback_samples = fallback_key_samples(payload)
    if not fallback_samples:
        return current_samples[:2]

    merged: list[KeySample] = []
    seen_names: set[str] = set()
    for item in current_samples + fallback_samples:
        name = str(item.get("name", "")).strip()
        if not name or name in seen_names:
            continue
        merged.append(item)
        seen_names.add(name)
        if len(merged) >= 4:
            break

    anchor_sample = next((item for item in merged if str(item.get("role", "")) == "market_anchor"), None)
    diffusion_sample = next(
        (
            item
            for item in merged
            if "持续性观察" in str(item.get("source_role", "")) or "扩散" in str(item.get("use", "")) or "扩散" in str(item.get("limitation", ""))
        ),
        None,
    )

    selected: list[KeySample] = []
    if anchor_sample is not None:
        selected.append(anchor_sample)
    if diffusion_sample is not None and diffusion_sample is not anchor_sample:
        selected.append(diffusion_sample)
    for item in merged:
        if item not in selected:
            selected.append(item)
        if len(selected) >= 2:
            break
    return selected[:2]


def fallback_checkpoints(payload: dict[str, Any]) -> list[Checkpoint]:
    rows: list[Checkpoint] = []
    continuation_rows = payload.get("continuation", [])
    if continuation_rows:
        confirm_condition = normalize_object_like(continuation_rows[0]).get("confirm_condition", {})
        for key, text in normalize_condition_set(confirm_condition).items():
            rows.append({"time": key, "check": text})
    if rows:
        return rows[:3]
    for index, text in enumerate(payload.get("watch_items", [])[:3]):
        time_value = ("09:45", "10:30", "close")[index]
        rows.append({"time": time_value, "check": str(text)})
    return rows


def build_evidence_digest(payload: dict[str, Any]) -> EvidenceDigest:
    close_summary_payload = normalize_object_like(payload.get("close_summary", {}))
    close_summary: list[str] = []
    if close_summary_payload:
        close_summary.append(
            " / ".join(
                [
                    f"指数 {close_summary_payload.get('sh_pct', '未知')} {close_summary_payload.get('sz_pct', '未知')} {close_summary_payload.get('cy_pct', '未知')}",
                    f"成交额 {close_summary_payload.get('turnover', '未知')}",
                    f"涨跌家数 {close_summary_payload.get('up_count', '未知')}/{close_summary_payload.get('down_count', '未知')}",
                    f"涨停家数 {close_summary_payload.get('limit_up_count', '未知')}",
                ]
            )
        )
        leading = normalize_string_list(close_summary_payload.get("leading_sectors", []))
        lagging = normalize_string_list(close_summary_payload.get("lagging_sectors", []))
        if leading:
            close_summary.append(f"新闻收评强势方向: {', '.join(leading[:5])}")
        if lagging:
            close_summary.append(f"新闻收评承压方向: {', '.join(lagging[:4])}")
    for text in normalize_string_list(payload.get("market_intel_highlights", []))[:2]:
        if text not in close_summary:
            close_summary.append(text)

    diffusion_focus: list[str] = []
    for raw in payload.get("diffusion", [])[:3]:
        item = normalize_object_like(raw)
        name = str(item.get("sector_name", "")).strip()
        direction_type = str(item.get("direction_type", "")).strip()
        score = safe_float_value(item.get("score", 0.0))
        reasons = normalize_string_list(item.get("reasons", []))
        if name:
            diffusion_focus.append(
                f"{name} {direction_type or '扩散方向'} score={score:.1f} 理由={'；'.join(reasons[:3]) or '证据不足'}"
            )

    minute_rhythm: list[str] = []
    for raw in payload.get("minute_segments", [])[:3]:
        item = normalize_object_like(raw)
        label = str(item.get("label", "")).strip()
        start_time = str(item.get("start_time", "")).strip()
        end_time = str(item.get("end_time", "")).strip()
        return_pct = str(item.get("return_pct", "")).strip()
        interpretation = str(item.get("interpretation", "")).strip()
        amount_total = str(item.get("amount_total", "")).strip()
        if label:
            minute_rhythm.append(
                f"{label} {start_time}-{end_time} 涨跌={return_pct or '未知'} 量能={amount_total or '未知'} 判断={interpretation or '证据不足'}"
            )
    market_intel_payload = normalize_object_like(payload.get("market_intel", {}))
    for raw in normalize_object_list(market_intel_payload.get("minute_kline_digest", []))[:2]:
        summary = str(raw.get("summary", "")).strip()
        if summary:
            minute_rhythm.append(summary)

    position_context = build_position_context_lines(payload)
    data_health = [str(item) for item in payload.get("data_health_lines", [])[:3]]
    for text in normalize_string_list(payload.get("market_intel_highlights", []))[:2]:
        if text not in data_health:
            data_health.append(f"market_intel: {text}")
    return {
        "close_summary": close_summary[:3],
        "diffusion_focus": diffusion_focus[:3],
        "minute_rhythm": minute_rhythm[:4],
        "position_context": position_context[:5],
        "data_health": data_health[:4],
    }


def build_position_context_lines(payload: dict[str, Any]) -> list[str]:
    position_section = normalize_object_like(payload.get("position_section", {}))
    if position_section.get("enabled") is not True:
        return []
    items = normalize_object_list(position_section.get("items", []))
    if not items:
        return []
    trust_level = str(position_section.get("trust_level", "unknown"))
    source_trade_date = str(position_section.get("source_trade_date", "unknown"))
    lines: list[str] = [f"账户持仓快照 trust={trust_level} date={source_trade_date} read_only=true"]
    for item in items[:4]:
        name = str(item.get("name", "未命名")).strip()
        code = str(item.get("code", "")).strip()
        quantity = safe_float_value(item.get("quantity", 0))
        cost_price = safe_float_value(item.get("cost_price", 0))
        current_price = safe_float_value(item.get("current_price", 0))
        floating_pnl = safe_float_value(item.get("floating_pnl", 0))
        floating_pnl_pct = safe_float_value(item.get("floating_pnl_pct", 0))
        if name:
            lines.append(
                f"{name} {code} 持仓={quantity:.0f} 成本={cost_price:.3f} 现价={current_price:.3f} "
                f"浮盈={floating_pnl:.2f} pct={floating_pnl_pct:+.3f}%"
            )
    return lines


def build_compact_brief(payload: dict[str, Any]) -> dict[str, Any]:
    market_strength = derived_market_strength(payload)
    continuation_rows = []
    for row in payload.get("continuation", [])[:3]:
        item = normalize_object_like(row)
        continuation_rows.append(
            {
                "name": str(item.get("name", "")),
                "confidence": safe_float_value(item.get("confidence", 0.0)),
                "classification": str(item.get("classification", "")),
                "reason": str(item.get("reason", "")),
                "risk": str(item.get("risk", "")),
            }
        )
    sample_rows = []
    for item in select_brief_samples(payload):
        sample_rows.append(item)
    scenario_rows = []
    for row in payload.get("scenarios", [])[:3]:
        item = normalize_object_like(row)
        scenario_rows.append(
            {
                "label": str(item.get("label", "")),
                "description": str(item.get("description", "")),
                "trigger": str(item.get("trigger", "")),
                "benefit": str(item.get("benefit", "")),
                "risk": str(item.get("risk", "")),
            }
        )
    top_sector_rows = []
    for row in payload.get("top_sectors", [])[:3]:
        item = normalize_object_like(row)
        top_sector_rows.append(
            {
                "name": str(item.get("name", "")),
                "count": int(item.get("count", 0)) if str(item.get("count", "")).isdigit() else item.get("count", 0),
            }
        )
    return {
        "stage": daily_stage(payload),
        "degradation_level": str(payload.get("degradation_level", "unknown")),
        "baseline_ready": baseline_ready(payload),
        "market_strength": market_strength,
        "top_sectors": top_sector_rows,
        "evidence_digest": build_evidence_digest(payload),
        "position_context": build_position_context_lines(payload),
        "continuation": continuation_rows,
        "samples": sample_rows,
        "scenarios": scenario_rows,
        "warnings": [str(item) for item in payload.get("warnings", [])[:5]],
    }


def compact_brief_text(payload: dict[str, Any]) -> str:
    brief = build_compact_brief(payload)
    market_strength = brief["market_strength"]
    sector_text = "; ".join(
        f"{row['name']}:{row['count']}" for row in brief["top_sectors"]
    ) or "none"
    continuation_text = "; ".join(
        f"{row['name']}|{row['classification']}|{row['confidence']:.2f}|{row['reason']}"
        for row in brief["continuation"]
    ) or "none"
    sample_text = "; ".join(
        f"{row['name']}|{row['role']}|{row['trigger']}" for row in brief["samples"]
    ) or "none"
    scenario_text = "; ".join(
        f"{row['label']}|{row['description']}|{row['trigger']}" for row in brief["scenarios"]
    ) or "none"
    warning_text = " | ".join(brief["warnings"]) or "none"
    driver_text = " ; ".join(market_strength["drivers"]) or "none"
    digest = brief["evidence_digest"]
    close_text = " ; ".join(digest["close_summary"]) or "none"
    diffusion_text = " ; ".join(digest["diffusion_focus"]) or "none"
    minute_text = " ; ".join(digest["minute_rhythm"]) or "none"
    position_text = " ; ".join(digest["position_context"]) or "none"
    health_text = " ; ".join(digest["data_health"]) or "none"
    return (
        f"stage={brief['stage']} degradation={brief['degradation_level']} baseline_ready={brief['baseline_ready']} "
        f"market={market_strength['label']} score={market_strength['score']:.1f} drivers={driver_text} "
        f"close_summary={close_text} diffusion={diffusion_text} minute_rhythm={minute_text} account_positions={position_text} data_health={health_text} "
        f"top_sectors={sector_text} continuation={continuation_text} "
        f"samples={sample_text} scenarios={scenario_text} warnings={warning_text}"
    )


def build_prompt(context: Evening55Context) -> str:
    return (
        "你是A股盘后复盘观察助手。请基于以下 Data Harbor 日复盘摘要，"
        "仅输出一个 json object，用于次日观察和验证，不允许输出 BUY、AUTO_PASS、AI Gate 或 stock_pipeline 动作。\n\n"
        f"date={context.date_key}\n"
        f"brief={compact_brief_text(context.payload)}\n\n"
        "返回字段:\n"
        "{\n"
        '  "market_read": {"label": "强|中性|弱|证据不足", "score": 0-100, "drivers": ["..."], '
        '"conclusion": "strong_continuation_candidate|selective_continuation_only|no_strong_continuation_claim|risk_only"},\n'
        '  "evidence_digest": {"close_summary": ["..."], "diffusion_focus": ["..."], "minute_rhythm": ["..."], "position_context": ["..."], "data_health": ["..."]},\n'
        '  "continuation_judgments": [\n'
        '    {"name": "...", "classification": "continuation_candidate|divergence_candidate|risk_candidate", '
        '"confidence": 0-1, "priority": "primary_watch|bridge_watch|risk_watch", '
        '"positive_evidence": ["..."], "negative_evidence": ["..."], '
        '"confirm_condition": {"09:45": "...", "10:30": "...", "close": "..."}, '
        '"invalidate_condition": {"09:45": "...", "10:30": "...", "close": "..."}}\n'
        "  ],\n"
        '  "key_samples": [\n'
        '    {"name": "...", "role": "market_anchor|bridge_sample|risk_sample", "source_role": "...", '
        '"confidence": 0-1, "use": "...", "limitation": "...", "confirm_condition": "...", "invalidate_condition": "..."}\n'
        "  ],\n"
        '  "next_day_checkpoints": [{"time": "09:45|10:30|close", "check": "..."}],\n'
        '  "risk_controls": ["..."]\n'
        "}\n\n"
        "要求:\n"
        "1. 只使用给定证据，不要虚构额外数据。\n"
        "2. 如果市场偏弱或证据退化，明确收缩判断，不给强延续，但仍要保留完整复盘分析，不要把 continuation_judgments 清空。\n"
        "3. evidence_digest 要把收盘结构、扩散方向、分钟节奏、账户持仓快照、数据健康各压成 1-3 条短句。\n"
        "4. continuation_judgments 最多 3 条，key_samples 最多 2 条，risk_controls 4-6 条。\n"
        "5. drivers / positive_evidence / negative_evidence / checkpoints 用简洁中文短句。\n"
        "6. blocked_paths 不要写进返回内容，动作边界由系统外层固定处理。\n"
        "7. 禁止使用任何交易动作词，例如止损、止盈、加仓、减仓、清仓、入场、出场、买入、卖出、BUY、SELL、broker、order。"
    )


def parse_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    raise ValueError("model response is not a valid json object")


def normalize_condition_set(value: Any) -> dict[str, str]:
    payload = normalize_object_like(value)
    result: dict[str, str] = {}
    for key in ("09:45", "10:30", "close"):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            result[key] = raw
    return result


def normalize_continuation(value: Any) -> ContinuationJudgment:
    payload = normalize_object_like(value)
    return {
        "name": str(payload.get("name", "未命名方向")),
        "classification": str(payload.get("classification", "risk_candidate")),
        "confidence": max(0.0, min(1.0, safe_float_value(payload.get("confidence", 0.0)))),
        "priority": str(payload.get("priority", "risk_watch")),
        "positive_evidence": normalize_string_list(payload.get("positive_evidence", [])),
        "negative_evidence": normalize_string_list(payload.get("negative_evidence", [])),
        "confirm_condition": normalize_condition_set(payload.get("confirm_condition", {})),
        "invalidate_condition": normalize_condition_set(payload.get("invalidate_condition", {})),
    }


def normalize_key_sample(value: Any) -> KeySample:
    payload = normalize_object_like(value)
    return {
        "name": str(payload.get("name", "未命名样本")),
        "role": str(payload.get("role", "market_anchor")),
        "source_role": str(payload.get("source_role", "观察样本")),
        "confidence": max(0.0, min(1.0, safe_float_value(payload.get("confidence", 0.0)))),
        "use": str(payload.get("use", "用于次日观察。")),
        "limitation": str(payload.get("limitation", "证据不足。")),
        "confirm_condition": str(payload.get("confirm_condition", "待次日开盘验证。")),
        "invalidate_condition": str(payload.get("invalidate_condition", "若样本先掉队则观察失效。")),
    }


def normalize_checkpoint(value: Any) -> Checkpoint:
    payload = normalize_object_like(value)
    time_value = str(payload.get("time", "09:45"))
    check_value = str(payload.get("check", "待开盘验证。"))
    return {"time": time_value, "check": check_value}


def failure_output(context: Evening55Context, reason: str) -> Evening55Output:
    warnings = [str(item) for item in context.payload.get("warnings", [])]
    profile = evening_accuracy_profile(context.payload)
    risk_controls = [f"AI 分析未成功生成，本次晚间 AI 回退为确定性观察映射：{reason}"]
    if profile.constraint_reason:
        risk_controls = profile.constraint_reason + risk_controls
    risk_controls = risk_controls + warnings
    return {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "model": "route_unavailable",
        "execution": "deterministic automation from structured observation policy",
        "input_path": str(context.input_path),
        "input_stage": daily_stage(context.payload),
        "input_degradation_level": str(context.payload.get("degradation_level", "unknown")),
        "deterministic_baseline_ready": baseline_ready(context.payload),
        "analysis_status": "unavailable",
        "accuracy_mode": profile.mode,
        "confidence_grade": profile.confidence_grade,
        "abstain_reason": profile.constraint_reason if profile.mode == "abstain" else [],
        "action_boundary": {
            "trading_action_allowed": False,
            "allowed_use": "next_day_observation_and_validation",
            "blocked_paths": ["BUY", "AUTO_PASS", "AI Gate", "stock_pipeline"],
        },
        "market_read": fallback_market_read(context.payload),
        "evidence_digest": build_evidence_digest(context.payload),
        "continuation_judgments": fallback_continuation(context.payload),
        "key_samples": fallback_key_samples(context.payload),
        "next_day_checkpoints": fallback_checkpoints(context.payload),
        "risk_controls": risk_controls,
        "input_warnings": warnings,
    }


def call_structured_review(prompt: str, max_tokens: int) -> tuple[str | None, str | None]:
    deepseek_key = get_config("deepseek_key")
    if deepseek_key:
        raw, actual_model = _post_review_request(
            DEEPSEEK_REVIEW_URL,
            deepseek_key,
            "deepseek-chat",
            prompt,
            timeout=120,
            max_tokens=max_tokens,
            temperature=0.1,
        )
        if raw:
            return raw, actual_model or "deepseek-chat"

    qwen_key = get_config("qwen_key")
    if qwen_key:
        raw = _call_json_model(
            QWEN_URL,
            qwen_key,
            "qwen-max",
            prompt,
            120,
            module=MODULE,
            max_tokens=max_tokens,
        )
        if raw:
            return raw, "qwen-max"

    kimi_key = get_config("kimi_key")
    if kimi_key:
        raw = call_kimi(
            prompt,
            timeout=120,
            module=MODULE,
            model="kimi-k2.5",
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        if raw:
            return raw, "kimi-k2.5"

    return None, None


def deterministic_observation_output(context: Evening55Context, reason: str, actual_model: str) -> Evening55Output:
    input_warnings = [str(item) for item in context.payload.get("warnings", [])]
    profile = evening_accuracy_profile(context.payload)
    risk_controls = [f"结构化模型返回内容不可直接解析，本次晚间 AI 回退为确定性观察映射：{reason}"]
    if profile.constraint_reason:
        risk_controls = profile.constraint_reason + risk_controls
    risk_controls = risk_controls + input_warnings
    return {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "model": actual_model or "structured_route_unknown",
        "execution": "deterministic fallback after structured parse failure",
        "input_path": str(context.input_path),
        "input_stage": daily_stage(context.payload),
        "input_degradation_level": str(context.payload.get("degradation_level", "unknown")),
        "deterministic_baseline_ready": baseline_ready(context.payload),
        "analysis_status": "deterministic_fallback",
        "accuracy_mode": profile.mode,
        "confidence_grade": profile.confidence_grade,
        "abstain_reason": profile.constraint_reason if profile.mode == "abstain" else [],
        "action_boundary": {
            "trading_action_allowed": False,
            "allowed_use": "next_day_observation_and_validation",
            "blocked_paths": ["BUY", "AUTO_PASS", "AI Gate", "stock_pipeline"],
        },
        "market_read": fallback_market_read(context.payload),
        "evidence_digest": build_evidence_digest(context.payload),
        "continuation_judgments": fallback_continuation(context.payload),
        "key_samples": fallback_key_samples(context.payload),
        "next_day_checkpoints": fallback_checkpoints(context.payload),
        "risk_controls": risk_controls,
        "input_warnings": input_warnings,
    }


def build_analysis(context: Evening55Context) -> Evening55Output:
    prompt = build_prompt(context)
    raw_text, actual_model = call_structured_review(prompt, 2200)
    if not raw_text:
        route_text = " -> ".join(f"{provider}:{model}" for provider, model in EVENING_MODEL_CHAIN)
        return failure_output(context, f"all structured models unavailable: {route_text}")

    profile = evening_accuracy_profile(context.payload)
    try:
        parsed = parse_json_object(raw_text)
    except ValueError as exc:
        return deterministic_observation_output(context, str(exc), actual_model or "deterministic_fallback")
    market_read_payload = normalize_object_like(parsed.get("market_read", {}))
    market_read = {
        "label": str(market_read_payload.get("label", "证据不足")),
        "score": safe_float_value(market_read_payload.get("score", 0.0)),
        "drivers": normalize_string_list(market_read_payload.get("drivers", [])),
        "conclusion": str(market_read_payload.get("conclusion", "no_strong_continuation_claim")),
    }
    evidence_digest_payload = normalize_object_like(parsed.get("evidence_digest", {}))
    evidence_digest = {
        "close_summary": normalize_string_list(evidence_digest_payload.get("close_summary", [])),
        "diffusion_focus": normalize_string_list(evidence_digest_payload.get("diffusion_focus", [])),
        "minute_rhythm": normalize_string_list(evidence_digest_payload.get("minute_rhythm", [])),
        "position_context": normalize_string_list(evidence_digest_payload.get("position_context", [])),
        "data_health": normalize_string_list(evidence_digest_payload.get("data_health", [])),
    }
    continuation_judgments = [
        normalize_continuation(item) for item in normalize_object_list(parsed.get("continuation_judgments", []))[:3]
    ]
    key_samples = [normalize_key_sample(item) for item in normalize_object_list(parsed.get("key_samples", []))[:2]]
    next_day_checkpoints = [normalize_checkpoint(item) for item in normalize_object_list(parsed.get("next_day_checkpoints", []))[:3]]
    risk_controls = normalize_string_list(parsed.get("risk_controls", []))
    input_warnings = [str(item) for item in context.payload.get("warnings", [])]
    if not market_read["drivers"]:
        market_read = fallback_market_read(context.payload)
    if not any(evidence_digest.values()):
        evidence_digest = build_evidence_digest(context.payload)
    if not evidence_digest["position_context"]:
        evidence_digest["position_context"] = build_position_context_lines(context.payload)[:5]
    if not continuation_judgments:
        continuation_judgments = fallback_continuation(context.payload)
    if not key_samples:
        key_samples = fallback_key_samples(context.payload)
    key_samples = ensure_anchor_and_diffusion_samples(key_samples, context.payload)
    if not next_day_checkpoints:
        next_day_checkpoints = fallback_checkpoints(context.payload)
    if profile.mode == "abstain":
        market_read["conclusion"] = "risk_only"
        continuation_judgments = [
            {
                **item,
                "confidence": min(item["confidence"], profile.max_confidence),
                "priority": "risk_watch",
            }
            for item in continuation_judgments
        ]
        if not next_day_checkpoints:
            next_day_checkpoints = [{"time": "09:45", "check": "先看最强方向能否形成新增扩板，再决定是否继续观察。"}]
    elif profile.mode == "guarded":
        if market_read["conclusion"] == "strong_continuation_candidate":
            market_read["conclusion"] = "selective_continuation_only"
        continuation_judgments = [
            {
                **item,
                "confidence": min(item["confidence"], profile.max_confidence),
            }
            for item in continuation_judgments
        ]
    else:
        continuation_judgments = [
            {
                **item,
                "confidence": min(item["confidence"], profile.max_confidence),
            }
            for item in continuation_judgments
        ]
    if profile.constraint_reason:
        risk_controls = profile.constraint_reason + risk_controls
    if input_warnings:
        risk_controls = risk_controls + input_warnings

    output: Evening55Output = {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "model": actual_model or "structured_route_unknown",
        "execution": "deterministic automation from structured observation policy",
        "input_path": str(context.input_path),
        "input_stage": daily_stage(context.payload),
        "input_degradation_level": str(context.payload.get("degradation_level", "unknown")),
        "deterministic_baseline_ready": baseline_ready(context.payload),
        "analysis_status": "usable_for_observation",
        "accuracy_mode": profile.mode,
        "confidence_grade": profile.confidence_grade,
        "abstain_reason": profile.constraint_reason if profile.mode == "abstain" else [],
        "action_boundary": {
            "trading_action_allowed": False,
            "allowed_use": "next_day_observation_and_validation",
            "blocked_paths": ["BUY", "AUTO_PASS", "AI Gate", "stock_pipeline"],
        },
        "market_read": market_read,
        "evidence_digest": evidence_digest,
        "continuation_judgments": continuation_judgments,
        "key_samples": key_samples,
        "next_day_checkpoints": next_day_checkpoints,
        "risk_controls": risk_controls,
        "input_warnings": input_warnings,
    }
    free_text_payload = {
        "market_read": output["market_read"],
        "evidence_digest": output["evidence_digest"],
        "continuation_judgments": output["continuation_judgments"],
        "key_samples": output["key_samples"],
        "next_day_checkpoints": output["next_day_checkpoints"],
        "risk_controls": output["risk_controls"],
        "input_warnings": output["input_warnings"],
    }
    forbidden_hits = scan_forbidden_review_output(json.dumps(free_text_payload, ensure_ascii=False))
    if forbidden_hits:
        return deterministic_observation_output(
            context,
            f"structured model output contains {len(forbidden_hits)} forbidden review term(s)",
            actual_model or "deterministic_fallback",
        )
    return output


def render_markdown(output: Evening55Output) -> str:
    lines: list[str] = []
    lines.append(f"# 数据港 5.5 分析 | {iso_date(output['date'])}")
    lines.append("")
    lines.append(
        f"> generated_at=`{output['generated_at']}` model=`{output['model']}` "
        f"input_stage=`{output['input_stage']}` input_degradation=`{output['input_degradation_level']}` "
        f"accuracy_mode=`{output['accuracy_mode']}` confidence_grade=`{output['confidence_grade']}`"
    )
    lines.append("")
    lines.append("## 总结论")
    conclusion_text = {
        "strong_continuation_candidate": "存在相对明确的主线延续候选，但仍需次日早盘验证。",
        "selective_continuation_only": "只能做选择性延续观察，不支持全面扩散判断。",
        "no_strong_continuation_claim": "不能给出强延续判断，只能给出条件观察判断。",
        "risk_only": "当前以风险观察为主，不抬高次日延续预期。",
    }.get(output["market_read"]["conclusion"], output["market_read"]["conclusion"])
    lines.append(
        f"- 结论：{conclusion_text}"
    )
    lines.append(
        f"- 市场强度：`{output['market_read']['label']}`，score=`{output['market_read']['score']:.1f}`。"
    )
    lines.append(f"- 定性依据：{' ; '.join(output['market_read']['drivers']) or '证据不足。'}")
    if output["abstain_reason"]:
        lines.append(f"- 弃权原因：{'；'.join(output['abstain_reason'])}")
    lines.append("- 动作边界：本分析只用于次日观察和验证，不接入交易动作、自动放行、AI闸门或选股管线。")
    lines.append("")
    lines.append("## 证据摘要")
    for row in output["evidence_digest"]["close_summary"]:
        lines.append(f"- 收盘结构：{row}")
    for row in output["evidence_digest"]["diffusion_focus"]:
        lines.append(f"- 扩散方向：{row}")
    for row in output["evidence_digest"]["minute_rhythm"]:
        lines.append(f"- 分钟节奏：{row}")
    for row in output["evidence_digest"]["position_context"]:
        lines.append(f"- 持仓快照：{row}")
    for row in output["evidence_digest"]["data_health"]:
        lines.append(f"- 数据健康：{row}")
    if not any(output["evidence_digest"].values()):
        lines.append("- 当前缺少可稳定提炼的证据摘要。")
    lines.append("")
    lines.append("## 持续性判断")
    if output["continuation_judgments"]:
        for row in output["continuation_judgments"]:
            lines.append(
                f"- `{row['name']}`：{row['classification']}，置信度 `{row['confidence']:.2f}`。"
            )
            lines.append(f"  正面证据：{'；'.join(row['positive_evidence']) or '无。'}")
            lines.append(f"  负面证据：{'；'.join(row['negative_evidence']) or '无。'}")
    else:
        lines.append("- 当前没有稳定的持续性方向，只保留风险和验证清单。")
    lines.append("")
    lines.append("## 关键样本复盘")
    if output["key_samples"]:
        for row in output["key_samples"]:
            lines.append(f"- `{row['name']}`：{row['source_role']}。")
            lines.append(f"  用途：{row['use']}")
            lines.append(f"  限制：{row['limitation']}")
    else:
        lines.append("- 当前没有可独立抬升为次日主观察锚的样本。")
    lines.append("")
    lines.append("## 次日验证条件")
    for row in output["next_day_checkpoints"]:
        lines.append(f"- `{row['time']}`：{row['check']}")
    lines.append("")
    lines.append("## 风险控制")
    for row in output["risk_controls"]:
        lines.append(f"- {row}")
    markdown_text = "\n".join(lines)
    assert_review_output_allowed(markdown_text)
    return markdown_text


def push_title(date_key: str) -> str:
    return f"🌙 数据港晚间AI | {iso_date(date_key)}"


def compact_push_body(output: Evening55Output, paths: dict[str, str]) -> str:
    market_read = output["market_read"]
    lines: list[str] = [
        f"# 数据港晚间AI {iso_date(output['date'])}",
        "",
        f"- 状态：`{output['analysis_status']}`",
        f"- 置信档：`{output['confidence_grade']}`",
        f"- 市场判断：`{market_read['label']}` score=`{market_read['score']:.1f}`",
        f"- 结论：{market_read['conclusion']}",
    ]
    drivers = market_read.get("drivers", [])
    if drivers:
        lines.append(f"- 依据：{'；'.join(str(item) for item in drivers[:3])}")

    continuation = output.get("continuation_judgments", [])
    if continuation:
        lines.append("")
        lines.append("## 延续观察")
        for row in continuation[:3]:
            lines.append(
                f"- {row['name']}：{row['classification']}，置信 `{row['confidence']:.2f}`"
            )

    key_samples = output.get("key_samples", [])
    if key_samples:
        lines.append("")
        lines.append("## 关键样本复盘")
        for row in key_samples[:2]:
            lines.append(
                f"- {row['name']} / {row['source_role']}：用途={row['use']}；"
                f"确认={row['confirm_condition']}；失效={row['invalidate_condition']}"
            )

    position_context = output.get("evidence_digest", {}).get("position_context", [])
    if position_context:
        lines.append("")
        lines.append("## 持仓快照")
        for row in position_context[:3]:
            lines.append(f"- {row}")

    checkpoints = output.get("next_day_checkpoints", [])
    if checkpoints:
        lines.append("")
        lines.append("## 次日验证")
        for row in checkpoints[:4]:
            lines.append(f"- {row['time']}：{row['check']}")

    risk_controls = output.get("risk_controls", [])
    if risk_controls:
        lines.append("")
        lines.append("## 风险控制")
        for row in risk_controls[:4]:
            lines.append(f"- {row}")

    lines.append("")
    lines.append(f"完整报告：{paths['markdown_path']}")
    body = "\n".join(lines)
    assert_review_output_allowed(body)
    if len(body) <= 1800:
        return body
    compact_body = f"{body[:1700].rstrip()}\n\n内容较长，完整报告：{paths['markdown_path']}"
    assert_review_output_allowed(compact_body)
    return compact_body


def write_outputs(output: Evening55Output, markdown_text: str) -> dict[str, str]:
    md_path = markdown_path(output["date"])
    json_path = summary_path(output["date"])
    atomic_write_text(md_path, markdown_text)
    ok = safe_json_save(str(json_path), output, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save data harbor 55 summary: {json_path}")
    return {"markdown_path": str(md_path), "summary_path": str(json_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    context = load_context(date_key)
    output = build_analysis(context)
    markdown_text = render_markdown(output)
    push_ok = None
    if args.write:
        paths = write_outputs(output, markdown_text)
        gateway_outputs = write_data_harbor_gateway_outputs(
            date_key=date_key,
            session="evening_55",
            generated_at=str(output.get("generated_at", "")),
            markdown_path=paths["markdown_path"],
            summary_path=paths["summary_path"],
            diagnostic_context={
                "session": "evening_55",
                "analysis_status": output.get("analysis_status", "unknown"),
                "confidence_grade": output.get("confidence_grade", "unknown"),
            },
        )
        if args.push:
            push_ok = push_wechat(
                push_title(date_key),
                compact_push_body(output, paths),
                module=MODULE,
            )
        write_task_status(
            "success"
            if output["analysis_status"] == "usable_for_observation" and (push_ok is None or push_ok)
            else "partial_success",
            f"built data harbor 5.5 analysis for {date_key}",
            markdown_path=paths["markdown_path"],
            summary_path=paths["summary_path"],
            production_gateway_path=gateway_outputs["decision_path"],
            production_gateway_level=gateway_outputs["decision"]["computed_level"],
            production_gateway_fail_closed=gateway_outputs["decision"]["fail_closed"],
            session="evening_55",
            analysis_status=output["analysis_status"],
            push_requested=bool(args.push),
            push_ok=push_ok,
        )
        print(json.dumps(paths, ensure_ascii=False))
        return 0
    print(markdown_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
