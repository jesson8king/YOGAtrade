#!/usr/bin/env python3
"""
kpl_intraday_tracker.py — 盘中发现→收盘验证→权重校准
YOGA V27 | 双模式(A回调猎手+B动量狙击)考核闭环

流程:
  盘中: 共振雷达发现共振≥60的票 → 记录发现时价格+时间+7维分数
  收盘: 自动比对收盘价 → 计算"发现后涨幅"
  每日: 统计命中率 → 输出校准建议 → 更新ai_accuracy_profile.json
"""
import os, sys, json, time, logging
from datetime import datetime
from typing import List, Dict
BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)
TRACK_DIR = os.path.join(BASE_PATH, "track")
logger = logging.getLogger("intraday_tracker")

def _today(): return datetime.now().strftime("%Y%m%d")
def _tracker_file(date=None): return os.path.join(TRACK_DIR, f"radar_discoveries_{date or _today()}.json")

def record_discovery(code: str, name: str, score: int, dimensions: dict,
                     price_at_discovery: float, discovery_time: str = None,
                     mode: str = "legacy", dragon: bool = False,
                     discrimination: str = ""):
    """盘中调用: 记录双模式发现
    mode: 'A'=回调猎手, 'B'=动量狙击, 'legacy'=旧共振
    discrimination: 模式B封板区分度 '🔴高'/'🟡中'/'⚪低'
    """
    f = _tracker_file()
    data = []
    if os.path.exists(f):
        with open(f, 'r', encoding='utf-8') as fp: data = json.load(fp)
    # 去重(同一天同一只票+同模式只记录最高分的)
    key = f"{code}_{mode}"
    existing = [d for d in data if f"{d['code']}_{d.get('mode','legacy')}" == key]
    if existing and existing[0]["score"] >= score:
        return  # 已有更高分记录
    data = [d for d in data if f"{d['code']}_{d.get('mode','legacy')}" != key]
    data.append({
        "code": code, "name": name, "score": score,
        "mode": mode,  # A/B/legacy
        "dragon": dragon,  # 龙一标记
        "discrimination": discrimination,  # 模式B区分度
        "price_at_discovery": price_at_discovery,
        "discovery_time": discovery_time or datetime.now().strftime("%H:%M:%S"),
        "dimensions": {k: v.get("score", 0) if isinstance(v, dict) else v for k, v in dimensions.items()},
        "close_price": None, "post_discovery_pct": None, "hit": None
    })
    with open(f, 'w', encoding='utf-8') as fp: json.dump(data, fp, ensure_ascii=False, indent=2)
    mode_label = {'A': '🎯回调', 'B': '🚀动量'}.get(mode, '📡共振')
    logger.info(f"[Tracker] {mode_label} {name}({code}) {score}分 {discrimination}")

def verify_at_close(date: str = None):
    """收盘后调用: 用收盘价验证发现"""
    f = _tracker_file(date)
    if not os.path.exists(f):
        logger.info("[Tracker] 无发现记录")
        return {}
    with open(f, 'r', encoding='utf-8') as fp: data = json.load(fp)
    if not data: return {}
    # 获取收盘价
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except:
        logger.warning("[Tracker] KPL不可用"); return {}
    hit_count = 0; total = len(data)
    for d in data:
        if d.get("close_price"): continue  # 已验证
        try:
            trend = kpl.get_stock_trend_rt(d["code"])
            if trend:
                items = trend.get("List", trend.get("list", []))
                if items:
                    last = items[-1]
                    cp = float(last[1]) if isinstance(last, list) and len(last) >= 2 else 0
                    if cp > 0:
                        d["close_price"] = cp
                        d["post_discovery_pct"] = round((cp - d["price_at_discovery"]) / d["price_at_discovery"] * 100, 2)
                        d["hit"] = d["post_discovery_pct"] >= 1.0  # 发现后涨≥1%算命中
        except: pass
    # 统计
    verified = [d for d in data if d.get("close_price")]
    hits = [d for d in verified if d.get("hit")]
    hit_count = len(hits)
    hit_rate = hit_count / len(verified) * 100 if verified else 0
    # 按分数段统计
    bands = {"80+": [], "70-79": [], "60-69": []}
    for d in verified:
        s = d["score"]
        if s >= 80: bands["80+"].append(d)
        elif s >= 70: bands["70-79"].append(d)
        else: bands["60-69"].append(d)
    band_stats = {}
    for band, items in bands.items():
        if items:
            hr = sum(1 for i in items if i.get("hit")) / len(items) * 100
            avg_pct = sum(i.get("post_discovery_pct", 0) for i in items) / len(items)
            band_stats[band] = {"count": len(items), "hit_rate": round(hr, 1), "avg_pct": round(avg_pct, 2)}
    # 按模式统计
    mode_stats = {}
    for m in ['A', 'B', 'legacy']:
        m_items = [d for d in verified if d.get('mode', 'legacy') == m]
        if m_items:
            m_hits = sum(1 for d in m_items if d.get('hit'))
            mode_stats[m] = {
                'count': len(m_items), 'hits': m_hits,
                'rate': round(m_hits / len(m_items) * 100, 1)
            }
    # 模式B区分度验证
    disc_stats = {}
    for label in ['🔴高', '🟡中', '⚪低']:
        d_items = [d for d in verified if d.get('discrimination') == label]
        if d_items:
            d_hits = sum(1 for d in d_items if d.get('hit'))
            disc_stats[label] = {
                'count': len(d_items), 'hits': d_hits,
                'rate': round(d_hits / len(d_items) * 100, 1)
            }
    summary = {
        "date": date or _today(), "total": total, "verified": len(verified),
        "hit_count": hit_count, "hit_rate": round(hit_rate, 1),
        "band_stats": band_stats, "mode_stats": mode_stats,
        "discrimination_stats": disc_stats
    }
    # 写回
    with open(f, 'w', encoding='utf-8') as fp: json.dump(data, fp, ensure_ascii=False, indent=2)
    # 更新AI校准画像
    _update_accuracy_profile(summary)
    # 生成战报
    report = _generate_daily_report(summary, verified)
    logger.info(f"[Tracker] 验证完成: {hit_count}/{len(verified)} 命中 ({hit_rate:.1f}%)")
    return summary

