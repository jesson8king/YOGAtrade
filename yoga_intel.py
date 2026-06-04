"""
yoga_intel.py — YOGA Intel Center V8.0
情报中心：整合战术文件 + 主题热度 + 高胜率个股 + 研报 + 基本面 + 战斗指标，
编译成 brief_YYYYMMDD.json，并自动将精华应用到系统各组件。

文件分类（intel_feed/ 下）：
  含6位股票代码 → 威科夫战术文件（parse_tactics）
  含"主题热度"且不含"高胜率" → 主题热度文件（parse_theme_report）
  含"高胜率" → 高胜率个股文件（parse_highwin_stocks）
  其他 → 通用研报（summarize_reports）

自动应用到系统：
  → track/market_regime.json    市场状态/仓位上限/策略偏好
  → track/sector_filter.json    板块黑白名单（供扫描器用）
  → track/positions.json        高胜率个股自动写入 watch_list
  → track/moat_config.json      护城河（含动态止损/时间止损）
  → track/catalyst_calendar.json 催化剂时间节点
"""

import os
import json
import re
import datetime
import time
import traceback

# ── 路径配置 ─────────────────────────────────────────────
def _base():
    candidates = [
        '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        os.path.dirname(os.path.abspath(__file__)),
    ]
    for p in candidates:
        if os.path.isdir(p):
            return p
    return os.path.dirname(os.path.abspath(__file__))

BASE_PATH    = _base()
INTEL_PATH   = os.path.join(BASE_PATH, 'intel')
FUND_PATH    = os.path.join(BASE_PATH, 'intel', 'fundamentals')
TACTICS_PATH = os.path.join(BASE_PATH, 'intel', 'tactics')
REPORTS_PATH = os.path.join(BASE_PATH, 'intel', 'reports')
FEED_PATH    = os.path.join(BASE_PATH, 'intel_feed')
TRACK_PATH   = os.path.join(BASE_PATH, 'track')
MOAT_FILE        = os.path.join(TRACK_PATH, 'moat_config.json')
POSITIONS_FILE   = os.path.join(TRACK_PATH, 'positions.json')
MARKET_REGIME_FILE  = os.path.join(TRACK_PATH, 'market_regime.json')
SECTOR_FILTER_FILE  = os.path.join(TRACK_PATH, 'sector_filter.json')
CATALYST_FILE       = os.path.join(TRACK_PATH, 'catalyst_calendar.json')

for _d in [INTEL_PATH, FUND_PATH, TACTICS_PATH, REPORTS_PATH, FEED_PATH, TRACK_PATH]:
    os.makedirs(_d, exist_ok=True)

# ── AI / 推送工具 ─────────────────────────────────────────
try:
    from jaeger_core import (
        get_config,
        call_kimi as _core_call_kimi,
        call_qwen as _core_call_qwen,
        call_deepseek_r1 as _core_call_deepseek,
        call_ai_with_fallback as _core_call_ai_with_fallback,
    )
except ImportError:
    def get_config(k, d=None): return d
    def _core_call_kimi(*args, **kwargs): return None
    def _core_call_qwen(*args, **kwargs): return None
    def _core_call_deepseek(*args, **kwargs): return None
    def _core_call_ai_with_fallback(*args, **kwargs): return ''
SCT_KEY      = get_config('sct_key', '')
TUSHARE_TOKEN = get_config('tushare_token', '')
TUSHARE_URL  = get_config('tushare_url', 'http://api.tushare.pro')


def push_wechat(title: str, content: str) -> bool:
    try:
        import requests
        r = requests.post(
            f'https://sctapi.ftqq.com/{SCT_KEY}.send',
            data={'title': title, 'desp': content},
            timeout=10
        )
        return r.status_code == 200
    except Exception:
        return False


def call_kimi(prompt: str, max_tokens: int = 1600) -> str | None:
    try:
        return _core_call_kimi(prompt, timeout=60, module='Intel-Kimi', max_tokens=max_tokens)
    except Exception:
        return None


def call_qwen(prompt: str, max_tokens: int = 1200) -> str | None:
    try:
        return _core_call_qwen(prompt, timeout=60, module='Intel-Qwen')
    except Exception:
        return None


def call_gemini(prompt: str, max_tokens: int = 1200) -> str | None:
    try:
        result = _core_call_ai_with_fallback(
            prompt,
            module='Intel-GeminiCompat',
            fast=False,
            min_len=10,
        )
        return result or None
    except Exception:
        return None


def call_deepseek(prompt: str, max_tokens: int = 1200) -> str | None:
    try:
        return _core_call_deepseek(prompt, timeout=90, module='Intel-DeepSeek')
    except Exception:
        return None


def call_ai(prompt: str, max_tokens: int = 1200) -> str | None:
    """统一情报链：Kimi → Qwen → DeepSeek。"""
    for fn in [call_kimi, call_qwen, call_deepseek]:
        result = fn(prompt, max_tokens)
        if result:
            return result
    return None


def parse_json_from_ai(text: str) -> dict:
    """从 AI 响应中提取 JSON，支持宽容解析"""
    if not text:
        return {}
    clean = re.sub(r'```json|```', '', text).strip()
    m = re.search(r'\{[\s\S]*\}', clean)
    if not m:
        return {}
    raw = m.group()
    try:
        return json.loads(raw)
    except Exception:
        pass
    try:
        fixed = re.sub(r'(?<=[{,])\s*([a-zA-Z_][\w]*)\s*:', r' "\1":', raw)
        return json.loads(fixed)
    except Exception:
        pass
    return {}


def _normalize_ts_code(raw_code: str) -> str:
    """将股票代码标准化为 6 位数字 + 交易所后缀。"""
    raw = str(raw_code or '').strip().upper()
    if not raw:
        return ''
    m = re.search(r'(\d{6})(?:\.(SH|SZ|BJ))?', raw)
    if not m:
        return ''
    code6 = m.group(1)
    suffix = m.group(2)
    if suffix:
        return code6 + '.' + suffix
    if code6.startswith(('8', '4', '9')):
        return code6 + '.BJ'
    return code6 + ('.SH' if code6.startswith(('5', '6')) else '.SZ')


def _extract_labeled_value(block: str, label: str) -> str:
    """提取形如 '- 标签：内容' 的单行/多行字段，直到下一个条目开始。"""
    if not block:
        return ''
    pattern = rf'-\s*{re.escape(label)}：(.+?)(?=\n\s*-\s+\S|\n\s*\d+\.\s+\d{{6}}\s+|\Z)'
    m = re.search(pattern, block, re.DOTALL)
    if not m:
        return ''
    return ' '.join(m.group(1).strip().split())


def _split_buy_point_and_verify(buy_point_text: str) -> tuple[str, str]:
    """从买点字段里拆出买点理由和次日验证条件。"""
    text = ' '.join(str(buy_point_text or '').split())
    if not text:
        return '', ''
    for marker in ('次日09:30-09:40终审验证要点：', '次日9:30-10:00', '次日09:30-10:00'):
        if marker in text:
            head, tail = text.split(marker, 1)
            tail = tail.strip()
            if head.strip():
                return head.rstrip('；;。 '), marker + tail
            split_match = re.search(
                r'(?P<verify>.+?[；;。])(?P<reason>(?:连续|策略|相对强弱|当日|资金|个股|回踩|放量|人气|当前|所属).+)',
                tail
            )
            if split_match:
                verify = marker + split_match.group('verify').strip()
                reason = split_match.group('reason').rstrip('；;。 ')
                return reason, verify
            return '', marker + tail
    return text, ''


def _dedup_joined_text(text: str) -> str:
    """清理字段中被重复拼接的两段相同文本。"""
    cleaned = ' '.join(str(text or '').split())
    if not cleaned:
        return ''
    parts = [p.strip() for p in cleaned.split('；') if p.strip()]
    deduped = []
    seen = set()
    for part in parts:
        if part not in seen:
            seen.add(part)
            deduped.append(part)
    return '；'.join(deduped)


def _extract_code_candidates_from_filename(fname: str) -> list[str]:
    """只从文件名语义片段中提取股票代码，避免把日期截成代码。"""
    candidates = []
    for seg in re.split(r'[_\-\s]', str(fname or '')):
        seg_clean = seg.split('.')[0]
        if re.fullmatch(r'[036]\d{5}', seg_clean):
            candidates.append(seg_clean)
    return candidates


_pro = None



