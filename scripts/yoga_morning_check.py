#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
yoga_morning_check.py — 开盘后一键体检
============================================================
2026-05-05 新增。代替"手动跑 ledger / 看 JSON / 比对状态"等运维动作。

用法:
    cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
    python3 scripts/yoga_morning_check.py

什么时候跑:
    早盘 09:30 后到 10:30 之间任何时间，跑一次即可。
    输出会明确告诉你:
      - 全部正常 → 不用做任何事
      - 需要关注 N 个问题 → 列出每个问题、影响、推荐动作

退出码:
    0 = 全部正常
    1 = 有 WARN 级问题
    2 = 有 CRITICAL 级问题（建议立刻熔断）
============================================================
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys

BASE_PATH = os.environ.get(
    'YOGA_BASE_PATH',
    '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
)
sys.path.insert(0, BASE_PATH)

TODAY = dt.datetime.now().strftime('%Y%m%d')
NOW = dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

C_OK = '\033[92m'
C_WARN = '\033[93m'
C_CRIT = '\033[91m'
C_DIM = '\033[90m'
C_RESET = '\033[0m'


class Checker:
    def __init__(self):
        self.warns: list[str] = []
        self.crits: list[str] = []
        self.lines: list[str] = []

    def line(self, msg: str = ''):
        self.lines.append(msg)

    def ok(self, msg: str):
        self.line(f"{C_OK}✅ {msg}{C_RESET}")

    def warn(self, msg: str, suggestion: str = ''):
        self.warns.append(msg)
        self.line(f"{C_WARN}⚠️  {msg}{C_RESET}")
        if suggestion:
            self.line(f"   {C_DIM}建议: {suggestion}{C_RESET}")

    def crit(self, msg: str, suggestion: str = ''):
        self.crits.append(msg)
        self.line(f"{C_CRIT}🛑 {msg}{C_RESET}")
        if suggestion:
            self.line(f"   {C_DIM}建议: {suggestion}{C_RESET}")

    def info(self, msg: str):
        self.line(f"   {C_DIM}{msg}{C_RESET}")

    def header(self, title: str):
        self.line()
        self.line(f"── {title} ──")


# ============================================================
#  各项检查
# ============================================================

def check_scheduler_alive(ck: Checker):
    ck.header("调度器存活")
    pid_file = os.path.join(BASE_PATH, '.scheduler.pid')
    if not os.path.exists(pid_file):
        ck.crit("调度器 PID 文件不存在", "可能没启动: nohup python3 yoga_scheduler.py > logs/scheduler.log &")
        return
    try:
        pid = int(open(pid_file).read().strip())
        os.kill(pid, 0)  # 探活，不发信号
        ck.ok(f"调度器存活 (PID {pid})")
    except (ProcessLookupError, ValueError):
        ck.crit(f"PID 文件存在但进程已死",
                "rm .scheduler.pid && nohup python3 yoga_scheduler.py > logs/scheduler.log &")


def check_kill_switch(ck: Checker):
    ck.header("熔断开关")
    try:
        from yoga_kill_switch import _read_state, KILL_SWITCH_FILE
        state = _read_state()
        if state is None:
            ck.ok("熔断未启用 (允许决策)")
            return
        if not state.get('disabled'):
            ck.ok(f"熔断开关已关闭 (disabled=false)")
            return
        ck.warn(f"熔断当前已激活: reason={state.get('reason', '(无)')}",
                f"如要解除: rm {KILL_SWITCH_FILE}")
    except Exception as e:
        ck.warn(f"熔断模块异常: {e}")


