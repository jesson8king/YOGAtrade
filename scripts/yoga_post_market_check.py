#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
yoga_post_market_check.py — 盘后审计与 fix 验证
============================================================
2026-05-05 新增。代替"晚上手动核对 schema_guard / 找静默失败"。

用法:
    cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
    python3 scripts/yoga_post_market_check.py

什么时候跑:
    晚 23:55 之后到次日 07:00 之前任何时间，跑一次即可。
    （早跑也行，但晚 23:30 brain-eve / 23:40 distill-correct 还没出
     的时候会提示"产物未生成"。）

输出会告诉你:
  - datetime fix 是否生效（跨日 top10 恢复）
  - kill switch fix 是否生效（事件日志）
  - catch-up 改动是否生效（任务延迟超过 3min 的有几个）
  - ★4 决策点 ① 的最终结论（基于全日数据）
  - 关键产物是否齐全
  - 全日 ledger 摘要

退出码:
    0 = 全日运行正常
    1 = 有 WARN
    2 = 有 CRITICAL（产物缺失等）
============================================================
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
from collections import defaultdict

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
C_BOLD = '\033[1m'
C_RESET = '\033[0m'


class Checker:
    def __init__(self):
        self.warns: list[str] = []
        self.crits: list[str] = []
        self.lines: list[str] = []
        self.tells_claude: list[str] = []  # 需要回报给 Claude 的事

    def line(self, msg=''): self.lines.append(msg)
    def ok(self, m): self.line(f"{C_OK}✅ {m}{C_RESET}")
    def warn(self, m, sug=''):
        self.warns.append(m); self.line(f"{C_WARN}⚠️  {m}{C_RESET}")
        if sug: self.line(f"   {C_DIM}{sug}{C_RESET}")
    def crit(self, m, sug=''):
        self.crits.append(m); self.line(f"{C_CRIT}🛑 {m}{C_RESET}")
        if sug: self.line(f"   {C_DIM}{sug}{C_RESET}")
    def info(self, m): self.line(f"   {C_DIM}{m}{C_RESET}")
    def header(self, t):
        self.line(); self.line(f"{C_BOLD}── {t} ──{C_RESET}")
    def tell(self, m): self.tells_claude.append(m)


# ============================================================

def check_datetime_fix(ck: Checker):
    """验证 yoga_state.py:314 的 datetime fix 是否生效"""
    ck.header("FIX 验证 1: yoga_state datetime 修复")
    state_file = os.path.join(BASE_PATH, 'track', 'yoga_state.json')
    if not os.path.exists(state_file):
        ck.warn("yoga_state.json 不存在")
        return
    try:
        s = json.load(open(state_file, 'r', encoding='utf-8'))
    except Exception as e:
        ck.crit(f"yoga_state.json 损坏: {e}")
        return
    prev_marker = s.get('_top10_from_prev_day')
    if prev_marker:
        ck.ok(f"datetime fix 生效 — 检测到跨日 top10 标记 (from {prev_marker})")
        ck.tell(f"datetime fix 已观察到生效证据 (_top10_from_prev_day={prev_marker})")
    else:
        # 不一定就是失败 — 当日 pipeline 写过新 top10 就没机会触发跨日恢复
        if s.get('top10') and s.get('date') == TODAY:
            ck.info(f"今日 pipeline 已写新 top10，不会触发跨日恢复路径（属正常）")
        else:
            ck.warn("未观察到跨日 top10 标记，且当日 top10 也异常")


def check_kill_switch_fix(ck: Checker):
    ck.header("FIX 验证 2: kill switch 模块")
    log_file = os.path.join(BASE_PATH, 'track', 'kill_switch_events.jsonl')
    ks_file = os.path.join(BASE_PATH, 'track', 'trading_kill_switch.json')
    if os.path.exists(ks_file):
        try:
            data = json.load(open(ks_file))
            if data.get('disabled'):
                ck.warn(f"熔断当前仍启用: {data.get('reason')}",
                        f"如要解除: rm {ks_file}")
            else:
                ck.ok("熔断开关在线 (disabled=false)")
        except Exception:
            ck.warn("熔断文件损坏")
    else:
        ck.ok("熔断未启用 (kill_switch.json 不存在)")
    if os.path.exists(log_file):
        with open(log_file) as f:
            events = [json.loads(l) for l in f if l.strip()]
        today_events = [e for e in events if e.get('ts', '').startswith('2026') and TODAY[:4] in e.get('ts','')]
        # 实际只看今日的：
        today_events = [e for e in events if dt.datetime.now().strftime('%Y-%m-%d') in e.get('ts', '')]
        if today_events:
            ck.ok(f"今日触发熔断 {len(today_events)} 次:")
            for e in today_events[:5]:
                ck.info(f"  - {e.get('ts','?')} {e.get('method','?')} ({e.get('reason','?')})")
            ck.tell(f"今日启用过 kill switch {len(today_events)} 次")


