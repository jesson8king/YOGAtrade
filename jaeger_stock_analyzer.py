#!/usr/bin/env python3
"""
jaeger_stock_analyzer.py  —  个股结构化技术分析模块
=================================================
纯 Python + pandas 实现，零外部依赖。
为 AI prompt 生成结构化分析报告（技术指标 + 量价 + 趋势结构）。

用法:
  from jaeger_stock_analyzer import build_analysis_report
  report = build_analysis_report('600519.SH', hub)   # hub = DataHub()
"""

import os, sys, math
import pandas as pd
import numpy as np

# ─────────────────────────────────────────────
# 1. 技术指标计算
# ─────────────────────────────────────────────

def _ema(series: pd.Series, span: int) -> pd.Series:
    """指数移动平均"""
    return series.ewm(span=span, adjust=False).mean()


def calc_macd(df: pd.DataFrame, fast=12, slow=26, signal=9) -> dict:
    """MACD指标：DIF / DEA / 柱线 / 金叉死叉状态"""
    close = df['close'].astype(float)
    ema_fast = _ema(close, fast)
    ema_slow = _ema(close, slow)
    dif = ema_fast - ema_slow
    dea = _ema(dif, signal)
    hist = 2 * (dif - dea)

    cur_dif  = round(dif.iloc[-1], 3)
    cur_dea  = round(dea.iloc[-1], 3)
    cur_hist = round(hist.iloc[-1], 3)

    # 金叉/死叉判断（近3日交叉）
    cross = 'neutral'
    if len(dif) >= 3:
        for i in range(-3, -1):
            prev_diff = dif.iloc[i] - dea.iloc[i]
            curr_diff = dif.iloc[i+1] - dea.iloc[i+1]
            if prev_diff <= 0 and curr_diff > 0:
                cross = 'golden_cross'
            elif prev_diff >= 0 and curr_diff < 0:
                cross = 'death_cross'

    # 柱线趋势
    hist_trend = 'flat'
    if len(hist) >= 3:
        recent = hist.iloc[-3:].values
        if recent[-1] > recent[-2] > recent[-3]:
            hist_trend = 'expanding'
        elif recent[-1] < recent[-2] < recent[-3]:
            hist_trend = 'shrinking'

    return {
        'dif': cur_dif, 'dea': cur_dea, 'hist': cur_hist,
        'cross': cross,           # golden_cross / death_cross / neutral
        'hist_trend': hist_trend,  # expanding / shrinking / flat
        'trend': '多头' if cur_dif > 0 else '空头'
    }


def calc_kdj(df: pd.DataFrame, n=9, m1=3, m2=3) -> dict:
    """KDJ随机指标"""
    high  = df['high'].astype(float)
    low   = df['low'].astype(float)
    close = df['close'].astype(float)

    low_n  = low.rolling(n, min_periods=1).min()
    high_n = high.rolling(n, min_periods=1).max()
    rsv = (close - low_n) / (high_n - low_n + 1e-10) * 100

    k = rsv.ewm(com=m1 - 1, adjust=False).mean()
    d = k.ewm(com=m2 - 1, adjust=False).mean()
    j = 3 * k - 2 * d

    cur_k = round(k.iloc[-1], 1)
    cur_d = round(d.iloc[-1], 1)
    cur_j = round(j.iloc[-1], 1)

    status = '中性'
    if cur_k > 80 and cur_d > 80:
        status = '超买'
    elif cur_k < 20 and cur_d < 20:
        status = '超卖'
    elif cur_k > 50:
        status = '偏强'
    elif cur_k < 50:
        status = '偏弱'

    return {'k': cur_k, 'd': cur_d, 'j': cur_j, 'status': status}


def calc_rsi(df: pd.DataFrame, periods=(6, 12)) -> dict:
    """RSI相对强弱指标"""
    close = df['close'].astype(float)
    delta = close.diff()
    result = {}
    for p in periods:
        gain = delta.clip(lower=0).rolling(p, min_periods=1).mean()
        loss = (-delta.clip(upper=0)).rolling(p, min_periods=1).mean()
        rs   = gain / (loss + 1e-10)
        rsi  = 100 - 100 / (1 + rs)
        result[f'rsi{p}'] = round(rsi.iloc[-1], 1)

    # 综合状态
    r6 = result.get('rsi6', 50)
    if r6 > 80:
        result['status'] = '超买'
    elif r6 > 60:
        result['status'] = '偏强'
    elif r6 < 20:
        result['status'] = '超卖'
    elif r6 < 40:
        result['status'] = '偏弱'
    else:
        result['status'] = '中性'
    return result


