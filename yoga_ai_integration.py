#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_ai_integration.py — YOGA AI 统一调用桥接
===============================================
为 Sentry 等需要快速 AI 推理的模块提供统一接口。
优先使用 jaeger_core.call_ai_chain_fast (Qwen-Max)，
降级使用 jaeger_core.call_ai_chain。

V20.3-FIX: 创建此桥接模块，解决 jaeger_live_sentry 因缺失
           yoga_ai_integration 模块而无法启动的问题。
"""

import os
import sys

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)


def call_yoga_ai(prompt: str, timeout: int = 15, module: str = 'YOGA_AI') -> str:
    """
    统一 AI 调用接口 — Sentry 实时盯盘场景需要低延迟。

    调用链:
      1. jaeger_core.call_ai_chain_fast (Qwen-Max, 低延迟)
      2. jaeger_core.call_ai_chain      (通用 AI 链，含重试)
      3. 返回 None（调用方自行处理降级）

    Args:
        prompt:  AI Prompt
        timeout: 超时秒数
        module:  日志模块名

    Returns:
        AI 响应文本，或 None
    """
    try:
        import jaeger_core
        result = jaeger_core.call_ai_with_fallback(
            prompt,
            module=module,
            fast=True,
            min_len=10,
        )
        return result or None
    except Exception:
        return None
