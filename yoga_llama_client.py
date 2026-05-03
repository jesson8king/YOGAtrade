#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YOGA-Llama 客户端模板
等待llama3.2:3b模型下载完成后使用
"""

import subprocess
import json
import time

class YogaLlamaClient:
    """YOGA交易助手 - 基于llama3.2:3b"""
    
    def __init__(self, model: str = "llama3.2:3b"):
        self.model = model
        self.base_url = "http://localhost:11434"
    
    def analyze(self, stock_info: dict) -> dict:
        """分析股票"""
        prompt = self._build_prompt(stock_info)
        return self._call_api(prompt)
    
    def _build_prompt(self, stock_info: dict) -> str:
        """构建prompt"""
        return f"""【系统指令】
你是yoga，胜率90%的A股短线交易之神。
核心策略：低吸不追高，T+1/T+2出3%+，严格止损2%。

【股票数据】
名称：{stock_info.get('name', '未知')}
现价：{stock_info.get('price', 0)}元
涨跌：{stock_info.get('change_pct', 0)}%
量比：{stock_info.get('volume_ratio', 1)}
支撑：{stock_info.get('support', 0)}元
压力：{stock_info.get('resistance', 0)}元
资金：{stock_info.get('fund_flow', 0)}万

【输出格式】
请严格按以下格式分析：
【诊断】技术面、资金面、情绪面分析
【行动】明确操作：买入/持有/止损/观望
【概率预测】成功率：高(>70%)/中(40-70%)/低(<40%)

请分析："""
    
    def _call_api(self, prompt: str, timeout: int = 10) -> dict:
        """调用API"""
        start = time.time()
        
        cmd = [
            "curl", "-s", "-X", "POST",
            f"{self.base_url}/api/generate",
            "-H", "Content-Type: application/json",
            "-d", json.dumps({
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": 0.3,
                    "top_p": 0.9,
                    "num_predict": 256
                }
            }),
            "--max-time", str(timeout)
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout+5)
            elapsed = time.time() - start
            
            if result.returncode == 0:
                try:
                    data = json.loads(result.stdout)
                    response = data.get("response", "")
                    
                    if response:
                        parsed = self._parse_response(response)
                        return {
                            "success": True,
                            "response": response,
                            "parsed": parsed,
                            "time_sec": round(elapsed, 2),
                            "eval_count": data.get("eval_count", 0)
                        }
                    else:
                        return {
                            "success": False,
                            "error": "空响应",
                            "time_sec": round(elapsed, 2)
                        }
                except json.JSONDecodeError:
                    return {
                        "success": False,
                        "error": "JSON解析失败",
                        "time_sec": round(elapsed, 2)
                    }
            else:
                return {
                    "success": False,
                    "error": f"API失败: {result.stderr[:100]}",
                    "time_sec": round(elapsed, 2)
                }
                
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": f"超时({timeout}s)",
                "time_sec": timeout
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "time_sec": round(time.time() - start, 2)
            }
    
    def _parse_response(self, text: str) -> dict:
        """解析响应"""
        sections = {"诊断": "", "行动": "", "概率预测": ""}
        current = None
        
        for line in text.split('\n'):
            line = line.strip()
            if not line:
                continue
            
            if "【诊断】" in line:
                current = "诊断"
                line = line.replace("【诊断】", "")
            elif "【行动】" in line:
                current = "行动"
                line = line.replace("【行动】", "")
            elif "【概率预测】" in line:
                current = "概率预测"
                line = line.replace("【概率预测】", "")
            
            if current and line:
                sections[current] += line + "\n"
        
        return sections

def test_client():
    """测试客户端"""
    print("🧪 YOGA-Llama客户端测试")
    print("=" * 60)
    
    client = YogaLlamaClient()
    
    # 测试数据
    test_stock = {
        "name": "通光线缆",
        "price": 19.28,
        "change_pct": 2.15,
        "volume_ratio": 3.2,
        "support": 18.92,
        "resistance": 19.65,
        "fund_flow": 5800
    }
    
    print(f"📊 测试股票: {test_stock['name']}")
    result = client.analyze(test_stock)
    
    if result["success"]:
        print(f"✅ 分析成功 ({result['time_sec']}秒)")
        
        parsed = result["parsed"]
        for section, content in parsed.items():
            if content.strip():
                print(f"\n【{section}】")
                print(content.strip())
    else:
        print(f"❌ 分析失败: {result['error']}")
    
    print("\n" + "=" * 60)

if __name__ == "__main__":
    # 等待模型下载完成后再测试
    print("⏳ 等待llama3.2:3b模型下载...")
    print("下载命令: ollama pull llama3.2:3b")
    print("下载完成后运行: python yoga_llama_client.py")
    
    # 这里可以添加自动检测模型是否就绪的逻辑
    # 暂时先显示提示信息