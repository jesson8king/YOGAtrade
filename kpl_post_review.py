#!/usr/bin/env python3
"""
kpl_post_review.py — 盘后复盘引擎
YOGA V27 | 收盘后一次性采集KPL数据，编译复盘快照，倒喂下游模块

流程:
  15:05 → collect_all()     采集11个KPL数据源
       → compile_snapshot() 编译结构化快照
       → feed_downstream()  倒喂8个消费者
       → push_report()      推送复盘战报

数据源(11个确认可用):
  ① get_lianban_distribution   连板分布
  ② get_money_effect           赚钱效应
  ③ get_emotion_metrics        情绪指标
  ④ get_limitup_performance    涨停表现
  ⑤ get_comprehensive_strength 综合强度
  ⑥ get_zhangfu_detail         涨幅分布
  ⑦ get_market_volume          成交额
  ⑧ get_ths_hot_stocks         热股排行
  ⑨ get_sector_top_info        板块龙头详情
  ⑩ get_dragon_tiger_realtime  龙虎榜(待验证)
  ⑪ get_ths_hot_concepts       热概念(待验证)

消费者(8个):
  ① emotion_phase     情绪周期
  ② market_regime     市场体制 (→19个模块)
  ③ sector_filter     板块过滤 (→16个模块)
  ④ watchlist         观察池   (→32个模块)
  ⑤ market_pulse      次日板块持续性参照
  ⑥ 日报/晚报        市场全景
  ⑦ evolution         策略进化
  ⑧ intraday_tracker  双模式验证
"""
import os, sys, json, logging, time
from datetime import datetime, timedelta
from typing import Dict, Optional, List

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)
TRACK_DIR = os.path.join(BASE_PATH, "track")
os.makedirs(TRACK_DIR, exist_ok=True)

logger = logging.getLogger("post_review")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")

def _today():
    return datetime.now().strftime("%Y%m%d")

def _snapshot_path(date=None):
    return os.path.join(TRACK_DIR, f"kpl_post_review_{date or _today()}.json")


# ══════════════════════════════════════════════════
#  第1步: 采集11个KPL数据源
# ══════════════════════════════════════════════════

def collect_all() -> Dict:
    """一次性采集全部KPL盘后数据"""
    from kaipanla_client import get_client
    kpl = get_client()

    raw = {}
    sources = [
        ("lianban_dist",    lambda: kpl.get_lianban_distribution()),
        ("money_effect",    lambda: kpl.get_money_effect()),
        ("emotion_metrics", lambda: kpl.get_emotion_metrics()),
        ("limitup_perf",    lambda: kpl.get_limitup_performance()),
        ("strength",        lambda: kpl.get_comprehensive_strength()),
        ("zhangfu_detail",  lambda: kpl.get_zhangfu_detail()),
        ("market_volume",   lambda: kpl.get_market_volume()),
        ("hot_stocks",      lambda: kpl.get_ths_hot_stocks()),
        ("dragon_tiger",    lambda: kpl.get_dragon_tiger_realtime()),
        ("hot_concepts",    lambda: kpl.get_ths_hot_concepts()),
    ]

    for name, fn in sources:
        try:
            r = fn()
            if r and len(str(r)) > 10:
                raw[name] = r
                logger.info(f"  ✅ {name}")
            else:
                logger.info(f"  ⚠️ {name} 空数据(跳过)")
        except Exception as e:
            logger.warning(f"  ❌ {name} 异常: {e}")

    # 板块龙头详情(需要先知道今日有哪些热门板块)
    try:
        sector_list = kpl.get_sector_list()
        items = sector_list.get("list", sector_list.get("List", [])) if sector_list else []
        sector_dragons = {}
        for it in items[:30]:  # 取前30个板块
            if isinstance(it, list) and len(it) >= 2:
                pid = str(it[0])
                sname = str(it[1])
                try:
                    top = kpl.get_sector_top_info(pid)
                    if top and len(str(top)) > 10:
                        sector_dragons[sname] = {
                            "plate_id": pid,
                            "top_info": top,
                        }
                except:
                    pass
        if sector_dragons:
            raw["sector_dragons"] = sector_dragons
            logger.info(f"  ✅ sector_dragons ({len(sector_dragons)}个板块)")
    except Exception as e:
        logger.warning(f"  ❌ sector_dragons 异常: {e}")

    logger.info(f"📦 采集完成: {len(raw)}/{len(sources)+1}个数据源")
    return raw


