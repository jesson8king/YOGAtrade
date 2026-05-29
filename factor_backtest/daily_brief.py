"""
Phase 1 evidence -> daily brief MVP.

Pipeline:
  1. load Phase 1 lift priors (latest run)
  2. rebuild T1b / T4a / T2_up triggers for one trade date
  3. attach evidence snapshot per candidate
  4. rank by rule (lift * sqrt(prior_n) * stable_flag)
  5. send top-N to DeepSeek for rerank + reason (json mode)
  6. emit JSONL (machine) + Markdown (human)

LLM is rerank-only. Candidate set is fixed by the rule layer.
If DeepSeek fails or returns malformed JSON, fall back to rule order.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests

import position_signal_backtester as bt
import position_signal_config as cfg

if str(cfg.REPO_DIR) not in sys.path:
    sys.path.insert(0, str(cfg.REPO_DIR))
from jaeger_core import get_config  # YOGA 现有 config 读取链:env > local > main > default

BRIEF_DIR = cfg.REPORT_DIR / "daily_brief"
DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-v4-pro"
DEEPSEEK_TIMEOUT_SECONDS = 60

MVP_TRIGGERS = ("T1b", "T4a", "T2_up")
DEFAULT_MAX_CANDIDATES = 30


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 1 daily brief MVP")
    parser.add_argument("--date", required=True, help="trade date, YYYYMMDD or YYYY-MM-DD")
    parser.add_argument(
        "--lift-report",
        default=None,
        help="path to Phase 1 lift JSON; default = latest under reports/",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=DEFAULT_MAX_CANDIDATES,
        help="hard cap on candidates sent to DeepSeek",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="skip DeepSeek call, emit rule-only ranking (for debugging)",
    )
    return parser.parse_args()


def find_latest_lift_report() -> Path:
    candidates = sorted(cfg.REPORT_DIR.glob("position_signal_phase1_*.json"))
    if not candidates:
        raise FileNotFoundError(f"no Phase 1 lift report under {cfg.REPORT_DIR}")
    return candidates[-1]


def load_lift_priors(lift_path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Return {(trigger, outcome): summary_row} for fast lookup."""
    payload = json.loads(lift_path.read_text(encoding="utf-8"))
    priors: dict[tuple[str, str], dict[str, Any]] = {}
    for row in payload.get("summary", []):
        priors[(row["trigger"], row["outcome"])] = row
    return priors


def rule_score(trigger: str, priors: dict[tuple[str, str], dict[str, Any]]) -> float:
    """lift * sqrt(n) * stable_flag; treat None/missing as zero."""
    row = priors.get((trigger, "ret_t1"))
    if not row:
        return 0.0
    lift = row.get("lift") or 0.0
    n = row.get("n") or 0
    stable_factor = 1.0 if row.get("stable") == "YES" else 0.5
    flag_factor = 0.0 if "LOW_N" in str(row.get("flag", "")) else 1.0
    return float(lift) * math.sqrt(max(n, 0)) * stable_factor * flag_factor


def build_candidate_frame(
    trade_date: str,
    triggers: tuple[str, ...],
) -> pd.DataFrame:
    """Rebuild MVP triggers for one date, attach evidence snapshot."""
    universe_codes = bt.load_universe_codes()

    daily = bt.load_daily_data(cfg.WINDOW_START, cfg.WINDOW_END)
    daily_basic = bt.load_daily_basic_data(cfg.WINDOW_START, cfg.WINDOW_END)
    moneyflow = bt.load_moneyflow_data(cfg.WINDOW_START, cfg.WINDOW_END)
    limit_list = bt.load_limit_list_data(cfg.WINDOW_START, cfg.WINDOW_END)
    feature_frame = bt.build_feature_frame(daily, daily_basic, moneyflow)
    close_map = bt.build_daily_close_map(daily)

    rows: list[dict[str, Any]] = []

    if "T1b" in triggers:
        t1b_frame, _ = bt.build_t1b_triggers(limit_list, close_map, universe_codes)
        if not t1b_frame.empty:
            today = t1b_frame[t1b_frame["trigger_date"] == trade_date]
            for r in today.itertuples(index=False):
                rows.append(
                    {
                        "trigger": "T1b",
                        "ts_code": r.ts_code,
                        "trigger_date": r.trigger_date,
                        "close_t": float(r.close_t),
                    },
                )

    if "T4a" in triggers:
        t4_frame = bt.build_t4_triggers(daily, universe_codes)
        if not t4_frame.empty:
            today = t4_frame[(t4_frame["trigger"] == "T4a") & (t4_frame["trigger_date"] == trade_date)]
            for r in today.itertuples(index=False):
                rows.append(
                    {
                        "trigger": "T4a",
                        "ts_code": r.ts_code,
                        "trigger_date": r.trigger_date,
                        "close_t": float(r.close_t),
                    },
                )

    if "T2_up" in triggers:
        t2_frame, _ = bt.build_t2_triggers(close_map, cfg.WINDOW_START, cfg.WINDOW_END, universe_codes)
        if not t2_frame.empty:
            today = t2_frame[(t2_frame["trigger"] == "T2_up") & (t2_frame["trigger_date"] == trade_date)]
            for r in today.itertuples(index=False):
                rows.append(
                    {
                        "trigger": "T2_up",
                        "ts_code": r.ts_code,
                        "trigger_date": r.trigger_date,
                        "close_t": float(r.close_t),
                        "sector": str(r.sector),
                    },
                )

    if not rows:
        return pd.DataFrame()

    cand = pd.DataFrame.from_records(rows)
    cand = attach_evidence(cand, feature_frame, limit_list, trade_date)
    cand = attach_basic_info(cand)
    return cand


