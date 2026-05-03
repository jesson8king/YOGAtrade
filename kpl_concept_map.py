#!/usr/bin/env python3
"""
kpl_concept_map.py — KPL 概念映射引擎
YOGA V25.1 | 2026-04-25

核心能力：
  1. CSV 静态加载：5129股×686概念 双向索引（<50ms 启动）
  2. API 实时查询：个股概念+正宗度（GetConceptJXBKw23）
  3. 概念热度评分：当日板块涨幅×概念覆盖度 → 热度分
  4. 选股交叉验证：候选股是否属于当日热门概念
  5. 批量评分：对 Top10 候选股批量打概念分

数据源：
  - 静态：jaeger_base/data/kpl_concepts.csv（GBK编码，5130行）
  - 实时：kaipanla_client.get_stock_f10_concepts()
"""

import os
import csv
import json
import time
import logging
from typing import Dict, List, Optional, Tuple
from collections import defaultdict

logger = logging.getLogger("kpl_concept_map")

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(BASE_PATH, "data", "kpl_concepts.csv")

# ═══════════════════════════════════════════════════════════════
#  核心类
# ═══════════════════════════════════════════════════════════════

class ConceptMap:
    """
    KPL 概念映射引擎 — YOGA 选股交叉验证核心

    内存结构：
      _stock_to_concepts: {股票代码: [概念1, 概念2, ...]}
      _concept_to_stocks: {概念名: [股票代码1, 股票代码2, ...]}
      _stock_info:        {股票代码: {name, concepts, popularity, ...全字段}}
    """

    def __init__(self, csv_path: str = None):
        self._csv_path = csv_path or CSV_PATH
        self._stock_to_concepts: Dict[str, List[str]] = {}
        self._concept_to_stocks: Dict[str, List[str]] = defaultdict(list)
        self._stock_info: Dict[str, dict] = {}
        self._concept_count = 0
        self._loaded = False
        self._load_csv()

    def _load_csv(self):
        """加载 CSV，构建双向索引"""
        if not os.path.exists(self._csv_path):
            logger.warning(f"[ConceptMap] CSV 不存在: {self._csv_path}")
            return

        start = time.time()
        try:
            with open(self._csv_path, "r", encoding="gbk") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    code = row.get("股票代码", "").strip()
                    name = row.get("股票名称", "").strip()
                    concept_str = row.get("完整概念", "").strip()

                    if not code:
                        continue

                    # 概念用中文顿号分隔
                    concepts = [c.strip() for c in concept_str.split("、") if c.strip()] if concept_str else []

                    self._stock_to_concepts[code] = concepts
                    for c in concepts:
                        self._concept_to_stocks[c].append(code)

                    # 保存完整行信息
                    self._stock_info[code] = {
                        "code": code,
                        "name": name,
                        "concepts": concepts,
                        "board_info": row.get("几天几板", ""),
                        "pct_chg": _safe_float(row.get("当前涨幅", "")),
                        "real_circ": _safe_float(row.get("实际流通", "")),
                        "real_turnover": _safe_float(row.get("实际换手", "")),
                        "volume_ratio": _safe_float(row.get("量比", "")),
                        "interval_net": _safe_float(row.get("区间净额", "")),
                        "interval_amount": _safe_float(row.get("区间成交", "")),
                        "popularity": _safe_float(row.get("人气", "")),
                        "popularity_change": _safe_float(row.get("人气变化", "")),
                        "price": _safe_float(row.get("价格", "")),
                        "main_buy": _safe_float(row.get("主力买", "")),
                        "main_sell": _safe_float(row.get("主力卖", "")),
                        "total_mv": _safe_float(row.get("总市值", "")),
                        "circ_mv": _safe_float(row.get("流通市值", "")),
                        "buy_pct": _safe_float(row.get("买成占比", "")),
                        "sell_pct": _safe_float(row.get("卖成占比", "")),
                        "net_pct": _safe_float(row.get("净成占比", "")),
                        "turnover_rate": _safe_float(row.get("换手率", "")),
                        "amplitude": _safe_float(row.get("振幅", "")),
                    }

            self._concept_count = len(self._concept_to_stocks)
            self._loaded = True
            ms = round((time.time() - start) * 1000)
            logger.info(
                f"[ConceptMap] 加载完成: {len(self._stock_to_concepts)} 只股票, "
                f"{self._concept_count} 个概念, 耗时 {ms}ms"
            )
        except Exception as e:
            logger.error(f"[ConceptMap] CSV 加载失败: {e}")

    # ── 静态查询 ─────────────────────────────────────

    def get_stock_concepts(self, code: str) -> List[str]:
        """查某只股票的所有概念"""
        code = code.split(".")[0]  # 兼容 '300750.SZ' 格式
        return self._stock_to_concepts.get(code, [])

    def get_concept_stocks(self, concept: str) -> List[str]:
        """查某概念下的所有股票代码"""
        return self._concept_to_stocks.get(concept, [])

    def get_stock_info(self, code: str) -> Optional[dict]:
        """返回完整行数据（含人气/换手/区间净额等25个字段）"""
        code = code.split(".")[0]
        return self._stock_info.get(code)

    def get_stock_name(self, code: str) -> str:
        """查股票名称"""
        info = self.get_stock_info(code)
        return info["name"] if info else ""

    def find_stocks_by_concept_fuzzy(self, keyword: str) -> List[str]:
        """模糊查找：概念名中包含关键词的所有股票"""
        result = set()
        for concept, stocks in self._concept_to_stocks.items():
            if keyword in concept:
                result.update(stocks)
        return list(result)

    def get_common_concepts(self, code1: str, code2: str) -> List[str]:
        """查两只股票的共同概念"""
        c1 = set(self.get_stock_concepts(code1))
        c2 = set(self.get_stock_concepts(code2))
        return list(c1 & c2)

    def get_top_concepts(self, n: int = 20) -> List[Tuple[str, int]]:
        """按覆盖股票数排序，返回 Top N 概念"""
        ranked = sorted(
            self._concept_to_stocks.items(),
            key=lambda x: len(x[1]),
            reverse=True,
        )
        return [(name, len(stocks)) for name, stocks in ranked[:n]]

    # ── 核心方法：概念热度评分 ────────────────────────

    def score_concept_heat(
        self,
        stock_concepts: List[str],
        hot_sectors: List[dict],
    ) -> dict:
        """
        计算概念热度评分

        Args:
            stock_concepts: 该股的概念列表
            hot_sectors: 当日热门板块数据（来自 kpl.get_sector_list()）
                         格式: [{'name': '固态电池', 'pct': 5.2, ...}, ...]

        Returns:
            {
                'heat_score': 0-100,
                'hot_matches': [{'concept': '固态电池', 'sector_pct': 5.2}, ...],
                'cold_count': 未命中的概念数,
                'summary': '属于[固态电池/储能]，板块涨+3.2%→强共振'
            }
        """
        if not stock_concepts or not hot_sectors:
            return {"heat_score": 0, "hot_matches": [], "cold_count": len(stock_concepts or []), "summary": ""}

        # 构建板块名→涨幅映射
        sector_map = {}
        for s in hot_sectors:
            if isinstance(s, dict):
                name = s.get("name", "")
                pct = s.get("pct", 0)
                if name:
                    sector_map[name] = float(pct) if pct else 0
            elif isinstance(s, list) and len(s) >= 4:
                # KPL 原始列表格式: [code, name, _, pct, ...]
                name = str(s[1])
                pct = float(s[3]) if s[3] else 0
                sector_map[name] = pct

        # 匹配：概念名 ⊂ 板块名 或 板块名 ⊂ 概念名
        hot_matches = []
        for concept in stock_concepts:
            for sector_name, pct in sector_map.items():
                if concept in sector_name or sector_name in concept:
                    hot_matches.append({
                        "concept": concept,
                        "sector": sector_name,
                        "sector_pct": pct,
                    })
                    break

        # 评分
        if not hot_matches:
            return {
                "heat_score": 10,
                "hot_matches": [],
                "cold_count": len(stock_concepts),
                "summary": f"概念({len(stock_concepts)}个)均未命中当日热门板块",
            }

        # 最高涨幅的匹配概念
        best = max(hot_matches, key=lambda x: x["sector_pct"])
        avg_pct = sum(m["sector_pct"] for m in hot_matches) / len(hot_matches)

        # 评分公式：匹配数×25 + 最佳涨幅×10，上限100
        score = min(100, len(hot_matches) * 25 + best["sector_pct"] * 10)
        score = max(0, int(score))

        # 摘要
        match_names = [m["concept"] for m in hot_matches[:3]]
        summary = f"属于[{'／'.join(match_names)}]，板块涨{best['sector_pct']:+.1f}%"
        if score >= 70:
            summary += "→强共振🔥"
        elif score >= 40:
            summary += "→中等共振"
        else:
            summary += "→弱共振"

        return {
            "heat_score": score,
            "hot_matches": hot_matches,
            "cold_count": len(stock_concepts) - len(hot_matches),
            "summary": summary,
        }

    # ── 核心方法：选股交叉验证 ────────────────────────

    def verify_alignment(self, code: str, hot_sectors: List[dict]) -> dict:
        """
        验证候选股是否属于当日热门概念

        Args:
            code: 股票代码
            hot_sectors: 热门板块列表

        Returns:
            {
                'aligned': bool,  # 是否对齐热门概念
                'score': 0-100,
                'concepts': ['固态电池', '储能'],
                'reason': '属于[固态电池]涨+3.2%→强共振'
            }
        """
        code = code.split(".")[0]
        concepts = self.get_stock_concepts(code)
        if not concepts:
            return {
                "aligned": False, "score": 0,
                "concepts": [], "reason": "概念映射表中无此股票",
            }

        heat = self.score_concept_heat(concepts, hot_sectors)
        return {
            "aligned": heat["heat_score"] >= 40,
            "score": heat["heat_score"],
            "concepts": concepts,
            "reason": heat["summary"],
        }

    # ── 批量方法 ─────────────────────────────────────

    def batch_score(self, codes: List[str], hot_sectors: List[dict]) -> List[dict]:
        """
        批量对候选股评分，返回按 heat_score 降序排列的结果

        Returns: [{'code': '300750', 'name': '宁德时代', 'heat_score': 85, 'reason': '...'}]
        """
        results = []
        for code in codes:
            code = code.split(".")[0]
            alignment = self.verify_alignment(code, hot_sectors)
            name = self.get_stock_name(code)
            results.append({
                "code": code,
                "name": name,
                "heat_score": alignment["score"],
                "aligned": alignment["aligned"],
                "concepts": alignment["concepts"][:5],
                "reason": alignment["reason"],
            })
        results.sort(key=lambda x: x["heat_score"], reverse=True)
        return results

    def score_concept_heat_market(self, sector_data: dict) -> str:
        """
        生成全市场概念热力摘要（供 Brain 市场级注入）

        Args:
            sector_data: kpl.get_sector_list() 的原始返回

        Returns:
            摘要文本，如 "今日Top3热门概念: 固态电池(+5.2%,780股)、机器人(+3.1%,680股)、AI(+2.8%,1180股)"
        """
        if not sector_data:
            return ""

        # 解析板块数据
        items = sector_data.get("list", sector_data.get("List", []))
        if not items:
            return ""

        top_sectors = []
        for item in items[:15]:
            if isinstance(item, list) and len(item) >= 4:
                name = str(item[1])
                pct = float(item[3]) if item[3] else 0
                # 查该概念下有多少只股票
                stock_count = len(self._concept_to_stocks.get(name, []))
                if stock_count == 0:
                    # 模糊匹配
                    for concept_name, stocks in self._concept_to_stocks.items():
                        if name in concept_name or concept_name in name:
                            stock_count = max(stock_count, len(stocks))
                top_sectors.append({"name": name, "pct": pct, "count": stock_count})

        if not top_sectors:
            return ""

        # 取涨幅最高的3个
        top_sectors.sort(key=lambda x: x["pct"], reverse=True)
        top3 = top_sectors[:3]
        parts = [f"{s['name']}({s['pct']:+.1f}%,{s['count']}股)" for s in top3]
        return f"今日Top3热门: {'、'.join(parts)}"

    # ── 属性 ─────────────────────────────────────────

    @property
    def loaded(self) -> bool:
        return self._loaded

    @property
    def stock_count(self) -> int:
        return len(self._stock_to_concepts)

    @property
    def concept_count(self) -> int:
        return self._concept_count


