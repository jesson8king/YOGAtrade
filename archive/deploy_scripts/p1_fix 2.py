#!/usr/bin/env python3
"""
P1 重大改进部署脚本
1. AI共识机制: call_narrative_ai → call_narrative_ai_consensus (跑3次取多数票)
2. 规则引擎: AI只提取事实 → 规则引擎确定性计算评分

架构变化:
  旧: Data → AI(事实+评分+建议) → 推送
  新: Data → AI×3(仅事实) → 多数票合并 → 规则引擎(确定性评分) → 推送
"""
import py_compile, os, json, shutil, time

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"

# ============================================================
# Step 1: 创建规则引擎 yoga_rule_engine.py
# ============================================================
print("━━━ Step 1: 创建规则引擎 ━━━")

rule_engine_code = '''#!/usr/bin/env python3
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
'''

rule_fp = os.path.join(BASE, "yoga_rule_engine.py")
with open(rule_fp, 'w') as f:
    f.write(rule_engine_code)

try:
    py_compile.compile(rule_fp, doraise=True)
    print("  ✅ yoga_rule_engine.py 创建成功")
except py_compile.PyCompileError as e:
    print(f"  ❌ 规则引擎语法错误: {e}")

# ============================================================
# Step 2: 修改 call_narrative_ai → 加入共识机制
# ============================================================
print("\n━━━ Step 2: AI共识机制 + 规则引擎集成 ━━━")

fp = os.path.join(BASE, "jaeger_narrative_engine.py")
# 备份
shutil.copy2(fp, fp + f".bak_{time.strftime('%Y%m%d_%H%M')}")
with open(fp, 'r') as f:
    content = f.read()

# 替换 call_narrative_ai 函数
old_call = '''def call_narrative_ai(prompt: str) -> dict | None:
    """调用 AI，优先 Qwen-Thinking，降级 Qwen-Max，再降 DeepSeek"""

    result_text = None

    # 优先: Qwen3-Thinking
    try:
        from jaeger_core import call_qwen_thinking
        result_text = call_qwen_thinking(prompt, timeout=180, module='Narrative', budget=16384)
        if result_text:
            log("  ✅ Qwen3-Thinking 推演完成", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ Qwen3-Thinking: {e}", module=MODULE)

    # 降级1: Qwen-Max
    if not result_text:
        try:
            result_text = call_qwen(prompt, timeout=120, module='Narrative')
            if result_text:
                log("  ✅ Qwen-Max 推演完成", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ Qwen-Max: {e}", module=MODULE)

    # 降级2: DeepSeek
    if not result_text:
        try:
            import requests
            DEEPSEEK_KEY = 'sk-efb8465efb9c4cb39028cbdfbb8b25cd'
            headers = {'Authorization': f'Bearer {DEEPSEEK_KEY}', 'Content-Type': 'application/json'}
            payload = {
                'model': 'deepseek-reasoner',
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': 8192,
            }
            resp = requests.post('https://api.deepseek.com/chat/completions',
                                 json=payload, headers=headers, timeout=180)
            if resp.status_code == 200:
                result_text = resp.json()['choices'][0]['message']['content']
                log("  ✅ DeepSeek 推演完成", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ DeepSeek: {e}", module=MODULE)

    if not result_text:
        log("  ❌ 所有 AI 调用失败", module=MODULE)
        return None

    # 解析 JSON
    try:
        clean = result_text.strip()
        if '```json' in clean:
            clean = clean.split('```json', 1)[1]
        if '```' in clean:
            clean = clean.split('```')[0]
        clean = clean.strip()
        return json.loads(clean)
    except json.JSONDecodeError as e:
        log(f"  ⚠️ JSON 解析失败: {e}", module=MODULE)
        log(f"  原始输出前500字: {result_text[:500]}", module=MODULE)
        return {'raw_text': result_text, 'parse_error': str(e)}'''

