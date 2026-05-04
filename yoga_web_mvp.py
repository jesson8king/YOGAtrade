#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA V32 Web MVP

Run:
  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
  python3 yoga_web_mvp.py
Open:
  http://127.0.0.1:8787
"""

from __future__ import annotations

import glob
import json
import os
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs"
WEB_PATH = BASE_PATH / "web"
HOST = "127.0.0.1"
PORT = 8787
PID_FILE = BASE_PATH / ".web_mvp.pid"

app = FastAPI(title="YOGA V32 Web MVP", version="0.1.0")
app.mount("/assets", StaticFiles(directory=str(WEB_PATH)), name="assets")

TASKS: dict[str, dict[str, Any]] = {}

ALLOWED_TASKS: dict[str, list[str]] = {
    "pipeline": ["python3", "stock_pipeline.py"],
    "backtest": ["python3", "yoga_backtest_hub.py"],
    "train_prefilter": ["python3", "yoga_prefilter_lgbm.py", "train"],
    "brain_evening": ["python3", "yoga_brain_v3.py", "evening", "--force"],
}

PROBE_TASKS: dict[str, list[str]] = {
    "kpl_engine": ["python3", "kpl_engine.py", "status"],
    "prefilter": ["python3", "yoga_prefilter_lgbm.py", "status"],
    "ai_gate": ["python3", "yoga_ai_gate.py", "budget"],
    "deduplicator": ["python3", "yoga_signal_deduplicator.py", "status"],
}

MODULE_SPECS: list[dict[str, Any]] = [
    {
        "id": "kpl_engine",
        "name": "KPL 数据引擎",
        "layer": "L-Alpha",
        "group": "数据底座",
        "pattern": "kpl_probe_state.json",
        "base": "track",
        "fresh_sec": 900,
        "warn_sec": 3600,
        "expected_cycle": "盘中分钟级",
        "description": "KPL 实时探针与情绪快照",
    },
    {
        "id": "stock_pipeline",
        "name": "stock_pipeline",
        "layer": "L0/L1",
        "group": "召回与粗筛",
        "pattern": "pipeline_report_*.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "日内多次/夜间主跑",
        "description": "多源召回与候选流转主入口",
    },
    {
        "id": "prefilter_lgbm",
        "name": "yoga_prefilter_lgbm",
        "layer": "L1",
        "group": "召回与粗筛",
        "pattern": "prefilter_model/*",
        "base": "track",
        "fresh_sec": 259200,
        "warn_sec": 1209600,
        "expected_cycle": "周级训练",
        "description": "L1 机器学习粗筛模型",
    },
    {
        "id": "microstructure",
        "name": "yoga_microstructure_factors",
        "layer": "L2",
        "group": "因子层",
        "pattern": "confluence_today.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "交易日更新",
        "description": "LUPM/TAR/FCR/SPI 因子融合",
    },
    {
        "id": "l2_divergence",
        "name": "yoga_l2_divergence",
        "layer": "L2",
        "group": "因子层",
        "pattern": "confluence_*.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "交易日更新",
        "description": "L2 资金背离识别与 VPIN/WTS 风险",
    },
    {
        "id": "auction_veto",
        "name": "yoga_auction_veto",
        "layer": "L2",
        "group": "因子层",
        "pattern": "auction_veto_*.json",
        "base": "track",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "盘前 9:25",
        "description": "竞价质量与一票否决",
    },
    {
        "id": "ai_gate",
        "name": "yoga_ai_gate",
        "layer": "L3",
        "group": "AI 决策",
        "pattern": "ai_gate_budget.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "按请求实时更新",
        "description": "预算闸门与 AUTO_PASS/AUTO_REJECT",
    },
    {
        "id": "signal_dedup",
        "name": "yoga_signal_deduplicator",
        "layer": "L3",
        "group": "AI 决策",
        "pattern": "signal_tracking_*.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "交易日更新",
        "description": "同标的相似信号去重",
    },
    {
        "id": "brain_v3",
        "name": "yoga_brain_v3",
        "layer": "L3",
        "group": "AI 决策",
        "pattern": "pick_*.json",
        "base": "track",
        "fresh_sec": 43200,
        "warn_sec": 172800,
        "expected_cycle": "日内/盘后生成",
        "description": "深度推演与买入/观察决策",
    },
    {
        "id": "opus_brain",
        "name": "yoga_opus_brain",
        "layer": "L3",
        "group": "AI 决策",
        "pattern": "brain_evening_*_opus.json",
        "base": "track",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "盘后终审",
        "description": "晚间终审与结论收敛",
    },
    {
        "id": "truth_recorder",
        "name": "yoga_truth_recorder",
        "layer": "反馈层",
        "group": "反馈进化",
        "pattern": "signal_tracking_*.json",
        "base": "track",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "盘后回填",
        "description": "真值样本写回与误伤统计",
    },
    {
        "id": "training_compiler",
        "name": "yoga_training_compiler",
        "layer": "反馈层",
        "group": "反馈进化",
        "pattern": "ai_accuracy_profile.json",
        "base": "track",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "日更/周更",
        "description": "训练样本编译与质量评估",
    },
    {
        "id": "backtest_hub",
        "name": "yoga_backtest_hub",
        "layer": "反馈层",
        "group": "反馈进化",
        "pattern": "backtest_hub.json",
        "base": "track",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "盘后",
        "description": "策略与决策效果回测",
    },
    {
        "id": "scheduler",
        "name": "yoga_scheduler",
        "layer": "运维",
        "group": "运维防御",
        "pattern": "scheduler.log",
        "base": "logs",
        "fresh_sec": 1800,
        "warn_sec": 7200,
        "expected_cycle": "持续写入",
        "description": "全天任务调度中枢",
    },
    {
        "id": "watchdog",
        "name": "jaeger_watchdog/live_sentry",
        "layer": "运维",
        "group": "运维防御",
        "pattern": "sentinel_service.log",
        "base": "logs",
        "fresh_sec": 1800,
        "warn_sec": 7200,
        "expected_cycle": "持续写入",
        "description": "盘中巡检与自修复看门狗",
    },
    {
        "id": "relay",
        "name": "relay_server",
        "layer": "运维",
        "group": "运维防御",
        "pattern": "relay_server.log",
        "base": "logs",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "按需写入",
        "description": "本地 Relay 通道与缓存回退",
    },
    {
        "id": "telegram_push",
        "name": "telegram_push",
        "layer": "运维",
        "group": "运维防御",
        "pattern": "telegram_push.log",
        "base": "logs",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "信号触发时",
        "description": "推送链路和告警下发",
    },
    {
        "id": "datasource_doctor",
        "name": "jaeger_datasource_doctor",
        "layer": "运维",
        "group": "运维防御",
        "pattern": "datasource_report_*.json",
        "base": "logs",
        "fresh_sec": 86400,
        "warn_sec": 259200,
        "expected_cycle": "每日巡检",
        "description": "多数据源健康报告",
    },
]

SCHEDULE_TIMELINE: dict[str, list[dict[str, str]]] = {
    "premarket": [
        {"time": "07:50", "task": "隔夜新闻采集"},
        {"time": "08:20", "task": "盘前情报编译"},
        {"time": "08:35", "task": "系统巡检"},
        {"time": "09:15", "task": "KPL 竞价预热"},
        {"time": "09:25", "task": "竞价扫描"},
        {"time": "09:27", "task": "AI 早盘决策"},
    ],
    "intraday": [
        {"time": "10:00", "task": "龙头扫描 + 盘中监控"},
        {"time": "10:02", "task": "共振检测"},
        {"time": "10:04", "task": "看门狗巡检"},
        {"time": "10:30", "task": "龙头扫描"},
        {"time": "11:00", "task": "龙头扫描 + 盘中监控"},
        {"time": "11:02", "task": "共振检测"},
        {"time": "11:04", "task": "看门狗巡检"},
        {"time": "11:25", "task": "盘中快讯雷达"},
        {"time": "13:15", "task": "龙头扫描"},
        {"time": "13:30", "task": "盘中监控"},
        {"time": "13:32", "task": "共振检测"},
        {"time": "13:34", "task": "看门狗巡检"},
        {"time": "13:45", "task": "龙头扫描"},
        {"time": "14:15", "task": "龙头扫描"},
        {"time": "14:30", "task": "盘中监控"},
        {"time": "14:32", "task": "共振检测"},
        {"time": "14:34", "task": "看门狗巡检"},
        {"time": "14:45", "task": "龙头扫描"},
    ],
    "postmarket": [
        {"time": "17:00", "task": "盘后数据刷新"},
        {"time": "17:18", "task": "叙事选股挖掘"},
        {"time": "17:23", "task": "信号验证写回"},
        {"time": "19:10", "task": "叙事推演"},
        {"time": "19:20", "task": "资金合力检测"},
        {"time": "19:30", "task": "信号追踪"},
        {"time": "23:10", "task": "选股管线"},
        {"time": "23:25", "task": "Opus 终审"},
        {"time": "23:30", "task": "晚间 AI 决策"},
    ],
}


class TaskRequest(BaseModel):
    task: str


class TaskPackRequest(BaseModel):
    tasks: list[str] = ["pipeline", "brain_evening", "backtest"]


class ReviewAddRequest(BaseModel):
    review_type: str
    ts_code: str
    name: str = "-"
    action: str = "-"
    strategy_source: str = "-"
    tracking_status: str = "-"
    tracking_note: str = ""
    max_gain_t1_t2_pct: float = 0.0
    mae_t1_t2_pct: float = 0.0


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def latest_file(pattern: str) -> Path | None:
    files = glob.glob(str(TRACK_PATH / pattern))
    if not files:
        return None
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return Path(files[0])


def latest_file_in(base_dir: Path, pattern: str) -> Path | None:
    files = glob.glob(str(base_dir / pattern))
    if not files:
        return None
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return Path(files[0])


def read_latest_json(pattern: str, default: Any) -> Any:
    fp = latest_file(pattern)
    if not fp:
        return default
    return read_json(fp, default)


def _extract_candidates(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        for key in ("candidates", "top_picks", "confluence", "picks"):
            if isinstance(obj.get(key), list):
                return obj[key]
    return []


def _l0_candidates() -> list[dict[str, Any]]:
    sources = [
        ("trend_rider_*.json", "S1"),
        ("hunter_candidates_*.json", "S6"),
        ("catalyst_hunter_*.json", "S7"),
        ("logic_picks_*.json", "NR"),
        ("global_linkage_*.json", "GLOBAL"),
    ]
    merged: dict[str, dict[str, Any]] = {}
    for pattern, source in sources:
        data = read_latest_json(pattern, {})
        for item in _extract_candidates(data):
            code = item.get("ts_code") or item.get("code")
            if not code:
                continue
            if code not in merged:
                merged[code] = {
                    "ts_code": code,
                    "name": item.get("name", "-"),
                    "sources": [source],
                    "score": item.get("trend_score") or item.get("score") or item.get("inst_score") or 0,
                }
            elif source not in merged[code]["sources"]:
                merged[code]["sources"].append(source)
    return list(merged.values())


def _l1_candidates() -> list[dict[str, Any]]:
    report = read_latest_json("pipeline_report_*.json", {})
    out = []
    for item in _extract_candidates(report):
        code = item.get("ts_code") or item.get("code")
        if not code:
            continue
        out.append(
            {
                "ts_code": code if "." in str(code) else f"{code}.NA",
                "name": item.get("name", "-"),
                "score": item.get("inst_score", 0),
            }
        )
    return out


def _l2_candidates() -> list[dict[str, Any]]:
    data = read_latest_json("confluence_*.json", {})
    if not data:
        data = read_json(TRACK_PATH / "confluence_today.json", {})
    out = []
    for item in _extract_candidates(data):
        out.append(
            {
                "ts_code": item.get("ts_code", "-"),
                "name": item.get("name", "-"),
                "confidence": item.get("confidence", 0),
                "score": item.get("confluence_score", 0),
            }
        )
    return out


def _l3_candidates() -> list[dict[str, Any]]:
    pick = read_latest_json("pick_*.json", {})
    picks = (((pick.get("decision") or {}).get("picks")) or [])
    out = []
    for item in picks:
        out.append(
            {
                "ts_code": item.get("ts_code") or item.get("code") or "-",
                "name": item.get("name", "-"),
                "action": item.get("action", "WATCH"),
                "confidence": item.get("confidence", 0),
                "reason": item.get("reason", ""),
            }
        )
    return out


def _rollback_enabled() -> bool:
    stock_pipeline = BASE_PATH / "stock_pipeline.py"
    if not stock_pipeline.exists():
        return False
    try:
        txt = stock_pipeline.read_text(encoding="utf-8")
    except Exception:
        return False
    m = re.search(r"V32_P1_OK\s*=\s*(True|False)", txt)
    return bool(m and m.group(1) == "False")


def _budget_status() -> dict[str, Any]:
    gate = read_json(TRACK_PATH / "ai_gate_status.json", {})
    if gate:
        used = gate.get("used") or gate.get("used_by_model") or {}
        if isinstance(used, dict) and "used_today" not in gate:
            gate["used_today"] = sum(int(v or 0) for v in used.values())
        return gate
    budget = read_json(TRACK_PATH / "ai_gate_budget.json", {})
    if budget:
        used = budget.get("used", {})
        return {
            "used_today": sum(int(v or 0) for v in used.values()) if isinstance(used, dict) else 0,
            "limit": 8,
            "used_by_model": used if isinstance(used, dict) else {},
            "blocked": budget.get("blocked", 0),
            "date": budget.get("date", ""),
            "started_at": budget.get("started_at", ""),
            "fallback_source": "ai_gate_budget.json",
        }
    pb = read_json(TRACK_PATH / ".push_budget_state.json", {})
    return {
        "used_today": pb.get("high_count", 0),
        "limit": 8,
        "fallback_source": ".push_budget_state.json",
    }


def _latest_pick() -> dict[str, Any]:
    return read_latest_json("pick_*.json", {})


def _to_float(v: Any, default: float = 9999.0) -> float:
    try:
        return float(v)
    except Exception:
        return default


def _observation_metrics() -> dict[str, Any]:
    tracking = read_latest_json("signal_tracking_*.json", {})
    signals = tracking.get("signals", [])
    false_high = []
    missed = []
    for s in signals:
        status = (s.get("tracking_status") or "").upper()
        note = s.get("tracking_note", "")
        item = {
            "ts_code": s.get("ts_code", "-"),
            "name": s.get("name", "-"),
            "action": s.get("action", "-"),
            "strategy_source": s.get("strategy_source", "-"),
            "tracking_status": status,
            "tracking_note": note,
            "max_gain_t1_t2_pct": ((s.get("tracking") or {}).get("max_gain_t1_t2_pct", 0)),
            "mae_t1_t2_pct": ((s.get("tracking") or {}).get("mae_t1_t2_pct", 0)),
        }
        if status in {"FALSIFIED", "WEAKENED"}:
            false_high.append(item)
        if status in {"WRONG_REJECT", "MISSED_OPPORTUNITY"}:
            missed.append(item)
    false_high = sorted(false_high, key=lambda x: _to_float(x["mae_t1_t2_pct"], 0))
    missed = sorted(missed, key=lambda x: _to_float(x["max_gain_t1_t2_pct"], 0), reverse=True)
    return {
        "total_signals": tracking.get("total_signals", 0),
        "buy_accuracy": ((tracking.get("calibration") or {}).get("buy_accuracy", 0)),
        "false_high_signals": false_high[:10],
        "missed_opportunities": missed[:10],
    }


def _review_queue_path() -> Path:
    return TRACK_PATH / "review_queue.json"


def _load_review_queue() -> dict[str, Any]:
    return read_json(_review_queue_path(), {"updated_at": "-", "items": []})


def _human_age(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{int(seconds)}秒"
    if seconds < 3600:
        return f"{int(seconds // 60)}分钟"
    if seconds < 86400:
        return f"{int(seconds // 3600)}小时"
    return f"{int(seconds // 86400)}天"


def _file_meta(path: Path | None) -> dict[str, Any]:
    if not path:
        return {
            "exists": False,
            "file": "-",
            "updated_at": "-",
            "age_seconds": None,
            "age_human": "-",
            "size_kb": 0.0,
        }
    try:
        stat = path.stat()
        age_seconds = max(0.0, time.time() - stat.st_mtime)
        return {
            "exists": True,
            "file": str(path.relative_to(BASE_PATH)),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
            "age_seconds": age_seconds,
            "age_human": _human_age(age_seconds),
            "size_kb": round(stat.st_size / 1024.0, 2),
        }
    except Exception:
        return {
            "exists": False,
            "file": str(path),
            "updated_at": "-",
            "age_seconds": None,
            "age_human": "-",
            "size_kb": 0.0,
        }


def _status_by_age(age_seconds: float | None, fresh_sec: int, warn_sec: int) -> str:
    if age_seconds is None:
        return "MISSING"
    if age_seconds <= fresh_sec:
        return "OK"
    if age_seconds <= warn_sec:
        return "WARN"
    return "STALE"


def _module_metrics() -> dict[str, str]:
    l1 = _l1_candidates()
    l2 = _l2_candidates()
    l3 = _l3_candidates()
    track = read_latest_json("signal_tracking_*.json", {})
    budget = _budget_status()
    samples = len(glob.glob(str(BASE_PATH / "training_data" / "ml_samples" / "*.jsonl")))
    used_by_model = budget.get("used_by_model") if isinstance(budget.get("used_by_model"), dict) else {}
    used_lines = ", ".join([f"{k}:{v}" for k, v in used_by_model.items()]) if used_by_model else "-"
    return {
        "stock_pipeline": f"L1候选 {len(l1)}",
        "microstructure": f"L2候选 {len(l2)}",
        "l2_divergence": f"L2候选 {len(l2)}",
        "prefilter_lgbm": f"样本 {samples}",
        "ai_gate": f"今日预算 {budget.get('used_today', 0)}/{budget.get('limit', '-')}",
        "signal_dedup": f"追踪样本 {track.get('total_signals', 0)}",
        "brain_v3": f"L3决策 {len(l3)}",
        "truth_recorder": f"BUY准确率 {((track.get('calibration') or {}).get('buy_accuracy', 0))}%",
        "training_compiler": f"训练样本 {samples}",
        "backtest_hub": f"胜率 {((read_json(TRACK_PATH / 'backtest_hub.json', {}).get('brain_performance') or {}).get('win_rate', 0))}%",
        "kpl_engine": "实时探针",
        "scheduler": "调度日志",
        "watchdog": "哨兵日志",
        "relay": "Relay 日志",
        "telegram_push": "推送日志",
        "datasource_doctor": "巡检报告",
        "auction_veto": "竞价否决",
        "opus_brain": "盘后终审",
        "kpl_probe": "KPL 探针",
        "ai_gate_models": used_lines,
    }


def _collect_modules() -> dict[str, Any]:
    metrics = _module_metrics()
    modules = []
    for spec in MODULE_SPECS:
        base_dir = TRACK_PATH if spec.get("base") == "track" else LOG_PATH
        fp = latest_file_in(base_dir, spec["pattern"])
        meta = _file_meta(fp)
        status = _status_by_age(meta.get("age_seconds"), int(spec["fresh_sec"]), int(spec["warn_sec"]))
        reason = (
            "未检测到证据文件"
            if status == "MISSING"
            else f"最近更新 {meta.get('age_human', '-')}"
        )
        modules.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "group": spec["group"],
                "layer": spec["layer"],
                "status": status,
                "reason": reason,
                "expected_cycle": spec["expected_cycle"],
                "description": spec["description"],
                "evidence_file": meta.get("file", "-"),
                "updated_at": meta.get("updated_at", "-"),
                "age_human": meta.get("age_human", "-"),
                "age_seconds": meta.get("age_seconds"),
                "size_kb": meta.get("size_kb", 0.0),
                "metric": metrics.get(spec["id"], "-"),
            }
        )
    summary = {
        "total": len(modules),
        "ok": sum(1 for m in modules if m["status"] == "OK"),
        "warn": sum(1 for m in modules if m["status"] == "WARN"),
        "stale": sum(1 for m in modules if m["status"] == "STALE"),
        "missing": sum(1 for m in modules if m["status"] == "MISSING"),
    }
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": summary,
        "modules": modules,
    }


def _extract_json_objects(text: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    objs: list[dict[str, Any]] = []
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text[idx:])
        except Exception:
            continue
        if isinstance(obj, dict):
            objs.append(obj)
    return objs


def _pick_probe_payload(probe_id: str, objs: list[dict[str, Any]]) -> dict[str, Any]:
    if not objs:
        return {}
    key_map = {
        "kpl_engine": "socket_status",
        "prefilter": "ready",
        "ai_gate": "used",
        "deduplicator": "encoder_mode",
    }
    target = key_map.get(probe_id)
    if target:
        for obj in objs:
            if target in obj:
                return obj
    return objs[-1]


def _probe_status(probe_id: str, payload: dict[str, Any] | None, rc: int) -> tuple[str, str]:
    if rc != 0:
        return "ERROR", "命令执行失败"
    if payload is None:
        return "WARN", "未解析出结构化状态"
    if probe_id == "kpl_engine":
        connected = (((payload.get("socket_status") or {}).get("connected")))
        return ("OK", "Socket 已连接") if connected else ("WARN", "Socket 未连接（HTTP兜底可用）")
    if probe_id == "prefilter":
        if payload.get("ready"):
            return "OK", "LGBM 已就绪"
        if payload.get("xgb_fallback_available"):
            return "WARN", "LGBM未就绪，XGB/中性分旁路"
        return "WARN", "模型未就绪"
    if probe_id == "ai_gate":
        blocked = int(payload.get("blocked", 0))
        return ("WARN", f"今日阻断 {blocked}") if blocked > 0 else ("OK", "预算闸门正常")
    if probe_id == "deduplicator":
        mode = payload.get("encoder_mode", "")
        if mode == "keyword_fallback":
            return "WARN", "语义编码器降级关键词模式"
        return "OK", f"去重模式 {mode or '-'}"
    return "OK", "状态正常"


def _run_probe(probe_id: str) -> dict[str, Any]:
    cmd = PROBE_TASKS[probe_id]
    started_at = time.time()
    try:
        res = subprocess.run(
            cmd,
            cwd=str(BASE_PATH),
            capture_output=True,
            text=True,
            timeout=18,
            check=False,
        )
        raw = "\n".join([res.stdout or "", res.stderr or ""]).strip()
        objs = _extract_json_objects(raw)
        payload = _pick_probe_payload(probe_id, objs)
        status, note = _probe_status(probe_id, payload or None, res.returncode)
        return {
            "id": probe_id,
            "status": status,
            "note": note,
            "return_code": res.returncode,
            "duration_ms": int((time.time() - started_at) * 1000),
            "payload": payload or {},
            "output_tail": "\n".join(raw.splitlines()[-12:]),
        }
    except subprocess.TimeoutExpired:
        return {
            "id": probe_id,
            "status": "ERROR",
            "note": "探针超时",
            "return_code": -1,
            "duration_ms": int((time.time() - started_at) * 1000),
            "payload": {},
            "output_tail": "",
        }


def _recent_files(base_dir: Path, pattern: str, limit: int = 8) -> list[dict[str, Any]]:
    files = glob.glob(str(base_dir / pattern))
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    out = []
    for fp in files[:limit]:
        p = Path(fp)
        try:
            stat = p.stat()
            out.append(
                {
                    "file": str(p.relative_to(BASE_PATH)),
                    "updated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                    "age_human": _human_age(max(0.0, time.time() - stat.st_mtime)),
                    "size_kb": round(stat.st_size / 1024.0, 2),
                }
            )
        except Exception:
            continue
    return out


def _refresh_task_status(task: dict[str, Any]) -> None:
    if task.get("status") != "running":
        return
    try:
        os.kill(int(task["pid"]), 0)
    except OSError:
        task["status"] = "finished"
        task["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def _running_task_by_name(task_name: str) -> dict[str, Any] | None:
    for task in TASKS.values():
        _refresh_task_status(task)
        if task.get("task") == task_name and task.get("status") == "running":
            return task
    return None


def _start_task(task_name: str) -> dict[str, Any]:
    if task_name not in ALLOWED_TASKS:
        raise HTTPException(status_code=400, detail=f"Unsupported task: {task_name}")

    running = _running_task_by_name(task_name)
    if running:
        return {
            "ok": True,
            "started": False,
            "reason": "already_running",
            "task_id": running.get("id"),
            "pid": running.get("pid"),
            "task": task_name,
        }

    task_id = f"{task_name}-{int(time.time())}"
    cmd = ALLOWED_TASKS[task_name]
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_PATH),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    TASKS[task_id] = {
        "id": task_id,
        "task": task_name,
        "pid": proc.pid,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": "running",
    }
    return {"ok": True, "started": True, "task_id": task_id, "pid": proc.pid, "task": task_name}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_PATH / "index.html")


@app.get("/api/dashboard")
def api_dashboard() -> dict[str, Any]:
    state = read_json(TRACK_PATH / "yoga_state.json", {})
    backtest = read_json(TRACK_PATH / "backtest_hub.json", {})
    budget = _budget_status()
    l0 = _l0_candidates()
    l1 = _l1_candidates()
    l2 = _l2_candidates()
    l3 = _l3_candidates()
    return {
        "updated_at": state.get("updated_at", "-"),
        "regime": state.get("regime", {}),
        "risk_warnings": (state.get("intel") or {}).get("risk_warnings", []),
        "positions": state.get("positions", []),
        "layer_counts": {"l0": len(l0), "l1": len(l1), "l2": len(l2), "l3": len(l3)},
        "budget": budget,
        "brain_performance": (backtest.get("brain_performance") or {}),
    }


@app.get("/api/overview")
def api_overview() -> dict[str, Any]:
    dashboard = api_dashboard()
    regime = read_json(TRACK_PATH / "market_regime.json", {})
    emotion = read_latest_json("emotion_phase_*.json", {})
    module_summary = _collect_modules().get("summary", {})
    return {
        "updated_at": dashboard.get("updated_at", "-"),
        "regime": dashboard.get("regime", {}),
        "market_bucket": regime.get("market_bucket", "-"),
        "emotion_phase": emotion.get("emotion_phase", "-"),
        "position_scale": emotion.get("position_scale", "-"),
        "layer_counts": dashboard.get("layer_counts", {}),
        "budget": dashboard.get("budget", {}),
        "risk_warnings": dashboard.get("risk_warnings", []),
        "module_summary": module_summary,
        "phase_windows": {
            "premarket": "07:48-09:27",
            "intraday": "09:30-15:15",
            "postmarket": "16:00-23:48",
        },
    }


@app.get("/api/premarket")
def api_premarket() -> dict[str, Any]:
    regime = read_json(TRACK_PATH / "market_regime.json", {})
    emotion = read_latest_json("emotion_phase_*.json", {})
    pipeline = read_latest_json("pipeline_report_*.json", {})
    watchlist = read_json(TRACK_PATH / "positions.json", {}).get("watch_list", [])
    return {
        "market_bucket": regime.get("market_bucket", "-"),
        "risk_advice": regime.get("risk_advice", "-"),
        "preferred_strategies": regime.get("preferred_strategies", []),
        "avoid_strategies": regime.get("avoid_strategies", []),
        "emotion_phase": emotion.get("emotion_phase", "-"),
        "position_scale": emotion.get("position_scale", "-"),
        "allow_dragon": emotion.get("allow_dragon", False),
        "l0_count": len(_l0_candidates()),
        "l1_count": len(_extract_candidates(pipeline)),
        "watchlist": watchlist[:20],
    }


@app.get("/api/intraday")
def api_intraday() -> dict[str, Any]:
    pick = _latest_pick()
    alerts = read_latest_json("intraday_alert_*.json", {})
    positions = read_json(TRACK_PATH / "positions.json", {}).get("positions", [])
    monitor_midday = pick.get("monitor_midday", {})
    monitor_close = pick.get("monitor_close", {})
    sorted_midday = sorted(monitor_midday.get("data", []), key=lambda x: _to_float(x.get("sl_dist"), 9999.0))
    sorted_close = sorted(monitor_close.get("data", []), key=lambda x: _to_float(x.get("sl_dist"), 9999.0))
    return {
        "positions": positions,
        "watchlist": read_json(TRACK_PATH / "positions.json", {}).get("watch_list", [])[:15],
        "monitor_midday": sorted_midday,
        "monitor_close": sorted_close,
        "alerts": alerts.get("alerts", [])[:12],
        "budget": _budget_status(),
        "l2_count": len(_l2_candidates()),
        "l3_count": len(_l3_candidates()),
    }


@app.get("/api/postmarket")
def api_postmarket() -> dict[str, Any]:
    pick = _latest_pick()
    nextday = read_latest_json("nextday_confirm_*.json", {})
    confluence = read_latest_json("confluence_*.json", {})
    return {
        "date": pick.get("date", "-"),
        "env_score": pick.get("env_score", "-"),
        "market_ok": ((pick.get("decision") or {}).get("market_ok")),
        "market_comment": ((pick.get("decision") or {}).get("market_comment", "")),
        "picks": ((pick.get("decision") or {}).get("picks", [])),
        "monitor_close": pick.get("monitor_close", {}).get("data", []),
        "confluence_summary": confluence.get("summary", {}),
        "nextday_confirmations": nextday.get("confirmations", []),
        "observation_metrics": _observation_metrics(),
    }


@app.get("/api/model")
def api_model() -> dict[str, Any]:
    backtest = read_json(TRACK_PATH / "backtest_hub.json", {})
    prefilter_samples = len(glob.glob(str(BASE_PATH / "training_data" / "ml_samples" / "*.jsonl")))
    model_files = glob.glob(str(TRACK_PATH / "prefilter_model" / "*"))
    model_files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    latest_model = Path(model_files[0]).name if model_files else "-"
    return {
        "brain_performance": backtest.get("brain_performance", {}),
        "confidence_calibration": backtest.get("confidence_calibration", {}),
        "strategy_stats": backtest.get("strategy_stats", {}),
        "prefilter_sample_count": prefilter_samples,
        "prefilter_ready": prefilter_samples >= 200,
        "latest_prefilter_model": latest_model,
    }


@app.get("/api/positions")
def api_positions() -> dict[str, Any]:
    pos = read_json(TRACK_PATH / "positions.json", {})
    return {
        "positions": pos.get("positions", []),
        "watch_list": pos.get("watch_list", []),
        "closed_positions": pos.get("closed_positions", []),
    }


@app.get("/api/review-queue")
def api_review_queue() -> dict[str, Any]:
    return _load_review_queue()


@app.post("/api/review-add")
def api_review_add(req: ReviewAddRequest) -> dict[str, Any]:
    queue = _load_review_queue()
    items = queue.get("items", [])
    key = f"{req.review_type}:{req.ts_code}:{req.tracking_status}"
    for it in items:
        if it.get("key") == key:
            return {"ok": True, "added": False, "reason": "duplicate", "item": it}
    new_item = {
        "key": key,
        "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "review_type": req.review_type,
        "ts_code": req.ts_code,
        "name": req.name,
        "action": req.action,
        "strategy_source": req.strategy_source,
        "tracking_status": req.tracking_status,
        "tracking_note": req.tracking_note,
        "max_gain_t1_t2_pct": req.max_gain_t1_t2_pct,
        "mae_t1_t2_pct": req.mae_t1_t2_pct,
    }
    items.append(new_item)
    queue["items"] = items
    queue["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with _review_queue_path().open("w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)
    return {"ok": True, "added": True, "item": new_item}


@app.get("/api/layers")
def api_layers() -> dict[str, Any]:
    return {
        "l0": _l0_candidates(),
        "l1": _l1_candidates(),
        "l2": _l2_candidates(),
        "l3": _l3_candidates(),
    }


@app.get("/api/backtest")
def api_backtest() -> dict[str, Any]:
    data = read_json(TRACK_PATH / "backtest_hub.json", {})
    return {
        "brain_performance": data.get("brain_performance", {}),
        "confidence_calibration": data.get("confidence_calibration", {}),
        "strategy_stats": data.get("strategy_stats", {}),
    }


@app.get("/api/system")
def api_system() -> dict[str, Any]:
    checks = {
        "yoga_state": (TRACK_PATH / "yoga_state.json").exists(),
        "confluence_today": (TRACK_PATH / "confluence_today.json").exists(),
        "backtest_hub": (TRACK_PATH / "backtest_hub.json").exists(),
        "positions": (TRACK_PATH / "positions.json").exists(),
    }
    return {
        "rollback_v31_mode": _rollback_enabled(),
        "checks": checks,
        "tasks": list(TASKS.values()),
    }


@app.get("/api/ops")
def api_ops() -> dict[str, Any]:
    system = api_system()
    budget = _budget_status()
    state = read_json(TRACK_PATH / "yoga_state.json", {})
    return {
        "rollback_v31_mode": system.get("rollback_v31_mode", False),
        "checks": system.get("checks", {}),
        "tasks": system.get("tasks", []),
        "budget": budget,
        "checklist": [
            {
                "name": "AI预算守门",
                "value": f"{budget.get('used_today', 0)}/{budget.get('limit', '-')}",
                "ok": bool(budget.get("limit") is None or budget.get("used_today", 0) <= budget.get("limit", 999)),
            },
            {
                "name": "回滚模式",
                "value": "ON" if system.get("rollback_v31_mode") else "OFF",
                "ok": not system.get("rollback_v31_mode", False),
            },
            {
                "name": "状态时间戳",
                "value": state.get("updated_at", "-"),
                "ok": bool(state.get("updated_at")),
            },
        ],
    }


@app.get("/api/modules")
def api_modules() -> dict[str, Any]:
    return _collect_modules()


@app.get("/api/probes")
def api_probes() -> dict[str, Any]:
    probe_names = ("kpl_engine", "prefilter", "ai_gate", "deduplicator")
    probes_map: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=len(probe_names)) as executor:
        futs = {executor.submit(_run_probe, name): name for name in probe_names}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                probes_map[name] = fut.result()
            except Exception as e:
                probes_map[name] = {
                    "id": name,
                    "status": "ERROR",
                    "note": f"探针异常: {e}",
                    "return_code": -1,
                    "duration_ms": 0,
                    "payload": {},
                    "output_tail": "",
                }
    probes = [probes_map[name] for name in probe_names]
    summary = {
        "total": len(probes),
        "ok": sum(1 for p in probes if p["status"] == "OK"),
        "warn": sum(1 for p in probes if p["status"] == "WARN"),
        "error": sum(1 for p in probes if p["status"] == "ERROR"),
    }
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": summary,
        "probes": probes,
    }


@app.get("/api/schedule")
def api_schedule() -> dict[str, Any]:
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "timeline": SCHEDULE_TIMELINE,
    }


@app.get("/api/runtime")
def api_runtime() -> dict[str, Any]:
    tasks = api_tasks()
    modules = _collect_modules()
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rollback_v31_mode": _rollback_enabled(),
        "running_tasks": [t for t in tasks if t.get("status") == "running"],
        "recent_track_files": _recent_files(TRACK_PATH, "*.json", limit=12),
        "recent_logs": _recent_files(LOG_PATH, "*.log", limit=10),
        "module_summary": modules.get("summary", {}),
    }


@app.post("/api/run-task")
def api_run_task(req: TaskRequest) -> dict[str, Any]:
    return _start_task(req.task)


@app.post("/api/run-postmarket-pack")
def api_run_postmarket_pack(req: TaskPackRequest) -> dict[str, Any]:
    tasks = req.tasks or ["pipeline", "brain_evening", "backtest"]
    results = [_start_task(task_name) for task_name in tasks]
    return {
        "ok": True,
        "tasks": tasks,
        "results": results,
        "started": sum(1 for r in results if r.get("started")),
        "skipped_running": sum(1 for r in results if r.get("reason") == "already_running"),
    }


@app.get("/api/tasks")
def api_tasks() -> list[dict[str, Any]]:
    for task in TASKS.values():
        _refresh_task_status(task)
    return list(TASKS.values())


if __name__ == "__main__":
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def _port_in_use(host: str, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex((host, port)) == 0

    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if old_pid != os.getpid() and _pid_alive(old_pid):
                print(f"[web] already running pid={old_pid}; skip duplicate start", flush=True)
                raise SystemExit(0)
        except ValueError:
            pass

    if _port_in_use(HOST, PORT):
        print(f"[web] {HOST}:{PORT} already in use; skip duplicate start", flush=True)
        raise SystemExit(0)

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    import atexit
    atexit.register(lambda: PID_FILE.exists() and PID_FILE.unlink())
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