def check_today_ledger(ck: Checker):
    ck.header(f"今日任务账本 ({TODAY})")
    db = os.path.join(BASE_PATH, 'track', 'scheduler.db')
    if not os.path.exists(db):
        ck.warn("scheduler.db 不存在，调度器可能从未跑过")
        return
    try:
        conn = sqlite3.connect(db, timeout=5)
        rows = conn.execute(
            "SELECT status, method, schedule_time, started_at, finished_at, error "
            "FROM task_runs WHERE date=? ORDER BY schedule_time", (TODAY,)
        ).fetchall()
        conn.close()
    except Exception as e:
        ck.warn(f"账本读取失败: {e}")
        return

    if not rows:
        ck.warn(f"今日 ({TODAY}) 账本为空，是否还没到第一个任务时间？")
        return

    counts: dict[str, int] = {}
    failed_methods: list[str] = []
    blocked_methods: list[str] = []
    suspicious_fast: list[tuple[str, str, float]] = []

    for status, method, sched, started, finished, error in rows:
        counts[status] = counts.get(status, 0) + 1
        if status == 'FAILED':
            failed_methods.append(f"{sched} {method} ({error or 'no error msg'})")
        elif status == 'BLOCKED':
            blocked_methods.append(f"{sched} {method} ({error or 'unknown'})")
        elif status == 'SUCCESS' and started and finished:
            try:
                t0 = dt.datetime.strptime(started, '%Y-%m-%d %H:%M:%S')
                t1 = dt.datetime.strptime(finished, '%Y-%m-%d %H:%M:%S')
                elapsed = (t1 - t0).total_seconds()
                # 跳过本就该秒级完成的轻量任务
                light_methods = {'cleanup', 'state-snapshot', 'kpl-collector-start',
                                 'kpl-archive', 'rsync-vps', 'auction-warmup',
                                 'narrative-confirm', 'nextday-confirm'}
                if elapsed < 2.0 and method not in light_methods:
                    suspicious_fast.append((sched, method, elapsed))
            except Exception:
                pass

    summary = "  ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    ck.info(f"汇总: {summary}")

    if failed_methods:
        ck.crit(f"{len(failed_methods)} 个任务 FAILED",
                "看具体: python3 yoga_scheduler.py ledger 50")
        for m in failed_methods[:5]:
            ck.info(f"  - {m}")
    elif blocked_methods:
        ck.warn(f"{len(blocked_methods)} 个任务 BLOCKED (前置依赖未满足)",
                "通常上游任务出问题，看 ledger")
        for m in blocked_methods[:3]:
            ck.info(f"  - {m}")
    else:
        ck.ok(f"开盘前任务无 FAILED / BLOCKED")

    # 静默失败疑似（这是决策点 ① 的证据）
    if suspicious_fast:
        ck.warn(f"{len(suspicious_fast)} 个任务标记 SUCCESS 但耗时 < 2s（疑似 None 静默失败）",
                "决策点 ①: 这是 ★4 三引擎 None→False fix 的证据，告诉 Claude 优先做")
        for sched, method, elapsed in suspicious_fast[:5]:
            ck.info(f"  - {sched} {method} ({elapsed:.1f}s)")


def check_yoga_state(ck: Checker):
    ck.header("yoga_state 健康度")
    try:
        import yoga_state
        s = yoga_state.load()
        if not s:
            ck.crit("yoga_state.load() 返回空")
            return
        st_date = s.get('date', '')
        if st_date != TODAY:
            ck.warn(f"state.date={st_date} 不是今天 ({TODAY})",
                    "晚 23:10 之后会被 pipeline 重写；现在是早盘期，正常应是昨天")
        else:
            ck.ok(f"state.date = {st_date}")

        top10 = s.get('top10', [])
        positions = s.get('positions', [])
        regime = s.get('regime', {})
        if len(top10) == 0:
            ck.crit("top10 为空，brain 拿不到候选股",
                    "看 track/pipeline_report_*.json 是否生成；如未生成手跑: "
                    "python3 yoga_scheduler.py run select.pipeline")
        else:
            ck.ok(f"top10 = {len(top10)} 只 | positions = {len(positions)} 只 | "
                  f"regime = {regime.get('type','?')}({regime.get('score','?')}分)")

        # datetime fix 验证证据
        prev_day_marker = s.get('_top10_from_prev_day')
        if prev_day_marker:
            ck.ok(f"datetime fix 已生效 (跨日 top10 from {prev_day_marker})")
    except Exception as e:
        ck.crit(f"yoga_state 加载失败: {e}",
                "python3 yoga_state.py status 看详细错误")


