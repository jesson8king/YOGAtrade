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
    from jaeger_core import get_config
    _token = get_config('tushare_token', '')
    if _token:
        ts.set_token(_token)
        _ts_pro = ts.pro_api(_token)
except:
    pass

MODULE = 'OvernightNews'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
SELF_GUARD_RUNTIME_SECONDS = 300.0
ENHANCEMENT_MIN_REMAINING_SECONDS = 150.0
AI_MIN_REMAINING_SECONDS = 90.0
PREDICTION_MIN_REMAINING_SECONDS = 120.0

_KPL_GLOBAL_INDEX_CODES = {
    'DJI': {'name': '道琼斯', 'market': '美股'},
    'IXIC': {'name': '纳斯达克', 'market': '美股'},
    'SPX': {'name': '标普500', 'market': '美股'},
    'HSI': {'name': '恒生指数', 'market': '港股'},
    'N225': {'name': '日经225', 'market': '日股'},
    'KS11': {'name': '韩国KOSPI', 'market': '韩股'},
    'KOSPI': {'name': '韩国KOSPI', 'market': '韩股'},
    'TWII': {'name': '台湾加权', 'market': '台股'},
}

_KPL_COMMODITY_CODES = {
    'WBS0Y': 'WTI原油',
    'BRN0Y': '布伦特原油',
    '@GC0W': '纽约金',
    '@HG0W': '纽约铜',
    '@NG0Y': '天然气',
    '@SI0W': '纽约银',
}

_AI_SUMMARY_BANNED_TERMS = [
    '【行动】', '【概率预测】', '成功率', '清仓', '加仓', '减仓', '买入', '卖出',
    '诊断', '概率预测', '持有观望', '建议',
]

_AI_SUMMARY_EMPTY_PHRASES = [
    '这些 news', '这些新闻', '相关的公司和行业', '可能产生影响', '特定板块的行业事件',
]

_A_SHARE_MARKET_HINTS = [
    'A股', '港股', '美股', '外盘', '原油', '黄金', '铜', '关税', '降息', '制裁',
    '半导体', '芯片', '算力', '机器人', '石油', '化工', '军工', '有色', '券商',
]

_AI_SUMMARY_BAD_ENDINGS = [
    '这些因素可能对A股', '可能对A股中的', '可能对A股', '相关公司和行业', '及AI',
]


def _extract_pct_value(value) -> float:
    """将 0.29% / +0.29 / 0.29 统一为 float 百分比。"""
    if value is None:
        return 0.0
    text = str(value).strip().replace('%', '')
    if not text:
        return 0.0
    try:
        return float(text)
    except Exception:
        return 0.0


def _extract_float_value(value) -> float:
    if value is None:
        return 0.0
    text = str(value).strip().replace(',', '')
    if not text:
        return 0.0
    try:
        return float(text)
    except Exception:
        return 0.0


def _load_kpl_global_snapshot(date_str: str) -> dict:
    cache_file = os.path.join(TRACK_PATH, 'kaipanla', f'global_indices_{date_str}.json')
    data = safe_json_load(cache_file, {})
    return data if isinstance(data, dict) else {}