# ══════════════════════════════════════════════════
#  第2步: 编译结构化快照
# ══════════════════════════════════════════════════

def compile_snapshot(raw: Dict) -> Dict:
    """将原始数据编译为结构化复盘快照"""
    snapshot = {
        "date": _today(),
        "compiled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sources_count": len(raw),
    }

    # ── 连板分布 ──
    lb = raw.get("lianban_dist", {})
    lb_items = lb.get("list", lb.get("List", lb.get("info", [])))
    if isinstance(lb_items, list):
        max_height = 0
        ladder = {}  # {板数: 只数}
        for it in lb_items:
            if isinstance(it, list) and len(it) >= 2:
                try:
                    board = int(it[0])  # 可能抛ValueError(kaipanla.com水印)
                    count = int(it[1]) if len(it) > 1 else 0
                    ladder[board] = count
                    if board > max_height:
                        max_height = board
                except (ValueError, TypeError):
                    continue  # 跳过水印行
        snapshot["lianban"] = {
            "max_height": max_height,
            "ladder": ladder,
        }

    # ── 赚钱效应 ──
    # 返回格式是dict: {ztjs: 涨停家数, strong: 强势数, df_num: 跌幅数, lbgd: 连板高度, Day: 日期}
    me = raw.get("money_effect", {})
    me_info = me.get("info", me.get("Info", me.get("list", me)))
    # info可能是[{dict}]或{dict}
    if isinstance(me_info, list) and me_info and isinstance(me_info[0], dict):
        me_info = me_info[0]
    if isinstance(me_info, dict) and "ztjs" in me_info:
        try:
            ztjs = int(me_info.get("ztjs", 0))
            strong = int(me_info.get("strong", 0))
            df_num = int(me_info.get("df_num", 0))
            lbgd = int(me_info.get("lbgd", 0))
            pct = round(strong / ztjs * 100, 1) if ztjs > 0 else 0
            snapshot["money_effect"] = {
                "zt_count": ztjs,
                "strong_count": strong,
                "loss_count": df_num,
                "profit_pct": pct,
                "lianban_height": lbgd,
                "day": me_info.get("Day", ""),
            }
        except Exception:
            snapshot["money_effect"] = {"raw": str(me_info)[:200]}
    elif isinstance(me_info, list) and me_info:
        snapshot["money_effect"] = {"raw": str(me_info)[:200]}

    # ── 情绪指标 ──
    em = raw.get("emotion_metrics", {})
    em_info = em.get("info", em.get("Info", em.get("list", [])))
    if em_info:
        snapshot["emotion"] = {
            "raw_metrics": em_info if isinstance(em_info, dict) else str(em_info)[:300],
        }

    # ── 涨停全景 ──
    # limitup_performance.info 是嵌套list: [[板块1的票...], [板块2的票...], ...]
    # 每只票: [代码, 名字, ?, ?, 时间戳, 所属概念, ...]
    lp = raw.get("limitup_perf", {})
    lp_items = lp.get("info", lp.get("Info", lp.get("list", [])))
    if isinstance(lp_items, list):
        # 展平嵌套list
        all_stocks = []
        for item in lp_items:
            if isinstance(item, list):
                if item and isinstance(item[0], list):
                    # 嵌套: item是一组股票
                    all_stocks.extend(item)
                elif len(item) >= 6 and isinstance(item[0], str):
                    # 单层: item本身就是一只股票
                    all_stocks.append(item)

        sector_zt = {}
        dragons = []
        for stock in all_stocks:
            if not isinstance(stock, list) or len(stock) < 6:
                continue
            code = str(stock[0])
            name = str(stock[1]) if stock[1] else code
            sector = str(stock[5]) if stock[5] else "其他"
            # 连板数
            boards = 1
            for idx in [15, 16, 10, 11]:
                if len(stock) > idx:
                    try:
                        b = int(stock[idx]) if stock[idx] else 0
                        if 1 <= b <= 30:
                            boards = max(boards, b)
                            break
                    except:
                        pass
            if sector not in sector_zt:
                sector_zt[sector] = []
            sector_zt[sector].append({"code": code, "name": name, "boards": boards})
            if boards >= 2:
                dragons.append({"code": code, "name": name, "sector": sector, "boards": boards})

        top_sectors = sorted(sector_zt.items(), key=lambda x: len(x[1]), reverse=True)
        snapshot["limitup"] = {
            "total_count": len(all_stocks),
            "top_sectors": [{
                "name": s, "count": len(stocks),
                "stocks": [f"{st['name']}({st['boards']}板)" if st['boards'] > 1 else st['name'] for st in stocks]
            } for s, stocks in top_sectors[:10]],
            "dragons": sorted(dragons, key=lambda x: x["boards"], reverse=True),
        }

    # ── 综合强度(板块) ──
    cs = raw.get("strength", {})
    cs_items = cs.get("list", cs.get("List", cs.get("info", [])))
    if isinstance(cs_items, list) and cs_items:
        top_strong = []
        top_weak = []
        for it in cs_items:
            if isinstance(it, list) and len(it) >= 3:
                sname = str(it[1]) if it[1] else ""
                if "kaipanla" in sname.lower():
                    continue  # 跳过水印行
                try:
                    score = float(it[2]) if it[2] else 0
                except (ValueError, TypeError):
                    continue
                entry = {"name": sname, "score": score}
                if score > 0:
                    top_strong.append(entry)
                else:
                    top_weak.append(entry)
        snapshot["sector_strength"] = {
            "strong": sorted(top_strong, key=lambda x: x["score"], reverse=True)[:10],
            "weak": sorted(top_weak, key=lambda x: x["score"])[:10],
        }

    # ── 涨幅分布 ──
    zf = raw.get("zhangfu_detail", {})
    zf_items = zf.get("list", zf.get("List", zf.get("info", [])))
    if zf_items:
        snapshot["pct_distribution"] = zf_items if isinstance(zf_items, (list, dict)) else str(zf_items)[:300]

    # ── 成交额 ──
    mv = raw.get("market_volume", {})
    mv_info = mv.get("info", mv.get("Info", mv.get("list", {})))
    if mv_info:
        snapshot["volume"] = mv_info if isinstance(mv_info, (dict, list)) else str(mv_info)[:200]

    # ── 热股 ──
    hs = raw.get("hot_stocks", {})
    hs_items = hs.get("list", hs.get("List", hs.get("info", [])))
    if isinstance(hs_items, list) and hs_items:
        hot_list = []
        for it in hs_items[:10]:
            if isinstance(it, list) and len(it) >= 3:
                hot_list.append({
                    "code": str(it[0]),
                    "name": str(it[1]) if it[1] else "",
                    "rank": len(hot_list) + 1,
                })
            elif isinstance(it, dict):
                hot_list.append(it)
        snapshot["hot_stocks"] = hot_list

    # ── 龙虎榜 ──
    dt = raw.get("dragon_tiger", {})
    if dt and len(str(dt)) > 10:
        snapshot["dragon_tiger"] = dt

    # ── 热概念 ──
    hc = raw.get("hot_concepts", {})
    if hc and len(str(hc)) > 10:
        snapshot["hot_concepts"] = hc

    # ── 板块龙头详情 ──
    sd = raw.get("sector_dragons", {})
    if sd:
        snapshot["sector_dragons"] = {k: v.get("top_info", {}) for k, v in sd.items()}

    logger.info(f"📋 快照编译完成: {len(snapshot)}个字段")
    return snapshot


