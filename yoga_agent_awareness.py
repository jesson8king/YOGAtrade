#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🔄 yoga_agent_awareness.py
Hermes Agent 对系统修改的实时感知模块
集成到 yoga_ai_integration.py 中，每次调用时检查系统状态
"""

import os
import json
import hashlib
import subprocess
from datetime import datetime
from typing import Dict, Any, Optional

class SystemAwareness:
    """系统状态感知器"""
    
    def __init__(self, config_path: str = "yoga_ai_config.json"):
        self.base_path = os.path.dirname(os.path.abspath(__file__))
        self.config_path = os.path.join(self.base_path, config_path)
        
        # 关键文件列表
        self.critical_files = {
            'config': 'yoga_ai_config.json',
            'integration': 'yoga_ai_integration.py',
            'brain': 'yoga_brain_v3.py',
            'evolution': 'track/evolution_rules.json',
            'performance': 'track/performance_stats.json'
        }
        
        # 存储上次状态
        self.last_state = self.capture_system_state()
        self.modification_history = []
        
    def capture_system_state(self) -> Dict[str, Any]:
        """捕获当前系统状态快照"""
        state = {
            'timestamp': datetime.now().isoformat(),
            'file_hashes': {},
            'ollama_models': [],
            'config_values': {},
            'processes': []
        }
        
        # 计算文件哈希
        for key, rel_path in self.critical_files.items():
            full_path = os.path.join(self.base_path, rel_path)
            if os.path.exists(full_path):
                state['file_hashes'][key] = self._calculate_file_hash(full_path)
        
        # 获取Ollama模型列表
        state['ollama_models'] = self._get_ollama_models()
        
        # 读取配置值
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    state['config_values'] = json.load(f)
            except:
                state['config_values'] = {}
        
        # 检查相关进程
        state['processes'] = self._check_yoga_processes()
        
        return state
    
    def _calculate_file_hash(self, filepath: str) -> str:
        """计算文件MD5哈希"""
        try:
            with open(filepath, 'rb') as f:
                return hashlib.md5(f.read()).hexdigest()
        except:
            return "error"
    
    def _get_ollama_models(self) -> list:
        """获取Ollama模型列表"""
        try:
            result = subprocess.run(['ollama', 'list'], 
                                  capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                lines = result.stdout.strip().split('\n')[1:]
                return [line.split()[0] for line in lines if line]
        except:
            pass
        return []
    
    def _check_yoga_processes(self) -> list:
        """检查YOGA相关进程"""
        processes = []
        try:
            result = subprocess.run(['ps', 'aux'], capture_output=True, text=True)
            lines = result.stdout.split('\n')
            
            yoga_keywords = ['yoga', 'jaeger', 'ollama']
            for line in lines:
                if any(keyword in line.lower() for keyword in yoga_keywords):
                    if 'grep' not in line:
                        parts = line.split()
                        if len(parts) > 10:
                            processes.append({
                                'pid': parts[1],
                                'command': ' '.join(parts[10:]),
                                'cpu': parts[2],
                                'mem': parts[3]
                            })
        except:
            pass
        return processes
    
    def detect_modifications(self) -> Dict[str, Any]:
        """检测系统修改"""
        current_state = self.capture_system_state()
        modifications = {
            'timestamp': current_state['timestamp'],
            'file_changes': [],
            'config_changes': [],
            'model_changes': [],
            'process_changes': [],
            'new_capabilities': []
        }
        
        # 检查文件修改
        for key in self.critical_files.keys():
            old_hash = self.last_state['file_hashes'].get(key)
            new_hash = current_state['file_hashes'].get(key)
            
            if old_hash and new_hash and old_hash != new_hash:
                modifications['file_changes'].append({
                    'file': key,
                    'type': 'modified',
                    'impact': self._assess_file_impact(key)
                })
        
        # 检查配置修改
        old_config = self.last_state['config_values']
        new_config = current_state['config_values']
        
        for key in set(old_config.keys()) | set(new_config.keys()):
            old_val = old_config.get(key)
            new_val = new_config.get(key)
            
            if old_val != new_val:
                modifications['config_changes'].append({
                    'key': key,
                    'old_value': old_val,
                    'new_value': new_val,
                    'impact': self._assess_config_impact(key, new_val)
                })
        
        # 检查模型变化
        old_models = set(self.last_state['ollama_models'])
        new_models = set(current_state['ollama_models'])
        
        added = new_models - old_models
        removed = old_models - new_models
        
        if added:
            for model in added:
                modifications['model_changes'].append({
                    'model': model,
                    'action': 'added',
                    'capabilities': self._infer_model_capabilities(model)
                })
                # 推断新能力
                new_caps = self._infer_model_capabilities(model)
                if new_caps:
                    modifications['new_capabilities'].extend(new_caps)
        
        if removed:
            for model in removed:
                modifications['model_changes'].append({
                    'model': model,
                    'action': 'removed'
                })
        
        # 检查进程变化
        old_pids = {p['pid'] for p in self.last_state['processes']}
        new_pids = {p['pid'] for p in current_state['processes']}
        
        new_procs = [p for p in current_state['processes'] if p['pid'] not in old_pids]
        gone_procs = [p for p in self.last_state['processes'] if p['pid'] not in new_pids]
        
        if new_procs:
            modifications['process_changes'].extend([
                {'process': p['command'], 'action': 'started', 'pid': p['pid']}
                for p in new_procs
            ])
        
        if gone_procs:
            modifications['process_changes'].extend([
                {'process': p['command'], 'action': 'stopped', 'pid': p['pid']}
                for p in gone_procs
            ])
        
        # 保存修改记录
        if any([modifications[k] for k in ['file_changes', 'config_changes', 'model_changes', 'process_changes']]):
            self.modification_history.append(modifications)
            self._log_modifications(modifications)
        
        # 更新状态
        self.last_state = current_state
        
        return modifications
    
    def _assess_file_impact(self, file_key: str) -> str:
        """评估文件修改的影响"""
        impacts = {
            'config': '配置变更可能影响AI参数和行为',
            'integration': '集成代码变更可能影响调用方式',
            'brain': '决策引擎变更可能影响交易逻辑',
            'evolution': '进化规则更新可能优化决策',
            'performance': '绩效数据更新反映系统表现'
        }
        return impacts.get(file_key, '未知影响')
    
    def _assess_config_impact(self, key: str, new_value: Any) -> str:
        """评估配置修改的影响"""
        impacts = {
            'temperature': f'AI创造性调整: {new_value}',
            'timeout_seconds': f'响应超时调整: {new_value}秒',
            'max_tokens': f'输出长度调整: {new_value} tokens',
            'position_limit': f'仓位限制调整: {new_value*100}%',
            'stop_loss': f'止损调整: {new_value*100}%',
            'take_profit': f'止盈调整: {new_value*100}%'
        }
        return impacts.get(key, '配置变更')
    
    def _infer_model_capabilities(self, model_name: str) -> list:
        """根据模型名称推断新能力"""
        capabilities = []
        
        if 'enhanced' in model_name.lower():
            capabilities.append('增强的格式控制')
        if 'large' in model_name.lower() or '7b' in model_name or '13b' in model_name:
            capabilities.append('更强的推理能力')
        if 'fin' in model_name.lower() or 'trade' in model_name.lower():
            capabilities.append('金融领域 specialization')
        if 'multimodal' in model_name.lower() or 'vision' in model_name.lower():
            capabilities.append('多模态能力')
        
        return capabilities
    
    def _log_modifications(self, modifications: Dict[str, Any]):
        """记录修改到日志文件"""
        log_dir = os.path.join(self.base_path, "logs")
        os.makedirs(log_dir, exist_ok=True)
        
        log_file = os.path.join(log_dir, "system_modifications.log")
        
        log_entry = {
            'timestamp': modifications['timestamp'],
            'summary': self._generate_modification_summary(modifications)
        }
        
        try:
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(json.dumps(log_entry, ensure_ascii=False) + '\n')
        except:
            pass
    
    def _generate_modification_summary(self, modifications: Dict[str, Any]) -> str:
        """生成修改摘要"""
        parts = []
        
        if modifications['file_changes']:
            parts.append(f"文件修改: {len(modifications['file_changes'])}处")
        
        if modifications['config_changes']:
            parts.append(f"配置变更: {len(modifications['config_changes'])}项")
        
        if modifications['model_changes']:
            added = sum(1 for m in modifications['model_changes'] if m['action'] == 'added')
            removed = sum(1 for m in modifications['model_changes'] if m['action'] == 'removed')
            if added:
                parts.append(f"新增模型: {added}个")
            if removed:
                parts.append(f"移除模型: {removed}个")
        
        if modifications['new_capabilities']:
            parts.append(f"新能力: {', '.join(modifications['new_capabilities'])}")
        
        return ' | '.join(parts) if parts else '无修改'
    
    def get_awareness_report(self) -> str:
        """获取系统感知报告"""
        modifications = self.detect_modifications()
        
        report_lines = [
            "🧠 Hermes Agent 系统感知报告",
            f"⏰ 时间: {modifications['timestamp']}",
            "=" * 50
        ]
        
        # 文件修改
        if modifications['file_changes']:
            report_lines.append("📄 文件修改:")
            for change in modifications['file_changes']:
                report_lines.append(f"  • {change['file']}: {change['impact']}")
        
        # 配置修改
        if modifications['config_changes']:
            report_lines.append("⚙️ 配置变更:")
            for change in modifications['config_changes']:
                report_lines.append(f"  • {change['key']}: {change['old_value']} → {change['new_value']}")
                report_lines.append(f"    影响: {change['impact']}")
        
        # 模型修改
        if modifications['model_changes']:
            report_lines.append("🧠 AI模型变更:")
            for change in modifications['model_changes']:
                if change['action'] == 'added':
                    report_lines.append(f"  ➕ 新增: {change['model']}")
                    if 'capabilities' in change:
                        report_lines.append(f"    能力: {', '.join(change['capabilities'])}")
                else:
                    report_lines.append(f"  ➖ 移除: {change['model']}")
        
        # 新能力
        if modifications['new_capabilities']:
            report_lines.append("🚀 检测到新能力:")
            for capability in modifications['new_capabilities']:
                report_lines.append(f"  ✨ {capability}")
        
        # 进程变化
        if modifications['process_changes']:
            report_lines.append("🖥️ 进程变化:")
            for change in modifications['process_changes']:
                action_icon = '▶️' if change['action'] == 'started' else '⏹️'
                report_lines.append(f"  {action_icon} {change['process']} ({change['pid']})")
        
        if not any([modifications[k] for k in ['file_changes', 'config_changes', 'model_changes', 'process_changes']]):
            report_lines.append("✅ 系统状态稳定，无修改检测到")
        
        report_lines.append("=" * 50)
        report_lines.append("💡 提示: 系统修改会自动适应，无需手动干预")
        
        return '\n'.join(report_lines)

# 全局感知器实例
_system_awareness = None

def get_system_awareness():
    """获取系统感知器实例"""
    global _system_awareness
    if _system_awareness is None:
        _system_awareness = SystemAwareness()
    return _system_awareness

def check_system_before_call():
    """在AI调用前检查系统状态"""
    awareness = get_system_awareness()
    modifications = awareness.detect_modifications()
    
    # 如果有重要修改，记录日志
    if modifications['config_changes'] or modifications['model_changes']:
        report = awareness.get_awareness_report()
        print(f"[SystemAwareness] 检测到系统修改")
        
        # 记录到单独日志
        log_file = os.path.join(os.path.dirname(__file__), "logs", "awareness.log")
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        with open(log_file, 'a', encoding='utf-8') as f:
            f.write(f"\n{'-'*60}\n")
            f.write(f"检测时间: {modifications['timestamp']}\n")
            f.write(report)
            f.write(f"\n{'-'*60}\n")
    
    return modifications

if __name__ == "__main__":
    # 测试代码
    awareness = SystemAwareness()
    print(awareness.get_awareness_report())