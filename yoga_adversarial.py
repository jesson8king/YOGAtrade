"""
yoga_adversarial.py — YOGA 反身性对抗检测引擎 V1.0

核心哲学：资金面的真金白银永远优于消息面的噪波。
当消息面与资金面出现背离时，主动识别并告警，
防止被主力"借利好出货"等手法收割。

使用方式：
    from yoga_adversarial import AdversarialDetector
    result = AdversarialDetector().detect_from_kpl(ts_code, kpl_client)

V1.0 (2026-04-16): 初版，支持4种对抗模式 + KPL 原生数据检测
"""

import os
import json
import datetime

MODULE = "Adversarial"
BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")

try:
    from jaeger_core import log
except ImportError:
    def log(msg, **kw): print(msg)


# ──────────────────────────────────────────────────
# 对抗模式定义
# ──────────────────────────────────────────────────

ADVERSARIAL_PATTERNS = {
    "borrow_good_news_to_sell": {
        "name": "借利好出货",
        "risk_level": "HIGH",  # 最危险
        "alert": "⛔【高危·借利好出货】消息面利好但KPL资金净流出{net_out:.1f}亿，警惕主力派发",
        "bear_score_adj": +3,
        "action_override": "REJECT",
        "description": "消息面极佳 + 资金面净卖出 → 主力借利好出货的典型信号",
    },
    "buy_dip_on_bad_news": {
        "name": "利空逆向吸筹",
        "risk_level": "OPPORTUNITY",
        "alert": "💡【逆向机会·超跌吸筹】消息偏空但KPL资金净流入{net_in:.1f}亿，主力可能底部建仓",
        "bear_score_adj": -2,
        "action_override": None,  # 只是提示，不覆盖
        "description": "消息面偏空 + 资金面净买入 → 超跌底部主力吸筹的机会信号",
    },
    "seal_collapse_on_policy": {
        "name": "政策利好竞价封单崩塌",
        "risk_level": "MEDIUM",
        "alert": "⚠️【注意·假突破预警】政策/叙事利好但竞价封单趋势崩塌，警惕高开低走",
        "bear_score_adj": +2,
        "action_override": "WATCH",
        "description": "强利好消息 + 竞价封单减少 → 高开低走前兆",
    },
    "high_board_declining_effect": {
        "name": "高位连板+赚钱效应衰减",
        "risk_level": "MEDIUM",
        "alert": "⚠️【板块见顶预警】高位{boards}连板+市场赚钱效应评分{money_eff}（偏低），题材可能进入退潮",
        "bear_score_adj": +1,
        "action_override": "WATCH",
        "description": "3板以上高位 + 赚钱效应低 → 题材见顶退潮信号",
    },
}


