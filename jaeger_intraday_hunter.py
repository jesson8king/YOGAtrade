#!/usr/bin/env python3
"""
jaeger_intraday_hunter.py — 盘中热点猎手
YOGA V16.0 新增 | 2026-04-12

三层漏斗架构：
  L1 板块发现（sector_anomaly + radar + limit_up_pool）
  L2 个股筛选（basic_cache + 实时快照 + 红球大单验证）
  L3 回踩等待（不追高，等回踩到位再推送+自动加入Top10）

触发时机：每30分钟 intraday.cycle（09:45~14:15，共7次）
         每30分钟 intraday.tick 检查回踩（穿插于cycle之间）

决策：回踩确认后自动替换Top10中最弱的REJECT票（方案B）
"""

import os
import sys
import csv
import json
import time
import datetime
import traceback
import requests

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

from jaeger_core import (
    log, log_error, push_wechat, safe_json_load, safe_json_save, get_today_str
)
from yoga_hunter_v2_shadow_writer import (
    write_intraday_discovery_snapshots,
    write_intraday_pool_snapshots,
)

MODULE = "IntraHunter"
TRACK_PATH = os.path.join(BASE_PATH, "track")
HUNTER_DIR = os.path.join(TRACK_PATH, "intraday_hunter")

# ─── 配置 ────────────────────────────────────────────────────
# L1 板块发现阈值
L1_MIN_SECTOR_PCT   = 2.5    # 板块涨幅≥2.5%
L1_MIN_NET_INFLOW   = 3e8    # 板块净流入≥3亿
L1_MAX_NEW_SECTORS  = 3      # 每轮最多发现3个新板块

# L2 个股筛选阈值
L2_MIN_PCT           = 1.0   # 个股涨幅≥1%
L2_MAX_PCT           = 7.0   # 个股涨幅≤7% (避免追涨停)
L2_MIN_AMOUNT        = 3000  # 成交额≥3000万
L2_MIN_CIRC_MV       = 30    # 流通市值≥30亿
L2_MAX_CIRC_MV       = 500   # 流通市值≤500亿
L2_MIN_ACTIVE_BUY    = 55    # 主动买占比≥55%（红球验证）
L2_MAX_PER_SECTOR    = 3     # 每板块最多3只候选

# L3 回踩等待阈值
L3_PULLBACK_MIN      = 2.0   # 回撤≥2%触发信号
L3_PULLBACK_MAX      = 5.0   # 回撤≥5%移除（板块消退）
L3_MAX_WAIT_MINUTES  = 120   # 最大等待120分钟
L3_BREAK_OPEN_REMOVE = True  # 破开盘价移除

# 安全阀
MAX_INTRADAY_ADD     = 2     # 盘中最多新增2只
FREEZE_HOUR          = 14    # 14:00后不再接受新增
FREEZE_MINUTE        = 0


def _now():
    return datetime.datetime.now()


def _today():
    return _now().strftime("%Y%m%d")


def _ensure_dir():
    os.makedirs(HUNTER_DIR, exist_ok=True)


def _discoveries_file(date_str=None):
    return os.path.join(HUNTER_DIR, f"discoveries_{date_str or _today()}.json")


def _pullback_file(date_str=None):
    return os.path.join(HUNTER_DIR, f"pullback_pool_{date_str or _today()}.json")


def _signals_file(date_str=None):
    return os.path.join(HUNTER_DIR, f"signals_{date_str or _today()}.json")


def _review_file(date_str=None):
    return os.path.join(HUNTER_DIR, f"daily_review_{date_str or _today()}.json")


# ═════════════════════════════════════════════════════════════
# 基础数据加载
# ═════════════════════════════════════════════════════════════

def _load_basic_cache():
    """加载 basic_cache.csv → {symbol: {name, industry, circ_mv, ...}}"""
    cache = {}
    csv_path = os.path.join(BASE_PATH, "basic_cache.csv")
    if not os.path.exists(csv_path):
        log(f"[{MODULE}] ⚠️ basic_cache.csv 不存在", level="warn")
        return cache
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                symbol = row.get("symbol", "")
                if symbol:
                    cache[symbol] = row
    except Exception as e:
        log_error(f"[{MODULE}] basic_cache 加载失败: {e}")
    return cache


def _load_sector_filter():
    """加载避雷板块列表"""
    sf = safe_json_load(os.path.join(TRACK_PATH, "sector_filter.json"), {})
    return set(sf.get("avoid_sectors", []))


def _load_top10_codes():
    """加载当前Top10的ts_code列表"""
    try:
        import yoga_state
        state = yoga_state.load()
        top10 = state.get("top10", [])
        return {item.get("ts_code", item.get("code", "")) for item in top10}
    except Exception:
        return set()


def _load_predictions():
    """加载昨晚消息预判的板块列表（用于排除已知板块）"""
    today = _today()
    pred_file = os.path.join(TRACK_PATH, f"news_prediction_{today}.json")
    pred = safe_json_load(pred_file, {})
    sectors = set()
    for item in pred.get("predictions", []):
        for s in item.get("sectors", []):
            sectors.add(s)
    return sectors


