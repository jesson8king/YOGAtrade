#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yoga_position_analyst.py  —  YOGA 持仓分析模块 V9（威科夫增强版）
每日两次运行：
  python3 yoga_position_analyst.py open   # 08:45 盘前摘要
  python3 yoga_position_analyst.py close  # 18:00 收盘复盘（全量数据）

升级内容 V9：
  - 修复 build_ai_prompt 循环引用 bug
  - 日K扩展至30天 OHLCV（close 模式）
  - AI 角色设定为威科夫结构分析师
  - 新增量价分析层：四阶段判断（吸筹/拉升/派发/下跌）
  - 注入持仓成本浮盈、止损目标
  - open 模式仍用快速 5 日 K 线（速度优先）
  - close 模式全量（18:00后运行）
"""

import sys, os, json, time, datetime, requests, logging

BASE_PATH = os.environ.get("YOGA_BASE_PATH", "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base")
sys.path.insert(0, BASE_PATH)

# ── 复用 transport 的所有数据层函数 ──────────────────────────────
# transport 脚本必须与本脚本在同一目录
_transport_path = os.path.join(BASE_PATH, "jaeger_transport.py")
_spec = {}
with open(_transport_path, "r", encoding="utf-8") as _f:
    exec(compile(_f.read(), _transport_path, "exec"), _spec)

# build_full_payload: transport 无此函数，复用本地 build_quick_payload 的全量版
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
    # ── 补充完整30日 OHLCV（close 模式核心增强）──
    try:
        daily_30 = _spec["get_daily"](ts_code, n=30)
        def _fv2(r, k, default=0.0):
            v = r.get(k)
            try: return float(v) if v is not None else default
            except: return default
        klines_30d = [
            {"date": r.get("trade_date",""),
             "open": _fv2(r,"open"), "high": _fv2(r,"high"),
             "low":  _fv2(r,"low"),  "close": _fv2(r,"close"),
             "vol_万手": round(_fv2(r,"vol")/10000, 1),
             "pct": _fv2(r,"pct_chg")}
            for r in daily_30
        ]
        payload["price"]["klines_30d"] = klines_30d
        # 同步更新 recent_klines 为最近5日
        payload["price"]["recent_klines"] = klines_30d[:5]
    except Exception:
        pass
    return payload
compute_technicals = _spec["compute_technicals"]
RELAY_URL          = _spec.get("RELAY_URL", "http://49.235.122.74:5088")
RELAY_SECRET       = _spec.get("RELAY_SECRET", "jaeger_secret_2025")
INTEL_PATH         = _spec.get("INTEL_PATH", os.path.join(BASE_PATH, "intel"))

# ── 核心依赖 ─────────────────────────────────────────────────────
try:
    from jaeger_core import call_ai_chain, safe_json_save, push_wechat, log, log_error
    CORE_OK = True
except ImportError:
    CORE_OK = False
    def call_ai_chain(prompt, module=""):
        try:
            from jaeger_core import CFG
            import dashscope
            dashscope.api_key = CFG.QWEN_API_KEY
            from dashscope import Generation
            resp = Generation.call(
                model="qwen-max",
                messages=[{"role": "user", "content": prompt}],
                result_format="message", timeout=30
            )
            return resp.output.choices[0].message.content.strip()
        except Exception as e:
            return f"（AI暂时不可用: {e}）"
    def safe_json_save(fpath, data, **kw):
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    def push_wechat(title, content, **kw):
        try:
            from jaeger_core import CFG
            url = f"https://sctapi.ftqq.com/{CFG.WECHAT_SCT_KEY}.send"
            requests.post(url, data={"title": title, "desp": content}, timeout=10)
        except Exception as e:
            print(f"微信推送失败: {e}")
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, exc=None, **kw): log(f"❌ {msg}" + (f": {exc}" if exc else ""))

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][Analyst] %(message)s", datefmt="%H:%M:%S")
logger = logging.getLogger("analyst")

MODE = sys.argv[1].lower() if len(sys.argv) > 1 else "close"   # open | close

# ── 持仓文件路径 ──────────────────────────────────────────────────
HOLDINGS_CANDIDATES = [
    os.path.join(BASE_PATH, "track", "positions.json"),
    os.path.join(BASE_PATH, "holdings.json"),
    os.path.join(BASE_PATH, "sentinel_positions.json"),
    os.path.join(BASE_PATH, "positions.json"),
    os.path.join(BASE_PATH, "jaeger_positions.json"),
]

# ── open 模式下跳过的慢接口：使用轻量版数据包 ──────────────────────
QUICK_ONLY_FIELDS = {
    # 只保留快速接口字段，其余置为空
    "financials": {},
    "events": {"forecast": {}, "express": {}, "next_disclosure": ""},
    "top_list": {"appeared_days": 0, "latest_dates": [], "reasons": [], "net_inst_buy_亿": 0},
}

def build_quick_payload(ts_code: str, code6: str) -> dict:
    """open 模式：只调快速接口（行情+估值+资金流），约5~8秒"""
    log(f"⚡ 快速数据包(open模式): {ts_code}")
    today_str = datetime.date.today().strftime("%Y%m%d")

    daily  = _spec["get_daily"](ts_code, n=30)
    daily_basic = _spec["get_daily_basic"](ts_code, n=5)
    snap   = _spec["_safe"](_spec["snapshot"], code6, default={})
    ff     = _spec["_safe"](_spec["fundflow"], code6, default={})
    mf     = _spec["get_moneyflow"](ts_code, days=5)
    margin = _spec["get_margin"](ts_code, n=5)
    tech   = compute_technicals(daily)

    def _fv(r, *keys, default=0.0):
        for k in keys:
            v = r.get(k)
            if v is not None:
                try: return float(v)
                except Exception: pass
        return default

    val0 = daily_basic[0] if daily_basic else {}
    mg0  = margin[0] if margin else {}

    mf_days = []
    nets5 = []
    for r in mf[:5]:
        elg_net  = (_fv(r,"buy_elg_amount") - _fv(r,"sell_elg_amount")) / 1e8
        main_net = _fv(r,"net_mf_amount") / 1e8
        mf_days.append({"date": r.get("trade_date",""),
                         "elg_net_亿": round(elg_net, 4),
                         "main_net_亿": round(main_net, 4),
                         "lg_net_亿": 0, "md_net_亿": 0, "sm_net_亿": 0})
        nets5.append(main_net)

    pos5 = sum(1 for n in nets5 if n > 0)
    neg5 = sum(1 for n in nets5 if n < 0)
    if neg5 == len(nets5):   flow_trend = "连续流出"
    elif pos5 == len(nets5): flow_trend = "连续流入"
    elif neg5 >= 3:          flow_trend = "偏空流出"
    elif pos5 >= 3:          flow_trend = "偏多流入"
    else:                    flow_trend = "多空交替"

    margin_trend = "数据不足"
    if len(margin) >= 2:
        rzye_new = _fv(margin[0], "rzye")
        rzye_old = _fv(margin[-1], "rzye")
        if rzye_new > rzye_old * 1.01:   margin_trend = "增加"
        elif rzye_new < rzye_old * 0.99: margin_trend = "减少"
        else:                            margin_trend = "平稳"

    return {
        "meta": {
            "ts_code": ts_code, "code6": code6,
            "name": snap.get("name", code6),
            "analysis_date": today_str,
            "built_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "quick(open)",
        },
        "price": {
            "close": _fv(snap, "price"), "pct_chg": _fv(snap, "pct_chg"),
            "high": _fv(snap, "high"),   "low": _fv(snap, "low"),
            **tech,
            "recent_klines": [
                {"date": r.get("trade_date",""), "open": _fv(r,"open"), "high": _fv(r,"high"),
                 "low": _fv(r,"low"), "close": _fv(r,"close"),
                 "vol_万手": round(_fv(r,"vol")/10000, 1), "pct": _fv(r,"pct_chg")}
                for r in daily[:5]   # open 模式：5 日快速
            ],
            "klines_30d": [],        # open 模式：不拉取（节省时间）
        },
        "valuation": {
            "pe_ttm": _fv(val0,"pe_ttm"), "pb": _fv(val0,"pb"),
            "ps_ttm": _fv(val0,"ps_ttm"),
            "circ_mv_亿": round(_fv(val0,"circ_mv")/1e4, 2),
            "turnover_rate": _fv(val0,"turnover_rate"),
            "volume_ratio": _fv(val0,"volume_ratio"),
        },
        "fund_flow": {
            "tencent_main_net_亿": round(_fv(ff,"main_net")/1e8, 4) if ff else None,
            "tencent_estimated": ff.get("estimated", True),
            "tushare_10d": mf_days,
            "main_net_5d_total_亿": round(sum(nets5), 4),
            "flow_trend": flow_trend,
            "elg_net_5d_亿": round(sum(d["elg_net_亿"] for d in mf_days), 4),
        },
        "margin": {
            "rzye_亿": round(_fv(mg0,"rzye")/1e8, 4),
            "margin_trend": margin_trend, "detail": [],
        },
        "financials": {},
        "events": {"forecast": {}, "express": {}, "next_disclosure": ""},
        "top_list": {"appeared_days": 0, "latest_dates": [], "reasons": [], "net_inst_buy_亿": 0},
        "market_context": {},
    }

# ── 持仓加载 ─────────────────────────────────────────────────────
def load_holdings() -> list:
    for path in HOLDINGS_CANDIDATES:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list) and raw:
                return raw
            if isinstance(raw, dict) and raw:
                # {ts_code: info} 格式
                result = []
                for ts_code, info in raw.items():
                    if isinstance(ts_code, str) and "." in ts_code:
                        entry = {"ts_code": ts_code}
                        if isinstance(info, dict):
                            entry.update(info)
                        result.append(entry)
                if result:
                    return result
        except Exception as e:
            logger.warning(f"读取 {path} 失败: {e}")
    logger.warning("未找到任何持仓文件")
    return []

# ── 威科夫四阶段判断辅助函数 ──────────────────────────────────────
def _wyckoff_phase(klines: list, ma5: float, ma10: float, ma20: float) -> str:
    """根据价格位置+量能结构粗判威科夫阶段"""
    if not klines or len(klines) < 5:
        return "数据不足"
    closes = [k["close"] for k in klines]
    vols   = [k["vol_万手"] for k in klines]
    latest = closes[0]
    # 价格相对均线位置
    above20 = latest > ma20 if ma20 else False
    above10 = latest > ma10 if ma10 else False
    # 量能趋势：近5日量能是否递增
    recent_vols = vols[:5]
    vol_inc = sum(1 for i in range(len(recent_vols)-1)
                  if recent_vols[i] > recent_vols[i+1]) >= 3
    # 简单阶段判断
    if not above20 and not above10:
        return "疑似下跌/吸筹阶段（价格在均线下方，需观察缩量止跌信号）"
    elif above20 and vol_inc:
        return "疑似拉升阶段（价格突破均线+放量，关注突破真实性）"
    elif above20 and not vol_inc:
        return "疑似派发/高位横盘阶段（价格高位但量能萎缩，谨防派发）"
    else:
        return "疑似过渡/蓄势阶段（中位整理，等待方向确认）"


def _kline_summary(klines_30d: list) -> str:
    """生成30日K线文字摘要（给AI读）"""
    if not klines_30d:
        return ""
    lines = []
    # 近5日明细
    lines.append("近5日K线（最新→旧）:")
    for k in klines_30d[:5]:
        vol_str = f"{k.get('vol_万手', 0):.1f}万手"
        pct_str = f"{k.get('pct', 0):+.2f}%"
        lines.append(
            f"  {k['date']} O{k['open']:.2f} H{k['high']:.2f} "
            f"L{k['low']:.2f} C{k['close']:.2f} 量{vol_str} {pct_str}"
        )
    # 30日区间统计
    closes  = [k["close"] for k in klines_30d]
    highs   = [k["high"] for k in klines_30d]
    lows    = [k["low"] for k in klines_30d]
    vols    = [k["vol_万手"] for k in klines_30d]
    h30 = max(highs); l30 = min(lows)
    avg_vol = sum(vols)/len(vols) if vols else 0
    pct_30d = (closes[0]-closes[-1])/closes[-1]*100 if closes[-1] else 0
    lines.append(f"30日区间: 最高{h30:.2f} 最低{l30:.2f} | 30日涨跌:{pct_30d:+.1f}% | 日均量{avg_vol:.1f}万手")
    return "\n".join(lines)


# ── 提示词构建（V9 威科夫增强版，无循环引用）─────────────────────
def build_prompt_with_scene(payload: dict, mode: str) -> str:
    """直接构建完整的威科夫分析提示词，不依赖任何旧版 build_ai_prompt"""
    meta = payload.get("meta", {})
    pr   = payload.get("price", {})
    val  = payload.get("valuation", {})
    ff   = payload.get("fund_flow", {})
    mg   = payload.get("margin", {})
    fi   = payload.get("financials", {})
    ev   = payload.get("events", {})
    tl   = payload.get("top_list", {})
    hld  = payload.get("holding", {})     # 持仓成本信息（见 analyze_stock 注入）

    name    = meta.get("name", meta.get("ts_code", ""))
    ts_code = meta.get("ts_code", "")
    date    = meta.get("analysis_date", "")

    # 场景标头
    if mode == "open":
        scene = "【盘前决策】今日尚未开盘，重点判断今日方向和关键入场/止损价位。"
    else:
        scene = "【收盘复盘】今日收盘完毕，数据完整，请做全面持仓评估和次日计划。"

    # ── 1. 行情基本面 ──
    price       = pr.get("close", 0)
    pct_chg     = pr.get("pct_chg", 0)
    vol_ratio   = pr.get("vol_ratio", pr.get("volume_ratio", ""))
    ma5         = float(pr.get("ma5", 0) or 0)
    ma10        = float(pr.get("ma10", 0) or 0)
    ma20        = float(pr.get("ma20", 0) or 0)
    ma_trend    = pr.get("ma_trend", "")
    pct_5d      = pr.get("pct_5d", "")

    # ── 2. 持仓成本层 ──
    pos_section = ""
    if hld:
        cost  = float(hld.get("cost", 0) or 0)
        qty   = hld.get("qty", "")
        sl    = hld.get("stop_loss", "")
        tgt   = hld.get("target", "")
        days_held = hld.get("days_held", "")
        if cost and price:
            pnl_pct = (price - cost) / cost * 100
            pnl_icon = "🟢" if pnl_pct > 0 else "🔴"
            # 距止损/目标的空间
            sl_gap  = f"距止损{((price-float(sl))/price*100):+.1f}%" if sl else ""
            tgt_gap = f"距目标{((float(tgt)-price)/price*100):+.1f}%" if tgt else ""
            pos_section = (
                f"\n【持仓成本】成本{cost:.2f} 当前{price:.2f} "
                f"浮盈 {pnl_icon}{pnl_pct:+.1f}%"
                + (f" | 止损{sl} {sl_gap}" if sl else "")
                + (f" | 目标{tgt} {tgt_gap}" if tgt else "")
                + (f" | 持有{days_held}天" if days_held else "")
            )

    # ── 3. 威科夫四阶段 ──
    klines_30d = pr.get("klines_30d") or pr.get("recent_klines") or []
    wyckoff    = _wyckoff_phase(klines_30d, ma5, ma10, ma20)
    kline_txt  = _kline_summary(klines_30d)

    # ── 4. 资金流摘要 ──
    flow_trend       = ff.get("flow_trend", "")
    main_net_5d      = ff.get("main_net_5d_total_亿", 0)
    elg_net_5d       = ff.get("elg_net_5d_亿", 0)
    tencent_net      = ff.get("tencent_main_net_亿", "")
    margin_trend     = mg.get("margin_trend", "")

    # ── 5. 财务/事件摘要 ──
    fi_section = ""
    if fi:
        roe  = fi.get("roe", fi.get("gross_margin", ""))
        yoy  = fi.get("netprofit_yoy", fi.get("np_yoy_latest", ""))
        fi_section = f"\n【财务】ROE={roe}% | 净利同比={yoy}%"

    ev_section = ""
    fc = ev.get("forecast", {})
    if fc and fc.get("type"):
        ev_section = f"\n【业绩预告】{fc.get('type','')}：{fc.get('summary','')[:40]}"
    tl_days = tl.get("appeared_days", 0)
    if tl_days > 0:
        ev_section += f"\n【龙虎榜】近{tl_days}日上榜 | 机构净买:{tl.get('net_inst_buy_亿',0):.2f}亿"

    # ── 组装 prompt ──
    prompt = f"""你是一位融合威科夫方法与A股市场情绪分析的短线交易专家。

