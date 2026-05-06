#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔭 yoga_vision_analyst.py — Gemini Vision 盘中确认 (V24)
============================================================
职责：
  当 Sentry 触发异动后，生成 K 线图 → 调用 Gemini Vision
  → 获取"对抗性确认"：AI 看到的形态是否与资金流判断一致

流程：
  1. Sentry 异动触发
  2. generate_chart() 生成 5min K线图 (带锚点)
  3. call_vision() 发送图片 + prompt 给 Gemini Flash
  4. 返回结构化确认结果

调用方式：
  from yoga_vision_analyst import vision_confirm
  result = vision_confirm(code, trigger, flow_report, anchors)
============================================================
"""

import os
import sys
import json
import base64
import time
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format='%(asctime)s [Vision] %(message)s', datefmt='%H:%M:%S')
logger = logging.getLogger("yoga.vision")

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/root/jaeger_base')
if os.path.exists('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'):
    BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'

sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import get_config, load_config_dict
except ImportError:
    def get_config(key: str, default=None):
        local_path = os.path.join(BASE_PATH, 'config.local.json')
        config_path = os.path.join(BASE_PATH, 'config.json')
        for path in (local_path, config_path):
            if not os.path.exists(path):
                continue
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception:
                continue
            if key in data and data.get(key) is not None:
                return data.get(key)
        env_key = os.environ.get(f'YOGA_{key.upper()}')
        if env_key is not None:
            return env_key
        return default

    def load_config_dict() -> dict:
        merged = {}
        for path in (
            os.path.join(BASE_PATH, 'config.json'),
            os.path.join(BASE_PATH, 'config.local.json'),
        ):
            if not os.path.exists(path):
                continue
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception:
                continue
            if isinstance(data, dict):
                merged.update(data)
        return merged


def _call_gemini_vision(image_path: str, prompt: str, model: str = None) -> str:
    """
    调用 Gemini Vision API 分析图片。

    Args:
        image_path: 图片文件路径
        prompt: 分析提示词
        model: 模型名（默认 gemini-2.5-flash）

    Returns:
        AI 分析结果文本
    """
    api_key = (
        get_config('gemini_api_key', '')
        or get_config('gemini_key', '')
        or os.environ.get('GEMINI_API_KEY', '')
    )
    if not api_key:
        logger.error("❌ 未找到 Gemini API Key (config.local/config.json/env)")
        return "[Vision 不可用: 缺少 API Key]"

    if not model:
        model = get_config('vision_model', 'gemini-2.5-flash')

    # 读取图片并 base64 编码
    with open(image_path, 'rb') as f:
        image_data = base64.b64encode(f.read()).decode('utf-8')

    # 构造请求
    import urllib.request
    import urllib.error

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": image_data
                    }
                }
            ]
        }],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 800,
        }
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST'
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            # 提取文本
            candidates = result.get('candidates', [])
            if candidates:
                parts = candidates[0].get('content', {}).get('parts', [])
                return parts[0].get('text', '') if parts else ''
            return '[Vision: 无响应]'
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', errors='ignore')[:200]
        logger.error(f"Gemini Vision API 错误 {e.code}: {body}")
        return f'[Vision API 错误: {e.code}]'
    except Exception as e:
        logger.error(f"Gemini Vision 调用失败: {e}")
        return f'[Vision 调用失败: {e}]'


def vision_confirm(code: str, trigger: str, flow_report: str = '',
                   anchors: dict = None, exec_instructions: str = '') -> dict:
    """
    盘中 Vision 对抗性确认。

    Args:
        code: 6位股票代码
        trigger: Sentry 触发原因
        flow_report: MicroFlowTracker 流速报告
        anchors: 威科夫锚点
        exec_instructions: 威科夫执行指令

    Returns:
        {
            'vision_text': 'AI分析全文',
            'confirm': True/False,   # 是否确认触发
            'confidence': 0.85,       # 置信度
            'chart_path': '/path/to/chart.png',
            'status': 'confirmed/rejected/skipped',
        }
    """
    from yoga_intraday_chart import generate_chart_for_code

    result = {
        'vision_text': '',
        'confirm': False,
        'confidence': 0,
        'chart_path': '',
        'status': 'skipped',
    }

    # 1. 生成 K 线图
    chart_path = generate_chart_for_code(code, anchors)
    if not chart_path:
        logger.warning(f"{code}: K 线图生成失败，跳过 Vision")
        result['vision_text'] = '[K线数据不足，跳过Vision确认]'
        result['status'] = 'skipped'
        return result

    result['chart_path'] = chart_path

    # 2. 构造分析 Prompt
    anchor_desc = ''
    if anchors:
        parts = []
        if anchors.get('phase'):
            parts.append(f"威科夫相位: {anchors['phase']}")
        if anchors.get('support_zone'):
            parts.append(f"支撑区间: {anchors['support_zone'][0]}-{anchors['support_zone'][1]}元")
        if anchors.get('stop_loss'):
            parts.append(f"止损位: {anchors['stop_loss']}元")
        if anchors.get('target_1'):
            parts.append(f"目标位: {anchors['target_1']}元")
        if anchors.get('key_level'):
            parts.append(f"关键确认位: {anchors['key_level']}元")
        anchor_desc = '\n'.join(parts)

    exec_desc = f"\n隔夜威科夫执行指令:\n{exec_instructions}" if exec_instructions else ''

    prompt = f"""你是一位专业量化交易分析师。请分析这张5分钟K线图。

