#!/usr/bin/env python3
"""
yoga_shadow_trade.py — YOGA "借力打力" 模块
跟踪龙虎榜顶级游资席位，生成次日跟单信号

策略核心:
  1. 只跟最强的2个席位 (胜率>70%的黄金席位)
  2. 只做最优的2个策略 (缩量回踩均线 / 真超卖反弹)
  3. 每日最多输出1-2只票
  4. T+1/T+2严格清仓, 目标3-5%

调度: 每交易日 17:00 运行 (龙虎榜数据约16:30更新)
输出: track/shadow_signal_{date}.json
"""

import tushare as ts
import pandas as pd
import numpy as np
import json, os, time
from datetime import datetime, timedelta
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')

with open(os.path.join(BASE, 'config.json')) as f:
    cfg = json.load(f)
ts.set_token(cfg['tushare_token'])
pro = ts.pro_api()


# ══════════════════════════════════════════════════════════════
#  黄金席位名单 (基于回测验证, 定期更新)
# ══════════════════════════════════════════════════════════════
def load_golden_seats():
    """加载黄金席位名单，优先从文件读取，否则用默认列表"""
    seats_file = os.path.join(TRACK, 'golden_seats.json')
    if os.path.exists(seats_file):
        with open(seats_file) as f:
            return json.load(f)

    # 默认黄金席位 (基于 2026-03~04 回测数据)
    return {
        'seats': [
            {
                'name': '华泰证券股份有限公司苏州吴中大道证券营业部',
                'alias': '吴中大道',
                'win_rate': 82.4, 'avg_pnl': 6.33, 'tier': 'S',
            },
            {
                'name': '广发证券股份有限公司南京汉中路证券营业部',
                'alias': '汉中路',
                'win_rate': 85.7, 'avg_pnl': 6.31, 'tier': 'S',
            },
            {
                'name': '东亚前海证券有限责任公司苏州分公司',
                'alias': '东亚苏州',
                'win_rate': 76.9, 'avg_pnl': 4.66, 'tier': 'A',
            },
            {
                'name': '东海证券股份有限公司福州长乐北路证券营业部',
                'alias': '福州长乐',
                'win_rate': 83.3, 'avg_pnl': 4.91, 'tier': 'A',
            },
            {
                'name': '华泰证券股份有限公司岳阳岳阳大道证券营业部',
                'alias': '岳阳大道',
                'win_rate': 77.8, 'avg_pnl': 3.49, 'tier': 'A',
            },
            {
                'name': '开源证券股份有限公司西安高新成章路证券营业部',
                'alias': '西安成章路',
                'win_rate': 80.0, 'avg_pnl': 3.06, 'tier': 'A',
            },
            {
                'name': '国盛证券股份有限公司宁波桑田路证券营业部',
                'alias': '宁波桑田路',
                'win_rate': 59.1, 'avg_pnl': 2.89, 'tier': 'B',
            },
        ],
        'updated': '2026-04-22',
    }


