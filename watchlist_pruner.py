#!/usr/bin/env python3
"""
watchlist_pruner.py v2 — Watchlist AI 量化精简（低吸狙击版）
============================================================
核心理念: 不选"涨得好的"，而选"离狙击位最近、弹簧压最紧、板块有热度的"

评分公式:
  入场接近度  25%  — 越靠近 entry_zone → 越该关注
  缩量蓄势    20%  — 近5日量能递减 → 卖盘枯竭
  风险收益比  20%  — target vs stop_loss
  板块热度    15%  — 所属板块当日领涨强度
  因子健康    10%  — 主力流入 + 筹码集中
  时效性      10%  — 超30天衰减，超60天近乎归零

硬淘汰:
  已跌破 stop_loss → 逻辑失效
  风险收益比 < 1.5 → 不值得
  加入超过 60 天 → 过期

用法:
  python3 watchlist_pruner.py              # 实际执行
  python3 watchlist_pruner.py --dry-run    # 预览（不改 positions.json）
  python3 watchlist_pruner.py --top 15     # 保留 TOP 15
"""

import os, sys, json, time, logging, argparse
from datetime import datetime, timedelta

BASE_PATH  = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
LOG_PATH   = os.path.join(BASE_PATH, "logs")
OUTPUT_PATH = os.path.join(BASE_PATH, "output")
os.makedirs(LOG_PATH, exist_ok=True)
sys.path.insert(0, BASE_PATH)

MODULE = "Pruner"

# ─── 依赖 ───────────────────────────────────────────────
try:
    from jaeger_core import (
        log, push_wechat, call_ai_chain,
        load_positions, save_positions,
        relay_get_snapshots,
    )
except ImportError:
    def log(msg, **kw): print(msg)
    def push_wechat(t, c, **kw): print(f"[PUSH] {t}\n{c}")
    def call_ai_chain(p, **kw): return None
    def load_positions(**kw): return {"positions": [], "watch_list": [], "closed_positions": []}
    def save_positions(d, **kw): return False
    def relay_get_snapshots(c, **kw): return []

try:
    from factor_scorer import calc_factor_score, _fetch_stock_daily
except ImportError:
    def calc_factor_score(ts): return {"factor_score": 0, "factors": {}}
    def _fetch_stock_daily(ts, days=10): return None

# ─── 常量 ────────────────────────────────────────────────
TOP_N = 10

# 权重
W_ENTRY     = 0.25   # 入场接近度
W_VOLUME    = 0.20   # 缩量蓄势
W_RR        = 0.20   # 风险收益比
W_SECTOR    = 0.15   # 板块热度
W_FACTOR    = 0.10   # 因子健康
W_FRESHNESS = 0.10   # 时效性

# 硬淘汰阈值
MAX_AGE_DAYS    = 60
MIN_RR_RATIO    = 1.5


# ══════════════════════════════════════════════════════
#  六维评分
# ══════════════════════════════════════════════════════

def _score_entry_proximity(price, entry_low, entry_high):
    """入场接近度: 价格在入场区间内或附近 → 高分"""
    if price <= 0 or entry_low <= 0 or entry_high <= 0:
        return 30
    if entry_low <= price <= entry_high:
        return 100   # 在入场区间内，完美
    elif price < entry_low:
        gap = (entry_low - price) / entry_low
        if gap < 0.02:   return 85
        elif gap < 0.05: return 60
        elif gap < 0.10: return 30
        else:            return 10
    else:
        gap = (price - entry_high) / entry_high
        if gap < 0.02:   return 80
        elif gap < 0.05: return 55
        elif gap < 0.10: return 35
        elif gap < 0.20: return 15
        else:            return 5


def _score_volume_contraction(daily_df):
    """缩量蓄势: 近5日成交量递减 → 卖盘枯竭"""
    if daily_df is None or len(daily_df) < 5:
        return 40
    vols = daily_df['vol'].tail(5).values
    if len(vols) < 5:
        return 40

    recent_avg = (vols[-1] + vols[-2]) / 2
    earlier_avg = (vols[-5] + vols[-4] + vols[-3]) / 3
    if earlier_avg <= 0:
        return 40

    ratio = recent_avg / earlier_avg

    if ratio <= 0.40:   return 100
    elif ratio <= 0.55: return 85
    elif ratio <= 0.70: return 70
    elif ratio <= 0.85: return 55
    elif ratio <= 1.00: return 40
    elif ratio <= 1.30: return 25
    else:               return 10


