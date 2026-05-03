#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_l2_divergence.py — V32 L2 资金背离与对倒识别
============================================================
目的:
  在 jaeger_live_sentry 与 Confluence HP-6 中,基于 KPL L2 大单 + 红球
  分时数据,构建四维资金背离矩阵,精准识别:
    - WASH_TRADE     : 主力对倒洗盘
    - PASSIVE_OUTFLOW: 被动卖盘承接(温和洗盘)
    - ACTIVE_DUMP    : 真出货 (一票否决)
    - HEALTHY        : 健康放量

V31 痛点:
  当前只看 net_money_delta(一阶指标),容易被对倒欺骗:
  庄家用相同量的大买大卖在 30 秒内对敲,净额接近 0 但实际在出货。

V32 方案 — 四维矩阵:
  1. BOPD (Big Order Price Divergence):
     大单是否真的推动了价格 (主动 vs 出货的关键)
  2. VPIN (Volume Sync Probability of Informed Trading):
     学术界标准的"知情交易"识别指标
  3. WTS (Wash Trade Suspicion):
     对倒嫌疑度 — 对称大单 + 价格几乎不动
  4. POI (Passive Outflow Intensity):
     被动卖出占比 (温和洗盘 vs 主动砸盘)

接入 (推荐两种方式,二选一):
  A. 嵌入 jaeger_live_sentry:
     替换 detect_anomaly 中的 T1 瀑布杀阈值检测,改为
     调用 MoneyFlowDivergenceDetector + 标签判定。
  B. 作为 Confluence HP-6 的风险否决层:
     当 ACTIVE_DUMP 命中时,该候选股得分 *= 0 (硬否决)。

依赖:
  - 输入数据来自 KPL get_red_ball() 返回的 trend 字段
    (sentry 的 MicroFlowTracker.flow_history 已有完整历史)
  - 也可独立从 KPL get_l2_big_orders() 拉取
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import logging
import math
from collections import deque
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional

import numpy as np

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("YOGA_L2_DIV")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][L2_DIV] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  数据结构
# ════════════════════════════════════════════════════════════

@dataclass
class L2Tick:
    """L2 逐笔成交"""
    ts_ms: float           # epoch ms
    price: float
    qty: float             # 成交量(股)
    side: str              # 'B'(主动买) / 'S'(主动卖) / 'N'(中性)
    is_passive: bool = False  # 是否被动单(挂单被吃,从 KPL passiveBuy/PassiveSell 推断)


@dataclass
class DivergenceReport:
    bopd: float                # [-1, 1]
    vpin: float                # [0, 1]
    wts_count: int             # 对倒嫌疑次数
    poi: float                 # [0, 1]
    risk_label: str            # WASH_TRADE / ACTIVE_DUMP / PASSIVE_OUTFLOW / HEALTHY / UNKNOWN
    confidence: float          # [0, 1]
    samples: int               # 参与计算的 tick 数
    window_seconds: int
    detail: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def is_veto(self) -> bool:
        """ACTIVE_DUMP 触发硬否决"""
        return self.risk_label == "ACTIVE_DUMP" and self.confidence >= 0.6

    @property
    def severity(self) -> int:
        """0~3 严重度,供 Confluence 加权使用"""
        if self.risk_label == "ACTIVE_DUMP" and self.confidence >= 0.6:
            return 3
        if self.risk_label == "WASH_TRADE" and self.confidence >= 0.5:
            return 2
        if self.risk_label == "PASSIVE_OUTFLOW" and self.confidence >= 0.5:
            return 1
        return 0


# ════════════════════════════════════════════════════════════
#  主探测器
# ════════════════════════════════════════════════════════════

