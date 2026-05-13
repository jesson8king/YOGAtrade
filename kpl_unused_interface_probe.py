#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Probe KPL interfaces that YOGA does not currently consume.

This script reuses the same request shape as the monitor and current
KaipanlaClient implementation, then writes a focused report for unused
interfaces only.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from kaipanla_client import KaipanlaClient
from kpl_full_monitor import (
    DEFAULT_SOURCE_DIR,
    build_context,
    build_raw_specs,
    build_wrapper_specs,
    run_probe,
)
from yoga_kpl_interface_inventory import build_inventory


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__))))
TRACK_PATH = BASE_PATH / "track"
ALIGNMENT_PATH = TRACK_PATH / "kpl_consumer_alignment_latest.json"
OUTPUT_PATH = TRACK_PATH / "kpl_unused_interface_probe_latest.json"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp_path.replace(path)


def collect_target_labels(alignment: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for group_name in ("good_but_unused", "failed_but_not_used"):
        for item in alignment.get(group_name, []):
            label = str(item.get("label", "")).strip()
            if not label or label.startswith("socket_"):
                continue
            labels.append(label)
    return sorted(set(labels))


def build_probe_index(client: KaipanlaClient) -> dict[str, Any]:
    context = build_context(datetime.now())
    inventory = build_inventory(DEFAULT_SOURCE_DIR)
    specs = build_wrapper_specs(context)
    specs.extend(build_raw_specs(inventory, context, client, raw_limit=128))
    return {spec.label: spec for spec in specs}


def classify_result(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        return "not_ready"
    if result.get("transport") == "http_raw":
        return "raw_ready"
    return "wrapper_ready"


def main() -> int:
    alignment = read_json(ALIGNMENT_PATH)
    target_labels = collect_target_labels(alignment)
    client = KaipanlaClient(str(BASE_PATH / "config.json"))
    probe_index = build_probe_index(client)

    results: list[dict[str, Any]] = []
    for label in target_labels:
        spec = probe_index.get(label)
        if spec is None:
            results.append(
                {
                    "label": label,
                    "ok": False,
                    "transport": "unknown",
                    "family": "unknown",
                    "hint": "missing_probe_spec",
                    "ms": 0,
                    "integration_readiness": "not_ready",
                }
            )
            continue
        probe_result = run_probe(client, DEFAULT_SOURCE_DIR, spec)
        item = {
            "label": label,
            "ok": bool(probe_result.get("ok")),
            "transport": spec.transport,
            "family": spec.family,
            "hint": str(probe_result.get("hint", "")),
            "ms": int(probe_result.get("ms", 0) or 0),
        }
        item["integration_readiness"] = classify_result(item)
        results.append(item)

    ready = [item for item in results if item["integration_readiness"] != "not_ready"]
    blocked = [item for item in results if item["integration_readiness"] == "not_ready"]
    payload = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "target_count": len(target_labels),
        "ready_count": len(ready),
        "blocked_count": len(blocked),
        "ready_labels": [item["label"] for item in ready],
        "blocked_labels": [item["label"] for item in blocked],
        "results": results,
    }
    write_json(OUTPUT_PATH, payload)
    print(
        json.dumps(
            {
                "ts": payload["ts"],
                "output_path": str(OUTPUT_PATH),
                "target_count": payload["target_count"],
                "ready_count": payload["ready_count"],
                "blocked_count": payload["blocked_count"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
