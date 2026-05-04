#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PYTHON="/opt/homebrew/bin/python3"

mkdir -p "$BASE/logs" "$BASE/track"

export YOGA_BASE_PATH="$BASE"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$BASE"
exec "$PYTHON" "$BASE/yoga_scheduler_queue.py" \
  --shadow-daemon \
  --dry-run \
  --interval 30 \
  --window-minutes 3 \
  --max-workers 4 \
  --db-path "$BASE/track/scheduler_shadow.db"
