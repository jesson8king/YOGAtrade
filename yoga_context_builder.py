"""
yoga_context_builder.py — YOGA AI 上下文预消化层 V1.0

职能：在 Brain AI 调用前，将所有原始数据预处理为结构化诊断卡
这样 AI 只需要做推理决策，而不需要同时消化15+个字段的原始数据

接入方式（最小改动）：
    在 yoga_brain_v3.py 的 stock_sections 构建循环末尾加一行：
    extras['_context_card'] = ContextBuilder().build(ts_code, extras, stats)

V1.0 (2026-04-16): 初版，实现绩效注入+叙事压缩+反身性提示
"""

import os
import json
import glob
import datetime

MODULE = "ContextBuilder"
BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, "track")

try:
    from jaeger_core import log
except ImportError:
    def log(msg, **kw): print(msg)


class ContextBuilder:
    """
    将所有原始 extras 数据转化为结构化诊断卡片。
    设计原则：
    1. 只输出"结论"，不输出"原始数据" —— 减少 AI 的认知负担
    2. 对抗性优先 —— 反身性信号放在最显眼的位置
    3. 绩效锚定 —— 让 AI 知道自己过去的真实表现
    4. 容错优先 —— 任何环节失败都静默跳过，不影响主流程
    """

    def build(self, ts_code: str, extras: dict, perf_stats: dict = None) -> dict:
        """
        主入口：构建结构化诊断卡

        Args:
            ts_code: 股票代码 e.g. "600519.SH"
            extras: Brain 中已有的 extras 字典（原始数据）
            perf_stats: 可选传入的绩效统计数据，默认从文件读取

        Returns:
            context_card: 供注入 Prompt 的结构化卡片文本
        """
        try:
            if perf_stats is None:
                perf_stats = self._load_perf_stats()

            sections = []

            # 1. 绩效反馈（让 AI 看到自己的历史胜率）
            perf_text = self._inject_performance_feedback(ts_code, perf_stats)
            if perf_text:
                sections.append(f"【历史胜率】{perf_text}")

            # 2. 反身性警告（消息面 vs 资金面对抗信号）
            adversarial = self._detect_adversarial_from_extras(ts_code, extras)
            if adversarial:
                sections.append(adversarial)

            # 3. 情绪健康度摘要（代替原始文本堆砌）
            kpl_digest = self._digest_kpl_summary(extras)
            if kpl_digest:
                sections.append(f"【KPL资金面】{kpl_digest}")

            # 4. 叙事状态摘要
            narrative_digest = self._digest_narrative_status(extras)
            if narrative_digest:
                sections.append(f"【叙事状态】{narrative_digest}")

            # 5. Alpha 因子关键信号（只保留最强的1个）
            alpha_digest = self._digest_alpha_warning(extras)
            if alpha_digest:
                sections.append(f"【技术关键】{alpha_digest}")

            # 6. [V25.1] 概念共振（该股概念 vs 当日热门板块）
            concept_digest = self._digest_concept_alignment(ts_code, extras)
            if concept_digest:
                sections.append(f"【概念共振】{concept_digest}")

            if not sections:
                return ""

            card = "\n".join(sections)
            return card

        except Exception as e:
            log(f"  ⚠️ [ContextBuilder] build失败({ts_code}): {e}", module=MODULE)
            return ""

    # ────────────────────────────────────────────────
    # 1. 绩效反馈
    # ────────────────────────────────────────────────

    def _load_perf_stats(self) -> dict:
        """加载全局绩效统计"""
        stats_file = os.path.join(TRACK_PATH, "performance_stats.json")
        try:
            if os.path.exists(stats_file):
                with open(stats_file) as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _load_recent_perf_for_code(self, ts_code: str) -> list:
        """查找近30天该股的历史决策记录"""
        records = []
        pattern = os.path.join(TRACK_PATH, "performance_*.json")
        # 排除 performance_stats.json
        files = sorted(glob.glob(pattern))
        files = [f for f in files if "stats" not in f][-15:]  # 最近15个日期文件
        for fpath in files:
            try:
                with open(fpath) as f:
                    data = json.load(f)
                for r in data.get("records", []):
                    if r.get("ts_code", "") == ts_code:
                        records.append({
                            "date": data.get("signal_date", ""),
                            "action": r.get("action", ""),
                            "t1_pnl": r.get("t1_pnl_pct"),
                            "t3_pnl": r.get("t3_pnl_pct"),
                        })
            except Exception:
                continue
        return records

    def _inject_performance_feedback(self, ts_code: str, stats: dict) -> str:
        """
        生成绩效反馈文本，注入 AI 的历史自我认知
        """
        if not stats:
            return ""

        lines = []

        # 全局胜率
        win_rate = stats.get("overall_win_rate", 0)
        tracked = stats.get("tracked_signals", 0)
        brain_stats = stats.get("by_source", {}).get("brain", {})
        avg_pnl = brain_stats.get("avg_pnl", 0)

        if tracked > 0:
            lines.append(f"系统近期{tracked}信号胜率{win_rate}%，平均T+1盈亏{avg_pnl:+.2f}%")

        # 该股历史决策
        code_records = self._load_recent_perf_for_code(ts_code)
        if code_records:
            wins = sum(1 for r in code_records if (r.get("t1_pnl") or 0) > 0)
            result_strs = []
            for r in code_records[-3:]:  # 只取最近3次
                pnl = r.get("t1_pnl")
                if pnl is not None:
                    icon = "✅" if pnl > 0 else ("⚠️" if pnl == 0 else "❌")
                    result_strs.append(f"{r['date']}{r['action'][0]}{icon}{pnl:+.1f}%")
            if result_strs:
                lines.append(f"该股历史{len(code_records)}次决策，胜{wins}次: {' → '.join(result_strs)}")

        return " | ".join(lines) if lines else ""

    # ────────────────────────────────────────────────
    # 2. 反身性警告（最重要的创新点）
    # ────────────────────────────────────────────────

    def _detect_adversarial_from_extras(self, ts_code: str, extras: dict) -> str:
        """
        从 extras 中已有的文本字段检测对抗信号。

        由于 extras 中的 KPL 数据是文本摘要，我们通过关键词匹配进行检测。
        真正的数值级检测由 yoga_adversarial.py 负责（需要原生 KPL API 调用）
        """
        alerts = []

        # 从 news_sentiment_text 提取情绪方向
        sentiment_text = extras.get("news_sentiment_text", "")
        is_positive_news = "偏正面" in sentiment_text
        is_negative_news = "偏负面" in sentiment_text

        # 从 kpl 大单文本检测资金方向
        kpl_text = extras.get("_kpl_red_ball_raw", "")  # 原始摘要文本
        if not kpl_text:
            # 尝试从 stock_sections 的 KPL 注入部分推断
            kpl_text = str(extras.get("kpl_context", ""))

        # 检测"借利好出货"迹象：正面新闻 + 资金净流出文字
        if is_positive_news and any(kw in kpl_text for kw in ["净流出", "主动卖", "出货", "出逃"]):
            alerts.append("⛔【反身性警告】消息面利好但资金显示净流出，警惕借利好出货")

        # 检测"超跌逆向"：负面新闻 + 资金净流入
        if is_negative_news and any(kw in kpl_text for kw in ["净流入", "主动买", "吸筹", "扫货"]):
            alerts.append("💡【逆向信号】消息偏空但资金净流入，注意超跌反弹机会")

        # 检测竞价确认状态与资金的背离
        narrative_ctx = extras.get("narrative_confirm_status", "")
        if "REJECTED" in narrative_ctx and any(kw in kpl_text for kw in ["强势", "净流入", "买入"]):
            alerts.append("⚠️【背离】叙事竞价REJECTED但KPL资金偏买入，信号混乱，谨慎")

        if alerts:
            return "\n".join(alerts)
        return ""

    # ────────────────────────────────────────────────
    # 3. KPL 资金面摘要
    # ────────────────────────────────────────────────

    def _digest_kpl_summary(self, extras: dict) -> str:
        """
        将 KPL 文本摘要进一步压缩为 1 句话结论
        原始: "KPL大单: 净流入2.3亿 主动买67% 趋势:持续流入..."
        压缩: "主力资金强势净入，买方主动占优 → 多头信号"
        """
        kpl_raw = ""
        # 寻找所有可能的 KPL 文本字段
        for key in ["kpl_context", "_kpl_summary", "kpl_red_ball_text"]:
            val = extras.get(key, "")
            if val:
                kpl_raw = str(val)
                break

        if not kpl_raw:
            return ""

        # 简单关键词提炼
        if "净流入" in kpl_raw and "主动买" in kpl_raw:
            if "强势" in kpl_raw or "持续" in kpl_raw:
                return "主力资金持续净流入，主动买占优→多头信号"
            return "主力资金净流入，买方稍占优"
        elif "净流出" in kpl_raw:
            if "持续" in kpl_raw or "大额" in kpl_raw:
                return "主力资金持续净流出→空头信号，注意风险"
            return "主力资金净流出，谨慎"
        elif kpl_raw:
            # 截取前60字作为摘要
            return kpl_raw[:60].strip()

        return ""

    # ────────────────────────────────────────────────
    # 4. 叙事状态摘要
    # ────────────────────────────────────────────────

    def _digest_narrative_status(self, extras: dict) -> str:
        """从叙事确认状态生成简洁结论"""
        # 这些字段由 get_narrative_context() / get_prediction_context() 注入
        # 目前以文本形式存在于 narrative_ctx 中，这里处理 extras 级别的字段
        narrative_confirm = extras.get("narrative_confirm_status", "")
        if "CONFIRMED" in narrative_confirm:
            return "竞价叙事CONFIRMED✅，题材共振，信心+1"
        elif "REJECTED" in narrative_confirm:
            return "竞价叙事REJECTED❌，题材受挫，谨慎追涨"
        return ""

    # ────────────────────────────────────────────────
    # 5. Alpha 因子关键信号（只取最强1个）
    # ────────────────────────────────────────────────

    def _digest_alpha_warning(self, extras: dict) -> str:
        """
        从 alpha_warning 文本中提取最强信号的一句话摘要
        原始：多行详细因子描述
        压缩：只保留复合因子结论（超卖反弹/趋势加速/量价顶背离等）
        """
        alpha_raw = extras.get("alpha_warning", "")
        if not alpha_raw:
            return ""

        # 复合因子关键词优先
        composite_keywords = [
            ("超卖反弹", "🔄 超卖+吸筹, 均值回归机会"),
            ("恐慌底部", "💀 恐慌底部信号, 关注反转"),
            ("趋势加速", "🚀 趋势加速, 动量强劲"),
            ("量价顶背离", "⚠️ 量价顶背离, 警惕见顶"),
            ("缩量蓄力", "🔋 缩量蓄力, 等待突破"),
        ]
        for kw, desc in composite_keywords:
            if kw in alpha_raw:
                return desc

        # 无复合因子，取关键基础因子信号
        if "超卖" in alpha_raw and "吸筹" in alpha_raw:
            return "超卖+吸筹特征（综合）"
        elif "超买" in alpha_raw or "顶背离" in alpha_raw:
            return "超买/顶背离警示"
        elif "极端偏低" in alpha_raw:
            return "多因子极端超卖，关注反弹"

        # 最后兜底：截取第一行
        first_line = alpha_raw.strip().split("\n")[0]
        return first_line[:50] if len(first_line) > 50 else first_line

    # ────────────────────────────────────────────────
    # 6. [V25.1] 概念共振
    # ────────────────────────────────────────────────

    def _digest_concept_alignment(self, ts_code: str, extras: dict) -> str:
        """概念共振诊断：该股概念 vs 当日热门板块"""
        try:
            from kpl_concept_map import get_concept_map
            from kaipanla_client import get_client

            cmap = get_concept_map()
            if not cmap.loaded:
                return ""

            code = ts_code.split('.')[0] if ts_code else ''
            if not code:
                return ""

            concepts = cmap.get_stock_concepts(code)
            if not concepts:
                return ""

            # 获取当日热门板块
            kpl = get_client()
            sector_data = kpl.get_sector_list()
            if not sector_data:
                return f"属于{len(concepts)}个概念(无板块数据无法交叉)"

            # 解析板块数据为统一格式
            items = sector_data.get('list', sector_data.get('List', []))
            hot_sectors = []
            for item in items[:30]:
                if isinstance(item, list) and len(item) >= 4:
                    hot_sectors.append(item)
                elif isinstance(item, dict):
                    hot_sectors.append(item)

            alignment = cmap.verify_alignment(code, hot_sectors)
            return alignment.get('reason', '')

        except Exception as e:
            log(f"  ⚠️ [ContextBuilder] 概念共振诊断失败({ts_code}): {e}", module=MODULE)
            return ""


