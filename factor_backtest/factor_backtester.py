"""
因子回测系统 — 回测引擎
计算因子胜率、IC/IR 信息比率、分组回测
"""
import logging
import pandas as pd
import numpy as np
# scipy 已移除 — 使用纯 numpy 实现相关性计算

import factor_config as cfg

logger = logging.getLogger("factor_backtester")


def _numpy_pearsonr(x, y):
    """纯 numpy 实现 Pearson 相关系数"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 3:
        return np.nan
    xm, ym = x - x.mean(), y - y.mean()
    denom = np.sqrt((xm ** 2).sum() * (ym ** 2).sum())
    if denom == 0:
        return np.nan
    return float((xm * ym).sum() / denom)


def _numpy_spearmanr(x, y):
    """纯 numpy 实现 Spearman 秩相关系数 = Pearson(rank(x), rank(y))"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 3:
        return np.nan
    from pandas import Series
    rx = Series(x).rank().values
    ry = Series(y).rank().values
    return _numpy_pearsonr(rx, ry)


class FactorBacktester:
    """因子回测引擎"""

    def __init__(self, factors_df: pd.DataFrame,
                 holding_periods: list[int] = None):
        """
        参数:
            factors_df: FactorEngine.compute_all_factors() 的输出
                        必须含 ts_code, trade_date, close, pct_chg + 因子列
            holding_periods: 持有天数列表, e.g. [1, 3, 5, 10, 20]
        """
        self.df = factors_df.copy()
        self.holding_periods = holding_periods or cfg.HOLDING_PERIODS
        self.forward_returns = None

        # 识别因子列
        non_factor_cols = {"ts_code", "trade_date", "close", "pct_chg", "amount"}
        self.factor_cols = [c for c in self.df.columns if c not in non_factor_cols]

        logger.info(f"回测引擎初始化: {len(self.factor_cols)} 个因子, "
                    f"持有期 {self.holding_periods}")

    # ==========================================================
    # 计算前瞻收益
    # ==========================================================

    def compute_forward_returns(self) -> pd.DataFrame:
        """
        计算各持有期的前瞻收益率
        新增列: fwd_ret_1, fwd_ret_3, fwd_ret_5, ...
        """
        if self.forward_returns is not None:
            return self.forward_returns

        logger.info("📈 计算前瞻收益...")
        df = self.df.copy()
        df.sort_values(["ts_code", "trade_date"], inplace=True)

        for n in self.holding_periods:
            col_name = f"fwd_ret_{n}"
            df[col_name] = df.groupby("ts_code")["close"].transform(
                lambda x: x.shift(-n) / x - 1
            )
            valid = df[col_name].notna().sum()
            logger.info(f"  fwd_ret_{n}: {valid} 个有效值")

        self.forward_returns = df
        return df

    # ==========================================================
    # 胜率回测
    # ==========================================================

    def run_winrate_test(self, factor_name: str,
                         threshold: float = None,
                         direction: str = "auto") -> dict:
        """
        计算因子信号的胜率

        对于二值因子 (0/1)：计算 factor==1 时的胜率
        对于连续因子：按阈值或中位数分组

        返回 dict:
        {
            'factor': 'xxx',
            'signal_count': 123,
            'winrate_1d': 0.55,
            'winrate_3d': 0.58,
            ...
            'avg_ret_1d': 0.012,
            'avg_ret_3d': 0.025,
            ...
        }
        """
        df = self.compute_forward_returns()

        if factor_name not in df.columns:
            logger.warning(f"因子 {factor_name} 不存在")
            return {}

        result = {"factor": factor_name}
        factor_vals = df[factor_name].dropna()

        # 判断是否为二值因子
        unique_vals = factor_vals.unique()
        is_binary = set(unique_vals).issubset({0, 1, 0.0, 1.0})

        if is_binary:
            signal_mask = df[factor_name] == 1
        elif threshold is not None:
            signal_mask = df[factor_name] >= threshold
        else:
            # 用中位数作为阈值
            median_val = factor_vals.median()
            signal_mask = df[factor_name] >= median_val
            result["threshold"] = float(median_val)

        signal_df = df[signal_mask]
        result["signal_count"] = len(signal_df)

        for n in self.holding_periods:
            ret_col = f"fwd_ret_{n}"
            valid = signal_df[ret_col].dropna()
            if len(valid) > 0:
                result[f"winrate_{n}d"] = float((valid > 0).mean())
                result[f"avg_ret_{n}d"] = float(valid.mean())
                result[f"median_ret_{n}d"] = float(valid.median())
            else:
                result[f"winrate_{n}d"] = np.nan
                result[f"avg_ret_{n}d"] = np.nan
                result[f"median_ret_{n}d"] = np.nan

        return result

    # ==========================================================
    # IC 分析
    # ==========================================================

    def run_ic_analysis(self, factor_name: str) -> dict:
        """
        计算因子的 IC (Information Coefficient) 分析

        返回 dict:
        {
            'factor': 'xxx',
            'ic_mean_1d': 0.03,   'ir_1d': 0.5, 't_stat_1d': 2.5,
            'ic_mean_3d': 0.035,  ...
        }
        """
        df = self.compute_forward_returns()

        if factor_name not in df.columns:
            return {}

        result = {"factor": factor_name}
        trade_dates = sorted(df["trade_date"].unique())

        for n in self.holding_periods:
            ret_col = f"fwd_ret_{n}"
            ic_list = []

            for td in trade_dates:
                day_df = df[df["trade_date"] == td][[factor_name, ret_col]].dropna()
                if len(day_df) < cfg.MIN_STOCKS_PER_DAY:
                    continue

                if cfg.IC_METHOD == "spearman":
                    ic = _numpy_spearmanr(day_df[factor_name].values, day_df[ret_col].values)
                else:
                    ic = _numpy_pearsonr(day_df[factor_name].values, day_df[ret_col].values)

                if not np.isnan(ic):
                    ic_list.append(ic)

            if len(ic_list) > 5:
                ic_arr = np.array(ic_list)
                ic_mean = ic_arr.mean()
                ic_std = ic_arr.std()
                ir = ic_mean / (ic_std + 1e-10)
                t_stat = ic_mean / (ic_std / np.sqrt(len(ic_arr)) + 1e-10)

                result[f"ic_mean_{n}d"] = float(ic_mean)
                result[f"ic_std_{n}d"] = float(ic_std)
                result[f"ir_{n}d"] = float(ir)
                result[f"t_stat_{n}d"] = float(t_stat)
                result[f"ic_count_{n}d"] = len(ic_list)
                result[f"ic_positive_pct_{n}d"] = float((ic_arr > 0).mean())
            else:
                result[f"ic_mean_{n}d"] = np.nan
                result[f"ir_{n}d"] = np.nan
                result[f"t_stat_{n}d"] = np.nan

        return result

    # ==========================================================
    # 分组回测
    # ==========================================================

    def run_group_test(self, factor_name: str,
                       n_groups: int = None) -> pd.DataFrame:
        """
        分组回测：按因子值排序分 N 组，计算各组平均收益

        返回 DataFrame:
        columns: group, avg_ret_1d, avg_ret_3d, ..., count
        """
        n_groups = n_groups or cfg.N_GROUPS
        df = self.compute_forward_returns()

        if factor_name not in df.columns:
            return pd.DataFrame()

        trade_dates = sorted(df["trade_date"].unique())
        group_returns = {g: {f"ret_{n}d": [] for n in self.holding_periods}
                         for g in range(1, n_groups + 1)}

        for td in trade_dates:
            day_df = df[df["trade_date"] == td].dropna(subset=[factor_name])
            if len(day_df) < n_groups * 10:
                continue

            # 按因子值排序分组
            day_df = day_df.copy()
            day_df["group"] = pd.qcut(
                day_df[factor_name].rank(method="first"),
                q=n_groups, labels=range(1, n_groups + 1)
            )

            for g in range(1, n_groups + 1):
                g_df = day_df[day_df["group"] == g]
                for n in self.holding_periods:
                    ret_col = f"fwd_ret_{n}"
                    vals = g_df[ret_col].dropna()
                    if len(vals) > 0:
                        group_returns[g][f"ret_{n}d"].append(vals.mean())

        # 汇总
        records = []
        for g in range(1, n_groups + 1):
            rec = {"group": f"Q{g}"}
            for n in self.holding_periods:
                vals = group_returns[g][f"ret_{n}d"]
                if vals:
                    rec[f"avg_ret_{n}d"] = np.mean(vals)
                    rec[f"sharpe_{n}d"] = np.mean(vals) / (np.std(vals) + 1e-10)
                else:
                    rec[f"avg_ret_{n}d"] = np.nan
                    rec[f"sharpe_{n}d"] = np.nan
            records.append(rec)

        # 增加多空组合 (Q5 - Q1)
        if len(records) >= 2:
            ls_rec = {"group": f"Q{n_groups}-Q1"}
            for n in self.holding_periods:
                ret_top = records[-1].get(f"avg_ret_{n}d", np.nan)
                ret_bot = records[0].get(f"avg_ret_{n}d", np.nan)
                if not np.isnan(ret_top) and not np.isnan(ret_bot):
                    ls_rec[f"avg_ret_{n}d"] = ret_top - ret_bot
                else:
                    ls_rec[f"avg_ret_{n}d"] = np.nan
            records.append(ls_rec)

        return pd.DataFrame(records)

    # ==========================================================
    # 单调性检验
    # ==========================================================

    def check_monotonicity(self, group_df: pd.DataFrame,
                            period: int = 5) -> float:
        """
        检验分组收益是否单调
        返回 Spearman 相关系数（1.0 完美单调递增，-1.0 完美单调递减）
        """
        col = f"avg_ret_{period}d"
        if col not in group_df.columns:
            return np.nan

        # 排除多空组合行
        data = group_df[group_df["group"].str.startswith("Q") &
                        ~group_df["group"].str.contains("-")]

        vals = data[col].dropna().values
        if len(vals) < 3:
            return np.nan

        corr = _numpy_spearmanr(np.arange(len(vals)), vals)
        return float(corr) if not np.isnan(corr) else np.nan

    # ==========================================================
    # 全因子回测
    # ==========================================================

    def run_all_factors(self) -> dict:
        """
        一键回测全部因子

        返回 dict:
        {
            'winrate': pd.DataFrame,     # 胜率表
            'ic_analysis': pd.DataFrame, # IC/IR 分析表
            'group_tests': dict[str, pd.DataFrame],  # 各因子分组回测
            'summary': pd.DataFrame,     # 汇总排名
        }
        """
        logger.info("=" * 60)
        logger.info("🚀 开始全因子回测")
        logger.info("=" * 60)

        # 确保前瞻收益已计算
        self.compute_forward_returns()

        winrate_records = []
        ic_records = []
        group_tests = {}
        summary_records = []

        for i, factor in enumerate(self.factor_cols):
            logger.info(f"[{i+1}/{len(self.factor_cols)}] 回测因子: {factor}")

            # 跳过无效因子
            valid_count = self.df[factor].notna().sum()
            if valid_count < 100:
                logger.warning(f"  跳过 {factor}: 有效值仅 {valid_count}")
                continue

            # 1. 胜率
            wr = self.run_winrate_test(factor)
            if wr:
                winrate_records.append(wr)

            # 2. IC 分析
            ic = self.run_ic_analysis(factor)
            if ic:
                ic_records.append(ic)

            # 3. 分组回测
            gt = self.run_group_test(factor)
            if len(gt) > 0:
                group_tests[factor] = gt

            # 4. 汇总
            mono_5d = self.check_monotonicity(gt, 5) if len(gt) > 0 else np.nan
            summary = {
                "factor": factor,
                "valid_count": int(valid_count),
                "monotonicity_5d": mono_5d,
            }
            if wr:
                summary["winrate_5d"] = wr.get("winrate_5d", np.nan)
                summary["avg_ret_5d"] = wr.get("avg_ret_5d", np.nan)
            if ic:
                summary["ic_mean_5d"] = ic.get("ic_mean_5d", np.nan)
                summary["ir_5d"] = ic.get("ir_5d", np.nan)
                summary["t_stat_5d"] = ic.get("t_stat_5d", np.nan)

            summary_records.append(summary)

        # 构建结果
        results = {
            "winrate": pd.DataFrame(winrate_records),
            "ic_analysis": pd.DataFrame(ic_records),
            "group_tests": group_tests,
            "summary": pd.DataFrame(summary_records),
        }

        # 按 abs(IC) 排序
        if len(results["summary"]) > 0:
            results["summary"]["abs_ic_5d"] = results["summary"]["ic_mean_5d"].abs()
            results["summary"].sort_values("abs_ic_5d", ascending=False, inplace=True)

        logger.info("=" * 60)
        logger.info(f"✅ 全因子回测完成!")
        logger.info(f"  已回测因子数: {len(summary_records)}")
        if len(results['summary']) > 0:
            top3 = results['summary'].head(3)
            logger.info(f"  TOP3 因子 (by |IC|):")
            for _, row in top3.iterrows():
                logger.info(f"    {row['factor']}: IC={row.get('ic_mean_5d', 'N/A'):.4f}, "
                            f"IR={row.get('ir_5d', 'N/A'):.3f}")
        logger.info("=" * 60)

        return results


if __name__ == "__main__":
    from factor_data_fetcher import FactorDataFetcher
    from factor_engine import FactorEngine

    fetcher = FactorDataFetcher()
    data = fetcher.load_all_data()
    engine = FactorEngine(data)
    factors = engine.compute_all_factors()

    bt = FactorBacktester(factors)
    results = bt.run_all_factors()

    print("\n=== 因子汇总排名 ===")
    print(results["summary"].to_string(index=False))
