#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📊 yoga_prediction_tracker.py — 预测记录 + 收盘验证系统
============================================================
Phase 3 核心模块：实现数据飞轮的前半段。

功能:
  1. record_prediction()    — 记录每次三概率预测
  2. verify_predictions()   — 收盘后自动验证预测准确性
  3. get_prediction_stats() — 统计近期预测准确率

数据流:
  Copilot 预测 → record_prediction() → track/predictions/pred_*.json
  收盘后 → verify_predictions() → track/predictions/verify_*.json
  复盘时 → get_prediction_stats() → 准确率统计

调度:
  17:15 → verify_predictions()

用法:
  python3 yoga_prediction_tracker.py --test       # 模拟测试
  python3 yoga_prediction_tracker.py verify       # 手动验证今天
  python3 yoga_prediction_tracker.py stats        # 查看统计
============================================================
"""

import os
import sys
import json
import glob
import datetime
import re

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, 'track')
PRED_DIR = os.path.join(TRACK_PATH, 'predictions')
sys.path.insert(0, BASE_PATH)

MODULE = 'PredTracker'

os.makedirs(PRED_DIR, exist_ok=True)

try:
    from jaeger_core import log, log_error, safe_json_save, safe_json_load
except ImportError:
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        return True
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _now_str():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


# ══════════════════════════════════════════════════════════════
# 1. 记录预测
# ══════════════════════════════════════════════════════════════

def record_prediction(stock_data: dict, prediction_text: str,
                      context_snapshot: dict = None):
    """
    记录一次三概率预测

    Args:
        stock_data: {"code": "300265", "name": "通裕重工", "price": 5.82, ...}
        prediction_text: AI 生成的三概率预测文本
        context_snapshot: 可选，当时的完整数据快照

    写入: track/predictions/pred_YYYYMMDD_CODE_NNN.json
    """
    if not stock_data or not prediction_text:
        return

    ds = _today()
    code = str(stock_data.get('code', 'unknown'))
    # 清理代码中的前缀
    code = code.replace('sh', '').replace('sz', '').replace('.SZ', '').replace('.SH', '')

    # 生成序号（同一只票同一天可能多次预测）
    existing = glob.glob(os.path.join(PRED_DIR, f'pred_{ds}_{code}_*.json'))
    seq = len(existing) + 1

    # 解析预测文本中的概率和价位
    parsed = _parse_prediction_text(prediction_text)

    record = {
        'id': f'pred_{ds}_{code}_{seq:03d}',
        'timestamp': _now_str(),
        'date': ds,
        'stock': {
            'code': code,
            'name': stock_data.get('name', '?'),
            'price_at_prediction': float(stock_data.get('price', 0) or 0),
            'pct_at_prediction': float(stock_data.get('pct_change', 0) or 0),
        },
        'predictions': parsed,
        'raw_text': prediction_text[:2000],
        'context_snapshot': context_snapshot or {},
        'verification': None,  # 收盘后填充
    }

    filename = f'pred_{ds}_{code}_{seq:03d}.json'
    filepath = os.path.join(PRED_DIR, filename)
    safe_json_save(filepath, record)

    log(f"📝 预测已记录: {code} #{seq} → {filename}", module=MODULE)
    return record


def _parse_prediction_text(text: str) -> dict:
    """
    从三概率预测文本中提取结构化数据

    Returns:
        {
            'high_prob': {'probability': 75, 'scenario': '...', 'target': None},
            'mid_prob': {'probability': 50, 'scenario': '...'},
            'low_prob': {'probability': 20, 'scenario': '...'},
        }
    """
    result = {
        'high_prob': {'probability': 0, 'scenario': ''},
        'mid_prob': {'probability': 0, 'scenario': ''},
        'low_prob': {'probability': 0, 'scenario': ''},
    }

    # 匹配 "高概率(75%)" 模式
    patterns = [
        (r'高概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:依据|⚖️|$))', 'high_prob'),
        (r'📈\s*高概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:依据|$))', 'high_prob'),
        (r'中概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:观察|⚠️|$))', 'mid_prob'),
        (r'⚖️\s*中概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:观察|$))', 'mid_prob'),
        (r'低概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:触发|$))', 'low_prob'),
        (r'⚠️\s*低概率\s*\(?(\d+)%?\)?[：:]\s*(.+?)(?=\n\s*(?:触发|$))', 'low_prob'),
    ]

    for pattern, key in patterns:
        m = re.search(pattern, text, re.MULTILINE | re.DOTALL)
        if m:
            result[key]['probability'] = int(m.group(1))
            result[key]['scenario'] = m.group(2).strip()[:200]

    # 提取价位（如果有）
    price_pattern = r'(\d+\.?\d*)\s*(?:元|块|$)'
    for key in result:
        scenario = result[key].get('scenario', '')
        prices = re.findall(price_pattern, scenario)
        if prices:
            try:
                result[key]['target'] = float(prices[0])
            except ValueError:
                pass

    return result


# ══════════════════════════════════════════════════════════════
# 2. 收盘后验证
# ══════════════════════════════════════════════════════════════

def verify_predictions(date_str: str = None):
    """
    收盘后验证当天所有预测的准确性

    读取当天的 pred_*.json，拉取实际收盘数据，生成验证结果。

    Returns:
        验证结果 dict
    """
    if not date_str:
        date_str = _today()

    log(f"🔍 开始验证 {date_str} 的预测...", module=MODULE)

    # 找到当天所有预测
    pred_files = sorted(glob.glob(os.path.join(PRED_DIR, f'pred_{date_str}_*.json')))
    if not pred_files:
        log("无预测记录需要验证", module=MODULE)
        return {'date': date_str, 'total': 0, 'results': []}

    # 收集需要查询的股票代码
    predictions = []
    codes = set()
    for pf in pred_files:
        pred = safe_json_load(pf, {})
        if pred and not pred.get('verification'):
            predictions.append((pf, pred))
            code = pred.get('stock', {}).get('code', '')
            if code:
                codes.add(code)

    if not predictions:
        log("所有预测已验证或无有效预测", module=MODULE)
        return {'date': date_str, 'total': 0, 'results': []}

    # 拉取实际收盘数据
    actual_data = {}
    if codes:
        try:
            from jaeger_core import fetch_snapshots
            snaps = fetch_snapshots(list(codes))
            for s in snaps:
                raw_c = s.get('code', '')
                c = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c
                actual_data[c] = {
                    'close': float(s.get('price', 0) or 0),
                    'high': float(s.get('high', 0) or 0),
                    'low': float(s.get('low', 0) or 0),
                    'pre_close': float(s.get('pre_close', 0) or 0),
                }
        except Exception as e:
            log_error(f"获取收盘数据失败: {e}", module=MODULE)
            # 尝试 Tushare 兜底
            try:
                import tushare as ts
                cfg = safe_json_load(os.path.join(BASE_PATH, 'config.json'), {})
                token = cfg.get('tushare_token', '')
                if token:
                    ts.set_token(token)
                    pro = ts.pro_api()
                    for code in codes:
                        ts_code = f"{code}.SZ" if code[0] in ('0', '3') else f"{code}.SH"
                        df = pro.daily(ts_code=ts_code, trade_date=date_str)
                        if df is not None and not df.empty:
                            row = df.iloc[0]
                            actual_data[code] = {
                                'close': float(row['close']),
                                'high': float(row['high']),
                                'low': float(row['low']),
                                'pre_close': float(row['pre_close']),
                            }
            except Exception:
                pass

    if not actual_data:
        log("无法获取收盘数据，跳过验证", module=MODULE)
        return {'date': date_str, 'total': len(predictions), 'results': [], 'error': 'no_actual_data'}

    # 逐条验证
    results = []
    correct_count = 0
    partial_count = 0
    wrong_count = 0

    for pred_file, pred in predictions:
        code = pred.get('stock', {}).get('code', '')
        actual = actual_data.get(code)
        if not actual:
            continue

        pred_price = pred.get('stock', {}).get('price_at_prediction', 0)
        actual_close = actual['close']
        actual_high = actual['high']
        actual_low = actual['low']

        # 判断哪个场景命中
        preds = pred.get('predictions', {})
        high_target = preds.get('high_prob', {}).get('target')
        low_target = preds.get('low_prob', {}).get('target')

        # 简化验证逻辑：
        # - 如果实际走势方向和高概率场景一致 → CORRECT
        # - 如果部分一致 → PARTIALLY_CORRECT
        # - 否则 → WRONG
        pred_direction = 'up' if preds.get('high_prob', {}).get('probability', 0) > 60 else 'down'
        actual_direction = 'up' if actual_close > pred_price else 'down'

        actual_pct = (actual_close - pred_price) / pred_price * 100 if pred_price > 0 else 0

        if pred_direction == actual_direction:
            if abs(actual_pct) >= 1.0:
                verdict = 'CORRECT'
                correct_count += 1
            else:
                verdict = 'PARTIALLY_CORRECT'
                partial_count += 1
        else:
            if abs(actual_pct) < 0.5:
                verdict = 'PARTIALLY_CORRECT'
                partial_count += 1
            else:
                verdict = 'WRONG'
                wrong_count += 1

        verification = {
            'pred_id': pred.get('id', ''),
            'actual_close': actual_close,
            'actual_high': actual_high,
            'actual_low': actual_low,
            'actual_pct_from_prediction': round(actual_pct, 2),
            'predicted_direction': pred_direction,
            'actual_direction': actual_direction,
            'verdict': verdict,
            'verified_at': _now_str(),
        }

        # 回写到预测文件
        pred['verification'] = verification
        safe_json_save(pred_file, pred)
        results.append(verification)

    # 保存当日验证汇总
    summary = {
        'date': date_str,
        'total': len(results),
        'correct': correct_count,
        'partially_correct': partial_count,
        'wrong': wrong_count,
        'accuracy': round(correct_count / len(results) * 100, 1) if results else 0,
        'accuracy_with_partial': round((correct_count + partial_count) / len(results) * 100, 1) if results else 0,
        'results': results,
        'verified_at': _now_str(),
    }

    verify_file = os.path.join(PRED_DIR, f'verify_{date_str}.json')
    safe_json_save(verify_file, summary)

    log(f"✅ 验证完成: {len(results)}条 | "
        f"✅{correct_count} ⚠️{partial_count} ❌{wrong_count} | "
        f"准确率{summary['accuracy']:.0f}%",
        module=MODULE)

    return summary


# ══════════════════════════════════════════════════════════════
# 3. 统计近期准确率
# ══════════════════════════════════════════════════════════════

def get_prediction_stats(days: int = 30) -> dict:
    """
    统计近 N 天的预测准确率

    Returns:
        {'total': N, 'correct': N, 'wrong': N, 'accuracy': float,
         'by_date': [...], 'trend': 'improving/declining/stable'}
    """
    verify_files = sorted(glob.glob(os.path.join(PRED_DIR, 'verify_*.json')))
    if not verify_files:
        return {'total': 0, 'correct': 0, 'wrong': 0, 'accuracy': 0}

    # 只看最近 N 天
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime('%Y%m%d')
    recent = [f for f in verify_files if os.path.basename(f).replace('verify_', '').replace('.json', '') >= cutoff]

    total = 0
    correct = 0
    partial = 0
    wrong = 0
    by_date = []

    for vf in recent:
        data = safe_json_load(vf, {})
        if not data:
            continue
        total += data.get('total', 0)
        correct += data.get('correct', 0)
        partial += data.get('partially_correct', 0)
        wrong += data.get('wrong', 0)
        by_date.append({
            'date': data.get('date', ''),
            'accuracy': data.get('accuracy', 0),
            'total': data.get('total', 0),
        })

    accuracy = round(correct / total * 100, 1) if total > 0 else 0

    # 趋势判断
    trend = 'stable'
    if len(by_date) >= 5:
        first_half = sum(d['accuracy'] for d in by_date[:len(by_date)//2]) / (len(by_date)//2)
        second_half = sum(d['accuracy'] for d in by_date[len(by_date)//2:]) / (len(by_date) - len(by_date)//2)
        if second_half - first_half > 5:
            trend = 'improving'
        elif first_half - second_half > 5:
            trend = 'declining'

    return {
        'total': total,
        'correct': correct,
        'partially_correct': partial,
        'wrong': wrong,
        'accuracy': accuracy,
        'trend': trend,
        'by_date': by_date,
        'days_covered': len(by_date),
    }


# ══════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("用法:")
        print("  python3 yoga_prediction_tracker.py verify       # 验证今天的预测")
        print("  python3 yoga_prediction_tracker.py stats        # 查看统计")
        print("  python3 yoga_prediction_tracker.py --test       # 模拟测试")
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == 'verify':
        ds = sys.argv[2] if len(sys.argv) > 2 else None
        verify_predictions(ds)

    elif cmd == 'stats':
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 30
        stats = get_prediction_stats(days)
        print(f"\n{'='*50}")
        print(f"📊 近{stats['days_covered']}天预测统计")
        print(f"{'='*50}")
        print(f"  总预测: {stats['total']}条")
        print(f"  ✅ 正确: {stats['correct']}  ⚠️ 部分正确: {stats['partially_correct']}  ❌ 错误: {stats['wrong']}")
        print(f"  准确率: {stats['accuracy']:.1f}%")
        print(f"  趋势: {stats['trend']}")
        if stats['by_date']:
            print(f"\n  逐日:")
            for d in stats['by_date'][-10:]:
                print(f"    {d['date']}: {d['accuracy']:.0f}% ({d['total']}条)")
        print(f"{'='*50}\n")

    elif cmd == '--test':
        print("🧪 模拟测试: 记录一条预测...")
        test_stock = {
            'code': '300265',
            'name': '通裕重工',
            'price': 5.82,
            'pct_change': 3.2,
            'main_net': 1200,
        }
        test_text = """📈 高概率(75%): 午后惯性冲高至 6.05-6.10 区间
  依据: 量能持续放大 + 板块(风电)整体偏强
  行动: 持仓不动，目标 6.05 分批止盈

⚖️ 中概率(50%): 冲高 5.95 后回落震荡
  观察: 若14:00后缩量，可能是获利盘出逃
  行动: 观望，不追高

⚠️ 低概率(20%): 尾盘跳水破 5.60 支撑
  触发: 大盘突发跳水 or 板块龙头炸板
  行动: 跌破 5.60 立即出局"""

        record = record_prediction(test_stock, test_text)
        if record:
            print(f"✅ 预测已记录: {record['id']}")
            print(f"   解析结果: {json.dumps(record['predictions'], ensure_ascii=False, indent=2)}")

        print("\n🧪 模拟验证...")
        # 模拟直接回写验证结果
        stats = get_prediction_stats(days=7)
        print(f"当前统计: {stats}")
        print("✅ 测试完成")

    else:
        print(f"未知命令: {cmd}")
