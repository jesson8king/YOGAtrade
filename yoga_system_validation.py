#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA系统验证脚本
检查所有组件是否就绪
"""

import os
import sys
import json
import subprocess
from datetime import datetime

def check_ollama():
    """检查Ollama服务"""
    print("🔍 检查Ollama服务...")
    try:
        result = subprocess.run(["ollama", "list"], 
                              capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            print("  ✅ Ollama服务正常")
            print(f"  模型列表:\n{result.stdout}")
            return True
        else:
            print(f"  ❌ Ollama服务异常: {result.stderr}")
            return False
    except Exception as e:
        print(f"  ❌ Ollama检查失败: {e}")
        return False

def check_ai_model():
    """检查AI模型"""
    print("🔍 检查AI模型...")
    try:
        # 检查yoga-llama模型
        result = subprocess.run(["ollama", "run", "yoga-llama", "你好"], 
                              capture_output=True, text=True, timeout=15)
        if result.returncode == 0 and len(result.stdout.strip()) > 0:
            print("  ✅ yoga-llama模型正常")
            return True
        else:
            print(f"  ❌ yoga-llama模型异常")
            return False
    except Exception as e:
        print(f"  ❌ AI模型检查失败: {e}")
        return False

def check_python_environment():
    """检查Python环境"""
    print("🔍 检查Python环境...")
    try:
        import yoga_ai_integration
        print("  ✅ Python环境正常")
        return True
    except Exception as e:
        print(f"  ❌ Python环境异常: {e}")
        return False

def check_system_files():
    """检查系统文件"""
    print("🔍 检查系统文件...")
    required_files = [
        "yoga_ai_integration.py",
        "yoga_prediction_system.py",
        "yoga_ai_backtest.py",
        "yoga_ai_stress_test.py",
        "jaeger_live_sentry.py"
    ]
    
    all_ok = True
    for file in required_files:
        if os.path.exists(os.path.join(".", file)):
            print(f"  ✅ {file}")
        else:
            print(f"  ❌ {file} (缺失)")
            all_ok = False
    
    return all_ok

def check_integration():
    """检查集成状态"""
    print("🔍 检查集成状态...")
    try:
        # 检查jaeger_live_sentry.py是否已集成AI
        with open("jaeger_live_sentry.py", 'r', encoding='utf-8') as f:
            content = f.read()
        
        if "yoga_ai_integration" in content and "call_yoga_ai" in content:
            print("  ✅ AI集成正常")
            return True
        else:
            print("  ❌ AI集成异常")
            return False
    except Exception as e:
        print(f"  ❌ 集成检查失败: {e}")
        return False

def generate_validation_report(results):
    """生成验证报告"""
    report = [
        "=" * 60,
        "YOGA系统验证报告",
        f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 60,
        "",
        "📊 验证结果汇总",
        f"Ollama服务: {'✅ 正常' if results['ollama'] else '❌ 异常'}",
        f"AI模型: {'✅ 正常' if results['ai_model'] else '❌ 异常'}",
        f"Python环境: {'✅ 正常' if results['python_env'] else '❌ 异常'}",
        f"系统文件: {'✅ 完整' if results['system_files'] else '❌ 缺失'}",
        f"集成状态: {'✅ 正常' if results['integration'] else '❌ 异常'}",
        "",
        "🎯 总体评估",
    ]
    
    # 计算通过率
    passed = sum(1 for r in results.values() if r)
    total = len(results)
    pass_rate = passed / total * 100
    
    if pass_rate == 100:
        report.append("✅ 系统完全就绪，可以开始实盘交易")
    elif pass_rate >= 80:
        report.append("⚠️ 系统基本就绪，建议修复部分问题")
    else:
        report.append("❌ 系统存在严重问题，需要修复")
    
    report.append(f"通过率: {pass_rate:.1f}% ({passed}/{total})")
    
    report.extend([
        "",
        "🔧 建议行动",
        "1. 根据验证结果修复问题",
        "2. 重新运行验证脚本",
        "3. 准备周一开盘",
        "",
        "=" * 60,
        "报告结束",
        "=" * 60
    ])
    
    return "\n".join(report)

def main():
    """主函数"""
    print("🚀 YOGA系统验证")
    print("=" * 60)
    
    results = {
        "ollama": check_ollama(),
        "ai_model": check_ai_model(),
        "python_env": check_python_environment(),
        "system_files": check_system_files(),
        "integration": check_integration()
    }
    
    print("\n📊 生成验证报告...")
    report = generate_validation_report(results)
    print("\n" + report)
    
    # 保存报告
    report_file = "system_validation_report.txt"
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(report)
    
    print(f"✅ 报告已保存: {report_file}")
    print("\n" + "=" * 60)
    print("🎯 系统验证完成！")
    print("=" * 60)
    
    # 返回总体结果
    passed = sum(1 for r in results.values() if r)
    return passed == len(results)

if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
