#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PYTHON="/Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python"

mkdir -p "$BASE/logs" "$BASE/track"

if [[ ! -x "$PYTHON" ]]; then
  echo "Python executable missing or not executable: $PYTHON" >&2
  exit 1
fi

export YOGA_BASE_PATH="$BASE"
export YOGA_PYTHON="$PYTHON"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$BASE"
exec "$PYTHON" "$BASE/tata_high_conviction_postclose_runner.py" build --date today --write
