#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧠 Yoga Brain V3.0 — AI决策引擎
============================================================
V2.1 → V3.0 升级:
  阶段3: AI重排序 — AI分析后输出JSON决策，可淘汰/重排scanner选出的票
  阶段4: 保存今日推荐记录，供收盘回测模块使用
  阶段5: 配合9:35二次确认模块
交易风格: 低吸不追高, T+1/T+2 出 3%+, 滚复利
============================================================
"""

import os, glob, sys, time
import pandas as pd
import requests
import json
import tushare as ts
from datetime import datetime, timedelta
# V6.0: 情报读取器
try:
    import yoga_state
    STATE_OK = True
except ImportError:
    STATE_OK = False


# === V13.5 Alpha 因子异常标注 ===
try:
    from factor_backtest.alpha_annotator import get_alpha_annotation
    ALPHA_ENABLED = True
except ImportError:
    ALPHA_ENABLED = False

# === V13.5-C 进化规则自动加载 ===
def get_evolution_bear_adjustment(ts_code: str, alpha_warning: str) -> int:
    """
    读取 evolution_rules.json，匹配当前股票的因子异常与进化规则，
    返回 bear_score 修正值（负=偏多修正, 正=偏空修正）。
    仅当命中率>=50%的高频规则才生效。
    """
    try:
        rules_path = os.path.join(os.path.dirname(__file__), "track", "evolution_rules.json")
        if not os.path.exists(rules_path):
            return 0
        import json
        rules_data = json.load(open(rules_path))
        rules = rules_data.get("rules", [])
        if not rules:
            return 0

        # 统计命中的高频规则数（命中率>=40% 且频次>=3）
        hit_count = 0
        total_adj = 0
        matched_rules = []
        for rule in rules:
            factor = rule.get("factor", "")
            direction = rule.get("direction", "")
            hit_rate = rule.get("hit_rate", 0)
            freq = rule.get("frequency", 0)
            if hit_rate < 0.4 or freq < 3:
                continue  # 只信任高频高命中率规则

            # 检查 alpha_warning 中是否包含该因子的异常
            # 标注格式类似: "resi_60 处于P3超卖区间（极端偏低）"
            if factor in alpha_warning:
                if direction == "low" and ("偏低" in alpha_warning or "超卖" in alpha_warning):
                    hit_count += 1
                    total_adj += rule.get("bear_adj", -1)
                    matched_rules.append(f"{factor}({direction},{hit_rate:.0%})")
                elif direction == "high" and ("偏高" in alpha_warning or "超买" in alpha_warning):
                    hit_count += 1
                    total_adj += rule.get("bear_adj", -1)
                    matched_rules.append(f"{factor}({direction},{hit_rate:.0%})")

        if hit_count >= 2:
            # 至少命中2条规则才生效，防止单因子噪音
            adj = max(total_adj, -2)  # 最多修正-2
            if matched_rules:
                print(f"   🧬 [V13.5-C] {ts_code}: 进化规则命中{hit_count}条 → bear{adj:+d} ({','.join(matched_rules[:3])})")
            return adj
        return 0
    except Exception as e:
        return 0


# === V13.5-A 信号追踪反馈闭环 ===
def get_signal_calibration_warning():
    """读取信号追踪校准数据，生成历史误判提醒"""
    import glob
    warning_lines = []
    try:
        track_dir = os.path.join(os.path.dirname(__file__), "track")
        files = sorted(glob.glob(os.path.join(track_dir, "signal_tracking_*.json")))
        if not files:
            return ""
        latest = files[-1]
        data = json.load(open(latest))
        cal = data.get("calibration", {})
        
        reject_wrong = cal.get("reject_wrong", 0)
        watch_missed = cal.get("watch_missed", 0)
        
        if reject_wrong == 0 and watch_missed == 0:
            return ""
        
        # 找具体 WRONG_REJECT 的股票和特征
        wrong_stocks = []
        for s in data.get("signals", []):
            if s.get("tracking_status") == "WRONG_REJECT":
                t = s.get("tracking", {})
                ret = t.get("total_return_pct", 0)
                wrong_stocks.append(f"{s.get('name','?')}(+{ret}%)")
            elif s.get("tracking_status") == "MISSED_OPPORTUNITY":
                t = s.get("tracking", {})
                ret = t.get("total_return_pct", 0)
                wrong_stocks.append(f"{s.get('name','?')}(WATCH但涨{ret}%)")
        
        if reject_wrong > 0:
            names = ", ".join(dict.fromkeys(wrong_stocks))  # 去重
            warning_lines.append(
                f"⚠️ 历史误判提醒: 近5天有{reject_wrong}次REJECT后大涨≥5%的案例({names})。"
                f" 请注意识别「极端超卖后反弹」模式——当resi因子触及P5超卖区间且cord因子显示吸筹特征时，"
                f"不宜简单REJECT。"
            )
        if watch_missed > 0:
            warning_lines.append(
                f"⚠️ 机会提醒: 近5天有{watch_missed}次WATCH标的大涨≥5%，可适当提高对WATCH标的的信心。"
            )
    except Exception:
        pass
    return "\n".join(warning_lines)


try:
    import yoga_loader
    INTEL_OK = True
except ImportError:
    INTEL_OK = False

try:
    from jaeger_narrative_engine import get_narrative_context
    NARRATIVE_OK = True
except ImportError:
    NARRATIVE_OK = False

# [V14.0-P] 消息预判上下文
# [V14.1] 优先使用确认后的上下文
try:
    from jaeger_narrative_tracker import get_confirmed_prediction_context
    from jaeger_news_predictor import get_prediction_context as _raw_prediction_ctx
    PREDICTION_OK = True
    def get_prediction_context(**kw):
        # 优先用确认结果，没有则用原始预判
        ctx = get_confirmed_prediction_context(**kw)
        if not ctx:
            ctx = _raw_prediction_ctx(**kw)
        return ctx
except ImportError:
    try:
        from jaeger_news_predictor import get_prediction_context
        PREDICTION_OK = True
    except ImportError:
        PREDICTION_OK = False
        def get_prediction_context(**kw): return ''


def _get_analyst_consensus(ts_code: str) -> str:
    """V14.1: 获取机构盈利预测共识"""
    try:
        import tushare as ts
        cfg = json.load(open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/config.json'))
        ts.set_token(cfg['tushare_token'])
        pro = ts.pro_api()
        df = pro.report_rc(ts_code=ts_code)
        if df is None or df.empty:
            return ""
        ratings = df['rating'].value_counts().to_dict()
        total = sum(ratings.values())
        buy_count = ratings.get('买入', 0) + ratings.get('增持', 0) + ratings.get('强烈推荐', 0)
        sell_count = ratings.get('减持', 0) + ratings.get('卖出', 0)
        buy_pct = buy_count / total * 100 if total > 0 else 0
        orgs = df['org_name'].nunique() if 'org_name' in df.columns else 0
        summary = f"机构共识({orgs}家): "
        if buy_pct >= 80:
            summary += f"强烈看好({buy_pct:.0f}%买入/增持)"
        elif buy_pct >= 50:
            summary += f"偏多({buy_pct:.0f}%买入/增持)"
        elif sell_count > 0:
            summary += f"存在分歧(买入{buy_count}/减持{sell_count})"
        else:
            summary += f"中性(买入{buy_pct:.0f}%)"
        return summary
    except:
        return ""


# P5.1: 信号追踪反馈
try:
    from jaeger_signal_tracker import get_signal_feedback
    SIGNAL_FEEDBACK_OK = True
except ImportError:
    SIGNAL_FEEDBACK_OK = False

# P5.2: 因子交叉验证
try:
    from jaeger_cross_validator import get_cross_validation_context
    CROSS_VAL_OK = True
except ImportError:
    CROSS_VAL_OK = False

# P6.1: FinBERT 新闻情绪预筛选
try:
    from jaeger_finbert_scorer import get_sentiment_summary
    FINBERT_OK = True
except ImportError:
    FINBERT_OK = False

# P6.3: GARCH 波动率
try:
    from jaeger_volatility import get_volatility_context
    GARCH_OK = True
except ImportError:
    def get_volatility_context(**kw): return ''

# P8: 晨间发酵推演 (V13.1)
MORNING_OK = False
try:
    from jaeger_morning_narrative import get_morning_narrative_context
    MORNING_OK = True
except ImportError:
    def get_morning_narrative_context(**kw): return ''

# P9: 逻辑线选股推荐 (V13.1)
LOGIC_OK = False
try:
    from jaeger_logic_screener import get_logic_picks_context
    LOGIC_OK = True
except ImportError:
    def get_logic_picks_context(**kw): return ''

# P12: 资金合力检测 (V13.1)
CAPITAL_OK = False
try:
    from jaeger_capital_convergence import get_capital_convergence_context
    CAPITAL_OK = True
except ImportError:
    def get_capital_convergence_context(**kw): return ''

# P10: 叙事生命周期 (V13.1)
LIFECYCLE_OK = False
try:
    from jaeger_narrative_lifecycle import get_lifecycle_context
    LIFECYCLE_OK = True
except ImportError:
    GARCH_OK = False

# V12.3: 板块轮动
try:
    import jaeger_sector_rotation
    SECTOR_OK = True
except ImportError:
    SECTOR_OK = False

# ==========================================
# 配置区
# ==========================================
SCT_KEY    = 'SCT312120TFpI5LhMo5M48mPt9dlC3xNH0'
GEMINI_KEY = 'AIzaSyB0-m8b7DB_UozF4qbnadgEZRPwFBvUajk'
DEEPSEEK_KEY = 'sk-efb8465efb9c4cb39028cbdfbb8b25cd'
DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions'

TUSHARE_TOKEN = '177eb967254f04d18e520a16e8bcab4a43679f0874a52060b778b557'
TUSHARE_URL   = 'http://api.tushare.pro'

OUTPUT_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/output'
BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TRACK_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track'
TOP_N = 5  # 给AI看5只，让AI自己挑最多3只推荐

END_DATE      = datetime.now().strftime('%Y%m%d')
START_3M      = (datetime.now() - timedelta(days=90)).strftime('%Y%m%d')


def init_tushare():
    pro = ts.pro_api(TUSHARE_TOKEN)
    pro._DataApi__token = TUSHARE_TOKEN
    # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = TUSHARE_URL
    return pro


def is_trade_day(pro) -> bool:
    """使用 Tushare trade_cal 查询今天是否为 A 股交易日（含法定假日/调休/周末）"""
    today = datetime.now().strftime('%Y%m%d')
    df = safe_fetch(pro.trade_cal, "交易日历",
                    exchange='SSE', start_date=today, end_date=today,
                    fields='cal_date,is_open')
    if df.empty:
        print("⚠️ 交易日历查询失败，跳过假日检测，继续运行")
        return True  # 保守处理：查询失败时允许继续
    return bool(df.iloc[0]['is_open'])


def safe_fetch(func, desc, **kwargs):
    for attempt in range(3):
        try:
            df = func(**kwargs)
            if df is not None and not df.empty:
                return df
            return pd.DataFrame()
        except Exception as e:
            if attempt < 2:
                time.sleep(2)
            else:
                print(f"  ❌ {desc}: {e}")
                return pd.DataFrame()


def read_env_data():
    env_file = os.path.join(OUTPUT_PATH, 'env_today.txt')
    env_info = {}
    if os.path.exists(env_file):
        try:
            with open(env_file, 'r') as f:
                for line in f:
                    if '=' in line:
                        key, val = line.strip().split('=', 1)
                        env_info[key] = val
            # 日期校验：超过2天的旧数据降级为中性
            _env_date = env_info.get('trade_date', '')
            _today_str = datetime.now().strftime('%Y%m%d')
            if _env_date and _env_date != _today_str:
                try:
                    _gap = (datetime.strptime(_today_str,'%Y%m%d') - datetime.strptime(_env_date,'%Y%m%d')).days
                    if _gap > 2:
                        print(f"⚠️ env_today.txt 已过期{_gap}天({_env_date})，降级为中性")
                        env_info['env_score'] = '50'
                        env_info['env_desc'] = f'⚠️数据过期({_env_date}),中性默认'
                    else:
                        print(f"📅 env_today.txt 为{_gap}日前数据({_env_date})，跨日正常")
                except ValueError:
                    pass
            print(f"🌡️ 环境: {env_info.get('env_desc', '未知')}")
        except:
            pass

    # -- intraday index tracking data injection --
    try:
        import json as _j
        _base = os.path.dirname(OUTPUT_PATH) or "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
        regime_file = os.path.join(_base, "regime_today.json")
        if os.path.exists(regime_file):
            with open(regime_file, "r", encoding="utf-8") as rf:
                regime_data = _j.load(rf)
            # P1: 读取 Regime 子状态
            _substate = regime_data.get("substate", "")
            if _substate:
                env_info["substate"] = _substate
                env_info["env_desc"] = env_info.get("env_desc", "") + f" | 子状态:{_substate}"
            live = regime_data.get("intraday_live", {})
            if live:
                env_info["live_score"]  = str(live.get("live_score", ""))
                env_info["live_regime"] = str(live.get("live_regime", ""))
                env_info["live_desc"]   = str(live.get("live_desc", ""))
                idx_pcts = live.get("index_pcts", {})
                idx_text = " | ".join(
                    f"{k}:{v:+.2f}%" for k, v in sorted(idx_pcts.items())
                )
                env_info["index_realtime"] = idx_text
                env_info["intraday_score"] = str(live.get("intraday_score", ""))
                if live.get("live_score"):
                    env_info["env_score"] = str(live["live_score"])
                    live_desc = live.get("live_desc", "")
                    live_s = live["live_score"]
                    env_info["env_desc"] = f"{live_desc} intraday-fused {live_s} [{idx_text}]"
                print(f"  intraday index: {idx_text} | fused score:{live.get('live_score','?')}")
    except Exception:
        pass

    # ── V12.6 情绪阶段注入 ────────────────────────────────
    try:
        import json as _j2
        _mr_path = os.path.join(os.path.dirname(OUTPUT_PATH) or "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base", "track", "market_regime.json")
        if os.path.exists(_mr_path):
            with open(_mr_path, "r", encoding="utf-8") as _mrf:
                _mr = _j2.load(_mrf)
            _ep  = _mr.get("emotion_phase", "未知")
            _adr = _mr.get("allow_dragon", True)
            _luc = _mr.get("limit_up_count", 0)
            _mxs = _mr.get("max_streak", 0)
            env_info["emotion_phase"]  = _ep
            env_info["allow_dragon"]   = str(_adr)
            env_info["limit_up_count"] = str(_luc)
            env_info["max_streak"]     = str(_mxs)
            # 追加到 env_desc，让AI看到
            _dragon_warn = "" if _adr else "，allow_dragon=False(禁止推荐连板)"
            env_info["env_desc"] = env_info.get("env_desc", "") + f" | 情绪:{_ep}{_dragon_warn}"
            print(f"  🌡️ 情绪注入: {_ep} allow_dragon={_adr} 涨停={_luc}家 最高板={_mxs}连")
    except Exception as _e2:
        print(f"  ⚠️ 情绪阶段注入失败: {_e2}")
    # ──────────────────────────────────────────────────────

    # ── V12.7 黑天鹅预警 + 财报催化注入 ──────────────────
    try:
        import json as _j3, glob as _g3
        _base_dir = os.path.dirname(OUTPUT_PATH) or "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
        _track_dir = os.path.join(_base_dir, "track")
        _today_str = datetime.now().strftime('%Y%m%d')

        # 黑天鹅预警
        _sw_path = os.path.join(_track_dir, f"swan_watch_{_today_str}.json")
        if os.path.exists(_sw_path):
            _sw = _j3.load(open(_sw_path, "r", encoding="utf-8"))
            _reds = _sw.get("red_alerts", [])
            _yellows = _sw.get("yellow_alerts", [])
            if _reds or _yellows:
                _sw_text = []
                for _a in _reds[:3]:
                    _sw_text.append(f"RED {_a.get('code','')} {_a.get('title','')[:40]}")
                for _a in _yellows[:3]:
                    _sw_text.append(f"YEL {_a.get('code','')} {_a.get('title','')[:40]}")
                env_info["swan_alerts"] = " | ".join(_sw_text)
                env_info["env_desc"] = env_info.get("env_desc", "") + f" | 黑天鹅:{len(_reds)}红{len(_yellows)}黄"
                print(f"  🦢 黑天鹅注入: {len(_reds)}红 {len(_yellows)}黄")

        # 财报催化
        _bes_files = sorted(_g3.glob(os.path.join(_track_dir, "bes_report_*.json")))
        if _bes_files:
            _bes = _j3.load(open(_bes_files[-1], "r", encoding="utf-8"))
            _bes_a = _bes.get("BES_A", [])
            if _bes_a:
                _bes_codes = [b.get("ts_code", "")[:6] for b in _bes_a[:5]]
                env_info["bes_catalyst"] = ",".join(_bes_codes)
                env_info["env_desc"] = env_info.get("env_desc", "") + f" | 财报催化:{len(_bes_a)}只A级"
                print(f"  📊 财报催化注入: {len(_bes_a)}只A级")
    except Exception as _e3:
        print(f"  ⚠️ 黑天鹅/财报注入异常: {_e3}")
    # ──────────────────────────────────────────────────────

    return env_info


# ==========================================
# 精选数据获取 (同V2.1)
# ==========================================
def fetch_stock_data(pro, ts_code):
    data_parts = []

    info = safe_fetch(pro.stock_basic, "基本信息",
                      ts_code=ts_code,
                      fields='ts_code,name,industry,market,list_date')
    if not info.empty:
        row = info.iloc[0]
        data_parts.append(f"【基本信息】{row.get('name','')} | 行业:{row.get('industry','')} | 上市:{row.get('list_date','')}")
    time.sleep(0.3)

    daily = safe_fetch(pro.daily, "日线",
                       ts_code=ts_code,
                       start_date=(datetime.now() - timedelta(days=65)).strftime('%Y%m%d'),
                       end_date=END_DATE)
    if not daily.empty:
        daily = daily.sort_values('trade_date').tail(30)
        latest = daily.iloc[-1]
        ma5 = daily.tail(5)['close'].mean()
        ma10 = daily.tail(10)['close'].mean()
        ma20 = daily.tail(20)['close'].mean()
        high30 = daily['high'].max()
        low30 = daily['low'].min()
        pct_5d = (daily.iloc[-1]['close'] / daily.iloc[-5]['close'] - 1) * 100 if len(daily) >= 5 else 0

        data_parts.append(
            f"【近30日概览】收盘:{latest['close']:.2f} | "
            f"MA5:{ma5:.2f} MA10:{ma10:.2f} MA20:{ma20:.2f} | "
            f"30日高:{high30:.2f} 低:{low30:.2f} | 近5日涨幅:{pct_5d:.1f}%"
        )
        # 输出全部30日OHLCV供量价分析
        klines = []
        for _, r in daily.iterrows():
            klines.append(f"  {r['trade_date']}: O{r['open']:.2f} H{r['high']:.2f} L{r['low']:.2f} C{r['close']:.2f} {r['pct_chg']:+.1f}% V{r['vol']:.0f}")
        data_parts.append("【近30日K线(OHLCV)】\n" + "\n".join(klines))
        if latest['pct_chg'] >= 9.5:
            data_parts.append("【⚡昨日涨停】是")
    time.sleep(0.3)

    basic = safe_fetch(pro.daily_basic, "每日指标",
                       ts_code=ts_code,
                       start_date=(datetime.now() - timedelta(days=10)).strftime('%Y%m%d'),
                       end_date=END_DATE,
                       fields='ts_code,trade_date,pe_ttm,pb,total_mv,circ_mv,turnover_rate,volume_ratio')
    if not basic.empty:
        b = basic.sort_values('trade_date').iloc[-1]
        # V12.3: 换手率分位 → 情绪阶段
        _turnover_now = float(b.get('turnover_rate', 0) or 0)
        _emotion_stage = "平稳"
        if _turnover_now < 0.5:
            _emotion_stage = "冷淡底部🟢"
        elif _turnover_now < 2:
            _emotion_stage = "平稳"
        elif _turnover_now < 5:
            _emotion_stage = "升温活跃🟡"
        elif _turnover_now < 10:
            _emotion_stage = "过热警惕🟠"
        else:
            _emotion_stage = "狂热顶部🔴"
        data_parts.append(
            f"【估值】PE:{b.get('pe_ttm','N/A')} PB:{b.get('pb','N/A')} "
            f"总市值:{b.get('total_mv',0)/10000:.1f}亿 流通:{b.get('circ_mv',0)/10000:.1f}亿 "
            f"换手:{_turnover_now:.2f}% | 🌡️情绪:{_emotion_stage}"
        )
    time.sleep(0.3)

    # V12.3: 乖离率计算 + 基本面ROE/成长性
    _bias_text = ""
    if not daily.empty and len(daily) >= 5:
        _close = float(daily.iloc[-1]['close'])
        _bias5 = (_close - ma5) / ma5 * 100 if ma5 > 0 else 0
        _bias10 = (_close - ma10) / ma10 * 100 if ma10 > 0 else 0
        _bias20 = (_close - ma20) / ma20 * 100 if ma20 > 0 else 0
        _chase_warn = ""
        if _bias5 > 8:
            _chase_warn = " ⚠️追高风险！"
        elif _bias5 > 5:
            _chase_warn = " ⚡偏高注意"
        _bias_text = (
            f"【乖离率】MA5:{_bias5:+.1f}% MA10:{_bias10:+.1f}% MA20:{_bias20:+.1f}%{_chase_warn}"
        )
        data_parts.append(_bias_text)

    # V12.3: 尝试获取ROE/营收增速（fina_indicator）
    try:
        fina = safe_fetch(pro.fina_indicator, "财务指标",
                          ts_code=ts_code,
                          fields='ts_code,end_date,roe,revenue_yoy,dt_netprofit_yoy,gross_profit_margin')
        if fina is not None and not fina.empty:
            _f = fina.sort_values('end_date').iloc[-1]
            _roe = _f.get('roe', 'N/A')
            _rev_yoy = _f.get('revenue_yoy', 'N/A')
            _profit_yoy = _f.get('dt_netprofit_yoy', 'N/A')
            _gpm = _f.get('gross_profit_margin', 'N/A')
            _roe_str = f"{float(_roe):.1f}%" if _roe and _roe != 'N/A' else 'N/A'
            _rev_str = f"{float(_rev_yoy):.1f}%" if _rev_yoy and _rev_yoy != 'N/A' else 'N/A'
            _profit_str = f"{float(_profit_yoy):.1f}%" if _profit_yoy and _profit_yoy != 'N/A' else 'N/A'
            data_parts.append(
                f"【基本面】ROE:{_roe_str} | 营收增速:{_rev_str} | 净利增速:{_profit_str}"
            )
    except Exception:
        pass  # fina_indicator 可能权限不足，fail-open
    time.sleep(0.3)

    flow = safe_fetch(pro.moneyflow, "资金流向",
                      ts_code=ts_code,
                      start_date=(datetime.now() - timedelta(days=20)).strftime('%Y%m%d'),
                      end_date=END_DATE)
    if not flow.empty:
        flow = flow.sort_values('trade_date').tail(10)
        if 'buy_elg_amount' in flow.columns and 'sell_elg_amount' in flow.columns:
            # V14.3b: 超大单/大单拆分
            flow['net_elg'] = flow['buy_elg_amount'].fillna(0) - flow['sell_elg_amount'].fillna(0)
            flow['net_lg'] = flow['buy_lg_amount'].fillna(0) - flow['sell_lg_amount'].fillna(0)
            flow['net_main'] = flow['net_elg'] + flow['net_lg']

            net_10d = flow['net_main'].sum()
            net_3d = flow.tail(3)['net_main'].sum()
            elg_10d = flow['net_elg'].sum()
            lg_10d = flow['net_lg'].sum()
            elg_3d = flow.tail(3)['net_elg'].sum()
            lg_3d = flow.tail(3)['net_lg'].sum()

            # 超大单占比
            elg_pct = abs(elg_10d) / (abs(elg_10d) + abs(lg_10d)) * 100 if (abs(elg_10d) + abs(lg_10d)) > 0 else 0

            trend = '加速流入' if net_3d > net_10d * 0.5 else '流入放缓' if net_3d > 0 else '主力流出'
            data_parts.append(
                f"【资金】10日主力净:{net_10d:.0f}万 | "
                f"超大单:{elg_10d:+.0f}万({elg_pct:.0f}%) 大单:{lg_10d:+.0f}万 | "
                f"3日:{net_3d:.0f}万(超大{elg_3d:+.0f}/大{lg_3d:+.0f}) | {trend}"
            )
    time.sleep(0.3)

    concept = safe_fetch(pro.concept_detail, "概念板块",
                         ts_code=ts_code, fields='concept_name')
    if not concept.empty:
        data_parts.append(f"【概念】{', '.join(concept['concept_name'].tolist()[:6])}")
    time.sleep(0.3)

    income = safe_fetch(pro.income, "利润表",
                        ts_code=ts_code,
                        fields='end_date,revenue,n_income_attr_p,basic_eps')
    if not income.empty:
        inc = income.sort_values('end_date', ascending=False).iloc[0]
        data_parts.append(
            f"【财务】{inc.get('end_date','')} 营收:{inc.get('revenue',0)/1e8:.1f}亿 "
            f"净利:{inc.get('n_income_attr_p',0)/1e8:.2f}亿 EPS:{inc.get('basic_eps','N/A')}"
        )
    time.sleep(0.3)

    # [V11.3] 北向持股维度已废弃，跳过采集

    return "\n".join(data_parts)


# ==========================================
# Gemini 工具函数
# ==========================================
def get_gemini_models(tier="pro"):
    """Brain 专用: 返回优先级排序的模型列表 (降级用)
    tier='pro':  Pro优先 → Flash兜底 (用于核心分析)
    tier='flash': 直接用Flash (用于文本生成等轻量任务)
    """
    list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_KEY}"
    fallback = ["gemini-2.0-flash"]
    try:
        resp = requests.get(list_url, timeout=10)
        if resp.status_code == 200:
            models = [m['name'].replace('models/', '') for m in resp.json().get('models', [])
                     if 'generateContent' in m.get('supportedGenerationMethods', [])]
            if models:
                # Flash模型 (轻量任务直接用)
                flash = next((m for m in models if 'gemini-2.5-flash' in m and 'tts' not in m and 'lite' not in m and 'image' not in m), None)

                if tier == "flash":
                    # Flash tier: 只用Flash，不浪费Pro配额
                    if flash:
                        return [flash]
                    return [models[0]]

                # Pro tier: Pro优先，Flash兜底
                priority = []
                pro_3 = next((m for m in models if m.startswith('gemini-3') and 'pro' in m and 'image' not in m), None)
                if pro_3:
                    priority.append(pro_3)
                pro_25 = next((m for m in models if 'gemini-2.5-pro' in m and 'tts' not in m), None)
                if pro_25:
                    priority.append(pro_25)
                if flash:
                    priority.append(flash)
                if not priority:
                    priority.append(models[0])
                return priority
    except:
        pass
    return fallback


def call_qwen_brain(prompt, timeout=60) -> str | None:
    """Qwen-Max 优先调用（稳定，无限流问题）"""
    try:
        from jaeger_core import call_qwen
        result = call_qwen(prompt, timeout=timeout, module='Brain')
        return result
    except Exception as e:
        print(f"⚠️ Qwen调用失败: {e}")
        return None


def call_qwen_thinking_brain(prompt, timeout=120, budget=8192) -> str | None:
    """Qwen3-Max-Thinking — 慢思考深度推理，用于核心量价+游资决策分析

    优先级: Thinking → Qwen-Max → DeepSeek
    timeout: 120s（推理模型响应更慢）
    budget:  8192 token 思考预算（适中，平衡速度与深度）
    """
    # 首选：Qwen3-Max-Thinking 完整推理
    try:
        from jaeger_core import call_qwen_thinking
        result = call_qwen_thinking(prompt, timeout=timeout, module='Brain-Thinking', budget=budget)
        if result:
            return result
    except Exception as e:
        print(f"⚠️ Qwen3-Thinking调用失败: {e}")

    # 降级1：Qwen-Max（速度可靠）
    print("⚡ Qwen3-Thinking不可用，降级到 Qwen-Max...")
    return call_qwen_brain(prompt, timeout=60)


def call_gemini(prompt, timeout=60, tier="pro"):
    """通用Gemini调用 (含429重试+模型降级)
    tier='pro':  核心分析，Pro优先
    tier='flash': 轻量任务，直接Flash
    """
    model_list = get_gemini_models(tier=tier)
    tier_label = "🔬Pro" if tier == "pro" else "⚡Flash"
    print(f"🤖 [{tier_label}] 模型队列: {' → '.join(model_list)}")

    for model_idx, model in enumerate(model_list):
        gen_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
        max_retries = 2 if model_idx < len(model_list) - 1 else 3  # 非末位模型少重试，快速降级

        for attempt in range(max_retries):
            try:
                resp = requests.post(gen_url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=timeout)
                if resp.status_code == 200:
                    result = resp.json()
                    if 'candidates' in result:
                        if model_idx > 0:
                            print(f"✅ 降级到 {model} 成功")
                        return result['candidates'][0]['content']['parts'][0]['text']
                elif resp.status_code == 429:
                    wait = 5 * (2 ** attempt)
                    print(f"⚠️ {model} 429限流，{wait}秒后重试 ({attempt+1}/{max_retries})...")
                    time.sleep(wait)
                    continue
                else:
                    print(f"❌ {model} HTTP {resp.status_code}")
                    return None
            except Exception as e:
                print(f"❌ {model} 崩溃: {e}")
                return None

        # 当前模型重试耗尽，降级到下一个
        if model_idx < len(model_list) - 1:
            print(f"⚡ {model} 持续限流，降级到 {model_list[model_idx+1]}...")

    # === Gemini 全部失败，降级到 DeepSeek ===
    print(f"⚡ Gemini全部限流，切换到 DeepSeek...")
    return call_deepseek(prompt, timeout)


def call_deepseek(prompt, timeout=180):
    """DeepSeek R1 备用AI调用 (最强推理模型)"""
    print(f"🤖 DeepSeek模型: deepseek-reasoner (R1)")
    headers = {
        'Authorization': f'Bearer {DEEPSEEK_KEY}',
        'Content-Type': 'application/json'
    }
    payload = {
        'model': 'deepseek-reasoner',
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': 8192
    }
    for attempt in range(2):
        try:
            resp = requests.post(DEEPSEEK_URL, json=payload, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                result = resp.json()
                text = result['choices'][0]['message']['content']
                print(f"✅ DeepSeek 响应成功")
                return text
            elif resp.status_code == 429:
                wait = 10 * (attempt + 1)
                print(f"⚠️ DeepSeek 429限流，{wait}秒后重试 ({attempt+1}/2)...")
                time.sleep(wait)
                continue
            else:
                print(f"❌ DeepSeek HTTP {resp.status_code}: {resp.text[:200]}")
                return None
        except Exception as e:
            print(f"❌ DeepSeek 崩溃: {e}")
            return None
    print(f"❌ DeepSeek 也限流，AI完全离线")
    return None


# ==========================================
# 阶段3: AI决策 — 量价结构分析(V14.3)
# ==========================================

# ═══════════════════════════════════════════════════════════
# [V14.0-C] 规则化降级决策（AI JSON 解析全部失败时的兜底）
# ═══════════════════════════════════════════════════════════

def _rule_based_fallback_decision(stock_data_list, env_info):
    """[V14.3] AI降级时利用Pipeline评分智能决策（而非全部无差别WATCH）"""
    env_score = int(env_info.get('env_score', 50))
    picks = []
    for name_ts, data_text, extras in stock_data_list:
        _name = name_ts.split('(')[0] if '(' in name_ts else name_ts
        _ts = name_ts.split('(')[1].rstrip(')') if '(' in name_ts else ''

        # V14.3: 利用 Pipeline 传入的机构评分和因子评分计算 confidence
        inst_score = float(extras.get('inst_score', extras.get('composite_score', 0)) or 0)
        factor_score = float(extras.get('factor_score', 0) or 0)
        inst_grade = extras.get('inst_grade', extras.get('grade', 'C'))

        # 评分映射: A级(>60)→高信心, B级(30-60)→中信心, C级(<30)→低信心
        if inst_score >= 60 or inst_grade == 'A':
            base_conf = 6
        elif inst_score >= 30 or inst_grade == 'B':
            base_conf = 5
        else:
            base_conf = 3

        # 环境修正
        if env_score >= 60:
            base_conf += 1
        elif env_score < 30:
            base_conf -= 2

        # 因子加分
        if factor_score >= 5:
            base_conf += 1

        confidence = max(1, min(9, base_conf))

        # 基于 confidence 判断 action
        if env_score < 20:
            action = 'REJECT'
        elif confidence >= 6 and env_score >= 40:
            action = 'BUY'
        elif confidence >= 4:
            action = 'WATCH'
        else:
            action = 'REJECT'

        # bear_score 也根据评分调整
        if inst_score >= 60:
            bear = 4
        elif inst_score >= 30:
            bear = 6
        else:
            bear = 7

        picks.append({
            'name': _name,
            'ts_code': _ts,
            'action': action,
            'confidence': confidence,
            'reason': f'AI降级-数据评估(env={env_score},inst={inst_score:.0f},grade={inst_grade})',
            'entry_price': extras.get('entry_zone', []),
            'stop_loss': extras.get('stop_loss', 0),
            'bear_case': ['AI系统降级，建议结合Pipeline评分人工复核'],
            'bear_score': bear,
            'sentiment_score': 0.0,
            'sentiment_label': 'NEUTRAL',
        })

    # 按 confidence 排序，选 best_pick
    picks.sort(key=lambda x: x['confidence'], reverse=True)
    best = picks[0]['ts_code'] if picks and picks[0]['action'] == 'BUY' else None

    return {
        'market_ok': env_score > 30,
        'market_comment': f'AI降级-数据驱动(env={env_score})',
        'picks': picks,
        'best_pick': best,
        'total_position': 20 if env_score >= 50 else 10 if env_score >= 30 else 0,
        'fallback': True,
    }


# ═══════════════════════════════════════════════════════════
# [V14.0-B] 交叉验证（对疑点候选股定向补充搜索 + 二次修正）
# ═══════════════════════════════════════════════════════════

def _cross_validate_picks(decision, stock_data_list, env_info):
    """
    交叉验证：对低信心/高空头分候选股重新搜索最新新闻，
    用 LLM 判断新信息是否改变判断，修正 confidence 和 bear_score。
    """
    from jaeger_core import call_ai_chain_fast, log as _log
    picks = decision.get('picks', [])
    if not picks:
        return decision

    # 筛选需要验证的候选股
    doubt_picks = [p for p in picks
                   if (int(p.get('confidence', 10)) <= 5 or
                       int(p.get('bear_score', 0)) >= 7 or
                       p.get('action') == 'BUY')]

    if not doubt_picks:
        _log("✅ [交叉验证] 无需验证的候选股", module='Brain-XV')
        return decision

    _log(f"🔄 [交叉验证] {len(doubt_picks)}只候选股需要二次验证", module='Brain-XV')

    try:
        from jaeger_keyword_optimizer import optimize_stock_keywords, search_latest_news
    except ImportError:
        _log("⚠️ [交叉验证] jaeger_keyword_optimizer 未找到，跳过", module='Brain-XV')
        return decision

    validated_count = 0

    for pick in doubt_picks:
        name = pick.get('name', '?')
        ts_code = pick.get('ts_code', '')
        action = pick.get('action', '')
        confidence = int(pick.get('confidence', 5))
        bear_score = int(pick.get('bear_score', 5))

        try:
            # 1. 关键词扩展
            keywords = optimize_stock_keywords(name)

            # 2. 搜索最新新闻
            fresh_news = search_latest_news(keywords, limit=5)
            if not fresh_news:
                pick['cross_validated'] = True
                pick['xv_note'] = '无新增新闻'
                continue

            news_titles = '\n'.join([f"- {n['title']}" for n in fresh_news])

            # 3. LLM 交叉验证
            xv_prompt = f"""你是投资决策的质量审核员。初步决策如下：
