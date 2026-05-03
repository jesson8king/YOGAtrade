#!/usr/bin/env python3
"""
kpl_auction_judge.py — V17.4 竞价裁决模块（P2升级）

V17.0 基础: 09:27 对昨晚Top10 + 持仓做竞价强度评分 → 推送"今日作战清单"
V17.4 新增:
  - 接入 AdversarialDetector.detect_from_kpl() 精确数值模式
  - 注入昨夜 Brain 决策 (scenario_bull/bear/confidence) 形成竞价-AI双向验证
  - 五合一竞价评分 = 竞价强度(已有) + AI置信度映射 + 对抗惩罚 + 场景概率加权
  - 推送新增"AI预判 vs 竞价现实"对比栏
"""

import json, os, sys, glob
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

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
        print(f"[PUSH] {title}\n{content}")
    def _log(msg, module="AuctionJudge"):
        print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}")

try:
    from yoga_adversarial import AdversarialDetector
    ADVERSARIAL_OK = True
except ImportError:
    ADVERSARIAL_OK = False

MODULE = "AuctionJudge"


# ──────────────────────────────────────────────────
# 一、加载前夜 Brain 决策（新增 V17.4）
# ──────────────────────────────────────────────────

def load_last_brain_decision() -> dict:
    """
    加载最近一次晚场 Brain 决策，返回 ts_code → pick 的映射
    供竞价裁决读取昨夜AI的 confidence/scenario_bull/adversarial_override
    """
    today = datetime.now().strftime("%Y%m%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")
    
    # 优先尝试今天（如果是早盘之前已出结果），然后昨天
    for d in [today, yesterday]:
        path = os.path.join(TRACK_PATH, f"brain_evening_{d}.json")
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                decision = data.get("decision", {})
                picks = decision.get("picks", [])
                if picks:
                    mapping = {p.get("ts_code", ""): p for p in picks}
                    _log(f"  📖 [V17.4] 加载Brain决策: {d} ({len(picks)}只)", module=MODULE)
                    return mapping
            except Exception as e:
                _log(f"  ⚠️ 加载Brain决策失败({d}): {e}", module=MODULE)
    return {}


# ──────────────────────────────────────────────────
# 二、原竞价强度评分（V17.0，保持不变）
# ──────────────────────────────────────────────────

