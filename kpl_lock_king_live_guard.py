#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Push phased read-only live alerts for KPL Lock King candidates."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_lock_king_live_guard_v4"
STRATEGY_NAME = "KPL 锁王执行线"
STRATEGY_DISPLAY_NAME = "KPL 锁王观察线"
STRATEGY_ID = "kpl_lock_king_execution_line"
MODEL_ID = "deterministic_lock_king_phase_guard_v1"
PHASES = ("LOCK_WATCH", "LOCK_FORMING", "LOCK_EXECUTION", "LOCK_CONFIRMED")

sys.path.insert(0, str(BASE_PATH))

from jaeger_core import urgent_push_wechat
from kpl_nextday_minute_confirm import auction_score
from kpl_nextday_minute_confirm import build_payload as build_confirm_payload
from kpl_nextday_minute_confirm import minute_locked
from kpl_nextday_minute_confirm import minute_metrics
from kpl_nextday_minute_confirm import read_json as read_kpl_json
from kpl_nextday_minute_confirm import trend_cache_payload
from kpl_nextday_watchlist import external_material_absorption_policy
from yoga_runtime import write_task_status
from yoga_execution_state import assert_ui_text_allowed, build_execution_shadow_record
from yoga_lock_evidence import lock_evidence_fields


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run KPL Lock King phased live manual alert guard.")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--phase", choices=PHASES, default="LOCK_CONFIRMED")
    parser.add_argument("--target-date", default="")
    parser.add_argument("--watchlist", default="")
    parser.add_argument("--confirm-artifact", default="")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    return parser.parse_args(list(argv))


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    temp_path.replace(path)


def unique_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def unknown_emotion_gate() -> dict[str, Any]:
    return {
        "phase": "UNKNOWN",
        "display_policy": "status_only",
        "source_health": "missing",
        "source_fields_present": [],
        "source_fields_missing": ["emotion_cycle_gate"],
        "degraded_reason": "missing_emotion_cycle_gate",
        "reason_codes": ["emotion_gate_missing"],
    }


def emotion_gate_from_watchlist(watchlist: dict[str, Any]) -> dict[str, Any]:
    gate = watchlist.get("emotion_cycle_gate", {})
    return gate if isinstance(gate, dict) and gate else unknown_emotion_gate()


def individual_observation_allowed(emotion_gate: dict[str, Any]) -> bool:
    phase = str(emotion_gate.get("phase", "UNKNOWN"))
    display_policy = str(emotion_gate.get("display_policy", "status_only"))
    source_health = str(emotion_gate.get("source_health", ""))
    return (
        phase in {"STARTING", "CONFIRMED"}
        and display_policy == "individual_observation_allowed"
        and source_health == "ready"
    )


def live_surface_gate(row: dict[str, Any], watchlist_status: str, emotion_gate: dict[str, Any]) -> dict[str, Any]:
    reason_codes = [
        str(item)
        for item in row.get("shadow_push_block_reason_codes", [])
        if str(item)
    ] if isinstance(row.get("shadow_push_block_reason_codes", []), list) else []
    if watchlist_status != "ready":
        reason_codes.append("watchlist_not_ready")
    if not individual_observation_allowed(emotion_gate):
        reason_codes.append("emotion_not_individual_observation_allowed")
    if str(emotion_gate.get("phase", "UNKNOWN")) == "CLIMAX":
        reason_codes.append("emotion_climax_status_only")
    blocked = bool(row.get("shadow_push_blocked")) or bool(reason_codes)
    return {
        **row,
        "emotion_cycle_gate": emotion_gate,
        "market_observation_phase": str(emotion_gate.get("phase", "UNKNOWN")),
        "phase_observation_display_policy": str(emotion_gate.get("display_policy", "status_only")),
        "shadow_push_blocked": blocked,
        "shadow_push_block_reason_codes": unique_strings(reason_codes),
        "evidence_retained": bool(row.get("evidence_retained", True)),
        "ledger_retained": bool(row.get("ledger_retained", True)),
        "truth_loop_retained": bool(row.get("truth_loop_retained", True)),
    }


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        handle.write("\n")


