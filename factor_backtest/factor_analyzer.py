"""
因子回测系统 — 因子分析与组合模块
筛选有效因子、去冗余、组合多因子模型
"""
import logging
import pandas as pd
import numpy as np
# scipy 已移除 — 此模块不需要外部统计库

import factor_config as cfg

logger = logging.getLogger("factor_analyzer")


class FactorAnalyzer:
    """因子分析与组合"""

    def __init__(self, backtest_results: dict, factors_df: pd.DataFrame):
        """
        参数:
            backtest_results: FactorBacktester.run_all_factors() 返回
            factors_df: 含因子值和前瞻收益的 DataFrame
        """
        self.results = backtest_results
        self.summary = backtest_results.get("summary", pd.DataFrame())
        self.ic_analysis = backtest_results.get("ic_analysis", pd.DataFrame())
        self.group_tests = backtest_results.get("group_tests", {})
        self.factors_df = factors_df.copy()

    # ==========================================================
    # 因子有效性筛选
    # ==========================================================

    def select_effective_factors(self, period: int = 5) -> pd.DataFrame:
        """
        筛选有效因子，标准来自 factor_config.FACTOR_SELECTION

        返回 DataFrame: 通过筛选的因子及指标
        """
        logger.info("🔍 筛选有效因子...")
        sel = cfg.FACTOR_SELECTION

        if len(self.summary) == 0:
            logger.warning("  汇总数据为空")
            return pd.DataFrame()

        df = self.summary.copy()
        ic_col = f"ic_mean_{period}d"
        ir_col = f"ir_{period}d"
        t_col = f"t_stat_{period}d"

        # 筛选条件
        mask = pd.Series(True, index=df.index)

        if ic_col in df.columns:
            mask &= df[ic_col].abs() >= sel.get("min_abs_ic_mean", 0.02)
        if ir_col in df.columns:
            mask &= df[ir_col].abs() >= sel.get("min_ir", 0.3)
        if t_col in df.columns:
            mask &= df[t_col].abs() >= sel.get("min_t_stat", 2.0)

        effective = df[mask].copy()
        effective.sort_values("abs_ic_5d", ascending=False, inplace=True)

        logger.info(f"  通过筛选: {len(effective)}/{len(df)} 个因子")
        for _, row in effective.iterrows():
            logger.info(f"    ✅ {row['factor']}: IC={row.get(ic_col, 'N/A'):.4f}, "
                        f"IR={row.get(ir_col, 'N/A'):.3f}, "
                        f"t={row.get(t_col, 'N/A'):.2f}")

        return effective

    # ==========================================================
    # 因子相关性去冗余
    # ==========================================================

    def compute_factor_correlation(self, factor_names: list[str] = None) -> pd.DataFrame:
        """
        计算因子间相关性矩阵
        """
        if factor_names is None:
            factor_names = [c for c in self.factors_df.columns
                            if c not in {"ts_code", "trade_date", "close", "pct_chg", "amount"}
                            and c in self.factors_df.columns]

        # 取最近一个交易日的截面数据计算相关性
        factor_data = self.factors_df[factor_names].copy()
        # 用 rank + pearson 避免 pandas 调用 scipy 的 spearman
        ranked = factor_data.rank()
        corr_matrix = ranked.corr(method="pearson")
        return corr_matrix

    def remove_redundant_factors(self, effective_df: pd.DataFrame,
                                  max_corr: float = None) -> list[str]:
        """
        去除冗余因子：当两个因子相关性 > max_corr 时，保留 IR 更高的
        返回去冗余后的因子名列表
        """
        max_corr = max_corr or cfg.FACTOR_SELECTION.get("max_corr", 0.7)
        logger.info(f"🔗 去冗余（阈值 corr > {max_corr}）...")

        if len(effective_df) == 0:
            return []

        factor_names = effective_df["factor"].tolist()
        corr = self.compute_factor_correlation(factor_names)

        # 为每个因子建立 IR 排名
        ir_map = dict(zip(effective_df["factor"], effective_df.get("ir_5d", 0).abs()))

        # 贪心去冗余
        selected = []
        removed = set()

        for factor in factor_names:
            if factor in removed:
                continue
            selected.append(factor)

            # 检查与已选因子的相关性
            for other in factor_names:
                if other == factor or other in removed or other in selected:
                    continue
                if factor in corr.columns and other in corr.columns:
                    c = abs(corr.loc[factor, other])
                    if c > max_corr:
                        # 去掉 IR 更低的
                        if ir_map.get(other, 0) <= ir_map.get(factor, 0):
                            removed.add(other)
                            logger.info(f"  去除 {other} (与 {factor} 相关 {c:.2f})")

        logger.info(f"  保留因子: {len(selected)}/{len(factor_names)}")
        return selected

    # ==========================================================
    # 多因子模型组合
    # ==========================================================

    def build_composite_model(self, selected_factors: list[str],
                               method: str = None) -> pd.DataFrame:
        """
        构建多因子组合模型

        参数:
            selected_factors: 选定的因子列表
            method: 'equal' 等权 / 'ic_weighted' IC加权

        返回: DataFrame 包含 ts_code, trade_date, composite_score
        """
        method = method or cfg.COMBINATION.get("weighting", "equal")
        max_factors = cfg.COMBINATION.get("max_factors", 10)
        selected = selected_factors[:max_factors]

        logger.info(f"🏗️ 构建多因子模型 (方法: {method}, 因子数: {len(selected)})")

        df = self.factors_df[["ts_code", "trade_date"] + selected].copy()

        # 需要确定每个因子的方向（正向/反向）
        ic_direction = {}
        if len(self.ic_analysis) > 0:
            ic_df = self.ic_analysis.set_index("factor")
            for f in selected:
                if f in ic_df.index:
                    ic_val = ic_df.loc[f, "ic_mean_5d"] if "ic_mean_5d" in ic_df.columns else 0
                    ic_direction[f] = 1 if ic_val >= 0 else -1
                else:
                    ic_direction[f] = 1
        else:
            ic_direction = {f: 1 for f in selected}

        # Z-Score 标准化（每个交易日截面标准化）
        trade_dates = sorted(df["trade_date"].unique())

        for factor in selected:
            direction = ic_direction.get(factor, 1)
            df[f"{factor}_zscore"] = df.groupby("trade_date")[factor].transform(
                lambda x: (x - x.mean()) / (x.std() + 1e-10)
            ) * direction

        zscore_cols = [f"{f}_zscore" for f in selected]

        if method == "equal":
            # 等权求和
            df["composite_score"] = df[zscore_cols].mean(axis=1)
        elif method == "ic_weighted":
            # IC 加权
            ic_window = cfg.COMBINATION.get("ic_window", 20)
            weights = {}

            if len(self.ic_analysis) > 0:
                ic_df = self.ic_analysis.set_index("factor")
                for f in selected:
                    if f in ic_df.index:
                        weights[f] = abs(ic_df.loc[f].get("ic_mean_5d", 0))
                    else:
                        weights[f] = 0

                total_w = sum(weights.values())
                if total_w > 0:
                    weights = {k: v / total_w for k, v in weights.items()}
                else:
                    weights = {f: 1.0 / len(selected) for f in selected}
            else:
                weights = {f: 1.0 / len(selected) for f in selected}

            score = pd.Series(0.0, index=df.index)
            for f in selected:
                score += df[f"{f}_zscore"] * weights.get(f, 0)
            df["composite_score"] = score

            logger.info(f"  因子权重:")
            for f in selected:
                logger.info(f"    {f}: {weights.get(f, 0):.3f} (方向: {'↑' if ic_direction.get(f, 1) > 0 else '↓'})")

        # 清理临时列
        result = df[["ts_code", "trade_date", "composite_score"]].copy()
        logger.info(f"  ✅ 组合评分完成: {len(result)} 行")
        return result

    # ==========================================================
    # 模型回测
    # ==========================================================

    def backtest_composite(self, composite_df: pd.DataFrame,
                            n_groups: int = None) -> pd.DataFrame:
        """
        对组合模型做分组回测
        """
        from factor_backtester import FactorBacktester

        n_groups = n_groups or cfg.N_GROUPS
        logger.info("📊 回测组合模型...")

        # 合并组合评分到因子数据
        merged = self.factors_df.merge(composite_df, on=["ts_code", "trade_date"], how="inner")

        bt = FactorBacktester(merged)
        bt.df["composite_score"] = merged["composite_score"]
        bt.factor_cols = ["composite_score"]
        bt.compute_forward_returns()

        group_result = bt.run_group_test("composite_score", n_groups)
        ic_result = bt.run_ic_analysis("composite_score")
        wr_result = bt.run_winrate_test("composite_score")

        logger.info(f"  组合模型 IC(5d) = {ic_result.get('ic_mean_5d', 'N/A')}")
        logger.info(f"  组合模型 IR(5d) = {ic_result.get('ir_5d', 'N/A')}")

        return {
            "group_test": group_result,
            "ic": ic_result,
            "winrate": wr_result,
        }

    # ==========================================================
    # 生成最终输出
    # ==========================================================

    def generate_factor_config(self, selected_factors: list[str],
                                 composite_df: pd.DataFrame = None) -> dict:
        """
        生成因子配置 JSON，可反馈到 YOGA 系统
        """
        config = {
            "version": "1.0",
            "selected_factors": selected_factors,
            "factor_details": {},
        }

        ic_df = self.ic_analysis.set_index("factor") if len(self.ic_analysis) > 0 else pd.DataFrame()

        for f in selected_factors:
            detail = {"name": f}
            if f in ic_df.index:
                detail["ic_mean_5d"] = float(ic_df.loc[f].get("ic_mean_5d", 0))
                detail["ir_5d"] = float(ic_df.loc[f].get("ir_5d", 0))
                detail["direction"] = "positive" if ic_df.loc[f].get("ic_mean_5d", 0) >= 0 else "negative"
            config["factor_details"][f] = detail

        return config

    # ==========================================================
    # 一键分析
    # ==========================================================

    def run_full_analysis(self) -> dict:
        """
        全流程分析：筛选 → 去冗余 → 组合 → 回测
        """
        logger.info("=" * 60)
        logger.info("🔬 开始全流程因子分析")
        logger.info("=" * 60)

        # 1. 筛选有效因子
        effective = self.select_effective_factors()

        if len(effective) == 0:
            logger.warning("没有因子通过有效性筛选，放宽标准重试...")
            # 放宽标准
            self_summary = self.summary.copy()
            if "abs_ic_5d" in self_summary.columns:
                effective = self_summary.nlargest(10, "abs_ic_5d")
            else:
                effective = self_summary.head(10)

        # 2. 去冗余
        selected = self.remove_redundant_factors(effective)

        if not selected:
            logger.warning("去冗余后无因子，使用全部有效因子")
            selected = effective["factor"].tolist()[:10]

        # 3. 构建组合模型
        composite = self.build_composite_model(selected)

        # 4. 回测组合
        composite_bt = self.backtest_composite(composite)

        # 5. 生成配置
        factor_cfg = self.generate_factor_config(selected, composite)

        results = {
            "effective_factors": effective,
            "selected_factors": selected,
            "composite_scores": composite,
            "composite_backtest": composite_bt,
            "factor_config": factor_cfg,
        }

        logger.info("=" * 60)
        logger.info(f"✅ 全流程分析完成!")
        logger.info(f"  有效因子: {len(effective)} 个")
        logger.info(f"  去冗余后: {len(selected)} 个")
        logger.info(f"  选定因子: {selected}")
        logger.info("=" * 60)

        return results
