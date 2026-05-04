#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.scheduler-shadow"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"

/bin/launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
/bin/launchctl disable "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || true

if [[ -f "$PLIST_DST" ]]; then
  rm -f "$PLIST_DST"
  echo "已删除: $PLIST_DST"
fi

echo "卸载完成: ${LABEL}"
