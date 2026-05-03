#!/usr/bin/env python3
"""
jaeger_live_risk.py — 实时风控盾
YOGA V16.0 新增 | 2026-04-12

三层风控：
  层1: 个股级（L2大单出逃 + 红球主动卖占比）
  层2: 板块级（板块溃败 + 龙头松动）
  层3: 市场级（涨跌比 + 封板率 + 北向资金）

功能：出场提醒（推送），不做自动交易指令。

触发时机：每次 intraday.tick 时自动调用（7次/天）
"""

import os
import sys
import json
import datetime
import traceback

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

from jaeger_core import (
    log, log_error, push_wechat, safe_json_load, safe_json_save, get_today_str
)

MODULE = "LiveRisk"
TRACK_PATH = os.path.join(BASE_PATH, "track")
RISK_DIR = os.path.join(TRACK_PATH, "live_risk")

# ─── 层1 个股阈值 ────────────────────────────────────
L1_L2_SELL_THRESHOLD     = 15    # 大单卖出≥15笔 → 出逃预警
L1_ACTIVE_SELL_PCT       = 65    # 主动卖占比>65% → 卖压预警
L1_CONSECUTIVE_OUTFLOW   = 2     # 连续N次tick主力净流出 → 关注

# ─── 层2 板块阈值 ────────────────────────────────────
L2_SECTOR_OUTFLOW_YI     = 5     # 板块净流出≥5亿
L2_SECTOR_DROP_PCT       = 2.0   # 板块跌幅≥2%
L2_RED_STOCKS_THRESHOLD  = 3     # 同板块≥3只翻绿

# ─── 层3 市场阈值 ────────────────────────────────────
L3_RATIO_WEAK            = 0.5   # 涨跌比<0.5 → 市场转弱
L3_SEAL_RATE_PANIC       = 30    # 封板率<30% + 跌停>涨停 → 恐慌
L3_NORTH_OUTFLOW_YI      = 80    # 北向净流出>80亿 → 外资撤退
L3_MOOD_DETERIORATE_PCT  = 30    # 涨跌比开盘vs当前下降>30% → 盘中变脸


def _now():
    return datetime.datetime.now()


def _today():
    return _now().strftime("%Y%m%d")


def _ensure_dir():
    os.makedirs(RISK_DIR, exist_ok=True)


def _alerts_file(date_str=None):
    return os.path.join(RISK_DIR, f"alerts_{date_str or _today()}.json")


def _mood_file(date_str=None):
    return os.path.join(RISK_DIR, f"mood_snapshots_{date_str or _today()}.json")


def _load_fired():
    """加载已触发的告警（防重复推送）"""
    return safe_json_load(_alerts_file(), {"date": _today(), "alerts": [], "fired_keys": []})


def _save_alert(alert_data, alert):
    """保存告警并标记已触发"""
    key = f"{alert['level']}_{alert['layer']}_{alert.get('code', alert.get('sector', 'mkt'))}_{alert['type']}"
    if key in alert_data.get("fired_keys", []):
        return False  # 已推过，不重复
    alert_data["alerts"].append(alert)
    alert_data.setdefault("fired_keys", []).append(key)
    safe_json_save(_alerts_file(), alert_data)
    return True


def _get_positions_and_top10():
    """获取持仓+Top10的ts_code和所在行业"""
    stocks = []
    
    # 持仓
    pos_file = os.path.join(TRACK_PATH, "positions.json")
    pos = safe_json_load(pos_file, [])
    if isinstance(pos, list):
        for p in pos:
            stocks.append({
                "ts_code": p.get("ts_code", p.get("code", "")),
                "name": p.get("name", ""),
                "industry": p.get("industry", ""),
                "type": "position",
            })
    
    # Top10
    try:
        import yoga_state
        state = yoga_state.load()
        for t in state.get("top10", []):
            ts_code = t.get("ts_code", t.get("code", ""))
            if ts_code and ts_code not in {s["ts_code"] for s in stocks}:
                stocks.append({
                    "ts_code": ts_code,
                    "name": t.get("name", ""),
                    "industry": t.get("industry", ""),
                    "type": "top10",
                    "action": t.get("action", t.get("brain_action", "")),
                })
    except Exception:
        pass
    
    return stocks