def _remaining_runtime_seconds(started_at: float) -> float:
    elapsed = time.monotonic() - started_at
    return max(0.0, SELF_GUARD_RUNTIME_SECONDS - elapsed)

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
    """全球指数收盘 — 新浪实时行情（替代 Tushare）

    [V21.1-FIX] 改用 gb_ 前缀（美股实时），int_ 前缀已返回过期缓存数据
    gb_ 格式: 名称,收盘价,涨跌幅%,日期,涨跌额,开盘,最高,最低,52周高,52周低,成交量,...
    """
    items = []
    kpl_data = _load_kpl_global_snapshot(date_str)
    kpl_indices = kpl_data.get('CYWWZS', []) if isinstance(kpl_data, dict) else []
    if kpl_indices:
        for row in kpl_indices:
            code = str(row.get('code', '')).strip()
            info = _KPL_GLOBAL_INDEX_CODES.get(code)
            if not info:
                continue
            pct = _extract_pct_value(row.get('increase_rate'))
            close_price = _extract_float_value(row.get('last_px'))
            change = _extract_float_value(row.get('increase_amount'))
            items.append({
                'source': '全球指数(KPL缓存)',
                'category': 'global_market',
                'title': f"{info['name']}({info['market']}) {pct:+.2f}%",
                'content': f"收盘{close_price:.2f} 涨跌{change:+.2f} {pct:+.2f}%",
                'market': info['market'],
                'index_code': code,
                'pct_chg': round(pct, 2),
                'close': close_price,
                'impact': '',
                'time': date_str,
            })
        if items:
            log(f"  🌍 全球指数(KPL缓存): {len(items)}条", module=MODULE)
            return items

    # gb_ 系列（美股实时 — 已验证数据准确）
    gb_indices = {
        'gb_dji':   {'name': '道琼斯',   'market': '美股'},
        'gb_ixic':  {'name': '纳斯达克',  'market': '美股'},
        'gb_inx':   {'name': '标普500',   'market': '美股'},
    }
    # int_ 系列（亚太指数 — 仍有效）
    int_indices = {
        'int_hangseng': {'name': '恒生指数',  'market': '港股'},
        'int_nikkei':   {'name': '日经225',   'market': '日股'},
        'b_TWSE':       {'name': '台湾加权',  'market': '台股'},
        'b_KOSPI':      {'name': '韩国KOSPI', 'market': '韩股'},
    }
    all_symbols = {**gb_indices, **int_indices}
    try:
        import time
        symbol_str = ','.join(all_symbols.keys())
        url = f'https://hq.sinajs.cn/rn={int(time.time())}&list={symbol_str}'
        r = requests.get(url, timeout=10,
                         headers={**HEADERS, 'Referer': 'https://finance.sina.com.cn'})
        if r.status_code == 200:
            for line in r.text.strip().split(';'):
                if 'var hq_str' not in line or '=' not in line:
                    continue
                key_part = line.split('var hq_str_')[1].split('=')[0] if 'var hq_str_' in line else ''
                raw_val = line.split('=')[1].strip('"').strip()
                if not raw_val:
                    continue  # 空数据跳过
                vals = raw_val.split(',')
                info = all_symbols.get(key_part)
                if not info:
                    continue

                try:
                    if key_part.startswith('gb_'):
                        # gb_ 格式: 名称(0),收盘(1),涨跌幅%(2),日期(3),涨跌额(4),开盘(5),最高(6),最低(7)
                        if len(vals) < 5:
                            continue
                        close_price = float(vals[1])
                        pct = float(vals[2])
                        change = float(vals[4])
                    else:
                        # int_/b_ 旧格式: 名称(0),收盘(1),涨跌额(2),涨跌幅%(3)
                        if len(vals) < 4:
                            continue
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
    kpl_data = _load_kpl_global_snapshot(date_str)
    kpl_commodities = kpl_data.get('QQSP', []) if isinstance(kpl_data, dict) else []
    if kpl_commodities:
        for row in kpl_commodities:
            code = str(row.get('code', '')).strip()
            name = _KPL_COMMODITY_CODES.get(code)
            if not name:
                continue
            price = _extract_float_value(row.get('last_px'))
            pct = _extract_pct_value(row.get('increase_rate'))
            change = _extract_float_value(row.get('increase_amount'))
            items.append({
                'source': '国际期货(KPL缓存)',
                'category': 'commodity',
                'title': f"{name} {pct:+.2f}%",
                'content': f"最新价 {price:.3f} 涨跌{change:+.2f} {pct:+.2f}%",
                'commodity_code': code,
                'price': price,
                'pct_chg': round(pct, 2),
                'time': date_str,
            })
        if items:
            log(f"  🛢️ 大宗商品(KPL缓存): {len(items)}条", module=MODULE)
            return items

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
        from jaeger_core import call_qwen
    except:
        return ''

    filtered_news = _filter_news_for_ai(all_news)
    if not filtered_news:
        return ''

    # [V14.3+] 按 共振分 + 类别优先级 排序，扩容到40条
    _cat_pri = {'policy': 5, 'global_market': 4, 'commodity': 3, 'finance_news': 2}
    sorted_news = sorted(filtered_news, key=lambda x: (
        x.get('_resonance_score', 0) * 10,  # 共振权重最高
        _cat_pri.get(x.get('category', ''), 1),
    ), reverse=True)[:40]

    news_text = '\n'.join([
        f"{'🔥' if n.get('_resonance_score', 0) >= 6 else ''}[{n.get('source','')}] {n.get('title','')}"
        for n in sorted_news
    ])

    prompt = f"""你是A股盘前情报编辑。请把隔夜新闻压缩成一段可直接注入交易系统的摘要。

原始新闻：
{news_text}

写作任务：
1. 必须压缩成一段中文，不超过160字。
2. 内容顺序固定为：市场主线、外盘、商品、A股映射。
3. 只写确定性高、对次日A股有交易意义的信息。
4. 若某一项没有高价值信息，直接省略，不要凑字。

硬性禁止：
1. 禁止“今晚/隔夜市场要闻”“此外”“这些因素可能对A股产生影响”等播报腔。
2. 禁止空泛地说“相关公司和行业”“特定板块”。
3. 禁止输出操作建议、概率、诊断、成功率。
4. 禁止写伯克希尔股东大会、泛政治口水、纯国际社会新闻，除非明确传导到A股行业。
5. 若提到伊朗/中东，必须同时点明油价、黄金、军工或航运等传导链，否则不要写。

输出格式：
市场主线...；外盘...；商品...；A股映射..."""

    try:
        result = call_qwen(prompt, timeout=45, module=MODULE)
        result = _sanitize_ai_summary(result)
        if result:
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
    started_at = time.monotonic()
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

    # 6. [V21.1] 多源新闻增强（东方财富+新浪+华尔街见闻+同花顺+财联社）
    multi_source = []
    _resonance_signals = []
    if _remaining_runtime_seconds(started_at) >= ENHANCEMENT_MIN_REMAINING_SECONDS:
        try:
            from jaeger_news_multi_source import fetch_all_sources, filter_recent, enrich_news
            _seen_titles = set(n.get("title", "")[:20] for n in all_news)
            _raw = fetch_all_sources(eastmoney_limit=50, sina_limit=50, wallstreet_limit=100,
                                     ths_limit=50, cls_limit=50, enable_fulltext=True)
            _recent = filter_recent(_raw, hours=24)
            for _item in _recent:
                _key = _item["title"][:20]
                if _key not in _seen_titles:
                    _seen_titles.add(_key)
                    multi_source.append({
                        "source": _item["source"],
                        "category": "finance_news",
                        "title": _item["title"][:100],
                        "content": _item.get("content", "")[:500],
                        "time": _item.get("time", ""),
                        "url": _item.get("url", ""),
                    })
            all_news.extend(multi_source)
            log(f"  📡 多源增强: {len(multi_source)}条（东财+新浪+华尔街+同花顺+财联社）", module=MODULE)

            # [V14.3+] 信号提纯：对全部新闻做共振检测 + 智能类别标注
            all_news, _resonance_signals = enrich_news(all_news)
            if _resonance_signals:
                _top3 = _resonance_signals[:3]
                _desc = ' | '.join(f"{s['keyword']}({s['source_count']}源/{s['total_hits']}次)" for s in _top3)
                log(f"  🔥 共振检测: {len(_resonance_signals)}个信号 → {_desc}", module=MODULE)
        except Exception as _ms_e:
            log(f"  ⚠️ 多源采集跳过: {_ms_e}", module=MODULE)
    else:
        log("  ⏭ 多源增强跳过: network_degraded_runtime_budget", module=MODULE)

    log(f"\n📊 采集汇总: {len(all_news)}条", module=MODULE)
    log(f"   CCTV: {len(cctv)} | 全球指数: {len(global_idx)} | "
        f"东财: {len(eastmoney)} | 新浪: {len(sina)} | 商品: {len(commodities)}"
        f" | 多源增强(5源): {len(multi_source)}", module=MODULE)

    # 6. AI摘要
    ai_summary = ''
    if all_news and not test_mode and _remaining_runtime_seconds(started_at) >= AI_MIN_REMAINING_SECONDS:
        ai_summary = ai_summarize_news(all_news)
        # [V13.5-FIX] AI 摘要失败时，规则提取关键标题作为兜底
        if not ai_summary:
            _important = _filter_news_for_ai(all_news)
            if _important:
                ai_summary = '｜'.join(n.get('title', '')[:25] for n in _important[:5])
                log(f"  🔄 AI摘要(规则兜底): {len(ai_summary)}字", module=MODULE)
    elif all_news and not test_mode:
        _important = _filter_news_for_ai(all_news)
        if _important:
            ai_summary = '｜'.join(n.get('title', '')[:25] for n in _important[:5])
            log("  ⏭ AI摘要跳过: network_degraded_runtime_budget", module=MODULE)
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
            'multi_source': len(multi_source),
        },
        'resonance_signals': [
            {'keyword': s['keyword'], 'sources': s['source_count'], 'hits': s['total_hits']}
            for s in _resonance_signals[:10]
        ] if _resonance_signals else [],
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

    
    # [V14.0-P] 消息预判层 — 自动提取明日热点叙事
    if _remaining_runtime_seconds(started_at) >= PREDICTION_MIN_REMAINING_SECONDS:
        try:
            from jaeger_news_predictor import run_prediction
            pred_result = run_prediction(today)
            if pred_result and pred_result.get('predictions'):
                output['prediction'] = pred_result
                log(f"🔮 消息预判: {len(pred_result['predictions'])}条叙事线", module=MODULE)
        except Exception as _pred_e:
            log(f"⚠️ 消息预判失败: {_pred_e}", module=MODULE)
    else:
        log("⏭ 消息预判跳过: network_degraded_runtime_budget", module=MODULE)

    log(f"✅ 隔夜新闻采集完成 | {len(all_news)}条", module=MODULE)
    return output


