#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_microstructure_factors.py — V32 微观因子与封板概率模型
============================================================
目的:
  在 V31 已有的"机构评分 + 因子评分 + KPL评分"三维度之上,
  加入纯微观结构维度,专门预测:
    1. 封板成功率 (Limit-Up Probability, LUPM)
    2. 次日隔夜溢价率 (Overnight Premium Score)

V31 痛点:
  - apply_kaipanla_boost 中的 KPL 评分基于"红球净额 + 主动买占比",
    是粗粒度的资金感知,但对"换手节奏"和"封板压强"完全无刻画
  - 短线 T+1 候选股(catalyst_hunter)的真正胜负手是封板概率,
    而非传统机构评分

V32 三因子 + 一个组合输出:
  1. TAR  — Turnover Acceleration Ratio
     最近 30min 换手 / 前 30min 换手, 配合日总换手相对均值的 sigmoid 修正
     高 TAR + 高日换手 → 健康放量,封板概率高

  2. FCR  — Float-Capacity Ratio (竞价量 / 流通盘)
     对数正态分布,有最优区间(约 0.8% 流通盘),太低无人关注、太高高开低走

  3. SPI  — Seal Pressure Index
     封单量 / 近5min成交量,衰减开板次数后得到"实封压强"

  组合输出:
     limit_up_prob = sigmoid(逻辑回归(TAR, FCR, SPI))
     overnight_premium_score = f(封板时刻, 板上换手率)

接入位置 (推荐三段叠加):
  A. stock_pipeline.filter_and_rank 之前:
     新增 apply_lupm_score()  → 写入 lupm_score (0~100)
     filter_and_rank 中给 kpl_score 同等权重 0.10
  B. yoga_brain_v3 早盘决策时,把 LUPM 高分股的 confidence + 1
  C. catalyst_hunter (S7) 候选可单独按 LUPM 排序

数据来源 (按优先级降级):
  1. KPL get_red_ball() 红球大单分时
  2. KPL get_l2_big_orders() L2 大单
  3. KPL get_auction_bid() 竞价数据
  4. Tushare daily / daily_basic 兜底

CLI:
  python3 yoga_microstructure_factors.py test            # 自测
  python3 yoga_microstructure_factors.py demo 600519.SH  # 单股演示
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import math
import logging
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("YOGA_LUPM")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][LUPM] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  配置
# ════════════════════════════════════════════════════════════

DEFAULT_CONFIG = {
    # TAR 参数
    "tar_alpha": 5.0,                # sigmoid 陡峭度
    "tar_window_minutes": 30,        # 主对比窗口

    # FCR 参数 (经验最优区间)
    "fcr_mu_log": math.log(0.008),   # ln(0.008) ≈ -4.83 → 0.8% 流通盘
    "fcr_sigma": 0.6,                # 对数标准差

    # SPI 参数
    "spi_open_decay": 0.30,          # 每开板一次衰减系数

    # 综合 LUPM 的逻辑回归参数 (需要后续用 truth_recorder 数据校准)
    "lupm_intercept": -2.5,
    "lupm_w_tar": 0.80,
    "lupm_w_fcr": 1.50,
    "lupm_w_spi": 0.60,

    # 隔夜溢价
    "overnight_seal_weight": 1.0,
    "overnight_post_seal_penalty": 2.0,

    # 数据接入
    "use_kpl": True,
    "use_tushare_fallback": True,

    # 缓存
    "cache_dir": os.path.join(BASE_PATH, "track", "lupm_cache"),
    "cache_ttl_seconds": 180,
}

SNAPSHOT_META_KEYS = {
    "ts_code",
    "name",
    "collected_at",
    "source",
}


def _today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def _snapshot_file(day: Optional[str] = None) -> str:
    cache_dir = DEFAULT_CONFIG["cache_dir"]
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, f"micro_snapshot_{day or _today_compact()}.json")


