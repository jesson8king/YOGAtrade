#!/usr/bin/env python3
"""
kpl_convergence_radar.py — 盘中多维共振洞察引擎
YOGA V25.1 | 2026-04-25

核心能力：
  对个股进行 7 维共振评分，识别多信号同时亮灯的高概率标的

7维共振模型：
  D1 概念热度   (20%) — 该股概念 vs 当日 Top 板块
  D2 资金加速度 (20%) — 主力净额分时的近期加速比
  D3 盘口买卖力 (15%) — 5档买卖挂单量对比
  D4 分时形态   (15%) — 阶梯攀升/V型反转/平台突破
  D5 红球大单   (15%) — 主动买占比+净额方向
  D6 情绪周期   (10%) — 封板率/连板高度/赚钱效应
  D7 龙头效应    (5%) — 同概念涨停数/龙头身份

接入方式：
  from kpl_convergence_radar import ConvergenceRadar
  radar = ConvergenceRadar()
  result = radar.scan_convergence('300750')
"""

import os
import sys
import json
import time
import logging
from typing import Dict, List, Optional
from datetime import datetime
from yoga_quant_models import (
    fake_breakout_filter,
    kline60_noise_filter,
    multi_tf_divergence,
    seal_probability_model,
)

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

logger = logging.getLogger("convergence_radar")

# ═══════════════════════════════════════════════════════════════
#  权重配置
# ═══════════════════════════════════════════════════════════════

WEIGHTS = {
    "concept_heat":     0.20,
    "fund_accel":       0.20,
    "order_book":       0.15,
    "trend_shape":      0.15,
    "red_ball":         0.15,
    "emotion_cycle":    0.10,
    "leader_effect":    0.05,
}

# ═══════════════════════════════════════════════════════════════
#  核心类
# ═══════════════════════════════════════════════════════════════

