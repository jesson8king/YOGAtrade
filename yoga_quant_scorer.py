#!/usr/bin/env python3
"""
yoga_quant_scorer.py — YOGA V23 量化评分器

基于 XGBoost 的量化评分模型:
  1. 读取 enriched_dataset.csv (富化后的信号数据)
  2. 时序交叉验证训练 XGBoost
  3. 输出特征重要性报告
  4. 保存模型供实时推理使用
  5. 对候选票打分: 0-100 量化评分

使用方法:
  python yoga_quant_scorer.py train           # 训练模型
  python yoga_quant_scorer.py analyze         # 仅做特征分析
  python yoga_quant_scorer.py score 300339.SZ # 对指定股票打分
"""

import os, sys, json
import pandas as pd
import numpy as np
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')
sys.path.insert(0, BASE)

MODULE = 'QuantScorer'

def log(msg, module=MODULE, **kw):
    print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)

# ── 特征列定义 ─────────────────────────────────
# 筹码维度
CHIP_FEATURES = [
    'winner_rate',          # 获利盘比例
    'cost_distance',        # 偏离平均成本
    'chip_concentration',   # 筹码集中度
    'trapped_ratio',        # 套牢盘比例
]

# 风险维度
RISK_FEATURES = [
    'unlock_30d',           # 30天解禁比例
    'pledge_ratio',         # 质押比例
    'block_trade_discount', # 大宗折价
]

# 机构/内部人维度
INST_FEATURES = [
    'insider_net_30d',      # 高管净买入
    'survey_count_30d',     # 机构调研次数
    'margin_chg_5d',        # 融资余额变化
    'holder_count_chg',     # 股东人数变化
]

# 基础维度 (从信号本身)
BASE_FEATURES = [
    'confidence',           # Brain置信度
    'bear_score',           # 熊市评分
]

ALL_FEATURES = CHIP_FEATURES + RISK_FEATURES + INST_FEATURES + BASE_FEATURES


def load_dataset() -> pd.DataFrame:
    """加载富化后的数据集"""
    path = os.path.join(TRACK, 'enriched_dataset.csv')
    if not os.path.exists(path):
        log(f"❌ 未找到 enriched_dataset.csv, 请先运行 yoga_feature_enricher.py")
        return pd.DataFrame()
    
    df = pd.read_csv(path)
    log(f"📊 加载数据集: {len(df)} 条样本, {len(df.columns)} 列")
    return df


def analyze_features(df: pd.DataFrame):
    """特征分析: 相关性 + 分箱胜率"""
    log("\n" + "=" * 60)
    log("📐 特征重要性分析")
    log("=" * 60)
    
    if 't1_t2_win' not in df.columns:
        log("❌ 缺少标签列 t1_t2_win")
        return {}
    
    label = df['t1_t2_win'].astype(int)
    report = {}
    
    # 1. 相关性分析
    log("\n🔗 Pearson相关性 (特征 vs 标签):")
    correlations = []
    for feat in ALL_FEATURES:
        if feat not in df.columns:
            continue
        col = pd.to_numeric(df[feat], errors='coerce')
        if col.notna().sum() < 20:
            continue
        
        corr = col.corr(label)
        if not np.isnan(corr):
            correlations.append((feat, corr))
            direction = '正相关' if corr > 0 else '负相关'
            strength = '强' if abs(corr) > 0.15 else '中' if abs(corr) > 0.08 else '弱'
            emoji = '🔥' if abs(corr) > 0.15 else '📊' if abs(corr) > 0.08 else '⬜'
            log(f"  {emoji} {feat:25s}: {corr:+.4f} ({strength}{direction})")
    
    correlations.sort(key=lambda x: abs(x[1]), reverse=True)
    report['correlations'] = {k: round(v, 4) for k, v in correlations}
    
    # 2. 分箱统计 (最直观)
    log("\n📊 分箱胜率统计:")
    for feat in ['winner_rate', 'cost_distance', 'chip_concentration', 
                  'unlock_30d', 'pledge_ratio', 'confidence', 'bear_score']:
        if feat not in df.columns:
            continue
        col = pd.to_numeric(df[feat], errors='coerce')
        valid = df[col.notna()].copy()
        valid[feat] = col[col.notna()]
        
        if len(valid) < 30:
            continue
        
        try:
            valid['bin'] = pd.qcut(valid[feat], 5, duplicates='drop')
            bin_stats = valid.groupby('bin').agg(
                count=('t1_t2_win', 'size'),
                win_rate=('t1_t2_win', 'mean'),
            ).round(3)
            
            log(f"\n  {feat}:")
            for idx, row in bin_stats.iterrows():
                bar = '█' * int(row['win_rate'] * 20)
                log(f"    {str(idx):25s} | 胜率:{row['win_rate']*100:5.1f}% {bar} (n={int(row['count'])})")
            
            report[f'bins_{feat}'] = {
                str(k): {'win_rate': round(v['win_rate'], 3), 'count': int(v['count'])}
                for k, v in bin_stats.iterrows()
            }
        except Exception:
            pass
    
    # 3. 条件组合分析
    log("\n🎯 关键条件组合胜率:")
    combos = [
        ('低位筹码+多头', 
         lambda d: (d.get('winner_rate', 100) < 30) if 'winner_rate' in d.index else False),
        ('高位筹码(追高)', 
         lambda d: (d.get('winner_rate', 0) > 80) if 'winner_rate' in d.index else False),
        ('高置信+低熊分', 
         lambda d: (d.get('confidence', 0) >= 7) and (d.get('bear_score', 10) <= 3)),
        ('有解禁压力', 
         lambda d: (d.get('unlock_30d', 0) > 1) if 'unlock_30d' in d.index else False),
        ('高质押风险', 
         lambda d: (d.get('pledge_ratio', 0) > 40) if 'pledge_ratio' in d.index else False),
    ]
    
    for name, cond_func in combos:
        try:
            mask = df.apply(cond_func, axis=1)
            subset = df[mask]
            if len(subset) >= 5:
                wr = subset['t1_t2_win'].mean() * 100
                log(f"  {name:20s}: 胜率={wr:.1f}% (n={len(subset)})")
        except Exception:
            pass
    
    # 保存报告
    report_path = os.path.join(TRACK, 'feature_importance_report.json')
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    log(f"\n💾 特征报告: {report_path}")
    
    return report


