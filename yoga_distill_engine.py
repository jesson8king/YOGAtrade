#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_distill_engine.py — V23 高阶蒸馏训练引擎

功能:
  1. correct  — 每日纠偏: Opus/Sonnet 审查 DeepSeek 决策，生成纠偏对
  2. verify   — T+3真值验证: 用实际行情验证谁判的对
  3. analyze  — 偏差分析: 分析低阶模型系统性偏差(Phase 2)
  4. status   — 蒸馏状态总览

调度:
  23:40  distill-correct  (依赖 brain-eve)
  17:25  distill-verify   (T+3真值回填)
  周日 20:00  distill-analyze  (Phase 2)

API通道: Antigravity Tools 127.0.0.1:8045
  纠偏用 Sonnet 4.6 (成本低) + 交叉验证用 3模型
  终审用 Opus 4.6
"""
import os, sys, json, glob, re, socket
from datetime import datetime, timedelta
from yoga_runtime import write_task_status

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
    '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
TRAIN_DIR = os.path.join(BASE_PATH, 'training_data')
CORRECT_DIR = os.path.join(TRAIN_DIR, 'corrections')
DISTILL_DIR = os.path.join(TRAIN_DIR, 'distill')

# Antigravity Tools
API_URL = 'http://127.0.0.1:8045/v1/chat/completions'
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(key, default=None): return default
API_KEY = get_config('antigravity_key', os.environ.get('ANTIGRAVITY_KEY', 'yoga-opus-bridge'))

# 纠偏模型 (成本低)
CORRECT_MODELS = ['claude-sonnet-4-6', 'claude-sonnet-4-5', 'gemini-3-pro']
# 交叉验证模型组
CROSS_MODELS = ['claude-sonnet-4-6', 'gemini-3-pro', 'gpt-4o']

MODULE = 'DISTILL'


def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{MODULE}] {msg}", flush=True)


def _load_json(path):
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _today():
    return datetime.now().strftime('%Y%m%d')


def _call_model(model, prompt, timeout=120):
    """调用单个模型"""
    import urllib.request
    try:
        data = json.dumps({
            'model': model,
            'max_tokens': 4096,
            'messages': [{'role': 'user', 'content': prompt}]
        }).encode()
        req = urllib.request.Request(API_URL, data=data, method='POST')
        req.add_header('Content-Type', 'application/json')
        req.add_header('Authorization', f'Bearer {API_KEY}')
        resp = urllib.request.urlopen(req, timeout=timeout)
        result = json.loads(resp.read().decode())
        msg = result['choices'][0].get('message', {})
        content = msg.get('content') or ''
        if not content and msg.get('reasoning_content'):
            content = msg['reasoning_content']
        if not content:
            _log(f"  ⚠️ {model}: 空响应")
            return None, model
        actual = result.get('model', model)
        _log(f"  ✅ {actual} ({len(content)}字)")
        return content, actual
    except Exception as e:
        _log(f"  ❌ {model}: {str(e)[:60]}")
        return None, model


def _call_with_fallback(prompt, models=None, timeout=120):
    """带降级的模型调用"""
    models = models or CORRECT_MODELS
    for m in models:
        content, actual = _call_model(m, prompt, timeout)
        if content:
            return content, actual
    return None, None


def _parse_json_response(raw):
    """从模型响应中提取JSON"""
    if not raw:
        return None
    clean = raw.strip()
    if clean.startswith('```'):
        clean = clean.split('\n', 1)[1] if '\n' in clean else clean[3:]
    if clean.endswith('```'):
        clean = clean[:-3]
    clean = clean.strip()
    match = re.search(r'\{[\s\S]*\}', clean)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return None


def _bridge_available(host='127.0.0.1', port=8045, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ============================================================
#  Phase 1: 每日纠偏
# ============================================================

def _build_correction_prompt(ds_decision, opus_decision, context_summary):
    """构建纠偏Prompt"""
    return f"""你是金融AI决策审查员。对比以下两个AI的选股决策，找出低阶模型(DeepSeek)的判断偏差。

## 低阶模型(DeepSeek)决策
{json.dumps(ds_decision, ensure_ascii=False, indent=2)[:3000]}

## 高阶模型(Opus)决策
{json.dumps(opus_decision, ensure_ascii=False, indent=2)[:3000]}

## 市场上下文摘要
{context_summary[:2000]}

