#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔥 S7 催化剂猎手 — strategy_s7_catalyst.py
============================================================
YOGA V12.4 新增 Scanner
逻辑: 热门板块龙头 + 异常量价 + 市值过滤 → 短线 T+1/T+2 候选
数据源: AKShare block_flow + Tushare daily/daily_basic
============================================================
"""

import os, sys, json, time
import tushare as ts
import pandas as pd
from datetime import datetime, timedelta

BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TRACK_PATH = os.path.join(BASE_PATH, 'track')
sys.path.insert(0, BASE_PATH)

# 导入配置
with open(os.path.join(BASE_PATH, 'config.json')) as f:
    _cfg = json.load(f)
TUSHARE_TOKEN = _cfg['tushare_token']
TUSHARE_URL = _cfg['tushare_url']

# 导入板块轮动
try:
    import jaeger_sector_rotation
    SECTOR_OK = True
except ImportError:
    SECTOR_OK = False

# 安全API调用
def _safe_fetch(func, desc, **kwargs):
    for attempt in range(3):
        try:
            df = func(**kwargs)
            if df is not None and not df.empty:
                return df
        except Exception as e:
            if attempt < 2:
                time.sleep(1)
    return pd.DataFrame()


def _init_tushare():
    ts.set_token(TUSHARE_TOKEN)
    pro = ts.pro_api(TUSHARE_TOKEN)
    # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = TUSHARE_URL
    return pro


def _build_name_code_map(pro) -> dict:
    """构建 股票名→ts_code 映射表"""
    df = _safe_fetch(pro.stock_basic, "股票列表",
                     exchange='', list_status='L',
                     fields='ts_code,name,industry,market,is_hs')
    if df.empty:
        return {}
    return {row['name']: row['ts_code'] for _, row in df.iterrows()}, df


def scan_catalyst_candidates():
    """
    S7 催化剂猎手主扫描
    返回候选列表
    """
    print("🔥 [S7] 催化剂猎手启动...")

    # V12.7: Regime 环境感知
    import json as _j7
    _regime_path = os.path.join(os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'), 'regime_today.json')
    _regime_data = {}
    try:
        if os.path.exists(_regime_path):
            _regime_data = _j7.load(open(_regime_path))
    except: pass
    _regime_type = _regime_data.get('regime', 'OSCILLATION')
    _ap = _regime_data.get('adaptive_params', {})
    if _regime_type in ('BEAR_STRONG', 'PANIC'):
        print(f"  🐻 [S7] Regime={_regime_type}，策略暂停")
        return []
    elif _regime_type == 'BEAR':
        print(f"  🐻 [S7] Regime=BEAR，收紧参数")

    if not SECTOR_OK:
        print("❌ [S7] jaeger_sector_rotation 不可用")
        return []

    pro = _init_tushare()
    today = datetime.now().strftime('%Y%m%d')
    end_date = today
    start_date_5d = (datetime.now() - timedelta(days=10)).strftime('%Y%m%d')
    start_date_30d = (datetime.now() - timedelta(days=50)).strftime('%Y%m%d')

    # Step 1: 获取全量板块数据（387个板块）
    print("📊 [S7] Step 1: 获取板块全量数据...")
    raw_blocks = jaeger_sector_rotation.fetch_block_flow()
    if not raw_blocks:
        print("❌ [S7] 无板块数据")
        return []

    # 转为统一格式
    hot_sectors = []
    for b in raw_blocks:
        chg = float(b.get('行业-涨跌幅', 0) or 0)
        hot_sectors.append({
            'name': b.get('行业', ''),
            'chg_pct': chg,
            'net_flow': float(b.get('净额', 0) or 0),
            'leader': b.get('领涨股', ''),
            'leader_chg': float(b.get('领涨股-涨跌幅', 0) or 0),
            'company_count': int(b.get('公司家数', 0) or 0),
        })

    # 按涨跌幅排序
    hot_sectors.sort(key=lambda x: x['chg_pct'], reverse=True)
    print(f"📊 [S7] 全量板块: {len(hot_sectors)} 个")

    # 取涨幅前15板块（过滤掉宽基指数类）
    skip_keywords = ['融资融券', '深股通', '沪股通', '同花顺', '转债', 'ETF', '指数',
                     '同花顺果', '注册制次新', '次新股', '近端次新']
    filtered_sectors = []
    for s in hot_sectors:
        name = s.get('name', '')
        if any(kw in name for kw in skip_keywords):
            continue
        chg = s.get('chg_pct', 0)
        if chg < 1.0:  # 至少涨1%
            continue
        filtered_sectors.append(s)

    # V12.4 关键改动: 分两层 — 过热层(>3%) + 升温层(1~3%)
    hot_layer = [s for s in filtered_sectors if s.get('chg_pct', 0) >= 3]
    warm_layer = [s for s in filtered_sectors if 1 <= s.get('chg_pct', 0) < 3]

    print(f"📊 [S7] 板块分层: 🔥过热层={len(hot_layer)}个 🌡️升温层={len(warm_layer)}个")
    print(f"  🔥 过热层Top5（参考方向，龙头可能已追高）:")
    for s in hot_layer[:5]:
        print(f"    {s['name']}: {s['chg_pct']:+.1f}% | 龙头:{s['leader']}({s['leader_chg']:+.1f}%)")
    print(f"  🌡️ 升温层Top10（重点！龙头可能还有空间）:")
    for s in warm_layer[:10]:
        print(f"    {s['name']}: {s['chg_pct']:+.1f}% | 龙头:{s['leader']}({s['leader_chg']:+.1f}%)")

    # 优先选升温层（空间大），再补充过热层中涨幅不大的龙头
    # 升温层龙头优先，过热层龙头如果当日涨幅<5%也纳入
    filtered_sectors = warm_layer[:15] + [s for s in hot_layer if s.get('leader_chg', 99) < 5][:5]

    # Step 2: 龙头→行业→同行业补涨扫描
    leader_names = list(set(s['leader'] for s in filtered_sectors if s.get('leader')))
    print(f"\n📊 [S7] Step 2: 龙头去重 {len(leader_names)} 只 → 查行业 → 找补涨")

    # Step 3: 获取全量股票列表（含行业）
    print("📊 [S7] Step 3: 构建行业映射...")
    result = _build_name_code_map(pro)
    if not result:
        print("❌ [S7] 无法获取股票列表")
        return []
    name_map, stock_df = result
    time.sleep(0.3)

    # 3a. 龙头→行业映射
    hot_industries = set()
    leader_to_sector = {}
    for leader_name in leader_names:
        ts_code = name_map.get(leader_name)
        if not ts_code:
            continue
        info = stock_df[stock_df['ts_code'] == ts_code]
        if not info.empty:
            ind = info.iloc[0].get('industry', '')
            if ind:
                hot_industries.add(ind)
                leader_to_sector[leader_name] = ind

    # 3b. 找到热门行业的全部股票（补涨候选池）
    if not hot_industries:
        print("❌ [S7] 无法匹配热门行业")
        return []

    print(f"📊 [S7] 热门行业: {list(hot_industries)}")
    peer_pool = stock_df[stock_df['industry'].isin(hot_industries)].copy()
    # 排除 ST / *ST
    peer_pool = peer_pool[~peer_pool['name'].str.contains('ST', na=False)]

    # V12.7: 避雷板块过滤
    try:
        import json as _j
        _sf_path = os.path.join(os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'), 'track', 'sector_filter.json')
        if os.path.exists(_sf_path):
            _sf = _j.load(open(_sf_path))
            _avoid = set(_sf.get('avoid_sectors', []))
            if _avoid and 'industry' in peer_pool.columns:
                _before = len(peer_pool)
                peer_pool = peer_pool[~peer_pool['industry'].apply(
                    lambda ind: any(_av in str(ind) or str(ind) in _av for _av in _avoid) if pd.notna(ind) else False
                )].copy()
                _removed = _before - len(peer_pool)
                if _removed > 0:
                    print(f"  🛡️ [S7] 避雷板块过滤: 移除{_removed}只")
    except Exception as _e:
        print(f"  ⚠️ [S7] 避雷过滤异常: {_e}")
    print(f"📊 [S7] 热门行业同伴股: {len(peer_pool)} 只")

    # Step 4: 批量筛选补涨候选
    print("📊 [S7] Step 4: 逐只筛选（市值/振幅/换手/涨幅）...")
    candidates = []
    checked = 0
    for _, row in peer_pool.iterrows():
        ts_code = row['ts_code']
        stock_name = row['name']
        industry = row.get('industry', '')
        checked += 1

        # 获取基本指标
        basic = _safe_fetch(pro.daily_basic, "每日指标",
                            ts_code=ts_code, start_date=start_date_5d, end_date=end_date,
                            fields='ts_code,trade_date,total_mv,circ_mv,turnover_rate,volume_ratio')
        if basic.empty:
            time.sleep(0.2)
            continue

        latest_basic = basic.sort_values('trade_date').iloc[-1]
        total_mv = float(latest_basic.get('total_mv', 0) or 0) / 10000  # 亿
        turnover = float(latest_basic.get('turnover_rate', 0) or 0)

        # 市值: 100~500亿
        if total_mv < 100 or total_mv > 500:
            time.sleep(0.15)
            continue

        # 换手率: > 1%
        # 修复4: 市值过滤（与 S1/S6 一致）
        total_mv = float(latest_basic.get('total_mv', 0) or 0) / 10000  # 万→亿
        circ_mv = float(latest_basic.get('circ_mv', 0) or 0) / 10000
        if circ_mv > 0 and circ_mv < 30:
            continue  # 流通市值 < 30亿 排除

        if turnover < 1:
            time.sleep(0.15)
            continue

        # 获取日线
        daily = _safe_fetch(pro.daily, "日线",
                            ts_code=ts_code, start_date=start_date_30d, end_date=end_date)
        if daily.empty or len(daily) < 5:
            time.sleep(0.2)
            continue

        daily = daily.sort_values('trade_date')
        latest = daily.iloc[-1]
        today_pct = float(latest.get('pct_chg', 0))

        # 当日涨幅: 跳过涨停(>9.5%)
        if today_pct > 9.5:
            time.sleep(0.15)
            continue

        # 连续涨停跳过
        last2_pct = daily.tail(2)['pct_chg'].values
        if all(float(p) >= 9.5 for p in last2_pct):
            time.sleep(0.15)
            continue

        # 近5日振幅
        recent5 = daily.tail(5)
        avg_amplitude = ((recent5['high'] - recent5['low']) / recent5['close'].shift(1).fillna(recent5['open'])).mean() * 100
        if avg_amplitude < 3:
            time.sleep(0.15)
            continue

        close = float(latest['close'])
        low5 = float(recent5['low'].min())
        ma5 = float(daily.tail(5)['close'].mean())
        ma10 = float(daily.tail(10)['close'].mean())

        entry_low = round(max(low5, close * 0.97), 2)
        entry_high = round(close * 1.01, 2)
        stop_loss = round(min(low5, ma10) * 0.98, 2)
        target = round(close * 1.04, 2)

        # 匹配板块
        matched = [s for s in filtered_sectors if name_map.get(s.get('leader','')) and
                   stock_df[stock_df['ts_code']==name_map.get(s.get('leader',''))].iloc[0].get('industry','')==industry
                   if not stock_df[stock_df['ts_code']==name_map.get(s.get('leader',''))].empty]
        best_sector = matched[0] if matched else {}
        is_leader = stock_name in leader_names

        candidates.append({
            'ts_code': ts_code,
            'name': stock_name,
            'source': 'catalyst_hunter',
            'trade_style': 'short_term',
            'sector': best_sector.get('name', industry),
            'sector_chg': best_sector.get('chg_pct', 0),
            'is_sector_leader': is_leader,
            'total_mv': round(total_mv, 1),
            'turnover_rate': round(turnover, 2),
            'avg_amplitude': round(avg_amplitude, 1),
            'industry': industry,
            'close': close,
            'pct_chg': round(today_pct, 2),
            'entry_zone': [entry_low, entry_high],
            'stop_loss': stop_loss,
            'target': target,
            'reason': f"{industry}行业热门，今日{'龙头' if is_leader else '补涨'}{today_pct:+.1f}%，"
                      f"市值{total_mv:.0f}亿，振幅{avg_amplitude:.1f}%",
        })

        time.sleep(0.2)

        # 最多检查60只（控制API调用量）
        if checked >= 60:
            break

    # 按板块涨幅排序
    candidates.sort(key=lambda x: x.get('sector_chg', 0), reverse=True)

    # 最多保留15只
    candidates = candidates[:15]

    print(f"\n✅ [S7] 筛选完成: 检查{checked}只，通过{len(candidates)}只")
    for c in candidates:
        print(f"  🎯 {c['name']}({c['ts_code']}) | {c['sector']}:{c['sector_chg']:+.1f}% | "
              f"市值{c['total_mv']}亿 | 振幅{c['avg_amplitude']}% | 换手{c['turnover_rate']}%")

    return candidates


def run_s7():
    """S7 完整运行"""
    today = datetime.now().strftime('%Y%m%d')
    candidates = scan_catalyst_candidates()

    result = {
        'date': today,
        'scanner': 'S7_CatalystHunter',
        'version': 'V12.4',
        'candidates': candidates,
        'count': len(candidates),
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }

    save_path = os.path.join(TRACK_PATH, f'catalyst_hunter_{today}.json')
    with open(save_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"💾 [S7] 已保存: {save_path}")

    return result


if __name__ == '__main__':
    run_s7()
