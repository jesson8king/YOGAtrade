#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 jaeger_news_radar.py — 消息雷达 V1.0
YOGA V10 新增模块
============================================================

## 核心逻辑
A股是政策/事件驱动市场。消息在价格之前发生。
本模块实时监控 positions + watch_list 的个股新闻，
经AI评级后分三级推送，并将高/中影响事件注入 Brain prompt。

## 三级推送策略
  🔴 HIGH   → 立即单独推送（urgent_push_wechat）
  🟡 MEDIUM → 整点汇总推送（每小时合并一次）
  ⚪ LOW    → 仅写入 news_brief.json，静默

## 板块联动
检测到政策/行业事件时，自动关联 basic_cache.csv 中
同板块的 watch_list 标的，在推送中附加联动提示。

## 与现有系统的集成点
  Sentinel  → tick() 每5分钟调用一次
  Brain     → get_daily_brief() 注入 prompt
  Swan      → 互补（Swan看公告，Radar看新闻资讯）

## AI评级输出格式
  {
    "direction":    "BULLISH" | "BEARISH" | "NEUTRAL",
    "intensity":    "HIGH" | "MEDIUM" | "LOW",
    "sectors":      ["新能源", "半导体"],
    "summary":      "一句话摘要",
    "suggestion":   "关注/警惕/立即处理/忽略"
  }

运行时机：由 Sentinel 主循环每5分钟驱动
============================================================
"""

import os
import json
import time
import hashlib
import datetime
import threading
import requests

# [V16.0 Hotfix] 关键词优化器可选导入
try:
    from jaeger_keyword_optimizer import optimize_stock_keywords
    _KW_OPT_AVAILABLE = True
except ImportError:
    _KW_OPT_AVAILABLE = False

# ── 依赖导入（加固：失败不崩溃）────────────────────────
try:
    from jaeger_core import (

        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_load, safe_json_save, get_today_str,
        push_wechat, call_ai_chain, call_ai_chain_fast,
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, module='Radar', **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        tmp = f + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, f)
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): log(f"PUSH: {t}")
    def call_ai_chain(prompt, **kw): return ''
    def call_ai_chain_fast(prompt, **kw): return ''

try:
    from jaeger_core import urgent_push_wechat
except ImportError:
    urgent_push_wechat = push_wechat

MODULE = 'NewsRadar'

# ══════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════

RELAY_URL    = 'http://127.0.0.1:5088'
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
RELAY_SECRET = get_config('relay_secret', '')

POLL_INTERVAL   = 300    # 5分钟轮询一次
COOLDOWN_SEC    = 1800   # 同一只股推送冷却30分钟
MEDIUM_BATCH_MIN = 60    # MEDIUM级新闻每60分钟汇总一次
NEWS_LIMIT      = 15     # 每只股拉取最新N条
MAX_SYMBOLS_PER_BATCH = 20  # 每批最多请求只数（避免超时）

# AI评级系统prompt
AI_SYSTEM_PROMPT = """你是A股资深分析师，擅长判断新闻对个股和板块的短期影响，并识别题材真伪与受益逻辑。
请对给定新闻进行评级，严格按JSON格式输出，不要有任何多余文字。

【题材真伪识别要点】
• 真实受益：公司主营业务与政策/事件有直接产业链关联，有具体合同/订单/业绩支撑
• 虚假蹭热点：股价高开低走说明主力出货；概念模糊"有所关联"类措辞≈蹭热点
• 识别技巧：
  - 政策受益→必须问"公司收入中该业务占比"
  - AI/芯片/新能源热点→区分上游材料/中游设备/下游应用的真实受益程度
  - 业绩预告利好→结合估值，不能只看同比而忽视绝对盈利质量

输出格式：
{
  "direction": "BULLISH或BEARISH或NEUTRAL",
  "intensity": "HIGH或MEDIUM或LOW",
  "sectors": ["涉及板块1", "涉及板块2"],
  "summary": "一句话核心摘要（不超过30字）",
  "suggestion": "立即关注/保持关注/忽略"
}

