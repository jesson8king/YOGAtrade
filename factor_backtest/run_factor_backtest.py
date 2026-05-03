#!/usr/bin/env python3
"""
因子回测系统 — 一键运行入口
YOGA V11 Factor Backtest Runner

用法:
    python run_factor_backtest.py                          # 完整运行
    python run_factor_backtest.py --fetch-only              # 仅下载数据
    python run_factor_backtest.py --skip-fetch              # 跳过下载（使用缓存）
    python run_factor_backtest.py --start 20251201 --end 20260321
    python run_factor_backtest.py --factor macd_golden_cross  # 单因子回测
"""
import os
import sys
import json
import argparse
import logging
from datetime import datetime

# 确保可以导入同目录模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import factor_config as cfg

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(
            os.path.join(cfg.BASE_DIR, f"factor_backtest_{datetime.now().strftime('%Y%m%d')}.log"),
            encoding="utf-8"
        ),
    ]
)
logger = logging.getLogger("factor_main")


def parse_args():
    parser = argparse.ArgumentParser(description="YOGA 因子回测系统")
    parser.add_argument("--start", type=str, default=cfg.DEFAULT_START_DATE,
                        help=f"开始日期 (默认: {cfg.DEFAULT_START_DATE})")
    parser.add_argument("--end", type=str, default=cfg.DEFAULT_END_DATE,
                        help=f"结束日期 (默认: {cfg.DEFAULT_END_DATE})")
    parser.add_argument("--fetch-only", action="store_true",
                        help="仅下载数据")
    parser.add_argument("--skip-fetch", action="store_true",
                        help="跳过数据下载（使用缓存）")
    parser.add_argument("--factor", type=str, default=None,
                        help="指定单因子回测")
    parser.add_argument("--token", type=str, default=None,
                        help="Tushare Token")
    return parser.parse_args()


def main():
    args = parse_args()
    start_time = datetime.now()

    logger.info("=" * 70)
    logger.info("   YOGA V11 因子回测系统")
    logger.info("=" * 70)
    logger.info(f"  回测区间: {args.start} ~ {args.end}")
    logger.info(f"  持有期: {cfg.HOLDING_PERIODS}")
    logger.info(f"  因子数: {len(cfg.ALL_FACTORS)}")
    logger.info("")

    # ============================
    # 阶段 1: 数据下载
    # ============================
    from factor_data_fetcher import FactorDataFetcher

    token = args.token or None
    fetcher = FactorDataFetcher(token=token)

    if not args.skip_fetch:
        logger.info("📥 阶段 1/5: 数据下载")
        data = fetcher.fetch_all(args.start, args.end, use_cache=True)

        if args.fetch_only:
            logger.info("✅ 数据下载完成（--fetch-only 模式）")
            return
    else:
        logger.info("📥 阶段 1/5: 加载缓存数据")
        data = fetcher.load_all_data(args.start, args.end)

    # 检查数据
    if len(data.get("daily", [])) == 0:
        logger.error("❌ 日线数据为空，请先运行不带 --skip-fetch 以下载数据")
        sys.exit(1)

    logger.info(f"  日线数据: {len(data['daily'])} 行")
    logger.info(f"  基本面数据: {len(data.get('daily_basic', []))} 行")
    logger.info(f"  资金流数据: {len(data.get('moneyflow', []))} 行")
    logger.info("")

    # ============================
    # 阶段 2: 因子计算
    # ============================
    from factor_engine import FactorEngine

    logger.info("📐 阶段 2/5: 因子计算")
    engine = FactorEngine(data)
    factors_df = engine.compute_all_factors(args.start, args.end)
    logger.info("")

    # ============================
    # 阶段 3: 回测
    # ============================
    from factor_backtester import FactorBacktester

    logger.info("📈 阶段 3/5: 因子回测")
    backtester = FactorBacktester(factors_df)

    if args.factor:
        # 单因子回测
        logger.info(f"  单因子模式: {args.factor}")
        wr = backtester.run_winrate_test(args.factor)
        ic = backtester.run_ic_analysis(args.factor)
        gt = backtester.run_group_test(args.factor)

        print("\n" + "=" * 50)
        print(f"因子: {args.factor}")
        print("=" * 50)

        print("\n【胜率】")
        for k, v in wr.items():
            if k != "factor":
                print(f"  {k}: {v}")

        print("\n【IC 分析】")
        for k, v in ic.items():
            if k != "factor":
                print(f"  {k}: {v}")

        print("\n【分组回测】")
        print(gt.to_string(index=False))
        return

    # 全因子回测
    bt_results = backtester.run_all_factors()
    logger.info("")

    # ============================
    # 阶段 4: 因子分析与组合
    # ============================
    from factor_analyzer import FactorAnalyzer

    logger.info("🔬 阶段 4/5: 因子分析与组合")
    analyzer = FactorAnalyzer(bt_results, factors_df)
    analysis_results = analyzer.run_full_analysis()
    logger.info("")

    # ============================
    # 阶段 5: 生成报告
    # ============================
    from factor_report import FactorReport, generate_report

    logger.info("📄 阶段 5/5: 生成报告")
    report_path = generate_report(bt_results, analysis_results, args.start, args.end)
    logger.info("")

    # ============================
    # 保存因子配置
    # ============================
    if "factor_config" in analysis_results:
        config_path = os.path.join(cfg.DATA_DIR, "selected_factors.json")
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(analysis_results["factor_config"], f, ensure_ascii=False, indent=2)
        logger.info(f"📋 因子配置已保存: {config_path}")

    # ============================
    # 汇总
    # ============================
    elapsed = (datetime.now() - start_time).total_seconds()
    selected = analysis_results.get("selected_factors", [])

    logger.info("")
    logger.info("=" * 70)
    logger.info("   ✅ 回测完成!")
    logger.info("=" * 70)
    logger.info(f"  耗时: {elapsed:.1f} 秒")
    logger.info(f"  回测因子: {len(bt_results.get('summary', []))} 个")
    logger.info(f"  有效因子: {len(analysis_results.get('effective_factors', []))} 个")
    logger.info(f"  选定因子: {len(selected)} 个 → {selected}")
    logger.info(f"  报告路径: {report_path}")
    logger.info("=" * 70)

    # 打印 TOP5 因子简表
    summary = bt_results.get("summary", None)
    if summary is not None and len(summary) > 0:
        print("\n📊 TOP 5 因子 (by |IC(5d)|):")
        print("-" * 80)
        top5 = summary.head(5)
        for _, row in top5.iterrows():
            ic = row.get('ic_mean_5d', 0)
            ir = row.get('ir_5d', 0)
            wr = row.get('winrate_5d', 0)
            print(f"  {row['factor']:25s} | IC={ic:+.4f} | IR={ir:+.3f} | 胜率={wr:.1%}")
        print("-" * 80)


if __name__ == "__main__":
    main()
