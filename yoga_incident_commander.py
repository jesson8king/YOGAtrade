#!/usr/bin/env python3
"""
YOGA V21 — Incident Commander 自愈引擎 (P4: SRE 守护)

来源: Lethe044/hermes-incident-commander + yoga_hermes_architecture_report.md §2.2
机制: LLM-Driven Replan — API 故障时自动切换备用源，而非无脑重试。

三层自愈策略:
  L1 (Infra): HTTP 503/429 → 静默重试 + API Key 轮转 (无需 LLM 介入)
  L2 (Replan): 接口完全挂掉 → 切换备用数据源 / 读本地缓存
  L3 (Alert): 多重故障 → Telegram 告警通知操作员

用法:
    from yoga_incident_commander import IncidentCommander
    ic = IncidentCommander()
    
    # 自动处理故障
    result = ic.handle_failure("kpl_fetch", error_code=503, error_msg="Service Unavailable")
    # → 自动重试 / 切换备用源 / 告警
"""

import json
import os
import time
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, List
from enum import Enum

# ── 路径配置 ─────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, 'logs')
TRACK_DIR = os.path.join(BASE_DIR, 'track')
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger('IncidentCommander')
logger.setLevel(logging.INFO)
_fh = logging.FileHandler(os.path.join(LOG_DIR, 'incident_commander.log'), encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logger.addHandler(_fh)


class SeverityLevel(Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"
    FATAL = "fatal"


class RecoveryAction(Enum):
    RETRY = "retry"                    # L1: 静默重试
    SWITCH_SOURCE = "switch_source"    # L2: 切换备用源
    USE_CACHE = "use_cache"            # L2: 使用本地缓存
    KEY_ROTATE = "key_rotate"          # L1: API Key 轮转
    RESTART = "restart"                # L3: 重启服务
    ALERT = "alert"                    # L3: 告警操作员
    SKIP = "skip"                      # 跳过（非关键任务）


# ── 备用数据源路由表 ──────────────────────────────────
BACKUP_SOURCES = {
    "kpl_fetch": ["kaipanla_api", "kpl_local_cache", "skip"],
    "tushare_daily": ["tushare_api", "akshare_api", "vps_relay", "local_cache"],
    "narrative": ["deepseek_api", "qwen_api", "local_cache"],
    "emotion": ["emotion_file", "regime_fallback", "skip"],
    "news_radar": ["news_api", "web_scrape", "local_cache"],
    "relay_server": ["tailscale_direct", "ssh_tunnel", "local_cache"],
    "ai_chain": ["qwen_max", "deepseek", "ollama_local"],
}

# ── 错误码分类 ────────────────────────────────────────
RETRYABLE_CODES = {429, 500, 502, 503, 504}
AUTH_FAILURE_CODES = {401, 403}
CLIENT_ERROR_CODES = {400, 404, 405}


class Incident:
    """单次故障事件"""
    def __init__(self, task_name: str, error_code: int = 0, error_msg: str = ""):
        self.task_name = task_name
        self.error_code = error_code
        self.error_msg = error_msg
        self.timestamp = datetime.now()
        self.severity = self._classify_severity()
        self.recovery_attempts = []
        self.resolved = False

    def _classify_severity(self) -> SeverityLevel:
        if self.error_code in RETRYABLE_CODES:
            return SeverityLevel.WARNING
        elif self.error_code in AUTH_FAILURE_CODES:
            return SeverityLevel.CRITICAL
        elif "timeout" in self.error_msg.lower():
            return SeverityLevel.WARNING
        elif "connection" in self.error_msg.lower():
            return SeverityLevel.CRITICAL
        return SeverityLevel.WARNING


class IncidentCommander:
    """自动化 SRE 故障自愈引擎

    核心思想（来自架构报告 §2.2）:
    当子 Agent 尝试读取接口失败时，返回带有 status=failed 和 tool_trace 的结构体。
    主 Agent 分析后主动决策切换策略，而不是无脑递归报错。
    依靠 MAX_DEPTH 防止死循环。
    """

    MAX_RETRY = 3           # 单故障最大重试次数
    MAX_DEPTH = 5           # 备用源切换最大深度
    CIRCUIT_BREAKER_THRESHOLD = 5  # 熔断阈值（同一任务连续失败 N 次后停止重试）
    COOLDOWN_SECONDS = 60   # 熔断冷却时间

    def __init__(self):
        self._incident_log: List[Incident] = []
        self._failure_counts: Dict[str, int] = {}     # 任务 → 连续失败次数
        self._circuit_breakers: Dict[str, float] = {}  # 任务 → 熔断时间戳
        self._current_source_idx: Dict[str, int] = {}  # 任务 → 当前备用源索引

    def handle_failure(
        self,
        task_name: str,
        error_code: int = 0,
        error_msg: str = "",
        context: dict = None,
    ) -> dict:
        """处理故障的统一入口

        Returns:
            {
                "action": RecoveryAction,
                "details": str,
                "next_source": str | None,
                "should_alert": bool,
            }
        """
        incident = Incident(task_name, error_code, error_msg)
        self._incident_log.append(incident)

        # 更新失败计数
        self._failure_counts[task_name] = self._failure_counts.get(task_name, 0) + 1
        fail_count = self._failure_counts[task_name]

        # ── 检查熔断器 ──────────────────────────────
        if self._is_circuit_open(task_name):
            logger.warning(f"🔌 熔断器开启中: {task_name}，跳过恢复")
            return {
                "action": RecoveryAction.SKIP.value,
                "details": f"熔断器开启，{task_name} 暂停 {self.COOLDOWN_SECONDS}s",
                "next_source": None,
                "should_alert": False,
            }

        # ── L1: 可重试错误 → 静默重试 ────────────────
        if error_code in RETRYABLE_CODES and fail_count <= self.MAX_RETRY:
            if error_code == 429:
                # API 限流 → Key 轮转
                logger.info(f"🔄 API 限流 ({task_name})，尝试 Key 轮转")
                return {
                    "action": RecoveryAction.KEY_ROTATE.value,
                    "details": f"HTTP 429 限流，第 {fail_count}/{self.MAX_RETRY} 次轮转",
                    "next_source": None,
                    "should_alert": False,
                }
            else:
                # 503/502/500 → 静默重试
                logger.info(f"🔄 服务器错误 ({task_name}, HTTP {error_code})，重试 {fail_count}/{self.MAX_RETRY}")
                return {
                    "action": RecoveryAction.RETRY.value,
                    "details": f"HTTP {error_code}，第 {fail_count}/{self.MAX_RETRY} 次重试",
                    "next_source": None,
                    "should_alert": False,
                }

        # ── L2: 重试耗尽 → 切换备用源 ────────────────
        backup_chain = BACKUP_SOURCES.get(task_name, [])
        source_idx = self._current_source_idx.get(task_name, 0)

        if source_idx < len(backup_chain) and source_idx < self.MAX_DEPTH:
            next_source = backup_chain[source_idx]
            self._current_source_idx[task_name] = source_idx + 1

            if next_source == "local_cache":
                logger.info(f"📂 切换到本地缓存: {task_name}")
                return {
                    "action": RecoveryAction.USE_CACHE.value,
                    "details": f"备用源链第 {source_idx + 1} 层: 本地缓存",
                    "next_source": next_source,
                    "should_alert": False,
                }
            elif next_source == "skip":
                logger.info(f"⏭️ 跳过非关键任务: {task_name}")
                return {
                    "action": RecoveryAction.SKIP.value,
                    "details": f"非关键任务，安全跳过",
                    "next_source": None,
                    "should_alert": False,
                }
            else:
                logger.info(f"🔀 切换备用源: {task_name} → {next_source}")
                return {
                    "action": RecoveryAction.SWITCH_SOURCE.value,
                    "details": f"切换到备用源: {next_source}",
                    "next_source": next_source,
                    "should_alert": False,
                }

        # ── L3: 全部备用源耗尽 → 熔断 + 告警 ─────────
        self._trip_circuit_breaker(task_name)
        logger.critical(f"🚨 全部备用源耗尽: {task_name}，触发熔断 + 告警")
        return {
            "action": RecoveryAction.ALERT.value,
            "details": f"所有备用源耗尽，已触发熔断器（冷却 {self.COOLDOWN_SECONDS}s）",
            "next_source": None,
            "should_alert": True,
        }

    def report_success(self, task_name: str):
        """任务成功后重置计数器"""
        self._failure_counts[task_name] = 0
        self._current_source_idx[task_name] = 0
        if task_name in self._circuit_breakers:
            del self._circuit_breakers[task_name]

    def _is_circuit_open(self, task_name: str) -> bool:
        """检查熔断器是否开启"""
        if task_name not in self._circuit_breakers:
            return False
        open_time = self._circuit_breakers[task_name]
        if time.time() - open_time > self.COOLDOWN_SECONDS:
            # 冷却结束，关闭熔断器
            del self._circuit_breakers[task_name]
            self._failure_counts[task_name] = 0
            self._current_source_idx[task_name] = 0
            logger.info(f"🔌 熔断器冷却结束: {task_name}")
            return False
        return True

    def _trip_circuit_breaker(self, task_name: str):
        """触发熔断器"""
        self._circuit_breakers[task_name] = time.time()

    def get_health_report(self) -> str:
        """获取系统健康报告"""
        lines = ["🏥 Incident Commander 健康报告", "=" * 40]

        # 活跃熔断器
        active_breakers = {k: v for k, v in self._circuit_breakers.items()
                          if not self._is_circuit_open(k) is False}
        if active_breakers:
            lines.append("🔴 活跃熔断器:")
            for task, ts in active_breakers.items():
                remaining = max(0, self.COOLDOWN_SECONDS - (time.time() - ts))
                lines.append(f"  - {task}: 剩余 {remaining:.0f}s")
        else:
            lines.append("🟢 无活跃熔断器")

        # 失败计数
        failures = {k: v for k, v in self._failure_counts.items() if v > 0}
        if failures:
            lines.append("⚠️ 失败计数:")
            for task, count in failures.items():
                lines.append(f"  - {task}: {count} 次")

        # 最近事件
        recent = self._incident_log[-5:]
        if recent:
            lines.append("📋 最近事件:")
            for inc in reversed(recent):
                lines.append(
                    f"  - [{inc.severity.value}] {inc.task_name} "
                    f"(code={inc.error_code}) {inc.timestamp.strftime('%H:%M:%S')}"
                )

        return '\n'.join(lines)


# ── CLI 入口 ─────────────────────────────────────────
if __name__ == "__main__":
    ic = IncidentCommander()

    print("🛡️ YOGA Incident Commander — 自愈引擎自测")
    print("=" * 50)

    # 模拟故障场景
    scenarios = [
        ("kpl_fetch",     503, "Service Unavailable"),
        ("kpl_fetch",     503, "Service Unavailable"),
        ("kpl_fetch",     503, "Service Unavailable"),
        ("kpl_fetch",     503, "第4次，应切换备用源"),
        ("tushare_daily", 429, "Rate Limited"),
        ("relay_server",  0,   "Connection timeout"),
        ("relay_server",  0,   "Connection timeout"),
        ("relay_server",  0,   "Connection timeout"),
        ("relay_server",  0,   "全部耗尽，应告警"),
    ]

    for task, code, msg in scenarios:
        result = ic.handle_failure(task, error_code=code, error_msg=msg)
        print(f"  📌 {task} (HTTP {code}): {result['action']} → {result['details']}")

    print("\n" + ic.get_health_report())
