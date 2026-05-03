#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧩 jaeger_narrative_engine.py — AI 市场叙事推演引擎 V2.0
============================================================
核心思想:
  让 AI 纵览全局盘面数据，自主归纳"当前市场在玩什么逻辑"，
  再判断逻辑能否持续。像资深游资/研究员的盘后复盘。

V2.0 升级 — 8大数据源全接入:
  1. 板块轮动 (sector_rotation)  — 涨跌排名
  2. 涨停池增强 (AKShare)        — 换手率/封板资金/炸板次数/连板
  3. 炸板池 (AKShare)            — 情绪衰竭信号
  4. 龙虎榜 (AKShare)            — 机构vs游资席位·净买额（核心）
  5. 板块内个股分布 (AKShare)     — 扩散度量化（核心）
  6. 板块多日资金流 (AKShare)     — 资金持续性（核心）
  7. 新闻消息 (消息雷达)         — 催化事件
  8. Regime+全球联动             — 大盘环境+外围

输出:
  → track/narrative_YYYYMMDD.json
  → Brain prompt 全局视野上下文
  → 企微推送

调度: 19:10 盘后
用法:
  python3 jaeger_narrative_engine.py              # 完整运行
  python3 jaeger_narrative_engine.py --test        # 仅分析不推送
  python3 jaeger_narrative_engine.py --date 20260328
