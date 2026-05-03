#!/usr/bin/env python3
"""
yoga_strategy_evolution.py — YOGA 策略进化引擎
基于回测数据 + 信号追踪结果，自动调整策略权重和筛选规则

工作流:
1. 读取 pattern_backtest_result.json (历史回测统计)
2. 读取 signal_track_*.json (实盘信号追踪)
3. 计算各模式/引擎的真实胜率
4. [V31-HP2] EWMA 增量更新三源权重 (backtest/signal/sliding)
5. blend_and_clamp 平滑过渡 → strategy_weights.json
6. 生成进化报告 → strategy_evolution_report.json

调度: 每周日晚或手动运行

[V31-HP2] EWMA 设计来源: Opus 4.7 架构方案
  - 三源独立 alpha (backtest=0.0115, signal=0.0341, sliding=0.1294)
  - 平滑过渡 beta=0.3, max_delta=0.05
  - 信任度按 N_eff 自动软切换
  - ewma_state checkpoint 支持增量更新
"""

import json, os, glob, math, hashlib
from datetime import datetime
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')

# ═══════════════════════════════════════════════════
# [V31-HP2] EWMA 衰减配置 (Opus 4.7 设计)
# alpha = 1 - exp(-ln2 / H), H=半衰期(交易日)
# ═══════════════════════════════════════════════════
EWMA_CONFIG = {
    'alpha_backtest': 0.0115,   # H≈60日(3个月), 长周期信心
    'alpha_signal':   0.0341,   # H≈20日(1个月), 实盘跟踪
    'alpha_sliding':  0.1294,   # H≈5日(1周), 短期适应
    'beta_blend':     0.30,     # 每日朝目标移动30%
    'max_delta':      0.05,     # 单策略单日权重最多±5%
}
SCHEMA_VERSION = "2.0"
EWMA_STATE_PATH = os.path.join(TRACK, 'ewma_state.json')


# ═══════════════════════════════════════════════════
# [V31-HP2] EWMA 核心算法
# ═══════════════════════════════════════════════════

def _ewma_update(state, new_value, alpha):
    """
    单源 EWMA 增量更新。
    state: {"S": float, "W": float, "N_eff": float, "score": float}
    new_value: 当期观测值 (PnL/期望/胜率打分)
    alpha: 衰减系数

    返回: 更新后的 state dict
    """
    S = state.get('S', 0.0)
    W = state.get('W', 0.0)
    N_eff = state.get('N_eff', 0.0)

    # 注入新观测
    S = (1 - alpha) * S + alpha * new_value
    W = (1 - alpha) * W + alpha * 1.0  # weight_raw=1.0 (均等权)
    N_eff = N_eff * (1 - alpha) + 1.0

    # 计算当前 EWMA 估计
    score = S / max(W, 1e-9)

    return {
        'S': round(S, 6),
        'W': round(W, 6),
        'N_eff': round(N_eff, 2),
        'score': round(score, 4),
    }


def _sigmoid(x):
    """数值安全的 sigmoid"""
    x = max(-20, min(20, x))
    return 1.0 / (1.0 + math.exp(-x))


def _compute_trust_weights(n_eff_bt, n_eff_sig, n_eff_slid):
    """
    [V31-HP2] 基于 N_eff 的信任度软切换。
    样本少时偏向长周期 backtest，样本充足时 sliding 权重上升。
    """
    c_slid = _sigmoid((n_eff_slid - 5) / 2) * 0.4
    c_sig = _sigmoid((n_eff_sig - 10) / 3) * 0.4
    c_bt = max(0.2, 1.0 - c_slid - c_sig)
    # 归一化
    total = c_bt + c_sig + c_slid
    return {
        'bt': round(c_bt / total, 3),
        'sig': round(c_sig / total, 3),
        'sliding': round(c_slid / total, 3),
    }


def _blend_and_clamp(prev_weight, target_weight, beta, max_delta):
    """
    [V31-HP2] 平滑过渡 + 单日变动上限。
    防止权重一夜剧变。
    """
    raw = beta * target_weight + (1 - beta) * prev_weight
    delta = raw - prev_weight
    delta = max(-max_delta, min(max_delta, delta))
    return round(prev_weight + delta, 4)


def _load_ewma_state():
    """加载 EWMA checkpoint"""
    if os.path.exists(EWMA_STATE_PATH):
        try:
            with open(EWMA_STATE_PATH) as f:
                data = json.load(f)
            if data.get('schema_version') == SCHEMA_VERSION:
                return data
        except Exception:
            pass
    return None


