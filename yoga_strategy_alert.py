#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only premarket alert for validated YOGA strategy context."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from jaeger_core import get_config, urgent_push_wechat
from yoga_execution_state import assert_ui_text_allowed


BASE_PATH = Path(__file__).resolve().parent
TRACK_PATH = BASE_PATH / "track"
REPORTS_PATH = BASE_PATH / "reports"
SCHEMA_VERSION = "strategy_alert_v1"
MODULE_NAME = "StrategyAlert"
ALERT_TITLE = "YOGA 09:15 开盘前提醒"
DISCLAIMER_LINES = (
    "仅供人工参考",
    "不构成投资意见",
)
BOUNDARY = {
    "shadow_only": True,
    "main_push_allowed": False,
    "auto_trade_eligible": False,
    "external_route_connected": False,
}
VALIDATED_STRATEGIES = {
    "ai_focus": True,
    "catalyst_hunter": True,
}


def today_key(now: dt.datetime) -> str:
    return now.strftime("%Y%m%d")


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"JSON root must be object: {path}")
    return payload


def bool_config(key: str) -> bool:
    value = get_config(key, "0")
    return str(value).strip() in {"1", "true", "True", "YES", "yes"}


def validated_strategy_names() -> list[str]:
    return [name for name, enabled in VALIDATED_STRATEGIES.items() if enabled]


