#!/usr/bin/env python3
"""
yoga_auction_veto.py — YOGA V23 竞价否决网关

运行时机: 09:25:05 (集合竞价结束后立即执行)

工作流:
  1. 读取昨晚 brain_evening / pick 的 BUY/WATCH 标的
  2. 调用 KPL get_auction_bid() 获取竞价逐笔数据
  3. 评估竞价质量 → PASS / VETO
  4. 推送否决结果到微信
  5. 保存到 track/auction_veto_{date}.json

否决条件 (任一触发即否决):
  - 竞价低开 < -1.5% (弱势开盘)
  - 竞价高开 > +5.0% (追高禁入)
  - 竞价量 < 前5日均量的15% (量能不足)
"""

import os, sys, json, time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')
sys.path.insert(0, BASE)

MODULE = 'AuctionVeto'

try:
    from jaeger_core import log, push_wechat, get_tushare_pro
    pro = get_tushare_pro()
except ImportError:
    def log(msg, module=MODULE, **kw):
        print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def push_wechat(t, c, **kw):
        log(f"PUSH: {t}\n{c}")
    import tushare as ts
    with open(os.path.join(BASE, 'config.json')) as f:
        cfg = json.load(f)
    ts.set_token(cfg['tushare_token'])
    pro = ts.pro_api()

try:
    from kaipanla_client import KaipanlaClient
    kpl = KaipanlaClient()
    HAS_KPL = True
except ImportError:
    HAS_KPL = False
    kpl = None
    log("⚠️ KPL客户端不可用, 竞价否决降级运行", module=MODULE)


# ── 否决参数 ────────────────────────────────────
# [V28-P2.7] 阈值调查：27号几乎空载（候选池=1, 仅 SKIP），收紧阈值并修正 ts_code 兼容性
VETO_LOW_OPEN = -1.0    # 低开否决阈值 % (V28: 从 -1.5 收紧到 -1.0，冰点市场更敏感)
VETO_HIGH_OPEN = 4.0    # 高开追高否决阈值 % (V28: 从 5.0 收紧到 4.0)
VETO_LOW_VOLUME = 0.20  # 竞价量 < 前5日均量的20% (V28: 从 0.15 抬升)


def _normalize_ts_code(code: str) -> str:
    """
    [V28-P2.7] ts_code 容错：把 '000422' / '600000' / 'sh600000' 等都归一到 'XXXXXX.SH/.SZ/.BJ'。
    27号实证：候选写的是裸 6 位 → pro.daily(ts_code='000422') 直接空 DataFrame → SKIP。
    """
    if not code:
        return code
    code = str(code).strip().upper()
    # 已经带交易所后缀
    if "." in code and code.split(".")[-1] in ("SH", "SZ", "BJ"):
        return code
    # 'sh600000' 类
    if code.startswith(("SH", "SZ", "BJ")) and len(code) >= 8:
        prefix, num = code[:2], code[2:]
        return f"{num}.{prefix}"
    # 6 位裸代码
    if code.isdigit() and len(code) == 6:
        if code.startswith(("60", "68", "11", "5")):
            return f"{code}.SH"
        if code.startswith(("00", "30", "12", "15")):
            return f"{code}.SZ"
        if code.startswith(("4", "8", "9")):
            return f"{code}.BJ"
    return code


def _fetch_pre_close(ts_code: str, candidate_entry: float = 0.0) -> float:
    """
    [V28-P2.7] 多档兜底拿昨收：今日 daily → 最近 7 日 daily → 候选 entry_price。
    27号实证：上面三步全失败 → SKIP，竞价网关空转。
    """
    try:
        today = datetime.now().strftime('%Y%m%d')
        df = pro.daily(ts_code=ts_code, trade_date=today)
        if df is not None and not df.empty:
            pc = float(df.iloc[0].get('pre_close', 0) or 0)
            if pc > 0:
                return pc
    except Exception:
        pass
    try:
        end = datetime.now().strftime('%Y%m%d')
        start = (datetime.now() - __import__('datetime').timedelta(days=10)).strftime('%Y%m%d')
        df2 = pro.daily(ts_code=ts_code, start_date=start, end_date=end,
                        fields='trade_date,close,pre_close')
        if df2 is not None and not df2.empty:
            df2 = df2.sort_values('trade_date', ascending=False).head(1)
            pc2 = float(df2.iloc[0].get('close', 0) or 0)
            if pc2 > 0:
                return pc2
    except Exception:
        pass
    try:
        return float(candidate_entry or 0)
    except Exception:
        return 0.0