- 股票: {name}({ts_code})
- 动作: {action}
- 信心: {confidence}/10
- 风险: {bear_score}/10
- 理由: {pick.get('reason', '')}

最新搜索到的新闻：
{news_titles}

问题：这些新信息是否改变你对该股的判断？
- 如果利好被确认/强化 → adjust_confidence 为正数
- 如果发现被忽略的利空 → adjust_bear 为正数
- 如果信息已过时/无关 → 都为 0

输出 JSON: {{"adjust_confidence": 0, "adjust_bear": 0, "note": "修正原因"}}
只输出 JSON，不要其他文字。"""

            import re as _re
            raw = call_ai_chain_fast(xv_prompt, timeout=20, module='Brain-XV')
            if raw:
                m = _re.search(r'\{.*?\}', raw, _re.DOTALL)
                if m:
                    import json as _json
                    revision = _json.loads(m.group())
                    adj_c = int(revision.get('adjust_confidence', 0))
                    adj_b = int(revision.get('adjust_bear', 0))
                    note = revision.get('note', '')

                    # 应用修正（限幅：每次最多 ±2）
                    adj_c = max(-2, min(2, adj_c))
                    adj_b = max(-2, min(2, adj_b))

                    if adj_c != 0 or adj_b != 0:
                        old_c, old_b = confidence, bear_score
                        pick['confidence'] = max(1, min(10, confidence + adj_c))
                        pick['bear_score'] = max(1, min(10, bear_score + adj_b))
                        pick['cross_validated'] = True
                        pick['xv_note'] = note
                        pick['xv_adj'] = f'conf {old_c}→{pick.get("confidence", 5)}, bear {old_b}→{pick.get("bear_score", 5)}'

                        # [P2] 交叉验证后也要执行空头对抗
                        new_bear = int(pick.get('bear_score', 5))
                        if new_bear >= 9 and pick.get('action', '') != 'REJECT':
                            pick['action'] = 'REJECT'
                            pick['xv_override'] = f'交叉验证后bear={new_bear}≥9→REJECT'
                        elif new_bear >= 7 and pick.get('action', '') == 'BUY':
                            pick['action'] = 'WATCH'
                            pick['xv_override'] = f'交叉验证后bear={new_bear}≥7→WATCH'

                        _log(f"  📊 [XV] {name}: {pick.get('xv_adj', '')} | {note}",
                             module='Brain-XV')
                        validated_count += 1
                    else:
                        pick['cross_validated'] = True
                        pick['xv_note'] = note or '新信息未改变判断'
                else:
                    pick['cross_validated'] = True
                    pick['xv_note'] = '验证结果解析失败'
            else:
                pick['cross_validated'] = True
                pick['xv_note'] = 'LLM调用失败'

        except Exception as e:
            pick['cross_validated'] = True
            pick['xv_note'] = f'验证异常: {str(e)[:50]}'
            _log(f"  ⚠️ [XV] {name}: {e}", module='Brain-XV')

    _log(f"✅ [交叉验证] 完成 | {validated_count}/{len(doubt_picks)}只被修正",
         module='Brain-XV')
    return decision


def ai_decision(auction_summary, stock_data_list, env_info):
    """
    两步AI (Gemini 3 Pro + 数据驱动):
    1. 量价结构分析 → JSON决策
    2. 投研语气 → 微信推送
    """
    print(f"🤖 [阶段1] 量价结构分析(V14.3)...")

    stock_sections = ""
    for i, (name, data_text, extras) in enumerate(stock_data_list, 1):
        zt_tag = "⚡昨涨停" if extras.get('is_prev_zt', False) else ""
        _fscore = extras.get('factor_score', '?')
        _fsignal = extras.get('factor_signal', '')
        _theory = extras.get('theory_detail', '')
        _theory_line = f"五理论: {_theory}\n" if _theory else ""
        _sentiment = extras.get('news_sentiment_text', '')
        _sentiment_line = f"{_sentiment}\n" if _sentiment else ""
        _alpha = extras.get('alpha_warning', '')
        _alpha_line = f"{_alpha}\n" if _alpha else ""

        _entry = extras.get('entry_zone', [])
        _sl = extras.get('stop_loss', 0)
        _tgt = extras.get('target', 0)
        _zone_line = f"策略区间: 进场{_entry} | 止损{_sl} | 目标{_tgt}\n" if _entry else ""
        # V12.4: 交易风格标签
        _trade_style = extras.get('trade_style', 'swing')
        _style_tag = "[短线T+1]" if _trade_style == 'short_term' else "[波段T+3~10]"
        _sector_info = ""
        if extras.get('sector'):
            _sector_info = f" | 板块:{extras.get('sector','')}({extras.get('sector_chg',0):+.1f}%)"
        stock_sections += (
            f"\n--- 第{i}只: {name} {_style_tag} | 系统分:{extras.get('composite_score','?')} | 因子分:{_fscore} {zt_tag}{_sector_info}\n"
            f"因子信号: {_fsignal}\n"
            f"{_theory_line}"
            f"{_sentiment_line}"
            f"{_alpha_line}"
            f"{_zone_line}"
            f"高开:{extras.get('pct_chg','?')}% | 金额:{extras.get('auction_amount_wan','?')}万 | "
            f"换手:{extras.get('auction_turnover','?')}%\n"
            f"{data_text}\n"
        )

    env_desc = env_info.get('env_desc', '未知')
    # V6.1: 注入历史策略洞察
    feedback_ctx = ""
    try:
        from yoga_analyzer import load_strategy_adj
        sa = load_strategy_adj()
        if sa and sa.get('insights'):
            fb_lines = ["[历史战绩洞察]"]
            fb_lines.append(f"样本{sa.get('sample_count',0)}笔 胜率{sa.get('overall_win_rate',0):.0f}%")
            for s in sa['insights'][:5]:
                fb_lines.append(f"- {s}")
            feedback_ctx = "\n".join(fb_lines)
    except:
        pass

    env_score = env_info.get('env_score', '50')

    # V6.0: 情报上下文
    intel_ctx = ""
    if INTEL_OK:
        try:
            intel_ctx = yoga_loader.get_intel_context()
            if intel_ctx:
                print(f"📡 情报已加载 ({len(intel_ctx)}字)")
        except:
            pass

    # V12.6: 市场叙事上下文（全局视野）
    narrative_ctx = ""
    if NARRATIVE_OK:
        try:
            narrative_ctx = get_narrative_context()
            if narrative_ctx:
                print(f"🧩 叙事已加载 ({len(narrative_ctx)}字)")
        except:
            pass

    # [V14.0-P] 加载消息预判叙事
    prediction_ctx = ""
    if PREDICTION_OK:
        try:
            prediction_ctx = get_prediction_context()
            if prediction_ctx:
                narrative_ctx = (narrative_ctx or '') + '\n' + prediction_ctx
                print(f"🔮 消息预判已注入 ({len(prediction_ctx)}字)")
        except:
            pass

    # V12.3: 板块轮动上下文
    # P5.1: 信号追踪反馈
    signal_feedback_ctx = ''
    if SIGNAL_FEEDBACK_OK:
        try:
            signal_feedback_ctx = get_signal_feedback()
            if signal_feedback_ctx:
                print(f"📡 信号反馈已加载 ({len(signal_feedback_ctx)}字)")
        except Exception:
            pass

    # V13.5-A: 信号追踪校准反馈
    calibration_warning = ''
    try:
        calibration_warning = get_signal_calibration_warning()
        if calibration_warning:
            print(f"⚠️ 校准反馈已加载 ({len(calibration_warning)}字)")
    except Exception:
        pass

    # P5.2: 因子交叉验证
    cross_val_ctx = ''
    if CROSS_VAL_OK:
        try:
            cross_val_ctx = get_cross_validation_context()
            if cross_val_ctx:
                print(f"🔀 因子交叉验证已加载 ({len(cross_val_ctx)}字)")
        except Exception:
            pass

    # P6.1: FinBERT 情绪面
    finbert_ctx = ''
    if FINBERT_OK:
        try:
            finbert_ctx = get_sentiment_summary()
            if finbert_ctx:
                print(f"🧠 FinBERT 情绪已加载 ({len(finbert_ctx)}字)")
        except Exception:
            pass

    # P6.3: GARCH 波动率
    garch_ctx = ''
    if GARCH_OK:
        try:
            garch_ctx = get_volatility_context()
            if garch_ctx:
                print(f"📈 GARCH 波动率已加载 ({len(garch_ctx)}字)")
        except Exception:
            pass

    # P8: 晨间发酵推演 (V13.1)
    morning_ferment_ctx = ''
    if MORNING_OK:
        try:
            morning_ferment_ctx = get_morning_narrative_context()
            if morning_ferment_ctx:
                print(f"🌅 晨间发酵已加载 ({len(morning_ferment_ctx)}字)")
        except Exception:
            pass

    # P9: 逻辑线选股推荐 (V13.1)
    logic_picks_ctx = ''
    if LOGIC_OK:
        try:
            logic_picks_ctx = get_logic_picks_context()
            if logic_picks_ctx:
                print(f"🎯 逻辑线推荐已加载 ({len(logic_picks_ctx)}字)")
        except Exception:
            pass

    # P12: 资金合力检测
    capital_ctx = ''
    if CAPITAL_OK:
        try:
            capital_ctx = get_capital_convergence_context()
            if capital_ctx:
                print(f"💰 资金合力已加载 ({len(capital_ctx)}字)")
        except Exception:
            pass

    # P10: 叙事生命周期
    lifecycle_ctx = ''
    if LIFECYCLE_OK:
        try:
            lifecycle_ctx = get_lifecycle_context()
            if lifecycle_ctx:
                print(f"📜 叙事生命周期已加载 ({len(lifecycle_ctx)}字)")
        except Exception:
            pass

    sector_ctx = ""
    if SECTOR_OK:
        try:
            _sector_data = jaeger_sector_rotation.analyze_sector_rotation()
            sector_ctx = jaeger_sector_rotation.get_sector_context(_sector_data)
            if sector_ctx:
                print(f"🔥 板块数据已加载 ({_sector_data.get('total_sectors', 0)}个板块)")
        except Exception as e:
            print(f"⚠️ 板块数据加载失败: {e}")

    # --- 第1步: 数据驱动结构化分析 JSON (V14.3: 精简版) ---
    json_prompt = f"""你是一位资深A股短线交易分析师，擅长量价分析和游资手法判读。
