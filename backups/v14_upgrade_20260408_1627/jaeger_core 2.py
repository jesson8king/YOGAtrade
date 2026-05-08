#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔧 Jaeger Core V1.0 — 系统级加固基础层
============================================================
解决以下不稳定因素：
  1. 网络抖动：所有 HTTP 请求统一封装，带超时/重试/指数退避
  2. 路径硬编码：统一通过 BASE_PATH 环境变量或自动探测
  3. AI调用不稳定：三级降级链增强，含熔断器防雪崩
  4. 数据源故障：Tushare 调用统一重试 + 空数据检测
  5. 微信推送丢失：本地队列持久化，失败后重试
  6. 日志混乱：统一结构化日志，带级别/模块/时间戳
  7. 配置散乱：统一配置中心，支持热重载

用法：所有脚本顶部 `from jaeger_core import *` 即可
============================================================
"""

import os
import sys
import json
import time
import datetime
import traceback
import threading
import requests
from pathlib import Path
from functools import wraps
from collections import deque

# ============================================================
# 1. 路径自动探测
# ============================================================

def _detect_base_path() -> str:
    """自动探测 BASE_PATH，按优先级依次尝试"""
    candidates = [
        os.environ.get('YOGA_BASE_PATH', ''),
        '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        '/Users/guard-pig/.gemini/antigravity/YOGA_V7.0',
        os.path.expanduser('~/jaeger_base'),
        os.path.dirname(os.path.abspath(__file__)),
    ]
    for p in candidates:
        if p and os.path.isdir(p):
            return p
    # 最后兜底：使用当前目录
    fallback = os.path.join(os.path.expanduser('~'), 'jaeger_base')
    os.makedirs(fallback, exist_ok=True)
    return fallback


BASE_PATH   = _detect_base_path()
TRACK_PATH  = os.path.join(BASE_PATH, 'track')
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
LOG_DIR     = os.path.join(BASE_PATH, 'logs')
INTEL_PATH  = os.path.join(BASE_PATH, 'intel')

for _d in [TRACK_PATH, OUTPUT_PATH, LOG_DIR, INTEL_PATH]:
    os.makedirs(_d, exist_ok=True)


# ============================================================
# 2. 统一配置中心
# ============================================================

_CONFIG_FILE = os.path.join(BASE_PATH, 'config.json')
_config_cache = {}
_config_mtime = 0

_DEFAULT_CONFIG = {
    # 基础设施
    # ★ 迁移后 relay 与主策略同机运行，改为本地回环地址
    'relay_url':    'http://127.0.0.1:5088',
    'relay_secret': 'jaeger_2026_zygz',
    'tushare_token': '3ead7fef37444171131558660d8f2a6d9dff1e24457dc2e2ceea7536b122',
    'tushare_url':  'http://lianghua.nanyangqiankun.top',
    # 推送
    'sct_key':      'SCT312120TFpI5LhMo5M48mPt9dlC3xNH0',
    # AI Key（全国内，无境外依赖）
    # 降级链：Qwen-Max → DeepSeek-R1 → DeepSeek-V3
    # deepseek_key 同时用于 R1（deepseek-reasoner）和 V3（deepseek-chat）
    'qwen_key':     'sk-8b2d8fb7238d4805a87007b03d793c2e',
    'deepseek_key': 'sk-efb8465efb9c4cb39028cbdfbb8b25cd',
    # 网络超时
    'http_timeout':      20,
    'relay_timeout':     30,
    'ai_timeout':        60,
    # 重试策略
    'max_retries':       3,
    'retry_base_delay':  2.0,
    'retry_max_delay':   30.0,
    # 推送控制
    'push_retry_file':   os.path.join(TRACK_PATH, 'push_retry_queue.json'),
}


def get_config(key: str, default=None):
    """获取配置项，支持文件热重载"""
    global _config_cache, _config_mtime
    try:
        if os.path.exists(_CONFIG_FILE):
            mtime = os.path.getmtime(_CONFIG_FILE)
            if mtime != _config_mtime:
                with open(_CONFIG_FILE, 'r', encoding='utf-8') as f:
                    _config_cache = json.load(f)
                _config_mtime = mtime
    except Exception:
        pass
    # 优先顺序：文件配置 > 环境变量 > 硬编码默认值
    val = _config_cache.get(key)
    if val is None:
        env_key = f'YOGA_{key.upper()}'
        val = os.environ.get(env_key)
    if val is None:
        val = _DEFAULT_CONFIG.get(key, default)
    return val


# 常用配置快捷方式
RELAY_URL    = get_config('relay_url')
RELAY_SECRET = get_config('relay_secret')
SCT_KEY      = get_config('sct_key')
QWEN_KEY      = get_config('qwen_key')
DEEPSEEK_KEY  = get_config('deepseek_key')
TUSHARE_TOKEN = get_config('tushare_token')
TUSHARE_URL   = get_config('tushare_url')

QWEN_URL      = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
DEEPSEEK_URL  = 'https://api.deepseek.com/chat/completions'


# ============================================================
# 3. 结构化日志
# ============================================================

_log_lock = threading.Lock()

def log(msg: str, level: str = 'INFO', module: str = ''):
    """统一结构化日志，同时写文件和控制台"""
    ts_str = datetime.datetime.now().strftime('%H:%M:%S')
    prefix = f"[{ts_str}]"
    if module:
        prefix += f"[{module}]"
    full_msg = f"{prefix} {msg}"
    
    with _log_lock:
        print(full_msg, flush=True)
        # 写日志文件（按天轮转）
        try:
            today = datetime.datetime.now().strftime('%Y%m%d')
            log_file = os.path.join(LOG_DIR, f'yoga_{today}.log')
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(full_msg + '\n')
        except Exception:
            pass


def log_error(msg: str, exc: Exception = None, module: str = ''):
    """错误日志，含堆栈信息"""
    log(f"❌ {msg}" + (f": {exc}" if exc else ''), 'ERROR', module)
    if exc:
        try:
            today = datetime.datetime.now().strftime('%Y%m%d')
            log_file = os.path.join(LOG_DIR, f'yoga_{today}.log')
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(traceback.format_exc() + '\n')
        except Exception:
            pass


# ============================================================
# 4. 网络请求加固：统一重试 + 指数退避
# ============================================================

class NetworkError(Exception):
    """网络错误基类"""
    pass


def http_get(url: str, timeout: int = None, headers: dict = None,
             max_retries: int = None, module: str = '') -> requests.Response:
    """加固的 GET 请求"""
    timeout = timeout or get_config('http_timeout', 20)
    max_retries = max_retries or get_config('max_retries', 3)
    base_delay = get_config('retry_base_delay', 2.0)
    max_delay = get_config('retry_max_delay', 30.0)
    
    last_exc = None
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, timeout=timeout, headers=headers or {})
            if resp.status_code == 429:
                wait = min(base_delay * (2 ** attempt), max_delay)
                log(f"⚠️ 429限流 ({url[:50]}...)，{wait:.0f}s后重试", module=module)
                time.sleep(wait)
                continue
            return resp
        except requests.exceptions.ConnectionError as e:
            last_exc = e
            wait = min(base_delay * (2 ** attempt), max_delay)
            log(f"⚠️ 连接失败({attempt+1}/{max_retries}) {url[:50]}，{wait:.0f}s后重试", module=module)
            time.sleep(wait)
        except requests.exceptions.Timeout as e:
            last_exc = e
            log(f"⚠️ 请求超时({attempt+1}/{max_retries}) {url[:50]}", module=module)
            time.sleep(base_delay)
        except Exception as e:
            last_exc = e
            log(f"⚠️ 请求异常({attempt+1}/{max_retries}): {e}", module=module)
            time.sleep(base_delay)
    raise NetworkError(f"GET {url} 失败 {max_retries} 次: {last_exc}")


def http_post(url: str, data=None, json_body=None, timeout: int = None,
              headers: dict = None, max_retries: int = None,
              module: str = '') -> requests.Response:
    """加固的 POST 请求"""
    timeout = timeout or get_config('http_timeout', 20)
    max_retries = max_retries or get_config('max_retries', 3)
    base_delay = get_config('retry_base_delay', 2.0)
    max_delay = get_config('retry_max_delay', 30.0)
    
    last_exc = None
    for attempt in range(max_retries):
        try:
            resp = requests.post(url, data=data, json=json_body,
                                 timeout=timeout, headers=headers or {})
            if resp.status_code == 429:
                wait = min(base_delay * (2 ** attempt), max_delay)
                log(f"⚠️ 429限流，{wait:.0f}s后重试({attempt+1}/{max_retries})", module=module)
                time.sleep(wait)
                continue
            return resp
        except requests.exceptions.ConnectionError as e:
            last_exc = e
            wait = min(base_delay * (2 ** attempt), max_delay)
            log(f"⚠️ 连接失败({attempt+1}/{max_retries})，{wait:.0f}s后重试", module=module)
            time.sleep(wait)
        except requests.exceptions.Timeout as e:
            last_exc = e
            log(f"⚠️ 请求超时({attempt+1}/{max_retries})", module=module)
            time.sleep(base_delay)
        except Exception as e:
            last_exc = e
            log(f"⚠️ 请求异常({attempt+1}/{max_retries}): {e}", module=module)
            time.sleep(base_delay)
    raise NetworkError(f"POST {url} 失败 {max_retries} 次: {last_exc}")


# ============================================================
# 5. Relay 专用封装（含连接健康检测）
# ============================================================

_relay_healthy = True
_relay_fail_count = 0
_relay_last_check = 0
RELAY_FAIL_THRESHOLD = 3   # 连续失败N次进入熔断
RELAY_RECOVERY_SEC   = 60  # 熔断后60秒再尝试恢复

def relay_post(endpoint: str, payload: dict, timeout: int = None,
               module: str = '') -> dict:
    """
    对 Relay Server 的 POST 请求，含熔断器保护
    返回 dict（成功）或 None（失败）
    """
    global _relay_healthy, _relay_fail_count, _relay_last_check
    
    # 熔断器检查
    if not _relay_healthy:
        now = time.time()
        if now - _relay_last_check < RELAY_RECOVERY_SEC:
            return None
        # 尝试恢复
        _relay_last_check = now
    
    url = get_config('relay_url') + endpoint
    secret = get_config('relay_secret')
    timeout = timeout or get_config('relay_timeout', 30)
    
    try:
        resp = http_post(url, json_body=payload,
                        headers={'X-Auth-Token': secret},
                        timeout=timeout, max_retries=2, module=module)
        if resp.status_code == 200:
            _relay_fail_count = 0
            _relay_healthy = True
            return resp.json()
        else:
            log(f"⚠️ Relay {endpoint} 返回 {resp.status_code}", module=module)
            _relay_fail_count += 1
    except NetworkError as e:
        _relay_fail_count += 1
        log(f"⚠️ Relay 连接失败({_relay_fail_count}): {e}", module=module)
    
    if _relay_fail_count >= RELAY_FAIL_THRESHOLD:
        _relay_healthy = False
        _relay_last_check = time.time()
        log(f"🔴 Relay 熔断器触发！暂停 {RELAY_RECOVERY_SEC}s", module=module)
    return None


_SNAP_BATCH_SIZE = 200   # 每批最多请求数量，避免 Relay 超时

def relay_get_snapshots(codes: list, module: str = '') -> list:
    """
    H1-FIX: 批量拉取实时行情快照，自动分批（每批<=200只）。
    大市场扫描（4000只）分20批，每批间隔0.1s，不再一次性超时。
    """
    if not codes:
        return []

    # 小批次直接发
    if len(codes) <= _SNAP_BATCH_SIZE:
        result = relay_post('/api/snapshot/batch', {'codes': codes}, module=module)
        if result:
            data = result.get('data', [])
            log(f"📡 快照获取 {len(data)}/{len(codes)} 只", module=module)
            return data
        log(f"⚠️ 快照获取失败，codes={codes[:3]}...", module=module)
        return []

    # 大批次分批请求
    all_data: list = []
    total    = len(codes)
    n_batches = (total + _SNAP_BATCH_SIZE - 1) // _SNAP_BATCH_SIZE
    log(f"📡 全市场快照：{total} 只，分 {n_batches} 批...", module=module)
    for i in range(0, total, _SNAP_BATCH_SIZE):
        batch  = codes[i:i + _SNAP_BATCH_SIZE]
        result = relay_post('/api/snapshot/batch', {'codes': batch}, module=module)
        if result:
            all_data.extend(result.get('data', []))
        batch_no = i // _SNAP_BATCH_SIZE + 1
        if batch_no % 5 == 0 or batch_no == n_batches:
            log(f"  进度 {batch_no}/{n_batches} 批，已获取 {len(all_data)} 只", module=module)
        if i + _SNAP_BATCH_SIZE < total:
            time.sleep(0.1)
    log(f"✅ 全市场快照完成 {len(all_data)}/{total} 只", module=module)
    return all_data


def relay_get_fund_flows(codes: list, module: str = '') -> dict:
    """
    批量拉取资金流向（relay v3）。
    relay v3 起返回真实外盘/内盘数据（estimated=False），
    同时保持向后兼容估算降级（estimated=True）。
    返回 dict: {6位代码: flow_dict}
    """
    if not codes:
        return {}
    result = relay_post('/api/fundflow/batch', {'codes': codes}, module=module)
    if result:
        flow_map = {}
        real_count = 0
        for item in result.get('data', []):
            code = item.get('code', '')
            if not code:
                continue
            net       = float(item.get('main_net', 0) or 0)
            estimated = bool(item.get('estimated', True))
            if not estimated:
                real_count += 1
            flow_map[code] = {
                'main_in':      max(net, 0),
                'main_out':     max(-net, 0),
                'main_net':     net,
                'main_pct':     float(item.get('main_pct', 0) or 0),
                'retail_net':   float(item.get('retail_net', 0) or 0),
                'retail_pct':   float(item.get('retail_pct', 0) or 0),
                'total':        float(item.get('total', 0) or 0),
                # relay v3 真实外盘/内盘字段
                'buy_vol':      int(item.get('buy_vol', 0) or 0),
                'sell_vol':     int(item.get('sell_vol', 0) or 0),
                'net_vol':      int(item.get('net_vol', 0) or 0),
                'net_vol_pct':  float(item.get('net_vol_pct', 0) or 0),
                'estimated':    estimated,
            }
        tag = f"（{real_count}只真实外内盘，{len(flow_map)-real_count}只估算）" if flow_map else ''
        log(f"💰 资金流获取 {len(flow_map)}/{len(codes)} 只{tag}", module=module)
        return flow_map
    log(f"⚠️ 资金流获取失败", module=module)
    return {}


# ============================================================
# 6. Tushare 加固封装
# ============================================================

_ts_pro = None
_ts_lock = threading.Lock()

_ts_last_reset = 0     # 积分保护：上次调用时间
_ts_call_count = 0     # 本分钟调用次数
_ts_minute     = -1    # 当前分钟标记

def get_tushare_pro():
    """
    获取 Tushare Pro 单例，带重连和自定义 URL。
    支持私有 Tushare 代理（lianghua.nanyangqiankun.top）。
    """
    global _ts_pro
    with _ts_lock:
        if _ts_pro is None:
            try:
                import tushare as ts
                token = get_config('tushare_token')
                url   = get_config('tushare_url', '')
                if not token:
                    raise RuntimeError("tushare_token 未配置")
                ts.set_token(token)
                pro = ts.pro_api(token)
                # 设置自定义代理 URL（私有节点，无频率限制）
                if url:
                    try:
                        pro._DataApi__http_url = url
                        log(f"✅ Tushare 使用自定义 URL: {url}")
                    except Exception:
                        log("⚠️ Tushare 自定义 URL 设置失败，使用默认官方节点")
                _ts_pro = pro
                log("✅ Tushare Pro 初始化成功")
            except Exception as e:
                log_error("Tushare 初始化失败", e)
                raise
        return _ts_pro


def _tushare_rate_guard(module: str = ''):
    """
    积分保护：每分钟调用次数不超过 200 次（官方节点限制）。
    使用私有节点时实际无限制，此函数作为保险。
    """
    global _ts_call_count, _ts_minute
    now = datetime.datetime.now()
    cur_minute = now.hour * 60 + now.minute
    if cur_minute != _ts_minute:
        _ts_call_count = 0
        _ts_minute = cur_minute
    _ts_call_count += 1
    if _ts_call_count > 180:
        # 接近限制，等到下一分钟
        wait = 60 - now.second
        log(f"⏳ Tushare 积分保护：等待 {wait}s（本分钟已调用{_ts_call_count}次）",
            module=module)
        time.sleep(wait + 1)
        _ts_call_count = 0


def safe_tushare_call(func_name: str, desc: str = '', max_retries: int = 3,
                      module: str = '', **kwargs):
    """
    加固的 Tushare API 调用
    - 自动重试（指数退避）
    - 空数据检测
    - 返回空 DataFrame 而非抛出异常
    """
    try:
        import pandas as pd
    except ImportError:
        return None
    
    base_delay = get_config('retry_base_delay', 2.0)
    last_exc = None
    
    for attempt in range(max_retries):
        try:
            _tushare_rate_guard(module=module)   # 积分保护
            pro = get_tushare_pro()
            func = getattr(pro, func_name, None)
            if func is None:
                log(f"⚠️ Tushare 不存在接口: {func_name}", module=module)
                return pd.DataFrame()
            df = func(**kwargs)
            if df is not None and not df.empty:
                return df
            # 空数据——可能是时间范围问题，不重试
            log(f"⚠️ {desc or func_name} 返回空数据", module=module)
            return pd.DataFrame()
        except Exception as e:
            last_exc = e
            # 积分耗尽（120010）→ 等60s
            if '120010' in str(e) or 'quota' in str(e).lower():
                log(f"⚠️ Tushare 积分不足，等待 60s 再重试", module=module)
                time.sleep(60)
                global _ts_pro
                _ts_pro = None   # 强制重新初始化连接
            elif attempt < max_retries - 1:
                wait = base_delay * (2 ** attempt)
                log(f"⚠️ {desc or func_name} 异常({attempt+1}/{max_retries})，{wait:.0f}s后重试: {e}",
                    module=module)
                time.sleep(wait)
            else:
                log_error(f"{desc or func_name} 失败 {max_retries} 次", e, module)
    return pd.DataFrame() if 'pd' in dir() else None


# ============================================================
# 7. AI 三级降级链（加固版，含熔断器）
# ============================================================

# 各AI服务熔断状态
# 降级链：Qwen-Max（首选）→ DeepSeek-R1（二级）→ DeepSeek-V3（三级兜底）
_ai_circuit = {
    'qwen':        {'fail': 0, 'open': False, 'last_fail': 0},
    'deepseek_r1': {'fail': 0, 'open': False, 'last_fail': 0},
    'deepseek_v3': {'fail': 0, 'open': False, 'last_fail': 0},
}
_AI_FAIL_THRESHOLD = 3
_AI_RECOVERY_SEC   = 300   # 5分钟后尝试恢复


def _check_ai_circuit(service: str) -> bool:
    """检查AI熔断器，True=可用，False=熔断中"""
    c = _ai_circuit.get(service, {})
    if not c.get('open'):
        return True
    if time.time() - c.get('last_fail', 0) > _AI_RECOVERY_SEC:
        c['open'] = False
        c['fail'] = 0
        log(f"🔄 {service} 熔断器恢复")
        return True
    return False


def _record_ai_fail(service: str):
    """记录AI失败，必要时触发熔断"""
    c = _ai_circuit[service]
    c['fail'] += 1
    c['last_fail'] = time.time()
    if c['fail'] >= _AI_FAIL_THRESHOLD:
        c['open'] = True
        log(f"🔴 {service} 熔断器触发！{_AI_RECOVERY_SEC}s后自动恢复")


def call_qwen(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """调用通义千问（首选）"""
    if not _check_ai_circuit('qwen'):
        return None
    timeout = timeout or get_config('ai_timeout', 60)
    key = get_config('qwen_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'qwen-max',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': 2048, 'temperature': 0.3
    }
    log("🤖 [Qwen-Max] 调用中...", module=module)
    for attempt in range(2):
        try:
            resp = requests.post(QWEN_URL, json=payload, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                text = resp.json()['choices'][0]['message']['content']
                log("✅ Qwen-Max 响应成功", module=module)
                _ai_circuit['qwen']['fail'] = 0
                return text
            elif resp.status_code == 429:
                wait = 8 * (attempt + 1)
                log(f"⚠️ Qwen 429限流，{wait}s后重试", module=module)
                time.sleep(wait)
            else:
                log(f"❌ Qwen HTTP {resp.status_code}", module=module)
                _record_ai_fail('qwen')
                return None
        except Exception as e:
            log(f"⚠️ Qwen 异常({attempt+1}/2): {e}", module=module)
    _record_ai_fail('qwen')
    return None


def call_qwen_thinking(prompt: str, timeout: int = None, module: str = '',
                       budget: int = 8192, max_tokens: int = 4000):
    """调用 Qwen3-Max-Thinking — 带慢思考推理链，用于高精度决策

    Args:
        budget:     最大思考token数（-1=无限制，8192=适中，38000=最深）
        max_tokens: 最终输出最大tokens（不含思考部分）

    Returns:
        最终答案文本（思考链已内部消费，不推送给用户）
    """
    if not _check_ai_circuit('qwen'):
        return None
    timeout = timeout or 120   # Thinking 推理慢，给更长超时
    key = get_config('qwen_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'qwen3-max',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'stream': False,
        'extra_body': {
            'enable_thinking': True,
            'thinking_budget': budget
        }
    }
    log('🧠 [Qwen3-Thinking] 深度推理模式启动...', module=module)
    for attempt in range(2):
        try:
            resp = requests.post(QWEN_URL, json=payload, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                data   = resp.json()
                msg    = data['choices'][0]['message']
                think  = msg.get('reasoning_content', '')
                answer = msg.get('content', '') or ''
                if think:
                    log(f'💭 思考链: {len(think)} 字符', module=module)
                log('✅ Qwen3-Thinking 响应成功', module=module)
                _ai_circuit['qwen']['fail'] = 0
                return answer.strip()
            elif resp.status_code == 429:
                wait = 10 * (attempt + 1)
                log(f'⚠️ Qwen3-Thinking 429限流，{wait}s后重试', module=module)
                import time as _t; _t.sleep(wait)
            else:
                log(f'❌ Qwen3-Thinking HTTP {resp.status_code}: {resp.text[:200]}', module=module)
                _record_ai_fail('qwen')
                return None
        except Exception as e:
            log(f'⚠️ Qwen3-Thinking 异常({attempt+1}/2): {e}', module=module)
    _record_ai_fail('qwen')
    return None


# P2-FIX: 进程级缓存已移除（原用于 Gemini 动态查 model 名），不再需要

def call_deepseek_r1(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """调用 DeepSeek-R1 推理模型（二级降级）"""
    if not _check_ai_circuit('deepseek_r1'):
        return None
    timeout = timeout or 90
    key = get_config('deepseek_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'deepseek-reasoner',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': 2048
    }
    log('🤖 [DeepSeek-R1] 二级降级调用...', module=module)
    try:
        resp = requests.post(DEEPSEEK_URL, json=payload, headers=headers, timeout=timeout)
        if resp.status_code == 200:
            text = resp.json()['choices'][0]['message']['content']
            log('✅ DeepSeek-R1 响应成功', module=module)
            _ai_circuit['deepseek_r1']['fail'] = 0
            return text
        elif resp.status_code == 429:
            log(f'⚠️ DeepSeek-R1 429限流', module=module)
        else:
            log(f'❌ DeepSeek-R1 HTTP {resp.status_code}', module=module)
    except Exception as e:
        log(f'⚠️ DeepSeek-R1 异常: {e}', module=module)
    _record_ai_fail('deepseek_r1')
    return None


def call_deepseek_v3(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """调用 DeepSeek-V3 通用模型（三级兜底）"""
    if not _check_ai_circuit('deepseek_v3'):
        return None
    timeout = timeout or 60
    key = get_config('deepseek_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'deepseek-chat',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': 2048
    }
    log('🤖 [DeepSeek-V3] 调用中...', module=module)
    try:
        resp = requests.post(DEEPSEEK_URL, json=payload, headers=headers, timeout=timeout)
        if resp.status_code == 200:
            text = resp.json()['choices'][0]['message']['content']
            log('✅ DeepSeek-V3 响应成功', module=module)
            _ai_circuit['deepseek_v3']['fail'] = 0
            return text
        elif resp.status_code == 429:
            log(f'⚠️ DeepSeek-V3 429限流', module=module)
        else:
            log(f'❌ DeepSeek-V3 HTTP {resp.status_code}', module=module)
    except Exception as e:
        log(f'⚠️ DeepSeek-V3 异常: {e}', module=module)
    _record_ai_fail('deepseek_v3')
    return None


def call_ai_chain(prompt: str, timeout: int = None, module: str = '',
                  label: str = '') -> str | None:
    """
    AI 三级降级链（纯国内版）— 自动按以下顺序降级：
      Qwen-Max → DeepSeek-R1 → DeepSeek-V3
    全部失败时返回 None。无任何境外网络依赖。
    """
    tag = label or module or 'AI'

    result = call_qwen(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'⬇️ Qwen 失败，降级 DeepSeek-R1... [{tag}]', module=tag)
    result = call_deepseek_r1(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'⬇️ DeepSeek-R1 失败，降级 DeepSeek-V3... [{tag}]', module=tag)
    result = call_deepseek_v3(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'❌ AI三级降级链全部失败 [{tag}]', module=tag)
    return None


def call_ai_chain_fast(prompt: str, timeout: int = None, module: str = '',
                       label: str = '') -> str | None:
    """
    P1 快速LLM链 — 适合简单分类/提取任务（新闻评级、信号判断、快速确认）。
    顺序：DeepSeek-V3（首选，快且便宜）→ Qwen-Max（兜底）
    与 call_ai_chain 的区别：不调用 R1/thinking 模型，节省约 70% token 成本。
    """
    tag = label or module or 'AI-Fast'

    result = call_deepseek_v3(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'⬇️ [Fast] DeepSeek-V3 失败，降级 Qwen-Max... [{tag}]', module=tag)
    result = call_qwen(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'❌ [Fast] 快速链全部失败 [{tag}]', module=tag)
    return None



# 向后兼容别名（历史代码若直接调用 call_deepseek / call_gemini 不会崩溃）
def call_deepseek(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """兼容别名 → 路由至 call_deepseek_r1"""
    return call_deepseek_r1(prompt, timeout=timeout, module=module)


def call_gemini(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """兼容别名 → Gemini 已移除，降级至 call_deepseek_v3"""
    log('⚠️ call_gemini 已废弃（Gemini 境外依赖已移除），自动路由至 DeepSeek-V3', module=module)
    return call_deepseek_v3(prompt, timeout=timeout, module=module)


# ============================================================
# 8. 微信推送加固（本地持久化队列）
# ============================================================

_push_queue_file = get_config('push_retry_file',
                              os.path.join(TRACK_PATH, 'push_retry_queue.json'))
_push_lock = threading.Lock()


def push_wechat(title: str, content: str, module: str = '', retry: bool = True,
                short: str = '') -> bool:
    """
    加固的微信推送。
    P5-FIX: title 超32字符自动截断（方糖标题限制）。
    P6-FIX: content 超4000字符截断并附提示（方糖 desp 实测上限）。
    P7-FIX: short 参数支持方糖消息卡片摘要（不传则自动取content前60字）。
    失败时写入本地队列，下次调用自动重试，线程安全。
    """
    key = get_config('sct_key')
    if not key:
        log(f"⚠️ 无SCT_KEY，跳过推送: {title}", module=module)
        return False

    # P5-FIX: 标题最大32字符（emoji占2字，方糖实测安全值）
    if len(title) > 32:
        title = title[:31] + '…'

    # P6-FIX: 正文最大4000字符，超出截断并附说明
    MAX_CONTENT = 4000
    if len(content) > MAX_CONTENT:
        content = content[:MAX_CONTENT - 30] + '\n\n…（内容过长已截断）'

    # P7-FIX: 自动生成 short 摘要（去除 markdown 符号取前60字）
    if not short:
        plain = content.replace('#', '').replace('*', '').replace('`', '')
        plain = ' '.join(plain.split())   # 合并空白
        short = plain[:60] + ('…' if len(plain) > 60 else '')

    # 先尝试发送待重试队列
    _flush_push_queue()

    success = _do_push(key, title, content, short, module)

    if not success and retry:
        _enqueue_push(title, content, short)
        log(f"📥 推送已入队列等待重试: {title}", module=module)

    return success


def urgent_push_wechat(title: str, content: str, module: str = '') -> bool:
    """
    P2-FIX: URGENT 级别推送专用通道（大资金买卖/止损触发/极端价格）。
    特性：
      1. 绕过重试队列，立即发送，最多重试3次，间隔递增
      2. 标题自动附加时间戳（手机通知中快速识别）
      3. 全部失败时降级入队，保证不丢消息
    """
    key = get_config('sct_key')
    if not key:
        log(f"⚠️ 无SCT_KEY，跳过紧急推送: {title}", module=module)
        return False

    now_str = datetime.datetime.now().strftime('%H:%M')
    titled  = f"{title} {now_str}"
    if len(titled) > 32:
        titled = titled[:31] + '…'

    MAX_CONTENT = 4000
    if len(content) > MAX_CONTENT:
        content = content[:MAX_CONTENT - 30] + '\n\n…（内容过长已截断）'

    # short 摘要：取前80字（URGENT消息摘要需稍长，手机锁屏通知更完整）
    plain  = content.replace('#', '').replace('*', '').replace('`', '')
    plain  = ' '.join(plain.split())
    short  = plain[:80] + ('…' if len(plain) > 80 else '')

    for attempt in range(3):
        if _do_push(key, titled, content, short, module):
            log(f"🚨 紧急推送成功（第{attempt+1}次）: {title}", module=module)
            return True
        wait = 1.5 * (attempt + 1)
        log(f"⚠️ 紧急推送第{attempt+1}次失败，{wait:.1f}s后重试", module=module)
        if attempt < 2:
            time.sleep(wait)

    # 全部失败：入队兜底，下次 push_wechat 调用时重试
    _enqueue_push(titled, content, short)
    log(f"📥 紧急推送入队兜底: {title}", module=module)
    return False


def _do_push(key: str, title: str, content: str, short: str = '', module: str = '') -> bool:
    """执行实际推送，支持方糖 short 摘要字段"""
    url = f"https://sctapi.ftqq.com/{key}.send"
    payload = {'title': title, 'desp': content}
    if short:
        payload['short'] = short[:100]   # 方糖 short 字段上限约100字
    try:
        resp = requests.post(url, data=payload, timeout=15)
        if resp.status_code == 200:
            log("📱 推送成功", module=module)
            return True
        else:
            log(f"⚠️ 推送返回 {resp.status_code}", module=module)
            return False
    except Exception as e:
        log(f"⚠️ 推送失败: {e}", module=module)
        return False


def _enqueue_push(title: str, content: str, short: str = ''):
    """将推送任务入队"""
    with _push_lock:
        queue = []
        if os.path.exists(_push_queue_file):
            try:
                with open(_push_queue_file, 'r', encoding='utf-8') as f:
                    queue = json.load(f)
            except Exception:
                queue = []
        # 限制队列长度（最多50条，防止文件过大）
        queue.append({
            'title':   title,
            'content': content[:4000],  # P6-FIX: 与正式推送截断上限保持一致
            'short':   short[:100] if short else '',
            'time':    datetime.datetime.now().isoformat(),
            'retries': 0
        })
        queue = queue[-50:]
        try:
            with open(_push_queue_file, 'w', encoding='utf-8') as f:
                json.dump(queue, f, ensure_ascii=False)
        except Exception as e:
            log(f"⚠️ 推送队列写入失败: {e}")


def _flush_push_queue():
    """尝试发送队列中的失败推送"""
    if not os.path.exists(_push_queue_file):
        return
    with _push_lock:
        try:
            with open(_push_queue_file, 'r', encoding='utf-8') as f:
                queue = json.load(f)
        except Exception:
            return
        if not queue:
            return
        
        key = get_config('sct_key')
        remaining = []
        for item in queue:
            if item.get('retries', 0) >= 5:
                continue  # 超过5次放弃
            if _do_push(key, item['title'], item['content'], item.get('short', '')):
                log(f"📤 重试推送成功: {item['title'][:30]}")
            else:
                item['retries'] = item.get('retries', 0) + 1
                remaining.append(item)
        
        try:
            with open(_push_queue_file, 'w', encoding='utf-8') as f:
                json.dump(remaining, f, ensure_ascii=False)
        except Exception:
            pass


# ============================================================
# 9. 工具函数
# ============================================================

def normalize_code(code: str) -> str:
    """标准化股票代码，自动补全市场后缀"""
    code = str(code).strip().upper()
    if code.endswith(('.SZ', '.SH', '.BJ')):
        return code
    num = code.split('.')[0]
    if num.startswith(('000', '001', '002', '003', '300', '301')):
        return f"{num}.SZ"
    elif num.startswith(('600', '601', '603', '605', '688')):
        return f"{num}.SH"
    elif num.startswith(('4', '8', '83', '87', '9')):
        return f"{num}.BJ"
    return f"{num}.SZ"


def format_amount(wan_val) -> str:
    """格式化金额（万元单位）"""
    if wan_val is None:
        return "0万"
    abs_val = abs(float(wan_val))
    if abs_val >= 10000:
        return f"{float(wan_val)/10000:+.2f}亿"
    return f"{float(wan_val):+.0f}万"


def is_trading_time() -> bool:
    """判断是否在A股交易时段"""
    now = datetime.datetime.now()
    if now.weekday() >= 5:
        return False
    t = now.hour * 100 + now.minute
    return (925 <= t <= 1130) or (1300 <= t <= 1500)


def get_today_str() -> str:
    """获取北京时间今日日期字符串"""
    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.now(tz_bj).strftime('%Y%m%d')


def safe_json_load(filepath: str, default=None):
    """安全加载 JSON 文件，出错返回默认值"""
    try:
        if os.path.exists(filepath):
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        log(f"⚠️ JSON加载失败 {filepath}: {e}")
    return default if default is not None else {}


def safe_json_save(filepath: str, data, atomic: bool = True) -> bool:
    """
    安全保存 JSON，支持原子写入（先写临时文件再重命名，防止写到一半崩溃）
    注意：tmp 文件必须与目标文件在同一目录，否则跨文件系统 rename 会失败
    """
    try:
        dirpath = os.path.dirname(os.path.abspath(filepath))
        os.makedirs(dirpath, exist_ok=True)
        if atomic:
            # tmp 与目标文件同目录（同文件系统）
            tmp = os.path.join(dirpath, os.path.basename(filepath) + '.tmp')
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, filepath)
        else:
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        log_error(f"JSON保存失败 {filepath}", e)
        return False


def retry_on_exception(max_retries: int = 3, delay: float = 2.0,
                        exceptions=(Exception,), module: str = ''):
    """装饰器：函数级别重试"""
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except exceptions as e:
                    last_exc = e
                    if attempt < max_retries - 1:
                        wait = delay * (2 ** attempt)
                        log(f"⚠️ {func.__name__} 异常({attempt+1}/{max_retries})，{wait:.0f}s后重试: {e}",
                            module=module)
                        time.sleep(wait)
            log_error(f"{func.__name__} 重试 {max_retries} 次后失败", last_exc, module)
            raise last_exc
        return wrapper
    return decorator


# ============================================================
# 10. 健康自检
# ============================================================

def health_check(verbose: bool = True) -> dict:
    """系统健康自检，返回各组件状态"""
    results = {}
    
    # 路径检查
    results['base_path'] = os.path.isdir(BASE_PATH)
    results['track_path'] = os.path.isdir(TRACK_PATH)
    
    # Relay 连接检查
    try:
        resp = requests.get(f"http://127.0.0.1:5088/health", headers={"X-Auth-Token": get_config('relay_secret')}, timeout=5)
        results["relay"] = resp.json().get("status") == "ok"
    except Exception:
        results['relay'] = False
    
    # Tushare 连接检查
    try:
        pro = get_tushare_pro()
        results['tushare'] = pro is not None
    except Exception:
        results['tushare'] = False
    
    # AI Key 检查（仅验证非空）
    results['qwen_key']      = bool(get_config('qwen_key'))
    results['deepseek_key']  = bool(get_config('deepseek_key'))   # R1 + V3 共用同一 key
    results['sct_key']       = bool(get_config('sct_key'))
    
    if verbose:
        log("=" * 50)
        log("🔍 系统健康自检报告")
        for k, v in results.items():
            status = "✅" if v else "❌"
            log(f"  {status} {k}: {'正常' if v else '异常'}")
        log("=" * 50)
    
    return results


if __name__ == '__main__':
    health_check()


def relay_get_kline_minute(code=None, period: int = 5, limit: int = 12,
                           module: str = "",
                           codes=None, klt: int = None, lmt: int = None, fqt: int = 1):
    """
    兼容两种调用方式：
      旧版单码: relay_get_kline_minute(code, period=5, limit=12) -> list
      新版批量: relay_get_kline_minute(codes, klt=5, lmt=12)     -> dict
    relay接口: POST /api/kline/minute  body={codes:[...], klt, lmt, fqt}
    """
    _klt = klt if klt is not None else period
    _lmt = lmt if lmt is not None else limit

    if codes is not None:
        _codes = codes
        batch_mode = True
    elif isinstance(code, list):
        _codes = code
        batch_mode = True
    else:
        _codes = [code] if code else []
        batch_mode = False

    clean_codes = [str(c).split(".")[0][-6:] for c in _codes if c]
    if not clean_codes:
        return {} if batch_mode else []

    try:
        result = relay_post("/api/kline/minute",
                            {"codes": clean_codes, "klt": _klt, "lmt": _lmt, "fqt": fqt},
                            timeout=15, module=module)
        if result and result.get("data"):
            data = result["data"]
            ok = {k: v for k, v in data.items() if v}
            if len(ok) > 0:  # FIX: 只在有数据时打印
                log(f"K线完成: {len(ok)}/{len(clean_codes)} 只 klt={_klt}", module=module)
            if batch_mode:
                return ok
            else:
                return ok.get(clean_codes[0], [])
    except Exception as e:
        log(f"K线获取失败: {e}", module=module)

    return {} if batch_mode else []

def relay_get_kline_realtime_check(code: str, min_vol_ratio: float = 1.2,
                                    module: str = '') -> dict:
    """基于分钟K线计算量比/趋势/突破，供 Confirm 入场验证使用"""
    empty = {'vol_ratio_5m': 0, 'trend_5m': 'flat',
             'break_up': False, 'is_active': False, 'bars': []}
    try:
        klines = relay_get_kline_minute(code, period=5, limit=12, module=module)
        if not klines or len(klines) < 3:
            return empty

        closes  = [float(k.get('close', 0)) for k in klines]
        volumes = [float(k.get('volume', 0)) for k in klines]

        # 量比：最后一根 vs 前N根均量
        avg_vol   = sum(volumes[:-1]) / max(len(volumes) - 1, 1)
        vol_ratio = round(volumes[-1] / avg_vol, 2) if avg_vol > 0 else 0

        # 趋势：最后6根收盘方向
        recent = closes[-6:]
        if recent[-1] > recent[0] * 1.002:
            trend = 'up'
        elif recent[-1] < recent[0] * 0.998:
            trend = 'down'
        else:
            trend = 'flat'

        # 放量突破：量比>=2 且趋势向上
        break_up  = (vol_ratio >= 2.0 and trend == 'up')
        # 量能健康：量比>=阈值
        is_active = (vol_ratio >= min_vol_ratio)

        return {
            'vol_ratio_5m': vol_ratio,
            'trend_5m':     trend,
            'break_up':     break_up,
            'is_active':    is_active,
            'bars':         klines,
        }
    except Exception as e:
        log(f"⚠️ kline_realtime_check 失败 {code}: {e}", module=module)
        return empty


def summarize_kline_trend(klines: list) -> str:
    """将分钟K线列表转为 AI 可读的趋势摘要"""
    if not klines or len(klines) < 2:
        return ''
    recent = klines[-6:]
    closes  = [k['close'] for k in recent]
    volumes = [k.get('volume', 0) for k in recent]
    trend   = '上行' if closes[-1] > closes[0] else ('下行' if closes[-1] < closes[0] else '横盘')
    last_chg = recent[-1].get('chg_pct', 0)
    avg_vol  = sum(volumes[:-1]) / max(len(volumes) - 1, 1)
    vol_tag  = '放量' if volumes[-1] > avg_vol * 1.3 else ('缩量' if volumes[-1] < avg_vol * 0.7 else '平量')
    highs = [k['high'] for k in recent]
    lows  = [k['low']  for k in recent]
    return (f"近{len(recent)}根5分K 趋势:{trend} | 最后一根:{last_chg:+.2f}% | "
            f"量能:{vol_tag} | 区间:{min(lows):.2f}~{max(highs):.2f}")


# ============================================================
# MERGED: yoga_config.py + yoga_utils.py (2026-03-17)
# 向后兼容：from yoga_config import CFG → from jaeger_core import CFG
# ============================================================

class CFG:
    """向后兼容配置类，新代码请直接使用模块级变量或 get_config()。"""
    WECHAT_SCT_KEY   = SCT_KEY
    BASE_PATH        = BASE_PATH
    TRACK_PATH       = TRACK_PATH
    OUTPUT_PATH      = OUTPUT_PATH
    LOGS_PATH        = LOG_DIR
    INTEL_PATH       = INTEL_PATH
    TUSHARE_TOKEN    = TUSHARE_TOKEN
    TUSHARE_URL      = TUSHARE_URL
    RELAY_URL        = RELAY_URL
    RELAY_SECRET     = RELAY_SECRET
    SCT_KEY          = SCT_KEY
    QWEN_KEY         = QWEN_KEY
    GEMINI_KEY       = get_config('gemini_key', '')
    DEEPSEEK_KEY     = DEEPSEEK_KEY
    POLL_INTERVAL    = 30
    SUMMARY_INTERVAL = 1800
    MAX_AI_PER_HOUR  = 20
    POSITIONS_FILE      = os.path.join(TRACK_PATH, 'positions.json')
    REGIME_FILE         = os.path.join(TRACK_PATH, 'regime_today.json')
    TUNED_PARAMS_FILE   = os.path.join(TRACK_PATH, 'tuned_params.json')
    BACKTEST_STATS_FILE = os.path.join(TRACK_PATH, 'backtest_stats.json')


# 原 yoga_utils 独有工具函数
def fmt_amount(wan: float) -> str:
    if abs(wan) >= 10000:
        return f"{wan/10000:.1f}亿"
    return f"{wan:.0f}万"

def fmt_pct(pct: float) -> str:
    return f"{pct:+.2f}%"

def safe_float(v, default: float = 0.0) -> float:
    try: return float(v)
    except Exception: return default

def safe_int(v, default: int = 0) -> int:
    try: return int(v)
    except Exception: return default

def code6(code: str) -> str:
    return str(code).split('.')[0][-6:]

def strip_code(code: str) -> str:
    return code6(code)

def code_with_suffix(code: str) -> str:
    return normalize_code(code)

def is_trading_day(d=None) -> bool:
    d = d or datetime.date.today()
    return d.weekday() < 5

def now_beijing():
    return datetime.datetime.now()

def time_str(fmt: str = '%H:%M:%S') -> str:
    return datetime.datetime.now().strftime(fmt)

def secs_to_next_session(now=None) -> float:
    now = now or datetime.datetime.now()
    t = now.time()
    if t < datetime.time(9, 25):
        return (now.replace(hour=9, minute=25, second=0, microsecond=0) - now).total_seconds()
    if datetime.time(11, 30) < t < datetime.time(13, 0):
        return (now.replace(hour=13, minute=0, second=0, microsecond=0) - now).total_seconds()
    if t > datetime.time(15, 0):
        tmr = now + datetime.timedelta(days=1)
        return (tmr.replace(hour=9, minute=25, second=0, microsecond=0) - now).total_seconds()
    return 30.0

def load_positions(path: str = None) -> dict:
    p = path or os.path.join(TRACK_PATH, 'positions.json')
    return safe_json_load(p, {'positions': [], 'watch_list': [], 'closed_positions': []})

def save_positions(data: dict, path: str = None) -> bool:
    p = path or os.path.join(TRACK_PATH, 'positions.json')
    return safe_json_save(p, data)

# ── 兼容别名（sentinel 等模块依赖这些名字）──────────────────
fetch_snapshots       = relay_get_snapshots
fetch_fund_flow_batch = relay_get_fund_flows
safe_read_json        = safe_json_load
safe_write_json       = safe_json_save


# ══════════════════════════════════════════════════════════════
# V11.2: 统一 Watchlist 注入接口 — 供各策略模块调用
# ══════════════════════════════════════════════════════════════
def inject_watchlist(picks: list, source: str, max_inject: int = 5):
    """将策略选出的 picks 注入 watch_list。"""
    import datetime as _dt
    pos_file = os.path.join(TRACK_PATH, "positions.json")
    try:
        data = safe_json_load(pos_file, {"positions": [], "watch_list": []})
        watch = data.get("watch_list", [])
        existing = {w.get("ts_code", "") for w in watch}
        added, updated = 0, 0
        for p in picks[:max_inject]:
            tc = p.get("ts_code", "")
            if not tc:
                continue
            entry = {
                "ts_code":     tc,
                "name":        p.get("name", ""),
                "source":      source,
                "add_date":    _dt.datetime.now().strftime("%Y-%m-%d"),
                "add_price":   p.get("today_close", p.get("close", p.get("add_price", 0))),
                "stop_loss":   p.get("stop_loss", 0),
                "target":      p.get("target", p.get("target_1", 0)),
                "entry_zone_low":  p.get("entry_zone_low", p.get("entry_conservative", 0)),
                "entry_zone_high": p.get("entry_zone_high", p.get("entry_aggressive", 0)),
                "reason":      p.get("reason", p.get("entry_reason", "")),
            }
            if tc in existing:
                for w in watch:
                    if w.get("ts_code") == tc:
                        w.update(entry)
                        updated += 1
                        break
            else:
                watch.append(entry)
                existing.add(tc)
                added += 1
        data["watch_list"] = watch
        safe_json_save(pos_file, data)
        log(f"[{source}] Watchlist注入: 新增{added}只, 更新{updated}只")
        return added
    except Exception as e:
        log(f"[{source}] Watchlist注入失败: {e}")
        return 0
