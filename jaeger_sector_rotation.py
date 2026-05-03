#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔥 YOGA V12.3 板块轮动分析 — jaeger_sector_rotation.py
============================================================
数据源: relay_server /api/akshare/block_flow (东财板块资金流)
功能:
  1. 获取当日板块涨跌/资金流排行
  2. 识别热门板块 Top10 + 各板块龙头
  3. 为候选股匹配所属板块热度
  4. 注入 Brain prompt 供 ISQ 分析使用
============================================================
"""

import os, json, requests
from datetime import datetime

BASE_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TRACK_PATH = os.path.join(BASE_PATH, 'track')
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
RELAY_URL = get_config('relay_url', 'http://127.0.0.1:5088')
RELAY_SECRET = get_config('relay_secret', '')


def fetch_block_flow() -> list:
    """从 relay_server 获取板块资金流数据"""
    try:
        r = requests.get(
            f"{RELAY_URL}/api/akshare/block_flow",
            headers={"X-Auth-Token": RELAY_SECRET},
            timeout=15
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, dict):
                return data.get('data', [])
            return data if isinstance(data, list) else []
    except Exception as e:
        print(f"[SectorRotation] ❌ 获取板块数据失败: {e}")
    return []


def analyze_sector_rotation() -> dict:
    """
    板块轮动分析
    返回:
    {
        "date": "20260328",
        "hot_sectors": [top10热门板块],
        "cold_sectors": [bottom5冷门板块],
        "fund_flow_top": [资金流入top5],
        "leaders": {板块名: 龙头股},
        "sector_map": {板块名: {涨跌幅, 净额, 领涨股, ...}},
        "summary": "一句话板块总结"
    }
    """
    blocks = fetch_block_flow()
    if not blocks:
        return {"date": datetime.now().strftime('%Y%m%d'), "hot_sectors": [], "error": "数据获取失败"}

    today = datetime.now().strftime('%Y%m%d')

    # 按涨跌幅排序
    sorted_by_chg = sorted(blocks, key=lambda x: float(x.get('行业-涨跌幅', 0) or 0), reverse=True)
    # 按资金净流入排序
    sorted_by_flow = sorted(blocks, key=lambda x: float(x.get('净额', 0) or 0), reverse=True)

    # 热门板块 Top10（涨幅前10）
    hot_sectors = []
    for b in sorted_by_chg[:10]:
        hot_sectors.append({
            "name": b.get('行业', ''),
            "chg_pct": float(b.get('行业-涨跌幅', 0) or 0),
            "net_flow": float(b.get('净额', 0) or 0),
            "leader": b.get('领涨股', ''),
            "leader_chg": float(b.get('领涨股-涨跌幅', 0) or 0),
            "company_count": int(b.get('公司家数', 0) or 0),
        })

    # 冷门板块 Bottom5（跌幅前5）
    cold_sectors = []
    for b in sorted_by_chg[-5:]:
        cold_sectors.append({
            "name": b.get('行业', ''),
            "chg_pct": float(b.get('行业-涨跌幅', 0) or 0),
            "net_flow": float(b.get('净额', 0) or 0),
        })

    # 资金流入 Top5
    fund_flow_top = []
    for b in sorted_by_flow[:5]:
        fund_flow_top.append({
            "name": b.get('行业', ''),
            "net_flow": float(b.get('净额', 0) or 0),
            "chg_pct": float(b.get('行业-涨跌幅', 0) or 0),
        })

    # 板块→龙头映射
    leaders = {}
    sector_map = {}
    for b in blocks:
        name = b.get('行业', '')
        if name:
            leaders[name] = b.get('领涨股', '')
            sector_map[name] = {
                "chg_pct": float(b.get('行业-涨跌幅', 0) or 0),
                "net_flow": float(b.get('净额', 0) or 0),
                "leader": b.get('领涨股', ''),
                "leader_chg": float(b.get('领涨股-涨跌幅', 0) or 0),
            }

    # 生成摘要
    top3 = [f"{s['name']}({s['chg_pct']:+.1f}%)" for s in hot_sectors[:3]]
    bottom3 = [f"{s['name']}({s['chg_pct']:+.1f}%)" for s in cold_sectors[-3:]]
    summary = f"热门:{','.join(top3)} | 冷门:{','.join(bottom3)}"

    result = {
        "date": today,
        "total_sectors": len(blocks),
        "hot_sectors": hot_sectors,
        "cold_sectors": cold_sectors,
        "fund_flow_top": fund_flow_top,
        "leaders": leaders,
        "sector_map": sector_map,
        "summary": summary,
    }

    # 保存
    save_path = os.path.join(TRACK_PATH, f"sector_rotation_{today}.json")
    try:
        with open(save_path, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"[SectorRotation] 💾 已保存: {save_path}")
    except Exception as e:
        print(f"[SectorRotation] ⚠️ 保存失败: {e}")

    return result


def match_stock_sector(stock_name: str, stock_industry: str, sector_data: dict) -> dict:
    """
    匹配候选股所属板块热度
    返回: {"sector_heat": "热门/中性/冷门", "matched_sectors": [...], "is_leader": bool}
    """
    if not sector_data or not sector_data.get('sector_map'):
        return {"sector_heat": "未知", "matched_sectors": [], "is_leader": False}

    sector_map = sector_data['sector_map']
    leaders = sector_data.get('leaders', {})
    matched = []
    is_leader = False

    # 匹配方式: 股票名出现在领涨股中 or 行业名包含在stock_industry中
    for sec_name, sec_info in sector_map.items():
        # 领涨股匹配
        if sec_info.get('leader', '') == stock_name:
            matched.append({"name": sec_name, "chg_pct": sec_info['chg_pct'], "role": "龙头"})
            is_leader = True
        # 行业名模糊匹配
        elif stock_industry and (stock_industry in sec_name or sec_name in stock_industry):
            matched.append({"name": sec_name, "chg_pct": sec_info['chg_pct'], "role": "成员"})

    # 判断板块热度
    if matched:
        best_chg = max(m['chg_pct'] for m in matched)
        if best_chg >= 2:
            heat = "🔥热门板块"
        elif best_chg >= 0:
            heat = "⚪中性"
        else:
            heat = "❄️冷门板块"
    else:
        heat = "⚪未匹配"

    return {
        "sector_heat": heat,
        "matched_sectors": matched[:3],
        "is_leader": is_leader,
    }


def get_sector_context(sector_data: dict = None) -> str:
    """生成板块轮动上下文文本（注入 Brain prompt）"""
    if not sector_data:
        sector_data = analyze_sector_rotation()

    if not sector_data.get('hot_sectors'):
        return ""

    lines = ["[板块轮动·当日]"]
    lines.append(f"共 {sector_data.get('total_sectors', 0)} 个板块")

    lines.append("🔥 涨幅前5:")
    for s in sector_data.get('hot_sectors', [])[:5]:
        lines.append(f"  {s['name']}: {s['chg_pct']:+.1f}% | 净流入{s['net_flow']:.0f}亿 | 龙头:{s['leader']}({s['leader_chg']:+.1f}%)")

    lines.append("❄️ 跌幅前3:")
    for s in sector_data.get('cold_sectors', [])[-3:]:
        lines.append(f"  {s['name']}: {s['chg_pct']:+.1f}% | 净流出{abs(s['net_flow']):.0f}亿")

    lines.append("💰 资金净流入前3:")
    for s in sector_data.get('fund_flow_top', [])[:3]:
        lines.append(f"  {s['name']}: {s['net_flow']:.0f}亿 ({s['chg_pct']:+.1f}%)")

    return "\n".join(lines)


if __name__ == '__main__':
    data = analyze_sector_rotation()
    print(f"\n📊 板块轮动分析完成")
    print(f"总板块: {data.get('total_sectors', 0)}")
    print(f"\n🔥 热门板块 Top5:")
    for s in data.get('hot_sectors', [])[:5]:
        print(f"  {s['name']}: {s['chg_pct']:+.1f}% | 净流入{s['net_flow']:.0f}亿 | 龙头:{s['leader']}({s['leader_chg']:+.1f}%)")
    print(f"\n❄️ 冷门板块 Bottom3:")
    for s in data.get('cold_sectors', [])[-3:]:
        print(f"  {s['name']}: {s['chg_pct']:+.1f}%")
    print(f"\n📝 摘要: {data.get('summary', '')}")
    print(f"\n📄 Prompt context:\n{get_sector_context(data)}")
