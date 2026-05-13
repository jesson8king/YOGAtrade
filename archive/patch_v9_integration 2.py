#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔧 patch_v9_integration.py  —  YOGA V9.0 系统集成补丁
============================================================
本脚本对现有文件进行最小侵入式补丁，无需手动编辑原文件。
运行一次即完成所有补丁。

补丁内容：
  P1. Dragon Return → 集成 SQS 评分（优先高质量涨停标的）
  P2. Hunter → 集成 BES Score（业绩催化剂加权）+ HotMoney加分
  P3. Confluence → 注册新策略信号源（S2/S3/S4/S6）
  P4. Pipeline → 添加新策略运行钩子
  P5. Tuner → 注册新策略参数模板
  P6. Sentinel Alerts → 新增融资突然流出告警 M2
  P7. HotMoney → 在 Pipeline 中注册 S4 钩子

【修复说明 v9.1】
  - P1/P2 改为多重候选插入点（fallback机制），避免注释变更导致静默失败
  - P4 修复替换后缩进混乱问题，改用行扫描插入
  - P2 追加 enrich_hunter_with_hotmoney 调用
  - P7 新增 S4 游资接力策略钩子

运行：python3 patch_v9_integration.py
============================================================
"""

import os
import sys
import shutil
import datetime
import json
import re

BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
BACKUP_DIR = os.path.join(BASE_PATH, 'backups_v9')
os.makedirs(BACKUP_DIR, exist_ok=True)
os.makedirs(TRACK_PATH, exist_ok=True)


def log(msg: str):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f"[{ts}] {msg}", flush=True)


def backup(filepath: str) -> str:
    if not os.path.exists(filepath):
        return ''
    fname = os.path.basename(filepath)
    bpath = os.path.join(
        BACKUP_DIR,
        f"{fname}.bak_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    shutil.copy2(filepath, bpath)
    log(f"  📦 备份: {fname} → {os.path.basename(bpath)}")
    return bpath


def read_file(filepath: str) -> str:
    with open(filepath, 'r', encoding='utf-8') as f:
        return f.read()


def write_file(filepath: str, content: str):
    tmp = filepath + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(content)
    os.replace(tmp, filepath)


def patch_file(filepath: str, patch_func) -> bool:
    """通用补丁函数：读取→应用→写回。patch_func(content)->str"""
    if not os.path.exists(filepath):
        log(f"  ⚠️  文件不存在: {filepath}")
        return False
    backup(filepath)
    content = read_file(filepath)
    new_content = patch_func(content)
    if new_content == content:
        log(f"  ℹ️  无需修改（已是最新）: {os.path.basename(filepath)}")
        return True
    write_file(filepath, new_content)
    log(f"  ✅ 已补丁: {os.path.basename(filepath)}")
    return True


# ══════════════════════════════════════════════════════════
# 工具：多候选插入（核心修复）
# ══════════════════════════════════════════════════════════

def insert_before_first_match(content: str, candidates: list, insert_text: str) -> tuple:
    """
    在 candidates 列表中第一个匹配的字符串之前插入 insert_text。
    匹配策略：先精确匹配，再去空格strip匹配（兼容缩进差异）。
    Returns: (new_content, matched_candidate | None)
    保留原始缩进：insert_text 中用 {INDENT} 占位，运行时替换为匹配行的前导空格。
    """
    lines = content.split('\n')

    for candidate in candidates:
        cand_stripped = candidate.strip()

        # 在所有行中查找（strip比较，兼容缩进差异）
        for i, line in enumerate(lines):
            if line.strip() == cand_stripped:
                # 取该行实际缩进
                indent = re.match(r'^(\s*)', line).group(1)
                resolved = insert_text.replace('{INDENT}', indent)
                # 在该行前插入
                new_lines = lines[:i] + resolved.split('\n') + lines[i:]
                return '\n'.join(new_lines), candidate

        # fallback: 精确子串匹配（用于多词行）
        if candidate.strip() and candidate.strip() in content:
            for i, line in enumerate(lines):
                if candidate.strip() in line:
                    indent = re.match(r'^(\s*)', line).group(1)
                    resolved = insert_text.replace('{INDENT}', indent)
                    new_lines = lines[:i] + resolved.split('\n') + lines[i:]
                    return '\n'.join(new_lines), candidate

    return content, None


def append_after_last_match(content: str, candidates: list, append_text: str) -> tuple:
    """
    在 candidates 中第一个匹配行的末尾追加 append_text（换行后追加）。
    """
    for candidate in candidates:
        if candidate in content:
            new_content = content.replace(candidate, candidate + append_text, 1)
            return new_content, candidate
    return content, None


# ══════════════════════════════════════════════════════════
# P1: Dragon Return → SQS 集成
# ══════════════════════════════════════════════════════════

def patch_dragon_return(content: str) -> str:
    """
    在 Dragon Return 的候选汇总后，追加 SQS 评分并按 SQS 重排。
    多候选插入点（fallback机制）：
      1. "# ── BUG-D5: AI 分批精选"  （V8.3原始注释）
      2. "final = l2_pass[:20]"       （通用赋值语句）
      3. "final = l2_pass[:15]"       （可能的变体）
      4. "final = l2_pass[:10]"       （可能的变体）
    """
    ALREADY = 'jaeger_sqs'
    if ALREADY in content:
        return content  # 已补丁

    SQS_PATCH = """\
{INDENT}# ── V9-SQS: 封板质量评分集成 ────────────────────────────
{INDENT}try:
{INDENT}    from jaeger_sqs import enrich_dragon_return_with_sqs
{INDENT}    _pre_sqs = l2_pass[:20]
{INDENT}    _enriched = enrich_dragon_return_with_sqs(_pre_sqs)
{INDENT}    _ab   = [x for x in _enriched if x.get('sqs_grade') in ('A', 'B')]
{INDENT}    _c    = [x for x in _enriched if x.get('sqs_grade') == 'C']
{INDENT}    final = _ab + _c
{INDENT}    log(f"  [SQS] A/B级: {len(_ab)}只，C级: {len(_c)}只")
{INDENT}except Exception as _sqs_err:
{INDENT}    log(f"  ⚠️ SQS集成失败（降级）: {_sqs_err}")
{INDENT}    final = l2_pass[:20]
{INDENT}# ── END V9-SQS ──────────────────────────────────────────
"""

    # 候选插入点（按优先级排列）
    candidates = [
        "    # ── BUG-D5: AI 分批精选",
        "    # ─── BUG-D5",
        "    final = l2_pass[:20]",
        "    final = l2_pass[:15]",
        "    final = l2_pass[:10]",
    ]

    new_content, matched = insert_before_first_match(content, candidates, SQS_PATCH)
    if matched:
        log(f"    P1插入点命中: '{matched.strip()[:40]}'")
    else:
        log("    ❌ P1: 所有候选插入点均未命中，请手动添加SQS集成")

    return new_content


# ══════════════════════════════════════════════════════════
# P2: Hunter → BES Score + HotMoney 集成
# ══════════════════════════════════════════════════════════

def patch_hunter(content: str) -> str:
    """
    在 Hunter calc_score 末尾追加 BES 加分 + HotMoney 游资接力加分。
    多候选插入点：
      1. "# 高涨幅惩罚"               （V8.3原始注释）
      2. "penalty = pd.Series"        （惩罚逻辑赋值）
      3. "# 综合得分"                 （可能的注释变体）
      4. "scores = scores.clip"       （分数裁剪行）
      5. "return scores"              （calc_score返回行）
    """
    ALREADY = 'jaeger_earnings_catalyst'
    if ALREADY in content:
        return content

    BES_HM_PATCH = """\
{INDENT}# ── V9-BES: 业绩超预期催化剂加分 ──────────────────────
{INDENT}try:
{INDENT}    from jaeger_earnings_catalyst import enrich_hunter_candidates
{INDENT}    _df_bes = enrich_hunter_candidates(df.copy())
{INDENT}    if 'bes_score' in _df_bes.columns:
{INDENT}        scores = scores + _df_bes['bes_score'].fillna(0).values
{INDENT}        df['bes_tag'] = _df_bes.get('bes_tag', pd.Series('', index=df.index))
{INDENT}except Exception as _bes_err:
{INDENT}    pass  # BES失败不影响主策略
{INDENT}# ── V9-HM: 游资接力加分 ─────────────────────────────────
{INDENT}try:
{INDENT}    from jaeger_hot_money import enrich_hunter_with_hotmoney
{INDENT}    _df_hm = enrich_hunter_with_hotmoney(df.copy())
{INDENT}    if 'hotmoney_score' in _df_hm.columns:
{INDENT}        scores = scores + _df_hm['hotmoney_score'].fillna(0).values
{INDENT}        df['hotmoney_tag'] = _df_hm.get('hotmoney_tag', pd.Series('', index=df.index))
{INDENT}except Exception as _hm_err:
{INDENT}    pass  # HotMoney失败不影响主策略
{INDENT}# ── END V9 ──────────────────────────────────────────────
"""

    candidates = [
        "        # 高涨幅惩罚",
        "        # 高涨幅惩罚（",
        "        penalty = pd.Series(0.0, index=df.index)",
        "        penalty = pd.Series(0, index=df.index)",
        "        # 综合得分",
        "        scores = scores.clip(",
        "        return scores",
    ]

    new_content, matched = insert_before_first_match(content, candidates, BES_HM_PATCH)
    if matched:
        log(f"    P2插入点命中: '{matched.strip()[:40]}'")
    else:
        log("    ❌ P2: 所有候选插入点均未命中，请手动添加BES/HotMoney集成")

    return new_content


# ══════════════════════════════════════════════════════════
# P3: Confluence → 注册新策略信号源（含S4）
# ══════════════════════════════════════════════════════════

def patch_confluence(content: str) -> str:
    """
    在 SIGNAL_SOURCES 字典中追加 S2/S3/S4/S6 四个新信号源。
    多候选插入点（在现有最后一个信号源之后追加）：
      1. 'panic_dip' 行
      2. 'hunter' 行
      3. SIGNAL_SOURCES = { 结尾的 } 前
    """
    ALREADY = 'ma_convergence'
    if ALREADY in content:
        return content

    NEW_SOURCES = """    'ma_convergence':    {'pattern': os.path.join(TRACK_PATH, 'ma_convergence_{date}.json'),    'score_key': 'composite_score', 'entry_key': 'entry_price'},
    'margin_washout':    {'pattern': os.path.join(TRACK_PATH, 'margin_washout_{date}.json'),   'score_key': 'composite_score', 'entry_key': 'entry_price'},
    'limit_propagation': {'pattern': os.path.join(TRACK_PATH, 'limit_propagation_pool_{date}.json'), 'score_key': 'propagation_score', 'entry_key': 'entry_price'},
    'hot_money_relay':   {'pattern': os.path.join(TRACK_PATH, 'hotmoney_relay_{date}.json'),   'score_key': 'relay_score',     'entry_key': 'entry_price'},
