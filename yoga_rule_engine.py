#!/usr/bin/env python3
"""
yoga_rule_engine.py — V17.3 确定性规则引擎
功能: 用硬数据替代AI主观评分,消除非确定性

输入: AI提取的事实 + 市场硬数据
输出: sustainability_score / action_suggestion / verdict
"""
import os, json

MODULE = "RuleEngine"
BASE_PATH = os.path.dirname(os.path.abspath(__file__))

try:
    from jaeger_core import log
except ImportError:
    def log(msg, **kw): print(msg)


def score_narrative_line(line: dict, market_ctx: dict) -> dict:
    """为单条叙事线计算确定性评分
    
    Args:
        line: AI提取的事实(龙头/催化/传导链/机构/情绪，但不含评分)
        market_ctx: 硬数据上下文(涨停数/封板率/资金流/连板等)
    
    Returns:
        dict with sustainability_score, action_suggestion 等确定性输出
    """
    score = 5.0  # 基础分(中性)
    reasons = []
    
    # ── 维度1: 资金扩散度 (±2分) ──
    cap = line.get('capital_diffusion', {})
    diff_level = str(cap.get('diffusion_level', '')).lower()
    if diff_level in ('高', 'high', '强'):
        score += 2.0
        reasons.append('扩散度高+2')
    elif diff_level in ('中', 'medium', '中等'):
        score += 0.5
    elif diff_level in ('低', 'low', '弱'):
        score -= 1.5
        reasons.append('扩散度低-1.5')
    
    # ── 维度2: 资金持续性 (±2分) ──
    persist = line.get('capital_persistence', {})
    persist_level = str(persist.get('persistence_level', '')).lower()
    if persist_level in ('强', 'high', '高'):
        score += 2.0
        reasons.append('资金持续强+2')
    elif persist_level in ('弱', 'low', '低'):
        score -= 2.0
        reasons.append('资金持续弱-2')
    
    # ── 维度3: 机构参与 (±1.5分) ──
    inst = line.get('institutional_activity', {})
    has_inst = inst.get('inst_involved', False)
    if has_inst:
        score += 1.5
        reasons.append('有机构+1.5')
    else:
        score -= 0.5
        reasons.append('无机构-0.5')
    
    # ── 维度4: 情绪健康度 (±1分) ──
    health = line.get('sentiment_health', {})
    phase = str(health.get('phase', '')).lower()
    board_rate = health.get('board_success_rate', 70)
    try:
        board_rate = float(board_rate)
    except:
        board_rate = 70
    
    if phase in ('高潮', '退潮'):
        score -= 1.0
        reasons.append(f'情绪{phase}-1')
    elif phase in ('回暖', '加速'):
        score += 1.0
        reasons.append(f'情绪{phase}+1')
    elif phase in ('冰点',):
        score += 0.5
        reasons.append('情绪冰点(反转预期)+0.5')
    
    if board_rate > 80:
        score += 0.5
    elif board_rate < 50:
        score -= 1.0
        reasons.append(f'封板率{board_rate}%偏低-1')
    
    # ── 维度5: 市场整体环境 (±1分) ──
    regime_score = market_ctx.get('regime_score', 50)
    try:
        regime_score = int(regime_score)
    except:
        regime_score = 50
    
    if regime_score >= 70:
        score += 0.5
    elif regime_score <= 30:
        score -= 1.0
        reasons.append(f'大盘弱势(regime{regime_score})-1')
    
    # ── 维度6: 龙头确认度 (±0.5分) ──
    leaders = line.get('leader_stocks', [])
    if len(leaders) >= 2:
        score += 0.5
    elif len(leaders) == 0:
        score -= 0.5
    
    # ── 维度7: 涨停原因词频(如有) ──
    # 主线板块在涨停原因中出现次数越多,得分越高
    title = line.get('title', '')
    top_reasons = market_ctx.get('top_reasons', {})
    if top_reasons and title:
        for reason, count in top_reasons.items():
            if reason in title or title in reason:
                if count >= 5:
                    score += 1.0
                    reasons.append(f'涨停原因词频{reason}={count}+1')
                elif count >= 3:
                    score += 0.5
                break
    
    # 限制范围 1-10
    score = max(1.0, min(10.0, round(score, 1)))
    
    # ── 确定性操作建议 ──
    if score >= 7:
        action = "可追 + 关注龙头回调低吸机会，轻仓试错"
    elif score >= 5:
        action = "观望 + 等待更明确的资金确认信号"
    else:
        action = "回避 + 短线不参与，等待情绪修复"
    
    return {
        'sustainability_score': score,
        'sustainability_reason': '; '.join(reasons) if reasons else '综合评估中性',
        'action_suggestion': action,
        'rule_engine_version': 'V1.0',
    }


