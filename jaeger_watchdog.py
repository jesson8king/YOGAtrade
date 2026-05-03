#!/usr/bin/env python3
"""
jaeger_watchdog.py — Top10 候选股盘中进场信号监控器
功能:
  - 每次 tick 扫描 top10 实时价格
  - 严格版进场信号: 价格进入 entry_zone + 当日曾回踩低点后反弹
  - 放弃信号: 价格明确跌破 entry_zone 下沿 (>1%)
  - 防重复: 每只股票每种信号当日只推送一次
"""
import os, sys, json, datetime
import requests

BASE_PATH = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
TRACK_PATH = os.path.join(BASE_PATH, "track")
RELAY_URL  = "http://127.0.0.1:5088"
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
RELAY_TOKEN = get_config('relay_secret', '')

# ── V15.0: 开盘啦盘中监控 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None


def _today():
    return datetime.datetime.now().strftime("%Y%m%d")

def _now_str():
    return datetime.datetime.now().strftime("%H:%M")

def _log(msg):
    print(f"  [Watchdog] {msg}", flush=True)

# ─── 防重复推送 ────────────────────────────────────────────────
def _fired_file():
    return os.path.join(TRACK_PATH, f"watchdog_fired_{_today()}.json")

def _load_fired():
    fp = _fired_file()
    try:
        return json.load(open(fp)) if os.path.exists(fp) else {}
    except Exception:
        return {}

def _save_fired(fired: dict):
    os.makedirs(TRACK_PATH, exist_ok=True)
    with open(_fired_file(), "w") as f:
        json.dump(fired, f, ensure_ascii=False, indent=2)

# ─── 工具函数 ──────────────────────────────────────────────────
def _ts_to_relay(ts_code: str) -> str:
    """600519.SH → sh600519"""
    code, mkt = ts_code.split(".")
    return f"sh{code}" if mkt == "SH" else f"sz{code}"

def _calc_rr(entry: float, stop: float, target: float) -> str:
    try:
        risk = entry - stop
        reward = target - entry
        if risk <= 0 or reward <= 0:
            return "N/A"
        return f"1:{reward/risk:.1f}"
    except Exception:
        return "N/A"

# ─── 行情获取 ──────────────────────────────────────────────────
def _get_snapshots(ts_codes: list) -> dict:
    """返回 {ts_code: snapshot_dict}"""
    relay_codes = [_ts_to_relay(c) for c in ts_codes]
    # 建立纯数字code → ts_code 映射
    code_map = {c.split(".")[0]: c for c in ts_codes}
    try:
        resp = requests.post(
            f"{RELAY_URL}/api/snapshot/batch",
            json={"codes": relay_codes},
            headers={"X-Auth-Token": RELAY_TOKEN},
            timeout=10
        )
        items = resp.json().get("data", [])
        result = {}
        for item in items:
            raw_code = str(item.get("code", ""))
            ts = code_map.get(raw_code)
            if ts:
                result[ts] = item
        return result
    except Exception as e:
        _log(f"⚠️ 快照获取失败: {e}")
        return {}

# ─── 推送 ─────────────────────────────────────────────────────
def _push(title: str, content: str):
    try:
        sys.path.insert(0, BASE_PATH)
        from jaeger_core import push_wechat
        push_wechat(title, content)
        _log(f"📱 推送: {title}")
    except Exception as e:
        _log(f"⚠️ 推送失败: {e}")

