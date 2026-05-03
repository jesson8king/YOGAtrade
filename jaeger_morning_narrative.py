#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🌅 P8 — 晨间发酵推演引擎 (jaeger_morning_narrative.py)
============================================================
YOGA V13.1 新增模块

功能：
  1. 读取昨日收盘叙事报告（narrative_YYYYMMDD.json）中的逻辑线
  2. 采集隔夜消息（19:30~08:00 期间的新闻 + 外盘变动）
  3. LLM 推演：每条逻辑线是否发酵/衰减/否定
  4. 识别隔夜消息催生的全新逻辑线
  5. 产出 morning_narrative_YYYYMMDD.json + 企微推送

调度时间：08:10（在 intel.morning 08:20 之前）
依赖：jaeger_core, jaeger_narrative_engine（读取产出）
============================================================
"""

import os
import sys
import json
import datetime
import re
import traceback

# ============================================================
# 0. 环境兼容 — 导入 jaeger_core（与其它模块一致模式）
# ============================================================
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, OUTPUT_PATH, LOG_DIR,
        log, log_error, safe_json_load, safe_json_save,
        push_wechat, call_ai_chain, call_ai_chain_fast,
        get_today_str, get_config
    )
except ImportError:
    # 本地调试兜底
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
    def safe_json_save(f, d, **kw):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw): log(f"PUSH: {t}")
    def call_ai_chain(prompt, **kw): return None
    def call_ai_chain_fast(prompt, **kw): return None
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def get_config(k, d=None): return d

MODULE = 'MorningNarrative'


# ============================================================
# 1. 数据收集
# ============================================================

def _prev_trading_date(today_str: str) -> str:
    """获取前一个交易日字符串（简易版：跳过周末）"""
    dt = datetime.datetime.strptime(today_str, '%Y%m%d')
    delta = 1
    prev = dt - datetime.timedelta(days=delta)
    while prev.weekday() >= 5:  # Saturday=5, Sunday=6
        delta += 1
        prev = dt - datetime.timedelta(days=delta)
    return prev.strftime('%Y%m%d')


def gather_prev_narrative(today_str: str) -> dict:
    """读取前一交易日的叙事推演报告"""
    prev_date = _prev_trading_date(today_str)
    f = os.path.join(TRACK_PATH, f'narrative_{prev_date}.json')
    data = safe_json_load(f, {})
    if not data or data.get('parse_error'):
        log(f"⚠️ 未找到前日叙事: {f}", module=MODULE)
        return {}
    log(f"✅ 前日叙事已加载: {prev_date}", module=MODULE)
    return data


def gather_overnight_news(today_str: str) -> list:
    """
    收集隔夜新闻，数据源优先级：
    1. 今日 news_brief (晨间消息雷达 08:55 之前可能还没跑，但如果有就用)
    2. 昨日晚间 news_brief
    3. 昨日 news_sentiment (FinBERT 产出)
    """
    prev_date = _prev_trading_date(today_str)
    news = []
    
    # 今日已有的消息（如果凌晨有公告采集）
    for pattern in [f'news_brief_{today_str}.json']:
        f = os.path.join(TRACK_PATH, pattern)
        data = safe_json_load(f, None)
        if data:
            items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
            for item in (items or []):
                news.append({
                    'title': item.get('title', '')[:80],
                    'intensity': item.get('intensity', item.get('level', 'LOW')),
                    'source': item.get('source', ''),
                    'period': '今日凌晨'
                })
    
    # 昨日晚间消息
    for pattern in [f'news_brief_{prev_date}.json']:
        f = os.path.join(TRACK_PATH, pattern)
        data = safe_json_load(f, None)
        if data:
            items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
            for item in (items or []):
                news.append({
                    'title': item.get('title', '')[:80],
                    'intensity': item.get('intensity', item.get('level', 'LOW')),
                    'source': item.get('source', ''),
                    'period': '昨日晚间'
                })
    
    # 去重（按标题前30字符去重）
    seen = set()
    unique = []
    for n in news:
        key = n['title'][:30]
        if key not in seen:
            seen.add(key)
            unique.append(n)
    
    # V13.1: 增强隔夜新闻源 (jaeger_overnight_news.py 采集)
    overnight_f = os.path.join(TRACK_PATH, f"overnight_news_{today_str}.json")
    if not os.path.exists(overnight_f):
        overnight_f = os.path.join(TRACK_PATH, f"overnight_news_{prev_date}.json")
    odata = safe_json_load(overnight_f, None)
    if odata and isinstance(odata, dict):
        for n in odata.get("news", []):
            cat = n.get("category", "")
            title = n.get("title", "")
            key = title[:30]
            if key not in seen and title:
                seen.add(key)
                unique.append({
                    "title": title[:80],
                    "intensity": "HIGH" if cat in ("policy", "global_market") else "MEDIUM",
                    "source": n.get("source", ""),
                    "period": "隔夜增强",
                })
        # 外盘摘要额外注入
        gs = odata.get("global_summary", "")
        if gs:
            unique.insert(0, {
                "title": f"�� 外盘综述: {gs[:70]}",
                "intensity": "HIGH",
                "source": "全球指数",
                "period": "外盘收盘",
            })
        log(f"  📡 增强源: +{len(odata.get('news',[]))}条 (CCTV/全球/东财/新浪)", module=MODULE)

    log(f"📰 隔夜新闻(增强后): {len(unique)}条", module=MODULE)
    return unique[:60]  # 增大到60条


def gather_overnight_global(today_str: str) -> dict:
    """读取全球联动数据"""
    # 优先读今日的（盘前08:20联动已存在）
    for ds in [today_str, _prev_trading_date(today_str)]:
        f = os.path.join(TRACK_PATH, f'global_linkage_{ds}.json')
        data = safe_json_load(f, None)
        if data:
            log(f"🌍 全球联动已加载: {ds}", module=MODULE)
            return data
    return {}


def gather_overnight_finbert(today_str: str) -> dict:
    """读取前日 FinBERT 情绪存量"""
    prev_date = _prev_trading_date(today_str)
    f = os.path.join(TRACK_PATH, f'news_sentiment_{prev_date}.json')
    data = safe_json_load(f, {})
    if data:
        log(f"🧠 FinBERT 情绪基线已加载: {prev_date}", module=MODULE)
    return data


# ============================================================
# 2. Prompt 构建 + LLM 推演
# ============================================================

def build_fermentation_prompt(narrative_data: dict, overnight_news: list,
                                global_data: dict) -> str:
    """构建晨间发酵推演 prompt"""
    
    analysis = narrative_data.get('analysis', narrative_data)
    prev_date = narrative_data.get('date', '未知')
    
    # ── 逻辑线提取 ──
    logic_lines_text = []
    for nl in analysis.get('narrative_lines', []):
        line_text = f"""
