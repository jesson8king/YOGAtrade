#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🚦 yoga_ai_gate.py — V32 AI 调用置信度门槛与成本控制
============================================================
目的:
  在 yoga_brain_v3 / yoga_engine_select 调用 AI Router 之前,
  根据预筛分数 + Confluence 共振 + 数据成熟度做一次"是否值得调 AI"
  的预判,把昂贵的 AI 算力只用在边界决策上。

V31 痛点:
  - Brain 单次决策动辄 7~14 只候选,每只触发 1 次 R1/Qwen 调用
  - 强信号(明显该 BUY)和弱信号(明显该 REJECT)都白白消耗 AI 预算
  - 频繁触发 "Budget Block" 导致后续真正需要 AI 的标的反而被拒

V32 方案:
  对每只候选股,基于其 prefilter_score / consensus_score / confluence_score
  分配一个 GateDecision:
    AUTO_PASS    : 强买信号,跳过 AI 直接给 BUY (节省 AI)
    AUTO_REJECT  : 强否信号,跳过 AI 直接 REJECT
    AI_SPEED     : 边界但简单 → 走 doubao 速报 (1/10 成本)
    AI_BALANCED  : 中等不确定 → 走 qwen
    AI_DEEP      : 高分歧/高赔率 → 走 deepseek
    BUDGET_BLOCK : 预算耗尽,降级为 INFO

预期收益:
  - AI 调用量下降 40%~50%
  - 强信号可以零延迟成交,边界信号才耗费 AI 推理时间

接入位置:
  yoga_brain_v3.ai_decision() 在 stock_data_list 构建后、prompt 拼接前调用,
  对每只候选股决定 gate, 把 AUTO_PASS/AUTO_REJECT 的直接合并入 picks,
  剩下的才送 AI。

CLI:
  python3 yoga_ai_gate.py test
  python3 yoga_ai_gate.py budget
