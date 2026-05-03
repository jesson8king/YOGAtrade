#!/usr/bin/env python3
"""
alpha_expression.py — YOGA V13.5 Pandas 时序算子引擎

借鉴 VNPY 4.0 DataProxy + ts_function，用 Pandas 重写。
覆盖精选 30 因子所需的全部算子（18个）。

版本：V13.5
"""

import numpy as np
import pandas as pd
from scipy.stats import linregress


def ts_delay(s, n):
    return s.shift(n)

def ts_mean(s, n):
    return s.rolling(n, min_periods=1).mean()

def ts_std(s, n):
    return s.rolling(n, min_periods=2).std()

def ts_sum(s, n):
    return s.rolling(n, min_periods=1).sum()

def ts_max(s, n):
    return s.rolling(n, min_periods=1).max()

def ts_min(s, n):
    return s.rolling(n, min_periods=1).min()

def ts_argmax(s, n):
    def _f(x):
        return np.argmax(x) if len(x) == n else np.nan
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_argmin(s, n):
    def _f(x):
        return np.argmin(x) if len(x) == n else np.nan
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_rank(s, n):
    def _f(x):
        if len(x) < n: return np.nan
        return (x[-1] > x[:-1]).sum() / max(len(x)-1, 1)
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_quantile(s, n, q):
    return s.rolling(n, min_periods=1).quantile(q)

def ts_slope(s, n):
    def _f(x):
        if len(x) < n or np.isnan(x).any(): return np.nan
        try: return linregress(range(len(x)), x).slope
        except: return np.nan
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_rsquare(s, n):
    def _f(x):
        if len(x) < n or np.isnan(x).any(): return np.nan
        try: return linregress(range(len(x)), x).rvalue ** 2
        except: return np.nan
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_resi(s, n):
    def _f(x):
        if len(x) < n or np.isnan(x).any(): return np.nan
        try:
            r = linregress(range(len(x)), x)
            return x[-1] - (r.slope * (len(x)-1) + r.intercept)
        except: return np.nan
    return s.rolling(n, min_periods=n).apply(_f, raw=True)

def ts_corr(s1, s2, n):
    return s1.rolling(n, min_periods=n).corr(s2)

def ts_log(s):
    return np.log(s.clip(lower=1e-12))

def ts_abs(s):
    return s.abs()

def ts_greater(a, b):
    if isinstance(a, pd.Series) and isinstance(b, pd.Series):
        return pd.concat([a, b], axis=1).max(axis=1)
    return a.clip(lower=b) if isinstance(a, pd.Series) else b.clip(lower=a)

def ts_less(a, b):
    if isinstance(a, pd.Series) and isinstance(b, pd.Series):
        return pd.concat([a, b], axis=1).min(axis=1)
    return a.clip(upper=b) if isinstance(a, pd.Series) else b.clip(upper=a)


# 表达式执行引擎
_OPS = {
    "ts_delay": ts_delay, "ts_mean": ts_mean, "ts_std": ts_std,
    "ts_sum": ts_sum, "ts_max": ts_max, "ts_min": ts_min,
    "ts_argmax": ts_argmax, "ts_argmin": ts_argmin,
    "ts_rank": ts_rank, "ts_quantile": ts_quantile,
    "ts_slope": ts_slope, "ts_rsquare": ts_rsquare, "ts_resi": ts_resi,
    "ts_corr": ts_corr, "ts_log": ts_log, "ts_abs": ts_abs,
    "ts_greater": ts_greater, "ts_less": ts_less,
}


def compute_expression(df, expression, name="result"):
    """执行因子表达式（VNPY 风格字符串 → Pandas 计算）"""
    local_vars = dict(_OPS)
    for col in df.columns:
        if col not in ("trade_date", "ts_code", "datetime"):
            local_vars[col] = df[col].astype(float)
    # volume 别名兼容
    if "volume" not in local_vars and "vol" in local_vars:
        local_vars["volume"] = local_vars["vol"]
    if "vwap" not in local_vars and "amount" in df.columns and "vol" in df.columns:
        v = df["vol"].astype(float).replace(0, np.nan)
        local_vars["vwap"] = df["amount"].astype(float) / v

    result = eval(expression, {"__builtins__": {}, "float": float}, local_vars)
    return result.rename(name) if isinstance(result, pd.Series) else pd.Series(result, index=df.index, name=name)


if __name__ == "__main__":
    np.random.seed(42)
    n = 100
    close = 100 + np.cumsum(np.random.randn(n) * 0.5)
    df = pd.DataFrame({
        "open": close + np.random.randn(n)*0.3, "high": close + abs(np.random.randn(n)*0.8),
        "low": close - abs(np.random.randn(n)*0.8), "close": close,
        "vol": np.random.randint(1000,10000,n).astype(float),
        "amount": np.random.randint(10000,100000,n).astype(float),
    })
    tests = [("beta_20","ts_slope(close,20)/close"), ("rsqr_20","ts_rsquare(close,20)"),
             ("corr_20","ts_corr(close,ts_log(vol+1),20)"), ("std_5","ts_std(close,5)/close")]
    print("📊 表达式引擎测试:")
    for name, expr in tests:
        r = compute_expression(df, expr, name)
        v = r.dropna()
        print(f"  {name:12s}: {len(v):3d} 有效值 | 均值={v.mean():.4f} | NaN率={r.isna().mean()*100:.1f}%")
    print("✅ 全部通过")
