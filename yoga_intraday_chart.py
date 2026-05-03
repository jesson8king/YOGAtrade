#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 yoga_intraday_chart.py — 盘中 K 线图生成器 (V24)
============================================================
职责：
  生成 5 分钟 K 线图 (PNG)，供 Gemini Vision 分析。

数据源：
  优先: relay_get_kline_minute → 5min OHLCV
  降级: price_cache 10s帧聚合（如 relay 不可用）

输出：
  {BASE_PATH}/track/charts/{code}_{date}_{time}.png
============================================================
"""

import os
import sys
import json
import time
import datetime
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format='%(asctime)s [Chart] %(message)s', datefmt='%H:%M:%S')
logger = logging.getLogger("yoga.chart")

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/root/jaeger_base')
if os.path.exists('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'):
    BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'

sys.path.insert(0, BASE_PATH)

CHART_DIR = os.path.join(BASE_PATH, 'track', 'charts')
Path(CHART_DIR).mkdir(parents=True, exist_ok=True)


def _get_relay_kline(code: str) -> list:
    """从 Relay 获取 5 分钟 K 线"""
    try:
        from jaeger_core import relay_get_kline_minute
        data = relay_get_kline_minute(codes=[code], klt=5, lmt=48)
        if data and code in data:
            bars = data[code]
            # 标准化字段名
            result = []
            for b in bars:
                result.append({
                    'time': b.get('time', '').split(' ')[-1][:5] if b.get('time') else '',
                    'open': float(b.get('open', 0)),
                    'high': float(b.get('high', 0)),
                    'low': float(b.get('low', 0)),
                    'close': float(b.get('close', 0)),
                    'volume': float(b.get('volume', 0)),
                })
            return result
    except Exception as e:
        logger.warning(f"Relay K线获取失败: {e}")
    return []


def _get_cache_kline(code: str) -> list:
    """从 price_cache 10s帧合成 5min K 线（降级方案）"""
    cache_file = os.path.join(BASE_PATH, 'price_cache', f'{code}.json')
    if not os.path.exists(cache_file):
        return []
    try:
        with open(cache_file, 'r') as f:
            frames = json.load(f)
        if not frames:
            return []

        # 按5分钟窗口聚合
        bars = []
        window = []
        for frame in frames:
            ts = frame.get('ts', 0)
            price = frame.get('price', 0)
            if not price:
                continue
            window.append({'ts': ts, 'price': price, 'vol': frame.get('vol', 0)})
            if len(window) >= 30:  # 30 × 10s = 5min
                prices = [w['price'] for w in window]
                bars.append({
                    'time': datetime.datetime.fromtimestamp(window[0]['ts']).strftime('%H:%M'),
                    'open': prices[0],
                    'high': max(prices),
                    'low': min(prices),
                    'close': prices[-1],
                    'volume': sum(w['vol'] for w in window),
                })
                window = []
        return bars
    except Exception as e:
        logger.warning(f"Cache K线合成失败: {e}")
    return []


def generate_kline_chart(code: str, bars: list, anchors: dict = None,
                          save_path: str = None) -> str:
    """
    生成 5 分钟 K 线图（Matplotlib）。

    Args:
        code: 6位股票代码
        bars: [{'time': 'HH:MM', 'open': x, 'high': x, 'low': x, 'close': x, 'volume': x}]
        anchors: 可选的锚点数据 {'support_zone': [lo, hi], 'stop_loss': x, ...}
        save_path: 自定义保存路径

    Returns:
        图片文件路径
    """
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        from matplotlib.patches import FancyBboxPatch
    except ImportError:
        logger.error("matplotlib 未安装，无法生成图表")
        return ""

    if not bars or len(bars) < 3:
        logger.warning(f"{code}: K线数据不足 ({len(bars)} bars)")
        return ""

    # 设置中文字体
    plt.rcParams['font.sans-serif'] = ['PingFang SC', 'Heiti TC', 'SimHei', 'sans-serif']
    plt.rcParams['axes.unicode_minus'] = False

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7),
                                     gridspec_kw={'height_ratios': [3, 1]},
                                     sharex=True)
    fig.patch.set_facecolor('#1a1a2e')
    ax1.set_facecolor('#16213e')
    ax2.set_facecolor('#16213e')

    x = range(len(bars))
    opens = [b['open'] for b in bars]
    highs = [b['high'] for b in bars]
    lows = [b['low'] for b in bars]
    closes = [b['close'] for b in bars]
    volumes = [b.get('volume', 0) for b in bars]
    times = [b['time'] for b in bars]

    # ── K线柱体 ──
    for i in range(len(bars)):
        color = '#ef4444' if closes[i] >= opens[i] else '#22c55e'  # 红涨绿跌
        # 影线
        ax1.plot([i, i], [lows[i], highs[i]], color=color, linewidth=0.8)
        # 柱体
        body_lo = min(opens[i], closes[i])
        body_hi = max(opens[i], closes[i])
        body_h = max(body_hi - body_lo, (highs[i] - lows[i]) * 0.01)
        ax1.bar(i, body_h, bottom=body_lo, width=0.6, color=color, edgecolor=color)

    # ── 均线 ──
    if len(closes) >= 5:
        ma5 = [sum(closes[max(0, i-4):i+1]) / min(5, i+1) for i in range(len(closes))]
        ax1.plot(x, ma5, color='#fbbf24', linewidth=1, alpha=0.8, label='MA5')
    if len(closes) >= 10:
        ma10 = [sum(closes[max(0, i-9):i+1]) / min(10, i+1) for i in range(len(closes))]
        ax1.plot(x, ma10, color='#818cf8', linewidth=1, alpha=0.8, label='MA10')

    # ── 锚点标注 ──
    if anchors:
        price_range = max(highs) - min(lows)
        if anchors.get('stop_loss'):
            sl = anchors['stop_loss']
            ax1.axhline(y=sl, color='#ef4444', linestyle='--', linewidth=1.5, alpha=0.7)
            ax1.text(len(bars)-1, sl, f' 止损 {sl}', color='#ef4444',
                    fontsize=8, va='bottom', fontweight='bold')
        if anchors.get('support_zone') and len(anchors['support_zone']) == 2:
            lo, hi = anchors['support_zone']
            ax1.axhspan(lo, hi, alpha=0.15, color='#22c55e')
            ax1.text(0, lo, f' 支撑区 {lo}-{hi}', color='#22c55e',
                    fontsize=8, va='top', fontweight='bold')
        if anchors.get('target_1'):
            t1 = anchors['target_1']
            ax1.axhline(y=t1, color='#fbbf24', linestyle=':', linewidth=1, alpha=0.5)
            ax1.text(len(bars)-1, t1, f' TP1 {t1}', color='#fbbf24',
                    fontsize=8, va='bottom')
        if anchors.get('key_level'):
            kl = anchors['key_level']
            ax1.axhline(y=kl, color='#60a5fa', linestyle='-.', linewidth=1, alpha=0.5)
            ax1.text(len(bars)-1, kl, f' 关键位 {kl}', color='#60a5fa',
                    fontsize=8, va='bottom')

    # ── 成交量 ──
    vol_colors = ['#ef4444' if closes[i] >= opens[i] else '#22c55e' for i in range(len(bars))]
    ax2.bar(x, volumes, color=vol_colors, alpha=0.6, width=0.6)

    # ── 样式 ──
    ax1.set_title(f'{code} · 5min K线 · {datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}',
                  color='white', fontsize=14, fontweight='bold', pad=10)
    ax1.legend(loc='upper left', fontsize=8, facecolor='#1a1a2e', edgecolor='#333',
              labelcolor='white')
    ax1.grid(True, alpha=0.15, color='#555')
    ax2.grid(True, alpha=0.15, color='#555')

    for ax in [ax1, ax2]:
        ax.tick_params(colors='#aaa')
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['bottom'].set_color('#555')
        ax.spines['left'].set_color('#555')

    # X轴标签
    step = max(1, len(times) // 10)
    ax2.set_xticks([i for i in range(0, len(times), step)])
    ax2.set_xticklabels([times[i] for i in range(0, len(times), step)],
                        rotation=45, fontsize=8, color='#aaa')
    ax2.set_ylabel('成交量', color='#aaa', fontsize=9)

    plt.tight_layout()

    # ── 保存 ──
    if not save_path:
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        save_path = os.path.join(CHART_DIR, f'{code}_{ts}.png')
    plt.savefig(save_path, dpi=150, bbox_inches='tight',
                facecolor=fig.get_facecolor(), edgecolor='none')
    plt.close(fig)
    logger.info(f"📊 图表已保存: {save_path}")
    return save_path


def generate_chart_for_code(code: str, anchors: dict = None) -> str:
    """
    为指定股票生成 K 线图的完整流程。

    Args:
        code: 6位股票代码
        anchors: 可选的威科夫锚点

    Returns:
        图片路径，失败返回空字符串
    """
    # 优先 Relay
    bars = _get_relay_kline(code)
    source = "Relay"

    # 降级 Cache
    if not bars:
        bars = _get_cache_kline(code)
        source = "Cache"

    if not bars:
        logger.warning(f"{code}: 无可用 K 线数据")
        return ""

    logger.info(f"{code}: 获取到 {len(bars)} 根 K 线 (via {source})")
    return generate_kline_chart(code, bars, anchors)


if __name__ == '__main__':
    import numpy as np

    # 模拟数据测试
    logger.info("生成模拟 K 线图...")
    np.random.seed(42)
    base_price = 18.0
    bars = []
    for i in range(48):  # 4小时 = 48根5min
        h = 9 + (i * 5) // 60
        m = (i * 5) % 60
        o = base_price + np.random.randn() * 0.1
        c = o + np.random.randn() * 0.15
        hi = max(o, c) + abs(np.random.randn() * 0.05)
        lo = min(o, c) - abs(np.random.randn() * 0.05)
        bars.append({
            'time': f'{h:02d}:{m:02d}',
            'open': round(o, 2), 'high': round(hi, 2),
            'low': round(lo, 2), 'close': round(c, 2),
            'volume': int(np.random.randint(5000, 50000)),
        })
        base_price = c

    test_anchors = {
        'support_zone': [17.80, 18.25],
        'stop_loss': 17.40,
        'target_1': 21.60,
        'key_level': 19.50,
    }
    path = generate_kline_chart('300265', bars, test_anchors)
    print(f"\n✅ 测试图表: {path}")