def _build_global_summary(global_idx: list, commodities: list) -> str:
    """生成外盘摘要（纯规则，零LLM成本）"""
    lines = []

    code_alias = {'gb_dji': 'DJI', 'gb_ixic': 'IXIC', 'gb_inx': 'SPX'}
    global_idx = [
        {**g, 'index_code': code_alias.get(g.get('index_code'), g.get('index_code'))}
        for g in (global_idx or [])
    ]

    def _find_index(code: str):
        return next((g for g in global_idx if g.get('index_code') == code), None)

    # 美股
    dji = _find_index('DJI')
    ixic = _find_index('IXIC')
    spx = _find_index('SPX')
    us = [g for g in [dji, ixic, spx] if g]
    if us:
        us_text = '，'.join(f"{g.get('title', '').split('(')[0]}{g.get('pct_chg', 0):+.2f}%" for g in us)
        pct_values = [g.get('pct_chg', 0) for g in us]
        avg_pct = sum(pct_values) / len(pct_values)
        has_split = max(pct_values) - min(pct_values) >= 0.8 and any(p > 0 for p in pct_values) and any(p < 0 for p in pct_values)
        if has_split:
            lines.append(f"美股分化：{us_text}")
        elif avg_pct >= 0.8:
            lines.append(f"美股整体偏强：{us_text}")
        elif avg_pct <= -0.8:
            lines.append(f"美股整体承压：{us_text}")
        else:
            lines.append(f"美股震荡：{us_text}")

    # 港股 / 日韩
    for code in ['HSI', 'N225', 'KS11', 'KOSPI', 'TWII']:
        item = _find_index(code)
        if not item:
            continue
        pct = item.get('pct_chg', 0)
        if abs(pct) >= 0.35:
            lines.append(f"{item.get('title', '').split('(')[0]}{pct:+.2f}%")

    # 大宗
    if commodities:
        important = []
        for c in commodities:
            pct = c.get('pct_chg', 0)
            if abs(pct) >= 1:
                important.append(f"{c.get('title', '').split(' ')[0]}{pct:+.2f}%")
        if important:
            lines.append("大宗：" + '，'.join(important[:3]))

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


