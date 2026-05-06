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
# 0. 国内数据源代理绕过
# ============================================================
# macOS 系统代理（如 VPN/Clash）会被 Python requests 自动继承，
# 导致东方财富/同花顺/新浪等国内金融接口走代理后超时或被拒。
# 在此统一设置 NO_PROXY，确保 YOGA 所有模块直连国内数据源。
_DOMESTIC_DOMAINS = ','.join([
    '*.eastmoney.com', 'push2.eastmoney.com',     # 东方财富（行情/板块/龙虎榜）
    '*.10jqka.com.cn',                              # 同花顺
    '*.sina.com.cn', '*.finance.sina.com.cn',       # 新浪财经
    'api.tushare.pro',                               # Tushare
    '*.akshare.xyz',                                 # AkShare
    '127.0.0.1', 'localhost',                        # 本地 Relay
    '*.qq.com',                                      # 腾讯行情
])
_existing_no_proxy = os.environ.get('NO_PROXY', os.environ.get('no_proxy', ''))
if _existing_no_proxy:
    os.environ['NO_PROXY'] = _existing_no_proxy + ',' + _DOMESTIC_DOMAINS
else:
    os.environ['NO_PROXY'] = _DOMESTIC_DOMAINS
os.environ['no_proxy'] = os.environ['NO_PROXY']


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

# 本地 trade_cal 过期时的安全覆盖；刷新正式日历后仍以显式日期为准。
TRADING_DAY_OVERRIDES = {
    '20260101': False,
    '20260102': False,
    '20260103': False,
    '20260104': False,
    '20260214': False,
    '20260215': False,
    '20260216': False,
    '20260217': False,
    '20260218': False,
    '20260219': False,
    '20260220': False,
    '20260221': False,
    '20260222': False,
    '20260223': False,
    '20260224': True,
    '20260228': False,
    '20260404': False,
    '20260405': False,
    '20260406': False,
    '20260407': True,
    '20260501': False,
    '20260502': False,
    '20260503': False,
    '20260504': False,
    '20260505': False,
    '20260506': True,
    '20260509': False,
    '20260619': False,
    '20260620': False,
    '20260621': False,
    '20260622': True,
    '20260920': False,
    '20260925': False,
    '20260926': False,
    '20260927': False,
    '20260928': True,
    '20261001': False,
    '20261002': False,
    '20261003': False,
    '20261004': False,
    '20261005': False,
    '20261006': False,
    '20261007': False,
    '20261008': True,
    '20261010': False,
}
INTEL_PATH  = os.path.join(BASE_PATH, 'intel')

for _d in [TRACK_PATH, OUTPUT_PATH, LOG_DIR, INTEL_PATH]:
    os.makedirs(_d, exist_ok=True)


# ============================================================
# 2. 统一配置中心
# ============================================================

_CONFIG_FILE = os.path.join(BASE_PATH, 'config.json')
_LOCAL_CONFIG_FILE = os.path.join(BASE_PATH, 'config.local.json')
_config_cache = {}
_local_config_cache = {}
_config_mtime = 0
_local_config_mtime = 0

_DEFAULT_CONFIG = {
    # 基础设施
    # ★ 迁移后 relay 与主策略同机运行，改为本地回环地址
    'relay_url':    'http://127.0.0.1:5088',
    'relay_secret': '',
    'tushare_token': '',
    'tushare_url':  'http://api.tushare.pro',
    # 推送
    'sct_key':      '',
    # AI Key（全国内，无境外依赖）
    # 降级链：Qwen-Max → DeepSeek-R1 → DeepSeek-V3
    # deepseek_key 同时用于 R1（deepseek-reasoner）和 V3（deepseek-chat）
    'qwen_key':     '',
    'deepseek_key': '',
    'kimi_key':     '',
    'openai_api_key': '',
    'openai_base_url': 'https://api.openai.com/v1/chat/completions',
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
    'push_summary_file': os.path.join(TRACK_PATH, 'push_summary_queue.json'),
    # 推送重试队列最大保留时长（秒）——防止网络恢复后补发过期告警造成误判
    'push_retry_max_age_sec': 6 * 3600,
    # 投资者视角汇总推送：默认15分钟或累计3条时汇总一次
    'push_summary_interval_sec': 15 * 60,
    'push_summary_batch_size': 3,
}


