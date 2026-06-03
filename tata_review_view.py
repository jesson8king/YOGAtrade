#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA V1 review view."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Literal, Sequence, TypedDict

from tata_runtime_view import SHADOW_WATERMARK


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_review_view_v1"

SourceCategory = Literal["core", "watch", "shadow"]


class SourceEntry(TypedDict):
    name: str
    category: SourceCategory
    required: bool
    found: bool
    path: str


class ReviewViewError(RuntimeError):
    """Raised when the review view cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReviewViewError(f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}") from exc
    except OSError as exc:
        raise ReviewViewError(f"failed to read json: path={path}") from exc


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ReviewViewError(f"failed to read jsonl: path={path}") from exc
    rows: list[dict[str, Any]] = []
    for index, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReviewViewError(f"invalid jsonl: path={path}, line={index}, error={exc.msg}") from exc
        if not isinstance(payload, dict):
            raise ReviewViewError(f"jsonl row must be object: path={path}, line={index}")
        rows.append(payload)
    return rows


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def source_path(base_path: Path, relative: str) -> Path:
    return base_path / relative


def optional_source(base_path: Path, relative: str) -> Path | None:
    path = source_path(base_path, relative)
    if path.exists():
        return path
    return None


def latest_jsonl(base_path: Path, pattern: str) -> Path | None:
    matches = sorted(base_path.glob(pattern))
    if not matches:
        return None
    return matches[-1]


def find_accuracy_row(rows: list[dict[str, Any]], trade_date: str) -> dict[str, Any] | None:
    for row in rows:
        if str(row.get("date", "")) == trade_date:
            return row
    return None


def truncate_list(values: list[Any], limit: int) -> list[Any]:
    return values[:limit]


def summarize_daily_review(payload: dict[str, Any]) -> dict[str, Any]:
    position_section = payload.get("position_section", {})
    watch_section = payload.get("watch_section", {})
    shadow_section = payload.get("shadow_section", {})
    truth_replay_section = payload.get("truth_replay_section", {})
    gate_decisions = payload.get("gate_decisions", {})
    return {
        "date": str(payload.get("date", "")),
        "stage": str(payload.get("stage", "")),
        "degradation_level": str(payload.get("degradation_level", "")),
        "replay_mode": str(payload.get("replay_mode", "")),
        "market_summary_lines": truncate_list(list(payload.get("market_summary_lines", [])), 3),
        "warnings": truncate_list(list(payload.get("warnings", [])), 5),
        "position_section_enabled": bool(position_section.get("enabled", False)),
        "watch_section_enabled": bool(watch_section.get("enabled", False)),
        "shadow_section_enabled": bool(shadow_section.get("enabled", False)),
        "truth_replay_section_enabled": bool(truth_replay_section.get("enabled", False)),
        "push_allowed": bool(gate_decisions.get("push_allowed", False)),
    }


def summarize_evening_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    continuation_names: list[str] = []
    for row in payload.get("continuation_judgments", []):
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "")).strip()
        if name:
            continuation_names.append(name)
    market_read = payload.get("market_read", {})
    return {
        "date": str(payload.get("date", "")),
        "analysis_status": str(payload.get("analysis_status", "")),
        "accuracy_mode": str(payload.get("accuracy_mode", "")),
        "confidence_grade": str(payload.get("confidence_grade", "")),
        "market_label": str(market_read.get("label", "")) if isinstance(market_read, dict) else "",
        "market_conclusion": str(market_read.get("conclusion", "")) if isinstance(market_read, dict) else "",
        "continuation_names": truncate_list(continuation_names, 5),
        "risk_controls": truncate_list(list(payload.get("risk_controls", [])), 5),
        "input_warnings": truncate_list(list(payload.get("input_warnings", [])), 5),
    }


def summarize_accuracy_report(payload: dict[str, Any], trade_date: str) -> dict[str, Any]:
    midday_rows = payload.get("midday_rows", [])
    evening_rows = payload.get("evening_rows", [])
    midday_row = find_accuracy_row(midday_rows, trade_date) if isinstance(midday_rows, list) else None
    evening_row = find_accuracy_row(evening_rows, trade_date) if isinstance(evening_rows, list) else None
    return {
        "midday_summary": payload.get("midday_summary", {}),
        "evening_summary": payload.get("evening_summary", {}),
        "midday_row": midday_row,
        "evening_row": evening_row,
        "midday_row_present_for_today": midday_row is not None,
        "evening_row_present_for_today": evening_row is not None,
    }


def summarize_gemini_accuracy(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": str(payload.get("date", "")),
        "brief_date": str(payload.get("brief_date", "")),
        "row_count": int(payload.get("row_count", 0) or 0),
        "evidence_only": bool(payload.get("evidence_only", False)),
        "manual_decision_only": bool(payload.get("manual_decision_only", False)),
        "alignment_counts": payload.get("alignment_counts", {}),
    }


def summarize_intraday_truth(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ts_codes: set[str] = set()
    source_family_counts: Counter[str] = Counter()
    alert_category_counts: Counter[str] = Counter()
    for row in rows:
        watch_item = row.get("watch_item", {})
        alert = row.get("alert", {})
        if isinstance(watch_item, dict):
            ts_code = str(watch_item.get("ts_code", "")).strip()
            if ts_code:
                ts_codes.add(ts_code)
            source_family = str(watch_item.get("source_family", "")).strip()
            if source_family:
                source_family_counts[source_family] += 1
        if isinstance(alert, dict):
            category = str(alert.get("category", "")).strip()
            if category:
                alert_category_counts[category] += 1
    return {
        "row_count": len(rows),
        "distinct_symbol_count": len(ts_codes),
        "source_family_counts": dict(source_family_counts),
        "alert_category_counts": dict(alert_category_counts),
    }


def summarize_kpl_ledger(payload: dict[str, Any]) -> dict[str, Any]:
    summary = payload.get("summary", {})
    return {
        "read_only": bool(payload.get("read_only", False)),
        "manual_decision_only": bool(payload.get("manual_decision_only", False)),
        "promotion_gate_ready": bool(payload.get("promotion_gate_ready", False)),
        "outstanding_execution_evidence_gap": bool(payload.get("outstanding_execution_evidence_gap", False)),
        "total_candidates": int(summary.get("total_candidates", 0) or 0) if isinstance(summary, dict) else 0,
        "minute_lock_count": int(summary.get("minute_lock_count", 0) or 0) if isinstance(summary, dict) else 0,
        "openable_pool_count": int(summary.get("openable_pool_count", 0) or 0) if isinstance(summary, dict) else 0,
        "queue_buy_uncertain_fill_count": int(summary.get("queue_buy_uncertain_fill_count", 0) or 0)
        if isinstance(summary, dict)
        else 0,
    }


def summarize_catalyst_walk_forward(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "shadow_watermark": SHADOW_WATERMARK,
        "operation_decision": str(payload.get("operation_decision", "")),
        "summary": payload.get("summary", {}),
        "next_action": str(payload.get("next_action", "")),
    }


def summarize_catalyst_replay(payload: dict[str, Any]) -> dict[str, Any]:
    selected_summary = payload.get("selected_summary", {})
    return {
        "shadow_watermark": SHADOW_WATERMARK,
        "operation_decision": str(payload.get("operation_decision", "")),
        "selected_rule": payload.get("selected_rule", {}),
        "selected_summary": {
            "name": str(selected_summary.get("name", "")) if isinstance(selected_summary, dict) else "",
            "total_count": int(selected_summary.get("total_count", 0) or 0) if isinstance(selected_summary, dict) else 0,
            "ready_count": int(selected_summary.get("ready_count", 0) or 0) if isinstance(selected_summary, dict) else 0,
            "hit_3pct_t2_rate": selected_summary.get("hit_3pct_t2_rate") if isinstance(selected_summary, dict) else None,
            "stop_3pct_t2_rate": selected_summary.get("stop_3pct_t2_rate") if isinstance(selected_summary, dict) else None,
        },
        "next_action": str(payload.get("next_action", "")),
    }


def build_source_entries(base_path: Path, trade_date: str) -> tuple[list[SourceEntry], list[str], dict[str, str]]:
    expected = {
        "daily_review": (source_path(base_path, f"track/data_harbor_daily_review_{trade_date}.json"), "core", True),
        "evening_analysis": (source_path(base_path, f"track/data_harbor_55_analysis_{trade_date}.json"), "core", True),
        "ai_accuracy_report": (source_path(base_path, "track/data_harbor_ai_accuracy_report_latest.json"), "core", True),
        "gemini_scenario_accuracy": (source_path(base_path, f"track/gemini_scenario_accuracy/gemini_scenario_accuracy_{trade_date}.json"), "core", False),
        "intraday_truth": (latest_jsonl(base_path, f"factor_backtest/reports/intraday_watch_truth/intraday_truth_{trade_date}_*.jsonl"), "core", False),
        "kpl_execution_ledger": (source_path(base_path, "track/kaipanla/lock_king_execution_ledger_latest.json"), "watch", False),
        "catalyst_walk_forward": (source_path(base_path, "track/catalyst_walk_forward_latest.json"), "shadow", False),
        "catalyst_t1t2_replay": (source_path(base_path, "track/catalyst_t1t2_replay_latest.json"), "shadow", False),
    }
    entries: list[SourceEntry] = []
    missing: list[str] = []
    paths: dict[str, str] = {}
    for name, (path_value, category, required) in expected.items():
        found = path_value is not None and path_value.exists()
        if found and path_value is not None:
            path_text = relative_path(base_path, path_value)
            paths[name] = str(path_value)
        else:
            path_text = ""
            if required:
                missing.append(name)
        entries.append(
            {
                "name": name,
                "category": category,
                "required": required,
                "found": found,
                "path": path_text,
            }
        )
    return entries, missing, paths


def build_review_view(base_path: Path, trade_date: str) -> dict[str, Any]:
    source_entries, missing_required_sources, paths = build_source_entries(base_path, trade_date)
    if missing_required_sources:
        joined = ",".join(missing_required_sources)
        raise ReviewViewError(f"missing required review sources: names={joined}")

    daily_review = read_json(Path(paths["daily_review"]))
    evening_analysis = read_json(Path(paths["evening_analysis"]))
    accuracy_report = read_json(Path(paths["ai_accuracy_report"]))

    gemini_accuracy: dict[str, Any] | None = None
    if "gemini_scenario_accuracy" in paths:
        gemini_accuracy = read_json(Path(paths["gemini_scenario_accuracy"]))

    intraday_truth_rows: list[dict[str, Any]] = []
    if "intraday_truth" in paths:
        intraday_truth_rows = read_jsonl(Path(paths["intraday_truth"]))

    kpl_ledger: dict[str, Any] | None = None
    if "kpl_execution_ledger" in paths:
        kpl_ledger = read_json(Path(paths["kpl_execution_ledger"]))

    catalyst_walk_forward: dict[str, Any] | None = None
    if "catalyst_walk_forward" in paths:
        catalyst_walk_forward = read_json(Path(paths["catalyst_walk_forward"]))

    catalyst_replay: dict[str, Any] | None = None
    if "catalyst_t1t2_replay" in paths:
        catalyst_replay = read_json(Path(paths["catalyst_t1t2_replay"]))

    summary = {
        "source_count": len(source_entries),
        "found_source_count": len([entry for entry in source_entries if entry["found"]]),
        "missing_source_warning_count": len([entry for entry in source_entries if not entry["found"]]),
        "core_sections_ready": 3 + int(gemini_accuracy is not None) + int(len(intraday_truth_rows) > 0),
        "watch_sections_ready": int(kpl_ledger is not None),
        "shadow_sections_ready": int(catalyst_walk_forward is not None) + int(catalyst_replay is not None),
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "boundary": {
            "read_only": True,
            "scheduler_integration": False,
            "push_allowed": False,
            "execution_language_allowed": False,
            "threshold_feedback_allowed": False,
            "notes": [
                "Review view summarizes existing artifacts only.",
                "Watch and shadow results are display-only and do not update core thresholds.",
            ],
        },
        "summary": summary,
        "sources": source_entries,
        "core_review": {
            "data_harbor_daily_review": summarize_daily_review(daily_review),
            "data_harbor_evening_analysis": summarize_evening_analysis(evening_analysis),
            "data_harbor_ai_accuracy_report": summarize_accuracy_report(accuracy_report, trade_date),
            "gemini_scenario_accuracy": summarize_gemini_accuracy(gemini_accuracy) if gemini_accuracy is not None else None,
            "intraday_truth": summarize_intraday_truth(intraday_truth_rows) if intraday_truth_rows else None,
        },
        "watch_review": {
            "kpl_execution_ledger": summarize_kpl_ledger(kpl_ledger) if kpl_ledger is not None else None,
        },
        "shadow_review": {
            "catalyst_walk_forward": summarize_catalyst_walk_forward(catalyst_walk_forward)
            if catalyst_walk_forward is not None
            else None,
            "catalyst_t1t2_replay": summarize_catalyst_replay(catalyst_replay) if catalyst_replay is not None else None,
        },
        "audits": {
            "missing_source_warnings": [
                {
                    "name": entry["name"],
                    "category": entry["category"],
                    "required": entry["required"],
                }
                for entry in source_entries
                if not entry["found"]
            ]
        },
    }


def render_source_table(entries: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Source | Category | Required | Found | Path |",
        "|---|---|---|---|---|",
    ]
    for entry in entries:
        lines.append(
            "| {name} | {category} | {required} | {found} | {path} |".format(
                name=entry.get("name") or "",
                category=entry.get("category") or "",
                required="yes" if entry.get("required") else "no",
                found="yes" if entry.get("found") else "no",
                path=entry.get("path") or "",
            )
        )
    return lines


def render_review_view_markdown(view: dict[str, Any]) -> str:
    summary = view["summary"]
    core_review = view["core_review"]
    watch_review = view["watch_review"]
    shadow_review = view["shadow_review"]
    daily_review = core_review["data_harbor_daily_review"]
    evening_analysis = core_review["data_harbor_evening_analysis"]
    lines: list[str] = [
        f"# TATA V1 Review View {view['date']}",
        "",
        f"- Schema: `{view['schema_version']}`",
        f"- Generated at: `{view['generated_at']}`",
        "- Boundary: read-only review; no scheduler integration; no push; no execution language.",
        "- Threshold feedback: watch/shadow review remains display-only.",
        "",
        "## Summary",
        "",
        f"- Sources found: {summary['found_source_count']} / {summary['source_count']}",
        f"- Missing source warnings: {summary['missing_source_warning_count']}",
        f"- Core sections ready: {summary['core_sections_ready']}",
        f"- Watch sections ready: {summary['watch_sections_ready']}",
        f"- Shadow sections ready: {summary['shadow_sections_ready']}",
        "",
        "## Source Registry",
        "",
    ]
    lines.extend(render_source_table(view["sources"]))
    lines.extend(
        [
            "",
            "## Core Review",
            "",
            f"- Data Harbor stage: `{daily_review['stage']}`",
            f"- Degradation level: `{daily_review['degradation_level']}`",
            f"- Replay mode: `{daily_review['replay_mode']}`",
            f"- Evening AI status: `{evening_analysis['analysis_status']}` / mode `{evening_analysis['accuracy_mode']}` / confidence `{evening_analysis['confidence_grade']}`",
            "",
            "### Market Summary",
            "",
        ]
    )
    for line in daily_review["market_summary_lines"]:
        lines.append(f"- {line}")
    lines.extend(["", "### Daily Review Warnings", ""])
    for line in daily_review["warnings"]:
        lines.append(f"- {line}")
    if not daily_review["warnings"]:
        lines.append("- none")
    lines.extend(["", "### Evening AI Continuation Names", ""])
    for name in evening_analysis["continuation_names"]:
        lines.append(f"- {name}")
    if not evening_analysis["continuation_names"]:
        lines.append("- none")
    lines.extend(["", "### Evening AI Risk Controls", ""])
    for line in evening_analysis["risk_controls"]:
        lines.append(f"- {line}")
    if not evening_analysis["risk_controls"]:
        lines.append("- none")
    accuracy_report = core_review["data_harbor_ai_accuracy_report"]
    lines.extend(
        [
            "",
            "### Data Harbor AI Accuracy",
            "",
            f"- Midday abstain correct rate: {accuracy_report['midday_summary'].get('abstain_correct_rate', 0.0)}",
            f"- Evening average score: {accuracy_report['evening_summary'].get('average_score', 0.0)}",
            f"- Evening theme hit rate: {accuracy_report['evening_summary'].get('theme_hit_rate', 0.0)}",
            f"- Midday row present for today: {accuracy_report['midday_row_present_for_today']}",
            f"- Evening row present for today: {accuracy_report['evening_row_present_for_today']}",
        ]
    )
    if accuracy_report["evening_row"] is not None:
        lines.append(f"- Evening row status: `{accuracy_report['evening_row'].get('analysis_status', '')}`")
    gemini_accuracy = core_review["gemini_scenario_accuracy"]
    lines.extend(["", "### Gemini Scenario Accuracy", ""])
    if gemini_accuracy is None:
        lines.append("- source missing")
    else:
        lines.append(f"- Row count: {gemini_accuracy['row_count']}")
        lines.append(f"- Evidence only: {gemini_accuracy['evidence_only']}")
        lines.append(f"- Manual decision only: {gemini_accuracy['manual_decision_only']}")
    intraday_truth = core_review["intraday_truth"]
    lines.extend(["", "### Intraday Truth", ""])
    if intraday_truth is None:
        lines.append("- source missing")
    else:
        lines.append(f"- Truth rows: {intraday_truth['row_count']}")
        lines.append(f"- Distinct symbols: {intraday_truth['distinct_symbol_count']}")
        lines.append(f"- Source families: {intraday_truth['source_family_counts']}")
        lines.append(f"- Alert categories: {intraday_truth['alert_category_counts']}")
    lines.extend(["", "## Watch Review", ""])
    kpl_ledger = watch_review["kpl_execution_ledger"]
    if kpl_ledger is None:
        lines.append("- KPL execution ledger missing")
    else:
        lines.append(f"- Read only: {kpl_ledger['read_only']}")
        lines.append(f"- Manual decision only: {kpl_ledger['manual_decision_only']}")
        lines.append(f"- Promotion gate ready: {kpl_ledger['promotion_gate_ready']}")
        lines.append(f"- Total candidates: {kpl_ledger['total_candidates']}")
        lines.append(f"- Minute lock count: {kpl_ledger['minute_lock_count']}")
        lines.append(f"- Openable pool count: {kpl_ledger['openable_pool_count']}")
    lines.extend(["", "## Shadow Review", ""])
    catalyst_walk = shadow_review["catalyst_walk_forward"]
    if catalyst_walk is None:
        lines.append("- Catalyst walk-forward missing")
    else:
        lines.append(f"- Watermark: `{catalyst_walk['shadow_watermark']}`")
        lines.append(f"- Walk-forward decision: `{catalyst_walk['operation_decision']}`")
        lines.append(f"- Walk-forward summary: {catalyst_walk['summary']}")
    catalyst_replay = shadow_review["catalyst_t1t2_replay"]
    if catalyst_replay is None:
        lines.append("- Catalyst replay missing")
    else:
        lines.append(f"- Watermark: `{catalyst_replay['shadow_watermark']}`")
        lines.append(f"- Replay decision: `{catalyst_replay['operation_decision']}`")
        lines.append(f"- Selected summary: {catalyst_replay['selected_summary']}")
    lines.extend(["", "## Missing Source Warnings", ""])
    warnings = view["audits"]["missing_source_warnings"]
    if not warnings:
        lines.append("- none")
    else:
        for warning in warnings:
            lines.append(
                "- {name} ({category}, required={required})".format(
                    name=warning.get("name") or "",
                    category=warning.get("category") or "",
                    required="yes" if warning.get("required") else "no",
                )
            )
    lines.append("")
    return "\n".join(lines)


def output_paths(base_path: Path, trade_date: str) -> tuple[Path, Path]:
    output_dir = base_path / "track" / "tata_v1"
    return (
        output_dir / f"tata_review_view_{trade_date}.json",
        output_dir / f"tata_review_view_{trade_date}.md",
    )


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        tmp_path.replace(path)
    except OSError as exc:
        raise ReviewViewError(f"failed to write output: path={path}") from exc


def write_review_view(base_path: Path, trade_date: str, view: dict[str, Any]) -> tuple[Path, Path]:
    json_path, md_path = output_paths(base_path, trade_date)
    json_text = json.dumps(view, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_text = render_review_view_markdown(view)
    write_text_atomic(json_path, json_text)
    write_text_atomic(md_path, md_text)
    return json_path, md_path


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only TATA V1 review view")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build", help="build review view")
    build_parser.add_argument("--date", required=True, help="YYYYMMDD or today")
    build_parser.add_argument("--write", action="store_true", help="write track/tata_v1 outputs")
    build_parser.add_argument("--base-path", help="YOGA base path")
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if args.command != "build":
        raise ReviewViewError(f"unsupported command: command={args.command!r}")
    base_path = resolve_base_path(args.base_path)
    trade_date = normalize_date(str(args.date))
    view = build_review_view(base_path, trade_date)
    if args.write:
        json_path, md_path = write_review_view(base_path, trade_date, view)
        print(json.dumps({"json": str(json_path), "md": str(md_path)}, ensure_ascii=False))
    else:
        print(json.dumps(view, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
