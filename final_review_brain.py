#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧠 final_review_brain.py — 晚场终审决策引擎 (V22.1)
============================================================
职责: 
  1. 汇总全量数据 (pipeline+brief+narrative+confluence)
  2. 调用高阶模型生成终审决策
  3. 输出 brain_evening_{date}_review.json
  4. brain_evening() 在 yoga_engine_select.py 中自动检测并激活

触发:
  python3 final_review_brain.py generate   # 生成晚场终审决策(自动调API)
  python3 final_review_brain.py prepare    # 仅准备数据摘要(供人工审阅)
  python3 final_review_brain.py status     # 检查今日终审状态

默认通道:
  主审: DeepSeek V4 Flash
  Fallback: GPT 5.5（仅在可用时启用）
============================================================
"""
import os, sys, json, traceback, re
from datetime import datetime
import requests
import yoga_state
from yoga_action_boundary import apply_action_boundary
from yoga_kill_switch import sanitize_decision_actions

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
    '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
INTEL_PATH = os.path.join(BASE_PATH, 'intel')

try:
    from jaeger_core import get_config
except ImportError:
    def get_config(key, default=None): return default
OPENAI_REVIEW_URL = get_config(
    'openai_review_url',
    get_config('openai_base_url', os.environ.get('OPENAI_BASE_URL', 'https://api.openai.com/v1/chat/completions')),
)
OPENAI_API_KEY = get_config('openai_api_key', os.environ.get('OPENAI_API_KEY', ''))
PRIMARY_REVIEW_MODEL = get_config('deepseek_review_model', os.environ.get('YOGA_DEEPSEEK_REVIEW_MODEL', 'deepseek-v4-flash'))
DEEPSEEK_REVIEW_URL = get_config('deepseek_review_url', os.environ.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com/chat/completions'))
DEEPSEEK_API_KEY = get_config('deepseek_key', os.environ.get('DEEPSEEK_API_KEY', ''))
FALLBACK_REVIEW_MODEL = get_config('openai_review_model', os.environ.get('YOGA_OPENAI_REVIEW_MODEL', 'gpt-5.5'))


def _today():
    return datetime.now().strftime('%Y%m%d')


def _load_json(path):
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        print(f"  ⚠️ 加载失败 {os.path.basename(path)}: {e}")
    return {}


def _log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}][FinalReview] {msg}", flush=True)


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _build_failure_record(date_str, reason, details=None, stage='generate'):
    return {
        'date': date_str,
        'mode': 'evening',
        'engine': 'final-review-unavailable',
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'generated_by': 'final_review_brain.py',
        'success': False,
        'stage': stage,
        'failure_reason': reason,
        'failure_details': details or {},
        'decision': {'picks': []},
    }


def _detect_proxy_env():
    http_proxy = os.environ.get('HTTP_PROXY') or os.environ.get('http_proxy') or ''
    https_proxy = os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy') or ''
    all_proxy = os.environ.get('ALL_PROXY') or os.environ.get('all_proxy') or ''
    return {
        'http_proxy': http_proxy,
        'https_proxy': https_proxy,
        'all_proxy': all_proxy,
        'has_http_proxy': bool(http_proxy),
        'has_https_proxy': bool(https_proxy),
        'has_all_proxy': bool(all_proxy),
    }


def _classify_connectivity_error(err_text):
    t = str(err_text or '').lower()
    if not t:
        return ''
    if 'failed to resolve' in t or 'name or service not known' in t or 'nodename nor servname' in t:
        return 'dns_resolution_failed'
    if 'ssl' in t or 'tls' in t or 'handshake' in t:
        return 'tls_handshake_failed'
    if 'connection refused' in t:
        return 'proxy_or_target_refused'
    if 'timed out' in t or 'timeout' in t:
        return 'network_timeout'
    return 'network_error'


# ============================================================
#  API 调用
# ============================================================

def _extract_message_content(result: dict) -> str:
    try:
        msg = (result.get('choices') or [{}])[0].get('message', {})
        content = msg.get('content') or ''
        if isinstance(content, list):
            merged = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get('text'), str):
                    merged.append(part['text'])
            content = ''.join(merged)
        if not content and msg.get('reasoning_content'):
            content = msg['reasoning_content']
        return content or ''
    except Exception:
        return ''


def _post_review_request(api_url, api_key, model, prompt, timeout=120, max_tokens=8192,
                         temperature=0.1, reasoning_effort=None, thinking_enabled=False):
    if not api_key:
        _log(f"⚠️ {model} 缺少 API Key")
        return None, None

    payload = {
        'model': model,
        'max_tokens': max_tokens,
        'temperature': temperature,
        'messages': [{'role': 'user', 'content': prompt}],
        'response_format': {'type': 'json_object'},
    }
    if reasoning_effort:
        payload['reasoning_effort'] = reasoning_effort
    if thinking_enabled:
        payload['thinking'] = {'type': 'enabled'}

    try:
        resp = requests.post(
            api_url,
            json=payload,
            headers={
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            _log(f"⚠️ {model} HTTP {resp.status_code}: {resp.text[:160]}")
            return None, None
        result = resp.json()
        content = _extract_message_content(result)
        if not content:
            _log(f"⚠️ {model} 返回为空内容")
            return None, None
        actual_model = result.get('model', model)
        _log(f"✅ {actual_model} 响应成功 ({len(content)}字)")
        return content, actual_model
    except Exception as e:
        _log(f"⚠️ {model} 失败: {str(e)[:80]}")
        return None, None


def _check_review_endpoint(label, api_url, api_key, timeout=8):
    details = {
        'label': label,
        'api_url': api_url,
        'configured': bool(api_key),
        'reachable': False,
        'status_code': None,
        'error': '',
    }
    if not api_key:
        details['error'] = 'missing_api_key'
        return details
    try:
        resp = requests.post(
            api_url,
            json={'model': 'ping', 'messages': [{'role': 'user', 'content': 'ping'}], 'max_tokens': 1},
            headers={
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}',
            },
            timeout=timeout,
        )
        details['status_code'] = resp.status_code
        details['reachable'] = True
        if resp.status_code not in (200, 400, 401, 403, 404, 422, 429):
            details['error'] = f'unexpected_http_{resp.status_code}'
    except Exception as e:
        details['error'] = str(e)[:160]
    details['error_type'] = _classify_connectivity_error(details.get('error'))
    return details


def check_review_connectivity():
    return {
        'openai': _check_review_endpoint('openai', OPENAI_REVIEW_URL, OPENAI_API_KEY),
        'deepseek': _check_review_endpoint('deepseek', DEEPSEEK_REVIEW_URL, DEEPSEEK_API_KEY),
    }


def call_final_review(prompt, timeout=120):
    """晚场终审调用链：DeepSeek V4 Flash → GPT 5.5。"""
    _log(f"🧠 主审模型: {PRIMARY_REVIEW_MODEL}")
    result, actual_model = _post_review_request(
        DEEPSEEK_REVIEW_URL,
        DEEPSEEK_API_KEY,
        PRIMARY_REVIEW_MODEL,
        prompt,
        timeout=timeout,
        max_tokens=8192,
        temperature=0.0,
    )
    if result:
        return result, actual_model, False

    _log(f"⬇️ 主审不可用，降级到 {FALLBACK_REVIEW_MODEL} ...")
    result, actual_model = _post_review_request(
        OPENAI_REVIEW_URL,
        OPENAI_API_KEY,
        FALLBACK_REVIEW_MODEL,
        prompt,
        timeout=timeout,
        max_tokens=8192,
        temperature=0.1,
    )
    if result:
        return result, actual_model, True

    _log("❌ 主审与 fallback 全部失败")
    return None, None, None


# ============================================================
#  数据准备
# ============================================================

def gather_context():
    """汇总全量决策数据"""
    d = _today()

    pipe = _load_json(f'{TRACK_PATH}/pipeline_report_{d}.json')
    brief = _load_json(f'{INTEL_PATH}/brief_{d}.json')
    conf = _load_json(f'{TRACK_PATH}/confluence_{d}.json')
    narr = _load_json(f'{TRACK_PATH}/narrative_{d}.json')
    emotion = _load_json(f'{TRACK_PATH}/emotion_phase_{d}.json')

    candidates = pipe.get('candidates', [])
    positions = pipe.get('positions', [])
    pos_tac = brief.get('tactics', {}).get('position_tactics', {})
    conf_candidates = conf.get('candidates', [])
    hw = brief.get('highwin_stocks', [])
    intel = brief.get('intelligence', {})
    themes = narr.get('active_themes', narr.get('narratives', []))

    # 构建结构化上下文
    sections = []

    # 市场环境
    sections.append(f"## 市场环境\n市场状态: {pipe.get('market_bucket', '?')}")
    sections.append(f"策略偏好: {pipe.get('preferred_strategies', [])}")
    sections.append(f"单票仓位上限: {pipe.get('position_limit_per_stock', '?')}")

    # 持仓战术
    if pos_tac:
        sections.append("\n## 持仓战术 (威科夫分析)")
        for code, t in pos_tac.items():
            sections.append(
                f"### {code}\n"
                f"- 相位: {t.get('wyckoff_phase', '?')}\n"
                f"- 入场: {t.get('entry_zone', '?')} | 止损: {t.get('stop_loss', '?')}\n"
                f"- 目标: {t.get('target_1', '?')} / {t.get('target_2', '?')}\n"
                f"- WATCH触发: {t.get('watching_trigger', '?')}\n"
                f"- ATTACK触发: {t.get('attack_trigger', '?')}\n"
                f"- 战术摘要: {t.get('battle_summary', '?')}"
            )

    # Pipeline候选
    if candidates:
        sections.append(f"\n## Pipeline候选 ({len(candidates)}只)")
        for c in candidates:
            flags = ','.join(c.get('inst_flags', []))
            sections.append(
                f"- {c.get('name','?')}({c.get('code','')}) "
                f"score={c.get('inst_score',0)} grade={c.get('inst_grade','?')} "
                f"src={c.get('source','?')} flags=[{flags}]"
            )

    # 持仓
    if positions:
        sections.append(f"\n## 当前持仓 ({len(positions)}只)")
        for p in positions:
            sections.append(
                f"- {p.get('name','?')}({p.get('code','')}) "
                f"买入价={p.get('buy_price',0)} 止损={p.get('stop_loss',0)} "
                f"目标={p.get('target',0)} inst={p.get('inst_score',0)}/{p.get('inst_grade','?')}"
            )

    # 三河汇流
    if conf_candidates:
        sections.append(f"\n## 三河汇流 ({len(conf_candidates)}只交叉)")
        for c in conf_candidates[:5]:
            sections.append(f"- {c.get('name','?')} rivers={c.get('rivers',[])} score={c.get('total_score',0)}")

    # 情报
    sections.append(f"\n## 情报\n热点: {intel.get('hot_sectors', [])}")
    for r in intel.get('risk_warnings', [])[:3]:
        sections.append(f"⚠️ {str(r)[:120]}")

    # 高胜率
    if hw:
        sections.append(f"\n## 高胜率候选 ({len(hw)}只)")
        for h in hw[:8]:
            sections.append(f"- {h.get('name','?')}({h.get('code','?')})")

    # [V25.1] KPL 概念共振校准 (250天回测产出)
    kpl_cal = _load_json(f'{TRACK_PATH}/kpl_calibration.json')
    if kpl_cal and kpl_cal.get('data_days'):
        sections.append(f"\n## 概念共振校准 (V25.1 {kpl_cal.get('data_days',0)}天回测)")
        sections.append(f"封板率: 均值{kpl_cal.get('avg_seal_rate',0)}% | P25={kpl_cal.get('seal_rate_p25',0)}% | P75={kpl_cal.get('seal_rate_p75',0)}%")
        sections.append(f"高封板日(≥75%)次日延续率: {kpl_cal.get('high_seal_continuation_rate',0)}%")
        sections.append(f"高封板日平均涨停: {kpl_cal.get('high_seal_avg_zt',0)}只 vs 低封板日: {kpl_cal.get('low_seal_avg_zt',0)}只")
        cd = kpl_cal.get('concept_density_stats', {})
        if cd:
            best = max(cd.items(), key=lambda x: x[1].get('avg_composite', 0))
            sections.append(f"概念密度最优区间: {best[0]}个概念(平均合成分{best[1].get('avg_composite',0)})")
            sections.append(f"→ 概念过多(15+)反而稀释选股价值")

    # [V25.1] 今日情绪状态 vs 校准线
    emo = emotion
    if emo:
        emo_phase = emo.get('emotion_phase', emo.get('phase', '未知'))
        seal_today = emo.get('seal_rate', '')
        sections.append(f"\n## 今日情绪定位")
        sections.append(f"情绪阶段: {emo_phase}")
        if seal_today:
            sections.append(f"今日封板率: {seal_today}%")
            if kpl_cal:
                p75 = kpl_cal.get('seal_rate_p75', 77)
                p25 = kpl_cal.get('seal_rate_p25', 68)
                try:
                    sr = float(seal_today)
                    if sr >= p75:
                        sections.append(f"→ 处于P75({p75}%)以上 = 主升期，概念对齐股更可信")
                    elif sr <= p25:
                        sections.append(f"→ 处于P25({p25}%)以下 = 偏弱期，应收缩仓位")
                    else:
                        sections.append(f"→ 介于P25-P75之间 = 中性，正常操作")
                except ValueError:
                    pass

    # [V25.1] 候选概念对齐分析
    try:
        from kpl_concept_map import get_concept_map
        cmap = get_concept_map()
        if cmap.loaded and candidates:
            sections.append(f"\n## 候选概念对齐分析 (V25.1)")
            for c in candidates[:8]:
                code = c.get('code', '')
                name = c.get('name', '')
                concepts = cmap.get_stock_concepts(code)
                cc = len(concepts)
                top3 = [cn.get('name', cn) if isinstance(cn, dict) else str(cn) for cn in concepts[:3]]
                density_tag = '精准' if 3 <= cc <= 8 else ('泛滥' if cc >= 15 else ('稀疏' if cc <= 2 else '适中'))
                sections.append(f"- {name}({code}): {cc}个概念({density_tag}) 代表=[{','.join(top3)}]")
    except Exception:
        pass

    return '\n'.join(sections)


def build_opus_prompt(context):
    """构建晚场终审 Prompt"""
    return f"""你是 YOGA 交易系统的晚场终审大脑。你的职责是对候选、持仓、叙事、情绪与概念校准进行最终复核，并输出可直接落盘的结构化终审结果。