# ══════════════════════════════════════════════════
#  第3步: 倒喂下游消费者
# ══════════════════════════════════════════════════

def feed_downstream(snapshot: Dict):
    """将复盘快照倒喂给8个下游模块"""
    date = snapshot.get("date", _today())
    fed = []

    # ── ① 更新 market_regime.json (19个模块依赖) ──
    try:
        regime_path = os.path.join(TRACK_DIR, "market_regime.json")
        regime = {}
        if os.path.exists(regime_path):
            with open(regime_path, 'r', encoding='utf-8') as f:
                regime = json.load(f)

        # 用收盘确认数据补充regime
        lb = snapshot.get("lianban", {})
        me = snapshot.get("money_effect", {})
        vol = snapshot.get("volume", {})

        regime["post_review"] = {
            "date": date,
            "lianban_height": lb.get("max_height", 0),
            "lianban_ladder": lb.get("ladder", {}),
            "money_effect_pct": me.get("profit_pct", 0),
            "pct_distribution": snapshot.get("pct_distribution", {}),
            "total_volume": vol,
            "limitup_count": snapshot.get("limitup", {}).get("total_count", 0),
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }

        # 如果连板高度≥4且赚钱效应>60%→标记为高潮/回暖
        max_h = lb.get("max_height", 0)
        me_pct = me.get("profit_pct", 0)
        if max_h >= 4 and me_pct >= 60:
            regime["post_review"]["confirmed_phase"] = "高潮/回暖"
        elif max_h >= 3 and me_pct >= 50:
            regime["post_review"]["confirmed_phase"] = "平稳"
        elif me_pct < 30:
            regime["post_review"]["confirmed_phase"] = "退潮/冰点"
        else:
            regime["post_review"]["confirmed_phase"] = "震荡"

        with open(regime_path, 'w', encoding='utf-8') as f:
            json.dump(regime, f, ensure_ascii=False, indent=2)
        fed.append("market_regime")
        logger.info(f"  ✅ market_regime → 确认态: {regime['post_review']['confirmed_phase']}")
    except Exception as e:
        logger.warning(f"  ❌ market_regime: {e}")

    # ── ② 更新 sector_filter.json (16个模块依赖) ──
    try:
        sf_path = os.path.join(TRACK_DIR, "sector_filter.json")
        sf = {}
        if os.path.exists(sf_path):
            with open(sf_path, 'r', encoding='utf-8') as f:
                sf = json.load(f)

        ss = snapshot.get("sector_strength", {})
        strong_sectors = [s["name"] for s in ss.get("strong", [])[:5]]
        weak_sectors = [s["name"] for s in ss.get("weak", [])[:5]]

        # 涨停最多的板块也加入领涨
        top_zt_sectors = [s["name"] for s in snapshot.get("limitup", {}).get("top_sectors", [])[:5]]
        strong_sectors = list(dict.fromkeys(strong_sectors + top_zt_sectors))[:8]

        sf["post_review"] = {
            "date": date,
            "leading_sectors": strong_sectors,
            "avoid_sectors": weak_sectors,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }

        with open(sf_path, 'w', encoding='utf-8') as f:
            json.dump(sf, f, ensure_ascii=False, indent=2)
        fed.append("sector_filter")
        logger.info(f"  ✅ sector_filter → 领涨{len(strong_sectors)}个 避免{len(weak_sectors)}个")
    except Exception as e:
        logger.warning(f"  ❌ sector_filter: {e}")

    # ── ③ 更新 emotion_phase_{date}.json ──
    try:
        ep_path = os.path.join(TRACK_DIR, f"emotion_phase_{date}.json")
        ep = {}
        if os.path.exists(ep_path):
            with open(ep_path, 'r', encoding='utf-8') as f:
                ep = json.load(f)

        ep["post_review_supplement"] = {
            "lianban": snapshot.get("lianban", {}),
            "money_effect": snapshot.get("money_effect", {}),
            "emotion_metrics": snapshot.get("emotion", {}),
            "pct_distribution": snapshot.get("pct_distribution", {}),
        }

        with open(ep_path, 'w', encoding='utf-8') as f:
            json.dump(ep, f, ensure_ascii=False, indent=2)
        fed.append("emotion_phase")
        logger.info(f"  ✅ emotion_phase → 补充连板+赚钱+涨幅分布")
    except Exception as e:
        logger.warning(f"  ❌ emotion_phase: {e}")

    # ── ④ 保存昨日龙头快照(供次日market_pulse读取) ──
    try:
        dragons = snapshot.get("limitup", {}).get("dragons", [])
        top_sectors = snapshot.get("limitup", {}).get("top_sectors", [])
        dragon_ref = {
            "date": date,
            "dragons": dragons,
            "top_zt_sectors": top_sectors,
            "sector_dragons": snapshot.get("sector_dragons", {}),
        }
        ref_path = os.path.join(TRACK_DIR, f"yesterday_dragons_{date}.json")
        with open(ref_path, 'w', encoding='utf-8') as f:
            json.dump(dragon_ref, f, ensure_ascii=False, indent=2)
        fed.append("yesterday_dragons")
        logger.info(f"  ✅ yesterday_dragons → {len(dragons)}个连板龙头")
    except Exception as e:
        logger.warning(f"  ❌ yesterday_dragons: {e}")

    # ── ⑤ 热股变化跟踪(观察池参考) ──
    try:
        hs = snapshot.get("hot_stocks", [])
        if hs:
            hot_ref = {
                "date": date,
                "close_hot_stocks": hs,
                "hot_concepts": snapshot.get("hot_concepts", {}),
            }
            hot_path = os.path.join(TRACK_DIR, f"hot_stocks_close_{date}.json")
            with open(hot_path, 'w', encoding='utf-8') as f:
                json.dump(hot_ref, f, ensure_ascii=False, indent=2)
            fed.append("hot_stocks_ref")
            logger.info(f"  ✅ hot_stocks_ref → {len(hs)}只热股")
    except Exception as e:
        logger.warning(f"  ❌ hot_stocks_ref: {e}")

    # ── ⑥ 触发 intraday_tracker 验证 ──
    try:
        from kpl_intraday_tracker import verify_at_close
        result = verify_at_close(date)
        if result:
            fed.append("intraday_tracker")
            logger.info(f"  ✅ intraday_tracker → 命中率{result.get('hit_rate', 0):.1f}%")
    except Exception as e:
        logger.warning(f"  ❌ intraday_tracker: {e}")

    logger.info(f"🔗 倒喂完成: {len(fed)}/{8}个消费者 → {', '.join(fed)}")
    return fed


