"""
龙头战法量化回测 — 用数据验证龙头战法的核心假设
===============================================
基于 YOGA factor_backtest 框架，复用 FactorDataFetcher 数据管线

核心验证目标：
1. 买入前一日涨停的股票，按连板数分组，持有N天的平均收益率（复现篇4结论）
2. 换手率>10%的连板股 vs 换手率<5%的连板股 → 收益差异（验证"合力龙"假设）
3. 情绪周期（连板股数量/最高板高度）对龙头战法胜率的影响
4. 板块联动度（板块内跟涨率）对龙头股后续收益的影响
5. 龙头首阴信号的胜率回测

使用方法：
  cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/factor_backtest
  python3 dragon_backtest.py --start 20230101 --end 20251231
  python3 dragon_backtest.py --start 20230101 --end 20251231 --skip-fetch  # 使用缓存
"""

import os
import sys
import argparse
import logging
import time
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from collections import defaultdict

# 复用 factor 系统的数据管线
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import factor_config as cfg

logger = logging.getLogger("dragon_backtest")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(message)s"
)


# ============================================================
# 数据获取层 — 复用 FactorDataFetcher
# ============================================================
def load_data(start_date: str, end_date: str, skip_fetch: bool = False):
    """加载日线 + 基本面 + 涨跌停数据"""
    from factor_data_fetcher import FactorDataFetcher
    fetcher = FactorDataFetcher()

    if skip_fetch:
        logger.info("📂 使用本地缓存数据...")
        data = fetcher.load_all_data(start_date, end_date)
    else:
        logger.info("📊 下载数据（首次运行会较慢）...")
        data = fetcher.fetch_all(start_date, end_date)

    daily = data.get("daily", pd.DataFrame())
    basic = data.get("daily_basic", pd.DataFrame())
    limit = data.get("limit_list", pd.DataFrame())
    stock_basic = data.get("stock_basic", pd.DataFrame())

    if daily.empty:
        raise RuntimeError("日线数据为空，请先下载数据（去掉 --skip-fetch）")

    logger.info(f"✅ 数据加载完成: daily={len(daily)}, basic={len(basic)}, limit={len(limit)}")
    return daily, basic, limit, stock_basic


