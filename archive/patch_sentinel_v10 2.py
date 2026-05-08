#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_sentinel_v10.py — 将5分钟K线增强模块注入 jaeger_sentinel.py

用法：
    python3 patch_sentinel_v10.py

执行后：
    - 在 jaeger_sentinel.py 主循环末尾（time.sleep之前）注入V10增强代码
    - 自动备份原文件为 jaeger_sentinel.py.v9bak
    - 幂等：重复执行不会重复注入
"""

import os
import shutil
import sys

SENTINEL_FILE = os.path.join(os.path.dirname(__file__), 'jaeger_sentinel.py')
BACKUP_FILE   = SENTINEL_FILE + '.v9bak'

# 注入标记（用于幂等检测）
INJECT_MARKER = '# ── V10: 5分钟K线增强（jaeger_sentinel_kline.py）'

# 注入锚点（在这行之前插入）
INJECT_ANCHOR = '            time.sleep(POLL_INTERVAL)\n\n        log("🛡️ Sentinel 已停止")'

# 注入内容
INJECT_CODE = '''            # ── V10: 5分钟K线增强（jaeger_sentinel_kline.py） ───────
            try:
                if not hasattr(self, '_kline_enhancer'):
                    from jaeger_sentinel_kline import SentinelKlineEnhancer
                    self._kline_enhancer = SentinelKlineEnhancer()
                for _snap_k in snapshots:
                    _raw_ck = _snap_k.get('code', '')
                    _ck = _raw_ck[2:] if _raw_ck.startswith(('sh', 'sz')) else _raw_ck
                    _tck = normalize_code(_ck)
                    _ff_k = fund_flows.get(_ck) or fund_flows.get(_raw_ck)
                    _is_pos_k = (_ck in code_pos)
                    _item_k = code_pos.get(_ck, code_watch.get(_ck, {}))
                    _ka = self._kline_enhancer.check(_ck, _tck, _snap_k, _item_k, is_position=_is_pos_k)
                    if _ka:
                        _pos_k = code_pos.get(_ck, {})
                        self._handle_alerts(_pos_k, _snap_k, _ka, [], _ff_k)
            except Exception as _ke:
                pass  # 增强模块失败不影响主流程
            # ── END V10 ───────────────────────────────────────────────

'''

def main():
    if not os.path.exists(SENTINEL_FILE):
        print(f"❌ 找不到文件: {SENTINEL_FILE}")
        print(f"   请将本脚本与 jaeger_sentinel.py 放在同一目录后再执行")
        sys.exit(1)

    with open(SENTINEL_FILE, 'r', encoding='utf-8') as f:
        content = f.read()

    # 幂等检测
    if INJECT_MARKER in content:
        print(f"ℹ️  已经注入过V10增强，跳过（幂等保护）")
        return

    # 检查锚点是否存在
    if INJECT_ANCHOR not in content:
        print(f"❌ 找不到注入锚点，Sentinel版本可能不兼容")
        print(f"   请手动在主循环末尾 time.sleep(POLL_INTERVAL) 之前添加增强代码")
        print(f"   参考: jaeger_sentinel_kline.py 中的 INTEGRATION_SNIPPET 变量")
        sys.exit(1)

    # 备份
    shutil.copy2(SENTINEL_FILE, BACKUP_FILE)
    print(f"📦 已备份: {BACKUP_FILE}")

    # 注入
    new_content = content.replace(
        INJECT_ANCHOR,
        INJECT_CODE + INJECT_ANCHOR
    )

    with open(SENTINEL_FILE, 'w', encoding='utf-8') as f:
        f.write(new_content)

    print(f"✅ V10增强代码已注入: {SENTINEL_FILE}")
    print(f"   注入位置: 主循环末尾 time.sleep(POLL_INTERVAL) 之前")
    print(f"   功能: R8入场信号 + R9K线辅助判断 + R10放量突破")
    print(f"   依赖: jaeger_sentinel_kline.py（需与sentinel同目录）")

    # 验证
    with open(SENTINEL_FILE, 'r', encoding='utf-8') as f:
        verify = f.read()
    if INJECT_MARKER in verify:
        print(f"✅ 验证通过")
    else:
        print(f"❌ 验证失败，请手动检查")


if __name__ == '__main__':
    main()