class AdversarialDetector:
    """
    反身性对抗检测引擎。

    两种使用模式：
    1. detect_from_kpl()   — 精确模式，需要传入 KPL 客户端（获取原生数值数据）
    2. detect_from_text()  — 文本模式，从 extras 中的文本字段关键词匹配（作为fallback）
    """

    def detect_from_kpl(self, ts_code: str, kpl_client, news_sentiment_score: float = 0.0,
                         narrative_confirmed: bool = False) -> dict:
        """
        精确模式：通过 KPL 原生接口获取数值数据进行检测

        Args:
            ts_code: 股票代码
            kpl_client: KaipanlaClient 实例
            news_sentiment_score: 新闻情绪评分 (-1.0 到 +1.0)
            narrative_confirmed: 竞价叙事是否 CONFIRMED

        Returns:
            {
                "triggered_patterns": [str],   # 触发的模式名称
                "alerts": [str],               # 告警文本列表
                "bear_score_adj": int,         # bear score 调整量（可正可负）
                "action_override": str|None,   # 强制覆盖 action（None=不覆盖）
                "adversarial_text": str,       # 供注入 Prompt 的完整文本
            }
        """
        result = {
            "triggered_patterns": [],
            "alerts": [],
            "bear_score_adj": 0,
            "action_override": None,
            "adversarial_text": "",
        }

        try:
            stock_id = ts_code.split(".")[0]

            # 获取红球大单数据（原生数值）
            rb_data = {}
            try:
                rb_raw = kpl_client.get_red_ball(stock_id)
                if rb_raw and isinstance(rb_raw, dict):
                    rb_data = rb_raw
                elif rb_raw and isinstance(rb_raw, list) and len(rb_raw) > 0:
                    rb_data = rb_raw[0] if isinstance(rb_raw[0], dict) else {}
            except Exception as e:
                log(f"  ⚠️ [Adversarial] 红球数据获取失败: {e}", module=MODULE)

            # 解析关键数值
            zjb = float(rb_data.get("ZJB", rb_data.get("zjb", 0)) or 0)   # 主力买入金额（亿）
            zjs = float(rb_data.get("ZJS", rb_data.get("zjs", 0)) or 0)   # 主力卖出金额（亿）
            net_flow = zjb - zjs  # 净流入（正=买入，负=卖出）
            active_buy_rate = float(rb_data.get("activeBuy", rb_data.get("active_buy", 0)) or 0)

            # 获取竞价数据（封单趋势）
            seal_trend = self._get_seal_trend(kpl_client, stock_id)

            # 获取市场赚钱效应（市场级）
            money_effect_score = self._get_money_effect_score(kpl_client)

            # 获取该股连板数
            consecutive_boards = self._get_consecutive_boards(kpl_client, stock_id)

            log(f"  📊 [Adversarial] {ts_code}: net_flow={net_flow:.2f}亿, active_buy={active_buy_rate:.0f}%, "
                f"seal={seal_trend}, money_eff={money_effect_score}, boards={consecutive_boards}", module=MODULE)

            # ── 检测模式1：借利好出货 ──
            if (news_sentiment_score > 0.35 or narrative_confirmed) and net_flow < -0.5:
                pattern = ADVERSARIAL_PATTERNS["borrow_good_news_to_sell"]
                alert_text = pattern["alert"].format(net_out=abs(net_flow))
                self._apply_pattern(result, "borrow_good_news_to_sell", pattern, alert_text)

            # ── 检测模式2：利空逆向吸筹 ──
            elif news_sentiment_score < -0.3 and net_flow > 0.3 and active_buy_rate > 55:
                pattern = ADVERSARIAL_PATTERNS["buy_dip_on_bad_news"]
                alert_text = pattern["alert"].format(net_in=net_flow)
                self._apply_pattern(result, "buy_dip_on_bad_news", pattern, alert_text)

            # ── 检测模式3：政策利好竞价封单崩塌 ──
            if (news_sentiment_score > 0.5 or narrative_confirmed) and seal_trend == "collapsing":
                pattern = ADVERSARIAL_PATTERNS["seal_collapse_on_policy"]
                alert_text = pattern["alert"]
                self._apply_pattern(result, "seal_collapse_on_policy", pattern, alert_text)

            # ── 检测模式4：高位连板+赚钱效应衰减 ──
            if consecutive_boards >= 3 and money_effect_score > 0 and money_effect_score < 35:
                pattern = ADVERSARIAL_PATTERNS["high_board_declining_effect"]
                alert_text = pattern["alert"].format(boards=consecutive_boards, money_eff=money_effect_score)
                self._apply_pattern(result, "high_board_declining_effect", pattern, alert_text)

        except Exception as e:
            log(f"  ⚠️ [Adversarial] detect_from_kpl 失败({ts_code}): {e}", module=MODULE)

        # 汇总文本
        if result["alerts"]:
            result["adversarial_text"] = "\n".join(result["alerts"])
        
        return result

    def detect_from_text(self, ts_code: str, extras: dict) -> dict:
        """
        文本模式（fallback）：从 extras 字段的文本内容关键词匹配
        适用于无法直接调用 KPL 的场景（例如 ContextBuilder 内部调用）
        """
        result = {
            "triggered_patterns": [],
            "alerts": [],
            "bear_score_adj": 0,
            "action_override": None,
            "adversarial_text": "",
        }

        sentiment_text = extras.get("news_sentiment_text", "")
        is_positive_news = "偏正面" in sentiment_text
        is_negative_news = "偏负面" in sentiment_text
        news_score = self._extract_sentiment_score(sentiment_text)

        kpl_text = str(extras.get("kpl_context", "")) + str(extras.get("_kpl_red_ball_raw", ""))
        has_outflow = any(kw in kpl_text for kw in ["净流出", "大额流出", "持续流出", "主动卖占"])
        has_inflow = any(kw in kpl_text for kw in ["净流入", "大额流入", "持续流入", "主动买占"])
        seal_collapsing = any(kw in kpl_text for kw in ["封单减少", "封单崩", "快速撤单"])

        # 模式1：借利好出货
        if is_positive_news and has_outflow:
            pattern = ADVERSARIAL_PATTERNS["borrow_good_news_to_sell"]
            alert_text = "⛔【高危·借利好出货】消息面利好但KPL资金显示净流出，警惕主力派发"
            self._apply_pattern(result, "borrow_good_news_to_sell", pattern, alert_text)

        # 模式2：利空逆向
        elif is_negative_news and has_inflow:
            pattern = ADVERSARIAL_PATTERNS["buy_dip_on_bad_news"]
            alert_text = "💡【逆向机会】消息偏空但资金净流入，关注超跌反弹"
            self._apply_pattern(result, "buy_dip_on_bad_news", pattern, alert_text)

        # 模式3：封单崩塌
        if is_positive_news and seal_collapsing:
            pattern = ADVERSARIAL_PATTERNS["seal_collapse_on_policy"]
            alert_text = "⚠️【注意】利好消息+竞价封单减少，警惕高开低走"
            self._apply_pattern(result, "seal_collapse_on_policy", pattern, alert_text)

        if result["alerts"]:
            result["adversarial_text"] = "\n".join(result["alerts"])

        return result

    # ────────────────────────────────────────────────
    # 内部辅助方法
    # ────────────────────────────────────────────────

    def _apply_pattern(self, result: dict, pattern_key: str, pattern: dict, alert_text: str):
        """应用一个检测到的对抗模式"""
        result["triggered_patterns"].append(pattern_key)
        result["alerts"].append(alert_text)
        result["bear_score_adj"] += pattern["bear_score_adj"]
        # action_override：优先级 REJECT > WATCH > None
        if pattern["action_override"] == "REJECT":
            result["action_override"] = "REJECT"
        elif pattern["action_override"] == "WATCH" and result["action_override"] != "REJECT":
            result["action_override"] = "WATCH"

    def _get_seal_trend(self, kpl_client, stock_id: str) -> str:
        """
        判断竞价封单趋势（increasing/stable/collapsing）
        通过比较当前封单量与前5分钟均值
        """
        try:
            bid_data = kpl_client.get_auction_bid(stock_id)
            if not bid_data:
                return "unknown"
            # KPL 竞价逐笔，检查封单量趋势
            if isinstance(bid_data, dict):
                # 如果有封单序列，计算趋势
                seals = bid_data.get("seal_list", bid_data.get("sealVol", []))
                if isinstance(seals, list) and len(seals) >= 3:
                    recent = seals[-3:]
                    if recent[-1] > recent[0] * 1.2:
                        return "increasing"
                    elif recent[-1] < recent[0] * 0.8:
                        return "collapsing"
                    return "stable"
            return "stable"
        except Exception:
            return "unknown"

    def _get_money_effect_score(self, kpl_client) -> float:
        """获取市场赚钱效应评分（0-100，越高越好）"""
        try:
            data = kpl_client.get_money_effect()
            if data and isinstance(data, dict):
                # 不同接口返回格式不同，尝试多个字段名
                score = data.get("score", data.get("effect_score", data.get("moneyEffect", 0)))
                return float(score or 0)
            elif data and isinstance(data, list) and len(data) > 0:
                item = data[0]
                if isinstance(item, dict):
                    score = item.get("score", item.get("effect_score", 0))
                    return float(score or 0)
        except Exception:
            pass
        return 50.0  # 默认中性

    def _get_consecutive_boards(self, kpl_client, stock_id: str) -> int:
        """获取该股连板数"""
        try:
            pool = kpl_client.get_limit_up_pool()
            if pool and isinstance(pool, dict):
                items = pool.get("list", pool.get("data", []))
            elif pool and isinstance(pool, list):
                items = pool
            else:
                return 0
            for item in items:
                if isinstance(item, dict):
                    code = item.get("code", item.get("ts_code", item.get("stockCode", "")))
                    if stock_id in str(code):
                        boards = item.get("consecutiveDays", item.get("lianban", item.get("consecutive", 0)))
                        return int(boards or 0)
        except Exception:
            pass
        return 0

    def _extract_sentiment_score(self, text: str) -> float:
        """从文本中解析情绪评分"""
        import re
        match = re.search(r"情感(?:偏正面|偏负面|中性)\(([+-]?\d+\.\d+)\)", text)
        if match:
            return float(match.group(1))
        if "偏正面" in text:
            return 0.5
        if "偏负面" in text:
            return -0.5
        return 0.0


