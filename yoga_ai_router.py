#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_ai_router.py — YOGA V26 统一AI路由器
==========================================
所有AI模型调用的统一入口。按角色分级路由，自动降级。

模型分级:
  L0 (终审):  Opus 4.6          — 通过 Antigravity 代理
  L1 (深度):  DeepSeek-R1        — 深度推理
  L2 (均衡):  Qwen-Max           — 通用均衡
  L3 (长文):  Kimi (moonshot)    — 200K上下文
  L4 (速度):  豆包 (doubao)      — 亚秒级响应
  L5 (视觉):  Gemini Flash       — 图表/K线分析
  L6 (本地):  Ollama 14B         — 零成本兜底

使用方式:
  from yoga_ai_router import ai_router
  
  # 按角色调用
  result = ai_router.call("intel", prompt)     # 情报编译 → Kimi优先
  result = ai_router.call("speed", prompt)     # 盘中速报 → 豆包优先
  result = ai_router.call("deep", prompt)      # 深度分析 → DeepSeek优先
  result = ai_router.call("balanced", prompt)  # 通用 → Qwen优先
  
  # 直接指定模型
  result = ai_router.call_kimi(prompt)
  result = ai_router.call_doubao(prompt)

V26.0 新增: Kimi + 豆包 双模型接入
"""

import os
import sys
import json
import time
import logging
import requests
from typing import Optional

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger('YOGA_AI_ROUTER')

# ─── 模型调用实现 ────────────────────────────────────────

def _call_openai_compatible(api_url: str, api_key: str, model: str,
                            prompt: str, timeout: int = 30,
                            max_tokens: int = 2000,
                            temperature: float = 0.3) -> Optional[str]:
    """通用 OpenAI 兼容 API 调用"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens
    }
    try:
        t0 = time.time()
        resp = requests.post(api_url, headers=headers, json=payload, timeout=timeout)
        elapsed = time.time() - t0
        
        if resp.status_code == 200:
            data = resp.json()
            content = _extract_message_content(data)
            if not content:
                logger.warning(f"[AI_ROUTER] {model} 响应成功但无可用content")
                return None
            logger.info(f"[AI_ROUTER] {model} 响应成功 ({elapsed:.1f}s, {len(content)}字)")
            return content
        else:
            logger.warning(f"[AI_ROUTER] {model} HTTP {resp.status_code}: {resp.text[:200]}")
            return None
    except requests.exceptions.Timeout:
        logger.warning(f"[AI_ROUTER] {model} 超时 ({timeout}s)")
        return None
    except Exception as e:
        logger.error(f"[AI_ROUTER] {model} 异常: {e}")
        return None


def _extract_message_content(data: dict) -> Optional[str]:
    """兼容字符串、分段 content、tool_calls 或空 content 的响应体。"""
    try:
        choices = data.get("choices") or []
        if not choices:
            return None
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text_parts = []
            for part in content:
                if isinstance(part, dict):
                    if isinstance(part.get("text"), str):
                        text_parts.append(part["text"])
                    elif part.get("type") == "text" and isinstance(part.get("content"), str):
                        text_parts.append(part["content"])
            merged = "".join(text_parts).strip()
            if merged:
                return merged
        tool_calls = msg.get("tool_calls") or []
        if tool_calls:
            return json.dumps(tool_calls, ensure_ascii=False)
    except Exception:
        return None
    return None