## 你的职责
基于以下全量数据，给出明日的终审交易决策。你是最终决策者。

## 交易纪律
- 低吸不追高，T+1或T+2确保3%+收益
- BUY最多2只，宁缺毋滥
- 止损纪律：最大单票回撤2%
- confidence < 5 不应BUY
- 风险回报比至少1:2.5
- 乖离MA5 > 8% → REJECT

## 数据
{context}

## 回测校准指引 (V25.1 数据驱动)
- 概念数3-8个的精准概念股历史合成分最高(58.1),概念15+反而只有53.2 → 概念泛滥的票降低置信度
- 高封板日(≥75%封板率)次日延续率~90%,封板率是强惯性指标 → 封板率处于P75+时概念对齐股更可信
- 低封板日(<P25线)环境下,整体偏保守,概念再好也不追 → 情绪退潮时WATCH而不BUY

## 你的决策四步法
Step 1: 读完所有材料（叙事、基本面、技术面、情绪、龙虎榜、概念对齐）
Step 2: 因子与直觉交叉验证
  - 我想买且因子也好+概念精准(3-8)对齐热门 → confidence +2
  - 我想买但概念泛滥(15+)或板块冷门 → 问自己是否被叙事冲昏
  - 我不想买但因子强+概念精准 → 再看一遍，可能改WATCH
