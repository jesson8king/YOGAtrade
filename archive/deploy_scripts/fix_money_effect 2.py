#!/usr/bin/env python3
"""
Fix channel_5_kpl_emotion to use actual money_effect structure:
  info: [{'ztjs':'57', 'df_num':'7', 'strong':'46', 'lbgd':'5'}]
  tip: "情绪指标过高（75），短期有释放亏钱效应的风险..."
"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_capital_convergence.py"
with open(fp, 'r') as f:
    content = f.read()

old_ch5 = """        # 3. 赚钱效应
        me = _kpl.get_money_effect()
        if me and me.get('list'):
            details.append(f"赚钱效应数据OK")"""

new_ch5 = """        # 3. 赚钱效应 — 直接获取涨停数/强势/连板高度
        me = _kpl.get_money_effect()
        if me and me.get('info'):
            info = me['info'][0] if isinstance(me['info'], list) and me['info'] else me['info']
            if isinstance(info, dict):
                ztjs = int(info.get('ztjs', 0) or 0)   # 涨停家数
                strong = int(info.get('strong', 0) or 0)  # 强势比例
                lbgd = int(info.get('lbgd', 0) or 0)   # 连板高度
                df_num = int(info.get('df_num', 0) or 0)  # 跌幅家数
                
                # 涨停家数评分
                if ztjs > 60: score += 10
                elif ztjs > 40: score += 5
                elif ztjs < 15: score -= 10
                
                # 强势比例评分
                if strong > 50: score += 5
                elif strong < 20: score -= 10
                
                # 连板高度评分
                if lbgd >= 5: score += 5
                elif lbgd <= 2: score -= 5
                
                details.append(f"涨停{ztjs}家|强势{strong}|{lbgd}板高度|跌幅{df_num}家")
            
            # tip中的情绪指标
            tip = me.get('tip', '')
            if '过高' in tip:
                score -= 5
                details.append("⚠️情绪指标过高")
            elif '过低' in tip:
                score += 5
                details.append("↗情绪指标低位回暖")"""

if old_ch5 in content:
    content = content.replace(old_ch5, new_ch5)
    with open(fp, 'w') as f:
        f.write(content)
    print("  ✅ channel_5 赚钱效应解析修复(涨停数/强势/连板高度)")
else:
    print("  ⚠️ 标记未找到")

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ capital_convergence 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ {e}")

# Also fix narrative_engine: gather_multi_day_limit_trend 中的赚钱效应解析
fp2 = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_narrative_engine.py"
with open(fp2, 'r') as f:
    c2 = f.read()

# The emotion_phase already uses the correct format from Phase 2
# For narrative_engine, the money_effect is passed as raw data to the prompt
# build_narrative_prompt already handles it via limit_trend parameter
# So no fix needed for narrative_engine on this matter

# But we should fix the lianban_distribution handling since it returns watermark
# Replace the lianban call with money_effect as primary data source
old_lb = """    if KPL_OK:
        try:
            _kpl = _get_kpl()
            lb = _kpl.get_lianban_distribution()
            me = _kpl.get_money_effect()
            if lb:
                # 连板分布数据转换为趋势格式
                result = [{
                    'date': datetime.datetime.now().strftime('%Y%m%d'),
                    'source': 'KPL_lianban',
                    'lianban_data': lb,
                    'money_effect': me,
                }]
                log(f"  🔥 [KPL] 连板分布+赚钱效应: 一次调用完成", module=MODULE)
                return result"""

new_lb = """    if KPL_OK:
        try:
            _kpl = _get_kpl()
            me = _kpl.get_money_effect()
            if me and me.get('info'):
                info = me['info'][0] if isinstance(me['info'], list) and me['info'] else me['info']
                if isinstance(info, dict):
                    # 用赚钱效应数据构造趋势(比循环7天AK快100倍)
                    result = [{
                        'date': datetime.datetime.now().strftime('%Y%m%d'),
                        'source': 'KPL_money_effect',
                        'limit_up': int(info.get('ztjs', 0) or 0),
                        'max_board': int(info.get('lbgd', 0) or 0),
                        'strong': int(info.get('strong', 0) or 0),
                        'down_count': int(info.get('df_num', 0) or 0),
                        'tip': me.get('tip', ''),
                    }]
                    log(f"  🔥 [KPL] 赚钱效应: 涨停{info.get('ztjs')}家 | {info.get('lbgd')}板 | 强势{info.get('strong')}", module=MODULE)
                    return result"""

if old_lb in c2:
    c2 = c2.replace(old_lb, new_lb)
    with open(fp2, 'w') as f:
        f.write(c2)
    print("  ✅ narrative: gather_multi_day_limit_trend 改用money_effect(连板分布水印)")

try:
    py_compile.compile(fp2, doraise=True)
    print("  ✅ narrative_engine 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ {e}")