def _get_relay_snapshot(codes):
    """从relay获取实时行情快照"""
    if not codes:
        return {}
    try:
        relay_codes = []
        code_map = {}
        for c in codes:
            symbol = c.split(".")[0] if "." in c else c
            prefix = "sh" if c.endswith(".SH") or symbol.startswith("6") else "sz"
            relay_code = f"{prefix}{symbol}"
            relay_codes.append(relay_code)
            code_map[relay_code] = c
            code_map[symbol] = c

        resp = requests.post(
            "http://127.0.0.1:5088/api/snapshot/batch",
            json={"codes": relay_codes},
            timeout=15
        )
        if resp.status_code != 200:
            return {}
        data = resp.json()
        result = {}
        for item in data if isinstance(data, list) else data.get("data", []):
            code = item.get("code", "")
            ts_code = code_map.get(code, code_map.get(code.replace("sh", "").replace("sz", ""), code))
            result[ts_code] = item
        return result
    except Exception as e:
        log_error(f"[{MODULE}] relay快照失败: {e}")
        return {}


# ═════════════════════════════════════════════════════════════
# L1 — 板块发现层
# ═════════════════════════════════════════════════════════════

def layer1_discover(predicted_sectors=None, prev_discoveries=None):
    """
    L1: 从KPL板块异动中发现非预判的新兴板块
    
    Returns: [{'sector_code', 'sector_name', 'pct', 'net_inflow', 'score', 'reason'}]
    """
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception as e:
        log_error(f"[{MODULE}] KPL客户端不可用: {e}")
        return []

    predicted = predicted_sectors or set()
    prev_found = prev_discoveries or set()

    discoveries = []

    # ── 源1: sector_anomaly 268板块实时 ──
    sector_data = kpl.get_sector_anomaly()
    if sector_data and "list" in sector_data:
        for item in sector_data["list"]:
            if not isinstance(item, list) or len(item) < 10:
                continue
            sector_code = str(item[0])
            sector_name = str(item[1])
            pct = float(item[3]) if item[3] else 0
            net_inflow = float(item[6]) if item[6] else 0

            # 跳过已知板块和已发现板块
            if sector_name in predicted or sector_name in prev_found:
                continue

            # 基本门槛
            if pct < L1_MIN_SECTOR_PCT or net_inflow < L1_MIN_NET_INFLOW:
                continue

            score = 0
            reasons = []

            # 涨幅评分
            if pct >= 5.0:
                score += 40
                reasons.append(f"涨{pct:.1f}%爆发")
            elif pct >= 3.5:
                score += 30
                reasons.append(f"涨{pct:.1f}%强势")
            else:
                score += 20
                reasons.append(f"涨{pct:.1f}%启动")

            # 净流入评分
            inflow_yi = net_inflow / 1e8
            if inflow_yi >= 10:
                score += 30
                reasons.append(f"净流入{inflow_yi:.1f}亿巨量")
            elif inflow_yi >= 5:
                score += 20
                reasons.append(f"净流入{inflow_yi:.1f}亿")
            else:
                score += 10
                reasons.append(f"净流入{inflow_yi:.1f}亿")

            # [V25.1] 概念映射深度验证 — 概念成分股数量反映板块厚度
            try:
                from kpl_concept_map import get_concept_map
                _cmap = get_concept_map()
                if _cmap.loaded:
                    _concept_stocks = _cmap.get_concept_stocks(sector_name)
                    if not _concept_stocks:
                        _concept_stocks = _cmap.find_stocks_by_concept_fuzzy(
                            sector_name.replace("概念", "").replace("板块", ""))
                    _cs_count = len(_concept_stocks)
                    if _cs_count >= 50:
                        score += 15
                        reasons.append(f"概念厚度{_cs_count}只(强)")
                    elif _cs_count >= 20:
                        score += 8
                        reasons.append(f"概念厚度{_cs_count}只")
                    elif _cs_count > 0:
                        score += 3
                        reasons.append(f"概念{_cs_count}只")
            except Exception:
                pass

            discoveries.append({
                "sector_code": sector_code,
                "sector_name": sector_name,
                "pct": pct,
                "net_inflow": net_inflow,
                "net_inflow_yi": round(inflow_yi, 2),
                "score": score,
                "reason": " | ".join(reasons),
                "source": "sector_anomaly",
                "discovered_at": _now().strftime("%H:%M:%S")
            })

    # ── 源2: limit_up_pool 涨停池 → 反查板块 ──
    limit_data = kpl.get_limit_up_pool()
    if limit_data and "info" in limit_data:
        sector_limit_count = {}
        for item in limit_data["info"]:
            if isinstance(item, list) and len(item) > 5:
                # item[5] 是板块概念
                sector_tag = str(item[5]) if item[5] else ""
                if sector_tag:
                    primary = sector_tag.split("、")[0].strip()
                    if primary and primary not in predicted and primary not in prev_found:
                        sector_limit_count[primary] = sector_limit_count.get(primary, 0) + 1

        # 有≥2只涨停的非预判板块，值得关注
        for sector, count in sector_limit_count.items():
            if count >= 2:
                # 检查是否已在discoveries中
                existing = {d["sector_name"] for d in discoveries}
                if sector not in existing:
                    discoveries.append({
                        "sector_code": "",
                        "sector_name": sector,
                        "pct": 0,
                        "net_inflow": 0,
                        "net_inflow_yi": 0,
                        "score": 25 + count * 10,
                        "reason": f"{count}只涨停(涨停池反查)",
                        "source": "limit_up_pool",
                        "discovered_at": _now().strftime("%H:%M:%S")
                    })

    # ── 源3: radar 异动雷达增强 ──
    radar_data = kpl.get_radar()
    if radar_data and "list" in radar_data:
        # 统计雷达涉及的板块（补强已发现板块的信心）
        for disc in discoveries:
            name = disc["sector_name"]
            radar_hits = sum(
                1 for r in radar_data["list"]
                if isinstance(r, dict) and name in r.get("content", "")
            )
            if radar_hits > 0:
                disc["score"] += min(radar_hits * 5, 15)
                disc["reason"] += f" | 雷达{radar_hits}条"
            
            # 检查封涨大减（风险标记）
            danger_hits = sum(
                1 for r in radar_data["list"]
                if isinstance(r, dict) and r.get("status") == "封涨大减"
                and name in r.get("content", "")
            )
            if danger_hits > 0:
                disc["radar_risk"] = True
                disc["reason"] += f" | ⚠️封涨大减{danger_hits}"

    # ── [V17.4] 源4: get_interval_stats 资金密度验证 ──
    if discoveries:
        try:
            from kaipanla_client import get_client as _kpl_client
            kpl_inst = _kpl_client()
            today_dt = datetime.datetime.now()
            end_date = today_dt.strftime('%Y-%m-%d')
            start_date = (today_dt - datetime.timedelta(days=3)).strftime('%Y-%m-%d')

            for disc in discoveries:
                plate_id = disc.get('sector_code', '')
                if not plate_id:
                    continue
                try:
                    interval = kpl_inst.get_interval_stats(plate_id, start_date, end_date)
                    if interval and interval.get('List'):
                        items = interval['List']
                        total_net = 0
                        for item in items[:30]:
                            if isinstance(item, list) and len(item) > 6:
                                net = float(item[6] or 0)
                                total_net += net
                        avg_net_yi = total_net / max(len(items), 1) / 1e8
                        if avg_net_yi > 1:
                            disc['score'] += 15
                            disc['reason'] += f" | 区间密度{avg_net_yi:.1f}亿/股"
                        elif avg_net_yi > 0.3:
                            disc['score'] += 8
                            disc['reason'] += f" | 区间密度{avg_net_yi:.2f}亿/股"
                        disc['interval_density'] = round(avg_net_yi, 2)
                except Exception:
                    pass
        except Exception:
            pass

    # 按score排序，取Top N
    discoveries.sort(key=lambda x: x["score"], reverse=True)
    result = discoveries[:L1_MAX_NEW_SECTORS]

    if result:
        log(f"[{MODULE}] L1发现 {len(result)} 个新兴板块: " +
            ", ".join(f"{d['sector_name']}({d['score']}分)" for d in result))

    return result