def select_ai_focus_rows(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    top10 = payload.get("top10") if isinstance(payload.get("top10"), list) else []
    positions = payload.get("positions") if isinstance(payload.get("positions"), list) else []
    ai_focus_rows = [row for row in top10 if isinstance(row, dict)]
    position_rows = [row for row in positions if isinstance(row, dict)]
    return ai_focus_rows[:3], position_rows


def select_catalyst_rows(replay_payload: dict[str, Any], catalyst_payload: dict[str, Any]) -> list[dict[str, Any]]:
    selected_rule = replay_payload.get("selected_rule") if isinstance(replay_payload.get("selected_rule"), dict) else {}
    candidates = catalyst_payload.get("candidates") if isinstance(catalyst_payload.get("candidates"), list) else []
    selected: list[dict[str, Any]] = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        pct_chg = float(row.get("pct_chg") or 0.0)
        turnover = float(row.get("turnover_rate") or 0.0)
        amplitude = float(row.get("avg_amplitude") or 0.0)
        total_mv = float(row.get("total_mv") or 0.0)
        sector_chg = float(row.get("sector_chg") or 0.0)
        if not (float(selected_rule.get("pct_min", -999.0)) <= pct_chg <= float(selected_rule.get("pct_max", 999.0))):
            continue
        if not (float(selected_rule.get("turnover_min", -999.0)) <= turnover <= float(selected_rule.get("turnover_max", 999.0))):
            continue
        if not (float(selected_rule.get("amplitude_min", -999.0)) <= amplitude <= float(selected_rule.get("amplitude_max", 999.0))):
            continue
        if not (float(selected_rule.get("mv_min", -999.0)) <= total_mv <= float(selected_rule.get("mv_max", 999.0))):
            continue
        if not (float(selected_rule.get("sector_chg_min", -999.0)) <= sector_chg <= float(selected_rule.get("sector_chg_max", 999.0))):
            continue
        selected.append(row)
    selected.sort(key=lambda item: float(item.get("catalyst_source_score") or 0.0), reverse=True)
    return selected[:3]


def render_alert_text(
    ai_focus_rows: list[dict[str, Any]],
    catalyst_rows: list[dict[str, Any]],
    position_rows: list[dict[str, Any]],
) -> str:
    lines = [
        "YOGA 09:15 开盘前提醒（仅供人工参考，非交易指令）",
        "",
        "【ai_focus 今日 Top3】",
    ]
    if ai_focus_rows:
        for row in ai_focus_rows:
            lines.append(
                f"- {row.get('ts_code', '')} {row.get('name', '')} "
                f"(inst_score={row.get('inst_score', 0)}, source={row.get('source', 'unknown')})"
            )
    else:
        lines.append("- 无可用 ai_focus Top3")

    lines.extend(["", "【catalyst_hunter Replay 合同 Top3】"])
    if catalyst_rows:
        for row in catalyst_rows:
            lines.append(
                f"- {row.get('ts_code', '')} {row.get('name', '')} "
                f"({row.get('sector', 'UNKNOWN')}，entry_zone={row.get('entry_zone', [])}，target={row.get('target', 0)})"
            )
    else:
        lines.append("- 无满足 replay 规则的 catalyst_hunter 候选")

    lines.extend(["", "【ai_focus 持仓提醒】"])
    if position_rows:
        for row in position_rows:
            lines.append(f"- {row.get('ts_code', '')} {row.get('name', '')}（持仓中）")
    else:
        lines.append("- 无持仓记录")

    lines.extend(
        [
            "",
            "⚠️ 本提醒仅是观察上下文，不代表买卖建议。",
            "仅供人工参考",
            "不构成投资意见",
        ]
    )
    text = "\n".join(lines)
    assert_ui_text_allowed(text)
    return text


def write_text_artifact(date_key: str, text: str) -> Path:
    path = TRACK_PATH / f"strategy_alert_{date_key}.txt"
    path.write_text(text + "\n", encoding="utf-8")
    return path


def append_audit_log(date_key: str, sent: bool, codes: list[str], source_rows: list[str], text_path: Path) -> Path:
    audit_path = TRACK_PATH / "strategy_alert_audit.jsonl"
    record = {
        "schema_version": SCHEMA_VERSION,
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "date_key": date_key,
        "module": MODULE_NAME,
        "sent": sent,
        "sent_to": "wechat" if sent else "disabled",
        "codes": codes,
        "source": source_rows,
        "text_path": str(text_path),
        **BOUNDARY,
    }
    with audit_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
        handle.write("\n")
    return audit_path


def build_alert_payload(now: dt.datetime) -> dict[str, Any] | None:
    if not bool_config("strategy_alert_enabled"):
        return None
    if not VALIDATED_STRATEGIES["ai_focus"] and not VALIDATED_STRATEGIES["catalyst_hunter"]:
        return None
    ai_focus_payload = load_json(TRACK_PATH / "ai_focus.json")
    replay_payload = load_json(TRACK_PATH / "catalyst_t1t2_replay_latest.json")
    catalyst_payload = load_json(TRACK_PATH / f"catalyst_hunter_{today_key(now)}.json")
    ai_focus_rows, position_rows = select_ai_focus_rows(ai_focus_payload)
    catalyst_rows = select_catalyst_rows(replay_payload, catalyst_payload) if VALIDATED_STRATEGIES["catalyst_hunter"] else []
    text = render_alert_text(ai_focus_rows, catalyst_rows, position_rows)
    date_key = today_key(now)
    text_path = write_text_artifact(date_key, text)
    combined_rows = ai_focus_rows + catalyst_rows + position_rows
    codes = [str(row.get("ts_code") or "") for row in combined_rows if str(row.get("ts_code") or "")]
    sources = sorted({str(row.get("source") or "position") for row in combined_rows})
    sent = urgent_push_wechat(ALERT_TITLE, text, module=MODULE_NAME)
    audit_path = append_audit_log(date_key, sent, codes, sources, text_path)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "title": ALERT_TITLE,
        "codes": codes,
        "sources": sources,
        "text_path": str(text_path),
        "audit_path": str(audit_path),
        "sent": sent,
        "validated_strategies": validated_strategy_names(),
        **BOUNDARY,
    }


def main() -> int:
    payload = build_alert_payload(dt.datetime.now())
    if payload is None:
        print(json.dumps({"enabled": False, "reason": "strategy_alert_disabled_or_unvalidated"}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
