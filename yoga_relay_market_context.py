"""read-only relay market context helpers for intraday monitors"""

from __future__ import annotations

import math
import os
import json
import logging
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Optional, TypedDict

import requests


DEFAULT_RELAY_BASE_URL = "http://127.0.0.1:5088"
DEFAULT_TIMEOUT_SECONDS = 3.0
KPL_SNAPSHOT_MAX_ATTEMPTS = 2
SNAPSHOT_MAX_AGE_SECONDS = 90
KLINE_MAX_AGE_SECONDS = 300
KPL_MAX_AGE_SECONDS = 90
logger = logging.getLogger(__name__)


class RelayFetchResultData(TypedDict):
    kind: str
    status: str
    reason: str
    source: str
    ts: Optional[str]
    latency_ms: Optional[float]
    rows: list[dict[str, Any]]
    payload: Any


class RelayFetchResult:
    @staticmethod
    def missing(kind: str, reason: str) -> RelayFetchResultData:
        return {
            "kind": kind,
            "status": "missing",
            "reason": reason,
            "source": "relay",
            "ts": now_iso(),
            "latency_ms": None,
            "rows": [],
            "payload": None,
        }


def _relay_error_result(kind: str, reason: str, *, error: Exception, attempts: int) -> RelayFetchResultData:
    result = RelayFetchResult.missing(kind, reason)
    result["payload"] = {
        "error_type": type(error).__name__,
        "error_message": str(error),
        "attempts": attempts,
    }
    return result


