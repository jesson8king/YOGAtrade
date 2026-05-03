"""
因子回测系统 — 全局配置
YOGA V11 Factor Backtest Config
"""
import os
from datetime import datetime, timedelta

# ============================================================
# Tushare 配置
# ============================================================
# 优先从环境变量读取，兼容 VPS 部署
TUSHARE_TOKEN = os.environ.get(
    "TUSHARE_TOKEN",
    ""  # 在 VPS 上会从 yoga_config / config.json 读取
)
TUSHARE_URL = ""  # 代理 URL（如有），为空则使用官方 API

# ============================================================
# 数据目录
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORT_DIR = os.path.join(BASE_DIR, "reports")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(REPORT_DIR, exist_ok=True)

# ============================================================
# 时间范围（默认 3 个月）
# ============================================================
DEFAULT_END_DATE = datetime.now().strftime("%Y%m%d")
DEFAULT_START_DATE = (datetime.now() - timedelta(days=90)).strftime("%Y%m%d")

# ============================================================
# 股票池过滤
# ============================================================
UNIVERSE_FILTER = {
    "exclude_st": True,          # 排除 ST/*ST
    "exclude_new": True,         # 排除上市不满60天的新股
    "exclude_bse": True,         # 排除北交所 (8xxxxx)
    "min_amount": 500,           # 日均成交额 >= 500万元
    "min_close": 2.0,            # 股价 >= 2元
    "new_days_threshold": 60,    # 上市天数门槛
}

# ============================================================
# 因子回测参数
# ============================================================
HOLDING_PERIODS = [1, 3, 5, 10, 20]        # 持有天数列表
IC_METHOD = "spearman"                      # IC 计算方法: spearman / pearson
N_GROUPS = 5                                # 分组回测的组数
MIN_STOCKS_PER_DAY = 100                    # 每日最少股票数（低于则跳过）

# ============================================================
# 因子有效性筛选标准
# ============================================================
FACTOR_SELECTION = {
    "min_abs_ic_mean": 0.02,     # |IC均值| >= 0.02
    "min_ir": 0.3,               # IR (IC均值/IC标准差) >= 0.3
    "min_t_stat": 2.0,           # t统计量 >= 2.0
    "max_corr": 0.7,             # 因子间相关性 > 0.7 时去冗余
}

# ============================================================
# 多因子组合
# ============================================================
COMBINATION = {
    "max_factors": 10,           # 最多选取的因子数
    "weighting": "ic_weighted",  # 等权 equal / IC加权 ic_weighted
    "ic_window": 20,             # 滚动 IC 窗口（IC加权时使用）
}

# ============================================================
# Tushare API 频率控制
# ============================================================
API_CALL_INTERVAL = 0.15         # 两次 API 调用间隔（秒）
API_RETRY_TIMES = 3              # 失败重试次数
API_RETRY_DELAY = 5              # 重试间隔（秒）

# ============================================================
# 尝试从 YOGA 系统读取 token 和代理 URL
# ============================================================
def load_tushare_config():
    """尝试从多个来源加载 Tushare Token 和代理 URL"""
    global TUSHARE_TOKEN, TUSHARE_URL
    parent_dir = os.path.dirname(BASE_DIR)

    # 始终尝试从 config.json 读取（VPS 标准配置文件，包含代理 URL）
    try:
        import json
        config_path = os.path.join(parent_dir, "config.json")
        if os.path.exists(config_path):
            with open(config_path) as f:
                cfg_data = json.load(f)
            TUSHARE_TOKEN = cfg_data.get("tushare_token", "") or TUSHARE_TOKEN
            TUSHARE_URL = cfg_data.get("tushare_url", "") or TUSHARE_URL
            if TUSHARE_TOKEN:
                return TUSHARE_TOKEN, TUSHARE_URL
    except Exception:
        pass

    # 如果 config.json 中没有 token，使用环境变量中的 token
    if TUSHARE_TOKEN:
        return TUSHARE_TOKEN, TUSHARE_URL

    # 尝试从 yoga_config 读取
    try:
        import sys
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)
        from yoga_config import TUSHARE_TOKEN as YT
        TUSHARE_TOKEN = YT
        return TUSHARE_TOKEN, TUSHARE_URL
    except ImportError:
        pass

    return TUSHARE_TOKEN, TUSHARE_URL


# 兼容旧接口
def load_tushare_token():
    """兼容旧调用，返回 token"""
    token, _ = load_tushare_config()
    return token


# ============================================================
# 因子列表定义
# ============================================================
TECHNICAL_FACTORS = [
    "macd_diff", "macd_golden_cross", "kdj_golden_cross",
    "rsi_14", "boll_position",
    "ma5_above_ma20", "ma_convergence", "ma_trend_score",
    "volume_ratio", "price_volume_corr",
    "atr_pct", "close_change_5d", "close_change_20d",
    "high_from_peak", "low_bounce",
    "gap_up", "consecutive_up",
]

FUNDAMENTAL_FACTORS = [
    "pe_ttm", "pb", "total_mv_log", "circ_mv_log",
    "turnover_rate", "turnover_rate_5d",
]

MONEY_FLOW_FACTORS = [
    "net_mf_amount", "net_mf_pct",
    # "margin_balance_change",  # 未实现：factor_engine无此计算，Tushare margin接口仅部分标的有数据
]

SENTIMENT_FACTORS = [
    "limit_up_count", "limit_down_count",
    "up_pct_market", "avg_turnover_market",
]

ALL_FACTORS = TECHNICAL_FACTORS + FUNDAMENTAL_FACTORS + MONEY_FLOW_FACTORS + SENTIMENT_FACTORS


if __name__ == "__main__":
    print(f"数据目录: {DATA_DIR}")
    print(f"默认时间范围: {DEFAULT_START_DATE} ~ {DEFAULT_END_DATE}")
    print(f"因子总数: {len(ALL_FACTORS)}")
    print(f"  - 技术因子: {len(TECHNICAL_FACTORS)}")
    print(f"  - 基本面因子: {len(FUNDAMENTAL_FACTORS)}")
    print(f"  - 资金面因子: {len(MONEY_FLOW_FACTORS)}")
    print(f"  - 情绪因子: {len(SENTIMENT_FACTORS)}")