def _score_risk_reward(price, target, stop_loss):
    """风险收益比: (target-price) / (price-stop_loss)"""
    if price <= 0 or target <= 0 or stop_loss <= 0:
        return 30
    upside = target - price
    downside = price - stop_loss
    if downside <= 0:
        return 0
    rr = upside / downside
    if rr >= 5.0:    return 100
    elif rr >= 4.0:  return 90
    elif rr >= 3.0:  return 80
    elif rr >= 2.5:  return 65
    elif rr >= 2.0:  return 50
    elif rr >= 1.5:  return 35
    else:            return 10


def _score_sector_heat(industry, hot_sectors):
    """板块热度: 所属行业在当日热力榜的排名"""
    if not industry or not hot_sectors:
        return 30
    strength = hot_sectors.get(industry, 0)
    max_strength = max(hot_sectors.values()) if hot_sectors else 1
    if max_strength <= 0:
        return 30
    pct = strength / max_strength
    if pct >= 0.70:   return 100
    elif pct >= 0.50: return 80
    elif pct >= 0.30: return 60
    elif pct >= 0.15: return 40
    elif pct > 0:     return 25
    else:             return 10


def _score_factor_health(factor_result):
    """因子健康: 综合因子评分标准化"""
    raw = float(factor_result.get("factor_score", 0))
    return max(0, min(100, (raw + 100) / 2))


def _parse_date(date_str):
    """解析多种日期格式"""
    if not date_str:
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(date_str).strip(), fmt)
        except Exception:
            continue
    return None


def _score_freshness(scan_date_str):
    """时效性: 越新越好，超30天衰减"""
    dt = _parse_date(scan_date_str)
    if not dt:
        return 30
    age_days = (datetime.now() - dt).days
    if age_days <= 7:    return 100
    elif age_days <= 14: return 85
    elif age_days <= 21: return 70
    elif age_days <= 30: return 50
    elif age_days <= 45: return 25
    elif age_days <= 60: return 10
    else:                return 0


def _hard_filter(price, stop_loss, rr_ratio, age_days):
    """硬淘汰检测，返回淘汰原因或 None
    只在有明确数据时才淘汰，缺数据不惩罚"""
    if price > 0 and stop_loss > 0 and price < stop_loss:
        return "跌破止损"
    # 只有明确算出风报比且很差时才淘汰
    if rr_ratio is not None and rr_ratio > 0 and rr_ratio < MIN_RR_RATIO:
        return "风报比<1.5"
    if age_days is not None and age_days > MAX_AGE_DAYS:
        return "过期>60天"
    return None


# ══════════════════════════════════════════════════════
#  数据加载
# ══════════════════════════════════════════════════════

def _load_hot_sectors():
    """从 env_today.json 加载板块热度"""
    path = os.path.join(OUTPUT_PATH, "env_today.json")
    try:
        with open(path) as f:
            return json.load(f).get("hot_sectors", {})
    except Exception:
        return {}


def _get_industry_map():
    """通过 relay 代理获取行业映射"""
    import requests
    try:
        from jaeger_core import load_config_dict
        cfg = load_config_dict()
        relay_url = cfg.get("relay_url", "http://127.0.0.1:5100")
        relay_secret = cfg.get("relay_secret", "")
        headers = {"X-Auth-Token": relay_secret, "Content-Type": "application/json"}
        payload = {
            "api_name": "stock_basic",
            "params": {},
            "fields": "ts_code,industry"
        }
        r = requests.post(f"{relay_url}/api/tushare", json=payload,
                          headers=headers, timeout=15)
        if r.status_code == 200:
            resp = r.json()
            data = resp.get("data", [])
            # relay 返回 {count: N, data: [{ts_code, industry}, ...]}
            if isinstance(data, list) and data:
                return {d["ts_code"]: d["industry"]
                        for d in data
                        if isinstance(d, dict) and d.get("industry")}
            # 兼容标准 tushare 格式 {items: [[...]], fields: [...]}
            elif isinstance(data, dict):
                items = data.get("items", [])
                fields = data.get("fields", [])
                if items and fields:
                    ti = fields.index("ts_code") if "ts_code" in fields else 0
                    ii = fields.index("industry") if "industry" in fields else 1
                    return {row[ti]: row[ii] for row in items if row[ii]}
    except Exception as e:
        log(f"  ⚠️ 行业映射加载失败: {e}", module=MODULE)
    return {}


# ══════════════════════════════════════════════════════
#  评分主函数
# ══════════════════════════════════════════════════════

