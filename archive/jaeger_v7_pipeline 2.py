#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔄 Jaeger V7.0 Pipeline V2 — 盘后自动化流水线（加固版）
============================================================
加固改动：
  1. 配置统一走 jaeger_core，消除硬编码路径和 SCT_KEY
  2. 微信推送走 push_wechat（队列兜底）
  3. 日志走 jaeger_core.log（结构化+文件）
  4. 各 step 失败不中断流水线（原版已有 _safe_run，加强）
  5. sys.path 注入用探测到的 BASE_PATH
  6. phase_close / phase_tune 增加耗时统计
  7. 最终推送包含每步执行结果摘要
============================================================
"""

import os
import sys
import json
import time
import datetime
import traceback
import argparse

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, LOG_DIR, log, log_error,
        safe_json_save, safe_json_load, get_today_str, push_wechat
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = os.environ.get('YOGA_BASE_PATH',
                  '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    LOG_DIR    = os.path.join(BASE_PATH, 'logs')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): pass

# 把 BASE_PATH 加入 sys.path，让 import 各子模块能成功
if BASE_PATH not in sys.path:
    sys.path.insert(0, BASE_PATH)

MODULE = 'Pipeline'


class V7Pipeline:
    """V7盘后流水线（加固版）"""

    def __init__(self):
        tz_bj = datetime.timezone(datetime.timedelta(hours=8))
        self.today_str = datetime.datetime.now(tz_bj).strftime('%Y%m%d')
        self.results   = {}   # step_name → result
        self.errors    = []   # 失败步骤列表
        self.timings   = {}   # step_name → 耗时(s)

    # ── 安全执行单步 ──────────────────────────────────────

    def _safe_run(self, step_name: str, func) -> object:
        log(f"\n{'─' * 50}", module=MODULE)
        log(f"▶ {step_name}", module=MODULE)
        log(f"{'─' * 50}", module=MODULE)
        t0 = time.time()
        try:
            result = func()
            elapsed = time.time() - t0
            self.results[step_name] = result
            self.timings[step_name] = round(elapsed, 1)
            log(f"  ✅ {step_name} 完成 ({elapsed:.1f}s)", module=MODULE)
            return result
        except Exception as e:
            elapsed = time.time() - t0
            self.timings[step_name] = round(elapsed, 1)
            log_error(f"{step_name} 失败", e, MODULE)
            traceback.print_exc()
            self.errors.append(f"{step_name}: {str(e)[:80]}")
            return None

    # ── Phase 1: 收盘后 (16:00) ──────────────────────────

    def phase_close(self):
        log("=" * 60, module=MODULE)
        log(f"🔄 V7 Pipeline — 收盘后流水线 | {self.today_str}", module=MODULE)
        log("=" * 60, module=MODULE)
        t_start = time.time()

        # Step 1: 共振检测
        # ── V9: 新增策略扫描 ─────────────────────────────
        self._safe_run('MA收口突破扫描',  self._run_ma_convergence)
        self._safe_run('融资清洗扫描',    self._run_margin_washout)
        self._safe_run('连板扩散PhaseA', self._run_limit_propagation_a)
        self._safe_run('游资接力分析',   self._run_hot_money)
        # ── END V9 ───────────────────────────────────────
        confluence_result = self._safe_run(
            "Confluence 共振检测", self._run_confluence
        )

        # Step 2: VP 量价验证（对共振标的）
        vp_result = self._safe_run(
            "VP Engine 量价验证",
            lambda: self._run_vp_verify(confluence_result)
        )

        # Step 3: 仓位编排
        orch_result = self._safe_run(
            "Orchestrator 仓位编排",
            lambda: self._run_orchestrator(confluence_result, vp_result)
        )

        # Step 4: 生成并推送作战计划
        self._safe_run(
            "生成次日作战计划",
            lambda: self._generate_battle_plan(confluence_result, vp_result, orch_result)
        )

        total_elapsed = time.time() - t_start
        self._print_summary("收盘后流水线", total_elapsed)

    # ── Phase 2: 调谐 (21:00) ────────────────────────────

    def phase_tune(self):
        log("=" * 60, module=MODULE)
        log(f"🎛️ V7 Pipeline — 调谐流水线 | {self.today_str}", module=MODULE)
        log("=" * 60, module=MODULE)
        t_start = time.time()

        tuner_result = self._safe_run("Tuner 自适应调谐", self._run_tuner)
        self._safe_run("调谐报告", lambda: self._generate_tuner_report(tuner_result))

        self._print_summary("调谐流水线", time.time() - t_start)

    def run_all(self):
        self.phase_close()
        self.phase_tune()

    # ── Step 实现 ─────────────────────────────────────────

    def _run_confluence(self) -> dict:
        from jaeger_confluence import ConfluenceEngine
        return ConfluenceEngine().run()

    def _run_vp_verify(self, confluence_result: dict) -> dict | None:
        if not confluence_result:
            log("  ⬜ 无共振结果，跳过VP验证", module=MODULE)
            return None
        multi_items = [c for c in confluence_result.get('confluence', [])
                       if c.get('n_strategies', 1) >= 2]
        if not multi_items:
            log("  ⬜ 无双共振标的，跳过VP验证", module=MODULE)
            return None

        codes = [c['ts_code'] for c in multi_items]
        log(f"  📊 VP验证 {len(codes)} 只共振标的...", module=MODULE)
        try:
            from jaeger_vp_engine import VPEngine
            engine = VPEngine()
            passed, all_results = engine.batch_analyze(codes, min_score=50)
            vp_map = {r['ts_code']: r for r in all_results}
            for item in multi_items:
                vp = vp_map.get(item['ts_code'], {})
                item['vp_score']   = vp.get('vp_score', 50)
                item['vp_pattern'] = vp.get('vp_pattern', 'NEUTRAL')
                item['vp_passed']  = item['ts_code'] in [p['ts_code'] for p in passed]
            log(f"  ✅ VP通过: {len(passed)}/{len(codes)} 只", module=MODULE)
            return {'passed': passed, 'all_results': all_results}
        except ImportError:
            log("  ⚠️ VPEngine 未找到，跳过量价验证", module=MODULE)
            return None

    def _run_orchestrator(self, confluence_result: dict, vp_result: dict) -> dict | None:
        if not confluence_result:
            return None
        candidates = []
        for r in confluence_result.get('confluence', []):
            if r.get('n_strategies', 1) >= 2:
                if vp_result:
                    if not r.get('vp_passed', True):
                        continue
                candidates.append(r)
        if not candidates:
            log("  ⬜ 无候选，跳过仓位编排", module=MODULE)
            return None
        try:
            from jaeger_orchestrator import PositionOrchestrator
            orch = PositionOrchestrator()
            result = orch.plan(candidates)
            return result
        except ImportError:
            log("  ⚠️ Orchestrator 未找到，用默认仓位", module=MODULE)
            return {'positions': [{'ts_code': c['ts_code'], 'name': c['name'],
                                   'position_pct': 15, 'note': '默认仓位'}
                                  for c in candidates[:3]]}

    def _generate_battle_plan(self, confluence_result, vp_result, orch_result) -> dict:
        plan = {
            'date':           self.today_str,
            'generated_at':   datetime.datetime.now().isoformat(),
            'confluence_summary': confluence_result.get('summary', {}) if confluence_result else {},
            'positions':      orch_result.get('positions', []) if orch_result else [],
            'errors':         self.errors,
        }
        plan_file = os.path.join(TRACK_PATH, f'battle_plan_{self.today_str}.json')
        safe_json_save(plan_file, plan)
        log(f"  💾 作战计划已保存: {plan_file}", module=MODULE)

        # 推送
        positions = plan.get('positions', [])
        if positions:
            pos_lines = "\n".join(
                [f"• {p.get('name','?')}({p.get('ts_code','?')}) "
                 f"建议仓位:{p.get('position_pct',0):.0f}%"
                 for p in positions[:5]]
            )
            push_content = (
                f"## 📅 {self.today_str} 次日作战计划\n\n"
                f"### 📊 共振汇总\n"
                f"三共振: {plan['confluence_summary'].get('triple_confluence', 0)}只 | "
                f"双共振: {plan['confluence_summary'].get('double_confluence', 0)}只\n\n"
                f"### 💰 仓位安排\n{pos_lines}"
            )
            push_wechat(
                f"📋 次日作战计划 [{len(positions)}只] | {self.today_str}",
                push_content, module=MODULE
            )
        else:
            push_wechat(
                f"📋 次日作战计划 [空仓] | {self.today_str}",
                f"今日无共振标的通过VP验证，建议次日空仓观察。\n错误: {'; '.join(self.errors) or '无'}",
                module=MODULE
            )
        return plan


    def _run_ma_convergence(self) -> list:
        """V9-S6: 均线收口突破策略"""
        try:
            from jaeger_ma_convergence import scan
            return scan()
        except Exception as e:
            log(f"⚠️ MA Convergence 异常: {e}")
            return []

    def _run_margin_washout(self) -> list:
        """V9-S2: 融资清洗信号策略"""
        try:
            from jaeger_margin_washout import scan
            return scan()
        except Exception as e:
            log(f"⚠️ Margin Washout 异常: {e}")
            return []

    def _run_limit_propagation_a(self) -> dict:
        """V9-S3: 连板扩散二梯队 Phase A"""
        try:
            from jaeger_limit_propagation import scan_phase_a
            return scan_phase_a()
        except Exception as e:
            log(f"⚠️ Limit Propagation Phase A 异常: {e}")
            return {}

    def _run_hot_money(self) -> dict:
        """V9-S4: 龙虎榜游资接力分析"""
        try:
            from jaeger_hot_money import analyze_hot_money
            return analyze_hot_money()
        except Exception as e:
            log(f"⚠️ HotMoney 异常: {e}")
            return {}

    def _run_tuner(self) -> dict | None:
        try:
            from jaeger_tuner import Tuner
            tuner = Tuner()
            return tuner.run()
        except ImportError:
            log("  ⚠️ Tuner 未找到", module=MODULE)
            return None

    def _generate_tuner_report(self, tuner_result) -> dict:
        if not tuner_result:
            return {}
        report_file = os.path.join(TRACK_PATH, f'tuner_report_{self.today_str}.json')
        safe_json_save(report_file, tuner_result)
        log(f"  💾 调谐报告: {report_file}", module=MODULE)
        push_wechat(
            f"🎛️ 自适应调谐完成 | {self.today_str}",
            f"调谐完成，报告已保存。\n参数变化: {str(tuner_result)[:300]}",
            module=MODULE
        )
        return tuner_result

    # ── 汇总 ──────────────────────────────────────────────

    def _print_summary(self, phase_name: str, elapsed: float = 0):
        log(f"\n{'=' * 60}", module=MODULE)
        log(f"📋 {phase_name} 执行报告 (总耗时{elapsed:.0f}s)", module=MODULE)
        for step, t in self.timings.items():
            status = "✅" if step not in [e.split(':')[0] for e in self.errors] else "❌"
            log(f"  {status} {step}: {t}s", module=MODULE)
        if self.errors:
            log(f"  ❌ 失败步骤: {len(self.errors)}", module=MODULE)
            for e in self.errors:
                log(f"     • {e}", module=MODULE)
        else:
            log("  🎉 全部步骤执行成功", module=MODULE)
        log(f"{'=' * 60}", module=MODULE)


# ── 入口 ──────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description='YOGA V7.0 盘后流水线')
    parser.add_argument('--phase', choices=['close', 'tune', 'all'], default='close')
    args = parser.parse_args()

    pipeline = V7Pipeline()
    if args.phase == 'close':
        pipeline.phase_close()
    elif args.phase == 'tune':
        pipeline.phase_tune()
    else:
        pipeline.run_all()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Pipeline 异常退出", e, MODULE)
        traceback.print_exc()