【分析框架】请按以下优先级依次评估：
① 市场环境：当前情绪周期（加速/震荡/退潮）→直接影响操作积极程度
   - 赚钱效应强（涨停≥80家/连板溢价高）→可积极操作
   - 赚钱效应弱（涨停≤40家/大面积炸板）→保守为主
② 威科夫阶段：基于量价关系定位当前阶段
   - 吸筹→测试→拉升→派发→再吸筹的循环
   - 量价背离是关键警示信号
③ 多周期共振：月线趋势+日线结构+60分钟/30分钟信号须方向一致
④ 风险因子：乖离率>5%/板块过热/题材证伪→降低置信度

【持仓建议原则】
• 浮盈>8%且威科夫进入分销阶段→分批减仓
• 止损价位破位→无条件执行，不念旧情
• 市场赚钱效应崩溃→即使持仓浮盈也要减仓


{scene}

【标的】{name}（{ts_code}）  分析日期:{date}
【行情】现价{price:.2f}  今日{pct_chg:+.1f}%  量比{vol_ratio}  5日涨跌{pct_5d}%
【均线】{ma_trend}  MA5={ma5:.2f}  MA10={ma10:.2f}  MA20={ma20:.2f}{pos_section}

【威科夫阶段初判】
{wyckoff}

【K线形态 OHLCV】
{kline_txt if kline_txt else '（无K线数据）'}

