#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA AI 压力测试系统
测试AI在高并发、长时间运行下的稳定性
"""

import os
import sys
import json
import time
import threading
import concurrent.futures
from datetime import datetime
from typing import List, Dict, Any
import statistics

# 添加路径
sys.path.insert(0, '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')

from yoga_ai_integration import call_yoga_ai

class YogaAIStressTest:
    """YOGA AI 压力测试系统"""
    
    def __init__(self):
        self.results_dir = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/stress_test_results"
        os.makedirs(self.results_dir, exist_ok=True)
        
        # 测试用例
        self.test_cases = [
            {
                "name": "简单分析",
                "prompt": "股票价格10元，涨1%，请分析",
                "expected_time": 5,  # 预期响应时间（秒）
                "priority": "low"
            },
            {
                "name": "完整交易分析",
                "prompt": """股票：通光线缆(300265.SZ)
现价：19.28元
涨跌幅：+2.15%
支撑位：18.92元
压力位：19.65元
量比：3.2
请按格式分析：
【诊断】
【行动】
【概率预测】""",
                "expected_time": 8,
                "priority": "high"
            },
            {
                "name": "危机处理",
                "prompt": """紧急情况！持仓股快速跳水：
股票：平安银行(000001.SZ)
持仓成本：10.50元
当前价格：9.80元
止损位：10.29元
已跌破止损线！
请立即分析并给出操作建议。""",
                "expected_time": 6,
                "priority": "high"
            },
            {
                "name": "复杂场景",
                "prompt": """市场环境：BULL_WEAK
持仓股：三只股票
1. 通光线缆：成本19.28，现价19.50，浮盈+1.14%
2. 平安银行：成本10.50，现价10.30，浮盈-1.90%
3. 贵州茅台：成本1600，现价1650，浮盈+3.13%

大盘情绪：贪婪
资金流向：科技股流入，金融股流出

