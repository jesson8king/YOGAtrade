"""
盘中异动诊断哨兵 Truth Loop.

Reads intraday_watch JSONL records, backfills objective post-alert price
movement, and writes review artifacts. This module is observation-only: it does
not call trading, AI Gate, stock_pipeline, or push paths.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

import pandas as pd

import intraday_watch
import position_signal_config as cfg


TRUTH_DIR = cfg.REPORT_DIR / "intraday_watch_truth"
FINAL_BAR_CUTOFF = "14:55"


class OutcomeMetrics(TypedDict):
    truth_status: str
    alert_price: float
    last_time: str | None
    last_close: float | None
    ret_to_last_pct: float | None
    post_high: float | None
    post_high_time: str | None
    max_favorable_pct: float | None
    post_low: float | None
    post_low_time: str | None
    max_adverse_pct: float | None
    hit_stop_loss: bool | None
    hit_stop_loss_time: str | None
    hit_target: bool | None
    hit_target_time: str | None
    alignment: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="盘中异动诊断哨兵 Truth Loop")
    parser.add_argument("--date", required=True, help="日期 YYYY-MM-DD / YYYYMMDD / today")
    parser.add_argument(
        "--input",
        action="append",
        required=False,
        help="指定 intraday_watch JSONL; 可重复传。不传则读取该日期全部哨兵产物。",
    )
    return parser.parse_args()


def normalize_date(text: str) -> str:
    return intraday_watch.normalize_date(text)


def truth_status_for_bars(post_bars: pd.DataFrame) -> str:
    if post_bars.empty:
        return "pending_no_post_alert_bars"
    last_time = post_bars.iloc[-1]["time"].strftime("%H:%M")
    if last_time >= FINAL_BAR_CUTOFF:
        return "same_day_final"
    return "same_day_partial"


def input_paths_for_date(trade_date: str, cli_paths: list[str] | None) -> list[Path]:
    if cli_paths:
        paths = [Path(raw) for raw in cli_paths]
    else:
        paths = sorted(intraday_watch.INTRADAY_DIR.glob(f"intraday_watch_{trade_date}_*.jsonl"))
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise FileNotFoundError(f"intraday watch input missing: {missing}")
    if not paths:
        raise FileNotFoundError(f"no intraday watch JSONL for trade_date={trade_date}")
    return paths


def read_jsonl_records(paths: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in paths:
        with path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                text = line.strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid JSONL row path={path} line={line_number}: {exc}") from exc
                row["_source_path"] = str(path)
                records.append(row)
    return records


def record_key(record: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    watch_item = record.get("watch_item") or {}
    alert = record.get("alert") or {}
    diagnosis = record.get("diagnosis") or {}
    return (
        str(alert.get("time") or ""),
        str(watch_item.get("ts_code") or alert.get("ts_code") or ""),
        str(alert.get("category") or ""),
        str(alert.get("sub_event") or ""),
        str(diagnosis.get("action") or ""),
        str(diagnosis.get("confidence") or ""),
    )


def dedupe_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for record in records:
        by_key[record_key(record)] = record
    return sorted(
        by_key.values(),
        key=lambda row: str((row.get("alert") or {}).get("time") or ""),
    )


def percent_change(current_price: float, base_price: float) -> float:
    if base_price <= 0:
        raise ValueError(f"base price must be positive: {base_price}")
    return (current_price - base_price) / base_price * 100.0


def first_hit_time(bars: pd.DataFrame, column: str, threshold: float, operator: str) -> str | None:
    if operator == "le":
        hit = bars[bars[column] <= threshold]
    elif operator == "ge":
        hit = bars[bars[column] >= threshold]
    else:
        raise ValueError(f"invalid operator: {operator}")
    if hit.empty:
        return None
    return hit.iloc[0]["time"].strftime("%Y-%m-%d %H:%M:%S")


def alignment_for_action(action: str, metrics: OutcomeMetrics) -> str:
    if metrics["truth_status"] == "pending_no_post_alert_bars":
        return "pending"
    ret_to_last = metrics["ret_to_last_pct"]
    max_favorable = metrics["max_favorable_pct"]
    max_adverse = metrics["max_adverse_pct"]
    if ret_to_last is None or max_favorable is None or max_adverse is None:
        return "pending"
    if action in {"reduce", "exit", "drop"}:
        if ret_to_last <= -0.5 or max_adverse <= -1.0:
            return "aligned_risk_reduced"
        if max_favorable >= 2.0 and max_adverse > -1.0:
            return "against_missed_upside"
        return "inconclusive"
    if action in {"add", "enter"}:
        if ret_to_last >= 0.5 or max_favorable >= 1.0:
            return "aligned_opportunity_confirmed"
        if max_adverse <= -1.0:
            return "against_drawdown"
        return "inconclusive"
    if action in {"hold", "wait"}:
        if abs(ret_to_last) < 0.5 and max_adverse > -1.0:
            return "aligned_no_action"
        return "inconclusive"
    return "unknown_action"


def compute_outcome(record: dict[str, Any], bars: pd.DataFrame) -> OutcomeMetrics:
    alert = record.get("alert") or {}
    watch_item = record.get("watch_item") or {}
    diagnosis = record.get("diagnosis") or {}
    alert_time = pd.Timestamp(str(alert["time"]))
    alert_price = float(alert["close"])
    post_bars = bars[bars["time"] >= alert_time].copy()

    if post_bars.empty:
        metrics: OutcomeMetrics = {
            "truth_status": "pending_no_post_alert_bars",
            "alert_price": alert_price,
            "last_time": None,
            "last_close": None,
            "ret_to_last_pct": None,
            "post_high": None,
            "post_high_time": None,
            "max_favorable_pct": None,
            "post_low": None,
            "post_low_time": None,
            "max_adverse_pct": None,
            "hit_stop_loss": None,
            "hit_stop_loss_time": None,
            "hit_target": None,
            "hit_target_time": None,
            "alignment": "pending",
        }
        return metrics

    high_idx = post_bars["high"].idxmax()
    low_idx = post_bars["low"].idxmin()
    post_high = float(post_bars.loc[high_idx, "high"])
    post_low = float(post_bars.loc[low_idx, "low"])
    last_close = float(post_bars.iloc[-1]["close"])
    stop_loss = watch_item.get("stop_loss")
    target = watch_item.get("target")
    stop_hit_time = None if stop_loss is None else first_hit_time(post_bars, "low", float(stop_loss), "le")
    target_hit_time = None if target is None else first_hit_time(post_bars, "high", float(target), "ge")
    metrics: OutcomeMetrics = {
        "truth_status": truth_status_for_bars(post_bars),
        "alert_price": alert_price,
        "last_time": post_bars.iloc[-1]["time"].strftime("%Y-%m-%d %H:%M:%S"),
        "last_close": last_close,
        "ret_to_last_pct": round(percent_change(last_close, alert_price), 2),
        "post_high": post_high,
        "post_high_time": post_bars.loc[high_idx, "time"].strftime("%Y-%m-%d %H:%M:%S"),
        "max_favorable_pct": round(percent_change(post_high, alert_price), 2),
        "post_low": post_low,
        "post_low_time": post_bars.loc[low_idx, "time"].strftime("%Y-%m-%d %H:%M:%S"),
        "max_adverse_pct": round(percent_change(post_low, alert_price), 2),
        "hit_stop_loss": None if stop_loss is None else stop_hit_time is not None,
        "hit_stop_loss_time": stop_hit_time,
        "hit_target": None if target is None else target_hit_time is not None,
        "hit_target_time": target_hit_time,
        "alignment": "pending",
    }
    metrics["alignment"] = alignment_for_action(str(diagnosis.get("action") or "").lower(), metrics)
    return metrics


def enrich_records(records: list[dict[str, Any]], trade_date: str) -> list[dict[str, Any]]:
    by_code: dict[str, pd.DataFrame] = {}
    enriched: list[dict[str, Any]] = []
    for record in records:
        watch_item = record.get("watch_item") or {}
        alert = record.get("alert") or {}
        ts_code = str(watch_item.get("ts_code") or alert.get("ts_code") or "")
        if not ts_code:
            raise ValueError(f"record missing ts_code: {record}")
        if ts_code not in by_code:
            by_code[ts_code] = intraday_watch.fetch_minute_bars(ts_code, trade_date)
        bars = by_code[ts_code]
        if bars.empty:
            raise ValueError(f"minute bars empty for ts_code={ts_code} trade_date={trade_date}")
        enriched_record = dict(record)
        enriched_record["truth"] = compute_outcome(record, bars)
        enriched.append(enriched_record)
    return enriched


def normalize_for_json(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        for record in records:
            normalized = json.loads(json.dumps(record, ensure_ascii=False, default=normalize_for_json))
            handle.write(json.dumps(normalized, ensure_ascii=False) + "\n")
    tmp_path.replace(path)


def format_pct(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:+.2f}%"


def render_markdown(records: list[dict[str, Any]], trade_date: str) -> str:
    alignment_counts = Counter(str((record.get("truth") or {}).get("alignment") or "-") for record in records)
    status_counts = Counter(str((record.get("truth") or {}).get("truth_status") or "-") for record in records)
    lines: list[str] = []
    lines.append(f"# 盘中异动诊断哨兵 Truth Loop {trade_date}")
    lines.append("")
    lines.append(f"- 回填记录数: {len(records)}")
    lines.append(f"- 真值状态: {dict(status_counts)}")
    lines.append(f"- 对齐判断: {dict(alignment_counts)}")
    lines.append(f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("时间 | 票 | 异动 | 动作 | conf | alert价 | last收益 | 最大上冲 | 最大回撤 | 对齐")
    lines.append("--- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---")
    for record in records:
        watch_item = record.get("watch_item") or {}
        alert = record.get("alert") or {}
        diagnosis = record.get("diagnosis") or {}
        truth = record.get("truth") or {}
        lines.append(
            " | ".join(
                [
                    str(alert.get("time", ""))[-8:-3],
                    f"{watch_item.get('ts_code', alert.get('ts_code', ''))} {watch_item.get('name', '')}",
                    f"{alert.get('category', '-')}/{alert.get('sub_event', '-')}",
                    str(diagnosis.get("action") or "-"),
                    f"{float(diagnosis.get('confidence') or 0.0):.2f}" if diagnosis else "-",
                    f"{float(alert.get('close') or 0.0):.2f}",
                    format_pct(truth.get("ret_to_last_pct")),
                    format_pct(truth.get("max_favorable_pct")),
                    format_pct(truth.get("max_adverse_pct")),
                    str(truth.get("alignment") or "-"),
                ],
            ),
        )
    lines.append("")
    return "\n".join(lines)


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


def main() -> None:
    args = parse_args()
    trade_date = normalize_date(args.date)
    paths = input_paths_for_date(trade_date, args.input)
    records = dedupe_records(read_jsonl_records(paths))
    enriched = enrich_records(records, trade_date)
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = TRUTH_DIR / f"intraday_truth_{trade_date}_{run_stamp}.jsonl"
    md_path = TRUTH_DIR / f"intraday_truth_{trade_date}_{run_stamp}.md"
    write_jsonl(jsonl_path, enriched)
    write_text(md_path, render_markdown(enriched, trade_date))
    print(f"[done] records={len(enriched)} jsonl={jsonl_path}")
    print(f"[done] md={md_path}")


if __name__ == "__main__":
    main()
