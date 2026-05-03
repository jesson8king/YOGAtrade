#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔑 jaeger_keyword_optimizer.py — 关键词优化中间件 V1.0
YOGA V14.0 新增模块（借鉴 BettaFish KeywordOptimizer）
============================================================

## 核心功能
将股票名称/话题扩展为社媒真实用语关键词，提升新闻搜索召回率。
例如：「宁德时代」→ ["宁王", "CATL", "电池茅", "锂电龙头", "宁德时代"]

## 3 级降级
  Level 1: LLM 扩展（call_ai_chain_fast）
  Level 2: 规则拆解（去后缀 + 行业词 + 简称）
  Level 3: 原始名称直接返回

## 与现有系统的集成点
  NewsRadar → _fetch_news_batch 前扩展搜索词
  隔夜新闻  → ai_summarize_news 的 prompt 注入
  Brain     → 交叉验证时的定向新闻搜索
"""

import re
import json
from jaeger_core import call_ai_chain_fast, log

MODULE = 'KeywordOpt'

# ══════════════════════════════════════════════
# 规则化简称生成（Level 2 降级用）
# ══════════════════════════════════════════════

# 常见公司后缀，去掉后得到简称
_COMPANY_SUFFIXES = [
    '股份有限公司', '有限公司', '集团股份', '集团',
    '科技', '电子', '新材料', '新能源', '医药', '生物',
    '控股', '实业', '产业', '发展', '投资', '国际',
]

# 知名股票的手动映射（高频使用）
_KNOWN_ALIASES = {
    '宁德时代': ['宁王', 'CATL', '电池茅', '锂电龙头'],
    '贵州茅台': ['茅台', '茅子', '酱香科技', '白酒茅'],
    '比亚迪':   ['迪王', 'BYD', '比亚迪汽车', '新能源车龙头'],
    '中国平安': ['平安', '平安集团', '保险茅'],
    '招商银行': ['招行', '招商', '银行茅'],
    '隆基绿能': ['隆基', '隆基股份', '光伏茅'],
    '药明康德': ['药明', 'CXO龙头'],
    '东方财富': ['东财', '券商茅'],
    '中信证券': ['中信', '券商龙头'],
    '紫金矿业': ['紫金', '黄金股龙头'],
    '中远海控': ['海控', '航运龙头'],
    '中芯国际': ['中芯', '芯片龙头', 'SMIC'],
    '北方华创': ['华创', '半导体设备龙头'],
    '三一重工': ['三一', '工程机械龙头'],
    '阳光电源': ['阳光', '逆变器龙头'],
    '万华化学': ['万华', '化工茅'],
    '迈瑞医疗': ['迈瑞', '医疗器械茅'],
    '海天味业': ['海天', '酱油茅'],
    '恒瑞医药': ['恒瑞', '创新药龙头'],
    '长江电力': ['长电', '水电茅'],
}


def _rule_based_expand(stock_name: str, sector: str = '') -> list:
    """Level 2: 规则化关键词扩展"""
    keywords = [stock_name]

    # 1. 查已知别名表
    if stock_name in _KNOWN_ALIASES:
        keywords.extend(_KNOWN_ALIASES[stock_name])
        return keywords[:8]

    # 2. 去后缀提取简称
    short = stock_name
    for suffix in _COMPANY_SUFFIXES:
        if short.endswith(suffix):
            short = short[:-len(suffix)]
            break
    if short and short != stock_name and len(short) >= 2:
        keywords.append(short)

    # 3. 取前2字作为简称（如果>=4字）
    if len(stock_name) >= 4:
        prefix2 = stock_name[:2]
        if prefix2 not in keywords:
            keywords.append(prefix2)

    # 4. 加行业词
    if sector and sector not in keywords:
        keywords.append(sector)
        # 股票名+行业 的组合
        keywords.append(f'{stock_name}{sector}')

    return keywords[:8]


# ══════════════════════════════════════════════
# LLM 关键词扩展（Level 1）
# ══════════════════════════════════════════════

_KW_SYSTEM_PROMPT = """你是A股财经搜索专家。把股票名称扩展为散户/财经博主在新闻、雪球、东方财富、微博上常用的搜索词。

要求：
1. 包含官方名称、简称、别名、绰号
2. 贴近散户用语（如「茅台」而非「贵州茅台酒股份有限公司」）
3. 5-8个关键词，不要太多
4. 严格 JSON 格式输出

