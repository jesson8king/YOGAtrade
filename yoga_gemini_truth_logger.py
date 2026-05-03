#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧾 yoga_gemini_truth_logger.py — Gemini Nightly 真值回填记录器
============================================================

用途：
  1. 从 Gemini 持仓报告中提取关键字段
  2. 在 track/ 下生成回填 Markdown 与 JSON
  3. 让人工只补“次日执行事实 / 实际动作 / 结果评估”

输出：
  track/gemini_truth/{trade_date}_{code}_truth.md
  track/gemini_truth/{trade_date}_{code}_truth.json
  track/gemini_truth/gemini_truth_index.jsonl

示例：
  python3 yoga_gemini_truth_logger.py init \
    --report /Users/guard-pig/Downloads/300265.md \
    --trade-date 2026-05-06 \
    --holding-status 持有 \
    --entry-price 18.10 \
    --shares 2000
============================================================
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
from typing import Any, Dict, Optional

BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
sys.path.insert(0, BASE_PATH)

try:
    import tushare as ts
    from jaeger_core import safe_json_save, log, log_error
except ImportError:  # pragma: no cover
    def log(msg: str, module: str = "GeminiTruth", **kwargs):
        now = dt.datetime.now().strftime("%H:%M:%S")
        print(f"[{now}][{module}] {msg}", flush=True)

    def log_error(msg: str, exc: Exception = None, module: str = "GeminiTruth", **kwargs):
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


MODULE = "GeminiTruth"
TRACK_DIR = os.path.join(BASE_PATH, "track", "gemini_truth")
INDEX_PATH = os.path.join(TRACK_DIR, "gemini_truth_index.jsonl")
TEMPLATE_PATH = "/Users/guard-pig/Documents/YOGA_SYSTEM/Gemini_Nightly_真值回填模板.md"
POSITIONS_PATH = os.path.join(BASE_PATH, "track", "positions.json")


def ensure_dirs() -> None:
    os.makedirs(TRACK_DIR, exist_ok=True)


def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def write_text(path: str, content: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, path)


def normalize_ts_code(raw: str) -> str:
    raw = str(raw or "").strip().upper()
    if "." in raw:
        return raw
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 6:
        return raw
    suffix = ".SH" if digits.startswith(("5", "6", "9")) else ".SZ"
    return digits + suffix


def make_pro():
    try:
        from jaeger_core import get_config
    except ImportError:  # pragma: no cover
        def get_config(key: str, default=None):
            return default
    token = get_config("tushare_token", "")
    if not token:
        raise RuntimeError("tushare_token 未配置")
    ts.set_token(token)
    return ts.pro_api(token)


def safe_ts_call(fn, label: str, **kwargs):
    try:
        df = fn(**kwargs)
        return df
    except Exception as exc:
        log_error(f"{label} 拉取失败", exc=exc, module=MODULE)
        return None


