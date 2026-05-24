#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the Data Harbor 5.5 observation analysis from the daily review JSON."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
sys.path.insert(0, str(BASE_PATH))

from jaeger_core import safe_json_save
from yoga_runtime import write_task_status


SCHEMA_VERSION = "data_harbor_55_analysis_v1"


class AnalysisPaths(TypedDict):
    markdown_path: str
    summary_path: str


class AnalysisInput(TypedDict):
    date: str
    generated_at: str
    stage: str
    degradation_level: str
    deterministic_baseline_ready: bool
    market_strength: dict[str, Any]
    continuation: list[dict[str, Any]]
    samples: list[dict[str, Any]]
    scenarios: list[dict[str, Any]]
    warnings: list[str]
    kpl_supplement: dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Data Harbor 5.5 observation analysis.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def current_date_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def resolve_date_key(raw_date: str | None) -> str:
    if raw_date:
        if len(raw_date) != 8 or not raw_date.isdigit():
            raise ValueError(f"invalid date key: {raw_date}")
        return raw_date
    return current_date_key()


def iso_date(date_key: str) -> str:
    return f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"


def review_summary_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"


def analysis_json_path(date_key: str) -> Path:
    return TRACK_PATH / f"data_harbor_55_analysis_{date_key}.json"


def analysis_markdown_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"data_harbor_55_analysis_{date_key}.md"


def load_review_summary(date_key: str) -> AnalysisInput:
    path = review_summary_path(date_key)
    if not path.exists():
        raise FileNotFoundError(f"data harbor daily review summary missing: {path}")
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"data harbor daily review summary must be a JSON object: {path}")
    return data  # type: ignore[return-value]


def amount_text_from_reason(reason: str, marker: str) -> str:
    for segment in reason.split("；"):
        if marker in segment:
            return segment.replace(marker, "").strip()
    return "未知"


def classification_code(label: str) -> str:
    if label == "延续候选":
        return "continuation_candidate"
    if label == "分歧候选":
        return "divergence_candidate"
    if label == "风险候选":
        return "risk_candidate"
    return "watch_candidate"


def judgment_priority(classification: str, index: int) -> str:
    if classification == "divergence_candidate" and index == 0:
        return "primary_watch"
    if classification == "divergence_candidate":
        return "bridge_watch"
    if classification == "risk_candidate":
        return "risk_watch"
    return "watch"


def sample_role_code(role: str) -> str:
    if "锚" in role:
        return "market_anchor"
    if "持续性" in role:
        return "bridge_sample"
    if "风险" in role:
        return "risk_sample"
    return "watch_sample"


def positive_evidence_from_item(item: dict[str, Any]) -> list[str]:
    reason = str(item.get("reason", ""))
    positives: list[str] = []
    for marker in ("当日涨停家数", "主买净额", "板块换手"):
        value = amount_text_from_reason(reason, marker)
        if value != "未知" and not value.startswith("-"):
            positives.append(f"{marker}{value}")
    return positives


def negative_evidence_from_item(item: dict[str, Any]) -> list[str]:
    reason = str(item.get("reason", ""))
    negatives: list[str] = []
    for segment in reason.split("；"):
        if "<=" in segment or "主买净额 -" in segment:
            negatives.append(segment)
    return negatives


def build_continuation_judgments(review: AnalysisInput) -> list[dict[str, Any]]:
    market_label = str(review.get("market_strength", {}).get("label", "未知"))
    judgments: list[dict[str, Any]] = []
    for index, item in enumerate(review.get("continuation", [])):
        classification = classification_code(str(item.get("classification", "")))
        positives = positive_evidence_from_item(item)
        negatives = negative_evidence_from_item(item)
        if market_label in {"弱", "偏弱"}:
            negatives.append(f"market_strength={market_label}")
        judgments.append(
            {
                "name": str(item.get("name", "未知方向")),
                "classification": classification,
                "confidence": float(item.get("confidence", 0.0) or 0.0),
                "priority": judgment_priority(classification, index),
                "positive_evidence": positives,
                "negative_evidence": negatives,
                "confirm_condition": item.get("confirm_condition", {}),
                "invalidate_condition": item.get("invalidate_condition", {}),
            }
        )
    return judgments


def markdown_classification_label(classification: str) -> str:
    if classification == "continuation_candidate":
        return "延续候选"
    if classification == "divergence_candidate":
        return "分歧候选"
    if classification == "risk_candidate":
        return "风险候选"
    return "观察候选"


def build_key_samples(review: AnalysisInput) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for item in review.get("samples", []):
        role = str(item.get("role", "观察样本"))
        samples.append(
            {
                "name": str(item.get("name", "未知样本")),
                "role": sample_role_code(role),
                "source_role": role,
                "confidence": 0.45 if "持续性" in role else 0.40,
                "use": str(item.get("trigger", "")),
                "limitation": str(item.get("intraday", "")),
                "confirm_condition": str(item.get("close", "")),
                "invalidate_condition": "若对应板块早盘扩散失败、主买净额转负或样本先于主线掉队，则观察失效。",
            }
        )
    return samples