def attach_evidence(
    cand: pd.DataFrame,
    feature_frame: pd.DataFrame,
    limit_list: pd.DataFrame,
    trade_date: str,
) -> pd.DataFrame:
    feat_today = feature_frame[feature_frame["trade_date"] == trade_date].set_index("ts_code")
    limit_today = limit_list[limit_list["trade_date"] == trade_date].set_index("ts_code")

    evidence_cols = {
        "pct_chg": [],
        "volume_ratio": [],
        "circ_mv": [],
        "net_mf_amount": [],
        "net_mf_ratio": [],
        "amount": [],
        "open_times": [],
        "first_time": [],
        "last_time": [],
    }
    for ts_code in cand["ts_code"]:
        feat_row = feat_today.loc[ts_code] if ts_code in feat_today.index else None
        lim_row = limit_today.loc[ts_code] if ts_code in limit_today.index else None
        pct = float(feat_row["pct_chg"]) if feat_row is not None and pd.notna(feat_row["pct_chg"]) else None
        vr = float(feat_row["volume_ratio"]) if feat_row is not None and pd.notna(feat_row["volume_ratio"]) else None
        cmv = float(feat_row["circ_mv"]) if feat_row is not None and pd.notna(feat_row["circ_mv"]) else None
        nmf = float(feat_row["net_mf_amount"]) if feat_row is not None and pd.notna(feat_row["net_mf_amount"]) else None
        amt = float(feat_row["amount"]) if feat_row is not None and pd.notna(feat_row["amount"]) else None
        nmf_ratio = (nmf / cmv) if (nmf is not None and cmv) else None
        evidence_cols["pct_chg"].append(pct)
        evidence_cols["volume_ratio"].append(vr)
        evidence_cols["circ_mv"].append(cmv)
        evidence_cols["net_mf_amount"].append(nmf)
        evidence_cols["net_mf_ratio"].append(nmf_ratio)
        evidence_cols["amount"].append(amt)
        # limit_list is normalized; values may be Series if duplicates remain
        if lim_row is not None:
            ot = lim_row["open_times"] if hasattr(lim_row, "__getitem__") else None
            ft = lim_row["first_time"] if "first_time" in (lim_row.index if hasattr(lim_row, "index") else []) else None
            lt = lim_row["last_time"] if "last_time" in (lim_row.index if hasattr(lim_row, "index") else []) else None
            if isinstance(ot, pd.Series):
                ot = ot.iloc[0]
            if isinstance(ft, pd.Series):
                ft = ft.iloc[0]
            if isinstance(lt, pd.Series):
                lt = lt.iloc[0]
            evidence_cols["open_times"].append(float(ot) if pd.notna(ot) else None)
            evidence_cols["first_time"].append(str(ft) if pd.notna(ft) else None)
            evidence_cols["last_time"].append(str(lt) if pd.notna(lt) else None)
        else:
            evidence_cols["open_times"].append(None)
            evidence_cols["first_time"].append(None)
            evidence_cols["last_time"].append(None)

    for col, values in evidence_cols.items():
        cand[col] = values
    return cand


def attach_basic_info(cand: pd.DataFrame) -> pd.DataFrame:
    basic_path = cfg.DATA_DIR / "stock_basic.csv"
    if not basic_path.exists():
        cand["name"] = None
        cand["industry"] = None
        return cand
    basic = pd.read_csv(basic_path, dtype=str)
    basic = basic.set_index("ts_code")[["name", "industry"]]
    cand = cand.merge(basic, left_on="ts_code", right_index=True, how="left")
    return cand


