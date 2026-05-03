#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audit quant model integration coverage in YOGA codebase.
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re

BASE_PATH = os.environ.get("YOGA_BASE_PATH", os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, "track")

TARGET_PATTERNS = {
    "emotion": [r"emotion_phase", r"transition_warning", r"money_effect"],
    "seal_probability": [r"封板", r"seal", r"bid1", r"ask1"],
    "fake_breakout": [r"假突破", r"is_fake", r"upper_shadow"],
    "kline_noise": [r"60m", r"60分钟", r"noise_level"],
    "pullback": [r"回调", r"entry_price", r"pullback_quality"],
    "atr_stop": [r"ATR", r"stop_loss", r"trailing_stop"],
    "divergence": [r"divergence", r"量价背离"],
    "lifecycle": [r"lifecycle", r"growth", r"decline"],
}


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def _match_any(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def main():
    py_files = [p for p in glob.glob(os.path.join(BASE_PATH, "*.py")) if not os.path.basename(p).startswith(".")]
    coverage = {k: [] for k in TARGET_PATTERNS}
    imports_quant = []

    for f in py_files:
        txt = _read(f)
        if not txt:
            continue
        if "from yoga_quant_models import" in txt or "import yoga_quant_models" in txt:
            imports_quant.append(os.path.basename(f))
        for model, pats in TARGET_PATTERNS.items():
            if _match_any(txt, pats):
                coverage[model].append(os.path.basename(f))

    report = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "imports_quant_models": sorted(imports_quant),
        "coverage": {k: sorted(v) for k, v in coverage.items()},
        "gaps": {},
    }
    for model, files in report["coverage"].items():
        has_integration = any(f in report["imports_quant_models"] for f in files)
        if not has_integration and files:
            report["gaps"][model] = files

    out = os.path.join(TRACK_PATH, "quant_integration_audit_latest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("[AUDIT] saved:", out)
    print("[AUDIT] quant imports:", len(report["imports_quant_models"]), "gaps:", len(report["gaps"]))


if __name__ == "__main__":
    main()
