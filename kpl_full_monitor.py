#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Comprehensive KPL monitor for intraday health checks.

The monitor does three things in one run:
1. Probe all wrapped Kaipanla HTTP interfaces exposed by `KaipanlaClient`.
2. Probe key Socket chains with independent login and subscribe flows.
3. Build a coverage snapshot from the external KPL sample package.

Outputs:
  logs/kpl_full_monitor.jsonl
  track/kpl_full_monitor_latest.json
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import socket
import ssl
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Optional


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
LOG_DIR = BASE_PATH / "logs"
TRACK_DIR = BASE_PATH / "track"
JSONL_PATH = LOG_DIR / "kpl_full_monitor.jsonl"
LATEST_PATH = TRACK_DIR / "kpl_full_monitor_latest.json"
ASSESSMENT_PATH = TRACK_DIR / "kpl_full_monitor_assessment.json"
DEFAULT_SOURCE_DIR = Path("/Users/guard-pig/Music/kpl/开盘啦接口-更新")

sys.path.insert(0, str(BASE_PATH))

from kaipanla_client import HOST_HISTORY, HOST_L2, HOST_L2_SH, HOST_REALTIME, KaipanlaClient
from yoga_kpl_interface_inventory import build_inventory


RAW_HOSTS = {
    "apphq.longhuvip.com": HOST_REALTIME,
    "apphwhq.longhuvip.com": HOST_L2,
    "apphwshhq.longhuvip.com": HOST_L2_SH,
    "apphis.longhuvip.com": HOST_HISTORY,
}

SOCKET_HOST = "hwsockapp.longhuvip.com"
SOCKET_PORT = 14000
SOCKET_HEARTBEAT_HEX = "10 00 00"
SOCKET_EMOTION_HEX = "40 00 0A 00 2B 08 3E 00 00 03 02 08 3E"
SOCKET_THEME_HEX = "40 00 0A 00 0B 0B C1 00 00 03 02 0B C1"


@dataclass(frozen=True)
class ProbeSpec:
    label: str
    family: str
    transport: str
    target: str
    kwargs: dict[str, Any]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a comprehensive KPL health monitor.")
    parser.add_argument("--source-dir", default=str(DEFAULT_SOURCE_DIR))
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval-sec", type=int, default=60)
    parser.add_argument("--raw-limit", type=int, default=12)
    parser.add_argument("--require-session", action="store_true")
    return parser.parse_args(argv)