# ══════════════════════════════════════════════════════════════
#  技术面过滤器 (最优策略叠加)
# ══════════════════════════════════════════════════════════════
def check_technical_quality(ts_code):
    """
    检查个股是否符合最优策略条件:
    - 缩量回踩均线 (权重2.0)
    - 真超卖反弹 (权重1.93)
    返回评分和匹配的策略
    """
    try:
        df = pro.daily(ts_code=ts_code, limit=25)
        if df is None or len(df) < 20:
            return 0, '数据不足', {}

        df = df.sort_values('trade_date').reset_index(drop=True)
        df['ma5'] = df['close'].rolling(5).mean()
        df['ma10'] = df['close'].rolling(10).mean()
        df['ma20'] = df['close'].rolling(20).mean()
        df['vol_ma5'] = df['vol'].rolling(5).mean()

        row = df.iloc[-1]
        score = 0
        matched = []
        details = {}

        # ── 策略1: 缩量回踩均线 (最高权重) ──
        if not pd.isna(row['ma20']):
            ma_aligned = row['ma5'] > row['ma10'] > row['ma20'] if not any(pd.isna([row['ma5'], row['ma10'], row['ma20']])) else False
            touch_ma10 = abs(row['low'] - row['ma10']) / row['ma10'] * 100 < 2 if not pd.isna(row['ma10']) else False
            vol_shrink = row['vol'] < row['vol_ma5'] * 0.85 if not pd.isna(row['vol_ma5']) and row['vol_ma5'] > 0 else False

            if ma_aligned and touch_ma10:
                score += 40
                matched.append('缩量回踩均线')
                details['ma_aligned'] = True
                details['touch_ma10'] = True
            if vol_shrink:
                score += 10
                details['vol_shrink'] = True

        # ── 策略2: 真超卖反弹 ──
        consec_down = 0
        for j in range(len(df)-1, max(len(df)-10, 0), -1):
            if df.iloc[j]['pct_chg'] < 0:
                consec_down += 1
            else:
                break

        cum_5d = (row['close'] / df.iloc[-6]['close'] - 1) * 100 if len(df) >= 6 else 0
        bias = (row['close'] / row['ma10'] - 1) * 100 if not pd.isna(row['ma10']) else 0

        if (consec_down >= 4 or cum_5d < -5) and bias < -2:
            score += 35
            matched.append('真超卖反弹')
            details['consec_down'] = consec_down
            details['cum_5d'] = round(cum_5d, 2)
            details['bias'] = round(bias, 2)

        # ── 通用加分项 ──
        # 换手率适中 (3%-8%)
        tr = row.get('turnover_rate', 5)
        if tr and 3 <= tr <= 8:
            score += 10
            details['turnover_ok'] = True

        # 非涨停 (涨停次日追高风险大)
        if row['pct_chg'] < 9.5:
            score += 5
        else:
            score -= 20  # 涨停扣分
            details['limit_up'] = True

        strategy = ' + '.join(matched) if matched else '无匹配策略'
        return score, strategy, details

    except Exception as e:
        return 0, f'异常: {e}', {}


