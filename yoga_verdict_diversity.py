"""
yoga_verdict_diversity.py — V28 P2.2 AI 过度悲观偏差校正

观察：4/27 当日 29 条 judgement 几乎全是"立即清仓"，AI 进入过度悲观锚定。
对策：扫描当日 judgement_log，若同方向（清仓/减仓）占比 > 80% 且总样本 ≥ 8 条，
      下一次 prompt 注入"reverse-temperature"指令，强制 AI 反思反向情景。

无外部依赖，仅 stdlib + 项目内 jsonl 读取。
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Tuple, Any

JUDGEMENT_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "track",
    "judgements",
)

SELL_PATTERNS = [
    r"立即清仓", r"全部清仓", r"清仓", r"减仓",
    r"立刻卖出", r"先出来", r"避险离场",
]
HOLD_PATTERNS = [r"持有观望", r"持有", r"持仓", r"观望", r"挂单止盈", r"继续持"]
BUY_PATTERNS = [r"加仓", r"买入"]


def _classify_verdict(text: str) -> str:
    t = text or ""
    for p in BUY_PATTERNS:
        if re.search(p, t):
            return "BUY"
    for p in SELL_PATTERNS:
        if re.search(p, t):
            return "SELL"
    for p in HOLD_PATTERNS:
        if re.search(p, t):
            return "HOLD"
    return "UNKNOWN"


def _read_today_judgements(date_str: str) -> List[Dict[str, Any]]:
    path = os.path.join(JUDGEMENT_DIR, f"judgement_log_{date_str}.jsonl")
    if not os.path.exists(path):
        return []
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []
    return out


def diversity_summary(date_str: str) -> Dict[str, Any]:
    """统计当日判决方向占比。"""
    records = _read_today_judgements(date_str)
    counts = {"BUY": 0, "SELL": 0, "HOLD": 0, "UNKNOWN": 0}
    for r in records:
        # 优先 verdict_class 字段（已分类）
        bt = r.get("backtest") or {}
        cls = bt.get("verdict_class") if isinstance(bt, dict) else None
        if not cls:
            cls = _classify_verdict(
                r.get("ai_verdict", "")
                or r.get("ai_reply", "")
                or r.get("verdict", "")
            )
        counts[cls] = counts.get(cls, 0) + 1
    total = sum(counts.values())
    ratios = {k: (v / total if total else 0) for k, v in counts.items()}
    dominant = max(ratios, key=ratios.get) if total else "UNKNOWN"
    return {
        "date": date_str,
        "total": total,
        "counts": counts,
        "ratios": {k: round(v, 3) for k, v in ratios.items()},
        "dominant": dominant,
        "dominant_ratio": round(ratios.get(dominant, 0), 3),
    }


def diversity_correction_text(
    date_str: str,
    sell_threshold: float = 0.65,
    buy_threshold: float = 0.80,
    min_samples: int = 8,
) -> Tuple[str, Dict[str, Any]]:
    """生成可注入 prompt 的 reverse-temperature 文本，附带 summary。

    SELL 触发阈值更敏感 (0.65)，因为过度悲观会导致连续踏空；
    BUY 触发阈值更高 (0.80)，因为追高需要更强证据。

    Returns:
        (correction_text, summary) — 无需校正时 correction_text == ""。
    """
    s = diversity_summary(date_str)
    if s["total"] < min_samples:
        return "", s

    dom = s["dominant"]
    threshold = sell_threshold if dom == "SELL" else (buy_threshold if dom == "BUY" else 1.1)
    if s["dominant_ratio"] < threshold:
        return "", s
    if dom == "SELL":
        text = (
            f"【⚠️ 反向降温提示】今日已发出 {s['counts']['SELL']}/{s['total']} 条减仓/清仓判决"
            f"（占比 {s['dominant_ratio']*100:.0f}%）。在本笔判断中，请你刻意反思：\n"
            f"  1) 当前股票是否真的具备清仓条件，还是只是市场普遍恐慌？\n"
            f"  2) 是否存在因连续看空导致的群体偏差？\n"
            f"  3) 如本次仍判清仓，请额外说明 1-2 条独立的硬证据（量价/资金/技术形态），"
            f"而非仅凭『大盘走弱』。"
        )
    elif dom == "BUY":
        text = (
            f"【⚠️ 反向降温提示】今日已发出 {s['counts']['BUY']}/{s['total']} 条加仓/买入判决"
            f"（占比 {s['dominant_ratio']*100:.0f}%）。请刻意反思是否被涨势锚定，"
            f"忽视了潜在的风险信号（量能/板块龙头分化/外部事件）。"
        )
    else:
        text = ""
    return text, s


if __name__ == "__main__":
    import datetime
    today = datetime.datetime.now().strftime("%Y%m%d")
    text, s = diversity_correction_text(today)
    print(json.dumps(s, ensure_ascii=False, indent=2))
    if text:
        print("\n--- 注入文本 ---")
        print(text)