class YogaAIRouter:
    """YOGA 统一 AI 路由器"""
    
    # API 端点
    DOUBAO_API = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
    OPUS_API = "http://127.0.0.1:8045/v1/chat/completions"
    
    # 角色 → 降级链
    ROLE_CHAINS = {
        "intel":    ["kimi", "qwen", "deepseek", "ollama"],      # 情报编译
        "speed":    ["doubao", "qwen", "ollama"],                 # 盘中速报
        "deep":     ["deepseek", "qwen", "kimi", "ollama"],      # 深度分析
        "balanced": ["qwen", "deepseek", "kimi", "ollama"],      # 通用均衡
        "backtest": ["deepseek", "kimi", "qwen", "ollama"],      # 回测分析
        "premarket":["deepseek", "doubao", "qwen", "ollama"],    # 盘前(深度优先,豆包降级)
        "three_line_advisor": ["doubao", "qwen", "deepseek", "ollama"],  # 三主线裁决: 低延迟 shadow
    }
    
    def __init__(self):
        self._config = None
        self._call_stats = {}  # 调用统计
    
    @property
    def config(self):
        if self._config is None:
            self._config = self._load_config()
        return self._config
    
    def reload_config(self):
        """重新加载配置(热更新)"""
        self._config = self._load_config()

    def _load_config(self) -> dict:
        try:
            from jaeger_core import load_config_dict
            return load_config_dict()
        except Exception as e:
            logger.error(f"[AI_ROUTER] 配置加载失败: {e}")
            return {}
    
    # ─── 单模型调用 ─────────────────────────────────
    
    def call_kimi(self, prompt: str, timeout: int = 60,
                  max_tokens: int = 4000, model: str = "moonshot-v1-128k") -> Optional[str]:
        """
        调用 Kimi (月之暗面) — 情报部经理
        优势: 200K上下文窗口, 适合长文档编译
        """
        try:
            import jaeger_core
            self._record_call("kimi")
            return jaeger_core.call_kimi(
                prompt,
                timeout=timeout,
                module='AI_ROUTER-Kimi',
                model=model,
                max_tokens=max_tokens,
            )
        except Exception as e:
            logger.error(f"[AI_ROUTER] Kimi 调用失败: {e}")
            return None
    
    def call_doubao(self, prompt: str, timeout: int = 10,
                    max_tokens: int = 1000) -> Optional[str]:
        """
        调用豆包 (火山引擎) — 盘中速报先锋
        优势: <0.5s响应, 极低成本
        """
        doubao_cfg = self.config.get("doubao", {})
        api_key = doubao_cfg.get("api_key", "")
        model = doubao_cfg.get("model", "doubao-lite-128k")
        
        if not api_key:
            logger.warning("[AI_ROUTER] 豆包 API Key 未配置")
            return None
        
        self._record_call("doubao")
        return _call_openai_compatible(
            self.DOUBAO_API, api_key, model, prompt,
            timeout=timeout, max_tokens=max_tokens, temperature=0.1
        )
    
    def call_qwen(self, prompt: str, timeout: int = 15) -> Optional[str]:
        """调用 Qwen-Max — 通用中坚"""
        try:
            import jaeger_core
            self._record_call("qwen")
            return jaeger_core.call_qwen(prompt, timeout=timeout, module='AI_ROUTER-Qwen')
        except Exception as e:
            logger.error(f"[AI_ROUTER] Qwen 调用失败: {e}")
            return None
    
    def call_deepseek(self, prompt: str, timeout: int = 30) -> Optional[str]:
        """调用 DeepSeek-R1 — 深度推理"""
        try:
            import jaeger_core
            self._record_call("deepseek")
            return jaeger_core.call_deepseek_r1(prompt, timeout=timeout, module='AI_ROUTER-DeepSeek')
        except Exception as e:
            logger.error(f"[AI_ROUTER] DeepSeek 调用失败: {e}")
            return None
    
    def call_ollama(self, prompt: str, timeout: int = 30,
                    model: str = "qwen2.5:14b") -> Optional[str]:
        """调用 Ollama 本地模型 — 零成本兜底"""
        try:
            self._record_call("ollama")
            resp = requests.post(
                "http://127.0.0.1:11434/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
                timeout=timeout
            )
            if resp.status_code == 200:
                return resp.json().get("response", "")
        except Exception as e:
            logger.error(f"[AI_ROUTER] Ollama 调用失败: {e}")
        return None
    
    def call_opus(self, prompt: str, timeout: int = 120,
                  max_tokens: int = 4000) -> Optional[str]:
        """调用 Opus 4.6 — 总经理终审 (通过 Antigravity 代理)"""
        try:
            self._record_call("opus")
            return _call_openai_compatible(
                self.OPUS_API,
                "yoga-opus-bridge",  # Antigravity 本地代理 token
                "claude-opus-4-6",
                prompt,
                timeout=timeout,
                max_tokens=max_tokens
            )
        except Exception as e:
            logger.error(f"[AI_ROUTER] Opus 调用失败: {e}")
            return None
    
    # ─── 角色路由 (核心) ─────────────────────────────
    
    def call(self, role: str, prompt: str, timeout: int = None,
             max_tokens: int = 2000) -> Optional[str]:
        """
        按角色自动路由 + 自动降级
        
        Args:
            role: "intel" | "speed" | "deep" | "balanced" | "backtest" | "premarket"
            prompt: AI Prompt
            timeout: 超时(None=使用模型默认值)
            max_tokens: 最大输出token
            
        Returns:
            AI 响应文本，全部失败返回 None
        """
        chain = self.ROLE_CHAINS.get(role, self.ROLE_CHAINS["balanced"])
        
        for model_name in chain:
            t0 = time.time()
            result = self._dispatch(model_name, prompt, timeout, max_tokens)
            elapsed = time.time() - t0
            
            if result:
                logger.info(f"[AI_ROUTER] role={role} → {model_name} 成功 ({elapsed:.1f}s)")
                return result
            else:
                logger.warning(f"[AI_ROUTER] role={role} → {model_name} 失败, 尝试下一个...")
        
        logger.error(f"[AI_ROUTER] role={role} 全链路失败!")
        return None
    
    def _dispatch(self, model_name: str, prompt: str,
                  timeout: int = None, max_tokens: int = 2000) -> Optional[str]:
        """分发到具体模型"""
        dispatch_map = {
            "kimi":     lambda: self.call_kimi(prompt, timeout=timeout or 60, max_tokens=max_tokens),
            "doubao":   lambda: self.call_doubao(prompt, timeout=timeout or 10, max_tokens=min(max_tokens, 1500)),
            "qwen":     lambda: self.call_qwen(prompt, timeout=timeout or 15),
            "deepseek": lambda: self.call_deepseek(prompt, timeout=timeout or 30),
            "ollama":   lambda: self.call_ollama(prompt, timeout=timeout or 30),
            "opus":     lambda: self.call_opus(prompt, timeout=timeout or 120, max_tokens=max_tokens),
        }
        
        fn = dispatch_map.get(model_name)
        if fn:
            return fn()
        
        logger.error(f"[AI_ROUTER] 未知模型: {model_name}")
        return None
    
    # ─── 统计 ────────────────────────────────────────
    
    def _record_call(self, model: str):
        """记录调用次数"""
        if model not in self._call_stats:
            self._call_stats[model] = {"calls": 0, "date": time.strftime("%Y%m%d")}
        
        today = time.strftime("%Y%m%d")
        if self._call_stats[model]["date"] != today:
            self._call_stats[model] = {"calls": 0, "date": today}
        
        self._call_stats[model]["calls"] += 1
    
    def get_stats(self) -> dict:
        """获取今日调用统计"""
        return {k: v["calls"] for k, v in self._call_stats.items()
                if v["date"] == time.strftime("%Y%m%d")}
    
    def status(self) -> str:
        """输出路由器状态"""
        cfg = self.config
        lines = ["=== YOGA AI Router 状态 ==="]
        
        models = [
            ("Kimi", bool(cfg.get("kimi_key"))),
            ("豆包", bool(cfg.get("doubao", {}).get("api_key"))),
            ("Qwen", bool(cfg.get("qwen_key"))),
            ("DeepSeek", bool(cfg.get("deepseek_key"))),
            ("Gemini", bool(cfg.get("gemini_api_key"))),
        ]
        
        for name, configured in models:
            status = "✅ 已配置" if configured else "❌ 未配置"
            lines.append(f"  {name}: {status}")
        
        stats = self.get_stats()
        if stats:
            lines.append(f"\n今日调用: {stats}")
        
        return "\n".join(lines)


