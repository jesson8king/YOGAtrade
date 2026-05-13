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

import os, glob, sys, time, hashlib
import pandas as pd
import requests
import json
import tushare as ts
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from yoga_quant_models import sector_lifecycle_judge
from yoga_data_contracts import attach_data_freshness, build_daily_freshness, build_empty_freshness
from yoga_operating_posture import action_outputs_blocked

# [V32] LUPM 接入
try:
    from yoga_microstructure_factors import evaluate_one, format_for_brain_prompt, lupm_confidence_bonus
    HAS_LUPM = True
except ImportError:
    HAS_LUPM = False
# V6.0: 情报读取器
try:
    import yoga_state
    STATE_OK = True
except ImportError:
    STATE_OK = False

try:
    from jaeger_core import to_ts_code
except ImportError:
    def to_ts_code(code: str) -> str:
        return code


# === V13.5 Alpha 因子异常标注 ===
try:
    from factor_backtest.alpha_annotator import get_alpha_annotation
    ALPHA_ENABLED = True
except ImportError:
    ALPHA_ENABLED = False

# === V13.5-C 进化规则自动加载 ===

# ── V15.0: 开盘啦实时数据注入 ──────────────────────────────
try:
    from kaipanla_client import get_client as _get_kpl
    KPL_OK = True
except ImportError:
    KPL_OK = False
    _get_kpl = None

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


def get_evolution_success_boost(ts_code: str, alpha_warning: str) -> int:
    """
    [V17.1] 读取 evolution_rules.json 中的 success_rules，
    匹配成功BUY案例的因子共性，返回正向修正（负值=偏多，降低bear_score）。
    """
    try:
        rules_path = os.path.join(os.path.dirname(__file__), "track", "evolution_rules.json")
        if not os.path.exists(rules_path):
            return 0
        import json as _json
        rules_data = _json.load(open(rules_path))
        success_rules = rules_data.get("success_rules", [])
        if not success_rules:
            return 0

        hit_count = 0
        total_adj = 0
        matched = []
        for rule in success_rules:
            factor = rule.get("factor", "")
            direction = rule.get("direction", "")
            hit_rate = rule.get("hit_rate", 0)
            freq = rule.get("frequency", 0)
            if hit_rate < 0.4 or freq < 2:
                continue

            if factor in alpha_warning:
                if direction == "low" and ("偏低" in alpha_warning or "超卖" in alpha_warning):
                    hit_count += 1
                    total_adj += rule.get("boost_adj", -1)
                    matched.append(f"{factor}({direction},{hit_rate:.0%})")
                elif direction == "high" and ("偏高" in alpha_warning or "超买" in alpha_warning):
                    hit_count += 1
                    total_adj += rule.get("boost_adj", -1)
                    matched.append(f"{factor}({direction},{hit_rate:.0%})")

        if hit_count >= 2:
            adj = max(total_adj, -2)
            if matched:
                print(f"   \U0001f3c6 [V17.1] {ts_code}: 成功规则命中{hit_count}条 -> bear{adj:+d} ({','.join(matched[:3])})")
            return adj
        return 0
    except Exception:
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
try:
    from jaeger_core import get_config
except ImportError:
    def get_config(k, d=None): return d
SCT_KEY    = get_config('sct_key', '')
GEMINI_KEY = get_config('gemini_api_key', '')
DEEPSEEK_KEY = get_config('deepseek_key', '')
DEEPSEEK_URL = 'https://api.deepseek.com/chat/completions'

TUSHARE_TOKEN = get_config('tushare_token', '')
TUSHARE_URL   = get_config('tushare_url', 'http://api.tushare.pro')

OUTPUT_PATH = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/output'
BASE_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base'
TRACK_PATH  = '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track'
BRAIN_RESULT_CACHE_FILE = os.path.join(TRACK_PATH, 'brain_result_cache.json')
BRAIN_RESULT_CACHE_TTL_SECONDS = 1800
BRAIN_RESULT_CACHE_MAX_ENTRIES = 32