def calc_bollinger(df: pd.DataFrame, window=20, num_std=2) -> dict:
    """布林带"""
    close = df['close'].astype(float)
    mid   = close.rolling(window, min_periods=1).mean()
    std   = close.rolling(window, min_periods=1).std()

    upper = mid + num_std * std
    lower = mid - num_std * std

    cur_price = close.iloc[-1]
    cur_upper = round(upper.iloc[-1], 2)
    cur_mid   = round(mid.iloc[-1], 2)
    cur_lower = round(lower.iloc[-1], 2)

    # 当前价格在布林带中的位置 (0=下轨, 100=上轨)
    band_width = cur_upper - cur_lower
    position   = round((cur_price - cur_lower) / (band_width + 1e-10) * 100, 1)
    bw_pct     = round(band_width / (cur_mid + 1e-10) * 100, 1)

    return {
        'upper': cur_upper, 'mid': cur_mid, 'lower': cur_lower,
        'position': position,   # 0-100, 50=中轨
        'bandwidth': bw_pct,    # 带宽百分比
    }


def calc_technical_indicators(df: pd.DataFrame) -> dict:
    """汇总所有技术指标"""
    if df is None or df.empty or len(df) < 10:
        return {}
    return {
        'macd': calc_macd(df),
        'kdj':  calc_kdj(df),
        'rsi':  calc_rsi(df),
        'boll': calc_bollinger(df),
    }


# ─────────────────────────────────────────────
# 2. 量价关系
# ─────────────────────────────────────────────

def calc_volume_profile(df: pd.DataFrame) -> dict:
    """量价分析"""
    if df is None or df.empty or len(df) < 5:
        return {}

    vol   = df['vol'].astype(float)
    close = df['close'].astype(float)

    avg5  = round(vol.iloc[-5:].mean(), 1)
    avg10 = round(vol.iloc[-10:].mean(), 1) if len(vol) >= 10 else avg5
    avg20 = round(vol.iloc[-20:].mean(), 1) if len(vol) >= 20 else avg10

    # 当日量比
    today_vol = vol.iloc[-1]
    vol_ratio = round(today_vol / (avg20 + 1e-10), 2)

    # 量能趋势
    vol_trend = '平稳'
    if avg5 > avg20 * 1.3:
        vol_trend = '持续放量'
    elif avg5 > avg20 * 1.1:
        vol_trend = '温和放量'
    elif avg5 < avg20 * 0.7:
        vol_trend = '显著缩量'
    elif avg5 < avg20 * 0.9:
        vol_trend = '温和缩量'

    # 量价关系（近5日）
    price_chg = close.iloc[-1] - close.iloc[-5] if len(close) >= 5 else 0
    vol_chg   = avg5 - avg20

    vp_status = '量价平衡'
    if price_chg > 0 and vol_chg > 0:
        vp_status = '价涨量增(健康)'
    elif price_chg > 0 and vol_chg < 0:
        vp_status = '价涨量缩(背离⚠)'
    elif price_chg < 0 and vol_chg > 0:
        vp_status = '价跌量增(抛压)'
    elif price_chg < 0 and vol_chg < 0:
        vp_status = '价跌量缩(惜售)'

    return {
        'avg5': avg5, 'avg10': avg10, 'avg20': avg20,
        'vol_ratio': vol_ratio,
        'vol_trend': vol_trend,
        'vp_status': vp_status,
    }


# ─────────────────────────────────────────────
# 3. 支撑位 / 压力位
# ─────────────────────────────────────────────

