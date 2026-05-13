#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📰 隔夜新闻增强采集器 (jaeger_overnight_news.py)
============================================================
YOGA V13.1 新增 — 补齐 P8 晨间发酵的「隔夜消息源」短板

数据源：
  1. CCTV新闻联播 (Tushare cctv_news) — 顶层政策信号
  2. 全球指数收盘 (Tushare index_global) — 美/日/韩/港外盘联动
  3. 东方财富7×24快讯 (HTTP) — 实时财经要闻
  4. 新浪财经要闻 (HTTP) — 行业大事件
  5. 国内期货夜盘 (Tushare) — 大宗商品信号

产出：
  track/overnight_news_YYYYMMDD.json — 次日晨间发酵的输入
  
调度：23:35（当晚采集）+ 07:50（次日早晨补采）
============================================================
"""

import os
import sys
import json
import datetime
import traceback
import re
import time

# ============================================================
# 0. 环境兼容
# ============================================================
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, OUTPUT_PATH, LOG_DIR,
        log, log_error, safe_json_load, safe_json_save,
        push_wechat, get_today_str
    )
except ImportError:
    BASE_PATH = os.path.dirname(os.path.abspath(__file__))
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    for _d in [TRACK_PATH]:
        os.makedirs(_d, exist_ok=True)
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw): log(f"PUSH: {t}")
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')

import requests

# Tushare
_ts_pro = None
try:
    import tushare as ts
    cfg_file = os.path.join(BASE_PATH, 'config.json')
    if os.path.exists(cfg_file):
        with open(cfg_file) as f:
            _cfg = json.load(f)
        ts.set_token(_cfg.get('tushare_token', ''))
        _ts_pro = ts.pro_api(_cfg.get('tushare_token', ''))
        _ts_pro._DataApi__http_url = _cfg.get('tushare_url', '')
except:
    pass

MODULE = 'OvernightNews'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

# ============================================================
# 1. CCTV 新闻联播 (顶层政策)
# ============================================================

def fetch_cctv_news(date_str: str) -> list:
    """政策/宏观新闻 — 新浪7x24快讯 + 同花顺（替代 Tushare CCTV）"""
    items = []
    import re as _re

    # [V14.0-FIX] 数据源1: 新浪7x24快讯
    try:
        url = 'https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size=30&zhibo_id=152&tag_id=0&dire=f&dpc=1'
        r = requests.get(url, timeout=15, headers=HEADERS)
        if r.status_code == 200:
            data = r.json()
            feeds = data.get('result', {}).get('data', {}).get('feed', {}).get('list', [])
            for f in feeds:
                rich = f.get('rich_text', '') or f.get('content', '')
                clean = _re.sub('<[^>]+>', '', rich).strip()
                if not clean or len(clean) < 10:
                    continue
                # 提取标题（取第一句 或 【】中的内容）
                title_match = _re.search(r'[【\[](.+?)[】\]]', clean)
                title = title_match.group(1)[:80] if title_match else clean[:80]
                items.append({
                    'source': '新浪7x24',
                    'category': 'finance_news',
                    'title': title,
                    'content': clean[:300],
                    'time': f.get('create_time', date_str),
                    'weight': _classify_policy_weight(title, clean),
                })
            log(f"  📡 新浪7x24: {len(items)}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 新浪7x24: {e}", module=MODULE)

    # [V14.0-FIX] 数据源2: 同花顺新闻
    ths_count = 0
    try:
        url2 = 'https://news.10jqka.com.cn/tapp/news/push/stock/?page=1&tag=&track=website&pagesize=20'
        r2 = requests.get(url2, timeout=15, headers=HEADERS)
        if r2.status_code == 200:
            data2 = r2.json()
            news_list = data2.get('data', {}).get('list', [])
            seen_titles = {it['title'] for it in items}
            for news in news_list:
                title = news.get('title', '')
                if not title or title in seen_titles:
                    continue
                digest = news.get('digest', '')
                items.append({
                    'source': '同花顺',
                    'category': 'finance_news',
                    'title': title[:100],
                    'content': digest[:300] if digest else '',
                    'time': news.get('ctime', date_str),
                    'url': news.get('url', ''),
                    'weight': _classify_policy_weight(title, digest or ''),
                })
                ths_count += 1
                seen_titles.add(title)
            log(f"  📰 同花顺: {ths_count}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 同花顺: {e}", module=MODULE)

    return items


def _classify_policy_weight(title: str, content: str) -> str:
    """政策新闻权重分类"""
    text = title + content
    if any(k in text for k in ['习近平', '总书记', '国务院', '政治局', '中央经济']):
        return 'TOP'  # 最高层
    if any(k in text for k in ['发改委', '央行', '证监会', '工信部', '国资委', '财政部']):
        return 'HIGH'  # 部委级
    if any(k in text for k in ['经济', '产业', '科技', '金融', '贸易', '关税']):
        return 'MEDIUM'
    return 'LOW'


# ============================================================
# 2. 全球指数收盘 (外盘联动)
# ============================================================

# 重点关注的全球指数
GLOBAL_INDEX_MAP = {
    'SPX': {'name': '标普500', 'market': '美股'},
    'DJI': {'name': '道琼斯', 'market': '美股'},
    'IXIC': {'name': '纳斯达克', 'market': '美股'},
    'HSI': {'name': '恒生指数', 'market': '港股'},
    'HKTECH': {'name': '恒生科技', 'market': '港股'},
    'N225': {'name': '日经225', 'market': '日股'},
    'KS11': {'name': '韩国综合', 'market': '韩股'},
    'TWII': {'name': '台湾加权', 'market': '台股'},
}


def fetch_global_indices(date_str: str) -> list:
    """全球指数收盘 — 新浪实时行情（替代 Tushare）"""
    items = []
    # [V14.0-FIX] 改用新浪行情接口，Tushare index_global 已不可用
    sina_indices = {
        'int_dji':     {'name': '道琼斯',   'market': '美股'},
        'int_nasdaq':  {'name': '纳斯达克',  'market': '美股'},
        'int_sp500':   {'name': '标普500',   'market': '美股'},
        'int_hangseng':{'name': '恒生指数',  'market': '港股'},
        'int_nikkei':  {'name': '日经225',   'market': '日股'},
        'b_TWSE':      {'name': '台湾加权',  'market': '台股'},
        'b_KOSPI':     {'name': '韩国KOSPI', 'market': '韩股'},
    }
    try:
        symbol_str = ','.join(sina_indices.keys())
        url = f'https://hq.sinajs.cn/rn=1&list={symbol_str}'
        r = requests.get(url, timeout=10,
                         headers={**HEADERS, 'Referer': 'https://finance.sina.com.cn'})
        if r.status_code == 200:
            for line in r.text.strip().split(';'):
                if 'var hq_str' not in line or '=' not in line:
                    continue
                # 解析 var hq_str_int_dji="道琼斯,46247.29,299.97,0.65";
                key_part = line.split('var hq_str_')[1].split('=')[0] if 'var hq_str_' in line else ''
                vals = line.split('=')[1].strip('"').split(',')
                info = sina_indices.get(key_part)
                if not info or len(vals) < 4:
                    continue
                try:
                    close_price = float(vals[1])
                    change = float(vals[2])
                    pct = float(vals[3])
                except (ValueError, IndexError):
                    continue

                if abs(pct) < 0.3:
                    impact = '平盘'
                elif pct > 2:
                    impact = '大涨利好'
                elif pct > 0.5:
                    impact = '上涨偏多'
                elif pct < -2:
                    impact = '大跌利空'
                elif pct < -0.5:
                    impact = '下跌偏空'
                else:
                    impact = '微幅波动'

                items.append({
                    'source': '全球指数(新浪)',
                    'category': 'global_market',
                    'title': f"{info['name']}({info['market']}) {pct:+.2f}%",
                    'content': f"收盘{close_price:.2f} 涨跌{change:+.2f} {pct:+.2f}%",
                    'market': info['market'],
                    'index_code': key_part,
                    'pct_chg': round(pct, 2),
                    'close': close_price,
                    'impact': impact,
                    'time': date_str,
                })
            log(f"  🌍 全球指数(新浪): {len(items)}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 全球指数: {e}", module=MODULE)
    return items


# ============================================================
# 3. 东方财富7×24快讯
# ============================================================

def fetch_eastmoney_news() -> list:
    """东方财富公告+异动 — 保留有效数据"""
    items = []
    # [V14.0-FIX] 保留公告接口（精选重要公告）
    try:
        url = 'https://np-anotice-stock.eastmoney.com/api/security/ann?cb=&sr=-1&page_size=30&page_index=1&ann_type=SHA,CYB,SZA&client_source=web&f_node=0&s_node=0'
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            ann_list = data.get('data', {}).get('list', [])
            # 过滤: 只保留重要公告(业绩/并购/分红)，跳过年报/规章/任免
            important_kw = ['业绩', '并购', '收购', '重大', '分红', '回购', '增持',
                           '减持', '定增', '解禁', '战略', '合作', '中标', '突破']
            skip_kw = ['述职', '薪酬管理', '内控', '独立意见', '股东会',
                      '章程', '审计', '专项', '管理制度']
            for ann in ann_list[:30]:
                title = ann.get('title', '')
                if not title:
                    continue
                # 跳过垃圾公告
                if any(sk in title for sk in skip_kw):
                    continue
                # 优先收入重要公告
                is_important = any(ik in title for ik in important_kw)
                if is_important or len(items) < 5:
                    items.append({
                        'source': '东方财富公告',
                        'category': 'announcement',
                        'title': title[:100],
                        'content': ann.get('content', '')[:200],
                        'time': ann.get('notice_date', ''),
                    })
    except:
        pass

    # 保留异动接口
    try:
        url2 = 'https://push2ex.eastmoney.com/getAllStockChanges?type=8201,8202,8193&pageindex=0&pagesize=30&ut=7eea3edcaed734bea9cb&dpt=wzsda'
        r = requests.get(url2, headers=HEADERS, timeout=10)
        if r.status_code == 200:
            data = r.json()
            allstock = data.get('data', {}).get('allstock', [])
            for s in allstock[:10]:
                info = s.get('info', '')
                if info:
                    items.append({
                        'source': '东方财富异动',
                        'category': 'market_move',
                        'title': f"{s.get('n','')} {info}",
                        'content': '',
                        'time': s.get('tm', ''),
                    })
    except:
        pass

    if items:
        log(f"  📰 东方财富: {len(items)}条", module=MODULE)
    return items


# ============================================================
# 4. 新浪财经要闻
# ============================================================

def fetch_sina_news() -> list:
    """新浪财经要闻 — 行业大事件"""
    items = []
    try:
        # 新浪财经 RSS/API
        url = 'https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&k=&num=30&page=1&r=0.1'
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            data = r.json()
            news_list = data.get('result', {}).get('data', [])
            for news in news_list[:20]:
                title = news.get('title', '')
                if title and len(title) > 5:
                    items.append({
                        'source': '新浪财经',
                        'category': 'finance_news',
                        'title': title[:100],
                        'content': news.get('intro', news.get('summary', ''))[:200],
                        'time': news.get('ctime', ''),
                        'url': news.get('url', ''),
                    })
            log(f"  📰 新浪财经: {len(items)}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 新浪财经: {e}", module=MODULE)
    return items


# ============================================================
# 5. 国内期货夜盘 (大宗商品)
# ============================================================

def fetch_commodity_prices(date_str: str) -> list:
    """大宗商品 — 新浪国际期货行情（替代 Tushare）"""
    items = []
    # [V14.0-FIX] 改用新浪国际期货接口
    sina_futures = {
        'hf_GC':  '黄金(COMEX)',
        'hf_SI':  '白银(COMEX)',
        'hf_CL':  '原油(WTI)',
        'hf_HG':  '铜(COMEX)',
        'hf_NG':  '天然气',
    }
    try:
        symbol_str = ','.join(sina_futures.keys())
        url = f'https://hq.sinajs.cn/rn=1&list={symbol_str}'
        r = requests.get(url, timeout=10,
                         headers={**HEADERS, 'Referer': 'https://finance.sina.com.cn'})
        if r.status_code == 200:
            for line in r.text.strip().split(';'):
                if 'var hq_str' not in line or '=' not in line:
                    continue
                key_raw = line.split('var hq_str_')[1].split('=')[0] if 'var hq_str_' in line else ''
                name = sina_futures.get(key_raw, '')
                if not name:
                    continue
                vals = line.split('=')[1].strip('"').split(',')
                if len(vals) >= 1:
                    try:
                        price = float(vals[0])
                    except ValueError:
                        continue
                    items.append({
                        'source': '国际期货(新浪)',
                        'category': 'commodity',
                        'title': f"{name} ${price:.2f}",
                        'content': f"最新价 ${price:.2f}",
                        'price': price,
                        'time': date_str,
                    })
            log(f"  🛢️ 大宗商品(新浪): {len(items)}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 大宗商品: {e}", module=MODULE)
    return items


# ============================================================
# 6. AI 提炼摘要 (可选, 用于精简大量新闻)
# ============================================================

# [V14.0-A] 关键词优化集成
try:
    from jaeger_keyword_optimizer import optimize_news_query
    _KW_OPT_AVAIL = True
except ImportError:
    _KW_OPT_AVAIL = False

def ai_summarize_news(all_news: list) -> str:
    """用LLM对原始新闻做一句话提炼（给P8发酵用）"""
    if not all_news:
        return ''

    try:
        from jaeger_core import call_ai_chain_fast
    except:
        return ''

    # 只取前30条最重要的
    sorted_news = sorted(all_news, key=lambda x: {
        'policy': 5, 'global_market': 4, 'commodity': 3, 'finance_news': 2
    }.get(x.get('category', ''), 1), reverse=True)[:30]

    news_text = '\n'.join([
        f"[{n.get('source','')}] {n.get('title','')}"
        for n in sorted_news
    ])

    prompt = f"""请用中文总结今晚/隔夜的市场要闻，重点关注：
