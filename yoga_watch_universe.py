#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only stock universe shared by manual copilot modules."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

CATALYST_SHADOW_MAX_AGE_DAYS = 5
THS_SELF_SELECTED_PATH = "ths_self_selected_watchlist.json"
_TRADE_DATE_CACHE: dict[str, list[str]] = {}


class UniverseItem(TypedDict, total=False):
    ts_code: str
    code: str
    name: str
    role: str
    source_family: str
    source_path: str
    source_trade_date: str
    quantity: int
    available_quantity: int
    cost_price: float | None
    current_price: float | None
    market_value: float | None
    stop_loss: float | None
    support_low: float | None
    abort_price: float | None
    entry_zone_low: float | None
    entry_zone_high: float | None
    target: float | None
    gemini: dict[str, Any]
    script_covered: bool
    note: str
    theme: str
    trust_level: str
    post_close_evaluation_only: bool
    manual_action_allowed: bool


class MarketIntelPriorContext(TypedDict, total=False):
    ts_code: str
    source_trade_date: str
    prior_age_days: int
    trust_level: str
    runtime_boundary: dict[str, bool]
    dragon_tiger_strength: float
    late_structure_prior: str
    late_return_pct: float
    note: str


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if "." in text:
        return text
    code = "".join(ch for ch in text if ch.isdigit())
    if len(code) != 6:
        return text
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    return f"{code}.{suffix}"


