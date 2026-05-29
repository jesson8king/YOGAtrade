#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only accuracy report for Data Harbor midday and evening AI observation."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence, TypedDict

from yoga_runtime import write_task_status
from yoga_data_harbor_daily_review import OUTPUT_PATH, TRACK_PATH, atomic_write_text
from yoga_data_harbor_midday_55_analysis import midday_accuracy_profile
from yoga_data_harbor_55_analysis import evening_accuracy_profile


SCHEMA_VERSION = "data_harbor_ai_accuracy_report_v1"
MODULE = "DataHarborAIAccuracyReport"


class AccuracyRow(TypedDict):
    date: str
    analysis_status: str
    mode: str
    expected_mode: str
    abstain_correct: bool
    theme_hit: bool | None
    hit_names: list[str]
    missed_names: list[str]
    predicted_names: list[str]
    directional_score: float | None
    score: float | None
    counted_in_average: bool
    note: str


class AccuracySummary(TypedDict):
    total_rows: int
    scored_rows: int
    directional_rows: int
    average_score: float
    abstain_correct_rate: float
    theme_hit_rate: float


class AccuracyReport(TypedDict):
    schema_version: str
    generated_at: str
    midday_summary: AccuracySummary
    evening_summary: AccuracySummary
    midday_rows: list[AccuracyRow]
    evening_rows: list[AccuracyRow]


@dataclass(frozen=True)
class AccuracyContext:
    generated_at: str


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Data Harbor AI accuracy report.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def summary_path() -> Path:
    return TRACK_PATH / "data_harbor_ai_accuracy_report_latest.json"


def markdown_path() -> Path:
    return OUTPUT_PATH / "data_harbor_ai_accuracy_report_latest.md"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file_obj:
        payload = json.load(file_obj)
    if not isinstance(payload, dict):
        raise ValueError(f"invalid json object: {path}")
    return payload


def list_paths(pattern: str) -> list[Path]:
    return sorted(TRACK_PATH.glob(pattern))


def extract_date_key(path: Path) -> str:
    stem = path.stem
    return stem.rsplit("_", 1)[-1]


def theme_names_from_midday_review(payload: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for row in payload.get("themes", [])[:5]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "")).strip()
        if name:
            names.append(name)
    return names


def theme_names_from_daily_review(payload: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for row in payload.get("top_sectors", [])[:5]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "")).strip()
        if name:
            names.append(name)
    for row in payload.get("continuation", [])[:5]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "")).strip()
        if name and name not in names:
            names.append(name)
    return names


def predicted_midday_names(ai_payload: dict[str, Any], actual_names: list[str]) -> list[str]:
    names: list[str] = []
    for key in ("high_probability_judgment", "mid_probability_judgment"):
        row = ai_payload.get(key, {})
        if not isinstance(row, dict):
            continue
        for item in row.get("favored_themes", []):
            value = str(item).strip()
            if value and value not in names:
                names.append(value)
    return names


def predicted_evening_names(ai_payload: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for row in ai_payload.get("continuation_judgments", [])[:5]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "")).strip()
        if name and name not in names:
            names.append(name)
    return names


def expected_midday_mode(review_payload: dict[str, Any]) -> str:
    return midday_accuracy_profile(review_payload).mode


def expected_evening_mode(review_payload: dict[str, Any]) -> str:
    return evening_accuracy_profile(review_payload).mode


def jaccard_score(predicted_names: list[str], actual_names: list[str]) -> float | None:
    if not predicted_names or not actual_names:
        return None
    predicted_set = set(predicted_names)
    actual_set = set(actual_names)
    union = predicted_set | actual_set
    if not union:
        return None
    return round(len(predicted_set & actual_set) / len(union), 3)


