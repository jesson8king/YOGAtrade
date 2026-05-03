#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🔥 龙虎榜数据预热 — BUG-1 FIX
在盘前（08:10）预拉近10天龙虎榜数据到本地缓存，
避免14:55尾盘高峰期因中继超时导致数据全空。

由 crontab 调用: 10 8 * * 1-5 cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base && {sys.executable} toplist_preheat.py
"""
import os, sys, json, time, datetime, glob

sys.path.insert(0, '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')

try:
    from jaeger_core import log, get_tushare_pro, safe_tushare_call
except ImportError:
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][Preheat] {msg}", flush=True)
    def get_tushare_pro(): return None
    def safe_tushare_call(*a, **kw): return None

TRACK_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track'
CACHE_DIR  = os.path.join(TRACK_PATH, 's4_toplist_cache')
os.makedirs(CACHE_DIR, exist_ok=True)

MODULE = 'Preheat'

def preheat():
    log("🔥 龙虎榜预热开始...", module=MODULE)
    
    # 检查已缓存的日期
    cached_dates = set()
    for f in glob.glob(os.path.join(CACHE_DIR, '*.json')):
        cached_dates.add(os.path.basename(f).replace('.json', ''))
    
    # 拉取最近10个交易日
    d = datetime.datetime.now()
    count = 0
    fetched = 0
    while count < 10:
        if d.weekday() < 5:
            td = d.strftime('%Y%m%d')
            if td not in cached_dates:
                try:
                    # 拉取当天龙虎榜
                    df_list = safe_tushare_call(
                        'top_list', desc=f'预热龙虎榜{td}', module=MODULE,
                        trade_date=td,
                        fields='ts_code,trade_date,exalter,net_amount,buy_amount,sell_amount,reason'
                    )
                    df_inst = safe_tushare_call(
                        'top_inst', desc=f'预热龙虎榜机构{td}', module=MODULE,
                        trade_date=td,
                        fields='ts_code,trade_date,exalter,side,buy,sell,net_buy'
                    )
                    
                    cache_data = {
                        'trade_date': td,
                        'top_list': df_list.to_dict('records') if df_list is not None and not df_list.empty else [],
                        'top_inst': df_inst.to_dict('records') if df_inst is not None and not df_inst.empty else [],
                        'cached_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    }
                    
                    cache_file = os.path.join(CACHE_DIR, f'{td}.json')
                    with open(cache_file, 'w', encoding='utf-8') as f:
                        json.dump(cache_data, f, ensure_ascii=False, indent=2)
                    
                    n_list = len(cache_data['top_list'])
                    n_inst = len(cache_data['top_inst'])
                    log(f"  ✅ {td}: top_list={n_list}, top_inst={n_inst}", module=MODULE)
                    fetched += 1
                    time.sleep(0.5)  # 控制API频率
                    
                except Exception as e:
                    log(f"  ⚠️ {td} 预热失败: {e}", module=MODULE)
            else:
                log(f"  📦 {td}: 已有缓存，跳过", module=MODULE)
            count += 1
        d -= datetime.timedelta(days=1)
    
    log(f"🔥 预热完成: 新拉取 {fetched} 天数据", module=MODULE)

if __name__ == '__main__':
    preheat()