def append_jsonl_records(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
            handle.write("\n")


def float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def today_key() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def latest_watchlist_artifact(target_date: str) -> Path:
    candidates = sorted(KAIPANLA_TRACK_PATH.glob(f"nextday_watchlist_{target_date}_from_*.json"))
    if not candidates:
        raise FileNotFoundError(f"no nextday_watchlist artifact for target_date={target_date}")
    return candidates[-1]


def latest_confirm_artifact(target_date: str) -> Path:
    candidates = sorted(KAIPANLA_TRACK_PATH.glob(f"nextday_minute_confirm_{target_date}_from_*.json"))
    if not candidates:
        raise FileNotFoundError(f"no nextday_minute_confirm artifact for target_date={target_date}")
    return candidates[-1]


def role_boost(role: str) -> float:
    if "市场最强锚样本" in role:
        return 10.0
    if "持续性观察样本" in role:
        return 6.0
    return 0.0


def row_score(row: dict[str, Any], phase: str) -> float:
    metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
    score = 62.0 + role_boost(str(row.get("preferred_role", "")))
    score += min(12.0, max(0.0, float_value(row.get("auction_score")) / 12.0))
    if bool(row.get("auction_positive")):
        score += 8.0
    if bool(row.get("minute_locked")):
        score += 14.0
    if bool(metrics.get("ready")):
        score += min(8.0, max(0.0, float_value(metrics.get("min_0931_0945_pct")) - 5.0))
        score += min(4.0, max(0.0, float_value(metrics.get("avg_support_ratio")) * 4.0))
    if phase == "LOCK_WATCH":
        score -= 8.0
    if phase == "LOCK_CONFIRMED" and not bool(row.get("minute_locked")):
        score -= 100.0
    return round(max(0.0, min(100.0, score)), 2)


def reclaim_evidence_ready(row: dict[str, Any]) -> bool:
    metrics = row.get("reclaim_metrics") if isinstance(row.get("reclaim_metrics"), dict) else {}
    if not bool(metrics.get("ready")):
        return False
    open_pct = float_value(metrics.get("open_pct"))
    morning_last_pct = float_value(metrics.get("morning_last_pct"))
    confirm_points = float_value(metrics.get("reclaim_confirm_points"))
    return open_pct >= 3.0 and morning_last_pct >= 3.0 and confirm_points >= 2.0


def live_lock_evidence_ready(row: dict[str, Any], phase: str) -> bool:
    if phase == "LOCK_CONFIRMED":
        return bool(row.get("minute_locked"))
    if bool(row.get("auction_positive")):
        return True
    if bool(row.get("minute_locked")):
        return True
    if phase in {"LOCK_FORMING", "LOCK_EXECUTION"} and reclaim_evidence_ready(row):
        return True
    return False


def watch_rows(watchlist: dict[str, Any], target_date: str) -> list[dict[str, Any]]:
    status = str(watchlist.get("status", ""))
    if status not in {"ready", "no_strong_sector"}:
        return []
    emotion_gate = emotion_gate_from_watchlist(watchlist)
    samples = watchlist.get("preferred_samples", [])
    rows: list[dict[str, Any]] = []
    if not isinstance(samples, list):
        return rows
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        code = str(sample.get("code", ""))
        if not code:
            continue
        rows.append(
            live_surface_gate(
                {
                "code": code,
                "name": str(sample.get("name", "")),
                "source_sector": str(sample.get("source_sector", "")),
                "preferred_role": str(sample.get("role", "")),
                "candidate_source": "preferred_sample",
                "target_date": target_date,
                "watchlist_status": status,
                "shadow_push_blocked": bool(sample.get("shadow_push_blocked", False)),
                "shadow_push_block_reason_codes": sample.get("shadow_push_block_reason_codes", []) if isinstance(sample.get("shadow_push_block_reason_codes", []), list) else [],
                "mainline_purity_status": str(sample.get("mainline_purity_status", "")),
                "anchor_exception_review": bool(sample.get("anchor_exception_review", False)),
                "evidence_retained": bool(sample.get("evidence_retained", True)),
                "ledger_retained": bool(sample.get("ledger_retained", True)),
                "truth_loop_retained": bool(sample.get("truth_loop_retained", True)),
                "auction_score": None,
                "auction_positive": False,
                "minute_locked": False,
                "minute_metrics": {"ready": False, "reason": "pre_open_watch"},
                },
                status,
                emotion_gate,
            )
        )
    return rows


def early_confirm_rows(watchlist_path: Path, target_date: str) -> list[dict[str, Any]]:
    watchlist = read_kpl_json(watchlist_path)
    status = str(watchlist.get("status", ""))
    if status not in {"ready", "no_strong_sector"}:
        return []
    emotion_gate = emotion_gate_from_watchlist(watchlist)
    payload = build_confirm_payload(watchlist_path, 3, False, None)
    confirmed = payload.get("confirmed", [])
    if not isinstance(confirmed, list):
        return []
    rows: list[dict[str, Any]] = []
    for row in confirmed:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", ""))
        trend = trend_cache_payload(target_date, code)
        metrics = minute_metrics(trend)
        item = dict(row)
        item["minute_metrics"] = metrics
        item["minute_locked"] = minute_locked(metrics)
        item["watchlist_status"] = status
        if item.get("auction_score") is None:
            item["auction_score"] = round(auction_score(item), 4) if item.get("auction_row_present") else None
        rows.append(live_surface_gate(item, status, emotion_gate))
    return rows


def confirmed_rows(confirm_path: Path) -> list[dict[str, Any]]:
    payload = read_json(confirm_path)
    watchlist = read_json(Path(str(payload.get("watchlist_path", "")))) if str(payload.get("watchlist_path", "")) else {}
    status = str(watchlist.get("status", "ready"))
    emotion_gate = emotion_gate_from_watchlist(watchlist)
    rows = payload.get("confirmed", [])
    if not isinstance(rows, list):
        return []
    return [live_surface_gate(row, status, emotion_gate) for row in rows if isinstance(row, dict)]


def rows_for_phase(phase: str, target_date: str, watchlist_path: Path | None, confirm_path: Path | None) -> tuple[str, list[dict[str, Any]]]:
    if phase == "LOCK_WATCH":
        path = watchlist_path or latest_watchlist_artifact(target_date)
        return (str(path), watch_rows(read_kpl_json(path), target_date))
    if phase in {"LOCK_FORMING", "LOCK_EXECUTION"}:
        path = watchlist_path or latest_watchlist_artifact(target_date)
        return (str(path), early_confirm_rows(path, target_date))
    path = confirm_path or latest_confirm_artifact(target_date)
    return (str(path), [row for row in confirmed_rows(path) if bool(row.get("minute_locked"))])


def phase_candidates(rows: list[dict[str, Any]], phase: str) -> list[dict[str, Any]]:
    candidates = [
        row for row in rows
        if phase == "LOCK_WATCH" or live_lock_evidence_ready(row, phase)
    ]
    return sorted(candidates, key=lambda row: row_score(row, phase), reverse=True)


def push_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in candidates if not bool(row.get("shadow_push_blocked"))]


