#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 jaeger_judgement_backtest.py — AI 判断盘后回测验证 (V24)
============================================================
职责：
  盘后（18:30）自动运行，对当日/昨日的 AI 判断进行回测验证：
  1. 读取 judgement_log_{date}.jsonl 中的判断记录
  2. 获取判断后的实际价格走势（通过 Tushare/relay）
  3. 计算最大回撤、最大涨幅、T0收盘价
  4. 判断 AI 判决是否正确
  5. 回填到 JSONL 记录中

判断正确性的逻辑：
  - AI 说 "继续持仓/加仓" → 判断后价格未跌破止损 = 正确
  - AI 说 "减仓/清仓"      → 判断后价格确实下跌 > 1% = 正确
  - AI 说 "警惕观察"        → 不计入胜率（中性判断）

调度方式：
  yoga_scheduler.py 中 18:30 调用:
    python3 jaeger_judgement_backtest.py

也可手动运行：
  python3 jaeger_judgement_backtest.py [日期]
  python3 jaeger_judgement_backtest.py 20260424
  python3 jaeger_judgement_backtest.py stats          # 查看统计
  python3 jaeger_judgement_backtest.py stats 20260424  # 查看指定日期统计
============================================================
"""

import json
import sys
import re
import datetime
import logging
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [BackTest] %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger("yoga.judgement_backtest")

try:
    from jaeger_judgement_logger import read_judgements, update_backtest, get_stats
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from jaeger_judgement_logger import read_judgements, update_backtest, get_stats

# Tushare 获取收盘数据
try:
    from jaeger_core import safe_read_json
    CONFIG = safe_read_json(str(Path(__file__).parent / "config.json")) or {}
except Exception:
    CONFIG = {}


def _get_tushare_close(ts_code: str, trade_date: str) -> dict:
    """
    通过 Tushare 获取指定日期的收盘数据。

    Returns:
        {"close": 18.30, "high": 18.80, "low": 17.90, "open": 18.50}
        或 None
    """
    try:
        import tushare as ts
        token = CONFIG.get("tushare_token", "")
        if not token:
            logger.warning("未配置 tushare_token")
            return None
        pro = ts.pro_api(token)
        df = pro.daily(ts_code=ts_code, trade_date=trade_date)
        if df.empty:
            return None
        row = df.iloc[0]
        return {
            "close": float(row["close"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "open": float(row["open"]),
        }
    except Exception as e:
        logger.error(f"Tushare 获取 {ts_code} {trade_date} 失败: {e}")
        return None


def _classify_verdict(ai_verdict: str) -> str:
    """
    从 AI 判决文本中提取操作方向。

    Returns:
        "HOLD" | "BUY" | "SELL" | "ALERT" | "UNKNOWN"
    """
    text = ai_verdict.lower() if ai_verdict else ""

    # 卖出信号
    sell_kw = ["清仓", "减仓", "离场", "卖出", "止损", "撤退", "出局", "❌", "🔻"]
    for kw in sell_kw:
        if kw in ai_verdict:
            return "SELL"

    # 买入信号
    buy_kw = ["加仓", "买入", "介入", "建仓"]
    for kw in buy_kw:
        if kw in ai_verdict:
            return "BUY"

    # 持仓信号
    hold_kw = ["持仓", "持有", "不动", "✅"]
    for kw in hold_kw:
        if kw in ai_verdict:
            return "HOLD"

    # 观望信号
    alert_kw = ["警惕", "观察", "观望", "注意", "⚠️"]
    for kw in alert_kw:
        if kw in ai_verdict:
            return "ALERT"

    return "UNKNOWN"


def _judge_correctness(
    verdict_class: str,
    price_at_judge: float,
    t0_close: float,
    t0_high: float,
    t0_low: float,
    stop_loss: float = 0,
) -> dict:
    """
    判断 AI 判决是否正确。

    Returns:
        {
            "verdict_class": "HOLD",
            "verdict_correct": True/False/None,
            "score": 0.0-1.0,
            "reason": "说明"
        }
    """
    if verdict_class == "UNKNOWN":
        return {"verdict_class": "UNKNOWN", "verdict_correct": None,
                "score": 0, "reason": "无法解析AI判决方向"}

    if verdict_class == "ALERT":
        return {"verdict_class": "ALERT", "verdict_correct": None,
                "score": 0.5, "reason": "中性观望，不计入胜率"}

    # 判断后到收盘的价格变化
    price_change_pct = (t0_close - price_at_judge) / price_at_judge * 100
    max_dd_pct = (t0_low - price_at_judge) / price_at_judge * 100
    max_gain_pct = (t0_high - price_at_judge) / price_at_judge * 100

    if verdict_class == "HOLD" or verdict_class == "BUY":
        # AI 说持仓/加仓 → 价格没跌破止损且收盘未大幅下跌 = 正确
        if stop_loss > 0 and t0_low <= stop_loss:
            correct = False
            reason = f"触及止损{stop_loss:.2f}(低点{t0_low:.2f})，持仓判断错误"
            score = 0.0
        elif price_change_pct < -2.0:
            correct = False
            reason = f"收盘跌{price_change_pct:.1f}%，持仓判断不佳"
            score = 0.2
        elif price_change_pct < -0.5:
            correct = None  # 模糊区间
            reason = f"收盘跌{price_change_pct:.1f}%，结果中性"
            score = 0.4
        else:
            correct = True
            reason = f"收盘{price_change_pct:+.1f}%，持仓判断正确"
            score = min(1.0, 0.6 + max_gain_pct / 10)

    elif verdict_class == "SELL":
        # AI 说减仓/清仓 → 判断后价格确实下跌 = 正确
        if price_change_pct < -1.0:
            correct = True
            reason = f"收盘跌{price_change_pct:.1f}%，减仓判断正确"
            score = min(1.0, 0.6 + abs(price_change_pct) / 10)
        elif price_change_pct > 1.5:
            correct = False
            reason = f"收盘涨{price_change_pct:.1f}%，减仓判断错误（踏空）"
            score = 0.1
        else:
            correct = None  # 模糊区间
            reason = f"收盘{price_change_pct:+.1f}%，结果中性"
            score = 0.4
    else:
        correct = None
        reason = "未知分类"
        score = 0.5

    return {
        "verdict_class": verdict_class,
        "verdict_correct": correct,
        "score": round(score, 2),
        "reason": reason,
    }


def backtest_day(date_str: str = None):
    """
    对指定日期的所有 AI 判断进行回测。
    """
    if not date_str:
        date_str = datetime.datetime.now().strftime("%Y%m%d")

    records = read_judgements(date_str)
    if not records:
        logger.info(f"📊 {date_str} 无判断记录")
        return

    # 过滤已回测的
    pending = [r for r in records if not r.get("backtest")]
    if not pending:
        logger.info(f"📊 {date_str} 所有 {len(records)} 条记录已回测完成")
        return

    logger.info(f"📊 {date_str} 待回测 {len(pending)}/{len(records)} 条")

    # 按股票分组，减少 API 调用
    stocks = {}
    for r in pending:
        tc = r["ts_code"]
        if tc not in stocks:
            stocks[tc] = []
        stocks[tc].append(r)

    updated = 0
    for ts_code, recs in stocks.items():
        # 获取当日收盘数据
        ohlc = _get_tushare_close(ts_code, date_str)
        if not ohlc:
            logger.warning(f"  ❌ {ts_code} 无法获取 {date_str} 收盘数据，跳过")
            continue

        for r in recs:
            price_at = r["price_at_judge"]
            stop_loss = r.get("context", {}).get("stop_loss", 0)
            verdict_class = _classify_verdict(r["ai_verdict"])

            result = _judge_correctness(
                verdict_class=verdict_class,
                price_at_judge=price_at,
                t0_close=ohlc["close"],
                t0_high=ohlc["high"],
                t0_low=ohlc["low"],
                stop_loss=float(stop_loss) if stop_loss else 0,
            )

            backtest_data = {
                "price_t0_close": ohlc["close"],
                "price_t0_high": ohlc["high"],
                "price_t0_low": ohlc["low"],
                "max_drawdown_pct": round((ohlc["low"] - price_at) / price_at * 100, 2),
                "max_gain_pct": round((ohlc["high"] - price_at) / price_at * 100, 2),
                "verdict_class": result["verdict_class"],
                "verdict_correct": result["verdict_correct"],
                "score": result["score"],
                "reason": result["reason"],
                "backtest_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }

            if update_backtest(date_str, r["id"], backtest_data):
                icon = "✅" if result["verdict_correct"] else ("❌" if result["verdict_correct"] is False else "➖")
                logger.info(
                    f"  {icon} [{r['id']}] {r['name']} {r['alert_type']} "
                    f"→ {result['verdict_class']}: {result['reason']}"
                )
                updated += 1

    logger.info(f"📊 回测完成：{updated} 条已更新")

    # 输出当日统计
    stats = get_stats(date_str)
    if stats.get("backtested", 0) > 0:
        logger.info(
            f"📊 {date_str} 胜率统计: "
            f"{stats['correct']}/{stats['backtested']} = {stats['win_rate']*100:.0f}%"
        )


def print_stats(date_str: str = None):
    """打印统计摘要。"""
    stats = get_stats(date_str)
    date_label = date_str or "今日"

    print(f"\n{'='*50}")
    print(f"📊 YOGA AI 判断胜率报告 — {date_label}")
    print(f"{'='*50}")
    print(f"总判断数: {stats.get('total', 0)}")
    print(f"已回测:   {stats.get('backtested', 0)}")
    print(f"正确:     {stats.get('correct', 0)}")
    print(f"胜率:     {stats.get('win_rate', 0)*100:.1f}%")

    if stats.get("by_source"):
        print(f"\n--- 按来源 ---")
        for src, s in stats["by_source"].items():
            wr = s["correct"] / s["total"] * 100 if s["total"] > 0 else 0
            print(f"  {src}: {s['correct']}/{s['total']} = {wr:.0f}%")

    if stats.get("by_alert_type"):
        print(f"\n--- 按异动类型 ---")
        for at, s in stats["by_alert_type"].items():
            wr = s["correct"] / s["total"] * 100 if s["total"] > 0 else 0
            print(f"  {at}: {s['correct']}/{s['total']} = {wr:.0f}%")
    print()


# ============================================================
# V25: AI 校准画像生成 — 闭合回测反馈环
# ============================================================

PROFILE_PATH = Path(__file__).parent / "track" / "ai_accuracy_profile.json"

def generate_ai_profile(lookback_days: int = 7):
    """
    聚合最近 N 天的回测数据，生成 AI 校准画像文件。
    这个文件会被 Sentry 的 AI prompt 读取，让 AI 意识到自己的历史偏差。

    输出: track/ai_accuracy_profile.json
    """
    all_records = []
    today = datetime.datetime.now()
    for i in range(lookback_days):
        d = (today - datetime.timedelta(days=i)).strftime("%Y%m%d")
        recs = read_judgements(d)
        all_records.extend([r for r in recs if r.get("backtest")])

    if not all_records:
        logger.info("📊 无回测记录，跳过画像生成")
        return None

    # ── 总体统计 ──
    correct = [r for r in all_records if r["backtest"].get("verdict_correct") is True]
    wrong = [r for r in all_records if r["backtest"].get("verdict_correct") is False]
    total_judged = len(correct) + len(wrong)  # 排除 None (中性)
    overall_wr = round(len(correct) / total_judged, 3) if total_judged > 0 else 0

    # ── 按异动类型统计 ──
    by_alert = {}
    for r in all_records:
        at = r.get("alert_type", "未知")
        bt = r["backtest"]
        vc = bt.get("verdict_correct")
        if vc is None:
            continue
        if at not in by_alert:
            by_alert[at] = {"total": 0, "correct": 0, "wrong_details": []}
        by_alert[at]["total"] += 1
        if vc:
            by_alert[at]["correct"] += 1
        else:
            by_alert[at]["wrong_details"].append(bt.get("reason", "")[:50])

    for at, d in by_alert.items():
        d["win_rate"] = round(d["correct"] / d["total"], 3) if d["total"] > 0 else 0
        # 生成偏差描述
        if d["win_rate"] < 0.5 and d["total"] >= 3:
            d["note"] = f"此类异动判断准确率偏低({d['win_rate']*100:.0f}%)，容易误判"
        elif d["win_rate"] >= 0.75 and d["total"] >= 3:
            d["note"] = f"此类异动判断可靠({d['win_rate']*100:.0f}%)"
        del d["wrong_details"]  # 清理写入前

    # ── 按判决方向统计 ──
    by_verdict = {}
    for r in all_records:
        bt = r["backtest"]
        vc_class = bt.get("verdict_class", "UNKNOWN")
        vc = bt.get("verdict_correct")
        if vc is None or vc_class in ("UNKNOWN", "ALERT"):
            continue
        if vc_class not in by_verdict:
            by_verdict[vc_class] = {"total": 0, "correct": 0}
        by_verdict[vc_class]["total"] += 1
        if vc:
            by_verdict[vc_class]["correct"] += 1

    for vc, d in by_verdict.items():
        d["win_rate"] = round(d["correct"] / d["total"], 3) if d["total"] > 0 else 0

    # ── 生成已知偏差描述 ──
    known_biases = []
    for at, d in by_alert.items():
        if d["win_rate"] < 0.5 and d["total"] >= 3:
            wrong_pct = (1 - d["win_rate"]) * 100
            known_biases.append(
                f"对'{at}'类异动判断准确率仅{d['win_rate']*100:.0f}%，"
                f"{wrong_pct:.0f}%的判断事后被证明有误"
            )
    sell_stats = by_verdict.get("SELL", {})
    if sell_stats.get("total", 0) >= 3 and sell_stats.get("win_rate", 1) < 0.5:
        known_biases.append(
            f"减仓/清仓建议的准确率偏低({sell_stats['win_rate']*100:.0f}%)，踏空风险较高"
        )
    hold_stats = by_verdict.get("HOLD", {})
    if hold_stats.get("total", 0) >= 3 and hold_stats.get("win_rate", 1) < 0.6:
        known_biases.append(
            f"持仓建议的准确率也不高({hold_stats['win_rate']*100:.0f}%)，对真正破位反应迟钝"
        )

    profile = {
        "last_updated": today.strftime("%Y-%m-%d %H:%M"),
        "lookback_days": lookback_days,
        "sample_size": total_judged,
        "overall_win_rate": overall_wr,
        "by_alert_type": by_alert,
        "by_verdict": by_verdict,
        "known_biases": known_biases,
    }

    try:
        with open(PROFILE_PATH, "w", encoding="utf-8") as f:
            json.dump(profile, f, ensure_ascii=False, indent=2)
        logger.info(
            f"📊 AI校准画像已生成: 样本{total_judged}条, "
            f"胜率{overall_wr*100:.0f}%, 偏差{len(known_biases)}条"
        )
    except Exception as e:
        logger.error(f"画像写入失败: {e}")

    return profile


def load_ai_profile() -> dict:
    """
    读取 AI 校准画像。供 Sentry prompt 注入使用。
    如果文件不存在或解析失败，返回空 dict。
    """
    try:
        if PROFILE_PATH.exists():
            with open(PROFILE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def format_ai_calibration(profile: dict) -> str:
    """
    将校准画像格式化为可注入 AI prompt 的文本。
    返回空字符串表示无可用数据。
    """
    if not profile or profile.get("sample_size", 0) < 5:
        return ""  # 样本太少，不注入（避免噪音）

    lines = []
    lines.append(f"【你的历史判断校准】(基于近{profile['lookback_days']}天 {profile['sample_size']}次判断回测):")
    lines.append(f"- 总体胜率: {profile['overall_win_rate']*100:.0f}%")

    # 按异动类型的关键信息
    for at, d in profile.get("by_alert_type", {}).items():
        if d.get("total", 0) >= 3:
            lines.append(f"- {at}: {d['correct']}/{d['total']} = {d['win_rate']*100:.0f}%")

    # 已知偏差
    for bias in profile.get("known_biases", []):
        lines.append(f"- ⚠️ {bias}")

    if profile.get("known_biases"):
        lines.append("请在判断时考虑你的已知偏差，避免重复犯错。")

    return "\n".join(lines)


if __name__ == "__main__":
    args = sys.argv[1:]

    if args and args[0] == "stats":
        date_arg = args[1] if len(args) > 1 else None
        print_stats(date_arg)
    elif args and args[0] == "profile":
        profile = generate_ai_profile()
        if profile:
            print(json.dumps(profile, ensure_ascii=False, indent=2))
    else:
        date_arg = args[0] if args else None
        backtest_day(date_arg)
        # V25: 回测完成后自动生成校准画像
        generate_ai_profile()
