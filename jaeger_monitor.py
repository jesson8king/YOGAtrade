import re
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔬 Jaeger Monitor V2-H — 盘中监控（加固版）
============================================================
运行时机：11:25 午盘体检 / 14:50 尾盘决策
功能：读持仓标的 → 拉实时行情 → AI诊断 → 推送操作指令

加固改动（对比原版）：
  D1-FIX  删除硬编码 RELAY_URL/SCT_KEY/GEMINI_KEY/OUTPUT_PATH
          push_wechat/get_realtime/call_gemini 全走 jaeger_core 封装
  D2-FIX  pick 文件读取支持双格式：
          · scanner 写: {picks:[...], env_score, env_desc}
          · confirm 写: {confirm_result:{entered:[]}, decision:{picks:[]}}
  D3-FIX  env_today 路径走 OUTPUT_PATH（从 jaeger_core 取），
          同时兼容 .txt key=value 和新 .json 两种格式
  +       pick 文件读写全走 safe_json_load / safe_json_save
  +       relay 快照走 relay_get_snapshots（熔断+重试）
  +       relay code 带 sh/sz 前缀时自动 strip 后匹配
============================================================
"""

import os
import json
import datetime

try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

# ── 加固层 ────────────────────────────────────────────────
try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, OUTPUT_PATH,
        log, log_error,
        push_wechat, call_ai_chain,
        safe_json_save, safe_json_load,
        relay_get_snapshots, normalize_code, get_config,
        get_today_str,
    )
    CORE_OK = True
except ImportError:
    CORE_OK = False
    _base = os.environ.get('YOGA_BASE_PATH',
              '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
    BASE_PATH   = _base
    TRACK_PATH  = os.path.join(_base, 'track')
    OUTPUT_PATH = os.path.join(_base, 'output')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ''))
    def push_wechat(title, content, **kw): pass
    def call_ai_chain(prompt, **kw): return None
    def safe_json_save(fpath, data, **kw):
        os.makedirs(os.path.dirname(fpath) or '.', exist_ok=True)
        with open(fpath, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(fpath, default=None):
        try:
            with open(fpath, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return default
    def relay_get_snapshots(codes, **kw): return []
    def normalize_code(c): return c
    def get_config(key, default=None): return default
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')

MODULE = 'Monitor'


# ─────────────────────────────────────────────────────────
# 工具：读 env_today（兼容 .txt key=value 和 .json）
# ─────────────────────────────────────────────────────────

def _load_env_today() -> tuple:
    """
    返回 (env_score: int, env_desc: str)。
    优先读 env_today.json（新格式），降级读 env_today.txt（旧格式）。
    两者都不存在时返回安全默认值。
    """
    os.makedirs(OUTPUT_PATH, exist_ok=True)

    # 1. 新格式 JSON
    json_path = os.path.join(OUTPUT_PATH, 'env_today.json')
    data = safe_json_load(json_path, None)
    if data and isinstance(data, dict):
        return int(data.get('env_score', 50)), str(data.get('env_desc', '大盘数据缺失'))

    # 2. 旧格式 key=value TXT
    txt_path = os.path.join(OUTPUT_PATH, 'env_today.txt')
    if os.path.exists(txt_path):
        try:
            score, desc = 50, '大盘数据缺失'
            with open(txt_path, 'r', encoding='utf-8') as f:
                for line in f:
                    if line.startswith('env_score_int='):
                        score = int(line.strip().split('=', 1)[1])
                    elif line.startswith('env_score=') and score == 50:
                        try: score = int(float(line.strip().split('=', 1)[1]))
                        except ValueError: pass
                    elif line.startswith('env_desc='):
                        desc = line.strip().split('=', 1)[1]
            return score, desc
        except Exception as e:
            log_error("env_today.txt 读取失败", e, MODULE)

    return 50, "大盘数据缺失"


# ─────────────────────────────────────────────────────────
# 工具：从 pick 文件读取监控列表
# ─────────────────────────────────────────────────────────

def _load_pick_record(today: str) -> dict:
    """安全读取 pick_YYYYMMDD.json，返回原始 dict 或 {}。"""
    pick_file = os.path.join(TRACK_PATH, f'pick_{today}.json')
    return safe_json_load(pick_file, {})



def safe_float(val, default=0.0):
    """安全转换价格字段，兼容 '6.00-6.10'、'6.46+ (前高阻力)' 等格式。"""
    if val is None or val == '':
        return default
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r'[0-9]+\.?[0-9]*', str(val))
    return float(m.group()) if m else default


def get_watch_list(today: str) -> tuple:
    """
    返回 (watch_list: list[dict], mode: str)。
    mode: CONFIRMED | AI_BUY | SCANNER | OBSERVE | EMPTY

    pick 文件来源有两种，字段不同：
      scanner 写:  根级 picks[{ts_code, name, composite_score, pct_chg, industry, entry_price}]
      confirm 写:  confirm_result.entered[{ts_code, name, entry_price, stop_loss, code}]
                   + decision.picks[{ts_code, name, action, entry_price, stop_loss}]
    """
    record = _load_pick_record(today)
    if not record:
        return [], "NO_PICK"

    # ── 优先级1：confirm_result.entered（加固版 confirm 写入格式）──
    entered = record.get('confirm_result', {}).get('entered', [])
    if entered:
        watch = []
        for e in entered:
            ts = e.get('ts_code') or (normalize_code(e.get('code', '')) if e.get('code') else '')
            if not ts:
                continue
            watch.append({
                'ts_code':      ts,
                'name':         e.get('name', ''),
                'actual_entry': float(str(e.get('entry_price', 0) or 0).split('-')[0].strip() or 0),
                'stop_loss':    safe_float(e.get('stop_loss', 0)),
                'target':       safe_float(e.get('target', 0)),
                'source':       'CONFIRMED_V62',
            })
        if watch:
            return watch, "CONFIRMED"

    # ── 优先级2：decision.picks（confirm 写的 BUY 决策，或 scanner 通过 pipeline 写的）──
    decision_picks = record.get('decision', {}).get('picks', [])
    buy_picks = [p for p in decision_picks if p.get('action') == 'BUY']
    if buy_picks:
        watch = [{
            'ts_code':      p.get('ts_code', ''),
            'name':         p.get('name', ''),
            'actual_entry': float(str(p.get('entry_price', 0) or 0).split('-')[0].strip() or 0),
            'stop_loss':    safe_float(p.get('stop_loss', 0)),
            'target':       safe_float(p.get('target', 0)),
            'source':       'AI_BUY',
        } for p in buy_picks if p.get('ts_code')]
        if watch:
            return watch, "AI_BUY"

    # ── 优先级3：根级 picks（scanner 09:25 直接写入格式）──
    scanner_picks = record.get('picks', [])
    if scanner_picks:
        watch = [{
            'ts_code':      p.get('ts_code', ''),
            'name':         p.get('name', ''),
            'actual_entry': float(str(p.get('entry_price', 0) or 0).split('-')[0].strip() or 0),
            'stop_loss':    0.0,
            'target':       0.0,
            'source':       'SCANNER',
        } for p in scanner_picks[:5] if p.get('ts_code')]
        if watch:
            return watch, "SCANNER"

    # ── 兜底：直接读 positions.json 持仓 ──
    pos_file = os.path.join(TRACK_PATH, 'positions.json')
    if os.path.exists(pos_file):
        try:
            with open(pos_file) as f:
                pdata = json.load(f)
            positions = pdata.get('positions', [])
            if positions:
                watch = []
                for p in positions:
                    ts = p.get('ts_code', '')
                    if not ts:
                        continue
                    watch.append({
                        'ts_code':      ts,
                        'name':         p.get('name', ''),
                        'actual_entry': float(p.get('buy_price', 0) or 0),
                        'stop_loss':    float(p.get('stop_loss', 0) or 0),
                        'target':       float(p.get('target', 0) or 0),
                        'source':       'POSITIONS',
                    })
                # FOCUS-INJECT: 将 AI Focus Top10 合并到监控列表
                try:
                    import os as _os
                    _focus_file = _os.path.join(TRACK_PATH, "ai_focus.json")
                    if _os.path.exists(_focus_file):
                        with open(_focus_file) as _ff:
                            _fdata = json.load(_ff)
                        _fstocks = _fdata.get("stocks", [])
                        _existing = set(w.get("ts_code","") for w in watch)
                        for _fs in _fstocks:
                            _tc = _fs.get("ts_code", "")
                            if _tc and _tc not in _existing:
                                watch.append({
                                    "ts_code":      _tc,
                                    "name":         _fs.get("name", ""),
                                    "actual_entry": 0,
                                    "stop_loss":    0,
                                    "target":       0,
                                    "source":       f"AI-Focus#{_fs.get('rank',0)}",
                                })
                                _existing.add(_tc)
                        if _fstocks:
                            log(f"[Monitor] AI Focus {len(_fstocks)} 只已合并到监控列表", module="Monitor")
                except Exception as _e:
                    pass  # 不影响主流程

                if watch:
                    return watch, "CONFIRMED"
        except Exception as e:
            log(f"[Monitor] positions.json 读取失败: {e}", module=MODULE)

    return [], "EMPTY"


# ─────────────────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────────────────

def _session_name() -> tuple:
    """返回 (中文名, tag)"""
    h = datetime.datetime.now().hour
    return ("午盘", "MIDDAY") if h < 12 else ("尾盘", "CLOSE")


# ─── V11 共振调度器（非侵入式接入，异常不影响 Monitor 主逻辑）───────────
def _run_resonance_tick():
    try:
        import importlib, sys
        mod_name = 'jaeger_resonance'
        if mod_name in sys.modules:
            mod = sys.modules[mod_name]
        else:
            mod = importlib.import_module(mod_name)
        # 每次调用复用同一实例（利用模块级缓存）
        if not hasattr(mod, '_global_dispatcher'):
            mod._global_dispatcher = mod.ResonanceDispatcher(test_mode=False)
        mod._global_dispatcher.tick()
    except Exception as _e:
        try:
            from jaeger_core import log_error
            log_error('ResonanceDispatcher 调用失败', _e, 'Monitor')
        except Exception:
            pass

def run_monitor():
    session_cn, session_tag = _session_name()
    today = get_today_str()

    log("=" * 60, module=MODULE)
    log(f"🔬 [Monitor] {session_cn}体检 | {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        module=MODULE)
    log("=" * 60, module=MODULE)

    # 1. 加载监控列表
    watch_list, mode = get_watch_list(today)
    if not watch_list:
        log(f"⚠️ 无监控标的（mode={mode}）", module=MODULE)
        push_wechat(f"⚠️ {session_cn}监控 | 无标的",
                    f"pick_{today}.json 无可用数据（{mode}）", module=MODULE)
        return

    mode_desc = {
        'CONFIRMED': '✅已确认持仓',
        'AI_BUY':    '🎯AI推荐（待确认）',
        'SCANNER':   '📡Scanner候选（观察）',
        'OBSERVE':   '👀纯观察',
    }
    log(f"📋 模式: {mode_desc.get(mode, mode)} | {len(watch_list)}只", module=MODULE)
    for w in watch_list:
        log(f"   {w['name']}({w['ts_code']}) entry:{w['actual_entry']} sl:{w['stop_loss']}",
            module=MODULE)

    # 2. 拉实时行情（relay_get_snapshots 带熔断+重试）
    # relay 返回的 code 可能带 sh/sz 前缀，统一用 6 位数字 key 建立 snap_map
    code6_list = [ts['ts_code'].split('.')[0] for ts in watch_list]

    snaps = relay_get_snapshots(code6_list, module=MODULE)
    if not snaps:
        log("❌ 行情获取失败", module=MODULE)
        push_wechat(f"⚠️ {session_cn}监控 | 行情不可用",
                    "Relay 无法获取实时数据，请检查中继服务", module=MODULE)
        return

    # 建立 snap_map：同时兼容带前缀（sh000001）和纯数字（000001）
    snap_map: dict = {}
    for s in snaps:
        raw = s.get('code', '')
        key = raw[2:] if raw.startswith(('sh', 'sz')) else raw
        snap_map[key] = s
        snap_map[raw] = s  # 同时保留原始 key

    # 3. 逐票分析
    monitor_data = []
    for w in watch_list:
        code6 = w['ts_code'].split('.')[0]
        snap  = snap_map.get(code6, {})
        if not snap:
            log(f"  ⚠️ {w['name']}({code6}) 无行情快照", module=MODULE)
            continue

        price     = float(snap.get('price', 0) or 0)
        open_p    = float(snap.get('open', 0) or 0)
        pre_close = float(snap.get('pre_close', 0) or 0)
        high      = float(snap.get('high', 0) or 0)
        low       = float(snap.get('low', 0) or 0)
        volume    = float(snap.get('volume', 0) or 0)
        amount    = float(snap.get('amount', 0) or 0)
        turnover  = float(snap.get('turnover_rate', 0) or 0)

        if pre_close <= 0 or price <= 0:
            log(f"  ⚠️ {w['name']}({code6}) 价格异常 price={price} pre={pre_close}", module=MODULE)
            continue

        pct_chg   = (price - pre_close) / pre_close * 100
        from_open = (price - open_p)    / open_p    * 100 if open_p > 0 else 0
        from_high = (price - high)      / high      * 100 if high   > 0 else 0
        from_low  = (price - low)       / low       * 100 if low    > 0 else 0
        amplitude = (high - low)        / pre_close * 100

        # 持仓浮盈（仅 CONFIRMED 模式有 actual_entry）
        ae  = w.get('actual_entry', 0)
        sl  = w.get('stop_loss', 0)
        tgt = w.get('target', 0)
        pnl_pct   = (price - ae) / ae * 100 if ae > 0 else 0
        sl_dist   = (price - sl) / sl * 100 if sl > 0 else 0

        info = {
            'name':         w['name'],
            'ts_code':      w['ts_code'],
            'source':       w['source'],
            'price':        price,
            'open':         open_p,
            'pre_close':    pre_close,
            'high':         high,
            'low':          low,
            'pct_chg':      round(pct_chg, 2),
            'from_open':    round(from_open, 2),
            'from_high':    round(from_high, 2),
            'from_low':     round(from_low, 2),
            'amplitude':    round(amplitude, 2),
            'turnover':     round(turnover, 2),
            'amount_wan':   round(amount, 0),
            'actual_entry': ae,
            'stop_loss':    sl,
            'target':       tgt,
            'pnl_pct':      round(pnl_pct, 2),
            'sl_dist':      round(sl_dist, 2),
        }
        monitor_data.append(info)

        emoji = "🟢" if pct_chg > 0 else "🔴"
        pnl_str = f" | 浮盈:{pnl_pct:+.2f}%" if ae > 0 else ""
        log(f"  {emoji} {w['name']}({code6}) 现价:{price:.2f} "
            f"涨跌:{pct_chg:+.2f}%{pnl_str} 换手:{turnover:.1f}%", module=MODULE)

    if not monitor_data:
        log("❌ 无有效行情数据", module=MODULE)
        return

    # 4. 读大盘环境
    env_score, env_desc = _load_env_today()
    log(f"🌡️ 大盘环境: {env_score}/100 — {env_desc}", module=MODULE)

    # 5. 情报上下文
    intel_ctx = ""
    if INTEL_OK:
        try:
            intel_ctx = yoga_loader.get_intel_context(max_chars=800) or ""
            if intel_ctx:
                intel_ctx = f"\n\n## 情报参考\n{intel_ctx}"
        except Exception:
            pass

    # 6. 组织 AI prompt
    stock_text = ""
    for m in monitor_data:
        # V11.3: 区分 AI Focus 标的
        _src = m['source']
        if 'AI-Focus' in str(_src) or _src == 'ai_focus':
            src_tag = f'[🎯AI精选Top10]'
        else:
            src_tag = {
                'CONFIRMED_V62': '[已买入持仓]',
                'POSITIONS':     '[已买入持仓]',
                'AI_BUY':        '[AI推荐未入场]',
                'SCANNER':       '[Scanner候选]',
            }.get(_src, '[纯观察]')

        entry_line = ""
        if m['actual_entry'] > 0:
            entry_line = (
                f"  入场价:{m['actual_entry']:.2f} | "
                f"当前盈亏:{m['pnl_pct']:+.2f}% | "
                f"止损:{m['stop_loss']}(距{m['sl_dist']:+.1f}%) | "
                f"目标:{m['target']}\n"
            )

        stock_text += (
            f"\n{m['name']}({m['ts_code']}) {src_tag}\n"
            f"  现价:{m['price']:.2f} | 涨跌:{m['pct_chg']:+.2f}% | "
            f"较开盘:{m['from_open']:+.2f}%\n"
            f"  最高:{m['high']:.2f} 最低:{m['low']:.2f} 振幅:{m['amplitude']:.1f}%\n"
            f"  较最高:{m['from_high']:+.2f}% 较最低:{m['from_low']:+.2f}%\n"
            f"  换手:{m['turnover']:.1f}% 成交额:{m['amount_wan']:.0f}万\n"
            f"{entry_line}"
        )

    if session_tag == "MIDDAY":
        time_ctx    = "现在是上午收盘前（11:25），下午还有一个半小时交易。"
        action_ctx  = (
            "对每只票给出指令:\n"
            "- 已买入: 持仓/减半/清仓 + 理由\n"
            "- 未入场: 下午开盘是否还有介入机会？什么价位？\n"
            "- 纯观察: 值得继续跟踪吗？"
        )
    else:
        time_ctx    = "现在是尾盘（14:50），距收盘仅10分钟。"
        action_ctx  = (
            "对每只票给出最终指令:\n"
            "- 已买入: 继续持仓过夜/尾盘清仓 + 理由（关键！）\n"
            "- 未入场: 是否尾盘建仓？博T+1收益？\n"
            "- 纯观察: 明天是否值得关注？\n\n"
            "重点: 判断明天（T+1）还能不能涨3%+，决定是否持仓过夜。"
        )

    prompt = (
        f"你是短线操盘手。风格: 低吸T+1/T+2出3%+。{intel_ctx}\n\n"
        f"{time_ctx}\n大盘环境: {env_desc}（{env_score}分）\n\n"
        f"以下是监控标的的实时数据:{stock_text}\n\n"
        f"{action_ctx}\n\n"
        "输出极简，每只票2-3句话，像交易笔记。"
    )

    log("🤖 AI诊断中...", module=MODULE)
    ai_result = call_ai_chain(prompt, module=MODULE, timeout=120)
    if ai_result:
        log(f"🤖 AI: {ai_result[:200]}...", module=MODULE)

    # 7. 生成推送内容
    now_str = datetime.datetime.now().strftime('%H:%M')
    lines = [f"## 🔬 {session_cn}体检 ({now_str})", f"大盘:{env_score}分 {env_desc}\n"]

    for m in monitor_data:
        emoji   = "🟢" if m['pct_chg'] > 0 else "🔴"
        _src2 = m['source']
        if 'AI-Focus' in str(_src2) or _src2 == 'ai_focus':
            src_tag = '🎯Top10'
        else:
            src_tag = {
                'CONFIRMED_V62': '📌持仓',
                'POSITIONS':     '📌持仓',
                'AI_BUY':        '🎯推荐',
                'SCANNER':       '📡候选',
            }.get(_src2, '👀观察')

        pnl_str = f" 浮盈:{m['pnl_pct']:+.2f}%" if m['actual_entry'] > 0 else ""
        lines.append(
            f"\n{emoji} **{m['name']}** {src_tag}\n"
            f"现价:{m['price']:.2f} | {m['pct_chg']:+.2f}%{pnl_str} | "
            f"振幅:{m['amplitude']:.1f}% | 换手:{m['turnover']:.1f}%"
        )

    if ai_result:
        lines.append(f"\n---\n## 🤖 AI指令\n{ai_result}")

    push_text = "\n".join(lines)
    if monitor_data:
        first = monitor_data[0]
        push_wechat(
            f"🔬 {session_cn} | {first['name']} {first['pct_chg']:+.1f}%",
            push_text,
            module=MODULE
        )

    # 8. 追加写回 pick 文件（原子保存，不覆盖全量）
    today_record = _load_pick_record(today)
    if today_record:
        today_record[f'monitor_{session_tag.lower()}'] = {
            'timestamp': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'data':      monitor_data,
            'ai_result': ai_result or '',
        }
        pick_file = os.path.join(TRACK_PATH, f'pick_{today}.json')
        safe_json_save(pick_file, today_record)
        log(f"💾 已追加写回 {pick_file}", module=MODULE)

    log("=" * 60, module=MODULE)
    log(f"✅ [Monitor] {session_cn}体检完成", module=MODULE)
    log("=" * 60, module=MODULE)
    # V11: 共振调度器
    _run_resonance_tick()


if __name__ == "__main__":
    try:
        run_monitor()
    except KeyboardInterrupt:
        log("⏹️ 用户中断", module=MODULE)
    except Exception as e:
        log_error("Monitor 异常退出", e, MODULE)
        import traceback; traceback.print_exc()