# ═════════════════════════════════════════════════════════════
# L2 — 个股筛选层
# ═════════════════════════════════════════════════════════════

def layer2_screen(discoveries, basic_cache=None, avoid_sectors=None, top10_codes=None):
    """
    L2: 从发现的板块中筛选符合条件的个股候选
    
    Returns: [{'ts_code', 'symbol', 'name', 'industry', 'sector', 'pct', 'amount',
               'circ_mv', 'active_buy_pct', 'l2_score', 'reason'}]
    """
    if not discoveries:
        return []

    basic = basic_cache or _load_basic_cache()
    avoid = avoid_sectors or _load_sector_filter()
    existing_codes = top10_codes or _load_top10_codes()

    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception:
        kpl = None

    candidates = []

    for disc in discoveries:
        sector_name = disc["sector_name"]
        
        # [V25.1] 优先使用概念映射精确匹配（覆盖率 >90%）
        sector_stocks = []
        try:
            from kpl_concept_map import get_concept_map
            cmap = get_concept_map()
            concept_codes = cmap.get_concept_stocks(sector_name)
            if not concept_codes:
                # 模糊概念查找
                concept_codes = cmap.find_stocks_by_concept_fuzzy(sector_name.replace("概念", "").replace("板块", ""))
            
            if concept_codes:
                for code in concept_codes:
                    if code in basic:
                        info = basic[code]
                        ts_code = info.get("ts_code", f"{code}.SZ")
                        if ts_code in existing_codes:
                            continue
                        industry = info.get("industry", "")
                        if industry in avoid:
                            continue
                        sector_stocks.append({
                            "ts_code": ts_code,
                            "symbol": code,
                            "name": info.get("name", ""),
                            "industry": industry,
                            "sector": sector_name,
                            "circ_mv": float(info.get("circ_mv", 0) or 0),
                        })
                if sector_stocks:
                    log(f"[{MODULE}] L2 {sector_name}: 概念映射命中 {len(sector_stocks)} 只(共{len(concept_codes)}只)")
        except ImportError:
            pass  # 概念映射不可用，走下方 fallback
        
        # Fallback: 从 basic_cache 行业名模糊匹配
        if not sector_stocks:
            for symbol, info in basic.items():
                industry = info.get("industry", "")
                if sector_name in industry or industry in sector_name:
                    ts_code = info.get("ts_code", f"{symbol}.SZ")
                    if ts_code in existing_codes:
                        continue
                    if industry in avoid:
                        continue
                    sector_stocks.append({
                        "ts_code": ts_code,
                        "symbol": symbol,
                        "name": info.get("name", ""),
                        "industry": industry,
                        "sector": sector_name,
                        "circ_mv": float(info.get("circ_mv", 0) or 0),
                    })

        if not sector_stocks:
            # 最后的宽泛匹配
            for symbol, info in basic.items():
                name = info.get("name", "")
                industry = info.get("industry", "")
                keywords = sector_name.replace("概念", "").replace("板块", "")
                if len(keywords) >= 2:
                    if keywords in name or keywords in industry:
                        ts_code = info.get("ts_code", f"{symbol}.SZ")
                        if ts_code not in existing_codes and industry not in avoid:
                            sector_stocks.append({
                                "ts_code": ts_code,
                                "symbol": symbol,
                                "name": info.get("name", ""),
                                "industry": industry,
                                "sector": sector_name,
                                "circ_mv": float(info.get("circ_mv", 0) or 0),
                            })

        if not sector_stocks:
            log(f"[{MODULE}] L2 {sector_name}: 无匹配成分股，跳过")
            continue

        # 流通市值预筛
        filtered = [
            s for s in sector_stocks
            if L2_MIN_CIRC_MV <= (s["circ_mv"] / 10000 if s["circ_mv"] > 10000 else s["circ_mv"]) <= L2_MAX_CIRC_MV
        ]
        if not filtered:
            # 放宽市值限制
            filtered = sector_stocks[:20]

        # 获取实时行情
        ts_codes = [s["ts_code"] for s in filtered[:30]]
        snapshots = _get_relay_snapshot(ts_codes)

        sector_candidates = []
        for stock in filtered:
            ts_code = stock["ts_code"]
            snap = snapshots.get(ts_code, {})
            if not snap:
                continue

            pct = float(snap.get("pct_chg", snap.get("changepercent", 0)) or 0)
            amount = float(snap.get("amount", snap.get("turnover", 0)) or 0)
            current = float(snap.get("price", snap.get("trade", 0)) or 0)
            open_price = float(snap.get("open", 0) or 0)
            high = float(snap.get("high", 0) or 0)

            # 涨跌幅过滤
            if pct < L2_MIN_PCT or pct > L2_MAX_PCT:
                continue

            # 成交额过滤（单位统一判断）
            amount_wan = amount if amount < 1e8 else amount / 1e4
            if amount_wan < L2_MIN_AMOUNT:
                continue

            l2_score = 0
            reasons = []

            # 涨幅评分
            if pct >= 5:
                l2_score += 25
            elif pct >= 3:
                l2_score += 20
            else:
                l2_score += 10
            reasons.append(f"涨{pct:.1f}%")

            # 红球大单验证（KPL L2数据）
            active_buy_pct = 0
            if kpl:
                try:
                    symbol = stock["symbol"]
                    rb = kpl.get_red_ball(symbol)
                    if rb:
                        zjb = float(rb.get("ZJB", 0) or 0)
                        zjs = abs(float(rb.get("ZJS", 0) or 0))
                        ab = float(rb.get("activeBuy", 0) or 0)
                        pb = float(rb.get("passiveBuy", 0) or 0)
                        total_buy = ab + pb
                        if total_buy > 0:
                            active_buy_pct = round(ab / total_buy * 100, 1)
                        
                        if active_buy_pct >= 70:
                            l2_score += 30
                            reasons.append(f"主动买{active_buy_pct:.0f}%强")
                        elif active_buy_pct >= L2_MIN_ACTIVE_BUY:
                            l2_score += 20
                            reasons.append(f"主动买{active_buy_pct:.0f}%")
                        elif active_buy_pct > 0 and active_buy_pct < 40:
                            # 主动买太低，排除
                            continue
                        
                        # 大单净流入
                        if zjb > 0:
                            net_yi = zjb / 1e8
                            l2_score += min(int(net_yi * 5), 15)
                            reasons.append(f"红球净入{net_yi:.1f}亿")
                except Exception:
                    pass  # 红球数据不可用不影响筛选

            # [V25.1] 概念密度评分 — 精准概念股历史表现最优
            try:
                from kpl_concept_map import get_concept_map
                _cmap = get_concept_map()
                if _cmap.loaded:
                    _stock_concepts = _cmap.get_stock_concepts(stock["symbol"])
                    _cc = len(_stock_concepts)
                    if 3 <= _cc <= 8:
                        l2_score += 10
                        reasons.append(f"精准概念({_cc})")
                    elif _cc >= 15:
                        l2_score -= 5
                        reasons.append(f"概念泛滥({_cc})")
            except Exception:
                pass

            sector_candidates.append({
                "ts_code": ts_code,
                "symbol": stock["symbol"],
                "name": stock["name"],
                "industry": stock["industry"],
                "sector": sector_name,
                "sector_score": disc["score"],
                "pct": round(pct, 2),
                "amount": amount,
                "circ_mv": stock["circ_mv"],
                "current_price": current,
                "open_price": open_price,
                "high_price": high,
                "active_buy_pct": active_buy_pct,
                "l2_score": l2_score,
                "reason": " | ".join(reasons),
                "discovered_at": _now().strftime("%H:%M:%S"),
            })

        # 每板块取Top3
        sector_candidates.sort(key=lambda x: x["l2_score"], reverse=True)
        top_picks = sector_candidates[:L2_MAX_PER_SECTOR]
        candidates.extend(top_picks)

        if top_picks:
            log(f"[{MODULE}] L2 {sector_name}: 筛出 {len(top_picks)} 只 — " +
                ", ".join(f"{c['name']}({c['l2_score']}分)" for c in top_picks))

    return candidates