def numeric(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_time(value: Any, reference: Optional[datetime] = None) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(iso_text)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass

    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
            reference_dt = reference or datetime.now()
            return datetime.combine(reference_dt.date(), time(parsed.hour, parsed.minute, parsed.second))
        except ValueError:
            pass

    return None


def relay_context_is_fresh(context: dict[str, Any], max_age_seconds: int | float) -> bool:
    if context.get("status") != "ok":
        return False

    parsed_ts = parse_time(context.get("ts"))
    if parsed_ts is None:
        return False

    now = datetime.now(parsed_ts.tzinfo) if parsed_ts.tzinfo else datetime.now()
    age_seconds = (now - parsed_ts).total_seconds()
    return 0 <= age_seconds <= max_age_seconds


def _now_for(parsed_ts: datetime, now: Optional[datetime]) -> datetime:
    if now is not None:
        if parsed_ts.tzinfo and now.tzinfo is None:
            return now.replace(tzinfo=parsed_ts.tzinfo)
        if parsed_ts.tzinfo is None and now.tzinfo:
            return now.replace(tzinfo=None)
        return now
    return datetime.now(parsed_ts.tzinfo) if parsed_ts.tzinfo else datetime.now()


def context_is_fresh_at(context: dict[str, Any], max_age_seconds: int | float, now: Optional[datetime] = None) -> bool:
    if context.get("status") != "ok":
        return False

    parsed_ts = parse_time(context.get("ts"), reference=now)
    if parsed_ts is None:
        return False

    reference_now = _now_for(parsed_ts, now)
    age_seconds = (reference_now - parsed_ts).total_seconds()
    return 0 <= age_seconds <= max_age_seconds


def closed_5m_rows(rows: list[dict[str, Any]], now: Optional[datetime] = None) -> list[dict[str, Any]]:
    closed_rows: list[tuple[datetime, dict[str, Any]]] = []
    for row in rows or []:
        parsed_ts = parse_time(row.get("time") or row.get("ts"), reference=now)
        if parsed_ts is None:
            continue
        if parsed_ts + timedelta(minutes=5) <= _now_for(parsed_ts, now):
            closed_rows.append((parsed_ts, row))
    closed_rows.sort(key=lambda item: item[0])
    return [row for _, row in closed_rows]


def latest_closed_5m_is_fresh(row: dict[str, Any], now: Optional[datetime]) -> bool:
    parsed_ts = parse_time(row.get("time") or row.get("ts"), reference=now)
    if parsed_ts is None:
        return False
    latest_close_time = parsed_ts + timedelta(minutes=5)
    age_seconds = (_now_for(parsed_ts, now) - latest_close_time).total_seconds()
    return 0 <= age_seconds <= KLINE_MAX_AGE_SECONDS


def valid_ohlc(row: dict[str, Any]) -> bool:
    open_price = numeric(row.get("open"))
    high = numeric(row.get("high"))
    low = numeric(row.get("low"))
    close = numeric(row.get("close"))
    if None in (open_price, high, low, close):
        return False
    assert open_price is not None and high is not None and low is not None and close is not None
    if open_price <= 0 or high <= 0 or low <= 0 or close <= 0:
        return False
    return high >= max(open_price, close, low) and low <= min(open_price, close, high)


def generated_boundary_missing(reason: str) -> dict[str, Any]:
    return {
        "allow": False,
        "reason": reason,
        "boundary_origin": None,
        "trigger_price": None,
        "support_price": None,
        "stop_price": None,
        "target_price": None,
        "boundary_sources": [],
        "boundary_count": 0,
        "has_closed_5min_source": False,
    }


def kpl_has_no_contradiction(direction: str, kpl: dict[str, Any]) -> bool:
    if not isinstance(kpl, dict) or kpl.get("status") != "ok":
        return False

    active_buy_ratio = numeric(kpl.get("active_buy_ratio"))
    net_money = numeric(kpl.get("net_money"))
    active_sell = numeric(kpl.get("active_sell"))
    big_order_sell = numeric(kpl.get("big_order_sell"))
    sell_confirms_risk = (active_sell is not None and active_sell > 0) or (big_order_sell is not None and big_order_sell > 0)

    if "active_buy_ratio" in kpl and active_buy_ratio is None:
        return False
    if active_buy_ratio is not None and not 0 <= active_buy_ratio <= 1:
        return False

    if direction == "bullish":
        if active_buy_ratio is not None and active_buy_ratio < 0.50:
            return False
        if net_money is not None and net_money < 0:
            return False
        if (active_buy_ratio is None or active_buy_ratio < 0.53) and sell_confirms_risk:
            return False
        return (active_buy_ratio is not None and active_buy_ratio >= 0.53) or (net_money is not None and net_money > 0)

    if direction == "risk":
        if active_buy_ratio is not None and active_buy_ratio > 0.55:
            return False
        if net_money is not None and net_money > 0 and not sell_confirms_risk:
            return False
        return (net_money is not None and net_money < 0) or sell_confirms_risk

    return False


def generated_ths_boundaries(
    direction: str,
    alert: dict[str, Any],
    snapshot: dict[str, Any],
    kline_5m: list[dict[str, Any]],
    kpl: dict[str, Any],
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    if direction not in {"bullish", "risk"}:
        return generated_boundary_missing("invalid_direction")

    if not isinstance(snapshot, dict) or snapshot.get("status") != "ok":
        return generated_boundary_missing("snapshot_missing")
    if not context_is_fresh_at(snapshot, SNAPSHOT_MAX_AGE_SECONDS, now=now):
        return generated_boundary_missing("snapshot_stale")

    snapshot_price = numeric(snapshot.get("price"))
    if snapshot_price is None or snapshot_price <= 0:
        return generated_boundary_missing("snapshot_price_missing")

    alert_close = numeric(alert.get("close") if isinstance(alert, dict) else None)
    if alert_close is not None:
        if direction == "bullish" and snapshot_price < alert_close * 0.995:
            return generated_boundary_missing("snapshot_conflicts_with_trigger")
        if direction == "risk" and snapshot_price > alert_close * 1.005:
            return generated_boundary_missing("snapshot_conflicts_with_trigger")

    rows = closed_5m_rows(kline_5m, now=now)
    if len(rows) < 2:
        return generated_boundary_missing("closed_5min_missing")
    if not latest_closed_5m_is_fresh(rows[-1], now):
        return generated_boundary_missing("closed_5min_stale")

    previous = rows[-2]
    latest = rows[-1]
    if not valid_ohlc(previous) or not valid_ohlc(latest):
        return generated_boundary_missing("closed_5min_missing")

    previous_high = numeric(previous.get("high"))
    previous_low = numeric(previous.get("low"))
    latest_high = numeric(latest.get("high"))
    latest_low = numeric(latest.get("low"))
    latest_close = numeric(latest.get("close"))

    if None in (previous_high, previous_low, latest_high, latest_low, latest_close):
        return generated_boundary_missing("closed_5min_missing")

    sources: list[str] = []
    target_price = None
    trigger_price = latest_close

    if direction == "bullish":
        peak_surge_supported = False
        if latest_close <= previous_high:
            sub_event = str(alert.get("sub_event") or "") if isinstance(alert, dict) else ""
            pre_close = numeric(snapshot.get("pre_close"))
            snapshot_high = numeric(snapshot.get("high"))
            if sub_event == "market_watch_strong_surge" and pre_close is not None and snapshot_high is not None:
                peak_pct = (snapshot_high - pre_close) / pre_close * 100.0 if pre_close > 0 else 0.0
                current_pct = (snapshot_price - pre_close) / pre_close * 100.0 if pre_close > 0 else 0.0
                pullback_pct = peak_pct - current_pct
                peak_surge_supported = peak_pct >= 5.0 and current_pct >= 4.0 and (current_pct >= peak_pct * 0.55 or pullback_pct <= 4.0)
            if not peak_surge_supported:
                return generated_boundary_missing("insufficient_independent_boundaries")
        support_price = latest_low
        stop_price = previous_low if previous_low is not None else latest_low
        limit_up = numeric(snapshot.get("limit_up") or (alert.get("limit_price") if isinstance(alert, dict) else None))
        target_price = limit_up if limit_up is not None and limit_up > latest_close else latest_high
        if peak_surge_supported:
            sources.extend(["snapshot_validated_trigger", "closed_5min_pivot_low"])
        else:
            sources.extend(["closed_5min_breakout_close", "closed_5min_pivot_low"])
        if limit_up is not None and limit_up > 0:
            sources.append("relay_limit_price")
    else:
        if latest_close >= previous_low:
            return generated_boundary_missing("insufficient_independent_boundaries")
        support_price = previous_low
        stop_price = latest_high
        limit_down = numeric(snapshot.get("limit_down") or (alert.get("limit_price") if isinstance(alert, dict) else None))
        target_price = limit_down if limit_down is not None and limit_down > 0 else latest_low
        sources.extend(["closed_5min_breakdown_close", "closed_5min_platform_low"])
        if limit_down is not None and limit_down > 0:
            sources.append("relay_limit_price")

    if any(price is None or price <= 0 for price in (trigger_price, support_price, stop_price, target_price)):
        return generated_boundary_missing("invalid_generated_boundary_price")

    if not isinstance(kpl, dict) or kpl.get("status") != "ok":
        return generated_boundary_missing("kpl_not_confirmed")
    if not context_is_fresh_at(kpl, KPL_MAX_AGE_SECONDS, now=now):
        return generated_boundary_missing("kpl_stale")
    if not kpl_has_no_contradiction(direction, kpl):
        return generated_boundary_missing("kpl_not_confirmed")
    sources.append("kpl_money_confirmed")

    independent_sources = set(sources)
    has_closed_5min_source = any(source.startswith("closed_5min") for source in independent_sources)
    if len(independent_sources) < 2 or not has_closed_5min_source:
        return generated_boundary_missing("insufficient_independent_boundaries")

    return {
        "allow": True,
        "reason": "ok",
        "boundary_origin": "relay_generated_ths",
        "trigger_price": trigger_price,
        "support_price": support_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "boundary_sources": sources,
        "boundary_count": len(independent_sources),
        "has_closed_5min_source": has_closed_5min_source,
    }


def relay_base_url() -> str:
    return os.environ.get("YOGA_RELAY_BASE_URL", DEFAULT_RELAY_BASE_URL).rstrip("/")


def relay_headers() -> dict[str, str]:
    secret = relay_secret()
    if not secret:
        return {}
    return {"X-Auth-Token": secret}


def relay_secret() -> str:
    env_secret = os.environ.get("YOGA_RELAY_SECRET", "").strip()
    if env_secret:
        return env_secret
    base = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
    for name in ("config.local.json", "config.json"):
        path = base / name
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        secret = str(payload.get("relay_secret") or "").strip()
        if secret:
            return secret
    return ""


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""

    if "." in text:
        code, market = text.split(".", 1)
        code = code[-6:]
        market = market[:2]
        if len(code) == 6 and market in {"SH", "SZ"}:
            return f"{code}.{market}"

    if text.startswith(("SH", "SZ")) and len(text) >= 8:
        market = text[:2]
        code = text[-6:]
        if code.isdigit():
            return f"{code}.{market}"

    code = text[-6:]
    if not code.isdigit():
        return text

    market = "SH" if code.startswith(("6", "9")) else "SZ"
    return f"{code}.{market}"


def relay_code(ts_code: Any) -> str:
    normalized = normalize_ts_code(ts_code)
    if "." in normalized:
        return normalized.split(".", 1)[0]
    return normalized[-6:] if len(normalized) >= 6 else normalized


def _rows_from_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]

    if not isinstance(payload, dict):
        return []

    data = payload.get("data")
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]

    if isinstance(data, dict):
        rows: list[dict[str, Any]] = []
        for code, value in data.items():
            if isinstance(value, list):
                for row in value:
                    if isinstance(row, dict):
                        normalized = dict(row)
                        normalized.setdefault("code", code)
                        rows.append(normalized)
            elif isinstance(value, dict):
                normalized = dict(value)
                normalized.setdefault("code", code)
                rows.append(normalized)
        return rows

    return []


