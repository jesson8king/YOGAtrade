#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TATA High-Conviction Attribution Sidecar (evidence-only).

This module is an independent, read-only attribution sidecar. It joins:
  - postclose_attribution_context (东方财富龙虎榜，自动回看最近交易日)
  - get_auction_history             (KPL StockL2History.GetStockBid，自动回退最近交易日)

for every ts_code in the authoritative high-conviction pool of a given signal
date, and writes an attribution evidence artifact.

Hard guarantees (read these before touching this file):

  1. Does NOT call into `tata_high_conviction_truth_resolver`.
  2. Does NOT modify `tata_high_conviction_daily.py` or
     `tata_high_conviction_postclose_runner.py`.
  3. Does NOT compute or emit `hit_3pct_*`, `hit_5pct_*`, `stop_2pct_*`,
     `truth_status`, `entry_price`, or any truth-layer field.
  4. Does NOT change any existing `truth_status` value of any candidate.
  5. Passes `validate_no_trading_payload` from
     `tata_high_conviction_contracts`. All MUST_BE_FALSE_FIELDS stay False.
  6. Pure attribution layer: explains "竞价能量 + 龙虎榜归因", NOT what to
     do next. AI-prompt allowed; production action NOT allowed.

CLI:
    python tata_high_conviction_attribution_sidecar.py build [--date YYYYMMDD] [--write]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
OUTPUT_PATH = BASE_PATH / "output"
LOG_PATH = BASE_PATH / "logs"

if str(BASE_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_PATH))

from tata_high_conviction_contracts import (
    HighConvictionContractError,
    validate_no_trading_payload,
)
from yoga_three_line_contracts import (
    append_jsonl,
    normalize_code,
    normalize_ts_code,
    today_key,
    write_json,
)


SCHEMA_VERSION = "tata_high_conviction_attribution_sidecar_v1"
PROJECT_NAME = "TATA High-Conviction Attribution Sidecar"

AUCTION_HISTORY_LOOKBACK_DAYS = 5
LHB_PER_STOCK_LOOKBACK_DAYS = 30
LHB_DAILY_BOARD_LOOKBACK_DAYS = 6  # 当天没有自动回看最近 6 个自然日

JsonObject = dict[str, Any]


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build TATA high-conviction attribution sidecar evidence.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=False, help="Signal date YYYYMMDD or 'today'.")
    parser.add_argument("--write", action="store_true", help="Persist outputs to track/ and output/.")
    return parser.parse_args(list(argv))


def normalize_date(value: str) -> str:
    if value == "today":
        return today_key()
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or 'today': value={value!r}")


def compact_to_iso(compact: str) -> str:
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return compact


def shift_compact(compact: str, offset_days: int) -> str:
    base = dt.datetime.strptime(compact, "%Y%m%d").date()
    return (base + dt.timedelta(days=offset_days)).strftime("%Y%m%d")


def artifact_ref(path: Path) -> str:
    try:
        return str(path.relative_to(BASE_PATH))
    except ValueError:
        return str(path)


def read_json_safely(path: Path) -> JsonObject:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


# ---------------------------------------------------------------------------
# Pool loader
# ---------------------------------------------------------------------------

def load_high_conviction_pool(signal_date: str) -> tuple[list[JsonObject], str, JsonObject]:
    """Load the authoritative pool list for signal_date.

    Returns (pool_rows, source_label, raw_pool_payload).
    """
    pool_path = TRACK_PATH / f"high_conviction_pool_{signal_date}.json"
    pool_payload = read_json_safely(pool_path)
    pool_rows = pool_payload.get("high_conviction_pool", [])
    if isinstance(pool_rows, list) and pool_rows:
        normalized = [row for row in pool_rows if isinstance(row, dict)]
        return normalized, artifact_ref(pool_path), pool_payload

    registry_path = TRACK_PATH / f"high_conviction_candidate_registry_{signal_date}.json"
    registry_payload = read_json_safely(registry_path)
    registry_pool = registry_payload.get("high_conviction_pool", [])
    if isinstance(registry_pool, list) and registry_pool:
        normalized = [row for row in registry_pool if isinstance(row, dict)]
        return normalized, artifact_ref(registry_path) + ":registry_fallback", registry_payload
    return [], "empty_pool", {}


# ---------------------------------------------------------------------------
# Auction-history evidence (via KPL)
# ---------------------------------------------------------------------------

