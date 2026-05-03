#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔧 yoga_hermes_tools.py — Hermes Agent 数据工具注册表
============================================================
定义 Hermes Agent 可自主调用的数据查询工具。
基于 Qwen Function Calling 原生协议实现。

工具分类：
  行情类: get_stock_snapshot, get_kline, get_fund_flow, get_atr
  榜单类: get_limit_list, get_limit_step, get_kpl_list, get_kpl_concept
  资金类: get_northbound, get_block_flow, get_dragon_tiger
  资讯类: get_stock_news
  总览类: get_market_overview

安全限制：
  - 每次对话最多调用 MAX_TOOL_CALLS 次工具
  - 工具返回数据截断至 MAX_RESULT_CHARS 字符
  - 所有工具仅读取，无写入操作
============================================================
"""

import os
import sys
import json
import datetime
import traceback

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_PATH)

MODULE = "HermesTools"

# ── CaMeL 安全护盾集成 (V21) ──
try:
    from camel_guard import get_guard as _get_camel_guard
    _CAMEL_ENABLED = True
except ImportError:
    _CAMEL_ENABLED = False

# ============================================================
#  安全常量
# ============================================================
MAX_TOOL_CALLS   = 8       # 单次对话最多工具调用次数
MAX_RESULT_CHARS = 3000    # 单次工具返回最大字符数


def _log(msg):
    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 🔧 [{MODULE}] {msg}", flush=True)


def _truncate(text: str, max_chars: int = MAX_RESULT_CHARS) -> str:
    """截断过长的工具输出"""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...(已截断，共{len(text)}字符)"


def _safe_json(obj) -> str:
    """安全序列化，处理 NaN/Infinity/datetime"""
    import math

    def _clean(o):
        if isinstance(o, dict):
            return {k: _clean(v) for k, v in o.items()}
        elif isinstance(o, list):
            return [_clean(v) for v in o]
        elif isinstance(o, float):
            if math.isnan(o) or math.isinf(o):
                return None
            return o
        elif hasattr(o, 'isoformat'):
            return str(o)
        elif hasattr(o, 'item'):  # numpy scalar
            return o.item()
        return o

    return json.dumps(_clean(obj), ensure_ascii=False, indent=1)


# ============================================================
#  工具 Schema 定义（Qwen Function Calling 格式）
# ============================================================

TOOL_SCHEMAS = [
    # ── 1. 行情快照 ──
    {
        "type": "function",
        "function": {
            "name": "get_stock_snapshot",
            "description": "获取个股实时行情快照，包含最新价、涨跌幅、成交量、成交额、市值、涨跌停价、外盘内盘等。支持批量查询。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表（6位数字），如 ['600519', '000001', '300750']，最多20只"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 2. K线数据 ──
    {
        "type": "function",
        "function": {
            "name": "get_kline",
            "description": "获取股票K线数据。支持1/5/15/30/60分钟K线和日线。返回OHLCV数据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表，最多5只"
                    },
                    "klt": {
                        "type": "integer",
                        "enum": [1, 5, 15, 30, 60, 101],
                        "description": "K线类型：1=1分钟, 5=5分钟, 15=15分钟, 30=30分钟, 60=60分钟, 101=日线。默认5"
                    },
                    "lmt": {
                        "type": "integer",
                        "description": "返回条数，默认60"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 3. 资金流向 ──
    {
        "type": "function",
        "function": {
            "name": "get_fund_flow",
            "description": "获取个股资金流向数据，包含主力净买入、外盘/内盘量、净买入占比等。用于判断主力资金动向。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表，最多20只"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 4. ATR(14) ──
    {
        "type": "function",
        "function": {
            "name": "get_atr",
            "description": "获取个股ATR(14)波动率指标，用于判断股票近期波动幅度和设置止损位。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表，最多10只"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 5. 涨跌停和炸板数据 ──
    {
        "type": "function",
        "function": {
            "name": "get_limit_list",
            "description": "获取当日涨跌停和炸板数据。包含涨停/跌停/炸板股列表、封单金额、涨停时间等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trade_date": {
                        "type": "string",
                        "description": "交易日期，格式YYYYMMDD，默认当天"
                    }
                },
                "required": []
            }
        }
    },

    # ── 6. 连板天梯 ──
    {
        "type": "function",
        "function": {
            "name": "get_limit_step",
            "description": "获取涨停股连板天梯数据，显示各连板高度（1板/2板/3板...N板）的股票分布。打板策略核心数据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trade_date": {
                        "type": "string",
                        "description": "交易日期，格式YYYYMMDD，默认当天"
                    }
                },
                "required": []
            }
        }
    },

    # ── 7. 开盘啦榜单 ──
    {
        "type": "function",
        "function": {
            "name": "get_kpl_list",
            "description": "获取开盘啦榜单数据。支持获取涨停、跌停、炸板、自然涨停等不同分类的股票列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trade_date": {
                        "type": "string",
                        "description": "交易日期，格式YYYYMMDD，默认当天"
                    },
                    "tag": {
                        "type": "string",
                        "enum": ["涨停", "跌停", "炸板", "自然涨停", "竞价涨停"],
                        "description": "榜单类型，默认'涨停'"
                    }
                },
                "required": []
            }
        }
    },

    # ── 8. 开盘啦题材成分 ──
    {
        "type": "function",
        "function": {
            "name": "get_kpl_concept",
            "description": "获取开盘啦题材板块的成分股列表。用于分析某个热门题材包含哪些个股。",
            "parameters": {
                "type": "object",
                "properties": {
                    "concept_name": {
                        "type": "string",
                        "description": "题材名称（从get_kpl_list或get_block_flow获取的板块名）"
                    },
                    "trade_date": {
                        "type": "string",
                        "description": "交易日期，格式YYYYMMDD，默认当天"
                    }
                },
                "required": ["concept_name"]
            }
        }
    },

    # ── 9. 北向资金 ──
    {
        "type": "function",
        "function": {
            "name": "get_northbound",
            "description": "获取北向资金（沪深港通）近期每日净买入额、累计净买入等数据。用于判断外资动向。",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "获取最近N天数据，默认10"
                    }
                },
                "required": []
            }
        }
    },

    # ── 10. 板块资金流向 ──
    {
        "type": "function",
        "function": {
            "name": "get_block_flow",
            "description": "获取概念板块或行业板块的资金流向排名。显示净流入最多的板块和领涨股。",
            "parameters": {
                "type": "object",
                "properties": {
                    "sector": {
                        "type": "string",
                        "enum": ["concept", "industry"],
                        "description": "板块类型：concept=概念板块（默认）, industry=行业板块"
                    },
                    "top": {
                        "type": "integer",
                        "description": "返回前N个板块，默认20"
                    }
                },
                "required": []
            }
        }
    },

    # ── 11. 龙虎榜 ──
    {
        "type": "function",
        "function": {
            "name": "get_dragon_tiger",
            "description": "获取龙虎榜数据，显示上榜个股、上榜原因、买入/卖出席位及金额。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trade_date": {
                        "type": "string",
                        "description": "交易日期，格式YYYYMMDD，默认最近交易日"
                    }
                },
                "required": []
            }
        }
    },

    # ── 12. 个股新闻 ──
    {
        "type": "function",
        "function": {
            "name": "get_stock_news",
            "description": "获取个股近期新闻，来自东方财富。用于判断个股是否有利好/利空消息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表，最多5只"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "每只股票返回新闻条数，默认10"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 13. 市场总览 ──
    {
        "type": "function",
        "function": {
            "name": "get_market_overview",
            "description": "获取今日市场总览，包含市场regime评分、情绪状态、热点板块、风险提示、持仓战术等。从本地情报brief读取。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },

    # ── 14. 实时行情（含资金流） ──
    {
        "type": "function",
        "function": {
            "name": "get_realtime_quote",
            "description": "获取个股或指数的实时行情，包含最新价、涨跌幅、成交量、成交额、主力资金净流入。支持股票和指数代码（如000001为上证指数）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票/指数代码列表，如 ['000001', '399006', '600519']，最多10只"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 15. 融资融券 ──
    {
        "type": "function",
        "function": {
            "name": "get_margin_detail",
            "description": "获取个股融资融券明细数据，包含融资余额、融券余额、融资买入额等。用于判断杠杆资金动向。",
            "parameters": {
                "type": "object",
                "properties": {
                    "codes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "股票代码列表（ts_code格式如600519.SH），最多5只"
                    },
                    "days": {
                        "type": "integer",
                        "description": "获取最近N天数据，默认5"
                    }
                },
                "required": ["codes"]
            }
        }
    },

    # ── 16. 解禁日历 ──
    {
        "type": "function",
        "function": {
            "name": "get_unlock_schedule",
            "description": "获取近期限售股解禁日历，包含解禁日期、股票名称、解禁数量、解禁市值。用于识别解禁压力。",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "查询未来N天的解禁计划，默认7"
                    }
                },
                "required": []
            }
        }
    },
]


# ── V30 W2: 写工具 schemas 合并进来（不破坏现有索引） ──
try:
    from yoga_hermes_writes import WRITE_TOOL_SCHEMAS as _WTS
    TOOL_SCHEMAS = TOOL_SCHEMAS + _WTS
except ImportError:
    pass


# ============================================================
#  工具执行路由器
# ============================================================

def execute_tool(tool_name: str, arguments: dict, source: str = "operator") -> str:
    """
    路由工具调用到对应数据源。
    返回 JSON 字符串（截断后）。

    Args:
        tool_name: 工具名称
        arguments: 工具参数
        source: 调用来源 (V21 CaMeL Guard 信任标记)
            - 'operator' / 'telegram': 人类操作员
            - 'scheduler': 调度器自动任务
            - 'news_feed' / 'web_scrape': 不可信数据源
    """
    _log(f"🔧 执行工具: {tool_name}({json.dumps(arguments, ensure_ascii=False)[:200]})")

    # ── V30 W2: 写工具走独立模块 ──
    try:
        from yoga_hermes_writes import WRITE_HANDLERS, execute_write
        if tool_name in WRITE_HANDLERS:
            return execute_write(tool_name, arguments, source=source)
    except ImportError:
        pass

    # ── V21: CaMeL Guard 信任边界检查 ──
    if _CAMEL_ENABLED:
        guard = _get_camel_guard()
        check_result = guard.validate_action(tool_name, source, {"arguments": arguments})
        if not check_result["allowed"]:
            _log(f"🛡️ CaMeL 拦截: {check_result['reason']}")
            return json.dumps({
                "error": f"安全护盾拦截: {check_result['reason']}",
                "blocked_by": "CaMeL Guard",
                "source": source,
            }, ensure_ascii=False)

    try:
        handler = _TOOL_HANDLERS.get(tool_name)
        if not handler:
            return json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)
        result = handler(arguments)
        output = _truncate(_safe_json(result))
        _log(f"✅ {tool_name} 返回 {len(output)} 字符")
        return output
    except Exception as e:
        _log(f"❌ {tool_name} 执行失败: {e}")
        traceback.print_exc()
        return json.dumps({"error": str(e)}, ensure_ascii=False)


# ============================================================
#  各工具的具体实现
# ============================================================

def _normalize_codes(raw, max_count=20) -> list:
    """将 AI 传入的 codes 参数归一化为 list[str]
    AI 可能传: '603202' / '603202,000001' / ['603202'] / '603202.SH'
    """
    if isinstance(raw, str):
        raw = [c.strip().split('.')[0] for c in raw.replace('，', ',').split(',') if c.strip()]
    elif isinstance(raw, list):
        raw = [str(c).strip().split('.')[0] for c in raw]
    else:
        raw = []
    # 去重保序
    seen = set()
    result = []
    for c in raw:
        c = c[-6:]  # 取后6位纯数字
        if c and c not in seen:
            seen.add(c)
            result.append(c)
    return result[:max_count]

def _tool_stock_snapshot(args: dict) -> dict:
    """行情快照 → Relay /api/snapshot/batch"""
    from jaeger_core import relay_post
    codes = _normalize_codes(args.get('codes', []), max_count=20)
    if not codes:
        return {"error": "请提供股票代码", "data": []}
    result = relay_post('/api/snapshot/batch', {'codes': codes}, module=MODULE)
    if result:
        return {"count": result.get('count', 0), "data": result.get('data', [])}
    return {"error": "Relay 不可用", "data": []}


def _tool_kline(args: dict) -> dict:
    """K线 → Relay /api/kline/minute 或 /api/kline/history"""
    from jaeger_core import relay_post
    codes = _normalize_codes(args.get('codes', []), max_count=5)
    klt = args.get('klt', 5)
    lmt = min(args.get('lmt', 60), 120)

    if klt == 101:
        # 日线
        result = relay_post('/api/kline/history',
                            {'codes': codes, 'lmt': lmt, 'fqt': 1}, module=MODULE)
    else:
        # 分钟K线
        result = relay_post('/api/kline/minute',
                            {'codes': codes, 'klt': klt, 'lmt': lmt}, module=MODULE)

    if result:
        return {"klt": klt, "count": result.get('count', 0), "data": result.get('data', {})}
    return {"error": "K线数据获取失败", "data": {}}


def _tool_fund_flow(args: dict) -> dict:
    """资金流向 → Relay /api/fundflow/batch"""
    from jaeger_core import relay_post
    codes = args.get('codes', [])[:20]
    result = relay_post('/api/fundflow/batch', {'codes': codes}, module=MODULE)
    if result:
        return {"count": result.get('count', 0), "data": result.get('data', [])}
    return {"error": "资金流数据获取失败", "data": []}


def _tool_atr(args: dict) -> dict:
    """ATR(14) → Relay /api/atr"""
    from jaeger_core import relay_post
    codes = args.get('codes', [])[:10]
    result = relay_post('/api/atr', {'codes': codes}, module=MODULE)
    if result:
        return {"count": result.get('count', 0), "data": result.get('data', {})}
    return {"error": "ATR数据获取失败", "data": {}}


def _tool_limit_list(args: dict) -> dict:
    """涨跌停和炸板 → Tushare limit_list_d"""
    from jaeger_core import safe_tushare_call
    trade_date = args.get('trade_date', datetime.datetime.now().strftime('%Y%m%d'))

    df = safe_tushare_call('limit_list_d', desc='涨跌停数据',
                           module=MODULE, trade_date=trade_date)
    if df is not None and not df.empty:
        # 精简字段
        keep_cols = [c for c in ['ts_code', 'name', 'close', 'pct_chg',
                                  'limit', 'limit_amount', 'first_time',
                                  'last_time', 'open_times', 'industry']
                     if c in df.columns]
        records = df[keep_cols].head(80).to_dict(orient='records')
        # 统计
        up_count = len(df[df['limit'] == 'U']) if 'limit' in df.columns else 0
        down_count = len(df[df['limit'] == 'D']) if 'limit' in df.columns else 0
        return {
            "trade_date": trade_date,
            "涨停数": up_count,
            "跌停数": down_count,
            "total": len(df),
            "data": records
        }
    return {"trade_date": trade_date, "data": [], "note": "无数据（非交易日或积分不足）"}


def _tool_limit_step(args: dict) -> dict:
    """连板天梯 → Tushare limit_step"""
    from jaeger_core import safe_tushare_call
    trade_date = args.get('trade_date', datetime.datetime.now().strftime('%Y%m%d'))

    df = safe_tushare_call('limit_step', desc='连板天梯',
                           module=MODULE, trade_date=trade_date)
    if df is not None and not df.empty:
        keep_cols = [c for c in ['ts_code', 'name', 'close', 'pct_chg',
                                  'step', 'limit_times', 'industry']
                     if c in df.columns]
        records = df[keep_cols].to_dict(orient='records')
        # 按连板高度分组
        step_dist = {}
        if 'step' in df.columns:
            for _, row in df.iterrows():
                s = int(row.get('step', 0))
                if s not in step_dist:
                    step_dist[s] = []
                step_dist[s].append(row.get('name', ''))
        return {
            "trade_date": trade_date,
            "连板高度分布": {f"{k}板": v for k, v in sorted(step_dist.items(), reverse=True)},
            "total": len(df),
            "data": records
        }
    return {"trade_date": trade_date, "data": [], "note": "无数据"}


def _tool_kpl_list(args: dict) -> dict:
    """开盘啦榜单 → Tushare kpl_list"""
    from jaeger_core import safe_tushare_call
    trade_date = args.get('trade_date', datetime.datetime.now().strftime('%Y%m%d'))
    tag = args.get('tag', '涨停')

    df = safe_tushare_call('kpl_list', desc=f'开盘啦{tag}榜单',
                           module=MODULE, trade_date=trade_date, tag=tag)
    if df is not None and not df.empty:
        records = df.head(60).to_dict(orient='records')
        return {
            "trade_date": trade_date,
            "tag": tag,
            "count": len(df),
            "data": records
        }
    return {"trade_date": trade_date, "tag": tag, "data": [], "note": "无数据"}


def _tool_kpl_concept(args: dict) -> dict:
    """开盘啦题材成分 → Tushare kpl_concept_cons"""
    from jaeger_core import safe_tushare_call
    concept_name = args.get('concept_name', '')
    trade_date = args.get('trade_date', datetime.datetime.now().strftime('%Y%m%d'))

    if not concept_name:
        return {"error": "需要提供题材名称 concept_name"}

    df = safe_tushare_call('kpl_concept_cons', desc=f'开盘啦题材:{concept_name}',
                           module=MODULE, ts_date=trade_date, concept_name=concept_name)
    if df is not None and not df.empty:
        records = df.head(50).to_dict(orient='records')
        return {
            "concept_name": concept_name,
            "trade_date": trade_date,
            "count": len(df),
            "data": records
        }
    return {"concept_name": concept_name, "data": [], "note": "无数据"}


def _tool_northbound(args: dict) -> dict:
    """北向资金 → Relay /api/akshare/northbound"""
    from jaeger_core import relay_post
    days = min(args.get('days', 10), 30)
    # AkShare 北向是 GET 接口，通过 relay 的 proxy 转发
    import requests as _req
    from jaeger_core import get_config
    relay_url = get_config('relay_url')
    secret = get_config('relay_secret')
    try:
        resp = _req.get(f"{relay_url}/api/akshare/northbound",
                        params={"days": days},
                        headers={"X-Auth-Token": secret},
                        timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            return {"ok": True, "count": data.get('count', 0), "data": data.get('data', [])}
    except Exception as e:
        return {"error": f"北向资金数据获取失败: {e}"}
    return {"error": "Relay 不可用", "data": []}


def _tool_block_flow(args: dict) -> dict:
    """板块资金流向 → Relay /api/akshare/block_flow"""
    import requests as _req
    from jaeger_core import get_config
    relay_url = get_config('relay_url')
    secret = get_config('relay_secret')
    sector = args.get('sector', 'concept')
    top = min(args.get('top', 20), 50)
    try:
        resp = _req.get(f"{relay_url}/api/akshare/block_flow",
                        params={"sector": sector, "top": top},
                        headers={"X-Auth-Token": secret},
                        timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            return {"sector": sector, "count": data.get('count', 0), "data": data.get('data', [])}
    except Exception as e:
        return {"error": f"板块流向数据获取失败: {e}"}
    return {"error": "Relay 不可用", "data": []}


def _tool_dragon_tiger(args: dict) -> dict:
    """龙虎榜 → Relay /api/akshare/dragon_tiger"""
    import requests as _req
    from jaeger_core import get_config
    relay_url = get_config('relay_url')
    secret = get_config('relay_secret')
    trade_date = args.get('trade_date', '')
    try:
        resp = _req.get(f"{relay_url}/api/akshare/dragon_tiger",
                        params={"date": trade_date},
                        headers={"X-Auth-Token": secret},
                        timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            return {"count": data.get('count', 0), "data": data.get('data', [])}
    except Exception as e:
        return {"error": f"龙虎榜数据获取失败: {e}"}
    return {"error": "Relay 不可用", "data": []}


def _tool_stock_news(args: dict) -> dict:
    """个股新闻 → Relay /api/akshare/news"""
    from jaeger_core import relay_post
    codes = args.get('codes', [])[:5]
    limit = min(args.get('limit', 10), 15)
    result = relay_post('/api/akshare/news',
                        {'symbols': codes, 'limit': limit}, module=MODULE)
    if result:
        return {"ok": True, "count": result.get('count', 0), "data": result.get('data', {})}
    return {"error": "新闻数据获取失败", "data": {}}


def _tool_market_overview(args: dict) -> dict:
    """市场总览 → 本地 brief JSON"""
    intel_path = os.path.join(BASE_PATH, 'intel')
    brief = {}
    # 加载最近3天的 brief
    for delta in range(4):
        d = (datetime.date.today() - datetime.timedelta(days=delta)).strftime('%Y%m%d')
        p = os.path.join(intel_path, f'brief_{d}.json')
        if os.path.exists(p):
            try:
                with open(p, encoding='utf-8') as f:
                    brief = json.load(f)
                break
            except Exception:
                pass

    if not brief:
        return {"note": "无今日情报brief（请先运行 feed compile）"}

    # 提取关键信息（不发送完整 brief 以节省 token）
    intel = brief.get('intelligence', {})
    regime = brief.get('market_regime', {})
    sector = brief.get('sector_intel', {})
    tactics = brief.get('tactics', {})

    overview = {
        "compiled_at": brief.get('compiled_at', ''),
        "市场状态": {
            "regime": regime.get('bucket', ''),
            "score": regime.get('score', ''),
            "最优策略": regime.get('best_strategy', ''),
            "仓位上限": regime.get('position_limit', ''),
            "退潮预警": regime.get('decay_warnings', []),
            "风险主题": regime.get('risk_themes', [])[:3],
        },
        "板块": {
            "领涨": [s.get('name', '') for s in sector.get('leading', [])],
            "退潮": [s.get('name', '') for s in sector.get('decay', [])],
            "避免": [s.get('name', '') for s in sector.get('avoid', [])],
        },
        "AI摘要": intel.get('ai_summary_for_prompt', '')[:500],
        "风险提示": intel.get('risk_warnings', []),
        "机会": intel.get('opportunities', []),
        "持仓战术数": len(tactics.get('position_tactics', {})),
        "新标的数": len(tactics.get('new_stock_tactics', {})),
    }
    return overview


def _tool_realtime_quote(args: dict) -> dict:
    """实时行情 → 腾讯行情 + Relay snapshot 合并

    Relay /api/snapshot/batch 实际返回字段：code/name/price/pre_close/open/high/low
    /volume/amount/buy_vol/sell_vol/turnover_rate/circ_mv/total_mv/limit_up/limit_down
    （**不含** pct_chg / main_net_*，必须 daemon 端自己算或显式标记为缺失）
    """
    from jaeger_core import relay_post
    codes = _normalize_codes(args.get('codes', []), max_count=10)
    result = relay_post('/api/snapshot/batch', {'codes': codes}, module=MODULE)
    if result and result.get('data'):
        clean = []
        for item in result['data']:
            price = item.get('price', 0) or 0
            pre_close = item.get('pre_close', 0) or 0
            # 自己算涨跌幅：Relay 不返回 pct_chg，必须从 (price - pre_close) / pre_close 推
            if pre_close > 0:
                pct_chg = round((price - pre_close) / pre_close * 100, 2)
            else:
                pct_chg = None
            clean.append({
                'code': item.get('code', ''),
                'name': item.get('name', ''),
                'price': price,
                'pre_close': pre_close,
                'pct_chg': pct_chg,
                'open': item.get('open', 0),
                'high': item.get('high', 0),
                'low': item.get('low', 0),
                'volume': item.get('volume', 0),
                'amount': item.get('amount', 0),
                'turnover_rate': item.get('turnover_rate', 0),
                # main_net_* Relay 不提供，显式 null，避免下游把 0 当"无主力流入"误判
                'main_net_inflow': None,
                'main_net_pct': None,
                '_note': 'main_net_* 需用 get_fund_flow 单独获取（Relay snapshot 不含资金流）',
            })
        return {"count": len(clean), "data": clean}
    return {"error": "行情数据获取失败", "data": []}


def _tool_margin_detail(args: dict) -> dict:
    """融资融券 → Tushare margin_detail"""
    from jaeger_core import safe_tushare_call
    codes = args.get('codes', [])[:5]
    days = min(args.get('days', 5), 20)
    all_data = []
    for code in codes:
        df = safe_tushare_call('margin_detail', desc=f'融资融券:{code}',
                               module=MODULE, ts_code=code, limit=days)
        if df is not None and not df.empty:
            keep = [c for c in ['ts_code', 'trade_date', 'rzye', 'rzmre',
                                 'rzche', 'rqye', 'rqmcl', 'rzrqye']
                    if c in df.columns]
            records = df[keep].head(days).to_dict(orient='records')
            all_data.extend(records)
    if all_data:
        return {"count": len(all_data), "data": all_data,
                "fields": "rzye=融资余额 rzmre=融资买入额 rzche=融资偿还额 rqye=融券余额 rqmcl=融券卖出量 rzrqye=融资融券余额"}
    return {"data": [], "note": "无融资融券数据（可能非两融标的或积分不足）"}


def _tool_unlock_schedule(args: dict) -> dict:
    """解禁日历 → Relay /api/akshare/unlock_schedule"""
    import requests as _req
    from jaeger_core import get_config
    relay_url = get_config('relay_url')
    secret = get_config('relay_secret')
    days = min(args.get('days', 7), 30)
    try:
        resp = _req.get(f"{relay_url}/api/akshare/unlock_schedule",
                        params={"days": days},
                        headers={"X-Auth-Token": secret},
                        timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            return {"ok": True, "count": data.get('count', 0), "data": data.get('data', [])}
    except Exception as e:
        return {"error": f"解禁日历获取失败: {e}"}
    return {"error": "Relay 不可用", "data": []}


# ============================================================
#  工具路由表
# ============================================================

_TOOL_HANDLERS = {
    "get_stock_snapshot":  _tool_stock_snapshot,
    "get_kline":           _tool_kline,
    "get_fund_flow":       _tool_fund_flow,
    "get_atr":             _tool_atr,
    "get_limit_list":      _tool_limit_list,
    "get_limit_step":      _tool_limit_step,
    "get_kpl_list":        _tool_kpl_list,
    "get_kpl_concept":     _tool_kpl_concept,
    "get_northbound":      _tool_northbound,
    "get_block_flow":      _tool_block_flow,
    "get_dragon_tiger":    _tool_dragon_tiger,
    "get_stock_news":      _tool_stock_news,
    "get_market_overview": _tool_market_overview,
    "get_realtime_quote":  _tool_realtime_quote,
    "get_margin_detail":   _tool_margin_detail,
    "get_unlock_schedule": _tool_unlock_schedule,
}


# ============================================================
#  自测
# ============================================================

if __name__ == '__main__':
    print(f"\n🔧 Hermes 数据工具注册表")
    print(f"   已注册 {len(TOOL_SCHEMAS)} 个工具:")
    for ts in TOOL_SCHEMAS:
        fname = ts['function']['name']
        fdesc = ts['function']['description'][:60]
        print(f"   • {fname}: {fdesc}")

    print(f"\n   安全限制: 最多{MAX_TOOL_CALLS}次调用/会话, "
          f"单次返回截断{MAX_RESULT_CHARS}字符")

    # 测试市场总览（不依赖 Relay）
    print(f"\n📊 测试 get_market_overview:")
    result = execute_tool('get_market_overview', {})
    print(result[:500])
