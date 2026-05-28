#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only edge audit for catalyst_hunter and ai_focus strategy alerts."""

from __future__ import annotations

import glob
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd


BASE_PATH = Path(__file__).resolve().parent.parent
TRACK_PATH = BASE_PATH / "track"
REPORTS_PATH = BASE_PATH / "reports"
DAILY_CACHE_PATH = TRACK_PATH / "daily_cache"
SNAPSHOT_PATH = TRACK_PATH / "snapshots"
AS_OF_DATE = "20260528"
MIN_SAMPLE_SIZE = 30
MIN_EDGE_RATE = 0.50


@dataclass(frozen=True)
class DailyOutcome:
    signal_date: str
    next_trade_date: str
    signal_close: float
    next_open: float
    next_high: float
    next_low: float
    next_close: float


def load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return data


def finite_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def normalize_code(code: Any) -> str:
    clean = str(code or "").strip().upper()
    if not clean:
        return ""
    if "." in clean:
        return clean
    return f"{clean}.SH" if clean.startswith("6") else f"{clean}.SZ"


def load_daily_history() -> pd.DataFrame:
    frames = [pd.read_pickle(path) for path in sorted(DAILY_CACHE_PATH.glob("daily_*.pkl"))]
    if not frames:
        raise FileNotFoundError(f"no daily cache under {DAILY_CACHE_PATH}")
    daily = pd.concat(frames, ignore_index=True)
    daily["trade_date"] = daily["trade_date"].astype(str)
    daily["ts_code"] = daily["ts_code"].astype(str).str.upper()
    return daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def next_day_outcome(daily: pd.DataFrame, ts_code: str, signal_date: str) -> DailyOutcome | None:
    code_rows = daily[(daily["ts_code"] == ts_code) & (daily["trade_date"] >= signal_date)].sort_values("trade_date")
    if code_rows.empty:
        return None
    signal_rows = code_rows[code_rows["trade_date"] == signal_date]
    future_rows = code_rows[code_rows["trade_date"] > signal_date]
    if signal_rows.empty or future_rows.empty:
        return None
    signal_row = signal_rows.iloc[0]
    next_row = future_rows.iloc[0]
    signal_close = finite_float(signal_row.get("close"))
    next_open = finite_float(next_row.get("open"))
    next_high = finite_float(next_row.get("high"))
    next_low = finite_float(next_row.get("low"))
    next_close = finite_float(next_row.get("close"))
    if None in {signal_close, next_open, next_high, next_low, next_close}:
        return None
    return DailyOutcome(
        signal_date=signal_date,
        next_trade_date=str(next_row.get("trade_date")),
        signal_close=float(signal_close),
        next_open=float(next_open),
        next_high=float(next_high),
        next_low=float(next_low),
        next_close=float(next_close),
    )


def pct_change(base: float, current: float) -> float | None:
    if base <= 0:
        return None
    return (current / base - 1.0) * 100.0


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.2f}%"


