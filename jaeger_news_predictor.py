#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔮 jaeger_news_predictor.py — 消息预判层 V1.0
YOGA V14.0 新增模块
============================================================

## 核心功能
从隔夜新闻中提取「明日可能热点叙事」，预判受益板块和个股方向。
这是事前预判（不是事后归因），用消息正推叙事→板块。

## 工作流
  1. 读取 overnight_news_YYYYMMDD.json
  2. AI 提取 3-5 条预判叙事线（含板块映射）
  3. 生成 news_prediction_YYYYMMDD.json
  4. Pipeline 评分时，命中预判的候选股加分

## 调度
  隔夜新闻采集(23:35) → 消息预判(23:37) → Pipeline(23:10+1)
  隔夜新闻采集(07:50) → 消息预判(07:52) → 晨间发酵(08:10)

## 与现有系统的集成
  overnight_news → 自动触发消息预判
  stock_pipeline → apply_narrative_prediction_bonus
  yoga_brain_v3  → prompt 中注入预判叙事
"""

import os
import json
import re
import datetime

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_load, safe_json_save, get_today_str,
        call_ai_local_fast, call_ai_chain, call_ai_news_json,
    )
except ImportError:
    BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(msg)
    def log_error(msg, **kw): print(f"ERROR: {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d):
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def call_ai_local_fast(p, **kw): return None
    def call_ai_chain(p, **kw): return None
    def call_ai_news_json(p, **kw): return None

MODULE = 'NewsPrediction'

_COMMODITY_KEYWORDS = {'原油', '黄金', '铜'}
_CONCEPT_NOISE_WORDS = {
    '道琼斯', '纳斯达克', '标普', '恒生指数', '恒指', '日经', '韩国KOSPI',
    'WTI原油', '布伦特原油', '纽约金', '纽约铜', '天然气',
}
_RESONANCE_DENY_KEYWORDS = {
    '伊朗', '特朗普', '特朗普称', '股东大会', '万人次', '差为', '十年来首', '巴菲特六', '次退居幕'
}
_POLITICAL_DENY_WORDS = {'特朗普', '伊朗', '古巴', '委内瑞拉', '访华', '巴菲特', '伯克希尔'}

# ══════════════════════════════════════════════
# 政策→板块 硬编码映射表（确定性高，不依赖AI）
# ══════════════════════════════════════════════

POLICY_SECTOR_MAP = {
    # 货币政策
    '降准': ['银行', '地产', '券商', '非银金融'],
    '降息': ['银行', '地产', '券商', '有色金属'],
    'LPR': ['银行', '地产'],
    '逆回购': ['银行', '非银金融'],
    '宽松': ['银行', '地产', '券商'],

    # 财政政策
    '国债': ['银行', '非银金融'],
    '专项债': ['基建', '建筑', '水泥', '钢铁'],
    '减税': ['消费', '制造'],
    '消费券': ['商贸零售', '食品饮料', '家电'],

    # 产业政策
    '芯片': ['半导体', '电子', '集成电路', '信创'],
    '半导体': ['半导体', '电子', '集成电路'],
    '信创': ['计算机', '软件', '信息安全'],
    '算力': ['通信', '服务器', '光模块', 'AI'],
    'AI': ['计算机', '软件', '通信', '算力'],
    '大模型': ['计算机', '软件', 'AI'],
    '机器人': ['机械', '传感器', '减速器', '电机'],
    '自动驾驶': ['汽车', '传感器', '芯片'],
    '新能源': ['光伏', '锂电', '风电', '储能'],
    '光伏': ['光伏', '硅料', '逆变器', '储能'],
    '锂电': ['锂电池', '正极', '负极', '电解液'],
    '氢能': ['燃料电池', '氢能', '化工'],
    '储能': ['储能', '锂电池', '逆变器'],
    '碳中和': ['新能源', '环保', '碳交易'],

    # 地缘/贸易
    '关税': ['外贸', '纺织', '内需消费', '农产品'],
    '制裁': ['半导体', '信创', '军工', '网络安全'],
    '贸易战': ['内需消费', '农业', '军工'],
    '出口': ['外贸', '纺织', '家电', '汽车零部件'],
    '中东': ['石油', '化工', '军工', '黄金'],
    '俄乌': ['军工', '石油', '化工', '粮食'],
    '台海': ['军工', '航天', '信创'],

    # 行业催化
    '原油': ['石油', '化工', '航运'],
    '黄金': ['黄金', '有色金属', '贵金属'],
    '铜': ['有色金属', '铜加工', '电力设备'],
    '猪肉': ['畜牧', '饲料', '农业'],
    '医药': ['医药', '创新药', 'CXO'],
    '集采': ['仿制药', '医疗器械', '医药商业'],
    '疫情': ['医药', '口罩', '检测'],
    '地产': ['房地产', '建材', '家居', '银行'],
    '军工': ['航空', '航天', '军工电子', '船舶'],

    # [V14.3+] 补充高频遗漏关键词
    '创业板': ['创业板', '科技成长', '券商', '中小盘'],
    '科创板': ['半导体', '科技', '创新药', '硬科技'],
    '改革': ['券商', '创业板', '金融改革', '金融IT'],
    'ETF': ['券商', '基金', '金融IT'],
    '上市标准': ['创业板', 'IPO', '投行'],
    '注册制': ['券商', '创业板', '中小盘'],
    '稳定币': ['区块链', '金融科技', '数字货币'],
    '数字货币': ['区块链', '金融科技', '银行'],
    '人形机器人': ['机器人', '减速器', '电机', '传感器'],
    '固态电池': ['锂电池', '固态电池', '正极', '电解质'],
    '动力电池': ['锂电池', '正极', '负极', '电解液'],
    '光模块': ['通信', '光通信', 'AI算力'],
    'CPO': ['光通信', '光模块', '数据中心'],
    '稀土': ['稀土', '磁材', '有色金属'],
    '低空经济': ['通航', '无人机', '电机'],
    # [V14.4] 资本市场改革深化
    '做市商': ['券商', '金融IT'],
    '期权': ['券商', '期货', '衍生品'],
    '股指期货': ['券商', '期货'],
    'IPO': ['券商', '创投', '投行'],
    '并购重组': ['券商', '壳资源', '产业整合', '创业板'],
    '并购': ['券商', '壳资源', '产业整合'],
    '重组': ['壳资源', '产业整合', '创业板'],
    '治理': ['券商', '上市公司'],
    '涨跌幅': ['创业板', '科创板'],
    '智能驾驶': ['汽车', '芯片', '传感器', '激光雷达'],
}


# ══════════════════════════════════════════════
# 核心预判逻辑
# ══════════════════════════════════════════════

def predict_narratives(news_data: dict) -> dict:
    """
    从隔夜新闻中预判明日热点叙事
    
    Returns:
        {
            'date': str,
            'predictions': [
                {
                    'narrative': '叙事描述',
                    'confidence': 1-10,
                    'sectors': ['受益板块1', '受益板块2'],
                    'direction': 'bullish/bearish',
                    'catalysts': ['催化剂1', '催化剂2'],
                    'stock_hints': ['标的方向提示'],
                    'source': 'rule/ai',
                }
            ],
            'global_mood': 'bullish/bearish/neutral',
            'key_events': ['关键事件1', '关键事件2'],
        }
    """
    date_str = news_data.get('date', get_today_str())
    all_news = news_data.get('news', [])
    global_summary = news_data.get('global_summary', '')
    
    predictions = []
    key_events = []
    
    # === Step 0: 多源共振信号注入 [V14.3+] ===
    resonance_predictions = []
    try:
        from jaeger_news_multi_source import detect_cross_source_resonance
        resonance_signals = detect_cross_source_resonance(all_news, min_sources=2, min_hits=3)
        for sig in resonance_signals[:5]:
            if not (sig.get('is_high_value') and sig['source_count'] >= 2 and sig['total_hits'] >= 3):
                continue
            kw = sig['keyword']
            if kw in _RESONANCE_DENY_KEYWORDS:
                continue
            if any(word in kw for word in _POLITICAL_DENY_WORDS):
                continue
            sectors = _resolve_resonance_sectors(kw, all_news)
            if not sectors:
                continue
            resonance_predictions.append({
                'narrative': f"🔥 多源共振: {kw}（{sig['source_count']}源/{sig['total_hits']}次报道）",
                'confidence': min(9, 4 + sig['source_count'] + sig['total_hits'] // 3),
                'sectors': sectors[:3],
                'direction': 'bullish',
                'catalysts': [t.split('] ')[-1][:40] for t in sig['sample_titles'][:3]],
                'stock_hints': [],
                'source': 'resonance',
            })
        if resonance_predictions:
            log(f"  🔥 共振预判: {len(resonance_predictions)}条 ({', '.join(p['sectors'][0] for p in resonance_predictions)})", module=MODULE)
    except Exception as _res_e:
        log(f"  ⚠️ 共振检测跳过: {_res_e}", module=MODULE)
    predictions.extend(resonance_predictions)
    
    # === Step 1: 规则匹配（确定性高，速度快）===
    rule_predictions = _rule_based_prediction(all_news, global_summary)
    predictions.extend(rule_predictions)
    
    # === Step 2: AI 预判（补充规则遗漏的叙事）===
    ai_predictions = _ai_prediction(all_news, global_summary, rule_predictions)
    predictions.extend(ai_predictions)
    
    # === Step 3: 去重合并 ===
    merged = _merge_predictions(predictions)
    
    # === Step 4: 判断外盘情绪 ===
    global_mood = _assess_global_mood(all_news)
    
    # 提取关键事件
    for n in all_news:
        weight = n.get('weight', '')
        if weight in ('TOP', 'HIGH'):
            key_events.append(n.get('title', '')[:60])
    
    result = {
        'date': date_str,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'predictions': merged[:7],  # 最多7条预判（含共振）
        'global_mood': global_mood,
        'key_events': key_events[:10],
        'rule_count': len(rule_predictions),
        'ai_count': len(ai_predictions),
    }
    
    log(f"🔮 消息预判完成: {len(merged)}条叙事线 | 外盘={global_mood}", module=MODULE)
    return result


def _rule_based_prediction(news: list, global_summary: str) -> list:
    """规则匹配：扫描新闻标题中的政策关键词"""
    predictions = []
    all_text = ' '.join(n.get('title', '') + ' ' + n.get('content', '')[:50] for n in news)
    all_text += ' ' + (global_summary or '')
    
    # 统计命中的板块
    sector_hits = {}  # {板块: [触发关键词...]}
    
    for keyword, sectors in POLICY_SECTOR_MAP.items():
        if keyword in _COMMODITY_KEYWORDS:
            continue
        count = all_text.count(keyword)
        if count > 0:
            for sector in sectors:
                if sector not in sector_hits:
                    sector_hits[sector] = []
                sector_hits[sector].append(f"{keyword}(x{count})")
    
    # 按命中次数排序
    ranked = sorted(sector_hits.items(), key=lambda x: len(x[1]), reverse=True)
    
    for sector, triggers in ranked[:5]:
        # 只保留命中>=2个关键词的板块（单个关键词噪声太大）
        if len(triggers) >= 2 or any('x2' in t or 'x3' in t for t in triggers):
            predictions.append({
                'narrative': f"{sector}板块受{', '.join(t.split('(')[0] for t in triggers[:3])}催化",
                'confidence': min(8, 3 + len(triggers)),
                'sectors': [sector],
                'direction': 'bullish',
                'catalysts': triggers[:5],
                'stock_hints': [],
                'source': 'rule',
            })

    commodity_predictions = _commodity_rule_predictions(news)
    predictions.extend(commodity_predictions)
    
    # V14.1: 概念板块增强匹配
    try:
        from jaeger_concept_cache import match_narrative_to_concepts
        # 从新闻标题中提取高频词作为关键词
        import re
        words = re.findall(r'[一-鿿]{2,4}', all_text)
        freq = {}
        for w in words:
            freq[w] = freq.get(w, 0) + 1
        hot_words = [w for w, c in sorted(freq.items(), key=lambda x: -x[1])[:20]
                     if c >= 2 and w not in ('市场', '中国', '美国', '公司', '行业', '投资', '增长', '上涨', '下跌', '今日', '昨日')
                     and w not in _CONCEPT_NOISE_WORDS
                     and not any(term in w for term in _POLITICAL_DENY_WORDS)]
        concept_matches = match_narrative_to_concepts(hot_words)
        existing_sectors = {p['sectors'][0] for p in predictions if p.get('sectors')}
        for cm in concept_matches[:3]:
            cname = cm['concept']
            match_keyword = cm.get('match_keyword', '')
            if any(term in cname for term in _POLITICAL_DENY_WORDS):
                continue
            if any(term in match_keyword for term in _POLITICAL_DENY_WORDS):
                continue
            if cname not in existing_sectors and cm['stock_count'] >= 5:
                predictions.append({
                    'narrative': f"{cname}板块受「{match_keyword}」叙事催化",
                    'confidence': min(6, 2 + cm['stock_count'] // 10),
                    'sectors': [cname],
                    'direction': 'bullish',
                    'catalysts': [f"概念匹配:{match_keyword}"],
                    'stock_hints': [],
                    'source': 'concept',
                })
        if concept_matches:
            log(f"  💡 概念匹配: {', '.join(cm['concept'] for cm in concept_matches[:3])}", module=MODULE)
    except Exception as e:
        pass  # concept_cache 不可用时静默降级

    if predictions:
        log(f"  🔑 规则预判: {len(predictions)}条 ({', '.join(p['sectors'][0] for p in predictions)})",
            module=MODULE)
    
    return predictions


def _resolve_resonance_sectors(keyword: str, news: list) -> list:
    """为共振关键词映射可交易板块，并对高风险词做方向/政治过滤。"""
    if keyword in _COMMODITY_KEYWORDS:
        matched = [n for n in news if n.get('category') == 'commodity' and keyword in n.get('title', '')]
        if not matched:
            return []
        pct_values = [float(n.get('pct_chg', 0) or 0) for n in matched]
        avg_pct = sum(pct_values) / len(pct_values)
        if avg_pct <= 1.0:
            return []
    sectors = POLICY_SECTOR_MAP.get(keyword, [])
    if not sectors:
        return []
    return sectors


def _commodity_rule_predictions(news: list) -> list:
    """大宗品种只在方向足够明确时触发规则预判，避免把下跌也当成利好。"""
    definitions = [
        ('原油', ['石油', '化工', '航运']),
        ('黄金', ['黄金', '有色金属', '贵金属']),
        ('铜', ['有色金属', '铜加工', '电力设备']),
    ]
    predictions = []
    for keyword, sectors in definitions:
        matched = [n for n in news if n.get('category') == 'commodity' and keyword in n.get('title', '')]
        if not matched:
            continue
        pct_values = [float(n.get('pct_chg', 0) or 0) for n in matched]
        avg_pct = sum(pct_values) / len(pct_values)
        if avg_pct <= 1.0:
            continue
        predictions.append({
            'narrative': f"{keyword}上行带动{sectors[0]}链条催化",
            'confidence': min(8, 4 + int(abs(avg_pct))),
            'sectors': sectors[:2],
            'direction': 'bullish',
            'catalysts': [f"{keyword}{avg_pct:+.2f}%"],
            'stock_hints': [],
            'source': 'rule',
        })
    return predictions


def _ai_prediction(news: list, global_summary: str, 
                   existing: list) -> list:
    """AI 预判：让 LLM 从新闻中提取叙事线"""
    predictions = []
    
    # 准备新闻摘要 [V14.3+] 按重要性排序 + 扩大覆盖
    _cat_priority = {'policy': 5, 'global_market': 4, 'commodity': 3, 'finance_news': 2}
    raw_items = []
    for n in news:
        cat = n.get('category', '')
        title = n.get('title', '')
        if title and len(title) > 5:
            raw_items.append({
                'text': f"[{n.get('source','')}] {title[:60]}",
                'priority': _cat_priority.get(cat, 1),
                'resonance': n.get('_resonance_score', 0),
            })
    
    # 按 共振分 + 类别优先级 排序，共振新闻优先被LLM消费
    raw_items.sort(key=lambda x: (x['resonance'] * 10 + x['priority']), reverse=True)
    titles = [item['text'] for item in raw_items[:50]]  # 50条（原25条）
    
    if len(titles) < 3:
        return predictions
    
    # 已有的规则预判
    existing_desc = ""
    if existing:
        existing_desc = "\n已识别的热点(规则匹配):\n" + "\n".join(
            f"  - {p['narrative']}" for p in existing[:3])
    
    prompt = f"""你是A股市场热点预判专家。根据以下最新新闻，预判明天A股可能出现的热点板块和叙事逻辑。

