#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build focused stock-news evidence for the new YOGA decision stack."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence, TypedDict

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
KAIPANLA_TRACK_PATH = TRACK_PATH / "kaipanla"

sys.path.insert(0, str(BASE_PATH))

from jaeger_core import push_wechat, relay_post, safe_json_save
from production_gateway import evaluate_envelope, write_decision
from production_signal_envelope import FROZEN_ACTIONS, SCHEMA_VERSION
from yoga_runtime import write_task_status


MODULE = "FocusNewsContext"
REPORT_SCHEMA_VERSION = "focus_news_context_v1"
MAX_PUSH_ROWS = 6

MATERIAL_POSITIVE = (
    "中标",
    "签订",
    "合同",
    "订单",
    "业绩预增",
    "扭亏",
    "回购",
    "增持",
    "并购",
    "重组",
    "涨价",
    "量产",
    "获得认证",
    "战略合作",
)
MATERIAL_NEGATIVE = (
    "减持",
    "立案",
    "处罚",
    "监管",
    "问询函",
    "亏损",
    "业绩预亏",
    "终止",
    "解约",
    "诉讼",
    "风险警示",
    "退市",
)
CONTEXT_WORDS = (
    "AI",
    "算力",
    "芯片",
    "半导体",
    "机器人",
    "低空",
    "固态电池",
    "PCB",
    "先进封装",
    "华为",
    "英伟达",
    "汽车",
    "智能驾驶",
)


class FocusTarget(TypedDict):
    ts_code: str
    code6: str
    name: str
    sources: list[str]
    themes: list[str]


class NewsEvidence(TypedDict):
    evidence_id: str
    ts_code: str
    name: str
    target_sources: list[str]
    themes: list[str]
    title: str
    content: str
    source: str
    pub_time: str
    url: str
    direction: str
    materiality: str
    score: float
    matched_keywords: list[str]
    route_hint: str
    pub_time_parse_status: str
    pub_age_seconds: int | None


class NewsFetchResult(TypedDict):
    news_map: dict[str, list[dict[str, Any]]]
    datasource_status: dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build focused stock-news evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", default="today")
    parser.add_argument("--session", default="intraday")
    parser.add_argument("--max-targets", type=int, default=40)
    parser.add_argument("--limit-per-symbol", type=int, default=8)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--gateway", action="store_true")
    return parser.parse_args(list(argv))


def resolve_date_key(value: str) -> str:
    if value == "today" or not value:
        return dt.datetime.now().strftime("%Y%m%d")
    if not re.fullmatch(r"[0-9]{8}", value):
        raise ValueError(f"invalid date: {value}")
    return value