# ═════════════════════════════════════════════════════════════
# 层1：个股级风控 — L2大单驱动
# ═════════════════════════════════════════════════════════════

def check_layer1(stocks, alert_data):
    """个股级L2大单风控"""
    alerts = []
    
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception:
        return alerts

    for stock in stocks:
        ts_code = stock["ts_code"]
        symbol = ts_code.split(".")[0] if "." in ts_code else ts_code
        name = stock.get("name", symbol)
        
        try:
            # [V17.0] 红球大单净额健康度检查（替代L2方向误判逻辑）
            rb_health = kpl.get_red_ball(symbol)
            if rb_health:
                _zjb = float(rb_health.get("ZJB", 0) or 0)
                _zjs = float(rb_health.get("ZJS", 0) or 0)
                _net = _zjb + _zjs  # 净流入(正=流入)
                _net_wan = _net / 10000
                _ab = float(rb_health.get("activeBuy", 0) or 0)
                _pb = float(rb_health.get("passiveBuy", 0) or 0)
                _asl = abs(float(rb_health.get("ActiveSell", 0) or 0))
                _psl = abs(float(rb_health.get("PassiveSell", 0) or 0))
                _buy_total = _ab + _pb
                _sell_total = _asl + _psl
                _active_buy_pct = _ab / _buy_total * 100 if _buy_total > 0 else 50
                _active_sell_pct = _asl / _sell_total * 100 if _sell_total > 0 else 50
                _trend = rb_health.get("trend", [])

                # 计算健康度 (0~100)
                _health = 0
                _h_reasons = []

                # 红球净额方向 (0~40)
                if _net_wan > 50000:
                    _health += 40; _h_reasons.append(f"净入{_net_wan/10000:.1f}亿(强)")
                elif _net_wan > 0:
                    _health += 25; _h_reasons.append(f"净入{_net_wan/10000:.2f}亿")
                elif _net_wan > -50000:
                    _health += 10; _h_reasons.append(f"净出{abs(_net_wan)/10000:.2f}亿")
                else:
                    _health += 0; _h_reasons.append(f"净出{abs(_net_wan)/10000:.1f}亿")

                # 主动买占比 (0~30)
                if _active_buy_pct > 60:
                    _health += 30; _h_reasons.append(f"主动买{_active_buy_pct:.0f}%")
                elif _active_buy_pct > 50:
                    _health += 20; _h_reasons.append(f"主动买{_active_buy_pct:.0f}%")
                else:
                    _health += 5; _h_reasons.append(f"主动买仅{_active_buy_pct:.0f}%")

                # 趋势斜率 (0~30)
                if len(_trend) >= 10:
                    _first_net = _trend[0][2] if len(_trend[0]) > 2 else 0
                    _last_net = _trend[-1][2] if len(_trend[-1]) > 2 else 0
                    if _last_net > _first_net and _last_net > 0:
                        _health += 30; _h_reasons.append("趋势流入📈")
                    elif _last_net > _first_net:
                        _health += 20; _h_reasons.append("流出减缓")
                    else:
                        _health += 5; _h_reasons.append("趋势流出📉")

                # 根据健康度产生信号
                if _health < 20:
                    _signal = "EXIT"
                    alert = {
                        "time": _now().strftime("%H:%M:%S"),
                        "level": "RED",
                        "layer": "L1",
                        "type": "health_critical",
                        "code": ts_code,
                        "name": name,
                        "detail": f"健康度{_health}分 | {' | '.join(_h_reasons)}",
                        "suggestion": f"⛔ 立即止损: 红球净额{_net_wan/10000:.2f}亿+主动买{_active_buy_pct:.0f}%",
                        "health_score": _health,
                    }
                    if _save_alert(alert_data, alert):
                        alerts.append(alert)
                elif _health < 40:
                    alert = {
                        "time": _now().strftime("%H:%M:%S"),
                        "level": "RED",
                        "layer": "L1",
                        "type": "health_low",
                        "code": ts_code,
                        "name": name,
                        "detail": f"健康度{_health}分 | {' | '.join(_h_reasons)}",
                        "suggestion": f"🔴 减仓至半仓: 资金面转弱",
                        "health_score": _health,
                    }
                    if _save_alert(alert_data, alert):
                        alerts.append(alert)
            
            # 红球主动卖占比
            rb = kpl.get_red_ball(symbol)
            if rb:
                active_sell = float(rb.get("ActiveSell", 0) or 0)
                passive_sell = float(rb.get("PassiveSell", 0) or 0)
                total_sell = active_sell + passive_sell
                
                if total_sell > 0:
                    active_sell_pct = active_sell / total_sell * 100
                    
                    if active_sell_pct > L1_ACTIVE_SELL_PCT:
                        zjb = float(rb.get("ZJB", 0) or 0)
                        zjs = float(rb.get("ZJS", 0) or 0)
                        net_yi = (zjb + zjs) / 1e8  # 净流入（亿）
                        
                        alert = {
                            "time": _now().strftime("%H:%M:%S"),
                            "level": "YELLOW",
                            "layer": "L1",
                            "type": "active_sell_high",
                            "code": ts_code,
                            "name": name,
                            "detail": f"主动卖占比{active_sell_pct:.0f}% | 大单净{'入' if net_yi > 0 else '出'}{abs(net_yi):.1f}亿",
                            "suggestion": "主力出货迹象，密切关注量价配合"
                        }
                        if _save_alert(alert_data, alert):
                            alerts.append(alert)
        
        except Exception as e:
            log(f"[{MODULE}] L1 {name} 检查异常: {e}", level="debug")
    
    return alerts