"""

    # 候选：在 panic_dip 行后追加（找到该行结尾的 }, 后插入）
    # 用行扫描方式，找到字典最后一个 entry 的结束行
    # 策略：在包含 'panic_dip' 的 dict entry 行之后插入

    lines = content.split('\n')
    insert_idx = None

    # 候选关键词，按优先级
    anchor_keywords = ["'panic_dip'", '"panic_dip"', "'hunter'", '"hunter"']
    for kw in anchor_keywords:
        for i, line in enumerate(lines):
            if kw in line and ('pattern' in line or 'score_key' in line or '{' in line):
                # 找到这一行，接着找该条目结束（下一个包含 'pattern' 的行 或 }）
                insert_idx = i + 1
                # 如果该行以 , 结尾或下行是 }，直接在后面插入
                break
        if insert_idx is not None:
            break

    if insert_idx is not None:
        new_lines = lines[:insert_idx] + NEW_SOURCES.split('\n') + lines[insert_idx:]
        content = '\n'.join(new_lines)
        log(f"    P3信号源插入点命中: 行{insert_idx}")
    else:
        log("    ❌ P3: SIGNAL_SOURCES插入点未命中，请手动添加新信号源")

    # ── BES 信心分加成方法注入 ───────────────────────────────
    BES_CONFIDENCE_METHOD = '''
    def _apply_bes_confidence_bonus(self, results: list) -> list:
        """V9-BES: 对共振结果追加业绩催化剂信心分加成"""
        try:
            from jaeger_earnings_catalyst import get_bes_score
            for r in results:
                ts_code = r.get('ts_code', '')
                if not ts_code:
                    continue
                bes = get_bes_score(ts_code)
                bonus = {'BES_A': 8, 'BES_B': 4}.get(bes.get('bes_class', ''), 0)
                if bonus > 0:
                    r['confidence'] = min(100, r.get('confidence', 60) + bonus)
                    r['bes_tag']    = bes.get('tag', '')
        except Exception:
            pass
        return results

'''
    # 在 def run(self) 前插入方法（只插一次）
    if '_apply_bes_confidence_bonus' not in content:
        run_markers = ['    def run(self) -> dict:', '    def run(self):', '    def run(self,']
        for marker in run_markers:
            if marker in content:
                content = content.replace(marker, BES_CONFIDENCE_METHOD + marker, 1)
                log(f"    P3 BES信心分方法注入成功")
                break

    # 在 detect_confluence 排序行后调用该方法
    CALL_PATCH = "\n        results = self._apply_bes_confidence_bonus(results)"
    sort_candidates = [
        "        results.sort(key=lambda x: (-x['n_strategies'], -x['confluence_score']))",
        "        results.sort(key=lambda x: (-x['n_strategies'],",
        "        results.sort(",
    ]
    if '_apply_bes_confidence_bonus' in content and CALL_PATCH not in content:
        for sc in sort_candidates:
            if sc in content:
                content = content.replace(sc, sc + CALL_PATCH, 1)
                log(f"    P3 BES调用行注入成功")
                break

    return content


# ══════════════════════════════════════════════════════════
# P4: Pipeline → 添加新策略运行钩子（修复缩进问题）
# ══════════════════════════════════════════════════════════

def patch_pipeline(content: str) -> str:
    """
    在 Pipeline 中：
    1. 注入 _run_ma_convergence / _run_margin_washout /
       _run_limit_propagation_a / _run_hot_money 四个方法
    2. 在 phase_close() 中添加调用（行扫描方式，避免缩进混乱）

    修复说明：原版用字符串替换追加，导致 confluence_call
    后出现双重 self._safe_run 缩进错误。
    新版改为行扫描插入，精确控制插入位置和缩进。
    """
    ALREADY = '_run_ma_convergence'
    if ALREADY in content:
        return content

    # ── 1. 注入4个新方法（在 _run_tuner 或 def run 前插入）────
    NEW_METHODS = '''
    def _run_ma_convergence(self) -> list:
        """V9-S6: 均线收口突破策略"""
        try:
            from jaeger_ma_convergence import scan
            return scan()
        except Exception as e:
            log(f"⚠️ MA Convergence 异常: {e}")
            return []

    def _run_margin_washout(self) -> list:
        """V9-S2: 融资清洗信号策略"""
        try:
            from jaeger_margin_washout import scan
            return scan()
        except Exception as e:
            log(f"⚠️ Margin Washout 异常: {e}")
            return []

    def _run_limit_propagation_a(self) -> dict:
        """V9-S3: 连板扩散二梯队 Phase A"""
        try:
            from jaeger_limit_propagation import scan_phase_a
            return scan_phase_a()
        except Exception as e:
            log(f"⚠️ Limit Propagation Phase A 异常: {e}")
            return {}

    def _run_hot_money(self) -> dict:
        """V9-S4: 龙虎榜游资接力分析"""
        try:
            from jaeger_hot_money import analyze_hot_money
            return analyze_hot_money()
        except Exception as e:
            log(f"⚠️ HotMoney 异常: {e}")
            return {}

'''
    method_anchors = ['    def _run_tuner', '    def _run_backtest', '    def run(self)']
    inserted_methods = False
    for anchor in method_anchors:
        if anchor in content:
            content = content.replace(anchor, NEW_METHODS + anchor, 1)
            log(f"    P4新方法注入点命中: '{anchor.strip()}'")
            inserted_methods = True
            break

    if not inserted_methods:
        log("    ❌ P4: 新方法注入点未命中，请手动添加4个新策略方法")

    # ── 2. 行扫描方式在 phase_close 中 Confluence 调用前插入 ─
    CALLS_TO_INSERT = [
        "        # ── V9: 新增策略扫描 ─────────────────────────────",
        "        self._safe_run('MA收口突破扫描',  self._run_ma_convergence)",
        "        self._safe_run('融资清洗扫描',    self._run_margin_washout)",
        "        self._safe_run('连板扩散PhaseA', self._run_limit_propagation_a)",
        "        self._safe_run('游资接力分析',   self._run_hot_money)",
        "        # ── END V9 ───────────────────────────────────────",
    ]

    # 找到 phase_close 方法内的 Confluence 调用行
    lines = content.split('\n')
    insert_idx = None
    in_phase_close = False

    for i, line in enumerate(lines):
        # 进入 phase_close 方法
        if 'def phase_close' in line:
            in_phase_close = True
        # 在 phase_close 内，找到调用 confluence 的行
        if in_phase_close and ('confluence' in line.lower() or 'Confluence' in line) \
                and ('_safe_run' in line or 'run(' in line):
            insert_idx = i
            break
        # 离开 phase_close（遇到下一个 def）
        if in_phase_close and line.strip().startswith('def ') and 'phase_close' not in line:
            in_phase_close = False

    if insert_idx is not None:
        new_lines = lines[:insert_idx] + CALLS_TO_INSERT + lines[insert_idx:]
        content = '\n'.join(new_lines)
        log(f"    P4策略调用插入点命中: 行{insert_idx}")
    else:
        log("    ⚠️  P4: Confluence调用行未找到，策略调用未注入")
        log("    ℹ️  请在 phase_close() 中手动添加4行 _safe_run 调用")

    return content


# ══════════════════════════════════════════════════════════
# P5: Tuner → 注册新策略参数模板（含S4）
# ══════════════════════════════════════════════════════════

def patch_tuner(content: str) -> str:
    """在 Tuner 默认参数字典中追加新策略参数模板"""
    ALREADY = 'ma_convergence'
    if ALREADY in content:
        return content

    NEW_PARAMS = """    'ma_convergence': {
        'MCI_THRESHOLD': 0.018, 'MCI_STRONG': 0.010,
        'VOL_SHRINK_RATIO': 0.65, 'BREAKOUT_MA_PCT': 0.018,
        'BREAKOUT_VOL_RATIO': 1.4, 'MIN_AVG_AMOUNT': 3000,
    },
    'margin_washout': {
        'FWD5_THRESHOLD': -800, 'HOLD_MIN_PCT': -3.0,
        'MAIN_NET_MIN': 500, 'VOL_SHRINK_RATIO': 0.90, 'MIN_ROE': 8.0,
    },
    'limit_propagation': {
        'LEADER_SQS_MIN': 60, 'FOLLOWER_PCT_MAX': 5.0,
        'CONFIRM_PCT_MIN': 3.0, 'CONFIRM_VOL_RATIO': 2.0,
        'POOL_EXPIRE_DAYS': 3,
    },
    'hot_money': {
        'ANALYSIS_DAYS': 30, 'SCS_RELAY_MIN': 60,
        'MIN_APPEARANCES': 3, 'RELAY_WINDOW': 5,
        'CONFIRM_NET_MIN': 300, 'CONFIRM_LDS_MIN': 58,
    },
