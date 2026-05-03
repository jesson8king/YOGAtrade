#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 jaeger_hot_money.py  —  龙虎榜游资接力追踪 (S4)
YOGA V9.0 新增工具库
============================================================

## 核心逻辑
A股龙虎榜是唯一公开的机构行为数据源。同一批游资席位
在退出某只股票后，往往1~3日内进入同主题的下一只目标，
这是量化可检测的"接力棒传递"模式。

## 三步分析框架

Step 1: 席位分类（SCS 接力特征分）
  SCS = (不同股票数 / 总出现次数) × (净买入场次 / 总出现次数) × 100
  SCS > 60 → "接力型"游资（广泛买入多只不同股票）
  SCS < 30 → "坐庄型"（集中反复出现在同一股，排除）

Step 2: 接力信号识别
  接力型席位 近5日卖出股票X 且 今日买入股票Y
  + X 与 Y 属于同一行业（trend_continuation）
  → 股票Y 进入接力候选池

Step 3: 候选股验证（供 Hunter / Confluence 消费）
  relay 主力净流入 > 300万 + LDS > 58%（主动买入）
  OR 当日封板（被动确认）

## 数据源
  top_list.csv   → exalter(席位), net_amount(净买额),
                   reason(原因), buy/sell_amount
  basic_cache.csv → industry（行业归类）
  relay 实时     → main_net, buy_vol, sell_vol（盘中确认）

## 对外接口
  analyze_hot_money(output_dir=None) -> dict
  get_relay_candidates(output_dir=None) -> list
  enrich_hunter_with_hotmoney(df) -> df  (Hunter专用)

## 输出文件
  track/hotmoney_seats_{date}.json    （席位分类结果）
  track/hotmoney_relay_{date}.json    （接力候选池）
  track/hotmoney_confirmed_{date}.json （已确认信号）