def _filter_news_for_ai(all_news: list) -> list:
    """只保留足够贴近次日A股判断的新闻，剔除泛政治噪音。"""
    filtered = []
    for item in all_news:
        category = item.get('category', '')
        title = item.get('title', '') or ''
        content = item.get('content', '') or ''
        text = f"{title} {content[:200]}"
        if category in ('policy', 'global_market', 'commodity'):
            filtered.append(item)
            continue
        if category != 'finance_news':
            continue
        score = item.get('_resonance_score', 0)
        if score >= 6:
            filtered.append(item)
            continue
        if any(kw in text for kw in ['证监会', '国务院', '央行', '美联储', '非农', 'PMI', '关税', '制裁', '原油', '黄金', '纳斯达克', '道琼斯']):
            filtered.append(item)
    return filtered


def _sanitize_ai_summary(text: str) -> str:
    if not text or not isinstance(text, str):
        return ''
    cleaned = re.sub(r'\s+', ' ', text).strip()
    if len(cleaned) < 20:
        return ''
    if any(term in cleaned for term in _AI_SUMMARY_BANNED_TERMS):
        return ''
    if re.search(r'(^|\s)[1-9][\.\、]', cleaned):
        return ''
    if '【' in cleaned or '】' in cleaned:
        return ''
    if any(term in cleaned for term in _AI_SUMMARY_EMPTY_PHRASES):
        return ''
    if any(cleaned.endswith(term) or term in cleaned[-20:] for term in _AI_SUMMARY_BAD_ENDINGS):
        return ''
    if '今晚/隔夜市场要闻' in cleaned or '这些因素可能对A股' in cleaned:
        return ''
    if '伊朗' in cleaned and not any(term in cleaned for term in ['原油', '油价', '霍尔木兹', '军工', '黄金', '制裁', '关税']):
        return ''
    if not any(term in cleaned for term in _A_SHARE_MARKET_HINTS):
        return ''
    if cleaned.count('；') < 1 and cleaned.count(';') < 1:
        return ''
    return cleaned[:180]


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
