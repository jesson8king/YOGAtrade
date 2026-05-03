#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⚖️ yoga_math_veto.py — V31 纯数学否决层 (HP-3 共识机制升级)
============================================================
职责：
  在 AI 判断之后、推送之前，用纯数学规则进行独立校验。
  AI 和数学是两个独立的"大脑"，互不知道对方的存在。

  核心理念：AI 说什么不重要，数学说"不行"就标注警告。

规则 (V28+V31):
  1. RSI 超买: RSI(14) > 85 且 AI 看多 → 硬否决+降级 HOLD (signed_weight: -0.8)
  2. 量价背离: 价涨>2% 但量缩>30% / 多周期背离 → 附加⚠️警告 (signed_weight: -0.5)
  3. 连续涨停: 连板≥3 且 AI 说追涨 → 硬否决，标注"追高禁区" (signed_weight: -1.0)
  4. 情绪过热: 涨停板>120 且 AI 说买 → 附加⚠️冷静期提醒 (signed_weight: -0.3)
  5. KPL 盘口: 买卖比 < 0.3 卖压碾压 → 附加⚠️警告 (signed_weight: -0.5)
  6. KPL 主力: 价涨>1% 且主力流出(score<=20) → 警告+降级 HOLD (signed_weight: -0.8)

使用方式:
  1. 新版排序: evaluate_candidate(ts_code, is_bullish, available_sources) -> MathVerdict
  2. 旧版推送兼容: math_veto(ts_code, ai_verdict, ...) -> VetoResult
