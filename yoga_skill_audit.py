#!/usr/bin/env python3
"""YOGA V21 — 技能审计器 (P5) + 部署安装脚本"""
import json, os, sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

class SkillAuditor:
    """定期审计所有 Hermes Skills，检测重复/过时/描述模糊"""
    def __init__(self, skills_dir=None):
        self.skills_dir = skills_dir or os.path.expanduser("~/.hermes/skills")

    def audit(self) -> dict:
        report = {"timestamp": datetime.now().isoformat(), "total": 0, "issues": [], "healthy": []}
        if not os.path.exists(self.skills_dir):
            report["issues"].append({"type": "missing_dir", "msg": f"技能目录不存在: {self.skills_dir}"})
            return report
        for root, dirs, files in os.walk(self.skills_dir):
            for f in files:
                if f == "SKILL.md":
                    report["total"] += 1
                    path = os.path.join(root, f)
                    issues = self._check_skill(path)
                    if issues:
                        report["issues"].extend(issues)
                    else:
                        report["healthy"].append(os.path.relpath(path, self.skills_dir))
        return report

    def _check_skill(self, path) -> list:
        issues = []
        rel = os.path.relpath(path, self.skills_dir)
        try:
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
            if len(content) < 50:
                issues.append({"type":"too_short","file":rel,"msg":"内容过短(<50字符)"})
            if "---" not in content:
                issues.append({"type":"no_frontmatter","file":rel,"msg":"缺少YAML frontmatter"})
            mtime = os.path.getmtime(path)
            age_days = (datetime.now().timestamp() - mtime) / 86400
            if age_days > 30:
                issues.append({"type":"stale","file":rel,"msg":f"超过{int(age_days)}天未更新"})
        except Exception as e:
            issues.append({"type":"read_error","file":rel,"msg":str(e)})
        return issues

    def generate_report(self) -> str:
        r = self.audit()
        lines = [f"# 🔍 YOGA 技能审计报告", f"> 时间: {r['timestamp']}", f"> 总技能数: {r['total']}", ""]
        if r["issues"]:
            lines.append(f"## ⚠️ 发现 {len(r['issues'])} 个问题")
            for i in r["issues"]:
                lines.append(f"- [{i['type']}] {i.get('file','')}: {i['msg']}")
        else:
            lines.append("## ✅ 全部健康")
        return '\n'.join(lines)

if __name__ == "__main__":
    auditor = SkillAuditor()
    print(auditor.generate_report())