============================================================
"""

import os
import sys
import json
import time
import datetime
import traceback

BASE_PATH  = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
sys.path.insert(0, BASE_PATH)

MODULE = 'Narrative'

# ── 工具函数 ──────────────────────────────────────────────
try:
    from jaeger_core import log, safe_json_save, safe_json_load, push_wechat, call_qwen
    HAS_CORE = True
except ImportError:
    HAS_CORE = False
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def push_wechat(t, c, **kw): pass
    def call_qwen(prompt, **kw): return None

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False

# [V17.3] KPL优先数据源
KPL_MIGRATED = True  # 迁移标记
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False

def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


# ============================================================
#  1. 数据聚合层 — 8 大数据源
# ============================================================

def gather_global_context() -> str:
    """V14.3++: 全球指数 + 汇率，注入叙事推演Prompt"""
    try:
        import tushare as ts, time
        from jaeger_core import get_config
        ts.set_token(get_config('tushare_token', ''))
        pro = ts.pro_api()

        import datetime as _dt
        yesterday = (_dt.datetime.now() - _dt.timedelta(days=1)).strftime('%Y%m%d')

        lines = []

        # 全球指数
        time.sleep(0.15)
        df_g = pro.index_global(trade_date=yesterday)
        if df_g is not None and not df_g.empty:
            lines.append("全球指数(昨日):")
            for _, r in df_g.head(10).iterrows():
                name = r.get('ts_code', '')
                close = float(r.get('close', 0) or 0)
                pct = float(r.get('pct_chg', 0) or 0)
                if close > 0:
                    tag = "📈" if pct > 0 else "📉"
                    lines.append(f"  {tag} {name}: {close:.1f} ({pct:+.2f}%)")

        # 汇率
        time.sleep(0.15)
        df_fx = pro.fx_daily(ts_code='USDCNH.FXCM', start_date=yesterday)
        if df_fx is not None and not df_fx.empty:
            r = df_fx.iloc[0]
            bid_close = float(r.get('bid_close', 0) or 0)
            bid_open = float(r.get('bid_open', 0) or 0)
            if bid_open > 0:
                chg = (bid_close - bid_open) / bid_open * 100
                tag = "⬆️贬值" if chg > 0 else "⬇️升值"
                lines.append(f"\n离岸人民币: {bid_close:.4f} ({chg:+.3f}% {tag})")

        return '\n'.join(lines) if lines else ''
    except Exception as e:
        return f'全球数据获取失败: {e}'


def gather_sector_rotation(date_str: str) -> dict:
    """读取板块轮动数据（已由 jaeger_sector.py 生成）"""
    f = os.path.join(TRACK_PATH, f'sector_rotation_{date_str}.json')
    data = safe_json_load(f, {})
    if not data:
        log(f"  ⚠️ 板块轮动数据不存在: {f}", module=MODULE)
        return {}

    result = {'top_sectors': [], 'bottom_sectors': [], 'sector_count': 0}

    # V14.3++ 修复: 兼容 hot_sectors/cold_sectors 格式 + chg_pct 字段
    if isinstance(data, list):
        sectors = data
    elif data.get('hot_sectors'):
        # 新格式: jaeger_sector 产出 {hot_sectors: [...], cold_sectors: [...]}
        sectors = data.get('hot_sectors', []) + data.get('cold_sectors', [])
    else:
        sectors = data.get('sectors', data.get('items', []))
    if not sectors:
        log(f"  ⚠️ [合约校验] sector_rotation 数据为空! data.keys={list(data.keys()) if isinstance(data,dict) else 'list'}", module=MODULE)
        return result

    result['sector_count'] = len(sectors)
    # V14.3++ P1: 字段合约校验
    if sectors and isinstance(sectors[0], dict):
        expected_fields = {'name', 'chg_pct'}
        actual_fields = set(sectors[0].keys())
        if not expected_fields.issubset(actual_fields):
            alt_fields = {'change_pct', '涨跌幅', '板块名称'}
            if not alt_fields.intersection(actual_fields):
                log(f"  ⚠️ [合约校验] sector字段不匹配! 期望{expected_fields}, 实际{actual_fields}", module=MODULE)
    try:
        def _get_chg(x):
            return float(x.get('chg_pct', x.get('change_pct', x.get('涨跌幅', 0))) or 0)

        sorted_up = sorted(sectors, key=_get_chg, reverse=True)
        sorted_dn = sorted(sectors, key=_get_chg)

        for s in sorted_up[:15]:
            name = s.get('name', s.get('板块名称', ''))
            chg = _get_chg(s)
            leader = s.get('leader', s.get('龙头', ''))
            flow = s.get('net_flow', s.get('主力净流入', 0))
            result['top_sectors'].append({
                'name': name, 'change_pct': chg,
                'leader': leader, 'net_flow': flow,
            })

        for s in sorted_dn[:10]:
            name = s.get('name', s.get('板块名称', ''))
            chg = _get_chg(s)
            result['bottom_sectors'].append({'name': name, 'change_pct': chg})
    except Exception as e:
        log(f"  ⚠️ 板块数据解析异常: {e}", module=MODULE)

    return result


def gather_limit_up_data(date_str: str) -> dict:
    """
    V2.0 增强：获取涨停池+炸板池
    新增字段：换手率/封板资金/炸板次数/首次封板时间
    """
    result = {
        'limit_up_count': 0,
        'limit_down_count': 0,
        'broken_board_count': 0,    # V2.0 炸板家数
        'max_board_height': 0,
        'continuous_board_stocks': [],
        'first_board_stocks': [],
        'broken_board_stocks': [],  # V2.0 炸板票列表
    }

    # [V17.3] KPL涨停表现优先（含涨停原因——主线判断硬证据）
    _kpl_zt_ok = False
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            _zt_perf = _kpl.get_limitup_performance()
            if _zt_perf and _zt_perf.get('list') and len(_zt_perf['list']) > 0:
                _kpl_zt_ok = True
                kpl_list = _zt_perf['list']
                result['limit_up_count'] = len(kpl_list)
                
                # 🔥 涨停原因词频统计 → 自动识别主线
                reason_freq = {}
                for item in kpl_list:
                    if not isinstance(item, list) or len(item) < 2:
                        continue
                    code = str(item[0])
                    name = str(item[1]) if len(item) > 1 else ''
                    
                    # 解析字段(KPL DailyLimitPerformance字段顺序可能变化)
                    boards = 1
                    seal_money = 0
                    first_time = ''
                    reason = ''
                    industry = ''
                    turnover = 0
                    
                    for idx, val in enumerate(item[2:], 2):
                        val_str = str(val) if val else ''
                        # 涨停原因通常含中文关键词且带顿号
                        if '、' in val_str and len(val_str) > 4 and idx < 20:
                            reason = val_str
                        # 时间格式 HH:MM:SS
                        elif ':' in val_str and len(val_str) <= 8 and val_str.replace(':', '').isdigit():
                            first_time = val_str
                        # 板块名/行业
                        elif isinstance(val, str) and len(val) > 1 and '、' not in val and not val.replace('.','').replace('-','').isdigit():
                            if not industry:
                                industry = val
                    
                    # 连板数: 通常是列表中一个小整数
                    for idx in range(len(item)-1, max(len(item)-5, 1), -1):
                        if isinstance(item[idx], int) and 1 <= item[idx] <= 30:
                            boards = item[idx]
                            break
                    
                    # 封单金额: 通常是一个大数字(>100万)
                    for val in item[2:]:
                        if isinstance(val, (int, float)) and val > 1e6:
                            seal_money = val
                            break
                    
                    # 涨停原因词频
                    if reason:
                        for word in reason.split('、'):
                            word = word.strip()
                            if word and len(word) > 1:
                                reason_freq[word] = reason_freq.get(word, 0) + 1
                    
                    stock_info = {
                        'name': name, 'code': code,
                        'boards': boards,
                        'mv': 0,
                        'industry': industry,
                        'turnover': turnover,
                        'seal_money': round(seal_money / 1e8, 1) if seal_money > 0 else 0,
                        'first_time': first_time,
                        'bomb_count': 0,
                        'reason': reason,  # 🔥 新增: 涨停原因
                    }
                    
                    if boards >= 2:
                        result['continuous_board_stocks'].append(stock_info)
                    elif boards == 1:
                        if len(result['first_board_stocks']) < 15:
                            result['first_board_stocks'].append(stock_info)
                
                result['continuous_board_stocks'].sort(key=lambda x: x['boards'], reverse=True)
                if result['continuous_board_stocks']:
                    result['max_board_height'] = result['continuous_board_stocks'][0]['boards']
                
                # 🔥 涨停原因词频 Top5
                result['top_reasons'] = sorted(reason_freq.items(), key=lambda x: -x[1])[:10]
                
                log(f"  🔥 [KPL] 涨停: {result['limit_up_count']}家 | 最高连板: {result['max_board_height']}板 | 涨停原因Top3: {result['top_reasons'][:3]}", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ [KPL] 涨停表现失败: {e}, 降级AKShare", module=MODULE)
    
    # [V17.3] KPL炸板优先
    _kpl_zb_ok = False
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            _zb = _kpl.get_zhaban_realtime()
            if _zb and _zb.get('list') and len(_zb['list']) > 0:
                _kpl_zb_ok = True
                zb_list = _zb['list']
                result['broken_board_count'] = len(zb_list)
                for item in zb_list[:10]:
                    if isinstance(item, list) and len(item) >= 2:
                        result['broken_board_stocks'].append({
                            'name': str(item[1]) if len(item) > 1 else '',
                            'code': str(item[0]),
                            'change_pct': float(item[3]) if len(item) > 3 and item[3] else 0,
                        })
                log(f"  🔥 [KPL] 炸板: {result['broken_board_count']}家", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ [KPL] 炸板数据失败: {e}", module=MODULE)
    
    # AKShare降级路径
    if not _kpl_zt_ok and not HAS_AK:
        return result
    
    # 涨停池（增强版）— AKShare路径 (KPL已获取时跳过)
    # 涨停池（增强版）
    try:
        df_zt = None
        if not _kpl_zt_ok and HAS_AK:
            df_zt = ak.stock_zt_pool_em(date=date_str)
        if df_zt is not None and not df_zt.empty:
            result['limit_up_count'] = len(df_zt)

            for _, row in df_zt.iterrows():
                boards = int(row.get('连板数', 1) or 1)
                name = str(row.get('名称', ''))
                code = str(row.get('代码', ''))
                mv = float(row.get('流通市值', 0) or 0) / 1e8
                industry = str(row.get('所属行业', ''))
                turnover = float(row.get('换手率', 0) or 0)
                seal_money = float(row.get('封板资金', 0) or 0) / 1e8
                first_time = str(row.get('首次封板时间', ''))
                bomb_count = int(row.get('炸板次数', 0) or 0)

                stock_info = {
                    'name': name, 'code': code,
                    'boards': boards, 'mv': round(mv, 1),
                    'industry': industry,
                    'turnover': round(turnover, 1),          # V2.0 换手率
                    'seal_money': round(seal_money, 1),      # V2.0 封板资金(亿)
                    'first_time': first_time,                # V2.0 首次封板时间
                    'bomb_count': bomb_count,                # V2.0 炸板次数
                }

                if boards >= 2:
                    result['continuous_board_stocks'].append(stock_info)
                elif boards == 1:
                    if len(result['first_board_stocks']) < 15:
                        result['first_board_stocks'].append(stock_info)

            result['continuous_board_stocks'].sort(key=lambda x: x['boards'], reverse=True)
            if result['continuous_board_stocks']:
                result['max_board_height'] = result['continuous_board_stocks'][0]['boards']

            log(f"  📊 涨停: {result['limit_up_count']}家 | 最高连板: {result['max_board_height']}板", module=MODULE)
        time.sleep(0.3)
    except Exception as e:
        log(f"  ⚠️ 涨停池: {e}", module=MODULE)

    # 跌停池 (AKShare独有，KPL无等价)
    try:
        df_dt = ak.stock_zt_pool_dtgc_em(date=date_str)
        if df_dt is not None and not df_dt.empty:
            result['limit_down_count'] = len(df_dt)
        time.sleep(0.3)
    except Exception as e:
        log(f"  ⚠️ 跌停池: {e}", module=MODULE)

    # V2.0 炸板池 —— 情绪衰竭的直接信号
    # V2.0 炸板池
    try:
        df_zb = None
        if not _kpl_zb_ok and HAS_AK:
            df_zb = ak.stock_zt_pool_zbgc_em(date=date_str)
        if df_zb is not None and not df_zb.empty:
            result['broken_board_count'] = len(df_zb)
            for _, row in df_zb.head(10).iterrows():
                result['broken_board_stocks'].append({
                    'name': str(row.get('名称', '')),
                    'code': str(row.get('代码', '')),
                    'change_pct': float(row.get('涨跌幅', 0) or 0),
                })
            log(f"  💥 炸板: {result['broken_board_count']}家", module=MODULE)
        time.sleep(0.3)
    except Exception as e:
        log(f"  ⚠️ 炸板池: {e}", module=MODULE)

    return result


def gather_lhb_data(date_str: str) -> dict:
    """
    V2.0 新增：龙虎榜数据 — 判断机构vs游资的核心
    注意：龙虎榜有T+1延迟，当天19:10运行时通常拿不到当天数据，
    自动回退查找最近3个交易日的数据。
    """
    result = {
        'lhb_stocks': [],          # 上榜股列表
        'institutional_buys': [],  # 机构净买入的票
        'total_stocks': 0,
        'actual_date': '',         # 实际获取到的日期
    }

    # [V17.3] KPL龙虎榜优先(实时,非T+1延迟)
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            _dtb = _kpl.get_dragon_tiger_realtime()
            if _dtb and _dtb.get('list') and len(_dtb['list']) > 0:
                result['total_stocks'] = len(_dtb['list'])
                result['actual_date'] = date_str
                for item in _dtb['list']:
                    if isinstance(item, list) and len(item) >= 4:
                        stock = {
                            'name': str(item[1]) if len(item) > 1 else '',
                            'code': str(item[0]),
                            'change_pct': float(item[2]) if len(item) > 2 and item[2] else 0,
                            'net_buy': float(item[3]) / 1e8 if len(item) > 3 and item[3] else 0,
                            'turnover': float(item[4]) if len(item) > 4 and item[4] else 0,
                            'reason': str(item[5]) if len(item) > 5 else '',
                            'inst_buy_count': 0, 'inst_sell_count': 0, 'inst_net': 0,
                        }
                        result['lhb_stocks'].append(stock)
                log(f"  🔥 [KPL] 龙虎榜: {result['total_stocks']}只 (实时)", module=MODULE)
                return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 龙虎榜失败: {e}, 降级AKShare", module=MODULE)
    
    if not HAS_AK:
        return result

    # 自动回退查找最近可用的龙虎榜数据（T+1延迟）
    check_dates = [date_str]
    dt = datetime.datetime.strptime(date_str, '%Y%m%d')
    for i in range(1, 4):
        prev = dt - datetime.timedelta(days=i)
        if prev.weekday() < 5:  # 跳过周末
            check_dates.append(prev.strftime('%Y%m%d'))

    df = None
    actual_date = date_str
    for d in check_dates:
        try:
            df = ak.stock_lhb_detail_em(start_date=d, end_date=d)
            if df is not None and not df.empty:
                actual_date = d
                if d != date_str:
                    log(f"  ℹ️ 龙虎榜T+1: 当日无数据，使用{d}的数据", module=MODULE)
                break
        except:
            pass
        time.sleep(0.3)

    # 龙虎榜总览
    try:
        if df is not None and not df.empty:
            result['total_stocks'] = len(df)
            for _, row in df.iterrows():
                result['lhb_stocks'].append({
                    'name': str(row.get('名称', '')),
                    'code': str(row.get('代码', '')),
                    'change_pct': float(row.get('涨跌幅', 0) or 0),
                    'net_buy': float(row.get('龙虎榜净买额', 0) or 0) / 1e8,
                    'buy_amount': float(row.get('龙虎榜买入额', 0) or 0) / 1e8,
                    'sell_amount': float(row.get('龙虎榜卖出额', 0) or 0) / 1e8,
                    'turnover': float(row.get('换手率', 0) or 0),
                    'reason': str(row.get('上榜原因', ''))[:30],
                })
            log(f"  📋 龙虎榜: {result['total_stocks']}只上榜", module=MODULE)
        time.sleep(0.5)
    except Exception as e:
        log(f"  ⚠️ 龙虎榜总览: {e}", module=MODULE)

    # 机构买卖统计 —— 判断"机构在买还是游资在买"（使用同样的回退日期）
    try:
        df_inst = ak.stock_lhb_jgmmtj_em(start_date=actual_date, end_date=actual_date)
        if df_inst is not None and not df_inst.empty:
            for _, row in df_inst.iterrows():
                result['institutional_buys'].append({
                    'name': str(row.get('名称', '')),
                    'code': str(row.get('代码', '')),
                    'change_pct': float(row.get('涨跌幅', 0) or 0),
                    'inst_buy_count': int(row.get('买方机构数', 0) or 0),
                    'inst_sell_count': int(row.get('卖方机构数', 0) or 0),
                    'inst_buy_amount': float(row.get('机构买入总额', 0) or 0) / 1e8,
                    'inst_sell_amount': float(row.get('机构卖出总额', 0) or 0) / 1e8,
                    'inst_net': float(row.get('机构买入净额', 0) or 0) / 1e8,
                    'turnover': float(row.get('换手率', 0) or 0),
                })
            log(f"  🏛️ 机构买卖: {len(result['institutional_buys'])}只有机构参与", module=MODULE)
        time.sleep(0.5)
    except Exception as e:
        log(f"  ⚠️ 机构买卖: {e}", module=MODULE)

    result['actual_date'] = actual_date
    return result


def gather_sector_diffusion(top_sectors: list) -> dict:
    """
    V2.0 新增：板块内个股涨跌分布 — 量化资金扩散度
    对涨幅前5的板块，查一遍成份股的涨跌分布
    V20.1: 增加 Relay 降级路径，避免东财反爬导致全部失败
    """
    result = {}
    if not top_sectors:
        return result

    ak_fail_count = 0

    for sector in top_sectors[:5]:  # 只查前5个热门板块
        sector_name = sector.get('name', '')
        if not sector_name:
            continue

        # 路径1: 本地 AkShare 直连
        if HAS_AK and ak_fail_count < 2:  # 连续失败2次后不再尝试
            try:
                df = ak.stock_board_industry_cons_em(symbol=sector_name)
                if df is not None and not df.empty and '涨跌幅' in df.columns:
                    total = len(df)
                    up_count = int((df['涨跌幅'] > 0).sum())
                    down_count = int((df['涨跌幅'] < 0).sum())
                    zt_count = int((df['涨跌幅'] >= 9.5).sum())  # 近似涨停
                    dt_count = int((df['涨跌幅'] <= -9.5).sum())
                    avg_chg = float(df['涨跌幅'].mean())
                    median_chg = float(df['涨跌幅'].median())

                    result[sector_name] = {
                        'total': total,
                        'up_count': up_count,
                        'down_count': down_count,
                        'zt_count': zt_count,
                        'dt_count': dt_count,
                        'up_ratio': round(up_count / total * 100, 1) if total > 0 else 0,
                        'avg_change': round(avg_chg, 2),
                        'median_change': round(median_chg, 2),
                    }
                    log(f"  🔍 {sector_name}: {total}只 | 涨{up_count}/跌{down_count}/涨停{zt_count} | 涨率{result[sector_name]['up_ratio']}%", module=MODULE)
                    ak_fail_count = 0  # 重置失败计数
                    time.sleep(0.5)
                    continue
            except Exception as e:
                ak_fail_count += 1
                log(f"  ⚠️ {sector_name}扩散度(AK): {str(e)[:60]}", module=MODULE)

        # 路径2: Relay block_flow 降级（用板块涨幅+家数估算扩散度）
        try:
            import requests as _req
            from jaeger_core import get_config
            relay_url = get_config('relay_url', 'http://127.0.0.1:5088')
            resp = _req.get(f"{relay_url}/api/akshare/block_flow",
                            params={'sector': 'industry', 'top': 50}, timeout=10)
            if resp.status_code == 200:
                data = resp.json().get('data', [])
                for item in data:
                    name = item.get('行业', '')
                    if name == sector_name:
                        total = int(item.get('公司家数', 0) or 0)
                        chg = float(item.get('行业-涨跌幅', 0) or 0)
                        # 用板块涨幅估算涨跌比例（经验公式）
                        est_up_ratio = min(max(50 + chg * 10, 10), 95)
                        est_up = int(total * est_up_ratio / 100)
                        result[sector_name] = {
                            'total': total,
                            'up_count': est_up,
                            'down_count': total - est_up,
                            'zt_count': 0,  # Relay无此数据
                            'dt_count': 0,
                            'up_ratio': round(est_up_ratio, 1),
                            'avg_change': round(chg, 2),
                            'median_change': round(chg * 0.8, 2),  # 估算
                            '_source': 'relay_estimate',
                        }
                        log(f"  🔄 {sector_name}(Relay估算): {total}只 | 涨率≈{est_up_ratio:.0f}%", module=MODULE)
                        break
        except Exception as e2:
            log(f"  ⚠️ {sector_name}扩散度(Relay): {str(e2)[:60]}", module=MODULE)

    return result


def gather_sector_fund_history(top_sectors: list) -> dict:
    """
    V2.0 新增：板块多日资金流向 — 判断资金持续性
    对涨幅前5的板块，查最近5天主力净流入趋势
    V20.1: 增加 Relay 降级路径
    """
    result = {}
    if not top_sectors:
        return result

    ak_fail_count = 0

    for sector in top_sectors[:5]:
        sector_name = sector.get('name', '')
        if not sector_name:
            continue

        # 路径1: 本地 AkShare 直连
        if HAS_AK and ak_fail_count < 2:
            try:
                df = ak.stock_sector_fund_flow_hist(symbol=sector_name)
                if df is not None and not df.empty:
                    # 取最近5天
                    recent = df.head(5)
                    days = []
                    for _, row in recent.iterrows():
                        days.append({
                            'date': str(row.get('日期', ''))[:10],
                            'net_flow': round(float(row.get('主力净流入-净额', 0) or 0) / 1e8, 2),
                            'net_pct': float(row.get('主力净流入-净占比', 0) or 0),
                        })

                    # 判断趋势：连续流入/连续流出/交替
                    flows = [d['net_flow'] for d in days]
                    consecutive_in = all(f > 0 for f in flows[:3]) if len(flows) >= 3 else False
                    consecutive_out = all(f < 0 for f in flows[:3]) if len(flows) >= 3 else False

                    result[sector_name] = {
                        'recent_days': days,
                        'trend': '连续流入' if consecutive_in else '连续流出' if consecutive_out else '交替波动',
                        'total_5d': round(sum(flows), 2),
                    }
                    log(f"  📈 {sector_name} 5日资金: {result[sector_name]['total_5d']}亿 ({result[sector_name]['trend']})", module=MODULE)
                    ak_fail_count = 0
                    time.sleep(0.5)
                    continue
            except Exception as e:
                ak_fail_count += 1
                log(f"  ⚠️ {sector_name}资金史(AK): {str(e)[:60]}", module=MODULE)

        # 路径2: Relay block_flow 降级（仅当日数据，标注来源）
        try:
            import requests as _req
            from jaeger_core import get_config
            relay_url = get_config('relay_url', 'http://127.0.0.1:5088')
            resp = _req.get(f"{relay_url}/api/akshare/block_flow",
                            params={'sector': 'industry', 'top': 50}, timeout=10)
            if resp.status_code == 200:
                data = resp.json().get('data', [])
                for item in data:
                    name = item.get('行业', '')
                    if name == sector_name:
                        import datetime as _dt
                        today = _dt.datetime.now().strftime('%Y-%m-%d')
                        net_flow = round(float(item.get('净额', 0) or 0), 2)
                        result[sector_name] = {
                            'recent_days': [{'date': today, 'net_flow': net_flow, 'net_pct': 0}],
                            'trend': '仅当日数据(Relay)',
                            'total_5d': net_flow,
                            '_source': 'relay_today_only',
                        }
                        log(f"  🔄 {sector_name}(Relay当日): 净流入{net_flow}亿", module=MODULE)
                        break
        except Exception as e2:
            log(f"  ⚠️ {sector_name}资金史(Relay): {str(e2)[:60]}", module=MODULE)

    return result



# ── P4.1: 社媒情绪采集（微博热搜+雪球热榜）────────────────────

def gather_social_sentiment() -> dict:
    """
    P4.1: 采集社交媒体/舆情情绪面数据
    数据源（VPS 已验证可达）:
    - 新浪财经热榜: 散户最关注的 20 条财经新闻
    出错不影响主流程，返回空 dict
    """
    result = {
        'weibo_hot': [],       # 新浪财经热榜（替代微博，VPS可达）
        'xueqiu_hot': [],      # 预留
        'social_sentiment': '', # 综合情绪描述
    }

    import requests as _req
    import re as _re

    # 新浪财经热榜 — 散户最关注的财经新闻
    try:
        today_str = datetime.datetime.now().strftime('%Y%m%d')
        resp = _req.get(
            f'https://top.finance.sina.com.cn/ws/GetTopDataList.php'
            f'?top_type=day&top_cat=finance_0_suda&top_time={today_str}'
            f'&top_show_num=20&top_order=DESC&js_var=all',
            headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'},
            timeout=10,
        )
        if resp.status_code == 200 and len(resp.text) > 50:
            import json as _json
            match = _re.search(r'var all = (.*?);', resp.text, _re.DOTALL)
            if match:
                data = _json.loads(match.group(1))
                items = data.get('data', [])
                finance_kw = ['股', '基金', '涨', '跌', 'A股', '牛市', '熊市', '利率',
                              '降息', '央行', '房价', '经济', '通胀', '贸易', '关税',
                              '芯片', '新能源', '电池', '光伏', '半导体', '汽车',
                              '医药', '白酒', '石油', '黄金', '期货', '人民币',
                              '美联储', 'GDP', '制造业', '消费', '出口', '进口',
                              '科技', '稀土', '锂', '军工', '航天', 'AI', '市场',
                              '资金', '板块', '概念', '上市', '退市', '茅台',
                              '分红', '回购', '减持', '增持', '融资', '债',
                              '特朗普', '关税', '伊朗', '石油', '战争']
                for item in items:
                    title = item.get('title', '')[:60]
                    hot = int(item.get('pageviews', item.get('total', 0)) or 0)
                    is_finance = any(kw in title for kw in finance_kw)
                    result['weibo_hot'].append({
                        'word': title,
                        'hot': hot,
                        'label': '财经' if is_finance else '社会',
                    })
                log(f"  📱 新浪财经热榜: {len(items)}条, 财经相关{sum(1 for w in result['weibo_hot'] if w['label']=='财经')}条", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ 新浪热榜采集失败(不影响主流程): {e}", module=MODULE)

    # 综合情绪判断
    finance_count = sum(1 for w in result['weibo_hot'] if w.get('label') == '财经')
    total_count = len(result['weibo_hot'])
    if finance_count > 8:
        result['social_sentiment'] = f"财经关注度极高({finance_count}/{total_count}条为财经话题)"
    elif finance_count > 4:
        result['social_sentiment'] = f"财经关注度较高({finance_count}/{total_count}条为财经话题)"
    elif total_count > 0:
        result['social_sentiment'] = f"财经关注度一般({finance_count}/{total_count}条为财经话题)"
    else:
        result['social_sentiment'] = "社媒数据不可用"

    return result


def gather_news_data(date_str: str) -> list:
    """读取新闻消息"""
    for pattern in [f'news_brief_{date_str}.json', f'news_sentiment_{date_str}.json']:
        f = os.path.join(TRACK_PATH, pattern)
        data = safe_json_load(f, None)
        if data:
            items = data if isinstance(data, list) else data.get('items', data.get('briefs', []))
            if items:
                log(f"  📰 新闻: {len(items)}条 (from {pattern})", module=MODULE)
                return [{'title': item.get('title', '')[:60],
                         'intensity': item.get('intensity', item.get('level', 'LOW')),
                         'source': item.get('source', '')}
                        for item in items[:30]]
    return []


def gather_regime_data(date_str: str) -> dict:
    """读取 Regime 状态"""
    f = os.path.join(BASE_PATH, 'regime_today.json')
    data = safe_json_load(f, {})
    if data:
        return {
            'score': data.get('score', data.get('total_score', 50)),
            'regime_type': data.get('regime_type', 'UNKNOWN'),
            'substate': data.get('substate', ''),
        }
    env_f = os.path.join(OUTPUT_PATH, 'env_today.txt')
    env = {}
    if os.path.exists(env_f):
        try:
            with open(env_f, 'r') as fh:
                for line in fh:
                    if '=' in line:
                        k, v = line.strip().split('=', 1)
                        env[k] = v
        except: pass
    return {'score': int(env.get('env_score', 50)), 'regime_type': env.get('regime_type', 'UNKNOWN'), 'substate': ''}


def gather_global_linkage(date_str: str) -> dict:
    """读取全球联动信号"""
    f = os.path.join(TRACK_PATH, f'global_linkage_{date_str}.json')
    data = safe_json_load(f, {})
    if data:
        return {'summary': data.get('summary', ''), 'signal_count': data.get('signal_count', 0)}
    return {}


def gather_sector_fund_flow() -> list:
    """板块当日资金流向"""
    # [V17.3] KPL板块异动优先
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            sa = _kpl.get_sector_anomaly()
            if sa and sa.get('list') and len(sa['list']) > 0:
                result = []
                for item in sa['list'][:20]:
                    if isinstance(item, list) and len(item) >= 3:
                        result.append({
                            'name': str(item[1]) if len(item) > 1 else '',
                            'change_pct': float(item[2]) if len(item) > 2 and item[2] else 0,
                            'net_flow': float(item[6]) / 1e8 if len(item) > 6 and item[6] else 0,
                            'net_flow_pct': float(item[7]) if len(item) > 7 and item[7] else 0,
                        })
                if result:
                    log(f"  🔥 [KPL] 板块资金流: {len(result)}个行业", module=MODULE)
                    return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 板块资金流失败: {e}", module=MODULE)
    
    # AKShare降级
    if not HAS_AK:
        return []
    try:
        df = ak.stock_sector_fund_flow_rank(indicator="今日", sector_type="行业资金流")
        if df is not None and not df.empty:
            result = []
            for _, row in df.head(20).iterrows():
                result.append({
                    'name': str(row.get('名称', '')),
                    'change_pct': float(row.get('今日涨跌幅', row.get('涨跌幅', 0)) or 0),
                    'net_flow': float(row.get('今日主力净流入-净额', row.get('主力净流入-净额', 0)) or 0) / 1e8,
                    'net_flow_pct': float(row.get('今日主力净流入-净占比', row.get('主力净流入-净占比', 0)) or 0),
                })
            log(f"  💰 资金流: {len(result)}个行业", module=MODULE)
            return result
    except Exception as e:
        log(f"  ⚠️ 板块资金流: {e}", module=MODULE)
    return []


def gather_multi_day_limit_trend(days: int = 7) -> list:
    """近N日涨停家数趋势"""
    # [V17.3] KPL连板分布: 一次调用替代7天循环
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            me = _kpl.get_money_effect()
            if me and me.get('info'):
                info = me['info'][0] if isinstance(me['info'], list) and me['info'] else me['info']
                if isinstance(info, dict):
                    # 用赚钱效应数据构造趋势(比循环7天AK快100倍)
                    result = [{
                        'date': datetime.datetime.now().strftime('%Y%m%d'),
                        'source': 'KPL_money_effect',
                        'limit_up': int(info.get('ztjs', 0) or 0),
                        'max_board': int(info.get('lbgd', 0) or 0),
                        'strong': int(info.get('strong', 0) or 0),
                        'down_count': int(info.get('df_num', 0) or 0),
                        'tip': me.get('tip', ''),
                    }]
                    log(f"  🔥 [KPL] 赚钱效应: 涨停{info.get('ztjs')}家 | {info.get('lbgd')}板 | 强势{info.get('strong')}", module=MODULE)
                    return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 连板分布失败: {e}", module=MODULE)
    
    # AKShare降级
    if not HAS_AK:
        return []
    trend = []
    today = datetime.datetime.now()
    checked = 0
    for i in range(days + 4):  # 多查几天跳过周末
        if checked >= days:
            break
        dt = today - datetime.timedelta(days=i)
        if dt.weekday() >= 5:
            continue
        ds = dt.strftime('%Y%m%d')
        try:
            df = ak.stock_zt_pool_em(date=ds)
            count = len(df) if df is not None and not df.empty else 0
            max_board = 0
            if df is not None and not df.empty and '连板数' in df.columns:
                max_board = int(df['连板数'].max())
            trend.append({'date': ds, 'limit_up': count, 'max_board': max_board})
            checked += 1
            time.sleep(0.3)
        except:
            pass
    trend.reverse()
    return trend


# ============================================================
#  2. Prompt 构建 — V2.0 全数据版
# ============================================================

def build_narrative_prompt(
    sector_data: dict,
    limit_data: dict,
    news_data: list,
    regime_data: dict,
    linkage_data: dict,
    fund_flow: list,
    limit_trend: list,
    lhb_data: dict,           # V2.0 龙虎榜
    sector_diffusion: dict,    # V2.0 板块扩散度
    sector_fund_hist: dict,    # V2.0 板块多日资金
    social_data: dict = None,  # P4.1 社媒情绪
    garch_ctx: str = '',         # P6.3 GARCH 波动率
) -> str:

    sections = []

    # 1. 大盘环境
    sections.append(f"""## 大盘环境
