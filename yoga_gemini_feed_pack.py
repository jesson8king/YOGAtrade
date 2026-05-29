#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧾 yoga_gemini_feed_pack.py — Gemini 投喂包生成器
============================================================

目标：
  为单只 A 股生成一份可直接投喂 Gemini 的 Markdown 文档。

数据来源：
  - Tushare：日线、周线、分钟线、估值、资金流、指数环境
  - Relay/KPL：实时快照、市场情绪、板块强度（可用则注入）
  - Relay/AkShare：个股新闻（可用则注入）
  - 本地输入：持仓成本、股数、备注

原则：
  - fail-open：单一数据源失败不阻断整份文档输出
  - 原子写入：输出文档和原始 JSON 均使用原子写入
  - 不输出任何敏感配置明文

示例：
  python3 jaeger_base/yoga_gemini_feed_pack.py \
    --code 300265 \
    --entry-price 18.10 \
    --shares 2000 \
    --note "反复操作票，关注节后弱转强"
============================================================
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
sys.path.insert(0, BASE_PATH)

try:
    import pandas as pd
    import tushare as ts
except ImportError as exc:  # pragma: no cover
    raise SystemExit(f"缺少依赖: {exc}")

try:
    from jaeger_core import (
        BASE_PATH as CORE_BASE_PATH,
        TRACK_PATH,
        get_config,
        log,
        log_error,
        safe_json_save,
    )
    BASE_PATH = CORE_BASE_PATH
except ImportError:  # pragma: no cover
    TRACK_PATH = os.path.join(BASE_PATH, "track")

    def get_config(key: str, default=None):
        return default

    def log(msg: str, module: str = "GeminiFeed", **kwargs):
        now = dt.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}][{module}] {msg}", flush=True)

    def log_error(msg: str, exc: Exception = None, module: str = "GeminiFeed", **kwargs):
        suffix = f": {exc}" if exc else ""
        log(f"❌ {msg}{suffix}", module=module)

    def safe_json_save(filepath: str, data, atomic: bool = True) -> bool:
        os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
        tmp = filepath + ".tmp" if atomic else filepath
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        if atomic:
            os.replace(tmp, filepath)
        return True


MODULE = "GeminiFeed"
RELAY_URL = get_config("relay_url", "http://127.0.0.1:5088")
RELAY_SECRET = get_config("relay_secret", "")
DOWNLOAD_DIR = os.path.expanduser("~/Downloads")
OUTPUT_DIR = os.path.join(DOWNLOAD_DIR, "gemini feed")
_RELAY_HEALTH_CACHE: Optional[Dict[str, Any]] = None


@dataclass
class Holding:
    entry_price: Optional[float]
    shares: Optional[int]
    note: str


def today_str() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_ts_code(code: str) -> str:
    code = code.strip().upper()
    if "." in code:
        return code
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    return f"{code}.SZ"


def code6(ts_code: str) -> str:
    return ts_code.split(".")[0]


def load_name_map() -> Dict[str, Dict[str, str]]:
    path = os.path.join(BASE_PATH, "basic_cache.csv")
    if not os.path.exists(path):
        return {}
    try:
        df = pd.read_csv(path, dtype=str)
    except Exception as exc:
        log_error("basic_cache.csv 读取失败", exc=exc, module=MODULE)
        return {}
    mapping: Dict[str, Dict[str, str]] = {}
    for _, row in df.iterrows():
        ts_code = str(row.get("ts_code", "") or "")
        if not ts_code:
            continue
        mapping[ts_code] = {
            "name": str(row.get("name", "") or ""),
            "industry": str(row.get("industry", "") or ""),
        }
    return mapping


def make_pro():
    token = get_config("tushare_token", "")
    if not token:
        raise RuntimeError("tushare_token 未配置")
    ts.set_token(token)
    return ts.pro_api(token)


def safe_ts_call(fn, label: str, **kwargs):
    try:
        df = fn(**kwargs)
        if df is None:
            return pd.DataFrame()
        return df
    except Exception as exc:
        log_error(f"{label} 拉取失败", exc=exc, module=MODULE)
        return pd.DataFrame()


