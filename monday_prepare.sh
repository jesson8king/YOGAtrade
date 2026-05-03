#!/bin/bash
echo "============================================================"
echo "📅 周一开盘准备脚本"
echo "============================================================"
echo "🕐 当前时间: $(date '+%Y-%m-%d %H:%M:%S')"
echo "📅 周一日期: $(date -v+2d '+%Y-%m-%d')"
echo ""

echo "🔧 步骤1: 检查系统状态"
echo "----------------------------------------"
# 检查核心进程
declare -A processes=(
    ["调度器"]="yoga_scheduler.py"
    ["实时监控"]="jaeger_live_sentry.py"
    ["心跳监控"]="yoga_heartbeat.py"
    ["哨兵系统"]="jaeger_sentinel.py"
    ["Ollama服务"]="ollama serve"
)

for name in "${!processes[@]}"; do
    pattern=${processes[$name]}
    if ps aux | grep "$pattern" | grep -v grep > /dev/null; then
        echo "  ✅ $name: 运行中"
    else
        echo "  ❌ $name: 未运行"
    fi
done

echo ""
echo "🧠 步骤2: 检查AI模型"
echo "----------------------------------------"
if ollama list | grep -q "yoga-llama-enhanced"; then
    echo "  ✅ yoga-llama-enhanced: 已加载"
else
    echo "  ❌ yoga-llama-enhanced: 未找到"
fi

echo ""
echo "📊 步骤3: 检查数据文件"
echo "----------------------------------------"
# 检查必要的文件
declare -A files=(
    ["配置文件"]="config.json"
    ["AI配置"]="yoga_ai_config.json"
    ["AI集成"]="yoga_ai_integration.py"
    ["回测统计"]="track/performance_stats.json"
    ["进化规则"]="track/evolution_rules.json"
)

for name in "${!files[@]}"; do
    file=${files[$name]}
    if [ -f "$file" ]; then
        size=$(stat -f%z "$file" 2>/dev/null || echo "N/A")
        echo "  ✅ $name: $file (${size}字节)"
    else
        echo "  ❌ $name: $file 缺失"
    fi
done

echo ""
echo "📈 步骤4: 检查日志状态"
echo "----------------------------------------"
latest_log=$(ls -t logs/yoga_*.log 2>/dev/null | head -1)
if [ -n "$latest_log" ]; then
    log_size=$(stat -f%z "$latest_log" 2>/dev/null || echo "N/A")
    log_time=$(stat -f%Sm "$latest_log" 2>/dev/null || echo "N/A")
    echo "  ✅ 最新日志: $(basename $latest_log)"
    echo "     大小: ${log_size}字节"
    echo "     时间: ${log_time}"
else
    echo "  ⚠️  无日志文件"
fi

echo ""
echo "🎯 步骤5: 系统就绪状态"
echo "----------------------------------------"
# 综合评估
issues=0
if ps aux | grep "jaeger_live_sentry.py" | grep -v grep > /dev/null; then
    if ollama list | grep -q "yoga-llama-enhanced"; then
        if [ -f "config.json" ] && [ -f "yoga_ai_integration.py" ]; then
            echo "  ✅ 系统完全就绪"
            echo "  🚀 可以开始周一交易"
        else
            echo "  ⚠️  系统基本就绪，但缺少配置文件"
            issues=$((issues+1))
        fi
    else
        echo "  ❌ AI模型未加载"
        issues=$((issues+1))
    fi
else
    echo "  ❌ 实时监控未运行"
    issues=$((issues+1))
fi

echo ""
echo "============================================================"
if [ $issues -eq 0 ]; then
    echo "✅ 所有检查通过！系统已为周一开盘做好准备！"
else
    echo "⚠️  发现 $issues 个问题，请在上方查看详细信息"
fi
echo "============================================================"
