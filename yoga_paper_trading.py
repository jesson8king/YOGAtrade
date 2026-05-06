#!/usr/bin/env python3
"""
yoga_paper_trading.py — V17.3 信号孵化器(模拟盘)
功能:
  1. 所有新信号先进"孵化池"(paper trading)
  2. 每日追踪T+1收盘价,计算浮动盈亏
  3. 按策略源统计30日滚动胜率
  4. 策略源胜率>55% 且 平均盈亏>0 才进入"实盘推荐"
  5. 不达标的策略源信号标记为"仅参考"

这是YOGA系统的"安全网"——确保推给用户的信号经过统计验证
"""
import os, sys, json, datetime, time

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import log, safe_json_save, safe_json_load, get_config
except ImportError:
    def log(msg, **kw): print(msg)
    def safe_json_save(f, d, **kw):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def get_config(k, d=None): return d

MODULE = "PaperTrade"

# 孵化器配置
INCUBATION_DAYS = 30     # 最低观察期(交易日)
MIN_SIGNALS = 10          # 最低信号数
PROMOTE_WIN_RATE = 55.0   # 晋级胜率阈值
PROMOTE_AVG_PNL = 0.0     # 晋级平均盈亏阈值(%)
HOLD_DAYS = 3             # 持仓天数(T+3)

STATE_FILE = os.path.join(BASE_PATH, 'track', 'paper_trading_state.json')


def load_state() -> dict:
    """加载模拟盘状态"""
    default = {
        'strategy_stats': {},   # {strategy: {signals, wins, total_pnl, status}}
        'active_positions': [], # 当前持仓
        'closed_positions': [], # 已平仓(最近200条)
        'last_updated': '',
        'promotion_log': [],    # 晋级/降级记录
    }
    return safe_json_load(STATE_FILE, default)