def fetch_atr_batch(ts_codes: list) -> dict:
    """
    批量从 relay /api/atr 接口获取 ATR(14)。
    基于腾讯历史日K实时计算，不受东方财富 IP 封锁影响。
    返回: {'301526.SZ': {'atr_14': 0.77, 'atr_pct': 6.81, 'close': 11.29, 'date': '...'}, ...}
    """
    import urllib.request, json as _json
    relay_url = 'http://127.0.0.1:5088'
    relay_token = get_config('relay_secret', '')
    codes6 = [str(c).split('.')[0][-6:] for c in ts_codes]
    try:
        payload = _json.dumps({"codes": codes6}).encode()
        req = urllib.request.Request(
            f"{relay_url}/api/atr",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Auth-Token": relay_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read()).get('data', {})
        # 转回 ts_code key
        result = {}
        for tc in ts_codes:
            c6 = str(tc).split('.')[0][-6:]
            if c6 in data and data[c6]:
                result[tc] = data[c6]
        return result
    except Exception as e:
        print(f'  [ATR] fetch_atr_batch 失败: {e}')
        return {}

def _get_pro():
    global _pro
    if _pro is None:
        import tushare as ts
        ts.set_token(TUSHARE_TOKEN)
        _pro = ts.pro_api(TUSHARE_TOKEN)
        # [V14.1-fix] 官方token直连不需要覆盖URL
        # _pro._DataApi__http_url = TUSHARE_URL
    return _pro


def safe_fetch(func_name: str, **kwargs):
    try:
        import pandas as pd
        pro = _get_pro()
        fn = getattr(pro, func_name)
        df = fn(**kwargs)
        return df if df is not None and not df.empty else pd.DataFrame()
    except Exception as e:
        print(f'[Intel] tushare {func_name} 失败: {e}')
        try:
            import pandas as pd
            return pd.DataFrame()
        except Exception:
            return None


# ── 1. 战术加载与解析 ────────────────────────────────────

def load_tactics() -> list[dict]:
    """
    从 intel_feed/ 加载所有含 6 位代码的战术文件（txt/md）。
    返回 [{'filename': ..., 'content': ...}, ...]
    全量读取，不截断。
    """
    tactics = []
    if not os.path.exists(FEED_PATH):
        return tactics
    for fname in sorted(os.listdir(FEED_PATH)):
        fpath = os.path.join(FEED_PATH, fname)
        if not os.path.isfile(fpath):
            continue
        if not fname.endswith(('.txt', '.md')):
            continue
        if not re.search(r'\d{6}', fname):
            continue
        try:
            with open(fpath, encoding='utf-8', errors='replace') as f:
                content = f.read()
            tactics.append({'filename': fname, 'content': content})
            print(f'  [战术] 加载: {fname} ({len(content)} 字)')
        except Exception:
            pass
    return tactics


def _parse_single_tactic(fname: str, content: str,
                          pos_codes: list[str], new_codes: list[str]) -> dict:
    """
    对单个战术文件调用 AI 做深度结构化解析。
    提取威科夫相位、三段战术指令、全部价格关键位、主力意图、精华摘要。
    """
    # 从文件名/内容中识别股票代码
    # 优先从文件名下划线分隔段精确抓6位代码，避免日期误匹配
    codes_in_file = []
    for _seg in re.split(r'[_\-\s]', fname):
        _seg_clean = _seg.split('.')[0]
        if re.fullmatch(r'[036]\d{5}', _seg_clean):
            _suffix = '.SH' if _seg_clean.startswith('6') else '.SZ'
            codes_in_file.append(_seg_clean + _suffix)
    if not codes_in_file:
        codes_in_file = list(set(re.findall(r'(?<![\d])[036]\d{5}(?![\d])', content[:300])))
    code_hint = ', '.join(codes_in_file) if codes_in_file else '见文件内容'

    structured_gemini_report = (
        "## 5. 威科夫结构判断" in content
        and "## 8. 次日三套剧本" in content
        and (
            ("## 9. 持仓应对" in content and "## 10. 交易决策" in content)
            or "## 9. 交易决策" in content
        )
    )
    if structured_gemini_report:
        print(f'  [规则优先] {fname} 命中 Gemini 结构化战术模板，直接走规则解析')
        parsed = _fallback_parse(fname, content, codes_in_file)
        if parsed.get('stop_loss') and (parsed.get('attack_trigger') or parsed.get('target_1')):
            return parsed
        print(f'  [规则解析弱覆盖] {fname} 关键字段不足，转入 AI 解析兜底')

    def _merge_rule_semantics(parsed: dict) -> dict:
        if not structured_gemini_report:
            return parsed
        semantic_keys = (
            'semantic_action',
            'trade_mode',
            'position_state',
            'key_lines',
            'execution_rules',
            'forbidden_actions',
            'report_semantics',
        )
        if all(parsed.get(key) not in (None, '', [], {}) for key in semantic_keys):
            return parsed
        rule_parsed = _fallback_parse(fname, content, codes_in_file)
        merged = dict(parsed)
        for key in semantic_keys:
            if merged.get(key) in (None, '', [], {}):
                merged[key] = rule_parsed.get(key)
        return merged

    prompt = f"""你是专业量化交易分析师，擅长威科夫结构分析。
请对以下战术文件做完整深度解析，提取所有关键信息，严格按JSON格式输出。

【本文件涉及股票】: {code_hint}
【持仓代码参考】: {pos_codes}
【新标的参考】: {new_codes}

===== 战术文件全文 =====
{content}
===== 文件结束 =====

请提取以下全部字段，输出严格合法的JSON（缺失信息填null，不要省略任何字段）：
{{
  "ts_code": "股票代码如601727.SH或301526.SZ",
  "stock_name": "股票名称",
  "is_position": true或false（是否为当前持仓），
  "action": "HOLD/ADD/REDUCE/EXIT/BUY/WATCH/SKIP",
  "confidence": "置信度如85%或null",

  "wyckoff_phase": "威科夫相位如Phase C Spring / Phase D LPS / Back-up BU等，null如无",
  "phase_summary": "50字以内相位核心判断，null如无",
  "composite_man_intent": "主力意图核心判断，100字以内，null如无",

  "watching_trigger": "WATCHING阶段触发条件，null如无",
  "watching_action": "WATCHING阶段执行动作，null如无",
  "attack_trigger": "ATTACK阶段触发条件，null如无",
  "attack_action": "ATTACK阶段执行动作，null如无",
  "abort_trigger_space": "ABORT空间触发（止损破位条件），null如无",
  "abort_trigger_time": "ABORT时间触发（超时条件），null如无",
  "abort_action": "ABORT执行动作，null如无",

  "entry_zone": "入场区间如11.90-12.15，null如无",
  "stop_loss": "止损价如11.55，null如无",
  "target_1": "第一目标价，null如无",
  "target_2": "中线目标价，null如无",
  "support": "关键支撑位，null如无",
  "resistance": "关键压力位，null如无",
  "vwap": "VWAP参考价，null如无",
  "ma20": "MA20参考价，null如无",
  "position_limit_pct": "单票仓位上限如20%，null如无",
  "atr_14": "ATR(14)日均真实波幅数值如1.63，从文中数据提取，null如无",

  "volume_signal": "成交量信号描述，null如无",
  "money_flow_signal": "资金流信号描述，null如无",
  "key_price_events": ["关键价格事件1", "事件2"],
  "catalyst": "基本面/事件催化剂，null如无",

  "battle_summary": "150字以内战场精华总结，综合威科夫判断+操作建议",
  "notes": "其他重要补充备注，null如无"
}}

只输出JSON，不要任何markdown标记、解释或前缀文字。"""

    # ── 三级解析链：完整AI → 简化AI → 规则解析器 ──
    result = call_ai(prompt, max_tokens=2500)
    parsed = parse_json_from_ai(result or '')
    if parsed and parsed.get('wyckoff_phase'):
        return _merge_rule_semantics(parsed)

    # 第二级：简化 prompt 重试（减少 token 消耗，提高成功率）
    print(f'  [重试] {fname} 完整AI解析失败，尝试简化prompt...')
    short_prompt = f"""从以下战术文件提取关键信息，输出JSON。

{content[:3000]}

输出格式（缺失填null）：
{{"ts_code":"{code_hint}","stock_name":"","is_position":false,"action":"WATCH",
"wyckoff_phase":"","phase_summary":"","composite_man_intent":"",
"watching_trigger":"","attack_trigger":"","abort_trigger_space":"",
"entry_zone":"","stop_loss":"","target_1":"","target_2":"",
"support":"","resistance":"","position_limit_pct":"","atr_14":"",
"battle_summary":"","notes":""}}
只输出JSON。"""
    result2 = call_ai(short_prompt, max_tokens=1200)
    parsed2 = parse_json_from_ai(result2 or '')
    if parsed2 and parsed2.get('stop_loss'):
        print(f'  [重试] {fname} 简化AI解析成功')
        return _merge_rule_semantics(parsed2)

    # 第三级：结构化规则解析器（零API依赖）
    print(f'  [降级] {fname} AI全部失败，启动规则解析器V2')
    parsed = _fallback_parse(fname, content, codes_in_file)
    return parsed


def _fallback_parse(fname: str, content: str, codes: list[str]) -> dict:
    """
    AI失败时的结构化规则解析器 V2.0。
    按标准威科夫文档的五段结构逐段提取，覆盖全部关键字段。
    """
    def _extract_section(title_no: str) -> str:
        pattern = rf'##\s*{re.escape(title_no)}\.\s*[^\n]+\n([\s\S]*?)(?=\n##\s*\d+\.|\Z)'
        m = re.search(pattern, content)
        return m.group(1).strip() if m else ''

    def _extract_bullet_value(block: str, label: str) -> str:
        if not block:
            return ''
        pattern = rf'\*\s*\*\*{re.escape(label)}\*\*：\s*(.+?)(?=\n\s*\* \*\*|\n###|\n##|\Z)'
        m = re.search(pattern, block, re.DOTALL)
        if not m:
            pattern = rf'^\s*[-*]\s*{re.escape(label)}[：:]\s*(.+)$'
            m = re.search(pattern, block, re.MULTILINE)
        if not m:
            return ''
        value = ' '.join(m.group(1).strip().split())
        return value.replace(' ---', '').strip()

    def _strip_citations(text: str) -> str:
        return re.sub(r'\s*\\?\[cite:\s*\d+(?:\s*,\s*\d+)*\]', '', str(text)).strip()

    def _meaningful_price_text(text: str) -> str:
        cleaned = _strip_citations(text).strip('。；;、 ')
        if re.fullmatch(r'(?:无|不适用|N/?A|NA|null|None|观望|不参与|无持仓|已清仓)', cleaned, re.I):
            return ''
        return cleaned

    def _first_price(text: str) -> str | None:
        cleaned = _meaningful_price_text(text)
        if not cleaned:
            return None
        prices = re.findall(r'\d+\.?\d*', cleaned)
        return prices[0] if prices else None

    def _all_prices(text: str) -> list[str]:
        cleaned = _meaningful_price_text(text)
        if not cleaned:
            return []
        return re.findall(r'\d+\.?\d*', cleaned)

    def _extract_bullet_lines(block: str) -> list[str]:
        lines = []
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line.startswith(('-', '*')):
                continue
            lines.append(' '.join(line.lstrip('-* ').strip().split()))
        return lines

    def _extract_int(text: str) -> int | None:
        match = re.search(r'(?<![\d.])(\d+)\s*股', _strip_citations(text))
        return int(match.group(1)) if match else None

    def _extract_labeled_price(block: str, label: str) -> str | None:
        return _first_price(_extract_bullet_value(block, label))

    def _extract_scenario_value(block: str, scenario_label: str, field_label: str) -> str:
        if not block:
            return ''
        section_pattern = rf'###\s*{re.escape(scenario_label)}[^\n]*\n([\s\S]*?)(?=\n###\s*|\n##\s*|\Z)'
        section_match = re.search(section_pattern, block, re.DOTALL | re.MULTILINE)
        if not section_match:
            return ''
        section_block = section_match.group(1)
        value = _extract_bullet_value(section_block, field_label)
        if value:
            return value
        plain_pattern = rf'^\s*[-*]\s*{re.escape(field_label)}[：:]\s*(.+)$'
        plain_match = re.search(plain_pattern, section_block, re.MULTILINE)
        if plain_match:
            return ' '.join(plain_match.group(1).strip().split())
        return ''

    def _extract_price_sentence(block: str, keywords: tuple[str, ...]) -> str:
        if not block:
            return ''
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line.startswith(('-', '*')):
                continue
            normalized = line.lstrip('-* ').strip()
            if not re.search(r'\d+\.?\d*', normalized):
                continue
            if any(keyword in normalized for keyword in keywords):
                return ' '.join(normalized.split())
        return ''

    # ── 股票代码 ──
    code = codes[0] if codes else None
    if not code:
        m = re.search(r'[036]\d{5}', content or '')
        code = m.group() if m else None
    if code and '.' not in code:
        code = code + ('.SH' if code.startswith('6') else '.SZ')

    # ── 股票名称 ──
    stock_name = None
    m = re.search(r'【(?:个股夜间作战报告|A股持仓股夜间作战报告|Gemini事实包)】\s*([^\(\n]+)\s*\(\s*\d{6}', content[:240])
    if m:
        stock_name = m.group(1).strip()
    if not stock_name:
        m = re.search(r'[：:]\s*(.{2,6})\s*\(?\s*\d{6}', content[:200])
    if m:
        stock_name = m.group(1).strip()

    gemini_report_style = "## 5. 威科夫结构判断" in content and "## 8. 次日三套剧本" in content
    gemini_position_report_style = gemini_report_style and "## 9. 持仓应对" in content
    gemini_watch_report_style = gemini_report_style and not gemini_position_report_style and "## 9. 交易决策" in content
    forbidden_section_no = '12'
    if gemini_position_report_style:
        fact_block = _extract_section('2')
        structure_block = _extract_section('5')
        intent_block = _extract_section('7')
        scenario_block = _extract_section('8')
        position_block = _extract_section('9')
        decision_block = _extract_section('10')
        invalidation_block = _extract_section('11')
        summary_block = _extract_section('13')
        forbidden_section_no = '12'
    elif gemini_watch_report_style:
        fact_block = _extract_section('2')
        structure_block = _extract_section('5')
        intent_block = _extract_section('7')
        scenario_block = _extract_section('8')
        position_block = ''
        decision_block = _extract_section('9')
        invalidation_block = _extract_section('10')
        summary_block = _extract_section('12')
        forbidden_section_no = '11'
    else:
        fact_block = _extract_section('2')
        structure_block = _extract_section('3')
        intent_block = _extract_section('4')
        scenario_block = _extract_section('5')
        position_block = _extract_section('6')
        decision_block = _extract_section('7')
        invalidation_block = _extract_section('8')
        summary_block = _extract_section('9')

    # ── 一、威科夫相位 ──
    wyckoff_phase = None
    phase_summary = None
    m = re.search(r'(?:当前定位|Phase)[：:]\s*(.+?)(?:\n|$)', content)
    if m:
        wyckoff_phase = m.group(1).strip()
    if not wyckoff_phase:
        wyckoff_phase = _extract_bullet_value(structure_block, '当前阶段')
    if not phase_summary:
        phase_summary = _extract_bullet_value(structure_block, '当前主判断')
    if not phase_summary:
        m = re.search(r'判定结论[：:]\s*(.+?)(?:\n\n|\n##)', content, re.DOTALL)
        if m:
            phase_summary = m.group(1).strip().replace('\n', ' ')[:120]

    # ── 二、主力意图 ──
    composite_man = None
    sec2 = re.search(r'##\s*二[、．.]\s*主力意图([\s\S]*?)(?=##\s*三)', content)
    if sec2:
        block = sec2.group(1)
        points = re.findall(r'\d+\.\s+\*\*(.+?)\*\*[：:]\s*(.+?)(?=\n\d+\.|\n##|\Z)', block, re.DOTALL)
        if points:
            composite_man = '；'.join(f'{p[0]}：{p[1].strip()[:60]}' for p in points[:3])
    if not composite_man:
        composite_man = _extract_bullet_value(intent_block, '主推演')

    # ── 三、伏击点位表格 ──
    entry_zone = stop_loss = target_1 = target_2 = None
    support = resistance = None
    position_limit_pct = None
    # 表格解析：兼容多种加粗格式
    # 只要求第1列(标签)有**加粗**，其余列灵活匹配
    table_rows = []
    for line in content.split('\n'):
        if '|' not in line:
            continue
        cells = [c.strip() for c in line.split('|') if c.strip()]
        if len(cells) < 3:
            continue
        label_raw = cells[0].replace('*', '').strip()
        if any(k in label_raw for k in ['伏击', '切入', '黄金', '入场', '总攻', '加速', '确认', '红线', '止损', '撤防']):
            price_raw = cells[1].replace('*', '').replace('\\', '').strip()
            pos_raw = cells[-1].replace('*', '').strip() if len(cells) >= 4 else ''
            table_rows.append((label_raw, price_raw, pos_raw))

    for label, price_zone, pos_str in table_rows:
        prices_in_zone = re.findall(r'(\d+\.?\d*)\s*(?:[-–~至到]\s*(\d+\.?\d*))?', price_zone)
        if any(k in label for k in ['伏击', '切入', '黄金', '入场']):
            entry_zone = price_zone.replace('元', '').strip()
            if prices_in_zone:
                support = prices_in_zone[0][0]
            m_pos = re.search(r'(\d+)%', pos_str)
            if m_pos:
                position_limit_pct = m_pos.group(1) + '%'
        elif any(k in label for k in ['总攻', '加速', '确认']):
            if prices_in_zone:
                resistance = prices_in_zone[0][0]
            m_pos = re.search(r'(\d+)%', pos_str)
            if m_pos:
                if position_limit_pct:
                    position_limit_pct += ', ' + m_pos.group(1) + '%'
                else:
                    position_limit_pct = m_pos.group(1) + '%'
        elif any(k in label for k in ['红线', '止损', '撤防']):
            if prices_in_zone:
                stop_loss = prices_in_zone[0][0].replace('元', '').strip()
    if not support:
        support_nums = _all_prices(_extract_bullet_value(fact_block, '关键支撑位'))
        support = support_nums[-1] if support_nums else None
    if not resistance:
        zone = _extract_bullet_value(structure_block, '结构核心区间')
        zone_nums = _all_prices(zone)
        if len(zone_nums) >= 2:
            support = support or zone_nums[0]
            resistance = zone_nums[1]
        entry_zone = entry_zone or zone
    if not stop_loss:
        stop_loss = _first_price(_extract_bullet_value(position_block, '防守位'))
    if not stop_loss:
        stop_loss = _first_price(_extract_bullet_value(position_block, '关键防守价位'))
    if not stop_loss:
        stop_loss = _first_price(_extract_bullet_value(decision_block, '建议防守区间'))
    if not support:
        support = _first_price(_extract_bullet_value(position_block, '关键观察价位'))
    if not support:
        support = _first_price(_extract_bullet_value(decision_block, '建议入场区间'))
    if not resistance:
        resistance = _first_price(_extract_bullet_value(decision_block, '目标位 1'))
    if not entry_zone:
        entry_zone = _extract_bullet_value(decision_block, '建议入场区间')

    # ── 四、止盈目标 ──
    m = re.search(r'(?:第一阶段|目标)[^\d]*?(\d+\.?\d*)\s*元', content)
    if m:
        target_1 = m.group(1)
    if not target_1:
        target_1 = _first_price(_extract_bullet_value(decision_block, '目标位 1'))
    m = re.search(r'(?:映射|终极|中线)[^\d]*?(\d+\.?\d*)\s*[-–~至到]\s*(\d+\.?\d*)\s*元', content)
    if m:
        target_2 = f'{m.group(1)} - {m.group(2)}'
    elif not target_2:
        m = re.search(r'(?:映射|终极|中线)[^\d]*?(\d+\.?\d*)\s*元', content)
        if m:
            target_2 = m.group(1)
    if not target_2:
        target_2 = _first_price(_extract_bullet_value(decision_block, '目标位 2'))

    # ── ATR（注意不要和止损混淆！）──
    atr_14 = None
    m = re.search(r'ATR\s*\(?(\d+\.?\d*)\)?', content)
    if m:
        atr_14 = m.group(1)

    # ── 五、执行协议 ──
    watching_trigger = attack_trigger = abort_trigger = None
    m = re.search(r'\*\s*\*\*WATCH(?:ING)?\*?\*?[：:]\s*(.+?)(?=\n\*|\n---|\Z)', content, re.DOTALL)
    if m:
        watching_trigger = m.group(1).strip().replace('\n', ' ')[:150]
    m = re.search(r'\*\s*\*\*ATTACK\*?\*?[：:]\s*(.+?)(?=\n\*|\n---|\Z)', content, re.DOTALL)
    if m:
        attack_trigger = m.group(1).strip().replace('\n', ' ')[:150]
    m = re.search(r'\*\s*\*\*ABORT\*?\*?[：:]\s*(.+?)(?=\n\*|\n---|\Z)', content, re.DOTALL)
    if m:
        abort_trigger = m.group(1).strip().replace('\n', ' ')[:150]
    if not attack_trigger:
        attack_trigger = _extract_scenario_value(scenario_block, 'A 剧本', '触发条件')
    if not watching_trigger:
        watching_trigger = _extract_scenario_value(scenario_block, 'B 剧本', '触发条件') or _extract_scenario_value(scenario_block, 'B 剧本', '减仓/退出前提')
    if not abort_trigger:
        abort_trigger = _extract_scenario_value(scenario_block, 'C 剧本', '触发条件')
    if abort_trigger and not re.search(r'\d+\.?\d*', abort_trigger):
        abort_trigger = (
            _extract_price_sentence(invalidation_block, ('击穿', '跌破', '失守', '破位'))
            or _extract_bullet_value(position_block, '若低开应对')
            or _extract_bullet_value(position_block, '若跌破防守位应对')
            or abort_trigger
        )
    watching_action = _extract_bullet_value(position_block, '减仓逻辑')
    attack_action = None
    attack_action = _extract_scenario_value(scenario_block, 'A 剧本', '对应动作')
    abort_action = _extract_bullet_value(position_block, '退出逻辑')
    if not abort_action:
        abort_action = _extract_scenario_value(scenario_block, 'C 剧本', '对应动作')
    abort_time = None
    m = re.search(r'(\d{1,2}:\d{2}\s*前无法收回\s*\d+\.?\d*(?:\s*且承接匮乏)?)', position_block)
    if m:
        abort_time = m.group(1).strip()
    if not abort_time:
        abort_time = None

    # ── 判断持仓状态 ──
    position_state_text = _extract_bullet_value(position_block, '当前持仓状态')
    shares = _extract_int(position_state_text)
    flat_position = bool(re.search(r'(?<!\d)0\s*股|已清仓|空仓|无持仓|清空|清仓|归零|0\s*%', position_state_text))
    if shares is not None and shares > 0:
        flat_position = False
    is_position = (
        bool(re.search(r'持仓状态|持仓应对|加仓|回补|HOLD|ADD', content))
        or (shares is not None and shares > 0)
    ) and not flat_position and not gemini_watch_report_style
    action = 'HOLD' if is_position else 'WATCH'
    action_text = (
        _extract_bullet_value(decision_block, '当前最佳操作方向')
        or _extract_bullet_value(decision_block, '操作方向')
        or _extract_bullet_value(decision_block, '推荐方式')
    )
    if re.search(r'空仓|不参与|观望', action_text):
        action = 'WATCH'
    elif '减仓' in action_text or '退出' in action_text or '离场' in action_text:
        action = 'REDUCE/EXIT'
    elif re.search(r'BUY|突击|猎杀', content[:500]):
        action = 'BUY'

    # ── 固定格式报告语义层：供 Gemini 剧本前瞻、盘中诊断和紧急哨兵消费 ──
    current_mode = (
        _extract_bullet_value(decision_block, '推荐方式')
        or _extract_bullet_value(content, '适用模式')
        or action_text
    )
    position_zone = _extract_bullet_value(position_block, '持仓处于进攻区/防守区/危险区')
    need_reduce = _extract_bullet_value(position_block, '是否需要减仓')
    need_exit = _extract_bullet_value(position_block, '是否需要退出')
    entry_advice = _extract_bullet_value(decision_block, '建议入场区间')
    position_advice = _extract_bullet_value(decision_block, '仓位建议')
    continue_overnight = _extract_bullet_value(decision_block, '是否适合隔夜继续持有')
    semantic_action = action
    flat_or_no_participation = re.search(
        r'(?<!\d)0\s*股|已清仓|空仓|无持仓|清空|清仓|归零|0\s*%|不参与|不出手',
        ' '.join([position_state_text, entry_advice]),
    )
    if flat_position or (not is_position and flat_or_no_participation):
        semantic_action = 'WATCH_FLAT'
    elif action == 'REDUCE/EXIT':
        semantic_action = 'REDUCE_EXIT'
    elif re.search(r'动态止盈|保护.*利润|利润保护|减仓|防守|退出|保守', ' '.join([current_mode, action_text, position_zone, need_reduce, need_exit, position_advice])):
        semantic_action = 'PROTECT_PROFIT'
    elif not is_position and entry_advice:
        semantic_action = 'WATCH_ENTRY'

    execution_rules = {
        'high_open': _extract_bullet_value(position_block, '若高开应对'),
        'low_open': _extract_bullet_value(position_block, '若低开应对'),
        'surge_fade': _extract_bullet_value(position_block, '若冲高回落应对'),
        'weak_to_strong': _extract_bullet_value(position_block, '若弱转强应对'),
        'break_defense': _extract_bullet_value(position_block, '若跌破防守位应对'),
    }
    execution_rules = {k: v for k, v in execution_rules.items() if v}
    forbidden_actions = _extract_bullet_lines(_extract_section(forbidden_section_no))
    position_state = {
        'raw': position_state_text,
        'has_position': bool(is_position),
        'is_flat': bool(flat_position),
        'shares': shares,
        'available_shares': shares,
        'cost': _first_price(position_state_text.split('成本', 1)[1]) if '成本' in position_state_text else None,
        'risk_evaluation': _extract_bullet_value(position_block, '当前仓位风险评价'),
        'zone': position_zone,
        'continue_holding': _extract_bullet_value(position_block, '是否继续持有'),
        'need_reduce': need_reduce,
        'need_exit': need_exit,
    }
    key_lines = {
        'observe': _extract_labeled_price(position_block, '关键观察价位'),
        'defense': _extract_labeled_price(position_block, '关键防守价位'),
        'suggested_defense_zone': _extract_bullet_value(decision_block, '建议防守区间'),
        'target_1': target_1,
        'target_2': target_2,
        'resistance': resistance,
        'support': support,
    }
    report_semantics = {
        'semantic_action': semantic_action,
        'trade_mode': current_mode,
        'primary_intent': action_text,
        'entry_advice': entry_advice,
        'position_advice': position_advice,
        'continue_overnight': continue_overnight,
        'position_state': position_state,
        'key_lines': key_lines,
        'execution_rules': execution_rules,
        'forbidden_actions': forbidden_actions,
        'manual_decision_only': True,
        'read_only_boundary': 'no_auto_trade_no_ai_gate',
    }

    # ── 战场摘要 ──
    battle_summary = _extract_bullet_value(summary_block, '执行重点')
    if battle_summary:
        core_signal = _extract_bullet_value(summary_block, '核心信号')
        core_action = _extract_bullet_value(summary_block, '核心动作')
        confirm = _extract_bullet_value(summary_block, '关键确认信号')
        extras = [x for x in (battle_summary, core_signal, core_action, confirm) if x]
        battle_summary = ' '.join(extras)[:180]
    else:
        summary_line = _extract_bullet_value(summary_block, '今晚结论一句话')
        if summary_line:
            battle_summary = summary_line[:180]
        else:
            battle_parts = []
            if stock_name:
                battle_parts.append(stock_name)
            if wyckoff_phase:
                battle_parts.append(wyckoff_phase[:40])
            if entry_zone:
                battle_parts.append(f'伏击区:{entry_zone}')
            if stop_loss:
                battle_parts.append(f'止损:{stop_loss}')
            if target_1:
                battle_parts.append(f'目标:{target_1}')
            battle_summary = '｜'.join(battle_parts) if battle_parts else f'[规则解析] {fname}'

    key_price_events = []
    for label in ('UTAD + 明确成立', 'SOW + 明确成立', 'Phase E + 候选成立'):
        value = _extract_bullet_value(structure_block, label)
        if value:
            key_price_events.append(value[:80])
    volume_signal = _extract_bullet_value(fact_block, '主力资金事实')
    money_flow_signal = _extract_bullet_value(fact_block, '板块位阶事实')
    catalyst = _extract_bullet_value(fact_block, '财务事实')

    print(f'  [Fallback V2] {fname} → 威科夫:{wyckoff_phase} 止损:{stop_loss} 入场:{entry_zone}')

    # ── 统一清理残留标记 ──
    def _clean(v):
        if not isinstance(v, str):
            return v
        v = v.replace('**', '').strip()
        v = _strip_citations(v)
        return v.strip()

    result = {
        'ts_code':              code,
        'stock_name':           stock_name,
        'is_position':          is_position,
        'action':               action,
        'confidence':           None,
        'wyckoff_phase':        wyckoff_phase,
        'phase_summary':        phase_summary,
        'composite_man_intent': composite_man,
        'watching_trigger':     watching_trigger,
        'watching_action':      watching_action,
        'attack_trigger':       attack_trigger,
        'attack_action':        attack_action,
        'abort_trigger_space':  abort_trigger,
        'abort_trigger_time':   abort_time,
        'abort_action':         abort_action or ('全线止损撤防' if stop_loss else None),
        'entry_zone':           entry_zone,
        'stop_loss':            stop_loss,
        'target_1':             target_1,
        'target_2':             target_2,
        'support':              support,
        'resistance':           resistance,
        'vwap':                 None,
        'ma20':                 None,
        'position_limit_pct':   position_limit_pct,
        'atr_14':               atr_14,
        'semantic_action':      semantic_action,
        'trade_mode':           current_mode,
        'position_state':       position_state,
        'key_lines':            key_lines,
        'execution_rules':      execution_rules,
        'forbidden_actions':    forbidden_actions,
        'report_semantics':     report_semantics,
        'volume_signal':        volume_signal,
        'money_flow_signal':    money_flow_signal,
        'key_price_events':     key_price_events,
        'catalyst':             catalyst,
        'battle_summary':       battle_summary,
        'notes':                '[规则解析V2] AI解析失败，已通过结构化规则提取全部字段',
    }
    return {k: _clean(v) if isinstance(v, str) else v for k, v in result.items()}


def parse_tactics_with_ai(tactics: list[dict], pos_codes: list[str], new_codes: list[str]) -> dict:
    """
    逐文件深度解析战术，合并结果。
    返回 {'position_tactics': {...}, 'new_stock_tactics': {...}, 'rich_analysis': {...}}
    rich_analysis 保存每只股票的完整深度解析，供 show/brain 使用。
    """
    if not tactics:
        return {'position_tactics': {}, 'new_stock_tactics': {}, 'key_watch_points': [],
                'rich_analysis': {}}

    position_tactics  = {}
    new_stock_tactics = {}
    rich_analysis     = {}
    key_watch_points  = []

    for t in tactics:
        fname   = t['filename']
        content = t['content']
        print(f'  [解析] {fname} ...')

        parsed = _parse_single_tactic(fname, content, pos_codes, new_codes)

        ts_code = parsed.get('ts_code') or ''
        # 标准化代码格式（补后缀）
        if ts_code and '.' not in ts_code:
            if ts_code.startswith('6'):
                ts_code = ts_code + '.SH'
            else:
                ts_code = ts_code + '.SZ'
        if not ts_code:
            # 最后从文件名抢救
            m = re.search(r'([036]\d{5})', fname)
            if m:
                ts_code = m.group(1) + ('.SH' if m.group(1).startswith('6') else '.SZ')

        if not ts_code:
            print(f'  [跳过] 无法识别股票代码: {fname}')
            continue

        # 保存完整深度解析
        rich_analysis[ts_code] = parsed

        # 判断是持仓还是新标的
        is_pos = parsed.get('is_position', False) or (ts_code in pos_codes)
        action = parsed.get('action', 'WATCH')

        if is_pos or ts_code in pos_codes:
            position_tactics[ts_code] = {
                'action':     action,
                'semantic_action': parsed.get('semantic_action'),
                'trade_mode': parsed.get('trade_mode'),
                'support':    parsed.get('support'),
                'resistance': parsed.get('resistance'),
                'stop_loss':  parsed.get('stop_loss'),
                'target':     parsed.get('target_1'),
                'target_2':   parsed.get('target_2'),
                'entry_zone': parsed.get('entry_zone'),
                'wyckoff_phase':      parsed.get('wyckoff_phase'),
                'phase_summary':      parsed.get('phase_summary'),
                'composite_man':      parsed.get('composite_man_intent'),
                'watching_trigger':   parsed.get('watching_trigger'),
                'attack_trigger':     parsed.get('attack_trigger'),
                'abort_trigger':      parsed.get('abort_trigger_space'),
                'battle_summary':     parsed.get('battle_summary'),
                'notes':              parsed.get('notes'),
                'confidence':         parsed.get('confidence'),
                'position_limit_pct': parsed.get('position_limit_pct'),
                'atr_14':             parsed.get('atr_14'),
                'position_state':     parsed.get('position_state'),
                'key_lines':          parsed.get('key_lines'),
                'execution_rules':    parsed.get('execution_rules'),
                'forbidden_actions':  parsed.get('forbidden_actions'),
                'report_semantics':   parsed.get('report_semantics'),
            }
        else:
            new_stock_tactics[ts_code] = {
                'action':     action,
                'semantic_action': parsed.get('semantic_action'),
                'trade_mode': parsed.get('trade_mode'),
                'entry_zone': parsed.get('entry_zone'),
                'support':    parsed.get('support'),
                'resistance': parsed.get('resistance'),
                'stop_loss':  parsed.get('stop_loss'),
                'target':     parsed.get('target_1'),
                'target_2':   parsed.get('target_2'),
                'wyckoff_phase':      parsed.get('wyckoff_phase'),
                'phase_summary':      parsed.get('phase_summary'),
                'composite_man':      parsed.get('composite_man_intent'),
                'watching_trigger':   parsed.get('watching_trigger'),
                'attack_trigger':     parsed.get('attack_trigger'),
                'abort_trigger':      parsed.get('abort_trigger_space'),
                'battle_summary':     parsed.get('battle_summary'),
                'notes':              parsed.get('notes'),
                'confidence':         parsed.get('confidence'),
                'position_limit_pct': parsed.get('position_limit_pct'),
                'atr_14':             parsed.get('atr_14'),
                'position_state':     parsed.get('position_state'),
                'key_lines':          parsed.get('key_lines'),
                'execution_rules':    parsed.get('execution_rules'),
                'forbidden_actions':  parsed.get('forbidden_actions'),
                'report_semantics':   parsed.get('report_semantics'),
            }

        # 收集关注要点
        events = parsed.get('key_price_events') or []
        if isinstance(events, list):
            key_watch_points.extend(events[:2])
        if parsed.get('battle_summary'):
            key_watch_points.append(f'{ts_code}: {parsed["battle_summary"][:60]}')

        print(f'  [完成] {ts_code} → {action}'
              + (f' | 威科夫: {parsed.get("wyckoff_phase")}' if parsed.get('wyckoff_phase') else ''))

    return {
        'position_tactics':  position_tactics,
        'new_stock_tactics': new_stock_tactics,
        'key_watch_points':  list(dict.fromkeys(key_watch_points))[:10],  # 去重保序
        'rich_analysis':     rich_analysis,
    }


# ── 文件分类 ─────────────────────────────────────────────

# 投喂文件的额外源目录（用户手动放入的分析报告）
FEED_SOURCE_DIR = '/Users/guard-pig/Documents/投喂文件'


def classify_feed_files() -> dict:
    """
    将 intel_feed/ + 投喂文件/ 中的文件分为四类：
      tactics      ← 含6位股票代码（威科夫战术文件）
      theme_report ← 含"主题热度"且不含"高胜率"
      highwin      ← 含"高胜率"
      report       ← 其他研报
    V8.1: 同时扫描 intel_feed/ 和 投喂文件/ 两个源目录，
          投喂文件/下的同名文件优先（更新版本）。
    返回 {类别: [{'filename', 'content'}, ...]}
    """
    result = {'tactics': [], 'theme_report': [], 'highwin': [], 'report': []}

    # ── 收集所有候选文件（投喂文件目录优先覆盖 intel_feed）──
    file_map = {}  # fname -> fpath（同名文件后者覆盖前者）
    scan_dirs = [FEED_PATH]
    if os.path.isdir(FEED_SOURCE_DIR):
        scan_dirs.append(FEED_SOURCE_DIR)

    for scan_dir in scan_dirs:
        if not os.path.exists(scan_dir):
            continue
        for fname in sorted(os.listdir(scan_dir)):
            fpath = os.path.join(scan_dir, fname)
            if not os.path.isfile(fpath):
                continue
            if not fname.endswith(('.txt', '.md', '.pdf', '.docx')):
                continue
            if fname.startswith('.'):
                continue
            # 投喂文件目录的文件覆盖 intel_feed 的同名文件
            file_map[fname] = fpath

    if not file_map:
        print('  [分类] 无文件可处理')
        return result

    print(f'  [分类] 扫描到 {len(file_map)} 个候选文件')

    for fname, fpath in sorted(file_map.items()):
        try:
            content = ''
            if fname.endswith(('.txt', '.md')):
                with open(fpath, encoding='utf-8', errors='replace') as f:
                    content = f.read()
            elif fname.endswith('.pdf'):
                try:
                    import subprocess
                    r = subprocess.run(['pdftotext', fpath, '-'], capture_output=True, timeout=15)
                    content = r.stdout.decode('utf-8', errors='replace')
                except Exception:
                    content = f'[PDF: {fname}]'
            entry = {'filename': fname, 'content': content}
            src_tag = '投喂' if FEED_SOURCE_DIR in fpath else 'feed'
            # 优先按文件名关键词分类，避免日期中的数字误判为战术文件
            if not content.strip():
                print(f'  [分类] {fname} → 跳过（空文件）')
                continue
            elif '高胜率' in fname:
                result['highwin'].append(entry)
                label = '高胜率'
            elif '主题热度' in fname:
                result['theme_report'].append(entry)
                label = '主题热度'
            elif re.search(r'\d{6}', fname):
                # 文件名含6位股票代码 → 战术文件（比内容匹配更精确）
                result['tactics'].append(entry)
                label = '战术'
            elif re.search(r'\d{6}', content[:500]):
                result['tactics'].append(entry)
                label = '战术'
            else:
                result['report'].append(entry)
                label = '研报'
            print(f'  [分类] [{src_tag}] {fname} → {label} ({len(content)}字)')
        except Exception as e:
            print(f'  [分类] {fname} 读取失败: {e}')
    return result


# ── 2-A. 主题热度文件解析（规则解析器）────────────────────────

def parse_theme_report(files: list[dict]) -> dict:
    """
    纯规则解析主题热度文件（无需AI）。
    直接从结构化 Markdown 提取所有字段。
    """
    empty = {
        'market_bucket': '未知', 'market_confidence': 0,
        'above_ma5_ratio': 0, 'down_count': 0, 'highest_board': 0,
        'avg_index_ret_pct': 0,
        'position_limit_hint': None,
        'sector_tiers': {'leading': [], 'watching': [], 'avoid': [], 'decay': []},
        'overnight_risk': {},
        'strategy_win_rates': {},
        'watch_candidates': [],
        'risk_advice': '',
        'market_summary': '',
    }
    if not files:
        return empty

    result = dict(empty)
    tiers  = {'leading': [], 'watching': [], 'avoid': [], 'decay': []}

    for f in files:
        fname   = f['filename']
        content = f['content']
        print(f'  [主题热度] 解析 {fname} ...')

        # ── 市场分桶 ──────────────────────────────────────────
        m = re.search(r'阶段=([^｜\s（(]+)｜分桶=([^｜\s（(]+)', content)
        if m:
            result['market_bucket'] = m.group(1).strip('（(') + '/' + m.group(2).strip('）)')
        m_conf = re.search(r'置信度[=\s]+([0-9.]+)', content)
        if m_conf:
            result['market_confidence'] = float(m_conf.group(1))

        for pat, key in [
            (r'above_ma5_ratio_pct[=达]([0-9.]+)',  'above_ma5_ratio'),
            (r'down_count[=达]([0-9]+)',             'down_count'),
            (r'highest_board[=达]([0-9.]+)',         'highest_board'),
            (r'avg_index_ret_pct[=达]([0-9.]+)',     'avg_index_ret_pct'),
        ]:
            m2 = re.search(pat, content)
            if m2:
                result[key] = float(m2.group(1))

        # ── 风控建议 ──────────────────────────────────────────
        m = re.search(r'调整动作：市场阶段风险标签：[^；]+；([^；]{10,80})', content)
        if m:
            result['risk_advice'] = m.group(1).strip()
        if not result['risk_advice']:
            m = re.search(r'不做一致追涨[^。]{0,60}', content)
            if m:
                result['risk_advice'] = m.group(0).strip()
        m = re.search(r'单票仓位上限[=：:\s]+([0-9.]+)', content)
        if m:
            try:
                result['position_limit_hint'] = float(m.group(1))
            except Exception:
                pass

        # ── 隔夜风险表 ────────────────────────────────────────
        overnight = {}
        tier_map  = {'领涨': 'leading', '观察': 'watching',
                     '避免': 'avoid',   '退潮': 'decay'}

        for row in re.finditer(
            r'\|\s*([^|]+?)\s*\|\s*\w+\s*\|\s*([^|]+?)\s*\|\s*\d+\s*\|[^|]+\|[^|]+\|[^|]+\|\s*([+-]?\d+\.\d+)\s*\|',
            content
        ):
            name    = row.group(1).strip()
            tier_cn = row.group(2).strip()
            penalty = float(row.group(3))
            if name and tier_cn in tier_map:
                tier_key = tier_map[tier_cn]
                entry = {'name': name, 'next_day_penalty': penalty}
                # 避免重复
                if not any(x['name'] == name for x in tiers[tier_key]):
                    tiers[tier_key].append(entry)
                if abs(penalty) > 0.01:
                    overnight[name] = penalty

        result['overnight_risk'] = overnight
        result['sector_tiers']   = tiers

        # 策略胜率 - 逐行解析避免回溯
        win_rates = {}
        targets = ['区间均值回归','回调反弹','趋势突破','低位吸筹','资金跟随','事件动量']
        for ln in content.splitlines():
            for name_cn in targets:
                if name_cn not in ln:
                    continue
                nums = re.findall(r'胜率=([0-9.]+)%[^)]*平均收益=([0-9.-]+)%', ln)
                if len(nums) >= 3:
                    win_rates[name_cn] = {
                        't1_winrate':    float(nums[0][0]),
                        't1_avg_return': float(nums[0][1]),
                        't3_winrate':    float(nums[1][0]),
                        't3_avg_return': float(nums[1][1]),
                        't5_winrate':    float(nums[2][0]),
                        't5_avg_return': float(nums[2][1]),
                    }
        result['strategy_win_rates'] = win_rates

        # ── 主控关注清单（主题热度文件版）────────────────────
        candidates = []
        # 匹配格式: "  - 600105 永鼎股份｜均线回调｜资金跟随｜entry"
        stock_blocks = re.split(r'  - (\d{6})\s+', content)
        i = 1
        while i < len(stock_blocks) - 1:
            code6   = stock_blocks[i].strip()
            block   = stock_blocks[i+1]
            # 名称和标签
            first_line = block.split('\n')[0]
            parts = first_line.split('｜')
            name     = parts[0].strip() if parts else ''
            strategy = '｜'.join(parts[1:-1]) if len(parts) > 2 else ''
            action   = parts[-1].strip() if parts else ''

            entry_c = entry_a = pos = bear_score = None
            stop_ind = stop_sec = entry_reason = risks = ''

            m = re.search(r'价格区间（保守）：([0-9.]+)', block)
            if m: entry_c = float(m.group(1))
            m = re.search(r'价格区间（激进）：([0-9.]+)', block)
            if m: entry_a = float(m.group(1))
            m = re.search(r'仓位：([0-9.]+)', block)
            if m: pos = float(m.group(1))
            m = re.search(r'空头观点.*?评分:([0-9.]+)', block)
            if m: bear_score = float(m.group(1))
            m = re.search(r'失效：(.+?)(?=\s+-|\Z)', block, re.DOTALL)
            if m: stop_ind = m.group(1).strip()[:120]
            m = re.search(r'风险：(.+?)(?=\s+-|\Z)', block, re.DOTALL)
            if m: risks = m.group(1).strip()[:120]
            m = re.search(r'推理依据：(.+?)(?=|\Z)', block)
            if m: entry_reason = m.group(1).strip()

            suffix = '.SH' if code6.startswith('6') else '.SZ'
            candidates.append({
                'code':               code6,
                'ts_code':            code6 + suffix,
                'name':               name,
                'strategy':           strategy,
                'action':             action,
                'entry_conservative': entry_c,
                'entry_aggressive':   entry_a,
                'position_size':      pos,
                'stop_individual':    stop_ind,
                'bear_score':         bear_score,
                'risks':              risks,
                'entry_reason':       entry_reason,
                'confidence':         max(0.0, min(1.0, 0.7 - (bear_score or 0) * 0.05))
            })
            i += 2

        result['watch_candidates'] = candidates
        m = re.search(r'市场状态:\s*(.+?)(?=|\|)', content)
        if m:
            result['market_summary'] = m.group(1).strip()


        # ── 新增：提取风险主题列表 ──
        risk_themes = []
        for rm in re.finditer(
            r'- \*\*([^*]+)\*\*\uff1a(.+?)(?=\n- \*\*|\n###|\Z)', content, re.DOTALL
        ):
            theme_name = rm.group(1).strip()
            desc = rm.group(2).strip().replace('\n', ' ')[:120]
            risk_themes.append(theme_name + ': ' + desc)
        result['risk_themes'] = risk_themes[:8]

        # ── 新增：提取退潮预警列表（锚定到"退潮预警"标题后） ──
        decay_warnings = []
        decay_section_match = re.search(r'###?\s*⚠️\s*退潮预警\s*\n', content)
        if decay_section_match:
            decay_section = content[decay_section_match.end():]
            for dw in re.finditer(
                r'(\d+)\.\s+([^\uff5c]+)\uff5c[^\uff5c]+\uff5c\u8d8b\u52bf\u8bc4\u5206=([\d.]+)\uff5c3\u65e5\u53d8\u5316=([\-\d.]+)',
                decay_section
            ):
                dname = dw.group(2).strip()
                dscore = dw.group(3)
                dchg = dw.group(4)
                decay_warnings.append(dname + '(评分' + dscore + ',变化' + dchg + ')')
        result['decay_warnings'] = decay_warnings[:6]

        # ── 新增：提取行业榜 TOP ──
        industry_rankings = []
        for ir in re.finditer(
            r'(\d+)\.\s+([^\uff08\n]+)\uff08\u70ed\u5ea6=(\d+)\uff5c\u8d8b\u52bf=([^\uff09]+)\uff09',
            content
        ):
            industry_rankings.append({
                'name': ir.group(2).strip(),
                'heat': int(ir.group(3)),
                'trend': ir.group(4).strip()
            })
        result['industry_rankings'] = industry_rankings[:5]


        print(f'  市场状态: {result["market_bucket"]} | MA5以上占比: {result["above_ma5_ratio"]}%')
        print(f'  \u98ce\u9669\u4e3b\u9898: {len(risk_themes)} | \u9000\u6f6e\u9884\u8b66: {len(decay_warnings)} | \u884c\u4e1a\u699c: {len(industry_rankings)}')

    return result


# ── 2-B. 高胜率个股文件解析（规则解析器）────────────────────

def parse_highwin_stocks(files: list[dict]) -> list[dict]:
    """
    纯规则解析高胜率个股文件（无需AI）。
    提取每只股票的完整结构化信息。
    """
    if not files:
        return []

    all_stocks = []

    for f in files:
        fname   = f['filename']
        content = f['content']
        print(f'  [高胜率] 解析 {fname} ...')

        # 按股票代码切分
        # 合并两种格式：主控清单'  - 600105' 和主题板块'1. 002815'
        normalized = re.sub(r'\n\d+\.\s+(\d{6})\s+', r'\n  - \1 ', content)
        stock_blocks = re.split(r'\n  - (\d{6})\s+', normalized)
        i = 1
        while i < len(stock_blocks) - 1:
            code6 = stock_blocks[i].strip()
            block = stock_blocks[i+1]
            first_line = block.split('\n')[0]
            parts    = first_line.split('｜')
            name     = parts[0].strip() if parts else ''
            strategy = ''
            action   = ''
            confidence_hint = None
            source_hint = ''
            if len(parts) >= 4 and parts[-2].startswith('置信度=') and parts[-1].startswith('来源='):
                strategy = '｜'.join(parts[1:-2]).strip()
                action = parts[-3].strip()
                try:
                    confidence_hint = float(parts[-2].split('=', 1)[1].strip())
                except Exception:
                    confidence_hint = None
                source_hint = parts[-1].split('=', 1)[1].strip()
            elif len(parts) >= 3:
                strategy = '｜'.join(parts[1:-1]).strip()
                action = parts[-1].strip()
            elif len(parts) == 2:
                strategy = parts[1].strip()

            def _get(pattern, text, cast=str, default=None):
                m = re.search(pattern, text)
                if m:
                    try: return cast(m.group(1).strip())
                    except: pass
                return default

            entry_c    = _get(r'价格区间（保守）：([0-9.]+)',  block, float)
            entry_a    = _get(r'价格区间（激进）：([0-9.]+)',  block, float)
            pos        = _get(r'仓位：([0-9.]+)',              block, float)
            bear_score = _get(r'[（(]评分[:：]\s*([0-9.]+)', block, float)
            bear_concl = _get(r'结论[:：]\s*([^）)\n,]+)', block)
            rsi        = _get(r'RSI_14=([0-9.]+)',             block, float)
            mf_1d      = _get(r'资金流_1日=([0-9.-]+)',        block, float)
            mf_3d      = _get(r'(?:资金流_3日合计|flow_recent_3d_sum)=([0-9.-]+)', block, float)
            mf_5d      = _get(r'5日资金流合计=([0-9.-]+)',     block, float)
            vwap_pos   = _get(r'VWAP位置=([0-9.]+)',           block, float)
            pop_change = _get(r'人气排名改善_3日=([0-9.-]+)',  block, float)
            turnover   = _get(r'换手率=([0-9.]+)',             block, float)

            stop_ind = _extract_labeled_value(block, '止损') or _extract_labeled_value(block, '失效')
            stop_ind = _dedup_joined_text(stop_ind)[:240] if stop_ind else ''

            risks      = _dedup_joined_text(_extract_labeled_value(block, '风险'))[:220]
            entry_why  = _extract_labeled_value(block, '推理依据')
            buy_point  = _extract_labeled_value(block, '买点')
            buy_reason, next_verify = _split_buy_point_and_verify(buy_point)
            if not next_verify:
                next_verify = _get(r'(次日(?:09:30-09:40|9:30-10:00|09:30-10:00)[^\n]{0,240})', block, str, '')

            # 置信度
            conf = confidence_hint or _get(r'置信度=([0-9.]+)', block, float)
            if not conf:
                conf = max(0.0, min(1.0, 0.7 - (bear_score or 0) * 0.05))

            ts_code = _normalize_ts_code(code6)
            all_stocks.append({
                'code':               code6,
                'ts_code':            ts_code,
                'name':               name,
                'strategy_type':      strategy,
                'action':             action or 'WATCH',
                'source':             source_hint,
                'confidence':         conf,
                'entry_conservative': entry_c,
                'entry_aggressive':   entry_a,
                'position_size':      pos or 0.05,
                'stop_individual':    stop_ind,
                'bear_score':         bear_score or 0.0,
                'bear_conclusion':    bear_concl or '',
                'next_day_verify':    next_verify,
                'entry_reason':       entry_why or buy_reason,
                'risks':              risks,
                'key_indicators': {
                    'money_flow_1d':          mf_1d,
                    'money_flow_3d':          mf_3d,
                    'money_flow_5d':          mf_5d,
                    'rsi_14':                 rsi,
                    'vwap_position':          vwap_pos,
                    'popular_rank_change_3d': pop_change,
                    'turnover_rate':          turnover,
                },
            })
            i += 2

        print(f'  [高胜率] {fname} → {len(all_stocks)} 只股票')

    # 去重（保留 confidence 最高）
    # 去重：优先保留有 bear_score 的记录（主控清单），其次保留 confidence 最高的
    dedup = {}
    for s in all_stocks:
        c = s.get('code', '')
        if not c: continue
        existing = dedup.get(c)
        if existing is None:
            dedup[c] = s
        else:
            new_bear = s.get('bear_score') or 0
            old_bear = existing.get('bear_score') or 0
            # 有评分的优先；评分相同时取confidence高的
            if new_bear > 0 and old_bear == 0:
                s['confidence'] = max(s.get('confidence',0), existing.get('confidence',0))
                dedup[c] = s
            elif new_bear == 0 and old_bear > 0:
                existing['confidence'] = max(existing.get('confidence',0), s.get('confidence',0))
            elif s.get('confidence', 0) > existing.get('confidence', 0):
                s['bear_score'] = s.get('bear_score') or existing.get('bear_score') or 0
                dedup[c] = s
    return list(dedup.values())


# ── 应用层 A：市场状态写入 ──────────────────────────────────

def auto_apply_market_regime(market_regime: dict) -> None:
    """
    将市场状态写入 track/market_regime.json。
    供 jaeger_v28_scanner、jaeger_monitor、yoga_brain_v3 读取。
    """
    if not market_regime or not market_regime.get('market_bucket'):
        return

    bucket = market_regime.get('market_bucket', '未知')

    # 根据市场状态自动推断策略偏好
    strategy_pref = _infer_strategy_preference(market_regime)

    output = {
        'date':              datetime.date.today().strftime('%Y%m%d'),
        'updated_at':        datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'market_bucket':     bucket,
        'market_confidence': market_regime.get('market_confidence', 0),
        'above_ma5_ratio':   market_regime.get('above_ma5_ratio', 0),
        'down_count':        market_regime.get('down_count', 0),
        'highest_board':     market_regime.get('highest_board', 0),
        'avg_index_ret_pct': market_regime.get('avg_index_ret_pct', 0),
        'market_summary':    market_regime.get('market_summary', ''),
        'risk_advice':       market_regime.get('risk_advice', ''),
        # 策略影响参数
        'position_limit_per_stock': strategy_pref['position_limit'],
        'preferred_strategies':     strategy_pref['preferred'],
        'avoid_strategies':         strategy_pref['avoid'],
        'strategy_win_rates':       market_regime.get('strategy_win_rates', {}),
    }

    _atomic_write(MARKET_REGIME_FILE, output)
    print(f'  [应用] market_regime.json → {bucket} | 单票仓位上限: {strategy_pref["position_limit"]:.0%}')


def _infer_strategy_preference(regime: dict) -> dict:
    """根据市场状态推断策略偏好和仓位上限"""
    bucket   = regime.get('market_bucket', '')
    ma5_ratio= regime.get('above_ma5_ratio', 50)
    win_rates= regime.get('strategy_win_rates', {})
    explicit_limit = regime.get('position_limit_hint')

    # 找出胜率最高的策略
    best_strategies = sorted(
        [(k, v.get('t3_winrate', 0)) for k, v in win_rates.items()],
        key=lambda x: x[1], reverse=True
    )
    preferred = [s[0] for s in best_strategies[:3]]
    avoid     = [s[0] for s in best_strategies[-2:]] if len(best_strategies) > 3 else []

    # 仓位上限
    if isinstance(explicit_limit, (int, float)) and 0 < explicit_limit <= 1:
        pos_limit = explicit_limit
    elif '弱势' in bucket or ma5_ratio < 25:
        pos_limit = 0.03
    elif '分歧' in bucket or '震荡' in bucket or ma5_ratio < 40:
        pos_limit = 0.05
    elif '趋势' in bucket and ma5_ratio > 60:
        pos_limit = 0.12
    else:
        pos_limit = 0.08

    return {'position_limit': pos_limit, 'preferred': preferred, 'avoid': avoid}


# ── 应用层 B：板块过滤器写入 ──────────────────────────────

def auto_apply_sector_filter(market_regime: dict) -> None:
    """
    将板块黑白名单写入 track/sector_filter.json。
    供 jaeger_v28_scanner、jaeger_hot_money 读取。
    """
    tiers = market_regime.get('sector_tiers', {})
    overnight = market_regime.get('overnight_risk', {})

    avoid_sectors   = [s['name'] for s in tiers.get('avoid', []) + tiers.get('decay', [])]
    leading_sectors = [s['name'] for s in tiers.get('leading', [])]
    watch_sectors   = [s['name'] for s in tiers.get('watching', [])]

    output = {
        'date':       datetime.date.today().strftime('%Y%m%d'),
        'updated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'avoid_sectors':   avoid_sectors,    # 扫描器降权或跳过
        'leading_sectors': leading_sectors,  # 扫描器加权
        'watch_sectors':   watch_sectors,
        'overnight_risk':  overnight,        # 隔夜风险惩罚值（越负越危险）
        'tier_detail':     tiers,
    }

    _atomic_write(SECTOR_FILTER_FILE, output)
    print(f'  [应用] sector_filter.json → 避免{len(avoid_sectors)}个 领涨{len(leading_sectors)}个')


# ── 应用层 C：高胜率个股自动写入 watch_list ──────────────

def auto_apply_watchlist(highwin_stocks: list[dict], min_confidence: float = 0.50) -> int:
    """
    将高胜率个股中 confidence >= min_confidence 的票写入 positions.json watch_list。
    - 已在 positions 中的持仓票跳过
    - 已在 watch_list 中的已有来源为 intel_auto 的更新，否则保留
    - 返回新增/更新的数量
    """
    if not highwin_stocks:
        return 0

    pos_data = _load_positions()
    positions  = pos_data.get('positions', [])
    watch_list = pos_data.get('watch_list', [])

    pos_codes   = {p.get('ts_code', '').split('.')[0] for p in positions}
    watch_index = {w.get('ts_code', '').split('.')[0]: i for i, w in enumerate(watch_list)}

    added = updated = 0
    today = datetime.date.today().strftime('%Y-%m-%d')

    for s in highwin_stocks:
        raw_code   = str(s.get('code', '')).strip()
        confidence = float(s.get('confidence', 0) or 0)
        action     = s.get('action', '').upper()

        if not raw_code or confidence < min_confidence:
            continue
        if action in ('SKIP', 'ABORT', 'EXIT'):
            continue

        # 标准化代码
        if '.' not in raw_code:
            ts_code = _normalize_ts_code(raw_code)
        else:
            ts_code = _normalize_ts_code(raw_code)
        code6 = ts_code.split('.')[0]

        if code6 in pos_codes:
            continue  # 已有持仓，不动

        entry_cons = s.get('entry_conservative')
        entry_agg  = s.get('entry_aggressive')
        # 使用保守价格作为 add_price，若无则用激进
        price_ref  = entry_cons or entry_agg

        watch_entry = {
            'ts_code':      ts_code,
            'name':         s.get('name', ''),
            'add_price':    price_ref,
            'add_date':     today,
            'source':       'intel_auto',
            'confidence':   confidence,
            'strategy':     s.get('strategy_type', ''),
            'action':       action or 'WATCH',
            # 买点区间
            'entry_conservative': entry_cons,
            'entry_aggressive':   entry_agg,
            'position_size':      s.get('position_size', 0.05),
            # 双层止损
            'stop_individual':    s.get('stop_individual', ''),
            'stop_sector':        s.get('stop_sector', ''),
            # 次日验证窗口
            'next_day_verify':    s.get('next_day_verify', ''),
            # 风险
            'risks':        s.get('risks', ''),
            'bear_score':   s.get('bear_score', 0),
            'entry_reason': s.get('entry_reason', ''),
            'key_indicators': s.get('key_indicators', {}),
        }

        if code6 in watch_index:
            existing = watch_list[watch_index[code6]]
            if existing.get('source') == 'intel_auto':
                watch_list[watch_index[code6]] = watch_entry
                updated += 1
            # 非 intel_auto 来源的（手动添加）不覆盖
        else:
            watch_list.append(watch_entry)
            added += 1

    # 写回
    pos_data['watch_list'] = watch_list
    _atomic_write(POSITIONS_FILE, pos_data)
    print(f'  [应用] watch_list → 新增{added}只 更新{updated}只 '
          f'(confidence≥{min_confidence:.0%})')
    return added + updated


# ── 应用层 D：催化剂时间节点 ────────────────────────────────

def auto_apply_catalyst_calendar(tactics_parsed: dict) -> None:
    """
    从 rich_analysis 中提取催化剂时间节点，写入 catalyst_calendar.json。
    供 yoga_brain_v3 在接近日期时高亮提醒。
    """
    calendar = {}
    if os.path.exists(CATALYST_FILE):
        try:
            with open(CATALYST_FILE, encoding='utf-8') as f:
                calendar = json.load(f)
        except Exception:
            pass

    rich = tactics_parsed.get('rich_analysis', {})
    today_str = datetime.date.today().strftime('%Y-%m-%d')

    for code, analysis in rich.items():
        catalyst = analysis.get('catalyst', '')
        abort_time = analysis.get('abort_trigger_time', '')
        code6 = code.split('.')[0]

        events = []
        # 从 catalyst 和 abort_trigger_time 中提取日期
        date_pattern = r'(\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})'
        for text in [catalyst or '', abort_time or '']:
            for m in re.finditer(date_pattern, text):
                events.append({'date_text': m.group(), 'context': text[:80]})

        if events:
            calendar[code6] = {
                'ts_code':   code,
                'catalyst':  catalyst,
                'events':    events,
                'updated':   today_str,
            }

    _atomic_write(CATALYST_FILE, calendar)
    if calendar:
        print(f'  [应用] catalyst_calendar.json → {len(calendar)} 只票有时间节点')


# ── 应用层 E：护城河升级（动态止损 + 时间止损）──────────────

def update_moat_from_tactics(tactics_parsed: dict, all_codes: list[str]) -> dict:
    """
    从战术解析结果中提取 support/resistance/stop_loss，
    以及动态止损价（移动堡垒）和时间止损条件，更新 moat_config.json。
    """
    moat_config = {}
    if os.path.exists(MOAT_FILE):
        try:
            with open(MOAT_FILE, encoding='utf-8') as f:
                moat_config = json.load(f)
        except Exception:
            pass

    rich = tactics_parsed.get('rich_analysis', {})

    def _num(v):
        if not v:
            return None
        nums = re.findall(r'\d+(?:\.\d+)?', str(v))
        return float(nums[0]) if nums else None

    for section in ['position_tactics', 'new_stock_tactics']:
        for ts_code, entry in tactics_parsed.get(section, {}).items():
            ra = rich.get(ts_code, {})

            stop_loss = _num(ra.get('stop_loss')) or _num(entry.get('stop_loss'))

            ez = ra.get('entry_zone', '') or ''
            ez_parts = re.findall(r'\d+\.?\d*', ez.split(',')[0])
            if len(ez_parts) >= 2:
                low  = float(ez_parts[0])
                high = float(ez_parts[1])
            else:
                low  = _num(ra.get('support'))  or _num(entry.get('support'))
                high = _num(ra.get('resistance')) or _num(entry.get('resistance'))

            if not low and not stop_loss:
                continue

            moat_entry = {
                'moat_low':  low  or (stop_loss * 0.97 if stop_loss else 0),
                'moat_high': high or (low * 1.03 if low else 0),
                'stop_loss': stop_loss,
                'source':    'intel_auto',
                'updated':   datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
            }

            abort_space = ra.get('abort_trigger_space', '')
            abort_time  = ra.get('abort_trigger_time', '')
            if abort_space:
                moat_entry['abort_condition_space'] = abort_space
            if abort_time:
                moat_entry['abort_condition_time']  = abort_time

            t1 = _num(ra.get('target_1'))
            t2 = _num(ra.get('target_2'))
            if t1: moat_entry['target_1'] = t1
            if t2: moat_entry['target_2'] = t2

            trailing_trigger = None
            for field in ('notes', 'attack_trigger', 'abort_trigger_time', 'composite_man_intent'):
                txt = ra.get(field, '') or ''
                m = re.search(r'触及\s*(\d+\.?\d*).*?(?:上移止损|将止损上移|止损上移至)', txt)
                if m:
                    trailing_trigger = float(m.group(1))
                    break
            if trailing_trigger:
                moat_entry['trailing_stop_trigger'] = trailing_trigger
                moat_entry['trailing_stop_to'] = 'cost'

            moat_config[ts_code] = moat_entry

    _atomic_write(MOAT_FILE, moat_config)
    return moat_config


# ── 工具函数 ─────────────────────────────────────────────

def _atomic_write(filepath: str, data: dict) -> None:
    """原子写入 JSON 文件"""
    try:
        tmp = filepath + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, filepath)
    except Exception as e:
        print(f'[Intel] 写入失败 {filepath}: {e}')


