#!/usr/bin/env python3
"""
YOGA V21 — 自然语言意图路由器 + 决策日志闭环
让 Hermes Bot 听懂中文自然语言，自动调用正确的 Skill，
并将每一个 BUY/SELL/WATCH 决策写入日志，接入回测飞轮。

用法（被 SOUL.md 指导 Hermes 自动调用）:
    python3 yoga_intent_router.py "帮我看看603202怎么样"
    python3 yoga_intent_router.py "现在大盘什么情况"
    python3 yoga_intent_router.py "建议买入603202 目标5%"
    python3 yoga_intent_router.py journal-stats          # 决策日志统计
"""
import os, sys, re, json
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')
JOURNAL_PATH = os.path.join(TRACK, 'decision_journal.jsonl')

# ═══════════════════════════════════════════════════
#  意图识别规则（轻量正则，零API消耗）
# ═══════════════════════════════════════════════════

INTENT_RULES = [
    # (模式, 意图, 需要提取代码?)
    # ── 个股诊断 ──
    (r'(?:看看|分析|诊断|怎么样|什么情况|走势|技术面)\s*(\d{6})', 'stock_diagnose', True),
    (r'(\d{6})\s*(?:怎么样|什么情况|走势|能不能买)', 'stock_diagnose', True),
    (r'(?:K线|k线|日线)\s*(\d{6})', 'stock_kline', True),

    # ── 行情查询 ──
    (r'(?:行情|报价|现价|价格)\s*(\d{6})', 'stock_quote', True),

    # ── 大盘/环境 ──
    (r'(?:大盘|环境|市场|指数|regime)', 'regime', False),
    (r'(?:情绪|市场情绪|恐慌|贪婪)', 'regime', False),

    # ── 持仓 ──
    (r'(?:持仓|仓位|我的股票|现在持有)', 'position', False),

    # ── 新闻 ──
    (r'(?:新闻|消息|利好|利空|公告)', 'news', False),

    # ── Top10 ──
    (r'(?:候选|推荐|选股|观察池|top10|目标股)', 'top10', False),

    # ── 系统 ──
    (r'(?:系统状态|健康|巡检|check)', 'system_check', False),
    (r'(?:HUD|仪表盘|面板|全局)', 'hud', False),

    # ── 触发任务 ──
    (r'(?:扫描|扫一遍|全市场)', 'run_scan', False),
    (r'(?:复盘|收盘总结|盘后总结)', 'run_review', False),
    (r'(?:盯盘摘要|盘中总结)', 'run_summary', False),
    (r'(?:抓新闻|更新新闻)', 'run_news', False),

    # ── 策略 ──
    (r'(?:策略表现|Hunter|胜率|回测)', 'assess', False),

    # ── 交易意图（会触发决策日志）──
    (r'(?:建议)?(?:买入|建仓|加仓)\s*(\d{6})', 'decision_buy', True),
    (r'(?:建议)?(?:卖出|清仓|止盈|止损)\s*(\d{6})', 'decision_sell', True),
    (r'(?:观望|等等看|不急|暂时不动)\s*(\d{6})?', 'decision_watch', True),
]

# 意图 → yoga_query 命令映射
INTENT_TO_CMD = {
    'stock_diagnose': lambda code: f'all {code}',
    'stock_quote':    lambda code: f'quote {code}',
    'stock_kline':    lambda code: f'kline {code}',
    'regime':         lambda _: 'regime',
    'position':       lambda _: 'position',
    'news':           lambda _: 'news',
    'top10':          lambda _: 'top10',
    'system_check':   lambda _: 'system-status',
    'hud':            lambda _: '__hud__',
    'run_scan':       lambda _: 'run-scan',
    'run_review':     lambda _: 'run-review',
    'run_summary':    lambda _: 'run-summary',
    'run_news':       lambda _: 'run-news',
    'assess':         lambda _: '__assess__',
}


def classify_intent(text: str) -> dict:
    """识别用户自然语言意图"""
    text = text.strip()
    for pattern, intent, extract_code in INTENT_RULES:
        m = re.search(pattern, text)
        if m:
            code = m.group(1) if extract_code and m.lastindex else None
            return {'intent': intent, 'code': code, 'raw': text, 'matched': pattern}
    return {'intent': 'unknown', 'code': None, 'raw': text, 'matched': None}


def route_and_execute(text: str) -> str:
    """路由意图并执行对应命令，返回输出"""
    result = classify_intent(text)
    intent = result['intent']
    code = result['code']

    # 决策类意图 → 记录日志 + 执行
    if intent.startswith('decision_'):
        return _handle_decision(intent, code, text)

    # 命令映射
    if intent in INTENT_TO_CMD:
        cmd = INTENT_TO_CMD[intent](code or '')
        if cmd == '__hud__':
            return _exec_python('yoga_hud', 'YogaHUD().render()')
        if cmd == '__assess__':
            return _exec_python('yoga_overseer', 'Overseer().assess_hunter_performance()')
        return _exec_cmd(cmd)

    return f"🤔 没有理解你的意思: \"{text}\"\n💡 试试: 看看603202 / 大盘怎么样 / 持仓 / 扫描选股"


def _exec_cmd(cmd: str) -> str:
    """调用 yoga_query.py"""
    import subprocess
    venv_py = os.path.join(os.path.dirname(BASE), '.venv', 'bin', 'python3')
    query_py = os.path.join(BASE, 'yoga_query.py')
    args = [venv_py, query_py] + cmd.split()
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30, cwd=BASE)
        return r.stdout or r.stderr or '(无输出)'
    except Exception as e:
        return f"❌ 执行失败: {e}"