def build_kpl_client_lazy() -> Any:
    """Lazily build a KaipanlaClient; never crash this sidecar if KPL is unavailable."""
    try:
        from kaipanla_client import KaipanlaClient  # local import to keep sidecar standalone
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    try:
        client = KaipanlaClient(str(BASE_PATH / "config.json"))
        # Tight timeouts so sidecar never blocks nightly chain
        client._cfg["timeout"] = min(int(client._cfg.get("timeout", 22)), 8)  # noqa: SLF001
        client._cfg["max_retries"] = min(int(client._cfg.get("max_retries", 4)), 1)  # noqa: SLF001
        return client, ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def auction_history_payload_has_rows(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    bid = payload.get("bid") or payload.get("Bid")
    return isinstance(bid, list) and len(bid) > 0


def probe_auction_history(client: Any, code6: str, signal_date: str) -> JsonObject:
    """Try get_auction_history on signal_date, fall back up to 5 prior natural days."""
    if client is None or not code6:
        return {
            "available": False,
            "source": "kpl_get_auction_history",
            "queried_stock_id": code6,
            "queried_day": signal_date,
            "row_container": "",
            "bid_row_count": 0,
            "errcode": "",
            "downgrade_reason": "kpl_client_unavailable",
        }
    candidate_days = [signal_date]
    for offset in range(1, AUCTION_HISTORY_LOOKBACK_DAYS + 1):
        candidate_days.append(shift_compact(signal_date, -offset))
    last_errcode = ""
    for day in candidate_days:
        try:
            payload = client.get_auction_history(code6, day)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "source": "kpl_get_auction_history",
                "queried_stock_id": code6,
                "queried_day": day,
                "row_container": "",
                "bid_row_count": 0,
                "errcode": "",
                "downgrade_reason": f"exception:{type(exc).__name__}",
            }
        if isinstance(payload, dict):
            errcode = payload.get("errcode") or payload.get("ErrCode") or ""
            if errcode:
                last_errcode = str(errcode)
            if auction_history_payload_has_rows(payload):
                bid_rows = payload.get("bid") if isinstance(payload.get("bid"), list) else payload.get("Bid", [])
                return {
                    "available": True,
                    "source": "kpl_get_auction_history",
                    "queried_stock_id": code6,
                    "queried_day": day,
                    "row_container": "bid" if isinstance(payload.get("bid"), list) else "Bid",
                    "bid_row_count": len(bid_rows) if isinstance(bid_rows, list) else 0,
                    "errcode": "",
                    "downgrade_reason": "",
                }
    return {
        "available": False,
        "source": "kpl_get_auction_history",
        "queried_stock_id": code6,
        "queried_day": signal_date,
        "row_container": "",
        "bid_row_count": 0,
        "errcode": last_errcode,
        "downgrade_reason": "no_hit_within_lookback_window",
    }


# ---------------------------------------------------------------------------
# Dragon-Tiger Board evidence (via a-stock-data sidecar)
# ---------------------------------------------------------------------------

def import_a_stock_sidecar() -> tuple[Any, str]:
    try:
        import yoga_data_port_adapters_a_stock_sidecar as sidecar  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    return sidecar, ""


def probe_dragon_tiger_board(sidecar_module: Any, code6: str, signal_date: str) -> JsonObject:
    if sidecar_module is None or not code6:
        return {
            "available": False,
            "source": "eastmoney_dragon_tiger_board",
            "queried_stock_code": code6,
            "queried_anchor_date": signal_date,
            "lookback_days": LHB_PER_STOCK_LOOKBACK_DAYS,
            "record_count": 0,
            "latest_lhb_date": "",
            "top_reason": "",
            "institution_net_wan": 0.0,
            "downgrade_reason": "a_stock_sidecar_unavailable",
        }
    try:
        payload = sidecar_module.dragon_tiger_board(code6, compact_to_iso(signal_date), LHB_PER_STOCK_LOOKBACK_DAYS)
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "source": "eastmoney_dragon_tiger_board",
            "queried_stock_code": code6,
            "queried_anchor_date": signal_date,
            "lookback_days": LHB_PER_STOCK_LOOKBACK_DAYS,
            "record_count": 0,
            "latest_lhb_date": "",
            "top_reason": "",
            "institution_net_wan": 0.0,
            "downgrade_reason": f"exception:{type(exc).__name__}",
        }
    if not isinstance(payload, dict):
        return {
            "available": False,
            "source": "eastmoney_dragon_tiger_board",
            "queried_stock_code": code6,
            "queried_anchor_date": signal_date,
            "lookback_days": LHB_PER_STOCK_LOOKBACK_DAYS,
            "record_count": 0,
            "latest_lhb_date": "",
            "top_reason": "",
            "institution_net_wan": 0.0,
            "downgrade_reason": "non_dict_payload",
        }
    records = payload.get("records", [])
    institution = payload.get("institution", {}) if isinstance(payload.get("institution"), dict) else {}
    record_count = len(records) if isinstance(records, list) else 0
    latest_date = ""
    top_reason = ""
    if isinstance(records, list) and records:
        latest_date = str(records[0].get("date", ""))
        top_reason = str(records[0].get("reason", ""))
    return {
        "available": record_count > 0,
        "source": "eastmoney_dragon_tiger_board",
        "queried_stock_code": code6,
        "queried_anchor_date": signal_date,
        "lookback_days": LHB_PER_STOCK_LOOKBACK_DAYS,
        "record_count": record_count,
        "latest_lhb_date": latest_date,
        "top_reason": top_reason,
        "institution_net_wan": float(institution.get("net_amt_wan", 0.0) or 0.0),
        "downgrade_reason": "" if record_count > 0 else "no_lhb_records_in_lookback",
    }