请分析整体持仓风险，给出调仓建议。""",
                "expected_time": 12,
                "priority": "medium"
            }
        ]
    
    def test_single_request(self, test_case: Dict[str, Any]) -> Dict[str, Any]:
        """测试单个请求"""
        start_time = time.time()
        
        try:
            response = call_yoga_ai(test_case["prompt"], timeout=15)
            elapsed = time.time() - start_time
            
            # 分析响应质量
            quality_score = self._evaluate_response_quality(response)
            
            result = {
                "test_name": test_case["name"],
                "status": "SUCCESS",
                "response_time": elapsed,
                "expected_time": test_case["expected_time"],
                "within_expected": elapsed <= test_case["expected_time"],
                "response_length": len(response) if response else 0,
                "quality_score": quality_score,
                "has_format": self._check_format(response),
                "error": None
            }
            
        except Exception as e:
            elapsed = time.time() - start_time
            result = {
                "test_name": test_case["name"],
                "status": "FAILED",
                "response_time": elapsed,
                "expected_time": test_case["expected_time"],
                "within_expected": False,
                "response_length": 0,
                "quality_score": 0,
                "has_format": False,
                "error": str(e)
            }
        
        return result
    
    def _evaluate_response_quality(self, response: str) -> int:
        """评估响应质量（0-100分）"""
        if not response:
            return 0
        
        score = 50  # 基础分
        
        # 检查格式
        if "【诊断】" in response:
            score += 15
        if "【行动】" in response:
            score += 15
        if "【概率预测】" in response:
            score += 15
        
        # 检查内容质量
        if len(response) > 50:
            score += 5
        
        # 检查是否有具体建议
        action_keywords = ["清仓", "减仓", "加仓", "持有", "观望", "止盈", "止损"]
        if any(keyword in response for keyword in action_keywords):
            score += 10
        
        return min(score, 100)
    
    def _check_format(self, response: str) -> bool:
        """检查是否包含要求的格式"""
        if not response:
            return False
        
        required_sections = ["【诊断】", "【行动】", "【概率预测】"]
        return all(section in response for section in required_sections)
    
    def test_concurrent_requests(self, num_requests: int = 5) -> List[Dict[str, Any]]:
        """测试并发请求"""
        print(f"🧪 开始并发测试: {num_requests} 个并发请求")
        
        results = []
        start_time = time.time()
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=num_requests) as executor:
            # 提交任务
            futures = []
            for i in range(num_requests):
                test_case = self.test_cases[i % len(self.test_cases)]
                future = executor.submit(self.test_single_request, test_case)
                futures.append((i, future))
            
            # 收集结果
            for i, future in futures:
                try:
                    result = future.result(timeout=20)
                    results.append(result)
                    print(f"  请求 {i+1}/{num_requests}: {result['status']} ({result['response_time']:.2f}秒)")
                except concurrent.futures.TimeoutError:
                    results.append({
                        "test_name": f"并发请求_{i}",
                        "status": "TIMEOUT",
                        "response_time": 20,
                        "error": "请求超时"
                    })
                    print(f"  请求 {i+1}/{num_requests}: TIMEOUT")
                except Exception as e:
                    results.append({
                        "test_name": f"并发请求_{i}",
                        "status": "ERROR",
                        "response_time": 0,
                        "error": str(e)
                    })
                    print(f"  请求 {i+1}/{num_requests}: ERROR - {e}")
        
        total_time = time.time() - start_time
        print(f"✅ 并发测试完成: {len(results)} 个请求，总时间 {total_time:.2f}秒")
        
        return results
    
    def test_endurance(self, duration_minutes: int = 5) -> List[Dict[str, Any]]:
        """测试耐力（长时间运行）"""
        print(f"🧪 开始耐力测试: {duration_minutes} 分钟")
        
        results = []
        end_time = time.time() + duration_minutes * 60
        request_count = 0
        
        while time.time() < end_time:
            request_count += 1
            
            # 轮流使用测试用例
            test_case = self.test_cases[request_count % len(self.test_cases)]
            
            try:
                result = self.test_single_request(test_case)
                results.append(result)
                
                # 简单进度显示
                if request_count % 5 == 0:
                    remaining = (end_time - time.time()) / 60
                    print(f"  已发送 {request_count} 个请求，剩余 {remaining:.1f} 分钟")
                
                # 控制请求频率（避免过快）
                time.sleep(2)
                
            except Exception as e:
                results.append({
                    "test_name": f"耐力测试_{request_count}",
                    "status": "ERROR",
                    "response_time": 0,
                    "error": str(e)
                })
                print(f"  请求 {request_count}: ERROR - {e}")
                time.sleep(5)  # 错误后等待更久
        
        print(f"✅ 耐力测试完成: {request_count} 个请求")
        return results
    
    def analyze_results(self, results: List[Dict[str, Any]], test_type: str) -> Dict[str, Any]:
        """分析测试结果"""
        if not results:
            return {"error": "无测试结果"}
        
        # 基本统计
        total_requests = len(results)
        successful = len([r for r in results if r["status"] == "SUCCESS"])
        failed = total_requests - successful
        
        # 响应时间统计
        response_times = [r["response_time"] for r in results if "response_time" in r]
        avg_response_time = statistics.mean(response_times) if response_times else 0
        max_response_time = max(response_times) if response_times else 0
        min_response_time = min(response_times) if response_times else 0
        
        # 质量统计
        quality_scores = [r.get("quality_score", 0) for r in results]
        avg_quality = statistics.mean(quality_scores) if quality_scores else 0
        
        # 格式符合率
        format_ok = len([r for r in results if r.get("has_format", False)])
        format_rate = format_ok / total_requests * 100 if total_requests > 0 else 0
        
        # 预期时间符合率
        within_expected = len([r for r in results if r.get("within_expected", False)])
        expected_rate = within_expected / total_requests * 100 if total_requests > 0 else 0
        
        return {
            "test_type": test_type,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_requests": total_requests,
            "successful_requests": successful,
            "failed_requests": failed,
            "success_rate": successful / total_requests * 100 if total_requests > 0 else 0,
            "avg_response_time_sec": avg_response_time,
            "max_response_time_sec": max_response_time,
            "min_response_time_sec": min_response_time,
            "avg_quality_score": avg_quality,
            "format_compliance_rate": format_rate,
            "expected_time_compliance_rate": expected_rate,
            "recommendation": self._generate_recommendation(successful, total_requests, avg_response_time)
        }
    
    def _generate_recommendation(self, successful: int, total: int, avg_time: float) -> str:
        """生成优化建议"""
        success_rate = successful / total * 100 if total > 0 else 0
        
        recommendations = []
        
        if success_rate < 90:
            recommendations.append("❌ 成功率偏低，需要检查AI服务稳定性")
        
        if avg_time > 10:
            recommendations.append("⚠️ 响应时间偏长，建议优化AI参数或升级硬件")
        elif avg_time > 5:
            recommendations.append("⚠️ 响应时间中等，可考虑进一步优化")
        else:
            recommendations.append("✅ 响应时间优秀")
        
        if not recommendations:
            recommendations.append("✅ 系统表现良好，无需调整")
        
        return "; ".join(recommendations)
    
    def generate_report(self, analysis_results: Dict[str, Any]) -> str:
        """生成测试报告"""
        
        report = [
            "=" * 60,
            "YOGA AI 压力测试报告",
            f"生成时间: {analysis_results['timestamp']}",
            f"测试类型: {analysis_results['test_type']}",
            "=" * 60,
            "",
            "📊 性能统计",
            f"总请求数: {analysis_results['total_requests']}",
            f"成功请求: {analysis_results['successful_requests']}",
            f"失败请求: {analysis_results['failed_requests']}",
            f"成功率: {analysis_results['success_rate']:.1f}%",
            "",
            "⏱️ 响应时间",
            f"平均响应时间: {analysis_results['avg_response_time_sec']:.2f}秒",
            f"最大响应时间: {analysis_results['max_response_time_sec']:.2f}秒",
            f"最小响应时间: {analysis_results['min_response_time_sec']:.2f}秒",
            f"预期时间符合率: {analysis_results['expected_time_compliance_rate']:.1f}%",
            "",
            "🎯 质量评估",
            f"平均质量分数: {analysis_results['avg_quality_score']:.1f}/100",
            f"格式符合率: {analysis_results['format_compliance_rate']:.1f}%",
            "",
            "💡 优化建议",
            analysis_results['recommendation'],
            "",
            "🚀 系统评估",
        ]
        
        # 系统评估
        if analysis_results['success_rate'] >= 95 and analysis_results['avg_response_time_sec'] <= 8:
            report.append("✅ 系统表现优秀，适合实盘交易")
        elif analysis_results['success_rate'] >= 90 and analysis_results['avg_response_time_sec'] <= 10:
            report.append("⚠️ 系统表现良好，建议监控运行")
        else:
            report.append("❌ 系统表现不佳，需要优化")
        
        report.extend([
            "",
            "🔧 下一步行动",
            "1. 根据建议优化系统参数",
            "2. 进行更长时间的压力测试",
            "3. 准备周一开盘实战",
            "",
            "=" * 60,
            "报告结束",
            "=" * 60
        ])
        
        return "\n".join(report)
    
    def run_full_stress_test(self):
        """运行完整压力测试"""
        print("🚀 YOGA AI 完整压力测试")
        print("=" * 60)
        
        all_results = []
        
        # 1. 单请求测试
        print("\n1. 单请求测试...")
        single_results = []
        for test_case in self.test_cases:
            result = self.test_single_request(test_case)
            single_results.append(result)
            print(f"  {test_case['name']}: {result['status']} ({result['response_time']:.2f}秒)")
        
        single_analysis = self.analyze_results(single_results, "单请求测试")
        all_results.append(single_analysis)
        
        # 2. 并发测试
        print("\n2. 并发测试（5个并发请求）...")
        concurrent_results = self.test_concurrent_requests(5)
        concurrent_analysis = self.analyze_results(concurrent_results, "并发测试")
        all_results.append(concurrent_analysis)
        
        # 3. 耐力测试（缩短为2分钟，避免时间过长）
        print("\n3. 耐力测试（2分钟）...")
        endurance_results = self.test_endurance(2)
        endurance_analysis = self.analyze_results(endurance_results, "耐力测试")
        all_results.append(endurance_analysis)
        
        # 生成综合报告
        print("\n📊 生成综合报告...")
        
        # 保存所有结果
        result_file = os.path.join(self.results_dir, f"stress_test_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
        with open(result_file, 'w', encoding='utf-8') as f:
            json.dump({
                "test_cases": self.test_cases,
                "single_test": single_analysis,
                "concurrent_test": concurrent_analysis,
                "endurance_test": endurance_analysis,
                "all_results": all_results
            }, f, ensure_ascii=False, indent=2)
        
        print(f"✅ 测试结果已保存: {result_file}")
        
        # 生成并显示报告
        report = self.generate_report(all_results[0])  # 使用单请求测试的报告
        print("\n" + report)
        
        # 保存报告
        report_file = os.path.join(self.results_dir, "stress_test_report.txt")
        with open(report_file, 'w', encoding='utf-8') as f:
            f.write(report)
        
        print(f"✅ 报告已保存: {report_file}")
        print("\n" + "=" * 60)
        print("🎯 压力测试完成！")
        print("=" * 60)

# 主函数
if __name__ == "__main__":
    stress_test = YogaAIStressTest()
    stress_test.run_full_stress_test()