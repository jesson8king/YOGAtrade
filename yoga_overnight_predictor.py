#!/usr/bin/env python3
"""
yoga_overnight_predictor.py — V17.3 隔夜领先指标预判
功能:
  1. 收集KPL全球指数(美股/欧股/港股/商品/汇率) — 实时
  2. 收集隔夜新闻中的大宗商品/政策/地缘信号 — 已采集
  3. 与A股板块映射 → 生成"明日预判"
  4. 推送到微信，供开盘前参考

调度: 23:40(美股盘中) + 07:55(美股收盘后)
特色: 这是领先指标(盘前预判),不是滞后指标(盘后复盘)
"""
import os, sys, json, datetime, time

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

try:
    from jaeger_core import log, safe_json_save, safe_json_load, push_wechat
except ImportError:
    def log(msg, **kw): print(msg)
    def safe_json_save(f, d, **kw):
        with open(f, 'w') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)
    def safe_json_load(f, d=None):
        try:
            with open(f) as fh: return json.load(fh)
        except: return d
    def push_wechat(t, c, **kw): print(f"[PUSH] {t}\n{c}")

MODULE = "Predictor"

# 领先指标权重
SIGNAL_WEIGHTS = {
    'us_index':   0.30,  # 美股指数占30%
    'commodity':  0.25,  # 大宗商品占25%
    'forex':      0.15,  # 汇率占15%
    'news':       0.20,  # 隔夜新闻占20%
    'asia_index': 0.10,  # 亚太指数占10%
}


def collect_global_signals() -> dict:
    """采集全球实时数据"""
    signals = {}
    
    # 1. KPL全球指数
    try:
        from kaipanla_client import get_client
        kpl = get_client()
        gdata = kpl.get_global_indices()
        
        if gdata:
            # 解析创业威全球指数
            indices = {}
            
            # 解析外围指数(CYWWZS下)
            raw_indices = gdata.get('CYWWZS', {})
            if isinstance(raw_indices, dict):
                for key, val in raw_indices.items():
                    if isinstance(val, dict) and 'Price' in val:
                        indices[key] = {
                            'name': val.get('Name', key),
                            'price': val.get('Price', 0),
                            'change_pct': val.get('ChangePercent', val.get('Chg', 0)),
                        }
            
            # 解析大宗商品(RMGZ下)
            raw_commodities = gdata.get('RMGZ', {})
            if isinstance(raw_commodities, dict):
                for key, val in raw_commodities.items():
                    if isinstance(val, dict) and 'Price' in val:
                        indices[f"commodity_{key}"] = {
                            'name': val.get('Name', key),
                            'price': val.get('Price', 0),
                            'change_pct': val.get('ChangePercent', val.get('Chg', 0)),
                        }
            
            signals['global_indices'] = indices
            log(f"  ✅ KPL全球指数: {len(indices)}项", module=MODULE)
    except Exception as e:
        log(f"  ⚠️ KPL全球指数: {e}", module=MODULE)
    
    # 2. 降级: jaeger_global_linkage
    if not signals.get('global_indices'):
        try:
            from jaeger_global_linkage import fetch_us_indices, fetch_usd_rate
            us = fetch_us_indices()
            if us:
                signals['global_indices'] = us
                log(f"  ✅ 降级获取全球指数", module=MODULE)
        except Exception as e:
            log(f"  ⚠️ 降级全球指数: {e}", module=MODULE)
    
    # 3. 隔夜新闻(已采集)
    ds = datetime.datetime.now().strftime('%Y%m%d')
    news_file = os.path.join(BASE_PATH, 'track', f'news_brief_{ds}.json')
    if os.path.exists(news_file):
        signals['news'] = safe_json_load(news_file, {})
        log(f"  ✅ 隔夜新闻已加载", module=MODULE)
    
    return signals


