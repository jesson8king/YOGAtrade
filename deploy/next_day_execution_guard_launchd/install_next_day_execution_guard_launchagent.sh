#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.next-day-execution-guard"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
DEPLOY_DIR="$BASE/deploy/next_day_execution_guard_launchd"
PLIST_SRC="$DEPLOY_DIR/${LABEL}.plist"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
RUNNER="$DEPLOY_DIR/run_next_day_execution_guard.sh"

mkdir -p "$HOME/Library/LaunchAgents" "$BASE/logs" "$BASE/track"

if [[ ! -f "$PLIST_SRC" ]]; then
  echo "Missing plist: $PLIST_SRC"
  exit 1
fi

if [[ ! -f "$RUNNER" ]]; then
  echo "Missing runner: $RUNNER"
  exit 1
fi

/bin/chmod +x "$RUNNER"
/bin/chmod +x "$DEPLOY_DIR/status_next_day_execution_guard_launchagent.sh" "$DEPLOY_DIR/uninstall_next_day_execution_guard_launchagent.sh" 2>/dev/null || true

cp -f "$PLIST_SRC" "$PLIST_DST"
/usr/bin/plutil -lint "$PLIST_DST" >/dev/null

/bin/launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
/bin/launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
/bin/launchctl enable "gui/$(id -u)/${LABEL}" || true

echo
echo "Installed: ${LABEL}"
echo "plist: $PLIST_DST"
echo "runner: $RUNNER"
echo "schedule: 09:40, 10:35, 13:35, 14:55, 23:20"
echo "report: $BASE/track/yoga_next_day_execution_guard_$(/bin/date +%Y%m%d).json"
echo "stdout: $BASE/logs/next_day_execution_guard_launchd.log"
echo "stderr: $BASE/logs/next_day_execution_guard_launchd.err.log"
echo
/bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 40 || true
