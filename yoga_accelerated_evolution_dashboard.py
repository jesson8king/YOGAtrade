#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only multi-day dashboard for accelerated evolution ledgers."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
DASHBOARD_SCHEMA_VERSION = "accelerated_evolution_dashboard_v1"
WINDOW_SIZES = (5, 10, 20)
SOURCE_DATA_HARBOR_SAMPLE = "data_harbor_sample"
SOURCE_KPL_RESONANCE = "kpl_resonance"
SOURCE_CATALYST_HUNTER = "catalyst_hunter"
SOURCE_SECTOR_CARRY = "sector_carry"
SOURCE_LABELS = {
    SOURCE_DATA_HARBOR_SAMPLE: "数据港样本",
    SOURCE_KPL_RESONANCE: "KPL共振",
    SOURCE_CATALYST_HUNTER: "catalyst_hunter",
    SOURCE_SECTOR_CARRY: "板块承接票",
}

sys.path.insert(0, str(BASE_PATH))

from yoga_accelerated_evolution import SCHEMA_VERSION as LEDGER_SCHEMA_VERSION
from yoga_accelerated_evolution import summarize_rows
from yoga_runtime import write_task_status


class HistoricalArtifact(TypedDict):
    path: str
    start: str
    end: str


class SourceWindowSummary(TypedDict):
    source: str
    candidate_count: int
    evaluated_count: int
    pending_count: int
    hit_3pct_rate: float | None
    hit_5pct_rate: float | None
    stop_2pct_rate: float | None
    avg_max_high_pct: float | None
    avg_max_drawdown_pct: float | None


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only accelerated evolution dashboard.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Dashboard end date as YYYYMMDD. Defaults to latest ledger date.")
    parser.add_argument("--write", action="store_true", help="Write JSON/Markdown outputs under track/ and output/.")
    return parser.parse_args(list(argv))


def date_key(raw: str) -> str:
    value = str(raw).strip().replace("-", "")
    if not re.fullmatch(r"\d{8}", value):
        raise ValueError(f"invalid date: {raw}")
    return value


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, text + "\n")


def list_ledgers() -> list[dict[str, Any]]:
    ledgers: list[dict[str, Any]] = []
    for path in sorted(TRACK_PATH.glob("accelerated_evolution_shadow_*.json")):
        match = re.fullmatch(r"accelerated_evolution_shadow_(\d{8})\.json", path.name)
        if match is None:
            continue
        payload = read_json(path)
        if payload.get("schema_version") != LEDGER_SCHEMA_VERSION:
            continue
        payload["artifact_path"] = str(path)
        ledgers.append(payload)
    return ledgers


def latest_ledger_date(ledgers: list[dict[str, Any]]) -> str:
    dates = [str(item.get("signal_date") or "") for item in ledgers if str(item.get("signal_date") or "")]
    if not dates:
        raise FileNotFoundError("no accelerated_evolution_shadow_YYYYMMDD.json ledgers found")
    return sorted(dates)[-1]


def selected_dates(ledgers: list[dict[str, Any]], end_date: str, limit: int) -> list[str]:
    dates = sorted({str(item.get("signal_date") or "") for item in ledgers if str(item.get("signal_date") or "") <= end_date})
    if len(dates) <= limit:
        return dates
    return dates[-limit:]


