#!/usr/bin/env python3
"""
yoga_kline_renderer.py — V18.0 K线图生成器

功能:
  1. 从 Tushare 拉取个股日K线数据
  2. 用 mplfinance 渲染专业K线图（含均线、量柱、标注）
  3. 保存为 PNG 供 Hermes 视觉复盘 / 企微推送

使用:
  python3 yoga_kline_renderer.py 002467.SZ         # 单只
  python3 yoga_kline_renderer.py --top10            # Top10 全部
  python3 yoga_kline_renderer.py --positions        # 持仓全部
"""

import os, sys, json
from datetime import datetime, timedelta

# 中文字体支持
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.sans-serif"] = ["PingFang SC", "Heiti SC", "STHeiti", "Arial Unicode MS", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
CHART_DIR = os.path.join(BASE_PATH, "charts")
sys.path.insert(0, BASE_PATH)

os.makedirs(CHART_DIR, exist_ok=True)


def get_tushare_pro():
    """获取 Tushare Pro 接口"""
    import tushare as ts
    try:
        from jaeger_core import load_config_dict
        cfg = load_config_dict()
    except Exception:
        cfg_path = os.path.join(BASE_PATH, "config.json")
        with open(cfg_path) as f:
            cfg = json.load(f)
    return ts.pro_api(cfg["tushare_token"])


def fetch_kline_data(ts_code: str, days: int = 60) -> "pd.DataFrame":
    """从 Tushare 拉取日K线数据"""
    import pandas as pd
    pro = get_tushare_pro()
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days * 2)).strftime("%Y%m%d")  # 多拉一些补假期

    df = None
    # 指数代码用 index_daily，股票用 daily
    if ts_code.endswith('.SH') and ts_code[:3] in ('000', '880', '899'):
        # 上证系列指数
        df = pro.index_daily(ts_code=ts_code, start_date=start, end_date=end)
    elif ts_code.endswith('.SZ') and ts_code[:3] in ('399',):
        # 深证系列指数
        df = pro.index_daily(ts_code=ts_code, start_date=start, end_date=end)
    else:
        df = pro.daily(ts_code=ts_code, start_date=start, end_date=end)

    if df is None or df.empty:
        print(f"  ⚠️ {ts_code} 无K线数据")
        return pd.DataFrame()

    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df.set_index("trade_date", inplace=True)
    df.sort_index(inplace=True)

    # mplfinance 需要 OHLCV 列名
    df.rename(columns={
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "vol": "Volume",
    }, inplace=True)
    df["Volume"] = df["Volume"] * 100  # Tushare 单位是手，转为股

    return df.tail(days)


def render_kline(ts_code: str, name: str = "", days: int = 60,
                 marks: list = None, save: bool = True) -> str:
    """
    渲染 K 线图

    Args:
        ts_code: 股票代码
        name: 股票名称
        days: 显示天数
        marks: 标注列表 [{"date": "2026-04-15", "text": "买入", "color": "green"}]
        save: 是否保存文件

    Returns:
        保存路径
    """
    import mplfinance as mpf
    import pandas as pd

    df = fetch_kline_data(ts_code, days)
    if df.empty:
        return ""

    # 计算均线
    df["MA5"] = df["Close"].rolling(5).mean()
    df["MA10"] = df["Close"].rolling(10).mean()
    df["MA20"] = df["Close"].rolling(20).mean()

    # 自定义样式（深色主题）
    mc = mpf.make_marketcolors(
        up="red", down="green",  # A股红涨绿跌
        edge="inherit",
        wick="inherit",
        volume={"up": "red", "down": "green"},
    )
    style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        marketcolors=mc,
        figcolor="#1a1a2e",
        facecolor="#1a1a2e",
        gridcolor="#2a2a3e",
        gridstyle="--",
        gridaxis="both",
        y_on_right=True,
    )

    # 均线叠加
    ap = [
        mpf.make_addplot(df["MA5"], color="#FFD700", width=0.8),
        mpf.make_addplot(df["MA10"], color="#00BFFF", width=0.8),
        mpf.make_addplot(df["MA20"], color="#FF69B4", width=0.8),
    ]

    # 标题
    title_name = name or ts_code
    today = datetime.now().strftime("%Y-%m-%d")
    title = f"{title_name} ({ts_code}) | {days}日K线 | {today}"

    # 最近收盘信息
    last = df.iloc[-1]
    pct = ((last["Close"] - df.iloc[-2]["Close"]) / df.iloc[-2]["Close"] * 100) if len(df) > 1 else 0
    subtitle = f"最新: {last['Close']:.2f}  涨跌: {pct:+.2f}%  | MA5={df['MA5'].iloc[-1]:.2f} MA10={df['MA10'].iloc[-1]:.2f} MA20={df['MA20'].iloc[-1]:.2f}"

    # 保存路径
    filename = f"kline_{ts_code}_{today}.png"
    filepath = os.path.join(CHART_DIR, filename)

    fig, axes = mpf.plot(
        df,
        type="candle",
        style=style,
        title=f"\n{title}\n{subtitle}",
        ylabel="价格",
        ylabel_lower="成交量",
        volume=True,
        addplot=ap,
        figsize=(14, 8),
        returnfig=True,
        tight_layout=True,
    )

    if save:
        fig.savefig(filepath, dpi=150, bbox_inches="tight",
                    facecolor="#1a1a2e", edgecolor="none")
        import matplotlib.pyplot as plt
        plt.close(fig)
        print(f"  📊 K线图已保存: {filepath}")
        return filepath

    return ""


