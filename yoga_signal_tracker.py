#!/usr/bin/env python3
"""
yoga_signal_tracker.py — YOGA 全量信号追踪器
每晚自动追踪 Brain 所有 BUY/WATCH/REJECT 信号的 T+1/T+2 实际表现
用于积累数据、验证策略、驱动模型进化

调度: 每交易日 15:30 收盘后运行
"""

import tushare as ts
import pandas as pd
import json, os, glob, time
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')

with open(os.path.join(BASE, 'config.json')) as f:
    cfg = json.load(f)
ts.set_token(cfg['tushare_token'])
pro = ts.pro_api()


def load_brain_decisions(date_str=None):
    """加载指定日期的 Brain 决策"""
    if not date_str:
        date_str = datetime.now().strftime('%Y%m%d')

    files = sorted(glob.glob(os.path.join(TRACK, f'brain_evening_{date_str}*.json')))
    if not files:
        return None, None

    all_picks = []
    engine = 'unknown'

    for f_path in files:
        with open(f_path) as f:
            brain = json.load(f)
        eng = brain.get('engine', 'qwen')
        picks = brain.get('decision', {}).get('picks', [])
        for p in picks:
            p['_engine'] = eng
            p['_file'] = os.path.basename(f_path)
        all_picks.extend(picks)
        engine = eng

    return all_picks, engine


def track_signal_performance(signal_date, eval_date=None):
    """
    追踪 signal_date 产生的信号在后续交易日的表现
    signal_date: 信号产生日 (YYYYMMDD)
    eval_date: 评估截止日 (默认=今天)
    """
    picks, engine = load_brain_decisions(signal_date)
    if not picks:
        print(f"⚠️ 未找到 {signal_date} 的 Brain 决策")
        return None

    if not eval_date:
        eval_date = datetime.now().strftime('%Y%m%d')

    print(f"📊 追踪 {signal_date} 决策 → 评估至 {eval_date}")
    print(f"   信号数: {len(picks)} | 引擎: {engine}")

    results = []
    for p in picks:
        ts_code = p.get('ts_code', '')
        name = p.get('name', '')
        action = p.get('action', '')
        confidence = p.get('confidence', 0)
        eng = p.get('_engine', 'unknown')

        if not ts_code:
            continue

        try:
            # 获取信号日后的K线
            df = pro.daily(ts_code=ts_code, start_date=signal_date, end_date=eval_date)
            if df is None or len(df) < 2:
                continue

            df = df.sort_values('trade_date').reset_index(drop=True)

            # T+0 = 信号产生当天 (晚间出信号，次日操作)
            # T+1 = 次日 (入场日)
            # T+2 = 第二个交易日

            if len(df) < 2:
                continue

            # 假设次日开盘买入
            t1_idx = 1 if df.iloc[0]['trade_date'] == signal_date else 0
            if t1_idx >= len(df):
                continue

            entry = df.iloc[t1_idx]['open']
            t1_close = df.iloc[t1_idx]['close']
            t1_high = df.iloc[t1_idx]['high']
            t1_low = df.iloc[t1_idx]['low']
            pnl_t1 = (t1_close / entry - 1) * 100

            pnl_t2 = None
            if t1_idx + 1 < len(df):
                t2_close = df.iloc[t1_idx + 1]['close']
                pnl_t2 = (t2_close / entry - 1) * 100

            result = {
                'ts_code': ts_code,
                'name': name,
                'action': action,
                'confidence': confidence,
                'engine': eng,
                'entry_price': round(entry, 2),
                'pnl_t1': round(pnl_t1, 2),
                'pnl_t2': round(pnl_t2, 2) if pnl_t2 is not None else None,
                'max_gain_t1': round((t1_high / entry - 1) * 100, 2),
                'max_drawdown_t1': round((t1_low / entry - 1) * 100, 2),
                'signal_date': signal_date,
            }
            results.append(result)
            time.sleep(0.05)

        except Exception as e:
            print(f"  ⚠️ {ts_code}: {e}")

    if not results:
        print("⚠️ 无有效追踪结果")
        return None

    # 统计
    buy_signals = [r for r in results if r['action'] == 'BUY']
    watch_signals = [r for r in results if r['action'] == 'WATCH']
    reject_signals = [r for r in results if r['action'] == 'REJECT']

    def calc_group_stats(group, label):
        if not group:
            return
        wins = sum(1 for r in group if r['pnl_t1'] > 0)
        avg = sum(r['pnl_t1'] for r in group) / len(group)
        print(f"\n  {label} ({len(group)}只):")
        print(f"    T+1 胜率: {wins/len(group)*100:.1f}% | 均盈亏: {avg:+.2f}%")
        for r in sorted(group, key=lambda x: x['pnl_t1'], reverse=True):
            emoji = '✅' if r['pnl_t1'] > 0 else '❌'
            print(f"    {emoji} {r['name']:8s} {r['pnl_t1']:>+6.2f}% (conf={r['confidence']}, {r['engine']})")

    calc_group_stats(buy_signals, 'BUY')
    calc_group_stats(watch_signals, 'WATCH')
    calc_group_stats(reject_signals, 'REJECT')

    # 保存
    tracker_file = os.path.join(TRACK, f'signal_track_{signal_date}.json')
    output = {
        'signal_date': signal_date,
        'eval_date': eval_date,
        'tracked_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'results': results,
        'summary': {
            'buy_count': len(buy_signals),
            'buy_win_rate': round(sum(1 for r in buy_signals if r['pnl_t1'] > 0) / len(buy_signals) * 100, 1) if buy_signals else 0,
            'reject_avg': round(sum(r['pnl_t1'] for r in reject_signals) / len(reject_signals), 2) if reject_signals else 0,
        }
    }
    with open(tracker_file, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n  💾 追踪结果: {tracker_file}")

    return output


def track_recent(days=5):
    """追踪最近N天的所有信号"""
    print(f"\n{'='*50}")
    print(f"  🔍 YOGA 信号追踪器 - 近{days}天")
    print(f"{'='*50}")

    today = datetime.now()
    for d in range(days, 0, -1):
        date = (today - timedelta(days=d)).strftime('%Y%m%d')
        files = glob.glob(os.path.join(TRACK, f'brain_evening_{date}*.json'))
        if files:
            track_signal_performance(date)
            print()


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1:
        track_signal_performance(sys.argv[1])
    else:
        track_recent(days=3)