1. 有哪些重大政策出台？
2. 外盘（美股/港股/日韩）整体走势如何？
3. 大宗商品（原油/黄金/铜）有无异常波动？
4. 有无可能影响A股特定板块的行业事件？

原始新闻：
{news_text}

请用不超过200字的精炼摘要回答，只保留对次日A股有实际影响的信息。"""

    try:
        result = call_ai_chain_fast(prompt, max_tokens=400)
        if result and isinstance(result, str) and len(result) > 20:
            log(f"  🤖 AI摘要: {len(result)}字", module=MODULE)
            return result
    except:
        pass
    return ''


# ============================================================
# 7. 主运行函数
# ============================================================

def run_overnight_news(date_str: str = None, test_mode: bool = False) -> dict:
    """隔夜新闻采集主入口"""
    today = date_str or get_today_str()
    log(f"📰 隔夜新闻采集启动 | {today}", module=MODULE)

    all_news = []

    # 1. CCTV新闻联播
    cctv = fetch_cctv_news(today)
    all_news.extend(cctv)

    # 2. 全球指数
    global_idx = fetch_global_indices(today)
    all_news.extend(global_idx)

    # 3. 东方财富
    eastmoney = fetch_eastmoney_news()
    all_news.extend(eastmoney)

    # 4. 新浪财经
    sina = fetch_sina_news()
    all_news.extend(sina)

    # 5. 大宗商品
    commodities = fetch_commodity_prices(today)
    all_news.extend(commodities)

    log(f"\n📊 采集汇总: {len(all_news)}条", module=MODULE)
    log(f"   CCTV: {len(cctv)} | 全球指数: {len(global_idx)} | "
        f"东财: {len(eastmoney)} | 新浪: {len(sina)} | 商品: {len(commodities)}", module=MODULE)

    # 6. AI摘要
    ai_summary = ''
    if all_news and not test_mode:
        ai_summary = ai_summarize_news(all_news)
        # [V13.5-FIX] AI 摘要失败时，规则提取关键标题作为兜底
        if not ai_summary:
            _important = [n for n in all_news if n.get('category') in ('finance_news', 'global_market', 'commodity', 'policy')]
            if _important:
                ai_summary = '｜'.join(n.get('title', '')[:25] for n in _important[:5])
                log(f"  🔄 AI摘要(规则兜底): {len(ai_summary)}字", module=MODULE)

    # 7. 生成外盘摘要（规则版，不依赖AI）
    global_summary = _build_global_summary(global_idx, commodities)
    # [V13.5-FIX] Tushare 外盘源失败时，从新闻标题智能提取兜底
    if not global_summary and all_news:
        global_summary = _fallback_global_summary_from_news(all_news)
        if global_summary:
            log(f"  🔄 外盘摘要(兜底): {global_summary[:60]}...", module=MODULE)

    # 8. 保存
    output = {
        'date': today,
        'collected_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'total': len(all_news),
        'by_source': {
            'cctv': len(cctv),
            'global_index': len(global_idx),
            'eastmoney': len(eastmoney),
            'sina': len(sina),
            'commodity': len(commodities),
        },
        'global_summary': global_summary,
        'ai_summary': ai_summary,
        'news': all_news,
    }

    out_file = os.path.join(TRACK_PATH, f'overnight_news_{today}.json')
    safe_json_save(out_file, output)
    log(f"💾 保存: {out_file}", module=MODULE)

    # 9. 推送 [V13.5-FIX: 增加 Top5 关键新闻标题兜底]
    if all_news and not test_mode:
        push_text = f"📰 隔夜新闻 | {len(all_news)}条\n\n"
        if global_summary:
            push_text += f"🌍 外盘:\n{global_summary}\n\n"
        if ai_summary:
            push_text += f"🤖 AI摘要:\n{ai_summary}\n\n"

        # 政策新闻
        policy = [n for n in cctv if n.get('weight') in ('TOP', 'HIGH')]
        if policy:
            push_text += "📋 重要政策:\n"
            for p in policy[:5]:
                push_text += f"  [{p.get('weight','')}] {p.get('title','')[:50]}\n"
            push_text += "\n"

        # [V13.5-FIX] Top5 关键新闻兜底（确保推送永不为空壳）
        # 优先级: finance_news > global_market > commodity > policy > announcement
        _priority = {'policy': 5, 'global_market': 4, 'commodity': 3, 'finance_news': 2, 'announcement': 0}
        key_news = sorted(
            [n for n in all_news if n.get('category') != 'announcement'],
            key=lambda x: _priority.get(x.get('category', ''), 1),
            reverse=True
        )
        if not key_news:
            key_news = all_news  # 全是公告也给看标题
        if key_news:
            push_text += "📌 要闻速览:\n"
            for _ki, _kn in enumerate(key_news[:5], 1):
                _src_short = _kn.get('source', '')
                if len(_src_short) > 4:
                    _src_short = _src_short[:4]
                push_text += f"  {_ki}. [{_src_short}] {_kn.get('title', '')[:42]}\n"

        push_wechat(f"📰 隔夜新闻 | {today}", push_text, module=MODULE)

    log(f"✅ 隔夜新闻采集完成 | {len(all_news)}条", module=MODULE)
    return output


def _build_global_summary(global_idx: list, commodities: list) -> str:
    """生成外盘摘要（纯规则，零LLM成本）"""
    lines = []

    # 美股
    us = [g for g in global_idx if g.get('market') == '美股']
    if us:
        avg_pct = sum(g.get('pct_chg', 0) for g in us) / len(us)
        if avg_pct > 1:
            lines.append(f"美股大涨({avg_pct:+.1f}%)，利好A股科技/消费")
        elif avg_pct > 0.3:
            lines.append(f"美股收涨({avg_pct:+.1f}%)，偏多")
        elif avg_pct < -1:
            lines.append(f"美股大跌({avg_pct:+.1f}%)，A股承压")
        elif avg_pct < -0.3:
            lines.append(f"美股收跌({avg_pct:+.1f}%)，偏空")
        else:
            lines.append(f"美股平盘({avg_pct:+.1f}%)")

    # 港股
    hk = [g for g in global_idx if g.get('market') == '港股']
    if hk:
        hsi = next((g for g in hk if g.get('index_code') == 'HSI'), None)
        if hsi:
            pct = hsi.get('pct_chg', 0)
            lines.append(f"恒指{pct:+.1f}%{'偏多' if pct > 0.3 else '偏空' if pct < -0.3 else ''}")

    # 日韩
    jk = [g for g in global_idx if g.get('market') in ('日股', '韩股')]
    if jk:
        for g in jk:
            pct = g.get('pct_chg', 0)
            if abs(pct) > 1:
                lines.append(f"{g.get('title','')}")

    # 大宗
    if commodities:
        for c in commodities:
            pct = c.get('pct_chg', 0)
            if abs(pct) > 1:
                lines.append(f"{c.get('title','')}")

    return '; '.join(lines) if lines else ''


def _fallback_global_summary_from_news(all_news: list) -> str:
    """[V13.5-FIX] 当 Tushare 外盘源失败时，从新浪/东财新闻标题提取外盘关键信息"""
    keywords_map = {
        '美股': ['美股', '纳斯达克', '道琼斯', '标普', 'S&P', '华尔街'],
        '港股': ['港股', '恒指', '恒生', '港交所'],
        '日韩': ['日经', '日股', '韩股', '东证'],
        '原油': ['原油', '油价', 'WTI', '布伦特'],
        '黄金': ['黄金', '金价', '贵金属'],
        '美联储': ['美联储', 'Fed', '加息', '降息', '美债'],
        '地缘': ['关税', '制裁', '停火', '冲突', '伊朗', '特朗普'],
    }
    found = {}
    for n in all_news:
        title = n.get('title', '')
        for tag, kws in keywords_map.items():
            if tag not in found:
                for kw in kws:
                    if kw in title:
                        found[tag] = title[:40]
                        break
    if not found:
        return ''
    lines = [f"{tag}: {title}" for tag, title in list(found.items())[:5]]
    return '; '.join(lines)


# ============================================================
# 8. P8 发酵引擎的接口
# ============================================================

def get_overnight_context(date_str: str = None) -> str:
    """
    供 P8 晨间发酵调用。
    返回格式化的隔夜新闻上下文。
    """
    ds = date_str or get_today_str()
    # 查找当日或前一日的隔夜新闻
    for d in [ds, _prev_date(ds)]:
        f = os.path.join(TRACK_PATH, f'overnight_news_{d}.json')
        data = safe_json_load(f, {})
        if data and data.get('total', 0) > 0:
            lines = []
            # 外盘摘要
            gs = data.get('global_summary', '')
            if gs:
                lines.append(f'外盘: {gs}')
            # AI摘要
            ai = data.get('ai_summary', '')
            if ai:
                lines.append(f'要闻: {ai[:200]}')
            # 政策新闻
            policy = [n for n in data.get('news', [])
                      if n.get('category') == 'policy' and n.get('weight') in ('TOP', 'HIGH')]
            if policy:
                lines.append('政策: ' + '; '.join(p.get('title', '')[:40] for p in policy[:3]))
            return '\n'.join(lines)
    return ''


def _prev_date(ds: str) -> str:
    dt = datetime.datetime.strptime(ds, '%Y%m%d')
    return (dt - datetime.timedelta(days=1)).strftime('%Y%m%d')


# ============================================================
# 9. CLI
# ============================================================

if __name__ == '__main__':
    test = '--test' in sys.argv
    date = None
    for arg in sys.argv[1:]:
        if arg.isdigit() and len(arg) == 8:
            date = arg
            break

    result = run_overnight_news(date_str=date, test_mode=test)
    if result:
        print(f"\n📰 隔夜新闻: {result.get('total', 0)}条")
        gs = result.get('global_summary', '')
        if gs:
            print(f"🌍 外盘: {gs}")
        ai = result.get('ai_summary', '')
        if ai:
            print(f"🤖 AI: {ai[:200]}")
