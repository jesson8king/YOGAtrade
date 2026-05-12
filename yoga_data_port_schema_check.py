#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validate the read-only YOGA data port contract against local track artifacts.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from typing import List, Tuple

from yoga_data_port_adapters_track import build_data_port_status
from yoga_data_port_registry import validate_registry


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def parse_args(argv: List[str]) -> Tuple[str, str]:
    if len(argv) == 2 and argv[1] == "check":
        return "check", today_compact()
    if len(argv) == 4 and argv[1] == "check" and argv[2] == "--date":
        report_date = argv[3]
        if not re.fullmatch(r"\d{8}", report_date):
            raise ValueError("--date must use YYYYMMDD format")
        return "check", report_date
    raise ValueError("usage: python3 yoga_data_port_schema_check.py check [--date YYYYMMDD]")


def run_check(report_date: str) -> int:
    registry_errors = validate_registry()
    status = build_data_port_status(report_date)
    errors = registry_errors + list(status.get("errors", []))
    payload = {
        "ok": not errors,
        "report_date": report_date,
        "registry_error_count": len(registry_errors),
        "status": status,
        "errors": errors,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


def main(argv: List[str]) -> int:
    command, report_date = parse_args(argv)
    if command == "check":
        return run_check(report_date)
    raise ValueError(f"unsupported command: {command}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
