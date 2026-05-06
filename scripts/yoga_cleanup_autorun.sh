#!/bin/bash
# ============================================================
# yoga_cleanup_autorun.sh — 清理过时的 launchd / cron 自启动项
# ============================================================
# 2026-05-06 新增。基于 review 结论:
#   - 1 个 launchd 与 SCHEDULE 重复执行
#   - 1 个 launchd 用户已确认淘汰旧版
#   - 4 个 launchd 已 unload 但 plist 残留
#   - 21 条 crontab 注释行 (V7.0 旧路径)
#   - 6 条 cron 跑 jaeger_sentinel_premarket.py (事实失效 6 天)
#
# 默认 dry-run, 加 --apply 真执行
#
# 用法:
#   bash scripts/yoga_cleanup_autorun.sh           # dry-run
#   bash scripts/yoga_cleanup_autorun.sh --apply   # 真执行
# ============================================================

set -e

APPLY=0
[ "$1" = "--apply" ] && APPLY=1

LA="$HOME/Library/LaunchAgents"
ARCHIVE="$LA/_yoga_archived_$(date +%Y%m%d)"
CRONTAB_BACKUP="$HOME/.crontab_backup_$(date +%Y%m%d_%H%M%S).bak"

C_OK='\033[92m'
C_WARN='\033[93m'
C_INFO='\033[94m'
C_DIM='\033[90m'
C_BOLD='\033[1m'
C_RESET='\033[0m'

# ============================================================
log_section() { echo; echo -e "${C_BOLD}── $1 ──${C_RESET}"; }

action() {
    if [ $APPLY -eq 1 ]; then
        echo -e "${C_OK}[执行]${C_RESET} $1"
        eval "$1"
    else
        echo -e "${C_DIM}[dry-run]${C_RESET} $1"
    fi
}

# ============================================================
header() {
    echo
    echo "============================================================"
    if [ $APPLY -eq 1 ]; then
        echo -e "${C_BOLD}🛠️  YOGA 自启动项清理 (真执行模式)${C_RESET}"
    else
        echo -e "${C_BOLD}🛠️  YOGA 自启动项清理 (DRY-RUN 模式, 不会改任何东西)${C_RESET}"
        echo -e "${C_DIM}   要真执行请加 --apply${C_RESET}"
    fi
    echo "============================================================"
}

# ============================================================
unload_and_archive() {
    local agent="$1"
    local plist="$LA/$agent.plist"
    local reason="$2"
    if [ ! -f "$plist" ]; then
        echo -e "${C_DIM}  跳过: $agent (plist 不存在)${C_RESET}"
        return
    fi
    echo -e "${C_INFO}  • $agent${C_RESET}  ${C_DIM}— $reason${C_RESET}"
    # 1. unload (如果还 loaded)
    if launchctl list 2>/dev/null | grep -q "$agent"; then
        action "launchctl bootout gui/\$(id -u) '$plist' 2>/dev/null || launchctl unload '$plist' 2>/dev/null"
    fi
    # 2. archive plist
    action "mkdir -p '$ARCHIVE'"
    action "mv '$plist' '$ARCHIVE/'"
}

# ============================================================
header

# ────────────────────────────────────────────────────────────
log_section "0) 创建 cron 重定向需要的日志目录 (顺手补的)"
for d in "/Users/guard-pig/Documents/YOGA_SYSTEM/logs" \
         "/Users/guard-pig/.gemini/antigravity/scratch/RN科学上网/logs"; do
    if [ ! -d "$d" ]; then
        echo -e "${C_INFO}  • 缺失: $d${C_RESET}"
        action "mkdir -p '$d'"
    else
        echo -e "${C_DIM}  跳过: $d (已存在)${C_RESET}"
    fi
done

# ────────────────────────────────────────────────────────────
log_section "1) 必停: 与 SCHEDULE 重复执行"
unload_and_archive "com.yoga.auction-veto" \
    "和 SCHEDULE 09:25 intel.auction-veto 重复跑 yoga_auction_veto.py"

# ────────────────────────────────────────────────────────────
log_section "2) 用户确认淘汰: 旧版量化训练"
unload_and_archive "com.yoga.weekly-retrain" \
    "yoga_quant_scorer.py train (旧版); SCHEDULE 23:50 已用 yoga_xgb_trainer.py train (V29-④b)"

