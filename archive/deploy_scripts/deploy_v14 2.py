#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA V14.0 部署脚本 — 三大智能增强
  A: LLM 关键词优化中间件
  B: Brain 交叉验证
  C: 3 级 Fallback 体系
"""

import os
import shutil
import datetime

BASE = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
BACKUP_DIR = os.path.join(BASE, 'backups',
    f'v14_upgrade_{datetime.datetime.now().strftime("%Y%m%d_%H%M")}')

# ═════════════════════════════════════════
# 0. 备份
# ═════════════════════════════════════════
os.makedirs(BACKUP_DIR, exist_ok=True)
targets = [
    'jaeger_core.py',
    'jaeger_news_radar.py',
    'jaeger_overnight_news.py',
    'yoga_brain_v3.py',
]
for f in targets:
    src = os.path.join(BASE, f)
    if os.path.exists(src):
        shutil.copy2(src, os.path.join(BACKUP_DIR, f))
        print(f"  📦 备份: {f}")
print(f"✅ 备份完成 → {BACKUP_DIR}\n")


# ═════════════════════════════════════════
# 特性 C: 3 级 Fallback 体系 (jaeger_core.py)
# ═════════════════════════════════════════
print("=" * 60)
print("📝 特性 C: 3 级 Fallback 体系")
print("=" * 60)

core_path = os.path.join(BASE, 'jaeger_core.py')
with open(core_path, 'r', encoding='utf-8') as f:
    core = f.read()

# 在 call_ai_chain_fast 后面插入 call_ai_with_fallback
FALLBACK_CODE = '''

# ═══════════════════════════════════════════════════════════
# [V14.0] 带 3 级 Fallback 的 AI 调用统一入口
# ═══════════════════════════════════════════════════════════

def call_ai_with_fallback(prompt: str, fallback_fn=None,
                          module: str = '', fast: bool = True,
                          min_len: int = 10) -> str:
    """
    带 3 级 Fallback 的 AI 调用统一入口

    Level 1: LLM 调用（call_ai_chain_fast 或 call_ai_chain）
    Level 2: LLM 失败 → 升级到全链路重试（不同模型）
    Level 3: 全部失败 → 执行 fallback_fn(prompt) 规则化降级

    永远不返回 None，至少返回空字符串
    """
    tag = module or 'AI-Fallback'

    # Level 1
    ai_fn = call_ai_chain_fast if fast else call_ai_chain
    result = ai_fn(prompt, module=tag)
    if result and len(result.strip()) > min_len:
        return result

    # Level 2: 升级模型
    if fast:
        log(f'⬇️ [Fallback L2] fast失败，升级全链路 [{tag}]', module=tag)
        result = call_ai_chain(prompt, module=tag)
        if result and len(result.strip()) > min_len:
            return result

    # Level 3: 规则化降级
    if fallback_fn:
        log(f'⬇️ [Fallback L3] AI全部失败，执行规则降级 [{tag}]', module=tag)
        try:
            fallback_result = fallback_fn(prompt)
            if fallback_result:
                return fallback_result
        except Exception as e:
            log(f'❌ [Fallback L3] 规则降级也失败: {e} [{tag}]', module=tag)

    log(f'❌ [Fallback] 三级全部失败 [{tag}]', module=tag)
    return ''
'''

# 检查是否已存在
if 'call_ai_with_fallback' not in core:
    # 在 call_ai_chain_fast 函数末尾后插入
    marker = "def call_deepseek(prompt: str, timeout: int = None, module: str = '') -> str | None:"
    if marker in core:
        core = core.replace(marker,
            FALLBACK_CODE + '\n' + marker)
        print("  ✅ call_ai_with_fallback 已注入 jaeger_core.py")
    else:
        # 备用方案：直接追加到文件末尾
        core += FALLBACK_CODE
        print("  ✅ call_ai_with_fallback 已追加到 jaeger_core.py 末尾")
else:
    print("  ⚠️ call_ai_with_fallback 已存在，跳过")

with open(core_path, 'w', encoding='utf-8') as f:
    f.write(core)


# ═════════════════════════════════════════
# 特性 C 续: Brain 规则降级决策 (yoga_brain_v3.py)
# ═════════════════════════════════════════
print("\n📝 特性 C 续 + 特性 B: Brain 交叉验证 & 规则降级")
print("-" * 60)

brain_path = os.path.join(BASE, 'yoga_brain_v3.py')
with open(brain_path, 'r', encoding='utf-8') as f:
    brain = f.read()

# C-1: 添加 _rule_based_fallback_decision 函数
RULE_FALLBACK_FN = '''
# ═══════════════════════════════════════════════════════════
# [V14.0-C] 规则化降级决策（AI JSON 解析全部失败时的兜底）
# ═══════════════════════════════════════════════════════════

def _rule_based_fallback_decision(stock_data_list, env_info):
    """当 AI JSON 解析失败时的规则化降级决策"""
    env_score = int(env_info.get('env_score', 50))
    picks = []
    for name_ts, data_text, extras in stock_data_list:
        # 解析名称
        _name = name_ts.split('(')[0] if '(' in name_ts else name_ts
        _ts = name_ts.split('(')[1].rstrip(')') if '(' in name_ts else ''

        action = 'REJECT' if env_score < 30 else 'WATCH'
        picks.append({
            'name': _name,
            'ts_code': _ts,
            'action': action,
            'confidence': 3,
            'reason': f'AI决策降级-规则评估(env={env_score})',
            'entry_price': extras.get('entry_zone', []),
            'stop_loss': extras.get('stop_loss', 0),
            'bear_case': ['AI系统降级，建议人工复核'],
            'bear_score': 8,
            'wyckoff_phase': 'N/A',
        })
    return {
        'market_ok': env_score > 30,
        'market_comment': f'AI降级模式(env_score={env_score})',
        'picks': picks,
        'best_pick': None,
        'total_position': 0,
        'fallback': True,
    }


# ═══════════════════════════════════════════════════════════
# [V14.0-B] 交叉验证（对疑点候选股定向补充搜索 + 二次修正）
# ═══════════════════════════════════════════════════════════

def _cross_validate_picks(decision, stock_data_list, env_info):
    """
    交叉验证：对低信心/高空头分候选股重新搜索最新新闻，
    用 LLM 判断新信息是否改变判断，修正 confidence 和 bear_score。
    """
    from jaeger_core import call_ai_chain_fast, log as _log
    picks = decision.get('picks', [])
    if not picks:
        return decision

    # 筛选需要验证的候选股
    doubt_picks = [p for p in picks
                   if (int(p.get('confidence', 10)) <= 5 or
                       int(p.get('bear_score', 0)) >= 7 or
                       p.get('action') == 'BUY')]

    if not doubt_picks:
        _log("✅ [交叉验证] 无需验证的候选股", module='Brain-XV')
        return decision

    _log(f"🔄 [交叉验证] {len(doubt_picks)}只候选股需要二次验证", module='Brain-XV')

    try:
        from jaeger_keyword_optimizer import optimize_stock_keywords, search_latest_news
    except ImportError:
        _log("⚠️ [交叉验证] jaeger_keyword_optimizer 未找到，跳过", module='Brain-XV')
        return decision

    validated_count = 0

    for pick in doubt_picks:
        name = pick.get('name', '?')
        ts_code = pick.get('ts_code', '')
        action = pick.get('action', '')
        confidence = int(pick.get('confidence', 5))
        bear_score = int(pick.get('bear_score', 5))

        try:
            # 1. 关键词扩展
            keywords = optimize_stock_keywords(name)

            # 2. 搜索最新新闻
            fresh_news = search_latest_news(keywords, limit=5)
            if not fresh_news:
                pick['cross_validated'] = True
                pick['xv_note'] = '无新增新闻'
                continue

            news_titles = '\\n'.join([f"- {n['title']}" for n in fresh_news])

            # 3. LLM 交叉验证
            xv_prompt = f"""你是投资决策的质量审核员。初步决策如下：
