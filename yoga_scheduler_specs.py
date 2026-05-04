#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Structured task specifications for the YOGA scheduler."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    schedule_time: str
    name: str
    engine: str
    method: str
    timeout: int
    deps: List[str] = field(default_factory=list)
    artifacts: List[str] = field(default_factory=list)
    market_required: bool = False
    resource_group: str = "default"
    max_retries: int = 1


def make_task_id(schedule_time: str, engine: str, method: str, name: str = "") -> str:
    raw = f"{schedule_time}_{engine}_{method}_{name}".lower()
    out = []
    for ch in raw:
        if ch.isalnum():
            out.append(ch)
        else:
            out.append("_")
    task_id = "".join(out).strip("_")
    while "__" in task_id:
        task_id = task_id.replace("__", "_")
    return task_id


def infer_resource_group(engine: str, method: str) -> str:
    ai_methods = {
        "morning", "evening", "news", "narrative", "brain", "brain-eve",
        "opus-brain", "finbert", "daily-report", "evening-report",
        "copilot-summary", "overnight-predict", "morning-ferment",
    }
    data_methods = {
        "data", "rsync-vps", "kpl-auction-warmup", "kpl-auction-snapshot",
        "kpl-auction-judge", "kpl-collector-start", "kpl-collector-stop",
        "concept-cache", "kpl-archive",
    }
    trade_methods = {
        "morning", "health", "resonance", "watchdog", "hunter-tick",
        "hunter-cycle", "leader-scan",
    }
    if engine == "trade" or (method in trade_methods and engine == "trade"):
        return "trade"
    if method in ai_methods:
        return "ai"
    if method in data_methods or engine == "direct":
        return "data"
    if method in {"cleanup", "doctor", "schema-guard", "state-snapshot"}:
        return "maintenance"
    return "default"


def build_task_specs(
    schedule: Iterable[Tuple[str, str, str, str]],
    timeouts: Dict[str, int],
    default_timeout: int,
    deps: Dict[str, str],
    dep_artifacts: Dict[str, List[str]],
    market_required_methods: set[str],
) -> Dict[str, TaskSpec]:
    specs: Dict[str, TaskSpec] = {}
    for schedule_time, name, engine, method in schedule:
        task_id = make_task_id(schedule_time, engine, method, name)
        dep_method = deps.get(method)
        dep_list = [dep_method] if dep_method else []
        specs[task_id] = TaskSpec(
            task_id=task_id,
            schedule_time=schedule_time,
            name=name,
            engine=engine,
            method=method,
            timeout=timeouts.get(method, default_timeout),
            deps=dep_list,
            artifacts=dep_artifacts.get(method, []),
            market_required=method in market_required_methods,
            resource_group=infer_resource_group(engine, method),
            max_retries=1,
        )
    return specs