def _save_ewma_state(state_data):
    """保存 EWMA checkpoint"""
    with open(EWMA_STATE_PATH, 'w') as f:
        json.dump(state_data, f, ensure_ascii=False, indent=2)


def _obs_hash(backtest, tracks):
    """生成观测指纹，防重复更新"""
    raw = json.dumps({
        'bt_keys': sorted(backtest.get('results', {}).keys()) if backtest else [],
        'track_count': len(tracks),
        'track_last': tracks[-1].get('date', '') if tracks else '',
    }, sort_keys=True)
    return hashlib.md5(raw.encode()).hexdigest()[:12]


# ═══════════════════════════════════════════════════
# 原始观测值提取 (从 V23 逻辑保留)
# ═══════════════════════════════════════════════════

def load_backtest_results():
    """加载回测结果"""
    path = os.path.join(TRACK, 'pattern_backtest_result.json')
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return None


def load_signal_tracks():
    """加载所有信号追踪数据 (兼容新旧两种格式)"""
    all_results = []

    # 新格式: signal_track_*.json (yoga_signal_tracker.py产出)
    # 结构: {results: [{ts_code, pnl_t1, pnl_t2, engine, action, ...}]}
    for f_path in sorted(glob.glob(os.path.join(TRACK, 'signal_track_*.json'))):
        with open(f_path) as f:
            data = json.load(f)
        all_results.extend(data.get('results', []))

    # 旧格式: signal_tracking_*.json (jaeger_signal_tracker.py产出)
    # 结构: {signals: [{ts_code, action, confidence, tracking: {total_return_pct, ...}}]}
    for f_path in sorted(glob.glob(os.path.join(TRACK, 'signal_tracking_*.json'))):
        with open(f_path) as f:
            data = json.load(f)
        for sig in data.get('signals', []):
            tracking = sig.get('tracking', {})
            if not tracking or tracking.get('days_tracked', 0) == 0:
                continue
            # 转换为统一格式
            all_results.append({
                'ts_code': sig.get('ts_code', ''),
                'name': sig.get('name', ''),
                'action': sig.get('action', ''),
                'engine': sig.get('engine', 'unknown'),
                'confidence': sig.get('confidence', 0),
                'pnl_t1': tracking.get('total_return_pct', 0),
                'pnl_t2': tracking.get('total_return_pct', 0),
                'date': sig.get('_signal_date', sig.get('date', '')),
                'track_date': data.get('date', ''),
                '_source': 'signal_tracking',
            })

    return all_results


def compute_engine_stats(tracks):
    """按引擎(Opus/Qwen)和Action统计"""
    stats = defaultdict(lambda: {'total': 0, 'wins': 0, 'pnl_sum': 0, 'signals': []})

    for r in tracks:
        eng = r.get('engine', 'unknown')
        action = r.get('action', 'unknown')
        pnl = r.get('pnl_t1', 0)
        if pnl is None:
            continue

        key = f"{eng}_{action}"
        stats[key]['total'] += 1
        stats[key]['pnl_sum'] += pnl
        if pnl > 0:
            stats[key]['wins'] += 1
        stats[key]['signals'].append(r)

    return dict(stats)


