#!/usr/bin/env python3
"""
alpha_annotator.py — YOGA V13.5 因子异常标注层

核心逻辑：
  计算 30 因子后，只把偏离极端值（P5/P95 分位）的因子
  标注为自然语言，注入 Brain prompt。
  
  非极端值 → 不注入（零开销）
  极端值 → 生成简洁中文标注（~50 token/条）

版本：V13.5
"""

import logging
import numpy as np
import pandas as pd

logger = logging.getLogger("AlphaAnnotator")

# ══════════════════════════════════════════
# 因子解读规则（人类可读）
# ══════════════════════════════════════════

FACTOR_INTERPRET = {
    # 线性回归
    "beta_5":       {"high": "5日急涨趋势", "low": "5日急跌趋势", "unit": ""},
    "beta_20":      {"high": "20日上行趋势强", "low": "20日下行趋势强", "unit": ""},
    "beta_60":      {"high": "60日长期上行", "low": "60日长期下行", "unit": ""},
    "rsqr_5":       {"high": "5日趋势极确定", "low": "5日无明确趋势", "unit": ""},
    "rsqr_20":      {"high": "20日趋势极确定(R²>0.9)", "low": "20日震荡无趋势", "unit": ""},
    "rsqr_60":      {"high": "60日线性趋势极强", "low": "60日走势混沌", "unit": ""},
    "resi_5":       {"high": "5日超买(高于回归线)", "low": "5日超卖(低于回归线)", "unit": ""},
    "resi_20":      {"high": "20日超买偏离", "low": "20日超卖偏离", "unit": ""},
    "resi_60":      {"high": "60日长期超买", "low": "60日长期超卖", "unit": ""},
    "beta_diverge": {"high": "短长趋势背离(短涨长跌)", "low": "短长趋势背离(短跌长涨)", "unit": ""},
    # 量价相关
    "corr_5":       {"high": "5日量价高度同步(可能主力出货)", "low": "5日量价负相关(主力控盘)", "unit": ""},
    "corr_20":      {"high": "20日量价同步", "low": "20日量价背离", "unit": ""},
    "corr_60":      {"high": "60日量价长期同步", "low": "60日量价长期背离", "unit": ""},
    "cord_5":       {"high": "5日涨量跌缩(健康)", "low": "5日涨缩跌量(不健康)", "unit": ""},
    "cord_20":      {"high": "20日涨量跌缩趋势", "low": "20日涨缩跌量趋势", "unit": ""},
    "cord_60":      {"high": "60日量价联动健康", "low": "60日量价联动恶化", "unit": ""},
    # 涨跌统计
    "cntp_5":       {"high": "近5日几乎全涨", "low": "近5日几乎全跌", "unit": ""},
    "cntp_20":      {"high": "近20日涨天占比极高", "low": "近20日跌天占比极高", "unit": ""},
    "cntd_5":       {"high": "5日多头主导", "low": "5日空头主导", "unit": ""},
    "cntd_20":      {"high": "20日多头主导", "low": "20日空头主导", "unit": ""},
    "sumd_5":       {"high": "5日动量极强", "low": "5日动量极弱", "unit": ""},
    "sumd_20":      {"high": "20日动量极强", "low": "20日动量极弱", "unit": ""},
    # 波动率
    "std_5":        {"high": "5日波动率极高(风险)", "low": "5日波动率极低(缩量)", "unit": ""},
    "std_20":       {"high": "20日波动率偏高", "low": "20日波动率极低", "unit": ""},
    "wvma_5":       {"high": "5日量价波动异常放大", "low": "5日量价波动极低", "unit": ""},
    "wvma_20":      {"high": "20日量价波动异常", "low": "20日量价波动平稳", "unit": ""},
    # 相对位置
    "rsv_5":        {"high": "5日处于区间顶部", "low": "5日处于区间底部", "unit": ""},
    "rsv_20":       {"high": "20日处于区间顶部", "low": "20日处于区间底部", "unit": ""},
    "rank_20":      {"high": "20日价格创近期新高", "low": "20日价格处近期低位", "unit": ""},
    "rank_60":      {"high": "60日价格创新高", "low": "60日价格创新低", "unit": ""},
}

