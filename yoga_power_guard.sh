#!/bin/bash
# yoga_power_guard.sh — 交易时段电源管理
# 07:30 启用不睡眠 | 23:50 恢复正常
# 周末自动跳过

HOUR=$(date +%H)
MIN=$(date +%M)
NOW=$((HOUR * 60 + MIN))
DOW=$(date +%u)  # 1=周一 ... 7=周日

LOG="/tmp/yoga_power_guard.log"

# 周末不需要防睡眠
if [ "$DOW" -ge 6 ]; then
    sudo /usr/bin/pmset -b disablesleep 0
    echo "$(date): 🏖️ 周末，disablesleep OFF" >> "$LOG"
    exit 0
fi

# 交易日: 07:30 ~ 23:50 (450 ~ 1430 分钟)
TRADE_START=450
TRADE_END=1430

if [ $NOW -ge $TRADE_START ] && [ $NOW -le $TRADE_END ]; then
    sudo /usr/bin/pmset -b disablesleep 1
    echo "$(date): ✅ disablesleep ON ($HOUR:$MIN)" >> "$LOG"
else
    sudo /usr/bin/pmset -b disablesleep 0
    echo "$(date): 😴 disablesleep OFF ($HOUR:$MIN)" >> "$LOG"
fi