def calc_support_resistance(df: pd.DataFrame) -> dict:
    """计算关键支撑位和压力位"""
    if df is None or df.empty or len(df) < 20:
        return {}

    close = df['close'].astype(float)
    high  = df['high'].astype(float)
    low   = df['low'].astype(float)
    cur   = close.iloc[-1]

    # 均线作为动态支撑/压力
    ma5  = round(close.iloc[-5:].mean(), 2) if len(close) >= 5 else cur
    ma10 = round(close.iloc[-10:].mean(), 2) if len(close) >= 10 else cur
    ma20 = round(close.iloc[-20:].mean(), 2) if len(close) >= 20 else cur
    ma60 = round(close.iloc[-60:].mean(), 2) if len(close) >= 60 else ma20

    # 近20日最高/最低
    recent_high = round(high.iloc[-20:].max(), 2)
    recent_low  = round(low.iloc[-20:].min(), 2)

    # 近60日最高（如果有）
    period_high = round(high.iloc[-60:].max(), 2) if len(high) >= 60 else recent_high

    # 筛选支撑位（低于当前价的关键位）
    supports = []
    for level, label in [(ma5, 'MA5'), (ma10, 'MA10'), (ma20, 'MA20'),
                         (ma60, 'MA60'), (recent_low, '近20日低')]:
        if level < cur * 0.99:  # 低于现价1%以上才算支撑
            supports.append({'level': level, 'type': label})
    supports.sort(key=lambda x: x['level'], reverse=True)

    # 筛选压力位
    resistances = []
    for level, label in [(ma5, 'MA5'), (ma10, 'MA10'), (ma20, 'MA20'),
                         (ma60, 'MA60'), (recent_high, '近20日高'),
                         (period_high, '近60日高')]:
        if level > cur * 1.01:
            resistances.append({'level': level, 'type': label})
    resistances.sort(key=lambda x: x['level'])

    return {
        'supports': supports[:3],
        'resistances': resistances[:3],
        'ma5': ma5, 'ma10': ma10, 'ma20': ma20, 'ma60': ma60,
        'recent_high': recent_high, 'recent_low': recent_low,
    }


# ─────────────────────────────────────────────
# 4. 趋势结构
# ─────────────────────────────────────────────

def calc_trend_structure(df: pd.DataFrame) -> dict:
    """分析趋势结构"""
    if df is None or df.empty or len(df) < 20:
        return {}

    close = df['close'].astype(float)
    high  = df['high'].astype(float)
    low   = df['low'].astype(float)

    # ── 均线排列 ──
    ma5  = close.iloc[-5:].mean()
    ma10 = close.iloc[-10:].mean() if len(close) >= 10 else ma5
    ma20 = close.iloc[-20:].mean() if len(close) >= 20 else ma10
    ma60 = close.iloc[-60:].mean() if len(close) >= 60 else ma20

    if ma5 > ma10 > ma20:
        ma_align = '多头排列'
    elif ma5 < ma10 < ma20:
        ma_align = '空头排列'
    else:
        ma_align = '均线缠绕'

    # ── 高低点序列（每5日取一个极值）──
    window = 5
    n = len(df)
    highs, lows = [], []
    for i in range(max(0, n - 30), n - window + 1, window):
        seg = df.iloc[i:i + window]
        highs.append(seg['high'].astype(float).max())
        lows.append(seg['low'].astype(float).min())

    high_seq = '平'
    if len(highs) >= 3:
        if highs[-1] > highs[-2] > highs[-3]:
            high_seq = '↑'
        elif highs[-1] < highs[-2] < highs[-3]:
            high_seq = '↓'

    low_seq = '平'
    if len(lows) >= 3:
        if lows[-1] > lows[-2] > lows[-3]:
            low_seq = '↑'
        elif lows[-1] < lows[-2] < lows[-3]:
            low_seq = '↓'

    # ── 综合趋势判定 ──
    if high_seq == '↑' and low_seq == '↑':
        trend = '上升趋势'
    elif high_seq == '↓' and low_seq == '↓':
        trend = '下降趋势'
    else:
        trend = '震荡整理'

    # ── MA20斜率（10日角度）──
    if len(close) >= 30:
        ma20_now  = close.iloc[-20:].mean()
        ma20_10d  = close.iloc[-30:-10].mean()
        slope = round((ma20_now - ma20_10d) / (ma20_10d + 1e-10) * 100, 2)
    else:
        slope = 0.0

    return {
        'trend': trend,
        'high_seq': high_seq,
        'low_seq': low_seq,
        'ma_align': ma_align,
        'ma20_slope': slope,
    }


# ─────────────────────────────────────────────
# 5. 主入口：生成结构化报告
# ─────────────────────────────────────────────