def evaluate_midday_rows() -> list[AccuracyRow]:
    rows: list[AccuracyRow] = []
    for ai_path in list_paths("data_harbor_midday_55_analysis_*.json"):
        date_key = extract_date_key(ai_path)
        review_path = TRACK_PATH / f"data_harbor_midday_review_{date_key}.json"
        if not review_path.exists():
            continue
        ai_payload = load_json(ai_path)
        review_payload = load_json(review_path)
        analysis_status = str(ai_payload.get("analysis_status", "unknown"))
        actual_names = theme_names_from_midday_review(review_payload)
        predicted_names = predicted_midday_names(ai_payload, actual_names)
        expected_mode = expected_midday_mode(review_payload)
        mode = str(ai_payload.get("accuracy_mode", "unknown"))
        abstain_correct = mode == expected_mode
        hit_names = sorted(set(predicted_names) & set(actual_names))
        theme_hit = bool(hit_names) if predicted_names and actual_names else None
        missed_names = [name for name in actual_names if name not in hit_names]
        directional_score = jaccard_score(predicted_names, actual_names)
        counted_in_average = directional_score is not None and analysis_status == "success"
        score = round(directional_score * 100, 1) if counted_in_average and directional_score is not None else None
        rows.append(
            {
                "date": date_key,
                "analysis_status": analysis_status,
                "mode": mode,
                "expected_mode": expected_mode,
                "abstain_correct": abstain_correct,
                "theme_hit": theme_hit,
                "hit_names": hit_names,
                "missed_names": missed_names,
                "predicted_names": predicted_names,
                "directional_score": directional_score,
                "counted_in_average": counted_in_average,
                "score": score,
                "note": "午间评估只检查弃权是否合理，以及观察主题是否至少命中当日午间主线。",
            }
        )
    return rows


def evaluate_evening_rows() -> list[AccuracyRow]:
    rows: list[AccuracyRow] = []
    daily_paths = {extract_date_key(path): path for path in list_paths("data_harbor_daily_review_*.json")}
    sorted_dates = sorted(daily_paths)
    for ai_path in list_paths("data_harbor_55_analysis_*.json"):
        date_key = extract_date_key(ai_path)
        review_path = daily_paths.get(date_key)
        if review_path is None:
            continue
        later_dates = [item for item in sorted_dates if item > date_key]
        next_path = daily_paths.get(later_dates[0]) if later_dates else None
        ai_payload = load_json(ai_path)
        review_payload = load_json(review_path)
        next_payload = load_json(next_path) if next_path is not None else {}
        analysis_status = str(ai_payload.get("analysis_status", "unknown"))
        predicted_names = predicted_evening_names(ai_payload)
        actual_names = theme_names_from_daily_review(next_payload) if next_path is not None else []
        expected_mode = expected_evening_mode(review_payload)
        mode = str(ai_payload.get("accuracy_mode", "unknown"))
        abstain_correct = mode == expected_mode
        hit_names = sorted(set(predicted_names) & set(actual_names))
        theme_hit = bool(hit_names) if next_path is not None and predicted_names and actual_names else None
        missed_names = [name for name in actual_names if name not in hit_names]
        directional_score = jaccard_score(predicted_names, actual_names) if next_path is not None else None
        counted_in_average = directional_score is not None and analysis_status == "usable_for_observation"
        score = round(directional_score * 100, 1) if counted_in_average and directional_score is not None else None
        note = "晚间评估会把次日已知主线作为后验对照。"
        if next_path is None:
            note = "缺少次日确定性复盘，只能先评估是否正确弃权。"
        elif analysis_status == "deterministic_fallback":
            note = "本行来自确定性 fallback，不进入方向平均分。"
        rows.append(
            {
                "date": date_key,
                "analysis_status": analysis_status,
                "mode": mode,
                "expected_mode": expected_mode,
                "abstain_correct": abstain_correct,
                "theme_hit": theme_hit,
                "hit_names": hit_names,
                "missed_names": missed_names,
                "predicted_names": predicted_names,
                "directional_score": directional_score,
                "counted_in_average": counted_in_average,
                "score": score,
                "note": note,
            }
        )
    return rows


def build_summary(rows: list[AccuracyRow]) -> AccuracySummary:
    if not rows:
        return {
            "total_rows": 0,
            "scored_rows": 0,
            "directional_rows": 0,
            "average_score": 0.0,
            "abstain_correct_rate": 0.0,
            "theme_hit_rate": 0.0,
        }
    scored_rows = [row for row in rows if row["counted_in_average"] and row["score"] is not None]
    abstain_correct_count = sum(1 for row in rows if row["abstain_correct"])
    theme_rows = [row for row in rows if row["counted_in_average"] and row["theme_hit"] is not None]
    theme_hit_count = sum(1 for row in theme_rows if row["theme_hit"])
    return {
        "total_rows": len(rows),
        "scored_rows": len(scored_rows),
        "directional_rows": len(theme_rows),
        "average_score": round(sum(row["score"] for row in scored_rows if row["score"] is not None) / len(scored_rows), 1)
        if scored_rows else 0.0,
        "abstain_correct_rate": round(abstain_correct_count / len(rows), 3),
        "theme_hit_rate": round(theme_hit_count / len(theme_rows), 3) if theme_rows else 0.0,
    }


