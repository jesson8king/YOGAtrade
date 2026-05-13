#!/usr/bin/env python3
"""V17.2fix: 重新排版"关注股异动"推送格式
优化前: 所有条目挤在一段, 用 | 分隔, 难以阅读
优化后: 每只股票独立一行, 统一图标, 一目了然
"""
import sys

target = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py"

with open(target, "r") as f:
    content = f.read()

# 找到关注股异动的推送格式化代码 (1660-1674行附近)
old_section = '''        if self.summary_queue:
            lines.append("\\n### 📈 关注股异动")
            for item in self.summary_queue[-10:]:
                name = item.get('name', '')
                code = item.get('code', '')
                # 兼容两种入队格式
                if 'alert' in item:
                    text = f"  {item.get('time','')} {name}: {item['alert']}"
                else:
                    msg = item.get('msg', '')
                    # msg可能是多行，取第一行摘要
                    first_line = msg.split('\\n')[0] if msg else ''
                    text = f"  {name}({code}): {first_line}"
                lines.append(text)
            self.summary_queue.clear()'''

new_section = '''        if self.summary_queue:
            lines.append("\\n### 📈 关注股异动\\n")
            # V17.2fix: 每只股票独立一行, 清晰分类
            for item in self.summary_queue[-10:]:
                name = item.get('name', '')
                code = item.get('code', '')
                ts   = item.get('time', '')
                if 'alert' in item:
                    alert_text = item['alert']
                    # 根据alert内容判断方向, 添加清晰图标
                    if any(k in alert_text for k in ('出逃', '净流出', '跳水', '恐慌')):
                        icon = '🔴'
                    elif any(k in alert_text for k in ('大买', '净流入', '涌入', '抢筹')):
                        icon = '🟢'
                    else:
                        icon = '⚪'
                    lines.append(f"{icon} {name} | {alert_text}")
                else:
                    msg = item.get('msg', '')
                    first_line = msg.split('\\n')[0] if msg else ''
                    # 从msg内容判断方向
                    if any(k in first_line for k in ('出逃', '净流出', '减仓')):
                        icon = '🔴'
                    elif any(k in first_line for k in ('大买', '净流入', '加仓', '涌入')):
                        icon = '🟢'
                    else:
                        icon = '⚪'
                    lines.append(f"{icon} {name} | {first_line}")
            self.summary_queue.clear()'''

if old_section in content:
    content = content.replace(old_section, new_section)
    with open(target, "w") as f:
        f.write(content)
    print("PATCHED: 关注股异动排版优化 ✅")
else:
    print("ERROR: old pattern not found, trying flexible match...")
    for i, line in enumerate(content.split('\n')):
        if '关注股异动' in line:
            print(f"  L{i+1}: {line.rstrip()}")
    sys.exit(1)

import py_compile
try:
    py_compile.compile(target, doraise=True)
    print("SYNTAX CHECK: PASS ✅")
except py_compile.PyCompileError as e:
    print(f"SYNTAX CHECK: FAIL ❌ {e}")
    sys.exit(1)

# 打印效果预览
print("\n--- 排版效果预览 ---")
print("### 📈 关注股异动\n")
print("🔴 中信证券 | 💸主力出逃: 净流出1.2亿 净比-0.0%")
print("🔴 东方钽业 | 💸主力出逃: 净流出8682万 净比-0.4%")
print("🟢 中国银行 | 💰主力大买: 净流入5364万 净比+0.0%")
print("🟢 工商银行 | 💰主力大买: 净流入1935万 净比+0.0%")
print("🔴 深科技   | 💸主力出逃: 净流出2.3亿 净比-0.5%")
print("🔴 风华高科 | 💸主力出逃: 净流出4566万 净比-0.2%")
print("--- 对比旧格式 (混在一段) ---")
print("中信证券(600030.SH): 💸 主力净流出 1.2亿 净比-0.0% | 🚨 主力出逃 东方钽业...")