- Regime评分: {regime_data.get('score', '?')}/100
- 市场状态: {regime_data.get('regime_type', '?')}
- 子状态: {regime_data.get('substate', '无')}""")

    # 2. 板块轮动
    top_lines = []  # [V16.0 Hotfix] 防止 UnboundLocalError
    if sector_data.get('top_sectors'):
        top_lines = []
        for s in sector_data['top_sectors']:
            leader_str = f" 龙头:{s['leader']}" if s.get('leader') else ''
            flow_str = f" 资金:{s['net_flow']}" if s.get('net_flow') else ''
            top_lines.append(f"  {s['name']}: {s['change_pct']:+.2f}%{leader_str}{flow_str}")
        # V14.3++ 全球市场上下文
    try:
        global_ctx = gather_global_context()
        if global_ctx:
            sections.append(f"## 全球市场\n{global_ctx}")
    except:
        pass

    sections.append(f"## 板块涨幅Top15 (共{sector_data.get('sector_count',0)}个板块)\n" + '\n'.join(top_lines))

    if sector_data.get('bottom_sectors'):
        bot_lines = [f"  {s['name']}: {s['change_pct']:+.2f}%" for s in sector_data['bottom_sectors']]
        sections.append("## 板块跌幅Top10\n" + '\n'.join(bot_lines))

    # 3. 涨跌停+炸板
    # [V17.3] 涨停原因词频 — 主线判断最直接的硬证据
    if limit_data.get('top_reasons'):
        reason_lines = []
        for reason, count in limit_data['top_reasons'][:10]:
            reason_lines.append(f"  {reason}: {count}只涨停")
        sections.append(
            "## 🔥 涨停原因词频（主线判断最直接的硬证据）\n"
            "说明: 涨停原因频次最高的=资金最认可的方向，直接决定今日主线\n"
            + '\n'.join(reason_lines)
        )

    sections.append(f"""## 涨跌停数据