# ══════════════════════════════════════════════════
#  第4步: 复盘战报推送
# ══════════════════════════════════════════════════

def push_report(snapshot: Dict):
    """生成并推送复盘战报"""
    lines = [f"📊【盘后复盘】{snapshot.get('date', _today())}"]

    # 涨停全景
    lp = snapshot.get("limitup", {})
    if lp:
        lines.append(f"涨停: {lp.get('total_count', 0)}只")
        for s in lp.get("top_sectors", [])[:5]:
            names = ", ".join(s["stocks"][:3])
            lines.append(f"  {s['name']}({s['count']}只): {names}")

    # 连板梯队
    lb = snapshot.get("lianban", {})
    if lb:
        ladder_str = " ".join(f"{k}板{v}只" for k, v in sorted(lb.get("ladder", {}).items(), key=lambda x: -int(x[0])))
        lines.append(f"连板: 最高{lb.get('max_height', 0)}板 | {ladder_str}")

    # 赚钱效应
    me = snapshot.get("money_effect", {})
    if me:
        pct = me.get("profit_pct", 0)
        emoji = "🟢" if pct >= 60 else "🟡" if pct >= 40 else "🔴"
        lines.append(f"赚钱效应: {emoji}{pct:.0f}%")

    # 板块强弱
    ss = snapshot.get("sector_strength", {})
    if ss:
        strong = [s["name"] for s in ss.get("strong", [])[:3]]
        weak = [s["name"] for s in ss.get("weak", [])[:3]]
        if strong:
            lines.append(f"强势: {', '.join(strong)}")
        if weak:
            lines.append(f"弱势: {', '.join(weak)}")

    # 热股
    hs = snapshot.get("hot_stocks", [])
    if hs:
        names = [h.get("name", "?") for h in hs[:5]]
        lines.append(f"热股: {', '.join(names)}")

    # 龙头
    dragons = lp.get("dragons", [])
    if dragons:
        dragon_str = ", ".join(f"{d['name']}{d['boards']}板" for d in dragons[:5])
        lines.append(f"龙头: {dragon_str}")

    report = "\n".join(lines)
    try:
        import jaeger_core
        jaeger_core.push_wechat("📊 盘后复盘", report, module='PostReview')
    except Exception as e:
        logger.warning(f"推送失败: {e}")
    print(report)
    return report


# ══════════════════════════════════════════════════
#  主入口
# ══════════════════════════════════════════════════

def run_post_review(date=None):
    """完整执行盘后复盘流程"""
    logger.info("=" * 50)
    logger.info("🌙 盘后复盘引擎启动")
    logger.info("=" * 50)

    # 1. 采集
    logger.info("\n[1/4] 采集KPL数据源...")
    raw = collect_all()
    if not raw:
        logger.error("❌ 无数据可采集，终止")
        return

    # 2. 编译
    logger.info("\n[2/4] 编译复盘快照...")
    snapshot = compile_snapshot(raw)

    # 3. 保存快照
    path = _snapshot_path(date)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)
    logger.info(f"💾 快照已保存: {path}")

    # 4. 倒喂
    logger.info("\n[3/4] 倒喂下游消费者...")
    fed = feed_downstream(snapshot)

    # 5. 推送
    logger.info("\n[4/4] 推送复盘战报...")
    push_report(snapshot)

    logger.info("\n✅ 盘后复盘完成")
    return snapshot


if __name__ == "__main__":
    run_post_review()