def load_json(path: Path) -> Any:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        return json.load(file_obj)


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if "." in text:
        parts = text.split(".")
        code = parts[0]
        suffix = parts[-1]
        if re.fullmatch(r"[0-9]{6}", code) and suffix in {"SH", "SZ", "BJ"}:
            return f"{code}.{suffix}"
    code = re.sub(r"\D", "", text)[:6]
    if not re.fullmatch(r"[0-9]{6}", code):
        return ""
    if code.startswith(("6", "5", "9")):
        return f"{code}.SH"
    if code.startswith(("8", "4")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def code6(ts_code: str) -> str:
    return ts_code.split(".")[0]


def add_target(targets: dict[str, FocusTarget], ts_code: str, name: str, source: str, theme: str) -> None:
    normalized = normalize_ts_code(ts_code)
    if not normalized:
        return
    row = targets.get(normalized)
    if row is None:
        row = {
            "ts_code": normalized,
            "code6": code6(normalized),
            "name": name.strip() or normalized,
            "sources": [],
            "themes": [],
        }
        targets[normalized] = row
    if source and source not in row["sources"]:
        row["sources"].append(source)
    if theme and theme not in row["themes"]:
        row["themes"].append(theme)
    if name and row["name"] == normalized:
        row["name"] = name.strip()


def load_position_targets(date_key: str) -> dict[str, FocusTarget]:
    data = load_json(TRACK_PATH / "positions.json")
    targets: dict[str, FocusTarget] = {}
    for row in data.get("positions", []) if isinstance(data, dict) else []:
        if isinstance(row, dict):
            add_target(targets, str(row.get("ts_code", "")), str(row.get("name", "")), "position", "")
    for path in sorted(KAIPANLA_TRACK_PATH.glob(f"nextday_watchlist_{date_key}_from_*.json")):
        payload = load_json(path)
        for row in payload.get("preferred_samples", []) if isinstance(payload, dict) else []:
            if isinstance(row, dict):
                add_target(targets, str(row.get("code", "")), str(row.get("name", "")), "kpl_nextday_watchlist", str(row.get("source_sector", "")))
    for path in sorted(TRACK_PATH.glob(f"kpl_lock_king_live_guard_{date_key}_*.json")):
        payload = load_json(path)
        for row in payload.get("candidates", []) if isinstance(payload, dict) else []:
            if isinstance(row, dict):
                add_target(targets, str(row.get("code", "")), str(row.get("name", "")), "kpl_lock_king", str(row.get("source_sector", "")))
    for path in sorted(TRACK_PATH.glob(f"three_line_evidence_{date_key}_*.json")):
        payload = load_json(path)
        for row in payload.get("evidences", []) if isinstance(payload, dict) else []:
            if isinstance(row, dict):
                sector = ""
                sector_evidence = row.get("sector_evidence")
                if isinstance(sector_evidence, dict):
                    sector = str(sector_evidence.get("sector", ""))
                add_target(targets, str(row.get("ts_code", row.get("code", ""))), str(row.get("name", "")), "three_line_evidence", sector)
    return targets


def fetch_news(targets: list[FocusTarget], limit_per_symbol: int) -> NewsFetchResult:
    symbols = [target["code6"] for target in targets]
    if not symbols:
        return {"news_map": {}, "datasource_status": {"status": "empty", "reason": "no_targets", "requested_symbols": 0, "returned_rows": 0}}
    response = relay_post("/api/akshare/news", {"symbols": symbols, "limit": limit_per_symbol}, timeout=30, module=MODULE)
    if not isinstance(response, dict):
        return {
            "news_map": {},
            "datasource_status": {
                "status": "failed",
                "reason": "relay_post_returned_empty_or_non_dict",
                "requested_symbols": len(symbols),
                "returned_rows": 0,
            },
        }
    data = response.get("data")
    news_map = data if isinstance(data, dict) else {}
    returned_rows = sum(len(items) for items in news_map.values() if isinstance(items, list))
    status = "ok" if returned_rows > 0 else "empty"
    return {
        "news_map": news_map,
        "datasource_status": {
            "status": status,
            "reason": "" if status == "ok" else "relay_ok_no_news_rows",
            "requested_symbols": len(symbols),
            "returned_rows": returned_rows,
        },
    }


def normalize_news_item(item: dict[str, Any]) -> dict[str, str]:
    title = str(item.get("新闻标题") or item.get("title") or item.get("标题") or "").strip()
    content = str(item.get("新闻内容") or item.get("content") or item.get("摘要") or item.get("digest") or "").strip()
    source = str(item.get("文章来源") or item.get("source") or item.get("media") or "").strip()
    pub_time = str(item.get("发布时间") or item.get("time") or item.get("pub_time") or item.get("date") or "").strip()
    url = str(item.get("新闻链接") or item.get("url") or item.get("link") or "").strip()
    return {"title": title, "content": content, "source": source, "pub_time": pub_time, "url": url}


def score_news(title: str, content: str, target: FocusTarget) -> tuple[str, str, float, list[str]]:
    text = f"{title} {content}"
    positive = [word for word in MATERIAL_POSITIVE if word in text]
    negative = [word for word in MATERIAL_NEGATIVE if word in text]
    context = [word for word in CONTEXT_WORDS if word in text]
    theme_hits = [theme for theme in target["themes"] if theme and theme in text]
    theme_bonus = min((len(context) + len(theme_hits)) * 4.0, 16.0)
    if negative and positive:
        score = 58.0 + min((len(negative) + len(positive)) * 4.0, 16.0) + theme_bonus
        return "mixed", "material", min(score, 78.0), negative + positive + context + theme_hits
    if negative:
        score = 62.0 + min(len(negative) * 7.0, 18.0) + theme_bonus
        return "negative", "material", min(score, 88.0), negative + context + theme_hits
    if positive:
        base = 55.0
        keyword_score = min(len(positive) * 8.0, 24.0)
        score = base + keyword_score + theme_bonus
        if len(positive) < 2:
            score = min(score, 76.0)
        return "positive", "material", min(score, 90.0), positive + context + theme_hits
    if context or theme_hits:
        score = 38.0 + theme_bonus
        return "neutral", "context", min(score, 74.0), context + theme_hits
    return "neutral", "background", 20.0, []


def evidence_id(date_key: str, ts_code: str, title: str, pub_time: str) -> str:
    digest = hashlib.sha1(f"{date_key}:{ts_code}:{title}:{pub_time}".encode("utf-8")).hexdigest()[:12]
    return f"news_{date_key}_{code6(ts_code)}_{digest}"


def route_hint(score: float, materiality: str, direction: str) -> str:
    if materiality == "material" and direction == "positive" and score >= 82.0:
        return "manual_review_now"
    if direction == "negative" and score >= 72.0:
        return "risk_review"
    if direction == "mixed" and score >= 65.0:
        return "risk_review"
    if score >= 55.0:
        return "summary_review"
    return "ledger_only"


def parse_news_time(value: str) -> tuple[dt.datetime | None, str]:
    text = str(value or "").strip()
    if not text:
        return None, "missing"
    candidates = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y%m%d %H:%M:%S",
        "%Y%m%d",
    ]
    for fmt in candidates:
        try:
            parsed = dt.datetime.strptime(text[:19], fmt)
            return parsed, "parsed"
        except ValueError:
            continue
    return None, "unparsed"


