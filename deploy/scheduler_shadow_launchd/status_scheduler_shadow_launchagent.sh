#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.scheduler-shadow"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
TODAY="$(/bin/date +%Y%m%d)"
JSONL="$BASE/logs/scheduler_shadow_${TODAY}.jsonl"
LOG_OUT="$BASE/logs/scheduler_shadow_launchd.log"
LOG_ERR="$BASE/logs/scheduler_shadow_launchd.err.log"

echo "Label: ${LABEL}"
echo "plist: ${PLIST_DST}"
[[ -f "$PLIST_DST" ]] && echo "plist_exists: yes" || echo "plist_exists: no"
echo "shadow_db: $BASE/track/scheduler_shadow.db"
echo "shadow_jsonl: $JSONL"
echo

if /bin/launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "launchd: loaded"
  /bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 40 || true
else
  echo "launchd: not loaded"
fi

echo
echo "process:"
/usr/bin/pgrep -fl "yoga_scheduler_queue.py.*shadow-daemon" || echo "no scheduler shadow process"

echo
echo "recent shadow jsonl:"
[[ -f "$JSONL" ]] && /usr/bin/tail -n 5 "$JSONL" || echo "missing $JSONL"

echo
echo "recent launchd logs:"
[[ -f "$LOG_OUT" ]] && /usr/bin/tail -n 10 "$LOG_OUT" || echo "missing $LOG_OUT"
[[ -f "$LOG_ERR" ]] && /usr/bin/tail -n 10 "$LOG_ERR" || echo "missing $LOG_ERR"
