#!/usr/bin/env python3
"""
YOGA V21 — Overseer 策略总监 (P3: Overseer-Hunter 层级架构)

来源: kaminocorp/hermes-alpha
定位: 系统的灵魂与执行层级框架的上层。

角色定义:
  - Overseer (策略总监): 负责高维分析。不直接碰钱。
    * 分析大盘环境 + 评估 Hunter 历史盈亏
    * 为 Hunter 重写/分发量化策略代码 (SKILL.md / AGENTS.md)
    * 以 Creator 身份向 Hunter 下达指令

  - Hunter (实盘猎人): 绝对无情的执行层。
    * 严格4步纪律: 侦察→分析→验证→执行
    * 死锁最大 2% 回撤
    * 无权修改自己的规则

用法:
    from yoga_overseer import Overseer
    overseer = Overseer()
    
    # 1. 评估 Hunter 历史表现
    assessment = overseer.assess_hunter_performance()
    
    # 2. 基于表现调整策略参数
    if assessment["needs_adjustment"]:
        overseer.rewrite_strategy("ai_focus", assessment["recommendations"])
    
    # 3. 派发策略给 Hunter
    overseer.dispatch_to_hunter("ai_focus")
"""

import json
import os
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

# ── 路径配置 ─────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRACK_DIR = os.path.join(BASE_DIR, 'track')
STRATEGIES_DIR = os.path.join(os.path.dirname(BASE_DIR), 'strategies')
LOG_DIR = os.path.join(BASE_DIR, 'logs')
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger('Overseer')
logger.setLevel(logging.INFO)
_fh = logging.FileHandler(os.path.join(LOG_DIR, 'overseer.log'), encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logger.addHandler(_fh)


class Overseer:
    """策略总监 — 不碰钱，只管策略

    职责边界:
      ✅ 分析大盘环境和历史数据
      ✅ 评估 Hunter 的历史盈亏表现
      ✅ 重写策略参数 (AGENTS.md)
      ✅ 派发策略指令给 Hunter
      ❌ 不执行任何交易操作
      ❌ 不直接读取实时行情
      ❌ 不修改 SOUL.md (只有 Creator/Operator 可以)
    """

    # 策略名称到目录的映射
    STRATEGY_MAP = {
        "ai_focus":       "ai_focus",
        "trend_rider":    "trend_rider",
        "catalyst":       "catalyst",
        "dragon_return":  "dragon_return",
        "hunter":         "hunter",
        "narrative":      "narrative_mining",
    }

    def __init__(self, track_dir=None, strategies_dir=None):
        self.track_dir = track_dir or TRACK_DIR
        self.strategies_dir = strategies_dir or STRATEGIES_DIR

    def assess_hunter_performance(self, days: int = 7) -> dict:
        """评估 Hunter 最近 N 天的表现

        Returns:
            {
                "period": "7天",
                "total_trades": int,
                "win_rate": float,
                "avg_return": float,
                "max_drawdown": float,
                "best_strategy": str,
                "worst_strategy": str,
                "needs_adjustment": bool,
                "recommendations": [str],
            }
        """
        # 读取策略权重和回测数据
        weights_file = os.path.join(self.track_dir, 'strategy_weights.json')
        signal_dir = os.path.join(self.track_dir, 'signal_tracking')

        assessment = {
            "period": f"{days}天",
            "total_trades": 0,
            "win_rate": 0.0,
            "avg_return": 0.0,
            "max_drawdown": 0.0,
            "best_strategy": "unknown",
            "worst_strategy": "unknown",
            "needs_adjustment": False,
            "recommendations": [],
        }

        # 读取策略权重
        if os.path.exists(weights_file):
            try:
                with open(weights_file, 'r', encoding='utf-8') as f:
                    weights = json.load(f)
                assessment["current_weights"] = weights
            except (json.JSONDecodeError, IOError):
                pass

        # 读取最近的 pick 结果
        pick_data = self._collect_recent_picks(days)
        if pick_data:
            buys = [p for p in pick_data if p.get("action") == "BUY"]
            assessment["total_trades"] = len(buys)
            if buys:
                hits = [p for p in buys if p.get("hit")]
                assessment["win_rate"] = len(hits) / len(buys) if buys else 0
                returns = [p.get("max_return", 0) or 0 for p in buys if "max_return" in p]
                assessment["avg_return"] = sum(returns) / len(returns) if returns else 0

        # 判断是否需要调整
        if assessment["win_rate"] < 0.4 and assessment["total_trades"] >= 5:
            assessment["needs_adjustment"] = True
            assessment["recommendations"].append("胜率低于40%，建议收紧选股条件")
        if assessment["avg_return"] < 0.02:
            assessment["recommendations"].append("平均收益偏低，建议提高入场门槛")

        logger.info(f"📊 Hunter 表现评估: 胜率={assessment['win_rate']:.1%}, "
                    f"交易数={assessment['total_trades']}, 需调整={assessment['needs_adjustment']}")
        return assessment

    def _collect_recent_picks(self, days: int) -> list:
        """收集最近 N 天的选股结果"""
        picks = []
        for i in range(days):
            date = (datetime.now() - timedelta(days=i)).strftime('%Y%m%d')
            pick_file = os.path.join(self.track_dir, f'pick_{date}.json')
            if os.path.exists(pick_file):
                try:
                    with open(pick_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    result = (data.get("result") or {}).get("picks", [])
                    if isinstance(result, list):
                        picks.extend(result)
                except (json.JSONDecodeError, IOError, AttributeError):
                    continue
        return picks

    def rewrite_strategy(self, strategy_name: str, params: dict) -> bool:
        """重写策略的 AGENTS.md 参数

        这是 Overseer 的核心能力：根据回测数据调整策略参数。
        """
        strategy_key = self.STRATEGY_MAP.get(strategy_name, strategy_name)
        strategy_dir = os.path.join(self.strategies_dir, strategy_key)
        os.makedirs(strategy_dir, exist_ok=True)

        agents_file = os.path.join(strategy_dir, 'AGENTS.md')

        # 生成策略文件
        content = self._generate_agents_md(strategy_name, params)

        with open(agents_file, 'w', encoding='utf-8') as f:
            f.write(content)

        logger.info(f"📝 策略重写: {strategy_name} → {agents_file}")
        return True

    def _generate_agents_md(self, name: str, params: dict) -> str:
        """生成策略专属 AGENTS.md"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        risk = params.get("risk_params", {})

        return f"""# {name} 策略规则
> 由 Overseer 于 {now} 自动生成，Hunter 必须严格遵守。

## 风控参数
- 最大回撤: {risk.get('max_drawdown', '2%')}
- 止盈目标: {risk.get('take_profit', '5%')}
- 单股仓位上限: {risk.get('position_limit', '30%')}
- 持有周期: {risk.get('holding_period', 'T+1 到 T+2')}

## 入场条件
{self._format_conditions(params.get('entry_conditions', ['由回测数据驱动']))}

## 出场条件
{self._format_conditions(params.get('exit_conditions', ['触及止盈止损线立即执行']))}

## 版本历史
- {now}: Overseer 基于最近表现自动调整
"""

    def _format_conditions(self, conditions: list) -> str:
        return '\n'.join(f"- {c}" for c in conditions)

    def dispatch_to_hunter(self, strategy_name: str) -> dict:
        """向 Hunter 派发策略执行指令"""
        strategy_key = self.STRATEGY_MAP.get(strategy_name, strategy_name)
        agents_file = os.path.join(self.strategies_dir, strategy_key, 'AGENTS.md')

        if not os.path.exists(agents_file):
            logger.warning(f"⚠️ 策略文件不存在: {agents_file}")
            return {"dispatched": False, "reason": "策略文件不存在"}

        dispatch = {
            "dispatched": True,
            "strategy": strategy_name,
            "agents_file": agents_file,
            "dispatched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        # 记录派发日志
        dispatch_log = os.path.join(self.track_dir, 'overseer_dispatch.jsonl')
        with open(dispatch_log, 'a', encoding='utf-8') as f:
            f.write(json.dumps(dispatch, ensure_ascii=False) + '\n')

        logger.info(f"📤 策略派发: {strategy_name} → Hunter")
        return dispatch

    def create_default_strategies(self):
        """初始化默认策略目录结构"""
        defaults = {
            "ai_focus": {
                "risk_params": {"max_drawdown": "2%", "take_profit": "5%", "position_limit": "30%"},
                "entry_conditions": [
                    "多因子共振评分 ≥ 75",
                    "板块处于上升趋势",
                    "量比 > 1.5",
                    "主力资金净流入",
                ],
                "exit_conditions": [
                    "收益达到 3-5% 止盈",
                    "回撤 ≥ 2% 止损",
                    "T+2 收盘前强制清仓",
                ],
            },
            "trend_rider": {
                "risk_params": {"max_drawdown": "2%", "take_profit": "5%", "position_limit": "25%"},
                "entry_conditions": [
                    "5日均线上穿10日均线",
                    "成交量放大 50% 以上",
                    "MACD 金叉确认",
                ],
                "exit_conditions": [
                    "跌破5日均线止损",
                    "缩量滞涨止盈",
                ],
            },
            "catalyst": {
                "risk_params": {"max_drawdown": "2%", "take_profit": "8%", "position_limit": "20%"},
                "entry_conditions": [
                    "热门板块龙头回调企稳",
                    "消息面有明确催化剂",
                    "估值处于历史低位",
                ],
                "exit_conditions": [
                    "催化剂兑现后离场",
                    "板块整体走弱止损",
                ],
            },
        }

        # 创建共享风控参数
        shared_dir = os.path.join(self.strategies_dir, '_shared')
        os.makedirs(shared_dir, exist_ok=True)
        with open(os.path.join(shared_dir, 'risk_params.json'), 'w', encoding='utf-8') as f:
            json.dump({
                "global_max_drawdown": 0.05,
                "global_max_position": 0.30,
                "forced_exit_t2": True,
            }, f, ensure_ascii=False, indent=2)

        for name, params in defaults.items():
            self.rewrite_strategy(name, params)

        logger.info(f"📁 默认策略目录已创建: {self.strategies_dir}")
        return True


# ── CLI 入口 ─────────────────────────────────────────
if __name__ == "__main__":
    import sys

    overseer = Overseer()

    if len(sys.argv) > 1 and sys.argv[1] == "init":
        overseer.create_default_strategies()
        print("✅ 策略目录已初始化")
    elif len(sys.argv) > 1 and sys.argv[1] == "assess":
        result = overseer.assess_hunter_performance()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("用法:")
        print("  python3 yoga_overseer.py init     # 初始化策略目录")
        print("  python3 yoga_overseer.py assess    # 评估 Hunter 表现")
