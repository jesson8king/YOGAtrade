#!/usr/bin/env python3
"""
YOGA V21 — 长任务状态追踪器 (P0: 记忆分层)

解决问题：盘中 4 小时连续盯盘时，Agent 上下文丢失后无法恢复进度。
机制：每次恢复工作时先读取 TASK_STATUS.md，而非依赖短期上下文。

用法：
    from yoga_task_status import TaskStatusTracker
    tracker = TaskStatusTracker()
    tracker.start_task("copilot_morning", {"phase": "盘前分析", "stocks": ["000962"]})
    tracker.update_progress("copilot_morning", {"phase": "盘中监控", "alerts_sent": 3})
    status = tracker.get_current_status()
    tracker.complete_task("copilot_morning")
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

# ── 路径配置 ─────────────────────────────────────────
TRACK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'track')
STATUS_FILE = os.path.join(TRACK_DIR, 'TASK_STATUS.md')
STATUS_JSON = os.path.join(TRACK_DIR, 'task_status.json')

# ── 常量 ─────────────────────────────────────────────
MAX_HISTORY_DAYS = 2  # 保留最近 2 天的状态记录


class TaskStatusTracker:
    """长任务状态追踪器

    设计原则（来自 yoga_hermes_architecture_report.md §5.2）：
    - 不依赖 Agent 记忆，使用显式状态文件
    - 每次恢复工作时先读取进度
    - 自动清理过期状态
    """

    def __init__(self, track_dir=None):
        self.track_dir = track_dir or TRACK_DIR
        self.status_json = os.path.join(self.track_dir, 'task_status.json')
        self.status_md = os.path.join(self.track_dir, 'TASK_STATUS.md')
        os.makedirs(self.track_dir, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        """加载状态文件"""
        if os.path.exists(self.status_json):
            try:
                with open(self.status_json, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                pass
        return {"active_tasks": {}, "completed_tasks": [], "last_updated": None}

    def _save(self):
        """持久化状态到 JSON + Markdown"""
        self._data["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 保存 JSON（机器可读）
        with open(self.status_json, 'w', encoding='utf-8') as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)

        # 同步生成 Markdown（Agent 可读）
        self._generate_md()

    def _generate_md(self):
        """生成 TASK_STATUS.md 供 Agent 读取"""
        lines = [
            "# YOGA 任务状态追踪",
            f"> 最后更新: {self._data['last_updated']}",
            "",
            "## 活跃任务",
        ]

        active = self._data.get("active_tasks", {})
        if not active:
            lines.append("- (无活跃任务)")
        else:
            for task_id, info in active.items():
                lines.append(f"### 🔄 {task_id}")
                lines.append(f"- **启动时间**: {info.get('started_at', '未知')}")
                lines.append(f"- **当前阶段**: {info.get('phase', '未知')}")
                progress = info.get('progress', {})
                if progress:
                    for k, v in progress.items():
                        lines.append(f"- **{k}**: {v}")
                lines.append("")

        # 最近完成的任务（最多 5 条）
        completed = self._data.get("completed_tasks", [])[-5:]
        if completed:
            lines.append("## 最近完成")
            for task in reversed(completed):
                lines.append(
                    f"- ✅ {task.get('task_id', '?')} | "
                    f"{task.get('completed_at', '?')} | "
                    f"耗时 {task.get('duration', '?')}"
                )

        with open(self.status_md, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')

    def start_task(self, task_id: str, initial_state: dict = None):
        """启动一个新的长任务"""
        self._data["active_tasks"][task_id] = {
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "phase": initial_state.get("phase", "初始化") if initial_state else "初始化",
            "progress": initial_state or {},
            "updates": 0,
        }
        self._save()
        return True

    def update_progress(self, task_id: str, progress: dict):
        """更新任务进度"""
        if task_id not in self._data["active_tasks"]:
            return False
        task = self._data["active_tasks"][task_id]
        task["progress"].update(progress)
        if "phase" in progress:
            task["phase"] = progress["phase"]
        task["updates"] += 1
        task["last_update"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._save()
        return True

    def complete_task(self, task_id: str, summary: str = ""):
        """标记任务完成"""
        if task_id not in self._data["active_tasks"]:
            return False
        task = self._data["active_tasks"].pop(task_id)
        started = datetime.strptime(task["started_at"], "%Y-%m-%d %H:%M:%S")
        duration = str(datetime.now() - started).split('.')[0]
        self._data["completed_tasks"].append({
            "task_id": task_id,
            "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "duration": duration,
            "summary": summary,
            "final_progress": task.get("progress", {}),
        })
        self._save()
        return True

    def get_current_status(self) -> str:
        """获取当前状态摘要（供 Agent 注入上下文）"""
        active = self._data.get("active_tasks", {})
        if not active:
            return "当前无活跃长任务。"
        parts = ["📋 活跃任务状态:"]
        for task_id, info in active.items():
            parts.append(
                f"  - {task_id}: 阶段={info.get('phase','?')}, "
                f"更新次数={info.get('updates',0)}, "
                f"启动于 {info.get('started_at','?')}"
            )
        return '\n'.join(parts)

    def cleanup_old(self):
        """清理 T-2 之前的已完成任务"""
        cutoff = (datetime.now() - timedelta(days=MAX_HISTORY_DAYS)).strftime("%Y-%m-%d")
        self._data["completed_tasks"] = [
            t for t in self._data.get("completed_tasks", [])
            if t.get("completed_at", "")[:10] >= cutoff
        ]
        self._save()


# ── CLI 入口 ─────────────────────────────────────────
if __name__ == "__main__":
    tracker = TaskStatusTracker()

    if len(sys.argv) < 2:
        print(tracker.get_current_status())
        sys.exit(0)

    cmd = sys.argv[1]
    if cmd == "status":
        print(tracker.get_current_status())
    elif cmd == "start" and len(sys.argv) >= 3:
        tracker.start_task(sys.argv[2], {"phase": sys.argv[3] if len(sys.argv) > 3 else "初始化"})
        print(f"✅ 任务 {sys.argv[2]} 已启动")
    elif cmd == "complete" and len(sys.argv) >= 3:
        tracker.complete_task(sys.argv[2])
        print(f"✅ 任务 {sys.argv[2]} 已完成")
    elif cmd == "cleanup":
        tracker.cleanup_old()
        print("✅ 已清理过期状态")
    else:
        print("用法: python3 yoga_task_status.py [status|start|complete|cleanup] [task_id] [phase]")
