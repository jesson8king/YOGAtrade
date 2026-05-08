#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime helpers for reliable YOGA subprocess execution."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Union


BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
PROJECT_ROOT = os.path.dirname(BASE_PATH)
PROJECT_VENV_PYTHON = os.path.join(PROJECT_ROOT, ".venv", "bin", "python")


@dataclass
class RunResult:
    ok: bool
    returncode: Optional[int]
    command: List[str]
    elapsed: float
    timed_out: bool = False
    missing: Optional[str] = None


def _split_args(args: Union[str, Sequence[str], None]) -> List[str]:
    if args is None:
        return []
    if isinstance(args, str):
        return shlex.split(args)
    return [str(x) for x in args]


def _log(log: Optional[Callable[[str], None]], msg: str) -> None:
    if log:
        log(msg)


def resolve_python_interpreter(requested_python: str, cwd: str = BASE_PATH) -> str:
    """Prefer the project venv when caller requests a generic python executable."""
    generic_names = {"python", "python3", os.path.basename(sys.executable)}
    requested_name = os.path.basename(str(requested_python or ""))
    if requested_name in generic_names and os.path.exists(PROJECT_VENV_PYTHON):
        return PROJECT_VENV_PYTHON
    return requested_python


def _terminate_process_group(proc: subprocess.Popen, grace_seconds: float = 2.0) -> None:
    """Terminate the whole process group so timed-out children cannot keep writing."""
    try:
        pgid = os.getpgid(proc.pid)
    except Exception:
        pgid = None

    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return

    deadline = time.time() + grace_seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)

    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        return


def run_python_script(
    script: str,
    args: Union[str, Sequence[str], None] = None,
    *,
    timeout: int = 300,
    cwd: str = BASE_PATH,
    python: str = sys.executable,
    log: Optional[Callable[[str], None]] = None,
) -> RunResult:
    """Run a Python script with missing-file checks and process-group timeout kill."""
    arg_list = _split_args(args)
    python = resolve_python_interpreter(python, cwd)
    script_path = script if os.path.isabs(script) else os.path.join(cwd, script)
    if script.endswith(".py") and not os.path.exists(script_path):
        cmd = [python, script] + arg_list
        _log(log, f"missing script: {script_path}")
        return RunResult(False, 127, cmd, 0.0, missing=script_path)

    cmd = [python, script] + arg_list
    start = time.time()
    proc: Optional[subprocess.Popen] = None
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, start_new_session=True)
        returncode = proc.wait(timeout=timeout)
        elapsed = time.time() - start
        return RunResult(returncode == 0, returncode, cmd, elapsed)
    except subprocess.TimeoutExpired:
        if proc is not None:
            _terminate_process_group(proc)
            returncode = proc.poll()
        else:
            returncode = None
        elapsed = time.time() - start
        return RunResult(False, returncode, cmd, elapsed, timed_out=True)