- 涨停家数: {limit_data.get('limit_up_count', '?')}
- 跌停家数: {limit_data.get('limit_down_count', '?')}
- 炸板家数: {limit_data.get('broken_board_count', '?')}（封板失败，情绪衰竭信号）
- 最高连板: {limit_data.get('max_board_height', '?')}板
- 封板成功率: {round((limit_data.get('limit_up_count', 0)) / max(limit_data.get('limit_up_count', 0) + limit_data.get('broken_board_count', 0), 1) * 100, 1)}%""")

    if limit_data.get('continuous_board_stocks'):
        cb_lines = []
        for s in limit_data['continuous_board_stocks'][:10]:
            turnover_tag = "放量" if s.get('turnover', 0) > 8 else "缩量" if s.get('turnover', 0) < 3 else "适中"
            cb_lines.append(
                f"  {s['name']}({s['code']}): {s['boards']}连板 | "
                f"换手{s.get('turnover', '?')}%({turnover_tag}) | "
                f"封板资金{s.get('seal_money', '?')}亿 | "
                f"炸板{s.get('bomb_count', 0)}次 | "
                f"首封{s.get('first_time', '?')} | "
                f"{s['mv']}亿 | {s['industry']}"
            )
        sections.append("## 连板股详情（含换手率·封板资金·炸板次数）\n" + '\n'.join(cb_lines))

    if limit_data.get('first_board_stocks'):
        fb_lines = []
        for s in limit_data['first_board_stocks'][:10]:
            turnover_tag = "放量" if s.get('turnover', 0) > 8 else "缩量" if s.get('turnover', 0) < 3 else "适中"
            fb_lines.append(
                f"  {s['name']}({s['code']}): 首板 | 换手{s.get('turnover', '?')}%({turnover_tag}) | "
                f"{s['mv']}亿 | {s['industry']}"
            )
        sections.append("## 今日首板\n" + '\n'.join(fb_lines))

    if limit_data.get('broken_board_stocks'):
        bb_lines = [f"  {s['name']}({s['code']}): 炸板后{s['change_pct']:+.1f}%" for s in limit_data['broken_board_stocks'][:8]]
        sections.append("## 炸板票（封板失败）\n" + '\n'.join(bb_lines))

    # 4. 涨停趋势
    if limit_trend:
        trend_lines = [f"  {t['date']}: 涨停{t['limit_up']}家, 最高{t['max_board']}板" for t in limit_trend]
        sections.append("## 近期涨停趋势\n" + '\n'.join(trend_lines))

    # 5. 板块资金流
    if fund_flow:
        flow_lines = [f"  {f['name']}: {f['change_pct']:+.2f}% | 主力净流入:{f['net_flow']:.2f}亿({f['net_flow_pct']:.1f}%)" for f in fund_flow[:15]]
        sections.append("## 行业板块资金流向(Top15)\n" + '\n'.join(flow_lines))

    # 6. V2.0 龙虎榜 — 机构vs游资
    if lhb_data.get('lhb_stocks'):
        lhb_lines = []
        for s in lhb_data['lhb_stocks'][:15]:
            lhb_lines.append(
                f"  {s['name']}({s['code']}): {s['change_pct']:+.1f}% | "
                f"净买{s['net_buy']:.2f}亿 | 换手{s['turnover']:.1f}% | {s['reason']}"
            )
        sections.append(f"## 龙虎榜上榜股（共{lhb_data.get('total_stocks', 0)}只）\n" + '\n'.join(lhb_lines))

    if lhb_data.get('institutional_buys'):
        inst_lines = []
        for s in lhb_data['institutional_buys']:
            net_tag = "机构净买入" if s['inst_net'] > 0 else "机构净卖出"
            inst_lines.append(
                f"  {s['name']}({s['code']}): {s['change_pct']:+.1f}% | "
                f"买方机构{s['inst_buy_count']}家 卖方{s['inst_sell_count']}家 | "
                f"{net_tag} {abs(s['inst_net']):.2f}亿 | 换手{s['turnover']:.1f}%"
            )
        sections.append("## ⚠️ 机构买卖动向（判断机构vs游资的关键数据）\n" + '\n'.join(inst_lines))

    # 7. V2.0 板块扩散度 — 热门板块内个股涨跌分布
    if sector_diffusion:
        diff_lines = []
        for name, data in sector_diffusion.items():
            diff_lines.append(
                f"  {name}: {data['total']}只成份股 | "
                f"涨{data['up_count']}/跌{data['down_count']}/涨停{data['zt_count']} | "
                f"涨股比例{data['up_ratio']}% | "
                f"平均涨幅{data['avg_change']:+.2f}% 中位数{data['median_change']:+.2f}%"
            )
        sections.append("## ⚠️ 热门板块内个股分布（判断扩散度的关键数据）\n"
                        "说明: 涨股比例>70%=真扩散; <40%=仅龙头拉指数假扩散\n" + '\n'.join(diff_lines))

    # 8. V2.0 板块多日资金流 — 资金持续性
    if sector_fund_hist:
        hist_lines = []
        for name, data in sector_fund_hist.items():
            days_str = ' → '.join([f"{d['net_flow']:+.1f}亿" for d in data['recent_days'][:5]])
            hist_lines.append(
                f"  {name}: 近5日资金 [{days_str}] | "
                f"趋势:{data['trend']} | 合计:{data['total_5d']:+.1f}亿"
            )
        sections.append("## ⚠️ 热门板块近5日资金趋势（判断持续性的关键数据）\n"
                        "说明: 连续流入=真资金; 交替波动=游资进出; 连续流出=资金撤退\n" + '\n'.join(hist_lines))

    # 9. 新闻
    if news_data:
        news_lines = [f"  [{n['intensity']}] {n['title']}" for n in news_data[:20]]
        sections.append("## 今日重要新闻\n" + '\n'.join(news_lines))

    # 10. 全球联动
    if linkage_data.get('summary'):
        sections.append(f"## 全球联动信号\n{linkage_data['summary']}")

    data_text = '\n\n'.join(sections)

    # ── 核心 Prompt ──
    prompt = f"""你是一位在A股市场征战15年的资深研究员，以下是今日全市场盘面数据。

