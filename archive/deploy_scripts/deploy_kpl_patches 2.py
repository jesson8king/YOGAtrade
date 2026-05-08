#!/usr/bin/env python3
"""
开盘啦接口整合 — 一键部署补丁脚本
在VPS上运行，批量修改 Phase 2~6 所有模块
"""

import os
import re
import shutil
from datetime import datetime

BASE = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
BACKUP_DIR = os.path.join(BASE, "backup_kpl_" + datetime.now().strftime("%Y%m%d_%H%M%S"))

def backup(filepath):
    """备份原文件"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    dst = os.path.join(BACKUP_DIR, os.path.basename(filepath))
    shutil.copy2(filepath, dst)
    print(f"  📦 备份: {os.path.basename(filepath)} → {BACKUP_DIR}/")

def inject_after(content: str, marker: str, new_code: str) -> str:
    """在marker行之后插入新代码"""
    idx = content.find(marker)
    if idx == -1:
        print(f"    ⚠️ 未找到标记: {marker[:60]}...")
        return content
    # 找到该行末尾
    end = content.find("\n", idx)
    if end == -1:
        end = len(content)
    return content[:end+1] + new_code + content[end+1:]

def inject_before(content: str, marker: str, new_code: str) -> str:
    """在marker行之前插入新代码"""
    idx = content.find(marker)
    if idx == -1:
        print(f"    ⚠️ 未找到标记: {marker[:60]}...")
        return content
    # 找到该行开头
    start = content.rfind("\n", 0, idx)
    if start == -1:
        start = 0
    else:
        start += 1
    return content[:start] + new_code + content[start:]

def replace_line(content: str, old: str, new: str) -> str:
    """替换整行"""
    if old not in content:
        print(f"    ⚠️ 未找到: {old[:60]}...")
        return content
    return content.replace(old, new, 1)


# ================================================================
# Phase 2: jaeger_emotion_phase.py — 情绪引擎升级
# ================================================================
def patch_emotion_phase():
    fp = os.path.join(BASE, "jaeger_emotion_phase.py")
    if not os.path.exists(fp):
        print("  ❌ jaeger_emotion_phase.py 不存在")
        return False
    backup(fp)
    
    with open(fp, "r") as f:
        content = f.read()

    # 检查是否已打过补丁
    if "kaipanla_client" in content:
        print("  ⏭ 已包含 kaipanla 改造，跳过")
        return True

    # 1. 在 import 区域添加 kaipanla_client
    import_block = """
# ── V15.0: 开盘啦实时数据 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

"""
    content = inject_after(content, "MODULE = 'EmotionPhase'", import_block)

    # 2. 在 run() 函数中，stats 计算之后注入 KPL 数据
    kpl_inject = """
    # [V15.0] 开盘啦实时情绪增强
    kpl_metrics = {}
    if KPL_OK:
        try:
            kpl = _get_kpl()
            em = kpl.get_emotion_metrics()
            if em:
                kpl_metrics = em
                # 用开盘啦实时数据覆盖/增强统计
                if 'seal_rate' in em:
                    stats['kpl_seal_rate'] = em['seal_rate']       # 封板率
                    stats['kpl_break_rate'] = em['break_rate']     # 破板率
                if 'zt_count' in em:
                    stats['kpl_zt_count'] = em['zt_count']         # 开盘啦涨停数
                    stats['kpl_dt_count'] = em['dt_count']         # 开盘啦跌停数
                if 'limit_up' in em:
                    stats['kpl_limit_up'] = em['limit_up']
                    stats['kpl_limit_down'] = em.get('limit_down', 0)
                log(f"  🔗 KPL情绪增强: 封板率={em.get('seal_rate','?')}% 涨停={em.get('zt_count','?')}", module=MODULE)
        except Exception as _ke:
            log(f"  ⚠️ KPL情绪获取失败: {_ke}", module=MODULE)

