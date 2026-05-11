#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DaBanList 交易窗口 smoke probe。

目标：
- 在竞价窗口验证 DaBanList / HisDaBanList 是否返回有效载荷
- 覆盖 KPL 抓包里出现过的最小参数形状，区分实时与历史接口
- 结果落盘到 track/，供次日人工或代理读取
- 不接入任何策略逻辑，不输出敏感凭据
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
from typing import Any, Dict, List, Optional, TypedDict

from kaipanla_client import HOST_HISTORY, HOST_L2, HOST_REALTIME, KaipanlaClient
from yoga_runtime import write_task_status


BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_DIR = os.path.join(BASE_PATH, "track")


class ProbeCase(TypedDict):
    label: str
    mode: str
    host: str
    params: Dict[str, str]


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _today() -> str:
    return _now().strftime("%Y%m%d")


def _output_path() -> str:
    return os.path.join(TRACK_DIR, f"kpl_dabanlist_smoke_{_today()}.json")


def _events_path() -> str:
    return os.path.join(TRACK_DIR, f"kpl_dabanlist_smoke_events_{_today()}.jsonl")


def _previous_weekday(day: datetime.date) -> str:
    value = day - datetime.timedelta(days=1)
    while value.weekday() >= 5:
        value = value - datetime.timedelta(days=1)
    return value.strftime("%Y%m%d")


def _sanitize_params(params: Dict[str, str]) -> Dict[str, str]:
    sensitive_keys = {"Token", "UserID", "DeviceID"}
    return {key: value for key, value in params.items() if key not in sensitive_keys}


def _rows_from_payload(data: Dict[str, Any]) -> List[Any]:
    for key in ("list", "List", "info", "Info", "data", "Data"):
        rows = data.get(key)
        if isinstance(rows, list):
            return rows
    return []


def _is_watermark_row(row: Any) -> bool:
    if isinstance(row, list):
        values = {str(value) for value in row}
        return bool(values) and values == {"kaipanla.com"}
    if isinstance(row, dict):
        values = {str(value) for value in row.values()}
        return bool(values) and values == {"kaipanla.com"}
    return str(row) == "kaipanla.com"


def _sample_preview(rows: List[Any], data: Dict[str, Any]) -> Optional[str]:
    if rows:
        return str(rows[0])[:220]
    return str(data)[:220]


def _probe(client: KaipanlaClient, case: ProbeCase) -> Dict[str, Any]:
    data = client._request(  # noqa: SLF001 - 仅用于 smoke 探针
        case["host"],
        case["params"],
        cache_key=None,
        cache_ttl=0,
    )
    result: Dict[str, Any] = {
        "label": case["label"],
        "mode": case["mode"],
        "host": case["host"],
        "action": case["params"].get("a"),
        "type": case["params"].get("Type"),
        "params": _sanitize_params(case["params"]),
        "ok": isinstance(data, dict),
        "watermark_only": False,
        "row_count": 0,
        "effective_rows": 0,
        "top_keys": [],
        "sample_preview": None,
        "errcode": None,
    }
    if not isinstance(data, dict):
        result["sample_preview"] = str(data)[:200]
        return result

    rows = _rows_from_payload(data)
    result["top_keys"] = sorted(data.keys())
    result["errcode"] = data.get("errcode", data.get("ErrCode"))
    result["row_count"] = len(rows)
    result["sample_preview"] = _sample_preview(rows, data)

    if rows:
        watermark_rows = sum(1 for row in rows if _is_watermark_row(row))
        result["watermark_only"] = watermark_rows == len(rows)
        result["effective_rows"] = len(rows) - watermark_rows
    return result