def probe_daily_dragon_tiger(sidecar_module: Any, signal_date: str) -> JsonObject:
    if sidecar_module is None:
        return {
            "available": False,
            "source": "eastmoney_daily_dragon_tiger",
            "resolved_trade_date": signal_date,
            "lookback_natural_days": LHB_DAILY_BOARD_LOOKBACK_DAYS,
            "total_records": 0,
            "top_stock_name": "",
            "top_net_buy_wan": 0.0,
            "downgrade_reason": "a_stock_sidecar_unavailable",
        }
    # 自动回看最近 6 个自然日找到第一条有 LHB 的日期
    for offset in range(0, LHB_DAILY_BOARD_LOOKBACK_DAYS + 1):
        compact_day = shift_compact(signal_date, -offset)
        iso_day = compact_to_iso(compact_day)
        try:
            payload = sidecar_module.daily_dragon_tiger(iso_day)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "source": "eastmoney_daily_dragon_tiger",
                "resolved_trade_date": compact_day,
                "lookback_natural_days": LHB_DAILY_BOARD_LOOKBACK_DAYS,
                "total_records": 0,
                "top_stock_name": "",
                "top_net_buy_wan": 0.0,
                "downgrade_reason": f"exception:{type(exc).__name__}",
            }
        if not isinstance(payload, dict):
            continue
        total_records = int(payload.get("total_records", 0) or 0)
        if total_records > 0:
            stocks = payload.get("stocks", [])
            top_name = ""
            top_net_buy = 0.0
            if isinstance(stocks, list) and stocks and isinstance(stocks[0], dict):
                top_name = str(stocks[0].get("name", ""))
                try:
                    top_net_buy = float(stocks[0].get("net_buy_wan", 0.0) or 0.0)
                except (TypeError, ValueError):
                    top_net_buy = 0.0
            return {
                "available": True,
                "source": "eastmoney_daily_dragon_tiger",
                "resolved_trade_date": compact_day,
                "lookback_natural_days": LHB_DAILY_BOARD_LOOKBACK_DAYS,
                "total_records": total_records,
                "top_stock_name": top_name,
                "top_net_buy_wan": top_net_buy,
                "downgrade_reason": "" if offset == 0 else f"fell_back_{offset}_natural_days",
            }
    return {
        "available": False,
        "source": "eastmoney_daily_dragon_tiger",
        "resolved_trade_date": signal_date,
        "lookback_natural_days": LHB_DAILY_BOARD_LOOKBACK_DAYS,
        "total_records": 0,
        "top_stock_name": "",
        "top_net_buy_wan": 0.0,
        "downgrade_reason": "no_lhb_within_lookback_window",
    }


# ---------------------------------------------------------------------------
# Row builder
# ---------------------------------------------------------------------------

def build_attribution_row(
    pool_row: JsonObject,
    signal_date: str,
    kpl_client: Any,
    sidecar_module: Any,
) -> JsonObject:
    ts_code = normalize_ts_code(pool_row.get("ts_code") or pool_row.get("code"))
    code6 = normalize_code(ts_code) if ts_code else ""
    name = str(pool_row.get("name") or "")
    auction = probe_auction_history(kpl_client, code6, signal_date)
    lhb_stock = probe_dragon_tiger_board(sidecar_module, code6, signal_date)
    return {
        "ts_code": ts_code,
        "code": code6,
        "name": name,
        "signal_date": signal_date,
        "in_pool": True,
        # Attribution-only evidence; explicitly NOT truth-layer fields.
        "auction_evidence": auction,
        "lhb_stock_evidence": lhb_stock,
        "attribution_summary_text": render_row_summary(name or code6, auction, lhb_stock),
        # Contract knobs
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "production_push_changed": False,
        "trading_instruction_generated": False,
        "prediction_success_claimed": False,
        "modifies_truth_status": False,
    }


