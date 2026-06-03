#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render the read-only TATA Phase 11 manual review board as HTML."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from tata_phase11_manual_review_board import SCHEMA_VERSION as BOARD_SCHEMA_VERSION
from tata_phase11_manual_review_board_acceptance import ACCEPTANCE_PASS
from tata_phase11_manual_review_board_acceptance import SCHEMA_VERSION as BOARD_ACCEPTANCE_SCHEMA_VERSION


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
SCHEMA_VERSION = "tata_phase11_manual_review_board_view_v1"
VIEW_NOTES = [
    "仅用于展示",
    "只读",
    "不接 scheduler",
    "不接真实推送",
    "按 delivery_discovery_class + advisory_label 分组阅读",
]
SECTION_CONFIG = (
    (
        "urgent_review_board_section_rows",
        "紧急复核",
        "优先级最高的人工复核项。",
    ),
    (
        "repair_review_board_section_rows",
        "修复复核",
        "修复/兑现语义与普通观察项严格分离。",
    ),
    (
        "watch_review_board_section_rows",
        "观察复核",
        "常规观察项的人工作业面。",
    ),
    (
        "watch_summary_board_section_rows",
        "观察摘要",
        "只用于摘要归档的观察项，不能混入普通观察行。",
    ),
    (
        "shadow_suppressed_board_section_rows",
        "影子抑制",
        "仅为审计完整性展示，不能进入动作面。",
    ),
)