def fmt_rate(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def catalyst_files() -> list[Path]:
    return sorted(TRACK_PATH.glob("catalyst_hunter_202605*.json"))


def ai_focus_snapshot_files() -> list[Path]:
    return sorted(SNAPSHOT_PATH.glob("yoga_state_202605*.json"))


def build_catalyst_rows(daily: pd.DataFrame) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    considered_dates: list[str] = []
    skipped_dates: list[str] = []
    for path in catalyst_files():
        payload = load_json(path)
        signal_date = str(payload.get("date") or "")
        candidates = payload.get("candidates")
        if not isinstance(candidates, list):
            continue
        considered_here = False
        for item in candidates:
            if not isinstance(item, dict):
                continue
            ts_code = normalize_code(item.get("ts_code"))
            entry_zone = item.get("entry_zone") if isinstance(item.get("entry_zone"), list) else []
            if len(entry_zone) != 2:
                continue
            lower = finite_float(entry_zone[0])
            upper = finite_float(entry_zone[1])
            stop_loss = finite_float(item.get("stop_loss"))
            target = finite_float(item.get("target"))
            if not ts_code or None in {lower, upper, stop_loss, target}:
                continue
            outcome = next_day_outcome(daily, ts_code, signal_date)
            if outcome is None:
                continue
            considered_here = True
            rows.append(
                {
                    "signal_date": signal_date,
                    "next_trade_date": outcome.next_trade_date,
                    "ts_code": ts_code,
                    "name": str(item.get("name") or ""),
                    "sector": str(item.get("sector") or "UNKNOWN"),
                    "entry_lower": float(lower),
                    "entry_upper": float(upper),
                    "stop_loss": float(stop_loss),
                    "target": float(target),
                    "next_open": outcome.next_open,
                    "next_high": outcome.next_high,
                    "next_low": outcome.next_low,
                    "next_close": outcome.next_close,
                    "open_hits_entry_zone": float(lower) <= outcome.next_open <= float(upper),
                    "intraday_hit_target": outcome.next_high >= float(target),
                    "intraday_break_stop": outcome.next_low <= float(stop_loss),
                    "close_above_entry_lower": outcome.next_close >= float(lower),
                }
            )
        if considered_here:
            considered_dates.append(signal_date)
        else:
            skipped_dates.append(signal_date)
    coverage = {
        "ready_n": len(rows),
        "considered_dates": considered_dates,
        "skipped_dates": skipped_dates,
        "daily_max_date": str(daily["trade_date"].max()),
        "source_file_count": len(catalyst_files()),
    }
    return rows, coverage


def summarize_catalyst(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "ready_n": 0,
            "open_hits_entry_zone_rate": None,
            "intraday_hit_target_rate": None,
            "intraday_break_stop_rate": None,
            "close_above_entry_lower_rate": None,
            "sector_rows": [],
            "conclusion": "No ready catalyst_hunter samples with local next-day truth.",
            "has_edge": False,
        }
    total = len(rows)
    open_rate = sum(1 for row in rows if row["open_hits_entry_zone"]) / total
    target_rate = sum(1 for row in rows if row["intraday_hit_target"]) / total
    stop_rate = sum(1 for row in rows if row["intraday_break_stop"]) / total
    close_rate = sum(1 for row in rows if row["close_above_entry_lower"]) / total
    sector_rows = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["sector"]), []).append(row)
    for sector, items in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
        sector_total = len(items)
        sector_rows.append(
            {
                "sector": sector,
                "n": sector_total,
                "open_hits_entry_zone_rate": sum(1 for row in items if row["open_hits_entry_zone"]) / sector_total,
                "intraday_hit_target_rate": sum(1 for row in items if row["intraday_hit_target"]) / sector_total,
                "intraday_break_stop_rate": sum(1 for row in items if row["intraday_break_stop"]) / sector_total,
            }
        )
    has_edge = total >= MIN_SAMPLE_SIZE and target_rate >= MIN_EDGE_RATE
    if total < MIN_SAMPLE_SIZE:
        conclusion = f"Sample N={total} < {MIN_SAMPLE_SIZE}; no edge, do not wire notifications."
    elif target_rate < MIN_EDGE_RATE:
        conclusion = f"Next-day target hit rate {target_rate:.1%} < {MIN_EDGE_RATE:.0%}; no edge, do not wire notifications."
    else:
        conclusion = f"Next-day target hit rate {target_rate:.1%} with N={total}; edge exists on the audited local-truth window."
    return {
        "ready_n": total,
        "open_hits_entry_zone_rate": open_rate,
        "intraday_hit_target_rate": target_rate,
        "intraday_break_stop_rate": stop_rate,
        "close_above_entry_lower_rate": close_rate,
        "sector_rows": sector_rows,
        "conclusion": conclusion,
        "has_edge": has_edge,
    }


def build_ai_focus_rows(daily: pd.DataFrame) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    considered_dates: list[str] = []
    skipped_dates: list[str] = []
    for path in ai_focus_snapshot_files():
        payload = load_json(path)
        signal_date = str(payload.get("date") or "")
        top10 = payload.get("top10")
        if not isinstance(top10, list):
            continue
        considered_here = False
        for item in top10:
            if not isinstance(item, dict):
                continue
            ts_code = normalize_code(item.get("ts_code"))
            if not ts_code:
                continue
            outcome = next_day_outcome(daily, ts_code, signal_date)
            if outcome is None:
                continue
            considered_here = True
            rows.append(
                {
                    "signal_date": signal_date,
                    "next_trade_date": outcome.next_trade_date,
                    "ts_code": ts_code,
                    "name": str(item.get("name") or ""),
                    "source": str(item.get("source") or "UNKNOWN"),
                    "inst_score": finite_float(item.get("inst_score")) or 0.0,
                    "signal_close": outcome.signal_close,
                    "next_open": outcome.next_open,
                    "next_close": outcome.next_close,
                    "next_open_return_pct": pct_change(outcome.signal_close, outcome.next_open),
                    "next_close_return_pct": pct_change(outcome.signal_close, outcome.next_close),
                    "next_open_positive": outcome.next_open > outcome.signal_close,
                    "next_close_positive": outcome.next_close > outcome.signal_close,
                }
            )
        if considered_here:
            considered_dates.append(signal_date)
        else:
            skipped_dates.append(signal_date)
    coverage = {
        "ready_n": len(rows),
        "considered_dates": considered_dates,
        "skipped_dates": skipped_dates,
        "daily_max_date": str(daily["trade_date"].max()),
        "source_file_count": len(ai_focus_snapshot_files()),
    }
    return rows, coverage


