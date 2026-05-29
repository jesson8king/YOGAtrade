#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.data-port-observer"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
TODAY="$(/bin/date +%Y%m%d)"
REPORT="$BASE/track/daily_market_data_port_summary_${TODAY}.json"
AUDIT="$BASE/track/daily_market_data_port_summary_${TODAY}.jsonl"
LOG_OUT="$BASE/logs/data_port_observer_launchd.log"
LOG_ERR="$BASE/logs/data_port_observer_launchd.err.log"

echo "Label: ${LABEL}"
echo "plist: ${PLIST_DST}"
[[ -f "$PLIST_DST" ]] && echo "plist_exists: yes" || echo "plist_exists: no"
echo "report: $REPORT"
echo "audit_jsonl: $AUDIT"
echo

if /bin/launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "launchd: loaded"
  /bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 60 || true
else
  echo "launchd: not loaded"
fi

echo
echo "latest report:"
if [[ -f "$REPORT" ]]; then
  /opt/homebrew/bin/python3 - <<PY
import json
from pathlib import Path
data = json.loads(Path("$REPORT").read_text())
print(json.dumps({
    "generated_at": data.get("generated_at"),
    "observer_window": data.get("observer_window"),
    "summary": data.get("summary"),
}, ensure_ascii=False, indent=2, sort_keys=True))
PY
else
  echo "missing $REPORT"
fi

echo
echo "recent audit rows:"
[[ -f "$AUDIT" ]] && /usr/bin/tail -n 5 "$AUDIT" || echo "missing $AUDIT"

echo
echo "recent launchd logs:"
[[ -f "$LOG_OUT" ]] && /usr/bin/tail -n 10 "$LOG_OUT" || echo "missing $LOG_OUT"
[[ -f "$LOG_ERR" ]] && /usr/bin/tail -n 10 "$LOG_ERR" || echo "missing $LOG_ERR"
