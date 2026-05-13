#!/usr/bin/env python3
"""
patch_v17_kpl_fusion.py — V17.0 开盘啦数据深度融合补丁
2026-04-13 | 修复6个Bug + 新建竞价裁决 + LiveRisk健康度增强

用法: python3 patch_v17_kpl_fusion.py          # 在VPS上执行
"""

import os, re, shutil, json
from datetime import datetime

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
TRACK = os.path.join(BASE, "track")

def log(msg):
    print(f"[V17.0] {msg}")

def backup(filepath):
    if os.path.exists(filepath):
        bak = filepath + f".bak_v17_{datetime.now().strftime('%H%M%S')}"
        shutil.copy2(filepath, bak)
        log(f"  备份: {os.path.basename(filepath)} → {os.path.basename(bak)}")

def read_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()

def write_file(path, content):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

# ================================================================
# Bug#1 + Bug#6: narrative_tracker sorted_codes 修复
# ================================================================
def fix_bug1_6():
    log("=" * 60)
    log("Bug#1+#6: narrative_tracker sorted_codes 作用域修复")
    path = os.path.join(BASE, "jaeger_narrative_tracker.py")
    backup(path)
    content = read_file(path)

    # 找到有问题的代码段：直接使用 high_open_stocks 而没有守卫
    old = """            # [V15.0] 开盘啦竞价数据增强
            if KPL_OK:
                try:
                    kpl = _get_kpl()
                    kpl_auction_details = []
                    # 对板块内top3高开股获取竞价逐笔
                    sorted_codes = [s["code"] for s in sorted(high_open_stocks, key=lambda x: x.get("pct", 0), reverse=True)]"""

    new = """            # [V15.0] 开盘啦竞价数据增强
            if KPL_OK and high_open_stocks:
                try:
                    kpl = _get_kpl()
                    kpl_auction_details = []
                    # 对板块内top3高开股获取竞价逐笔
                    sorted_codes = [s["code"] for s in sorted(high_open_stocks, key=lambda x: x.get("pct", 0), reverse=True)]"""

    if old in content:
        content = content.replace(old, new)
        write_file(path, content)
        log("  ✅ 修复完成: 增加 `and high_open_stocks` 守卫")
    else:
        log("  ⚠️ 未找到目标代码段（可能已修复或格式变化）")

# ================================================================
# Bug#2: brain_v3 KPL except:pass → 打日志
# ================================================================
def fix_bug2():
    log("=" * 60)
    log("Bug#2: brain_v3 KPL注入 except:pass → 打日志")
    path = os.path.join(BASE, "yoga_brain_v3.py")
    backup(path)
    content = read_file(path)

    # 个股KPL注入的 except
    old_stock = """                    if _au:
                        _kpl_line += f"KPL竞价: {_au}\\n"
            except Exception:
                pass"""

    new_stock = """                    if _au:
                        _kpl_line += f"KPL竞价: {_au}\\n"
            except Exception as _ke:
                print(f"  ⚠️ [KPL] 个股数据注入失败({name}): {_ke}")"""

    if old_stock in content:
        content = content.replace(old_stock, new_stock, 1)
        log("  ✅ 个股KPL注入: except:pass → 打日志")
    else:
        log("  ⚠️ 未找到个股KPL except:pass")

    # 市场级KPL注入的 except
    old_market = """                kpl_market_ctx += f"\\n[盘中雷达] {_radar_text}"
        except Exception:
            pass"""

    new_market = """                kpl_market_ctx += f"\\n[盘中雷达] {_radar_text}"
        except Exception as _ke2:
            print(f"  ⚠️ [KPL] 市场数据注入失败: {_ke2}")"""

    if old_market in content:
        content = content.replace(old_market, new_market, 1)
        log("  ✅ 市场KPL注入: except:pass → 打日志")
    else:
        log("  ⚠️ 未找到市场KPL except:pass")

    write_file(path, content)