def summarize_ai_focus(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {
            "ready_n": 0,
            "next_open_positive_rate": None,
            "next_close_positive_rate": None,
            "avg_next_open_return_pct": None,
            "avg_next_close_return_pct": None,
            "source_rows": [],
            "conclusion": "No ready ai_focus top10 samples with local next-day truth.",
            "has_edge": False,
        }
    total = len(rows)
    open_positive = sum(1 for row in rows if row["next_open_positive"]) / total
    close_positive = sum(1 for row in rows if row["next_close_positive"]) / total
    avg_open = sum(float(row["next_open_return_pct"] or 0.0) for row in rows) / total
    avg_close = sum(float(row["next_close_return_pct"] or 0.0) for row in rows) / total
    source_rows = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["source"]), []).append(row)
    for source, items in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
        source_total = len(items)
        source_rows.append(
            {
                "source": source,
                "n": source_total,
                "next_open_positive_rate": sum(1 for row in items if row["next_open_positive"]) / source_total,
                "next_close_positive_rate": sum(1 for row in items if row["next_close_positive"]) / source_total,
                "avg_next_open_return_pct": sum(float(row["next_open_return_pct"] or 0.0) for row in items) / source_total,
                "avg_next_close_return_pct": sum(float(row["next_close_return_pct"] or 0.0) for row in items) / source_total,
            }
        )
    has_edge = total >= MIN_SAMPLE_SIZE and close_positive >= MIN_EDGE_RATE
    if total < MIN_SAMPLE_SIZE:
        conclusion = f"Sample N={total} < {MIN_SAMPLE_SIZE}; no edge, do not wire notifications."
    elif close_positive < MIN_EDGE_RATE:
        conclusion = f"Next-day close positive rate {close_positive:.1%} < {MIN_EDGE_RATE:.0%}; no edge, do not wire notifications."
    else:
        conclusion = f"Next-day close positive rate {close_positive:.1%} with N={total}; edge exists on the audited local-truth window."
    return {
        "ready_n": total,
        "next_open_positive_rate": open_positive,
        "next_close_positive_rate": close_positive,
        "avg_next_open_return_pct": avg_open,
        "avg_next_close_return_pct": avg_close,
        "source_rows": source_rows,
        "conclusion": conclusion,
        "has_edge": has_edge,
    }


