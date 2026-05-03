#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔍 Jaeger Confirm V10 — 低吸入场确认（5分钟K线精确版）
============================================================
V10 升级重点：
  [★] 接入东方财富5分钟K线（relay v4 接口）
      原版：价格进入区间 → 立即AI确认
      V10：价格进入区间 → 5分钟K线验证量能健康 → AI确认
      验证维度：
        - vol_ratio_5m ≥ 1.2（当根K线量>前5根均量20%）
        - trend_5m = 'up' 或 'flat'（非下跌趋势）
        - break_up=True时直接快速确认（放量突破信号）

  [★] 快速确认模式（break_up时跳过等待）
      发现连续3根阳线+量放大 → 立即AI确认，不等轮询间隔

  [保持] 大盘熔断检测不变
  [保持] stop_loss / skip_above 逻辑不变
  [保持] AI prompt格式不变，新增5分钟K线摘要
  [保持] pick_YYYYMMDD.json写入格式不变

运行时序（crontab）:
  09:35  jaeger_confirm.py（本脚本，运行至10:30）
============================================================
"""

import os
import sys
import json
import time
import datetime

try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

# ── 加固层 ────────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH,
        log, log_error,
        push_wechat, call_ai_chain, call_ai_chain_fast,
        safe_json_save, safe_json_load, get_today_str,
        relay_get_snapshots, relay_get_fund_flows,
        normalize_code, get_config,
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def push_wechat(t, c, **kw): pass
    def call_ai_chain(p, **kw): return None
    def safe_json_save(f, d, **kw):
        import json as _j; os.makedirs(os.path.dirname(os.path.abspath(f)), exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: _j.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None): return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def relay_get_snapshots(c, **kw): return []
    def relay_get_fund_flows(c, **kw): return {}
    def normalize_code(c): return c
    def get_config(k, d=None): return d

# ── 5分钟K线接口（V10新增）────────────────────────────────
try:
    from jaeger_core import relay_get_kline_minute, relay_get_kline_realtime_check
    KLINE_OK = True
except ImportError:
    KLINE_OK = False
    def relay_get_kline_minute(codes, **kw): return {}
    def relay_get_kline_realtime_check(code, **kw):
        return {'code': code, 'bars': [], 'latest_close': 0,
                'vol_ratio_5m': 0, 'is_active': False, 'trend_5m': 'flat', 'break_up': False}

MODULE = 'Confirm'

# ── 配置参数 ─────────────────────────────────────────────
ENV_MIN_SCORE      = get_config('confirm_env_min_score', 40)
POLL_INTERVAL      = get_config('confirm_poll_interval_sec', 600)   # 10分钟
WATCH_UNTIL_H      = get_config('confirm_watch_until_hour', 10)
WATCH_UNTIL_M      = get_config('confirm_watch_until_min', 30)
SKIP_ABOVE_PCT     = get_config('confirm_skip_above_pct', 0.015)    # 区间上沿+1.5%不追
# V10新增：5分钟K线量能阈值
KLINE_VOL_RATIO    = get_config('confirm_kline_vol_ratio', 1.2)     # 量放大倍数
KLINE_SKIP_DOWN    = get_config('confirm_kline_skip_down', True)    # 5m下跌趋势时跳过
KLINE_FAST_CONFIRM = get_config('confirm_kline_fast_confirm', True) # break_up时快速确认


# ============================================================
# Hunter候选加载
# ============================================================

def load_hunter_candidates():
    tz_bj  = datetime.timezone(datetime.timedelta(hours=8))
    now_bj = datetime.datetime.now(tz_bj)
    for delta in range(4):
        date = (now_bj - datetime.timedelta(days=delta)).strftime('%Y%m%d')
        for tmpl in (f'hunter_candidates_{date}.json', f'hunter_plan_{date}.json'):
            fp   = os.path.join(TRACK_PATH, tmpl)
            data = safe_json_load(fp, None)
            if not data:
                continue
            if 'candidates' not in data and 'picks' in data:
                data['candidates'] = data['picks']
            if data.get('candidates'):
                log(f"📋 Hunter候选: {fp} ({len(data['candidates'])}只)", module=MODULE)
                return data
            else:
                # 文件存在但无候选（大盘保护等原因），也返回，让调用方区分处理
                log(f"📋 Hunter文件存在但无候选: {fp}", module=MODULE)
                return data
    log("⚠️ 未找到Hunter候选文件", module=MODULE)
    return None


# ============================================================
# 大盘快速环境检查
# ============================================================

def quick_env_check():
    snaps = relay_get_snapshots(['000001'], module=MODULE)
    if not snaps:
        return 50, "大盘数据获取失败", 0.0
    sh    = snaps[0]
    price = float(sh.get('price', 0) or 0)
    pre   = float(sh.get('pre_close', 0) or 0)
    open_ = float(sh.get('open', price) or price)
    if pre <= 0:
        return 50, "大盘数据异常", 0.0
    pct      = (price - pre) / pre * 100
    open_pct = (open_ - pre) / pre * 100
    if   pct >= 0.5:  score, desc = 75, f"上证{pct:+.2f}%强势"
    elif pct >= 0.0:  score, desc = 60, f"上证{pct:+.2f}%偏强"
    elif pct >= -0.5: score, desc = 45, f"上证{pct:+.2f}%中性"
    elif pct >= -1.0: score, desc = 30, f"上证{pct:+.2f}%偏弱"
    else:             score, desc = 15, f"上证{pct:+.2f}%极弱"
    return score, desc, open_pct


# ============================================================
# 5分钟K线量能验证（V10新增）
# ============================================================

def kline_verify_entry(code: str, entry_zone: list) -> dict:
    """
    进入入场区间后，用5分钟K线做量能健康度验证

    返回:
        {
          'pass': bool,           # 是否通过验证
          'fast': bool,           # 是否为快速确认（break_up）
          'reason': str,          # 说明
          'vol_ratio': float,
          'trend': str,
          'summary': str          # 供AI prompt使用的摘要
        }
    """
    if not KLINE_OK:
        return {'pass': True, 'fast': False, 'reason': 'kline接口未加载，跳过验证',
                'vol_ratio': 0, 'trend': 'unknown', 'summary': '5分钟K线不可用'}

    try:
        info = relay_get_kline_realtime_check(code, min_vol_ratio=KLINE_VOL_RATIO, module=MODULE)
        vol_ratio = info.get('vol_ratio_5m', 0)
        trend     = info.get('trend_5m', 'flat')
        break_up  = info.get('break_up', False)
        is_active = info.get('is_active', False)

        # 生成供AI参考的摘要
        trend_emoji = '📈' if trend == 'up' else '📉' if trend == 'down' else '➡️'
        bars = info.get('bars', [])
        bar_desc = ''
        if bars:
            last3 = bars[-3:]
            bar_desc = ' '.join([
                f"{'↑' if float(b.get('close',0)) >= float(b.get('open',0)) else '↓'}{b.get('time','')[-5:]}"
                for b in last3
            ])
        summary = (f"5m量比:{vol_ratio:.1f}x | 趋势:{trend_emoji} | "
                   f"{'放量突破🚀' if break_up else '正常量能' if is_active else '量能偏弱'} | 近3根:{bar_desc}")

        # 快速确认：放量突破直接通过
        if break_up and KLINE_FAST_CONFIRM:
            return {'pass': True, 'fast': True, 'reason': '放量突破快速确认',
                    'vol_ratio': vol_ratio, 'trend': trend, 'summary': summary}

        # 量能不足拒绝
        if not is_active:
            return {'pass': False, 'fast': False, 'reason': f'量能不足(量比{vol_ratio:.1f}<{KLINE_VOL_RATIO})',
                    'vol_ratio': vol_ratio, 'trend': trend, 'summary': summary}

        # 5分钟趋势向下拒绝（可配置）
        if KLINE_SKIP_DOWN and trend == 'down':
            return {'pass': False, 'fast': False, 'reason': f'5m趋势向下',
                    'vol_ratio': vol_ratio, 'trend': trend, 'summary': summary}

        return {'pass': True, 'fast': False, 'reason': '量能健康通过验证',
                'vol_ratio': vol_ratio, 'trend': trend, 'summary': summary}

    except Exception as e:
        log(f"  ⚠️ 5分钟K线验证失败 {code}: {e}", module=MODULE)
        # 接口失败时放行（不阻断主流程）
        return {'pass': True, 'fast': False, 'reason': f'验证异常放行: {e}',
                'vol_ratio': 0, 'trend': 'unknown', 'summary': '5分钟K线获取失败'}


# ============================================================
# AI入场确认（V10：新增5分钟K线摘要）
# ============================================================

def ai_confirm_entry(stock, snap, env_desc, kline_info=None, ff=None):
    price    = float(snap.get('price', 0) or 0)
    open_p   = float(snap.get('open', 0) or 0)
    high     = float(snap.get('high', 0) or 0)
    turnover = float(snap.get('turnover_rate', 0) or 0)
    amount   = float(snap.get('amount', 0) or 0)
    pre      = float(snap.get('pre_close', stock.get('close_price', 0)) or 0)

    from_prev = (price - pre)    / pre    * 100 if pre    > 0 else 0
    from_high = (price - high)   / high   * 100 if high   > 0 else 0
    from_open = (price - open_p) / open_p * 100 if open_p > 0 else 0

    # 资金流
    fund_ctx = ''
    if ff:
        mn = float(ff.get('main_net', 0) or 0)
        mp = float(ff.get('main_pct', 0) or 0)
        rn = float(ff.get('retail_net', 0) or 0)
        direction = '净流入💰' if mn > 0 else '净流出💸'
        fund_ctx = f"\n【资金】主力{direction}{abs(mn):.0f}万(净比{mp:+.1f}%) | 散户{'+' if rn>0 else ''}{rn:.0f}万"

    # V10新增：5分钟K线摘要
    kline_ctx = ''
    if kline_info and kline_info.get('summary'):
        kline_ctx = f"\n【5分K线】{kline_info['summary']}"

    intel_ctx = ''
    if INTEL_OK:
        try:
            ts_code = stock.get('ts_code', '')
            tac  = yoga_loader.get_position_tactic(ts_code)
            ctx  = yoga_loader.get_intel_context(max_chars=300, ts_codes=[ts_code])
            parts = []
            if tac:
                parts.append(f"战术: 指令:{tac.get('action','')} 止损:{tac.get('stop_loss','')} 目标:{tac.get('target','')}")
            if ctx:
                parts.append(ctx)
            if parts:
                intel_ctx = "\n【情报】\n" + '\n'.join(parts)
        except Exception:
            pass

    ez     = stock.get('entry_zone', [0, 0])
    ez_lo  = ez[0] if isinstance(ez, list) else ez
    ez_hi  = ez[1] if isinstance(ez, list) else ez

    prompt = f"""你是短线操盘手，策略：低吸T+1/T+2出3%+。{intel_ctx}