def _brain_cache_signature(auction_summary, stock_data_list, env_info, gate_direct_picks):
    normalized_candidates = []
    for name_ts, _data_text, extras in stock_data_list or []:
        normalized_candidates.append({
            'name_ts': str(name_ts or ''),
            'ts_code': str(extras.get('ts_code', '') or ''),
            'source': str(extras.get('source', '') or ''),
            'trade_style': str(extras.get('trade_style', '') or ''),
            'inst_score': extras.get('inst_score'),
            'prefilter_score': extras.get('prefilter_score'),
            'prefilter_status': extras.get('prefilter_status'),
            'lupm_score': extras.get('lupm_score'),
            'lupm_data_quality': extras.get('lupm_data_quality'),
            'l2_risk_label': extras.get('l2_risk_label'),
            'l2_veto': bool(extras.get('l2_veto', False)),
            'recall_path_count': extras.get('recall_path_count'),
        })

    normalized_gate = []
    for pick in gate_direct_picks or []:
        normalized_gate.append({
            'ts_code': str(pick.get('ts_code', '') or ''),
            'action': str(pick.get('action', '') or ''),
            'reason': str(pick.get('reason', '') or ''),
            'decision': str((pick.get('ai_gate') or {}).get('decision', '') or ''),
        })

    payload = {
        'auction_summary': str(auction_summary or ''),
        'env_score': env_info.get('env_score'),
        'env_desc': env_info.get('env_desc'),
        'stale_flags': env_info.get('stale_flags', []),
        'data_freshness': env_info.get('data_freshness', {}),
        'candidates': normalized_candidates,
        'gate_direct_picks': normalized_gate,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.md5(raw.encode('utf-8')).hexdigest()


def _brain_cache_load():
    try:
        if os.path.exists(BRAIN_RESULT_CACHE_FILE):
            with open(BRAIN_RESULT_CACHE_FILE, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get('entries'), list):
                return data
    except Exception:
        pass
    return {'entries': []}


def _brain_cache_save(cache_data):
    os.makedirs(TRACK_PATH, exist_ok=True)
    tmp_path = BRAIN_RESULT_CACHE_FILE + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as fh:
        json.dump(cache_data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, BRAIN_RESULT_CACHE_FILE)


def _brain_cache_get(signature, now_ts):
    cache_data = _brain_cache_load()
    fresh_entries = []
    hit_entry = None
    for entry in cache_data.get('entries', []):
        created_ts = float(entry.get('created_ts', 0) or 0)
        if now_ts - created_ts > BRAIN_RESULT_CACHE_TTL_SECONDS:
            continue
        fresh_entries.append(entry)
        if entry.get('signature') == signature:
            hit_entry = entry

    if len(fresh_entries) != len(cache_data.get('entries', [])):
        cache_data['entries'] = fresh_entries
        _brain_cache_save(cache_data)

    if not hit_entry:
        return None
    return hit_entry


def _brain_cache_put(signature, decision, readable_result, now_ts, candidate_count, gate_direct_count):
    cache_data = _brain_cache_load()
    fresh_entries = []
    for entry in cache_data.get('entries', []):
        created_ts = float(entry.get('created_ts', 0) or 0)
        if now_ts - created_ts <= BRAIN_RESULT_CACHE_TTL_SECONDS and entry.get('signature') != signature:
            fresh_entries.append(entry)

    fresh_entries.append({
        'signature': signature,
        'created_ts': now_ts,
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'candidate_count': int(candidate_count),
        'gate_direct_count': int(gate_direct_count),
        'decision': decision,
        'readable_result': readable_result,
    })
    fresh_entries = sorted(fresh_entries, key=lambda item: float(item.get('created_ts', 0) or 0), reverse=True)
    cache_data['entries'] = fresh_entries[:BRAIN_RESULT_CACHE_MAX_ENTRIES]
    _brain_cache_save(cache_data)
TOP_N = 5  # 给AI看5只，让AI自己挑最多3只推荐

END_DATE      = datetime.now().strftime('%Y%m%d')
START_3M      = (datetime.now() - timedelta(days=90)).strftime('%Y%m%d')


def init_tushare():
    pro = ts.pro_api(TUSHARE_TOKEN)
    pro._DataApi__token = TUSHARE_TOKEN
    # [V14.1-fix] 官方token直连不需要覆盖URL # pro._DataApi__http_url = TUSHARE_URL
    return pro


def is_trade_day(pro) -> bool:
    """使用本地交易日判据优先，Tushare 只作兜底。"""
    today = datetime.now().strftime('%Y%m%d')
    try:
        from jaeger_core import is_trading_day
        local_ok = is_trading_day(today)
        cache_dir = os.path.join(BASE_PATH, 'daily_cache', today)
        if os.path.isdir(cache_dir) or today <= datetime.now().strftime('%Y%m%d'):
            return local_ok
    except Exception as e:
        print(f"⚠️ 本地交易日判断失败，降级查询Tushare: {e}")
    df = safe_fetch(pro.trade_cal, "交易日历",
                    exchange='SSE', start_date=today, end_date=today,
                    fields='cal_date,is_open')
    if df.empty:
        print("⚠️ 交易日历查询失败，跳过假日检测，继续运行")
        return True  # 保守处理：查询失败时允许继续
    return bool(df.iloc[0]['is_open'])


def is_next_trade_day(pro) -> bool:
    """检查明天是否为交易日（晚场决策为次日开盘准备，需判断次日而非当日）"""
    tomorrow = (datetime.now() + timedelta(days=1)).strftime('%Y%m%d')
    try:
        from jaeger_core import is_trading_day
        cache_dir = os.path.join(BASE_PATH, 'daily_cache', tomorrow)
        if os.path.isdir(cache_dir):
            is_open = is_trading_day(tomorrow)
            print(f"📅 明日 {tomorrow} 本地判定: {'交易日' if is_open else '非交易日'}")
            return is_open
    except Exception as e:
        print(f"⚠️ 本地次日交易日判断失败，降级查询Tushare: {e}")
    df = safe_fetch(pro.trade_cal, "交易日历",
                    exchange='SSE', start_date=tomorrow, end_date=tomorrow,
                    fields='cal_date,is_open')
    if df.empty:
        print("⚠️ 交易日历查询失败，保守处理，继续运行")
        return True
    is_open = bool(df.iloc[0]['is_open'])
    if is_open:
        print(f"📅 明日 {tomorrow} 是交易日，晚场决策正常执行")
    else:
        print(f"📅 明日 {tomorrow} 非交易日，晚场决策跳过")
    return is_open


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


def _produced_at_from_file(file_path: str, trade_date: str) -> str:
    try:
        return datetime.fromtimestamp(os.path.getmtime(file_path)).strftime('%Y-%m-%d %H:%M:%S')
    except OSError:
        try:
            return datetime.strptime(trade_date, '%Y%m%d').strftime('%Y-%m-%d 00:00:00')
        except ValueError:
            return ''


def read_env_data():
    env_file = os.path.join(OUTPUT_PATH, 'env_today.txt')
    env_info = {}
    freshness_map = {}
    now_value = datetime.now()
    if os.path.exists(env_file):
        try:
            with open(env_file, 'r') as f:
                for line in f:
                    if '=' in line:
                        key, val = line.strip().split('=', 1)
                        env_info[key] = val
            # 日期校验：超过2天的旧数据降级为中性
            _env_date = env_info.get('trade_date', '')
            _today_str = now_value.strftime('%Y%m%d')
            _env_fallback_chain = ['env_today.txt']
            if _env_date and _env_date != _today_str:
                try:
                    _gap = (datetime.strptime(_today_str,'%Y%m%d') - datetime.strptime(_env_date,'%Y%m%d')).days
                    if _gap > 2:
                        print(f"⚠️ env_today.txt 已过期{_gap}天({_env_date})，降级为中性")
                        env_info['env_score'] = '50'
                        env_info['env_desc'] = f'⚠️数据过期({_env_date}),中性默认'
                        _env_fallback_chain = ['env_today.txt', 'neutral_default']
                    else:
                        print(f"📅 env_today.txt 为{_gap}日前数据({_env_date})，跨日正常")
                except ValueError:
                    pass
            _env_trade_date = str(_env_date or _today_str)
            freshness_map['env_today'] = build_daily_freshness(
                _env_trade_date,
                _produced_at_from_file(env_file, _env_trade_date),
                now_value,
                _env_fallback_chain,
            )
            print(f"🌡️ 环境: {env_info.get('env_desc', '未知')}")
        except:
            pass
    else:
        freshness_map['env_today'] = build_empty_freshness(now_value, ['env_today.txt', 'neutral_default'])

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

    # ── V12.6 情绪阶段注入 (V20.2: 支持T-1 fallback) ────────
    try:
        import json as _j2
        _base_dir = os.path.dirname(OUTPUT_PATH) or "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
        _track_dir = os.path.join(_base_dir, "track")
        _mr_path = os.path.join(_track_dir, "market_regime.json")
        _emotion_freshness = build_empty_freshness(now_value, ['market_regime.json', 'emotion_phase_cache', 'unknown_default'])
        _ep = "未知"
        _adr = True
        _luc = 0
        _mxs = 0
        if os.path.exists(_mr_path):
            with open(_mr_path, "r", encoding="utf-8") as _mrf:
                _mr = _j2.load(_mrf)
            _ep  = _mr.get("emotion_phase", "未知")
            _adr = _mr.get("allow_dragon", True)
            _luc = _mr.get("limit_up_count", 0)
            _mxs = _mr.get("max_streak", 0)
            _mr_trade_date = str(_mr.get("date", "") or now_value.strftime('%Y%m%d'))
            _mr_produced_at = str(_mr.get("generated_at", "") or _produced_at_from_file(_mr_path, _mr_trade_date))
            _emotion_freshness = build_daily_freshness(
                _mr_trade_date,
                _mr_produced_at,
                now_value,
                ['market_regime.json'],
            )
        # [V20.2] T-1 fallback: emotion任务18:20才跑，早盘从独立文件兜底
        if _ep == "未知":
            from datetime import timedelta as _td
            _today_dt = datetime.now()
            for _off in range(0, 4):
                _ds = (_today_dt - _td(days=_off)).strftime('%Y%m%d')
                _ef = os.path.join(_track_dir, f"emotion_phase_{_ds}.json")
                if os.path.exists(_ef):
                    with open(_ef, "r", encoding="utf-8") as _eff:
                        _ed = _j2.load(_eff)
                    _ep  = _ed.get("emotion_phase", "未知")
                    _adr = _ed.get("allow_dragon", True)
                    _luc = _ed.get("stats", {}).get("limit_up_count", 0)
                    _mxs = _ed.get("stats", {}).get("max_streak", 0)
                    if _ep != "未知":
                        _emotion_trade_date = str(_ed.get("date", "") or _ds)
                        _emotion_freshness = build_daily_freshness(
                            _emotion_trade_date,
                            str(_ed.get("generated_at", "") or _produced_at_from_file(_ef, _emotion_trade_date)),
                            now_value,
                            ['market_regime.json', f'emotion_phase_{_ds}.json'],
                        )
                        _fb = f"(T-{_off}回退)" if _off > 0 else ""
                        print(f"  🌡️ 情绪fallback{_fb}: 从 emotion_phase_{_ds}.json 加载")
                        break
        env_info["emotion_phase"]  = _ep
        env_info["allow_dragon"]   = str(_adr)
        env_info["limit_up_count"] = str(_luc)
        env_info["max_streak"]     = str(_mxs)
        freshness_map['emotion_phase'] = _emotion_freshness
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
            
            # [V32] 语义去重 (防止同一利空被不同媒体报道刷屏)
            try:
                from yoga_signal_deduplicator import should_forward
                _f_reds, _f_yellows = [], []
                for _a in _reds:
                    if should_forward({"headline": _a.get("title", ""), "symbol": _a.get("code", ""), "category": "swan_red"}) is not None:
                        _f_reds.append(_a)
                for _a in _yellows:
                    if should_forward({"headline": _a.get("title", ""), "symbol": _a.get("code", ""), "category": "swan_yellow"}) is not None:
                        _f_yellows.append(_a)
                _reds, _yellows = _f_reds, _f_yellows
            except ImportError:
                pass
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

    if 'env_today' not in freshness_map:
        freshness_map['env_today'] = build_empty_freshness(now_value, ['env_today.txt', 'read_error'])
    if 'emotion_phase' not in freshness_map:
        freshness_map['emotion_phase'] = build_empty_freshness(now_value, ['market_regime.json', 'emotion_phase_cache', 'read_error'])

    env_info = attach_data_freshness(env_info, freshness_map)
    if env_info.get('stale_flags'):
        stale_text = ', '.join(env_info['stale_flags'])
        env_info["env_desc"] = env_info.get("env_desc", "") + f" | stale:{stale_text}"
        print(f"  ⚠️ 数据新鲜度: {stale_text}")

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

    # [V25.1] 概念数据源: KPL（同花顺源，686概念）优先，Tushare fallback
    try:
        from kpl_concept_map import get_concept_map
        _cmap = get_concept_map()
        _kpl_concepts = _cmap.get_stock_concepts(ts_code.split('.')[0])
        if _kpl_concepts:
            data_parts.append(f"【概念】{', '.join(_kpl_concepts[:8])}")
        else:
            raise ValueError("KPL概念为空，fallback")
    except Exception:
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

    # ── [V23.1] 💎量化因子专业版 (10000积分独占) ─────────────
    try:
        factor_pro = safe_fetch(pro.stk_factor_pro, "量化因子专业版",
                               ts_code=ts_code,
                               start_date=END_DATE, end_date=END_DATE)
        if not factor_pro.empty:
            fp = factor_pro.iloc[0]
            _parts = []
            # 换手率分位
            if 'turnover_rate_f' in fp and pd.notna(fp['turnover_rate_f']):
                _tr = float(fp['turnover_rate_f'])
                _tr_label = "🔥极高" if _tr > 10 else "📈高" if _tr > 5 else "正常" if _tr > 1 else "🧊极低"
                _parts.append(f"换手率:{_tr:.2f}%({_tr_label})")
            # 量比
            if 'volume_ratio' in fp and pd.notna(fp['volume_ratio']):
                _vr = float(fp['volume_ratio'])
                _vr_label = "🔥放量" if _vr > 2.0 else "📈温和放量" if _vr > 1.5 else "正常" if _vr > 0.8 else "🧊缩量"
                _parts.append(f"量比:{_vr:.2f}({_vr_label})")
            if _parts:
                data_parts.append(f"【💎因子PRO】{' | '.join(_parts)}")
        time.sleep(0.3)
    except Exception:
        pass

    # ── [V23] 筹码革命: 注入筹码/解禁/质押维度 ─────────────
    try:
        # 💎 筹码成本和胜率 (10000积分独占)
        cyq = safe_fetch(pro.cyq_perf, "筹码胜率",
                         ts_code=ts_code,
                         start_date=END_DATE, end_date=END_DATE)
        if not cyq.empty:
            c = cyq.iloc[0]
            _wr = float(c.get('winner_rate', 0))
            _wavg = float(c.get('weight_avg', 0))
            _c5 = float(c.get('cost_5pct', 0))
            _c85 = float(c.get('cost_85pct', 0))
            _c50 = float(c.get('cost_50pct', 0))
            
            # 筹码状态判定
            if _wr < 20:
                _chip_state = "💎极低获利盘(低吸区)"
            elif _wr < 40:
                _chip_state = "🟢低获利盘(安全区)"
            elif _wr < 60:
                _chip_state = "🟡中等(震荡区)"
            elif _wr < 80:
                _chip_state = "🟠高获利盘(谨慎区)"
            else:
                _chip_state = "🔴极高获利盘(追高危险)"
            
            # 集中度
            _conc = round((_c85 - _c5) / _wavg, 3) if _wavg > 0 else 0
            _conc_label = "主力控盘" if _conc < 0.1 else "较集中" if _conc < 0.2 else "分散"
            
            # 偏离成本
            if not daily.empty:
                _close = float(daily.iloc[-1]['close'])
                _cost_dist = round((_close - _wavg) / _wavg * 100, 1) if _wavg > 0 else 0
                _dist_label = f"{'高于' if _cost_dist > 0 else '低于'}平均成本{abs(_cost_dist):.1f}%"
            else:
                _dist_label = ""
            
            data_parts.append(
                f"【💎筹码】获利盘:{_wr:.1f}% {_chip_state} | "
                f"平均成本:{_wavg:.2f} 中位:{_c50:.2f} | "
                f"集中度:{_conc:.3f}({_conc_label}) | {_dist_label}"
            )
        time.sleep(0.3)
        
        # 解禁计划
        unlock = safe_fetch(pro.share_float, "解禁计划", ts_code=ts_code)
        if not unlock.empty:
            from datetime import timedelta as _td
            _now = datetime.now()
            unlock['float_date'] = pd.to_datetime(unlock['float_date'], format='%Y%m%d', errors='coerce')
            _upcoming = unlock[(unlock['float_date'] >= _now) & 
                              (unlock['float_date'] <= _now + _td(days=60))]
            if not _upcoming.empty:
                _total_unlock = _upcoming['float_share'].sum()
                _dates = _upcoming['float_date'].dt.strftime('%m/%d').tolist()
                data_parts.append(
                    f"【⚠️解禁预警】未来60天解禁: {_total_unlock/1e4:.0f}万股 | "
                    f"日期: {', '.join(_dates[:3])}"
                )
        time.sleep(0.3)
        
        # 质押风险
        pledge = safe_fetch(pro.pledge_stat, "质押统计",
                           ts_code=ts_code, end_date=END_DATE)
        if not pledge.empty:
            _p = pledge.sort_values('end_date', ascending=False).iloc[0]
            _pr = float(_p.get('pledge_ratio', 0) or 0)
            if _pr > 30:
                _risk = "🔴高风险" if _pr > 50 else "🟠中等风险"
                data_parts.append(f"【⚠️质押】质押比例:{_pr:.1f}% {_risk}")
        time.sleep(0.3)
        
        # ── [V23.1] Brain风险护盾: 高管/调研/大宗/股东/财报 ──
        
        # B-1: 高管增减持 (stk_holdertrade)
        # 字段: holder_type=G(高管)/P(个人)/C(公司), in_de=IN(增持)/DE(减持)
        try:
            _30d_ago = (datetime.now() - timedelta(days=30)).strftime('%Y%m%d')
            insider = safe_fetch(pro.stk_holdertrade, "高管增减持",
                                 ts_code=ts_code,
                                 start_date=_30d_ago, end_date=END_DATE)
            if not insider.empty:
                _buy = insider[insider['in_de'] == 'IN']['change_vol'].sum()
                _sell = insider[insider['in_de'] == 'DE']['change_vol'].sum()
                _net = _buy - abs(_sell)
                if abs(_net) > 0:
                    _dir = "🟢增持" if _net > 0 else "🔴减持"
                    _count = len(insider)
                    data_parts.append(
                        f"【{'🔴' if _net < 0 else '🟢'}高管】近30天: {_dir}{abs(_net)/1e4:.0f}万股 "
                        f"({_count}笔{'⚠️高管跑路信号!' if _net < -1e6 else ''})"
                    )
            time.sleep(0.3)
        except Exception as e:
            print(f'[V23.1] stk_holdertrade获取失败: {e}')
        
        # B-2: 机构调研 (stk_surv)
        # 字段: rece_org(接待机构), surv_date, fund_visitors, rece_mode, org_type
        try:
            _90d_ago = (datetime.now() - timedelta(days=90)).strftime('%Y%m%d')
            surv = safe_fetch(pro.stk_surv, "机构调研",
                             ts_code=ts_code,
                             start_date=_90d_ago, end_date=END_DATE)
            if not surv.empty:
                _cnt = len(surv)
                _orgs = surv['rece_org'].dropna().unique()[:3].tolist() if 'rece_org' in surv.columns else []
                _density = "🔥密集" if _cnt >= 10 else "📊中等" if _cnt >= 3 else "📋少量"
                data_parts.append(
                    f"【{_density}调研】近90天{_cnt}次机构调研"
                    f"{' | ' + ','.join(str(o) for o in _orgs) if _orgs else ''}"
                    f"{'→可能有未公开催化事件' if _cnt >= 10 else ''}"
                )
            time.sleep(0.3)
        except Exception as e:
            print(f'[V23.1] stk_surv获取失败: {e}')
        
        # B-3: 大宗交易 (block_trade)
        # 字段: price(成交价), vol, amount, buyer, seller — 无close_price需从daily获取
        try:
            _10d_ago = (datetime.now() - timedelta(days=15)).strftime('%Y%m%d')
            block = safe_fetch(pro.block_trade, "大宗交易",
                              ts_code=ts_code,
                              start_date=_10d_ago, end_date=END_DATE)
            if not block.empty:
                _count = len(block)
                _avg_disc = 0
                _disc_warn = ""
                # 用当日收盘价计算折价率 (block_trade无close_price字段)
                if 'price' in block.columns and not daily.empty:
                    _last_close = float(daily.iloc[-1]['close'])
                    if _last_close > 0:
                        _avg_block_price = block['price'].mean()
                        _avg_disc = (_avg_block_price - _last_close) / _last_close * 100
                        _disc_warn = "⚠️折价出货!" if _avg_disc < -5 else ""
                data_parts.append(
                    f"【{'🔴' if _avg_disc < -5 else '📦'}大宗】近15天{_count}笔大宗交易 "
                    f"均折价{_avg_disc:+.1f}% {_disc_warn}"
                )
            time.sleep(0.3)
        except Exception as e:
            print(f'[V23.1] block_trade获取失败: {e}')
        
        # B-4: 股东人数变化 (stk_holdernumber)
        try:
            holder = safe_fetch(pro.stk_holdernumber, "股东人数",
                               ts_code=ts_code)
            if not holder.empty and len(holder) >= 2:
                holder = holder.sort_values('end_date', ascending=False)
                _latest = float(holder.iloc[0].get('holder_num', 0) or 0)
                _prev = float(holder.iloc[1].get('holder_num', 0) or 0)
                if _prev > 0:
                    _chg = (_latest - _prev) / _prev * 100
                    _trend = "筹码集中🟢" if _chg < -5 else "筹码分散🟠" if _chg > 5 else "稳定"
                    data_parts.append(
                        f"【👥股东】人数:{_latest:.0f} 变化:{_chg:+.1f}% {_trend}"
                    )
            time.sleep(0.3)
        except Exception as e:
            print(f'[V23.1] stk_holdernumber获取失败: {e}')
        
        # B-5: 财报披露日回避 (disclosure_date)
        # 字段: ts_code, ann_date, end_date(报告期), pre_date(预约日), actual_date(实际披露日)
        try:
            disc = safe_fetch(pro.disclosure_date, "财报披露日",
                             ts_code=ts_code)
            if not disc.empty:
                disc['actual_date'] = pd.to_datetime(disc['actual_date'], format='%Y%m%d', errors='coerce')
                _now = datetime.now()
                # 筛选未来5天内的实际披露日
                _upcoming = disc[(disc['actual_date'] >= _now) & 
                                 (disc['actual_date'] <= _now + timedelta(days=5))]
                if not _upcoming.empty:
                    _d = _upcoming.iloc[0]['actual_date'].strftime('%m/%d')
                    _period = _upcoming.iloc[0].get('end_date', '')
                    data_parts.append(
                        f"【🚨财报窗口】{_d}即将披露{_period[:4]+'Q'+str(int(_period[4:6])//3) if _period else ''}财报 → T+2可能覆盖财报期，注意风险!"
                    )
            time.sleep(0.3)
        except Exception as e:
            print(f'[V23.1] disclosure_date获取失败: {e}')

    except Exception as e:
        print(f'[V23] 筹码/风险护盾数据获取失败: {e}')  # 不影响主流程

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
        result = call_qwen(prompt, timeout=timeout, module='Brain', max_tokens=8192)
        return result
    except Exception as e:
        print(f"⚠️ Qwen调用失败: {e}")
        return None


def _repair_truncated_json(raw: str):
    """V17.1: 修复被 max_tokens 截断的 JSON 输出
    
    策略: 找到最后一个完整的 pick 对象，截断后续内容，手动闭合数组和对象
    """
    try:
        start = raw.find("{")
        if start < 0:
            return None
        raw = raw[start:]
        
        picks_start = raw.find("\"picks\"")
        if picks_start < 0:
            return None
        
        bracket_pos = raw.find("[", picks_start)
        if bracket_pos < 0:
            return None
        
        last_complete_pick_end = -1
        depth = 0
        in_string = False
        escape_next = False
        i = bracket_pos + 1
        
        while i < len(raw):
            c = raw[i]
            if escape_next:
                escape_next = False
                i += 1
                continue
            if c == "\\":
                escape_next = True
                i += 1
                continue
            if c == "\"" and not escape_next:
                in_string = not in_string
                i += 1
                continue
            if in_string:
                i += 1
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    last_complete_pick_end = i
            elif c == "]" and depth == 0:
                break
            i += 1
        
        if last_complete_pick_end < 0:
            return None
        
        truncated = raw[:last_complete_pick_end + 1]
        truncated += "\n  ],\n  \"best_pick\": null,\n  \"total_position\": 10\n}"
        
        import json as _json
        result = _json.loads(truncated)
        n_picks = len(result.get("picks", []))
        if n_picks > 0:
            print(f"  🔧 [V17.1] 截断修复: 保留 {n_picks} 只完整候选 (原输出在第{n_picks+1}只处截断)")
            return result
        return None
    except Exception as e:
        print(f"  ⚠️ [V17.1] JSON修复也失败: {e}")
        return None


def _extract_json_via_deepseek(raw_reasoning: str, stock_count: int = 1) -> dict | None:
    """
    [V17.4-NodeC] 节点C: DeepSeek 格式提取器
    
    当规则修复失败时，用 DeepSeek 做轻量格式化：
    - 输入: 原始推理文本（可能有截断、markdown、中文结构）
    - 任务: 纯格式化（不重新推理，只提取/补全JSON结构）
    - 特点: temperature=0, max_tokens极低(2048)，速度快
    
    适用场景：Qwen3-Thinking 输出截断 / 格式混乱
    """
    if not raw_reasoning or len(raw_reasoning) < 50:
        return None
    
    # 只取前8000字（截断文本中包含核心内容）
    truncated_input = raw_reasoning[:8000]
    
    formatter_prompt = f"""你是一个JSON格式化专家。以下是一段被截断或格式混乱的A股分析文本，请你从中提取出有效的JSON决策结果。

【规则】
1. 只提取，不推理。不要改变任何已有的评分/判断
2. 必须输出严格合法的JSON（不含注释，不含省略号）
3. 如果某只股票的数据不完整，用合理默认值填充：confidence=5, bear_score=5, action="WATCH"
4. scenario_bull/scenario_bear/adversarial_response/key_checkpoints 如果缺失，填入默认值
5. 输出JSON，不要有任何其他内容

【JSON Schema（必须严格遵守）】
{{
  "market_ok": true或false,
  "market_comment": "一句话",
  "picks": [
    {{
      "ts_code": "代码.市场",
      "name": "名称",
      "action": "BUY"或"WATCH"或"REJECT",
      "confidence": 整数1-10,
      "structure_summary": "string",
      "catalyst": "string",
      "transmission_chain": "string",
      "priced_in": false,
      "reason": "string",
      "entry_price": "string",
      "stop_loss": "string", 
      "target": "string",
      "risk_reward": "string",
      "hold_days": "T+1",
      "position_pct": 整数,
      "invalidation": "string",
      "checklist": {{"trend": "✅/⚠️/❌", "bias": "✅/⚠️/❌", "volume": "✅/⚠️/❌", "fundamental": "✅/⚠️/❌", "emotion": "✅/⚠️/❌", "sector": "✅/⚠️/❌"}},
      "bear_case": ["风险1", "风险2"],
      "bear_score": 整数1-10,
      "sentiment_score": 浮点数-1.0到1.0,
      "sentiment_label": "BULLISH"或"BEARISH"或"NEUTRAL",
      "scenario_bull": {{"probability": 0.6, "trigger_condition": "string", "price_target": "string", "key_reasoning": "string"}},
      "scenario_bear": {{"probability": 0.3, "trigger_condition": "string", "stop_loss": "string", "key_reasoning": "string"}},
      "adversarial_response": null,
      "key_checkpoints": ["信号1", "信号2"]
    }}
  ],
  "best_pick": null,
  "total_position": 整数
}}

【待格式化的原始文本（前8000字）】
{truncated_input}

请输出严格合法的JSON："""

    try:
        # V19.0: NodeC 优先走本地模型（格式化任务无需重推理）
        from jaeger_core import call_ai_local_fast as _call_local
        result = _call_local(formatter_prompt, timeout=45, module='V19.0-NodeC')
        if not result:
            return None
        # 清理并解析
        clean = result.strip()
        if clean.startswith('```'):
            lines = [l for l in clean.splitlines() if not l.strip().startswith('`' * 3)]
            clean = chr(10).join(lines)
        import json as _json
        parsed = _json.loads(clean.strip())
        n = len(parsed.get('picks', []))
        if n > 0:
            print(f"  🔧 [V19.0-NodeC] 格式提取成功: {n}只候选")
            return parsed
        return None
    except Exception as e:
        print(f"  ⚠️ [V17.4-NodeC] DeepSeek格式提取失败: {e}")
        return None



def call_qwen_thinking_brain(prompt, timeout=120, budget=8192) -> str | None:
    """Qwen3-Max-Thinking — 慢思考深度推理，用于核心量价+游资决策分析

    优先级: Thinking → Qwen-Max (仅非超时失败时)
    timeout: 120s（推理模型响应更慢）
    budget:  8192 token 思考预算（适中，平衡速度与深度）
    V17.3fix: 检测到 Qwen 服务端超时(HTTP400/ReadTimeout) 时跳过 Qwen-Max 降级，
              直接返回 None 让外层走 DeepSeek，避免连环卡死。
    """
    # 首选：Qwen3-Max-Thinking 完整推理
    _qwen_service_down = False
    try:
        from jaeger_core import call_qwen_thinking
        result = call_qwen_thinking(prompt, timeout=timeout, module='Brain-Thinking', budget=budget, max_tokens=8192)
        if result:
            return result
    except Exception as e:
        err_str = str(e)
        print(f"⚠️ Qwen3-Thinking调用失败: {e}")
        # V17.3fix: 检测 Qwen 服务端超时/网络超时，标记服务不可用
        if 'timed out' in err_str.lower() or '400' in err_str or 'ReadTimeout' in err_str or 'TimeoutError' in err_str:
            _qwen_service_down = True
            print("⚡ Qwen服务端超时，跳过Qwen-Max降级，直接走DeepSeek")

    # 降级1：Qwen-Max（仅当非服务端超时时尝试）
    if not _qwen_service_down:
        print("⚡ Qwen3-Thinking不可用，降级到 Qwen-Max...")
        return call_qwen_brain(prompt, timeout=60)

    return None


def call_gemini(prompt, timeout=60, tier="pro"):
    """Gemini 兼容入口：统一改走 jaeger_core 云端链，避免旧直连继续分叉。"""
    try:
        from jaeger_core import call_ai_chain, log as _log
        _log('⚠️ Brain 的 Gemini 兼容入口触发，改走统一云端链', module='Brain-GeminiCompat')
        return call_ai_chain(prompt, timeout=timeout, module='Brain-GeminiCompat')
    except Exception as e:
        print(f"⚠️ Gemini兼容链失败: {e}")
        return call_deepseek(prompt, timeout)


def call_deepseek(prompt, timeout=180):
    """DeepSeek R1 兼容入口：统一走 jaeger_core。"""
    print("🤖 DeepSeek模型: deepseek-reasoner (R1)")
    try:
        from jaeger_core import call_deepseek_r1
        text = call_deepseek_r1(
            prompt,
            timeout=timeout,
            module='Brain-DeepSeek',
            max_tokens=16384,
        )
        if text and text.strip():
            print(f"✅ DeepSeek 响应成功 ({len(text)} 字)")
            return text
        print("⚠️ DeepSeek 无有效返回")
        return None
    except Exception as e:
        print(f"❌ DeepSeek 统一链崩溃: {e}")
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
        lupm_score = float(extras.get('lupm_score', 50))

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

        # [V32] LUPM 修正
        if HAS_LUPM and lupm_score != 50:
            try:
                # 简单估算报表以获取调整值
                from yoga_microstructure_factors import LUPMReport
                _rep = LUPMReport(ts_code=_ts, lupm_score=lupm_score, data_quality=extras.get('lupm_data_quality', 1.0))
                base_conf += lupm_confidence_bonus(_rep)
            except: pass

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


def _safe_local_json(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _build_local_evening_candidates():
    """晚场离线候选池：优先用 yoga_state，再补 positions/watch_list。"""
    candidates = []
    seen = set()
    source_priority = {
        'yoga_state.top10': 0,
        'yoga_state.positions': 1,
        'positions.json': 2,
        'positions.watch_list': 3,
    }

    def _append(item, source_tag, default_score=0):
        ts_code = str(item.get('ts_code') or item.get('code') or '').strip()
        if not ts_code:
            return
        ts_code = to_ts_code(ts_code)
        if ts_code in seen:
            return
        seen.add(ts_code)
        candidates.append({
            'code': ts_code.split('.')[0],
            'ts_code': ts_code,
            'name': item.get('name', ts_code),
            'source': source_tag,
            'inst_score': float(item.get('inst_score', item.get('score', default_score)) or default_score),
            'factor_score': float(item.get('factor_score', item.get('inst_score', default_score)) or default_score),
            'entry_zone': item.get('entry_zone', item.get('buy_price', '')),
            'stop_loss': item.get('stop_loss', 0),
            'target': item.get('target', 0),
            'theory_summary': item.get('theory_summary', item.get('tactic', '本地离线候选')),
        })

    if STATE_OK:
        try:
            state = yoga_state.load()
            for item in state.get('top10', [])[:10]:
                _append(item, item.get('source', 'yoga_state.top10'), default_score=50)
            for item in state.get('positions', []):
                _append(item, item.get('source', 'yoga_state.positions'), default_score=45)
        except Exception as e:
            print(f"⚠️ 本地状态候选池读取失败: {e}")

    pos_data = _safe_local_json(os.path.join(TRACK_PATH, 'positions.json'), {}) or {}
    for item in pos_data.get('positions', []):
        _append(item, 'positions.json', default_score=45)
    for item in pos_data.get('watch_list', []):
        _append(item, 'positions.watch_list', default_score=40)

    candidates.sort(
        key=lambda x: (
            source_priority.get(x.get('source', ''), 9),
            -(float(x.get('inst_score', 0) or 0)),
        )
    )
    return candidates[:12]


def _build_offline_stock_data_list(top_picks):
    stock_data_list = []
    for pick in top_picks:
        ts_code = pick.get('ts_code') or pick.get('code', '')
        if ts_code:
            ts_code = to_ts_code(ts_code)
        name = pick.get('name', ts_code)
        extras = {
            'composite_score': round(float(pick.get('inst_score', 0) or 0), 1),
            'source': pick.get('source', 'offline-local'),
            'factor_score': round(float(pick.get('factor_score', 0) or 0), 1),
            'inst_score': float(pick.get('inst_score', 0) or 0),
            'entry_zone': pick.get('entry_zone', ''),
            'stop_loss': pick.get('stop_loss', 0),
            'target': pick.get('target', 0),
            'theory_summary': pick.get('theory_summary', '本地离线候选'),
            'ts_code': ts_code,
        }
        data_text = (
            f"【离线候选】{name} | ts_code:{ts_code} | 来源:{extras['source']} | "
            f"inst_score:{extras['inst_score']:.1f} | factor_score:{extras['factor_score']:.1f} | "
            f"theory:{extras['theory_summary']}"
        )
        stock_data_list.append((f"{name}({ts_code})", data_text, extras))
    return stock_data_list


def _persist_evening_decision(today_str, top_picks, decision_json, ai_result, reason):
    result_file = os.path.join(TRACK_PATH, f'brain_evening_{today_str}.json')
    payload = {
        'date': today_str,
        'mode': 'evening',
        'pipeline_top': len(top_picks or []),
        'decision': decision_json,
        'ai_result': ai_result,
        'fallback': True,
        'fallback_reason': reason,
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    tmp_file = result_file + '.tmp'
    with open(tmp_file, 'w', encoding='utf-8') as _f:
        json.dump(payload, _f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, result_file)
    print(f"📝 晚场离线结果已保存: {result_file}")
    return result_file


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

# ═══════════════════════════════════════════════════════════
# [V31 HP-3] 共识度校验与排序调整 (Brain × Math Veto)
# ═══════════════════════════════════════════════════════════

def _consensus_scoring(decision_json: dict, stock_data_list: list) -> dict:
    """
    在交叉验证后，计算每一只候选股的 MathVerdict 结构化结果，
    与 AI 原始置信度(confidence 1-10) 进行共识，重新排序。
    """
    if not decision_json or not decision_json.get("picks"):
        return decision_json

    try:
        from yoga_math_veto import evaluate_candidate, assess_data_quality
    except ImportError as e:
        print(f"⚠️ [HP-3] 导入 math_veto 失败: {e}")
        return decision_json

    # 1. 探测全局可用数据源
    available_sources = ["price"]
    try:
        from kpl_stock_xray import xray_stock
        available_sources.append("kpl")
    except ImportError:
        pass

    data_quality = assess_data_quality(available_sources)
    decision_json.setdefault("summary", {})
    decision_json["summary"]["data_quality"] = data_quality
    decision_json["summary"]["data_sources"] = available_sources
    
    by_consensus = {"AGREE": 0, "AGREE_PASS": 0, "NEUTRAL": 0, "CONFLICT": 0, "VETOED": 0}
    vetoed_codes = []

    for pick in decision_json["picks"]:
        action = pick.get("action", "WATCH")
        is_bullish = action == "BUY"
        ts_code = pick.get("ts_code", "")
        base_score = float(pick.get("confidence", 5))

        # 提取触发百分比，这通常可以简化或者从 pick 中提取
        # evaluate_candidate 有默认值
        verdict = evaluate_candidate(
            ts_code=ts_code,
            is_bullish=is_bullish,
            available_sources=available_sources
        )
        
        pick["math_veto"] = {
            "verdict": verdict.verdict,
            "severity": verdict.severity,
            "rules_hit": [
                {"rule": r.rule, "value": r.value, "signed_weight": r.signed_weight, "description": r.description} 
                for r in verdict.rules_hit
            ],
            "rules_skipped": verdict.rules_skipped,
            "degraded": verdict.degraded,
            "advisory_only": verdict.advisory_only
        }

        # 三态/五态判定
        math_warn = verdict.severity >= 1
        math_block = verdict.severity >= 3

        if is_bullish and math_block:
            consensus_label = "VETOED"
        elif is_bullish and math_warn:
            consensus_label = "CONFLICT"
        elif is_bullish and not math_warn:
            consensus_label = "AGREE"
        elif not is_bullish and not math_warn:
            consensus_label = "AGREE_PASS"
        else:
            consensus_label = "NEUTRAL"
        
        if data_quality < 0.6:
            consensus_label = "NEUTRAL"

        by_consensus[consensus_label] = by_consensus.get(consensus_label, 0) + 1
        if consensus_label == "VETOED":
            vetoed_codes.append(ts_code)

        # 连续型共识分
        ai_normalized = (base_score - 5.0) / 5.0
        math_weight_sum = sum(r.signed_weight for r in verdict.rules_hit)
        math_normalized = max(-1.0, min(1.0, math_weight_sum))
        raw_consensus = (ai_normalized * math_normalized + 1) / 2.0
        consensus_score = raw_consensus * data_quality + 0.5 * (1 - data_quality)
        
        pick["consensus"] = {
            "label": consensus_label,
            "score": round(consensus_score, 3),
            "confidence": round(data_quality, 2),
            "reason_brief": f"AI({action})+Math({verdict.verdict})"
        }

        # 排序权重调整公式 (同比例缩放版)
        bonus = (consensus_score - 0.5) * 3.0
        penalty_map = {"AGREE": 0, "AGREE_PASS": 0, "NEUTRAL": -0.3, "CONFLICT": -1.2, "VETOED": -2.5}
        penalty = penalty_map.get(consensus_label, 0)
        
        bonus *= data_quality
        penalty *= (0.5 + 0.5 * data_quality)

        final_score = max(0.0, min(10.0, base_score + bonus + penalty))

        # 记录 rank before
        pick["scoring"] = {
            "base_score": base_score,
            "consensus_bonus": round(bonus, 3),
            "label_penalty": round(penalty, 3),
            "final_score": round(final_score, 3),
        }
        
        pick["audit"] = {
            "vetoed_kept_for_review": consensus_label == "VETOED",
            "review_priority": "high" if consensus_label in ["CONFLICT", "VETOED"] else "normal"
        }

    # 排序与赋值
    for i, pick in enumerate(decision_json["picks"]):
        pick["scoring"]["rank_before_consensus"] = i + 1

    decision_json["picks"].sort(key=lambda x: x["scoring"]["final_score"], reverse=True)

    for i, pick in enumerate(decision_json["picks"]):
        pick["scoring"]["rank_after_consensus"] = i + 1

    best = decision_json["picks"][0]["ts_code"] if decision_json["picks"] and decision_json["picks"][0]["action"] == "BUY" else None
    decision_json["best_pick"] = best
    
    decision_json["summary"]["by_consensus"] = by_consensus
    decision_json["summary"]["vetoed_codes"] = vetoed_codes
    decision_json["summary"]["degradation_applied"] = data_quality < 0.85

    return decision_json



def _stock_extras_lookup(stock_data_list: list) -> dict:
    lookup = {}
    for name_ts, _data_text, extras in stock_data_list or []:
        ts_code = str(extras.get("ts_code", "") or "")
        code = ts_code.split(".")[0]
        if ts_code:
            lookup[ts_code] = extras
        if code:
            lookup[code] = extras
        if name_ts:
            lookup[str(name_ts)] = extras
    return lookup


def _extras_for_pick(pick: dict, lookup: dict) -> dict:
    ts_code = str(pick.get("ts_code", "") or "")
    code = ts_code.split(".")[0]
    return lookup.get(ts_code) or lookup.get(code) or {}


def _pick_name_from_section(name_ts: str, extras: dict) -> str:
    if extras.get("name"):
        return str(extras.get("name"))
    return str(name_ts).split("(")[0].strip()


def _gate_direct_pick(name_ts: str, extras: dict, verdict) -> dict:
    decision_value = getattr(verdict.decision, "value", str(verdict.decision))
    action = verdict.suggested_action or ("WATCH" if decision_value == "BUDGET_BLOCK" else "REJECT")
    return _merge_v32_pick_fields({
        "ts_code": str(extras.get("ts_code", "") or ""),
        "name": _pick_name_from_section(name_ts, extras),
        "action": action,
        "confidence": int(verdict.suggested_confidence or (4 if action == "WATCH" else 3)),
        "reason": f"AI Gate直接处理: {verdict.reason}",
        "bear_score": 9 if action == "REJECT" else 6,
        "ai_gate": {
            "decision": decision_value,
            "composite_score": verdict.composite_score,
            "reason": verdict.reason,
        },
    }, extras)


def _merge_v32_pick_fields(pick: dict, extras: dict) -> dict:
    merged = dict(pick)
    if extras.get("_ai_gate"):
        merged["ai_gate"] = dict(extras.get("_ai_gate") or {})

    direct_keys = (
        "prefilter_score",
        "prefilter_status",
        "lupm_score",
        "lupm_data_quality",
        "limit_up_prob",
        "overnight_premium_score",
        "l2_risk_label",
        "recall_path_count",
        "source",
        "trade_style",
    )
    for key in direct_keys:
        if key in extras:
            merged[key] = extras.get(key)

    merged["l2_veto"] = bool(extras.get("l2_veto", merged.get("l2_veto", False)))
    if extras.get("data_freshness") and "data_freshness" not in merged:
        merged["data_freshness"] = extras.get("data_freshness")
    if extras.get("stale_flags") and "stale_flags" not in merged:
        merged["stale_flags"] = extras.get("stale_flags")
    return merged


def _build_xgb_features_for_pick(pick: dict, extras: dict) -> dict:
    try:
        from yoga_features import build_features
        confidence = float(pick.get("confidence", 0) or 0)
        return build_features({
            "ts_code": pick.get("ts_code") or extras.get("ts_code"),
            "name": pick.get("name"),
            "volume_ratio": extras.get("volume_ratio"),
            "consecutive_limits": extras.get("consecutive_limits"),
            "market_temperature": extras.get("env_score") or extras.get("regime_score"),
            "seal_probability": (
                float(extras.get("lupm_score", 0) or 0) / 100.0
                if float(extras.get("lupm_data_quality", 0) or 0) >= 0.5 else 0.0
            ),
            "dragon_tiger_seat_score": float((extras.get("score_detail") or {}).get("dragon_tiger", 0) or 0) / 100.0,
            "narrative_layer": extras.get("narrative_layer"),
            "ai_bullish": confidence / 10.0 if confidence > 0 else None,
            "ai_verdict": pick.get("action", ""),
        })
    except Exception:
        return {"ai_bullish": 0.5}


def _apply_v32_decision_guards(decision_json: dict, stock_data_list: list, env_info: dict) -> dict:
    """把 V32 的门禁/数据质量/硬否决真正落到 Brain 输出上。"""
    if not decision_json or not decision_json.get("picks"):
        return decision_json

    lookup = _stock_extras_lookup(stock_data_list)
    guard_count = 0
    for pick in decision_json.get("picks", []):
        extras = _extras_for_pick(pick, lookup)
        pick.update(_merge_v32_pick_fields(pick, extras))
        pick["action"] = str(pick.get("action", "WATCH") or "WATCH").upper()
        notes = []

        if extras.get("l2_veto") or extras.get("l2_risk_label") == "ACTIVE_DUMP":
            if pick.get("action") != "REJECT":
                pick["action"] = "REJECT"
                pick["bear_score"] = max(9, int(pick.get("bear_score", 5) or 5))
                notes.append("L2 ACTIVE_DUMP硬否决")

        try:
            dq = float(extras.get("lupm_data_quality", 0) or 0)
            lupm_score = float(extras.get("lupm_score", 50) or 50)
            if dq < 0.5 and pick.get("action") == "BUY":
                pick["action"] = "WATCH"
                notes.append(f"LUPM数据质量{dq:.0%}<50%，BUY降级WATCH")
            elif dq >= 0.5 and lupm_score < 30 and pick.get("action") != "REJECT":
                pick["action"] = "REJECT"
                pick["bear_score"] = max(8, int(pick.get("bear_score", 5) or 5))
                notes.append(f"LUPM高质量低分{lupm_score:.0f}，硬否决")
        except Exception:
            pass

        gate_info = extras.get("_ai_gate") or {}
        gate_decision = gate_info.get("decision")
        if gate_decision == "AUTO_REJECT" and pick.get("action") != "REJECT":
            pick["action"] = "REJECT"
            pick["bear_score"] = max(8, int(pick.get("bear_score", 5) or 5))
            notes.append(f"AI Gate AUTO_REJECT: {gate_info.get('reason', '')}")
        elif gate_decision == "BUDGET_BLOCK" and pick.get("action") == "BUY":
            pick["action"] = "WATCH"
            notes.append("AI预算阻断，BUY降级WATCH")
        elif gate_decision == "AUTO_PASS" and pick.get("action") == "WATCH":
            try:
                dq = float(extras.get("lupm_data_quality", 1) or 1)
            except Exception:
                dq = 1
            if dq >= 0.5 and not extras.get("l2_veto"):
                pick["action"] = "BUY"
                pick["confidence"] = max(int(pick.get("confidence", 6) or 6), int(gate_info.get("suggested_confidence", 8) or 8))
                notes.append("AI Gate AUTO_PASS且数据质量通过，WATCH提升BUY")

        if pick.get("action") == "BUY":
            try:
                from yoga_xgb_gate import evaluate_buy_gate
                xgb_gate = evaluate_buy_gate(_build_xgb_features_for_pick(pick, extras), ai_verdict=pick.get("action"))
                pick["xgb_gate"] = xgb_gate
                if not xgb_gate.get("passed"):
                    pick["action"] = "WATCH"
                    notes.append(xgb_gate.get("reason", "XGB门禁未通过"))
            except Exception as _xgb_guard_err:
                pick["xgb_gate_error"] = str(_xgb_guard_err)

        if notes:
            pick["v32_guard"] = " | ".join(notes)
            guard_count += 1

    if guard_count:
        print(f"   🧯 [V32 Guard] {guard_count}只候选被门禁/数据质量修正")
    return decision_json


def ai_decision(auction_summary, stock_data_list, env_info):
    """
    两步AI (Gemini 3 Pro + 数据驱动):
    1. 量价结构分析 → JSON决策
    2. 投研语气 → 微信推送
    """
    print(f"🤖 [阶段1] 量价结构分析(V14.3)...")

    # V18.1: 分批分析策略 — 每批最多 BATCH_SIZE 只，全量AI分析不丢弃
    BATCH_SIZE = 7  # R1 验证安全值：7只/批 JSON 绝不截断
    _overflow_picks = []  # 向后兼容(不再使用)

    # [V32.3] AI Gate 前置门禁：强否/预算阻断不再进入昂贵AI深审。
    _gate_direct_picks = []
    try:
        from yoga_ai_gate import get_gate, candidate_from_brain_pick
        _gate = get_gate()
        _ai_stock_data_list = []
        for name_ts, data_text, extras in stock_data_list:
            cand_data = {**extras, "ts_code": extras.get("ts_code", ""), "name": name_ts.split(' ')[0]}
            cand = candidate_from_brain_pick(cand_data)
            verdict = _gate.evaluate(cand)
            gate_decision = getattr(verdict.decision, "value", str(verdict.decision))
            extras["_ai_gate"] = {
                "decision": gate_decision,
                "composite_score": verdict.composite_score,
                "reason": verdict.reason,
                "suggested_action": verdict.suggested_action,
                "suggested_confidence": verdict.suggested_confidence,
            }
            if gate_decision in ("AUTO_REJECT", "BUDGET_BLOCK"):
                _gate_direct_picks.append(_gate_direct_pick(name_ts, extras, verdict))
                continue
            if gate_decision == "AUTO_PASS":
                dq_raw = extras.get("lupm_data_quality")
                try:
                    dq = float(dq_raw)
                except Exception:
                    dq = 0
                if dq_raw is not None and dq >= 0.5 and not extras.get("l2_veto"):
                    _gate_direct_picks.append(_gate_direct_pick(name_ts, extras, verdict))
                    continue
            if verdict.decision.is_ai:
                _gate.record_ai_call(verdict.decision)
            _ai_stock_data_list.append((name_ts, data_text, extras))
        stock_data_list = _ai_stock_data_list
        _gate.flush_log()
    except Exception as e:
        print(f"⚠️ AI Gate 前置执行失败: {e}")

    if not stock_data_list and _gate_direct_picks:
        decision = {
            "market_ok": env_info.get("env_score", 50) >= 30,
            "market_comment": "全部候选已由AI Gate直接处理",
            "picks": _gate_direct_picks,
            "total_position": 0,
            "best_pick": next((p.get("ts_code") for p in _gate_direct_picks if p.get("action") == "BUY"), None),
            "summary": {"ai_gate_direct": len(_gate_direct_picks)},
        }
        readable = "\n".join(f"- [{p['action']}] {p.get('name', p.get('ts_code'))}: {p.get('reason','')}" for p in _gate_direct_picks)
        return decision, readable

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

        # [V15.0] 开盘啦实时数据注入
        _kpl_line = ""
        if KPL_OK:
            try:
                _kpl = _get_kpl()
                _ts = extras.get('ts_code', name.split('(')[-1].rstrip(')') if '(' in name else '')
                _stock_id = _ts.split('.')[0] if _ts else ''
                if _stock_id:
                    _rb = _kpl.summarize_red_ball(_stock_id)
                    _au = _kpl.summarize_auction(_stock_id)
                    if _rb:
                        _kpl_line += f"KPL大单: {_rb}\n"
                        extras['kpl_context'] = f"KPL大单: {_rb}"  # [V17.4-KPL-Fix] 供Adversarial使用
                    if _au:
                        _kpl_line += f"KPL竞价: {_au}\n"
            except Exception as _ke:
                print(f"  ⚠️ [KPL] 个股数据注入失败({name}): {_ke}")

        # [V32] LUPM 封板概率模型注入
        _lupm_line = ""
        if HAS_LUPM:
            try:
                _ts = extras.get('ts_code', name.split('(')[-1].rstrip(')') if '(' in name else '')
                if _ts:
                    _rep = evaluate_one(_ts, extras)
                    _lupm_line = format_for_brain_prompt(_rep) + "\n"
                    extras['lupm_score'] = _rep.lupm_score
                    extras['lupm_data_quality'] = _rep.data_quality
                    print(f"  🧠 [LUPM] {_ts} 注入成功 (score={_rep.lupm_score:.0f})")
            except Exception as _le:
                print(f"  ⚠️ [LUPM] {_ts} 注入失败: {_le}")

        # [V25.1] 概念密度 + 热门对齐标签注入
        _concept_line = ""
        try:
            from kpl_concept_map import get_concept_map
            _cmap = get_concept_map()
            _ts = extras.get('ts_code', name.split('(')[-1].rstrip(')') if '(' in name else '')
            _stock_id = _ts.split('.')[0] if _ts else ''
            if _stock_id and _cmap.loaded:
                _concepts = _cmap.get_stock_concepts(_stock_id)
                _cc = len(_concepts)
                if _cc > 0:
                    if 3 <= _cc <= 8:
                        _density = '🔬精准'
                    elif _cc >= 15:
                        _density = '⚠️泛滥'
                    elif _cc <= 2:
                        _density = '稀疏'
                    else:
                        _density = '适中'
                    _top3 = ', '.join(_concepts[:3])
                    _concept_line = f"概念: {_cc}个({_density}) [{_top3}]\n"
        except Exception:
            pass

        stock_sections += (
            f"\n--- 第{i}只: {name} {_style_tag} | 系统分:{extras.get('composite_score','?')} | 因子分:{_fscore} {zt_tag}{_sector_info}\n"
            f"因子信号: {_fsignal}\n"
            f"{_theory_line}"
            f"{_sentiment_line}"
            f"{_alpha_line}"
            f"{_zone_line}"
            f"高开:{extras.get('pct_chg','?')}% | 金额:{extras.get('auction_amount_wan','?')}万 | "
            f"换手:{extras.get('auction_turnover','?')}%\n"
            f"{_kpl_line}"
            f"{_concept_line}"
            f"{data_text}\n"
            # [V17.4-Prompt] ContextBuilder卡片 + 反身性告警
            + (f"\n📊 【智能诊断卡】\n{extras.get('_context_card','')}\n" if extras.get('_context_card') else "")
            + (f"\n{'='*30}\n⚠️ 【反身性警告·优先阅读】\n{extras.get('_adversarial_alert','')}\n{'='*30}\n" if extras.get('_adversarial_alert') else "")
        )  # /V17.4-Prompt

    env_desc = env_info.get('env_desc', '未知')

    # [V15.0] 开盘啦市场级数据注入
    kpl_market_ctx = ""
    if KPL_OK:
        try:
            _kpl = _get_kpl()
            _em = _kpl.get_emotion_metrics()
            if _em:
                _seal = _em.get('seal_rate', '?')
                _zt = _em.get('zt_count', '?')
                _dt = _em.get('dt_count', '?')
                kpl_market_ctx = f"\n[开盘啦实时] 封板率:{_seal}% | 涨停:{_zt} | 跌停:{_dt}"
            _radar = _kpl.get_radar()
            if _radar and _radar.get('list'):
                _top3 = _radar['list'][:3]
                _radar_text = "; ".join(str(r) for r in _top3)
                kpl_market_ctx += f"\n[盘中雷达] {_radar_text}"
            # [V17.2+] 涨停表现(含涨停原因)
            try:
                _zt_perf = _kpl.get_limitup_performance()
                if _zt_perf and _zt_perf.get('list'):
                    _zt_list = _zt_perf['list'][:10]
                    _zt_lines = []
                    for _z in _zt_list:
                        if isinstance(_z, list) and len(_z) >= 7:
                            _zt_lines.append(f"{_z[1]}({_z[0]})-{_z[5] if len(_z)>5 else ''}封单{round(_z[6]/1e8,1) if len(_z)>6 and _z[6] else '?'}亿")
                    if _zt_lines:
                        kpl_market_ctx += f"\n[涨停表现] {'; '.join(_zt_lines[:5])}"
            except Exception:
                pass
            # [V17.2+] 龙虎榜竞价(激活死代码)
            try:
                _dtb = _kpl.get_dragon_tiger_auction()
                if _dtb and _dtb.get('list'):
                    _dtb_count = len(_dtb['list'])
                    kpl_market_ctx += f"\n[龙虎榜竞价] {_dtb_count}只上榜股竞价数据"
            except Exception:
                pass
            # [V25.1] 概念热力注入
            try:
                from kpl_concept_map import get_concept_map
                _cmap_mkt = get_concept_map()
                _sector_data = _kpl.get_sector_list()
                if _sector_data:
                    _concept_heat = _cmap_mkt.score_concept_heat_market(_sector_data)
                    if _concept_heat:
                        kpl_market_ctx += f"\n[概念热力] {_concept_heat}"
            except Exception:
                pass
        except Exception as _ke2:
            print(f"  ⚠️ [KPL] 市场数据注入失败: {_ke2}")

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
    # [V17.4-Finalize] 追加赢家分析摘要（更精细的盈亏统计）
    try:
        from yoga_evolution import get_perf_context_for_brain
        _perf_ext = get_perf_context_for_brain()
        if _perf_ext:
            feedback_ctx = (feedback_ctx + "\n" + _perf_ext).strip() if feedback_ctx else _perf_ext
            print(f"  📊 [V17.4] 赢家绩效摘要已融合 ({len(_perf_ext)}字)")
    except Exception:
        pass

    env_score = env_info.get('env_score', '50')

    # V6.0: 情报上下文
    # [V18.0] 并发加载所有上下文模块（替代原串行逐个加载）
    def _load_intel():
        if INTEL_OK:
            try:
                ctx = yoga_loader.get_intel_context()
                if ctx: print(f"📡 情报已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_narrative():
        if NARRATIVE_OK:
            try:
                ctx = get_narrative_context()
                if ctx: print(f"🧩 叙事已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_prediction():
        if PREDICTION_OK:
            try:
                ctx = get_prediction_context()
                if ctx: print(f"🔮 消息预判已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_signal_feedback():
        if SIGNAL_FEEDBACK_OK:
            try:
                ctx = get_signal_feedback()
                if ctx: print(f"📡 信号反馈已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_calibration():
        try:
            ctx = get_signal_calibration_warning()
            if ctx: print(f"⚠️ 校准反馈已加载 ({len(ctx)}字)")
            return ctx or ""
        except: return ""

    def _load_cross_val():
        if CROSS_VAL_OK:
            try:
                ctx = get_cross_validation_context()
                if ctx: print(f"🔀 因子交叉验证已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_finbert():
        if FINBERT_OK:
            try:
                ctx = get_sentiment_summary()
                if ctx: print(f"🧠 FinBERT 情绪已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_garch():
        if GARCH_OK:
            try:
                ctx = get_volatility_context()
                if ctx: print(f"📈 GARCH 波动率已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_morning():
        if MORNING_OK:
            try:
                ctx = get_morning_narrative_context()
                if ctx: print(f"🌅 晨间发酵已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_logic():
        if LOGIC_OK:
            try:
                ctx = get_logic_picks_context()
                if ctx: print(f"🎯 逻辑线推荐已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_capital():
        if CAPITAL_OK:
            try:
                ctx = get_capital_convergence_context()
                if ctx: print(f"💰 资金合力已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_lifecycle():
        if LIFECYCLE_OK:
            try:
                ctx = get_lifecycle_context()
                if ctx: print(f"📜 叙事生命周期已加载 ({len(ctx)}字)")
                return ctx or ""
            except: pass
        return ""

    def _load_sector():
        if SECTOR_OK:
            try:
                _sector_data = jaeger_sector_rotation.analyze_sector_rotation()
                ctx = jaeger_sector_rotation.get_sector_context(_sector_data)
                if ctx: print(f"🔥 板块数据已加载 ({_sector_data.get('total_sectors', 0)}个板块)")
                return ctx or ""
            except Exception as e:
                print(f"⚠️ 板块数据加载失败: {e}")
        return ""

    def _load_sector_lifecycle_quant():
        """Prompt #8: 板块生命周期量化上下文"""
        try:
            _track = os.path.join(BASE_PATH, 'track')
            _sr_files = sorted(glob.glob(os.path.join(_track, 'sector_rotation_*.json')))
            if len(_sr_files) < 2:
                return ""
            _recent = _sr_files[-5:]

            # 统计近5天热板块出现次数，作为days_active与zt_count代理
            _sector_hist = {}
            for _idx, _f in enumerate(_recent):
                _d = safe_json_load(_f, {})
                _hot = _d.get('hot_sectors', []) or []
                for _row in _hot[:20]:
                    _name = str(_row.get('name', '')).strip()
                    if not _name:
                        continue
                    _sector_hist.setdefault(_name, [0] * len(_recent))
                    _sector_hist[_name][_idx] = int(float(_row.get('count', _row.get('hot_count', 1)) or 1))

            if not _sector_hist:
                return ""

            _lines = ["近期热点板块生命周期量化判断:"]
            for _sec, _series in list(_sector_hist.items())[:8]:
                _days_active = sum(1 for x in _series if x > 0)
                _dragon = [min(6, 1 + int(x / 3)) for x in _series]
                _avg_pct = [float(x) * 0.35 for x in _series]
                _new_ratio = [0.55 if x <= 2 else 0.35 for x in _series]
                _lc = sector_lifecycle_judge(
                    days_active=_days_active,
                    zt_counts=_series,
                    dragon_boards=_dragon,
                    avg_pct=_avg_pct,
                    new_stock_ratio=_new_ratio,
                )
                _lines.append(
                    f"- {_sec}: {_lc.get('lifecycle')} | 权重x{_lc.get('weight_adjustment',1.0):.2f} | {_lc.get('action','')}"
                )
            _lines.append("决策原则: growth可积极参与, peak只做龙头, decline/death谨慎或回避。")
            _ctx = "\n".join(_lines)
            print(f"🧭 板块生命周期量化已加载 ({len(_ctx)}字)")
            return _ctx
        except Exception as e:
            print(f"⚠️ 生命周期量化加载失败: {e}")
            return ""

    # [V19.0 Hermes] 认知中枢上下文加载器
    def _load_hermes_memory():
        """加载 Hermes 语义记忆 + 近期教训作为 Brain 上下文"""
        try:
            from yoga_hermes_memory import get_brain_context
            ctx = get_brain_context(max_insights=5, max_recent_lessons=3)
            if ctx:
                print(f"🧠 [Hermes] 记忆上下文已加载 ({len(ctx)}字)")
            return ctx or ""
        except Exception as e:
            print(f"⚠️ [Hermes] 记忆加载失败: {e}")
            return ""

    def _load_hermes_awareness():
        """加载 Hermes 态势感知简报"""
        try:
            from yoga_hermes_awareness import generate_awareness_brief
            brief = generate_awareness_brief()
            if brief:
                print(f"📡 [Hermes] 态势简报已生成")
            return brief or ""
        except Exception as e:
            print(f"⚠️ [Hermes] 态势感知失败: {e}")
            return ""

    # [V20.2] BacktestHub 策略绩效 + 信心度校准
    def _load_strategy_perf():
        """加载各策略历史胜率上下文"""
        try:
            from yoga_backtest_hub import get_strategy_performance_context
            ctx = get_strategy_performance_context()
            if ctx: print(f"📊 [V20.2] 策略胜率已加载 ({len(ctx)}字)")
            return ctx or ""
        except Exception as e:
            print(f"⚠️ [V20.2] 策略胜率加载失败: {e}")
            return ""

    def _load_conf_calibration():
        """加载信心度校准上下文"""
        try:
            from yoga_backtest_hub import get_confidence_calibration_context
            ctx = get_confidence_calibration_context()
            if ctx: print(f"📊 [V20.2] 信心度校准已加载 ({len(ctx)}字)")
            return ctx or ""
        except Exception as e:
            print(f"⚠️ [V20.2] 信心度校准加载失败: {e}")
            return ""

    # [V25.1] KPL 概念共振校准
    def _load_kpl_calibration():
        """加载 KPL 概念共振校准上下文（250天回测产出）"""
        try:
            from yoga_backtest_hub import get_kpl_calibration_context
            ctx = get_kpl_calibration_context()
            if ctx: print(f"🔬 [V25.1] KPL概念共振校准已加载 ({len(ctx)}字)")
            return ctx or ""
        except Exception as e:
            print(f"⚠️ [V25.1] KPL校准加载失败: {e}")
            return ""

    # [V19.0] 并发执行所有上下文加载（含Hermes）
    _ctx_loaders = {
        'intel': _load_intel,
        'narrative': _load_narrative,
        'prediction': _load_prediction,
        'signal_feedback': _load_signal_feedback,
        'calibration': _load_calibration,
        'cross_val': _load_cross_val,
        'finbert': _load_finbert,
        'garch': _load_garch,
        'morning': _load_morning,
        'logic': _load_logic,
        'capital': _load_capital,
        'lifecycle': _load_lifecycle,
        'sector': _load_sector,
        'sector_lifecycle_quant': _load_sector_lifecycle_quant,
        # [V19.0 Hermes] 认知中枢上下文
        'hermes_memory': _load_hermes_memory,
        'hermes_awareness': _load_hermes_awareness,
        # [V20.2 BacktestHub] 策略胜率 + 信心度校准
        'strategy_perf': _load_strategy_perf,
        'conf_calibration': _load_conf_calibration,
        # [V25.1] KPL 概念共振校准
        'kpl_calibration': _load_kpl_calibration,
    }
    _ctx_results = {}
    print(f"🚀 [V19.0] 并发加载 {len(_ctx_loaders)} 个上下文模块（含Hermes认知）...")
    with ThreadPoolExecutor(max_workers=8) as _pool:
        _futures = {_pool.submit(fn): name for name, fn in _ctx_loaders.items()}
        for _f in as_completed(_futures):
            _name = _futures[_f]
            try:
                _ctx_results[_name] = _f.result()
            except Exception as _e:
                print(f"  ⚠️ {_name} 加载失败: {_e}")
                _ctx_results[_name] = ""

    intel_ctx = _ctx_results.get('intel', '')
    narrative_ctx = _ctx_results.get('narrative', '')
    prediction_ctx = _ctx_results.get('prediction', '')
    if prediction_ctx:
        narrative_ctx = (narrative_ctx or '') + '\n' + prediction_ctx
    signal_feedback_ctx = _ctx_results.get('signal_feedback', '')
    calibration_warning = _ctx_results.get('calibration', '')
    cross_val_ctx = _ctx_results.get('cross_val', '')
    finbert_ctx = _ctx_results.get('finbert', '')
    garch_ctx = _ctx_results.get('garch', '')
    morning_ferment_ctx = _ctx_results.get('morning', '')
    logic_picks_ctx = _ctx_results.get('logic', '')
    capital_ctx = _ctx_results.get('capital', '')
    lifecycle_ctx = _ctx_results.get('lifecycle', '')
    sector_ctx = _ctx_results.get('sector', '')
    sector_lifecycle_quant_ctx = _ctx_results.get('sector_lifecycle_quant', '')
    hermes_memory_ctx = _ctx_results.get('hermes_memory', '')
    hermes_awareness_ctx = _ctx_results.get('hermes_awareness', '')
    strategy_perf_ctx = _ctx_results.get('strategy_perf', '')
    conf_calibration_ctx = _ctx_results.get('conf_calibration', '')
    kpl_calibration_ctx = _ctx_results.get('kpl_calibration', '')  # [V25.1]

    # [V18.0] 预计算条件块（修复 Python 3.11 嵌套 f-string 兼容性）
    _intel_block = ""
    if intel_ctx:
        _intel_block = ("## 情报参考\n" + intel_ctx +
            "\n\n战术价位须体现在entry_price/stop_loss中, 基本面利好利空须影响confidence.\n\n")

    _narrative_block = ""
    if narrative_ctx:
        _narrative_block = ("## 市场叙事推演参考 (V12.6)\n" + narrative_ctx +
            "\n\n注意: 叙事推演是对全市场逻辑线的宏观判断.\n"
            "- 如果候选股处于假主线套利逻辑线中, confidence -1\n"
            "- 如果候选股处于真主线启动逻辑线中, confidence +1\n"
            "- 如果叙事判断无主线混沌, 整体保持谨慎, total_position不超过20\n"
            "- 关注叙事中的资金扩散度判断: 扩散度低=情绪炒作, 不追\n\n")

    _sector_block = ""
    if sector_ctx:
        _sector_block = ("## 板块轮动参考 (V12.3)\n" + sector_ctx +
            "\n\n候选股若属于当日涨幅前10板块, checklist.sector标热门板块, confidence +1\n"
            "候选股若属于当日跌幅板块, checklist.sector标冷门或退潮, confidence -1\n"
            "候选股为板块龙头(领涨股), 龙头溢价, confidence +2\n\n")

    _finbert_block = ("## 新闻情绪预筛选 (P6.1 FinBERT/hybrid)\n" + finbert_ctx + "\n\n") if finbert_ctx else ""
    _garch_block = ("## 波动率前瞻 (P6.3 GARCH)\n" + garch_ctx + "\n\n") if garch_ctx else ""

    _signal_block = ""
    if signal_feedback_ctx or calibration_warning:
        _signal_block = "## 信号追踪反馈 (P5.1)\n" + (signal_feedback_ctx or "") + "\n" + (calibration_warning or "") + "\n\n"

    # [V20.2] 策略胜率 + 信心度校准注入
    _strategy_perf_block = ""
    if strategy_perf_ctx:
        _strategy_perf_block = ("## 策略模块胜率 (V20.2 数据驱动)\n" + strategy_perf_ctx +
            "\n\n- 来自高胜率策略(ai_focus等)的候选股天然更可靠, 可适当提高confidence\n"
            "- 来自低胜率策略(narrative_mining/intel_auto)的候选股需要更多佐证才能BUY\n\n")
    if conf_calibration_ctx:
        _strategy_perf_block += ("## 信心度校准 (V20.2)\n" + conf_calibration_ctx + "\n\n")

    # [V25.1] KPL 概念共振校准
    if kpl_calibration_ctx:
        _strategy_perf_block += ("## 概念共振校准 (V25.1 回测产出)\n" + kpl_calibration_ctx +
            "\n\n- 当封板率处于P75以上时,情绪主升期,概念对齐的候选股更可信\n"
            "- 概念数3-8个的精准概念股历史合成分最高,概念过多反而稀释选股价值\n\n")

    # ── V25.1: 量化校准系统注入 ──────────────────────────────
    _calibrator_block = ""
    try:
        from yoga_confidence_calibrator import format_calibration_context, compute_factor_percentiles
        # 构造候选股列表（提取因子评分）
        _cal_candidates = []
        for _cname, _cdata, _cextras in stock_data_list:
            _cal_candidates.append({
                "ts_code": _cextras.get("ts_code", _cname.split("(")[-1].rstrip(")") if "(" in _cname else ""),
                "name": _cname.split("(")[0] if "(" in _cname else _cname,
                "factor_score": float(_cextras.get("factor_score", 0) or 0),
            })
        # 计算因子百分位
        _cal_candidates = compute_factor_percentiles(_cal_candidates)
        # 生成校准上下文
        _calibrator_block = "\n\n" + format_calibration_context(_cal_candidates) + "\n\n"
        print(f"  🎯 [V25.1] 量化校准注入: {len(_cal_candidates)}只候选")
    except Exception as _cal_e:
        print(f"  ⚠️ [V25.1] 校准注入失败: {_cal_e}")

    _morning_block = ""
    if morning_ferment_ctx:
        _morning_block = ("## 晨间发酵推演 (P8 V13.1)\n" + morning_ferment_ctx +
            "\n\n- 逻辑线加速发酵/继续发酵, 相关候选股 confidence +1\n"
            "- 逻辑线边际衰减/逻辑否定, 相关候选股 confidence -1\n\n")

    _logic_block = ""
    if logic_picks_ctx:
        _logic_block = ("## 逻辑线选股推荐 (P9 V13.1)\n" + logic_picks_ctx +
            "\n\n注意: 以上推荐仅供参考, 不替代你的独立分析. 候选股如出现在推荐列表中, 可作为额外加分项(confidence +1).\n\n")

    _capital_block = ""
    if capital_ctx:
        _capital_block = ("## 资金合力检测 (P12 V13.1)\n" + capital_ctx +
            "\n\n- 合力>=70分(3渠道确认): 叙事可信, 相关候选股 confidence +2\n"
            "- 合力40-70(2渠道确认): 叙事待验证, 保持中性\n"
            "- 合力<40(1渠道或0): 叙事缺乏资金支撑, candidate confidence -1\n\n")

    _lifecycle_block = ""
    if lifecycle_ctx:
        _lifecycle_block = ("## 叙事生命周期 (P10 V13.1)\n" + lifecycle_ctx +
            "\n\n- 诞生/验证/加速阶段(可操作窗口): 可适度参与\n"
            "- 高潮阶段: 不追高, 已持有可逐步止盈\n"
            "- 分歧/衰减阶段(危险窗口): 相关候选股 confidence -1\n\n")

    _sector_lifecycle_quant_block = ""
    if sector_lifecycle_quant_ctx:
        _sector_lifecycle_quant_block = ("## 板块生命周期量化 (Prompt #8)\n" + sector_lifecycle_quant_ctx +
            "\n\n- lifecycle=growth 可适度提高候选优先级\n"
            "- lifecycle=peak 仅保留龙头候选, 跟风降级WATCH\n"
            "- lifecycle=decline/death 对应板块候选优先REJECT\n\n")

    # [V19.0 Hermes] 态势感知 + 记忆上下文块
    _hermes_block = ""
    if hermes_awareness_ctx:
        _hermes_block += hermes_awareness_ctx + "\n\n"
    if hermes_memory_ctx:
        _hermes_block += hermes_memory_ctx + "\n\n"

    # --- 第1步: 数据驱动结构化分析 JSON (V14.3: 精简版) ---
    # [V19.0] 态势感知放在 prompt 最开头（LLM 对开头信息权重最高）
    _role_line = "你是一位资深A股短线交易分析师，擅长量价分析和游资手法判读。"
    json_prompt = _hermes_block + _role_line + f"""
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
      "sentiment_label": "BULLISH/BEARISH/NEUTRAL"（综合情绪标签）,
      "scenario_bull": {{
        "probability": 0.0-1.0（看多剧本概率，如0.65）,
        "trigger_condition": "看多成立的具体条件（价格/量/消息）如: 09:30前封板且量超昨日1.5倍",
        "price_target": "目标价",
        "key_reasoning": "看多的核心逻辑一句话"
      }},
      "scenario_bear": {{
        "probability": 0.0-1.0（看空/止损剧本概率），
        "trigger_condition": "止损触发的具体条件，如: 跌破XX且量能放大",
        "stop_loss": "止损价格",
        "key_reasoning": "看空的核心逻辑一句话"
      }},
      "adversarial_response": "若数据中有【反身性警告】，必须在此字段正面回应你的判断；若无警告则填null",
      "key_checkpoints": ["次日09:30前可验证的关键信号1", "可验证的关键信号2"]
    }}  // V17.4-Schema
  ],
  "best_pick": "最佳标的ts_code或null",
  "total_position": 总仓位百分比
}}

{_intel_block}{_narrative_block}{_sector_block}{_finbert_block}{_garch_block}{_signal_block}{_strategy_perf_block}{_morning_block}{_logic_block}{_capital_block}{_lifecycle_block}{_sector_lifecycle_quant_block}{_calibrator_block}## 决策纪律（数据+游资双重验证）
- BUY最多2只，宁缺毋滥
- [V17.4] scenario_bull.probability + scenario_bear.probability 之和不超过1.0
- [V17.4] 若存在【反身性警告】，adversarial_response 不允许为null，必须明确表态
- [V17.4] key_checkpoints 必须是明日可量化验证的具体信号，禁止写"继续关注"等模糊表述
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

【🔴 Bear-First 空头攻击前置规则（V23.1重构 — 必须最先执行）】
分析顺序: 先做空头攻击(找5个做空理由) → 幸存者才进入多头分析 → 给BUY/WATCH/REJECT
- 第一步: 对每只候选，先以做空机构调查员身份，找出至少5条做空理由（技术/基本面/资金/筹码/事件）
- 第二步: 逐条攻击，看哪些是实质性风险、哪些是噪音
- 第三步: 存活下来的才进入多头分析框架(ISQ)
- bear_case 不允许为空，至少写3条实质性反面理由
- bear_score ≥ 8 → 自动降级为 WATCH（即使多头逻辑完美）
- bear_score ≥ 9 → 自动 REJECT（仅在bear证据确凿时给9分）
- 如果 bear_case 与 reason 逻辑矛盾（如同时看多看空同一因素）→ confidence -2

【V23 筹码决策规则（数据来自【💎筹码】维度）】
- 获利盘 < 20%: 💎低位筹码区，低吸信号强，confidence +1
- 获利盘 20-40%: 安全区，正常分析
- 获利盘 40-60%: 震荡区，需要更强的催化剂才能BUY
- 获利盘 60-80%: 谨慎区，confidence -1，非强势突破不BUY
- 获利盘 > 80%: 🔴追高禁区，无条件 REJECT（获利盘抛压巨大）
- 集中度 < 0.1 且 获利盘 < 30%: 主力控盘+低吸 → confidence +2（最佳买点信号）
- 若出现【⚠️解禁预警】: bear_score +2，解禁量 > 10%流通股 → 直接 REJECT
- 若出现【⚠️质押】且质押 > 50%: bear_score +3（爆仓风险）

【V23.1 风险护盾决策规则（数据来自高管/调研/大宗/股东/财报维度）】
- 若出现【🔴高管】减持 > 100万股: bear_score +2（高管跑路=最强做空信号）
- 若出现【🟢高管】增持: confidence +1（内部人看多信号）
- 若出现【🔥密集调研】近90天≥10次: confidence +1（可能有未公开催化事件）
- 若出现【🔴大宗】折价 < -5%: bear_score +2（有人不计代价出货）
- 若出现【👥股东】人数变化 < -5%: confidence +1（筹码集中=主力吸筹）
- 若出现【👥股东】人数变化 > +10%: bear_score +1（筹码分散=出货迹象）
- 若出现【🚨财报窗口】: bear_score +3 → 无条件 REJECT（T+2覆盖财报期=赌博）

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

    # V17.5 → V18.1: 分批调用策略
    # 当候选 <= BATCH_SIZE 时，单次调用（原逻辑）
    # 当候选 > BATCH_SIZE 时，分批调用 + 合并 picks
    n_total = len(stock_data_list)

    def _extract_decision_payload(raw_text):
        """统一清洗 AI 返回，尽量恢复出可解析的 decision JSON。"""
        if not raw_text:
            return None
        clean = raw_text.strip()
        if clean.startswith('```'):
            clean = clean.split('\n', 1)[1] if '\n' in clean else clean[3:]
        if clean.endswith('```'):
            clean = clean[:-3]
        clean = clean.strip()
        if not clean.startswith('{'):
            import re as _re
            _json_match = _re.search(r'\{[\s\S]*"picks"[\s\S]*\}', clean)
            if _json_match:
                clean = _json_match.group()
        try:
            return json.loads(clean)
        except json.JSONDecodeError:
            repaired = _repair_truncated_json(clean)
            if repaired:
                return repaired
            node_c = _extract_json_via_deepseek(raw_text, 7)
            if node_c:
                return node_c
            return None

    cache_now_ts = time.time()
    cache_signature = _brain_cache_signature(auction_summary, stock_data_list, env_info, _gate_direct_picks)
    cached_brain_result = _brain_cache_get(cache_signature, cache_now_ts)
    if cached_brain_result:
        cached_decision = cached_brain_result.get('decision')
        cached_readable = cached_brain_result.get('readable_result', '')
        print(
            f"  ♻️ [V32] Brain结果缓存命中: "
            f"{cached_brain_result.get('candidate_count', 0)}只候选 / "
            f"{cached_brain_result.get('gate_direct_count', 0)}只门禁直出"
        )
        return cached_decision, cached_readable

    def _parse_one_json_result(raw_text):
        """解析单次 R1 返回的 JSON，返回 picks list 或 None"""
        payload = _extract_decision_payload(raw_text)
        if payload:
            return payload.get('picks', [])
        return None

    if n_total <= BATCH_SIZE:
        # 单批次 — 原有逻辑
        json_result = call_deepseek(json_prompt, timeout=180) or call_qwen_brain(json_prompt, timeout=120)
    else:
        # ═══ V18.1 分批分析：全量AI分析，不丢弃任何候选 ═══
        # 将 stock_sections 按 "--- 第N只:" 分割为各只的独立文本块
        import re as _re_batch
        _stock_blocks = _re_batch.split(r'(?=\n--- 第\d+只:)', stock_sections)
        _stock_blocks = [b for b in _stock_blocks if b.strip()]

        n_batches = (len(_stock_blocks) + BATCH_SIZE - 1) // BATCH_SIZE
        print(f"  📦 [V18.1] 分批分析: {n_total}只 → {n_batches}批 (每批≤{BATCH_SIZE}只)")

        # 构建 prompt 模板：完整 prompt 中把候选股数据替换为占位符
        _prompt_template = json_prompt.replace(stock_sections, '<<<BATCH_STOCKS>>>')

        all_picks = []
        for batch_idx in range(n_batches):
            start = batch_idx * BATCH_SIZE
            end = min(start + BATCH_SIZE, len(_stock_blocks))
            batch_blocks = _stock_blocks[start:end]
            batch_sections = ''.join(batch_blocks)

            # 用完整模板(含游资心法/ISQ/判断规则) + 该批候选数据
            batch_prompt = _prompt_template.replace('<<<BATCH_STOCKS>>>', batch_sections)

            print(f"  🔄 [批次{batch_idx+1}/{n_batches}] 分析 {end-start} 只...")
            batch_result = call_deepseek(batch_prompt, timeout=180) or call_qwen_brain(batch_prompt, timeout=120)
            batch_picks = _parse_one_json_result(batch_result)
            if batch_picks:
                print(f"  ✅ [批次{batch_idx+1}] 解析成功: {len(batch_picks)} 只")
                all_picks.extend(batch_picks)
            else:
                print(f"  ⚠️ [批次{batch_idx+1}] 解析失败，规则降级该批次")
                for block in batch_blocks:
                    _m = _re_batch.search(r'第\d+只:\s*(\S+)', block)
                    if _m:
                        _bname = _m.group(1).split('[')[0].strip()
                        all_picks.append({
                            'name': _bname, 'action': 'WATCH', 'confidence': 3,
                            'reason': '分批AI分析失败，规则降级',
                            'bear_score': 5, 'position_pct': 0,
                        })

        # 构造合并后的 json_result（用于后续兼容处理）
        json_result = json.dumps({'picks': all_picks}, ensure_ascii=False)
        print(f"  📊 [V18.1] 分批合并完成: {len(all_picks)} 只候选")

    decision = None
    if json_result:
        try:
            decision = _extract_decision_payload(json_result)
            if not decision:
                raise json.JSONDecodeError("无法从AI结果恢复decision JSON", json_result, 0)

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
                    _success_adj = get_evolution_success_boost(_ts, _alpha_warn)
                    if _success_adj != 0:
                        _evo_adj += _success_adj  # V17.1 成功规则叠加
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

            # ── V23.1: 风险护盾硬编码（不依赖LLM自觉）────────────────
            shield_overrides = 0
            _stock_data_text = "\n".join(str(sd) for sd in stock_data_list) if stock_data_list else ""
            for pick in decision.get('picks', []):
                action = pick.get('action', '')
                name = pick.get('name', pick.get('ts_code', '?'))
                ts_code = pick.get('ts_code', '')
                
                # 查找该票的data_parts (从stock_data_list中)
                _this_data = ""
                for sd in (stock_data_list if stock_data_list else []):
                    if isinstance(sd, str) and ts_code in sd:
                        _this_data = sd
                        break
                
                # 硬规则1: 财报窗口 → 无条件REJECT
                if '🚨财报窗口' in _this_data and action != 'REJECT':
                    pick['action'] = 'REJECT'
                    pick['v23_shield'] = '财报窗口期→强制REJECT(T+2覆盖财报=赌博)'
                    print(f"   🚨 [V23.1] {name}: 财报窗口 → 强制REJECT")
                    shield_overrides += 1
                
                # 硬规则2: 获利盘>80% → 无条件REJECT
                if '🔴极高获利盘(追高危险)' in _this_data and action != 'REJECT':
                    pick['action'] = 'REJECT'
                    pick['v23_shield'] = '获利盘>80%→强制REJECT(追高禁区)'
                    print(f"   🔴 [V23.1] {name}: 获利盘>80% → 强制REJECT")
                    shield_overrides += 1
                
                # 硬规则3: 高管大量减持(>100万股) → bear+2
                if '⚠️高管跑路信号' in _this_data:
                    old_bear = int(pick.get('bear_score', 0) or 0)
                    pick['bear_score'] = old_bear + 2
                    pick['v23_shield_bear'] = f'高管大量减持: bear {old_bear}→{old_bear+2}'
                    print(f"   🔴 [V23.1] {name}: 高管减持>100万 → bear_score +2")
                    # 加完之后再检查是否需要降级
                    if pick['bear_score'] >= 9 and pick.get('action') != 'REJECT':
                        pick['action'] = 'REJECT'
                        shield_overrides += 1
                    elif pick['bear_score'] >= 8 and pick.get('action') == 'BUY':
                        pick['action'] = 'WATCH'
                        shield_overrides += 1
                
                # 硬规则4: 折价大宗 → bear+2
                if '⚠️折价出货' in _this_data:
                    old_bear = int(pick.get('bear_score', 0) or 0)
                    pick['bear_score'] = old_bear + 2
                    pick['v23_shield_bear2'] = f'大宗折价出货: bear {old_bear}→{old_bear+2}'
                    print(f"   🔴 [V23.1] {name}: 大宗折价>5% → bear_score +2")
                    if pick['bear_score'] >= 9 and pick.get('action') != 'REJECT':
                        pick['action'] = 'REJECT'
                        shield_overrides += 1
                    elif pick['bear_score'] >= 8 and pick.get('action') == 'BUY':
                        pick['action'] = 'WATCH'
                        shield_overrides += 1

            if shield_overrides:
                print(f"   🛡️ [V23.1] {shield_overrides}只被风险护盾强制降级")
            # ────────────────────────────────────────────────────────────

            if _gate_direct_picks:
                existing_codes = {str(p.get("ts_code", "")).split(".")[0] for p in decision.get("picks", [])}
                merged = 0
                for _gp in _gate_direct_picks:
                    _gcode = str(_gp.get("ts_code", "")).split(".")[0]
                    if _gcode and _gcode not in existing_codes:
                        decision.setdefault("picks", []).append(_gp)
                        existing_codes.add(_gcode)
                        merged += 1
                if merged:
                    decision.setdefault("summary", {})["ai_gate_direct"] = merged
                    print(f"   🚦 [AI Gate] {merged}只候选由门禁直接合入")

            decision = _apply_v32_decision_guards(decision, stock_data_list, env_info)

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
            if _gate_direct_picks:
                decision.setdefault("picks", []).extend(_gate_direct_picks)
            decision = _apply_v32_decision_guards(decision, stock_data_list, env_info)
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

    # V18.1: 合并溢出候选的自动REJECT到 decision 中
    # V18.1: 分批策略下无需溢出合并（所有候选均已被AI分析）

    if decision:
        try:
            _brain_cache_put(
                cache_signature,
                decision,
                readable_result,
                cache_now_ts,
                len(stock_data_list),
                len(_gate_direct_picks),
            )
        except Exception as cache_err:
            print(f"  ⚠️ [V32] Brain结果缓存写入失败: {cache_err}")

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
        'data_freshness': env_info.get('data_freshness', {}),
        'stale_flags': env_info.get('stale_flags', []),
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

    research_only = action_outputs_blocked()
    for i, pick in enumerate(decision.get('picks', []), 1):
        ts_code = pick.get('ts_code', '')
        name = pick.get('name', ts_code)
        raw_action = str(pick.get('action', 'UNKNOWN') or 'UNKNOWN').upper()
        action = 'RESEARCH_ONLY' if research_only and raw_action in ('BUY', 'WATCH') else raw_action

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
            'raw_action': raw_action,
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
            'data_freshness': env_info.get('data_freshness', {}),
            'stale_flags': env_info.get('stale_flags', []),

            # P2 覆盖标记
            'p2_override': pick.get('p2_override', ''),

            # V32 审计透传
            'v32_audit': {
                'ai_gate': pick.get('ai_gate', {}),
                'prefilter_score': pick.get('prefilter_score'),
                'prefilter_status': pick.get('prefilter_status', ''),
                'lupm_score': pick.get('lupm_score'),
                'lupm_data_quality': pick.get('lupm_data_quality'),
                'l2_risk_label': pick.get('l2_risk_label', ''),
                'l2_veto': bool(pick.get('l2_veto', False)),
                'recall_path_count': pick.get('recall_path_count'),
                'source': pick.get('source', ''),
                'trade_style': pick.get('trade_style', ''),
                'research_only_block': research_only and raw_action in ('BUY', 'WATCH'),
            },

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
        'data_freshness': env_info.get('data_freshness', {}),
        'stale_flags': env_info.get('stale_flags', []),
        'signals': signals,
        'operating_posture': 'research_mode_until_strategy_audits_pass' if research_only else 'operation_allowed',
        'must_not_operate_from_yoga_outputs': bool(research_only),
    }

    try:
        with open(signal_file, 'w', encoding='utf-8') as sf:
            json.dump(signal_data, sf, ensure_ascii=False, indent=2)
        print(f"📡 [P4.3] InvestmentSignal 已保存: {signal_file} ({len(signals)}条信号)")
    except Exception as e:
        print(f"⚠️ [P4.3] InvestmentSignal 保存失败: {e}")


def push_wechat(title, content):
    # V14.3: 统一使用 jaeger_core 的推送（从 config.json 读取最新 key）
    if action_outputs_blocked() and ("V3" in str(title) or "决策" in str(title) or "买" in str(title)):
        print(f"🧊 [POSTURE] Brain push suppressed in research-only mode: {title}")
        return
    from jaeger_core import push_wechat as _core_push
    _core_push(title, content, module="Brain")


# ==========================================
# 主流程
# ==========================================

# ============================================================
# 晚场决策：读取 stock_pipeline 的 Top10 + 策略候选
# ============================================================
def _verified_confluence_candidates(confluence):
    if confluence.get('selection_mode') != 'strict_multi_river_no_fallback':
        return [], f"selection_mode={confluence.get('selection_mode', '')}"
    candidates = confluence.get('candidates', [])
    if not isinstance(candidates, list):
        return [], 'candidates_not_list'

    verified = []
    rejected = 0
    for cc in candidates:
        if not isinstance(cc, dict):
            rejected += 1
            continue
        rivers = cc.get('rivers', [])
        if not isinstance(rivers, list):
            rivers = []
        river_count = int(cc.get('river_count', len(rivers)) or 0)
        weight_audit = cc.get('weight_audit', {})
        if not isinstance(weight_audit, dict):
            weight_audit = {}
        eligibility = cc.get('eligibility', {})
        if not isinstance(eligibility, dict):
            eligibility = {}
        has_fallback = bool(weight_audit.get('has_fallback', False))
        if river_count >= 2 and not has_fallback and eligibility.get('active', False):
            verified.append(cc)
        else:
            rejected += 1
    if not verified:
        return [], f"no_verified_candidates rejected={rejected}"
    return verified, ''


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
    # V20.3-FIX: 晚场决策是为次日开盘准备，应检查明天是否交易日
    # 修复: 周日晚上明天是周一(交易日)，brain-eve应正常运行
    if not force and not is_next_trade_day(pro):
        print(f"📅 明日非交易日，晚场决策跳过")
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

    # ═══ V22: 三河汇流 — 优先读取 confluence 候选 ═══
    today_str = datetime.now().strftime('%Y%m%d')
    confluence_file = os.path.join(TRACK_PATH, f'confluence_{today_str}.json')
    pipeline = None
    _v22_mode = False

    if os.path.exists(confluence_file):
        try:
            with open(confluence_file, 'r', encoding='utf-8') as _cf:
                _confluence = json.load(_cf)
            _conf_candidates, _conf_reject_reason = _verified_confluence_candidates(_confluence)
            if _conf_candidates:
                # 将 confluence 候选转为 pipeline top_picks 格式
                _v22_picks = []
                for cc in _conf_candidates:
                    _pick = {
                        'code': cc['ts_code'].split('.')[0],
                        'ts_code': cc['ts_code'],
                        'name': cc.get('name', cc['ts_code']),
                        'source': f"V22-confluence-verified({cc['river_count']}河)",
                        'inst_score': cc.get('final_score', 0),
                        'factor_score': cc.get('final_score', 0),
                        'factor_signal': ' + '.join(cc.get('rivers', [])),
                        'river_count': int(cc.get('river_count', 0) or 0),
                        'confluence_score': cc.get('final_score', 0),
                        'confluence_selection_mode': _confluence.get('selection_mode', ''),
                        'confluence_verified': True,
                    }
                    # 注入模式匹配详情
                    _pat = cc.get('details', {}).get('pattern', {})
                    if _pat:
                        _pick['theory_summary'] = '模式: ' + ', '.join(_pat.get('matched_patterns', []))
                        _pick['theory_detail'] = json.dumps(_pat.get('details', {}), ensure_ascii=False)
                    # 注入龙虎榜详情
                    _shd = cc.get('details', {}).get('shadow', {})
                    if _shd:
                        seats_info = ', '.join([f"{s.get('alias','')}({s.get('tier','')})" for s in _shd.get('seats', [])])
                        _pick['theory_summary'] = _pick.get('theory_summary', '') + f' | 龙虎榜: {seats_info}'
                    # 注入Pipeline管线详情
                    _pip = cc.get('details', {}).get('pipeline', {})
                    if _pip:
                        _pick['theory_summary'] = _pick.get('theory_summary', '') + f" | Pipeline({_pip.get('source_strategy','')}) inst={_pip.get('inst_score',0):.0f}"
                    _v22_picks.append(_pick)

                pipeline = {'top_picks': _v22_picks}
                _v22_mode = True
                print(f"🌊 [V22] 三河汇流模式: {len(_v22_picks)}只精选候选 (原18只→精选{len(_v22_picks)}只)")
                for _vp in _v22_picks:
                    print(f"   ⚡ {_vp['name']} ({_vp['ts_code']}) | {_vp.get('theory_summary','')}")
            else:
                print(f"⚠️ [V22] confluence 不满足强信号契约: {_conf_reject_reason}，回退Pipeline")
        except Exception as _cfe:
            print(f"⚠️ [V22] confluence 读取失败: {_cfe}")

    # ═══ V22 Fallback: confluence 不可用时回退到原 pipeline ═══
    if not pipeline:
        # 2. 读取 pipeline_report (三大策略汇聚结果)
        pipeline_file = os.path.join(TRACK_PATH, f'pipeline_report_{today_str}.json')

        # === V11.3: 文件时效性检查（超过2小时视为过期旧报告）===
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
        print("⚠️ Pipeline报告不可用，切换到晚场离线降级模式")
        local_candidates = _build_local_evening_candidates()
        if not local_candidates:
            print("❌ 本地离线候选池也为空，无法生成晚场决策")
            return
        decision_json = _rule_based_fallback_decision(_build_offline_stock_data_list(local_candidates), env_info)
        decision_json.setdefault('summary', {})['offline_mode'] = True
        decision_json['summary']['source'] = 'local-evening-fallback'
        decision_json['summary']['candidate_count'] = len(local_candidates)
        summary_lines = [
            "晚场离线降级已启用",
            f"候选数: {len(local_candidates)}",
            f"环境: {env_info.get('env_desc', '未知')}",
        ]
        for idx, pick in enumerate(decision_json.get('picks', [])[:5], 1):
            summary_lines.append(
                f"{idx}. {pick.get('name', '?')} {pick.get('action', 'WATCH')} "
                f"conf={pick.get('confidence', '?')}"
            )
        _persist_evening_decision(
            today_str,
            local_candidates,
            decision_json,
            "\n".join(summary_lines),
            reason='pipeline_missing_local_fallback',
        )
        try:
            save_investment_signals(decision_json, env_info)
        except Exception as _sig_e:
            print(f"⚠️ [P4.3] InvestmentSignal: {_sig_e}")
        try:
            push_wechat("🌙 Yoga晚场离线降级", "\n".join(summary_lines))
        except Exception:
            pass
        return

    top_picks = pipeline.get('top_picks', [])
    _mode_label = "🌊 三河汇流" if _v22_mode else "📊 Pipeline"
    print(f"{_mode_label}: {len(top_picks)} 只候选")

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
        if ts_code:
            ts_code = to_ts_code(ts_code)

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
            'inst_score': pick.get('inst_score', 0),
            'kpl_score': pick.get('kpl_score', 0),
            'prefilter_score': pick.get('prefilter_score', 0),
            'prefilter_status': pick.get('prefilter_status', ''),
            'lupm_score': pick.get('lupm_score'),
            'lupm_data_quality': pick.get('lupm_data_quality'),
            'lupm_veto': pick.get('lupm_veto', False),
            'concept_bonus': pick.get('concept_bonus', 0),
            'narrative_bonus': pick.get('narrative_bonus', 0),
            'narrative_layer': pick.get('narrative_layer', 0),
            'score_detail': pick.get('score_detail', {}),
            'inst_flags': pick.get('inst_flags', []),
            'industry': pick.get('industry', ''),
            'sector': pick.get('sector', ''),
            'entry_zone': pick.get('entry_zone', []),
            'stop_loss': pick.get('stop_loss', 0),
            'target': pick.get('target', 0),
            'theory_detail': pick.get('theory_detail', ''),
            'theory_summary': pick.get('theory_summary', ''),
            'ts_code': ts_code,  # [V17.0] 供KPL注入使用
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

        # ── [V17.4-P0] ContextBuilder + 反身性检测注入 ──
        try:
            from yoga_context_builder import get_context_card_text
            from yoga_adversarial import AdversarialDetector
            _ctx_card = get_context_card_text(ts_code, extras)
            if _ctx_card:
                extras['_context_card'] = _ctx_card
            _adv = AdversarialDetector().detect_from_text(ts_code, extras)
            if _adv.get('adversarial_text'):
                extras['_adversarial_alert'] = _adv['adversarial_text']
                print(f"  🔍 [Adversarial] {ts_code}: {_adv['triggered_patterns']}")
            # bear_score 调整量记录，供 Prompt 使用
            if _adv.get('bear_score_adj', 0) != 0:
                extras['_adversarial_bear_adj'] = _adv['bear_score_adj']
            # action_override 强制覆盖（最高优先级）
            if _adv.get('action_override'):
                extras['_adversarial_override'] = _adv['action_override']
        except Exception as _ctx_e:
            pass  # 永远不影响主流程
        # ── /V17.4-P0 ──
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

        # [V31 HP-3] 共识度校验机制
        if decision_json and isinstance(decision_json, dict) and decision_json.get("picks"):
            try:
                decision_json = _consensus_scoring(decision_json, stock_data_list)
                print("🧠 [HP-3] 共识度校验排序调整完成")
            except Exception as _cs_e:
                print(f"⚠️ [HP-3] 共识度校验异常: {_cs_e}")

        # [V17.4-Finalize] adversarial_override 硬覆盖（最高优先级，在所有后处理之后执行）
        if decision_json and isinstance(decision_json, dict) and decision_json.get("picks"):
            _override_count = 0
            for _pick in decision_json["picks"]:
                _ts = _pick.get("ts_code", "")
                _override = None
                _bear_adj = 0
                for _sname, _sdata, _sextras in stock_data_list:
                    if _ts in _sname or _ts.split(".")[0] in _sname:
                        _override = _sextras.get("_adversarial_override")
                        _bear_adj = int(_sextras.get("_adversarial_bear_adj", 0) or 0)
                        break
                if _override:
                    old_action = _pick.get("action", "WATCH")
                    _pick["action"] = _override
                    _pick["_adversarial_overridden"] = f"{old_action}→{_override}"
                    _pick["bear_score"] = min(10, int(_pick.get("bear_score", 5)) + abs(_bear_adj))
                    _override_count += 1
                    print(f"  ⛔ [V17.4-Finalize] {_pick.get('name','?')}: action {old_action}→{_override} (对抗强制覆盖)")
            if _override_count > 0:
                print(f"  ⛔ [V17.4-Finalize] 共覆盖 {_override_count} 只")

        if result:
            # V18.1-FIX: 标题显示AI实际分析数量，而非Pipeline候选数
            _actual_count = len(decision_json.get('picks', [])) if decision_json else len(top_picks)
            push_wechat(
                f"🌙 Yoga晚场决策 | {_actual_count}只",
                result,
            )
            # 保存结果
            # [V13.5-FIX] decision_json 为空时记录警告
            if not decision_json or not isinstance(decision_json, dict):
                print("⚠️ [晚场] AI 返回未能解析为有效 JSON 决策（可能是模型降级导致）")
                print(f"   原始返回前200字: {str(result)[:200]}")

            _persist_evening_decision(
                today_str,
                top_picks,
                decision_json,
                result,
                reason='ai_result_available',
            )
            # P4.3: 生成 InvestmentSignal
            try:
                save_investment_signals(decision_json, env_info)
            except Exception as _sig_e:
                print(f"⚠️ [P4.3] InvestmentSignal: {_sig_e}")
            # [V19.0 Hermes] 晚场决策日志
            try:
                from yoga_hermes_journal import record_decision
                record_decision(decision_json, env_info, session='evening')
            except Exception as _hj_e:
                print(f"⚠️ [Hermes] 晚场决策日志: {_hj_e}")
            print("✅ 晚场决策完成")
        else:
            print("⚠️ AI返回为空，转为晚场离线规则降级")
            decision_json = _rule_based_fallback_decision(stock_data_list, env_info)
            decision_json.setdefault('summary', {})['offline_mode'] = True
            decision_json['summary']['source'] = 'ai-empty-rule-fallback'
            summary_lines = [
                "晚场AI离线降级",
                f"候选数: {len(top_picks)}",
                f"环境: {env_info.get('env_desc', '未知')}",
            ]
            for idx, pick in enumerate(decision_json.get('picks', [])[:5], 1):
                summary_lines.append(
                    f"{idx}. {pick.get('name', '?')} {pick.get('action', 'WATCH')} "
                    f"conf={pick.get('confidence', '?')}"
                )
            _persist_evening_decision(
                today_str,
                top_picks,
                decision_json,
                "\n".join(summary_lines),
                reason='ai_result_empty_rule_fallback',
            )
            try:
                save_investment_signals(decision_json, env_info)
            except Exception as _sig_e:
                print(f"⚠️ [P4.3] InvestmentSignal: {_sig_e}")
            try:
                push_wechat("🌙 Yoga晚场离线降级", "\n".join(summary_lines))
            except Exception:
                pass
            print("✅ 晚场离线降级完成")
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
            # push_wechat("⚠️ Yoga | 今日无标的", "空仓观望")
            return
        latest = max(files, key=os.path.getctime)
        print(f"⚠️ yoga_state 为空，回退到 scanner 战报: {os.path.basename(latest)}")
        try:
            df = pd.read_csv(latest)
            if df.empty:
                # push_wechat("⚠️ Yoga | 今日无标的", "空仓观望")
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
            'inst_score': row.get('inst_score', row.get('composite_score', 0)),
            'kpl_score': row.get('kpl_score', 0),
            'prefilter_score': row.get('prefilter_score', 0),
            'lupm_score': row.get('lupm_score'),
            'lupm_data_quality': row.get('lupm_data_quality'),
            'lupm_veto': row.get('lupm_veto', False),
            'score_detail': row.get('score_detail', {}),
            'industry': row.get('industry', ''),
            'sector': row.get('sector', ''),
        }
        # [V17.4-KPL-Fix] 早场路径舆情注入（晚场已有，早场缺失）
        try:
            from jaeger_news_sentiment import fetch_and_analyze as _fa
            _s_data = _fa([{'code': ts_code.split('.')[0], 'name': name}])
            _s_item = _s_data.get(ts_code, {})
            if _s_item and _s_item.get('news_count', 0) > 0:
                _label_cn = {'positive':'偏正面','negative':'偏负面','neutral':'中性'}.get(_s_item.get('label',''),'未知')
                extras['news_sentiment_text'] = (
                    f"📰 舆情({_s_item['news_count']}条相关): "
                    f"情感{_label_cn}({_s_item.get('score',0):.2f}) | "
                    f"{_s_item.get('summary','')}"
                )
        except Exception:
            pass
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
        # ── [V17.4-P0] ContextBuilder + 反身性检测注入 ──
        try:
            from yoga_context_builder import get_context_card_text
            from yoga_adversarial import AdversarialDetector
            _ctx_card = get_context_card_text(ts_code, extras)
            if _ctx_card:
                extras['_context_card'] = _ctx_card
            _adv = AdversarialDetector().detect_from_text(ts_code, extras)
            if _adv.get('adversarial_text'):
                extras['_adversarial_alert'] = _adv['adversarial_text']
                print(f"  🔍 [Adversarial] {ts_code}: {_adv['triggered_patterns']}")
            # bear_score 调整量记录，供 Prompt 使用
            if _adv.get('bear_score_adj', 0) != 0:
                extras['_adversarial_bear_adj'] = _adv['bear_score_adj']
            # action_override 强制覆盖（最高优先级）
            if _adv.get('action_override'):
                extras['_adversarial_override'] = _adv['action_override']
        except Exception as _ctx_e:
            pass  # 永远不影响主流程
        # ── /V17.4-P0 ──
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
    # [V19.0 Hermes] 决策日志记录
    try:
        from yoga_hermes_journal import record_decision
        record_decision(decision, env_info, stock_data_list=None, session='morning')
    except Exception as _hj_e:
        print(f"⚠️ [Hermes] 决策日志: {_hj_e}")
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
        
        # PUSH TELEGRAM FEEDBACK
        try:
            from yoga_telegram_client import push_signal_to_telegram
            for p in (decision or {}).get('picks', []):
                if p.get('action') in ('BUY', 'WATCH'):
                    push_signal_to_telegram(p)
        except Exception as e:
            pass
    elif decision:
        # JSON成功但可读文本失败，直接推JSON摘要
        summary_lines = [f"大盘: {decision.get('market_comment', '?')}"]
        for p in decision.get('picks', []):
            summary_lines.append(f"{p.get('action','?')} {p.get('name','?')}: {p.get('reason','?')}")
        summary_lines.append(f"总仓位: {decision.get('total_position', 0)}%")
        push_wechat("🧠 V3 决策", "\n".join(summary_lines))
        
        # PUSH TELEGRAM FEEDBACK
        try:
            from yoga_telegram_client import push_signal_to_telegram
            for p in (decision or {}).get('picks', []):
                if p.get('action') in ('BUY', 'WATCH'):
                    push_signal_to_telegram(p)
        except Exception as e:
            pass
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
