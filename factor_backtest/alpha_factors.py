#!/usr/bin/env python3
"""
alpha_factors.py — YOGA V13.5 精选 30 因子定义 + 批量计算

从 VNPY Alpha 158 中精选 30 个高价值因子，
与 YOGA 现有 29 因子低冗余、高信息增量。

分 5 组：线性回归(10) + 量价相关(6) + 涨跌统计(6) + 波动率(4) + 相对位置(4)

版本：V13.5
"""

import logging
import pandas as pd
import numpy as np

from .alpha_expression import compute_expression

logger = logging.getLogger("AlphaFactors")

# ══════════════════════════════════════════
# 精选 30 因子定义
# ══════════════════════════════════════════

ALPHA_FACTORS = [
    # ── 线性回归系列（10个）— P0最高价值 ──
    {"name": "beta_5",       "expr": "ts_slope(close, 5) / close",     "group": "regression", "desc": "5日趋势斜率"},
    {"name": "beta_20",      "expr": "ts_slope(close, 20) / close",    "group": "regression", "desc": "20日趋势斜率"},
    {"name": "beta_60",      "expr": "ts_slope(close, 60) / close",    "group": "regression", "desc": "60日趋势斜率"},
    {"name": "rsqr_5",       "expr": "ts_rsquare(close, 5)",           "group": "regression", "desc": "5日趋势确定性R²"},
    {"name": "rsqr_20",      "expr": "ts_rsquare(close, 20)",          "group": "regression", "desc": "20日趋势确定性R²"},
    {"name": "rsqr_60",      "expr": "ts_rsquare(close, 60)",          "group": "regression", "desc": "60日趋势确定性R²"},
    {"name": "resi_5",       "expr": "ts_resi(close, 5) / close",      "group": "regression", "desc": "5日回归残差"},
    {"name": "resi_20",      "expr": "ts_resi(close, 20) / close",     "group": "regression", "desc": "20日回归残差"},
    {"name": "resi_60",      "expr": "ts_resi(close, 60) / close",     "group": "regression", "desc": "60日回归残差"},
    {"name": "beta_diverge", "expr": "ts_slope(close,5)/close - ts_slope(close,60)/close", "group": "regression", "desc": "短长趋势背离"},

    # ── 量价相关系列（6个）──
    {"name": "corr_5",  "expr": "ts_corr(close, ts_log(vol + 1), 5)",   "group": "vol_price", "desc": "5日量价相关"},
    {"name": "corr_20", "expr": "ts_corr(close, ts_log(vol + 1), 20)",  "group": "vol_price", "desc": "20日量价相关"},
    {"name": "corr_60", "expr": "ts_corr(close, ts_log(vol + 1), 60)",  "group": "vol_price", "desc": "60日量价相关"},
    {"name": "cord_5",  "expr": "ts_corr(close / ts_delay(close, 1), ts_log(vol / ts_delay(vol, 1) + 1), 5)", "group": "vol_price", "desc": "5日收益-量变相关"},
    {"name": "cord_20", "expr": "ts_corr(close / ts_delay(close, 1), ts_log(vol / ts_delay(vol, 1) + 1), 20)", "group": "vol_price", "desc": "20日收益-量变相关"},
    {"name": "cord_60", "expr": "ts_corr(close / ts_delay(close, 1), ts_log(vol / ts_delay(vol, 1) + 1), 60)", "group": "vol_price", "desc": "60日收益-量变相关"},

    # ── 涨跌天数统计（6个）──
    {"name": "cntp_5",  "expr": "ts_mean((close > ts_delay(close, 1)).astype(float), 5)",  "group": "momentum", "desc": "5日涨天占比"},
    {"name": "cntp_20", "expr": "ts_mean((close > ts_delay(close, 1)).astype(float), 20)", "group": "momentum", "desc": "20日涨天占比"},
    {"name": "cntd_5",  "expr": "ts_mean((close > ts_delay(close, 1)).astype(float), 5) - ts_mean((close < ts_delay(close, 1)).astype(float), 5)", "group": "momentum", "desc": "5日涨跌天数差"},
    {"name": "cntd_20", "expr": "ts_mean((close > ts_delay(close, 1)).astype(float), 20) - ts_mean((close < ts_delay(close, 1)).astype(float), 20)", "group": "momentum", "desc": "20日涨跌天数差"},
    {"name": "sumd_5",  "expr": "(ts_sum(ts_greater(close - ts_delay(close, 1), 0), 5) - ts_sum(ts_greater(ts_delay(close, 1) - close, 0), 5)) / (ts_sum(ts_abs(close - ts_delay(close, 1)), 5) + 1e-12)", "group": "momentum", "desc": "5日动量强度"},
    {"name": "sumd_20", "expr": "(ts_sum(ts_greater(close - ts_delay(close, 1), 0), 20) - ts_sum(ts_greater(ts_delay(close, 1) - close, 0), 20)) / (ts_sum(ts_abs(close - ts_delay(close, 1)), 20) + 1e-12)", "group": "momentum", "desc": "20日动量强度"},

    # ── 波动率系列（4个）──
    {"name": "std_5",   "expr": "ts_std(close, 5) / close",   "group": "volatility", "desc": "5日波动率"},
    {"name": "std_20",  "expr": "ts_std(close, 20) / close",  "group": "volatility", "desc": "20日波动率"},
    {"name": "wvma_5",  "expr": "ts_std(ts_abs(close / ts_delay(close, 1) - 1) * vol, 5) / (ts_mean(ts_abs(close / ts_delay(close, 1) - 1) * vol, 5) + 1e-12)", "group": "volatility", "desc": "5日量价波动"},
    {"name": "wvma_20", "expr": "ts_std(ts_abs(close / ts_delay(close, 1) - 1) * vol, 20) / (ts_mean(ts_abs(close / ts_delay(close, 1) - 1) * vol, 20) + 1e-12)", "group": "volatility", "desc": "20日量价波动"},

    # ── 相对位置系列（4个）──
    {"name": "rsv_5",   "expr": "(close - ts_min(low, 5)) / (ts_max(high, 5) - ts_min(low, 5) + 1e-12)",   "group": "position", "desc": "5日相对位置(RSV)"},
    {"name": "rsv_20",  "expr": "(close - ts_min(low, 20)) / (ts_max(high, 20) - ts_min(low, 20) + 1e-12)", "group": "position", "desc": "20日相对位置(RSV)"},
    {"name": "rank_20", "expr": "ts_rank(close, 20)", "group": "position", "desc": "20日价格排名"},
    {"name": "rank_60", "expr": "ts_rank(close, 60)", "group": "position", "desc": "60日价格排名"},
]