def _load_json_if_changed(path: str, cache_name: str) -> dict:
    """加载 JSON 文件，文件未变化时复用缓存。"""
    global _config_cache, _local_config_cache, _config_mtime, _local_config_mtime
    cache = _config_cache if cache_name == "config" else _local_config_cache
    current_mtime = _config_mtime if cache_name == "config" else _local_config_mtime
    try:
        if os.path.exists(path):
            mtime = os.path.getmtime(path)
            if mtime != current_mtime:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if cache_name == "config":
                    _config_cache = data
                    _config_mtime = mtime
                    return _config_cache
                _local_config_cache = data
                _local_config_mtime = mtime
                return _local_config_cache
    except Exception:
        pass
    return cache


def get_config(key: str, default=None):
    """获取配置项，支持环境变量、本机覆盖文件和热重载。"""
    _load_json_if_changed(_CONFIG_FILE, "config")
    _load_json_if_changed(_LOCAL_CONFIG_FILE, "local")

    # 优先顺序：环境变量 > 本机覆盖文件 > 主配置文件 > 默认值
    env_key = f'YOGA_{key.upper()}'
    val = os.environ.get(env_key)
    if val is None:
        val = _local_config_cache.get(key)
    if val is None:
        val = _config_cache.get(key)
    if val is None:
        val = _DEFAULT_CONFIG.get(key, default)
    return val


def load_config_dict() -> dict:
    """返回合并后的配置字典，供仍然需要整包配置的模块使用。"""
    _load_json_if_changed(_CONFIG_FILE, "config")
    _load_json_if_changed(_LOCAL_CONFIG_FILE, "local")

    merged = dict(_DEFAULT_CONFIG)
    merged.update(_config_cache)
    merged.update(_local_config_cache)

    # 环境变量覆盖顶层简单键
    for key in list(merged.keys()):
        env_key = f'YOGA_{key.upper()}'
        if env_key in os.environ:
            merged[key] = os.environ[env_key]

    if isinstance(merged.get("kaipanla"), dict):
        merged["kaipanla"] = dict(merged["kaipanla"])
        local_kpl = _local_config_cache.get("kaipanla", {}) if isinstance(_local_config_cache.get("kaipanla"), dict) else {}
        file_kpl = _config_cache.get("kaipanla", {}) if isinstance(_config_cache.get("kaipanla"), dict) else {}
        merged["kaipanla"].update(file_kpl)
        merged["kaipanla"].update(local_kpl)
        for k in ("user_id", "token", "device_id"):
            env_key = f"YOGA_KPL_{k.upper()}"
            if env_key in os.environ:
                merged["kaipanla"][k] = os.environ[env_key]

    return merged


# 常用配置快捷方式
RELAY_URL    = get_config('relay_url')
RELAY_SECRET = get_config('relay_secret')
SCT_KEY      = get_config('sct_key')
QWEN_KEY      = get_config('qwen_key')
DEEPSEEK_KEY  = get_config('deepseek_key')
KIMI_KEY      = get_config('kimi_key')
TUSHARE_TOKEN = get_config('tushare_token')
TUSHARE_URL   = get_config('tushare_url')

QWEN_URL      = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
DEEPSEEK_URL  = 'https://api.deepseek.com/chat/completions'
KIMI_URL      = 'https://api.moonshot.cn/v1/chat/completions'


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


def prepare_tushare_runtime(token: str = '') -> bool:
    """
    Prepare Tushare without writing credentials into the user home directory.

    `tushare.set_token()` writes ~/tk.csv as a side effect. That is brittle for
    sandboxed services and test runners, and it also spreads credentials outside
    the YOGA config boundary. Tushare also honors TUSHARE_TOKEN/TS_TOKEN, so keep
    the token in-process and pass it to pro_api() directly.
    """
    token = token or get_config('tushare_token', '')
    if not token:
        return False
    os.environ['TUSHARE_TOKEN'] = token
    os.environ['TS_TOKEN'] = token
    return True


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
                prepare_tushare_runtime(token)
                pro = ts.pro_api(token)
                # 设置自定义代理 URL（私有节点，无频率限制）
                if url:
                    try:
                        # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = url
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
    'kimi':        {'fail': 0, 'open': False, 'last_fail': 0},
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