# ═════════════════════════════════════════════════════════════
# 层2：板块级风控 — sector_anomaly + radar
# ═════════════════════════════════════════════════════════════

def check_layer2(stocks, alert_data):
    """板块级风控"""
    alerts = []
    
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception:
        return alerts

    # 获取持仓涉及的行业
    stock_industries = {}
    for s in stocks:
        ind = s.get("industry", "")
        if ind:
            stock_industries.setdefault(ind, []).append(s)

    if not stock_industries:
        return alerts

    # sector_anomaly 检查
    sector_data = kpl.get_sector_anomaly()
    if sector_data and "list" in sector_data:
        for item in sector_data["list"]:
            if not isinstance(item, list) or len(item) < 10:
                continue
            sector_name = str(item[1])
            pct = float(item[3]) if item[3] else 0
            net_inflow = float(item[6]) if item[6] else 0
            net_inflow_yi = net_inflow / 1e8

            # 检查是否和持仓行业相关
            matched_stocks = []
            for ind, slist in stock_industries.items():
                if sector_name in ind or ind in sector_name:
                    matched_stocks.extend(slist)

            if not matched_stocks:
                continue

            # 板块溃败检查
            if pct <= -L2_SECTOR_DROP_PCT and net_inflow_yi <= -L2_SECTOR_OUTFLOW_YI:
                names = ", ".join(s["name"] for s in matched_stocks[:3])
                alert = {
                    "time": _now().strftime("%H:%M:%S"),
                    "level": "RED",
                    "layer": "L2",
                    "type": "sector_collapse",
                    "sector": sector_name,
                    "detail": f"板块跌{pct:.1f}% | 净流出{abs(net_inflow_yi):.1f}亿",
                    "affected": names,
                    "suggestion": f"持仓受影响: {names}，观察是否继续恶化"
                }
                if _save_alert(alert_data, alert):
                    alerts.append(alert)

            # 板块净流出但未大跌（早期预警）
            elif net_inflow_yi <= -L2_SECTOR_OUTFLOW_YI and pct > -L2_SECTOR_DROP_PCT:
                names = ", ".join(s["name"] for s in matched_stocks[:3])
                alert = {
                    "time": _now().strftime("%H:%M:%S"),
                    "level": "YELLOW",
                    "layer": "L2",
                    "type": "sector_outflow",
                    "sector": sector_name,
                    "detail": f"净流出{abs(net_inflow_yi):.1f}亿 但板块仍+{pct:.1f}%",
                    "affected": names,
                    "suggestion": "资金在涨中撤退，注意尾盘回落风险"
                }
                if _save_alert(alert_data, alert):
                    alerts.append(alert)

    # radar 龙头松动检查
    radar_data = kpl.get_radar()
    if radar_data and "list" in radar_data:
        for r in radar_data["list"]:
            if not isinstance(r, dict):
                continue
            if r.get("status") == "封涨大减":
                stock_name = r.get("stock_name", "")
                stock_id = r.get("stockid", "")
                # 检查是否与持仓相关（同板块）
                for ind, slist in stock_industries.items():
                    if any(s["name"] == stock_name for s in slist):
                        alert = {
                            "time": _now().strftime("%H:%M:%S"),
                            "level": "YELLOW",
                            "layer": "L2",
                            "type": "leader_weakening",
                            "sector": ind,
                            "detail": f"持仓{stock_name} 封单大减: {r.get('content', '')}",
                            "suggestion": "龙头封板松动，明日风险加大"
                        }
                        if _save_alert(alert_data, alert):
                            alerts.append(alert)
                        break

    return alerts