def collapse_per_stock(cand: pd.DataFrame, priors) -> pd.DataFrame:
    """One row per ts_code; aggregate triggers; carry max rule_score."""
    if cand.empty:
        return cand

    grouped: dict[str, dict[str, Any]] = {}
    for r in cand.itertuples(index=False):
        ts_code = r.ts_code
        existing = grouped.get(ts_code)
        score = rule_score(r.trigger, priors)
        record = {
            "ts_code": ts_code,
            "name": getattr(r, "name", None),
            "industry": getattr(r, "industry", None),
            "trigger_date": r.trigger_date,
            "close_t": r.close_t,
            "triggers": {r.trigger},
            "rule_score": score,
            "pct_chg": getattr(r, "pct_chg", None),
            "volume_ratio": getattr(r, "volume_ratio", None),
            "circ_mv": getattr(r, "circ_mv", None),
            "net_mf_ratio": getattr(r, "net_mf_ratio", None),
            "amount": getattr(r, "amount", None),
            "open_times": getattr(r, "open_times", None),
            "first_time": getattr(r, "first_time", None),
            "last_time": getattr(r, "last_time", None),
            "sector": getattr(r, "sector", None) if r.trigger == "T2_up" else None,
        }
        if existing is None:
            grouped[ts_code] = record
        else:
            existing["triggers"].add(r.trigger)
            existing["rule_score"] = max(existing["rule_score"], score)
            if record.get("sector") and not existing.get("sector"):
                existing["sector"] = record["sector"]

    rows = []
    for rec in grouped.values():
        rec["triggers"] = sorted(rec["triggers"])
        rows.append(rec)
    out = pd.DataFrame(rows).sort_values("rule_score", ascending=False).reset_index(drop=True)
    return out


def render_prior_summary(priors) -> list[dict[str, Any]]:
    rows = []
    for trigger in MVP_TRIGGERS:
        for outcome in ("ret_t1", "ret_t3", "ret_t5", "hit_zt_t1"):
            row = priors.get((trigger, outcome))
            if not row:
                continue
            rows.append(
                {
                    "trigger": trigger,
                    "outcome": outcome,
                    "n": row.get("n"),
                    "mean": row.get("mean"),
                    "lift": row.get("lift"),
                    "stable": row.get("stable"),
                    "flag": row.get("flag"),
                },
            )
    return rows


def build_llm_prompt(candidates: list[dict[str, Any]], priors_summary: list[dict[str, Any]], trade_date: str) -> tuple[str, str]:
    system = (
        "你是一名 A 股短线交易决策助手。\n"
        "约束:\n"
        "1. 候选名单是固定的,你只能在给定候选里重排和打标;不得新增或替换股票。\n"
        "2. 输出严格 JSON,字段固定,任何解释性自然语言只能放在 reason 字段里且 ≤ 30 字。\n"
        "3. confidence ∈ [0,1],对应 你认为该票 T+1 上涨概率。\n"
        "4. action ∈ {buy, watch, skip}。skip 必须给出 reason。\n"
        "5. 不要使用'强烈推荐''必涨'等绝对化措辞。"
    )
    user = {
        "trade_date": trade_date,
        "phase1_lift_priors": priors_summary,
        "candidates": candidates,
        "task": "对每个候选给出 {ts_code, rank, action, confidence, reason}。rank 从 1 开始,1=最优先。所有候选都要出现。",
        "output_schema": {
            "decisions": [
                {"ts_code": "string", "rank": "int", "action": "buy|watch|skip", "confidence": "float", "reason": "string"},
            ],
        },
    }
    return system, json.dumps(user, ensure_ascii=False, indent=2)


def call_deepseek(system: str, user: str) -> dict[str, Any] | None:
    api_key = (get_config("deepseek_key") or "").strip()
    if not api_key:
        print("[warn] deepseek_key empty (config.json / config.local.json / env), skipping LLM", file=sys.stderr)
        return None
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": 4096,
    }
    try:
        resp = requests.post(DEEPSEEK_ENDPOINT, headers=headers, json=payload, timeout=DEEPSEEK_TIMEOUT_SECONDS)
        resp.raise_for_status()
    except Exception as exc:
        print(f"[warn] deepseek call failed: {exc}", file=sys.stderr)
        return None
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
    except Exception as exc:
        print(f"[warn] deepseek response malformed: {exc}", file=sys.stderr)
        return None
    decisions = parsed.get("decisions")
    if not isinstance(decisions, list):
        print("[warn] deepseek response missing 'decisions' list", file=sys.stderr)
        return None
    return {"decisions": decisions, "usage": data.get("usage")}


