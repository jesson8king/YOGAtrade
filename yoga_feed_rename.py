#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
安全重命名 /Users/guard-pig/Documents/投喂文件 下的投喂文件。

默认仅预览，不改名。
使用 --apply 才执行真实重命名。
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
from typing import Optional

FEED_SOURCE_DIR = "/Users/guard-pig/Documents/投喂文件"


def read_head(path: str, limit: int = 1600) -> str:
    if not path.endswith((".md", ".txt")):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except Exception:
        return ""


def classify(fname: str, content: str) -> str:
    if "高胜率" in fname:
        return "highwin"
    if "主题热度" in fname:
        return "theme_report"
    if re.search(r"\d{6}", fname) or re.search(r"\d{6}", content[:500]):
        return "tactics"
    return "report"


def extract_code(fname: str, content: str) -> str:
    for text in (fname, content[:500]):
        m = re.search(r"(\d{6})", text)
        if m:
            return m.group(1)
    return ""


def extract_name_from_report(content: str) -> str:
    m = re.search(r"【个股夜间作战报告】\s*([^\(]+)\(", content)
    if not m:
        m = re.search(r"#\s*.*?([一-龥A-Za-z0-9]+)\s*\(\d{6}", content)
    if not m:
        return ""
    name = m.group(1).strip()
    name = re.sub(r"[\\/:*?\"<>|]", "_", name)
    return name


def detect_source(fname: str, content: str) -> str:
    lower = fname.lower()
    if "gemini" in lower or "gemini" in content.lower():
        return "Gemini"
    if "claude" in lower or "claude" in content.lower():
        return "Claude"
    if "gpt" in lower or "chatgpt" in lower:
        return "GPT"
    if "deepseek" in lower:
        return "DeepSeek"
    if "qwen" in lower:
        return "Qwen"
    if "个股夜间作战报告" in content:
        return "AI"
    return "Unknown"


def clean_piece(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[\\/:*?\"<>|]", "_", text)
    return text


def fallback_date_from_mtime(path: str) -> str:
    try:
        ts = os.path.getmtime(path)
        return dt.datetime.fromtimestamp(ts).strftime("%Y%m%d")
    except Exception:
        return ""


def build_target_name(path: str, fname: str, content: str, forced_date: Optional[str]) -> Optional[str]:
    category = classify(fname, content)
    ext = os.path.splitext(fname)[1] or ".md"

    if category == "theme_report":
        date_str = forced_date or extract_date(fname, content) or fallback_date_from_mtime(path)
        if not date_str:
            return None
        return f"主题热度_{date_str}{ext}"

    if category == "highwin":
        date_str = forced_date or extract_date(fname, content) or fallback_date_from_mtime(path)
        if not date_str:
            return None
        return f"主题热度_高胜率个股_{date_str}{ext}"

    if category == "tactics":
        code = extract_code(fname, content)
        if not code:
            return None
        source = detect_source(fname, content)
        date_str = forced_date or extract_date(fname, content) or fallback_date_from_mtime(path)
        if not date_str:
            return None
        report_type = "夜间作战报告" if "个股夜间作战报告" in content else "持仓战术"
        source = clean_piece(source)
        report_type = clean_piece(report_type)
        return f"{code}_{source}_{report_type}_{date_str}{ext}"

    return None


def extract_date(fname: str, content: str) -> str:
    for text in (fname, content[:800]):
        m = re.search(r"(20\d{6})", text)
        if m:
            return m.group(1)
        m = re.search(r"(20\d{2})[-/](\d{2})[-/](\d{2})", text)
        if m:
            return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    return ""


def unique_target(directory: str, target_name: str) -> str:
    if not os.path.exists(os.path.join(directory, target_name)):
        return target_name
    stem, ext = os.path.splitext(target_name)
    idx = 2
    while True:
        candidate = f"{stem}_{idx}{ext}"
        if not os.path.exists(os.path.join(directory, candidate)):
            return candidate
        idx += 1


def rename_files(apply_changes: bool, forced_date: Optional[str]) -> int:
    if not os.path.isdir(FEED_SOURCE_DIR):
        print(f"目录不存在: {FEED_SOURCE_DIR}")
        return 1

    files = sorted(os.listdir(FEED_SOURCE_DIR))
    actions = []
    for fname in files:
        if fname.startswith("."):
            continue
        path = os.path.join(FEED_SOURCE_DIR, fname)
        if not os.path.isfile(path):
            continue
        content = read_head(path)
        target_name = build_target_name(path, fname, content, forced_date)
        if not target_name or target_name == fname:
            continue
        target_name = unique_target(FEED_SOURCE_DIR, target_name)
        actions.append((fname, target_name))

    if not actions:
        print("没有需要重命名的文件。")
        return 0

    print("Feed Rename Preview")
    print(f"目录: {FEED_SOURCE_DIR}")
    print()
    for src, dst in actions:
        print(f"- {src}")
        print(f"  -> {dst}")

    if not apply_changes:
        print()
        print("当前为预览模式。加 --apply 才会真正重命名。")
        return 0

    renamed = 0
    for src, dst in actions:
        src_path = os.path.join(FEED_SOURCE_DIR, src)
        dst_path = os.path.join(FEED_SOURCE_DIR, dst)
        try:
            os.rename(src_path, dst_path)
            renamed += 1
        except Exception as exc:
            print(f"重命名失败: {src} -> {dst}: {exc}")

    print()
    print(f"完成: 成功重命名 {renamed}/{len(actions)} 个文件。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="自动重命名投喂文件")
    parser.add_argument("--apply", action="store_true", help="执行真实重命名")
    parser.add_argument("--date", help="强制使用指定日期，格式 YYYYMMDD")
    args = parser.parse_args()

    forced_date = args.date.strip() if args.date else None
    if forced_date and not re.fullmatch(r"20\d{6}", forced_date):
        raise ValueError("--date 格式必须为 YYYYMMDD")
    return rename_files(args.apply, forced_date)


if __name__ == "__main__":
    raise SystemExit(main())
