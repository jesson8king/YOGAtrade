#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the read-only TATA manual review board daily chain."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
REQUIRED_PHASE3_DATES = 3
DAILY_REVIEW_PATTERN = re.compile(r"data_harbor_daily_review_(\d{8})\.json$")
EARLIEST_SAFE_TODAY_HOUR = 20
EARLIEST_SAFE_TODAY_MINUTE = 50


class TATAManualReviewBoardDailyError(RuntimeError):
    """Raised when the daily read-only chain cannot be built safely."""


def normalize_date(value: str) -> str:
    if value == "today":
        return dt.datetime.now().strftime("%Y%m%d")
    if re.fullmatch(r"\d{8}", value):
        return value
    raise ValueError(f"date must be YYYYMMDD or today: value={value!r}")


def ensure_today_ready(requested_date: str, target_date: str) -> None:
    if requested_date != "today":
        return
    now = dt.datetime.now()
    safe_time = dt.time(EARLIEST_SAFE_TODAY_HOUR, EARLIEST_SAFE_TODAY_MINUTE)
    if now.date().strftime("%Y%m%d") != target_date:
        raise TATAManualReviewBoardDailyError(
            f"today resolution drifted: now_date={now.date().strftime('%Y%m%d')}, target_date={target_date}"
        )
    if now.weekday() >= 5:
        raise TATAManualReviewBoardDailyError(
            f"today target not allowed on non-trading weekday slot: target_date={target_date}, weekday={now.weekday()}"
        )
    if now.time() < safe_time:
        raise TATAManualReviewBoardDailyError(
            "today target not ready for post-close full chain: "
            f"target_date={target_date}, now={now.strftime('%Y-%m-%d %H:%M:%S')}, "
            f"earliest_safe_local_time={safe_time.strftime('%H:%M')}, "
            "required_upstream_window=data_harbor_daily_review_refresh(20:30)+"
            "data_harbor_55_analysis(20:35)+data_harbor_ai_accuracy_report(20:42)"
        )


def resolve_base_path(value: str | None) -> Path:
    if value:
        return Path(value).resolve()
    return BASE_PATH.resolve()


def extract_daily_review_dates(base_path: Path, target_date: str) -> list[str]:
    track_path = base_path / "track"
    dates: list[str] = []
    for path in sorted(track_path.glob("data_harbor_daily_review_*.json")):
        match = DAILY_REVIEW_PATTERN.fullmatch(path.name)
        if match is None:
            continue
        trade_date = match.group(1)
        if trade_date <= target_date:
            dates.append(trade_date)
    return dates


def recent_phase3_dates(base_path: Path, target_date: str) -> list[str]:
    dates = extract_daily_review_dates(base_path, target_date)
    if target_date not in dates:
        raise TATAManualReviewBoardDailyError(
            f"target daily review missing after refresh build: date={target_date}"
        )
    unique_dates = sorted(set(dates))
    if len(unique_dates) < REQUIRED_PHASE3_DATES:
        raise TATAManualReviewBoardDailyError(
            f"insufficient daily review history for Phase 3: required={REQUIRED_PHASE3_DATES}, dates={unique_dates}"
        )
    return unique_dates[-REQUIRED_PHASE3_DATES:]