def numeric(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def read_json_object(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return payload


def ths_self_selected_path(base_path: Path) -> Path:
    return base_path / "track" / THS_SELF_SELECTED_PATH


def date_age_days(current_date: str, source_date: str) -> int | None:
    try:
        current = datetime.strptime(current_date, "%Y%m%d")
        source = datetime.strptime(source_date, "%Y%m%d")
    except ValueError:
        return None
    return (current - source).days


def known_trade_dates_from_daily_cache(base_path: Path) -> list[str]:
    cache_key = str(base_path.resolve())
    cached = _TRADE_DATE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    daily_cache_path = base_path / "daily_cache"
    dates: set[str] = set()
    for path in sorted(daily_cache_path.glob("*/daily.csv")):
        trade_date = path.parent.name
        if len(trade_date) == 8 and trade_date.isdigit():
            dates.add(trade_date)
    ordered = sorted(dates)
    _TRADE_DATE_CACHE[cache_key] = ordered
    return ordered


def trade_day_age(base_path: Path, current_date: str, source_date: str) -> int | None:
    trade_dates = known_trade_dates_from_daily_cache(base_path)
    if current_date not in trade_dates or source_date not in trade_dates:
        return None
    current_index = trade_dates.index(current_date)
    source_index = trade_dates.index(source_date)
    if source_index > current_index:
        return None
    return current_index - source_index


def latest_manual_position_snapshot_path(base_path: Path, trade_date: str) -> Path | None:
    track_path = base_path / "track"
    candidates: list[tuple[str, Path]] = []
    for path in sorted(track_path.glob("manual_position_snapshot_*.json")):
        payload = read_json_object(path)
        snapshot_date = str(payload.get("snapshot_date") or "")
        if len(snapshot_date) == 8 and snapshot_date.isdigit() and snapshot_date < trade_date:
            candidates.append((snapshot_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], str(item[1])))[1]


def latest_brief_path(base_path: Path, trade_date: str) -> Path | None:
    intel_path = base_path / "intel"
    candidates: list[tuple[str, Path]] = []
    for path in sorted(intel_path.glob("brief_*.json")):
        brief_date = path.stem.replace("brief_", "")
        if len(brief_date) == 8 and brief_date.isdigit() and brief_date < trade_date:
            candidates.append((brief_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def load_brief_position_context(base_path: Path, trade_date: str) -> dict[str, dict[str, Any]]:
    path = latest_brief_path(base_path, trade_date)
    if path is None:
        return {}
    payload = read_json_object(path)
    tactics = payload.get("tactics") if isinstance(payload.get("tactics"), dict) else {}
    position_tactics = tactics.get("position_tactics") if isinstance(tactics.get("position_tactics"), dict) else {}
    rich_analysis = payload.get("rich_analysis") if isinstance(payload.get("rich_analysis"), dict) else {}
    context: dict[str, dict[str, Any]] = {}
    for raw_code, tactic in position_tactics.items():
        if not isinstance(tactic, dict):
            continue
        ts_code = normalize_ts_code(raw_code)
        if not ts_code:
            continue
        rich_row = rich_analysis.get(ts_code) if isinstance(rich_analysis.get(ts_code), dict) else {}
        report_semantics = tactic.get("report_semantics") if isinstance(tactic.get("report_semantics"), dict) else {}
        if not report_semantics and isinstance(rich_row.get("report_semantics"), dict):
            report_semantics = rich_row["report_semantics"]
        context[ts_code] = {
            "source_path": str(path),
            "name": str(rich_row.get("stock_name") or tactic.get("stock_name") or tactic.get("name") or ts_code),
            "action": str(tactic.get("action") or rich_row.get("action") or ""),
            "semantic_action": str(tactic.get("semantic_action") or rich_row.get("semantic_action") or ""),
            "trade_mode": str(tactic.get("trade_mode") or rich_row.get("trade_mode") or ""),
            "stop_loss": numeric(tactic.get("stop_loss")),
            "support_low": numeric(tactic.get("support") or tactic.get("support_low")),
            "abort_price": numeric(tactic.get("abort_price")),
            "entry_zone_low": None,
            "entry_zone_high": None,
            "target": numeric(tactic.get("target")),
            "position_state": tactic.get("position_state") if isinstance(tactic.get("position_state"), dict) else rich_row.get("position_state") if isinstance(rich_row.get("position_state"), dict) else {},
            "key_lines": tactic.get("key_lines") if isinstance(tactic.get("key_lines"), dict) else rich_row.get("key_lines") if isinstance(rich_row.get("key_lines"), dict) else {},
            "execution_rules": tactic.get("execution_rules") if isinstance(tactic.get("execution_rules"), dict) else rich_row.get("execution_rules") if isinstance(rich_row.get("execution_rules"), dict) else {},
            "forbidden_actions": tactic.get("forbidden_actions") if isinstance(tactic.get("forbidden_actions"), list) else rich_row.get("forbidden_actions") if isinstance(rich_row.get("forbidden_actions"), list) else [],
            "report_semantics": report_semantics,
            "note": "Gemini script context only",
        }
    return context


def load_manual_position_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    snapshot_path = latest_manual_position_snapshot_path(base_path, trade_date)
    if snapshot_path is None:
        return []
    payload = read_json_object(snapshot_path)
    rows = payload.get("positions") if isinstance(payload.get("positions"), list) else []
    script_context = load_brief_position_context(base_path, trade_date)
    items: list[UniverseItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        quantity = int(numeric(row.get("quantity")) or 0.0)
        if not ts_code or quantity <= 0:
            continue
        script = script_context.get(ts_code, {})
        available_quantity = numeric(row.get("available_quantity"))
        item: UniverseItem = {
            "ts_code": ts_code,
            "code": ts_code.split(".")[0],
            "name": str(row.get("name") or script.get("name") or ts_code),
            "role": "hold",
            "source_family": "manual_position_snapshot",
            "source_path": str(snapshot_path),
            "source_trade_date": str(payload.get("snapshot_date") or ""),
            "quantity": quantity,
            "available_quantity": int(available_quantity) if available_quantity is not None else quantity,
            "cost_price": numeric(row.get("cost_price")),
            "current_price": numeric(row.get("current_price")),
            "market_value": numeric(row.get("market_value")),
            "stop_loss": numeric(script.get("stop_loss")),
            "support_low": numeric(script.get("support_low")),
            "abort_price": numeric(script.get("abort_price")),
            "entry_zone_low": numeric(script.get("entry_zone_low")),
            "entry_zone_high": numeric(script.get("entry_zone_high")),
            "target": numeric(script.get("target")),
            "gemini": script,
            "script_covered": bool(script),
            "note": "manual_position_snapshot; read_only; no_auto_trade",
        }
        items.append(item)
    return items


def manual_position_coverage(base_path: Path, trade_date: str) -> dict[str, Any]:
    items = load_manual_position_universe(base_path, trade_date)
    uncovered = [item for item in items if not bool(item.get("script_covered"))]
    return {
        "source_family": "manual_position_snapshot",
        "read_only": True,
        "manual_decision_only": True,
        "count": len(items),
        "covered_count": len(items) - len(uncovered),
        "uncovered_count": len(uncovered),
        "items": items,
        "uncovered_codes": [str(item["ts_code"]) for item in uncovered],
    }


def latest_catalyst_shadow_path(base_path: Path, trade_date: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in sorted((base_path / "track").glob("catalyst_hunter_shadow_*.json")):
        signal_date = path.stem.replace("catalyst_hunter_shadow_", "")
        if len(signal_date) == 8 and signal_date.isdigit() and signal_date <= trade_date:
            age_days = date_age_days(trade_date, signal_date)
            if age_days is None or age_days < 0 or age_days > CATALYST_SHADOW_MAX_AGE_DAYS:
                continue
            candidates.append((signal_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], str(item[1])))[1]


def catalyst_shadow_item(row: dict[str, Any], source_path: Path, signal_date: str, signal_age_days: int) -> UniverseItem | None:
    source_payload = row.get("source_payload") if isinstance(row.get("source_payload"), dict) else {}
    ts_code = normalize_ts_code(row.get("ts_code") or source_payload.get("ts_code"))
    if not ts_code:
        return None
    sector = str(row.get("sector") or source_payload.get("sector") or "")
    reason = str(source_payload.get("reason") or "")
    entry_zone = source_payload.get("entry_zone")
    entry_low = None
    entry_high = None
    if isinstance(entry_zone, list) and len(entry_zone) >= 2:
        entry_low = numeric(entry_zone[0])
        entry_high = numeric(entry_zone[1])
    return {
        "ts_code": ts_code,
        "code": ts_code.split(".")[0],
        "name": str(row.get("name") or source_payload.get("name") or ""),
        "role": "market_watch",
        "source_family": "s7_catalyst_shadow",
        "source_path": str(source_path),
        "source_trade_date": signal_date,
        "signal_age_days": signal_age_days,
        "theme": sector,
        "stop_loss": numeric(source_payload.get("stop_loss")),
        "target": numeric(source_payload.get("target")),
        "entry_zone_low": entry_low,
        "entry_zone_high": entry_high,
        "trust_level": "L_SHADOW",
        "manual_action_allowed": False,
        "note": " / ".join(part for part in (f"s7_catalyst_shadow:{signal_date}", sector, reason) if part),
    }


def load_catalyst_shadow_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    path = latest_catalyst_shadow_path(base_path, trade_date)
    if path is None:
        return []
    payload = read_json_object(path)
    signal_date = str(payload.get("date") or payload.get("trade_date") or path.stem[-8:])
    signal_age_days = date_age_days(trade_date, signal_date)
    if signal_age_days is None or signal_age_days < 0 or signal_age_days > CATALYST_SHADOW_MAX_AGE_DAYS:
        return []
    rows = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
    items: list[UniverseItem] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = catalyst_shadow_item(row, path, signal_date, signal_age_days)
        if item is None:
            continue
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    return items


def kpl_lock_candidate_has_live_evidence(row: dict[str, Any]) -> bool:
    if bool(row.get("minute_locked")):
        return True
    if bool(row.get("auction_positive")):
        return True
    if numeric(row.get("auction_score")) is not None:
        return True
    return str(row.get("candidate_source") or "") != "preferred_sample"


def kpl_lock_king_item(row: dict[str, Any], source_path: Path, signal_date: str, phase: str) -> UniverseItem | None:
    if not kpl_lock_candidate_has_live_evidence(row):
        return None
    ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
    if not ts_code:
        return None
    source_sector = str(row.get("source_sector") or "")
    preferred_role = str(row.get("preferred_role") or row.get("role") or row.get("candidate_source") or "")
    return {
        "ts_code": ts_code,
        "code": ts_code.split(".")[0],
        "name": str(row.get("name") or ""),
        "role": "market_watch",
        "source_family": "kpl_lock_king_shadow",
        "source_path": str(source_path),
        "source_trade_date": signal_date,
        "theme": source_sector,
        "trust_level": "L_SHADOW",
        "manual_action_allowed": False,
        "note": " / ".join(part for part in (f"kpl_lock_king:{signal_date}:{phase}", source_sector, preferred_role) if part),
    }


def load_kpl_lock_king_universe(base_path: Path, trade_date: str, lookback_days: int) -> list[UniverseItem]:
    track_path = base_path / "track"
    dates: list[str] = []
    for path in sorted(track_path.glob("kpl_lock_king_live_guard_*.jsonl")):
        signal_date = path.stem.replace("kpl_lock_king_live_guard_", "")
        if len(signal_date) == 8 and signal_date.isdigit() and signal_date <= trade_date:
            dates.append(signal_date)
    items: list[UniverseItem] = []
    seen: set[str] = set()
    for signal_date in sorted(set(dates))[-lookback_days:][::-1]:
        path = track_path / f"kpl_lock_king_live_guard_{signal_date}.jsonl"
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid KPL lock king JSONL: path={path} line={line_no}") from exc
            if not isinstance(payload, dict):
                continue
            phase = str(payload.get("phase") or "KPL_LOCK_KING")
            rows = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                item = kpl_lock_king_item(row, path, signal_date, phase)
                if item is None:
                    continue
                ts_code = str(item.get("ts_code") or "")
                if ts_code and ts_code not in seen:
                    seen.add(ts_code)
                    items.append(item)
    return items


def latest_daily_review_path(base_path: Path, trade_date: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in sorted((base_path / "track").glob("data_harbor_daily_review_*.json")):
        review_date = path.stem.replace("data_harbor_daily_review_", "")
        if len(review_date) == 8 and review_date.isdigit() and review_date < trade_date:
            candidates.append((review_date, path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], str(item[1])))[1]


def load_market_intel_prior_context(base_path: Path, trade_date: str) -> dict[str, MarketIntelPriorContext]:
    path = latest_daily_review_path(base_path, trade_date)
    if path is None:
        return {}
    payload = read_json_object(path)
    source_trade_date = str(payload.get("date") or "")
    prior_age_days = date_age_days(trade_date, source_trade_date)
    if prior_age_days is None or prior_age_days < 0 or prior_age_days > 1:
        return {}
    market_intel = payload.get("market_intel") if isinstance(payload.get("market_intel"), dict) else {}
    dragon_tiger_rows = market_intel.get("dragon_tiger") if isinstance(market_intel.get("dragon_tiger"), list) else []
    minute_rows = market_intel.get("minute_kline_digest") if isinstance(market_intel.get("minute_kline_digest"), list) else []
    contexts: dict[str, MarketIntelPriorContext] = {}
    for row in dragon_tiger_rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not ts_code:
            continue
        contexts[ts_code] = {
            "ts_code": ts_code,
            "source_trade_date": source_trade_date,
            "prior_age_days": prior_age_days,
            "trust_level": "L_SHADOW",
            "runtime_boundary": {
                "trigger_allowed": False,
                "ranking_allowed": True,
                "explanation_allowed": True,
            },
            "dragon_tiger_strength": float(row.get("net_amount") or 0.0),
            "note": "market_intel_prior_context; prior_only; non_trigger",
        }
    for row in minute_rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
        if not ts_code:
            continue
        context = contexts.setdefault(
            ts_code,
            {
                "ts_code": ts_code,
                "source_trade_date": source_trade_date,
                "prior_age_days": prior_age_days,
                "trust_level": "L_SHADOW",
                "runtime_boundary": {
                    "trigger_allowed": False,
                    "ranking_allowed": True,
                    "explanation_allowed": True,
                },
                "note": "market_intel_prior_context; prior_only; non_trigger",
            },
        )
        context["late_structure_prior"] = str(row.get("trend") or "")
        context["late_return_pct"] = float(row.get("late_return_pct") or 0.0)
    return contexts


def load_opening_anchor_diffusion_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    path = latest_daily_review_path(base_path, trade_date)
    if path is None:
        return []
    payload = read_json_object(path)
    items: list[UniverseItem] = []
    anchor_section = payload.get("strongest_anchor_section") if isinstance(payload.get("strongest_anchor_section"), dict) else {}
    full_day = anchor_section.get("full_day_truth_anchor") if isinstance(anchor_section.get("full_day_truth_anchor"), dict) else {}
    anchors = full_day.get("anchors") if isinstance(full_day.get("anchors"), list) else []
    for anchor in anchors:
        if not isinstance(anchor, dict):
            continue
        code = normalize_ts_code(anchor.get("representative_code"))
        items.append({
            "ts_code": code,
            "name": str(anchor.get("theme") or ""),
            "role": "opening_anchor",
            "source_family": "opening_anchor_post_close",
            "source_path": str(path),
            "source_trade_date": str(payload.get("date") or ""),
            "theme": str(anchor.get("theme") or ""),
            "trust_level": str(anchor.get("trust_level") or "L_TRUTH"),
            "post_close_evaluation_only": True,
            "manual_action_allowed": False,
            "note": "post_close_evaluation_only; not intraday observable anchor",
        })
    diffusion_section = payload.get("diffusion_targets_section") if isinstance(payload.get("diffusion_targets_section"), dict) else {}
    groups = diffusion_section.get("groups") if isinstance(diffusion_section.get("groups"), list) else []
    for group in groups:
        if not isinstance(group, dict):
            continue
        rows = group.get("items") if isinstance(group.get("items"), list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = normalize_ts_code(row.get("code"))
            items.append({
                "ts_code": code,
                "name": str(row.get("theme") or ""),
                "role": "opening_anchor_diffusion",
                "source_family": "opening_anchor_diffusion_post_close",
                "source_path": str(path),
                "source_trade_date": str(payload.get("date") or ""),
                "theme": str(row.get("theme") or ""),
                "trust_level": str(row.get("trust_level") or "L_CANDIDATE"),
                "post_close_evaluation_only": True,
                "manual_action_allowed": False,
                "note": f"post_close_evaluation_only; anchor_ref={group.get('anchor_ref') or ''}; {row.get('reason') or ''}",
            })
    return items


def ths_self_selected_item(row: dict[str, Any], source_path: Path, trade_date: str) -> UniverseItem | None:
    ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
    if not ts_code:
        return None
    return {
        "ts_code": ts_code,
        "code": ts_code.split(".")[0],
        "name": str(row.get("name") or ""),
        "role": "market_watch",
        "source_family": "ths_self_selected",
        "source_path": str(source_path),
        "source_trade_date": str(row.get("source_trade_date") or trade_date),
        "trust_level": "L_MANUAL_WATCH",
        "post_close_evaluation_only": False,
        "manual_action_allowed": False,
        "note": "ths_self_selected; TATA watch only; read_only; no_auto_trade",
    }


def load_ths_self_selected_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    path = ths_self_selected_path(base_path)
    if not path.exists():
        return []
    payload = read_json_object(path)
    rows = payload.get("items") if isinstance(payload.get("items"), list) else []
    items: list[UniverseItem] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = ths_self_selected_item(row, path, trade_date)
        if item is None:
            continue
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    return items


def load_market_watch_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    items: list[UniverseItem] = []
    seen: set[tuple[str, str, str]] = set()
    for row in (
        load_ths_self_selected_universe(base_path, trade_date)
        + load_catalyst_shadow_universe(base_path, trade_date)
        + load_kpl_lock_king_universe(base_path, trade_date, 2)
        + load_opening_anchor_diffusion_universe(base_path, trade_date)
    ):
        key = (str(row.get("source_family") or ""), str(row.get("ts_code") or ""), str(row.get("theme") or ""))
        if key in seen:
            continue
        seen.add(key)
        items.append(row)
    return items


def load_manual_copilot_universe(base_path: Path, trade_date: str) -> list[UniverseItem]:
    return load_manual_position_universe(base_path, trade_date) + load_market_watch_universe(base_path, trade_date)
