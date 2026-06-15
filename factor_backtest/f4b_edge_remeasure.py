#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Remeasure F4b intraday edge with fire-to-EOD style metrics."""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from statistics import median
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "factor_backtest"))

import guidance_engine_replay as replay
import replay_ths_intraday_watch_universe as ths_universe

REPORT_DIR = BASE_DIR / "track" / "handoffs"
REPORT_MD = REPORT_DIR / "F4b_edge_remeasure_20260615.md"
REPORT_CSV = REPORT_DIR / "F4b_edge_remeasure_20260615.csv"
REPORT_JSON = REPORT_DIR / "F4b_edge_remeasure_20260615.json"
START_DATE = "20260519"
END_DATE = "20260612"


@dataclass(frozen=True)
class MeasureThreshold:
    hit: float
    fp: float


def rounded(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 4)


def percent_return(base: float, target: float) -> float | None:
    if base <= 0:
        return None
    return rounded((target - base) / base * 100.0)


def quantile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    rows = sorted(values)
    index = int(round((len(rows) - 1) * ratio))
    index = max(0, min(index, len(rows) - 1))
    return rounded(rows[index])


def stats(values: list[float], threshold: MeasureThreshold | None = None) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "p25": None, "p75": None, "hit_rate": None, "fp_rate": None}
    result = {
        "n": len(values),
        "mean": rounded(sum(values) / len(values)),
        "median": rounded(median(values)),
        "p25": quantile(values, 0.25),
        "p75": quantile(values, 0.75),
        "hit_rate": None,
        "fp_rate": None,
    }
    if threshold is not None:
        result["hit_rate"] = rounded(sum(1 for value in values if value > threshold.hit) / len(values))
        result["fp_rate"] = rounded(sum(1 for value in values if value < threshold.fp) / len(values))
    return result


def build_metrics(day_bars: list[dict[str, Any]], index: int, next_day_bars: list[dict[str, Any]], fire_time: datetime) -> dict[str, Any]:
    fire_close = float(day_bars[index]["close"])
    eod_close = float(day_bars[-1]["close"])
    late_session_skip = fire_time.time() > time(14, 55)
    truncated_30m = fire_time.time() > time(14, 30)
    target_index = min(index + 6, len(day_bars) - 1)
    fire_plus_30m_close = float(day_bars[-1]["close"]) if truncated_30m else float(day_bars[target_index]["close"])
    after_rows = day_bars[index + 1 :]
    intraday_max_after_fire = max((float(row["high"]) for row in after_rows), default=fire_close)
    next_open = float(next_day_bars[0]["open"]) if next_day_bars else None
    return {
        "fire_close": rounded(fire_close),
        "eod_close": rounded(eod_close),
        "fire_plus_30m_close": rounded(fire_plus_30m_close),
        "intraday_max_after_fire": rounded(intraday_max_after_fire),
        "ret_fire_to_eod": percent_return(fire_close, eod_close),
        "ret_fire_to_fire30m": percent_return(fire_close, fire_plus_30m_close),
        "ret_fire_to_max": percent_return(fire_close, intraday_max_after_fire),
        "ret_next_open": percent_return(fire_close, next_open) if next_open is not None else None,
        "truncated_30m": truncated_30m,
        "late_session_skip": late_session_skip,
    }


