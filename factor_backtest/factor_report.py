"""
因子回测系统 — 报告生成模块
生成 Markdown 格式的回测报告
"""
import os
import json
import logging
import pandas as pd
import numpy as np
from datetime import datetime

import factor_config as cfg

logger = logging.getLogger("factor_report")


class FactorReport:
    """生成 Markdown 格式的回测报告"""

    def __init__(self, backtest_results: dict, analysis_results: dict,
                 start_date: str, end_date: str):
        self.bt = backtest_results
        self.analysis = analysis_results
        self.start_date = start_date
        self.end_date = end_date

    def generate(self) -> str:
        """生成完整报告"""
        sections = [
            self._header(),
            self._data_overview(),
            self._factor_ranking(),
            self._ic_analysis(),
            self._effective_factors(),
            self._composite_model(),
            self._group_details(),
            self._recommendations(),
        ]
        return "\n\n".join(sections)

    def save(self, filepath: str = None):
        """保存报告到文件"""
        if filepath is None:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filepath = os.path.join(cfg.REPORT_DIR, f"factor_report_{ts}.md")

        content = self.generate()
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        logger.info(f"📄 报告已保存: {filepath}")

        # 同时保存因子配置 JSON
        if "factor_config" in self.analysis:
            json_path = filepath.replace(".md", "_config.json")
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(self.analysis["factor_config"], f, ensure_ascii=False, indent=2)
            logger.info(f"📄 因子配置已保存: {json_path}")

        return filepath

    # ==========================================================
    # 报告各节
    # ==========================================================

    def _header(self) -> str:
        return f"""# 📊 YOGA 因子回测报告

> 生成时间: {datetime.now().strftime("%Y-%m-%d %H:%M")}
> 回测区间: {self.start_date} ~ {self.end_date}
> 系统版本: YOGA V11 Factor Backtest

---"""

    def _data_overview(self) -> str:
        summary = self.bt.get("summary", pd.DataFrame())
        n_factors = len(summary) if len(summary) > 0 else 0
        return f"""## 一、数据概况

| 项目 | 数值 |
|------|------|
| 回测因子数 | {n_factors} |
| 持有期 | {cfg.HOLDING_PERIODS} |
| IC 方法 | {cfg.IC_METHOD} |
| 分组数 | {cfg.N_GROUPS} |"""

    def _factor_ranking(self) -> str:
        summary = self.bt.get("summary", pd.DataFrame())
        if len(summary) == 0:
            return "## 二、因子排名\n\n暂无数据"

        lines = ["## 二、因子综合排名（按 |IC(5d)| 降序）", ""]
        lines.append("| 排名 | 因子 | IC(5d) | IR(5d) | t统计量 | 胜率(5d) | 均收益(5d) | 单调性 |")
        lines.append("|------|------|--------|--------|---------|---------|-----------|--------|")

        for i, (_, row) in enumerate(summary.head(20).iterrows()):
            ic = f"{row.get('ic_mean_5d', 0):.4f}" if pd.notna(row.get('ic_mean_5d')) else "N/A"
            ir = f"{row.get('ir_5d', 0):.3f}" if pd.notna(row.get('ir_5d')) else "N/A"
            t = f"{row.get('t_stat_5d', 0):.2f}" if pd.notna(row.get('t_stat_5d')) else "N/A"
            wr = f"{row.get('winrate_5d', 0):.1%}" if pd.notna(row.get('winrate_5d')) else "N/A"
            ret = f"{row.get('avg_ret_5d', 0):.2%}" if pd.notna(row.get('avg_ret_5d')) else "N/A"
            mono = f"{row.get('monotonicity_5d', 0):.2f}" if pd.notna(row.get('monotonicity_5d')) else "N/A"

            # 标记有效因子
            marker = "⭐" if self._is_effective(row) else ""
            lines.append(f"| {i+1} | {row['factor']} {marker} | {ic} | {ir} | {t} | {wr} | {ret} | {mono} |")

        lines.append("")
        lines.append("> ⭐ 表示通过有效性筛选的因子")
        return "\n".join(lines)

    def _is_effective(self, row) -> bool:
        sel = cfg.FACTOR_SELECTION
        ic_ok = abs(row.get("ic_mean_5d", 0)) >= sel.get("min_abs_ic_mean", 0.02) if pd.notna(row.get("ic_mean_5d")) else False
        ir_ok = abs(row.get("ir_5d", 0)) >= sel.get("min_ir", 0.3) if pd.notna(row.get("ir_5d")) else False
        t_ok = abs(row.get("t_stat_5d", 0)) >= sel.get("min_t_stat", 2.0) if pd.notna(row.get("t_stat_5d")) else False
        return ic_ok and ir_ok and t_ok

    def _ic_analysis(self) -> str:
        ic_df = self.bt.get("ic_analysis", pd.DataFrame())
        if len(ic_df) == 0:
            return "## 三、IC 详细分析\n\n暂无数据"

        lines = ["## 三、IC 详细分析（多周期）", ""]
        lines.append("| 因子 | IC(1d) | IC(3d) | IC(5d) | IC(10d) | IC(20d) | IC正比(5d) |")
        lines.append("|------|--------|--------|--------|---------|---------|-----------|")

        for _, row in ic_df.iterrows():
            cols = []
            cols.append(row.get("factor", ""))
            for n in [1, 3, 5, 10, 20]:
                v = row.get(f"ic_mean_{n}d")
                cols.append(f"{v:.4f}" if pd.notna(v) else "N/A")
            v = row.get("ic_positive_pct_5d")
            cols.append(f"{v:.1%}" if pd.notna(v) else "N/A")
            lines.append("| " + " | ".join(cols) + " |")

        return "\n".join(lines)

    def _effective_factors(self) -> str:
        effective = self.analysis.get("effective_factors", pd.DataFrame())
        selected = self.analysis.get("selected_factors", [])

        if len(effective) == 0 and not selected:
            return "## 四、有效因子\n\n未发现通过筛选标准的因子"

        lines = ["## 四、有效因子筛选结果", ""]
        lines.append(f"筛选标准: |IC| ≥ {cfg.FACTOR_SELECTION['min_abs_ic_mean']}, "
                     f"IR ≥ {cfg.FACTOR_SELECTION['min_ir']}, "
                     f"t ≥ {cfg.FACTOR_SELECTION['min_t_stat']}")
        lines.append("")

        if len(effective) > 0:
            lines.append(f"**通过筛选**: {len(effective)} 个因子")
            lines.append("")

        if selected:
            lines.append(f"**去冗余后选定** (corr 阈值 {cfg.FACTOR_SELECTION['max_corr']}): **{len(selected)}** 个因子")
            lines.append("")
            for i, f in enumerate(selected):
                lines.append(f"{i+1}. `{f}`")

        return "\n".join(lines)

    def _composite_model(self) -> str:
        composite_bt = self.analysis.get("composite_backtest", {})
        selected = self.analysis.get("selected_factors", [])

        if not composite_bt or not selected:
            return "## 五、多因子组合模型\n\n未构建组合模型"

        lines = ["## 五、多因子组合模型", ""]
        lines.append(f"- 组合方式: **{cfg.COMBINATION.get('weighting', 'equal')}**")
        lines.append(f"- 入选因子数: **{len(selected)}**")
        lines.append("")

        # IC
        ic = composite_bt.get("ic", {})
        if ic:
            lines.append("### 组合模型 IC 表现")
            lines.append("")
            lines.append("| 周期 | IC 均值 | IR | t统计量 |")
            lines.append("|------|---------|-----|---------|")
            for n in cfg.HOLDING_PERIODS:
                ic_val = ic.get(f"ic_mean_{n}d")
                ir_val = ic.get(f"ir_{n}d")
                t_val = ic.get(f"t_stat_{n}d")
                ic_s = f"{ic_val:.4f}" if pd.notna(ic_val) else "N/A"
                ir_s = f"{ir_val:.3f}" if pd.notna(ir_val) else "N/A"
                t_s = f"{t_val:.2f}" if pd.notna(t_val) else "N/A"
                lines.append(f"| T+{n} | {ic_s} | {ir_s} | {t_s} |")
            lines.append("")

        # 分组收益
        group_df = composite_bt.get("group_test", pd.DataFrame())
        if len(group_df) > 0:
            lines.append("### 组合模型分组收益")
            lines.append("")
            header = "| 分组 | " + " | ".join(f"T+{n}" for n in cfg.HOLDING_PERIODS) + " |"
            lines.append(header)
            lines.append("|" + "------|" * (len(cfg.HOLDING_PERIODS) + 1))

            for _, row in group_df.iterrows():
                cols = [row["group"]]
                for n in cfg.HOLDING_PERIODS:
                    v = row.get(f"avg_ret_{n}d")
                    cols.append(f"{v:.2%}" if pd.notna(v) else "N/A")
                lines.append("| " + " | ".join(cols) + " |")

        return "\n".join(lines)

    def _group_details(self) -> str:
        group_tests = self.bt.get("group_tests", {})
        if not group_tests:
            return ""

        lines = ["## 六、单因子分组回测详情（TOP 5 因子）", ""]
        summary = self.bt.get("summary", pd.DataFrame())

        top_factors = summary.head(5)["factor"].tolist() if len(summary) > 0 else []

        for factor in top_factors:
            if factor not in group_tests:
                continue
            gt = group_tests[factor]
            lines.append(f"### {factor}")
            lines.append("")
            header = "| 分组 | " + " | ".join(f"T+{n}" for n in cfg.HOLDING_PERIODS) + " |"
            lines.append(header)
            lines.append("|" + "------|" * (len(cfg.HOLDING_PERIODS) + 1))

            for _, row in gt.iterrows():
                cols = [str(row["group"])]
                for n in cfg.HOLDING_PERIODS:
                    v = row.get(f"avg_ret_{n}d")
                    cols.append(f"{v:.2%}" if pd.notna(v) else "N/A")
                lines.append("| " + " | ".join(cols) + " |")
            lines.append("")

        return "\n".join(lines)

    def _recommendations(self) -> str:
        selected = self.analysis.get("selected_factors", [])
        composite_bt = self.analysis.get("composite_backtest", {})

        lines = ["## 七、建议与下一步", ""]

        if selected:
            lines.append("### 有效因子应用建议")
            lines.append("")
            lines.append("以下因子经回测验证具有预测力，建议整合到 YOGA 系统中：")
            lines.append("")
            for f in selected:
                lines.append(f"- **{f}**: 可在选股评分中增加权重")
            lines.append("")

        lines.append("### 注意事项")
        lines.append("")
        lines.append("1. 回测结果基于历史数据，不保证未来表现")
        lines.append("2. 建议定期（每月）重新运行回测以跟踪因子衰减")
        lines.append("3. A股市场风格切换频繁，注意因子效用的时变性")
        lines.append("4. 组合模型应配合仓位管理（Kelly公式）使用")
        lines.append("")
        lines.append("### 后续优化方向")
        lines.append("")
        lines.append("- [ ] 加入行业中性化处理")
        lines.append("- [ ] 增加分钟级因子（盘中强度）")
        lines.append("- [ ] 引入机器学习（XGBoost/LightGBM）组合因子")
        lines.append("- [ ] 加入交易成本和滑点模拟")

        return "\n".join(lines)


def generate_report(backtest_results: dict, analysis_results: dict,
                    start_date: str, end_date: str) -> str:
    """便捷函数：生成并保存报告"""
    report = FactorReport(backtest_results, analysis_results, start_date, end_date)
    filepath = report.save()
    return filepath