def compute_alpha_factors(df: pd.DataFrame, factors: list = None) -> pd.DataFrame:
    """
    批量计算 Alpha 因子

    Args:
        df: 日K线 DataFrame（需含 open/high/low/close/vol 列）
        factors: 要计算的因子列表（默认全部 30 个）

    Returns:
        DataFrame，列名为因子名，行对齐原始 df
    """
    if factors is None:
        factors = ALPHA_FACTORS

    results = {}
    failed = []

    for f in factors:
        try:
            s = compute_expression(df, f["expr"], f["name"])
            results[f["name"]] = s
        except Exception as e:
            logger.warning(f"因子计算失败 [{f['name']}]: {e}")
            failed.append(f["name"])
            results[f["name"]] = pd.Series(np.nan, index=df.index, name=f["name"])

    if failed:
        logger.warning(f"共 {len(failed)} 个因子计算失败: {failed}")

    return pd.DataFrame(results, index=df.index)


def get_factor_names() -> list:
    """获取全部因子名列表"""
    return [f["name"] for f in ALPHA_FACTORS]


def get_factor_info() -> dict:
    """获取因子信息字典 {name: {group, desc, expr}}"""
    return {f["name"]: f for f in ALPHA_FACTORS}


if __name__ == "__main__":
    np.random.seed(42)
    n = 120
    close = 100 + np.cumsum(np.random.randn(n) * 0.5)
    df = pd.DataFrame({
        "open": close + np.random.randn(n)*0.3,
        "high": close + abs(np.random.randn(n)*0.8),
        "low":  close - abs(np.random.randn(n)*0.8),
        "close": close,
        "vol": np.random.randint(1000, 10000, n).astype(float),
        "amount": np.random.randint(10000, 100000, n).astype(float),
    })

    print(f"📊 精选 {len(ALPHA_FACTORS)} 因子批量计算测试 (n={n}):\n")
    result = compute_alpha_factors(df)

    for group in ["regression", "vol_price", "momentum", "volatility", "position"]:
        group_factors = [f for f in ALPHA_FACTORS if f["group"] == group]
        print(f"  ── {group} ({len(group_factors)}个) ──")
        for f in group_factors:
            s = result[f["name"]]
            v = s.dropna()
            nan_pct = s.isna().mean() * 100
            status = "✅" if nan_pct < 60 else "⚠️"
            print(f"    {status} {f['name']:14s} NaN={nan_pct:4.1f}% | {f['desc']}")
        print()

    total_nan = result.isna().sum().sum()
    total_cells = result.shape[0] * result.shape[1]
    print(f"总计: {result.shape[1]} 因子 × {result.shape[0]} 行 | NaN率={total_nan/total_cells*100:.1f}%")
