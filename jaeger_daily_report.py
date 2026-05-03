#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📋 jaeger_daily_report.py — 每日投研报告生成器 V1.0
============================================================
YOGA P7: 对标 AlphaEar 全链路最后一环「研报输出」

每日 23:40 自动运行（Brain 决策后），汇编当日所有数据源，
生成结构化 Markdown 研报 → 推送微信 + 存档

数据源:
  - narrative_*.json        叙事推演（主线逻辑）
  - narrative_mermaid_*.md  传导链可视化
  - news_sentiment_*.json   FinBERT 情绪评分
  - signal_tracking_*.json  信号追踪反馈
  - pick_*.json             Brain 决策
  - 社媒情绪                散户关注度
============================================================
"""
import os
import sys
import json
import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
REPORT_PATH = os.path.join(BASE_PATH, 'reports')
sys.path.insert(0, BASE_PATH)

MODULE = 'DailyReport'

try:
    from jaeger_core import log, safe_json_load, safe_json_save, push_wechat
except ImportError:
    def log(msg, module='Report', **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh: return json.load(fh)
        except: return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw):
        log(f"PUSH: {t}")


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _load_track(prefix, date_str):
    """加载 track 目录中的数据文件"""
    f = os.path.join(TRACK_PATH, f'{prefix}_{date_str}.json')
    return safe_json_load(f, {}) if os.path.exists(f) else {}


def _load_mermaid(date_str):
    """加载 Mermaid 传导链"""
    f = os.path.join(TRACK_PATH, f'narrative_mermaid_{date_str}.md')
    if os.path.exists(f):
        return open(f, 'r', encoding='utf-8').read()
    return ''


# ============================================================
#  报告各段生成器
# ============================================================

def section_header(date_str):
    """报告标题"""
    weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
    dt = datetime.datetime.strptime(date_str, '%Y%m%d')
    wd = weekdays[dt.weekday()]
    date_fmt = dt.strftime('%Y年%m月%d日')
    return f"""# 📋 YOGA 每日投研简报

> **{date_fmt} {wd}** | 由 YOGA V13.0 AI 系统自动编译
> 生成时间: {datetime.datetime.now().strftime('%H:%M')}

