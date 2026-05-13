#!/usr/bin/env python3
"""Fix performance module to match actual signal file format:
   signals_YYYYMMDD.json = {date, signals: [{ts_code, name, action, entry_price, ...}]}
"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_performance.py"
with open(fp, 'r') as f:
    content = f.read()

# Replace the signal loading section
old = '''        with open(sig_file) as f:
            signals = json.load(f)
        
        if not isinstance(signals, list):
            continue
        
        perf_records = []
        
        for sig in signals:
            code = sig.get("code", sig.get("ts_code", ""))
            if not code:
                continue
            
            # 标准化代码格式
            ts_code = code
            if not ('.' in ts_code):
                if ts_code.startswith('6'):
                    ts_code = ts_code + '.SH'
                elif ts_code.startswith('0') or ts_code.startswith('3'):
                    ts_code = ts_code + '.SZ'
            
            entry_price = sig.get("price", sig.get("close", 0))
            if not entry_price:
                continue'''

new = '''        with open(sig_file) as f:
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
                continue'''

if old in content:
    content = content.replace(old, new)
    
    # Also fix the source field
    old_source = '''            record = {
                "code": code,
                "name": sig.get("name", ""),
                "source": sig.get("source", sig.get("strategy", "unknown")),
                "action": sig.get("action", ""),
                "entry_price": entry_price,
                "signal_date": sig_date,
            }'''
    
    new_source = '''            record = {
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
            }'''
    
    content = content.replace(old_source, new_source)
    
    with open(fp, 'w') as f:
        f.write(content)
    print("  ✅ 信号格式适配完成")
else:
    print("  ⚠️ 标记未找到")

try:
    py_compile.compile(fp, doraise=True)
    print("  ✅ 语法通过")
except py_compile.PyCompileError as e:
    print(f"  ❌ {e}")