请对以下候选股进行数据驱动的独立分析，给出操作建议。

## 交易目标
低吸不追高，T+1或T+2确保获得3%+收益实现复利。偶尔可持仓不超过4天以提高胜率。

## A股游资心法
【市场情绪四阶段】
- 低位试错期：赚钱效应极弱，题材首板失败率高 → 轻仓试错
- 主升期：龙头题材形成，资金跟风强 → 重仓追龙头
- 高位震荡期：龙头分歧，穿越不确定 → 轻仓或空仓
- 主跌期：亏钱效应蔓延 → 空仓等待

【换手量能判断（极重要）】
- 放量涨停板（换手充分）：前期套利盘已出，新进者同起跑线 → 高性价比，错=小亏，对=10%+
- 缩量涨停板：浮盈锁仓多，稍有风吹草动全砸 → 低性价比，成=+10%，败=-10%
- 连板换手板板充分 = 可高度延续；一字板密集 = 换手缺失 = 衰竭预警

【龙头选择法则】
- 最强板块中率先涨停的品种 = 首选（无替代）
- 题材具备想象空间（政策支持+市值适中+流动性好）才有高度
- 龙头买，龙二不买（分歧时龙二更快崩）
- 大盘大跌时逆势涨停封死 = 偷袭板，次日溢价最高

