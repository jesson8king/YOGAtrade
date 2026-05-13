#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.s7-catalyst-guard"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
TODAY="$(/bin/date +%Y%m%d)"
ARTIFACT="$BASE/track/catalyst_hunter_${TODAY}.json"
GUARD_LOG="$BASE/logs/s7_catalyst_guard.jsonl"
LOG_OUT="$BASE/logs/s7_catalyst_guard_launchd.log"
LOG_ERR="$BASE/logs/s7_catalyst_guard_launchd.err.log"

echo "Label: ${LABEL}"
echo "plist: ${PLIST_DST}"
[[ -f "$PLIST_DST" ]] && echo "plist_exists: yes" || echo "plist_exists: no"
echo "artifact: $ARTIFACT"
echo "guard_log: $GUARD_LOG"
echo

if /bin/launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "launchd: loaded"
  /bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 60 || true
else
  echo "launchd: not loaded"
fi

echo
echo "today artifact:"
if [[ -f "$ARTIFACT" ]]; then
  /Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python - <<PY
import json
from pathlib import Path
data = json.loads(Path("$ARTIFACT").read_text())
print(json.dumps({
    "date": data.get("date"),
    "count": data.get("count"),
    "candidate_count": len(data.get("candidates", [])),
    "generated_at": data.get("generated_at"),
}, ensure_ascii=False, indent=2, sort_keys=True))
PY
else
  echo "missing $ARTIFACT"
fi

echo
echo "recent guard rows:"
[[ -f "$GUARD_LOG" ]] && /usr/bin/tail -n 8 "$GUARD_LOG" || echo "missing $GUARD_LOG"

echo
echo "recent launchd logs:"
[[ -f "$LOG_OUT" ]] && /usr/bin/tail -n 10 "$LOG_OUT" || echo "missing $LOG_OUT"
[[ -f "$LOG_ERR" ]] && /usr/bin/tail -n 10 "$LOG_ERR" || echo "missing $LOG_ERR"