def open_paths(paths: list[str]) -> None:
    for path in paths:
        try:
            subprocess.run(["open", path], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            log_error(f"打开文件失败 {path}", exc=exc, module=MODULE)


def find_first(pattern: str, text: str, flags: int = 0) -> str:
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else ""


def extract_labeled_value(text: str, labels: list[str]) -> str:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        normalized = re.sub(r"^[\-\*\d\.\s]+", "", line)
        normalized = normalized.replace("**", "").replace("`", "")
        for label in labels:
            if normalized.startswith(label + "：") or normalized.startswith(label + ":"):
                return normalized.split("：", 1)[1].strip() if "：" in normalized else normalized.split(":", 1)[1].strip()
    return ""


def infer_code_and_name(report_path: str, text: str) -> Dict[str, str]:
    header = find_first(r"#\s*【个股夜间作战报告】\s*([^\(]+)\(([^)]+)\)", text)
    if header:
        pass
    m = re.search(r"#\s*【个股夜间作战报告】\s*([^\(]+)\(([^)]+)\)", text)
    if m:
        name = m.group(1).strip()
        ts_code = normalize_ts_code(m.group(2).strip())
        return {"name": name, "ts_code": ts_code}
    fname = os.path.basename(report_path)
    code_m = re.search(r"(\d{6})", fname)
    ts_code = normalize_ts_code(code_m.group(1)) if code_m else ""
    return {"name": ts_code.split(".")[0] if ts_code else fname, "ts_code": ts_code}


def parse_report(text: str, report_path: str) -> Dict[str, Any]:
    info = infer_code_and_name(report_path, text)
    report_date = extract_labeled_value(text, ["数据日期", "报告日期"])
    if not report_date:
        report_date = extract_labeled_value(text, ["生成时间", "分析日期"])
        report_date = report_date[:10] if report_date else ""

    return {
        **info,
        "report_path": report_path,
        "report_date": report_date,
        "main_judgement": extract_labeled_value(text, ["当前主判断", "主判断"]),
        "backup_judgement": extract_labeled_value(text, ["备选判断"]),
        "phase": extract_labeled_value(text, ["当前阶段"]),
        "action_direction": extract_labeled_value(text, ["最佳操作方向", "操作方向"]),
        "core_level": extract_labeled_value(text, ["核心信号", "核心观察位", "关键观察价位"]),
        "defense_level": extract_labeled_value(text, ["防守位", "关键防守价位", "防守红线", "建议防守区间"]),
        "confirm_signal": extract_labeled_value(text, ["关键确认信号", "弱转强确认"]),
        "summary": extract_labeled_value(text, ["今晚结论一句话", "执行重点", "报告摘要"]),
    }


def extract_first_price(text: str) -> Optional[float]:
    if not text:
        return None
    m = re.search(r"(\d{1,3}\.\d{1,2})", text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def build_md(entry: Dict[str, Any], holding_status: str, entry_price: Optional[float], shares: Optional[int]) -> str:
    return f"""# Gemini Nightly 真值回填｜{entry['name']} ({entry['ts_code']})

## 基础信息

- 报告日期：`{entry.get('report_date') or '待补'}`
- 交易日期：`{entry.get('trade_date') or '待补'}`
- 股票：`{entry['name']} ({entry['ts_code']})`
- 报告文件：`{entry['report_path']}`
- 持仓状态：`{holding_status}`
- 持仓成本：`{entry_price if entry_price is not None else ''}`
- 持仓股数：`{shares if shares is not None else ''}`

---

## 报告原判断

- 主判断：`{entry.get('main_judgement', '')}`
- 备选判断：`{entry.get('backup_judgement', '')}`
- 当前阶段：`{entry.get('phase', '')}`
- 操作方向：`{entry.get('action_direction', '')}`
- 核心观察位：`{entry.get('core_level', '')}`
- 防守位：`{entry.get('defense_level', '')}`
- 关键确认信号：`{entry.get('confirm_signal', '')}`
- 报告摘要（一句话）：`{entry.get('summary', '')}`

---

## 次日执行事实

- 开盘价：``
- 最高价：``
- 最低价：``
- 收盘价：``
- 日内最大涨跌幅：``
- 是否触发防守位：`是 / 否`
- 是否触发确认信号：`是 / 否`
- 是否触发减仓条件：`是 / 否`
- 是否触发清仓条件：`是 / 否`
- 板块/指数是否配合：`是 / 否 / 一般`

---

## 实际执行

- 我实际动作：`持有 / 减仓 / 清仓 / 未动作`
- 执行时间：``
- 执行价格：``
- 是否严格按报告执行：`是 / 否 / 部分`
- 未按计划的原因：``

---

## 结果评估

- 次日结果标签：`有效 / 部分有效 / 无效`
- 结构判断是否正确：`是 / 否 / 部分`
- 风险提示是否正确：`是 / 否 / 部分`
- 执行建议是否有帮助：`是 / 否 / 部分`
- 若按报告执行，是否优于主观处理：`是 / 否 / 不确定`

---

## 偏差归因

- 错误类型：`无 / 过度偏空 / 过度偏多 / 术语过激 / 触发条件过弱 / 动作过机械 / 其他`
- 具体问题：``
- WRONG_REJECT：`是 / 否`
- MISSED_OPPORTUNITY：`是 / 否`
- FALSE_RISK_ALERT：`是 / 否`
- VALID_RISK_ALERT：`是 / 否`

---

## 三句话复盘

1. `这份报告最有价值的地方是：`
2. `这份报告最误导我的地方是：`
3. `下次同类结构最该调整的是：`
"""


def build_json(entry: Dict[str, Any], holding_status: str, entry_price: Optional[float], shares: Optional[int]) -> Dict[str, Any]:
    defense_level_num = extract_first_price(entry.get("defense_level", ""))
    confirm_level_num = extract_first_price(entry.get("confirm_signal", ""))
    return {
        "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "report_date": entry.get("report_date"),
        "trade_date": entry.get("trade_date"),
        "ts_code": entry.get("ts_code"),
        "name": entry.get("name"),
        "report_path": entry.get("report_path"),
        "holding": {
            "status": holding_status,
            "entry_price": entry_price,
            "shares": shares,
        },
        "report_view": {
            "main_judgement": entry.get("main_judgement"),
            "backup_judgement": entry.get("backup_judgement"),
            "phase": entry.get("phase"),
            "action_direction": entry.get("action_direction"),
            "core_level": entry.get("core_level"),
            "defense_level": entry.get("defense_level"),
            "defense_level_num": defense_level_num,
            "confirm_signal": entry.get("confirm_signal"),
            "confirm_level_num": confirm_level_num,
            "summary": entry.get("summary"),
        },
        "execution_facts": {
            "open": None,
            "high": None,
            "low": None,
            "close": None,
            "max_intraday_move_pct": None,
            "defense_triggered": None,
            "confirm_triggered": None,
            "reduce_triggered": None,
            "exit_triggered": None,
            "market_aligned": None,
        },
        "actual_execution": {
            "action": None,
            "time": None,
            "price": None,
            "followed_report": None,
            "reason_if_not": "",
        },
        "evaluation": {
            "result_label": None,
            "structure_correct": None,
            "risk_prompt_correct": None,
            "execution_helpful": None,
            "better_than_subjective": None,
        },
        "bias_tags": {
            "error_type": None,
            "problem_detail": "",
            "wrong_reject": False,
            "missed_opportunity": False,
            "false_risk_alert": False,
            "valid_risk_alert": False,
        },
        "review_notes": {
            "best_part": "",
            "most_misleading": "",
            "next_adjustment": "",
        },
    }


def append_index(row: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(INDEX_PATH), exist_ok=True)
    with open(INDEX_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_positions_map() -> Dict[str, Dict[str, Any]]:
    if not os.path.exists(POSITIONS_PATH):
        return {}
    try:
        data = json.load(open(POSITIONS_PATH, "r", encoding="utf-8"))
    except Exception as exc:
        log_error("positions.json 读取失败", exc=exc, module=MODULE)
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    if isinstance(data, dict):
        positions = data.get("positions", [])
    elif isinstance(data, list):
        positions = data
    else:
        positions = []
    for row in positions:
        if not isinstance(row, dict):
            continue
        ts_code = normalize_ts_code(str(row.get("ts_code", "")))
        if not ts_code:
            continue
        out[ts_code] = row
    return out


def init_truth_record(report_path: str, trade_date: str, holding_status: str,
                      entry_price: Optional[float], shares: Optional[int]) -> str:
    ensure_dirs()
    report_path = os.path.abspath(report_path)
    text = read_text(report_path)
    parsed = parse_report(text, report_path)
    parsed["trade_date"] = trade_date

    trade_compact = trade_date.replace("-", "")
    code6 = parsed["ts_code"].split(".")[0]
    stem = f"{trade_compact}_{code6}_truth"
    md_path = os.path.join(TRACK_DIR, stem + ".md")
    json_path = os.path.join(TRACK_DIR, stem + ".json")

    md = build_md(parsed, holding_status, entry_price, shares)
    payload = build_json(parsed, holding_status, entry_price, shares)

    write_text(md_path, md)
    safe_json_save(json_path, payload, atomic=True)
    append_index({
        "created_at": payload["created_at"],
        "trade_date": payload["trade_date"],
        "ts_code": payload["ts_code"],
        "name": payload["name"],
        "report_path": payload["report_path"],
        "truth_md": md_path,
        "truth_json": json_path,
    })
    return md_path


def find_report_files(reports_dir: str) -> list[str]:
    paths = []
    for path in sorted(glob.glob(os.path.join(reports_dir, "*.md"))):
        try:
            text = read_text(path)
        except Exception:
            continue
        if "【个股夜间作战报告】" in text:
            paths.append(path)
    return paths


def load_truth_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def format_bool_zh(value: Any) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否"
    return ""


def update_md_from_json(md_path: str, payload: Dict[str, Any]) -> None:
    facts = payload.get("execution_facts", {})
    actual = payload.get("actual_execution", {})
    evals = payload.get("evaluation", {})
    bias = payload.get("bias_tags", {})
    notes = payload.get("review_notes", {})

    def rep(pattern: str, replacement: str, text: str) -> str:
        return re.sub(pattern, replacement, text, flags=re.MULTILINE)

    text = read_text(md_path)
    replacements = {
        r"(- 开盘价：`)`?([^`\n]*)`?": f"- 开盘价：`{facts.get('open') if facts.get('open') is not None else ''}`",
        r"(- 最高价：`)`?([^`\n]*)`?": f"- 最高价：`{facts.get('high') if facts.get('high') is not None else ''}`",
        r"(- 最低价：`)`?([^`\n]*)`?": f"- 最低价：`{facts.get('low') if facts.get('low') is not None else ''}`",
        r"(- 收盘价：`)`?([^`\n]*)`?": f"- 收盘价：`{facts.get('close') if facts.get('close') is not None else ''}`",
        r"(- 日内最大涨跌幅：`)`?([^`\n]*)`?": f"- 日内最大涨跌幅：`{facts.get('max_intraday_move_pct') if facts.get('max_intraday_move_pct') is not None else ''}`",
        r"(- 是否触发防守位：`)`?([^`\n]*)`?": f"- 是否触发防守位：`{format_bool_zh(facts.get('defense_triggered'))}`",
        r"(- 是否触发确认信号：`)`?([^`\n]*)`?": f"- 是否触发确认信号：`{format_bool_zh(facts.get('confirm_triggered'))}`",
        r"(- 是否触发减仓条件：`)`?([^`\n]*)`?": f"- 是否触发减仓条件：`{format_bool_zh(facts.get('reduce_triggered'))}`",
        r"(- 是否触发清仓条件：`)`?([^`\n]*)`?": f"- 是否触发清仓条件：`{format_bool_zh(facts.get('exit_triggered'))}`",
        r"(- 板块/指数是否配合：`)`?([^`\n]*)`?": f"- 板块/指数是否配合：`{facts.get('market_aligned') or ''}`",
        r"(- 我实际动作：`)`?([^`\n]*)`?": f"- 我实际动作：`{actual.get('action') or ''}`",
        r"(- 执行时间：`)`?([^`\n]*)`?": f"- 执行时间：`{actual.get('time') or ''}`",
        r"(- 执行价格：`)`?([^`\n]*)`?": f"- 执行价格：`{actual.get('price') if actual.get('price') is not None else ''}`",
        r"(- 是否严格按报告执行：`)`?([^`\n]*)`?": f"- 是否严格按报告执行：`{actual.get('followed_report') or ''}`",
        r"(- 未按计划的原因：`)`?([^`\n]*)`?": f"- 未按计划的原因：`{actual.get('reason_if_not') or ''}`",
        r"(- 次日结果标签：`)`?([^`\n]*)`?": f"- 次日结果标签：`{evals.get('result_label') or ''}`",
        r"(- 结构判断是否正确：`)`?([^`\n]*)`?": f"- 结构判断是否正确：`{evals.get('structure_correct') or ''}`",
        r"(- 风险提示是否正确：`)`?([^`\n]*)`?": f"- 风险提示是否正确：`{evals.get('risk_prompt_correct') or ''}`",
        r"(- 执行建议是否有帮助：`)`?([^`\n]*)`?": f"- 执行建议是否有帮助：`{evals.get('execution_helpful') or ''}`",
        r"(- 若按报告执行，是否优于主观处理：`)`?([^`\n]*)`?": f"- 若按报告执行，是否优于主观处理：`{evals.get('better_than_subjective') or ''}`",
        r"(- 错误类型：`)`?([^`\n]*)`?": f"- 错误类型：`{bias.get('error_type') or ''}`",
        r"(- 具体问题：`)`?([^`\n]*)`?": f"- 具体问题：`{bias.get('problem_detail') or ''}`",
        r"(- WRONG_REJECT：`)`?([^`\n]*)`?": f"- WRONG_REJECT：`{format_bool_zh(bias.get('wrong_reject'))}`",
        r"(- MISSED_OPPORTUNITY：`)`?([^`\n]*)`?": f"- MISSED_OPPORTUNITY：`{format_bool_zh(bias.get('missed_opportunity'))}`",
        r"(- FALSE_RISK_ALERT：`)`?([^`\n]*)`?": f"- FALSE_RISK_ALERT：`{format_bool_zh(bias.get('false_risk_alert'))}`",
        r"(- VALID_RISK_ALERT：`)`?([^`\n]*)`?": f"- VALID_RISK_ALERT：`{format_bool_zh(bias.get('valid_risk_alert'))}`",
        r"(1\. `)([^`\n]*)(`)" : f"1. `{notes.get('best_part') or '这份报告最有价值的地方是：'}`",
        r"(2\. `)([^`\n]*)(`)" : f"2. `{notes.get('most_misleading') or '这份报告最误导我的地方是：'}`",
        r"(3\. `)([^`\n]*)(`)" : f"3. `{notes.get('next_adjustment') or '下次同类结构最该调整的是：'}`",
    }
    for pattern, replacement in replacements.items():
        text = rep(pattern, replacement, text)
    write_text(md_path, text)


def fill_execution_facts(payload: Dict[str, Any]) -> Dict[str, Any]:
    pro = make_pro()
    ts_code = payload["ts_code"]
    trade_date = payload["trade_date"].replace("-", "")

    daily = safe_ts_call(
        pro.daily,
        "个股日线",
        ts_code=ts_code,
        trade_date=trade_date,
        fields="ts_code,trade_date,open,high,low,close,pre_close,pct_chg",
    )
    if daily is None or daily.empty:
        raise RuntimeError(f"未取到 {ts_code} {trade_date} 的日线数据")
    row = daily.iloc[0]

    open_px = float(row["open"])
    high_px = float(row["high"])
    low_px = float(row["low"])
    close_px = float(row["close"])
    pre_close = float(row["pre_close"]) if float(row["pre_close"]) else 0.0
    max_move = None
    if pre_close:
        max_move = round(max(abs(high_px - pre_close), abs(low_px - pre_close)) / pre_close * 100, 2)

    defense_level = payload.get("report_view", {}).get("defense_level_num")
    confirm_level = payload.get("report_view", {}).get("confirm_level_num")

    facts = payload["execution_facts"]
    facts["open"] = round(open_px, 2)
    facts["high"] = round(high_px, 2)
    facts["low"] = round(low_px, 2)
    facts["close"] = round(close_px, 2)
    facts["max_intraday_move_pct"] = max_move
    if defense_level is not None:
        facts["defense_triggered"] = low_px <= float(defense_level)
        facts["exit_triggered"] = low_px <= float(defense_level)
    if confirm_level is not None:
        facts["confirm_triggered"] = high_px >= float(confirm_level)
    return payload


def cmd_init(args) -> int:
    md_path = init_truth_record(
        args.report,
        args.trade_date,
        args.holding_status,
        args.entry_price,
        args.shares,
    )
    log(f"真值回填记录已生成: {md_path}", module=MODULE)
    print(md_path)
    return 0


def cmd_enrich(args) -> int:
    ensure_dirs()
    json_path = os.path.abspath(args.json)
    if not os.path.exists(json_path):
        raise FileNotFoundError(json_path)
    md_path = json_path[:-5] + ".md" if json_path.endswith(".json") else args.md
    payload = load_truth_json(json_path)
    payload = fill_execution_facts(payload)
    safe_json_save(json_path, payload, atomic=True)
    if os.path.exists(md_path):
        update_md_from_json(md_path, payload)
    log(f"已自动补齐收盘事实: {json_path}", module=MODULE)
    print(json_path)
    return 0


def cmd_enrich_batch(args) -> int:
    ensure_dirs()
    target_date = args.trade_date
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", target_date):
        raise ValueError("trade-date 格式必须为 YYYY-MM-DD")

    compact = target_date.replace("-", "")
    paths = sorted(glob.glob(os.path.join(TRACK_DIR, f"{compact}_*_truth.json")))
    if not paths:
        log(f"未找到 {target_date} 的 truth 记录", module=MODULE)
        return 0

    ok_count = 0
    fail_count = 0
    for json_path in paths:
        md_path = json_path[:-5] + ".md"
        try:
            payload = load_truth_json(json_path)
            payload = fill_execution_facts(payload)
            safe_json_save(json_path, payload, atomic=True)
            if os.path.exists(md_path):
                update_md_from_json(md_path, payload)
            ok_count += 1
            log(f"已补齐: {os.path.basename(json_path)}", module=MODULE)
        except Exception as exc:
            fail_count += 1
            log_error(f"批量补齐失败 {os.path.basename(json_path)}", exc=exc, module=MODULE)

    summary = f"批量补齐完成: 成功 {ok_count} / 失败 {fail_count}"
    log(summary, module=MODULE)
    print(summary)
    return 0


def cmd_workflow(args) -> int:
    ensure_dirs()
    target_date = args.trade_date
    reports_dir = os.path.abspath(os.path.expanduser(args.reports_dir))
    positions_map = load_positions_map()
    report_files = find_report_files(reports_dir)
    if not report_files:
        log(f"未在 {reports_dir} 找到 Gemini nightly 报告", module=MODULE)
        return 0

    initialized = 0
    opened: list[str] = []
    for report_path in report_files:
        try:
            text = read_text(report_path)
            parsed = parse_report(text, report_path)
            ts_code = parsed.get("ts_code", "")
            code6 = ts_code.split(".")[0] if ts_code else ""
            truth_json = os.path.join(TRACK_DIR, f"{target_date.replace('-', '')}_{code6}_truth.json")
            truth_md = os.path.join(TRACK_DIR, f"{target_date.replace('-', '')}_{code6}_truth.md")
            if not os.path.exists(truth_json):
                pos = positions_map.get(ts_code, {})
                entry_price = pos.get("buy_price") or pos.get("entry_price")
                shares = pos.get("shares") or pos.get("position") or pos.get("qty")
                md_path = init_truth_record(
                    report_path,
                    target_date,
                    "持有" if ts_code in positions_map else "观察",
                    float(entry_price) if entry_price not in (None, "") else None,
                    int(shares) if shares not in (None, "") else None,
                )
                initialized += 1
                opened.append(md_path)
            else:
                opened.append(truth_md)
        except Exception as exc:
            log_error(f"初始化失败 {os.path.basename(report_path)}", exc=exc, module=MODULE)

    compact = target_date.replace("-", "")
    enriched_ok = 0
    enriched_fail = 0
    for json_path in sorted(glob.glob(os.path.join(TRACK_DIR, f"{compact}_*_truth.json"))):
        md_path = json_path[:-5] + ".md"
        try:
            payload = load_truth_json(json_path)
            payload = fill_execution_facts(payload)
            safe_json_save(json_path, payload, atomic=True)
            if os.path.exists(md_path):
                update_md_from_json(md_path, payload)
            enriched_ok += 1
        except Exception as exc:
            enriched_fail += 1
            log_error(f"自动补事实失败 {os.path.basename(json_path)}", exc=exc, module=MODULE)

    unique_open = []
    seen = set()
    for path in opened:
        if path not in seen and os.path.exists(path):
            seen.add(path)
            unique_open.append(path)
    if unique_open:
        open_paths(unique_open)

    summary = (
        f"workflow 完成: 报告 {len(report_files)} 份 | 初始化 {initialized} 份 | "
        f"补事实成功 {enriched_ok} / 失败 {enriched_fail} | 打开 {len(unique_open)} 份"
    )
    log(summary, module=MODULE)
    print(summary)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini nightly 真值回填记录器")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="从报告生成回填记录")
    init.add_argument("--report", required=True, help="Gemini nightly 报告路径")
    init.add_argument("--trade-date", required=True, help="次日交易日期，格式 YYYY-MM-DD")
    init.add_argument("--holding-status", default="持有", help="持仓状态")
    init.add_argument("--entry-price", type=float, default=None, help="持仓成本")
    init.add_argument("--shares", type=int, default=None, help="持仓股数")
    init.set_defaults(func=cmd_init)

    enrich = sub.add_parser("enrich", help="收盘后自动补行情事实")
    enrich.add_argument("--json", required=True, help="truth json 路径")
    enrich.set_defaults(func=cmd_enrich)

    enrich_batch = sub.add_parser("enrich-batch", help="批量补齐某交易日的 truth 事实")
    enrich_batch.add_argument("--trade-date", required=True, help="交易日期，格式 YYYY-MM-DD")
    enrich_batch.set_defaults(func=cmd_enrich_batch)

    workflow = sub.add_parser("workflow", help="批量初始化 + 批量补事实 + 打开待填写文件")
    workflow.add_argument("--trade-date", required=True, help="交易日期，格式 YYYY-MM-DD")
    workflow.add_argument("--reports-dir", default="~/Downloads", help="Gemini 报告目录，默认 ~/Downloads")
    workflow.set_defaults(func=cmd_workflow)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