# ── 2. 研报加载与摘要 ────────────────────────────────────

def load_reports() -> list[dict]:
    """
    加载 intel_feed/ 中的非战术文件（txt/md/pdf/docx）。
    全量读取文本文件，不截断。
    """
    reports = []
    if not os.path.exists(FEED_PATH):
        return reports
    for fname in sorted(os.listdir(FEED_PATH)):
        fpath = os.path.join(FEED_PATH, fname)
        if not os.path.isfile(fpath):
            continue
        if re.search(r'\d{6}', fname):
            continue   # 跳过战术文件（含6位代码）
        if fname.endswith(('.txt', '.md', '.pdf', '.docx')):
            try:
                content = ''
                if fname.endswith(('.txt', '.md')):
                    with open(fpath, encoding='utf-8', errors='replace') as f:
                        content = f.read()          # 全量读取
                elif fname.endswith('.pdf'):
                    try:
                        import subprocess
                        r = subprocess.run(['pdftotext', fpath, '-'],
                                           capture_output=True, timeout=15)
                        content = r.stdout.decode('utf-8', errors='replace')
                    except Exception:
                        content = f'[PDF文件: {fname}，无法解析]'
                elif fname.endswith('.docx'):
                    try:
                        import subprocess
                        r = subprocess.run(['python3', '-c',
                            f"import docx2txt; print(docx2txt.process('{fpath}'))"],
                            capture_output=True, timeout=15)
                        content = r.stdout.decode('utf-8', errors='replace')
                    except Exception:
                        content = f'[DOCX文件: {fname}，无法解析]'
                if content:
                    reports.append({'filename': fname, 'content': content})
                    print(f'  [研报] 加载: {fname} ({len(content)} 字)')
            except Exception:
                pass
    return reports


