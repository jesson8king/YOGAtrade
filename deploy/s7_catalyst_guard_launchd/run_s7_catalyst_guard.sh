#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PYTHON="/Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python"

mkdir -p "$BASE/logs" "$BASE/track"

export YOGA_BASE_PATH="$BASE"
export YOGA_PYTHON="$PYTHON"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$BASE"
exec "$PYTHON" "$BASE/yoga_s7_catalyst_guard.py" --backfill-missing --backfill-empty --push
