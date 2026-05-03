#!/usr/bin/env bash
# deploy_sentry.sh — 一键部署 WatchlistSentry 到 jaeger_sentinel.py
# 用法: bash /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/deploy_sentry.sh
set -euo pipefail

FILE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py"
BACKUP="${FILE}.bak.$(date +%Y%m%d_%H%M%S)"

echo "📦 备份原文件 → $BACKUP"
cp "$FILE" "$BACKUP"

# ────────────────────────────────────────────
# 1. 顶部加 import（在第一个 from/import 行之前插入）
# ────────────────────────────────────────────
if grep -q 'from watchlist_sentry import' "$FILE"; then
    echo "✅ [1/4] import 已存在，跳过"
else
    # 找到文件中第一个 import 语句的行号，在它上方插入
    FIRST_IMPORT=$(grep -n '^import \|^from ' "$FILE" | head -1 | cut -d: -f1)
    if [ -z "$FIRST_IMPORT" ]; then
        echo "❌ 找不到 import 语句，退出"; exit 1
    fi
    sed -i "${FIRST_IMPORT}i\\from watchlist_sentry import WatchlistSentry" "$FILE"
    echo "✅ [1/4] import 已插入（第 ${FIRST_IMPORT} 行上方）"
fi

# ────────────────────────────────────────────
# 2. 初始化 WatchlistSentry（紧跟 CombatEngine 初始化之后）
# ────────────────────────────────────────────
if grep -q 'self.sentry' "$FILE"; then
    echo "✅ [2/4] sentry 初始化已存在，跳过"
else
    # 锚点: self._combat_baseline_loaded = False 这行之后
    ANCHOR='self._combat_baseline_loaded = False'
    LINE=$(grep -n "$ANCHOR" "$FILE" | head -1 | cut -d: -f1)
    if [ -z "$LINE" ]; then
        echo "❌ 找不到锚点 '$ANCHOR'，退出"; exit 1
    fi
    sed -i "${LINE}a\\
\\
        # WatchlistSentry 初始化\\
        self.sentry = WatchlistSentry(\\
            relay_url='http://127.0.0.1:5088',\\
            push_func=push_wechat,\\
            base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',\\
        )" "$FILE"
    echo "✅ [2/4] sentry 初始化已插入（第 ${LINE} 行之后）"
fi

# ────────────────────────────────────────────
# 3. 主循环里加 tick()（在最后一个 time.sleep(POLL_INTERVAL) 之前）
# ────────────────────────────────────────────
if grep -q 'self.sentry.tick()' "$FILE"; then
    echo "✅ [3/4] tick() 已存在，跳过"
else
    # 找到 "# ── END V10" 注释行，在它下一行的 time.sleep 上方插入
    # 策略：找最后一个 time.sleep(POLL_INTERVAL)，在其上方插入
    LAST_SLEEP=$(grep -n 'time\.sleep(POLL_INTERVAL)' "$FILE" | tail -1 | cut -d: -f1)
    if [ -z "$LAST_SLEEP" ]; then
        echo "❌ 找不到 time.sleep(POLL_INTERVAL)，退出"; exit 1
    fi
    # 读取该行的缩进
    INDENT=$(sed -n "${LAST_SLEEP}p" "$FILE" | sed 's/\(^[[:space:]]*\).*/\1/')
    sed -i "${LAST_SLEEP}i\\
${INDENT}# WatchlistSentry 心跳\\
${INDENT}self.sentry.tick()" "$FILE"
    echo "✅ [3/4] tick() 已插入（第 ${LAST_SLEEP} 行上方）"
fi

# ────────────────────────────────────────────
# 4. 收盘 break 前加 reset_daily()
# ────────────────────────────────────────────
if grep -q 'self.sentry.reset_daily()' "$FILE"; then
    echo "✅ [4/4] reset_daily() 已存在，跳过"
else
    # 锚点: "📴 今日交易已结束"
    CLOSE_LINE=$(grep -n '今日交易已结束' "$FILE" | head -1 | cut -d: -f1)
    if [ -z "$CLOSE_LINE" ]; then
        echo "❌ 找不到收盘日志行，退出"; exit 1
    fi
    INDENT=$(sed -n "${CLOSE_LINE}p" "$FILE" | sed 's/\(^[[:space:]]*\).*/\1/')
    sed -i "${CLOSE_LINE}a\\
${INDENT}self.sentry.reset_daily()" "$FILE"
    echo "✅ [4/4] reset_daily() 已插入（收盘 break 前）"
fi

# ────────────────────────────────────────────
# 验证
# ────────────────────────────────────────────
echo ""
echo "🔍 验证结果："
echo "---"
grep -n 'from watchlist_sentry'       "$FILE" | head -1
grep -n 'self.sentry = WatchlistSentry' "$FILE" | head -1
grep -n 'self.sentry.tick()'          "$FILE" | head -1
grep -n 'self.sentry.reset_daily()'   "$FILE" | head -1
echo "---"

# ────────────────────────────────────────────
# 检查 watchlist_sentry.py 是否存在
# ────────────────────────────────────────────
if [ ! -f "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/watchlist_sentry.py" ]; then
    echo ""
    echo "⚠️  watchlist_sentry.py 尚未部署到 /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/"
    echo "   请先上传该文件，再重启服务"
else
    echo ""
    echo "🚀 重启 Sentinel..."
    sudo systemctl restart yoga-sentinel
    sleep 2
    echo ""
    journalctl -u yoga-sentinel -n 10 --no-pager
    echo ""
    echo "✅ 部署完成！看到 [Sentry] 配置加载 就说明成功"
fi