def check_catchup_window(ck: Checker):
    """验证 catch-up 30min 改动效果"""
    ck.header("FIX 验证 3: catch-up 窗口扩到 30min")
    db = os.path.join(BASE_PATH, 'track', 'scheduler.db')
    if not os.path.exists(db):
        ck.warn("scheduler.db 不存在")
        return
    try:
        conn = sqlite3.connect(db, timeout=5)
        rows = conn.execute(
            "SELECT method, schedule_time, started_at FROM task_runs "
            "WHERE date=? AND status='SUCCESS' AND started_at IS NOT NULL "
            "ORDER BY schedule_time", (TODAY,)
        ).fetchall()
        conn.close()
    except Exception as e:
        ck.warn(f"账本读取失败: {e}")
        return

    delays_3to30 = []  # 原来漏跑 → 现在追上的
    delays_over_30 = []  # 30min 也没追上 → 真漏了
    for method, sched, started in rows:
        try:
            sched_dt = dt.datetime.strptime(f"{TODAY} {sched}", '%Y%m%d %H:%M')
            start_dt = dt.datetime.strptime(started, '%Y-%m-%d %H:%M:%S')
            delay = (start_dt - sched_dt).total_seconds() / 60
            if 3 < delay <= 30:
                delays_3to30.append((sched, method, delay))
            elif delay > 30:
                delays_over_30.append((sched, method, delay))
        except Exception:
            continue

    if delays_3to30:
        ck.ok(f"catch-up 改动救回 {len(delays_3to30)} 个原本会漏跑的任务（迟 3-30min）")
        for sched, m, d in delays_3to30[:5]:
            ck.info(f"  - {sched} {m} (迟 {d:.1f}min)")
        ck.tell(f"catch-up 改动今日救回 {len(delays_3to30)} 个任务")
    else:
        ck.ok("无任务延迟超过 3min")
    if delays_over_30:
        ck.warn(f"{len(delays_over_30)} 个任务延迟 > 30min（30 窗口也救不回）",
                "这些是真硬阻塞，需要进一步分析")


def check_silent_failures(ck: Checker):
    """决策点 ①: ★4 是否优先做"""
    ck.header(f"{C_BOLD}决策点 ①: ★4 是否需要优先做{C_RESET}")
    db = os.path.join(BASE_PATH, 'track', 'scheduler.db')
    if not os.path.exists(db):
        ck.warn("scheduler.db 不存在")
        return
    try:
        conn = sqlite3.connect(db, timeout=5)
        rows = conn.execute(
            "SELECT method, engine, schedule_time, started_at, finished_at "
            "FROM task_runs WHERE date=? AND status='SUCCESS' "
            "AND started_at IS NOT NULL AND finished_at IS NOT NULL", (TODAY,)
        ).fetchall()
        conn.close()
    except Exception as e:
        ck.warn(f"读取失败: {e}")
        return

    # 这些 method 本来就该秒级完成，跳过判断
    light = {
        'cleanup', 'state-snapshot', 'kpl-collector-start', 'kpl-archive',
        'rsync-vps', 'auction-warmup', 'narrative-confirm', 'nextday-confirm',
        'kpl-auction-warmup', 'kpl-auction-snapshot',
        # 熔断激活时本应快速跳过，不算静默失败：
        'brain', 'brain-eve', 'opus-brain',
    }
    suspicious: list[tuple[str, str, str, float]] = []
    for method, engine, sched, started, finished in rows:
        if method in light:
            continue
        try:
            t0 = dt.datetime.strptime(started, '%Y-%m-%d %H:%M:%S')
            t1 = dt.datetime.strptime(finished, '%Y-%m-%d %H:%M:%S')
            elapsed = (t1 - t0).total_seconds()
            # 阈值 2s — 几乎所有真正干活的任务都需要至少几秒
            if elapsed < 2.0:
                suspicious.append((sched, engine, method, elapsed))
        except Exception:
            continue

    if not suspicious:
        ck.ok(f"未发现疑似 None 静默失败")
        ck.line(f"   {C_BOLD}→ 结论: ★4 不急，月内安排即可{C_RESET}")
        ck.tell("决策点①: 未发现静默失败迹象, ★4 不急")
        return
    ck.warn(f"发现 {len(suspicious)} 个疑似 None 静默失败 (SUCCESS 但 < 2s):")
    for sched, eng, m, el in suspicious[:10]:
        ck.info(f"  - {sched} {eng}.{m} ({el:.1f}s)")
    ck.line(f"   {C_BOLD}{C_WARN}→ 结论: ★4 优先级提升，本周做 (告诉 Claude){C_RESET}")
    ck.tell(f"决策点①: 发现 {len(suspicious)} 个疑似静默失败, "
            f"建议本周做 ★4 (例: {suspicious[0][2]} 等)")


