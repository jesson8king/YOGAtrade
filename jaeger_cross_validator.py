#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔀 jaeger_cross_validator.py — 因子×Brain 交叉验证 V1.0
============================================================
YOGA P5.2: 借鉴 AlphaEar 量化修正架构

核心逻辑:
  因子信号说买 + Brain说买 → 高置信度(+2 confidence)
  因子信号说买 + Brain说卖 → 触发预警
  因子信号说卖 + Brain说买 → 触发预警
  因子信号说卖 + Brain说卖 → 高置信度拒绝

运行时机: Brain 决策之前，作为额外参考信息注入 prompt
============================================================
"""
import os
import sys
import json
import glob
import datetime

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
sys.path.insert(0, BASE_PATH)

MODULE = 'CrossValidator'

try:
    from jaeger_core import log, safe_json_load
except ImportError:
    def log(msg, module='CrossVal', **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                return json.load(fh)
        except Exception:
            return d if d is not None else {}


def get_factor_signals(ts_code: str) -> dict:
    """
    读取因子系统对某只股票的评分
    数据源: pipeline_report / factor_backtest 的输出
    """
    today = datetime.datetime.now().strftime('%Y%m%d')
    result = {
        'factor_score': 0,
        'factor_signal': '',
        'factor_detail': '',
        'source': 'none',
    }

    # 1. 从 pipeline_report 读取
    pipeline_file = os.path.join(TRACK_PATH, f'pipeline_report_{today}.json')
    if os.path.exists(pipeline_file):
        pipeline = safe_json_load(pipeline_file, {})
        for pick in pipeline.get('top_picks', []):
            code = pick.get('code', '')
            if code and code in ts_code:
                result['factor_score'] = float(pick.get('factor_score', 0) or 0)
                result['factor_signal'] = str(pick.get('factor_signal', ''))
                result['factor_detail'] = str(pick.get('theory_summary', ''))
                result['source'] = 'pipeline'
                break

    # 2. 从 ai_focus 读取
    if result['source'] == 'none':
        focus_file = os.path.join(TRACK_PATH, 'ai_focus.json')
        if os.path.exists(focus_file):
            focus = safe_json_load(focus_file, {})
            for stock in focus.get('top10', focus.get('stocks', [])):
                if ts_code in str(stock.get('ts_code', '')):
                    result['factor_score'] = float(stock.get('factor_score', stock.get('score', 0)) or 0)
                    result['factor_signal'] = str(stock.get('factor_signal', ''))
                    result['source'] = 'ai_focus'
                    break

    return result


def cross_validate(brain_picks: list) -> dict:
    """
    交叉验证 Brain picks 与 因子信号
    返回: {ts_code: {agreement, factor_score, brain_action, advisory}}
    """
    results = {}

    for pick in brain_picks:
        ts_code = pick.get('ts_code', '')
        if not ts_code:
            continue

        brain_action = pick.get('action', '')
        brain_conf = int(pick.get('confidence', 0) or 0)

        factor = get_factor_signals(ts_code)
        fscore = factor['factor_score']
        fsignal = factor['factor_signal']

        # 判定一致性
        brain_bullish = brain_action == 'BUY'
        brain_bearish = brain_action == 'REJECT'

        factor_bullish = fscore >= 70 or 'buy' in fsignal.lower() or '买' in fsignal
        factor_bearish = fscore <= 30 or 'sell' in fsignal.lower() or '卖' in fsignal

        if brain_bullish and factor_bullish:
            agreement = 'STRONG_AGREE'
            advisory = f'✅ 双重确认: Brain买入+因子看多({fscore}分) → confidence+2'
            conf_adj = 2
        elif brain_bearish and factor_bearish:
            agreement = 'STRONG_AGREE_REJECT'
            advisory = f'✅ 双重拒绝: Brain拒绝+因子看空({fscore}分)'
            conf_adj = 0
        elif brain_bullish and factor_bearish:
            agreement = 'CONFLICT'
            advisory = f'⚠️ 冲突: Brain买入但因子看空({fscore}分) → 需要额外审视'
            conf_adj = -2
        elif brain_bearish and factor_bullish:
            agreement = 'CONFLICT'
            advisory = f'⚠️ 冲突: Brain拒绝但因子看多({fscore}分) → 可能错过机会'
            conf_adj = 0
        elif factor['source'] == 'none':
            agreement = 'NO_FACTOR'
            advisory = f'ℹ️ 该股无因子评分数据'
            conf_adj = 0
        else:
            agreement = 'PARTIAL'
            advisory = f'⬜ 部分一致: 因子{fscore}分, Brain={brain_action}'
            conf_adj = 0

        results[ts_code] = {
            'ts_code': ts_code,
            'name': pick.get('name', ''),
            'brain_action': brain_action,
            'brain_confidence': brain_conf,
            'factor_score': fscore,
            'factor_signal': fsignal,
            'agreement': agreement,
            'advisory': advisory,
            'confidence_adjustment': conf_adj,
        }

        log(f"  🔀 {pick.get('name','?')}: {advisory}", module=MODULE)

    return results


def get_cross_validation_context() -> str:
    """供 Brain prompt 调用: 读取今日因子数据，生成交叉验证参考文本"""
    today = datetime.datetime.now().strftime('%Y%m%d')

    # 读取 pipeline 中的因子信号
    pipeline_file = os.path.join(TRACK_PATH, f'pipeline_report_{today}.json')
    if not os.path.exists(pipeline_file):
        return ''

    pipeline = safe_json_load(pipeline_file, {})
    top_picks = pipeline.get('top_picks', [])
    if not top_picks:
        return ''

    lines = ['【因子×Brain 交叉验证参考（P5.2）】']
    has_data = False
    for pick in top_picks[:10]:
        fscore = float(pick.get('factor_score', 0) or 0)
        fsignal = pick.get('factor_signal', '')
        if fscore > 0 or fsignal:
            name = pick.get('name', pick.get('code', '?'))
            lines.append(f"  {name}: 因子评分{fscore:.0f} | 信号:{fsignal}")
            has_data = True

    if has_data:
        lines.append("  ⚠️ 如果你的BUY判断与因子信号矛盾(因子<30)，请在reason中解释为什么")
        return '\n'.join(lines)
    return ''


if __name__ == '__main__':
    # 测试: 读取今日 pipeline, 展示因子信号
    print("🔀 交叉验证测试")
    ctx = get_cross_validation_context()
    if ctx:
        print(ctx)
    else:
        print("ℹ️ 今日无因子数据")