def _exec_python(module: str, expr: str) -> str:
    """直接导入模块执行"""
    try:
        sys.path.insert(0, BASE)
        mod = __import__(module)
        result = eval(f"mod.{expr}")
        return str(result) if result else '✅ 完成'
    except Exception as e:
        return f"❌ {e}"


# ═══════════════════════════════════════════════════
#  决策日志（每条 BUY/SELL/WATCH 决策自动记录）
# ═══════════════════════════════════════════════════

def _handle_decision(intent: str, code: str, raw_text: str) -> str:
    """处理交易决策意图：记录日志 + 执行"""
    action_map = {
        'decision_buy': 'BUY',
        'decision_sell': 'SELL',
        'decision_watch': 'WATCH',
    }
    action = action_map.get(intent, 'UNKNOWN')

    # 提取理由（去掉代码和动作词）
    reason = re.sub(r'(建议|买入|卖出|清仓|建仓|加仓|止盈|止损|观望|等等看)\s*\d*', '', raw_text).strip()
    if not reason:
        reason = raw_text

    entry = {
        'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'date': datetime.now().strftime('%Y%m%d'),
        'action': action,
        'code': code,
        'reason': reason,
        'source': 'hermes_bot',
        'verified': False,
        'result': None,
    }

    # 写入日志
    os.makedirs(os.path.dirname(JOURNAL_PATH), exist_ok=True)
    with open(JOURNAL_PATH, 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')

    output = f"📝 决策已记录: {action} {code or '(无代码)'}\n"
    output += f"   理由: {reason}\n"
    output += f"   日志: decision_journal.jsonl\n"

    # BUY/SELL 额外执行诊断
    if code and action in ('BUY', 'SELL'):
        output += f"\n--- 个股诊断 ---\n"
        output += _exec_cmd(f'all {code}')

    return output


def journal_stats() -> str:
    """决策日志统计 + 回测胜率"""
    if not os.path.exists(JOURNAL_PATH):
        return "📊 决策日志为空，还没有记录任何决策。"

    entries = []
    with open(JOURNAL_PATH, 'r', encoding='utf-8') as f:
        for line in f:
            try:
                entries.append(json.loads(line.strip()))
            except:
                continue

    if not entries:
        return "📊 决策日志为空。"

    total = len(entries)
    buys = [e for e in entries if e['action'] == 'BUY']
    sells = [e for e in entries if e['action'] == 'SELL']
    watches = [e for e in entries if e['action'] == 'WATCH']
    verified = [e for e in buys if e.get('verified')]
    hits = [e for e in verified if e.get('result', {}).get('hit')]

    lines = [
        f"📊 决策日志统计 (共{total}条)",
        f"═" * 40,
        f"  BUY:   {len(buys)}条",
        f"  SELL:  {len(sells)}条",
        f"  WATCH: {len(watches)}条",
        f"",
        f"回测结果:",
        f"  已验证: {len(verified)}/{len(buys)} BUY决策",
        f"  命中:   {len(hits)}/{len(verified) or 1} = {len(hits)/(len(verified) or 1):.0%}",
    ]

    # 最近5条
    lines.append(f"\n最近5条决策:")
    for e in entries[-5:]:
        v = '✅' if e.get('verified') else '⏳'
        lines.append(f"  {v} [{e['date']}] {e['action']} {e.get('code', '?')} - {e.get('reason', '')[:40]}")

    return '\n'.join(lines)


def backfill_journal():
    """回测日志中的 BUY 决策（接入现有 pick_result 飞轮）"""
    if not os.path.exists(JOURNAL_PATH):
        print("日志为空")
        return

    entries = []
    with open(JOURNAL_PATH, 'r', encoding='utf-8') as f:
        for line in f:
            try:
                entries.append(json.loads(line.strip()))
            except:
                continue

    updated = 0
    for e in entries:
        if e['action'] != 'BUY' or e.get('verified') or not e.get('code'):
            continue
        # 检查是否有T+1/T+2数据
        try:
            from yoga_query import code_to_ts
            ts_code = code_to_ts(e['code'])
            buy_date = e['date']

            # 查 pick 文件中的验证结果
            pick_file = os.path.join(TRACK, f'pick_{buy_date}.json')
            if os.path.exists(pick_file):
                with open(pick_file, 'r') as f2:
                    pick = json.load(f2)
                picks = (pick.get('result') or {}).get('picks', [])
                for p in picks:
                    if p.get('ts_code') == ts_code or e['code'] in str(p):
                        e['verified'] = True
                        e['result'] = {
                            'hit': p.get('hit', False),
                            'max_return': p.get('max_return', 0),
                        }
                        updated += 1
                        break
        except:
            continue

    if updated > 0:
        with open(JOURNAL_PATH, 'w', encoding='utf-8') as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + '\n')

    print(f"✅ 回填完成: {updated}条 BUY 决策已验证")


# ═══════════════════════════════════════════════════
#  CLI 入口
# ═══════════════════════════════════════════════════

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    cmd = sys.argv[1]
    if cmd == 'journal-stats':
        print(journal_stats())
    elif cmd == 'journal-backfill':
        backfill_journal()
    else:
        text = ' '.join(sys.argv[1:])
        print(route_and_execute(text))