def age_seconds(parsed: dt.datetime | None, now: dt.datetime) -> int | None:
    if parsed is None:
        return None
    return max(0, int((now - parsed).total_seconds()))


def build_evidence(date_key: str, targets: list[FocusTarget], news_map: dict[str, list[dict[str, Any]]]) -> list[NewsEvidence]:
    rows: list[NewsEvidence] = []
    seen: set[str] = set()
    now = dt.datetime.now()
    by_code = {target["code6"]: target for target in targets}
    for raw_code, items in news_map.items():
        target = by_code.get(str(raw_code).split(".")[0])
        if target is None or not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            normalized = normalize_news_item(item)
            title = normalized["title"]
            if not title:
                continue
            key = f"{target['ts_code']}:{title}:{normalized['pub_time']}"
            if key in seen:
                continue
            seen.add(key)
            direction, materiality, score, keywords = score_news(title, normalized["content"], target)
            parsed_time, parse_status = parse_news_time(normalized["pub_time"])
            rows.append({
                "evidence_id": evidence_id(date_key, target["ts_code"], title, normalized["pub_time"]),
                "ts_code": target["ts_code"],
                "name": target["name"],
                "target_sources": target["sources"],
                "themes": target["themes"],
                "title": title,
                "content": normalized["content"][:240],
                "source": normalized["source"],
                "pub_time": normalized["pub_time"],
                "url": normalized["url"],
                "direction": direction,
                "materiality": materiality,
                "score": round(score, 2),
                "matched_keywords": sorted(set(keywords)),
                "route_hint": route_hint(score, materiality, direction),
                "pub_time_parse_status": parse_status,
                "pub_age_seconds": age_seconds(parsed_time, now),
            })
    return sorted(rows, key=lambda row: (row["score"], row["pub_time"]), reverse=True)


def output_paths(date_key: str, session: str) -> tuple[Path, Path]:
    suffix = slug(session)
    return (
        TRACK_PATH / f"focus_news_context_{date_key}_{suffix}.json",
        OUTPUT_PATH / f"focus_news_context_{date_key}_{suffix}.md",
    )


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_") or "intraday"


def render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        f"# 关注股消息证据层 | {payload['date']} | {payload['session']}",
        "",
        f"- 目标池：{payload['target_count']} 只",
        f"- 新闻证据：{payload['news_count']} 条",
        f"- 数据源：{payload.get('datasource_status', {}).get('status', 'unknown')}",
        f"- 人工复核候选：{len(payload['manual_review_now'])} 条",
        f"- 风险复核候选：{len(payload['risk_review'])} 条",
        "",
    ]
    rows = payload["manual_review_now"] + payload["risk_review"] + payload["summary_review"]
    if not rows:
        lines.append("无达到复核门槛的个股消息。")
        return "\n".join(lines)
    lines.append("## 关键样本")
    for row in rows[:12]:
        lines.append("")
        lines.append(f"### {row['name']}（{row['ts_code']}）")
        lines.append(f"- 路由：{row['route_hint']} | 方向：{row['direction']} | 分数：{row['score']}")
        lines.append(f"- 来源池：{', '.join(row['target_sources'])}")
        if row["themes"]:
            lines.append(f"- 主题：{', '.join(row['themes'][:4])}")
        lines.append(f"- 标题：{row['title']}")
        if row["matched_keywords"]:
            lines.append(f"- 命中：{', '.join(row['matched_keywords'][:8])}")
    return "\n".join(lines)


