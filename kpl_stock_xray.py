#!/usr/bin/env python3
"""
kpl_stock_xray.py — 个股X光透视
YOGA V26 | 聚合分时+盘口+主力为统一快照
"""
import os, sys, time, logging, json
from typing import Dict, List, Optional
from datetime import datetime
BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)
logger = logging.getLogger("stock_xray")
_cache: Dict[str, dict] = {}
_TTL = 30

def _fresh(code):
    return code in _cache and time.time() - _cache[code].get("_ts",0) < _TTL

def _trend(d):
    if not d: return {"label":"无数据","score":0,"detail":""}
    items = d.get("List", d.get("list",[]))
    if not items or len(items)<5: return {"label":"数据不足","score":0,"detail":""}
    prices = []
    for it in items:
        p = float(it[1]) if isinstance(it,list) and len(it)>=2 and it[1] else (float(it.get("price",0) or 0) if isinstance(it,dict) else 0)
        if p>0: prices.append(p)
    if len(prices)<5: return {"label":"数据不足","score":0,"detail":""}
    chg = (prices[-1]-prices[0])/prices[0]*100
    avg = sum(prices)/len(prices)
    above = prices[-1]>avg
    if chg>=3: l,s = "强势上攻📈",90
    elif chg>=1 and above: l,s = "震荡上行",70
    elif abs(chg)<0.5: l,s = "横盘整理",40
    elif chg<-2: l,s = "急跌⚠️",10
    elif chg<-1: l,s = "持续下行📉",15
    else: l,s = "震荡",45
    return {"label":l,"score":s,"detail":f"{chg:+.1f}% {'均线上方' if above else '均线下方'}","change_pct":round(chg,2),"above_avg":above}

def _pankou(d):
    if not d: return {"label":"无数据","score":0,"detail":""}
    bt=st=0
    for i in range(1,6):
        bt+=float(d.get(f"Buy{i}Vol",d.get(f"b{i}v",0)) or 0)
        st+=float(d.get(f"Sell{i}Vol",d.get(f"s{i}v",0)) or 0)
    if bt==0 and st==0:
        lst=d.get("List",[])
        if isinstance(lst,list) and len(lst)>=10:
            for i in range(5): bt+=float(lst[i] or 0)
            for i in range(5,10): st+=float(lst[i] or 0)
    if st<=0: return {"label":"买盘碾压" if bt>0 else "无盘口","score":95 if bt>0 else 0,"detail":""}
    r=bt/st
    if r>=3: l,s="买盘碾压",95
    elif r>=2: l,s="买盘强势",80
    elif r>=1.3: l,s="买盘偏多",60
    elif r>=0.7: l,s="买卖均衡",45
    elif r>=0.4: l,s="卖盘偏多",25
    else: l,s="卖盘碾压⚠️",10
    wb=(bt-st)/(bt+st)*100
    return {"label":l,"score":s,"detail":f"买卖比{r:.1f} 委比{wb:+.0f}%","bs_ratio":round(r,2)}

def _flow(d):
    if not d: return {"label":"无数据","score":0,"detail":""}
    items=d.get("List",d.get("list",[]))
    if not items or len(items)<5: return {"label":"数据不足","score":0,"detail":""}
    nets=[]
    for it in items:
        if isinstance(it,list) and len(it)>=3: nets.append(float(it[2]) if it[2] else 0)
        elif isinstance(it,dict): nets.append(float(it.get("net",it.get("Net",0)) or 0))
    if len(nets)<5: return {"label":"数据不足","score":0,"detail":""}
    total=sum(nets); recent=sum(nets[-min(15,len(nets)):])
    yi=total/1e8; rw=recent/1e4
    if recent>0 and total>0: l,s="主力持续流入💰",85
    elif recent>0: l,s="主力近期回流",65
    elif total>0: l,s="主力近期流出⚠️",35
    else: l,s="主力持续流出🚨",15
    return {"label":l,"score":s,"detail":f"全天净{yi:+.2f}亿 近15期净{rw:+.0f}万","total_net_yi":round(yi,2)}

def xray_stock(code: str, force=False) -> dict:
    code=code.split(".")[0]
    if not force and _fresh(code): return _cache[code]
    from kaipanla_client import get_client
    kpl=get_client()
    t=_trend(kpl.get_stock_trend_rt(code))
    p=_pankou(kpl.get_stock_pankou(code))
    m=_flow(kpl.get_stock_main_flow(code))
    cs=int(t["score"]*0.40+p["score"]*0.25+m["score"]*0.35)
    sigs=[x["label"] for x in [t,p,m] if x["score"]>=60]
    v="偏多✅" if cs>=75 else ("中性" if cs>=55 else ("偏空⚠️" if cs>=35 else "危险🚨"))
    alert="CRITICAL" if m["score"]<=20 and t["score"]<=25 else ("WARNING" if m["score"]<=30 or t["score"]<=20 else "NORMAL")
    r={"code":code,"trend":t,"pankou":p,"main_flow":m,"composite_score":cs,
       "summary":f"{' + '.join(sigs) if sigs else '无强信号'} → {v}",
       "alert_level":alert,"scan_time":datetime.now().strftime("%H:%M:%S"),"_ts":time.time()}
    _cache[code]=r
    return r

def xray_batch(codes): return [xray_stock(c) for c in codes]

def format_xray_for_ai(r: dict) -> str:
    t,p,m=r.get("trend",{}),r.get("pankou",{}),r.get("main_flow",{})
    return f"【分时】{t.get('label','?')} {t.get('detail','')}\n【盘口】{p.get('label','?')} {p.get('detail','')}\n【主力】{m.get('label','?')} {m.get('detail','')}\n【X光】{r.get('composite_score',0)}分 {r.get('summary','')}"

if __name__=="__main__":
    for c in ["300265","600519"]:
        print(f"\n🔍 {c}"); print(format_xray_for_ai(xray_stock(c)))