def _extract_raw_observations(backtest, tracks):
    """
    从原始数据中提取三源的观测值。
    返回: {strategy_key: {bt_score, sig_score, slid_score, meta}}
    """
    observations = {}

    # ── 源1: 回测 ──
    if backtest:
        results = backtest.get('results', {})
        max_exp = max((abs(r.get('expectation', 0)) for r in results.values()), default=1) or 1
        for key, stats in results.items():
            exp = stats.get('expectation', 0)
            total = stats.get('total', 0)
            volume_factor = min(1.0, total / 200)
            score = exp * volume_factor
            raw_weight = max(0.1, 1.0 + score / max_exp)
            if key not in observations:
                observations[key] = {'bt': None, 'sig': None, 'slid': None, 'meta': {}}
            observations[key]['bt'] = raw_weight
            observations[key]['meta'].update({
                'win_rate': stats.get('win_rate', 0),
                'expectation': exp,
                'total_signals': total,
                'pattern_name': stats.get('pattern', key),
            })

    # ── 源2: 信号追踪 ──
    if tracks:
        eng_stats = compute_engine_stats(tracks)
        for key, st in eng_stats.items():
            if st['total'] < 3:
                continue
            avg_pnl = st['pnl_sum'] / st['total']
            raw_weight = 1.0 + avg_pnl / 5
            stg_key = f'engine_{key}'
            if stg_key not in observations:
                observations[stg_key] = {'bt': None, 'sig': None, 'slid': None, 'meta': {}}
            observations[stg_key]['sig'] = raw_weight
            observations[stg_key]['meta'].update({
                'win_rate': round(st['wins'] / st['total'] * 100, 1),
                'avg_pnl': round(avg_pnl, 2),
                'total_signals': st['total'],
            })

    # ── 源3: 滑动窗口 ──
    if tracks:
        DECAY = 0.9
        WINDOW = 10
        now = datetime.now()
        recent = defaultdict(lambda: {'weighted_pnl': 0, 'weight_sum': 0, 'count': 0})
        for r in tracks:
            date_str = r.get('date', r.get('track_date', ''))
            if not date_str:
                continue
            try:
                sig_date = datetime.strptime(str(date_str)[:8], '%Y%m%d')
                days_ago = (now - sig_date).days
                if days_ago > WINDOW * 2:
                    continue
                decay_w = DECAY ** min(days_ago, WINDOW)
            except (ValueError, TypeError):
                continue
            eng = r.get('engine', 'unknown')
            action = r.get('action', 'unknown')
            pnl = r.get('pnl_t1', 0) or 0
            key = f"sliding_{eng}_{action}"
            recent[key]['weighted_pnl'] += pnl * decay_w
            recent[key]['weight_sum'] += decay_w
            recent[key]['count'] += 1

        for key, st in recent.items():
            if st['count'] >= 2 and st['weight_sum'] > 0:
                wavg = st['weighted_pnl'] / st['weight_sum']
                raw_weight = 1.0 + wavg / 5
                if key not in observations:
                    observations[key] = {'bt': None, 'sig': None, 'slid': None, 'meta': {}}
                observations[key]['slid'] = raw_weight
                observations[key]['meta'].update({
                    'sliding_avg_pnl': round(wavg, 3),
                    'recent_signals': st['count'],
                })

    return observations


# ═══════════════════════════════════════════════════
# [V31-HP2] EWMA 融合 + 平滑输出
# ═══════════════════════════════════════════════════

def generate_weights(backtest, tracks):
    """
    [V31-HP2] EWMA 增强版权重生成器。
    1. 提取三源原始观测
    2. 加载 EWMA state checkpoint
    3. 每个策略三源独立 EWMA 更新
    4. 按 N_eff 信任度融合
    5. blend_and_clamp 平滑输出
    """
    today = datetime.now().strftime('%Y%m%d')
    cfg = EWMA_CONFIG

    # 1. 提取原始观测值
    raw_obs = _extract_raw_observations(backtest, tracks)
    if not raw_obs:
        return {}

    # 2. 加载 checkpoint
    saved = _load_ewma_state()
    prev_strategies = saved.get('strategies', {}) if saved else {}
    current_hash = _obs_hash(backtest, tracks)

    # 3. 逐策略 EWMA 更新
    strategies_out = {}
    weights_out = {}

    for stg_key, obs in raw_obs.items():
        prev = prev_strategies.get(stg_key, {})
        prev_ewma = prev.get('ewma_state', {})

        # 三源独立 EWMA
        bt_state = prev_ewma.get('backtest', {'S': 0, 'W': 0, 'N_eff': 0, 'score': 1.0})
        sig_state = prev_ewma.get('signal_track', {'S': 0, 'W': 0, 'N_eff': 0, 'score': 1.0})
        slid_state = prev_ewma.get('sliding', {'S': 0, 'W': 0, 'N_eff': 0, 'score': 1.0})

        if obs['bt'] is not None:
            bt_state = _ewma_update(bt_state, obs['bt'], cfg['alpha_backtest'])
        if obs['sig'] is not None:
            sig_state = _ewma_update(sig_state, obs['sig'], cfg['alpha_signal'])
        if obs['slid'] is not None:
            slid_state = _ewma_update(slid_state, obs['slid'], cfg['alpha_sliding'])

        # 4. 信任度融合
        trust = _compute_trust_weights(
            bt_state['N_eff'], sig_state['N_eff'], slid_state['N_eff']
        )
        target = (
            trust['bt'] * bt_state['score'] +
            trust['sig'] * sig_state['score'] +
            trust['sliding'] * slid_state['score']
        )

        # 5. 平滑过渡
        prev_weight = prev.get('weight', target)  # 冷启动用 target
        smoothed = _blend_and_clamp(
            prev_weight, target,
            cfg['beta_blend'], cfg['max_delta']
        )

        # 保存策略状态 (checkpoint)
        strategies_out[stg_key] = {
            'weight': smoothed,
            'weight_target': round(target, 4),
            'weight_prev': round(prev_weight, 4),
            'ewma_state': {
                'backtest': bt_state,
                'signal_track': sig_state,
                'sliding': slid_state,
            },
            'trust_weights': trust,
            'last_obs_hash': current_hash,
            'last_updated': today,
        }

        # 保持旧 API 兼容的 weights dict
        meta = obs.get('meta', {})
        weights_out[stg_key] = {
            'weight': smoothed,
            'weight_target': round(target, 4),
            'win_rate': meta.get('win_rate', 0),
            'expectation': meta.get('expectation', meta.get('avg_pnl', 0)),
            'total_signals': meta.get('total_signals', meta.get('recent_signals', 0)),
            'pattern_name': meta.get('pattern_name', stg_key),
            'source': 'ewma_v2',
            'trust_weights': trust,
            'last_updated': today,
        }

    # 6. 保存 EWMA checkpoint
    ewma_snapshot = {
        'schema_version': SCHEMA_VERSION,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'trading_date': today,
        'decay_config': cfg,
        'strategies': strategies_out,
        'obs_hash': current_hash,
    }
    _save_ewma_state(ewma_snapshot)

    return weights_out