def next_day_checkpoints(judgments: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not judgments:
        return []
    primary = judgments[0]
    confirm = primary.get("confirm_condition", {})
    return [
        {"time": "09:45", "check": str(confirm.get("09:45", "核心方向早盘扩散是否成立。"))},
        {"time": "10:30", "check": str(confirm.get("10:30", "板块资金与宽度是否同时成立。"))},
        {"time": "close", "check": str(confirm.get("close", "收盘是否仍保留主线和核心样本。"))},
    ]


def analysis_status(review: AnalysisInput) -> str:
    if not bool(review.get("deterministic_baseline_ready", False)):
        return "blocked_by_degraded_input"
    if str(review.get("degradation_level", "")) == "degraded":
        return "blocked_by_degraded_input"
    return "usable_for_observation"


def build_analysis(review: AnalysisInput, generated_at: str) -> dict[str, Any]:
    judgments = build_continuation_judgments(review)
    samples = build_key_samples(review)
    status = analysis_status(review)
    market_strength = review.get("market_strength", {})
    warnings = [str(item) for item in review.get("warnings", [])]
    return {
        "schema_version": SCHEMA_VERSION,
        "date": str(review.get("date", "")),
        "generated_at": generated_at,
        "model": "5.5",
        "execution": "deterministic automation from 5.5-approved analysis policy",
        "input_path": str(review_summary_path(str(review.get("date", "")))),
        "input_stage": str(review.get("stage", "")),
        "input_degradation_level": str(review.get("degradation_level", "")),
        "deterministic_baseline_ready": bool(review.get("deterministic_baseline_ready", False)),
        "analysis_status": status,
        "action_boundary": {
            "trading_action_allowed": False,
            "allowed_use": "next_day_observation_and_validation",
            "blocked_paths": ["BUY", "AUTO_PASS", "AI Gate", "stock_pipeline"],
        },
        "market_read": {
            "label": str(market_strength.get("label", "unknown")),
            "score": float(market_strength.get("score", 0.0) or 0.0),
            "drivers": list(market_strength.get("drivers", [])),
            "conclusion": "no_strong_continuation_claim" if str(market_strength.get("label", "")) in {"弱", "偏弱"} else "conditional_watch_only",
        },
        "continuation_judgments": judgments,
        "key_samples": samples,
        "next_day_checkpoints": next_day_checkpoints(judgments),
        "risk_controls": [
            "KPL Radar 未 full-day ready 时，不用于全天盘中归因。",
            "市场强度为弱或偏弱时，不输出强延续结论。",
            "classification=risk_candidate 的方向不进入延续名单。",
            "冲高回落样本若扩散到主线，延续判断自动降级。",
        ],
        "input_warnings": warnings,
    }


def render_markdown(analysis: dict[str, Any]) -> str:
    lines: list[str] = []
    date_key = str(analysis.get("date", ""))
    lines.append(f"# 数据港 5.5 分析 | {iso_date(date_key)}")
    lines.append("")
    lines.append(
        f"> generated_at=`{analysis['generated_at']}` input_stage=`{analysis['input_stage']}` "
        f"input_degradation=`{analysis['input_degradation_level']}`"
    )
    lines.append("")
    market = analysis["market_read"]
    lines.append("## 总结论")
    lines.append("- 结论：不能给出强延续判断，只能给出条件观察判断。")
    lines.append(f"- 市场强度：`{market['label']}`，score=`{market['score']}`。")
    lines.append(f"- 定性依据：{'; '.join(str(item) for item in market['drivers'])}。")
    lines.append("- 动作边界：本分析只用于次日观察和验证，不接入 `BUY / AUTO_PASS / AI Gate / stock_pipeline`。")
    lines.append("")
    lines.append("## 持续性判断")
    for item in analysis["continuation_judgments"]:
        lines.append(
            f"- `{item['name']}`：{markdown_classification_label(str(item['classification']))}，置信度 `{item['confidence']:.2f}`。"
        )
        positives = "；".join(item["positive_evidence"]) if item["positive_evidence"] else "无"
        negatives = "；".join(item["negative_evidence"]) if item["negative_evidence"] else "无"
        lines.append(f"  正面证据：{positives}。")
        lines.append(f"  负面证据：{negatives}。")
    lines.append("")
    lines.append("## 关键样本复盘")
    for item in analysis["key_samples"]:
        lines.append(f"- `{item['name']}`：{item['source_role']}。")
        lines.append(f"  用途：{item['use']}")
        lines.append(f"  限制：{item['limitation']}")
    lines.append("")
    lines.append("## 次日验证条件")
    for item in analysis["next_day_checkpoints"]:
        lines.append(f"- `{item['time']}`：{item['check']}")
    lines.append("")
    lines.append("## 风险控制")
    for item in analysis["risk_controls"]:
        lines.append(f"- {item}")
    return "\n".join(lines)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        file_obj.write(text)
        tmp_name = file_obj.name
    Path(tmp_name).replace(path)


def write_outputs(date_key: str, markdown_text: str, analysis: dict[str, Any]) -> AnalysisPaths:
    markdown_path = analysis_markdown_path(date_key)
    summary_path = analysis_json_path(date_key)
    atomic_write_text(markdown_path, markdown_text)
    ok = safe_json_save(str(summary_path), analysis, atomic=True)
    if not ok:
        raise RuntimeError(f"failed to save data harbor 5.5 analysis: {summary_path}")
    return {"markdown_path": str(markdown_path), "summary_path": str(summary_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(args.date)
    review = load_review_summary(date_key)
    generated_at = datetime.now().isoformat(timespec="seconds")
    analysis = build_analysis(review, generated_at)
    markdown_text = render_markdown(analysis)
    if analysis["analysis_status"] != "usable_for_observation":
        write_task_status("failed", f"data harbor 5.5 analysis blocked for {date_key}", analysis_status=analysis["analysis_status"])
        return 1
    if args.write:
        outputs = write_outputs(date_key, markdown_text, analysis)
        status_name = "partial_success" if analysis["input_degradation_level"] != "ready" else "success"
        write_task_status(
            status_name,
            f"built data harbor 5.5 analysis for {date_key}",
            markdown_path=outputs["markdown_path"],
            summary_path=outputs["summary_path"],
            analysis_status=analysis["analysis_status"],
        )
        print(json.dumps(outputs, ensure_ascii=False))
        return 0
    print(markdown_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
