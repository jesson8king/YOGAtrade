#!/usr/bin/env bash
set -euo pipefail

LABEL="com.yoga.scheduler-shadow"
BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
DEPLOY_DIR="$BASE/deploy/scheduler_shadow_launchd"
PLIST_SRC="$DEPLOY_DIR/${LABEL}.plist"
PLIST_DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
RUNNER="$DEPLOY_DIR/run_scheduler_shadow.sh"

mkdir -p "$HOME/Library/LaunchAgents" "$BASE/logs" "$BASE/track"

if [[ ! -f "$PLIST_SRC" ]]; then
  echo "未找到配置文件: $PLIST_SRC"
  exit 1
fi

if [[ ! -f "$RUNNER" ]]; then
  echo "未找到启动脚本: $RUNNER"
  exit 1
fi

/bin/chmod +x "$RUNNER"
/bin/chmod +x "$DEPLOY_DIR/status_scheduler_shadow_launchagent.sh" "$DEPLOY_DIR/uninstall_scheduler_shadow_launchagent.sh" 2>/dev/null || true

cp -f "$PLIST_SRC" "$PLIST_DST"
/usr/bin/plutil -lint "$PLIST_DST" >/dev/null

/bin/launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
/bin/launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
/bin/launchctl enable "gui/$(id -u)/${LABEL}" || true
/bin/launchctl kickstart -k "gui/$(id -u)/${LABEL}" || true

echo
echo "安装完成: ${LABEL}"
echo "plist: $PLIST_DST"
echo "runner: $RUNNER"
echo "shadow_db: $BASE/track/scheduler_shadow.db"
echo "shadow_jsonl: $BASE/logs/scheduler_shadow_$(/bin/date +%Y%m%d).jsonl"
echo "stdout: $BASE/logs/scheduler_shadow_launchd.log"
echo "stderr: $BASE/logs/scheduler_shadow_launchd.err.log"
echo
/bin/launchctl print "gui/$(id -u)/${LABEL}" | /usr/bin/head -n 30 || true