你的任务：做一次深度复盘，**自主归纳出当前市场正在运行的1~3条核心逻辑线**，并判断每条逻辑的持续性。

## 分析要求

**重要规则**：情绪段的封板率必须区分该板块内的封板率和全市场封板率，不要所有逻辑线都用同一个全市场数字。格式示例：'板块封板率X/Y=Z% | 全市场封板率A%'

### 第一步：识别异动主线
从板块涨幅、连板龙头、资金流向中，识别出 1~3 条**正在发酵或运行中的市场逻辑线**。
- 每条逻辑线要回答：谁在拉（龙头）、为什么拉（题材/催化）、资金是怎么排布的
- 不要简单罗列"XX板块涨了"，要推演**背后的博弈逻辑**

### 第二步：拆解逻辑传导链
- 地缘冲突 → 油价上涨 → 化工板块受益（直接传导2环，逻辑强）
- 霍尔木兹冲突 → 油价 → 澳洲柴油 → 锂矿减产（间接传导4环，逻辑脆弱）
标注传导链的**环节数**和**脆弱度**。

### 第三步：判断持续性（V2.0 现在有硬数据支撑）
1. **资金扩散度**（看"热门板块内个股分布"数据）
   - 涨股比例>70% + 涨停多只 = 真扩散/趋势行情
   - 涨股比例<40% + 仅1-2只涨停 = 假扩散/龙头独舞
   - 中位数涨幅远小于平均涨幅 = 龙头拉指数，大部分股没动
2. **资金持续性**（看"板块近5日资金趋势"数据）
   - 连续流入 = 机构真金白银在进场
   - 交替波动 = 游资短炒/连拉连砸
   - 连续流出 = 资金正在撤退
3. **机构vs游资**（看"龙虎榜机构买卖动向"数据）
   - 机构净买入 = 较可靠的中期逻辑
   - 纯游资炒作（无机构参与或机构净卖出） = 短期情绪，持续性差
   - 机构买入数>卖出数 = 看好; 卖出>买入 = 机构在出货
4. **情绪健康度**（看涨停/炸板数据）
   - 炸板率低 + 涨停多 = 情绪健康
   - 炸板率>20% = 情绪开始衰竭
   - 连板股缩量 = 浮盈锁仓，随时崩
   - 连板股放量换手 = 换手充分，可延续
5. **指数配合**：大盘 Regime 评分是否支持趋势行情？

### 第四步：总结
- 哪些线可参与？什么阶段介入？
- 哪些线是"先拉情绪后补逻辑"的机构套利？
- 当前市场整体：真主线 / 假主线套利 / 无主线混沌？

## 今日全市场盘面数据

{data_text}

## 输出格式（严格 JSON）

```json
{{
  "analysis_date": "YYYYMMDD",
  "market_overview": "一段话总结今日市场整体特征（100字以内）",
  "narrative_lines": [
    {{
      "line_id": 1,
      "title": "逻辑线标题",
      "leader_stocks": ["龙头1(代码)", "龙头2(代码)"],
      "related_sectors": ["相关板块1", "板块2"],
      "catalyst": "触发催化",
      "transmission_chain": "催化事件 → 环节1 → 环节2 → 标的",
      "chain_length": 2,
      "chain_fragility": "强/中/脆弱",
      "capital_diffusion": {{
        "description": "资金扩散情况（引用个股分布数据）",
        "diffusion_level": "高/中/低",
        "up_ratio_pct": 75.0,
        "only_leader": false
      }},
      "capital_persistence": {{
        "description": "资金持续性（引用多日资金数据）",
        "persistence_level": "强/中/弱",
        "five_day_trend": "连续流入/交替波动/连续流出"
      }},
      "institutional_activity": {{
        "description": "机构参与情况（引用龙虎榜数据）",
        "inst_involved": true,
        "inst_net_buy": true,
        "detail": "2家机构买入，净买3.03亿"
      }},
      "sentiment_health": {{
        "board_success_rate": 85.0,
        "leader_turnover_quality": "放量充分/缩量危险",
        "phase": "冰点/回暖/加速/高潮/退潮"
      }},
      "sustainability_score": 1到10,
      "sustainability_reason": "综合持续性判断理由（150字以内，引用具体数据）",
      "is_institutional_play": true或false,
      "institutional_play_detail": "如果是机构套利，描述手法",
      "action_suggestion": "可追/观望/回避 + 具体操作建议"
    }}
  ],
  "overall_verdict": {{
    "has_real_mainline": true或false,
    "verdict": "真主线行情 / 假主线套利 / 无主线混沌",
    "key_risk": "当前最大风险",
    "key_opportunity": "当前最好机会",
    "operation_suggestion": "一句话操作建议"
  }}
}}
```