def score_watchlist_v2(watch_stocks):
    """新版评分: 六维度 + 硬淘汰"""
    if not watch_stocks:
        return [], []

    ts_codes = [w["ts_code"] for w in watch_stocks]
    code_6_list = [c.split(".")[0] for c in ts_codes]

    # 1. 批量拉快照
    log(f"📡 拉取快照 {len(code_6_list)} 只...", module=MODULE)
    snapshots = relay_get_snapshots(code_6_list, module=MODULE)
    snap_map = {s.get("code", ""): s for s in snapshots}
    log(f"📡 快照 {len(snap_map)}/{len(code_6_list)} 只", module=MODULE)

    # 2. 板块热度
    hot_sectors = _load_hot_sectors()
    log(f"🔥 板块热度: {len(hot_sectors)} 个行业", module=MODULE)

    # 3. 行业映射
    industry_map = _get_industry_map()
    log(f"🏭 行业映射: {len(industry_map)} 只", module=MODULE)

    # 4. 逐只评分
    scored = []
    eliminated = []
    total = len(watch_stocks)

    for idx, w in enumerate(watch_stocks):
        ts_code    = w["ts_code"]
        code_6     = ts_code.split(".")[0]
        name       = w.get("name", code_6)
        source     = w.get("source", "")

        # 适配双数据格式: trend_rider vs intel_auto
        entry_low  = float(w.get("entry_zone_low", 0) or 0)
        entry_high = float(w.get("entry_zone_high", 0) or 0)
        stop_loss  = float(w.get("stop_loss", 0) or 0)
        target     = float(w.get("target", 0) or 0)
        scan_date  = w.get("scan_date", "")

        # intel_auto 格式适配
        if entry_low <= 0:
            entry_low = float(w.get("entry_conservative", 0) or 0)
        if entry_high <= 0:
            entry_high = float(w.get("entry_aggressive", 0) or 0)
        if not scan_date:
            scan_date = w.get("add_date", "")

        # 当前价格
        snap = snap_map.get(code_6, {})
        price = float(snap.get("price", 0) or 0)
        pre_close = float(snap.get("pre_close", 0) or 0)
        pct_chg = (price - pre_close) / pre_close * 100 if pre_close > 0 else 0

        if price <= 0:
            price = float(w.get("watch_price", 0) or w.get("add_price", 0) or 0)

        # 对无 stop_loss 的票: 用 add_price * 0.92 作为隐含止损
        if stop_loss <= 0 and price > 0:
            ref_price = float(w.get("add_price", 0) or w.get("watch_price", 0) or 0)
            if ref_price > 0:
                stop_loss = round(ref_price * 0.92, 2)  # 8% 止损
        # 对无 target 的票: 用 add_price * 1.15 作为隐含目标
        if target <= 0 and price > 0:
            ref_price = float(w.get("add_price", 0) or w.get("watch_price", 0) or 0)
            if ref_price > 0:
                target = round(ref_price * 1.15, 2)  # 15% 目标

        # 计算年龄
        age_days = None
        dt = _parse_date(scan_date)
        if dt:
            age_days = (datetime.now() - dt).days

        # 计算风险收益比
        rr_ratio = None
        if price > 0 and target > 0 and stop_loss > 0 and price > stop_loss:
            rr_ratio = (target - price) / (price - stop_loss)

        # === 硬淘汰 ===
        reason = _hard_filter(price, stop_loss, rr_ratio, age_days)
        if reason:
            eliminated.append({
                "ts_code": ts_code, "name": name, "reason": reason,
                "price": round(price, 2), "stop_loss": stop_loss,
                "age_days": age_days, "source": source,
            })
            continue

        # === 六维评分 ===
        s_entry = _score_entry_proximity(price, entry_low, entry_high)

        daily_df = None
        try:
            daily_df = _fetch_stock_daily(ts_code, days=10)
        except Exception:
            pass
        s_vol = _score_volume_contraction(daily_df)

        s_rr = _score_risk_reward(price, target, stop_loss)

        industry = industry_map.get(ts_code, "")
        s_sector = _score_sector_heat(industry, hot_sectors)

        try:
            fr = calc_factor_score(ts_code)
        except Exception:
            fr = {"factor_score": 0}
        s_factor = _score_factor_health(fr)

        s_fresh = _score_freshness(scan_date)

        total_score = round(
            s_entry   * W_ENTRY +
            s_vol     * W_VOLUME +
            s_rr      * W_RR +
            s_sector  * W_SECTOR +
            s_factor  * W_FACTOR +
            s_fresh   * W_FRESHNESS,
        1)

        scored.append({
            "ts_code": ts_code, "name": name,
            "total_score": total_score,
            "s_entry": round(s_entry, 0),
            "s_vol": round(s_vol, 0),
            "s_rr": round(s_rr, 0),
            "s_sector": round(s_sector, 0),
            "s_factor": round(s_factor, 0),
            "s_fresh": round(s_fresh, 0),
            "price": round(price, 2),
            "pct_chg": round(pct_chg, 2),
            "entry_low": entry_low,
            "entry_high": entry_high,
            "stop_loss": stop_loss,
            "target": target,
            "rr_ratio": round(rr_ratio, 1) if rr_ratio else 0,
            "age_days": age_days or 0,
            "industry": industry,
            "source": source,
        })

        if (idx + 1) % 20 == 0:
            log(f"  进度 {idx+1}/{total}...", module=MODULE)

    scored.sort(key=lambda x: x["total_score"], reverse=True)
    return scored, eliminated