def run_evolution():
    """运行策略进化"""
    print(f"\n{'='*50}")
    print(f"  🧬 YOGA 策略进化引擎 [V31-HP2 EWMA]")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*50}\n")

    # 1. 加载数据
    backtest = load_backtest_results()
    tracks = load_signal_tracks()

    print(f"  📊 回测数据: {'✅' if backtest else '❌'}")
    print(f"  📊 信号追踪: {len(tracks)} 条记录")

    # [V31-HP2] 显示 EWMA 状态
    prev_state = _load_ewma_state()
    if prev_state:
        prev_date = prev_state.get('trading_date', '?')
        prev_count = len(prev_state.get('strategies', {}))
        print(f"  📊 EWMA 状态: ✅ (上次={prev_date}, {prev_count}个策略)")
    else:
        print(f"  📊 EWMA 状态: 🆕 首次初始化")

    # 2. 生成权重
    weights = generate_weights(backtest, tracks)

    # 3. 排序并输出
    print(f"\n  === 策略权重排名 (EWMA) ===\n")
    sorted_w = sorted(weights.items(), key=lambda x: x[1].get('expectation', x[1].get('avg_pnl', 0)), reverse=True)

    for rank, (key, w) in enumerate(sorted_w, 1):
        name = w.get('pattern_name', key)
        emoji = '🔥' if w['weight'] > 1.3 else '✅' if w['weight'] > 1.0 else '⚠️' if w['weight'] > 0.5 else '❌'
        trust = w.get('trust_weights', {})
        trust_str = f"bt={trust.get('bt','-')} sig={trust.get('sig','-')} slid={trust.get('sliding','-')}"
        print(f"  {rank}. {emoji} {name:20s} 权重:{w['weight']:>5.3f} (目标:{w.get('weight_target',0):>5.3f}) | "
              f"胜率:{w.get('win_rate',0):>5.1f}% | 样本:{w.get('total_signals',0)} | {trust_str}")

    # 4. 保存权重配置 (保持旧 API 兼容)
    weight_path = os.path.join(TRACK, 'strategy_weights.json')
    output = {
        'schema_version': SCHEMA_VERSION,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'ewma_config': EWMA_CONFIG,
        'weights': weights,
        'recommendations': [],
    }

    # 生成建议
    for key, w in sorted_w:
        exp = w.get('expectation', w.get('avg_pnl', 0))
        if exp > 1.0 and w.get('win_rate', 0) > 60:
            output['recommendations'].append(f"🔥 加权: {w.get('pattern_name', key)} (胜率{w['win_rate']:.0f}%, 期望{exp:+.2f}%)")
        elif exp < 0:
            output['recommendations'].append(f"⚠️ 降权: {w.get('pattern_name', key)} (负期望)")

    with open(weight_path, 'w') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n  💾 权重配置: {weight_path}")

    # 5. 保存进化报告
    report = {
        'evolution_time': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'schema_version': SCHEMA_VERSION,
        'data_sources': {
            'backtest': backtest.get('period', 'N/A') if backtest else 'N/A',
            'signal_tracks': len(tracks),
        },
        'weights': weights,
        'top_strategies': [k for k, w in sorted_w[:3]],
        'weak_strategies': [k for k, w in sorted_w if w.get('expectation', w.get('avg_pnl', 0)) < 0],
    }
    report_path = os.path.join(TRACK, 'strategy_evolution_report.json')
    with open(report_path, 'w') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"  📋 进化报告: {report_path}")

    # [V31-HP2] EWMA 状态已在 generate_weights 内保存
    print(f"  🔄 EWMA 状态: {EWMA_STATE_PATH}")

    return output


if __name__ == '__main__':
    run_evolution()