# ═════════════════════════════════════════════════════════════
# L3 — 回踩等待层
# ═════════════════════════════════════════════════════════════

def layer3_add_to_pool(candidates):
    """将L2筛出的候选加入回踩等待池"""
    _ensure_dir()
    pool = safe_json_load(_pullback_file(), {"date": _today(), "pool": []})
    
    existing_codes = {item["ts_code"] for item in pool.get("pool", [])}
    added = 0
    
    for c in candidates:
        if c["ts_code"] in existing_codes:
            continue
        pool_item = {
            "ts_code": c["ts_code"],
            "symbol": c["symbol"],
            "name": c["name"],
            "sector": c["sector"],
            "entry_price": 0,  # 回踩触发价（待填）
            "open_price": c["open_price"],
            "high_price": c["high_price"],
            "current_price": c["current_price"],
            "pct_at_discovery": c["pct"],
            "active_buy_pct": c["active_buy_pct"],
            "l2_score": c["l2_score"],
            "sector_score": c.get("sector_score", 0),
            "reason": c["reason"],
            "added_at": _now().strftime("%H:%M:%S"),
            "status": "WATCHING",  # WATCHING / TRIGGERED / EXPIRED / REMOVED
        }
        pool["pool"].append(pool_item)
        existing_codes.add(c["ts_code"])
        added += 1

    if added > 0:
        safe_json_save(_pullback_file(), pool)
        log(f"[{MODULE}] L3 新增 {added} 只到回踩等待池 (池中共 {len(pool['pool'])} 只)")
    
    return added


