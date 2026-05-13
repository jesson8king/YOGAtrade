#!/usr/bin/env python3
"""
yoga_feature_enricher.py — YOGA V23 历史信号特征富化引擎

核心任务:
  把2542个已标注信号从"5维穷信号"扩展到"35+维富信号"
  回溯拉取: 筹码胜率/筹码分布/解禁/高管/质押/机构调研/大宗/券商金股

使用方法:
  python yoga_feature_enricher.py              # 富化所有信号追踪
  python yoga_feature_enricher.py --backtest   # 富化模式回测信号
  python yoga_feature_enricher.py --test       # 仅处理5条用于验证

输出: track/enriched_dataset.csv
"""

import os, sys, json, glob, time
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from collections import defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
TRACK = os.path.join(BASE, 'track')
sys.path.insert(0, BASE)

MODULE = 'FeatureEnricher'
ENRICHMENT_RUNTIME_BUDGET_SEC = 480
ENRICHMENT_SAVE_EVERY = 10

# ── Tushare 初始化 ──────────────────────────────
try:
    from jaeger_core import get_tushare_pro, log
    pro = get_tushare_pro()
except ImportError:
    import tushare as ts
    from jaeger_core import get_config
    ts.set_token(get_config('tushare_token', ''))
    pro = ts.pro_api()
    def log(msg, module=MODULE, **kw):
        print(f"[{datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)

# ── API调用封装(带重试和限流) ────────────────────
_api_call_count = 0

def safe_ts(func_name, params, desc='', max_retry=2):
    """安全调用Tushare接口, 带重试和限流"""
    global _api_call_count
    for attempt in range(max_retry):
        try:
            _api_call_count += 1
            if _api_call_count % 50 == 0:
                time.sleep(1)  # 每50次调用休息1秒
            else:
                time.sleep(0.12)
            
            func = getattr(pro, func_name)
            df = func(**params)
            if df is not None and not df.empty:
                return df
            return pd.DataFrame()
        except Exception as e:
            if attempt < max_retry - 1:
                time.sleep(2)
            else:
                if 'too many' not in str(e).lower():
                    log(f"  ⚠️ {func_name} {desc}: {e}", module=MODULE)
                return pd.DataFrame()
    return pd.DataFrame()


# ══════════════════════════════════════════════════════
#  特征提取函数 — 每个函数针对一个数据源
# ══════════════════════════════════════════════════════

def extract_chip_features(ts_code: str, date: str) -> dict:
    """💎 筹码特征: cyq_perf + cyq_chips"""
    features = {
        'winner_rate': None,       # 获利盘比例(0-100)
        'cost_distance': None,     # 当前价偏离平均成本
        'chip_concentration': None, # 筹码集中度
        'trapped_ratio': None,     # 上方套牢盘比例
    }
    
    # cyq_perf: 筹码成本和胜率
    df = safe_ts('cyq_perf', {
        'ts_code': ts_code,
        'start_date': date,
        'end_date': date,
    }, desc=f'筹码胜率{ts_code}')
    
    if not df.empty:
        row = df.iloc[0]
        features['winner_rate'] = float(row.get('winner_rate', 0))
        weight_avg = float(row.get('weight_avg', 0))
        cost_5 = float(row.get('cost_5pct', 0))
        cost_85 = float(row.get('cost_85pct', 0))
        
        # 需要当日收盘价来计算偏离度
        daily = safe_ts('daily', {
            'ts_code': ts_code,
            'trade_date': date,
        }, desc=f'日线{ts_code}')
        
        if not daily.empty and weight_avg > 0:
            close = float(daily.iloc[0]['close'])
            features['cost_distance'] = round((close - weight_avg) / weight_avg * 100, 2)
            if weight_avg > 0 and cost_85 > 0 and cost_5 > 0:
                features['chip_concentration'] = round((cost_85 - cost_5) / weight_avg, 4)
    
    # cyq_chips: 筹码分布 → 计算套牢盘比例
    # 复用上面已获取的close价格
    close_price = None
    if not df.empty and features.get('cost_distance') is not None:
        # 从cost_distance反推close (cost_distance = (close - weight_avg) / weight_avg * 100)
        weight_avg = float(df.iloc[0].get('weight_avg', 0))
        if weight_avg > 0:
            close_price = weight_avg * (1 + features['cost_distance'] / 100)
    
    if close_price is None:
        # 单独拉daily获取close
        daily_for_chips = safe_ts('daily', {
            'ts_code': ts_code, 'trade_date': date,
        }, desc=f'日线(chips){ts_code}')
        if not daily_for_chips.empty:
            close_price = float(daily_for_chips.iloc[0]['close'])
    
    if close_price and close_price > 0:
        df2 = safe_ts('cyq_chips', {
            'ts_code': ts_code,
            'trade_date': date,
        }, desc=f'筹码分布{ts_code}')
        
        if not df2.empty:
            trapped = df2[df2['price'] > close_price]['percent'].sum()
            features['trapped_ratio'] = round(float(trapped), 2)
    
    return features


def extract_unlock_features(ts_code: str, date: str) -> dict:
    """解禁特征: share_float"""
    features = {'unlock_30d': 0.0}
    
    df = safe_ts('share_float', {'ts_code': ts_code}, desc=f'解禁{ts_code}')
    if df.empty:
        return features
    
    # 检查date后30天内有无解禁
    dt = datetime.strptime(date, '%Y%m%d')
    end_dt = dt + timedelta(days=30)
    
    df['float_date'] = pd.to_datetime(df['float_date'], format='%Y%m%d', errors='coerce')
    upcoming = df[(df['float_date'] >= dt) & (df['float_date'] <= end_dt)]
    
    if not upcoming.empty:
        total_float = upcoming['float_share'].sum()
        # 获取总股本来计算比例
        basic = safe_ts('daily_basic', {
            'ts_code': ts_code,
            'trade_date': date,
        }, desc=f'基本面{ts_code}')
        if not basic.empty:
            total_mv = float(basic.iloc[0].get('total_share', 0))
            if total_mv > 0:
                features['unlock_30d'] = round(total_float / total_mv * 100, 2)
            else:
                features['unlock_30d'] = round(total_float / 1e8, 2)  # 亿股
    
    return features


def extract_insider_features(ts_code: str, date: str) -> dict:
    """高管增减持特征: stk_holdertrade"""
    features = {'insider_net_30d': 0.0}
    
    dt = datetime.strptime(date, '%Y%m%d')
    start = (dt - timedelta(days=30)).strftime('%Y%m%d')
    
    df = safe_ts('stk_holdertrade', {
        'ts_code': ts_code,
        'start_date': start,
        'end_date': date,
    }, desc=f'高管增减持{ts_code}')
    
    if not df.empty and 'change_vol' in df.columns:
        features['insider_net_30d'] = float(df['change_vol'].sum())
    
    return features


def extract_pledge_features(ts_code: str, date: str) -> dict:
    """质押特征: pledge_stat"""
    features = {'pledge_ratio': 0.0}
    
    df = safe_ts('pledge_stat', {
        'ts_code': ts_code,
        'end_date': date,
    }, desc=f'质押{ts_code}')
    
    if not df.empty:
        latest = df.sort_values('end_date', ascending=False).iloc[0]
        features['pledge_ratio'] = float(latest.get('pledge_ratio', 0) or 0)
    
    return features


def extract_survey_features(ts_code: str, date: str) -> dict:
    """机构调研特征: stk_surv"""
    features = {'survey_count_30d': 0}
    
    dt = datetime.strptime(date, '%Y%m%d')
    start = (dt - timedelta(days=30)).strftime('%Y%m%d')
    
    df = safe_ts('stk_surv', {
        'ts_code': ts_code,
        'start_date': start,
        'end_date': date,
    }, desc=f'机构调研{ts_code}')
    
    if not df.empty:
        features['survey_count_30d'] = len(df)
    
    return features


def extract_block_trade_features(ts_code: str, date: str) -> dict:
    """大宗交易特征: block_trade"""
    features = {'block_trade_discount': 0.0}
    
    dt = datetime.strptime(date, '%Y%m%d')
    start = (dt - timedelta(days=5)).strftime('%Y%m%d')
    
    df = safe_ts('block_trade', {
        'ts_code': ts_code,
        'start_date': start,
        'end_date': date,
    }, desc=f'大宗{ts_code}')
    
    if not df.empty and 'premium' in df.columns:
        features['block_trade_discount'] = round(float(df['premium'].mean()), 2)
    
    return features


def extract_margin_features(ts_code: str, date: str) -> dict:
    """融资融券特征: margin_detail"""
    features = {'margin_chg_5d': 0.0}
    
    dt = datetime.strptime(date, '%Y%m%d')
    start = (dt - timedelta(days=10)).strftime('%Y%m%d')
    
    df = safe_ts('margin_detail', {
        'ts_code': ts_code,
        'start_date': start,
        'end_date': date,
    }, desc=f'两融{ts_code}')
    
    if not df.empty and len(df) >= 2 and 'rzye' in df.columns:
        df = df.sort_values('trade_date')
        latest = float(df.iloc[-1]['rzye'])
        earliest = float(df.iloc[0]['rzye'])
        if earliest > 0:
            features['margin_chg_5d'] = round((latest - earliest) / earliest * 100, 2)
    
    return features


def extract_holder_features(ts_code: str, date: str) -> dict:
    """股东人数变化: stk_holdernumber"""
    features = {'holder_count_chg': 0.0}
    
    df = safe_ts('stk_holdernumber', {
        'ts_code': ts_code,
        'end_date': date,
    }, desc=f'股东人数{ts_code}')
    
    if not df.empty and len(df) >= 2 and 'holder_num' in df.columns:
        df = df.sort_values('end_date', ascending=False)
        latest = float(df.iloc[0]['holder_num'])
        prev = float(df.iloc[1]['holder_num'])
        if prev > 0:
            features['holder_count_chg'] = round((latest - prev) / prev * 100, 2)
    
    return features


# ══════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════

def load_all_signals() -> list:
    """加载所有信号追踪数据"""
    all_signals = []
    
    for f_path in sorted(glob.glob(os.path.join(TRACK, 'signal_tracking_*.json'))):
        data = json.load(open(f_path, encoding='utf-8'))
        for sig in data.get('signals', []):
            tracking = sig.get('tracking', {})
            if tracking.get('days_tracked', 0) > 0:
                all_signals.append({
                    'signal_id': sig.get('signal_id', ''),
                    'ts_code': sig.get('ts_code', ''),
                    'name': sig.get('name', ''),
                    'date': sig.get('_signal_date', sig.get('date', '')),
                    'action': sig.get('action', ''),
                    'confidence': sig.get('confidence', 0),
                    'bear_score': sig.get('bear_score', 0),
                    'strategy_source': sig.get('strategy_source', ''),
                    # 标签
                    't1_t2_win': tracking.get('t1_t2_win', False),
                    'max_gain_t1_t2': tracking.get('max_gain_t1_t2_pct', 0),
                    'max_drawdown': tracking.get('max_drawdown_pct', 0),
                    'mae_t1_t2': tracking.get('mae_t1_t2_pct', tracking.get('max_drawdown_pct', 0)),
                    'total_return': tracking.get('total_return_pct', 0),
                })
    
    log(f"📊 加载 {len(all_signals)} 条带标签信号")
    return all_signals


def extract_radar_features(ts_code: str, date: str) -> dict:
    """[V26] 共振雷达特征: 从追踪器历史中提取该股该日的雷达分"""
    features = {
        'radar_score': None,       # 共振雷达总分(0-100)
        'radar_bs_ratio': None,    # 盘口买卖比
        'radar_flow_score': None,  # 主力流向分
    }
    try:
        import glob as _g
        code6 = ts_code.split('.')[0]
        tracker_file = os.path.join(TRACK, f'radar_discoveries_{date}.json')
        if os.path.exists(tracker_file):
            with open(tracker_file, 'r', encoding='utf-8') as f:
                discoveries = json.load(f)
            for d in discoveries:
                if d.get('code') == code6:
                    features['radar_score'] = d.get('score', 0)
                    dims = d.get('dimensions', {})
                    features['radar_flow_score'] = dims.get('main_flow', dims.get('资金流向', 0))
                    features['radar_bs_ratio'] = dims.get('order_book', dims.get('盘口强度', 0))
                    break
        # fallback: 尝试从X光快照获取实时数据
        if features['radar_bs_ratio'] is None:
            try:
                from kpl_stock_xray import xray_stock
                xr = xray_stock(code6)
                pankou = xr.get('pankou', {})
                features['radar_bs_ratio'] = pankou.get('bs_ratio')
                features['radar_flow_score'] = xr.get('main_flow', {}).get('score')
            except Exception:
                pass
    except Exception:
        pass
    return features


def enrich_signal(signal: dict) -> dict:
    """对单个信号进行特征富化 [V26: +共振雷达+盘口+主力流向]"""
    ts_code = signal['ts_code']
    date = signal['date']
    
    if not ts_code or not date:
        return signal
    
    # 1. 筹码特征 (最高优先级)
    chip = extract_chip_features(ts_code, date)
    signal.update(chip)
    
    # 2. 解禁特征
    unlock = extract_unlock_features(ts_code, date)
    signal.update(unlock)
    
    # 3. 质押特征
    pledge = extract_pledge_features(ts_code, date)
    signal.update(pledge)
    
    # 4. 高管增减持
    insider = extract_insider_features(ts_code, date)
    signal.update(insider)
    
    # 5. 机构调研
    survey = extract_survey_features(ts_code, date)
    signal.update(survey)
    
    # 6. 大宗交易
    block = extract_block_trade_features(ts_code, date)
    signal.update(block)
    
    # 7. 融资余额变化
    margin = extract_margin_features(ts_code, date)
    signal.update(margin)
    
    # 8. 股东人数变化
    holder = extract_holder_features(ts_code, date)
    signal.update(holder)
    
    # [V26] 9. 共振雷达 + 盘口 + 主力流向
    radar = extract_radar_features(ts_code, date)
    signal.update(radar)
    
    return signal


def _merge_and_save_enriched(out_path: str, existing_df: pd.DataFrame | None, enriched: list[dict]) -> pd.DataFrame:
    new_df = pd.DataFrame(enriched)
    if existing_df is not None and not existing_df.empty:
        df = pd.concat([existing_df, new_df], ignore_index=True)
        df = df.drop_duplicates(subset=['ts_code', 'date'], keep='last')
    else:
        df = new_df
    df.to_csv(out_path, index=False, encoding='utf-8-sig')
    return df


def run_enrichment(test_mode=False):
    """主入口: 富化所有信号"""
    log("=" * 60, module=MODULE)
    log(f"💎 YOGA V23 信号特征富化引擎", module=MODULE)
    log(f"  目标: 把穷信号 → 35+维富信号", module=MODULE)
    log("=" * 60, module=MODULE)
    
    signals = load_all_signals()
    if not signals:
        log("❌ 无信号可富化", module=MODULE)
        return
    
    if test_mode:
        signals = signals[:5]
        log(f"🧪 测试模式: 仅处理前5条", module=MODULE)
    
    # 去重(同一ts_code+date只保留一条)
    seen = set()
    unique_signals = []
    for s in signals:
        key = f"{s['ts_code']}_{s['date']}"
        if key not in seen:
            seen.add(key)
            unique_signals.append(s)
    log(f"📊 去重后: {len(unique_signals)} 条唯一信号")
    
    # [V23.1] 增量模式: 已富化的信号跳过
    existing_keys = set()
    out_path = os.path.join(TRACK, 'enriched_dataset.csv')
    if os.path.exists(out_path) and not test_mode:
        try:
            existing_df = pd.read_csv(out_path)
            for _, row in existing_df.iterrows():
                _k = f"{row.get('ts_code', '')}_{row.get('date', '')}"
                existing_keys.add(_k)
            log(f"📂 增量模式: 已有 {len(existing_keys)} 条富化记录，只处理新增信号")
        except Exception:
            pass
    
    # 过滤出新信号
    new_signals = []
    for s in unique_signals:
        key = f"{s['ts_code']}_{s['date']}"
        if key not in existing_keys:
            new_signals.append(s)
    
    if not new_signals and not test_mode:
        log(f"✅ 无新增信号需要富化，跳过。(已有{len(existing_keys)}条)")
        return None
    
    signals_to_process = new_signals if not test_mode else unique_signals[:5] if test_mode else new_signals
    log(f"🔄 本次富化: {len(signals_to_process)} 条{'(增量)' if new_signals else ''}")
    log(f"⏱️ 本轮预算: {ENRICHMENT_RUNTIME_BUDGET_SEC}s | 分段落盘: 每{ENRICHMENT_SAVE_EVERY}条", module=MODULE)

    # 逐条富化
    started_at = time.time()
    enriched = []
    base_df = None
    if existing_keys and not test_mode:
        try:
            base_df = pd.read_csv(out_path)
        except Exception:
            base_df = pd.DataFrame()

    def _flush_progress() -> pd.DataFrame:
        if not enriched:
            return base_df if base_df is not None else pd.DataFrame()
        return _merge_and_save_enriched(out_path, base_df, enriched)

    for idx, sig in enumerate(signals_to_process):
        if (idx + 1) % 20 == 0:
            log(f"  进度: {idx+1}/{len(signals_to_process)} ({sig['ts_code']} {sig['name']})")
        
        result = enrich_signal(sig)
        enriched.append(result)

        if len(enriched) % ENRICHMENT_SAVE_EVERY == 0 and not test_mode:
            snapshot_df = _flush_progress()
            log(
                f"💾 分段保存: 已累计 {len(snapshot_df)} 条 | 本轮完成 {len(enriched)}/{len(signals_to_process)}",
                module=MODULE,
            )

        if not test_mode and time.time() - started_at >= ENRICHMENT_RUNTIME_BUDGET_SEC:
            snapshot_df = _flush_progress()
            remaining = max(len(signals_to_process) - len(enriched), 0)
            log("⏸️ 达到时间预算，先保存进度并留待下轮继续", module=MODULE)
            log(
                f"✅ 本轮富化完成: {len(enriched)} 条，剩余 {remaining} 条待下轮续跑 → {out_path}",
                module=MODULE,
            )
            return {
                "status": "budget_completed",
                "processed": len(enriched),
                "remaining": remaining,
                "saved_rows": int(len(snapshot_df)),
                "out_path": out_path,
            }
    
    # [V23.1] 增量追加: 合并已有数据
    if existing_keys and not test_mode:
        try:
            old_df = pd.read_csv(out_path)
            new_df = pd.DataFrame(enriched)
            df = pd.concat([old_df, new_df], ignore_index=True)
            # 再次去重(以ts_code+date为键)
            df = df.drop_duplicates(subset=['ts_code', 'date'], keep='last')
            log(f"📊 合并: 旧{len(old_df)} + 新{len(enriched)} = 总{len(df)}")
        except Exception:
            df = pd.DataFrame(enriched)
    else:
        df = pd.DataFrame(enriched)
    
    # 保存为CSV
    df.to_csv(out_path, index=False, encoding='utf-8-sig')
    
    # 统计非空率
    feature_cols = [
        'winner_rate', 'cost_distance', 'chip_concentration', 'trapped_ratio',
        'unlock_30d', 'pledge_ratio', 'insider_net_30d', 'survey_count_30d',
        'block_trade_discount', 'margin_chg_5d', 'holder_count_chg',
        'radar_score', 'radar_bs_ratio', 'radar_flow_score',  # [V26] 共振雷达
    ]
    log(f"\n{'='*60}")
    log(f"✅ 富化完成: {len(enriched)} 条信号 → {out_path}")
    log(f"  特征维度: {len(df.columns)}")
    log(f"\n  特征非空率:")
    for col in feature_cols:
        if col in df.columns:
            non_null = df[col].notna().sum()
            pct = non_null / len(df) * 100
            emoji = '✅' if pct > 70 else '⚠️' if pct > 30 else '❌'
            log(f"    {emoji} {col:25s}: {pct:.0f}% ({non_null}/{len(df)})")
    
    log(f"\n  标签分布:")
    if 't1_t2_win' in df.columns:
        wins = df['t1_t2_win'].sum()
        total = len(df)
        log(f"    WIN: {wins} ({wins/total*100:.1f}%)")
        log(f"    LOSS: {total-wins} ({(total-wins)/total*100:.1f}%)")
    
    log(f"\n  API调用总数: {_api_call_count}")
    return {
        "status": "success" if enriched else "skipped",
        "processed": len(enriched),
        "remaining": 0,
        "saved_rows": int(len(df)),
        "out_path": out_path,
    }


if __name__ == '__main__':
    test = '--test' in sys.argv
    run_enrichment(test_mode=test)
