"""
机构行为评分模块 v2.0
调用 relay 的 akshare 接口，返回综合评分

评分维度 (v2.1 - 删除北向资金，2023年后不再公开个股数据):
  - 龙虎榜: 机构席位净买入（使用汇总字段）
  - 融资余额: 杠杆资金趋势（带多日回退）
  - 筹码集中: 股东人数变化
  - 解禁风险: 30日内解禁比例
"""
import requests
from datetime import datetime, timedelta
from functools import lru_cache

RELAY = "http://127.0.0.1:5088"
TIMEOUT = 10

# ============================================================
# 基础数据获取 (带缓存)
# ============================================================


@lru_cache(maxsize=1)
def _get_dragon_tiger_cached(date_key: str) -> list:
    """龙虎榜数据（stock_lhb_detail_em 汇总）"""
    try:
        r = requests.get(f"{RELAY}/api/akshare/dragon_tiger", timeout=TIMEOUT)
        data = r.json()
        return data.get("data", []) if data.get("ok") else []
    except:
        return []

@lru_cache(maxsize=1)
def _get_unlock_cached(date_key: str) -> list:
    """解禁数据"""
    try:
        r = requests.get(f"{RELAY}/api/akshare/unlock_schedule", timeout=TIMEOUT)
        data = r.json()
        return data.get("data", []) if data.get("ok") else []
    except:
        return []

def _today_key() -> str:
    return datetime.now().strftime("%Y%m%d")

# ============================================================
# 评分函数
# ============================================================


def score_dragon_tiger(symbol: str) -> dict:
    """
    龙虎榜评分 (个股) - v2 修正字段名
    relay 返回 stock_lhb_detail_em() 汇总数据:
      代码, 名称, 龙虎榜净买额, 龙虎榜买入额, 龙虎榜卖出额, 上榜原因, 涨跌幅 ...
    返回: {"score": -10~+10, "detail": {...}}
    """
    symbol = str(symbol).split(".")[0].zfill(6)
    data = _get_dragon_tiger_cached(_today_key())
    
    # 筛选该股票 - 使用正确字段名 "代码"
    rows = [r for r in data if str(r.get("代码", "")).zfill(6) == symbol]
    
    if not rows:
        return {"score": 0, "detail": {"reason": "无龙虎榜记录", "on_list": False}}
    
    # 使用汇总字段计算 (v2 修正)
    total_net = 0
    total_buy = 0
    total_sell = 0
    
    for r in rows:
        net = r.get("龙虎榜净买额", 0)
        buy = r.get("龙虎榜买入额", 0)
        sell = r.get("龙虎榜卖出额", 0)
        try:
            total_net += float(net or 0)
            total_buy += float(buy or 0)
            total_sell += float(sell or 0)
        except (ValueError, TypeError):
            pass
    
    # 评分 (净买额，单位元)
    if total_net > 1e8:       # >1亿
        score = 10
    elif total_net > 5000e4:  # >5000万
        score = 7
    elif total_net > 2000e4:  # >2000万
        score = 5
    elif total_net > 0:       # 净买入
        score = 3
    elif total_net > -2000e4:
        score = -2
    elif total_net > -5000e4:
        score = -5
    else:
        score = -8
    
    # 提取上榜原因
    reasons = list(set(str(r.get("上榜原因", "")) for r in rows if r.get("上榜原因")))
    
    return {
        "score": score,
        "detail": {
            "on_list": True,
            "net_amount": total_net,
            "buy_amount": total_buy,
            "sell_amount": total_sell,
            "reasons": reasons,
            "appearances": len(rows)
        }
    }


def score_margin(symbol: str, trade_date: str = None) -> dict:
    """
    融资余额趋势评分 (个股) - v2 多日回退
    """
    symbol = str(symbol).split(".")[0].zfill(6)
    
    # 尝试最近几个交易日，找到有数据的
    rows = []
    tried_dates = []
    for offset in range(0, 7):
        date = (datetime.now() - timedelta(days=offset)).strftime("%Y%m%d")
        tried_dates.append(date)
        try:
            r = requests.post(
                f"{RELAY}/api/akshare/margin_detail",
                json={"symbols": [symbol], "date": date},
                timeout=TIMEOUT
            )
            data = r.json()
            if data.get("ok"):
                sym_rows = data.get("data", {}).get(symbol, [])
                if sym_rows:
                    rows = sym_rows
                    break
        except:
            continue
    
    if not rows:
        return {"score": 0, "detail": {"reason": "无融资数据", "tried_dates": tried_dates[:3]}}
    
    # 取融资余额 - 检查多种可能的字段名
    balance = None
    balance_field = None
    for row in rows[:1]:  # 单日数据通常只有1条
        for k in ["融资余额", "融资余额(元)", "本日融资余额(元)", "本日余额", "融资余额(亿元)"]:
            if k in row and row[k] is not None:
                try:
                    balance = float(row[k])
                    balance_field = k
                except:
                    pass
                break
    
    if balance is None:
        return {"score": 0, "detail": {"reason": "无融资余额字段", "available_keys": list(rows[0].keys()) if rows else []}}
    
    # 单日数据无法算趋势，用融资净买入作为替代指标
    net_buy = None
    for k in ["融资净买入", "融资买入额", "本日融资买入额(元)", "融资净买额"]:
        if k in rows[0] and rows[0][k] is not None:
            try:
                net_buy = float(rows[0][k])
            except:
                pass
            break
    
    if net_buy is not None:
        # 用融资净买入评分
        if net_buy > 1e8:
            score = 8
        elif net_buy > 5000e4:
            score = 5
        elif net_buy > 1000e4:
            score = 3
        elif net_buy > 0:
            score = 1
        elif net_buy > -1000e4:
            score = -1
        elif net_buy > -5000e4:
            score = -3
        else:
            score = -6
    else:
        # 没有净买入字段，仅靠余额给中性分
        score = 0
    
    return {
        "score": score,
        "detail": {
            "balance": balance,
            "balance_field": balance_field,
            "net_buy": net_buy,
            "data_keys": list(rows[0].keys()) if rows else []
        }
    }