def write_markdown(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def render_catalyst_report(coverage: dict[str, Any], summary: dict[str, Any]) -> None:
    report_path = REPORTS_PATH / f"catalyst_hunter_edge_audit_{AS_OF_DATE}.md"
    sector_rows = [
        [
            str(row["sector"]),
            str(row["n"]),
            fmt_rate(row["open_hits_entry_zone_rate"]),
            fmt_rate(row["intraday_hit_target_rate"]),
            fmt_rate(row["intraday_break_stop_rate"]),
        ]
        for row in summary["sector_rows"][:12]
    ]
    lines = [
        "# catalyst_hunter Edge Audit",
        "",
        f"- As of: `{AS_OF_DATE}`",
        f"- Local truth window: next-day daily cache available through `{coverage['daily_max_date']}` only",
        f"- Ready sample N: `{summary['ready_n']}`",
        f"- Source files scanned: `{coverage['source_file_count']}`",
        f"- Considered signal dates: `{', '.join(coverage['considered_dates']) if coverage['considered_dates'] else 'none'}`",
        "",
        "## One-line Conclusion",
        "",
        summary["conclusion"],
        "",
        "## Aggregate Metrics",
        "",
        markdown_table(
            ["Metric", "Value"],
            [
                ["Next-day open hits entry_zone", fmt_rate(summary["open_hits_entry_zone_rate"])],
                ["Next-day intraday hits target", fmt_rate(summary["intraday_hit_target_rate"])],
                ["Next-day intraday breaks stop_loss", fmt_rate(summary["intraday_break_stop_rate"])],
                ["Next-day close >= entry_zone lower", fmt_rate(summary["close_above_entry_lower_rate"])],
            ],
        ),
        "",
        "## Sector Breakdown",
        "",
        markdown_table(
            ["Sector", "N", "Open In Entry Zone", "Hit Target", "Break Stop"],
            sector_rows or [["none", "0", "N/A", "N/A", "N/A"]],
        ),
        "",
        "## Audit Boundary",
        "",
        "- Read-only audit using local `track/catalyst_hunter_202605*.json` and `track/daily_cache/daily_202605*.pkl`.",
        "- No broker/order/push path used.",
        "- Dates without local next-day daily truth were excluded rather than guessed.",
    ]
    write_markdown(report_path, lines)


def render_ai_focus_report(coverage: dict[str, Any], summary: dict[str, Any]) -> None:
    report_path = REPORTS_PATH / f"ai_focus_edge_audit_{AS_OF_DATE}.md"
    source_rows = [
        [
            str(row["source"]),
            str(row["n"]),
            fmt_rate(row["next_open_positive_rate"]),
            fmt_rate(row["next_close_positive_rate"]),
            fmt_pct(row["avg_next_open_return_pct"]),
            fmt_pct(row["avg_next_close_return_pct"]),
        ]
        for row in summary["source_rows"]
    ]
    lines = [
        "# ai_focus Edge Audit",
        "",
        f"- As of: `{AS_OF_DATE}`",
        f"- Local truth window: next-day daily cache available through `{coverage['daily_max_date']}` only",
        f"- Ready sample N: `{summary['ready_n']}`",
        f"- Snapshot files scanned: `{coverage['source_file_count']}`",
        f"- Considered signal dates: `{', '.join(coverage['considered_dates']) if coverage['considered_dates'] else 'none'}`",
        "",
        "## One-line Conclusion",
        "",
        summary["conclusion"],
        "",
        "## Aggregate Metrics",
        "",
        markdown_table(
            ["Metric", "Value"],
            [
                ["Next-day open positive rate", fmt_rate(summary["next_open_positive_rate"])],
                ["Next-day close positive rate", fmt_rate(summary["next_close_positive_rate"])],
                ["Average next-day open return", fmt_pct(summary["avg_next_open_return_pct"])],
                ["Average next-day close return", fmt_pct(summary["avg_next_close_return_pct"])],
            ],
        ),
        "",
        "## Source Breakdown",
        "",
        markdown_table(
            ["Source", "N", "Open Positive", "Close Positive", "Avg Open Return", "Avg Close Return"],
            source_rows or [["none", "0", "N/A", "N/A", "N/A", "N/A"]],
        ),
        "",
        "## Audit Boundary",
        "",
        "- Read-only audit using local `track/snapshots/yoga_state_202605*.json` and `track/daily_cache/daily_202605*.pkl`.",
        "- No broker/order/push path used.",
        "- Dates without local next-day daily truth were excluded rather than guessed.",
    ]
    write_markdown(report_path, lines)


def main() -> int:
    daily = load_daily_history()
    catalyst_rows, catalyst_coverage = build_catalyst_rows(daily)
    catalyst_summary = summarize_catalyst(catalyst_rows)
    render_catalyst_report(catalyst_coverage, catalyst_summary)

    ai_focus_rows, ai_focus_coverage = build_ai_focus_rows(daily)
    ai_focus_summary = summarize_ai_focus(ai_focus_rows)
    render_ai_focus_report(ai_focus_coverage, ai_focus_summary)

    print(
        json.dumps(
            {
                "catalyst_hunter": {
                    "ready_n": catalyst_summary["ready_n"],
                    "has_edge": catalyst_summary["has_edge"],
                    "conclusion": catalyst_summary["conclusion"],
                },
                "ai_focus": {
                    "ready_n": ai_focus_summary["ready_n"],
                    "has_edge": ai_focus_summary["has_edge"],
                    "conclusion": ai_focus_summary["conclusion"],
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
