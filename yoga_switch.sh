#!/bin/zsh
# yoga_switch.sh — V18.0 Mac/VPS 调度器一键切换
# 用法:
#   ./yoga_switch.sh mac    # 切到 Mac 算力中心
#   ./yoga_switch.sh vps    # 回退到 VPS
#   ./yoga_switch.sh status # 查看当前状态

YOGA_VENV="/Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python3"
YOGA_BASE="/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
VPS_HOST="root@49.235.122.74"

case "$1" in
  mac)
    echo "🔄 切换到 Mac M4 算力中心..."
    
    # 1. 停 VPS scheduler (保留 relay + failsafe)
    ssh $VPS_HOST "systemctl stop yoga-scheduler yoga-sentinel yoga-sentry && echo 'VPS scheduler 已停止'"
    
    # 2. 启动 Mac scheduler
    launchctl load ~/Library/LaunchAgents/com.yoga.scheduler.plist 2>/dev/null
    echo "✅ Mac scheduler 已启动"
    echo ""
    echo "验证: $YOGA_VENV $YOGA_BASE/yoga_scheduler.py status"
    ;;
    
  vps)
    echo "🔄 回退到 VPS..."
    
    # 1. 停 Mac scheduler
    launchctl unload ~/Library/LaunchAgents/com.yoga.scheduler.plist 2>/dev/null
    echo "Mac scheduler 已停止"
    
    # 2. 启 VPS
    ssh $VPS_HOST "systemctl start yoga-scheduler yoga-sentinel yoga-sentry && echo '✅ VPS scheduler 已恢复'"
    ;;
    
  status)
    echo "═══ YOGA 调度器状态 ═══"
    echo ""
    echo "[Mac]"
    launchctl list | grep yoga && echo "  ✅ Mac scheduler 运行中" || echo "  ⏸ Mac scheduler 未运行"
    pgrep -f yoga_scheduler >/dev/null && echo "  ✅ yoga_scheduler 进程存在" || echo "  - 无 yoga_scheduler 进程"
    echo ""
    echo "[VPS]"
    ssh $VPS_HOST "systemctl is-active yoga-scheduler yoga-sentinel yoga-sentry yoga-failsafe 2>/dev/null"
    echo ""
    echo "[Tailscale]"
    /Applications/Tailscale.app/Contents/MacOS/Tailscale status
    ;;
    
  *)
    echo "用法: $0 {mac|vps|status}"
    ;;
esac
