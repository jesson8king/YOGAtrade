#!/usr/bin/env python3
"""
yoga_evolution.py — YOGA V17.1 自进化引擎（含成功案例正向学习）

每周自动运行：
  1. 扫描近 N 天信号追踪数据
  2. 提取 WRONG_REJECT / MISSED_OPPORTUNITY 案例
  3. 回测这些案例的 Alpha 因子，挖掘共性特征
  4. 生成/更新 evolution_rules.json（动态修正规则）
  5. 下次 Brain 运行时自动加载这些规则

版本：V13.5
"""

import os
import sys
import json
import glob
import logging
from datetime import datetime, timedelta
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(__file__))

logger = logging.getLogger("Evolution")
MODULE = "Evolution"

# ══════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════
TRACK_DIR    = os.path.join(os.path.dirname(__file__), "track")
RULES_FILE   = os.path.join(TRACK_DIR, "evolution_rules.json")
REPORT_DIR   = os.path.join(os.path.dirname(__file__), "output")
LOOKBACK_DAYS = 14  # 扫描最近 14 天

# 最小案例数阈值：至少要有 N 个案例才生成规则
MIN_CASES_FOR_RULE = 2

def log(msg, module=MODULE):
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}")


# ══════════════════════════════════════════════════════
# Step 1: 扫描信号追踪数据
# ══════════════════════════════════════════════════════
def load_tracking_signals(lookback_days=LOOKBACK_DAYS):
    """加载近 N 天的信号追踪数据"""
    files = sorted(glob.glob(os.path.join(TRACK_DIR, "signal_tracking_*.json")))
    if not files:
        return []

    cutoff = (datetime.now() - timedelta(days=lookback_days)).strftime("%Y%m%d")
    all_signals = []

    for f in files:
        try:
            basename = os.path.basename(f)
            date_str = basename.replace("signal_tracking_", "").replace(".json", "")
            if date_str < cutoff:
                continue
            data = json.load(open(f))
            for sig in data.get("signals", []):
                sig["_tracking_date"] = date_str
                all_signals.append(sig)
        except Exception:
            continue

    return all_signals


# ══════════════════════════════════════════════════════
# Step 2: 提取误判案例
# ══════════════════════════════════════════════════════
def extract_wrong_cases(signals):
    """提取 WRONG_REJECT 和 MISSED_OPPORTUNITY"""
    wrong = []
    for s in signals:
        status = s.get("tracking_status", "")
        if status in ("WRONG_REJECT", "MISSED_OPPORTUNITY"):
            wrong.append(s)
    return wrong


def extract_correct_cases(signals):
    """提取正确决策案例（用于对比）"""
    correct = []
    for s in signals:
        status = s.get("tracking_status", "")
        if status in ("CORRECT_REJECT", "STRENGTHENED", "ON_TRACK"):
            correct.append(s)
    return correct


def extract_success_cases(signals):
    """[V17.1] 提取成功 BUY 案例（STRENGTHENED/ON_TRACK）用于正向学习"""
    success = []
    for s in signals:
        status = s.get("tracking_status", "")
        action = s.get("action", "")
        if status in ("STRENGTHENED", "ON_TRACK") and action == "BUY":
            success.append(s)
    return success


# ══════════════════════════════════════════════════════
# Step 3: Alpha 因子回测误判案例
# ══════════════════════════════════════════════════════
def backtest_alpha_for_case(ts_code, signal_date, pro=None):
    """对单个案例回测 Alpha 因子，返回极端因子列表"""
    try:
        from factor_backtest.alpha_factors import compute_alpha_factors, ALPHA_FACTORS
        import pandas as pd

        if pro is None:
            return []

        end_date = signal_date
        start_dt = datetime.strptime(signal_date, "%Y%m%d") - timedelta(days=200)
        start_date = start_dt.strftime("%Y%m%d")

        df = pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date)
        if df is None or len(df) < 60:
            return []

        df = df.sort_values("trade_date").reset_index(drop=True)
        factors = compute_alpha_factors(df)
        current = factors.iloc[-1]
        history = factors.iloc[:-1]

        extremes = []
        for f in ALPHA_FACTORS:
            name = f["name"]
            val = current[name]
            if pd.isna(val):
                continue
            col = history[name].dropna()
            if len(col) < 20:
                continue
            p5 = col.quantile(0.05)
            p95 = col.quantile(0.95)
            p10 = col.quantile(0.10)
            p90 = col.quantile(0.90)

            if val <= p5:
                extremes.append({"factor": name, "value": round(float(val), 4),
                                 "direction": "low", "percentile": "P5"})
            elif val >= p95:
                extremes.append({"factor": name, "value": round(float(val), 4),
                                 "direction": "high", "percentile": "P95"})
            elif val <= p10:
                extremes.append({"factor": name, "value": round(float(val), 4),
                                 "direction": "low", "percentile": "P10"})
            elif val >= p90:
                extremes.append({"factor": name, "value": round(float(val), 4),
                                 "direction": "high", "percentile": "P90"})

        return extremes
    except Exception as e:
        logger.warning(f"Alpha回测失败 {ts_code} {signal_date}: {e}")
        return []