当前触发事件: {trigger}

实时资金流速:
{flow_report if flow_report else '(暂无)'}

{anchor_desc}
{exec_desc}

请回答以下问题（简洁精准）:
1. 【形态判断】K线图显示的价格形态是什么？（如V型反转/下跌中继/震荡蓄力/突破）
2. 【量价配合】成交量与价格走势是否配合？（放量突破/缩量回调/放量杀跌）
3. 【确认/否决】结合上述分析，你是否确认"{trigger}"这个异动信号？
   - 如果确认，给出操作建议
   - 如果否决，说明原因
4. 【置信度】你对这个判断的置信度（0-100%）

格式要求:
确认: [是/否]
置信度: [0-100]%
形态: [一句话描述]
建议: [一句话操作建议]"""

    # 3. 调用 Gemini Vision
    logger.info(f"🔭 {code}: 发送 Vision 分析请求...")
    t0 = time.time()
    vision_text = _call_gemini_vision(chart_path, prompt)
    elapsed = time.time() - t0
    logger.info(f"🔭 {code}: Vision 响应 ({elapsed:.1f}s)")

    result['vision_text'] = vision_text
    if vision_text.startswith('[Vision'):
        result['status'] = 'skipped'
        return result

    # 4. 解析结构化结果
    import re
    confirm_match = re.search(r'确认[：:]\s*(是|否|yes|no)', vision_text, re.IGNORECASE)
    if confirm_match:
        result['confirm'] = confirm_match.group(1) in ('是', 'yes', 'Yes')
        result['status'] = 'confirmed' if result['confirm'] else 'rejected'
    else:
        result['status'] = 'skipped'

    conf_match = re.search(r'置信度[：:]\s*(\d+)', vision_text)
    if conf_match:
        result['confidence'] = int(conf_match.group(1)) / 100

    return result


if __name__ == '__main__':
    print("Vision 分析器已就绪。在 Sentry 触发异动时自动调用。")
    print(f"  图表目录: {os.path.join(BASE_PATH, 'track', 'charts')}")
    print(f"  配置来源: config.local.json > config.json > YOGA_* env > GEMINI_API_KEY")

    config = load_config_dict()
    has_key = bool((config.get('gemini_api_key') or config.get('gemini_key') or '').strip())
    vision_model = get_config('vision_model', 'gemini-2.5-flash')
    print(f"  API Key: {'✅ 已配置' if has_key else '❌ 未配置'}")
    print(f"  Vision Model: {vision_model}")
