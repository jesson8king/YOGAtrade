#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧠 yoga_hermes.py — YOGA V19 Hermes 认知中枢
============================================================
Hermes 不是一个外挂模块，它是 YOGA 系统的中枢神经系统。

四层认知架构：
  Layer 1: 决策日志 (Decision Journal) — 系统的"黑匣子"
  Layer 2: 情景记忆 (Episodic Memory)  — 系统的"经验库"
  Layer 3: 态势感知 (Situation Awareness) — 系统的"直觉"
  Layer 4: 反应层   (Reactor)          — 系统的"反射弧"

统一入口:
  python3 yoga_hermes.py status        # 查看 Hermes 状态
  python3 yoga_hermes.py ask "..."     # 自然语言查询
  python3 yoga_hermes.py review        # 近期决策回顾
  python3 yoga_hermes.py insight       # 语义记忆洞察
  python3 yoga_hermes.py awareness     # 当前态势简报
  python3 yoga_hermes.py replay DATE   # 重放某日决策链路
  python3 yoga_hermes.py distill       # 手动触发记忆蒸馏
  python3 yoga_hermes.py reflect       # 手动触发决策反思
============================================================
"""
import os
import sys
import json
from datetime import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_PATH)

MODULE = "Hermes"
HERMES_VERSION = "V19.0"

def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 🧠 [{MODULE}] {msg}", flush=True)


# ============================================================
#  Hermes 统一调度：蒸馏 + 反思（由 scheduler 定时调用）
# ============================================================

def run_daily_hermes():
    """
    每日 Hermes 认知维护（建议在 evolution 之后运行）
    1. 回写决策结果 (outcomes backfill)
    2. 蒸馏当日情景记忆
    3. 对 WRONG 案例生成 AI 反思
    4. 检查是否需要语义蒸馏（每14天）
    """
    _log(f"═══ Hermes {HERMES_VERSION} 每日认知维护 ═══")

    # Step 1: 回写决策日志的 outcomes
    try:
        from yoga_hermes_journal import backfill_outcomes
        filled = backfill_outcomes()
        _log(f"Step1 outcomes回写: {filled}条")
    except Exception as e:
        _log(f"⚠️ Step1 outcomes回写失败: {e}")

    # Step 2: 生成 AI 反思（对 WRONG 案例）
    try:
        from yoga_hermes_journal import generate_reflections
        reflected = generate_reflections()
        _log(f"Step2 AI反思: {reflected}条")
    except Exception as e:
        _log(f"⚠️ Step2 AI反思失败: {e}")

    # Step 3: 蒸馏当日情景
    try:
        from yoga_hermes_memory import distill_daily_episode
        today = datetime.now().strftime('%Y%m%d')
        episode = distill_daily_episode(today)
        status = episode.get('status', '?')
        _log(f"Step3 情景蒸馏: {status}")
    except Exception as e:
        _log(f"⚠️ Step3 情景蒸馏失败: {e}")

    # Step 4: 检查语义蒸馏（每14天）
    try:
        from yoga_hermes_memory import maybe_consolidate_semantic
        did = maybe_consolidate_semantic()
        if did:
            _log("Step4 语义蒸馏: 已执行 ✅")
        else:
            _log("Step4 语义蒸馏: 未到周期，跳过")
    except Exception as e:
        _log(f"⚠️ Step4 语义蒸馏失败: {e}")

    _log("═══ Hermes 每日维护完成 ═══")


# ============================================================
#  Hermes CLI 入口
# ============================================================

def cmd_status():
    """显示 Hermes 系统状态"""
    print(f"\n{'='*55}")
    print(f"  🧠 YOGA Hermes {HERMES_VERSION} — 认知中枢状态")
    print(f"{'='*55}")

    # 决策日志统计
    journal_dir = os.path.join(BASE_PATH, 'track', 'hermes_journal')
    j_count = len([f for f in os.listdir(journal_dir) if f.endswith('.json')]) if os.path.isdir(journal_dir) else 0
    print(f"\n  📓 决策日志: {j_count} 条记录")

    # 情景记忆统计
    ep_dir = os.path.join(BASE_PATH, 'track', 'hermes_episodes')
    ep_count = len([f for f in os.listdir(ep_dir) if f.endswith('.json')]) if os.path.isdir(ep_dir) else 0
    print(f"  🎭 情景记忆: {ep_count} 天")

    # 语义记忆
    sem_file = os.path.join(BASE_PATH, 'track', 'hermes_semantic.json')
    if os.path.exists(sem_file):
        sem = json.load(open(sem_file))
        insights = sem.get('insights', [])
        print(f"  🧬 语义记忆: {len(insights)} 条洞察")
        if insights:
            latest = insights[-1]
            print(f"     最新: [{latest.get('regime','?')}] {latest.get('insight','')[:50]}...")
    else:
        print("  🧬 语义记忆: 尚未建立")

    # 工作记忆
    wm_file = os.path.join(BASE_PATH, 'track', 'hermes_working.json')
    if os.path.exists(wm_file):
        wm = json.load(open(wm_file))
        print(f"  💡 工作记忆: {wm.get('date','?')} | {len(wm.get('events',[]))} 事件")
    else:
        print("  💡 工作记忆: 空")

    print(f"\n{'='*55}\n")


def cmd_review(days=5):
    """近期决策回顾"""
    try:
        from yoga_hermes_journal import get_recent_decisions
        decisions = get_recent_decisions(days=days)
        if not decisions:
            print("暂无决策记录")
            return
        print(f"\n📋 最近{days}天决策回顾:\n")
        for d in decisions:
            date = d.get('date', '?')
            session = d.get('session', '?')
            picks = d.get('decisions', [])
            buys = [p for p in picks if p.get('action') == 'BUY']
            rejects = [p for p in picks if p.get('action') == 'REJECT']
            outcomes = d.get('outcomes', {})
            reflection = d.get('reflection', '')

            print(f"  [{date} {session}] BUY:{len(buys)} REJECT:{len(rejects)}")
            for p in buys:
                tc = p.get('ts_code', '')
                name = p.get('name', '')
                conf = p.get('confidence', '?')
                oc = outcomes.get(tc, {})
                t1 = oc.get('t1_pnl', '?')
                print(f"    ✅ {name}({tc}) conf={conf} → T+1:{t1}%")
            if reflection:
                print(f"    💭 反思: {reflection[:80]}...")
            print()
    except Exception as e:
        print(f"错误: {e}")


def cmd_insight():
    """显示当前活跃的语义记忆洞察"""
    try:
        from yoga_hermes_memory import get_active_insights
        insights = get_active_insights(max_items=10)
        if not insights:
            print("暂无语义记忆洞察（需要积累足够的决策数据）")
            return
        print(f"\n🧬 语义记忆 — {len(insights)} 条活跃洞察:\n")
        for i, ins in enumerate(insights, 1):
            regime = ins.get('regime', 'ALL')
            conf = ins.get('confidence', 0)
            print(f"  {i}. [{regime}][置信:{conf}] {ins.get('insight','')}")
            print(f"     触发: {ins.get('trigger','?')}")
            print(f"     建议: {ins.get('action','?')}")
            print()
    except Exception as e:
        print(f"错误: {e}")


def cmd_awareness():
    """显示当前态势感知简报"""
    try:
        from yoga_hermes_awareness import generate_awareness_brief
        brief = generate_awareness_brief()
        print(brief if brief else "无法生成态势简报（可能缺少市场数据）")
    except Exception as e:
        print(f"错误: {e}")


def cmd_ask(question, deep=False):
    """自然语言查询决策日志 / 深度数据分析"""
    if deep:
        return cmd_ask_deep(question)

    try:
        from yoga_hermes_journal import search_journals
        from jaeger_core import call_ai_chain_fast

        # 检索相关决策
        related = search_journals(question, max_results=5)
        if not related:
            print("未找到相关决策记录")
            return

        context = json.dumps(related, ensure_ascii=False, indent=2)
        prompt = f"""你是 YOGA 量化系统的决策助手。用户问了一个关于历史决策的问题。
