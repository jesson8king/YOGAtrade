#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📜 P10 — 叙事生命周期追踪引擎 (jaeger_narrative_lifecycle.py)
============================================================
YOGA V13.1 Phase 1 新增模块

核心理念：
  每条叙事都有生命周期——诞生、验证、加速、高潮、分歧、衰减、死亡。
  追踪叙事的完整生命周期，可以：
  1. 判断当前叙事处于哪个阶段（可操作窗口 vs 危险窗口）
  2. 回溯历史同类叙事的存活天数，预测当前叙事还能活多久
  3. 检测叙事轮动模式——死亡叙事的资金流向哪里

数据存储：
  track/narrative_history.json — 叙事历史库（持久化，跨日累积）

调度：嵌入 run_narrative() 尾部，无需额外调度槽位
============================================================
"""

import os
import sys
import json
import datetime
import traceback
from difflib import SequenceMatcher

# ============================================================
# 0. 环境兼容
# ============================================================
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, OUTPUT_PATH, LOG_DIR,
        log, log_error, safe_json_load, safe_json_save,
        get_today_str
    )
except ImportError:
    BASE_PATH = os.path.dirname(os.path.abspath(__file__))
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
    LOG_DIR = os.path.join(BASE_PATH, 'logs')
    for _d in [TRACK_PATH, OUTPUT_PATH, LOG_DIR]:
        os.makedirs(_d, exist_ok=True)
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')

MODULE = 'Lifecycle'

HISTORY_FILE = os.path.join(TRACK_PATH, 'narrative_history.json')

# ============================================================
# 1. 叙事生命周期阶段定义
# ============================================================

LIFECYCLE_STAGES = {
    'BIRTH':     '诞生',    # 首次出现
    'TEST':      '验证',    # 第2天, 分数未跌
    'ACCEL':     '加速',    # 连续上升
    'PEAK':      '高潮',    # 达到峰值
    'DIVERGE':   '分歧',    # 峰值后首次下降
    'DECAY':     '衰减',    # 持续下降
    'DEATH':     '死亡',    # 分数 ≤ 2 或超过3天衰减
}

STAGE_ICONS = {
    'BIRTH': '🌱',
    'TEST': '🔍',
    'ACCEL': '🚀',
    'PEAK': '⭐',
    'DIVERGE': '⚡',
    'DECAY': '📉',
    'DEATH': '💀',
}

# 催化类型分类关键词
CATALYST_TYPES = {
    '顶层政策': ['国务院', '中央', '总书记', '政治局', '两会', '中共中央'],
    '部委政策': ['发改委', '工信部', '财政部', '央行', '证监会', '住建部', '商务部', '科技部'],
    '地缘政治': ['中东', '俄罗斯', '乌克兰', '台海', '朝鲜', '制裁', '关税', '地缘'],
    '价格驱动': ['原油', '黄金', '铜价', '涨价', '期货', '大宗商品'],
    '行业事件': ['发布', '突破', '量产', '首飞', '商用', '落地'],
    '财报催化': ['业绩', '营收', '净利润', '超预期', '盈利'],
    '纯情绪': ['热搜', '短视频', '炒作', '妖股', '龙虎榜'],
}


# ============================================================
# 2. 历史库管理
# ============================================================

def load_history() -> dict:
    """加载叙事历史库"""
    data = safe_json_load(HISTORY_FILE, None)
    if not data:
        data = {
            'version': '1.0',
            'created_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'narratives': [],
            'stats': {
                'total_born': 0,
                'total_dead': 0,
                'avg_lifespan_days': 0,
            }
        }
        safe_json_save(HISTORY_FILE, data)
        log(f"📜 创建新的叙事历史库: {HISTORY_FILE}", module=MODULE)
    return data


def save_history(data: dict):
    """保存叙事历史库"""
    data['last_updated'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    safe_json_save(HISTORY_FILE, data)


# ============================================================
# 3. 叙事相似度匹配
# ============================================================

def compute_narrative_similarity(narr_a: dict, narr_b: dict) -> float:
    """
    计算两条叙事的相似度 (0~1)。
    
    维度：
    1. 标题文本相似度 (权重 30%)
    2. 板块重叠度 (权重 50%)
    3. 龙头股重叠度 (权重 20%)
    """
    # 1. 标题相似度
    title_a = narr_a.get('title', '')
    title_b = narr_b.get('title', '')
    title_sim = SequenceMatcher(None, title_a, title_b).ratio()
    
    # 2. 板块重叠度
    sectors_a = set(narr_a.get('related_sectors', []))
    sectors_b = set(narr_b.get('related_sectors', []))
    if sectors_a and sectors_b:
        sector_sim = len(sectors_a & sectors_b) / max(len(sectors_a | sectors_b), 1)
    else:
        sector_sim = 0
    
    # 3. 龙头股重叠度
    def extract_codes(leaders):
        codes = set()
        import re
        for l in leaders:
            m = re.search(r'\((\d{6})\)', str(l))
            if m:
                codes.add(m.group(1))
        return codes
    
    leaders_a = extract_codes(narr_a.get('leader_stocks', []))
    leaders_b = extract_codes(narr_b.get('leader_stocks', []))
    if leaders_a and leaders_b:
        leader_sim = len(leaders_a & leaders_b) / max(len(leaders_a | leaders_b), 1)
    else:
        leader_sim = 0.3  # 龙头可能换，给个基线分
    
    # 加权合计
    similarity = title_sim * 0.30 + sector_sim * 0.50 + leader_sim * 0.20
    return round(similarity, 3)


def find_matching_narrative(new_narr: dict, history: dict, threshold: float = 0.45) -> tuple:
    """
    在历史库中查找与当前叙事匹配的历史叙事。
    
    Returns:
        (index, similarity) 或 (None, 0) 如果没有匹配
    """
    best_idx = None
    best_sim = 0
    
    for i, hist_narr in enumerate(history.get('narratives', [])):
        # 已死亡超过5天的不再匹配（避免复活误判）
        if hist_narr.get('stage') == 'DEATH':
            death_date = hist_narr.get('death_date', '')
            if death_date:
                try:
                    death_dt = datetime.datetime.strptime(death_date, '%Y%m%d')
                    now_dt = datetime.datetime.now()
                    if (now_dt - death_dt).days > 5:
                        continue
                except:
                    pass
        
        sim = compute_narrative_similarity(new_narr, hist_narr)
        if sim > best_sim:
            best_sim = sim
            best_idx = i
    
    if best_sim >= threshold:
        return best_idx, best_sim
    return None, 0


# ============================================================
# 4. 生命周期阶段判断
# ============================================================

def determine_stage(timeline: list) -> str:
    """
    根据分数时间线判断当前生命周期阶段。
    
    timeline: [{'date': '20260401', 'score': 6}, ...]
    """
    if not timeline:
        return 'BIRTH'
    
    n = len(timeline)
    scores = [t['score'] for t in timeline]
    
    if n == 1:
        return 'BIRTH'
    
    latest = scores[-1]
    prev = scores[-2]
    peak = max(scores)
    peak_idx = scores.index(peak)
    
    # 死亡判定：连续3天衰减 或 分数≤2
    if latest <= 2:
        return 'DEATH'
    if n >= 3 and all(scores[i] > scores[i+1] for i in range(max(0, n-3), n-1)):
        if latest <= 3:
            return 'DEATH'
        return 'DECAY'
    
    # 分歧：过了峰值且在下降
    if peak_idx < n - 1 and latest < peak:
        if n - peak_idx == 1:
            return 'DIVERGE'
        return 'DECAY' if latest < prev else 'DIVERGE'
    
    # 高潮：达到峰值（≥8）且在最后位置
    if peak_idx == n - 1 and latest >= 8:
        return 'PEAK'
    
    # 加速：连续上升
    if latest > prev:
        if n >= 3 and scores[-3] < scores[-2] < scores[-1]:
            return 'ACCEL'
        return 'TEST' if n == 2 else 'ACCEL'
    
    # 持平
    if latest == prev:
        return 'TEST' if n == 2 else timeline[-2].get('_stage', 'TEST')
    
    # 下降但未到衰减
    return 'DIVERGE'


def classify_catalyst(catalyst_text: str) -> str:
    """根据催化描述文本判断催化类型"""
    if not catalyst_text:
        return '其它'
    
    for cat_type, keywords in CATALYST_TYPES.items():
        for kw in keywords:
            if kw in catalyst_text:
                return cat_type
    
    return '其它'


# ============================================================
# 5. 核心：更新叙事历史
# ============================================================

def update_lifecycle(date_str: str = None) -> dict:
    """
    主入口：读取当日叙事推演，更新叙事历史库。
    
    流程：
    1. 加载当日 narrative_YYYYMMDD.json
    2. 对每条逻辑线，在历史库中查找匹配
       - 匹配到 → 追加时间线节点，更新阶段
       - 未匹配 → 创建新叙事
    3. 对历史库中未出现在当日叙事中的活跃叙事 → 标记衰减/死亡
    4. 统计并保存
    """
    today = date_str or get_today_str()
    log(f"📜 叙事生命周期更新 | {today}", module=MODULE)
    
    # 加载当日叙事
    narrative_f = os.path.join(TRACK_PATH, f'narrative_{today}.json')
    narrative_data = safe_json_load(narrative_f, {})
    
    if not narrative_data:
        log(f"⚠️ 未找到当日叙事: {narrative_f}", module=MODULE)
        return {}
    
    analysis = narrative_data.get('analysis', narrative_data)
    today_lines = analysis.get('narrative_lines', [])
    
    if not today_lines:
        log("⚠️ 当日叙事无逻辑线", module=MODULE)
        return {}
    
    log(f"📊 当日逻辑线: {len(today_lines)} 条", module=MODULE)
    
    # 加载历史
    history = load_history()
    matched_indices = set()  # 已匹配的历史叙事索引
    
    # 加载晨间发酵数据（如有，用于补充信息）
    morning_f = os.path.join(TRACK_PATH, f'morning_narrative_{today}.json')
    morning_data = safe_json_load(morning_f, {})
    morning_map = {}
    if morning_data and morning_data.get('fermentation'):
        for f_item in morning_data.get('fermentation', []):
            morning_map[f_item.get('logic_line', '')] = f_item
    
    # 加载资金合力数据（如有）
    capital_f = os.path.join(TRACK_PATH, f'capital_convergence_{today}.json')
    capital_data = safe_json_load(capital_f, {})
    capital_map = {}
    if capital_data and capital_data.get('results'):
        for r in capital_data['results']:
            capital_map[r.get('logic_line', '')] = r.get('convergence', {})
    
    # ── 对每条当日逻辑线处理 ──
    for nl in today_lines:
        title = nl.get('title', '')
        score = nl.get('sustainability_score', 0)
        sectors = nl.get('related_sectors', [])
        leaders = nl.get('leader_stocks', [])
        catalyst = nl.get('catalyst', '')
        
        # 查找历史匹配
        match_idx, sim = find_matching_narrative(nl, history)
        
        if match_idx is not None:
            # ── 已有叙事：追加时间线 ──
            hist = history['narratives'][match_idx]
            matched_indices.add(match_idx)
            
            # 检查是否今天已更新过（防重复）
            existing_dates = [t['date'] for t in hist.get('timeline', [])]
            if today in existing_dates:
                log(f"  ⏭️ {title}: 今日已更新，跳过", module=MODULE)
                continue
            
            # 追加时间线节点
            node = {
                'date': today,
                'score': score,
                'catalyst': catalyst,
                'ferment_status': morning_map.get(title, {}).get('ferment_status', ''),
            }
            
            # 资金合力
            if title in capital_map:
                node['capital_convergence'] = capital_map[title].get('convergence_score', 0)
            
            hist['timeline'].append(node)
            
            # 更新板块和龙头（可能扩散/轮换）
            hist['related_sectors'] = list(set(hist.get('related_sectors', []) + sectors))
            for l in leaders:
                if l not in hist.get('leader_stocks', []):
                    hist['leader_stocks'].append(l)
            
            # 更新峰值
            if score > hist.get('peak_score', 0):
                hist['peak_score'] = score
                hist['peak_date'] = today
            
            # 判断阶段
            new_stage = determine_stage(hist['timeline'])
            old_stage = hist.get('stage', 'BIRTH')
            hist['stage'] = new_stage
            hist['days_alive'] = len(hist['timeline'])
            hist['last_seen'] = today
            
            stage_name = LIFECYCLE_STAGES.get(new_stage, new_stage)
            icon = STAGE_ICONS.get(new_stage, '❓')
            
            if new_stage != old_stage:
                log(f"  {icon} {title}: {LIFECYCLE_STAGES.get(old_stage)} → {stage_name} "
                    f"(第{hist['days_alive']}天, 分数{score}, 相似度{sim:.2f})", module=MODULE)
            else:
                log(f"  {icon} {title}: {stage_name} 持续 "
                    f"(第{hist['days_alive']}天, 分数{score})", module=MODULE)
            
            if new_stage == 'DEATH':
                hist['death_date'] = today
                history['stats']['total_dead'] = history['stats'].get('total_dead', 0) + 1
        
        else:
            # ── 新叙事：创建历史记录 ──
            catalyst_type = classify_catalyst(catalyst)
            
            new_narr = {
                'id': f"{title[:10]}_{today}",
                'title': title,
                'first_seen': today,
                'last_seen': today,
                'related_sectors': sectors,
                'leader_stocks': leaders,
                'catalyst': catalyst,
                'catalyst_type': catalyst_type,
                'stage': 'BIRTH',
                'peak_score': score,
                'peak_date': today,
                'death_date': None,
                'days_alive': 1,
                'timeline': [{
                    'date': today,
                    'score': score,
                    'catalyst': catalyst,
                }],
            }
            
            # 资金合力
            if title in capital_map:
                new_narr['timeline'][0]['capital_convergence'] = \
                    capital_map[title].get('convergence_score', 0)
            
            history['narratives'].append(new_narr)
            history['stats']['total_born'] = history['stats'].get('total_born', 0) + 1
            
            icon = STAGE_ICONS['BIRTH']
            log(f"  {icon} 新叙事诞生: {title} (分数{score}, 催化类型: {catalyst_type})", module=MODULE)
    
    # ── 处理未出现的活跃叙事（可能衰减/死亡）──
    for i, hist in enumerate(history['narratives']):
        if i in matched_indices:
            continue
        if hist.get('stage') in ('DEATH',):
            continue
        
        last_seen = hist.get('last_seen', '')
        if not last_seen:
            continue
        
        # 计算距离上次出现的天数
        try:
            last_dt = datetime.datetime.strptime(last_seen, '%Y%m%d')
            today_dt = datetime.datetime.strptime(today, '%Y%m%d')
            gap = (today_dt - last_dt).days
        except:
            gap = 0
        
        if gap <= 0:
            continue  # 今天或未来，跳过
        
        if gap >= 3:
            # 超过3天未出现 → 死亡
            old_stage = hist.get('stage', '')
            hist['stage'] = 'DEATH'
            hist['death_date'] = today
            history['stats']['total_dead'] = history['stats'].get('total_dead', 0) + 1
            log(f"  💀 叙事死亡: {hist.get('title', '')} (消失{gap}天)", module=MODULE)
        elif gap >= 1:
            # 1~2天未出现 → 衰减
            if hist.get('stage') not in ('DECAY', 'DIVERGE'):
                hist['stage'] = 'DECAY'
                log(f"  📉 叙事衰减: {hist.get('title', '')} (消失{gap}天)", module=MODULE)
    
    # ── 统计 ──
    alive = [n for n in history['narratives'] if n.get('stage') != 'DEATH']
    dead = [n for n in history['narratives'] if n.get('stage') == 'DEATH']
    
    if dead:
        lifespans = [n.get('days_alive', 1) for n in dead]
        avg_life = sum(lifespans) / len(lifespans)
        history['stats']['avg_lifespan_days'] = round(avg_life, 1)
    
    history['stats']['currently_alive'] = len(alive)
    history['stats']['total_tracked'] = len(history['narratives'])
    
    # 按催化类型统计
    catalyst_stats = {}
    for n in history['narratives']:
        ct = n.get('catalyst_type', '其它')
        if ct not in catalyst_stats:
            catalyst_stats[ct] = {'count': 0, 'total_days': 0, 'dead_count': 0}
        catalyst_stats[ct]['count'] += 1
        catalyst_stats[ct]['total_days'] += n.get('days_alive', 1)
        if n.get('stage') == 'DEATH':
            catalyst_stats[ct]['dead_count'] += 1
    
    for ct, st in catalyst_stats.items():
        if st['dead_count'] > 0:
            st['avg_lifespan'] = round(st['total_days'] / st['count'], 1)
    
    history['stats']['by_catalyst_type'] = catalyst_stats
    
    # 保存
    save_history(history)
    
    log(f"\n📊 叙事历史统计:", module=MODULE)
    log(f"   存活: {len(alive)} | 死亡: {len(dead)} | 总追踪: {len(history['narratives'])}", module=MODULE)
    if dead:
        log(f"   平均寿命: {history['stats']['avg_lifespan_days']}天", module=MODULE)
    log(f"💾 保存: {HISTORY_FILE}", module=MODULE)
    
    return history


# ============================================================
# 6. Brain 上下文接口
# ============================================================

def get_lifecycle_context(date_str: str = None) -> str:
    """供 yoga_brain_v3.py 调用"""
    history = load_history()
    if not history or not history.get('narratives'):
        return ''
    
    alive = [n for n in history['narratives'] if n.get('stage') != 'DEATH']
    if not alive:
        return ''
    
    lines = ['【P10 叙事生命周期】']
    
    for n in alive:
        stage = n.get('stage', 'BIRTH')
        icon = STAGE_ICONS.get(stage, '❓')
        stage_name = LIFECYCLE_STAGES.get(stage, stage)
        days = n.get('days_alive', 1)
        peak = n.get('peak_score', 0)
        
        # 可操作性判断
        if stage in ('BIRTH', 'TEST', 'ACCEL'):
            op = '可操作窗口'
        elif stage == 'PEAK':
            op = '⚠️高潮期,谨慎追高'
        elif stage in ('DIVERGE', 'DECAY'):
            op = '❌危险窗口,回避'
        else:
            op = ''
        
        latest_score = 0
        if n.get('timeline'):
            latest_score = n['timeline'][-1].get('score', 0)
        
        lines.append(
            f"  {icon} {n.get('title', '')} | {stage_name}(第{days}天) | "
            f"当前{latest_score}/峰值{peak} | {op}"
        )
    
    # 历史统计（如有足够数据）
    stats = history.get('stats', {})
    if stats.get('total_dead', 0) >= 3:
        lines.append(f"  📊 历史统计: 平均寿命{stats.get('avg_lifespan_days', 0)}天")
    
    return '\n'.join(lines)


# ============================================================
# 7. 查看叙事历史（调试/分析用）
# ============================================================

def print_history():
    """打印叙事历史库概览"""
    history = load_history()
    narrs = history.get('narratives', [])
    
    print(f"\n{'='*70}")
    print(f"📜 叙事历史库 | 总计 {len(narrs)} 条")
    print(f"{'='*70}")
    
    # 分组：存活 vs 死亡
    alive = [n for n in narrs if n.get('stage') != 'DEATH']
    dead = [n for n in narrs if n.get('stage') == 'DEATH']
    
    if alive:
        print(f"\n🟢 存活叙事 ({len(alive)}条)")
        for n in alive:
            icon = STAGE_ICONS.get(n.get('stage', ''), '❓')
            stage_name = LIFECYCLE_STAGES.get(n.get('stage', ''), '?')
            scores = [t['score'] for t in n.get('timeline', [])]
            score_line = '→'.join(str(s) for s in scores)
            
            print(f"  {icon} {n.get('title', '')}")
            print(f"     阶段: {stage_name} | 第{n.get('days_alive', 1)}天 | "
                  f"分数轨迹: {score_line}")
            print(f"     催化: {n.get('catalyst_type', '?')} | "
                  f"板块: {', '.join(n.get('related_sectors', [])[:4])}")
    
    if dead:
        print(f"\n🔴 死亡叙事 ({len(dead)}条)")
        for n in dead:
            scores = [t['score'] for t in n.get('timeline', [])]
            score_line = '→'.join(str(s) for s in scores)
            print(f"  💀 {n.get('title', '')} | 存活{n.get('days_alive', 1)}天 | "
                  f"轨迹: {score_line}")
    
    # 统计
    stats = history.get('stats', {})
    print(f"\n📊 统计")
    print(f"   总诞生: {stats.get('total_born', 0)} | "
          f"总死亡: {stats.get('total_dead', 0)} | "
          f"平均寿命: {stats.get('avg_lifespan_days', 0)}天")
    
    by_type = stats.get('by_catalyst_type', {})
    if by_type:
        print(f"\n   按催化类型:")
        for ct, st in sorted(by_type.items(), key=lambda x: x[1]['count'], reverse=True):
            print(f"     {ct}: {st['count']}次 | "
                  f"平均{st.get('avg_lifespan', st['total_days']/max(st['count'],1)):.1f}天")


# ============================================================
# 8. CLI 入口
# ============================================================

if __name__ == '__main__':
    if '--history' in sys.argv or '--show' in sys.argv:
        print_history()
    else:
        date = None
        for arg in sys.argv[1:]:
            if arg.isdigit() and len(arg) == 8:
                date = arg
                break
        
        result = update_lifecycle(date_str=date)
        if result:
            print_history()