def get_todays_candidates() -> list:
    """获取今日待执行的BUY/WATCH标的"""
    today = datetime.now().strftime('%Y%m%d')
    
    # 读取昨晚的brain_evening或pick文件
    candidates = []
    
    # 1. brain_evening
    for days_back in range(1, 4):
        d = datetime.now() - __import__('datetime').timedelta(days=days_back)
        ds = d.strftime('%Y%m%d')
        
        eve_file = os.path.join(TRACK, f'brain_evening_{ds}.json')
        if os.path.exists(eve_file):
            data = json.load(open(eve_file, encoding='utf-8'))
            decision = data.get('decision', {})
            for pick in decision.get('picks', []):
                action = pick.get('action', '').upper()
                if action in ('BUY', 'WATCH'):
                    candidates.append({
                        # [V28-P2.7] 写入候选时即归一化 ts_code
                        'ts_code': _normalize_ts_code(pick.get('ts_code', '')),
                        'name': pick.get('name', ''),
                        'action': action,
                        'confidence': pick.get('confidence', 0),
                        'bear_score': pick.get('bear_score', 0),
                        'entry_price': pick.get('entry_price_num', 0),
                        'source_date': ds,
                    })
            if candidates:
                break
    
    # 2. pick文件备用
    if not candidates:
        for days_back in range(1, 4):
            d = datetime.now() - __import__('datetime').timedelta(days=days_back)
            ds = d.strftime('%Y%m%d')
            pick_file = os.path.join(TRACK, f'pick_{ds}.json')
            if os.path.exists(pick_file):
                data = json.load(open(pick_file, encoding='utf-8'))
                decision = data.get('decision', {})
                for pick in decision.get('picks', []):
                    action = pick.get('action', '').upper()
                    if action in ('BUY', 'WATCH'):
                        candidates.append({
                            # [V28-P2.7] 同上，归一化
                            'ts_code': _normalize_ts_code(pick.get('ts_code', '')),
                            'name': pick.get('name', ''),
                            'action': action,
                            'confidence': pick.get('confidence', 0),
                            'entry_price': pick.get('entry_price_num', 0),
                            'source_date': ds,
                        })
                if candidates:
                    break
    
    log(f"📋 今日待审候选: {len(candidates)} 只", module=MODULE)
    return candidates


def get_prev_5d_avg_volume(ts_code: str) -> float:
    """获取前5个交易日的平均成交量(股)"""
    try:
        end = datetime.now().strftime('%Y%m%d')
        start = (datetime.now() - __import__('datetime').timedelta(days=10)).strftime('%Y%m%d')
        df = pro.daily(ts_code=ts_code, start_date=start, end_date=end,
                       fields='trade_date,vol')
        if df is not None and len(df) >= 3:
            df = df.sort_values('trade_date', ascending=False).head(5)
            return float(df['vol'].mean())
    except Exception:
        pass
    return 0.0


def evaluate_auction(candidate: dict) -> dict:
    """评估单个候选票的竞价质量"""
    # [V28-P2.7] ts_code 归一化：兼容裸 6 位 / sh600000 等输入
    raw_code = candidate.get('ts_code', '')
    ts_code = _normalize_ts_code(raw_code)
    candidate['ts_code'] = ts_code
    name = candidate['name']
    code6 = ts_code.split('.')[0]
    
    result = {
        **candidate,
        'veto_decision': 'PASS',
        'veto_reasons': [],
        'auction_data': {},
    }
    
    if not HAS_KPL:
        result['veto_decision'] = 'SKIP'
        result['veto_reasons'] = ['KPL不可用, 无法获取竞价数据']
        return result
    
    try:
        # 调用KPL竞价逐笔接口
        bid_data = kpl.get_auction_bid(code6)
        
        if not bid_data:
            result['veto_decision'] = 'SKIP'
            result['veto_reasons'] = ['无竞价数据']
            return result
        
        # 解析竞价数据
        # KPL返回格式可能是列表(逐笔)或字典(汇总)
        if isinstance(bid_data, list) and len(bid_data) > 0:
            # 取最后一条(09:25的成交价)
            last_bid = bid_data[-1] if isinstance(bid_data[-1], dict) else {}
            auction_price = float(last_bid.get('price', last_bid.get('openpx', 0)))
            auction_vol = sum(float(b.get('vol', b.get('volume', 0))) for b in bid_data if isinstance(b, dict))
        elif isinstance(bid_data, dict):
            auction_price = float(bid_data.get('price', bid_data.get('openpx', 0)))
            auction_vol = float(bid_data.get('vol', bid_data.get('volume', 0)))
        else:
            result['veto_decision'] = 'SKIP'
            result['veto_reasons'] = ['竞价数据格式异常']
            return result
        
        # [V28-P2.7] 昨收：多档兜底（今日 pre_close → 最近交易日 close → entry_price）
        pre_close = _fetch_pre_close(ts_code, candidate.get('entry_price', 0))
        
        if pre_close <= 0 or auction_price <= 0:
            result['veto_decision'] = 'SKIP'
            result['veto_reasons'] = ['无法获取基准价格']
            return result
        
        # 竞价涨跌幅
        auction_pct = (auction_price - pre_close) / pre_close * 100
        
        # 前5日均量
        avg_vol = get_prev_5d_avg_volume(ts_code)
        vol_ratio = (auction_vol / avg_vol) if avg_vol > 0 else 0
        
        result['auction_data'] = {
            'auction_price': round(auction_price, 2),
            'pre_close': round(pre_close, 2),
            'auction_pct': round(auction_pct, 2),
            'auction_vol': round(auction_vol, 0),
            'avg_5d_vol': round(avg_vol, 0),
            'vol_ratio': round(vol_ratio, 4),
        }
        
        # ── 否决判定 ──────────────────────────────
        
        # 规则1: 低开否决
        if auction_pct < VETO_LOW_OPEN:
            result['veto_decision'] = 'VETO'
            result['veto_reasons'].append(
                f'🔴 低开{auction_pct:+.1f}% (阈值{VETO_LOW_OPEN}%)')
        
        # 规则2: 高开追高否决
        if auction_pct > VETO_HIGH_OPEN:
            result['veto_decision'] = 'VETO'
            result['veto_reasons'].append(
                f'🔴 高开{auction_pct:+.1f}% (>{VETO_HIGH_OPEN}%追高禁入)')
        
        # 规则3: 竞价量过低
        if avg_vol > 0 and vol_ratio < VETO_LOW_VOLUME:
            result['veto_decision'] = 'VETO'
            result['veto_reasons'].append(
                f'🔴 竞价量仅为前5日均量的{vol_ratio*100:.0f}% (阈值{VETO_LOW_VOLUME*100:.0f}%)')
        
        # PASS的情况给出确认信息
        if result['veto_decision'] == 'PASS':
            result['veto_reasons'] = [
                f'✅ 竞价{auction_pct:+.1f}%, 量比{vol_ratio:.1%}, 可执行']
        
    except Exception as e:
        result['veto_decision'] = 'ERROR'
        result['veto_reasons'] = [f'竞价评估异常: {e}']
    
    return result


