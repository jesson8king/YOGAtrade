#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Freshness contracts for cross-module runtime payloads.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any, Dict, List


@dataclass(frozen=True)
class FreshnessMeta:
    produced_at: str
    valid_until: str
    freshness_class: str
    fallback_chain: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "produced_at": self.produced_at,
            "valid_until": self.valid_until,
            "freshness_class": self.freshness_class,
            "fallback_chain": list(self.fallback_chain),
        }


def _format_timestamp(value: datetime.datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _parse_trade_date(trade_date: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.strptime(trade_date, "%Y%m%d")
    except ValueError:
        return None


def _ensure_datetime(value: datetime.datetime | str) -> datetime.datetime:
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d"):
            try:
                return datetime.datetime.strptime(value, fmt)
            except ValueError:
                continue
    raise TypeError(f"unsupported datetime value: {value!r}")


def _classify_gap(gap_days: int, has_payload: bool) -> str:
    if not has_payload:
        return "stale_empty"
    if gap_days <= 0:
        return "fresh"
    if gap_days == 1:
        return "stale_t1"
    if gap_days <= 3:
        return "stale_t3"
    return "stale_legacy"


def build_daily_freshness(
    trade_date: str,
    produced_at: str,
    now_value: datetime.datetime | str,
    fallback_chain: List[str],
) -> Dict[str, Any]:
    trade_day = _parse_trade_date(trade_date)
    if trade_day is None:
        return FreshnessMeta(
            produced_at=produced_at,
            valid_until="",
            freshness_class="stale_unknown",
            fallback_chain=fallback_chain,
        ).to_dict()

    now_dt = _ensure_datetime(now_value)
    produced_at_value = produced_at
    if not produced_at_value:
        produced_at_value = _format_timestamp(now_dt)
    gap_days = (now_dt.date() - trade_day.date()).days
    valid_until = trade_day.replace(hour=23, minute=59, second=59)
    return FreshnessMeta(
        produced_at=produced_at_value,
        valid_until=_format_timestamp(valid_until),
        freshness_class=_classify_gap(gap_days, True),
        fallback_chain=fallback_chain,
    ).to_dict()


def build_empty_freshness(
    now_value: datetime.datetime | str,
    fallback_chain: List[str],
) -> Dict[str, Any]:
    now_dt = _ensure_datetime(now_value)
    return FreshnessMeta(
        produced_at="",
        valid_until=_format_timestamp(now_dt),
        freshness_class="stale_empty",
        fallback_chain=fallback_chain,
    ).to_dict()


def attach_data_freshness(
    payload: Dict[str, Any],
    freshness_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    result = dict(payload)
    result["data_freshness"] = freshness_map
    result["stale_flags"] = extract_stale_flags(freshness_map)
    return result


def extract_stale_flags(freshness_map: Dict[str, Dict[str, Any]]) -> List[str]:
    flags: List[str] = []
    for name, meta in freshness_map.items():
        freshness_class = str(meta.get("freshness_class", "") or "")
        if freshness_class and freshness_class != "fresh":
            flags.append(f"{name}:{freshness_class}")
    return flags