def summarize_reports(reports: list[dict]) -> dict:
    """
    逐份研报深度解析，合并提取热点板块/风险/机会/主题个股。
    每份报告单独 AI 解析，避免相互截断。
    """
    if not reports:
        return {'summary': '', 'hot_sectors': [], 'risk_warnings': [],
                'opportunities': [], 'key_events_tomorrow': [],
                'theme_stocks': [], 'high_win_stocks': []}

    all_hot, all_risk, all_opp, all_events = [], [], [], []
    all_theme_stocks, all_high_win_stocks   = [], []
    all_summaries = []

    for r in reports:
        fname   = r['filename']
        content = r['content']
        print(f'  [摘要] {fname} ...')

        prompt = f"""你是专业A股市场分析师。请深度分析以下情报文件，提取所有有价值的信息，严格按JSON格式输出。

===== 情报文件: {fname} =====
{content[:5000]}
===== 文件结束 =====

请输出以下JSON（所有列表字段尽量填充，不要留空数组）：
{{
  "summary": "200字以内核心摘要，重点提炼市场观点和操作建议",
  "market_state": "当前市场状态判断（牛市/震荡/弱势等）",
  "hot_sectors": ["热点板块1（附简要原因）", "板块2", "板块3", "板块4"],
  "weak_sectors": ["弱势板块1", "板块2"],
  "risk_warnings": ["风险提示1（具体描述）", "风险2", "风险3"],
  "opportunities": ["机会1（具体描述）", "机会2", "机会3"],
  "key_events_tomorrow": ["明日关注事件1", "事件2", "事件3"],
  "theme_stocks": [
    {{"code": "股票代码或null", "name": "股票名称", "reason": "入选理由", "action": "BUY/WATCH/SKIP"}}
  ],
  "high_win_stocks": [
    {{"code": "股票代码或null", "name": "股票名称", "reason": "高胜率理由", "entry_hint": "入场提示"}}
  ],
  "strategy_advice": "50字以内今日总体策略建议（仓位/节奏/方向）"
}}

只输出JSON，不要任何markdown标记、解释或前缀文字。"""

        result = call_ai(prompt, max_tokens=2000)
        parsed = parse_json_from_ai(result or '')
        if not parsed:
            print(f'  [警告] {fname} 研报解析返回空')
            continue

        if parsed.get('summary'):
            all_summaries.append(parsed['summary'])
        all_hot.extend(parsed.get('hot_sectors', []))
        all_risk.extend(parsed.get('risk_warnings', []))
        all_opp.extend(parsed.get('opportunities', []))
        all_events.extend(parsed.get('key_events_tomorrow', []))
        all_theme_stocks.extend(parsed.get('theme_stocks', []))
        all_high_win_stocks.extend(parsed.get('high_win_stocks', []))

    # 合并去重
    def _dedup(lst):
        seen, out = set(), []
        for item in lst:
            key = str(item)[:30]
            if key not in seen:
                seen.add(key)
                out.append(item)
        return out

    merged_summary = ' | '.join(all_summaries) if all_summaries else '研报解析完成'

    return {
        'summary':              merged_summary,
        'hot_sectors':          _dedup(all_hot)[:8],
        'weak_sectors':         _dedup([])[:4],
        'risk_warnings':        _dedup(all_risk)[:6],
        'opportunities':        _dedup(all_opp)[:6],
        'key_events_tomorrow':  _dedup(all_events)[:5],
        'theme_stocks':         all_theme_stocks[:20],
        'high_win_stocks':      all_high_win_stocks[:20],
    }


