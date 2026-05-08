#!/usr/bin/env python3
"""检查行业字段粒度"""
import pandas as pd
import json, glob, os

os.chdir('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
df = pd.read_csv('basic_cache.csv', dtype=str)

print(f"总股票: {len(df)}")
ind_col = 'industry'
print(f"行业分类数: {df[ind_col].nunique()}")

# 有色金属相关
mask = df[ind_col].fillna('').str.contains('金属|黄金|铜|铝|锂|有色|稀土|钴|镍')
hm = df[mask]
print(f"\n=== 有色相关 ===")
for i in sorted(hm[ind_col].unique()):
    print(f"  {i}: {len(hm[hm[ind_col]==i])}只")

# 机器人
mask2 = df[ind_col].fillna('').str.contains('机器|机械|自动|减速|电机|传感')
rb = df[mask2]
print(f"\n=== 机器人相关 ===")
for i in sorted(rb[ind_col].unique()):
    print(f"  {i}: {len(rb[rb[ind_col]==i])}只")

# sector_rotation 的粒度
print(f"\n=== sector_rotation 粒度 ===")
files = sorted(glob.glob('track/sector_rotation_*.json'))
if files:
    with open(files[-1]) as f:
        sd = json.load(f)
    items = sd if isinstance(sd, list) else sd.get('sectors', sd.get('items', []))
    print(f"板块数量: {len(items)}")
    for item in items[:10]:
        name = item.get('name', item.get('板块名称', ''))
        chg = item.get('change_pct', item.get('涨跌幅', 0))
        print(f"  {name}: {chg}%")

# 全部 industry 分类
print(f"\n=== 所有行业 (≥5只) ===")
counts = df[ind_col].value_counts()
for i, cnt in counts.items():
    if cnt >= 5:
        print(f"  {i}: {cnt}")