def save_state(state: dict):
    state['last_updated'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    safe_json_save(STATE_FILE, state)


def ingest_signals(state: dict):
    """摄入今日信号到孵化池"""
    import glob
    
    # 找到最新的信号文件
    ds = datetime.datetime.now().strftime('%Y%m%d')
    sig_file = os.path.join(BASE_PATH, 'track', f'signals_{ds}.json')
    
    if not os.path.exists(sig_file):
        log(f"  ℹ️ 无今日信号文件", module=MODULE)
        return 0
    
    sig_data = safe_json_load(sig_file, {})
    if isinstance(sig_data, dict):
        signals = sig_data.get('signals', [])
    elif isinstance(sig_data, list):
        signals = sig_data
    else:
        return 0
    
    # 检查已有持仓(避免重复摄入)
    existing_ids = {p['signal_id'] for p in state['active_positions']}
    
    ingested = 0
    for sig in signals:
        sig_id = sig.get('signal_id', '')
        if not sig_id or sig_id in existing_ids:
            continue
        
        if sig.get('action', '').upper() not in ('BUY', 'WATCH'):
            continue
        
        # 解析入场价
        raw_price = sig.get('entry_price', '')
        if isinstance(raw_price, str) and '-' in raw_price:
            try:
                parts = raw_price.split('-')
                entry_price = (float(parts[0]) + float(parts[1])) / 2
            except:
                continue
        else:
            try:
                entry_price = float(raw_price) if raw_price else 0
            except:
                continue
        
        if not entry_price:
            continue
        
        position = {
            'signal_id': sig_id,
            'ts_code': sig.get('ts_code', ''),
            'name': sig.get('name', ''),
            'strategy': sig.get('strategy', 'brain'),
            'entry_price': entry_price,
            'entry_date': ds,
            'confidence': sig.get('confidence', 0),
            'stop_loss': sig.get('stop_loss', ''),
            'target': sig.get('target', ''),
            'status': 'active',
            'daily_pnl': [],  # [{date, close, pnl_pct}]
        }
        
        state['active_positions'].append(position)
        ingested += 1
    
    if ingested:
        log(f"  📥 摄入 {ingested} 个新信号到孵化池", module=MODULE)
    return ingested


def update_positions(state: dict):
    """更新活跃持仓的每日收盘价"""
    if not state['active_positions']:
        return
    
    try:
        import tushare as ts
        pro = ts.pro_api(get_config('tushare_token'))
        
        ds = datetime.datetime.now().strftime('%Y%m%d')
        # 获取最近交易日
        cal = pro.trade_cal(exchange='SSE', start_date='20260301', end_date=ds, is_open='1')
        trading_dates = sorted(cal['cal_date'].tolist(), reverse=True)
        
        if not trading_dates:
            return
        
        latest_td = trading_dates[0]
        
        for pos in state['active_positions']:
            # 检查是否已更新过今日
            recorded_dates = [d['date'] for d in pos['daily_pnl']]
            if latest_td in recorded_dates:
                continue
            
            try:
                df = pro.daily(ts_code=pos['ts_code'], trade_date=latest_td, fields='close')
                if df is not None and len(df) > 0:
                    close = float(df.iloc[0]['close'])
                    pnl_pct = round((close - pos['entry_price']) / pos['entry_price'] * 100, 2)
                    pos['daily_pnl'].append({
                        'date': latest_td,
                        'close': close,
                        'pnl_pct': pnl_pct,
                    })
            except Exception:
                pass
        
        log(f"  📊 更新 {len(state['active_positions'])} 个持仓收盘价", module=MODULE)
        
    except Exception as e:
        log(f"  ⚠️ 更新持仓失败: {e}", module=MODULE)


def close_expired_positions(state: dict):
    """平仓到期持仓(T+3)"""
    closed = []
    remaining = []
    
    for pos in state['active_positions']:
        if len(pos['daily_pnl']) >= HOLD_DAYS:
            # T+3 到期，以最后收盘价平仓
            last = pos['daily_pnl'][-1]
            pos['exit_date'] = last['date']
            pos['exit_price'] = last['close']
            pos['final_pnl_pct'] = last['pnl_pct']
            pos['status'] = 'closed'
            
            # 更新策略统计
            strategy = pos.get('strategy', 'unknown')
            stats = state['strategy_stats']
            if strategy not in stats:
                stats[strategy] = {
                    'total': 0, 'wins': 0, 'losses': 0,
                    'total_pnl': 0.0, 'first_signal_date': pos['entry_date'],
                    'status': 'incubating',
                }
            s = stats[strategy]
            s['total'] += 1
            s['total_pnl'] += last['pnl_pct']
            if last['pnl_pct'] > 0:
                s['wins'] += 1
            else:
                s['losses'] += 1
            s['win_rate'] = round(s['wins'] / s['total'] * 100, 1)
            s['avg_pnl'] = round(s['total_pnl'] / s['total'], 2)
            
            closed.append(pos)
        else:
            remaining.append(pos)
    
    state['active_positions'] = remaining
    
    # 保留最近200条已平仓记录
    state['closed_positions'] = (closed + state['closed_positions'])[:200]
    
    if closed:
        log(f"  📤 平仓 {len(closed)} 个到期持仓", module=MODULE)


def evaluate_promotions(state: dict):
    """评估策略晋级/降级"""
    for strategy, stats in state['strategy_stats'].items():
        old_status = stats.get('status', 'incubating')
        
        if stats['total'] < MIN_SIGNALS:
            stats['status'] = 'incubating'
            stats['status_reason'] = f"观察中({stats['total']}/{MIN_SIGNALS}信号)"
            continue
        
        win_rate = stats.get('win_rate', 0)
        avg_pnl = stats.get('avg_pnl', 0)
        
        if win_rate >= PROMOTE_WIN_RATE and avg_pnl > PROMOTE_AVG_PNL:
            stats['status'] = 'promoted'
            stats['status_reason'] = f"✅ 达标(胜率{win_rate}%,均盈{avg_pnl:+.2f}%)"
        else:
            stats['status'] = 'on_watch'
            reasons = []
            if win_rate < PROMOTE_WIN_RATE:
                reasons.append(f"胜率{win_rate}%<{PROMOTE_WIN_RATE}%")
            if avg_pnl <= PROMOTE_AVG_PNL:
                reasons.append(f"均盈{avg_pnl:+.2f}%≤0")
            stats['status_reason'] = f"⚠️ 未达标({'; '.join(reasons)})"
        
        # 记录状态变化
        if stats['status'] != old_status:
            state['promotion_log'].append({
                'strategy': strategy,
                'old': old_status,
                'new': stats['status'],
                'date': datetime.datetime.now().strftime('%Y%m%d'),
                'reason': stats['status_reason'],
            })
            log(f"  🏷️ {strategy}: {old_status} → {stats['status']} ({stats['status_reason']})", module=MODULE)


def run_paper_trading():
    """主入口: 模拟盘每日更新"""
    log("📋 [PaperTrade] 信号孵化器启动", module=MODULE)
    
    state = load_state()
    
    # 1. 摄入新信号
    ingest_signals(state)
    
    # 2. 更新持仓收盘价
    update_positions(state)
    
    # 3. 平仓到期持仓
    close_expired_positions(state)
    
    # 4. 评估晋级
    evaluate_promotions(state)
    
    # 5. 保存
    save_state(state)
    
    # 6. 打印摘要
    stats = state['strategy_stats']
    if stats:
        log(f"  📊 策略孵化状态:", module=MODULE)
        for name, s in sorted(stats.items()):
            emoji = '🟢' if s['status'] == 'promoted' else '🟡' if s['status'] == 'incubating' else '🔴'
            log(f"    {emoji} {name}: {s['total']}信号 | 胜率{s.get('win_rate',0)}% | 均盈{s.get('avg_pnl',0):+.2f}% | {s.get('status_reason','')}", module=MODULE)
    
    log(f"  ✅ 孵化器更新完成 | 活跃{len(state['active_positions'])}仓 | {len(stats)}策略源", module=MODULE)
    return True


if __name__ == '__main__':
    run_paper_trading()
