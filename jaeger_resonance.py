"""
jaeger_resonance.py — 共振调度器 v1.0
============================================================
📡 数据层（三路信号，全部通过本地 relay_server 获取）：
  路1 行情异动  → relay POST /api/snapshot/batch（腾讯行情，60s）
  路2 快讯命中  → 读 track/news_brief_YYYYMMDD.json（NewsRadar 已写入，不重复抓）
  路3 板块资金  → relay GET /api/akshare/block_flow?sector=industry（5min缓存）

🎯 共振规则：同一标的 ≥2路信号触发 → 调用 AI 综合分析 → 分级推送

🤖 AI：千问(qwen-max)为主，DeepSeek 为置信度低时的备用复核

📤 推送：高置信度(≥70)立即单推；中置信度(50-69)汇总推(30min一次)
============================================================
"""

import os
import sys
import json

try:
    from jaeger_stock_analyzer import build_analysis_report, format_report_text
    from jaeger_data_hub import DataHub as _AnalyzerHub
    ANALYZER_OK = True
except ImportError:
    ANALYZER_OK = False
import time
import datetime
import threading
import argparse
import traceback

try:
    import requests
except ImportError:
    requests = None  # 在探针模式下允许缺少 requests

# ──────────────────────────────────────────────
# 从 jaeger_core 导入配置（含所有 Key 和路径）
# ──────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, INTEL_PATH, LOG_DIR,
        RELAY_URL, RELAY_SECRET, SCT_KEY,
        QWEN_KEY, DEEPSEEK_KEY,
        log, log_error, safe_json_load, safe_json_save, get_today_str,
    )
    QWEN_URL     = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
    DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions'
except ImportError:
    # 独立运行时的 fallback（方便在无依赖环境调试）
    BASE_PATH    = os.path.dirname(os.path.abspath(__file__))
    TRACK_PATH   = os.path.join(BASE_PATH, 'track')
    INTEL_PATH   = os.path.join(BASE_PATH, 'intel')
    LOG_DIR      = os.path.join(BASE_PATH, 'logs')
    RELAY_URL    = 'http://127.0.0.1:5088'
    RELAY_SECRET = ''
    SCT_KEY      = ''
    QWEN_KEY     = ''
    DEEPSEEK_KEY = ''
    QWEN_URL     = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
    DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions'

    def log(msg, module='Resonance', **kw):
        ts = datetime.datetime.now().strftime('%H:%M:%S')
        print(f'[{ts}][{module}] {msg}', flush=True)

    def log_error(msg, exc=None, module='Resonance', **kw):
        log(f'❌ {msg}' + (f': {exc}' if exc else ''), module=module)

    def safe_json_load(path, default=None):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return default if default is not None else {}

    def safe_json_save(path, data, **kw):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def get_today_str():
        return datetime.datetime.now().strftime('%Y%m%d')

MODULE = 'Resonance'

# ──────────────────────────────────────────────
# 配置参数（可按需调整）
# ──────────────────────────────────────────────
CFG = {
    # 行情信号阈值
    'price_change_pct_up':    1.5,   # 涨幅 ≥ X% 触发
    'price_change_pct_dn':   -2.0,   # 跌幅 ≤ X% 触发异常警报
    'vol_ratio_threshold':    2.0,   # 量比（外盘/内盘）≥ X 触发
    # 板块资金：流入 TOP N 内计为命中
    'sector_top_n':           10,
    # 共振阈值：≥ N 路信号才触发 AI 分析
    'resonance_min_signals':  2,
    # AI 置信度分级
    'confidence_high':        70,    # ≥70 立即单推
    'confidence_medium':      50,    # 50-69 汇总推
    # 单股推送冷却（秒）
    'cooldown_sec':           900,   # 15 分钟
    # 汇总推送间隔（分钟）
    'medium_batch_min':       30,
    # 板块资金刷新间隔（秒）
    'block_flow_ttl':         300,   # 5 分钟
    # 北向资金刷新间隔（秒）
    'northbound_ttl':         3600,  # 1 小时
}

POSITIONS_FILE = os.path.join(TRACK_PATH, 'positions.json')
LOG_FILE       = os.path.join(LOG_DIR, 'resonance.log')


# ══════════════════════════════════════════════
#  工具函数
# ══════════════════════════════════════════════

def _relay_headers() -> dict:
    return {'X-Auth-Token': RELAY_SECRET, 'Content-Type': 'application/json'}