def render_top10():
    """为 Top10 候选股生成 K 线图"""
    state_path = os.path.join(TRACK_PATH, "yoga_state.json")
    if not os.path.exists(state_path):
        print("⚠️ yoga_state.json 不存在")
        return []

    with open(state_path) as f:
        state = json.load(f)

    paths = []
    for s in state.get("top10", [])[:10]:
        ts_code = s.get("ts_code", "")
        name = s.get("name", "?")
        if ts_code:
            path = render_kline(ts_code, name)
            if path:
                paths.append(path)

    print(f"✅ Top10 K线图生成完成: {len(paths)}张")
    return paths


def render_positions():
    """为持仓股生成 K 线图"""
    pos_path = os.path.join(TRACK_PATH, "positions.json")
    if not os.path.exists(pos_path):
        print("⚠️ positions.json 不存在")
        return []

    with open(pos_path) as f:
        pos = json.load(f)

    paths = []
    for p in pos.get("positions", []):
        ts_code = p.get("ts_code", "")
        name = p.get("name", "?")
        if ts_code:
            path = render_kline(ts_code, name)
            if path:
                paths.append(path)

    print(f"✅ 持仓 K线图生成完成: {len(paths)}张")
    return paths


def render_batch(codes: list):
    """批量生成 K 线图"""
    from concurrent.futures import ThreadPoolExecutor
    results = []

    def _render(ts_code):
        return render_kline(ts_code)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_render, c): c for c in codes}
        for future in futures:
            try:
                path = future.result()
                if path:
                    results.append(path)
            except Exception as e:
                print(f"  ❌ K线渲染失败: {e}")

    return results


# ══════════════════════════════════════════════════════════════
# V20: 盘中 5 分钟 K 线实时渲染（东方财富数据源）
# ══════════════════════════════════════════════════════════════

def _fetch_intraday_kline(ts_code: str, klt: int = 5, lmt: int = 240) -> list:
    """从 relay_server 拉取盘中 5 分钟 K 线"""
    import requests

    cfg_path = os.path.join(BASE_PATH, "config.json")
    with open(cfg_path) as f:
        cfg = json.load(f)
    relay_url = cfg.get("relay_url", "http://127.0.0.1:5088")
    api_secret = cfg.get("api_secret", cfg.get("relay_secret", ""))

    # ts_code → 6位纯数字
    code = ts_code.split(".")[0] if "." in ts_code else ts_code

    try:
        resp = requests.post(
            f"{relay_url}/api/kline/minute",
            json={"codes": [code], "klt": klt, "lmt": lmt},
            headers={"X-Auth-Token": api_secret},
            timeout=15
        )
        if resp.status_code == 200:
            data = resp.json().get("data", {})
            return data.get(code, [])
    except Exception as e:
        print(f"  ⚠️ 拉取盘中K线失败: {e}")
    return []