# ── 3. 基本面数据抓取 ────────────────────────────────────

def fetch_fundamentals(ts_codes: list[str]) -> dict:
    """
    从 tushare 拉取关键基本面数据。
    返回 {ts_code: {bullish_factors, bearish_factors, fundamental_score, risk_level}}
    """
    results = {}
    if not ts_codes:
        return results

    today = datetime.date.today()
    start_3m = (today - datetime.timedelta(days=90)).strftime('%Y%m%d')
    end_date  = today.strftime('%Y%m%d')

    for tc in ts_codes:
        try:
            norm_tc = _normalize_ts_code(tc)
            if not norm_tc:
                continue
            info = {'ts_code': norm_tc, 'bullish_factors': [], 'bearish_factors': [],
                    'fundamental_score': 50, 'risk_level': 'MEDIUM'}

            # 基础信息
            basic = safe_fetch('stock_basic', ts_code=norm_tc, fields='ts_code,name')
            if basic is not None and not basic.empty:
                info['name'] = basic.iloc[0].get('name', '')

            # 估值
            db = safe_fetch('daily_basic', ts_code=norm_tc, start_date=start_3m,
                            end_date=end_date,
                            fields='ts_code,trade_date,pe_ttm,pb,total_mv,circ_mv,turnover_rate')
            if db is not None and not db.empty:
                latest = db.sort_values('trade_date', ascending=False).iloc[0]
                pe = float(latest.get('pe_ttm', 0) or 0)
                pb = float(latest.get('pb', 0) or 0)
                tr = float(latest.get('turnover_rate', 0) or 0)
                if 0 < pe < 20:
                    info['bullish_factors'].append(f'低PE({pe:.1f})')
                elif pe > 60:
                    info['bearish_factors'].append(f'高PE({pe:.1f})')
                if 0 < pb < 1.5:
                    info['bullish_factors'].append(f'破净/低PB({pb:.2f})')
                if tr > 10:
                    info['bullish_factors'].append(f'活跃换手({tr:.1f}%)')

            # 资金流
            mf = safe_fetch('moneyflow', ts_code=norm_tc, start_date=start_3m,
                            end_date=end_date,
                            fields='ts_code,trade_date,buy_elg_amount,sell_elg_amount,buy_lg_amount,sell_lg_amount,net_mf_amount')
            if mf is not None and not mf.empty:
                recent5 = mf.sort_values('trade_date', ascending=False).head(5)
                net_10d = float(recent5['net_mf_amount'].sum()) if 'net_mf_amount' in recent5 else 0  # 单位:万元
                if net_10d > 0:
                    info['bullish_factors'].append(f'近5日主力净流入{net_10d:.0f}万')
                else:
                    info['bearish_factors'].append(f'近5日主力净流出{abs(net_10d):.0f}万')

            # 热点板块
            try:
                concept = safe_fetch('concept_detail', ts_code=tc,
                                     fields='ts_code,concept_name')
                if concept is not None and not concept.empty:
                    info['concept'] = concept['concept_name'].tolist()[:5]
            except Exception:
                pass

            # 综合评分
            score = 50
            score += len(info['bullish_factors']) * 8
            score -= len(info['bearish_factors']) * 8
            info['fundamental_score'] = max(0, min(100, score))
            info['risk_level'] = 'HIGH' if score < 35 else ('LOW' if score > 65 else 'MEDIUM')

            results[norm_tc] = info
            time.sleep(0.1)   # 积分保护

        except Exception as e:
            print(f'[Intel] {tc} 基本面失败: {e}')

    return results




