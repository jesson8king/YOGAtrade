#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎭 yoga_hermes_memory.py — Layer 2: 三层记忆系统
============================================================
Layer A — 工作记忆 (Working Memory)
  当日盘中状态、实时事件。收盘自动清除。

Layer B — 情景记忆 (Episodic Memory)
  每日从 Decision Journal 蒸馏的交易复盘。滚动保留90天。

Layer C — 语义记忆 (Semantic Memory)
  跨周期提炼的交易洞察和教训。永久保留（置信度衰减）。

核心 API:
  distill_daily_episode()       — 蒸馏当日情景
  maybe_consolidate_semantic()  — 检查并执行语义蒸馏
  get_brain_context()           — 供 Brain 加载的上下文
  get_active_insights()         — 供 CLI 展示的洞察
  record_working_event()        — 记录工作记忆事件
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

MODULE = "Memory"
TRACK_DIR = os.path.join(BASE_PATH, 'track')
EPISODE_DIR = os.path.join(TRACK_DIR, 'hermes_episodes')
SEMANTIC_FILE = os.path.join(TRACK_DIR, 'hermes_semantic.json')
WORKING_FILE = os.path.join(TRACK_DIR, 'hermes_working.json')
EPISODE_RETENTION_DAYS = 90
SEMANTIC_INTERVAL_DAYS = 14

def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 🎭 [{MODULE}] {msg}", flush=True)


def _ensure_dirs():
    os.makedirs(EPISODE_DIR, exist_ok=True)


# ============================================================
#  Layer A: 工作记忆
# ============================================================

def record_working_event(event_type: str, detail: str):
    """记录工作记忆事件（盘中调用）"""
    today = datetime.now().strftime('%Y%m%d')
    wm = {'date': today, 'events': []}

    if os.path.exists(WORKING_FILE):
        try:
            with open(WORKING_FILE) as f:
                wm = json.load(f)
            # 日期切换时重置
            if wm.get('date') != today:
                wm = {'date': today, 'events': []}
        except Exception:
            wm = {'date': today, 'events': []}

    wm['events'].append({
        'time': datetime.now().strftime('%H:%M:%S'),
        'type': event_type,
        'detail': detail[:200],
    })

    # 限制事件数量
    wm['events'] = wm['events'][-50:]

    with open(WORKING_FILE, 'w', encoding='utf-8') as f:
        json.dump(wm, f, ensure_ascii=False, indent=2)


def get_working_summary() -> str:
    """获取工作记忆摘要（供态势感知用）"""
    if not os.path.exists(WORKING_FILE):
        return ''
    try:
        with open(WORKING_FILE) as f:
            wm = json.load(f)
        today = datetime.now().strftime('%Y%m%d')
        if wm.get('date') != today:
            return ''
        events = wm.get('events', [])
        if not events:
            return ''
        lines = [f"[盘中事件] 今日{len(events)}个事件:"]
        for ev in events[-5:]:  # 最近5个
            lines.append(f"  {ev['time']} [{ev['type']}] {ev['detail']}")
        return '\n'.join(lines)
    except Exception:
        return ''


# ============================================================
#  Layer B: 情景记忆蒸馏
# ============================================================