def render_intraday(ts_code: str, name: str = "", klt: int = 5,
                    lmt: int = 240) -> str:
    """
    渲染盘中 5 分钟 K 线图（含 MACD 指标）

    Args:
        ts_code: 股票代码 (如 300265.SZ)
        name: 股票名称
        klt: K线类型 (5=5分钟, 15=15分钟, 30=30分钟)
        lmt: 最大条数

    Returns:
        保存路径，失败返回空字符串
    """
    import mplfinance as mpf
    import pandas as pd
    import numpy as np

    bars = _fetch_intraday_kline(ts_code, klt=klt, lmt=lmt)
    if not bars or len(bars) < 10:
        print(f"  ⚠️ {ts_code} 盘中K线不足 (仅{len(bars)}根)")
        return ""

    # 转 DataFrame
    df = pd.DataFrame(bars)
    df["time"] = pd.to_datetime(df["time"])
    df.set_index("time", inplace=True)
    df.rename(columns={
        "open": "Open", "high": "High", "low": "Low",
        "close": "Close", "volume": "Volume"
    }, inplace=True)
    df["Volume"] = df["Volume"] * 100  # 手 → 股

    # 计算均线
    df["MA5"] = df["Close"].rolling(5).mean()
    df["MA10"] = df["Close"].rolling(10).mean()
    df["MA20"] = df["Close"].rolling(20).mean()

    # 计算 MACD
    ema12 = df["Close"].ewm(span=12, adjust=False).mean()
    ema26 = df["Close"].ewm(span=26, adjust=False).mean()
    df["DIF"] = ema12 - ema26
    df["DEA"] = df["DIF"].ewm(span=9, adjust=False).mean()
    df["MACD"] = (df["DIF"] - df["DEA"]) * 2

    # 样式（深色主题）
    mc = mpf.make_marketcolors(
        up="red", down="green",
        edge="inherit", wick="inherit",
        volume={"up": "red", "down": "green"},
    )
    style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        marketcolors=mc,
        figcolor="#1a1a2e",
        facecolor="#1a1a2e",
        gridcolor="#2a2a3e",
        gridstyle="--",
        gridaxis="both",
        y_on_right=True,
    )

    # 均线叠加
    ap = [
        mpf.make_addplot(df["MA5"], color="#FFD700", width=0.8),
        mpf.make_addplot(df["MA10"], color="#00BFFF", width=0.8),
        mpf.make_addplot(df["MA20"], color="#FF69B4", width=0.8),
    ]

    # MACD 柱状图 + DIF/DEA 线
    macd_colors = ["red" if v >= 0 else "green" for v in df["MACD"].fillna(0)]
    ap.extend([
        mpf.make_addplot(df["DIF"], panel=2, color="#FFD700", width=0.8, ylabel="MACD"),
        mpf.make_addplot(df["DEA"], panel=2, color="#00BFFF", width=0.8),
        mpf.make_addplot(df["MACD"], panel=2, type="bar", color=macd_colors, width=0.6),
    ])

    # 标题
    title_name = name or ts_code
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M")
    last = df.iloc[-1]
    pct = ((last["Close"] - df.iloc[0]["Open"]) / df.iloc[0]["Open"] * 100)
    title = f"{title_name} ({ts_code}) | {klt}分钟K线 | {today} {time_str}"
    subtitle = f"最新: {last['Close']:.2f}  涨跌: {pct:+.2f}%  | MA5={df['MA5'].iloc[-1]:.2f} MA10={df['MA10'].iloc[-1]:.2f}"

    # 保存路径
    filename = f"intraday_{ts_code}_{today}.png"
    filepath = os.path.join(CHART_DIR, filename)

    fig, axes = mpf.plot(
        df, type="candle", style=style,
        title=f"\n{title}\n{subtitle}",
        ylabel="价格", ylabel_lower="成交量",
        volume=True, addplot=ap,
        figsize=(16, 10), returnfig=True,
        tight_layout=True,
        panel_ratios=(4, 1, 1.5),  # K线:量:MACD
    )

    fig.savefig(filepath, dpi=150, bbox_inches="tight",
                facecolor="#1a1a2e", edgecolor="none")
    plt.close(fig)
    print(f"  📊 盘中K线图已保存: {filepath}")
    return filepath


def render_intraday_positions(klt: int = 5) -> list:
    """为所有持仓生成盘中 K 线图"""
    pos_path = os.path.join(BASE_PATH, "positions.json")
    if not os.path.exists(pos_path):
        print("⚠️ positions.json 不存在")
        return []

    with open(pos_path) as f:
        pos = json.load(f)

    paths = []
    for p in pos.get("positions", []):
        ts_code = p.get("ts_code", "")
        name = p.get("name", "?")
        if ts_code:
            path = render_intraday(ts_code, name, klt=klt)
            if path:
                paths.append(path)

    print(f"✅ 盘中K线图生成完成: {len(paths)}张")
    return paths


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法:")
        print("  python3 yoga_kline_renderer.py 002467.SZ           # 日K线")
        print("  python3 yoga_kline_renderer.py --top10             # Top10 日K线")
        print("  python3 yoga_kline_renderer.py --positions         # 持仓日K线")
        print("  python3 yoga_kline_renderer.py --intraday 300265.SZ  # 盘中5分钟K线")
        print("  python3 yoga_kline_renderer.py --intraday-all      # 持仓盘中K线")
        sys.exit(0)

    arg = sys.argv[1]
    if arg == "--top10":
        render_top10()
    elif arg == "--positions":
        render_positions()
    elif arg == "--intraday":
        if len(sys.argv) < 3:
            print("用法: --intraday 300265.SZ")
        else:
            render_intraday(sys.argv[2])
    elif arg == "--intraday-all":
        render_intraday_positions()
    else:
        render_kline(arg)