# ──────────────────────────────────────────────────
# 自测
# ──────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 60)
    print("🧪 AdversarialDetector 文本模式自测")
    print("=" * 60)

    detector = AdversarialDetector()

    # 测试用例1：借利好出货
    print("\n📋 测试1：借利好出货场景")
    extras1 = {
        "news_sentiment_text": "📰 舆情(5条相关): 情感偏正面(0.85) | 政策重大利好，行业需求爆发",
        "kpl_context": "KPL大单: 净流出2.3亿 主动卖62% 趋势:持续流出",
    }
    result1 = detector.detect_from_text("600519.SH", extras1)
    print(f"  触发模式: {result1['triggered_patterns']}")
    print(f"  告警: {result1['alerts']}")
    print(f"  bear_adj: {result1['bear_score_adj']}, override: {result1['action_override']}")

    # 测试用例2：利空逆向
    print("\n📋 测试2：利空逆向吸筹场景")
    extras2 = {
        "news_sentiment_text": "📰 舆情(2条相关): 情感偏负面(-0.65) | 行业监管趋严",
        "kpl_context": "KPL大单: 净流入1.8亿 主动买71% 趋势:持续流入",
    }
    result2 = detector.detect_from_text("300124.SZ", extras2)
    print(f"  触发模式: {result2['triggered_patterns']}")
    print(f"  告警: {result2['alerts']}")
    print(f"  bear_adj: {result2['bear_score_adj']}, override: {result2['action_override']}")

    # 测试用例3：无对抗信号（正常情况）
    print("\n📋 测试3：无对抗信号（正常看多）")
    extras3 = {
        "news_sentiment_text": "📰 舆情(3条): 情感偏正面(0.60) | 业绩超预期",
        "kpl_context": "KPL大单: 净流入0.8亿 主动买58%",
    }
    result3 = detector.detect_from_text("000001.SZ", extras3)
    print(f"  触发模式: {result3['triggered_patterns']} (期望: 空列表)")
    print(f"  bear_adj: {result3['bear_score_adj']} (期望: 0)")

    print("\n✅ 文本模式自测完成")