## 任务
对比两个决策，输出JSON:
{{
  "date": "日期",
  "divergences": [
    {{
      "stock": "股票名",
      "code": "代码",
      "ds_action": "DeepSeek的判断(BUY/WATCH/REJECT)",
      "opus_action": "Opus的判断",
      "ds_confidence": "DeepSeek置信度",
      "opus_confidence": "Opus置信度",
      "divergence_type": "over_optimistic/missed_opportunity/wrong_reject/price_error",
      "ds_reasoning": "DeepSeek的核心理由",
      "opus_reasoning": "Opus的核心理由",
      "key_difference": "关键差异点(50字内)",
      "correction_lesson": "纠偏教训(对未来prompt有用的规则)"
    }}
  ],
  "agreements": ["两者一致的判断列表"],
  "ds_systematic_bias": "DeepSeek在本次决策中的系统性倾向(如过度乐观/忽视风险等)",
  "correction_rules": ["可提炼的纠偏规则(供prompt蒸馏用)"]
}}
只输出JSON。"""


def run_correction(date_str=None):
    """每日纠偏: 对比 DeepSeek vs Opus 决策"""
    d = date_str or _today()
    out_file = os.path.join(CORRECT_DIR, f'correction_{d}.json')

    if os.path.exists(out_file):
        _log(f"纠偏文件已存在: {d}")
        write_task_status('skipped', f'distill correction already exists: {d}', date=d)
        return True

    # 加载两个决策
    main_brain = _load_json(f'{TRACK_PATH}/brain_evening_{d}.json')
    opus_brain = _load_json(f'{TRACK_PATH}/brain_evening_{d}_review.json')
    if not opus_brain:
        opus_brain = _load_json(f'{TRACK_PATH}/brain_evening_{d}_opus.json')

    if not main_brain or not opus_brain:
        _log(f"❌ 缺少决策文件 (main={'有' if main_brain else '无'}, opus={'有' if opus_brain else '无'})")
        write_task_status('failed', f'distill correction missing input files: {d}', date=d)
        return False

    # 判断主文件是否已经由终审文件接管(无需纠偏)
    main_engine = main_brain.get('engine', '')
    if 'final-review' in str(main_engine).lower() or 'opus' in str(main_engine).lower():
        _log("主文件已由终审引擎接管，使用历史主Brain数据或跳过")
        write_task_status('skipped', f'distill correction skipped because main brain already final-reviewed: {d}', date=d)
        return {
            'ok': True,
            'task_status': 'skipped',
            'reason': 'main brain already final-reviewed',
            'date': d,
        }

    ds_decision = main_brain.get('decision', {})
    opus_decision = opus_brain.get('decision', {})

    # 构建上下文摘要
    pipe = _load_json(f'{TRACK_PATH}/pipeline_report_{d}.json')
    context = f"市场: {pipe.get('market_bucket','?')}, 候选: {len(pipe.get('candidates',[]))}只"

    _log(f"🔍 开始纠偏 {d}: 主Brain({main_engine}) vs 终审文件...")

    prompt = _build_correction_prompt(ds_decision, opus_decision, context)
    raw, model = _call_with_fallback(prompt)

    if not raw:
        _log("❌ 纠偏API调用失败")
        write_task_status('failed', f'distill correction api failed: {d}', date=d)
        return False

    correction = _parse_json_response(raw)
    if not correction:
        _log(f"⚠️ JSON解析失败，保存原始文本")
        correction = {'raw_response': raw[:3000], 'parse_error': True}

    # 封装保存
    result = {
        'date': d,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'corrector_model': model,
        'ds_engine': main_engine,
        'opus_engine': opus_brain.get('engine', '?'),
        'correction': correction,
        'ds_picks_count': len(ds_decision.get('picks', [])),
        'opus_picks_count': len(opus_decision.get('picks', [])),
    }

    _save_json(out_file, result)

    divs = correction.get('divergences', [])
    _log(f"✅ 纠偏完成: {len(divs)}处分歧, 模型={model}")
    for dv in divs:
        _log(f"  ⚡ {dv.get('stock','?')}: DS={dv.get('ds_action','?')} vs Opus={dv.get('opus_action','?')} [{dv.get('divergence_type','?')}]")

    write_task_status('success', f'distill correction completed: {d}', date=d, divergences=len(divs))
    return True


# ============================================================
#  Phase 1: 交叉验证
# ============================================================

def run_cross_validation(date_str=None):
    """3模型交叉验证: 同一候选池发给3个高阶模型"""
    d = date_str or _today()
    out_file = os.path.join(CORRECT_DIR, f'cross_validate_{d}.json')

    if os.path.exists(out_file):
        _log(f"交叉验证已存在: {d}")
        write_task_status('skipped', f'distill cross already exists: {d}', date=d)
        return True

    if not _bridge_available():
        _log("⚠️ 交叉验证 bridge 不可达(127.0.0.1:8045)，本轮延后")
        write_task_status('deferred', f'distill cross bridge unavailable: {d}', date=d, bridge='127.0.0.1:8045')
        return {
            'ok': True,
            'task_status': 'deferred',
            'reason': 'bridge unavailable',
            'date': d,
        }

    # 加载候选池
    pipe = _load_json(f'{TRACK_PATH}/pipeline_report_{d}.json')
    candidates = pipe.get('candidates', [])
    if not candidates:
        _log("❌ 无候选数据")
        write_task_status('skipped', f'distill cross skipped because no candidates: {d}', date=d)
        return {
            'ok': True,
            'task_status': 'skipped',
            'reason': 'no candidates',
            'date': d,
        }

    # 构建精简上下文
    stock_list = []
    for c in candidates[:10]:
        stock_list.append(f"- {c.get('name','')}({c.get('code','')}) score={c.get('inst_score',0)} src={c.get('source','')}")

    prompt = f"""你是A股短线交易专家。基于以下候选池，对每只股票给出 BUY/WATCH/REJECT 判断和1-10置信度。