【标的】{stock.get('name','?')}({stock.get('code', stock.get('ts_code','?'))})
【现价】{price:.2f}元 已进入计划入场区间 {ez_lo}-{ez_hi}
【量价】相对昨收{from_prev:+.2f}% | 距今高{from_high:+.2f}% | 距开盘{from_open:+.2f}%
【成交】换手{turnover:.1f}% | 成交额{amount:.0f}万{fund_ctx}{kline_ctx}
【止损】{stock.get('stop_loss', 0)} 元 | 大盘：{env_desc}

核心判断：现价低探是恐慌性砸盘，还是正常回踩支撑？5分钟K线量能和主力资金方向是关键。

严格按以下3行格式输出，每行必须以对应标签开头：
决策: <立即买入 / 等量能稳定再买 / 放弃>
理由: <一句话，不超过30字，必须提及资金方向>
买入价: <纯数字>元附近"""

    return call_ai_chain_fast(prompt, timeout=30, module=MODULE) or "⚠️ AI无响应，自行判断"  # P1


# ============================================================
# 主流程
# ============================================================

def run_confirm_v10():
    tz_bj  = datetime.timezone(datetime.timedelta(hours=8))
    now_bj = datetime.datetime.now(tz_bj)
    today  = now_bj.strftime('%Y%m%d')

    log("=" * 60, module=MODULE)
    log(f"🔍 [Confirm V10] 低吸等入场 | {now_bj.strftime('%Y-%m-%d %H:%M:%S')}", module=MODULE)
    log(f"  5分钟K线: {'✅' if KLINE_OK else '⚠️未加载'} | "
        f"量比阈值:{KLINE_VOL_RATIO} | 快速确认:{'✅' if KLINE_FAST_CONFIRM else '❌'}", module=MODULE)
    log("=" * 60, module=MODULE)

    os.makedirs(TRACK_PATH, exist_ok=True)

    # 1. 加载Hunter候选
    hunter_data = load_hunter_candidates()
    if not hunter_data:
        # [V23.1静默] 系统内部状态不推送用户
        log("⚠️ Confirm | Hunter未运行，未找到候选文件", module=MODULE)
        return
    if not hunter_data.get('candidates'):
        no_trade = hunter_data.get('no_trade_reason', '大盘环境不佳')
        env_score = hunter_data.get('env_score', '?')
        # [V23.1静默] 无候选不推送
        log(f"⚠️ Confirm | 今日无候选 | 原因:{no_trade} | 大盘:{env_score}分", module=MODULE)
        return

    candidates = hunter_data['candidates']
    log(f"昨日候选: {len(candidates)}只 | 昨日环境:{hunter_data.get('env_score','?')}分", module=MODULE)

    # 2. 大盘环境
    env_score, env_desc, sh_open_pct = quick_env_check()
    log(f"🌡️ 今日大盘: {env_score}/100 — {env_desc}", module=MODULE)

    if env_score < ENV_MIN_SCORE:
        # [V23.1静默] 大盘弱不推送
        log(f"🚨 Confirm 今日空仓 | 大盘评分{env_score}分<阈值{ENV_MIN_SCORE} | {env_desc}", module=MODULE)
        return

    if sh_open_pct <= -1.5:
        push_wechat("🚨 Confirm 熔断",
                    f"大盘跳空低开{sh_open_pct:.2f}%（≤-1.5%），今日暂停低吸确认\n{env_desc}",
                    module=MODULE)
        return

    # 3. 状态初始化
    status_map = {
        c['code']: {'state': 'watching', 'candidate': c, 'ai': '', 'kline': None}
        for c in candidates if c.get('code')
    }
    if not status_map:
        log("⚠️ 候选列表无有效code字段", module=MODULE)
        return

    entered_today = []

    # 开始推送
    push_lines = [f"## 🔍 Confirm V10 低吸监控 ({now_bj.strftime('%H:%M')})",
                  f"大盘: {env_desc} | 5分钟K线验证:{'开启' if KLINE_OK else '关闭'}", ""]
    for c in candidates:
        ez = c.get('entry_zone', [0, 0])
        lo = ez[0] if isinstance(ez, list) else ez
        hi = ez[1] if isinstance(ez, list) else ez
        push_lines.append(
            f"**{c.get('name','?')}** 昨收:{c.get('close_price',0)} | "
            f"等:{lo}-{hi} | 止损:{c.get('stop_loss',0)}"
        )
    push_wechat(f"🔍 Confirm V10 监控开始 | {len(candidates)}只候选",
                "\n".join(push_lines), module=MODULE)

    log(f"\n⏳ 开始监控（每{POLL_INTERVAL//60}分钟一轮，直到{WATCH_UNTIL_H}:{WATCH_UNTIL_M:02d}）", module=MODULE)

    # 4. 轮询主循环
    poll = 0
    while True:
        now_bj = datetime.datetime.now(tz_bj)
        h, m   = now_bj.hour, now_bj.minute

        if h > WATCH_UNTIL_H or (h == WATCH_UNTIL_H and m >= WATCH_UNTIL_M):
            log(f"⏰ 已到{WATCH_UNTIL_H}:{WATCH_UNTIL_M:02d}，收工", module=MODULE)
            break

        active = [code for code, s in status_map.items() if s['state'] == 'watching']
        if not active:
            log("✅ 所有票已处理，提前收工", module=MODULE)
            break

        poll += 1
        log(f"\n--- 第{poll}轮 {now_bj.strftime('%H:%M')} | {len(active)}只监控中 ---", module=MODULE)

        snaps = relay_get_snapshots(active, module=MODULE)
        if not snaps:
            log("⚠️ 行情获取失败，60秒后重试", module=MODULE)
            time.sleep(60)
            continue

        snap_map = {}
        for s in snaps:
            raw = s.get('code', '')
            key = raw[2:] if raw.startswith(('sh', 'sz')) else raw
            snap_map[key] = s
            snap_map[raw] = s

        fund_map = relay_get_fund_flows(active, module=MODULE) or {}

        fast_trigger = []  # 记录本轮需要快速确认的code

        for code in active:
            s     = status_map[code]
            stock = s['candidate']
            snap  = snap_map.get(code, {})
            if not snap:
                continue

            price      = float(snap.get('price', 0) or 0)
            ez         = stock.get('entry_zone', [0, 0])
            entry_low  = float(ez[0] if isinstance(ez, list) else ez)
            entry_high = float(ez[1] if isinstance(ez, list) else ez)
            stop_loss  = float(stock.get('stop_loss', 0) or 0)
            close_p    = float(stock.get('close_price', 0) or 0)
            skip_above = entry_high * (1 + SKIP_ABOVE_PCT)

            if price <= 0:
                continue

            from_prev = (price - close_p) / close_p * 100 if close_p > 0 else 0
            log(f"  {code} {stock.get('name','?')}: {price:.2f} ({from_prev:+.1f}%) | "
                f"区间{entry_low}-{entry_high}", module=MODULE)

            if price > skip_above:
                log(f"    ⏭️ 超入场上沿{entry_high:.2f}，跳过", module=MODULE)
                s['state'] = 'skipped'
                push_wechat(
                    f"⏭️ 跳过 {stock.get('name','?')} | 不追高",
                    f"{stock.get('name','?')}({code}) 现价{price:.2f}已超入场上限{entry_high}，不追，等下次回调。",
                    module=MODULE
                )

            elif stop_loss > 0 and price <= stop_loss:
                log(f"    🚨 破止损位{stop_loss}！", module=MODULE)
                s['state'] = 'breached'
                push_wechat(
                    f"🚨 破位 {stock.get('name','?')}",
                    f"{stock.get('name','?')}({code}) 现价{price:.2f}低于止损位{stop_loss}，放弃此票。",
                    module=MODULE
                )

            elif entry_low <= price <= entry_high:
                log(f"    ✅ 进入入场区间！进行5分钟K线验证...", module=MODULE)

                # V10新增：5分钟K线量能验证
                kline_result = kline_verify_entry(code, [entry_low, entry_high])
                log(f"    📊 K线验证: {'✅通过' if kline_result['pass'] else '❌拒绝'} — "
                    f"{kline_result['reason']}", module=MODULE)

                if not kline_result['pass']:
                    # 量能不足：记录等待，不立即确认
                    s['kline'] = kline_result
                    log(f"    ⏳ 量能不足，等下一轮确认...", module=MODULE)
                    push_wechat(
                        f"⚠️ {stock.get('name','?')} 进入区间但量能弱",
                        f"{stock.get('name','?')}({code}) 现价{price:.2f}进入入场区间，但5分钟K线量能不足\n"
                        f"量比:{kline_result['vol_ratio']:.1f}x | 趋势:{kline_result['trend']}\n"
                        f"等待下一轮量能确认...",
                        module=MODULE
                    )
                    continue

                # 快速确认标记
                if kline_result.get('fast'):
                    fast_trigger.append(code)

                # AI确认
                ff = fund_map.get(code) or fund_map.get(snap.get('code', ''))
                ai_result = ai_confirm_entry(stock, snap, env_desc, kline_info=kline_result, ff=ff)
                log(f"    🤖 AI: {ai_result}", module=MODULE)
                s['state'] = 'entered'
                s['ai']    = ai_result

                entered_today.append({
                    'code':        code,
                    'name':        stock.get('name', ''),
                    'ts_code':     stock.get('ts_code', normalize_code(code)),
                    'entry_price': price,
                    'stop_loss':   stop_loss,
                    'ai_result':   ai_result,
                    'kline_summary': kline_result.get('summary', ''),
                    'time':        now_bj.strftime('%H:%M:%S'),
                })

                fast_tag = "🚀 放量突破" if kline_result.get('fast') else "✅ 量能健康"
                push_wechat(
                    f"{'🚀' if kline_result.get('fast') else '✅'} 买入机会 | {stock.get('name','?')} | 低吸",
                    f"## {fast_tag} 进入入场区间\n\n"
                    f"**{stock.get('name','?')}**({code}) 现价:{price:.2f}\n"
                    f"入场区间:{entry_low}-{entry_high} | 止损:{stop_loss}\n"
                    f"📊 {kline_result.get('summary','')}\n\n"
                    f"---\n## 🤖 AI确认\n{ai_result}",
                    module=MODULE
                )

                # 快速确认：发现break_up立即发推，不等整轮结束
                if kline_result.get('fast'):
                    log(f"    🚀 放量突破快速确认，无需等轮询！", module=MODULE)

            else:
                log(f"    ⏳ 现价{price:.2f}在区间上方，等待回踩...", module=MODULE)

        # 检查是否全处理完
        still_active = sum(1 for s in status_map.values() if s['state'] == 'watching')
        if still_active > 0:
            log(f"  {still_active}只等待中，{POLL_INTERVAL//60}分钟后下一轮...", module=MODULE)
            time.sleep(POLL_INTERVAL)
        else:
            break

    # 5. 收工统计
    entered_c  = [s for s in status_map.values() if s['state'] == 'entered']
    skipped_c  = [s for s in status_map.values() if s['state'] == 'skipped']
    breached_c = [s for s in status_map.values() if s['state'] == 'breached']
    waiting_c  = [s for s in status_map.values() if s['state'] == 'watching']

    log(f"\n📊 结果: 入场{len(entered_c)} 跳过{len(skipped_c)} "
        f"破位{len(breached_c)} 未到{len(waiting_c)}", module=MODULE)

    # 6. 写入pick记录（格式与V6.2-H完全兼容）
    record = {
        'date':              today,
        'strategy':          'V10_dip_buy',
        'env_score':         env_score,
        'env_desc':          env_desc,
        'hunter_candidates': candidates,
        'confirm_result': {
            'entered':   entered_today,
            'skipped':   [s['candidate']['code'] for s in skipped_c],
            'breached':  [s['candidate']['code'] for s in breached_c],
            'waiting':   [s['candidate']['code'] for s in waiting_c],
            'timestamp': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        },
        'decision': {
            'picks': [{
                'ts_code':       e['ts_code'],
                'name':          e['name'],
                'action':        'BUY',
                'entry_price':   e['entry_price'],
                'stop_loss':     e['stop_loss'],
                'ai_result':     e.get('ai_result', ''),
                'kline_summary': e.get('kline_summary', ''),
                'source':        'V10_dip_confirm',
            } for e in entered_today]
        }
    }

    pick_file = os.path.join(TRACK_PATH, f'pick_{today}.json')
    safe_json_save(pick_file, record)
    log(f"💾 pick记录已保存: {pick_file}", module=MODULE)

    # 7. 最终推送
    now_str = datetime.datetime.now().strftime('%H:%M')
    lines   = [f"## 📊 Confirm V10 收工 ({now_str})", f"大盘:{env_score}分 {env_desc}\n"]
    if entered_today:
        lines.append(f"### ✅ 入场 ({len(entered_today)}笔)")
        for e in entered_today:
            lines.append(f"- **{e['name']}** 买入:{e['entry_price']:.2f} "
                         f"止损:{e['stop_loss']} @{e['time']}")
            if e.get('kline_summary'):
                lines.append(f"  📊 {e['kline_summary']}")
    else:
        lines.append("### 今日无入场机会")
        if skipped_c:
            lines.append(f"⏭️ 涨太多跳过: {', '.join(s['candidate'].get('name','') for s in skipped_c)}")
        if waiting_c:
            lines.append(f"⏳ 未等到: {', '.join(s['candidate'].get('name','') for s in waiting_c)}")

    push_wechat(f"📊 Confirm V10 收工 | {len(entered_today)}笔入场",
                "\n".join(lines), module=MODULE)

    log("=" * 60, module=MODULE)
    log("✅ [Confirm V10] 完成", module=MODULE)
    log("=" * 60, module=MODULE)


if __name__ == "__main__":
    try:
        run_confirm_v10()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Confirm V10 异常退出", e, MODULE)
        import traceback; traceback.print_exc()