逻辑线{nl.get('line_id', '?')}: {nl.get('title', '')}
  龙头: {', '.join(nl.get('leader_stocks', []))}
  相关板块: {', '.join(nl.get('related_sectors', []))}
  催化: {nl.get('catalyst', '')}
  传导链: {nl.get('transmission_chain', '')}
  持续性评分: {nl.get('sustainability_score', 0)}/10
  持续性原因: {nl.get('sustainability_reason', '')}
  机构参与: {'是' if nl.get('institutional_activity', {}).get('inst_involved') else '否'}
  操作建议: {nl.get('action_suggestion', '')}
  是否假主线套利: {'是' if nl.get('is_institutional_play') else '否'}"""
        logic_lines_text.append(line_text)
    
    verdict = analysis.get('overall_verdict', {})
    
    # ── 隔夜消息 ──
    news_text = '\n'.join([
        f"  [{n.get('period', '')}] [{n.get('intensity', 'LOW')}] {n.get('title', '')}"
        for n in overnight_news[:30]
    ]) or '  无重要消息'
    
    # ── 外盘动态 ──
    global_text = '  无数据'
    if global_data:
        summary = global_data.get('summary', '')
        signals = global_data.get('signals', [])
        parts = [f"  摘要: {summary}"] if summary else []
        for sig in signals[:5]:
            parts.append(f"  {sig.get('source', '')}: {sig.get('description', '')}")
        global_text = '\n'.join(parts) if parts else '  无显著变动'

    prompt = f"""你是 A 股市场叙事推演分析师。现在是次日开盘前，你需要基于昨日收盘后的叙事分析和隔夜新消息，推演每条逻辑线是否发生发酵效应。

## 昨日收盘叙事 ({prev_date})

总体判断: {verdict.get('verdict', '')}
核心风险: {verdict.get('key_risk', '')}
核心机会: {verdict.get('key_opportunity', '')}
操作建议: {verdict.get('operation_suggestion', '')}

### 识别的逻辑线
{''.join(logic_lines_text)}

## 隔夜新消息 (19:30 ~ 次日08:00)
{news_text}

## 外盘动态
{global_text}

## 推演任务

请严格按以下 JSON Schema 输出（不要输出任何其他内容）：

