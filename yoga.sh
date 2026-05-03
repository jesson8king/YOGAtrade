#!/bin/bash
# YOGA V21 快捷命令 — 输入 yoga 即可使用
# 安装: 已自动添加到 ~/.zshrc

YOGA_DIR="$HOME/Documents/YOGA_SYSTEM"
VENV="$YOGA_DIR/.venv/bin/python3"
BASE="$YOGA_DIR/jaeger_base"

# 颜色
G='\033[92m'; Y='\033[93m'; C='\033[96m'; B='\033[1m'; R='\033[0m'

show_menu() {
    echo ""
    echo -e "${B}${C}╔═══════════════════════════════════════╗${R}"
    echo -e "${B}${C}║   🏛️  YOGA V21 快捷命令面板          ║${R}"
    echo -e "${B}${C}╚═══════════════════════════════════════╝${R}"
    echo ""
    echo -e "${B}📊 查看类${R}"
    echo -e "  ${G}yoga hud${R}        → 系统全局仪表盘"
    echo -e "  ${G}yoga status${R}     → V21 生态状态"
    echo -e "  ${G}yoga check${R}      → 全链路健康检查"
    echo -e "  ${G}yoga pos${R}        → 当前持仓"
    echo -e "  ${G}yoga regime${R}     → 市场环境"
    echo -e "  ${G}yoga top10${R}      → 核心观察池"
    echo ""
    echo -e "${B}🔍 诊断类${R}"
    echo -e "  ${G}yoga look 603202${R} → 个股全量诊断"
    echo -e "  ${G}yoga news${R}        → 最新消息"
    echo ""
    echo -e "${B}⚡ 执行类${R}"
    echo -e "  ${G}yoga scan${R}       → 立即全市场扫描"
    echo -e "  ${G}yoga summary${R}    → 立即生成盯盘摘要"
    echo -e "  ${G}yoga review${R}     → 立即收盘复盘"
    echo ""
    echo -e "${B}📋 策略类${R}"
    echo -e "  ${G}yoga assess${R}     → Hunter 近7天表现"
    echo -e "  ${G}yoga audit${R}      → 技能审计"
    echo -e "  ${G}yoga journal${R}    → 决策日志胜率统计"
    echo ""
    echo -e "${B}💬 自然语言${R}"
    echo -e "  ${G}yoga ask 看看603202${R}  → 自然语言意图路由"
    echo -e "  ${G}yoga ask 大盘怎么样${R}  → 自动调用正确命令"
    echo ""
    echo -e "${B}📖 帮助${R}"
    echo -e "  ${G}yoga manual${R}     → 打开系统手册"
    echo -e "  ${G}yoga watch${R}      → 实时HUD(10秒刷新)"
    echo -e "  ${G}yoga log${R}        → 查看调度器日志"
    echo ""
}

case "${1:-}" in
    # 查看类
    hud)        cd "$BASE" && "$VENV" yoga_hud.py ;;
    status)     cd "$BASE" && "$VENV" yoga_engine_intel.py hermes-v21-status ;;
    check)      cd "$BASE" && "$VENV" yoga_engine_intel.py profile-validate ;;
    pos)        cd "$BASE" && "$VENV" yoga_query.py position ;;
    regime)     cd "$BASE" && "$VENV" yoga_query.py regime ;;
    top10)      cd "$BASE" && "$VENV" yoga_query.py top10 ;;

    # 诊断类
    look)       cd "$BASE" && "$VENV" yoga_query.py all "${2:-}" ;;
    news)       cd "$BASE" && "$VENV" yoga_query.py news ;;

    # 执行类
    scan)       cd "$BASE" && "$VENV" yoga_query.py run-scan ;;
    summary)    cd "$BASE" && "$VENV" yoga_query.py run-summary ;;
    review)     cd "$BASE" && "$VENV" yoga_query.py run-review ;;

    # 策略类
    assess)     cd "$BASE" && "$VENV" yoga_overseer.py assess ;;
    audit)      cd "$BASE" && "$VENV" yoga_engine_intel.py skill-audit ;;
    journal)    cd "$BASE" && "$VENV" yoga_intent_router.py journal-stats ;;

    # 自然语言
    ask)        cd "$BASE" && "$VENV" yoga_intent_router.py "${@:2}" ;;

    # 帮助类
    manual)     open "$YOGA_DIR/YOGA_V21_系统手册.md" ;;
    watch)      cd "$BASE" && "$VENV" yoga_hud.py --watch ;;
    log)        tail -30 "$BASE/logs/scheduler.log" ;;
    web)        cd "$BASE" && "$VENV" yoga_dashboard.py & sleep 1 && open http://localhost:5100 ;;

    # 默认显示菜单
    *)          show_menu ;;
esac
