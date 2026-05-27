#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only afternoon judgment from midday Data Harbor review."""

from __future__ import annotations

import argparse
import json
import re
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


SCHEMA_VERSION = "data_harbor_midday_55_analysis_v1"
MODULE = "DataHarborMidday55Analysis"
MIDDAY_MODEL_CHAIN: tuple[tuple[str, str], ...] = (
    ("deepseek", "deepseek-chat"),
    ("qwen", "qwen-max"),
    ("kimi", "kimi-k2.5"),
)


class AfternoonScenario(TypedDict):
    probability: int
    label: str
    scenario: str
    favored_themes: list[str]
    risk_themes: list[str]
    trigger: str
    invalidation: str
    note: str


class Midday55Summary(TypedDict):
    conclusion: str
    market_strength: str
    evidence: str


class Midday55Output(TypedDict):
    schema_version: str
    date: str
    generated_at: str
    model: str
    input_path: str
    input_degradation_level: str
    deterministic_baseline_ready: bool
    analysis_status: str
    accuracy_mode: str
    confidence_grade: str
    abstain_reason: list[str]
    action_boundary: dict[str, Any]
    market_read: Midday55Summary
    high_probability_judgment: AfternoonScenario
    mid_probability_judgment: AfternoonScenario
    low_probability_judgment: AfternoonScenario
    key_samples: list[dict[str, str]]
    checkpoints: list[str]
    risk_controls: list[str]
    input_warnings: list[str]


@dataclass(frozen=True)
class Midday55Context:
    date_key: str
    generated_at: str
    input_path: Path
    payload: dict[str, Any]


@dataclass(frozen=True)
class MiddayAccuracyProfile:
    mode: str
    confidence_grade: str
    constraint_reason: list[str]
    high_cap: int
    mid_cap: int
    low_cap: int


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build DeepSeek V4 Pro afternoon judgment from midday Data Harbor review.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args(list(argv))


def midday_review_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_midday_review_{date_key}.json"


def markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_midday_55_analysis_{date_key}.md"


def summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_midday_55_analysis_{date_key}.json"


def load_context(date_key: str) -> Midday55Context:
    input_path = midday_review_path(date_key)
    if not input_path.exists():
        raise FileNotFoundError(f"missing midday review input: {input_path}")
    with input_path.open("r", encoding="utf-8") as file_obj:
        payload = json.load(file_obj)
    if not isinstance(payload, dict):
        raise ValueError(f"invalid midday review payload: {input_path}")
    return Midday55Context(
        date_key=date_key,
        generated_at=datetime.now().isoformat(timespec="seconds"),
        input_path=input_path,
        payload=payload,
    )


def midday_accuracy_profile(payload: dict[str, Any]) -> MiddayAccuracyProfile:
    warnings = [str(item) for item in payload.get("warnings", [])]
    morning_window = normalize_object_like(payload.get("morning_window", {}))
    reasons: list[str] = []
    baseline_ready = bool(payload.get("baseline_ready", False))
    degradation_level = str(payload.get("degradation_level", "unknown"))
    noon_window_complete = bool(morning_window.get("noon_window_complete", False))
    after_close_replay = bool(morning_window.get("after_close_replay", False))
    if not baseline_ready:
        reasons.append("baseline_ready=false")
    if degradation_level == "degraded":
        reasons.append("degradation=degraded")
    if not noon_window_complete:
        reasons.append("午间窗口未完整覆盖到 11:30")
    if after_close_replay:
        reasons.append("当前样本属于盘后回放，不是真实 11:35 留痕")
    if len(warnings) >= 3:
        reasons.append("输入警告过多")
    if reasons:
        return MiddayAccuracyProfile(
            mode="abstain",
            confidence_grade="low",
            constraint_reason=reasons,
            high_cap=35,
            mid_cap=25,
            low_cap=20,
        )
    if len(warnings) >= 1:
        return MiddayAccuracyProfile(
            mode="guarded",
            confidence_grade="medium",
            constraint_reason=["午间证据存在缺口，只保留条件观察。"],
            high_cap=55,
            mid_cap=40,
            low_cap=25,
        )
    return MiddayAccuracyProfile(
        mode="normal",
        confidence_grade="high",
        constraint_reason=[],
        high_cap=75,
        mid_cap=55,
        low_cap=30,
    )