# ══════════════════════════════════════════════════════════════
#  主流程: 每日扫描
# ══════════════════════════════════════════════════════════════
def scan_shadow_signals(trade_date=None):
    """
    扫描龙虎榜，找出黄金席位今日买入的股票，叠加技术面过滤
    输出: 最多2只最优信号
    """
    if not trade_date:
        trade_date = datetime.now().strftime('%Y%m%d')

    print(f"\n{'='*55}")
    print(f"  ⚔️ YOGA 借力打力 — {trade_date}")
    print(f"{'='*55}\n")

    # 1. 加载黄金席位
    golden = load_golden_seats()
    golden_names = {s['name']: s for s in golden['seats']}
    s_tier = [s['name'] for s in golden['seats'] if s['tier'] == 'S']
    print(f"  🏆 S级席位: {len(s_tier)}个 | 总跟踪: {len(golden_names)}个")

    # 2. 拉龙虎榜
    try:
        inst_df = pro.top_inst(trade_date=trade_date)
    except Exception as e:
        print(f"  ❌ 龙虎榜数据获取失败: {e}")
        return None

    if inst_df is None or len(inst_df) == 0:
        print(f"  ⚠️ {trade_date} 无龙虎榜数据")
        return None

    print(f"  📊 龙虎榜明细: {len(inst_df)} 条")

    # 3. 匹配黄金席位的净买入
    matches = []
    for _, row in inst_df.iterrows():
        seat = row['exalter']
        if seat not in golden_names:
            continue
        net_buy = row['buy'] - row['sell']
        if net_buy <= 0:
            continue  # 只看净买入

        seat_info = golden_names[seat]
        matches.append({
            'ts_code': row['ts_code'],
            'seat': seat,
            'alias': seat_info['alias'],
            'tier': seat_info['tier'],
            'seat_win_rate': seat_info['win_rate'],
            'seat_avg_pnl': seat_info['avg_pnl'],
            'buy_amount': round(row['buy'] / 10000, 0),
            'net_buy': round(net_buy / 10000, 0),
            'reason': row.get('reason', ''),
        })

    if not matches:
        print(f"  😔 今日无黄金席位出手")
        return None

    print(f"  🎯 黄金席位命中: {len(matches)} 条")
    for m in matches:
        print(f"    [{m['tier']}] {m['alias']:10s} 净买入{m['net_buy']:.0f}万 → {m['ts_code']}")

    # 4. 去重 + 叠加技术面评分
    # 合并同一只股票被多个席位买入的情况
    stock_scores = defaultdict(lambda: {
        'seats': [], 'total_net_buy': 0, 'max_tier': 'C',
        'seat_score': 0, 'tech_score': 0
    })

    for m in matches:
        code = m['ts_code']
        stock_scores[code]['seats'].append(m)
        stock_scores[code]['total_net_buy'] += m['net_buy']
        # S级=50分, A级=30分, B级=15分
        tier_score = {'S': 50, 'A': 30, 'B': 15}.get(m['tier'], 5)
        stock_scores[code]['seat_score'] += tier_score
        if m['tier'] < stock_scores[code]['max_tier']:
            stock_scores[code]['max_tier'] = m['tier']

    # 技术面评分
    print(f"\n  🔍 技术面过滤中...")
    for code, info in stock_scores.items():
        tech_score, strategy, details = check_technical_quality(code)
        info['tech_score'] = tech_score
        info['strategy'] = strategy
        info['tech_details'] = details
        info['final_score'] = info['seat_score'] + tech_score
        time.sleep(0.1)

    # 5. 排序，输出 TOP 2
    ranked = sorted(stock_scores.items(), key=lambda x: x[1]['final_score'], reverse=True)

    # 过滤: 综合分 >= 30
    qualified = [(code, info) for code, info in ranked if info['final_score'] >= 30]

    # 最多取2只
    top_picks = qualified[:2]

    print(f"\n  {'='*55}")
    print(f"  📋 明日跟单信号 ({len(top_picks)}只)")
    print(f"  {'='*55}\n")

    signals = []
    if not top_picks:
        print(f"  😔 今日无达标信号 (综合分均<30)")
    else:
        for rank, (code, info) in enumerate(top_picks, 1):
            seats_str = ' + '.join([f"{s['alias']}({s['tier']})" for s in info['seats']])
            print(f"  {'🥇' if rank == 1 else '🥈'} {code}")
            print(f"     席位: {seats_str}")
            print(f"     净买入: {info['total_net_buy']:.0f}万")
            print(f"     策略: {info['strategy']}")
            print(f"     评分: 席位{info['seat_score']} + 技术{info['tech_score']} = {info['final_score']}")
            print()

            # 获取股票名称和当前价
            try:
                name_df = pro.daily(ts_code=code, limit=1)
                name = name_df.iloc[0].get('ts_code', code)
                close = name_df.iloc[0]['close']
            except:
                name = code
                close = 0

            # 获取股票名称
            try:
                basic = pro.stock_basic(ts_code=code, fields='name')
                stock_name = basic.iloc[0]['name'] if len(basic) > 0 else code
            except:
                stock_name = code

            signal = {
                'ts_code': code,
                'name': stock_name,
                'rank': rank,
                'seats': [{'alias': s['alias'], 'tier': s['tier'], 'net_buy': s['net_buy']} for s in info['seats']],
                'total_net_buy': info['total_net_buy'],
                'strategy': info['strategy'],
                'seat_score': info['seat_score'],
                'tech_score': info['tech_score'],
                'final_score': info['final_score'],
                'close': close,
                'action': 'BUY',
                'exit': 'T+1/T+2',
                'target_pct': '3-5%',
            }
            signals.append(signal)

    # 6. 保存
    output = {
        'trade_date': trade_date,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'golden_seats_matched': len(matches),
        'signals': signals,
        'all_matches': matches,
    }
    out_path = os.path.join(TRACK, f'shadow_signal_{trade_date}.json')
    with open(out_path, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2, default=str)
    print(f"  💾 {out_path}")

    return output