def replay_with_metrics(prepared_days: list[replay.PreparedCandidateDay]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for prepared in prepared_days:
        item = dict(prepared.item)
        prior = replay.eng.prior_level(item)
        state: dict[str, Any] = {}
        seen_keys: set[tuple[str, str]] = set()
        for index in range(len(prepared.day_bars)):
            now = prepared.day_bars[index]["time"] + timedelta(minutes=5, seconds=60)
            kline_rows = replay.engine_rows(prepared.history_bars + prepared.day_bars[: index + 1])
            snapshot = replay.build_snapshot(prepared.day_bars, index, prepared.pre_close, prepared.limit_up, now)
            kpl = replay.kpl_payload(prepared.kpl_truth, now)
            fundflow = replay.fundflow_payload(prepared.fundflow_truth, now)
            fresh = replay.eng.freshness_report(snapshot, kline_rows, kpl, now)
            zone = replay.eng.session_zone(now)
            closed = replay.eng.closed_5m_rows(kline_rows, now=now)
            alert_close = closed[-1].get("close") if closed else None
            try:
                boundaries = replay.generated_ths_boundaries(
                    "bullish",
                    {"close": alert_close, "sub_event": "guidance_watch_breakout"},
                    snapshot,
                    kline_rows,
                    kpl,
                    now=now,
                )
            except Exception as exc:
                boundaries = {"allow": False, "reason": f"boundary_failed:{type(exc).__name__}"}
            detections = replay.detections_for_context(item, snapshot, kpl, fundflow, kline_rows, boundaries, now, state)
            for detection in detections:
                if not detection:
                    continue
                action = str(detection.get("guidance_action") or "")
                signal_family = str(detection.get("signal_family") or "")
                dedupe_key = (signal_family, action)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                zones = replay.eng.forbidden_zones(detection, fresh, zone, prior, item)
                gate_level, why = replay.eng.assign_gate_level(detection, prior, fresh, zones)
                record = {
                    "trade_date": prepared.trade_date,
                    "ts_code": prepared.candidate.ts_code,
                    "name": prepared.candidate.name,
                    "source_family": prepared.candidate.source_family,
                    "signal_family": signal_family,
                    "guidance_action": action,
                    "direction": detection.get("direction"),
                    "fire_time": now.strftime("%H:%M:%S"),
                    "gate_level": gate_level,
                    "why_not_stronger": why,
                    "prior": prior,
                    "evidence_sources": list(detection.get("evidence_sources") or []),
                    "boundary_reason": boundaries.get("reason"),
                    "boundary_allow": boundaries.get("allow"),
                    "event_family": replay.classify_event_family(
                        {
                            "signal_family": signal_family,
                            "why_not_stronger": why,
                            "evidence_sources": list(detection.get("evidence_sources") or []),
                            "prior": prior,
                        }
                    ),
                }
                record.update(build_metrics(prepared.day_bars, index, prepared.next_day_bars, now))
                rows.append(record)
    return rows


def filter_family(rows: list[dict[str, Any]], family: str) -> list[dict[str, Any]]:
    return [row for row in rows if str(row.get("event_family") or "") == family]


def usable_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if not bool(row.get("late_session_skip"))]


def summarize_family(rows: list[dict[str, Any]]) -> dict[str, Any]:
    usable = usable_rows(rows)
    return {
        "total": len(rows),
        "usable": len(usable),
        "unique_codes": len({str(row.get("ts_code") or "") for row in rows}),
        "unique_trade_days": len({str(row.get("trade_date") or "") for row in rows}),
        "late_session_skip": sum(1 for row in rows if row.get("late_session_skip")),
        "data_missing": sum(1 for row in usable if row.get("ret_fire_to_eod") is None),
        "ret_fire_to_eod": stats([float(row["ret_fire_to_eod"]) for row in usable if row.get("ret_fire_to_eod") is not None], MeasureThreshold(hit=2.0, fp=-2.0)),
        "ret_fire_to_fire30m": stats([float(row["ret_fire_to_fire30m"]) for row in usable if row.get("ret_fire_to_fire30m") is not None], MeasureThreshold(hit=1.0, fp=-1.0)),
        "ret_fire_to_max": stats([float(row["ret_fire_to_max"]) for row in usable if row.get("ret_fire_to_max") is not None]),
        "ret_next_open": stats([float(row["ret_next_open"]) for row in usable if row.get("ret_next_open") is not None]),
    }


