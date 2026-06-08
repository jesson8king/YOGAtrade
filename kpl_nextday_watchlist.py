#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a read-only KPL next-day observation watchlist."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"
SCHEMA_VERSION = "kpl_nextday_watchlist_v2"
EMOTION_REQUIRED_FIELDS = ("mood_count", "sentiment_history", "money_effect_hist", "top_sectors")
REJECTED_PRINCIPLES = (
    "满仓",
    "打板",
    "低吸",
    "翘板",
    "隔日不板就砸",
    "任何买卖动作",
)
REJECTED_ACTION_TERMS = (
    "买点",
    "卖点",
    "止盈",
    "止损",
    "建仓",
    "加仓",
    "减仓",
    "清仓",
    "满仓",
    "打板",
    "低吸",
    "翘板",
    "BUY",
    "SELL",
    "AUTO_PASS",
    "BROKER",
)
THEME_BRIDGE_PROFILES: dict[str, dict[str, Any]] = {
    "算力": {
        "preferred_sectors": ("智能电网", "电源", "通信", "电力", "发电机"),
        "bridge_keywords": ("算力", "数据中心", "液冷", "东数西算", "服务器", "AI", "通信"),
        "sector_weights": {"智能电网": 24, "电源": 22, "通信": 18, "电力": 14, "发电机": 12},
    },
    "芯片": {
        "preferred_sectors": ("通信", "算力", "先进封装", "存储芯片", "第三代半导体"),
        "bridge_keywords": ("芯片", "半导体", "存储", "先进封装", "光刻胶", "服务器", "通信"),
        "sector_weights": {"通信": 22, "算力": 18},
    },
    "电力": {
        "preferred_sectors": ("智能电网", "电源", "发电机", "储能", "通信"),
        "bridge_keywords": ("智能电网", "特高压", "电源", "储能", "算力", "数据中心"),
        "sector_weights": {"智能电网": 24, "电源": 22, "发电机": 16, "储能": 14, "通信": 12},
    },
    "通信": {
        "preferred_sectors": ("算力", "芯片", "电源", "智能电网"),
        "bridge_keywords": ("通信", "光模块", "PCB", "算力", "服务器", "数据中心"),
        "sector_weights": {"算力": 24, "芯片": 18, "电源": 14, "智能电网": 12},
    },
}


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build read-only KPL next-day observation watchlist.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=True)
    parser.add_argument("--next-date", required=True)
    parser.add_argument("--source", choices=("review", "historical"), default="review")
    parser.add_argument("--min-sector-count", type=int, default=8)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def resolve_date_key(raw_date: str) -> str:
    if not raw_date.isdigit() or len(raw_date) != 8:
        raise ValueError(f"invalid date key: {raw_date}")
    return raw_date


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return data


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as file_obj:
        json.dump(payload, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")
        temp_name = file_obj.name
    os.chmod(temp_name, 0o644)
    Path(temp_name).replace(path)


def evidence_path(date_key: str, source: str) -> Path:
    if source == "review":
        return TRACK_PATH / f"data_harbor_daily_review_{date_key}.json"
    return KAIPANLA_TRACK_PATH / f"historical_evidence_{date_key}.json"


def kpl_supplement(evidence: dict[str, Any]) -> dict[str, Any]:
    supplement = evidence.get("kpl_supplement", {})
    return supplement if isinstance(supplement, dict) else {}


def external_material_absorption_policy() -> dict[str, Any]:
    return {
        "absorbed_principles": [
            "情绪周期作为市场观察标签",
            "主线纯度作为个股观察展示过滤",
            "模式内等待作为状态通知优先规则",
            "纪律复盘作为人工真值后的台账约束",
        ],
        "rejected_principles": list(REJECTED_PRINCIPLES),
        "rejected_action_terms": list(REJECTED_ACTION_TERMS),
        "policy": "External material may enrich observation evidence only; it must not become trading action, AI Gate pass, broker route, or automatic decision.",
    }


def emotion_source_payload(evidence: dict[str, Any]) -> dict[str, Any]:
    supplement = kpl_supplement(evidence)
    top_sectors = evidence.get("top_sectors", [])
    return {
        "mood_count": supplement.get("mood_count", {}),
        "sentiment_history": supplement.get("sentiment_history", {}),
        "money_effect_hist": supplement.get("money_effect_hist", {}),
        "top_sectors": top_sectors if isinstance(top_sectors, list) else [],
    }


def present_emotion_fields(source: dict[str, Any]) -> list[str]:
    present: list[str] = []
    for field in EMOTION_REQUIRED_FIELDS:
        value = source.get(field)
        if isinstance(value, dict) and value:
            present.append(field)
        elif isinstance(value, list) and value:
            present.append(field)
    return present


def display_policy_for_phase(phase: str) -> str:
    if phase in {"STARTING", "CONFIRMED"}:
        return "individual_observation_allowed"
    return "status_only"


def emotion_cycle_gate(evidence: dict[str, Any]) -> dict[str, Any]:
    source = emotion_source_payload(evidence)
    present = present_emotion_fields(source)
    missing = [field for field in EMOTION_REQUIRED_FIELDS if field not in present]
    source_fields = {
        "mood_count": source.get("mood_count", {}),
        "sentiment_history": source.get("sentiment_history", {}),
        "money_effect_hist": source.get("money_effect_hist", {}),
        "top_sector_count": len(source.get("top_sectors", [])) if isinstance(source.get("top_sectors"), list) else 0,
    }
    if missing:
        return {
            "phase": "UNKNOWN",
            "display_policy": "status_only",
            "source_health": "missing",
            "source_fields_present": present,
            "source_fields_missing": missing,
            "source_fields": source_fields,
            "degraded_reason": "missing_required_emotion_fields",
            "reason_codes": ["emotion_fields_missing"],
        }

    mood = source["mood_count"]
    sentiment = source["sentiment_history"]
    money_effect = source["money_effect_hist"]
    latest = sentiment.get("latest", {}) if isinstance(sentiment.get("latest"), dict) else {}
    previous = sentiment.get("previous", {}) if isinstance(sentiment.get("previous"), dict) else {}

    limit_up = int(latest.get("limit_up_count", 0) or 0)
    loss_count = int(latest.get("loss_count", 0) or 0)
    strong = float(latest.get("strong", 0.0) or 0.0)
    previous_strong = float(previous.get("strong", 0.0) or 0.0)
    lianban_height = float(latest.get("lianban_height", 0.0) or 0.0)
    avg_limit_up = float(sentiment.get("avg_limit_up_count_5", 0.0) or 0.0)
    avg_loss = float(sentiment.get("avg_loss_count_5", 0.0) or 0.0)
    avg_lianban = float(sentiment.get("avg_lianban_height_5", 0.0) or 0.0)
    latest_yll = float(money_effect.get("latest_yll", 0.0) or 0.0)
    avg_yll_5 = float(money_effect.get("avg_yll_5", 0.0) or 0.0)
    up_count = int(mood.get("up_count", 0) or 0)
    down_count = int(mood.get("down_count", 0) or 0)

    reason_codes: list[str] = []
    if limit_up <= max(20.0, avg_limit_up * 0.5) or latest_yll <= 0.0:
        phase = "ICE"
        reason_codes.append("low_limitup_or_money_effect")
    elif loss_count >= max(8.0, avg_loss * 1.5) and down_count > up_count:
        phase = "FADING"
        reason_codes.append("loss_count_and_decliners_elevated")
    elif limit_up >= avg_limit_up * 1.2 and latest_yll >= avg_yll_5 * 1.2 and lianban_height >= avg_lianban:
        phase = "CLIMAX"
        reason_codes.append("hot_emotion_observation_only")
    elif limit_up >= avg_limit_up * 0.9 and latest_yll >= avg_yll_5 * 0.8 and strong >= previous_strong:
        phase = "CONFIRMED"
        reason_codes.append("emotion_confirmed")
    elif strong > previous_strong or limit_up > avg_limit_up * 0.75:
        phase = "STARTING"
        reason_codes.append("emotion_starting")
    else:
        phase = "FADING"
        reason_codes.append("emotion_not_confirmed")

    return {
        "phase": phase,
        "display_policy": display_policy_for_phase(phase),
        "source_health": "ready",
        "source_fields_present": present,
        "source_fields_missing": [],
        "source_fields": source_fields,
        "degraded_reason": "",
        "reason_codes": reason_codes,
    }


def theme_bridge_profile(strongest_sector: str) -> dict[str, Any]:
    for keyword, profile in THEME_BRIDGE_PROFILES.items():
        if keyword in strongest_sector:
            return {**profile, "bridge_profile_matched": True}
    return {
        "preferred_sectors": tuple(),
        "bridge_keywords": (strongest_sector,),
        "sector_weights": {},
        "bridge_profile_matched": False,
    }


def board_text_score(board_text: str) -> int:
    if not board_text:
        return 0
    lianban_match = re.search(r"(\d+)连板", board_text)
    if lianban_match:
        return int(lianban_match.group(1))
    ladder_match = re.search(r"(\d+)天(\d+)板", board_text)
    if ladder_match:
        return int(ladder_match.group(2))
    if "首板" in board_text:
        return 1
    numbers = [int(value) for value in re.findall(r"(\d+)", board_text)]
    return numbers[-1] if numbers and "板" in board_text else 0


def bridge_keyword_hits(concepts: str, bridge_keywords: Sequence[str]) -> int:
    return sum(1 for keyword in bridge_keywords if keyword and keyword in concepts)


def limitup_perf_path(date_key: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"limitup_perf_{date_key}.json"


def review_markdown_path(date_key: str) -> Path:
    return BASE_PATH / "output" / f"data_harbor_daily_review_{date_key}.md"


def limitup_perf_rows(date_key: str) -> list[dict[str, Any]]:
    payload = read_json(limitup_perf_path(date_key))
    info = payload.get("info", [])
    if not isinstance(info, list) or not info:
        return []
    rows = info[0]
    if not isinstance(rows, list):
        return []
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 23:
            continue
        parsed.append(
            {
                "code": str(row[0]),
                "name": str(row[1]),
                "primary_sector": str(row[5]),
                "net_inflow": float(row[11] or 0.0),
                "concepts": str(row[12]),
                "turnover_rate": float(row[14] or 0.0),
                "board_text": str(row[16]),
                "sector_rank": int(row[20] or 0),
                "price": float(row[21] or 0.0),
                "pct_chg": float(row[22] or 0.0),
            }
        )
    return parsed


def strong_sectors(evidence: dict[str, Any], min_sector_count: int) -> list[dict[str, Any]]:
    sectors = evidence.get("top_sectors", [])
    if not isinstance(sectors, list):
        return []
    selected: list[dict[str, Any]] = []
    for rank, row in enumerate(sectors[:3], start=1):
        if not isinstance(row, dict):
            continue
        count = int(row.get("count", 0) or 0)
        if count < min_sector_count:
            continue
        selected.append(
            {
                "rank": rank,
                "name": str(row.get("name", "")),
                "count": count,
                "stocks": row.get("stocks", []) if isinstance(row.get("stocks", []), list) else [],
            }
        )
    return selected


def risk_exclusions(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = kpl_supplement(evidence).get("sharp_withdrawal", [])
    if not isinstance(rows, list):
        return []
    exclusions: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code", ""))
        if not code:
            continue
        exclusions.append(
            {
                "code": code,
                "name": str(row.get("name", "")),
                "high_pct": row.get("high_pct"),
                "retreat_pct": row.get("retreat_pct"),
                "close_pct": row.get("close_pct"),
            }
        )
    return exclusions


def sample_rows(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = evidence.get("samples", [])
    return rows if isinstance(rows, list) else []


def resolved_code_status(code: str) -> str:
    return "resolved" if code else "unresolved"


def markdown_preferred_samples(date_key: str, perf_by_name: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    path = review_markdown_path(date_key)
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    for match in re.finditer(r"- `([^`]+)` / (市场最强锚样本|持续性观察样本)：", text):
        name = str(match.group(1))
        role = str(match.group(2))
        perf = perf_by_name.get(name, {})
        code = str(perf.get("code", ""))
        rows.append(
            {
                "name": name,
                "code": code,
                "code_resolution_status": resolved_code_status(code),
                "role": role,
                "source_sector": str(perf.get("primary_sector", "")),
                "selection_method": "review_markdown",
            }
        )
    return rows


def markdown_recovery_status(date_key: str, recovered_count: int) -> str:
    path = review_markdown_path(date_key)
    if not path.exists():
        return "missing"
    return f"parsed_{recovered_count}" if recovered_count > 0 else "parsed_zero"


def limitup_row_by_name(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {str(row.get("name", "")): row for row in rows if str(row.get("name", ""))}


def anchor_sample_from_evidence(sectors: list[dict[str, Any]], perf_by_name: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if not sectors:
        return None
    strongest_sector = sectors[0]
    stocks = strongest_sector.get("stocks", [])
    if not isinstance(stocks, list) or not stocks:
        return None
    ranked_stocks = sorted(
        [str(stock) for stock in stocks if str(stock)],
        key=lambda stock: (
            int((perf_by_name.get(stock, {}) or {}).get("sector_rank", 9999) or 9999),
            -float((perf_by_name.get(stock, {}) or {}).get("net_inflow", 0.0) or 0.0),
            -float(board_text_score(str((perf_by_name.get(stock, {}) or {}).get("board_text", "")))),
        ),
    )
    if not ranked_stocks:
        return None
    name = ranked_stocks[0]
    perf = perf_by_name.get(name, {})
    code = str(perf.get("code", ""))
    return {
        "name": name,
        "code": code,
        "code_resolution_status": resolved_code_status(code),
        "role": "市场最强锚样本",
        "source_sector": str(strongest_sector.get("name", "")),
        "selection_method": "strongest_sector_fallback_explicit_sector_rank_net_inflow",
    }


def continuation_sample_from_bridge(sectors: list[dict[str, Any]], perf_rows: list[dict[str, Any]], used_names: set[str]) -> dict[str, Any] | None:
    if not sectors:
        return None
    strongest_sector = str(sectors[0].get("name", ""))
    sector_count_map = {str(row.get("name", "")): int(row.get("count", 0) or 0) for row in sectors}
    profile = theme_bridge_profile(strongest_sector)
    bridge_profile_matched = bool(profile.get("bridge_profile_matched", False))
    preferred_sectors = tuple(str(item) for item in profile.get("preferred_sectors", ()))
    bridge_keywords = tuple(str(item) for item in profile.get("bridge_keywords", ()))
    sector_weights = {str(key): int(value) for key, value in dict(profile.get("sector_weights", {})).items()}
    candidates: list[tuple[float, dict[str, Any]]] = []
    for row in perf_rows:
        name = str(row.get("name", ""))
        primary_sector = str(row.get("primary_sector", ""))
        if not name or name in used_names or primary_sector == strongest_sector:
            continue
        hits = bridge_keyword_hits(str(row.get("concepts", "")), bridge_keywords)
        if primary_sector not in preferred_sectors and hits == 0:
            continue
        sector_count = float(sector_count_map.get(primary_sector, 0))
        bridge_score = float(hits * 18)
        board_score = float(board_text_score(str(row.get("board_text", ""))) * 4)
        sector_score = float(sector_weights.get(primary_sector, 8 if hits > 0 else 0))
        turnover_score = float(row.get("turnover_rate", 0.0)) * 0.1
        total_score = bridge_score + board_score + sector_score + sector_count * 0.5 + turnover_score
        candidates.append((total_score, row))
    if not candidates:
        return None
    _, chosen = max(
        candidates,
        key=lambda item: (
            item[0],
            bridge_keyword_hits(str(item[1].get("concepts", "")), bridge_keywords),
            board_text_score(str(item[1].get("board_text", ""))),
            float(item[1].get("turnover_rate", 0.0)),
        ),
    )
    code = str(chosen.get("code", ""))
    return {
        "name": str(chosen.get("name", "")),
        "code": code,
        "code_resolution_status": resolved_code_status(code),
        "role": "持续性观察样本",
        "source_sector": str(chosen.get("primary_sector", "")),
        "selection_method": "bridge_fallback",
        "bridge_profile_matched": bridge_profile_matched,
    }


def preferred_samples(evidence: dict[str, Any], sectors: list[dict[str, Any]], date_key: str) -> list[dict[str, Any]]:
    samples = sample_rows(evidence)
    perf_rows = limitup_perf_rows(date_key)
    perf_by_name = limitup_row_by_name(perf_rows)
    selected: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        role = str(sample.get("role", ""))
        if role not in {"市场最强锚样本", "持续性观察样本"}:
            continue
        name = str(sample.get("name", ""))
        if not name or name in used_names:
            continue
        perf = perf_by_name.get(name, {})
        code = str(perf.get("code", ""))
        selected.append(
            {
                "name": name,
                "code": code,
                "code_resolution_status": resolved_code_status(code),
                "role": role,
                "source_sector": str(perf.get("primary_sector", "")),
                "selection_method": "review_samples",
            }
        )
        used_names.add(name)
    recovered_markdown_samples = markdown_preferred_samples(date_key, perf_by_name)
    for sample in recovered_markdown_samples:
        role = str(sample.get("role", ""))
        name = str(sample.get("name", ""))
        if not name or name in used_names:
            continue
        if any(item["role"] == role for item in selected):
            continue
        selected.append(sample)
        used_names.add(name)
    if not any(item["role"] == "市场最强锚样本" for item in selected):
        anchor_sample = anchor_sample_from_evidence(sectors, perf_by_name)
        if anchor_sample is not None and str(anchor_sample.get("name", "")) not in used_names:
            selected.append(anchor_sample)
            used_names.add(str(anchor_sample["name"]))
    if not any(item["role"] == "持续性观察样本" for item in selected):
        continuation_sample = continuation_sample_from_bridge(sectors, perf_rows, used_names)
        if continuation_sample is not None:
            selected.append(continuation_sample)
    return selected


def mainline_purity_status(sample: dict[str, Any], sectors: list[dict[str, Any]]) -> str:
    sector_names = {str(row.get("name", "")) for row in sectors if isinstance(row, dict)}
    source_sector = str(sample.get("source_sector", ""))
    role = str(sample.get("role", ""))
    if source_sector and source_sector in sector_names:
        return "mainline"
    if role == "市场最强锚样本":
        return "anchor_exception_review"
    if source_sector:
        return "non_mainline"
    return "missing_source_sector"


def enrich_sample_retention_fields(sample: dict[str, Any], sectors: list[dict[str, Any]], risk_codes: set[str], watchlist_status: str, emotion_gate: dict[str, Any]) -> dict[str, Any]:
    code = str(sample.get("code", ""))
    role = str(sample.get("role", ""))
    purity_status = mainline_purity_status(sample, sectors)
    reason_codes: list[str] = []
    if watchlist_status != "ready":
        reason_codes.append("watchlist_not_ready")
    if str(emotion_gate.get("display_policy", "")) == "status_only":
        reason_codes.append("emotion_status_only")
    if code in risk_codes:
        reason_codes.append("risk_exclusion")
    if purity_status in {"non_mainline", "missing_source_sector"}:
        reason_codes.append(purity_status)
    anchor_exception = purity_status == "anchor_exception_review" and role == "市场最强锚样本"
    return {
        **sample,
        "mainline_purity_status": purity_status,
        "anchor_exception_review": anchor_exception,
        "shadow_push_blocked": bool(reason_codes),
        "shadow_push_block_reason_codes": reason_codes,
        "evidence_retained": True,
        "ledger_retained": True,
        "truth_loop_retained": True,
    }


def apply_mainline_purity_gate(samples: list[dict[str, Any]], sectors: list[dict[str, Any]], exclusions: list[dict[str, Any]], watchlist_status: str, emotion_gate: dict[str, Any]) -> list[dict[str, Any]]:
    risk_codes = {str(row.get("code", "")) for row in exclusions if isinstance(row, dict) and str(row.get("code", ""))}
    return [
        enrich_sample_retention_fields(sample, sectors, risk_codes, watchlist_status, emotion_gate)
        for sample in samples
    ]


def build_payload(date_key: str, next_date: str, source: str, min_sector_count: int) -> dict[str, Any]:
    path = evidence_path(date_key, source)
    evidence = read_json(path)
    emotion_gate = emotion_cycle_gate(evidence)
    sectors = strong_sectors(evidence, min_sector_count)
    exclusions = risk_exclusions(evidence)
    status = "ready" if sectors else "no_strong_sector"
    preferred = apply_mainline_purity_gate(preferred_samples(evidence, sectors, date_key), sectors, exclusions, status, emotion_gate)
    markdown_count = len(markdown_preferred_samples(date_key, limitup_row_by_name(limitup_perf_rows(date_key))))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_date": date_key,
        "target_date": next_date,
        "source": source,
        "source_path": str(path),
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "emotion_cycle_gate": emotion_gate,
        "external_material_absorption_policy": external_material_absorption_policy(),
        "rule": {
            "min_sector_count": min_sector_count,
            "next_auction_positive_required": True,
            "risk_exclusion_applied": True,
            "minute_lock_rule": "09:31-09:45 min_pct >= 8 and avg_support_ratio >= 0.5",
        },
        "strong_sectors": sectors,
        "preferred_samples": preferred,
        "preferred_sample_codes": [row["code"] for row in preferred if str(row.get("code", ""))],
        "preferred_unresolved_count": sum(1 for row in preferred if str(row.get("code_resolution_status", "")) == "unresolved"),
        "markdown_recovery_status": markdown_recovery_status(date_key, markdown_count),
        "risk_exclusions": exclusions,
        "risk_exclusion_codes": [row["code"] for row in exclusions],
        "status": status,
        "notes": [
            "This artifact is an observation watchlist only.",
            "No trading action, AI Gate path, BUY, AUTO_PASS, or production decision path is connected.",
        ],
    }


def output_path(next_date: str, source_date: str) -> Path:
    return KAIPANLA_TRACK_PATH / f"nextday_watchlist_{next_date}_from_{source_date}.json"


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(str(args.date))
    next_date = resolve_date_key(str(args.next_date))
    payload = build_payload(date_key, next_date, str(args.source), int(args.min_sector_count))
    if args.write:
        path = output_path(next_date, date_key)
        write_json(path, payload)
        print(json.dumps({"output_path": str(path), "status": payload["status"], "strong_sectors": payload["strong_sectors"]}, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
