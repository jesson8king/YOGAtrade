#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 yoga_hermes_awareness.py — Layer 3: 态势感知引擎
============================================================
Brain 决策前的"直觉生成器"。

不是增加更多数据，而是提供更好的视角。
Brain 现有的12个上下文模块给的是"原材料"，
态势感知给的是"已经咀嚼过的判断"。

输出约 200-300 字的态势简报，插入 Brain prompt 开头。

核心 API:
  generate_awareness_brief()  — 生成态势简报
============================================================
"""
import os
import sys
import json
from datetime import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_PATH)

MODULE = "Awareness"
TRACK_DIR = os.path.join(BASE_PATH, 'track')

def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 📡 [{MODULE}] {msg}", flush=True)


def generate_awareness_brief() -> str:
    """
    生成态势感知简报。
    约 200-300 字，放在 Brain prompt 最开头。

    Returns:
        格式化的态势简报文本
    """
    sections = []

    # ── 1. 节奏判断 ──
    rhythm = _build_rhythm_section()
    if rhythm:
        sections.append(rhythm)

    # ── 2. 决策偏差 ──
    bias = _build_bias_section()
    if bias:
        sections.append(bias)

    # ── 3. 持仓健康 ──
    portfolio = _build_portfolio_section()
    if portfolio:
        sections.append(portfolio)

    # ── 4. 今日关键矛盾 ──
    tension = _build_key_tension()
    if tension:
        sections.append(tension)

    if not sections:
        return ''

    header = f"📡 态势感知 ({datetime.now().strftime('%Y-%m-%d %H:%M')})"
    body = '\n\n'.join(sections)
    return f"{header}\n{'─'*40}\n{body}\n{'─'*40}"


# ============================================================
#  各段落构建
# ============================================================

def _build_rhythm_section() -> str:
    """节奏判断：regime + 历史胜率 + 趋势"""
    regime = _load_regime()
    if not regime:
        return ''

    score = regime.get('score', 50)
    rtype = regime.get('regime_type', regime.get('type', 'UNKNOWN'))

    lines = ['【节奏判断】']
    lines.append(f"当前regime: {rtype} ({score}分)")

    # 历史同 regime 胜率
    try:
        from yoga_hermes_memory import get_win_rate_by_regime
        win_rate = get_win_rate_by_regime(score)
        if win_rate > 0:
            lines.append(f"历史同类regime区间胜率: {win_rate}%")
    except Exception:
        pass

    # regime 趋势（对比前一日）
    prev_regime = _load_prev_regime()
    if prev_regime:
        prev_score = prev_regime.get('score', 50)
        delta = score - prev_score
        if abs(delta) >= 3:
            trend = '↗ 回升' if delta > 0 else '↘ 恶化'
            lines.append(f"regime变化: {prev_score} → {score} ({trend}{abs(delta)}分)")

    return '\n'.join(lines)


def _build_bias_section() -> str:
    """决策偏差：近5日 WRONG_REJECT vs WRONG_BUY 趋势"""
    try:
        from yoga_hermes_journal import get_recent_decisions
        recent = get_recent_decisions(days=5)
        if not recent:
            return ''

        wrong_rejects = 0
        wrong_buys = 0
        total_buys = 0
        total_rejects = 0

        for entry in recent:
            for d in entry.get('decisions', []):
                if d.get('action') == 'BUY':
                    total_buys += 1
                elif d.get('action') == 'REJECT':
                    total_rejects += 1
            for tc, oc in entry.get('outcomes', {}).items():
                v = oc.get('verdict', '')
                if v == 'WRONG_REJECT':
                    wrong_rejects += 1
                elif v == 'WRONG_BUY':
                    wrong_buys += 1

        if wrong_rejects == 0 and wrong_buys == 0:
            return ''

        lines = ['【决策偏差（近5日）】']
        lines.append(f"BUY: {total_buys}次 | REJECT: {total_rejects}次")
        lines.append(f"WRONG_REJECT: {wrong_rejects} | WRONG_BUY: {wrong_buys}")

        if wrong_rejects > wrong_buys + 1:
            lines.append("→ ⚠️ 偏保守倾向，建议适当放宽REJECT门槛")
        elif wrong_buys > wrong_rejects + 1:
            lines.append("→ ⚠️ 偏激进倾向，建议提高BUY置信度要求")
        else:
            lines.append("→ 决策偏差在正常范围内")

        return '\n'.join(lines)
    except Exception:
        return ''


def _build_portfolio_section() -> str:
    """持仓健康：当前持仓数量、浮盈亏、板块集中度"""
    positions = _load_positions()
    if not positions:
        return '【持仓】空仓'

    lines = ['【持仓健康】']
    lines.append(f"当前持仓: {len(positions)}只")

    # 浮盈亏
    pnls = [p.get('pnl_pct', 0) or p.get('float_pnl_pct', 0) for p in positions]
    if pnls:
        avg_pnl = sum(pnls) / len(pnls)
        lines.append(f"持仓浮盈均值: {avg_pnl:+.2f}%")

    # 止损检测
    at_risk = [p for p in positions
               if (p.get('pnl_pct', 0) or 0) <= -5]
    if at_risk:
        lines.append(f"⚠️ {len(at_risk)}只接近/触及止损线")

    # 板块集中度
    sectors = {}
    for p in positions:
        sector = p.get('sector', p.get('industry', '未知'))
        sectors[sector] = sectors.get(sector, 0) + 1
    if sectors:
        top_sector = max(sectors, key=sectors.get)
        concentration = sectors[top_sector] / len(positions) * 100
        if concentration >= 60:
            lines.append(f"板块集中度: {top_sector} 占比{concentration:.0f}% ⚠️ 偏集中")

    return '\n'.join(lines)


def _build_key_tension() -> str:
    """今日关键矛盾（从已完成的盘前任务中提取）"""
    # 尝试从竞价裁决/叙事/情报中提取核心矛盾
    key_items = []

    # KPL 竞价裁决结果
    try:
        today = datetime.now().strftime('%Y%m%d')
        kpl_file = os.path.join(TRACK_DIR, f'kpl_auction_verdict_{today}.json')
        if os.path.exists(kpl_file):
            with open(kpl_file) as f:
                kpl = json.load(f)
            verdict = kpl.get('verdict_summary', '')
            if verdict:
                key_items.append(f"竞价裁决: {verdict[:100]}")
    except Exception:
        pass

    # 叙事主线
    try:
        nar_file = os.path.join(TRACK_DIR, 'narrative_engine.json')
        if os.path.exists(nar_file):
            with open(nar_file) as f:
                nar = json.load(f)
            themes = nar.get('top_narratives', [])
            if themes:
                key_items.append(f"叙事主线: {themes[0].get('title', '')[:80]}")
    except Exception:
        pass

    # 全球联动
    try:
        link_file = os.path.join(TRACK_DIR, 'global_linkage.json')
        if os.path.exists(link_file):
            with open(link_file) as f:
                link = json.load(f)
            events = link.get('key_events', [])
            if events:
                key_items.append(f"全球联动: {events[0][:80]}")
    except Exception:
        pass

    if not key_items:
        return ''

    lines = ['【今日关键】']
    lines.extend(key_items[:3])
    return '\n'.join(lines)


# ============================================================
#  数据加载辅助
# ============================================================

def _load_regime() -> dict:
    """加载当前 regime"""
    try:
        regime_files = [
            os.path.join(TRACK_DIR, 'regime_today.json'),
            os.path.join(TRACK_DIR, 'market_regime.json'),
        ]
        for rf in regime_files:
            if os.path.exists(rf):
                with open(rf) as f:
                    return json.load(f)
    except Exception:
        pass
    return {}


def _load_prev_regime() -> dict:
    """加载前一日 regime（从 hermes_episodes 读取）"""
    try:
        from yoga_hermes_memory import load_recent_episodes
        eps = load_recent_episodes(days=3)
        if eps:
            return eps[-1].get('regime', {})
    except Exception:
        pass
    return {}


def _load_positions() -> list:
    """加载当前持仓"""
    try:
        pos_file = os.path.join(TRACK_DIR, 'positions.json')
        if os.path.exists(pos_file):
            with open(pos_file) as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
            return data.get('positions', [])
    except Exception:
        pass
    return []


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    brief = generate_awareness_brief()
    print(brief if brief else "无法生成态势简报（缺少市场数据）")