def _probe_cases(today: str, previous_day: str) -> List[ProbeCase]:
    return [
        {
            "label": "rt_bare_type18",
            "mode": "realtime",
            "host": HOST_REALTIME,
            "params": {"a": "DaBanList", "st": "60", "c": "HomeDingPan", "Type": "18"},
        },
        {
            "label": "rt_bare_type4",
            "mode": "realtime",
            "host": HOST_REALTIME,
            "params": {"a": "DaBanList", "st": "60", "c": "HomeDingPan", "Type": "4"},
        },
        {
            "label": "rt_capture_type18_pid8",
            "mode": "realtime",
            "host": HOST_REALTIME,
            "params": {
                "Order": "1",
                "a": "DaBanList",
                "st": "60",
                "c": "HomeDingPan",
                "Type": "18",
                "index": "0",
                "PidType": "8",
                "FilterMother": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
            },
        },
        {
            "label": "rt_capture_type4_pid2",
            "mode": "realtime",
            "host": HOST_REALTIME,
            "params": {
                "Order": "1",
                "a": "DaBanList",
                "st": "60",
                "c": "HomeDingPan",
                "Type": "4",
                "Is_st": "1",
                "Index": "0",
                "PidType": "2",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
            },
        },
        {
            "label": "rt_l2host_type18_pid8",
            "mode": "realtime",
            "host": HOST_L2,
            "params": {
                "Order": "1",
                "a": "DaBanList",
                "st": "60",
                "c": "HomeDingPan",
                "Type": "18",
                "Index": "0",
                "PidType": "8",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
            },
        },
        {
            "label": "rt_l2host_type4_pid2",
            "mode": "realtime",
            "host": HOST_L2,
            "params": {
                "Order": "1",
                "a": "DaBanList",
                "st": "60",
                "c": "HomeDingPan",
                "Type": "4",
                "Is_st": "1",
                "Index": "0",
                "PidType": "2",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
            },
        },
        {
            "label": "his_type18_prevday_pid8",
            "mode": "history",
            "host": HOST_HISTORY,
            "params": {
                "Order": "1",
                "a": "HisDaBanList",
                "st": "60",
                "c": "HisHomeDingPan",
                "Index": "0",
                "Is_st": "1",
                "PidType": "8",
                "apiv": "w39",
                "Type": "18",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "Day": previous_day,
                "FilterGem": "0",
            },
        },
        {
            "label": "his_type4_prevday_pid2",
            "mode": "history",
            "host": HOST_HISTORY,
            "params": {
                "Order": "1",
                "a": "HisDaBanList",
                "st": "60",
                "c": "HisHomeDingPan",
                "Is_st": "1",
                "FilterGem": "0",
                "Index": "0",
                "PidType": "2",
                "FilterMotherboard": "0",
                "FilterTIB": "0",
                "Filter": "0",
                "apiv": "w33",
                "Type": "4",
                "Day": previous_day,
            },
        },
        {
            "label": "his_type18_today_pid8",
            "mode": "history",
            "host": HOST_HISTORY,
            "params": {
                "Order": "1",
                "a": "HisDaBanList",
                "st": "60",
                "c": "HisHomeDingPan",
                "Index": "0",
                "Is_st": "1",
                "PidType": "8",
                "apiv": "w39",
                "Type": "18",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "Day": today,
                "FilterGem": "0",
            },
        },
    ]


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def main() -> int:
    os.makedirs(TRACK_DIR, exist_ok=True)
    client = KaipanlaClient(os.path.join(BASE_PATH, "config.json"))
    client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001 - smoke 不应卡住调度器
    client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001
    today = _today()
    previous_day = _previous_weekday(_now().date())
    output_latest = os.path.join(TRACK_DIR, "kpl_dabanlist_smoke_latest.json")
    output_events = _events_path()
    checks = [_probe(client, case) for case in _probe_cases(today, previous_day)]
    realtime_checks = [item for item in checks if item.get("mode") == "realtime"]
    history_checks = [item for item in checks if item.get("mode") == "history"]
    payload = {
        "generated_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": today,
        "history_reference_day": previous_day,
        "checks": checks,
    }
    payload["realtime_effective"] = any(
        item.get("ok") and not item.get("watermark_only") and item.get("effective_rows", 0) > 0
        for item in realtime_checks
    )
    payload["history_effective"] = any(
        item.get("ok") and not item.get("watermark_only") and item.get("effective_rows", 0) > 0
        for item in history_checks
    )
    payload["all_effective"] = payload["realtime_effective"]

    for path in (_output_path(), output_latest):
        _atomic_write_json(path, payload)
    with open(output_events, "a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    status = "success" if payload["all_effective"] else "partial_success"
    msg = "DaBanList smoke completed"
    write_task_status(
        status,
        msg,
        output_path=output_latest,
        events_path=output_events,
        all_effective=payload["all_effective"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
