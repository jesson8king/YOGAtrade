# yoga_utils.py — 兼容shim，已合并进 jaeger_core.py (2026-03-17)
from jaeger_core import (
    fmt_amount, fmt_pct, safe_float, safe_int, code6, strip_code,
    code_with_suffix, is_trading_day, is_trading_time, now_beijing,
    time_str, secs_to_next_session, load_positions, save_positions,
    log, log_error, push_wechat, normalize_code, safe_json_load as safe_read_json,
    safe_json_save as safe_write_json, get_today_str, relay_get_snapshots as fetch_snapshots,
    relay_get_fund_flows as fetch_fund_flow_batch, call_ai_chain,
)
today_str = get_today_str