def train_model(df: pd.DataFrame):
    """训练XGBoost量化评分模型"""
    try:
        import xgboost as xgb
        from sklearn.model_selection import TimeSeriesSplit
        from sklearn.metrics import roc_auc_score, classification_report
    except ImportError:
        log("❌ 请先安装: pip install xgboost scikit-learn")
        return None
    
    log("\n" + "=" * 60)
    log("🧠 XGBoost 量化评分器训练")
    log("=" * 60)
    
    # 准备特征和标签
    available_features = [f for f in ALL_FEATURES if f in df.columns]
    log(f"  可用特征: {len(available_features)}/{len(ALL_FEATURES)}")
    
    # 按日期排序 (时序分割要求)
    if 'date' in df.columns:
        df = df.sort_values('date').reset_index(drop=True)
    
    X = df[available_features].copy()
    y = df['t1_t2_win'].astype(int)
    
    # 填充缺失值 (用中位数)
    for col in X.columns:
        X[col] = pd.to_numeric(X[col], errors='coerce')
        median = X[col].median()
        X[col] = X[col].fillna(median if not np.isnan(median) else 0)
    
    log(f"  数据形状: X={X.shape}, 正样本={y.sum()}, 负样本={len(y)-y.sum()}")
    
    # 时序交叉验证
    n_splits = min(5, max(2, len(df) // 100))
    tscv = TimeSeriesSplit(n_splits=n_splits)
    
    aucs = []
    importances = np.zeros(len(available_features))
    best_model = None
    best_auc = 0
    
    for fold, (train_idx, test_idx) in enumerate(tscv.split(X)):
        X_train, X_test = X.iloc[train_idx], X.iloc[test_idx]
        y_train, y_test = y.iloc[train_idx], y.iloc[test_idx]
        
        # 类别平衡
        n_pos = y_train.sum()
        n_neg = len(y_train) - n_pos
        scale = n_neg / max(n_pos, 1)
        
        model = xgb.XGBClassifier(
            n_estimators=200,
            max_depth=4,
            learning_rate=0.05,
            min_child_weight=10,
            subsample=0.8,
            colsample_bytree=0.7,
            scale_pos_weight=scale,
            eval_metric='logloss',
            verbosity=0,
            random_state=42,
        )
        
        model.fit(X_train, y_train,
                  eval_set=[(X_test, y_test)],
                  verbose=False)
        
        y_prob = model.predict_proba(X_test)[:, 1]
        
        try:
            auc = roc_auc_score(y_test, y_prob)
        except ValueError:
            auc = 0.5
        
        aucs.append(auc)
        importances += model.feature_importances_
        
        if auc > best_auc:
            best_auc = auc
            best_model = model
        
        log(f"  Fold {fold+1}: AUC={auc:.4f} (train={len(X_train)}, test={len(X_test)})")
    
    avg_auc = np.mean(aucs)
    importances /= n_splits
    
    log(f"\n  📊 平均AUC: {avg_auc:.4f} ({'✅ 可用' if avg_auc > 0.55 else '⚠️ 需要更多数据'})")
    
    # 特征重要性排名
    log(f"\n  🏆 特征重要性排名:")
    feat_imp = sorted(zip(available_features, importances), key=lambda x: x[1], reverse=True)
    for rank, (feat, imp) in enumerate(feat_imp, 1):
        bar = '█' * int(imp * 50)
        log(f"    {rank:2d}. {feat:25s}: {imp:.4f} {bar}")
    
    # 保存最佳模型
    if best_model:
        model_path = os.path.join(TRACK, 'quant_scorer_v1.json')
        best_model.save_model(model_path)
        log(f"\n  💾 模型已保存: {model_path}")
        
        # 保存特征列表和元数据
        meta = {
            'version': 'V23',
            'trained_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'features': available_features,
            'avg_auc': round(avg_auc, 4),
            'best_auc': round(best_auc, 4),
            'n_samples': len(df),
            'n_positive': int(y.sum()),
            'feature_importance': {k: round(float(v), 4) for k, v in feat_imp},
            'cv_aucs': [round(a, 4) for a in aucs],
        }
        meta_path = os.path.join(TRACK, 'quant_scorer_meta.json')
        with open(meta_path, 'w') as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        log(f"  📋 元数据: {meta_path}")
    
    return best_model, available_features


def score_candidate(ts_code: str, date: str = None) -> dict:
    """对单个候选票打分"""
    try:
        import xgboost as xgb
    except ImportError:
        return {'error': 'xgboost未安装'}
    
    model_path = os.path.join(TRACK, 'quant_scorer_v1.json')
    meta_path = os.path.join(TRACK, 'quant_scorer_meta.json')
    
    if not os.path.exists(model_path):
        return {'error': '模型未训练, 请先运行 train'}
    
    # 加载模型和元数据
    model = xgb.XGBClassifier()
    model.load_model(model_path)
    meta = json.load(open(meta_path))
    features = meta['features']
    
    # 提取特征 (调用enricher的函数)
    from yoga_feature_enricher import (
        extract_chip_features, extract_unlock_features,
        extract_pledge_features, extract_insider_features,
        extract_survey_features
    )
    
    if date is None:
        date = datetime.now().strftime('%Y%m%d')
    
    signal = {'ts_code': ts_code, 'date': date}
    
    chip = extract_chip_features(ts_code, date)
    signal.update(chip)
    unlock = extract_unlock_features(ts_code, date)
    signal.update(unlock)
    pledge = extract_pledge_features(ts_code, date)
    signal.update(pledge)
    insider = extract_insider_features(ts_code, date)
    signal.update(insider)
    survey = extract_survey_features(ts_code, date)
    signal.update(survey)
    
    # 构建特征向量
    X = pd.DataFrame([signal])[features] if all(f in signal for f in features) else pd.DataFrame()
    
    if X.empty:
        # 填充可用的特征
        row = {}
        for f in features:
            row[f] = signal.get(f, 0)
        X = pd.DataFrame([row])
    
    for col in X.columns:
        X[col] = pd.to_numeric(X[col], errors='coerce').fillna(0)
    
    # 推理
    prob = model.predict_proba(X)[0, 1]
    score = int(prob * 100)
    
    # 评级
    if score >= 80:
        grade = 'A'
    elif score >= 60:
        grade = 'B'
    elif score >= 40:
        grade = 'C'
    elif score >= 20:
        grade = 'D'
    else:
        grade = 'F'
    
    # 特征解读
    top_factors = []
    feat_imp = meta.get('feature_importance', {})
    for feat in sorted(feat_imp.keys(), key=lambda k: feat_imp[k], reverse=True)[:5]:
        val = signal.get(feat)
        if val is not None:
            top_factors.append({
                'name': feat,
                'value': val,
                'importance': feat_imp[feat],
            })
    
    # 风险标记
    risk_flags = []
    if signal.get('unlock_30d', 0) > 1:
        risk_flags.append({'name': 'unlock_30d', 'value': signal['unlock_30d'], 
                          'level': 'RED', 'note': f'30天内有{signal["unlock_30d"]:.1f}%解禁'})
    if signal.get('pledge_ratio', 0) > 40:
        risk_flags.append({'name': 'pledge_ratio', 'value': signal['pledge_ratio'],
                          'level': 'RED', 'note': f'质押比例{signal["pledge_ratio"]:.1f}%偏高'})
    if signal.get('winner_rate', 0) > 85:
        risk_flags.append({'name': 'winner_rate', 'value': signal['winner_rate'],
                          'level': 'YELLOW', 'note': f'获利盘{signal["winner_rate"]:.1f}%过高(追高风险)'})
    
    return {
        'ts_code': ts_code,
        'quant_score': score,
        'quant_grade': grade,
        'win_probability': round(prob, 4),
        'model_auc': meta.get('avg_auc', 0),
        'top_factors': top_factors,
        'risk_flags': risk_flags,
        'raw_features': {k: v for k, v in signal.items() if k in features},
    }


def run_train():
    """训练主流程"""
    df = load_dataset()
    if df.empty:
        return
    
    # 1. 特征分析
    report = analyze_features(df)
    
    # 2. 训练模型
    result = train_model(df)
    
    # [V23.1] 3. 生成特征重要性周报
    if result:
        model, features = result
        generate_weekly_report(df, report)
    
    return result[0] if result else None


def generate_weekly_report(df: pd.DataFrame, analysis_report: dict):
    """[V23.1] 生成特征重要性周报(Markdown)"""
    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    meta_path = os.path.join(TRACK, 'quant_scorer_meta.json')
    
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path) as f:
            meta = json.load(f)
    
    lines = [
        f"# YOGA 量化模型周报",
        f"",
        f"> 生成时间: {now}",
        f"> 训练样本: {meta.get('n_samples', len(df))} | 正样本: {meta.get('n_positive', 0)}",
        f"> 模型AUC: {meta.get('avg_auc', 0):.4f} | 最佳AUC: {meta.get('best_auc', 0):.4f}",
        f"",
        f"## 特征重要性 Top 10",
        f"",
        f"| 排名 | 特征 | 重要性 | 方向 |",
        f"|:----:|------|:------:|:----:|",
    ]
    
    feat_imp = meta.get('feature_importance', {})
    sorted_fi = sorted(feat_imp.items(), key=lambda x: x[1], reverse=True)
    corrs = analysis_report.get('correlations', {})
    
    for rank, (feat, imp) in enumerate(sorted_fi[:10], 1):
        corr = corrs.get(feat, 0)
        direction = "🟢正" if corr > 0.05 else "🔴负" if corr < -0.05 else "⬜中"
        bar = '█' * int(imp * 30)
        lines.append(f"| {rank} | {feat} | {imp:.4f} {bar} | {direction} |")
    
    # AUC趋势（如果有历史）
    lines.extend([
        f"",
        f"## CV折叠AUC",
        f"",
    ])
    for i, auc in enumerate(meta.get('cv_aucs', []), 1):
        bar = '█' * int((auc - 0.4) * 50)
        lines.append(f"- Fold {i}: {auc:.4f} {bar}")
    
    # 数据增长建议
    n = meta.get('n_samples', 0)
    lines.extend([
        f"",
        f"## 数据增长状态",
        f"",
        f"- 当前样本: {n}",
        f"- 目标(初步可信): 500 {'✅已达标' if n >= 500 else f'❌还差{500-n}条'}",
        f"- 目标(稳定可用): 1000 {'✅已达标' if n >= 1000 else f'❌还差{1000-n}条'}",
        f"- 每日增量预计: ~5条/天",
    ])
    
    report_content = '\n'.join(lines)
    report_path = os.path.join(TRACK, 'weekly_model_report.md')
    with open(report_path, 'w', encoding='utf-8') as f:
        f.write(report_content)
    log(f"📋 周报已生成: {report_path}")


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("用法:")
        print("  python yoga_quant_scorer.py train           # 训练模型")
        print("  python yoga_quant_scorer.py analyze         # 特征分析")
        print("  python yoga_quant_scorer.py score 300339.SZ # 打分")
        sys.exit(0)
    
    cmd = sys.argv[1]
    
    if cmd == 'train':
        run_train()
    elif cmd == 'analyze':
        df = load_dataset()
        if not df.empty:
            analyze_features(df)
    elif cmd == 'score':
        if len(sys.argv) < 3:
            print("请指定股票代码, 如: python yoga_quant_scorer.py score 300339.SZ")
        else:
            result = score_candidate(sys.argv[2])
            print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"未知命令: {cmd}")
