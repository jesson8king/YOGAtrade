#!/bin/bash
echo "============================================================"
echo "🧠 YOGA系统监控面板"
echo "============================================================"
echo "🕐 时间: $(date '+%Y-%m-%d %H:%M:%S')"
echo ""

# 检查进程状态
echo "📊 进程状态:"
echo "----------------------------------------"
ps aux | grep -E "(python.*yoga|python.*jaeger|ollama)" | grep -v grep | awk '{printf "%-10s %-20s %-8s\n", $2, $11, $12}' | head -10

echo ""
echo "🧠 AI模型状态:"
echo "----------------------------------------"
ollama list 2>/dev/null || echo "  ❌ Ollama未运行"

echo ""
echo "📈 系统日志状态:"
echo "----------------------------------------"
ls -la logs/yoga_*.log | tail -1 | awk '{print "  最新日志:", $9, "大小:", $5 "字节"}'

echo ""
echo "🎯 回测数据:"
echo "----------------------------------------"
if [ -f "track/performance_stats.json" ]; then
    echo "  回测统计文件存在"
    echo "  最后更新: $(stat -f "%Sm" track/performance_stats.json)"
else
    echo "  ℹ️ 无回测统计"
fi

echo ""
echo "🚀 系统状态:"
echo "----------------------------------------"
if ps aux | grep "jaeger_live_sentry.py" | grep -v grep > /dev/null; then
    echo "  ✅ 实时监控: 运行中"
else
    echo "  ❌ 实时监控: 未运行"
fi

if ps aux | grep "yoga_scheduler.py" | grep -v grep > /dev/null; then
    echo "  ✅ 调度器: 运行中"
else
    echo "  ❌ 调度器: 未运行"
fi

if ps aux | grep "ollama serve" | grep -v grep > /dev/null; then
    echo "  ✅ Ollama服务: 运行中"
else
    echo "  ❌ Ollama服务: 未运行"
fi

echo ""
echo "============================================================"
