#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Import broker statement rows into read-only manual execution truth artifacts."""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"

sys.path.insert(0, str(BASE_PATH))

from yoga_three_line_contracts import append_jsonl
from yoga_three_line_contracts import float_value
from yoga_three_line_contracts import normalize_code
from yoga_three_line_contracts import normalize_ts_code
from yoga_three_line_contracts import now_iso
from yoga_three_line_contracts import write_json


SCHEMA_VERSION = "manual_execution_truth_v1"
DEFAULT_SOURCE = "broker_statement_import"
TRADE_ACTIONS = {
    "证券买入": "BUY",
    "买入": "BUY",
    "BUY": "BUY",
    "B": "BUY",
    "证券卖出": "SELL",
    "卖出": "SELL",
    "SELL": "SELL",
    "S": "SELL",
    "股息入账": "CASH_EVENT",
    "CASH_EVENT": "CASH_EVENT",
}


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import broker statement rows into manual execution truth.")
    parser.add_argument("command", choices=("import",))
    parser.add_argument("--input", required=True)
    parser.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument("--tag", default="")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--no-latest", action="store_true")
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--gate-date", default="")
    parser.add_argument("--from-date", default="")
    parser.add_argument("--to-date", default="")
    return parser.parse_args(list(argv))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            data = json.loads(text)
            if not isinstance(data, dict):
                raise TypeError(f"jsonl row must be object: {path}:{line_no}")
            rows.append(data)
    return rows


def read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def raw_value(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def parse_int(value: str) -> int:
    text = value.strip().replace(",", "")
    if not text:
        return 0
    return int(float(text))


def normalize_action(value: str) -> str:
    action = TRADE_ACTIONS.get(value.strip().upper()) or TRADE_ACTIONS.get(value.strip())
    if action is None:
        raise ValueError(f"unsupported broker action: {value}")
    return action


def trade_date_from_time(date_text: str, time_text: str) -> str:
    date_key = date_text.strip().replace("-", "")
    if len(date_key) != 8 or not date_key.isdigit():
        raise ValueError(f"invalid trade date: {date_text}")
    if not time_text.strip():
        return date_key
    return date_key


def signed_quantity(action: str, quantity: int) -> int:
    if action == "SELL":
        return -abs(quantity)
    if action == "BUY":
        return abs(quantity)
    return 0


def manual_truth_row(row: dict[str, Any], source: str) -> dict[str, Any]:
    date_text = raw_value(row, ("date", "trade_date", "日期"))
    time_text = raw_value(row, ("time", "trade_time", "成交时间", "时间"))
    code = normalize_code(raw_value(row, ("code", "ts_code", "证券代码", "股票代码")))
    if not code:
        raise ValueError(f"missing code in row: {row}")
    name = raw_value(row, ("name", "证券名称", "股票名称"))
    action_text = raw_value(row, ("action", "业务名称", "操作", "买卖方向"))
    action = normalize_action(action_text)
    quantity = abs(parse_int(raw_value(row, ("quantity", "成交数量", "数量", "shares"))))
    price = float_value(raw_value(row, ("price", "成交价格", "价格")))
    amount = float_value(raw_value(row, ("amount", "成交金额", "金额")))
    sequence = raw_value(row, ("sequence", "流水号", "合同编号", "broker_sequence"))
    trade_date = trade_date_from_time(date_text, time_text)
    timestamp = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} {time_text}" if time_text else ""
    filled = action in {"BUY", "SELL"} and quantity > 0
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "trade_date": trade_date,
        "source": source,
        "strategy_line": "broker_statement_import",
        "ts_code": normalize_ts_code(code),
        "code": code,
        "name": name,
        "reported_action": action,
        "reported_style": action_text,
        "manual_execution_truth": {
            "attempted": action in {"BUY", "SELL"},
            "attempt_time": timestamp if action in {"BUY", "SELL"} else "",
            "attempt_price": price if action in {"BUY", "SELL"} else None,
            "order_type": "broker_statement_trade" if action in {"BUY", "SELL"} else "broker_statement_cash_event",
            "filled": filled,
            "fill_time": timestamp if filled else "",
            "fill_price": price if filled else None,
            "fill_ratio": 1.0 if filled else None,
            "quantity": quantity,
            "signed_quantity": signed_quantity(action, quantity),
            "capital_used": amount,
            "broker_sequence": sequence,
            "manual_note": "Imported from broker statement structured input.",
        },
        "read_only": True,
        "production_behavior_changed": False,
        "trading_chain_connected": False,
        "positions_json_updated": False,
    }


def output_path(trade_date: str, tag: str) -> Path:
    suffix = f"_{tag}" if tag else ""
    return TRACK_PATH / f"manual_execution_truth_{trade_date}{suffix}.jsonl"


def write_rows(rows: list[dict[str, Any]], tag: str, write_latest: bool) -> dict[str, Any]:
    by_date: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_date.setdefault(str(row["trade_date"]), []).append(row)
    outputs: dict[str, str] = {}
    for trade_date, dated_rows in sorted(by_date.items()):
        path = output_path(trade_date, tag)
        path.unlink(missing_ok=True)
        for row in dated_rows:
            append_jsonl(path, row)
        outputs[trade_date] = str(path)
    latest = rows[-1] if rows and write_latest else {}
    if latest:
        write_json(TRACK_PATH / "manual_execution_truth_latest.json", latest)
    return {"outputs": outputs, "latest": str(TRACK_PATH / "manual_execution_truth_latest.json") if latest else ""}


def action_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        action = str(row.get("reported_action", ""))
        counts[action] = counts.get(action, 0) + 1
    return dict(sorted(counts.items()))


def run_checked(args: list[str]) -> None:
    result = subprocess.run(args, cwd=str(BASE_PATH), check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(args)}\nstdout={result.stdout}\nstderr={result.stderr}")


def rebuild_artifacts(dates: list[str], gate_date: str, from_date: str, to_date: str) -> None:
    for trade_date in sorted(set(dates)):
        run_checked([sys.executable, "yoga_truth_ledger.py", "build", "--date", trade_date, "--write"])
    if from_date and to_date:
        run_checked([
            sys.executable,
            "yoga_truth_ledger.py",
            "build",
            "--from-date",
            from_date,
            "--to-date",
            to_date,
            "--write",
        ])
    if gate_date:
        run_checked([sys.executable, "yoga_three_line_adjudication_backtest.py", "build", "--date", gate_date, "--write"])


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    input_path = Path(str(args.input)).expanduser()
    raw_rows = read_csv(input_path) if str(args.format) == "csv" else read_jsonl(input_path)
    rows = [manual_truth_row(row, str(args.source)) for row in raw_rows]
    dates = sorted({str(row["trade_date"]) for row in rows})
    outputs: dict[str, Any] = {}
    if bool(args.write):
        outputs = write_rows(rows, str(args.tag), not bool(args.no_latest))
    if bool(args.rebuild):
        rebuild_artifacts(dates, str(args.gate_date), str(args.from_date), str(args.to_date))
    summary = {
        "row_count": len(rows),
        "trade_dates": dates,
        "action_counts": action_counts(rows),
        "read_only": True,
        "trading_chain_connected": False,
        "outputs": outputs,
    }
    print(json.dumps({"ok": True, "summary": summary}, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