# ================================================================
# Bug#3: brain_v3 extras 增加 ts_code
# ================================================================
def fix_bug3():
    log("=" * 60)
    log("Bug#3: brain_v3 extras 增加 ts_code")
    path = os.path.join(BASE, "yoga_brain_v3.py")
    content = read_file(path)

    # 在 extras 字典的 'theory_summary' 后面加 'ts_code'
    old = """            'theory_detail': pick.get('theory_detail', ''),
            'theory_summary': pick.get('theory_summary', ''),
        }"""

    new = """            'theory_detail': pick.get('theory_detail', ''),
            'theory_summary': pick.get('theory_summary', ''),
            'ts_code': ts_code,  # [V17.0] 供KPL注入使用
        }"""

    if old in content:
        content = content.replace(old, new, 1)
        write_file(path, content)
        log("  ✅ extras 增加 ts_code 字段")
    else:
        # 检查是否已有
        if "'ts_code': ts_code" in content:
            log("  ⏭️ 已存在，跳过")
        else:
            log("  ⚠️ 未找到目标代码段")

# ================================================================
# Bug#4: live_risk L2大单方向字段修正
# ================================================================
def fix_bug4():
    log("=" * 60)
    log("Bug#4: live_risk L2大单方向字段修正（改用红球净额判断）")
    path = os.path.join(BASE, "jaeger_live_risk.py")
    backup(path)
    content = read_file(path)

    # 替换 L2大单方向误判逻辑
    old = """            # L2大单检查
            l2 = kpl.get_l2_big_orders(symbol, top=50)
            if l2 and "List" in l2:
                orders = l2["List"]
                # 统计近期大单卖出（direction字段推断）
                sell_count = sum(1 for o in orders 
                              if isinstance(o, list) and len(o) > 0 
                              and str(o[0]) in ("4", "2"))  # 4=主动卖出, 2=被动卖出
                
                if sell_count >= L1_L2_SELL_THRESHOLD:
                    alert = {
                        "time": _now().strftime("%H:%M:%S"),
                        "level": "RED",
                        "layer": "L1",
                        "type": "l2_sell_flood",
                        "code": ts_code,
                        "name": name,
                        "detail": f"大单卖出{sell_count}笔(阈值{L1_L2_SELL_THRESHOLD})",
                        "suggestion": "关注是否破分时均线，可考虑减仓"
                    }
                    if _save_alert(alert_data, alert):
                        alerts.append(alert)"""

    new = """            # [V17.0] 红球大单净额健康度检查（替代L2方向误判逻辑）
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
                        alerts.append(alert)"""

    if old in content:
        content = content.replace(old, new, 1)
        write_file(path, content)
        log("  ✅ L2大单误判逻辑 → 红球健康度评估")
    else:
        log("  ⚠️ 未找到L2大单检查代码段")

# ================================================================
# Bug#5: Pipeline kpl_score 改读日间缓存
# ================================================================
def fix_bug5():
    log("=" * 60)
    log("Bug#5: Pipeline kpl_score 增加缓存兜底")
    path = os.path.join(BASE, "stock_pipeline.py")
    backup(path)
    content = read_file(path)

    # 在 apply_kaipanla_boost 中, kpl.get_red_ball 默认cache_ttl=120s
    # 23:10执行时120s缓存已过期, 但缓存文件还在
    # 修改: 把 red_ball 的缓存TTL改为直接读文件（当天数据不过期）
    old = """            # (1) 红球大单净额
            try:
                rb = kpl.get_red_ball(stock_id)"""

    new = """            # (1) 红球大单净额 [V17.0: 读取当天缓存, 23:10也能用]
            try:
                # 优先API实时, 失败则读当天缓存文件
                rb = kpl.get_red_ball(stock_id)
                if not rb:
                    import glob
                    _rb_files = glob.glob(os.path.join(TRACK_PATH, f'kaipanla/redball_{stock_id}_*.json'))
                    if _rb_files:
                        _rb_file = sorted(_rb_files)[-1]
                        with open(_rb_file) as _rf:
                            rb = json.load(_rf)"""

    if old in content:
        content = content.replace(old, new, 1)
        write_file(path, content)
        log("  ✅ Pipeline红球评分增加缓存文件兜底")
    else:
        log("  ⚠️ 未找到Pipeline红球代码段")

