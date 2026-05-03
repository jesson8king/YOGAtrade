#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
检查 /Users/guard-pig/Documents/投喂文件 中的文件是否符合当前 feed sync 规则。
"""

from __future__ import annotations

import os
import re

FEED_SOURCE_DIR = "/Users/guard-pig/Documents/投喂文件"


def classify(fname: str, content_head: str) -> str:
    if "高胜率" in fname:
        return "highwin"
    if "主题热度" in fname:
        return "theme_report"
    if re.search(r"\d{6}", fname) or re.search(r"\d{6}", content_head[:500]):
        return "tactics"
    return "report"


def naming_advice(fname: str, category: str) -> str:
    if fname.startswith("."):
        return "忽略隐藏文件"
    if category == "tactics":
        if re.fullmatch(r"\d{6}\.md", fname):
            return "可识别，但命名过短，建议加来源和日期"
        if not re.search(r"\d{8}", fname):
            return "建议补 YYYYMMDD 日期"
        return "命名基本合格"
    if category == "theme_report":
        if fname == "主题热度_.md":
            return "可识别，但建议改为 主题热度_YYYYMMDD.md"
        if not re.search(r"\d{8}", fname):
            return "建议补 YYYYMMDD 日期"
        return "命名基本合格"
    if category == "highwin":
        if not re.search(r"\d{8}", fname):
            return "建议补 YYYYMMDD 日期"
        return "命名基本合格"
    return "普通研报，按需保留"


def main() -> int:
    if not os.path.isdir(FEED_SOURCE_DIR):
        print(f"目录不存在: {FEED_SOURCE_DIR}")
        return 1

    files = sorted(os.listdir(FEED_SOURCE_DIR))
    if not files:
        print("投喂目录为空")
        return 0

    print("Feed Audit")
    print(f"目录: {FEED_SOURCE_DIR}")
    print()
    for fname in files:
        path = os.path.join(FEED_SOURCE_DIR, fname)
        if not os.path.isfile(path):
            continue
        content_head = ""
        if fname.endswith((".md", ".txt")):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    content_head = fh.read(1200)
            except Exception:
                content_head = ""
        category = classify(fname, content_head)
        advice = naming_advice(fname, category)
        print(f"- {fname}")
        print(f"  分类: {category}")
        print(f"  建议: {advice}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