# ═══════════════════════════════════════════════════════════════
#  工具函数
# ═══════════════════════════════════════════════════════════════

def _safe_float(val) -> float:
    """安全转浮点"""
    try:
        return float(val) if val else 0.0
    except (ValueError, TypeError):
        return 0.0


# ═══════════════════════════════════════════════════════════════
#  单例
# ═══════════════════════════════════════════════════════════════

_map_instance = None


def get_concept_map(csv_path: str = None) -> ConceptMap:
    """获取全局单例 ConceptMap"""
    global _map_instance
    if _map_instance is None:
        _map_instance = ConceptMap(csv_path)
    return _map_instance


# ═══════════════════════════════════════════════════════════════
#  自测
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import sys

    print("=" * 60)
    print("  KPL 概念映射引擎 — 自测")
    print("=" * 60)

    cmap = ConceptMap()
    print(f"\n📊 加载状态: {'✅' if cmap.loaded else '❌'}")
    print(f"   股票数: {cmap.stock_count}")
    print(f"   概念数: {cmap.concept_count}")

    # 测试1: 查询个股概念
    test_codes = ["300750", "600519", "000001", "300059"]
    print(f"\n{'='*40}")
    print("🔍 个股概念查询:")
    for code in test_codes:
        concepts = cmap.get_stock_concepts(code)
        name = cmap.get_stock_name(code)
        print(f"  {code}({name}): {', '.join(concepts[:6])}{'...' if len(concepts) > 6 else ''} ({len(concepts)}个)")

    # 测试2: 概念覆盖排名
    print(f"\n{'='*40}")
    print("📈 Top 10 概念（覆盖股票数）:")
    for name, count in cmap.get_top_concepts(10):
        print(f"  {name}: {count} 只")

    # 测试3: 概念反查
    print(f"\n{'='*40}")
    print("🔄 概念反查 [固态电池]:")
    gdt_stocks = cmap.get_concept_stocks("固态电池")
    for code in gdt_stocks[:8]:
        name = cmap.get_stock_name(code)
        print(f"  {code}({name})")
    print(f"  ... 共 {len(gdt_stocks)} 只")

    # 测试4: 模糊查找
    print(f"\n{'='*40}")
    print("🔎 模糊查找 '机器人':")
    robot_stocks = cmap.find_stocks_by_concept_fuzzy("机器人")
    print(f"  匹配到 {len(robot_stocks)} 只股票")

    # 测试5: 热度评分（模拟）
    print(f"\n{'='*40}")
    print("🔥 概念热度评分（模拟）:")
    mock_sectors = [
        ["801001", "固态电池", "", 5.2],
        ["801002", "机器人概念", "", 3.1],
        ["801003", "人工智能", "", 2.8],
    ]
    for code in ["300750", "600519"]:
        concepts = cmap.get_stock_concepts(code)
        name = cmap.get_stock_name(code)
        heat = cmap.score_concept_heat(concepts, mock_sectors)
        print(f"  {code}({name}): 热度={heat['heat_score']} | {heat['summary']}")

    # 测试6: 选股交叉验证
    print(f"\n{'='*40}")
    print("✅ 选股交叉验证:")
    for code in ["300750", "600519", "000001"]:
        result = cmap.verify_alignment(code, mock_sectors)
        name = cmap.get_stock_name(code)
        icon = "✅" if result["aligned"] else "❌"
        print(f"  {icon} {code}({name}): score={result['score']} | {result['reason']}")

    print(f"\n{'='*60}")
    print("✅ 自测完成")