def distill_daily_episode(date_str: str) -> dict:
    """
    从 Decision Journal 蒸馏当日的情景记忆。

    Args:
        date_str: 日期字符串 YYYYMMDD

    Returns:
        蒸馏结果 dict
    """
    _ensure_dirs()

    ep_file = os.path.join(EPISODE_DIR, f'ep_{date_str}.json')

    # 如果已蒸馏过且有 outcomes，跳过
    if os.path.exists(ep_file):
        try:
            with open(ep_file) as f:
                existing = json.load(f)
            if existing.get('outcomes_filled'):
                _log(f"  ℹ️ {date_str} 已蒸馏，跳过")
                return {'status': 'already_done'}
        except Exception:
            pass

    # 从 journal 获取当日数据
    try:
        from yoga_hermes_journal import get_daily_stats
        stats = get_daily_stats(date_str)
    except ImportError:
        _log("⚠️ yoga_hermes_journal 未就绪")
        return {'status': 'journal_not_ready'}

    if not stats:
        return {'status': 'no_data'}

    # 构建情景
    episode = {
        'date': date_str,
        'distilled_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'regime': stats.get('regime', {}),
        'stats': {
            'total_decisions': stats.get('total_decisions', 0),
            'buys': stats.get('buys', 0),
            'rejects': stats.get('rejects', 0),
            'wins': stats.get('wins', 0),
            'wrongs': stats.get('wrongs', 0),
        },
        'key_lessons': stats.get('reflections', [])[:3],
        'best_call': stats.get('best_call', {}),
        'worst_call': stats.get('worst_call', {}),
        'outcomes_filled': stats.get('outcomes_count', 0) > 0,
    }

    with open(ep_file, 'w', encoding='utf-8') as f:
        json.dump(episode, f, ensure_ascii=False, indent=2)

    _log(f"  ✅ 情景蒸馏: {date_str} | "
         f"决策{episode['stats']['total_decisions']}条 | "
         f"教训{len(episode['key_lessons'])}条")

    # 清理过期情景
    _cleanup_old_episodes()

    return {'status': 'ok', 'episode': episode}


def _cleanup_old_episodes():
    """清理超过 EPISODE_RETENTION_DAYS 的情景"""
    cutoff = (datetime.now() - timedelta(days=EPISODE_RETENTION_DAYS)).strftime('%Y%m%d')
    for f in glob.glob(os.path.join(EPISODE_DIR, 'ep_*.json')):
        date_str = os.path.basename(f).replace('ep_', '').replace('.json', '')
        if date_str < cutoff:
            os.remove(f)


def load_recent_episodes(days: int = 14) -> list:
    """加载最近 N 天的情景记忆"""
    _ensure_dirs()
    cutoff = (datetime.now() - timedelta(days=days)).strftime('%Y%m%d')
    episodes = []
    for f in sorted(glob.glob(os.path.join(EPISODE_DIR, 'ep_*.json'))):
        date_str = os.path.basename(f).replace('ep_', '').replace('.json', '')
        if date_str < cutoff:
            continue
        try:
            with open(f) as fh:
                episodes.append(json.load(fh))
        except Exception:
            continue
    return episodes


# ============================================================
#  Layer C: 语义记忆蒸馏
# ============================================================

def maybe_consolidate_semantic() -> bool:
    """
    检查是否到了语义蒸馏周期。如果到了，执行蒸馏。

    Returns:
        是否执行了蒸馏
    """
    # 检查上次蒸馏时间
    if os.path.exists(SEMANTIC_FILE):
        try:
            with open(SEMANTIC_FILE) as f:
                sem = json.load(f)
            last = sem.get('last_consolidated', '')
            if last:
                last_dt = datetime.strptime(last, '%Y-%m-%d')
                if (datetime.now() - last_dt).days < SEMANTIC_INTERVAL_DAYS:
                    return False  # 还没到周期
        except Exception:
            pass

    # 加载近期情景
    episodes = load_recent_episodes(days=SEMANTIC_INTERVAL_DAYS)
    if len(episodes) < 3:
        _log("情景数据不足（< 3天），跳过语义蒸馏")
        return False

    _log(f"🧬 语义蒸馏: 分析 {len(episodes)} 天情景...")

    # 构建 AI 蒸馏 prompt
    episodes_text = _format_episodes_for_prompt(episodes)

    try:
        from jaeger_core import call_ai_chain
    except ImportError:
        _log("⚠️ jaeger_core 不可用")
        return False

    prompt = f"""你是 YOGA 量化交易系统的元认知分析器。以下是过去{len(episodes)}天的交易复盘摘要：

{episodes_text}

请从中提炼 3-5 条「可复用的交易洞察」。要求：
1. 不是个股推荐，而是系统决策层面的偏差或优势模式
2. 每条必须有具体的「触发条件」和「建议动作」
3. 标注适用的 regime 类型（BULL/BEAR/OSCILLATION/ALL）和置信度(0-1)

输出 JSON 数组，每个元素格式：
{{"insight": "洞察描述", "trigger": "当...时", "action": "应该...", "regime": "ALL", "confidence": 0.75}}

只输出 JSON 数组，不要其他文字。"""

    result = call_ai_chain(prompt, module=MODULE)
    if not result:
        _log("⚠️ AI 蒸馏失败")
        return False

    # 解析结果
    insights = _parse_insights(result)
    if not insights:
        _log("⚠️ 无法解析蒸馏结果")
        return False

    # 保存（合并已有洞察）
    _save_semantic(insights)
    _log(f"✅ 语义蒸馏完成: {len(insights)} 条新洞察")
    return True


