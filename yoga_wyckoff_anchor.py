#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_wyckoff_anchor.py — 威科夫锚点自动注入 (V24)
============================================================
职责：
  1. 解析 Gemini 生成的威科夫分析报告（Markdown）
  2. 提取关键价位（支撑/压力/止损/目标/入场区间）
  3. 写入 anchors.json，供 Sentry/Sentinel 启动时加载
  4. 替代人工在 yoga_state 中手动设置阈值

数据源：
  - 投喂文件目录: /Users/guard-pig/Documents/投喂文件/
  - intel_feed 目录: {BASE_PATH}/intel_feed/
  - 文件名格式: {code}_Wyckoff_*.md 或 {code}_Analysis_*.md

输出：
  {BASE_PATH}/track/anchors.json
  格式：
  {
    "300265.SZ": {
      "phase": "Phase D (LPS)",
      "support_zone": [17.80, 18.25],
      "stop_loss": 17.40,
      "target_1": 21.60,
      "target_2": 25.00,
      "key_level": 19.50,
      "updated": "20260424",
      "source": "300265_Wyckoff_Analysis_Report_20260424.md"
    }
  }

使用方式：
  # 自动解析最新报告
  python3 yoga_wyckoff_anchor.py

  # 指定文件
  python3 yoga_wyckoff_anchor.py /path/to/report.md
============================================================
"""

import os
import re
import sys
import json
import glob
import datetime
import logging
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [Anchor] %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger("yoga.anchor")

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/root/jaeger_base')
if os.path.exists('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'):
    BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'

ANCHOR_FILE = os.path.join(BASE_PATH, 'track', 'anchors.json')
FEED_DIR = os.path.join(BASE_PATH, 'intel_feed')
LOCAL_FEED_DIR = '/Users/guard-pig/Documents/投喂文件'

# 股票代码后缀映射
def _to_ts_code(code6: str) -> str:
    if code6.startswith('6'):
        return f"{code6}.SH"
    return f"{code6}.SZ"


def _extract_prices(text: str) -> list:
    """从文本中提取所有价格数字（xx.xx 元格式）"""
    # 匹配 17.40 元、17.40元、**17.40**、17.40 等
    prices = re.findall(r'(\d{1,3}\.\d{1,2})\s*(?:元|¥)?', text)
    return [float(p) for p in prices if 5 < float(p) < 500]  # 过滤不合理价格


def _extract_price_range(text: str) -> list:
    """提取价格区间如 17.80 - 18.25 元"""
    ranges = re.findall(r'(\d{1,3}\.\d{1,2})\s*[-–—~～]\s*(\d{1,3}\.\d{1,2})', text)
    return [(float(a), float(b)) for a, b in ranges]


def parse_wyckoff_report(filepath: str) -> dict:
    """
    解析威科夫分析报告，提取关键锚点。

    Returns:
        {
            "phase": "Phase D (LPS)",
            "support_zone": [17.80, 18.25],
            "stop_loss": 17.40,
            "target_1": 21.60,
            "target_2": 25.00,
            "key_level": 19.50,
            "exec_instructions": "...",
        }
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    result = {
        'phase': '',
        'support_zone': [],
        'stop_loss': 0,
        'target_1': 0,
        'target_2': 0,
        'key_level': 0,
        'exec_instructions': '',
    }

    # ── 1. 威科夫相位 ──
    phase_match = re.search(
        r'(?:当前(?:相位|定位))[：:]\s*\*{0,2}(.+?)[\*\n]',
        content
    )
    if phase_match:
        result['phase'] = phase_match.group(1).strip()

    # ── 2. 支撑/入场区间 ──
    # 搜索"黄金地带"、"黄金缓冲带"、"伏击点位"、"入场区间"相关段落
    support_section = ''
    for pattern in [
        r'(?:黄金(?:地带|缓冲带)|伏击点位|入场区间|Tactical Zone).*?\n([\s\S]*?)(?:\n---|\n###|\n##)',
        r'(?:支撑|Support).*?(\d{1,3}\.\d{1,2}\s*[-–]\s*\d{1,3}\.\d{1,2})',
    ]:
        m = re.search(pattern, content, re.IGNORECASE)
        if m:
            support_section = m.group(1) if m.lastindex else m.group(0)
            break

    if support_section:
        ranges = _extract_price_range(support_section)
        if ranges:
            result['support_zone'] = list(ranges[0])  # 取第一个区间

    # 如果没找到区间，找单独的支撑价
    if not result['support_zone']:
        all_ranges = _extract_price_range(content)
        if all_ranges:
            result['support_zone'] = list(all_ranges[0])

    # ── 3. 止损 ──
    sl_patterns = [
        r'(?:止损|Stop\s*Loss|钢铁红线|结构破坏)[^：:]*[：:]\s*\n?\s*[-*]*\s*\*{0,2}(\d{1,3}\.\d{1,2})',
        r'(?:止损|Stop\s*Loss)[^。]*?(\d{1,3}\.\d{1,2})\s*(?:元|¥)',
    ]
    for pattern in sl_patterns:
        m = re.search(pattern, content, re.IGNORECASE)
        if m:
            result['stop_loss'] = float(m.group(1))
            break

    # ── 4. 目标价 ──
    tp_patterns = [
        r'(?:第一目标|目标位|Take\s*Profit|target)[^：:]*[：:]\s*\n?\s*[-*]*\s*\*{0,2}(\d{1,3}\.\d{1,2})',
        r'(?:第一目标|TP1)[^。]*?(\d{1,3}\.\d{1,2})',
    ]
    for pattern in tp_patterns:
        m = re.search(pattern, content, re.IGNORECASE)
        if m:
            result['target_1'] = float(m.group(1))
            break

    tp2_patterns = [
        r'(?:第二目标|TP2)[^：:]*[：:]\s*\n?\s*[-*]*\s*\*{0,2}(\d{1,3}\.\d{1,2})',
        r'(?:第二目标|TP2)[^。]*?(\d{1,3}\.\d{1,2})',
    ]
    for pattern in tp2_patterns:
        m = re.search(pattern, content, re.IGNORECASE)
        if m:
            result['target_2'] = float(m.group(1))
            break

    # ── 5. 关键位（收复/突破确认价） ──
    key_patterns = [
        r'(?:站稳|收复|突破|关键位|反击启动)[^。]*?(\d{1,3}\.\d{1,2})\s*(?:元|¥)',
        r'(?:放量收复)\s*(\d{1,3}\.\d{1,2})',
    ]
    for pattern in key_patterns:
        m = re.search(pattern, content)
        if m:
            result['key_level'] = float(m.group(1))
            break

    # ── 6. 执行指令摘要 ──
    exec_match = re.search(
        r'(?:YOGA-EXEC|执行指令|执行协议|EXEC|操作指令)([\s\S]*?)(?:\n---|\n##|\Z)',
        content
    )
    if exec_match:
        result['exec_instructions'] = exec_match.group(1).strip()[:300]

    return result


