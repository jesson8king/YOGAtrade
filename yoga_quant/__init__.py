"""
yoga_quant — V28 量化决策子系统

8 个纯数学模块，统一返回 dict，附带 reason 链路。
全部独立可单测、零外部副作用，可被 brain / sentry / radar 共享调用。

模块清单（与 V28 升级方案 ⓿..❽ 对齐）：

  ❶ phase_transition.py   — 情绪五阶段相变预警
  ❷ seal_probability.py   — Logistic 封板概率
  ❸ fake_breakout.py      — 假突破 5 维识别
  ❹ kline_60min_filter.py — 60min ATR 杂音过滤
  ❺ pullback_locator.py   — 斐波那契回调买点
  ❻ dynamic_stoploss.py   — ATR 三段式动态止损
  ❼ volume_price.py       — 三级共振量价背离
  ❽ sector_lifecycle.py   — 板块 5 阶段生命周期

每个模块对外暴露 `evaluate(...)` 统一入口。
"""

from . import (  # noqa: F401
    phase_transition,
    seal_probability,
    fake_breakout,
    kline_60min_filter,
    pullback_locator,
    dynamic_stoploss,
    volume_price,
    sector_lifecycle,
)

__all__ = [
    "phase_transition",
    "seal_probability",
    "fake_breakout",
    "kline_60min_filter",
    "pullback_locator",
    "dynamic_stoploss",
    "volume_price",
    "sector_lifecycle",
]

__version__ = "1.0.0"
