#!/usr/bin/env bash
# fix_spam.sh — 修复高位回落重复推送 + K线日志刷屏
# 用法: bash /root/jaeger_base/fix_spam.sh
set -euo pipefail

SENTINEL="/root/jaeger_base/jaeger_sentinel.py"
CORE="/root/jaeger_base/jaeger_core.py"
TS=$(date +%Y%m%d_%H%M%S)

echo "📦 备份文件..."
cp "$SENTINEL" "${SENTINEL}.bak.${TS}"
cp "$CORE" "${CORE}.bak.${TS}"

# ════════════════════════════════════════════
# FIX 1: 高位回落 — 加1小时冷却（不再靠 pullback_pushed 的 True/False 翻转）
# 策略：把 pullback_pushed 从 bool 改成时间戳，1小时内不重复推送
# ════════════════════════════════════════════
echo ""
echo "🔧 [1/2] 修复高位回落重复推送..."

# 找到 "self._set(code, 'pullback_pushed', True)" 那行
LINE_SET_TRUE=$(grep -n "self._set(code, 'pullback_pushed', True)" "$SENTINEL" | head -1 | cut -d: -f1)
if [ -z "$LINE_SET_TRUE" ]; then
    echo "❌ 找不到 pullback_pushed = True，跳过"
else
    # 把 True 改成时间戳
    sed -i "${LINE_SET_TRUE}s/self._set(code, 'pullback_pushed', True)/self._set(code, 'pullback_pushed', __import__('time').time())/" "$SENTINEL"
    echo "  ✅ 第 ${LINE_SET_TRUE} 行: True → time.time()"
fi

# 找到 "self._set(code, 'pullback_pushed', False)" 那行 — 这是导致重复的元凶
LINE_SET_FALSE=$(grep -n "self._set(code, 'pullback_pushed', False)" "$SENTINEL" | head -1 | cut -d: -f1)
if [ -z "$LINE_SET_FALSE" ]; then
    echo "  ⚠️ 找不到 pullback_pushed = False（可能已修复）"
else
    # 注释掉这行，不再重置
    INDENT=$(sed -n "${LINE_SET_FALSE}p" "$SENTINEL" | sed 's/\(^[[:space:]]*\).*/\1/')
    sed -i "${LINE_SET_FALSE}s/.*/&  # FIX: 注释掉，改用冷却机制/" "$SENTINEL"
    # 实际注释掉
    sed -i "${LINE_SET_FALSE}s/^\([[:space:]]*\)self._set/\1# self._set/" "$SENTINEL"
    echo "  ✅ 第 ${LINE_SET_FALSE} 行: 已注释（不再重置 pullback_pushed）"
fi

# 修改判断条件：从 "not st.get('pullback_pushed')" 改成 "冷却期已过"
LINE_CHECK=$(grep -n "not st.get('pullback_pushed')" "$SENTINEL" | head -1 | cut -d: -f1)
if [ -z "$LINE_CHECK" ]; then
    echo "  ⚠️ 找不到 pullback_pushed 检查条件"
else
    sed -i "${LINE_CHECK}s/not st.get('pullback_pushed')/(not st.get('pullback_pushed') or (__import__('time').time() - (st.get('pullback_pushed') if isinstance(st.get('pullback_pushed'), (int, float)) else 0)) > 3600)/" "$SENTINEL"
    echo "  ✅ 第 ${LINE_CHECK} 行: 改为1小时冷却判断"
fi

# ════════════════════════════════════════════
# FIX 2: K线日志 — 只在有实际结果时打印
# ════════════════════════════════════════════
echo ""
echo "🔧 [2/2] 修复 K线日志刷屏..."

LINE_KLOG=$(grep -n 'K线完成:' "$CORE" | head -1 | cut -d: -f1)
if [ -z "$LINE_KLOG" ]; then
    echo "  ❌ 找不到 K线完成 日志行"
else
    # 读取当前行内容，在它前面加一个 if 条件：只在 len(ok) > 0 时打印
    CURRENT=$(sed -n "${LINE_KLOG}p" "$CORE")
    INDENT=$(echo "$CURRENT" | sed 's/\(^[[:space:]]*\).*/\1/')

    # 检查是否已修复
    PREV_LINE=$((LINE_KLOG - 1))
    PREV_CONTENT=$(sed -n "${PREV_LINE}p" "$CORE")
    if echo "$PREV_CONTENT" | grep -q 'if len(ok)'; then
        echo "  ✅ 已修复过，跳过"
    else
        sed -i "${LINE_KLOG}s/^/${INDENT}if len(ok) > 0:  # FIX: 只在有数据时打印\n/" "$CORE"
        # 给原来的 log 行加一层缩进
        NEWLOG_LINE=$((LINE_KLOG + 1))
        sed -i "${NEWLOG_LINE}s/^${INDENT}/${INDENT}    /" "$CORE"
        echo "  ✅ 第 ${LINE_KLOG} 行: 加了 if len(ok) > 0 条件"
    fi
fi

# ════════════════════════════════════════════
# 验证 & 重启
# ════════════════════════════════════════════
echo ""
echo "🔍 验证修改..."
echo "--- sentinel pullback 相关 ---"
grep -n 'pullback_pushed' "$SENTINEL" | head -8
echo "--- core K线日志 ---"
LINE_KLOG2=$(grep -n 'K线完成' "$CORE" | head -1 | cut -d: -f1)
if [ -n "$LINE_KLOG2" ]; then
    START=$((LINE_KLOG2 - 1))
    END=$((LINE_KLOG2 + 1))
    sed -n "${START},${END}p" "$CORE"
fi
echo "---"

echo ""
echo "🚀 语法检查..."
python3 -c "import py_compile; py_compile.compile('$SENTINEL', doraise=True)" && echo "  ✅ sentinel 语法OK" || echo "  ❌ sentinel 语法错误!"
python3 -c "import py_compile; py_compile.compile('$CORE', doraise=True)" && echo "  ✅ core 语法OK" || echo "  ❌ core 语法错误!"

echo ""
echo "🚀 重启 Sentinel..."
sudo systemctl restart yoga-sentinel
sleep 2
journalctl -u yoga-sentinel -n 5 --no-pager
echo ""
echo "✅ 修复完成！明天观察：高位回落同一只股最多1小时推1次，K线日志不再刷屏"
