#!/usr/bin/env python3
"""
kpl_market_pulse.py — 市场脉搏模块
YOGA V26 | 聚合赚钱效应+连板+量能+涨跌+封板率+情绪 = 市场温度快照(5min缓存)
"""
import os, sys, time, logging
from typing import Optional
from datetime import datetime
BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)
logger = logging.getLogger("market_pulse")
_pulse_cache = None
_pulse_ts = 0
_PULSE_TTL = 300  # 5分钟缓存

def market_pulse(force=False) -> dict:
    global _pulse_cache, _pulse_ts
    if not force and _pulse_cache and time.time()-_pulse_ts < _PULSE_TTL:
        return _pulse_cache
    from kaipanla_client import get_client
    kpl = get_client()
    r = {}
    # 1.赚钱效应
    try:
        me = kpl.get_money_effect()
        if me:
            items = me.get("List", me.get("list", []))
            avg = 0
            if items:
                vals = [float(x[1]) if isinstance(x,list) and len(x)>=2 else 0 for x in items[:20]]
                avg = sum(vals)/len(vals) if vals else 0
            r["money_effect"] = round(avg, 2)
            r["money_effect_label"] = "强" if avg>1.5 else ("好" if avg>0 else ("差" if avg>-1.5 else "冰点"))
    except: r["money_effect"] = None
    # 2.连板梯队
    try:
        lb = kpl.get_lianban_distribution()
        if lb:
            items = lb.get("List", lb.get("list", []))
            height = 0; dist = {}
            if items:
                for it in items:
                    if isinstance(it, list) and len(it)>=2:
                        board = int(it[0]) if it[0] else 0
                        count = int(it[1]) if it[1] else 0
                        if board>0: dist[f"{board}板"] = count
                        if board>height: height = board
            r["lianban_height"] = height
            r["lianban_dist"] = dist
    except: r["lianban_height"] = 0
    # 3.市场量能
    try:
        mv = kpl.get_market_volume()
        if mv:
            vol = float(mv.get("TotalAmount", mv.get("total",0)) or 0)/1e8
            r["volume_yi"] = round(vol, 0)
    except: r["volume_yi"] = None
    # 4.涨跌家数
    try:
        mc = kpl.get_mood_count()
        if mc:
            up = int(mc.get("UpCount", mc.get("up",0)) or 0)
            down = int(mc.get("DownCount", mc.get("down",0)) or 0)
            r["up_count"] = up; r["down_count"] = down
            r["ud_ratio"] = round(up/max(down,1), 2)
    except: r["up_count"] = r["down_count"] = 0
    # 5.封板率
    try:
        br = kpl.get_break_rate()
        if br:
            seal = float(br.get("SealRate", br.get("seal_rate",0)) or 0)
            r["seal_rate"] = round(seal, 1)
    except: r["seal_rate"] = None
    # 6.市场情绪
    try:
        ms = kpl.get_market_sentiment()
        if ms:
            r["sentiment_raw"] = ms
    except: pass
    # 7.涨跌幅分布
    try:
        zf = kpl.get_zhangfu_detail()
        if zf:
            items = zf.get("List", zf.get("list",[]))
            up5 = down5 = 0
            if items:
                for it in items:
                    if isinstance(it, list) and len(it)>=2:
                        pct = float(it[0]) if it[0] else 0
                        cnt = int(it[1]) if it[1] else 0
                        if pct>=5: up5+=cnt
                        elif pct<=-5: down5+=cnt
            r["up_gt5"] = up5; r["down_gt5"] = down5
    except: pass
    # 综合温度
    score = 50
    if r.get("money_effect") is not None:
        score += min(15, max(-15, r["money_effect"]*5))
    if r.get("seal_rate") is not None:
        score += (r["seal_rate"]-70)*0.5
    if r.get("ud_ratio",1) > 1.5: score += 10
    elif r.get("ud_ratio",1) < 0.7: score -= 10
    score = max(0, min(100, int(score)))
    if score>=75: temp = "🔥过热"
    elif score>=60: temp = "☀️偏热"
    elif score>=45: temp = "⛅中性"
    elif score>=30: temp = "🌧️偏冷"
    else: temp = "❄️冰点"
    r["temperature_score"] = score
    r["temperature"] = temp
    r["summary"] = f"{temp}({score}分) 赚钱{r.get('money_effect_label','?')} 连板{r.get('lianban_height',0)}板 涨跌比{r.get('ud_ratio','?')}"
    r["scan_time"] = datetime.now().strftime("%H:%M:%S")
    r["_ts"] = time.time()
    _pulse_cache = r; _pulse_ts = time.time()
    return r

# ═══════════════════════════════════════════════════════════════
#  第1层便捷接口: 市场温度门槛
# ═══════════════════════════════════════════════════════════════