def phase_explanation(phase: str) -> str:
    if phase == "LOCK_WATCH":
        return "竞价后潜在锁王观察对象，尚未开盘确认。"
    if phase == "LOCK_FORMING":
        return "开盘强度正在形成，重点观察封单状态和再封状态，尚未完成 09:45 minute_lock。"
    if phase == "LOCK_EXECUTION":
        return "观察复核阶段，重点观察封单状态、再封状态或松动情况。"
    return "09:45 后 minute_lock 已确认，这是强度复核，不属于首次观察提醒。"


def phase_label(phase: str) -> str:
    labels = {
        "LOCK_WATCH": "锁王观察",
        "LOCK_FORMING": "锁王形成观察",
        "LOCK_EXECUTION": "锁王观察复核",
        "LOCK_CONFIRMED": "锁王确认观察",
    }
    return labels[phase]


def phase_title(phase: str, row: dict[str, Any]) -> str:
    return f"{phase_label(phase)} {row.get('name')}"


def push_body(phase: str, row: dict[str, Any], source_path: str, output_path: Path) -> str:
    metrics = row.get("minute_metrics") if isinstance(row.get("minute_metrics"), dict) else {}
    template_lines = [
        "人工复核提醒，不自动下单。",
        f"策略：{STRATEGY_DISPLAY_NAME}",
        f"阶段：{phase_label(phase)}",
        f"模型：{MODEL_ID}",
        f"解释：{phase_explanation(phase)}",
        "观察失效线索：",
        "- 高开秒炸或封单撤弱后不能快速再封",
        "- 跌破 VWAP 后两根 1MIN 不能收回",
        "- 板块主买转负或龙头分歧时补涨票先掉队",
        "- 排队与成交证据不完整时，仅按证据不足记录",
    ]
    data_lines = [
        f"标的：{row.get('name')} {row.get('code')}",
        f"角色：{row.get('preferred_role') or row.get('candidate_source')}",
        f"板块：{row.get('source_sector')}",
        f"阶段分：{row_score(row, phase)}/100",
        f"minute_lock：{bool(row.get('minute_locked'))}",
        f"09:31-09:45最低涨幅：{metrics.get('min_0931_0945_pct')}",
        f"09:45涨幅：{metrics.get('close_0945_pct')}",
        f"均价支撑比例：{metrics.get('avg_support_ratio')}",
        f"竞价分：{row.get('auction_score')}",
        f"证据文件：{output_path}",
        f"源文件：{source_path}",
    ]
    body = "\n".join(template_lines + data_lines)
    assert_ui_text_allowed(body)
    return body


