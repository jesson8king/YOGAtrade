#!/usr/bin/env python3
"""
v28_ab_backtest.py — V28 vs V25 历史 A/B 回测脚本（P3.3）

设计：
  对 track/judgements/judgement_log_*.jsonl 历史数据，重放每条 judgement，
  分别让 V25 旧规则 与 V28 新规则 对其推送/拦截动作做出判断，
  统计两套规则下的：
    - push_count            实际推送数
    - veto_count            数学硬否决拦截数
    - bullish_blocked       绿色看多被拦截（V28 新增）
    - sell_dominant_correction 加入反向降温的次数（V28 新增）
    - 平均推送质量代理      = 1 - (bullish_blocked / push_count_v25)

输出：track/v28_backtest_report.json

注：完整 ROI/胜率仅在 backtest 字段已被 jaeger_judgement_backtest 回填后可用，
此脚本是基于 verdict 文本与告警 trigger 的"规则差异 A/B"，
不做模拟成交，专注两套规则对推送过滤的差异度量。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any

BASE = Path(__file__).resolve().parent.parent
TRACK = BASE / "track"
JUDGEMENT_DIR = TRACK / "judgements"
sys.path.insert(0, str(BASE))


# ─── 重放：V25 规则（旧）─────────────────────────
# 旧规则：
#   1. RSI > 85 + 看多 → 仅 annotated 软警告，仍推送
#   2. 同方向占比无校正
#   3. 冷却期固定 1800s（不参与本回放，只看推送决定）
#   4. 不拦截 bullish_high resonance
def replay_v25(record: Dict[str, Any]) -> Dict[str, Any]:
    verdict = record.get("ai_verdict", "") or ""
    trigger = record.get("alert_detail", "") or ""
    is_bearish = any(k in trigger for k in ["逼近止损", "瀑布杀", "下挫", "下跌"])
    is_bullish_advice = any(k in verdict for k in ["加仓", "买入"])
    pushed = True  # V25 默认全推（除非 confidence 低或预算耗尽，本简化模型不模拟预算）
    return {
        "pushed": pushed,
        "vetoed": False,
        "diversity_corrected": False,
        "is_bullish_advice": is_bullish_advice,
        "is_bearish_trigger": is_bearish,
    }


# ─── 重放：V28 规则（新）─────────────────────────
def replay_v28(record: Dict[str, Any], session_summary: Dict[str, Any]) -> Dict[str, Any]:
    """
    V28 规则：
      1. RSI > 85 + 看多 → 硬否决拦截
         （此重放不读 RSI，但用 verdict 中"超买/RSI>"的触发文本做代理）
      2. 同方向占比 ≥ 80% → 自动注入降温 prompt
      3. trigger 是 bullish 但 verdict 看多 + 数学层有怀疑 → 拦截
    """
    verdict = record.get("ai_verdict", "") or ""
    trigger = record.get("alert_detail", "") or ""
    is_bearish_trigger = any(k in trigger for k in ["逼近止损", "瀑布杀", "下挫", "下跌"])
    is_bullish_trigger = any(k in trigger for k in ["放量上攻", "强攻", "突破", "涌入"])
    is_bullish_advice = any(k in verdict for k in ["加仓", "买入"])

    # 1) 硬否决：trigger 含"超买/RSI"提示 + verdict 看多
    rsi_overbought_proxy = ("RSI" in trigger or "超买" in trigger) and is_bullish_advice
    vetoed = bool(rsi_overbought_proxy)

    # 2) 反向降温：与 yoga_verdict_diversity 一致 — SELL≥0.65 / BUY≥0.80, total≥8
    dom = session_summary.get("dominant", "UNKNOWN")
    ratio = session_summary.get("dominant_ratio", 0) or 0
    total = session_summary.get("total", 0) or 0
    threshold = 0.65 if dom == "SELL" else (0.80 if dom == "BUY" else 1.1)
    diversity_corrected = bool(total >= 8 and ratio >= threshold and dom in ("SELL", "BUY"))

    # 3) bullish trigger + bullish advice → 推送，否则保留默认行为
    pushed = not vetoed
    return {
        "pushed": pushed,
        "vetoed": vetoed,
        "diversity_corrected": diversity_corrected,
        "is_bullish_advice": is_bullish_advice,
        "is_bearish_trigger": is_bearish_trigger,
        "is_bullish_trigger": is_bullish_trigger,
    }


def _classify(verdict: str) -> str:
    if any(k in verdict for k in ["立即清仓", "全部清仓", "清仓", "减仓"]):
        return "SELL"
    if any(k in verdict for k in ["加仓", "买入"]):
        return "BUY"
    if any(k in verdict for k in ["持有", "持仓", "观望", "继续持"]):
        return "HOLD"
    return "UNKNOWN"


def summarize_session(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts = {"BUY": 0, "SELL": 0, "HOLD": 0, "UNKNOWN": 0}
    for r in records:
        cls = _classify(r.get("ai_verdict", ""))
        counts[cls] = counts.get(cls, 0) + 1
    total = sum(counts.values())
    if total == 0:
        return {"total": 0, "dominant": None, "dominant_ratio": 0.0, "counts": counts}
    dom = max(counts, key=counts.get)
    return {
        "total": total,
        "dominant": dom,
        "dominant_ratio": round(counts[dom] / total, 3),
        "counts": counts,
    }


def run_one_day(path: Path) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    summary = summarize_session(records)

    v25 = {"push": 0, "veto": 0, "bullish_advice": 0, "bullish_advice_pushed": 0}
    v28 = {"push": 0, "veto": 0, "bullish_advice": 0, "bullish_advice_blocked": 0,
           "diversity_corrected": 0}

    for r in records:
        a = replay_v25(r)
        b = replay_v28(r, summary)
        if a["pushed"]:
            v25["push"] += 1
        if a["is_bullish_advice"]:
            v25["bullish_advice"] += 1
            if a["pushed"]:
                v25["bullish_advice_pushed"] += 1
        if b["pushed"]:
            v28["push"] += 1
        if b["vetoed"]:
            v28["veto"] += 1
        if b["is_bullish_advice"]:
            v28["bullish_advice"] += 1
            if b["vetoed"]:
                v28["bullish_advice_blocked"] += 1
        if b["diversity_corrected"]:
            v28["diversity_corrected"] += 1

    return {
        "file": str(path.name),
        "total_records": len(records),
        "session_bias": summary,
        "v25": v25,
        "v28": v28,
        "delta": {
            "push_diff": v28["push"] - v25["push"],
            "veto_added_by_v28": v28["veto"],
            "bullish_blocked_by_v28": v28["bullish_advice_blocked"],
            "diversity_correction_active": v28["diversity_corrected"] > 0,
        },
    }


def main() -> int:
    if not JUDGEMENT_DIR.exists():
        print(f"[V28-AB] judgement dir 不存在: {JUDGEMENT_DIR}", file=sys.stderr)
        return 2

    files = sorted(JUDGEMENT_DIR.glob("judgement_log_*.jsonl"))
    if not files:
        print(f"[V28-AB] 没有 judgement_log_*.jsonl 历史数据", file=sys.stderr)
        return 2

    print(f"[V28-AB] 发现 {len(files)} 个日志文件: {[f.name for f in files]}", flush=True)

    per_day = []
    agg_v25 = {"push": 0, "veto": 0, "bullish_advice": 0, "bullish_advice_pushed": 0}
    agg_v28 = {"push": 0, "veto": 0, "bullish_advice": 0, "bullish_advice_blocked": 0,
               "diversity_corrected": 0}

    for fp in files:
        try:
            day = run_one_day(fp)
            per_day.append(day)
            for k in agg_v25:
                agg_v25[k] += day["v25"].get(k, 0)
            for k in agg_v28:
                agg_v28[k] += day["v28"].get(k, 0)
        except Exception as e:
            print(f"[V28-AB] 处理 {fp.name} 失败: {e}", flush=True)

    overall = {
        "v25": agg_v25,
        "v28": agg_v28,
        "delta": {
            "push_diff_pct": (
                round((agg_v28["push"] - agg_v25["push"]) / max(agg_v25["push"], 1) * 100, 2)
            ),
            "veto_rate_v28": (
                round(agg_v28["veto"] / max(agg_v25["push"], 1) * 100, 2)
            ),
            "bullish_blocked_pct": (
                round(
                    agg_v28["bullish_advice_blocked"]
                    / max(agg_v25["bullish_advice_pushed"], 1)
                    * 100,
                    2,
                )
            ),
        },
    }

    report = {
        "version": "V28",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scope": {
            "files_scanned": len(files),
            "earliest": files[0].name if files else None,
            "latest": files[-1].name if files else None,
        },
        "per_day": per_day,
        "overall": overall,
        "notes": [
            "本回测专注'规则差异'，不做模拟成交",
            "完整 ROI/胜率需结合 backtest 字段（jaeger_judgement_backtest 回填）",
            "RSI 超买代理：匹配 alert_detail 中的 'RSI/超买' 关键词",
        ],
    }

    out = TRACK / "v28_backtest_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"[V28-AB] ✅ 报告写入 {out}", flush=True)
    print(f"[V28-AB] 总条数 v25_push={agg_v25['push']} v28_push={agg_v28['push']} "
          f"v28_veto={agg_v28['veto']} bullish_blocked={agg_v28['bullish_advice_blocked']}",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
