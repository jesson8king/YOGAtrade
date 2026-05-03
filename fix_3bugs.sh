#!/bin/bash
# ── YOGA V10 三个 Bug 修复脚本 ──
# Bug 1: jaeger_data_guard.py 缺 get_csi300_today_chg 和 get_stock_name
# Bug 2: jaeger_dragon_return.py scan_phase_a 缺 load_basic_cache import  
# Bug 3: yoga_position_analyst.py 引用 transport 中不存在的 build_full_payload

cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base || exit 1

echo "===== Bug 1: 给 jaeger_data_guard.py 添加 get_csi300_today_chg 和 get_stock_name ====="

cat >> jaeger_data_guard.py << 'PATCH1'


# ─────────────────────────────────────────────
# get_csi300_today_chg  (Bug fix 2026-03-18)
# ─────────────────────────────────────────────
def get_csi300_today_chg() -> float:
    """
    获取沪深300当日涨跌幅(%)。
    优先 tushare index_daily，降级返回 0.0。
    """
    try:
        today = get_latest_trade_date()
        df = safe_tushare_call(
            'index_daily',
            desc='csi300_chg',
            ts_code='000300.SH',
            start_date=today,
            end_date=today,
            fields='trade_date,pct_chg'
        )
        if df is not None and not df.empty:
            return float(df['pct_chg'].iloc[0])
    except Exception:
        pass
    return 0.0


# ─────────────────────────────────────────────
# get_stock_name  (Bug fix 2026-03-18)
# ─────────────────────────────────────────────
def get_stock_name(ts_code: str) -> str:
    """从 basic_cache 读取股票名称，失败返回 ts_code 本身"""
    try:
        df = load_basic_cache()
        if df.empty:
            return ts_code
        row = df[df['ts_code'] == ts_code]
        if row.empty:
            return ts_code
        return str(row['name'].values[0])
    except Exception:
        return ts_code
PATCH1

python3 -c "import jaeger_data_guard; print('  ✅ data_guard 语法OK')" 2>&1


echo ""
echo "===== Bug 2: 给 jaeger_dragon_return.py scan_phase_a 添加 load_basic_cache ====="

# scan_phase_a 在第 626 行调用 load_basic_cache()，但没有 import
# 需要在函数开头加 import
python3 << 'PYFIX2'
import re

with open('jaeger_dragon_return.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 在 scan_phase_a 函数体内，basic_df = load_basic_cache() 之前插入 import
old = '    basic_df = load_basic_cache()\n    if basic_df.empty:'
new = '    from jaeger_data_guard import load_basic_cache\n    basic_df = load_basic_cache()\n    if basic_df.empty:'

if old in content:
    content = content.replace(old, new, 1)
    with open('jaeger_dragon_return.py', 'w', encoding='utf-8') as f:
        f.write(content)
    print('  ✅ dragon_return 已修复')
else:
    print('  ⚠️ 未找到匹配文本，可能已修复或结构不同')
PYFIX2

python3 -c "import jaeger_dragon_return; print('  ✅ dragon_return 语法OK')" 2>&1


echo ""
echo "===== Bug 3: 修复 yoga_position_analyst.py build_full_payload ====="

# position_analyst 用 exec() 从 transport 提取 build_full_payload，
# 但 transport 没有这个函数。它已经自己定义了 build_quick_payload，
# 所以 build_full_payload 也应该在 position_analyst 本地定义，
# 复用 transport 的数据函数。
# 最简单的修复：让 build_full_payload = build_quick_payload（全量版）

python3 << 'PYFIX3'
with open('yoga_position_analyst.py', 'r', encoding='utf-8') as f:
    content = f.read()

# 替换 exec 提取 build_full_payload 的那行，改为本地定义
old_block = 'build_full_payload = _spec["build_full_payload"]'
new_block = '''# build_full_payload: transport 无此函数，复用本地 build_quick_payload 的全量版
def build_full_payload(ts_code: str, code6: str) -> dict:
    """close 模式全量数据包，复用 quick 逻辑 + 补充财务/事件数据"""
    payload = build_quick_payload(ts_code, code6)
    payload["meta"]["mode"] = "full(close)"
    # 补充财务数据
    try:
        fina = _spec["get_fina_indicator"](ts_code)
        if fina:
            f0 = fina[0]
            payload["financials"] = {
                "roe": f0.get("roe"), "roa": f0.get("roa"),
                "gross_margin": f0.get("grossprofit_margin"),
                "net_margin": f0.get("netprofit_margin"),
                "revenue_yoy": f0.get("revenue_yoy"),
                "netprofit_yoy": f0.get("netprofit_yoy"),
            }
    except Exception:
        pass
    # 补充业绩预告
    try:
        fc = _spec["get_forecast"](ts_code)
        if fc:
            payload["events"]["forecast"] = {
                "type": fc[0].get("type"), "summary": fc[0].get("summary", ""),
            }
    except Exception:
        pass
    # 补充龙虎榜
    try:
        tl = _spec["get_top_list"](ts_code, n_days=5)
        if tl:
            payload["top_list"]["appeared_days"] = len(tl)
            payload["top_list"]["latest_dates"] = [r.get("trade_date","") for r in tl[:3]]
    except Exception:
        pass
    return payload'''

if old_block in content:
    content = content.replace(old_block, new_block, 1)
    with open('yoga_position_analyst.py', 'w', encoding='utf-8') as f:
        f.write(content)
    print('  ✅ position_analyst 已修复')
else:
    print('  ⚠️ 未找到匹配文本，可能已修复或结构不同')
PYFIX3

python3 -c "import yoga_position_analyst; print('  ✅ position_analyst 语法OK')" 2>&1


echo ""
echo "===== 全部修复完成，开始验证 ====="
echo ""
echo "--- 验证 panic_dip ---"
timeout 30 python3 jaeger_panic_dip.py 2>&1 | tail -8
echo ""
echo "--- 验证 limit_propagation ---"
timeout 30 python3 jaeger_limit_propagation.py a 2>&1 | tail -8
echo ""
echo "--- 验证 position_analyst ---"
timeout 30 python3 yoga_position_analyst.py 2>&1 | tail -8
echo ""
echo "===== DONE ====="