def find_latest_reports() -> dict:
    """
    扫描投喂文件和 intel_feed 目录，找到每只票的最新威科夫报告。

    Returns:
        {"300265": "/path/to/latest_report.md", ...}
    """
    reports = {}
    search_dirs = [LOCAL_FEED_DIR, FEED_DIR]

    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        for f in glob.glob(os.path.join(d, '*Wyckoff*')) + glob.glob(os.path.join(d, '*Analysis*')):
            if not f.endswith('.md'):
                continue
            basename = os.path.basename(f)
            # 提取6位股票代码
            code_match = re.search(r'(\d{6})', basename)
            if not code_match:
                continue
            code = code_match.group(1)

            # 取最新的（按修改时间）
            if code not in reports or os.path.getmtime(f) > os.path.getmtime(reports[code]):
                reports[code] = f

    return reports


def build_anchors(report_files: dict = None) -> dict:
    """
    构建全量锚点 JSON。

    Args:
        report_files: {"300265": "/path/to/report.md"} 或 None（自动扫描）

    Returns:
        锚点字典
    """
    if report_files is None:
        report_files = find_latest_reports()

    anchors = {}
    for code, filepath in report_files.items():
        logger.info(f"📄 解析 {os.path.basename(filepath)}")
        try:
            parsed = parse_wyckoff_report(filepath)
            ts_code = _to_ts_code(code)
            anchors[ts_code] = {
                **parsed,
                'updated': datetime.datetime.now().strftime('%Y%m%d'),
                'source': os.path.basename(filepath),
            }
            logger.info(
                f"  ✅ {code}: 相位={parsed['phase'][:20]} | "
                f"支撑={parsed['support_zone']} | "
                f"止损={parsed['stop_loss']} | "
                f"目标={parsed['target_1']}/{parsed['target_2']}"
            )
        except Exception as e:
            logger.error(f"  ❌ {code} 解析失败: {e}")

    return anchors


def save_anchors(anchors: dict):
    """保存锚点到 JSON 文件。"""
    Path(os.path.dirname(ANCHOR_FILE)).mkdir(parents=True, exist_ok=True)

    # 如果已有锚点文件，合并（新的覆盖旧的）
    existing = {}
    if os.path.exists(ANCHOR_FILE):
        try:
            with open(ANCHOR_FILE, 'r', encoding='utf-8') as f:
                existing = json.load(f)
        except Exception:
            pass

    existing.update(anchors)

    with open(ANCHOR_FILE, 'w', encoding='utf-8') as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)

    logger.info(f"💾 锚点已保存: {ANCHOR_FILE} ({len(existing)} 只票)")


def load_anchors() -> dict:
    """加载锚点 JSON。供 Sentry/Sentinel 启动时调用。"""
    if not os.path.exists(ANCHOR_FILE):
        return {}
    try:
        with open(ANCHOR_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


if __name__ == '__main__':
    if len(sys.argv) > 1:
        # 指定文件解析
        filepath = sys.argv[1]
        code_match = re.search(r'(\d{6})', os.path.basename(filepath))
        if code_match:
            code = code_match.group(1)
            anchors = build_anchors({code: filepath})
        else:
            print(f"❌ 无法从文件名提取股票代码: {filepath}")
            sys.exit(1)
    else:
        # 自动扫描
        anchors = build_anchors()

    if anchors:
        save_anchors(anchors)
        print(f"\n📊 锚点概览:")
        print(json.dumps(anchors, ensure_ascii=False, indent=2))
    else:
        print("⚠️ 未找到威科夫报告")
