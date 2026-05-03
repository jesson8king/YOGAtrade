#!/usr/bin/env python3
"""
P0-2: 概念板块缓存与叙事映射增强
- 拉取 Tushare 879 个概念板块 + 成分股
- 写入 concept_cache.json
- 被 narrative_tracker / news_predictor 调用
"""
import json, os, time, sys

BASE = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
CACHE_FILE = os.path.join(BASE, 'concept_cache.json')

def build_concept_cache():
    """构建概念板块缓存"""
    import tushare as ts
    from jaeger_core import get_config
    ts.set_token(get_config('tushare_token', ''))
    pro = ts.pro_api()

    # 1. 拉取概念板块列表
    df = pro.concept()
    if df is None or df.empty:
        print("[concept] \u2757 concept() \u8fd4\u56de\u7a7a")
        return False

    concepts = {}
    print(f"[concept] 📦 {len(df)} \u4e2a\u6982\u5ff5\u677f\u5757")

    # 2. 逐板块拉取成分股（限制速率）
    total = len(df)
    fetched = 0
    for idx, row in df.iterrows():
        cid = row['code']
        cname = row['name']
        try:
            time.sleep(0.15)  # 500次/分钟限制
            detail = pro.concept_detail(id=cid, fields='ts_code,name')
            stocks = []
            if detail is not None and not detail.empty:
                stocks = [
                    {'ts_code': r['ts_code'], 'name': r['name']}
                    for _, r in detail.iterrows()
                ]
            concepts[cname] = {
                'id': cid,
                'stocks': stocks,
                'count': len(stocks),
            }
            fetched += 1
            if fetched % 50 == 0:
                print(f"  [{fetched}/{total}] {cname}: {len(stocks)}\u53ea")
        except Exception as e:
            err = str(e)
            if '\u6bcf\u5206\u949f' in err or 'freq' in err.lower():
                print(f"  [{fetched}/{total}] \u9650\u901f\uff0c\u4f11\u606f5\u79d2...")
                time.sleep(5)
                try:
                    detail = pro.concept_detail(id=cid, fields='ts_code,name')
                    stocks = []
                    if detail is not None and not detail.empty:
                        stocks = [{'ts_code': r['ts_code'], 'name': r['name']} for _, r in detail.iterrows()]
                    concepts[cname] = {'id': cid, 'stocks': stocks, 'count': len(stocks)}
                    fetched += 1
                except:
                    concepts[cname] = {'id': cid, 'stocks': [], 'count': 0}
                    fetched += 1
            else:
                concepts[cname] = {'id': cid, 'stocks': [], 'count': 0}
                fetched += 1

    # 3. 构建反向索引: ts_code -> [概念名]
    stock_to_concepts = {}
    for cname, cdata in concepts.items():
        for s in cdata['stocks']:
            code = s['ts_code']
            if code not in stock_to_concepts:
                stock_to_concepts[code] = []
            stock_to_concepts[code].append(cname)

    # 4. 写入缓存
    cache = {
        'update_date': time.strftime('%Y-%m-%d %H:%M'),
        'concept_count': len(concepts),
        'concepts': concepts,
        'stock_to_concepts': stock_to_concepts,
    }
    with open(CACHE_FILE, 'w') as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)

    total_stocks = sum(c['count'] for c in concepts.values())
    unique_stocks = len(stock_to_concepts)
    print(f"[concept] \u2705 \u7f13\u5b58\u5b8c\u6210: {len(concepts)}\u677f\u5757, {total_stocks}\u6210\u5206\u80a1(\u53bb\u91cd{unique_stocks}), \u5199\u5165 {CACHE_FILE}")
    return True


def load_concept_cache():
    """加载概念缓存 (供其他模块调用)"""
    if not os.path.exists(CACHE_FILE):
        return None
    with open(CACHE_FILE) as f:
        return json.load(f)


def find_concepts_for_stock(ts_code: str) -> list:
    """查询个股所属概念板块"""
    cache = load_concept_cache()
    if not cache:
        return []
    return cache.get('stock_to_concepts', {}).get(ts_code, [])


def find_stocks_in_concept(concept_name: str) -> list:
    """查询概念板块成分股"""
    cache = load_concept_cache()
    if not cache:
        return []
    cdata = cache.get('concepts', {}).get(concept_name)
    if not cdata:
        # 模糊匹配
        for k, v in cache.get('concepts', {}).items():
            if concept_name in k or k in concept_name:
                return [s['ts_code'] for s in v.get('stocks', [])]
        return []
    return [s['ts_code'] for s in cdata.get('stocks', [])]


def match_narrative_to_concepts(keywords: list) -> list:
    """
    叙事关键词 -> 匹配的概念板块
    用于 news_predictor 和 narrative_tracker 的板块映射
    返回: [{'concept': '芯片国产化', 'match_keyword': '芯片', 'stock_count': 45}, ...]
    """
    cache = load_concept_cache()
    if not cache:
        return []
    matches = []
    for kw in keywords:
        for cname in cache.get('concepts', {}).keys():
            if kw in cname or cname in kw:
                matches.append({
                    'concept': cname,
                    'match_keyword': kw,
                    'stock_count': cache['concepts'][cname].get('count', 0),
                })
    # 去重并按成分股数排序
    seen = set()
    unique = []
    for m in matches:
        if m['concept'] not in seen:
            seen.add(m['concept'])
            unique.append(m)
    return sorted(unique, key=lambda x: x['stock_count'], reverse=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'query':
        # 查询模式: python3 jaeger_concept_cache.py query 芯片
        kw = sys.argv[2] if len(sys.argv) > 2 else ''
        if kw:
            matches = match_narrative_to_concepts([kw])
            for m in matches:
                print(f"  {m['concept']} ({m['stock_count']}\u53ea) \u2190 \u5173\u952e\u8bcd\u300c{m['match_keyword']}\u300d")
            if not matches:
                print(f"  \u65e0\u5339\u914d: {kw}")
    else:
        # 构建模式
        build_concept_cache()
