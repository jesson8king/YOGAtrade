#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build notification-only Fangtang summaries for the TATA daily brief."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from tata_high_conviction_contracts import validate_no_trading_payload
from yoga_three_line_contracts import today_key
from yoga_three_line_contracts import write_json


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
TATA_V1_PATH = TRACK_PATH / "tata_v1"
SCHEMA_VERSION = "tata_daily_brief_fangtang_notification_v1"
PROJECT_NAME = "TATA Daily Brief"
MODULE = "TATADailyBriefNotify"
MAX_BODY_LENGTH = 1800
MAX_WATCH_HIGHLIGHT_ROWS = 8
MAX_NEW_CANDIDATE_ROWS = 3
MAX_ATTRIBUTION_ROW_LINES = 5


JsonObject = dict[str, Any]
NotifyFn = Callable[[str, str], bool]


class DailyBriefNotificationError(RuntimeError):
    """Raised when notification-only summary cannot be built safely."""


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build notification-only Fangtang summary for the TATA daily brief.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--send", action="store_true")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def read_json(path: Path) -> JsonObject:
    if not path.exists():
        raise FileNotFoundError(f"required brief artifact missing: path={path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: path={path}")
    return data


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def brief_artifact_path(trade_date: str) -> Path:
    return TATA_V1_PATH / f"tata_daily_brief_{trade_date}.json"


def fmt(value: object, suffix: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.2f}{suffix}"
    return f"{value}{suffix}"


def fmt_families(families: object) -> str:
    if isinstance(families, list) and families:
        return ",".join(str(item) for item in families)
    return "-"


def notification_title(brief: JsonObject) -> str:
    summary = brief.get("summary") if isinstance(brief.get("summary"), dict) else {}
    return (
        f"TATA简报 {brief.get('trade_date', '')} "
        f"池{summary.get('high_conviction_pool_count', 0)}"
        f"|持仓{summary.get('holding_count', 0)}"
        f"(风险{summary.get('holding_risk_flag_count', 0)})"
        f"|命中{summary.get('watch_signal_hit_count', 0)}"
        f"|新候选{summary.get('new_candidate_count', 0)}"
    )


def pool_lines(brief: JsonObject) -> list[str]:
    pool = brief.get("high_conviction_pool") if isinstance(brief.get("high_conviction_pool"), list) else []
    if not pool:
        return ["高置信池：空"]
    lines = ["高置信池（次日只读预告）："]
    for row in pool:
        if not isinstance(row, dict):
            continue
        restriction = "（无科创板权限不可买）" if row.get("tradable_restriction") else ""
        lines.append(
            f"{row.get('code') or row.get('ts_code', '')} {row.get('name', '')} "
            f"信心{fmt(row.get('conviction_score'))}{restriction}"
        )
    return lines


def holding_lines(brief: JsonObject) -> list[str]:
    holdings = brief.get("holdings") if isinstance(brief.get("holdings"), list) else []
    if not holdings:
        return ["A 持仓：无"]
    lines = ["A 持仓："]
    for row in holdings:
        if not isinstance(row, dict):
            continue
        flags = row.get("risk_flags") if isinstance(row.get("risk_flags"), list) else []
        flag_text = ",".join(str(flag) for flag in flags) or "正常"
        lines.append(
            f"{row.get('ts_code', '')} {row.get('name', '')} "
            f"收{fmt(row.get('close'))} 日{fmt(row.get('pct_chg'))}% "
            f"浮{fmt(row.get('gain_pct'))}% [{flag_text}]"
        )
    return lines


