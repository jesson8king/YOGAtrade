#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA daily brief for held and watched stocks.

Joins the unified manual copilot universe (yoga_watch_universe: broker position
snapshot + ths self-selected + catalyst shadow + kpl lock king + opening anchor
diffusion) with the day's board observations, high-conviction registry signals,
and post-close OHLC into one decision-support page:
section A = holdings, section B = watchlist, section C = new candidates.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
TATA_V1_PATH = TRACK_PATH / "tata_v1"
DAILY_CACHE_PATH = BASE_PATH / "daily_cache"
SCHEMA_VERSION = "tata_daily_brief_v2_unified_universe"
STALE_SOURCE_AGE_DAYS = 5
PROJECT_NAME = "TATA Daily Brief"
NEW_CANDIDATE_LIMIT = 3
NEAR_STOP_CUSHION_PCT = 2.0
SHARP_DROP_PCT = -5.0
SNAPSHOT_WARNING_TRADE_DAYS = 3

BOARD_SECTION_KEYS = (
    ("urgent", "urgent_review_board_section_rows"),
    ("repair", "repair_review_board_section_rows"),
    ("watch", "watch_review_board_section_rows"),
    ("watch_summary", "watch_summary_board_section_rows"),
    ("shadow", "shadow_suppressed_board_section_rows"),
)

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json
from tata_high_conviction_contracts import validate_no_trading_payload
from yoga_watch_universe import date_age_days
from yoga_watch_universe import load_manual_position_universe
from yoga_watch_universe import load_market_watch_universe
from yoga_watch_universe import trade_day_age


JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the read-only TATA daily brief.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: path={path}")
    return data