def status_title(phase: str, reason: str) -> str:
    reason_labels = {
        "no_candidates": "无候选",
        "no_actionable_candidates": "暂无可展示个股观察",
    }
    return f"{phase_label(phase)} {reason_labels[reason]}"


def status_body(phase: str, target_date: str, candidates: list[dict[str, Any]], reason: str, source_path: str, output_path: Path) -> str:
    reason_labels = {
        "no_candidates": "无候选",
        "no_actionable_candidates": "暂无可展示个股观察",
    }
    lines = [
        "KPL锁王状态通知，不自动下单。",
        f"策略：{STRATEGY_DISPLAY_NAME}",
        f"日期：{target_date}",
        f"阶段：{phase_label(phase)}",
        f"状态：{reason_labels.get(reason, reason)}",
        f"候选数：{len(candidates)}",
        f"可展示个股观察数：{len(push_candidates(candidates))}",
        "边界：人工观察；外部交易通道或自动决策通道未连接。",
        f"证据文件：{output_path}",
        f"源文件：{source_path}",
    ]
    body = "\n".join(lines)
    assert_ui_text_allowed(body)
    return body


def push_status_notice(phase: str, target_date: str, candidates: list[dict[str, Any]], reason: str, source_path: str, output_path: Path, no_push: bool) -> dict[str, Any]:
    key = f"{target_date}:{phase}:status:{reason}"
    if no_push:
        return {"key": key, "reason": reason, "push_ok": False, "skipped_no_push": True}
    state_path = TRACK_PATH / f"kpl_lock_king_live_guard_state_{target_date}.json"
    state = read_json(state_path)
    pushed_keys = set(str(item) for item in state.get("pushed_keys", []) if str(item)) if state else set()
    if key in pushed_keys:
        return {"key": key, "reason": reason, "push_ok": True, "duplicate": True}
    push_ok = urgent_push_wechat(
        status_title(phase, reason),
        status_body(phase, target_date, candidates, reason, source_path, output_path),
        module="KPLLockKing",
    )
    if push_ok:
        pushed_keys.add(key)
        write_json(state_path, {"target_date": target_date, "pushed_keys": sorted(pushed_keys)})
    return {"key": key, "reason": reason, "phase": phase, "push_ok": bool(push_ok)}


