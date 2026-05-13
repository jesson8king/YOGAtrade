#!/usr/bin/env python3
"""
kaipanla_collector.py — 开盘啦盘中数据采集守护
YOGA V15.0 | 交易时间内按时间表采集数据并缓存
"""

import os, sys, json, time, datetime, logging

sys.path.insert(0, "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
from kaipanla_client import get_client

logger = logging.getLogger("kpl_collector")
BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
TRACK = os.path.join(BASE, "track", "kaipanla")
os.makedirs(TRACK, exist_ok=True)

def _today():
    return datetime.datetime.now().strftime("%Y%m%d")

def _now():
    return datetime.datetime.now()

def _log(msg):
    print(f"  [KPL-Collector] {_now().strftime('%H:%M:%S')} {msg}", flush=True)

def _save(name, data):
    fp = os.path.join(TRACK, f"{name}_{_today()}.json")
    with open(fp, "w") as f:
        json.dump(data, f, ensure_ascii=False)


def _load_watch_targets():
    try:
        sys.path.insert(0, BASE)
        import yoga_state
        targets = {}
        for item in yoga_state.get_top10():
            ts_code = item.get("ts_code", "")
            if ts_code:
                targets[ts_code] = item.get("name", "")
        for item in yoga_state.get_positions():
            ts_code = item.get("ts_code", "")
            if ts_code and ts_code not in targets:
                targets[ts_code] = item.get("name", "")
        return targets
    except Exception:
        return {}

def collect_auction_snapshot():
    """09:25 竞价最终快照（top10候选股）"""
    _log("📸 竞价快照采集...")
    kpl = get_client()
    
    # 读取top10候选
    try:
        sys.path.insert(0, BASE)
        import yoga_state
        top10 = yoga_state.get_top10()
    except Exception:
        top10 = []
    
    results = {}
    for pick in top10:
        ts_code = pick.get("ts_code", "")
        stock_id = ts_code.split(".")[0]
        if not stock_id:
            continue
        data = kpl.get_auction_bid(stock_id)
        if data:
            results[stock_id] = data
            _log(f"  ✅ {stock_id} 竞价数据获取成功")
    
    _save("auction_snapshot", results)
    _log(f"📸 竞价快照完成: {len(results)}只")
    return results


def collect_lupm_micro_snapshot():
    """采集重点票微观快照，供晚间 LUPM 优先复用。"""
    watch_targets = _load_watch_targets()
    if not watch_targets:
        _log("🧩 LUPM快照跳过: 当前无重点票")
        return {}

    kpl = get_client()
    try:
        from yoga_microstructure_factors import (
            build_intraday_micro_snapshot,
            save_intraday_micro_snapshot,
        )
    except Exception as e:
        _log(f"⚠️ LUPM快照模块不可用: {e}")
        return {}

    try:
        limit_up_pool = kpl.get_limit_up_pool()
    except Exception:
        limit_up_pool = None
    try:
        limitup_performance = kpl.get_limitup_performance()
    except Exception:
        limitup_performance = None

    results = {}
    for ts_code, name in watch_targets.items():
        payload = build_intraday_micro_snapshot(
            kpl,
            ts_code,
            name=name,
            limit_up_pool=limit_up_pool,
            limitup_performance=limitup_performance,
        )
        if not payload:
            continue
        saved = save_intraday_micro_snapshot(ts_code, payload, source="kpl_collector")
        if saved:
            results[ts_code] = {
                "collected_at": saved.get("collected_at", ""),
                "source": saved.get("source", ""),
            }

    _log(f"🧩 LUPM快照完成: {len(results)}/{len(watch_targets)}只")
    return results

def collect_market_snapshot():
    """每5分钟采集市场情绪/涨停池/破板率"""
    kpl = get_client()
    snapshot = {"time": _now().strftime("%H:%M:%S")}
    
    em = kpl.get_emotion_metrics()
    if em:
        snapshot["emotion"] = em
    
    lt = kpl.get_limit_up_pool()
    if lt:
        snapshot["limitup_count"] = len(lt.get("info", []))
    
    radar = kpl.get_radar()
    if radar:
        snapshot["radar_count"] = len(radar.get("list", []))
    
    sectors = kpl.get_sector_anomaly()
    if sectors:
        snapshot["sector_count"] = len(sectors.get("list", []))
    
    # [V17.4] 市场情绪实时数据追加
    sent = kpl.get_market_sentiment()
    if sent:
        snapshot["sentiment"] = sent
    
    _log(f"📊 市场快照: 涨停={snapshot.get('limitup_count','?')} 雷达={snapshot.get('radar_count','?')}")
    return snapshot


def collect_sentiment_snapshot():
    """[V17.4] 市场情绪基底采集 (get_market_sentiment + get_sentiment_history)"""
    kpl = get_client()
    result = {"time": _now().strftime("%H:%M:%S")}
    
    # 实时情绪
    sent = kpl.get_market_sentiment()
    if sent:
        result["realtime"] = sent
    
    # 情绪历史(仅首次采集, 避免重复请求)
    hist_file = os.path.join(TRACK, f"sentiment_hist_{_today()}.json")
    if not os.path.exists(hist_file):
        hist = kpl.get_sentiment_history(n=30)
        if hist:
            with open(hist_file, "w") as f:
                json.dump(hist, f, ensure_ascii=False)
            result["history_cached"] = True
    
    _save("sentiment_rt", result)
    _log(f"🌡️ 情绪基底: realtime={'✅' if sent else '❌'}")
    return result




def collect_sector_list():
    """[V17.4] 精选板块采集 (get_sector_list)"""
    kpl = get_client()
    sectors = kpl.get_sector_list()
    if sectors:
        _save("sector_list", sectors)
        sec_items = sectors.get("list", sectors.get("List", []))
        _log(f"📊 精选板块: {len(sec_items)}个")
    return sectors


def collect_sector_auction_snapshot():
    """[V25.1] 09:20 板块竞价快照"""
    _log("🎯 板块竞价采集...")
    kpl = get_client()
    data = kpl.get_sector_auction()
    if data:
        _save("sector_auction", data)
        items = data.get("List", [])
        _log(f"🎯 板块竞价快照: {len(items)}个板块")
    else:
        _log("⚠️ 板块竞价数据为空（非竞价时段正常）")
    return data


def collect_concept_heat_snapshot():
    """[V25.1] 14:50 概念热度日终快照"""
    _log("🔥 概念热度采集...")
    try:
        from kpl_concept_map import get_concept_map
        cmap = get_concept_map()
        kpl = get_client()
        sectors = kpl.get_sector_list()
        if sectors and cmap.loaded:
            heat_summary = cmap.score_concept_heat_market(sectors)
            result = {
                "time": _now().strftime("%H:%M:%S"),
                "heat_summary": heat_summary,
                "top_concepts": [{
                    "name": n, "stock_count": c
                } for n, c in cmap.get_top_concepts(10)],
            }
            _save("concept_heat", result)
            _log(f"🔥 概念热度: {heat_summary[:60] if heat_summary else '无数据'}")
            return result
    except Exception as e:
        _log(f"⚠️ 概念热度采集失败: {e}")
    return None

def collect_l2_for_top10():
    """每10分钟采集top10的L2大单"""
    kpl = get_client()
    
    try:
        sys.path.insert(0, BASE)
        import yoga_state
        top10 = yoga_state.get_top10()
    except Exception:
        return {}
    
    results = {}
    for pick in top10[:5]:  # 只取前5，控制请求量
        ts_code = pick.get("ts_code", "")
        stock_id = ts_code.split(".")[0]
        if not stock_id:
            continue
        l2 = kpl.get_l2_big_orders(stock_id, top=30)
        if l2 and l2.get("List"):
            results[stock_id] = {
                "count": len(l2["List"]),
                "total": l2.get("Total", 0),
            }
    
    _log(f"🔴 L2大单采集: {len(results)}只")
    return results

def collect_daily_summary():
    """15:00 全日汇总"""
    _log("📊 全日汇总开始...")
    kpl = get_client()
    
    summary = {
        "date": _today(),
        "collected_at": _now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    
    # 市场情绪
    em = kpl.get_emotion_metrics()
    if em:
        summary["emotion"] = em
    
    # 破板率历史
    br = kpl.get_break_rate_history(5)
    if br and br.get("info"):
        summary["break_rate_5d"] = br["info"][:5]
    
    # 涨停池
    lt = kpl.get_limit_up_pool()
    if lt and lt.get("info"):
        summary["limitup_count"] = len(lt["info"])
    
    _save("daily_summary", summary)
    _log(f"📊 全日汇总完成")
    return summary


def run_collector():
    """采集守护主循环"""
    _log("🚀 盘中采集守护启动")
    
    market_interval = 300   # 5分钟
    l2_interval = 600       # 10分钟
    last_market = 0
    last_l2 = 0
    snapshots = []
    
    while True:
        now = _now()
        hm = now.strftime("%H:%M")
        
        # 竞价阶段(09:15~09:25)
        if hm == "09:20":
            try:
                collect_sector_auction_snapshot()  # [V25.1]
            except Exception as _e:
                _log(f"⚠️ 板块竞价采集异常: {_e}")
        if hm == "09:25":
            collect_auction_snapshot()
            collect_lupm_micro_snapshot()
        
        # 盘中(09:30~14:57)
        if "09:30" <= hm <= "14:57":
            t = time.time()
            
            if t - last_market >= market_interval:
                snap = collect_market_snapshot()
                snapshots.append(snap)
                last_market = t
                # [V17.4] 情绪+板块采集 (与market同频)
                try:
                    collect_sentiment_snapshot()
                    collect_sector_list()
                except Exception as _e:
                    _log(f"⚠️ V17.4采集异常: {_e}")
            
            if t - last_l2 >= l2_interval:
                collect_l2_for_top10()
                collect_lupm_micro_snapshot()
                last_l2 = t
        
        # 收盘汇总
        if hm == "14:50":
            try:
                collect_concept_heat_snapshot()  # [V25.1]
            except Exception as _e:
                _log(f"⚠️ 概念热度采集异常: {_e}")
        if hm == "15:00":
            collect_daily_summary()
            _save("intraday_snapshots", snapshots)
            _log("🏁 收盘，采集守护退出")
            break
        
        # 15:05后退出
        if hm > "15:05":
            _log("⏰ 已过收盘时间，退出")
            break
        
        time.sleep(30)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "auction":
            collect_auction_snapshot()
        elif cmd == "summary":
            collect_daily_summary()
        elif cmd == "market":
            collect_market_snapshot()
        elif cmd == "l2":
            collect_l2_for_top10()
        elif cmd == "lupm":
            collect_lupm_micro_snapshot()
        elif cmd == "sentiment":
            collect_sentiment_snapshot()
        elif cmd == "sectors":
            collect_sector_list()
        elif cmd == "sector_auction":
            collect_sector_auction_snapshot()
        elif cmd == "concept_heat":
            collect_concept_heat_snapshot()
        else:
            print("用法: kaipanla_collector.py [auction|summary|market|l2|lupm|sentiment|sectors|sector_auction|concept_heat]")
    else:
        run_collector()


# ─── [V16.0 Hotfix] 函数别名，兼容 yoga_engine_intel.py 调用 ───
run_auction_snapshot = collect_auction_snapshot
start_collector = run_collector

def stop_collector():
    """采集汇总停止（当前为空操作占位，日终由 collect_daily_summary 完成）"""
    _log("[KPL] stop_collector called — no-op placeholder")
    collect_daily_summary()