def _format_episodes_for_prompt(episodes: list) -> str:
    """格式化情景记忆供 AI 蒸馏"""
    lines = []
    for ep in episodes:
        date = ep.get('date', '?')
        regime = ep.get('regime', {})
        stats = ep.get('stats', {})
        lessons = ep.get('key_lessons', [])
        best = ep.get('best_call', {})
        worst = ep.get('worst_call', {})

        line = f"[{date}] regime={regime.get('type','?')}({regime.get('score','?')}分) | "
        line += f"决策{stats.get('total_decisions',0)}条 胜{stats.get('wins',0)} 错{stats.get('wrongs',0)}"
        if best.get('ts_code'):
            line += f" | 最佳:{best['ts_code']}(T+1={best.get('t1_pnl','?')}%)"
        if worst.get('ts_code'):
            line += f" | 最差:{worst['ts_code']}(T+1={worst.get('t1_pnl','?')}%)"
        lines.append(line)

        for lesson in lessons[:2]:
            lines.append(f"  教训: {lesson[:150]}")
    return '\n'.join(lines)


def _parse_insights(ai_result: str) -> list:
    """解析 AI 输出的洞察 JSON"""
    import re
    # 提取 JSON 数组
    match = re.search(r'\[.*\]', ai_result, re.DOTALL)
    if not match:
        return []
    try:
        insights = json.loads(match.group())
        if not isinstance(insights, list):
            return []
        # 验证格式
        valid = []
        for ins in insights:
            if isinstance(ins, dict) and 'insight' in ins:
                ins.setdefault('trigger', '')
                ins.setdefault('action', '')
                ins.setdefault('regime', 'ALL')
                ins.setdefault('confidence', 0.5)
                ins['created_at'] = datetime.now().strftime('%Y-%m-%d')
                valid.append(ins)
        return valid
    except (json.JSONDecodeError, Exception):
        return []


def _save_semantic(new_insights: list):
    """保存语义记忆（合并已有洞察）"""
    sem = {'insights': [], 'last_consolidated': '', 'version': 'V19.0'}

    if os.path.exists(SEMANTIC_FILE):
        try:
            with open(SEMANTIC_FILE) as f:
                sem = json.load(f)
        except Exception:
            pass

    # 对旧洞察进行置信度衰减（每次蒸馏衰减 10%）
    for ins in sem.get('insights', []):
        ins['confidence'] = round(ins.get('confidence', 0.5) * 0.9, 2)

    # 移除置信度过低的旧洞察
    existing = [ins for ins in sem.get('insights', [])
                if ins.get('confidence', 0) >= 0.2]

    # 合并新洞察（去重：insight 文本相似则覆盖）
    existing_texts = {ins.get('insight', '')[:50] for ins in existing}
    for new_ins in new_insights:
        prefix = new_ins.get('insight', '')[:50]
        if prefix not in existing_texts:
            existing.append(new_ins)
        else:
            # 覆盖旧的
            for i, old in enumerate(existing):
                if old.get('insight', '')[:50] == prefix:
                    existing[i] = new_ins
                    break

    # 最多保留 20 条
    existing = sorted(existing, key=lambda x: -x.get('confidence', 0))[:20]

    sem['insights'] = existing
    sem['last_consolidated'] = datetime.now().strftime('%Y-%m-%d')

    with open(SEMANTIC_FILE, 'w', encoding='utf-8') as f:
        json.dump(sem, f, ensure_ascii=False, indent=2)