def watch_lines(brief: JsonObject) -> list[str]:
    watchlist = brief.get("watchlist") if isinstance(brief.get("watchlist"), list) else []
    summary = brief.get("summary") if isinstance(brief.get("summary"), dict) else {}
    highlights: list[JsonObject] = []
    for row in watchlist:
        if not isinstance(row, dict):
            continue
        families = row.get("signal_families") if isinstance(row.get("signal_families"), list) else []
        flags = row.get("status_flags") if isinstance(row.get("status_flags"), list) else []
        board = row.get("board_hits") if isinstance(row.get("board_hits"), list) else []
        if families or board or "invalidated_below_stop" in flags or "in_entry_zone" in flags:
            highlights.append(row)
        if len(highlights) >= MAX_WATCH_HIGHLIGHT_ROWS:
            break
    lines = [
        f"B 关注（共{summary.get('watch_count', 0)}，命中{summary.get('watch_signal_hit_count', 0)}，"
        f"失效{summary.get('watch_invalidated_count', 0)}）："
    ]
    if not highlights:
        lines.append("今日无信号命中/状态变化")
        return lines
    for row in highlights:
        families = fmt_families(row.get("signal_families"))
        flags = row.get("status_flags") if isinstance(row.get("status_flags"), list) else []
        board = row.get("board_hits") if isinstance(row.get("board_hits"), list) else []
        marks: list[str] = []
        if families != "-":
            marks.append(f"信号:{families}")
        if board:
            sections = {str(hit.get("board_section", "")) for hit in board if isinstance(hit, dict)}
            marks.append(f"看板:{','.join(sorted(sections))}")
        if flags:
            marks.append(",".join(str(flag) for flag in flags))
        lines.append(
            f"{row.get('ts_code', '')} {row.get('name', '')} "
            f"收{fmt(row.get('close'))} 日{fmt(row.get('pct_chg'))}% {' '.join(marks)}"
        )
    return lines


def candidate_lines(brief: JsonObject) -> list[str]:
    candidates = brief.get("new_candidates") if isinstance(brief.get("new_candidates"), list) else []
    if not candidates:
        return ["C 新候选：无"]
    lines = ["C 新候选（仅研究观察）："]
    for row in candidates[:MAX_NEW_CANDIDATE_ROWS]:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"{row.get('ts_code', '')} {row.get('name', '')} "
            f"收{fmt(row.get('close'))} 日{fmt(row.get('pct_chg'))}% "
            f"家族:{fmt_families(row.get('signal_families'))}"
        )
    return lines


def attribution_sidecar_artifact_path(trade_date: str) -> Path:
    return TRACK_PATH / f"high_conviction_attribution_sidecar_{trade_date}.json"


def attribution_lines(brief: JsonObject) -> list[str]:
    """Return evidence-only attribution lines from the attribution sidecar artifact.

    Hard guarantees:
      - Sidecar artifact is OPTIONAL: missing file means caller still works.
      - Does NOT read truth_resolution; only sidecar's auction+LHB evidence.
      - Does NOT emit hit/stop tokens or any decision word.
    """
    trade_date = str(brief.get("trade_date", "") or "")
    if not trade_date:
        return []
    path = attribution_sidecar_artifact_path(trade_date)
    if not path.exists():
        return ["D 归因证据：未生成（attribution_sidecar 旁路缺失）"]
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return ["D 归因证据：旁路 JSON 解析失败"]
    if not isinstance(payload, dict):
        return ["D 归因证据：旁路 JSON 非 object"]
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    market_lhb = payload.get("market_lhb_evidence") if isinstance(payload.get("market_lhb_evidence"), dict) else {}
    header = (
        f"D 归因证据（evidence-only，不进 truth）："
        f"池{summary.get('pool_row_count', 0)} "
        f"竞价命中{summary.get('auction_evidence_available_count', 0)} "
        f"个股龙虎{summary.get('lhb_stock_evidence_available_count', 0)} "
        f"市场龙虎{'有' if summary.get('market_lhb_available') else '无'}"
    )
    out_lines: list[str] = [header]
    if market_lhb.get("available"):
        top_stock = market_lhb.get("top_stock_name") or "-"
        resolved = market_lhb.get("resolved_trade_date") or "-"
        out_lines.append(f"  市场龙虎@{resolved} 龙头{top_stock}")
    if not rows:
        out_lines.append("  池内候选无（无 row 可挂归因）")
        return out_lines
    for row in rows[:MAX_ATTRIBUTION_ROW_LINES]:
        if not isinstance(row, dict):
            continue
        ts_code = str(row.get("ts_code") or row.get("code") or "")
        name = str(row.get("name") or "")
        auction = row.get("auction_evidence") if isinstance(row.get("auction_evidence"), dict) else {}
        lhb = row.get("lhb_stock_evidence") if isinstance(row.get("lhb_stock_evidence"), dict) else {}
        auction_text = (
            f"竞价{auction.get('bid_row_count', 0)}@{auction.get('queried_day', '')}"
            if auction.get("available")
            else f"竞价缺[{auction.get('downgrade_reason', '-')[:24]}]"
        )
        lhb_text = (
            f"龙虎{lhb.get('record_count', 0)}次/近{lhb.get('latest_lhb_date', '')}"
            if lhb.get("available")
            else "龙虎无"
        )
        out_lines.append(f"  {ts_code} {name} {auction_text} {lhb_text}")
    truncated = len(rows) - MAX_ATTRIBUTION_ROW_LINES
    if truncated > 0:
        out_lines.append(f"  ...（其余 {truncated} 行省略）")
    return out_lines