def push_if_needed(phase: str, target_date: str, candidates: list[dict[str, Any]], source_path: str, output_path: Path, no_push: bool) -> list[dict[str, Any]]:
    state_path = TRACK_PATH / f"kpl_lock_king_live_guard_state_{target_date}.json"
    state = read_json(state_path)
    pushed_keys = set(str(item) for item in state.get("pushed_keys", []) if str(item)) if state else set()
    pushed: list[dict[str, Any]] = []
    if not candidates:
        return [push_status_notice(phase, target_date, candidates, "no_candidates", source_path, output_path, no_push)]
    for row in push_candidates(candidates):
        key = f"{target_date}:{phase}:{row.get('code')}"
        if key in pushed_keys:
            continue
        push_ok = urgent_push_wechat(phase_title(phase, row), push_body(phase, row, source_path, output_path), module="KPLLockKing")
        pushed_keys.add(key)
        write_json(state_path, {"target_date": target_date, "pushed_keys": sorted(pushed_keys)})
        pushed.append({"key": key, "code": row.get("code"), "name": row.get("name"), "phase": phase, "push_ok": push_ok})
        break
    if not pushed:
        pushed.append(push_status_notice(phase, target_date, candidates, "no_actionable_candidates", source_path, output_path, no_push))
    return pushed


def build_execution_shadow_records(phase: str, target_date: str, candidates: list[dict[str, Any]], generated_at: str) -> list[dict[str, Any]]:
    state_path = TRACK_PATH / f"execution_style_shadow_state_{target_date}.json"
    state = read_json(state_path)
    previous_states = state.get("states", {}) if isinstance(state.get("states"), dict) else {}
    previous_styles = state.get("styles", {}) if isinstance(state.get("styles"), dict) else {}
    records: list[dict[str, Any]] = []
    next_states = dict(previous_states)
    next_styles = dict(previous_styles)
    for row in candidates:
        code = str(row.get("code") or "")
        previous_state = str(previous_states.get(code, ""))
        previous_style = str(previous_styles.get(code, ""))
        evidence = lock_evidence_fields(trend_cache_payload(target_date, code), generated_at)
        enriched_row = {**row, **evidence} if evidence else row
        record = build_execution_shadow_record(enriched_row, phase, target_date, generated_at, previous_state, previous_style)
        records.append(record)
        next_states[code] = record["state"]
        next_styles[code] = record["execution_style"]
    state["target_date"] = target_date
    state["updated_at"] = generated_at
    state["states"] = next_states
    state["styles"] = next_styles
    state["_pending_write_path"] = str(state_path)
    return records


def write_execution_shadow_state(target_date: str, generated_at: str, records: list[dict[str, Any]]) -> None:
    state_path = TRACK_PATH / f"execution_style_shadow_state_{target_date}.json"
    state = read_json(state_path)
    previous_states = state.get("states", {}) if isinstance(state.get("states"), dict) else {}
    previous_styles = state.get("styles", {}) if isinstance(state.get("styles"), dict) else {}
    next_states = dict(previous_states)
    next_styles = dict(previous_styles)
    for record in records:
        next_states[str(record.get("code") or "")] = str(record.get("state") or "")
        next_styles[str(record.get("code") or "")] = str(record.get("execution_style") or "")
    write_json(
        state_path,
        {
            "schema_version": "execution_style_shadow_state_v2",
            "target_date": target_date,
            "updated_at": generated_at,
            "states": next_states,
            "styles": next_styles,
        },
    )