def _update_accuracy_profile(day_summary: dict):
    """更新 ai_accuracy_profile.json — 接通考核闭环"""
    profile_path = os.path.join(TRACK_DIR, "ai_accuracy_profile.json")
    profile = {}
    if os.path.exists(profile_path):
        with open(profile_path, 'r', encoding='utf-8') as f: profile = json.load(f)
    # 追加每日记录
    history = profile.get("daily_history", [])
    history.append(day_summary)
    history = history[-30:]  # 保留最近30天
    # 计算整体统计
    total_verified = sum(d.get("verified", 0) for d in history)
    total_hits = sum(d.get("hit_count", 0) for d in history)
    overall_rate = total_hits / total_verified * 100 if total_verified else 0
    profile.update({
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "overall_hit_rate": round(overall_rate, 1),
        "total_verified": total_verified,
        "total_hits": total_hits,
        "daily_history": history,
        "radar_accuracy": {
            "description": "共振雷达发现→收盘验证的命中率",
            "30d_rate": round(overall_rate, 1),
            "sample_size": total_verified
        },
        "sentry_accuracy": profile.get("sentry_accuracy", {
            "description": "盘中AI判断准确率(待judgement_backtest补充)",
            "total_judgements": 0, "correct": 0, "rate": 0
        })
    })
    with open(profile_path, 'w', encoding='utf-8') as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)
    logger.info(f"[Tracker] AI校准画像已更新: 整体命中率{overall_rate:.1f}%")

def _generate_daily_report(summary: dict, verified: list) -> str:
    """生成每日战报并推送"""
    lines = [f"📊【盘中选股战报】{summary['date']}"]
    lines.append(f"总发现: {summary['total']} | 验证: {summary['verified']} | 命中: {summary['hit_count']} ({summary['hit_rate']:.1f}%)")
    # 模式统计
    ms = summary.get('mode_stats', {})
    if ms.get('A'):
        lines.append(f"🎯 模式A(回调): {ms['A']['count']}只 命中{ms['A']['hits']}只 ({ms['A']['rate']:.1f}%)")
    if ms.get('B'):
        lines.append(f"🚀 模式B(动量): {ms['B']['count']}只 命中{ms['B']['hits']}只 ({ms['B']['rate']:.1f}%)")
    # 区分度验证
    ds = summary.get('discrimination_stats', {})
    if ds:
        lines.append("── 模式B区分度验证 ──")
        for label in ['🔴高', '🟡中', '⚪低']:
            if label in ds:
                lines.append(f"  {label}: {ds[label]['count']}只 命中{ds[label]['rate']:.1f}%")
    report = "\n".join(lines)
    try:
        import jaeger_core
        jaeger_core.push_wechat("📊 盘中选股日战报", report, module='Tracker')
    except: pass
    return report

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "verify":
        date = sys.argv[2] if len(sys.argv) > 2 else None
        s = verify_at_close(date)
        print(json.dumps(s, ensure_ascii=False, indent=2))
    else:
        print("用法: python kpl_intraday_tracker.py verify [日期]")
