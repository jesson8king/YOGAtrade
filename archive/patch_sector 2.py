#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_sector.py  —  将板块强度数据接入 PreMarketEngine 盘前推送
执行后修改 jaeger_sentinel_v82.py，在盘前推送里加入昨日板块强弱结论。
同时在 yoga VPS 上添加 cron 任务（每天17:10自动跑板块分析）。
"""

import os, sys, re, shutil, subprocess, datetime

BASE   = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TARGET = os.path.join(BASE, 'jaeger_sentinel_v82.py')
SECTOR = os.path.join(BASE, 'jaeger_sector.py')
BAK    = TARGET + '.bak_before_sector'

# ── 备份 ──────────────────────────────────────────────────────
shutil.copy2(TARGET, BAK)
print(f"[OK] 备份 → {BAK}")

src = open(TARGET, 'r', encoding='utf-8').read()

# ════════════════════════════════════════════════════════════
# P1: 在文件顶部 import 块末尾插入 sector 导入
# ════════════════════════════════════════════════════════════
P1_ANCHOR = "from jaeger_sentinel_v82 import init_v82_engines, RegimeFilter"
P1_INSERT = """
# ── V8.3 板块强度模块 ─────────────────────────────────────────
try:
    from jaeger_sector import load_sector_strength
    _SECTOR_LOADED = True
except ImportError:
    _SECTOR_LOADED = False
    def load_sector_strength():
        return {}"""

if '_SECTOR_LOADED' in src:
    print("[SKIP] P1: sector import 已存在")
elif P1_ANCHOR not in src:
    print(f"[WARN] P1: 找不到锚点，跳过")
else:
    src = src.replace(P1_ANCHOR, P1_ANCHOR + P1_INSERT, 1)
    print("[OK] P1: sector import 已插入")

# ════════════════════════════════════════════════════════════
# P2: 在 PreMarketEngine.run() 推送内容里，加入板块强度段落
#     锚点：找推送消息组装的结尾（通常是 push_fn 或 lines.append 的末尾附近）
#     策略：在 run() 方法内，找到 push_fn( 调用前插入板块数据段
# ════════════════════════════════════════════════════════════
# 找到 PreMarketEngine.run 里组装推送内容的位置
# 在调用 push_fn 之前插入板块摘要段落

P2_ANCHOR = "        # ── 推送 ──"
P2_INSERT = """        # ── V8.3 板块强度附加段 ──────────────────────────────
        if _SECTOR_LOADED:
            sector_data = load_sector_strength()
            if sector_data:
                sector_lines = ["", "📊 昨日板块强弱"]
                for pos in positions + watch_list:
                    code = pos.get('code', '') if isinstance(pos, dict) else str(pos)
                    s = sector_data.get(code)
                    if not s:
                        continue
                    tag  = s.get('relative_strength', '中性')
                    icon = {'强势': '🟢', '中性': '⚪', '弱势': '🔴'}.get(tag, '⚪')
                    diff = s.get('vs_industry', 0)
                    sector_lines.append(
                        f"{icon} {s.get('name', code)} {s.get('industry','')} "
                        f"超额{'+'if diff>=0 else ''}{diff:.1f}% → {tag}"
                    )
                if len(sector_lines) > 2:
                    lines.extend(sector_lines)
"""

if '# ── V8.3 板块强度附加段' in src:
    print("[SKIP] P2: 板块强度段落已存在")
elif P2_ANCHOR not in src:
    # 备用锚点：直接找 push_fn( 在 PreMarketEngine 区域的第一次调用
    alt_anchor = "        self._push_fn("
    if alt_anchor in src:
        # 只替换第一个出现位置（PreMarketEngine.run 里的那个）
        src = src.replace(alt_anchor, P2_INSERT + alt_anchor, 1)
        print("[OK] P2: 板块强度段落已插入（备用锚点）")
    else:
        print("[WARN] P2: 找不到锚点，请手动插入板块摘要段落")
else:
    src = src.replace(P2_ANCHOR, P2_INSERT + P2_ANCHOR, 1)
    print("[OK] P2: 板块强度段落已插入")

# ── 写回文件 ──────────────────────────────────────────────────
open(TARGET, 'w', encoding='utf-8').write(src)
print(f"\n✅ jaeger_sentinel_v82.py 已更新")

# ════════════════════════════════════════════════════════════
# 添加 cron 任务：每天17:10 自动跑板块分析
# ════════════════════════════════════════════════════════════
CRON_CMD = f"10 17 * * 1-5 cd {BASE} && /root/jaeger_env/bin/python jaeger_sector.py >> {BASE}/sector.log 2>&1"

try:
    existing = subprocess.check_output(['crontab', '-l'], stderr=subprocess.DEVNULL).decode()
except subprocess.CalledProcessError:
    existing = ""

if 'jaeger_sector' in existing:
    print("[SKIP] cron: jaeger_sector 任务已存在")
else:
    new_cron = existing.rstrip() + "\n" + CRON_CMD + "\n"
    proc = subprocess.run(['crontab', '-'], input=new_cron.encode(), capture_output=True)
    if proc.returncode == 0:
        print(f"[OK] cron: 已添加每天17:10自动板块分析")
    else:
        print(f"[WARN] cron 添加失败: {proc.stderr.decode()}")
        print(f"  请手动添加：{CRON_CMD}")

# ── 验证语法 ──────────────────────────────────────────────────
print("\n验证语法...")
r = subprocess.run(
    ['/root/jaeger_env/bin/python', '-c',
     f'import sys; sys.path.insert(0,"{BASE}"); import jaeger_sentinel_v82; print("syntax OK")'],
    capture_output=True, text=True, cwd=BASE
)
if 'syntax OK' in r.stdout:
    print("✅ 语法验证通过")
else:
    print(f"❌ 语法错误:\n{r.stderr}")
    print("正在回滚...")
    shutil.copy2(BAK, TARGET)
    print("已回滚到备份版本")
    sys.exit(1)

print("""
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
部署完成。后续步骤：

1. 今天可以手动测试一次板块分析（需要有持仓股）：
   ssh yoga "cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && /root/jaeger_env/bin/python jaeger_sector.py"

2. 之后每天17:10 cron 自动运行，结果写入：
   /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/sector_strength.json
   /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/sector.log

3. 明天09:24 盘前推送会自动带上昨日板块强弱结论
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
""")
