#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.web-mvp"
PLIST_SRC="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/deploy/web_mvp_launchd/${LABEL}.plist"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_OUT="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs/web_mvp.log"
LOG_ERR="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs/web_mvp.err.log"

mkdir -p "$HOME/Library/LaunchAgents"
mkdir -p "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs"

if [[ ! -f "$PLIST_SRC" ]]; then
  echo "未找到配置文件: $PLIST_SRC"
  exit 1
fi

cp -f "$PLIST_SRC" "$PLIST_DST"
/usr/bin/plutil -lint "$PLIST_DST" >/dev/null

/bin/launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
/bin/launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
/bin/launchctl enable "gui/$(id -u)/${LABEL}" || true
/bin/launchctl kickstart -k "gui/$(id -u)/${LABEL}" || true

echo
echo "安装完成: ${LABEL}"
echo "URL: http://127.0.0.1:8787/"
echo "plist: $PLIST_DST"
echo "stdout: $LOG_OUT"
echo "stderr: $LOG_ERR"
echo
/bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 30 || true