class Phase11ManualReviewBoardViewError(RuntimeError):
    """Raised when the Phase 11 board view cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if len(value) == 8 and value.isdigit():
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def resolve_base_path(value: Any) -> Path:
    if value:
        return Path(str(value)).resolve()
    return BASE_PATH.resolve()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Phase11ManualReviewBoardViewError(
            f"invalid json: path={path}, line={exc.lineno}, column={exc.colno}"
        ) from exc
    except OSError as exc:
        raise Phase11ManualReviewBoardViewError(f"failed to read json: path={path}") from exc


def relative_path(base_path: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base_path))
    except ValueError:
        return str(path)


def board_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase11_manual_review_board_{trade_date}.json"


def board_acceptance_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase11_manual_review_board_acceptance_{trade_date}.json"


def view_path(base_path: Path, trade_date: str) -> Path:
    return base_path / "track" / "tata_v1" / f"tata_phase11_manual_review_board_view_{trade_date}.html"


def require_existing_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise Phase11ManualReviewBoardViewError(f"required artifact missing: path={path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise Phase11ManualReviewBoardViewError(f"artifact must be object: path={path}")
    return payload


def require_schema(payload: dict[str, Any], expected: str, label: str) -> None:
    actual = str(payload.get("schema_version", ""))
    if actual != expected:
        raise Phase11ManualReviewBoardViewError(
            f"{label} schema mismatch: expected={expected}, actual={actual or 'missing'}"
        )


def require_acceptance_pass(payload: dict[str, Any], label: str) -> None:
    overall = str(payload.get("overall_status", ""))
    day = payload.get("day")
    checks_payload = day.get("checks") if isinstance(day, dict) else None
    checks_ok = isinstance(checks_payload, list) and all(
        isinstance(item, dict) and item.get("passed") is True for item in checks_payload
    )
    if overall != ACCEPTANCE_PASS or not checks_ok:
        raise Phase11ManualReviewBoardViewError(
            f"{label} must be PASS with all checks passed: overall={overall or 'missing'}, checks_all_pass={checks_ok}"
        )


def require_rows(board: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = board.get(key)
    if not isinstance(rows, list):
        raise Phase11ManualReviewBoardViewError(f"{key} missing")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise Phase11ManualReviewBoardViewError(f"{key}[{index}] must be object")
    return rows


def display_item(row: dict[str, Any]) -> str:
    ts_code = str(row.get("ts_code", "")).strip()
    semantic_state = str(row.get("semantic_state", "")).strip()
    source_row_key = str(row.get("source_row_key", "")).strip()
    if ts_code and semantic_state:
        return f"{ts_code} / {semantic_state}"
    if ts_code:
        return ts_code
    return source_row_key


def render_row(row: dict[str, Any]) -> str:
    item = html.escape(display_item(row))
    advisory_label = html.escape(str(row.get("advisory_label", "")))
    priority = html.escape(str(row.get("human_review_priority", "")))
    reason = html.escape(str(row.get("reason", "")))
    source_bucket = html.escape(str(row.get("source_bucket", "")))
    source_row_key = html.escape(str(row.get("source_row_key", "")))
    delivery_class = html.escape(str(row.get("delivery_discovery_class", "")))
    return (
        "<tr>"
        f"<td>{item}</td>"
        f"<td><code>{advisory_label}</code></td>"
        f"<td>{priority}</td>"
        f"<td>{reason}</td>"
        f"<td><code>{delivery_class}</code></td>"
        f"<td>{source_bucket}</td>"
        f"<td><code>{source_row_key}</code></td>"
        "</tr>"
    )


def priority_chip_class(priority: str) -> str:
    if priority == "high":
        return "priority-high"
    if priority == "medium":
        return "priority-medium"
    if priority == "low":
        return "priority-low"
    return "priority-suppressed"


def section_tone_class(key: str) -> str:
    if key == "urgent_review_board_section_rows":
        return "tone-urgent"
    if key == "repair_review_board_section_rows":
        return "tone-repair"
    if key == "watch_review_board_section_rows":
        return "tone-watch"
    if key == "watch_summary_board_section_rows":
        return "tone-summary"
    return "tone-shadow"


def render_list_card(row: dict[str, Any]) -> str:
    item = html.escape(display_item(row))
    advisory_label = html.escape(str(row.get("advisory_label", "")))
    delivery_class = html.escape(str(row.get("delivery_discovery_class", "")))
    reason = html.escape(str(row.get("reason", "")))
    source_bucket = html.escape(str(row.get("source_bucket", "")))
    source_row_key = html.escape(str(row.get("source_row_key", "")))
    priority = str(row.get("human_review_priority", "")).strip()
    semantic_state = str(row.get("semantic_state", "")).strip()
    semantic_html = ""
    if semantic_state:
        semantic_html = f"<span class='mini-meta'>{html.escape(semantic_state)}</span>"
    return (
        "<article class='row-card'>"
        "<div class='row-card-top'>"
        f"<div><div class='row-title'>{item}</div><div class='row-subline'>{semantic_html}<span class='mini-meta'>{source_bucket}</span></div></div>"
        f"<span class='priority-chip {priority_chip_class(priority)}'>{html.escape(priority or 'unknown')}</span>"
        "</div>"
        f"<div class='chip-row'><span class='data-chip'>{advisory_label}</span><span class='data-chip'>{delivery_class}</span></div>"
        f"<div class='row-reason'>{reason}</div>"
        f"<div class='row-key'><code>{source_row_key}</code></div>"
        "</article>"
    )


def render_urgent_strip(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "<div class='queue-empty'>No urgent rows.</div>"
    items = "".join(render_list_card(row) for row in rows)
    return f"<div class='urgent-queue'>{items}</div>"


def render_section_body(section_key: str, rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "<div class='empty'>当前没有条目。</div>"
    if section_key in {
        "urgent_review_board_section_rows",
        "repair_review_board_section_rows",
        "watch_summary_board_section_rows",
    }:
        return "<div class='card-list'>" + "".join(render_list_card(row) for row in rows) + "</div>"
    return (
        "<table><thead><tr>"
        "<th>Item</th><th>Label</th><th>Priority</th><th>Reason</th><th>Discovery Class</th><th>Bucket</th><th>Source Row</th>"
        "</tr></thead><tbody>"
        + "".join(render_row(row) for row in rows)
        + "</tbody></table>"
    )


def build_view(base_path: Path, trade_date: str) -> dict[str, Any]:
    board_json_path = board_path(base_path, trade_date)
    acceptance_json_path = board_acceptance_path(base_path, trade_date)
    board = require_existing_json(board_json_path)
    acceptance = require_existing_json(acceptance_json_path)
    require_schema(board, BOARD_SCHEMA_VERSION, "phase11 board")
    require_schema(acceptance, BOARD_ACCEPTANCE_SCHEMA_VERSION, "phase11 acceptance")
    require_acceptance_pass(acceptance, "phase11 acceptance")

    summary = board.get("summary")
    if not isinstance(summary, dict):
        raise Phase11ManualReviewBoardViewError("board summary missing")

    sections: list[dict[str, Any]] = []
    for key, title, subtitle in SECTION_CONFIG:
        rows = require_rows(board, key)
        sections.append(
            {
                "key": key,
                "title": title,
                "subtitle": subtitle,
                "count": len(rows),
                "rows": rows,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "date": trade_date,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "notes": VIEW_NOTES,
        "input_contract": {
            "phase11_manual_review_board_path": relative_path(base_path, board_json_path),
            "phase11_manual_review_board_acceptance_path": relative_path(base_path, acceptance_json_path),
        },
        "summary": {
            "urgent_review_board_section_count": summary.get("urgent_review_board_section_count"),
            "repair_review_board_section_count": summary.get("repair_review_board_section_count"),
            "watch_review_board_section_count": summary.get("watch_review_board_section_count"),
            "watch_summary_board_section_count": summary.get("watch_summary_board_section_count"),
            "shadow_suppressed_board_section_count": summary.get("shadow_suppressed_board_section_count"),
            "total_board_rows": summary.get("total_board_rows"),
        },
        "sections": sections,
    }


def render_html_document(view: dict[str, Any]) -> str:
    summary = view["summary"]
    cards = (
        ("紧急", summary["urgent_review_board_section_count"]),
        ("修复", summary["repair_review_board_section_count"]),
        ("观察", summary["watch_review_board_section_count"]),
        ("摘要", summary["watch_summary_board_section_count"]),
        ("影子", summary["shadow_suppressed_board_section_count"]),
        ("总计", summary["total_board_rows"]),
    )
    card_html = "".join(
        f"<div class='card'><div class='card-label'>{html.escape(str(label))}</div><div class='card-value'>{html.escape(str(value))}</div></div>"
        for label, value in cards
    )

    section_html_parts: list[str] = []
    for section in view["sections"]:
        rows = section["rows"]
        body = render_section_body(str(section["key"]), rows)
        section_html_parts.append(
            f"<section class='panel {section_tone_class(str(section['key']))}'>"
            f"<div class='panel-head'><h2>{html.escape(str(section['title']))}</h2><span class='count'>{html.escape(str(section['count']))}</span></div>"
            f"<p class='panel-subtitle'>{html.escape(str(section['subtitle']))}</p>"
            f"{body}"
            "</section>"
        )

    notes_html = "".join(f"<li>{html.escape(str(note))}</li>" for note in view["notes"])
    source_html = "".join(
        f"<li><code>{html.escape(str(key))}</code>: {html.escape(str(value))}</li>"
        for key, value in view["input_contract"].items()
    )
    urgent_rows = next(
        section["rows"]
        for section in view["sections"]
        if section["key"] == "urgent_review_board_section_rows"
    )
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>TATA 人工复核看板 {html.escape(str(view['date']))}</title>"
        "<style>"
        "body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#08111f;color:#e5e7eb;}"
        ".shell{max-width:1500px;margin:0 auto;padding:32px 24px 56px;}"
        ".hero{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-end;justify-content:space-between;margin-bottom:18px;}"
        ".hero h1{margin:0;font-size:34px;font-weight:750;}"
        ".meta{color:#94a3b8;font-size:14px;line-height:1.6;}"
        ".hero-kicker{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:#60a5fa;margin-bottom:8px;}"
        ".hero-badges{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;}"
        ".hero-badge{font-size:12px;color:#cbd5e1;background:#0f172a;border:1px solid #243041;border-radius:999px;padding:6px 10px;}"
        ".banner{background:#0f172a;border:1px solid #243041;border-radius:8px;padding:16px 18px;margin-bottom:18px;}"
        ".banner p{margin:0 0 10px 0;color:#cbd5e1;}"
        ".banner ul{margin:0;padding-left:18px;color:#94a3b8;}"
        ".cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:18px;}"
        ".card{background:#111827;border:1px solid #243041;border-radius:8px;padding:14px 16px;}"
        ".card-label{font-size:12px;color:#94a3b8;text-transform:uppercase;letter-spacing:.04em;}"
        ".card-value{margin-top:6px;font-size:28px;font-weight:700;color:#f8fafc;}"
        ".feature-strip{display:grid;grid-template-columns:minmax(0,2fr) minmax(320px,1fr);gap:16px;margin-bottom:18px;}"
        ".focus-panel,.sidebar-panel,.panel,.sources{background:#0f172a;border:1px solid #243041;border-radius:8px;}"
        ".focus-panel{padding:18px;}"
        ".focus-panel h2,.sidebar-panel h2,.sources h2{margin:0 0 12px 0;font-size:20px;font-weight:700;}"
        ".focus-panel p,.sidebar-panel p{margin:0 0 14px 0;color:#94a3b8;font-size:14px;}"
        ".sidebar-panel{padding:18px;}"
        ".queue-empty,.empty{border:1px dashed #334155;border-radius:8px;padding:18px;color:#94a3b8;}"
        ".urgent-queue,.card-list{display:grid;gap:10px;}"
        ".row-card{background:#0b1324;border:1px solid #1f2937;border-radius:8px;padding:14px;}"
        ".row-card-top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;}"
        ".row-title{font-size:16px;font-weight:650;color:#f8fafc;word-break:break-word;}"
        ".row-subline{display:flex;flex-wrap:wrap;gap:8px;margin-top:6px;}"
        ".mini-meta{font-size:12px;color:#94a3b8;background:#111827;border-radius:999px;padding:3px 8px;}"
        ".chip-row{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;}"
        ".data-chip{font-size:12px;color:#dbeafe;background:#172554;border-radius:999px;padding:4px 8px;}"
        ".priority-chip{font-size:12px;font-weight:650;border-radius:999px;padding:5px 10px;white-space:nowrap;}"
        ".priority-high{background:#3f1217;color:#fecaca;border:1px solid #7f1d1d;}"
        ".priority-medium{background:#3a2602;color:#fde68a;border:1px solid #92400e;}"
        ".priority-low{background:#082f49;color:#bae6fd;border:1px solid #0c4a6e;}"
        ".priority-suppressed{background:#1f2937;color:#cbd5e1;border:1px solid #334155;}"
        ".row-reason{margin-top:10px;color:#cbd5e1;font-size:14px;line-height:1.5;}"
        ".row-key{margin-top:10px;}"
        ".sidebar-list{margin:0;padding-left:18px;color:#94a3b8;}"
        ".sidebar-list li{margin:8px 0;}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px;}"
        ".panel{padding:18px;overflow:hidden;}"
        ".panel-head{display:flex;align-items:center;justify-content:space-between;gap:12px;}"
        ".panel-head h2{margin:0;font-size:20px;font-weight:650;}"
        ".count{font-size:13px;color:#93c5fd;background:#172554;padding:4px 8px;border-radius:999px;}"
        ".panel-subtitle{margin:8px 0 14px;color:#94a3b8;font-size:14px;}"
        ".tone-urgent{box-shadow:inset 0 0 0 1px rgba(239,68,68,.18);}"
        ".tone-repair{box-shadow:inset 0 0 0 1px rgba(245,158,11,.18);}"
        ".tone-watch{box-shadow:inset 0 0 0 1px rgba(59,130,246,.18);}"
        ".tone-summary{box-shadow:inset 0 0 0 1px rgba(14,165,233,.18);}"
        ".tone-shadow{box-shadow:inset 0 0 0 1px rgba(148,163,184,.15);}"
        "table{width:100%;border-collapse:collapse;font-size:13px;}"
        "th,td{text-align:left;padding:10px 8px;border-top:1px solid #1f2937;vertical-align:top;}"
        "th{color:#93c5fd;font-weight:600;border-top:none;padding-top:0;}"
        "code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:#cbd5e1;word-break:break-all;}"
        ".sources{margin-top:24px;padding:16px 18px;}"
        ".sources ul{margin:0;padding-left:18px;color:#94a3b8;}"
        "@media (max-width: 980px){.feature-strip{grid-template-columns:1fr}.grid{grid-template-columns:1fr}}"
        "@media (max-width: 700px){.shell{padding:20px 14px 32px}.hero h1{font-size:26px}.row-card-top{flex-direction:column;align-items:flex-start}}"
        "</style></head><body><div class='shell'>"
        "<div class='hero'>"
        f"<div><div class='hero-kicker'>Phase 11 只读消费面</div><h1>TATA 人工复核看板</h1><div class='meta'>日期 {html.escape(str(view['date']))} · Schema {html.escape(str(view['schema_version']))} · 生成时间 {html.escape(str(view['generated_at']))}</div><div class='hero-badges'><span class='hero-badge'>仅展示</span><span class='hero-badge'>不接 Scheduler</span><span class='hero-badge'>不绑定推送</span><span class='hero-badge'>真实语义 = class + label</span></div></div>"
        "</div>"
        "<div class='banner'>"
        "<p>这个看板只用于展示。分区名称只是阅读范围，真实语义仍以 <code>delivery_discovery_class</code> 和 <code>advisory_label</code> 这组字段为准。</p>"
        f"<ul>{notes_html}</ul>"
        "</div>"
        f"<div class='cards'>{card_html}</div>"
        "<div class='feature-strip'>"
        "<section class='focus-panel'>"
        "<h2>紧急队列</h2>"
        "<p>最高优先级的条目单独前置，避免整页看起来像原始产物堆叠。</p>"
        f"{render_urgent_strip(urgent_rows)}"
        "</section>"
        "<aside class='sidebar-panel'>"
        "<h2>看板规则</h2>"
        "<p>这里是展示分组，不是新的交易语义。</p>"
        "<ul class='sidebar-list'>"
        "<li>紧急与修复必须和普通观察分开。</li>"
        "<li>观察摘要必须和常规观察复核分开。</li>"
        "<li>影子线只为审计完整性可见。</li>"
        "<li>所有条目都保持只读，不绑定交付。</li>"
        "</ul>"
        "</aside>"
        "</div>"
        f"<div class='grid'>{''.join(section_html_parts)}</div>"
        "<div class='sources'><h2>输入来源</h2>"
        f"<ul>{source_html}</ul>"
        "</div></div></body></html>"
    )


def write_output(base_path: Path, trade_date: str, html_text: str) -> Path:
    output = view_path(base_path, trade_date)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html_text, encoding="utf-8")
    return output


def build_command(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="构建 TATA Phase 11 人工复核看板 HTML 视图。")
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(list(argv))

    trade_date = normalize_date(args.date)
    base_path = resolve_base_path(args.base_path)
    view = build_view(base_path, trade_date)
    html_text = render_html_document(view)
    payload: dict[str, Any] = {"view": view}
    if args.write:
        output = write_output(base_path, trade_date, html_text)
        payload["html"] = str(output)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = tuple(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit("usage: tata_phase11_manual_review_board_view.py build --date YYYYMMDD [--write]")
    command = argv[0]
    if command == "build":
        return build_command(argv[1:])
    raise SystemExit(f"unknown command: {command}")


if __name__ == "__main__":
    raise SystemExit(main())