def notification_body(brief: JsonObject, brief_path: Path) -> str:
    lines = [f"TATA 每日简报（{brief.get('trade_date', '')}）"]
    lines.extend(pool_lines(brief))
    lines.extend(holding_lines(brief))
    lines.extend(watch_lines(brief))
    lines.extend(candidate_lines(brief))
    lines.extend(attribution_lines(brief))
    lines.append("边界：只读简报，仅供人工决策，不含交易动作")
    body = "\n".join(lines)
    if len(body) > MAX_BODY_LENGTH:
        body = body[:MAX_BODY_LENGTH].rstrip()
    return body


def validate_notification_text(title: str, body: str) -> None:
    validate_no_trading_payload({"title": title, "body": body})


def build_payload(trade_date: str) -> JsonObject:
    brief_path = brief_artifact_path(trade_date)
    brief = read_json(brief_path)
    validate_no_trading_payload(brief)
    title = notification_title(brief)
    body = notification_body(brief, brief_path)
    validate_notification_text(title, body)
    summary = brief.get("summary") if isinstance(brief.get("summary"), dict) else {}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "production_push_changed": False,
        "trading_instruction_generated": False,
        "notification_only": True,
        "notification_channel": "fangtang",
        "notification_delivery_state": "dry_run_not_sent",
        "input_brief_artifact": artifact_ref(brief_path),
        "summary": {
            "high_conviction_pool_count": summary.get("high_conviction_pool_count"),
            "holding_count": summary.get("holding_count"),
            "holding_risk_flag_count": summary.get("holding_risk_flag_count"),
            "watch_count": summary.get("watch_count"),
            "watch_signal_hit_count": summary.get("watch_signal_hit_count"),
            "watch_invalidated_count": summary.get("watch_invalidated_count"),
            "new_candidate_count": summary.get("new_candidate_count"),
            "prediction_success_claimed": False,
        },
        "message": {
            "title": title,
            "body": body,
        },
    }
    validate_no_trading_payload(payload)
    return payload


def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    trade_date = str(payload["trade_date"])
    dated_path = TRACK_PATH / f"tata_daily_brief_fangtang_notification_{trade_date}.json"
    latest_path = TRACK_PATH / "tata_daily_brief_fangtang_notification_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def send_notification(payload: JsonObject, notify_fn: NotifyFn) -> JsonObject:
    validate_no_trading_payload(payload)
    message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
    title = str(message.get("title") or "")
    body = str(message.get("body") or "")
    validate_notification_text(title, body)
    sent = notify_fn(title, body)
    payload["notification_delivery_state"] = "sent" if sent else "send_failed"
    validate_no_trading_payload(payload)
    return payload


def run_cli_payload(trade_date: str, write_output: bool, send_output: bool, notify_fn: NotifyFn) -> JsonObject:
    if send_output and not write_output:
        raise DailyBriefNotificationError("real Fangtang notification requires --write for audit artifact")
    payload = build_payload(trade_date)
    if send_output:
        payload = send_notification(payload, notify_fn)
    if write_output:
        payload["written_paths"] = write_payload(payload)
    return payload


def fangtang_notify(title: str, body: str) -> bool:
    from jaeger_core import push_wechat

    return bool(push_wechat(title, body, module=MODULE))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    trade_date = normalize_date(args.date or "today")
    payload = run_cli_payload(trade_date, args.write, args.send, fangtang_notify)
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