def build_payload(phase: str, target_date: str, watchlist_path: Path | None, confirm_path: Path | None, no_push: bool) -> dict[str, Any]:
    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    source_path, rows = rows_for_phase(phase, target_date, watchlist_path, confirm_path)
    candidates = phase_candidates(rows, phase)
    output_path = TRACK_PATH / f"kpl_lock_king_live_guard_{target_date}_{phase.lower()}.json"
    pushed = push_if_needed(phase, target_date, candidates, source_path, output_path, no_push)
    execution_shadow_records = build_execution_shadow_records(phase, target_date, candidates, generated_at)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "strategy_id": STRATEGY_ID,
        "strategy_name": STRATEGY_NAME,
        "model_id": MODEL_ID,
        "phase": phase,
        "target_date": target_date,
        "source_artifact": source_path,
        "output_path": str(output_path),
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "promotion_gate_ready": False,
        "trading_chain_connected": False,
        "external_material_absorption_policy": external_material_absorption_policy(),
        "push_enabled": not no_push,
        "summary": {
            "candidate_count": len(candidates),
            "pushed_count": len(pushed),
            "status_notice_count": sum(1 for item in pushed if bool(item.get("reason"))),
            "individual_push_count": sum(1 for item in pushed if bool(item.get("code"))),
            "top_name": str(candidates[0].get("name", "")) if candidates else "",
            "top_code": str(candidates[0].get("code", "")) if candidates else "",
            "top_phase_score": row_score(candidates[0], phase) if candidates else 0.0,
            "execution_shadow_count": len(execution_shadow_records),
        },
        "candidates": candidates,
        "pushed": pushed,
        "execution_shadow": {
            "shadow_only": True,
            "main_push_allowed": False,
            "artifact": str(TRACK_PATH / f"execution_style_shadow_{target_date}.jsonl"),
            "state_artifact": str(TRACK_PATH / f"execution_style_shadow_state_{target_date}.json"),
            "record_count": len(execution_shadow_records),
        },
        "_execution_shadow_records": execution_shadow_records,
        "notes": [
            "Fangtang alerts are manual prompts only.",
            "Early phases are intentionally not fully confirmed; they exist to serve real execution timing.",
            "LOCK_CONFIRMED is post-09:45 confirmation, not the first execution alert.",
            "No BUY, AUTO_PASS, AI Gate, broker action, or automated trading path is connected.",
        ],
    }


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    target_date = str(args.target_date or today_key())
    watchlist_path = Path(str(args.watchlist)) if str(args.watchlist) else None
    confirm_path = Path(str(args.confirm_artifact)) if str(args.confirm_artifact) else None
    payload = build_payload(str(args.phase), target_date, watchlist_path, confirm_path, bool(args.no_push))
    output_path = Path(str(payload["output_path"]))
    execution_shadow_records = payload.pop("_execution_shadow_records", [])
    if bool(args.write):
        write_json(output_path, payload)
        append_jsonl(TRACK_PATH / f"kpl_lock_king_live_guard_{target_date}.jsonl", payload)
        if isinstance(execution_shadow_records, list):
            append_jsonl_records(TRACK_PATH / f"execution_style_shadow_{target_date}.jsonl", execution_shadow_records)
            write_execution_shadow_state(target_date, str(payload["generated_at"]), execution_shadow_records)
    push_failed = bool(payload["push_enabled"]) and any(not bool(item.get("push_ok")) for item in payload["pushed"])
    if push_failed:
        status = "failed"
        message = "lock_king_push_failed"
    else:
        status = "success" if payload["summary"]["pushed_count"] else "partial_success"
        message = "lock_king_push_sent" if payload["summary"]["pushed_count"] else "no_new_lock_king_push"
    write_task_status(status, message, summary=payload["summary"])
    print(json.dumps({"summary": payload["summary"], "pushed": payload["pushed"]}, ensure_ascii=False))
    return 2 if push_failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