def run_step(base_path: Path, label: str, argv: Sequence[str]) -> None:
    result = subprocess.run(
        list(argv),
        cwd=str(base_path),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return
    stdout = result.stdout.strip()
    stderr = result.stderr.strip()
    raise TATAManualReviewBoardDailyError(
        f"{label} failed: exit_code={result.returncode}, stdout={stdout!r}, stderr={stderr!r}"
    )


def summarize_failed_acceptance_checks(payload: dict[str, object]) -> str:
    day_entries = payload.get("days")
    if not isinstance(day_entries, list):
        return "checks unavailable"
    failures: list[str] = []
    for entry in day_entries:
        if not isinstance(entry, dict):
            continue
        trade_date = str(entry.get("date", "unknown"))
        checks = entry.get("checks")
        if not isinstance(checks, list):
            continue
        for check in checks:
            if not isinstance(check, dict):
                continue
            if check.get("passed") is True:
                continue
            failures.append(
                f"{trade_date}:{str(check.get('name', 'unknown'))}={str(check.get('detail', ''))}"
            )
    if not failures:
        return "checks unavailable"
    return "; ".join(failures[:10])


def require_acceptance_pass(base_path: Path, relative_path: str, label: str) -> None:
    path = base_path / relative_path
    if not path.exists():
        raise TATAManualReviewBoardDailyError(f"{label} missing: path={path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TATAManualReviewBoardDailyError(f"{label} must be object: path={path}")
    overall_status = str(payload.get("overall_status", ""))
    if overall_status != "PASS":
        raise TATAManualReviewBoardDailyError(
            f"{label} must be PASS: actual={overall_status or 'missing'}, "
            f"failed_checks={summarize_failed_acceptance_checks(payload)}"
        )


def build_chain(base_path: Path, target_date: str) -> dict[str, object]:
    python = sys.executable

    run_step(
        base_path,
        "data_harbor_daily_review_refresh",
        (
            python,
            "yoga_data_harbor_daily_review.py",
            "build",
            "--date",
            target_date,
            "--stage",
            "refresh",
            "--write",
        ),
    )

    phase3_dates = recent_phase3_dates(base_path, target_date)

    for trade_date in phase3_dates:
        run_step(
            base_path,
            f"tata_runtime_view_{trade_date}",
            (python, "tata_runtime_view.py", "build", "--date", trade_date, "--write"),
        )

    run_step(
        base_path,
        "data_harbor_55_analysis",
        (python, "yoga_data_harbor_55_analysis.py", "build", "--date", target_date, "--write"),
    )
    run_step(
        base_path,
        "data_harbor_ai_accuracy_report",
        (python, "yoga_data_harbor_ai_accuracy_report.py", "build", "--write"),
    )
    run_step(
        base_path,
        "tata_review_view",
        (python, "tata_review_view.py", "build", "--date", target_date, "--write"),
    )
    run_step(
        base_path,
        "tata_phase3_acceptance",
        (
            python,
            "tata_phase3_shadow_acceptance.py",
            "build",
            "--dates",
            ",".join(phase3_dates),
            "--as-of",
            target_date,
            "--base-path",
            str(base_path),
            "--write",
        ),
    )
    run_step(
        base_path,
        "tata_phase4_acceptance",
        (
            python,
            "tata_phase4_review_acceptance.py",
            "build",
            "--dates",
            target_date,
            "--as-of",
            target_date,
            "--write",
        ),
    )
    require_acceptance_pass(
        base_path,
        f"track/tata_v1/tata_phase3_acceptance_{target_date}.json",
        "tata_phase3_acceptance",
    )
    require_acceptance_pass(
        base_path,
        f"track/tata_v1/tata_phase4_acceptance_{target_date}.json",
        "tata_phase4_acceptance",
    )

    phase_commands: tuple[tuple[str, str], ...] = (
        ("tata_phase5_push_profile", "tata_phase5_push_profile.py"),
        ("tata_phase5_push_profile_acceptance", "tata_phase5_push_profile_acceptance.py"),
        ("tata_phase6_dispatch_intent", "tata_phase6_dispatch_intent.py"),
        ("tata_phase6_dispatch_acceptance", "tata_phase6_dispatch_acceptance.py"),
        ("tata_phase7_dispatcher_contract", "tata_phase7_dispatcher_contract.py"),
        ("tata_phase7_dispatcher_acceptance", "tata_phase7_dispatcher_acceptance.py"),
        ("tata_phase8_routing_contract", "tata_phase8_routing_contract.py"),
        ("tata_phase8_routing_acceptance", "tata_phase8_routing_acceptance.py"),
        ("tata_phase9_delivery_discovery", "tata_phase9_delivery_discovery.py"),
        ("tata_phase9_delivery_discovery_acceptance", "tata_phase9_delivery_discovery_acceptance.py"),
        ("tata_phase11_manual_review_board", "tata_phase11_manual_review_board.py"),
        ("tata_phase11_manual_review_board_acceptance", "tata_phase11_manual_review_board_acceptance.py"),
        ("tata_phase11_manual_review_board_view", "tata_phase11_manual_review_board_view.py"),
        ("tata_phase11_manual_review_report_export", "tata_phase11_manual_review_report_export.py"),
    )
    for label, script_name in phase_commands:
        run_step(
            base_path,
            label,
            (python, script_name, "build", "--date", target_date, "--write"),
        )

    # Runner catches its own failures (RUN_FAIL artifact + fangtang notify),
    # so a high-conviction problem never blocks the board chain.
    run_step(
        base_path,
        "high_conviction_postclose_runner",
        (
            python,
            "tata_high_conviction_postclose_runner.py",
            "build",
            "--date",
            target_date,
            "--write",
        ),
    )
    # Evidence-only attribution sidecar runs AFTER postclose_runner so the pool
    # artifact exists; runs BEFORE tata_daily_brief so brief notify can quote it.
    # Hard guarantee: this step does NOT modify truth_resolution; failure here
    # is tolerated and the chain continues.
    try:
        run_step(
            base_path,
            "tata_high_conviction_attribution_sidecar",
            (
                python,
                "tata_high_conviction_attribution_sidecar.py",
                "build",
                "--date",
                target_date,
                "--write",
            ),
        )
    except TATAManualReviewBoardDailyError as exc:
        sys.stderr.write(
            f"tata_high_conviction_attribution_sidecar step failed (evidence-only, non-blocking): {exc}\n"
        )
    run_step(
        base_path,
        "tata_daily_brief",
        (python, "tata_daily_brief.py", "build", "--date", target_date, "--write"),
    )
    run_step(
        base_path,
        "tata_daily_brief_fangtang_notify",
        (
            python,
            "tata_daily_brief_fangtang_notify.py",
            "build",
            "--date",
            target_date,
            "--write",
            "--send",
        ),
    )

    track_path = base_path / "track" / "tata_v1"
    acceptance = json.loads(
        (track_path / f"tata_phase11_manual_review_board_acceptance_{target_date}.json").read_text(encoding="utf-8")
    )
    board = json.loads(
        (track_path / f"tata_phase11_manual_review_board_{target_date}.json").read_text(encoding="utf-8")
    )
    report = json.loads(
        (track_path / f"tata_phase11_manual_review_report_export_{target_date}.json").read_text(encoding="utf-8")
    )

    checks = acceptance.get("day", {}).get("checks", [])
    checks_all_pass = isinstance(checks, list) and all(
        isinstance(item, dict) and item.get("passed") is True for item in checks
    )

    hc_run_path = base_path / "track" / f"high_conviction_daily_run_{target_date}.json"
    hc_summary: dict[str, object] = {}
    if hc_run_path.exists():
        hc_run = json.loads(hc_run_path.read_text(encoding="utf-8"))
        if isinstance(hc_run, dict) and isinstance(hc_run.get("summary"), dict):
            hc_summary = hc_run["summary"]

    return {
        "date": target_date,
        "phase3_dates": phase3_dates,
        "high_conviction_runner_status": str(hc_summary.get("runner_status", "RUN_ARTIFACT_MISSING")),
        "high_conviction_acceptance_status": str(hc_summary.get("acceptance_status", "")),
        "high_conviction_pool_count": hc_summary.get("high_conviction_pool_count"),
        "high_conviction_run_json": str(hc_run_path),
        "phase11_acceptance_overall": acceptance.get("overall_status", ""),
        "phase11_acceptance_checks_all_pass": checks_all_pass,
        "board_summary": board.get("summary", {}),
        "report_row_count": len(report.get("flat_rows", [])),
        "board_json": str(track_path / f"tata_phase11_manual_review_board_{target_date}.json"),
        "board_acceptance_json": str(track_path / f"tata_phase11_manual_review_board_acceptance_{target_date}.json"),
        "board_view_html": str(track_path / f"tata_phase11_manual_review_board_view_{target_date}.html"),
        "report_export_json": str(track_path / f"tata_phase11_manual_review_report_export_{target_date}.json"),
        "report_export_md": str(track_path / f"tata_phase11_manual_review_report_export_{target_date}.md"),
        "report_export_csv": str(track_path / f"tata_phase11_manual_review_report_export_{target_date}.csv"),
        "daily_brief_json": str(track_path / f"tata_daily_brief_{target_date}.json"),
        "daily_brief_md": str(track_path / f"tata_daily_brief_{target_date}.md"),
    }


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the read-only TATA manual review board daily chain.")
    parser.add_argument("command", choices=("build",))
    parser.add_argument("--date", required=True)
    parser.add_argument("--base-path", required=False)
    parser.add_argument("--write", action="store_true")
    return parser.parse_args(list(argv))


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    if not args.write:
        raise SystemExit(
            "usage: tata_phase11_manual_review_board_daily.py build --date YYYYMMDD|today [--base-path PATH] --write"
        )
    requested_date = str(args.date)
    target_date = normalize_date(requested_date)
    ensure_today_ready(requested_date, target_date)
    base_path = resolve_base_path(args.base_path)
    payload = build_chain(base_path, target_date)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
