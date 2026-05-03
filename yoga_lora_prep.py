#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_lora_prep.py — V29 数据飞轮 · MLX LoRA 微调脚手架

定位：
  XGBoost 是"打分门禁"（13 维数值特征 → 概率），LoRA 是"语言能力"（自然语言判决）。
  二者并行：XGBoost 拦截低胜率 BUY，LoRA 让本地小模型 (qwen2.5-7B/14B) 在 YOGA 域内
  产出更贴合 A 股盘口的判决文本，最终目标做到 65%+ 胜率的私人模型。

先决条件（自动检测，不满足直接 abort）：
  - mlx, mlx_lm 已安装                                ✅
  - training_data/train.jsonl 行数 ≥ 3000             ⏳
  - training_data/valid.jsonl 行数 ≥ 200              ⏳
  - 至少 1 个本地基座模型（qwen2.5:7b / yoga-llama）  ✅

当前状态（默认）：
  17 train / 5 valid → 距 3000 行还差很远，本脚本仅做：
    1. 检测样本量是否达标
    2. 输出 LoRA 训练命令（mlx_lm.lora）
    3. 准备 lora_config.json（max_seq_len, rank, alpha 等超参）

CLI:
  python3 yoga_lora_prep.py status     # 看是否够样本
  python3 yoga_lora_prep.py prepare    # 生成 lora_config.json + 启动命令
  python3 yoga_lora_prep.py train      # 真正触发训练（仅样本满 3000 时启动）
