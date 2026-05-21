#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Track whether nightly Gemini A/B/C scenarios matched later intraday price action."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
INTEL_PATH = BASE_PATH / "intel"
SCHEMA_VERSION = "gemini_scenario_accuracy_v1"

sys.path.insert(0, str(BASE_PATH))

from yoga_opening_scenario_validator import build_trigger_spec
from yoga_opening_scenario_validator import cutoff_datetime
from yoga_opening_scenario_validator import fetch_live_bars
from yoga_opening_scenario_validator import latest_brief_path
from yoga_opening_scenario_validator import load_local_port_bars
from yoga_opening_scenario_validator import normalize_date
from yoga_opening_scenario_validator import normalize_ts_code
from yoga_opening_scenario_validator import parse_bar_datetime
from yoga_opening_scenario_validator import read_json
from yoga_opening_scenario_validator import write_json
from yoga_runtime import write_task_status


class MinuteOutcome(TypedDict):
    status: str
    start_price: float | None
    last_price: float | None
    ret_to_last_pct: float | None
    max_high: float | None
    max_favorable_pct: float | None
    min_low: float | None
    max_adverse_pct: float | None
    support_broken_after_phase: bool | None
    stop_broken_after_phase: bool | None
    resistance_reclaimed_after_phase: bool | None
    alignment: str


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only Gemini scenario accuracy tracker.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="today")
    parser.add_argument("--brief-date", default="")
    parser.add_argument("--fetch-live", action="store_true")
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def pct_change(start: float, end: float) -> float:
    if start <= 0:
        return 0.0
    return round((end - start) / start * 100.0, 4)


def phase_files(trade_date: str) -> list[Path]:
    return sorted((TRACK_PATH / "opening_scenario").glob(f"opening_scenario_{trade_date}_t*.json"))