def decision_row(summary: dict[str, Any]) -> tuple[int, str, str]:
    usable = int(summary["usable"])
    eod = summary["ret_fire_to_eod"]
    fire30 = summary["ret_fire_to_fire30m"]
    eod_mean = eod["mean"]
    eod_hit = eod["hit_rate"]
    fire30_mean = fire30["mean"]
    if usable < 10:
        return 1, "数据不足", "维持当前 manual_review，再收集 1-2 个月数据回测"
    if eod_mean is not None and eod_hit is not None and eod_mean > 0.5 and eod_hit > 0.5:
        if fire30_mean is not None and fire30_mean > 0:
            return 2, "F4b 站住了", "保留 manual_review；可考虑让 money+prior2 重新解封 high_conviction"
        return 2, "F4b 站住了", "保留 manual_review；是否解封 high_conviction 由你决定"
    if eod_mean is not None and eod_hit is not None and eod_mean > 0 and eod_hit > 0.4:
        return 3, "边缘有效", "保留当前定位（manual_review），下一轮再校准"
    if eod_mean is not None and fire30_mean is not None and eod_mean <= 0 and fire30_mean <= 0:
        return 4, "F4b 无 edge", "删除整个 detect_intraday_strength 家族（是否执行由你拍板）"
    if eod_mean is not None and fire30_mean is not None and eod_mean > 0 and fire30_mean < 0:
        return 5, "F4b 是慢热信号", "保留 manual_review，但建议加 30 分钟观察期延迟推送"
    return 0, "未命中预设情形", "数据摆出，由你拍板"


def write_csv(rows: list[dict[str, Any]]) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "trade_date",
        "ts_code",
        "name",
        "event_family",
        "signal_family",
        "guidance_action",
        "gate_level",
        "prior",
        "fire_time",
        "fire_close",
        "eod_close",
        "fire_plus_30m_close",
        "intraday_max_after_fire",
        "ret_fire_to_eod",
        "ret_fire_to_fire30m",
        "ret_fire_to_max",
        "ret_next_open",
        "truncated_30m",
        "late_session_skip",
        "boundary_reason",
        "boundary_allow",
        "why_not_stronger",
        "evidence_sources",
    ]
    with REPORT_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            payload = dict(row)
            payload["evidence_sources"] = json.dumps(payload.get("evidence_sources") or [], ensure_ascii=False)
            writer.writerow({key: payload.get(key) for key in fieldnames})


def markdown_table(summary: dict[str, Any]) -> list[str]:
    return [
        "| metric | n | mean | median | p25 | p75 | hit_rate | fp_rate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
        f"| fire→EOD | {summary['ret_fire_to_eod']['n']} | {summary['ret_fire_to_eod']['mean']} | {summary['ret_fire_to_eod']['median']} | {summary['ret_fire_to_eod']['p25']} | {summary['ret_fire_to_eod']['p75']} | {summary['ret_fire_to_eod']['hit_rate']} | {summary['ret_fire_to_eod']['fp_rate']} |",
        f"| fire→fire+30m | {summary['ret_fire_to_fire30m']['n']} | {summary['ret_fire_to_fire30m']['mean']} | {summary['ret_fire_to_fire30m']['median']} | {summary['ret_fire_to_fire30m']['p25']} | {summary['ret_fire_to_fire30m']['p75']} | {summary['ret_fire_to_fire30m']['hit_rate']} | {summary['ret_fire_to_fire30m']['fp_rate']} |",
        f"| fire→日内最高 | {summary['ret_fire_to_max']['n']} | {summary['ret_fire_to_max']['mean']} | {summary['ret_fire_to_max']['median']} | {summary['ret_fire_to_max']['p25']} | {summary['ret_fire_to_max']['p75']} | - | - |",
        f"| next-open(对照) | {summary['ret_next_open']['n']} | {summary['ret_next_open']['mean']} | {summary['ret_next_open']['median']} | {summary['ret_next_open']['p25']} | {summary['ret_next_open']['p75']} | - | - |",
    ]


def top_bottom_lines(rows: list[dict[str, Any]], key: str, limit: int) -> list[str]:
    usable = [row for row in rows if row.get(key) is not None and not row.get("late_session_skip")]
    top = sorted(usable, key=lambda item: float(item[key]), reverse=True)[:limit]
    bottom = sorted(usable, key=lambda item: float(item[key]))[:limit]
    lines = []
    lines.append(f"- top {limit}:")
    for row in top:
        lines.append(f"  {row['trade_date']} {row['ts_code']} {row['name']} {row[key]} fire={row['fire_time']} evidence={row['evidence_sources']}")
    lines.append(f"- bottom {limit}:")
    for row in bottom:
        lines.append(f"  {row['trade_date']} {row['ts_code']} {row['name']} {row[key]} fire={row['fire_time']} evidence={row['evidence_sources']}")
    return lines


