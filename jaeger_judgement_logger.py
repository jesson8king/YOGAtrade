#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 jaeger_judgement_logger.py — AI 判断回测闭环模块 (V24)
============================================================
职责：
  1. 记录每次 AI 操盘判断的完整上下文到 JSONL 文件
  2. 供 jaeger_judgement_backtest.py 在盘后自动回填验证结果
  3. 积累胜率数据，量化 AI 判断的真实价值

记录格式（每行一条 JSON）：
  {
    "id": "uuid",
    "ts_code": "300265.SZ",
    "name": "通光线缆",
    "time": "10:35:22",
    "date": "20260424",
    "source": "Sentry|Sentinel",
    "price_at_judge": 18.05,
    "pct_chg": -2.3,
    "alert_type": "瀑布杀",
    "alert_detail": "3分钟净流出2100万...",
    "ai_verdict": "继续持仓...",
    "context": {
      "cost": 18.30,
      "stop_loss": 17.40,
      "target": 21.60,
      "regime_type": "BULL_WEAK",
      "regime_score": 65,
      "main_net": -800,
      "main_pct": -3.2
    },
    "backtest": null  ← 盘后回填
  }

使用方式：
  from jaeger_judgement_logger import log_judgement

  log_judgement(
      source="Sentry",
      ts_code="300265.SZ",
      name="通光线缆",
      price=18.05,
      pct_chg=-2.3,
      alert_type="瀑布杀",
      alert_detail="3分钟净流出2100万",
      ai_verdict="继续持仓，缩量洗盘...",
      context={...}
  )
============================================================
"""

import json
import uuid
import datetime
import logging
from pathlib import Path

logger = logging.getLogger("yoga.judgement_logger")

# 判断日志存储路径
TRACK_DIR = Path(__file__).parent / "track"
LOG_DIR = TRACK_DIR / "judgements"


def _ensure_dir():
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def _log_path(date_str: str = None) -> Path:
    if not date_str:
        date_str = datetime.datetime.now().strftime("%Y%m%d")
    return LOG_DIR / f"judgement_log_{date_str}.jsonl"


def log_judgement(
    source: str,
    ts_code: str,
    name: str,
    price: float,
    pct_chg: float,
    alert_type: str,
    alert_detail: str,
    ai_verdict: str,
    context: dict = None,
) -> str:
    """
    记录一条 AI 判断。

    Args:
        source:       触发来源 ("Sentry" | "Sentinel")
        ts_code:      股票代码 (如 "300265.SZ")
        name:         股票名称
        price:        判断时价格
        pct_chg:      判断时涨跌幅
        alert_type:   异动类型 (如 "瀑布杀", "急涨", "资金异动")
        alert_detail: 异动详情
        ai_verdict:   AI 给出的判断文本
        context:      附加上下文 (成本/止损/大盘环境等)

    Returns:
        记录 ID (UUID)
    """
    _ensure_dir()

    record_id = str(uuid.uuid4())[:8]
    now = datetime.datetime.now()

    record = {
        "id": record_id,
        "ts_code": ts_code,
        "name": name,
        "date": now.strftime("%Y%m%d"),
        "time": now.strftime("%H:%M:%S"),
        "source": source,
        "price_at_judge": round(price, 2),
        "pct_chg": round(pct_chg, 2),
        "alert_type": alert_type,
        "alert_detail": alert_detail[:200],  # 截断过长内容
        "ai_verdict": ai_verdict[:300],      # 截断过长内容
        "context": context or {},
        "backtest": None,  # 盘后回填
    }

    log_file = _log_path()
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        logger.info(f"📊 判断已记录 [{record_id}] {name} {alert_type} → {ai_verdict[:30]}...")
    except Exception as e:
        logger.error(f"判断记录写入失败: {e}")

    return record_id


def read_judgements(date_str: str = None) -> list:
    """读取指定日期的所有判断记录。"""
    log_file = _log_path(date_str)
    if not log_file.exists():
        return []

    records = []
    with open(log_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return records


def update_backtest(date_str: str, record_id: str, backtest_data: dict) -> bool:
    """
    回填指定记录的回测结果。

    Args:
        date_str:      日期 (如 "20260424")
        record_id:     记录 ID
        backtest_data: 回测数据 {
            "price_t0_close": 17.90,
            "price_t1_close": 18.30,
            "max_drawdown_pct": -1.2,
            "max_gain_pct": 2.8,
            "verdict_correct": True,
            "score": 0.85
        }

    Returns:
        是否更新成功
    """
    log_file = _log_path(date_str)
    if not log_file.exists():
        return False

    records = read_judgements(date_str)
    updated = False
    for r in records:
        if r["id"] == record_id:
            r["backtest"] = backtest_data
            updated = True
            break

    if updated:
        with open(log_file, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        logger.info(f"📊 回测已回填 [{record_id}] correct={backtest_data.get('verdict_correct')}")

    return updated


def get_stats(date_str: str = None) -> dict:
    """
    获取指定日期的判断统计。

    Returns:
        {
            "total": 12,
            "backtested": 8,
            "correct": 6,
            "win_rate": 0.75,
            "by_source": {"Sentry": {...}, "Sentinel": {...}},
            "by_alert_type": {"瀑布杀": {...}, ...}
        }
    """
    records = read_judgements(date_str)
    if not records:
        return {"total": 0}

    backtested = [r for r in records if r.get("backtest")]
    correct = [r for r in backtested if r["backtest"].get("verdict_correct")]

    # 按来源分组
    by_source = {}
    for r in backtested:
        src = r["source"]
        if src not in by_source:
            by_source[src] = {"total": 0, "correct": 0}
        by_source[src]["total"] += 1
        if r["backtest"].get("verdict_correct"):
            by_source[src]["correct"] += 1

    # 按异动类型分组
    by_alert = {}
    for r in backtested:
        at = r["alert_type"]
        if at not in by_alert:
            by_alert[at] = {"total": 0, "correct": 0}
        by_alert[at]["total"] += 1
        if r["backtest"].get("verdict_correct"):
            by_alert[at]["correct"] += 1

    return {
        "total": len(records),
        "backtested": len(backtested),
        "correct": len(correct),
        "win_rate": round(len(correct) / len(backtested), 3) if backtested else 0,
        "by_source": by_source,
        "by_alert_type": by_alert,
    }


if __name__ == "__main__":
    # 测试
    rid = log_judgement(
        source="Sentry",
        ts_code="300265.SZ",
        name="通光线缆",
        price=18.05,
        pct_chg=-2.3,
        alert_type="瀑布杀",
        alert_detail="3分钟净流出2100万",
        ai_verdict="✅继续持仓，缩量回踩洗盘，支撑有效",
        context={"cost": 18.30, "stop_loss": 17.40, "regime_score": 65},
    )
    print(f"记录 ID: {rid}")

    records = read_judgements()
    print(f"今日判断数: {len(records)}")

    stats = get_stats()
    print(f"统计: {json.dumps(stats, ensure_ascii=False, indent=2)}")