请基于以下决策记录回答（简洁、准确）。

用户问题: {question}

相关决策记录:
{context[:3000]}

请直接回答，不要加前缀。"""

        answer = call_ai_chain_fast(prompt, module="Hermes")
        print(f"\n🧠 Hermes 回答:\n{answer}\n")
    except Exception as e:
        print(f"错误: {e}")


def cmd_ask_deep(question, source='cli'):
    """
    深度分析模式 — Hermes Agent 自主调取数据进行分析。
    通过 Qwen Function Calling 让 AI 按需调用数据工具。

    Args:
        question: 用户问题
        source: 来源标记 'cli' / 'telegram' / 'sentry'

    Returns:
        str: AI 回答文本（供 API 调用者使用），失败返回 None
    """
    print(f"\n{'='*55}")
    print(f"  🧠 YOGA Hermes — 深度分析模式 (Tool Use)")
    print(f"{'='*55}")
    print(f"  ❓ {question}")
    print(f"{'='*55}\n")

    try:
        from jaeger_core import call_qwen_with_tools
        from yoga_hermes_tools import TOOL_SCHEMAS, execute_tool, MAX_TOOL_CALLS

        # V20.1: 工具调用收集器
        _tool_call_log = []

        def _tracked_executor(tool_name, arguments):
            result = execute_tool(tool_name, arguments)
            _tool_call_log.append({
                'name': tool_name,
                'args': {k: str(v)[:50] for k, v in arguments.items()},
                'result_len': len(result),
            })
            return result

        # 系统提示词
        system_prompt = """你是 YOGA 量化交易系统的 Hermes 智能分析引擎。
你专精 A股短线打板交易，擅长分析涨跌停、连板、资金流向、板块轮动等数据。

你有以下能力：
- 可以通过工具函数实时查询市场数据（行情、K线、资金流向、涨跌停榜单、龙虎榜等）
- 请根据用户的问题，自主决定需要调取哪些数据
- 先获取数据，再基于数据给出专业分析

