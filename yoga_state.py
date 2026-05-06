#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧘 yoga_state.py — YOGA V12 统一状态中心
============================================================
第一性原理：交易系统的所有数据归结为4个问题的答案：
  1. regime  — 大盘环境如何？
  2. intel   — 有什么情报？
  3. top10   — 监控哪些候选？
  4. positions — 持仓股怎么操作？

所有引擎通过本模块的 read/write 接口访问状态，
不再直接操作散落的 JSON 文件。

向后兼容：写入时同步写旧格式文件（ai_focus.json 等）
============================================================
"""

import os
import json
import datetime
import fcntl
from contextlib import contextmanager
from typing import Optional, Dict, List, Any

BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
INTEL_PATH = os.path.join(BASE_PATH, 'intel')
STATE_FILE = os.path.join(TRACK_PATH, 'yoga_state.json')
STATE_LOCK_FILE = os.path.join(TRACK_PATH, '.yoga_state.lock')

os.makedirs(TRACK_PATH, exist_ok=True)


def _today() -> str:
    return datetime.datetime.now().strftime('%Y%m%d')


def _now() -> str:
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _atomic_write(filepath: str, data: dict):
    """原子写入：先写临时文件再 rename，防止写一半崩溃"""
    tmp = filepath + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, filepath)


@contextmanager
def _state_lock(shared: bool):
    """统一状态锁。读用共享锁，读改写更新用排他锁。"""
    os.makedirs(TRACK_PATH, exist_ok=True)
    with open(STATE_LOCK_FILE, 'a', encoding='utf-8') as lock_file:
        lock_mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(lock_file.fileno(), lock_mode)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _safe_read(filepath: str, default=None):
    """安全读取 JSON"""
    if not os.path.exists(filepath):
        return default
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


# ============================================================
#  核心状态结构
# ============================================================

def _empty_state() -> dict:
    return {
        "version": "v12.0",
        "updated_at": _now(),
        "date": _today(),

        # ① 大盘环境
        "regime": {
            "score": 50,
            "type": "OSCILLATION",
            "max_position": 0.4,
            "single_max": 0.2,
            "desc": "",
            "params": {},
        },

        # ② 情报
        "intel": {
            "hot_sectors": [],
            "weak_sectors": [],
            "risk_warnings": [],
            "opportunities": [],
            "ai_summary": "",
            "news_highlights": [],
        },

        # ③ Top 10 候选
        "top10": [],

        # ④ 持仓股
        "positions": [],
    }


# ============================================================
#  读接口
# ============================================================

def _load_unlocked() -> dict:
    """加载完整状态。支持 T-1 日 top10 跨日保留（Pipeline T日23:10写，Brain T+1日09:26读）"""
    state = _safe_read(STATE_FILE, None)
    if state and state.get('date') == _today():
        # V12.2修复: 日期匹配但 top10 为空，尝试从 pipeline_report 兜底
        if not state.get('top10'):
            import glob as _gl
            _reports = sorted(_gl.glob(os.path.join(TRACK_PATH, 'pipeline_report_*.json')))
            if _reports:
                try:
                    _rpt = _safe_read(_reports[-1], {})
                    _picks = _rpt.get('top_picks', [])
                    if _picks:
                        state['top10'] = [
                            {
                                "ts_code": (p['code'] + ('.SH' if p['code'].startswith(('6','5')) else '.SZ'))
                                           if '.' not in p.get('code','') else p.get('code',''),
                                "name": p.get('name',''),
                                "inst_score": p.get('inst_score', 0),
                                "source": p.get('source', ''),
                            }
                            for p in _picks if p.get('code')
                        ]
                        print(f"[yoga_state] top10为空，从pipeline_report恢复: {len(state['top10'])} 只")
                except Exception:
                    pass
        return state
    recovered = _recover_from_legacy()
    # 跨日修复：恢复后 top10 为空但原 state 有数据，保留前日候选池
    if not recovered.get('top10') and state and state.get('top10'):
        recovered['top10'] = state['top10']
        recovered['_top10_from_prev_day'] = state.get('date', '')
        print(f"[yoga_state] 跨日保留 top10: {len(state['top10'])} 只 (from {state.get('date','')})")
    return recovered


def load() -> dict:
    with _state_lock(shared=True):
        return _load_unlocked()


def get_regime() -> dict:
    """获取市场环境评估"""
    return load().get('regime', _empty_state()['regime'])


def get_intel() -> dict:
    """获取情报"""
    return load().get('intel', _empty_state()['intel'])


def get_top10() -> list:
    """获取 Top 10 候选列表"""
    return load().get('top10', [])


def get_positions() -> list:
    """获取持仓列表"""
    return load().get('positions', [])


def get_all_watch_codes() -> list:
    """获取所有需要监控的 ts_code（Top10 + 持仓，去重）"""
    state = load()
    codes = set()
    for t in state.get('top10', []):
        if t.get('ts_code'):
            codes.add(t['ts_code'])
    for p in state.get('positions', []):
        if p.get('ts_code'):
            codes.add(p['ts_code'])
    return sorted(codes)


# ============================================================
#  写接口
# ============================================================

def _save_unlocked(state: dict):
    """保存完整状态（原子写入）"""
    state['updated_at'] = _now()
    state['date'] = _today()
    _atomic_write(STATE_FILE, state)
    # 向后兼容：同步写旧格式
    _sync_legacy(state)


def save(state: dict):
    with _state_lock(shared=False):
        _save_unlocked(state)


def _update_state(mutator):
    """把 read-modify-write 整段包进同一把锁里，避免并发覆盖。"""
    with _state_lock(shared=False):
        state = _load_unlocked()
        mutator(state)
        _save_unlocked(state)


def update_regime(regime: dict):
    """更新市场环境"""
    def _mutate(state: dict):
        state['regime'].update(regime)
    _update_state(_mutate)


def update_intel(intel: dict):
    """更新情报"""
    def _mutate(state: dict):
        state['intel'].update(intel)
    _update_state(_mutate)


def update_top10(top10: list):
    """更新 Top 10 候选"""
    def _mutate(state: dict):
        state['top10'] = top10
    _update_state(_mutate)


def update_positions(positions: list):
    """更新持仓"""
    def _mutate(state: dict):
        state['positions'] = positions
    _update_state(_mutate)


def update_top10_and_positions(top10: list, positions: list):
    """同时更新 Top 10 和持仓（pipeline 场景）"""
    def _mutate(state: dict):
        state['top10'] = top10
        state['positions'] = positions
    _update_state(_mutate)


# ============================================================
#  向后兼容：同步写旧格式文件
# ============================================================

def _sync_legacy(state: dict):
    """将统一状态同步写入旧格式文件，确保旧模块不崩"""
    try:
        # 1. ai_focus.json（Monitor 读取）
        top10 = state.get('top10', [])
        positions = state.get('positions', [])
        ai_focus = {
            "date": state.get('date', _today()),
            "generated_at": state.get('updated_at', _now()),
            "version": "v2.0",
            "source": "yoga_state",
            "positions": [
                {
                    "ts_code": p.get("ts_code", ""),
                    "name": p.get("name", ""),
                    "inst_score": p.get("inst_score", 0),
                    "factor_score": p.get("factor_score", 0),
                    "source": "position",
                }
                for p in positions
            ],
            "top10": top10,
            # 兼容旧 Monitor 的 stocks 字段
            "stocks": [
                {
                    "ts_code": t.get("ts_code", ""),
                    "name": t.get("name", ""),
                    "rank": t.get("rank", i + 1),
                    "score": t.get("inst_score", 0),
                    "source": t.get("source", ""),
                    "inst_grade": t.get("inst_grade", ""),
                    "factor_score": t.get("factor_score", 0),
                    "trade_style": t.get("trade_style", "swing"),
                }
                for i, t in enumerate(top10)
            ],
        }
        _atomic_write(os.path.join(TRACK_PATH, 'ai_focus.json'), ai_focus)
    except Exception:
        pass  # 兼容写入失败不影响主流程

    try:
        # 2. regime_today.json 兼容
        regime = state.get('regime', {})
        if regime.get('score') is not None:
            regime_file = os.path.join(BASE_PATH, 'regime_today.json')
            existing = _safe_read(regime_file, {})
            existing['score'] = regime.get('score', 50)
            existing['regime_type'] = regime.get('type', 'OSCILLATION')
            existing['updated_by_state'] = _now()
            _atomic_write(regime_file, existing)
    except Exception:
        pass


# ============================================================
#  从旧格式恢复（首次迁移 & 兜底）
# ============================================================

def _recover_from_legacy() -> dict:
    """从旧格式文件恢复状态（兜底逻辑）"""
    state = _empty_state()

    # 恢复 regime
    try:
        regime_file = os.path.join(BASE_PATH, 'regime_today.json')
        regime_data = _safe_read(regime_file, {})
        if regime_data:
            state['regime']['score'] = regime_data.get('score', 50)
            state['regime']['type'] = regime_data.get('regime_type', 'OSCILLATION')
            state['regime']['desc'] = regime_data.get('description', '')
            # 从 dynamic_factors 推算仓位参数
            score = state['regime']['score']
            if score >= 65:
                state['regime']['max_position'] = 0.6
                state['regime']['single_max'] = 0.3
            elif score < 45:
                state['regime']['max_position'] = 0.2
                state['regime']['single_max'] = 0.1
            else:
                state['regime']['max_position'] = 0.4
                state['regime']['single_max'] = 0.2
    except Exception:
        pass

    # 恢复 top10 + positions (从 ai_focus.json)
    # 2026-05-05 fix: datetime.now() 应为 datetime.datetime.now()，原写法在 except 内静默失败
    try:
        focus = _safe_read(os.path.join(TRACK_PATH, 'ai_focus.json'), {})
        _yesterday = (datetime.datetime.now() - datetime.timedelta(days=2)).strftime('%Y%m%d')
        # V12.2修复: 允许T-1/T-2日数据恢复（Pipeline T日23:10写，intel T+1日08:20读）
        if focus and focus.get('date', '') >= _yesterday:
            if focus.get('top10'):
                state['top10'] = focus['top10']
            if focus.get('positions'):
                state['positions'] = focus['positions']
    except Exception as _e:
        print(f"[yoga_state] WARN legacy ai_focus 恢复失败: {_e}")

    # 兜底: 从最新 pipeline_report 恢复 top10
    if not state['top10']:
        import glob as _gl
        _reports = sorted(_gl.glob(os.path.join(TRACK_PATH, 'pipeline_report_*.json')))
        if _reports:
            try:
                _rpt = _safe_read(_reports[-1], {})
                _picks = _rpt.get('top_picks', [])
                if _picks:
                    state['top10'] = [
                        {
                            "ts_code": (p['code'] + ('.SH' if p['code'].startswith(('6','5')) else '.SZ'))
                                       if '.' not in p.get('code','') else p.get('code',''),
                            "name": p.get('name',''),
                            "inst_score": p.get('inst_score', 0),
                            "source": p.get('source', ''),
                        }
                        for p in _picks if p.get('code')
                    ]
                    print(f"[yoga_state] pipeline_report 兜底恢复 top10: {len(state['top10'])} 只")
            except Exception:
                pass

    # 恢复 positions (从 positions.json 兜底)
    if not state['positions']:
        try:
            pos_data = _safe_read(os.path.join(TRACK_PATH, 'positions.json'), {})
            if pos_data:
                state['positions'] = [
                    {
                        "ts_code": p.get("ts_code", ""),
                        "name": p.get("name", ""),
                        "buy_price": p.get("buy_price", 0),
                        "stop_loss": p.get("stop_loss", 0),
                        "target": p.get("target", 0),
                        "source": "positions.json",
                    }
                    for p in pos_data.get('positions', [])
                    if p.get('ts_code')
                ]
        except Exception:
            pass

    # 恢复 intel (从最新 brief)
    try:
        brief_file = os.path.join(INTEL_PATH, f'brief_{_today()}.json')
        brief = _safe_read(brief_file, {})
        if brief:
            intel = brief.get('intelligence', {})
            state['intel']['hot_sectors'] = intel.get('hot_sectors', [])
            state['intel']['risk_warnings'] = intel.get('risk_warnings', [])
            state['intel']['opportunities'] = intel.get('opportunities', [])
            state['intel']['ai_summary'] = intel.get('ai_summary', '')
    except Exception:
        pass

    return state


# ============================================================
#  便捷工具
# ============================================================

def print_status():
    """打印当前状态摘要"""
    state = load()
    r = state['regime']
    t10 = state['top10']
    pos = state['positions']

    print(f"\n{'=' * 50}")
    print(f"🧘 YOGA State ({state.get('date', '?')})")
    print(f"   更新于: {state.get('updated_at', '?')}")
    print(f"{'=' * 50}")

    print(f"\n📊 Regime: {r.get('type', '?')} ({r.get('score', '?')}分)")
    print(f"   仓位上限: {r.get('max_position', 0)*100:.0f}%"
          f"   单票: {r.get('single_max', 0)*100:.0f}%")

    print(f"\n🎯 Top 10: {len(t10)} 只")
    for i, t in enumerate(t10[:10]):
        print(f"   {i+1:>2}. {t.get('name','?'):>6}({t.get('ts_code','')}) "
              f"inst={t.get('inst_score',0):+.0f} "
              f"src={t.get('source','')}")

    print(f"\n💼 持仓: {len(pos)} 只")
    for p in pos:
        print(f"   · {p.get('name','?'):>6}({p.get('ts_code','')}) "
              f"buy={p.get('buy_price',0)} "
              f"tactic={p.get('tactic','HOLD')}")

    intel = state['intel']
    if intel.get('hot_sectors'):
        print(f"\n🔥 热点: {', '.join(intel['hot_sectors'][:5])}")
    if intel.get('risk_warnings'):
        print(f"⚠️  风险: {', '.join(intel['risk_warnings'][:3])}")


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'status':
        print_status()
    elif len(sys.argv) > 1 and sys.argv[1] == 'init':
        state = _recover_from_legacy()
        save(state)
        print(f"✅ yoga_state.json 初始化完成")
        print_status()
    else:
        print("用法:")
        print("  python3 yoga_state.py status  # 查看状态")
        print("  python3 yoga_state.py init    # 从旧文件初始化")
