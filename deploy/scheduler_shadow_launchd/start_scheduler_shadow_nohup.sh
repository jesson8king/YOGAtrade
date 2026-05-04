#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PYTHON="/opt/homebrew/bin/python3"
PID_FILE="$BASE/.scheduler_shadow.pid"
OUT_LOG="$BASE/logs/scheduler_shadow_nohup.log"
ERR_LOG="$BASE/logs/scheduler_shadow_nohup.err.log"

mkdir -p "$BASE/logs" "$BASE/track"

if [[ -f "$PID_FILE" ]]; then
  OLD_PID="$(/bin/cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "$OLD_PID" ]] && /bin/kill -0 "$OLD_PID" >/dev/null 2>&1; then
    echo "scheduler shadow 已在运行: PID=$OLD_PID"
    exit 0
  fi
  /bin/rm -f "$PID_FILE"
fi

export YOGA_BASE_PATH="$BASE"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$BASE"
/usr/bin/nohup "$PYTHON" "$BASE/yoga_scheduler_queue.py" \
  --shadow-daemon \
  --dry-run \
  --interval 30 \
  --window-minutes 3 \
  --max-workers 4 \
  --db-path "$BASE/track/scheduler_shadow.db" \
  >>"$OUT_LOG" 2>>"$ERR_LOG" &

PID="$!"
echo "$PID" > "$PID_FILE"
echo "scheduler shadow started: PID=$PID"
echo "pid_file: $PID_FILE"
echo "shadow_db: $BASE/track/scheduler_shadow.db"
echo "shadow_jsonl: $BASE/logs/scheduler_shadow_$(/bin/date +%Y%m%d).jsonl"
echo "stdout: $OUT_LOG"
echo "stderr: $ERR_LOG"