def get_temperature() -> int:
    """返回市场温度分数(0-100), 用于盘中选股开关"""
    p = market_pulse()
    return p.get("temperature_score", 50)

# ═══════════════════════════════════════════════════════════════
#  第2层: 板块持续性评分 + 热板发现
# ═══════════════════════════════════════════════════════════════

def score_sector_sustainability(sector_name: str, limitup_stocks: list = None,
                                 zhaban_list: list = None, money_effect_data=None,
                                 lianban_data=None) -> dict:
    """
    板块持续性评分 — 判断一个板块是"强持续"还是"一日游"
    
    评分维度:
      ① 龙头状态(30分): 龙头连板/稳封/炸板
      ② 涨停扩散(25分): 同概念涨停数
      ③ 赚钱效应(25分): 昨涨停今表现
      ④ 连板梯队(20分): 有无2板3板高度
    
    Returns: {"score": int, "level": str, "detail": str, "dragon_code": str}
    """
    score = 0
    details = []
    dragon_code = ""
    dragon_name = ""
    
    from kaipanla_client import get_client
    kpl = get_client()
    
    # [V27] 加载昨日龙头参照(由kpl_post_review生成)
    yesterday_dragons = {}
    try:
        import glob
        dragon_files = sorted(glob.glob(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "track", "yesterday_dragons_*.json"
        )))
        if dragon_files:
            with open(dragon_files[-1], 'r', encoding='utf-8') as f:
                yesterday_dragons = json.load(f)
    except:
        pass
    
    # ── ① 龙头状态 (30分) ──
    # 从涨停池找该板块的龙头(涨停时间最早的)
    if limitup_stocks is None:
        try:
            perf = kpl.get_limitup_performance()
            limitup_stocks = perf.get("info", []) if perf else []
        except: limitup_stocks = []
    
    sector_zt_stocks = []
    for item in limitup_stocks:
        if isinstance(item, list) and len(item) >= 6:
            stock_sector = str(item[5]) if item[5] else ""
            if sector_name in stock_sector or stock_sector in sector_name:
                sector_zt_stocks.append(item)
    
    if sector_zt_stocks:
        # 检查连板数(取最高的作为龙头)
        best_board = 0
        for item in sector_zt_stocks:
            # limitup_performance: 尝试多个可能的连板字段位置
            boards = 1
            for idx in [10, 11, 13, 14]:
                if len(item) > idx:
                    try:
                        b = int(item[idx]) if item[idx] else 0
                        if 1 <= b <= 30: boards = max(boards, b); break
                    except: pass
            if boards > best_board:
                best_board = boards
                dragon_code = str(item[0])
                dragon_name = str(item[1]) if len(item) > 1 and item[1] else dragon_code
        
        if best_board >= 3:
            score += 30; details.append(f"龙头{best_board}连板🔥")
        elif best_board >= 2:
            score += 25; details.append(f"龙头{best_board}连板")
        elif best_board == 1:
            score += 10; details.append("龙头首板")
        
        # 检查龙头是否炸板
        if zhaban_list is None:
            try:
                zb = kpl.get_zhaban_realtime()
                zhaban_list = zb.get("list", []) if zb else []
            except: zhaban_list = []
        
        for zb_item in zhaban_list:
            if isinstance(zb_item, list) and len(zb_item) >= 1:
                if str(zb_item[0]) == dragon_code:
                    score -= 25; details.append("⚠️龙头炸板!")
                    break
    else:
        details.append("板块无涨停")
    
    # [V27] 龙头延续判定: 昨日龙头今日是否仍在涨停池
    if yesterday_dragons and dragon_code:
        yd_list = yesterday_dragons.get("dragons", [])
        for yd in yd_list:
            if yd.get("code") == dragon_code:
                details.append(f"🔗龙头{dragon_name}延续(昨{yd.get('boards',1)}板→今{best_board}板)")
                if best_board > yd.get("boards", 1):
                    score += 5  # 龙头加速，额外加分
                break
    
    # ── ② 涨停扩散度 (25分) ──
    zt_count = len(sector_zt_stocks)
    if zt_count >= 5:
        score += 25; details.append(f"涨停{zt_count}只(全面开花)")
    elif zt_count >= 3:
        score += 15; details.append(f"涨停{zt_count}只")
    elif zt_count >= 2:
        score += 10; details.append(f"涨停{zt_count}只")
    elif zt_count == 1:
        score += 5; details.append("涨停1只(独苗)")
    
    # ── ③ 赚钱效应 (25分) ──
    if money_effect_data is None:
        try:
            money_effect_data = kpl.get_money_effect()
        except: money_effect_data = None
    
    if money_effect_data:
        items = money_effect_data.get("List", money_effect_data.get("list", []))
        if items:
            positive = sum(1 for x in items[:20] if isinstance(x, list) and len(x) >= 2 and float(x[1] or 0) > 0)
            total = min(len(items), 20)
            if total > 0:
                pct = positive / total * 100
                if pct >= 60:
                    score += 25; details.append(f"赚钱效应{pct:.0f}%✅")
                elif pct >= 40:
                    score += 10; details.append(f"赚钱效应{pct:.0f}%")
                else:
                    score -= 15; details.append(f"亏钱效应{pct:.0f}%⚠️")
    
    # ── ④ 连板梯队 (20分) ──
    if lianban_data is None:
        try:
            lianban_data = kpl.get_lianban_distribution()
        except: lianban_data = None
    
    if lianban_data:
        lb_items = lianban_data.get("List", lianban_data.get("list", []))
        max_height = 0
        for it in lb_items:
            if isinstance(it, list) and len(it) >= 2:
                try:
                    board = int(it[0])
                except (ValueError, TypeError):
                    continue
                if board > max_height: max_height = board
        if max_height >= 4:
            score += 20; details.append(f"连板高度{max_height}板")
        elif max_height >= 3:
            score += 15; details.append(f"连板高度{max_height}板")
        elif max_height >= 2:
            score += 10; details.append(f"连板高度{max_height}板")
    
    # 判定
    if score >= 50: level = "强持续✅"
    elif score >= 25: level = "中持续⚠️"
    else: level = "弱/一日游❌"
    
    return {
        "score": score,
        "level": level,
        "detail": " | ".join(details),
        "dragon_code": dragon_code,
        "dragon_name": dragon_name,
        "zt_count": zt_count if 'zt_count' in dir() else 0,
    }


