#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🌅 jaeger_sentinel_premarket.py — Sentinel 盘前监控中心
============================================================
[HP-5] KPL × Sentinel 盘前情绪整合架构核心。
运行在 08:30 ~ 09:25 之间，分 Phase1 / Phase1.5 / Phase2 
三个阶段获取数据、重估风险，最终为 09:30 的盘中 Sentinel 提供高置信度名单。
============================================================
"""

import os
import sys
import json
import time
import argparse
from datetime import datetime

from jaeger_core import log, push_wechat, safe_json_load, safe_json_save, TRACK_PATH, BASE_PATH
from yoga_kpl_integration import (
    fetch_kpl_static, fetch_kpl_market_pulse, fetch_kpl_xray, probe_kpl_preview,
    estimate_proxy_temp, determine_level, KPLDegradation
)
from yoga_risk_matrix import compute_risk_level

DATA_DIR = os.path.join(BASE_PATH, 'data')
REPORT_PATH = os.path.join(DATA_DIR, 'sentinel_premarket_report.json')

def load_watchlist():
    """从 positions.json 或昨晚 decision.json 读取候选"""
    pos_file = os.path.join(TRACK_PATH, 'positions.json')
    pos_data = safe_json_load(pos_file, {})
    watch_list = pos_data.get('watch_list', [])
    
    # 获取评分
    decision_file = os.path.join(DATA_DIR, 'decision.json')
    decision_data = safe_json_load(decision_file, {})
    picks = {p.get('ts_code', '')[:6]: p for p in decision_data.get('picks', [])}
    
    candidates = []
    for w in watch_list:
        code_short = w.get('ts_code', '')[:6]
        # 获取技术面评分
        score = 50.0
        if 'score' in w:
            score = float(w['score'])
        elif code_short in picks:
            # 兼容 v3 scoring
            pick = picks[code_short]
            score = float(pick.get('scoring', {}).get('final_score', pick.get('confidence', 0)))
            if score <= 10.0:
                score *= 10.0 # 归一化到 100 分制
        
        candidates.append({
            "code": w.get("ts_code", ""),
            "name": w.get("name", ""),
            "action": "WATCH",
            "tech_score": score,
            "yesterday_pct": 0.0 # 可以从 Tushare 获取，此处略
        })
    return candidates

def _diff_against_phase1(phase1_report, new_candidates):
    diff = {"promoted": [], "demoted": [], "new": [], "removed": [], "regime_change": ""}
    if not phase1_report:
        return diff
        
    old_cands = {c["code"]: c for c in phase1_report.get("candidates", [])}
    
    for nc in new_candidates:
        c = nc["code"]
        if c not in old_cands:
            diff["new"].append(c)
        else:
            old_level = old_cands[c].get("risk_assessment", {}).get("level", "MEDIUM")
            new_level = nc.get("risk_assessment", {}).get("level", "MEDIUM")
            if old_level != new_level:
                # 简单粗暴的晋级与降级判定 (ELEVATED, EXTREME, HIGH 是风险，LOW 是安全)
                risk_order = {"LOW": 1, "MEDIUM": 2, "ELEVATED": 3, "HIGH": 4, "EXTREME": 5}
                if risk_order.get(new_level, 2) < risk_order.get(old_level, 2):
                    diff["promoted"].append(c) # 风险变小=地位晋级
                elif risk_order.get(new_level, 2) > risk_order.get(old_level, 2):
                    diff["demoted"].append(c)  # 风险变大=地位降级
    
    old_regime = phase1_report.get("market_context", {}).get("regime", "")
    new_regime = new_candidates[0]["risk_assessment"]["regime"] if new_candidates else ""
    if old_regime and new_regime and old_regime != new_regime:
        diff["regime_change"] = f"{old_regime} → {new_regime}"
        
    return diff

def run_phase_1():
    log("▶️ [Phase 1] 08:30 静态情绪收集", "PREMARKET")
    ts = datetime.now().isoformat()
    candidates = load_watchlist()
    
    kpl_static = fetch_kpl_static()
    if kpl_static.ok:
        temp = 68.0 # From KPL static analysis mock
        data_quality_level = KPLDegradation.LEVEL_1
    else:
        temp = estimate_proxy_temp()
        data_quality_level = KPLDegradation.LEVEL_2
    
    for c in candidates:
        risk = compute_risk_level(c["tech_score"], temp)
        # Phase1 时降级锁定：PARTIAL 时锁定不能出极端状态
        if data_quality_level != KPLDegradation.LEVEL_0:
            if risk["level"] in ["EXTREME", "ELEVATED"]:
                risk["level"] = "HIGH"
                risk["explain"] += " (因降级收敛至HIGH)"
        c["risk_assessment"] = risk

    report = {
        "schema_version": "sentinel_v2",
        "report_id": f"sentinel_{datetime.now().strftime('%Y%m%d')}_phase1",
        "generated_at": ts,
        "phase": 1,
        "is_final": False,
        "data_quality": {
            "level": data_quality_level,
            "kpl_static": kpl_static.ok,
            "kpl_pulse": False,
            "kpl_xray": False
        },
        "market_context": {
            "temperature": temp,
            "regime": candidates[0]["risk_assessment"]["regime"] if candidates else "NEUTRAL",
            "temp_source": "kpl_static" if kpl_static.ok else "proxy"
        },
        "candidates": candidates
    }
    
    safe_json_save(REPORT_PATH, report)
    log(f"✅ Phase 1 报告已生成: {len(candidates)}只监控目标。", "PREMARKET")

def run_phase_1_5():
    log("▶️ [Phase 1.5] KPL预热探测", "PREMARKET")
    if probe_kpl_preview():
        log("✅ KPL 数据就绪，等待竞价", "PREMARKET")

def run_phase_2():
    log("▶️ [Phase 2] 竞价情绪整合", "PREMARKET")
    ts = datetime.now().isoformat()
    
    old_report = safe_json_load(REPORT_PATH, {})
    candidates = load_watchlist()
    
    pulse = fetch_kpl_market_pulse()
    pulse_ok = pulse >= 0
    temp = pulse if pulse_ok else estimate_proxy_temp()
    
    for c in candidates:
        xray = fetch_kpl_xray(c["code"])
        c["kpl_data"] = {
            "auction_rank": xray.auction_rank,
            "auction_pct": xray.auction_pct,
            "auction_volume": xray.auction_volume,
            "limit_up_prob": xray.predicted_limit_prob
        }
        
        strength = xray.auction_pct / 10.0 if xray.ok else None # Mock strength
        risk = compute_risk_level(c["tech_score"], temp, auction_strength=strength)
        
        # 降级处理
        lvl = determine_level(True, pulse_ok, xray.ok)
        if lvl != KPLDegradation.LEVEL_0:
            if risk["level"] in ["EXTREME"]:
                risk["level"] = "HIGH"
                risk["downgrade_applied"] = True
                
        # Phase 1 对比
        old_level = "MEDIUM"
        if old_report:
            old_cand = next((o for o in old_report.get("candidates", []) if o["code"] == c["code"]), None)
            if old_cand:
                old_level = old_cand.get("risk_assessment", {}).get("level", "MEDIUM")
                
        risk["level_phase1"] = old_level
        risk["level_changed"] = (old_level != risk["level"])
        c["risk_assessment"] = risk

    diff = _diff_against_phase1(old_report, candidates)
    
    report = {
        "schema_version": "sentinel_v2",
        "report_id": f"sentinel_{datetime.now().strftime('%Y%m%d')}_phase2",
        "generated_at": ts,
        "phase": 2,
        "is_final": True, # For phase 2 final
        "data_quality": {
            "level": determine_level(True, pulse_ok, True),
            "kpl_static": True,
            "kpl_pulse": pulse_ok,
            "kpl_xray": True
        },
        "market_context": {
            "temperature": temp,
            "regime": candidates[0]["risk_assessment"]["regime"] if candidates else "NEUTRAL",
            "temp_source": "kpl_pulse" if pulse_ok else "proxy"
        },
        "candidates": candidates,
        "phase_diff": diff
    }
    
    safe_json_save(REPORT_PATH, report)
    log(f"✅ Phase 2 报告已生成。升降级: {len(diff['promoted'])}升 / {len(diff['demoted'])}降", "PREMARKET")
    
    # 向用户推个微信 summary
    if len(diff['promoted']) > 0 or len(diff['demoted']) > 0:
        msg = f"温度: {temp} | {report['market_context']['regime']}\n"
        msg += f"晋级池: {','.join(diff['promoted'])}\n"
        msg += f"高危降级: {','.join(diff['demoted'])}"
        push_wechat("🌅 盘前竞价情绪速递", msg, module="PREMARKET")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Jaeger Sentinel Premarket Orchestrator")
    parser.add_argument("--phase", type=str, required=True, help="1, 1.5, or 2")
    args = parser.parse_args()

    if args.phase == "1":
        run_phase_1()
    elif args.phase == "1.5":
        run_phase_1_5()
    elif args.phase in ("2", "2.5"):
        run_phase_2()
    else:
        print("Invalid phase")