def _read_snapshot_store(day: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    path = _snapshot_file(day)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_snapshot_store(store: Dict[str, Dict[str, Any]], day: Optional[str] = None) -> None:
    path = _snapshot_file(day)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(store, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _is_missing_snapshot_value(value: Any) -> bool:
    if value is None:
        return True
    if value == "":
        return True
    return False


def _snapshot_has_data(payload: Dict[str, Any]) -> bool:
    for key, value in payload.items():
        if key in SNAPSHOT_META_KEYS:
            continue
        if key == "is_limit_up":
            if value:
                return True
            continue
        if not _is_missing_snapshot_value(value):
            return True
    return False


def _snapshot_payload_from_stock(snap: "StockMicroSnapshot") -> Dict[str, Any]:
    return {
        "ts_code": snap.ts_code,
        "name": snap.name,
        "turnover_rate_day": snap.turnover_rate_day,
        "turnover_rate_30min_recent": snap.turnover_rate_30min_recent,
        "turnover_rate_30min_prev": snap.turnover_rate_30min_prev,
        "turnover_rate_hist_mean": snap.turnover_rate_hist_mean,
        "turnover_rate_hist_std": snap.turnover_rate_hist_std,
        "float_share_volume": snap.float_share_volume,
        "auction_volume": snap.auction_volume,
        "seal_buy_qty": snap.seal_buy_qty,
        "vol_5min_pre_seal": snap.vol_5min_pre_seal,
        "open_count_today": snap.open_count_today,
        "is_limit_up": snap.is_limit_up,
        "seal_minutes_to_close": snap.seal_minutes_to_close,
        "close": snap.close,
        "pct_chg": snap.pct_chg,
        "volume_ratio": snap.volume_ratio,
        "is_prev_zt": snap.is_prev_zt,
    }


def _apply_snapshot_payload(snap: "StockMicroSnapshot", payload: Dict[str, Any]) -> None:
    for field_name in (
        "name",
        "turnover_rate_day",
        "turnover_rate_30min_recent",
        "turnover_rate_30min_prev",
        "turnover_rate_hist_mean",
        "turnover_rate_hist_std",
        "float_share_volume",
        "auction_volume",
        "seal_buy_qty",
        "vol_5min_pre_seal",
        "open_count_today",
        "is_limit_up",
        "seal_minutes_to_close",
        "close",
        "pct_chg",
        "volume_ratio",
        "is_prev_zt",
    ):
        if field_name not in payload:
            continue
        current_value = getattr(snap, field_name)
        incoming_value = payload.get(field_name)
        if field_name in ("is_limit_up", "is_prev_zt"):
            if incoming_value:
                setattr(snap, field_name, bool(incoming_value))
            continue
        if _is_missing_snapshot_value(current_value) and not _is_missing_snapshot_value(incoming_value):
            setattr(snap, field_name, incoming_value)


def load_intraday_micro_snapshot(ts_code: str, day: Optional[str] = None) -> Optional[Dict[str, Any]]:
    record = _read_snapshot_store(day).get(ts_code)
    return record if isinstance(record, dict) else None


def save_intraday_micro_snapshot(
    ts_code: str,
    payload: Dict[str, Any],
    source: str,
    day: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    base_payload = {"ts_code": ts_code, **payload}
    if not _snapshot_has_data(base_payload):
        return None

    store = _read_snapshot_store(day)
    existing = store.get(ts_code, {}) if isinstance(store.get(ts_code), dict) else {}
    merged = dict(existing)
    for key, value in base_payload.items():
        if key == "is_limit_up":
            merged[key] = bool(existing.get(key) or value)
            continue
        if key == "is_prev_zt":
            merged[key] = bool(existing.get(key) or value)
            continue
        if not _is_missing_snapshot_value(value):
            merged[key] = value
    merged["ts_code"] = ts_code
    merged["collected_at"] = datetime.now().isoformat()
    merged["source"] = source
    store[ts_code] = merged
    _write_snapshot_store(store, day)
    return merged


def build_intraday_micro_snapshot(
    kpl: Any,
    ts_code: str,
    name: str = "",
    limit_up_pool: Optional[Dict[str, Any]] = None,
    limitup_performance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    snap = StockMicroSnapshot(ts_code=ts_code, name=name)
    stock_id = ts_code.split(".")[0]

    try:
        rb = kpl.get_red_ball(stock_id)
        if rb and isinstance(rb.get("trend"), list) and len(rb["trend"]) >= 2:
            MicroDataCollector._fill_from_redball_trend(snap, rb["trend"])
    except Exception:
        pass

    try:
        pool = limit_up_pool if limit_up_pool is not None else kpl.get_limit_up_pool()
        MicroDataCollector._fill_seal_from_pool(snap, pool, stock_id)
    except Exception:
        pass

    try:
        perf = limitup_performance if limitup_performance is not None else kpl.get_limitup_performance()
        MicroDataCollector._fill_seal_from_performance(snap, perf, stock_id)
    except Exception:
        pass

    try:
        au = kpl.get_auction_bid(stock_id)
        if au and isinstance(au.get("bid"), list):
            MicroDataCollector._fill_auction(snap, au)
    except Exception:
        pass

    payload = _snapshot_payload_from_stock(snap)
    return payload if _snapshot_has_data(payload) else {}


# ════════════════════════════════════════════════════════════
#  数据结构
# ════════════════════════════════════════════════════════════

@dataclass
class StockMicroSnapshot:
    """单股微观快照 (从各数据源汇总)"""
    ts_code: str
    name: str = ""

    # 当日累计/分时
    turnover_rate_day: Optional[float] = None       # 当日总换手 (%)
    turnover_rate_30min_recent: Optional[float] = None
    turnover_rate_30min_prev: Optional[float] = None

    # 历史均值
    turnover_rate_hist_mean: Optional[float] = None  # 20 日均换手 (%)
    turnover_rate_hist_std: Optional[float] = None

    # 流通盘和竞价
    float_share_volume: Optional[float] = None       # 流通股(股)
    auction_volume: Optional[float] = None           # 竞价成交量(股)

    # 封单与开板
    seal_buy_qty: Optional[float] = None             # 涨停封单量
    vol_5min_pre_seal: Optional[float] = None        # 封板前 5 分钟成交量
    open_count_today: Optional[int] = None           # 当日开板次数
    is_limit_up: bool = False
    seal_minutes_to_close: Optional[float] = None    # 封板时刻距离收盘的分钟数

    # 基础价格信息
    close: Optional[float] = None
    pct_chg: Optional[float] = None
    volume_ratio: Optional[float] = None
    is_prev_zt: bool = False
    snapshot_source: str = ""
    snapshot_collected_at: str = ""

    @classmethod
    def from_pipeline_extras(cls, ts_code: str, extras: Dict[str, Any]) -> "StockMicroSnapshot":
        """从 stock_pipeline 的 extras 字典构造(尽力而为)"""
        auction_volume = extras.get("auction_volume")
        if auction_volume is None and extras.get("auction_amount_wan") is not None:
            try:
                auction_volume = float(extras.get("auction_amount_wan") or 0) * 10_000
            except (TypeError, ValueError):
                auction_volume = None
        return cls(
            ts_code=ts_code,
            name=extras.get("name", ""),
            turnover_rate_day=extras.get("turnover_rate"),
            turnover_rate_30min_recent=extras.get("turnover_rate_30min_recent"),
            turnover_rate_30min_prev=extras.get("turnover_rate_30min_prev"),
            turnover_rate_hist_mean=extras.get("turnover_rate_hist_mean"),
            turnover_rate_hist_std=extras.get("turnover_rate_hist_std"),
            float_share_volume=extras.get("float_share_volume"),
            auction_volume=auction_volume,
            seal_buy_qty=extras.get("seal_buy_qty"),
            vol_5min_pre_seal=extras.get("vol_5min_pre_seal"),
            open_count_today=extras.get("open_count_today"),
            is_limit_up=bool(extras.get("is_limit_up", False)),
            seal_minutes_to_close=extras.get("seal_minutes_to_close"),
            close=extras.get("close"),
            pct_chg=extras.get("pct_chg"),
            volume_ratio=extras.get("volume_ratio"),
            is_prev_zt=bool(extras.get("is_prev_zt", False)),
        )


@dataclass
class LUPMReport:
    ts_code: str
    name: str = ""
    tar: float = 0.0
    fcr_score: float = 0.0
    spi: float = 0.0
    limit_up_prob: float = 0.0          # 0~1
    lupm_score: float = 0.0             # 0~100, limit_up_prob * 100 经过校准
    overnight_premium_score: float = 0.0
    components: Dict[str, Any] = field(default_factory=dict)
    data_quality: float = 1.0           # 0~1, 缺数据越多越低
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ════════════════════════════════════════════════════════════
#  纯数学计算 (核心)
# ════════════════════════════════════════════════════════════

class LUPMCalculator:
    """纯静态计算器,所有方法都不依赖外部数据,便于单元测试"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.cfg = {**DEFAULT_CONFIG, **(config or {})}

    # ─── 因子 1: TAR ─────────────────────────────────────

    def compute_tar(
        self,
        turnover_30min_recent: Optional[float],
        turnover_30min_prev: Optional[float],
        turnover_day: Optional[float],
        hist_mean: Optional[float],
    ) -> Tuple[float, Dict[str, Any]]:
        """
        TAR_t = (TR[t-30, t] / TR[t-60, t-30])
                * sigmoid(alpha * (TR_day - μ_hist))
        缺数据时退化为 1.0 (中性),保证不阻塞下游。
        """
        detail: Dict[str, Any] = {"available": True}
        if not turnover_30min_recent or not turnover_30min_prev or turnover_30min_prev <= 1e-6:
            detail["available"] = False
            detail["reason"] = "missing_30min"
            return 1.0, detail

        ratio = turnover_30min_recent / turnover_30min_prev

        if turnover_day is not None and hist_mean is not None and hist_mean > 0:
            sig_input = self.cfg["tar_alpha"] * (turnover_day / hist_mean - 1.0)
            sig = 1.0 / (1.0 + math.exp(-sig_input))
        else:
            sig = 0.5
            detail["sigmoid_default"] = True

        tar = ratio * sig
        detail.update({
            "ratio_30min": round(ratio, 3),
            "sigmoid_factor": round(sig, 3),
            "tar": round(tar, 3),
        })
        return tar, detail

    # ─── 因子 2: FCR ─────────────────────────────────────

    def compute_fcr_score(
        self,
        auction_volume: Optional[float],
        float_share_volume: Optional[float],
    ) -> Tuple[float, Dict[str, Any]]:
        """
        Score_FCR = exp( - (ln(FCR) - μ*)² / (2σ*²) )
        高斯响应,中心在 ln(0.008),0.8% 流通盘
        """
        detail: Dict[str, Any] = {}
        if not auction_volume or not float_share_volume or float_share_volume <= 0:
            detail["available"] = False
            detail["reason"] = "missing_fcr_inputs"
            return 0.0, detail

        if auction_volume <= 0:
            detail["available"] = False
            detail["reason"] = "auction_volume_zero"
            return 0.0, detail

        fcr = auction_volume / float_share_volume
        ln_fcr = math.log(fcr + 1e-9)
        mu = self.cfg["fcr_mu_log"]
        sigma = self.cfg["fcr_sigma"]
        score = math.exp(-((ln_fcr - mu) ** 2) / (2 * sigma ** 2))

        detail.update({
            "available": True,
            "fcr_pct": round(fcr * 100, 4),
            "ln_fcr": round(ln_fcr, 4),
            "score": round(score, 4),
            "is_optimal_zone": 0.003 <= fcr <= 0.018,
        })
        return score, detail

    # ─── 因子 3: SPI ─────────────────────────────────────

    def compute_spi(
        self,
        seal_buy_qty: Optional[float],
        vol_5min: Optional[float],
        open_count: Optional[int],
    ) -> Tuple[float, Dict[str, Any]]:
        """
        SPI = (seal / vol_5min) * (1 - decay * open_count)+
        seal_buy_qty: 当前封单量(股); vol_5min: 近 5min 成交量
        """
        detail: Dict[str, Any] = {}
        if not seal_buy_qty or not vol_5min or vol_5min <= 0:
            detail["available"] = False
            detail["reason"] = "missing_spi_inputs"
            return 0.0, detail
        raw = seal_buy_qty / vol_5min
        decay = max(0.0, 1.0 - self.cfg["spi_open_decay"] * (open_count or 0))
        spi = raw * decay
        detail.update({
            "available": True,
            "raw_ratio": round(raw, 3),
            "decay_factor": round(decay, 3),
            "open_count": int(open_count or 0),
            "spi": round(spi, 3),
        })
        return spi, detail

    def compute_spi_proxy(
        self,
        pct_chg: Optional[float],
        turnover_day: Optional[float],
        hist_mean: Optional[float],
        volume_ratio: Optional[float],
        fcr_score: float,
    ) -> Tuple[float, Dict[str, Any]]:
        """
        对未封板但强势的票给一个晚间预判版 SPI。
        只在近涨停/高量比/高换手加速时启用，避免把普通票伪装成高质量。
        """
        detail: Dict[str, Any] = {"available": False, "proxy": True, "mode": "none"}

        pct_ready = pct_chg is not None and pct_chg >= 7.0
        vol_ready = volume_ratio is not None and volume_ratio >= 1.8
        turnover_ready = (
            turnover_day is not None
            and hist_mean is not None
            and hist_mean > 0
            and turnover_day / hist_mean >= 1.6
        )
        fcr_ready = fcr_score >= 0.25

        strong_signals = sum(1 for flag in (pct_ready, vol_ready, turnover_ready, fcr_ready) if flag)
        if strong_signals < 2:
            detail["reason"] = "not_limit_up_no_proxy_signal"
            return 0.0, detail

        pct_factor = 0.0
        if pct_chg is not None:
            pct_factor = max(0.0, min(1.0, (pct_chg - 5.0) / 5.0))

        turnover_factor = 0.0
        if turnover_day is not None and hist_mean is not None and hist_mean > 0:
            turnover_factor = max(0.0, min(1.0, (turnover_day / hist_mean - 1.0) / 2.0))

        volume_factor = 0.0
        if volume_ratio is not None:
            volume_factor = max(0.0, min(1.0, (volume_ratio - 1.0) / 2.0))

        proxy_score = (
            0.35 * max(0.0, min(1.0, fcr_score))
            + 0.25 * pct_factor
            + 0.20 * turnover_factor
            + 0.20 * volume_factor
        ) * 2.0
        proxy_score = max(0.0, proxy_score)

        detail.update({
            "available": True,
            "mode": "near_limit",
            "pct_factor": round(pct_factor, 3),
            "turnover_factor": round(turnover_factor, 3),
            "volume_factor": round(volume_factor, 3),
            "strong_signals": strong_signals,
            "spi_proxy": round(proxy_score, 3),
        })
        return proxy_score, detail

    # ─── 综合: 封板概率 ─────────────────────────────────

    def compute_limit_up_prob(
        self,
        tar: float,
        fcr_score: float,
        spi: float,
    ) -> float:
        """
        logistic 融合,目前权重为经验值,需后续用 truth_recorder 校准。
        """
        cfg = self.cfg
        logit = (
            cfg["lupm_intercept"]
            + cfg["lupm_w_tar"] * math.log1p(max(0.0, tar))
            + cfg["lupm_w_fcr"] * fcr_score
            + cfg["lupm_w_spi"] * math.log1p(max(0.0, spi))
        )
        prob = 1.0 / (1.0 + math.exp(-logit))
        return prob

    # ─── 隔夜溢价分 ─────────────────────────────────────

    def compute_overnight_score(
        self,
        seal_minutes_to_close: Optional[float],
        post_seal_turnover_pct: Optional[float],
        is_limit_up: bool,
    ) -> Tuple[float, Dict[str, Any]]:
        """
        OvernightScore = f(封板时长, 板上换手率)
        """
        detail: Dict[str, Any] = {"available": False}
        if not is_limit_up:
            return 0.0, {"reason": "not_limit_up"}
        if seal_minutes_to_close is None:
            return 0.0, {"reason": "missing_seal_time"}

        post_t = post_seal_turnover_pct if post_seal_turnover_pct is not None else 0.5
        post_t = max(0.0, min(1.0, post_t))

        seal_factor = math.log1p(max(0.0, seal_minutes_to_close)) * self.cfg["overnight_seal_weight"]
        churn_penalty = (1.0 - post_t) ** self.cfg["overnight_post_seal_penalty"]
        score = seal_factor * churn_penalty
        normalized = min(1.0, score / 5.5)

        detail = {
            "available": True,
            "seal_minutes_to_close": float(seal_minutes_to_close),
            "post_seal_turnover": round(post_t, 4),
            "seal_factor": round(seal_factor, 3),
            "churn_penalty": round(churn_penalty, 3),
            "raw_score": round(score, 3),
            "normalized": round(normalized, 3),
        }
        return normalized, detail

    # ─── 主入口 ─────────────────────────────────────────

    def evaluate(self, snap: StockMicroSnapshot) -> LUPMReport:
        tar, tar_d = self.compute_tar(
            snap.turnover_rate_30min_recent,
            snap.turnover_rate_30min_prev,
            snap.turnover_rate_day,
            snap.turnover_rate_hist_mean,
        )
        fcr, fcr_d = self.compute_fcr_score(
            snap.auction_volume,
            snap.float_share_volume,
        )
        spi, spi_d = self.compute_spi(
            snap.seal_buy_qty,
            snap.vol_5min_pre_seal,
            snap.open_count_today,
        )
        if not spi_d.get("available", False) and not snap.is_limit_up:
            spi, spi_d = self.compute_spi_proxy(
                snap.pct_chg,
                snap.turnover_rate_day,
                snap.turnover_rate_hist_mean,
                snap.volume_ratio,
                fcr,
            )
        if spi_d.get("available", False) and "mode" not in spi_d:
            spi_d["mode"] = "limit_up"

        prob = self.compute_limit_up_prob(tar, fcr, spi)
        ov_score, ov_d = self.compute_overnight_score(
            snap.seal_minutes_to_close,
            None,
            snap.is_limit_up,
        )

        quality_mode = "full_limit_up" if snap.is_limit_up else "swing_non_limit"
        if snap.is_limit_up or spi_d.get("mode") == "near_limit":
            avail = [
                tar_d.get("available", False),
                fcr_d.get("available", False),
                spi_d.get("available", False),
            ]
            quality_denominator = 3.0
        else:
            avail = [
                tar_d.get("available", False),
                fcr_d.get("available", False),
            ]
            quality_denominator = 2.0
        data_quality = round(sum(1 for x in avail if x) / quality_denominator, 2)

        raw_score = prob * 100
        lupm_score = raw_score * data_quality + 50.0 * (1.0 - data_quality)

        return LUPMReport(
            ts_code=snap.ts_code,
            name=snap.name,
            tar=round(tar, 3),
            fcr_score=round(fcr, 3),
            spi=round(spi, 3),
            limit_up_prob=round(prob, 4),
            lupm_score=round(lupm_score, 2),
            overnight_premium_score=round(ov_score, 4),
            components={
                "tar": tar_d,
                "fcr": fcr_d,
                "spi": spi_d,
                "overnight": ov_d,
                "snapshot": {
                    "source": snap.snapshot_source,
                    "collected_at": snap.snapshot_collected_at,
                },
                "quality_mode": quality_mode,
            },
            data_quality=data_quality,
        )


# ════════════════════════════════════════════════════════════
#  数据采集 (从 KPL/Tushare 拼凑微观快照)
# ════════════════════════════════════════════════════════════

class MicroDataCollector:
    """
    从已有数据源构造 StockMicroSnapshot
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.cfg = {**DEFAULT_CONFIG, **(config or {})}
        self._kpl = None
        self._ts_pro = None

    def _get_kpl(self):
        if not self.cfg.get("use_kpl"):
            return None
        if self._kpl is None:
            try:
                from kaipanla_client import get_client
                self._kpl = get_client()
            except Exception as e:
                logger.warning(f"KPL 客户端不可用,降级: {e}")
                self._kpl = False
        return self._kpl if self._kpl is not False else None

    def _get_tushare(self):
        if not self.cfg.get("use_tushare_fallback"):
            return None
        if self._ts_pro is None:
            try:
                import tushare as ts
                from jaeger_core import get_config
                token = get_config("tushare_token", "")
                if not token:
                    raise RuntimeError("missing tushare_token")
                ts.set_token(token)
                self._ts_pro = ts.pro_api()
            except Exception as e:
                logger.warning(f"Tushare 不可用,降级: {e}")
                self._ts_pro = False
        return self._ts_pro if self._ts_pro is not False else None

    def collect(self, ts_code: str, base_extras: Optional[Dict[str, Any]] = None) -> StockMicroSnapshot:
        snap = StockMicroSnapshot(ts_code=ts_code, name=(base_extras or {}).get("name", ""))
        if base_extras:
            snap = StockMicroSnapshot.from_pipeline_extras(ts_code, base_extras)
        cached_snapshot = load_intraday_micro_snapshot(ts_code)
        if cached_snapshot:
            _apply_snapshot_payload(snap, cached_snapshot)
            snap.snapshot_source = "cache"
            snap.snapshot_collected_at = str(cached_snapshot.get("collected_at", "") or "")

        stock_id = ts_code.split(".")[0]

        kpl = self._get_kpl()
        if kpl:
            live_snapshot = build_intraday_micro_snapshot(kpl, ts_code, name=snap.name)
            if live_snapshot:
                _apply_snapshot_payload(snap, live_snapshot)
                saved_snapshot = save_intraday_micro_snapshot(ts_code, live_snapshot, source="nightly_lupm")
                if saved_snapshot:
                    snap.snapshot_source = "cache+kpl_live" if cached_snapshot else "kpl_live"
                    snap.snapshot_collected_at = str(saved_snapshot.get("collected_at", "") or snap.snapshot_collected_at)

        pro = self._get_tushare()
        if pro:
            try:
                self._fill_from_tushare(snap, pro)
            except Exception: pass

        enriched_snapshot = _snapshot_payload_from_stock(snap)
        if _snapshot_has_data(enriched_snapshot):
            saved_snapshot = save_intraday_micro_snapshot(ts_code, enriched_snapshot, source="nightly_lupm_enriched")
            if saved_snapshot:
                source_parts = [part for part in snap.snapshot_source.split("+") if part]
                if "tushare" not in source_parts:
                    source_parts.append("tushare")
                snap.snapshot_source = "+".join(source_parts) if source_parts else "tushare"
                snap.snapshot_collected_at = str(saved_snapshot.get("collected_at", "") or snap.snapshot_collected_at)

        return snap

    @staticmethod
    def _fill_from_redball_trend(snap: StockMicroSnapshot, trend: List[Any]):
        if len(trend) < 4: return
        n = len(trend)
        last30 = trend[max(0, n - 30):]
        prev30 = trend[max(0, n - 60):max(0, n - 30)]

        def _sum_amount(frames: List[Any]) -> float:
            total = 0.0
            for f in frames:
                if isinstance(f, list) and len(f) >= 5:
                    try: total += float(f[3] or 0) + float(f[4] or 0)
                    except: pass
            return total

        amt_recent = _sum_amount(last30)
        amt_prev = _sum_amount(prev30)
        amt_day = _sum_amount(trend)

        if amt_prev > 0:
            snap.turnover_rate_30min_recent = amt_recent / 1e8
            snap.turnover_rate_30min_prev = amt_prev / 1e8
        if amt_day > 0:
            snap.turnover_rate_day = amt_day / 1e8

    @staticmethod
    def _fill_seal_from_pool(snap: StockMicroSnapshot, pool: Optional[Dict[str, Any]], stock_id: str):
        if not pool or "info" not in pool: return
        for group in pool.get("info", []):
            items = group if isinstance(group, list) else []
            for item in items:
                if isinstance(item, list) and len(item) > 6 and str(item[0]) == stock_id:
                    MicroDataCollector._fill_limitup_row(snap, item)
                    return

    @staticmethod
    def _fill_seal_from_performance(snap: StockMicroSnapshot, perf: Optional[Dict[str, Any]], stock_id: str):
        if not perf or "info" not in perf:
            return
        for group in perf.get("info", []):
            items = group if isinstance(group, list) else []
            for item in items:
                if isinstance(item, list) and len(item) > 6 and str(item[0]) == stock_id:
                    MicroDataCollector._fill_limitup_row(snap, item)
                    return

    @staticmethod
    def _fill_limitup_row(snap: StockMicroSnapshot, item: List[Any]):
        snap.is_limit_up = True
        try:
            snap.seal_buy_qty = float(item[6] or 0)
        except Exception:
            pass
        try:
            snap.open_count_today = int(item[16] or 0)
        except Exception:
            pass
        try:
            seal_timestamp = int(item[4] or 0)
            if seal_timestamp > 0:
                dt = datetime.fromtimestamp(seal_timestamp)
                close_dt = dt.replace(hour=15, minute=0, second=0, microsecond=0)
                snap.seal_minutes_to_close = max(0.0, (close_dt - dt).total_seconds() / 60.0)
                if snap.vol_5min_pre_seal is None and dt.hour >= 9 and dt.minute >= 30 and len(item) > 11:
                    total_amount = float(item[11] or 0)
                    market_open = dt.replace(hour=9, minute=30, second=0, microsecond=0)
                    elapsed_minutes = max(1.0, (dt - market_open).total_seconds() / 60.0)
                    if total_amount > 0:
                        snap.vol_5min_pre_seal = total_amount / elapsed_minutes * 5.0
        except Exception:
            pass

    @staticmethod
    def _fill_auction(snap: StockMicroSnapshot, au: Dict[str, Any]):
        bid = au.get("bid", [])
        total_vol = 0.0
        for b in bid:
            try:
                if isinstance(b, dict):
                    total_vol += float(b.get("vol", b.get("v", 0)) or 0)
                elif isinstance(b, list) and len(b) >= 4:
                    total_vol += float(b[3] or 0)
            except:
                pass
        if total_vol > 0: snap.auction_volume = total_vol

    @staticmethod
    def _fill_from_tushare(snap: StockMicroSnapshot, pro):
        end = datetime.now().strftime("%Y%m%d")
        start = (datetime.now() - timedelta(days=40)).strftime("%Y%m%d")
        try:
            df = pro.daily_basic(ts_code=snap.ts_code, start_date=start, end_date=end, fields="ts_code,trade_date,turnover_rate,float_share,total_share")
            if df is None or df.empty: return
            df = df.sort_values("trade_date")
            latest = df.iloc[-1]
            try: snap.float_share_volume = float(latest.get("float_share") or 0) * 10_000
            except: pass
            recent20 = df.tail(20)["turnover_rate"].dropna().astype(float)
            if not recent20.empty:
                snap.turnover_rate_hist_mean = float(recent20.mean())
                snap.turnover_rate_hist_std = float(recent20.std() or 0)
            if snap.turnover_rate_day is None:
                try: snap.turnover_rate_day = float(latest.get("turnover_rate") or 0)
                except: pass
        except: pass


# ════════════════════════════════════════════════════════════
#  Pipeline 接入便捷函数
# ════════════════════════════════════════════════════════════

_collector: Optional[MicroDataCollector] = None
_calculator: Optional[LUPMCalculator] = None

def _get_collector() -> MicroDataCollector:
    global _collector
    if _collector is None: _collector = MicroDataCollector()
    return _collector

def _get_calculator() -> LUPMCalculator:
    global _calculator
    if _calculator is None: _calculator = LUPMCalculator()
    return _calculator

def evaluate_one(ts_code: str, base_extras: Optional[Dict[str, Any]] = None) -> LUPMReport:
    snap = _get_collector().collect(ts_code, base_extras)
    return _get_calculator().evaluate(snap)

def apply_lupm_to_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not candidates: return candidates
    boosted = 0
    veto_count = 0
    for c in candidates:
        ts_code = c.get("ts_code")
        if not ts_code:
            code = c.get("code", "")
            if code and len(code) == 6:
                ts_code = code + (".SH" if code.startswith(("6", "5")) else ".SZ")
        if not ts_code: continue
        try:
            report = evaluate_one(ts_code, c)
            c["lupm_score"] = report.lupm_score
            c["lupm_overnight"] = report.overnight_premium_score
            c["lupm_data_quality"] = report.data_quality
            c["lupm_snapshot_source"] = report.components.get("snapshot", {}).get("source", "")
            c["lupm_snapshot_collected_at"] = report.components.get("snapshot", {}).get("collected_at", "")
            c["lupm_quality_mode"] = report.components.get("quality_mode", "")
            c["lupm_spi_mode"] = report.components.get("spi", {}).get("mode", "none")
            c["lupm_factor_availability"] = {
                "tar": bool(report.components.get("tar", {}).get("available", False)),
                "fcr": bool(report.components.get("fcr", {}).get("available", False)),
                "spi": bool(report.components.get("spi", {}).get("available", False)),
            }
            c["lupm_factor_reasons"] = {
                "tar": report.components.get("tar", {}).get("reason", "ok"),
                "fcr": report.components.get("fcr", {}).get("reason", "ok"),
                "spi": report.components.get("spi", {}).get("reason", "ok"),
            }
            if report.data_quality >= 0.5:
                c["lupm_effective_score"] = report.lupm_score
                c["lupm_status"] = "usable"
            else:
                c["lupm_effective_score"] = None
                c["lupm_status"] = "low_quality"
            reasons: List[str] = []
            if report.data_quality < 0.5:
                reasons.append(f"LUPM数据不足({report.data_quality:.0%})")
            else:
                if report.lupm_score >= 70: reasons.append(f"封板概率高({report.limit_up_prob*100:.0f}%)")
                if report.tar > 1.5: reasons.append(f"TAR={report.tar:.2f}量能加速")
                if report.fcr_score > 0.7: reasons.append(f"FCR最优({report.components.get('fcr', {}).get('fcr_pct', '?')}%)")
                if report.spi > 1.5: reasons.append(f"SPI={report.spi:.1f}封板坚实")
                if report.overnight_premium_score > 0.6: reasons.append("隔夜溢价预期高")
                if report.lupm_score < 30:
                    reasons.append("⚠️封板概率偏低")
                    c["lupm_veto"] = True
                    veto_count += 1
            c["lupm_reasons"] = reasons
            if report.data_quality >= 0.5 and report.lupm_score >= 60: boosted += 1
        except Exception as e:
            logger.warning(f"{ts_code} LUPM 计算失败: {e}")
            continue
    logger.info(f"LUPM 已评估 {len(candidates)} 只 → 高分 {boosted} / 风险 {veto_count}")
    return candidates

def lupm_confidence_bonus(report: LUPMReport) -> int:
    """供 yoga_brain_v3 调用,返回 confidence 调整值(-2 ~ +2)"""
    if report.data_quality < 0.4:
        return 0
    if report.lupm_score >= 75:
        return +2
    if report.lupm_score >= 60:
        return +1
    if report.lupm_score <= 25:
        return -2
    if report.lupm_score <= 35:
        return -1
    return 0


def format_for_brain_prompt(report: LUPMReport) -> str:
    if report.data_quality < 0.3:
        return ""
    return (
        f"【LUPM封板模型】score={report.lupm_score:.0f}/100 | "
        f"封板概率{report.limit_up_prob*100:.1f}% | "
        f"TAR={report.tar:.2f} FCR={report.fcr_score:.2f} SPI={report.spi:.2f} | "
        f"数据质量{report.data_quality:.0%}"
    )


# ════════════════════════════════════════════════════════════
#  CLI / 自测
# ════════════════════════════════════════════════════════════

def _self_test():
    print("=" * 60)
    print("  YOGA LUPM 自测")
    print("=" * 60)

    calc = LUPMCalculator()

    samples = [
        ("理想强势板", StockMicroSnapshot(
            ts_code="TEST.001",
            name="理想强势板",
            turnover_rate_30min_recent=2.4,
            turnover_rate_30min_prev=1.0,
            turnover_rate_day=8.5,
            turnover_rate_hist_mean=4.0,
            float_share_volume=2.0e8,
            auction_volume=1.6e6,        # 占比 0.8% 流通盘
            seal_buy_qty=4.0e7,
            vol_5min_pre_seal=1.0e7,
            open_count_today=0,
            is_limit_up=True,
            seal_minutes_to_close=180,
        )),
        ("缩量一字板", StockMicroSnapshot(
            ts_code="TEST.002",
            name="缩量一字板",
            turnover_rate_30min_recent=0.5,
            turnover_rate_30min_prev=0.4,
            turnover_rate_day=1.2,
            turnover_rate_hist_mean=3.0,
            float_share_volume=1.5e8,
            auction_volume=3e4,           # 太少
            seal_buy_qty=3e7,
            vol_5min_pre_seal=2e6,
            open_count_today=0,
            is_limit_up=True,
            seal_minutes_to_close=235,
        )),
        ("高换手追涨虚封", StockMicroSnapshot(
            ts_code="TEST.003",
            name="虚封危险",
            turnover_rate_30min_recent=4.2,
            turnover_rate_30min_prev=4.5,
            turnover_rate_day=18.0,
            turnover_rate_hist_mean=5.0,
            float_share_volume=1.0e8,
            auction_volume=4.5e6,         # FCR 4.5% → 太高
            seal_buy_qty=8e6,
            vol_5min_pre_seal=2.5e7,
            open_count_today=2,
            is_limit_up=True,
            seal_minutes_to_close=20,
        )),
        ("健康放量未封", StockMicroSnapshot(
            ts_code="TEST.004",
            name="健康突破",
            turnover_rate_30min_recent=1.8,
            turnover_rate_30min_prev=0.9,
            turnover_rate_day=6.5,
            turnover_rate_hist_mean=3.2,
            float_share_volume=1.8e8,
            auction_volume=1.2e6,
            seal_buy_qty=None,
            vol_5min_pre_seal=None,
            open_count_today=0,
            is_limit_up=False,
            seal_minutes_to_close=None,
        )),
        ("数据极度缺失", StockMicroSnapshot(
            ts_code="TEST.005",
            name="缺数据",
            turnover_rate_day=2.0,
        )),
    ]
    for label, snap in samples:
        rep = calc.evaluate(snap)
        print(f"\n  📌 {label} ({snap.ts_code})")
        print(f"     TAR={rep.tar:.2f} FCR={rep.fcr_score:.2f} SPI={rep.spi:.2f}")
        print(f"     limit_up_prob={rep.limit_up_prob*100:.1f}% lupm_score={rep.lupm_score:.1f}")
        print(f"     overnight={rep.overnight_premium_score:.2f} dq={rep.data_quality}")
        print(f"     prompt: {format_for_brain_prompt(rep)}")
        print(f"     conf_bonus: {lupm_confidence_bonus(rep):+d}")


def _demo(ts_code: str):
    print(f"=== 真实数据演示: {ts_code} ===")
    rep = evaluate_one(ts_code)
    print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))


def main(argv: List[str]) -> int:
    if len(argv) < 2 or argv[1] == "test":
        _self_test()
        return 0
    if argv[1] == "demo":
        if len(argv) < 3:
            print("用法: yoga_microstructure_factors.py demo <ts_code>")
            return 1
        _demo(argv[2])
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