def layer3_check_pullback():
    """
    检查回踩等待池中的候选是否满足回踩条件
    
    Returns: [triggered_items] — 回踩到位的候选
    """
    pool = safe_json_load(_pullback_file(), {"date": _today(), "pool": []})
    if not pool.get("pool"):
        return []

    watching = [item for item in pool["pool"] if item["status"] == "WATCHING"]
    if not watching:
        return []

    # 检查冻结时间
    now = _now()
    if now.hour >= FREEZE_HOUR and now.minute >= FREEZE_MINUTE:
        log(f"[{MODULE}] L3 ⏸ 已过 {FREEZE_HOUR}:{FREEZE_MINUTE:02d} 冻结时间，不再触发新信号")
        return []

    # 检查今日已加入数
    signals = safe_json_load(_signals_file(), {"date": _today(), "signals": []})
    today_added = len(signals.get("signals", []))
    if today_added >= MAX_INTRADAY_ADD:
        log(f"[{MODULE}] L3 ⏸ 今日已加入 {today_added} 只，达上限 {MAX_INTRADAY_ADD}")
        return []

    remaining_slots = MAX_INTRADAY_ADD - today_added

    # 获取最新快照
    ts_codes = [item["ts_code"] for item in watching]
    snapshots = _get_relay_snapshot(ts_codes)

    triggered = []
    removed = []

    for item in watching:
        ts_code = item["ts_code"]
        snap = snapshots.get(ts_code, {})
        if not snap:
            continue

        current = float(snap.get("price", snap.get("trade", 0)) or 0)
        high = float(snap.get("high", 0) or 0)
        open_price = item["open_price"]

        if current <= 0 or high <= 0:
            continue

        # 更新日内高点
        if high > item.get("high_price", 0):
            item["high_price"] = high

        actual_high = item["high_price"]
        
        # 计算回撤幅度
        if actual_high > 0:
            pullback_pct = (actual_high - current) / actual_high * 100
        else:
            pullback_pct = 0

        # 检查超时
        try:
            added_time = datetime.datetime.strptime(
                f"{_today()} {item['added_at']}", "%Y%m%d %H:%M:%S"
            )
            elapsed = (now - added_time).total_seconds() / 60
        except Exception:
            elapsed = 0

        if elapsed > L3_MAX_WAIT_MINUTES:
            item["status"] = "EXPIRED"
            item["removed_reason"] = f"等待超时({int(elapsed)}min)"
            removed.append(item)
            continue

        # 破开盘价检查
        if L3_BREAK_OPEN_REMOVE and open_price > 0 and current < open_price:
            item["status"] = "REMOVED"
            item["removed_reason"] = f"破开盘价({current:.2f}<{open_price:.2f})"
            removed.append(item)
            continue

        # 回撤过大 → 板块消退
        if pullback_pct >= L3_PULLBACK_MAX:
            item["status"] = "REMOVED"
            item["removed_reason"] = f"回撤{pullback_pct:.1f}%过大"
            removed.append(item)
            continue

        # ★ 回踩到位信号
        if pullback_pct >= L3_PULLBACK_MIN:
            item["status"] = "TRIGGERED"
            item["trigger_price"] = current
            item["trigger_time"] = now.strftime("%H:%M:%S")
            item["pullback_pct"] = round(pullback_pct, 2)
            triggered.append(item)
            
            if len(triggered) >= remaining_slots:
                break  # 达到今日上限

    # 保存池状态
    safe_json_save(_pullback_file(), pool)

    if removed:
        log(f"[{MODULE}] L3 移除 {len(removed)} 只: " +
            ", ".join(f"{r['name']}({r.get('removed_reason','')})" for r in removed))

    if triggered:
        log(f"[{MODULE}] L3 🎯 回踩到位 {len(triggered)} 只: " +
            ", ".join(f"{t['name']}(回撤{t['pullback_pct']}%)" for t in triggered))

    return triggered