def merge_llm_decisions(cand: pd.DataFrame, llm_payload: dict[str, Any] | None) -> pd.DataFrame:
    if llm_payload is None:
        cand["llm_rank"] = None
        cand["llm_action"] = None
        cand["llm_confidence"] = None
        cand["llm_reason"] = None
        cand["llm_source"] = "fallback_rule_only"
        return cand

    decisions = {str(d.get("ts_code", "")).strip(): d for d in llm_payload["decisions"] if d.get("ts_code")}
    ranks, actions, confs, reasons = [], [], [], []
    for ts in cand["ts_code"]:
        d = decisions.get(ts)
        if d is None:
            ranks.append(None)
            actions.append(None)
            confs.append(None)
            reasons.append(None)
            continue
        try:
            ranks.append(int(d.get("rank")) if d.get("rank") is not None else None)
        except Exception:
            ranks.append(None)
        actions.append(str(d.get("action")) if d.get("action") else None)
        try:
            confs.append(float(d.get("confidence")) if d.get("confidence") is not None else None)
        except Exception:
            confs.append(None)
        reasons.append(str(d.get("reason")) if d.get("reason") else None)
    cand["llm_rank"] = ranks
    cand["llm_action"] = actions
    cand["llm_confidence"] = confs
    cand["llm_reason"] = reasons
    cand["llm_source"] = DEEPSEEK_MODEL
    return cand


def normalize_for_json(value):
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if pd.isna(value):
        return None
    if isinstance(value, set):
        return sorted(value)
    return value


def cand_to_jsonl_records(cand: pd.DataFrame, trade_date: str, run_stamp: str) -> list[dict[str, Any]]:
    records = []
    for r in cand.itertuples(index=False):
        rec = {
            "run_stamp": run_stamp,
            "trade_date": trade_date,
            "ts_code": r.ts_code,
            "name": normalize_for_json(getattr(r, "name", None)),
            "industry": normalize_for_json(getattr(r, "industry", None)),
            "triggers": list(getattr(r, "triggers", []) or []),
            "rule_score": normalize_for_json(r.rule_score),
            "close_t": normalize_for_json(r.close_t),
            "evidence": {
                "pct_chg": normalize_for_json(r.pct_chg),
                "volume_ratio": normalize_for_json(r.volume_ratio),
                "circ_mv": normalize_for_json(r.circ_mv),
                "net_mf_ratio": normalize_for_json(r.net_mf_ratio),
                "amount": normalize_for_json(r.amount),
                "open_times": normalize_for_json(r.open_times),
                "first_time": normalize_for_json(r.first_time),
                "last_time": normalize_for_json(r.last_time),
                "sector": normalize_for_json(r.sector),
            },
            "llm": {
                "source": normalize_for_json(r.llm_source),
                "rank": normalize_for_json(r.llm_rank),
                "action": normalize_for_json(r.llm_action),
                "confidence": normalize_for_json(r.llm_confidence),
                "reason": normalize_for_json(r.llm_reason),
            },
            "outcomes": {"ret_t1": None, "ret_t3": None, "ret_t5": None, "hit_zt_t1": None},
        }
        records.append(rec)
    return records