def render_row_summary(name_or_code: str, auction: JsonObject, lhb_stock: JsonObject) -> str:
    parts: list[str] = []
    if auction.get("available"):
        parts.append(
            f"竞价证据@{auction.get('queried_day')}: bid={auction.get('bid_row_count', 0)}"
        )
    else:
        reason = auction.get("downgrade_reason") or "unavailable"
        parts.append(f"竞价证据缺失: {reason}")
    if lhb_stock.get("available"):
        parts.append(
            f"近{LHB_PER_STOCK_LOOKBACK_DAYS}日龙虎榜: 上榜{lhb_stock.get('record_count', 0)}次, 最近{lhb_stock.get('latest_lhb_date', '')}, "
            f"机构净额{lhb_stock.get('institution_net_wan', 0.0):.1f}万, 顶部原因「{lhb_stock.get('top_reason', '')}」"
        )
    else:
        reason = lhb_stock.get("downgrade_reason") or "unavailable"
        parts.append(f"近{LHB_PER_STOCK_LOOKBACK_DAYS}日龙虎榜缺失: {reason}")
    return f"[{name_or_code}] " + " | ".join(parts)


# ---------------------------------------------------------------------------
# Payload builder
# ---------------------------------------------------------------------------

def build_payload(signal_date: str) -> JsonObject:
    pool_rows, pool_source, _pool_payload = load_high_conviction_pool(signal_date)
    kpl_client, kpl_error = build_kpl_client_lazy()
    sidecar_module, sidecar_error = import_a_stock_sidecar()
    market_lhb = probe_daily_dragon_tiger(sidecar_module, signal_date)

    rows: list[JsonObject] = []
    for pool_row in pool_rows:
        rows.append(build_attribution_row(pool_row, signal_date, kpl_client, sidecar_module))

    summary = {
        "pool_source": pool_source,
        "pool_row_count": len(pool_rows),
        "row_count": len(rows),
        "auction_evidence_available_count": sum(
            1 for row in rows if isinstance(row.get("auction_evidence"), dict) and row["auction_evidence"].get("available")
        ),
        "lhb_stock_evidence_available_count": sum(
            1 for row in rows if isinstance(row.get("lhb_stock_evidence"), dict) and row["lhb_stock_evidence"].get("available")
        ),
        "market_lhb_available": bool(market_lhb.get("available")),
        "kpl_client_available": kpl_client is not None,
        "a_stock_sidecar_available": sidecar_module is not None,
        "kpl_client_error": kpl_error,
        "a_stock_sidecar_error": sidecar_error,
        "evidence_only": True,
        "modifies_truth_status": False,
        "prediction_success_claimed": False,
    }

    payload: JsonObject = {
        "schema_version": SCHEMA_VERSION,
        "project_name": PROJECT_NAME,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "read_only": True,
        "manual_decision_only": True,
        "auto_trade_eligible": False,
        "trading_chain_connected": False,
        "production_push_changed": False,
        "trading_instruction_generated": False,
        "prediction_success_claimed": False,
        "evidence_only": True,
        "data_policy": {
            "is_attribution_evidence_only": True,
            "modifies_truth_status": False,
            "writes_to_truth_resolution_artifact": False,
            "computes_hit_or_stop_fields": False,
            "production_push_changed": False,
            "trading_instruction_generated": False,
            "sources": [
                "kpl_get_auction_history",
                "eastmoney_dragon_tiger_board",
                "eastmoney_daily_dragon_tiger",
            ],
        },
        "input_pool_source": pool_source,
        "market_lhb_evidence": market_lhb,
        "summary": summary,
        "rows": rows,
    }
    validate_no_trading_payload(payload)
    return payload


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def write_payload(payload: JsonObject) -> JsonObject:
    validate_no_trading_payload(payload)
    signal_date = str(payload["signal_date"])
    dated_path = TRACK_PATH / f"high_conviction_attribution_sidecar_{signal_date}.json"
    latest_path = TRACK_PATH / "high_conviction_attribution_sidecar_latest.json"
    write_json(dated_path, payload)
    write_json(latest_path, payload)
    return {"dated": str(dated_path), "latest": str(latest_path)}