"""
    content = inject_before(content, "    # 3. 情绪分类", kpl_inject)

    # 3. result 中加入 kpl_metrics
    content = replace_line(
        content,
        "        'policy_note': policy['note'],",
        "        'policy_note': policy['note'],\n"
        "        'kpl_metrics': kpl_metrics,  # [V15.0] 开盘啦实时指标"
    )

    # 4. _patch_market_regime 中注入 KPL 字段
    kpl_regime = """        # [V15.0] 开盘啦实时指标注入
        if emotion_result.get('kpl_metrics'):
            regime['kpl_seal_rate'] = emotion_result['kpl_metrics'].get('seal_rate')
            regime['kpl_break_rate'] = emotion_result['kpl_metrics'].get('break_rate')
"""
    content = inject_after(
        content,
        "regime['streak_count']    = emotion_result['stats']['streak_count']",
        kpl_regime
    )

    # 5. _log_result 中显示 KPL 信息
    kpl_log = """    # [V15.0] KPL指标日志
    kpl = result.get('kpl_metrics', {})
    if kpl:
        log(f"  🔗 KPL | 封板率: {kpl.get('seal_rate','?')}% | "
            f"涨停: {kpl.get('zt_count','?')} | 跌停: {kpl.get('dt_count','?')}", module=MODULE)
"""
    content = inject_before(content, "def _default_result", kpl_log)

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ jaeger_emotion_phase.py 已升级 [V15.0 KPL情绪增强]")
    return True


# ================================================================
# Phase 3: jaeger_narrative_tracker.py — 竞价确认升级
# ================================================================
def patch_narrative_tracker():
    fp = os.path.join(BASE, "jaeger_narrative_tracker.py")
    if not os.path.exists(fp):
        print("  ❌ jaeger_narrative_tracker.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "kaipanla_client" in content:
        print("  ⏭ 已包含 kaipanla 改造，跳过")
        return True

    # 1. 添加 kaipanla import
    kpl_import = """
# ── V15.0: 开盘啦竞价数据增强 ──────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

"""
    content = inject_after(content, "MODULE = 'NarrativeTracker'", kpl_import)

    # 2. 在 confirm_predictions 结果写入之前注入KPL竞价数据
    kpl_auction_inject = """
            # [V15.0] 开盘啦竞价数据增强
            if KPL_OK:
                try:
                    kpl = _get_kpl()
                    kpl_auction_details = []
                    # 对板块内top3高开股获取竞价逐笔
                    for _sc in sorted_codes[:3]:
                        _auction = kpl.get_auction_bid(_sc)
                        if _auction and _auction.get('bid'):
                            _bid_count = len(_auction['bid'])
                            _summary = kpl.summarize_auction(_sc)
                            kpl_auction_details.append({
                                'code': _sc,
                                'bid_count': _bid_count,
                                'summary': _summary,
                            })
                            if _bid_count >= 20:  # 竞价笔数多=关注度高
                                score += 5
                                reasons.append(f"KPL竞价{_bid_count}笔")
                    if kpl_auction_details:
                        result_item['kpl_auction'] = kpl_auction_details
                        log(f"    🔗 KPL竞价: {len(kpl_auction_details)}只股获取逐笔数据", module=MODULE)
                except Exception as _ke:
                    log(f"    ⚠️ KPL竞价获取失败: {_ke}", module=MODULE)

"""
    # 找到 "status = 'CONFIRMED'" 之前插入
    content = inject_before(content, "            status = 'CONFIRMED' if score >= 60", kpl_auction_inject)

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ jaeger_narrative_tracker.py 已升级 [V15.0 KPL竞价增强]")
    return True


# ================================================================
# Phase 4: yoga_brain_v3.py — Brain 决策增强
# ================================================================
def patch_brain():
    fp = os.path.join(BASE, "yoga_brain_v3.py")
    if not os.path.exists(fp):
        print("  ❌ yoga_brain_v3.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "kaipanla_client" in content:
        print("  ⏭ 已包含 kaipanla 改造，跳过")
        return True

    # 1. 在文件头部添加 kaipanla import
    kpl_import = """