【资金流】{flow_trend} | 5日主力净:{main_net_5d:+.2f}亿 | 超大单净:{elg_net_5d:+.2f}亿
         腾讯实时口径:{tencent_net}亿 | 融资余额:{margin_trend}{fi_section}{ev_section}

【估值】PE={val.get('pe_ttm','')} PB={val.get('pb','')} 换手率={val.get('turnover_rate','')}% 流通市值={val.get('circ_mv_亿','')}亿

请综合以上数据，按威科夫方法给出：
1. **威科夫阶段确认**：当前最可能的阶段（吸筹/测试/拉升/派发/下跌）及依据
2. **量价关系**：成交量是否配合价格运动（放量突破/缩量回调/量价背离）
3. **持仓建议**：{('持有/加仓/减仓/止损，并给出关键价位' if mode == 'close' else '今日操作方向，关键支撑阻力位')}
4. **置信度** 0-100
5. **核心理由** ≤ 30字

只返回JSON（不要加markdown包裹）：
{{"phase":"拉升","vol_price":"放量突破","action":"持有","key_price":"止损XX支撑XX","confidence":72,"reason":"量价配合，站稳20日线"}}"""
    return prompt


# 兼容别名
build_ai_prompt = build_prompt_with_scene

def analyze_stock(ts_code: str, name: str = "", mode: str = "close",
                  holding_info: dict = None) -> tuple:
    """
    返回 (formatted_block: str, payload_with_ai: dict)
    holding_info: {"cost": float, "qty": int, "stop_loss": str, "target": str, "days_held": int}
    """
    code6 = ts_code.split(".")[0]
    logger.info(f"分析: {ts_code} {name} [{mode}]")

    # 构建数据包（open=快速, close=全量）
    if mode == "open":
        payload = build_quick_payload(ts_code, code6)
    else:
        payload = build_full_payload(ts_code, code6)

    if not name:
        name = payload["meta"].get("name", code6)
    payload["meta"]["name"] = name

    # ── 注入持仓成本信息（让 prompt 可以展示浮盈和止损） ──
    if holding_info:
        payload["holding"] = holding_info
    else:
        payload["holding"] = {}

    # 生成提示词 & 调用AI
    prompt    = build_prompt_with_scene(payload, mode)
    ai_result = call_ai_chain(prompt, module="PositionAnalyst")

    pr  = payload.get("price", {})
    val = payload.get("valuation", {})
    ff  = payload.get("fund_flow", {})
    mg  = payload.get("margin", {})
    fi  = payload.get("financials", {})
    ev  = payload.get("events", {})
    tl  = payload.get("top_list", {})

    # 业绩预告字符串
    fc = ev.get("forecast", {})
    if fc and fc.get("type"):
        icon = "🚨" if any(k in fc.get("type","") for k in ["减","亏","续亏"]) else "📢"
        forecast_str = f"{icon}【{fc.get('type','')}】净利变动:{fc.get('pct_min','')}%~{fc.get('pct_max','')}%"
    else:
        forecast_str = "无预告"

    tl_str = (f"⚡近{tl.get('appeared_days',0)}日上榜  机构净买:{tl.get('net_inst_buy_亿',0)}亿"
              if tl.get("appeared_days", 0) > 0 else "未上龙虎榜")

    block = f"""
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 {name}（{ts_code}）  {payload['meta']['analysis_date']}
现价:{pr.get('close','')}  涨跌:{pr.get('pct_chg','')}%  量比:{pr.get('vol_ratio','')}x  5日:{pr.get('pct_5d','')}%
均线:{pr.get('ma_trend','')}  MA5={pr.get('ma5','')}  MA10={pr.get('ma10','')}  MA20={pr.get('ma20','')}

