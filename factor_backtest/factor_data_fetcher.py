"""
因子回测系统 — 数据下载与缓存模块
从 Tushare 下载日线行情、基本面、资金流等数据
"""
import os
import time
import logging
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

import factor_config as cfg

logger = logging.getLogger("factor_fetcher")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")


class FactorDataFetcher:
    """Tushare 数据下载器，带本地缓存"""

    def __init__(self, token: str = None):
        import tushare as ts
        # 加载 token 和代理 URL
        loaded_token, loaded_url = cfg.load_tushare_config()
        self.token = token or loaded_token
        if not self.token:
            raise ValueError("Tushare Token 未配置！请设置环境变量 TUSHARE_TOKEN 或在 factor_config.py 中配置")
        ts.set_token(self.token)
        self.pro = ts.pro_api(self.token)

        # 如果有代理 URL，重定向 API 请求（兼容 YOGA 系统的 Tushare 代理）
        if loaded_url:
            try:
                # [V14.1-fix] 官方token直连不需要覆盖URL # self.pro._DataApi__http_url = loaded_url
                logger.info(f"  Tushare 代理: {loaded_url}")
            except Exception:
                pass
        self.data_dir = cfg.DATA_DIR

    # ----------------------------------------------------------
    # 内部工具
    # ----------------------------------------------------------
    def _cache_path(self, name: str) -> str:
        return os.path.join(self.data_dir, f"{name}.csv")

    def _load_cache(self, name: str) -> pd.DataFrame | None:
        path = self._cache_path(name)
        if os.path.exists(path):
            df = pd.read_csv(path, dtype={"ts_code": str, "trade_date": str, "cal_date": str})
            logger.info(f"  从缓存加载 {name}: {len(df)} 行")
            return df
        return None

    def _save_cache(self, name: str, df: pd.DataFrame):
        path = self._cache_path(name)
        df.to_csv(path, index=False)
        logger.info(f"  已缓存 {name}: {len(df)} 行 → {path}")

    def _api_call(self, func, **kwargs) -> pd.DataFrame:
        """带重试和频率控制的 API 调用"""
        for attempt in range(cfg.API_RETRY_TIMES):
            try:
                time.sleep(cfg.API_CALL_INTERVAL)
                result = func(**kwargs)
                if result is not None and len(result) > 0:
                    return result
                return pd.DataFrame()
            except Exception as e:
                if attempt < cfg.API_RETRY_TIMES - 1:
                    logger.warning(f"  API 调用失败 (尝试 {attempt+1}): {e}, {cfg.API_RETRY_DELAY}s 后重试")
                    time.sleep(cfg.API_RETRY_DELAY)
                else:
                    logger.error(f"  API 调用最终失败: {e}")
                    return pd.DataFrame()

    # ----------------------------------------------------------
    # 获取交易日历
    # ----------------------------------------------------------
    def get_trade_dates(self, start_date: str, end_date: str) -> list[str]:
        """获取指定范围内的交易日"""
        cache = self._load_cache("trade_cal")
        if cache is not None and len(cache) > 0:
            cache["cal_date"] = cache["cal_date"].astype(str)
            dates = cache[
                (cache["cal_date"] >= start_date) &
                (cache["cal_date"] <= end_date) &
                (cache["is_open"] == 1)
            ]["cal_date"].tolist()
            if dates:
                return sorted(dates)

        logger.info("下载交易日历...")
        df = self._api_call(
            self.pro.trade_cal,
            exchange="SSE",
            start_date=start_date,
            end_date=end_date,
            fields="cal_date,is_open"
        )
        if len(df) > 0:
            self._save_cache("trade_cal", df)
            return sorted(df[df["is_open"] == 1]["cal_date"].tolist())
        return []

    # ----------------------------------------------------------
    # 下载日线行情
    # ----------------------------------------------------------
    def fetch_daily_quotes(self, start_date: str, end_date: str,
                           use_cache: bool = True) -> pd.DataFrame:
        """
        下载全市场日线行情
        返回列: ts_code, trade_date, open, high, low, close, pre_close,
                change, pct_chg, vol, amount
        """
        cache_name = f"daily_{start_date}_{end_date}"
        if use_cache:
            cached = self._load_cache(cache_name)
            if cached is not None:
                return cached

        logger.info(f"📊 下载日线行情: {start_date} ~ {end_date}")
        trade_dates = self.get_trade_dates(start_date, end_date)
        logger.info(f"  共 {len(trade_dates)} 个交易日")

        frames = []
        for i, td in enumerate(trade_dates):
            if (i + 1) % 20 == 0:
                logger.info(f"  进度: {i+1}/{len(trade_dates)} ({td})")
            df = self._api_call(
                self.pro.daily,
                trade_date=td,
                fields="ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"
            )
            if len(df) > 0:
                frames.append(df)

        if not frames:
            logger.warning("未获取到任何日线数据")
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result.sort_values(["ts_code", "trade_date"], inplace=True)
        self._save_cache(cache_name, result)
        logger.info(f"✅ 日线行情下载完成: {len(result)} 行, {result['ts_code'].nunique()} 只股票")
        return result

    # ----------------------------------------------------------
    # 下载每日基础指标
    # ----------------------------------------------------------
    def fetch_daily_basic(self, start_date: str, end_date: str,
                          use_cache: bool = True) -> pd.DataFrame:
        """
        下载每日基本面指标
        返回列: ts_code, trade_date, pe_ttm, pb, total_mv, circ_mv,
                turnover_rate, turnover_rate_f, volume_ratio
        """
        cache_name = f"daily_basic_{start_date}_{end_date}"
        if use_cache:
            cached = self._load_cache(cache_name)
            if cached is not None:
                return cached

        logger.info(f"📊 下载基本面数据: {start_date} ~ {end_date}")
        trade_dates = self.get_trade_dates(start_date, end_date)

        frames = []
        for i, td in enumerate(trade_dates):
            if (i + 1) % 20 == 0:
                logger.info(f"  进度: {i+1}/{len(trade_dates)} ({td})")
            df = self._api_call(
                self.pro.daily_basic,
                trade_date=td,
                fields="ts_code,trade_date,pe_ttm,pb,total_mv,circ_mv,turnover_rate,turnover_rate_f,volume_ratio"
            )
            if len(df) > 0:
                frames.append(df)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result.sort_values(["ts_code", "trade_date"], inplace=True)
        self._save_cache(cache_name, result)
        logger.info(f"✅ 基本面数据下载完成: {len(result)} 行")
        return result

    # ----------------------------------------------------------
    # 下载资金流向
    # ----------------------------------------------------------
    def fetch_moneyflow(self, start_date: str, end_date: str,
                        use_cache: bool = True) -> pd.DataFrame:
        """
        下载个股资金流向
        返回列: ts_code, trade_date, buy_sm_amount, sell_sm_amount,
                buy_lg_amount, sell_lg_amount, net_mf_amount
        """
        cache_name = f"moneyflow_{start_date}_{end_date}"
        if use_cache:
            cached = self._load_cache(cache_name)
            if cached is not None:
                return cached

        logger.info(f"💰 下载资金流向: {start_date} ~ {end_date}")
        trade_dates = self.get_trade_dates(start_date, end_date)

        frames = []
        for i, td in enumerate(trade_dates):
            if (i + 1) % 20 == 0:
                logger.info(f"  进度: {i+1}/{len(trade_dates)} ({td})")
            df = self._api_call(
                self.pro.moneyflow,
                trade_date=td,
                fields="ts_code,trade_date,buy_sm_amount,sell_sm_amount,"
                       "buy_md_amount,sell_md_amount,"
                       "buy_lg_amount,sell_lg_amount,"
                       "buy_elg_amount,sell_elg_amount,net_mf_amount"
            )
            if len(df) > 0:
                frames.append(df)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result.sort_values(["ts_code", "trade_date"], inplace=True)
        self._save_cache(cache_name, result)
        logger.info(f"✅ 资金流向下载完成: {len(result)} 行")
        return result

    # ----------------------------------------------------------
    # 下载涨跌停统计
    # ----------------------------------------------------------
    def fetch_limit_list(self, start_date: str, end_date: str,
                         use_cache: bool = True) -> pd.DataFrame:
        """下载每日涨跌停列表"""
        cache_name = f"limit_list_{start_date}_{end_date}"
        if use_cache:
            cached = self._load_cache(cache_name)
            if cached is not None:
                return cached

        logger.info(f"🔒 下载涨跌停数据: {start_date} ~ {end_date}")
        trade_dates = self.get_trade_dates(start_date, end_date)

        frames = []
        for i, td in enumerate(trade_dates):
            if (i + 1) % 20 == 0:
                logger.info(f"  进度: {i+1}/{len(trade_dates)} ({td})")
            df = self._api_call(
                self.pro.limit_list_d,
                trade_date=td,
                fields=(
                    "trade_date,ts_code,name,close,pct_chg,limit,limit_amount,"
                    "first_time,last_time,open_times,industry"
                ),
            )
            if len(df) > 0:
                frames.append(df)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        self._save_cache(cache_name, result)
        logger.info(f"✅ 涨跌停数据下载完成: {len(result)} 行")
        return result

    # ----------------------------------------------------------
    # 下载股票基本信息（用于过滤）
    # ----------------------------------------------------------
    def fetch_stock_basic(self, use_cache: bool = True) -> pd.DataFrame:
        """下载股票基本信息"""
        cache_name = "stock_basic"
        if use_cache:
            cached = self._load_cache(cache_name)
            if cached is not None:
                return cached

        logger.info("📋 下载股票基本信息...")
        df = self._api_call(
            self.pro.stock_basic,
            exchange="",
            list_status="L",
            fields="ts_code,symbol,name,area,industry,market,list_date,is_hs"
        )
        if len(df) > 0:
            self._save_cache(cache_name, df)
        return df

    # ----------------------------------------------------------
    # 构建可交易股票池
    # ----------------------------------------------------------
    def build_universe(self, trade_date: str, daily_df: pd.DataFrame = None) -> list[str]:
        """
        构建指定交易日的可交易股票池
        过滤条件来自 factor_config.UNIVERSE_FILTER
        """
        basic = self.fetch_stock_basic()
        if basic is None or len(basic) == 0:
            return []

        codes = set(basic["ts_code"].tolist())
        f = cfg.UNIVERSE_FILTER

        # 排除北交所
        if f.get("exclude_bse"):
            codes = {c for c in codes if not c.startswith("8")}

        # 排除 ST
        if f.get("exclude_st"):
            st_names = basic[basic["name"].str.contains("ST", na=False)]["ts_code"].tolist()
            codes -= set(st_names)

        # 排除新股（上市不满 N 天）
        if f.get("exclude_new"):
            threshold = f.get("new_days_threshold", 60)
            td_dt = datetime.strptime(trade_date, "%Y%m%d")
            min_list_date = (td_dt - timedelta(days=threshold)).strftime("%Y%m%d")
            old_stocks = basic[basic["list_date"] <= min_list_date]["ts_code"].tolist()
            codes &= set(old_stocks)

        # 按成交额过滤（需要当日数据）
        if daily_df is not None and f.get("min_amount"):
            day_data = daily_df[daily_df["trade_date"] == trade_date]
            if len(day_data) > 0:
                # amount 单位：千元，转万元
                qualified = day_data[day_data["amount"] >= f["min_amount"] * 10]["ts_code"].tolist()
                codes &= set(qualified)

        # 按股价过滤
        if daily_df is not None and f.get("min_close"):
            day_data = daily_df[daily_df["trade_date"] == trade_date]
            if len(day_data) > 0:
                qualified = day_data[day_data["close"] >= f["min_close"]]["ts_code"].tolist()
                codes &= set(qualified)

        return sorted(codes)

    # ----------------------------------------------------------
    # 一键下载全部数据
    # ----------------------------------------------------------
    def fetch_all(self, start_date: str = None, end_date: str = None,
                  use_cache: bool = True) -> dict[str, pd.DataFrame]:
        """
        一键下载所有需要的数据
        返回 dict: { 'daily': df, 'daily_basic': df, 'moneyflow': df, ... }
        """
        start = start_date or cfg.DEFAULT_START_DATE
        end = end_date or cfg.DEFAULT_END_DATE
        logger.info(f"{'='*60}")
        logger.info(f"开始数据下载: {start} ~ {end}")
        logger.info(f"{'='*60}")

        data = {}
        data["daily"] = self.fetch_daily_quotes(start, end, use_cache)
        data["daily_basic"] = self.fetch_daily_basic(start, end, use_cache)
        data["moneyflow"] = self.fetch_moneyflow(start, end, use_cache)
        data["limit_list"] = self.fetch_limit_list(start, end, use_cache)
        data["stock_basic"] = self.fetch_stock_basic(use_cache)

        # 统一前保留 30 个交易日数据用于指标计算预热
        warmup_start = (datetime.strptime(start, "%Y%m%d") - timedelta(days=60)).strftime("%Y%m%d")
        if warmup_start < start:
            logger.info(f"📊 下载预热数据: {warmup_start} ~ {start}")
            warmup_daily = self.fetch_daily_quotes(warmup_start, start, use_cache)
            if len(warmup_daily) > 0 and len(data["daily"]) > 0:
                data["daily"] = pd.concat([warmup_daily, data["daily"]], ignore_index=True)
                data["daily"].drop_duplicates(subset=["ts_code", "trade_date"], inplace=True)
                data["daily"].sort_values(["ts_code", "trade_date"], inplace=True)

            warmup_basic = self.fetch_daily_basic(warmup_start, start, use_cache)
            if len(warmup_basic) > 0 and len(data["daily_basic"]) > 0:
                data["daily_basic"] = pd.concat([warmup_basic, data["daily_basic"]], ignore_index=True)
                data["daily_basic"].drop_duplicates(subset=["ts_code", "trade_date"], inplace=True)
                data["daily_basic"].sort_values(["ts_code", "trade_date"], inplace=True)

        total_rows = sum(len(v) for v in data.values())
        logger.info(f"{'='*60}")
        logger.info(f"✅ 数据下载完成! 总计 {total_rows:,} 行")
        logger.info(f"{'='*60}")
        return data

    # ----------------------------------------------------------
    # 加载已缓存数据
    # ----------------------------------------------------------
    def load_all_data(self, start_date: str = None, end_date: str = None) -> dict[str, pd.DataFrame]:
        """加载指定时间范围的已缓存数据"""
        start = start_date or cfg.DEFAULT_START_DATE
        end = end_date or cfg.DEFAULT_END_DATE
        warmup_start = (datetime.strptime(start, "%Y%m%d") - timedelta(days=60)).strftime("%Y%m%d")

        data = {}
        for name in ["daily", "daily_basic", "moneyflow", "limit_list", "stock_basic"]:
            # 尝试加载主数据
            if name == "stock_basic":
                cached = self._load_cache(name)
            else:
                cached = self._load_cache(f"{name}_{start}_{end}")
                # 合并预热数据
                warmup = self._load_cache(f"{name}_{warmup_start}_{start}")
                if cached is not None and warmup is not None:
                    cached = pd.concat([warmup, cached], ignore_index=True)
                    cached.drop_duplicates(subset=["ts_code", "trade_date"], inplace=True)
                    cached.sort_values(["ts_code", "trade_date"], inplace=True)

            data[name] = cached if cached is not None else pd.DataFrame()

        return data


if __name__ == "__main__":
    fetcher = FactorDataFetcher()
    data = fetcher.fetch_all()
    for name, df in data.items():
        print(f"  {name}: {df.shape if len(df) > 0 else '(空)'}")
