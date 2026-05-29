#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Guard the nightly S7 catalyst_hunter source artifact."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


BASE_PATH = Path(os.environ.get("YOGA_BASE_PATH", Path(__file__).resolve().parent))
TRACK_PATH = BASE_PATH / "track"
LOG_PATH = BASE_PATH / "logs" / "s7_catalyst_guard.jsonl"
PYTHON = os.environ.get("YOGA_PYTHON", sys.executable)


@dataclass(frozen=True)
class GuardDecision:
    date_key: str
    output_path: Path
    existed_before: bool
    rerun_attempted: bool
    rerun_returncode: int | None
    status: str
    candidate_count: int | None
    reason: str


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify and optionally backfill S7 catalyst_hunter output.")
    parser.add_argument("--date", required=False, default="")
    parser.add_argument("--backfill-missing", action="store_true")
    parser.add_argument("--backfill-empty", action="store_true")
    parser.add_argument("--push", action="store_true")
    return parser.parse_args(argv)


def today_key() -> str:
    return datetime.now().strftime("%Y%m%d")


def read_artifact(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)
    if not isinstance(data, dict):
        raise TypeError(f"artifact root must be object: {path}")
    return data


def read_candidate_count(path: Path) -> int | None:
    if not path.exists():
        return None
    data = read_artifact(path)
    candidates = data.get("candidates", [])
    if not isinstance(candidates, list):
        raise TypeError(f"artifact candidates must be list: {path}")
    return len(candidates)


def run_s7_catalyst(date_key: str, push_enabled: bool) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["YOGA_BASE_PATH"] = str(BASE_PATH)
    env["PYTHONUNBUFFERED"] = "1"
    command = [PYTHON, "strategy_s7_catalyst.py", "--date", date_key, "--backfill"]
    if push_enabled:
        command.append("--push")
    return subprocess.run(
        command,
        cwd=str(BASE_PATH),
        env=env,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )


def write_guard_event(decision: GuardDecision, stdout_tail: str, stderr_tail: str) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "date": decision.date_key,
        "output_path": str(decision.output_path),
        "existed_before": decision.existed_before,
        "rerun_attempted": decision.rerun_attempted,
        "rerun_returncode": decision.rerun_returncode,
        "status": decision.status,
        "candidate_count": decision.candidate_count,
        "reason": decision.reason,
        "stdout_tail": stdout_tail[-2000:],
        "stderr_tail": stderr_tail[-2000:],
    }
    with LOG_PATH.open("a", encoding="utf-8") as file_obj:
        file_obj.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def build_decision(date_key: str, backfill_missing: bool, backfill_empty: bool, push_enabled: bool) -> GuardDecision:
    output_path = TRACK_PATH / f"catalyst_hunter_{date_key}.json"
    existed_before = output_path.exists()
    if existed_before:
        artifact = read_artifact(output_path)
        source_meta = artifact.get("source_meta", {})
        if not isinstance(source_meta, dict):
            raise TypeError(f"artifact source_meta must be object: {output_path}")
        artifact_status = str(source_meta.get("status") or "")
        count = read_candidate_count(output_path)
        if artifact_status == "data_stale":
            return GuardDecision(date_key, output_path, True, False, None, "data_stale", count, "artifact_feature_date_mismatch")
        if count and count > 0:
            return GuardDecision(date_key, output_path, True, False, None, "ok_with_candidates", count, "artifact_exists")
        if not backfill_empty:
            return GuardDecision(date_key, output_path, True, False, None, "empty_candidates", count, "artifact_exists_empty")

    if not backfill_missing and not (existed_before and backfill_empty):
        if existed_before:
            return GuardDecision(date_key, output_path, True, False, None, "empty_candidates", 0, "artifact_exists_empty")
        return GuardDecision(date_key, output_path, False, False, None, "missing", None, "artifact_missing")

    result = run_s7_catalyst(date_key, push_enabled)
    artifact = read_artifact(output_path) if output_path.exists() else {}
    source_meta = artifact.get("source_meta", {}) if artifact else {}
    if artifact and not isinstance(source_meta, dict):
        raise TypeError(f"artifact source_meta must be object: {output_path}")
    artifact_status = str(source_meta.get("status") or "") if isinstance(source_meta, dict) else ""
    count = read_candidate_count(output_path) if output_path.exists() else None
    if result.returncode != 0:
        write_guard_event(
            GuardDecision(
                date_key,
                output_path,
                False,
                True,
                result.returncode,
                "rerun_failed",
                count,
                "s7_catalyst_returned_nonzero",
            ),
            result.stdout,
            result.stderr,
        )
        raise RuntimeError(f"s7-catalyst rerun failed returncode={result.returncode}")
    if count is None:
        return GuardDecision(date_key, output_path, False, True, result.returncode, "rerun_no_artifact", None, "rerun_finished_without_artifact")
    if artifact_status == "data_stale":
        return GuardDecision(date_key, output_path, existed_before, True, result.returncode, "rerun_data_stale", count, "feature_date_mismatch")
    status = "rerun_ok_with_candidates" if count > 0 else "rerun_empty_candidates"
    reason = "empty_artifact_backfilled" if existed_before else "missing_artifact_backfilled"
    return GuardDecision(date_key, output_path, existed_before, True, result.returncode, status, count, reason)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    date_key = str(args.date or today_key())
    decision = build_decision(date_key, bool(args.backfill_missing), bool(args.backfill_empty), bool(args.push))
    write_guard_event(decision, "", "")
    print(
        json.dumps(
            {
                "date": decision.date_key,
                "status": decision.status,
                "candidate_count": decision.candidate_count,
                "rerun_attempted": decision.rerun_attempted,
                "output_path": str(decision.output_path),
                "guard_log": str(LOG_PATH),
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