---
"""


def section_market_overview(narrative, pick):
    """一、市场概览"""
    lines = ['## 一、市场概览\n']

    # 环境评分
    env_score = float(float(pick.get('env_score', 0) or 0) or 0)
    env_desc = pick.get('env_desc', '')
    decision = pick.get('decision', {})
    market_ok = decision.get('market_ok', None)
    market_comment = decision.get('market_comment', '')

    if env_score > 0:
        # 情绪条
        bar_len = 20
        filled = int(env_score / 100 * bar_len)
        bar = '█' * filled + '░' * (bar_len - filled)
        emoji = '🟢' if env_score >= 60 else ('🟡' if env_score >= 40 else '🔴')
        lines.append(f'**市场环境评分**: {emoji} **{env_score}/100** `{bar}`\n')

    if env_desc:
        lines.append(f'**环境描述**: {env_desc}\n')

    if market_ok is not None:
        status = '✅ 适合操作' if market_ok else '⚠️ 不适合操作'
        lines.append(f'**操作建议**: {status}\n')

    if market_comment:
        lines.append(f'> {market_comment[:200]}\n')

    # 数据质量
    data_score = float(narrative.get('data_score', 0) or 0)
    if data_score > 0:
        lines.append(f'\n**数据质量**: {data_score}/100\n')

    return '\n'.join(lines)


def section_sentiment(sentiment_data, social_data=None):
    """二、情绪面"""
    lines = ['## 二、情绪面分析\n']

    # FinBERT 评分
    if sentiment_data:
        total = sentiment_data.get('total', 0)
        pos = sentiment_data.get('positive', 0)
        neg = sentiment_data.get('negative', 0)
        neu = sentiment_data.get('neutral', 0)
        avg = sentiment_data.get('avg_score', 0)
        method = sentiment_data.get('method', 'unknown')

        lines.append(f'### 📊 新闻情绪评分 ({method})\n')
        lines.append(f'| 指标 | 数值 |')
        lines.append(f'|------|------|')
        lines.append(f'| 总新闻数 | {total} |')
        lines.append(f'| 正面 | {pos} ({pos/total*100:.0f}%) |' if total else f'| 正面 | 0 |')
        lines.append(f'| 负面 | {neg} ({neg/total*100:.0f}%) |' if total else f'| 负面 | 0 |')
        lines.append(f'| 中性 | {neu} ({neu/total*100:.0f}%) |' if total else f'| 中性 | 0 |')
        lines.append(f'| 情绪均分 | **{avg:+.2f}** |')
        lines.append('')

        # 情绪倾向判断
        if avg > 0.2:
            lines.append(f'> 📈 **整体偏乐观**，市场情绪积极\n')
        elif avg < -0.2:
            lines.append(f'> 📉 **整体偏悲观**，注意风险控制\n')
        else:
            lines.append(f'> ⬜ **情绪中性**，市场分歧较大\n')

        # Top 正面/负面新闻
        scores = sentiment_data.get('scores', [])
        top_pos = sorted([s for s in scores if s.get('score', 0) > 0.3],
                         key=lambda x: -x.get('score', 0))[:3]
        top_neg = sorted([s for s in scores if s.get('score', 0) < -0.3],
                         key=lambda x: x.get('score', 0))[:3]

        if top_pos:
            lines.append('**📈 正面信号:**')
            for s in top_pos:
                lines.append(f'- `+{s["score"]:.2f}` {s.get("title", "")[:50]}')
            lines.append('')

        if top_neg:
            lines.append('**📉 负面信号:**')
            for s in top_neg:
                lines.append(f'- `{s["score"]:.2f}` {s.get("title", "")[:50]}')
            lines.append('')

    # 社媒情绪
    if social_data:
        lines.append(f'### 📱 社媒关注度\n')
        lines.append(f'{social_data}\n')

    return '\n'.join(lines)


def section_narratives(narrative):
    """三、市场叙事"""
    lines = ['## 三、市场核心叙事\n']

    analysis = narrative.get('analysis', {})
    narrative_lines = analysis.get('narrative_lines', [])

    if not narrative_lines:
        lines.append('> 今日无叙事数据\n')
        return '\n'.join(lines)

    for i, nl in enumerate(narrative_lines, 1):
        title = nl.get('title', f'逻辑线 {i}')
        score = nl.get('sustainability_score', 0)
        is_fake = nl.get('is_institutional_play', False)
        leaders = nl.get('leader_stocks', [])
        chain = nl.get('transmission_chain', '')
        catalyst = nl.get('catalyst', '')
        risk = nl.get('risk', '')

        # 持续性标签
        if score >= 7:
            tag = '🔥 高持续'
        elif score >= 4:
            tag = '🟡 中持续'
        else:
            tag = '❄️ 低持续'

        fake_tag = ' ⚠️ 疑似机构博弈' if is_fake else ''

        lines.append(f'### {i}. {title} | {tag} ({score}/10){fake_tag}\n')

        if catalyst:
            lines.append(f'**催化剂**: {catalyst}')
        if chain:
            lines.append(f'**传导链**: `{chain}`')
        if leaders:
            lines.append(f'**龙头股**: {", ".join(leaders[:5])}')
        if risk:
            lines.append(f'**风险**: {risk}')
        lines.append('')

    return '\n'.join(lines)


def section_mermaid(mermaid_text):
    """四、传导链可视化"""
    if not mermaid_text:
        return ''

    lines = ['## 四、传导链可视化\n']
    lines.append(mermaid_text)
    lines.append('')
    return '\n'.join(lines)


def section_brain_decisions(pick):
    """五、AI 决策"""
    lines = ['## 五、AI 决策建议\n']

    decision = pick.get('decision', {})
    picks = decision.get('picks', [])

    if not picks:
        lines.append('> 今日无决策数据\n')
        return '\n'.join(lines)

    # BUY
    buys = [p for p in picks if p.get('action') == 'BUY']
    watches = [p for p in picks if p.get('action') == 'WATCH']
    rejects = [p for p in picks if p.get('action') == 'REJECT']

    if buys:
        lines.append('### 🟢 买入建议\n')
        lines.append('| 标的 | 置信度 | 空头评分 | 入场价 | 止损 | 催化剂 |')
        lines.append('|------|--------|---------|--------|------|--------|')
        for p in buys:
            name = p.get('name', '?')
            conf = p.get('confidence', 0)
            bear = p.get('bear_score', 0)
            entry = p.get('entry_price', '-')
            stop = p.get('stop_loss', '-')
            catalyst = p.get('catalyst', p.get('reason', ''))[:20]
            sentiment = p.get('sentiment_score', 0)
            lines.append(f'| **{name}** | {conf}/10 | {bear}/10 | {entry} | {stop} | {catalyst} |')
        lines.append('')

    if watches:
        lines.append('### 🟡 关注名单\n')
        lines.append('| 标的 | 置信度 | 理由 |')
        lines.append('|------|--------|------|')
        for p in watches[:5]:
            name = p.get('name', '?')
            conf = p.get('confidence', 0)
            reason = p.get('catalyst', p.get('reason', ''))[:30]
            lines.append(f'| {name} | {conf}/10 | {reason} |')
        lines.append('')

    if rejects:
        lines.append(f'### 🔴 拒绝 ({len(rejects)} 只)\n')
        reject_names = [p.get('name', '?') for p in rejects[:10]]
        lines.append(f'> {", ".join(reject_names)}\n')

    # 总仓位建议
    total_pos = decision.get('total_position', '')
    if total_pos:
        lines.append(f'**建议总仓位**: {total_pos}\n')

    return '\n'.join(lines)


def section_signal_tracking(tracking):
    """六、信号追踪"""
    if not tracking:
        return ''

    lines = ['## 六、信号追踪回顾\n']

    calibration = tracking.get('calibration', {})
    signals = tracking.get('signals', [])

    if calibration:
        lines.append('### 📊 Brain 校准统计\n')
        buy_acc = calibration.get('buy_accuracy', 0)
        buy_total = calibration.get('buy_signals', 0)
        watch_missed = calibration.get('watch_missed', 0)
        reject_correct = calibration.get('reject_correct', 0)

        if buy_total > 0:
            lines.append(f'- **BUY 准确率**: {buy_acc}%')
        lines.append(f'- **REJECT 正确**: {reject_correct} 次')
        if watch_missed > 0:
            lines.append(f'- **WATCH 错过机会**: {watch_missed} 次')

        avg_correct = calibration.get('avg_confidence_when_correct', 0)
        avg_wrong = calibration.get('avg_confidence_when_wrong', 0)
        if avg_correct > 0 and avg_wrong > 0:
            lines.append(f'- 正确决策 avg confidence: {avg_correct}')
            lines.append(f'- 错误决策 avg confidence: {avg_wrong}')
            if avg_wrong >= avg_correct - 1:
                lines.append(f'- ⚠️ **过度自信警告**: 错误决策的 confidence 与正确决策相近')
        lines.append('')

    # 关键信号
    key_signals = [s for s in signals if s.get('tracking_status') in
                   ('FALSIFIED', 'WRONG_REJECT', 'MISSED_OPPORTUNITY', 'STRENGTHENED')]
    if key_signals:
        lines.append('### 🔍 关键信号\n')
        for sig in key_signals[:5]:
            note = sig.get('tracking_note', '')
            name = sig.get('name', '?')
            lines.append(f'- {note}')
        lines.append('')

    return '\n'.join(lines)


def section_footer(date_str):
    """报告尾部"""
    return f"""---