【空仓纪律（最重要的一条）】
- 5日均线下方 → 仓位不超过20%（明王心法铁律）
- 大盘处于主跌趋势 → 所有买入操作暂停
- 涨跌停比/个股涨跌温度低于50 → 不进场（落升一阳拂穴手）
- 没有赚钱效应催化 → 空仓等待，空仓是主动进攻策略

【龙虎榜与资金识别】
- 多个大游资集体上榜 → 往往是行情终点（接盘风险高）
- 真正主力不上龙虎榜（多账户分仓）
- 上榜属情绪引导，以量价确认为主要判断依据

## 大盘环境
评分:{env_score}/100 | {env_desc}
（外围环境不安全时，不应进场操作）

## 候选股数据
{stock_sections}

## 交易模式识别（V12.4 双模式）
每只候选股标注了交易风格标签:
- [短线T+1]: 催化剂驱动的短期机会
  · 评估重点: 催化剂新鲜度、板块热度、振幅空间、龙头地位
  · 重点看量价配合和板块热度
  · 乖离率标准放宽: MA5 < 12% 即可（短线允许追板块龙头）
  · PE/ROE 降为参考（催化剂驱动可接受高PE）
  · 重点问: 该板块是否在主升期？该股是龙头还是跟风？催化剂是否已被定价？