Step 3: 读校准画像(已注入)+封板率位置
  - 封板率>P75且候选概念3-8精准对齐 → confidence额外+1
  - 封板率<P25 → 全场confidence上限5,不追高
Step 4: 输出校准后的置信度
  - 校准置信度 ≥ 5 → BUY
  - 校准置信度 3-4 → WATCH
  - 校准置信度 ≤ 2 → REJECT

## 输出要求
严格输出JSON格式:
{{
  "market_ok": true/false,
  "market_comment": "一句话环境研判",
  "total_position": 总仓位百分比,
  "best_pick": "最佳标的代码或null",
  "picks": [
    {{
      "ts_code": "代码",
      "name": "名称",
      "action": "BUY/WATCH/REJECT",
      "confidence": 1-10,
      "reason": "核心理由(50字内)",
      "entry_price": "入场价",
      "stop_loss": "止损价",
      "target": "目标价",
      "risk_reward": "如1:3",
      "hold_days": "T+N",
      "position_pct": 仓位百分比,
      "invalidation": "推翻条件",
      "bear_case": ["反面理由1", "反面理由2"],
      "bear_score": 1-10
    }}
  ]
}}

对持仓标的，结合威科夫战术给出持有/加仓/减仓建议。
对新标的，结合Pipeline评分+情报+叙事做出独立判断。
只输出JSON，不要其他内容。"""


# ============================================================
#  核心流程
# ============================================================

def _extract_decision_payload(raw_result):
    if not raw_result:
        return None
    clean = raw_result.strip()
    if clean.startswith('```'):
        clean = clean.split('\n', 1)[1] if '\n' in clean else clean[3:]
    if clean.endswith('```'):
        clean = clean[:-3]
    clean = clean.strip()
    json_match = re.search(r'\{[\s\S]*"picks"[\s\S]*\}', clean)
    if json_match:
        clean = json_match.group()
    try:
        return json.loads(clean)
    except json.JSONDecodeError as e:
        _log(f"⚠️ JSON 解析失败: {e}")
        _log(f"   原始响应前200字: {raw_result[:200]}")
        return None


def generate_final_review_decision():
    """自动生成晚场终审决策"""
    d = _today()
    review_file = f'{TRACK_PATH}/brain_evening_{d}_review.json'
    legacy_opus_file = f'{TRACK_PATH}/brain_evening_{d}_opus.json'

    _log("🧠 晚场终审启动...")
    proxy_env = _detect_proxy_env()
    _log(
        f"🌐 代理环境: HTTP={'ON' if proxy_env['has_http_proxy'] else 'OFF'} "
        f"HTTPS={'ON' if proxy_env['has_https_proxy'] else 'OFF'} "
        f"ALL={'ON' if proxy_env['has_all_proxy'] else 'OFF'}"
    )
    if proxy_env['has_http_proxy'] or proxy_env['has_https_proxy'] or proxy_env['has_all_proxy']:
        _log(
            f"   HTTP_PROXY={proxy_env['http_proxy'] or '-'} "
            f"| HTTPS_PROXY={proxy_env['https_proxy'] or '-'} "
            f"| ALL_PROXY={proxy_env['all_proxy'] or '-'}"
        )

    # 1. 汇总数据
    context = gather_context()
    _log(f"📊 数据汇总完成 ({len(context)}字)")

    connectivity = check_review_connectivity()
    _log(
        f"🌐 连通性预检: openai={'OK' if connectivity['openai']['reachable'] else 'FAIL'} / "
        f"deepseek={'OK' if connectivity['deepseek']['reachable'] else 'FAIL'}"
    )
    if (not connectivity['openai']['reachable']) and (not connectivity['deepseek']['reachable']):
        failure = _build_failure_record(
            d,
            'review_endpoints_unreachable',
            {'connectivity': connectivity},
            stage='preflight',
        )
        _save_json(review_file, failure)
        _save_json(legacy_opus_file, failure)
        _log("❌ 主审与 fallback 端点均不可达，已写入失败状态文件")
        return False

    # 2. 调用 Opus API
    prompt = build_opus_prompt(context)
    raw_result, model_used, fallback_used = call_final_review(prompt, timeout=180)

    if not raw_result:
        failure = _build_failure_record(
            d,
            'all_review_models_failed',
            {
                'connectivity': connectivity,
                'primary_model': PRIMARY_REVIEW_MODEL,
                'fallback_model': FALLBACK_REVIEW_MODEL,
            },
        )
        _save_json(review_file, failure)
        _save_json(legacy_opus_file, failure)
        _log("❌ API 调用全部失败，已写入失败状态文件")
        return False

    decision = _extract_decision_payload(raw_result)
    if not decision:
        failure = _build_failure_record(
            d,
            'decision_json_parse_failed',
            {
                'model_used': model_used,
                'fallback': bool(fallback_used),
                'raw_preview': raw_result[:500],
            },
            stage='parse',
        )
        _save_json(review_file, failure)
        _save_json(legacy_opus_file, failure)
        return False

    decision = sanitize_decision_actions('opus-brain', decision, log=_log)
    decision = apply_action_boundary('opus-brain', decision, yoga_state.load())

    # 4. 写入 Opus 决策文件
    opus_data = {
        'date': d,
        'mode': 'evening',
        'engine': 'final-review-deepseek-v4-flash' if not fallback_used else 'final-review-gpt55',
        'model_used': model_used,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'generated_by': f'final_review_brain.py / {model_used}',
        'pipeline_top': len(decision.get('picks', [])),
        'fallback': bool(fallback_used),
        'decision': decision,
        'ai_result': raw_result[:2000],
    }

    _save_json(review_file, opus_data)
    _save_json(legacy_opus_file, opus_data)

    picks = decision.get('picks', [])
    buy = [p for p in picks if p.get('action') == 'BUY']
    _log(f"✅ 晚场终审决策已生成: {review_file}")
    _log(f"   模型: {model_used} | 候选: {len(picks)}只 | BUY: {len(buy)}只")
    _log(f"   最佳: {decision.get('best_pick', 'null')}")

    # 5. 推送微信通知
    try:
        sys.path.insert(0, BASE_PATH)
        from jaeger_core import push_wechat
        summary = f"🧠 晚场终审完成\n模型: {model_used}\nFallback: {'是' if fallback_used else '否'}\nBUY: {len(buy)}只\n"
        for p in picks:
            icon = '🟢' if p['action']=='BUY' else '🟡' if p['action']=='WATCH' else '🔴'
            summary += f"{icon} {p['action']} {p.get('name','?')} conf={p.get('confidence','?')}\n"
        push_wechat("🧠 晚场终审", summary)
    except Exception:
        pass

    return True


def prepare_context():
    """仅输出数据摘要供人工审阅"""
    d = _today()
    _log(f"数据准备 — {d}")
    print("=" * 60)

    context = gather_context()
    print(context)

    # 检查主决策初稿
    ds = _load_json(f'{TRACK_PATH}/brain_evening_{d}.json')
    if ds:
        picks = ds.get('decision', {}).get('picks', [])
        print(f"\n## 主决策初稿 ({len(picks)}只)")
        for p in picks:
            print(f"  {p.get('action','?')} {p.get('name','?')} conf={p.get('confidence','?')}")

    print("\n" + "=" * 60)
    print("📋 数据就绪。运行 'generate' 生成晚场终审决策。")


def check_status():
    """检查今日晚场终审状态"""
    d = _today()
    review_file = f'{TRACK_PATH}/brain_evening_{d}_review.json'
    legacy_opus_file = f'{TRACK_PATH}/brain_evening_{d}_opus.json'
    main_file = f'{TRACK_PATH}/brain_evening_{d}.json'

    print(f"🧠 晚场终审状态 — {d}")
    print("-" * 40)

    active_review_file = review_file if os.path.exists(review_file) else legacy_opus_file
    if os.path.exists(active_review_file):
        data = _load_json(active_review_file)
        picks = data.get('decision', {}).get('picks', [])
        buy = [p for p in picks if p.get('action') == 'BUY']
        success = data.get('success', True)
        print(f"  {'✅ 终审决策文件存在' if success else '⚠️ 终审状态文件存在'}")
        print(f"     引擎: {data.get('engine', '?')}")
        print(f"     模型: {data.get('model_used', '?')}")
        print(f"     Fallback: {data.get('fallback', False)}")
        print(f"     时间: {data.get('generated_at', '?')}")
        print(f"     候选: {len(picks)}只 (BUY={len(buy)})")
        if not success:
            print(f"     失败原因: {data.get('failure_reason', '?')}")
    else:
        print(f"  ❌ 终审决策文件不存在")
        print(f"     运行: python3 final_review_brain.py generate")

    if os.path.exists(main_file):
        main = _load_json(main_file)
        engine = main.get('engine', '未标注')
        is_review = 'final-review' in str(engine).lower() or 'gpt' in str(engine).lower()
        print(f"\n  主文件引擎: {engine}")
        print(f"  {'✅ 终审文件控制中' if is_review else '⚠️ 非终审文件控制'}")


if __name__ == '__main__':
    cmds = {
        'generate': generate_final_review_decision,
        'prepare': prepare_context,
        'status': check_status,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        cmds[sys.argv[1]]()
    else:
        print("用法:")
        print("  python3 final_review_brain.py generate  # 自动生成晚场终审决策")
        print("  python3 final_review_brain.py prepare   # 仅准备数据摘要")
        print("  python3 final_review_brain.py status    # 检查终审状态")


# 兼容别名
call_opus = call_final_review
generate_opus_decision = generate_final_review_decision