# ============================================================
# 核心分析1: 连板股收益分析（复现篇4的回测）
# ============================================================
def analyze_limit_up_returns(daily: pd.DataFrame, limit: pd.DataFrame,
                              basic: pd.DataFrame, holding_days=[1, 2, 3, 5, 10]):
    """
    问题: 买入前一日涨停的股票，按连板数分组，持有N天的平均收益率
    等同于篇4（少数派投资）的核心回测
    """
    logger.info("\n" + "=" * 70)
    logger.info("📊 分析1: 连板股买入后持有收益（复现篇4回测）")
    logger.info("=" * 70)

    if limit.empty:
        logger.warning("涨跌停数据为空，跳过分析1")
        return pd.DataFrame()

    # 只看涨停（limit == 'U'）
    ups = limit[limit["limit"] == "U"].copy()
    ups["trade_date"] = ups["trade_date"].astype(str)

    # 计算每只股票的连板数
    # 按 ts_code 和 trade_date 排序，找出连续涨停天数
    all_dates = sorted(daily["trade_date"].unique())
    date_to_idx = {d: i for i, d in enumerate(all_dates)}

    # 构建涨停记录字典
    up_set = set(zip(ups["ts_code"], ups["trade_date"]))

    # 计算每个(ts_code, trade_date)的连板数
    logger.info("  计算连板数...")
    streak_data = []

    for code in ups["ts_code"].unique():
        code_dates = sorted(ups[ups["ts_code"] == code]["trade_date"].tolist())
        if not code_dates:
            continue

        streak = 1
        for i in range(len(code_dates)):
            if i > 0:
                prev_idx = date_to_idx.get(code_dates[i - 1])
                curr_idx = date_to_idx.get(code_dates[i])
                if prev_idx is not None and curr_idx is not None and curr_idx == prev_idx + 1:
                    streak += 1
                else:
                    streak = 1
            streak_data.append({
                "ts_code": code,
                "trade_date": code_dates[i],
                "streak": streak
            })

    streak_df = pd.DataFrame(streak_data)
    logger.info(f"  连板记录总数: {len(streak_df)}")
    logger.info(f"  最高连板: {streak_df['streak'].max()}板")

    # 合并日线数据，计算买入后持有N天收益
    # 假设：次日以开盘价买入
    daily_sorted = daily.sort_values(["ts_code", "trade_date"]).copy()
    daily_sorted["trade_date"] = daily_sorted["trade_date"].astype(str)

    # 为每只股票生成未来N天的收盘价
    logger.info("  计算未来收益...")
    for hd in holding_days:
        daily_sorted[f"future_close_{hd}d"] = (
            daily_sorted.groupby("ts_code")["close"]
            .shift(-hd)
        )
        daily_sorted[f"future_open_1d"] = (
            daily_sorted.groupby("ts_code")["open"]
            .shift(-1)
        )

    # 合并
    merged = streak_df.merge(
        daily_sorted[["ts_code", "trade_date", "open", "close", "vol", "amount",
                       "future_open_1d"] +
                      [f"future_close_{hd}d" for hd in holding_days]],
        on=["ts_code", "trade_date"],
        how="left"
    )

    # 合并换手率
    if not basic.empty:
        basic["trade_date"] = basic["trade_date"].astype(str)
        merged = merged.merge(
            basic[["ts_code", "trade_date", "turnover_rate"]],
            on=["ts_code", "trade_date"],
            how="left"
        )

    # 判断是否一字板（开盘价 = 收盘价 且 涨幅接近涨停）
    merged["is_yizi"] = (
        (merged["open"] == merged["close"]) |
        (abs(merged["open"] - merged["close"]) / merged["close"] < 0.001)
    )

    # 计算收益：以次日开盘价买入，持有N天后以收盘价卖出
    for hd in holding_days:
        merged[f"ret_{hd}d"] = (
            (merged[f"future_close_{hd}d"] - merged["future_open_1d"])
            / merged["future_open_1d"] * 100
        )

    # ---- 输出1：全部涨停股（含一字板）----
    logger.info("\n--- 结果A：全部涨停股（含一字板也假设能买入）---")
    result_all = []
    for streak_n in range(1, min(11, merged["streak"].max() + 1)):
        subset = merged[merged["streak"] == streak_n]
        row = {"连板数": f"{streak_n}板", "样本数": len(subset)}
        for hd in holding_days:
            col = f"ret_{hd}d"
            row[f"持有{hd}天"] = f"{subset[col].mean():.2f}%" if len(subset) > 0 else "N/A"
        # 次日续板概率
        next_day = merged[(merged["streak"] == streak_n + 1)]
        row["续板率"] = f"{len(next_day) / len(subset) * 100:.1f}%" if len(subset) > 0 else "N/A"
        result_all.append(row)

    df_result_all = pd.DataFrame(result_all)
    logger.info(f"\n{df_result_all.to_string(index=False)}")

    # ---- 输出2：排除一字板（更现实的场景）----
    logger.info("\n--- 结果B：排除一字板（次日非一字才能买入）---")
    non_yizi = merged[~merged["is_yizi"]]
    result_non_yizi = []
    for streak_n in range(1, min(11, non_yizi["streak"].max() + 1)):
        subset = non_yizi[non_yizi["streak"] == streak_n]
        row = {"连板数": f"{streak_n}板", "样本数": len(subset)}
        for hd in holding_days:
            col = f"ret_{hd}d"
            row[f"持有{hd}天"] = f"{subset[col].mean():.2f}%" if len(subset) > 0 else "N/A"
        result_non_yizi.append(row)

    df_result_non_yizi = pd.DataFrame(result_non_yizi)
    logger.info(f"\n{df_result_non_yizi.to_string(index=False)}")

    return merged