def _handle_triggered(triggered_items):
    """
    处理回踩到位的候选：推送企微 + 自动加入Top10（替换最弱REJECT票）
    """
    if not triggered_items:
        return

    _ensure_dir()
    signals = safe_json_load(_signals_file(), {"date": _today(), "signals": []})

    for item in triggered_items:
        # ── 1. 推送企微 ──
        title = f"🎯 回踩可接 | {item['name']}({item['sector']})"
        content = (
            f"板块: {item['sector']}(板块分{item.get('sector_score', '?')})\n"
            f"日内高点: +{item.get('pct_at_discovery', 0):.1f}% → 当前回撤{item['pullback_pct']:.1f}%\n"
            f"当前价: {item['trigger_price']:.2f} | 开盘价: {item['open_price']:.2f} 未破 ✅\n"
            f"红球主动买: {item.get('active_buy_pct', 0):.0f}% | L2评分: {item['l2_score']}\n"
            f"⚠️ 盘中发现票，轻仓试探 | 自动加入Top10替换中..."
        )
        push_wechat(title, content, module=MODULE)

        # ── 2. 自动加入Top10（替换最弱REJECT票）──
        joined = _auto_join_top10(item)

        # ── 3. 记录信号 ──
        signal = {
            "ts_code": item["ts_code"],
            "name": item["name"],
            "sector": item["sector"],
            "trigger_price": item["trigger_price"],
            "trigger_time": item["trigger_time"],
            "pullback_pct": item["pullback_pct"],
            "active_buy_pct": item.get("active_buy_pct", 0),
            "joined_top10": joined,
            "open_price": item["open_price"],
        }
        signals["signals"].append(signal)

    safe_json_save(_signals_file(), signals)