# ── 板块强弱数据加载 ────────────────────────────────────────

def _load_sector_strength() -> dict:
    """
    加载 jaeger_sector.py 在 21:10 生成的板块强弱数据。
    返回 {'date', 'strong': [...], 'weak': [...], 'neutral': [...]}
    找不到或过期返回空结构，不影响主流程。
    """
    sector_file = os.path.join(BASE_PATH, 'track', 'sector_strength.json')
    empty = {'date': '', 'strong': [], 'weak': [], 'neutral': []}
    if not os.path.exists(sector_file):
        print('  [Sector] sector_strength.json 不存在，跳过板块注入')
        return empty
    try:
        import json
        with open(sector_file, encoding='utf-8') as f:
            data = json.load(f)
        # 日期有效性检查：接受今日或昨日（T+0 22:00跑，数据是当日21:10的）
        today = datetime.date.today().strftime('%Y%m%d')
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).strftime('%Y%m%d')
        data_date = str(data.get('date', ''))
        if data_date not in (today, yesterday):
            print(f'  [Sector] 板块数据日期({data_date})非今日/昨日，跳过注入')
            return empty
        # 标准化字段：兼容 jaeger_sector.py 的输出格式
        strong  = data.get('strong', [])
        weak    = data.get('weak', [])
        neutral = data.get('neutral', [])
        # 兼容旧格式（industry/score直接在顶层list里）
        def _normalize(lst):
            result = []
            for item in lst:
                if isinstance(item, dict):
                    result.append({
                        'industry': item.get('industry', item.get('name', '')),
                        'score':    item.get('score', item.get('total_score', 0)),
                        'detail':   item.get('detail', ''),
                    })
                elif isinstance(item, str):
                    result.append({'industry': item, 'score': 0, 'detail': ''})
            return result
        return {
            'date':    data_date,
            'strong':  _normalize(strong),
            'weak':    _normalize(weak),
            'neutral': _normalize(neutral),
            'raw':     data,
        }
    except Exception as e:
        print(f'  [Sector] 板块数据加载失败: {e}')
        return empty



