"""
盘中持仓/观察股异动监控 (MVP)

工作模式:
  - 复盘 (--replay):用历史某日的分钟数据,在每一分钟时点上,
    用"截至该分钟"的窗口判定异动,并调 DeepSeek 出诊断。
  - 实盘 (--live):盘中调用,拉今日分钟数据,在最新时点判定。
                  本 MVP 不实现 --live 调度循环,只实现一次性调用;
                  调度由外层 cron / yoga_scheduler 接管。

异动判定 (规则层,不接模型):
  - 价位事件:close 跨越 stop_loss/target/entry_zone/涨停板/跌停板
  - 量能事件:本分钟 vol > prior_window_vol_mean × VOL_BURST_RATIO
  - 结构事件:首次封板 / 封板被砸开 / 单分钟跌幅 ≥ FAST_DROP_PCT
  - 冷却:同一只票同一类异动 30 分钟内只触发一次

诊断层:
  仅对当日已触发异动的票调 DeepSeek,带上持仓上下文 + 近 N 分钟分时摘要 +
  Phase 1 lift 先验。输出 JSON {action, confidence, reason}。

输出:
  reports/intraday_watch/intraday_watch_{trade_date}_{run_stamp}.jsonl
  reports/intraday_watch/intraday_watch_{trade_date}_{run_stamp}.md
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests

import position_signal_backtester as bt
import position_signal_config as cfg

if str(cfg.REPO_DIR) not in sys.path:
    sys.path.insert(0, str(cfg.REPO_DIR))
from jaeger_core import get_config, get_tushare_pro, push_wechat

KPL_TRACK_DIR = cfg.TRACK_DIR / "kaipanla"
INTRADAY_DIR = cfg.REPORT_DIR / "intraday_watch"
PUSH_STATE_PATH = INTRADAY_DIR / "_push_state.json"  # 跨进程冷却记录
KPL_WATCH_LOOKBACK_DATES = 2

DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-v4-pro"
DEEPSEEK_TIMEOUT_SECONDS = 60
LLM_BUDGET_SECONDS = 210.0
LLM_MIN_REMAINING_SECONDS = 8.0

# 规则层阈值
VOL_BURST_RATIO = 2.5          # 本分钟量 > 前 N 分钟均量 × 该值 = 量能异动
VOL_BURST_LOOKBACK = 30        # 前 N 分钟窗口
FAST_DROP_PCT = -2.0           # 单分钟跌幅 (相对前分钟收盘) ≤ 该值 = 急跌
FAST_RISE_PCT = 2.0            # 单分钟涨幅 ≥ 该值 = 急涨
PRICE_BAND_PCT = 0.003         # 价位事件触发带宽 0.3%
ALERT_COOLDOWN_MINUTES = 30    # 同票同类异动冷却
DIAGNOSE_LOOKBACK_MINUTES = 30 # 诊断时给模型看的分时窗口长度
KPL_REDBALL_FRESHNESS_SECONDS = 180
KPL_REDBALL_RECENT_ROWS = 3
KPL_REDBALL_STRONG_SCORE = 70
KPL_REDBALL_WEAK_SCORE = 35


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="盘中持仓/观察股异动监控 MVP")
    parser.add_argument("--date", required=True, help="日期 YYYY-MM-DD / YYYYMMDD;一般 = 今日")
    parser.add_argument("--no-llm", action="store_true", help="跳过 DeepSeek,只出规则异动")
    parser.add_argument("--no-push", action="store_true", help="跳过方糖推送(测试用)")
    parser.add_argument(
        "--llm-budget-seconds",
        type=float,
        default=LLM_BUDGET_SECONDS,
        help="整轮 LLM 诊断总预算秒数;超出后跳过剩余诊断,默认 210",
    )
    parser.add_argument("--cutoff-time", default=None, help="只取该时间之前的分钟,如 11:00 / 14:30")
    parser.add_argument("--push-min-conf", type=float, default=0.65,
                        help="高信号推送门槛 confidence,默认 0.65")
    parser.add_argument(
        "--lift-report",
        default=None,
        help="Phase 1 lift JSON 路径;默认取 reports/ 最新一份",
    )
    return parser.parse_args()


def normalize_date(text: str) -> str:
    if text.lower() == "today":
        return datetime.now().strftime("%Y%m%d")
    compact = text.replace("-", "").strip()
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"invalid date: {text}")
    return compact


def load_watch_list(trade_date: str) -> list[dict[str, Any]]:
    items = load_kpl_dynamic_watch_items(trade_date)
    if not items:
        raise ValueError(f"KPL dynamic watch pool empty for trade_date={trade_date}")
    return items


def normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if "." in text:
        return text
    code = "".join(ch for ch in text if ch.isdigit())
    if len(code) != 6:
        return text
    suffix = "SH" if code.startswith(("5", "6", "9")) else "SZ"
    return f"{code}.{suffix}"


def read_json_object(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"json artifact must be object: {path}")
    return payload


def recent_kpl_signal_dates(trade_date: str, limit: int) -> list[str]:
    dates: set[str] = set()
    lock_prefix = "kpl_lock_king_live_guard_"
    for path in cfg.TRACK_DIR.glob(f"{lock_prefix}*.jsonl"):
        value = path.stem.replace(lock_prefix, "", 1)
        if len(value) == 8 and value.isdigit() and value <= trade_date:
            dates.add(value)
    for path in KPL_TRACK_DIR.glob("nextday_minute_confirm_*_from_*.json"):
        parts = path.name.split("_")
        if len(parts) >= 4:
            value = parts[3]
            if len(value) == 8 and value.isdigit() and value <= trade_date:
                dates.add(value)
    return sorted(dates)[-limit:]


def kpl_watch_item(row: dict[str, Any], source: str) -> dict[str, Any] | None:
    ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
    if not ts_code:
        return None
    name = str(row.get("name") or "")
    source_sector = str(row.get("source_sector") or "")
    kpl_role = str(row.get("preferred_role") or row.get("role") or row.get("candidate_source") or "")
    note_parts = [part for part in (source, source_sector, kpl_role) if part]
    return {
        "ts_code": ts_code,
        "name": name,
        "role": "watch",
        "buy_price": None,
        "shares": None,
        "stop_loss": None,
        "target": None,
        "entry_zone_low": None,
        "entry_zone_high": None,
        "note": " / ".join(note_parts),
    }


def add_watch_item(
    items: list[dict[str, Any]],
    seen: set[str],
    row: dict[str, Any],
    source: str,
) -> None:
    item = kpl_watch_item(row, source)
    if item is None:
        return
    ts_code = item["ts_code"]
    if ts_code in seen:
        return
    seen.add(ts_code)
    items.append(item)


def load_kpl_lock_king_watch_items(trade_date: str) -> list[dict[str, Any]]:
    path = cfg.TRACK_DIR / f"kpl_lock_king_live_guard_{trade_date}.jsonl"
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid KPL lock king JSONL: path={path} line={line_no}") from exc
        if not isinstance(payload, dict):
            continue
        phase = str(payload.get("phase") or "KPL_LOCK_KING")
        candidates = payload.get("candidates", [])
        if not isinstance(candidates, list):
            continue
        for candidate in candidates:
            if isinstance(candidate, dict) and (
                candidate.get("preferred_role") or candidate.get("candidate_source") == "preferred_sample"
            ):
                add_watch_item(items, seen, candidate, f"kpl_lock_king:{trade_date}:{phase}")
    return items


def load_kpl_acceptance_watch_items(trade_date: str) -> list[dict[str, Any]]:
    candidates = sorted(KPL_TRACK_DIR.glob(f"nextday_minute_confirm_{trade_date}_from_*.json"))
    if not candidates:
        return []
    payload = read_json_object(candidates[-1])
    preferred_samples = payload.get("preferred_samples", [])
    if not isinstance(preferred_samples, list):
        preferred_samples = []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in preferred_samples:
        if isinstance(row, dict):
            add_watch_item(items, seen, row, f"kpl_observation_acceptance:{trade_date}")
    return items


def load_kpl_dynamic_watch_items(trade_date: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    signal_dates = recent_kpl_signal_dates(trade_date, KPL_WATCH_LOOKBACK_DATES)
    for signal_date in reversed(signal_dates):
        for item in load_kpl_lock_king_watch_items(signal_date):
            ts_code = str(item.get("ts_code") or "")
            if ts_code and ts_code not in seen:
                seen.add(ts_code)
                items.append(item)
        for item in load_kpl_acceptance_watch_items(signal_date):
            ts_code = str(item.get("ts_code") or "")
            if ts_code and ts_code not in seen:
                seen.add(ts_code)
                items.append(item)
    return items


def find_latest_lift_report() -> Path:
    candidates = sorted(cfg.REPORT_DIR.glob("position_signal_phase1_*.json"))
    if not candidates:
        raise FileNotFoundError(f"no Phase 1 lift report under {cfg.REPORT_DIR}")
    return candidates[-1]


def load_lift_priors(lift_path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    payload = json.loads(lift_path.read_text(encoding="utf-8"))
    return {(row["trigger"], row["outcome"]): row for row in payload.get("summary", [])}


def fetch_minute_bars(ts_code: str, trade_date: str) -> pd.DataFrame:
    """单只票当日 1min K。复用 YOGA 已有 tushare_pro 通道。"""
    pro = get_tushare_pro()
    # rt_min_daily: 单只票当日累计分时
    # 如果是历史日,rt_min_daily 一般只返回最近一日,需要回退到 stk_mins (慎用,频控)
    # 本 MVP:如果是今日复盘,用 rt_min_daily;如果是历史日,从 track 已有 port 文件读
    today = datetime.now().strftime("%Y%m%d")
    if trade_date == today:
        df = pro.rt_min_daily(ts_code=ts_code, freq="1MIN")
    else:
        # 回退:从 track 已有适配器产物里找;若没有,降级到 stk_mins
        port_path = cfg.TRACK_DIR / f"tushare_minute_price_volume_port_{trade_date}.json"
        if port_path.exists():
            data = json.loads(port_path.read_text(encoding="utf-8"))
            daily_bars = [b for b in data.get("daily_bars", []) if b.get("ts_code") == ts_code]
            if daily_bars:
                df = pd.DataFrame(daily_bars)
            else:
                df = pro.stk_mins(ts_code=ts_code, freq="1min",
                                  start_date=f"{trade_date} 09:30:00",
                                  end_date=f"{trade_date} 15:00:00")
        else:
            df = pro.stk_mins(ts_code=ts_code, freq="1min",
                              start_date=f"{trade_date} 09:30:00",
                              end_date=f"{trade_date} 15:00:00")
    if df is None or df.empty:
        return pd.DataFrame()
    # 规范字段
    df = df.copy()
    if "ts_code" not in df.columns:
        if "code" in df.columns:
            df["ts_code"] = df["code"]
        else:
            df["ts_code"] = ts_code
    if "time" not in df.columns:
        for c in ("trade_time", "datetime"):
            if c in df.columns:
                df["time"] = df[c]
                break
    required = ["ts_code", "time", "open", "high", "low", "close", "vol", "amount"]
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise KeyError(f"minute bars missing required columns: {missing}; columns={list(df.columns)}; ts_code={ts_code}")
    df = df[required].copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values("time").reset_index(drop=True)
    return df


def detect_alerts_one(
    bars: pd.DataFrame,
    watch_item: dict[str, Any],
    cutoff: pd.Timestamp | None,
) -> list[dict[str, Any]]:
    """对单只票的分时序列做异动检测,返回该日所有触发的 alert 列表。"""
    if bars.empty:
        return []
    if cutoff is not None:
        bars = bars[bars["time"] <= cutoff].copy()
    if bars.empty:
        return []

    ts_code = watch_item["ts_code"]
    role = watch_item.get("role", "watch")
    stop_loss = watch_item.get("stop_loss")
    target = watch_item.get("target")
    entry_low = watch_item.get("entry_zone_low")
    entry_high = watch_item.get("entry_zone_high")
    buy_price = watch_item.get("buy_price")

    pre_close = float(bars.iloc[0]["open"])  # 用 09:30 第一根 open 作 pre_close 代理
    limit_up_price = round(pre_close * 1.10, 2)
    limit_down_price = round(pre_close * 0.90, 2)

    bars["pct_chg_intra"] = (bars["close"] - bars["close"].shift(1)) / bars["close"].shift(1) * 100.0
    bars["vol_ma"] = bars["vol"].rolling(VOL_BURST_LOOKBACK, min_periods=5).mean().shift(1)

    alerts: list[dict[str, Any]] = []
    cooldown: dict[str, pd.Timestamp] = {}

    def fire(category: str, sub: str, row: pd.Series, extra: dict[str, Any] | None = None) -> None:
        key = f"{category}:{sub}"
        last = cooldown.get(key)
        if last is not None and (row["time"] - last).total_seconds() < ALERT_COOLDOWN_MINUTES * 60:
            return
        cooldown[key] = row["time"]
        alert = {
            "ts_code": ts_code,
            "time": row["time"].strftime("%Y-%m-%d %H:%M:%S"),
            "category": category,
            "sub_event": sub,
            "close": float(row["close"]),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "vol": float(row["vol"]),
            "pct_chg_intra": None if pd.isna(row["pct_chg_intra"]) else float(row["pct_chg_intra"]),
            "pct_from_pre_close": float((row["close"] - pre_close) / pre_close * 100.0),
        }
        if extra:
            alert.update(extra)
        alerts.append(alert)

    for _, row in bars.iterrows():
        close = float(row["close"])
        # 价位事件
        if stop_loss is not None and abs(close - stop_loss) / stop_loss <= PRICE_BAND_PCT:
            fire("price", "touch_stop_loss", row, {"ref_price": stop_loss})
        if stop_loss is not None and close < stop_loss:
            fire("price", "break_stop_loss", row, {"ref_price": stop_loss})
        if target is not None and close >= target * (1 - PRICE_BAND_PCT):
            fire("price", "touch_target", row, {"ref_price": target})
        if role == "watch" and entry_low is not None and entry_high is not None and entry_high > 0:
            if entry_low <= close <= entry_high:
                fire("price", "enter_zone", row, {"zone": [entry_low, entry_high]})
        if close >= limit_up_price * (1 - PRICE_BAND_PCT):
            fire("structure", "hit_limit_up", row, {"limit_price": limit_up_price})
        if close <= limit_down_price * (1 + PRICE_BAND_PCT):
            fire("structure", "hit_limit_down", row, {"limit_price": limit_down_price})

        # 量能事件
        if pd.notna(row["vol_ma"]) and row["vol_ma"] > 0:
            ratio = float(row["vol"] / row["vol_ma"])
            if ratio >= VOL_BURST_RATIO:
                fire("volume", "burst", row, {"vol_burst_ratio": round(ratio, 2)})

        # 急涨/急跌
        if pd.notna(row["pct_chg_intra"]):
            if row["pct_chg_intra"] <= FAST_DROP_PCT:
                fire("structure", "fast_drop", row, {})
            if row["pct_chg_intra"] >= FAST_RISE_PCT:
                fire("structure", "fast_rise", row, {})

    # 封板被砸开:在 hit_limit_up 之后某根 close < limit_up_price 且 hit 持续过 ≥ 2 根
    hit_times = [pd.Timestamp(a["time"]) for a in alerts if a["sub_event"] == "hit_limit_up"]
    if hit_times:
        first_hit = hit_times[0]
        post = bars[bars["time"] > first_hit]
        broke = post[post["close"] < limit_up_price * (1 - PRICE_BAND_PCT)]
        if not broke.empty:
            row = broke.iloc[0]
            fire("structure", "limit_up_broken", row, {"first_hit_time": first_hit.strftime("%H:%M")})

    return alerts


def build_minute_window_summary(bars: pd.DataFrame, alert_time: pd.Timestamp, lookback: int) -> dict[str, Any]:
    """提取异动时点向前 lookback 分钟的分时摘要,给模型看。"""
    end_idx = bars[bars["time"] <= alert_time].index.max()
    if pd.isna(end_idx):
        return {}
    start_idx = max(0, end_idx - lookback + 1)
    win = bars.iloc[start_idx:end_idx + 1]
    if win.empty:
        return {}
    return {
        "window_start": win.iloc[0]["time"].strftime("%H:%M"),
        "window_end": win.iloc[-1]["time"].strftime("%H:%M"),
        "bars_count": int(len(win)),
        "open": float(win.iloc[0]["open"]),
        "close": float(win.iloc[-1]["close"]),
        "high": float(win["high"].max()),
        "low": float(win["low"].min()),
        "total_vol": float(win["vol"].sum()),
        "total_amount_wan": float(win["amount"].sum() / 1e4),
        "avg_vol_per_bar": float(win["vol"].mean()),
        "vol_trend": "up" if win["vol"].iloc[-5:].mean() > win["vol"].iloc[:5].mean() else "down",
        "price_trend": "up" if win.iloc[-1]["close"] > win.iloc[0]["open"] else "down",
    }


def numeric_or_zero(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_redball_row_datetime(row: Any, trade_date: str) -> datetime | None:
    if not isinstance(row, list) or not row:
        return None
    text = str(row[0] or "").strip()
    if len(text) == 5 and text[2] == ":":
        return datetime.strptime(f"{trade_date} {text}:00", "%Y%m%d %H:%M:%S")
    if len(text) == 8 and text[2] == ":" and text[5] == ":":
        return datetime.strptime(f"{trade_date} {text}", "%Y%m%d %H:%M:%S")
    return None


def redball_row_value(row: list[Any], index: int) -> float:
    if len(row) <= index:
        return 0.0
    return numeric_or_zero(row[index])


def redball_cache_path(ts_code: str, trade_date: str) -> Path:
    stock_id = normalize_ts_code(ts_code).split(".")[0]
    return KPL_TRACK_DIR / f"redball_{stock_id}_{trade_date}.json"


def read_local_redball_payload(ts_code: str, trade_date: str) -> dict[str, Any] | None:
    path = redball_cache_path(ts_code, trade_date)
    if not path.exists():
        return None
    payload = read_json_object(path)
    return payload if isinstance(payload, dict) else None


def health_band(score: int) -> str:
    if score >= KPL_REDBALL_STRONG_SCORE:
        return "strong"
    if score >= 45:
        return "mixed"
    return "weak"


def summarize_redball_payload(
    payload: dict[str, Any],
    trade_date: str,
    cutoff: pd.Timestamp,
    source: str,
) -> dict[str, Any]:
    raw_trend = payload.get("trend")
    trend = raw_trend if isinstance(raw_trend, list) else []
    selected_rows: list[list[Any]] = []
    dropped_rows = 0
    cutoff_dt = cutoff.to_pydatetime()
    for row in trend:
        parsed = parse_redball_row_datetime(row, trade_date)
        if parsed is None:
            dropped_rows += 1
            continue
        if parsed <= cutoff_dt and isinstance(row, list):
            selected_rows.append(row)
    if not selected_rows:
        return {
            "ready": False,
            "status": "empty_before_cutoff",
            "source": source,
            "cutoff_time": cutoff.strftime("%H:%M:%S"),
            "raw_trend_rows": len(trend),
            "selected_trend_rows": 0,
            "dropped_trend_rows": dropped_rows,
        }

    last_seen = parse_redball_row_datetime(selected_rows[-1], trade_date)
    age_seconds = None if last_seen is None else int((cutoff_dt - last_seen).total_seconds())
    total_buy = sum(max(0.0, redball_row_value(row, 3)) for row in selected_rows)
    total_sell = sum(abs(min(0.0, redball_row_value(row, 4))) for row in selected_rows)
    total_net = sum(redball_row_value(row, 2) for row in selected_rows)
    denominator = total_buy + total_sell
    buy_pressure_pct = 50.0 if denominator <= 0 else total_buy / denominator * 100.0

    recent_rows = selected_rows[-KPL_REDBALL_RECENT_ROWS:]
    previous_rows = selected_rows[-KPL_REDBALL_RECENT_ROWS * 2:-KPL_REDBALL_RECENT_ROWS]
    recent_net = sum(redball_row_value(row, 2) for row in recent_rows)
    previous_net = sum(redball_row_value(row, 2) for row in previous_rows)
    if recent_net > 0 and recent_net >= previous_net:
        trend_direction = "inflow"
    elif recent_net < 0 and recent_net <= previous_net:
        trend_direction = "outflow"
    elif recent_net > previous_net:
        trend_direction = "outflow_slowing"
    else:
        trend_direction = "mixed"

    score = 0
    if total_net > 50_000_000:
        score += 40
    elif total_net > 0:
        score += 25
    elif total_net > -50_000_000:
        score += 10

    if buy_pressure_pct >= 60.0:
        score += 30
    elif buy_pressure_pct >= 50.0:
        score += 20
    else:
        score += 5

    if trend_direction == "inflow":
        score += 30
    elif trend_direction in {"outflow_slowing", "mixed"}:
        score += 20
    else:
        score += 5

    bounded_score = min(100, score)
    is_fresh = age_seconds is not None and 0 <= age_seconds <= KPL_REDBALL_FRESHNESS_SECONDS
    return {
        "ready": bool(is_fresh and denominator > 0),
        "status": "ready" if is_fresh and denominator > 0 else "stale_or_empty",
        "source": source,
        "cutoff_time": cutoff.strftime("%H:%M:%S"),
        "last_time": "" if last_seen is None else last_seen.strftime("%H:%M"),
        "age_seconds_at_cutoff": age_seconds,
        "raw_trend_rows": len(trend),
        "selected_trend_rows": len(selected_rows),
        "dropped_trend_rows": dropped_rows,
        "net_amount": round(total_net, 2),
        "net_amount_wan": round(total_net / 10_000.0, 1),
        "buy_pressure_pct": round(buy_pressure_pct, 1),
        "recent_net_wan": round(recent_net / 10_000.0, 1),
        "previous_net_wan": round(previous_net / 10_000.0, 1),
        "trend_direction": trend_direction,
        "health_score": bounded_score,
        "health_band": health_band(bounded_score),
    }


def fetch_live_redball_payload(ts_code: str) -> dict[str, Any] | None:
    from kaipanla_client import get_client

    stock_id = normalize_ts_code(ts_code).split(".")[0]
    payload = get_client().get_red_ball(stock_id)
    return payload if isinstance(payload, dict) and payload else None


def fetch_redball_summary(ts_code: str, trade_date: str, cutoff: pd.Timestamp, allow_live: bool) -> dict[str, Any]:
    live_error: dict[str, str] | None = None
    if allow_live:
        try:
            payload = fetch_live_redball_payload(ts_code)
            if payload is not None:
                return summarize_redball_payload(payload, trade_date, cutoff, "kpl_http_live_redball")
        except Exception as exc:
            live_error = {"type": type(exc).__name__, "message": str(exc)}

    local_payload = read_local_redball_payload(ts_code, trade_date)
    if local_payload is not None:
        summary = summarize_redball_payload(local_payload, trade_date, cutoff, "kpl_local_redball_cache")
        if live_error is not None:
            summary["live_error"] = live_error
        return summary

    result: dict[str, Any] = {
        "ready": False,
        "status": "missing",
        "source": "none",
        "cutoff_time": cutoff.strftime("%H:%M:%S"),
    }
    if live_error is not None:
        result["live_error"] = live_error
    return result


def alert_direction(alert: dict[str, Any]) -> str:
    sub_event = str(alert.get("sub_event") or "")
    pct = alert.get("pct_chg_intra")
    if sub_event in {"hit_limit_up", "fast_rise"}:
        return "bullish"
    if sub_event in {"hit_limit_down", "fast_drop", "limit_up_broken"}:
        return "risk"
    if sub_event == "burst" and isinstance(pct, (int, float)):
        if pct > 0:
            return "bullish"
        if pct < 0:
            return "risk"
    return "mixed"


def redball_signal_label(alert: dict[str, Any], summary: dict[str, Any]) -> str:
    if not summary.get("ready"):
        status = str(summary.get("status") or "missing")
        return f"红球未就绪:{status}"
    direction = alert_direction(alert)
    trend = str(summary.get("trend_direction") or "")
    band = str(summary.get("health_band") or "")
    if direction == "bullish" and band == "strong" and trend == "inflow":
        return "红球确认上攻"
    if direction == "risk" and band == "weak" and trend == "outflow":
        return "红球确认风险"
    if direction == "bullish" and band == "weak":
        return "红球背离上攻"
    if direction == "risk" and band == "strong":
        return "红球背离风险"
    return f"红球分歧:{band}/{trend}"


def redball_boosted_push(record: dict[str, Any]) -> bool:
    summary = record.get("kpl_redball") or {}
    if not isinstance(summary, dict) or not summary.get("ready"):
        return False
    alert = record.get("alert") or {}
    direction = alert_direction(alert)
    trend = str(summary.get("trend_direction") or "")
    score = summary.get("health_score")
    if not isinstance(score, (int, float)):
        return False
    if direction == "bullish" and score >= KPL_REDBALL_STRONG_SCORE and trend == "inflow":
        return True
    if direction == "risk" and score <= KPL_REDBALL_WEAK_SCORE and trend == "outflow":
        return True
    return False


def call_deepseek(system: str, user: str, timeout_seconds: float) -> dict[str, Any] | None:
    api_key = (get_config("deepseek_key") or "").strip()
    if not api_key:
        print("[warn] deepseek_key empty, skipping LLM", file=sys.stderr)
        return None
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": 2048,
    }
    try:
        resp = requests.post(DEEPSEEK_ENDPOINT, headers=headers, json=payload, timeout=timeout_seconds)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)
    except Exception as exc:
        print(f"[warn] deepseek call failed: {exc}", file=sys.stderr)
        return None


def diagnose_alert(
    alert: dict[str, Any],
    watch_item: dict[str, Any],
    window_summary: dict[str, Any],
    redball_summary: dict[str, Any],
    priors: dict[tuple[str, str], dict[str, Any]],
    timeout_seconds: float,
) -> dict[str, Any] | None:
    """单条异动调一次 DeepSeek 出诊断。"""
    role = watch_item.get("role", "watch")
    holding_ctx = {
        "role": role,
        "buy_price": watch_item.get("buy_price"),
        "shares": watch_item.get("shares"),
        "stop_loss": watch_item.get("stop_loss"),
        "target": watch_item.get("target"),
        "entry_zone": [watch_item.get("entry_zone_low"), watch_item.get("entry_zone_high")] if role == "watch" else None,
        "note": watch_item.get("note"),
    }
    if role == "hold" and watch_item.get("buy_price") and alert.get("close"):
        holding_ctx["unrealized_pnl_pct"] = round((alert["close"] - watch_item["buy_price"]) / watch_item["buy_price"] * 100.0, 2)

    relevant_priors = []
    for (trig, oc), row in priors.items():
        if trig in ("T1b", "T4a", "T2_up") and oc in ("ret_t1", "hit_zt_t1"):
            relevant_priors.append({"trigger": trig, "outcome": oc, "n": row.get("n"), "lift": row.get("lift"), "stable": row.get("stable")})

    system = (
        "你是 A 股盘中持仓诊断助手。\n"
        "约束:\n"
        "1. 你看到的是一只已被规则层标记为异动的票。任务是判断该异动对持有人(role=hold)或观察者(role=watch)而言,接下来该做什么。\n"
        "2. 持仓者动作选项:hold(继续持有) / reduce(减仓) / exit(清仓) / add(加仓)。\n"
        "3. 观察者动作选项:enter(入场) / wait(继续等) / drop(放弃跟踪)。\n"
        "4. 输出严格 JSON,格式:{\"action\": \"...\", \"confidence\": 0.0~1.0, \"reason\": \"≤40字\", \"risk\": \"≤30字\"}。\n"
        "5. confidence ≥ 0.65 才视为高信号。不确定就给 0.4~0.55,不要硬给高分。\n"
        "6. 禁止使用'必涨''强烈推荐'等绝对化措辞。reason 必须引用具体证据字段。"
    )
    user_payload = {
        "watch_item": {"ts_code": watch_item["ts_code"], "name": watch_item.get("name")},
        "holding_context": holding_ctx,
        "alert": alert,
        "minute_window_summary": window_summary,
        "kpl_redball": redball_summary,
        "phase1_priors_for_reference": relevant_priors,
    }
    result = call_deepseek(system, json.dumps(user_payload, ensure_ascii=False, indent=2, default=str), timeout_seconds)
    if not isinstance(result, dict):
        return None
    return result


def normalize_for_json(value):
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def load_push_state() -> dict[str, str]:
    """跨进程的推送去重状态:{push_key: alert_iso_time}。"""
    if not PUSH_STATE_PATH.exists():
        return {}
    try:
        return json.loads(PUSH_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_push_state(state: dict[str, str]) -> None:
    PUSH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PUSH_STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def push_alert_if_high_signal(
    record: dict[str, Any],
    min_conf: float,
    state: dict[str, str],
    dry_run: bool = False,
) -> bool:
    """高信号 → 方糖推送。返回是否推送成功(或 dry-run 命中)。"""
    diag = record.get("diagnosis") or {}
    conf = diag.get("confidence")
    action = (diag.get("action") or "").lower()
    redball_boosted = redball_boosted_push(record)
    # Push high-confidence anomalies, including HOLD when the signal is clear.
    actionable = {"exit", "reduce", "add", "enter", "drop", "hold"}
    if not redball_boosted and (conf is None or conf < min_conf or action not in actionable):
        return False

    w = record["watch_item"]
    a = record["alert"]
    redball = record.get("kpl_redball") or {}
    # 去重 key:同一只票同一类异动同一日只推一次
    push_key = f"{a['time'][:10]}|{w['ts_code']}|{a['category']}:{a['sub_event']}"
    if push_key in state:
        return False

    pct = a.get("pct_from_pre_close")
    pct_str = f"{pct:+.2f}%" if pct is not None else "n/a"
    if action in actionable and conf is not None and conf >= min_conf:
        title_action = action.upper()
    else:
        title_action = "WATCH"
    title = f"[{title_action}] {w.get('name','?')} {pct_str}"
    redball_label = redball_signal_label(a, redball) if isinstance(redball, dict) else "红球未就绪:missing"
    redball_line = "- 红球: 未取得有效红球数据"
    if isinstance(redball, dict) and redball.get("ready"):
        redball_line = (
            f"- 红球: {redball_label}; 健康分 {redball.get('health_score')} "
            f"({redball.get('health_band')}); 买压 {redball.get('buy_pressure_pct')}%; "
            f"净额 {redball.get('net_amount_wan')}万; 最近 {redball.get('trend_direction')}"
        )
    confidence_line = f"- confidence: {conf:.2f}\n" if conf is not None else "- confidence: 未调用或未返回\n"
    # 标题超 32 字方糖会截断,push_wechat 已自带保护
    content = (
        f"## {w.get('name')} ({w['ts_code']})\n\n"
        f"- 时间: {a['time']}\n"
        f"- 异动: {a['category']} / {a['sub_event']}\n"
        f"- 当前价: {a['close']:.2f}  (今日 {pct_str})\n"
        f"- 观察来源: {w.get('note','')}\n"
        f"{redball_line}\n"
        f"\n"
        f"### 模型诊断\n"
        f"- 动作: **{title_action}**\n"
        f"{confidence_line}"
    )
    content += (
        f"- 理由: {diag.get('reason','')}\n"
        f"- 风险: {diag.get('risk','')}\n"
    )

    if dry_run:
        print(f"[push-dry] {title}")
        state[push_key] = a["time"]
        return True

    try:
        ok = push_wechat(title=title, content=content, module="intraday_watch", retry=True)
    except Exception as exc:
        print(f"[warn] push failed: {exc}", file=sys.stderr)
        ok = False
    if ok:
        state[push_key] = a["time"]
        print(f"[push] {title}")
    return bool(ok)


def render_markdown(records: list[dict[str, Any]], trade_date: str) -> str:
    high_signal = [r for r in records if r.get("diagnosis") and (r["diagnosis"].get("confidence") or 0) >= 0.65]
    redball_boosted_count = sum(1 for r in records if redball_boosted_push(r))
    llm_budget_skipped = sum(1 for r in records if (r.get("diagnosis_meta") or {}).get("status") == "skipped_budget")
    sorted_records = sorted(records, key=lambda item: str((item.get("alert") or {}).get("time") or ""))
    lines = []
    lines.append(f"# 盘中异动监控简报 {trade_date}")
    lines.append("")
    lines.append(f"- 总异动数: {len(records)}")
    lines.append(f"- 高信号 (conf ≥ 0.65): {len(high_signal)}")
    lines.append(f"- 红球确认异动: {redball_boosted_count}")
    lines.append(f"- LLM 预算跳过数: {llm_budget_skipped}")
    lines.append(f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")

    if high_signal:
        lines.append("## 高信号 (conf ≥ 0.65)")
        lines.append("")
        lines.append("时间 | 票 | 角色 | 异动 | 红球 | 动作 | conf | reason | risk")
        lines.append("--- | --- | --- | --- | --- | --- | ---: | --- | ---")
        for r in high_signal:
            w = r["watch_item"]
            a = r["alert"]
            d = r["diagnosis"]
            redball = r.get("kpl_redball") or {}
            lines.append(
                " | ".join([
                    a["time"][-8:-3],
                    f"{w['ts_code']} {w.get('name','')}",
                    w.get("role", "?"),
                    f"{a['category']}:{a['sub_event']}",
                    redball_signal_label(a, redball) if isinstance(redball, dict) else "-",
                    d.get("action", "-"),
                    f"{d.get('confidence', 0):.2f}",
                    d.get("reason", "-"),
                    d.get("risk", "-"),
                ])
            )
        lines.append("")

    lines.append("## 全部异动 (按时间排序)")
    lines.append("")
    lines.append("时间 | 票 | 角色 | 类别 | 子事件 | close | pct_chg | 红球 | 备注")
    lines.append("--- | --- | --- | --- | --- | ---: | ---: | --- | ---")
    for r in sorted_records:
        w = r["watch_item"]
        a = r["alert"]
        d = r.get("diagnosis") or {}
        redball = r.get("kpl_redball") or {}
        pct = a.get("pct_from_pre_close")
        diag_note = f"{d.get('action','-')}@{d.get('confidence',0):.2f}" if d else "-"
        lines.append(
            " | ".join([
                a["time"][-8:-3],
                f"{w['ts_code']} {w.get('name','')}",
                w.get("role", "?"),
                a["category"],
                a["sub_event"],
                f"{a['close']:.2f}",
                f"{pct:+.2f}%" if pct is not None else "-",
                redball_signal_label(a, redball) if isinstance(redball, dict) else "-",
                diag_note,
            ])
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    args = parse_args()
    trade_date = normalize_date(args.date)
    cutoff = None
    if args.cutoff_time:
        cutoff = pd.Timestamp(f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} {args.cutoff_time}:00")

    watch_items = load_watch_list(trade_date)
    lift_path = Path(args.lift_report) if args.lift_report else find_latest_lift_report()
    priors = load_lift_priors(lift_path)
    print(f"[info] watch list: {len(watch_items)} items; lift report: {lift_path.name}")
    print(f"[info] llm budget seconds: {args.llm_budget_seconds:.1f}")

    INTRADAY_DIR.mkdir(parents=True, exist_ok=True)
    all_records: list[dict[str, Any]] = []
    llm_budget_exhausted = False
    llm_budget_started_at = time.monotonic()
    for item in watch_items:
        ts_code = item["ts_code"]
        print(f"[info] fetching minutes for {ts_code} ({item.get('name','')})", flush=True)
        bars = fetch_minute_bars(ts_code, trade_date)
        if bars.empty:
            print(f"[warn] no minute bars for {ts_code} on {trade_date}", file=sys.stderr)
            continue
        alerts = detect_alerts_one(bars, item, cutoff)
        if not alerts:
            print(f"[info]   {ts_code}: 0 alerts")
            continue
        print(f"[info]   {ts_code}: {len(alerts)} alerts")
        for alert in alerts:
            alert_time = pd.Timestamp(alert["time"])
            window = build_minute_window_summary(bars, alert_time, DIAGNOSE_LOOKBACK_MINUTES)
            redball_summary = fetch_redball_summary(
                ts_code,
                trade_date,
                alert_time,
                trade_date == datetime.now().strftime("%Y%m%d"),
            )
            diagnosis = None
            diagnosis_meta: dict[str, Any] | None = None
            if not args.no_llm:
                elapsed = time.monotonic() - llm_budget_started_at
                remaining = args.llm_budget_seconds - elapsed
                if remaining < LLM_MIN_REMAINING_SECONDS:
                    if not llm_budget_exhausted:
                        print(
                            f"[warn] llm budget exhausted after {elapsed:.1f}s; skipping remaining diagnoses",
                            file=sys.stderr,
                        )
                        llm_budget_exhausted = True
                    diagnosis_meta = {"status": "skipped_budget", "remaining_seconds": round(max(remaining, 0.0), 1)}
                else:
                    timeout_seconds = min(DEEPSEEK_TIMEOUT_SECONDS, remaining)
                    diagnosis = diagnose_alert(alert, item, window, redball_summary, priors, timeout_seconds)
                    diagnosis_meta = {
                        "status": "completed" if diagnosis else "failed_or_empty",
                        "timeout_seconds": round(timeout_seconds, 1),
                    }
            all_records.append({
                "watch_item": item,
                "alert": alert,
                "window_summary": window,
                "kpl_redball": redball_summary,
                "diagnosis": diagnosis,
                "diagnosis_meta": diagnosis_meta,
            })

    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = INTRADAY_DIR / f"intraday_watch_{trade_date}_{run_stamp}.jsonl"
    md_path = INTRADAY_DIR / f"intraday_watch_{trade_date}_{run_stamp}.md"

    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in all_records:
            normalized = json.loads(json.dumps(rec, default=normalize_for_json, ensure_ascii=False))
            fh.write(json.dumps(normalized, ensure_ascii=False) + "\n")

    md_path.write_text(render_markdown(all_records, trade_date), encoding="utf-8")
    print(f"[done] alerts={len(all_records)}  jsonl={jsonl_path}")
    print(f"[done] md={md_path}")

    # 高信号 → 方糖推送
    if not args.no_push:
        push_state = load_push_state()
        before = dict(push_state)
        pushed = 0
        for rec in all_records:
            if push_alert_if_high_signal(rec, args.push_min_conf, push_state, dry_run=False):
                pushed += 1
        if push_state != before:
            save_push_state(push_state)
        print(f"[done] pushed={pushed} (min_conf={args.push_min_conf})")
    else:
        print(f"[done] push skipped (--no-push)")


if __name__ == "__main__":
    main()