> 📋 本报告由 **YOGA V13.0 AI 系统** 自动编译
> 数据源: 东财 | 新浪 | 财联社 | FinBERT | DeepSeek
> ⚠️ 投资有风险，入市需谨慎。本报告仅供参考，不构成投资建议。

---
*YOGA Intelligence Pipeline | {date_str}*
"""


# ============================================================
#  主生成函数
# ============================================================

def generate_daily_report(date_str=None, test_mode=False):
    """生成每日投研报告"""
    if not date_str:
        date_str = _today()

    log(f"📋 生成每日投研报告 | {date_str}", module=MODULE)

    os.makedirs(REPORT_PATH, exist_ok=True)

    # 加载所有数据源
    narrative = _load_track('narrative', date_str)
    sentiment = _load_track('news_sentiment', date_str)
    tracking = _load_track('signal_tracking', date_str)
    pick = _load_track('pick', date_str)
    mermaid = _load_mermaid(date_str)

    # 社媒情绪
    social_desc = ''
    input_summary = narrative.get('input_summary', {})
    if isinstance(input_summary, dict):
        social = input_summary.get('social_sentiment', '')
        if social:
            social_desc = social

    # 组装报告
    report_parts = [
        section_header(date_str),
        section_market_overview(narrative, pick),
        section_sentiment(sentiment, social_desc),
        section_narratives(narrative),
        section_mermaid(mermaid),
        section_brain_decisions(pick),
        section_signal_tracking(tracking),
        section_footer(date_str),
    ]

    report = '\n'.join(part for part in report_parts if part)

    # 保存
    report_file = os.path.join(REPORT_PATH, f'daily_report_{date_str}.md')
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(report)
    log(f"💾 报告已保存: {report_file}", module=MODULE)

    # 推送摘要（微信推送不支持 Markdown，发精简版）
    push_summary = _generate_push_summary(date_str, narrative, sentiment, pick, tracking)

    if not test_mode:
        push_wechat(f"📋 YOGA日报 | {date_str}", push_summary)
        log("📱 推送完成", module=MODULE)
    else:
        log(f"\n[测试] 推送摘要:\n{push_summary}", module=MODULE)

    log(f"✅ 报告生成完成 ({len(report)} 字符)", module=MODULE)
    return report_file


def _generate_push_summary(date_str, narrative, sentiment, pick, tracking):
    """生成微信推送的精简版摘要"""
    lines = [f'📋 YOGA 日报 | {date_str}', '']

    # 市场评分
    decision = pick.get('decision', {})
    env_score = float(pick.get('env_score', 0) or 0)
    if env_score > 0:
        emoji = '🟢' if env_score >= 60 else ('🟡' if env_score >= 40 else '🔴')
        lines.append(f'{emoji} 环境: {env_score}/100')

    market_ok = decision.get('market_ok')
    if market_ok is not None:
        lines.append(f'操作: {"✅适合" if market_ok else "⚠️不适合"}')

    # 情绪面
    if sentiment:
        avg = sentiment.get('avg_score', 0)
        lines.append(f'情绪: {avg:+.2f} ({sentiment.get("positive",0)}正/{sentiment.get("negative",0)}负)')

    lines.append('')

    # Brain 决策
    picks = decision.get('picks', [])
    buys = [p for p in picks if p.get('action') == 'BUY']
    watches = [p for p in picks if p.get('action') == 'WATCH']

    if buys:
        lines.append('🟢 BUY:')
        for p in buys:
            lines.append(f'  {p.get("name","?")} conf:{p.get("confidence",0)} entry:{p.get("entry_price","-")}')

    if watches:
        lines.append(f'🟡 WATCH: {", ".join(p.get("name","?") for p in watches[:5])}')

    lines.append(f'🔴 REJECT: {len([p for p in picks if p.get("action")=="REJECT"])} 只')
    lines.append('')

    # 叙事主线
    analysis = narrative.get('analysis', {})
    for nl in analysis.get('narrative_lines', [])[:2]:
        title = nl.get('title', '')[:25]
        score = nl.get('sustainability_score', 0)
        lines.append(f'📜 {title} ({score}/10)')
    lines.append('')

    # 信号追踪
    if tracking:
        cal = tracking.get('calibration', {})
        if cal.get('buy_signals', 0) > 0:
            lines.append(f'📡 BUY准确率: {cal.get("buy_accuracy",0)}%')
        missed = cal.get('watch_missed', 0)
        if missed > 0:
            lines.append(f'📡 错过机会: {missed}次')

    return '\n'.join(lines)


if __name__ == '__main__':
    test_mode = '--test' in sys.argv
    date_str = _today()

    if '--date' in sys.argv:
        idx = sys.argv.index('--date')
        if idx + 1 < len(sys.argv):
            date_str = sys.argv[idx + 1]

    try:
        report_file = generate_daily_report(date_str=date_str, test_mode=test_mode)
        print(f"\n📋 报告文件: {report_file}")
    except Exception as e:
        log(f"❌ 报告生成异常: {e}", module=MODULE)
        import traceback; traceback.print_exc()