示例输入: 宁德时代, 电池
示例输出: {"keywords": ["宁德时代", "宁王", "CATL", "电池茅", "锂电龙头"]}"""


def optimize_stock_keywords(stock_name: str, sector: str = '',
                            catalyst: str = '') -> list:
    """
    LLM 关键词扩展 — 3 级降级

    Args:
        stock_name: 股票名称
        sector: 所属板块（可选）
        catalyst: 当前催化剂/事件（可选）

    Returns:
        扩展后的关键词列表（5-8个），永不返回空列表
    """
    # === Level 1: LLM 扩展 ===
    try:
        context = stock_name
        if sector:
            context += f', {sector}'
        if catalyst:
            context += f', 近期事件: {catalyst}'

        prompt = f"{_KW_SYSTEM_PROMPT}\n\n输入: {context}\n输出:"
        raw = call_ai_chain_fast(prompt, timeout=30, module=MODULE)

        if raw:
            # 提取 JSON
            m = re.search(r'\{.*?\}', raw, re.DOTALL)
            if m:
                data = json.loads(m.group())
                kw_list = data.get('keywords', [])
                if kw_list and len(kw_list) >= 2:
                    # 确保原始名称在列表中
                    if stock_name not in kw_list:
                        kw_list.insert(0, stock_name)
                    # 清洗
                    clean = [k.strip() for k in kw_list
                             if isinstance(k, str) and 1 <= len(k.strip()) <= 20]
                    if clean:
                        log(f"🔑 关键词扩展[LLM]: {stock_name} → {clean[:8]}",
                            module=MODULE)
                        return clean[:8]
    except Exception as e:
        log(f"⚠️ LLM关键词扩展失败: {stock_name} | {e}", module=MODULE)

    # === Level 2: 规则拆解 ===
    rule_kw = _rule_based_expand(stock_name, sector)
    log(f"🔑 关键词扩展[规则]: {stock_name} → {rule_kw}", module=MODULE)
    return rule_kw


def optimize_news_query(topic: str) -> list:
    """
    话题关键词扩展（用于隔夜新闻、晨间搜索）

    Args:
        topic: 新闻话题/事件描述

    Returns:
        扩展后的搜索关键词列表
    """
    try:
        prompt = f"""把以下新闻话题拆解为3-6个搜索关键词，适合在财经新闻网站搜索。
话题: {topic}
输出 JSON: {{"keywords": ["关键词1", "关键词2", ...]}}"""

        raw = call_ai_chain_fast(prompt, timeout=30, module=MODULE)
        if raw:
            m = re.search(r'\{.*?\}', raw, re.DOTALL)
            if m:
                data = json.loads(m.group())
                kw = data.get('keywords', [])
                if kw:
                    return [k.strip() for k in kw if k.strip()][:6]
    except Exception as e:
        log(f"⚠️ 话题关键词扩展失败: {topic[:20]} | {e}", module=MODULE)

    # Level 2: 简单分词
    tokens = re.split(r'[，。！？、\s]+', topic)
    return [t for t in tokens if len(t) >= 2][:6] or [topic]


# ══════════════════════════════════════════════
# 搜索辅助（供 Brain 交叉验证使用）
# ══════════════════════════════════════════════

def search_latest_news(keywords: list, limit: int = 5) -> list:
    """
    用关键词从新浪财经搜索最新新闻（复用现有 fetch 逻辑）

    Returns:
        [{title: str, content: str, pub_time: str}, ...]
    """
    import requests
    results = []

    for kw in keywords[:3]:  # 最多用前3个关键词搜索
        try:
            # 新浪财经搜索 API
            url = 'https://search.sina.com.cn/news'
            params = {
                'q': kw,
                'c': 'news',
                'sort': 'time',
                'range': 'all',
                'num': limit,
            }
            resp = requests.get(url, params=params, timeout=10,
                                headers={'User-Agent': 'Mozilla/5.0'})
            if resp.status_code == 200:
                # 从 HTML 中提取标题
                titles = re.findall(r'<h2><a[^>]*>(.*?)</a></h2>', resp.text)
                for t in titles[:limit]:
                    clean_title = re.sub(r'<[^>]+>', '', t).strip()
                    if clean_title and clean_title not in [r.get('title') for r in results]:
                        results.append({
                            'title': clean_title,
                            'content': '',
                            'pub_time': '',
                            'source': 'sina_search',
                            'keyword': kw,
                        })
        except Exception:
            continue

    # 去重
    seen = set()
    unique = []
    for r in results:
        if r['title'] not in seen:
            seen.add(r['title'])
            unique.append(r)

    return unique[:limit]


if __name__ == '__main__':
    # 测试
    print("=== 股票关键词扩展测试 ===")
    for name in ['宁德时代', '通威股份', '中微公司', '赛力斯']:
        kw = optimize_stock_keywords(name)
        print(f"  {name} → {kw}")

    print("\n=== 话题关键词扩展测试 ===")
    for topic in ['美伊停火原油暴跌', '央行降准降息', 'AI算力需求爆发']:
        kw = optimize_news_query(topic)
        print(f"  {topic} → {kw}")
