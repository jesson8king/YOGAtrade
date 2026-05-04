#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PID_FILE="$BASE/.scheduler_shadow.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "scheduler shadow pid file missing: $PID_FILE"
  exit 0
fi

PID="$(/bin/cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$PID" ]]; then
  /bin/rm -f "$PID_FILE"
  echo "scheduler shadow pid file was empty; removed"
  exit 0
fi

if /bin/kill -0 "$PID" >/dev/null 2>&1; then
  /bin/kill "$PID" || true
  echo "scheduler shadow stopped: PID=$PID"
else
  echo "scheduler shadow not running: PID=$PID"
fi

/bin/rm -f "$PID_FILE"