def build_analysis_report(ts_code: str, hub, days: int = 65) -> dict:
    """
    为指定股票生成完整的结构化分析报告。
    
    参数:
      ts_code: 股票代码 (如 '600519.SH')
      hub:     DataHub 实例
      days:    历史天数
    
    返回:
      dict 包含 technical / volume / support_resistance / trend
    """
    df = hub.get_stock_daily(ts_code, days)
    if df is None or df.empty:
        return {'error': f'{ts_code} 无历史数据'}

    return {
        'ts_code':   ts_code,
        'data_days': len(df),
        'technical': calc_technical_indicators(df),
        'volume':    calc_volume_profile(df),
        'sr':        calc_support_resistance(df),
        'trend':     calc_trend_structure(df),
    }


def format_report_text(report: dict) -> str:
    """将结构化报告格式化为 prompt 注入的文本块"""
    if not report or 'error' in report:
        return ''

    lines = []

    # 技术指标
    t = report.get('technical', {})
    if t:
        macd = t.get('macd', {})
        kdj  = t.get('kdj', {})
        rsi  = t.get('rsi', {})
        boll = t.get('boll', {})

        cross_map = {'golden_cross': '🔺金叉', 'death_cross': '🔻死叉', 'neutral': '-'}
        cross_str = cross_map.get(macd.get('cross', ''), '-')

        lines.append('【技术指标】')
        lines.append(f"  MACD: DIF={macd.get('dif','-')} DEA={macd.get('dea','-')} "
                     f"柱={macd.get('hist','-')}({macd.get('hist_trend','-')}) "
                     f"{cross_str} | {macd.get('trend','-')}")
        lines.append(f"  KDJ: K={kdj.get('k','-')} D={kdj.get('d','-')} J={kdj.get('j','-')} "
                     f"| {kdj.get('status','-')}")
        lines.append(f"  RSI: RSI6={rsi.get('rsi6','-')} RSI12={rsi.get('rsi12','-')} "
                     f"| {rsi.get('status','-')}")
        lines.append(f"  布林: 位置{boll.get('position','-')}% 带宽{boll.get('bandwidth','-')}%")

    # 量价
    v = report.get('volume', {})
    if v:
        lines.append('【量价关系】')
        lines.append(f"  5日均量:{v.get('avg5','-')} 20日均量:{v.get('avg20','-')} "
                     f"| {v.get('vol_trend','-')}")
        lines.append(f"  量价: {v.get('vp_status','-')}")

    # 趋势
    tr = report.get('trend', {})
    if tr:
        lines.append('【趋势结构】')
        lines.append(f"  高点:{tr.get('high_seq','-')} 低点:{tr.get('low_seq','-')} "
                     f"| {tr.get('trend','-')}")
        lines.append(f"  均线:{tr.get('ma_align','-')} | MA20斜率:{tr.get('ma20_slope','-')}%")

    # 支撑/压力
    sr = report.get('sr', {})
    if sr:
        sups = sr.get('supports', [])
        ress = sr.get('resistances', [])
        sup_str = ' '.join(f"{s['level']}({s['type']})" for s in sups[:2]) or '无'
        res_str = ' '.join(f"{r['level']}({r['type']})" for r in ress[:2]) or '无'
        lines.append(f"  支撑:{sup_str} | 压力:{res_str}")

    return '\n'.join(lines)


def batch_analysis_reports(ts_codes: list, hub, days: int = 65) -> dict:
    """批量生成分析报告（利用 DataHub 的批量接口）"""
    history = hub.get_history_batch(ts_codes, days)
    reports = {}
    for code in ts_codes:
        df = history.get(code)
        if df is not None and not df.empty:
            report = {
                'ts_code':   code,
                'data_days': len(df),
                'technical': calc_technical_indicators(df),
                'volume':    calc_volume_profile(df),
                'sr':        calc_support_resistance(df),
                'trend':     calc_trend_structure(df),
            }
            reports[code] = report
    return reports


# ─────────────────────────────────────────────
# CLI 入口（测试用）
# ─────────────────────────────────────────────

if __name__ == '__main__':
    import json
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from jaeger_data_hub import DataHub

    code = sys.argv[1] if len(sys.argv) > 1 else '600519.SH'
    if '.' not in code:
        suffix = '.SZ' if code.startswith(('0', '3')) else '.SH'
        code = code + suffix

    hub = DataHub()
    report = build_analysis_report(code, hub)

    print('=' * 55)
    print(f'  结构化分析报告: {code}')
    print('=' * 55)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print()
    print(format_report_text(report))
