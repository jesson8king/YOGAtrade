#!/usr/bin/env python3
"""
yoga_performance.py — V17.3 信号绩效自动回写
功能:
  1. 读取前几天的 signals_YYYYMMDD.json
  2. 用Tushare获取T+1/T+3收盘价
  3. 计算每个信号的实际收益
  4. 写入 track/performance_YYYYMMDD.json
  5. 更新 track/performance_stats.json (累计统计)
"""
import os, sys, json, datetime, time

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import log, get_config, push_wechat
except ImportError:
    def log(msg, **kw): print(msg)
    def get_config(k, d=None): return d
    def push_wechat(t, c, **kw): print(f"[PUSH] {t}\n{c}")

MODULE = "Performance"

def _get_trading_dates(n=10):
    """获取最近n个交易日"""
    try:
        import tushare as ts
        pro = ts.pro_api(get_config('tushare_token'))
        today = datetime.datetime.now().strftime('%Y%m%d')
        df = pro.trade_cal(exchange='SSE', start_date='20260301', end_date=today, is_open='1')
        dates = sorted(df['cal_date'].tolist(), reverse=True)
        return dates[:n]
    except Exception as e:
        log(f"  ⚠️ 获取交易日失败: {e}", module=MODULE)
        return []

def _get_close_price(ts_code, date):
    """获取某股票某日收盘价"""
    try:
        import tushare as ts
        pro = ts.pro_api(get_config('tushare_token'))
        df = pro.daily(ts_code=ts_code, trade_date=date, fields='close')
        if df is not None and len(df) > 0:
            return float(df.iloc[0]['close'])
    except Exception:
        pass
    return None

