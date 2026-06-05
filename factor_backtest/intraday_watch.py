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
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests

import position_signal_backtester as bt
import position_signal_config as cfg

if str(cfg.REPO_DIR) not in sys.path:
    sys.path.insert(0, str(cfg.REPO_DIR))
from jaeger_core import get_config, get_tushare_pro, is_trading_day, push_wechat
from yoga_assist_freshness_gate import FreshnessDecision
from yoga_assist_signal_bus import accepted_signal_ids, build_signal_id, route_signals
from yoga_decision_push_gate import intraday_decision_verdict
from yoga_relay_market_context import (
    fetch_kpl_snapshot_batch,
    fetch_relay_kline,
    fetch_relay_snapshot_batch,
    generated_ths_boundaries,
)
from yoga_watch_universe import load_manual_position_universe, load_market_watch_universe

KPL_TRACK_DIR = cfg.TRACK_DIR / "kaipanla"
INTRADAY_DIR = cfg.REPORT_DIR / "intraday_watch"
ASSIST_DIR = cfg.TRACK_DIR / "assist"
PUSH_STATE_PATH = INTRADAY_DIR / "_push_state.json"  # 跨进程冷却记录
KPL_WATCH_LOOKBACK_DATES = 2
CATALYST_SHADOW_LOOKBACK_DATES = 5
CATALYST_SUMMARY_TOP_N = 5

DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-v4-flash"
DEEPSEEK_PRO_MODEL = "deepseek-v4-pro"
DEEPSEEK_TIMEOUT_SECONDS = 60
LLM_BUDGET_SECONDS = 210.0
LLM_MIN_REMAINING_SECONDS = 8.0
PRO_REVIEW_MIN_REMAINING_SECONDS = 20.0
MAX_PRO_REVIEWS_PER_RUN = 3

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
PRICE_LIMIT_CACHE: dict[tuple[str, str], tuple[float | None, float | None]] = {}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="盘中持仓/观察股异动监控 MVP")
    parser.add_argument("--date", required=True, help="日期 YYYY-MM-DD / YYYYMMDD;一般 = 今日")
    parser.add_argument("--no-llm", action="store_true", help="跳过 DeepSeek,只出规则异动")
    parser.add_argument("--no-push", action="store_true", help="跳过方糖推送(测试用)")
    parser.add_argument(
        "--llm-model",
        default=DEEPSEEK_MODEL,
        help="DeepSeek 模型;默认 deepseek-v4-flash,需要复核时可传 deepseek-v4-pro",
    )
    parser.add_argument(
        "--auto-pro-review",
        action="store_true",
        help="Flash 命中高价值/分歧门控时自动调用 deepseek-v4-pro 复核",
    )
    parser.add_argument(
        "--pro-review-model",
        default=DEEPSEEK_PRO_MODEL,
        help="自动复核模型;默认 deepseek-v4-pro",
    )
    parser.add_argument(
        "--llm-budget-seconds",
        type=float,
        default=LLM_BUDGET_SECONDS,
        help="整轮 LLM 诊断总预算秒数;超出后跳过剩余诊断,默认 210",
    )
    parser.add_argument("--cutoff-time", default=None, help="只取该时间之前的分钟,如 11:00 / 14:30")
    parser.add_argument("--push-min-conf", type=float, default=0.65,
                        help="模型候选最低 confidence; 方糖推送另需决策级门禁,默认 0.65")
    parser.add_argument(
        "--push-watch-summary",
        action="store_true",
        help="推送 S7 催化观察池取舍简报;只读观察,不产生交易动作",
    )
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
    items = load_manual_position_watch_items(trade_date)
    seen = {str(item.get("ts_code") or "") for item in items}
    for item in load_gemini_scenario_watch_items(trade_date):
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    for item in load_market_watch_items(trade_date):
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    if not items:
        raise ValueError(f"dynamic watch pool empty for trade_date={trade_date}")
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


def stock_limit_pct(ts_code: str, name: str) -> float | None:
    clean_name = str(name or "").strip().upper()
    if clean_name.startswith(("N", "C")):
        return None
    if clean_name.startswith(("*ST", "ST")):
        return 0.05
    code = normalize_ts_code(ts_code)
    digits = code.split(".")[0]
    suffix = code.split(".")[-1] if "." in code else ""
    if suffix == "BJ":
        return 0.30
    if digits.startswith(("300", "301", "688", "689")):
        return 0.20
    if suffix in {"SH", "SZ"}:
        return 0.10
    return None


def fetch_pre_close(ts_code: str, trade_date: str) -> float | None:
    key = (normalize_ts_code(ts_code), trade_date)
    if key in PRICE_LIMIT_CACHE:
        return PRICE_LIMIT_CACHE[key][0]
    pro = get_tushare_pro()
    start_date = (datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    dataframe = pro.daily(
        ts_code=key[0],
        start_date=start_date,
        end_date=trade_date,
        fields="ts_code,trade_date,close,pre_close",
    )
    result = None
    if dataframe is not None and not dataframe.empty:
        rows = dataframe.copy()
        rows["trade_date"] = rows["trade_date"].astype(str)
        today_rows = rows[rows["trade_date"] == trade_date]
        if not today_rows.empty:
            result = safe_float(today_rows.iloc[0].get("pre_close"))
        if result is None:
            previous_rows = rows[rows["trade_date"] < trade_date].sort_values("trade_date")
            if not previous_rows.empty:
                result = safe_float(previous_rows.iloc[-1].get("close"))
    PRICE_LIMIT_CACHE[key] = (result, None)
    return result


def enrich_price_limit_context(watch_item: dict[str, Any], trade_date: str) -> dict[str, Any]:
    item = dict(watch_item)
    ts_code = str(item.get("ts_code") or "")
    name = str(item.get("name") or "")
    pre_close = fetch_pre_close(ts_code, trade_date)
    limit_pct = stock_limit_pct(ts_code, name)
    item["pre_close"] = pre_close
    item["limit_pct"] = limit_pct
    return item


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
        "source_family": "kpl_dynamic_watch",
        "note": " / ".join(note_parts),
    }


def manual_position_watch_item(row: dict[str, Any]) -> dict[str, Any] | None:
    ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
    if not ts_code:
        return None
    return {
        "ts_code": ts_code,
        "name": str(row.get("name") or ""),
        "role": "hold",
        "buy_price": row.get("cost_price"),
        "shares": row.get("quantity"),
        "stop_loss": row.get("stop_loss"),
        "target": row.get("target"),
        "entry_zone_low": row.get("entry_zone_low"),
        "entry_zone_high": row.get("entry_zone_high"),
        "source_family": "manual_position_snapshot",
        "signal_date": str(row.get("source_trade_date") or ""),
        "note": str(row.get("note") or "manual_position_snapshot; read_only; no_auto_trade"),
    }