# ============================================================
# 核心分析2: 换手率对连板股收益的影响
# ============================================================
def analyze_turnover_impact(merged: pd.DataFrame, holding_days=[1, 3, 5]):
    """
    问题: 高换手率(>10%)的连板股 vs 低换手率(<5%)的连板股，收益率差异
    验证核心假设: "合力龙"（高换手）比"控盘妖"（低换手）更安全
    """
    logger.info("\n" + "=" * 70)
    logger.info("📊 分析2: 换手率对连板股收益的影响")
    logger.info("=" * 70)

    if "turnover_rate" not in merged.columns or merged["turnover_rate"].isna().all():
        logger.warning("无换手率数据，跳过分析2")
        return

    # 只看连板>=2的（至少2板才有意义）
    df = merged[merged["streak"] >= 2].copy()
    df = df.dropna(subset=["turnover_rate"])

    # 分组
    bins = [0, 3, 5, 10, 15, 30, 100]
    labels = ["<3%", "3-5%", "5-10%", "10-15%", "15-30%", ">30%"]
    df["turnover_group"] = pd.cut(df["turnover_rate"], bins=bins, labels=labels)

    logger.info(f"\n--- 按换手率分组的连板股（≥2板）持有收益 ---")
    results = []
    for group in labels:
        subset = df[df["turnover_group"] == group]
        row = {"换手率区间": group, "样本数": len(subset),
               "平均换手%": f"{subset['turnover_rate'].mean():.1f}"}
        for hd in holding_days:
            col = f"ret_{hd}d"
            if col in subset.columns:
                valid = subset[col].dropna()
                row[f"持有{hd}天"] = f"{valid.mean():.2f}%" if len(valid) > 0 else "N/A"
                row[f"胜率{hd}天"] = f"{(valid > 0).mean() * 100:.1f}%" if len(valid) > 0 else "N/A"
        results.append(row)

    df_result = pd.DataFrame(results)
    logger.info(f"\n{df_result.to_string(index=False)}")

    # 核心对比: 高换手(>10%) vs 低换手(<5%)
    high_to = df[df["turnover_rate"] >= 10]
    low_to = df[df["turnover_rate"] < 5]

    logger.info(f"\n--- ⭐ 核心对比: 高换手(≥10%) vs 低换手(<5%) ---")
    for hd in holding_days:
        col = f"ret_{hd}d"
        if col in df.columns:
            h_mean = high_to[col].dropna().mean() if len(high_to) > 0 else float("nan")
            l_mean = low_to[col].dropna().mean() if len(low_to) > 0 else float("nan")
            h_win = (high_to[col].dropna() > 0).mean() * 100 if len(high_to) > 0 else float("nan")
            l_win = (low_to[col].dropna() > 0).mean() * 100 if len(low_to) > 0 else float("nan")
            logger.info(f"  持有{hd}天: 高换手={h_mean:.2f}%(胜率{h_win:.1f}%) | "
                        f"低换手={l_mean:.2f}%(胜率{l_win:.1f}%) | "
                        f"差值={h_mean - l_mean:+.2f}%")


# ============================================================
# 核心分析3: 情绪周期对龙头战法胜率的影响
# ============================================================
def analyze_emotion_cycle(daily: pd.DataFrame, limit: pd.DataFrame,
                           merged: pd.DataFrame, holding_days=[1, 3, 5]):
    """
    问题: 不同情绪周期阶段买入连板股，收益差异
    量化情绪周期: 用每日连板股数量和最高连板数作为代理指标
    """
    logger.info("\n" + "=" * 70)
    logger.info("📊 分析3: 情绪周期对龙头战法胜率的影响")
    logger.info("=" * 70)

    if limit.empty:
        logger.warning("涨跌停数据为空，跳过分析3")
        return

    ups = limit[limit["limit"] == "U"].copy()
    ups["trade_date"] = ups["trade_date"].astype(str)

    all_dates = sorted(daily["trade_date"].unique())
    date_to_idx = {d: i for i, d in enumerate(all_dates)}

    # 计算每个交易日的情绪指标
    logger.info("  计算每日情绪指标...")
    daily_emotion = []

    for td in all_dates:
        day_ups = ups[ups["trade_date"] == td]
        up_count = len(day_ups)  # 当日涨停股数

        # 计算当日最高连板数（需要用到 merged）
        day_merged = merged[merged["trade_date"] == td] if not merged.empty else pd.DataFrame()
        max_streak = day_merged["streak"].max() if len(day_merged) > 0 else 0

        # 连板股数（≥2板）
        streak_count = len(day_merged[day_merged["streak"] >= 2]) if len(day_merged) > 0 else 0

        daily_emotion.append({
            "trade_date": td,
            "up_count": up_count,           # 涨停股总数
            "streak_count": streak_count,    # 连板股数
            "max_streak": max_streak,        # 最高连板数
        })

    emotion_df = pd.DataFrame(daily_emotion)

    # 简单情绪分类（基于篇3的定义）
    def classify_emotion(row):
        if row["max_streak"] <= 3 and row["streak_count"] < 5:
            return "冰punto/退潮"           # 冰点+退潮合并
        elif row["max_streak"] >= 4 and row["streak_count"] < 10:
            return "启动期"
        elif row["max_streak"] > 4 and row["streak_count"] >= 10:
            return "发酵/高潮"              # 发酵+高潮合并
        else:
            return "混沌期"

    emotion_df["emotion_phase"] = emotion_df.apply(classify_emotion, axis=1)

    # 输出情绪分布
    phase_dist = emotion_df["emotion_phase"].value_counts()
    logger.info(f"\n  情绪阶段分布:")
    for phase, count in phase_dist.items():
        logger.info(f"    {phase}: {count}天 ({count / len(emotion_df) * 100:.1f}%)")

    # 合并情绪到 merged
    if merged.empty:
        logger.warning("无连板收益数据，跳过情绪分析")
        return

    merged_emo = merged.merge(
        emotion_df[["trade_date", "emotion_phase", "streak_count", "max_streak"]],
        on="trade_date",
        how="left"
    )

    # 只看≥2板的连板股
    df = merged_emo[merged_emo["streak"] >= 2]

    logger.info(f"\n--- 不同情绪阶段买入连板股（≥2板）的收益 ---")
    results = []
    for phase in ["冰punto/退潮", "混沌期", "启动期", "发酵/高潮"]:
        subset = df[df["emotion_phase"] == phase]
        row = {"情绪阶段": phase, "样本数": len(subset)}
        for hd in holding_days:
            col = f"ret_{hd}d"
            if col in subset.columns:
                valid = subset[col].dropna()
                row[f"持有{hd}天"] = f"{valid.mean():.2f}%" if len(valid) > 0 else "N/A"
                row[f"胜率{hd}天"] = f"{(valid > 0).mean() * 100:.1f}%" if len(valid) > 0 else "N/A"
        results.append(row)

    df_result = pd.DataFrame(results)
    logger.info(f"\n{df_result.to_string(index=False)}")