def rows_for_dates(ledgers_by_date: dict[str, dict[str, Any]], dates: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for signal_date in dates:
        ledger = ledgers_by_date[signal_date]
        for row in ledger.get("rows") or []:
            if not isinstance(row, dict):
                continue
            enriched = dict(row)
            enriched["signal_date"] = signal_date
            rows.append(enriched)
    return rows


def pending_count(rows: list[dict[str, Any]]) -> int:
    return sum(1 for row in rows if ((row.get("outcome") or {}).get("status")) == "pending")


def source_effectiveness(rows: list[dict[str, Any]]) -> list[SourceWindowSummary]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        candidate = row.get("candidate") or {}
        tags = candidate.get("source_tags")
        if isinstance(tags, list) and tags:
            normalized = [str(tag) for tag in tags if str(tag)]
        else:
            source = str(candidate.get("source") or "unknown")
            if source == SOURCE_DATA_HARBOR_SAMPLE:
                normalized = [SOURCE_DATA_HARBOR_SAMPLE]
            elif source in {"data_harbor_continuation", "data_harbor_top_sector"}:
                normalized = [SOURCE_SECTOR_CARRY]
            elif source == SOURCE_CATALYST_HUNTER:
                normalized = [SOURCE_CATALYST_HUNTER]
            else:
                normalized = [source]
        for source in normalized:
            grouped.setdefault(source, []).append(row)
    summaries: list[SourceWindowSummary] = []
    ordered_sources = list(SOURCE_LABELS.keys())
    for source in sorted(grouped):
        if source not in SOURCE_LABELS:
            ordered_sources.append(source)
    for source in ordered_sources:
        source_rows = grouped.get(source, [])
        summary = summarize_rows(source_rows)
        summaries.append(
            {
                "source": source,
                "candidate_count": int(summary.get("candidate_count") or 0),
                "evaluated_count": int(summary.get("evaluated_count") or 0),
                "pending_count": int(summary.get("pending_count") or 0),
                "hit_3pct_rate": summary.get("hit_3pct_rate"),
                "hit_5pct_rate": summary.get("hit_5pct_rate"),
                "stop_2pct_rate": summary.get("stop_2pct_rate"),
                "avg_max_high_pct": summary.get("avg_max_high_pct"),
                "avg_max_drawdown_pct": summary.get("avg_max_drawdown_pct"),
            }
        )
    summaries.sort(
        key=lambda item: (
            1 if item["evaluated_count"] > 0 else 0,
            float(item["hit_3pct_rate"]) if item["hit_3pct_rate"] is not None else -1.0,
            -float(item["stop_2pct_rate"]) if item["stop_2pct_rate"] is not None else -1.0,
            float(item["avg_max_high_pct"]) if item["avg_max_high_pct"] is not None else -999.0,
        ),
        reverse=True,
    )
    return summaries


def parse_historical_artifact(path: Path, prefix: str) -> HistoricalArtifact | None:
    pattern = re.compile(rf"{re.escape(prefix)}_(\d{{8}})_(\d{{8}})\.json$")
    match = pattern.fullmatch(path.name)
    if match is None:
        return None
    return {"path": str(path), "start": match.group(1), "end": match.group(2)}


def calendar_span_days(start: str, end: str) -> int:
    start_date = dt.datetime.strptime(start, "%Y%m%d").date()
    end_date = dt.datetime.strptime(end, "%Y%m%d").date()
    return (end_date - start_date).days


def longest_historical_artifact(prefix: str) -> HistoricalArtifact | None:
    best: HistoricalArtifact | None = None
    best_score: tuple[str, int, str] | None = None
    for path in sorted((TRACK_PATH / "kaipanla").glob(f"{prefix}_*.json")):
        artifact = parse_historical_artifact(path, prefix)
        if artifact is None:
            continue
        score = (artifact["end"], calendar_span_days(artifact["start"], artifact["end"]), artifact["start"])
        if best is None or best_score is None or score > best_score:
            best = artifact
            best_score = score
    return best


def historical_reference() -> dict[str, Any]:
    key_sample_artifact = longest_historical_artifact("key_sample_backtest_historical")
    minute_artifact = longest_historical_artifact("minute_confirmation_backtest_top1_historical")
    reference: dict[str, Any] = {
        "deterministic_baseline_ready": False,
        "key_sample_backtest": {},
        "minute_confirmation_top1": {},
    }
    if key_sample_artifact is not None:
        payload = read_json(Path(key_sample_artifact["path"]))
        by_type = ((payload.get("summary") or {}).get("by_type") or {}) if isinstance(payload.get("summary"), dict) else {}
        reference["key_sample_backtest"] = {
            "path": key_sample_artifact["path"],
            "start": key_sample_artifact["start"],
            "end": key_sample_artifact["end"],
            "read_only": bool(payload.get("read_only")),
            "production_behavior_changed": bool(payload.get("production_behavior_changed")),
            "trading_chain_connected": bool(payload.get("trading_chain_connected")),
            "summary": {
                "total_events": ((payload.get("summary") or {}).get("total_events")),
                "combo_positive_rate": ((by_type.get("combo_strong_sector_next_auction_positive") or {}).get("positive_rate")),
                "combo_watchlist_positive_rate": ((by_type.get("combo_strong_sector_next_auction_watchlist") or {}).get("positive_rate")),
                "morning_bidding_positive_rate": ((by_type.get("morning_bidding_top") or {}).get("positive_rate")),
                "sharp_withdrawal_risk_positive_rate": ((by_type.get("sharp_withdrawal_risk") or {}).get("positive_rate")),
            },
        }
    if minute_artifact is not None:
        payload = read_json(Path(minute_artifact["path"]))
        summary = payload.get("summary") or {}
        reference["minute_confirmation_top1"] = {
            "path": minute_artifact["path"],
            "start": minute_artifact["start"],
            "end": minute_artifact["end"],
            "read_only": bool(payload.get("read_only")),
            "production_behavior_changed": bool(payload.get("production_behavior_changed")),
            "trading_chain_connected": bool(payload.get("trading_chain_connected")),
            "summary": {
                "total_candidates": summary.get("total_candidates"),
                "minute_confirm_rate_on_ready": summary.get("minute_confirm_rate_on_ready"),
                "hit_rate_on_minute_confirmed": summary.get("hit_rate_on_minute_confirmed"),
                "minute_lock_rate_on_ready": summary.get("minute_lock_rate_on_ready"),
                "full_day_limit_rate_on_minute_lock": summary.get("full_day_limit_rate_on_minute_lock"),
                "final_ge_8_rate_on_minute_lock": summary.get("final_ge_8_rate_on_minute_lock"),
            },
        }
    key_ready = reference["key_sample_backtest"] or {}
    minute_ready = reference["minute_confirmation_top1"] or {}
    reference["deterministic_baseline_ready"] = bool(
        key_ready
        and minute_ready
        and key_ready.get("read_only")
        and minute_ready.get("read_only")
        and not key_ready.get("production_behavior_changed")
        and not minute_ready.get("production_behavior_changed")
        and not key_ready.get("trading_chain_connected")
        and not minute_ready.get("trading_chain_connected")
    )
    return reference


def build_window_payload(ledgers_by_date: dict[str, dict[str, Any]], end_date: str, window_size: int) -> dict[str, Any]:
    dates = selected_dates(list(ledgers_by_date.values()), end_date, window_size)
    rows = rows_for_dates(ledgers_by_date, dates)
    summary = summarize_rows(rows)
    return {
        "requested_trade_days": window_size,
        "available_signal_days": len(dates),
        "signal_dates": dates,
        "summary": summary,
        "source_effectiveness": source_effectiveness(rows),
        "pending_candidate_count": pending_count(rows),
    }


def build_dashboard(end_date: str) -> dict[str, Any]:
    ledgers = list_ledgers()
    ledgers_by_date: dict[str, dict[str, Any]] = {}
    for ledger in ledgers:
        signal_date = str(ledger.get("signal_date") or "")
        if signal_date and signal_date <= end_date:
            ledgers_by_date[signal_date] = ledger
    if not ledgers_by_date:
        raise FileNotFoundError(f"no ledgers found on or before {end_date}")
    dates = sorted(ledgers_by_date)
    windows = [build_window_payload(ledgers_by_date, end_date, window_size) for window_size in WINDOW_SIZES]
    return {
        "schema_version": DASHBOARD_SCHEMA_VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "signal_date": end_date,
        "evidence_only": True,
        "production_behavior_changed": False,
        "promotion_use_allowed": False,
        "trading_action_allowed": False,
        "source_ledger_dates": dates,
        "source_ledger_paths": [str(ledgers_by_date[signal_date].get("artifact_path") or "") for signal_date in dates],
        "windows": windows,
        "historical_reference": historical_reference(),
        "next_action": "Use this dashboard for promotion gates only after enough evaluated shadow rows accumulate.",
    }


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value * 100:.2f}%"