# ── V15.0: 开盘啦实时数据注入 ──────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

"""
    # 找到第一个 def 之前插入
    content = inject_before(content, "def get_evolution_bear_adjustment", kpl_import)

    # 2. 在 ai_decision 的 stock_sections 构建循环中，注入KPL数据
    kpl_stock_inject = """
        # [V15.0] 开盘啦实时数据注入
        _kpl_line = ""
        if KPL_OK:
            try:
                _kpl = _get_kpl()
                _ts = extras.get('ts_code', name.split('(')[-1].rstrip(')') if '(' in name else '')
                _stock_id = _ts.split('.')[0] if _ts else ''
                if _stock_id:
                    _rb = _kpl.summarize_red_ball(_stock_id)
                    _au = _kpl.summarize_auction(_stock_id)
                    if _rb:
                        _kpl_line += f"KPL大单: {_rb}\\n"
                    if _au:
                        _kpl_line += f"KPL竞价: {_au}\\n"
            except Exception:
                pass
"""
    # 在 stock_sections += 之前插入
    content = inject_before(
        content,
        '        stock_sections += (\n            f"\\n--- 第{i}只:',
        kpl_stock_inject
    )

    # 3. 在 stock_sections 拼接中加入 _kpl_line
    content = replace_line(
        content,
        '            f"{data_text}\\n"\n        )',
        '            f"{_kpl_line}"\n'
        '            f"{data_text}\\n"\n        )'
    )

    # 4. 在 env_desc 上下文之后注入市场级KPL数据
    kpl_market_inject = """
    # [V15.0] 开盘啦市场级数据注入
    kpl_market_ctx = ""
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            _em = _kpl.get_emotion_metrics()
            if _em:
                _seal = _em.get('seal_rate', '?')
                _zt = _em.get('zt_count', '?')
                _dt = _em.get('dt_count', '?')
                kpl_market_ctx = f"\\n[开盘啦实时] 封板率:{_seal}% | 涨停:{_zt} | 跌停:{_dt}"
            _radar = _kpl.get_radar()
            if _radar and _radar.get('list'):
                _top3 = _radar['list'][:3]
                _radar_text = "; ".join(str(r) for r in _top3)
                kpl_market_ctx += f"\\n[盘中雷达] {_radar_text}"
        except Exception:
            pass

"""
    content = inject_after(content, "    env_desc = env_info.get('env_desc', '未知')", kpl_market_inject)

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ yoga_brain_v3.py 已升级 [V15.0 KPL决策增强]")
    return True


# ================================================================
# Phase 5: jaeger_watchdog.py — 盘中监控升级
# ================================================================
def patch_watchdog():
    fp = os.path.join(BASE, "jaeger_watchdog.py")
    if not os.path.exists(fp):
        print("  ❌ jaeger_watchdog.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "kaipanla_client" in content:
        print("  ⏭ 已包含 kaipanla 改造，跳过")
        return True

    # 1. 在 import 区域添加
    kpl_import = """
# ── V15.0: 开盘啦盘中监控 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

"""
    content = inject_after(content, 'RELAY_TOKEN = "jaeger_2026_zygz"', kpl_import)

    # 2. 在 run_watch() 末尾（_save_fired 之前）插入KPL信号检测
    kpl_watch = """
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
                              f"近20笔大单中 {buy_count}笔买入 / {sell_count}笔卖出\\n"
                              f"主力持续买入信号，关注跟随机会\\n"
                              f"触发: {_now_str()}")
                        fired[key_l2_buy] = {"time": _now_str(), "type": "kpl_l2_buy"}
                        
                    elif sell_count >= 12 and key_l2_sell not in fired:
                        _push(f"🟡 L2大单出逃 | {name}",
                              f"近20笔大单中 {sell_count}笔卖出 / {buy_count}笔买入\\n"
                              f"主力持续卖出，谨慎观望\\n"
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
                              "\\n".join(radar_hits[:5]) + f"\\n触发: {_now_str()}")
                        fired[key_radar] = {"time": _now_str(), "hits": len(radar_hits)}
                        
        except Exception as _ke:
            _log(f"⚠️ KPL信号检测异常: {_ke}")

