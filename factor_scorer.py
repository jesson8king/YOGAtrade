"""
factor_scorer.py — 14因子实时评分模块 (9基础 + 5量价结合)
基于回测验证的IC加权组合模型 (IC=0.123, IR=1.059)
与 institutional_scorer 并行工作，不替换现有评分
"""
import json
import os
import time
import logging
import numpy as np
import pandas as pd
import requests
from datetime import datetime, timedelta
from functools import lru_cache

logger = logging.getLogger("factor_scorer")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s")

# ============================================================
#  配置
# ============================================================

try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
RELAY_URL = get_config('relay_url', "http://127.0.0.1:5088")
RELAY_SECRET = get_config('relay_secret', '')
FACTOR_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "factor_backtest", "data", "selected_factors.json")

# IC加权权重（来自回测）
FACTOR_WEIGHTS = {
    "atr_pct":           {"weight": 0.179, "direction": -1},  # 低波动好
    "low_bounce":        {"weight": 0.136, "direction": -1},  # 低反弹幅度好（未涨过头）
    "turnover_rate":     {"weight": 0.133, "direction": -1},  # 低换手好
    "pb":                {"weight": 0.118, "direction": -1},  # 低PB好
    "price_volume_corr": {"weight": 0.111, "direction": -1},  # 低量价正相关好
    "ma_convergence":    {"weight": 0.110, "direction": -1},  # 均线收敛好
    "high_from_peak":    {"weight": 0.103, "direction": +1},  # 接近高点好（趋势强）
    "volume_ratio":      {"weight": 0.056, "direction": -1},  # 低量比好
    "ma5_above_ma20":    {"weight": 0.054, "direction": +1},  # 1=多头排列好
    # ── 量价结合新因子 ──
    "macd_histogram":    {"weight": 0.100, "direction": +1},  # MACD柱为正好(金叉)
    "rsi_14":            {"weight": 0.080, "direction": -1},  # RSI适中偏低好(非超买)
    "ma20_slope":        {"weight": 0.090, "direction": +1},  # MA20向上好
    "bullish_vol_signal": {"weight": 0.085, "direction": +1}, # 阳线放量好
    "retreat_attack_vol": {"weight": 0.095, "direction": -1}, # 回调缩量比低好
}


# ============================================================
#  数据获取（复用 relay_server）
# ============================================================

def _ts_api(api_name: str, params: dict, fields: str = "") -> pd.DataFrame:
    """调用 relay_server 的 tushare 代理接口"""
    payload = {"api_name": api_name, "params": params}
    if fields:
        payload["fields"] = fields
    try:
        headers = {"X-Auth-Token": RELAY_SECRET, "Content-Type": "application/json"}
        r = requests.post(f"{RELAY_URL}/api/tushare", json=payload, headers=headers, timeout=15)
        text = r.text.replace(": NaN", ": null").replace(":-NaN", ":-null")
        text = text.replace(": Infinity", ": null").replace(": -Infinity", ": null")
        data = json.loads(text)
        # relay_server 返回格式: {count: N, data: [{...}, ...]}
        if "data" in data and isinstance(data["data"], list) and len(data["data"]) > 0:
            df = pd.DataFrame(data["data"])
            return df
        # 兼容 tushare 标准格式
        if data.get("code") == 0 and data.get("data") and isinstance(data["data"], dict):
            df = pd.DataFrame(data["data"]["items"], columns=data["data"]["fields"])
            return df
    except Exception as e:
        logger.warning(f"tushare API {api_name} 失败: {e}")
    return pd.DataFrame()


