"""
因子回测系统 — 因子计算引擎
从原始行情/基本面/资金流数据计算 30+ 个量化因子
"""
import logging
import pandas as pd
import numpy as np
from typing import Optional

import factor_config as cfg

logger = logging.getLogger("factor_engine")


class FactorEngine:
    """因子计算引擎"""

    def __init__(self, data: dict[str, pd.DataFrame]):
        """
        参数:
            data: fetch_all() 返回的数据字典
                  keys: daily, daily_basic, moneyflow, limit_list, stock_basic
        """
        self.daily = data.get("daily", pd.DataFrame()).copy()
        self.daily_basic = data.get("daily_basic", pd.DataFrame()).copy()
        self.moneyflow = data.get("moneyflow", pd.DataFrame()).copy()
        self.limit_list = data.get("limit_list", pd.DataFrame()).copy()
        self.stock_basic = data.get("stock_basic", pd.DataFrame()).copy()

        if len(self.daily) == 0:
            raise ValueError("daily 数据为空，无法计算因子")

        # 确保排序
        self.daily.sort_values(["ts_code", "trade_date"], inplace=True)
        self.daily.reset_index(drop=True, inplace=True)

        logger.info(f"因子引擎初始化: {self.daily['ts_code'].nunique()} 只股票, "
                    f"{self.daily['trade_date'].nunique()} 个交易日")

    # ==========================================================
    # 技术因子
    # ==========================================================

    def _compute_ema(self, series: pd.Series, span: int) -> pd.Series:
        return series.ewm(span=span, adjust=False).mean()

    def _compute_sma(self, series: pd.Series, window: int) -> pd.Series:
        return series.rolling(window=window, min_periods=window).mean()

    def compute_technical_factors(self) -> pd.DataFrame:
        """计算全部技术因子，返回 DataFrame (index 对齐 self.daily)"""
        logger.info("📐 计算技术因子...")
        df = self.daily.copy()
        result = pd.DataFrame(index=df.index)
        result["ts_code"] = df["ts_code"]
        result["trade_date"] = df["trade_date"]

        grouped = df.groupby("ts_code")

        # --- MACD ---
        logger.info("  MACD...")
        ema12 = grouped["close"].transform(lambda x: self._compute_ema(x, 12))
        ema26 = grouped["close"].transform(lambda x: self._compute_ema(x, 26))
        dif = ema12 - ema26
        dea = df.groupby("ts_code").apply(
            lambda g: self._compute_ema(dif.loc[g.index], 9)
        ).droplevel(0).sort_index()
        result["macd_diff"] = dif - dea
        # MACD 金叉: DIF 上穿 DEA
        prev_dif = grouped.apply(lambda g: dif.loc[g.index].shift(1)).droplevel(0).sort_index()
        prev_dea = grouped.apply(lambda g: dea.loc[g.index].shift(1)).droplevel(0).sort_index()
        result["macd_golden_cross"] = ((dif > dea) & (prev_dif <= prev_dea)).astype(int)

        # --- KDJ ---
        logger.info("  KDJ...")
        low9 = grouped["low"].transform(lambda x: x.rolling(9, min_periods=9).min())
        high9 = grouped["high"].transform(lambda x: x.rolling(9, min_periods=9).max())
        rsv = (df["close"] - low9) / (high9 - low9 + 1e-10) * 100
        # K, D 用 EMA 平滑
        k_val = grouped.apply(
            lambda g: rsv.loc[g.index].ewm(com=2, adjust=False).mean()
        ).droplevel(0).sort_index()
        d_val = grouped.apply(
            lambda g: k_val.loc[g.index].ewm(com=2, adjust=False).mean()
        ).droplevel(0).sort_index()
        prev_k = grouped.apply(lambda g: k_val.loc[g.index].shift(1)).droplevel(0).sort_index()
        prev_d = grouped.apply(lambda g: d_val.loc[g.index].shift(1)).droplevel(0).sort_index()
        result["kdj_golden_cross"] = ((k_val > d_val) & (prev_k <= prev_d)).astype(int)

        # --- RSI14 ---
        logger.info("  RSI...")
        delta = grouped["close"].diff()
        gain = delta.clip(lower=0)
        loss = (-delta).clip(lower=0)
        avg_gain = grouped.apply(lambda g: gain.loc[g.index].rolling(14, min_periods=14).mean()).droplevel(0).sort_index()
        avg_loss = grouped.apply(lambda g: loss.loc[g.index].rolling(14, min_periods=14).mean()).droplevel(0).sort_index()
        rs = avg_gain / (avg_loss + 1e-10)
        result["rsi_14"] = 100 - 100 / (1 + rs)

        # --- 布林带位置 ---
        logger.info("  布林带...")
        ma20 = grouped["close"].transform(lambda x: x.rolling(20, min_periods=20).mean())
        std20 = grouped["close"].transform(lambda x: x.rolling(20, min_periods=20).std())
        upper = ma20 + 2 * std20
        lower = ma20 - 2 * std20
        result["boll_position"] = (df["close"] - lower) / (upper - lower + 1e-10)

        # --- 均线系列 ---
        logger.info("  均线...")
        ma5 = grouped["close"].transform(lambda x: x.rolling(5, min_periods=5).mean())
        ma10 = grouped["close"].transform(lambda x: x.rolling(10, min_periods=10).mean())
        ma60 = grouped["close"].transform(lambda x: x.rolling(60, min_periods=60).mean())

        result["ma5_above_ma20"] = (ma5 > ma20).astype(int)

        # 均线收敛度: 标准差 / 均价
        ma_stack = pd.concat([ma5, ma10, ma20], axis=1)
        ma_stack.columns = ["ma5", "ma10", "ma20"]
        result["ma_convergence"] = ma_stack.std(axis=1) / ma_stack.mean(axis=1)

        # 多头排列评分 (0~4)
        result["ma_trend_score"] = (
            (ma5 > ma10).astype(int) +
            (ma10 > ma20).astype(int) +
            (ma20 > ma60).astype(int) +
            (df["close"] > ma5).astype(int)
        )

        # --- 量比 ---
        logger.info("  量价...")
        vol5 = grouped["vol"].transform(lambda x: x.rolling(5, min_periods=5).mean())
        result["volume_ratio"] = df["vol"] / (vol5 + 1e-10)

        # --- 价量相关性 (5日) ---
        def _price_vol_corr(g):
            return g["close"].rolling(5, min_periods=5).corr(g["vol"])
        result["price_volume_corr"] = grouped.apply(_price_vol_corr).droplevel(0).sort_index()

        # --- ATR% ---
        logger.info("  ATR...")
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - df["pre_close"]).abs(),
            (df["low"] - df["pre_close"]).abs()
        ], axis=1).max(axis=1)
        atr14 = grouped.apply(lambda g: tr.loc[g.index].rolling(14, min_periods=14).mean()).droplevel(0).sort_index()
        result["atr_pct"] = atr14 / (df["close"] + 1e-10)

        # --- 涨跌幅 ---
        logger.info("  涨跌幅...")
        result["close_change_5d"] = grouped["close"].transform(
            lambda x: x.pct_change(periods=5)
        )
        result["close_change_20d"] = grouped["close"].transform(
            lambda x: x.pct_change(periods=20)
        )

        # --- 距离峰值 ---
        high60 = grouped["high"].transform(lambda x: x.rolling(60, min_periods=20).max())
        result["high_from_peak"] = df["close"] / (high60 + 1e-10)

        # --- 从低点反弹 ---
        low20 = grouped["low"].transform(lambda x: x.rolling(20, min_periods=10).min())
        result["low_bounce"] = df["close"] / (low20 + 1e-10)

        # --- 跳空高开 ---
        result["gap_up"] = (df["open"] > df["pre_close"]).astype(int)

        # --- 连续上涨天数 ---
        up = (df["pct_chg"] > 0).astype(int)

        def _consecutive_up(g):
            s = up.loc[g.index]
            cumsum = s.cumsum()
            reset = cumsum - cumsum.where(s == 0).ffill().fillna(0)
            return reset
        result["consecutive_up"] = grouped.apply(_consecutive_up).droplevel(0).sort_index()

        logger.info(f"  ✅ 技术因子计算完成: {len([c for c in result.columns if c not in ['ts_code','trade_date']])} 个")
        return result

    # ==========================================================
    # 基本面因子
    # ==========================================================

    def compute_fundamental_factors(self) -> pd.DataFrame:
        """计算基本面因子"""
        logger.info("📊 计算基本面因子...")

        if len(self.daily_basic) == 0:
            logger.warning("  daily_basic 数据为空，跳过基本面因子")
            return pd.DataFrame()

        db = self.daily_basic.copy()
        result = pd.DataFrame()
        result["ts_code"] = db["ts_code"]
        result["trade_date"] = db["trade_date"]

        result["pe_ttm"] = db["pe_ttm"]
        result["pb"] = db["pb"]
        result["total_mv_log"] = np.log(db["total_mv"].clip(lower=1))
        result["circ_mv_log"] = np.log(db["circ_mv"].clip(lower=1))
        result["turnover_rate"] = db["turnover_rate"]

        # 5日均换手率
        db.sort_values(["ts_code", "trade_date"], inplace=True)
        result["turnover_rate_5d"] = db.groupby("ts_code")["turnover_rate"].transform(
            lambda x: x.rolling(5, min_periods=3).mean()
        )

        logger.info(f"  ✅ 基本面因子: {len([c for c in result.columns if c not in ['ts_code','trade_date']])} 个")
        return result

    # ==========================================================
    # 资金面因子
    # ==========================================================

    def compute_moneyflow_factors(self) -> pd.DataFrame:
        """计算资金面因子"""
        logger.info("💰 计算资金面因子...")

        if len(self.moneyflow) == 0:
            logger.warning("  moneyflow 数据为空，跳过资金面因子")
            return pd.DataFrame()

        mf = self.moneyflow.copy()
        result = pd.DataFrame()
        result["ts_code"] = mf["ts_code"]
        result["trade_date"] = mf["trade_date"]

        result["net_mf_amount"] = mf["net_mf_amount"]

        # 主力净流入 / 总成交: 需要合并日线数据
        if len(self.daily) > 0:
            daily_amount = self.daily[["ts_code", "trade_date", "amount"]].copy()
            merged = mf.merge(daily_amount, on=["ts_code", "trade_date"], how="left")
            result["net_mf_pct"] = merged["net_mf_amount"] / (merged["amount"] * 10 + 1e-10)
        else:
            result["net_mf_pct"] = np.nan

        logger.info(f"  ✅ 资金面因子: {len([c for c in result.columns if c not in ['ts_code','trade_date']])} 个")
        return result

    # ==========================================================
    # 情绪因子（市场维度）
    # ==========================================================

    def compute_sentiment_factors(self) -> pd.DataFrame:
        """计算情绪因子（全市场维度，对每只股票赋相同值）"""
        logger.info("🎯 计算情绪因子...")

        trade_dates = sorted(self.daily["trade_date"].unique())
        records = []

        for td in trade_dates:
            day_data = self.daily[self.daily["trade_date"] == td]
            rec = {"trade_date": td}

            # 全市场上涨比例
            n_total = len(day_data)
            n_up = (day_data["pct_chg"] > 0).sum()
            rec["up_pct_market"] = n_up / max(n_total, 1)

            # 全市场平均换手率
            if len(self.daily_basic) > 0:
                db_day = self.daily_basic[self.daily_basic["trade_date"] == td]
                rec["avg_turnover_market"] = db_day["turnover_rate"].mean() if len(db_day) > 0 else np.nan
            else:
                rec["avg_turnover_market"] = np.nan

            # 涨停/跌停统计
            if len(self.limit_list) > 0:
                ll_day = self.limit_list[self.limit_list["trade_date"] == td]
                rec["limit_up_count"] = (ll_day["limit"] == "U").sum() if "limit" in ll_day.columns else 0
                rec["limit_down_count"] = (ll_day["limit"] == "D").sum() if "limit" in ll_day.columns else 0
            else:
                rec["limit_up_count"] = 0
                rec["limit_down_count"] = 0

            records.append(rec)

        sentiment_market = pd.DataFrame(records)

        # 展开到每只股票
        all_codes = self.daily[["ts_code", "trade_date"]].drop_duplicates()
        result = all_codes.merge(sentiment_market, on="trade_date", how="left")

        logger.info(f"  ✅ 情绪因子: {len([c for c in result.columns if c not in ['ts_code','trade_date']])} 个")
        return result

    # ==========================================================
    # 主入口
    # ==========================================================

    def compute_all_factors(self, start_date: str = None, end_date: str = None) -> pd.DataFrame:
        """
        计算全部因子，返回 DataFrame:
        columns: ts_code, trade_date, factor_1, factor_2, ..., close, pct_chg
        """
        logger.info("=" * 60)
        logger.info("开始计算全部因子")
        logger.info("=" * 60)

        # 技术因子
        tech = self.compute_technical_factors()

        # 基本面因子
        fund = self.compute_fundamental_factors()

        # 资金面因子
        money = self.compute_moneyflow_factors()

        # 情绪因子
        sent = self.compute_sentiment_factors()

        # 合并
        result = tech.copy()

        if len(fund) > 0:
            fund_cols = [c for c in fund.columns if c not in ["ts_code", "trade_date"]]
            result = result.merge(fund[["ts_code", "trade_date"] + fund_cols],
                                  on=["ts_code", "trade_date"], how="left")

        if len(money) > 0:
            money_cols = [c for c in money.columns if c not in ["ts_code", "trade_date"]]
            result = result.merge(money[["ts_code", "trade_date"] + money_cols],
                                  on=["ts_code", "trade_date"], how="left")

        if len(sent) > 0:
            sent_cols = [c for c in sent.columns if c not in ["ts_code", "trade_date"]]
            result = result.merge(sent[["ts_code", "trade_date"] + sent_cols],
                                  on=["ts_code", "trade_date"], how="left")

        # 附加 close 和 pct_chg 用于回测
        result = result.merge(
            self.daily[["ts_code", "trade_date", "close", "pct_chg", "amount"]],
            on=["ts_code", "trade_date"], how="left"
        )

        # 过滤时间范围
        if start_date:
            result = result[result["trade_date"] >= start_date]
        if end_date:
            result = result[result["trade_date"] <= end_date]

        factor_cols = [c for c in result.columns if c not in ["ts_code", "trade_date", "close", "pct_chg", "amount"]]
        logger.info(f"=" * 60)
        logger.info(f"✅ 全部因子计算完成!")
        logger.info(f"  总因子数: {len(factor_cols)}")
        logger.info(f"  数据形状: {result.shape}")
        logger.info(f"  股票数: {result['ts_code'].nunique()}")
        logger.info(f"  日期范围: {result['trade_date'].min()} ~ {result['trade_date'].max()}")
        logger.info(f"=" * 60)

        return result

    def get_factor_list(self) -> list[str]:
        """返回所有因子名称"""
        return cfg.ALL_FACTORS


if __name__ == "__main__":
    from factor_data_fetcher import FactorDataFetcher
    fetcher = FactorDataFetcher()
    data = fetcher.load_all_data()
    engine = FactorEngine(data)
    factors = engine.compute_all_factors()
    print(factors.head())
    print(f"\n因子列表: {engine.get_factor_list()}")