def fmt_num(value: float | None) -> str:
    if value is None:
        return "NA"
    return f"{value:.2f}"


def render_markdown(dashboard: dict[str, Any]) -> str:
    lines = [
        f"# 加速进化验收看板 | {dashboard['signal_date']}",
        "",
        "## 结论",
        "- 边界：只读影子账本 + 历史验收基线，不接 BUY / AUTO_PASS / AI Gate / stock_pipeline。",
        f"- 已纳入账本的信号日：`{len(dashboard['source_ledger_dates'])}`。",
    ]
    for window in dashboard["windows"]:
        summary = window["summary"]
        top_sources = window["source_effectiveness"][:3]
        lines.extend(
            [
                "",
                f"## 最近 {window['requested_trade_days']} 个交易日",
                f"- 实际覆盖信号日：`{window['available_signal_days']}`；候选数：`{summary['candidate_count']}`；已评估：`{summary['evaluated_count']}`；待评估：`{summary['pending_count']}`。",
                f"- 3% 命中率：`{fmt_pct(summary.get('hit_3pct_rate'))}`；5% 命中率：`{fmt_pct(summary.get('hit_5pct_rate'))}`；-2% 回撤率：`{fmt_pct(summary.get('stop_2pct_rate'))}`。",
                f"- 平均最大涨幅：`{fmt_num(summary.get('avg_max_high_pct'))}`；平均最大回撤：`{fmt_num(summary.get('avg_max_drawdown_pct'))}`。",
            ]
        )
        if top_sources:
            lines.append("- 来源有效性：")
            for item in top_sources:
                lines.append(
                    f"  - `{SOURCE_LABELS.get(item['source'], item['source'])}` 候选 `{item['candidate_count']}` / 已评估 `{item['evaluated_count']}` / "
                    f"3% `{fmt_pct(item['hit_3pct_rate'])}` / 5% `{fmt_pct(item['hit_5pct_rate'])}` / "
                    f"-2% `{fmt_pct(item['stop_2pct_rate'])}` / 平均最大涨幅 `{fmt_num(item['avg_max_high_pct'])}` / "
                    f"平均最大回撤 `{fmt_num(item['avg_max_drawdown_pct'])}`。"
                )
        else:
            lines.append("- 来源有效性：暂无可评估样本。")

    historical = dashboard["historical_reference"]
    key_summary = (historical.get("key_sample_backtest") or {}).get("summary") or {}
    minute_summary = (historical.get("minute_confirmation_top1") or {}).get("summary") or {}
    lines.extend(
        [
            "",
            "## 历史基线",
            f"- deterministic_baseline_ready：`{historical.get('deterministic_baseline_ready')}`。",
            f"- KPL 历史回放：combo positive `{fmt_pct(key_summary.get('combo_positive_rate'))}`；watchlist `{fmt_pct(key_summary.get('combo_watchlist_positive_rate'))}`；morning bidding `{fmt_pct(key_summary.get('morning_bidding_positive_rate'))}`；withdrawal risk `{fmt_pct(key_summary.get('sharp_withdrawal_risk_positive_rate'))}`。",
            f"- 分钟确认 top1：确认通过率 `{fmt_pct(minute_summary.get('minute_confirm_rate_on_ready'))}`；确认后命中率 `{fmt_pct(minute_summary.get('hit_rate_on_minute_confirmed'))}`；minute lock `{fmt_pct(minute_summary.get('minute_lock_rate_on_ready'))}`；lock 后收盘 >=8% `{fmt_pct(minute_summary.get('final_ge_8_rate_on_minute_lock'))}`。",
            "",
            "## 下一步",
            f"- {dashboard['next_action']}",
            "",
        ]
    )
    return "\n".join(lines)