def build_compact_brief(payload: dict[str, Any]) -> dict[str, Any]:
    themes = []
    for row in payload.get("themes", [])[:3]:
        themes.append(
            {
                "name": str(row.get("name", "")),
                "confidence": float(row.get("confidence", 0.0)),
                "source_mix": str(row.get("source_mix", "")),
                "keyword": str(row.get("representative_keyword", "")),
            }
        )
    samples = []
    for row in payload.get("samples", [])[:2]:
        samples.append(
            {
                "name": str(row.get("name", "")),
                "role": str(row.get("role", "")),
                "theme": str(row.get("theme", "")),
            }
        )
    health = []
    for row in payload.get("health_rows", [])[:5]:
        health.append(
            {
                "label": str(row.get("label", "")),
                "tier": str(row.get("tier", "")),
                "ready": bool(row.get("ready", False)),
            }
        )
    morning_window = payload.get("morning_window", {})
    return {
        "degradation_level": str(payload.get("degradation_level", "unknown")),
        "baseline_ready": bool(payload.get("baseline_ready", False)),
        "morning_window": {
            "interpretation": str(morning_window.get("interpretation", "")),
            "return_pct": float(morning_window.get("return_pct", 0.0)),
            "noon_window_complete": bool(morning_window.get("noon_window_complete", False)),
            "after_close_replay": bool(morning_window.get("after_close_replay", False)),
        },
        "themes": themes,
        "samples": samples,
        "health": health,
        "warnings": [str(item) for item in payload.get("warnings", [])[:5]],
    }


def compact_brief_text(payload: dict[str, Any]) -> str:
    brief = build_compact_brief(payload)
    window = brief["morning_window"]
    theme_text = "; ".join(
        f"{row['name']}@{row['confidence']:.2f}|{row['source_mix']}|{row['keyword']}"
        for row in brief["themes"]
    ) or "none"
    sample_text = "; ".join(
        f"{row['name']}|{row['role']}|{row['theme']}" for row in brief["samples"]
    ) or "none"
    health_text = "; ".join(
        f"{row['label']}:{'ready' if row['ready'] else 'not_ready'}:{row['tier']}" for row in brief["health"]
    ) or "none"
    warning_text = " | ".join(brief["warnings"]) or "none"
    return (
        f"degradation={brief['degradation_level']}; baseline_ready={brief['baseline_ready']}; "
        f"window={window['interpretation']} return={window['return_pct']:+.2f}% "
        f"complete={window['noon_window_complete']} replay={window['after_close_replay']}; "
        f"themes={theme_text}; samples={sample_text}; health={health_text}; warnings={warning_text}"
    )


def key_samples_from_payload(payload: dict[str, Any]) -> list[dict[str, str]]:
    samples: list[dict[str, str]] = []
    for row in payload.get("samples", [])[:2]:
        if not isinstance(row, dict):
            continue
        samples.append(
            {
                "name": str(row.get("name", "")),
                "role": str(row.get("role", "")),
                "theme": str(row.get("theme", "")),
                "trigger": str(row.get("trigger", "")),
                "midday": str(row.get("midday", "")),
                "afternoon": str(row.get("afternoon", "")),
            }
        )
    return samples


def position_lines_from_payload(payload: dict[str, Any]) -> list[str]:
    section = normalize_object_like(payload.get("position_section", {}))
    if section.get("enabled") is not True:
        return []
    rows = []
    for item in section.get("items", [])[:4]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        code = str(item.get("code", "")).strip()
        quantity = str(item.get("quantity", "")).strip()
        price = str(item.get("recent_weighted_buy_price", "")).strip()
        script = "前瞻有覆盖" if bool(item.get("script_covered")) else "前瞻未覆盖"
        if name:
            rows.append(f"{name}({code}) 数量={quantity} 成本={price}，{script}")
    return rows


def observation_checkpoints_from_payload(payload: dict[str, Any]) -> list[str]:
    window = normalize_object_like(payload.get("morning_window", {}))
    ecology = normalize_object_like(payload.get("market_ecology", {}))
    gate = normalize_object_like(payload.get("gate_decisions", {}))
    checkpoints = [
        f"13:00-13:15 先看市场代理是否修复上午弱势：上午代理涨跌={window.get('return_pct', '未知')}%，结构={window.get('interpretation', '未知')}。",
        f"13:30 检查 KPL 生态是否继续中性偏弱：涨停={ecology.get('limit_up_count', '未知')}，负反馈={ecology.get('negative_feedback_count', '未知')}，强势={ecology.get('strong_count', '未知')}，高度={ecology.get('high_board_count', '未知')}。",
        f"14:00 检查持仓股是否明显弱于市场代理：{'; '.join(position_lines_from_payload(payload)[:2]) or '当前没有可读持仓快照'}。",
        f"14:30 收口前确认 gate 仍未放开：market={gate.get('market_level', 'unknown')}，theme={gate.get('theme_level', 'unknown')}，stock_watch={gate.get('stock_watch', 'unknown')}。",
    ]
    return checkpoints


