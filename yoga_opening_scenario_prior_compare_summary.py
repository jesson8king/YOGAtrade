#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Summarize opening scenario prior compare artifacts over recent trading days."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track" / "opening_scenario"
OUTPUT_PATH = BASE_PATH / "output" / "opening_scenario"
SCHEMA_VERSION = "opening_scenario_prior_compare_summary_v1"
DEFAULT_PHASES: tuple[str, ...] = ("t0945", "t1005", "t1450")


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize opening scenario prior compare artifacts.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="today")
    parser.add_argument("--lookback-days", type=int, default=5)
    parser.add_argument("--phases", nargs="*", default=list(DEFAULT_PHASES))
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    compact = value.replace("-", "").strip()
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"invalid date: {value}")
    return compact


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"compare payload must be object: path={path}")
    return payload


def compare_paths(date_key: str, lookback_days: int, phases: list[str]) -> list[Path]:
    dates: list[str] = []
    for path in sorted(TRACK_PATH.glob("opening_scenario_compare_*.json")):
        name = path.stem.replace("opening_scenario_compare_", "")
        if "_" not in name:
            continue
        compare_date, phase = name.split("_", 1)
        if compare_date.isdigit() and len(compare_date) == 8 and compare_date <= date_key and phase in phases:
            dates.append(compare_date)
    selected_dates = sorted(set(dates))[-lookback_days:]
    paths: list[Path] = []
    for compare_date in selected_dates:
        for phase in phases:
            path = TRACK_PATH / f"opening_scenario_compare_{compare_date}_{phase}.json"
            if path.exists():
                paths.append(path)
    return paths


def summarize_compare_payload(payload: dict[str, Any]) -> dict[str, Any]:
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    changed_bonus = 0
    changed_scenario = 0
    symbols: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbols.append(str(row.get("ts_code") or ""))
        if row.get("with_prior_ranking_bonus") != row.get("without_prior_ranking_bonus"):
            changed_bonus += 1
        if row.get("with_prior_scenario") != row.get("without_prior_scenario"):
            changed_scenario += 1
    return {
        "date": payload.get("date"),
        "phase": payload.get("phase"),
        "row_count": len(rows),
        "changed_bonus_count": changed_bonus,
        "changed_scenario_count": changed_scenario,
        "symbols": [symbol for symbol in symbols if symbol],
        "with_prior_path": payload.get("with_prior_path"),
        "without_prior_path": payload.get("without_prior_path"),
    }


def build_summary(date_key: str, lookback_days: int, phases: list[str]) -> dict[str, Any]:
    paths = compare_paths(date_key, lookback_days, phases)
    items = [summarize_compare_payload(read_json(path)) for path in paths]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "date": date_key,
        "lookback_days": lookback_days,
        "phases": phases,
        "item_count": len(items),
        "items": items,
        "read_only": True,
        "comparison_scope": "ranking_and_explanation_only",
    }


def summary_json_path(date_key: str) -> Path:
    return TRACK_PATH / f"opening_scenario_prior_compare_summary_{date_key}.json"


def summary_md_path(date_key: str) -> Path:
    return OUTPUT_PATH / f"opening_scenario_prior_compare_summary_{date_key}.md"


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Opening Scenario Prior Compare Summary {summary['date']}",
        "",
        f"- lookback_days: `{summary['lookback_days']}`",
        f"- phases: `{', '.join(summary['phases'])}`",
        f"- item_count: `{summary['item_count']}`",
        "- boundary: read-only compare; ranking and explanation only.",
        "",
    ]
    for item in summary.get("items", []):
        if not isinstance(item, dict):
            continue
        lines.extend(
            [
                f"## {item.get('date')} {item.get('phase')}",
                f"- rows: `{item.get('row_count')}`",
                f"- changed_bonus_count: `{item.get('changed_bonus_count')}`",
                f"- changed_scenario_count: `{item.get('changed_scenario_count')}`",
                f"- symbols: `{', '.join(item.get('symbols', []))}`",
                "",
            ]
        )
    return "\n".join(lines)


def write_summary(summary: dict[str, Any]) -> dict[str, str]:
    json_path = summary_json_path(str(summary["date"]))
    md_path = summary_md_path(str(summary["date"]))
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(summary) + "\n", encoding="utf-8")
    return {"summary_path": str(json_path), "markdown_path": str(md_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = normalize_date(str(args.date))
    summary = build_summary(date_key, int(args.lookback_days), [str(phase) for phase in args.phases])
    if bool(args.write):
        outputs = write_summary(summary)
        print(json.dumps({"ok": True, "outputs": outputs, "item_count": summary["item_count"]}, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(os.sys.argv[1:]))
