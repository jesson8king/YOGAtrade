#!/bin/bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base

echo "═══════════════════════════════════════════════════════════════"
echo "  YOGA 深度审计 Part 2"
echo "═══════════════════════════════════════════════════════════════"

echo ""
echo "## A. 调度器关键任务执行时间线 (过滤休眠日志)"
echo "---"
grep -v '非交易时段' logs/yoga_20260415.log | grep -v '分钟后唤醒' | grep -E '^\[0[789]|^\[1[0-9]|^\[2[0-3]|执行|完成|启动|ERROR|超时|失败|kpl|KPL|kaipanla|auction|finbert|garch|sector|watch_list|pipeline|brain|signal|narrative|overnight|prediction|convergence|linkage|emotion|scanner|hunter|rider|dragon|resonance|news|radar|monitor|doctor|report' | head -200

echo ""
echo "## B. KPL 开盘啦相关日志 (全量)"
echo "---"
grep -i 'kpl\|kaipanla\|开盘啦' logs/yoga_20260415.log | head -50

echo ""
echo "## C. 今日任务执行统计"
echo "---"
echo "总日志行数(除休眠): $(grep -v '非交易时段' logs/yoga_20260415.log | grep -v '分钟后唤醒' | wc -l)"
echo "ERROR: $(grep -c 'ERROR\|error\|Error' logs/yoga_20260415.log)"
echo "超时/TIMEOUT: $(grep -c '超时\|TIMEOUT\|timed.out' logs/yoga_20260415.log)"
echo "成功完成: $(grep -c '✅\|完成\|completed\|SUCCESS' logs/yoga_20260415.log)"

echo ""
echo "## D. 调度器任务注册表"
echo "---"
python3 -c "
import importlib.util, sys
spec = importlib.util.spec_from_file_location('ys', 'yoga_scheduler.py')
mod = importlib.util.module_from_spec(spec)
# Don't execute, just read source
with open('yoga_scheduler.py') as f:
    content = f.read()
import re
# Find task_list entries
tasks = re.findall(r\"\('(\d{2}:\d{2})',\s*'([^']+)'\)\", content)
print(f'注册任务总数: {len(tasks)}')
for t, name in sorted(tasks):
    print(f'  {t}  {name}')
" 2>&1

echo ""
echo "## E. 今日缺失但应该存在的文件"
echo "---"
TODAY=$(date +%Y%m%d)
for f in \
  track/kpl_emotion_${TODAY}.json \
  track/kpl_limit_up_${TODAY}.json \
  track/kpl_auction_data_${TODAY}.json \
  track/kpl_concept_hot_${TODAY}.json \
  track/auction_judge_${TODAY}.json \
  track/finbert_scores_${TODAY}.json \
  track/garch_forecast.json \
  track/sector_rotation.json \
  track/watch_list.json \
  track/logic_screener_${TODAY}.json \
  track/pipeline_report_${TODAY}.json \
  ; do
  if [ ! -f "$f" ]; then
    echo "  ❌ MISSING: $f"
  else
    echo "  ✅ EXISTS: $f ($(stat -c%s $f)B, mod:$(stat -c%y $f | cut -d' ' -f2 | cut -d'.' -f1))"
  fi
done

echo ""
echo "## F. yoga_scheduler.py 中 kpl/kaipanla 相关代码"
echo "---"
grep -n -i 'kpl\|kaipanla' yoga_scheduler.py | head -30

echo ""
echo "## G. yoga_engine_intel.py 中 kpl 相关函数"
echo "---"
grep -n -i 'kpl\|kaipanla' yoga_engine_intel.py 2>/dev/null | head -30

echo ""
echo "## H. 盘后任务执行记录 (18:00-23:59)"
echo "---"
grep -v '非交易时段' logs/yoga_20260415.log | grep -v '分钟后唤醒' | grep -E '^\[1[89]|^\[2[0-3]' | head -80

echo ""
echo "## I. Relay 健康状态"
echo "---"
curl -s http://127.0.0.1:5088/health 2>/dev/null || echo "RELAY_DOWN"

echo ""
echo "## J. 内存和磁盘"
echo "---"
free -m | head -3
echo "---"
df -h / | tail -1

echo ""
echo "## K. watch_list 和 sector_rotation 的真实路径"
echo "---"
find track/ -name 'watch_list*' -o -name 'watchlist*' 2>/dev/null | head -10
echo "---"
ls -la track/sector_rotation* 2>/dev/null | tail -3
echo "---"
# Check if sector_rotation.json is a symlink or different naming
ls -la track/sector_rotation.json 2>/dev/null || echo "sector_rotation.json not found (only dated versions exist)"

echo ""
echo "## L. 盘中实时模块 (intraday_hunter, live_risk) 日志"
echo "---"
grep -i 'IntraHunter\|LiveRisk\|live_risk\|intraday' logs/yoga_20260415.log | grep -v '分钟后唤醒' | tail -30

echo ""
echo "═══ 审计完成 ═══"
