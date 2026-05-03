#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.web-mvp"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_OUT="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs/web_mvp.log"
LOG_ERR="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs/web_mvp.err.log"

echo "Label: ${LABEL}"
echo "plist: ${PLIST_DST}"
[[ -f "$PLIST_DST" ]] && echo "plist_exists: yes" || echo "plist_exists: no"
echo

if /bin/launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
  echo "launchd: loaded"
  /bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 40 || true
else
  echo "launchd: not loaded"
fi

echo
echo "endpoint check:"
/usr/bin/curl -s --max-time 3 "http://127.0.0.1:8787/api/overview" >/dev/null && echo "http://127.0.0.1:8787 OK" || echo "http://127.0.0.1:8787 FAIL"

echo
echo "recent logs:"
[[ -f "$LOG_OUT" ]] && /usr/bin/tail -n 10 "$LOG_OUT" || echo "missing $LOG_OUT"
[[ -f "$LOG_ERR" ]] && /usr/bin/tail -n 10 "$LOG_ERR" || echo "missing $LOG_ERR"