def _fetch_stock_daily(ts_code: str, days: int = 80) -> pd.DataFrame:
    """获取近N日日线数据"""
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days + 40)).strftime("%Y%m%d")  # 多取，保证够
    df = _ts_api("daily", {"ts_code": ts_code, "start_date": start, "end_date": end},
                 "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount")
    if df.empty:
        return df
    df = df.sort_values("trade_date").tail(days)
    for col in ["open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _fetch_stock_basic(ts_code: str, days: int = 30) -> pd.DataFrame:
    """获取近N日基本面数据"""
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days + 10)).strftime("%Y%m%d")
    df = _ts_api("daily_basic", {"ts_code": ts_code, "start_date": start, "end_date": end},
                 "ts_code,trade_date,pe_ttm,pb,total_mv,circ_mv,turnover_rate,volume_ratio")
    if df.empty:
        return df
    df = df.sort_values("trade_date").tail(days)
    for col in ["pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate", "volume_ratio"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# ============================================================
#  因子计算（与 factor_engine.py 保持一致）
# ============================================================

def _compute_factors(daily: pd.DataFrame, basic: pd.DataFrame) -> dict:
    """
    计算9个因子的最新值
    输入: 单只股票的日线和基本面数据
    输出: {factor_name: float_value}
    """
    factors = {}

    if daily.empty or len(daily) < 20:
        return factors

    close = daily["close"].values
    high = daily["high"].values
    low = daily["low"].values
    vol = daily["vol"].values
    pre_close = daily["pre_close"].values

    # ---- atr_pct ----
    tr = np.maximum(
        high - low,
        np.maximum(np.abs(high - pre_close), np.abs(low - pre_close))
    )
    if len(tr) >= 14:
        atr14 = pd.Series(tr).rolling(14).mean().iloc[-1]
        factors["atr_pct"] = atr14 / (close[-1] + 1e-10)

    # ---- low_bounce ----
    if len(low) >= 20:
        low20_min = pd.Series(low).rolling(20, min_periods=10).min().iloc[-1]
        factors["low_bounce"] = close[-1] / (low20_min + 1e-10)

    # ---- turnover_rate ----
    if not basic.empty:
        factors["turnover_rate"] = basic["turnover_rate"].iloc[-1]

    # ---- pb ----
    if not basic.empty:
        factors["pb"] = basic["pb"].iloc[-1]

    # ---- price_volume_corr (5日) ----
    if len(close) >= 5:
        c5 = close[-5:]
        v5 = vol[-5:]
        if np.std(c5) > 0 and np.std(v5) > 0:
            corr = np.corrcoef(c5, v5)[0, 1]
            factors["price_volume_corr"] = corr if not np.isnan(corr) else 0
        else:
            factors["price_volume_corr"] = 0

    # ---- ma_convergence ----
    if len(close) >= 20:
        ma5 = pd.Series(close).rolling(5).mean().iloc[-1]
        ma10 = pd.Series(close).rolling(10).mean().iloc[-1]
        ma20 = pd.Series(close).rolling(20).mean().iloc[-1]
        ma_arr = np.array([ma5, ma10, ma20])
        factors["ma_convergence"] = np.std(ma_arr) / (np.mean(ma_arr) + 1e-10)

    # ---- high_from_peak ----
    if len(high) >= 20:
        high60 = pd.Series(high).rolling(min(60, len(high)), min_periods=20).max().iloc[-1]
        factors["high_from_peak"] = close[-1] / (high60 + 1e-10)

    # ---- volume_ratio ----
    if len(vol) >= 5:
        vol5_mean = pd.Series(vol).rolling(5).mean().iloc[-1]
        factors["volume_ratio"] = vol[-1] / (vol5_mean + 1e-10)

    # ---- ma5_above_ma20 ----
    if len(close) >= 20:
        ma5 = pd.Series(close).rolling(5).mean().iloc[-1]
        ma20 = pd.Series(close).rolling(20).mean().iloc[-1]
        factors["ma5_above_ma20"] = 1 if ma5 > ma20 else 0

    # ============================================================
    #  量价结合新因子 (Phase 1 + Phase 2)
    # ============================================================

    # ---- MACD 柱状图 ----
    if len(close) >= 35:
        _cs = pd.Series(close)
        ema12 = _cs.ewm(span=12, adjust=False).mean()
        ema26 = _cs.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        macd_hist = (dif.iloc[-1] - dea.iloc[-1]) * 2
        factors["macd_histogram"] = macd_hist

    # ---- RSI(14) ----
    if len(close) >= 15:
        delta = pd.Series(close).diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / (loss + 1e-10)
        rsi_val = (100 - 100 / (1 + rs)).iloc[-1]
        factors["rsi_14"] = rsi_val if not pd.isna(rsi_val) else 50

    # ---- MA20 斜率 (5日变化率, 向上为正) ----
    if len(close) >= 25:
        _ma20_series = pd.Series(close).rolling(20).mean()
        ma20_now = _ma20_series.iloc[-1]
        ma20_5ago = _ma20_series.iloc[-6] if len(_ma20_series) >= 6 else _ma20_series.iloc[0]
        factors["ma20_slope"] = (ma20_now - ma20_5ago) / (ma20_5ago + 1e-10)

    # ---- 阳线放量比 (阳线=1时乘以volume_ratio, 否则=-1) ----
    if len(close) >= 5 and "open" in daily.columns:
        _open_arr = daily["open"].values
        is_bullish_candle = 1 if close[-1] > _open_arr[-1] else -1
        vol5_mean = pd.Series(vol).rolling(5).mean().iloc[-1]
        _vr = vol[-1] / (vol5_mean + 1e-10)
        factors["bullish_vol_signal"] = _vr * is_bullish_candle

    # ---- 攻击-回调分段量比 (Phase 2 核心) ----
    if len(close) >= 20 and "pct_chg" in daily.columns:
        _pct = daily["pct_chg"].values[-20:]
        _vol_20 = vol[-20:]
        _attack_mask = _pct > 0
        _retreat_mask = _pct <= 0
        _attack_vol = _vol_20[_attack_mask].mean() if _attack_mask.sum() > 0 else 1
        _retreat_vol = _vol_20[_retreat_mask].mean() if _retreat_mask.sum() > 0 else 0
        # 比值越小 = 回调缩量越明显 → 好信号
        factors["retreat_attack_vol"] = _retreat_vol / (_attack_vol + 1e-10)

    return factors


# ============================================================
#  评分引擎
# ============================================================

# 全市场分位参考值（来自3个月回测数据统计，用于Z-score标准化）
_FACTOR_STATS = {
    "atr_pct":           {"mean": 0.035, "std": 0.015},
    "low_bounce":        {"mean": 1.08,  "std": 0.06},
    "turnover_rate":     {"mean": 4.5,   "std": 4.0},
    "pb":                {"mean": 3.5,   "std": 3.0},
    "price_volume_corr": {"mean": 0.0,   "std": 0.5},
    "ma_convergence":    {"mean": 0.03,  "std": 0.025},
    "high_from_peak":    {"mean": 0.85,  "std": 0.10},
    "volume_ratio":      {"mean": 1.0,   "std": 0.5},
    "ma5_above_ma20":    {"mean": 0.5,   "std": 0.5},
    # ── 量价结合新因子 ──
    "macd_histogram":    {"mean": 0.0,   "std": 0.5},
    "rsi_14":            {"mean": 50.0,  "std": 15.0},
    "ma20_slope":        {"mean": 0.0,   "std": 0.02},
    "bullish_vol_signal": {"mean": 0.0,  "std": 1.0},
    "retreat_attack_vol": {"mean": 0.7,  "std": 0.2},
}


def _factor_z_score(name: str, value: float) -> float:
    """将因子值转为Z-score"""
    stats = _FACTOR_STATS.get(name, {"mean": 0, "std": 1})
    z = (value - stats["mean"]) / (stats["std"] + 1e-10)
    return max(-3, min(3, z))  # clip到[-3, 3]


def _generate_signal(factors: dict, score: float) -> str:
    """根据因子值生成人类可读的特征描述"""
    signals = []

    atr = factors.get("atr_pct", 0)
    if atr < 0.025:
        signals.append("低波动")
    elif atr > 0.05:
        signals.append("高波动")

    tr = factors.get("turnover_rate", 0)
    if tr < 2:
        signals.append("低换手")
    elif tr > 8:
        signals.append("高换手")

    pb = factors.get("pb", 0)
    if 0 < pb < 2:
        signals.append("价值型")
    elif pb > 8:
        signals.append("高估值")

    hfp = factors.get("high_from_peak", 0)
    if hfp > 0.95:
        signals.append("近高位")
    elif hfp < 0.7:
        signals.append("深回调")

    lb = factors.get("low_bounce", 0)
    if lb > 1.15:
        signals.append("反弹过猛")
    elif lb < 1.03:
        signals.append("底部整理")

    mc = factors.get("ma_convergence", 0)
    if mc < 0.01:
        signals.append("均线粘合")
    elif mc > 0.05:
        signals.append("均线发散")

    ma_trend = factors.get("ma5_above_ma20", 0)
    if ma_trend == 1:
        signals.append("多头")
    else:
        signals.append("空头")

    # ── 量价结合新信号 ──
    macd = factors.get("macd_histogram", 0)
    if macd > 0.3:
        signals.append("MACD金叉")
    elif macd < -0.3:
        signals.append("MACD死叉")

    rsi = factors.get("rsi_14", 50)
    if rsi > 70:
        signals.append("RSI超买")
    elif rsi < 30:
        signals.append("RSI超卖")

    ma20s = factors.get("ma20_slope", 0)
    if ma20s > 0.01:
        signals.append("MA20↑")
    elif ma20s < -0.01:
        signals.append("MA20↓")

    bvs = factors.get("bullish_vol_signal", 0)
    if bvs > 1.5:
        signals.append("阳线放量启动")
    elif bvs < -1.0:
        signals.append("阴线放量承压")

    rav = factors.get("retreat_attack_vol", 1)
    if rav < 0.55:
        signals.append("缩量回调")
    elif rav > 1.0:
        signals.append("放量杀跌")

    return " | ".join(signals) if signals else "无明显特征"


def calc_factor_score(ts_code: str) -> dict:
    """
    计算单只股票的因子评分

    返回: {
        "factor_score": -100~+100,
        "factor_grade": "A/B/C/D/F",
        "factors": {name: {"value": float, "z": float, "contrib": float}},
        "signal": "特征描述"
    }
    """
    # 标准化代码格式
    code6 = str(ts_code).split(".")[0].zfill(6)
    if "." not in str(ts_code):
        ts_code = f"{code6}.SZ" if code6[0] in ("0", "3") else f"{code6}.SH"

    # 获取数据
    daily = _fetch_stock_daily(ts_code, days=70)
    basic = _fetch_stock_basic(ts_code, days=10)

    if daily.empty:
        return {
            "factor_score": 0,
            "factor_grade": "?",
            "factors": {},
            "signal": "无数据",
        }

    # 计算因子
    raw_factors = _compute_factors(daily, basic)

    # 加权评分
    total_score = 0
    total_weight = 0
    factor_details = {}

    for fname, fw in FACTOR_WEIGHTS.items():
        if fname not in raw_factors or pd.isna(raw_factors[fname]):
            continue

        value = raw_factors[fname]
        z = _factor_z_score(fname, value)
        # direction * z: direction=-1 意味着 z 为负（值低于均值）时得正分
        contrib = fw["weight"] * fw["direction"] * z
        total_score += contrib
        total_weight += fw["weight"]

        factor_details[fname] = {
            "value": round(value, 4),
            "z": round(z, 2),
            "contrib": round(contrib * 100, 1),  # 放大到百分制
        }

    # 归一化到 -100 ~ +100 (z ∈ [-3,3], 最大贡献 = 3*1 = 3)
    if total_weight > 0:
        normalized = total_score / total_weight * 33.3  # 3->100
    else:
        normalized = 0
    final_score = max(-100, min(100, round(normalized, 1)))

    # 评级
    if final_score >= 40:
        grade = "A"
    elif final_score >= 20:
        grade = "B"
    elif final_score >= 0:
        grade = "C"
    elif final_score >= -20:
        grade = "D"
    else:
        grade = "F"

    signal = _generate_signal(raw_factors, final_score)

    return {
        "factor_score": final_score,
        "factor_grade": grade,
        "factors": factor_details,
        "signal": signal,
    }


def batch_factor_score(symbols: list) -> dict:
    """
    批量因子评分
    输入: ["000001", "600519", ...]
    输出: {symbol: {factor_score, factor_grade, factors, signal}}
    """
    results = {}
    for sym in symbols:
        try:
            results[sym] = calc_factor_score(sym)
        except Exception as e:
            logger.warning(f"因子评分失败 {sym}: {e}")
            results[sym] = {"factor_score": 0, "factor_grade": "?",
                            "factors": {}, "signal": "评分异常"}
        time.sleep(0.2)  # 避免请求过快
    return results


# ============================================================
#  五理论信号 (Fibonacci/Gann/缠论/Elliott/Livermore)
#  ── 简化版定性判断，输出文本信号
# ============================================================

def five_theory_signal(ts_code: str) -> dict:
    """
    计算五理论信号，返回文本描述
    返回: {
        "fibonacci": "回调中(0.382支撑)",
        "gann_box": "3/8关键位",
        "chan_theory": "中枢上方(多头) | 无背驰",
        "elliott_wave": "均线多头发散,趋势明确",
        "livermore": "突破前高 → 做多 | 前高12.5/前低10.2",
        "summary": "3看多/1中性/1看空"
    }
    """
    code6 = str(ts_code).split(".")[0].zfill(6)
    if "." not in str(ts_code):
        ts_code = f"{code6}.SZ" if code6[0] in ("0", "3") else f"{code6}.SH"

    daily = _fetch_stock_daily(ts_code, days=70)
    if daily.empty or len(daily) < 20:
        return {k: "数据不足" for k in ["fibonacci","gann_box","chan_theory","elliott_wave","livermore","summary"]}

    close = daily["close"].values
    high = daily["high"].values
    low = daily["low"].values
    vol = daily["vol"].values
    current = close[-1]

    result = {}
    bull_count = 0
    bear_count = 0
    neutral_count = 0

    # ── 1. 斐波那契 ──
    # 找近60日波段高低点
    lookback = min(60, len(high))
    swing_high = high[-lookback:].max()
    swing_low = low[-lookback:].min()
    swing_range = swing_high - swing_low
    if swing_range > 0:
        retrace_pct = (swing_high - current) / swing_range
        fib_236 = swing_high - swing_range * 0.236
        fib_382 = swing_high - swing_range * 0.382
        fib_500 = swing_high - swing_range * 0.500
        fib_618 = swing_high - swing_range * 0.618

        if retrace_pct < 0.05:
            result["fibonacci"] = f"接近高点({swing_high:.2f})"
            bull_count += 1
        elif current > fib_236:
            result["fibonacci"] = f"浅回调(0.236上方)"
            bull_count += 1
        elif current > fib_382:
            result["fibonacci"] = f"回调中(0.382支撑{fib_382:.2f})"
            neutral_count += 1
        elif current > fib_500:
            result["fibonacci"] = f"半仓位(0.5支撑{fib_500:.2f})"
            neutral_count += 1
        elif current > fib_618:
            result["fibonacci"] = f"深回调(0.618支撑{fib_618:.2f})"
            bear_count += 1
        else:
            result["fibonacci"] = f"跌破0.618({fib_618:.2f}),趋势转弱"
            bear_count += 1
    else:
        result["fibonacci"] = "横盘无波段"
        neutral_count += 1

    # ── 2. 江恩箱体 ──
    # 用近60日高低点做8等分
    if swing_range > 0:
        gann_level = int((current - swing_low) / swing_range * 8)
        gann_level = max(0, min(8, gann_level))
        gann_price = swing_low + swing_range * gann_level / 8
        if gann_level >= 6:
            result["gann_box"] = f"{gann_level}/8关键位(顶部压力区)"
            bear_count += 1
        elif gann_level <= 2:
            result["gann_box"] = f"{gann_level}/8关键位(底部支撑区)"
            bull_count += 1
        else:
            result["gann_box"] = f"{gann_level}/8关键位"
            neutral_count += 1
    else:
        result["gann_box"] = "无明显箱体"
        neutral_count += 1

    # ── 3. 缠论 (简化版) ──
    # 中枢 = 近20日最高低点的重叠区间
    seg_len = 5
    if len(close) >= 20:
        segments = []
        for i in range(4):
            s = -(4-i)*seg_len
            e = s + seg_len if s + seg_len != 0 else None
            seg_h = high[s:e].max() if e else high[s:].max()
            seg_l = low[s:e].min() if e else low[s:].min()
            segments.append((seg_l, seg_h))

        # 中枢 = 所有段最低高点 ~ 所有段最高低点
        zs_top = min(s[1] for s in segments)
        zs_bot = max(s[0] for s in segments)

        if zs_bot < zs_top:  # 有效中枢
            zs_mid = (zs_top + zs_bot) / 2
            # MACD背驰检测 (简化: 比较前后两段的MACD柱面积)
            _cs = pd.Series(close)
            ema12 = _cs.ewm(span=12, adjust=False).mean().values
            ema26 = _cs.ewm(span=26, adjust=False).mean().values
            dif = ema12 - ema26
            macd_recent = abs(dif[-5:]).sum()
            macd_prev = abs(dif[-10:-5]).sum()
            has_diverge = macd_recent < macd_prev * 0.6  # 后段MACD衰减>40%

            pos = "上方(多头)" if current > zs_top else ("下方(空头)" if current < zs_bot else "中枢内(震荡)")
            div_text = "有背驰信号" if has_diverge else "无明显背驰"
            result["chan_theory"] = f"中枢{pos} | 量能{'减弱' if has_diverge else '正常'}({div_text})"

            if current > zs_top:
                bull_count += 1
            elif current < zs_bot:
                bear_count += 1
            else:
                neutral_count += 1
        else:
            result["chan_theory"] = "无有效中枢(单边走势)"
            neutral_count += 1
    else:
        result["chan_theory"] = "数据不足"
        neutral_count += 1

    # ── 4. 波浪理论 (用均线状态近似) ──
    if len(close) >= 20:
        ma5 = pd.Series(close).rolling(5).mean().iloc[-1]
        ma10 = pd.Series(close).rolling(10).mean().iloc[-1]
        ma20 = pd.Series(close).rolling(20).mean().iloc[-1]
        ma_arr = np.array([ma5, ma10, ma20])
        convergence = np.std(ma_arr) / (np.mean(ma_arr) + 1e-10)

        if ma5 > ma10 > ma20 and convergence > 0.02:
            result["elliott_wave"] = "多头发散,上升浪中"
            bull_count += 1
        elif ma5 < ma10 < ma20 and convergence > 0.02:
            result["elliott_wave"] = "空头发散,下降浪中"
            bear_count += 1
        elif convergence < 0.008:
            result["elliott_wave"] = "均线粘合,方向未明"
            neutral_count += 1
        elif ma5 > ma20:
            result["elliott_wave"] = "多头收敛,蓄势待发"
            bull_count += 1
        else:
            result["elliott_wave"] = "空头收敛,反弹乏力"
            bear_count += 1
    else:
        result["elliott_wave"] = "数据不足"
        neutral_count += 1

    # ── 5. 利弗莫尔 (关键点位法) ──
    if len(close) >= 20:
        # 找近20日的局部高点和低点
        pivot_high = high[-20:].max()
        pivot_low = low[-20:].min()
        pivot_high_price = round(pivot_high, 2)
        pivot_low_price = round(pivot_low, 2)

        if current >= pivot_high * 0.98:
            result["livermore"] = f"突破前高 → 做多 | 前高{pivot_high_price}/前低{pivot_low_price}"
            bull_count += 1
        elif current <= pivot_low * 1.02:
            result["livermore"] = f"跌破前低 → 观望 | 前高{pivot_high_price}/前低{pivot_low_price}"
            bear_count += 1
        else:
            range_pos = (current - pivot_low) / (pivot_high - pivot_low + 1e-10)
            if range_pos > 0.7:
                pos_text = "偏上"
            elif range_pos < 0.3:
                pos_text = "偏下"
            else:
                pos_text = "中间"
            result["livermore"] = f"观望({pos_text}) | 在前高{pivot_high_price}和前低{pivot_low_price}之间震荡"
            neutral_count += 1
    else:
        result["livermore"] = "数据不足"
        neutral_count += 1

    # 汇总
    result["summary"] = f"{bull_count}看多/{neutral_count}中性/{bear_count}看空"

    return result


# ============================================================
#  CLI 入口
# ============================================================

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        code = sys.argv[1]

        # 五理论模式
        if len(sys.argv) > 2 and sys.argv[2] == "--theory":
            theory = five_theory_signal(code)
            print(f"\n{'='*55}")
            print(f"  五理论信号: {code}")
            print(f"{'='*55}")
            print(f"  {'理论':<12} {'判断/信号'}")
            print(f"  {'-'*50}")
            print(f"  {'斐波那契':<12} {theory['fibonacci']}")
            print(f"  {'江恩箱体':<12} {theory['gann_box']}")
            print(f"  {'缠论':<14} {theory['chan_theory']}")
            print(f"  {'波浪理论':<12} {theory['elliott_wave']}")
            print(f"  {'利弗莫尔':<12} {theory['livermore']}")
            print(f"  {'-'*50}")
            print(f"  📊 综合: {theory['summary']}")
            sys.exit(0)

        result = calc_factor_score(code)
        print(f"\n{'='*50}")
        print(f"因子评分: {code}")
        print(f"{'='*50}")
        print(f"  综合分: {result['factor_score']}  评级: {result['factor_grade']}")
        print(f"  信号: {result['signal']}")
        print(f"\n  因子明细:")
        for fname, fd in result['factors'].items():
            w = FACTOR_WEIGHTS.get(fname, {})
            direction = "↓" if w.get("direction", 0) < 0 else "↑"
            print(f"    {fname:25s} = {fd['value']:8.4f}  z={fd['z']:+.2f}  贡献={fd['contrib']:+.1f}  {direction}")
    else:
        print("用法: python factor_scorer.py <股票代码>")
        print("示例: python factor_scorer.py 000001")