【核心规则 — 必须严格遵守】:
1. 你的回答必须100%基于工具返回的实际数据，严禁编造或使用你训练数据中的信息
2. 如果用户问"板块"，使用 get_block_flow 获取板块排名，回答必须列出板块名称、涨跌幅、资金净流入、领涨股
3. 如果用户问"个股"，使用 get_stock_snapshot 获取个股数据
4. 直接引用工具返回的数据字段（如行业名、涨跌幅、净额等），不要用其他来源的数据替换
5. 先简要说明查询了什么数据，然后直接展示数据结果
6. 如果涉及个股建议，给出三概率预测（高概率/中概率/低概率）
7. 用简洁的格式，数据优先，重点突出"""

        answer = call_qwen_with_tools(
            prompt=question,
            tools=TOOL_SCHEMAS,
            tool_executor=_tracked_executor,
            system_prompt=system_prompt,
            max_rounds=MAX_TOOL_CALLS,
            timeout=120,
            module="Hermes-Deep"
        )

        if answer:
            print(f"\n🧠 Hermes 深度分析:\n{'─'*50}")
            print(answer)
            print(f"{'─'*50}\n")

            # V20.1: 写入 Tool Use 查询日志
            try:
                from yoga_hermes_journal import record_tool_use_query
                record_tool_use_query(question, _tool_call_log, answer, source=source)
            except Exception as e:
                print(f"⚠️ Tool Use 日志记录失败: {e}")
        else:
            print("❌ 深度分析失败，请检查 AI 服务和 Relay 状态")

        return answer

    except ImportError as e:
        print(f"❌ 模块导入失败: {e}")
        print("  请确认 yoga_hermes_tools.py 已部署到 jaeger_base 目录")
        return None
    except Exception as e:
        print(f"❌ 深度分析异常: {e}")
        import traceback
        traceback.print_exc()
        return None


def cmd_replay(date_str):
    """重放某日完整决策链路"""
    try:
        from yoga_hermes_journal import load_journals_by_date
        journals = load_journals_by_date(date_str)
        if not journals:
            print(f"未找到 {date_str} 的决策记录")
            return
        print(f"\n🔄 重放 {date_str} 决策链路:\n")
        for j in journals:
            print(f"  ⏰ {j.get('timestamp','')} [{j.get('session','')}]")
            print(f"  📊 Regime: {j.get('regime',{}).get('type','?')} ({j.get('regime',{}).get('score','?')}分)")
            for d in j.get('decisions', []):
                action_icon = '✅' if d['action'] == 'BUY' else '❌'
                print(f"  {action_icon} {d.get('name','')} ({d.get('ts_code','')}) — {d['action']} conf={d.get('confidence','?')}")
                print(f"     理由: {d.get('rationale','?')[:80]}")
            outcomes = j.get('outcomes', {})
            if outcomes:
                print(f"  📈 结果:")
                for tc, oc in outcomes.items():
                    print(f"     {tc}: T+1={oc.get('t1_pnl','?')}% T+3={oc.get('t3_pnl','?')}% [{oc.get('verdict','?')}]")
            if j.get('reflection'):
                print(f"  💭 反思: {j['reflection'][:100]}")
            print()
    except Exception as e:
        print(f"错误: {e}")


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("用法: python3 yoga_hermes.py <command>")
        print("  status          — Hermes 状态")
        print("  review          — 近期决策回顾")
        print("  insight         — 语义记忆洞察")
        print("  awareness       — 态势感知简报")
        print("  ask \"...\"      — 自然语言查询（决策日志）")
        print("  ask --deep \"...\" — 深度分析（AI自主调取数据）")
        print("  replay DATE     — 重放某日决策")
        print("  distill         — 手动蒸馏")
        print("  reflect         — 手动反思")
        print("  daily           — 每日维护（scheduler调用）")
        sys.exit(0)

    cmd = sys.argv[1]
    if cmd == 'status':
        cmd_status()
    elif cmd == 'review':
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 5
        cmd_review(days)
    elif cmd == 'insight':
        cmd_insight()
    elif cmd == 'awareness':
        cmd_awareness()
    elif cmd == 'ask' and len(sys.argv) > 2:
        # 检查 --deep 标志
        args = sys.argv[2:]
        deep = '--deep' in args
        if deep:
            args = [a for a in args if a != '--deep']
        question = ' '.join(args)
        if question:
            cmd_ask(question, deep=deep)
        else:
            print("请提供问题，例如: ask --deep \"当前连板天梯高度如何？\"")
    elif cmd == 'replay' and len(sys.argv) > 2:
        cmd_replay(sys.argv[2])
    elif cmd == 'distill':
        from yoga_hermes_memory import distill_daily_episode, maybe_consolidate_semantic
        today = datetime.now().strftime('%Y%m%d')
        distill_daily_episode(today)
        maybe_consolidate_semantic()
    elif cmd == 'reflect':
        from yoga_hermes_journal import generate_reflections
        generate_reflections()
    elif cmd == 'daily':
        run_daily_hermes()
    else:
        print(f"未知命令: {cmd}")