# ============================================================
# 核心分析4: 龙头首阴信号回测
# ============================================================
def analyze_first_yin(daily: pd.DataFrame, merged: pd.DataFrame, holding_days=[1, 3, 5]):
    """
    问题: 连板≥3板的龙头股首次收阴（缩量），次日买入收益如何？
    验证: 龙头首阴战法是否真的有效
    """
    logger.info("\n" + "=" * 70)
    logger.info("📊 分析4: 龙头首阴信号回测")
    logger.info("=" * 70)

    if merged.empty:
        logger.warning("无连板收益数据，跳过分析4")
        return

    daily_sorted = daily.sort_values(["ts_code", "trade_date"]).copy()
    daily_sorted["trade_date"] = daily_sorted["trade_date"].astype(str)

    # 未来N天收益
    for hd in holding_days:
        daily_sorted[f"future_close_{hd}d"] = (
            daily_sorted.groupby("ts_code")["close"].shift(-hd)
        )
    daily_sorted["future_open_1d"] = daily_sorted.groupby("ts_code")["open"].shift(-1)

    # 前一日数据
    daily_sorted["prev_vol"] = daily_sorted.groupby("ts_code")["vol"].shift(1)
    daily_sorted["prev_close"] = daily_sorted.groupby("ts_code")["close"].shift(1)

    # 找到曾经连板≥3的龙头股
    dragons = merged[merged["streak"] >= 3]["ts_code"].unique()
    logger.info(f"  曾连板≥3板的龙头股数: {len(dragons)}")

    # 在 daily 中找这些龙头股断板后的首阴
    # 定义首阴: 连板结束后首次收阴 + 缩量(成交量<前日70%)
    dragon_daily = daily_sorted[daily_sorted["ts_code"].isin(dragons)].copy()

    # 标记涨停日
    # pct_chg >= 9.5% (主板) 或 >= 19.5% (创业板/科创板) 视为涨停
    def is_limit_up(row):
        code = str(row["ts_code"])
        if code.startswith("3") or code.startswith("688"):
            return row["pct_chg"] >= 19.5
        return row["pct_chg"] >= 9.5

    dragon_daily["is_limit_up"] = dragon_daily.apply(is_limit_up, axis=1)

    # 对每只龙头股，找到连板结束后的首阴
    first_yin_signals = []

    for code in dragons:
        stock = dragon_daily[dragon_daily["ts_code"] == code].sort_values("trade_date")
        in_streak = False
        streak_ended = False

        for i, row in stock.iterrows():
            if row["is_limit_up"]:
                in_streak = True
                streak_ended = False
            elif in_streak and not row["is_limit_up"]:
                # 连板刚结束
                in_streak = False
                streak_ended = True
            elif streak_ended and not row["is_limit_up"]:
                # 连板结束后的第一根阴线
                is_yin = row["close"] < row["open"]
                is_shrink = (
                    not pd.isna(row["prev_vol"]) and
                    row["prev_vol"] > 0 and
                    row["vol"] < row["prev_vol"] * 0.7
                )
                pct = row.get("pct_chg", 0)

                if is_yin and is_shrink and abs(pct) < 5:
                    first_yin_signals.append(row)
                    streak_ended = False  # 重置，避免重复记录

    if not first_yin_signals:
        logger.warning("  未找到符合条件的首阴信号")
        return

    fy_df = pd.DataFrame(first_yin_signals)
    logger.info(f"  找到 {len(fy_df)} 个龙头首阴信号")

    # 计算首阴次日买入的收益
    for hd in holding_days:
        col = f"ret_{hd}d"
        if f"future_close_{hd}d" in fy_df.columns and "future_open_1d" in fy_df.columns:
            fy_df[col] = (
                (fy_df[f"future_close_{hd}d"] - fy_df["future_open_1d"])
                / fy_df["future_open_1d"] * 100
            )

    logger.info(f"\n--- 龙头首阴（≥3板龙头+缩量阴线+跌幅<5%）买入收益 ---")
    for hd in holding_days:
        col = f"ret_{hd}d"
        if col in fy_df.columns:
            valid = fy_df[col].dropna()
            if len(valid) > 0:
                logger.info(f"  持有{hd}天: 平均收益={valid.mean():.2f}%, "
                            f"中位数={valid.median():.2f}%, "
                            f"胜率={((valid > 0).mean() * 100):.1f}%, "
                            f"样本={len(valid)}")

    # 与无条件买入对比
    logger.info(f"\n--- 对比基准：所有≥3板股断板后无条件买入 ---")
    all_post_streak = merged[merged["streak"] >= 3]
    for hd in holding_days:
        col = f"ret_{hd}d"
        if col in all_post_streak.columns:
            valid = all_post_streak[col].dropna()
            if len(valid) > 0:
                logger.info(f"  持有{hd}天: 平均收益={valid.mean():.2f}%, "
                            f"胜率={((valid > 0).mean() * 100):.1f}%, "
                            f"样本={len(valid)}")


