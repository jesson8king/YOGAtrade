#!/bin/bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base

echo "== 语法检查 =="
python3 -c "import py_compile; py_compile.compile('jaeger_narrative_tracker.py', doraise=True); print('✅ tracker OK')"
python3 -c "import py_compile; py_compile.compile('jaeger_sentinel.py', doraise=True); print('✅ sentinel OK')"
python3 -c "import py_compile; py_compile.compile('relay_server.py', doraise=True); print('✅ relay OK')"

echo ""
echo "== 服务状态 =="
systemctl is-active yoga-scheduler yoga-sentinel yoga-sentry jaeger-relay

echo ""
echo "== Relay 健康 =="
curl -s http://127.0.0.1:5088/health

echo ""
echo "== 进程检查 =="
ps aux | grep -E "yoga|jaeger|relay|sentinel|sentry" | grep -v grep | awk '{print $1, $2, $3, $4, $9, $11, $12, $13}'

echo ""
echo "== 今日盘后任务执行检查 =="
grep -v '非交易时段' logs/yoga_20260415.log | grep -v '分钟后唤醒' | grep -E '17:1[0-9]|18:0' | head -15

echo ""
echo "全部验证完成"