def load_manual_position_watch_items(trade_date: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in load_manual_position_universe(cfg.REPO_DIR, trade_date):
        item = manual_position_watch_item(dict(row))
        if item is None:
            continue
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    return items


def market_watch_item(row: dict[str, Any]) -> dict[str, Any] | None:
    ts_code = normalize_ts_code(row.get("ts_code") or row.get("code"))
    if not ts_code:
        return None
    source_family = str(row.get("source_family") or "market_watch")
    role = "watch" if source_family == "s7_catalyst_shadow" else "market_watch"
    return {
        "ts_code": ts_code,
        "name": str(row.get("name") or ""),
        "role": role,
        "buy_price": row.get("cost_price"),
        "shares": row.get("quantity"),
        "stop_loss": row.get("stop_loss"),
        "target": row.get("target"),
        "entry_zone_low": row.get("entry_zone_low"),
        "entry_zone_high": row.get("entry_zone_high"),
        "source_family": source_family,
        "signal_date": str(row.get("source_trade_date") or ""),
        "note": str(row.get("note") or ""),
    }


def gemini_scenario_watch_item(row: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    ts_code = normalize_ts_code(row.get("ts_code"))
    if not ts_code:
        return None
    trigger_spec = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
    return {
        "ts_code": ts_code,
        "name": str(row.get("name") or ""),
        "role": "gemini_script_watch",
        "buy_price": None,
        "shares": None,
        "stop_loss": trigger_spec.get("stop_loss"),
        "target": trigger_spec.get("target") or trigger_spec.get("resistance_high"),
        "entry_zone_low": trigger_spec.get("entry_zone_low"),
        "entry_zone_high": trigger_spec.get("entry_zone_high") or trigger_spec.get("resistance_high"),
        "source_family": "gemini_scenario",
        "signal_date": str(context.get("brief_date") or context.get("date") or ""),
        "note": f"opening_scenario:{context.get('phase') or '-'}; read_only; no_auto_trade",
    }


def load_gemini_scenario_watch_items(trade_date: str) -> list[dict[str, Any]]:
    report = latest_opening_scenario_report(trade_date)
    rows = report.get("rows")
    if not isinstance(rows, list):
        return []
    context_by_code = load_opening_scenario_context(trade_date)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        context = context_by_code.get(ts_code, {})
        item = gemini_scenario_watch_item(row, context)
        if item is None:
            continue
        item = enrich_price_limit_context(item, trade_date)
        code = str(item.get("ts_code") or "")
        if code and code not in seen:
            seen.add(code)
            items.append(item)
    return items


def load_market_watch_items(trade_date: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in load_market_watch_universe(cfg.REPO_DIR, trade_date):
        if bool(row.get("post_close_evaluation_only")):
            continue
        item = market_watch_item(dict(row))
        if item is None:
            continue
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
    return items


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


def latest_catalyst_shadow_path(trade_date: str) -> Path | None:
    candidates: list[tuple[str, Path]] = []
    for path in cfg.TRACK_DIR.glob("catalyst_hunter_shadow_*.json"):
        value = path.stem.replace("catalyst_hunter_shadow_", "", 1)
        if len(value) == 8 and value.isdigit() and value <= trade_date:
            candidates.append((value, path))
    for _, path in reversed(sorted(candidates)):
        payload = read_json_object(path)
        rows = payload.get("candidates")
        if isinstance(rows, list) and rows:
            return path
    return None


def catalyst_shadow_watch_item(row: dict[str, Any], signal_date: str) -> dict[str, Any] | None:
    source_payload = row.get("source_payload")
    if not isinstance(source_payload, dict):
        source_payload = {}
    ts_code = normalize_ts_code(row.get("ts_code") or source_payload.get("ts_code"))
    if not ts_code:
        return None
    entry_zone = source_payload.get("entry_zone")
    entry_low = None
    entry_high = None
    if isinstance(entry_zone, list) and len(entry_zone) >= 2:
        entry_low = entry_zone[0]
        entry_high = entry_zone[1]
    name = str(row.get("name") or source_payload.get("name") or "")
    sector = str(row.get("sector") or source_payload.get("sector") or "")
    reason = str(source_payload.get("reason") or "")
    note_parts = [f"s7_catalyst_shadow:{signal_date}", sector, reason]
    return {
        "ts_code": ts_code,
        "name": name,
        "role": "watch",
        "buy_price": None,
        "shares": None,
        "stop_loss": source_payload.get("stop_loss"),
        "target": source_payload.get("target"),
        "entry_zone_low": entry_low,
        "entry_zone_high": entry_high,
        "source_family": "s7_catalyst_shadow",
        "signal_date": signal_date,
        "note": " / ".join(part for part in note_parts if part),
    }


def load_catalyst_shadow_watch_items(trade_date: str) -> list[dict[str, Any]]:
    path = latest_catalyst_shadow_path(trade_date)
    if path is None:
        return []
    payload = read_json_object(path)
    signal_date = str(payload.get("date") or payload.get("trade_date") or path.stem[-8:])
    if len(signal_date) != 8 or not signal_date.isdigit():
        return []
    signal_age_days = (pd.Timestamp(trade_date) - pd.Timestamp(signal_date)).days
    if signal_age_days < 0 or signal_age_days > CATALYST_SHADOW_LOOKBACK_DATES:
        return []
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        return []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in candidates:
        if not isinstance(row, dict):
            continue
        item = catalyst_shadow_watch_item(row, signal_date)
        if item is None:
            continue
        item = enrich_price_limit_context(item, trade_date)
        ts_code = item["ts_code"]
        if ts_code in seen:
            continue
        seen.add(ts_code)
        items.append(item)
    return items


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
    for item in load_catalyst_shadow_watch_items(trade_date):
        ts_code = str(item.get("ts_code") or "")
        if ts_code and ts_code not in seen:
            seen.add(ts_code)
            items.append(item)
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

    pre_close = safe_float(watch_item.get("pre_close"))
    limit_pct = safe_float(watch_item.get("limit_pct"))
    has_price_limit_context = pre_close is not None and pre_close > 0 and limit_pct is not None
    limit_up_price = None if not has_price_limit_context else round(pre_close * (1.0 + limit_pct), 2)
    limit_down_price = None if not has_price_limit_context else round(pre_close * (1.0 - limit_pct), 2)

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
            "pct_from_pre_close": None if pre_close is None or pre_close <= 0 else float((row["close"] - pre_close) / pre_close * 100.0),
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
        if limit_up_price is not None and close >= limit_up_price * (1 - PRICE_BAND_PCT):
            fire("structure", "hit_limit_up", row, {"limit_price": limit_up_price})
        if limit_down_price is not None and close <= limit_down_price * (1 + PRICE_BAND_PCT):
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
        broke = pd.DataFrame() if limit_up_price is None else post[post["close"] < limit_up_price * (1 - PRICE_BAND_PCT)]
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


def is_catalyst_watch_item(watch_item: dict[str, Any]) -> bool:
    return str(watch_item.get("source_family") or "") == "s7_catalyst_shadow"


def latest_bars_until_cutoff(bars: pd.DataFrame, cutoff: pd.Timestamp | None) -> pd.DataFrame:
    if cutoff is None:
        return bars.copy()
    return bars[bars["time"] <= cutoff].copy()


def safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def build_catalyst_watch_summary(
    watch_item: dict[str, Any],
    bars: pd.DataFrame,
    cutoff: pd.Timestamp | None,
) -> dict[str, Any] | None:
    selected = latest_bars_until_cutoff(bars, cutoff)
    if selected.empty:
        return None
    first = selected.iloc[0]
    latest = selected.iloc[-1]
    first_open = safe_float(first.get("open"))
    latest_close = safe_float(latest.get("close"))
    if first_open is None or first_open <= 0 or latest_close is None:
        return None

    day_high = float(selected["high"].max())
    day_low = float(selected["low"].min())
    price_range = max(day_high - day_low, 0.0)
    range_position = 0.5 if price_range <= 0 else (latest_close - day_low) / price_range
    pct_from_open = (latest_close - first_open) / first_open * 100.0
    entry_low = safe_float(watch_item.get("entry_zone_low"))
    entry_high = safe_float(watch_item.get("entry_zone_high"))
    stop_loss = safe_float(watch_item.get("stop_loss"))
    target = safe_float(watch_item.get("target"))
    in_entry_zone = entry_low is not None and entry_high is not None and entry_low <= latest_close <= entry_high

    head_vol = float(selected["vol"].head(5).mean()) if len(selected) >= 5 else 0.0
    tail_vol = float(selected["vol"].tail(5).mean()) if len(selected) >= 5 else 0.0
    vol_ratio = None if head_vol <= 0 else tail_vol / head_vol

    score = 50
    reasons: list[str] = []
    risks: list[str] = []
    if pct_from_open >= 1.5:
        score += 18
        reasons.append("开盘后涨幅较强")
    elif pct_from_open >= 0.2:
        score += 10
        reasons.append("开盘后保持红盘")
    elif pct_from_open <= -2.0:
        score -= 20
        risks.append("开盘后跌幅偏大")
    elif pct_from_open <= -0.8:
        score -= 10
        risks.append("开盘后走弱")

    if in_entry_zone:
        score += 18
        reasons.append("价格仍在观察区间")
    elif entry_low is not None and latest_close < entry_low:
        score -= 8
        risks.append("低于观察区间")
    elif entry_high is not None and latest_close > entry_high and pct_from_open <= 5.0:
        score += 8
        reasons.append("突破观察区间上沿")

    if range_position >= 0.7:
        score += 12
        reasons.append("位于日内区间上方")
    elif range_position <= 0.3:
        score -= 12
        risks.append("位于日内区间下方")

    if vol_ratio is not None and vol_ratio >= 1.5 and pct_from_open >= 0:
        score += 10
        reasons.append("近端量能放大")
    elif vol_ratio is not None and vol_ratio >= 1.5 and pct_from_open < 0:
        score -= 10
        risks.append("放量但价格偏弱")

    if stop_loss is not None and latest_close < stop_loss:
        score -= 30
        risks.append("跌破风控价")
    if target is not None and latest_close >= target:
        score += 8
        reasons.append("触及目标价附近")

    bounded_score = max(0, min(100, score))
    if bounded_score >= 75:
        decision = "优先观察"
    elif bounded_score >= 55:
        decision = "继续观察"
    else:
        decision = "降权等待"

    return {
        "ts_code": watch_item["ts_code"],
        "name": watch_item.get("name", ""),
        "signal_date": watch_item.get("signal_date"),
        "time": latest["time"].strftime("%Y-%m-%d %H:%M:%S"),
        "close": round(latest_close, 2),
        "pct_from_open": round(pct_from_open, 2),
        "range_position": round(range_position, 3),
        "vol_ratio_tail_vs_head": None if vol_ratio is None else round(vol_ratio, 2),
        "entry_zone": [entry_low, entry_high],
        "stop_loss": stop_loss,
        "target": target,
        "score": bounded_score,
        "decision": decision,
        "reasons": reasons[:3],
        "risks": risks[:3],
        "note": watch_item.get("note", ""),
    }


def render_catalyst_watch_summary(rows: list[dict[str, Any]], trade_date: str) -> str:
    sorted_rows = sorted(rows, key=lambda item: int(item.get("score") or 0), reverse=True)
    lines = [f"# S7 催化观察池盘中取舍 {trade_date}", ""]
    lines.append(f"- 观察票数: {len(rows)}")
    lines.append("- 边界: 只读观察建议; 不产生 BUY/AUTO_PASS/交易动作")
    lines.append(f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("## 排名")
    lines.append("")
    lines.append("排名 | 票 | 决策 | 分数 | 当前价 | 开盘后 | 量能 | 理由 | 风险")
    lines.append("---: | --- | --- | ---: | ---: | ---: | ---: | --- | ---")
    for idx, row in enumerate(sorted_rows, start=1):
        reasons = "、".join(row.get("reasons") or []) or "-"
        risks = "、".join(row.get("risks") or []) or "-"
        vol_ratio = row.get("vol_ratio_tail_vs_head")
        vol_text = "-" if vol_ratio is None else f"{vol_ratio:.2f}x"
        lines.append(
            " | ".join([
                str(idx),
                f"{row.get('ts_code')} {row.get('name', '')}",
                str(row.get("decision") or ""),
                str(row.get("score") or 0),
                f"{float(row.get('close') or 0):.2f}",
                f"{float(row.get('pct_from_open') or 0):+.2f}%",
                vol_text,
                reasons,
                risks,
            ])
        )
    lines.append("")
    return "\n".join(lines)


def push_catalyst_watch_summary(
    rows: list[dict[str, Any]],
    trade_date: str,
    state: dict[str, str],
    evidence_path: Path,
    run_stamp: str,
) -> bool:
    if not rows:
        return False
    sorted_rows = sorted(rows, key=lambda item: int(item.get("score") or 0), reverse=True)
    summary_time = str(sorted_rows[0].get("time") or "")
    push_key = f"{trade_date}|s7_catalyst_watch_summary|{summary_time[:16]}"
    if push_key in state:
        return False
    assist_signal = build_summary_assist_signal(
        module="intraday_watch",
        trading_day=trade_date,
        reason_code="s7_catalyst_watch_summary",
        human_reason="S7 催化观察池批量摘要",
        source_chain=["intraday_watch_summary", "s7_catalyst_shadow"],
        evidence_path=evidence_path,
        run_stamp=run_stamp,
    )
    if not summary_signal_is_accepted(assist_signal, trade_date, run_stamp, "catalyst_watch_summary"):
        return False
    top_rows = sorted_rows[:CATALYST_SUMMARY_TOP_N]
    top_count = sum(1 for row in sorted_rows if row.get("decision") == "优先观察")
    wait_count = sum(1 for row in sorted_rows if row.get("decision") == "继续观察")
    down_count = sum(1 for row in sorted_rows if row.get("decision") == "降权等待")
    title = f"[观察] S7催化取舍 {trade_date} top={top_count}"
    content_lines = [
        f"## S7 催化观察池盘中取舍 {trade_date}",
        "",
        f"- 只读观察: 优先={top_count} / 等待={wait_count} / 降权={down_count}",
        render_assist_card_block(assist_signal),
        "",
        "### 前排",
    ]
    for idx, row in enumerate(top_rows, start=1):
        reasons = "、".join(row.get("reasons") or []) or "-"
        risks = "、".join(row.get("risks") or []) or "-"
        content_lines.append(
            f"{idx}. {row.get('name')}({row.get('ts_code')}) "
            f"{row.get('decision')} score={row.get('score')} "
            f"价={row.get('close')} 开盘后={row.get('pct_from_open')}% "
            f"理由={reasons} 风险={risks}"
        )
    ok = push_wechat(
        title=title,
        content="\n".join(content_lines),
        module="intraday_watch",
        retry=True,
    )
    if ok:
        state[push_key] = datetime.now().isoformat(timespec="seconds")
        print(f"[push] {title}")
    return bool(ok)


def push_run_degradation_summary(
    records: list[dict[str, Any]],
    pro_review_stats: dict[str, int] | None,
    trade_date: str,
    state: dict[str, str],
    evidence_path: Path,
    run_stamp: str,
) -> bool:
    flash_failed = sum(1 for record in records if (record.get("diagnosis_meta") or {}).get("status") == "failed_or_empty")
    pro_failed = 0 if pro_review_stats is None else int(pro_review_stats.get("failed", 0))
    disagreements = 0 if pro_review_stats is None else int(pro_review_stats.get("disagreement", 0))
    if flash_failed <= 0 and pro_failed <= 0 and disagreements <= 0:
        return False
    push_key = f"{trade_date}|intraday_watch_degradation|{datetime.now().strftime('%H%M')}"
    if push_key in state:
        return False
    assist_signal = build_summary_assist_signal(
        module="intraday_watch",
        trading_day=trade_date,
        reason_code="intraday_watch_degradation_summary",
        human_reason="盘中复核链路出现降级或分歧",
        source_chain=["intraday_watch_degradation", "model_review_status"],
        evidence_path=evidence_path,
        run_stamp=run_stamp,
    )
    if not summary_signal_is_accepted(assist_signal, trade_date, run_stamp, "degradation_summary"):
        return False
    title = f"[WATCH·降级] 盘中复核链路降级 {trade_date}"
    content_lines = []
    if flash_failed > 0:
        content_lines.append(f"- Flash 失败: {flash_failed}")
    if pro_failed > 0:
        content_lines.append(f"- Pro 失败: {pro_failed}")
    if disagreements > 0:
        content_lines.append(f"- Flash/Pro 分歧: {disagreements}")
    content = (
        f"## 盘中复核链路降级 {trade_date}\n\n"
        f"{render_assist_card_block(assist_signal)}"
        f"{chr(10).join(content_lines)}\n"
    )
    ok = push_wechat(title=title, content=content, module="intraday_watch", retry=True)
    if ok:
        state[push_key] = datetime.now().isoformat(timespec="seconds")
        print(f"[push] {title}")
    return bool(ok)


def build_summary_assist_signal(
    module: str,
    trading_day: str,
    reason_code: str,
    human_reason: str,
    source_chain: list[str],
    evidence_path: Path,
    run_stamp: str,
) -> dict[str, Any]:
    event_time = datetime.now().isoformat(timespec="seconds")
    signal = {
        "ts_event": event_time,
        "ts_emit": event_time,
        "trading_day": trading_day.replace("-", ""),
        "session_phase": session_phase_from_event_time(event_time),
        "symbol": "market",
        "name": "批量摘要",
        "current_price": None,
        "change_pct": None,
        "module": module,
        "action_class": "INFO",
        "severity": 0,
        "confidence": 0.0,
        "reason_code": reason_code,
        "human_reason": human_reason,
        "evidence": {
            "data_freshness_sec": 0,
            "source_chain": source_chain,
            "fallback_used": False,
            "non_trading_day": not is_trading_day(trading_day.replace("-", "")),
            "snapshot_refs": [str(evidence_path)],
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_event_time(event_time, 5),
        "manual_action_required": False,
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = f"{build_signal_id(signal)}_{run_stamp[-6:]}"
    return signal


def summary_signal_is_accepted(signal: dict[str, Any], trade_date: str, run_stamp: str, summary_name: str) -> bool:
    output_path = ASSIST_DIR / f"{summary_name}_assist_{trade_date}_{run_stamp}.jsonl"
    decision: FreshnessDecision = {
        "trading_day": trade_date.replace("-", ""),
        "is_trading_day": is_trading_day(trade_date.replace("-", "")),
        "max_freshness_sec": 90,
        "fallback_used": False,
        "reason": f"{summary_name}_push_gate",
    }
    result = route_signals([signal], decision, output_path)
    return str(signal["signal_id"]) in accepted_signal_ids(result)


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


def source_allows_relay_generated_boundaries(watch_item: dict[str, Any]) -> bool:
    return str(watch_item.get("source_family") or "") in {"ths_self_selected", "tata_watch", "market_watch"}


def direction_for_relay_generation(record: dict[str, Any]) -> str:
    diagnosis = record.get("diagnosis") if isinstance(record.get("diagnosis"), dict) else {}
    direction = action_direction(str(diagnosis.get("action") or "").lower())
    if direction in {"bullish", "risk"}:
        return direction
    return alert_direction(record.get("alert") or {})


def attach_relay_generated_boundaries(
    record: dict[str, Any],
    snapshot_by_code: dict[str, dict[str, Any]],
    kpl_by_code: dict[str, dict[str, Any]],
) -> None:
    watch_item = record.get("watch_item") if isinstance(record.get("watch_item"), dict) else {}
    if not source_allows_relay_generated_boundaries(watch_item):
        return
    ts_code = normalize_ts_code(watch_item.get("ts_code"))
    if not ts_code:
        return

    snapshot = snapshot_by_code.get(ts_code) or {"status": "missing", "reason": "snapshot_missing"}
    kpl = kpl_by_code.get(ts_code) or {"status": "missing", "reason": "kpl_missing"}
    try:
        kline_5m = fetch_relay_kline(ts_code, klt=5, lmt=48)
    except Exception as exc:
        kline_5m = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
    kline_rows = kline_5m.get("rows") if isinstance(kline_5m, dict) and isinstance(kline_5m.get("rows"), list) else []

    record["relay_context"] = {
        "snapshot": snapshot,
        "kline_5m": kline_5m,
        "kpl": kpl,
    }
    try:
        record["generated_boundaries"] = generated_ths_boundaries(
            direction_for_relay_generation(record),
            record.get("alert") or {},
            snapshot,
            kline_rows,
            kpl,
        )
    except Exception as exc:
        record["generated_boundaries"] = {
            "allow": False,
            "reason": "relay_generated_boundary_failed",
            "error": type(exc).__name__,
            "boundary_origin": None,
            "trigger_price": None,
            "support_price": None,
            "stop_price": None,
            "target_price": None,
            "boundary_sources": [],
            "boundary_count": 0,
            "has_closed_5min_source": False,
        }


def alert_push_key(record: dict[str, Any]) -> str:
    watch_item = record["watch_item"]
    alert = record["alert"]
    return f"{alert['time'][:10]}|{watch_item['ts_code']}|{alert['category']}:{alert['sub_event']}"


def action_direction(action: str) -> str:
    if action in {"enter", "add", "hold"}:
        return "bullish"
    if action in {"exit", "reduce", "drop"}:
        return "risk"
    return "mixed"


def model_directions_conflict(flash_diagnosis: dict[str, Any], pro_review: dict[str, Any]) -> bool:
    flash_direction = action_direction(str(flash_diagnosis.get("action") or "").lower())
    pro_direction = action_direction(str(pro_review.get("action") or "").lower())
    return flash_direction != "mixed" and pro_direction != "mixed" and flash_direction != pro_direction


def finalized_diagnosis(
    flash_diagnosis: dict[str, Any] | None,
    pro_review: dict[str, Any] | None,
    diagnosis_meta: dict[str, Any],
) -> dict[str, Any] | None:
    if isinstance(flash_diagnosis, dict) and isinstance(pro_review, dict):
        if model_directions_conflict(flash_diagnosis, pro_review):
            diagnosis_meta["final_status"] = "model_disagreement"
            return {
                "action": "watch",
                "confidence": min(
                    float(flash_diagnosis.get("confidence") or 0.0),
                    float(pro_review.get("confidence") or 0.0),
                ),
                "reason": "Flash与Pro方向相反，降级人工观察",
                "risk": "模型分歧",
            }
        diagnosis_meta["final_status"] = "pro_confirmed"
        return pro_review
    if isinstance(flash_diagnosis, dict):
        if diagnosis_meta.get("pro_review_status") in {"skipped_budget", "failed_or_empty", "skipped_quota"}:
            diagnosis_meta["final_status"] = "flash_only_degraded"
        else:
            diagnosis_meta["final_status"] = "flash_only"
        return flash_diagnosis
    diagnosis_meta["final_status"] = "no_model_diagnosis"
    return None


def should_push_signal(record: dict[str, Any], min_conf: float, state: dict[str, str]) -> bool:
    if alert_push_key(record) in state:
        return False
    diag = record.get("diagnosis") or {}
    action = str(diag.get("action") or "").lower()
    if action not in {"exit", "reduce", "add", "enter", "drop", "hold", "watch"}:
        record["decision_push_gate"] = {
            "allow": False,
            "reason": "non_actionable_model_action",
        }
        return False
    verdict = intraday_decision_verdict(record, min_conf)
    record["decision_push_gate"] = verdict
    return bool(verdict["allow"])


def should_skip_gemini_diagnosis(watch_item: dict[str, Any]) -> bool:
    return str(watch_item.get("source_family") or "") == "gemini_scenario"


def pro_review_gate(
    alert: dict[str, Any],
    watch_item: dict[str, Any],
    redball_summary: dict[str, Any],
    diagnosis: dict[str, Any] | None,
) -> tuple[bool, str]:
    if not isinstance(diagnosis, dict):
        return False, "no_flash_diagnosis"
    action = str(diagnosis.get("action") or "").lower()
    confidence = diagnosis.get("confidence")
    if not isinstance(confidence, (int, float)):
        return False, "missing_flash_confidence"
    if action not in {"enter", "add", "exit", "reduce", "drop"}:
        return False, "non_actionable_flash_action"
    alert_record = {"alert": alert, "kpl_redball": redball_summary}
    source_family = str(watch_item.get("source_family") or "")
    if not source_family:
        return False, "missing_source_family"
    if alert.get("pct_from_pre_close") is None:
        return False, "missing_pct_from_pre_close"
    redball_ready = bool(redball_summary.get("ready"))
    redball_score = redball_summary.get("health_score")
    redball_band = str(redball_summary.get("health_band") or "")
    direction = alert_direction(alert)
    action_side = action_direction(action)

    if action in {"enter", "add"} and confidence >= 0.72 and redball_band != "weak":
        return True, "flash_high_conf_positive"
    if action in {"exit", "reduce"} and confidence >= 0.72:
        return True, "flash_high_conf_risk"
    if source_family == "s7_catalyst_shadow" and action == "enter" and confidence >= 0.72:
        return True, "s7_catalyst_enter"
    if redball_boosted_push(alert_record) and confidence >= 0.65 and action_side == direction:
        return True, "redball_confirmed_signal"
    if redball_ready and direction == "bullish" and redball_band == "weak":
        return True, "bullish_price_redball_divergence"
    if redball_ready and direction == "risk" and isinstance(redball_score, (int, float)) and redball_score >= KPL_REDBALL_STRONG_SCORE:
        return True, "risk_price_redball_divergence"
    return False, "gate_not_met"


def pro_review_rank(record: dict[str, Any]) -> tuple[int, int, float, float]:
    meta = record.get("diagnosis_meta") or {}
    gate = str(meta.get("pro_review_gate") or "")
    alert = record.get("alert") or {}
    diagnosis = record.get("flash_diagnosis") or {}
    direction_score = 2 if action_direction(str(diagnosis.get("action") or "").lower()) == "risk" else 1
    gate_score = {
        "redball_confirmed_signal": 4,
        "bullish_price_redball_divergence": 3,
        "risk_price_redball_divergence": 3,
        "flash_high_conf_risk": 2,
        "flash_high_conf_positive": 2,
        "s7_catalyst_enter": 1,
    }.get(gate, 0)
    pct = alert.get("pct_from_pre_close")
    confidence = diagnosis.get("confidence")
    return (
        direction_score,
        gate_score,
        abs(float(pct)) if isinstance(pct, (int, float)) else 0.0,
        float(confidence) if isinstance(confidence, (int, float)) else 0.0,
    )


def apply_auto_pro_reviews(
    records: list[dict[str, Any]],
    min_conf: float,
    push_state: dict[str, str],
    priors: dict[tuple[str, str], dict[str, Any]],
    llm_budget_started_at: float,
    llm_budget_seconds: float,
    pro_review_model: str,
    base_model: str,
) -> dict[str, int]:
    stats = {"eligible": 0, "selected": 0, "completed": 0, "skipped_quota": 0, "skipped_budget": 0, "failed": 0, "disagreement": 0}
    candidates: list[dict[str, Any]] = []
    for record in records:
        meta = record.get("diagnosis_meta")
        if not isinstance(meta, dict):
            continue
        if not should_push_signal(record, min_conf, push_state):
            meta["pro_review_status"] = "skipped_not_push_candidate"
            continue
        ok, reason = pro_review_gate(record["alert"], record["watch_item"], record.get("kpl_redball") or {}, record.get("flash_diagnosis"))
        meta["pro_review_gate"] = reason
        if ok:
            candidates.append(record)
    selected = sorted(candidates, key=pro_review_rank, reverse=True)[:MAX_PRO_REVIEWS_PER_RUN]
    selected_ids = {id(record) for record in selected}
    stats["eligible"] = len(candidates)
    stats["selected"] = len(selected)
    stats["skipped_quota"] = max(0, len(candidates) - len(selected))
    for record in candidates:
        if id(record) not in selected_ids:
            meta = record.get("diagnosis_meta") or {}
            meta["pro_review_status"] = "skipped_quota"
            record["diagnosis"] = finalized_diagnosis(record.get("flash_diagnosis"), None, meta)
    if pro_review_model == base_model:
        return stats
    for record in selected:
        meta = record.get("diagnosis_meta") or {}
        elapsed = time.monotonic() - llm_budget_started_at
        remaining = llm_budget_seconds - elapsed
        if remaining < PRO_REVIEW_MIN_REMAINING_SECONDS:
            meta["pro_review_status"] = "skipped_budget"
            meta["pro_review_remaining_seconds"] = round(max(remaining, 0.0), 1)
            stats["skipped_budget"] += 1
            record["diagnosis"] = finalized_diagnosis(record.get("flash_diagnosis"), None, meta)
            continue
        pro_timeout = min(DEEPSEEK_TIMEOUT_SECONDS, remaining)
        pro_review = diagnose_alert(
            record["alert"],
            record["watch_item"],
            record.get("window_summary") or {},
            record.get("kpl_redball") or {},
            priors,
            pro_timeout,
            pro_review_model,
        )
        record["pro_review"] = pro_review
        meta["pro_review_status"] = "completed" if pro_review else "failed_or_empty"
        meta["pro_review_model"] = pro_review_model
        meta["pro_review_timeout_seconds"] = round(pro_timeout, 1)
        if pro_review:
            stats["completed"] += 1
        else:
            stats["failed"] += 1
        record["diagnosis"] = finalized_diagnosis(record.get("flash_diagnosis"), pro_review, meta)
        if meta.get("final_status") == "model_disagreement":
            stats["disagreement"] += 1
    return stats


def call_deepseek(system: str, user: str, timeout_seconds: float, model: str) -> dict[str, Any] | None:
    api_key = (get_config("deepseek_key") or "").strip()
    if not api_key:
        print("[warn] deepseek_key empty, skipping LLM", file=sys.stderr)
        return None
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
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
    model: str,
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
        "5. confidence ≥ 0.65 只表示模型候选；方糖推送另需 ≥0.70 且价格边界清楚。不确定就给 0.4~0.55,不要硬给高分。\n"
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
    result = call_deepseek(
        system,
        json.dumps(user_payload, ensure_ascii=False, indent=2, default=str),
        timeout_seconds,
        model,
    )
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


def display_scenario(value: Any) -> str:
    labels = {
        "A": "A 兑现/修复",
        "B": "B 未确认",
        "C": "C 破裂风险",
        "CONFLICT": "多空冲突",
        "BASELINE": "竞价基线",
        "INSUFFICIENT_BRIEF": "剧本字段不足",
        "DATA_FETCH_FAIL": "分钟数据不足",
    }
    return labels.get(str(value or ""), str(value or "-"))


def latest_opening_scenario_report(trade_date: str) -> dict[str, Any]:
    day_dir = cfg.TRACK_DIR / "opening_scenario" / trade_date
    snapshots = sorted(day_dir.glob("snapshot_*.json"))
    for path in reversed(snapshots):
        payload = read_json_object(path)
        if str(payload.get("date") or "") == trade_date:
            return payload
    latest_path = cfg.TRACK_DIR / "opening_scenario" / "opening_scenario_latest.json"
    if latest_path.exists():
        payload = read_json_object(latest_path)
        if str(payload.get("date") or "") == trade_date:
            return payload
    return {}


def load_opening_scenario_context(trade_date: str) -> dict[str, dict[str, Any]]:
    report = latest_opening_scenario_report(trade_date)
    rows = report.get("rows")
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(row.get("ts_code"))
        if not ts_code:
            continue
        forecast = row.get("forward_forecast")
        if not isinstance(forecast, dict):
            forecast = {}
        trigger_spec = row.get("trigger_spec") if isinstance(row.get("trigger_spec"), dict) else {}
        result[ts_code] = {
            "date": report.get("date"),
            "phase": report.get("phase"),
            "brief_date": report.get("brief_date"),
            "scenario": row.get("scenario"),
            "scenario_label": row.get("label") or display_scenario(row.get("scenario")),
            "most_likely_path": forecast.get("most_likely_path") or row.get("scenario"),
            "reason": row.get("reason"),
            "probabilities": forecast.get("heuristic_probabilities") if isinstance(forecast.get("heuristic_probabilities"), dict) else {},
            "semantic_action": row.get("semantic_action"),
            "trade_mode": row.get("trade_mode"),
            "position_state": row.get("position_state") if isinstance(row.get("position_state"), dict) else {},
            "execution_rules": row.get("execution_rules") if isinstance(row.get("execution_rules"), dict) else {},
            "forbidden_actions": row.get("forbidden_actions") if isinstance(row.get("forbidden_actions"), list) else [],
            "report_semantics": row.get("report_semantics") if isinstance(row.get("report_semantics"), dict) else {},
            "trigger_spec": trigger_spec,
            "resistance_high": trigger_spec.get("resistance_high"),
        }
    return result


def opening_scenario_line(context: dict[str, Any]) -> str:
    if not context:
        return "- Gemini剧本: 未覆盖该票\n"
    probabilities = context.get("probabilities") if isinstance(context.get("probabilities"), dict) else {}
    probability_text = ""
    if probabilities:
        probability_text = (
            f"; 概率 A={probabilities.get('A', '-')} "
            f"B={probabilities.get('B', '-')} C={probabilities.get('C', '-')}"
        )
    return (
        f"- Gemini剧本: {display_scenario(context.get('scenario'))}; "
        f"下一段偏向 {display_scenario(context.get('most_likely_path'))}; "
        f"阶段 {context.get('phase', '-')}{probability_text}\n"
    )


def push_alert_if_high_signal(
    record: dict[str, Any],
    min_conf: float,
    state: dict[str, str],
    dry_run: bool = False,
) -> bool:
    """Decision-grade signal -> FangTang push. Returns whether push happened."""
    diag = record.get("diagnosis") or {}
    conf = diag.get("confidence")
    action = (diag.get("action") or "").lower()
    redball_boosted = redball_boosted_push(record)
    diagnosis_meta = record.get("diagnosis_meta") or {}
    actionable = {"exit", "reduce", "add", "enter", "drop", "hold", "watch"}
    if not redball_boosted and diagnosis_meta.get("final_status") != "model_disagreement" and (conf is None or conf < min_conf or action not in actionable):
        return False

    w = record["watch_item"]
    a = record["alert"]
    is_gemini_scenario = str(w.get("source_family") or "") == "gemini_scenario"
    assist_signal = record.get("assist_signal") if isinstance(record.get("assist_signal"), dict) else {}
    redball = record.get("kpl_redball") or {}
    flash_diag = record.get("flash_diagnosis") or {}
    pro_diag = record.get("pro_review") or {}
    opening_scenario = record.get("opening_scenario") if isinstance(record.get("opening_scenario"), dict) else {}
    opening_position_state = opening_scenario.get("position_state") if isinstance(opening_scenario.get("position_state"), dict) else {}
    opening_semantic_action = str(opening_scenario.get("semantic_action") or "").upper()
    if (
        opening_semantic_action in {"WATCH_FLAT", "REDUCE_EXIT"}
        or bool(opening_position_state.get("is_flat"))
    ) and action in {"add", "enter"}:
        record["opening_scenario_semantic_suppressed"] = True
        return False
    # 去重 key:同一只票同一类异动同一日只推一次
    push_key = alert_push_key(record)
    if push_key in state:
        return False
    decision_gate = record.get("decision_push_gate")
    if not isinstance(decision_gate, dict):
        decision_gate = intraday_decision_verdict(record, min_conf)
        record["decision_push_gate"] = decision_gate
    if not bool(decision_gate.get("allow")):
        return False

    pct = a.get("pct_from_pre_close")
    pct_str = f"{pct:+.2f}%" if pct is not None else "n/a"
    action_class = str(assist_signal.get("action_class") or "WATCH")
    title = f"[{action_class}] {w.get('name','?')} {pct_str}"
    redball_label = redball_signal_label(a, redball) if isinstance(redball, dict) else "红球未就绪:missing"
    redball_line = "- 红球: 未取得有效红球数据"
    if isinstance(redball, dict) and redball.get("ready"):
        redball_line = (
            f"- 红球: {redball_label}; 健康分 {redball.get('health_score')} "
            f"({redball.get('health_band')}); 买压 {redball.get('buy_pressure_pct')}%; "
            f"净额 {redball.get('net_amount_wan')}万; 最近 {redball.get('trend_direction')}"
        )
    confidence_line = "- 最终 confidence: Gemini规则异动，未调用模型\n" if is_gemini_scenario else f"- 最终 confidence: {conf:.2f}\n" if conf is not None else "- 最终 confidence: 未调用或未返回\n"
    flash_line = ""
    if is_gemini_scenario:
        flash_line = "- Flash复核: 已跳过；Gemini剧本票仅规则提示\n"
    elif isinstance(flash_diag, dict) and flash_diag:
        flash_conf = flash_diag.get("confidence")
        flash_conf_text = f"{flash_conf:.2f}" if isinstance(flash_conf, (int, float)) else "n/a"
        flash_line = f"- Flash复核: confidence={flash_conf_text}；{flash_diag.get('reason', '')}\n"
    pro_line = ""
    if is_gemini_scenario:
        pro_line = ""
    elif isinstance(pro_diag, dict) and pro_diag:
        pro_conf = pro_diag.get("confidence")
        pro_conf_text = f"{pro_conf:.2f}" if isinstance(pro_conf, (int, float)) else "n/a"
        pro_line = f"- Pro复核: confidence={pro_conf_text}；{pro_diag.get('reason', '')}\n"
    elif diagnosis_meta.get("pro_review_gate") or diagnosis_meta.get("pro_review_status"):
        pro_line = (
            f"- Pro复核: 未完成；status={diagnosis_meta.get('pro_review_status', 'not_triggered')}；"
            f"gate={diagnosis_meta.get('pro_review_gate', '-')}\n"
        )
    # 标题超 32 字方糖会截断,push_wechat 已自带保护
    content = (
        f"## {w.get('name')} ({w['ts_code']})\n\n"
        f"- 时间: {a['time']}\n"
        f"- 异动: {a['category']} / {a['sub_event']}\n"
        f"- 当前价: {a['close']:.2f}  (今日 {pct_str})\n"
        f"- 观察来源: {w.get('note','')}\n"
        f"{redball_line}\n"
        f"- 决策级预测: {decision_gate.get('summary', '')}\n"
        f"{opening_scenario_line(opening_scenario)}"
        f"\n"
        f"### 模型诊断\n"
        f"{render_assist_card_block(assist_signal)}"
        f"{confidence_line}"
        f"{flash_line}"
        f"{pro_line}"
    )
    if is_gemini_scenario:
        content += (
            f"- 理由: Gemini剧本票规则异动: {a['category']} / {a['sub_event']}\n"
            "- 风险: 仅人工复核提示，不引用模型操作措辞\n"
        )
    else:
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


def render_assist_card_block(signal: dict[str, Any]) -> str:
    evidence = signal.get("evidence") if isinstance(signal.get("evidence"), dict) else {}
    source_chain = evidence.get("source_chain") if isinstance(evidence.get("source_chain"), list) else []
    snapshot_refs = evidence.get("snapshot_refs") if isinstance(evidence.get("snapshot_refs"), list) else []
    source_text = " / ".join(str(item) for item in source_chain) or "missing"
    refs_text = " / ".join(str(item) for item in snapshot_refs) or "missing"
    freshness = evidence.get("data_freshness_sec", "missing")
    fallback = evidence.get("fallback_used", "missing")
    non_trading = evidence.get("non_trading_day", "missing")
    return (
        f"- action_class: **{signal.get('action_class', 'INFO')}**\n"
        f"- freshness: {freshness}s; fallback={fallback}; non_trading_day={non_trading}\n"
        f"- source_chain: {source_text}\n"
        f"- expires_at: {signal.get('expires_at', 'missing')}\n"
        f"- evidence_refs: {refs_text}\n"
        f"- 人工边界: 仅提示人工复核，不自动交易\n"
    )


def build_intraday_assist_signal(record: dict[str, Any], trade_date: str, evidence_path: Path) -> dict[str, Any]:
    watch_item = record["watch_item"]
    alert = record["alert"]
    diagnosis = record.get("diagnosis") or {}
    diagnosis_meta = record.get("diagnosis_meta") or {}
    action = str(diagnosis.get("action") or "").lower()
    direction = action_direction(action)
    event_time = str(alert.get("time") or "")
    freshness_sec = freshness_seconds(event_time)
    fallback_used = diagnosis_meta.get("final_status") in {"flash_only_degraded", "model_disagreement"} or diagnosis_meta.get("pro_review_status") in {"skipped_budget", "failed_or_empty", "skipped_quota"}
    action_class = "WATCH"
    severity = 1
    manual_required = False
    if direction == "risk":
        action_class = "MANUAL_CONFIRM"
        severity = 2
        manual_required = True
    elif diagnosis_meta.get("final_status") == "model_disagreement":
        action_class = "MANUAL_CONFIRM"
        severity = 2
        manual_required = True
    elif redball_boosted_push(record):
        action_class = "WATCH"
        severity = 1
    if str(watch_item.get("source_family") or "") in {"s7_catalyst_shadow", "catalyst_hunter_shadow", "catalyst_hunter"} and action_class in {"MANUAL_CONFIRM", "REJECT", "RISK_BLOCK"}:
        action_class = "WATCH"
        severity = 1
        manual_required = False
    source_family = str(watch_item.get("source_family") or "")
    if source_family == "gemini_scenario":
        action_class = "WATCH"
        severity = 1
        manual_required = False
        reason = f"Gemini剧本票规则异动: {alert.get('category')}/{alert.get('sub_event')}"
        confidence = 0.0
    else:
        reason = str(diagnosis.get("reason") or redball_signal_label(alert, record.get("kpl_redball") or {}))[:80]
        confidence = float(diagnosis.get("confidence") or 0.0)
    signal = {
        "ts_event": iso_from_event_time(event_time),
        "ts_emit": datetime.now().isoformat(timespec="seconds"),
        "trading_day": trade_date.replace("-", ""),
        "session_phase": session_phase_from_event_time(event_time),
        "symbol": str(watch_item.get("ts_code") or ""),
        "name": str(watch_item.get("name") or ""),
        "current_price": alert.get("close"),
        "change_pct": alert.get("pct_from_pre_close"),
        "module": "intraday_watch",
        "action_class": action_class,
        "severity": severity,
        "confidence": confidence,
        "reason_code": f"intraday_{alert.get('category')}_{alert.get('sub_event')}",
        "human_reason": reason or "盘中异动触发人工复核",
        "evidence": {
            "data_freshness_sec": freshness_sec,
            "source_chain": source_chain_for_intraday(record),
            "fallback_used": bool(fallback_used),
            "non_trading_day": not is_trading_day(trade_date.replace("-", "")),
            "snapshot_refs": [str(evidence_path)],
        },
        "conflicts_with": [],
        "supersedes": [],
        "expires_at": expires_at_from_event_time(event_time, 5),
        "manual_action_required": manual_required,
        "shadow_or_assist": "assist",
    }
    signal["signal_id"] = build_signal_id(signal)
    return signal


def prepare_intraday_assist_routes(
    records: list[dict[str, Any]],
    min_conf: float,
    state: dict[str, str],
    trade_date: str,
    evidence_path: Path,
    run_stamp: str,
) -> set[str]:
    raw_signals: list[dict[str, Any]] = []
    record_by_id: dict[str, dict[str, Any]] = {}
    for record in records:
        if not should_push_signal(record, min_conf, state):
            continue
        signal = build_intraday_assist_signal(record, trade_date, evidence_path)
        record["assist_signal"] = signal
        raw_signals.append(signal)
        record_by_id[str(signal["signal_id"])] = record
    output_path = ASSIST_DIR / f"intraday_watch_assist_{trade_date}_{run_stamp}.jsonl"
    decision: FreshnessDecision = {
        "trading_day": trade_date.replace("-", ""),
        "is_trading_day": is_trading_day(trade_date.replace("-", "")),
        "max_freshness_sec": 90,
        "fallback_used": False,
        "reason": "intraday_watch_push_gate",
    }
    result = route_signals(raw_signals, decision, output_path)
    ids = accepted_signal_ids(result)
    for signal_id, record in record_by_id.items():
        record["assist_gate_status"] = "accepted" if signal_id in ids else "blocked"
    return ids


def source_chain_for_intraday(record: dict[str, Any]) -> list[str]:
    alert = record.get("alert") or {}
    watch_item = record.get("watch_item") or {}
    chain = [f"intraday_bar@{alert.get('time', '')}", f"watch_item@{watch_item.get('source_family', 'unknown')}"]
    if isinstance(record.get("kpl_redball"), dict) and record["kpl_redball"].get("ready"):
        chain.append(f"kpl_redball@{record['kpl_redball'].get('source', 'unknown')}")
    if isinstance(record.get("opening_scenario"), dict) and record["opening_scenario"]:
        chain.append("gemini_script_context")
    return chain


def iso_from_event_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").isoformat(timespec="seconds")
        except ValueError:
            return datetime.now().isoformat(timespec="seconds")


def expires_at_from_event_time(value: str, minutes: int) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_event_time(value))
    except ValueError:
        event_dt = datetime.now()
    return (event_dt + pd.Timedelta(minutes=minutes)).isoformat(timespec="seconds")


def freshness_seconds(value: str) -> int:
    try:
        event_dt = datetime.fromisoformat(iso_from_event_time(value))
    except ValueError:
        return 10**9
    return max(0, int((datetime.now() - event_dt).total_seconds()))


def session_phase_from_event_time(value: str) -> str:
    try:
        event_dt = datetime.fromisoformat(iso_from_event_time(value))
    except ValueError:
        return "after_close"
    hhmm = event_dt.hour * 100 + event_dt.minute
    if hhmm < 925:
        return "pre_open"
    if hhmm < 930:
        return "call_auction"
    if hhmm <= 1130:
        return "am"
    if hhmm < 1300:
        return "noon"
    if hhmm <= 1500:
        return "pm"
    return "after_close"


def render_markdown(records: list[dict[str, Any]], trade_date: str) -> str:
    model_candidates = [r for r in records if r.get("diagnosis") and (r["diagnosis"].get("confidence") or 0) >= 0.65]
    redball_boosted_count = sum(1 for r in records if redball_boosted_push(r))
    llm_budget_skipped = sum(1 for r in records if (r.get("diagnosis_meta") or {}).get("status") == "skipped_budget")
    sorted_records = sorted(records, key=lambda item: str((item.get("alert") or {}).get("time") or ""))
    lines = []
    lines.append(f"# 盘中异动监控简报 {trade_date}")
    lines.append("")
    lines.append(f"- 总异动数: {len(records)}")
    lines.append(f"- 模型候选 (conf ≥ 0.65, 方糖另过决策级门禁): {len(model_candidates)}")
    lines.append(f"- 红球确认异动: {redball_boosted_count}")
    lines.append(f"- LLM 预算跳过数: {llm_budget_skipped}")
    lines.append(f"- 生成时间: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")

    if model_candidates:
        lines.append("## 模型候选 (conf ≥ 0.65, 非方糖推送承诺)")
        lines.append("")
        lines.append("时间 | 票 | 角色 | 异动 | 红球 | 动作 | conf | reason | risk")
        lines.append("--- | --- | --- | --- | --- | --- | ---: | --- | ---")
        for r in model_candidates:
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
    print(f"[info] llm model: {args.llm_model}; budget seconds: {args.llm_budget_seconds:.1f}")

    INTRADAY_DIR.mkdir(parents=True, exist_ok=True)
    all_records: list[dict[str, Any]] = []
    catalyst_watch_summaries: list[dict[str, Any]] = []
    opening_scenario_context = load_opening_scenario_context(trade_date)
    llm_budget_exhausted = False
    llm_budget_started_at = time.monotonic()
    for item in watch_items:
        ts_code = item["ts_code"]
        print(f"[info] fetching minutes for {ts_code} ({item.get('name','')})", flush=True)
        try:
            bars = fetch_minute_bars(ts_code, trade_date)
        except Exception as exc:
            print(
                f"[warn] fetch minute bars failed: ts_code={ts_code} trade_date={trade_date} "
                f"error={type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            continue
        if bars.empty:
            print(f"[warn] no minute bars for {ts_code} on {trade_date}", file=sys.stderr)
            continue
        if is_catalyst_watch_item(item):
            watch_summary = build_catalyst_watch_summary(item, bars, cutoff)
            if watch_summary is not None:
                catalyst_watch_summaries.append(watch_summary)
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
            flash_diagnosis = None
            pro_review = None
            diagnosis_meta: dict[str, Any] | None = None
            if should_skip_gemini_diagnosis(item):
                diagnosis_meta = {
                    "status": "skipped_gemini_rule_only",
                    "reason": "gemini_scenario_events_are_rule_only",
                }
            elif not args.no_llm:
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
                    diagnosis = diagnose_alert(
                        alert,
                        item,
                        window,
                        redball_summary,
                        priors,
                        timeout_seconds,
                        args.llm_model,
                    )
                    flash_diagnosis = diagnosis
                    diagnosis_meta = {
                        "status": "completed" if diagnosis else "failed_or_empty",
                        "timeout_seconds": round(timeout_seconds, 1),
                        "model": args.llm_model,
                    }
            all_records.append({
                "watch_item": item,
                "alert": alert,
                "window_summary": window,
                "kpl_redball": redball_summary,
                "opening_scenario": opening_scenario_context.get(item["ts_code"], {}),
                "diagnosis": diagnosis,
                "flash_diagnosis": flash_diagnosis,
                "pro_review": pro_review,
                "diagnosis_meta": diagnosis_meta,
            })

    push_state = load_push_state()
    pro_review_stats: dict[str, int] | None = None
    if args.auto_pro_review and not args.no_llm:
        pro_review_stats = apply_auto_pro_reviews(
            all_records,
            args.push_min_conf,
            push_state,
            priors,
            llm_budget_started_at,
            args.llm_budget_seconds,
            args.pro_review_model,
            args.llm_model,
        )
    for record in all_records:
        meta = record.get("diagnosis_meta")
        if isinstance(meta, dict) and not meta.get("final_status"):
            record["diagnosis"] = finalized_diagnosis(record.get("flash_diagnosis"), record.get("pro_review"), meta)

    relay_candidate_records = [
        record for record in all_records
        if source_allows_relay_generated_boundaries(record.get("watch_item") or {})
    ]
    if relay_candidate_records:
        relay_codes = sorted({normalize_ts_code((record.get("watch_item") or {}).get("ts_code")) for record in relay_candidate_records})
        relay_codes = [code for code in relay_codes if code]
        try:
            snapshot_result = fetch_relay_snapshot_batch(relay_codes)
        except Exception as exc:
            snapshot_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
        try:
            kpl_result = fetch_kpl_snapshot_batch(relay_codes)
        except Exception as exc:
            kpl_result = {"status": "missing", "reason": "fetch_failed", "error": type(exc).__name__, "rows": []}
        snapshot_by_code = {
            normalize_ts_code(row.get("ts_code") or row.get("code")): row
            for row in snapshot_result.get("rows", [])
            if isinstance(row, dict) and normalize_ts_code(row.get("ts_code") or row.get("code"))
        }
        kpl_by_code = {
            normalize_ts_code(row.get("ts_code") or row.get("code")): row
            for row in kpl_result.get("rows", [])
            if isinstance(row, dict) and normalize_ts_code(row.get("ts_code") or row.get("code"))
        }
        for record in relay_candidate_records:
            attach_relay_generated_boundaries(record, snapshot_by_code, kpl_by_code)

    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = INTRADAY_DIR / f"intraday_watch_{trade_date}_{run_stamp}.jsonl"
    md_path = INTRADAY_DIR / f"intraday_watch_{trade_date}_{run_stamp}.md"
    catalyst_summary_json_path = INTRADAY_DIR / f"intraday_watch_catalyst_summary_{trade_date}_{run_stamp}.json"
    catalyst_summary_md_path = INTRADAY_DIR / f"intraday_watch_catalyst_summary_{trade_date}_{run_stamp}.md"

    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in all_records:
            normalized = json.loads(json.dumps(rec, default=normalize_for_json, ensure_ascii=False))
            fh.write(json.dumps(normalized, ensure_ascii=False) + "\n")

    md_path.write_text(render_markdown(all_records, trade_date), encoding="utf-8")
    if catalyst_watch_summaries:
        catalyst_summary_json_path.write_text(
            json.dumps(catalyst_watch_summaries, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        catalyst_summary_md_path.write_text(
            render_catalyst_watch_summary(catalyst_watch_summaries, trade_date),
            encoding="utf-8",
        )
    print(f"[done] alerts={len(all_records)}  jsonl={jsonl_path}")
    print(f"[done] md={md_path}")
    if catalyst_watch_summaries:
        print(f"[done] catalyst_watch_summaries={len(catalyst_watch_summaries)} json={catalyst_summary_json_path}")
    if pro_review_stats is not None:
        print(f"[done] pro_review_stats={pro_review_stats}")

    # 决策级信号 → 方糖推送
    if not args.no_push:
        before = dict(push_state)
        accepted_assist_ids = prepare_intraday_assist_routes(
            all_records,
            args.push_min_conf,
            push_state,
            trade_date,
            jsonl_path,
            run_stamp,
        )
        summary_pushed = False
        if args.push_watch_summary:
            summary_pushed = push_catalyst_watch_summary(catalyst_watch_summaries, trade_date, push_state, jsonl_path, run_stamp)
        degradation_pushed = push_run_degradation_summary(all_records, pro_review_stats, trade_date, push_state, jsonl_path, run_stamp)
        pushed = 0
        for rec in all_records:
            assist_signal = rec.get("assist_signal") if isinstance(rec.get("assist_signal"), dict) else {}
            if assist_signal and str(assist_signal.get("signal_id")) not in accepted_assist_ids:
                continue
            if push_alert_if_high_signal(rec, args.push_min_conf, push_state, dry_run=False):
                pushed += 1
        if push_state != before:
            save_push_state(push_state)
        print(
            f"[done] pushed={pushed} summary_pushed={summary_pushed} "
            f"degradation_pushed={degradation_pushed} (min_conf={args.push_min_conf})"
        )
    else:
        print(f"[done] push skipped (--no-push)")


if __name__ == "__main__":
    main()
