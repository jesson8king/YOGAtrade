#!/usr/bin/env python3
"""
patch_sentinel_alerts.py
═══════════════════════════════════════════════════════════════
一键将增强告警模块注入 jaeger_sentinel.py
运行方式：python3 patch_sentinel_alerts.py

操作内容：
  1. 在文件头部 import 区后面插入增强模块导入
  2. 在 SentinelEngine.__init__ 里初始化 AlertHistoryCache
  3. 在主循环 update cache 的位置调用 hist.update()
  4. 在持仓和关注股的处理块里调用 check_enhanced_alerts()
  5. 将增强告警结果合并进现有推送逻辑
═══════════════════════════════════════════════════════════════
"""

import re, shutil, sys, os

TARGET = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py'
BACKUP = TARGET + '.bak_before_alerts'

# ──────────────────────────────────────────────────
# 补丁内容块
# ──────────────────────────────────────────────────

# 1. import 块（插入在 "import signal" 之后）
IMPORT_PATCH = '''
# ── 增强告警模块 ──────────────────────────────────
try:
    from jaeger_sentinel_alerts import (
        AlertHistoryCache, check_enhanced_alerts,
        format_enhanced_alert, is_priority_enough_to_push_now,
    )
    _ENHANCED_ALERTS_LOADED = True
except ImportError:
    _ENHANCED_ALERTS_LOADED = False
    class AlertHistoryCache:
        def update(self, *a, **k): pass
        def in_cooldown(self, *a, **k): return False
        def set_cooldown(self, *a, **k): pass
    def check_enhanced_alerts(*a, **k): return []
    def format_enhanced_alert(*a, **k): return ''
    def is_priority_enough_to_push_now(l): return False
'''

# 2. __init__ 里初始化 hist（插到 self.push_count = 0 下面）
INIT_PATCH = '''
        # ── 增强告警历史缓存 ────────────────────────────
        self.alert_hist = AlertHistoryCache()
'''

# 3. 主循环：在 self._update_cache(tc, snap, ff) 之后更新 hist
HIST_UPDATE_PATCH = '''
                # ── 增强告警缓存更新 ────────────────────────
                self.alert_hist.update(c, snap, ff)
'''

# 4. 持仓股增强告警调用（插入到 pa = self._check_price_alerts 之前）
POS_ENHANCED_PATCH = '''
                    # ── 增强告警检查（持仓）─────────────────────
                    enhanced_alerts = check_enhanced_alerts(
                        c, tc, snap, ff, pos, self.alert_hist
                    )
                    for ea in enhanced_alerts:
                        ea_level = ea[3]
                        ea_msg = format_enhanced_alert(ea, pos.get('name', c), tc, snap)
                        ea_title = f"{'🚨' if ea_level=='URGENT' else '⚡'}{pos.get('name',c)} {ea[1]}"
                        if is_priority_enough_to_push_now(ea_level):
                            try:
                                urgent_push_wechat(ea_title, ea_msg)
                            except Exception:
                                push_wechat(ea_title, ea_msg)
                            self.push_count += 1
                        else:
                            self.summary_queue.append({
                                'time': datetime.datetime.now().strftime('%H:%M'),
                                'name': pos.get('name', c),
                                'alert': f"{ea[1]}: {ea[2]}"
                            })
'''

# 5. 关注股增强告警调用（插入到 fa = self._check_fund_alerts 之前）
WATCH_ENHANCED_PATCH = '''
                    # ── 增强告警检查（关注股）────────────────────
                    w_name = code_watch[c].get('name', c)
                    enhanced_alerts_w = check_enhanced_alerts(
                        c, tc, snap, ff, None, self.alert_hist
                    )
                    for ea in enhanced_alerts_w:
                        ea_level = ea[3]
                        if is_priority_enough_to_push_now(ea_level):
                            ea_msg = format_enhanced_alert(ea, w_name, tc, snap)
                            ea_title = f"👁️{w_name} {ea[1]}"
                            try:
                                urgent_push_wechat(ea_title, ea_msg)
                            except Exception:
                                push_wechat(ea_title, ea_msg)
                            self.push_count += 1
'''

# ──────────────────────────────────────────────────
# 执行补丁
# ──────────────────────────────────────────────────

def apply():
    if not os.path.exists(TARGET):
        print(f"[ERROR] 找不到 {TARGET}")
        sys.exit(1)

    # 备份
    shutil.copy2(TARGET, BACKUP)
    print(f"[OK] 已备份到 {BACKUP}")

    with open(TARGET, 'r', encoding='utf-8') as f:
        src = f.read()

    original = src  # 留底用于验证

    # ── Patch 1: import ──────────────────────────────
    # 在 "import signal" 行之后插入
    if 'from jaeger_sentinel_alerts' not in src:
        src = re.sub(
            r'(import signal\n)',
            r'\1' + IMPORT_PATCH,
            src, count=1
        )
        print("[OK] Patch 1: import 块已插入")
    else:
        print("[SKIP] Patch 1: import 块已存在，跳过")

    # ── Patch 2: __init__ AlertHistoryCache ──────────
    if 'self.alert_hist' not in src:
        src = re.sub(
            r'(self\.push_count\s*=\s*0\n)',
            r'\1' + INIT_PATCH,
            src, count=1
        )
        print("[OK] Patch 2: __init__ 初始化已插入")
    else:
        print("[SKIP] Patch 2: alert_hist 已存在，跳过")

    # ── Patch 3: hist.update() ────────────────────────
    if 'self.alert_hist.update' not in src:
        src = re.sub(
            r'(self\._update_cache\(tc, snap, ff\)\n)',
            r'\1' + HIST_UPDATE_PATCH,
            src, count=1
        )
        print("[OK] Patch 3: hist.update() 已插入")
    else:
        print("[SKIP] Patch 3: hist.update 已存在，跳过")

    # ── Patch 4: 持仓股增强告警 ──────────────────────
    if 'enhanced_alerts = check_enhanced_alerts' not in src:
        src = re.sub(
            r'(\s+pa = self\._check_price_alerts\(pos, snap\)\n)',
            POS_ENHANCED_PATCH + r'\1',
            src, count=1
        )
        print("[OK] Patch 4: 持仓股增强告警已插入")
    else:
        print("[SKIP] Patch 4: 持仓增强告警已存在，跳过")

    # ── Patch 5: 关注股增强告警 ──────────────────────
    if 'enhanced_alerts_w = check_enhanced_alerts' not in src:
        src = re.sub(
            r'(\s+fa = self\._check_fund_alerts\(tc, ff, circ_wan\)\n\s+# 6-FIX: 关注股)',
            WATCH_ENHANCED_PATCH + r'\1',
            src, count=1
        )
        print("[OK] Patch 5: 关注股增强告警已插入")
    else:
        print("[SKIP] Patch 5: 关注增强告警已存在，跳过")

    # 写回
    if src == original:
        print("\n[WARN] 没有任何内容被修改！请检查正则是否匹配当前版本")
        sys.exit(1)

    with open(TARGET, 'w', encoding='utf-8') as f:
        f.write(src)

    print(f"\n✅ 所有补丁已写入 {TARGET}")
    print("   运行验证命令：")
    print("   python3 -c \"import jaeger_sentinel; print('syntax OK')\"")

if __name__ == '__main__':
    apply()