# ═════════════════════════════════════════════════════════════
# 层3：市场级风控 — mood + breakrate + northbound
# ═════════════════════════════════════════════════════════════

def check_layer3(alert_data):
    """市场级风控"""
    alerts = []
    
    try:
        from kaipanla_client import get_client
        kpl = get_client()
    except Exception:
        return alerts

    now_time = _now().strftime("%H:%M:%S")

    # ── 涨跌家数检查 ──
    mood = kpl.get_mood_count()
    if mood and "list" in mood:
        m = mood["list"]
        up = int(m.get("SZJS", 0) or 0)     # 上涨家数
        down = int(m.get("XDJS", 0) or 0)   # 下跌家数
        zt = int(m.get("ZTJS", 0) or 0)     # 涨停
        dt = int(m.get("DTJS", 0) or 0)     # 跌停

        # 保存情绪快照
        _ensure_dir()
        moods = safe_json_load(_mood_file(), {"date": _today(), "snapshots": []})
        moods["snapshots"].append({
            "time": now_time,
            "up": up, "down": down, "zt": zt, "dt": dt,
            "ratio": round(up / max(down, 1), 2)
        })
        safe_json_save(_mood_file(), moods)

        ratio = up / max(down, 1)

        # 市场转弱
        if ratio < L3_RATIO_WEAK:
            alert = {
                "time": now_time,
                "level": "YELLOW",
                "layer": "L3",
                "type": "market_weak",
                "detail": f"涨跌比{ratio:.2f} (涨{up}/跌{down}, 涨停{zt}/跌停{dt})",
                "suggestion": "市场偏弱，新仓谨慎"
            }
            if _save_alert(alert_data, alert):
                alerts.append(alert)

        # 恐慌信号
        if dt > zt:
            alert = {
                "time": now_time,
                "level": "RED",
                "layer": "L3",
                "type": "market_panic",
                "detail": f"跌停{dt} > 涨停{zt} | 涨跌比{ratio:.2f}",
                "suggestion": "恐慌信号，暂停操作观望"
            }
            if _save_alert(alert_data, alert):
                alerts.append(alert)

        # 盘中变脸检测（对比首次快照）
        if len(moods["snapshots"]) >= 2:
            first = moods["snapshots"][0]
            first_ratio = first.get("ratio", 1)
            if first_ratio > 0:
                deterioration = (first_ratio - ratio) / first_ratio * 100
                if deterioration > L3_MOOD_DETERIORATE_PCT:
                    alert = {
                        "time": now_time,
                        "level": "YELLOW",
                        "layer": "L3",
                        "type": "mood_deteriorate",
                        "detail": f"涨跌比从{first_ratio:.2f}恶化到{ratio:.2f} (下降{deterioration:.0f}%)",
                        "suggestion": "盘中情绪急转，注意保护利润"
                    }
                    if _save_alert(alert_data, alert):
                        alerts.append(alert)

    # ── 封板率检查 ──
    br = kpl.get_break_rate()
    if br and "info" in br:
        info = br["info"]
        if isinstance(info, list) and info:
            row = info[0]
            if isinstance(row, list) and len(row) >= 5:
                seal_rate = float(row[4]) if row[4] else 0
                if seal_rate < L3_SEAL_RATE_PANIC and mood:
                    m = mood.get("list", {})
                    dt = int(m.get("DTJS", 0) or 0)
                    zt = int(m.get("ZTJS", 0) or 0)
                    if dt > zt:
                        alert = {
                            "time": now_time,
                            "level": "RED",
                            "layer": "L3",
                            "type": "seal_rate_panic",
                            "detail": f"封板率仅{seal_rate:.1f}% + 跌停{dt}>涨停{zt}",
                            "suggestion": "板面极差，避免新开仓"
                        }
                        if _save_alert(alert_data, alert):
                            alerts.append(alert)

    # ── 北向资金检查 ──
    north = kpl.get_northbound()
    if north and "list" in north:
        # northbound数据可能带水印"kaipanla.com"，需要过滤
        nl = north["list"]
        if isinstance(nl, list) and nl:
            # 尝试解析有效数据
            valid_data = [item for item in nl if isinstance(item, list) 
                         and any(isinstance(v, (int, float)) for v in item)]
            if valid_data:
                try:
                    # 通常第一条有效数据包含今日北向净流入
                    first_valid = valid_data[0]
                    # 北向净流入通常在特定位置，需要根据实际数据确定
                    # 暂时跳过，等实盘观察数据结构
                    pass
                except Exception:
                    pass

    return alerts