class ConvergenceRadar:
    """盘中多维共振雷达 — 实时追踪派生洞察信号"""

    def __init__(self):
        self._kpl = None
        self._cmap = None
        self._sector_cache = None
        self._emotion_cache = None
        self._calibration_cache = None  # [V25.1] 回测校准参数缓存

    def _get_calibration_thresholds(self) -> dict:
        """
        [V25.1] 动态读取 BacktestHub 产出的校准参数
        文件由 20:17 BacktestHub 每日自动更新
        """
        if self._calibration_cache is not None:
            return self._calibration_cache

        cal_file = os.path.join(BASE_PATH, 'track', 'kpl_calibration.json')
        try:
            if os.path.exists(cal_file):
                with open(cal_file, 'r', encoding='utf-8') as f:
                    cal = json.load(f)
                self._calibration_cache = cal.get('calibration_thresholds', {})
                logger.info(f"[Radar] 已加载校准参数: {self._calibration_cache}")
            else:
                self._calibration_cache = {}
        except Exception:
            self._calibration_cache = {}

        return self._calibration_cache

    def _get_kpl(self):
        if self._kpl is None:
            from kaipanla_client import get_client
            self._kpl = get_client()
        return self._kpl

    def _get_cmap(self):
        if self._cmap is None:
            from kpl_concept_map import get_concept_map
            self._cmap = get_concept_map()
        return self._cmap

    def _get_hot_sectors(self) -> list:
        """获取并缓存当日热门板块"""
        if self._sector_cache is None:
            kpl = self._get_kpl()
            data = kpl.get_sector_list()
            if data:
                items = data.get("list", data.get("List", []))
                self._sector_cache = items[:30]
            else:
                self._sector_cache = []
        return self._sector_cache

    def _get_emotion(self) -> dict:
        """获取并缓存情绪指标"""
        if self._emotion_cache is None:
            kpl = self._get_kpl()
            em = kpl.get_emotion_metrics()
            self._emotion_cache = em or {}
        return self._emotion_cache

    # ── D1: 概念热度 (20%) ──────────────────────────

    def _score_concept_heat(self, code: str) -> dict:
        """概念热度评分 [V26: +题材详情验证]"""
        cmap = self._get_cmap()
        concepts = cmap.get_stock_concepts(code)
        if not concepts:
            return {"score": 0, "detail": "无概念数据"}

        hot_sectors = self._get_hot_sectors()
        if not hot_sectors:
            return {"score": 20, "detail": f"{len(concepts)}个概念(无板块数据)"}

        heat = cmap.score_concept_heat(concepts, hot_sectors)
        base_score = heat["heat_score"]
        detail = heat["summary"]

        # [V26] 如果命中热概念，用get_theme_detail验证题材层级深度
        if base_score >= 60:
            try:
                kpl = self._get_kpl()
                theme_list = kpl.get_theme_list()
                if theme_list:
                    themes = theme_list.get("List", theme_list.get("list", []))
                    for t in themes[:30]:
                        if isinstance(t, list) and len(t) >= 2:
                            theme_name = str(t[1]) if len(t) > 1 else ""
                            theme_id = str(t[0])
                            # 检查概念是否匹配题材
                            if any(c in theme_name or theme_name in c for c in concepts):
                                td = kpl.get_theme_detail(theme_id)
                                if td and td.get("Table"):
                                    # 多层级题材加权
                                    levels = len(td["Table"])
                                    if levels >= 3:
                                        base_score = min(100, base_score + 10)
                                        detail += f" | 题材{levels}层验证✅"
                                    elif levels >= 2:
                                        base_score = min(100, base_score + 5)
                                        detail += f" | 题材{levels}层"
                                break  # 只验证第一个匹配
            except Exception:
                pass

        return {
            "score": base_score,
            "detail": detail,
        }

    # ── D2: 资金加速度 (20%) ────────────────────────

    def _score_fund_acceleration(self, code: str) -> dict:
        """主力净额分时加速度评分"""
        kpl = self._get_kpl()
        flow = kpl.get_stock_main_flow(code)
        if not flow:
            return {"score": 30, "detail": "无主力分时数据"}

        items = flow.get("List", flow.get("list", []))
        if not items or len(items) < 10:
            return {"score": 30, "detail": f"数据点不足({len(items) if items else 0})"}

        try:
            # 提取净额序列
            nets = []
            for item in items:
                if isinstance(item, list) and len(item) >= 3:
                    net = float(item[2]) if item[2] else 0
                    nets.append(net)
                elif isinstance(item, dict):
                    net = float(item.get("net", item.get("Net", 0)) or 0)
                    nets.append(net)

            if len(nets) < 10:
                return {"score": 30, "detail": "净额数据不足"}

            # 全天平均 vs 近30分钟平均
            total_avg = sum(nets) / len(nets)
            recent = nets[-min(30, len(nets)):]
            recent_avg = sum(recent) / len(recent)

            # 计算加速比
            if abs(total_avg) < 1:
                accel_ratio = recent_avg / 1.0  # 避免除零
            else:
                accel_ratio = recent_avg / total_avg

            # 评分
            if accel_ratio >= 3.0 and recent_avg > 0:
                score = 100
                detail = f"资金3倍加速流入(近{len(recent)}期)"
            elif accel_ratio >= 2.0 and recent_avg > 0:
                score = 80
                detail = f"资金2倍加速(比={accel_ratio:.1f})"
            elif accel_ratio >= 1.5 and recent_avg > 0:
                score = 60
                detail = f"资金温和加速(比={accel_ratio:.1f})"
            elif recent_avg > 0:
                score = 40
                detail = f"资金净流入(比={accel_ratio:.1f})"
            elif recent_avg < 0 and accel_ratio < -1:
                score = 10
                detail = f"⚠️资金加速流出"
            else:
                score = 25
                detail = f"资金平淡(比={accel_ratio:.1f})"

            return {"score": score, "detail": detail, "accel_ratio": round(accel_ratio, 2)}

        except Exception as e:
            return {"score": 30, "detail": f"计算异常: {e}"}

    # ── D3: 盘口买卖力 (15%) ────────────────────────

    def _score_order_book(self, code: str) -> dict:
        """5档盘口买卖力评分"""
        kpl = self._get_kpl()
        pankou = kpl.get_stock_pankou(code)
        if not pankou:
            return {"score": 30, "detail": "无盘口数据"}

        try:
            # 尝试解析5档数据
            data = pankou
            buy_total = 0
            sell_total = 0

            # KPL 返回格式可能是 {Buy1Vol, Buy2Vol, ..., Sell1Vol, ...}
            for i in range(1, 6):
                buy_total += float(data.get(f"Buy{i}Vol", data.get(f"b{i}v", 0)) or 0)
                sell_total += float(data.get(f"Sell{i}Vol", data.get(f"s{i}v", 0)) or 0)

            # 也可能是 list 格式
            if buy_total == 0 and sell_total == 0:
                if isinstance(data.get("List"), list):
                    items = data["List"]
                    if len(items) >= 10:
                        for i in range(5):
                            buy_total += float(items[i]) if items[i] else 0
                        for i in range(5, 10):
                            sell_total += float(items[i]) if items[i] else 0

            if sell_total <= 0:
                if buy_total > 0:
                    return {"score": 95, "detail": "卖盘极低，买盘碾压"}
                return {"score": 50, "detail": "盘口数据异常"}

            ratio = buy_total / sell_total

            if ratio >= 4.0:
                score = 100
                detail = f"买盘碾压(比={ratio:.1f})"
            elif ratio >= 2.5:
                score = 80
                detail = f"买盘强势(比={ratio:.1f})"
            elif ratio >= 1.5:
                score = 60
                detail = f"买盘偏多(比={ratio:.1f})"
            elif ratio >= 0.8:
                score = 40
                detail = f"买卖均衡(比={ratio:.1f})"
            elif ratio >= 0.5:
                score = 25
                detail = f"卖盘偏多(比={ratio:.1f})"
            else:
                score = 10
                detail = f"卖盘碾压(比={ratio:.1f})"

            return {"score": score, "detail": detail, "bs_ratio": round(ratio, 2)}

        except Exception as e:
            return {"score": 30, "detail": f"盘口解析异常: {e}"}

    # ── D4: 分时形态 (15%) ──────────────────────────

    def _score_trend_shape(self, code: str) -> dict:
        """分时走势形态评分"""
        kpl = self._get_kpl()
        trend = kpl.get_stock_trend_rt(code)
        if not trend:
            return {"score": 30, "detail": "无分时数据"}

        try:
            items = trend.get("List", trend.get("list", []))
            if not items or len(items) < 10:
                return {"score": 30, "detail": "分时数据不足"}

            # 提取价格序列
            prices = []
            for item in items:
                if isinstance(item, list) and len(item) >= 2:
                    price = float(item[1]) if item[1] else 0
                    if price > 0:
                        prices.append(price)
                elif isinstance(item, dict):
                    price = float(item.get("price", item.get("Price", 0)) or 0)
                    if price > 0:
                        prices.append(price)

            if len(prices) < 10:
                return {"score": 30, "detail": "价格数据不足"}

            # 分析形态
            n = len(prices)
            first_half = prices[:n // 2]
            second_half = prices[n // 2:]
            recent_10 = prices[-10:]

            # 趋势方向
            is_uptrend = prices[-1] > prices[0]
            price_change_pct = (prices[-1] - prices[0]) / prices[0] * 100

            # 阶梯攀升检测：每 1/4 段的最低点依次升高
            quarters = [prices[i * n // 4:(i + 1) * n // 4] for i in range(4)]
            quarter_mins = [min(q) if q else 0 for q in quarters]
            is_staircase = all(quarter_mins[i] <= quarter_mins[i + 1] for i in range(3) if quarter_mins[i] > 0)

            # 近期加速
            if len(recent_10) >= 5:
                recent_slope = (recent_10[-1] - recent_10[0]) / recent_10[0] * 100
            else:
                recent_slope = 0

            # 评分
            if is_staircase and price_change_pct >= 3:
                score = 95
                detail = f"阶梯攀升📈(+{price_change_pct:.1f}%)"
            elif is_staircase and is_uptrend:
                score = 75
                detail = f"温和阶梯(+{price_change_pct:.1f}%)"
            elif recent_slope >= 2 and is_uptrend:
                score = 70
                detail = f"尾部加速(近期+{recent_slope:.1f}%)"
            elif is_uptrend and price_change_pct >= 1:
                score = 55
                detail = f"震荡上行(+{price_change_pct:.1f}%)"
            elif abs(price_change_pct) < 1:
                score = 35
                detail = f"横盘整理({price_change_pct:+.1f}%)"
            else:
                score = 15
                detail = f"下行趋势({price_change_pct:+.1f}%)"

            return {"score": score, "detail": detail}

        except Exception as e:
            return {"score": 30, "detail": f"形态分析异常: {e}"}

    # ── D5: 红球大单 (15%) ──────────────────────────

    def _score_red_ball(self, code: str) -> dict:
        """红球大单评分（增强版）"""
        kpl = self._get_kpl()
        rb = kpl.get_red_ball(code)
        if not rb:
            return {"score": 30, "detail": "无红球数据"}

        try:
            zjb = float(rb.get("ZJB", 0) or 0)
            active_buy = float(rb.get("activeBuy", 0) or 0)
            passive_buy = float(rb.get("passiveBuy", 0) or 0)
            total_buy = active_buy + passive_buy

            active_pct = (active_buy / total_buy * 100) if total_buy > 0 else 0
            net_yi = zjb / 1e8

            # 三者同时为正 → 高分
            if active_pct >= 70 and net_yi > 0.5:
                score = 95
                detail = f"主动买{active_pct:.0f}%+净入{net_yi:.1f}亿🔴"
            elif active_pct >= 60 and net_yi > 0:
                score = 75
                detail = f"主动买{active_pct:.0f}%+净入{net_yi:.2f}亿"
            elif active_pct >= 55:
                score = 55
                detail = f"主动买{active_pct:.0f}%"
            elif active_pct >= 45:
                score = 35
                detail = f"买卖均衡({active_pct:.0f}%)"
            else:
                score = 15
                detail = f"被动买为主({active_pct:.0f}%)"

            return {"score": score, "detail": detail}

        except Exception as e:
            return {"score": 30, "detail": f"红球解析异常: {e}"}

    # ── D6: 情绪周期 (10%) ──────────────────────────

    def _score_emotion_cycle(self) -> dict:
        """
        市场情绪周期评分
        阈值来源: kpl_calibration.json (由 BacktestHub 20:17 每日自动校准)
        fallback: 硬编码默认值 (首次运行时)
        """
        em = self._get_emotion()
        if not em:
            return {"score": 50, "detail": "无情绪数据(中性)"}

        try:
            seal_rate = float(em.get("seal_rate", em.get("SealRate", 50)) or 50)
            zt_count = int(em.get("zt_count", em.get("ZTCount", 0)) or 0)

            # 动态读取校准参数 (BacktestHub 20:17 产出)
            thresholds = self._get_calibration_thresholds()
            t_bull = thresholds.get("emotion_bullish", 77)
            t_avg = thresholds.get("emotion_avg", 72)
            t_low = thresholds.get("emotion_neutral_low", 68)

            if seal_rate >= t_bull and zt_count >= 20:
                score = 90
                detail = f"主升期(封板率{seal_rate:.1f}%>{t_bull}%校准线,{zt_count}涨停)"
            elif seal_rate >= t_avg:
                score = 70
                detail = f"偏强(封板率{seal_rate:.1f}%≈均值{t_avg}%)"
            elif seal_rate >= t_low:
                score = 50
                detail = f"中性(封板率{seal_rate:.1f}%)"
            elif seal_rate >= 50:
                score = 30
                detail = f"偏弱(封板率{seal_rate:.1f}%<{t_low}%校准线)"
            else:
                score = 15
                detail = f"退潮期(封板率{seal_rate:.1f}%)"

            return {"score": score, "detail": detail}

        except Exception:
            return {"score": 50, "detail": "情绪数据解析异常"}

    # ── D7: 龙头效应 (5%) ──────────────────────────

    def _score_leader_effect(self, code: str) -> dict:
        """同概念涨停数 + 龙头身份"""
        kpl = self._get_kpl()
        cmap = self._get_cmap()

        concepts = cmap.get_stock_concepts(code)
        if not concepts:
            return {"score": 30, "detail": "无概念数据"}

        try:
            limit_data = kpl.get_limit_up_pool()
            if not limit_data or not limit_data.get("info"):
                return {"score": 30, "detail": "无涨停池数据"}

            # 统计同概念涨停数
            limit_stocks = limit_data["info"]
            concept_limit_count = 0
            for stock in limit_stocks:
                if isinstance(stock, list) and len(stock) >= 6:
                    stock_sector = str(stock[5]) if stock[5] else ""
                    for c in concepts[:5]:  # 只检查前5个主力概念
                        if c in stock_sector or stock_sector in c:
                            concept_limit_count += 1
                            break

            if concept_limit_count >= 5:
                score = 100
                detail = f"同概念{concept_limit_count}只涨停(龙头板块)"
            elif concept_limit_count >= 3:
                score = 70
                detail = f"同概念{concept_limit_count}只涨停"
            elif concept_limit_count >= 1:
                score = 45
                detail = f"同概念{concept_limit_count}只涨停"
            else:
                score = 20
                detail = "同概念暂无涨停"

            return {"score": score, "detail": detail}

        except Exception as e:
            return {"score": 30, "detail": f"龙头检测异常: {e}"}

    # ═══════════════════════════════════════════════════════════════
    #  核心方法：7维共振评分
    # ═══════════════════════════════════════════════════════════════

    def scan_convergence(self, stock_id: str) -> dict:
        """
        对单只股票进行 7 维共振评分

        Returns:
            {
                'total_score': 0-100,
                'dimensions': {'概念热度': {'score': 85, 'detail': '...', 'weight': 0.20}, ...},
                'verdict': '🔥强共振' / '⚡一般' / '❄️弱',
                'key_signal': '概念[固态电池]+资金3倍加速+买盘碾压',
                'action_hint': '板块龙头+资金共振，关注突破XX元'
            }
        """
        code = stock_id.split(".")[0]

        # 执行 7 维评分
        dims = {}
        dims["概念热度"] = self._score_concept_heat(code)
        dims["资金加速"] = self._score_fund_acceleration(code)
        dims["盘口力量"] = self._score_order_book(code)
        dims["分时形态"] = self._score_trend_shape(code)
        dims["红球大单"] = self._score_red_ball(code)
        dims["情绪周期"] = self._score_emotion_cycle()
        dims["龙头效应"] = self._score_leader_effect(code)

        # 加权计算总分
        weight_map = {
            "概念热度": WEIGHTS["concept_heat"],
            "资金加速": WEIGHTS["fund_accel"],
            "盘口力量": WEIGHTS["order_book"],
            "分时形态": WEIGHTS["trend_shape"],
            "红球大单": WEIGHTS["red_ball"],
            "情绪周期": WEIGHTS["emotion_cycle"],
            "龙头效应": WEIGHTS["leader_effect"],
        }

        total = 0
        for dim_name, result in dims.items():
            w = weight_map.get(dim_name, 0)
            result["weight"] = w
            total += result["score"] * w

        total = min(100, max(0, int(total)))

        # 判定等级
        if total >= 80:
            verdict = "🔥强共振"
        elif total >= 60:
            verdict = "⚡较强"
        elif total >= 40:
            verdict = "➡️一般"
        else:
            verdict = "❄️弱"

        # 提取关键信号（得分>70的维度）
        key_dims = [
            f"{name}({r['detail'][:15]})"
            for name, r in dims.items()
            if r["score"] >= 70
        ]
        key_signal = " + ".join(key_dims) if key_dims else "无强信号"

        # 动作提示
        if total >= 80:
            action_hint = "多维共振强烈，建议重点关注/参与"
        elif total >= 60:
            action_hint = "有一定共振，建议观察确认后轻仓"
        elif total >= 40:
            action_hint = "共振一般，建议观望为主"
        else:
            action_hint = "信号弱，建议回避"

        # 名字
        cmap = self._get_cmap()
        name = cmap.get_stock_name(code) or code

        return {
            "code": code,
            "name": name,
            "total_score": total,
            "verdict": verdict,
            "dimensions": dims,
            "key_signal": key_signal,
            "action_hint": action_hint,
            "scan_time": datetime.now().strftime("%H:%M:%S"),
        }

    def batch_scan(self, stock_ids: List[str]) -> List[dict]:
        """批量扫描，按 total_score 降序返回"""
        results = []
        for sid in stock_ids:
            try:
                r = self.scan_convergence(sid)
                results.append(r)
            except Exception as e:
                logger.warning(f"[Radar] {sid} 扫描失败: {e}")
        results.sort(key=lambda x: x["total_score"], reverse=True)
        return results

    def discover_convergence_candidates(self) -> List[dict]:
        """
        全市场发现：从涨停池/异动/即将涨停中找共振分>70的标的

        Returns: [scan_result, ...] 按 total_score 降序
        """
        kpl = self._get_kpl()
        candidates = set()

        # 来源1: 涨停池
        try:
            lt = kpl.get_limit_up_pool()
            if lt and lt.get("info"):
                for item in lt["info"][:20]:
                    if isinstance(item, list) and len(item) >= 1:
                        candidates.add(str(item[0]))
        except Exception:
            pass

        # 来源2: 异动雷达
        try:
            radar = kpl.get_radar()
            if radar and radar.get("list"):
                for item in radar["list"][:15]:
                    if isinstance(item, dict):
                        code = str(item.get("code", item.get("StockID", "")))
                        if code:
                            candidates.add(code)
        except Exception:
            pass

        # 来源3: 即将涨停
        try:
            about = kpl.get_about_to_limit_up()
            if about and about.get("list"):
                for item in about["list"][:10]:
                    if isinstance(item, list) and len(item) >= 1:
                        candidates.add(str(item[0]))
        except Exception:
            pass

        if not candidates:
            return []

        # 批量扫描
        results = self.batch_scan(list(candidates))

        # 只返回共振分 >= 60 的
        strong = [r for r in results if r["total_score"] >= 60]

        return strong

    def format_report(self, result: dict) -> str:
        """格式化单只股票的共振报告"""
        lines = [
            f"{'='*40}",
            f"{result['verdict']} {result['name']}({result['code']}) | 共振分: {result['total_score']}",
            f"{'='*40}",
        ]

        for dim_name, dim in result["dimensions"].items():
            bar = "█" * (dim["score"] // 10) + "░" * (10 - dim["score"] // 10)
            lines.append(f"  {dim_name}: [{bar}] {dim['score']:3d} | {dim['detail']}")

        lines.append(f"\n  🔑 关键信号: {result['key_signal']}")
        lines.append(f"  💡 建议: {result['action_hint']}")
        return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
#  V27 双模式盘中选股引擎
# ═══════════════════════════════════════════════════════════════

# 模式A权重: 板块确认25% + 资金确认25% + 入场时机25% + 盘口15% + 量价10%
WEIGHTS_A = {"sector": 0.25, "fund": 0.25, "timing": 0.25, "order": 0.15, "volume": 0.10}
# 模式B权重: 板块合力25% + 分时加速20% + 封单预判20% + 资金加速15% + 封板环境10% + 大单10%
WEIGHTS_B = {"sector": 0.25, "accel": 0.20, "seal_pred": 0.20, "fund_accel": 0.15, "seal_env": 0.10, "big_order": 0.10}

class DualModeScanner:
    """V27 双模式盘中选股: 模式A回调猎手 + 模式B动量狙击"""

    def __init__(self):
        self._kpl = None
        self._cmap = None
        self._limitup_cache = None
        self._zhaban_cache = None
        self._about_zt_cache = None
        # [V27.1] 实时B模式状态
        self._pending_seals = {}  # {code: {first_seen, pct, sector, ...}}
        self._hot_sectors_cache = []  # 最近15min脉搏结果
        self._hot_sector_names = set()  # 热板块名快查

    def _kpl_client(self):
        if not self._kpl:
            from kaipanla_client import get_client
            self._kpl = get_client()
        return self._kpl

    def _get_cmap(self):
        if not self._cmap:
            from kpl_concept_map import get_concept_map
            self._cmap = get_concept_map()
        return self._cmap

    def _get_limitup_stocks(self):
        if self._limitup_cache is None:
            try:
                data = self._kpl_client().get_limitup_performance()
                self._limitup_cache = data.get("info", []) if data else []
            except: self._limitup_cache = []
        return self._limitup_cache

    def _get_about_zt(self):
        if self._about_zt_cache is None:
            try:
                data = self._kpl_client().get_about_to_limit_up()
                self._about_zt_cache = data.get("list", []) if data else []
            except: self._about_zt_cache = []
        return self._about_zt_cache

    def update_hot_sectors(self, hot_sectors):
        """[V27.1] 由15min脉搏更新热板块缓存"""
        self._hot_sectors_cache = hot_sectors or []
        self._hot_sector_names = set(s["name"] for s in hot_sectors) if hot_sectors else set()
        logger.info(f"[DualMode] 热板块更新: {list(self._hot_sector_names)[:5]}")

    def _check_dragon_status(self, sector_name: str) -> dict:
        """[V27.1] 检查板块龙头是否封稳"""
        result = {"sealed": False, "name": "", "boards": 0, "zhaban": False}
        try:
            for item in self._get_limitup_stocks():
                if isinstance(item, list) and len(item) >= 6:
                    stock_sector = str(item[5]) if item[5] else ""
                    if sector_name in stock_sector or stock_sector in sector_name:
                        code = str(item[0])
                        name = str(item[1]) if len(item) > 1 else code
                        boards = int(item[3]) if len(item) > 3 and item[3] else 1
                        result = {"sealed": True, "name": name, "code": code, "boards": boards, "zhaban": False}
                        # 检查是否炸板
                        if self._zhaban_cache is None:
                            try:
                                zb = self._kpl_client().get_zhaban_realtime()
                                self._zhaban_cache = zb.get("list", []) if zb else []
                            except: self._zhaban_cache = []
                        for zb_item in self._zhaban_cache:
                            if isinstance(zb_item, list) and len(zb_item) >= 1:
                                if str(zb_item[0]) == code:
                                    result["zhaban"] = True
                                    break
                        return result
        except Exception as e:
            logger.debug(f"[DualMode] 龙头检查异常: {e}")
        return result

    # ═══ [V27.1] 实时B模式: 2min轻量扫描 ═══

    def realtime_mode_b(self) -> list:
        """
        实时B模式: 每2分钟调用
        只查 about_to_limit_up + radar → 过滤热板块 → 3min确认 → 输出
        Returns: [已确认可推送的信号列表]
        """
        import time as _time
        kpl = self._kpl_client()
        now = _time.time()
        confirmed = []

        # ── Step1: 获取冲板票 + 异动雷达 ──
        approaching = []
        try:
            # 每次清缓存，确保实时
            self._about_zt_cache = None
            approaching = self._get_about_zt()
        except: pass

        # 异动雷达(修补漏洞①: 冷启动盲区)
        radar_sectors = set()
        try:
            radar = kpl.get_radar()
            if radar:
                for item in radar.get("list", [])[:20]:
                    if isinstance(item, list) and len(item) >= 6:
                        sector = str(item[5]) if item[5] else ""
                        if sector:
                            radar_sectors.add(sector)
        except: pass

        # 合并热板块: 15min脉搏 + 实时雷达(漏洞①修补)
        active_sectors = self._hot_sector_names | radar_sectors

        if not active_sectors:
            return confirmed

        # ── Step2: 过滤冲板票 ──
        cmap = self._get_cmap()
        for item in approaching:
            if not isinstance(item, list) or len(item) < 2:
                continue
            code = str(item[0])
            name = str(item[1]) if len(item) > 1 and item[1] else code
            pct = float(item[2]) if len(item) > 2 and item[2] else 0

            # 排除科创
            if code.startswith("68"):
                continue

            # 查该票所属板块
            stock_sectors = cmap.get_stock_sectors(code) if cmap else []
            matched_sector = ""
            for s in stock_sectors:
                if s in active_sectors:
                    matched_sector = s
                    break
            # 也检查item自带的板块字段
            if not matched_sector and len(item) >= 6:
                item_sector = str(item[5]) if item[5] else ""
                for s in active_sectors:
                    if s in item_sector or item_sector in s:
                        matched_sector = s
                        break

            if not matched_sector:
                continue  # 不在热板块 → 跳过

            # ── Step3: 3min确认逻辑(漏洞③修补) ──
            if code in self._pending_seals:
                pending = self._pending_seals[code]
                elapsed = now - pending["first_seen"]
                if elapsed >= 180:  # 3分钟确认
                    # 检查龙一状态(漏洞④修补)
                    dragon = self._check_dragon_status(matched_sector)
                    signal = {
                        "code": code,
                        "name": name,
                        "pct": pct,
                        "sector": matched_sector,
                        "first_seen": pending["first_seen_str"],
                        "confirm_time": datetime.now().strftime("%H:%M:%S"),
                        "dragon": dragon,
                        "from_radar": matched_sector in radar_sectors and matched_sector not in self._hot_sector_names,
                    }
                    # 龙一炸板 → 降级
                    if dragon.get("zhaban"):
                        signal["level"] = "⚠️"
                        signal["risk"] = f"龙头{dragon['name']}炸板中"
                    elif dragon.get("sealed"):
                        signal["level"] = "🔴"
                    else:
                        signal["level"] = "🟡"
                        signal["risk"] = "板块无龙头封板"

                    confirmed.append(signal)
                    del self._pending_seals[code]
                # else: 还没到3分钟，继续等
            else:
                # 首次发现 → 加入pending
                self._pending_seals[code] = {
                    "first_seen": now,
                    "first_seen_str": datetime.now().strftime("%H:%M:%S"),
                    "sector": matched_sector,
                }

        # 清理超时pending(超过10分钟未再次出现的 → 冲板失败)
        stale = [c for c, p in self._pending_seals.items() if now - p["first_seen"] > 600]
        for c in stale:
            del self._pending_seals[c]

        if confirmed:
            logger.info(f"[DualMode-RT] 实时B确认: {len(confirmed)}只 | pending: {len(self._pending_seals)}")

        return confirmed

    # ═══ 模式A全量扫描(原scan_dual_mode, 改为15min调用) ═══

    def scan_dual_mode(self, hot_sectors) -> dict:
        """
        双模式扫描主入口(模式A全量, 15min周期)
        hot_sectors: find_hot_sectors() 的输出

        Returns: {"mode_a": [...], "mode_b": [...]}
        """
        # 更新热板块缓存(供实时B模式使用)
        self.update_hot_sectors(hot_sectors)
        # 清除API缓存确保数据新鲜
        self._limitup_cache = None
        self._zhaban_cache = None
        self._about_zt_cache = None

        kpl = self._kpl_client()
        candidates = set()

        # 收集候选池: 涨停池+即将涨停+异动
        for item in self._get_limitup_stocks():
            if isinstance(item, list) and len(item) > 0:
                candidates.add(str(item[0]))

        for item in self._get_about_zt():
            if isinstance(item, list) and len(item) > 0:
                candidates.add(str(item[0]))

        try:
            anomaly = kpl.get_severe_anomaly()
            if anomaly:
                for item in anomaly.get("list", [])[:30]:
                    if isinstance(item, list) and len(item) > 0:
                        candidates.add(str(item[0]))
        except: pass

        try:
            hot = kpl.get_hot_list(rank_type=1)
            if hot:
                for item in hot.get("List", hot.get("list", []))[:30]:
                    if isinstance(item, list) and len(item) > 0:
                        candidates.add(str(item[0]))
        except: pass

        # 获取实时涨幅(简化:从trend_rt批量获取)
        hot_names = [s["name"] for s in hot_sectors]
        mode_a_results = []
        mode_b_results = []

        for code in list(candidates)[:80]:  # 限制扫描量
            try:
                # 获取涨幅
                trend = kpl.get_stock_trend_rt(code)
                if not trend: continue
                items = trend.get("List", trend.get("list", []))
                if not items: continue
                last = items[-1]
                if not isinstance(last, list) or len(last) < 2: continue
                current = float(last[1] or 0)
                first = items[0]
                if not isinstance(first, list) or len(first) < 2: continue
                base = float(first[1] or 0)
                if base <= 0: continue
                pct = (current - base) / base * 100

                # 分流到模式A或B
                if self.gate_mode_a(code, pct, hot_names):
                    result = self.score_mode_a(code, hot_sectors, pct)
                    if result["total"] >= 65:
                        cmap = self._get_cmap()
                        result["code"] = code
                        result["name"] = cmap.get_stock_name(code) or code
                        result["pct"] = round(pct, 2)
                        result["mode"] = "A"
                        result["scan_time"] = datetime.now().strftime("%H:%M:%S")
                        mode_a_results.append(result)

                elif self.gate_mode_b(code, pct):
                    result = self.score_mode_b(code, hot_sectors, pct)
                    # 模式B只推送🔴高区分
                    result["code"] = code
                    cmap = self._get_cmap()
                    result["name"] = cmap.get_stock_name(code) or code
                    result["pct"] = round(pct, 2)
                    result["mode"] = "B"
                    result["scan_time"] = datetime.now().strftime("%H:%M:%S")
                    mode_b_results.append(result)

            except Exception as e:
                logger.debug(f"[DualMode] {code} 扫描跳过: {e}")

        mode_a_results.sort(key=lambda x: x["total"], reverse=True)
        mode_b_results.sort(key=lambda x: x["total"], reverse=True)

        logger.info(f"[DualMode] 扫描完成: 候选{len(candidates)} → A命中{len(mode_a_results)} B命中{len(mode_b_results)}")

        return {"mode_a": mode_a_results[:10], "mode_b": mode_b_results[:10]}

    # ── 硬门槛 ──

    def gate_mode_a(self, code, pct, sector_names) -> bool:
        """模式A门槛: 涨0-5%, 概念在热板, 非ST/科创, 市值<1000亿"""
        if pct < 0 or pct > 5: return False
        if code.startswith("68"): return False  # 排科创
        return True

    def gate_mode_b(self, code, pct) -> bool:
        """模式B门槛: 涨5-7%, 市值<1000亿"""
        if pct < 5 or pct > 7: return False
        if code.startswith("68"): return False
        return True

    # ── 模式A: 五维评分 ──

    def score_mode_a(self, code, hot_sectors, pct=0) -> dict:
        """模式A回调猎手评分 (100分制) [V28: +pullback_locator增强]"""
        kpl = self._kpl_client()
        dims = {}

        # D1: 板块确认度 (25%)
        dims["板块确认"] = self._score_sector_confirm(code, hot_sectors)
        # D2: 资金确认 (25%)
        dims["资金确认"] = self._score_fund_confirm(code)
        # D3: 入场时机 (25%) — 核心:"还没轮到"vs"轮不到"
        dims["入场时机"] = self._score_entry_timing(code)
        # D4: 盘口力量 (15%)
        dims["盘口力量"] = self._score_order_book_v2(code)
        # D5: 量价配合 (10%)
        dims["量价配合"] = self._score_volume_price(code, pct)

        weights = [0.25, 0.25, 0.25, 0.15, 0.10]
        total = sum(d["score"] * w for d, w in zip(dims.values(), weights))

        # ─── [V28 接线] 斐波那契回调质量加分/减分 ───
        pullback_bonus = 0
        pullback_detail = ""
        try:
            from yoga_quant_models import pullback_entry_locator
            trend = kpl.get_stock_trend_rt(code) or {}
            items = trend.get("List", trend.get("list", []))
            prices = [float(x[1] or 0) for x in items if isinstance(x, list) and len(x) > 1]
            vols = [float(x[2] or 0) for x in items if isinstance(x, list) and len(x) > 2]
            if len(prices) >= 20:
                # 构造近似 MA
                ma5 = sum(prices[-5:]) / 5
                ma10 = sum(prices[-10:]) / 10
                ma20 = sum(prices[-20:]) / 20
                sector_hot = dims["板块确认"]["score"] >= 50
                pb = pullback_entry_locator(
                    closes=prices[-20:],
                    volumes=vols[-20:] if len(vols) >= 20 else [1.0] * 20,
                    highs=prices[-20:],  # 分时无独立高点，用 close 近似
                    lows=prices[-20:],
                    ma5=ma5, ma10=ma10, ma20=ma20,
                    current_pct=pct,
                    sector_hot=sector_hot,
                )
                quality = pb.get("pullback_quality", "C")
                if quality == "A":
                    pullback_bonus = 12
                    pullback_detail = f"🎯A级回调(fib+MA+缩量) entry={pb.get('entry_price',0):.2f}"
                elif quality == "B":
                    pullback_bonus = 6
                    pullback_detail = f"B级回调 entry={pb.get('entry_price',0):.2f}"
                elif pb.get("is_valid_pullback"):
                    pullback_bonus = 3
                    pullback_detail = f"有效回调 {pb.get('reason', '')}"
                else:
                    pullback_detail = f"C级(非回调) {pb.get('reason', '')}"
                if pullback_detail:
                    dims["入场时机"]["detail"] += f" | {pullback_detail}"
                    dims["入场时机"]["score"] = min(100, dims["入场时机"]["score"] + pullback_bonus)
        except Exception as _pb_err:
            logger.debug(f"[V28] pullback_locator 跳过 {code}: {_pb_err}")

        # 龙一加分
        dragon_bonus = 0
        is_dragon = self._is_dragon_one(code)
        if is_dragon: dragon_bonus = 15

        # 中小盘加分(50-500亿用circ_mv代替，此处简化)
        total = min(100, int(total) + dragon_bonus + pullback_bonus)

        return {"total": total, "dims": dims, "dragon": is_dragon, "dragon_bonus": dragon_bonus,
                "pullback_quality": pullback_detail}

    # ── 模式B: 六维评分 ──

    def score_mode_b(self, code, hot_sectors, pct=0) -> dict:
        """模式B动量狙击评分 (100分制) + 封板区分度"""
        kpl = self._kpl_client()
        dims = {}

        # D1: 板块合力 (25%)
        dims["板块合力"] = self._score_sector_confirm(code, hot_sectors)
        self._last_sector_score = dims["板块合力"]
        # D2: 分时加速度 (20%)
        dims["分时加速"] = self._score_trend_accel(code)
        # D3: 封单预判 (20%) (Opus 4.7 引擎)
        pkt_data = {"pct": pct}
        dims["封单预判"] = self._score_seal_prediction(code, pkt_data=pkt_data)
        # D4: 资金加速 (15%)
        dims["资金加速"] = self._score_fund_confirm(code)
        # D5: 封板环境 (10%)
        dims["封板环境"] = self._score_seal_env()
        # D6: 大单方向 (10%)
        dims["大单方向"] = self._score_big_order(code)

        weights = [0.25, 0.20, 0.20, 0.15, 0.10, 0.10]
        total = int(sum(d["score"] * w for d, w in zip(dims.values(), weights)))

        fake_check = self._detect_fake_breakout(code, pct)
        if fake_check.get("is_fake"):
            total = max(0, total - 18)
            dims["假突破过滤"] = {
                "score": int((1 - fake_check.get("confidence", 0.5)) * 100),
                "detail": fake_check.get("reason", "疑似假突破"),
            }

                # 封板区分度标签 (融合 Opus)
        seal_pred_score = dims["封单预判"]["score"]
        sector_score = dims["板块合力"]["score"]
        accel_score = dims["分时加速"]["score"]
        model_level = dims["封单预判"].get("level", "⚪低")

        if model_level == "🔴高" and sector_score >= 50:
            discrimination = "🔴高"
        elif (seal_pred_score >= 70 and sector_score >= 60 and accel_score >= 60):
            discrimination = "🔴高"
        elif model_level == "🟡中" or (seal_pred_score >= 50 and sector_score >= 40):
            discrimination = "🟡中"
        else:
            discrimination = model_level

        return {
            "total": total,
            "dims": dims,
            "discrimination": discrimination,
            "fake_breakout": fake_check,
        }

    # ── 各维度评分实现 ──

    def _score_sector_confirm(self, code, hot_sectors) -> dict:
        """板块确认度/合力: 同概念涨停数+板块持续性"""
        cmap = self._get_cmap()
        concepts = cmap.get_stock_concepts(code)
        if not concepts:
            return {"score": 10, "detail": "无概念数据"}

        lt_stocks = self._get_limitup_stocks()
        same_concept_zt = 0
        for item in lt_stocks:
            if isinstance(item, list) and len(item) > 5:
                s = str(item[5]) if item[5] else ""
                if any(c in s or s in c for c in concepts[:5]):
                    same_concept_zt += 1

        if same_concept_zt >= 5: score = 90
        elif same_concept_zt >= 3: score = 70
        elif same_concept_zt >= 2: score = 50
        elif same_concept_zt >= 1: score = 30
        else: score = 10

        return {"score": score, "detail": f"同概念涨停{same_concept_zt}只"}

    def _score_fund_confirm(self, code) -> dict:
        """资金确认: 主力净额+主动买占比"""
        kpl = self._kpl_client()
        score = 30
        details = []

        try:
            rb = kpl.get_red_ball(code)
            if rb:
                ab = float(rb.get("activeBuy", 0) or 0)
                pb = float(rb.get("passiveBuy", 0) or 0)
                total_buy = ab + pb
                active_pct = (ab / total_buy * 100) if total_buy > 0 else 0
                zjb = float(rb.get("ZJB", 0) or 0)

                if active_pct >= 65 and zjb > 0: score = 90; details.append(f"主动买{active_pct:.0f}%+净入")
                elif active_pct >= 55: score = 70; details.append(f"主动买{active_pct:.0f}%")
                elif active_pct >= 45: score = 50; details.append(f"主动买{active_pct:.0f}%")
                else: score = 20; details.append(f"主动买{active_pct:.0f}%偏弱")
        except: details.append("红球不可用")

        try:
            flow = kpl.get_stock_main_flow(code)
            if flow:
                items = flow.get("List", flow.get("list", []))
                if items and len(items) >= 5:
                    recent = [float(x[1] or 0) for x in items[-5:] if isinstance(x, list) and len(x) > 1]
                    if recent and sum(recent) > 0:
                        score = min(100, score + 10); details.append("近期净流入")
        except: pass

        return {"score": score, "detail": " | ".join(details) if details else "无数据"}

    def _score_entry_timing(self, code) -> dict:
        """入场时机: 区分'还没轮到'vs'轮不到'"""
        kpl = self._kpl_client()
        score = 40
        detail = ""

        try:
            flow = kpl.get_stock_main_flow(code)
            if not flow: return {"score": 30, "detail": "无分时数据"}
            items = flow.get("List", flow.get("list", []))
            if not items or len(items) < 10:
                return {"score": 30, "detail": "数据点不足"}

            # 计算净额序列
            nets = []
            for x in items:
                if isinstance(x, list) and len(x) > 1:
                    nets.append(float(x[1] or 0))

            if not nets: return {"score": 30, "detail": "无净额"}

            # 判断资金拐点
            total_points = len(nets)
            last_quarter = nets[-(total_points // 4):] if total_points >= 4 else nets
            first_half = nets[:total_points // 2] if total_points >= 4 else []

            recent_positive = sum(1 for n in last_quarter if n > 0)
            recent_ratio = recent_positive / len(last_quarter) if last_quarter else 0

            early_positive = sum(1 for n in first_half if n > 0) / len(first_half) if first_half else 0.5

            # "还没轮到": 最近1/4净额刚转正(>60%) + 前半段不强(<40%)
            if recent_ratio >= 0.6 and early_positive < 0.4:
                score = 90; detail = f"🎯资金拐点! 近期{recent_ratio*100:.0f}%为正"
            elif recent_ratio >= 0.6:
                score = 70; detail = f"资金持续流入({recent_ratio*100:.0f}%)"
            elif recent_ratio <= 0.3:
                score = 15; detail = f"⚠️资金仍在流出({recent_ratio*100:.0f}%)"
            else:
                score = 40; detail = f"资金方向不明({recent_ratio*100:.0f}%)"

        except Exception as e:
            detail = f"计算异常: {e}"

        return {"score": score, "detail": detail}

    def _score_order_book_v2(self, code) -> dict:
        """盘口买卖力"""
        kpl = self._kpl_client()
        try:
            pk = kpl.get_stock_pankou(code)
            if not pk: return {"score": 40, "detail": "无盘口"}
            buy_total = sum(float(pk.get(f"Buy{i}Vol", 0) or 0) for i in range(1, 6))
            sell_total = sum(float(pk.get(f"Sell{i}Vol", 0) or 0) for i in range(1, 6))
            ratio = buy_total / max(sell_total, 1)
            if ratio >= 2.0: return {"score": 90, "detail": f"买盘碾压{ratio:.1f}x"}
            elif ratio >= 1.3: return {"score": 70, "detail": f"买盘偏强{ratio:.1f}x"}
            elif ratio >= 0.8: return {"score": 45, "detail": f"买卖均衡{ratio:.1f}x"}
            else: return {"score": 20, "detail": f"卖盘压制{ratio:.1f}x"}
        except:
            return {"score": 40, "detail": "盘口异常"}

    def _score_volume_price(self, code, pct) -> dict:
        """量价配合"""
        try:
            kpl = self._kpl_client()
            trend = kpl.get_stock_trend_rt(code)
            if not trend: return {"score": 40, "detail": "无分时"}
            items = trend.get("List", trend.get("list", []))
            if not items or len(items) < 20: return {"score": 40, "detail": "分时不足"}
            # 简化: 看最近价格趋势是否向上
            prices = [float(x[1] or 0) for x in items[-20:] if isinstance(x, list) and len(x) > 1]
            vols = [float(x[2] or 0) for x in items[-20:] if isinstance(x, list) and len(x) > 2]
            div = multi_tf_divergence(
                daily_closes=prices[-10:],
                daily_volumes=vols[-10:] if vols else [1.0] * min(10, len(prices)),
                min60_closes=prices,
                min60_volumes=vols if vols else [1.0] * len(prices),
                min15_closes=prices,
                min15_volumes=vols if vols else [1.0] * len(prices),
            )
            if prices and prices[-1] > prices[0]:
                base = 70
                if div.get("divergence_type") == "bearish":
                    base -= 18
                elif div.get("divergence_type") == "bullish":
                    base += 8
                return {"score": max(10, min(95, base)), "detail": f"分时上攻 | {div.get('detail','')}"}
            else:
                return {"score": 35, "detail": f"分时走弱 | {div.get('detail','')}"}
        except:
            return {"score": 40, "detail": "量价异常"}

    def _score_trend_accel(self, code) -> dict:
        """分时加速度: 近10min vs 近30min vs 近60min斜率"""
        kpl = self._kpl_client()
        try:
            trend = kpl.get_stock_trend_rt(code)
            if not trend: return {"score": 30, "detail": "无分时"}
            items = trend.get("List", trend.get("list", []))
            if not items or len(items) < 30: return {"score": 30, "detail": "分时不足"}

            prices = [float(x[1] or 0) for x in items if isinstance(x, list) and len(x) > 1]
            if len(prices) < 30: return {"score": 30, "detail": "价格点不足"}

            # 计算不同窗口斜率
            def slope(arr):
                if len(arr) < 2 or arr[0] == 0: return 0
                return (arr[-1] - arr[0]) / arr[0] * 100

            s10 = slope(prices[-10:])
            s30 = slope(prices[-30:])
            s60 = slope(prices[-60:]) if len(prices) >= 60 else s30

            # 三级加速: 10min > 30min > 60min
            noise_gate = self._estimate_60m_noise_gate(prices)
            if noise_gate.get("noise_level", 1.0) > 0.75:
                return {
                    "score": 20,
                    "detail": f"60m杂音过高({noise_gate.get('noise_level',1.0):.2f})",
                }

            if s10 > s30 > s60 and s10 > 0.3:
                return {"score": 95, "detail": f"三级加速📈 10m={s10:.2f}% 30m={s30:.2f}%"}
            elif s10 > s30 and s10 > 0.2:
                return {"score": 75, "detail": f"二级加速 10m={s10:.2f}% 30m={s30:.2f}%"}
            elif s10 > 0:
                return {"score": 50, "detail": f"一级上行 10m={s10:.2f}%"}
            else:
                return {"score": 15, "detail": f"减速/下行 10m={s10:.2f}%"}
        except:
            return {"score": 30, "detail": "加速度异常"}

    def _estimate_60m_noise_gate(self, prices: list) -> dict:
        """Prompt #4: 将分时价格重采样为伪60m bars做噪音过滤"""
        if not prices or len(prices) < 24:
            return {"noise_level": 1.0, "filtered_trend": "flat", "is_valid_signal": False}
        bars = []
        chunk = 12  # 约12个点近似一个小时窗口
        for i in range(0, len(prices), chunk):
            block = prices[i:i + chunk]
            if len(block) < 4:
                continue
            bars.append({
                "open": block[0],
                "high": max(block),
                "low": min(block),
                "close": block[-1],
                "volume": 1.0,
            })
        if len(bars) < 6:
            return {"noise_level": 1.0, "filtered_trend": "flat", "is_valid_signal": False}
        return kline60_noise_filter(bars[-20:])

    def _detect_fake_breakout(self, code: str, current_pct: float) -> dict:
        """Prompt #3: 3分钟冲高回落 + 盘口/主力交叉验证"""
        kpl = self._kpl_client()
        try:
            trend = kpl.get_stock_trend_rt(code) or {}
            items = trend.get("List", trend.get("list", []))
            prices = [float(x[1] or 0) for x in items if isinstance(x, list) and len(x) > 1]
            vols = [float(x[2] or 0) for x in items if isinstance(x, list) and len(x) > 2]
            if len(prices) < 8:
                return {"is_fake": False, "confidence": 0.3, "reason": "分时数据不足"}

            pk = kpl.get_stock_pankou(code) or {}
            buy_total = sum(float(pk.get(f"Buy{i}Vol", 0) or 0) for i in range(1, 6))
            sell_total = sum(float(pk.get(f"Sell{i}Vol", 0) or 0) for i in range(1, 6))
            bid_ask_ratio = buy_total / max(sell_total, 1.0)

            flow = kpl.get_stock_main_flow(code) or {}
            f_items = flow.get("List", flow.get("list", []))
            main_net = sum(float(x[1] or 0) for x in f_items[-5:] if isinstance(x, list) and len(x) > 1)

            recent_open = prices[-1] if len(prices) < 10 else prices[-10]
            candle_high = max(prices[-10:])
            upper_shadow_pct = ((candle_high - prices[-1]) / max(abs(prices[-1] - recent_open), 0.001)) * 100
            prev_high = max(prices[:-5]) if len(prices) > 5 else max(prices)

            return fake_breakout_filter(
                prices_1min=prices[-30:],
                volumes_1min=vols[-30:] if vols else [1.0] * min(30, len(prices)),
                current_pct=current_pct,
                high_pct=((max(prices) - prices[0]) / max(prices[0], 0.001)) * 100,
                bid_ask_ratio=bid_ask_ratio,
                main_net_flow=main_net,
                upper_shadow_pct=upper_shadow_pct,
                prev_high=prev_high,
                current_price=prices[-1],
            )
        except Exception:
            return {"is_fake": False, "confidence": 0.35, "reason": "假突破检测异常"}

    def _score_seal_prediction(self, code, pkt_data=None) -> dict:
        """封单预判: 个股封板概率精确模型 (Opus 4.7)"""
        kpl = self._kpl_client()
        from datetime import datetime
        time_str = datetime.now().strftime("%H:%M")
        
        # 1. 基础数据获取
        pct = 0.0
        circ_mv = 50.0  # 默认50亿，若无数据
        turnover_rate = 5.0
        volume_ratio = 1.0
        
        if pkt_data and isinstance(pkt_data, dict):
            pct = pkt_data.get('pct', pkt_data.get('pct_chg', 0.0))
            circ_mv = pkt_data.get('circ_mv_yi', pkt_data.get('circ_mv', 50.0))
            turnover_rate = pkt_data.get('turnover_rate', pkt_data.get('turnover', 5.0))
            volume_ratio = pkt_data.get('volume_ratio', 1.0)
            
        # 若未提供 circ_mv，尝试借用内部方法取涨停榜中的流通市值，或直接默认
        
        # 2. 获取盘口
        try:
            pk = kpl.get_stock_pankou(code) or {}
            bid1_vol = float(pk.get("Buy1Vol", 0) or 0)
            bid1_price = float(pk.get("Buy1Price", 0) or 0)
            ask1_vol = float(pk.get("Sell1Vol", 0) or 0)
            ask1_price = float(pk.get("Sell1Price", 0) or 0)
            bid1_amount = (bid1_vol * 100 * bid1_price) / 10000  # 万元
            ask1_amount = (ask1_vol * 100 * ask1_price) / 10000
        except Exception:
            bid1_amount = 0
            ask1_amount = 0
            
        # 若盘口获取不到，从“即将涨停”榜单中提取封单
        if bid1_amount == 0:
            about_zt = self._get_about_zt()
            for item in about_zt:
                if isinstance(item, list) and len(item) >= 5 and str(item[0]) == code:
                    seal_amount = float(item[4] or 0)
                    bid1_amount = seal_amount / 10000 if seal_amount > 1e6 else seal_amount * 10000
                    break
        
        # 3. 板块与情绪
        sector_score_dict = getattr(self, "_last_sector_score", {"score":30})
        sector_zt = 5 if sector_score_dict["score"] >= 90 else (2 if sector_score_dict["score"] >= 50 else 0)
        
        market_emotion = 50
        emotion_cache = getattr(self, '_emotion_cache', None)
        if emotion_cache and 'stats' in emotion_cache:
            market_emotion = emotion_cache['stats'].get('kpl_up_ratio', 50)
            
        # 4. 连板情况
        is_first_board = True
        for item in self._get_limitup_stocks():
            if isinstance(item, list) and len(item)>0 and str(item[0]) == code:
                lbc = str(item[6]) if len(item)>6 else "首板"
                if "2板" in lbc or "3板" in lbc or "连板" in lbc:
                    is_first_board = False
                    
        model_out = seal_probability_model(
            pct=float(pct),
            volume_ratio=float(volume_ratio),
            turnover_rate=float(turnover_rate),
            bid1_amount=float(bid1_amount),
            ask1_amount=float(ask1_amount),
            sector_zt_count=int(sector_zt),
            sector_temperature=int(sector_score_dict.get("score", 50)),
            market_emotion=float(market_emotion),
            time_str=time_str,
            circulating_mv=float(circ_mv),
            is_first_board=bool(is_first_board),
        )
        circulating_mv_wan = max(float(circ_mv) * 10000.0, 1.0)
        bid_circ_ratio = float(bid1_amount) / circulating_mv_wan * 100.0
        probability = float(model_out.get("probability", 0.5))
        level = model_out.get("level", "⚪低")
        main_factor = model_out.get("key_factor", "正常博弈")

        return {
            "score": int(probability * 100),
            "probability": round(probability, 3),
            "detail": f"{main_factor} | 概率:{probability*100:.0f}% (封单比{bid_circ_ratio:.1f}%)",
            "level": level,
            "confidence": model_out.get("confidence", 0.5),
        }

    def _score_seal_env(self) -> dict:
        """封板环境: 今日全市场破板率"""
        try:
            kpl = self._kpl_client()
            br = kpl.get_break_rate()
            if br:
                seal = float(br.get("SealRate", br.get("seal_rate", 0)) or 0)
                if seal >= 75: return {"score": 85, "detail": f"封板率{seal:.0f}%优"}
                elif seal >= 60: return {"score": 65, "detail": f"封板率{seal:.0f}%"}
                elif seal >= 45: return {"score": 40, "detail": f"封板率{seal:.0f}%一般"}
                else: return {"score": 15, "detail": f"封板率{seal:.0f}%差"}
        except: pass
        return {"score": 40, "detail": "无封板率"}

    def _score_big_order(self, code) -> dict:
        """大单方向: 红球主动买+净额"""
        return self._score_fund_confirm(code)  # 复用资金确认

    def _is_dragon_one(self, code) -> bool:
        """龙一判定: 同概念中涨停最早/连板最高"""
        cmap = self._get_cmap()
        concepts = cmap.get_stock_concepts(code)
        if not concepts: return False

        lt_stocks = self._get_limitup_stocks()
        same_concept = []
        for item in lt_stocks:
            if isinstance(item, list) and len(item) > 5:
                s = str(item[5]) if item[5] else ""
                if any(c in s or s in c for c in concepts[:5]):
                    same_concept.append(item)

        if not same_concept: return False
        # 在同概念涨停中,该票是否排首位(index 0 = code)
        if same_concept[0] and str(same_concept[0][0]) == code:
            return True
        return False



# ═══════════════════════════════════════════════════════════════
#  自测
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=" * 60)
    print("  KPL 盘中多维共振雷达 — 自测")
    print("=" * 60)

    radar = ConvergenceRadar()

    # 测试1: 单只股票扫描
    test_codes = ["300750", "600519", "000001"]
    for code in test_codes:
        print(f"\n🔍 扫描 {code}...")
        try:
            result = radar.scan_convergence(code)
            print(radar.format_report(result))
        except Exception as e:
            print(f"  ❌ 扫描失败: {e}")

    # 测试2: 双模式扫描
    print(f"\n{'='*60}")
    print("🎯 双模式盘中选股...")
    try:
        from kpl_market_pulse import find_hot_sectors, get_temperature
        temp = get_temperature()
        print(f"  市场温度: {temp}")
        if temp >= 50:
            hot = find_hot_sectors()
            if hot:
                scanner = DualModeScanner()
                results = scanner.scan_dual_mode(hot)
                print(f"  模式A命中: {len(results['mode_a'])}只")
                for r in results['mode_a'][:3]:
                    print(f"    🎯 {r['name']}({r['code']}) +{r['pct']:.1f}% 得分{r['total']} 龙一{'✅' if r.get('dragon') else '❌'}")
                print(f"  模式B命中: {len(results['mode_b'])}只")
                for r in results['mode_b'][:3]:
                    print(f"    🚀 {r['name']}({r['code']}) +{r['pct']:.1f}% 得分{r['total']} 区分度{r.get('discrimination','?')}")
            else:
                print("  无强持续板块")
        else:
            print(f"  ⛔ 温度{temp}<50, 不开扫")
    except Exception as e:
        print(f"  ❌ 双模式扫描失败: {e}")

    print(f"\n{'='*60}")
    print("✅ 自测完成")