def check_today_brain_output(ck: Checker):
    ck.header(f"今日 brain 输出")
    pick_file = os.path.join(BASE_PATH, 'track', f'pick_{TODAY}.json')
    if not os.path.exists(pick_file):
        # 早盘 brain 是 09:27 跑，此时可能还没出
        now_hm = dt.datetime.now().strftime('%H:%M')
        if now_hm < '09:30':
            ck.info(f"pick_{TODAY}.json 还没生成 (现在 {now_hm}, brain 09:27 跑)")
        else:
            ck.warn(f"pick_{TODAY}.json 不存在 (brain 应该已跑过)",
                    "看 track/scheduler.db 里 brain 任务状态")
        return

    try:
        data = json.load(open(pick_file, 'r', encoding='utf-8'))
    except Exception as e:
        ck.crit(f"pick.json 解析失败: {e}", "AI 输出可能损坏")
        return

    decision = data.get('decision', {})
    picks = decision.get('picks', [])
    if not picks:
        ck.warn("brain 输出 picks 为空 (可能 AI 全部 REJECT 或 AI 失败)")
        return

    ck.ok(f"今日 picks = {len(picks)} 只")
    for p in picks[:10]:
        code = p.get('ts_code', p.get('code', '?'))
        name = p.get('name', '?')
        action = p.get('action', '?')
        conf = p.get('confidence', '?')
        sl = p.get('stop_loss', '?')
        ck.info(f"  - {code} {name:<8} | {action} | conf={conf} | stop={sl}")

    # 异常嗅探
    for p in picks:
        sl_raw = p.get('stop_loss', '')
        try:
            sl = float(str(sl_raw).split()[0]) if sl_raw else 0
            if sl <= 0:
                ck.warn(f"{p.get('ts_code')} stop_loss 异常: {sl_raw}",
                        "如多个出现这种, 立即熔断")
        except Exception:
            pass

        action = str(p.get('action', '')).upper()
        if action not in {'BUY', 'WATCH', 'REJECT', 'HOLD', 'SELL', 'INFO'}:
            ck.warn(f"{p.get('ts_code')} action 不规范: {action}")


def check_relay(ck: Checker):
    ck.header("Relay 服务")
    try:
        import urllib.request
        with urllib.request.urlopen('http://127.0.0.1:5088/health', timeout=3) as r:
            txt = r.read().decode('utf-8')[:200]
            ck.ok(f"relay /health OK: {txt}")
    except Exception as e:
        ck.warn(f"relay 不可达: {e}",
                "盘中行情依赖 relay; 启动: nohup python3 relay_server.py > logs/relay.log &")


# ============================================================
#  主入口
# ============================================================

def main():
    ck = Checker()
    print(f"\n{'='*60}")
    print(f"🌅 YOGA 开盘后健康检查  [{NOW}]")
    print(f"{'='*60}")

    check_scheduler_alive(ck)
    check_kill_switch(ck)
    check_today_ledger(ck)
    check_yoga_state(ck)
    check_today_brain_output(ck)
    check_relay(ck)

    for line in ck.lines:
        print(line)

    print()
    print('=' * 60)
    # ── 微信推送 (CRITICAL/WARN 时) ──
    if ck.crits or ck.warns:
        try:
            from jaeger_core import push_wechat
            severity = "🛑 CRITICAL" if ck.crits else "⚠️ WARN"
            title = f"{severity} YOGA 开盘体检"
            body_lines = [f"时间: {NOW}", ""]
            if ck.crits:
                body_lines.append("CRITICAL:")
                body_lines += [f"  • {m}" for m in ck.crits]
                body_lines.append("")
                body_lines.append("紧急熔断: echo '{\"disabled\":true}' > track/trading_kill_switch.json")
            if ck.warns:
                body_lines.append("WARN:")
                body_lines += [f"  • {m}" for m in ck.warns]
            push_wechat(title, "\n".join(body_lines), module="MORNING_CHECK")
        except Exception as e:
            print(f"(微信推送失败, 仅记录: {e})")

    if ck.crits:
        print(f"{C_CRIT}❌ {len(ck.crits)} 个 CRITICAL 问题，建议立刻熔断:{C_RESET}")
        for m in ck.crits:
            print(f"  • {m}")
        print(f"\n{C_WARN}熔断命令: echo '{{\"disabled\":true,\"reason\":\"morning_check 报警\"}}' "
              f"> track/trading_kill_switch.json{C_RESET}")
        sys.exit(2)
    if ck.warns:
        print(f"{C_WARN}⚠️  {len(ck.warns)} 个 WARN 问题，需要关注但不紧急:{C_RESET}")
        for m in ck.warns:
            print(f"  • {m}")
        sys.exit(1)
    print(f"{C_OK}✅ 全部正常，可以放心去喝咖啡{C_RESET}")
    sys.exit(0)


if __name__ == '__main__':
    main()
