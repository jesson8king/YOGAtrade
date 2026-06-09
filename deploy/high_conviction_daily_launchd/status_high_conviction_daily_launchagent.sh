#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.high-conviction-daily"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
TODAY="$(/bin/date +%Y%m%d)"
RUN_ARTIFACT="$BASE/track/high_conviction_daily_run_${TODAY}.json"
ACCEPTANCE="$BASE/track/high_conviction_daily_acceptance_${TODAY}.json"
RUNNER_LOG="$BASE/logs/high_conviction_daily_runner.jsonl"
LOG_OUT="$BASE/logs/high_conviction_daily_launchd.log"
LOG_ERR="$BASE/logs/high_conviction_daily_launchd.err.log"

echo "Label: ${LABEL}"
echo "plist: ${PLIST_DST}"
[[ -f "$PLIST_DST" ]] && echo "plist_exists: yes" || echo "plist_exists: no"
echo "run_artifact: $RUN_ARTIFACT"
echo "acceptance: $ACCEPTANCE"
echo "runner_log: $RUNNER_LOG"
echo

if /bin/launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "launchd: loaded"
  /bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 60 || true
else
  echo "launchd: not loaded"
fi

echo
echo "today run artifact:"
if [[ -f "$RUN_ARTIFACT" ]]; then
  /Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python - <<PY
import json
from pathlib import Path
data = json.loads(Path("$RUN_ARTIFACT").read_text())
print(json.dumps({
    "trade_date": data.get("trade_date"),
    "generated_at": data.get("generated_at"),
    "summary": data.get("summary"),
    "daily_acceptance": data.get("daily_acceptance"),
}, ensure_ascii=False, indent=2, sort_keys=True))
PY
else
  echo "missing $RUN_ARTIFACT"
fi

echo
echo "recent runner rows:"
[[ -f "$RUNNER_LOG" ]] && /usr/bin/tail -n 8 "$RUNNER_LOG" || echo "missing $RUNNER_LOG"

echo
echo "recent launchd logs:"
[[ -f "$LOG_OUT" ]] && /usr/bin/tail -n 10 "$LOG_OUT" || echo "missing $LOG_OUT"
[[ -f "$LOG_ERR" ]] && /usr/bin/tail -n 10 "$LOG_ERR" || echo "missing $LOG_ERR"