- [波段T+3~10]: 结构性机会
  · 沿用 ISQ 完整分析 + 量价趋势
  · 乖离率严格: MA5 < 8%
  · 基本面权重高

## 分析要求（ISQ三层分析框架 + 量价趋势）

**请先逐只独立分析（Map），再交叉对比排序（Reduce）。**

对每只候选股，按以下结构化框架分析:

### 第一层: I — Information（信息面）
- 当前最关键的驱动因素是什么？（财报、政策、舆情、资金）
- 如果有舆情数据，情感倾向是否与技术面一致？
- 信息来源是否可靠？是一手消息还是市场传闻？

### 第二层: S — Structure（结构面 · 量价趋势）
- 近30日量价趋势：放量上涨/缩量回调/横盘整理/放量下跌
- 均线排列：多头排列(MA5>MA10>MA20)/空头排列/交叉
- 关键支撑位和压力位（近期高低点、均线）
- **传导链分析**: 该股票所在产业链的上下游关系，利好/利空如何从政策→行业→个股传导？

### 第三层: Q — Quality（定价面 · 预期差）
- **是否已被定价？** 如果近5个交易日已涨超5%，利好可能已被市场消化，需降低confidence
- 如果利好出来但股价未明显反应，说明预期差大，可能是低吸机会
- 当前价格相对进场区间的位置：偏低（有安全边际）还是偏高（追高风险）
- 机构评分与市场表现是否存在背离？（高评分但股价阴跌 = 注意风险）

## 输出JSON (严格只输出JSON)
{{
  "market_ok": true或false,
  "market_comment": "一句话环境研判",
  "picks": [
    {{
      "ts_code": "代码",
      "name": "名称",
      "action": "BUY"或"WATCH"或"REJECT",
      "confidence": 1-10,
      "structure_summary": "一句话量价趋势判断",
      "catalyst": "当前最关键驱动因素（一句话）",
      "transmission_chain": "传导路径如: 政策利好→行业需求↑→该股产能释放",
      "priced_in": true或false（利好是否已被股价消化）,
      "reason": "核心操作理由（须结合ISQ三层分析）",
      "entry_price": "建议买入价或区间",
      "stop_loss": "止损价(关键支撑下方)",
      "target": "目标价(阻力位或通道投影)",
      "risk_reward": "如1:3",
      "hold_days": "T+1/T+2/T+3",
      "position_pct": 仓位百分比如20,
      "invalidation": "什么信号出现则推翻判断",
      "checklist": {{
        "trend": "✅多头/⚠️盘整/❌空头",
        "bias": "✅低吸区(乖离<3%)/⚠️合理(3-5%)/❌追高(>5%)",
        "volume": "✅缩量回调/⚠️量能正常/❌放量杀跌",
        "fundamental": "✅ROE>10%且PE合理/⚠️一般/❌高估或亏损",
        "emotion": "✅冷淡底部/⚠️平稳/❌过热狂热",
        "sector": "✅热门板块/⚠️中性/❌冷门或退潮"
      }},
      "bear_case": ["反面理由1（实质性风险）", "反面理由2（实质性风险）"],
      "bear_score": 整数1-10（≥7自动WATCH，≥9自动REJECT）,
      "sentiment_score": 浮点数-1.0到1.0（标准化情绪评分:-1.0极度看空,0中性,+1.0极度看多,精确到小数点后1位）,
      "sentiment_label": "BULLISH/BEARISH/NEUTRAL"（综合情绪标签）}}
    }}
  ],
  "best_pick": "最佳标的ts_code或null",
  "total_position": 总仓位百分比
}}

{f"""## 情报参考
{intel_ctx}

战术价位须体现在entry_price/stop_loss中；基本面利好利空须影响confidence。
""" if intel_ctx else ""}
{f"""{f"""## 市场叙事推演参考（V12.6）
{narrative_ctx}

⚠️ 重要：叙事推演是对全市场逻辑线的宏观判断。
- 如果候选股处于"假主线套利"逻辑线中 → confidence -1
- 如果候选股处于"真主线启动"逻辑线中 → confidence +1
- 如果叙事判断"无主线混沌" → 整体保持谨慎，total_position不超过20
- 关注叙事中的"资金扩散度"判断：扩散度低=情绪炒作，不追
""" if narrative_ctx else ""}
## 板块轮动参考（V12.3）
{sector_ctx}

候选股若属于当日涨幅前10板块 → checklist.sector标✅热门板块，confidence +1
候选股若属于当日跌幅板块 → checklist.sector标❌冷门或退潮，confidence -1
候选股为板块龙头（领涨股）→ 龙头溢价，confidence +2
""" if sector_ctx else ""}
{f"""## 🧠 新闻情绪预筛选（P6.1 FinBERT/hybrid）
{finbert_ctx}
""" if finbert_ctx else ""}
{f"""## 📈 波动率前瞻（P6.3 GARCH）
{garch_ctx}
""" if garch_ctx else ""}
{f"""## ⚠️ 信号追踪反馈（P5.1）
{signal_feedback_ctx}
{calibration_warning}
""" if (signal_feedback_ctx or calibration_warning) else ""}
{f"""## 🌅 晨间发酵推演（P8 V13.1）
{morning_ferment_ctx}

- 逻辑线加速发酵/继续发酵 → 相关候选股 confidence +1
- 逻辑线边际衰减/逻辑否定 → 相关候选股 confidence -1
""" if morning_ferment_ctx else ""}
{f"""## 🎯 逻辑线选股推荐（P9 V13.1）
{logic_picks_ctx}

注意：以上推荐仅供参考，不替代你的独立分析。候选股如出现在推荐列表中，可作为额外加分项(confidence +1)。
""" if logic_picks_ctx else ""}
{f"""## 💰 资金合力检测（P12 V13.1）
{capital_ctx}

- 合力≥70分(3渠道确认): 叙事可信，相关候选股 confidence +2
- 合力40~70(2渠道确认): 叙事待验证，保持中性
- 合力<40(1渠道或0): 叙事缺乏资金支撑，candidate confidence -1
""" if capital_ctx else ""}
{f"""## 📜 叙事生命周期（P10 V13.1）
{lifecycle_ctx}

- 诞生/验证/加速阶段(可操作窗口): 可适度参与
- 高潮阶段: 不追高，已持有可逐步止盈
- 分歧/衰减阶段(危险窗口): 相关候选股 confidence -1
""" if lifecycle_ctx else ""}
## 决策纪律（数据+游资双重验证）
- BUY最多2只，宁缺毋滥
- 均线空头排列且放量下跌 → REJECT
- confidence低于5 → 不应该BUY
- 缩量反弹无量能确认 → 降低confidence
- 大盘恐慌(env<30) → total_position不超过10
- 量价背离严重就全部REJECT
- 风险回报比至少1:3
- 若priced_in=true（利好已消化），confidence自动-2，不应BUY
- 近5日涨幅>8%且无明确新催化 → WATCH而非BUY（追高风险）
- 舆情明确negative且技术面无支撑 → REJECT
- 仓位风险控制在账户1-2%以内

【空头对抗规则（必须执行）】
- 每只候选必须强制输出 bear_case（不允许为空，至少写2条反面理由）
- bear_score ≥ 8 → 自动降级为 WATCH（即使多头逻辑完美）
- bear_score ≥ 9 → 自动 REJECT（仅在bear证据确凿时给9分）
- 如果 bear_case 与 reason 逻辑矛盾（如同时看多看空同一因素）→ confidence -2

【情绪量化评分（P4.2 AlphaEar 借鉴）】
- sentiment_score 必须输出，范围 -1.0 到 +1.0
- sentiment_score 应综合考量: 技术面趋势 + 基本面质量 + 新闻/舆情面 + 资金面
- 评分参考: +0.7以上=强烈看多, +0.3~0.7=温和看多, -0.3~+0.3=中性, -0.7~-0.3=温和看空, -0.7以下=强烈看空
- sentiment_score 与 action 应一致: BUY时score>0, REJECT时score<0, WATCH时score可正可负
- 如果 sentiment_score < -0.3 但 action=BUY → 矛盾，confidence -2

【游资心法决策过滤（额外否决条件）】
- 缩量涨停（换手不充分） → confidence -2，高度警惕次日炸板
- 5日线下方且大盘弱 → total_position上限降至20%
- 板块热点已有亏钱效应（连续炸板 > 2次） → 该板块全部REJECT
- 题材无想象空间（旧逻辑、散兵游勇） → confidence -1
- 龙头评分：若候选股为龙二/龙三（非板块首板） → confidence -1
- 大盘指数跌幅>1%当日 → 关注逆势涨停偷袭板，此类可+1 confidence
- 若markers出现换手充分+龙头逻辑强 → confidence +1（游资放量溢价高

【V12.3 乖离率硬门槛（代码强制执行，不可覆盖）】
- 乖离MA5 > 8%: 直接REJECT，无论其他条件多好（追高=找死）
- 乖离MA5 > 5%: confidence自动-3，最多WATCH不可BUY
- 乖离MA5 < 0%且>-3%: 低吸好位置，confidence +1
- 乖离MA20 > 15%: 直接REJECT（极度高估）

【V12.3 情绪阶段（换手率量化判断）】
- 换手率<0.5%（冷淡底部）: 潜在底部区域，逆向布局机会 → confidence +1
- 换手率2-5%（升温活跃）: 不宜追高进场
- 换手率>5%（过热警惕）: confidence -2，高换手=散户涌入
- 换手率>10%（狂热顶部）: 直接REJECT，通常为短期顶部

【V12.3 基本面硬校验】
- PE为负（亏损）且无明确扭亏催化 → confidence -2
- PE > 200倍 → 标记"高估值风险"，非强势趋势不BUY
- ROE < 5%（盈利能力弱）→ confidence -1
- 营收增速为负且净利增速为负 → confidence -2（基本面恶化）

【V12.3 检查清单要求】
- 每只股票必须输出6项checklist（trend/bias/volume/fundamental/emotion/sector）
- 每项用"✅/⚠️/❌"标注状态
- checklist中有3项以上❌ → 必须REJECT

【V12.4 加分规则（平衡否决，防止全REJECT）】
- 板块当日涨幅 > 3% 且该股为龙头 → confidence +2
- 催化剂为今日新发（24小时内）→ confidence +1
- 乖离 MA5 在 -3%~0%（完美低吸区）→ confidence +1
- 基本面 ROE > 15% 且 PE < 30（白马特征）→ confidence +1
- 换手率 0.5-2%（健康活跃）→ confidence +1
- 机构评分 > 70 → confidence +1
- [短线T+1]振幅 > 5% → confidence +1（短线空间充足）

