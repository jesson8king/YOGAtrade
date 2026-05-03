#!/usr/bin/env python3
"""
yoga_resonance.py — YOGA 多信号共振扫描器 (轻量版)
双信号共振即输出, 不追求完美共振(那等于一字板)

信号源:
  A: Brain BUY (Opus/Qwen)
  B: 龙虎榜黄金席位净买入
  C: 技术面模式匹配 (缩量回踩/真超卖)

规则:
  双共振(≥2个信号) → 推送, 标记⚡
  三共振(≥3个信号) → 强推, 标记⚡⚡⚡ (但大概率买不进)

调度: 每交易日 19:00 (Brain + 龙虎榜数据都齐了)
"""

import json, os, glob
from datetime import datetime
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')


def scan_resonance(date=None):
    if not date:
        date = datetime.now().strftime('%Y%m%d')

    print(f"\n  ⚡ 共振扫描 {date}")

    signals = defaultdict(lambda: {'sources': [], 'score': 0, 'details': {}})

    # 信号A: Brain BUY
    for f in glob.glob(os.path.join(TRACK, f'brain_evening_{date}*.json')):
        with open(f) as fp:
            brain = json.load(fp)
        eng = brain.get('engine', 'qwen')
        for p in brain.get('decision', {}).get('picks', []):
            if p.get('action') == 'BUY':
                code = p['ts_code']
                signals[code]['sources'].append(f'Brain({eng})')
                signals[code]['score'] += 25 + p.get('confidence', 0) * 3
                signals[code]['details']['brain'] = {
                    'engine': eng, 'confidence': p.get('confidence', 0),
                    'entry': p.get('entry_zone', p.get('entry_price', '')),
                    'target': p.get('target', ''),
                }

    # 信号B: 龙虎榜
    shadow_file = os.path.join(TRACK, f'shadow_signal_{date}.json')
    if os.path.exists(shadow_file):
        with open(shadow_file) as f:
            shadow = json.load(f)
        for s in shadow.get('signals', []):
            code = s['ts_code']
            tier = s['seats'][0]['tier'] if s.get('seats') else 'B'
            signals[code]['sources'].append(f'龙虎榜({tier})')
            signals[code]['score'] += {'S': 40, 'A': 25, 'B': 15}.get(tier, 10)
            signals[code]['details']['shadow'] = s

    # 信号C: 模式匹配 (从回测权重读取)
    weights_file = os.path.join(TRACK, 'strategy_weights.json')
    if os.path.exists(weights_file):
        with open(weights_file) as f:
            w = json.load(f)
        # 模式匹配信号需要实时扫描, 这里简化: 如果Brain+龙虎榜都有就加分
        pass  # 技术面在 shadow_trade 里已经评了

    # 筛选双共振
    resonance = {k: v for k, v in signals.items() if len(v['sources']) >= 2}

    if not resonance:
        print(f"  — 今日无共振信号")
        return None

    ranked = sorted(resonance.items(), key=lambda x: x[1]['score'], reverse=True)

    print(f"\n  {'⚡'*3} 共振信号 ({len(ranked)}只)")
    for code, info in ranked[:3]:
        n = len(info['sources'])
        emoji = '⚡' * n
        src = ' + '.join(info['sources'])
        brain_info = info['details'].get('brain', {})
        print(f"  {emoji} {code} 综合{info['score']}分")
        print(f"     来源: {src}")
        if brain_info:
            print(f"     Brain: conf={brain_info.get('confidence')} target={brain_info.get('target')}")

    # 保存
    out = {
        'date': date, 'generated': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'resonance': [{
            'ts_code': k, 'sources': v['sources'],
            'score': v['score'], 'details': v['details']
        } for k, v in ranked[:5]]
    }
    path = os.path.join(TRACK, f'resonance_{date}.json')
    with open(path, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=2, default=str)
    print(f"  💾 {path}")
    return out


if __name__ == '__main__':
    import sys
    scan_resonance(sys.argv[1] if len(sys.argv) > 1 else None)