class MoneyFlowDivergenceDetector:
    """
    L2 资金背离探测器 (单只股票一个实例)

    使用方式 A — 实时 feed:
        det = MoneyFlowDivergenceDetector(window_seconds=300)
        for tick in stream:
            det.feed(tick)
        report = det.detect()

    使用方式 B — 从 sentry MicroFlowTracker 适配:
        report = build_from_micro_flow(tracker, ts_code)
    """

    def __init__(
        self,
        window_seconds: int = 300,
        big_order_threshold: float = 50_000,   # 单笔 ≥5 万股视为大单
        vpin_buckets: int = 50,
        wts_delta_ms: int = 2_000,              # 对倒时间窗
        wts_qty_eps: float = 0.10,              # 对倒量级容差
        wts_price_eta: float = 0.002,           # 对倒价格容差(0.2%)
    ):
        self.window_ms = int(window_seconds * 1000)
        self.window_seconds = window_seconds
        self.big = big_order_threshold
        self.vpin_buckets = max(2, int(vpin_buckets))
        self.wts_delta_ms = int(wts_delta_ms)
        self.wts_qty_eps = float(wts_qty_eps)
        self.wts_price_eta = float(wts_price_eta)
        self._ticks: Deque[L2Tick] = deque()

    # ─── ingest ──────────────────────────────────────────

    def feed(self, tick: L2Tick):
        self._ticks.append(tick)
        cutoff = tick.ts_ms - self.window_ms
        while self._ticks and self._ticks[0].ts_ms < cutoff:
            self._ticks.popleft()

    def feed_many(self, ticks: List[L2Tick]):
        for t in ticks:
            self.feed(t)

    def reset(self):
        self._ticks.clear()

    # ─── 四维计算 ────────────────────────────────────────

    def _bopd(self) -> float:
        """
        Big Order Price Divergence
        ∈ [-1, 1], 接近 1 = 大单真实推动价格上涨, 接近 -1 = 大单流向与价格相反
        """
        if len(self._ticks) < 2:
            return 0.0
        big = [t for t in self._ticks if t.qty >= self.big]
        if len(big) < 2:
            return 0.0
        num = 0.0
        denom = 0.0
        prev_price = big[0].price
        for t in big[1:]:
            sign = math.copysign(1.0, t.price - prev_price) if t.price != prev_price else 0.0
            # 对买单:期望价格涨 → +;对卖单:期望价格跌 → +(此处统一用方向乘 sign)
            side_dir = 1.0 if t.side == "B" else (-1.0 if t.side == "S" else 0.0)
            num += sign * side_dir * t.qty
            denom += t.qty
            prev_price = t.price
        return float(num / denom) if denom > 0 else 0.0

    def _vpin(self) -> float:
        """
        Volume-Synchronized PIN (Easley et al.)
        将成交量切成等量 bucket,每个 bucket 计算 |V_buy - V_sell| / total
        平均值越高 → 知情交易越多 / 单边压力越大
        """
        if not self._ticks:
            return 0.0
        total_vol = sum(t.qty for t in self._ticks)
        if total_vol <= 0:
            return 0.0
        bucket_size = total_vol / self.vpin_buckets
        if bucket_size <= 0:
            return 0.0
        buckets_b: List[float] = []
        buckets_s: List[float] = []
        cur_b = cur_s = cur_total = 0.0
        for t in self._ticks:
            if t.side == "B":
                cur_b += t.qty
            elif t.side == "S":
                cur_s += t.qty
            cur_total += t.qty
            while cur_total >= bucket_size and len(buckets_b) < self.vpin_buckets:
                ratio = bucket_size / cur_total if cur_total > 0 else 0
                add_b = cur_b * ratio
                add_s = cur_s * ratio
                buckets_b.append(add_b)
                buckets_s.append(add_s)
                cur_b -= add_b
                cur_s -= add_s
                cur_total -= bucket_size
        if not buckets_b:
            return 0.0
        diffs = [abs(b - s) / (b + s + 1e-9) for b, s in zip(buckets_b, buckets_s)]
        return float(np.mean(diffs))

    def _wts(self) -> int:
        """
        Wash Trade Suspicion
        在 wts_delta_ms 内出现一对方向相反、量级几乎相等、价格几乎不动的大单
        计为一次对倒嫌疑
        """
        ticks = list(self._ticks)
        n = len(ticks)
        if n < 2:
            return 0
        count = 0
        # 用滑窗扫描
        i = 0
        while i < n:
            ti = ticks[i]
            if ti.qty < self.big:
                i += 1
                continue
            j = i + 1
            while j < n and (ticks[j].ts_ms - ti.ts_ms) <= self.wts_delta_ms:
                tj = ticks[j]
                if tj.qty >= self.big and tj.side != ti.side and tj.side != "N":
                    qty_close = abs(ti.qty - tj.qty) / max(ti.qty, tj.qty) < self.wts_qty_eps
                    price_close = abs(tj.price - ti.price) / max(ti.price, 1e-9) < self.wts_price_eta
                    if qty_close and price_close:
                        count += 1
                        i = j  # 跳过这一对
                        break
                j += 1
            i += 1
        return count

    def _poi(self) -> float:
        """
        Passive Outflow Intensity
        卖单中被动单占比;高 → 温和洗盘;低 → 主动砸盘
        """
        passive_sell = sum(t.qty for t in self._ticks if t.side == "S" and t.is_passive)
        active_sell = sum(t.qty for t in self._ticks if t.side == "S" and not t.is_passive)
        denom = passive_sell + active_sell
        return float(passive_sell / denom) if denom > 0 else 0.5

    # ─── 综合判定 ───────────────────────────────────────

    def detect(self) -> DivergenceReport:
        if len(self._ticks) < 5:
            return DivergenceReport(
                bopd=0.0, vpin=0.0, wts_count=0, poi=0.5,
                risk_label="UNKNOWN", confidence=0.0,
                samples=len(self._ticks),
                window_seconds=self.window_seconds,
                detail={"reason": "samples_too_few"},
            )

        bopd = self._bopd()
        vpin = self._vpin()
        wts = self._wts()
        poi = self._poi()

        # 价格波动幅度
        prices = [t.price for t in self._ticks if t.price > 0]
        price_range_pct = 0.0
        price_trend_pct = 0.0
        if len(prices) >= 2:
            price_range_pct = (max(prices) - min(prices)) / max(min(prices), 1e-9)
            price_trend_pct = (prices[-1] - prices[0]) / max(prices[0], 1e-9)

        # 净主动方向(用于辅助判 ACTIVE_DUMP)
        active_buy_qty = sum(t.qty for t in self._ticks if t.side == "B" and not t.is_passive)
        active_sell_qty = sum(t.qty for t in self._ticks if t.side == "S" and not t.is_passive)
        net_active = (active_buy_qty - active_sell_qty) / max(active_buy_qty + active_sell_qty, 1)

        # ── 规则化判定 ──
        label = "HEALTHY"
        conf = 0.5

        # 1) WASH_TRADE 优先: 对称大单 + 价格窄幅横住。
        # BOPD 是方向一致性，买卖对敲也可能呈现高绝对值，不能作为排除条件。
        if wts >= 3 and abs(net_active) < 0.20 and price_range_pct < 0.01:
            label = "WASH_TRADE"
            conf = min(1.0, 0.45 + 0.12 * wts)
        # 2) PASSIVE_OUTFLOW: 卖盘为主但主要是被动卖出，优先区别于主动砸盘。
        elif poi >= 0.62 and net_active < -0.10:
            label = "PASSIVE_OUTFLOW"
            conf = min(1.0, 0.35 + 0.5 * poi + min(0.15, abs(net_active) * 0.08))
        # 3) ACTIVE_DUMP — 高 vpin + 主动卖主导 + 低被动卖承接 + 价格下行。
        elif vpin >= 0.35 and net_active < -0.25 and poi < 0.45 and (bopd > 0.15 or price_trend_pct < -0.003):
            label = "ACTIVE_DUMP"
            conf = min(1.0, 0.40 + 0.6 * vpin + abs(net_active) * 0.3)
        # 4) HEALTHY
        else:
            label = "HEALTHY"
            conf = max(0.4, min(1.0, 1.0 - max(vpin, abs(bopd))))

        return DivergenceReport(
            bopd=round(bopd, 4),
            vpin=round(vpin, 4),
            wts_count=int(wts),
            poi=round(poi, 4),
            risk_label=label,
            confidence=round(conf, 3),
            samples=len(self._ticks),
            window_seconds=self.window_seconds,
            detail={
                "price_range_pct": round(price_range_pct, 4),
                "price_trend_pct": round(price_trend_pct, 4),
                "net_active": round(net_active, 4),
                "active_buy_qty": int(active_buy_qty),
                "active_sell_qty": int(active_sell_qty),
            },
        )