目标: T+1至T+2内3-5%收益。止损2%。

## 候选池
{chr(10).join(stock_list)}

## 市场环境
{pipe.get('market_bucket', '未知')}

输出JSON:
{{"picks": [{{"code": "代码", "name": "名称", "action": "BUY/WATCH/REJECT", "confidence": 1-10, "reason": "理由(30字)"}}]}}
只输出JSON。"""

    results = {}
    for model in CROSS_MODELS:
        _log(f"  📡 交叉验证: {model}...")
        raw, actual = _call_model(model, prompt, timeout=60)
        if raw:
            parsed = _parse_json_response(raw)
            results[actual] = {
                'picks': parsed.get('picks', []) if parsed else [],
                'raw': raw[:1500] if not parsed else None
            }

    if len(results) < 2:
        _log(f"❌ 交叉验证失败，只有{len(results)}个模型响应")
        write_task_status('failed', f'distill cross insufficient model responses: {d}', date=d, models_responded=list(results.keys()))
        return False

    # 计算共识
    consensus = _compute_consensus(results, candidates)

    output = {
        'date': d,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'models_responded': list(results.keys()),
        'model_results': results,
        'consensus': consensus,
    }

    _save_json(out_file, output)
    _log(f"✅ 交叉验证完成: {len(results)}模型, {len(consensus.get('high_confidence',[]))}只高信心")
    write_task_status('success', f'distill cross completed: {d}', date=d, models_responded=list(results.keys()))
    return True


def _compute_consensus(results, candidates):
    """计算多模型共识"""
    stock_votes = {}

    for model, data in results.items():
        for pick in data.get('picks', []):
            code = pick.get('code', '')
            if not code:
                continue
            if code not in stock_votes:
                stock_votes[code] = {'name': pick.get('name', ''), 'votes': []}
            stock_votes[code]['votes'].append({
                'model': model,
                'action': pick.get('action', '?'),
                'confidence': pick.get('confidence', 0),
            })

    high_confidence = []
    disputed = []

    for code, info in stock_votes.items():
        votes = info['votes']
        buy_count = sum(1 for v in votes if v['action'] == 'BUY')
        total = len(votes)

        entry = {
            'code': code,
            'name': info['name'],
            'buy_votes': buy_count,
            'total_votes': total,
            'consensus_ratio': buy_count / total if total > 0 else 0,
            'avg_confidence': sum(v['confidence'] for v in votes) / total if total else 0,
            'details': votes,
        }

        if buy_count >= 2 and total >= 2:
            high_confidence.append(entry)
        elif buy_count >= 1 and any(v['action'] != 'BUY' for v in votes):
            disputed.append(entry)

    return {
        'high_confidence': sorted(high_confidence, key=lambda x: -x['consensus_ratio']),
        'disputed': disputed,
    }


# ============================================================
#  Phase 1: T+3 真值验证
# ============================================================

def run_verify(date_str=None):
    """验证纠偏结果: 用T+3实际行情判断谁对了"""
    # 验证3天前的纠偏
    target = datetime.now() - timedelta(days=3)
    d = date_str or target.strftime('%Y%m%d')

    corr_file = os.path.join(CORRECT_DIR, f'correction_{d}.json')
    verify_file = os.path.join(CORRECT_DIR, f'verified_{d}.json')

    if os.path.exists(verify_file):
        _log(f"验证文件已存在: {d}")
        write_task_status('skipped', f'distill verify skipped because verified file already exists: {d}', date=d)
        return {
            'ok': True,
            'task_status': 'skipped',
            'reason': 'verified file already exists',
            'date': d,
        }

    if not os.path.exists(corr_file):
        _log(f"无纠偏文件: {d}")
        write_task_status('skipped', f'distill verify skipped because correction file is missing: {d}', date=d)
        return {
            'ok': True,
            'task_status': 'skipped',
            'reason': 'correction file missing',
            'date': d,
        }

    corr = _load_json(corr_file)
    correction = corr.get('correction', {})
    divergences = correction.get('divergences', [])

    if not divergences:
        _log(f"无分歧数据: {d}")
        write_task_status('skipped', f'distill verify skipped because no divergences exist: {d}', date=d)
        return {
            'ok': True,
            'task_status': 'skipped',
            'reason': 'no divergences',
            'date': d,
        }

    # 加载 pick result (包含T+3真实收益)
    pick = _load_json(f'{TRACK_PATH}/pick_{d}.json')
    pick_result = pick.get('result', {}) if pick else {}
    pick_picks = pick_result.get('picks', [])

    # 构建收益映射
    returns_map = {}
    for p in pick_picks:
        code = p.get('ts_code', '')
        returns_map[code] = {
            'max_return': p.get('max_return'),
            'hit': p.get('hit'),
            'close_t1': p.get('close_t1'),
            'close_t3': p.get('close_t3'),
        }

    # 验证每个分歧
    verified = []
    opus_wins = 0
    ds_wins = 0

    for dv in divergences:
        code = dv.get('code', '')
        actual = returns_map.get(code, {})
        max_ret = actual.get('max_return')

        winner = 'unknown'
        if max_ret is not None:
            ds_action = dv.get('ds_action', '')
            opus_action = dv.get('opus_action', '')

            # BUY且涨了 = 判断正确; BUY且跌了 = 判断错误
            if ds_action == 'BUY' and opus_action != 'BUY':
                winner = 'deepseek' if max_ret >= 3.0 else 'opus'
            elif opus_action == 'BUY' and ds_action != 'BUY':
                winner = 'opus' if max_ret >= 3.0 else 'deepseek'
            elif ds_action == 'REJECT' and opus_action == 'REJECT':
                winner = 'both_correct' if max_ret < 0 else 'both_wrong'

            if winner == 'opus':
                opus_wins += 1
            elif winner == 'deepseek':
                ds_wins += 1

        verified.append({
            **dv,
            'actual_max_return': max_ret,
            'actual_hit': actual.get('hit'),
            'winner': winner,
        })

    quality = 'gold' if opus_wins > ds_wins else 'silver' if opus_wins == ds_wins else 'bronze'

    output = {
        'date': d,
        'verified_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'divergences': verified,
        'opus_wins': opus_wins,
        'ds_wins': ds_wins,
        'quality': quality,
        'total_divergences': len(divergences),
    }

    _save_json(verify_file, output)
    _log(f"✅ 真值验证 {d}: Opus胜{opus_wins} vs DS胜{ds_wins} | 质量={quality}")
    return True


# ============================================================
#  Phase 2: 偏差分析 (周度)
# ============================================================

def run_analyze():
    """分析所有纠偏数据，找出低阶模型的系统性偏差"""
    verified_files = sorted(glob.glob(os.path.join(CORRECT_DIR, 'verified_*.json')))

    if len(verified_files) < 5:
        _log(f"验证数据不足({len(verified_files)}/5)，至少需要5天数据")
        return False

    # 汇总所有纠偏
    all_divergences = []
    stats = {'opus_total_wins': 0, 'ds_total_wins': 0, 'total': 0}

    for f in verified_files:
        data = _load_json(f)
        if not data:
            continue
        stats['opus_total_wins'] += data.get('opus_wins', 0)
        stats['ds_total_wins'] += data.get('ds_wins', 0)
        stats['total'] += data.get('total_divergences', 0)
        for dv in data.get('divergences', []):
            all_divergences.append(dv)

    _log(f"📊 汇总 {len(verified_files)} 天数据, {len(all_divergences)} 处分歧")

    # 让高阶模型分析偏差模式
    prompt = f"""分析以下 {len(all_divergences)} 条AI选股分歧数据。
