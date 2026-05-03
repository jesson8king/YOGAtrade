#!/usr/bin/env python3
"""
YOGA V28 P0.2 — f-string backslash 审计脚本

背景：Python < 3.12 不允许 f-string 表达式部分（{...}）内含反斜杠（\\），否则 SyntaxError，
整个模块 ImportError 导致级联崩溃（4/27 实证：晚场 Brain 崩溃 4 天）。

本脚本：
  1) AST 扫描 jaeger_base/ 下所有 .py 文件
  2) 找出 JoinedStr → FormattedValue.value 子树中含反斜杠的字面字符串
  3) 同时对无法 ast.parse 的文件（已经语法报错）报告
  4) exit_code = 0 干净 / 1 有命中 / 2 有 syntax error

用法：
  python3 scripts/audit_fstring_backslash.py [BASE_DIR]
  默认 BASE_DIR = jaeger_base/ 同级 (即脚本上一级)
"""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import List, Tuple


def _expr_contains_backslash(node: ast.AST) -> bool:
    """递归判断一段表达式 AST 中是否含字面反斜杠"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if "\\" in sub.value:
                return True
    return False


def scan_file(path: Path) -> Tuple[List[Tuple[int, str]], str | None]:
    """返回 (hits, syntax_err)。hits=[(lineno, snippet), ...]"""
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return [], f"read_error: {e}"

    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError as e:
        return [], f"syntax_error: line {e.lineno}: {e.msg}"

    hits: List[Tuple[int, str]] = []
    src_lines = src.splitlines()

    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    if _expr_contains_backslash(part.value):
                        ln = getattr(node, "lineno", 0)
                        snippet = src_lines[ln - 1].strip() if 0 < ln <= len(src_lines) else ""
                        hits.append((ln, snippet))
    return hits, None


def main(base_dir: Path) -> int:
    if not base_dir.exists():
        print(f"[AUDIT] base_dir not found: {base_dir}", file=sys.stderr)
        return 2

    SKIP_DIRS = ("/.venv/", "/__pycache__/", "/backups/", "/_backup", "/backup_")
    py_files = [
        p for p in base_dir.rglob("*.py")
        if not any(d in str(p) for d in SKIP_DIRS)
    ]
    print(f"[AUDIT] scanning {len(py_files)} .py files under {base_dir} ... (skip backups/.venv)")

    total_hits = 0
    syntax_errs = 0
    for p in py_files:
        hits, err = scan_file(p)
        if err:
            if err.startswith("syntax_error"):
                syntax_errs += 1
                print(f"[SYNTAX] {p.relative_to(base_dir)}  →  {err}")
            else:
                print(f"[ERROR ] {p.relative_to(base_dir)}  →  {err}")
            continue
        for ln, snippet in hits:
            total_hits += 1
            print(f"[HIT   ] {p.relative_to(base_dir)}:{ln}  |  {snippet[:140]}")

    print("")
    print(f"[AUDIT] total hits = {total_hits}")
    print(f"[AUDIT] syntax errors = {syntax_errs}")
    if syntax_errs:
        return 2
    if total_hits:
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target = Path(sys.argv[1]).resolve()
    else:
        # 默认扫描脚本所在 jaeger_base/ 整个目录
        target = Path(__file__).resolve().parent.parent
    raise SystemExit(main(target))
