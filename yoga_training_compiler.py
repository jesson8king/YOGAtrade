#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_training_compiler.py — V20 训练数据飞轮

功能：
  每个交易日收盘后，自动从 track/ 数据中编译出一条标准化训练样本，
  用于未来 MLX LoRA 微调本地金融模型。

数据流：
  track/narrative_*.json  ─┐
  track/sector_rotation_* ─┤ → input（市场上下文）
  track/overnight_news_*  ─┤
  track/emotion_phase_*   ─┘
  
  track/brain_evening_*   ─┐
  track/pick_*            ─┤ → output（AI决策）
                            
  track/pick_*.result     ─┤ → label（实际结果）

运行时机：
  每日 20:28 由调度器触发
  也可手动: python3 yoga_training_compiler.py [--date 20260418] [--all]

输出：
  training_data/daily/sample_YYYYMMDD.json  — 每日原始样本
  training_data/train.jsonl                 — Alpaca格式训练集
  training_data/valid.jsonl                 — 验证集
  training_data/stats.json                  — 统计信息
"""

import os
import sys
import json
import glob
import random
import datetime

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, 'track')
TRAIN_DIR = os.path.join(BASE_PATH, 'training_data')
DAILY_DIR = os.path.join(TRAIN_DIR, 'daily')
FEED_PATH = os.path.expanduser('~/Documents/投喂文件')  # 外部付费AI推荐

MODULE = 'TRAIN_COMPILE'

def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'[{ts}][{MODULE}] {msg}', flush=True)


def _load_json(path):
    """安全加载 JSON"""
    if not os.path.exists(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _truncate(text, max_len=2000):
    """截断文本"""
    if not text:
        return ''
    text = str(text)
    return text[:max_len] + '...' if len(text) > max_len else text


def _build_input(date_str: str) -> str:
    """
    从当天数据中构建训练样本的 input 部分（市场上下文）
    """
    parts = []

    # 1. 市场叙事推演
    narrative = _load_json(os.path.join(TRACK_PATH, f'narrative_{date_str}.json'))
    if narrative:
        analysis = narrative.get('analysis', {})
        if isinstance(analysis, dict) and not analysis.get('parse_error'):
            overview = analysis.get('market_overview', '')
            if overview:
                parts.append(f'## 市场叙事\n{overview}')
            for nl in analysis.get('narrative_lines', [])[:3]:
                title = nl.get('title', '')
                leaders = ', '.join(nl.get('leader_stocks', []))
                score = nl.get('sustainability_score', '?')
                catalyst = nl.get('catalyst', '')
                parts.append(f'### 逻辑线: {title}\n- 龙头: {leaders}\n- 持续性: {score}/10\n- 催化: {catalyst}')
        elif isinstance(analysis, dict) and analysis.get('raw_text'):
            # 截断的JSON也提取概要
            from jaeger_narrative_engine import _salvage_truncated_json
            salvaged = _salvage_truncated_json(analysis.get('raw_text', ''))
            overview = salvaged.get('market_overview', '')
            if overview:
                parts.append(f'## 市场叙事\n{overview}')
            for nl in salvaged.get('narrative_lines', [])[:3]:
                parts.append(f'### 逻辑线: {nl.get("title", "")}\n- 龙头: {nl.get("leader_stocks", "")}')

    # 2. 板块轮动
    sector = _load_json(os.path.join(TRACK_PATH, f'sector_rotation_{date_str}.json'))
    if sector:
        summary = sector.get('summary', '')
        hot = [s.get('name', '') for s in sector.get('hot_sectors', [])[:5]]
        cold = [s.get('name', '') for s in sector.get('cold_sectors', [])[:3]]
        parts.append(f'## 板块轮动\n{summary}\n- 热门: {", ".join(hot)}\n- 冷门: {", ".join(cold)}')

    # 3. 情绪阶段
    emotion = _load_json(os.path.join(TRACK_PATH, f'emotion_phase_{date_str}.json'))
    if emotion:
        phase = emotion.get('phase', '?')
        detail = emotion.get('detail', '')
        parts.append(f'## 情绪阶段: {phase}\n{_truncate(detail, 300)}')

    # 4. 隔夜新闻摘要
    overnight = _load_json(os.path.join(TRACK_PATH, f'overnight_news_{date_str}.json'))
    if overnight:
        ai_summary = overnight.get('ai_summary', '')
        if ai_summary:
            parts.append(f'## 隔夜新闻摘要\n{_truncate(ai_summary, 500)}')

    # 5. 趋势骑手候选
    trend = _load_json(os.path.join(TRACK_PATH, f'trend_rider_{date_str}.json'))
    if trend:
        candidates = trend.get('candidates', [])
        if candidates:
            names = [f"{c.get('name','')}({c.get('ts_code','')})" for c in candidates[:5]]
            parts.append(f'## 趋势候选\n{", ".join(names)}')

    # 6. 大盘环境
    pick = _load_json(os.path.join(TRACK_PATH, f'pick_{date_str}.json'))
    if pick:
        env_score = pick.get('env_score', '?')
        env_desc = pick.get('env_desc', '')
        parts.append(f'## 大盘环境\n评分: {env_score} | {env_desc}')

    # 7. [V20] 外部AI投喂文件（付费高胜率模型推荐 + 威科夫持仓分析）
    if os.path.isdir(FEED_PATH):
        target_date = f'{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}'
        target_date_compact = date_str  # 20260417 格式

        # 7a. 主题热度 & 高胜率个股
        for feed_name in ['主题热度_.md', '主题热度高胜率个股.md']:
            feed_file = os.path.join(FEED_PATH, feed_name)
            if os.path.exists(feed_file):
                try:
                    with open(feed_file, 'r', encoding='utf-8') as f:
                        content = f.read()
                    if target_date in content:
                        parts.append(f'## 外部AI: {feed_name.replace(".md","")}\n{_truncate(content, 3000)}')
                except Exception:
                    pass

        # 7b. 威科夫持仓分析（Gemini Pro 生成，格式: {code}_*_{date}_RED.md）
        for f in glob.glob(os.path.join(FEED_PATH, f'*_{target_date_compact}_RED.md')):
            try:
                fname = os.path.basename(f)
                code = fname.split('_')[0]
                with open(f, 'r', encoding='utf-8') as fh:
                    content = fh.read()
                parts.append(f'## 威科夫分析: {code}\n{_truncate(content, 3000)}')
            except Exception:
                pass

    if not parts:
        return ''

    return '\n\n'.join(parts)


def _build_output(date_str: str) -> str:
    """
    从当天的 AI 决策中构建训练样本的 output 部分
    """
    parts = []

    # 优先用 brain_evening（最完整的晚间决策）
    brain = _load_json(os.path.join(TRACK_PATH, f'brain_evening_{date_str}.json'))
    if brain:
        ai_result = brain.get('ai_result', '')
        if ai_result:
            parts.append(str(ai_result))

    # 如果没有 brain_evening，用 pick 的决策
    if not parts:
        pick = _load_json(os.path.join(TRACK_PATH, f'pick_{date_str}.json'))
        if pick:
            decision = pick.get('decision', {})
            if decision:
                comment = decision.get('market_comment', '')
                picks_list = decision.get('picks', [])
                parts.append(f'市场判断: {comment}')
                for p in picks_list:
                    action = p.get('action', '?')
                    name = p.get('name', '?')
                    reason = p.get('reason', '')
                    parts.append(f'[{action}] {name}: {reason}')

    return '\n'.join(parts) if parts else ''


def _get_label(date_str: str) -> dict:
    """
    从 pick result 中提取训练标签
    """
    pick = _load_json(os.path.join(TRACK_PATH, f'pick_{date_str}.json'))
    if not pick or not pick.get('result'):
        return {'verified': False}

    result = pick['result']
    summary = result.get('summary', {})
    picks = result.get('picks', [])

    # 收集命中详情
    hits = []
    misses = []
    for p in picks:
        if p.get('action') != 'BUY':
            continue
        info = {
            'name': p.get('name', ''),
            'ts_code': p.get('ts_code', ''),
            'max_return': p.get('max_return'),
            'hit': p.get('hit'),
        }
        if p.get('hit'):
            hits.append(info)
        else:
            misses.append(info)

    # 质量分级
    buy_count = summary.get('buy_count', 0)
    hit_count = summary.get('hit_count', 0)
    hit_rate = summary.get('hit_rate', 0)

    if buy_count == 0:
        quality = 'neutral'  # 无BUY信号（全观望）
    elif hit_rate >= 0.5:
        quality = 'gold'     # 半数以上命中
    elif hit_rate > 0:
        quality = 'silver'   # 有命中但不到半数
    else:
        quality = 'bronze'   # 全部未命中

    return {
        'verified': True,
        'buy_count': buy_count,
        'hit_count': hit_count,
        'hit_rate': hit_rate,
        'quality': quality,
        'hits': hits,
        'misses': misses,
    }


def compile_sample(date_str: str, force: bool = False) -> bool:
    """编译单日训练样本"""
    os.makedirs(DAILY_DIR, exist_ok=True)

    sample_file = os.path.join(DAILY_DIR, f'sample_{date_str}.json')
    if os.path.exists(sample_file) and not force:
        log(f'sample_{date_str}.json 已存在，跳过')
        return False

    # 构建 input / output / label
    input_text = _build_input(date_str)
    output_text = _build_output(date_str)
    label = _get_label(date_str)

    if not input_text and not output_text:
        log(f'{date_str}: 无可用数据，跳过')
        return False

    sample = {
        'date': date_str,
        'compiled_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'instruction': '你是YOGA短线交易AI。基于以下A股市场数据，分析明日交易机会，给出BUY/WATCH/REJECT决策。目标T+1至T+2内获得3-5%收益。',
        'input': input_text,
        'output': output_text,
        'label': label,
        'input_length': len(input_text),
        'output_length': len(output_text),
    }

    with open(sample_file, 'w', encoding='utf-8') as f:
        json.dump(sample, f, ensure_ascii=False, indent=2)

    quality = label.get('quality', '?')
    emoji = {'gold': '⭐', 'silver': '🥈', 'bronze': '❌', 'neutral': '📝'}.get(quality, '?')
    log(f'✅ sample_{date_str}.json | {emoji} {quality} | input={len(input_text)} output={len(output_text)}')
    return True


def build_training_files():
    """从 daily/ 样本构建 train.jsonl + valid.jsonl"""
    os.makedirs(TRAIN_DIR, exist_ok=True)

    samples = []
    stats = {'total': 0, 'gold': 0, 'silver': 0, 'bronze': 0, 'neutral': 0, 'no_output': 0}

    for f in sorted(glob.glob(os.path.join(DAILY_DIR, 'sample_*.json'))):
        sample = _load_json(f)
        if not sample:
            continue

        output = sample.get('output', '')
        if not output:
            stats['no_output'] += 1
            continue

        quality = sample.get('label', {}).get('quality', 'neutral')
        stats[quality] = stats.get(quality, 0) + 1
        stats['total'] += 1

        # Alpaca 格式
        alpaca = {
            'instruction': sample['instruction'],
            'input': sample['input'],
            'output': output,
        }

        # 金牌 + 银牌 + 观望 → 训练集
        if quality in ('gold', 'silver', 'neutral'):
            samples.append(alpaca)

    if not samples:
        log('无可用训练样本')
        return

    # 8:2 分割
    random.seed(42)
    random.shuffle(samples)
    split = max(1, int(len(samples) * 0.8))
    train_set = samples[:split]
    valid_set = samples[split:]

    # 写入 JSONL
    train_file = os.path.join(TRAIN_DIR, 'train.jsonl')
    valid_file = os.path.join(TRAIN_DIR, 'valid.jsonl')

    with open(train_file, 'w', encoding='utf-8') as f:
        for s in train_set:
            f.write(json.dumps(s, ensure_ascii=False) + '\n')

    with open(valid_file, 'w', encoding='utf-8') as f:
        for s in valid_set:
            f.write(json.dumps(s, ensure_ascii=False) + '\n')

    # 统计
    stats_file = os.path.join(TRAIN_DIR, 'stats.json')
    stats['train_count'] = len(train_set)
    stats['valid_count'] = len(valid_set)
    stats['updated_at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with open(stats_file, 'w', encoding='utf-8') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    log(f'📊 训练集: {len(train_set)} | 验证集: {len(valid_set)} | 分布: {stats}')


def compile_all(force=False):
    """回填所有历史数据"""
    # 从 pick 文件中提取所有日期
    import re
    dates = set()
    for f in glob.glob(os.path.join(TRACK_PATH, 'pick_*.json')):
        m = re.search(r'pick_(\d{8})\.json', f)
        if m:
            dates.add(m.group(1))

    # 从 narrative 文件中补充日期
    for f in glob.glob(os.path.join(TRACK_PATH, 'narrative_*.json')):
        m = re.search(r'narrative_(\d{8})\.json', f)
        if m:
            dates.add(m.group(1))

    compiled = 0
    for date_str in sorted(dates):
        if compile_sample(date_str, force=force):
            compiled += 1

    log(f'批量编译完成: {compiled}/{len(dates)} 个交易日')

    # 重建训练文件
    build_training_files()


def compile_today():
    """编译今天的样本"""
    today = datetime.datetime.now().strftime('%Y%m%d')
    if compile_sample(today):
        build_training_files()


if __name__ == '__main__':
    args = sys.argv[1:]
    force = '--force' in args
    do_all = '--all' in args

    if do_all:
        compile_all(force=force)
    elif '--date' in args:
        idx = args.index('--date')
        if idx + 1 < len(args):
            date = args[idx + 1]
        else:
            date = args[idx].split('=')[1] if '=' in args[idx] else None
        if date:
            compile_sample(date, force=force)
            build_training_files()
    else:
        compile_today()