DeepSeek(低阶)与Opus(高阶)在不同股票上做出不同判断，winner字段表示谁最终正确。

统计: Opus胜{stats['opus_total_wins']}次, DeepSeek胜{stats['ds_total_wins']}次

分歧数据:
{json.dumps(all_divergences[:30], ensure_ascii=False, indent=1)[:6000]}

输出JSON:
{{
  "bias_patterns": [
    {{
      "pattern": "偏差模式名称",
      "description": "详细描述(50字)",
      "frequency": "出现频率",
      "correction_rule": "可注入DeepSeek prompt的纠偏规则"
    }}
  ],
  "prompt_patches": [
    "可直接注入DeepSeek系统提示的纠偏条款(每条50字内)"
  ],
  "ds_strengths": ["DeepSeek比Opus强的方面"],
  "ds_weaknesses": ["DeepSeek比Opus弱的方面"],
  "overall_assessment": "总评(100字内)"
}}"""

    raw, model = _call_with_fallback(prompt, ['claude-opus-4-6', 'claude-sonnet-4-6'])
    if not raw:
        _log("❌ 偏差分析API失败")
        return False

    analysis = _parse_json_response(raw)
    if not analysis:
        analysis = {'raw': raw[:3000], 'parse_error': True}

    output = {
        'analyzed_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'analyzer_model': model,
        'data_days': len(verified_files),
        'total_divergences': len(all_divergences),
        'stats': stats,
        'analysis': analysis,
    }

    out_file = os.path.join(DISTILL_DIR, f'bias_analysis_{_today()}.json')
    _save_json(out_file, output)

    patches = analysis.get('prompt_patches', [])
    _log(f"✅ 偏差分析完成: {len(patches)}条Prompt补丁")
    for p in patches[:3]:
        _log(f"  📝 {p}")

    return True


# ============================================================
#  状态总览
# ============================================================

def show_status():
    """蒸馏系统状态"""
    print(f"🧪 YOGA V23 蒸馏系统状态")
    print("=" * 50)

    corr_files = sorted(glob.glob(os.path.join(CORRECT_DIR, 'correction_*.json')))
    verify_files = sorted(glob.glob(os.path.join(CORRECT_DIR, 'verified_*.json')))
    cross_files = sorted(glob.glob(os.path.join(CORRECT_DIR, 'cross_validate_*.json')))
    analysis_files = sorted(glob.glob(os.path.join(DISTILL_DIR, 'bias_analysis_*.json')))

    print(f"\n📋 Phase 1: 纠偏标注")
    print(f"  纠偏文件: {len(corr_files)}天")
    print(f"  真值验证: {len(verify_files)}天")
    print(f"  交叉验证: {len(cross_files)}天")

    # Opus vs DS 胜率统计
    opus_w, ds_w = 0, 0
    for f in verify_files:
        d = _load_json(f)
        opus_w += d.get('opus_wins', 0)
        ds_w += d.get('ds_wins', 0)
    total = opus_w + ds_w
    if total > 0:
        print(f"  Opus胜率: {opus_w}/{total} ({opus_w/total*100:.0f}%)")

    print(f"\n📊 Phase 2: 偏差分析")
    print(f"  分析报告: {len(analysis_files)}份")

    if analysis_files:
        latest = _load_json(analysis_files[-1])
        patches = latest.get('analysis', {}).get('prompt_patches', [])
        print(f"  最新Prompt补丁: {len(patches)}条")

    # 训练数据统计
    stats = _load_json(os.path.join(TRAIN_DIR, 'stats.json'))
    if stats:
        print(f"\n📦 训练数据")
        print(f"  总样本: {stats.get('total', 0)}")
        print(f"  Gold: {stats.get('gold', 0)} | Silver: {stats.get('silver', 0)} | Bronze: {stats.get('bronze', 0)}")

    print(f"\n{'=' * 50}")


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    cmds = {
        'correct': run_correction,
        'cross': run_cross_validation,
        'verify': run_verify,
        'analyze': run_analyze,
        'status': show_status,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        fn = cmds[sys.argv[1]]
        if len(sys.argv) > 2 and sys.argv[1] in ('correct', 'cross', 'verify'):
            fn(sys.argv[2])
        else:
            fn()
    else:
        print("用法:")
        print("  python3 yoga_distill_engine.py correct [date]  # 每日纠偏")
        print("  python3 yoga_distill_engine.py cross [date]    # 交叉验证")
        print("  python3 yoga_distill_engine.py verify [date]   # T+3真值验证")
        print("  python3 yoga_distill_engine.py analyze         # 偏差分析(Phase2)")
        print("  python3 yoga_distill_engine.py status          # 状态总览")