# ── 5. 读取持仓信息 ──────────────────────────────────────

def _load_positions() -> dict:
    if not os.path.exists(POSITIONS_FILE):
        return {'positions': [], 'watch_list': []}
    try:
        with open(POSITIONS_FILE, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'positions': [], 'watch_list': []}


# ── 6. 编译 brief ────────────────────────────────────────

def compile_summary(tactics_parsed: dict) -> str:
    """生成用于微信推送的简短摘要"""
    lines = []
    pos = tactics_parsed.get('position_tactics', {})
    if pos:
        lines.append(f"持仓{len(pos)}只战术已更新")
    new = tactics_parsed.get('new_stock_tactics', {})
    if new:
        lines.append(f"新标的{len(new)}只")
    kw = tactics_parsed.get('key_watch_points', [])
    if kw:
        lines.extend(kw[:2])
    return ' | '.join(lines) if lines else '情报编译完成'


def compile_brief() -> dict:
    """
    核心入口 V8.0：
    1. 分类所有投喂文件
    2. 战术文件 → 深度威科夫解析
    3. 主题热度文件 → 市场状态/板块梯队/策略胜率
    4. 高胜率个股文件 → 双层止损/精确买点/次日验证
    5. 通用研报 → 情报摘要
    6. 应用层：market_regime / sector_filter / watch_list / catalyst_calendar / moat_config
    7. 编译 brief_YYYYMMDD.json
    """
    date_str = datetime.datetime.now().strftime('%Y%m%d')
    print(f'============================================================')
    print(f' YOGA Intel Center V8.0 — 编译 {date_str}')
    print(f'============================================================')

    pos_data    = _load_positions()
    pos_codes   = [p['ts_code'] for p in pos_data.get('positions', [])]
    # ⭐ watch_list 过滤：trend_rider低质候选股不进战斗指标
    watch_codes = [
        w['ts_code'] for w in pos_data.get('watch_list', [])
        if w.get('source', '') != 'trend_rider'
        or w.get('confidence', 0) >= 0.60
    ]
    all_codes   = list(set(pos_codes + watch_codes))

    # ── Step 0: 分类文件
    print('\n[0/7] 分类投喂文件...')
    classified = classify_feed_files()
    print(f'  战术:{len(classified["tactics"])} 主题热度:{len(classified["theme_report"])} '
          f'高胜率:{len(classified["highwin"])} 研报:{len(classified["report"])}')

    # ── Step 1: 战术解析（威科夫深度）
    print('\n[1/7] 深度解析战术文件...')
    tactics_raw = classified['tactics']
    new_codes = []
    for t in tactics_raw:
        new_codes.extend(_extract_code_candidates_from_filename(t.get('filename', '')))
    new_codes = list(dict.fromkeys(new_codes))
    tactics_parsed = parse_tactics_with_ai(tactics_raw, pos_codes, new_codes)
    print(f'  持仓战术: {len(tactics_parsed.get("position_tactics",{}))} 只')
    print(f'  新标的战术: {len(tactics_parsed.get("new_stock_tactics",{}))} 只')

    # ── Step 1b: 真实 ATR(14) 注入（腾讯历史日K，覆盖 AI 文字提取值）
    _all_tac_codes = (list(tactics_parsed.get('position_tactics', {}).keys()) +
                      list(tactics_parsed.get('new_stock_tactics', {}).keys()))
    if _all_tac_codes:
        print(f'  [ATR] 拉取真实 ATR(14) for {_all_tac_codes}...')
        _real_atrs = fetch_atr_batch(_all_tac_codes)
        for _section in ('position_tactics', 'new_stock_tactics'):
            for _code, _tac in tactics_parsed.get(_section, {}).items():
                if _code in _real_atrs:
                    _atr_data = _real_atrs[_code]
                    _tac['atr_14']  = _atr_data.get('atr_14')
                    _tac['atr_pct'] = _atr_data.get('atr_pct')
                    _tac['atr_date'] = _atr_data.get('date')
        print(f'  [ATR] 已注入 {len(_real_atrs)} 只股票的真实 ATR')

    # ── Step 2: 主题热度解析
    print('\n[2/7] 解析主题热度...')
    market_regime = parse_theme_report(classified['theme_report'])
    bucket = market_regime.get('market_bucket', '未知')
    ma5 = market_regime.get('above_ma5_ratio', 0)
    print(f'  市场状态: {bucket} | MA5以上占比: {ma5}%')

    # ── Step 3: 高胜率个股解析
    print('\n[3/7] 解析高胜率个股...')
    highwin_stocks = parse_highwin_stocks(classified['highwin'])
    print(f'  高胜率个股: {len(highwin_stocks)} 只')

    # ── Step 4: 通用研报摘要
    print('\n[4/7] 摘要通用研报...')
    reports      = classified['report']
    intelligence = summarize_reports(reports)
    print(f'  研报数量: {len(reports)} 份')

    # -- Step 4b: 从主题热度回填 intelligence（当无研报时）
    if not reports and market_regime:
        print('  [补充] 从主题热度回填 intelligence...')
        _rw = []
        for _dw in market_regime.get('decay_warnings', []):
            _rw.append('退潮: ' + str(_dw))
        for _rt in market_regime.get('risk_themes', [])[:3]:
            _rw.append(str(_rt))
        if _rw:
            intelligence['risk_warnings'] = _rw
        _leading = market_regime.get('sector_tiers', {}).get('leading', [])
        if _leading:
            intelligence['opportunities'] = ['领涨: ' + s['name'] for s in _leading[:3]]
        _rankings = market_regime.get('industry_rankings', [])
        if _rankings:
            intelligence['key_events_tomorrow'] = [
                r['name'] + '(热度' + str(r['heat']) + ',趋势' + r['trend'] + ')'
                for r in _rankings[:3]
            ]
        print('  [补充] 风险:' + str(len(intelligence.get('risk_warnings', []))) + ' 机会:' + str(len(intelligence.get('opportunities', []))))

    # ── Step 5: 板块强弱（sector_strength.json，21:10已生成）
    # ── Step 5: 板块强弱（sector_strength.json，21:10已生成）
    print('\n[5/7] 加载板块强弱数据...')
    sector_strength_data = _load_sector_strength()

    # ── Step 6: 基本面 + 护城河 + 战斗指标
    print('\n[6/7] 拉取基本面数据...')
    fund_codes   = list(set(pos_codes + new_codes))[:20]
    fundamentals = fetch_fundamentals(fund_codes)
    print(f'  基本面获取: {len(fundamentals)} 只')

    # 加载当日公告信号
    swan_file = os.path.join(BASE_PATH, 'track', f'swan_watch_{date_str}.json')
    swan_data = {}
    if os.path.exists(swan_file):
        with open(swan_file, 'r') as f:
            sw = json.load(f)
        for level in ('red_alerts', 'yellow_alerts', 'green_alerts'):
            for a in sw.get(level, []):
                tc = a.get('code', '')
                if tc:
                    swan_data.setdefault(tc, []).append({
                        'level': level.replace('_alerts', '').upper(),
                        'title': a.get('title', ''),
                        'date':  a.get('date', ''),
                        'url':   a.get('url', ''),
                    })
        print(f'  公告信号: {len(swan_data)} 只有公告')
    else:
        print('  公告信号: swan_watch 未找到，跳过')

    print('  更新护城河配置...')
    moat_config = update_moat_from_tactics(tactics_parsed, all_codes)
    print(f'  护城河: {len(moat_config)} 只（含动态止损/时间止损）')

    sniper_prompts = ''
    try:
        from yoga_combat import CombatEngine
        relay_url    = 'http://49.235.122.74:5088'
        relay_secret = get_config('relay_secret', '')
        combat = CombatEngine(relay_url, relay_secret, base_path=BASE_PATH,
                              tushare_token=TUSHARE_TOKEN)
        combat.load_moat()
        if all_codes:
            codes_6 = [c.split('.')[0] for c in all_codes]
            snaps = combat.fetch_full_snapshot(codes_6)
            for snap in snaps:
                code6 = snap.get('code', '')
                if code6:
                    combat.scan(code6, snap)
            sniper_prompts = combat.generate_all_sniper_prompts()
    except Exception as e:
        print(f'  [跳过] 战斗指标: {e}')

    # ── Step 7: 应用层 — 把精华接入系统
    print('\n[7/7] 应用精华到系统组件...')
    auto_apply_market_regime(market_regime)
    auto_apply_sector_filter(market_regime)
    auto_apply_watchlist(highwin_stocks, min_confidence=0.50)
    auto_apply_catalyst_calendar(tactics_parsed)

    # ── 合并热点板块（sector_strength > 主题热度 > 研报）
    sector_hot  = [s['industry'] for s in sector_strength_data.get('strong', [])]
    theme_lead  = [s['name'] for s in market_regime.get('sector_tiers', {}).get('leading', [])]
    report_hot  = intelligence.get('hot_sectors', [])
    merged_hot  = list(dict.fromkeys(sector_hot + theme_lead + report_hot))[:8]

    theme_decay = [s['name'] for s in market_regime.get('sector_tiers', {}).get('decay', [])]
    sector_weak = [s['industry'] for s in sector_strength_data.get('weak', [])]
    merged_weak = list(dict.fromkeys(theme_decay + sector_weak))[:6]

    # ── 最优策略推荐（基于胜率数据）
    win_rates = market_regime.get('strategy_win_rates', {})
    best_strategy = max(win_rates, key=lambda k: win_rates[k].get('t3_winrate', 0)) if win_rates else ''


    # -- Step 4c: AI 自动生成情报摘要（终极方案）
    if not intelligence.get('summary'):
        print('  [AI摘要] 生成情报摘要...')
        _sp = []
        _bkt = market_regime.get('market_bucket', '未知')
        _radv = market_regime.get('risk_advice', '')
        _sp.append('市场分桶: ' + _bkt)
        if _radv:
            _sp.append('风控建议: ' + _radv)
        if merged_hot:
            _sp.append('热点板块: ' + ', '.join(merged_hot[:5]))
        if merged_weak:
            _sp.append('弱势板块: ' + ', '.join(merged_weak[:5]))
        _irw = intelligence.get('risk_warnings', [])
        if _irw:
            _sp.append('风险提示: ' + '; '.join(str(r) for r in _irw[:5]))
        _pcodes = list(tactics_parsed.get('position_tactics', {}).keys())
        if _pcodes:
            _sp.append('持仓: ' + ', '.join(_pcodes))
        _hwn = len(highwin_stocks)
        if _hwn:
            _sp.append('高胜率候选: ' + str(_hwn) + '只')
        _ai_prompt = (
            '你是 A 股日内操盘教练。根据以下数据写一段 200 字以内的今日操盘摘要。'
            '要求：开头用一句话概括市场环境，然后给出 2-3 条具体操作建议。文风简练，不加任何标记。\n\n'
            + '\n'.join(_sp)
        )
        _ai_result = call_ai(_ai_prompt, max_tokens=400)
        if _ai_result:
            intelligence['summary'] = _ai_result.strip()
            print('  [AI摘要] 生成完成 (' + str(len(intelligence['summary'])) + '字)')
        else:
            _fb = '市场' + _bkt
            if _radv:
                _fb += '。' + _radv
            else:
                _fb += '。'
            intelligence['summary'] = _fb
            print('  [AI摘要] AI失败，使用规则摘要')

    # ── 组装 brief
    brief = {
        'compiled_at':   datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'version':       'V8.0',
        'trade_date':    date_str,

        # 战术（威科夫深度）
        'tactics':       tactics_parsed,
        'rich_analysis': tactics_parsed.get('rich_analysis', {}),

        # 市场状态（主题热度提取）
        'market_regime': {
            'bucket':             market_regime.get('market_bucket', ''),
            'confidence':         market_regime.get('market_confidence', 0),
            'above_ma5_ratio':    market_regime.get('above_ma5_ratio', 0),
            'down_count':         market_regime.get('down_count', 0),
            'highest_board':      market_regime.get('highest_board', 0),
            'summary':            market_regime.get('market_summary', ''),
            'risk_advice':        market_regime.get('risk_advice', ''),
            'position_limit':     _infer_strategy_preference(market_regime)['position_limit'],
            'best_strategy':      best_strategy,
            'strategy_win_rates': win_rates,
            'decay_warnings':     market_regime.get('decay_warnings', []),
            'risk_themes':        market_regime.get('risk_themes', []),
            'industry_rankings':  market_regime.get('industry_rankings', []),
        },

        # 板块情报
        'sector_intel': {
            'leading':         market_regime.get('sector_tiers', {}).get('leading', []),
            'watching':        market_regime.get('sector_tiers', {}).get('watching', []),
            'avoid':           market_regime.get('sector_tiers', {}).get('avoid', []),
            'decay':           market_regime.get('sector_tiers', {}).get('decay', []),
            'overnight_risk':  market_regime.get('overnight_risk', {}),
            'hot_sectors':     merged_hot,
            'weak_sectors':    merged_weak,
            'sector_strength': {
                'date':    sector_strength_data.get('date', ''),
                'strong':  sector_strength_data.get('strong', []),
                'weak':    sector_strength_data.get('weak', []),
                'neutral': sector_strength_data.get('neutral', []),
            },
        },

        # 高胜率个股（完整结构）
        'highwin_stocks': highwin_stocks,

        # 通用情报摘要
        'intelligence': {
            'ai_summary_for_prompt': intelligence.get('summary', ''),
            'market_state':          intelligence.get('market_state', ''),
            'hot_sectors':           merged_hot,
            'weak_sectors':          merged_weak,
            'risk_warnings':         intelligence.get('risk_warnings', []),
            'opportunities':         intelligence.get('opportunities', []),
            'key_events_tomorrow':   intelligence.get('key_events_tomorrow', []),
            'theme_stocks':          intelligence.get('theme_stocks', []),
            'high_win_stocks':       intelligence.get('high_win_stocks', []),
            'strategy_advice':       intelligence.get('strategy_advice', ''),
            'report_count':          len(reports),
        },

        'fundamentals':   {tc: info for tc, info in fundamentals.items()},
        'swan_signals':   swan_data,
        'sniper_prompts': sniper_prompts,
        'moat_config':    moat_config,
    }

    # 原子写入 brief
    brief_file = os.path.join(INTEL_PATH, f'brief_{date_str}.json')
    _atomic_write(brief_file, brief)

    # 微信推送摘要
    pos_n = len(tactics_parsed.get('position_tactics', {}))
    new_n = len(tactics_parsed.get('new_stock_tactics', {}))
    hw_n  = len(highwin_stocks)
    msg = (f'市场:{bucket} | 持仓战术:{pos_n}只 新标的:{new_n}只 '
           f'高胜率:{hw_n}只 | 最优策略:{best_strategy}')
    print(f'\n✅ Brief V8.0 编译完成 → {brief_file}')
    print(f'   {msg}')
    # push_wechat('🧠 YOGA Intel V8.0 编译完成', msg)

    return brief