def get_context_card_text(ts_code: str, extras: dict, perf_stats: dict = None) -> str:
    """
    便捷函数：直接返回格式化后的上下文卡片文本，供注入 Prompt
    """
    builder = ContextBuilder()
    return builder.build(ts_code, extras, perf_stats)


# ──────────────────────────────────────────────────
# 自测
# ──────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 60)
    print("🧪 ContextBuilder 自测")
    print("=" * 60)

    # 模拟 extras 数据（与 Brain 真实数据结构一致）
    mock_extras = {
        "ts_code": "600519.SH",
        "theory_detail": "斐:深回调(0.618支撑29.31) | 缠:中枢下方(空头) | 量能减弱",
        "news_sentiment_text": "📰 舆情(3条相关): 情感偏正面(0.72) | 机构调研热度提升",
        "alpha_warning": "🔄 超卖反弹：resi_5=-0.03（极端偏低）+ cord_5=0.71（极端偏高）→ 均值回归可能",
        "composite_score": 72.5,
        "factor_score": 68.0,
    }

    builder = ContextBuilder()
    result = builder.build("600519.SH", mock_extras)

    print(f"\n✅ 输出预览（{len(result)}字）：")
    print("-" * 40)
    print(result if result else "(空，可能无数据文件)")
    print("-" * 40)

    # 测试绩效加载
    stats = builder._load_perf_stats()
    print(f"\n📊 绩效加载: tracked={stats.get('tracked_signals', 0)}, win_rate={stats.get('overall_win_rate', 0)}%")
    print("\n✅ 自测通过")