def build_report(f4b_rows: list[dict[str, Any]], f4b_summary: dict[str, Any], f5_summary: dict[str, Any] | None, row_id: int, label: str, action: str) -> str:
    lines: list[str] = [
        "# F4b edge 重测——窗口 20260519-20260612",
        "",
        f"- generated_at: `{datetime.now().isoformat(timespec='seconds')}`",
        "",
        "## 1. 样本概览",
        f"- F4b money 触发数（二轮收紧后）: {f4b_summary['total']}",
        f"- 可用样本数（剔除 late_session_skip）: {f4b_summary['usable']}",
        f"- 跨越交易日: {f4b_summary['unique_trade_days']}",
        f"- 唯一代码数: {f4b_summary['unique_codes']}",
        f"- late_session_skip 数: {f4b_summary['late_session_skip']}",
        f"- data_missing 数: {f4b_summary['data_missing']}",
        "",
        "## 2. 三组度量聚合",
        "",
    ]
    lines.extend(markdown_table(f4b_summary))
    lines.extend(
        [
            "",
            "## 3. 与 next-open 对照",
            "",
            "- 上轮 THS 历史 replay（第一轮口径）next-open mean = -2.15%",
            f"- 本轮二轮收紧后 next-open mean = {f4b_summary['ret_next_open']['mean']}%",
            "- 这次主判断看 fire→EOD / fire→30m / fire→日内最高，不用 next-open 单独拍板。",
            "",
            "## 4. 分布尾部",
            "",
        ]
    )
    lines.extend(top_bottom_lines(f4b_rows, "ret_fire_to_eod", 5))
    lines.extend(
        [
            "",
            "## 5. 决策表对照",
            "",
            f"- 本次结果落在第 {row_id} 行",
            f"- 情形: {label}",
            f"- 对应推荐动作: {action}",
            "- 这只是按任务要求映射到决策表的结果，不替你做最终上线/删除决定。",
            "",
            "## 6. 原始数据",
            "",
            f"- CSV: `{REPORT_CSV}`",
            f"- JSON: `{REPORT_JSON}`",
        ]
    )
    if f5_summary is not None:
        lines.extend(
            [
                "",
                "## 7. F5 nice-to-have",
                "",
                f"- F5 可用样本数: {f5_summary['usable']} / 总触发 {f5_summary['total']}",
            ]
        )
        lines.extend(markdown_table(f5_summary))
    return "\n".join(lines) + "\n"


def main() -> None:
    trade_days = replay.resolve_trade_days(START_DATE, END_DATE, 30)
    rows = ths_universe.load_trade_day_rows(START_DATE, END_DATE)
    prepared_days, missing = ths_universe.prepare_days(rows, trade_days)
    all_rows = replay_with_metrics(prepared_days)
    f4b_rows = filter_family(all_rows, "F4b money")
    f5_rows = filter_family(all_rows, "F5_watch_pullback_hold")
    f4b_summary = summarize_family(f4b_rows)
    f5_summary = summarize_family(f5_rows) if f5_rows else None
    row_id, label, action = decision_row(f4b_summary)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": START_DATE, "end": END_DATE},
        "candidate_days": len(prepared_days),
        "missing": missing,
        "f4b_summary": f4b_summary,
        "f5_summary": f5_summary,
        "decision_row": row_id,
        "decision_label": label,
        "decision_action": action,
        "rows": all_rows,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(f4b_rows)
    REPORT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT_MD.write_text(build_report(f4b_rows, f4b_summary, f5_summary, row_id, label, action), encoding="utf-8")
    print(json.dumps({"md_path": str(REPORT_MD), "csv_path": str(REPORT_CSV), "f4b_total": len(f4b_rows), "f4b_usable": f4b_summary["usable"], "decision_row": row_id}, ensure_ascii=False))


if __name__ == "__main__":
    main()
