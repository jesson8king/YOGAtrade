#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PID_FILE="$BASE/.scheduler_shadow.pid"
TODAY="$(/bin/date +%Y%m%d)"
JSONL="$BASE/logs/scheduler_shadow_${TODAY}.jsonl"
OUT_LOG="$BASE/logs/scheduler_shadow_nohup.log"
ERR_LOG="$BASE/logs/scheduler_shadow_nohup.err.log"

echo "pid_file: $PID_FILE"
if [[ -f "$PID_FILE" ]]; then
  PID="$(/bin/cat "$PID_FILE" 2>/dev/null || true)"
  echo "pid: ${PID:-missing}"
  if [[ -n "${PID:-}" ]] && /bin/kill -0 "$PID" >/dev/null 2>&1; then
    echo "process: running"
  else
    echo "process: not running"
  fi
else
  echo "pid: missing"
  echo "process: not running"
fi

echo
echo "shadow_db: $BASE/track/scheduler_shadow.db"
echo "shadow_jsonl: $JSONL"

echo
echo "recent shadow jsonl:"
[[ -f "$JSONL" ]] && /usr/bin/tail -n 5 "$JSONL" || echo "missing $JSONL"

echo
echo "recent nohup logs:"
[[ -f "$OUT_LOG" ]] && /usr/bin/tail -n 10 "$OUT_LOG" || echo "missing $OUT_LOG"
[[ -f "$ERR_LOG" ]] && /usr/bin/tail -n 10 "$ERR_LOG" || echo "missing $ERR_LOG"
