#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
✏️ yoga_hermes_writes.py — V30 W2 持仓写工具
============================================================
提供 6 个写工具供 Hermes 通过自然语言调用：
  set_position     — 创建/覆盖一只股票的持仓快照
  record_buy       — 记录买入（合并均价）
  record_sell      — 记录卖出（部分/全部）
  move_to_watchlist— 加入观察清单
  clear_position   — 清仓
  update_stop      — 修改止损

特性：
  • 全部写入 track/positions.json（与现有 yoga_query.py add/delete 完全兼容）
  • 写操作落 audit log（track/write_audit.jsonl）
  • 所有调用走 CaMeL Guard：OPERATOR/Telegram 直放行；其它来源拦截
  • 自动补全股票名（走 Relay snapshot）；ts_code 自动加 .SH/.SZ 后缀
  • 出参带 audit_id / timestamp / source / before_snapshot / after_snapshot
============================================================
"""
import os
import sys
import json
import uuid
import datetime
from typing import Optional

BASE_PATH = os.environ.get(
    "YOGA_BASE_PATH",
    os.path.dirname(os.path.abspath(__file__)),
)
TRACK_PATH = os.path.join(BASE_PATH, "track")
POSITIONS_FILE = os.path.join(TRACK_PATH, "positions.json")
AUDIT_FILE = os.path.join(TRACK_PATH, "write_audit.jsonl")


# ── 工具 ─────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _now_short() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def _audit_id(prefix: str = "wr") -> str:
    return f"{prefix}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _normalize_ts_code(code: str) -> str:
    """000001 → 000001.SZ；000001.SZ → 000001.SZ
    规则：6/3 开头 → SZ；其它（5/6/9）→ SH。
    """
    if not code:
        return code
    code = str(code).strip().upper().replace("，", ",").split(",")[0]
    if "." in code:
        return code
    digits = "".join(c for c in code if c.isdigit())[-6:]
    if len(digits) != 6:
        return code  # 留给上游报错
    first = digits[0]
    if first in ("0", "3"):
        return f"{digits}.SZ"
    if first in ("4", "8"):
        return f"{digits}.BJ"
    return f"{digits}.SH"


def _resolve_name(ts_code: str) -> str:
    """查询股票名（带 1.5s 超时，失败返回 ts_code 本身）"""
    try:
        from jaeger_core import relay_post

        code = ts_code.split(".")[0]
        r = relay_post("/api/snapshot/batch", {"codes": [code]}, module="HermesWrites")
        if r and r.get("data"):
            return r["data"][0].get("name", ts_code) or ts_code
    except Exception:
        pass
    return ts_code


def _load_positions() -> dict:
    if not os.path.exists(POSITIONS_FILE):
        return {"positions": [], "watch_list": [], "closed_positions": []}
    with open(POSITIONS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("positions", [])
    data.setdefault("watch_list", [])
    data.setdefault("closed_positions", [])
    return data


def _save_positions(data: dict) -> None:
    os.makedirs(TRACK_PATH, exist_ok=True)
    tmp = POSITIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, POSITIONS_FILE)


def _audit(tool: str, args: dict, before: dict, after: dict, source: str, audit_id: str):
    """写一行 JSONL 审计。失败不抛异常（避免影响主流程）。"""
    try:
        os.makedirs(TRACK_PATH, exist_ok=True)
        record = {
            "audit_id": audit_id,
            "timestamp": _now_iso(),
            "tool": tool,
            "source": source,
            "args": args,
            "before": before,
            "after": after,
        }
        with open(AUDIT_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        sys.stderr.write(f"[HermesWrites] audit log failed: {e}\n")


def _find_pos(positions: list, ts_code: str) -> Optional[int]:
    for i, p in enumerate(positions):
        if p.get("ts_code") == ts_code:
            return i
    return None


def _find_watch(watch: list, ts_code: str) -> Optional[int]:
    for i, w in enumerate(watch):
        if w.get("ts_code") == ts_code:
            return i
    return None


# ── 同步 brain_state.json (复用 yoga_query.py 的逻辑) ──


def _try_sync_state():
    try:
        sys.path.insert(0, BASE_PATH)
        from yoga_query import _sync_positions_to_state  # type: ignore

        _sync_positions_to_state()
    except Exception:
        pass


# ── 写工具实现 ───────────────────────────────────────────────


def _tool_set_position(args: dict) -> dict:
    """覆盖式设置持仓快照（不存在则新建，存在则覆盖；不做加权均价）"""
    audit_id = _audit_id("set")
    ts_code = _normalize_ts_code(args.get("code", ""))
    if not ts_code or "." not in ts_code:
        return {"ok": False, "error": "code 无效（需 6 位代码或 xxxxxx.SH/.SZ）", "audit_id": audit_id}

    shares = int(args.get("shares") or 0)
    cost = float(args.get("cost") or args.get("price") or 0)
    if shares <= 0 or cost <= 0:
        return {"ok": False, "error": "shares 和 cost 必须 > 0", "audit_id": audit_id}

    stop_loss = float(args.get("stop_loss") or round(cost * 0.97, 3))
    target = float(args.get("target") or round(cost * 1.05, 3))
    name = args.get("name") or _resolve_name(ts_code)

    data = _load_positions()
    before = None
    idx = _find_pos(data["positions"], ts_code)
    new_pos = {
        "ts_code": ts_code,
        "name": name,
        "shares": shares,
        "buy_price": round(cost, 3),
        "stop_loss": round(stop_loss, 3),
        "target": round(target, 3),
        "add_time": _now_short(),
        "source": args.get("source") or "telegram",
    }
    action = "新建"
    if idx is not None:
        before = dict(data["positions"][idx])
        data["positions"][idx] = new_pos
        action = "覆盖"
    else:
        data["positions"].append(new_pos)

    _save_positions(data)
    _try_sync_state()

    result = {
        "ok": True,
        "tool": "set_position",
        "action": action,
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": name,
        "before": before,
        "after": new_pos,
        "summary": f"✅ {action}持仓 {name}({ts_code}) {shares}股 成本{cost} 止损{stop_loss} 目标{target}",
    }
    _audit("set_position", args, before or {}, new_pos, args.get("_source", "operator"), audit_id)
    return result


def _tool_record_buy(args: dict) -> dict:
    """记录买入：已有持仓做加权均价合并；无持仓则新建"""
    audit_id = _audit_id("buy")
    ts_code = _normalize_ts_code(args.get("code", ""))
    shares = int(args.get("shares") or 0)
    price = float(args.get("price") or args.get("cost") or 0)
    if not ts_code or "." not in ts_code:
        return {"ok": False, "error": "code 无效", "audit_id": audit_id}
    if shares <= 0 or price <= 0:
        return {"ok": False, "error": "shares/price 必须 > 0", "audit_id": audit_id}

    data = _load_positions()
    idx = _find_pos(data["positions"], ts_code)
    name = args.get("name")

    if idx is None:
        name = name or _resolve_name(ts_code)
        new_pos = {
            "ts_code": ts_code,
            "name": name,
            "shares": shares,
            "buy_price": round(price, 3),
            "stop_loss": round(price * 0.97, 3),
            "target": round(price * 1.05, 3),
            "add_time": _now_short(),
            "source": args.get("source") or "telegram",
        }
        data["positions"].append(new_pos)
        _save_positions(data)
        _try_sync_state()
        result = {
            "ok": True,
            "tool": "record_buy",
            "action": "新建",
            "audit_id": audit_id,
            "timestamp": _now_iso(),
            "ts_code": ts_code,
            "name": name,
            "after": new_pos,
            "summary": f"✅ 新建持仓 {name}({ts_code}) {shares}股 @{price}",
        }
        _audit("record_buy", args, {}, new_pos, args.get("_source", "operator"), audit_id)
        return result

    p = data["positions"][idx]
    before = dict(p)
    old_shares = int(p.get("shares") or 0)
    old_cost = float(p.get("buy_price") or 0)
    new_shares = old_shares + shares
    avg = round((old_cost * old_shares + price * shares) / max(new_shares, 1), 3)
    p["shares"] = new_shares
    p["buy_price"] = avg
    p["last_update"] = _now_short()
    if name:
        p["name"] = name
    data["positions"][idx] = p
    _save_positions(data)
    _try_sync_state()

    result = {
        "ok": True,
        "tool": "record_buy",
        "action": "加仓",
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": p.get("name"),
        "before": before,
        "after": p,
        "summary": f"✅ 加仓 {p.get('name')}({ts_code}) +{shares}股 @{price} → 合计 {new_shares}股 均价 {avg}",
    }
    _audit("record_buy", args, before, p, args.get("_source", "operator"), audit_id)
    return result


def _tool_record_sell(args: dict) -> dict:
    """记录卖出：部分卖出减仓；卖完则进 closed_positions"""
    audit_id = _audit_id("sell")
    ts_code = _normalize_ts_code(args.get("code", ""))
    shares = int(args.get("shares") or 0)
    price = float(args.get("price") or 0)
    if not ts_code or "." not in ts_code:
        return {"ok": False, "error": "code 无效", "audit_id": audit_id}
    if shares <= 0 or price <= 0:
        return {"ok": False, "error": "shares/price 必须 > 0", "audit_id": audit_id}

    data = _load_positions()
    idx = _find_pos(data["positions"], ts_code)
    if idx is None:
        return {
            "ok": False,
            "error": f"{ts_code} 不在持仓中",
            "audit_id": audit_id,
        }
    p = data["positions"][idx]
    before = dict(p)
    old_shares = int(p.get("shares") or 0)
    cost = float(p.get("buy_price") or 0)

    if shares >= old_shares:
        # 全部卖出 → 进 closed_positions
        closed = dict(p)
        closed["close_time"] = _now_short()
        closed["sell_price"] = round(price, 3)
        closed["sold_shares"] = old_shares
        closed["pnl_pct"] = round((price - cost) / cost * 100, 2) if cost > 0 else 0
        closed["pnl_amount"] = round((price - cost) * old_shares, 2)
        data["closed_positions"].append(closed)
        data["positions"].pop(idx)
        action = "全部卖出"
        after = None
    else:
        p["shares"] = old_shares - shares
        p["last_update"] = _now_short()
        data["positions"][idx] = p
        # 同时记录到 closed_positions（部分平仓追踪）
        partial = {
            "ts_code": ts_code,
            "name": p.get("name"),
            "buy_price": cost,
            "sell_price": round(price, 3),
            "sold_shares": shares,
            "remaining_shares": p["shares"],
            "close_time": _now_short(),
            "pnl_pct": round((price - cost) / cost * 100, 2) if cost > 0 else 0,
            "pnl_amount": round((price - cost) * shares, 2),
            "type": "partial",
        }
        data["closed_positions"].append(partial)
        action = "减仓"
        after = p

    _save_positions(data)
    _try_sync_state()

    pnl_pct = round((price - cost) / cost * 100, 2) if cost > 0 else 0
    pnl_amt = round((price - cost) * shares, 2)
    result = {
        "ok": True,
        "tool": "record_sell",
        "action": action,
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": before.get("name"),
        "before": before,
        "after": after,
        "pnl_pct": pnl_pct,
        "pnl_amount": pnl_amt,
        "summary": f"✅ {action} {before.get('name')}({ts_code}) -{shares}股 @{price} 盈亏 {pnl_pct}% ({pnl_amt:+.2f}元)",
    }
    _audit("record_sell", args, before, after or {}, args.get("_source", "operator"), audit_id)
    return result


def _tool_move_to_watchlist(args: dict) -> dict:
    """加入观察清单"""
    audit_id = _audit_id("watch")
    ts_code = _normalize_ts_code(args.get("code", ""))
    if not ts_code or "." not in ts_code:
        return {"ok": False, "error": "code 无效", "audit_id": audit_id}

    name = args.get("name") or _resolve_name(ts_code)
    reason = args.get("reason") or "手动加入"
    add_price = args.get("add_price")
    stop_loss = args.get("stop_loss")
    target = args.get("target")

    data = _load_positions()
    idx = _find_watch(data["watch_list"], ts_code)
    entry = {
        "ts_code": ts_code,
        "name": name,
        "source": args.get("source") or "telegram",
        "add_date": datetime.date.today().strftime("%Y-%m-%d"),
        "add_price": float(add_price) if add_price else None,
        "stop_loss": float(stop_loss) if stop_loss else None,
        "target": float(target) if target else None,
        "reason": reason,
    }
    before = None
    if idx is not None:
        before = dict(data["watch_list"][idx])
        data["watch_list"][idx] = entry
        action = "更新"
    else:
        data["watch_list"].append(entry)
        action = "新增"
    _save_positions(data)

    result = {
        "ok": True,
        "tool": "move_to_watchlist",
        "action": action,
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": name,
        "before": before,
        "after": entry,
        "summary": f"✅ {action}观察清单 {name}({ts_code}) 理由：{reason}",
    }
    _audit("move_to_watchlist", args, before or {}, entry, args.get("_source", "operator"), audit_id)
    return result


def _tool_clear_position(args: dict) -> dict:
    """清仓（不需要价格 — 不记录盈亏）"""
    audit_id = _audit_id("clr")
    ts_code = _normalize_ts_code(args.get("code", ""))
    if not ts_code or "." not in ts_code:
        return {"ok": False, "error": "code 无效", "audit_id": audit_id}

    data = _load_positions()
    idx = _find_pos(data["positions"], ts_code)
    if idx is None:
        return {"ok": False, "error": f"{ts_code} 不在持仓中", "audit_id": audit_id}
    removed = data["positions"].pop(idx)
    removed["close_time"] = _now_short()
    removed["close_type"] = "manual_clear"
    data["closed_positions"].append(removed)
    _save_positions(data)
    _try_sync_state()

    result = {
        "ok": True,
        "tool": "clear_position",
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": removed.get("name"),
        "before": removed,
        "summary": f"✅ 已清仓 {removed.get('name')}({ts_code})",
    }
    _audit("clear_position", args, removed, {}, args.get("_source", "operator"), audit_id)
    return result


def _tool_update_stop(args: dict) -> dict:
    """修改止损价"""
    audit_id = _audit_id("stop")
    ts_code = _normalize_ts_code(args.get("code", ""))
    new_stop = float(args.get("stop_loss") or args.get("price") or 0)
    if not ts_code or "." not in ts_code or new_stop <= 0:
        return {"ok": False, "error": "code 或 stop_loss 无效", "audit_id": audit_id}

    data = _load_positions()
    idx = _find_pos(data["positions"], ts_code)
    if idx is None:
        return {"ok": False, "error": f"{ts_code} 不在持仓中", "audit_id": audit_id}
    p = data["positions"][idx]
    before = dict(p)
    old_stop = p.get("stop_loss")
    p["stop_loss"] = round(new_stop, 3)
    p["last_update"] = _now_short()
    data["positions"][idx] = p
    _save_positions(data)
    _try_sync_state()

    result = {
        "ok": True,
        "tool": "update_stop",
        "audit_id": audit_id,
        "timestamp": _now_iso(),
        "ts_code": ts_code,
        "name": p.get("name"),
        "old_stop": old_stop,
        "new_stop": new_stop,
        "before": before,
        "after": p,
        "summary": f"✅ {p.get('name')}({ts_code}) 止损 {old_stop} → {new_stop}",
    }
    _audit("update_stop", args, before, p, args.get("_source", "operator"), audit_id)
    return result


# ── 工具路由表 ────────────────────────────────────────────────

WRITE_HANDLERS = {
    "set_position":      _tool_set_position,
    "record_buy":        _tool_record_buy,
    "record_sell":       _tool_record_sell,
    "move_to_watchlist": _tool_move_to_watchlist,
    "clear_position":    _tool_clear_position,
    "update_stop":       _tool_update_stop,
}


WRITE_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "set_position",
            "description": "覆盖式设置某只股票的持仓（不做加权均价；用于'我目前持仓 XXX YYY 股 成本 ZZ'这类口令）。stop_loss/target 缺省则按 -3%/+5% 推算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "股票代码（6位或带 .SH/.SZ）"},
                    "shares": {"type": "integer", "description": "持仓股数"},
                    "cost": {"type": "number", "description": "成本价"},
                    "stop_loss": {"type": "number", "description": "止损价（可选，默认 cost×0.97）"},
                    "target": {"type": "number", "description": "目标价（可选，默认 cost×1.05）"},
                    "name": {"type": "string", "description": "股票名（可选，自动查询）"},
                },
                "required": ["code", "shares", "cost"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_buy",
            "description": "记录新增买入。已有持仓则做加权均价合并，无持仓则新建。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "shares": {"type": "integer"},
                    "price": {"type": "number", "description": "买入价"},
                    "name": {"type": "string"},
                },
                "required": ["code", "shares", "price"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_sell",
            "description": "记录卖出。shares < 当前持仓则减仓，否则全部卖出转 closed_positions 并计算盈亏。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "shares": {"type": "integer"},
                    "price": {"type": "number", "description": "卖出价"},
                },
                "required": ["code", "shares", "price"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_to_watchlist",
            "description": "加入观察清单（不真实持仓）。常用于'帮我盯一下 XXX'类口令。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "reason": {"type": "string", "description": "加入理由（必填）"},
                    "add_price": {"type": "number"},
                    "stop_loss": {"type": "number"},
                    "target": {"type": "number"},
                    "name": {"type": "string"},
                },
                "required": ["code", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_position",
            "description": "清仓某只股票（不记录盈亏；如需算盈亏请用 record_sell）。",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_stop",
            "description": "修改某只持仓股票的止损价。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "stop_loss": {"type": "number"},
                },
                "required": ["code", "stop_loss"],
            },
        },
    },
]


def execute_write(tool_name: str, arguments: dict, source: str = "operator") -> str:
    """统一入口：经 CaMeL Guard 检查 → 路由到具体 handler → JSON 字符串"""
    args = dict(arguments or {})
    args["_source"] = source  # 透传给 _audit

    # CaMeL Guard 检查（写工具走 add/delete/set-stop 类目）
    try:
        from camel_guard import get_guard

        guard = get_guard()
        action_alias = {
            "set_position": "add",
            "record_buy": "add",
            "record_sell": "delete",
            "clear_position": "delete",
            "update_stop": "set-stop",
            "move_to_watchlist": "run-news",  # L2 任务级
        }.get(tool_name, tool_name)
        check = guard.validate_action(action_alias, source, {"arguments": arguments, "tool": tool_name})
        if not check["allowed"]:
            return json.dumps(
                {
                    "ok": False,
                    "error": f"安全护盾拦截: {check['reason']}",
                    "blocked_by": "CaMeL Guard",
                    "source": source,
                    "tool": tool_name,
                },
                ensure_ascii=False,
            )
    except ImportError:
        pass  # CaMeL 不可用就直接放行

    handler = WRITE_HANDLERS.get(tool_name)
    if not handler:
        return json.dumps({"ok": False, "error": f"未知写工具: {tool_name}"}, ensure_ascii=False)
    try:
        result = handler(args)
        return json.dumps(result, ensure_ascii=False)
    except Exception as e:
        import traceback

        traceback.print_exc()
        return json.dumps({"ok": False, "error": str(e), "tool": tool_name}, ensure_ascii=False)


# ── 自测 ────────────────────────────────────────────────────


if __name__ == "__main__":
    print("[HermesWrites] 写工具注册表：")
    for name in WRITE_HANDLERS:
        print(f"   • {name}")
    print(f"\n仓位文件：{POSITIONS_FILE}")
    print(f"审计文件：{AUDIT_FILE}")
