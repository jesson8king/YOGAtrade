#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 yoga_backtest_hub.py — V25.1 回测统一聚合引擎
============================================================

核心职责:
  1. 聚合五个数据源: signal_tracking / performance / backtest / factor / kpl_convergence
  2. 计算各策略动态权重 → track/strategy_weights.json
  3. 计算信心度校准表 → track/backtest_hub.json
  4. 计算因子权重反馈 → track/factor_feedback.json (消费 factor_backtest)
  5. [V25.1] KPL 概念共振校准 → track/kpl_calibration.json (回流雷达阈值)

数据流:
  track/signal_tracking_*.json  ─┐
  track/performance_*.json      ─┤ → backtest_hub.json
  output/backtest/*.json        ─┤ → strategy_weights.json
  factor_backtest/reports/*.md  ─┤ → factor_feedback.json
  kpl_backtest.py 250天回测     ─┘ → kpl_calibration.json

运行时机: 每日 20:17 由调度器触发（在 signal-track/performance/position-backtest 之后）
============================================================
"""
import os
import sys
import json
import glob
import datetime
from collections import defaultdict

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
sys.path.insert(0, BASE_PATH)

MODULE = 'BacktestHub'

def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'[{ts}][{MODULE}] {msg}', flush=True)


def safe_json_load(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def safe_json_save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ============================================================
# 数据源 1: signal_tracking (全量信号 T+1/T+2 胜率)
# ============================================================

def _load_signal_tracking_stats(window_days=30):
    """从 signal_tracking_*.json 提取各策略原始胜率"""
    files = sorted(glob.glob(os.path.join(TRACK_PATH, 'signal_tracking_*.json')))
    if not files:
        log('⚠️ 无 signal_tracking 文件')
        return {}

    # 只取最近 window_days 天
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=window_days)).strftime('%Y%m%d')
    recent_files = [f for f in files if os.path.basename(f).replace('signal_tracking_', '').replace('.json', '') >= cutoff]
    if not recent_files:
        recent_files = files[-7:]  # fallback: 至少取最近7个文件

    strategy_stats = defaultdict(lambda: {'total': 0, 'wins': 0, 'brain_buys': 0, 'brain_buy_wins': 0})

    # [V29-③] unknown 策略噪声隔离：未归因信号 (raw_winrate 0.1%) 单独入 noise_*
    #         不再计入 BUY 池权重，避免污染 calc_dynamic_weights / Brain 决策
    noise_count = 0
    noise_signals = []  # 收集 unknown 进 track/noise/

    for f in recent_files:
        data = safe_json_load(f, {})
        signals = data.get('signals', [])
        for sig in signals:
            tracking = sig.get('tracking', {})
            if tracking.get('days_tracked', 0) <= 0:
                continue

            source = sig.get('strategy_source', sig.get('source', 'unknown'))
            if not source:
                source = 'unknown'

            t1_t2_win = tracking.get('t1_t2_win', False)
            action = sig.get('action', '')

            # [V29-③] unknown 噪声隔离：仅记录原始信号，不计入策略权重
            if source == 'unknown':
                noise_count += 1
                noise_signals.append({
                    'date': os.path.basename(f).replace('signal_tracking_', '').replace('.json', ''),
                    'ts_code': sig.get('ts_code', ''),
                    'name': sig.get('name', ''),
                    'action': action,
                    'confidence': sig.get('confidence'),
                    't1_t2_win': t1_t2_win,
                    'max_gain_pct': tracking.get('max_gain_t1_t2_pct'),
                })
                continue

            st = strategy_stats[source]
            st['total'] += 1
            if t1_t2_win:
                st['wins'] += 1
            if action == 'BUY':
                st['brain_buys'] += 1
                if t1_t2_win:
                    st['brain_buy_wins'] += 1

    # [V29-③] 持久化 noise_*.jsonl 供日后归因复盘
    if noise_signals:
        try:
            noise_dir = os.path.join(TRACK_PATH, 'noise')
            os.makedirs(noise_dir, exist_ok=True)
            stamp = datetime.datetime.now().strftime('%Y%m%d')
            noise_path = os.path.join(noise_dir, f'unknown_signals_{stamp}.jsonl')
            with open(noise_path, 'w', encoding='utf-8') as nf:
                for ns in noise_signals:
                    nf.write(json.dumps(ns, ensure_ascii=False) + '\n')
            log(f'🚮 [V29-③] unknown 策略噪声 {noise_count} 条 → {noise_path}')
        except Exception as _e:
            log(f'⚠️ [V29-③] noise 写入失败: {_e}')

    # 计算胜率
    result = {}
    for source, st in strategy_stats.items():
        raw_winrate = round(st['wins'] / st['total'] * 100, 1) if st['total'] > 0 else 0
        brain_winrate = round(st['brain_buy_wins'] / st['brain_buys'] * 100, 1) if st['brain_buys'] > 0 else 0
        result[source] = {
            'total_signals': st['total'],
            'raw_wins': st['wins'],
            'raw_winrate': raw_winrate,
            'brain_buys': st['brain_buys'],
            'brain_buy_wins': st['brain_buy_wins'],
            'brain_winrate': brain_winrate,
        }

    log(f'📡 signal_tracking: {len(recent_files)}天, {len(result)}个策略')
    return result


# ============================================================
# 数据源 2: 从 signal_tracking 提取 Brain BUY 绩效 + 信心度校准
# (替代空壳 performance 模块 — performance_*.json 数据为零)
# ============================================================

def _load_performance_stats(window_days=30):
    """
    从 signal_tracking_*.json 提取 Brain BUY 信号的盈亏分布 + 信心度校准

    为什么不用 performance_*.json:
      performance 依赖 signals_*.json (覆盖率52%, BUY信号稀少)
      signal_tracking 依赖 pipeline_report + pick + brain_evening (覆盖率100%)
      且 signal_tracking 每条信号都带 confidence + tracking.total_return_pct
    """
    files = sorted(glob.glob(os.path.join(TRACK_PATH, 'signal_tracking_*.json')))
    if not files:
        log('⚠️ 无 signal_tracking 文件用于绩效分析')
        return {}

    cutoff = (datetime.datetime.now() - datetime.timedelta(days=window_days)).strftime('%Y%m%d')
    recent_files = [f for f in files if os.path.basename(f).replace('signal_tracking_', '').replace('.json', '') >= cutoff]
    if not recent_files:
        recent_files = files[-7:]

    all_trades = []       # 所有有 BUY action 且被追踪的信号
    all_signals = []      # 所有被追踪的信号（含 WATCH/REJECT）
    conf_buckets = defaultdict(list)  # {conf: [pnl_list]}

    for f in recent_files:
        data = safe_json_load(f, {})
        for sig in data.get('signals', []):
            tracking = sig.get('tracking', {})
            days_tracked = tracking.get('days_tracked', 0)
            if days_tracked <= 0:
                continue

            conf = int(sig.get('confidence', 0) or 0)
            action = sig.get('action', '')

            # 使用 max_gain_t1_t2_pct 作为"机会收益"，total_return_pct 作为"实际收益"
            max_gain = tracking.get('max_gain_t1_t2_pct') or tracking.get('max_gain_pct', 0)
            total_return = tracking.get('total_return_pct', 0)

            if max_gain is None:
                max_gain = 0
            max_gain = float(max_gain)
            total_return = float(total_return or 0)

            # 用 T+1 close 作为盈亏判断
            pnl = total_return  # 信号发出到当前的累积收益

            # 收集所有信号的信心度校准数据（不限于 BUY）
            if conf > 0:
                conf_buckets[conf].append(pnl)

            # 仅统计 BUY 信号的交易绩效
            if action == 'BUY':
                all_trades.append({
                    'pnl': pnl,
                    'max_gain': max_gain,
                    'confidence': conf,
                    'name': sig.get('name', ''),
                })

            all_signals.append({
                'pnl': pnl,
                'confidence': conf,
                'action': action,
            })

    # Brain BUY 绩效统计
    brain_stats = {}
    if all_trades:
        wins = [t for t in all_trades if t['pnl'] > 0]
        losses = [t for t in all_trades if t['pnl'] <= 0]

        avg_win = round(sum(t['pnl'] for t in wins) / len(wins), 2) if wins else 0
        avg_loss = round(sum(t['pnl'] for t in losses) / len(losses), 2) if losses else 0
        payoff_ratio = round(abs(avg_win / avg_loss), 2) if avg_loss != 0 else 99.9
        win_rate = round(len(wins) / len(all_trades) * 100, 1)
        expectancy = round(win_rate / 100 * avg_win + (1 - win_rate / 100) * avg_loss, 3)

        brain_stats = {
            'total_trades': len(all_trades),
            'win_count': len(wins),
            'loss_count': len(losses),
            'win_rate': win_rate,
            'avg_win': avg_win,
            'avg_loss': avg_loss,
            'payoff_ratio': payoff_ratio,
            'expectancy_per_trade': expectancy,
            'data_source': 'signal_tracking',  # 标记数据来源
        }
        log(f'📊 Brain BUY 绩效: {len(all_trades)}笔交易, 胜率{win_rate}%, 盈亏比{payoff_ratio}')
    else:
        log(f'⚠️ 暂无 Brain BUY 信号（{len(all_signals)}条全量信号已追踪）')

    # 信心度校准（使用全量信号，不限 BUY）
    confidence_calibration = {}
    for conf, pnls in sorted(conf_buckets.items()):
        if len(pnls) >= 3:  # 至少3个样本才有统计意义
            conf_win_rate = round(sum(1 for p in pnls if p > 0) / len(pnls) * 100, 1)
            conf_avg = round(sum(pnls) / len(pnls), 2)
            conf_win_3pct = round(sum(1 for p in pnls if p >= 3) / len(pnls) * 100, 1)  # ≥3%达标率
            confidence_calibration[str(conf)] = {
                'sample_count': len(pnls),
                'win_rate': conf_win_rate,
                'avg_pnl': conf_avg,
                'hit_3pct_rate': conf_win_3pct,  # 达到3%收益目标的概率
            }

    if confidence_calibration:
        log(f'🎯 信心度校准: {len(confidence_calibration)}个层级, '
            f'样本来自 {len(recent_files)} 天 × {len(all_signals)} 条信号')

    brain_stats['confidence_calibration'] = confidence_calibration
    return brain_stats


# ============================================================
# 数据源 3: backtest (已闭合持仓回测)
# ============================================================

def _load_backtest_stats():
    """从 output/backtest/*.json 提取持仓周期统计"""
    backtest_dir = os.path.join(OUTPUT_PATH, 'backtest')
    if not os.path.isdir(backtest_dir):
        return {}

    files = sorted(glob.glob(os.path.join(backtest_dir, 'backtest_*.json')))
    if not files:
        return {}

    # 取最新文件
    latest = safe_json_load(files[-1], {})
    summary = latest.get('summary', {})

    log(f'📈 backtest: {summary.get("total", 0)}个闭合周期, 胜率{summary.get("win_rate", 0)}%')
    return summary


# ============================================================
# 数据源 4: factor_backtest (因子 IC/IR)
# ============================================================

def _load_factor_feedback():
    """从 factor_backtest/reports 提取最新因子权重建议"""
    reports_dir = os.path.join(BASE_PATH, 'factor_backtest', 'reports')
    if not os.path.isdir(reports_dir):
        return {}

    config_files = sorted(glob.glob(os.path.join(reports_dir, 'factor_report_*_config.json')))
    if not config_files:
        return {}

    latest_config = safe_json_load(config_files[-1], {})

    # 从 backtest_stats.json 中读取因子级 IC 数据
    stats_file = os.path.join(TRACK_PATH, 'backtest_stats.json')
    stats = safe_json_load(stats_file, {})

    feedback = {
        'last_report': os.path.basename(config_files[-1]),
        'report_config': latest_config,
        'per_strategy_stats': stats.get('per_strategy', {}),
    }

    log(f'🧪 factor_feedback: {len(config_files)}个报告')
    return feedback


# ============================================================
# 数据源 5: KPL 概念共振回测 (V25.1)
# ============================================================

def _load_kpl_convergence_stats():
    """
    [V25.1] 运行 KPL 概念共振回测，提取校准参数
    输出: 封板率分位线 + 情绪周期交叉 + 概念密度分析
    """
    try:
        from kaipanla_client import get_client
        kpl = get_client()

        # 拉取 250 天破板率历史
        br_data = kpl.get_break_rate_history(250)
        if not br_data:
            log('⚠️ KPL 破板率历史获取失败')
            return {}

        br_history = br_data.get('info', br_data.get('Info', []))
        if not br_history or len(br_history) < 30:
            log(f'⚠️ KPL 破板率数据不足: {len(br_history) if br_history else 0}天')
            return {}

        # 解析封板率
        seal_rates = []
        daily_records = []
        for item in br_history:
            if isinstance(item, list) and len(item) >= 7:
                br = float(item[4]) if item[4] else 0
                sr = round(100 - br, 1)
                zt = int(item[0]) if item[0] else 0
                dt = int(item[1]) if item[1] else 0
                streak = int(item[5]) if item[5] else 0
                date = str(item[6]).replace('-', '')
                seal_rates.append(sr)
                daily_records.append({
                    'date': date, 'seal_rate': sr, 'zt_count': zt,
                    'dt_count': dt, 'max_streak': streak,
                })

        if not seal_rates:
            return {}

        # 核心统计
        seal_sorted = sorted(seal_rates)
        n = len(seal_sorted)
        avg_seal = round(sum(seal_rates) / n, 1)
        p25 = seal_sorted[int(n * 0.25)]
        p50 = seal_sorted[int(n * 0.50)]
        p75 = seal_sorted[int(n * 0.75)]

        # 次日延续性分析
        continuation_count = 0
        reversal_count = 0
        for i in range(len(daily_records) - 1):
            today_sr = daily_records[i]['seal_rate']
            next_sr = daily_records[i + 1]['seal_rate']
            if today_sr >= 75:
                if next_sr >= 60:
                    continuation_count += 1
                else:
                    reversal_count += 1

        total_high_days = continuation_count + reversal_count
        continuation_rate = round(continuation_count / total_high_days * 100, 1) if total_high_days > 0 else 0

        # 高/低封板日对比
        high_days = [d for d in daily_records if d['seal_rate'] >= 75]
        low_days = [d for d in daily_records if d['seal_rate'] < 50]
        avg_zt_high = round(sum(d['zt_count'] for d in high_days) / len(high_days), 0) if high_days else 0
        avg_zt_low = round(sum(d['zt_count'] for d in low_days) / len(low_days), 0) if low_days else 0

        # 概念密度分析（从 auction_judge 存档）
        concept_stats = _analyze_concept_density()

        calibration = {
            'data_days': n,
            'avg_seal_rate': avg_seal,
            'seal_rate_p25': p25,
            'seal_rate_p50': p50,
            'seal_rate_p75': p75,
            'high_seal_continuation_rate': continuation_rate,
            'high_seal_avg_zt': avg_zt_high,
            'low_seal_avg_zt': avg_zt_low,
            'concept_density_stats': concept_stats,
            'calibration_thresholds': {
                'emotion_bullish': p75,
                'emotion_neutral_low': p25,
                'emotion_avg': avg_seal,
            },
        }

        log(f'🔬 KPL概念共振: {n}天数据, 封板率均值{avg_seal}%, '
            f'75线={p75}%, 延续率={continuation_rate}%')
        return calibration

    except Exception as e:
        log(f'⚠️ KPL概念共振回测异常: {e}')
        return {}


def _analyze_concept_density():
    """从 auction_judge 存档分析概念密度 vs 合成分"""
    try:
        from kpl_concept_map import get_concept_map
        cmap = get_concept_map()
        if not cmap.loaded:
            return {}

        judge_files = sorted(glob.glob(os.path.join(TRACK_PATH, 'auction_judge_*.json')))
        if not judge_files:
            return {}

        buckets = defaultdict(list)  # concept_count_bucket → [composite_scores]
        for f in judge_files[-30:]:  # 最近30天
            aj = safe_json_load(f, {})
            for r in aj.get('results', []):
                code = r.get('code', '')
                composite = r.get('composite_score', r.get('score', 0))
                concepts = cmap.get_stock_concepts(code)
                cc = len(concepts)
                if cc >= 15:
                    buckets['15+'].append(composite)
                elif cc >= 8:
                    buckets['8-15'].append(composite)
                elif cc >= 3:
                    buckets['3-8'].append(composite)
                elif cc >= 1:
                    buckets['1-3'].append(composite)
                else:
                    buckets['0'].append(composite)

        result = {}
        for bucket, scores in buckets.items():
            if scores:
                result[bucket] = {
                    'count': len(scores),
                    'avg_composite': round(sum(scores) / len(scores), 1),
                }
        return result

    except Exception:
        return {}


# ============================================================
# 核心: 策略动态权重计算
# ============================================================

def calc_dynamic_weights(strategy_stats):
    """
    基于策略历史胜率计算动态权重

    公式: weight = base × winrate_factor × reliability_factor
      - winrate_factor = max(0.2, raw_winrate / 50%)
      - reliability_factor = min(1.5, sqrt(sample_count / 10))

    特殊规则:
      - 胜率 < 15% 的策略降到 0.2 (保留但大幅降权)
      - 样本不足 5 的策略保持 1.0 (数据不充分不调整)
    """
    weights = {}
    BASE_WEIGHT = 1.0
    BENCHMARK_WINRATE = 50.0  # 基准胜率

    for source, stats in strategy_stats.items():
        # [V29-③] unknown 策略已在 _load_signal_tracking_stats 隔离，
        # 这里再做一道兜底，防止上游漏过
        if source in ('unknown', '', None):
            weights[source] = {
                'weight': 0.0,
                'reason': '[V29-③] 未归因策略，权重置零',
                'winrate': stats.get('raw_winrate', 0),
                'sample': stats.get('total_signals', 0),
            }
            continue

        total = stats.get('total_signals', 0)
        winrate = stats.get('raw_winrate', 50)

        if total < 5:
            # 样本不足，不调整
            weights[source] = {
                'weight': BASE_WEIGHT,
                'reason': f'样本不足({total}), 保持默认',
                'winrate': winrate,
                'sample': total,
            }
            continue

        # 胜率因子
        winrate_factor = max(0.2, winrate / BENCHMARK_WINRATE)

        # 可靠性因子（样本越多越可信）
        import math
        reliability_factor = min(1.5, math.sqrt(total / 10))

        weight = round(BASE_WEIGHT * winrate_factor * reliability_factor, 2)

        # 硬底线: 胜率 < 15% 的策略直接降到 0.2
        if winrate < 15 and total >= 10:
            weight = 0.2
            reason = f'⚠️ 胜率过低({winrate}%), 硬降权'
        elif winrate >= 50:
            reason = f'✅ 优质策略({winrate}%)'
        else:
            reason = f'中等策略({winrate}%)'

        weights[source] = {
            'weight': weight,
            'reason': reason,
            'winrate': winrate,
            'sample': total,
        }

    weight_str = ", ".join(f"{k}={v['weight']}" for k, v in weights.items())
    log(f'⚖️ 策略权重: {weight_str}')
    return weights


# ============================================================
# 主流程
# ============================================================

def run_backtest_hub():
    """主入口: 聚合 + 计算 + 输出"""
    log('=' * 55)
    log(f'🎯 [BacktestHub V25.1] 回测聚合引擎(6引擎) | {datetime.date.today()}')
    log('=' * 55)

    # 1. 采集五源数据
    signal_stats = _load_signal_tracking_stats(window_days=30)
    perf_stats = _load_performance_stats()
    backtest_summary = _load_backtest_stats()
    factor_feedback = _load_factor_feedback()
    kpl_calibration = _load_kpl_convergence_stats()  # [V25.1] 第5源

    # 2. 计算动态策略权重
    strategy_weights = calc_dynamic_weights(signal_stats) if signal_stats else {}

    # 3. 组装 hub 报告
    hub = {
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'version': 'V25.1',

        # 各策略胜率详情
        'strategy_stats': signal_stats,

        # Brain BUY 盈亏分析
        'brain_performance': perf_stats,

        # 持仓周期回测汇总
        'position_backtest': backtest_summary,

        # 信心度校准
        'confidence_calibration': perf_stats.get('confidence_calibration', {}),

        # 因子反馈
        'factor_feedback': factor_feedback,

        # [V25.1] KPL 概念共振校准
        'kpl_calibration': kpl_calibration,
    }

    # 4. 保存 hub
    hub_file = os.path.join(TRACK_PATH, 'backtest_hub.json')
    safe_json_save(hub_file, hub)
    log(f'💾 backtest_hub.json 已更新')

    # 5. 保存策略权重（供 pipeline 消费）
    weights_file = os.path.join(TRACK_PATH, 'strategy_weights.json')
    weights_output = {
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'weights': {k: v['weight'] for k, v in strategy_weights.items()},
        'details': strategy_weights,
    }
    safe_json_save(weights_file, weights_output)
    log(f'⚖️ strategy_weights.json 已更新')

    # 6. 保存因子反馈（供 pipeline 因子打分消费）
    if factor_feedback:
        feedback_file = os.path.join(TRACK_PATH, 'factor_feedback.json')
        safe_json_save(feedback_file, factor_feedback)
        log(f'🧪 factor_feedback.json 已更新')

    # 7. [V25.1] 保存 KPL 校准参数（供共振雷达消费）
    if kpl_calibration:
        cal_file = os.path.join(TRACK_PATH, 'kpl_calibration.json')
        safe_json_save(cal_file, {
            'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            **kpl_calibration,
        })
        log(f'🔬 kpl_calibration.json 已更新')

    # 8. 控制台摘要
    _print_summary(hub, strategy_weights)

    return hub


def _print_summary(hub, weights):
    """控制台输出摘要"""
    log('\n' + '=' * 55)
    log('📊 回测聚合报告摘要 (6引擎)')
    log('=' * 55)

    # 策略排名
    if weights:
        log('\n  【策略权重排名】')
        sorted_w = sorted(weights.items(), key=lambda x: x[1]['weight'], reverse=True)
        for src, w in sorted_w:
            log(f"    {w['reason']}: {src} → weight={w['weight']} "
                f"(胜率{w['winrate']}%, 样本{w['sample']})")

    # Brain 绩效
    perf = hub.get('brain_performance', {})
    if perf:
        log(f"\n  【Brain BUY 绩效】")
        log(f"    胜率: {perf.get('win_rate', 0)}% ({perf.get('win_count', 0)}/{perf.get('total_trades', 0)})")
        log(f"    盈亏比: {perf.get('payoff_ratio', 0)} | 期望: {perf.get('expectancy_per_trade', 0):+.3f}%/笔")

    # 信心度校准
    cal = hub.get('confidence_calibration', {})
    if cal:
        log(f"\n  【信心度校准】")
        for conf, data in sorted(cal.items()):
            log(f"    conf={conf}: 胜率{data['win_rate']}%, 平均{data['avg_pnl']:+.2f}%, 样本{data['sample_count']}")

    # [V25.1] KPL 概念共振
    kpl = hub.get('kpl_calibration', {})
    if kpl:
        log(f"\n  【KPL概念共振校准】")
        log(f"    数据: {kpl.get('data_days', 0)}天 | 封板率均值: {kpl.get('avg_seal_rate', 0)}%")
        log(f"    分位线: P25={kpl.get('seal_rate_p25', 0)}% | P50={kpl.get('seal_rate_p50', 0)}% | P75={kpl.get('seal_rate_p75', 0)}%")
        log(f"    高封板日延续率: {kpl.get('high_seal_continuation_rate', 0)}%")
        cd = kpl.get('concept_density_stats', {})
        if cd:
            for bucket, stats in sorted(cd.items()):
                log(f"    概念{bucket}: {stats.get('count', 0)}只 平均合成分={stats.get('avg_composite', 0)}")

    log('=' * 55)


# ============================================================
# Brain Prompt 注入接口（供 yoga_brain_v3 调用）
# ============================================================

def get_strategy_performance_context():
    """供 Brain prompt 注入：各策略胜率上下文"""
    hub = safe_json_load(os.path.join(TRACK_PATH, 'backtest_hub.json'), {})
    stats = hub.get('strategy_stats', {})
    if not stats:
        return ''

    lines = ['【策略模块历史胜率（V20.2 自动校准）】']
    for src, data in sorted(stats.items(), key=lambda x: x[1].get('raw_winrate', 0), reverse=True):
        winrate = data.get('raw_winrate', 0)
        total = data.get('total_signals', 0)
        emoji = '✅' if winrate >= 50 else ('⚠️' if winrate >= 25 else '❌')
        lines.append(f"  {emoji} {src}: 原始胜率{winrate}% (样本{total})")

    # 明确警告低效策略
    low_perf = [s for s, d in stats.items() if d.get('raw_winrate', 0) < 15 and d.get('total_signals', 0) >= 10]
    if low_perf:
        lines.append(f"  ⚠️ 来自 {', '.join(low_perf)} 的候选股信噪比极低，需要更多佐证才能给BUY")

    return '\n'.join(lines)


def get_confidence_calibration_context():
    """供 Brain prompt 注入：信心度校准"""
    hub = safe_json_load(os.path.join(TRACK_PATH, 'backtest_hub.json'), {})
    cal = hub.get('confidence_calibration', {})
    if not cal:
        return ''

    lines = ['【信心度校准反馈（V25.1 数据驱动）】']
    for conf, data in sorted(cal.items()):
        lines.append(f"  conf={conf}: 历史胜率{data['win_rate']}%, 平均T+1={data['avg_pnl']:+.2f}% (样本{data['sample_count']})")

    # 找出最佳信心度区间
    best_conf = max(cal.items(), key=lambda x: x[1].get('avg_pnl', -999))
    lines.append(f"  → 信心度={best_conf[0]}的信号历史表现最佳，建议对高信心度信号倾斜仓位")

    return '\n'.join(lines)


def get_kpl_calibration_context():
    """
    [V25.1] 供 Brain prompt 注入：KPL 概念共振校准
    告诉 Brain 当前市场封板率处于什么位置，以及概念密度的选股价值
    """
    cal_file = os.path.join(TRACK_PATH, 'kpl_calibration.json')
    cal = safe_json_load(cal_file, {})
    if not cal or not cal.get('data_days'):
        return ''

    lines = [f'【KPL概念共振校准（V25.1 {cal.get("data_days", 0)}天回测）】']
    lines.append(f'  封板率: 均值{cal.get("avg_seal_rate", 0)}% | '
                 f'P25={cal.get("seal_rate_p25", 0)}% | P75={cal.get("seal_rate_p75", 0)}%')
    lines.append(f'  高封板日(≥75%)次日延续率: {cal.get("high_seal_continuation_rate", 0)}%')
    lines.append(f'  高封板日平均涨停: {cal.get("high_seal_avg_zt", 0)}只 vs 低封板日: {cal.get("low_seal_avg_zt", 0)}只')

    # 概念密度提示
    cd = cal.get('concept_density_stats', {})
    if cd:
        best_bucket = max(cd.items(), key=lambda x: x[1].get('avg_composite', 0))
        lines.append(f'  概念密度最优区间: {best_bucket[0]}个概念(平均合成分{best_bucket[1].get("avg_composite", 0)})')
        lines.append(f'  → 概念数在{best_bucket[0]}区间的股票历史合成分最高，概念过多反而稀释')

    return '\n'.join(lines)


# ============================================================
# Pipeline 权重消费接口（供 stock_pipeline 调用）
# ============================================================

def get_strategy_weight(strategy_name, default=1.0):
    """获取单个策略的动态权重"""
    weights_file = os.path.join(TRACK_PATH, 'strategy_weights.json')
    data = safe_json_load(weights_file, {})
    weights = data.get('weights', {})
    return weights.get(strategy_name, default)


def get_all_weights():
    """获取全部策略权重 dict"""
    weights_file = os.path.join(TRACK_PATH, 'strategy_weights.json')
    data = safe_json_load(weights_file, {})
    return data.get('weights', {})


# ============================================================
# 入口
# ============================================================

if __name__ == '__main__':
    result = run_backtest_hub()
    if result:
        log(f"\n✅ BacktestHub 完成")
    else:
        log(f"\n⚠️ BacktestHub 数据不足")