def compute_auction_score(code: str, kpl) -> dict:
    """
    竞价强度评分 (0~100)
    V17.0原有逻辑，完整保留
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
        "preclose": preclose,
        "openpx": openpx,
    }


# ──────────────────────────────────────────────────
# 三、V17.4 五合一评分（新增）
# ──────────────────────────────────────────────────

def compute_v174_composite_score(
    base_result: dict,
    brain_pick: dict | None,
    adversarial_result: dict | None,
    kpl,
    code: str,
) -> dict:
    """
    五合一合成评分，在原竞价强度分基础上叠加四个维度：
    
    维度A（原有）: 竞价强度       0~100 → 基础分
    维度B（新增）: AI置信度映射   confidence 1-10 → (-10 ~ +10分)
    维度C（新增）: 对抗惩罚       detect_from_kpl触发 → (0 ~ -25分)
    维度D（新增）: 场景概率加权   scenario_bull.probability → (-10 ~ +10分)
    维度E（新增）: 竞价-AI一致性  开盘方向 vs AI预测方向 → (-15 ~ +15分)
    """
    composite = base_result.get("score", 0)
    score_breakdown = {
        "auction_base": composite,
        "ai_confidence_adj": 0,
        "adversarial_penalty": 0,
        "scenario_prob_adj": 0,
        "direction_consistency_adj": 0,
    }
    ai_notes = []
    adversarial_text = ""
    
    # ── 维度B: AI置信度映射 ──
    if brain_pick:
        confidence = int(brain_pick.get("confidence", 5) or 5)
        action = brain_pick.get("action", "WATCH")
        # confidence 5 = 基准(0分)，每1分 = ±2分
        conf_adj = (confidence - 5) * 2
        if action == "BUY":
            pass  # 加成正常
        elif action == "WATCH":
            conf_adj = min(conf_adj, 2)  # WATCH时最多+2
        elif action in ("REJECT", "SELL"):
            conf_adj = min(conf_adj - 5, -5)  # REJECT则强制负向

        conf_adj = max(-10, min(10, conf_adj))
        composite += conf_adj
        score_breakdown["ai_confidence_adj"] = conf_adj
        ai_notes.append(f"AI{action}(conf={confidence})→{conf_adj:+d}分")
    
    # ── 维度C: 对抗惩罚（精确数值模式）──
    if adversarial_result and adversarial_result.get("triggered_patterns"):
        penalty = 0
        for pat in adversarial_result["triggered_patterns"]:
            if pat == "borrow_good_news_to_sell":
                penalty -= 25  # 最严重惩罚
            elif pat == "seal_collapse_on_policy":
                penalty -= 15
            elif pat == "high_board_declining_effect":
                penalty -= 10
            elif pat == "buy_dip_on_bad_news":
                penalty += 5   # 逆向信号是加分
        
        composite += penalty
        score_breakdown["adversarial_penalty"] = penalty
        adversarial_text = adversarial_result.get("adversarial_text", "")
        if penalty < 0:
            ai_notes.append(f"⛔对抗惩罚{penalty:d}分")
    
    # ── 维度D: 场景概率加权 ──
    if brain_pick:
        bull_prob = brain_pick.get("scenario_bull", {})
        if isinstance(bull_prob, dict):
            prob = float(bull_prob.get("probability", 0) or 0)
        else:
            prob = 0.0
        
        # prob > 0.6 → +10, prob 0.5-0.6 → +5, prob < 0.4 → -10
        if prob > 0.6:
            prob_adj = 10
        elif prob > 0.5:
            prob_adj = 5
        elif prob > 0.0:
            prob_adj = 0
        else:
            prob_adj = 0  # 无场景数据时中性
        
        # bear prob 高 → 减分
        bear_prob_data = brain_pick.get("scenario_bear", {})
        if isinstance(bear_prob_data, dict):
            bear_prob = float(bear_prob_data.get("probability", 0) or 0)
        else:
            bear_prob = 0.0
        if bear_prob > 0.5:
            prob_adj -= 10
        
        composite += prob_adj
        score_breakdown["scenario_prob_adj"] = prob_adj
        if prob_adj != 0:
            ai_notes.append(f"看多概率{prob:.0%}→{prob_adj:+d}分")
    
    # ── 维度E: 竞价-AI方向一致性 ──
    open_pct = base_result.get("open_pct", 0)
    if brain_pick:
        ai_target = str(brain_pick.get("target", "")) or str(brain_pick.get("entry_price", ""))
        ai_action = brain_pick.get("action", "WATCH")
        
        # 高开 + AI看涨 → 一致性加分
        if open_pct > 1.0 and ai_action == "BUY":
            consist_adj = 15
        elif open_pct > 0 and ai_action in ("BUY", "WATCH"):
            consist_adj = 5
        # 低开 + AI看涨 → 不一致，AI需要重新验证
        elif open_pct < -1.0 and ai_action == "BUY":
            consist_adj = -15
            ai_notes.append("⚠️低开但AI看买→方向背离")
        elif open_pct < 0 and ai_action == "BUY":
            consist_adj = -5
        else:
            consist_adj = 0
        
        composite += consist_adj
        score_breakdown["direction_consistency_adj"] = consist_adj
        if abs(consist_adj) >= 10:
            ai_notes.append(f"开盘方向{'一致' if consist_adj > 0 else '背离'}→{consist_adj:+d}分")
    
    # ── 维度F（V25.1新增）: 板块竞价强弱 ──
    sector_auction_adj = 0
    try:
        sector_auction = kpl.get_sector_auction() if kpl else None
        if sector_auction:
            from kpl_concept_map import get_concept_map
            _cmap = get_concept_map()
            stock_concepts = _cmap.get_stock_concepts(code)
            if stock_concepts and sector_auction.get("List"):
                # 检查该股所属概念是否在竞价前10
                top10_sectors = []
                for item in sector_auction["List"][:10]:
                    if isinstance(item, list) and len(item) >= 2:
                        top10_sectors.append(str(item[1]))
                
                matched_in_top10 = any(
                    c in s or s in c
                    for c in stock_concepts for s in top10_sectors
                )
                if matched_in_top10:
                    sector_auction_adj = 8
                    ai_notes.append("板块竞价Top10→+8分")
                else:
                    # 检查是否在后30名（弱势板块）
                    all_sectors = sector_auction["List"]
                    if len(all_sectors) > 30:
                        weak_sectors = [str(item[1]) for item in all_sectors[-30:] if isinstance(item, list) and len(item) >= 2]
                        matched_weak = any(
                            c in s or s in c
                            for c in stock_concepts for s in weak_sectors
                        )
                        if matched_weak:
                            sector_auction_adj = -8
                            ai_notes.append("⚠️板块竞价弱势→-8分")
    except Exception:
        pass
    composite += sector_auction_adj
    score_breakdown["sector_auction_adj"] = sector_auction_adj
    
    # ── 维度G（V25.1新增）: 概念热度加成 ──
    concept_heat_adj = 0
    try:
        from kpl_concept_map import get_concept_map
        _cmap_g = get_concept_map()
        _concepts_g = _cmap_g.get_stock_concepts(code)
        if _concepts_g:
            sector_list = kpl.get_sector_list() if kpl else None
            if sector_list:
                items = sector_list.get("list", sector_list.get("List", []))
                hot_sectors = items[:30] if items else []
                heat_result = _cmap_g.score_concept_heat(_concepts_g, hot_sectors)
                heat_score = heat_result.get("heat_score", 0)
                if heat_score >= 70:
                    concept_heat_adj = 10
                    ai_notes.append(f"🔥概念强共振({heat_score}分)→+10分")
                elif heat_score >= 40:
                    concept_heat_adj = 3
                elif heat_score <= 15:
                    concept_heat_adj = -5
                    ai_notes.append(f"概念冷门({heat_score}分)→-5分")
    except Exception:
        pass
    composite += concept_heat_adj
    score_breakdown["concept_heat_adj"] = concept_heat_adj
    
    # 重新判定 verdict（基于合成分）
    composite = max(0, min(120, composite))  # 允许超过100（溢价强势）
    if composite >= 80:
        verdict = "✅强势可操作"
    elif composite >= 65:
        verdict = "✅可操作"
    elif composite >= 50:
        verdict = "👀观望"
    else:
        verdict = "❌放弃"
    
    # 对抗 override（最高优先级，直接降级）
    if adversarial_result and adversarial_result.get("action_override") == "REJECT":
        verdict = "⛔对抗REJECT"
    elif adversarial_result and adversarial_result.get("action_override") == "WATCH" and composite >= 70:
        verdict = "⚠️降级观望"
    
    return {
        "composite_score": composite,
        "verdict_v174": verdict,
        "score_breakdown": score_breakdown,
        "ai_notes": " | ".join(ai_notes) if ai_notes else "",
        "adversarial_text": adversarial_text,
        "ai_action": brain_pick.get("action", "") if brain_pick else "",
        "ai_confidence": brain_pick.get("confidence", 0) if brain_pick else 0,
        "ai_key_checkpoints": brain_pick.get("key_checkpoints", []) if brain_pick else [],
        "ai_scenario_trigger": (brain_pick.get("scenario_bull", {}) or {}).get("trigger_condition", "") if brain_pick else "",
        "ai_adversarial_response": brain_pick.get("adversarial_response", "") if brain_pick else "",
    }


# ──────────────────────────────────────────────────
# 四、主流程（V17.4升级版）
# ──────────────────────────────────────────────────

def run_auction_judge():
    """主入口: 竞价裁决 V17.4"""
    _log("═══ 竞价裁决 V17.4 开始 ═══", module=MODULE)

    if not KPL_OK:
        _log("⚠️ KPL客户端不可用，跳过", module=MODULE)
        return

    kpl = _get_kpl()
    today = datetime.now().strftime("%Y%m%d")

    # [V17.4] 加载前夜 Brain 决策
    brain_decisions = load_last_brain_decision()
    _log(f"  🧠 Brain决策加载: {len(brain_decisions)}只", module=MODULE)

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

    # [V26] 3. 从 get_morning_bidding_list 补充竞价强势票
    try:
        morning_bid = kpl.get_morning_bidding_list()
        if morning_bid:
            bid_list = morning_bid.get("list", morning_bid.get("List", []))
            seen = {t["ts_code"] for t in targets}
            added = 0
            for item in bid_list[:20]:  # 取竞价排名前20
                if isinstance(item, list) and len(item) >= 2:
                    code6 = str(item[0])
                    name = str(item[1]) if len(item) > 1 else "?"
                    # 转ts_code格式
                    if code6.startswith("6"):
                        ts = f"{code6}.SH"
                    elif code6.startswith(("0", "3")):
                        ts = f"{code6}.SZ"
                    else:
                        continue
                    if ts not in seen:
                        targets.append({
                            "ts_code": ts,
                            "name": name,
                            "tag": "竞价强势",
                            "overnight_score": 0,
                        })
                        seen.add(ts)
                        added += 1
            if added:
                _log(f"  📋 [V26] 早盘竞价列表补充 {added} 只候选", module=MODULE)
    except Exception as e:
        _log(f"  ⚠️ [V26] morning_bidding_list失败: {e}", module=MODULE)

    if not targets:
        _log("  无评估标的，跳过", module=MODULE)
        return

    # [V17.4] 初始化对抗检测器
    adversarial_detector = AdversarialDetector() if ADVERSARIAL_OK else None

    # [V18.0] 并发评分（替代原串行逐票）
    def _evaluate_one(t):
        """单只股票的完整评分流程（供线程池调用）"""
        code = t["ts_code"].split(".")[0]
        if not code:
            return None
        
        # 竞价基础评分（V17.0 原有）
        base_result = compute_auction_score(code, kpl)
        base_result["name"] = t["name"]
        base_result["tag"] = t["tag"]
        base_result["overnight_score"] = t["overnight_score"]
        base_result["ts_code"] = t["ts_code"]
        
        # [V17.4] 获取 Brain 昨夜决策
        brain_pick = brain_decisions.get(t["ts_code"])
        if not brain_pick:
            for bts, bpick in brain_decisions.items():
                if code in bts:
                    brain_pick = bpick
                    break
        
        # [V17.4] 反身性对抗检测
        adversarial_result = None
        if adversarial_detector and brain_pick:
            try:
                news_score = float(brain_pick.get("sentiment_score", 0) or 0)
                narrative_confirmed = brain_pick.get("action") == "BUY"
                adversarial_result = adversarial_detector.detect_from_kpl(
                    t["ts_code"], kpl, news_score, narrative_confirmed
                )
                if adversarial_result.get("triggered_patterns"):
                    _log(f"  🔍 [Adversarial] {t['name']}({code}): {adversarial_result['triggered_patterns']}", module=MODULE)
            except Exception as adv_e:
                _log(f"  ⚠️ [Adversarial] {code} 精确检测失败: {adv_e}", module=MODULE)
        
        # [V17.4] 五合一合成评分
        v174_result = compute_v174_composite_score(
            base_result, brain_pick, adversarial_result, kpl, code
        )
        base_result.update(v174_result)
        return base_result

    results = []
    _log(f"  🚀 [V18.0] 并发评分 {len(targets)} 只 (max_workers=8)", module=MODULE)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_evaluate_one, t): t for t in targets}
        for future in as_completed(futures):
            t = futures[future]
            try:
                r = future.result()
                if r:
                    results.append(r)
                    verdict_display = r.get("verdict_v174", r["verdict"])
                    comp_score = r.get("composite_score", r["score"])
                    _log(
                        f"  {r['tag']} {r['name']}({r['code']}) → 竞价{r['score']}分→合成{comp_score}分 {verdict_display}",
                        module=MODULE
                    )
            except Exception as e:
                _log(f"  ❌ {t['name']} 评分异常: {e}", module=MODULE)

    # 保存结果
    output = {
        "date": today,
        "time": datetime.now().strftime("%H:%M:%S"),
        "version": "V17.4",
        "brain_date": (datetime.now() - timedelta(days=1)).strftime("%Y%m%d"),
        "results": results,
        "summary": {
            "total": len(results),
            "actionable": sum(1 for r in results if r.get("composite_score", r["score"]) >= 65),
            "watch": sum(1 for r in results if 50 <= r.get("composite_score", r["score"]) < 65),
            "reject": sum(1 for r in results if r.get("composite_score", r["score"]) < 50),
            "adversarial_triggered": sum(1 for r in results if r.get("adversarial_text")),
        }
    }

    out_path = os.path.join(TRACK_PATH, f"auction_judge_{today}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    _log(f"  💾 保存: {out_path}", module=MODULE)

    # 生成推送内容
    lines = [f"🎯 今日作战清单 V17.4 | 竞价×AI双验证\n"]

    results.sort(key=lambda r: r.get("composite_score", r["score"]), reverse=True)

    for r in results:
        comp = r.get("composite_score", r["score"])
        verdict = r.get("verdict_v174", r["verdict"])
        tag = f"[{r['tag']}]" if r["tag"] != "持仓" else "[持仓📌]"
        
        reason_str = " | ".join(r.get("reasons", []))
        ai_notes = r.get("ai_notes", "")
        ai_action = r.get("ai_action", "")
        ai_conf = r.get("ai_confidence", 0)
        
        lines.append(f"{verdict} {r['name']} {tag} 竞价{r['score']}→合成{comp}分")
        lines.append(f"   {reason_str}")
        
        # AI 信息行
        if ai_action:
            ai_line = f"   🤖 Brain昨夜: {ai_action}(信心{ai_conf}) | {ai_notes}"
            lines.append(ai_line)
        
        # 反身性告警（最显眼位置）
        adv_text = r.get("adversarial_text", "")
        if adv_text:
            for adv_line in adv_text.split("\n"):
                if adv_line.strip():
                    lines.append(f"   {adv_line}")
        
        # key_checkpoints（明日验证点）
        checkpoints = r.get("ai_key_checkpoints", [])
        if checkpoints:
            lines.append(f"   📋 验证点: {' / '.join(str(c) for c in checkpoints[:2])}")
        
        lines.append("")

    s = output["summary"]
    lines.append("━━━━━━━━━━━━━━━━")
    lines.append(f"合格:{s['actionable']} | 观望:{s['watch']} | 放弃:{s['reject']}")
    if s.get("adversarial_triggered", 0) > 0:
        lines.append(f"⚠️ 反身性预警: {s['adversarial_triggered']}只")

    push_content = "\n".join(lines)
    push_wechat("🎯 竞价裁决 V17.4", push_content, module=MODULE)
    _log(f"  📱 推送完成 | 合格{s['actionable']}只 | 反身性告警{s.get('adversarial_triggered',0)}只", module=MODULE)
    _log("═══ 竞价裁决 V17.4 结束 ═══", module=MODULE)

    return output


if __name__ == "__main__":
    run_auction_judge()