def save_outputs(dashboard: dict[str, Any]) -> dict[str, str]:
    signal_date = str(dashboard["signal_date"])
    json_path = TRACK_PATH / f"accelerated_evolution_dashboard_{signal_date}.json"
    latest_json_path = TRACK_PATH / "accelerated_evolution_dashboard_latest.json"
    md_path = OUTPUT_PATH / f"accelerated_evolution_dashboard_{signal_date}.md"
    audit_path = TRACK_PATH / f"accelerated_evolution_dashboard_{signal_date}.jsonl"
    atomic_write_json(json_path, dashboard)
    atomic_write_json(latest_json_path, dashboard)
    atomic_write_text(md_path, render_markdown(dashboard))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dashboard, ensure_ascii=False, sort_keys=True) + "\n")
    return {
        "json": str(json_path),
        "latest_json": str(latest_json_path),
        "markdown": str(md_path),
        "audit_jsonl": str(audit_path),
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    ledgers = list_ledgers()
    default_end_date = latest_ledger_date(ledgers)
    end_date = date_key(str(args.date)) if args.date else default_end_date
    dashboard = build_dashboard(end_date)
    outputs: dict[str, str] = {}
    if bool(args.write):
        outputs = save_outputs(dashboard)
    latest_window = dashboard["windows"][0]["summary"]
    message = (
        f"accelerated evolution dashboard built for {end_date}: "
        f"candidates={latest_window['candidate_count']} evaluated={latest_window['evaluated_count']} "
        f"pending={latest_window['pending_count']}"
    )
    write_task_status("success", message, outputs=outputs, summary=latest_window)
    print(json.dumps({"ok": True, "message": message, "outputs": outputs, "summary": latest_window}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
