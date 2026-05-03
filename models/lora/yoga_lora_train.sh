#!/bin/bash
# yoga_lora_train.sh — V29 数据飞轮 · MLX LoRA 训练快捷脚本
VENV=/opt/homebrew/bin/python3
cd "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
$VENV -m mlx_lm.lora \
  --model Qwen/Qwen2.5-7B-Instruct \
  --train \
  --data /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/training_data \
  --adapter-path /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/models/lora/adapters \
  --lora-layers 16 \
  --batch-size 1 \
  --iters 600 \
  --val-batches 25 \
  --learning-rate 1e-05 \
  --steps-per-report 10 \
  --steps-per-eval 200 \
  --save-every 200 \
  --max-seq-length 2048 \
  --grad-checkpoint \
  --seed 42 \
  2>&1 | tee /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/models/lora/train_log.txt
