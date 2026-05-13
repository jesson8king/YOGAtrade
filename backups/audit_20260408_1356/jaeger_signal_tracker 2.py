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
try:
    from jaeger_core import get_tushare_pro, safe_tushare_call as _safe_ts_call
    pro = get_tushare_pro()
    HAS_TS = pro is not None
except ImportError:
    # 降级: 手动初始化并强制设置中继URL
    try:
        import tushare as ts
        TUSHARE_TOKEN = '3ead7fef37444171131558660d8f2a6d9dff1e24457dc2e2ceea7536b122'
        TUSHARE_URL = 'http://lianghua.nanyangqiankun.top'
        ts.set_token(TUSHARE_TOKEN)
        pro = ts.pro_api(token=TUSHARE_TOKEN)
        pro._DataApi__http_url = TUSHARE_URL
        HAS_TS = True
        log(f"✅ Tushare 初始化成功 (URL: {TUSHARE_URL})", module=MODULE)
    except Exception:
        HAS_TS = False
        pro = None

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _trade_days_ago(n=1):
    """获取 n 个交易日前的日期"""
    if HAS_TS and pro:
        try:
            today = _today()
            start = (datetime.datetime.now() - datetime.timedelta(days=n*3+10)).strftime('%Y%m%d')
            df = pro.trade_cal(exchange='SSE', start_date=start, end_date=today,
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
    """获取某只股票在某日的收盘价"""
    if HAS_AK:
        try:
            code = ts_code.split('.')[0]
            df = ak.stock_zh_a_hist(symbol=code, period='daily',
                                     start_date=date_str, end_date=_today(),
                                     adjust='qfq')
            if df is not None and not df.empty:
                # 找信号日和今天的价格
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
        except Exception as e:
            log(f"  ⚠️ akshare 获取 {ts_code} 失败: {e}", module=MODULE)

    if HAS_TS:
        try:
            # BUG-2 FIX: 每次调用前刷新pro，确保URL正确
            try:
                from jaeger_core import get_tushare_pro
                pro = get_tushare_pro()
            except ImportError:
                pass
            if pro is None:
                raise Exception("Tushare pro 未初始化")
            df = pro.daily(ts_code=ts_code, start_date=date_str, end_date=_today(),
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
    return {}


def load_historical_signals(lookback_days=5):
    """加载最近 N 天的所有 Brain 信号"""
    signals = []

    for i in range(1, lookback_days + 1):
        date_str = _trade_days_ago(i)

        # 优先读 signals_*.json (P4.3 新格式)
        sig_file = os.path.join(TRACK_PATH, f'signals_{date_str}.json')
        if os.path.exists(sig_file):
            data = safe_json_load(sig_file, {})
            for sig in data.get('signals', []):
                sig['_source_file'] = 'signals'
                sig['_signal_date'] = date_str
                signals.append(sig)
            continue

        # 回退到 pick_*.json (旧格式)
        pick_file = os.path.join(TRACK_PATH, f'pick_{date_str}.json')
        if os.path.exists(pick_file):
            data = safe_json_load(pick_file, {})
            decision = data.get('decision', {})
            if not decision:
                continue
            for i_p, pick in enumerate(decision.get('picks', []), 1):
                sig = {
                    'signal_id': f"YOGA_{date_str}_{i_p:02d}_{pick.get('ts_code', '').split('.')[0]}",
                    'date': date_str,
                    'ts_code': pick.get('ts_code', ''),
                    'name': pick.get('name', ''),
                    'action': pick.get('action', ''),
                    'confidence': int(pick.get('confidence', 0) or 0),
                    'bear_score': int(pick.get('bear_score', 0) or 0),
                    'sentiment_score': float(pick.get('sentiment_score', 0) or 0),
                    'entry_price': pick.get('entry_price', ''),
                    'stop_loss': pick.get('stop_loss', ''),
                    'target': pick.get('target', ''),
                    'catalyst': pick.get('catalyst', pick.get('reason', '')[:50]),
                    'transmission_chain': pick.get('transmission_chain', ''),
                    'wyckoff_phase': pick.get('wyckoff_phase', ''),
                    'invalidation': pick.get('invalidation', ''),
                    'env_score': data.get('env_score', 50),
                    'status': 'ACTIVE',
                    '_source_file': 'pick',
                    '_signal_date': date_str,
                }
                signals.append(sig)

        # 也检查 brain_evening
        eve_file = os.path.join(TRACK_PATH, f'brain_evening_{date_str}.json')
        if os.path.exists(eve_file):
            data = safe_json_load(eve_file, {})
            decision = data.get('decision', {})
            if not decision:
                continue
            for i_p, pick in enumerate(decision.get('picks', []), 1):
                sig_id = f"YOGA_EVE_{date_str}_{i_p:02d}_{pick.get('ts_code', '').split('.')[0]}"
                # 去重：如果同一天 pick 已有相同 ts_code 的信号则跳过
                existing_codes = {s['ts_code'] for s in signals if s.get('_signal_date') == date_str}
                if pick.get('ts_code', '') in existing_codes:
                    continue
                sig = {
                    'signal_id': sig_id,
                    'date': date_str,
                    'ts_code': pick.get('ts_code', ''),
                    'name': pick.get('name', ''),
                    'action': pick.get('action', ''),
                    'confidence': int(pick.get('confidence', 0) or 0),
                    'bear_score': int(pick.get('bear_score', 0) or 0),
                    'sentiment_score': float(pick.get('sentiment_score', 0) or 0),
                    'entry_price': pick.get('entry_price', ''),
                    'stop_loss': pick.get('stop_loss', ''),
                    'target': pick.get('target', ''),
                    'catalyst': pick.get('catalyst', pick.get('reason', '')[:50]),
                    'transmission_chain': pick.get('transmission_chain', ''),
                    'wyckoff_phase': pick.get('wyckoff_phase', ''),
                    'invalidation': pick.get('invalidation', ''),
                    'env_score': data.get('env_score', 50) if isinstance(data.get('env_score'), (int, float)) else 50,
                    'status': 'ACTIVE',
                    '_source_file': 'brain_evening',
                    '_signal_date': date_str,
                }
                signals.append(sig)

    log(f"📡 加载了 {len(signals)} 条历史信号 (最近{lookback_days}个交易日)", module=MODULE)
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

    signal['tracking'] = {
        'signal_close': round(signal_close, 2),
        'latest_close': round(latest_close, 2),
        'latest_date': latest_date,
        'days_tracked': len(future_dates),
        'total_return_pct': round(total_return, 2),
        'max_gain_pct': round(max_gain, 2),
        'max_drawdown_pct': round(max_drawdown, 2),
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
        signal['tracking_status'] = 'UNKNOWN_ACTION'
        signal['tracking_note'] = f'行动类型未知: {action}'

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
    }

    for sig in evaluated_signals:
        action = sig.get('action', '')
        status = sig.get('tracking_status', '')
        conf = sig.get('confidence', 0)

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
        push_wechat(f"📡 信号追踪 | {_today()}", push_text)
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
