#!/usr/bin/env bash
set -euo pipefail

BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PYTHON="/opt/homebrew/bin/python3"
HOUR="$(/bin/date +%H)"
MINUTE="$(/bin/date +%M)"
WINDOW="${HOUR}${MINUTE}"

mkdir -p "$BASE/logs" "$BASE/track" /private/tmp/yoga_mpl

export YOGA_BASE_PATH="$BASE"
export MPLCONFIGDIR="/private/tmp/yoga_mpl"
export PYTHONUNBUFFERED=1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$BASE"
exec "$PYTHON" "$BASE/yoga_data_port_observer.py" build \
  --observer-window "$WINDOW" \
  --ts-code "600000.SH,000001.SZ" \
  --freq "1MIN" \
  --stock-id "AUTO"