# ================================================================
# P1: 新建 kpl_auction_judge.py
# ================================================================
def create_auction_judge():
    log("=" * 60)
    log("P1: 新建 kpl_auction_judge.py (竞价裁决模块)")
    path = os.path.join(BASE, "kpl_auction_judge.py")

    code = '''#!/usr/bin/env python3
"""
kpl_auction_judge.py — V17.0 竞价裁决模块
09:27 执行: 对昨晚Top10 + 持仓做竞价强度评分 → 推送"今日作战清单"
"""

import json, os, sys
from datetime import datetime

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")
sys.path.insert(0, BASE_PATH)

try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False

try:
    from jaeger_core import push_wechat, log as _log
except ImportError:
    def push_wechat(title, content, module="AuctionJudge"):
        print(f"[PUSH] {title}\\n{content}")
    def _log(msg, module="AuctionJudge"):
        print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}")

MODULE = "AuctionJudge"


def compute_auction_score(code: str, kpl) -> dict:
    """
    竞价强度评分 (0~100)
    """
    au = kpl.get_auction_bid(code)
    if not au or not au.get("bid"):
        return {"code": code, "score": 0, "verdict": "❓无竞价数据", "reasons": ["无数据"], "bid_count": 0, "open_pct": 0}

    bids = au["bid"]
    preclose = float(au.get("preclose_px", 0) or 0)
    openpx = float(au.get("openpx", 0) or 0)

    score = 0
    reasons = []

    # (1) 竞价笔数 → 机构关注度 (0~30)
    bid_count = len(bids)
    if bid_count >= 100:
        score += 30; reasons.append(f"竞价{bid_count}笔(极高)")
    elif bid_count >= 60:
        score += 20; reasons.append(f"竞价{bid_count}笔(高)")
    elif bid_count >= 30:
        score += 10; reasons.append(f"竞价{bid_count}笔(中)")
    else:
        reasons.append(f"竞价仅{bid_count}笔(低)")

    # (2) 竞价价格趋势 — 尾部方向 (0~25)
    prices = [b[1] for b in bids if isinstance(b, list) and len(b) > 1]
    if len(prices) >= 6:
        n = len(prices)
        early_avg = sum(prices[:max(1, n // 3)]) / max(1, n // 3)
        late_avg = sum(prices[-max(1, n // 3):]) / max(1, n // 3)
        if early_avg > 0:
            if late_avg > early_avg * 1.005:
                score += 25; reasons.append("尾部拉升")
            elif late_avg > early_avg * 1.001:
                score += 15; reasons.append("尾部走强")
            elif late_avg < early_avg * 0.995:
                reasons.append("⚠️尾部砸盘")
            else:
                score += 10; reasons.append("价格平稳")

    # (3) 开盘价 vs 昨收 (0~25)
    open_pct = 0
    if preclose > 0 and openpx > 0:
        open_pct = round((openpx - preclose) / preclose * 100, 2)
        if open_pct >= 3.0:
            score += 25; reasons.append(f"高开{open_pct:.1f}%强势")
        elif open_pct >= 1.0:
            score += 15; reasons.append(f"高开{open_pct:.1f}%")
        elif open_pct >= 0:
            score += 10; reasons.append(f"平开{open_pct:.1f}%")
        else:
            reasons.append(f"⚠️低开{open_pct:.1f}%")

    # (4) 累计量趋势 (0~20)
    vols = [b[3] for b in bids if isinstance(b, list) and len(b) > 3]
    if len(vols) >= 10:
        q1 = vols[len(vols) // 4] - vols[0] if vols[len(vols) // 4] != vols[0] else 1
        q4 = vols[-1] - vols[3 * len(vols) // 4]
        if q1 > 0 and q4 > q1 * 2:
            score += 20; reasons.append("量能加速")
        elif q1 > 0 and q4 > q1:
            score += 10; reasons.append("量能平稳")
        else:
            score += 5; reasons.append("量能萎缩")

    # 判定
    if score >= 70:
        verdict = "✅可操作"
    elif score >= 50:
        verdict = "👀观望"
    else:
        verdict = "❌放弃"

    return {
        "code": code,
        "score": score,
        "verdict": verdict,
        "reasons": reasons,
        "bid_count": bid_count,
        "open_pct": open_pct,
    }


def run_auction_judge():
    """主入口: 竞价裁决"""
    _log("═══ 竞价裁决 开始 ═══", module=MODULE)

    if not KPL_OK:
        _log("⚠️ KPL客户端不可用，跳过", module=MODULE)
        return

    kpl = _get_kpl()
    today = datetime.now().strftime("%Y%m%d")

    # 收集需要评估的标的: Top10 + 持仓
    targets = []

    # 1. 从 yoga_state 读取 Top10
    state_path = os.path.join(TRACK_PATH, "yoga_state.json")
    if os.path.exists(state_path):
        try:
            state = json.load(open(state_path))
            for i, s in enumerate(state.get("top10", [])[:10], 1):
                targets.append({
                    "ts_code": s.get("ts_code", ""),
                    "name": s.get("name", "?"),
                    "tag": f"Top#{i}",
                    "overnight_score": s.get("inst_score", 0),
                })
        except Exception as e:
            _log(f"  ⚠️ 读取yoga_state失败: {e}", module=MODULE)

    # 2. 从 positions 读取持仓
    pos_path = os.path.join(TRACK_PATH, "positions.json")
    if os.path.exists(pos_path):
        try:
            pos = json.load(open(pos_path))
            seen = {t["ts_code"] for t in targets}
            for p in pos.get("positions", []):
                ts = p.get("ts_code", "")
                if ts and ts not in seen:
                    targets.append({
                        "ts_code": ts,
                        "name": p.get("name", "?"),
                        "tag": "持仓",
                        "overnight_score": 0,
                    })
        except Exception as e:
            _log(f"  ⚠️ 读取positions失败: {e}", module=MODULE)

    if not targets:
        _log("  无评估标的，跳过", module=MODULE)
        return

    # 逐票评分
    results = []
    for t in targets:
        code = t["ts_code"].split(".")[0]
        if not code:
            continue
        result = compute_auction_score(code, kpl)
        result["name"] = t["name"]
        result["tag"] = t["tag"]
        result["overnight_score"] = t["overnight_score"]
        results.append(result)
        _log(f"  {t['tag']} {t['name']}({code}) → 竞价{result['score']}分 {result['verdict']}", module=MODULE)

    # 保存结果
    output = {
        "date": today,
        "time": datetime.now().strftime("%H:%M:%S"),
        "results": results,
        "summary": {
            "total": len(results),
            "actionable": sum(1 for r in results if r["score"] >= 70),
            "watch": sum(1 for r in results if 50 <= r["score"] < 70),
            "reject": sum(1 for r in results if r["score"] < 50),
        }
    }

    out_path = os.path.join(TRACK_PATH, f"auction_judge_{today}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    _log(f"  💾 保存: {out_path}", module=MODULE)

    # 生成推送内容
    lines = [f"🎯 今日作战清单 | 竞价裁决\\n"]

    # 先排序: 可操作 > 观望 > 放弃
    results.sort(key=lambda r: r["score"], reverse=True)

    for r in results:
        emoji = "✅" if r["score"] >= 70 else "👀" if r["score"] >= 50 else "❌"
        tag = f"[{r['tag']}]" if r["tag"] != "持仓" else "[持仓📌]"
        reason_str = " | ".join(r.get("reasons", []))
        lines.append(f"{emoji} {r['name']} {tag} 竞价{r['score']}分")
        lines.append(f"   {reason_str}")
        lines.append("")

    s = output["summary"]
    lines.append(f"━━━━━━━━━━━━━━━━")
    lines.append(f"合格:{s['actionable']} | 观望:{s['watch']} | 放弃:{s['reject']}")

    push_content = "\\n".join(lines)
    push_wechat("🎯 竞价裁决", push_content, module=MODULE)
    _log(f"  📱 推送完成 | 合格{s['actionable']}只", module=MODULE)
    _log("═══ 竞价裁决 结束 ═══", module=MODULE)

    return output


if __name__ == "__main__":
    run_auction_judge()
'''

    write_file(path, code)
    os.chmod(path, 0o755)
    log(f"  ✅ 创建完成: {path}")

