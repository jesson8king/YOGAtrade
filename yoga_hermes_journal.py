#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📓 yoga_hermes_journal.py — Layer 1: 决策日志系统
============================================================
YOGA 系统的"黑匣子"。

每次 Brain 做完决策，自动记录完整的决策上下文、推理过程、最终结论。
T+1/T+3 后自动回写实际结果，并由 AI 生成决策反思。

核心 API:
  record_decision()      — Brain 调用：记录一次决策
  backfill_outcomes()     — Performance 调用：回写实际结果
  generate_reflections()  — Hermes daily 调用：AI 生成反思
  get_recent_decisions()  — Memory/CLI 调用：检索近期决策
  search_journals()       — CLI 调用：关键词检索
============================================================
"""
import os
import sys
import json
import glob
from datetime import datetime, timedelta

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_PATH)

MODULE = "Journal"
JOURNAL_DIR = os.path.join(BASE_PATH, 'track', 'hermes_journal')

def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 📓 [{MODULE}] {msg}", flush=True)


def _ensure_dir():
    os.makedirs(JOURNAL_DIR, exist_ok=True)


# ============================================================
#  Core: 记录决策
# ============================================================

def record_decision(decision: dict, env_info: dict,
                    stock_data_list: list = None,
                    context_snapshot: dict = None,
                    session: str = 'auto'):
    """
    Brain 调用：记录一次完整的 AI 决策。

    Args:
        decision: Brain 的决策输出（包含 picks 等）
        env_info: 环境信息（env_score, regime 等）
        stock_data_list: 候选股票数据列表
        context_snapshot: 上下文快照（精简版，由调用方构建）
        session: 'morning' / 'evening' / 'auto'(自动判断)
    """
    _ensure_dir()

    if session == 'auto':
        hour = datetime.now().hour
        session = 'morning' if hour < 15 else 'evening'

    today = datetime.now().strftime('%Y%m%d')
    ts = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
    decision_id = f"{today}_{session}_{datetime.now().strftime('%H%M%S')}"

    # 构建上下文快照（如果调用方没提供）
    if context_snapshot is None:
        context_snapshot = _build_default_snapshot(env_info, stock_data_list)

    # 提取 regime 信息
    regime = {}
    try:
        regime_file = os.path.join(BASE_PATH, 'track', 'regime_today.json')
        if os.path.exists(regime_file):
            with open(regime_file) as f:
                _r = json.load(f)
            regime = {
                'type': _r.get('regime_type', 'UNKNOWN'),
                'score': _r.get('score', 0),
            }
    except Exception:
        pass

    # 提取决策列表
    decisions = []
    for pick in (decision or {}).get('picks', []):
        tc = pick.get('ts_code', '')
        decisions.append({
            'ts_code': tc,
            'name': pick.get('name', ''),
            'action': pick.get('action', 'UNKNOWN'),
            'confidence': pick.get('confidence', 0),
            'entry_price': pick.get('entry_price', ''),
            'stop_loss': pick.get('stop_loss', ''),
            'target': pick.get('target', ''),
            'position_pct': pick.get('position_pct', 0),
            'rationale': pick.get('reason', pick.get('rationale', '')),
        })

    # 如果 decision 本身有 market_comment 但没有 picks，记录空仓决策
    if not decisions:
        decisions.append({
            'ts_code': '',
            'name': '空仓',
            'action': 'HOLD_CASH',
            'confidence': 0,
            'rationale': (decision or {}).get('market_comment', '无 picks'),
        })

    journal_entry = {
        'decision_id': decision_id,
        'timestamp': ts,
        'date': today,
        'session': session,
        'regime': regime,
        'context_snapshot': context_snapshot,
        'decisions': decisions,
        'market_ok': (decision or {}).get('market_ok', False),
        'total_position': (decision or {}).get('total_position', 0),
        'outcomes': {},          # T+1/T+3 后回写
        'reflection': '',        # AI 反思后回写
    }

    # 追加写入当日 journal 文件（同一天可能有 morning + evening 两次）
    journal_file = os.path.join(JOURNAL_DIR, f'journal_{today}.json')
    entries = []
    if os.path.exists(journal_file):
        try:
            with open(journal_file) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]
        except Exception:
            entries = []

    entries.append(journal_entry)

    with open(journal_file, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    _log(f"✅ 决策记录: {decision_id} | {len(decisions)} 项 | {session}")
    return decision_id


def _build_default_snapshot(env_info: dict, stock_data_list: list = None) -> dict:
    """构建默认的上下文快照"""
    snapshot = {
        'env_score': env_info.get('env_score', '?'),
        'env_desc': str(env_info.get('env_desc', ''))[:200],
        'candidates_count': len(stock_data_list) if stock_data_list else 0,
    }

    # 尝试提取 brief 摘要
    try:
        intel_file = os.path.join(BASE_PATH, 'track', 'intel_brief.json')
        if os.path.exists(intel_file):
            with open(intel_file) as f:
                brief = json.load(f)
            ai_summary = brief.get('intelligence', {}).get('ai_summary', '')
            if ai_summary:
                snapshot['key_intel'] = ai_summary[:200]
    except Exception:
        pass

    # 尝试提取叙事主题
    try:
        nar_file = os.path.join(BASE_PATH, 'track', 'narrative_engine.json')
        if os.path.exists(nar_file):
            with open(nar_file) as f:
                nar = json.load(f)
            themes = nar.get('top_narratives', [])
            if themes:
                snapshot['narrative_theme'] = themes[0].get('title', '')[:100]
    except Exception:
        pass

    return snapshot


# ============================================================
#  Outcomes 回写
# ============================================================

def backfill_outcomes() -> int:
    """
    直接用 Tushare 获取收盘价，回写 journal 中每只股票的 T+1 表现。
    只处理有 BUY/WATCH 决策且无 outcomes 的条目。

    Returns:
        回写的条数
    """
    _ensure_dir()
    filled = 0

    # 获取 Tushare API
    try:
        import tushare as ts
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from jaeger_core import get_config
        pro = ts.pro_api(get_config('tushare_token'))
    except Exception as e:
        _log(f"⚠️ Tushare 初始化失败: {e}")
        return 0

    journal_files = sorted(glob.glob(os.path.join(JOURNAL_DIR, 'journal_*.json')))
    # 只处理最近 7 天，且跳过今天（今天还没收盘）
    today = datetime.now().strftime('%Y%m%d')
    cutoff = (datetime.now() - timedelta(days=7)).strftime('%Y%m%d')
    journal_files = [f for f in journal_files
                     if cutoff <= os.path.basename(f).replace('journal_','').replace('.json','') < today]

    for jf in journal_files:
        try:
            sig_date = os.path.basename(jf).replace('journal_','').replace('.json','')
            with open(jf) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]

            modified = False
            for entry in entries:
                existing_outcomes = entry.get('outcomes', {})
                for d in entry.get('decisions', []):
                    tc = d.get('ts_code', '')
                    action = d.get('action', '').upper()
                    if not tc or action not in ('BUY', 'WATCH'):
                        continue
                    if tc in existing_outcomes:
                        continue

                    # 获取信号日的收盘价作为基准
                    entry_price = d.get('entry_price', 0)
                    # 解析各种格式: "16.30-16.50", "7.46附近", "N/A", 数字
                    if isinstance(entry_price, str):
                        ep_str = entry_price.strip()
                        if ep_str in ('', 'N/A', '不适用', '无', 'NONE', '-'):
                            entry_price = 0
                        elif '-' in ep_str and not ep_str.startswith('-'):
                            # 区间格式: 取中间值
                            try:
                                parts = ep_str.split('-')
                                entry_price = (float(parts[0]) + float(parts[1])) / 2
                            except:
                                entry_price = 0
                        else:
                            # 可能有"附近"等后缀
                            import re
                            m = re.search(r'(\d+\.?\d*)', ep_str)
                            entry_price = float(m.group(1)) if m else 0
                    else:
                        try:
                            entry_price = float(entry_price) if entry_price else 0
                        except:
                            entry_price = 0

                    # 如果解析失败，从 Tushare 获取当日收盘价
                    if not entry_price:
                        try:
                            df = pro.daily(ts_code=tc, trade_date=sig_date, fields='close')
                            if df is not None and len(df) > 0:
                                entry_price = float(df.iloc[0]['close'])
                        except:
                            pass
                    if not entry_price:
                        continue

                    # 获取 T+1 收盘价
                    try:
                        # 获取信号日之后的第一个交易日
                        df_cal = pro.trade_cal(exchange='SSE', start_date=sig_date,
                                               end_date=(datetime.strptime(sig_date, '%Y%m%d') + timedelta(days=10)).strftime('%Y%m%d'),
                                               is_open='1')
                        trade_dates = sorted(df_cal['cal_date'].tolist())
                        t1_date = trade_dates[1] if len(trade_dates) > 1 else None

                        if t1_date:
                            df_t1 = pro.daily(ts_code=tc, trade_date=t1_date, fields='close')
                            if df_t1 is not None and len(df_t1) > 0:
                                t1_close = float(df_t1.iloc[0]['close'])
                                t1_pnl = round((t1_close - float(entry_price)) / float(entry_price) * 100, 2)
                                verdict = _calc_verdict(action, t1_pnl, None)
                                existing_outcomes[tc] = {
                                    't1_pnl': t1_pnl,
                                    't1_close': t1_close,
                                    'verdict': verdict,
                                }
                                filled += 1
                                modified = True
                                _log(f"  📝 {d.get('name','?')}({tc}) T+1={t1_pnl:+.2f}% [{verdict}]")
                    except Exception as e:
                        _log(f"  ⚠️ {tc} T+1获取失败: {e}")
                        continue

                entry['outcomes'] = existing_outcomes

            if modified:
                with open(jf, 'w', encoding='utf-8') as f:
                    json.dump(entries, f, ensure_ascii=False, indent=2)

        except Exception as e:
            _log(f"⚠️ outcomes回写失败 {os.path.basename(jf)}: {e}")

    return filled


def _calc_verdict(action: str, t1_pnl, t3_pnl) -> str:
    """根据 action + 实际收益 判定决策质量"""
    if t1_pnl is None:
        return 'PENDING'

    action_upper = action.upper()
    if action_upper in ('BUY', 'WATCH'):
        if t1_pnl >= 3:
            return 'STRONG_WIN'
        elif t1_pnl > 0:
            return 'WIN' if (t3_pnl is None or t3_pnl > 0) else 'WEAK_WIN'
        elif t1_pnl > -3:
            return 'WEAK_LOSS'
        else:
            return 'WRONG_BUY'
    elif action_upper == 'REJECT':
        if t1_pnl >= 5:
            return 'WRONG_REJECT'
        elif t1_pnl > 0:
            return 'MINOR_MISS'
        else:
            return 'CORRECT_REJECT'
    return 'UNKNOWN'


# ============================================================
#  AI 反思生成
# ============================================================

def generate_reflections() -> int:
    """
    对有 outcomes 但无 reflection 的 WRONG_ 案例，用 AI 生成反思。

    Returns:
        生成的反思条数
    """
    _ensure_dir()
    reflected = 0

    journal_files = sorted(glob.glob(os.path.join(JOURNAL_DIR, 'journal_*.json')))
    # 只处理最近 7 天的（避免处理太旧的数据）
    cutoff = (datetime.now() - timedelta(days=7)).strftime('%Y%m%d')
    journal_files = [f for f in journal_files
                     if os.path.basename(f).replace('journal_','').replace('.json','') >= cutoff]

    for jf in journal_files:
        try:
            with open(jf) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]

            modified = False
            for entry in entries:
                if entry.get('reflection'):
                    continue  # 已有反思，跳过
                outcomes = entry.get('outcomes', {})
                if not outcomes:
                    continue  # 无结果数据，跳过

                # 筛选需要反思的案例
                wrongs = {tc: oc for tc, oc in outcomes.items()
                          if oc.get('verdict', '').startswith('WRONG')}
                if not wrongs:
                    continue

                # 生成反思
                reflection = _ai_reflect(entry, wrongs)
                if reflection:
                    entry['reflection'] = reflection
                    modified = True
                    reflected += 1
                    _log(f"  💭 反思生成: {entry.get('decision_id','?')} ({len(wrongs)}个WRONG案例)")

            if modified:
                with open(jf, 'w', encoding='utf-8') as f:
                    json.dump(entries, f, ensure_ascii=False, indent=2)

        except Exception as e:
            _log(f"⚠️ 反思生成失败 {os.path.basename(jf)}: {e}")

    return reflected


def _ai_reflect(entry: dict, wrongs: dict) -> str:
    """用 AI 生成决策反思"""
    try:
        from jaeger_core import call_ai_chain_fast
    except ImportError:
        return ''

    # 构建 prompt
    context = entry.get('context_snapshot', {})
    decisions = entry.get('decisions', [])
    regime = entry.get('regime', {})

    decision_text = '\n'.join([
        f"  {d.get('name','')}({d.get('ts_code','')}) → {d.get('action','')} conf={d.get('confidence','')} 理由:{d.get('rationale','')[:100]}"
        for d in decisions
    ])

    wrong_text = '\n'.join([
        f"  {tc}: T+1={oc.get('t1_pnl','?')}% T+3={oc.get('t3_pnl','?')}% [{oc.get('verdict','')}]"
        for tc, oc in wrongs.items()
    ])

    prompt = f"""你是 YOGA 量化系统的决策复盘分析师。以下是一次决策记录及其结果。