# 标注图标
ICON_MAP = {
    "regression": "📈",
    "vol_price": "🔗",
    "momentum": "⚡",
    "volatility": "📊",
    "position": "📍",
}


class AlphaAnnotator:
    """因子异常标注器 — 只在极端值时注入 Brain prompt"""

    def __init__(self, percentile_low: float = 5.0, percentile_high: float = 95.0):
        self.p_low = percentile_low
        self.p_high = percentile_high
        self._store = None

    def _get_store(self):
        if self._store is None:
            try:
                from jaeger_data_store import get_store
                self._store = get_store()
            except Exception:
                self._store = None
        return self._store

    def annotate(self, ts_code: str, factor_values: dict, factor_history: pd.DataFrame = None) -> str:
        """
        生成因子异常标注

        Args:
            ts_code: 股票代码
            factor_values: 当前因子值 {factor_name: value}
            factor_history: 历史因子值 DataFrame（可选，用于计算分位数）
                            如果不提供，尝试从 SQLite 加载

        Returns:
            标注文本（空字符串表示无异常）
        """
        # 获取分位数基准
        percentiles = self._get_percentiles(ts_code, factor_values, factor_history)
        if not percentiles:
            return ""

        # 检测异常
        annotations = []
        from .alpha_factors import get_factor_info
        factor_info = get_factor_info()

        for fname, value in factor_values.items():
            if fname not in percentiles or np.isnan(value):
                continue

            p = percentiles[fname]
            p5, p95 = p.get("p5"), p.get("p95")
            if p5 is None or p95 is None:
                continue

            interp = FACTOR_INTERPRET.get(fname, {})
            group = factor_info.get(fname, {}).get("group", "")
            icon = ICON_MAP.get(group, "📊")

            if value <= p5:
                desc = interp.get("low", "极低值")
                annotations.append(f"{icon} {fname}={value:.3f} → {desc}（历史前5%分位，极端偏低）")
            elif value >= p95:
                desc = interp.get("high", "极高值")
                annotations.append(f"{icon} {fname}={value:.3f} → {desc}（历史前95%分位，极端偏高）")

        if not annotations:
            return ""

        header = f"📊 量化因子预警({len(annotations)}项异常):"
        body = "\n".join(annotations)
        return f"{header}\n{body}"

    def _get_percentiles(self, ts_code: str, factor_values: dict, factor_history: pd.DataFrame = None) -> dict:
        """获取因子分位数基准"""
        # 1. 优先使用传入的历史数据计算
        if factor_history is not None and not factor_history.empty:
            result = {}
            for fname in factor_values:
                if fname in factor_history.columns:
                    col = factor_history[fname].dropna()
                    if len(col) >= 20:
                        result[fname] = {
                            "p5": float(col.quantile(0.05)),
                            "p25": float(col.quantile(0.25)),
                            "p50": float(col.quantile(0.50)),
                            "p75": float(col.quantile(0.75)),
                            "p95": float(col.quantile(0.95)),
                        }
            return result

        # 2. 从 SQLite 缓存加载
        store = self._get_store()
        if store:
            try:
                return store.load_factor_percentiles(ts_code)
            except Exception:
                pass

        return {}

    def update_percentiles(self, ts_code: str, factor_history: pd.DataFrame) -> None:
        """更新因子分位数基准到 SQLite"""
        store = self._get_store()
        if not store or factor_history.empty:
            return

        for fname in factor_history.columns:
            col = factor_history[fname].dropna()
            if len(col) < 20:
                continue
            percentiles = {
                "p5": float(col.quantile(0.05)),
                "p25": float(col.quantile(0.25)),
                "p50": float(col.quantile(0.50)),
                "p75": float(col.quantile(0.75)),
                "p95": float(col.quantile(0.95)),
            }
            store.save_factor_percentile(ts_code, fname, percentiles)