# ============================================================
# 汇总输出
# ============================================================
def generate_summary_report(results: dict, start_date: str, end_date: str):
    """生成 Markdown 汇总报告"""
    report_dir = cfg.REPORT_DIR
    os.makedirs(report_dir, exist_ok=True)
    report_path = os.path.join(report_dir, f"dragon_backtest_{start_date}_{end_date}.md")

    lines = [
        f"# 龙头战法量化回测报告",
        f"",
        f"> 回测区间: {start_date} ~ {end_date}",
        f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"",
        f"---",
        f"",
        f"## 回测结论摘要",
        f"",
        f"本报告通过 A 股历史数据回测验证龙头战法的4个核心假设：",
        f"",
        f"1. **连板股买入收益**：复现篇4（少数派投资）的核心结论",
        f"2. **换手率影响**：高换手(合力龙) vs 低换手(控盘妖) 的收益差异",
        f"3. **情绪周期影响**：不同情绪阶段买入连板股的胜率差异",
        f"4. **首阴信号有效性**：龙头首阴战法的实际胜率",
        f"",
        f"详细数据见运行日志输出。",
        f"",
    ]

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    logger.info(f"\n📄 报告已保存: {report_path}")


# ============================================================
# 主入口
# ============================================================
def main():
    parser = argparse.ArgumentParser(description="龙头战法量化回测")
    parser.add_argument("--start", default="20230101", help="回测起始日期 (默认20230101)")
    parser.add_argument("--end", default="20251231", help="回测结束日期 (默认20251231)")
    parser.add_argument("--skip-fetch", action="store_true", help="使用本地缓存数据")
    args = parser.parse_args()

    start_time = time.time()
    logger.info("=" * 70)
    logger.info(f"🐉 龙头战法量化回测")
    logger.info(f"   区间: {args.start} ~ {args.end}")
    logger.info("=" * 70)

    # 1. 加载数据
    daily, basic, limit, stock_basic = load_data(args.start, args.end, args.skip_fetch)

    # 2. 分析1: 连板股收益
    merged = analyze_limit_up_returns(daily, limit, basic)

    if merged is not None and not merged.empty:
        # 3. 分析2: 换手率影响
        analyze_turnover_impact(merged)

        # 4. 分析3: 情绪周期影响
        analyze_emotion_cycle(daily, limit, merged)

        # 5. 分析4: 首阴信号回测
        analyze_first_yin(daily, merged)

    # 6. 汇总
    elapsed = time.time() - start_time
    logger.info("\n" + "=" * 70)
    logger.info(f"✅ 回测完成! 耗时: {elapsed:.1f}秒")
    logger.info("=" * 70)

    generate_summary_report({}, args.start, args.end)


if __name__ == "__main__":
    main()
