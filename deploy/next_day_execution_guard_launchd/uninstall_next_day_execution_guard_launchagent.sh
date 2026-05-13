#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.next-day-execution-guard"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"

/bin/launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
rm -f "$PLIST_DST"
echo "Uninstalled: ${LABEL}"