def build_payload(date_key: str, session: str, max_targets: int, limit_per_symbol: int) -> dict[str, Any]:
    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    target_map = load_position_targets(date_key)
    targets = sorted(target_map.values(), key=lambda row: (0 if "position" in row["sources"] else 1, row["ts_code"]))[:max_targets]
    fetch_result = fetch_news(targets, limit_per_symbol)
    evidences = build_evidence(date_key, targets, fetch_result["news_map"])
    manual_review_now = [row for row in evidences if row["route_hint"] == "manual_review_now"]
    risk_review = [row for row in evidences if row["route_hint"] == "risk_review"]
    summary_review = [row for row in evidences if row["route_hint"] == "summary_review"]
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "date": date_key,
        "session": session,
        "generated_at": generated_at,
        "target_count": len(targets),
        "news_count": len(evidences),
        "datasource_status": fetch_result["datasource_status"],
        "targets": targets,
        "manual_review_now": manual_review_now,
        "risk_review": risk_review,
        "summary_review": summary_review,
        "ledger_only_count": len([row for row in evidences if row["route_hint"] == "ledger_only"]),
        "evidences": evidences,
        "runtime_boundary": {
            "read_only": True,
            "auto_trade_eligible": False,
            "uses_old_news_radar": False,
            "gateway_required": True,
        },
    }


def build_focus_news_envelope(
    date_key: str,
    payload: dict[str, Any],
    json_path: Path,
    markdown_path: Path,
    row: dict[str, Any] | None,
    scope: str,
) -> dict[str, Any]:
    ranked = payload["manual_review_now"] + payload["risk_review"] + payload["summary_review"]
    top = row if row is not None else (ranked[0] if ranked else {})
    created_at = dt.datetime.fromisoformat(str(payload["generated_at"]))
    datasource = payload.get("datasource_status", {})
    datasource_failed = isinstance(datasource, dict) and datasource.get("status") == "failed"
    route = str(top.get("route_hint", "datasource_failed" if datasource_failed else "ledger_only"))
    freshness, freshness_age = evidence_freshness(top)
    sample_status = "news_event_detected" if row is not None else "not_applicable"
    action = "manual_review" if route in {"manual_review_now", "risk_review", "datasource_failed"} else "read_only"
    code_part = code6(str(top.get("ts_code", ""))) if top else "market"
    return {
        "schema_version": SCHEMA_VERSION,
        "envelope_id": f"pse_{date_key}_{created_at.strftime('%H%M%S')}_focus_news_{slug(str(payload['session']))}_{slug(scope)}_{code_part}",
        "source_module": "focus_news_context",
        "signal_type": "news_context",
        "trade_date": date_key,
        "created_at": created_at.isoformat(timespec="seconds"),
        "valid_until": (created_at + dt.timedelta(hours=6)).isoformat(timespec="seconds"),
        "ts_code": str(top.get("ts_code", "")),
        "name": str(top.get("name", "")),
        "theme": ",".join(top.get("themes", [])[:3]) if isinstance(top.get("themes"), list) else "",
        "theme_version": f"focus_news_{date_key}",
        "evidence_strength": float(top.get("score", 0.0) or 0.0),
        "data_freshness": freshness,
        "freshness_age_seconds": freshness_age,
        "sample_status": sample_status,
        "recommended_human_action": action,
        "forbidden_actions": list(FROZEN_ACTIONS),
        "evidence_paths": [str(json_path), str(markdown_path)],
        "diagnostic_context": {
            "session": payload["session"],
            "scope": scope,
            "target_count": payload["target_count"],
            "news_count": payload["news_count"],
            "datasource_status": payload.get("datasource_status", {}),
            "manual_review_now_count": len(payload["manual_review_now"]),
            "risk_review_count": len(payload["risk_review"]),
            "summary_review_count": len(payload["summary_review"]),
            "route_hint": route,
            "evidence_id": str(top.get("evidence_id", "")),
            "pub_time": str(top.get("pub_time", "")),
            "pub_time_parse_status": str(top.get("pub_time_parse_status", "")),
            "read_only": True,
        },
        "metadata": {
            "legacy_news_radar_reused": False,
            "old_sentinel_required": False,
            "gateway_boundary": "focused_news_evidence_only",
        },
    }