# ══════════════════════════════════════════════════════
# Step 4: 挖掘共性特征 → 生成规则
# ══════════════════════════════════════════════════════
def mine_patterns(wrong_cases, pro=None):
    """挖掘误判案例的因子共性"""
    log(f"🔬 分析 {len(wrong_cases)} 个误判案例的 Alpha 因子...", MODULE)

    # 去重（同一股票同一天只算一次）
    seen = set()
    unique_cases = []
    for c in wrong_cases:
        key = f"{c.get('ts_code', '')}_{c.get('date', '')}"
        if key not in seen:
            seen.add(key)
            unique_cases.append(c)

    # 回测每个案例
    all_extremes = []
    case_details = []
    for c in unique_cases:
        ts_code = c.get("ts_code", "")
        sig_date = c.get("date", "")
        name = c.get("name", "?")
        ret = c.get("tracking", {}).get("total_return_pct", 0)

        log(f"  📊 {name} ({ts_code}) {sig_date} | +{ret}%")

        extremes = backtest_alpha_for_case(ts_code, sig_date, pro)
        if extremes:
            all_extremes.extend(extremes)
            case_details.append({
                "ts_code": ts_code,
                "name": name,
                "date": sig_date,
                "return_pct": ret,
                "status": c.get("tracking_status", ""),
                "extremes": extremes,
            })
            log(f"    → {len(extremes)} 个极端因子")
        else:
            log(f"    → 无极端因子")

        import time; time.sleep(0.5)

    # 统计因子出现频率
    factor_freq = Counter()
    factor_direction = defaultdict(Counter)
    for e in all_extremes:
        key = f"{e['factor']}_{e['direction']}"
        factor_freq[key] += 1
        factor_direction[e['factor']][e['direction']] += 1

    return factor_freq, case_details


def generate_rules(factor_freq, case_details, total_wrong):
    """基于频率分析生成动态修正规则"""
    rules = []

    # 出现频率 >= MIN_CASES_FOR_RULE 的因子组合
    frequent = {k: v for k, v in factor_freq.items() if v >= MIN_CASES_FOR_RULE}

    if not frequent:
        log("  ℹ️ 未发现频率足够高的共性特征", MODULE)
        return rules

    log(f"  🧬 发现 {len(frequent)} 个高频因子特征:", MODULE)
    for k, v in sorted(frequent.items(), key=lambda x: -x[1]):
        factor, direction = k.rsplit("_", 1)
        ratio = v / max(total_wrong, 1)
        log(f"    {factor} ({direction}): {v}/{total_wrong} 案例 ({ratio:.0%})")

        # 生成规则
        rules.append({
            "factor": factor,
            "direction": direction,
            "frequency": v,
            "total_cases": total_wrong,
            "hit_rate": round(ratio, 2),
            "bear_adj": -1 if direction == "low" else 0,
            "note": f"在{v}/{total_wrong}个误判案例中出现{direction}极端值",
            "auto_generated": True,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })

    return rules


