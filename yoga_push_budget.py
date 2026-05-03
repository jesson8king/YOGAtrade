#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 yoga_push_budget.py — V25 推送预算机制
============================================================
职责：
  控制每日微信推送数量，避免用户被消息淹没。

分级：
  CRITICAL: 无限额，必达。破止损/炸板/T0瀑布杀/AI连接中断
  HIGH:     8条/天。AI判断/Vision确认/常规异动
  INFO:     不立即推送，合并到晚间摘要

使用方式：
  from yoga_push_budget import push_budget
  push_budget.push("HIGH", title, body)         # 正常推送（受预算控制）
  push_budget.push("CRITICAL", title, body)      # 必达推送（不受限制）
  push_budget.merge_info(title, body)            # INFO级：存入缓冲
  push_budget.flush_digest()                     # 合并推送 INFO 摘要
============================================================
"""

import json
import logging
import datetime
from pathlib import Path

logger = logging.getLogger("yoga.push_budget")

TRACK_DIR = Path(__file__).parent / "track"


class PushBudget:
    """推送预算管理器（单例）"""

    DAILY_HIGH_LIMIT = 8  # 每日 HIGH 级别推送限额

    def __init__(self):
        self._date = ""
        self._high_count = 0
        self._info_buffer = []    # INFO 消息缓冲
        self._state_file = TRACK_DIR / ".push_budget_state.json"
        self._load_state()

    def _today(self) -> str:
        return datetime.datetime.now().strftime("%Y%m%d")

    def _load_state(self):
        """加载今日状态"""
        try:
            if self._state_file.exists():
                data = json.loads(self._state_file.read_text(encoding="utf-8"))
                if data.get("date") == self._today():
                    self._date = data["date"]
                    self._high_count = data.get("high_count", 0)
                    self._info_buffer = data.get("info_buffer", [])
                    return
        except Exception:
            pass
        # 新的一天，重置
        self._date = self._today()
        self._high_count = 0
        self._info_buffer = []

    def _save_state(self):
        """持久化今日状态"""
        try:
            TRACK_DIR.mkdir(parents=True, exist_ok=True)
            data = {
                "date": self._date,
                "high_count": self._high_count,
                "info_buffer": self._info_buffer[-20:],  # 最多保留20条
            }
            self._state_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"推送预算状态保存失败: {e}")

    def _reset_if_new_day(self):
        """日期切换时重置"""
        if self._date != self._today():
            self._date = self._today()
            self._high_count = 0
            self._info_buffer = []

    def can_push(self, level: str) -> bool:
        """检查是否可以推送"""
        self._reset_if_new_day()
        if level == "CRITICAL":
            return True
        if level == "HIGH":
            return self._high_count < self.DAILY_HIGH_LIMIT
        return False  # INFO 不直接推送

    def push(self, level: str, title: str, body: str, module: str = "YOGA") -> bool:
        """
        分级推送。

        Args:
            level: "CRITICAL" | "HIGH" | "INFO"
            title: 推送标题
            body: 推送正文
            module: 来源模块名

        Returns:
            是否成功推送 (False = 被预算拦截)
        """
        self._reset_if_new_day()

        if level == "CRITICAL":
            return self._do_push(title, body, module)

        if level == "HIGH":
            if self._high_count < self.DAILY_HIGH_LIMIT:
                success = self._do_push(title, body, module)
                if success:
                    self._high_count += 1
                    remaining = self.DAILY_HIGH_LIMIT - self._high_count
                    if remaining <= 2:
                        logger.warning(f"⚠️ 今日 HIGH 推送余额仅剩 {remaining} 条")
                    self._save_state()
                return success
            else:
                logger.info(
                    f"📊 HIGH 推送预算已用完({self._high_count}/{self.DAILY_HIGH_LIMIT})，"
                    f"降级为 INFO: {title[:30]}"
                )
                self.merge_info(title, body)
                return False

        if level == "INFO":
            self.merge_info(title, body)
            return False  # INFO 不立即推送

        logger.warning(f"未知推送级别: {level}")
        return False

    def _do_push(self, title: str, body: str, module: str) -> bool:
        """实际执行推送"""
        try:
            import jaeger_core
            jaeger_core.push_wechat(title, body, module=module)
            return True
        except Exception as e:
            logger.error(f"推送执行失败: {e}")
            return False

    def merge_info(self, title: str, body: str):
        """将 INFO 消息存入缓冲，等待合并推送"""
        self._reset_if_new_day()
        self._info_buffer.append({
            "time": datetime.datetime.now().strftime("%H:%M"),
            "title": title[:50],
            "body": body[:200],
        })
        self._save_state()
        logger.debug(f"📊 INFO 消息已缓冲: {title[:30]} (总计{len(self._info_buffer)}条)")

    def flush_digest(self) -> bool:
        """合并推送 INFO 消息摘要（晚间战报时调用）"""
        self._reset_if_new_day()
        if not self._info_buffer:
            return False

        lines = [f"📊 **今日 {len(self._info_buffer)} 条低优先级消息摘要**\n"]
        for item in self._info_buffer:
            lines.append(f"- [{item['time']}] {item['title']}")

        title = f"📊 YOGA 消息汇总 ({len(self._info_buffer)}条)"
        body = "\n".join(lines)

        success = self._do_push(title, body, "PushBudget")
        if success:
            self._info_buffer = []
            self._save_state()
            logger.info(f"📊 INFO 摘要已推送 ({len(lines)-1} 条)")

        return success

    def get_status(self) -> dict:
        """获取当前推送预算状态"""
        self._reset_if_new_day()
        return {
            "date": self._date,
            "high_used": self._high_count,
            "high_limit": self.DAILY_HIGH_LIMIT,
            "high_remaining": max(0, self.DAILY_HIGH_LIMIT - self._high_count),
            "info_buffered": len(self._info_buffer),
        }


# 单例
push_budget = PushBudget()


# ─── 推送级别分类辅助函数 ───

def classify_push_level(trigger_text: str, is_stop_loss: bool = False) -> str:
    """
    根据触发内容自动分类推送级别。

    Returns:
        "CRITICAL" | "HIGH" | "INFO"
    """
    if is_stop_loss:
        return "CRITICAL"

    critical_keywords = [
        "T0预警", "瀑布杀", "炸板", "破止损", "AI 连接中断",
        "逼近止损线", "触及止损"
    ]
    for kw in critical_keywords:
        if kw in trigger_text:
            return "CRITICAL"

    # 默认 HIGH
    return "HIGH"


if __name__ == "__main__":
    status = push_budget.get_status()
    print(f"推送预算状态: {json.dumps(status, ensure_ascii=False, indent=2)}")