```json
{{
  "fermentation": [
    {{
      "logic_line": "逻辑线原始标题",
      "original_score": 原始持续性评分(int),
      "ferment_status": "加速发酵|继续发酵|无变化|边际衰减|逻辑否定",
      "updated_score": 调整后评分(int, 1-10),
      "overnight_catalysts": ["与此逻辑线相关的隔夜消息标题列表"],
      "reasoning": "推理依据（50字内）"
    }}
  ],
  "new_logic_lines": [
    {{
      "logic_line": "新逻辑线标题",
      "catalyst": "触发催化",
      "related_sectors": ["相关板块"],
      "initial_score": 初始评分(int, 1-10),
      "reasoning": "推理依据（50字内）"
    }}
  ],
  "morning_summary": "晨间策略总结（100字内，包含最佳操作方向和需回避方向）"
}}
```

## 推演规则
1. ferment_status 判断标准：
   - 加速发酵: 隔夜有直接利好催化（如外盘大涨、政策加码），评分 +1~+2
   - 继续发酵: 无否定消息，原有逻辑延续，评分 0~+1
   - 无变化: 无相关消息，评分不变
   - 边际衰减: 有间接利空（如全球市场走弱），评分 -1~-2
   - 逻辑否定: 核心催化被推翻（如政策转向），评分降至 1~2

