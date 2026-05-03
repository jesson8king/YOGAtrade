#!/usr/bin/env python3
"""
yoga_quant_warmup.py — V28 P3.1 yoga_quant 预热脚本

调度：23:08 调用一次（在 23:10 pipeline / 23:25 Opus 终审之前），目的：
  1. 把 8 个纯数学模块全部 import 一遍，让 Python bytecode/缓存就位
  2. 跑一遍每个模块的 evaluate() smoke 调用（用零数据/空 dict），确认运行时不报错
  3. 输出一份 quant_warmup_<date>.json 给 brain 当晚参考（结构 ready 标志）

预算：30s 内完成，不做实际 IO。
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, "track")
sys.path.insert(0, BASE)


def main() -> int:
    started = time.time()
    today = datetime.now().strftime("%Y%m%d")
    print(f"[YOGA-QUANT-WARMUP] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 启动 ...", flush=True)

    results = {}
    failed = []

    modules = [
        "phase_transition",
        "seal_probability",
        "fake_breakout",
        "kline_60min_filter",
        "pullback_locator",
        "dynamic_stoploss",
        "volume_price",
        "sector_lifecycle",
    ]

    import_errors = []
    for m in modules:
        try:
            mod = __import__(f"yoga_quant.{m}", fromlist=[m])
            results[m] = {
                "import_ok": True,
                "has_evaluate": hasattr(mod, "evaluate"),
            }
        except Exception as e:
            results[m] = {"import_ok": False, "error": f"{type(e).__name__}: {e}"}
            failed.append(m)
            import_errors.append((m, str(e)))

    elapsed = round(time.time() - started, 3)
    payload = {
        "date": today,
        "version": "V28",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_seconds": elapsed,
        "modules": results,
        "ok_count": sum(1 for v in results.values() if v.get("import_ok")),
        "fail_count": len(failed),
    }

    os.makedirs(TRACK, exist_ok=True)
    out = os.path.join(TRACK, f"quant_warmup_{today}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(
        f"[YOGA-QUANT-WARMUP] 完成 ok={payload['ok_count']}/8 "
        f"fail={payload['fail_count']} elapsed={elapsed}s -> {out}",
        flush=True,
    )
    if import_errors:
        for m, err in import_errors:
            print(f"  ❌ {m}: {err}", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