def _auto_join_top10(item):
    """
    自动替换Top10中最弱的REJECT票
    
    Returns: bool — 是否成功加入
    """
    try:
        import yoga_state
        state = yoga_state.load()
        top10 = state.get("top10", [])
        
        if not top10:
            log(f"[{MODULE}] Top10为空，无法加入")
            return False

        # 检查是否已有盘中加入标记
        intraday_count = sum(1 for t in top10 if t.get("_intraday_joined"))
        if intraday_count >= MAX_INTRADAY_ADD:
            log(f"[{MODULE}] 盘中已加入 {intraday_count} 只，达上限")
            return False

        # 找最弱的REJECT票
        reject_items = [
            (i, t) for i, t in enumerate(top10)
            if t.get("action") == "REJECT" or t.get("brain_action") == "REJECT"
        ]

        if not reject_items:
            # 没有REJECT票，找WATCH中分数最低的
            watch_items = [
                (i, t) for i, t in enumerate(top10)
                if t.get("action") == "WATCH" or t.get("brain_action") == "WATCH"
            ]
            if not watch_items:
                log(f"[{MODULE}] Top10中无REJECT/WATCH票可替换")
                push_wechat(
                    f"⚠️ 猎手无法替换 | {item['name']}",
                    "Top10全是BUY票，无可替换位置。已记录但未加入。",
                    module=MODULE
                )
                return False
            # 按inst_score排序，取最低的
            watch_items.sort(key=lambda x: x[1].get("inst_score", 0))
            replace_idx, replaced = watch_items[0]
        else:
            # 按inst_score排序，取最低的
            reject_items.sort(key=lambda x: x[1].get("inst_score", 0))
            replace_idx, replaced = reject_items[0]

        # 检查BUY票不可替换
        if replaced.get("action") == "BUY" or replaced.get("brain_action") == "BUY":
            log(f"[{MODULE}] ⚡ 安全阀: BUY票不可替换")
            return False

        replaced_name = replaced.get("name", replaced.get("ts_code", "?"))

        # 构建新项
        new_item = {
            "ts_code": item["ts_code"],
            "code": item["symbol"],
            "name": item["name"],
            "source": f"intraday_hunter_{item['sector']}",
            "inst_score": item.get("l2_score", 50),
            "factor_score": 0,
            "action": "WATCH",  # 盘中加入默认WATCH，等次日Brain深判
            "brain_action": "WATCH",
            "entry_zone": [item["trigger_price"] * 0.995, item["trigger_price"] * 1.005],
            "stop_loss": item["open_price"] * 0.97,
            "_intraday_joined": True,
            "_intraday_time": _now().strftime("%H:%M:%S"),
            "_intraday_sector": item["sector"],
            "_replaced": replaced_name,
        }

        top10[replace_idx] = new_item
        state["top10"] = top10

        # 写回统一状态中心，确保 ai_focus.json 等 legacy 文件同步刷新。
        import yoga_state
        yoga_state.save(state)

        log(f"[{MODULE}] ✅ {item['name']} 加入Top10，替换 {replaced_name}")
        push_wechat(
            f"🔄 Top10更新 | {item['name']} ← {replaced_name}",
            f"盘中猎手回踩确认后自动替换\n"
            f"新: {item['name']}({item['sector']}) 回撤{item['pullback_pct']:.1f}%\n"
            f"旧: {replaced_name}(REJECT/WATCH最弱分)\n"
            f"默认WATCH，明日Brain深判",
            module=MODULE
        )
        return True

    except Exception as e:
        log_error(f"[{MODULE}] 加入Top10失败: {e}")
        traceback.print_exc()
        return False


# ═════════════════════════════════════════════════════════════
# 主入口
# ═════════════════════════════════════════════════════════════

def run_cycle(date_str=None, test_mode=False):
    """
    猎手主循环（每30分钟调用一次）
    L1发现 → L2筛选 → 加入L3回踩池
    """
    today = date_str or _today()
    _ensure_dir()

    log(f"[{MODULE}] ═══ 盘中猎手 cycle 开始 ═══")

    # 加载历史发现（避免重复）
    disc_data = safe_json_load(_discoveries_file(today), {"date": today, "discoveries": [], "scans": []})
    prev_found = {d["sector_name"] for d in disc_data.get("discoveries", [])}
    predicted = _load_predictions()

    # ── L1 板块发现 ──
    new_discoveries = layer1_discover(
        predicted_sectors=predicted,
        prev_discoveries=prev_found
    )

    if new_discoveries:
        disc_data["discoveries"].extend(new_discoveries)
        disc_data["scans"].append({
            "time": _now().strftime("%H:%M:%S"),
            "found": len(new_discoveries),
            "sectors": [d["sector_name"] for d in new_discoveries]
        })
        safe_json_save(_discoveries_file(today), disc_data)
        write_intraday_discovery_snapshots(today, new_discoveries)

        # ── L2 个股筛选 ──
        basic = _load_basic_cache()
        avoid = _load_sector_filter()
        top10 = _load_top10_codes()

        candidates = layer2_screen(
            new_discoveries,
            basic_cache=basic,
            avoid_sectors=avoid,
            top10_codes=top10
        )

        if candidates:
            write_intraday_pool_snapshots(today, candidates)
            # ── 加入L3回踩池 ──
            layer3_add_to_pool(candidates)

            # 推送发现通知（不推送个股，只报板块）
            sectors_str = "\n".join(
                f"  {d['sector_name']} (+{d['pct']:.1f}%, 净入{d['net_inflow_yi']:.1f}亿, {d['score']}分)"
                for d in new_discoveries
            )
            candidates_str = "\n".join(
                f"  {c['name']}({c['symbol']}) +{c['pct']:.1f}% 主动买{c['active_buy_pct']:.0f}%"
                for c in candidates[:6]
            )
            push_wechat(
                f"🔍 盘中发现 | {len(new_discoveries)}板块 {len(candidates)}候选",
                f"新兴板块:\n{sectors_str}\n候选观察:\n{candidates_str}\n→ 等待回踩中...",
                module=MODULE
            )
    else:
        disc_data["scans"].append({
            "time": _now().strftime("%H:%M:%S"),
            "found": 0,
            "sectors": []
        })
        safe_json_save(_discoveries_file(today), disc_data)
        log(f"[{MODULE}] L1 本轮无新发现")

    log(f"[{MODULE}] ═══ 盘中猎手 cycle 结束 ═══")