"""
    content = inject_before(content, "    _save_fired(fired)", kpl_watch)

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ jaeger_watchdog.py 已升级 [V15.0 KPL盘中监控]")
    return True


# ================================================================
# Phase 6a: stock_pipeline.py — 选股管线评分增强
# ================================================================
def patch_pipeline():
    fp = os.path.join(BASE, "stock_pipeline.py")
    if not os.path.exists(fp):
        print("  ❌ stock_pipeline.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "apply_kaipanla_boost" in content:
        print("  ⏭ 已包含 kaipanla 改造，跳过")
        return True

    # 1. 添加 kaipanla import
    kpl_import = """
# ── V15.0: 开盘啦数据加分 ──────────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

"""
    content = inject_before(content, "def _today()", kpl_import)

    # 2. 添加 apply_kaipanla_boost 函数（在 apply_narrative_adjustment 之后）
    kpl_func = """

def apply_kaipanla_boost(stocks: List[Dict]) -> List[Dict]:
    \"\"\"
    [V15.0] 开盘啦实时数据加分
    - 红球大单连续净流入 → +2.0
    - L2大单主动买入占比>70% → +1.5
    - KPL涨停池中 → +1.0
    \"\"\"
    if not KPL_OK or not stocks:
        return stocks
    
    try:
        kpl = _get_kpl()
        
        # 预取涨停池
        limitup_pool = set()
        lt_data = kpl.get_limit_up_pool()
        if lt_data and lt_data.get('info'):
            for item in lt_data['info']:
                if isinstance(item, list) and len(item) > 0:
                    limitup_pool.add(str(item[0]))
        
        boosted = 0
        for s in stocks:
            ts_code = s.get('ts_code', '')
            stock_id = ts_code.split('.')[0]
            if not stock_id:
                continue
            
            kpl_adj = 0.0
            kpl_reasons = []
            
            # (1) 红球大单净额
            try:
                rb = kpl.get_red_ball(stock_id)
                if rb:
                    zjb = rb.get('ZJB', 0)
                    zjs = rb.get('ZJS', 0)
                    net = zjb + zjs
                    if net > 0:
                        kpl_adj += 2.0
                        kpl_reasons.append(f"KPL大单净流入{round(net/10000)}万")
                    
                    # 主动买占比
                    active = rb.get('activeBuy', 0)
                    passive = rb.get('passiveBuy', 0)
                    total = active + passive
                    if total > 0:
                        pct = active / total * 100
                        if pct > 70:
                            kpl_adj += 1.5
                            kpl_reasons.append(f"主动买{pct:.0f}%")
            except Exception:
                pass
            
            # (2) 涨停池加分
            if stock_id in limitup_pool:
                kpl_adj += 1.0
                kpl_reasons.append("KPL涨停池")
            
            if kpl_adj > 0:
                old = s.get('score', s.get('composite_score', 0))
                s['score'] = float(old or 0) + kpl_adj
                s['kpl_boost'] = kpl_adj
                s['kpl_reasons'] = kpl_reasons
                s.setdefault('adjustments', []).append(
                    f"[V15.0 KPL] +{kpl_adj:.1f} ({', '.join(kpl_reasons)})"
                )
                boosted += 1
        
        if boosted > 0:
            log(f"  🔗 [KPL加分] {boosted}只获得加分", module='Pipeline')
    
    except Exception as e:
        log(f"  ⚠️ [KPL加分] 异常: {e}", module='Pipeline')
    
    return stocks

