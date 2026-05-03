#!/usr/bin/env python3
"""
yoga_pattern_scanner.py — YOGA V22 河流1: 全A股模式扫描器
每日收盘后扫描全市场, 用回测验证的高胜率模式筛选候选

扫描模式 (按权重):
  ① 缩量回踩均线 (权重2.00, 胜率65.2%)
  ② 真超卖反弹   (权重1.93, 胜率65.7%)
  ③ 波浪回踩T+1  (权重1.67, 胜率55.0%)

调度: 每交易日 16:00
产出: track/pattern_candidates_{date}.json
"""

import tushare as ts
import pandas as pd
import numpy as np
import json, os, time
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')
CACHE_DIR = os.path.join(TRACK, 'daily_cache')
os.makedirs(CACHE_DIR, exist_ok=True)

from jaeger_core import get_config
ts.set_token(get_config('tushare_token', ''))
pro = ts.pro_api()

# 模式权重 (来自回测验证)
WEIGHTS = {
    'ma_touch': 2.00,
    'oversold_bounce': 1.93,
    'wave_pullback': 1.67,
}


# ══════════════════════════════════════════════════════════════
#  日线缓存
# ══════════════════════════════════════════════════════════════
def build_daily_cache(lookback=25):
    """
    按日期拉全市场日线, 构建本地缓存
    一次API调用 = 一整天5500只的数据, 效率极高
    """
    # 获取最近N个交易日
    cal = pro.trade_cal(
        exchange='SSE',
        start_date=(datetime.now() - timedelta(days=lookback * 2)).strftime('%Y%m%d'),
        end_date=datetime.now().strftime('%Y%m%d'),
        is_open='1'
    )
    trade_dates = sorted(cal['cal_date'].tolist())[-lookback:]

    print(f"  📦 构建日线缓存: {len(trade_dates)}天 ({trade_dates[0]}→{trade_dates[-1]})")

    all_frames = []
    for i, d in enumerate(trade_dates):
        cache_file = os.path.join(CACHE_DIR, f'daily_{d}.pkl')

        if os.path.exists(cache_file):
            df = pd.read_pickle(cache_file)
        else:
            df = pro.daily(trade_date=d)
            if df is not None and len(df) > 0:
                df.to_pickle(cache_file)
                if (i + 1) % 10 == 0:
                    time.sleep(0.3)
            else:
                continue

        all_frames.append(df)

    if not all_frames:
        return None

    big_df = pd.concat(all_frames, ignore_index=True)
    print(f"  📊 缓存完成: {len(big_df)}条 (约{len(big_df)//len(trade_dates)}只/天)")
    return big_df, trade_dates


def get_stock_df(big_df, ts_code):
    """从大表中提取单只股票的时序数据"""
    df = big_df[big_df['ts_code'] == ts_code].copy()
    return df.sort_values('trade_date').reset_index(drop=True)


# ══════════════════════════════════════════════════════════════
#  模式检测函数 (返回0-100分)
# ══════════════════════════════════════════════════════════════
def check_ma_touch(df):
    """
    ① 缩量回踩均线 (冠军策略)
    满分100, 条件全满=100, 部分满足=部分分
    """
    if len(df) < 22:
        return 0, {}

    df['ma5'] = df['close'].rolling(5).mean()
    df['ma10'] = df['close'].rolling(10).mean()
    df['ma20'] = df['close'].rolling(20).mean()
    df['vol_ma5'] = df['vol'].rolling(5).mean()

    row = df.iloc[-1]
    if any(pd.isna([row.get('ma5'), row.get('ma10'), row.get('ma20')])):
        return 0, {}

    score = 0
    details = {}

    # 多头排列: MA5 > MA10 > MA20 (必要条件, 40分)
    if row['ma5'] > row['ma10'] > row['ma20']:
        score += 40
        details['ma_aligned'] = True
    else:
        return 0, {}  # 不满足多头排列直接0分

    # MA10斜率向上 (15分)
    if len(df) >= 6 and not pd.isna(df.iloc[-6]['ma10']):
        slope = (row['ma10'] - df.iloc[-6]['ma10']) / df.iloc[-6]['ma10'] * 100
        if slope > 0.5:
            score += 15
            details['ma10_slope'] = round(slope, 2)

    # 低点触及MA10 (25分)
    touch_dist = (row['low'] - row['ma10']) / row['ma10'] * 100
    if -1.5 <= touch_dist <= 0.5:
        score += 25
        details['touch_dist'] = round(touch_dist, 2)
    elif -2.5 <= touch_dist <= 1.0:
        score += 10  # 部分分
        details['touch_dist'] = round(touch_dist, 2)

    # 收盘在MA10上方 (10分)
    if row['close'] >= row['ma10']:
        score += 10
        details['close_above_ma10'] = True

    # 缩量 (10分)
    if not pd.isna(row['vol_ma5']) and row['vol_ma5'] > 0:
        vol_ratio = row['vol'] / row['vol_ma5']
        if vol_ratio < 0.8:
            score += 10
            details['vol_ratio'] = round(vol_ratio, 2)

    return score, details