决策时间: {entry.get('timestamp','')}
市场环境: regime={regime.get('type','?')} score={regime.get('score','?')}
环境概要: {context.get('env_desc','')[:150]}
关键情报: {context.get('key_intel','无')}

做出的决策:
{decision_text}

实际结果（标注WRONG的是错误决策）:
{wrong_text}

请用2-3句话写一段反思：
1. 决策时忽略或低估了什么关键信号？
2. 一句话教训（未来遇到类似情况该怎么做）

要求：简洁、具体、可操作。不要泛泛而谈。直接输出反思文字，不要加标题。"""

    result = call_ai_chain_fast(prompt, module=MODULE)
    if result and len(result.strip()) > 10:
        return result.strip()[:500]  # 限制长度
    return ''


# ============================================================
#  检索接口
# ============================================================

def get_recent_decisions(days: int = 5) -> list:
    """获取最近 N 天的决策记录"""
    _ensure_dir()
    cutoff = (datetime.now() - timedelta(days=days)).strftime('%Y%m%d')
    results = []

    journal_files = sorted(glob.glob(os.path.join(JOURNAL_DIR, 'journal_*.json')))
    for jf in journal_files:
        date_str = os.path.basename(jf).replace('journal_', '').replace('.json', '')
        if date_str < cutoff:
            continue
        try:
            with open(jf) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]
            results.extend(entries)
        except Exception:
            continue

    return results


def load_journals_by_date(date_str: str) -> list:
    """加载指定日期的所有 journal 条目"""
    _ensure_dir()
    journal_file = os.path.join(JOURNAL_DIR, f'journal_{date_str}.json')
    if not os.path.exists(journal_file):
        return []
    try:
        with open(journal_file) as f:
            entries = json.load(f)
        return entries if isinstance(entries, list) else [entries]
    except Exception:
        return []


def search_journals(keyword: str, max_results: int = 5) -> list:
    """关键词搜索 journal（名称/代码/理由/反思）"""
    _ensure_dir()
    results = []
    keyword_lower = keyword.lower()

    journal_files = sorted(glob.glob(os.path.join(JOURNAL_DIR, 'journal_*.json')),
                           reverse=True)  # 最新的在前

    for jf in journal_files[:30]:  # 最多搜索 30 天
        try:
            with open(jf) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]
            for entry in entries:
                text = json.dumps(entry, ensure_ascii=False).lower()
                if keyword_lower in text:
                    results.append(entry)
                    if len(results) >= max_results:
                        return results
        except Exception:
            continue

    return results


# ============================================================
#  供 Memory 调用：获取某日的决策统计
# ============================================================

def get_daily_stats(date_str: str) -> dict:
    """获取某日决策统计（供 Memory 蒸馏用）"""
    entries = load_journals_by_date(date_str)
    if not entries:
        return {}

    all_decisions = []
    all_outcomes = {}
    for entry in entries:
        all_decisions.extend(entry.get('decisions', []))
        all_outcomes.update(entry.get('outcomes', {}))

    buys = [d for d in all_decisions if d.get('action') in ('BUY', 'WATCH')]
    rejects = [d for d in all_decisions if d.get('action') == 'REJECT']

    wins = [tc for tc, oc in all_outcomes.items()
            if oc.get('verdict', '') in ('WIN', 'STRONG_WIN', 'WEAK_WIN')]
    wrongs = [tc for tc, oc in all_outcomes.items()
              if oc.get('verdict', '').startswith('WRONG')]
    
    reflections = [e.get('reflection', '') for e in entries if e.get('reflection')]

    return {
        'date': date_str,
        'total_decisions': len(all_decisions),
        'buys': len(buys),
        'rejects': len(rejects),
        'outcomes_count': len(all_outcomes),
        'wins': len(wins),
        'wrongs': len(wrongs),
        'regime': entries[0].get('regime', {}),
        'reflections': reflections,
        'best_call': _find_best(all_outcomes),
        'worst_call': _find_worst(all_outcomes),
    }


def _find_best(outcomes: dict) -> dict:
    """找到最佳决策"""
    best_tc, best_pnl = '', -999
    for tc, oc in outcomes.items():
        t1 = oc.get('t1_pnl', 0) or 0
        if t1 > best_pnl:
            best_pnl = t1
            best_tc = tc
    return {'ts_code': best_tc, 't1_pnl': best_pnl} if best_tc else {}


def _find_worst(outcomes: dict) -> dict:
    """找到最差决策"""
    worst_tc, worst_pnl = '', 999
    for tc, oc in outcomes.items():
        t1 = oc.get('t1_pnl', 0) or 0
        if t1 < worst_pnl:
            worst_pnl = t1
            worst_tc = tc
    return {'ts_code': worst_tc, 't1_pnl': worst_pnl} if worst_tc else {}


# ============================================================
#  V20.1: Tool Use 查询日志
# ============================================================

def record_tool_use_query(question: str, tools_called: list,
                          answer: str, source: str = 'cli'):
    """
    记录 Hermes Tool Use 深度分析的查询历史。

    Args:
        question: 用户原始问题
        tools_called: 调用的工具列表 [{'name': ..., 'args': ..., 'result_len': ...}]
        answer: AI 最终回答
        source: 来源 'cli' / 'telegram' / 'sentry'
    """
    _ensure_dir()
    today = datetime.now().strftime('%Y%m%d')
    ts = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')

    entry = {
        'timestamp': ts,
        'source': source,
        'question': question,
        'tools_called': tools_called,
        'tool_count': len(tools_called),
        'answer_preview': (answer or '')[:300],
        'answer_length': len(answer or ''),
    }

    log_file = os.path.join(JOURNAL_DIR, f'tooluse_{today}.json')
    entries = []
    if os.path.exists(log_file):
        try:
            with open(log_file) as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = [entries]
        except Exception:
            entries = []

    entries.append(entry)

    with open(log_file, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    _log(f"🔧 Tool Use 查询已记录: {question[:40]}... ({len(tools_called)}次工具调用)")