# ============================================================
#  Brain 上下文接口
# ============================================================

def get_brain_context(max_insights: int = 5, max_recent_lessons: int = 3) -> str:
    """
    供 Brain 加载的 Hermes 记忆上下文。
    这是 Brain 的「第13个上下文模块」。

    Returns:
        格式化的记忆文本（约200-400字）
    """
    lines = []

    # 1. 语义记忆洞察
    insights = get_active_insights(max_items=max_insights)
    if insights:
        lines.append("[系统记忆-跨周期洞察]")
        for ins in insights:
            regime = ins.get('regime', 'ALL')
            conf = ins.get('confidence', 0)
            lines.append(f"- [{regime}][置信:{conf}] {ins.get('insight','')}")
            if ins.get('trigger'):
                lines.append(f"  触发: {ins['trigger']}")
            if ins.get('action'):
                lines.append(f"  建议: {ins['action']}")

    # 2. 最近教训（从情景记忆中取）
    recent_eps = load_recent_episodes(days=5)
    lessons = []
    for ep in reversed(recent_eps):  # 最新的在前
        for lesson in ep.get('key_lessons', []):
            if lesson and len(lessons) < max_recent_lessons:
                date = ep.get('date', '?')
                lessons.append(f"  {date}: {lesson[:150]}")

    if lessons:
        if lines:
            lines.append("")
        lines.append("[近期决策教训]")
        lines.extend(lessons)

    # 3. 近期决策偏差趋势
    bias = _analyze_recent_bias(recent_eps)
    if bias:
        if lines:
            lines.append("")
        lines.append(f"[决策偏差] {bias}")

    return '\n'.join(lines) if lines else ''


def _analyze_recent_bias(episodes: list) -> str:
    """分析近期决策偏差趋势"""
    if len(episodes) < 3:
        return ''

    total_wrongs = sum(ep.get('stats', {}).get('wrongs', 0) for ep in episodes)
    total_decisions = sum(ep.get('stats', {}).get('total_decisions', 0) for ep in episodes)

    if total_decisions == 0:
        return ''

    wrong_rate = total_wrongs / total_decisions

    # 统计 WRONG 类型
    # (由于 episode 里只有 wrongs 计数，无类型细分，用 Journal 补充)
    try:
        from yoga_hermes_journal import get_recent_decisions
        recent = get_recent_decisions(days=5)
        wrong_rejects = 0
        wrong_buys = 0
        for entry in recent:
            for tc, oc in entry.get('outcomes', {}).items():
                v = oc.get('verdict', '')
                if v == 'WRONG_REJECT':
                    wrong_rejects += 1
                elif v == 'WRONG_BUY':
                    wrong_buys += 1

        if wrong_rejects > wrong_buys + 2:
            return f"近{len(episodes)}天偏保守(WRONG_REJECT={wrong_rejects} vs WRONG_BUY={wrong_buys})，建议适当放松REJECT门槛"
        elif wrong_buys > wrong_rejects + 2:
            return f"近{len(episodes)}天偏激进(WRONG_BUY={wrong_buys} vs WRONG_REJECT={wrong_rejects})，建议提高BUY置信度门槛"
        elif wrong_rate > 0.3:
            return f"近{len(episodes)}天错误率偏高({wrong_rate:.0%})，建议增加决策审慎度"
    except Exception:
        pass

    return ''