def check_oversold_bounce(df):
    """
    ② 真超卖反弹
    """
    if len(df) < 12:
        return 0, {}

    df['ma10'] = df['close'].rolling(10).mean()
    row = df.iloc[-1]
    score = 0
    details = {}

    # 连续下跌天数 (30分)
    consec_down = 0
    for j in range(len(df) - 1, max(len(df) - 10, 0), -1):
        if df.iloc[j]['pct_chg'] < 0:
            consec_down += 1
        else:
            break
    details['consec_down'] = consec_down

    if consec_down >= 5:
        score += 30
    elif consec_down >= 4:
        score += 15

    # 近5日累计跌幅 (20分)
    if len(df) >= 6:
        cum_5d = (row['close'] / df.iloc[-6]['close'] - 1) * 100
        details['cum_5d'] = round(cum_5d, 2)
        if cum_5d < -5:
            score += 20
        elif cum_5d < -3:
            score += 10

    # 缩量 (15分)
    if len(df) >= 8:
        vol3 = df.iloc[-3:]['vol'].mean()
        vol5p = df.iloc[-8:-3]['vol'].mean()
        if vol5p > 0:
            vol_ratio = vol3 / vol5p
            details['vol_ratio'] = round(vol_ratio, 2)
            if vol_ratio < 0.7:
                score += 15
            elif vol_ratio < 0.85:
                score += 8

    # 乖离率为负 (15分)
    if not pd.isna(row.get('ma10')):
        bias = (row['close'] / row['ma10'] - 1) * 100
        details['bias'] = round(bias, 2)
        if bias < -3:
            score += 15
        elif bias < -1:
            score += 8

    # 止跌信号: 收阳或十字星 (20分)
    if row['close'] >= row['open'] * 0.998:
        score += 20
        details['stop_signal'] = True

    return score, details


def check_wave_pullback(df):
    """
    ③ 波浪回踩T+1
    """
    if len(df) < 22:
        return 0, {}

    row = df.iloc[-1]
    score = 0
    details = {}

    # 近20日涨幅 > 20% (35分)
    if len(df) >= 21:
        g20 = (row['close'] / df.iloc[-21]['close'] - 1) * 100
        details['gain_20d'] = round(g20, 2)
        if g20 >= 20:
            score += 35
        elif g20 >= 15:
            score += 15
        else:
            return 0, {}  # 不够强势

    # 回调: 近5日高点回撤≥3% (20分)
    recent_high = df.iloc[-5:]['high'].max()
    pullback = (recent_high - row['low']) / recent_high * 100
    details['pullback'] = round(pullback, 2)
    if pullback >= 3:
        score += 20
    elif pullback >= 2:
        score += 10

    # 低点不破20日前价格 (20分)
    recent_low = df.iloc[-4:]['low'].min()
    base_price = df.iloc[-21]['close'] if len(df) >= 21 else df.iloc[0]['close']
    if recent_low > base_price:
        score += 20
        details['trend_intact'] = True

    # 放量阳线 (25分)
    if row['pct_chg'] >= 1.5:
        score += 15
        if len(df) >= 2 and row['vol'] > df.iloc[-2]['vol'] * 1.15:
            score += 10
            details['volume_confirm'] = True

    return score, details


