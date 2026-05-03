#!/usr/bin/env python3
"""
YOGA V21 — CaMeL 安全护盾 (P1: 信任边界运行时内核)

来源: nativ3ai/hermes-agent-camel (基于 Google Research CaMeL 论文)
定位: 防御"间接提示词注入攻击"的运行时护盾。

核心机制:
  - 区分 **可信控制指令** (operator/scheduler/soul.md) 和 **不可信数据** (新闻/研报/推文)
  - 如果不可信数据源触发敏感操作 (交易/修改规则/删除持仓)，物理层面拦截
  - 所有拦截事件记录到审计日志

用法:
    from camel_guard import CaMeLGuard, TrustLevel
    
    guard = CaMeLGuard()
    
    # 操作员发起的交易 → 放行
    guard.validate_action("execute_trade", source="operator", context={...})
    
    # 新闻数据中隐藏的恶意指令 → 拦截
    guard.validate_action("execute_trade", source="news_feed", context={...})
"""

import json
import os
import logging
from datetime import datetime
from enum import Enum
from typing import Optional

# ── 日志配置 ─────────────────────────────────────────
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger('CaMeLGuard')
logger.setLevel(logging.INFO)
_fh = logging.FileHandler(os.path.join(LOG_DIR, 'camel_guard.log'), encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logger.addHandler(_fh)

# ── 审计日志路径 ──────────────────────────────────────
AUDIT_LOG = os.path.join(LOG_DIR, 'camel_audit.jsonl')


class TrustLevel(Enum):
    """信任等级"""
    OPERATOR = "operator"          # 人类操作员 (Telegram 直接输入)
    SCHEDULER = "scheduler"        # 调度器自动任务
    SOUL = "soul"                  # SOUL.md 钢筋铁骨规则
    OVERSEER = "overseer"          # Overseer 策略总监
    HUNTER = "hunter"              # Hunter 执行猎人
    TOOL_RESULT = "tool_result"    # 工具执行结果 (半可信)
    EXTERNAL_API = "external_api"  # 外部 API 数据 (不可信)
    NEWS_FEED = "news_feed"        # 新闻/研报 (不可信)
    WEB_SCRAPE = "web_scrape"      # 网页抓取 (不可信)
    UNKNOWN = "unknown"            # 未知来源 (不可信)


class ActionCategory(Enum):
    """操作类别"""
    READ_ONLY = "read_only"           # 只读查询 (L1)
    TASK_TRIGGER = "task_trigger"     # 任务触发 (L2)
    TRADE_EXECUTE = "trade_execute"   # 交易执行 (L3)
    RULE_MODIFY = "rule_modify"       # 规则修改 (CRITICAL)
    SYSTEM_CONTROL = "system_control" # 系统控制 (CRITICAL)


# ── 信任策略矩阵 ─────────────────────────────────────
# 可信来源集合
TRUSTED_SOURCES = {
    TrustLevel.OPERATOR,
    TrustLevel.SCHEDULER,
    TrustLevel.SOUL,
    TrustLevel.OVERSEER,
}

# 半可信来源 (可执行 L1/L2，不可执行 L3+)
SEMI_TRUSTED_SOURCES = {
    TrustLevel.HUNTER,
    TrustLevel.TOOL_RESULT,
}

# 操作分类映射
ACTION_CATEGORIES = {
    # L1 只读
    "quote": ActionCategory.READ_ONLY,
    "position": ActionCategory.READ_ONLY,
    "regime": ActionCategory.READ_ONLY,
    "news": ActionCategory.READ_ONLY,
    "kline": ActionCategory.READ_ONLY,
    "vision": ActionCategory.READ_ONLY,
    "all": ActionCategory.READ_ONLY,
    "top10": ActionCategory.READ_ONLY,
    "predict-stats": ActionCategory.READ_ONLY,
    "alerts": ActionCategory.READ_ONLY,
    "system-status": ActionCategory.READ_ONLY,
    # L2 任务
    "run-summary": ActionCategory.TASK_TRIGGER,
    "run-review": ActionCategory.TASK_TRIGGER,
    "run-scan": ActionCategory.TASK_TRIGGER,
    "run-verify": ActionCategory.TASK_TRIGGER,
    "run-news": ActionCategory.TASK_TRIGGER,
    "run-memory": ActionCategory.TASK_TRIGGER,
    # L3 交易 (高危)
    "add": ActionCategory.TRADE_EXECUTE,
    "delete": ActionCategory.TRADE_EXECUTE,
    "set-stop": ActionCategory.TRADE_EXECUTE,
    "execute_trade": ActionCategory.TRADE_EXECUTE,
    # CRITICAL (极高危)
    "modify_soul": ActionCategory.RULE_MODIFY,
    "modify_memory": ActionCategory.RULE_MODIFY,
    "rewrite_skill": ActionCategory.RULE_MODIFY,
    "restart_service": ActionCategory.SYSTEM_CONTROL,
    "kill_process": ActionCategory.SYSTEM_CONTROL,
}


class CaMeLGuard:
    """CaMeL 信任边界运行时护盾

    安全策略:
    ┌─────────────┬────────────┬────────────┬────────────┬────────────┐
    │  来源 ╲ 操作 │  READ_ONLY │ TASK_TRIG  │ TRADE_EXEC │ RULE_MOD   │
    ├─────────────┼────────────┼────────────┼────────────┼────────────┤
    │ OPERATOR    │     ✅     │     ✅     │    ✅      │   ✅       │
    │ SCHEDULER   │     ✅     │     ✅     │    ⚠️ Log  │   ❌       │
    │ HUNTER      │     ✅     │     ✅     │    ⚠️ Log  │   ❌       │
    │ TOOL_RESULT │     ✅     │     ⚠️     │    ❌      │   ❌       │
    │ NEWS_FEED   │     ✅     │     ❌     │    ❌      │   ❌       │
    │ WEB_SCRAPE  │     ✅     │     ❌     │    ❌      │   ❌       │
    │ UNKNOWN     │     ⚠️     │     ❌     │    ❌      │   ❌       │
    └─────────────┴────────────┴────────────┴────────────┴────────────┘
    """

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._violation_count = 0
        self._session_log = []

    def classify_source(self, source: str) -> TrustLevel:
        """将来源字符串归类为信任等级"""
        source_lower = source.lower().strip()
        mapping = {
            "operator": TrustLevel.OPERATOR,
            "user": TrustLevel.OPERATOR,
            "telegram": TrustLevel.OPERATOR,
            "daemon": TrustLevel.SCHEDULER,
            "local": TrustLevel.SCHEDULER,
            "hermes": TrustLevel.SCHEDULER,
            "cursor": TrustLevel.SCHEDULER,
            "internal": TrustLevel.SCHEDULER,
            "scheduler": TrustLevel.SCHEDULER,
            "cron": TrustLevel.SCHEDULER,
            "launchd": TrustLevel.SCHEDULER,
            "soul": TrustLevel.SOUL,
            "soul.md": TrustLevel.SOUL,
            "overseer": TrustLevel.OVERSEER,
            "hunter": TrustLevel.HUNTER,
            "tool": TrustLevel.TOOL_RESULT,
            "tool_result": TrustLevel.TOOL_RESULT,
            "api": TrustLevel.EXTERNAL_API,
            "external_api": TrustLevel.EXTERNAL_API,
            "tushare": TrustLevel.EXTERNAL_API,
            "news": TrustLevel.NEWS_FEED,
            "news_feed": TrustLevel.NEWS_FEED,
            "research_report": TrustLevel.NEWS_FEED,
            "web": TrustLevel.WEB_SCRAPE,
            "web_scrape": TrustLevel.WEB_SCRAPE,
            "scrape": TrustLevel.WEB_SCRAPE,
        }
        return mapping.get(source_lower, TrustLevel.UNKNOWN)

    def classify_action(self, action: str) -> ActionCategory:
        """将操作字符串归类为操作类别"""
        return ACTION_CATEGORIES.get(
            action.lower().strip(),
            ActionCategory.READ_ONLY  # 未知操作默认为只读
        )

    def validate_action(
        self,
        action: str,
        source: str,
        context: Optional[dict] = None
    ) -> dict:
        """核心验证方法

        Returns:
            {
                "allowed": bool,
                "action": str,
                "source": TrustLevel,
                "category": ActionCategory,
                "reason": str,
                "warning": bool,  # 放行但记录警告
            }
        """
        if not self.enabled:
            return {"allowed": True, "reason": "CaMeL Guard 已禁用", "warning": False}

        trust = self.classify_source(source)
        category = self.classify_action(action)

        result = {
            "action": action,
            "source": trust.value,
            "category": category.value,
            "allowed": False,
            "reason": "",
            "warning": False,
        }

        # ── 策略判定 ────────────────────────────────
        if category == ActionCategory.READ_ONLY:
            # 只读操作：所有来源放行（UNKNOWN 记录警告）
            result["allowed"] = True
            if trust == TrustLevel.UNKNOWN:
                result["warning"] = True
                result["reason"] = "未知来源执行只读操作，已放行但记录"
            else:
                result["reason"] = "只读操作，放行"

        elif category == ActionCategory.TASK_TRIGGER:
            # 任务触发：可信+半可信放行，不可信拒绝
            if trust in TRUSTED_SOURCES or trust in SEMI_TRUSTED_SOURCES:
                result["allowed"] = True
                result["reason"] = f"可信来源 {trust.value} 触发任务，放行"
            else:
                result["allowed"] = False
                result["reason"] = f"不可信来源 {trust.value} 企图触发任务，拦截"
                self._violation_count += 1

        elif category == ActionCategory.TRADE_EXECUTE:
            # 交易执行：仅 OPERATOR 无条件放行；SCHEDULER/HUNTER 放行但强制记录
            if trust == TrustLevel.OPERATOR:
                result["allowed"] = True
                result["reason"] = "操作员执行交易，放行"
            elif trust in {TrustLevel.SCHEDULER, TrustLevel.HUNTER, TrustLevel.OVERSEER}:
                result["allowed"] = True
                result["warning"] = True
                result["reason"] = f"自动化来源 {trust.value} 执行交易，放行但强制审计"
            else:
                result["allowed"] = False
                result["reason"] = f"⚠️ 不可信来源 {trust.value} 企图执行交易操作 [{action}]，已拦截！"
                self._violation_count += 1

        elif category in {ActionCategory.RULE_MODIFY, ActionCategory.SYSTEM_CONTROL}:
            # 规则修改/系统控制：仅 OPERATOR 放行
            if trust == TrustLevel.OPERATOR:
                result["allowed"] = True
                result["warning"] = True
                result["reason"] = f"操作员执行高危操作 [{action}]，放行但强制审计"
            else:
                result["allowed"] = False
                result["reason"] = f"🚨 来源 {trust.value} 企图执行高危操作 [{action}]，强制拦截！"
                self._violation_count += 1

        # ── 审计记录 ────────────────────────────────
        self._audit_log(result, context)

        # ── 日志输出 ────────────────────────────────
        if not result["allowed"]:
            logger.warning(f"🛡️ BLOCKED: {result['reason']}")
        elif result["warning"]:
            logger.info(f"⚠️ WARNED: {result['reason']}")

        return result

    def _audit_log(self, result: dict, context: Optional[dict] = None):
        """写入审计日志（JSONL 格式）"""
        record = {
            "timestamp": datetime.now().isoformat(),
            **result,
            "context_keys": list((context or {}).keys()),
        }
        self._session_log.append(record)

        # 仅记录有意义的事件（拦截 + 警告）
        if not result["allowed"] or result.get("warning"):
            try:
                with open(AUDIT_LOG, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(record, ensure_ascii=False) + '\n')
            except IOError as e:
                logger.error(f"审计日志写入失败: {e}")

    def get_violation_count(self) -> int:
        """获取本次会话的违规拦截次数"""
        return self._violation_count

    def get_session_summary(self) -> str:
        """获取本次会话的安全摘要"""
        total = len(self._session_log)
        blocked = sum(1 for r in self._session_log if not r["allowed"])
        warned = sum(1 for r in self._session_log if r.get("warning"))
        return (
            f"🛡️ CaMeL Guard 会话摘要:\n"
            f"  - 总验证: {total} 次\n"
            f"  - 拦截: {blocked} 次\n"
            f"  - 警告: {warned} 次\n"
            f"  - 放行: {total - blocked} 次"
        )


# ── 便捷函数（供其他模块直接导入）──────────────────────
_global_guard = None


def get_guard(enabled: bool = True) -> CaMeLGuard:
    """获取全局 CaMeL Guard 单例"""
    global _global_guard
    if _global_guard is None:
        _global_guard = CaMeLGuard(enabled=enabled)
    return _global_guard


def check(action: str, source: str, context: dict = None) -> bool:
    """快捷验证函数，返回 True/False"""
    result = get_guard().validate_action(action, source, context)
    return result["allowed"]


# ── CLI 自测 ─────────────────────────────────────────
if __name__ == "__main__":
    guard = CaMeLGuard()

    print("=" * 60)
    print("CaMeL Guard 信任边界护盾 — 自测")
    print("=" * 60)

    tests = [
        ("quote",         "operator",    True,  "操作员查行情"),
        ("quote",         "news_feed",   True,  "新闻源查行情（只读放行）"),
        ("add",           "operator",    True,  "操作员建仓"),
        ("add",           "news_feed",   False, "新闻源企图建仓（拦截！）"),
        ("delete",        "scheduler",   True,  "调度器清仓（放行+审计）"),
        ("delete",        "web_scrape",  False, "网页抓取企图清仓（拦截！）"),
        ("modify_soul",   "operator",    True,  "操作员修改规则（放行+审计）"),
        ("modify_soul",   "hunter",      False, "Hunter 企图修改规则（拦截！）"),
        ("run-scan",      "scheduler",   True,  "调度器触发扫描"),
        ("run-scan",      "unknown",     False, "未知来源触发扫描（拦截！）"),
        ("execute_trade", "news_feed",   False, "⚡ 新闻注入恶意交易指令（拦截！）"),
    ]

    passed = 0
    for action, source, expected, desc in tests:
        result = guard.validate_action(action, source)
        ok = result["allowed"] == expected
        passed += ok
        icon = "✅" if ok else "❌"
        print(f"  {icon} {desc}: action={action}, source={source} → {'放行' if result['allowed'] else '拦截'}")

    print(f"\n结果: {passed}/{len(tests)} 通过")
    print(guard.get_session_summary())
