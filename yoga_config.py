# yoga_config.py — 兼容shim，已合并进 jaeger_core.py (2026-03-17)
# 保留此文件仅为向后兼容，所有实际内容在 jaeger_core.py 中
from jaeger_core import CFG, get_config, BASE_PATH, TRACK_PATH, OUTPUT_PATH, \
    LOG_DIR as LOGS_PATH, INTEL_PATH, RELAY_URL, RELAY_SECRET, SCT_KEY, \
    QWEN_KEY, DEEPSEEK_KEY, TUSHARE_TOKEN, TUSHARE_URL