def call_qwen(prompt: str, timeout: int = None, module: str = '',
              max_tokens: int = 2048, temperature: float = 0.0) -> str | None:
    """调用通义千问（首选）"""
    if not _check_ai_circuit('qwen'):
        return None
    timeout = timeout or get_config('ai_timeout', 60)
    key = get_config('qwen_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'qwen-max',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'temperature': temperature,  # [V17.3-P0] 默认0消除非确定性(防止矛盾输出)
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


def call_kimi(prompt: str, timeout: int = None, module: str = '',
              model: str = 'kimi-k2.5',
              max_tokens: int = 2048,
              response_format: dict | None = None) -> str | None:
    """调用 Kimi，适合中文长上下文摘要与结构化输出。"""
    if not _check_ai_circuit('kimi'):
        return None
    timeout = timeout or get_config('ai_timeout', 60)
    key = get_config('kimi_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'thinking': {'type': 'disabled'},
    }
    if response_format:
        payload['response_format'] = response_format
    log(f"🤖 [Kimi] 调用中... ({model})", module=module)
    for attempt in range(2):
        try:
            resp = requests.post(KIMI_URL, json=payload, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                text = resp.json()['choices'][0]['message']['content']
                log("✅ Kimi 响应成功", module=module)
                _ai_circuit['kimi']['fail'] = 0
                return text
            elif resp.status_code == 429:
                wait = 8 * (attempt + 1)
                log(f"⚠️ Kimi 429限流，{wait}s后重试", module=module)
                time.sleep(wait)
            else:
                log(f"❌ Kimi HTTP {resp.status_code}: {resp.text[:200]}", module=module)
                if resp.status_code in (400, 401, 403):
                    _ai_circuit['kimi']['open'] = True
                    _ai_circuit['kimi']['last_fail'] = time.time()
                    _ai_circuit['kimi']['fail'] = _AI_FAIL_THRESHOLD
                    log("🔴 Kimi 鉴权/配置不可用，5分钟内不再重试", module=module)
                _record_ai_fail('kimi')
                return None
        except Exception as e:
            log(f"⚠️ Kimi 异常({attempt+1}/2): {e}", module=module)
    _record_ai_fail('kimi')
    return None


def call_qwen_thinking(prompt: str, timeout: int = None, module: str = '',
                       budget: int = 8192, max_tokens: int = 8192):
    """调用 Qwen3-Max-Thinking — 带慢思考推理链，用于高精度决策

    Args:
        budget:     最大思考token数（-1=无限制，8192=适中，38000=最深）
        max_tokens: 最终输出最大tokens（不含思考部分）

    Returns:
        最终答案文本（思考链已内部消费，不推送给用户）
    """
    if not _check_ai_circuit('qwen'):
        return None
    timeout = timeout or 300   # V14.3: Thinking 推理需要更长超时
    key = get_config('qwen_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'qwen3-max',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'stream': False,
        'enable_thinking': True,
        'thinking_budget': budget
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

def call_deepseek_r1(prompt: str, timeout: int = None, module: str = '',
                     max_tokens: int = 2048) -> str | None:
    """调用 DeepSeek-R1 推理模型（二级降级）"""
    if not _check_ai_circuit('deepseek_r1'):
        return None
    timeout = timeout or 90
    key = get_config('deepseek_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}
    payload = {
        'model': 'deepseek-reasoner',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens
    }
    log('🤖 [DeepSeek-R1] 二级降级调用...', module=module)
    try:
        resp = requests.post(DEEPSEEK_URL, json=payload, headers=headers, timeout=timeout)
        if resp.status_code == 200:
            msg = resp.json()['choices'][0]['message']
            text = msg.get('content') or ''
            if not text.strip() and msg.get('reasoning_content'):
                text = msg['reasoning_content']
                log(f'⚠️ DeepSeek-R1 content为空，改用 reasoning_content ({len(text)}字)', module=module)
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


# ═══════════════════════════════════════════════════════════
# [V14.0] 带 3 级 Fallback 的 AI 调用统一入口
# ═══════════════════════════════════════════════════════════

def call_ai_with_fallback(prompt: str, fallback_fn=None,
                          module: str = '', fast: bool = True,
                          min_len: int = 10) -> str:
    """
    带 3 级 Fallback 的 AI 调用统一入口

    Level 1: LLM 调用（call_ai_chain_fast 或 call_ai_chain）
    Level 2: LLM 失败 → 升级到全链路重试（不同模型）
    Level 3: 全部失败 → 执行 fallback_fn(prompt) 规则化降级

    永远不返回 None，至少返回空字符串
    """
    tag = module or 'AI-Fallback'

    # Level 1
    ai_fn = call_ai_chain_fast if fast else call_ai_chain
    result = ai_fn(prompt, module=tag)
    if result and len(result.strip()) > min_len:
        return result

    # Level 2: 升级模型
    if fast:
        log(f'⬇️ [Fallback L2] fast失败，升级全链路 [{tag}]', module=tag)
        result = call_ai_chain(prompt, module=tag)
        if result and len(result.strip()) > min_len:
            return result

    # Level 3: 规则化降级
    if fallback_fn:
        log(f'⬇️ [Fallback L3] AI全部失败，执行规则降级 [{tag}]', module=tag)
        try:
            fallback_result = fallback_fn(prompt)
            if fallback_result:
                return fallback_result
        except Exception as e:
            log(f'❌ [Fallback L3] 规则降级也失败: {e} [{tag}]', module=tag)

    log(f'❌ [Fallback] 三级全部失败 [{tag}]', module=tag)
    return ''

def call_deepseek(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """兼容别名 → 路由至 call_deepseek_r1"""
    return call_deepseek_r1(prompt, timeout=timeout, module=module)


def call_gemini(prompt: str, timeout: int = None, module: str = '') -> str | None:
    """兼容别名 → Gemini 已移除，降级至 call_deepseek_v3"""
    log('⚠️ call_gemini 已废弃（Gemini 境外依赖已移除），自动路由至 DeepSeek-V3', module=module)
    return call_deepseek_v3(prompt, timeout=timeout, module=module)


# ============================================================
# 7.4 [V20.5] Qwen Function Calling — Hermes Tool Use 引擎
# ============================================================

def call_qwen_with_tools(prompt: str, tools: list, tool_executor,
                         system_prompt: str = '',
                         max_rounds: int = 5, timeout: int = None,
                         module: str = '') -> str | None:
    """
    带 Function Calling 的 Qwen-Max 多轮对话。

    流程:
      1. 发送 prompt + tools schema 到 Qwen-Max
      2. 如果 Qwen 返回 tool_calls → 执行工具 → 将结果追加到 messages
      3. 重复直到 Qwen 返回最终文本回答（或达到 max_rounds）
      4. 降级: Qwen 不支持 tools 时，自动回退到普通 prompt 模式

    Args:
        prompt:        用户提问
        tools:         工具 schema 列表（Qwen Function Calling 格式）
        tool_executor: 工具执行函数 fn(tool_name, arguments) -> str
        system_prompt: 系统提示词（可选）
        max_rounds:    最多工具调用轮次
        timeout:       超时秒数（默认90s）
        module:        日志模块名

    Returns:
        最终分析文本，全部失败返回 None
    """
    if not _check_ai_circuit('qwen'):
        log('⚠️ Qwen 熔断中，Tool Use 降级为普通模式', module=module)
        return call_ai_chain(prompt, module=module)

    timeout = timeout or 90
    key = get_config('qwen_key')
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}

    # 构建初始 messages
    messages = []
    if system_prompt:
        messages.append({'role': 'system', 'content': system_prompt})
    messages.append({'role': 'user', 'content': prompt})

    total_tool_calls = 0

    for round_idx in range(max_rounds + 1):
        payload = {
            'model': 'qwen-max',
            'messages': messages,
            'tools': tools,
            'max_tokens': 4096,
            'temperature': 0.1,
        }

        log(f'🔧 [ToolUse] 第{round_idx+1}轮请求 (messages={len(messages)}条)',
            module=module)

        try:
            resp = requests.post(QWEN_URL, json=payload, headers=headers, timeout=timeout)
        except requests.exceptions.Timeout:
            log(f'❌ [ToolUse] 请求超时({timeout}s)', module=module)
            _record_ai_fail('qwen')
            break
        except Exception as e:
            log(f'❌ [ToolUse] 请求异常: {e}', module=module)
            _record_ai_fail('qwen')
            break

        if resp.status_code == 429:
            log('⚠️ [ToolUse] Qwen 429限流', module=module)
            time.sleep(10)
            continue

        if resp.status_code != 200:
            err_text = resp.text[:200]
            log(f'❌ [ToolUse] Qwen HTTP {resp.status_code}: {err_text}', module=module)
            # 如果是 tools 参数不支持的错误，降级到普通模式
            if 'tool' in err_text.lower() or 'function' in err_text.lower():
                log('⬇️ [ToolUse] Qwen 不支持 tools 参数，降级为普通模式', module=module)
                return call_ai_chain(prompt, module=module)
            _record_ai_fail('qwen')
            break

        data = resp.json()
        choice = data.get('choices', [{}])[0]
        msg = choice.get('message', {})
        finish_reason = choice.get('finish_reason', '')

        # 情况 A: Qwen 返回 tool_calls → 执行工具
        tool_calls = msg.get('tool_calls', [])
        if tool_calls:
            # 先把 assistant 的 tool_calls 消息加入上下文
            messages.append(msg)

            for tc in tool_calls:
                func_info = tc.get('function', {})
                tool_name = func_info.get('name', '')
                try:
                    arguments = json.loads(func_info.get('arguments', '{}'))
                except json.JSONDecodeError:
                    arguments = {}

                total_tool_calls += 1
                log(f'🔧 [ToolUse] 调用工具 #{total_tool_calls}: '
                    f'{tool_name}({json.dumps(arguments, ensure_ascii=False)[:100]})',
                    module=module)

                # 执行工具
                tool_result = tool_executor(tool_name, arguments)

                # 将工具结果追加到 messages
                messages.append({
                    'role': 'tool',
                    'tool_call_id': tc.get('id', ''),
                    'name': tool_name,
                    'content': tool_result,
                })

            # 检查工具调用次数上限
            if total_tool_calls >= max_rounds * 2:
                log(f'⚠️ [ToolUse] 工具调用达到上限({total_tool_calls}次)，强制结束',
                    module=module)
                # 追加一条提示让 Qwen 总结
                messages.append({
                    'role': 'user',
                    'content': '工具调用次数已达上限，请基于已获取的数据给出最终分析。'
                })
            continue  # 下一轮，让 Qwen 处理工具结果

        # 情况 B: Qwen 返回最终文本回答
        content = msg.get('content', '')
        if content:
            log(f'✅ [ToolUse] 完成！共{total_tool_calls}次工具调用，'
                f'{round_idx+1}轮对话，回答{len(content)}字符',
                module=module)
            _ai_circuit['qwen']['fail'] = 0
            return content

        # 异常: 既没有 tool_calls 也没有 content
        log(f'⚠️ [ToolUse] 第{round_idx+1}轮返回空（finish={finish_reason}）',
            module=module)
        break

    # 所有轮次结束仍未得到最终回答 → 降级
    log('⬇️ [ToolUse] 多轮调用未成功，降级为普通 AI 链', module=module)
    return call_ai_chain(prompt, module=module)


# ============================================================
# 7.5 [V19.0] 本地大模型调用 (Ollama / Mac M4 Edge Computing)
# ============================================================

OLLAMA_URL = 'http://localhost:11434/api/generate'
_OLLAMA_DEFAULT_MODEL = 'yoga-llama-enhanced'

def call_local_ollama(prompt: str, model: str = None, timeout: int = 30,
                      module: str = '', max_tokens: int = 2048) -> str | None:
    """
    [V19.0] 调用 Mac 本地 Ollama 模型 — 零延迟、零成本、无限调用。

    适用场景：
    - 舆情情绪打分（单一判断任务）
    - JSON 格式修复（括号补全）
    - 盘中告警话术生成

    不适用场景（应使用云端）：
    - 核心选股决策（需要 100B+ 参数级推理）
    - 长上下文多维度交叉验证

    Args:
        prompt:     提示词
        model:      Ollama 模型名（默认 yoga-llama-enhanced）
        timeout:    超时秒数（默认30s，本地模型通常3s内返回）
        module:     日志模块标识
        max_tokens: 最大生成 token 数
    Returns:
        模型回复文本，失败返回 None
    """
    model = model or _OLLAMA_DEFAULT_MODEL
    payload = {
        'model': model,
        'prompt': prompt,
        'stream': False,
        'options': {
            'num_predict': max_tokens,
            'temperature': 0.1,  # 低温度保证确定性输出
        }
    }
    try:
        resp = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            text = data.get('response', '')
            dur = data.get('total_duration', 0) / 1e9
            log(f'✅ [Local] {model} 响应成功 ({dur:.1f}s)', module=module)
            return text.strip() if text else None
        else:
            log(f'❌ [Local] Ollama HTTP {resp.status_code}', module=module)
            return None
    except requests.exceptions.ConnectionError:
        log(f'⚠️ [Local] Ollama 服务未运行 (localhost:11434)', module=module)
        return None
    except requests.exceptions.Timeout:
        log(f'⚠️ [Local] Ollama 超时 ({timeout}s)', module=module)
        return None
    except Exception as e:
        log(f'⚠️ [Local] Ollama 异常: {e}', module=module)
        return None


def call_ai_local_fast(prompt: str, timeout: int = 30, module: str = '',
                       label: str = '') -> str | None:
    """
    [V19.0] 本地优先快速链 — 优先走本地（零延迟），失败回退云端。
    顺序：Local Ollama → DeepSeek-V3 → Qwen-Max

    适用于：舆情打分、格式修复、告警话术等高频轻量任务。
    """
    tag = label or module or 'AI-LocalFast'

    # Level 1: 本地
    result = call_local_ollama(prompt, timeout=timeout, module=tag)
    if result and len(result.strip()) > 5:
        return result

    # Level 2: 云端回退
    log(f'⬇️ [LocalFast] 本地失败，回退云端 DeepSeek-V3 [{tag}]', module=tag)
    result = call_deepseek_v3(prompt, timeout=60, module=tag)
    if result:
        return result

    log(f'⬇️ [LocalFast] V3失败，回退 Qwen-Max [{tag}]', module=tag)
    return call_qwen(prompt, timeout=60, module=tag)


def call_ai_news_summary(prompt: str, timeout: int = 60, module: str = '',
                         label: str = '') -> str | None:
    """
    新闻汇总专用链：Kimi → Qwen-Max → DeepSeek-V3
    目标是提升中文长文本压缩与稳定表达。
    """
    tag = label or module or 'AI-NewsSummary'

    result = call_kimi(prompt, timeout=timeout, module=tag, max_tokens=1200)
    if result:
        return result

    log(f'⬇️ [NewsSummary] Kimi失败，回退 Qwen-Max [{tag}]', module=tag)
    result = call_qwen(prompt, timeout=timeout, module=tag)
    if result:
        return result

    log(f'⬇️ [NewsSummary] Qwen失败，回退 DeepSeek-V3 [{tag}]', module=tag)
    return call_deepseek_v3(prompt, timeout=timeout, module=tag)


def call_ai_json(prompt: str, timeout: int = 60, module: str = '',
                 label: str = '', preferred_chain: tuple[str, ...] | None = None,
                 max_tokens: int = 1800) -> str | None:
    """
    通用结构化 JSON 调用入口。
    默认链路: Qwen-Max JSON → DeepSeek-V3 JSON → Kimi JSON
    """
    tag = label or module or 'AI-JSON'
    json_mode = {'type': 'json_object'}
    chain = preferred_chain or ('qwen', 'deepseek_v3', 'kimi')

    for model_name in chain:
        if model_name == 'qwen':
            result = _call_json_model(
                QWEN_URL,
                get_config('qwen_key'),
                'qwen-max',
                prompt,
                timeout,
                tag,
                max_tokens=max_tokens,
            )
        elif model_name == 'deepseek_v3':
            result = _call_json_model(
                DEEPSEEK_URL,
                get_config('deepseek_key'),
                'deepseek-chat',
                prompt,
                timeout,
                tag,
                max_tokens=max_tokens,
            )
        elif model_name == 'kimi':
            result = call_kimi(
                prompt,
                timeout=timeout,
                module=tag,
                max_tokens=max_tokens,
                response_format=json_mode,
            )
        else:
            log(f'⚠️ [AI-JSON] 未知模型链路: {model_name}', module=tag)
            continue

        if result:
            return result

        log(f'⬇️ [AI-JSON] {model_name}失败，尝试下一模型 [{tag}]', module=tag)

    return None


def call_ai_news_json(prompt: str, timeout: int = 60, module: str = '',
                      label: str = '') -> str | None:
    """
    新闻结构化专用链：Kimi JSON → Qwen-Max JSON → DeepSeek-V3 JSON
    目标是提升严格 JSON 输出稳定性。
    """
    return call_ai_json(
        prompt,
        timeout=timeout,
        module=module,
        label=label or 'AI-NewsJSON',
        preferred_chain=('kimi', 'qwen', 'deepseek_v3'),
        max_tokens=1800,
    )


def _call_json_model(api_url: str, api_key: str, model: str, prompt: str,
                     timeout: int, module: str = '',
                     max_tokens: int = 1800) -> str | None:
    """OpenAI 兼容 JSON mode 调用。"""
    headers = {'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'}
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'temperature': 0.0,
        'response_format': {'type': 'json_object'},
    }
    try:
        resp = requests.post(api_url, json=payload, headers=headers, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()['choices'][0]['message']['content']
        log(f'⚠️ JSON模型HTTP {resp.status_code}: {resp.text[:200]}', module=module)
    except Exception as e:
        log(f'⚠️ JSON模型异常: {e}', module=module)
    return None


# ============================================================
# 8. 微信推送加固（本地持久化队列）
# ============================================================

_push_queue_file = get_config('push_retry_file',
                              os.path.join(TRACK_PATH, 'push_retry_queue.json'))
_push_lock = threading.Lock()
_push_summary_file = get_config('push_summary_file',
                                os.path.join(TRACK_PATH, 'push_summary_queue.json'))
_summary_lock = threading.Lock()

_INTERRUPT_PUSH_MODULES = {
    'AI_Sentry',
    'AuctionJudge',
    'DualMode',
    'DualMode-RT',
    'LiveRisk',
}

_SUMMARY_PUSH_MODULES = {
    'Brain',
    'CopilotPush',
    'Hunter',
    'NarrativeTracker',
    'NewsRadar',
    'PREMARKET',
    'Vision',
}

_LOG_ONLY_PUSH_MODULES = {
    'MORNING_CHECK',
    'Monitor',
    'SignalTracker',
}

_SUMMARY_TITLE_KEYWORDS = (
    'Vision',
    '盘中摘要',
    '消息雷达',
    '盘前竞价情绪速递',
    '龙头追踪',
)

_LOG_ONLY_TITLE_KEYWORDS = (
    '监控 | 无标的',
    '监控 | 行情不可用',
    '巡检',
    '自修复',
    'Morning Check',
)


def _classify_investor_push_route(title: str, module: str, urgent: bool) -> str:
    """按投资者视角为推送分层：interrupt / summary / log_only。"""
    if urgent:
        return 'interrupt'

    module_name = (module or '').strip()

    if module_name in _LOG_ONLY_PUSH_MODULES:
        return 'log_only'
    if module_name in _INTERRUPT_PUSH_MODULES:
        return 'interrupt'
    if module_name in _SUMMARY_PUSH_MODULES:
        return 'summary'

    for keyword in _LOG_ONLY_TITLE_KEYWORDS:
        if keyword in title:
            return 'log_only'

    for keyword in _SUMMARY_TITLE_KEYWORDS:
        if keyword in title:
            return 'summary'

    return 'interrupt'


def _load_summary_queue_state() -> dict:
    """读取汇总推送队列状态。"""
    if not os.path.exists(_push_summary_file):
        return {'date': datetime.datetime.now().strftime('%Y%m%d'), 'items': [], 'last_flush_ts': 0.0}

    try:
        with open(_push_summary_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {'date': datetime.datetime.now().strftime('%Y%m%d'), 'items': [], 'last_flush_ts': 0.0}
        items = data.get('items', [])
        if not isinstance(items, list):
            items = []
        today = datetime.datetime.now().strftime('%Y%m%d')
        if data.get('date') != today:
            items = []
        last_flush_ts = float(data.get('last_flush_ts', 0.0) or 0.0)
        return {'date': today, 'items': items, 'last_flush_ts': last_flush_ts}
    except Exception:
        return {'date': datetime.datetime.now().strftime('%Y%m%d'), 'items': [], 'last_flush_ts': 0.0}


def _save_summary_queue_state(state: dict):
    """持久化汇总推送队列状态。"""
    try:
        state = dict(state)
        state['date'] = datetime.datetime.now().strftime('%Y%m%d')
        with open(_push_summary_file, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)
    except Exception as e:
        log(f"⚠️ 汇总推送队列写入失败: {e}", module='PushRouter')


def _enqueue_summary_push(title: str, short: str, module: str):
    """把低打扰消息加入汇总队列。"""
    with _summary_lock:
        state = _load_summary_queue_state()
        items = state.get('items', [])
        now_ts = time.time()
        signature = f"{module}|{title}|{short}"
        filtered = [item for item in items if item.get('sig') != signature]
        filtered.append({
            'title': title[:64],
            'short': short[:120],
            'module': module or 'YOGA',
            'ts': now_ts,
            'time': datetime.datetime.now().strftime('%H:%M'),
            'sig': signature,
        })
        state['items'] = filtered[-50:]
        _save_summary_queue_state(state)


def _build_summary_digest(items: list) -> tuple[str, str, str]:
    """构造汇总推送正文。"""
    now_label = datetime.datetime.now().strftime('%H:%M')
    title = f"🧾 YOGA盘中汇总 {len(items)}条 | {now_label}"
    lines = [f"## 🧾 可汇总消息 {len(items)} 条\n"]
    for item in items:
        module = item.get('module', 'YOGA')
        item_time = item.get('time', '--:--')
        short = item.get('short', item.get('title', ''))[:90]
        lines.append(f"- [{item_time}] [{module}] {short}")
    body = '\n'.join(lines)
    short = f"盘中汇总 {len(items)} 条： " + '；'.join(
        item.get('short', item.get('title', ''))[:18] for item in items[:3]
    )
    return title, body, short[:100]


def _flush_summary_queue(force: bool = False) -> bool:
    """按阈值或时间窗口发送汇总消息。"""
    key = get_config('sct_key')
    if not key:
        return False

    with _summary_lock:
        state = _load_summary_queue_state()
        items = state.get('items', [])
        if not items:
            return False

        now_ts = time.time()
        interval_sec = int(get_config('push_summary_interval_sec', 15 * 60) or 15 * 60)
        batch_size = int(get_config('push_summary_batch_size', 3) or 3)
        oldest_ts = float(items[0].get('ts', now_ts) or now_ts)
        oldest_age = max(0.0, now_ts - oldest_ts)

        if not force and len(items) < batch_size and oldest_age < interval_sec:
            return False

        title, body, short = _build_summary_digest(items)
        success = _do_push(key, title, body, short, module='PushRouter')
        if not success:
            return False

        state['items'] = []
        state['last_flush_ts'] = now_ts
        _save_summary_queue_state(state)
        log(f"🧾 汇总推送已发送: {len(items)} 条", module='PushRouter')
        return True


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

    route = _classify_investor_push_route(title, module, urgent=False)

    if route == 'log_only':
        log(f"🔕 投资者分级=仅日志 | {title}", module=module or 'PushRouter')
        return True

    if route == 'summary':
        _enqueue_summary_push(title, short, module)
        _flush_summary_queue(force=False)
        log(f"🧾 投资者分级=汇总 | {title}", module=module or 'PushRouter')
        return True

    # 先尝试发送待重试队列
    _flush_push_queue()
    _flush_summary_queue(force=False)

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

    # 紧急消息始终直达，但在发送前顺手检查一次汇总队列是否到期。
    _flush_summary_queue(force=False)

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
        now_ts = time.time()
        sig = f"{title}\n{content[:200]}"
        # 去重：同标题+正文前缀视为同一条，保留最新
        queue = [q for q in queue if q.get('sig') != sig]
        # 限制队列长度（最多50条，防止文件过大）
        queue.append({
            'title':   title,
            'content': content[:4000],  # P6-FIX: 与正式推送截断上限保持一致
            'short':   short[:100] if short else '',
            'time':    datetime.datetime.now().isoformat(),
            'ts':      now_ts,
            'sig':     sig,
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
        max_age = int(get_config('push_retry_max_age_sec', 6 * 3600))
        now_ts = time.time()
        remaining = []
        for item in queue:
            item_ts = float(item.get('ts', 0) or 0)
            # 兼容旧队列：没有 ts 的历史项一律按过期处理，避免深夜补发“陈年告警”
            if item_ts <= 0 or now_ts - item_ts > max_age:
                log(f"🧹 丢弃过期推送: {item.get('title','')[:30]}")
                continue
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

def _date_str(d=None) -> str:
    d = d or datetime.date.today()
    if isinstance(d, datetime.datetime):
        return d.strftime('%Y%m%d')
    if isinstance(d, datetime.date):
        return d.strftime('%Y%m%d')
    return str(d).replace('-', '')


def _daily_cache_has_market_data(day: str) -> bool:
    cache_dir = os.path.join(BASE_PATH, 'daily_cache', day)
    for name in ('daily.csv', 'daily_basic.csv'):
        path = os.path.join(cache_dir, name)
        if not os.path.exists(path) or os.path.getsize(path) <= 32:
            return False
    return True


def _trade_calendar_status(day: str):
    if day in TRADING_DAY_OVERRIDES:
        return TRADING_DAY_OVERRIDES[day]
    cal_path = os.path.join(BASE_PATH, 'factor_backtest', 'data', 'trade_cal.csv')
    if not os.path.exists(cal_path):
        return None
    try:
        import csv
        latest = ''
        found = None
        with open(cal_path, 'r', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                cal_date = str(row.get('cal_date', '')).replace('-', '')
                if not cal_date:
                    continue
                latest = max(latest, cal_date)
                if cal_date == day:
                    found = str(row.get('is_open', '')).strip() == '1'
        if found is not None:
            return found
        if latest and day > latest:
            return None
    except Exception:
        return None
    return None


def is_trading_day(d=None) -> bool:
    """Local-first A-share trading day check; avoids treating holidays as weekdays."""
    day = _date_str(d)
    if _daily_cache_has_market_data(day):
        return True
    cal_status = _trade_calendar_status(day)
    if cal_status is not None:
        return cal_status
    try:
        dt = datetime.datetime.strptime(day, '%Y%m%d').date()
    except ValueError:
        dt = datetime.date.today()
    return dt.weekday() < 5

def now_beijing():
    return datetime.datetime.now()

def time_str(fmt: str = '%H:%M:%S') -> str:
    return datetime.datetime.now().strftime(fmt)

def secs_to_next_session(now=None) -> float:
    now = now or datetime.datetime.now()
    if now.weekday() >= 5:
        days_ahead = 7 - now.weekday()
        next_session = (now + datetime.timedelta(days=days_ahead)).replace(
            hour=9, minute=25, second=0, microsecond=0
        )
        return max(30.0, (next_session - now).total_seconds())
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