# ════════════════════════════════════════════════════════════
#  与 sentry.MicroFlowTracker 的桥接
# ════════════════════════════════════════════════════════════

def build_ticks_from_redball_trend(trend: List[Any]) -> List[L2Tick]:
    """
    KPL get_red_ball() 返回的 trend 字段:
      [[时间字符串, 大单累计, 净额, 买额, 卖额, 买单数, 卖单数, ...], ...]
    我们近似拆解为 (B 单 + S 单) 两类 tick,粒度为分钟级。
    """
    ticks: List[L2Tick] = []
    base_ts = int(datetime.now().timestamp() * 1000)
    for i, frame in enumerate(trend or []):
        if not isinstance(frame, list) or len(frame) < 5:
            continue
        try:
            buy_amt = float(frame[3] or 0)
            sell_amt = float(frame[4] or 0)
            buy_n = float(frame[5] or 0) if len(frame) > 5 else 1.0
            sell_n = float(frame[6] or 0) if len(frame) > 6 else 1.0
            ts = base_ts + i * 60_000  # 每帧间隔 1 分钟
            # 用平均单笔金额近似为价格 * 量,这里简化处理
            if buy_amt > 0 and buy_n > 0:
                avg_buy = buy_amt / max(buy_n, 1)
                ticks.append(L2Tick(ts_ms=ts, price=avg_buy / 10000, qty=buy_n * 10000, side="B"))
            if sell_amt > 0 and sell_n > 0:
                avg_sell = sell_amt / max(sell_n, 1)
                ticks.append(L2Tick(ts_ms=ts, price=avg_sell / 10000, qty=sell_n * 10000, side="S"))
        except (TypeError, ValueError):
            continue
    return ticks