def render_markdown(payload: JsonObject) -> str:
    signal_date = str(payload.get("signal_date") or "")
    rows = payload.get("rows", []) if isinstance(payload.get("rows"), list) else []
    summary = payload.get("summary", {}) if isinstance(payload.get("summary"), dict) else {}
    market_lhb = payload.get("market_lhb_evidence", {}) if isinstance(payload.get("market_lhb_evidence"), dict) else {}
    lines: list[str] = []
    lines.append(f"# High-Conviction Attribution Sidecar {signal_date}")
    lines.append("")
    lines.append(f"生成时间：{payload.get('generated_at', '')}")
    lines.append("")
    lines.append("> 本文件为 evidence-only 归因旁路，不修改 truth_resolution，不计算 hit/stop。")
    lines.append("")
    lines.append("## 1. 概览")
    lines.append("")
    lines.append(f"- pool 来源：`{summary.get('pool_source', '')}`")
    lines.append(f"- pool 候选数：{summary.get('pool_row_count', 0)}")
    lines.append(f"- 竞价证据命中：{summary.get('auction_evidence_available_count', 0)}")
    lines.append(f"- 个股龙虎榜命中：{summary.get('lhb_stock_evidence_available_count', 0)}")
    lines.append(f"- 大盘龙虎榜命中：{'是' if summary.get('market_lhb_available') else '否'}")
    lines.append(f"- KPL 客户端可用：{'是' if summary.get('kpl_client_available') else '否'}")
    lines.append(f"- a-stock-data 可用：{'是' if summary.get('a_stock_sidecar_available') else '否'}")
    lines.append("")
    lines.append("## 2. 大盘龙虎榜")
    lines.append("")
    if market_lhb.get("available"):
        lines.append(
            f"- 解析到的交易日：`{market_lhb.get('resolved_trade_date', '')}`（"
            f"{market_lhb.get('downgrade_reason') or '当日命中'}）"
        )
        lines.append(f"- 上榜总条数：{market_lhb.get('total_records', 0)}")
        lines.append(
            f"- 龙头：{market_lhb.get('top_stock_name', '')}，净买入 {market_lhb.get('top_net_buy_wan', 0.0):.1f} 万"
        )
    else:
        lines.append(f"- 不可用：{market_lhb.get('downgrade_reason', 'unavailable')}")
    lines.append("")
    lines.append("## 3. 池内候选归因证据")
    lines.append("")
    if not rows:
        lines.append("- 当前 pool 为空，无个股归因证据可挂载。")
    else:
        for row in rows:
            lines.append(f"### {row.get('name', '')} ({row.get('ts_code', '')})")
            lines.append("")
            lines.append(f"- {row.get('attribution_summary_text', '')}")
            auction = row.get("auction_evidence", {}) if isinstance(row.get("auction_evidence"), dict) else {}
            lhb_stock = row.get("lhb_stock_evidence", {}) if isinstance(row.get("lhb_stock_evidence"), dict) else {}
            lines.append(
                f"- 竞价: available={auction.get('available')}, queried_day={auction.get('queried_day')}, "
                f"bid_row_count={auction.get('bid_row_count', 0)}"
            )
            lines.append(
                f"- 龙虎榜: available={lhb_stock.get('available')}, record_count={lhb_stock.get('record_count', 0)}, "
                f"latest={lhb_stock.get('latest_lhb_date', '')}"
            )
            lines.append("")
    lines.append("## 4. 边界声明")
    lines.append("")
    lines.append("- 本文件 evidence-only，挂在 review/解释层，不修改任何 `truth_status`。")
    lines.append("- 不写 hit_3pct / hit_5pct / stop_2pct 任何字段。")
    lines.append("- `data_policy.uses_data_harbor_for_truth` 没有变；truth_resolver 仍按原契约。")
    return "\n".join(lines) + "\n"


def write_markdown(payload: JsonObject) -> str:
    signal_date = str(payload["signal_date"])
    md_path = OUTPUT_PATH / f"high_conviction_attribution_sidecar_{signal_date}.md"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    return str(md_path)


def append_log(payload: JsonObject) -> str:
    log_path = LOG_PATH / "high_conviction_attribution_sidecar.jsonl"
    minimal = {
        "generated_at": payload.get("generated_at"),
        "signal_date": payload.get("signal_date"),
        "summary": payload.get("summary"),
    }
    append_jsonl(log_path, minimal)
    return str(log_path)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    requested_date = args.date or "today"
    signal_date = normalize_date(requested_date)
    try:
        payload = build_payload(signal_date)
    except HighConvictionContractError as exc:
        sys.stderr.write(f"contract_validation_failed: {exc}\n")
        return 2
    if args.write:
        written = write_payload(payload)
        written["markdown"] = write_markdown(payload)
        written["log"] = append_log(payload)
        payload["written_paths"] = written
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