============================================================
"""

import logging
import datetime
from pathlib import Path
from dataclasses import dataclass, field

logger = logging.getLogger("yoga.math_veto")

@dataclass
class MathRuleHit:
    """单一规则命中明细"""
    rule: str
    value: float
    signed_weight: float        # 对共识分的贡献 [-1.0, 1.0]
    source_required: list       # 依赖的数据源，例如 ["price"], ["kpl"]
    description: str = ""

@dataclass
class MathVerdict:
    """结构化评估结果"""
    verdict: str = "PASS"               # PASS / WARN / BLOCK
    severity: int = 0                   # 0=无, 1=警示, 2=严重, 3=硬否决
    rules_hit: list = field(default_factory=list)
    rules_skipped: list = field(default_factory=list)
    degraded: bool = False              # 是否触发降级
    advisory_only: bool = False         # 是否仅供参考（不参与排序）

@dataclass
class VetoResult:
    """否决结果 (向下兼容版)"""
    vetoed: bool = False                   # 是否被硬否决
    warnings: list = field(default_factory=list)   # 软警告列表
    original_verdict: str = ""             # 原始 AI 判断
    annotated_verdict: str = ""            # 标注后的判断（最终推送用）
    veto_reasons: list = field(default_factory=list)  # 否决/警告原因列表
    downgraded_to: str = ""                # 降级后的建议 (如 "HOLD")

def _is_bullish_verdict(verdict: str) -> bool:
    """判断 AI 判决是否偏多（加仓/买入/追涨）"""
    bullish_kw = ["加仓", "买入", "介入", "建仓", "追涨", "积极", "BUY"]
    return any(kw in verdict.upper() for kw in bullish_kw)

def _is_sell_verdict(verdict: str) -> bool:
    """判断 AI 判决是否偏空（减仓/清仓）"""
    sell_kw = ["清仓", "减仓", "离场", "卖出", "止损", "撤退", "出局", "REJECT"]
    return any(kw in verdict.upper() for kw in sell_kw)

def _calc_rsi(prices: list, period: int = 14) -> float:
    if not prices or len(prices) < period + 1:
        return 50.0  # 数据不足，返回中性
    deltas = [prices[i] - prices[i-1] for i in range(1, len(prices))]
    gains = [d if d > 0 else 0 for d in deltas[-period:]]
    losses = [-d if d < 0 else 0 for d in deltas[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)

def _get_recent_prices(ts_code: str, n_days: int = 20) -> list:
    try:
        from jaeger_core import safe_read_json
        config = safe_read_json(str(Path(__file__).parent / "config.json")) or {}
        token = config.get("tushare_token", "")
        if not token:
            return []
        import tushare as ts
        pro = ts.pro_api(token)
        today = datetime.datetime.now().strftime("%Y%m%d")
        df = pro.daily(ts_code=ts_code, end_date=today, limit=n_days)
        if df is None or df.empty:
            return []
        return list(df["close"].values[::-1])
    except Exception as e:
        logger.debug(f"获取 {ts_code} 历史价格失败: {e}")
        return []

def _get_volume_ratio(ts_code: str) -> float:
    try:
        from jaeger_core import safe_read_json
        config = safe_read_json(str(Path(__file__).parent / "config.json")) or {}
        token = config.get("tushare_token", "")
        if not token:
            return 0
        import tushare as ts
        pro = ts.pro_api(token)
        today = datetime.datetime.now().strftime("%Y%m%d")
        df = pro.daily(ts_code=ts_code, end_date=today, limit=6)
        if df is None or len(df) < 2:
            return 0
        today_vol = df.iloc[0]["vol"]
        ma5_vol = df.iloc[1:6]["vol"].mean() if len(df) >= 6 else df.iloc[1:]["vol"].mean()
        if ma5_vol > 0:
            return round(today_vol / ma5_vol, 2)
        return 0
    except Exception as e:
        logger.debug(f"获取 {ts_code} 量比失败: {e}")
        return 0

def _get_consecutive_limits(ts_code: str) -> int:
    try:
        from jaeger_core import safe_read_json
        config = safe_read_json(str(Path(__file__).parent / "config.json")) or {}
        token = config.get("tushare_token", "")
        if not token:
            return 0
        import tushare as ts
        pro = ts.pro_api(token)
        today = datetime.datetime.now().strftime("%Y%m%d")
        df = pro.daily(ts_code=ts_code, end_date=today, limit=5)
        if df is None or df.empty:
            return 0
        count = 0
        for _, row in df.iterrows():
            if row["pct_chg"] >= 9.5:
                count += 1
            else:
                break
        return count
    except Exception:
        return 0

def _get_market_limit_up_count() -> int:
    try:
        from jaeger_core import safe_read_json
        today = datetime.datetime.now().strftime("%Y%m%d")
        ep_file = Path(__file__).parent / "track" / f"emotion_phase_{today}.json"
        if ep_file.exists():
            ep = safe_read_json(str(ep_file)) or {}
            return ep.get("limit_up_count", 0)
        return 0
    except Exception:
        return 0

def assess_data_quality(available_sources: list) -> float:
    """基于可用数据源计算数据质量 (0.0~1.0)"""
    weights = {"price": 0.50, "kpl": 0.50}
    quality = 0.0
    for src in available_sources:
        quality += weights.get(src, 0)
    return min(1.0, quality)

def evaluate_candidate(
    ts_code: str,
    is_bullish: bool,
    available_sources: list,
    trigger_pct: float = 0.0,
    rsi: float = None,
    volume_ratio: float = None,
    consecutive_limits: int = None,
    market_limit_ups: int = None
) -> MathVerdict:
    """
    核心结构化评估函数
    """
    verdict = MathVerdict()
    data_quality = assess_data_quality(available_sources)
    
    if data_quality < 0.4:
        verdict.degraded = True
        verdict.advisory_only = True
    elif data_quality < 0.8:
        verdict.degraded = True

    # 提取规则检查
    
    # ─── Rule 1: RSI ───
    if "price" in available_sources:
        if rsi is None:
            prices = _get_recent_prices(ts_code)
            rsi = _calc_rsi(prices) if prices else 50.0
        
        if rsi > 85 and is_bullish:
            verdict.rules_hit.append(MathRuleHit(
                rule="RSI_OVERBOUGHT_EXTREME", value=rsi, signed_weight=-0.8,
                source_required=["price"], description=f"RSI超买({rsi:.0f}>85)"
            ))
            verdict.severity = max(verdict.severity, 3)
        elif rsi > 80:
            verdict.rules_hit.append(MathRuleHit(
                rule="RSI_OVERBOUGHT_WARN", value=rsi, signed_weight=-0.3,
                source_required=["price"], description=f"RSI偏高({rsi:.0f}>80)"
            ))
            verdict.severity = max(verdict.severity, 1)
    else:
        verdict.rules_skipped.append("RSI")

    # ─── Rule 2: 量价背离 ───
    if "price" in available_sources:
        if volume_ratio is None:
            volume_ratio = _get_volume_ratio(ts_code)

        # 多周期背离
        _div_checked = False
        try:
            from yoga_quant_models import multi_tf_divergence
            prices = _get_recent_prices(ts_code, n_days=20)
            if len(prices) >= 10:
                vols = []
                try:
                    from jaeger_core import safe_read_json
                    _cfg = safe_read_json(str(Path(__file__).parent / "config.json")) or {}
                    _token = _cfg.get("tushare_token", "")
                    if _token:
                        import tushare as _ts
                        _pro = _ts.pro_api(_token)
                        _today = datetime.datetime.now().strftime("%Y%m%d")
                        _df = _pro.daily(ts_code=ts_code, end_date=_today, limit=20)
                        if _df is not None and not _df.empty:
                            vols = list(_df["vol"].values[::-1])
                except Exception:
                    pass

                if len(vols) >= 10:
                    div = multi_tf_divergence(
                        daily_closes=prices[-10:],
                        daily_volumes=vols[-10:],
                        min60_closes=prices[-15:] if len(prices) >= 15 else prices,
                        min60_volumes=vols[-15:] if len(vols) >= 15 else vols,
                        min15_closes=prices[-6:] if len(prices) >= 6 else prices,
                        min15_volumes=vols[-6:] if len(vols) >= 6 else vols,
                    )
                    div_type = div.get("divergence_type", "none")
                    div_sev = div.get("severity", 0)
                    div_detail = div.get("detail", "")

                    if div_type == "bearish" and div_sev >= 0.6 and is_bullish:
                        verdict.rules_hit.append(MathRuleHit(
                            rule="MULTI_TF_DIVERGENCE_SEVERE", value=div_sev, signed_weight=-0.7,
                            source_required=["price"], description=f"多周期严重背离:{div_detail}"
                        ))
                        verdict.severity = max(verdict.severity, 2)
                        _div_checked = True
                    elif div_type == "bearish" and div_sev >= 0.3:
                        verdict.rules_hit.append(MathRuleHit(
                            rule="MULTI_TF_DIVERGENCE_WARN", value=div_sev, signed_weight=-0.4,
                            source_required=["price"], description=f"量价背离:{div_detail}"
                        ))
                        verdict.severity = max(verdict.severity, 1)
                        _div_checked = True
        except Exception:
            pass

        # 简单量比
        if not _div_checked and volume_ratio > 0:
            if trigger_pct > 2.0 and volume_ratio < 0.7:
                verdict.rules_hit.append(MathRuleHit(
                    rule="VOLUME_DIVERGENCE", value=volume_ratio, signed_weight=-0.5,
                    source_required=["price"], description=f"量价背离:价涨{trigger_pct:.1f}%但量比{volume_ratio:.2f}"
                ))
                verdict.severity = max(verdict.severity, 1)
    else:
        verdict.rules_skipped.append("VOLUME_DIVERGENCE")

    # ─── Rule 3: 连续涨停追高 ───
    if "price" in available_sources:
        if consecutive_limits is None:
            consecutive_limits = _get_consecutive_limits(ts_code)
        if consecutive_limits >= 3 and is_bullish:
            verdict.rules_hit.append(MathRuleHit(
                rule="CONSECUTIVE_LIMITS_RISK", value=consecutive_limits, signed_weight=-1.0,
                source_required=["price"], description=f"连板{consecutive_limits}板追高"
            ))
            verdict.severity = max(verdict.severity, 3)
    else:
        verdict.rules_skipped.append("CONSECUTIVE_LIMITS")

    # ─── Rule 4: 情绪过热 ───
    if "price" in available_sources:
        if market_limit_ups is None:
            market_limit_ups = _get_market_limit_up_count()
        if market_limit_ups > 120 and is_bullish:
            verdict.rules_hit.append(MathRuleHit(
                rule="MARKET_OVERHEATED", value=market_limit_ups, signed_weight=-0.3,
                source_required=["price"], description=f"全市场涨停{market_limit_ups}家过热"
            ))
            verdict.severity = max(verdict.severity, 1)

    # ─── Rule 5/6: KPL 盘口与主力 ───
    if "kpl" in available_sources:
        try:
            from kpl_stock_xray import xray_stock
            xr = xray_stock(ts_code.split('.')[0])
            
            pankou = xr.get('pankou', {})
            bs_ratio = pankou.get('bs_ratio', 1.0)
            if bs_ratio < 0.3 and is_bullish:
                verdict.rules_hit.append(MathRuleHit(
                    rule="KPL_SELLING_PRESSURE", value=bs_ratio, signed_weight=-0.5,
                    source_required=["kpl"], description=f"买卖比{bs_ratio:.1f}卖压碾压"
                ))
                verdict.severity = max(verdict.severity, 1)

            trend = xr.get('trend', {})
            mflow = xr.get('main_flow', {})
            chg = trend.get('change_pct', 0)
            flow_score = mflow.get('score', 50)
            if chg > 1.0 and flow_score <= 20 and is_bullish:
                verdict.rules_hit.append(MathRuleHit(
                    rule="KPL_PRICE_UP_FLOW_OUT", value=flow_score, signed_weight=-0.8,
                    source_required=["kpl"], description=f"价涨{chg:+.1f}%主力流出"
                ))
                verdict.severity = max(verdict.severity, 2)
        except Exception:
            verdict.rules_skipped.append("KPL")
    else:
        verdict.rules_skipped.append("KPL")

    # ─── 降级处理 ───
    if verdict.degraded and verdict.severity >= 3:
        verdict.severity = 2  # 降级时不出硬否决
        
    if verdict.advisory_only:
        verdict.severity = 0
        verdict.verdict = "PASS"
    elif verdict.severity >= 3:
        verdict.verdict = "BLOCK"
    elif verdict.severity >= 1:
        verdict.verdict = "WARN"
    else:
        verdict.verdict = "PASS"

    return verdict

def math_veto(
    ts_code: str,
    ai_verdict: str,
    trigger_text: str = "",
    rsi: float = None,
    volume_ratio: float = None,
    consecutive_limits: int = None,
    market_limit_ups: int = None,
) -> VetoResult:
    """
    兼容老版本的入口。内部调用 evaluate_candidate
    """
    result = VetoResult(original_verdict=ai_verdict, annotated_verdict=ai_verdict)
    is_bullish = _is_bullish_verdict(ai_verdict)
    
    import re
    pct_match = re.search(r'[+](\d+\.?\d*)%', trigger_text)
    trigger_pct = float(pct_match.group(1)) if pct_match else 0
    
    available_sources = ["price"]
    try:
        from kpl_stock_xray import xray_stock
        available_sources.append("kpl")
    except ImportError:
        pass
        
    verdict = evaluate_candidate(
        ts_code=ts_code,
        is_bullish=is_bullish,
        available_sources=available_sources,
        trigger_pct=trigger_pct,
        rsi=rsi,
        volume_ratio=volume_ratio,
        consecutive_limits=consecutive_limits,
        market_limit_ups=market_limit_ups
    )
    
    if verdict.severity >= 3:
        result.vetoed = True
        
    for hit in verdict.rules_hit:
        desc = hit.description
        if hit.rule.startswith("RSI_OVERBOUGHT"):
            result.warnings.append(f"⚖️ {desc} 区间，加仓风险偏高")
            result.veto_reasons.append("RSI超买")
            if hit.rule.endswith("EXTREME"):
                result.downgraded_to = "HOLD"
                result.annotated_verdict = (
                    f"🚫 [数学硬否决·{desc}] AI 加仓建议被拦截，强制降级为 HOLD\\n"
                    f"原始判断: {ai_verdict}"
                )
        elif hit.rule.startswith("MULTI_TF_DIVERGENCE"):
            result.warnings.append(f"⚖️ {desc}")
            result.veto_reasons.append("多周期量价背离")
        elif hit.rule == "VOLUME_DIVERGENCE":
            result.warnings.append(f"⚖️ {desc}")
            result.veto_reasons.append("量价背离")
        elif hit.rule == "CONSECUTIVE_LIMITS_RISK":
            result.veto_reasons.append(f"{desc}禁区")
            result.annotated_verdict = (
                f"🚫 [数学否决·{desc}禁区] AI加仓建议被否决\\n"
                f"原始判断: {ai_verdict}"
            )
        elif hit.rule == "MARKET_OVERHEATED":
            result.warnings.append(f"⚖️ {desc}，追高需谨慎")
            result.veto_reasons.append("市场情绪过热")
        elif hit.rule == "KPL_SELLING_PRESSURE":
            result.warnings.append(f"⚖️ 盘口卖压碾压({desc})，加仓风险高")
            result.veto_reasons.append("盘口卖压碾压")
        elif hit.rule == "KPL_PRICE_UP_FLOW_OUT":
            result.warnings.append(f"🚨 {desc}! 疑似拉高出货")
            result.veto_reasons.append("价涨主力出")
            result.downgraded_to = "HOLD"

    return result