# ══════════════════════════════════════════════════════
#  AI 点评
# ══════════════════════════════════════════════════════

def ai_summary_v2(top_stocks, eliminated, removed):
    """AI 生成精简点评"""
    top_text = "\n".join([
        f"{i+1}. {s['name']}({s['ts_code'][:6]}) "
        f"综合:{s['total_score']} 入场:{s['s_entry']} 缩量:{s['s_vol']} "
        f"风报比:{s['rr_ratio']}:1 板块:{s['industry']}"
        for i, s in enumerate(top_stocks)
    ])

    prompt = (
        f"你是A股低吸战法分析师，精简点评 watchlist 精选结果。\n\n"
        f"保留 {len(top_stocks)} 只，硬淘汰 {len(eliminated)} 只，"
        f"得分淘汰 {len(removed)} 只。\n\n"
        f"TOP {len(top_stocks)}:\n{top_text}\n\n"
        f"要求：2-3句话概括，不超过80字，重点说留下的票有什么共同特征。"
    )

    try:
        result = call_ai_chain(prompt, module=MODULE)
        if result and isinstance(result, str) and len(result) > 5:
            return result.strip()[:200]
    except Exception as e:
        log(f"  AI点评失败: {e}", module=MODULE)
    return "接近入场位+缩量蓄势+风报比合理的标的优先保留。"


# ══════════════════════════════════════════════════════
#  主函数
# ══════════════════════════════════════════════════════