def find_hot_sectors(min_sustainability: int = 50) -> list:
    """
    第2层主入口: 找出今日资金涌入最猛 + 强持续性的板块
    
    Returns: [{"name": str, "pct": float, "sustainability": dict}, ...]
             只返回持续性评分 >= min_sustainability 的板块
    """
    from kaipanla_client import get_client
    kpl = get_client()
    
    # 获取板块排名
    try:
        sector_data = kpl.get_sector_list()
        if not sector_data:
            return []
        items = sector_data.get("list", sector_data.get("List", []))
        if not items:
            return []
    except:
        return []
    
    # 预加载共享数据(避免重复API调用)
    try: limitup_data = kpl.get_limitup_performance()
    except: limitup_data = None
    limitup_stocks = limitup_data.get("info", []) if limitup_data else []
    
    try: zhaban_list_raw = kpl.get_zhaban_realtime()
    except: zhaban_list_raw = None
    zhaban_list = zhaban_list_raw.get("list", []) if zhaban_list_raw else []
    
    try: me_data = kpl.get_money_effect()
    except: me_data = None
    
    try: lb_data = kpl.get_lianban_distribution()
    except: lb_data = None
    
    # 取涨幅前15板块评估持续性
    results = []
    for item in items[:15]:
        if isinstance(item, list) and len(item) >= 3:
            name = str(item[1]) if item[1] else ""
            pct = float(item[2]) if item[2] else 0
        elif isinstance(item, dict):
            name = item.get("name", item.get("Name", ""))
            pct = float(item.get("pct", item.get("Pct", 0)) or 0)
        else:
            continue
        
        if not name or pct < 0.5:  # 涨幅<0.5%的板块不看
            continue
        
        sus = score_sector_sustainability(
            name, limitup_stocks, zhaban_list, me_data, lb_data
        )
        
        if sus["score"] >= min_sustainability:
            results.append({
                "name": name,
                "pct": round(pct, 2),
                "sustainability": sus,
            })
    
    # 按持续性评分排序
    results.sort(key=lambda x: x["sustainability"]["score"], reverse=True)
    
    logger.info(f"[板块决策] 强持续板块: {len(results)}个 — " +
                ", ".join(f"{r['name']}({r['sustainability']['score']}分)" for r in results[:5]))
    
    return results


def format_pulse_for_ai(p: dict) -> str:
    return (f"【市场温度】{p.get('temperature','?')}({p.get('temperature_score',0)}分)\n"
            f"【赚钱效应】{p.get('money_effect','?')}% ({p.get('money_effect_label','?')})\n"
            f"【连板高度】{p.get('lianban_height',0)}板 {p.get('lianban_dist',{})}\n"
            f"【封板率】{p.get('seal_rate','?')}%\n"
            f"【涨跌家数】涨{p.get('up_count',0)} 跌{p.get('down_count',0)} 比{p.get('ud_ratio','?')}\n"
            f"【量能】{p.get('volume_yi','?')}亿")

if __name__=="__main__":
    r = market_pulse()
    print(format_pulse_for_ai(r))
    print("\n--- 板块持续性测试 ---")
    hot = find_hot_sectors(min_sustainability=25)
    for h in hot:
        print(f"  {h['name']} +{h['pct']:.1f}% | {h['sustainability']['level']} "
              f"({h['sustainability']['score']}分) | {h['sustainability']['detail']}")