判断标准：
HIGH:   政策直接利好/利空、重大合同、业绩预警、监管处罚、实控人变动
MEDIUM: 行业政策边际变化、竞争对手动态、机构评级调整、产品发布
LOW:    常规经营公告、无实质内容的市场传言、过时信息

【严禁事项 — 违反将导致严重后果】
• 严禁在summary中编造"涨停""跌停"等价格走势描述！
• 如提供了实际涨跌幅，必须以实际数据为准：涨幅不足9.5%绝不能说"涨停"，跌幅不足9.5%绝不能说"跌停"
• summary必须基于新闻事实本身（如政策、收购、业绩），不要臆测或描述价格走势
• 错误示例：✗"XX涨停带动板块上涨"  正确示例：✓"XX拟收购YY公司40%股权，强化控制力"
• 严禁编造具体涨跌幅数字（如"涨超15%""大跌8%"），除非新闻原文中明确提及该数字
• 严禁编造资金流向描述（如"大量资金流出""主力出逃""资金涌入"），summary应聚焦新闻事件本身
• summary只描述新闻事件（政策/收购/业绩/合作），不要描述股价表现或资金动向 """


# ══════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════

def _news_hash(title: str, pub_time: str) -> str:
    """生成新闻唯一哈希，用于去重"""
    raw = f"{title}|{pub_time}"
    return hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]


def _seen_path() -> str:
    return os.path.join(TRACK_PATH, 'news_seen.json')


def _brief_path(date_str: str = None) -> str:
    d = date_str or get_today_str()
    return os.path.join(TRACK_PATH, f'news_brief_{d}.json')


def _load_seen() -> dict:
    """加载已处理新闻的哈希表 {hash: timestamp}"""
    return safe_json_load(_seen_path(), {})


def _save_seen(seen: dict):
    # 只保留今日的记录，避免文件膨胀
    today = get_today_str()
    cutoff = datetime.datetime.now() - datetime.timedelta(days=7)  # V17.1: 扩大到7天防旧闻hash反复清除
    cutoff_ts = cutoff.timestamp()
    cleaned = {k: v for k, v in seen.items() if v > cutoff_ts}
    safe_json_save(_seen_path(), cleaned)


def _load_basic_cache() -> dict:
    """加载 basic_cache.csv，返回 {code6: industry} 映射"""
    try:
        import pandas as pd
        path = os.path.join(BASE_PATH, 'basic_cache.csv')
        df = pd.read_csv(path, usecols=['ts_code', 'industry'], dtype=str)
        result = {}
        for _, row in df.iterrows():
            code6 = str(row['ts_code']).split('.')[0]
            result[code6] = str(row.get('industry', ''))
        return result
    except Exception as e:
        log(f"basic_cache 加载失败: {e}", module=MODULE)
        return {}


# ══════════════════════════════════════════════
# 新闻拉取
# ══════════════════════════════════════════════

def _fetch_news_batch(symbols: list) -> dict:
    """
    通过 relay 批量拉取个股新闻
    返回 {code6: [news_item, ...]}
    """
    result = {}
    # 分批请求，避免单次过大
    for i in range(0, len(symbols), MAX_SYMBOLS_PER_BATCH):
        batch = symbols[i:i + MAX_SYMBOLS_PER_BATCH]
        try:
            resp = requests.post(
                f'{RELAY_URL}/api/akshare/news',
                json={'symbols': batch, 'limit': NEWS_LIMIT},
                headers={'X-Auth-Token': RELAY_SECRET},
                timeout=30,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get('ok'):
                    result.update(data.get('data', {}))
        except Exception as e:
            log(f"新闻批量拉取失败 batch{i//MAX_SYMBOLS_PER_BATCH}: {e}", module=MODULE)
    return result


# ══════════════════════════════════════════════
# AI 评级
# ══════════════════════════════════════════════

def _ai_rate_news(stock_name: str, title: str, content: str, change_pct: float = None) -> dict:
    """调用AI对单条新闻进行影响评级"""
    default = {
        'direction': 'NEUTRAL',
        'intensity': 'LOW',
        'sectors': [],
        'summary': title[:30],
        'suggestion': '忽略',
    }
    try:
        price_line = ""
        if change_pct is not None:
            price_line = f"\n当前实际涨跌幅：{change_pct:+.2f}%（以此为准，禁止编造涨停跌停）"
        prompt = f"""股票：{stock_name}