注意：
1. 不要虚构数据中没有的信息
2. narrative_lines 控制在 1~3 条
3. sustainability_score: 1=纯情绪炒作即将崩盘, 10=趋势行情刚启动
4. **判断必须引用具体数据**：扩散度要引用涨股比例，持续性要引用5日资金趋势，机构行为要引用龙虎榜席位数
5. 仅输出 JSON
"""
    return prompt


# ============================================================
#  3. AI 调用 + 结果解析
# ============================================================

def _single_ai_call(prompt: str) -> str | None:
    """单次AI调用(降级链: DeepSeek-R1 → Qwen-Max → DeepSeek-V3)  [V17.5]"""
    # 优先: DeepSeek-R1 (V17.5: 替换Qwen3-Thinking，100%稳定)
    try:
        from jaeger_core import call_deepseek_r1
        result = call_deepseek_r1(prompt, timeout=180, module='Narrative')
        if result:
            return result
    except Exception as e:
        log(f"  ⚠️ DeepSeek-R1: {e}", module=MODULE)

    # 降级1: Qwen-Max
    try:
        result = call_qwen(prompt, timeout=120, module='Narrative')
        if result:
            return result
    except Exception as e:
        log(f"  ⚠️ Qwen-Max: {e}", module=MODULE)

    # 降级2: DeepSeek
    try:
        import requests
        from jaeger_core import get_config
        DEEPSEEK_KEY = get_config('deepseek_key', '')
        headers = {'Authorization': f'Bearer {DEEPSEEK_KEY}', 'Content-Type': 'application/json'}
        payload = {
            'model': 'deepseek-reasoner',
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': 8192,
        }
        resp = requests.post('https://api.deepseek.com/chat/completions',
                             json=payload, headers=headers, timeout=180)
        if resp.status_code == 200:
            return resp.json()['choices'][0]['message']['content']
    except Exception as e:
        log(f"  ⚠️ DeepSeek: {e}", module=MODULE)
    return None


def _parse_ai_json(text: str) -> dict | None:
    """解析AI返回的JSON（兼容 DeepSeek-R1 <think>标签和各种格式）"""
    if not text:
        return None

    import re

    clean = text.strip()

    # ① 剥离 DeepSeek-R1 的 <think>...</think> 推理过程
    clean = re.sub(r'<think>.*?</think>', '', clean, flags=re.DOTALL).strip()

    # ② 提取 ```json ... ``` 代码块
    if '```json' in clean:
        clean = clean.split('```json', 1)[1]
    if '```' in clean:
        clean = clean.split('```')[0]
    clean = clean.strip()

    # ③ 尝试直接解析
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        pass

    # ④ 尝试找到最外层 { ... } 大括号
    try:
        start = clean.index('{')
        # 从后往前找匹配的 }
        depth = 0
        end = -1
        for i in range(start, len(clean)):
            if clean[i] == '{':
                depth += 1
            elif clean[i] == '}':
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end > start:
            return json.loads(clean[start:end])
    except (ValueError, json.JSONDecodeError):
        pass

    # ⑤ 最后尝试：用正则找 JSON-like 块
    try:
        m = re.search(r'\{[\s\S]*\}', clean)
        if m:
            return json.loads(m.group())
    except json.JSONDecodeError:
        pass

    return None


def _salvage_truncated_json(raw_text: str) -> dict:
    """[V20] 从截断的 JSON 中尽可能提取有效信息
    
    当 AI 返回的 JSON 因 token 限制或超时被截断时，
    用正则提取已有的关键字段，避免推送不可读的原始 JSON。
    """
    import re
    result = {}

    # 提取 market_overview
    m = re.search(r'"market_overview"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    if m:
        result['market_overview'] = m.group(1).replace('\\n', ' ')

    # 提取所有逻辑线的关键字段
    titles = re.findall(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    leaders_raw = re.findall(r'"leader_stocks"\s*:\s*\[([^\]]*)\]', raw_text)
    catalysts = re.findall(r'"catalyst"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    actions = re.findall(r'"action_suggestion"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    chains = re.findall(r'"transmission_chain"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    scores = re.findall(r'"sustainability_score"\s*:\s*(\d+)', raw_text)
    fragilities = re.findall(r'"chain_fragility"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    phases = re.findall(r'"phase"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    diff_levels = re.findall(r'"diffusion_level"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    persist_levels = re.findall(r'"persistence_level"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    inst_details = re.findall(r'"detail"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    reasons = re.findall(r'"sustainability_reason"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)

    lines = []
    for i, t in enumerate(titles):
        line = {'title': t, 'line_id': i + 1}
        if i < len(leaders_raw):
            # 解析 leader_stocks 数组内容
            raw_leaders = leaders_raw[i]
            line['leader_stocks'] = [s.strip().strip('"') for s in raw_leaders.split(',') if s.strip()]
        if i < len(catalysts):
            line['catalyst'] = catalysts[i]
        if i < len(actions):
            line['action_suggestion'] = actions[i]
        if i < len(chains):
            line['transmission_chain'] = chains[i]
        if i < len(scores):
            line['sustainability_score'] = int(scores[i])
        if i < len(fragilities):
            line['chain_fragility'] = fragilities[i]
        if i < len(phases):
            line['sentiment_health'] = {'phase': phases[i]}
        if i < len(diff_levels):
            line['capital_diffusion'] = {'diffusion_level': diff_levels[i]}
        if i < len(persist_levels):
            line['capital_persistence'] = {'persistence_level': persist_levels[i]}
        if i < len(inst_details):
            line['institutional_activity'] = {'detail': inst_details[i]}
        if i < len(reasons):
            line['sustainability_reason'] = reasons[i]
        lines.append(line)

    result['narrative_lines'] = lines

    # 提取 overall_verdict
    verdict_m = re.search(r'"verdict"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    risk_m = re.search(r'"key_risk"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    opp_m = re.search(r'"key_opportunity"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    sug_m = re.search(r'"operation_suggestion"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_text)
    mainline_m = re.search(r'"has_real_mainline"\s*:\s*(true|false)', raw_text)

    result['overall_verdict'] = {
        'verdict': verdict_m.group(1) if verdict_m else '',
        'key_risk': risk_m.group(1) if risk_m else '',
        'key_opportunity': opp_m.group(1) if opp_m else '',
        'operation_suggestion': sug_m.group(1) if sug_m else '',
        'has_real_mainline': mainline_m.group(1) == 'true' if mainline_m else False,
    }

    result['_salvaged'] = True
    return result


def _merge_consensus(results: list) -> dict:
    """合并多次AI结果 — 多数票共识
    
    策略:
    - 叙事线标题: 取出现最多的标题集合
    - 事实字段(龙头/催化/传导链): 取并集
    - 机构参与: 多数票
    - 扩散度/持续性: 多数票
    """
    if len(results) == 1:
        return results[0]
    
    log(f"  🗳️ [共识机制] {len(results)}次AI结果合并...", module=MODULE)
    
    # 使用第一个结果作为基础
    base = results[0]
    
    # 合并 narrative_lines
    base_lines = base.get('narrative_lines', [])
    for line in base_lines:
        title = line.get('title', '')
        
        # 收集其他结果中同标题的线
        matching = []
        for other in results[1:]:
            for other_line in other.get('narrative_lines', []):
                # 模糊匹配标题(至少有3个共同汉字)
                common = sum(1 for c in title if c in other_line.get('title', '') and len(c.encode('utf-8')) > 1)
                if common >= 3:
                    matching.append(other_line)
                    break
        
        if matching:
            # 合并龙头股(取并集)
            all_leaders = set(line.get('leader_stocks', []))
            for m in matching:
                all_leaders.update(m.get('leader_stocks', []))
            line['leader_stocks'] = list(all_leaders)[:5]
            
            # 扩散度/持续性: 多数票
            for field in ['capital_diffusion', 'capital_persistence']:
                levels = [line.get(field, {}).get('diffusion_level', '') or line.get(field, {}).get('persistence_level', '')]
                for m in matching:
                    levels.append(m.get(field, {}).get('diffusion_level', '') or m.get(field, {}).get('persistence_level', ''))
                levels = [l for l in levels if l]
                if levels:
                    from collections import Counter
                    most_common = Counter(levels).most_common(1)[0][0]
                    if field == 'capital_diffusion':
                        line.setdefault(field, {})['diffusion_level'] = most_common
                    else:
                        line.setdefault(field, {})['persistence_level'] = most_common
            
            # 机构参与: 多数票
            inst_votes = [line.get('institutional_activity', {}).get('inst_involved', False)]
            for m in matching:
                inst_votes.append(m.get('institutional_activity', {}).get('inst_involved', False))
            line.setdefault('institutional_activity', {})['inst_involved'] = sum(inst_votes) > len(inst_votes) / 2
            
            log(f"    {title}: {len(matching)+1}/{len(results)}次一致", module=MODULE)
    
    # market_overview: 使用最长的(通常最详细)
    overviews = [r.get('market_overview', '') for r in results]
    base['market_overview'] = max(overviews, key=len) if overviews else ''
    
    base['_consensus_count'] = len(results)
    return base


def call_narrative_ai(prompt: str) -> dict | None:
    """[V17.3-P1] AI共识机制: 跑多次取多数票,然后用规则引擎替代评分
    
    流程: AI×N(仅事实) → 共识合并 → 规则引擎(确定性评分)
    """
    log("  🗳️ [P1共识] AI共识机制启动 (最多3次调用)...", module=MODULE)
    
    results = []
    MAX_CALLS = 2  # 先用2次(节省成本),如结果一致则不需要第3次
    
    for i in range(MAX_CALLS):
        log(f"  🗳️ [P1共识] 第{i+1}次AI调用...", module=MODULE)
        text = _single_ai_call(prompt)
        parsed = _parse_ai_json(text)
        if parsed and not parsed.get('parse_error'):
            results.append(parsed)
        else:
            log(f"  ⚠️ 第{i+1}次解析失败", module=MODULE)
            if text:
                results.append({'raw_text': text, 'parse_error': True})
    
    # 过滤有效结果
    valid = [r for r in results if not r.get('parse_error')]
    
    if not valid:
        log("  ❌ 所有AI调用均解析失败", module=MODULE)
        if results:
            return results[0]  # 返回原始文本
        return None
    
    # 如果2次结果的主线判断不一致,追加第3次
    if len(valid) >= 2:
        v1 = valid[0].get('overall_verdict', {}).get('verdict', '')
        v2 = valid[1].get('overall_verdict', {}).get('verdict', '')
        if v1 != v2:
            log(f"  🗳️ [P1共识] 2次不一致({v1} vs {v2}), 追加第3次...", module=MODULE)
            text = _single_ai_call(prompt)
            parsed = _parse_ai_json(text)
            if parsed and not parsed.get('parse_error'):
                valid.append(parsed)
    
    # 合并共识
    if len(valid) == 1:
        merged = valid[0]
        log("  🗳️ [P1共识] 仅1个有效结果, 跳过合并", module=MODULE)
    else:
        merged = _merge_consensus(valid)
        log(f"  ✅ [P1共识] {len(valid)}次结果已合并", module=MODULE)
    
    return merged


# ============================================================
#  4. 格式化输出
# ============================================================

def format_narrative_for_push(result: dict) -> str:
    """格式化为推送文本（V20: 支持截断 JSON 降级展示）"""
    if not result:
        return 'AI 分析失败'

    # [V20] 当 AI JSON 被截断导致解析失败时，尝试用正则抢救
    if result.get('parse_error'):
        raw = result.get('raw_text', '')
        salvaged = _salvage_truncated_json(raw)
        if salvaged.get('narrative_lines'):
            result = salvaged  # 用抢救出的数据继续格式化
        else:
            return '⚠️ AI 分析数据不完整，请稍后重试'

    lines = ['🧩 **市场叙事推演报告 V2.0**', '']
    lines.append(f"📊 {result.get('market_overview', '')}")
    lines.append('')

    for nl in result.get('narrative_lines', []):
        score = nl.get('sustainability_score', 0)
        emoji = '🟢' if score >= 7 else '🟡' if score >= 4 else '🔴'
        lines.append(f"{emoji} **逻辑线{nl.get('line_id', '?')}: {nl.get('title', '')}**")
        lines.append(f"  龙头: {', '.join(nl.get('leader_stocks', []))}")
        lines.append(f"  催化: {nl.get('catalyst', '')}")
        lines.append(f"  传导链: {nl.get('transmission_chain', '')} ({nl.get('chain_length', '?')}环, {nl.get('chain_fragility', '?')})")

        cap = nl.get('capital_diffusion', {})
        lines.append(f"  扩散度: {cap.get('diffusion_level', '?')} — {cap.get('description', '')}")

        persist = nl.get('capital_persistence', {})
        lines.append(f"  持续性: {persist.get('persistence_level', '?')} — {persist.get('description', '')}")

        inst = nl.get('institutional_activity', {})
        if inst:
            lines.append(f"  机构: {'🏛️参与' if inst.get('inst_involved') else '❌无机构'} — {inst.get('detail', '')}")

        health = nl.get('sentiment_health', {})
        if health:
            lines.append(f"  情绪: {health.get('phase', '?')} | 封板率{health.get('board_success_rate', '?')}% | {health.get('leader_turnover_quality', '')}")

        lines.append(f"  持续性: {score}/10 — {nl.get('sustainability_reason', '')}")

        if nl.get('is_institutional_play'):
            lines.append(f"  ⚠️ 机构套利: {nl.get('institutional_play_detail', '')}")

        lines.append(f"  **操作**: {nl.get('action_suggestion', '')}")
        lines.append('')

    verdict = result.get('overall_verdict', {})
    lines.append('─' * 30)
    mainline = '✅ 有' if verdict.get('has_real_mainline') else '❌ 无'
    lines.append(f"主线: {mainline} | {verdict.get('verdict', '')}")
    lines.append(f"风险: {verdict.get('key_risk', '')}")
    lines.append(f"机会: {verdict.get('key_opportunity', '')}")
    lines.append(f"**总结**: {verdict.get('operation_suggestion', '')}")

    return '\n'.join(lines)



# ── P5.3: 传导链 Mermaid 可视化 ──────────────────────
def generate_transmission_mermaid(analysis: dict) -> str:
    """
    P5.3: 从叙事推演结果自动生成 Mermaid 传导链图
    输出 Mermaid flowchart 文本，可直接嵌入 Markdown 报告
    """
    if not analysis or not analysis.get('narrative_lines'):
        return ''

    lines = ['```mermaid', 'flowchart TD']
    lines.append('    classDef hot fill:#ff6b6b,color:#fff,stroke:#333')
    lines.append('    classDef warm fill:#ffa502,color:#fff,stroke:#333')
    lines.append('    classDef cold fill:#70a1ff,color:#fff,stroke:#333')
    lines.append('    classDef fake fill:#666,color:#fff,stroke:#333,stroke-dasharray: 5 5')
    lines.append('')

    for i, nl in enumerate(analysis.get('narrative_lines', []), 1):
        title = nl.get('title', f'逻辑线{i}').replace('"', "'")
        score = nl.get('sustainability_score', 0)
        is_fake = nl.get('is_institutional_play', False)
        leaders = nl.get('leader_stocks', [])
        chain = nl.get('transmission_chain', '')
        catalyst = nl.get('catalyst', '')

        # 节点样式
        style_class = 'fake' if is_fake else ('hot' if score >= 7 else ('warm' if score >= 4 else 'cold'))

        # 主线节点
        node_id = f'L{i}'
        lines.append(f'    {node_id}["{title}<br/>持续性:{score}/10"]:::{style_class}')

        # 催化剂 → 主线
        if catalyst:
            cat_id = f'C{i}'
            cat_text = catalyst[:20].replace('"', "'")
            lines.append(f'    {cat_id}(("{cat_text}")) --> {node_id}')

        # 主线 → 龙头
        for j, leader in enumerate(leaders[:3], 1):
            lead_id = f'S{i}_{j}'
            leader_text = leader[:10].replace('"', "'")
            lines.append(f'    {node_id} --> {lead_id}["{leader_text}"]')

        # 传导链（如果有的话解析为节点链）
        if chain and '→' in chain:
            chain_parts = [p.strip() for p in chain.split('→')]
            for k in range(len(chain_parts) - 1):
                from_id = f'T{i}_{k}'
                to_id = f'T{i}_{k+1}'
                from_text = chain_parts[k][:12].replace('"', "'")
                to_text = chain_parts[k+1][:12].replace('"', "'")
                if k == 0:
                    lines.append(f'    {from_id}["{from_text}"] --> {to_id}["{to_text}"]')
                else:
                    lines.append(f'    {from_id} --> {to_id}["{to_text}"]')

        lines.append('')

    lines.append('```')
    return '\n'.join(lines)


def get_narrative_context(date_str: str = None) -> str:
    """供 yoga_brain_v3.py 调用，注入 prompt
    
    [V20.2] 支持 T-1 fallback：narrative 在19:18盘后才生成，
    早盘Brain决策时自动回退到最近一天的叙事文件。
    """
    ds = date_str or _today()
    f = os.path.join(TRACK_PATH, f'narrative_{ds}.json')
    data = safe_json_load(f, {})
    
    # [V20.2] T-1 fallback: 今天文件不存在则回退最近3个交易日
    fallback_label = ''
    if not data or data.get('parse_error'):
        from datetime import timedelta
        base = datetime.datetime.strptime(ds, '%Y%m%d')
        for offset in range(1, 4):
            prev = (base - timedelta(days=offset)).strftime('%Y%m%d')
            prev_f = os.path.join(TRACK_PATH, f'narrative_{prev}.json')
            data = safe_json_load(prev_f, {})
            if data and not data.get('parse_error'):
                fallback_label = f'(T-{offset}回退,来自{prev})'
                break
    
    if not data or data.get('parse_error'):
        return ''

    result = data.get('analysis', data)
    lines = [f'【市场叙事推演 V2.0】{fallback_label}']
    lines.append(result.get('market_overview', ''))

    for nl in result.get('narrative_lines', []):
        score = nl.get('sustainability_score', 0)
        tag = '持续' if score >= 7 else '脆弱' if score < 4 else '待观察'
        inst = nl.get('institutional_activity', {})
        inst_tag = '机构参与' if inst.get('inst_involved') else '纯游资'
        lines.append(
            f"  逻辑线: {nl.get('title', '')} | "
            f"龙头:{','.join(nl.get('leader_stocks', [])[:2])} | "
            f"持续性:{score}/10({tag}) | "
            f"{inst_tag} | "
            f"{'⚠️机构套利' if nl.get('is_institutional_play') else '正常博弈'}"
        )

    verdict = result.get('overall_verdict', {})
    lines.append(f"  总判断: {verdict.get('verdict', '')} | 建议: {verdict.get('operation_suggestion', '')}")

    return '\n'.join(lines)


# ============================================================
#  5.5 叙事挖掘 — 从真主线板块自动筛选低位补涨候选
# ============================================================

def mine_narrative_candidates(analysis: dict, date_str: str) -> list:
    """
    基于叙事推演结果，从高持续性主线板块中筛选低位补涨候选。
    
    逻辑：
    1. 找到 sustainability_score >= 6 且非机构套利的逻辑线
    2. 获取其 related_sectors 的成份股
    3. 筛选：涨了但没涨太多(有空间) + 有流动性 + 换手合理
    4. 排除ST/退市风险，排除已大幅拉升的龙头
    """
    if not HAS_AK or not analysis:
        return []

    candidates = []
    seen_codes = set()

    for nl in analysis.get('narrative_lines', []):
        score = nl.get('sustainability_score', 0)
        is_fake = nl.get('is_institutional_play', False)

        # 只从"真主线"挖掘（评分≥6 且不是套利）
        if score < 6 or is_fake:
            continue

        sectors = nl.get('related_sectors', [])
        leaders = set()
        for ls in nl.get('leader_stocks', []):
            # 提取龙头代码，排除龙头（已大幅拉升）
            code_match = ls.split('(')[-1].rstrip(')') if '(' in ls else ''
            if code_match:
                leaders.add(code_match)

        line_title = nl.get('title', '')
        sentiment = nl.get('sentiment_health', {}).get('phase', '')

        for sector_name in sectors[:3]:  # 每条逻辑线最多查3个板块
            try:
                df = ak.stock_board_industry_cons_em(symbol=sector_name)
                if df is None or df.empty:
                    continue

                # 筛选条件
                filtered = df[
                    (df['涨跌幅'] > -1) &      # 今天没大跌（至少跟随方向）
                    (df['涨跌幅'] < 7) &        # 没涨停（留有空间）
                    (df['成交额'] > 3e7) &      # 成交>3000万（有流动性）
                    (~df['名称'].str.contains('ST|退', na=False))  # 排除ST
                ]

                # 排除已经是龙头的票（龙头已大幅拉升，不是"低位补涨"）
                if leaders:
                    filtered = filtered[~filtered['代码'].isin(leaders)]

                # 按涨幅排序：涨得少的优先（低位补涨逻辑）
                filtered = filtered.sort_values('涨跌幅', ascending=True)

                for _, row in filtered.head(8).iterrows():
                    code = str(row['代码'])
                    if code in seen_codes:
                        continue
                    seen_codes.add(code)

                    turnover = float(row.get('换手率', 0) or 0)
                    amount = float(row.get('成交额', 0) or 0) / 1e8

                    candidates.append({
                        'code': code,
                        'name': str(row['名称']),
                        'change_pct': round(float(row['涨跌幅']), 2),
                        'turnover': round(turnover, 1),
                        'amount': round(amount, 1),
                        'price': float(row.get('最新价', 0) or 0),
                        'pe': float(row.get('市盈率-动态', 0) or 0),
                        'pb': float(row.get('市净率', 0) or 0),
                        'from_sector': sector_name,
                        'from_line': line_title,
                        'sustainability': score,
                        'source': 'narrative_mining',
                    })

                log(f"  🔎 {sector_name}: 筛出 {min(8, len(filtered))} 只候选", module=MODULE)
                time.sleep(0.5)

            except Exception as e:
                log(f"  ⚠️ {sector_name}挖掘: {e}", module=MODULE)

    # 按涨幅排序（低位优先），去掉涨幅最高的（避免追高）
    candidates.sort(key=lambda x: x['change_pct'])

    # 最多返回 15 只
    return candidates[:15]


# ============================================================
#  6. 主流程
# ============================================================

def run_narrative(date_str: str = None, test_mode: bool = False) -> dict:
    """主流程：8大数据聚合 → AI推演 → 保存 → 推送"""
    ds = date_str or _today()
    
    # [V17.3] 推送去重锁: 防止超时重试产生矛盾的双重推送
    import os as _os
    _push_lock = f"{BASE_PATH}/track/.narrative_push_lock_{ds}"
    if not test_mode and _os.path.exists(_push_lock):
        log(f"⏭ 叙事推演已推送过({ds}), 跳过重复执行(防止AI非确定性产生矛盾结果)", module=MODULE)
        return {}

    log("=" * 55, module=MODULE)
    log(f"🧩 [NarrativeEngine V2.0] 市场叙事推演 | {ds}", module=MODULE)
    log("=" * 55, module=MODULE)

    # 1. 基础数据聚合
    log("\n[1/8] 板块轮动...", module=MODULE)
    sector_data = gather_sector_rotation(ds)

    log("[2/8] 涨停池+炸板池...", module=MODULE)
    limit_data = gather_limit_up_data(ds)

    log("[3/8] 龙虎榜（机构席位）...", module=MODULE)
    lhb_data = gather_lhb_data(ds)

    log("[4/8] 新闻消息...", module=MODULE)
    news_data = gather_news_data(ds)

    log("[4.5/8] 社媒情绪（P4.1 微博+雪球）...", module=MODULE)
    social_data = gather_social_sentiment()

    log("[4.6/8] GARCH 波动率...", module=MODULE)
    garch_ctx = ''
    try:
        from jaeger_volatility import get_volatility_context
        garch_ctx = get_volatility_context()
    except Exception:
        pass

    log("[5/8] Regime+联动...", module=MODULE)
    regime_data = gather_regime_data(ds)
    linkage_data = gather_global_linkage(ds)

    log("[6/8] 板块资金流...", module=MODULE)
    fund_flow = gather_sector_fund_flow()

    log("[7/8] 涨停趋势...", module=MODULE)
    limit_trend = gather_multi_day_limit_trend(days=5)

    # 2. 深度数据（依赖板块轮动结果）
    top_sectors = sector_data.get('top_sectors', [])

    log("[8a/8] 板块扩散度（个股分布）...", module=MODULE)
    sector_diffusion = gather_sector_diffusion(top_sectors)

    log("[8b/8] 板块多日资金流...", module=MODULE)
    sector_fund_hist = gather_sector_fund_history(top_sectors)

    # 数据质量评分
    data_score = 0
    if sector_data.get('top_sectors'): data_score += 1
    if limit_data.get('limit_up_count', 0) > 0: data_score += 1
    if lhb_data.get('total_stocks', 0) > 0: data_score += 1
    if sector_diffusion: data_score += 1
    if sector_fund_hist: data_score += 1
    if news_data: data_score += 1
    if fund_flow: data_score += 1
    log(f"\n📊 数据质量: {data_score}/7 维度可用", module=MODULE)

    if data_score < 2:
        log("❌ 数据不足，跳过推演", module=MODULE)
        return {'error': '数据不足'}

    # 3. 构建 Prompt
    log("\n🤖 构建 V2.0 Prompt...", module=MODULE)
    prompt = build_narrative_prompt(
        sector_data, limit_data, news_data,
        regime_data, linkage_data, fund_flow, limit_trend,
        lhb_data, sector_diffusion, sector_fund_hist,
        social_data=social_data,
        garch_ctx=garch_ctx,  # P4.1 社媒情绪
    )
    log(f"  Prompt 长度: {len(prompt)} 字符", module=MODULE)

    # 4. AI 调用
    log("\n🧠 AI 深度推演中（可能需要60~180秒）...", module=MODULE)
    analysis = call_narrative_ai(prompt)

    if not analysis:
        log("❌ AI 推演失败", module=MODULE)
        return {'error': 'AI调用失败'}

    # 4.5 [V17.3-P1] 规则引擎: 用硬数据替代AI主观评分
    try:
        from yoga_rule_engine import apply_rule_engine
        market_ctx = {
            'regime_score': regime_data.get('score', 50),
            'limit_up_count': limit_data.get('limit_up_count', 0),
            'broken_board_count': limit_data.get('broken_board_count', 0),
            'max_board_height': limit_data.get('max_board_height', 0),
            'inst_count': len(lhb_data.get('institutional_buys', [])),
            'top_reasons': limit_data.get('top_reasons', {}),
        }
        analysis = apply_rule_engine(analysis, market_ctx)
        log("  ✅ [P1] 规则引擎已替换AI评分(确定性输出)", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ [P1] 规则引擎失败(保留AI原始评分): {e}", module=MODULE)

    # 5. 保存
    output = {
        'date': ds,
        'version': '2.0',
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'data_score': data_score,
        'analysis': analysis,
        'input_summary': {
            'sector_count': sector_data.get('sector_count', 0),
            'limit_up_count': limit_data.get('limit_up_count', 0),
            'broken_board_count': limit_data.get('broken_board_count', 0),
            'max_board_height': limit_data.get('max_board_height', 0),
            'lhb_stocks': lhb_data.get('total_stocks', 0),
            'inst_involved': len(lhb_data.get('institutional_buys', [])),
            'diffusion_sectors': len(sector_diffusion),
            'fund_hist_sectors': len(sector_fund_hist),
            'news_count': len(news_data),
            'social_weibo_count': len(social_data.get('weibo_hot', [])) if social_data else 0,
            'social_xueqiu_count': len(social_data.get('xueqiu_hot', [])) if social_data else 0,
            'regime_score': regime_data.get('score', '?'),
        },
    }

    out_file = os.path.join(TRACK_PATH, f'narrative_{ds}.json')
    # P5.3: 生成传导链 Mermaid 图
    try:
        mermaid_text = generate_transmission_mermaid(analysis)
        if mermaid_text:
            mermaid_file = os.path.join(TRACK_PATH, f'narrative_mermaid_{ds}.md')
            with open(mermaid_file, 'w', encoding='utf-8') as mf:
                mf.write(f'# 市场叙事传导链 | {ds}\n\n')
                mf.write(mermaid_text)
            output['mermaid_file'] = mermaid_file
            log(f"  📊 传导链图已生成: {mermaid_file}", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ Mermaid生成失败(不影响主流程): {e}", module=MODULE)

    safe_json_save(out_file, output)
    log(f"\n💾 已保存: {out_file}", module=MODULE)

    # 6. 叙事挖掘 — 从真主线板块中挖掘低位补涨候选
    log("\n🔎 叙事挖掘: 从真主线板块寻找低位补涨...", module=MODULE)
    candidates = mine_narrative_candidates(analysis, ds)
    if candidates:
        cand_file = os.path.join(TRACK_PATH, f'narrative_candidates_{ds}.json')
        safe_json_save(cand_file, {
            'date': ds,
            'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'source': 'narrative_engine_v2',
            'candidates': candidates,
        })
        log(f"  💎 挖掘到 {len(candidates)} 只候选 → {cand_file}", module=MODULE)
    else:
        log("  ℹ️ 无符合条件的候选（可能无真主线或数据不可用）", module=MODULE)

    # 7. 推送
    push_text = format_narrative_for_push(analysis)
    # 如果有候选，追加到推送
    if candidates:
        push_text += '\n\n🔎 **叙事挖掘 — 低位补涨候选**\n'
        for c in candidates[:8]:
            push_text += f"  {c['name']}({c['code']}): {c['change_pct']:+.2f}% | 换手{c['turnover']:.1f}% | {c['amount']:.1f}亿 | 来源:{c['from_sector']}\n"

    if not test_mode:
        # [V17.3] 写入推送锁(防止超时重试导致重复推送)
        _lock_path = f"{BASE_PATH}/track/.narrative_push_lock_{ds}"
        with open(_lock_path, 'w') as _lf:
            _lf.write(datetime.datetime.now().strftime('%H:%M:%S'))
        push_wechat(f"🧩 市场叙事V2 | {ds}", push_text)
        log("📱 推送完成", module=MODULE)
    else:
        log(f"\n[测试] 推送内容:\n{push_text}", module=MODULE)

    return output


# ============================================================
#  CLI
# ============================================================

if __name__ == '__main__':
    test_mode = '--test' in sys.argv

    date_str = None
    if '--date' in sys.argv:
        idx = sys.argv.index('--date')
        if idx + 1 < len(sys.argv):
            date_str = sys.argv[idx + 1]

    try:
        result = run_narrative(date_str=date_str, test_mode=test_mode)

        if result.get('error'):
            print(f"\n❌ {result['error']}")
        else:
            analysis = result.get('analysis', {})
            print(f"\n{'=' * 55}")
            print(format_narrative_for_push(analysis))
            print(f"{'=' * 55}")

            nlines = len(analysis.get('narrative_lines', []))
            verdict = analysis.get('overall_verdict', {})
            print(f"\n✅ 推演完成: {nlines}条逻辑线 | 主线: {verdict.get('verdict', '?')}")

    except Exception as e:
        log(f"❌ 叙事引擎异常: {e}", module=MODULE)
        traceback.print_exc()
