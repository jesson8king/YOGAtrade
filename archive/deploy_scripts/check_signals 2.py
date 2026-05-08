#!/usr/bin/env python3
import json, os, glob

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
sig_files = sorted(glob.glob(os.path.join(BASE, "track/signals_*.json")))
print(f"信号文件数: {len(sig_files)}")

for sf in sig_files[-3:]:
    with open(sf) as f:
        d = json.load(f)
    name = os.path.basename(sf)
    if isinstance(d, list):
        print(f"\n{name}: list[{len(d)}]")
        if d:
            print(f"  keys: {list(d[0].keys())}")
            print(f"  sample: code={d[0].get('code','?')} name={d[0].get('name','?')} price={d[0].get('price', d[0].get('close','?'))} source={d[0].get('source', d[0].get('strategy','?'))}")
    elif isinstance(d, dict):
        print(f"\n{name}: dict[{len(d)}]")
        for k, v in list(d.items())[:1]:
            print(f"  {k}: {str(v)[:200]}")