new_call = '''def _single_ai_call(prompt: str) -> str | None:
    """单次AI调用(降级链: Qwen3-Thinking → Qwen-Max → DeepSeek)"""
    # 优先: Qwen3-Thinking
    try:
        from jaeger_core import call_qwen_thinking
        result = call_qwen_thinking(prompt, timeout=180, module='Narrative', budget=16384)
        if result:
            return result
    except Exception as e:
        log(f"  ⚠️ Qwen3-Thinking: {e}", module=MODULE)

    # 降级1: Qwen-Max
    try:
        result = call_qwen(prompt, timeout=120, module='Narrative')
        if result:
            return result
    except Exception as e:
        log(f"  ⚠️ Qwen-Max: {e}", module=MODULE)

    # 降级2: DeepSeek
    try:
        import requests
        DEEPSEEK_KEY = 'sk-efb8465efb9c4cb39028cbdfbb8b25cd'
        headers = {'Authorization': f'Bearer {DEEPSEEK_KEY}', 'Content-Type': 'application/json'}
        payload = {
            'model': 'deepseek-reasoner',
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': 8192,
        }
        resp = requests.post('https://api.deepseek.com/chat/completions',
                             json=payload, headers=headers, timeout=180)
        if resp.status_code == 200:
            return resp.json()['choices'][0]['message']['content']
    except Exception as e:
        log(f"  ⚠️ DeepSeek: {e}", module=MODULE)
    return None


def _parse_ai_json(text: str) -> dict | None:
    """解析AI返回的JSON"""
    if not text:
        return None
    try:
        clean = text.strip()
        if '```json' in clean:
            clean = clean.split('```json', 1)[1]
        if '```' in clean:
            clean = clean.split('```')[0]
        clean = clean.strip()
        return json.loads(clean)
    except json.JSONDecodeError:
        return None


def _merge_consensus(results: list) -> dict:
    """合并多次AI结果 — 多数票共识
    
    策略:
    - 叙事线标题: 取出现最多的标题集合
    - 事实字段(龙头/催化/传导链): 取并集
    - 机构参与: 多数票
    - 扩散度/持续性: 多数票
    """
    if len(results) == 1:
        return results[0]
    
    log(f"  🗳️ [共识机制] {len(results)}次AI结果合并...", module=MODULE)
    
    # 使用第一个结果作为基础
    base = results[0]
    
    # 合并 narrative_lines
    base_lines = base.get('narrative_lines', [])
    for line in base_lines:
        title = line.get('title', '')
        
        # 收集其他结果中同标题的线
        matching = []
        for other in results[1:]:
            for other_line in other.get('narrative_lines', []):
                # 模糊匹配标题(至少有3个共同汉字)
                common = sum(1 for c in title if c in other_line.get('title', '') and len(c.encode('utf-8')) > 1)
                if common >= 3:
                    matching.append(other_line)
                    break
        
        if matching:
            # 合并龙头股(取并集)
            all_leaders = set(line.get('leader_stocks', []))
            for m in matching:
                all_leaders.update(m.get('leader_stocks', []))
            line['leader_stocks'] = list(all_leaders)[:5]
            
            # 扩散度/持续性: 多数票
            for field in ['capital_diffusion', 'capital_persistence']:
                levels = [line.get(field, {}).get('diffusion_level', '') or line.get(field, {}).get('persistence_level', '')]
                for m in matching:
                    levels.append(m.get(field, {}).get('diffusion_level', '') or m.get(field, {}).get('persistence_level', ''))
                levels = [l for l in levels if l]
                if levels:
                    from collections import Counter
                    most_common = Counter(levels).most_common(1)[0][0]
                    if field == 'capital_diffusion':
                        line.setdefault(field, {})['diffusion_level'] = most_common
                    else:
                        line.setdefault(field, {})['persistence_level'] = most_common
            
            # 机构参与: 多数票
            inst_votes = [line.get('institutional_activity', {}).get('inst_involved', False)]
            for m in matching:
                inst_votes.append(m.get('institutional_activity', {}).get('inst_involved', False))
            line.setdefault('institutional_activity', {})['inst_involved'] = sum(inst_votes) > len(inst_votes) / 2
            
            log(f"    {title}: {len(matching)+1}/{len(results)}次一致", module=MODULE)
    
    # market_overview: 使用最长的(通常最详细)
    overviews = [r.get('market_overview', '') for r in results]
    base['market_overview'] = max(overviews, key=len) if overviews else ''
    
    base['_consensus_count'] = len(results)
    return base


def call_narrative_ai(prompt: str) -> dict | None:
    """[V17.3-P1] AI共识机制: 跑多次取多数票,然后用规则引擎替代评分
    
    流程: AI×N(仅事实) → 共识合并 → 规则引擎(确定性评分)
    """
    log("  🗳️ [P1共识] AI共识机制启动 (最多3次调用)...", module=MODULE)
    
    results = []
    MAX_CALLS = 2  # 先用2次(节省成本),如结果一致则不需要第3次
    
    for i in range(MAX_CALLS):
        log(f"  🗳️ [P1共识] 第{i+1}次AI调用...", module=MODULE)
        text = _single_ai_call(prompt)
        parsed = _parse_ai_json(text)
        if parsed and not parsed.get('parse_error'):
            results.append(parsed)
        else:
            log(f"  ⚠️ 第{i+1}次解析失败", module=MODULE)
            if text:
                results.append({'raw_text': text, 'parse_error': True})
    
    # 过滤有效结果
    valid = [r for r in results if not r.get('parse_error')]
    
    if not valid:
        log("  ❌ 所有AI调用均解析失败", module=MODULE)
        if results:
            return results[0]  # 返回原始文本
        return None
    
    # 如果2次结果的主线判断不一致,追加第3次
    if len(valid) >= 2:
        v1 = valid[0].get('overall_verdict', {}).get('verdict', '')
        v2 = valid[1].get('overall_verdict', {}).get('verdict', '')
        if v1 != v2:
            log(f"  🗳️ [P1共识] 2次不一致({v1} vs {v2}), 追加第3次...", module=MODULE)
            text = _single_ai_call(prompt)
            parsed = _parse_ai_json(text)
            if parsed and not parsed.get('parse_error'):
                valid.append(parsed)
    
    # 合并共识
    if len(valid) == 1:
        merged = valid[0]
        log("  🗳️ [P1共识] 仅1个有效结果, 跳过合并", module=MODULE)
    else:
        merged = _merge_consensus(valid)
        log(f"  ✅ [P1共识] {len(valid)}次结果已合并", module=MODULE)
    
    return merged'''