def check_artifacts(ck: Checker):
    ck.header("关键产物完整性")
    track = os.path.join(BASE_PATH, 'track')
    must_exist = [
        f'pipeline_report_{TODAY}.json',
        f'pick_{TODAY}.json',
        f'brain_evening_{TODAY}.json',
        f'confluence_{TODAY}.json',
    ]
    nice_to_have = [
        f'signals_{TODAY}.json',
        f'auction_judge_{TODAY}.json',
        f'emotion_phase_{TODAY}.json',
    ]
    missing_must = []
    for f in must_exist:
        path = os.path.join(track, f)
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            missing_must.append(f)
    missing_nice = [f for f in nice_to_have
                    if not os.path.exists(os.path.join(track, f))
                    or os.path.getsize(os.path.join(track, f)) == 0]

    if not missing_must:
        ck.ok(f"必须产物 {len(must_exist)}/{len(must_exist)} 齐全")
    else:
        ck.crit(f"缺失必须产物: {missing_must}",
                "上游 pipeline / brain 链路出问题，看 ledger")
    if missing_nice:
        ck.warn(f"非必须产物缺失: {missing_nice}", "通常某模块跳过或失败导致")


def check_ledger_summary(ck: Checker):
    ck.header(f"全日 ledger 摘要 ({TODAY})")
    db = os.path.join(BASE_PATH, 'track', 'scheduler.db')
    if not os.path.exists(db):
        return
    try:
        conn = sqlite3.connect(db, timeout=5)
        counts = dict(conn.execute(
            "SELECT status, COUNT(*) FROM task_runs WHERE date=? GROUP BY status",
            (TODAY,)
        ).fetchall())
        failed = conn.execute(
            "SELECT method, schedule_time, error FROM task_runs "
            "WHERE date=? AND status='FAILED' ORDER BY schedule_time", (TODAY,)
        ).fetchall()
        conn.close()
    except Exception as e:
        ck.warn(f"账本读取失败: {e}"); return

    summary = "  ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    ck.info(f"汇总: {summary}")
    total = sum(counts.values())
    ck.info(f"总执行: {total} (调度表 115 个; SKIPPED 通常是非交易日盘中跳过)")
    if failed:
        ck.warn(f"{len(failed)} 个任务 FAILED:")
        for method, sched, error in failed[:8]:
            ck.info(f"  - {sched} {method}: {(error or '?')[:80]}")
        ck.tell(f"今日 {len(failed)} 个 FAILED 任务: "
                + ", ".join(f"{s} {m}" for m, s, _ in failed[:5]))
    else:
        ck.ok("全日 0 个 FAILED 任务")


# ============================================================
#  主入口
# ============================================================

def main():
    ck = Checker()
    print(f"\n{'='*60}")
    print(f"🌙 YOGA 盘后审计  [{NOW}]")
    print(f"{'='*60}")

    check_datetime_fix(ck)
    check_kill_switch_fix(ck)
    check_catchup_window(ck)
    check_silent_failures(ck)
    check_artifacts(ck)
    check_ledger_summary(ck)

    for line in ck.lines:
        print(line)

    print()
    print('=' * 60)

    # 给 Claude 的反馈摘要 — 用户可以一行行复制
    if ck.tells_claude:
        print(f"{C_BOLD}📋 复制下面这段发给 Claude (作为下次对话开头):{C_RESET}")
        print(f"{C_DIM}{'─'*60}{C_RESET}")
        print(f"YOGA 收盘审计 [{TODAY}]:")
        for t in ck.tells_claude:
            print(f"  - {t}")
        print(f"{C_DIM}{'─'*60}{C_RESET}")
        print()

    # ── 微信推送日报 (每天都推, 因为是 23:58 一次, 不会噪音) ──
    try:
        from jaeger_core import push_wechat
        if ck.crits:
            head = f"🛑 YOGA 收盘审计 ({TODAY})"
        elif ck.warns:
            head = f"⚠️ YOGA 收盘审计 ({TODAY})"
        else:
            head = f"✅ YOGA 收盘审计 ({TODAY})"

        body_lines = [f"时间: {NOW}", ""]
        if ck.tells_claude:
            body_lines.append("摘要:")
            body_lines += [f"  • {t}" for t in ck.tells_claude]
            body_lines.append("")
        if ck.crits:
            body_lines.append(f"CRITICAL ({len(ck.crits)}):")
            body_lines += [f"  • {m}" for m in ck.crits]
            body_lines.append("")
        if ck.warns:
            body_lines.append(f"WARN ({len(ck.warns)}):")
            body_lines += [f"  • {m}" for m in ck.warns]
        if not ck.crits and not ck.warns and not ck.tells_claude:
            body_lines.append("全日运行正常")
        push_wechat(head, "\n".join(body_lines), module="POST_MARKET")
    except Exception as e:
        print(f"(微信推送失败, 仅记录: {e})")

    if ck.crits:
        print(f"{C_CRIT}❌ {len(ck.crits)} 个 CRITICAL:{C_RESET}")
        for m in ck.crits: print(f"  • {m}")
        sys.exit(2)
    if ck.warns:
        print(f"{C_WARN}⚠️  {len(ck.warns)} 个 WARN:{C_RESET}")
        for m in ck.warns: print(f"  • {m}")
        sys.exit(1)
    print(f"{C_OK}✅ 全日运行正常{C_RESET}")
    sys.exit(0)


if __name__ == '__main__':
    main()
