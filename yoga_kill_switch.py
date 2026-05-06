#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
yoga_kill_switch.py — 决策熔断开关
============================================================
2026-05-05 新增。盘前安全网：紧急情况下一键停止所有 brain 决策模块。

设计原则:
  - 只挡 brain / brain-eve / opus-brain 这类"产出 BUY/SELL 建议"的任务
  - 不挡 pipeline / intel / data / monitor 这类"采集与展示"任务
  - 熔断时任务返回 True (调度器记 SUCCESS, 不重试不告警),
    但写一行 kill_switch_events.jsonl 留痕

使用方式:

  # 启用熔断 (停掉所有决策输出):
  echo '{"disabled": true, "reason": "节后第一天观察"}' \\
      > track/trading_kill_switch.json

  # 解除熔断:
  rm track/trading_kill_switch.json
  # 或者
  echo '{"disabled": false}' > track/trading_kill_switch.json

  # 选择性熔断 (只停 opus-brain, 保留 brain/brain-eve):
  echo '{"disabled": true, "block_methods": ["opus-brain"]}' \\
      > track/trading_kill_switch.json

熔断状态文件格式:
  {
      "disabled": true,                          # 必填
      "reason": "...",                           # 可选, 留痕用
      "since": "2026-05-06T08:00:00",            # 可选, 启用时间
      "block_methods": ["brain", "opus-brain"]   # 可选, 默认全挡
  }

文件不存在 / disabled=false / 解析失败 都视为"未熔断"——
但解析失败会留 warn 日志, 让你知道开关本身坏了。

CLI 自检:
  python3 yoga_kill_switch.py status        # 查看当前状态
  python3 yoga_kill_switch.py check brain   # 模拟某 method 触发判断
============================================================
"""
from __future__ import annotations

import datetime
import copy
import json
import os
from typing import Optional

BASE_PATH = os.environ.get(
    'YOGA_BASE_PATH',
    '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
)
KILL_SWITCH_FILE = os.path.join(BASE_PATH, 'track', 'trading_kill_switch.json')
EVENT_LOG_FILE = os.path.join(BASE_PATH, 'track', 'kill_switch_events.jsonl')

# 默认受熔断保护的 method 名（决策类，会输出 BUY/SELL 建议）
DEFAULT_PROTECTED_METHODS = {'brain', 'brain-eve', 'opus-brain'}


def _read_state() -> Optional[dict]:
    """读熔断状态文件。返回 None 表示文件不存在；返回 dict 表示已读取（可能 disabled=false）。"""
    if not os.path.exists(KILL_SWITCH_FILE):
        return None
    try:
        with open(KILL_SWITCH_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        # 文件存在但坏了：保守起见当作熔断激活，避免静默放行
        print(f"[kill_switch] WARN 状态文件读取失败，按熔断处理: {e}", flush=True)
        return {
            'disabled': True,
            'reason': f'kill_switch_file_unreadable: {e}',
            'since': datetime.datetime.now().isoformat(timespec='seconds'),
        }


def is_blocked(method: str) -> Optional[dict]:
    """
    检查指定 method 是否被熔断。

    返回 None  : 未熔断，可以正常执行
    返回 dict  : 已熔断，调用方应跳过执行；dict 含 reason / since / block_methods
    """
    state = _read_state()
    if not state:
        return None
    if not state.get('disabled'):
        return None
    block_methods = state.get('block_methods')
    if block_methods is None:
        # 未指定具体 method 列表 → 默认挡所有决策类
        protected = DEFAULT_PROTECTED_METHODS
    else:
        protected = set(block_methods)
    if method in protected:
        return state
    return None


def record_event(method: str, state: dict) -> None:
    """把一次熔断触发记到 jsonl, 方便事后审计。"""
    try:
        os.makedirs(os.path.dirname(EVENT_LOG_FILE), exist_ok=True)
        event = {
            'ts': datetime.datetime.now().isoformat(timespec='seconds'),
            'method': method,
            'reason': state.get('reason', ''),
            'since': state.get('since', ''),
        }
        with open(EVENT_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False) + '\n')
    except Exception as e:
        print(f"[kill_switch] WARN 事件落盘失败: {e}", flush=True)


def block_or_pass(method: str, log=print) -> bool:
    """
    便捷接口：调度器/引擎在调用决策类任务前调用一次。

    返回 True  → 已熔断，调用方应立刻 return True（向调度器报告"成功跳过"）
    返回 False → 未熔断，正常执行决策

    使用示例:
        from yoga_kill_switch import block_or_pass
        def brain_morning():
            if block_or_pass('brain'):
                return True   # 调度器记 SUCCESS, 不重试不告警
            ok = _run("yoga_brain_v3.py", timeout=600)
            ...
    """
    state = is_blocked(method)
    if state is None:
        return False
    reason = state.get('reason', '(无)')
    since = state.get('since', '(未填)')
    log(f"[kill_switch] 🛑 method={method} 已熔断, reason={reason}, since={since}")
    log(f"[kill_switch]   解除方法: rm {KILL_SWITCH_FILE}")
    record_event(method, state)
    return True


def sanitize_decision_actions(method: str, decision: dict, log=print) -> dict:
    """
    熔断激活时，把决策中的可执行动作降级为非执行态，再允许文件正常落盘。

    这样研判结果、审计轨迹仍然保留，但不会继续产出新的 BUY/SELL 动作建议。
    """
    state = is_blocked(method)
    if state is None or not isinstance(decision, dict):
        return decision

    sanitized = copy.deepcopy(decision)
    picks = sanitized.get('picks', [])
    downgraded = 0
    for pick in picks:
        action = str(pick.get('action', '') or '').upper()
        if action in {'BUY', 'SELL'}:
            pick['action'] = 'WATCH'
            pick['kill_switch_override'] = state.get('reason', 'trading_kill_switch_active')
            downgraded += 1

    if downgraded > 0:
        sanitized['best_pick'] = None
        sanitized.setdefault('summary', {})
        sanitized['summary']['kill_switch_active'] = True
        sanitized['summary']['kill_switch_reason'] = state.get('reason', '')
        sanitized['summary']['kill_switch_downgraded'] = downgraded
        log(f"[kill_switch] 🛑 method={method} 晚场动作已降级: BUY/SELL -> WATCH ({downgraded}只)")
        record_event(method, state)

    return sanitized


# ============================================================
#  CLI
# ============================================================

def _cli_status():
    state = _read_state()
    if state is None:
        print(f"✅ 未启用熔断 ({KILL_SWITCH_FILE} 不存在)")
        return
    if not state.get('disabled'):
        print(f"✅ 熔断已关闭 (disabled=false)")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return
    print(f"🛑 熔断已激活")
    print(f"   reason: {state.get('reason', '(无)')}")
    print(f"   since:  {state.get('since', '(未填)')}")
    block_methods = state.get('block_methods')
    if block_methods is None:
        print(f"   挡哪些: 默认全挡 ({', '.join(sorted(DEFAULT_PROTECTED_METHODS))})")
    else:
        print(f"   挡哪些: {', '.join(block_methods)}")
    print(f"   解除:   rm {KILL_SWITCH_FILE}")


def _cli_check(method: str):
    state = is_blocked(method)
    if state is None:
        print(f"✅ {method}: 放行")
        return 0
    print(f"🛑 {method}: 熔断, reason={state.get('reason', '(无)')}")
    return 1


if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2 or sys.argv[1] == 'status':
        _cli_status()
        sys.exit(0)
    if sys.argv[1] == 'check' and len(sys.argv) >= 3:
        sys.exit(_cli_check(sys.argv[2]))
    print(__doc__)
    sys.exit(2)
