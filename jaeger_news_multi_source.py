# -*- coding: utf-8 -*-
"""
YOGA V21.1 多源新闻采集 & 信号提纯模块
jaeger_news_multi_source.py

从东方财富、新浪财经、华尔街见闻、同花顺、财联社五个公开源采集财经新闻，
并提供多源共振检测、智能类别标注等信号提纯功能。

使用方式：
    from jaeger_news_multi_source import fetch_all_sources, enrich_news

    # 一次性获取所有源
    news = fetch_all_sources()

    # 信号提纯（共振检测 + 类别标注）
    enriched, resonance = enrich_news(news)

独立测试：
    python3 jaeger_news_multi_source.py --test
    python3 jaeger_news_multi_source.py --test-resonance
"""

import requests
import json
import time
import logging
import re
from datetime import datetime, timedelta
from collections import defaultdict
from bs4 import BeautifulSoup

logger = logging.getLogger("yoga.news_multi_source")

# ── 通用配置 ──────────────────────────────────────────────────
_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/javascript, */*; q=0.01',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}
_TIMEOUT = 10  # 单源超时秒数


# ── 文本清洗 ──────────────────────────────────────────────────
def _clean_text(text):
    """清洗新闻文本：去除广告、免责声明、HTML标签"""
    if not text:
        return ""
    # 去HTML标签
    text = re.sub(r'<[^>]+>', '', text)
    # 去除常见免责声明
    patterns = [
        r'郑重声明：东方财富发布.*$',
        r'风险提示及免责条款.*$',
        r'海量资讯、精准解读，尽在新浪财经APP.*$',
        r'文章来源：.*?\s',
        r'责任编辑：.*$',
        r'\(文章来源：[^)]*\)',
    ]
    for p in patterns:
        text = re.sub(p, '', text, flags=re.DOTALL | re.IGNORECASE)
    # 多余空白
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def _truncate(text, max_len=500):
    """截断文本到指定长度"""
    if not text:
        return ""
    return text[:max_len] + ("..." if len(text) > max_len else "")


# ═══════════════════════════════════════════════════════════════
# 1. 东方财富 · 财经导读
# ═══════════════════════════════════════════════════════════════
def fetch_eastmoney(limit=50):
    """
    采集东方财富财经导读新闻（JSONP API，不需要 Selenium）。

    Args:
        limit: 获取条数，最大100

    Returns:
        list[dict]: 统一格式新闻列表
    """
    results = []
    try:
        ts = str(int(time.time() * 1000))
        url = (
            f"https://np-listapi.eastmoney.com/comm/web/getNewsByColumns"
            f"?client=web&biz=web_news_col&column=345&order=1"
            f"&needInteractData=0&page_index=1&page_size={limit}"
            f"&req_trace={ts}"
            f"&fields=code,showTime,title,mediaName,summary,url,uniqueUrl,Np_dst"
            f"&types=1,20&callback=jQuery&_={ts}"
        )
        headers = {**_HEADERS, 'Referer': 'https://finance.eastmoney.com/'}
        r = requests.get(url, headers=headers, timeout=_TIMEOUT)
        r.raise_for_status()

        # 解析 JSONP: jQuery(...) → 提取 JSON
        text = r.text
        start = text.index('(') + 1
        end = text.rindex(')')
        data = json.loads(text[start:end])

        for item in data.get('data', {}).get('list', []):
            title = (item.get('title') or '').strip()
            summary = _clean_text(item.get('summary', ''))
            show_time = item.get('showTime', '')
            news_url = item.get('uniqueUrl') or item.get('url', '')

            if not title:
                continue

            results.append({
                'title': title,
                'content': _truncate(summary),
                'source': '东方财富',
                'url': news_url,
                'time': show_time,
                'media': item.get('mediaName', ''),
            })

        logger.info(f"[东方财富] 采集 {len(results)} 条新闻")
    except Exception as e:
        logger.warning(f"[东方财富] 采集失败: {e}")

    return results


# ═══════════════════════════════════════════════════════════════
# 2. 新浪财经 · 滚动新闻
# ═══════════════════════════════════════════════════════════════
def fetch_sina(limit=50):
    """
    采集新浪财经滚动新闻（JSON API）。

    Args:
        limit: 获取条数，最大50/页

    Returns:
        list[dict]: 统一格式新闻列表
    """
    results = []
    try:
        ts = str(int(time.time() * 1000))
        url = (
            f"https://feed.mix.sina.com.cn/api/roll/get"
            f"?pageid=384&lid=2519&num={limit}&page=1&_={ts}"
        )
        headers = {**_HEADERS, 'Referer': 'https://finance.sina.com.cn/'}
        r = requests.get(url, headers=headers, timeout=_TIMEOUT)
        r.raise_for_status()
        data = r.json()

        for item in data.get('result', {}).get('data', []):
            title = (item.get('title') or '').strip()
            # 新浪有 intro 和 summary 两个字段
            intro = _clean_text(item.get('intro') or item.get('summary', ''))
            # ctime 是 Unix 时间戳
            ctime = item.get('ctime', '')
            try:
                time_str = datetime.fromtimestamp(int(ctime)).strftime('%Y-%m-%d %H:%M')
            except (ValueError, TypeError, OSError):
                time_str = str(ctime)

            news_url = item.get('url', '')
            media = item.get('media_name', '')

            if not title:
                continue

            results.append({
                'title': title,
                'content': _truncate(intro),
                'source': '新浪财经',
                'url': news_url,
                'time': time_str,
                'media': media,
            })

        logger.info(f"[新浪财经] 采集 {len(results)} 条新闻")
    except Exception as e:
        logger.warning(f"[新浪财经] 采集失败: {e}")

    return results


# ═══════════════════════════════════════════════════════════════
# 3. 华尔街见闻 · 全球资讯
# ═══════════════════════════════════════════════════════════════
def fetch_wallstreet(limit=100):
    """
    采集华尔街见闻全球资讯（JSON API）。

    Args:
        limit: 获取条数，最大200

    Returns:
        list[dict]: 统一格式新闻列表
    """
    results = []
    try:
        url = (
            f"https://api-one-wscn.awtmt.com/apiv1/content/information-flow"
            f"?channel=global&accept=article&limit={limit}"
        )
        headers = {**_HEADERS, 'Referer': 'https://wallstreetcn.com/'}
        r = requests.get(url, headers=headers, timeout=_TIMEOUT)
        r.raise_for_status()
        data = r.json()

        for item in data.get('data', {}).get('items', []):
            res = item.get('resource', {})
            title = (res.get('title') or '').strip()
            content_short = _clean_text(res.get('content_short', ''))
            # display_time 是 Unix 时间戳
            display_time = res.get('display_time', 0)
            try:
                time_str = datetime.fromtimestamp(int(display_time)).strftime('%Y-%m-%d %H:%M')
            except (ValueError, TypeError, OSError):
                time_str = ''

            news_url = res.get('uri', '')
            source_name = res.get('source_name', '华尔街见闻')

            if not title:
                continue

            results.append({
                'title': title,
                'content': _truncate(content_short),
                'source': '华尔街见闻',
                'url': news_url,
                'time': time_str,
                'media': source_name,
            })

        logger.info(f"[华尔街见闻] 采集 {len(results)} 条新闻")
    except Exception as e:
        logger.warning(f"[华尔街见闻] 采集失败: {e}")

    return results


# ═══════════════════════════════════════════════════════════════
# 4. 同花顺 · 要闻精华 (V21.1 新增)
# ═══════════════════════════════════════════════════════════════
def fetch_ths(limit=50):
    """
    采集同花顺要闻精华（静态 HTML 解析 + 全文抓取）。
    数据源: https://stock.10jqka.com.cn/ywjh_list/

    Args:
        limit: 最大获取条数

    Returns:
        list[dict]: 统一格式新闻列表
    """
    results = []
    pages = min(limit // 20 + 1, 5)  # 最多5页，避免过载

    for page in range(1, pages + 1):
        try:
            url = f"https://stock.10jqka.com.cn/ywjh_list/index_{page}.shtml"
            r = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
            r.raise_for_status()
            r.encoding = r.apparent_encoding or 'gbk'  # 同花顺使用 GBK 编码
            soup = BeautifulSoup(r.text, 'html.parser')

            items = soup.find_all('span', class_='arc-title')
            for t in items:
                if not t.a:
                    continue
                title = t.a.text.strip()
                link = t.a.get('href', '')
                if not title or not link:
                    continue

                news_item = {
                    'title': title,
                    'content': '',
                    'source': '同花顺',
                    'url': link,
                    'time': '',
                    'media': '',
                }

                # 抓取全文
                try:
                    r2 = requests.get(link, headers=_HEADERS, timeout=_TIMEOUT)
                    r2.encoding = r2.apparent_encoding or 'gbk'
                    soup2 = BeautifulSoup(r2.text, 'html.parser')
                    content_div = soup2.find('div', id='contentApp')
                    if content_div:
                        news_item['content'] = _truncate(_clean_text(content_div.text.strip()))
                    pub_time = soup2.find('span', id='pubtime_baidu')
                    if pub_time:
                        news_item['time'] = pub_time.text.strip().rstrip('来')
                    source_el = soup2.find('a', id='sourcename')
                    if source_el:
                        news_item['media'] = source_el.text.strip()
                except Exception:
                    pass  # 全文抓取失败不影响标题入库

                results.append(news_item)
                if len(results) >= limit:
                    break

            time.sleep(0.3)  # 礼貌间隔
            if len(results) >= limit:
                break

        except Exception as e:
            logger.warning(f"[同花顺] 第{page}页采集失败: {e}")
            continue

    logger.info(f"[同花顺] 采集 {len(results)} 条新闻")
    return results


# ═══════════════════════════════════════════════════════════════
# 5. 财联社 · 深度报道 (V21.1 新增)
# ═══════════════════════════════════════════════════════════════
def fetch_cls(limit=50):
    """
    采集财联社深度报道（JSON API，无需 Selenium）。
    通过 API 接口获取最新深度文章列表及内容摘要。

    Args:
        limit: 最大获取条数

    Returns:
        list[dict]: 统一格式新闻列表
    """
    results = []
    try:
        # 财联社电报 API (公开接口，无需登录)
        ts = int(time.time())
        url = f"https://www.cls.cn/nodeapi/updateTelegraphList?app=CailianpressWeb&os=web&sv=8.4.6&rn={limit}"
        headers = {
            **_HEADERS,
            'Referer': 'https://www.cls.cn/',
            'Origin': 'https://www.cls.cn',
        }
        r = requests.get(url, headers=headers, timeout=_TIMEOUT)
        r.raise_for_status()
        data = r.json()

        items = data.get('data', {}).get('roll_data', [])
        for item in items:
            title = (item.get('title') or '').strip()
            content = _clean_text(item.get('content') or item.get('brief', '') or '')
            # 财联社电报有些没有title，用content前80字作title
            if not title:
                title = content[:80] if content else ''
            if not title:
                continue

            ctime = item.get('ctime', 0)
            try:
                time_str = datetime.fromtimestamp(int(ctime)).strftime('%Y-%m-%d %H:%M')
            except (ValueError, TypeError, OSError):
                time_str = ''

            results.append({
                'title': title[:100],
                'content': _truncate(content),
                'source': '财联社',
                'url': f"https://www.cls.cn/detail/{item.get('id', '')}",
                'time': time_str,
                'media': '财联社',
            })
            if len(results) >= limit:
                break

        logger.info(f"[财联社] 采集 {len(results)} 条新闻")
    except Exception as e:
        logger.warning(f"[财联社] 采集失败: {e}")

    # 备用: 财联社深度频道 (头条文章)
    if len(results) < 10:
        try:
            url2 = f"https://www.cls.cn/nodeapi/articleList?app=CailianpressWeb&os=web&sv=8.4.6&page=1&rn=20&id=1000"
            r2 = requests.get(url2, headers=headers, timeout=_TIMEOUT)
            if r2.status_code == 200:
                data2 = r2.json()
                seen = {r['title'][:20] for r in results}
                for item in data2.get('data', {}).get('depth_list', []):
                    title = (item.get('title') or '').strip()
                    if not title or title[:20] in seen:
                        continue
                    seen.add(title[:20])
                    brief = _clean_text(item.get('brief', ''))
                    ctime = item.get('ctime', 0)
                    try:
                        time_str = datetime.fromtimestamp(int(ctime)).strftime('%Y-%m-%d %H:%M')
                    except (ValueError, TypeError, OSError):
                        time_str = ''
                    results.append({
                        'title': title[:100],
                        'content': _truncate(brief),
                        'source': '财联社',
                        'url': f"https://www.cls.cn/detail/{item.get('id', '')}",
                        'time': time_str,
                        'media': '财联社',
                    })
                logger.info(f"[财联社·深度] 补充到 {len(results)} 条")
        except Exception as e:
            logger.warning(f"[财联社·深度] 备用采集失败: {e}")

    return results


# ═══════════════════════════════════════════════════════════════
# 6. 东方财富 · 导读全文增强 (V21.1 新增)
# ═══════════════════════════════════════════════════════════════
def fetch_eastmoney_fulltext(article_urls, max_articles=20):
    """
    对东方财富导读新闻进行全文抓取增强。
    传入已采集的新闻列表，对 content 为空或过短的补充全文。

    Args:
        article_urls: 新闻列表(含url字段)
        max_articles: 最大全文抓取数

    Returns:
        list[dict]: 更新后的新闻列表
    """
    count = 0
    for item in article_urls:
        if count >= max_articles:
            break
        url = item.get('url', '')
        existing_content = item.get('content', '')
        # 只抓取 content 不足200字且有URL的
        if len(existing_content) >= 200 or not url or 'eastmoney.com' not in url:
            continue

        try:
            r = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, 'html.parser')
            body = soup.find('div', id='ContentBody')
            if body:
                full_text = _clean_text(body.text.strip())
                if len(full_text) > len(existing_content):
                    item['content'] = _truncate(full_text, max_len=800)
                    item['_fulltext'] = True
                    count += 1
            time.sleep(0.3)  # 礼貌间隔
        except Exception:
            continue

    if count:
        logger.info(f"[东方财富·全文] 增强 {count} 篇文章")
    return article_urls


# ═══════════════════════════════════════════════════════════════
# 聚合 & 去重
# ═══════════════════════════════════════════════════════════════
def fetch_all_sources(eastmoney_limit=50, sina_limit=50, wallstreet_limit=100,
                      ths_limit=50, cls_limit=50, enable_fulltext=True):
    """
    聚合五个源的新闻，按 title 去重。
    V21.1: 新增同花顺/财联社 + 东方财富全文增强。

    Returns:
        list[dict]: 去重后的统一格式新闻列表
    """
    all_news = []
    seen_titles = set()

    # 依次采集，单源失败不影响其他源
    for fetch_fn, limit in [
        (fetch_eastmoney, eastmoney_limit),
        (fetch_sina, sina_limit),
        (fetch_wallstreet, wallstreet_limit),
        (fetch_ths, ths_limit),
        (fetch_cls, cls_limit),
    ]:
        try:
            items = fetch_fn(limit=limit)
            for item in items:
                # 按 title 前20字去重（不同源可能有同一新闻的不同标题写法）
                key = item['title'][:20]
                if key not in seen_titles:
                    seen_titles.add(key)
                    all_news.append(item)
        except Exception as e:
            logger.warning(f"采集异常: {e}")

    # V21.1: 东方财富全文增强（对已采集的东财新闻补充全文）
    if enable_fulltext:
        eastmoney_items = [n for n in all_news if n.get('source') == '东方财富']
        if eastmoney_items:
            fetch_eastmoney_fulltext(eastmoney_items, max_articles=15)

    logger.info(f"[多源聚合] 总计 {len(all_news)} 条（去重后，5源）")
    return all_news


# ═══════════════════════════════════════════════════════════════
# 过滤：仅保留 N 小时内的新闻
# ═══════════════════════════════════════════════════════════════
def filter_recent(news_list, hours=24):
    """过滤保留最近 N 小时内的新闻"""
    cutoff = datetime.now() - timedelta(hours=hours)
    filtered = []
    for item in news_list:
        try:
            t = datetime.strptime(item['time'][:16], '%Y-%m-%d %H:%M')
            if t >= cutoff:
                filtered.append(item)
        except (ValueError, TypeError):
            # 无法解析时间的保留
            filtered.append(item)
    return filtered


# ═══════════════════════════════════════════════════════════════
# 信号提纯层（V14.3+ 新增）
# ═══════════════════════════════════════════════════════════════

# ── 智能类别标注关键词表 ──
_CATEGORY_KEYWORDS = {
    'policy': [
        '证监会', '国务院', '央行', '金管局', '工信部', '发改委', '财政部',
        '商务部', '银保监', '国资委', '外汇局', '住建部', '交通部', '科技部',
        '改革', '新规', '征求意见', '监管', '政策', '条例', '指导意见',
        '专项行动', '审批', '备案', '牌照', '试点',
    ],
    'global_market': [
        '美股', '港股', '纳斯达克', '道琼斯', '标普', '日经', '恒生',
        '欧股', '外盘', '美元', '美联储', '加息', '降息', 'Fed',
        '美债', '汇率', '离岸人民币', 'PMI', '非农', '通胀', '失业率',
    ],
    'commodity': [
        '原油', '黄金', '白银', '铜价', '期货', '大宗商品',
        '油价', '金价', 'WTI', 'COMEX', '铁矿', '焦炭',
    ],
}

_GEO_POLITICAL_KEYWORDS = [
    '关税', '贸易', '特朗普', '制裁', '俄乌', '中东', '伊朗', '北约', '台海',
]

_MARKET_LINKAGE_KEYWORDS = [
    '美股', '港股', '纳指', '道指', '标普', '外盘', '原油', '油价', '黄金', '金价',
    '期货', '美债', '汇率', '美元', '离岸人民币', '通胀', '非农', 'PMI', '股市',
    '航运', '霍尔木兹', '风险偏好', '收益率', '期指', '股指',
]

# ── 停用词（不参与共振检测的高频无意义词）──
_STOPWORDS = {
    '市场', '中国', '美国', '公司', '行业', '投资', '增长', '上涨', '下跌',
    '今日', '昨日', '今天', '昨天', '最新', '消息', '发布', '报告', '数据',
    '影响', '预计', '分析', '关注', '重点', '方面', '情况', '问题', '建议',
    '以上', '以下', '其中', '目前', '未来', '全球', '国内', '国际',
    '股票', '基金', '证券', '大幅', '显著', '持续', '快速', '进一步',
    '相关', '重要', '主要', '加快', '推动', '加强', '完善', '优化',
    '亿元', '万元', '同比', '环比', '季度', '年度', '上半年', '下半年',
    # 业绩公告模板语言（高频但无叙事价值）
    '净利润', '年净利润', '营业收入', '同比增长', '同比下降', '预亏扩大',
    '亿美元', '万美元', '美元', '港元', '欧元', '英镑',
    '公告', '决议', '召回', '披露', '异常波动', '股价',
    '涨幅居前', '跌幅居前', '涨幅', '跌幅', '大涨近', '暴涨近',
    '板块涨', '板块跌', '收盘', '开盘', '盘中', '尾盘',
    '只股飘红', '阶段新高', '创新高', '新低', '跳水', '拉升',
}

# ── 预定义高价值关键词（直接在标题中搜索，不依赖正则分词）──
_HIGH_VALUE_KEYWORDS = [
    # 政策/监管
    '创业板', '科创板', '北交所', '注册制', '证监会', '国务院',
    '央行', '降准', '降息', 'LPR', '上交所', '深交所',
    # 产业
    '机器人', '人形机器人', '人工智能', '大模型', 'AI', '算力',
    '芯片', '半导体', '光刻机', '信创', 'CPO', '光模块',
    '锂电池', '固态电池', '动力电池', '储能', '光伏', '风电',
    '新能源车', '自动驾驶', '智能驾驶', '低空经济', '无人机',
    # 大宗/贵金属
    '黄金', '原油', '铜价', '稀土', '铁矿',
    # 金融
    '券商', '银行', '保险', '地产',
    # 地缘
    '关税', '制裁', '贸易战', '俄乌', '中东', '伊朗', '台海',
    # 改革/事件
    '改革', '上市标准', '退市', 'ETF', '回购', '增持', '减持',
    '稳定币', '数字货币', '区块链',
]


def smart_categorize(news_item):
    """
    智能类别标注：根据标题和内容中的关键词判断新闻类别。
    
    Returns:
        str: 'policy' | 'global_market' | 'commodity' | 'finance_news'
    """
    text = (news_item.get('title', '') + ' ' + news_item.get('content', '')[:200]).lower()

    for kw in _CATEGORY_KEYWORDS['policy']:
        if kw.lower() in text:
            return 'policy'

    if any(kw.lower() in text for kw in _GEO_POLITICAL_KEYWORDS):
        if any(kw.lower() in text for kw in _MARKET_LINKAGE_KEYWORDS):
            return 'global_market'
        return 'finance_news'

    for kw in _CATEGORY_KEYWORDS['commodity']:
        if kw.lower() in text:
            return 'commodity'

    for kw in _CATEGORY_KEYWORDS['global_market']:
        if kw.lower() in text:
            return 'global_market'
    
    return 'finance_news'


def detect_cross_source_resonance(news_list, min_sources=2, min_hits=3):
    """
    多源共振检测：找出在 ≥min_sources 个不同源中被提及 ≥min_hits 次的关键主题。
    
    实现逻辑：
    1. 从所有新闻标题中提取 2-4 字中文关键词
    2. 统计每个关键词出现在多少个不同 source 中
    3. 筛选跨源命中且总频次达标的关键词
    
    Args:
        news_list: 新闻列表
        min_sources: 最少跨几个源
        min_hits: 最少总命中次数
    
    Returns:
        list[dict]: [{keyword, source_count, total_hits, sources, sample_titles}]
    """
    # 关键词 → {sources: set, titles: list, count: int}
    keyword_stats = defaultdict(lambda: {'sources': set(), 'titles': [], 'count': 0})
    
    for item in news_list:
        title = item.get('title', '')
        source = item.get('source', '')
        if not title:
            continue
        
        matched_keywords = set()  # 同一标题内去重
        
        # 策略1: 预定义高价值关键词直接在标题中搜索（精确匹配，不受分词影响）
        for kw in _HIGH_VALUE_KEYWORDS:
            if kw in title and kw not in matched_keywords:
                matched_keywords.add(kw)
        
        # 策略2: 正则提取 2-4 字中文词组（兜底捕获未预定义的新兴关键词）
        words = re.findall(r'[\u4e00-\u9fff]{2,4}', title)
        for word in words:
            if word not in _STOPWORDS and word not in matched_keywords:
                matched_keywords.add(word)
        
        # 注册所有匹配的关键词
        for kw in matched_keywords:
            stats = keyword_stats[kw]
            stats['sources'].add(source)
            stats['count'] += 1
            if len(stats['titles']) < 5:
                stats['titles'].append(f"[{source}] {title[:60]}")
    
    # 筛选共振关键词
    resonance_signals = []
    for keyword, stats in keyword_stats.items():
        source_count = len(stats['sources'])
        total_hits = stats['count']
        
        if source_count >= min_sources and total_hits >= min_hits:
            # 高价值关键词降低门槛（2源2次即可）
            is_high_value = keyword in _HIGH_VALUE_KEYWORDS
            if is_high_value or (source_count >= min_sources and total_hits >= min_hits):
                resonance_signals.append({
                    'keyword': keyword,
                    'source_count': source_count,
                    'total_hits': total_hits,
                    'sources': list(stats['sources']),
                    'sample_titles': stats['titles'],
                    'is_high_value': is_high_value,
                })
    
    # 按 source_count * total_hits 排序（跨源越多、频次越高 → 越重要）
    resonance_signals.sort(key=lambda x: x['source_count'] * x['total_hits'], reverse=True)
    
    return resonance_signals


def enrich_news(news_list):
    """
    信号提纯主入口：对采集到的新闻做共振检测 + 类别标注。
    
    Args:
        news_list: 原始新闻列表
    
    Returns:
        tuple: (enriched_news_list, resonance_signals)
    """
    # 1. 智能类别标注
    for item in news_list:
        if not item.get('category') or item.get('category') == 'finance_news':
            item['category'] = smart_categorize(item)
    
    # 2. 多源共振检测
    resonance_signals = detect_cross_source_resonance(news_list)
    
    # 3. 为新闻标注共振分数
    resonance_keywords = {}
    for sig in resonance_signals:
        resonance_keywords[sig['keyword']] = sig['source_count'] * sig['total_hits']
    
    for item in news_list:
        title = item.get('title', '')
        max_score = 0
        hit_keyword = ''
        for kw, score in resonance_keywords.items():
            if kw in title and score > max_score:
                max_score = score
                hit_keyword = kw
        item['_resonance_score'] = max_score
        item['_resonance_keyword'] = hit_keyword
    
    if resonance_signals:
        top3 = resonance_signals[:3]
        desc = ' | '.join(
            f"{s['keyword']}({s['source_count']}源/{s['total_hits']}次)"
            for s in top3
        )
        logger.info(f"[共振检测] 发现 {len(resonance_signals)} 个共振信号: {desc}")
    
    return news_list, resonance_signals


# ═══════════════════════════════════════════════════════════════
# 独立测试入口
# ═══════════════════════════════════════════════════════════════
if __name__ == '__main__':
    import sys

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')

    if '--test-resonance' in sys.argv:
        # 共振检测测试（优先用已有数据文件，否则实时采集）
        import os
        data_file = None
        if os.path.exists('track'):
            import glob
            files = sorted(glob.glob('track/overnight_news_*.json'))
            if files:
                data_file = files[-1]
        
        if data_file:
            print(f"使用已有数据: {data_file}")
            with open(data_file) as f:
                overnight = json.load(f)
            news_list = overnight.get('news', [])
        else:
            print("实时采集...")
            news_list = fetch_all_sources(eastmoney_limit=50, sina_limit=50, wallstreet_limit=100)
        
        print(f"\n总新闻: {len(news_list)} 条")
        
        # 信号提纯
        enriched, resonance = enrich_news(news_list)
        
        # 类别统计
        cat_count = defaultdict(int)
        for n in enriched:
            cat_count[n.get('category', '')] += 1
        print(f"\n智能类别标注结果:")
        for cat, cnt in sorted(cat_count.items(), key=lambda x: -x[1]):
            print(f"  {cat}: {cnt}")
        
        # 共振信号
        print(f"\n{'='*60}")
        print(f"多源共振信号: {len(resonance)} 个")
        print(f"{'='*60}")
        for i, sig in enumerate(resonance[:10], 1):
            print(f"\n  [{i}] 🔥 {sig['keyword']} ({sig['source_count']}源 / {sig['total_hits']}次)")
            print(f"      来源: {', '.join(sig['sources'])}")
            for t in sig['sample_titles'][:3]:
                print(f"      📰 {t}")
        
        # 高共振新闻 Top 10
        high_res = sorted(enriched, key=lambda x: x.get('_resonance_score', 0), reverse=True)[:10]
        print(f"\n{'='*60}")
        print(f"高共振新闻 Top 10:")
        print(f"{'='*60}")
        for i, n in enumerate(high_res, 1):
            if n.get('_resonance_score', 0) > 0:
                print(f"  [{i}] [{n['source']}][{n.get('category','')}] {n['title'][:60]}")
                print(f"       共振词: {n.get('_resonance_keyword','')} | 分数: {n.get('_resonance_score',0)}")

    elif '--test' in sys.argv:
        print("=" * 60)
        print("YOGA 多源新闻采集测试")
        print("=" * 60)

        news = fetch_all_sources(eastmoney_limit=10, sina_limit=10, wallstreet_limit=10)
        print(f"\n总计采集 {len(news)} 条新闻（去重后）\n")

        # 按来源统计
        source_count = {}
        for n in news:
            source_count[n['source']] = source_count.get(n['source'], 0) + 1
        print("各源数量:")
        for src, cnt in source_count.items():
            print(f"  {src}: {cnt} 条")

        # 展示前5条
        print(f"\n前5条新闻:")
        for i, n in enumerate(news[:5]):
            print(f"\n  [{i+1}] [{n['source']}] {n['title']}")
            print(f"      时间: {n['time']}")
            print(f"      摘要: {n['content'][:100]}...")

        # 过滤24h内
        recent = filter_recent(news, hours=24)
        print(f"\n24小时内新闻: {len(recent)} 条")

        # 信号提纯
        enriched, resonance = enrich_news(news)
        print(f"\n共振信号: {len(resonance)} 个")
        for sig in resonance[:5]:
            print(f"  🔥 {sig['keyword']} ({sig['source_count']}源/{sig['total_hits']}次)")

    else:
        # 正式模式：返回完整采集结果
        news = fetch_all_sources()
        print(json.dumps(news, ensure_ascii=False, indent=2))