# ────────────────────────────────────────────────────────────
log_section "3) 已废弃: plist 残留 (loaded=0, 实际由 yoga_open_workflow 拉起)"
for agent in com.yoga.scheduler com.yoga.sentinel com.yoga.sentry com.yoga.heartbeat; do
    plist="$LA/$agent.plist"
    if [ -f "$plist" ]; then
        echo -e "${C_INFO}  • $agent${C_RESET}  ${C_DIM}— plist 残留, 实际由 yoga_open_workflow 启动${C_RESET}"
        action "mkdir -p '$ARCHIVE'"
        action "mv '$plist' '$ARCHIVE/'"
    else
        echo -e "${C_DIM}  跳过: $agent (plist 不存在)${C_RESET}"
    fi
done

# ────────────────────────────────────────────────────────────
log_section "4) crontab 清理 (会先备份到 $CRONTAB_BACKUP)"
echo -e "${C_DIM}  将删除以下行:${C_RESET}"
echo -e "${C_DIM}    - 21 条 [DISABLED 20260417] 注释行 (V7.0 旧路径)${C_RESET}"
echo -e "${C_DIM}    - 6 条 jaeger_sentinel_premarket.py --phase 行${C_RESET}"
echo -e "${C_DIM}      (该脚本读取 data/decision.json 已不存在; 输出文件最后一次产出 2026-04-29, 事实失效 6 天)${C_RESET}"
echo -e "${C_DIM}  保留: yoga_telegram_bot.py 守护 / auto_backup.sh / git tag / monthly_maintenance.sh${C_RESET}"

CRON_TMP=$(mktemp)
trap "rm -f $CRON_TMP $CRON_TMP.new" EXIT

# 备份现有 crontab
crontab -l > "$CRON_TMP" 2>/dev/null || true

if [ ! -s "$CRON_TMP" ]; then
    echo -e "${C_WARN}  crontab 为空, 跳过${C_RESET}"
else
    if [ $APPLY -eq 1 ]; then
        cp "$CRON_TMP" "$CRONTAB_BACKUP"
        echo -e "${C_OK}  [执行] 已备份当前 crontab → $CRONTAB_BACKUP${C_RESET}"
    else
        echo -e "${C_DIM}  [dry-run] 真执行时会备份 → $CRONTAB_BACKUP${C_RESET}"
    fi

    # 过滤: 删 [DISABLED 行 + sentinel_premarket 行
    grep -vE '^# \[DISABLED 20260417\]' "$CRON_TMP" \
      | grep -vE 'jaeger_sentinel_premarket\.py' \
      > "$CRON_TMP.new"

    DEL=$(($(wc -l < "$CRON_TMP") - $(wc -l < "$CRON_TMP.new")))
    echo -e "${C_INFO}  → 将删除 $DEL 行 (从 $(wc -l < "$CRON_TMP") 行减到 $(wc -l < "$CRON_TMP.new") 行)${C_RESET}"

    if [ $APPLY -eq 1 ]; then
        crontab "$CRON_TMP.new"
        echo -e "${C_OK}  [执行] 新 crontab 已安装${C_RESET}"
    else
        echo -e "${C_DIM}  [dry-run] 真执行时会安装新 crontab${C_RESET}"
        echo
        echo -e "${C_DIM}  ── 清理后会保留这些活跃 cron (示意): ──${C_RESET}"
        grep -vE '^#|^$' "$CRON_TMP.new" | sed 's/^/    /' | head -10
    fi
fi

# ────────────────────────────────────────────────────────────
log_section "5) 验证"
if [ $APPLY -eq 1 ]; then
    echo "活跃 com.yoga.* LaunchAgents:"
    launchctl list 2>/dev/null | awk '$3 ~ /com\.yoga/' | sed 's/^/    /'
    echo
    echo "归档目录: $ARCHIVE"
    ls -la "$ARCHIVE" 2>/dev/null | tail -n +2 | sed 's/^/    /' || echo "  (空)"
    echo
    echo "活跃 cron 行数: $(crontab -l 2>/dev/null | grep -vE '^#|^$' | wc -l | tr -d ' ')"
fi

# ────────────────────────────────────────────────────────────
echo
echo "============================================================"
if [ $APPLY -eq 1 ]; then
    echo -e "${C_OK}✅ 清理完成${C_RESET}"
    echo
    echo "回滚方法:"
    echo "  1. 恢复 crontab:    crontab $CRONTAB_BACKUP"
    echo "  2. 恢复 plist:      mv $ARCHIVE/*.plist ~/Library/LaunchAgents/"
    echo "                     然后 launchctl load 各 plist"
else
    echo -e "${C_WARN}⚠️  以上是 dry-run, 没有真改任何东西${C_RESET}"
    echo
    echo "看着 OK 再真执行: bash scripts/yoga_cleanup_autorun.sh --apply"
fi
echo "============================================================"