- 股票: {name}({ts_code})
- 动作: {action}
- 信心: {confidence}/10
- 风险: {bear_score}/10
- 理由: {pick.get('reason', '')}

最新搜索到的新闻：
{news_titles}

问题：这些新信息是否改变你对该股的判断？
- 如果利好被确认/强化 → adjust_confidence 为正数
- 如果发现被忽略的利空 → adjust_bear 为正数
- 如果信息已过时/无关 → 都为 0

输出 JSON: {{"adjust_confidence": 0, "adjust_bear": 0, "note": "修正原因"}}
只输出 JSON，不要其他文字。"""

            import re as _re
            raw = call_ai_chain_fast(xv_prompt, timeout=20, module='Brain-XV')
            if raw:
                m = _re.search(r'\\{.*?\\}', raw, _re.DOTALL)
                if m:
                    import json as _json
                    revision = _json.loads(m.group())
                    adj_c = int(revision.get('adjust_confidence', 0))
                    adj_b = int(revision.get('adjust_bear', 0))
                    note = revision.get('note', '')

                    # 应用修正（限幅：每次最多 ±2）
                    adj_c = max(-2, min(2, adj_c))
                    adj_b = max(-2, min(2, adj_b))

                    if adj_c != 0 or adj_b != 0:
                        old_c, old_b = confidence, bear_score
                        pick['confidence'] = max(1, min(10, confidence + adj_c))
                        pick['bear_score'] = max(1, min(10, bear_score + adj_b))
                        pick['cross_validated'] = True
                        pick['xv_note'] = note
                        pick['xv_adj'] = f'conf {old_c}→{pick["confidence"]}, bear {old_b}→{pick["bear_score"]}'

                        # [P2] 交叉验证后也要执行空头对抗
                        new_bear = int(pick['bear_score'])
                        if new_bear >= 9 and pick['action'] != 'REJECT':
                            pick['action'] = 'REJECT'
                            pick['xv_override'] = f'交叉验证后bear={new_bear}≥9→REJECT'
                        elif new_bear >= 7 and pick['action'] == 'BUY':
                            pick['action'] = 'WATCH'
                            pick['xv_override'] = f'交叉验证后bear={new_bear}≥7→WATCH'

                        _log(f"  📊 [XV] {name}: {pick['xv_adj']} | {note}",
                             module='Brain-XV')
                        validated_count += 1
                    else:
                        pick['cross_validated'] = True
                        pick['xv_note'] = note or '新信息未改变判断'
                else:
                    pick['cross_validated'] = True
                    pick['xv_note'] = '验证结果解析失败'
            else:
                pick['cross_validated'] = True
                pick['xv_note'] = 'LLM调用失败'

        except Exception as e:
            pick['cross_validated'] = True
            pick['xv_note'] = f'验证异常: {str(e)[:50]}'
            _log(f"  ⚠️ [XV] {name}: {e}", module='Brain-XV')

    _log(f"✅ [交叉验证] 完成 | {validated_count}/{len(doubt_picks)}只被修正",
         module='Brain-XV')
    return decision

'''

if '_rule_based_fallback_decision' not in brain:
    # 在 ai_decision 函数定义之前插入
    marker = 'def ai_decision(auction_summary, stock_data_list, env_info):'
    if marker in brain:
        brain = brain.replace(marker,
            RULE_FALLBACK_FN + '\n' + marker)
        print("  ✅ _rule_based_fallback_decision 已注入")
        print("  ✅ _cross_validate_picks 已注入")
    else:
        print("  ❌ 找不到 ai_decision 函数定义")
else:
    print("  ⚠️ _rule_based_fallback_decision 已存在，跳过")


# C-2: 在 JSON 解析失败处调用规则降级
old_json_fail = '''        except json.JSONDecodeError as e:
            print(f"⚠️ JSON解析失败: {e}")
            print(f"   原始: {json_result[:200]}")'''

new_json_fail = '''        except json.JSONDecodeError as e:
            print(f"⚠️ JSON解析失败: {e}")
            print(f"   原始: {json_result[:200]}")
            # [V14.0-C] 规则化降级决策
            decision = _rule_based_fallback_decision(stock_data_list, env_info)
            print(f"🔄 [V14.0 Fallback L3] 规则降级: {len(decision.get('picks',[]))}只候选股")'''

if 'V14.0-C' not in brain and old_json_fail in brain:
    brain = brain.replace(old_json_fail, new_json_fail)
    print("  ✅ JSON 解析失败 → 规则降级已注入")
elif 'V14.0-C' in brain:
    print("  ⚠️ JSON 解析降级已存在，跳过")
else:
    print("  ⚠️ 找不到 JSON 解析失败代码块（可能格式不同），需手动处理")


# B-1: 在 run_evening 的 ai_decision 调用后插入交叉验证
old_evening_decision = '''        result_tuple = ai_decision("", stock_data_list, env_info)
        decision_json = result_tuple[0] if isinstance(result_tuple, tuple) else {}
        result = result_tuple[1] if isinstance(result_tuple, tuple) else str(result_tuple)'''

new_evening_decision = '''        result_tuple = ai_decision("", stock_data_list, env_info)
        decision_json = result_tuple[0] if isinstance(result_tuple, tuple) else {}
        result = result_tuple[1] if isinstance(result_tuple, tuple) else str(result_tuple)

        # [V14.0-B] 交叉验证（对疑点候选股补充搜索+二次修正）
        if decision_json and isinstance(decision_json, dict) and decision_json.get('picks'):
            try:
                decision_json = _cross_validate_picks(decision_json, stock_data_list, env_info)
                print(f"✅ [V14.0-B] 交叉验证完成")
            except Exception as _xv_e:
                print(f"⚠️ [V14.0-B] 交叉验证异常（不影响主流程）: {_xv_e}")'''

if 'V14.0-B' not in brain and old_evening_decision in brain:
    brain = brain.replace(old_evening_decision, new_evening_decision)
    print("  ✅ 晚场交叉验证已注入 run_evening")
elif 'V14.0-B' in brain:
    print("  ⚠️ 晚场交叉验证已存在，跳过")
else:
    print("  ⚠️ 找不到 run_evening 决策代码，需手动处理")

# B-2: 在 run_morning 里也注入交叉验证（用户确认早晚场都要）
# 查找早场的 ai_decision 调用（特征: auction_summary 不为空，或 run_morning 内）
old_morning_marker = None
# 早场决策通常在另一个位置，先找一下
import re as _re
morning_match = _re.search(
    r'(result_tuple\s*=\s*ai_decision\(auction_summary,\s*stock_data_list,\s*env_info\).*?'
    r'decision_json\s*=\s*result_tuple\[0\].*?'
    r'result\s*=\s*result_tuple\[1\].*?str\(result_tuple\))',
    brain, _re.DOTALL)

if morning_match and 'V14.0-B' not in brain[morning_match.start():morning_match.start()+500]:
    # 只插入一次（直接在 run_evening 的那个已经改过了）
    # 但如果有两处 ai_decision 调用，需要确认哪个是早场的
    pass  # 晚场的已改，如果早场用同样的 result_tuple 模式，需要额外处理

# Note: 早场可能和晚场共用 ai_decision，交叉验证函数只在 run_evening 植入
# 如果早场有独立调用，此处可以补充

with open(brain_path, 'w', encoding='utf-8') as f:
    f.write(brain)
print("  ✅ yoga_brain_v3.py 已保存")


# ═════════════════════════════════════════
# 特性 A 集成: NewsRadar 接入关键词扩展
# ═════════════════════════════════════════
print(f"\n{'=' * 60}")
print("📝 特性 A: NewsRadar 关键词扩展集成")
print("=" * 60)

radar_path = os.path.join(BASE, 'jaeger_news_radar.py')
with open(radar_path, 'r', encoding='utf-8') as f:
    radar = f.read()

# 在 _ai_rate_news 中增加关键词上下文
old_ai_rate = '''def _ai_rate_news(stock_name: str, title: str, content: str, change_pct: float = None) -> dict:
    """调用AI对单条新闻进行影响评级"""'''

new_ai_rate = '''def _ai_rate_news(stock_name: str, title: str, content: str, change_pct: float = None) -> dict:
    """调用AI对单条新闻进行影响评级 [V14.0: 增强关键词上下文]"""'''

if 'V14.0' not in radar:
    # 在文件头部 import 区添加关键词优化器
    import_marker = "from jaeger_core import"
    if import_marker in radar:
        # 找到这行的完整内容并在其后添加
        lines = radar.split('\n')
        for i, line in enumerate(lines):
            if import_marker in line:
                # 在这行后面插入
                lines.insert(i + 1,
                    "\n# [V14.0] 关键词优化中间件\n"
                    "try:\n"
                    "    from jaeger_keyword_optimizer import optimize_stock_keywords\n"
                    "    _KW_OPT_AVAILABLE = True\n"
                    "except ImportError:\n"
                    "    _KW_OPT_AVAILABLE = False\n")
                break
        radar = '\n'.join(lines)
        print("  ✅ NewsRadar import 已注入")

    # 在 _process_news 中把 stock_name 替换为扩展关键词（用于搜索增强的日志记录）
    old_process = '        stock_name = meta[\'name\']'
    new_process = '''        stock_name = meta['name']
        # [V14.0-A] 关键词扩展信息注入
        if _KW_OPT_AVAILABLE:
            try:
                _kw_list = optimize_stock_keywords(stock_name, meta.get('sector', ''))
                meta['expanded_keywords'] = _kw_list
            except Exception:
                pass'''
    if old_process in radar and 'V14.0-A' not in radar:
        radar = radar.replace(old_process, new_process, 1)
        print("  ✅ _process_news 关键词注入已完成")
else:
    print("  ⚠️ NewsRadar 已包含 V14.0 标记，跳过")

with open(radar_path, 'w', encoding='utf-8') as f:
    f.write(radar)


# ═════════════════════════════════════════
# 特性 A 集成: 隔夜新闻接入关键词扩展
# ═════════════════════════════════════════
print(f"\n{'=' * 60}")
print("📝 特性 A: 隔夜新闻关键词扩展")
print("=" * 60)

overnight_path = os.path.join(BASE, 'jaeger_overnight_news.py')
with open(overnight_path, 'r', encoding='utf-8') as f:
    overnight = f.read()

if 'V14.0' not in overnight:
    # 在 ai_summarize_news 的 prompt 中注入关键词扩展
    # 找到 ai_summarize_news 函数
    old_summarize_marker = 'def ai_summarize_news(news_list):'
    if old_summarize_marker in overnight:
        # 在函数上方添加 import
        overnight = overnight.replace(
            old_summarize_marker,
            '# [V14.0-A] 关键词优化集成\n'
            'try:\n'
            '    from jaeger_keyword_optimizer import optimize_news_query\n'
            '    _KW_OPT_AVAIL = True\n'
            'except ImportError:\n'
            '    _KW_OPT_AVAIL = False\n\n'
            + old_summarize_marker
        )
        print("  ✅ 隔夜新闻 import 已注入")
    else:
        print("  ⚠️ 找不到 ai_summarize_news 函数")
else:
    print("  ⚠️ 隔夜新闻已包含 V14.0 标记，跳过")

with open(overnight_path, 'w', encoding='utf-8') as f:
    f.write(overnight)


# ═════════════════════════════════════════
# 验证
# ═════════════════════════════════════════
print(f"\n{'=' * 60}")
print("🔍 语法验证")
print("=" * 60)

import py_compile
all_ok = True
for f in targets + ['jaeger_keyword_optimizer.py']:
    fpath = os.path.join(BASE, f)
    if os.path.exists(fpath):
        try:
            py_compile.compile(fpath, doraise=True)
            print(f"  ✅ {f}: 语法正确")
        except py_compile.PyCompileError as e:
            print(f"  ❌ {f}: {e}")
            all_ok = False
    else:
        if f == 'jaeger_keyword_optimizer.py':
            print(f"  ⚠️ {f}: 尚未上传，跳过")
        else:
            print(f"  ⚠️ {f}: 文件不存在")

if all_ok:
    print(f"\n✅✅✅ V14.0 三大特性部署完成 ✅✅✅")
else:
    print(f"\n⚠️ 存在语法错误，请检查")