def build_report(context: AccuracyContext) -> AccuracyReport:
    midday_rows = evaluate_midday_rows()
    evening_rows = evaluate_evening_rows()
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": context.generated_at,
        "midday_summary": build_summary(midday_rows),
        "evening_summary": build_summary(evening_rows),
        "midday_rows": midday_rows,
        "evening_rows": evening_rows,
    }


def render_rows(rows: list[AccuracyRow]) -> list[str]:
    lines: list[str] = []
    if not rows:
        return ["- 当前没有可评分样本。"]
    for row in rows:
        score_text = "NA" if row["score"] is None else f"{row['score']:.1f}"
        lines.append(
            f"- `{row['date']}` score=`{score_text}` mode=`{row['mode']}` expected=`{row['expected_mode']}` abstain_correct=`{row['abstain_correct']}` analysis_status=`{row['analysis_status']}`"
        )
        if row["theme_hit"] is not None:
            lines.append(
                f"  theme_hit=`{row['theme_hit']}` directional_score=`{(row['directional_score'] or 0.0):.3f}` 预测：{'、'.join(row['predicted_names']) or '无'}；命中：{'、'.join(row['hit_names']) or '无'}；未命中：{'、'.join(row['missed_names']) or '无'}"
            )
        lines.append(f"  说明：{row['note']}")
    return lines


def render_markdown(report: AccuracyReport) -> str:
    midday_summary = report["midday_summary"]
    evening_summary = report["evening_summary"]
    lines: list[str] = []
    lines.append("# 数据港 AI 预判准确率报告")
    lines.append("")
    lines.append(f"> generated_at=`{report['generated_at']}`")
    lines.append("")
    lines.append("## 午间观察")
    lines.append(
        f"- 样本数：`{midday_summary['total_rows']}`，方向可评估样本：`{midday_summary['directional_rows']}`，平均分：`{midday_summary['average_score']:.1f}`，弃权正确率：`{midday_summary['abstain_correct_rate']:.3f}`，主题命中率：`{midday_summary['theme_hit_rate']:.3f}`"
    )
    lines.extend(render_rows(report["midday_rows"]))
    lines.append("")
    lines.append("## 晚间观察")
    lines.append(
        f"- 样本数：`{evening_summary['total_rows']}`，方向可评估样本：`{evening_summary['directional_rows']}`，平均分：`{evening_summary['average_score']:.1f}`，弃权正确率：`{evening_summary['abstain_correct_rate']:.3f}`，主题命中率：`{evening_summary['theme_hit_rate']:.3f}`"
    )
    lines.extend(render_rows(report["evening_rows"]))
    lines.append("")
    lines.append("## 口径说明")
    lines.append("- average_score 只统计进入方向评估的样本；abstain 行和 deterministic_fallback 行不参与方向平均分。")
    lines.append("- directional_score 使用预测主题与后验主题集合的 IoU，而不是至少命中一个主题就算高分。")
    lines.append("- 评分只检验两件事：证据差时是否正确收缩判断，以及预判方向是否和后验主线重合。")
    lines.append("- 午间样本只适合做观察层验证，不把它解释成交易信号命中率。")
    lines.append("- 晚间样本需要有次日确定性复盘作后验对照；缺少次日样本时，只先评估弃权是否合理。")
    return "\n".join(lines)


def write_outputs(report: AccuracyReport, markdown_text: str) -> dict[str, str]:
    md_path = markdown_path()
    json_path = summary_path()
    atomic_write_text(md_path, markdown_text)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"markdown_path": str(md_path), "summary_path": str(json_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    context = AccuracyContext(generated_at=datetime.now().isoformat(timespec="seconds"))
    report = build_report(context)
    markdown_text = render_markdown(report)
    if args.write:
        paths = write_outputs(report, markdown_text)
        write_task_status(
            "success",
            "built data harbor ai accuracy report",
            markdown_path=paths["markdown_path"],
            summary_path=paths["summary_path"],
            session="data_harbor_accuracy",
        )
        print(json.dumps(paths, ensure_ascii=False))
        return 0
    print(markdown_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv[1:]))