def phase_rows(trade_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in phase_files(trade_date):
        payload = read_json(path)
        phase = str(payload.get("phase") or "")
        for row in payload.get("rows", []):
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item["_phase"] = phase
            item["_source_path"] = str(path)
            rows.append(item)
    return rows


def future_bars(all_bars: list[dict[str, Any]], trade_date: str, phase: str) -> tuple[list[dict[str, Any]], int]:
    cutoff = cutoff_datetime(trade_date, phase)
    selected: list[dict[str, Any]] = []
    dropped = 0
    for bar in all_bars:
        parsed = parse_bar_datetime(str(bar.get("time") or ""), trade_date)
        if parsed is None:
            dropped += 1
            continue
        if parsed > cutoff:
            selected.append(bar)
    return selected, dropped


def truth_status(post_bars: list[dict[str, Any]], trade_date: str) -> str:
    last_time = parse_bar_datetime(str(post_bars[-1].get("time") or ""), trade_date)
    if last_time is None:
        return "same_day_partial"
    final_cutoff = dt.datetime.strptime(f"{trade_date} 14:55:00", "%Y%m%d %H:%M:%S")
    return "same_day_final" if last_time >= final_cutoff else "same_day_partial"


def outcome_for_prediction(
    bars: list[dict[str, Any]],
    trade_date: str,
    phase: str,
    start_price: float | None,
    predicted_path: str,
    trigger_spec: Mapping[str, Any],
) -> MinuteOutcome:
    post_bars, _dropped = future_bars(bars, trade_date, phase)
    if start_price is None or not post_bars:
        return {
            "status": "pending_no_future_bars",
            "start_price": start_price,
            "last_price": None,
            "ret_to_last_pct": None,
            "max_high": None,
            "max_favorable_pct": None,
            "min_low": None,
            "max_adverse_pct": None,
            "support_broken_after_phase": None,
            "stop_broken_after_phase": None,
            "resistance_reclaimed_after_phase": None,
            "alignment": "pending",
        }
    last_price = float(post_bars[-1]["close"])
    max_high = max(float(bar["high"]) for bar in post_bars)
    min_low = min(float(bar["low"]) for bar in post_bars)
    support_low = trigger_spec.get("support_low")
    stop_loss = trigger_spec.get("stop_loss")
    resistance_high = trigger_spec.get("resistance_high")
    support_broken = None if support_low is None else min_low < float(support_low)
    stop_broken = None if stop_loss is None else min_low <= float(stop_loss)
    resistance_reclaimed = None if resistance_high is None else max_high >= float(resistance_high)
    ret_to_last = pct_change(start_price, last_price)
    max_favorable = pct_change(start_price, max_high)
    max_adverse = pct_change(start_price, min_low)
    alignment = "inconclusive"
    if predicted_path == "C":
        if ret_to_last <= -0.5 or max_adverse <= -1.0 or support_broken or stop_broken:
            alignment = "aligned_breakdown_or_risk"
        elif ret_to_last >= 0.5 and max_adverse > -0.5:
            alignment = "against_repaired_after_warning"
    elif predicted_path == "A":
        if ret_to_last >= 0.5 or max_favorable >= 1.0 or resistance_reclaimed:
            alignment = "aligned_attack_or_repair"
        elif ret_to_last <= -0.5 or max_adverse <= -1.0:
            alignment = "against_failed_attack"
    elif predicted_path == "B":
        if abs(ret_to_last) < 0.5 and max_adverse > -1.0 and max_favorable < 1.0:
            alignment = "aligned_rangebound"
    return {
        "status": truth_status(post_bars, trade_date),
        "start_price": start_price,
        "last_price": last_price,
        "ret_to_last_pct": ret_to_last,
        "max_high": max_high,
        "max_favorable_pct": max_favorable,
        "min_low": min_low,
        "max_adverse_pct": max_adverse,
        "support_broken_after_phase": support_broken,
        "stop_broken_after_phase": stop_broken,
        "resistance_reclaimed_after_phase": resistance_reclaimed,
        "alignment": alignment,
    }


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    trade_date = normalize_date(str(args.date))
    brief_path = latest_brief_path(trade_date, str(args.brief_date or ""))
    brief = read_json(brief_path)
    tactics = brief.get("tactics", {}).get("position_tactics", {})
    if not isinstance(tactics, dict):
        raise TypeError(f"brief tactics.position_tactics must be object: {brief_path}")
    predictions = phase_rows(trade_date)
    by_code_bars: dict[str, list[dict[str, Any]]] = {}
    rows: list[dict[str, Any]] = []
    for prediction in predictions:
        ts_code = normalize_ts_code(prediction.get("ts_code"))
        if not ts_code:
            continue
        if ts_code not in by_code_bars:
            bars = load_local_port_bars(ts_code, trade_date)
            if not bars and bool(args.fetch_live):
                bars = fetch_live_bars(ts_code)
            by_code_bars[ts_code] = bars
        tactic = tactics.get(ts_code) if isinstance(tactics.get(ts_code), dict) else {}
        trigger_spec = build_trigger_spec(tactic)
        forecast = prediction.get("forward_forecast") if isinstance(prediction.get("forward_forecast"), dict) else {}
        predicted_path = str(forecast.get("most_likely_path") or prediction.get("scenario") or "")
        latest_bar = prediction.get("latest_bar") if isinstance(prediction.get("latest_bar"), dict) else {}
        start_price = float(latest_bar["close"]) if latest_bar.get("close") is not None else None
        if predicted_path in {"BASELINE", "DATA_FETCH_FAIL", "INSUFFICIENT_BRIEF"}:
            continue
        outcome = outcome_for_prediction(
            by_code_bars[ts_code],
            trade_date,
            str(prediction.get("_phase") or ""),
            start_price,
            predicted_path,
            trigger_spec,
        )
        rows.append(
            {
                "ts_code": ts_code,
                "phase": prediction.get("_phase"),
                "source_path": prediction.get("_source_path"),
                "scenario": prediction.get("scenario"),
                "reason": prediction.get("reason"),
                "predicted_path": predicted_path,
                "heuristic_probabilities": forecast.get("heuristic_probabilities"),
                "trigger_spec": trigger_spec,
                "outcome": outcome,
                "read_only": True,
                "manual_decision_only": True,
            }
        )
    alignment_counts: dict[str, int] = {}
    for row in rows:
        alignment = str((row.get("outcome") or {}).get("alignment") or "unknown")
        alignment_counts[alignment] = alignment_counts.get(alignment, 0) + 1
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "date": trade_date,
        "brief_path": str(brief_path),
        "brief_date": brief_path.stem.replace("brief_", ""),
        "row_count": len(rows),
        "alignment_counts": dict(sorted(alignment_counts.items())),
        "rows": rows,
        "evidence_only": True,
        "manual_decision_only": True,
        "production_behavior_changed": False,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Gemini 剧本准确性追踪 {report['date']}",
        "",
        f"- 剧本来源：`{report['brief_path']}`",
        f"- 生成时间：`{report['generated_at']}`",
        f"- 样本数：`{report['row_count']}`",
        f"- 对齐统计：`{report['alignment_counts']}`",
        "- 边界：只读追踪；不接交易主链、不生成操作建议。",
        "",
        "票 | phase | 预测 | 场景 | 起点 | 最新收益 | 最大顺向 | 最大逆向 | 对齐",
        "--- | --- | --- | --- | ---: | ---: | ---: | ---: | ---",
    ]
    for row in report["rows"]:
        outcome = row["outcome"]
        lines.append(
            " | ".join(
                [
                    str(row["ts_code"]),
                    str(row["phase"]),
                    str(row["predicted_path"]),
                    str(row["scenario"]),
                    str(outcome.get("start_price")),
                    str(outcome.get("ret_to_last_pct")),
                    str(outcome.get("max_favorable_pct")),
                    str(outcome.get("max_adverse_pct")),
                    str(outcome.get("alignment")),
                ]
            )
        )
    lines.append("")
    return "\n".join(lines)


def output_paths(trade_date: str) -> dict[str, Path]:
    return {
        "json": TRACK_PATH / "gemini_scenario_accuracy" / f"gemini_scenario_accuracy_{trade_date}.json",
        "latest": TRACK_PATH / "gemini_scenario_accuracy" / "gemini_scenario_accuracy_latest.json",
        "md": OUTPUT_PATH / "gemini_scenario_accuracy" / f"gemini_scenario_accuracy_{trade_date}.md",
    }


def write_outputs(report: dict[str, Any]) -> dict[str, str]:
    paths = output_paths(str(report["date"]))
    write_json(paths["json"], report)
    write_json(paths["latest"], report)
    paths["md"].parent.mkdir(parents=True, exist_ok=True)
    paths["md"].write_text(render_markdown(report), encoding="utf-8")
    return {key: str(path) for key, path in paths.items()}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    try:
        report = build_report(args)
        outputs: dict[str, str] = {}
        if bool(args.write):
            outputs = write_outputs(report)
        print(json.dumps({"ok": True, "rows": report["row_count"], "outputs": outputs}, ensure_ascii=False, sort_keys=True))
        write_task_status("success", "gemini_scenario_accuracy_built", outputs=outputs, summary=report["alignment_counts"])
        return 0
    except Exception as exc:
        write_task_status("failed", str(exc))
        raise


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
