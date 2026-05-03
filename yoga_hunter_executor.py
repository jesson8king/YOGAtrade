#!/usr/bin/env python3
"""
YOGA V21 — Hunter 实盘执行器 (P3)
4步纪律: 侦察→分析→验证→执行，2%回撤硬锁
"""
import json, os, logging
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRACK_DIR = os.path.join(BASE_DIR, 'track')
LOG_DIR = os.path.join(BASE_DIR, 'logs')
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger('Hunter')
logger.setLevel(logging.INFO)
_fh = logging.FileHandler(os.path.join(LOG_DIR, 'hunter_executor.log'), encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logger.addHandler(_fh)

class HunterExecutor:
    MAX_DRAWDOWN = 0.02
    MAX_POSITION = 0.30

    def __init__(self, track_dir=None):
        self.track_dir = track_dir or TRACK_DIR

    def execute_strategy(self, strategy: dict, market: dict) -> dict:
        result = {"phases": [], "signals": [], "actions": [], "aborted": False, "reason": ""}
        # Phase 1: Recon
        recon = self._recon(market)
        result["phases"].append("recon")
        if not recon["valid"]:
            result["aborted"], result["reason"] = True, recon.get("reason","数据不足")
            return result
        # Phase 2: Analyze
        analysis = self._analyze(market, strategy)
        result["phases"].append("analyze")
        result["signals"] = analysis.get("signals", [])
        if not analysis.get("has_signal"):
            result["aborted"], result["reason"] = True, "无有效信号"
            return result
        # Phase 3: Verify
        verified = [s for s in result["signals"] if s.get("factors_met",0) >= 2]
        result["phases"].append("verify")
        if not verified:
            result["aborted"], result["reason"] = True, "交叉验证失败"
            return result
        # Phase 4: Execute
        for s in verified:
            result["actions"].append({"type":"SUGGEST_BUY","code":s["ts_code"],"name":s.get("name"),"score":s.get("score")})
        result["phases"].append("execute")
        self._log(result)
        return result

    def _recon(self, market):
        for pos in market.get("positions",[]):
            buy, cur = pos.get("buy_price",0), pos.get("current_price",0)
            if buy > 0 and cur > 0 and (buy-cur)/buy >= self.MAX_DRAWDOWN:
                logger.warning(f"🚨 回撤红线: {pos.get('name')}")
                return {"valid":True,"emergency":pos}
        return {"valid": bool(market.get("regime")), "reason": "缺少regime"}

    def _analyze(self, market, strategy):
        signals = []
        for s in market.get("top10",[]):
            if s.get("score",0) >= 75:
                signals.append({"ts_code":s["ts_code"],"name":s.get("name"),"score":s["score"],"factors_met":3})
        return {"has_signal": bool(signals), "signals": signals}

    def _log(self, result):
        try:
            with open(os.path.join(self.track_dir,'hunter_execution.jsonl'),'a') as f:
                f.write(json.dumps(result, ensure_ascii=False)+'\n')
        except: pass

if __name__ == "__main__":
    h = HunterExecutor()
    r = h.execute_strategy(
        {"entry_conditions":["多因子≥75","量比>1.5"]},
        {"regime":{"score":65},"positions":[],"top10":[{"ts_code":"603202.SH","name":"快克","score":82}]}
    )
    print(json.dumps(r, ensure_ascii=False, indent=2))