【V14.2 BUY决策鼓励（防止过度保守）】
- confidence ≥ 5 且 bear_score ≤ 6 即可给予 BUY（不必非要confidence≥6）
- 如果某只股票的ISQ三层分析同时为正面 → confidence +2
- 如果env_score ≥ 60 且 该股处于放量突破/缩量回踩阶段 → confidence +2
- 在牛市(env>60)中，系统应倾向于BUY而非WATCH，适度承担风险才能赚钱
- 「错过一次好的买入机会」的代价 = 「错误买入一次」的代价。不要单方面规避风险

【V12.4 最小输出保障】
- 震荡市（env 30-60）: 必须至少输出 1 只 WATCH 或 BUY（附条件单），不可全部REJECT
- 牛市（env > 60）: 必须至少输出 1 只 BUY
- 熊市（env < 30）: 允许全部 REJECT
- 如果所有候选都不够好，选出"最不差的那只"标注为WATCH，
  并在reason中标明"条件进场：需等放量突破XX价位/需等回调至XX再介入"
- [短线T+1]候选和[波段T+3~10]候选至少各有1只进入WATCH或BUY（如果候选池中两类都有）"""

    json_result = call_qwen_thinking_brain(json_prompt, timeout=300, budget=8192) or call_deepseek(json_prompt, timeout=180)

    decision = None
    if json_result:
        try:
            # 清理可能的markdown标记
            clean = json_result.strip()
            # V14.2: 增强 JSON 提取 — 从markdown/文本中提取JSON
            if clean.startswith('```'):
                clean = clean.split('\n', 1)[1] if '\n' in clean else clean[3:]
            if clean.endswith('```'):
                clean = clean[:-3]
            clean = clean.strip()
            # 如果不是以 { 开头，尝试从文本中提取JSON
            if not clean.startswith('{'):
                import re as _re
                _json_match = _re.search(r'\{[\s\S]*"picks"[\s\S]*\}', clean)
                if _json_match:
                    clean = _json_match.group()
                    print("📎 从非JSON文本中提取到JSON块")
            decision = json.loads(clean)

            # ── V13.5-B: 复合因子修正 bear_score ────
            if ALPHA_ENABLED:
                for pick in decision.get('picks', []):
                    _ts = pick.get('ts_code', '')
                    _alpha_warn = ''
                    for _sname, _sdata, _sextras in stock_data_list:
                        if _ts in _sname:
                            _alpha_warn = _sextras.get('alpha_warning', '')
                            break
                    if _alpha_warn and '复合因子' in _alpha_warn:
                        # 解析复合因子的 bear 修正值
                        _old_bear = int(pick.get('bear_score', 0) or 0)
                        _adj = 0
                        if '超卖反弹' in _alpha_warn:
                            _adj = min(_adj, -2)
                        if '恐慌底部' in _alpha_warn:
                            _adj = min(_adj, -1)
                        if '缩量蓄力' in _alpha_warn:
                            _adj = min(_adj, -1)
                        if '量价顶背离' in _alpha_warn:
                            _adj = max(_adj, 1)
                        if '趋势加速' in _alpha_warn:
                            pass  # 不修正 bear，仅提示
                        if _adj != 0:
                            _new_bear = max(1, _old_bear + _adj)
                            pick['bear_score_alpha_adj'] = f'{_old_bear}→{_new_bear}(复合因子{_adj:+d})'
                            pick['bear_score'] = _new_bear
                            _name = pick.get('name', _ts)
                            print(f"   📊 [V13.5-B] {_name}: bear {_old_bear}→{_new_bear} (复合因子修正{_adj:+d})")
                    elif _alpha_warn:
                        # 兜底：基础因子超卖修正（向后兼容）
                        _has_oversold = ('超卖' in _alpha_warn or '极端偏低' in _alpha_warn)
                        _has_accumulation = ('涨量跌缩' in _alpha_warn or 'cord' in _alpha_warn.lower())
                        _old_bear = int(pick.get('bear_score', 0) or 0)
                        if _has_oversold and _old_bear >= 7:
                            _reduction = 2 if _has_accumulation else 1
                            pick['bear_score'] = max(1, _old_bear - _reduction)
                            pick['bear_score_alpha_adj'] = f'{_old_bear}→{pick.get("bear_score", 5)}(基础因子超卖-{_reduction})'
                            _name = pick.get('name', _ts)
                            print(f"   📊 [V13.5-B] {_name}: bear {_old_bear}→{pick.get('bear_score', 5)} (基础因子超卖修正)")

            # ── V13.5-C: 进化规则自动修正 bear_score ────
            for pick in decision.get('picks', []):
                _ts = pick.get('ts_code', '')
                _alpha_warn = ''
                for _sname, _sdata, _sextras in stock_data_list:
                    if _ts in _sname:
                        _alpha_warn = _sextras.get('alpha_warning', '')
                        break
                if _alpha_warn and 'bear_score_alpha_adj' not in pick:
                    # 只有复合因子/基础因子都没修正过的，才用进化规则
                    _evo_adj = get_evolution_bear_adjustment(_ts, _alpha_warn)
                    if _evo_adj != 0:
                        _old_bear = int(pick.get('bear_score', 0) or 0)
                        _new_bear = max(1, _old_bear + _evo_adj)
                        pick['bear_score'] = _new_bear
                        pick['bear_score_alpha_adj'] = f'{_old_bear}→{_new_bear}(进化规则{_evo_adj:+d})'
            # ────────────────────────────────────────────────────────────

            # ── V13.5-D: 组合层风控（板块集中度 + BUY数量上限）────
            buy_picks = [p for p in decision.get('picks', []) if p.get('action') == 'BUY']
            if len(buy_picks) > 3:
                # 最多同时推荐3只BUY，超出的按bear_score从高到低降级为WATCH
                buy_picks_sorted = sorted(buy_picks, key=lambda x: int(x.get('bear_score', 0) or 0), reverse=True)
                for _bp in buy_picks_sorted[3:]:
                    pass  # 不强制：超过3只时仅警告，让用户自行选择
                if len(buy_picks) > 3:
                    print(f"   ⚠️ [V13.5-D] 组合提醒: {len(buy_picks)}只BUY信号，建议精选≤3只分散建仓")

            # 板块集中度检查
            _sector_map = {}
            for p in buy_picks:
                _sector = p.get('sector', p.get('industry', '未知'))
                _sector_map.setdefault(_sector, []).append(p.get('name', p.get('ts_code', '?')))
            for _sec, _names in _sector_map.items():
                if len(_names) >= 2 and _sec != '未知':
                    print(f"   ⚠️ [V13.5-D] 板块集中: {_sec}板块有{len(_names)}只BUY({','.join(_names)})，注意分散风险")
            # ────────────────────────────────────────────────────────────

            # ── P2: 空头对抗规则强制执行（代码层保障，不依赖LLM自觉）────
            bear_overrides = 0
            for pick in decision.get('picks', []):
                bear_score = int(pick.get('bear_score', 0) or 0)
                action = pick.get('action', '')
                name = pick.get('name', pick.get('ts_code', '?'))
                if bear_score >= 9 and action != 'REJECT':
                    pick['action'] = 'REJECT'
                    pick['p2_override'] = f'bear_score={bear_score}≥9→强制REJECT'
                    print(f"   🔴 [P2] {name}: bear_score={bear_score} → 强制REJECT")
                    bear_overrides += 1
                elif bear_score >= 8 and action == 'BUY':
                    pick['action'] = 'WATCH'
                    pick['p2_override'] = f'bear_score={bear_score}≥8→降级WATCH'
                    print(f"   🟡 [P2] {name}: bear_score={bear_score} → 降级WATCH")
                    bear_overrides += 1
            if bear_overrides:
                print(f"   ⚔️  [P2 Red-Blue] {bear_overrides}只因bear_score被强制降级")
            # ────────────────────────────────────────────────────────────

            print(f"✅ 量价分析完成")
            print(f"   市场: {'适合操作' if decision.get('market_ok') else '不适合'}")
            for p in decision.get('picks', []):
                phase = p.get('structure_summary', '?')
                print(f"   {p.get('name','?')}: {p.get('action','?')} | {phase} | 信心:{p.get('confidence','?')}")
        except json.JSONDecodeError as e:
            print(f"⚠️ JSON解析失败: {e}")
            print(f"   原始: {json_result[:200]}")
            # [V14.0-C] 规则化降级决策
            decision = _rule_based_fallback_decision(stock_data_list, env_info)
            print(f"[V14.0-C] 规则降级: {len(decision.get('picks',[]))}只候选股")

    # --- 第2步: 投研语气微信推送 (V14.3) ---
    print(f"🤖 [阶段2] 生成投研操盘笔记...")
    # BUG修复: 从env_info提取盘中实时变量，竞价时段提供安全默认值
    index_realtime = env_info.get("index_realtime", "竞价阶段暂无")
    intraday_score = env_info.get("intraday_score", "N/A")
    live_regime = env_info.get("live_regime", "N/A")

    if decision:
        decision_text = json.dumps(decision, ensure_ascii=False, indent=2)
    else:
        decision_text = "AI结构化决策失败，以下为原始数据"

    readable_prompt = f"""你是一位资深A股短线分析师，深谙游资心法。基于以下分析结果，生成一段简洁的微信推送操盘笔记。

分析结果:
{decision_text}

大盘环境: {env_desc} (评分:{env_score})
盘中指数动态: {index_realtime}（盘中评分:{intraday_score} 融合评级:{live_regime}）

格式要求:
## 🌡️ 市场环境
一句话评估大盘环境

## 📊 操盘研判
对每只股票:
- [BUY/WATCH/REJECT] **股票名**: 阶段判断 | 关键事件 | 结构研判
- 入场:{{entry_price}} | 止损:{{stop_loss}} | 目标:{{target}} | 风险回报:{{risk_reward}}
- 持仓:{{hold_days}} | 推翻条件:{{invalidation}}

## 🎯 今日操作
- 是否操作 + 首选 + 仓位
- 止损纪律
- 复利目标: T+1/T+2 赚3%+