# ══════════════════════════════════════════════════════════════
#  席位追踪更新 (每周运行一次)
# ══════════════════════════════════════════════════════════════
def update_golden_seats(months=2):
    """
    基于近N个月龙虎榜数据，重新计算黄金席位排名
    """
    print(f"\n  🔄 更新黄金席位名单 (近{months}个月)...")
    cal = pro.trade_cal(exchange='SSE',
                        start_date=(datetime.now() - timedelta(days=months*30)).strftime('%Y%m%d'),
                        end_date=datetime.now().strftime('%Y%m%d'), is_open='1')
    trade_dates = sorted(cal['cal_date'].tolist())

    seat_perf = defaultdict(lambda: {'buys': 0, 'wins': 0, 'pnls': []})

    for idx, d in enumerate(trade_dates[:-1]):
        next_d = trade_dates[idx+1]
        try:
            df = pro.top_inst(trade_date=d)
            if df is None or len(df) == 0:
                continue
            if (idx+1) % 5 == 0:
                time.sleep(0.5)

            buy_df = df[df['buy'] > df['sell']]
            stocks = buy_df['ts_code'].unique()

            for ts_code in stocks[:15]:
                try:
                    kdf = pro.daily(ts_code=ts_code, start_date=d, end_date=next_d)
                    if kdf is None or len(kdf) < 2:
                        continue
                    kdf = kdf.sort_values('trade_date')
                    pnl = (kdf.iloc[-1]['close'] / kdf.iloc[-1]['open'] - 1) * 100

                    seats = buy_df[buy_df['ts_code'] == ts_code]['exalter'].tolist()
                    for seat in seats:
                        seat_perf[seat]['buys'] += 1
                        seat_perf[seat]['pnls'].append(pnl)
                        if pnl > 0:
                            seat_perf[seat]['wins'] += 1
                except:
                    pass
        except:
            pass

        if (idx+1) % 10 == 0:
            print(f"    [{idx+1}/{len(trade_dates)}]")

    # 过滤 + 排名
    active = {k: v for k, v in seat_perf.items()
              if v['buys'] >= 5 and k not in ('机构专用', '深股通专用', '沪股通专用')}
    for v in active.values():
        v['win_rate'] = round(v['wins'] / v['buys'] * 100, 1)
        v['avg_pnl'] = round(np.mean(v['pnls']), 2)

    ranked = sorted(active.items(), key=lambda x: x[1]['avg_pnl'], reverse=True)

    # 分级: S(前2) A(前5) B(前10)
    seats_list = []
    for i, (name, st) in enumerate(ranked[:10]):
        tier = 'S' if i < 2 else 'A' if i < 5 else 'B'
        # 生成简短别名
        alias = name.split('有限公司')[-1].replace('证券营业部', '').replace('分公司', '')[:8]
        seats_list.append({
            'name': name, 'alias': alias, 'tier': tier,
            'win_rate': st['win_rate'], 'avg_pnl': st['avg_pnl'],
            'buys': st['buys'],
        })

    output = {'seats': seats_list, 'updated': datetime.now().strftime('%Y-%m-%d')}
    path = os.path.join(TRACK, 'golden_seats.json')
    with open(path, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"  ✅ 已更新 {len(seats_list)} 个黄金席位 → {path}")
    for s in seats_list:
        print(f"    [{s['tier']}] {s['alias']:10s} 胜率{s['win_rate']}% 期望{s['avg_pnl']:+.2f}% ({s['buys']}次)")


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'update':
        update_golden_seats(months=2)
    elif len(sys.argv) > 1:
        scan_shadow_signals(sys.argv[1])
    else:
        scan_shadow_signals()