============================================================
"""

import os
import json
import time
import datetime
from collections import defaultdict

import pandas as pd

try:
    from jaeger_core import (
        TRACK_PATH, log, log_error,
        safe_json_save, safe_json_load, get_today_str,
        push_wechat, relay_get_fund_flows,
        safe_tushare_call
    )
    CORE_OK = True
except ImportError:
    TRACK_PATH = os.path.join(os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'), 'track')
    def log(msg, **kw): print(f"[HotMoney] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): print(f"❌ {msg}: {exc}", flush=True)
    def safe_json_save(fp, d, **kw):
        os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)
        with open(fp + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(fp + '.tmp', fp)
        return True
    def safe_json_load(fp, d=None):
        try:
            with open(fp, encoding='utf-8') as f: return json.load(f)
        except: return d
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): pass
    def relay_get_fund_flows(c, **kw): return {}
    def safe_tushare_call(fn, **kw): return pd.DataFrame()

try:
    from jaeger_data_guard import load_basic_cache
    GUARD_OK = True
except ImportError:
    GUARD_OK = False
    def load_basic_cache(): return pd.DataFrame()

MODULE = 'HotMoney'

# ── 策略参数 ──────────────────────────────────────────────
try:
    _tuned = safe_json_load(
        os.path.join(TRACK_PATH, 'tuned_params.json'), {}
    ).get('hot_money', {})
except Exception:
    _tuned = {}

ANALYSIS_DAYS    = _tuned.get('ANALYSIS_DAYS',   30)   # 席位分析窗口（日）
SCS_RELAY_MIN    = _tuned.get('SCS_RELAY_MIN',   60)   # 接力型席位 SCS 阈值
MIN_APPEARANCES  = _tuned.get('MIN_APPEARANCES',  3)   # 席位最少出现次数
RELAY_WINDOW     = _tuned.get('RELAY_WINDOW',     5)   # 接力有效期（交易日）
CONFIRM_NET_MIN  = _tuned.get('CONFIRM_NET_MIN', 300)  # relay 主力净流入确认阈值（万）
CONFIRM_LDS_MIN  = _tuned.get('CONFIRM_LDS_MIN', 58)   # LDS 确认阈值（%）


# ══════════════════════════════════════════════════════════
# Step 1: 加载龙虎榜数据
# ══════════════════════════════════════════════════════════

def _load_top_list(n_days: int = ANALYSIS_DAYS) -> pd.DataFrame:
    """
    加载近 n_days 日龙虎榜数据，优先读取预热缓存。
    字段：ts_code, trade_date, exalter(席位名), net_amount,
          buy_amount, sell_amount, reason, side(buy/sell)
    """
    import glob as _glob, json as _json

    CACHE_DIR = os.path.join(TRACK_PATH, 's4_toplist_cache')
    frames = []

    # 优先从预热缓存读取
    if os.path.isdir(CACHE_DIR):
        cache_files = sorted(_glob.glob(os.path.join(CACHE_DIR, '*.json')), reverse=True)[:n_days]
        _cf_total = len(cache_files)
        log(f"  读取缓存: {_cf_total}天数据...", module=MODULE)
        for _cf_i, cf in enumerate(cache_files, 1):
            if _cf_i % 10 == 0 or _cf_i == _cf_total:
                log(f"  缓存读取 {_cf_i}/{_cf_total} | 已加载:{len(frames)}天", module=MODULE)
            try:
                with open(cf, 'r') as f:
                    d = _json.load(f)
                td = d.get('trade_date', '')
                inst = d.get('top_inst', [])
                top  = d.get('top_list', [])
                # 用 top_inst 构建席位数据（含 exalter）
                if inst:
                    inst_df = pd.DataFrame(inst)
                    inst_df['trade_date'] = td
                    # net_buy → net_amount 统一字段名
                    if 'net_buy' in inst_df.columns and 'net_amount' not in inst_df.columns:
                        inst_df['net_amount'] = inst_df['net_buy']
                    # 补充 reason 字段（从 top_list 合并）
                    if top:
                        top_df = pd.DataFrame(top)[['ts_code','reason']].drop_duplicates('ts_code')
                        inst_df = pd.merge(inst_df, top_df, on='ts_code', how='left')
                    frames.append(inst_df)
            except Exception as e:
                log(f"  ⚠️ 读取缓存{cf}: {e}", module=MODULE)

    # 缓存不足时补充 API 拉取
    if len(frames) < n_days // 2:
        log(f"  缓存不足，补充API拉取...", module=MODULE)
        d = datetime.datetime.now()
        count = 0
        cached_dates = set()
        for cf in _glob.glob(os.path.join(CACHE_DIR, '*.json')):
            cached_dates.add(os.path.basename(cf).replace('.json',''))
        while count < n_days:
            if d.weekday() < 5:
                td = d.strftime('%Y%m%d')
                if td not in cached_dates:
                    try:
                        df = safe_tushare_call(
                            'top_list', desc=f'龙虎榜{td}', module=MODULE,
                            trade_date=td,
                            fields='ts_code,trade_date,exalter,net_amount,buy_amount,sell_amount,reason'
                        )
                        if df is not None and not df.empty:
                            df['trade_date'] = td
                            frames.append(df)
                        time.sleep(0.25)
                    except Exception as e:
                        log(f"  ⚠️ 龙虎榜{td} Tushare失败: {e}", module=MODULE)
                        # BUG-1 FIX: Tushare超时后，降级East Money直接爬取
                        try:
                            import akshare as ak
                            em_df = ak.stock_lhb_detail_em(
                                start_date=td[:4]+'-'+td[4:6]+'-'+td[6:],
                                end_date=td[:4]+'-'+td[4:6]+'-'+td[6:]
                            )
                            if em_df is not None and not em_df.empty:
                                # 标准化字段名以匹配Tushare格式
                                col_map = {
                                    '代码': 'ts_code', '名称': 'name',
                                    '营业部名称': 'exalter',
                                    '买入额': 'buy_amount', '卖出额': 'sell_amount',
                                    '上榜原因': 'reason'
                                }
                                em_df = em_df.rename(columns={k:v for k,v in col_map.items() if k in em_df.columns})
                                if 'ts_code' in em_df.columns:
                                    # 补充.SH/.SZ后缀
                                    em_df['ts_code'] = em_df['ts_code'].apply(
                                        lambda x: f"{x}.SH" if str(x).startswith('6') else f"{x}.SZ"
                                    )
                                em_df['trade_date'] = td
                                if 'buy_amount' in em_df.columns and 'sell_amount' in em_df.columns:
                                    em_df['net_amount'] = em_df['buy_amount'].fillna(0) - em_df['sell_amount'].fillna(0)
                                frames.append(em_df)
                                log(f"  ✅ 龙虎榜{td} East Money降级成功: {len(em_df)}条", module=MODULE)
                        except Exception as e2:
                            log(f"  ⚠️ 龙虎榜{td} East Money也失败: {e2}", module=MODULE)
                count += 1
            d -= datetime.timedelta(days=1)

    if not frames:
        return pd.DataFrame()

    result = pd.concat(frames, ignore_index=True)
    for col in ['net_amount', 'buy_amount', 'sell_amount']:
        if col in result.columns:
            result[col] = pd.to_numeric(result[col], errors='coerce').fillna(0)
    return result


def _load_top_list_local(output_dir: str) -> pd.DataFrame:
    """从本地 transport 下载目录读取 top_list.csv（Mac端使用）"""
    import glob as _glob
    pattern = os.path.join(output_dir, '*', 'top_list.csv')
    files = sorted(_glob.glob(pattern), reverse=True)
    if not files:
        pattern2 = os.path.join(output_dir, 'top_list.csv')
        files = _glob.glob(pattern2)
    if not files:
        return pd.DataFrame()
    try:
        df = pd.read_csv(files[0])
        for col in ['net_amount', 'buy_amount', 'sell_amount']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0)
        return df
    except Exception as e:
        log(f"  ⚠️ 本地top_list读取失败: {e}", module=MODULE)
        return pd.DataFrame()


# ══════════════════════════════════════════════════════════
# Step 2: 席位分类（SCS 接力特征分）
# ══════════════════════════════════════════════════════════

def _classify_seats(top_df: pd.DataFrame) -> dict:
    """
    计算每个营业部席位的 SCS 接力特征分。

    SCS = (不同股票数 / 总出现次数) × (净买入场次 / 总出现次数) × 100

    Returns:
        {
          exalter: {
            scs, appearances, unique_stocks, net_buy_count,
            seat_type: 'relay'|'dealer'|'neutral',
            recent_buys: [ts_code, ...],   # 近5日净买入股票
            recent_sells: [ts_code, ...],  # 近5日净卖出股票
          }
        }
    """
    if top_df.empty or 'exalter' not in top_df.columns:
        return {}

    seats = {}
    today_dt = datetime.datetime.now()
    cutoff_5d = (today_dt - datetime.timedelta(days=8)).strftime('%Y%m%d')  # 约5交易日

    for exalter, grp in top_df.groupby('exalter'):
        if not exalter or str(exalter) == 'nan':
            continue

        appearances   = len(grp)
        unique_stocks = grp['ts_code'].nunique()
        net_buy_count = int((grp['net_amount'] > 0).sum())

        if appearances < MIN_APPEARANCES:
            continue

        diversity  = unique_stocks / appearances       # 越高=越分散=接力型
        buy_ratio  = net_buy_count / appearances       # 越高=净买倾向
        scs        = round(diversity * buy_ratio * 100, 1)

        # 近5日行为
        recent = grp[grp['trade_date'] >= cutoff_5d]
        recent_buys  = recent[recent['net_amount'] > 0]['ts_code'].tolist()
        recent_sells = recent[recent['net_amount'] < 0]['ts_code'].tolist()

        if scs >= SCS_RELAY_MIN:
            seat_type = 'relay'      # 接力型游资
        elif scs < 30:
            seat_type = 'dealer'     # 坐庄型
        else:
            seat_type = 'neutral'

        seats[str(exalter)] = {
            'scs':           scs,
            'appearances':   appearances,
            'unique_stocks': unique_stocks,
            'net_buy_count': net_buy_count,
            'seat_type':     seat_type,
            'recent_buys':   list(set(recent_buys)),
            'recent_sells':  list(set(recent_sells)),
        }

    log(f"  席位分析: 总{len(seats)}个 | "
        f"接力型{sum(1 for s in seats.values() if s['seat_type']=='relay')}个 | "
        f"坐庄型{sum(1 for s in seats.values() if s['seat_type']=='dealer')}个",
        module=MODULE)
    return seats


# ══════════════════════════════════════════════════════════
# Step 3: 接力信号识别
# ══════════════════════════════════════════════════════════

def _detect_relay_signals(
    seats: dict,
    top_df: pd.DataFrame,
    basic_df: pd.DataFrame,
) -> list:
    """
    检测接力信号：接力型席位 近期卖X 且 今日/近日买Y，且X与Y同行业。

    Returns: list of relay_candidate dicts
    """
    if not seats or top_df.empty:
        return []

    today      = get_today_str()
    cutoff_3d  = (datetime.datetime.now() - datetime.timedelta(days=5)).strftime('%Y%m%d')

    # 构建行业映射
    industry_map = {}
    if not basic_df.empty and 'industry' in basic_df.columns:
        industry_map = dict(zip(basic_df['ts_code'], basic_df['industry']))

    # 今日龙虎榜买入记录
    today_buys_df = top_df[
        (top_df['trade_date'] >= cutoff_3d) &
        (top_df['net_amount'] > 0)
    ]

    relay_signals = {}  # ts_code -> signal_dict

    for exalter, seat in seats.items():
        if seat['seat_type'] != 'relay':
            continue

        recent_sells  = set(seat['recent_sells'])
        recent_buys   = set(seat['recent_buys'])
        if not recent_sells or not recent_buys:
            continue

        # 今日/近期 新增买入（不在卖出列表里的）
        new_buys = recent_buys - recent_sells

        for buy_code in new_buys:
            buy_ind = industry_map.get(buy_code, '')

            # 检查卖出股票是否有同行业的（接力传导）
            for sell_code in recent_sells:
                if sell_code == buy_code:
                    continue
                sell_ind = industry_map.get(sell_code, '')
                if not buy_ind or not sell_ind:
                    continue
                if buy_ind != sell_ind:
                    continue

                # 命中：同行业接力
                if buy_code not in relay_signals:
                    relay_signals[buy_code] = {
                        'ts_code':       buy_code,
                        'industry':      buy_ind,
                        'relay_seats':   [],
                        'from_stocks':   [],
                        'relay_score':   50.0,
                    }

                relay_signals[buy_code]['relay_seats'].append(exalter)
                relay_signals[buy_code]['from_stocks'].append(sell_code)
                relay_signals[buy_code]['relay_score'] += seat['scs'] * 0.3

    # 去重、排序
    results = []
    for ts_code, sig in relay_signals.items():
        sig['relay_seats']  = list(set(sig['relay_seats']))
        sig['from_stocks']  = list(set(sig['from_stocks']))
        sig['relay_score']  = round(min(100, sig['relay_score']), 1)
        sig['n_relay_seats'] = len(sig['relay_seats'])

        # 追加名称
        if not basic_df.empty:
            row = basic_df[basic_df['ts_code'] == ts_code]
            sig['name'] = str(row.iloc[0].get('name', ts_code[:6])) if not row.empty else ts_code[:6]
        else:
            sig['name'] = ts_code[:6]

        results.append(sig)

    results.sort(key=lambda x: (-x['n_relay_seats'], -x['relay_score']))
    return results


# ══════════════════════════════════════════════════════════
# Step 4: relay 实时确认
# ══════════════════════════════════════════════════════════

def _confirm_with_relay(candidates: list) -> list:
    """
    用 relay 实时资金流确认接力候选（盘中确认逻辑）。
    主力净流入 > CONFIRM_NET_MIN 万 且 LDS > CONFIRM_LDS_MIN%
    """
    if not candidates:
        return []

    codes6 = [c['ts_code'].split('.')[0] for c in candidates]
    flows  = relay_get_fund_flows(codes6, module=MODULE)

    confirmed = []
    for c in candidates:
        code6    = c['ts_code'].split('.')[0]
        flow     = flows.get(code6, {})
        main_net = float(flow.get('main_net', 0) or 0)
        buy_vol  = float(flow.get('buy_vol', 0) or 0)
        sell_vol = float(flow.get('sell_vol', 0) or 0)
        total    = buy_vol + sell_vol
        lds      = buy_vol / total * 100 if total > 0 else 50.0

        c['main_net']     = round(main_net, 0)
        c['lds_pct']      = round(lds, 1)
        c['relay_confirmed'] = (main_net >= CONFIRM_NET_MIN and lds >= CONFIRM_LDS_MIN)

        if c['relay_confirmed']:
            c['relay_score'] = min(100, c['relay_score'] + 12)

        confirmed.append(c)

    return confirmed


# ══════════════════════════════════════════════════════════
# 主入口：完整分析
# ══════════════════════════════════════════════════════════

def analyze_hot_money(output_dir: str = None) -> dict:
    """
    完整龙虎榜游资分析：席位分类 → 接力识别 → relay确认 → 保存推送。
    每日盘后（16:30后）运行，作为 pipeline phase_close 的钩子。

    Args:
        output_dir: 本地CSV目录（Mac端），None则走 Tushare API

    Returns:
        {
          seats: {...},           # 席位分类结果
          relay_candidates: [...], # 接力候选池
          confirmed: [...],       # relay已确认
          date: today,
        }
    """
    log("=" * 55, module=MODULE)
    log(f"🎯 HotMoney 龙虎榜游资接力分析", module=MODULE)
    log(f"⏰ {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", module=MODULE)

    today = get_today_str()

    # ── Regime 过滤 ──────────────────────────────────────────
    regime_data = safe_json_load(os.path.join(TRACK_PATH, 'regime.json'), {})
    regime = regime_data.get('regime', 'OSCILLATION')
    if regime in ('BEAR_STRONG', 'PANIC'):
        log(f"🚫 体制 {regime}，停止运行", module=MODULE)
        return {}

    # ── 加载数据 ─────────────────────────────────────────────
    basic_df = load_basic_cache()

    if output_dir and os.path.isdir(output_dir):
        log(f"  数据模式: 本地CSV {output_dir}", module=MODULE)
        top_df = _load_top_list_local(output_dir)
    else:
        log(f"  数据模式: Tushare API（近{ANALYSIS_DAYS}日）", module=MODULE)
        top_df = _load_top_list(ANALYSIS_DAYS)

    if top_df.empty:
        log("⚠️ 龙虎榜数据为空，退出", module=MODULE)
        return {}

    log(f"  龙虎榜记录: {len(top_df)}条 / {top_df['trade_date'].nunique()}日", module=MODULE)

    # ── 席位分类 ─────────────────────────────────────────────
    seats = _classify_seats(top_df)
    if not seats:
        log("  无有效席位数据", module=MODULE)
        return {}

    # ── 接力信号识别 ─────────────────────────────────────────
    relay_candidates = _detect_relay_signals(seats, top_df, basic_df)
    log(f"  接力候选: {len(relay_candidates)}只", module=MODULE)

    # ── 补充今日收盘价作为 entry_price（供 Confluence/Orchestrator 使用）──
    if relay_candidates:
        try:
            _codes = ','.join(c['ts_code'] for c in relay_candidates[:20])
            _daily = safe_tushare_call(
                'daily', desc='relay收盘价', module=MODULE,
                trade_date=today, ts_code=_codes,
                fields='ts_code,close'
            )
            if _daily is not None and not _daily.empty:
                _close_map = dict(zip(_daily['ts_code'], _daily['close'].astype(float)))
                for c in relay_candidates:
                    _close = _close_map.get(c['ts_code'], 0)
                    c['close']       = _close
                    c['entry_price'] = round(_close * 1.002, 2)  # 略高于收盘价入场
                    c['stop_loss']   = round(_close * 0.95, 2)
                    c['target_price']= round(_close * 1.08, 2)
        except Exception as _ep_err:
            log(f"  ⚠️ 收盘价补充失败: {_ep_err}", module=MODULE)

    # ── relay 实时确认 ────────────────────────────────────────
    confirmed_list = _confirm_with_relay(relay_candidates[:20])
    confirmed = [c for c in confirmed_list if c.get('relay_confirmed')]
    log(f"  relay确认: {len(confirmed)}只", module=MODULE)

    # ── 保存 ─────────────────────────────────────────────────
    seats_fp = os.path.join(TRACK_PATH, f'hotmoney_seats_{today}.json')
    relay_fp = os.path.join(TRACK_PATH, f'hotmoney_relay_{today}.json')
    conf_fp  = os.path.join(TRACK_PATH, f'hotmoney_confirmed_{today}.json')

    safe_json_save(seats_fp, {
        'date': today, 'count': len(seats), 'seats': seats
    })
    safe_json_save(relay_fp, {
        'date': today, 'count': len(relay_candidates),
        'picks': relay_candidates[:20]
    })
    safe_json_save(conf_fp, {
        'date': today, 'count': len(confirmed), 'picks': confirmed
    })
    # Confluence 读取用的标准 latest 链接
    safe_json_save(os.path.join(TRACK_PATH, 'hotmoney_relay_latest.json'), {
        'date': today, 'count': len(relay_candidates),
        'picks': relay_candidates[:20]
    })

    log(f"✅ 保存完成: {seats_fp}", module=MODULE)

    # ── 推送 ─────────────────────────────────────────────────
    _push_result(confirmed[:5], relay_candidates[:8], regime)

    return {
        'seats':             seats,
        'relay_candidates':  relay_candidates,
        'confirmed':         confirmed,
        'date':              today,
    }


# ══════════════════════════════════════════════════════════
# 对外接口（供其他策略调用）
# ══════════════════════════════════════════════════════════

def get_relay_candidates(output_dir: str = None) -> list:
    """
    获取当日接力候选池（从缓存或实时计算）。
    供 Hunter 次日关注池 和 Confluence 信号源使用。
    """
    today = get_today_str()
    cached = safe_json_load(
        os.path.join(TRACK_PATH, 'hotmoney_relay_latest.json'), None
    )
    if cached and cached.get('date') == today:
        return cached.get('picks', [])
    # 缓存未命中，触发分析
    result = analyze_hot_money(output_dir)
    return result.get('relay_candidates', [])


def enrich_hunter_with_hotmoney(df: pd.DataFrame) -> pd.DataFrame:
    """
    给 Hunter 候选 DataFrame 追加游资接力加分。
    追加列：hotmoney_score（0~20），hotmoney_tag
    """
    if df.empty:
        return df

    relay_list = get_relay_candidates()
    relay_map  = {r['ts_code']: r for r in relay_list}

    code_col = 'ts_code' if 'ts_code' in df.columns else 'code'
    df = df.copy()

    def _score(ts_code):
        c = str(ts_code)
        if '.' not in c:
            c = c + '.SZ'
        r = relay_map.get(c, {})
        if not r:
            return 0, ''
        n_seats = r.get('n_relay_seats', 0)
        score   = min(20, n_seats * 8)          # 每个接力席位+8分，最高20
        if r.get('relay_confirmed'):
            score = min(20, score + 5)
        tag = f"🎯游资接力({n_seats}席)"
        return score, tag

    scores_tags = df[code_col].apply(_score)
    df['hotmoney_score'] = [st[0] for st in scores_tags]
    df['hotmoney_tag']   = [st[1] for st in scores_tags]
    return df


def get_industry_hot_sectors(n: int = 5) -> list:
    """
    从接力候选池统计近期游资最活跃的行业。
    用于 Confluence 的板块热度补充（弥补 sector_strength 粒度不足）。
    Returns: [(industry, count), ...]
    """
    relay_list = get_relay_candidates()
    if not relay_list:
        return []
    from collections import Counter
    inds = [r.get('industry', '') for r in relay_list if r.get('industry')]
    return Counter(inds).most_common(n)


# ══════════════════════════════════════════════════════════
# 推送
# ══════════════════════════════════════════════════════════

def _push_result(confirmed: list, candidates: list, regime: str):
    lines = []

    if confirmed:
        lines.append("## ⚡ relay已确认（可重点关注）")
        for c in confirmed[:3]:
            seats_str = "、".join(c.get('relay_seats', [])[:2])
            lines.append(
                f"**{c['name']}** ({c['ts_code']}) 行业:{c['industry']}\n"
                f"接力席位: {seats_str}\n"
                f"来源股: {' '.join(c.get('from_stocks', [])[:2])}\n"
                f"主力净:{c.get('main_net', 0):+.0f}万 LDS={c.get('lds_pct', 0):.1f}%\n"
                f"接力分:{c['relay_score']}"
            )

    if candidates:
        lines.append("\n## 📋 候选池（待次日确认）")
        for c in candidates[:5]:
            lines.append(
                f"• **{c['name']}** {c['industry']} "
                f"({c['n_relay_seats']}席) 接力分:{c['relay_score']}"
            )

    hot_sectors = get_industry_hot_sectors(3)
    if hot_sectors:
        sec_str = " | ".join([f"{ind}({cnt}只)" for ind, cnt in hot_sectors])
        lines.append(f"\n🔥 游资热点行业: {sec_str}")

    body = "\n\n".join(lines) if lines else "今日无接力信号"
    push_wechat(
        f"🎯 HotMoney [{len(confirmed)}确认/{len(candidates)}候选] "
        f"| {datetime.datetime.now().strftime('%H:%M')}",
        f"## 体制: {regime}\n\n" + body,
        module=MODULE
    )


# ══════════════════════════════════════════════════════════
# 入口
# ══════════════════════════════════════════════════════════

if __name__ == '__main__':
    import traceback
    try:
        result = analyze_hot_money()
        log(f"\n🏆 分析完成:")
        log(f"  接力候选: {len(result.get('relay_candidates', []))}只")
        log(f"  已确认:   {len(result.get('confirmed', []))}只")
        for c in result.get('confirmed', [])[:3]:
            log(f"  ✅ {c['name']}({c['ts_code']}) "
                f"行业:{c['industry']} 席位:{c['n_relay_seats']}个 "
                f"分:{c['relay_score']}")
    except KeyboardInterrupt:
        log("⏹️ 用户中断")
    except Exception as e:
        log_error("HotMoney 异常退出", e)
        traceback.print_exc()