最新新闻({len(titles)}条，🔥标记为多源共振高信心信号):
{chr(10).join(titles[:50])}

外盘情况:
{global_summary or '无数据'}
{existing_desc}

要求：
1. 提取2-3条最可能形成热点的叙事线
2. 每条叙事线必须有明确的催化剂（哪条新闻触发的）
3. 每条叙事线必须映射到具体A股板块
4. 不要重复已识别的热点
5. 只提取有交易价值的叙事（不要写外交/体育等无关内容）
6. 禁止输出伊朗、特朗普、古巴、委内瑞拉、伯克希尔等纯政治或泛国际事件，除非明确映射到A股行业链
7. 若没有新增高质量叙事，返回空数组

输出必须是JSON对象，格式如下：
{{
  "predictions": [
    {{
      "narrative": "叙事描述(一句话)",
      "confidence": 1,
      "sectors": ["板块1", "板块2"],
      "direction": "bullish",
      "catalysts": ["催化剂1"],
      "stock_hints": ["标的方向(如xxx龙头)"]
    }}
  ]
}}
只输出JSON，不要其他文字。"""

    raw = call_ai_news_json(prompt, timeout=60, module=MODULE)
    if not raw:
        return predictions
    
    try:
        items = _extract_ai_prediction_items(raw)
        existing_sectors = {p['sectors'][0] for p in existing if isinstance(p.get('sectors'), list) and p.get('sectors')}
        for item in items:
            item = _normalize_ai_prediction_item(item)
            if not item:
                continue
            if item['confidence'] < 5:
                continue
            if item['sectors'] and item['sectors'][0] in existing_sectors:
                continue
            item['source'] = 'ai'
            predictions.append(item)
    except Exception as e:
        log(f"  ⚠️ AI预判解析失败: {e}", module=MODULE)
    
    if predictions:
        log(f"  🤖 AI预判: {len(predictions)}条",module=MODULE)
    
    return predictions


def _extract_ai_prediction_items(raw: str) -> list:
    """尽量从本地模型的近似 JSON 输出中恢复数组。"""
    if not raw or not isinstance(raw, str):
        return []
    text = raw.strip()
    text = text.replace('```json', '').replace('```', '').strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get('predictions'), list):
            return data.get('predictions', [])
        if isinstance(data, list):
            return data
    except Exception:
        pass
    m = re.search(r'\[.*\]', text, re.DOTALL)
    if not m:
        return []
    candidate = m.group()
    attempts = [
        candidate,
        re.sub(r',\s*([}\]])', r'\1', candidate),
        candidate.replace('“', '"').replace('”', '"').replace('‘', '"').replace('’', '"'),
    ]
    for attempt in attempts:
        try:
            items = json.loads(attempt)
            return items if isinstance(items, list) else []
        except Exception:
            continue
    return []


def _normalize_ai_prediction_item(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    narrative = str(item.get('narrative', '') or '').strip()
    if not narrative or any(term in narrative for term in _POLITICAL_DENY_WORDS):
        return None
    sectors = item.get('sectors', [])
    if isinstance(sectors, str):
        sectors = [sectors]
    sectors = [str(s).strip() for s in sectors if str(s).strip()]
    if not sectors:
        return None
    if any(any(term in sector for term in _POLITICAL_DENY_WORDS) for sector in sectors):
        return None
    catalysts = item.get('catalysts', [])
    if isinstance(catalysts, str):
        catalysts = [catalysts]
    stock_hints = item.get('stock_hints', [])
    if isinstance(stock_hints, str):
        stock_hints = [stock_hints]
    try:
        confidence = int(float(item.get('confidence', 0) or 0))
    except Exception:
        confidence = 0
    direction = str(item.get('direction', 'bullish') or 'bullish').strip().lower()
    if direction not in ('bullish', 'bearish', 'neutral'):
        direction = 'bullish'
    return {
        'narrative': narrative,
        'confidence': confidence,
        'sectors': sectors[:3],
        'direction': direction,
        'catalysts': [str(c).strip() for c in catalysts if str(c).strip()][:3],
        'stock_hints': [str(s).strip() for s in stock_hints if str(s).strip()][:3],
    }


def _merge_predictions(predictions: list) -> list:
    """去重合并预判线（同板块的合并为一条）"""
    seen_sectors = set()
    merged = []
    
    # 先排序：resonance > rule > concept > ai，高 confidence 优先
    _source_priority = {'resonance': 0, 'rule': 1, 'concept': 2, 'ai': 3}
    predictions.sort(key=lambda x: (
        _source_priority.get(x.get('source', ''), 9),
        -x.get('confidence', 0)
    ))
    
    for p in predictions:
        sectors = tuple(p.get('sectors', []))
        if sectors and sectors[0] not in seen_sectors:
            seen_sectors.update(sectors)
            merged.append(p)
    
    return merged


def _assess_global_mood(news: list) -> str:
    """从外盘数据判断全球市场情绪"""
    bullish = 0
    bearish = 0
    
    for n in news:
        if n.get('category') == 'global_market':
            pct = n.get('pct_chg', 0)
            impact = n.get('impact', '')
            if '利好' in impact or '上涨' in impact:
                bullish += 1
            elif '利空' in impact or '下跌' in impact:
                bearish += 1
            elif pct and float(pct) > 0.3:
                bullish += 1
            elif pct and float(pct) < -0.3:
                bearish += 1
        
        if n.get('category') == 'commodity':
            pct = float(n.get('pct_chg', 0) or 0)
            if pct > 1:
                bullish += 0.5
            elif pct < -1:
                bearish += 0.5
    
    if bullish > bearish + 2:
        return 'bullish'
    elif bearish > bullish + 2:
        return 'bearish'
    else:
        return 'neutral'


# ══════════════════════════════════════════════
# 对外接口
# ══════════════════════════════════════════════

def run_prediction(date_str: str = None) -> dict:
    """消息预判主入口"""
    today = date_str or get_today_str()
    news_file = os.path.join(TRACK_PATH, f'overnight_news_{today}.json')
    
    news_data = safe_json_load(news_file, {})
    if not news_data or not news_data.get('news'):
        log(f"⚠️ 无隔夜新闻数据: {news_file}", module=MODULE)
        return {}
    
    result = predict_narratives(news_data)
    
    # 保存
    out_file = os.path.join(TRACK_PATH, f'news_prediction_{today}.json')
    safe_json_save(out_file, result)
    log(f"💾 预判保存: {out_file}", module=MODULE)
    
    return result


def get_prediction_context(date_str: str = None) -> str:
    """获取预判上下文（供 Brain prompt 注入）"""
    today = date_str or get_today_str()
    pred_file = os.path.join(TRACK_PATH, f'news_prediction_{today}.json')
    pred = safe_json_load(pred_file, {})
    
    if not pred or not pred.get('predictions'):
        return ''
    
    lines = [f"## 🔮 消息预判叙事（{pred.get('date', today)}）\n"]
    lines.append(f"外盘情绪: {pred.get('global_mood', 'neutral')}\n")
    
    for i, p in enumerate(pred.get('predictions', [])[:5], 1):
        conf = p.get('confidence', 0)
        sectors = ', '.join(p.get('sectors', []))
        direction = '📈' if p.get('direction') == 'bullish' else '📉'
        lines.append(
            f"{i}. {direction} **{p.get('narrative', '')}** (信心:{conf}/10)\n"
            f"   板块: {sectors}\n"
            f"   催化: {', '.join(str(c).split('(')[0] for c in p.get('catalysts', [])[:3])}\n"
        )
    
    lines.append(
        "\n⚠️ 以上为消息面事前预判，候选股若命中预判板块，说明消息面和技术面共振，可提高置信度。\n"
    )
    
    return '\n'.join(lines)


def get_prediction_sectors(date_str: str = None) -> dict:
    """获取预判热点板块列表（供 Pipeline 加分用）"""
    today = date_str or get_today_str()
    pred_file = os.path.join(TRACK_PATH, f'news_prediction_{today}.json')
    pred = safe_json_load(pred_file, {})
    
    if not pred:
        return {}
    
    # {板块名: confidence_score}
    sector_scores = {}
    for p in pred.get('predictions', []):
        conf = p.get('confidence', 0)
        for sector in p.get('sectors', []):
            if sector not in sector_scores or conf > sector_scores[sector]:
                sector_scores[sector] = conf
    
    return sector_scores


if __name__ == '__main__':
    import sys
    date = sys.argv[1] if len(sys.argv) > 1 else None
    result = run_prediction(date)
    if result:
        print(f"\n预判叙事: {len(result.get('predictions', []))}条")
        print(f"外盘情绪: {result.get('global_mood')}")
        for p in result.get('predictions', []):
            print(f"  [{p.get('source','?')}] {p.get('narrative','')} → {p.get('sectors',[])} (信心:{p.get('confidence',0)})")