# ══════════════════════════════════════════════════════════════
#  主扫描流程
# ══════════════════════════════════════════════════════════════
def scan(target_date=None):
    """全A股模式扫描"""
    if not target_date:
        target_date = datetime.now().strftime('%Y%m%d')

    print(f"\n{'='*55}")
    print(f"  🔬 YOGA V22 河流1: 全A股模式扫描")
    print(f"  目标日期: {target_date}")
    print(f"{'='*55}\n")

    # 1. 构建/更新日线缓存
    t0 = time.time()
    result = build_daily_cache(lookback=25)
    if result is None:
        print("  ❌ 日线缓存构建失败")
        return None
    big_df, trade_dates = result
    print(f"  ⏱️ 缓存耗时: {time.time()-t0:.1f}s")

    # 2. 获取所有股票代码
    all_codes = big_df['ts_code'].unique()

    # 过滤: 排除ST、科创板、北交所
    stock_basic = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
    valid = stock_basic[~stock_basic['name'].str.contains('ST|退', na=False)]
    valid_codes = set(valid['ts_code'])
    # 排除688/8/4开头
    valid_codes = {c for c in valid_codes
                   if not c.startswith(('688', '8', '4'))}
    codes = [c for c in all_codes if c in valid_codes]
    print(f"  📊 扫描范围: {len(codes)} 只")

    # 代码→名称映射
    name_map = dict(zip(stock_basic['ts_code'], stock_basic['name']))

    # 3. 逐只扫描
    candidates = []
    pattern_counts = {'ma_touch': 0, 'oversold_bounce': 0, 'wave_pullback': 0}

    for i, code in enumerate(codes):
        df = get_stock_df(big_df, code)
        if len(df) < 15:
            continue

        # 确保目标日期有数据
        if target_date not in df['trade_date'].values:
            continue

        # 截断到目标日期
        df = df[df['trade_date'] <= target_date].reset_index(drop=True)
        if len(df) < 15:
            continue

        row = df.iloc[-1]

        # [V28 接线] kline60 噪音过滤前置门槛
        # 如果 60m K线噪音过高，该股票信号不可信，直接跳过
        try:
            from yoga_quant_models import kline60_noise_filter
            # 将日线重采样为伪 60m bars（每 3 根日线 ≈ 一个大级别 bar）
            _noise_bars = []
            _chunk_size = 3
            for _ci in range(0, len(df), _chunk_size):
                _block = df.iloc[_ci:_ci + _chunk_size]
                if len(_block) < 2:
                    continue
                _noise_bars.append({
                    "open": float(_block.iloc[0]['open']),
                    "high": float(_block['high'].max()),
                    "low": float(_block['low'].min()),
                    "close": float(_block.iloc[-1]['close']),
                    "volume": float(_block['vol'].sum()),
                })
            if len(_noise_bars) >= 6:
                _nf = kline60_noise_filter(_noise_bars[-20:])
                if _nf.get("noise_level", 1.0) > 0.7:
                    continue  # 噪音太高，信号不可靠，跳过
        except Exception:
            pass  # 模块不可用时不阻断

        # 跑三个模式
        s1, d1 = check_ma_touch(df)
        s2, d2 = check_oversold_bounce(df)
        s3, d3 = check_wave_pullback(df)

        # 加权综合分
        weighted = (s1 * WEIGHTS['ma_touch'] +
                    s2 * WEIGHTS['oversold_bounce'] +
                    s3 * WEIGHTS['wave_pullback'])

        # 找出命中的模式 (得分>50的)
        matched = []
        if s1 >= 50:
            matched.append('缩量回踩均线')
            pattern_counts['ma_touch'] += 1
        if s2 >= 50:
            matched.append('真超卖反弹')
            pattern_counts['oversold_bounce'] += 1
        if s3 >= 50:
            matched.append('波浪回踩T+1')
            pattern_counts['wave_pullback'] += 1

        if not matched:
            continue

        # 过热过滤: 涨停排除
        if row['pct_chg'] > 9.5:
            continue

        # [V28] 将噪音等级写入 details
        _noise_info = {}
        try:
            if '_nf' in dir() and _nf:
                _noise_info = {
                    'noise_level': round(_nf.get('noise_level', -1), 3),
                    'filtered_trend': _nf.get('filtered_trend', ''),
                    'is_valid_signal': _nf.get('is_valid_signal', True),
                }
        except Exception:
            pass

        candidates.append({
            'ts_code': code,
            'name': name_map.get(code, code),
            'close': round(row['close'], 2),
            'pct_chg': round(row['pct_chg'], 2),
            'pattern_score': round(weighted, 1),
            'matched_patterns': matched,
            'scores': {
                'ma_touch': s1,
                'oversold_bounce': s2,
                'wave_pullback': s3,
            },
            'details': {
                'ma_touch': d1 if s1 >= 50 else {},
                'oversold_bounce': d2 if s2 >= 50 else {},
                'wave_pullback': d3 if s3 >= 50 else {},
                'noise_filter': _noise_info,
            },
        })

        if (i + 1) % 1000 == 0:
            print(f"  [{i+1}/{len(codes)}] 候选: {len(candidates)}")

    # 排序
    candidates.sort(key=lambda x: x['pattern_score'], reverse=True)

    # 输出
    print(f"\n  ✅ 扫描完成: {len(candidates)} 只候选")
    print(f"     模式分布: {pattern_counts}")
    print(f"     ⏱️ 总耗时: {time.time()-t0:.1f}s")

    # Top 10 预览
    print(f"\n  === TOP 10 候选 ===")
    for i, c in enumerate(candidates[:10], 1):
        patterns = ' + '.join(c['matched_patterns'])
        print(f"  {i:>2d}. {c['name']:8s} ({c['ts_code']}) "
              f"分:{c['pattern_score']:>6.1f} | {c['pct_chg']:+.2f}% | {patterns}")

    # 保存
    output = {
        'date': target_date,
        'scanned_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'total_scanned': len(codes),
        'total_candidates': len(candidates),
        'pattern_counts': pattern_counts,
        'candidates': candidates,
    }
    out_path = os.path.join(TRACK, f'pattern_candidates_{target_date}.json')
    with open(out_path, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2, default=str)
    print(f"\n  💾 {out_path}")

    return output


if __name__ == '__main__':
    import sys
    date = sys.argv[1] if len(sys.argv) > 1 else None
    scan(date)