if old_call in content:
    content = content.replace(old_call, new_call)
    print("  ✅ call_narrative_ai 替换为共识机制版本")
else:
    print("  ⚠️ call_narrative_ai标记未找到")

# ============================================================
# Step 3: 在 run_narrative 中集成规则引擎
# ============================================================
print("\n━━━ Step 3: 集成规则引擎 ━━━")

# 在 AI 调用后、保存前，插入规则引擎
old_save = '''    if not analysis:
        log("❌ AI 推演失败", module=MODULE)
        return {'error': 'AI调用失败'}

    # 5. 保存'''

new_save = '''    if not analysis:
        log("❌ AI 推演失败", module=MODULE)
        return {'error': 'AI调用失败'}

    # 4.5 [V17.3-P1] 规则引擎: 用硬数据替代AI主观评分
    try:
        from yoga_rule_engine import apply_rule_engine
        market_ctx = {
            'regime_score': regime_data.get('score', 50),
            'limit_up_count': limit_data.get('limit_up_count', 0),
            'broken_board_count': limit_data.get('broken_board_count', 0),
            'max_board_height': limit_data.get('max_board_height', 0),
            'inst_count': len(lhb_data.get('institutional_buys', [])),
            'top_reasons': limit_data.get('top_reasons', {}),
        }
        analysis = apply_rule_engine(analysis, market_ctx)
        log("  ✅ [P1] 规则引擎已替换AI评分(确定性输出)", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ [P1] 规则引擎失败(保留AI原始评分): {e}", module=MODULE)

    # 5. 保存'''

if old_save in content:
    content = content.replace(old_save, new_save)
    print("  ✅ 规则引擎注入到 run_narrative 流程")
else:
    print("  ⚠️ 规则引擎注入点未找到")

with open(fp, 'w') as f:
    f.write(content)

# ============================================================
# Step 4: 语法验证
# ============================================================
print("\n━━━ Step 4: 语法验证 ━━━")

for fp_check in [
    os.path.join(BASE, "yoga_rule_engine.py"),
    os.path.join(BASE, "jaeger_narrative_engine.py"),
]:
    name = os.path.basename(fp_check)
    try:
        py_compile.compile(fp_check, doraise=True)
        print(f"  ✅ {name}")
    except py_compile.PyCompileError as e:
        print(f"  ❌ {name}: {e}")

print("\n━━━ P1 部署完成 ━━━")