def numeric(value: object) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def load_daily_quotes(trade_date: str) -> tuple[dict[str, JsonObject], bool]:
    csv_path = DAILY_CACHE_PATH / trade_date / "daily.csv"
    if not csv_path.exists():
        return {}, False
    import csv

    quotes: dict[str, JsonObject] = {}
    # utf-8-sig: daily.csv may carry a BOM, which would corrupt the first fieldname
    with csv_path.open("r", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            ts_code = normalize_ts_code(row.get("ts_code"))
            quotes[ts_code] = {
                "close": numeric(row.get("close")),
                "pct_chg": numeric(row.get("pct_chg")),
                "high": numeric(row.get("high")),
                "low": numeric(row.get("low")),
            }
    return quotes, True


def load_board_hits(trade_date: str) -> tuple[dict[str, list[JsonObject]], bool]:
    board_path = TATA_V1_PATH / f"tata_phase11_manual_review_board_{trade_date}.json"
    board = read_json(board_path)
    hits: dict[str, list[JsonObject]] = {}
    for section_label, section_key in BOARD_SECTION_KEYS:
        rows = board.get(section_key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            ts_code = normalize_ts_code(row.get("ts_code"))
            if not ts_code:
                continue
            hits.setdefault(ts_code, []).append(
                {
                    "board_section": section_label,
                    "semantic_state": str(row.get("semantic_state", "")),
                    "reason": str(row.get("reason", "")),
                    "human_review_priority": str(row.get("human_review_priority", "")),
                }
            )
    return hits, board_path.exists()


def load_registry_signals(trade_date: str) -> tuple[dict[str, JsonObject], bool]:
    registry_path = TRACK_PATH / f"high_conviction_candidate_registry_{trade_date}.json"
    registry = read_json(registry_path)
    candidates = registry.get("candidates") if isinstance(registry.get("candidates"), list) else []
    signals: dict[str, JsonObject] = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        ts_code = normalize_ts_code(candidate.get("ts_code") or candidate.get("code"))
        if not ts_code:
            continue
        signals[ts_code] = {
            "name": str(candidate.get("name", "")),
            "source_families": list(candidate.get("source_families", []))
            if isinstance(candidate.get("source_families"), list)
            else [],
            "clean_core_source_families": list(candidate.get("clean_core_source_families", []))
            if isinstance(candidate.get("clean_core_source_families"), list)
            else [],
            "aggregate_score": numeric(candidate.get("aggregate_score")),
            "evidence_count": numeric(candidate.get("evidence_count")),
            "pool_eligible": candidate.get("pool_eligible") is True,
        }
    return signals, registry_path.exists()


def load_high_conviction_pool(trade_date: str) -> tuple[list[JsonObject], bool]:
    path = TRACK_PATH / f"high_conviction_pool_{trade_date}.json"
    if not path.exists():
        return [], False
    payload = read_json(path)
    items = payload.get("high_conviction_pool")
    if not isinstance(items, list):
        return [], True
    rows: list[JsonObject] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        rows.append(
            {
                "ts_code": str(item.get("ts_code") or ""),
                "code": code,
                "name": str(item.get("name") or ""),
                "conviction_score": item.get("conviction_score"),
                "eligible_family_groups": item.get("eligible_family_groups"),
                "tradable_restriction": "无科创板权限" if code.startswith("688") else None,
            }
        )
    return rows, True


def pct_of(base: float | None, value: float | None) -> float | None:
    if base is None or value is None or base <= 0:
        return None
    return round((value - base) / base * 100.0, 2)


def quote_fields(quote: JsonObject | None) -> JsonObject:
    quote = quote or {}
    return {
        "close": quote.get("close"),
        "pct_chg": quote.get("pct_chg"),
    }


def signal_fields(signal: JsonObject | None) -> JsonObject:
    signal = signal or {}
    return {
        "signal_families": signal.get("source_families", []),
        "signal_clean_families": signal.get("clean_core_source_families", []),
        "signal_score": signal.get("aggregate_score"),
    }


def holding_row(
    item: JsonObject,
    quote: JsonObject | None,
    board_hits: list[JsonObject],
    signal: JsonObject | None,
    trade_date: str,
) -> JsonObject:
    ts_code = normalize_ts_code(item.get("ts_code"))
    cost_price = numeric(item.get("cost_price"))
    stop_loss = numeric(item.get("stop_loss"))
    target = numeric(item.get("target"))
    source_trade_date = str(item.get("source_trade_date") or "")
    close = (quote or {}).get("close")
    pct_chg = (quote or {}).get("pct_chg")
    flags: list[str] = []
    if quote is None:
        flags.append("no_daily_data")
    if close is not None and stop_loss is not None:
        if close <= stop_loss:
            flags.append("below_stop_loss")
        else:
            cushion = pct_of(close, stop_loss)
            if cushion is not None and abs(cushion) <= NEAR_STOP_CUSHION_PCT:
                flags.append("near_stop_loss")
    if stop_loss is None:
        flags.append("no_stop_loss_script")
    if pct_chg is not None and pct_chg <= SHARP_DROP_PCT:
        flags.append("sharp_drop")
    if any(hit.get("board_section") == "urgent" for hit in board_hits):
        flags.append("urgent_board_hit")
    snapshot_age_trade_days = trade_day_age(BASE_PATH, trade_date, source_trade_date)
    snapshot_age_text = ""
    if snapshot_age_trade_days is not None:
        snapshot_age_text = f"券商快照过期 {snapshot_age_trade_days} 交易日"
    if snapshot_age_trade_days is not None and snapshot_age_trade_days > SNAPSHOT_WARNING_TRADE_DAYS:
        flags.append(f"snapshot_stale_{snapshot_age_trade_days}td")
    row = {
        "ts_code": ts_code,
        "name": str(item.get("name", "")),
        "quantity": item.get("quantity"),
        "cost_price": cost_price,
        "stop_loss": stop_loss,
        "target": target,
        "snapshot_date": source_trade_date,
        "snapshot_age_trade_days": snapshot_age_trade_days,
        "snapshot_age_text": snapshot_age_text,
        "snapshot_warning": snapshot_age_trade_days is not None and snapshot_age_trade_days > SNAPSHOT_WARNING_TRADE_DAYS,
        "gain_pct": pct_of(cost_price, close),
        "to_stop_pct": pct_of(close, stop_loss),
        "to_target_pct": pct_of(close, target),
        "risk_flags": flags,
        "board_hits": board_hits,
    }
    row.update(quote_fields(quote))
    row.update(signal_fields(signal))
    return row


def watch_row(
    item: JsonObject,
    quote: JsonObject | None,
    board_hits: list[JsonObject],
    signal: JsonObject | None,
    trade_date: str,
) -> JsonObject:
    ts_code = normalize_ts_code(item.get("ts_code"))
    stop_loss = numeric(item.get("stop_loss"))
    support_low = numeric(item.get("support_low"))
    entry_zone_low = numeric(item.get("entry_zone_low"))
    entry_zone_high = numeric(item.get("entry_zone_high"))
    source_trade_date = str(item.get("source_trade_date") or "")
    close = (quote or {}).get("close")
    flags: list[str] = []
    if quote is None:
        flags.append("no_daily_data")
    invalidation_line = stop_loss if stop_loss is not None else support_low
    if close is not None and invalidation_line is not None and close <= invalidation_line:
        flags.append("invalidated_below_stop")
    if (
        close is not None
        and entry_zone_low is not None
        and entry_zone_high is not None
        and entry_zone_low <= close <= entry_zone_high
    ):
        flags.append("in_entry_zone")
    source_age = date_age_days(trade_date, source_trade_date)
    if source_age is not None and source_age > STALE_SOURCE_AGE_DAYS:
        flags.append(f"source_stale_{source_age}d")
    row = {
        "ts_code": ts_code,
        "name": str(item.get("name", "")),
        "source_family": str(item.get("source_family", "")),
        "source_trade_date": source_trade_date,
        "theme": str(item.get("theme", "")),
        "stop_loss": stop_loss,
        "entry_zone_low": entry_zone_low,
        "entry_zone_high": entry_zone_high,
        "status_flags": flags,
        "board_hits": board_hits,
    }
    row.update(quote_fields(quote))
    row.update(signal_fields(signal))
    return row


def watch_sort_key(row: JsonObject) -> tuple:
    score = row.get("signal_score")
    score_value = float(score) if isinstance(score, (int, float)) else -1.0
    pct_chg = row.get("pct_chg")
    pct_value = float(pct_chg) if isinstance(pct_chg, (int, float)) else -999.0
    return (-score_value, -len(row.get("board_hits", [])), -pct_value)


def candidate_sort_key(signal: JsonObject) -> tuple:
    score = signal.get("aggregate_score")
    score_value = float(score) if isinstance(score, (int, float)) else -1.0
    evidence = signal.get("evidence_count")
    evidence_value = float(evidence) if isinstance(evidence, (int, float)) else 0.0
    return (
        -score_value,
        -len(signal.get("clean_core_source_families", [])),
        -evidence_value,
        -len(signal.get("source_families", [])),
    )


def merge_watch_items(items: list[JsonObject]) -> list[JsonObject]:
    merged: dict[str, JsonObject] = {}
    for item in items:
        ts_code = normalize_ts_code(item.get("ts_code"))
        if not ts_code:
            continue
        existing = merged.get(ts_code)
        if existing is None:
            entry = dict(item)
            entry["source_family"] = str(item.get("source_family", ""))
            merged[ts_code] = entry
            continue
        family = str(item.get("source_family", ""))
        families = str(existing.get("source_family", ""))
        if family and family not in families.split("+"):
            existing["source_family"] = f"{families}+{family}" if families else family
        for field in ("stop_loss", "support_low", "entry_zone_low", "entry_zone_high", "theme", "name"):
            if existing.get(field) in (None, "") and item.get(field) not in (None, ""):
                existing[field] = item[field]
    return list(merged.values())


def build_payload(trade_date: str) -> JsonObject:
    position_items = load_manual_position_universe(BASE_PATH, trade_date)
    watch_items = merge_watch_items(load_market_watch_universe(BASE_PATH, trade_date))

    quotes, quotes_exists = load_daily_quotes(trade_date)
    board_hits, board_exists = load_board_hits(trade_date)
    signals, registry_exists = load_registry_signals(trade_date)
    pool_rows, pool_exists = load_high_conviction_pool(trade_date)

    held_codes = {normalize_ts_code(item.get("ts_code")) for item in position_items}
    holding_rows = [
        holding_row(
            item,
            quotes.get(normalize_ts_code(item.get("ts_code"))),
            board_hits.get(normalize_ts_code(item.get("ts_code")), []),
            signals.get(normalize_ts_code(item.get("ts_code"))),
            trade_date,
        )
        for item in position_items
        if isinstance(item, dict)
    ]
    watch_rows = sorted(
        (
            watch_row(
                item,
                quotes.get(normalize_ts_code(item.get("ts_code"))),
                board_hits.get(normalize_ts_code(item.get("ts_code")), []),
                signals.get(normalize_ts_code(item.get("ts_code"))),
                trade_date,
            )
            for item in watch_items
            if isinstance(item, dict) and normalize_ts_code(item.get("ts_code")) not in held_codes
        ),
        key=watch_sort_key,
    )

    known_codes = {row["ts_code"] for row in holding_rows} | {row["ts_code"] for row in watch_rows}
    new_candidates = []
    for ts_code, signal in sorted(signals.items(), key=lambda pair: candidate_sort_key(pair[1])):
        if ts_code in known_codes:
            continue
        candidate = {"ts_code": ts_code, "name": signal.get("name", "")}
        candidate.update(signal_fields(signal))
        candidate.update(quote_fields(quotes.get(ts_code)))
        candidate["pool_eligible"] = signal.get("pool_eligible") is True
        new_candidates.append(candidate)
        if len(new_candidates) >= NEW_CANDIDATE_LIMIT:
            break

    payload = {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "inputs": {
            "universe_entry": "yoga_watch_universe.load_manual_position_universe+load_market_watch_universe",
            "position_source_count": len(position_items),
            "watch_source_count": len(watch_items),
            "daily_quotes_available": quotes_exists,
            "board_available": board_exists,
            "registry_available": registry_exists,
            "pool_available": pool_exists,
        },
        "high_conviction_pool": pool_rows,
        "holdings": holding_rows,
        "watchlist": watch_rows,
        "new_candidates": new_candidates,
        "summary": {
            "high_conviction_pool_count": len(pool_rows),
            "holding_count": len(holding_rows),
            "holding_risk_flag_count": sum(1 for row in holding_rows if row["risk_flags"]),
            "watch_count": len(watch_rows),
            "watch_invalidated_count": sum(
                1 for row in watch_rows if "invalidated_below_stop" in row["status_flags"]
            ),
            "watch_signal_hit_count": sum(1 for row in watch_rows if row["signal_families"]),
            "new_candidate_count": len(new_candidates),
            "prediction_success_claimed": False,
        },
    }
    validate_no_trading_payload(payload)
    return payload


def fmt(value: object, suffix: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}{suffix}"
    return f"{value}{suffix}"


def fmt_hits(board_hits: list[JsonObject]) -> str:
    if not board_hits:
        return "-"
    parts = [f"{hit['board_section']}:{hit['semantic_state']}" for hit in board_hits]
    return "; ".join(parts)


def fmt_families(families: object) -> str:
    if isinstance(families, list) and families:
        return ",".join(str(item) for item in families)
    return "-"


def render_markdown(payload: JsonObject) -> str:
    trade_date = payload["trade_date"]
    summary = payload["summary"]
    holdings = payload.get("holdings") if isinstance(payload.get("holdings"), list) else []
    snapshot_warnings = [
        row for row in holdings if isinstance(row, dict) and bool(row.get("snapshot_warning"))
    ]
    lines = [
        f"# TATA 每日简报 {trade_date}",
        "",
        f"- 持仓 {summary['holding_count']} 只（风险标记 {summary['holding_risk_flag_count']}）"
        f" | 关注 {summary['watch_count']} 只（失效 {summary['watch_invalidated_count']}，"
        f"信号命中 {summary['watch_signal_hit_count']}） | 新候选 {summary['new_candidate_count']}"
        f" | 高置信池 {summary.get('high_conviction_pool_count', 0)}",
        "- 只读简报，仅供人工决策；无任何交易指令。",
        "",
        "## 高置信池（次日只读预告）",
        "",
    ]
    pool_rows = payload.get("high_conviction_pool") if isinstance(payload.get("high_conviction_pool"), list) else []
    if pool_rows:
        for row in pool_rows:
            restriction = f"｜{row['tradable_restriction']}，不可买" if row.get("tradable_restriction") else ""
            lines.append(
                f"- {row.get('code') or row.get('ts_code')} {row.get('name')} "
                f"信心{fmt(row.get('conviction_score'))}{restriction}"
            )
    else:
        lines.append("- 空池（当日无合格候选）")
    lines.extend(
        [
            "",
            "## A. 持仓（券商快照 + Gemini 战术）",
            "",
        ]
    )
    if snapshot_warnings:
        warning_parts = [
            f"{row['ts_code']}({row.get('snapshot_age_trade_days')}交易日)"
            for row in snapshot_warnings
        ]
        lines.extend(
            [
                f"- 警示：券商快照过期超过 {SNAPSHOT_WARNING_TRADE_DAYS} 个交易日：{'，'.join(warning_parts)}",
                "",
            ]
        )
    lines.extend(
        [
            "| 代码 | 名称 | 快照日 | 快照状态 | 收盘 | 涨跌% | 浮盈% | 距止损% | 距目标% | 风险标记 | 看板状态 | 信号家族 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in holdings:
        lines.append(
            f"| {row['ts_code']} | {row['name']} | {row['snapshot_date'] or '-'} "
            f"| {row.get('snapshot_age_text') or '-'} | {fmt(row['close'])} | {fmt(row['pct_chg'])} "
            f"| {fmt(row['gain_pct'])} | {fmt(row['to_stop_pct'])} | {fmt(row['to_target_pct'])} "
            f"| {','.join(row['risk_flags']) or '-'} | {fmt_hits(row['board_hits'])} "
            f"| {fmt_families(row['signal_families'])} |"
        )
    lines.extend(
        [
            "",
            "## B. 关注股（统一市场关注池，按信号优先排序）",
            "",
            "| 代码 | 名称 | 收盘 | 涨跌% | 来源 | 状态 | 看板状态 | 信号家族 | 信号分 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in payload["watchlist"]:
        lines.append(
            f"| {row['ts_code']} | {row['name']} | {fmt(row['close'])} | {fmt(row['pct_chg'])} "
            f"| {row['source_family'] or '-'} | {','.join(row['status_flags']) or '-'} "
            f"| {fmt_hits(row['board_hits'])} | {fmt_families(row['signal_families'])} "
            f"| {fmt(row['signal_score'])} |"
        )
    lines.extend(
        [
            "",
            "## C. 当日新候选（registry 评分前列，非持仓/关注）",
            "",
            "| 代码 | 名称 | 收盘 | 涨跌% | 信号家族 | 干净核心家族 | 信号分 | 池资格 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in payload["new_candidates"]:
        lines.append(
            f"| {row['ts_code']} | {row['name']} | {fmt(row['close'])} | {fmt(row['pct_chg'])} "
            f"| {fmt_families(row['signal_families'])} | {fmt_families(row['signal_clean_families'])} "
            f"| {fmt(row['signal_score'])} | {'是' if row['pool_eligible'] else '否'} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    json_path = TATA_V1_PATH / f"tata_daily_brief_{trade_date}.json"
    md_path = TATA_V1_PATH / f"tata_daily_brief_{trade_date}.md"
    write_json(json_path, payload)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = build_payload(trade_date)
    if args.write:
        payload["written_paths"] = write_payload(payload)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