def score_holder_concentration(symbol: str) -> dict:
    """
    筹码集中度评分 (股东增减持) - v2 改进
    基于 stock_shareholder_change_ths: 大股东增减持记录
    增持 = 看好 = 正面，减持 = 负面
    """
    symbol = str(symbol).split(".")[0].zfill(6)
    
    try:
        r = requests.get(
            f"{RELAY}/api/akshare/holder_count",
            params={"symbol": symbol},
            timeout=TIMEOUT
        )
        data = r.json()
        rows = data.get("data", [])
    except:
        rows = []
    
    if not rows:
        return {"score": 0, "detail": {"reason": "无股东数据"}}
    
    # 解析变动数量
    changes = []
    for row in rows[-6:]:  # 最近6条记录
        chg = row.get("变动数量", "")
        chg_str = str(chg)
        
        if "增持" in chg_str:
            try:
                num = float(chg_str.replace("增持", "").replace("万", "").replace("股", "").replace(",", "").strip())
                changes.append(abs(num))
            except:
                changes.append(1)
        elif "减持" in chg_str:
            try:
                num = float(chg_str.replace("减持", "").replace("万", "").replace("股", "").replace(",", "").strip())
                changes.append(-abs(num))
            except:
                changes.append(-1)
    
    if not changes:
        return {"score": 0, "detail": {"reason": "无变动记录"}}
    
    # 计算趋势特征 - v2 增加区分度
    recent = changes[-1] if changes else 0
    positive_count = sum(1 for c in changes if c > 0)
    negative_count = sum(1 for c in changes if c < 0)
    total_changes = len(changes)
    
    # 增持/减持比例
    if total_changes > 0:
        pos_ratio = positive_count / total_changes
    else:
        pos_ratio = 0.5
    
    # 最近变动加权评分
    if pos_ratio >= 0.8:       # 绝大多数增持
        score = 8
    elif pos_ratio >= 0.6:     # 多数增持
        score = 5
    elif pos_ratio >= 0.4:     # 持平
        score = 1
    elif pos_ratio >= 0.2:     # 多数减持
        score = -4
    else:                       # 绝大多数减持
        score = -7
    
    # 最近一条的方向微调
    if recent > 0 and score < 8:
        score += 1
    elif recent < 0 and score > -8:
        score -= 1
    
    return {
        "score": max(-10, min(10, score)),
        "detail": {
            "recent_change": recent,
            "positive_count": positive_count,
            "negative_count": negative_count,
            "pos_ratio": round(pos_ratio, 2),
            "total_records": len(rows)
        }
    }


def check_unlock_risk(symbol: str, days: int = 30) -> dict:
    """
    解禁风险检查
    返回: {"risky": bool, "detail": {...}}
    """
    symbol = str(symbol).split(".")[0].zfill(6)
    data = _get_unlock_cached(_today_key())
    
    today = datetime.now()
    cutoff = today + timedelta(days=days)
    
    risky_records = []
    for row in data:
        code = str(row.get("代码", row.get("证券代码", row.get("股票代码", "")))).zfill(6)
        if code != symbol:
            continue
        
        # 解析解禁日期
        date_str = row.get("解禁日期", row.get("上市日期", ""))
        try:
            if isinstance(date_str, str):
                unlock_date = datetime.strptime(date_str[:10], "%Y-%m-%d")
            else:
                unlock_date = date_str
            
            if today <= unlock_date <= cutoff:
                ratio = row.get("解禁比例", row.get("占总股本比例", 0))
                if ratio:
                    try:
                        ratio = float(str(ratio).replace("%", ""))
                    except:
                        ratio = 0
                risky_records.append({
                    "date": str(unlock_date.date()),
                    "ratio": ratio,
                    "shares": row.get("解禁数量", row.get("解禁股数", ""))
                })
        except:
            continue
    
    # 风险判定: 30日内解禁超过5%
    total_ratio = sum(r.get("ratio", 0) for r in risky_records)
    
    return {
        "risky": total_ratio > 5,
        "detail": {
            "unlock_in_30d": len(risky_records),
            "total_ratio": round(total_ratio, 2),
            "records": risky_records[:3]
        }
    }


