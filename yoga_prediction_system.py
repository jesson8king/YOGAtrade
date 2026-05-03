#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA AI 预测记录系统 - 第一阶段
实现预测记录、结果验证、胜率统计
"""

import os
import json
import time
import datetime
from typing import Dict, List, Any
import pandas as pd

class YogaPredictionSystem:
    """YOGA AI 预测记录与进化系统"""
    
    def __init__(self, base_dir: str):
        self.base_dir = base_dir
        self.prediction_dir = os.path.join(base_dir, "predictions")
        os.makedirs(self.prediction_dir, exist_ok=True)
        
        # 加载历史统计数据
        self.stats_file = os.path.join(base_dir, "yoga_ai_stats.json")
        self.stats = self._load_stats()
    
    def _load_stats(self) -> Dict[str, Any]:
        """加载统计信息"""
        if os.path.exists(self.stats_file):
            with open(self.stats_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {
            "total_predictions": 0,
            "high_prob_hits": 0,
            "medium_prob_hits": 0,
            "low_prob_hits": 0,
            "high_prob_misses": 0,
            "medium_prob_misses": 0,
            "low_prob_misses": 0,
            "accuracy_by_regime": {},
            "accuracy_by_type": {},
            "last_evolution": None,
            "current_accuracy": 0.0
        }
    
    def _save_stats(self):
        """保存统计信息"""
        with open(self.stats_file, 'w', encoding='utf-8') as f:
            json.dump(self.stats, f, ensure_ascii=False, indent=2)
    
    def record_prediction(self, 
                         ts_code: str,
                         prediction_type: str,
                         scenarios: List[Dict[str, Any]],
                         context: Dict[str, Any]) -> str:
        """
        记录AI预测
        
        Args:
            ts_code: 股票代码
            prediction_type: 预测类型（止损预警/买入推荐/异动分析）
            scenarios: 三层概率场景列表
            context: 预测上下文（价格、仓位、市场环境等）
            
        Returns:
            预测ID
        """
        # 生成预测ID
        pred_id = f"{ts_code}_{int(time.time())}"
        
        # 构建预测记录
        prediction = {
            "prediction_id": pred_id,
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ts_code": ts_code,
            "prediction_type": prediction_type,
            "scenarios": scenarios,
            "context": context,
            "actual_outcome": None,
            "outcome_settled": False,
            "settlement_time": None,
            "accuracy_score": None
        }
        
        # 保存到当日文件
        today = datetime.datetime.now().strftime("%Y%m%d")
        pred_file = os.path.join(self.prediction_dir, f"prediction_log_{today}.json")
        
        # 读取或创建文件
        predictions = []
        if os.path.exists(pred_file):
            with open(pred_file, 'r', encoding='utf-8') as f:
                predictions = json.load(f)
        
        predictions.append(prediction)
        
        with open(pred_file, 'w', encoding='utf-8') as f:
            json.dump(predictions, f, ensure_ascii=False, indent=2)
        
        # 更新统计
        self.stats["total_predictions"] += 1
        self._save_stats()
        
        print(f"✅ 预测记录已保存: {pred_id}")
        return pred_id
    
    def settle_prediction(self, pred_id: str, actual_outcome: str, 
                         actual_data: Dict[str, Any] = None):
        """
        结算预测结果
        
        Args:
            pred_id: 预测ID
            actual_outcome: 实际结果（high/medium/low）
            actual_data: 实际数据（价格路径等）
        """
        today = datetime.datetime.now().strftime("%Y%m%d")
        pred_file = os.path.join(self.prediction_dir, f"prediction_log_{today}.json")
        
        if not os.path.exists(pred_file):
            print(f"❌ 预测文件不存在: {pred_file}")
            return
        
        with open(pred_file, 'r', encoding='utf-8') as f:
            predictions = json.load(f)
        
        # 查找并更新预测
        updated = False
        for i, pred in enumerate(predictions):
            if pred["prediction_id"] == pred_id:
                predictions[i]["actual_outcome"] = actual_outcome
                predictions[i]["outcome_settled"] = True
                predictions[i]["settlement_time"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                predictions[i]["actual_data"] = actual_data or {}
                
                # 计算准确度分数
                scenarios = pred["scenarios"]
                for scenario in scenarios:
                    if scenario["type"] == actual_outcome:
                        probability = scenario.get("probability", 50)
                        predictions[i]["accuracy_score"] = probability / 100.0
                        break
                
                updated = True
                break
        
        if updated:
            with open(pred_file, 'w', encoding='utf-8') as f:
                json.dump(predictions, f, ensure_ascii=False, indent=2)
            
            # 更新统计
            if actual_outcome == "high":
                self.stats["high_prob_hits"] += 1
            elif actual_outcome == "medium":
                self.stats["medium_prob_hits"] += 1
            elif actual_outcome == "low":
                self.stats["low_prob_hits"] += 1
            
            self._save_stats()
            print(f"✅ 预测已结算: {pred_id} -> {actual_outcome}")
        else:
            print(f"❌ 未找到预测: {pred_id}")
    
    def calculate_accuracy(self, days: int = 30) -> Dict[str, float]:
        """
        计算胜率
        
        Args:
            days: 统计天数
            
        Returns:
            胜率统计
        """
        end_date = datetime.datetime.now()
        start_date = end_date - datetime.timedelta(days=days)
        
        total_predictions = 0
        correct_predictions = 0
        
        # 遍历所有预测文件
        for date_offset in range(days):
            date = start_date + datetime.timedelta(days=date_offset)
            date_str = date.strftime("%Y%m%d")
            pred_file = os.path.join(self.prediction_dir, f"prediction_log_{date_str}.json")
            
            if os.path.exists(pred_file):
                with open(pred_file, 'r', encoding='utf-8') as f:
                    predictions = json.load(f)
                
                for pred in predictions:
                    if pred.get("outcome_settled") and pred.get("accuracy_score") is not None:
                        total_predictions += 1
                        if pred["accuracy_score"] >= 0.5:  # 概率≥50%且发生
                            correct_predictions += 1
        
        accuracy = correct_predictions / total_predictions if total_predictions > 0 else 0.0
        
        return {
            "total_predictions": total_predictions,
            "correct_predictions": correct_predictions,
            "accuracy": accuracy,
            "period_days": days
        }
    
    def generate_evolution_report(self) -> str:
        """生成进化报告"""
        accuracy = self.calculate_accuracy(30)
        
        report_lines = [
            "=" * 60,
            "YOGA AI 预测进化报告",
            f"生成时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "=" * 60,
            "",
            f"📊 总体统计（最近30天）",
            f"总预测数: {accuracy['total_predictions']}",
            f"正确预测: {accuracy['correct_predictions']}",
            f"胜率: {accuracy['accuracy']*100:.1f}%",
            "",
            f"🎯 分层预测准确率",
            f"高概率场景命中率: {self._get_scenario_accuracy('high')*100:.1f}%",
            f"中概率场景命中率: {self._get_scenario_accuracy('medium')*100:.1f}%", 
            f"低概率场景命中率: {self._get_scenario_accuracy('low')*100:.1f}%",
            "",
            "📈 进化建议",
        ]
        
        # 根据统计生成进化建议
        high_acc = self._get_scenario_accuracy('high')
        if high_acc < 0.7:
            report_lines.append("⚠️ 高概率场景准确率偏低，建议：")
            report_lines.append("  - 降低高概率阈值（从70%调整到60%）")
            report_lines.append("  - 增加确认条件（需要2个以上信号确认）")
        
        low_acc = self._get_scenario_accuracy('low')
        if low_acc > 0.3:
            report_lines.append("⚠️ 低概率场景发生频率偏高，建议：")
            report_lines.append("  - 加强风险预警（提前识别尾部风险）")
            report_lines.append("  - 调整止损策略（更严格的止损纪律）")
        
        report_lines.extend([
            "",
            "🔧 模型调整建议",
            "1. 根据市场环境动态调整概率权重",
            "2. 将高胜率模式固化为预测规则",
            "3. 加强在弱势市场中的风险识别",
            "",
            "=" * 60,
            "报告结束",
            "=" * 60
        ])
        
        return "\n".join(report_lines)
    
    def _get_scenario_accuracy(self, scenario_type: str) -> float:
        """获取特定场景的准确率"""
        hits = self.stats.get(f"{scenario_type}_prob_hits", 0)
        misses = self.stats.get(f"{scenario_type}_prob_misses", 0)
        total = hits + misses
        return hits / total if total > 0 else 0.0

# 使用示例
if __name__ == "__main__":
    # 初始化系统
    base_dir = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
    system = YogaPredictionSystem(base_dir)
    
    print("🧪 YOGA AI 预测系统测试")
    print("=" * 60)
    
    # 示例：记录一个预测
    scenarios = [
        {
            "type": "high",
            "probability": 75,
            "description": "股价将继续下探至18.00寻求支撑",
            "suggested_action": "立即止损",
            "trigger_price": 18.00,
            "time_window": "T+0 (当日)"
        },
        {
            "type": "medium", 
            "probability": 50,
            "description": "股价在18.20-18.40弱势震荡",
            "observation_signal": "15分钟内无法收回18.48",
            "time_window": "T+0 (30分钟内)"
        },
        {
            "type": "low",
            "probability": 25,
            "description": "神秘资金拉升收回失地",
            "risk_warning": "希望驱动幻想，违背纪律",
            "stop_loss_trigger": "再次跌破18.40"
        }
    ]
    
    context = {
        "ts_code": "300265.SZ",
        "name": "通光线缆",
        "current_price": 18.40,
        "stop_loss": 18.48,
        "position_cost": 19.28,
        "regime": "BEAR",
        "market_sentiment": "FEAR"
    }
    
    # 记录预测
    pred_id = system.record_prediction(
        ts_code="300265.SZ",
        prediction_type="止损预警",
        scenarios=scenarios,
        context=context
    )
    
    print(f"📝 预测ID: {pred_id}")
    
    # 模拟结算（实际中会根据真实数据结算）
    print("\n🧪 模拟结算...")
    system.settle_prediction(pred_id, "high", {
        "actual_price_path": [18.40, 18.20, 18.05, 18.00],
        "max_drawdown": -2.1,
        "recovery_time": "14:30"
    })
    
    # 生成报告
    print("\n📊 生成进化报告...")
    report = system.generate_evolution_report()
    print(report)
    
    # 保存报告
    report_file = os.path.join(base_dir, "reports", "yoga_ai_evolution_report.txt")
    os.makedirs(os.path.dirname(report_file), exist_ok=True)
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(report)
    
    print(f"✅ 报告已保存: {report_file}")
    print("\n" + "=" * 60)
    print("🎯 第一阶段完成：预测记录系统已就绪")
    print("=" * 60)