def run_performance_tracking():
    """主入口: 绩效回写"""
    log("📊 [Performance] 信号绩效自动回写启动", module=MODULE)
    
    trading_dates = _get_trading_dates(10)
    if len(trading_dates) < 3:
        log("  ⚠️ 交易日不足，跳过", module=MODULE)
        return True
    
    today = trading_dates[0]
    stats_file = os.path.join(BASE_PATH, "track", "performance_stats.json")
    
    # 加载累计统计
    if os.path.exists(stats_file):
        with open(stats_file) as f:
            stats = json.load(f)
    else:
        stats = {
            "total_signals": 0, "tracked_signals": 0,
            "win_count": 0, "loss_count": 0,
            "total_pnl_pct": 0.0,
            "by_source": {},
            "last_updated": "",
            "daily_records": []
        }
    
    new_tracked = 0
    
    # 遍历过去5个交易日的信号文件
    for i, sig_date in enumerate(trading_dates[1:6]):  # 跳过今天
        sig_file = os.path.join(BASE_PATH, "track", f"signals_{sig_date}.json")
        perf_file = os.path.join(BASE_PATH, "track", f"performance_{sig_date}.json")
        
        if not os.path.exists(sig_file):
            continue
        
        # 如果已经处理过且T+3都有了，跳过
        if os.path.exists(perf_file):
            with open(perf_file) as f:
                existing = json.load(f)
            if existing.get("t3_complete"):
                continue
        
        with open(sig_file) as f:
            sig_data = json.load(f)
        
        # 支持两种格式: dict{signals:[...]} 和 list[...]
        if isinstance(sig_data, dict):
            signals = sig_data.get("signals", [])
        elif isinstance(sig_data, list):
            signals = sig_data
        else:
            continue
        
        if not signals:
            continue
        
        perf_records = []
        
        for sig in signals:
            if sig.get("action", "") not in ("BUY", "WATCH", "buy", "watch"):
                continue  # 只追踪买入/关注信号
            
            ts_code = sig.get("ts_code", sig.get("code", ""))
            if not ts_code:
                continue
            
            # 解析入场价(可能是区间格式 "97.30-98.20")
            raw_price = sig.get("entry_price", sig.get("price", sig.get("close", "")))
            if isinstance(raw_price, str) and '-' in raw_price:
                try:
                    parts = raw_price.split('-')
                    entry_price = (float(parts[0]) + float(parts[1])) / 2  # 取中间价
                except:
                    entry_price = 0
            else:
                try:
                    entry_price = float(raw_price) if raw_price else 0
                except:
                    entry_price = 0
            
            if not entry_price:
                continue
            
            record = {
                "ts_code": ts_code,
                "name": sig.get("name", ""),
                "signal_id": sig.get("signal_id", ""),
                "source": sig.get("strategy", sig.get("source", "brain")),
                "action": sig.get("action", ""),
                "entry_price": entry_price,
                "stop_loss": sig.get("stop_loss", ""),
                "target": sig.get("target", ""),
                "confidence": sig.get("confidence", 0),
                "position_pct": sig.get("position_pct", 0),
                "signal_date": sig_date,
            }
            
            # 计算 T+1
            t1_idx = trading_dates.index(sig_date) - 1 if sig_date in trading_dates else -1
            if t1_idx >= 0:
                t1_date = trading_dates[t1_idx]
                t1_close = _get_close_price(ts_code, t1_date)
                if t1_close and entry_price:
                    record["t1_close"] = t1_close
                    record["t1_pnl_pct"] = round((t1_close - entry_price) / entry_price * 100, 2)
                    new_tracked += 1
            
            # 计算 T+3
            t3_idx = trading_dates.index(sig_date) - 3 if sig_date in trading_dates else -1
            if t3_idx >= 0:
                t3_date = trading_dates[t3_idx]
                t3_close = _get_close_price(ts_code, t3_date)
                if t3_close and entry_price:
                    record["t3_close"] = t3_close
                    record["t3_pnl_pct"] = round((t3_close - entry_price) / entry_price * 100, 2)
            
            perf_records.append(record)
        
        # 检查T+3是否完成
        t3_complete = all(r.get("t3_pnl_pct") is not None for r in perf_records if r.get("entry_price"))
        
        perf_data = {
            "signal_date": sig_date,
            "tracked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "signal_count": len(signals),
            "tracked_count": len(perf_records),
            "t3_complete": t3_complete,
            "records": perf_records,
        }
        
        # 汇总
        wins = [r for r in perf_records if r.get("t1_pnl_pct", 0) > 0]
        losses = [r for r in perf_records if r.get("t1_pnl_pct", 0) < 0]
        
        perf_data["summary"] = {
            "t1_win_count": len(wins),
            "t1_loss_count": len(losses),
            "t1_win_rate": round(len(wins) / max(len(perf_records), 1) * 100, 1),
            "t1_avg_pnl": round(sum(r.get("t1_pnl_pct", 0) for r in perf_records) / max(len(perf_records), 1), 2),
        }
        
        # 按策略源分组统计
        by_source = {}
        for r in perf_records:
            src = r.get("source", "unknown")
            if src not in by_source:
                by_source[src] = {"count": 0, "wins": 0, "total_pnl": 0.0}
            by_source[src]["count"] += 1
            pnl = r.get("t1_pnl_pct", 0)
            if pnl > 0:
                by_source[src]["wins"] += 1
            by_source[src]["total_pnl"] += pnl
        
        for src, data in by_source.items():
            data["win_rate"] = round(data["wins"] / max(data["count"], 1) * 100, 1)
            data["avg_pnl"] = round(data["total_pnl"] / max(data["count"], 1), 2)
        
        perf_data["by_source"] = by_source
        
        with open(perf_file, 'w') as f:
            json.dump(perf_data, f, ensure_ascii=False, indent=2)
        
        log(f"  📊 {sig_date}: {len(perf_records)}信号 | T+1胜率{perf_data['summary']['t1_win_rate']}% | 平均{perf_data['summary']['t1_avg_pnl']:+.2f}%", module=MODULE)
        
        # 更新全局统计
        stats["tracked_signals"] += len(perf_records)
        stats["win_count"] += len(wins)
        stats["loss_count"] += len(losses)
        
        for src, data in by_source.items():
            if src not in stats["by_source"]:
                stats["by_source"][src] = {"total": 0, "wins": 0, "total_pnl": 0.0}
            stats["by_source"][src]["total"] += data["count"]
            stats["by_source"][src]["wins"] += data["wins"]
            stats["by_source"][src]["total_pnl"] += data["total_pnl"]
    
    # 计算全局胜率
    if stats["tracked_signals"] > 0:
        stats["overall_win_rate"] = round(stats["win_count"] / stats["tracked_signals"] * 100, 1)
    
    for src, data in stats["by_source"].items():
        if data["total"] > 0:
            data["win_rate"] = round(data["wins"] / data["total"] * 100, 1)
            data["avg_pnl"] = round(data["total_pnl"] / data["total"], 2)
    
    stats["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    with open(stats_file, 'w') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    
    log(f"  ✅ 绩效统计更新完成 | 累计{stats['tracked_signals']}信号 | 总胜率{stats.get('overall_win_rate', 0)}%", module=MODULE)
    
    # 推送周报(每周五)
    if datetime.datetime.now().weekday() == 4 and new_tracked > 0:
        _push_weekly_report(stats)
    return True

def _push_weekly_report(stats):
    """每周五推送绩效周报"""
    lines = ["📊 **YOGA 信号绩效周报**\n"]
    lines.append(f"累计跟踪: {stats['tracked_signals']}个信号")
    lines.append(f"总胜率: {stats.get('overall_win_rate', 0)}%\n")
    lines.append("**按策略源:**")
    for src, data in sorted(stats.get("by_source", {}).items(), key=lambda x: -x[1].get("total", 0)):
        lines.append(f"  {src}: {data['total']}信号 | 胜率{data.get('win_rate', 0)}% | 平均{data.get('avg_pnl', 0):+.2f}%")
    
    push_wechat("📊 YOGA 绩效周报", "\n".join(lines))

if __name__ == "__main__":
    run_performance_tracking()