def generate_prediction(signals: dict) -> dict:
    """基于全球数据生成明日预判"""
    from jaeger_global_linkage import LINKAGE_RULES, NEWS_COMMODITY_KEYWORDS
    
    prediction = {
        'timestamp': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'affected_sectors': {},  # 受影响板块 → {direction, strength, sources}
        'bullish_sectors': [],
        'bearish_sectors': [],
        'neutral_summary': '',
        'signals_triggered': [],
        'overall_bias': 0.0,  # -100 到 +100
    }
    
    indices = signals.get('global_indices', {})
    
    # 遍历联动规则
    for rule_name, rule in LINKAGE_RULES.items():
        source = rule['source']
        threshold = rule['threshold']
        condition = rule['condition']
        
        # 在全球指数中查找匹配
        # 格式: {dow: {name, close, change_pct}, nasdaq: {...}, _commodities: {...}, usd_cny_rate: float}
        change_pct = None
        
        # 直接匹配 key
        if source in indices:
            val = indices[source]
            if isinstance(val, dict):
                change_pct = val.get('change_pct', 0)
            elif isinstance(val, (int, float)):
                change_pct = None  # 如 usd_cny_rate 是裸数值
        
        # 特殊处理: usdcnh → usd_cny_rate
        if change_pct is None and 'usdcnh' in source:
            rate = indices.get('usd_cny_rate')
            if rate:
                # 计算涨跌幅需要前一日数据,暂时跳过
                pass
        
        # 特殊处理: gdaxi → ftse (用英国富时代替欧洲指数)
        if change_pct is None and source == 'gdaxi':
            ftse = indices.get('ftse', {})
            if isinstance(ftse, dict):
                change_pct = ftse.get('change_pct', 0)
        
        try:
            change_pct = float(change_pct) if change_pct is not None else None
        except:
            change_pct = None
        
        if change_pct is None:
            continue
        
        # 检查是否触发
        triggered = False
        if condition == 'drop' and change_pct <= threshold:
            triggered = True
        elif condition == 'rise' and change_pct >= threshold:
            triggered = True
        
        if triggered:
            signal = {
                'rule': rule_name,
                'label': rule['label'],
                'value': change_pct,
                'threshold': threshold,
                'impact_type': rule['impact_type'],
                'sectors': rule['impact_sectors'],
                'description': rule['description'],
            }
            prediction['signals_triggered'].append(signal)
            
            # 影响板块汇总
            for sector in rule['impact_sectors']:
                if sector not in prediction['affected_sectors']:
                    prediction['affected_sectors'][sector] = {
                        'signals': [], 'net_bias': 0
                    }
                direction = 1 if rule['impact_type'] == 'positive' else -1
                strength = abs(change_pct / threshold)  # 超过阈值越多越强
                prediction['affected_sectors'][sector]['signals'].append(signal['label'])
                prediction['affected_sectors'][sector]['net_bias'] += direction * strength
    
    # 分类 bullish / bearish
    for sector, info in prediction['affected_sectors'].items():
        if info['net_bias'] > 0:
            prediction['bullish_sectors'].append({
                'sector': sector,
                'strength': round(info['net_bias'], 2),
                'sources': info['signals'],
            })
        elif info['net_bias'] < 0:
            prediction['bearish_sectors'].append({
                'sector': sector,
                'strength': round(abs(info['net_bias']), 2),
                'sources': info['signals'],
            })
    
    # 排序
    prediction['bullish_sectors'].sort(key=lambda x: -x['strength'])
    prediction['bearish_sectors'].sort(key=lambda x: -x['strength'])
    
    # 总体偏向
    total_bull = sum(s['strength'] for s in prediction['bullish_sectors'])
    total_bear = sum(s['strength'] for s in prediction['bearish_sectors'])
    if total_bull + total_bear > 0:
        prediction['overall_bias'] = round((total_bull - total_bear) / (total_bull + total_bear) * 100, 1)
    
    return prediction


def format_prediction_push(pred: dict) -> str:
    """格式化推送文本"""
    lines = ['🔮 **明日预判 | 隔夜领先指标**', '']
    
    signals = pred.get('signals_triggered', [])
    if not signals:
        lines.append('ℹ️ 全球市场波动平稳，无重大异动信号触发')
        lines.append('')
    else:
        lines.append(f"⚡ 触发 {len(signals)} 个联动信号:")
        for s in signals:
            lines.append(f"  {s['label']}: {s['value']:+.2f}% (阈值{s['threshold']:+.1f}%)")
        lines.append('')
    
    # 利好板块
    bulls = pred.get('bullish_sectors', [])
    if bulls:
        lines.append('🟢 **明日利好板块:**')
        for b in bulls[:5]:
            lines.append(f"  {b['sector']}: 强度{b['strength']:.1f} ← {', '.join(b['sources'])}")
        lines.append('')
    
    # 利空板块
    bears = pred.get('bearish_sectors', [])
    if bears:
        lines.append('🔴 **明日承压板块:**')
        for b in bears[:5]:
            lines.append(f"  {b['sector']}: 强度{b['strength']:.1f} ← {', '.join(b['sources'])}")
        lines.append('')
    
    # 总体偏向
    bias = pred.get('overall_bias', 0)
    if abs(bias) < 10:
        bias_text = '🟡 中性偏震荡'
    elif bias > 0:
        bias_text = f'🟢 偏多({bias:+.0f})'
    else:
        bias_text = f'🔴 偏空({bias:+.0f})'
    lines.append(f"**总体偏向**: {bias_text}")
    lines.append('')
    lines.append('⏰ 数据截至: ' + pred.get('timestamp', ''))
    
    return '\n'.join(lines)


def run_overnight_prediction(test_mode=False):
    """主入口"""
    log("🔮 [Predictor] 隔夜领先指标预判启动", module=MODULE)
    
    # 采集
    signals = collect_global_signals()
    if not signals.get('global_indices'):
        log("  ⚠️ 无全球指数数据，跳过预判", module=MODULE)
        return
    
    # 预判
    prediction = generate_prediction(signals)
    
    # 保存
    ds = datetime.datetime.now().strftime('%Y%m%d')
    out_file = os.path.join(BASE_PATH, 'track', f'overnight_prediction_{ds}.json')
    safe_json_save(out_file, prediction)
    log(f"  💾 预判保存: {out_file}", module=MODULE)
    log(f"  📊 触发{len(prediction['signals_triggered'])}信号 | 利好{len(prediction['bullish_sectors'])}板块 | 利空{len(prediction['bearish_sectors'])}板块 | 偏向{prediction['overall_bias']:+.1f}", module=MODULE)
    
    # 推送(只在有信号时推送)
    if prediction['signals_triggered'] or test_mode:
        push_text = format_prediction_push(prediction)
        if not test_mode:
            push_wechat(f"🔮 明日预判 | {ds}", push_text)
        else:
            print(push_text)
        log("  📱 推送完成", module=MODULE)
    else:
        log("  ℹ️ 无异动信号,不推送(避免噪音)", module=MODULE)
    
    return prediction


if __name__ == '__main__':
    test = '--test' in sys.argv
    run_overnight_prediction(test_mode=test)