"""
    # 多候选：在 panic_dip 参数块后插入
    lines = content.split('\n')
    insert_idx = None

    # 找到 'panic_dip' 参数块的结束行（含 }，的行）
    panic_start = None
    for i, line in enumerate(lines):
        if "'panic_dip'" in line or '"panic_dip"' in line:
            panic_start = i
        if panic_start is not None and i > panic_start:
            stripped = line.strip()
            if stripped.startswith('},') or stripped == '}':
                insert_idx = i + 1
                break

    if insert_idx is None:
        # 备选：在 'hunter' 参数块后
        hunter_start = None
        for i, line in enumerate(lines):
            if ("'hunter'" in line or '"hunter"' in line) and i > 0:
                hunter_start = i
            if hunter_start is not None and i > hunter_start:
                stripped = line.strip()
                if stripped.startswith('},') or stripped == '}':
                    insert_idx = i + 1
                    break

    if insert_idx is not None:
        new_lines = lines[:insert_idx] + NEW_PARAMS.split('\n') + lines[insert_idx:]
        content = '\n'.join(new_lines)
        log(f"    P5参数块插入点命中: 行{insert_idx}")
    else:
        log("    ❌ P5: 参数插入点未命中，请手动添加新策略参数")

    return content


# ══════════════════════════════════════════════════════════
# P6: Sentinel Alerts → 新增 M2 融资突然流出告警
# ══════════════════════════════════════════════════════════

def patch_sentinel_alerts(content: str) -> str:
    """在文件末尾追加 M2 融资突然流出告警函数"""
    ALREADY = 'M2_MARGIN_OUTFLOW'
    if ALREADY in content:
        return content

    M2_CODE = '''

# ══════════════════════════════════════════════════════════
# V9 新增告警：M2 融资突然大幅流出（持仓保护）
# ══════════════════════════════════════════════════════════

_margin_cache_v9: dict = {}   # ts_code -> list of rzye values


def check_margin_outflow_alert(
    code: str,
    ts_code: str,
    pos: dict,
    hist,
) -> list:
    """
    M2: 融资余额单日突然大幅减少（可能是主力撤退先兆）
    触发条件：
      - 仅对持仓股触发
      - 当日融资余额 < 前日 × 0.90（单日净减>10%）
      - 1天冷却（避免重复告警）
    数据来源：Tushare margin_detail（T+1，盘后定时注入）
    """
    if pos is None:
        return []

    cache = _margin_cache_v9.setdefault(code, [])
    if len(cache) < 2:
        return []

    prev_rzye = cache[-2]
    curr_rzye = cache[-1]
    if prev_rzye <= 0:
        return []

    change_pct = (curr_rzye - prev_rzye) / prev_rzye
    if change_pct > -0.10:
        return []

    if hist.in_cooldown(code, 'M2_MARGIN_OUTFLOW', cooldown_sec=86400):
        return []
    hist.set_cooldown(code, 'M2_MARGIN_OUTFLOW')

    entry_price = float(pos.get('buy_price', 0) or 0)
    curr_close  = float(pos.get('current_price', entry_price) or entry_price)
    pnl_pct     = (curr_close - entry_price) / entry_price * 100 if entry_price > 0 else 0

    return [(
        'M2_MARGIN_OUTFLOW',
        f"⚠️ 融资突然大幅流出 {code}",
        (f"融资余额单日下降 {change_pct:.1%}"
         f"（{prev_rzye:.0f}→{curr_rzye:.0f}万）\\n"
         f"当前持仓盈亏: {pnl_pct:+.1f}%\\n"
         f"建议检查是否有散户强平或主力撤退信号"),
        'YELLOW',
    )]


def update_margin_v9(code: str, rzye: float):
    """由外部定期注入最新融资余额（单位：万元）"""
    cache = _margin_cache_v9.setdefault(code, [])
    cache.append(rzye)
    if len(cache) > 5:
        _margin_cache_v9[code] = cache[-5:]
'''
    return content + M2_CODE


# ══════════════════════════════════════════════════════════
# 主执行流程
# ══════════════════════════════════════════════════════════

def main():
    log("=" * 60)
    log("🔧 YOGA V9.0 系统集成补丁 v9.1（修复版）开始执行")
    log("=" * 60)

    patches = [
        ("P1 Dragon Return SQS集成",
         os.path.join(BASE_PATH, 'jaeger_dragon_return.py'),
         patch_dragon_return),
        ("P2 Hunter BES+HotMoney集成",
         os.path.join(BASE_PATH, 'jaeger_hunter.py'),
         patch_hunter),
        ("P3 Confluence新策略信号源（S2/S3/S4/S6）",
         os.path.join(BASE_PATH, 'jaeger_confluence.py'),
         patch_confluence),
        ("P4 Pipeline新策略钩子（S2/S3/S4/S6）",
         os.path.join(BASE_PATH, 'jaeger_v7_pipeline.py'),
         patch_pipeline),
        ("P5 Tuner新策略参数模板",
         os.path.join(BASE_PATH, 'jaeger_tuner.py'),
         patch_tuner),
        ("P6 Sentinel新增M2告警",
         os.path.join(BASE_PATH, 'jaeger_sentinel_alerts.py'),
         patch_sentinel_alerts),
    ]

    results = []
    all_ok  = True
    for name, filepath, func in patches:
        log(f"\n  [{name}]")
        ok = patch_file(filepath, func)
        results.append((name, ok))
        if not ok:
            all_ok = False

    log("\n" + "=" * 60)
    log("📊 补丁执行结果:")
    for name, ok in results:
        log(f"  {'✅' if ok else '❌'} {name}")

    log("=" * 60)
    log("✅ 所有补丁执行完毕" if all_ok else "⚠️  部分补丁失败，请检查日志")

    _ensure_tuned_params()
    log(f"\n  [✅ 完成] 备份目录: {BACKUP_DIR}")


def _ensure_tuned_params():
    """确保 tuned_params.json 包含所有新策略的默认参数"""
    fp   = os.path.join(TRACK_PATH, 'tuned_params.json')
    data = {}
    if os.path.exists(fp):
        try:
            with open(fp, encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            data = {}

    defaults = {
        'ma_convergence': {
            'MCI_THRESHOLD': 0.018, 'MCI_STRONG': 0.010,
            'VOL_SHRINK_RATIO': 0.65, 'BREAKOUT_MA_PCT': 0.018,
            'BREAKOUT_VOL_RATIO': 1.4, 'MIN_AVG_AMOUNT': 3000,
        },
        'margin_washout': {
            'FWD5_THRESHOLD': -800, 'HOLD_MIN_PCT': -3.0,
            'MAIN_NET_MIN': 500, 'VOL_SHRINK_RATIO': 0.90, 'MIN_ROE': 8.0,
        },
        'limit_propagation': {
            'LEADER_SQS_MIN': 60, 'FOLLOWER_PCT_MAX': 5.0,
            'CONFIRM_PCT_MIN': 3.0, 'CONFIRM_VOL_RATIO': 2.0,
            'POOL_EXPIRE_DAYS': 3,
        },
        'hot_money': {
            'ANALYSIS_DAYS': 30, 'SCS_RELAY_MIN': 60,
            'MIN_APPEARANCES': 3, 'RELAY_WINDOW': 5,
            'CONFIRM_NET_MIN': 300, 'CONFIRM_LDS_MIN': 58,
        },
    }

    added = False
    for key, val in defaults.items():
        if key not in data:
            data[key] = val
            added = True
            log(f"  📝 tuned_params.json 添加: {key}")

    if added:
        tmp = fp + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, fp)
        log("  ✅ tuned_params.json 已更新")
    else:
        log("  ℹ️  tuned_params.json 无需更新")


if __name__ == '__main__':
    main()
