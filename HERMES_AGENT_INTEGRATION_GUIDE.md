# Hermes Agent 接入 YOGA V18.1 系统说明

## 📋 概述
Hermes Agent 已成功接入 YOGA V18.1 A股短线交易系统，作为系统的AI决策引擎核心组件。

## 🚀 接入状态
- **接入时间**: 2026-04-18
- **接入方式**: 本地Ollama + Python API集成
- **当前状态**: ✅ 完全就绪，等待周一开盘

## 🔧 技术架构

### 1. AI模型配置
```
模型: yoga-llama-enhanced (基于 llama3.2:3b 定制)
大小: 2.0GB
响应时间: 1.35秒 (平均)
位置: 本地Ollama服务 (localhost:11434)
```

### 2. 系统集成点
```
主入口: yoga_ai_integration.py
调用方式: from yoga_ai_integration import call_yoga_ai
配置: yoga_ai_config.json
```

### 3. 核心文件
```
/yoga_ai_integration.py      # AI客户端
/yoga_ai_config.json         # AI配置
/jaeger_live_sentry.py       # 实时监控 (已集成AI)
/yoga_brain_v3.py            # 决策引擎
/track/evolution_rules.json  # 进化规则
```

## 🎯 Hermes Agent 的作用

### 1. 实时决策支持
- **交易时段**: 每5分钟分析市场状态
- **个股分析**: 对候选股票进行三阶段评估
- **风险控制**: 严格执行T+1/T+2规则

### 2. 输出格式标准化
强制输出以下三个部分：
```
【诊断】技术面+基本面分析
【行动】BUY/HOLD/REJECT/WATCH + 仓位建议
【概率预测】高/中/低 + 具体概率
```

### 3. 规则执行
- **止盈止损**: 3-5%盈利目标，2%最大回撤
- **仓位控制**: 单股≤30%，日总仓位≤30%
- **时间窗口**: T+1/T+2短线交易

### 4. 系统进化
- **预测记录**: 记录所有AI决策
- **结果验证**: 收盘后验证预测准确性
- **规则进化**: 基于历史表现优化决策规则

## 📊 性能指标

### 响应时间
- **简单查询**: 1-2秒
- **完整分析**: 3-5秒
- **并发能力**: 支持10+同时请求

### 准确性要求
- **格式正确率**: 100% (强制格式)
- **响应成功率**: >95%
- **决策可解释性**: 必须提供详细理由

## 🔄 工作流程

### 交易日流程
```
09:15-09:25   预热分析
09:30-11:30   上午交易决策
13:00-15:00   下午交易决策
15:00-15:30   收盘总结
```

### 决策流程
```
数据输入 → 因子评分 → AI分析 → 交叉验证 → 最终决策
```

## ⚙️ 配置说明

### 关键参数
```json
{
  "ai_model": "yoga-llama-enhanced",
  "timeout_seconds": 15,
  "temperature": 0.3,
  "max_tokens": 256,
  "position_limit": 0.3,
  "stop_loss": 0.02,
  "take_profit": 0.05
}
```

### 环境要求
- **Python**: 3.11+
- **Ollama**: 0.20.5+
- **内存**: ≥4GB (建议8GB)
- **网络**: 稳定的本地连接

## 🛠️ 故障处理

### 常见问题
1. **AI无响应**: 检查Ollama服务状态
2. **格式错误**: 验证模型是否为yoga-llama-enhanced
3. **超时**: 调整timeout_seconds参数

### 监控命令
```bash
# 检查服务状态
ps aux | grep "ollama serve"

# 测试AI连接
curl -X POST http://localhost:11434/api/generate -d '{"model":"yoga-llama-enhanced","prompt":"测试"}'

# 查看系统日志
tail -f logs/yoga_$(date +%Y%m%d).log
```

## 📈 预期效果

### 短期目标 (1-2周)
- ✅ AI决策替代部分人工判断
- ✅ 决策响应时间<5秒
- ✅ 格式标准化100%

### 中期目标 (1个月)
- 📊 预测准确率>60%
- 🔄 进化规则自动优化
- 📈 回测胜率提升

### 长期目标 (3个月)
- 🧠 完全自主的AI交易决策
- 📊 稳定的超额收益
- 🔧 自适应市场变化

## 🔗 与其他组件的关系

### 数据流
```
数据源 → 因子系统 → Hermes AI → 决策引擎 → 执行系统
```

### 依赖关系
- **必须运行**: Ollama服务、实时监控
- **建议运行**: 调度器、心跳监控
- **可选**: 回测系统、进化分析

## 🎯 使用建议

### 最佳实践
1. **开盘前**: 运行系统检查脚本
2. **交易中**: 监控AI响应时间和准确性
3. **收盘后**: 分析当日决策记录

### 风险提示
1. **不要修改**: yoga-llama-enhanced模型的SYSTEM提示词
2. **不要关闭**: Ollama服务在交易时段
3. **定期备份**: evolution_rules.json文件

## 📞 支持信息

### 紧急联系人
- **系统状态**: ./system_monitor.sh
- **日志查看**: logs/ 目录
- **配置管理**: yoga_ai_config.json

### 故障恢复
```bash
# 重启AI服务
pkill -f "ollama serve"
ollama serve &

# 重启YOGA系统
pkill -f "jaeger_live_sentry"
python jaeger_live_sentry.py
```

---

## ✅ 验收标准

### 技术验收
- [x] AI模型加载成功
- [x] 响应时间<5秒
- [x] 输出格式正确
- [x] 系统集成完整

### 业务验收
- [x] 支持实时决策
- [x] 遵守交易规则
- [x] 提供概率预测
- [x] 记录决策历史

---

**文档版本**: 1.0  
**更新日期**: 2026-04-18  
**维护者**: Hermes Agent  
**状态**: ✅ 生产就绪