def score_overall_verdict(scored_lines: list, market_ctx: dict) -> dict:
    """确定性判断主线(基于已评分的叙事线)
    
    规则:
    - 最高分>=7 且 有机构参与 → 真主线
    - 最高分>=5 且 <7 → 假主线套利
    - 最高分<5 → 无主线混沌
    """
    if not scored_lines:
        return {
            'has_real_mainline': False,
            'verdict': '无主线混沌',
            'key_risk': '数据不足',
            'key_opportunity': '无',
            'operation_suggestion': '观望等待',
        }
    
    max_score = max(l.get('sustainability_score', 0) for l in scored_lines)
    best_line = max(scored_lines, key=lambda x: x.get('sustainability_score', 0))
    
    # 检查最高分线是否有机构
    has_inst = best_line.get('institutional_activity', {}).get('inst_involved', False)
    
    regime_score = market_ctx.get('regime_score', 50)
    try:
        regime_score = int(regime_score)
    except:
        regime_score = 50
    
    if max_score >= 7 and has_inst:
        verdict = '真主线行情'
        has_mainline = True
    elif max_score >= 7 and not has_inst:
        verdict = '真主线行情(无机构确认,谨慎)'
        has_mainline = True
    elif max_score >= 5:
        verdict = '假主线套利'
        has_mainline = False
    else:
        verdict = '无主线混沌'
        has_mainline = False
    
    # 风险/机会
    if regime_score <= 30:
        risk = f"大盘极弱(regime={regime_score}),系统性下跌风险"
    elif max_score <= 4:
        risk = "市场缺乏持续性主线,情绪衰竭"
    else:
        risk = f"情绪指标偏高,短期有获利回吐风险" if max_score >= 7 else "主线持续性有待确认"
    
    opp = best_line.get('title', '无') if has_mainline else '暂无明确机会'
    
    if has_mainline and regime_score >= 50:
        suggestion = f"主线明确({best_line.get('title','')}),关注龙头低吸机会"
    elif has_mainline:
        suggestion = f"有主线但大盘偏弱,轻仓参与"
    else:
        suggestion = "无明确主线,控制仓位,等待方向明朗"
    
    return {
        'has_real_mainline': has_mainline,
        'verdict': verdict,
        'key_risk': risk,
        'key_opportunity': opp,
        'operation_suggestion': suggestion,
        'rule_engine_version': 'V1.0',
        'max_line_score': max_score,
    }


def apply_rule_engine(ai_analysis: dict, market_ctx: dict) -> dict:
    """主入口: 对AI分析结果应用规则引擎
    
    替换AI的主观评分,保留AI的事实提取
    """
    if not ai_analysis or not isinstance(ai_analysis, dict):
        return ai_analysis
    
    lines = ai_analysis.get('narrative_lines', [])
    
    # 对每条叙事线计算确定性评分
    for line in lines:
        rule_scores = score_narrative_line(line, market_ctx)
        # 覆盖AI的主观评分,保留AI的事实
        line['sustainability_score'] = rule_scores['sustainability_score']
        line['sustainability_reason'] = rule_scores['sustainability_reason']
        line['action_suggestion'] = rule_scores['action_suggestion']
        line['_rule_engine'] = True  # 标记:此评分来自规则引擎
    
    # 重新计算总判断
    ai_analysis['overall_verdict'] = score_overall_verdict(lines, market_ctx)
    ai_analysis['_rule_engine_applied'] = True
    
    log(f"  ✅ [RuleEngine] 已替换AI评分 → {len(lines)}条线确定性评分", module=MODULE)
    
    return ai_analysis