def _result_ok(kind: str, rows: list[dict[str, Any]], payload: Any, started_at: float, ts: Any = None) -> RelayFetchResultData:
    return {
        "kind": kind,
        "status": "ok",
        "reason": "ok",
        "source": "relay",
        "ts": str(ts) if ts else now_iso(),
        "latency_ms": round((perf_counter() - started_at) * 1000, 3),
        "rows": rows,
        "payload": payload,
    }


def _base_url_or_default(base_url: Optional[str]) -> str:
    return (base_url or relay_base_url()).rstrip("/")


def _normalize_snapshot_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    normalized["ts_code"] = normalize_ts_code(row.get("ts_code") or row.get("code"))
    normalized["status"] = "ok"
    for key in ("price", "limit_up", "limit_down", "pre_close", "pct", "amount", "volume"):
        if key in normalized:
            normalized[key] = numeric(normalized.get(key))
    return normalized


def _normalize_kline_row(row: dict[str, Any], ts_code: str) -> dict[str, Any]:
    normalized = dict(row)
    normalized["ts_code"] = normalize_ts_code(row.get("ts_code") or row.get("code") or ts_code)
    for key in ("open", "high", "low", "close", "volume", "amount"):
        if key in normalized:
            normalized[key] = numeric(normalized.get(key))
    return normalized