def abstain_scenarios_from_payload(payload: dict[str, Any]) -> tuple[AfternoonScenario, AfternoonScenario, AfternoonScenario]:
    window = normalize_object_like(payload.get("morning_window", {}))
    ecology = normalize_object_like(payload.get("market_ecology", {}))
    positions = position_lines_from_payload(payload)
    no_probability_note = "no_probability_due_abstain"
    high: AfternoonScenario = {
        "probability": 0,
        "label": "下午主观察",
        "scenario": f"上午市场代理为{window.get('interpretation', '未知')}，涨跌={window.get('return_pct', '未知')}%，下午先验证是否修复弱势，而不是给方向性判断。",
        "favored_themes": [],
        "risk_themes": ["无稳定主线"],
        "trigger": "13:00-13:15 市场代理转强、量能改善，才允许把观察从防守切到条件跟踪。",
        "invalidation": "市场代理继续走弱，或 KPL 负反馈扩散。",
        "note": no_probability_note,
    }
    mid: AfternoonScenario = {
        "probability": 0,
        "label": "下午条件观察",
        "scenario": f"KPL 午间读数：涨停={ecology.get('limit_up_count', '未知')}，负反馈={ecology.get('negative_feedback_count', '未知')}，强势={ecology.get('strong_count', '未知')}，高度={ecology.get('high_board_count', '未知')}；只观察生态是否从中性震荡转强。",
        "favored_themes": [],
        "risk_themes": [],
        "trigger": "涨停数增加、负反馈不扩散、强势数回升时，才记录为下午承接改善。",
        "invalidation": "负反馈继续上升，或连板高度/强势数继续回落。",
        "note": no_probability_note,
    }
    low: AfternoonScenario = {
        "probability": 0,
        "label": "持仓风险观察",
        "scenario": f"持仓快照已读取：{'; '.join(positions) or '无可读持仓'}。下午只做相对强弱跟踪，不输出操作判断。",
        "favored_themes": [],
        "risk_themes": [],
        "trigger": "持仓股明显强于市场代理且没有单票破位式走弱时，记录为抗跌。",
        "invalidation": "持仓股弱于市场代理，或放量下行扩大。",
        "note": no_probability_note,
    }
    return high, mid, low


