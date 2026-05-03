#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 yoga_factor_monthly.py — V25 因子回测月度调度
============================================================
职责：
  每月 1 号和 15 号自动运行 29 因子 IC/IR 回测（最近 3 个月），
  完成后将有效因子权重同步到 factor_scorer.py 的运行时变量，
  并推送摘要到微信。

  其他日期执行时直接跳过（秒退）。

调度方式：
  由 yoga_scheduler.py 每日 21:00 调用，脚本内部判断日期。
============================================================
"""

import os
import sys
import json
import logging
import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

logger = logging.getLogger("yoga.factor_monthly")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")

RUN_DAYS = {1, 15}  # 每月 1 号和 15 号执行


def should_run_today() -> bool:
    """判断今天是否执行日"""
    return datetime.datetime.now().day in RUN_DAYS


def run_factor_backtest():
    """运行因子回测"""
    logger.info("🔬 启动因子回测...")

    # 动态导入回测模块
    fb_dir = os.path.join(BASE, "factor_backtest")
    sys.path.insert(0, fb_dir)

    from run_factor_backtest import main as fb_main

    # 模拟 argparse 参数
    sys.argv = ["run_factor_backtest.py"]  # 使用默认参数(最近3个月)
    fb_main()

    logger.info("✅ 因子回测完成")


def sync_weights():
    """将回测结果同步到 factor_scorer 运行时"""
    config_path = os.path.join(BASE, "factor_backtest", "data", "selected_factors.json")
    feedback_path = os.path.join(BASE, "track", "factor_feedback.json")

    if not os.path.exists(config_path):
        logger.warning("⚠️ selected_factors.json 不存在，跳过权重同步")
        return None

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    factors = config.get("factor_details", config.get("selected_factors", {}))
    if isinstance(factors, list):
        logger.info(f"📋 选定因子: {factors}")
        return factors

    # 构建新权重
    new_weights = {}
    total_ic = sum(abs(v.get("ic_mean_5d", 0)) for v in factors.values())

    for name, detail in factors.items():
        ic = abs(detail.get("ic_mean_5d", 0))
        direction = -1 if detail.get("direction") == "negative" else +1
        weight = ic / total_ic if total_ic > 0 else 1.0 / len(factors)
        new_weights[name] = {
            "weight": round(weight, 4),
            "direction": direction,
            "ic": detail.get("ic_mean_5d", 0),
            "ir": detail.get("ir_5d", 0),
        }

    # 同步到 factor_feedback.json（给 backtest_hub 读取）
    try:
        feedback = {}
        if os.path.exists(feedback_path):
            with open(feedback_path, "r", encoding="utf-8") as f:
                feedback = json.load(f)
        feedback["report_config"] = config
        feedback["last_report"] = os.path.basename(config_path)
        feedback["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        with open(feedback_path, "w", encoding="utf-8") as f:
            json.dump(feedback, f, ensure_ascii=False, indent=2)
        logger.info(f"✅ factor_feedback.json 已更新")
    except Exception as e:
        logger.warning(f"factor_feedback 更新失败: {e}")

    # 运行时同步到 factor_scorer（如果已加载）
    try:
        import factor_scorer
        for name, info in new_weights.items():
            if name in factor_scorer.FACTOR_WEIGHTS:
                old_w = factor_scorer.FACTOR_WEIGHTS[name]["weight"]
                factor_scorer.FACTOR_WEIGHTS[name]["weight"] = info["weight"]
                factor_scorer.FACTOR_WEIGHTS[name]["direction"] = info["direction"]
                if abs(old_w - info["weight"]) > 0.01:
                    logger.info(f"  ⚖️ {name}: {old_w:.3f} → {info['weight']:.3f}")
        logger.info("✅ factor_scorer 运行时权重已同步")
    except Exception as e:
        logger.warning(f"factor_scorer 运行时同步跳过: {e}")

    return new_weights


def push_summary(new_weights):
    """推送回测摘要"""
    try:
        import jaeger_core

        if new_weights and isinstance(new_weights, dict):
            lines = ["📊 **V25 因子月度回测完成**\n"]
            sorted_factors = sorted(new_weights.items(), key=lambda x: -abs(x[1].get("ic", 0)))
            for name, info in sorted_factors[:8]:
                star = "⭐" if abs(info.get("ir", 0)) > 0.5 else ""
                lines.append(
                    f"  {name}: IC={info['ic']:+.04f} IR={info['ir']:+.03f} "
                    f"权重={info['weight']:.1%} {star}"
                )
            lines.append(f"\n更新时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}")
            body = "\n".join(lines)
        else:
            body = "📊 因子回测完成，结果已保存到 factor_backtest/reports/"

        jaeger_core.push_wechat("📊 YOGA 因子月度回测", body, module="FactorMonthly")
    except Exception as e:
        logger.warning(f"推送失败: {e}")


def main():
    if not should_run_today():
        day = datetime.datetime.now().day
        logger.info(f"📅 今日{day}号，非因子回测日(1/15号)，跳过")
        return

    logger.info("=" * 60)
    logger.info("📊 YOGA V25 因子月度回测")
    logger.info("=" * 60)

    try:
        run_factor_backtest()
        new_weights = sync_weights()
        push_summary(new_weights)
    except Exception as e:
        logger.error(f"❌ 因子回测失败: {e}")
        import traceback
        traceback.print_exc()
        # 推送失败通知
        try:
            import jaeger_core
            jaeger_core.push_wechat(
                "❌ 因子回测失败",
                f"错误: {str(e)[:200]}",
                module="FactorMonthly"
            )
        except:
            pass


if __name__ == "__main__":
    # 支持 --force 参数强制运行（不判断日期）
    if "--force" in sys.argv:
        logger.info("⚡ 强制模式，跳过日期检查")
        run_factor_backtest()
        new_weights = sync_weights()
        push_summary(new_weights)
    else:
        main()
