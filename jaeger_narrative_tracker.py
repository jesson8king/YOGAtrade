#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🎯 jaeger_narrative_tracker.py — 叙事确认 + 龙头追踪 V1.0
YOGA V14.1 新增模块
============================================================

## 三大功能
  1. 竞价叙事确认 — 09:25 检查预判板块资金是否进场
  2. 盘中龙头识别 — 每15分钟扫描确认板块的龙头
  3. 回踩/次日确认 — 龙头确认后推送可操作信号

## 调度
  09:25 → confirm_predictions() 竞价叙事确认
  09:26 → check_next_day_confirmation() 次日确认（昨日龙头）
  09:45/10:00/.../14:30 → scan_leaders() 龙头扫描(15min)
"""

import os, json, datetime, time
import pandas as pd

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_load, safe_json_save, get_today_str,
        relay_get_snapshots, push_wechat,
    )
except ImportError:
    # [V28-P2.5] 路径硬编码清理：优先使用 YOGA_BASE_PATH 环境变量，fallback 至文件目录
    BASE_PATH = os.environ.get(
        'YOGA_BASE_PATH',
        os.path.dirname(os.path.abspath(__file__)),
    )
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(msg)
    def log_error(msg, **kw): print(f"ERROR: {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def safe_json_save(f, d):
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def relay_get_snapshots(codes, **kw): return []
    def push_wechat(t, c, **kw): pass

MODULE = 'NarrativeTracker'

# ── V15.0: 开盘啦竞价数据增强 ──────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None


# V14.1: 概念板块缓存集成
try:
    from jaeger_concept_cache import find_stocks_in_concept, find_concepts_for_stock
    HAS_CONCEPT_CACHE = True
except ImportError:
    HAS_CONCEPT_CACHE = False


# ══════════════════════════════════════════════
# 工具函数
# ══════════════════════════════════════════════

def _load_industry_map() -> dict:
    """加载 {code6: industry} 映射"""
    cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(cache):
        return {}
    try:
        df = pd.read_csv(cache, dtype=str)
        return dict(zip(
            df['ts_code'].apply(lambda x: str(x).split('.')[0]),
            df['industry'].fillna('')
        ))
    except:
        return {}


def _load_code_name_map() -> dict:
    """加载 {code6: name} 映射"""
    cache = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(cache):
        return {}
    try:
        df = pd.read_csv(cache, dtype=str)
        return dict(zip(
            df['ts_code'].apply(lambda x: str(x).split('.')[0]),
            df['name'].fillna('')
        ))
    except:
        return {}


def _get_sector_codes(sector_name: str, industry_map: dict) -> list:
    """获取板块内所有股票代码"""
    codes = []
    for code, ind in industry_map.items():
        if not ind:
            continue
        # 模糊匹配：预判板块名 in 行业名 或 行业名 in 预判板块名
        if sector_name in ind or ind in sector_name:
            codes.append(code)
    return codes


# ══════════════════════════════════════════════
# 功能 1：竞价叙事确认
# ══════════════════════════════════════════════

def confirm_predictions(date_str: str = None) -> dict:
    """
    竞价结束(09:25)后调用。
    检查昨晚预判的热点板块在竞价阶段是否有资金进场。
    
    确认规则:
      - 板块内龙头高开 ≥2% → 40分
      - 竞价成交量放大 → 30分
      - 板块内 ≥3只高开 ≥1% → 30分
      - 综合 ≥60 → CONFIRMED
    """
    today = date_str or get_today_str()
    log(f"🔮 竞价叙事确认启动 | {today}", module=MODULE)
    
    # 读取预判
    pred_file = os.path.join(TRACK_PATH, f'news_prediction_{today}.json')
    pred = safe_json_load(pred_file, {})
    if not pred or not pred.get('predictions'):
        log("  ⚠️ 无预判数据", module=MODULE)
        return {}
    
    industry_map = _load_industry_map()
    name_map = _load_code_name_map()
    
    if not industry_map:
        log("  ⚠️ 无行业映射数据", module=MODULE)
        return {}
    
    results = {
        'date': today,
        'confirmed_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'confirmations': [],
        'summary': '',
    }
    
    confirmed_count = 0
    rejected_count = 0
    push_lines = [f"## 🔮 叙事确认 | {datetime.datetime.now().strftime('%H:%M')}\n"]
    
    for pred_item in pred.get('predictions', []):
        sectors = pred_item.get('sectors', [])
        narrative = pred_item.get('narrative', '')
        
        for sector in sectors:
            codes = _get_sector_codes(sector, industry_map)
            if len(codes) < 3:
                continue
            
            # 拉取竞价快照
            snaps = relay_get_snapshots(codes[:50], module=MODULE)
            if not snaps:
                continue
            
            # 分析竞价表现
            high_open_stocks = []  # 高开 ≥1% 的股票
            top_opener = None      # 最高开的股票
            total_amount = 0
            
            for snap in snaps:
                raw_code = snap.get('code', '')
                code = raw_code[2:] if raw_code.startswith(('sh', 'sz')) else raw_code[:6]
                price = float(snap.get('price', 0) or 0)
                pre_close = float(snap.get('pre_close', 0) or 0)
                amount = float(snap.get('amount', 0) or 0)
                
                if price <= 0 or pre_close <= 0:
                    continue
                
                pct = (price - pre_close) / pre_close * 100
                total_amount += amount
                
                stock_name = name_map.get(code, code)
                
                if pct >= 1.0:
                    high_open_stocks.append({
                        'code': code,
                        'name': stock_name,
                        'pct': round(pct, 2),
                        'amount': amount,
                    })
                
                if top_opener is None or pct > top_opener.get('pct', 0):
                    top_opener = {
                        'code': code,
                        'name': stock_name,
                        'pct': round(pct, 2),
                    }
            
            # 计算确认得分
            score = 0
            reasons = []
            
            # 条件1: 龙头高开 ≥2% (40分)
            if top_opener and top_opener['pct'] >= 2.0:
                score += 40
                reasons.append(f"龙头{top_opener['name']}高开{top_opener['pct']:+.1f}%")
            elif top_opener and top_opener['pct'] >= 1.0:
                score += 20
                reasons.append(f"龙头{top_opener['name']}微开{top_opener['pct']:+.1f}%")
            
            # [V14.3++] 竞价增强: 对 Top3 高开股查询 stk_auction 量比
            try:
                import tushare as ts
                _cfg_t = json.load(open(os.path.join(BASE_PATH, 'config.json')))
                ts.set_token(_cfg_t['tushare_token'])
                _pro_auction = ts.pro_api()
                _today_str = today
                _auction_boost = 0
                for _hi_snap in sorted(snaps, key=lambda x: float(x.get('open', 0) or 0) / max(float(x.get('pre_close', 1) or 1), 0.01) - 1, reverse=True)[:3]:
                    _hi_code = _hi_snap.get('code', '')
                    if _hi_code.startswith(('sh', 'sz')):
                        _hi_ts = _hi_code[2:] + ('.SH' if _hi_code.startswith('sh') else '.SZ')
                    elif _hi_code.startswith('6'):
                        _hi_ts = _hi_code[:6] + '.SH'
                    else:
                        _hi_ts = _hi_code[:6] + '.SZ'
                    try:
                        import time as _t
                        _t.sleep(0.15)
                        _adf2 = _pro_auction.stk_auction(ts_code=_hi_ts, trade_date=_today_str)
                        if _adf2 is not None and not _adf2.empty:
                            _vr2 = float(_adf2.iloc[0].get('volume_ratio', 0) or 0)
                            if _vr2 > 3:
                                _auction_boost += 15
                                reasons.append(f"竞价量比{_vr2:.1f}")
                            elif _vr2 > 1.5:
                                _auction_boost += 5
                                reasons.append(f"竞价量比{_vr2:.1f}")
                    except:
                        pass
                score += min(_auction_boost, 25)  # 封顶25分
            except:
                pass

            # 条件2: 板块内 ≥3只高开 ≥1% (30分)
            if len(high_open_stocks) >= 3:
                score += 30
                reasons.append(f"{len(high_open_stocks)}只共振高开")
            elif len(high_open_stocks) >= 2:
                score += 15
                reasons.append(f"{len(high_open_stocks)}只高开")
            
            # 条件3: 竞价成交量（简单判断：有成交就加分）
            if total_amount > 0 and len(high_open_stocks) > 0:
                avg_amount = total_amount / len(snaps) if snaps else 0
                # 高开股平均成交 > 板块平均 → 资金集中
                high_avg = sum(s['amount'] for s in high_open_stocks) / len(high_open_stocks) if high_open_stocks else 0
                if high_avg > avg_amount * 1.5:
                    score += 30
                    reasons.append("高开股资金集中")
                elif high_avg > avg_amount:
                    score += 15
                    reasons.append("资金偏向高开股")
            
            
            # V14.1: Tushare 竞价数据增强（量比+换手率）
            try:
                import tushare as _ts
                # [V28-P2.5] 路径硬编码清理 → 复用 BASE_PATH
                _cfg_t = json.load(open(os.path.join(BASE_PATH, 'config.json')))
                _ts.set_token(_cfg_t['tushare_token'])
                _pro_t = _ts.pro_api()
                _today_str = datetime.datetime.now().strftime('%Y%m%d')
                if top_opener:
                    _top_code = ''
                    for _s in snaps:
                        if _s.get('name') == top_opener.get('name', ''):
                            _rc = _s.get('code', '')
                            if _rc.startswith('sh'):
                                _top_code = _rc[2:] + '.SH'
                            elif _rc.startswith('sz'):
                                _top_code = _rc[2:] + '.SZ'
                            elif _rc.startswith('6'):
                                _top_code = _rc[:6] + '.SH'
                            else:
                                _top_code = _rc[:6] + '.SZ'
                            break
                    if _top_code:
                        _adf = _pro_t.stk_auction(ts_code=_top_code, trade_date=_today_str)
                        if _adf is not None and not _adf.empty:
                            _vr = float(_adf.iloc[0].get('volume_ratio', 0) or 0)
                            _tr = float(_adf.iloc[0].get('turnover_rate', 0) or 0)
                            if _vr > 2:
                                score += 10
                                reasons.append(f"竞价量比{_vr:.1f}")
                            if _tr > 0.5:
                                score += 5
                                reasons.append(f"换手{_tr:.3f}%")
            except:
                pass  # Tushare不可用时静默降级


            _kpl_auction_cache = []  # V17.2fix: 初始化KPL缓存
            # [V15.0] 开盘啦竞价数据增强
            if KPL_OK and high_open_stocks:
                try:
                    kpl = _get_kpl()
                    kpl_auction_details = []
                    # 对板块内top3高开股获取竞价逐笔
                    sorted_codes = [s["code"] for s in sorted(high_open_stocks, key=lambda x: x.get("pct", 0), reverse=True)]
                    for _sc in sorted_codes[:3]:
                        _auction = kpl.get_auction_bid(_sc)
                        if _auction and _auction.get('bid'):
                            _bid_count = len(_auction['bid'])
                            _summary = kpl.summarize_auction(_sc)
                            kpl_auction_details.append({
                                'code': _sc,
                                'bid_count': _bid_count,
                                'summary': _summary,
                            })
                            if _bid_count >= 20:  # 竞价笔数多=关注度高
                                score += 5
                                reasons.append(f"KPL竞价{_bid_count}笔")
                    if kpl_auction_details:
                        _kpl_auction_cache = kpl_auction_details
                        log(f"    🔗 KPL竞价: {len(kpl_auction_details)}只股获取逐笔数据", module=MODULE)
                except Exception as _ke:
                    log(f"    ⚠️ KPL竞价获取失败: {_ke}", module=MODULE)

            status = 'CONFIRMED' if score >= 60 else 'REJECTED'
            
            confirmation = {
                'sector': sector,
                'narrative': narrative,
                'status': status,
                'score': score,
                'reasons': reasons,
                'top_opener': top_opener,
                'high_open_count': len(high_open_stocks),
                'high_open_stocks': sorted(high_open_stocks, 
                    key=lambda x: x['pct'], reverse=True)[:5],
                'stock_count': len(codes),
                'snap_count': len(snaps),
            }
            # V17.2fix: KPL竞价数据注入confirmation(修复result_item未定义bug)
            try:
                if _kpl_auction_cache:
                    confirmation['kpl_auction'] = _kpl_auction_cache
            except NameError:
                pass
            results['confirmations'].append(confirmation)
            
            if status == 'CONFIRMED':
                confirmed_count += 1
                emoji = '✅'
                top = top_opener or {}
                push_lines.append(
                    f"{emoji} **{sector}** CONFIRMED ({score}分)\n"
                    f"  龙头: {top.get('name','')} {top.get('pct',0):+.1f}% | "
                    f"{len(high_open_stocks)}只共振\n"
                    f"  叙事: {narrative}\n"
                )
            else:
                rejected_count += 1
                push_lines.append(f"❌ **{sector}** REJECTED ({score}分) 资金未进场\n")
    
    results['confirmed_count'] = confirmed_count
    results['rejected_count'] = rejected_count
    results['summary'] = f"{confirmed_count}条确认, {rejected_count}条否决"
    
    # 保存
    out_file = os.path.join(TRACK_PATH, f'prediction_confirmed_{today}.json')
    safe_json_save(out_file, results)
    
    # 推送
    # [V28-P0.1] 修复 Python<3.12 f-string 表达式禁含反斜杠的致命语法错误
    # [V28-P0.3] 按 V23.1 精简：叙事确认降为仅日志，逐行输出避免长字符串拼接
    if confirmed_count > 0 or rejected_count > 0:
        log(f"🔮 叙事确认 ({confirmed_count}确认/{rejected_count}否决):", module=MODULE)
        for line in push_lines:
            # 单条 push_line 内部本身可能含 \n，逐行展开
            for sub in str(line).split("\n"):
                if sub.strip():
                    log(f"   {sub}", module=MODULE)

    log(f"🔮 叙事确认完成: {results['summary']}", module=MODULE)
    return results


# ══════════════════════════════════════════════
# 功能 2：盘中龙头扫描
# ══════════════════════════════════════════════

def scan_leaders(date_str: str = None) -> dict:
    """
    盘中每15分钟调用。
    对已确认的热点板块扫描龙头。
    """
    today = date_str or get_today_str()
    now = datetime.datetime.now()
    scan_time = now.strftime('%H:%M')
    
    # 读取确认结果
    conf_file = os.path.join(TRACK_PATH, f'prediction_confirmed_{today}.json')
    conf = safe_json_load(conf_file, {})
    confirmed_sectors = [
        c for c in conf.get('confirmations', [])
        if c.get('status') == 'CONFIRMED'
    ]
    
    # [V14.3++] 纳入盘中快讯雷达发现的新兴板块
    try:
        intraday_file = os.path.join(TRACK_PATH, f'intraday_alert_{today}.json')
        intraday = safe_json_load(intraday_file, {})
        for alert in intraday.get('alerts', []):
            if alert.get('resonance_score', 0) >= 6 and alert.get('is_new_theme'):
                for sector in alert.get('sectors', [])[:2]:
                    confirmed_sectors.append({
                        'sector': sector,
                        'narrative': f"盘中新兴: {alert['keyword']}",
                        'status': 'INTRADAY',
                    })
        if intraday.get('alerts'):
            log(f"  📡 盘中雷达板块: {len([a for a in intraday['alerts'] if a.get('is_new_theme')])}", module=MODULE)
    except Exception as _ir_e:
        pass  # 雷达文件不存在时静默跳过
    
    if not confirmed_sectors:
        return {}
    
    industry_map = _load_industry_map()
    name_map = _load_code_name_map()
    
    # 读取已有的龙头追踪数据（追加更新）
    track_file = os.path.join(TRACK_PATH, f'narrative_leaders_{today}.json')
    leader_data = safe_json_load(track_file, {'date': today, 'sectors': {}})
    
    push_lines = []
    new_leaders = 0
    pullback_signals = 0
    
    for sector_conf in confirmed_sectors:
        sector = sector_conf.get('sector', '')
        narrative = sector_conf.get('narrative', '')
        codes = _get_sector_codes(sector, industry_map)
        
        if len(codes) < 3:
            continue
        
        # 拉取实时行情
        snaps = relay_get_snapshots(codes[:80], module=MODULE)
        if not snaps:
            continue
        
        # 分析各股表现
        stock_perfs = []
        for snap in snaps:
            raw_code = snap.get('code', '')
            code = raw_code[2:] if raw_code.startswith(('sh', 'sz')) else raw_code[:6]
            price = float(snap.get('price', 0) or 0)
            pre_close = float(snap.get('pre_close', 0) or 0)
            high = float(snap.get('high', 0) or 0)
            limit_up = float(snap.get('limit_up', 0) or 0)
            volume = float(snap.get('volume', 0) or 0)
            open_price = float(snap.get('open', 0) or 0)
            
            if price <= 0 or pre_close <= 0:
                continue
            
            pct = (price - pre_close) / pre_close * 100
            high_pct = (high - pre_close) / pre_close * 100 if high > 0 else pct
            # 从高点回落幅度
            pullback_from_high = (high - price) / high * 100 if high > 0 else 0
            # 是否涨停
            is_limit_up = (limit_up > 0 and abs(price - limit_up) < 0.01)
            # 是否破开盘价
            above_open = price >= open_price if open_price > 0 else True
            
            stock_perfs.append({
                'code': code,
                'name': name_map.get(code, code),
                'pct': round(pct, 2),
                'high_pct': round(high_pct, 2),
                'pullback': round(pullback_from_high, 2),
                'is_limit_up': is_limit_up,
                'above_open': above_open,
                'volume': volume,
                'price': price,
                'open': open_price,
            })
        
        if not stock_perfs:
            continue
        
        # 排序：涨幅最大的在前
        stock_perfs.sort(key=lambda x: x['pct'], reverse=True)
        
        # ---- 龙头识别 ----
        sector_key = sector
        existing = leader_data['sectors'].get(sector_key, {})
        current_leader = existing.get('leader')
        
        # 找涨停股（优先）或涨幅最大的
        limit_up_stocks = [s for s in stock_perfs if s['is_limit_up']]
        
        if limit_up_stocks and not current_leader:
            # 第一个涨停的就是龙头
            leader = limit_up_stocks[0]
            leader_data['sectors'][sector_key] = {
                'leader': leader,
                'confirmed_at': scan_time,
                'narrative': narrative,
                'status': 'LEADER_CONFIRMED',
            }
            new_leaders += 1
            follower_desc = ', '.join(
                s['name'] + '%+.1f%%' % s['pct'] for s in stock_perfs[1:4]
            )
            push_lines.append(
                f"👑 **龙头确认** | {scan_time}\n"
                f"板块: {sector} | 叙事: {narrative}\n"
                f"龙头: **{leader['name']}**({leader['code']}) 涨停\n"
                f"跟涨: {follower_desc}\n"
            )
        elif not current_leader and stock_perfs[0]['pct'] >= 5:
            # 涨幅最大且 ≥5%，标记为潜在龙头
            leader = stock_perfs[0]
            leader_data['sectors'][sector_key] = {
                'leader': leader,
                'confirmed_at': scan_time,
                'narrative': narrative,
                'status': 'POTENTIAL_LEADER',
            }
        
        # ---- 回踩买点检查 ----
        if existing.get('leader'):
            # 找跟涨股中的回踩机会
            for s in stock_perfs:
                if s['code'] == existing['leader'].get('code'):
                    continue  # 跳过龙头本身
                if 3.0 <= s['pct'] <= 7.0 and s['pullback'] >= 3.0 and s['above_open']:
                    # 涨3-7%、从高点回落≥3%、但没破开盘价 → 回踩买点
                    pullback_signals += 1
                    
                    # 避免重复推送
                    sent_key = f"pullback_{s['code']}_{today}"
                    sent_file = os.path.join(TRACK_PATH, '.narrative_tracker_sent.json')
                    sent = safe_json_load(sent_file, {})
                    if sent_key not in sent:
                        push_lines.append(
                            f"🎯 **回踩可接** | {scan_time}\n"
                            f"板块: {sector} | 龙头: {existing['leader'].get('name','')}\n"
                            f"标的: **{s['name']}**({s['code']})\n"
                            f"  现价{s['price']:.2f} | 涨{s['pct']:+.1f}% | 高点回落{s['pullback']:.1f}%\n"
                            f"  开盘价{s['open']:.2f}(未破) ← 止损参考\n"
                        )
                        sent[sent_key] = scan_time
                        safe_json_save(sent_file, sent)
    
    # 保存龙头追踪数据
    leader_data['last_scan'] = scan_time
    safe_json_save(track_file, leader_data)
    
    # 推送
    if push_lines:
        push_wechat("🎯 龙头追踪", '\n'.join(push_lines), module=MODULE)
    
    if new_leaders or pullback_signals:
        log(f"🎯 龙头扫描 {scan_time}: {new_leaders}个新龙头, {pullback_signals}个回踩信号",
            module=MODULE)
    
    return leader_data


# ══════════════════════════════════════════════
# 功能 3：次日确认
# ══════════════════════════════════════════════

def check_next_day_confirmation(date_str: str = None) -> dict:
    """
    次日竞价阶段(09:26)调用。
    检查昨日龙头是否继续强势。
    """
    today = date_str or get_today_str()
    
    # 找昨日龙头数据
    import glob
    leader_files = sorted(glob.glob(os.path.join(TRACK_PATH, 'narrative_leaders_*.json')))
    # 排除今天的，取最近一个
    leader_files = [f for f in leader_files if today not in f]
    
    if not leader_files:
        return {}
    
    yesterday_data = safe_json_load(leader_files[-1], {})
    yesterday_date = yesterday_data.get('date', '')
    sectors = yesterday_data.get('sectors', {})
    
    if not sectors:
        return {}
    
    log(f"📋 次日确认检查 | 昨日={yesterday_date}", module=MODULE)
    
    # 收集昨日所有龙头的代码
    leader_codes = []
    for sector, info in sectors.items():
        leader = info.get('leader', {})
        if leader and leader.get('code'):
            leader_codes.append(leader['code'])
    
    if not leader_codes:
        return {}
    
    # 拉取竞价快照
    snaps = relay_get_snapshots(leader_codes, module=MODULE)
    if not snaps:
        return {}
    
    snap_map = {}
    for snap in snaps:
        raw_code = snap.get('code', '')
        code = raw_code[2:] if raw_code.startswith(('sh', 'sz')) else raw_code[:6]
        snap_map[code] = snap
    
    push_lines = [f"## 📋 次日确认 | {datetime.datetime.now().strftime('%H:%M')}\n"]
    result = {'date': today, 'confirmations': []}
    
    for sector, info in sectors.items():
        leader = info.get('leader', {})
        code = leader.get('code', '')
        name = leader.get('name', code)
        
        snap = snap_map.get(code, {})
        if not snap:
            continue
        
        price = float(snap.get('price', 0) or 0)
        pre_close = float(snap.get('pre_close', 0) or 0)
        limit_up = float(snap.get('limit_up', 0) or 0)
        
        if price <= 0 or pre_close <= 0:
            continue
        
        pct = (price - pre_close) / pre_close * 100
        is_limit_up = (limit_up > 0 and abs(price - limit_up) < 0.01)
        
        if is_limit_up or pct >= 3.0:
            status = 'SUSTAINED'
            emoji = '✅'
            desc = f"{'连板' if is_limit_up else f'高开{pct:+.1f}%'}确认 → 叙事持续"
        elif pct >= 0:
            status = 'WEAKENING'
            emoji = '⚠️'
            desc = f"平开{pct:+.1f}% → 叙事减弱"
        else:
            status = 'DEAD'
            emoji = '❌'
            desc = f"低开{pct:+.1f}% → 叙事一日游"
        
        confirmation = {
            'sector': sector,
            'leader_code': code,
            'leader_name': name,
            'pct': round(pct, 2),
            'status': status,
        }
        result['confirmations'].append(confirmation)
        
        push_lines.append(f"{emoji} **{name}** {desc}\n  板块: {sector}\n")
    
    # 保存
    nextday_file = os.path.join(TRACK_PATH, f'nextday_confirm_{today}.json')
    safe_json_save(nextday_file, result)
    
    # 推送
    if result['confirmations']:
        # [V23.1精简] 次日确认降为仅日志（Python 3.11 f-string 不能含反斜杠 → 用变量预拼）
        joined = "\n".join(push_lines)
        log(f"📋 次日确认\n{joined}", module=MODULE)
    
    return result


# ══════════════════════════════════════════════
# 对外接口（供调度器和 Brain 使用）
# ══════════════════════════════════════════════

def get_confirmed_sectors(date_str: str = None) -> list:
    """获取已确认的板块列表"""
    today = date_str or get_today_str()
    conf_file = os.path.join(TRACK_PATH, f'prediction_confirmed_{today}.json')
    conf = safe_json_load(conf_file, {})
    return [
        c['sector'] for c in conf.get('confirmations', [])
        if c.get('status') == 'CONFIRMED'
    ]


def get_confirmed_prediction_context(date_str: str = None) -> str:
    """获取确认后的预判上下文（替代原始预判上下文）"""
    today = date_str or get_today_str()
    conf_file = os.path.join(TRACK_PATH, f'prediction_confirmed_{today}.json')
    conf = safe_json_load(conf_file, {})
    
    if not conf or not conf.get('confirmations'):
        # 如果没有确认数据，回退到原始预判
        try:
            from jaeger_news_predictor import get_prediction_context
            return get_prediction_context(date_str)
        except:
            return ''
    
    lines = [f"## 🔮 叙事确认结果（{today}）\n"]
    
    for c in conf.get('confirmations', []):
        status = c.get('status', '')
        sector = c.get('sector', '')
        score  = c.get('score', 0)
        reasons = ', '.join(c.get('reasons', []))
        
        if status == 'CONFIRMED':
            lines.append(f"✅ **{sector}** 叙事确认({score}分) — {reasons}\n")
            top = c.get('top_opener', {})
            if top:
                lines.append(f"   龙头候选: {top.get('name','')} {top.get('pct',0):+.1f}%\n")
        else:
            lines.append(f"❌ **{sector}** 资金未确认 → 伪催化\n")
    
    # 龙头追踪
    track_file = os.path.join(TRACK_PATH, f'narrative_leaders_{today}.json')
    track = safe_json_load(track_file, {})
    if track.get('sectors'):
        lines.append(f"\n### 👑 盘中龙头\n")
        for sector, info in track['sectors'].items():
            leader = info.get('leader', {})
            status = info.get('status', '')
            if leader:
                lines.append(
                    f"- {sector}: **{leader.get('name','')}** "
                    f"{leader.get('pct',0):+.1f}% ({status})\n"
                )
    
    lines.append(
        "\n⚠️ 以上为竞价确认后的叙事。"
        "CONFIRMED 板块有资金进场，优先关注；REJECTED 板块无资金响应，回避。\n"
    )
    
    return '\n'.join(lines)


if __name__ == '__main__':
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'confirm'
    
    if cmd == 'confirm':
        result = confirm_predictions()
        print(json.dumps(result, ensure_ascii=False, indent=2)[:1000])
    elif cmd == 'scan':
        result = scan_leaders()
        print(json.dumps(result, ensure_ascii=False, indent=2)[:1000])
    elif cmd == 'nextday':
        result = check_next_day_confirmation()
        print(json.dumps(result, ensure_ascii=False, indent=2)[:1000])