def get_active_insights(max_items: int = 10) -> list:
    """获取当前活跃的语义记忆洞察"""
    if not os.path.exists(SEMANTIC_FILE):
        return []
    try:
        with open(SEMANTIC_FILE) as f:
            sem = json.load(f)
        insights = sem.get('insights', [])
        # 按置信度排序，取前 N 个
        active = [ins for ins in insights if ins.get('confidence', 0) >= 0.3]
        active.sort(key=lambda x: -x.get('confidence', 0))
        return active[:max_items]
    except Exception:
        return []


# ============================================================
#  regime 匹配辅助
# ============================================================

def get_win_rate_by_regime(regime_score: int) -> float:
    """查询历史上类似 regime 分数下的决策胜率"""
    _ensure_dirs()
    episodes = load_recent_episodes(days=60)
    if not episodes:
        return 0.0

    # 取相似 regime (±10分) 的情景
    similar = [ep for ep in episodes
               if abs(ep.get('regime', {}).get('score', 50) - regime_score) <= 10]
    if not similar:
        return 0.0

    total_wins = sum(ep.get('stats', {}).get('wins', 0) for ep in similar)
    total = sum(ep.get('stats', {}).get('total_decisions', 0) for ep in similar)

    return round(total_wins / max(total, 1) * 100, 1)


# ============================================================
#  V21: MEMORY.md 字符容量管理
#  来源: yoga_hermes_architecture_report.md §5.2
#  硬限制: MEMORY.md ≤ 2,200 字符 / USER.md ≤ 1,375 字符
#  目的: 保证 KV Cache 前缀缓存高命中率
# ============================================================

MEMORY_MD_PATH = os.path.expanduser("~/.hermes/MEMORY.md")
MEMORY_MAX_CHARS = 2200       # 硬限制
MEMORY_WARN_THRESHOLD = 0.80  # 80% 时触发压缩警告
NUDGE_INTERVAL = 8            # 每 8 轮交互提醒固化高价值事实
_interaction_counter = 0


def check_memory_capacity() -> dict:
    """检查 MEMORY.md 的字符容量状态

    Returns:
        {
            "exists": bool,
            "chars": int,
            "max_chars": 2200,
            "usage_pct": float,
            "needs_compression": bool,
            "message": str,
        }
    """
    result = {
        "exists": False,
        "chars": 0,
        "max_chars": MEMORY_MAX_CHARS,
        "usage_pct": 0.0,
        "needs_compression": False,
        "message": "",
    }

    if not os.path.exists(MEMORY_MD_PATH):
        result["message"] = "MEMORY.md 不存在"
        return result

    try:
        with open(MEMORY_MD_PATH, 'r', encoding='utf-8') as f:
            content = f.read()
        result["exists"] = True
        result["chars"] = len(content)
        result["usage_pct"] = round(len(content) / MEMORY_MAX_CHARS, 3)

        if result["usage_pct"] >= 1.0:
            result["needs_compression"] = True
            result["message"] = f"⚠️ MEMORY.md 超限！{len(content)}/{MEMORY_MAX_CHARS} 字符，需立即压缩"
        elif result["usage_pct"] >= MEMORY_WARN_THRESHOLD:
            result["needs_compression"] = True
            result["message"] = f"⚠️ MEMORY.md 接近上限 {result['usage_pct']:.0%}，建议精简低价值内容"
        else:
            result["message"] = f"✅ MEMORY.md 容量健康 {result['usage_pct']:.0%}"

    except IOError as e:
        result["message"] = f"读取失败: {e}"

    return result


def maybe_nudge_memory_consolidation() -> str:
    """每 N 轮交互检查一次是否需要固化高价值事实

    Returns:
        提示文本（空字符串 = 无需操作）
    """
    global _interaction_counter
    _interaction_counter += 1

    if _interaction_counter % NUDGE_INTERVAL != 0:
        return ""

    cap = check_memory_capacity()
    if cap["needs_compression"]:
        return (
            f"📝 记忆容量提醒 (第{_interaction_counter}轮): "
            f"{cap['message']}。"
            f"请审查 MEMORY.md，删除过时事实，只保留高密度信息。"
        )
    return ""