# 全局单例
_annotator = None

def get_annotator() -> AlphaAnnotator:
    global _annotator
    if _annotator is None:
        _annotator = AlphaAnnotator()
    return _annotator


def get_alpha_annotation(ts_code: str, kline_df: pd.DataFrame) -> str:
    """
    一键获取因子异常标注（供 yoga_brain_v3.py 调用）

    Args:
        ts_code: 股票代码
        kline_df: 日K线 DataFrame（至少 60 天历史）

    Returns:
        标注文本（空字符串表示无异常）
    """
    from .alpha_factors import compute_alpha_factors

    if kline_df is None or len(kline_df) < 20:
        return ""

    try:
        # 批量计算全部因子
        all_factors = compute_alpha_factors(kline_df)

        # 取最后一行作为当前值
        current = all_factors.iloc[-1].to_dict()

        # 使用历史数据（去掉最后一行）作为分位数基准
        history = all_factors.iloc[:-1]

        # 生成基础因子标注
        annotator = get_annotator()
        annotation = annotator.annotate(ts_code, current, history)

        # V13.5: 复合因子检测
        try:
            from .composite_factors import detect_composite_factors, format_composite_annotation
            triggered = detect_composite_factors(current, history, ts_code=ts_code)
            if triggered:
                composite_text = format_composite_annotation(triggered)
                if annotation:
                    annotation = annotation + "\n" + composite_text
                else:
                    annotation = composite_text
        except Exception as _ce:
            logger.warning(f"复合因子检测失败 {ts_code}: {_ce}")

        # 更新分位数缓存
        annotator.update_percentiles(ts_code, all_factors)

        # V13.5-C: 注入进化规则的胜率信息
        if annotation:
            try:
                rules_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "track", "evolution_rules.json")
                if os.path.exists(rules_path):
                    import json as _json
                    _rules = _json.load(open(rules_path)).get("rules", [])
                    _rule_map = {r["factor"]: r for r in _rules if r.get("hit_rate", 0) >= 0.3}
                    _enriched_lines = []
                    for line in annotation.split("\n"):
                        _matched = False
                        for _fname, _rule in _rule_map.items():
                            if _fname in line and not _matched:
                                _hr = _rule["hit_rate"]
                                _freq = _rule["frequency"]
                                _total = _rule["total_cases"]
                                line = line.rstrip() + f"（历史误判共性: {_freq}/{_total}案例命中, 胜率{_hr:.0%}）"
                                _matched = True
                        _enriched_lines.append(line)
                    annotation = "\n".join(_enriched_lines)
            except Exception:
                pass  # 胜率注入失败不影响主流程

        return annotation
    except Exception as e:
        logger.warning(f"Alpha标注失败 {ts_code}: {e}")
        return ""


if __name__ == "__main__":
    import numpy as np
    np.random.seed(42)
    n = 120
    close = 100 + np.cumsum(np.random.randn(n) * 0.5)
    # 最后几天制造异常：急涨
    close[-5:] = close[-6] + np.array([2, 4, 6, 8, 10])

    df = pd.DataFrame({
        "open": close + np.random.randn(n)*0.3,
        "high": close + abs(np.random.randn(n)*0.8),
        "low":  close - abs(np.random.randn(n)*0.8),
        "close": close,
        "vol": np.random.randint(1000, 10000, n).astype(float),
        "amount": np.random.randint(10000, 100000, n).astype(float),
    })

    result = get_alpha_annotation("TEST.SH", df)
    print("📊 异常标注测试（最后5天急涨场景）:\n")
    if result:
        print(result)
    else:
        print("（无异常因子）")