def evidence_freshness(row: dict[str, Any]) -> tuple[str, int]:
    if not row:
        return "unknown", 0
    raw_age = row.get("pub_age_seconds")
    if not isinstance(raw_age, int):
        return "unknown", 0
    if raw_age <= 24 * 3600:
        return "same_day", raw_age
    return "stale", raw_age


def gateway_rows(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any] | None]]:
    rows = [(row["route_hint"], row) for row in payload["manual_review_now"] + payload["risk_review"]]
    if rows:
        return rows
    datasource = payload.get("datasource_status", {})
    if isinstance(datasource, dict) and datasource.get("status") == "failed":
        return [("datasource_failed", None)]
    if payload["summary_review"]:
        return [("summary", None)]
    return [("ledger", None)]


def push_summary(payload: dict[str, Any], markdown_path: Path) -> bool | None:
    rows = payload["manual_review_now"] + payload["risk_review"] + payload["summary_review"]
    if not rows:
        datasource = payload.get("datasource_status", {})
        if isinstance(datasource, dict) and datasource.get("status") == "failed":
            body = (
                f"关注股消息证据 | {payload['session']} | {payload['date']}\n\n"
                f"数据源异常：{datasource.get('reason', 'unknown')}\n"
                f"请求标的数：{datasource.get('requested_symbols', 0)}\n"
                f"完整报告：{markdown_path}"
            )
            return push_wechat(f"关注股消息源异常 {payload['session']}", body, module=MODULE)
        return None
    lines = [f"关注股消息证据 | {payload['session']} | {payload['date']}", ""]
    for row in rows[:MAX_PUSH_ROWS]:
        label = "立即看" if row["route_hint"] == "manual_review_now" else "风险" if row["route_hint"] == "risk_review" else "汇总"
        lines.append(f"{label}：{row['name']} {row['direction']} {row['score']:.0f}")
        lines.append(f"标题：{row['title'][:80]}")
        if row["matched_keywords"]:
            lines.append(f"命中：{', '.join(row['matched_keywords'][:5])}")
        lines.append("")
    lines.append(f"完整报告：{markdown_path}")
    return push_wechat(f"关注股消息证据 {payload['session']}", "\n".join(lines), module=MODULE)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    date_key = resolve_date_key(str(args.date))
    payload = build_payload(date_key, str(args.session), int(args.max_targets), int(args.limit_per_symbol))
    json_path, markdown_path = output_paths(date_key, str(args.session))
    gateway_path = ""
    gateway_decisions: list[dict[str, Any]] = []
    push_ok: bool | None = None
    if args.write:
        markdown_text = render_markdown(payload)
        if not safe_json_save(str(json_path), payload, atomic=True):
            raise RuntimeError(f"failed to write focus news json: {json_path}")
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(markdown_text, encoding="utf-8")
        if args.gateway:
            for scope, row in gateway_rows(payload):
                envelope = build_focus_news_envelope(date_key, payload, json_path, markdown_path, row, scope)
                decision = evaluate_envelope(envelope)
                decision_path = str(write_decision(decision, date_key))
                gateway_decisions.append({
                    "decision_path": decision_path,
                    "envelope_id": decision["envelope_id"],
                    "ts_code": decision["dedupe_key"].split(":")[2],
                    "computed_level": decision["computed_level"],
                    "fail_closed": decision["fail_closed"],
                    "route": decision["route"],
                    "scope": scope,
                })
            gateway_path = gateway_decisions[0]["decision_path"] if gateway_decisions else ""
            payload["production_gateway_decisions"] = gateway_decisions
            if not safe_json_save(str(json_path), payload, atomic=True):
                raise RuntimeError(f"failed to update focus news json: {json_path}")
        if args.push:
            push_ok = push_summary(payload, markdown_path)
        write_task_status(
            "success" if push_ok is not False else "partial_success",
            "focus news context built",
            json_path=str(json_path),
            markdown_path=str(markdown_path),
            gateway_path=gateway_path,
            gateway_decision_count=len(gateway_decisions),
            target_count=payload["target_count"],
            news_count=payload["news_count"],
            datasource_status=payload.get("datasource_status", {}),
            push_requested=bool(args.push),
            push_ok=push_ok,
        )
        print(json.dumps({
            "json_path": str(json_path),
            "markdown_path": str(markdown_path),
            "gateway_path": gateway_path,
            "gateway_decision_count": len(gateway_decisions),
        }, ensure_ascii=False))
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