def generate_success_rules(factor_freq, case_details, total_success):
    """[V17.1] 基于成功案例因子共性生成正向加分规则"""
    rules = []
    frequent = {k: v for k, v in factor_freq.items() if v >= MIN_CASES_FOR_RULE}
    if not frequent:
        log("  info: 成功案例无高频因子共性", MODULE)
        return rules

    log(f"  trophy: 发现 {len(frequent)} 个成功高频因子:", MODULE)
    for k, v in sorted(frequent.items(), key=lambda x: -x[1]):
        factor, direction = k.rsplit("_", 1)
        ratio = v / max(total_success, 1)
        log(f"    check: {factor} ({direction}): {v}/{total_success} ({ratio:.0%})")
        rules.append({
            "factor": factor,
            "direction": direction,
            "frequency": v,
            "total_cases": total_success,
            "hit_rate": round(ratio, 2),
            "boost_adj": -1,
            "note": f"V17.1: {v}/{total_success}个成功BUY中出现{direction}极端值",
            "auto_generated": True,
            "generated_at": __import__('datetime').datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
    return rules


# ══════════════════════════════════════════════════════
# Step 5: 保存规则 + 生成报告
# ══════════════════════════════════════════════════════
def save_rules(rules, case_details, stats, success_rules=None, success_details=None):
    """保存进化规则到 JSON (含V17.1成功规则)"""
    output = {
        "version": "V17.1",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "lookback_days": LOOKBACK_DAYS,
        "stats": stats,
        "rules": rules,
        "case_details": case_details,
        "success_rules": success_rules or [],
        "success_details": success_details or [],
    }

    os.makedirs(os.path.dirname(RULES_FILE), exist_ok=True)
    with open(RULES_FILE, "w") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    log(f"💾 进化规则已保存: {RULES_FILE}", MODULE)
    log(f"   规则数: {len(rules)} | 案例数: {len(case_details)}", MODULE)


def generate_report(rules, case_details, stats, hunter_stats=None, risk_stats=None, success_rules=None, success_details=None):
    """生成人类可读的进化报告"""
    today = datetime.now().strftime("%Y%m%d")
    report_file = os.path.join(REPORT_DIR, f"evolution_report_{today}.txt")

    lines = []
    lines.append("=" * 60)
    lines.append(f"  YOGA V13.5 自进化报告 | {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("=" * 60)
    lines.append(f"\n📊 校准统计 (近{LOOKBACK_DAYS}天):")
    for k, v in stats.items():
        lines.append(f"  {k}: {v}")

    if case_details:
        lines.append(f"\n❌ 误判案例分析 ({len(case_details)}只):")
        for c in case_details:
            lines.append(f"\n  {c['name']} ({c['ts_code']}) {c['date']}")
            lines.append(f"    状态: {c['status']} | 涨幅: +{c['return_pct']}%")
            if c.get("extremes"):
                lines.append(f"    极端因子:")
                for e in c["extremes"]:
                    lines.append(f"      {e['factor']} = {e['value']} ({e['direction']} {e['percentile']})")

    if rules:
        lines.append(f"\n🧬 自动生成规则 ({len(rules)}条):")
        for r in rules:
            lines.append(f"  [{r['factor']}] {r['direction']} | "
                         f"命中{r['frequency']}/{r['total_cases']} ({r['hit_rate']:.0%}) | "
                         f"bear修正: {r['bear_adj']:+d}")
    else:
        lines.append("\n✅ 未发现需要新规则的系统性偏差")

    # [V17.1] 成功案例段
    if success_details:
        lines.append(f"\n\U0001f3c6 成功案例分析 ({len(success_details)}只):\n")
        for cd in (success_details or []):
            lines.append(f"  {cd.get('name','?')} ({cd['ts_code']}) {cd['date']}")
            lines.append(f"    状态: {cd['status']}")
            if cd.get("extremes"):
                lines.append("    极端因子:")
                for e in cd["extremes"]:
                    lines.append(f"      {e['factor']} = {e['value']} ({e['direction']} {e['percentile']})")
            lines.append("")

    if success_rules:
        lines.append(f"\n\U0001f3c6 成功正向规则 ({len(success_rules)}条):")
        for r in (success_rules or []):
            lines.append(f"  [{r['factor']}] {r['direction']} | "
                         f"命中{r['frequency']}/{r['total_cases']} ({r['hit_rate']:.0%}) | "
                         f"boost: bear{r['boost_adj']:+d}")

    lines.append(f"\n{'=' * 60}")

    os.makedirs(os.path.dirname(report_file), exist_ok=True)
    with open(report_file, "w") as f:
        f.write("\n".join(lines))
    log(f"📝 进化报告: {report_file}", MODULE)


# ══════════════════════════════════════════════════════
# 供 Brain 调用：加载进化规则
# ══════════════════════════════════════════════════════
def load_evolution_rules():
    """Brain 调用：加载已生成的进化规则"""
    if not os.path.exists(RULES_FILE):
        return []
    try:
        data = json.load(open(RULES_FILE))
        return data.get("rules", [])
    except Exception:
        return []


def get_evolution_bear_adjustment(alpha_warning_text):
    """
    Brain 调用：基于进化规则计算 bear_score 修正

    扫描 alpha_warning 文本中是否包含进化规则关注的因子，
    如果匹配则返回修正值。
    """
    rules = load_evolution_rules()
    if not rules or not alpha_warning_text:
        return 0

    total_adj = 0
    for rule in rules:
        factor = rule.get("factor", "")
        direction = rule.get("direction", "")
        bear_adj = rule.get("bear_adj", 0)

        if factor in alpha_warning_text:
            if direction == "low" and ("偏低" in alpha_warning_text or "超卖" in alpha_warning_text):
                total_adj += bear_adj
            elif direction == "high" and ("偏高" in alpha_warning_text):
                total_adj += bear_adj

    # 限制修正幅度
    return max(-3, min(2, total_adj))


# ══════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════
def run_evolution(lookback_days=LOOKBACK_DAYS, test_mode=False):
    """主流程：自进化分析"""
    log("=" * 55, MODULE)
    log(f"🧬 [Evolution V2.0] 自进化引擎 | {datetime.now().strftime('%Y-%m-%d')}", MODULE)
    log("=" * 55, MODULE)

    # 1. 加载信号
    signals = load_tracking_signals(lookback_days)
    if not signals:
        log("ℹ️ 无信号追踪数据", MODULE)
        return {"status": "no_data"}

    log(f"📡 加载 {len(signals)} 条信号 (近{lookback_days}天)")

    # 2. 提取误判
    wrong = extract_wrong_cases(signals)
    correct = extract_correct_cases(signals)

    total = len(signals)
    n_wrong = len(wrong)
    n_correct = len(correct)

    stats = {
        "total_signals": total,
        "wrong_reject": len([w for w in wrong if w.get("tracking_status") == "WRONG_REJECT"]),
        "missed_opportunity": len([w for w in wrong if w.get("tracking_status") == "MISSED_OPPORTUNITY"]),
        "correct_reject": len([c for c in correct if c.get("tracking_status") == "CORRECT_REJECT"]),
        "correct_buy": len([c for c in correct if c.get("tracking_status") in ("STRENGTHENED", "ON_TRACK")]),
        "accuracy_pct": round(n_correct / max(n_correct + n_wrong, 1) * 100, 1),
    }
    log(f"\n📊 校准: 正确{n_correct} | 误判{n_wrong} | 准确率{stats['accuracy_pct']}%")

    if not wrong:
        log("✅ 无误判案例，系统表现良好！", MODULE)
        # [V17.1] 即使无误判也分析成功案例
        success = extract_success_cases(signals)
        success_rules = []
        success_details = []
        if success:
            log(f"✅ 成功案例分析 ({len(success)}条 BUY->成功):")
            _pro = None
            if not test_mode:
                try:
                    import tushare as ts
                    config = json.load(open(os.path.join(os.path.dirname(__file__), "config.json")))
                    ts.set_token(config.get("tushare_token", ""))
                    _pro = ts.pro_api(config.get("tushare_token", ""))
                except Exception:
                    pass
            sf, success_details = mine_patterns(success, _pro)
            us = len(set(f"{w.get('ts_code','')}_{w.get('date','')}" for w in success))
            success_rules = generate_success_rules(sf, success_details, us)
            stats["success_buy"] = len(success)
            stats["success_rules_count"] = len(success_rules)
        save_rules([], [], stats, success_rules=success_rules, success_details=success_details)
        generate_report([], [], stats, success_rules=success_rules, success_details=success_details)
        return {"status": "no_errors", "stats": stats}

    # 3. 初始化 Tushare（用于回测）
    pro = None
    if not test_mode:
        try:
            import tushare as ts
            config = json.load(open(os.path.join(os.path.dirname(__file__), "config.json")))
            token = config.get("tushare_token", "")
            # 优先使用外部代理（与 Brain 一致）
            TUSHARE_URL = "http://api.tushare.pro"
            ts.set_token(token)
            pro = ts.pro_api(token)
            pro._DataApi__token = token
            # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = TUSHARE_URL
            log(f"📡 Tushare 已初始化 ({TUSHARE_URL})")
        except Exception as e:
            log(f"⚠️ Tushare 初始化失败: {e}")

    # 4. 挖掘误判共性
    factor_freq, case_details = mine_patterns(wrong, pro)

    # 5. 生成误判修正规则
    unique_wrong = len(set(f"{w.get('ts_code','')}_{w.get('date','')}" for w in wrong))
    rules = generate_rules(factor_freq, case_details, unique_wrong)

    # [V17.1] 6. 成功案例正向学习
    success = extract_success_cases(signals)
    success_rules = []
    success_details = []
    if success:
        log(f"\n\u2705 成功案例分析 ({len(success)}条 BUY->STRENGTHENED/ON_TRACK):")
        success_factor_freq, success_details = mine_patterns(success, pro)
        unique_success = len(set(f"{w.get('ts_code','')}_{w.get('date','')}" for w in success))
        success_rules = generate_success_rules(success_factor_freq, success_details, unique_success)
        log(f"  \U0001f3c6 成功规则: {len(success_rules)}条")
    else:
        log("  \u2139\ufe0f 无 BUY->成功 案例")

    stats["success_buy"] = len(success)
    stats["success_rules_count"] = len(success_rules)

    # 7. 保存(含成功规则)
    save_rules(rules, case_details, stats, success_rules=success_rules, success_details=success_details)
    generate_report(rules, case_details, stats, success_rules=success_rules, success_details=success_details)

    log(f"\n{'=' * 55}")
    log(f"🧬 进化完成: {len(rules)} 条新规则 | {len(case_details)} 个案例分析")
    log(f"{'=' * 55}")

    # [V16.0] Hunter signal tracking + Risk alert validation
    hunter_stats = {}
    risk_stats = {}
    try:
        from jaeger_signal_tracker import track_hunter_signals, track_risk_alerts
        hunter_stats = track_hunter_signals() or {}
        risk_stats = track_risk_alerts() or {}
        
        h_total = hunter_stats.get("total_signals", 0)
        h_wr = hunter_stats.get("win_rate_pct", 0)
        r_total = risk_stats.get("total_alerts", 0)
        r_acc = risk_stats.get("accuracy_pct", 0)
        
        if h_total > 0:
            log(f"  \U0001f3af [V16.0] Hunter: {h_total} signals, win_rate={h_wr}%")
        if r_total > 0:
            log(f"  \U0001f6e1 [V16.0] Risk: {r_total} alerts, accuracy={r_acc}%")
    except Exception as e:
        log(f"  \u26a0\ufe0f [V16.0] Hunter/Risk tracking error: {e}")

    return {
        "status": "ok",
        "stats": stats,
        "rules_count": len(rules),
        "cases_analyzed": len(case_details),
        "hunter_stats": hunter_stats,
        "risk_stats": risk_stats,
    }



# ──────────────────────────────────────────────────
# [V17.4-P0] 绩效驱动的赢家分析
# 将 performance.py 的盈亏数据接入自进化闭环
# ──────────────────────────────────────────────────

def analyze_winners_from_performance(min_t1_pnl: float = 2.0) -> dict:
    """
    从 performance_YYYYMMDD.json 中提取高收益信号，
    统计共性特征，输出 performance_winners_summary
    
    Args:
        min_t1_pnl: T+1盈利门槛（百分比），超过此值视为赢家
    
    Returns:
        dict: 赢家分析摘要，供 run_evolution() 调用
    """
    import glob, os, json
    TRACK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "track")
    
    winners = []
    losers = []
    
    pattern = os.path.join(TRACK_PATH, "performance_*.json")
    files = sorted(glob.glob(pattern))
    files = [f for f in files if "stats" not in f]
    
    for fpath in files:
        try:
            with open(fpath) as f:
                data = json.load(f)
            for r in data.get("records", []):
                t1 = r.get("t1_pnl_pct")
                if t1 is None:
                    continue
                entry = {
                    "ts_code": r.get("ts_code", ""),
                    "name": r.get("name", ""),
                    "action": r.get("action", ""),
                    "confidence": r.get("confidence", 0),
                    "signal_date": r.get("signal_date", ""),
                    "t1_pnl_pct": t1,
                    "t3_pnl_pct": r.get("t3_pnl_pct"),
                }
                if t1 >= min_t1_pnl:
                    winners.append(entry)
                elif t1 < -2.0:
                    losers.append(entry)
        except Exception:
            continue
    
    if not winners:
        return {"status": "no_winners", "winners": [], "losers": []}
    
    # 统计赢家置信度分布
    confidence_dist = {}
    for w in winners:
        conf = str(w.get("confidence", 0))
        confidence_dist[conf] = confidence_dist.get(conf, 0) + 1
    
    # 计算平均收益
    avg_winner_t1 = sum(w["t1_pnl_pct"] for w in winners) / len(winners)
    avg_loser_t1 = sum(l["t1_pnl_pct"] for l in losers) / max(len(losers), 1)
    
    summary = {
        "status": "ok",
        "total_signals_tracked": len(winners) + len(losers),
        "winner_count": len(winners),
        "loser_count": len(losers),
        "avg_winner_t1_pnl": round(avg_winner_t1, 2),
        "avg_loser_t1_pnl": round(avg_loser_t1, 2),
        "confidence_of_winners": confidence_dist,
        "winners_sample": winners[:5],  # 前5个赢家样本
        "losers_sample": losers[:3],    # 前3个亏家样本
    }
    
    log(f"  📊 [V17.4 PerfAnalysis] 赢家{len(winners)}只(T1≥{min_t1_pnl}%) | "
        f"亏家{len(losers)}只 | 赢家均值{avg_winner_t1:+.2f}%", module="Evolution")
    
    # 写入摘要供其他模块读取
    out_file = os.path.join(TRACK_PATH, "perf_winners_summary.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    
    return summary


def get_perf_context_for_brain() -> str:
    """
    读取 perf_winners_summary.json，生成供 Brain 注入的绩效上下文
    （比 performance_stats 更详细，包含置信度分布）
    """
    import os, json
    TRACK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "track")
    summary_file = os.path.join(TRACK_PATH, "perf_winners_summary.json")
    stats_file = os.path.join(TRACK_PATH, "performance_stats.json")
    
    lines = []
    
    # 优先读详细摘要
    if os.path.exists(summary_file):
        try:
            with open(summary_file) as f:
                s = json.load(f)
            if s.get("status") == "ok":
                lines.append(f"[绩效分析] 跟踪{s['total_signals_tracked']}个信号")
                lines.append(f"  赢家(T1≥2%): {s['winner_count']}只, 均值{s['avg_winner_t1_pnl']:+.2f}%")
                lines.append(f"  亏家(T1<-2%): {s['loser_count']}只, 均值{s['avg_loser_t1_pnl']:+.2f}%")
                conf = s.get("confidence_of_winners", {})
                if conf:
                    conf_str = " | ".join(f"置信={k}:{v}次" for k, v in sorted(conf.items(), key=lambda x: -x[1])[:3])
                    lines.append(f"  赢家置信度分布: {conf_str}")
        except Exception:
            pass
    
    # fallback 到基础统计
    if not lines and os.path.exists(stats_file):
        try:
            with open(stats_file) as f:
                stats = json.load(f)
            wr = stats.get("overall_win_rate", 0)
            tracked = stats.get("tracked_signals", 0)
            lines.append(f"[绩效] 近期{tracked}信号 | 总胜率{wr}%")
        except Exception:
            pass
    
    return "\n".join(lines)

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="YOGA V17.1 自进化引擎（含成功学习）")
    parser.add_argument("--lookback", type=int, default=LOOKBACK_DAYS, help="回看天数")
    parser.add_argument("--test", action="store_true", help="测试模式(不调用Tushare)")
    args = parser.parse_args()
    run_evolution(lookback_days=args.lookback, test_mode=args.test)