============================================================
"""
from __future__ import annotations

import os
import sys
import json
import time
import logging
from dataclasses import dataclass, asdict, field
from datetime import datetime, date
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from yoga_operating_posture import action_outputs_blocked

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base",
)
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("YOGA_AI_GATE")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][AI_GATE] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  配置 (可从 config.json 中读取覆盖)
# ════════════════════════════════════════════════════════════

DEFAULT_GATE_CONFIG = {
    # --- 自动放行 / 自动拒绝阈值 ---
    "auto_pass_score": 88,           # >= 直接 BUY,不调 AI
    "auto_pass_consensus": 0.85,     # 共识度
    "auto_pass_confluence": 3,       # 三河汇流命中数 ≥ 3 河

    "auto_reject_score": 25,         # <= 直接 REJECT
    "auto_reject_bear": 9,           # bear_score >= 9 (来自 math veto)

    # --- 速报 / 均衡 / 深度 分流 ---
    "speed_score_min": 55,           # >= 走 doubao
    "speed_score_max": 75,
    "deep_score_min": 70,            # >= 70 且分歧大 → R1
    "deep_disagreement_min": 0.3,    # |ai_signal - math_signal|

    # --- 预算控制 ---
    "daily_ai_budget": {
        "deepseek": 80,
        "qwen": 200,
        "kimi": 30,
        "doubao": 500,
    },
    "budget_state_path": os.path.join(BASE_PATH, "track", "ai_gate_budget.json"),

    # --- 决策日志 ---
    "decision_log_dir": os.path.join(BASE_PATH, "track", "ai_gate_logs"),
}


# ════════════════════════════════════════════════════════════
#  决策枚举
# ════════════════════════════════════════════════════════════

class GateDecision(str, Enum):
    AUTO_PASS    = "AUTO_PASS"        # 直接给 BUY,不调 AI
    AUTO_REJECT  = "AUTO_REJECT"      # 直接 REJECT,不调 AI
    AI_SPEED     = "AI_SPEED"         # doubao 速报
    AI_BALANCED  = "AI_BALANCED"      # qwen
    AI_DEEP      = "AI_DEEP"          # deepseek-r1
    BUDGET_BLOCK = "BUDGET_BLOCK"     # 预算耗尽

    @property
    def is_ai(self) -> bool:
        return self in (GateDecision.AI_SPEED, GateDecision.AI_BALANCED, GateDecision.AI_DEEP)

    @property
    def router_role(self) -> Optional[str]:
        """映射到 yoga_ai_router 的 role"""
        return {
            GateDecision.AI_SPEED: "speed",
            GateDecision.AI_BALANCED: "balanced",
            GateDecision.AI_DEEP: "deep",
        }.get(self)


@dataclass
class CandidateScores:
    """门禁所需的候选股评分包"""
    ts_code: str
    name: str = ""
    # 主分(0~100): 来自 Pipeline inst_score 或 LightGBM prefilter
    prefilter_score: float = 50.0
    # 共识度(0~1): consensus 标签的连续值
    consensus_score: float = 0.5
    # Confluence 三河命中数(0~3): pattern + shadow + pipeline
    confluence_count: int = 0
    # 数学否决 bear_score(1~10),来自 math_veto
    math_bear_score: int = 5
    # KPL 实时强度(0~100): kpl_score
    kpl_score: float = 0.0
    # AI 信心(0~1): 如果已经有初判 (二次决策时用)
    ai_signal_score: Optional[float] = None
    # 数学信号(-1~1): 来自 BOPD/VPIN 综合
    math_signal_score: Optional[float] = None
    # 触发场景: catalyst / breakout / pullback / 默认 normal
    scenario: str = "normal"


@dataclass
class GateVerdict:
    decision: GateDecision
    composite_score: float
    reason: str
    suggested_action: Optional[str] = None       # AUTO_PASS/REJECT 时给出的动作建议
    suggested_confidence: Optional[int] = None   # 1~10
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())


# ════════════════════════════════════════════════════════════
#  预算管理器
# ════════════════════════════════════════════════════════════

class _BudgetTracker:
    """每日 AI 调用预算跟踪,持久化到磁盘"""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.path = config["budget_state_path"]
        self._state = self._load()

    def _today(self) -> str:
        return date.today().strftime("%Y%m%d")

    def _load(self) -> Dict[str, Any]:
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    s = json.load(f)
                if s.get("date") != self._today():
                    return self._fresh()
                return s
        except Exception as e:
            logger.warning(f"预算状态加载失败,重建: {e}")
        return self._fresh()

    def _fresh(self) -> Dict[str, Any]:
        return {
            "date": self._today(),
            "used": {k: 0 for k in self.config["daily_ai_budget"].keys()},
            "blocked": 0,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"预算状态保存失败: {e}")

    def can_use(self, model: str) -> bool:
        if self._state.get("date") != self._today():
            self._state = self._fresh()
        budget = self.config["daily_ai_budget"].get(model)
        if budget is None:
            return True
        used = self._state["used"].get(model, 0)
        return used < budget

    def record_use(self, model: str):
        if self._state.get("date") != self._today():
            self._state = self._fresh()
        self._state["used"][model] = self._state["used"].get(model, 0) + 1
        self._save()

    def record_block(self):
        self._state["blocked"] = self._state.get("blocked", 0) + 1
        self._save()

    def status(self) -> Dict[str, Any]:
        return dict(self._state)


# ════════════════════════════════════════════════════════════
#  主 Gate
# ════════════════════════════════════════════════════════════

class YogaAIGate:
    """
    AI 调用置信度门槛主控

    使用方式:
        gate = YogaAIGate()
        verdict = gate.evaluate(candidate_scores)

        if verdict.decision == GateDecision.AUTO_PASS:
            # 直接合入 picks, action="BUY", confidence=verdict.suggested_confidence
            ...
        elif verdict.decision == GateDecision.AUTO_REJECT:
            # 直接合入 picks, action="REJECT"
            ...
        elif verdict.decision.is_ai:
            # 走 router
            from yoga_ai_router import ai_router
            result = ai_router.call(verdict.decision.router_role, prompt)
            gate.record_ai_call(verdict.decision)
        else:
            # BUDGET_BLOCK,降级处理(WATCH 或 INFO 缓冲)
            ...
    """

    # 各模型对应的 Router role
    ROLE_TO_MODEL = {
        "speed": "doubao",
        "balanced": "qwen",
        "deep": "deepseek",
    }

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = {**DEFAULT_GATE_CONFIG, **(config or {})}
        self.config = cfg
        self.budget = _BudgetTracker(cfg)
        os.makedirs(cfg["decision_log_dir"], exist_ok=True)

        # 当日决策日志(内存)
        self._today_decisions: List[Dict[str, Any]] = []

    # ─── 核心评估 ──────────────────────────────────────────

    def evaluate(self, scores: CandidateScores) -> GateVerdict:
        """对单只候选股做门禁判定"""
        cfg = self.config
        context = {
            "ts_code": scores.ts_code,
            "name": scores.name,
            "scenario": scores.scenario,
            "prefilter_score": scores.prefilter_score,
            "consensus_score": scores.consensus_score,
            "confluence_count": scores.confluence_count,
            "math_bear_score": scores.math_bear_score,
            "kpl_score": scores.kpl_score,
        }

        # 1) 强否(优先级最高,提前止损)
        if scores.math_bear_score >= cfg["auto_reject_bear"]:
            return self._verdict(
                GateDecision.AUTO_REJECT,
                composite=scores.prefilter_score,
                reason=f"math_bear={scores.math_bear_score} >= {cfg['auto_reject_bear']}",
                action="REJECT",
                conf=2,
                context=context,
            )
        if scores.prefilter_score <= cfg["auto_reject_score"]:
            return self._verdict(
                GateDecision.AUTO_REJECT,
                composite=scores.prefilter_score,
                reason=f"prefilter_score {scores.prefilter_score:.1f} <= {cfg['auto_reject_score']}",
                action="REJECT",
                conf=3,
                context=context,
            )

        # 2) 强买
        is_strong_pass = (
            scores.prefilter_score >= cfg["auto_pass_score"]
            and scores.consensus_score >= cfg["auto_pass_consensus"]
            and scores.confluence_count >= cfg["auto_pass_confluence"]
        )
        if is_strong_pass:
            # 即使强买也用 AI 做最终复核? 这里采取"复核但不阻塞"的策略:
            # 直接放行,但日志中标记可异步交叉验证
            if action_outputs_blocked():
                return self._verdict(
                    GateDecision.AI_BALANCED,
                    composite=scores.prefilter_score,
                    reason=(
                        "research_posture_blocks_auto_pass: "
                        f"pref={scores.prefilter_score:.0f} "
                        f"cons={scores.consensus_score:.2f} confluence={scores.confluence_count}"
                    ),
                    context=context,
                )
            return self._verdict(
                GateDecision.AUTO_PASS,
                composite=scores.prefilter_score,
                reason=(
                    f"strong_signal: pref={scores.prefilter_score:.0f} "
                    f"cons={scores.consensus_score:.2f} confluence={scores.confluence_count}"
                ),
                action="BUY",
                conf=8,
                context=context,
            )

        # 3) 计算综合分(用于路由分流)
        composite = self._composite_score(scores)

        # 4) 分歧度(决定 deep 还是 balanced)
        disagreement = 0.0
        if scores.ai_signal_score is not None and scores.math_signal_score is not None:
            disagreement = abs(scores.ai_signal_score - (scores.math_signal_score + 1) / 2)

        # 5) 路由决策
        if composite >= cfg["deep_score_min"] and (
            disagreement >= cfg["deep_disagreement_min"]
            or scores.scenario in ("catalyst", "breakout")
        ):
            target = GateDecision.AI_DEEP
            target_role = "deep"
        elif cfg["speed_score_min"] <= composite <= cfg["speed_score_max"]:
            target = GateDecision.AI_SPEED
            target_role = "speed"
        else:
            target = GateDecision.AI_BALANCED
            target_role = "balanced"

        # 6) 预算检查
        target_model = self.ROLE_TO_MODEL[target_role]
        if not self.budget.can_use(target_model):
            # 尝试降级:deep→balanced→speed→block
            fallback_order = ["deep", "balanced", "speed"]
            try:
                idx = fallback_order.index(target_role)
            except ValueError:
                idx = 1
            for next_role in fallback_order[idx + 1:]:
                next_model = self.ROLE_TO_MODEL[next_role]
                if self.budget.can_use(next_model):
                    target = {
                        "speed": GateDecision.AI_SPEED,
                        "balanced": GateDecision.AI_BALANCED,
                        "deep": GateDecision.AI_DEEP,
                    }[next_role]
                    return self._verdict(
                        target,
                        composite=composite,
                        reason=f"budget_downgrade: {target_role}→{next_role}",
                        context=context,
                    )
            # 全部预算耗尽
            self.budget.record_block()
            return self._verdict(
                GateDecision.BUDGET_BLOCK,
                composite=composite,
                reason="all_models_exhausted",
                action="WATCH",
                conf=4,
                context=context,
            )

        return self._verdict(
            target,
            composite=composite,
            reason=f"composite={composite:.1f} disagreement={disagreement:.2f}",
            context=context,
        )

    # ─── 工具 ──────────────────────────────────────────────

    @staticmethod
    def _composite_score(s: CandidateScores) -> float:
        """加权综合分,用于路由分流"""
        w_pref = 0.50
        w_cons = 25.0      # 0~1 → 0~25
        w_conf = 5.0       # 0~3 → 0~15
        w_kpl  = 0.10      # 0~100 → 0~10
        bear_penalty = max(0, s.math_bear_score - 5) * 2.0  # 5以上每+1扣2分

        score = (
            s.prefilter_score * w_pref
            + s.consensus_score * w_cons
            + s.confluence_count * w_conf
            + s.kpl_score * w_kpl
            - bear_penalty
        )
        return max(0.0, min(100.0, score))

    def _verdict(
        self,
        decision: GateDecision,
        composite: float,
        reason: str,
        action: Optional[str] = None,
        conf: Optional[int] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> GateVerdict:
        v = GateVerdict(
            decision=decision,
            composite_score=round(composite, 2),
            reason=reason,
            suggested_action=action,
            suggested_confidence=conf,
        )
        row = {
            "ts": v.timestamp,
            "decision": v.decision.value,
            "composite": v.composite_score,
            "reason": v.reason,
            "suggested_action": v.suggested_action,
            "suggested_confidence": v.suggested_confidence,
        }
        if context:
            row.update(context)
        self._today_decisions.append(row)
        return v

    # ─── 调用记录 ──────────────────────────────────────────

    def record_ai_call(self, decision: GateDecision):
        role = decision.router_role
        if role:
            model = self.ROLE_TO_MODEL[role]
            self.budget.record_use(model)

    def status(self) -> Dict[str, Any]:
        s = self.budget.status()
        s["today_decisions"] = len(self._today_decisions)
        s["decision_breakdown"] = self._breakdown()
        return s

    def _breakdown(self) -> Dict[str, int]:
        b: Dict[str, int] = {}
        for d in self._today_decisions:
            k = d["decision"]
            b[k] = b.get(k, 0) + 1
        return b

    def flush_log(self):
        """落盘当日决策(用于回测训练)"""
        if not self._today_decisions:
            return
        path = os.path.join(
            self.config["decision_log_dir"],
            f"ai_gate_{date.today().strftime('%Y%m%d')}.jsonl",
        )
        try:
            with open(path, "a", encoding="utf-8") as f:
                for d in self._today_decisions:
                    f.write(json.dumps(d, ensure_ascii=False) + "\n")
            self._today_decisions.clear()
        except Exception as e:
            logger.warning(f"门禁日志落盘失败: {e}")

    # ─── 批处理便捷接口 ────────────────────────────────────

    def evaluate_batch(self, candidates: List[CandidateScores]) -> List[Tuple[CandidateScores, GateVerdict]]:
        return [(c, self.evaluate(c)) for c in candidates]


# ════════════════════════════════════════════════════════════
#  全局单例 + 便捷函数
# ════════════════════════════════════════════════════════════

_singleton: Optional[YogaAIGate] = None


def get_gate() -> YogaAIGate:
    global _singleton
    if _singleton is None:
        _singleton = YogaAIGate()
    return _singleton


def evaluate(scores: CandidateScores) -> GateVerdict:
    return get_gate().evaluate(scores)


def candidate_from_brain_pick(pick: Dict[str, Any]) -> CandidateScores:
    """
    从 yoga_brain_v3 中 stock_data_list 的 extras 构造 CandidateScores
    用于无侵入接入。
    """
    bear = 5
    if "math_veto" in pick and isinstance(pick["math_veto"], dict):
        sev = pick["math_veto"].get("severity", 0)
        bear = int(min(10, 5 + sev * 2))
    return CandidateScores(
        ts_code=pick.get("ts_code", ""),
        name=pick.get("name", ""),
        prefilter_score=float(pick.get("composite_score", pick.get("inst_score", 50)) or 50),
        consensus_score=float(pick.get("consensus", {}).get("score", 0.5) if isinstance(pick.get("consensus"), dict) else 0.5),
        confluence_count=int(pick.get("river_count", 0) or 0) if pick.get("confluence_verified") is True else 0,
        math_bear_score=int(pick.get("bear_score", bear) or bear),
        kpl_score=float(pick.get("kpl_score", 0) or 0),
        ai_signal_score=None,
        math_signal_score=None,
        scenario=pick.get("scenario", "normal"),
    )


# ════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════

def _self_test():
    print("=" * 60)
    print("  YOGA AI Gate 自测")
    print("=" * 60)
    gate = YogaAIGate()
    samples = [
        CandidateScores("000001.SZ", "样本-强买", 92, 0.9, 3, 3, 80),
        CandidateScores("000002.SZ", "样本-强否", 18, 0.3, 0, 9, 0),
        CandidateScores("000003.SZ", "样本-边界(speed)", 65, 0.55, 1, 5, 30),
        CandidateScores("000004.SZ", "样本-高分歧(deep)", 78, 0.55, 2, 6, 40,
                        ai_signal_score=0.8, math_signal_score=-0.4, scenario="catalyst"),
        CandidateScores("000005.SZ", "样本-中等", 50, 0.5, 1, 5, 20),
    ]
    for s in samples:
        v = gate.evaluate(s)
        print(f"\n  📌 {s.name} ({s.ts_code})")
        print(f"     decision={v.decision.value} composite={v.composite_score} ")
        print(f"     reason={v.reason}")
        if v.suggested_action:
            print(f"     suggested={v.suggested_action} conf={v.suggested_confidence}")

    print("\n--- 状态 ---")
    print(json.dumps(gate.status(), ensure_ascii=False, indent=2))


def main(argv: List[str]) -> int:
    if len(argv) < 2 or argv[1] == "test":
        _self_test()
        return 0
    if argv[1] == "budget":
        print(json.dumps(get_gate().status(), ensure_ascii=False, indent=2))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