# ═════════════════════════════════════════════════════════════
# 主入口
# ═════════════════════════════════════════════════════════════

def run_risk_check():
    """执行完整风控检查"""
    _ensure_dir()
    log(f"[{MODULE}] ═══ 实时风控扫描 ═══")

    alert_data = _load_fired()
    stocks = _get_positions_and_top10()
    all_alerts = []

    if stocks:
        # 层1：个股级
        l1 = check_layer1(stocks, alert_data)
        all_alerts.extend(l1)

        # 层2：板块级
        l2 = check_layer2(stocks, alert_data)
        all_alerts.extend(l2)
    else:
        log(f"[{MODULE}] 无持仓/Top10，跳过层1/2")

    # 层3：市场级（无论是否有持仓都检查）
    l3 = check_layer3(alert_data)
    all_alerts.extend(l3)

    # 汇总推送
    if all_alerts:
        red_alerts = [a for a in all_alerts if a["level"] == "RED"]
        yellow_alerts = [a for a in all_alerts if a["level"] == "YELLOW"]

        lines = []
        if red_alerts:
            lines.append("🔴 高危告警:")
            for a in red_alerts:
                target = a.get("name", a.get("sector", "市场"))
                lines.append(f"  {target} | {a['detail']}")
                lines.append(f"  → {a['suggestion']}")
        if yellow_alerts:
            lines.append("🟡 关注提醒:")
            for a in yellow_alerts:
                target = a.get("name", a.get("sector", "市场"))
                lines.append(f"  {target} | {a['detail']}")

        push_wechat(
            f"🛡️ 风控 | 🔴{len(red_alerts)} 🟡{len(yellow_alerts)}",
            "\n".join(lines),
            module=MODULE
        )

    log(f"[{MODULE}] 风控完成: 🔴{sum(1 for a in all_alerts if a['level']=='RED')} "
        f"🟡{sum(1 for a in all_alerts if a['level']=='YELLOW')}")

    return all_alerts


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="实时风控盾 V16.0")
    parser.add_argument("action", nargs="?", default="check",
                       choices=["check", "test"],
                       help="check=执行风控, test=测试模式")
    args = parser.parse_args()

    if args.action == "test":
        print("=== 实时风控测试 ===")
        alerts = run_risk_check()
        print(f"\n总计 {len(alerts)} 条告警")
        for a in alerts:
            emoji = "🔴" if a["level"] == "RED" else "🟡"
            print(f"  {emoji} [{a['layer']}] {a.get('name', a.get('sector', '市场'))} | {a['detail']}")
    else:
        run_risk_check()
