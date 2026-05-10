#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⚖️ yoga_weight_provider.py — 动态权重服务层
============================================================
[HP-6] 桥接 EWMA 进化引擎与 Confluence 评分器
提供：加载缓存、合法性校验、Fallback 决策矩阵、平滑过渡
============================================================
"""

import json
import os
import time
from datetime import datetime
from dataclasses import dataclass
from typing import Optional

try:
    from jaeger_core import log
except ImportError:
    import logging
    log = logging.getLogger("WeightProvider").info

@dataclass
class WeightResolution:
    value: float
    source: str          # "evolution" / "fallback_hardcoded" / "fallback_partial" / "transition"
    confidence: float    # 0~1
    raw_evolution: float # 进化引擎原值
    raw_fallback: float  # 硬编码值
    blend_ratio: float   # 进化值占比，0=纯fallback, 1=纯evolution
    reason: str          # 可解释性原因

def _parse_ts(ts_str: str) -> float:
    # 尽可能兼容多种时间格式
    try:
        # e.g. 2025-01-15T09:25:00+08:00 or 2025-01-15T09:25:00
        # simple parsing fallback
        clean_ts = ts_str.split('+')[0].split('.')[0]
        dt = datetime.strptime(clean_ts, "%Y-%m-%dT%H:%M:%S")
        return dt.timestamp()
    except Exception:
        try:
            dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            return dt.timestamp()
        except Exception:
            return time.time() # 无法解析则假定为最新，交由其他环节报错

class WeightProvider:
    HARDCODED_FALLBACK = {
        # 顶层河流权重
        "pattern_scanner": 1.0,
        "shadow_trade":    1.0, # (原文0.8, 但系统里原计算无缩放，故此处默认为1.0以避免产生未经计算的0.8)
        "pipeline":        1.0, # (原文1.2)
        # 子策略级 fallback
        "pattern.shrink_pullback":  1.0,
        "pattern.wave_pullback":    1.0,
        "pattern.breakout_volume":  1.0,
        "shadow.dark_inflow":       1.0,
    }

    SAFETY_BOUNDS = (0.2, 2.0)               # 进化权重的硬上下界
    STALE_HOURS   = 72                       # 超过 72h 未更新视为陈旧
    TRANSITION_DAYS = 5                      # 新值上线 5 日内做平滑过渡
    STATIC_NEUTRAL_IDS = {"pattern_scanner", "shadow_trade", "pipeline", "pipeline.default"}

    def __init__(self, weights_path="track/strategy_weights.json"):
        # 默认找 BASE/data 目录
        if not os.path.isabs(weights_path):
            base_dir = os.path.dirname(os.path.abspath(__file__))
            weights_path = os.path.join(base_dir, weights_path)
        self.path = weights_path
        self._cache = None
        self._cache_ts = 0

    def _load(self):
        """5 分钟缓存，避免每次评分都读盘"""
        if self._cache and time.time() - self._cache_ts < 300:
            return self._cache
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not self._validate(data):
                return None
            self._cache, self._cache_ts = data, time.time()
            return data
        except (FileNotFoundError, json.JSONDecodeError) as e:
            # 文件不存在时静默 fallback，不刷屏
            return None

    def _validate(self, data):
        """schema 校验：支持 evolution schema 与当前 backtest_hub schema"""
        if "generated_at" not in data:
            return False
        if "strategies" not in data and "weights" not in data:
            return False
        # 时效性
        age_h = (time.time() - _parse_ts(data["generated_at"])) / 3600
        if age_h > self.STALE_HOURS:
            try:
                log(f"WeightProvider warning: weights stale ({age_h:.1f}h)", "CONFLUENCE")
            except:
                pass
            return False
        return True

    def _is_static_neutral(self, strategy_id: str) -> bool:
        if strategy_id in self.STATIC_NEUTRAL_IDS:
            return True
        return strategy_id.startswith("pattern.") or strategy_id.startswith("shadow.")

    def _strategy_entry(self, data, strategy_id: str):
        if "strategies" in data:
            return data["strategies"].get(strategy_id)
        weights = data.get("weights", {})
        if strategy_id not in weights:
            return None
        detail = data.get("details", {}).get(strategy_id, {})
        return {
            "weight": weights.get(strategy_id, 1.0),
            "weight_prev": weights.get(strategy_id, 1.0),
            "last_change_at": data.get("generated_at", ""),
            "ewma_state": {
                "signal_track": {
                    "N_eff": detail.get("sample", 0),
                }
            },
        }

    def get(self, strategy_id: str) -> WeightResolution:
        data = self._load()
        fallback = self.HARDCODED_FALLBACK.get(strategy_id, 1.0)

        # === 完全降级 ===
        if data is None:
            return WeightResolution(
                value=fallback, source="fallback_hardcoded",
                confidence=0.5, raw_evolution=fallback, raw_fallback=fallback,
                blend_ratio=0.0, reason="weights file unavailable or stale"
            )

        stg = self._strategy_entry(data, strategy_id)
        if stg is None:
            if self._is_static_neutral(strategy_id):
                return WeightResolution(
                    value=fallback, source="static_neutral",
                    confidence=0.7, raw_evolution=fallback, raw_fallback=fallback,
                    blend_ratio=0.0, reason=f"{strategy_id} has no trained weight; use neutral contract weight"
                )
            return WeightResolution(
                value=fallback, source="fallback_partial",
                confidence=0.6, raw_evolution=fallback, raw_fallback=fallback,
                blend_ratio=0.0, reason=f"{strategy_id} not in evolution output"
            )

        evo = stg.get("weight", fallback)
        n_eff = stg.get("ewma_state", {}).get("signal_track", {}).get("N_eff", 0)

        # === 安全边界 ===
        if not (self.SAFETY_BOUNDS[0] <= evo <= self.SAFETY_BOUNDS[1]):
            try:
                log(f"{strategy_id} weight {evo} out of bounds, use fallback", "ERROR")
            except:
                pass
            return WeightResolution(
                value=fallback, source="fallback_hardcoded",
                confidence=0.4, raw_evolution=evo, raw_fallback=fallback,
                blend_ratio=0.0, reason=f"evolution value {evo} out of safety bounds"
            )

        # === 样本不足时混合 ===
        if n_eff < 10:
            ratio = n_eff / 10.0
            blended = ratio * evo + (1 - ratio) * fallback
            return WeightResolution(
                value=blended, source="transition",
                confidence=0.5 + ratio * 0.4,
                raw_evolution=evo, raw_fallback=fallback,
                blend_ratio=ratio,
                reason=f"N_eff={n_eff:.1f} < 10, blending evo({evo:.2f}) with fallback({fallback:.2f})"
            )

        # === 平滑过渡（防止周更新后剧变） ===
        prev = stg.get("weight_prev", evo)
        last_change_ts = _parse_ts(stg.get("last_change_at", data["generated_at"]))
        days_since = (time.time() - last_change_ts) / 86400.0
        
        if days_since < self.TRANSITION_DAYS and abs(evo - prev) > 0.15:
            t = days_since / self.TRANSITION_DAYS
            smoothed = prev + (evo - prev) * t
            return WeightResolution(
                value=smoothed, source="transition",
                confidence=0.85, raw_evolution=evo, raw_fallback=fallback,
                blend_ratio=t,
                reason=f"transitioning {prev:.2f}→{evo:.2f}, day {days_since:.1f}/{self.TRANSITION_DAYS}"
            )

        # === 正常路径 ===
        return WeightResolution(
            value=evo, source="evolution",
            confidence=0.95, raw_evolution=evo, raw_fallback=fallback,
            blend_ratio=1.0,
            reason=f"evolution weight (N_eff={n_eff:.0f})"
        )
