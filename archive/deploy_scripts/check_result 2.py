#!/usr/bin/env python3
"""验证隔夜新闻采集结果"""
import json
with open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/overnight_news_20260408.json') as f:
    d = json.load(f)

print(f"总条数: {d.get('total', 0)}")
print(f"来源分布: {d.get('by_source', {})}")
gs = d.get("global_summary") or "空"
print(f"外盘摘要: {gs[:150]}")
ai = d.get("ai_summary") or "空"
print(f"AI摘要: {ai[:150]}")

print()
cats = {}
for n in d.get('news', []):
    c = n.get('category', '?')
    cats[c] = cats.get(c, 0) + 1
print(f"分类统计: {cats}")

print()
for c in ['global_market', 'commodity', 'finance_news', 'policy', 'announcement', 'market_move']:
    items = [n for n in d.get('news', []) if n.get('category') == c]
    if items:
        print(f"--- {c} ({len(items)}条) ---")
        for n in items[:5]:
            src = n.get('source', '')
            title = n.get('title', '')[:65]
            weight = n.get('weight', '')
            w_str = f" [{weight}]" if weight else ""
            print(f"  [{src}]{w_str} {title}")
        print()