# ─── 主函数 ───────────────────────────────────────────────────
def run_watch():
    sys.path.insert(0, BASE_PATH)
    import yoga_state

    top10 = yoga_state.get_top10()
    if not top10:
        _log("top10 为空，跳过")
        return

    state = yoga_state.load()
    positions = {p.get("ts_code") for p in state.get("positions", [])}
    fired = _load_fired()

    ts_codes = [p["ts_code"] for p in top10 if p.get("ts_code")]
    _log(f"扫描 {len(ts_codes)} 只候选股...")
    snaps = _get_snapshots(ts_codes)

    entry_count = 0
    abandon_count = 0

    for pick in top10:
        ts_code = pick.get("ts_code", "")
        name    = pick.get("name", ts_code)
        ez      = pick.get("entry_zone", [])
        stop_loss = float(pick.get("stop_loss", 0) or 0)
        target    = float(pick.get("target", 0) or 0)
        theory    = pick.get("theory_summary", "")
        score     = pick.get("inst_score", 0)
        # Brain 昨晚判断（字段可能叫 tactic/action/decision）
        ai_judge  = (pick.get("tactic") or pick.get("action") or
                     pick.get("decision") or pick.get("ai_tactic") or "")

        if not ez or len(ez) < 2:
            continue

        ez_low  = float(ez[0])
        ez_high = float(ez[1])

        snap = snaps.get(ts_code)
        if not snap:
            continue

        current = float(snap.get("price", 0))
        low_day = float(snap.get("low", current))
        if current <= 0:
            continue

        # 已持仓 → 跳过
        if ts_code in positions:
            continue

        key_entry   = f"{ts_code}_entry"
        key_abandon = f"{ts_code}_abandon"

        # ── 进场信号（严格版）──────────────────────────────
        # 条件1: 当前价在 entry_zone 内
        # 条件2: 当日最低曾触及 entry_zone 下沿附近（回踩）
        # 条件3: 当前价从最低点反弹 ≥ 1%（确认反弹，非持续下跌）
        in_zone      = ez_low <= current <= ez_high
        touched_low  = low_day <= ez_low * 1.005
        bounced      = current >= low_day * 1.005  # 从当日最低点反弹 ≥ 0.5%%

        if in_zone and touched_low and bounced and key_entry not in fired:
            rr = _calc_rr(current, stop_loss, target)
            ai_str = f"{ai_judge}（AI昨晚）" if ai_judge else "未记录"
            content = (
                f"📍 当前价: {current:.2f} 元\n"
                f"🎯 进场区间: {ez_low:.2f} ~ {ez_high:.2f}\n"
                f"🛡️ 止损: {stop_loss:.2f} 元\n"
                f"🎯 目标: {target:.2f} 元\n"
                f"📊 五理论: {theory}\n"
                f"💡 AI判断: {ai_str}\n"
                f"⭐ 综合评分: {score:.1f}\n\n"
                f"盈亏比: {rr} | 触发: {_now_str()}"
            )
            _push(f"🚨 进场信号 | {name}({ts_code})", content)
            fired[key_entry] = {"time": _now_str(), "price": current, "type": "entry"}
            entry_count += 1

        # ── 放弃信号 ────────────────────────────────────────
        # 当前价跌破 entry_zone 下沿超过 1%，放弃本轮机会
        broke = current < ez_low * 0.99

        if broke and key_abandon not in fired:
            drop_pct = (ez_low - current) / ez_low * 100
            content = (
                f"📍 当前价: {current:.2f} 元\n"
                f"⚠️ 跌破进场下沿 {ez_low:.2f} 元（偏离 -{drop_pct:.1f}%）\n"
                f"📊 五理论: {theory}\n"
                f"💡 AI判断: {ai_judge or '未记录'}\n\n"
                f"建议: 本轮不追，等下一个合适位置 | 触发: {_now_str()}"
            )
            _push(f"⚠️ 放弃信号 | {name}({ts_code})", content)
            fired[key_abandon] = {"time": _now_str(), "price": current, "type": "abandon"}
            abandon_count += 1

    # === 信号追踪（每日首次 tick 执行）===
    if "logic_checked" not in fired:
        try:
            from jaeger_signal_tracker import track_signals
            track_signals(top10)
            # track_signals 内部更新 fired 并保存
            fired = _load_fired()  # 重新读取
        except Exception as _te:
            _log(f"信号追踪异常（不影响主流程）: {_te}")


    # ── [V15.0] 开盘啦信号检测 ─────────────────────────────
    if KPL_OK:
        try:
            kpl = _get_kpl()
            
            # (1) L2大单扫货/出逃检测
            for pick in top10:
                ts_code = pick.get("ts_code", "")
                name = pick.get("name", ts_code)
                stock_id = ts_code.split(".")[0]
                if not stock_id or ts_code in positions:
                    continue
                    
                key_l2_buy = f"{ts_code}_kpl_l2_buy"
                key_l2_sell = f"{ts_code}_kpl_l2_sell"
                
                l2 = kpl.get_l2_big_orders(stock_id, top=20)
                if l2 and l2.get("List"):
                    orders = l2["List"]
                    # 统计近20笔大单的买卖方向
                    buy_count = sum(1 for o in orders if isinstance(o, list) and len(o) > 5 and o[5] == 1)
                    sell_count = sum(1 for o in orders if isinstance(o, list) and len(o) > 5 and o[5] == 2)
                    
                    if buy_count >= 12 and key_l2_buy not in fired:
                        _push(f"🔴 L2大单扫货 | {name}", 
                              f"近20笔大单中 {buy_count}笔买入 / {sell_count}笔卖出\n"
                              f"主力持续买入信号，关注跟随机会\n"
                              f"触发: {_now_str()}")
                        fired[key_l2_buy] = {"time": _now_str(), "type": "kpl_l2_buy"}
                        
                    elif sell_count >= 12 and key_l2_sell not in fired:
                        _push(f"🟡 L2大单出逃 | {name}",
                              f"近20笔大单中 {sell_count}笔卖出 / {buy_count}笔买入\n"
                              f"主力持续卖出，谨慎观望\n"
                              f"触发: {_now_str()}")
                        fired[key_l2_sell] = {"time": _now_str(), "type": "kpl_l2_sell"}
            
            # (2) 盘中雷达 — 候选股出现异动
            key_radar = "kpl_radar_alert"
            if key_radar not in fired:
                radar = kpl.get_radar()
                if radar and radar.get("list"):
                    candidate_codes = {p.get("ts_code", "").split(".")[0] for p in top10 if p.get("ts_code")}
                    radar_hits = []
                    for item in radar.get("list", []):
                        # 雷达item通常是list或dict
                        item_str = str(item)
                        for cc in candidate_codes:
                            if cc in item_str:
                                radar_hits.append(f"{cc}: {item_str[:80]}")
                    
                    if radar_hits:
                        _push(f"📡 盘中雷达 | {len(radar_hits)}只候选股异动",
                              "\n".join(radar_hits[:5]) + f"\n触发: {_now_str()}")
                        fired[key_radar] = {"time": _now_str(), "hits": len(radar_hits)}
                        
        except Exception as _ke:
            _log(f"⚠️ KPL信号检测异常: {_ke}")

    _save_fired(fired)
    total = entry_count + abandon_count
    if total == 0:
        _log(f"无触发（{len(ts_codes)}只均未到进场区间）")
    else:
        _log(f"共触发 {total} 条（进场{entry_count} / 放弃{abandon_count}）")


if __name__ == "__main__":
    run_watch()