💰 资金流({ff.get('flow_trend','')}):
   5日主力净:{ff.get('main_net_5d_total_亿','')}亿  超大单:{ff.get('elg_net_5d_亿','')}亿
   腾讯口径:{ff.get('tencent_main_net_亿','')}亿 {'(估算)' if ff.get('tencent_estimated') else '(真实)'}
   融资余额趋势:{mg.get('margin_trend','')}

📊 估值: PE={val.get('pe_ttm','')} PB={val.get('pb','')} 换手:{val.get('turnover_rate','')}% 流通市值:{val.get('circ_mv_亿','')}亿
{"📈 财务: ROE="+str(fi.get('roe',''))+"% 毛利率="+str(fi.get('grossprofit_margin',''))+"% 净利同比="+str(fi.get('np_yoy_latest',''))+"%"  if fi else ""}
{"📋 事件: "+forecast_str+"  "+tl_str if (fc or tl.get('appeared_days',0)>0) else ""}

🤖 AI分析:
{ai_result}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"""

    # 挂载 AI 结果到 payload
    payload["ai_result"]     = ai_result
    payload["ai_prompt_len"] = len(prompt)

    return block.strip(), payload

# ── 主入口 ────────────────────────────────────────────────────────
def main():
    # ── 盘后复盘由人工接管，AI 仅支持盘中/盘前分析 ─────────────
    if MODE != "open":
        print("[Analyst] ⚠️  收盘复盘模式已禁用（AI 不参与盘后复盘，请人工接管）")
        print("[Analyst]    如需盘前分析，请使用: python3 yoga_position_analyst.py open")
        return
    # ─────────────────────────────────────────────────────────────
    today   = datetime.date.today().strftime("%m/%d")
    scene   = "盘前摘要"
    log(f"===== [{scene}] {today} =====")

    holdings = load_holdings()
    if not holdings:
        logger.warning("未找到持仓，退出")
        push_wechat(
            f"YOGA [{scene}] {today} — 空仓",
            "当前无持仓，无需分析。"
        )
        return

    log(f"共 {len(holdings)} 只股票需要分析")

    all_blocks  = []
    intel_files = []

    for h in holdings:
        ts_code = h.get("ts_code") or h.get("code", "")
        if not ts_code:
            continue
        if "." not in ts_code:
            suffix  = ".SZ" if ts_code.startswith(("0", "3")) else ".SH"
            ts_code = ts_code + suffix
        name = h.get("name", "")

        try:
            # 构建持仓成本信息
            holding_info = {
                "cost":       h.get("buy_price") or h.get("cost") or h.get("avg_cost") or 0,
                "qty":        h.get("volume") or h.get("qty") or h.get("shares") or "",
                "stop_loss":  h.get("stop_loss") or h.get("stop") or "",
                "target":     h.get("target") or h.get("target_price") or "",
                "days_held":  h.get("days_held") or "",
            }
            block, payload = analyze_stock(ts_code, name, mode=MODE,
                                           holding_info=holding_info)
            all_blocks.append(block)
            print(block)

            # 写入 intel/
            code6      = ts_code.split(".")[0]
            today_str  = payload["meta"]["analysis_date"]
            intel_file = os.path.join(INTEL_PATH, f"{code6}_{today_str}_{MODE}.json")
            safe_json_save(intel_file, payload)
            intel_files.append(intel_file)
            log(f"  💾 intel: {intel_file}")

        except Exception as e:
            log_error(f"分析 {ts_code} 异常", e)
            all_blocks.append(f"❌ {ts_code} 分析失败: {e}")

        time.sleep(2)   # 避免 relay 压力过大

    # ── 微信推送汇总 ──────────────────────────────────────────────
    full_report = f"# YOGA [{scene}] {today}\n\n" + "\n\n".join(all_blocks)
    push_title  = f"YOGA [{scene}] {today} · {len(holdings)}只持仓"

    # 微信内容有字数限制，超过时截断
    if len(full_report) > 4000:
        full_report = full_report[:4000] + "\n...(内容过长已截断，请查看 intel/ 完整报告)"

    push_wechat(push_title, full_report)
    log(f"✅ 分析完成，共{len(holdings)}只股票，已推送微信，intel文件:{len(intel_files)}个")

if __name__ == "__main__":
    main()