def build_from_micro_flow(tracker: Any, ts_code: str,
                          window_seconds: int = 300) -> Optional[DivergenceReport]:
    """
    从 jaeger_live_sentry.MicroFlowTracker 的 flow_history 构造检测器并跑一次。
    tracker 是 MicroFlowTracker 实例; ts_code 形如 '600519.SH'

    设计要点:
      - 仅使用 tracker 已有的 active_buy / active_sell / passive_buy / passive_sell
      - 把每帧拆解为 4 类 tick (主动买/主动卖/被动买/被动卖)
    """
    flow = getattr(tracker, "flow_history", {}).get(ts_code)
    if not flow or len(flow) < 3:
        return None

    det = MoneyFlowDivergenceDetector(window_seconds=window_seconds)
    prev_frame = None
    for frame in flow:
        if prev_frame is None:
            prev_frame = frame
            continue
        try:
            ts_ms = int(float(frame.get("time", 0)) * 1000)
            price = float(frame.get("price", 0))
            if price <= 0:
                prev_frame = frame
                continue

            # 增量 = 当前帧 - 上一帧
            d_active_buy = max(0, frame.get("active_buy", 0) - prev_frame.get("active_buy", 0))
            d_active_sell = max(0, abs(frame.get("active_sell", 0)) - abs(prev_frame.get("active_sell", 0)))
            d_passive_buy = max(0, frame.get("passive_buy", 0) - prev_frame.get("passive_buy", 0))
            d_passive_sell = max(0, abs(frame.get("passive_sell", 0)) - abs(prev_frame.get("passive_sell", 0)))

            # 把金额(元)按价格转回近似股数,确保 big_order_threshold 量纲一致
            if d_active_buy > 0:
                qty = d_active_buy / max(price, 1e-3)
                det.feed(L2Tick(ts_ms=ts_ms, price=price, qty=qty, side="B", is_passive=False))
            if d_active_sell > 0:
                qty = d_active_sell / max(price, 1e-3)
                det.feed(L2Tick(ts_ms=ts_ms, price=price, qty=qty, side="S", is_passive=False))
            if d_passive_buy > 0:
                qty = d_passive_buy / max(price, 1e-3)
                det.feed(L2Tick(ts_ms=ts_ms, price=price, qty=qty, side="B", is_passive=True))
            if d_passive_sell > 0:
                qty = d_passive_sell / max(price, 1e-3)
                det.feed(L2Tick(ts_ms=ts_ms, price=price, qty=qty, side="S", is_passive=True))
        except (TypeError, ValueError):
            pass
        prev_frame = frame

    return det.detect()


# ════════════════════════════════════════════════════════════
#  Sentry / Confluence 接入便捷函数
# ════════════════════════════════════════════════════════════

def evaluate_for_sentry(tracker: Any, ts_code: str) -> Optional[DivergenceReport]:
    """
    sentry 主循环可在异动检测后调用一次此函数;
    若返回 ACTIVE_DUMP 则升级为 🔴 trigger,
    若返回 WASH_TRADE 则可标注但不立即推送。
    """
    return build_from_micro_flow(tracker, ts_code, window_seconds=300)