新闻标题：{title}
新闻摘要：{content[:200] if content else '无'}{price_line}

请评级此新闻对该股短期（1-3日）的影响。"""

        full_prompt = AI_SYSTEM_PROMPT + '\n\n' + prompt
        raw = call_ai_chain_fast(full_prompt, module='NewsRadar')  # P1: 快链
        if not raw:
            return default

        # 提取JSON
        import re
        m = re.search(r'\{.*?\}', raw, re.DOTALL)
        if not m:
            return default
        data = json.loads(m.group())

        # 校验字段
        for field, allowed in [
            ('direction', ['BULLISH', 'BEARISH', 'NEUTRAL']),
            ('intensity', ['HIGH', 'MEDIUM', 'LOW']),
        ]:
            if data.get(field) not in allowed:
                data[field] = default[field]

        # ── 后置校验：防止AI幻觉编造涨停/跌停 ──
        summary = data.get('summary', '')
        if summary:
            if change_pct is not None:
                if '涨停' in summary and change_pct < 9.5:
                    old_s = summary
                    summary = summary.replace('涨停', f'涨{change_pct:.1f}%')
                    log(f"⚠️ AI幻觉修正: '{old_s}' → '{summary}' (实际{change_pct:+.1f}%)", module=MODULE)
                if '跌停' in summary and change_pct > -9.5:
                    old_s = summary
                    summary = summary.replace('跌停', f'跌{abs(change_pct):.1f}%')
                    log(f"⚠️ AI幻觉修正: '{old_s}' → '{summary}' (实际{change_pct:+.1f}%)", module=MODULE)
            else:
                # 没有涨跌幅数据时，保守处理：去掉涨停/跌停描述中的断言
                if '涨停' in summary or '跌停' in summary:
                    log(f"⚠️ 无涨跌幅数据，AI summary含涨停/跌停: '{summary}'", module=MODULE)
            data['summary'] = summary

        return data
    except Exception as e:
        log(f"AI评级失败: {e}", module=MODULE)
        return default


# ══════════════════════════════════════════════
# 板块联动
# ══════════════════════════════════════════════

def _find_sector_peers(sectors: list, watch_list: list, industry_map: dict) -> list:
    """
    根据AI识别的涉及板块，找出 watch_list 中同板块的其他标的
    返回 [(name, ts_code), ...]
    """
    if not sectors or not watch_list or not industry_map:
        return []

    peers = []
    for w in watch_list:
        code6 = w.get('ts_code', '').split('.')[0]
        industry = industry_map.get(code6, '')
        # 模糊匹配：行业名包含板块关键词
        for sector in sectors:
            if sector and (sector in industry or industry in sector):
                peers.append((w.get('name', code6), w.get('ts_code', '')))
                break
    return peers


# ══════════════════════════════════════════════
# 推送格式化
# ══════════════════════════════════════════════

def _format_push(stock_name: str, ts_code: str, news: dict, rating: dict, peers: list) -> tuple:
    """生成微信推送的 title 和 body"""
    direction_emoji = {'BULLISH': '📈', 'BEARISH': '📉', 'NEUTRAL': '➡️'}.get(rating['direction'], '➡️')
    intensity_emoji = {'HIGH': '🔴', 'MEDIUM': '🟡', 'LOW': '⚪'}.get(rating['intensity'], '⚪')

    title = f"{intensity_emoji} {stock_name} 消息{direction_emoji} {rating['summary'][:20]}"

    lines = [
        f"## {intensity_emoji} {stock_name}（{ts_code.split('.')[0]}）消息雷达",
        f"",
        f"**{news.get('新闻标题', '')}**",
        f"来源：{news.get('文章来源', '未知')} · {news.get('发布时间', '')}",
        f"",
        f"**AI评级**",
        f"方向：{direction_emoji} {rating['direction']} | 强度：{rating['intensity']}",
        f"摘要：{rating['summary']}",
        f"建议：{rating['suggestion']}",
    ]

    if peers:
        peer_names = '、'.join([p[0] for p in peers[:4]])
        lines.append(f"")
        lines.append(f"**板块联动关注**：{peer_names}")

    if news.get('新闻链接'):
        lines.append(f"")
        lines.append(f"[查看原文]({news['新闻链接']})")

    return title, '\n'.join(lines)


# ══════════════════════════════════════════════
# 核心类
# ══════════════════════════════════════════════

class NewsRadar:
    """
    消息雷达主类，由 Sentinel 持有并驱动。

    用法：
        radar = NewsRadar(push_func=push_wechat)
        # 在 Sentinel 主循环里每5分钟：
        radar.tick(positions, watch_list)
        # 收盘后：
        radar.reset_daily()
        # Brain prompt注入：
        brief = radar.get_daily_brief()
    """

    def __init__(self, push_func=None, urgent_push_func=None, base_path=None):
        self.push         = push_func or push_wechat
        self.urgent_push  = urgent_push_func or urgent_push_wechat
        self.base_path    = base_path or BASE_PATH

        self._seen        = _load_seen()        # {hash: timestamp} 已处理新闻
        self._cooldown    = {}                   # {ts_code: last_push_timestamp}
        self._medium_buf  = []                   # MEDIUM级新闻缓冲区
        self._last_medium_push = 0               # 上次MEDIUM汇总推送时间
        self._last_poll   = 0                    # 上次轮询时间
        self._industry_map = {}                  # {code6: industry}
        self._brief       = []                   # 当日新闻摘要列表
        self._lock        = threading.Lock()

        log("📡 消息雷达已初始化", module=MODULE)

    # ── 主入口 ────────────────────────────────

    def tick(self, positions: list, watch_list: list):
        """由 Sentinel 每轮调用。内部自带频率控制（5分钟一次）"""
        now = time.time()
        if now - self._last_poll < POLL_INTERVAL:
            return
        self._last_poll = now

        # 懒加载行业映射
        if not self._industry_map:
            self._industry_map = _load_basic_cache()

        all_codes = []
        code_to_meta = {}  # {code6: {name, ts_code, source}}

        for p in positions:
            code6 = p.get('ts_code', '').split('.')[0]
            if code6:
                all_codes.append(code6)
                code_to_meta[code6] = {
                    'name': p.get('name', code6),
                    'ts_code': p.get('ts_code', ''),
                    'source': 'position',
                    'change_pct': p.get('change_pct', p.get('pct_chg', None)),
                }

        for w in watch_list:
            code6 = w.get('ts_code', '').split('.')[0]
            if code6 and code6 not in code_to_meta:
                all_codes.append(code6)
                code_to_meta[code6] = {
                    'name': w.get('name', code6),
                    'ts_code': w.get('ts_code', ''),
                    'source': 'watchlist',
                    'change_pct': w.get('change_pct', w.get('pct_chg', None)),
                }

        if not all_codes:
            return

        log(f"轮询 {len(all_codes)} 只标的新闻...", module=MODULE)

        # 批量拉新闻
        news_map = _fetch_news_batch(all_codes)
        if not news_map:
            log("新闻拉取返回空", module=MODULE)
            return

        # 处理每只股的新闻
        with self._lock:
            self._seen = _load_seen()

        new_count = 0
        for code6, news_list in news_map.items():
            meta = code_to_meta.get(code6, {})
            if not meta or not news_list:
                continue
            for news in news_list:
                # [V17.2fix] 时效过滤前置: 在seen检查之前就拦截陈旧新闻
                _pub_t = news.get('发布时间', '')
                if _pub_t:
                    try:
                        import datetime as _dtm
                        _pdt = None
                        for _f in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
                            try:
                                _pdt = _dtm.datetime.strptime(_pub_t[:19], _f)
                                break
                            except ValueError:
                                continue
                        if _pdt:
                            _age_h = (_dtm.datetime.now() - _pdt).total_seconds() / 3600
                            if _age_h > 48:
                                continue  # 直接跳过,不标记seen,不处理,不推送
                    except Exception:
                        pass
                h = _news_hash(
                    news.get('新闻标题', ''),
                    news.get('发布时间', ''),
                )
                with self._lock:
                    if h in self._seen:
                        continue
                    # 标记为已见（先占位，防并发重复处理）
                    self._seen[h] = time.time()

                new_count += 1
                self._process_news(meta, news, watch_list)

        if new_count > 0:
            log(f"处理 {new_count} 条新新闻", module=MODULE)
            with self._lock:
                _save_seen(self._seen)

        # 检查是否需要发送 MEDIUM 汇总
        self._flush_medium_buffer()

    def _process_news(self, meta: dict, news: dict, watch_list: list):
        """处理单条新闻：AI评级 → 分级推送 → 写入brief"""
        stock_name = meta['name']
        # [V14.0-A] 关键词扩展信息注入
        if _KW_OPT_AVAILABLE:
            try:
                _kw_list = optimize_stock_keywords(stock_name, meta.get('sector', ''))
                meta['expanded_keywords'] = _kw_list
            except Exception:
                pass
        ts_code    = meta['ts_code']

        title   = news.get('新闻标题', '')
        content = news.get('新闻内容', '')
        pub_time = news.get('发布时间', '')

        if not title:
            return

        # [V17.1] 新闻时效性过滤：超过48小时的旧新闻直接丢弃
        if pub_time:
            try:
                import datetime as _dt
                # 支持多种时间格式
                _pub_dt = None
                for _fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%Y%m%d %H:%M:%S'):
                    try:
                        _pub_dt = _dt.datetime.strptime(pub_time[:19], _fmt)
                        break
                    except ValueError:
                        continue
                if _pub_dt:
                    _age_hours = (_dt.datetime.now() - _pub_dt).total_seconds() / 3600
                    if _age_hours > 48:
                        log(f"  [skip] {stock_name} 过期新闻({pub_time}) 已{_age_hours:.0f}h前", module=MODULE)
                        return
            except Exception:
                pass  # 解析失败不阻塞流程

        # [V32] 信号语义聚类中间件 (拦截雷同消息)
        try:
            from yoga_signal_deduplicator import should_forward
            sig_check = {
                "headline": title,
                "content": content,
                "symbol": stock_name,
                "category": "news_radar",
            }
            if should_forward(sig_check) is None:
                log(f"  [skip] {stock_name} 相似新闻被去重 ({title[:15]})", module=MODULE)
                return
        except ImportError:
            pass

        # AI 评级
        rating = _ai_rate_news(stock_name, title, content, change_pct=meta.get('change_pct'))
        intensity = rating.get('intensity', 'LOW')

        # 写入当日brief
        self._brief.append({
            'ts_code':   ts_code,
            'name':      stock_name,
            'title':     title,
            'pub_time':  pub_time,
            'source':    meta.get('source', ''),
            'direction': rating['direction'],
            'intensity': intensity,
            'summary':   rating['summary'],
            'suggestion': rating['suggestion'],
            'sectors':   rating.get('sectors', []),
        })
        self._save_brief()

        # LOW 级静默
        if intensity == 'LOW':
            return

        # 冷却检查
        now = time.time()
        last_push = self._cooldown.get(ts_code, 0)
        if now - last_push < COOLDOWN_SEC:
            return

        # 板块联动
        peers = _find_sector_peers(
            rating.get('sectors', []),
            watch_list,
            self._industry_map,
        )
        # 排除自身
        peers = [(n, c) for n, c in peers if c != ts_code]

        push_title, push_body = _format_push(stock_name, ts_code, news, rating, peers)

        if intensity == 'HIGH':
            self._cooldown[ts_code] = now
            log(f"🔴 HIGH推送: {stock_name} {rating['summary']}", module=MODULE)
            self.urgent_push(push_title, push_body, module=MODULE)
        elif intensity == 'MEDIUM':
            # 加入缓冲区，等待汇总推送
            self._medium_buf.append({
                'title': push_title,
                'body':  push_body,
                'ts_code': ts_code,
                'name':  stock_name,
                'summary': rating['summary'],
                'direction': rating['direction'],
            })
            self._cooldown[ts_code] = now
            log(f"🟡 MEDIUM入队: {stock_name} {rating['summary']}", module=MODULE)

    def _flush_medium_buffer(self):
        """每 MEDIUM_BATCH_MIN 分钟汇总推送一次 MEDIUM 级新闻"""
        if not self._medium_buf:
            return
        now = time.time()
        if now - self._last_medium_push < MEDIUM_BATCH_MIN * 60:
            return

        self._last_medium_push = now
        buf = self._medium_buf[:]
        self._medium_buf.clear()

        lines = [f"## 🟡 消息雷达汇总 {datetime.datetime.now().strftime('%H:%M')}\n"]
        for item in buf:
            d_emoji = {'BULLISH': '📈', 'BEARISH': '📉', 'NEUTRAL': '➡️'}.get(item['direction'], '➡️')
            lines.append(f"**{item['name']}** {d_emoji} {item['summary']}")

        count = len(buf)
        log(f"🟡 MEDIUM汇总推送 {count} 条", module=MODULE)
        self.push(
            f"📡 消息雷达 {count} 条关注信号",
            '\n'.join(lines),
            module=MODULE,
        )

    # ── 对外接口 ──────────────────────────────

    def get_daily_brief(self, min_intensity: str = 'MEDIUM') -> str:
        """
        返回当日新闻摘要文本，供 Brain prompt 注入。
        min_intensity: 'HIGH' 只返回高影响，'MEDIUM' 返回中高影响
        """
        allowed = ['HIGH'] if min_intensity == 'HIGH' else ['HIGH', 'MEDIUM']
        items = [b for b in self._brief if b.get('intensity') in allowed]

        if not items:
            return ''

        lines = ['【今日消息雷达摘要】']
        for item in items[-10:]:  # 最多注入10条
            d_emoji = {'BULLISH': '📈', 'BEARISH': '📉', 'NEUTRAL': '➡️'}.get(item['direction'], '➡️')
            lines.append(
                f"- {item['name']} {d_emoji} [{item['intensity']}] "
                f"{item['summary']} ({item['pub_time'][:10]})"
            )
        return '\n'.join(lines)

    def reset_daily(self):
        """收盘后调用，清空当日状态"""
        self._medium_buf.clear()
        self._cooldown.clear()
        self._last_medium_push = 0
        self._last_poll = 0
        # brief 保留（用于复盘），seen 在 _save_seen 里自动清理过期
        log("📡 消息雷达日内状态已重置", module=MODULE)

    def _save_brief(self):
        """持久化当日新闻摘要"""
        try:
            safe_json_save(_brief_path(), {
                'date': get_today_str(),
                'generated_at': datetime.datetime.now().isoformat(),
                'count': len(self._brief),
                'items': self._brief,
            })
        except Exception as e:
            log(f"brief保存失败: {e}", module=MODULE)


# ══════════════════════════════════════════════
# 独立运行（测试用）
# ══════════════════════════════════════════════

if __name__ == '__main__':
    import sys
    log("📡 NewsRadar 独立测试模式", module=MODULE)

    # 加载持仓
    pos_file = os.path.join(TRACK_PATH, 'positions.json')
    data = safe_json_load(pos_file, {'positions': [], 'watch_list': []})
    positions  = data.get('positions', [])
    watch_list = data.get('watch_list', [])

    log(f"持仓 {len(positions)} 只，观察 {len(watch_list)} 只", module=MODULE)

    radar = NewsRadar()
    # 强制触发（绕过5分钟限制）
    radar._last_poll = 0
    radar.tick(positions, watch_list)

    brief = radar.get_daily_brief()
    if brief:
        print("\n=== 今日Brief ===")
        print(brief)
    else:
        print("\n今日暂无中高影响新闻")