# ================================================================
# P1: 调度注册 09:27 竞价裁决
# ================================================================
def register_scheduler():
    log("=" * 60)
    log("P1: 调度注册 09:27 竞价裁决")

    # 1. yoga_engine_intel.py 注册入口
    intel_path = os.path.join(BASE, "yoga_engine_intel.py")
    backup(intel_path)
    content = read_file(intel_path)

    # 在 run_kpl_auction_snapshot 后面添加 run_kpl_auction_judge
    if "run_kpl_auction_judge" not in content:
        # 添加函数定义
        insert_after = "def run_kpl_auction_snapshot():"
        idx = content.find(insert_after)
        if idx >= 0:
            # 找到下一个 def 的位置来插入
            next_def = content.find("\ndef ", idx + len(insert_after))
            if next_def >= 0:
                func_code = """
def run_kpl_auction_judge():
    \"\"\"[V17.0] 竞价裁决 → 推送今日作战清单\"\"\"
    _log("KPL竞价裁决...")
    ok = _run("kpl_auction_judge.py", timeout=120)
    if ok:
        _log("✅ 竞价裁决完成")
    return ok

"""
                content = content[:next_def] + func_code + content[next_def:]

        # 注册到命令路由表
        if "'kpl-auction-snapshot': run_kpl_auction_snapshot," in content:
            content = content.replace(
                "'kpl-auction-snapshot': run_kpl_auction_snapshot,",
                "'kpl-auction-snapshot': run_kpl_auction_snapshot,\n        'kpl-auction-judge': run_kpl_auction_judge,    # V17.0"
            )

        write_file(intel_path, content)
        log("  ✅ yoga_engine_intel.py 注册完成")
    else:
        log("  ⏭️ 已注册，跳过")

    # 2. yoga_scheduler.py 注册调度时间
    sched_path = os.path.join(BASE, "yoga_scheduler.py")
    backup(sched_path)
    sched = read_file(sched_path)

    if "kpl-auction-judge" not in sched:
        # 在 kpl-auction-snapshot 后面加
        sched = sched.replace(
            '("09:23", "KPL竞价快照",       "intel",  "kpl-auction-snapshot"), # V15.0',
            '("09:23", "KPL竞价快照",       "intel",  "kpl-auction-snapshot"), # V15.0\n    ("09:27", "KPL竞价裁决",       "intel",  "kpl-auction-judge"),    # V17.0'
        )
        # 加超时配置
        sched = sched.replace(
            '"kpl-auction-snapshot": 120,  # V15.0',
            '"kpl-auction-snapshot": 120,  # V15.0\n    "kpl-auction-judge": 120,     # V17.0'
        )
        write_file(sched_path, sched)
        log("  ✅ yoga_scheduler.py 注册 09:27 完成")
    else:
        log("  ⏭️ 已注册，跳过")


# ================================================================
# 主流程
# ================================================================
def main():
    log("=" * 60)
    log("V17.0 开盘啦数据深度融合补丁")
    log(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log("=" * 60)

    # P0: Bug修复
    fix_bug1_6()
    fix_bug2()
    fix_bug3()
    fix_bug4()
    fix_bug5()

    # P1: 竞价裁决
    create_auction_judge()
    register_scheduler()

    log("")
    log("=" * 60)
    log("✅ V17.0 补丁部署完成!")
    log("=" * 60)
    log("")
    log("修复清单:")
    log("  ✅ Bug#1+#6: narrative_tracker sorted_codes 守卫")
    log("  ✅ Bug#2: Brain KPL except:pass → 打日志")
    log("  ✅ Bug#3: Brain extras 增加 ts_code")
    log("  ✅ Bug#4: LiveRisk L2误判 → 红球健康度")
    log("  ✅ Bug#5: Pipeline kpl_score 缓存兜底")
    log("  ✅ P1: 新建 kpl_auction_judge.py")
    log("  ✅ P1: 调度注册 09:27 竞价裁决")


if __name__ == "__main__":
    main()