# ─── 全局单例 ────────────────────────────────────────────

ai_router = YogaAIRouter()


# ─── 向后兼容: 替代旧的 call_yoga_ai ──────────────────────

def call_yoga_ai(prompt: str, timeout: int = 15, module: str = 'YOGA_AI') -> Optional[str]:
    """
    向后兼容接口 — 替代旧 yoga_ai_integration.py
    默认走 balanced 角色(Qwen优先)
    """
    return ai_router.call("balanced", prompt, timeout=timeout)


# ─── CLI 测试 ────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        print(ai_router.status())
        sys.exit(0)
    
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        test_prompt = "请用一句话总结今天A股市场的关键信息（测试用，随意回答即可）"
        
        print("=" * 50)
        print("YOGA AI Router 连通性测试")
        print("=" * 50)
        
        # 测试每个模型
        for name, fn in [
            ("Kimi", lambda: ai_router.call_kimi(test_prompt, timeout=15, max_tokens=100)),
            ("豆包", lambda: ai_router.call_doubao(test_prompt, timeout=10, max_tokens=100)),
            ("Qwen", lambda: ai_router.call_qwen(test_prompt, timeout=15)),
            ("DeepSeek", lambda: ai_router.call_deepseek(test_prompt, timeout=15)),
        ]:
            print(f"\n--- 测试 {name} ---")
            t0 = time.time()
            result = fn()
            elapsed = time.time() - t0
            
            if result:
                print(f"  ✅ 成功 ({elapsed:.1f}s): {result[:80]}...")
            else:
                print(f"  ❌ 失败 ({elapsed:.1f}s)")
        
        print(f"\n统计: {ai_router.get_stats()}")
        sys.exit(0)
    
    print("用法:")
    print("  python3 yoga_ai_router.py status  — 查看配置状态")
    print("  python3 yoga_ai_router.py test    — 连通性测试")