def _relay_get(path: str, params: dict = None, timeout: int = 8) -> dict | None:
    """GET relay 端点，失败返回 None"""
    try:
        url = RELAY_URL.rstrip('/') + path
        resp = requests.get(url, headers=_relay_headers(), params=params, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception as e:
        log_error(f'relay GET {path} 失败', exc=e, module=MODULE)
    return None


def _relay_post(path: str, payload: dict, timeout: int = 8) -> dict | None:
    """POST relay 端点，失败返回 None"""
    try:
        url = RELAY_URL.rstrip('/') + path
        resp = requests.post(url, headers=_relay_headers(), json=payload, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception as e:
        log_error(f'relay POST {path} 失败', exc=e, module=MODULE)
    return None


def _push_wechat(title: str, body: str) -> bool:
    """企微推送（ServerChan）"""
    if not SCT_KEY:
        log(f'[DRY-RUN] {title}\n{body}', module=MODULE)
        return True
    try:
        r = requests.post(
            f'https://sctapi.ftqq.com/{SCT_KEY}.send',
            data={'title': title, 'desp': body},
            timeout=10,
        )
        return r.status_code == 200
    except Exception as e:
        log_error('企微推送失败', exc=e, module=MODULE)
        return False


# ══════════════════════════════════════════════
#  数据获取层
# ══════════════════════════════════════════════

def fetch_positions() -> tuple[list, list]:
    """
    从 track/positions.json 读取持仓和观察列表
    返回 (positions, watch_list)，每项为 {ts_code, name, ...}
    """
    data = safe_json_load(POSITIONS_FILE, {})
    positions  = data.get('positions', [])
    watch_list = data.get('watch_list', [])
    return positions, watch_list


def fetch_snapshots(ts_codes: list[str]) -> dict[str, dict]:
    """
    批量拉行情快照（relay /api/snapshot/batch）
    返回 {ts_code: snap_dict}

    relay 接收 6 位纯数字代码，返回 dict 中 key 也是 6 位。
    此处建立 6位code → ts_code 的反向映射，对外统一用 ts_code 索引。
    change_pct 与 vol_ratio（外盘/内盘）在此计算。
    """
    if not ts_codes:
        return {}

    # 建立 6位纯数字代码 → 原始 ts_code 映射
    code6_to_tscode: dict[str, str] = {}
    codes_to_send: list[str] = []
    for ts in ts_codes:
        # ts_code 格式如 000001.SZ 或 600010.SH
        code6 = ts.split('.')[0]
        # relay build_qq_codes 接受 6 位，也接受 ts_code，统一传 6 位更稳定
        code6_to_tscode[code6] = ts
        codes_to_send.append(code6)

    payload = {'codes': codes_to_send}
    resp = _relay_post('/api/snapshot/batch', payload)
    if not resp or not isinstance(resp.get('data'), list):
        log_error('snapshot/batch 返回异常', module=MODULE)
        return {}

    result: dict[str, dict] = {}
    for item in resp['data']:
        if not item:
            continue
        # relay 返回字段为 'code'（6位）
        code6 = str(item.get('code') or '')
        if not code6:
            continue

        price     = float(item.get('price') or 0)
        pre_close = float(item.get('pre_close') or price)
        buy_vol   = int(item.get('buy_vol') or 0)
        sell_vol  = int(item.get('sell_vol') or 0)

        change_pct = (price - pre_close) / pre_close * 100 if pre_close else 0.0
        vol_ratio  = buy_vol / (sell_vol + 1)  # 外盘 / 内盘，+1 防零除

        item['change_pct'] = round(change_pct, 2)
        item['vol_ratio']  = round(vol_ratio, 2)

        # 用 ts_code 作为外部 key，fallback 为 6 位代码本身
        ts_key = code6_to_tscode.get(code6, code6)
        result[ts_key] = item

    return result


def read_news_brief() -> list[dict]:
    """
    读取 NewsRadar 今日已写入的 brief 文件
    路径：track/news_brief_YYYYMMDD.json
    返回 items 列表，每项含 ts_code / name / intensity / direction / summary / title
    """
    path = os.path.join(TRACK_PATH, f'news_brief_{get_today_str()}.json')
    data = safe_json_load(path, {})
    return data.get('items', [])


class BlockFlowCache:
    """板块资金流向缓存（5min TTL）"""

    def __init__(self):
        self._data: list[dict] = []
        self._ts: float = 0.0
        self._lock = threading.Lock()

    def get(self) -> list[dict]:
        with self._lock:
            now = time.time()
            if now - self._ts < CFG['block_flow_ttl'] and self._data:
                return self._data
            fresh = self._fetch()
            if fresh:
                self._data = fresh
                self._ts = now
            return self._data

    @staticmethod
    def _fetch() -> list[dict]:
        resp = _relay_get('/api/akshare/block_flow', {'sector': 'industry'}, timeout=15)
        if resp and resp.get('ok') and isinstance(resp.get('data'), list):
            return resp['data']
        log_error('block_flow 拉取失败，继续使用旧数据', module=MODULE)
        return []



class ConceptFlowCache:
    """概念板块资金流向缓存（5min TTL）"""

    def __init__(self):
        self._data = []
        self._ts = 0.0
        self._lock = threading.Lock()

    def get(self):
        with self._lock:
            now = time.time()
            if now - self._ts < CFG['block_flow_ttl'] and self._data:
                return self._data
            fresh = self._fetch()
            if fresh:
                self._data = fresh
                self._ts = now
            return self._data

    @staticmethod
    def _fetch():
        resp = _relay_get('/api/akshare/block_flow', {'sector': 'concept'}, timeout=15)
        if resp and isinstance(resp, dict) and resp.get('ok') and isinstance(resp.get('data'), list):
            return resp['data']
        if isinstance(resp, list):
            return resp
        log_error('concept_flow 拉取失败', module=MODULE)
        return []


# ── 个股概念缓存 ──
_stock_concepts_cache = {}
_concepts_cache_file = os.path.join(TRACK_PATH, 'stock_concepts_cache.json')

def _load_concepts_cache():
    global _stock_concepts_cache
    try:
        if os.path.exists(_concepts_cache_file):
            with open(_concepts_cache_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            cache_date = data.get('date', '')
            today = datetime.datetime.now().strftime('%Y%m%d')
            if cache_date and abs(int(today) - int(cache_date)) <= 3:
                _stock_concepts_cache = data.get('stocks', {})
    except:
        pass

def _save_concepts_cache():
    try:
        data = {'date': datetime.datetime.now().strftime('%Y%m%d'), 'stocks': _stock_concepts_cache}
        with open(_concepts_cache_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except:
        pass

def get_stock_concepts(ts_code, industry='', concept_flow=None):
    """
    获取个股关联概念（模糊匹配版，不依赖慢速反向索引）
    通过行业名在概念板块名中做关键词匹配
    """
    global _stock_concepts_cache
    if not _stock_concepts_cache:
        _load_concepts_cache()
    if ts_code in _stock_concepts_cache and _stock_concepts_cache[ts_code]:
        return _stock_concepts_cache[ts_code]
    
    concepts = []
    if industry and concept_flow:
        # 用行业关键词在概念名中模糊匹配
        keywords = [industry]
        # 拆分行业名增加匹配面 如"环保" -> ["环保"]
        if len(industry) >= 4:
            keywords.append(industry[:2])
            keywords.append(industry[2:])
        
        for row in concept_flow:
            cn = str(row.get('行业') or '')
            if not cn:
                continue
            for kw in keywords:
                if kw in cn or cn in kw:
                    concepts.append(cn)
                    break
            if len(concepts) >= 8:
                break
    
    if concepts:
        _stock_concepts_cache[ts_code] = concepts
        _save_concepts_cache()
    return concepts


class NorthboundCache:
    """北向资金缓存（1h TTL）— V14.3b: Tushare主路径, AKShare兜底+日期校验"""

    def __init__(self):
        self._data: list[dict] = []
        self._ts: float = 0.0
        self._lock = threading.Lock()

    def get(self) -> list[dict]:
        with self._lock:
            now = time.time()
            if now - self._ts < CFG['northbound_ttl'] and self._data:
                return self._data
            fresh = self._fetch_tushare()
            if not fresh:
                fresh = self._fetch_akshare_fallback()
            if fresh:
                self._data = fresh
                self._ts = now
            return self._data

    @staticmethod
    def _fetch_tushare() -> list[dict]:
        """Tushare moneyflow_hsgt 主路径，回溯5天"""
        try:
            import tushare as ts
            import json as _j
            with open(os.path.join(os.path.dirname(__file__), 'config.json')) as _f:
                _cfg = _j.load(_f)
            ts.set_token(_cfg['tushare_token'])
            pro = ts.pro_api(_cfg['tushare_token'])
            end = datetime.datetime.now().strftime('%Y%m%d')
            start = (datetime.datetime.now() - datetime.timedelta(days=10)).strftime('%Y%m%d')
            df = pro.moneyflow_hsgt(start_date=start, end_date=end)
            if df is None or df.empty:
                return []
            df = df.sort_values('trade_date', ascending=True)
            records = []
            for _, row in df.iterrows():
                nm = row.get('north_money')
                if nm is not None and not (isinstance(nm, float) and nm != nm):
                    records.append({
                        'north_money': round(float(nm) / 10000, 2),  # 万→亿
                        'trade_date': row.get('trade_date', ''),
                    })
            return records
        except Exception as e:
            log_error(f'tushare northbound: {e}', module=MODULE)
            return []

    @staticmethod
    def _fetch_akshare_fallback() -> list[dict]:
        """AKShare 兜底（日期校验：超过30天丢弃）"""
        resp = _relay_get('/api/akshare/northbound', {'days': 3})
        if not resp or not resp.get('ok') or not isinstance(resp.get('data'), list):
            return []
        records = []
        today = datetime.datetime.now()
        for r in resp['data']:
            date_str = r.get('日期', '')
            # 日期新鲜度校验
            if date_str:
                try:
                    data_dt = datetime.datetime.strptime(str(date_str)[:10], '%Y-%m-%d')
                    if (today - data_dt).days > 30:
                        continue
                except:
                    pass
            net = r.get('当日成交净买额')
            if net is not None and not (isinstance(net, float) and net != net):
                records.append({
                    'north_money': round(float(net), 2),  # AKShare单位已是亿
                    'trade_date': str(date_str).replace('-', '')[:8],
                })
        return records


# ══════════════════════════════════════════════
#  信号判断层
# ══════════════════════════════════════════════

def check_price_signal(snap: dict) -> tuple[bool, str]:
    """
    行情异动信号
    返回 (triggered, desc)
    """
    change = snap.get('change_pct', 0.0)
    vol_r  = snap.get('vol_ratio', 0.0)
    price  = snap.get('price', 0.0)

    if change >= CFG['price_change_pct_up'] and vol_r >= CFG['vol_ratio_threshold']:
        return True, f'量价异动↑ 涨{change:+.1f}% 量比{vol_r:.1f} 现价{price:.2f}'
    if change <= CFG['price_change_pct_dn'] and vol_r >= CFG['vol_ratio_threshold']:
        return True, f'量价异动↓ 跌{change:+.1f}% 量比{vol_r:.1f} 现价{price:.2f}'
    return False, ''


def check_news_signal(ts_code: str, brief: list[dict]) -> tuple[bool, str]:
    """
    快讯命中信号：HIGH 无条件命中；MEDIUM+方向性也命中
    返回 (triggered, desc)
    """
    # HIGH 级：无条件命中
    high = [b for b in brief if b.get('ts_code') == ts_code and b.get('intensity') == 'HIGH']
    if high:
        h = high[-1]
        e = {'BULLISH': '📈', 'BEARISH': '📉', 'NEUTRAL': '➡️'}.get(h.get('direction', ''), '➡️')
        return True, f'A级快讯{e} {h.get("title", "")[:40]}'
    # MEDIUM + 方向性：也算命中
    med = [b for b in brief
           if b.get('ts_code') == ts_code
           and b.get('intensity') == 'MEDIUM'
           and b.get('direction') in ('BULLISH', 'BEARISH')]
    if med:
        m = med[-1]
        e = {'BULLISH': '📈', 'BEARISH': '📉'}.get(m.get('direction', ''), '➡️')
        return True, f'B级快讯{e} {m.get("title", "")[:40]}'
    return False, ''


def check_sector_signal(ts_code: str, stock_info: dict, block_flow: list[dict],
                        concept_flow: list = None) -> tuple[bool, str]:
    """
    板块资金信号：该标的所属行业在今日净流入 TOP N 内
    block_flow 每项含"行业"/"净额"等字段（relay 透传 akshare 原始字段）
    返回 (triggered, desc)
    """
    if not block_flow:
        return False, ''

    # 从 stock_info 找行业（watch_list JSON 里有 industry 字段，不保证有）
    industry = stock_info.get('industry', '')
    if not industry:
        return False, ''

    # 找到该行业在 block_flow 里的排名
    for idx, row in enumerate(block_flow[:CFG['sector_top_n']], start=1):
        # akshare block_flow 行业字段名可能为"行业"或"plate_name"
        row_name = str(row.get('行业') or row.get('plate_name') or '')
        if industry in row_name or row_name in industry:
            net = row.get('净额') or row.get('net_amount') or 0
            return True, f'行业资金TOP{idx} {row_name} 净流入{net:.1f}亿'

    # === 路径B: 概念板块匹配（树干策略）===
    if concept_flow:
        industry_name = stock_info.get('industry', '')
        concepts = get_stock_concepts(ts_code, industry=industry_name, concept_flow=concept_flow)
        if concepts:
            top_n = min(20, len(concept_flow))
            concept_names = {}
            for idx, row in enumerate(concept_flow[:top_n], start=1):
                cn = str(row.get('行业') or row.get('plate_name') or '')
                if cn:
                    concept_names[cn] = (idx, row)
            for c in concepts:
                if c in concept_names:
                    idx, row = concept_names[c]
                    net = float(row.get('净额') or row.get('net_amount') or 0)
                    pct = float(row.get('行业-涨跌幅') or 0)
                    return True, '概念板块TOP%d %s %+.1f%% 净流入%.1f亿' % (idx, c, pct, net)

    return False, ''


# ══════════════════════════════════════════════
#  AI 分析层
# ══════════════════════════════════════════════

def _call_llm(url: str, key: str, model: str, prompt: str, timeout: int = 30) -> str | None:
    """通用 LLM 调用（OpenAI 兼容格式）"""
    try:
        resp = requests.post(
            url,
            headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
            json={
                'model': model,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': 300,
                'response_format': {'type': 'json_object'},
            },
            timeout=timeout,
        )
        if resp.status_code == 200:
            return resp.json()['choices'][0]['message']['content']
    except Exception as e:
        log_error(f'{model} 调用失败', exc=e, module=MODULE)
    return None


def build_prompt(name: str, ts_code: str, source: str, strategy: str,
                 signals: list[str], snap: dict, *,
                 tech_report_text: str = '',
                 news_detail: list = None, market_ctx: dict = None,
                 position_ctx: dict = None, northbound_ctx: list = None,
                 sector_risk: bool = False) -> str:
    """构建 AI 分析 prompt — 7 层信息注入（v2）"""
    sig_text = '\n'.join(f'  - {s}' for s in signals)

    # 1. 市场环境
    mkt = ''
    if market_ctx:
        bucket = market_ctx.get('market_bucket', '?')
        conf = market_ctx.get('market_confidence', '?')
        advice = (market_ctx.get('risk_advice', '') or '')[:80]
        mkt = f"\n【市场环境】{bucket} | 信心{conf} | {advice}"

    # 2. 持仓成本
    pos = ''
    if position_ctx:
        cost = float(position_ctx.get('buy_price', 0) or 0)
        cur = float(snap.get('price', 0) or 0)
        pnl = ((cur - cost) / cost * 100) if cost else 0
        sl = position_ctx.get('stop_loss', '-')
        tgt = position_ctx.get('target', '-')
        pos = f"\n【持仓】成本{cost} 止损{sl} 目标{tgt} 当前盈亏{pnl:+.1f}%"

    # 3. 新闻详情
    news = ''
    if news_detail:
        lines = []
        for n in news_detail[:3]:
            d = n.get('direction', '')
            lines.append(f"  [{d}] {n.get('title', '')[:45]}")
        if lines:
            news = "\n【相关快讯】\n" + '\n'.join(lines)

    # 4. 北向资金
    nb = ''
    if northbound_ctx:
        latest = northbound_ctx[-1] if northbound_ctx else {}
        val = latest.get('north_money', latest.get('value', '?'))
        nb = f"\n【北向资金】近日净流入: {val}亿"

    # 5. 板块热度上下文（树干策略 - 市场大势）
    sector_ctx = ''
    if hasattr(build_prompt, '_concept_flow') and build_prompt._concept_flow:
        # A. 注入 TOP5 热门概念（涨幅前5）
        _hot = []
        for _row in build_prompt._concept_flow[:5]:
            _cn = str(_row.get('行业') or '')
            _pct = float(_row.get('行业-涨跌幅', 0) or 0)
            _net = float(_row.get('净额', 0) or 0)
            if _cn:
                _hot.append('%s(%+.1f%% 净流%.0f亿)' % (_cn, _pct, _net))
        # B. 个股行业在概念中的关联
        _industry = getattr(build_prompt, '_industry', '')
        _matched = []
        if _industry:
            for _idx, _row in enumerate(build_prompt._concept_flow[:30], start=1):
                _cn = str(_row.get('行业') or '')
                if _cn and (_industry in _cn or _cn in _industry):
                    _pct = float(_row.get('行业-涨跌幅', 0) or 0)
                    _net = float(_row.get('净额', 0) or 0)
                    _matched.append('%s(#%d %+.1f%% 净流%.0f亿)' % (_cn, _idx, _pct, _net))
        
        parts = []
        if _hot:
            parts.append('热门概念TOP5: ' + ', '.join(_hot))
        if _matched:
            parts.append('关联概念: ' + ', '.join(_matched[:3]))
        if parts:
            sector_ctx = '\n【板块热度】' + ' | '.join(parts)

    # 5b. 板块避雷
    risk = '\n【⚠板块避雷】该板块今日在避雷名单' if sector_risk else ''

    # 6. 乖离率
    price = float(snap.get('price', 0) or 0)
    ma20 = float(snap.get('ma20', 0) or 0)
    bias_warn = ''
    if ma20 > 0:
        bias = (price - ma20) / ma20 * 100
        if bias > 5:
            bias_warn = f'\n【⚠乖离率】价格高于MA20达{bias:.1f}%，追高风险大'
        elif bias < -8:
            bias_warn = f'\n【注意】价格低于MA20达{abs(bias):.1f}%，超跌区间'

    return f"""你是A股短线交易专家。请基于以下框架综合分析后给出操作建议。

=== 市场情绪框架 ===
• 加速行情(赚钱效应强)：可适当积极，标准仓位+10%容忍度
• 震荡退潮(赚钱效应弱)：严格保守，置信度基准-20，涨停数<50家时回避追高  
• 情绪崩溃：只减不增，逢反弹减仓
• 看盘原则：龙头>跟风；连板>首板；换手溢价强=人气旺

=== 龙头股识别框架 ===  
• 主线龙头：行业地位第一+涨幅第一+板块带动性强
• 题材验证：有无真实产业链支撑？区分政策热点vs实质受益
• 警惕虚假龙头：股价高开低走+尾盘放量大跌=出货信号

=== 风险回避规则（任一触发→置信度强制≤35）===
• 板块在避雷名单 / 乖离率>5%追高 / MA20跌破后反抽  
• 题材证伪（行业链条虚假或业绩不符）
• 赚钱效应差+个股强势但市场弱→龙头陷阱



【标的】{name}（{ts_code}）| 来源:{source} 策略:{strategy or '无'}
【行情】现价{snap.get('price', 0):.2f} 涨跌{snap.get('change_pct', 0):+.1f}% 量比{snap.get('vol_ratio', 0):.1f}
{mkt}{pos}

【触发信号 {len(signals)}路】
{sig_text}
{news}{nb}{sector_ctx}{risk}{bias_warn}{tech_report_text}

请综合判断：
1. 信号是否有效共振（须考虑市场环境+板块风险+乖离率）
2. 操作建议：买入/加仓/观察/回避/减仓
3. 置信度 0-100（震荡市大多数应<60，避雷板块应<40）
4. 理由≤25字（须体现综合多因素）

只返回JSON：
{{"resonance":true/false,"action":"观察","confidence":55,"reason":"..."}}"""


def ai_analyze(name: str, ts_code: str, source: str, strategy: str,
               signals: list[str], snap: dict, *,
               brief: list = None, northbound: list = None) -> dict:
    """
    千问为主，置信度<50或失败时 DeepSeek 复核
    返回 {resonance, action, confidence, reason, model}
    v2: 注入市场环境/持仓/新闻/北向/板块避雷上下文
    """
    # 收集上下文
    market_ctx = safe_json_load(os.path.join(TRACK_PATH, 'market_regime.json'), {})
    pos_data = safe_json_load(POSITIONS_FILE, {})

    position_ctx = None
    for p in pos_data.get('positions', []):
        if p.get('ts_code') == ts_code:
            position_ctx = p
            break

    news_detail = [b for b in (brief or []) if b.get('ts_code') == ts_code]

    # 板块避雷检测
    sf = safe_json_load(os.path.join(TRACK_PATH, 'sector_filter.json'), {})
    avoid = sf.get('avoid_sectors', [])
    industry = ''
    for w in pos_data.get('watch_list', []):
        if w.get('ts_code') == ts_code:
            industry = w.get('industry', '')
            break
    if not industry:
        for p in pos_data.get('positions', []):
            if p.get('ts_code') == ts_code:
                industry = p.get('industry', '')
                break
    sector_risk = bool(industry and any(industry in a or a in industry for a in avoid))

    build_prompt._industry = industry  # 注入行业信息供板块热度上下文使用

    # 8. 生成结构化技术分析报告
    _tech_text = ''
    if ANALYZER_OK:
        try:
            _ahub = _AnalyzerHub()
            _report = build_analysis_report(ts_code, _ahub)
            _txt = format_report_text(_report)
            if _txt:
                _tech_text = '\n' + _txt
        except Exception:
            pass

    prompt = build_prompt(name, ts_code, source, strategy, signals, snap,
                         tech_report_text=_tech_text,
                         news_detail=news_detail, market_ctx=market_ctx,
                         position_ctx=position_ctx, northbound_ctx=northbound,
                         sector_risk=sector_risk)

    def _parse(raw: str | None, model_name: str) -> dict | None:
        if not raw:
            return None
        try:
            # 去除可能的 markdown 包装
            raw = raw.strip().strip('`').strip()
            if raw.startswith('json'):
                raw = raw[4:].strip()
            d = json.loads(raw)
            d['model'] = model_name
            return d
        except Exception:
            return None

    # 1. 千问主
    if QWEN_KEY:
        raw = _call_llm(QWEN_URL, QWEN_KEY, 'qwen-max', prompt)
        result = _parse(raw, 'qwen-max')
        if result and result.get('confidence', 0) >= 50:
            return result
        log(f'千问返回置信度低，启动 DeepSeek 复核', module=MODULE)

    # 2. DeepSeek 备用
    if DEEPSEEK_KEY:
        raw = _call_llm(DEEPSEEK_URL, DEEPSEEK_KEY, 'deepseek-chat', prompt, timeout=40)
        result = _parse(raw, 'deepseek-chat')
        if result:
            return result

    # 3. 兜底：直接返回占位结果
    log_error('AI 分析失败，使用占位结果', module=MODULE)
    return {
        'resonance': True,
        'action': '观察',
        'confidence': 0,
        'reason': 'AI 调用失败',
        'model': 'fallback',
    }


# ══════════════════════════════════════════════
#  推送格式
# ══════════════════════════════════════════════

ACT_EMOJI = {
    '买入': '🔵', '加仓': '🟢', '观察': '🟡', '回避': '🔴', '减仓': '🟠',
}

def format_push(name: str, ts_code: str, source: str, result: dict,
                signals: list[str]) -> tuple[str, str]:
    """生成推送标题和正文"""
    action    = result.get('action', '观察')
    conf      = result.get('confidence', 0)
    reason    = result.get('reason', '')
    model_tag = result.get('model', '')
    emoji     = ACT_EMOJI.get(action, '⚪')
    sig_text  = '\n'.join(f'  · {s}' for s in signals)

    title = f'🎯 共振触发｜{name}({ts_code.split(".")[0]})'
    body  = (
        f'**{name}** `{ts_code}`  来源：{source}\n\n'
        f'📡 触发信号\n{sig_text}\n\n'
        f'{emoji} **{action}**  置信度 {conf}%\n'
        f'💡 {reason}\n\n'
        f'_by {model_tag}_  {datetime.datetime.now().strftime("%H:%M:%S")}'
    )
    return title, body


# ══════════════════════════════════════════════
#  主类：ResonanceDispatcher
# ══════════════════════════════════════════════

class ResonanceDispatcher:
    """
    共振调度器

    用法（嵌入 relay_server 或独立运行）：
        rd = ResonanceDispatcher(test_mode=False)
        while True:
            rd.tick()
            time.sleep(60)
    """

    def __init__(self, test_mode: bool = False):
        self.test_mode   = test_mode   # True 时不发真推送
        self._cooldown:  dict[str, float] = {}      # ts_code → 上次推送时间戳
        self._med_buf:   list[dict] = []             # 中置信度待汇总
        self._last_med:  float      = 0.0            # 最后一次汇总推送时间
        self._block_flow = BlockFlowCache()
        self._concept_flow = ConceptFlowCache()
        self._northbound = NorthboundCache()
        self._lock       = threading.Lock()
        log('🚀 ResonanceDispatcher 初始化完成', module=MODULE)

    # ── 内部：冷却检查 ──────────────────────────

    def _in_cooldown(self, ts_code: str) -> bool:
        last = self._cooldown.get(ts_code, 0)
        return (time.time() - last) < CFG['cooldown_sec']

    def _set_cooldown(self, ts_code: str):
        self._cooldown[ts_code] = time.time()

    # ── 内部：推送 ──────────────────────────────

    def _do_push(self, title: str, body: str):
        if self.test_mode:
            print(f'\n{"="*55}\n📬 {title}\n{body}\n{"="*55}\n', flush=True)
        else:
            _push_wechat(title, body)

    # ── 内部：汇总中置信度推送 ──────────────────

    def _flush_medium(self):
        now = time.time()
        if not self._med_buf:
            return
        if now - self._last_med < CFG['medium_batch_min'] * 60:
            return
        self._last_med = now
        buf = self._med_buf[:]
        self._med_buf.clear()

        lines = [f'## 📡 共振汇总 {datetime.datetime.now().strftime("%H:%M")}\n']
        for item in buf:
            a = item['action']
            emoji = ACT_EMOJI.get(a, '⚪')
            lines.append(
                f'**{item["name"]}**({item["code"]}) {emoji}{a}  '
                f'置信度{item["conf"]}%  {item["reason"]}'
            )
        self._do_push(f'📡 共振汇总 {len(buf)}条', '\n'.join(lines))
        log(f'MEDIUM 汇总推送 {len(buf)} 条', module=MODULE)

    # ── 主循环 ──────────────────────────────────

    def tick(self):
        """每60秒调用一次"""
        positions, watch_list = fetch_positions()

        # 合并标的池，去重
        pool: dict[str, dict] = {}  # ts_code → meta
        for p in positions:
            code = p.get('ts_code', '')
            if code:
                pool[code] = {**p, 'source': '持仓'}
        for w in watch_list:
            code = w.get('ts_code', '')
            if code and code not in pool:
                pool[code] = {**w, 'source': '观察'}

        if not pool:
            log('标的池为空，跳过本轮', module=MODULE)
            return

        log(f'开始轮询，标的池 {len(pool)} 只', module=MODULE)

        # 拉三路原始数据
        snapshots  = fetch_snapshots(list(pool.keys()))
        brief      = read_news_brief()
        block_flow = self._block_flow.get()
        concept_flow = self._concept_flow.get()
        build_prompt._concept_flow = concept_flow  # 供板块热度上下文

        triggered_count = 0
        for ts_code, meta in pool.items():
            snap = snapshots.get(ts_code)
            if not snap:
                continue  # 行情拉取失败，跳过该标的

            if self._in_cooldown(ts_code):
                continue

            name     = meta.get('name', ts_code)
            source   = meta.get('source', '')
            strategy = meta.get('strategy', '')

            # 三路信号判断
            p_hit, p_desc = check_price_signal(snap)
            n_hit, n_desc = check_news_signal(ts_code, brief)
            s_hit, s_desc = check_sector_signal(ts_code, meta, block_flow, concept_flow)

            signal_count = sum([p_hit, n_hit, s_hit])
            active_signals = [d for hit, d in [(p_hit, p_desc), (n_hit, n_desc), (s_hit, s_desc)] if hit]

            if signal_count < CFG['resonance_min_signals']:
                continue

            # 共振确认
            log(f'🎯 {name}({ts_code}) 共振({signal_count}路): {" | ".join(active_signals)}',
                module=MODULE)
            triggered_count += 1

            # AI 分析
            try:
                result = ai_analyze(name, ts_code, source, strategy, active_signals, snap,
                                   brief=brief, northbound=self._northbound.get())
            except Exception as e:
                log_error(f'AI 分析异常 {ts_code}', exc=e, module=MODULE)
                continue

            if not result.get('resonance'):
                log(f'AI 判定非有效共振，跳过 {name}', module=MODULE)
                continue

            conf = result.get('confidence', 0)
            title, body = format_push(name, ts_code, source, result, active_signals)

            self._set_cooldown(ts_code)

            if conf >= CFG['confidence_high']:
                # 高置信度：立即推送
                log(f'🔴 HIGH 推送: {name} conf={conf}%', module=MODULE)
                self._do_push(title, body)
            elif conf >= CFG['confidence_medium']:
                # 中置信度：加入汇总队列
                log(f'🟡 MEDIUM 入队: {name} conf={conf}%', module=MODULE)
                with self._lock:
                    self._med_buf.append({
                        'name': name, 'code': ts_code.split('.')[0],
                        'action': result.get('action', '观察'),
                        'conf': conf, 'reason': result.get('reason', ''),
                    })
            else:
                log(f'⚪ 置信度过低 ({conf}%)，不推送 {name}', module=MODULE)

        # 汇总推送检查
        self._flush_medium()

        log(f'本轮完成，共振触发 {triggered_count} 只', module=MODULE)

    def reset_daily(self):
        """盘后日切，清空冷却和缓冲"""
        with self._lock:
            self._cooldown.clear()
            self._med_buf.clear()
            self._last_med = 0
        log('日切重置完成', module=MODULE)


# ══════════════════════════════════════════════
#  探针模式（--probe）：只验证数据接口通断
# ══════════════════════════════════════════════

def run_probe():
    print('\n[PROBE] 验证各数据接口...\n')

    # 1. relay health
    resp = _relay_get('/health')
    if resp:
        print(f'[OK] relay_server 健康: {resp}')
    else:
        print('[FAIL] relay_server 无响应')

    # 2. 标的池
    pos, wl = fetch_positions()
    print(f'[OK] 标的池: 持仓{len(pos)} + 观察{len(wl)}')

    # 3. 行情快照（取第一只）
    codes = [p['ts_code'] for p in pos[:1] + wl[:1] if p.get('ts_code')]
    if codes:
        snaps = fetch_snapshots(codes)
        if snaps:
            code, s = list(snaps.items())[0]
            print(f'[OK] 行情快照({code}): 价={s.get("price")} 涨跌={s.get("change_pct"):+.1f}% 量比={s.get("vol_ratio"):.1f}')
        else:
            print('[FAIL] 行情快照返回空')
    else:
        print('[WARN] 标的池为空，跳过行情快照测试')

    # 4. News brief
    brief = read_news_brief()
    print(f'[OK] News brief 今日: {len(brief)} 条')

    # 5. 板块资金
    cache = BlockFlowCache()
    concept_cache = ConceptFlowCache()
    bf = cache.get()
    if bf:
        top3 = [r.get('行业') or r.get('plate_name', '?') for r in bf[:3]]
        print(f'[OK] 行业资金 TOP3: {top3}')
    else:
        print('[FAIL] 板块资金返回空')

    # 6. 北向资金
    nc = NorthboundCache()
    nb = nc.get()
    if nb:
        print(f'[OK] 北向资金: 近{len(nb)}日数据，最新={nb[-1]}')
    else:
        print('[FAIL] 北向资金返回空')

    print('\n[PROBE] 完成\n')


# ══════════════════════════════════════════════
#  入口
# ══════════════════════════════════════════════

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Resonance Dispatcher')
    parser.add_argument('--test',  action='store_true', help='测试模式（推送打印到控制台）')
    parser.add_argument('--probe', action='store_true', help='探针：验证数据接口')
    parser.add_argument('--once',  action='store_true', help='只跑一轮 tick，完毕退出')
    args = parser.parse_args()

    if args.probe:
        run_probe()
        sys.exit(0)

    rd = ResonanceDispatcher(test_mode=args.test or args.once)
    rd.tick()  # 先跑一次

    if args.once:
        print('[once] 单轮完成，退出')
        sys.exit(0)

    log('进入持续循环模式（60s/轮），Ctrl+C 退出', module=MODULE)
    try:
        while True:
            time.sleep(60)
            rd.tick()
    except KeyboardInterrupt:
        log('手动停止', module=MODULE)