def safe_http_json(method: str, path: str, *, params=None, payload=None) -> Dict[str, Any]:
    url = RELAY_URL.rstrip("/") + path
    headers = {}
    if RELAY_SECRET:
        headers["X-Auth-Token"] = RELAY_SECRET
    try:
        if method == "GET":
            resp = requests.get(url, params=params, headers=headers, timeout=12)
        else:
            resp = requests.post(url, json=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            return data
        return {"ok": True, "data": data}
    except Exception as exc:
        log_error(f"Relay 调用失败: {path}", exc=exc, module=MODULE)
        return {"ok": False, "error": str(exc), "reason": "relay_request_failed"}


def probe_relay_health() -> Dict[str, Any]:
    global _RELAY_HEALTH_CACHE
    if _RELAY_HEALTH_CACHE is not None:
        return _RELAY_HEALTH_CACHE

    url = RELAY_URL.rstrip("/") + "/health"
    headers = {}
    if RELAY_SECRET:
        headers["X-Auth-Token"] = RELAY_SECRET
    try:
        resp = requests.get(url, headers=headers, timeout=2)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            _RELAY_HEALTH_CACHE = {"ok": True, "data": data}
        else:
            _RELAY_HEALTH_CACHE = {"ok": True, "data": {"raw": data}}
        return _RELAY_HEALTH_CACHE
    except Exception as exc:
        log_error("Relay 不可用，KPL/新闻增强层已降级", exc=exc, module=MODULE)
        _RELAY_HEALTH_CACHE = {"ok": False, "error": str(exc), "reason": "relay_unavailable"}
        return _RELAY_HEALTH_CACHE


def get_recent_trade_dates(pro, limit: int = 5) -> List[str]:
    end_date = today_str()
    start_date = (dt.datetime.now() - dt.timedelta(days=30)).strftime("%Y%m%d")
    cal = safe_ts_call(
        pro.trade_cal,
        "交易日历",
        exchange="SSE",
        start_date=start_date,
        end_date=end_date,
        is_open="1",
    )
    if cal.empty:
        return []
    dates = sorted(cal["cal_date"].astype(str).tolist(), reverse=True)
    return dates[:limit]


def fetch_price_frames(pro, ts_code: str) -> Dict[str, pd.DataFrame]:
    return {
        "daily_500": safe_ts_call(
            pro.daily,
            "日线500",
            ts_code=ts_code,
            limit=500,
        ),
        "weekly_160": safe_ts_call(
            pro.weekly,
            "周线160",
            ts_code=ts_code,
            limit=160,
        ),
        "daily_basic_20": safe_ts_call(
            pro.daily_basic,
            "daily_basic",
            ts_code=ts_code,
            limit=20,
            fields="ts_code,trade_date,turnover_rate,volume_ratio,pe_ttm,pb,ps_ttm,total_mv,circ_mv",
        ),
        "moneyflow_20": safe_ts_call(
            pro.moneyflow,
            "moneyflow",
            ts_code=ts_code,
            limit=20,
            fields="ts_code,trade_date,net_mf_amount,buy_elg_amount,sell_elg_amount,buy_lg_amount,sell_lg_amount",
        ),
        "fina_1": safe_ts_call(
            pro.fina_indicator,
            "fina_indicator",
            ts_code=ts_code,
            limit=1,
            fields="ts_code,end_date,roe,roa,grossprofit_margin,netprofit_margin,tr_yoy,or_yoy,q_gr_yoy,q_netprofit_yoy",
        ),
    }


def fetch_index_context(pro) -> Dict[str, pd.DataFrame]:
    latest_dates = get_recent_trade_dates(pro, limit=2)
    latest_trade_date = latest_dates[0] if latest_dates else today_str()
    return {
        "sh": safe_ts_call(
            pro.index_daily,
            "上证指数",
            ts_code="000001.SH",
            limit=10,
        ),
        "hs300": safe_ts_call(
            pro.index_daily,
            "沪深300",
            ts_code="399300.SZ",
            limit=10,
        ),
        "cyb": safe_ts_call(
            pro.index_daily,
            "创业板指",
            ts_code="399006.SZ",
            limit=10,
        ),
        "market_basic": safe_ts_call(
            pro.daily_basic,
            "全市场 daily_basic",
            trade_date=latest_trade_date,
            fields="ts_code,turnover_rate,volume_ratio",
        ),
    }


def compute_mas(daily_df: pd.DataFrame) -> pd.DataFrame:
    if daily_df.empty:
        return daily_df
    df = daily_df.copy()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values("trade_date")
    for col in ["open", "high", "low", "close", "vol", "amount", "pct_chg"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200).mean()
    return df


def summarize_latest_bar(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {}
    latest = df.iloc[-1]
    highest_20 = float(df["high"].tail(20).max()) if "high" in df.columns else None
    lowest_20 = float(df["low"].tail(20).min()) if "low" in df.columns else None
    highest_60 = float(df["high"].tail(60).max()) if "high" in df.columns else None
    lowest_60 = float(df["low"].tail(60).min()) if "low" in df.columns else None
    return {
        "trade_date": str(latest.get("trade_date", "")),
        "open": float(latest.get("open", 0) or 0),
        "high": float(latest.get("high", 0) or 0),
        "low": float(latest.get("low", 0) or 0),
        "close": float(latest.get("close", 0) or 0),
        "pct_chg": float(latest.get("pct_chg", 0) or 0),
        "vol": float(latest.get("vol", 0) or 0),
        "amount": float(latest.get("amount", 0) or 0),
        "ma50": float(latest.get("ma50", 0) or 0) if pd.notna(latest.get("ma50")) else None,
        "ma200": float(latest.get("ma200", 0) or 0) if pd.notna(latest.get("ma200")) else None,
        "high_20": highest_20,
        "low_20": lowest_20,
        "high_60": highest_60,
        "low_60": lowest_60,
    }


def summarize_daily_basic(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {}
    latest = df.sort_values("trade_date").iloc[-1]
    return {
        "trade_date": str(latest.get("trade_date", "")),
        "turnover_rate": float(latest.get("turnover_rate", 0) or 0),
        "volume_ratio": float(latest.get("volume_ratio", 0) or 0),
        "pe_ttm": float(latest.get("pe_ttm", 0) or 0),
        "pb": float(latest.get("pb", 0) or 0),
        "ps_ttm": float(latest.get("ps_ttm", 0) or 0),
        "total_mv_yi": round(float(latest.get("total_mv", 0) or 0) / 10000, 2),
        "circ_mv_yi": round(float(latest.get("circ_mv", 0) or 0) / 10000, 2),
    }


def summarize_moneyflow(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {}
    work = df.copy()
    work["trade_date"] = work["trade_date"].astype(str)
    for col in ["net_mf_amount", "buy_elg_amount", "sell_elg_amount", "buy_lg_amount", "sell_lg_amount"]:
        if col in work.columns:
            work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0)
    latest = work.sort_values("trade_date").iloc[-1]
    recent = work.sort_values("trade_date").tail(5)
    total_5d = float(recent["net_mf_amount"].sum()) / 10000
    return {
        "latest_trade_date": str(latest.get("trade_date", "")),
        "latest_main_net_yi": round(float(latest.get("net_mf_amount", 0) or 0) / 10000, 4),
        "latest_elg_net_yi": round(
            (float(latest.get("buy_elg_amount", 0) or 0) - float(latest.get("sell_elg_amount", 0) or 0)) / 10000,
            4,
        ),
        "latest_lg_net_yi": round(
            (float(latest.get("buy_lg_amount", 0) or 0) - float(latest.get("sell_lg_amount", 0) or 0)) / 10000,
            4,
        ),
        "main_net_5d_total_yi": round(total_5d, 4),
    }


def summarize_financials(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {}
    latest = df.iloc[0]
    result = {}
    for field in [
        "end_date",
        "roe",
        "roa",
        "grossprofit_margin",
        "netprofit_margin",
        "tr_yoy",
        "or_yoy",
        "q_gr_yoy",
        "q_netprofit_yoy",
    ]:
        val = latest.get(field)
        if pd.isna(val):
            result[field] = None
        elif field == "end_date":
            result[field] = str(val)
        else:
            result[field] = float(val)
    return result


def summarize_index(df: pd.DataFrame, label: str) -> Dict[str, Any]:
    if df.empty:
        return {"label": label}
    work = df.copy().sort_values("trade_date")
    latest = work.iloc[-1]
    prev = work.iloc[-2] if len(work) >= 2 else latest
    latest_close = float(latest.get("close", 0) or 0)
    prev_close = float(prev.get("close", 0) or 0)
    pct = ((latest_close - prev_close) / prev_close * 100) if prev_close else 0.0
    return {
        "label": label,
        "trade_date": str(latest.get("trade_date", "")),
        "close": latest_close,
        "day_change_pct": round(pct, 2),
    }


def get_kpl_bundle(code: str) -> Dict[str, Any]:
    relay_health = probe_relay_health()
    if not relay_health.get("ok"):
        return {
            "status": relay_health,
            "snapshot": relay_health,
            "emotion": relay_health,
            "block_flow": relay_health,
        }
    return {
        "status": safe_http_json("GET", "/api/kpl/status"),
        "snapshot": safe_http_json("GET", "/api/kpl/snapshot", params={"code": code}),
        "emotion": safe_http_json("GET", "/api/kpl/emotion"),
        "block_flow": safe_http_json("GET", "/api/kpl/block_flow"),
    }


def get_news_bundle(code: str, limit: int = 8) -> Dict[str, Any]:
    relay_health = probe_relay_health()
    if not relay_health.get("ok"):
        return relay_health
    return safe_http_json("POST", "/api/akshare/news", payload={"symbols": [code], "limit": limit})


def render_holdings_section(holding: Holding) -> str:
    lines = ["## 持仓信息"]
    if holding.entry_price is None and holding.shares is None and not holding.note:
        lines.append("- 未提供持仓信息")
        return "\n".join(lines)
    if holding.entry_price is not None:
        lines.append(f"- 成本价: {holding.entry_price:.2f}")
    if holding.shares is not None:
        lines.append(f"- 持仓股数: {holding.shares}")
    if holding.note:
        lines.append(f"- 备注: {holding.note}")
    return "\n".join(lines)


def render_market_context(index_summary: Dict[str, Dict[str, Any]], kpl_bundle: Dict[str, Any]) -> str:
    lines = ["## 外围与市场环境"]
    for key in ["sh", "hs300", "cyb"]:
        item = index_summary.get(key, {})
        if item.get("trade_date"):
            lines.append(
                f"- {item['label']}: {item['close']:.2f} ({item['day_change_pct']:+.2f}%) [{item['trade_date']}]"
            )
    emotion = kpl_bundle.get("emotion", {})
    if emotion.get("ok", True) is False and "error" in emotion:
        lines.append("- KPL 情绪: 获取失败，按日线环境分析")
    elif emotion:
        temp = emotion.get("temperature")
        zhqd = emotion.get("赚钱效应") or emotion.get("赚钱效应值")
        up_limit = emotion.get("涨停数") or emotion.get("limit_up_count")
        broken = emotion.get("炸板率") or emotion.get("broken_rate")
        parts = []
        if temp is not None:
            parts.append(f"温度 {temp}")
        if zhqd is not None:
            parts.append(f"赚钱效应 {zhqd}")
        if up_limit is not None:
            parts.append(f"涨停数 {up_limit}")
        if broken is not None:
            parts.append(f"炸板率 {broken}")
        if parts:
            lines.append(f"- KPL 情绪: {' | '.join(str(p) for p in parts)}")
    return "\n".join(lines)


def render_stock_facts(meta: Dict[str, Any], latest_bar: Dict[str, Any], basic_summary: Dict[str, Any],
                       flow_summary: Dict[str, Any], fina_summary: Dict[str, Any]) -> str:
    lines = ["## 个股事实卡"]
    lines.append(f"- 股票: {meta['name']} ({meta['ts_code']})")
    if meta.get("industry"):
        lines.append(f"- 行业: {meta['industry']}")
    if latest_bar:
        lines.append(
            f"- 最新日线: {latest_bar['trade_date']} 收 {latest_bar['close']:.2f} "
            f"涨跌 {latest_bar['pct_chg']:+.2f}% 高/低 {latest_bar['high']:.2f}/{latest_bar['low']:.2f}"
        )
        if latest_bar.get("ma50") is not None:
            lines.append(f"- MA50: {latest_bar['ma50']:.2f}")
        if latest_bar.get("ma200") is not None:
            lines.append(f"- MA200: {latest_bar['ma200']:.2f}")
        if latest_bar.get("high_20") is not None and latest_bar.get("low_20") is not None:
            lines.append(f"- 近20日区间: {latest_bar['low_20']:.2f} - {latest_bar['high_20']:.2f}")
        if latest_bar.get("high_60") is not None and latest_bar.get("low_60") is not None:
            lines.append(f"- 近60日区间: {latest_bar['low_60']:.2f} - {latest_bar['high_60']:.2f}")
    if basic_summary:
        lines.append(
            f"- 换手/量比: {basic_summary['turnover_rate']:.2f}% / {basic_summary['volume_ratio']:.2f}"
        )
        lines.append(
            f"- 估值: PE(TTM) {basic_summary['pe_ttm']:.2f} | PB {basic_summary['pb']:.2f} | "
            f"流通市值 {basic_summary['circ_mv_yi']:.2f}亿"
        )
    if flow_summary:
        lines.append(
            f"- 资金流: 当日主力净额 {flow_summary['latest_main_net_yi']:+.2f}亿 | "
            f"5日累计 {flow_summary['main_net_5d_total_yi']:+.2f}亿"
        )
        lines.append(
            f"- 大单分层: 超大单 {flow_summary['latest_elg_net_yi']:+.2f}亿 | "
            f"大单 {flow_summary['latest_lg_net_yi']:+.2f}亿"
        )
    if fina_summary:
        lines.append(
            f"- 财务快照[{fina_summary.get('end_date', '')}]: "
            f"ROE {fmt_num(fina_summary.get('roe'))} | "
            f"毛利率 {fmt_num(fina_summary.get('grossprofit_margin'))} | "
            f"单季营收同比 {fmt_num(fina_summary.get('q_gr_yoy'))} | "
            f"单季净利同比 {fmt_num(fina_summary.get('q_netprofit_yoy'))}"
        )
    return "\n".join(lines)


def render_recent_bars(df: pd.DataFrame, title: str, count: int = 10) -> str:
    lines = [f"## {title}"]
    if df.empty:
        lines.append("- 无数据")
        return "\n".join(lines)
    work = df.sort_values("trade_date", ascending=False).head(count)
    lines.append("| 日期 | 开 | 高 | 低 | 收 | 涨跌幅 | 成交量(手) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for _, row in work.iterrows():
        lines.append(
            f"| {row['trade_date']} | {float(row['open']):.2f} | {float(row['high']):.2f} | "
            f"{float(row['low']):.2f} | {float(row['close']):.2f} | {float(row.get('pct_chg', 0) or 0):+.2f}% | "
            f"{float(row.get('vol', 0) or 0):.0f} |"
        )
    return "\n".join(lines)


def render_kpl_section(kpl_bundle: Dict[str, Any]) -> str:
    lines = ["## KPL 盘中确认层"]
    snap = kpl_bundle.get("snapshot", {})
    if snap.get("ok", True) is False and snap.get("reason"):
        lines.append("- KPL 快照不可用，降级为纯日线/新闻投喂")
        return "\n".join(lines)

    real = snap.get("real", {})
    weituo = snap.get("weituo", {})
    if real:
        lines.append(
            f"- 快照: 最新价 {fmt_num(real.get('last_px'))} | 涨跌 {fmt_num(real.get('px_change_rate'))}% | "
            f"换手 {fmt_num(real.get('turnover_ratio'))}% | 量比 {fmt_num(real.get('vol_ratio'))}"
        )
        lines.append(
            f"- 盘口: 主动流入 {fmt_num(real.get('amount_in'))} | 主动流出 {fmt_num(real.get('amount_out'))} | "
            f"振幅 {fmt_num(real.get('amplitude'))}%"
        )
    if weituo:
        b1 = weituo.get("b1") or [0, 0]
        s1 = weituo.get("s1") or [0, 0]
        lines.append(
            f"- 委托: 买一 {fmt_num(b1[0])}/{fmt_num(b1[1])} | 卖一 {fmt_num(s1[0])}/{fmt_num(s1[1])} | "
            f"总买量 {fmt_num(weituo.get('totalb'))} | 总卖量 {fmt_num(weituo.get('totals'))}"
        )
    reason = snap.get("ZTReason") or snap.get("FXReason")
    if reason:
        lines.append(f"- 题材/异动解释: {str(reason).replace(chr(13), ' ').replace(chr(10), ' ')}")
    return "\n".join(lines)


def render_news_section(news_bundle: Dict[str, Any], code: str) -> str:
    lines = ["## 新闻与公告摘要"]
    if not news_bundle.get("ok"):
        lines.append("- 新闻接口不可用")
        return "\n".join(lines)
    data = news_bundle.get("data", {})
    items = data.get(code, []) if isinstance(data, dict) else []
    if not items:
        lines.append("- 近期未取到新闻")
        return "\n".join(lines)
    for idx, item in enumerate(items[:8], 1):
        title = str(item.get("title", "") or "").strip()
        content = str(item.get("content", "") or "").strip().replace("\n", " ")
        pub_time = str(item.get("publish_time", "") or item.get("time", "") or "")
        lines.append(f"{idx}. {title}")
        if pub_time:
            lines.append(f"   - 时间: {pub_time}")
        if content:
            lines.append(f"   - 摘要: {content[:180]}")
    return "\n".join(lines)


def render_gemini_instructions() -> str:
    return """## 给 Gemini 的任务指令
- 先做外围环境评估，再做个股结构判断。
- 先区分事实与推断，不要把消息解释直接当成主力意图事实。
- 重点给出：当前结构判断、阶段置信度、次日 A/B/C 剧本、反证条件、持仓应对。
- 如果 KPL 盘中确认层与日线结构冲突，优先指出冲突，不要强行统一叙事。
- 如果当前最优策略是等待确认、减仓或退出，请直接明确表达。
"""


def fmt_num(value: Any) -> str:
    try:
        if value is None:
            return "N/A"
        return f"{float(value):.2f}"
    except Exception:
        return str(value)


def build_markdown(meta: Dict[str, Any], holding: Holding, index_summary: Dict[str, Dict[str, Any]],
                   latest_bar: Dict[str, Any], basic_summary: Dict[str, Any], flow_summary: Dict[str, Any],
                   fina_summary: Dict[str, Any], daily_df: pd.DataFrame, weekly_df: pd.DataFrame,
                   kpl_bundle: Dict[str, Any], news_bundle: Dict[str, Any]) -> str:
    parts = [
        f"# Gemini 投喂包｜{meta['name']} ({meta['ts_code']})",
        "",
        f"- 生成时间: {now_str()}",
        f"- 数据日期: {latest_bar.get('trade_date', today_str())}",
        f"- 行业: {meta.get('industry') or '未知'}",
        "",
        render_holdings_section(holding),
        "",
        render_market_context(index_summary, kpl_bundle),
        "",
        render_stock_facts(meta, latest_bar, basic_summary, flow_summary, fina_summary),
        "",
        render_recent_bars(daily_df, "最近10个交易日日线", count=10),
        "",
        render_recent_bars(weekly_df, "最近10根周线", count=10),
        "",
        render_kpl_section(kpl_bundle),
        "",
        render_news_section(news_bundle, code6(meta["ts_code"])),
        "",
        render_gemini_instructions(),
        "",
        "## 备注",
        "- 本文档用于喂给 Gemini/其他模型生成次日作战分析。",
        "- 如果分钟级截图需要一起投喂，建议补充周线、日线、60m、30m、15m 五张图。",
        "- 若 KPL/新闻接口当日失败，文档仍可作为纯日线结构分析输入。",
        "",
    ]
    return "\n".join(parts)


def build_output_paths(ts_code: str) -> Dict[str, str]:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    stem = f"{code6(ts_code)}_gemini_feed_{today_str()}"
    return {
        "md": os.path.join(OUTPUT_DIR, f"{stem}.md"),
        "json": os.path.join(OUTPUT_DIR, f"{stem}.json"),
    }


def open_generated_file(path: str) -> None:
    try:
        subprocess.run(["open", path], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        log_error("自动打开文件失败", exc=exc, module=MODULE)


def main():
    parser = argparse.ArgumentParser(description="生成单只股票的 Gemini 投喂包")
    parser.add_argument("--code", required=True, help="股票代码，如 300265 或 300265.SZ")
    parser.add_argument("--entry-price", type=float, default=None, help="持仓成本价")
    parser.add_argument("--shares", type=int, default=None, help="持仓股数")
    parser.add_argument("--note", default="", help="附加备注")
    args = parser.parse_args()

    ts_code = normalize_ts_code(args.code)
    stock_map = load_name_map()
    stock_meta = stock_map.get(ts_code, {})
    meta = {
        "ts_code": ts_code,
        "name": stock_meta.get("name") or code6(ts_code),
        "industry": stock_meta.get("industry") or "",
    }
    holding = Holding(
        entry_price=args.entry_price,
        shares=args.shares,
        note=args.note.strip(),
    )

    pro = make_pro()
    frames = fetch_price_frames(pro, ts_code)
    daily_df = compute_mas(frames["daily_500"])
    weekly_df = frames["weekly_160"]
    index_frames = fetch_index_context(pro)

    latest_bar = summarize_latest_bar(daily_df)
    basic_summary = summarize_daily_basic(frames["daily_basic_20"])
    flow_summary = summarize_moneyflow(frames["moneyflow_20"])
    fina_summary = summarize_financials(frames["fina_1"])
    index_summary = {
        "sh": summarize_index(index_frames["sh"], "上证指数"),
        "hs300": summarize_index(index_frames["hs300"], "沪深300"),
        "cyb": summarize_index(index_frames["cyb"], "创业板指"),
    }

    kpl_bundle = get_kpl_bundle(code6(ts_code))
    news_bundle = get_news_bundle(code6(ts_code), limit=8)

    markdown = build_markdown(
        meta,
        holding,
        index_summary,
        latest_bar,
        basic_summary,
        flow_summary,
        fina_summary,
        daily_df,
        weekly_df,
        kpl_bundle,
        news_bundle,
    )

    payload = {
        "meta": {
            **meta,
            "generated_at": now_str(),
        },
        "holding": {
            "entry_price": holding.entry_price,
            "shares": holding.shares,
            "note": holding.note,
        },
        "market_context": index_summary,
        "latest_bar": latest_bar,
        "basic_summary": basic_summary,
        "flow_summary": flow_summary,
        "fina_summary": fina_summary,
        "kpl_bundle": kpl_bundle,
        "news_bundle": news_bundle,
    }

    paths = build_output_paths(ts_code)
    safe_json_save(paths["json"], payload, atomic=True)
    with open(paths["md"] + ".tmp", "w", encoding="utf-8") as fh:
        fh.write(markdown)
    os.replace(paths["md"] + ".tmp", paths["md"])

    log(f"投喂包已生成: {paths['md']}", module=MODULE)
    open_generated_file(paths["md"])
    print(paths["md"])


if __name__ == "__main__":
    main()