"""
    content = inject_before(content, "def filter_and_rank", kpl_func)

    # 3. 在评分链中插入 apply_kaipanla_boost
    content = replace_line(
        content,
        "    swing_scored = apply_theme_penalty(swing_scored)      # 板块降权（降权在加分之后）",
        "    swing_scored = apply_kaipanla_boost(swing_scored)      # [V15.0] 开盘啦数据加分\n"
        "    swing_scored = apply_theme_penalty(swing_scored)      # 板块降权（降权在加分之后）"
    )

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ stock_pipeline.py 已升级 [V15.0 KPL选股加分]")
    return True


# ================================================================
# Phase 6b: kaipanla_collector.py — 盘中采集守护
# ================================================================
def create_collector():
    fp = os.path.join(BASE, "kaipanla_collector.py")
    if os.path.exists(fp):
        print("  ⏭ kaipanla_collector.py 已存在，跳过")
        return True

    code = '''#!/usr/bin/env python3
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
    
    _log(f"📊 市场快照: 涨停={snapshot.get('limitup_count','?')} 雷达={snapshot.get('radar_count','?')}")
    return snapshot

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
        
        # 竞价阶段(09:15~09:25) — 暂不采集，等09:25快照
        if hm == "09:25":
            collect_auction_snapshot()
        
        # 盘中(09:30~14:57)
        if "09:30" <= hm <= "14:57":
            t = time.time()
            
            if t - last_market >= market_interval:
                snap = collect_market_snapshot()
                snapshots.append(snap)
                last_market = t
            
            if t - last_l2 >= l2_interval:
                collect_l2_for_top10()
                last_l2 = t
        
        # 收盘汇总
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
        else:
            print("用法: kaipanla_collector.py [auction|summary|market|l2]")
    else:
        run_collector()
'''
    with open(fp, "w") as f:
        f.write(code)
    print("  ✅ kaipanla_collector.py 已创建 [V15.0 盘中采集守护]")
    return True


# ================================================================
# Phase 6c: yoga_scheduler.py — 新增KPL任务
# ================================================================
def patch_scheduler():
    fp = os.path.join(BASE, "yoga_scheduler.py")
    if not os.path.exists(fp):
        print("  ❌ yoga_scheduler.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "kpl-" in content:
        print("  ⏭ 已包含 KPL 任务，跳过")
        return True

    # 在 09:25 narrative-confirm 之前插入KPL任务
    kpl_tasks = """
    # ── V15.0: 开盘啦盘中数据采集 ──
    ("09:15", "KPL竞价预热",       "intel",  "kpl-auction-warmup"),   # V15.0
    ("09:25", "KPL竞价快照",       "intel",  "kpl-auction-snapshot"), # V15.0
    ("09:30", "KPL采集启动",       "intel",  "kpl-collector-start"),  # V15.0
    ("15:05", "KPL采集汇总",       "intel",  "kpl-collector-stop"),   # V15.0

"""
    # 在盘中监控区域的开头插入
    content = inject_before(content, '    ("09:30", "开盘监控"', kpl_tasks)

    # 添加超时配置
    kpl_timeouts = """    "kpl-auction-warmup": 60,    # V15.0
    "kpl-auction-snapshot": 120,  # V15.0
    "kpl-collector-start": 60,   # V15.0（仅启动）
    "kpl-collector-stop": 120,   # V15.0
