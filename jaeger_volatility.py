#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📈 jaeger_volatility.py — GARCH 波动率预测器 V1.0
============================================================
YOGA P6.3: 纯 numpy 实现的波动率预测

模型:
  1. EWMA (λ=0.94, RiskMetrics) — 日度波动率估计
  2. GARCH(1,1) 简化校准 — 3 日前瞻预测
  3. 历史分位数 — 当前波动率在过去 1 年中的位置
  4. 波动率状态 — 低/正常/偏高/极端

输出给 Brain:
  "未来3天波动率预计 [放大/收缩/持平]，当前处于 [历史X分位]，
   建议 [正常仓位/缩小仓位/暂停操作]"

零额外依赖: 仅用 numpy + akshare(已有)

用法:
  python3 jaeger_volatility.py --test     # 测试模式
  python3 jaeger_volatility.py            # 正常运行
============================================================
"""
import os
import sys
import json
import datetime
import numpy as np

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
sys.path.insert(0, BASE_PATH)

MODULE = 'Volatility'

try:
    from jaeger_core import log, safe_json_load, safe_json_save
except ImportError:
    def log(msg, module='Vol', **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh: return json.load(fh)
        except: return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)


# ============================================================
#  1. 数据获取
# ============================================================

INDICES = {
    'sh000001': '上证综指',
    'sz399001': '深证成指',
    'sz399006': '创业板指',
}


def fetch_index_history(index_code, days=300):
    """获取指数历史收盘价 — V14.3b: Tushare主路径, AKShare兜底"""
    # 1. Tushare 主路径（官方数据，稳定可靠）
    try:
        import tushare as ts
        import json as _jv
        with open(os.path.join(os.path.dirname(__file__), "config.json")) as _cf:
            _vcfg = _jv.load(_cf)
        ts.set_token(_vcfg["tushare_token"])
        pro = ts.pro_api(_vcfg["tushare_token"])
        code_map = {'sh000001': '000001.SH', 'sz399001': '399001.SZ', 'sz399006': '399006.SZ'}
        ts_code = code_map.get(index_code)
        if ts_code:
            end = datetime.datetime.now().strftime('%Y%m%d')
            start = (datetime.datetime.now() - datetime.timedelta(days=days * 2)).strftime('%Y%m%d')
            df = pro.index_daily(ts_code=ts_code, start_date=start, end_date=end)
            if df is not None and not df.empty:
                df = df.sort_values('trade_date')
                closes = df['close'].astype(float).values[-days:]
                dates = df['trade_date'].values[-days:]
                if len(closes) >= 60:
                    log(f"  ✅ {index_code} Tushare获取成功 ({len(closes)}天)", module=MODULE)
                    return closes, dates
                else:
                    log(f"  ⚠️ {index_code} Tushare数据不足 ({len(closes)}天)", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ tushare获取{index_code}失败: {e}", module=MODULE)

    # 2. AKShare 兜底
    try:
        import akshare as ak
        market = 'sh' if index_code.startswith('sh') else 'sz'
        code = index_code[2:]
        df = ak.stock_zh_index_daily(symbol=f'{market}{code}')
        if df is not None and not df.empty:
            df = df.tail(days)
            closes = df['close'].astype(float).values
            dates = df['date'].astype(str).values if 'date' in df.columns else None
            if len(closes) >= 60:
                log(f"  ✅ {index_code} AKShare兜底成功 ({len(closes)}天)", module=MODULE)
                return closes, dates
            else:
                log(f"  ⚠️ {index_code} AKShare数据不足 ({len(closes)}天)", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ akshare兜底{index_code}失败: {e}", module=MODULE)

    return None


def ewma_volatility(returns, lam=0.94):
    """
    EWMA 波动率计算 (RiskMetrics 模型)
    σ²_t = λ * σ²_{t-1} + (1-λ) * r²_{t-1}
    """
    n = len(returns)
    var = np.zeros(n)
    var[0] = returns[0] ** 2

    for t in range(1, n):
        var[t] = lam * var[t - 1] + (1 - lam) * returns[t - 1] ** 2

    return np.sqrt(var)


# ============================================================
#  3. GARCH(1,1) 简化校准 + 预测
# ============================================================

def garch_fit_simple(returns, omega_frac=0.05):
    """
    GARCH(1,1) 简化校准 (方差目标法)
    σ²_t = ω + α * ε²_{t-1} + β * σ²_{t-1}

    使用网格搜索最大化对数似然函数
    """
    n = len(returns)
    var_unconditional = np.var(returns)

    best_ll = -np.inf
    best_params = (0.05, 0.05, 0.90)

    # 网格搜索 α, β (ω 由方差目标约束)
    for alpha in np.arange(0.02, 0.20, 0.02):
        for beta in np.arange(0.70, 0.97, 0.02):
            if alpha + beta >= 0.999:
                continue

            omega = var_unconditional * (1 - alpha - beta)
            if omega <= 0:
                continue

            # 计算条件方差序列
            var = np.zeros(n)
            var[0] = var_unconditional

            for t in range(1, n):
                var[t] = omega + alpha * returns[t - 1] ** 2 + beta * var[t - 1]
                if var[t] <= 0:
                    var[t] = var_unconditional

            # 对数似然
            ll = -0.5 * np.sum(np.log(var) + returns ** 2 / var)

            if ll > best_ll:
                best_ll = ll
                best_params = (omega, alpha, beta)

    return best_params


def garch_forecast(returns, omega, alpha, beta, horizon=3):
    """
    GARCH(1,1) 多步预测
    σ²_{t+k} = ω * Σ(α+β)^i + (α+β)^k * σ²_t
    """
    var_unconditional = np.var(returns)

    # 当前条件方差 (用最后 50 个数据点递推)
    var_t = var_unconditional
    for r in returns[-50:]:
        var_t = omega + alpha * r ** 2 + beta * var_t

    # 多步预测
    forecasts = []
    var_k = var_t
    for k in range(1, horizon + 1):
        var_k = omega + (alpha + beta) * var_k
        forecasts.append(np.sqrt(var_k) * np.sqrt(252))  # 年化

    return forecasts, np.sqrt(var_t) * np.sqrt(252)


# ============================================================
#  4. 波动率分析主函数
# ============================================================

def analyze_volatility(test_mode=False):
    """分析主要指数的波动率"""
    today = datetime.datetime.now().strftime('%Y%m%d')
    log(f"📈 波动率分析 | {today}", module=MODULE)

    results = {}

    for code, name in INDICES.items():
        log(f"  📊 分析 {name} ({code})...", module=MODULE)

        data = fetch_index_history(code, days=300)
        if data is None:
            log(f"  ⚠️ {name} 数据获取失败", module=MODULE)
            continue

        closes, dates = data

        # 计算日收益率
        returns = np.diff(np.log(closes))

        # 1. EWMA 波动率
        ewma_vol = ewma_volatility(returns)
        current_ewma = ewma_vol[-1] * np.sqrt(252) * 100  # 年化百分比

        # 2. GARCH(1,1) 校准 + 预测
        omega, alpha, beta = garch_fit_simple(returns)
        forecasts, current_garch = garch_forecast(returns, omega, alpha, beta, horizon=3)
        forecasts_pct = [f * 100 for f in forecasts]
        current_garch_pct = current_garch * 100

        # 3. 历史分位数 (用过去 250 天的 20 日滚动波动率)
        window = 20
        rolling_vol = np.array([
            np.std(returns[max(0, i - window):i]) * np.sqrt(252) * 100
            for i in range(window, len(returns))
        ])
        current_rolling = rolling_vol[-1] if len(rolling_vol) > 0 else current_ewma

        # 分位数
        percentile = (np.sum(rolling_vol < current_rolling) / len(rolling_vol)) * 100

        # 4. 波动率趋势 (3 天后 vs 当前)
        vol_change = forecasts_pct[-1] - current_garch_pct
        if vol_change > 1.0:
            trend = '放大'
            trend_emoji = '📈🔴'
        elif vol_change < -1.0:
            trend = '收缩'
            trend_emoji = '📉🟢'
        else:
            trend = '持平'
            trend_emoji = '➡️🟡'

        # 5. 波动率状态
        if percentile >= 90:
            regime = '极端'
            regime_emoji = '🔴'
            position_advice = '暂停操作或极小仓位'
        elif percentile >= 70:
            regime = '偏高'
            regime_emoji = '🟠'
            position_advice = '缩小仓位至30%以下'
        elif percentile >= 30:
            regime = '正常'
            regime_emoji = '🟢'
            position_advice = '正常仓位操作'
        else:
            regime = '极低'
            regime_emoji = '🔵'
            position_advice = '低波动期，注意突破方向'

        result = {
            'name': name,
            'code': code,
            'current_ewma_vol': round(current_ewma, 2),
            'current_garch_vol': round(current_garch_pct, 2),
            'forecast_1d': round(forecasts_pct[0], 2),
            'forecast_2d': round(forecasts_pct[1], 2),
            'forecast_3d': round(forecasts_pct[2], 2),
            'vol_change': round(vol_change, 2),
            'trend': trend,
            'trend_emoji': trend_emoji,
            'percentile': round(percentile, 1),
            'regime': regime,
            'regime_emoji': regime_emoji,
            'position_advice': position_advice,
            'garch_params': {
                'omega': round(omega, 8),
                'alpha': round(alpha, 4),
                'beta': round(beta, 4),
            },
            'last_close': round(float(closes[-1]), 2),
            'last_return': round(float(returns[-1]) * 100, 2),
        }

        results[code] = result

        log(f"    EWMA年化波动率: {current_ewma:.1f}% | GARCH: {current_garch_pct:.1f}%",
            module=MODULE)
        log(f"    3日预测: {forecasts_pct[0]:.1f}% → {forecasts_pct[2]:.1f}% ({trend})",
            module=MODULE)
        log(f"    历史分位: {percentile:.0f}% ({regime}) | {position_advice}",
            module=MODULE)

    # 保存
    output = {
        'date': today,
        'analyzed_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'indices': results,
    }

    out_file = os.path.join(TRACK_PATH, f'volatility_{today}.json')
    safe_json_save(out_file, output)
    log(f"💾 波动率报告已保存: {out_file}", module=MODULE)

    return results


# ============================================================
#  5. 供 Brain prompt 注入的接口
# ============================================================

def get_volatility_context() -> str:
    """供 Brain 决策注入: 波动率前瞻"""
    today = datetime.datetime.now().strftime('%Y%m%d')
    f = os.path.join(TRACK_PATH, f'volatility_{today}.json')
    if not os.path.exists(f):
        return ''

    data = safe_json_load(f, {})
    indices = data.get('indices', {})
    if not indices:
        return ''

    lines = ['【波动率前瞻（P6.3 GARCH）】']

    for code, info in indices.items():
        name = info.get('name', code)
        current = info.get('current_garch_vol', 0)
        forecast_3d = info.get('forecast_3d', 0)
        trend = info.get('trend', '?')
        trend_emoji = info.get('trend_emoji', '')
        percentile = info.get('percentile', 50)
        regime = info.get('regime', '?')
        regime_emoji = info.get('regime_emoji', '')
        advice = info.get('position_advice', '')

        lines.append(
            f'  {name}: 当前{current:.1f}% → 3日后{forecast_3d:.1f}% '
            f'{trend_emoji}{trend} | 分位{percentile:.0f}% {regime_emoji}{regime}'
        )

    # 综合建议
    regimes = [info.get('regime', '') for info in indices.values()]
    if '极端' in regimes:
        lines.append('  ⚠️ 综合建议: 波动率极端，暂停操作或极小仓位')
    elif '偏高' in regimes:
        lines.append('  ⚠️ 综合建议: 波动率偏高，缩小仓位')
    elif all(r == '极低' for r in regimes):
        lines.append('  ℹ️ 综合建议: 波动率极低，关注突破方向，可能酝酿大行情')
    else:
        trends = [info.get('trend', '') for info in indices.values()]
        if '放大' in trends:
            lines.append('  ℹ️ 综合建议: 波动率趋势放大，注意仓位管理')
        else:
            lines.append('  ✅ 综合建议: 波动率正常，可正常操作')

    return '\n'.join(lines)


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    results = analyze_volatility(test_mode='--test' in sys.argv)

    if results:
        ctx = get_volatility_context()
        if ctx:
            print(f"\n{'='*50}")
            print("Brain 注入预览:")
            print(ctx)