# ============================================================
# 综合评分 v2 - 动态权重
# ============================================================

def get_composite_score(symbol: str, weights: dict = None) -> dict:
    """
    综合机构行为评分 v2
    
    改进:
    - 动态权重: 当某维度无数据时自动重新分配权重
    - 修正归一化公式
    
    返回: {"score": -100~100, "grade": "A/B/C/D/F", "components": {...}, "flags": [...]}
    """
    if weights is None:
        weights = {
            "dragon_tiger": 0.35,
            "margin": 0.25,
            "holder": 0.20,
            "unlock_penalty": 0.20
        }
    
    symbol = str(symbol).split(".")[0].zfill(6)
    
    # 获取各维度评分 (v2.1: 删除北向资金，2023年后不再公开个股数据)
    dt = score_dragon_tiger(symbol)
    mg = score_margin(symbol)
    hd = score_holder_concentration(symbol)
    ul = check_unlock_risk(symbol)
    
    # 构建有效评分维度 (排除无数据得0分的)
    raw_scores = {}
    active_weights = {}
    
    # 龙虎榜 - 只有上榜才算有效维度
    if dt["detail"].get("on_list"):
        raw_scores["dragon_tiger"] = dt["score"]
        active_weights["dragon_tiger"] = weights.get("dragon_tiger", 0.25)
    
    # 融资 - 有数据才算
    if mg["score"] != 0 or mg["detail"].get("balance"):
        raw_scores["margin"] = mg["score"]
        active_weights["margin"] = weights.get("margin", 0.20)
    
    # 筹码 - 有变动记录才算
    if hd["score"] != 0 or hd["detail"].get("recent_change"):
        raw_scores["holder"] = hd["score"]
        active_weights["holder"] = weights.get("holder", 0.15)
    
    # 重新归一化权重
    total_weight = sum(active_weights.values())
    if total_weight > 0:
        for k in active_weights:
            active_weights[k] /= total_weight
    
    # 加权求和
    weighted_sum = 0
    for k, s in raw_scores.items():
        w = active_weights.get(k, 0)
        weighted_sum += s * w
    
    # 解禁惩罚 (独立于权重归一化)
    if ul["risky"]:
        weighted_sum -= 3  # 固定扣3分
    
    # 归一化到 -100 ~ +100
    # 各维度分数范围 -10~+10，加权后仍是 -10~+10
    final_score = weighted_sum * 10  # 放大到 -100~+100
    final_score = max(-100, min(100, round(final_score, 1)))
    
    # 评级
    if final_score >= 60:
        grade = "A"
    elif final_score >= 30:
        grade = "B"
    elif final_score >= 0:
        grade = "C"
    elif final_score >= -30:
        grade = "D"
    else:
        grade = "F"
    
    # 标记
    flags = []
    if dt["detail"].get("on_list"):
        flags.append("龙虎榜")
        if dt["score"] >= 5:
            flags.append("机构净买")
        elif dt["score"] <= -5:
            flags.append("机构净卖")
    if mg["score"] >= 5:
        flags.append("融资增加")
    elif mg["score"] <= -5:
        flags.append("融资减少")
    if ul["risky"]:
        flags.append(f"解禁风险({ul['detail']['total_ratio']}%)")
    if hd["score"] >= 5:
        flags.append("筹码集中")
    elif hd["score"] <= -5:
        flags.append("筹码分散")
    
    if not flags:
        # 给一个基本描述
        if final_score > 0:
            flags.append("偏多")
        elif final_score < 0:
            flags.append("偏空")
        else:
            flags.append("中性")
    
    return {
        "symbol": symbol,
        "score": final_score,
        "grade": grade,
        "flags": flags,
        "active_dimensions": list(raw_scores.keys()),
        "components": {
            "dragon_tiger": dt,
            "margin": mg,
            "holder": hd,
            "unlock": ul
        }
    }


# ============================================================
# 批量评分
# ============================================================

def batch_score(symbols: list) -> dict:
    """批量评分，返回 {symbol: score_result}"""
    from concurrent.futures import ThreadPoolExecutor
    
    results = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futures = {ex.submit(get_composite_score, s): s for s in symbols}
        for f in futures:
            sym = futures[f]
            try:
                results[sym] = f.result()
            except Exception as e:
                results[sym] = {"symbol": sym, "score": 0, "grade": "?", "error": str(e)}
    
    return results


# ============================================================
# CLI 测试
# ============================================================
if __name__ == "__main__":
    import sys
    import json
    
    if len(sys.argv) > 1:
        sym = sys.argv[1]
    else:
        sym = "000001"
    
    print(f"=== {sym} 机构行为评分 v2 ===")
    result = get_composite_score(sym)
    print(json.dumps(result, ensure_ascii=False, indent=2))