def _normalize_kpl_snapshot_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    normalized["ts_code"] = normalize_ts_code(row.get("ts_code") or row.get("code"))
    normalized["status"] = "ok"
    for key in (
        "price",
        "net_money",
        "active_buy",
        "active_sell",
        "active_buy_ratio",
        "big_order_buy",
        "big_order_sell",
    ):
        if key in normalized:
            normalized[key] = numeric(normalized.get(key))
    normalized.setdefault("source", "relay")
    normalized.setdefault("ts", row.get("time"))
    if not isinstance(normalized.get("trend_points"), list):
        normalized["trend_points"] = []
    return normalized


def _normalize_fundflow_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    normalized["ts_code"] = normalize_ts_code(row.get("ts_code") or row.get("code"))
    normalized["status"] = "ok"
    normalized.setdefault("source", "relay_fundflow")
    normalized.setdefault("estimated", bool(row.get("estimated", False)))
    for key in ("main_net", "main_pct", "net_vol_pct", "buy_vol", "sell_vol", "net_vol", "total"):
        if key in normalized:
            normalized[key] = numeric(normalized.get(key))
    return normalized


def fetch_relay_snapshot_batch(
    ts_codes: list[str],
    *,
    post=requests.post,
    base_url: Optional[str] = None,
    timeout: int | float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResultData:
    kind = "snapshot"
    codes = [relay_code(ts_code) for ts_code in ts_codes if relay_code(ts_code)]
    if not codes:
        return RelayFetchResult.missing(kind, "empty_codes")

    started_at = perf_counter()
    try:
        url = f"{_base_url_or_default(base_url)}/api/snapshot/batch"
        response = post(url, json={"codes": codes}, headers=relay_headers(), timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        rows = [_normalize_snapshot_row(row) for row in _rows_from_payload(payload)]
        ts = payload.get("time") if isinstance(payload, dict) else None
        if ts:
            for row in rows:
                row.setdefault("ts", ts)
        if not ts and rows:
            ts = rows[0].get("ts") or rows[0].get("time")
        return _result_ok(kind, rows, payload, started_at, ts=ts)
    except Exception:
        return RelayFetchResult.missing(kind, "fetch_failed")


def fetch_relay_kline(
    ts_code: str,
    *,
    klt: int = 5,
    lmt: int = 48,
    post=requests.post,
    base_url: Optional[str] = None,
    timeout: int | float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResultData:
    kind = f"kline_{klt}m"
    code = relay_code(ts_code)
    if not code:
        return RelayFetchResult.missing(kind, "empty_code")

    started_at = perf_counter()
    try:
        url = f"{_base_url_or_default(base_url)}/api/kline/minute"
        response = post(
            url,
            json={"codes": [code], "klt": klt, "lmt": lmt, "fqt": 0},
            headers=relay_headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        normalized_ts_code = normalize_ts_code(ts_code)
        rows = [_normalize_kline_row(row, normalized_ts_code) for row in _rows_from_payload(payload)]
        ts = payload.get("time") if isinstance(payload, dict) else None
        if not ts and rows:
            ts = rows[-1].get("time") or rows[-1].get("ts")
        return _result_ok(kind, rows, payload, started_at, ts=ts)
    except Exception:
        return RelayFetchResult.missing(kind, "fetch_failed")


def fetch_kpl_snapshot_batch(
    ts_codes: list[str],
    *,
    post=requests.post,
    base_url: Optional[str] = None,
    timeout: int | float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResultData:
    kind = "kpl_snapshot"
    codes = [relay_code(ts_code) for ts_code in ts_codes if relay_code(ts_code)]
    if not codes:
        return RelayFetchResult.missing(kind, "empty_codes")

    started_at = perf_counter()
    url = f"{_base_url_or_default(base_url)}/api/kpl/snapshot"
    last_error: Exception | None = None
    for attempt in range(1, KPL_SNAPSHOT_MAX_ATTEMPTS + 1):
        try:
            response = post(url, json={"codes": codes}, headers=relay_headers(), timeout=timeout)
            response.raise_for_status()
            payload = response.json()
            rows = [_normalize_kpl_snapshot_row(row) for row in _rows_from_payload(payload)]
            ts = payload.get("time") if isinstance(payload, dict) else None
            if not ts and rows:
                ts = rows[0].get("ts") or rows[0].get("time")
            return _result_ok(kind, rows, payload, started_at, ts=ts)
        except Exception as exc:
            last_error = exc
            logger.warning(
                "relay_kpl_snapshot_batch_attempt_failed",
                extra={
                    "kind": kind,
                    "attempt": attempt,
                    "max_attempts": KPL_SNAPSHOT_MAX_ATTEMPTS,
                    "codes_count": len(codes),
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
    assert last_error is not None
    return _relay_error_result(kind, "fetch_failed", error=last_error, attempts=KPL_SNAPSHOT_MAX_ATTEMPTS)


def fetch_relay_fundflow_batch(
    ts_codes: list[str],
    *,
    post=requests.post,
    base_url: Optional[str] = None,
    timeout: int | float = DEFAULT_TIMEOUT_SECONDS,
) -> RelayFetchResultData:
    kind = "fundflow"
    codes = [relay_code(ts_code) for ts_code in ts_codes if relay_code(ts_code)]
    if not codes:
        return RelayFetchResult.missing(kind, "empty_codes")

    started_at = perf_counter()
    try:
        url = f"{_base_url_or_default(base_url)}/api/fundflow/batch"
        response = post(url, json={"codes": codes}, headers=relay_headers(), timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        rows = [_normalize_fundflow_row(row) for row in _rows_from_payload(payload)]
        ts = payload.get("time") if isinstance(payload, dict) else None
        if ts:
            for row in rows:
                row.setdefault("ts", ts)
        if not ts and rows:
            ts = rows[0].get("ts") or rows[0].get("time")
        return _result_ok(kind, rows, payload, started_at, ts=ts)
    except Exception as exc:
        logger.warning(
            "relay_fundflow_batch_failed",
            extra={
                "kind": kind,
                "codes_count": len(codes),
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        )
        return _relay_error_result(kind, "fetch_failed", error=exc, attempts=1)


def missing_context(kind: str, reason: str) -> RelayFetchResultData:
    return RelayFetchResult.missing(kind, reason)