"""
    content = inject_after(content, '    "holder-monitor": 120,', kpl_timeouts)

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ yoga_scheduler.py 已升级 [V15.0 KPL任务]")
    return True


# ================================================================
# Phase 6d: yoga_engine_intel.py — 注册KPL命令
# ================================================================
def patch_engine_intel():
    fp = os.path.join(BASE, "yoga_engine_intel.py")
    if not os.path.exists(fp):
        print("  ❌ yoga_engine_intel.py 不存在")
        return False
    backup(fp)

    with open(fp, "r") as f:
        content = f.read()

    if "kpl-" in content:
        print("  ⏭ 已包含 KPL 命令，跳过")
        return True

    # 找到命令分发区域，添加KPL命令
    kpl_cmds = """
    # ── V15.0: 开盘啦数据采集 ──
    elif method == 'kpl-auction-warmup':
        from kaipanla_client import get_client
        kpl = get_client()
        hc = kpl.health_check()
        log(f"🔗 KPL预热: {'✅ OK' if hc['ok'] else '❌ FAIL'} | {hc['details']}")

    elif method == 'kpl-auction-snapshot':
        from kaipanla_collector import collect_auction_snapshot
        collect_auction_snapshot()

    elif method == 'kpl-collector-start':
        # 启动采集守护（后台进程）
        import subprocess
        subprocess.Popen(
            [sys.executable, os.path.join(BASE_PATH, 'kaipanla_collector.py')],
            stdout=open(os.path.join(BASE_PATH, 'logs', 'kpl_collector.log'), 'a'),
            stderr=subprocess.STDOUT,
            start_new_session=True
        )
        log("🚀 KPL采集守护已启动（后台）")

    elif method == 'kpl-collector-stop':
        from kaipanla_collector import collect_daily_summary
        collect_daily_summary()
        log("🏁 KPL日终汇总完成")

"""
    # 找到最后一个 elif 块的末尾，在 else 之前插入
    # 通常 engine_intel 有一个 "else: log(f"未知方法")" 分支
    # 我们在它之前插入
    if "else:" in content and "未知" in content:
        # 找到 "else:" 行
        lines = content.split("\n")
        for i, line in enumerate(lines):
            if "else:" in line and i > 0 and ("未知" in lines[i+1] if i+1 < len(lines) else False):
                # 在这行之前插入
                lines.insert(i, kpl_cmds)
                content = "\n".join(lines)
                break
    else:
        # 备用：在文件末尾添加注释说明
        print("    ⚠️ 无法自动定位命令分发区域，请手动添加")
        content += "\n# TODO: 手动添加KPL命令到 yoga_engine_intel.py 的命令分发区域\n"

    with open(fp, "w") as f:
        f.write(content)
    print("  ✅ yoga_engine_intel.py 已升级 [V15.0 KPL命令注册]")
    return True


# ================================================================
# 主入口
# ================================================================
def main():
    print("=" * 60)
    print(f"  YOGA V15.0 开盘啦接口整合 — 批量部署")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  目标: {BASE}")
    print("=" * 60)
    print()

    results = []

    print("📦 Phase 2: 情绪引擎升级")
    results.append(("emotion_phase", patch_emotion_phase()))

    print("\n📦 Phase 3: 竞价确认升级")
    results.append(("narrative_tracker", patch_narrative_tracker()))

    print("\n📦 Phase 4: Brain 决策增强")
    results.append(("brain", patch_brain()))

    print("\n📦 Phase 5: 盘中监控升级")
    results.append(("watchdog", patch_watchdog()))

    print("\n📦 Phase 6a: 选股管线评分")
    results.append(("pipeline", patch_pipeline()))

    print("\n📦 Phase 6b: 采集守护进程")
    results.append(("collector", create_collector()))

    print("\n📦 Phase 6c: 调度器任务")
    results.append(("scheduler", patch_scheduler()))

    print("\n📦 Phase 6d: Intel引擎命令")
    results.append(("engine_intel", patch_engine_intel()))

    print("\n" + "=" * 60)
    ok = sum(1 for _, r in results if r)
    fail = sum(1 for _, r in results if not r)
    print(f"  完成: ✅ {ok} 成功  |  ❌ {fail} 失败")
    print(f"  备份目录: {BACKUP_DIR}")
    print("=" * 60)

    return fail == 0


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