def render_markdown(records: list[dict[str, Any]], trade_date: str, priors_summary: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    lines.append(f"# 日终决策简报 {trade_date}")
    lines.append("")
    lines.append(f"- 候选总数: {len(records)}")
    lines.append(f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"- 模型: {records[0]['llm']['source'] if records else 'n/a'}")
    lines.append("")
    lines.append("## Phase 1 先验 (ret_t1 / hit_zt_t1)")
    lines.append("")
    lines.append("trigger | outcome | n | lift | stable | flag")
    lines.append("--- | --- | ---: | ---: | --- | ---")
    for row in priors_summary:
        if row["outcome"] not in ("ret_t1", "hit_zt_t1"):
            continue
        lift = row["lift"]
        lift_str = "-" if lift is None else f"{lift * 100:+.1f}%"
        lines.append(f"{row['trigger']} | {row['outcome']} | {row['n']} | {lift_str} | {row['stable']} | {row['flag']}")
    lines.append("")

    sorted_records = sorted(
        records,
        key=lambda x: (
            x["llm"]["rank"] if x["llm"]["rank"] is not None else 9999,
            -(x["rule_score"] or 0.0),
        ),
    )
    lines.append("## 候选 (按 LLM 排名,fallback rule_score)")
    lines.append("")
    lines.append(
        "rank | ts_code | name | triggers | action | conf | rule_score | pct_chg | vol_r | amt(万) | open_t | sector | reason",
    )
    lines.append(
        "---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---",
    )
    for i, rec in enumerate(sorted_records, start=1):
        llm = rec["llm"]
        ev = rec["evidence"]
        rank_str = llm["rank"] if llm["rank"] is not None else f"r{i}"
        pct = ev["pct_chg"]
        vr = ev["volume_ratio"]
        amt = ev["amount"]
        ot = ev["open_times"]
        sec = ev["sector"] or ""
        lines.append(
            " | ".join(
                [
                    str(rank_str),
                    rec["ts_code"],
                    str(rec["name"] or ""),
                    "+".join(rec["triggers"]),
                    str(llm["action"] or "-"),
                    f"{llm['confidence']:.2f}" if llm["confidence"] is not None else "-",
                    f"{rec['rule_score']:.2f}" if rec["rule_score"] is not None else "-",
                    f"{pct:+.1f}%" if pct is not None else "-",
                    f"{vr:.1f}" if vr is not None else "-",
                    f"{amt/10:.0f}" if amt is not None else "-",
                    f"{int(ot)}" if ot is not None else "-",
                    sec,
                    str(llm["reason"] or "-"),
                ],
            ),
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    args = parse_args()
    trade_date = bt.normalize_date_text(args.date)

    lift_path = Path(args.lift_report) if args.lift_report else find_latest_lift_report()
    print(f"[info] lift report: {lift_path}")
    priors = load_lift_priors(lift_path)
    priors_summary = render_prior_summary(priors)

    cand = build_candidate_frame(trade_date, MVP_TRIGGERS)
    if cand.empty:
        print(f"[info] no triggers fired on {trade_date}")
        return

    cand = collapse_per_stock(cand, priors)
    cand = cand.head(args.max_candidates).copy()
    print(f"[info] {len(cand)} candidates after rule-score filter (cap={args.max_candidates})")

    if args.no_llm:
        cand = merge_llm_decisions(cand, None)
    else:
        def safe_float(v, fmt):
            if v is None or (isinstance(v, float) and math.isnan(v)):
                return None
            try:
                return float(f"{v:{fmt}}")
            except Exception:
                return None

        def safe_int(v):
            if v is None or (isinstance(v, float) and math.isnan(v)):
                return None
            try:
                return int(v)
            except Exception:
                return None

        llm_input_records = []
        for r in cand.itertuples(index=False):
            llm_input_records.append(
                {
                    "ts_code": r.ts_code,
                    "name": r.name if isinstance(r.name, str) else None,
                    "industry": r.industry if isinstance(r.industry, str) else None,
                    "triggers": list(r.triggers),
                    "rule_score": safe_float(r.rule_score, ".4f"),
                    "pct_chg": safe_float(r.pct_chg, ".2f"),
                    "volume_ratio": safe_float(r.volume_ratio, ".2f"),
                    "amount_wan": safe_float((r.amount / 10) if r.amount is not None and not (isinstance(r.amount, float) and math.isnan(r.amount)) else None, ".0f"),
                    "circ_mv_yi": safe_float((r.circ_mv / 10000) if r.circ_mv is not None and not (isinstance(r.circ_mv, float) and math.isnan(r.circ_mv)) else None, ".1f"),
                    "net_mf_ratio_pct": safe_float((r.net_mf_ratio * 100) if r.net_mf_ratio is not None and not (isinstance(r.net_mf_ratio, float) and math.isnan(r.net_mf_ratio)) else None, ".2f"),
                    "open_times": safe_int(r.open_times),
                    "first_time": r.first_time if isinstance(r.first_time, str) else None,
                    "last_time": r.last_time if isinstance(r.last_time, str) else None,
                    "sector": r.sector if isinstance(r.sector, str) else None,
                },
            )
        system, user = build_llm_prompt(llm_input_records, priors_summary, trade_date)
        llm_payload = call_deepseek(system, user)
        cand = merge_llm_decisions(cand, llm_payload)

    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    records = cand_to_jsonl_records(cand, trade_date, run_stamp)

    BRIEF_DIR.mkdir(parents=True, exist_ok=True)
    jsonl_path = BRIEF_DIR / f"daily_brief_{trade_date}_{run_stamp}.jsonl"
    md_path = BRIEF_DIR / f"daily_brief_{trade_date}_{run_stamp}.md"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    md_path.write_text(render_markdown(records, trade_date, priors_summary), encoding="utf-8")
    print(f"[done] jsonl={jsonl_path}")
    print(f"[done] md={md_path}")


if __name__ == "__main__":
    main()