# ── CLI ───────────────────────────────────────────────────



# ============================================================
# MERGED: yoga_loader.py → yoga_intel.py (2026-03-17)
# 向后兼容：import yoga_loader → from yoga_intel import load_brief, get_intel_context...
# ============================================================

def _loader_brief_path(date_str: str = '') -> str:
    if not date_str:
        date_str = datetime.datetime.now().strftime('%Y%m%d')
    return os.path.join(INTEL_PATH, f'brief_{date_str}.json')


def load_brief(date_str: str = '') -> dict:
    """加载今日 brief，找不到则回退最近3天"""
    path = _loader_brief_path(date_str)
    if not os.path.exists(path):
        for delta in [1, 2, 3]:
            import datetime as _dt2
            d = (_dt2.date.today() - _dt2.timedelta(days=delta)).strftime('%Y%m%d')
            p = _loader_brief_path(d)
            if os.path.exists(p):
                try:
                    with open(p, encoding='utf-8') as f:
                        return json.load(f)
                except Exception:
                    pass
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def get_intel_context(max_chars: int = 3000) -> str:
    """生成注入 AI prompt 的完整情报上下文字符串"""
    b = load_brief()
    if not b:
        return ''
    parts = []
    # 市场状态（新增）
    mr = b.get('market_regime', {})
    _bucket = mr.get('bucket', '')
    if _bucket:
        _advice = mr.get('risk_advice', '')
        _best = mr.get('best_strategy', '')
        _status_line = '【市场状态】' + _bucket
        if _best:
            _status_line += ' | 最优策略:' + _best
        if _advice:
            _status_line += ' | ' + _advice
        parts.append(_status_line)
    summary = b.get('intelligence', {}).get('ai_summary_for_prompt', '')
    if summary:
        parts.append(f"【今日情报摘要】\n{summary}")
    hot = b.get('intelligence', {}).get('hot_sectors', [])
    if hot:
        parts.append(f"【热点板块】{' | '.join(hot[:5])}")
    ss = b.get('sector_strength', {})
    strong_secs = [s['industry'] for s in ss.get('strong', []) if s.get('industry')]
    weak_secs   = [s['industry'] for s in ss.get('weak',   []) if s.get('industry')]
    if strong_secs or weak_secs:
        sec_line = ''
        if strong_secs: sec_line += f"强势: {' | '.join(strong_secs[:4])}"
        if weak_secs:   sec_line += ('  ' if sec_line else '') + f"弱势: {' | '.join(weak_secs[:3])}"
        parts.append(f"【板块强弱】{sec_line}")
    # ── 退潮预警 / 风险主题 / 行业热度（注入AI决策）
    decay_warn = mr.get('decay_warnings', [])
    if decay_warn:
        parts.append(f"【退潮预警】{' | '.join(decay_warn)}")
    risk_themes_ctx = mr.get('risk_themes', [])
    if risk_themes_ctx:
        parts.append(f"【风险主题】{' | '.join(t.split(':')[0] for t in risk_themes_ctx[:5])}")
    industry_rank = mr.get('industry_rankings', [])
    if industry_rank:
        parts.append(f"【行业热度】{' | '.join(ir['name'] for ir in industry_rank[:5])}")

    risks = b.get('intelligence', {}).get('risk_warnings', [])
    if risks:
        parts.append(f"【风险提示】{'；'.join(risks[:3])}")
    opps = b.get('intelligence', {}).get('opportunities', [])
    if opps:
        parts.append(f"【机会提示】{'；'.join(opps[:3])}")
    events = b.get('intelligence', {}).get('key_events_tomorrow', [])
    if events:
        parts.append(f"【明日关注】{'；'.join(events[:3])}")
    tactics = b.get('tactics', {})
    pos_tac = tactics.get('position_tactics', {})
    if pos_tac:
        tac_lines = ['【持仓战术】']
        for code, t in list(pos_tac.items())[:6]:
            action = t.get('action', ''); support = t.get('support', '')
            sl = t.get('stop_loss', ''); notes = t.get('notes', '')
            tac_lines.append(f"  {code}: {action}"
                + (f" | 支撑:{support}" if support else '')
                + (f" | 止损:{sl}" if sl else '')
                + (f" | {notes}" if notes else ''))
        parts.append('\n'.join(tac_lines))
    new_tac = tactics.get('new_stock_tactics', {})
    if new_tac:
        nt_lines = ['【新标的战术】']
        for code, t in list(new_tac.items())[:4]:
            action = t.get('action', ''); entry = t.get('entry_zone', '')
            sl = t.get('stop_loss', ''); notes = t.get('notes', '')
            nt_lines.append(f"  {code}: {action}"
                + (f" | 入场:{entry}" if entry else '')
                + (f" | 止损:{sl}" if sl else '')
                + (f" | {notes}" if notes else ''))
        parts.append('\n'.join(nt_lines))
    sniper = b.get('sniper_prompts', '')
    if sniper:
        parts.append(f"【盘中战斗指标】\n{sniper}")
    result = '\n\n'.join(parts)
    if len(result) > max_chars:
        result = result[:max_chars] + '\n...(情报截断)'
    return result


def get_fundamental(ts_code: str) -> dict:
    b = load_brief()
    funds = b.get('fundamentals', {})
    return funds.get(ts_code, funds.get(ts_code.split('.')[0], {}))


def get_position_tactic(ts_code: str) -> dict:
    b = load_brief()
    tactics = b.get('tactics', {})
    pos = tactics.get('position_tactics', {})
    c6 = ts_code.split('.')[0]
    if ts_code in pos: return pos[ts_code]
    if c6 in pos:      return pos[c6]
    new = tactics.get('new_stock_tactics', {})
    if ts_code in new: return new[ts_code]
    if c6 in new:      return new[c6]
    return {}


def get_score_adj(ts_code: str) -> int:
    fund = get_fundamental(ts_code)
    tac  = get_position_tactic(ts_code)
    score = 0
    fs = fund.get('fundamental_score', 0)
    if isinstance(fs, (int, float)):
        score += int(fs * 0.3)
    action = tac.get('action', '').upper()
    if 'BUY' in action or '买' in action or 'HOLD' in action: score += 5
    elif 'SELL' in action or '卖' in action or 'EXIT' in action: score -= 5
    elif 'WATCH' in action: score += 2
    risk = fund.get('risk_level', '').upper()
    if risk == 'HIGH': score -= 5
    elif risk == 'LOW': score += 3
    try:
        brief = load_brief()
        for sig in brief.get('swan_signals', {}).get(ts_code, []):
            lvl = sig.get('level', '')
            if lvl == 'RED': score -= 15
            elif lvl == 'YELLOW': score -= 5
            elif lvl == 'GREEN': score += 8
    except Exception:
        pass
    return max(-15, min(15, score))


def get_hot_sectors() -> list:
    b = load_brief()
    ss = b.get('sector_strength', {})
    strong = [s['industry'] for s in ss.get('strong', []) if s.get('industry')]
    return strong or b.get('intelligence', {}).get('hot_sectors', [])


def get_sector_strength() -> dict:
    return load_brief().get('sector_strength', {'strong': [], 'weak': [], 'neutral': [], 'date': ''})


def get_weak_sectors() -> list:
    b = load_brief()
    ss = b.get('sector_strength', {})
    weak = [s['industry'] for s in ss.get('weak', [])]
    return weak or b.get('intelligence', {}).get('weak_sectors', [])


def get_risk_warnings() -> list:
    return load_brief().get('intelligence', {}).get('risk_warnings', [])


def get_sniper_prompts() -> str:
    sniper = load_brief().get('sniper_prompts', '')
    return sniper.strip() if sniper else ''


def get_sniper_prompt_for_stock(ts_code: str) -> str:
    all_p = get_sniper_prompts()
    if not all_p: return ''
    c6 = ts_code.split('.')[0]
    result = []; in_block = False
    for line in all_p.split('\n'):
        if line.startswith(c6 + ':') or line.startswith(ts_code + ':'): in_block = True
        if in_block:
            result.append(line)
            if line.strip() == '' and result: break
    return '\n'.join(result).strip()

if __name__ == '__main__':
    import sys
    try:
        import tushare
        import pandas
    except ImportError as e:
        print(f'⚠️  依赖缺失: {e}')

    try:
        brief = compile_brief()
        hot = brief.get('intelligence', {}).get('hot_sectors', [])
        print(f'\n热点板块: {hot}')
    except Exception:
        traceback.print_exc()