风格: 冷静、精准、自信的操盘指导。不要废话。"""

    # readable_prompt: 微信推送格式化，速度优先 → 用 Qwen-Max
    readable_result = call_qwen_brain(readable_prompt, timeout=60) or call_deepseek(readable_prompt, timeout=120)

    return decision, readable_result


# ==========================================
# 阶段4: 保存推荐记录 (供收盘回测)
# ==========================================
def save_track_record(decision, env_info):
    """保存今日AI推荐记录，收盘后回测用"""
    os.makedirs(TRACK_PATH, exist_ok=True)
    today = datetime.now().strftime('%Y%m%d')
    track_file = os.path.join(TRACK_PATH, f'pick_{today}.json')

    # F01: 规范化decision中每个pick的数值字段（确保Backtest能正确读取）
    if decision and decision.get('picks'):
        for pick in decision['picks']:
            # entry_price确保是数字（Brain可能给"10.5元附近"这样的字符串）
            ep_raw = pick.get('entry_price', '')
            if isinstance(ep_raw, str):
                import re as _re
                nums = _re.findall(r'[\d.]+', str(ep_raw))
                # P01: 规范化decision中每个pick
                pick['entry_price_num'] = float(nums[0]) if nums else 0
            else:
                pick['entry_price_num'] = float(ep_raw) if ep_raw else 0
            # stop_loss同理
            sl_raw = pick.get('stop_loss', '')
            if isinstance(sl_raw, str):
                import re as _re
                nums = _re.findall(r'[\d.]+', str(sl_raw))
                pick['stop_loss_num'] = float(nums[0]) if nums else 0
            else:
                pick['stop_loss_num'] = float(sl_raw) if sl_raw else 0

    record = {
        'date': today,
        'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'env_score': env_info.get('env_score', '?'),
        'env_desc': env_info.get('env_desc', '?'),
        'decision': decision,
        'result': None  # 收盘后由回测模块填入
    }

    with open(track_file, 'w', encoding='utf-8') as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    print(f"📝 推荐记录已保存: {track_file}")
    return track_file



# ============================================================
# P4.3: InvestmentSignal 自动存储（AlphaEar 借鉴）
# ============================================================
def save_investment_signals(decision, env_info):
    """
    P4.3: 将 Brain picks 转换为标准化 InvestmentSignal 格式
    为后续信号追踪（P5 Signal Tracker）预留接口
    
    InvestmentSignal Schema (参考 AlphaEar):
    - signal_id: 唯一标识
    - title: 信号标题
    - sentiment_score: -1.0~1.0 情绪评分
    - confidence: 1-10 置信度
    - action: BUY/WATCH/REJECT
    - transmission_chain: 传导链
    - bear_case: 反面论点
    - impact_tickers: 影响标的
    - status: ACTIVE/STRENGTHENED/WEAKENED/FALSIFIED
    """
    if not decision or not decision.get('picks'):
        return

    today = datetime.now().strftime('%Y%m%d')
    signals = []

    for i, pick in enumerate(decision.get('picks', []), 1):
        ts_code = pick.get('ts_code', '')
        name = pick.get('name', ts_code)
        action = pick.get('action', 'UNKNOWN')

        # 构建 InvestmentSignal
        signal = {
            'signal_id': f"YOGA_{today}_{i:02d}_{ts_code.split('.')[0]}",
            'date': today,
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),

            # 核心信号
            'title': f"{name} {action} | {pick.get('catalyst', pick.get('reason', '')[:30])}",
            'ts_code': ts_code,
            'name': name,
            'action': action,
            'confidence': int(pick.get('confidence', 0) or 0),

            # P4.2 标准化情绪评分
            'sentiment_score': float(pick.get('sentiment_score', 0) or 0),
            'sentiment_label': pick.get('sentiment_label', 'NEUTRAL'),

            # 空头对抗
            'bear_case': pick.get('bear_case', []),
            'bear_score': int(pick.get('bear_score', 0) or 0),

            # 结构分析
            'structure_summary': pick.get('structure_summary', ''),
            'key_events': pick.get('key_events', []),
            'structure_summary': pick.get('structure_summary', ''),

            # 传导链（AlphaEar 核心借鉴）
            'transmission_chain': pick.get('transmission_chain', ''),
            'catalyst': pick.get('catalyst', ''),
            'priced_in': pick.get('priced_in', False),

            # 操作参数
            'entry_price': pick.get('entry_price', ''),
            'stop_loss': pick.get('stop_loss', ''),
            'target': pick.get('target', ''),
            'risk_reward': pick.get('risk_reward', ''),
            'hold_days': pick.get('hold_days', ''),
            'position_pct': pick.get('position_pct', 0),
            'invalidation': pick.get('invalidation', ''),

            # checklist 快照
            'checklist': pick.get('checklist', {}),

            # 环境快照
            'env_score': env_info.get('env_score', 50),
            'env_desc': env_info.get('env_desc', ''),

            # P2 覆盖标记
            'p2_override': pick.get('p2_override', ''),

            # 信号生命周期（P5 Signal Tracker 预留）
            'status': 'ACTIVE',            # ACTIVE/STRENGTHENED/WEAKENED/FALSIFIED
            'status_history': [],           # 状态变更记录
            'tracking_notes': [],           # 追踪备注
        }
        signals.append(signal)

    # 保存
    signal_file = os.path.join(TRACK_PATH, f'signals_{today}.json')
    signal_data = {
        'date': today,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'version': 'P4.3',
        'total_signals': len(signals),
        'market_ok': decision.get('market_ok', False),
        'market_comment': decision.get('market_comment', ''),
        'signals': signals,
    }

    try:
        with open(signal_file, 'w', encoding='utf-8') as sf:
            json.dump(signal_data, sf, ensure_ascii=False, indent=2)
        print(f"📡 [P4.3] InvestmentSignal 已保存: {signal_file} ({len(signals)}条信号)")
    except Exception as e:
        print(f"⚠️ [P4.3] InvestmentSignal 保存失败: {e}")


def push_wechat(title, content):
    # V14.3: 统一使用 jaeger_core 的推送（从 config.json 读取最新 key）
    from jaeger_core import push_wechat as _core_push
    _core_push(title, content, module="Brain")


# ==========================================
# 主流程
# ==========================================

# ============================================================
# 晚场决策：读取 stock_pipeline 的 Top10 + 策略候选
# ============================================================
def run_evening(force=False):
    """
    晚场 AI 决策 (22:00)
    与早场不同，晚场读取 pipeline_report（S1/S2/S6 全策略汇聚结果）
    而非早场的竞价扫描 report_*.csv
    """
    print("=" * 60)
    print("🌙 [Yoga Brain V3.0] 晚场AI决策")
    print(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    pro = init_tushare()
    if not force and not is_trade_day(pro):
        print(f"📅 非交易日，跳过")
        return

    # 1. 读取环境
    env_info = read_env_data()
    try:
        _env_val = int(env_info.get('env_score', 50))
    except (ValueError, TypeError):
        _env_val = 50
    if _env_val <= 15:
        push_wechat("🚨 Yoga | 大盘恐慌，今日空仓", env_info.get('env_desc', '大盘极端弱势'))
        return

    # 2. 读取 pipeline_report (三大策略汇聚结果)
    today_str = datetime.now().strftime('%Y%m%d')
    pipeline_file = os.path.join(TRACK_PATH, f'pipeline_report_{today_str}.json')

    # === V11.3: 文件时效性检查（超过2小时视为过期旧报告）===
    pipeline = None
    if os.path.exists(pipeline_file):
        import time as _t
        _age_sec = _t.time() - os.path.getmtime(pipeline_file)
        if _age_sec > 7200:
            print(f"⚠️ pipeline_report 已过期 ({_age_sec/3600:.1f}h 前生成)，请先运行 stock_pipeline.py")
        else:
            try:
                with open(pipeline_file, 'r', encoding='utf-8') as _pf:
                    pipeline = __import__('json').load(_pf)
            except Exception as _pe:
                print(f"⚠️ pipeline_report 读取失败: {_pe}")
    else:
        print(f"⚠️ pipeline_report 文件不存在: {pipeline_file}")
        print(f"   → 请先运行: python3 stock_pipeline.py --push --top 10")
    # === END V11.3 ===

    if not pipeline or not pipeline.get('top_picks'):
        # 回退到 report_*.csv
        print("⚠️ Pipeline报告不可用，回退到早场模式")
        run(force=force)
        return

    top_picks = pipeline.get('top_picks', [])
    print(f"📊 Pipeline报告: {len(top_picks)} 只 Top 精选")

    # === 舆情情感分析（DeepEar集成）===
    sentiment_data = {}
    try:
        from jaeger_news_sentiment import fetch_and_analyze
        sentiment_data = fetch_and_analyze(top_picks)
        print(f"📰 舆情分析完成: {sum(1 for v in sentiment_data.values() if v.get('news_count',0)>0)} 只有相关新闻")
    except Exception as _se:
        print(f"⚠️ 舆情分析跳过（不影响决策）: {_se}")
    # === END 舆情 ===

    stock_data_list = []
    for i, pick in enumerate(top_picks):
        ts_code = pick.get('code', '')
        # 补全 ts_code 格式
        if ts_code and '.' not in ts_code:
            suffix = '.SH' if ts_code.startswith(('6', '5')) else '.SZ'
            ts_code = ts_code + suffix

        name = pick.get('name', ts_code)
        print(f"📥 [{i+1}/{len(top_picks)}] {name} ({ts_code}) "
              f"src={pick.get('source','')} score={pick.get('inst_score',0):.1f}")

        data_text = fetch_stock_data(pro, ts_code)
        # P1: 从 watchlist 中注入 Feed 空头观点
        _feed_bear = ''
        _feed_bear_score = 0
        _wl = safe_json_load(os.path.join(TRACK_PATH, 'positions.json'), {}).get('watch_list', []) if 'safe_json_load' in dir() else []
        if not _wl:
            try:
                with open(os.path.join(TRACK_PATH, 'positions.json'), 'r') as _pf:
                    _wl = json.load(_pf).get('watch_list', [])
            except Exception:
                _wl = []
        for _fw in _wl:
            if _fw.get('ts_code', '').split('.')[0] == ts_code.split('.')[0]:
                _feed_bear = _fw.get('bear_conclusion', _fw.get('risks', ''))
                _feed_bear_score = float(_fw.get('bear_score', 0) or 0)
                break

        # 修复3: 联动利空持仓精准预警
        _linkage_warn = ''
        try:
            import json as _lkj
            _lk_file = os.path.join(TRACK_PATH, f'global_linkage_{datetime.now().strftime("%Y%m%d")}.json')
            if os.path.exists(_lk_file):
                with open(_lk_file) as _lkf:
                    _lk = _lkj.load(_lkf)
                for _sig in _lk.get('triggered_signals', []):
                    if _sig.get('impact_type') == 'negative':
                        for _sec in _sig.get('impact_sectors', []):
                            _linkage_warn += f"\u26a0\ufe0f{_sig.get('label','')}: {_sec}\u5229\u7a7a; "
        except Exception:
            pass

        extras = {
            'linkage_warning': _linkage_warn,
            'composite_score': round(float(pick.get('inst_score', 0)), 1),
            'source': pick.get('source', ''),
            'factor_score': round(float(pick.get('factor_score', 0)), 1),
            'factor_signal': str(pick.get('factor_signal', '')),
            'entry_zone': pick.get('entry_zone', []),
            'stop_loss': pick.get('stop_loss', 0),
            'target': pick.get('target', 0),
            'theory_detail': pick.get('theory_detail', ''),
            'theory_summary': pick.get('theory_summary', ''),
        }
        # 舆情注入
        _sent = sentiment_data.get(ts_code, {})
        if _sent and _sent.get('news_count', 0) > 0:
            _label_cn = {'positive':'偏正面','negative':'偏负面','neutral':'中性'}.get(_sent.get('label',''),'未知')
            extras['news_sentiment_text'] = (
                f"📰 舆情({_sent['news_count']}条相关): "
                f"情感{_label_cn}({_sent.get('score',0):.2f}) | "
                f"{_sent.get('summary','')}"
            )
        # === V13.5 Alpha 因子异常标注 ===
        if ALPHA_ENABLED:
            try:
                from datetime import timedelta as _td
                _alpha_start = (datetime.now() - _td(days=180)).strftime('%Y%m%d')
                _alpha_daily = safe_fetch(pro.daily, "Alpha日线",
                                          ts_code=ts_code,
                                          start_date=_alpha_start,
                                          end_date=END_DATE)
                if _alpha_daily is not None and len(_alpha_daily) > 60:
                    _alpha_daily = _alpha_daily.sort_values('trade_date').reset_index(drop=True)
                    _alpha_warn = get_alpha_annotation(ts_code, _alpha_daily)
                    if _alpha_warn:
                        extras['alpha_warning'] = _alpha_warn
                        print(f"  📊 Alpha标注: {len(_alpha_warn)}字")
            except Exception as _ae:
                pass  # Alpha 失败不影响主流程

        stock_data_list.append((f"{name}({ts_code})", data_text, extras))
        if i < len(top_picks) - 1:
            import time
            time.sleep(1)

    # 3. AI决策
    print(f"\n{'=' * 60}")
    print("🤖 [晚场AI决策] 基于策略汇聚结果...")
    print(f"{'=' * 60}")

    try:
        env_desc = env_info.get('env_desc', '')
        intel_text = env_info.get('intel_text', '')
        # 直接复用 ai_decision (内含 prompt 构建 + AI 调用)
        result_tuple = ai_decision("", stock_data_list, env_info)
        decision_json = result_tuple[0] if isinstance(result_tuple, tuple) else {}
        result = result_tuple[1] if isinstance(result_tuple, tuple) else str(result_tuple)

        # [V14.0-B] 交叉验证
        if decision_json and isinstance(decision_json, dict) and decision_json.get("picks"):
            try:
                decision_json = _cross_validate_picks(decision_json, stock_data_list, env_info)
                print("[V14.0-B] 交叉验证完成")
            except Exception as _xv_e:
                print(f"[V14.0-B] 交叉验证异常: {_xv_e}")

        if result:
            push_wechat(
                f"🌙 Yoga晚场决策 | {len(top_picks)}只",
                result,
            )
            # 保存结果
            # [V13.5-FIX] decision_json 为空时记录警告
            if not decision_json or not isinstance(decision_json, dict):
                print("⚠️ [晚场] AI 返回未能解析为有效 JSON 决策（可能是模型降级导致）")
                print(f"   原始返回前200字: {str(result)[:200]}")

            result_file = os.path.join(TRACK_PATH, f'brain_evening_{today_str}.json')
            import json as _json
            with open(result_file, 'w', encoding='utf-8') as _f:
                _json.dump({
                    'date': today_str,
                    'mode': 'evening',
                    'pipeline_top': len(top_picks),
                    'decision': decision_json,
                    'ai_result': result,
                    'fallback': decision_json is None,  # [V13.5-FIX] 标记是否降级
                }, _f, ensure_ascii=False, indent=2)
            # P4.3: 生成 InvestmentSignal
            try:
                save_investment_signals(decision_json, env_info)
            except Exception as _sig_e:
                print(f"⚠️ [P4.3] InvestmentSignal: {_sig_e}")
            print("✅ 晚场决策完成")
        else:
            print("❌ AI返回为空")
    except Exception as e:
        print(f"❌ 晚场决策异常: {e}")
        import traceback
        traceback.print_exc()


def run(force=False):
    print("=" * 60)
    print("🧠 [Yoga Brain V3.0] AI决策引擎")
    print(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    # 0. 交易日检测（最优先，法定假日/周末直接退出）
    pro = init_tushare()
    if not force and not is_trade_day(pro):
        today_str = datetime.now().strftime('%Y-%m-%d')
        print(f"📅 今日 {today_str} 非交易日（法定假日/周末），跳过运行")
        return  # 静默退出，不推送

    # 1. 读取环境
    env_info = read_env_data()
    # BUG-8修复: env_score统一转int后比较
    try:
        _env_val = int(env_info.get('env_score', 50))
    except (ValueError, TypeError):
        _env_val = 50
    if _env_val <= 15:
        push_wechat("🚨 Yoga | 大盘恐慌，今日空仓", env_info.get('env_desc', '大盘极端弱势'))
        return

    # 2. 读取候选池 (V12: yoga_state Top10 为主体)
    # ── 前晚 Pipeline 已将 feed show 新候选 + 当日 Top10 经 AI/因子筛选产出全新 Top10
    # ── 早场 Brain 直接以此为候选池，不再以 scanner report 为主
    df = None
    _state_loaded = False

    # 2a. 优先从 yoga_state 加载 Top10 (核心候选池)
    try:
        if STATE_OK:
            _focus_top = yoga_state.get_top10()
        else:
            _focus_file = os.path.join(TRACK_PATH, 'ai_focus.json')
            if os.path.exists(_focus_file):
                import json as _json
                with open(_focus_file, 'r', encoding='utf-8') as _ff:
                    _focus = _json.load(_ff)
                _focus_top = _focus.get('top10', []) or _focus.get('stocks', [])
            else:
                _focus_top = []

        if _focus_top:
            rows = []
            for _ft in _focus_top:
                _tc = _ft.get('ts_code', '')
                if _tc:
                    rows.append({
                        'ts_code': _tc,
                        'name': _ft.get('name', _tc),
                        'pct_chg': 0,
                        'composite_score': float(_ft.get('inst_score', _ft.get('score', 0))),
                        'factor_score': float(_ft.get('factor_score', 0)),
                        'factor_signal': _ft.get('factor_signal', ''),
                        'source': f"Pipeline#{_ft.get('rank', 0)}",
                    })
            if rows:
                df = pd.DataFrame(rows)
                _state_loaded = True
                print(f"📡 yoga_state Top10 加载 {len(df)} 只作为主体候选池")
    except Exception as _e:
        print(f"⚠️ yoga_state 读取失败: {_e}")

    # 2b. 兜底: 若 yoga_state 为空则回退到 scanner report
    if df is None or df.empty:
        files = glob.glob(f'{OUTPUT_PATH}/report_*.csv')
        if not files:
            print("❌ 未找到 yoga_state 也未找到 scanner 战报")
            push_wechat("⚠️ Yoga | 今日无标的", "空仓观望")
            return
        latest = max(files, key=os.path.getctime)
        print(f"⚠️ yoga_state 为空，回退到 scanner 战报: {os.path.basename(latest)}")
        try:
            df = pd.read_csv(latest)
            if df.empty:
                push_wechat("⚠️ Yoga | 今日无标的", "空仓观望")
                return
        except Exception as e:
            print(f"❌ 读取失败: {e}")
            return

    # 给AI看TOP_N只(比推荐数多，让AI有淘汰空间)
    top_stocks = df.head(TOP_N)
    stock_count = len(top_stocks)
    print(f"🎯 候选 {stock_count} 只 (AI将筛选):")

    auction_cols = ['ts_code', 'name', 'pct_chg', 'auction_amount_wan',
                    'auction_turnover', 'industry', 'is_prev_zt', 'composite_score',
                    'factor_score', 'factor_signal']
    avail_cols = [c for c in auction_cols if c in top_stocks.columns]
    auction_summary = top_stocks[avail_cols].to_string(index=False)
    print(auction_summary)

    # 3. 下载数据
    print(f"\n📡 初始化数据通道...")
    # pro 已在步骤0初始化，此处直接复用

    stock_data_list = []
    for idx, row in top_stocks.iterrows():
        ts_code = row['ts_code']
        name = row.get('name', ts_code)
        print(f"\n{'─' * 40}")
        print(f"📥 [{idx+1}/{stock_count}] {name} ({ts_code})")

        data_text = fetch_stock_data(pro, ts_code)
        extras = {
            'is_prev_zt': bool(row.get('is_prev_zt', False)),
            'composite_score': round(float(row.get('composite_score', 0)), 1),
            'pct_chg': round(float(row.get('pct_chg', 0)), 2),
            'auction_amount_wan': round(float(row.get('auction_amount_wan', 0)), 0),
            'auction_turnover': round(float(row.get('auction_turnover', 0)), 2),
            'factor_score': round(float(row.get('factor_score', 0)), 1),
            'factor_signal': str(row.get('factor_signal', '')),
        }
        # === V13.5 Alpha 因子异常标注（早场） ===
        if ALPHA_ENABLED:
            try:
                from datetime import timedelta as _td
                _alpha_start = (datetime.now() - _td(days=180)).strftime('%Y%m%d')
                _alpha_daily = safe_fetch(pro.daily, "Alpha日线",
                                          ts_code=ts_code,
                                          start_date=_alpha_start,
                                          end_date=END_DATE)
                if _alpha_daily is not None and len(_alpha_daily) > 60:
                    _alpha_daily = _alpha_daily.sort_values('trade_date').reset_index(drop=True)
                    _alpha_warn = get_alpha_annotation(ts_code, _alpha_daily)
                    if _alpha_warn:
                        extras['alpha_warning'] = _alpha_warn
                        print(f"  📊 Alpha标注: {len(_alpha_warn)}字")
            except Exception:
                pass
        stock_data_list.append((f"{name}({ts_code})", data_text, extras))
        if idx < stock_count - 1:
            time.sleep(1)

    # 4. AI决策 (阶段3核心!)
    print(f"\n{'=' * 60}")
    print("🤖 [AI决策] 分析+重排序+淘汰...")
    print(f"{'=' * 60}")

    try:
        decision, readable = ai_decision(auction_summary, stock_data_list, env_info)
    except Exception as _brain_err:
        print(f"⚠️ ai_decision 异常: {_brain_err}")
        import traceback; traceback.print_exc()
        decision, readable = None, None
        try:
            push_wechat("⚠️ Brain AI异常", f"ai_decision报错: {_brain_err}")
        except: pass

    # P02: decision=None也保存
    # 5. 保存追踪记录 (阶段4) — F02: 无论decision是否成功都保存，防Confirm崩溃
    if not decision:
        decision = {
            'market_ok': False,
            'market_comment': 'AI解析失败，今日空仓',
            'picks': [],
            'best_pick': None,
            'total_position': 0
        }
    save_track_record(decision, env_info)
    # V14.2: 白天决策也生成 signals 文件，确保 SignalTracker 有数据
    try:
        save_investment_signals(decision, env_info)
    except Exception as _sig_e:
        print(f"⚠️ [V14.2] signals保存: {_sig_e}")

    # V12.9 Brain->State writeback
    try:
        _state = yoga_state.load()
        _top10 = _state.get('top10', [])
        _bmap = {}
        for _p in (decision or {}).get('picks', []):
            _tc = _p.get('ts_code','')
            if not _tc: continue
            _ep = float(_p.get('entry_price_num',0) or 0)
            _sl = float(_p.get('stop_loss_num',0) or 0)
            if _ep == 0:
                import re as _r
                _ns = _r.findall(r"[\d.]+", str(_p.get('entry_price','') or ''))
                _ep = float(_ns[0]) if _ns else 0
            if _sl == 0:
                import re as _r2
                _ns2 = _r2.findall(r"[\d.]+", str(_p.get('stop_loss','') or ''))
                _sl = float(_ns2[0]) if _ns2 else 0
            _bmap[_tc] = {'ep':_ep,'sl':_sl,'action':_p.get('action',''),'reason':_p.get('reason','')}
        _n = 0
        for _item in _top10:
            _tc = _item.get('ts_code','')
            if _tc in _bmap and _bmap[_tc]['ep'] > 0:
                _ep = _bmap[_tc]['ep']
                _item['entry_zone'] = [round(_ep*0.995,2), round(_ep*1.005,2)]
                _item['stop_loss'] = _bmap[_tc]['sl']
                _item['brain_action'] = _bmap[_tc]['action']
                _n += 1
        if _n > 0:
            yoga_state.update_top10(_top10)
            print(f'[Brain->State] {_n} stocks written back')
        else:
            print('[Brain->State] no BUY picks, skip')
    except Exception as _e:
        print(f'[Brain->State] failed: {_e}')
    # END V12.9

    # 6. 推送
    if readable:
        print(f"\n{'─' * 50}")
        print(readable)

        # 从decision提取最佳标的名称
        best_name = "无"
        if decision and decision.get('best_pick'):
            for p in decision.get('picks', []):
                if p.get('ts_code') == decision['best_pick']:
                    best_name = p.get('name', decision['best_pick'])
                    break

        buy_count = sum(1 for p in (decision or {}).get('picks', []) if p.get('action') == 'BUY')
        env_tag = env_info.get('env_score', '?')
        title = f"🧠 V3 | {'买' + best_name if buy_count > 0 else '今日空仓'} | 环境{env_tag}"
        push_wechat(title, readable)
    elif decision:
        # JSON成功但可读文本失败，直接推JSON摘要
        summary_lines = [f"大盘: {decision.get('market_comment', '?')}"]
        for p in decision.get('picks', []):
            summary_lines.append(f"{p.get('action','?')} {p.get('name','?')}: {p.get('reason','?')}")
        summary_lines.append(f"总仓位: {decision.get('total_position', 0)}%")
        push_wechat("🧠 V3 决策", "\n".join(summary_lines))
    else:
        push_wechat("⚠️ Yoga(AI离线)", f"战报:\n{auction_summary}")

    print(f"\n{'=' * 60}")
    print("✅ [Yoga Brain V3.0] 完成")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    import sys as _sys
    _mode = ''
    _force = '--force' in _sys.argv
    for _arg in _sys.argv[1:]:
        if _arg.startswith('--mode='):
            _mode = _arg.split('=', 1)[1]

    if _mode == 'evening':
        run_evening(force=_force)
    else:
        run(force=_force)