"""
from __future__ import annotations

import os
import sys
import json
import shutil
import subprocess
from datetime import datetime
from typing import Any, Dict, List

BASE = os.environ.get(
    "YOGA_BASE_PATH",
    os.path.dirname(os.path.abspath(__file__)),
)
TRAIN_DIR = os.path.join(BASE, "training_data")
TRAIN_FILE = os.path.join(TRAIN_DIR, "train.jsonl")
VALID_FILE = os.path.join(TRAIN_DIR, "valid.jsonl")
LORA_DIR = os.path.join(BASE, "models", "lora")
LORA_CONFIG = os.path.join(LORA_DIR, "lora_config.json")
LORA_LOG = os.path.join(LORA_DIR, "train_log.txt")

MIN_TRAIN_SAMPLES = 3000
MIN_VALID_SAMPLES = 200

DEFAULT_BASE_MODEL = "Qwen/Qwen2.5-7B-Instruct"

DEFAULT_LORA_PARAMS = {
    "model": DEFAULT_BASE_MODEL,
    "train": True,
    "data": TRAIN_DIR,
    "lora_layers": 16,
    "lora_rank": 16,
    "lora_scale": 16.0,
    "batch_size": 1,
    "iters": 600,
    "val_batches": 25,
    "learning_rate": 1e-5,
    "steps_per_report": 10,
    "steps_per_eval": 200,
    "save_every": 200,
    "max_seq_length": 2048,
    "grad_checkpoint": True,
    "test": False,
    "seed": 42,
}


def _count_lines(path: str) -> int:
    if not os.path.exists(path):
        return 0
    return sum(1 for _ in open(path, "r", encoding="utf-8") if _.strip())


def _check_mlx() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    probe = (
        "import json\n"
        "out={}\n"
        "try:\n"
        " import mlx.core as mx\n"
        " out['mlx_version']=getattr(mx,'__version__','unknown')\n"
        " out['device']=str(mx.default_device())\n"
        "except Exception as e:\n"
        " out['mlx_version']=None; out['device']=None; out['error']=str(e)\n"
        "try:\n"
        " import mlx_lm\n"
        " out['mlx_lm_ok']=True\n"
        "except Exception as e:\n"
        " out['mlx_lm_ok']=False; out['mlx_lm_error']=str(e)\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    try:
        r = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip().splitlines()[-1])
        out["mlx_version"] = None
        out["device"] = None
        out["mlx_lm_ok"] = False
        out["error"] = f"mlx 探测进程失败: returncode={r.returncode}"
        if r.stderr.strip():
            out["mlx_lm_error"] = r.stderr.strip()[-500:]
    except Exception as e:
        out["mlx_version"] = None
        out["device"] = None
        out["mlx_lm_ok"] = False
        out["error"] = f"mlx 探测失败: {e}"
    return out


def _check_local_models() -> List[str]:
    out: List[str] = []
    try:
        r = subprocess.run(
            ["ollama", "list"],
            capture_output=True, text=True, timeout=10,
        )
        for line in r.stdout.splitlines()[1:]:
            parts = line.strip().split()
            if parts:
                out.append(parts[0])
    except Exception:
        pass
    return out


def status() -> Dict[str, Any]:
    n_train = _count_lines(TRAIN_FILE)
    n_valid = _count_lines(VALID_FILE)
    mlx_info = _check_mlx()
    models = _check_local_models()

    train_ok = n_train >= MIN_TRAIN_SAMPLES
    valid_ok = n_valid >= MIN_VALID_SAMPLES
    mlx_ok = mlx_info.get("mlx_lm_ok") is True
    base_ok = bool(models)

    ready = train_ok and valid_ok and mlx_ok and base_ok
    progress = round(min(n_train / MIN_TRAIN_SAMPLES, 1.0) * 100, 1)

    info = {
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "train_samples": n_train,
        "valid_samples": n_valid,
        "min_train": MIN_TRAIN_SAMPLES,
        "min_valid": MIN_VALID_SAMPLES,
        "progress_pct": progress,
        "mlx": mlx_info,
        "local_models": models,
        "checks": {
            "train_samples_ok": train_ok,
            "valid_samples_ok": valid_ok,
            "mlx_ok": mlx_ok,
            "base_model_ok": base_ok,
        },
        "ready_to_train": ready,
        "missing": [],
    }
    if not train_ok:
        info["missing"].append(f"训练样本 {n_train}/{MIN_TRAIN_SAMPLES}")
    if not valid_ok:
        info["missing"].append(f"验证样本 {n_valid}/{MIN_VALID_SAMPLES}")
    if not mlx_ok:
        info["missing"].append("mlx_lm 未就绪")
    if not base_ok:
        info["missing"].append("无本地 ollama 模型")

    print(json.dumps(info, ensure_ascii=False, indent=2))
    return info


def prepare() -> Dict[str, Any]:
    """生成 lora_config.json + 训练命令快捷脚本，便于手动 cmd+enter 启动。"""
    os.makedirs(LORA_DIR, exist_ok=True)

    cfg = dict(DEFAULT_LORA_PARAMS)
    cfg["adapter_path"] = os.path.join(LORA_DIR, "adapters")
    cfg["data"] = TRAIN_DIR

    with open(LORA_CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

    cmd_lines = [
        "#!/bin/bash",
        "# yoga_lora_train.sh — V29 数据飞轮 · MLX LoRA 训练快捷脚本",
        f"VENV={shutil.which('python3') or '/Users/guard-pig/Documents/YOGA_SYSTEM/.venv/bin/python3'}",
        f'cd "{BASE}"',
        "$VENV -m mlx_lm.lora \\",
        f"  --model {cfg['model']} \\",
        f"  --train \\",
        f"  --data {cfg['data']} \\",
        f"  --adapter-path {cfg['adapter_path']} \\",
        f"  --lora-layers {cfg['lora_layers']} \\",
        f"  --batch-size {cfg['batch_size']} \\",
        f"  --iters {cfg['iters']} \\",
        f"  --val-batches {cfg['val_batches']} \\",
        f"  --learning-rate {cfg['learning_rate']} \\",
        f"  --steps-per-report {cfg['steps_per_report']} \\",
        f"  --steps-per-eval {cfg['steps_per_eval']} \\",
        f"  --save-every {cfg['save_every']} \\",
        f"  --max-seq-length {cfg['max_seq_length']} \\",
        f"  --grad-checkpoint \\",
        f"  --seed {cfg['seed']} \\",
        f"  2>&1 | tee {LORA_LOG}",
        "",
    ]
    sh_path = os.path.join(LORA_DIR, "yoga_lora_train.sh")
    with open(sh_path, "w", encoding="utf-8") as f:
        f.write("\n".join(cmd_lines))
    os.chmod(sh_path, 0o755)

    print(f"✅ {LORA_CONFIG}")
    print(f"✅ {sh_path}")
    print()
    print("⚠️  样本量不足 3000 时不要执行 yoga_lora_train.sh，否则微调会过拟合。")
    return {"config_path": LORA_CONFIG, "script_path": sh_path, "params": cfg}


def train() -> int:
    """触发训练（仅样本满 3000 才放行）。"""
    s = status()
    if not s.get("ready_to_train"):
        print("🚫 不满足训练条件:", s.get("missing"))
        return 1

    if not os.path.exists(LORA_CONFIG):
        prepare()

    sh_path = os.path.join(LORA_DIR, "yoga_lora_train.sh")
    print(f"🚀 启动 LoRA 训练: {sh_path}")
    return subprocess.call([sh_path])


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "status":
        status()
        return 0
    if cmd == "prepare":
        prepare()
        return 0
    if cmd == "train":
        return train()
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