2. 只有在隔夜消息中出现全新的、与已有逻辑线无关的重大催化时，才新增逻辑线
3. updated_score 必须在 1-10 之间，调整幅度不超过 ±2
4. 如果隔夜无相关消息，ferment_status = "无变化"，不要编造消息
"""

    return prompt


def parse_ferment_result(raw: str) -> dict | None:
    """解析 LLM 返回的发酵推演 JSON"""
    if not raw:
        return None
    
    # 提取 JSON 块
    json_match = re.search(r'```json\s*(\{.*?\})\s*```', raw, re.DOTALL)
    if json_match:
        raw = json_match.group(1)
    else:
        # 尝试直接查找 { ... }
        brace_match = re.search(r'\{[\s\S]*\}', raw)
        if brace_match:
            raw = brace_match.group(0)
    
    try:
        result = json.loads(raw)
        # 校验必要字段
        if 'fermentation' not in result:
            log_error(f"解析结果缺少 fermentation 字段", module=MODULE)
            return None
        return result
    except json.JSONDecodeError as e:
        log_error(f"JSON 解析失败: {e}", module=MODULE)
        return None


# ============================================================
# 3. 企微推送
# ============================================================

STATUS_ICON = {
    '加速发酵': '🔥',
    '继续发酵': '⚡',
    '无变化': '➖',
    '边际衰减': '⚠️',
    '逻辑否定': '❌',
}

def format_push(result: dict, today_str: str, base_date: str) -> str:
    """格式化企微推送内容"""
    lines = [f"📊 基于{base_date}收盘叙事 + 隔夜消息\n"]
    
    for f in result.get('fermentation', []):
        icon = STATUS_ICON.get(f.get('ferment_status', ''), '❓')
        orig = f.get('original_score', 0)
        new = f.get('updated_score', 0)
        delta = f"+{new-orig}" if new > orig else str(new - orig) if new < orig else "→"
        
        lines.append(f"{icon} **{f.get('logic_line', '')}**: {f.get('ferment_status', '')}")
        lines.append(f"   持续性 {orig}{delta}{new}/10")
        
        catalysts = f.get('overnight_catalysts', [])
        if catalysts:
            lines.append(f"   └ {'; '.join(catalysts[:2])}")
        
        lines.append(f"   {f.get('reasoning', '')}\n")
    
    # 新逻辑线
    for nl in result.get('new_logic_lines', []):
        lines.append(f"💡 **新逻辑: {nl.get('logic_line', '')}** ({nl.get('initial_score', 0)}/10)")
        lines.append(f"   └ {nl.get('catalyst', '')}")
        sectors = nl.get('related_sectors', [])
        if sectors:
            lines.append(f"   板块: {', '.join(sectors)}")
        lines.append('')
    
    # 总结
    summary = result.get('morning_summary', '')
    if summary:
        lines.append(f"🎯 **策略**: {summary}")
    
    return '\n'.join(lines)


# ============================================================
# 4. Brain 上下文接口
# ============================================================

def get_morning_narrative_context(date_str: str = None) -> str:
    """
    供 yoga_brain_v3.py 早盘决策调用，注入 prompt。
    读取 morning_narrative_YYYYMMDD.json 返回简洁文本摘要。
    """
    ds = date_str or get_today_str()
    f = os.path.join(TRACK_PATH, f'morning_narrative_{ds}.json')
    data = safe_json_load(f, {})
    if not data or not data.get('fermentation'):
        return ''
    
    lines = ['【P8 晨间发酵推演】']
    
    for f_item in data.get('fermentation', []):
        icon = STATUS_ICON.get(f_item.get('ferment_status', ''), '❓')
        lines.append(
            f"  {icon} {f_item.get('logic_line', '')}: "
            f"{f_item.get('ferment_status', '')} "
            f"({f_item.get('original_score', 0)}→{f_item.get('updated_score', 0)}/10) "
            f"| {f_item.get('reasoning', '')}"
        )
    
    for nl in data.get('new_logic_lines', []):
        lines.append(
            f"  💡 新逻辑: {nl.get('logic_line', '')} "
            f"({nl.get('initial_score', 0)}/10) | {nl.get('catalyst', '')}"
        )
    
    summary = data.get('morning_summary', '')
    if summary:
        lines.append(f"  策略: {summary}")
    
    return '\n'.join(lines)


# ============================================================
# 5. 主运行函数
# ============================================================

def run_morning_ferment(date_str: str = None, test_mode: bool = False) -> dict:
    """
    晨间发酵推演主入口。
    
    Args:
        date_str: 今日日期字符串（默认自动获取）
        test_mode: 测试模式（不推送企微）
    
    Returns:
        推演结果 dict
    """
    today = date_str or get_today_str()
    log(f"🌅 晨间发酵推演启动 | {today}", module=MODULE)
    
    # Step 1: 收集数据
    narrative_data = gather_prev_narrative(today)
    if not narrative_data:
        log("⚠️ 无前日叙事数据，跳过推演", module=MODULE)
        return {}
    
    analysis = narrative_data.get('analysis', narrative_data)
    logic_lines = analysis.get('narrative_lines', [])
    if not logic_lines:
        log("⚠️ 前日叙事无逻辑线，跳过推演", module=MODULE)
        return {}
    
    overnight_news = gather_overnight_news(today)
    global_data = gather_overnight_global(today)
    
    base_date = narrative_data.get('date', _prev_trading_date(today))
    
    log(f"📊 基础数据 | 逻辑线: {len(logic_lines)} | 隔夜新闻: {len(overnight_news)}", module=MODULE)
    
    # Step 2: 构建 prompt 并调用 LLM
    prompt = build_fermentation_prompt(narrative_data, overnight_news, global_data)
    
    log(f"🤖 调用 LLM 推演 ({len(prompt)}字)...", module=MODULE)
    raw = call_ai_chain(prompt, timeout=120, module=MODULE, label='P8-晨间发酵')
    
    if not raw:
        log_error("LLM 调用失败", module=MODULE)
        # 降级：使用快速链重试
        raw = call_ai_chain_fast(prompt, timeout=90, module=MODULE, label='P8-晨间发酵-Fast')
    
    if not raw:
        log_error("LLM 双链均失败，无法推演", module=MODULE)
        return {}
    
    # Step 3: 解析结果
    result = parse_ferment_result(raw)
    if not result:
        log_error("解析失败，保存原始响应", module=MODULE)
        result = {'parse_error': True, 'raw': raw[:2000]}
    
    # Step 4: 保存结果
    output = {
        'date': today,
        'base_narrative_date': base_date,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        **result,
    }
    
    out_file = os.path.join(TRACK_PATH, f'morning_narrative_{today}.json')
    safe_json_save(out_file, output)
    log(f"💾 保存: {out_file}", module=MODULE)
    
    # Step 5: 企微推送
    if not result.get('parse_error'):
        push_text = format_push(result, today, base_date)
        ferment_count = len(result.get('fermentation', []))
        new_count = len(result.get('new_logic_lines', []))
        title = f"🌅 晨间发酵推演 | {ferment_count}条逻辑"
        if new_count > 0:
            title += f" + {new_count}新"
        
        if not test_mode:
            push_wechat(title, push_text, module=MODULE)
        else:
            log(f"[TEST] 推送内容:\n{title}\n{push_text}", module=MODULE)
    
    log(f"✅ 晨间发酵推演完成", module=MODULE)
    return output


# ============================================================
# 6. CLI 入口
# ============================================================

if __name__ == '__main__':
    test = '--test' in sys.argv
    date = None
    for arg in sys.argv[1:]:
        if arg.isdigit() and len(arg) == 8:
            date = arg
            break
    
    result = run_morning_ferment(date_str=date, test_mode=test)
    if result and not result.get('parse_error'):
        ferment = result.get('fermentation', [])
        print(f"\n{'='*50}")
        print(f"🌅 推演完成 | {len(ferment)}条逻辑线")
        for f in ferment:
            icon = STATUS_ICON.get(f.get('ferment_status', ''), '❓')
            print(f"  {icon} {f.get('logic_line', '')}: "
                  f"{f.get('ferment_status', '')} "
                  f"({f.get('original_score', 0)}→{f.get('updated_score', 0)})")
        for nl in result.get('new_logic_lines', []):
            print(f"  💡 新: {nl.get('logic_line', '')} ({nl.get('initial_score', 0)}/10)")
        print(f"\n🎯 {result.get('morning_summary', '')}")
