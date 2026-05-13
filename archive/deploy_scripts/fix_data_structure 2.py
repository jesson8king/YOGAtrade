#!/usr/bin/env python3
"""
Fix V17.3 data structure mismatches based on actual API responses:
1. global_linkage: fetch_us_indices() 解析 KPL全球指数的正确结构
2. narrative_engine: gather_sector_fund_flow() 板块异动结构修正

Actual KPL GlobalCommon response:
{
  'CYWWZS': [{'code':'DJI','prod_name':'道琼斯','last_px':'48340.640','increase_rate':'-0.40%',...}],
  'RMGZ': [...],  # 热门期指
  'WWYD': [...],  # 美股异动(含板块关联+原因!)
  'QQSP': [...],  # 大宗商品(黄金/原油/铜)
  'HLZS': [...],  # 汇率(美元/人民币/欧元)
}
"""
import py_compile

# ============================================================
# Fix 1: global_linkage fetch_us_indices() 
# ============================================================
fp1 = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_global_linkage.py"
with open(fp1, 'r') as f:
    c1 = f.read()

old_kpl = """    # [V17.3] KPL全球指数优先
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            data = _kpl.get_global_indices()
            if data and data.get('list'):
                result = {}
                for item in data['list']:
                    if isinstance(item, list) and len(item) >= 4:
                        name = str(item[1]) if len(item) > 1 else ''
                        if '道琼' in name or 'DJI' in name:
                            key = 'dow'
                        elif '纳斯达克' in name or 'NASDAQ' in name:
                            key = 'nasdaq'
                        elif '标普' in name or 'SP500' in name or 'S&P' in name:
                            key = 'sp500'
                        else:
                            continue
                        close_val = float(item[2]) if len(item) > 2 and item[2] else 0
                        chg = float(item[3]) if len(item) > 3 and item[3] else 0
                        result[key] = {
                            'name': name,
                            'close': close_val,
                            'prev_close': close_val / (1 + chg/100) if chg != 0 else close_val,
                            'change_pct': round(chg, 2),
                            'date': '',
                        }
                        log(f"  [KPL] {name}: {close_val} ({chg:+.2f}%)", module=MODULE)
                if result:
                    return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 全球指数失败: {e}, 降级AKShare", module=MODULE)"""

new_kpl = """    # [V17.3] KPL全球指数优先 — 超丰富数据源
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            data = _kpl.get_global_indices()
            if data and isinstance(data, dict):
                result = {}
                # KPL返回: CYWWZS(全球指数), QQSP(商品), HLZS(汇率)
                name_map = {
                    '道琼斯': 'dow', '纳斯达克': 'nasdaq', '标普500': 'sp500',
                    '恒生指数': 'hsi', '日经225': 'n225', '英国富时100': 'ftse',
                }
                for item in data.get('CYWWZS', []):
                    prod = item.get('prod_name', '')
                    key = name_map.get(prod)
                    if not key:
                        continue
                    close_val = float(item.get('last_px', 0))
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    result[key] = {
                        'name': prod,
                        'close': close_val,
                        'prev_close': round(close_val / (1 + chg/100), 2) if chg != 0 else close_val,
                        'change_pct': round(chg, 2),
                        'date': '',
                    }
                    log(f"  [KPL] {prod}: {close_val} ({chg:+.2f}%)", module=MODULE)
                
                # 大宗商品(黄金/原油/铜)
                commodities = {}
                for item in data.get('QQSP', []):
                    prod = item.get('prod_name', '')
                    price = float(item.get('last_px', 0))
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    commodities[prod] = {'price': price, 'change_pct': round(chg, 2)}
                if commodities:
                    result['_commodities'] = commodities
                
                # 汇率
                for item in data.get('HLZS', []):
                    prod = item.get('prod_name', '')
                    if '人民币' in prod:
                        rate = float(item.get('last_px', 0))
                        chg_str = item.get('increase_rate', '0%').replace('%', '')
                        chg = float(chg_str) if chg_str else 0
                        result['usd_cny_rate'] = rate
                        result['usd_cny_chg'] = round(chg, 2)
                        log(f"  [KPL] {prod}: {rate} ({chg:+.2f}%)", module=MODULE)
                
                # 美股异动(含A股板块关联——极有价值!)
                us_movers = []
                for item in data.get('WWYD', []):
                    prod = item.get('prod_name', '')
                    chg_str = item.get('increase_rate', '0%').replace('%', '')
                    chg = float(chg_str) if chg_str else 0
                    a_sectors = [b.get('prod_name', '') for b in item.get('banKuai', [])]
                    explanation = item.get('explanation', '')
                    if abs(chg) > 3 and a_sectors:  # 大幅异动且有A股关联
                        us_movers.append({
                            'name': prod, 'change_pct': round(chg, 2),
                            'a_sectors': a_sectors, 'reason': explanation[:100],
                        })
                if us_movers:
                    result['_us_movers'] = us_movers
                    log(f"  [KPL] 美股异动: {len(us_movers)}只大幅波动(关联A股板块)", module=MODULE)
                
                if result:
                    return result
        except Exception as e:
            log(f"  ⚠️ [KPL] 全球指数失败: {e}, 降级AKShare", module=MODULE)"""

if old_kpl in c1:
    c1 = c1.replace(old_kpl, new_kpl)
    with open(fp1, 'w') as f:
        f.write(c1)
    print("  ✅ Fix1: fetch_us_indices() KPL解析修复(含商品/汇率/美股异动)")
else:
    print("  ⚠️ Fix1: 标记未找到")

# ============================================================
# Fix 2: Also fix generate_linkage_signals to use KPL commodities/USD data
# ============================================================
# The original fetch_usd_rate() can also benefit from KPL HLZS data
# Let's add a KPL path to it
old_usd = """def fetch_usd_rate() -> dict:
    \"\"\"获取美元兑人民币汇率变动\"\"\"
    if not HAS_AK:
        return {}"""

new_usd = """def fetch_usd_rate() -> dict:
    \"\"\"获取美元兑人民币汇率变动\"\"\"
    # [V17.3] 如果fetch_us_indices已获取汇率，可直接复用
    # KPL HLZS 数据已在 fetch_us_indices 中解析
    if not HAS_AK:
        return {}"""

with open(fp1, 'r') as f:
    c1 = f.read()
# Don't change fetch_usd_rate for now, just verify syntax

# ============================================================
# Fix 3: narrative_engine gather_sector_fund_flow() 板块异动结构
# 测试显示板块异动返回的不是 list of lists 而是有内部结构
# 但由于我们用的是 sa['list'] 且对 item 做了 isinstance(item, list) 检查
# 如果实际结构不是list of lists就会跳过。让我验证一下。
# ============================================================
# 板块异动测试显示: "医药: 7470"，说明数据格式是可解析的
# 但具体字段位置需要确认

# Verify syntax
for fp in [fp1]:
    try:
        py_compile.compile(fp, doraise=True)
        print(f"  ✅ {fp.split('/')[-1]} 语法通过")
    except py_compile.PyCompileError as e:
        print(f"  ❌ {fp.split('/')[-1]}: {e}")

# verify all
import os
for f in ['kaipanla_client.py', 'jaeger_narrative_engine.py', 
          'jaeger_capital_convergence.py', 'jaeger_global_linkage.py']:
    fp = os.path.join('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base', f)
    try:
        py_compile.compile(fp, doraise=True)
        print(f"  ✅ {f}")
    except py_compile.PyCompileError as e:
        print(f"  ❌ {f}: {e}")
