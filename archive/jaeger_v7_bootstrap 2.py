#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
⚡ Jaeger V7.0 Bootstrap V2 — 通用引导层（加固版）
============================================================
加固改动：
  1. BASE_PATH / TRACK_PATH 走 jaeger_core 自动探测
  2. 文件读取全部用 safe_json_load（损坏不崩）
  3. 单例初始化加锁（线程安全）
  4. get_param 默认值链：调谐参数 → 体制参数 → 硬编码默认
  5. vp_filter / is_confluence 失败时静默降级，不抛异常
============================================================
"""

import os
import json
import datetime
import threading

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_load, get_today_str
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH',
                  '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): pass
    def log_error(msg, exc=None, **kw): pass
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')

MODULE = 'Bootstrap'


class V7Bootstrap:
    """V7.0增强能力统一接口（加固版单例）"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self._initialized = True
            self._regime_data     = None
            self._tuner_data      = None
            self._confluence_data = None
            self._has_vp          = False
            self._detect_modules()

    def _detect_modules(self):
        for mod in ('jaeger_regime', 'jaeger_tuner', 'jaeger_vp_engine',
                    'jaeger_confluence', 'jaeger_orchestrator'):
            try:
                __import__(mod)
                setattr(self, f'_has_{mod.split("_")[1]}', True)
            except ImportError:
                pass

    # ── 数据加载（懒加载，日期过期自动刷新）────────────────

    def _load_regime(self) -> dict:
        today = get_today_str()
        if (self._regime_data and self._regime_data.get('detect_date') == today):
            return self._regime_data
        data = safe_json_load(os.path.join(BASE_PATH, 'regime_today.json'), {})
        if data.get('detect_date') == today:
            self._regime_data = data
        elif getattr(self, '_has_regime', False):
            try:
                import jaeger_regime
                self._regime_data = jaeger_regime.get_regime()
            except Exception: pass
        return self._regime_data or {}

    def _load_tuner(self) -> dict:
        today = get_today_str()
        if (self._tuner_data and self._tuner_data.get('date') == today):
            return self._tuner_data
        self._tuner_data = safe_json_load(os.path.join(TRACK_PATH, 'tuned_params.json'), {}) or {}
        return self._tuner_data

    def _load_confluence(self) -> dict:
        today = get_today_str()
        if (self._confluence_data and self._confluence_data.get('date') == today):
            return self._confluence_data
        self._confluence_data = safe_json_load(os.path.join(TRACK_PATH, 'confluence_today.json'), {}) or {}
        return self._confluence_data

    # ── 对外 API ──────────────────────────────────────────

    @property
    def regime(self) -> dict:
        return self._load_regime()

    @property
    def regime_type(self) -> str:
        return self.regime.get('regime_type', 'OSCILLATION')

    @property
    def regime_score(self) -> int:
        return self.regime.get('regime_score', 45)

    def param(self, strategy: str, param_name: str, default=None):
        """获取参数，优先顺序：调谐 → 体制自适应 → 默认"""
        # 1. 调谐参数
        tuner = self._load_tuner()
        val = tuner.get(strategy, {}).get(param_name)
        if val is not None:
            return val
        # 2. 体制自适应
        adaptive = self.regime.get('adaptive_params', {})
        key = f'{strategy}_{param_name}'
        val = adaptive.get(key, adaptive.get(param_name))
        if val is not None:
            return val
        # 3. 默认
        return default

    def vp_filter(self, ts_codes: list, min_score: int = 50) -> list:
        """量价过滤，失败时返回原始列表（静默降级）"""
        if not getattr(self, '_has_vp', False):
            return ts_codes
        try:
            import jaeger_vp_engine
            eng = jaeger_vp_engine.VPEngine()
            passed, _ = eng.batch_analyze(ts_codes, min_score=min_score)
            return [r['ts_code'] for r in passed]
        except Exception as e:
            log(f"⚠️ vp_filter降级: {e}", module=MODULE)
            return ts_codes

    def vp_check(self, ts_code: str) -> dict:
        """单只量价检查"""
        if not getattr(self, '_has_vp', False):
            return {'vp_score': 50, 'vp_pattern': 'NEUTRAL'}
        try:
            import jaeger_vp_engine
            return jaeger_vp_engine.VPEngine().analyze(ts_code)
        except Exception:
            return {'vp_score': 50, 'vp_pattern': 'NEUTRAL'}

    def is_confluence(self, ts_code: str) -> tuple:
        """检查是否为共振标的"""
        try:
            conf = self._load_confluence()
            for r in conf.get('confluence', []):
                if r.get('ts_code') == ts_code:
                    return True, r.get('confluence_level', 'SINGLE')
        except Exception: pass
        return False, 'SINGLE'

    def position_size(self, ts_code: str, score: float, price: float) -> float:
        """建议仓位比例（0-1）"""
        try:
            if getattr(self, '_has_orchestrator', False):
                import jaeger_orchestrator
                orch = jaeger_orchestrator.PositionOrchestrator()
                # 简化：用 Kelly 默认参数
                is_conf, level = self.is_confluence(ts_code)
                base = orch._kelly_position(0.45, 1.5)
                return orch._confidence_adjust(base, level if is_conf else 'SINGLE', 50)
        except Exception: pass
        return 0.15  # 默认15%仓位


# ── 全局单例 ──────────────────────────────────────────────
v7 = V7Bootstrap()


def v7_init():
    """兼容旧调用方式"""
    return v7


def v7_tick():
    """清除缓存，强制下次调用时重新加载"""
    v7._regime_data     = None
    v7._tuner_data      = None
    v7._confluence_data = None