def prune_watchlist(dry_run=False):
    today = datetime.now().strftime("%Y%m%d")
    sep = "=" * 60
    log(f"\n{sep}", module=MODULE)
    log(f"📊 Watchlist 精简 v2 | {today} | dry_run={dry_run}", module=MODULE)
    log(sep, module=MODULE)

    # 1. 加载
    pos_data = load_positions()
    positions  = pos_data.get("positions", [])
    watch_list = pos_data.get("watch_list", [])
    if not watch_list:
        log("watchlist 空，跳过", module=MODULE)
        return

    holding_codes = {p.get("ts_code", "") for p in positions}
    watch_stocks = [w for w in watch_list
                    if isinstance(w, dict) and w.get("ts_code") not in holding_codes]

    log(f"📋 watchlist:{len(watch_list)} 持仓:{len(holding_codes)} 待评:{len(watch_stocks)}", module=MODULE)
    if len(watch_stocks) <= TOP_N:
        log(f"待评 <= {TOP_N}，无需精简", module=MODULE)
        return

    # 2. 评分
    scored, eliminated = score_watchlist_v2(watch_stocks)

    # 3. 取 TOP N
    top_stocks = scored[:TOP_N]
    removed = scored[TOP_N:]

    # 打印结果
    dash = "-" * 60
    log(f"\n{dash}", module=MODULE)
    log(f"🚫 硬淘汰 {len(eliminated)} 只:", module=MODULE)
    for e in eliminated[:8]:
        log(f"  x {e['name']} ({e['ts_code'][:6]}) {e['reason']} "
            f"价:{e['price']} 损:{e['stop_loss']}",
            module=MODULE)
    if len(eliminated) > 8:
        log(f"  ... 及其他 {len(eliminated)-8} 只", module=MODULE)

    log(f"\n🏆 TOP {TOP_N}:", module=MODULE)
    for i, s in enumerate(top_stocks):
        log(f"  {i+1:2d}. {s['name']:6s} {s['total_score']:5.1f} "
            f"入场:{s['s_entry']:3.0f} 缩量:{s['s_vol']:3.0f} "
            f"风报:{s['s_rr']:3.0f} 板块:{s['s_sector']:3.0f} "
            f"因子:{s['s_factor']:3.0f} 时效:{s['s_fresh']:3.0f} "
            f"|价:{s['price']:7.2f} 风报比:{s['rr_ratio']:.1f}:1",
            module=MODULE)

    log(f"\n⬇️ 得分淘汰 {len(removed)} 只", module=MODULE)

    # 4. AI 点评
    log("\n🤖 AI 点评...", module=MODULE)
    ai_comment = ai_summary_v2(top_stocks, eliminated, removed)
    log(f"  {ai_comment}", module=MODULE)

    # 5. 归档
    archive = {
        "date": today,
        "version": "v2",
        "scoring": "entry25+vol20+rr20+sector15+factor10+fresh10",
        "total_input": len(watch_stocks),
        "hard_eliminated": eliminated,
        "score_removed": removed,
    }
    archive_path = os.path.join(TRACK_PATH, f"pruned_archive_{today}.json")
    try:
        with open(archive_path, "w") as f:
            json.dump(archive, f, ensure_ascii=False, indent=2)
        log(f"📦 归档 {archive_path}", module=MODULE)
    except Exception as e:
        log(f"归档失败: {e}", module=MODULE)

    # V11.3: 将 Top10 写入 ai_focus.json，供 Sentinel 盘中监控
    focus_data = {
        "date": today,
        "generated_by": "watchlist_pruner_v2",
        "scoring": "entry25+vol20+rr20+sector15+factor10+fresh10",
        "stocks": [
            {
                "ts_code":  s["ts_code"],
                "name":     s["name"],
                "rank":     i + 1,
                "score":    s["total_score"],
                "s_entry":  s["s_entry"],
                "s_vol":    s["s_vol"],
                "s_rr":     s["s_rr"],
                "s_sector": s["s_sector"],
                "s_factor": s["s_factor"],
                "s_fresh":  s["s_fresh"],
                "price":    s["price"],
                "rr_ratio": s["rr_ratio"],
                "industry": s["industry"],
                "source":   s.get("source", ""),
            }
            for i, s in enumerate(top_stocks)
        ],
    }
    focus_path = os.path.join(TRACK_PATH, "ai_focus.json")
    try:
        with open(focus_path, "w") as f:
            json.dump(focus_data, f, ensure_ascii=False, indent=2)
        log(f"🎯 AI Focus Top{len(top_stocks)} 已写入 {focus_path}", module=MODULE)
    except Exception as e:
        log(f"ai_focus.json 写入失败: {e}", module=MODULE)

    # 6. 更新 positions.json
    if not dry_run:
        top_codes = {s["ts_code"] for s in top_stocks}
        new_watch = [w for w in watch_list
                     if isinstance(w, dict) and
                     (w.get("ts_code") in holding_codes or
                      w.get("ts_code") in top_codes)]
        pos_data["watch_list"] = new_watch
        save_positions(pos_data)
        log(f"✅ watch_list: {len(watch_list)} -> {len(new_watch)}", module=MODULE)
    else:
        log("🔍 [DRY-RUN] 未修改 positions.json", module=MODULE)

    # 7. 推送
    title = f"📊 Watchlist精简 [{TOP_N}/{len(watch_stocks)}] | {today[4:]}"
    lines = []
    if eliminated:
        lines.append(f"🚫 硬淘汰 {len(eliminated)} 只"
                     f"（破止损/过期/风报低）\n")
    lines.append(f"🏆 TOP {TOP_N}:")
    for i, s in enumerate(top_stocks):
        tag = ""
        if s["s_entry"] >= 80:
            tag = "🎯"
        elif s["s_vol"] >= 70:
            tag = "🔋"
        lines.append(
            f"{tag}{i+1}. {s['name']} {s['total_score']:.0f}分 "
            f"| 风报{s['rr_ratio']:.1f}:1 | {s['industry']}"
        )
    lines.append(f"\n⬇️ 得分淘汰 {len(removed)} 只")
    lines.append(f"\n🤖 {ai_comment}")
    if dry_run:
        lines.append("\n⚠️ [DRY-RUN]")

    push_wechat(title, "\n".join(lines), module=MODULE)
    log(f"\n{sep}", module=MODULE)
    log("✅ 完成", module=MODULE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Watchlist 精简 v2")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args()
    if args.top != 10:
        TOP_N = args.top
    if datetime.now().weekday() >= 5:
        print("周末跳过")
        sys.exit(0)
    prune_watchlist(dry_run=args.dry_run)
