#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 jaeger_signal_tracker.py — 信号生命周期追踪 V1.0
============================================================
YOGA P5.1: 借鉴 AlphaEar Signal Tracker

核心逻辑:
  1. 读取前 N 日的 Brain 决策记录 (pick_*.json / signals_*.json)
  2. 对每个信号，查询该股票后续实际表现
  3. 自动标记: STRENGTHENED / WEAKENED / FALSIFIED
  4. 生成信号校准报告 → 推送 + 存档
  5. 积累数据后可校准 Brain 的 confidence calibration

运行时机: 盘后 19:30（叙事推演之后）
============================================================
"""
import os
import sys
import json
import glob
import datetime
import time

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
sys.path.insert(0, BASE_PATH)

MODULE = 'SignalTracker'

try:
    from jaeger_core import log, safe_json_load, safe_json_save, push_wechat
except ImportError:
    def log(msg, module='SignalTracker', **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                return json.load(fh)
        except Exception:
            return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
    def push_wechat(t, c, **kw):
        log(f"PUSH: {t}")

# BUG-2 FIX: 使用 jaeger_core 统一的 Tushare 连接管理（已配置中继URL）
# V32.3: keep import side-effect free. Brain/tests import this module for helper
# functions; external data clients must initialize only when a tracked signal
# actually needs market data.
try:
    from jaeger_core import get_tushare_pro, safe_tushare_call as _safe_ts_call
except ImportError:
    get_tushare_pro = None
    _safe_ts_call = None

pro = None
HAS_TS = False


def _ensure_tushare():
    global pro, HAS_TS
    if pro is not None:
        return pro
    if get_tushare_pro is not None:
        try:
            pro = get_tushare_pro()
            HAS_TS = pro is not None
            return pro
        except Exception as e:
            HAS_TS = False
            log(f"⚠️ Tushare 延迟初始化失败: {e}", module=MODULE)
            return None
    try:
        import tushare as ts
        from jaeger_core import get_config, prepare_tushare_runtime
        TUSHARE_TOKEN = get_config('tushare_token', '')
        prepare_tushare_runtime(TUSHARE_TOKEN)
        pro = ts.pro_api(token=TUSHARE_TOKEN)
        HAS_TS = True
        log("✅ Tushare 延迟初始化成功", module=MODULE)
        return pro
    except Exception as e:
        HAS_TS = False
        log(f"⚠️ Tushare 延迟初始化失败: {e}", module=MODULE)
        return None

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False

# V22.2: eastmoney DNS 缓存 + socket 超时优化
import socket
socket.setdefaulttimeout(15)  # 全局 socket 超时 15s (防 DNS 解析卡死)

_EASTMONEY_DNS_OK = None  # None=未检测, True=可用, False=不可用
_EASTMONEY_DNS_LAST_CHECK = 0

def _check_eastmoney_dns():
    """预检测 eastmoney DNS 是否可用 (缓存5分钟)"""
    global _EASTMONEY_DNS_OK, _EASTMONEY_DNS_LAST_CHECK
    import time as _t
    now = _t.time()
    # 5分钟缓存
    if _EASTMONEY_DNS_OK is not None and (now - _EASTMONEY_DNS_LAST_CHECK) < 300:
        return _EASTMONEY_DNS_OK
    try:
        socket.getaddrinfo('push2his.eastmoney.com', 443, socket.AF_INET, socket.SOCK_STREAM)
        _EASTMONEY_DNS_OK = True
    except (socket.gaierror, socket.timeout, OSError):
        _EASTMONEY_DNS_OK = False
        log(f"  ⚠️ eastmoney DNS 不可达, 跳过 akshare fallback (5分钟后重试)", module=MODULE)
    _EASTMONEY_DNS_LAST_CHECK = now
    return _EASTMONEY_DNS_OK


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _trade_days_ago(n=1):
    """获取 n 个交易日前的日期"""
    ts_pro = _ensure_tushare()
    if ts_pro:
        try:
            today = _today()
            start = (datetime.datetime.now() - datetime.timedelta(days=n*3+10)).strftime('%Y%m%d')
            df = ts_pro.trade_cal(exchange='SSE', start_date=start, end_date=today,
                                  fields='cal_date,is_open')
            if df is not None and not df.empty:
                open_days = df[df['is_open'] == 1].sort_values('cal_date', ascending=False)
                if len(open_days) > n:
                    return open_days.iloc[n]['cal_date']
        except Exception:
            pass
    # fallback
    d = datetime.datetime.now() - datetime.timedelta(days=n)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime('%Y%m%d')


def get_stock_price(ts_code, date_str):
    """获取某只股票在某日的收盘价 (V14.2: Tushare优先)"""
    # V14.2: Tushare官方直连优先
    ts_pro = _ensure_tushare()
    if ts_pro:
        try:
            df = ts_pro.daily(ts_code=ts_code, start_date=date_str, end_date=_today(),
                              fields='trade_date,close,high,low,pct_chg')
            if df is not None and not df.empty:
                result = {}
                for _, row in df.iterrows():
                    result[row['trade_date']] = {
                        'close': float(row['close']),
                        'high': float(row['high']),
                        'low': float(row['low']),
                        'pct_chg': float(row['pct_chg']),
                    }
                return result
        except Exception as e:
            log(f"  ⚠️ tushare 获取 {ts_code} 失败: {e}", module=MODULE)
    # V14.2: akshare 作为备用 (V22.2: DNS预检测)
    if HAS_AK and _check_eastmoney_dns():
        _code6 = ts_code.split('.')[0]
        last_err = None
        for ak_attempt in range(3):
            try:
                df = ak.stock_zh_a_hist(symbol=_code6, period='daily',
                                         start_date=date_str, end_date=_today(),
                                         adjust='qfq')
                if df is not None and not df.empty:
                    result = {}
                    for _, row in df.iterrows():
                        d = str(row['日期']).replace('-', '')
                        result[d] = {
                            'close': float(row['收盘']),
                            'high': float(row['最高']),
                            'low': float(row['最低']),
                            'pct_chg': float(row['涨跌幅']),
                        }
                    return result
                break
            except Exception as e:
                last_err = e
                if ak_attempt < 2:
                    time.sleep(1.5 * (ak_attempt + 1))
        if last_err is not None:
            log(f"  ⚠️ akshare fallback {ts_code}: {last_err}", module=MODULE)
    return {}


def load_historical_signals(lookback_days=5):
    """加载最近 N 天的全量候选股与 Brain 信号"""
    signals = []

    for i in range(1, lookback_days + 1):
        date_str = _trade_days_ago(i)
        day_signals = {}  # {ts_code: signal_dict}

        # 1. 优先读取全量底层候选池 (pipeline_report) 做到“全量测试”
        pipeline_file = os.path.join(TRACK_PATH, f'pipeline_report_{date_str}.json')
        if os.path.exists(pipeline_file):
            data = safe_json_load(pipeline_file, {})
            cands = data.get('candidates', [])
            if isinstance(cands, dict):
                cands = list(cands.values())
            cands += data.get('top_picks', [])
            
            for cand in cands:
                code = cand.get('code', cand.get('ts_code', ''))
                if not code:
                    continue
                ts_code = code if '.' in code else (code + '.SH' if str(code).startswith('6') else code + '.SZ')
                
                if ts_code not in day_signals:
                    day_signals[ts_code] = {
                        'signal_id': f"YOGA_BASE_{date_str}_{ts_code.split('.')[0]}",
                        'date': date_str,
                        'ts_code': ts_code,
                        'name': cand.get('name', ''),
                        'action': 'UNKNOWN',
                        'confidence': 0,
                        'bear_score': 0,
                        'strategy_source': cand.get('source', cand.get('src', 'unknown')),
                        '_source_file': 'pipeline_report',
                        '_signal_date': date_str,
                    }

        # 2. 读取 signals_*.json (P4.3 新格式) 并覆盖/追加 AI 决策
        sig_file = os.path.join(TRACK_PATH, f'signals_{date_str}.json')
        if os.path.exists(sig_file):
            data = safe_json_load(sig_file, {})
            for sig in data.get('signals', []):
                ts_code = sig.get('ts_code', '')
                if not ts_code: continue
                if ts_code in day_signals:
                    day_signals[ts_code]['action'] = sig.get('action', 'UNKNOWN')
                    day_signals[ts_code]['confidence'] = int(sig.get('confidence', 0) or 0)
                    day_signals[ts_code]['bear_score'] = int(sig.get('bear_score', 0) or 0)
                else:
                    sig['_source_file'] = 'signals'
                    sig['_signal_date'] = date_str
                    sig['strategy_source'] = 'manual'
                    day_signals[ts_code] = sig

        # 3. 读取 pick_*.json (旧格式)
        pick_file = os.path.join(TRACK_PATH, f'pick_{date_str}.json')
        if os.path.exists(pick_file):
            data = safe_json_load(pick_file, {})
            decision = data.get('decision', {}) or {}
            for i_p, pick in enumerate(decision.get('picks', []), 1):
                ts_code = pick.get('ts_code', '')
                if not ts_code: continue
                if ts_code in day_signals:
                    day_signals[ts_code]['action'] = pick.get('action', 'UNKNOWN')
                    day_signals[ts_code]['confidence'] = int(pick.get('confidence', 0) or 0)
                    day_signals[ts_code]['bear_score'] = int(pick.get('bear_score', 0) or 0)
                else:
                    day_signals[ts_code] = {
                        'signal_id': f"YOGA_{date_str}_{i_p:02d}_{ts_code.split('.')[0]}",
                        'date': date_str,
                        'ts_code': ts_code,
                        'name': pick.get('name', ''),
                        'action': pick.get('action', 'UNKNOWN'),
                        'confidence': int(pick.get('confidence', 0) or 0),
                        'bear_score': int(pick.get('bear_score', 0) or 0),
                        'strategy_source': 'manual',
                        '_source_file': 'pick',
                        '_signal_date': date_str,
                    }

        # 4. 读取 brain_evening_*.json
        eve_file = os.path.join(TRACK_PATH, f'brain_evening_{date_str}.json')
        if os.path.exists(eve_file):
            data = safe_json_load(eve_file, {})
            decision = data.get('decision', {}) or {}
            for i_p, pick in enumerate(decision.get('picks', []), 1):
                ts_code = pick.get('ts_code', '')
                if not ts_code: continue
                if ts_code in day_signals:
                    day_signals[ts_code]['action'] = pick.get('action', 'UNKNOWN')
                    day_signals[ts_code]['confidence'] = int(pick.get('confidence', 0) or 0)
                    day_signals[ts_code]['bear_score'] = int(pick.get('bear_score', 0) or 0)
                else:
                    day_signals[ts_code] = {
                        'signal_id': f"YOGA_EVE_{date_str}_{i_p:02d}_{ts_code.split('.')[0]}",
                        'date': date_str,
                        'ts_code': ts_code,
                        'name': pick.get('name', ''),
                        'action': pick.get('action', 'UNKNOWN'),
                        'confidence': int(pick.get('confidence', 0) or 0),
                        'bear_score': int(pick.get('bear_score', 0) or 0),
                        'strategy_source': 'manual',
                        '_source_file': 'brain_evening',
                        '_signal_date': date_str,
                    }

        signals.extend(list(day_signals.values()))

    log(f"📡 加载了 {len(signals)} 条历史信号 (全量测试, 最近{lookback_days}个交易日)", module=MODULE)
    return signals

def evaluate_signal(signal):
    """评估单个信号的后续表现"""
    ts_code = signal.get('ts_code', '')
    signal_date = signal.get('_signal_date', signal.get('date', ''))
    action = signal.get('action', '')

    if not ts_code or not signal_date:
        return signal

    # 获取信号日之后的价格数据
    prices = get_stock_price(ts_code, signal_date)
    if not prices:
        signal['tracking_status'] = 'NO_DATA'
        signal['tracking_note'] = '无法获取后续价格数据'
        return signal

    # 信号日价格
    signal_price = prices.get(signal_date, {})
    signal_close = signal_price.get('close', 0)
    if signal_close == 0:
        # 尝试用 entry_price
        import re
        nums = re.findall(r'[\d.]+', str(signal.get('entry_price', '')))
        signal_close = float(nums[0]) if nums else 0

    if signal_close == 0:
        signal['tracking_status'] = 'NO_BASELINE'
        signal['tracking_note'] = '无基准价格'
        return signal

    # 后续表现（信号日之后的所有交易日）
    sorted_dates = sorted(prices.keys())
    future_dates = [d for d in sorted_dates if d > signal_date]

    if not future_dates:
        signal['tracking_status'] = 'TOO_RECENT'
        signal['tracking_note'] = '信号太新，尚无后续数据'
        return signal

    # 计算关键指标
    latest_date = future_dates[-1]
    latest_close = prices[latest_date]['close']
    total_return = (latest_close - signal_close) / signal_close * 100

    max_gain = max((prices[d]['high'] - signal_close) / signal_close * 100 for d in future_dates)
    max_drawdown = min((prices[d]['low'] - signal_close) / signal_close * 100 for d in future_dates)

    # [V23-MAE] 针对 T+1/T+2 胜率标准的判定（含MAE死亡穿透）
    t1_t2_dates = future_dates[:2]
    max_gain_t1_t2 = max((prices[d]['high'] - signal_close) / signal_close * 100 for d in t1_t2_dates) if t1_t2_dates else 0
    # [V23] MAE: T+1~T+2期间的最大回撤（最低点）
    mae_t1_t2 = min((prices[d]['low'] - signal_close) / signal_close * 100 for d in t1_t2_dates) if t1_t2_dates else 0
    mae_killed = (mae_t1_t2 <= -2.0)  # 先触及-2%止损线
    # [V23] 新胜率标准: 最高涨幅>=3% 且 未被MAE止损击杀 且 扣除0.3%摩擦后仍达标
    net_gain = max_gain_t1_t2 - 0.3  # 扣除摩擦成本
    t1_t2_win = (net_gain >= 3.0) and (not mae_killed)

    signal['tracking'] = {
        'signal_close': round(signal_close, 2),
        'latest_close': round(latest_close, 2),
        'latest_date': latest_date,
        'days_tracked': len(future_dates),
        'total_return_pct': round(total_return, 2),
        'max_gain_pct': round(max_gain, 2),
        'max_drawdown_pct': round(max_drawdown, 2),
        'max_gain_t1_t2_pct': round(max_gain_t1_t2, 2),
        'mae_t1_t2_pct': round(mae_t1_t2, 2),       # [V23] MAE
        'mae_killed': mae_killed,                      # [V23] 是否被止损击杀
        'net_gain_t1_t2_pct': round(net_gain, 2),     # [V23] 扣摩擦后净收益
        't1_t2_win': t1_t2_win
    }

    # 判定信号状态
    if action == 'BUY':
        if total_return >= 3:
            signal['tracking_status'] = 'STRENGTHENED'
            signal['tracking_note'] = f'✅ 买入信号验证: +{total_return:.1f}%'
        elif total_return <= -3:
            signal['tracking_status'] = 'FALSIFIED'
            signal['tracking_note'] = f'❌ 买入信号证伪: {total_return:.1f}%'
        elif max_drawdown <= -5:
            signal['tracking_status'] = 'WEAKENED'
            signal['tracking_note'] = f'⚠️ 买入后大幅回撤: 最大回撤{max_drawdown:.1f}%'
        elif total_return > 0:
            signal['tracking_status'] = 'ON_TRACK'
            signal['tracking_note'] = f'📈 买入信号跟踪中: +{total_return:.1f}%'
        else:
            signal['tracking_status'] = 'WEAKENED'
            signal['tracking_note'] = f'📉 买入后下跌: {total_return:.1f}%'

    elif action == 'WATCH':
        if total_return >= 5:
            signal['tracking_status'] = 'MISSED_OPPORTUNITY'
            signal['tracking_note'] = f'😤 WATCH但大涨: +{total_return:.1f}% (应该BUY)'
        elif total_return <= -5:
            signal['tracking_status'] = 'CORRECT_CAUTION'
            signal['tracking_note'] = f'✅ 谨慎正确: 未买避免{total_return:.1f}%亏损'
        else:
            signal['tracking_status'] = 'NEUTRAL'
            signal['tracking_note'] = f'⬜ WATCH标的平稳: {total_return:+.1f}%'

    elif action == 'REJECT':
        if total_return >= 5:
            signal['tracking_status'] = 'WRONG_REJECT'
            signal['tracking_note'] = f'😤 REJECT后大涨: +{total_return:.1f}% (错过机会)'
        elif total_return <= -3:
            signal['tracking_status'] = 'CORRECT_REJECT'
            signal['tracking_note'] = f'✅ 拒绝正确: 避免{total_return:.1f}%亏损'
        else:
            signal['tracking_status'] = 'NEUTRAL_REJECT'
            signal['tracking_note'] = f'⬜ REJECT标的: {total_return:+.1f}%'

    else:
        if t1_t2_win:
            signal['tracking_status'] = 'RAW_WIN'
            signal['tracking_note'] = f'✅ 底层信号达标: 最高+{max_gain_t1_t2:.1f}%'
        else:
            signal['tracking_status'] = 'RAW_LOSS'
            signal['tracking_note'] = f'❌ 底层信号未达标: 最高{max_gain_t1_t2:.1f}%'

    return signal


def calculate_calibration(evaluated_signals):
    """计算 Brain 校准报告"""
    stats = {
        'total': len(evaluated_signals),
        'buy_signals': 0,
        'buy_correct': 0,    # BUY且涨
        'buy_wrong': 0,      # BUY且跌
        'watch_missed': 0,   # WATCH但大涨
        'watch_correct': 0,  # WATCH且没涨
        'reject_correct': 0, # REJECT且跌
        'reject_wrong': 0,   # REJECT但大涨
        'avg_confidence_correct': [],
        'avg_confidence_wrong': [],
        'strategy_stats': {}, # 分策略胜率统计
    }

    for sig in evaluated_signals:
        action = sig.get('action', '')
        status = sig.get('tracking_status', '')
        conf = sig.get('confidence', 0)
        source = sig.get('strategy_source', 'unknown')
        tracking = sig.get('tracking', {})
        t1_t2_win = tracking.get('t1_t2_win', False)
        
        # 分策略胜率统计更新
        if source not in stats['strategy_stats']:
            stats['strategy_stats'][source] = {
                'total_recs': 0,
                'raw_wins': 0,
                'brain_buys': 0,
                'brain_buy_wins': 0
            }
        
        if tracking.get('days_tracked', 0) > 0:
            st = stats['strategy_stats'][source]
            st['total_recs'] += 1
            if t1_t2_win:
                st['raw_wins'] += 1
            if action == 'BUY':
                st['brain_buys'] += 1
                if t1_t2_win:
                    st['brain_buy_wins'] += 1

        if action == 'BUY':
            stats['buy_signals'] += 1
            if status in ('STRENGTHENED', 'ON_TRACK'):
                stats['buy_correct'] += 1
                stats['avg_confidence_correct'].append(conf)
            elif status in ('FALSIFIED', 'WEAKENED'):
                stats['buy_wrong'] += 1
                stats['avg_confidence_wrong'].append(conf)

        elif action == 'WATCH':
            if status == 'MISSED_OPPORTUNITY':
                stats['watch_missed'] += 1
            else:
                stats['watch_correct'] += 1

        elif action == 'REJECT':
            if status == 'WRONG_REJECT':
                stats['reject_wrong'] += 1
            elif status == 'CORRECT_REJECT':
                stats['reject_correct'] += 1

    # 计算准确率
    buy_total = stats['buy_correct'] + stats['buy_wrong']
    stats['buy_accuracy'] = round(stats['buy_correct'] / buy_total * 100, 1) if buy_total > 0 else 0

    # 置信度校准
    correct_confs = stats['avg_confidence_correct']
    wrong_confs = stats['avg_confidence_wrong']
    stats['avg_confidence_when_correct'] = round(sum(correct_confs) / len(correct_confs), 1) if correct_confs else 0
    stats['avg_confidence_when_wrong'] = round(sum(wrong_confs) / len(wrong_confs), 1) if wrong_confs else 0
    del stats['avg_confidence_correct']
    del stats['avg_confidence_wrong']

    return stats


def run_signal_tracker(lookback_days=5, test_mode=False):
    """主流程: 信号追踪 + 校准报告"""
    log("=" * 55, module=MODULE)
    log(f"📡 [SignalTracker V1.0] 信号生命周期追踪 | {_today()}", module=MODULE)
    log("=" * 55, module=MODULE)

    # 1. 加载历史信号
    signals = load_historical_signals(lookback_days)
    if not signals:
        log("ℹ️ 无历史信号可追踪", module=MODULE)
        return {'status': 'no_signals'}

    # 2. 逐个评估
    log(f"\n🔍 评估 {len(signals)} 条信号...", module=MODULE)
    evaluated = []
    for sig in signals:
        log(f"  📊 {sig.get('name', '?')} ({sig.get('ts_code', '?')}) | "
            f"{sig.get('action', '?')} | 日期:{sig.get('_signal_date', '?')}", module=MODULE)
        result = evaluate_signal(sig)
        evaluated.append(result)
        time.sleep(0.5)  # 避免 API 频率限制

    # 3. 生成校准报告
    calibration = calculate_calibration(evaluated)

    # 4. 格式化推送
    push_lines = ['📡 **信号追踪报告 V1.0**', '']

    # 按状态分组
    status_groups = {}
    for sig in evaluated:
        status = sig.get('tracking_status', 'UNKNOWN')
        if status not in status_groups:
            status_groups[status] = []
        status_groups[status].append(sig)

    # 优先展示关键信号
    priority_order = ['FALSIFIED', 'WRONG_REJECT', 'MISSED_OPPORTUNITY',
                      'STRENGTHENED', 'CORRECT_REJECT', 'CORRECT_CAUTION',
                      'ON_TRACK', 'WEAKENED', 'NEUTRAL', 'NEUTRAL_REJECT',
                      'TOO_RECENT', 'NO_DATA']

    for status in priority_order:
        if status not in status_groups:
            continue
        sigs = status_groups[status]
        for sig in sigs:
            note = sig.get('tracking_note', '')
            tracking = sig.get('tracking', {})
            days = tracking.get('days_tracked', 0)
            push_lines.append(f"{note}")
            push_lines.append(f"  {sig.get('name','?')} | conf:{sig.get('confidence',0)} "
                              f"| bear:{sig.get('bear_score',0)} | {days}日追踪")
            push_lines.append('')

    # 校准统计
    push_lines.append('─' * 30)
    push_lines.append('📊 **Brain 校准统计**')
    if calibration['buy_signals'] > 0:
        push_lines.append(f"  BUY准确率: {calibration['buy_accuracy']}% "
                          f"({calibration['buy_correct']}/{calibration['buy_correct']+calibration['buy_wrong']})")
    push_lines.append(f"  WATCH错过机会: {calibration['watch_missed']}次")
    push_lines.append(f"  REJECT正确: {calibration['reject_correct']}次")
    if calibration['avg_confidence_when_correct'] > 0:
        push_lines.append(f"  正确决策平均confidence: {calibration['avg_confidence_when_correct']}")
    if calibration['avg_confidence_when_wrong'] > 0:
        push_lines.append(f"  错误决策平均confidence: {calibration['avg_confidence_when_wrong']}")

    # 各策略胜率
    push_lines.append('─' * 30)
    push_lines.append('📊 **各策略模块胜率 (T+1/T+2最高涨幅>=3%)**')
    strat_stats = calibration.get('strategy_stats', {})
    if strat_stats:
        for src, st in sorted(strat_stats.items(), key=lambda x: x[1]['total_recs'], reverse=True):
            if st['total_recs'] > 0:
                raw_rate = round(st['raw_wins'] / st['total_recs'] * 100, 1)
                buy_rate = round(st['brain_buy_wins'] / st['brain_buys'] * 100, 1) if st['brain_buys'] > 0 else 0.0
                push_lines.append(f"  🔹 {src}:")
                push_lines.append(f"     原始胜率: {raw_rate}% ({st['raw_wins']}/{st['total_recs']})")
                if st['brain_buys'] > 0:
                    push_lines.append(f"     AI买入胜率: {buy_rate}% ({st['brain_buy_wins']}/{st['brain_buys']})")
    else:
        push_lines.append("  (暂无策略来源数据)")

    push_text = '\n'.join(push_lines)

    # 5. 保存
    output = {
        'date': _today(),
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'version': 'P5.1',
        'lookback_days': lookback_days,
        'total_signals': len(evaluated),
        'calibration': calibration,
        'signals': evaluated,
    }

    out_file = os.path.join(TRACK_PATH, f'signal_tracking_{_today()}.json')
    safe_json_save(out_file, output)
    log(f"\n💾 追踪报告已保存: {out_file}", module=MODULE)

    # 6. 推送
    if not test_mode:
        # [V23.1精简] 信号追踪降为仅日志，汇入晚间战报
        log(f"📡 信号追踪 | {_today()}\n{push_text}", module=MODULE)
        log("📱 推送完成", module=MODULE)
    else:
        log(f"\n[测试] 推送内容:\n{push_text}", module=MODULE)

    return output


# ── 供 Brain prompt 注入（信号校准反馈）──────────────────
def get_signal_feedback() -> str:
    """供 yoga_brain_v3.py 调用，注入 prompt — 告诉 Brain 过去信号的对错"""
    today = _today()
    # 找最近的追踪报告
    for i in range(3):
        d = (datetime.datetime.now() - datetime.timedelta(days=i)).strftime('%Y%m%d')
        f = os.path.join(TRACK_PATH, f'signal_tracking_{d}.json')
        if os.path.exists(f):
            data = safe_json_load(f, {})
            cal = data.get('calibration', {})
            lines = ['【信号追踪反馈（P5.1 自动校准）】']
            if cal.get('buy_signals', 0) > 0:
                lines.append(f"  近期BUY准确率: {cal.get('buy_accuracy',0)}%")
            if cal.get('avg_confidence_when_wrong', 0) > 0:
                lines.append(f"  ⚠️ 错误决策平均confidence={cal['avg_confidence_when_wrong']}，"
                             f"注意高confidence不等于正确")
            if cal.get('watch_missed', 0) > 0:
                lines.append(f"  📈 近期有{cal['watch_missed']}次WATCH标的大涨(错过机会)，"
                             f"可适当放宽WATCH->BUY的门槛")
            # 挑出被证伪的信号作为教训
            for sig in data.get('signals', []):
                if sig.get('tracking_status') == 'FALSIFIED':
                    lines.append(f"  ❌ 教训: {sig.get('name','?')}(BUY后亏损{sig.get('tracking',{}).get('total_return_pct',0):.1f}%)")
            return '\n'.join(lines)
    return ''


# [V13.5-FIX] 兼容 Watchdog 调用名（适配参数差异）
def track_signals(top10_or_lookback=5, **kwargs):
    """Watchdog接口: track_signals(top10) 传列表时忽略, 直接运行默认追踪"""
    if isinstance(top10_or_lookback, list):
        return run_signal_tracker(lookback_days=5, **kwargs)
    else:
        return run_signal_tracker(lookback_days=top10_or_lookback, **kwargs)


if __name__ == '__main__':
    test_mode = '--test' in sys.argv
    lookback = 5
    if '--days' in sys.argv:
        idx = sys.argv.index('--days')
        if idx + 1 < len(sys.argv):
            lookback = int(sys.argv[idx + 1])

    try:
        result = run_signal_tracker(lookback_days=lookback, test_mode=test_mode)
        if result.get('status') == 'no_signals':
            print("\nℹ️ 无历史信号")
        else:
            cal = result.get('calibration', {})
            print(f"\n✅ 追踪完成: {result.get('total_signals',0)}条信号")
            if cal.get('buy_signals', 0) > 0:
                print(f"   BUY准确率: {cal.get('buy_accuracy',0)}%")
    except Exception as e:
        log(f"❌ 信号追踪异常: {e}", module=MODULE)
        import traceback; traceback.print_exc()


# ══════════════════════════════════════════════════════
# V16.0: Hunter Signal Tracking
# ══════════════════════════════════════════════════════

def track_hunter_signals(date_str=None):
    """
    [V16.0] 追踪盘中猎手信号的后续表现
    读取 track/intraday_hunter/signals_*.json → 获取次日价格 → 评估胜率
    """
    import glob
    from datetime import datetime, timedelta
    
    today = date_str or datetime.now().strftime("%Y%m%d")
    hunter_dir = os.path.join(os.path.dirname(__file__), "track", "intraday_hunter")
    review_dir = hunter_dir  # review also stored here
    
    # Find signal files from past 5 trading days
    signal_files = sorted(glob.glob(os.path.join(hunter_dir, "signals_*.json")))
    if not signal_files:
        return {"status": "no_hunter_signals"}
    
    # Only process files older than 1 day (need next-day price)
    results = []
    for sf in signal_files[-10:]:
        try:
            basename = os.path.basename(sf)
            sig_date = basename.replace("signals_", "").replace(".json", "")
            
            # Skip today's signals (no next-day data yet)
            if sig_date >= today:
                continue
            
            data = safe_json_load(sf, {})
            signals = data.get("signals", [])
            if not signals:
                continue
            
            for sig in signals:
                ts_code = sig.get("ts_code", "")
                trigger_price = sig.get("trigger_price", 0)
                
                if not ts_code or trigger_price <= 0:
                    continue
                
                # Get next-day price
                prices = get_stock_price(ts_code, sig_date)
                if not prices:
                    sig["hunter_tracking"] = "NO_DATA"
                    continue
                
                sorted_dates = sorted(prices.keys())
                future = [d for d in sorted_dates if d > sig_date]
                
                if not future:
                    sig["hunter_tracking"] = "TOO_RECENT"
                    continue
                
                # Calculate 1-day and 3-day return from trigger_price
                d1_close = prices[future[0]].get("close", 0) if len(future) >= 1 else 0
                d3_close = prices[future[min(2, len(future)-1)]].get("close", 0) if len(future) >= 3 else d1_close
                
                if d1_close > 0:
                    d1_return = (d1_close - trigger_price) / trigger_price * 100
                else:
                    d1_return = 0
                
                if d3_close > 0:
                    d3_return = (d3_close - trigger_price) / trigger_price * 100
                else:
                    d3_return = d1_return
                
                sig["hunter_tracking"] = {
                    "trigger_price": trigger_price,
                    "d1_close": round(d1_close, 2),
                    "d1_return_pct": round(d1_return, 2),
                    "d3_close": round(d3_close, 2),
                    "d3_return_pct": round(d3_return, 2),
                    "signal_date": sig_date,
                    "joined_top10": sig.get("joined_top10", False),
                }
                
                # Classification
                if d1_return >= 2:
                    sig["hunter_verdict"] = "WIN"
                elif d1_return <= -2:
                    sig["hunter_verdict"] = "LOSS"
                else:
                    sig["hunter_verdict"] = "FLAT"
                
                results.append(sig)
        except Exception as e:
            log(f"[V16.0] hunter tracking error for {sf}: {e}")
    
    # Calculate aggregate stats
    if results:
        wins = sum(1 for r in results if r.get("hunter_verdict") == "WIN")
        losses = sum(1 for r in results if r.get("hunter_verdict") == "LOSS")
        flats = sum(1 for r in results if r.get("hunter_verdict") == "FLAT")
        total = len(results)
        win_rate = round(wins / max(total, 1) * 100, 1)
        avg_d1 = round(sum(r.get("hunter_tracking", {}).get("d1_return_pct", 0) for r in results) / max(total, 1), 2)
        
        summary = {
            "date": today,
            "total_signals": total,
            "wins": wins,
            "losses": losses,
            "flats": flats,
            "win_rate_pct": win_rate,
            "avg_d1_return_pct": avg_d1,
            "signals": results,
        }
        
        # Save
        out_path = os.path.join(hunter_dir, f"tracking_{today}.json")
        safe_json_save(out_path, summary)
        log(f"[V16.0] Hunter tracking: {total} signals, win_rate={win_rate}%, avg_d1={avg_d1}%")
        
        return summary
    
    return {"status": "no_trackable_signals"}


def track_risk_alerts(date_str=None):
    """
    [V16.0] 追踪风控告警的后续有效性
    读取 track/live_risk/alerts_*.json → 获取后续价格 → 验证预警是否准确
    """
    import glob
    from datetime import datetime, timedelta
    
    today = date_str or datetime.now().strftime("%Y%m%d")
    risk_dir = os.path.join(os.path.dirname(__file__), "track", "live_risk")
    
    alert_files = sorted(glob.glob(os.path.join(risk_dir, "alerts_*.json")))
    if not alert_files:
        return {"status": "no_risk_alerts"}
    
    results = []
    for af in alert_files[-10:]:
        try:
            basename = os.path.basename(af)
            alert_date = basename.replace("alerts_", "").replace(".json", "")
            
            if alert_date >= today:
                continue
            
            data = safe_json_load(af, {})
            alerts = data.get("alerts", [])
            
            for alert in alerts:
                ts_code = alert.get("code", "")
                if not ts_code or alert.get("layer") == "L3":  # Market-level, no single stock
                    continue
                
                prices = get_stock_price(ts_code, alert_date)
                if not prices:
                    continue
                
                sorted_dates = sorted(prices.keys())
                future = [d for d in sorted_dates if d > alert_date]
                if not future:
                    continue
                
                d1_data = prices.get(future[0], {})
                d1_close = d1_data.get("close", 0)
                alert_close = prices.get(alert_date, {}).get("close", 0)
                
                if alert_close > 0 and d1_close > 0:
                    d1_return = (d1_close - alert_close) / alert_close * 100
                    
                    # For risk alerts, a drop validates the warning
                    if d1_return <= -2:
                        verdict = "VALID"  # Warning was correct
                    elif d1_return >= 2:
                        verdict = "FALSE_ALARM"  # Warning was wrong
                    else:
                        verdict = "NEUTRAL"
                    
                    alert["risk_tracking"] = {
                        "alert_date": alert_date,
                        "d1_return_pct": round(d1_return, 2),
                        "verdict": verdict,
                    }
                    results.append(alert)
        except Exception:
            continue
    
    if results:
        valid = sum(1 for r in results if r.get("risk_tracking", {}).get("verdict") == "VALID")
        false_alarm = sum(1 for r in results if r.get("risk_tracking", {}).get("verdict") == "FALSE_ALARM")
        total = len(results)
        accuracy = round(valid / max(total, 1) * 100, 1)
        
        summary = {
            "date": today,
            "total_alerts": total,
            "valid_warnings": valid,
            "false_alarms": false_alarm,
            "neutral": total - valid - false_alarm,
            "accuracy_pct": accuracy,
        }
        
        out_path = os.path.join(risk_dir, f"tracking_{today}.json")
        safe_json_save(out_path, summary)
        log(f"[V16.0] Risk tracking: {total} alerts, accuracy={accuracy}%, false_alarm={false_alarm}")
        
        return summary
    
    return {"status": "no_trackable_alerts"}
