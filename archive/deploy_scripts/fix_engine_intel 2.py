#!/usr/bin/env python3
"""修复 yoga_engine_intel.py — 添加KPL命令"""
import os

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_engine_intel.py"

with open(fp, "r") as f:
    content = f.read()

# 删掉TODO注释
content = content.replace(
    "\n# TODO: 手动添加KPL命令到 yoga_engine_intel.py 的命令分发区域\n", "\n"
)

# 在cmds字典中添加KPL条目
old = "        'nextday-confirm': run_nextday_confirm,\n    }"
new = """        'nextday-confirm': run_nextday_confirm,
        'kpl-auction-warmup': run_kpl_auction_warmup,
        'kpl-auction-snapshot': run_kpl_auction_snapshot,
        'kpl-collector-start': run_kpl_collector_start,
        'kpl-collector-stop': run_kpl_collector_stop,
    }"""

if old in content:
    content = content.replace(old, new)
    print("  ✅ cmds字典已更新")
else:
    print("  ⚠️ 未找到cmds字典结尾")

# 添加函数定义到文件末尾
kpl_funcs = '''

# ══════════════════════════════════════════════
# V15.0: KPL Commands
# ══════════════════════════════════════════════

def run_kpl_auction_warmup():
    """KPL竞价预热：检查接口健康"""
    from kaipanla_client import get_client
    kpl = get_client()
    hc = kpl.health_check()
    ok = "OK" if hc["ok"] else "FAIL"
    print(f"KPL warmup: {ok}")
    for d in hc["details"]:
        s = "OK" if d["ok"] else "FAIL"
        print(f"  [{s}] {d['name']}: {d.get('ms','?')}ms")

def run_kpl_auction_snapshot():
    """KPL竞价快照"""
    from kaipanla_collector import collect_auction_snapshot
    collect_auction_snapshot()

def run_kpl_collector_start():
    """启动KPL采集守护（后台）"""
    import subprocess, sys
    subprocess.Popen(
        [sys.executable, "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/kaipanla_collector.py"],
        stdout=open("/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/logs/kpl_collector.log", "a"),
        stderr=subprocess.STDOUT,
        start_new_session=True
    )
    print("KPL collector started in background")

def run_kpl_collector_stop():
    """KPL日终汇总"""
    from kaipanla_collector import collect_daily_summary
    collect_daily_summary()
    print("KPL daily summary done")
'''

if "run_kpl_auction_warmup" not in content:
    content = content.rstrip() + kpl_funcs
    print("  ✅ KPL函数已添加")
else:
    print("  ⏭ KPL函数已存在")

with open(fp, "w") as f:
    f.write(content)

print("  ✅ yoga_engine_intel.py 修复完成")