def run_auction_veto(test_mode=False):
    """主入口: 竞价否决网关"""
    log("=" * 55, module=MODULE)
    log(f"🚦 [V23] YOGA 竞价否决网关 | {datetime.now().strftime('%Y-%m-%d %H:%M')}", module=MODULE)
    log("=" * 55, module=MODULE)
    
    # 1. 获取今日候选
    candidates = get_todays_candidates()
    if not candidates:
        log("ℹ️ 今日无BUY/WATCH候选", module=MODULE)
        return {'status': 'no_candidates'}
    
    # 2. 逐个评估
    results = []
    for cand in candidates:
        log(f"\n🔍 评估: {cand['name']} ({cand['ts_code']}) | {cand['action']}", module=MODULE)
        result = evaluate_auction(cand)
        results.append(result)
        
        decision_emoji = {
            'PASS': '✅', 'VETO': '🚫', 'SKIP': '⏭️', 'ERROR': '❌'
        }.get(result['veto_decision'], '❓')
        
        for reason in result['veto_reasons']:
            log(f"  {reason}", module=MODULE)
        log(f"  → {decision_emoji} 决定: {result['veto_decision']}", module=MODULE)
    
    # 3. 保存结果
    today = datetime.now().strftime('%Y%m%d')
    output = {
        'date': today,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'version': 'V23',
        'parameters': {
            'veto_low_open': VETO_LOW_OPEN,
            'veto_high_open': VETO_HIGH_OPEN,
            'veto_low_volume': VETO_LOW_VOLUME,
        },
        'total': len(results),
        'vetoed': sum(1 for r in results if r['veto_decision'] == 'VETO'),
        'passed': sum(1 for r in results if r['veto_decision'] == 'PASS'),
        'results': results,
    }
    
    out_file = os.path.join(TRACK, f'auction_veto_{today}.json')
    os.makedirs(TRACK, exist_ok=True)
    with open(out_file, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    log(f"\n💾 否决报告: {out_file}", module=MODULE)
    
    # 4. 推送
    push_lines = [f'🚦 竞价否决网关 | {today}', '']
    for r in results:
        emoji = '🚫' if r['veto_decision'] == 'VETO' else '✅'
        push_lines.append(f"{emoji} {r['name']} ({r['action']})")
        for reason in r['veto_reasons']:
            push_lines.append(f"  {reason}")
        push_lines.append('')
    
    push_lines.append(f"通过: {output['passed']} | 否决: {output['vetoed']}")
    
    if not test_mode:
        push_wechat(f'🚦 竞价否决 | {today}', '\n'.join(push_lines))
    else:
        log(f"\n[测试推送]:\n" + '\n'.join(push_lines), module=MODULE)
    
    return output


if __name__ == '__main__':
    test = '--test' in sys.argv
    run_auction_veto(test_mode=test)