def confluence_risk_multiplier(report: Optional[DivergenceReport]) -> float:
    """
    供 Confluence HP-6 引擎调用,返回得分乘子:
      ACTIVE_DUMP   → 0.0   (硬否决)
      WASH_TRADE    → 0.5
      PASSIVE_OUTFLOW → 0.7
      HEALTHY/UNKNOWN → 1.0
    """
    if report is None:
        return 1.0
    if report.is_veto:
        return 0.0
    label = report.risk_label
    if label == "WASH_TRADE" and report.confidence >= 0.5:
        return 0.5
    if label == "PASSIVE_OUTFLOW" and report.confidence >= 0.5:
        return 0.7
    return 1.0


def format_for_brain_prompt(report: Optional[DivergenceReport]) -> str:
    """生成可注入 Brain Prompt 的简短文本"""
    if report is None or report.risk_label == "UNKNOWN":
        return ""
    lines = [
        f"【L2资金背离】{report.risk_label} 置信{report.confidence*100:.0f}% "
        f"(BOPD={report.bopd:+.2f} VPIN={report.vpin:.2f} WTS={report.wts_count} POI={report.poi:.2f})"
    ]
    if report.risk_label == "ACTIVE_DUMP":
        lines.append("  ⛔ 主动砸盘特征明显,建议 REJECT 或立即止损")
    elif report.risk_label == "WASH_TRADE":
        lines.append("  ⚠️ 疑似主力对倒洗盘,谨慎参与")
    elif report.risk_label == "PASSIVE_OUTFLOW":
        lines.append("  ⚡ 被动卖盘承接,温和洗盘可能性较高")
    return "\n".join(lines)


# ════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════

def _make_synthetic_ticks(scenario: str) -> List[L2Tick]:
    base = int(datetime.now().timestamp() * 1000)
    out: List[L2Tick] = []
    if scenario == "active_dump":
        # 价格逐步下跌 + 大单主动卖 + 低被动卖
        price = 10.0
        for i in range(60):
            price -= 0.005
            out.append(L2Tick(base + i * 1000, price, 80_000, "S", is_passive=False))
            out.append(L2Tick(base + i * 1000 + 200, price, 30_000, "B", is_passive=True))
    elif scenario == "wash_trade":
        # 价格几乎不动,大买大卖对称
        price = 10.0
        for i in range(60):
            out.append(L2Tick(base + i * 1000, price, 80_000, "B", is_passive=False))
            out.append(L2Tick(base + i * 1000 + 500, price + 0.001, 80_000, "S", is_passive=False))
    elif scenario == "healthy":
        # 价格上涨 + 主动买为主
        price = 10.0
        for i in range(60):
            price += 0.008
            out.append(L2Tick(base + i * 1000, price, 80_000, "B", is_passive=False))
            out.append(L2Tick(base + i * 1000 + 300, price, 20_000, "S", is_passive=True))
    elif scenario == "passive_outflow":
        # 价格小幅下跌,卖盘以被动单为主
        price = 10.0
        for i in range(60):
            price -= 0.002
            out.append(L2Tick(base + i * 1000, price, 70_000, "S", is_passive=True))
            out.append(L2Tick(base + i * 1000 + 200, price, 30_000, "S", is_passive=False))
    return out


def _self_test():
    print("=" * 60)
    print("  YOGA L2 Divergence 自测")
    print("=" * 60)
    for sc in ["healthy", "active_dump", "wash_trade", "passive_outflow"]:
        det = MoneyFlowDivergenceDetector(window_seconds=120)
        det.feed_many(_make_synthetic_ticks(sc))
        rep = det.detect()
        print(f"\n  📌 场景 [{sc}] →")
        print(f"     label={rep.risk_label} conf={rep.confidence}")
        print(f"     BOPD={rep.bopd} VPIN={rep.vpin} WTS={rep.wts_count} POI={rep.poi}")
        print(f"     veto={rep.is_veto} severity={rep.severity}")
        print(f"     multiplier={confluence_risk_multiplier(rep)}")
        print(f"     prompt: {format_for_brain_prompt(rep)}")


def main(argv: List[str]) -> int:
    if len(argv) < 2 or argv[1] == "test":
        _self_test()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
