#!/usr/bin/env python3
"""检查 VPS 上可用的外围数据源，评估联动机制可行性"""
import akshare as ak
import json, glob, os

print("=" * 50)
print("🔍 联动机制数据源可行性检查")
print("=" * 50)

# === 1. 美股三大指数 ===
print("\n=== 1. 美股三大指数 (新浪) ===")
for sym, name in [('.DJI','道琼斯'), ('.IXIC','纳斯达克'), ('.INX','标普500')]:
    try:
        df = ak.index_us_stock_sina(symbol=sym)
        df = df.sort_values('date')
        last, prev = df.iloc[-1], df.iloc[-2]
        chg = (float(last['close']) - float(prev['close'])) / float(prev['close']) * 100
        print(f"  ✅ {name}: {last['close']} ({chg:+.2f}%) [{last['date']}]")
    except Exception as e:
        print(f"  ❌ {name}: {e}")

# === 2. 大宗商品 ===
print("\n=== 2. 大宗商品现货 (东财) ===")
try:
    df = ak.spot_goods_em()
    if df is not None and not df.empty:
        cols = list(df.columns)
        print(f"  品种数: {len(df)}, 列: {cols[:6]}")
        for kw in ['黄金','原油','白银','铜','天然气']:
            hits = df[df[cols[0]].str.contains(kw, na=False)]
            if not hits.empty:
                row = hits.iloc[0]
                print(f"  ✅ {kw}: {row.to_dict()}")
            else:
                print(f"  ❌ {kw}: 未找到")
    else:
        print("  ❌ 返回空")
except Exception as e:
    print(f"  ❌ spot_goods_em 失败: {e}")

# === 3. relay 接口 ===
print("\n=== 3. relay 已有接口 ===")
try:
    import urllib.request
    req = urllib.request.Request('http://127.0.0.1:5088/',
                                headers={'X-Auth-Token':'jaeger_2026_zygz'})
    resp = urllib.request.urlopen(req, timeout=3)
    print(f"  relay状态: {resp.status}")
    body = resp.read().decode()[:300]
    print(f"  {body}")
except Exception as e:
    print(f"  relay: {e}")

# === 4. 板块成分股 (relay) ===
print("\n=== 4. A股板块成分股检查 ===")
try:
    df2 = ak.stock_board_industry_cons_em(symbol="贵金属")
    if df2 is not None and not df2.empty:
        print(f"  ✅ 贵金属板块: {len(df2)}只成分股")
        print(f"  列: {list(df2.columns)[:8]}")
        print(f"  前5: {df2.head(5)[['代码','名称']].to_string()}")
    else:
        print("  ❌ 返回空")
except Exception as e:
    print(f"  ❌ 板块成分股: {e}")

# === 5. 新闻数据 ===
print("\n=== 5. 已有新闻数据 ===")
try:
    files = sorted(glob.glob('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/news_brief_*.json'))[-2:]
    for nf in files:
        with open(nf) as f:
            data = json.load(f)
        items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
        print(f"  {os.path.basename(nf)}: {len(items)} 条")
        for item in items[:3]:
            t = item.get('title', '')[:40]
            i = item.get('intensity', '?')
            print(f"    [{i}] {t}")
except Exception as e:
    print(f"  新闻: {e}")

# === 6. 汇率/美元 ===
print("\n=== 6. 汇率数据 ===")
try:
    df3 = ak.currency_boc_sina(symbol="美元", start_date="20260320", end_date="20260328")
    if df3 is not None and not df3.empty:
        print(f"  ✅ 美元汇率: {len(df3)}行")
        print(f"  {df3.tail(2).to_string()}")
    else:
        print("  ❌ 返回空")
except Exception as e:
    print(f"  ❌ 汇率: {e}")

print("\n" + "=" * 50)
print("✅ 数据源检查完毕")