def build_prompt(context: Midday55Context) -> str:
    payload = context.payload
    profile = midday_accuracy_profile(payload)
    compact_text = compact_brief_text(payload)
    return (
        "请基于下面午间摘要输出一个 json object，字段固定为 "
        "market_read, high_probability_judgment, mid_probability_judgment, "
        "low_probability_judgment, checkpoints, risk_controls。"
        f"只做下午观察，不接交易。accuracy_mode={profile.mode}，高概率上限<={profile.high_cap}。"
        "即使 accuracy_mode=abstain，也必须输出具体下午观察项，不允许输出 0% 空模板。"
        f"午间摘要: {compact_text}"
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


def clamp_probability(value: Any, upper_bound: int) -> int:
    try:
        probability = int(value)
    except (TypeError, ValueError):
        probability = 0
    if probability < 0:
        return 0
    if probability > upper_bound:
        return upper_bound
    return probability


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
        return [str(item) for item in value if str(item)]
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
                return [str(item) for item in parsed if str(item)]
        return [text]
    return []


def normalize_scenario(value: dict[str, Any], upper_bound: int, default_label: str) -> AfternoonScenario:
    payload = normalize_object_like(value)
    favored = normalize_string_list(payload.get("favored_themes", []))
    risks = normalize_string_list(payload.get("risk_themes", []))
    scenario_text = payload.get("scenario")
    if not isinstance(scenario_text, str) or not scenario_text.strip():
        scenario_text = str(payload.get("text", "证据不足"))
    trigger_text = payload.get("trigger")
    if not isinstance(trigger_text, str) or not trigger_text.strip():
        trigger_text = "证据不足时不放大预判。"
    invalidation_text = payload.get("invalidation")
    if not isinstance(invalidation_text, str) or not invalidation_text.strip():
        invalidation_text = "核心证据继续缺失。"
    note_text = payload.get("note")
    if not isinstance(note_text, str):
        note_text = ""
    probability = clamp_probability(payload.get("probability", 0), upper_bound)
    if probability == 0:
        match = re.search(r'(\d{1,3})\s*%', scenario_text)
        if match:
            probability = clamp_probability(int(match.group(1)), upper_bound)
    if probability == 0 and scenario_text != "证据不足":
        fallback_map = {
            "下午高概率场景": min(55, upper_bound),
            "下午中概率场景": min(40, upper_bound),
            "下午低概率风险场景": min(25, upper_bound),
        }
        probability = fallback_map.get(default_label, 0)
    return {
        "probability": probability,
        "label": str(payload.get("label", default_label)),
        "scenario": scenario_text,
        "favored_themes": favored,
        "risk_themes": risks,
        "trigger": trigger_text,
        "invalidation": invalidation_text,
        "note": note_text,
    }


def failure_output(context: Midday55Context, reason: str) -> Midday55Output:
    warnings = [str(item) for item in context.payload.get("warnings", [])]
    profile = midday_accuracy_profile(context.payload)
    return {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "model": "route_unavailable",
        "input_path": str(context.input_path),
        "input_degradation_level": str(context.payload.get("degradation_level", "unknown")),
        "deterministic_baseline_ready": bool(context.payload.get("baseline_ready", False)),
        "analysis_status": "unavailable",
        "accuracy_mode": profile.mode,
        "confidence_grade": profile.confidence_grade,
        "abstain_reason": profile.constraint_reason if profile.mode == "abstain" else [],
        "action_boundary": {
            "trading_action_allowed": False,
            "scope": "午间观察和下午验证",
        },
        "market_read": {
            "conclusion": f"5.5 分析未成功生成：{reason}",
            "market_strength": "证据不足",
            "evidence": "保留午间确定性复盘原文，不追加 AI 场景外推。",
        },
        "key_samples": key_samples_from_payload(context.payload),
        "high_probability_judgment": {
            "probability": 0,
            "label": "下午高概率场景",
            "scenario": "AI 分析未成功生成。",
            "favored_themes": [],
            "risk_themes": [],
            "trigger": "待 5.5 分析成功后再看。",
            "invalidation": "当前不可用。",
            "note": "保持只读边界。",
        },
        "mid_probability_judgment": {
            "probability": 0,
            "label": "下午中概率场景",
            "scenario": "AI 分析未成功生成。",
            "favored_themes": [],
            "risk_themes": [],
            "trigger": "待 5.5 分析成功后再看。",
            "invalidation": "当前不可用。",
            "note": "保持只读边界。",
        },
        "low_probability_judgment": {
            "probability": 0,
            "label": "下午低概率风险场景",
            "scenario": "AI 分析未成功生成。",
            "favored_themes": [],
            "risk_themes": [],
            "trigger": "待 5.5 分析成功后再看。",
            "invalidation": "当前不可用。",
            "note": "保持只读边界。",
        },
        "checkpoints": ["13:10 先按午间确定性复盘原文观察。"] if warnings else [],
        "risk_controls": ["不把 AI 缺席伪装成高概率结论。"] + profile.constraint_reason + warnings,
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


def build_analysis(context: Midday55Context) -> Midday55Output:
    prompt = build_prompt(context)
    raw_text, actual_model = call_structured_review(prompt, 1600)
    if not raw_text:
        route_text = " -> ".join(f"{provider}:{model}" for provider, model in MIDDAY_MODEL_CHAIN)
        return failure_output(context, f"all structured models unavailable: {route_text}")
    try:
        parsed = parse_json_object(raw_text)
    except ValueError as exc:
        return failure_output(context, str(exc))
    profile = midday_accuracy_profile(context.payload)
    market_read = normalize_object_like(parsed.get("market_read", {}))
    high = normalize_scenario(parsed.get("high_probability_judgment", {}), profile.high_cap, "下午高概率场景")
    mid = normalize_scenario(parsed.get("mid_probability_judgment", {}), profile.mid_cap, "下午中概率场景")
    low = normalize_scenario(parsed.get("low_probability_judgment", {}), profile.low_cap, "下午低概率风险场景")
    checkpoints = normalize_string_list(parsed.get("checkpoints", []))
    risk_controls = normalize_string_list(parsed.get("risk_controls", []))
    input_warnings = [str(item) for item in context.payload.get("warnings", [])]
    if profile.mode == "abstain":
        market_read["conclusion"] = (
            "午间证据不足以给方向性预判，但仍输出下午观察清单。"
        )
        high, mid, low = abstain_scenarios_from_payload(context.payload)
        checkpoints = observation_checkpoints_from_payload(context.payload)
        risk_controls = [
            "证据降级时只记录验证结果，不输出方向性判断。",
            "午后若市场代理继续弱于上午，不把单点反弹写成主线修复。",
            "持仓快照只作相对强弱跟踪，不接入交易动作。",
        ]
    elif profile.mode == "guarded" and not checkpoints:
        checkpoints = ["13:10 先观察最强主题是否扩板，再决定是否继续跟踪。"]
    if not risk_controls:
        risk_controls = ["保持只读边界，不把午间观察外推成交易动作。"]
    if profile.constraint_reason:
        risk_controls = profile.constraint_reason + risk_controls
    if input_warnings:
        risk_controls = risk_controls + input_warnings

    return {
        "schema_version": SCHEMA_VERSION,
        "date": context.date_key,
        "generated_at": context.generated_at,
        "model": actual_model or "structured_route_unknown",
        "input_path": str(context.input_path),
        "input_degradation_level": str(context.payload.get("degradation_level", "unknown")),
        "deterministic_baseline_ready": bool(context.payload.get("baseline_ready", False)),
        "analysis_status": "success",
        "accuracy_mode": profile.mode,
        "confidence_grade": profile.confidence_grade,
        "abstain_reason": profile.constraint_reason if profile.mode == "abstain" else [],
        "action_boundary": {
            "trading_action_allowed": False,
            "scope": "午间观察和下午验证",
            "blocked_paths": ["BUY", "AUTO_PASS", "AI Gate", "stock_pipeline"],
        },
        "market_read": {
            "conclusion": str(market_read.get("conclusion") or market_read.get("text") or "只能做条件观察。"),
            "market_strength": str(market_read.get("market_strength", "证据不足")),
            "evidence": str(market_read.get("evidence", "午间证据不足。")),
        },
        "high_probability_judgment": high,
        "mid_probability_judgment": mid,
        "low_probability_judgment": low,
        "key_samples": key_samples_from_payload(context.payload),
        "checkpoints": checkpoints,
        "risk_controls": risk_controls,
        "input_warnings": input_warnings,
    }


def render_markdown(output: Midday55Output) -> str:
    lines: list[str] = []
    lines.append(f"# 数据港午间 5.5 分析 | {iso_date(output['date'])}")
    lines.append("")
    lines.append(
        f"> generated_at=`{output['generated_at']}` model=`{output['model']}` "
        f"input_degradation=`{output['input_degradation_level']}` analysis_status=`{output['analysis_status']}` "
        f"accuracy_mode=`{output['accuracy_mode']}` confidence_grade=`{output['confidence_grade']}`"
    )
    lines.append("")
    lines.append("## 总结论")
    lines.append(f"- 结论：{output['market_read']['conclusion']}")
    lines.append(f"- 市场强度：`{output['market_read']['market_strength']}`。")
    lines.append(f"- 定性依据：{output['market_read']['evidence']}")
    if output["abstain_reason"]:
        lines.append(f"- 弃权原因：{'；'.join(output['abstain_reason'])}")
    lines.append("- 动作边界：本分析只用于下午观察和验证，不接入 `BUY / AUTO_PASS / AI Gate / stock_pipeline`。")
    lines.append("")
    lines.append("## 下午高概率预判")
    lines.extend(render_scenario(output["high_probability_judgment"]))
    lines.append("")
    lines.append("## 下午中概率预判")
    lines.extend(render_scenario(output["mid_probability_judgment"]))
    lines.append("")
    lines.append("## 下午低概率风险")
    lines.extend(render_scenario(output["low_probability_judgment"]))
    lines.append("")
    lines.append("## 关键样本复盘")
    key_samples = output.get("key_samples", [])
    if key_samples:
        for row in key_samples:
            lines.append(f"- `{row['name']}` / {row['role']} / 主题=`{row['theme']}`：")
            lines.append(f"  触发逻辑：{row['trigger']}")
            lines.append(f"  午盘观察：{row['midday']}")
            lines.append(f"  下午要看：{row['afternoon']}")
    else:
        lines.append("- 当前没有可写入 AI 复盘的关键样本。")
    lines.append("")
    lines.append("## 下午验证条件")
    for row in output["checkpoints"]:
        lines.append(f"- {row}")
    lines.append("")
    lines.append("## 风险控制")
    for row in output["risk_controls"]:
        lines.append(f"- {row}")
    return "\n".join(lines)


def render_scenario(scenario: AfternoonScenario) -> list[str]:
    favored = "、".join(scenario["favored_themes"]) if scenario["favored_themes"] else "无明确受益方向"
    risks = "、".join(scenario["risk_themes"]) if scenario["risk_themes"] else "无额外重点风险方向"
    probability_text = "不评级" if scenario["note"] == "no_probability_due_abstain" else f"{scenario['probability']}%"
    note_text = "证据降级，不给概率，只给验证项。" if scenario["note"] == "no_probability_due_abstain" else (scenario["note"] or "无")
    return [
        f"- `{scenario['label']}`：概率 `{probability_text}`。",
        f"  场景：{scenario['scenario']}",
        f"  受益方向：{favored}",
        f"  风险方向：{risks}",
        f"  触发条件：{scenario['trigger']}",
        f"  失效条件：{scenario['invalidation']}",
        f"  备注：{note_text}",
    ]


def push_title(date_key: str) -> str:
    return f"🛰️ 午间观察AI | {iso_date(date_key)}"


def compact_push_body(output: Midday55Output, paths: dict[str, str]) -> str:
    lines: list[str] = [
        f"# 午间观察AI {iso_date(output['date'])}",
        "",
        f"- 状态: {output['analysis_status']} / {output['confidence_grade']}",
        f"- 结论: {output['market_read']['conclusion']}",
        f"- 强度: {output['market_read']['market_strength']}",
        f"- 证据: {output['market_read']['evidence']}",
        "",
        "## 高概率场景",
    ]
    lines.extend(render_scenario(output["high_probability_judgment"]))
    key_samples = output.get("key_samples", [])
    if key_samples:
        lines.append("")
        lines.append("## 关键样本复盘")
        for row in key_samples[:2]:
            lines.append(
                f"- {row['name']} / {row['role']} / {row['theme']}："
                f"{row['trigger']} 下午看：{row['afternoon']}"
            )
    if output["checkpoints"]:
        lines.append("")
        lines.append("## 下午验证")
        for row in output["checkpoints"][:4]:
            lines.append(f"- {row}")
    if output["risk_controls"]:
        lines.append("")
        lines.append("## 风控")
        for row in output["risk_controls"][:4]:
            lines.append(f"- {row}")
    lines.append("")
    lines.append(f"完整报告: {paths['markdown_path']}")
    text = "\n".join(lines)
    max_chars = 1800
    if len(text) > max_chars:
        text = text[: max_chars - 80].rstrip() + f"\n\n...完整报告: {paths['markdown_path']}"
    return text


def write_outputs(output: Midday55Output, markdown_text: str) -> dict[str, str]:
    md_path = markdown_path(output["date"])
    json_path = summary_path(output["date"])
    atomic_write_text(md_path, markdown_text)
    ok = safe_json_save(str(json_path), output, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save midday 5.5 summary: {json_path}")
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
            session="midday_55",
            generated_at=str(output.get("generated_at", "")),
            markdown_path=paths["markdown_path"],
            summary_path=paths["summary_path"],
            diagnostic_context={
                "session": "midday_55",
                "analysis_status": output.get("analysis_status", "unknown"),
                "confidence_grade": output.get("confidence_grade", "unknown"),
            },
        )
        if args.push:
            push_ok = push_wechat(
                push_title(date_key),
                compact_push_body(output, paths),
                module=MODULE,
                short=f"午间观察AI {iso_date(date_key)}: {output['market_read']['conclusion'][:60]}",
            )
        write_task_status(
            "success"
            if output["analysis_status"] == "success" and (push_ok is None or push_ok)
            else "partial_success",
            f"built data harbor midday 5.5 analysis for {date_key}",
            markdown_path=paths["markdown_path"],
            summary_path=paths["summary_path"],
            production_gateway_path=gateway_outputs["decision_path"],
            production_gateway_level=gateway_outputs["decision"]["computed_level"],
            production_gateway_fail_closed=gateway_outputs["decision"]["fail_closed"],
            session="midday_55",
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