def run_tick(date_str=None, test_mode=False):
    """
    回踩检查（每30分钟调用一次，穿插于cycle之间）
    检查L3池 → 回踩到位 → 推送+自动加入Top10
    """
    log(f"[{MODULE}] ─── 回踩检查 tick 开始 ───")

    triggered = layer3_check_pullback()
    if triggered:
        _handle_triggered(triggered)

    log(f"[{MODULE}] ─── 回踩检查 tick 结束 (触发: {len(triggered)}) ───")
    return triggered


def run_daily_review(date_str=None):
    """日终复盘：汇总今日发现→结果"""
    today = date_str or _today()
    _ensure_dir()

    disc = safe_json_load(_discoveries_file(today), {})
    signals = safe_json_load(_signals_file(today), {})
    pool = safe_json_load(_pullback_file(today), {})

    review = {
        "date": today,
        "summary": {
            "total_discoveries": len(disc.get("discoveries", [])),
            "total_scans": len(disc.get("scans", [])),
            "total_signals": len(signals.get("signals", [])),
            "total_in_pool": len(pool.get("pool", [])),
            "watching": sum(1 for p in pool.get("pool", []) if p.get("status") == "WATCHING"),
            "triggered": sum(1 for p in pool.get("pool", []) if p.get("status") == "TRIGGERED"),
            "expired": sum(1 for p in pool.get("pool", []) if p.get("status") == "EXPIRED"),
            "removed": sum(1 for p in pool.get("pool", []) if p.get("status") == "REMOVED"),
            "joined_top10": sum(1 for s in signals.get("signals", []) if s.get("joined_top10")),
        },
        "discoveries": disc.get("discoveries", []),
        "signals": signals.get("signals", []),
    }

    safe_json_save(_review_file(today), review)
    log(f"[{MODULE}] 日终复盘: 发现{review['summary']['total_discoveries']}板块, "
        f"触发{review['summary']['total_signals']}信号, "
        f"加入Top10:{review['summary']['joined_top10']}")

    return review


# ═════════════════════════════════════════════════════════════
# CLI
# ═════════════════════════════════════════════════════════════



# ============================================================
# V17.2+ KPL 即将涨停信号源
# ============================================================

def scan_kpl_about_to_limitup():
    """
    [V17.2+] 扫描KPL即将涨停信号
    返回: [{code, name, pct, seal_amount, sectors}, ...]
    """
    try:
        from kaipanla_client import get_client
        kpl = get_client()
        data = kpl.get_about_to_limit_up()
        if not data or not data.get('list'):
            return []
        
        results = []
        for item in data['list']:
            if isinstance(item, list) and len(item) >= 4:
                results.append({
                    'code': str(item[0]),
                    'name': str(item[1]) if len(item) > 1 else '',
                    'price': item[2] if len(item) > 2 else 0,
                    'pct': item[3] if len(item) > 3 else 0,
                    'seal_amount': item[4] if len(item) > 4 else 0,
                    'sectors': str(item[5]) if len(item) > 5 else '',
                    'source': 'KPL_JJZT'
                })
        
        print(f"  [KPL] 即将涨停: {len(results)}只")
        return results
    except Exception as e:
        print(f"  [KPL] 即将涨停扫描失败: {e}")
        return []




if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="盘中热点猎手 V16.0")
    parser.add_argument("action", nargs="?", default="cycle",
                       choices=["cycle", "tick", "review", "test"],
                       help="cycle=L1L2发现, tick=L3回踩检查, review=日终复盘, test=完整测试")
    args = parser.parse_args()

    if args.action == "cycle":
        run_cycle()
    elif args.action == "tick":
        run_tick()
    elif args.action == "review":
        run_daily_review()
    elif args.action == "test":
        print("=== 盘中猎手完整测试 ===")
        print("\n[1/3] L1 板块发现...")
        discoveries = layer1_discover()
        print(f"  发现 {len(discoveries)} 个板块")
        for d in discoveries:
            print(f"    {d['sector_name']}: {d['score']}分 | {d['reason']}")

        if discoveries:
            print(f"\n[2/3] L2 个股筛选...")
            candidates = layer2_screen(discoveries)
            print(f"  筛出 {len(candidates)} 只候选")
            for c in candidates:
                print(f"    {c['name']}({c['symbol']}) +{c['pct']:.1f}% "
                      f"主动买{c['active_buy_pct']:.0f}% L2分{c['l2_score']}")
            
            if candidates:
                print(f"\n[3/3] L3 加入回踩池...")
                added = layer3_add_to_pool(candidates)
                print(f"  加入 {added} 只到回踩池")

        print("\n=== 测试完成 ===")
