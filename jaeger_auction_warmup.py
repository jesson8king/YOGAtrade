#!/usr/bin/env python3
"""
jaeger_auction_warmup.py — V12.8 竞价快照预热
运行时间：09:20（竞价扫描前5分钟）
功能：拉取全市场竞价快照并写入 track/auction_seal_cache_YYYYMMDD.json
      供 09:25 Scanner 运行时计算封单趋势（delta = 当前 - 5分钟前）

封单趋势核心逻辑：
  - 外盘量（主动性买入）在增加 → 主力堆单，低开是诱空
  - 外盘量在减少 → 主力出货，真跌
"""

import os, sys, json, datetime, time, requests

BASE_PATH  = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, 'track')
MODULE     = 'AuctionWarmup'

try:
    from jaeger_core import safe_json_load, safe_json_save, log, log_error
except ImportError:
    def safe_json_load(p, d=None):
        try: return json.load(open(p, encoding='utf-8'))
        except: return d if d is not None else {}
    def safe_json_save(p, data):
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    def log(msg, module=''):
        print(f"[{datetime.datetime.now():%H:%M:%S}] [{module}] {msg}")
    def log_error(msg, e, module=''):
        print(f"[{datetime.datetime.now():%H:%M:%S}] [{module}] ERR {msg}: {e}")


def get_relay_config():
    cfg = safe_json_load(os.path.join(BASE_PATH, 'config.local.json'), {})
    if not cfg:
        cfg = safe_json_load(os.path.join(BASE_PATH, 'config.json'), {})
    return {
        'url': 'http://127.0.0.1:5088',
        'token': cfg.get('relay_secret', ''),
    }


def get_stock_pool_codes() -> list:
    """读取 basic_cache.csv 获取6位代码列表（复用 Scanner 的股票池）"""
    import csv
    cache_path = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(cache_path):
        log("⚠️ basic_cache.csv 不存在，使用备用方案", module=MODULE)
        return []
    codes = []
    try:
        with open(cache_path, newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                sym = row.get('symbol', '') or row.get('ts_code', '') or row.get('code', '')
                if sym:
                    codes.append(sym[:6])
    except Exception as e:
        log_error("basic_cache.csv 读取失败", e, MODULE)
    return codes[:4000]  # 最多4000只，避免超时


def fetch_snapshot_batch(codes: list, relay_cfg: dict) -> dict:
    """批量拉取快照，返回 {code6: {buy_vol, sell_vol, amount, ts}}"""
    result = {}
    batch_size = 200
    headers = {
        'Content-Type': 'application/json',
        'X-Auth-Token': relay_cfg['token'],
    }
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    for i in range(0, len(codes), batch_size):
        batch = codes[i:i+batch_size]
        try:
            resp = requests.post(
                f"{relay_cfg['url']}/api/snapshot/batch",
                headers=headers,
                json={'codes': batch},
                timeout=15
            )
            if resp.status_code == 200:
                data = resp.json().get('data', [])
                for item in data:
                    c = str(item.get('code', ''))[:6]
                    if c:
                        result[c] = {
                            'buy_vol':  float(item.get('buy_vol', 0) or 0),
                            'sell_vol': float(item.get('sell_vol', 0) or 0),
                            'amount':   float(item.get('amount', 0) or 0),
                            'ts': ts,
                        }
        except Exception as e:
            log_error(f"批次{i//batch_size+1}快照失败", e, MODULE)
        if i + batch_size < len(codes):
            time.sleep(0.15)
    return result


def run_warmup():
    today_str = datetime.datetime.now().strftime('%Y%m%d')
    cache_path = os.path.join(TRACK_PATH, f'auction_seal_cache_{today_str}.json')

    log(f"🔥 竞价快照预热启动 {datetime.datetime.now():%H:%M:%S}", module=MODULE)

    # 获取股票池
    codes = get_stock_pool_codes()
    if not codes:
        log("⚠️ 股票池为空，退出", module=MODULE)
        return

    log(f"  📋 股票池: {len(codes)}只", module=MODULE)

    # 拉取快照
    relay_cfg = get_relay_config()
    snapshot = fetch_snapshot_batch(codes, relay_cfg)

    if not snapshot:
        log("⚠️ 快照为空，relay可能未就绪", module=MODULE)
        return

    # 写入缓存
    os.makedirs(TRACK_PATH, exist_ok=True)
    safe_json_save(cache_path, snapshot)

    # 统计有效封单数据的票
    seal_valid = sum(1 for v in snapshot.values() if v.get('buy_vol', 0) > 0)
    log(f"  ✅ 预热完成: {len(snapshot)}只快照 | 有效封单: {seal_valid}只", module=MODULE)
    log(f"  💾 缓存写入: {cache_path}", module=MODULE)

    # 简单输出TOP5封单强度（竞价外盘量占比）
    tops = sorted(
        [(c, v['buy_vol'] / max(v['buy_vol'] + v['sell_vol'], 1) * 100)
         for c, v in snapshot.items() if v.get('buy_vol', 0) + v.get('sell_vol', 0) > 1000],
        key=lambda x: -x[1]
    )[:5]
    if tops:
        log("  🔒 封单强度TOP5:", module=MODULE)
        for c, r in tops:
            log(f"    {c}  外盘占比 {r:.1f}%", module=MODULE)


if __name__ == '__main__':
    run_warmup()
