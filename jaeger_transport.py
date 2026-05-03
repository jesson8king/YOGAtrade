#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
jaeger_transport.py  —  YOGA V8 股票数据快查工具
用法:
  python3 jaeger_transport.py 300265            # 综合报告（默认）
  python3 jaeger_transport.py 300265 fin        # 财务深度
  python3 jaeger_transport.py 300265 flow       # 资金流专项
  python3 jaeger_transport.py 300265 tech       # 技术面专项
  python3 jaeger_transport.py 300265 brief      # 一行摘要
  数据来源: relay_server :5088（Tushare Pro 中转）
建议在 18:00 之后运行，所有接口已更新完毕。
"""

import sys, os, json, datetime, time, requests, math

# ─────────────────────────────────────────────
# 路径 & 配置
# ─────────────────────────────────────────────
BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import RELAY_URL, RELAY_SECRET
    CORE_OK = True
except ImportError:
    RELAY_URL    = "http://127.0.0.1:5088"
    RELAY_SECRET = ""
    CORE_OK = False

TIMEOUT = 20   # relay 请求超时秒数

# ─────────────────────────────────────────────
# 格式化工具
# ─────────────────────────────────────────────
def separator(title="", width=60):
    if not title:
        return "─" * width
    pad = (width - len(title) - 2) // 2
    return "─" * pad + f" {title} " + "─" * (width - pad - len(title) - 2)

def fmt_num(val, unit="", decimals=2):
    """将数字格式化为带单位的字符串，自动换算亿/万"""
    if val is None or val == "" or val != val:   # None / NaN
        return "N/A"
    try:
        v = float(val)
    except (ValueError, TypeError):
        return str(val)

    if unit == "元" or unit == "":
        if abs(v) >= 1e8:
            return f"{v/1e8:.{decimals}f}亿{unit}"
        elif abs(v) >= 1e4:
            return f"{v/1e4:.{decimals}f}万{unit}"
        else:
            return f"{v:.{decimals}f}{unit}"
    elif unit == "万":
        if abs(v) >= 1e4:
            return f"{v/1e4:.{decimals}f}亿"
        else:
            return f"{v:.{decimals}f}万"
    elif unit == "手":
        return f"{v:.{decimals}f}手"
    elif unit == "%":
        return f"{v:.{decimals}f}%"
    else:
        return f"{v:.{decimals}f}{unit}"

def compute_technicals(daily_rows):
    """从日K线列表计算常用技术指标"""
    if not daily_rows:
        return {}

    closes = []
    vols   = []
    for row in daily_rows:
        try:
            closes.append(float(row.get("close", 0) or 0))
            vols.append(float(row.get("vol", 0) or 0))
        except Exception:
            pass

    def ma(lst, n):
        if len(lst) < n:
            return None
        return round(sum(lst[:n]) / n, 3)

    result = {}
    result["ma5"]  = ma(closes, 5)
    result["ma10"] = ma(closes, 10)
    result["ma20"] = ma(closes, 20)
    result["ma60"] = ma(closes, 60)

    # 均线排列
    m5, m10, m20, m60 = result["ma5"], result["ma10"], result["ma20"], result["ma60"]
    if all(v is not None for v in [m5, m10, m20]):
        if m5 > m10 > m20:
            result["ma_trend"] = "多头排列📈"
        elif m5 < m10 < m20:
            result["ma_trend"] = "空头排列📉"
        else:
            result["ma_trend"] = "纠缠震荡"
    else:
        result["ma_trend"] = "数据不足"

    # 量比（今日量 / 近5日均量）
    if len(vols) >= 5 and vols[0] > 0:
        avg5_vol = sum(vols[1:6]) / min(5, len(vols) - 1) if len(vols) > 1 else vols[0]
        result["vol_ratio"] = round(vols[0] / avg5_vol, 2) if avg5_vol > 0 else "N/A"
    else:
        result["vol_ratio"] = "N/A"

    # 5日涨幅
    if len(closes) >= 5 and closes[4] > 0:
        result["pct_5d"] = round((closes[0] / closes[4] - 1) * 100, 2)
    else:
        result["pct_5d"] = "N/A"

    # 振幅（最近5日 high/low）
    highs = [float(r.get("high", 0) or 0) for r in daily_rows[:5]]
    lows  = [float(r.get("low",  0) or 0) for r in daily_rows[:5]]
    if highs and lows and min(lows) > 0:
        result["amplitude"] = round((max(highs) - min(lows)) / min(lows) * 100, 2)
    else:
        result["amplitude"] = "N/A"

    # 距近期高点（20日）
    highs20 = [float(r.get("high", 0) or 0) for r in daily_rows[:20]]
    if highs20 and closes and closes[0] > 0:
        peak = max(highs20)
        result["dist_from_high_pct"] = round((closes[0] / peak - 1) * 100, 2)
    else:
        result["dist_from_high_pct"] = "N/A"

    # ATR(14) — Wilder 平滑法
    all_highs = [float(r.get("high",  0) or 0) for r in daily_rows]
    all_lows  = [float(r.get("low",   0) or 0) for r in daily_rows]
    all_close = [float(r.get("close", 0) or 0) for r in daily_rows]
    if len(all_close) >= 15:
        trs = []
        for i in range(len(all_close) - 1):
            h, l, pc = all_highs[i], all_lows[i], all_close[i + 1]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)
        # 初始 ATR = 前14个 TR 的简单均值
        atr_val = sum(trs[-14:]) / 14
        # Wilder 平滑：对更早的数据继续迭代（若数据足够）
        for tr in reversed(trs[:-14]):
            atr_val = (atr_val * 13 + tr) / 14
        result["atr"] = round(atr_val, 3)
    else:
        result["atr"] = "N/A"

    return result

# ─────────────────────────────────────────────
# 底层请求
# ─────────────────────────────────────────────
def _post(endpoint, payload, timeout=TIMEOUT):
    headers = {"X-Auth-Token": RELAY_SECRET, "Content-Type": "application/json"}
    r = requests.post(f"{RELAY_URL}{endpoint}", json=payload, headers=headers, timeout=timeout)
    r.raise_for_status()
    # relay 透传 tushare 的 NaN/Infinity，标准 JSON 不合法，先替换再解析
    text = r.text.replace(": NaN", ": null").replace(":NaN", ":null") \
                 .replace(": Infinity", ": null").replace(":Infinity", ":null") \
                 .replace(": -Infinity", ": null").replace(":-Infinity", ":null")
    return __import__("json").loads(text)

def tushare(api_name, params, fields="", timeout=TIMEOUT):
    p = {"api_name": api_name, "params": params}
    if fields:
        p["fields"] = fields
    result = _post("/api/tushare", p, timeout=timeout)
    if "error" in result:
        raise ValueError(f"{api_name}: {result['error']}")
    return result.get("data", [])

def snapshot(code6):
    resp  = _post("/api/snapshot/batch", {"codes": [code6]})
    items = resp.get("data", [])
    return items[0] if items else {}

def fundflow(code6):
    resp  = _post("/api/fundflow/batch", {"codes": [code6]})
    items = resp.get("data", [])
    return items[0] if items else {}

def recent_trade_dates(n=5):
    dates, d = [], datetime.date.today()
    while len(dates) < n:
        if d.weekday() < 5:
            dates.append(d.strftime("%Y%m%d"))
        d -= datetime.timedelta(days=1)
    return dates

# ─────────────────────────────────────────────
# 各维度数据抓取（独立 try，互不阻断）
# ─────────────────────────────────────────────
def _safe(fn, *args, default=None, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        print(f"  ⚠️  {fn.__name__} 失败: {e}")
        return default if default is not None else []

def get_daily(ts_code, n=20):
    return _safe(tushare, "daily", {"ts_code": ts_code, "limit": n},
                 fields="trade_date,open,high,low,close,vol,amount,pct_chg", default=[])

def get_daily_basic(ts_code, n=5):
    return _safe(tushare, "daily_basic", {"ts_code": ts_code, "limit": n},
                 fields="trade_date,pe_ttm,pb,ps_ttm,turnover_rate,volume_ratio,circ_mv,total_mv,free_share", default=[])

def get_moneyflow(ts_code, days=10):
    return _safe(tushare, "moneyflow", {"ts_code": ts_code, "limit": days}, default=[])

def get_fina_indicator(ts_code):
    return _safe(tushare, "fina_indicator", {"ts_code": ts_code, "limit": 4},
                 fields="end_date,roe,roe_dt,grossprofit_margin,netprofit_margin,"
                        "debt_to_assets,current_ratio,quick_ratio,op_yoy,ebt_yoy", default=[])

def get_income(ts_code):
    return _safe(tushare, "income", {"ts_code": ts_code, "limit": 4},
                 fields="end_date,total_revenue,n_income_attr_p,revenue_yoy,np_yoy", default=[])

def get_cashflow(ts_code):
    return _safe(tushare, "cashflow", {"ts_code": ts_code, "limit": 4},
                 fields="end_date,n_cashflow_act,free_cashflow,n_cashflow_inv_act", default=[])

def get_forecast(ts_code):
    return _safe(tushare, "forecast", {"ts_code": ts_code, "limit": 1}, default=[])

def get_express(ts_code):
    return _safe(tushare, "express", {"ts_code": ts_code, "limit": 1},
                 fields="end_date,revenue,n_income,yoy_net_profit,diluted_eps,diluted_roe", default=[])

def get_top_list(ts_code, n_days=5):
    results = []
    for trade_date in recent_trade_dates(n_days):
        try:
            data = tushare("top_list", {"trade_date": trade_date, "ts_code": ts_code})
            if data:
                for row in data:
                    row["_date"] = trade_date
                results.extend(data)
        except Exception:
            pass
    return results

def get_top_inst(ts_code, n_days=3):
    results = []
    for trade_date in recent_trade_dates(n_days):
        try:
            data = tushare("top_inst", {"trade_date": trade_date, "ts_code": ts_code},
                           fields="trade_date,ts_code,exalter,buy,sell,net_buy,side")
            if data:
                results.extend(data)
        except Exception:
            pass
    return results

def get_margin(ts_code, n=5):
    return _safe(tushare, "margin_detail", {"ts_code": ts_code, "limit": n},
                 fields="trade_date,rzye,rzmre,rzche,rqye,rqmcl,rzrqye", default=[])

# ─────────────────────────────────────────────
# 报告模式
# ─────────────────────────────────────────────
def report_full(ts_code, code6):
    print(separator(f" {ts_code} 综合报告 "))
    print(f"生成时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

    snap = _safe(snapshot, code6, default={})
    ff   = _safe(fundflow, code6, default={})
    print(separator("实时行情"))
    if snap:
        name    = snap.get("name", code6)
        price   = snap.get("price", "N/A")
        pct_chg = snap.get("pct_chg", "N/A")
        high    = snap.get("high", "N/A")
        low     = snap.get("low", "N/A")
        vol     = snap.get("volume", snap.get("vol", "N/A"))
        print(f"  {name}  现价:{price}  涨跌:{pct_chg}%  高:{high}  低:{low}")
        if vol != "N/A":
            try:
                print(f"  成交量: {float(vol)/10000:.1f}万手")
            except Exception:
                pass
    if ff:
        try:
            print(f"  实时主力净流入: {float(ff.get('main_net',0))/1e8:.2f}亿")
        except Exception:
            pass
    print()

    val_list = get_daily_basic(ts_code, n=1)
    print(separator("估值"))
    if val_list:
        v = val_list[0]
        print(f"  PE(TTM):{v.get('pe_ttm','N/A')}  PB:{v.get('pb','N/A')}  PS:{v.get('ps_ttm','N/A')}")
        print(f"  换手率:{v.get('turnover_rate','N/A')}%  量比:{v.get('volume_ratio','N/A')}")
    print()

    mf = get_moneyflow(ts_code, days=5)
    print(separator("资金流（近5日）"))
    if mf:
        for row in mf:
            net  = row.get("net_mf_amount", 0) or 0
            date = row.get("trade_date", "")
            icon = "📈" if net > 0 else "📉"
            elg_net = (row.get("buy_elg_amount", 0) or 0) - (row.get("sell_elg_amount", 0) or 0)
            print(f"  {icon} {date}  主力净:{fmt_num(net,'元')}  超大单净:{fmt_num(elg_net,'元')}")
        print(f"  ── 5日合计净流入: {fmt_num(sum((r.get('net_mf_amount',0) or 0) for r in mf),'元')}")
    print()

    daily = get_daily(ts_code, n=5)
    print(separator("近5日K线"))
    if daily:
        for row in daily:
            pct  = row.get("pct_chg", 0)
            icon = "🔴" if float(pct or 0) > 0 else "🟢"
            print(f"  {icon} {row.get('trade_date','')}  "
                  f"开:{row.get('open','')}  收:{row.get('close','')}  "
                  f"涨:{pct}%  量:{fmt_num(row.get('vol',0),'手',0)}")
    print()

    fc_list = get_forecast(ts_code)
    print(separator("业绩预告"))
    if fc_list:
        fc = fc_list[0]
        icon = "🚨" if any(k in fc.get("type","") for k in ["减","亏","续亏"]) else "📢"
        print(f"  {icon} 类型:{fc.get('type','')}  {fc.get('summary','')}")
        print(f"     净利变动:{fc.get('p_change_min','N/A')}%~{fc.get('p_change_max','N/A')}%  "
              f"报告期:{fc.get('end_date','')}  公告:{fc.get('ann_date','')}")
        if fc.get("change_reason"):
            print(f"     原因:{fc.get('change_reason','')[:80]}")
    else:
        print("  暂无业绩预告")
    print()

    top = get_top_list(ts_code, n_days=5)
    print(separator("龙虎榜（近5日）"))
    if top:
        for row in top:
            print(f"  ⚡ {row.get('_date','')}  {row.get('reason','')}  "
                  f"净买入:{fmt_num(row.get('net_buy',''),'元')}")
    else:
        print("  近5日未上龙虎榜")
    print()
    print(separator())
    print(f"数据来源: Tushare Pro via Relay {RELAY_URL}")
    print(separator())

def report_fin(ts_code):
    print(separator(f" {ts_code} 财务深度 "))
    fina = get_fina_indicator(ts_code)
    print(separator("核心财务指标（近4期）"))
    if fina:
        print(f"  {'期末':>10}  {'ROE':>6}  {'ROE摊薄':>8}  {'毛利率':>6}  {'净利率':>6}  {'资产负债':>8}")
        print("  " + "─"*56)
        for row in fina:
            print(f"  {row.get('end_date',''):>10}  "
                  f"{fmt_num(row.get('roe'), '%', 2):>6}  "
                  f"{fmt_num(row.get('roe_dt'), '%', 2):>8}  "
                  f"{fmt_num(row.get('grossprofit_margin'), '%', 2):>6}  "
                  f"{fmt_num(row.get('netprofit_margin'), '%', 2):>6}  "
                  f"{fmt_num(row.get('debt_to_assets'), '%', 2):>8}")
    print()
    income = get_income(ts_code)
    print(separator("营收 & 净利润"))
    if income:
        print(f"  {'期末':>10}  {'营收':>12}  {'净利润':>12}  {'营收YoY':>8}  {'净利YoY':>8}")
        print("  " + "─"*56)
        for row in income:
            print(f"  {row.get('end_date',''):>10}  "
                  f"{fmt_num(row.get('total_revenue')):>12}  "
                  f"{fmt_num(row.get('n_income_attr_p')):>12}  "
                  f"{fmt_num(row.get('revenue_yoy'), '%', 1):>8}  "
                  f"{fmt_num(row.get('np_yoy'), '%', 1):>8}")
    print()
    cf = get_cashflow(ts_code)
    print(separator("现金流"))
    if cf:
        print(f"  {'期末':>10}  {'经营现金流':>14}  {'自由现金流':>14}  {'投资现金流':>14}")
        print("  " + "─"*56)
        for row in cf:
            print(f"  {row.get('end_date',''):>10}  "
                  f"{fmt_num(row.get('n_cashflow_act')):>14}  "
                  f"{fmt_num(row.get('free_cashflow')):>14}  "
                  f"{fmt_num(row.get('n_cashflow_inv_act')):>14}")
    print()
    mg = get_margin(ts_code, n=5)
    print(separator("融资融券（近5日）"))
    if mg:
        print(f"  {'日期':>10}  {'融资余额':>12}  {'融资买入':>12}  {'融资偿还':>12}  {'融券余额':>10}")
        print("  " + "─"*56)
        for row in mg:
            print(f"  {row.get('trade_date',''):>10}  "
                  f"{fmt_num(row.get('rzye')):>12}  "
                  f"{fmt_num(row.get('rzmre')):>12}  "
                  f"{fmt_num(row.get('rzche')):>12}  "
                  f"{fmt_num(row.get('rqye')):>10}")
    print()
    print(separator())

def report_flow(ts_code, code6):
    print(separator(f" {ts_code} 资金流专项 "))
    ff = _safe(fundflow, code6, default={})
    if ff:
        print(f"\n实时主力净流入: {fmt_num(ff.get('main_net'), '元')}  "
              f"{'真实数据' if not ff.get('estimated') else '预估数据'}")
    print()
    mf = get_moneyflow(ts_code, days=10)
    print(separator("近10日资金流明细"))
    if mf:
        header = f"  {'日期':>10}  {'超大单净':>12}  {'大单净':>12}  {'中单净':>10}  {'小单净':>10}  {'主力净合计':>12}"
        print(header)
        print("  " + "─"*66)
        for row in mf:
            elg_net = (row.get("buy_elg_amount",0) or 0) - (row.get("sell_elg_amount",0) or 0)
            lg_net  = (row.get("buy_lg_amount",0)  or 0) - (row.get("sell_lg_amount",0)  or 0)
            md_net  = (row.get("buy_md_amount",0)  or 0) - (row.get("sell_md_amount",0)  or 0)
            sm_net  = (row.get("buy_sm_amount",0)  or 0) - (row.get("sell_sm_amount",0)  or 0)
            total   = row.get("net_mf_amount",0) or 0
            icon    = "📈" if total > 0 else "📉"
            print(f"  {icon}{row.get('trade_date',''):>10}  "
                  f"{fmt_num(elg_net,'万',0):>12}  {fmt_num(lg_net,'万',0):>12}  "
                  f"{fmt_num(md_net,'万',0):>10}  {fmt_num(sm_net,'万',0):>10}  "
                  f"{fmt_num(total,'万',0):>12}")
    print()
    print(separator())

def report_tech(ts_code, code6):
    print(separator(f" {ts_code} 技术面 "))
    snap = _safe(snapshot, code6, default={})
    if snap:
        print(f"\n  现价:{snap.get('price')}  今日涨跌:{snap.get('pct_chg')}%")
    print()
    daily = get_daily(ts_code, n=60)
    tech  = compute_technicals(daily)
    print(separator("均线 & 技术指标"))
    print(f"  MA5={tech.get('ma5','')}  MA10={tech.get('ma10','')}  "
          f"MA20={tech.get('ma20','')}  MA60={tech.get('ma60','')}")
    print(f"  均线状态:{tech.get('ma_trend','')}  量比:{tech.get('vol_ratio','')}x  "
          f"5日涨幅:{tech.get('pct_5d','')}%")
    print(f"  振幅:{tech.get('amplitude','')}%  距近高:{tech.get('dist_from_high_pct','')}%")
    print()
    print(separator("近10日K线"))
    if daily:
        print(f"  {'日期':>10}  {'开':>7}  {'高':>7}  {'低':>7}  {'收':>7}  {'涨跌%':>6}  {'量(万手)':>10}")
        print("  " + "─"*60)
        for row in daily[:10]:
            pct   = float(row.get("pct_chg", 0) or 0)
            icon  = "🔴" if pct > 0 else "🟢"
            vol_w = float(row.get("vol", 0) or 0) / 10000
            print(f"  {icon}{row.get('trade_date',''):>10}  "
                  f"{row.get('open',''):>7}  {row.get('high',''):>7}  "
                  f"{row.get('low',''):>7}  {row.get('close',''):>7}  "
                  f"{pct:>6.2f}%  {vol_w:>10.1f}")
    print()
    val = get_daily_basic(ts_code, n=5)
    print(separator("估值趋势（近5日）"))
    if val:
        print(f"  {'日期':>10}  {'PE(TTM)':>9}  {'PB':>6}  {'换手率':>7}  {'量比':>6}")
        print("  " + "─"*44)
        for row in val:
            print(f"  {row.get('trade_date',''):>10}  "
                  f"{fmt_num(row.get('pe_ttm'),'',1):>9}  "
                  f"{fmt_num(row.get('pb'),'',2):>6}  "
                  f"{fmt_num(row.get('turnover_rate'),'%',2):>7}  "
                  f"{fmt_num(row.get('volume_ratio'),'',2):>6}")
    print()
    print(separator())

def report_brief(ts_code, code6):
    snap = _safe(snapshot, code6, default={})
    mf   = get_moneyflow(ts_code, days=1)
    val  = get_daily_basic(ts_code, n=1)
    name  = snap.get("name", code6)
    price = snap.get("price", "N/A")
    pct   = snap.get("pct_chg", "N/A")
    pe    = val[0].get("pe_ttm", "N/A") if val else "N/A"
    net   = "N/A"
    if mf:
        net = fmt_num(mf[0].get("net_mf_amount", 0), "万", 0)
    print(f"{name}|{ts_code}|{price}|{pct}%|PE={pe}|主力净={net}")


# ─────────────────────────────────────────────
# EXEC 模式：YOGA-EXEC 威科夫复盘报告（追加到 report_brief 之后）
# 用法: python3 jaeger_transport.py 300265 exec
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# 入口
# ─────────────────────────────────────────────
def main():
    if len(sys.argv) < 2:
        print("用法: python3 jaeger_transport.py <代码> [full|fin|flow|tech|brief]")
        sys.exit(1)

    raw_code = sys.argv[1].strip()
    mode     = sys.argv[2].lower() if len(sys.argv) > 2 else "full"

    if "." in raw_code:
        ts_code = raw_code.upper()
        code6   = raw_code.split(".")[0]
    else:
        code6   = raw_code
        suffix  = ".SZ" if raw_code.startswith(("0", "3")) else ".SH"
        ts_code = raw_code + suffix

    dispatch = {
        "full":  lambda: report_full(ts_code, code6),
        "fin":   lambda: report_fin(ts_code),
        "flow":  lambda: report_flow(ts_code, code6),
        "tech":  lambda: report_tech(ts_code, code6),
        "brief": lambda: report_brief(ts_code, code6),
    }

    fn = dispatch.get(mode)
    if fn is None:
        print(f"未知模式: {mode}，可选: full / fin / flow / tech / brief / exec")
        sys.exit(1)
    fn()

if __name__ == "__main__":
    main()
