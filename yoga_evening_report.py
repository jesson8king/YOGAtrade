#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📋 yoga_evening_report.py — 晚间战报汇总推送 V1.0
============================================================
功能:
  收盘后汇总当日所有关键决策数据，生成一条高密度结构化战报推送。

数据来源:
  - Brain 决策日志 (logs/brain_*.log)
  - 竞价裁决结果 (track/auction_judge_YYYYMMDD.json)
  - 信号追踪报告 (track/signal_tracking_YYYYMMDD.json)
  - 进化引擎产出 (output/evolution_report_YYYYMMDD.txt + track/evolution_rules.json)
  - 猎手日终复盘 (track/intraday_hunter/review_YYYYMMDD.json)
  - 全球联动信号 (track/global_linkage_YYYYMMDD.json)
  - 市场状态      (track/yoga_state.json → regime)

调度:
  20:10（Evolution 19:40 之后，确保所有数据就绪）

用法:
  python3 yoga_evening_report.py              # 生成 + 推送
  python3 yoga_evening_report.py --test       # 生成但不推送
============================================================
"""

import os
import sys
import json
import glob
import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
LOGS_PATH = os.path.join(BASE_PATH, 'logs')
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
sys.path.insert(0, BASE_PATH)

MODULE = 'EveningReport'

try:
    from jaeger_core import log, safe_json_load, push_wechat
except ImportError:
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def push_wechat(t, c, **kw): pass


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _collect_brain_stats(date_str: str) -> dict:
    """从 Brain 决策文件 + 日志中统计 BUY/WATCH/REJECT 数量"""
    stats = {'buy': 0, 'watch': 0, 'reject': 0, 'total': 0, 'details': []}

    # ─── 主路径: 从 track/ 目录的 JSON 决策文件读取（V17.2 修复） ───
    json_sources = [
        os.path.join(TRACK_PATH, f'pick_{date_str}.json'),           # 早场 Brain
        os.path.join(TRACK_PATH, f'brain_evening_{date_str}.json'),  # 晚场 Brain
    ]
    for jf in json_sources:
        if not os.path.exists(jf):
            continue
        try:
            import json as _json
            with open(jf, encoding='utf-8') as fj:
                data = _json.load(fj)
            picks = data.get('decision', {}).get('picks', [])
            for p in picks:
                action = p.get('action', '').upper()
                if action == 'BUY':
                    stats['buy'] += 1
                    stats['total'] += 1
                elif action == 'WATCH':
                    stats['watch'] += 1
                    stats['total'] += 1
                elif action == 'REJECT':
                    stats['reject'] += 1
                    stats['total'] += 1
        except Exception:
            pass

    # ─── 兜底: 扫描传统 logs/ 目录的 brain 日志（V17.1 及更早版本） ───
    if stats['total'] == 0:
        patterns = [
            os.path.join(LOGS_PATH, f'brain_morning_{date_str}.log'),
            os.path.join(LOGS_PATH, f'brain_evening_{date_str}.log'),
            os.path.join(LOGS_PATH, f'brain_{date_str}.log'),
        ]
        for pat in patterns:
            if not os.path.exists(pat):
                continue
            try:
                with open(pat, encoding='utf-8') as fl:
                    log_content = fl.read()
                for line in log_content.split('\n'):
                    lu = line.strip().upper()
                    if 'BUY' in lu and ('→' in line or 'ACTION' in lu):
                        stats['buy'] += 1
                        stats['total'] += 1
                    elif 'WATCH' in lu and ('→' in line or 'ACTION' in lu):
                        stats['watch'] += 1
                        stats['total'] += 1
                    elif 'REJECT' in lu and ('→' in line or 'ACTION' in lu):
                        stats['reject'] += 1
                        stats['total'] += 1
            except Exception:
                pass

    return stats




def _collect_auction_stats(date_str: str) -> dict:
    """竞价裁决统计"""
    stats = {'pass': 0, 'watch': 0, 'fail': 0, 'total': 0}
    data = safe_json_load(os.path.join(TRACK_PATH, f'auction_judge_{date_str}.json'), {})
    if not data:
        return stats

    for item in data.get('results', data.get('judgments', [])):
        score = item.get('score', item.get('auction_score', 0))
        stats['total'] += 1
        if score >= 70:
            stats['pass'] += 1
        elif score >= 50:
            stats['watch'] += 1
        else:
            stats['fail'] += 1

    return stats


def _collect_signal_tracking(date_str: str) -> dict:
    """信号追踪统计"""
    stats = {'total': 0, 'correct': 0, 'wrong': 0, 'accuracy': 0}
    data = safe_json_load(os.path.join(TRACK_PATH, f'signal_tracking_{date_str}.json'), {})
    if not data:
        # 尝试最近的文件
        files = sorted(glob.glob(os.path.join(TRACK_PATH, 'signal_tracking_*.json')))
        if files:
            data = safe_json_load(files[-1], {})

    if not data:
        return stats

    # 从 calibration 数据中提取
    cal = data.get('calibration', {})
    stats['total'] = cal.get('total', 0)
    correct = cal.get('buy_correct', 0) + cal.get('watch_correct', 0) + cal.get('reject_correct', 0)
    wrong = cal.get('buy_wrong', 0) + cal.get('reject_wrong', 0) + cal.get('watch_missed', 0)
    stats['correct'] = correct
    stats['wrong'] = wrong
    if stats['total'] > 0:
        stats['accuracy'] = round(correct / stats['total'] * 100, 1)
        
    stats['strategy_stats'] = cal.get('strategy_stats', {})

    return stats


def _collect_evolution_stats(date_str: str) -> dict:
    """进化引擎统计"""
    stats = {'new_rules': 0, 'success_rules': 0, 'total_rules': 0, 'ran': False}

    # 检查今天是否运行了
    report_file = os.path.join(OUTPUT_PATH, f'evolution_report_{date_str}.txt')
    if os.path.exists(report_file):
        stats['ran'] = True
        try:
            with open(report_file, encoding='utf-8') as f:
                content = f.read()
            if '新增规则' in content:
                import re
                m = re.search(r'新增规则[：:]\s*(\d+)', content)
                if m:
                    stats['new_rules'] = int(m.group(1))
        except Exception:
            pass

    # 读取规则总数
    rules_data = safe_json_load(os.path.join(TRACK_PATH, 'evolution_rules.json'), {})
    stats['total_rules'] = len(rules_data.get('rules', []))
    stats['success_rules'] = len(rules_data.get('success_rules', []))

    return stats


def _collect_hunter_stats(date_str: str) -> dict:
    """猎手统计"""
    stats = {'discoveries': 0, 'signals': 0, 'win_rate': None}

    review_file = os.path.join(TRACK_PATH, f'intraday_hunter/review_{date_str}.json')
    if os.path.exists(review_file):
        data = safe_json_load(review_file, {})
        stats['discoveries'] = data.get('total_discoveries', 0)
        stats['signals'] = data.get('total_signals', 0)

    # 猎手整体胜率
    tracking = safe_json_load(os.path.join(TRACK_PATH, f'signal_tracking_{date_str}.json'), {})
    hunter_stats = tracking.get('hunter_stats', {})
    if hunter_stats.get('total', 0) > 0:
        stats['win_rate'] = round(hunter_stats.get('win', 0) / hunter_stats['total'] * 100, 1)

    return stats


def _collect_linkage_stats(date_str: str) -> dict:
    """联动信号统计"""
    stats = {'signal_count': 0, 'summary': ''}
    data = safe_json_load(os.path.join(TRACK_PATH, f'global_linkage_{date_str}.json'), {})
    if data:
        stats['signal_count'] = data.get('signal_count', 0)
        # 提取简短摘要
        triggered = data.get('triggered_signals', [])
        labels = [s.get('label', '') for s in triggered[:3]]
        stats['summary'] = ' / '.join(labels) if labels else '无'

    return stats


def _collect_regime(date_str: str) -> dict:
    """市场状态"""
    state = safe_json_load(os.path.join(TRACK_PATH, 'yoga_state.json'), {})
    regime = state.get('regime', {})
    return {
        'score': regime.get('score', '?'),
        'type': regime.get('type', regime.get('regime_type', '?')),
        'substate': regime.get('substate', ''),
    }


def generate_evening_report(date_str: str = None) -> str:
    """生成晚间战报文本"""
    if not date_str:
        date_str = _today()

    log(f"📋 [V17.2] 晚间战报生成中... ({date_str})", module=MODULE)

    # 采集各模块数据
    brain = _collect_brain_stats(date_str)
    auction = _collect_auction_stats(date_str)
    signal = _collect_signal_tracking(date_str)
    evolution = _collect_evolution_stats(date_str)
    hunter = _collect_hunter_stats(date_str)
    linkage = _collect_linkage_stats(date_str)
    regime = _collect_regime(date_str)

    # 构建战报
    lines = []
    lines.append(f"📋 YOGA 晚间战报 | {date_str[:4]}-{date_str[4:6]}-{date_str[6:]}")
    lines.append("")

    # 市场环境
    regime_emoji = {'BULL_STRONG': '🟢', 'BULL_WEAK': '🟢', 'OSCILLATION': '🟡',
                    'BEAR_WEAK': '🔴', 'BEAR_STRONG': '⛔'}.get(regime['type'], '⚪')
    substate_str = f"/{regime['substate']}" if regime.get('substate') else ""
    lines.append(f"🌡 市场: {regime_emoji}{regime['type']}{substate_str} ({regime['score']}分)")

    # Brain 决策
    if brain['total'] > 0:
        lines.append(f"🧠 Brain: ✅BUY {brain['buy']} | 👀WATCH {brain['watch']} | ❌REJECT {brain['reject']}")
    else:
        lines.append("🧠 Brain: 今日未运行")

    # 竞价裁决
    if auction['total'] > 0:
        lines.append(f"🎯 竞价裁决: ✅{auction['pass']} | 👀{auction['watch']} | ❌{auction['fail']}")

    # 信号追踪
    if signal['total'] > 0:
        lines.append(f"📡 信号追踪: 整体准确率 {signal['accuracy']}% ({signal['correct']}/{signal['total']})")
        
        # 分策略展示
        strat_stats = signal.get('strategy_stats', {})
        if strat_stats:
            for src, st in sorted(strat_stats.items(), key=lambda x: x[1]['total_recs'], reverse=True):
                if st['total_recs'] > 0:
                    raw_rate = round(st['raw_wins'] / st['total_recs'] * 100, 1)
                    lines.append(f"   ↳ {src}: 胜率 {raw_rate}% ({st['raw_wins']}/{st['total_recs']})")

    # 进化引擎
    if evolution['ran']:
        lines.append(f"🧬 进化引擎: 规则库 {evolution['total_rules']}条 | 成功规则 {evolution['success_rules']}条")
        if evolution['new_rules'] > 0:
            lines.append(f"   ↳ 今日新增 {evolution['new_rules']} 条规则")
    else:
        lines.append(f"🧬 进化引擎: 今日未运行 | 规则库 {evolution['total_rules']}条")

    # 猎手
    lines.append(f"🔍 盘中猎手: 发现 {hunter['discoveries']} | 信号 {hunter['signals']}")
    if hunter['win_rate'] is not None:
        lines[-1] += f" | 胜率 {hunter['win_rate']}%"

    # 全球联动
    if linkage['signal_count'] > 0:
        lines.append(f"🌐 联动信号: {linkage['signal_count']}个 ({linkage['summary']})")
    else:
        lines.append("🌐 联动信号: 外围平稳")

    # [V27] 盘后复盘全景(从kpl_post_review快照读取)
    post_review = safe_json_load(os.path.join(TRACK_PATH, f'kpl_post_review_{date_str}.json'), {})
    if post_review:
        lines.append("")
        lines.append("📊 市场全景(KPL复盘)")
        # 涨停
        lp = post_review.get("limitup", {})
        if lp:
            top = lp.get("top_sectors", [])[:3]
            sector_str = " | ".join(f"{s['name']}({s['count']})" for s in top)
            lines.append(f"  涨停{lp.get('total_count', 0)}只: {sector_str}")
        # 连板
        lb = post_review.get("lianban", {})
        if lb and lb.get("max_height", 0) > 0:
            ladder = lb.get("ladder", {})
            ld_str = " ".join(f"{k}板{v}" for k, v in sorted(ladder.items(), key=lambda x: -int(x[0])))
            lines.append(f"  连板最高{lb['max_height']}板: {ld_str}")
        # 赚钱效应
        me = post_review.get("money_effect", {})
        if me and "profit_pct" in me:
            pct = me["profit_pct"]
            emoji = "🟢" if pct >= 60 else "🟡" if pct >= 40 else "🔴"
            lines.append(f"  赚钱效应: {emoji}{pct:.0f}%")
        # 板块强弱
        ss = post_review.get("sector_strength", {})
        strong = [s["name"] for s in ss.get("strong", [])[:3]]
        weak = [s["name"] for s in ss.get("weak", [])[:3]]
        if strong:
            lines.append(f"  强势: {', '.join(strong)}")
        if weak:
            lines.append(f"  弱势: {', '.join(weak)}")
        # 热股
        hs = post_review.get("hot_stocks", [])
        if hs:
            names = [h.get("name", "?") for h in hs[:5]]
            lines.append(f"  热股: {', '.join(names)}")

    report_text = '\n'.join(lines)
    log(f"📋 战报生成完毕 ({len(lines)}行)", module=MODULE)

    return report_text


def run_evening_report(test_mode: bool = False):
    """主入口：生成并推送晚间战报"""
    try:
        date_str = _today()
        report = generate_evening_report(date_str)

        # 打印到日志
        print(f"\n{'='*50}")
        print(report)
        print(f"{'='*50}\n")

        # 推送企微
        if not test_mode:
            push_wechat("📋 YOGA 晚间战报", report)
            log("📱 晚间战报已推送", module=MODULE)
        else:
            log("[测试模式] 不推送", module=MODULE)

        # 保存到文件
        out_file = os.path.join(OUTPUT_PATH, f'evening_report_{date_str}.txt')
        os.makedirs(os.path.dirname(out_file), exist_ok=True)
        with open(out_file, 'w', encoding='utf-8') as f:
            f.write(report)
        log(f"💾 已保存: {out_file}", module=MODULE)

    except Exception as e:
        log(f"❌ 晚间战报异常: {e}", module=MODULE)
        import traceback
        traceback.print_exc()


if __name__ == '__main__':
    test_mode = '--test' in sys.argv
    run_evening_report(test_mode=test_mode)