def in_cn_session(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    current = now.time()
    am_open = dt_time(9, 30) <= current <= dt_time(11, 30)
    pm_open = dt_time(13, 0) <= current <= dt_time(15, 0)
    return am_open or pm_open


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def previous_trade_day(now: datetime) -> datetime:
    cursor = now - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def payload_shape_hint(data: Any) -> str:
    if data is None:
        return "none"
    if isinstance(data, list):
        return f"list[{len(data)}]"
    if not isinstance(data, dict):
        return type(data).__name__
    errcode = str(data.get("errcode", data.get("ErrCode", "0")))
    if errcode not in ("0", "", "None"):
        return f"errcode={errcode}"
    for key in ("list", "info", "data", "List"):
        value = data.get(key)
        if isinstance(value, list):
            return f"{key}[{len(value)}]"
        if isinstance(value, dict):
            return f"{key}{{n={len(value)}}}"
    if data:
        return f"dict{{n={len(data)}}}"
    return "empty_dict"


def payload_ok(data: Any) -> bool:
    if data is None:
        return False
    if not isinstance(data, dict):
        return True
    errcode = str(data.get("errcode", data.get("ErrCode", "0")))
    if errcode not in ("0", "", "None"):
        return False
    if any(isinstance(data.get(key), (list, dict)) and len(data.get(key)) > 0 for key in ("list", "info", "data", "List")):
        return True
    if "info" in data or "list" in data or "data" in data or "List" in data:
        return True
    return bool(data)


def classify_family(name: str) -> str:
    lowered = name.lower()
    if "theme" in lowered or "concept" in lowered:
        return "theme"
    if "auction" in lowered or "bid" in lowered or "morning" in lowered:
        return "auction"
    if "sector" in lowered or "plate" in lowered:
        return "sector_strength"
    if "dragon" in lowered or "tiger" in lowered:
        return "dragon_tiger"
    if "emotion" in lowered or "sentiment" in lowered or "mood" in lowered or "break_rate" in lowered:
        return "emotion"
    if "radar" in lowered or "anomaly" in lowered or "limit_up" in lowered or "zhaban" in lowered:
        return "radar_limit"
    if "northbound" in lowered or "global" in lowered or "volume" in lowered:
        return "market_macro"
    if "trend" in lowered or "main" in lowered or "red_ball" in lowered or "pankou" in lowered:
        return "stock_l2"
    return "other"


def build_context(now: datetime) -> dict[str, Any]:
    hist_day = previous_trade_day(now)
    return {
        "stock_id": "600519",
        "plate_id": "801001",
        "theme_id": "1",
        "day_iso": hist_day.strftime("%Y-%m-%d"),
        "day_compact": hist_day.strftime("%Y%m%d"),
        "start_date": (hist_day - timedelta(days=20)).strftime("%Y-%m-%d"),
        "end_date": hist_day.strftime("%Y-%m-%d"),
        "n_days": 30,
        "days": 120,
        "page": 0,
        "rank_type": 1,
        "top": 20,
        "anomaly_type": 90,
    }


def sample_arg_value(method_name: str, param_name: str, context: dict[str, Any]) -> tuple[bool, Any]:
    if param_name == "stock_id":
        return True, context["stock_id"]
    if param_name == "plate_id":
        return True, context["plate_id"]
    if param_name == "theme_id":
        return True, context["theme_id"]
    if param_name == "day":
        if method_name == "get_limit_up_expression":
            return True, None
        if "history" in method_name:
            return True, context["day_compact"]
        return True, context["day_iso"]
    if param_name == "start_date":
        return True, context["start_date"]
    if param_name == "end_date":
        return True, context["end_date"]
    if param_name == "n":
        return True, context["n_days"]
    if param_name == "days":
        return True, context["days"]
    if param_name == "page":
        return True, context["page"]
    if param_name == "rank_type":
        return True, context["rank_type"]
    if param_name == "top":
        return True, context["top"]
    if param_name == "anomaly_type":
        return True, context["anomaly_type"]
    return False, None


def build_wrapper_specs(context: dict[str, Any]) -> list[ProbeSpec]:
    specs: list[ProbeSpec] = []
    for method_name, func in inspect.getmembers(KaipanlaClient, predicate=inspect.isfunction):
        if not method_name.startswith("get_"):
            continue
        if method_name in {"get_stock_code", "get_client"}:
            continue
        signature = inspect.signature(func)
        kwargs: dict[str, Any] = {}
        supported = True
        for param_name, parameter in signature.parameters.items():
            if param_name == "self":
                continue
            ok, value = sample_arg_value(method_name, param_name, context)
            if not ok:
                supported = False
                break
            kwargs[param_name] = value
        if not supported:
            continue
        specs.append(
            ProbeSpec(
                label=method_name,
                family=classify_family(method_name),
                transport="http_wrapper",
                target=method_name,
                kwargs=kwargs,
            )
        )
    return sorted(specs, key=lambda item: item.label)


def build_raw_specs(inventory: dict[str, Any], context: dict[str, Any], client: KaipanlaClient, raw_limit: int) -> list[ProbeSpec]:
    specs: list[ProbeSpec] = []
    for item in inventory.get("priority_candidates", []):
        if len(specs) >= raw_limit:
            break
        host = RAW_HOSTS.get(str(item.get("host", "")))
        if not host:
            continue
        params: dict[str, Any] = {
            "a": item.get("a", ""),
            "c": item.get("c", ""),
        }
        if item.get("type"):
            params["Type"] = item["type"]
        apiv_values = item.get("apiv_values", [])
        if apiv_values:
            params["apiv"] = apiv_values[0]
        elif str(item.get("host")) == "apphis.longhuvip.com":
            params["apiv"] = client._cfg.get("apiv", "w44")
        st_values = item.get("st_values", [])
        if st_values:
            params["st"] = st_values[0]
        if item.get("has_stock_id"):
            params["StockID"] = context["stock_id"]
        if item.get("has_plate_id"):
            params["PlateID"] = context["plate_id"]
        if item.get("has_date"):
            if str(item.get("host")) == "apphis.longhuvip.com":
                params["Day"] = context["day_iso"]
                params["Date"] = context["day_iso"]
                params["Index"] = "0"
            else:
                params["Date"] = context["day_iso"]
        label = f"raw::{item.get('a','')}::{item.get('c','')}"
        specs.append(
            ProbeSpec(
                label=label,
                family=str(item.get("priority_category", "raw")),
                transport="http_raw",
                target=host,
                kwargs=params,
            )
        )
    return specs


def recv_exact(sock: ssl.SSLSocket, length: int, timeout_seconds: float) -> bytes:
    sock.settimeout(timeout_seconds)
    body = bytearray()
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            raise RuntimeError("peer_closed")
        body.extend(chunk)
    return bytes(body)


def decode_socket_text(body: bytes) -> str:
    text = body.decode("utf-8", errors="ignore").replace("\x00", "")
    return text.strip()


def socket_notice_is_error(text: str) -> bool:
    lowered = text.lower()
    return "错误" in text or "error" in lowered


def resolve_login_hex(source_dir: Path) -> Optional[str]:
    candidates = [
        source_dir / "题材库接口" / "题材库接口" / "log.txt",
        BASE_PATH.parent / "temp_kpl" / "rar_content" / "开盘啦接口-更新" / "题材库接口" / "题材库接口" / "log.txt",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate.read_text(encoding="utf-8", errors="ignore").strip()
    return None


def run_socket_probe(source_dir: Path, subscribe_hex: str, label: str) -> dict[str, Any]:
    login_hex = resolve_login_hex(source_dir)
    if not login_hex:
        return {"ok": False, "hint": "missing_login_hex"}
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    started = time.perf_counter()
    login_cmd = bytes.fromhex(login_hex.replace(" ", "").replace("\n", ""))
    subscribe_cmd = bytes.fromhex(subscribe_hex.replace(" ", "").replace("\n", ""))
    heartbeat_cmd = bytes.fromhex(SOCKET_HEARTBEAT_HEX.replace(" ", ""))
    try:
        with socket.create_connection((SOCKET_HOST, SOCKET_PORT), timeout=10) as raw_sock:
            with context.wrap_socket(raw_sock, server_hostname=SOCKET_HOST) as ssl_sock:
                ssl_sock.sendall(login_cmd)
                login_head = recv_exact(ssl_sock, 3, 8.0)
                login_type = login_head[0]
                login_len = struct.unpack(">H", login_head[1:3])[0]
                login_body = recv_exact(ssl_sock, login_len, 8.0) if login_len else b""
                login_text = decode_socket_text(login_body)
                if socket_notice_is_error(login_text):
                    return {
                        "ok": False,
                        "hint": f"login_rejected:{login_text}",
                        "first_type": hex(login_type),
                        "ms": round((time.perf_counter() - started) * 1000),
                    }
                if login_type not in (0x30, 0x60):
                    return {
                        "ok": False,
                        "hint": f"unexpected_login_type:{hex(login_type)}",
                        "first_type": hex(login_type),
                        "ms": round((time.perf_counter() - started) * 1000),
                    }
                ssl_sock.sendall(subscribe_cmd)
                ssl_sock.sendall(heartbeat_cmd)
                head = recv_exact(ssl_sock, 3, 6.0)
                packet_type = head[0]
                body_len = struct.unpack(">H", head[1:3])[0]
                body = recv_exact(ssl_sock, body_len, 6.0) if body_len else b""
                text = decode_socket_text(body)
                if packet_type == 0x20 or socket_notice_is_error(text):
                    return {
                        "ok": False,
                        "hint": f"notice:{text or body[:24].hex()}",
                        "first_type": hex(packet_type),
                        "ms": round((time.perf_counter() - started) * 1000),
                    }
                return {
                    "ok": packet_type in (0x11, 0x40, 0x50, 0x60),
                    "hint": f"type={hex(packet_type)} len={body_len}",
                    "first_type": hex(packet_type),
                    "ms": round((time.perf_counter() - started) * 1000),
                }
    except Exception as exc:
        return {
            "ok": False,
            "hint": f"exc:{exc}",
            "ms": round((time.perf_counter() - started) * 1000),
        }


def run_wrapper_probe(client: KaipanlaClient, spec: ProbeSpec) -> dict[str, Any]:
    started = time.perf_counter()
    method = getattr(client, spec.target)
    data = method(**spec.kwargs)
    elapsed = round((time.perf_counter() - started) * 1000)
    return {
        "ok": payload_ok(data),
        "hint": payload_shape_hint(data),
        "ms": elapsed,
    }


def run_raw_probe(client: KaipanlaClient, spec: ProbeSpec) -> dict[str, Any]:
    started = time.perf_counter()
    data = client._request(spec.target, spec.kwargs, cache_key=None, cache_ttl=0)
    elapsed = round((time.perf_counter() - started) * 1000)
    return {
        "ok": payload_ok(data),
        "hint": payload_shape_hint(data),
        "ms": elapsed,
    }


def run_probe(client: KaipanlaClient, source_dir: Path, spec: ProbeSpec) -> dict[str, Any]:
    if spec.transport == "http_wrapper":
        return run_wrapper_probe(client, spec)
    if spec.transport == "http_raw":
        return run_raw_probe(client, spec)
    if spec.target == "socket_emotion":
        return run_socket_probe(source_dir, SOCKET_EMOTION_HEX, spec.label)
    if spec.target == "socket_theme":
        return run_socket_probe(source_dir, SOCKET_THEME_HEX, spec.label)
    return {"ok": False, "hint": "unknown_probe"}


def aggregate_cycles(cycles: list[dict[str, Any]]) -> dict[str, Any]:
    stats: dict[str, dict[str, Any]] = {}
    for cycle in cycles:
        for label, result in cycle["results"].items():
            item = stats.setdefault(
                label,
                {
                    "family": result["family"],
                    "transport": result["transport"],
                    "success": 0,
                    "fail": 0,
                    "ms_total": 0,
                    "samples": 0,
                    "last_hint": "",
                },
            )
            item["samples"] += 1
            item["ms_total"] += int(result.get("ms", 0) or 0)
            item["last_hint"] = str(result.get("hint", ""))
            if bool(result.get("ok")):
                item["success"] += 1
            else:
                item["fail"] += 1
    for item in stats.values():
        samples = max(int(item["samples"]), 1)
        item["success_ratio"] = round(float(item["success"]) / float(samples), 3)
        item["avg_ms"] = round(float(item["ms_total"]) / float(samples), 1)
        del item["ms_total"]
    return stats


def summarize_entry(label: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "label": label,
        "family": entry.get("family", ""),
        "transport": entry.get("transport", ""),
        "success_ratio": entry.get("success_ratio", 0.0),
        "avg_ms": entry.get("avg_ms", 0.0),
        "last_hint": entry.get("last_hint", ""),
    }


def classify_reliability(aggregate: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    stable: list[dict[str, Any]] = []
    gray: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for label, entry in sorted(aggregate.items()):
        summarized = summarize_entry(label, entry)
        ratio = float(entry.get("success_ratio", 0.0))
        if ratio >= 1.0:
            stable.append(summarized)
        elif ratio <= 0.0:
            failed.append(summarized)
        else:
            gray.append(summarized)
    return {
        "stable_whitelist": stable,
        "graylist": gray,
        "blacklist": failed,
    }


def build_integration_map(inventory: dict[str, Any]) -> dict[str, Any]:
    adopted: list[dict[str, Any]] = []
    unused: list[dict[str, Any]] = []
    for method in inventory.get("client_methods", []):
        item = {
            "method": method.get("method", ""),
            "call_count": method.get("call_count", 0),
            "family": classify_family(str(method.get("method", ""))),
            "endpoints": [
                {
                    "host": endpoint.get("host", ""),
                    "c": endpoint.get("c", ""),
                    "a": endpoint.get("a", ""),
                    "type": endpoint.get("type", ""),
                }
                for endpoint in method.get("endpoints", [])
            ],
        }
        if int(method.get("call_count", 0)) > 0:
            adopted.append(item)
        else:
            unused.append(item)
    high_value_uncovered = [
        {
            "host": item.get("host", ""),
            "c": item.get("c", ""),
            "a": item.get("a", ""),
            "type": item.get("type", ""),
            "priority_score": item.get("priority_score", 0),
            "priority_category": item.get("priority_category", ""),
            "source_files": item.get("source_files", [])[:3],
        }
        for item in inventory.get("priority_candidates", [])[:20]
    ]
    return {
        "already_integrated": adopted,
        "not_integrated_wrappers": unused,
        "high_value_uncovered": high_value_uncovered,
    }


def build_design_assessment(aggregate: dict[str, dict[str, Any]], integration_map: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any]:
    stable = classify_reliability(aggregate)["stable_whitelist"]
    failed = classify_reliability(aggregate)["blacklist"]
    stable_http = [item for item in stable if item["transport"].startswith("http")]
    stable_socket = [item for item in stable if item["transport"] == "socket"]
    failed_socket = [item for item in failed if item["transport"] == "socket"]
    stable_families = sorted({item["family"] for item in stable_http})
    adopted_count = len(integration_map["already_integrated"])
    uncovered_count = int(inventory.get("summary", {}).get("uncovered_endpoint_count", 0))

    http_foundation_ready = bool(stable_http)
    socket_foundation_ready = len(stable_socket) > 0 and len(failed_socket) == 0
    ai_custody_ready = http_foundation_ready and "emotion" in stable_families and "sector_strength" in stable_families

    blockers: list[str] = []
    if failed_socket:
        blockers.append("Socket 主链未通过，当前不能作为权限托管的稳定实时底座")
    if uncovered_count > 50:
        blockers.append("外部 KPL 资料仍有大量高优先级接口未正式纳入 YOGA 封装层")
    if not ai_custody_ready:
        blockers.append("HTTP 主干虽可用，但还未形成足够完整的稳定数据面来支撑高级托管设计")

    next_steps = [
        "用下午盘 3 轮以上结果固化稳定白名单，确定主干生产接口",
        "把高价值未接入接口按优先级补到 KaipanlaClient 或独立探针层",
        "把 Socket 登录错误识别和快照时效判断接入生产状态面，避免旧快照误判为实时可用",
    ]

    return {
        "goals": {
            "understand_real_stable_kpl": True,
            "map_yoga_used_vs_unused": True,
            "evaluate_yoga_ths_ai_custody_design": True,
            "build_data_foundation_layers": True,
            "prove_degradation_paths": True,
            "prioritize_next_integrations": True,
        },
        "status": {
            "http_foundation_ready": http_foundation_ready,
            "socket_foundation_ready": socket_foundation_ready,
            "ai_custody_ready": ai_custody_ready,
            "stable_http_families": stable_families,
            "adopted_wrapper_count": adopted_count,
            "uncovered_endpoint_count": uncovered_count,
        },
        "blockers": blockers,
        "next_steps": next_steps,
    }


def build_socket_specs() -> list[ProbeSpec]:
    return [
        ProbeSpec(label="socket_emotion", family="socket", transport="socket", target="socket_emotion", kwargs={}),
        ProbeSpec(label="socket_theme", family="socket", transport="socket", target="socket_theme", kwargs={}),
    ]


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    now = datetime.now()
    if bool(args.require_session) and not in_cn_session(now):
        print(f"[kpl-full-monitor] skip outside session {now.isoformat(timespec='seconds')}")
        return 0

    source_dir = Path(str(args.source_dir)).expanduser().resolve()
    inventory = build_inventory(source_dir)
    context = build_context(now)
    client = KaipanlaClient(str(BASE_PATH / "config.json"))

    wrapper_specs = build_wrapper_specs(context)
    raw_specs = build_raw_specs(inventory, context, client, int(args.raw_limit))
    socket_specs = build_socket_specs()
    all_specs = wrapper_specs + raw_specs + socket_specs

    cycle_rows: list[dict[str, Any]] = []
    for cycle_index in range(int(args.cycles)):
        cycle_started = iso_now()
        cycle_row: dict[str, Any] = {
            "ts": cycle_started,
            "cycle": cycle_index + 1,
            "results": {},
        }
        for spec in all_specs:
            try:
                result = run_probe(client, source_dir, spec)
            except Exception as exc:
                result = {"ok": False, "hint": f"exc:{exc}"}
            cycle_row["results"][spec.label] = {
                "family": spec.family,
                "transport": spec.transport,
                "ok": bool(result.get("ok", False)),
                "hint": str(result.get("hint", "")),
                "ms": int(result.get("ms", 0) or 0),
            }
        append_jsonl(JSONL_PATH, cycle_row)
        cycle_rows.append(cycle_row)
        if cycle_index + 1 < int(args.cycles):
            time.sleep(max(int(args.interval_sec), 1))

    aggregate = aggregate_cycles(cycle_rows)
    reliability = classify_reliability(aggregate)
    integration_map = build_integration_map(inventory)
    design_assessment = build_design_assessment(aggregate, integration_map, inventory)
    latest = {
        "ts": iso_now(),
        "source_dir": str(source_dir),
        "inventory_summary": inventory.get("summary", {}),
        "probe_summary": {
            "wrapper_probe_count": len(wrapper_specs),
            "raw_probe_count": len(raw_specs),
            "socket_probe_count": len(socket_specs),
            "cycles": int(args.cycles),
            "interval_sec": int(args.interval_sec),
        },
        "aggregated_results": aggregate,
        "reliability_layers": reliability,
        "integration_map": integration_map,
        "design_assessment": design_assessment,
        "top_uncovered_candidates": [
            {
                "host": item.get("host", ""),
                "c": item.get("c", ""),
                "a": item.get("a", ""),
                "type": item.get("type", ""),
                "priority_score": item.get("priority_score", 0),
                "priority_category": item.get("priority_category", ""),
            }
            for item in inventory.get("priority_candidates", [])[:15]
        ],
    }
    write_json(LATEST_PATH, latest)
    write_json(ASSESSMENT_PATH, {
        "ts": latest["ts"],
        "reliability_layers": reliability,
        "integration_map": integration_map,
        "design_assessment": design_assessment,
    })

    ok_count = sum(1 for item in aggregate.values() if float(item.get("success_ratio", 0.0)) > 0.0)
    total_count = len(aggregate)
    print(
        json.dumps(
            {
                "ts": latest["ts"],
                "wrapper_probe_count": len(wrapper_specs),
                "raw_probe_count": len(raw_specs),
                "socket_probe_count": len(socket_specs),
                "ok_count": ok_count,
                "total_count": total_count,
                "latest_path": str(LATEST_PATH),
                "assessment_path": str(ASSESSMENT_PATH),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
