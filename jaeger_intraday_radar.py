#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
📡 jaeger_intraday_radar.py — 盘中快讯雷达 V1.0
YOGA V14.3++ 新增模块
============================================================

## 核心功能
盘中对全市场做轻量新闻快扫，发现早间预判未覆盖的新兴热点板块。
复用 jaeger_news_multi_source 的 3 个 API + 共振检测。

## 工作流
  1. 采集多源最新新闻（各源限 20-30 条，约 3 秒）
  2. 与早间隔夜新闻对比，提取增量内容
  3. 对增量做共振检测，发现跨源共振主题
  4. 与当日预判板块对比，识别「预判外新兴主题」
  5. 写入 track/intraday_alert_{date}.json + 微信推送

## 调度
  10:30 / 11:25 / 13:45（避开龙头扫描和盘中体检时间）

## 设计约束
  - 不调 LLM（纯规则+共振，VPS 资源友好）
  - 每次 <5 秒、<30MB 内存
  - 不影响现有盘中体检和龙头扫描

============================================================
"""

import os
import json
import datetime
import sys

try:
    from jaeger_core import (
        BASE_PATH, TRACK_PATH, log, log_error,
        safe_json_load, safe_json_save, get_today_str,
        push_wechat,
    )
except ImportError:
    BASE_PATH = '/root/jaeger_base'
    TRACK_PATH = os.path.join(BASE_PATH, 'track')
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}")
    def log_error(msg, **kw): print(f"ERROR: {msg}")
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except: return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        tmp = f + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, f)
    def get_today_str(): return datetime.datetime.now().strftime('%Y%m%d')
    def push_wechat(t, c, **kw): log(f"PUSH: {t} | {c[:80]}")

MODULE = 'IntradayRadar'


def _ensure_dict(value):
    return value if isinstance(value, dict) else {}


def _normalize_news_item(item):
    if not isinstance(item, dict):
        return None
    title = str(item.get('title') or '').strip()
    if not title:
        return None
    return {
        'title': title[:200],
        'content': str(item.get('content') or '').strip(),
        'source': str(item.get('source') or '').strip(),
        'url': str(item.get('url') or '').strip(),
        'time': str(item.get('time') or '').strip(),
        'media': str(item.get('media') or '').strip(),
    }


def _load_alert_store(today, default_scan_time):
    alert_file = os.path.join(TRACK_PATH, f'intraday_alert_{today}.json')
    existing = _ensure_dict(safe_json_load(alert_file, {'date': today, 'alerts': [], 'scans': []}))
    existing['date'] = today
    if not isinstance(existing.get('alerts'), list):
        existing['alerts'] = []
    if not isinstance(existing.get('scans'), list):
        existing['scans'] = []
    existing.setdefault('last_scan_time', default_scan_time)
    return alert_file, existing


def _persist_scan(today, scan_time, status, reason, metrics, alerts):
    alert_file, existing = _load_alert_store(today, scan_time)
    existing['last_scan_time'] = scan_time
    existing['last_status'] = status
    existing['last_reason'] = reason
    existing['scans'].append({
        'time': scan_time,
        'status': status,
        'reason': reason,
        'raw_count': metrics.get('raw_count', 0),
        'recent_count': metrics.get('recent_count', 0),
        'delta_count': metrics.get('delta_count', 0),
        'resonance_count': metrics.get('resonance_count', 0),
        'alert_count': metrics.get('alert_count', 0),
    })

    existing_keywords = {
        str(a.get('keyword'))
        for a in existing.get('alerts', [])
        if isinstance(a, dict) and a.get('keyword')
    }
    new_alerts = []
    for alert in alerts:
        keyword = str(alert.get('keyword') or '').strip()
        if not keyword or keyword in existing_keywords:
            continue
        existing['alerts'].append(alert)
        existing_keywords.add(keyword)
        new_alerts.append(alert)

    safe_json_save(alert_file, existing)
    return alert_file, new_alerts


def _load_title_prefixes(path, key):
    payload = _ensure_dict(safe_json_load(path, {}))
    items = payload.get(key, [])
    if not isinstance(items, list):
        return set()
    prefixes = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get('title') or '').strip()
        if title:
            prefixes.add(title[:20])
    return prefixes


def _load_predicted_sectors(path):
    payload = _ensure_dict(safe_json_load(path, {}))
    predictions = payload.get('predictions', [])
    if not isinstance(predictions, list):
        return set()
    sectors = set()
    for item in predictions:
        if not isinstance(item, dict):
            continue
        for sector in item.get('sectors', []):
            if sector:
                sectors.add(str(sector))
    return sectors

# ── 板块映射（共振关键词 → A 股板块） ──
# 复用 jaeger_news_predictor 的映射表
_KEYWORD_SECTOR_MAP = {
    '创业板': ['创业板', '科技成长', '券商'],
    '科创板': ['半导体', '科技', '创新药'],
    '证监会': ['券商', '金融改革'],
    '注册制': ['券商', '创业板'],
    '改革': ['券商', '创业板', '金融改革'],
    '央行': ['银行', '非银金融'],
    '降准': ['银行', '地产', '券商'],
    '降息': ['银行', '地产', '券商'],
    'AI': ['计算机', '软件', '通信'],
    '大模型': ['计算机', '软件', 'AI'],
    '算力': ['通信', '服务器', '光模块'],
    '芯片': ['半导体', '电子', '集成电路'],
    '半导体': ['半导体', '电子'],
    '光模块': ['通信', '光通信'],
    'CPO': ['光通信', '光模块'],
    '机器人': ['机械', '传感器', '减速器'],
    '人形机器人': ['机器人', '减速器', '电机'],
    '固态电池': ['锂电池', '固态电池'],
    '动力电池': ['锂电池', '正极', '负极'],
    '锂电池': ['锂电池', '正极', '负极'],
    '储能': ['储能', '锂电池', '逆变器'],
    '光伏': ['光伏', '硅料', '逆变器'],
    '新能源': ['光伏', '锂电', '风电'],
    '黄金': ['黄金', '有色金属', '贵金属'],
    '原油': ['石油', '化工', '航运'],
    '稀土': ['稀土', '磁材', '有色金属'],
    '关税': ['外贸', '纺织', '内需消费'],
    '制裁': ['半导体', '信创', '军工'],
    '贸易战': ['内需消费', '农业', '军工'],
    '伊朗': ['石油', '化工', '军工', '黄金'],
    '中东': ['石油', '化工', '军工', '黄金'],
    '俄乌': ['军工', '石油', '化工'],
    '台海': ['军工', '航天', '信创'],
    '券商': ['券商', '非银金融'],
    '银行': ['银行'],
    '地产': ['房地产', '建材', '家居'],
    '稳定币': ['区块链', '金融科技'],
    'ETF': ['券商', '基金'],
    '回购': ['相关个股'],
    '低空经济': ['通航', '无人机', '电机'],
    '自动驾驶': ['汽车', '传感器', '芯片'],
    '智能驾驶': ['汽车', '传感器'],
    '医药': ['医药', '创新药', 'CXO'],
    '猪肉': ['畜牧', '饲料', '农业'],
}


def run_intraday_radar(date_str=None, test_mode=False):
    """
    盘中快讯雷达主入口。

    1. 采集多源增量新闻
    2. 共振检测
    3. 与当日预判对比，发现新兴主题
    4. 写入 track + 推送
    """
    today = date_str or get_today_str()
    now = datetime.datetime.now()
    scan_time = now.strftime('%H:%M')
    metrics = {
        'raw_count': 0,
        'recent_count': 0,
        'delta_count': 0,
        'resonance_count': 0,
        'alert_count': 0,
    }
    log(f"📡 盘中快讯雷达启动 | {scan_time}", module=MODULE)

    # === Step 1: 多源增量采集 ===
    try:
        from jaeger_news_multi_source import fetch_all_sources, filter_recent, enrich_news
    except ImportError as e:
        log_error(f"多源模块导入失败: {e}", module=MODULE)
        _persist_scan(today, scan_time, 'failed', 'import_error', metrics, [])
        return {}

    try:
        raw_news = fetch_all_sources(eastmoney_limit=20, sina_limit=20, wallstreet_limit=30)
    except Exception as e:
        log_error(f"多源新闻抓取失败: {e}", module=MODULE)
        _persist_scan(today, scan_time, 'failed', 'fetch_error', metrics, [])
        return {}

    normalized_raw = []
    for item in raw_news or []:
        news_item = _normalize_news_item(item)
        if news_item is not None:
            normalized_raw.append(news_item)
    metrics['raw_count'] = len(normalized_raw)

    try:
        recent_news = filter_recent(normalized_raw, hours=2)
    except Exception as e:
        log_error(f"近2小时过滤失败: {e}", module=MODULE)
        _persist_scan(today, scan_time, 'failed', 'recent_filter_error', metrics, [])
        return {}

    normalized_recent = []
    for item in recent_news or []:
        news_item = _normalize_news_item(item)
        if news_item is not None:
            normalized_recent.append(news_item)
    recent_news = normalized_recent
    metrics['recent_count'] = len(recent_news)
    log(f"  📰 采集: {metrics['raw_count']}条 → 2h内: {metrics['recent_count']}条", module=MODULE)

    if metrics['recent_count'] < 3:
        log(f"  ⚠️ 近2小时新闻不足3条，跳过", module=MODULE)
        _persist_scan(today, scan_time, 'skipped', 'recent_news_insufficient', metrics, [])
        return {}

    # === Step 2: 与早间隔夜新闻做增量对比 ===
    overnight_file = os.path.join(TRACK_PATH, f'overnight_news_{today}.json')
    overnight_titles = _load_title_prefixes(overnight_file, 'news')

    # 增量新闻 = 不在隔夜新闻中的
    delta_news = []
    
    try:
        from yoga_signal_deduplicator import should_forward
    except ImportError:
        should_forward = lambda x: x

    for n in recent_news:
        title = str(n.get('title') or '').strip()
        if not title:
            continue
        if title[:20] not in overnight_titles:
            sig = {
                "headline": title,
                "content": n.get('content', ''),
                "symbol": "intraday_radar",
                "category": "intraday_radar",
            }
            if should_forward(sig) is not None:
                delta_news.append(n)

    metrics['delta_count'] = len(delta_news)
    log(f"  🆕 增量新闻: {len(delta_news)}条（排除隔夜已有的）", module=MODULE)

    if metrics['delta_count'] < 2:
        log(f"  ℹ️ 增量不足2条，无新兴主题", module=MODULE)
        _persist_scan(today, scan_time, 'skipped', 'delta_news_insufficient', metrics, [])
        return {}

    # === Step 3: 对增量做共振检测 + 类别标注 ===
    try:
        enriched_delta, resonance_signals = enrich_news(delta_news)
    except Exception as e:
        log_error(f"共振检测失败: {e}", module=MODULE)
        _persist_scan(today, scan_time, 'failed', 'resonance_error', metrics, [])
        return {}
    if not isinstance(resonance_signals, list):
        resonance_signals = []
    metrics['resonance_count'] = len(resonance_signals)

    # === Step 4: 与当日预判对比，发现新兴主题 ===
    pred_file = os.path.join(TRACK_PATH, f'news_prediction_{today}.json')
    predicted_sectors = _load_predicted_sectors(pred_file)

    # 高价值共振信号（跨 ≥2 源 且 ≥3 次命中）
    alerts = []
    for sig in resonance_signals:
        if not sig.get('is_high_value'):
            continue
        if sig['source_count'] < 2 or sig['total_hits'] < 2:
            continue

        # 映射到板块
        sectors = _KEYWORD_SECTOR_MAP.get(sig['keyword'], [sig['keyword']])

        # 检查是否是「预判外」的新兴主题
        is_new = not any(s in predicted_sectors for s in sectors)

        resonance_score = sig['source_count'] * sig['total_hits']

        alerts.append({
            'keyword': sig['keyword'],
            'source_count': sig['source_count'],
            'total_hits': sig['total_hits'],
            'sources': sig['sources'],
            'sectors': sectors[:3],
            'is_new_theme': is_new,
            'resonance_score': resonance_score,
            'sample_titles': sig['sample_titles'][:3],
            'scan_time': scan_time,
        })

    # 按共振分排序
    alerts.sort(key=lambda x: x['resonance_score'], reverse=True)
    metrics['alert_count'] = len(alerts)

    # === Step 5: 保存 + 推送 ===
    alert_file, new_alerts = _persist_scan(today, scan_time, 'ok', 'completed', metrics, alerts)

    # 推送新发现的主题
    if new_alerts and not test_mode:
        new_theme_alerts = [a for a in new_alerts if a.get('is_new_theme')]
        if new_theme_alerts:
            push_lines = [f"📡 盘中快讯 | {scan_time} | {len(delta_news)}条增量新闻\n"]
            push_lines.append("🔥 预判外新兴主题:\n")
            for a in new_theme_alerts[:5]:
                push_lines.append(
                    f"  • {a['keyword']}（{a['source_count']}源/{a['total_hits']}次）"
                    f" → {', '.join(a['sectors'][:2])}\n"
                )
                for t in a['sample_titles'][:2]:
                    push_lines.append(f"    {t}\n")
            try:
                push_wechat("🔥 盘中新兴主题", ''.join(push_lines))
            except:
                pass

    # 日志输出
    if alerts:
        log(f"  🔥 共振主题: {len(alerts)}个", module=MODULE)
        for a in alerts[:5]:
            tag = "🆕" if a.get('is_new_theme') else "📌"
            log(f"    {tag} {a['keyword']}({a['source_count']}源/{a['total_hits']}次)"
                f" → {', '.join(a['sectors'][:2])}", module=MODULE)
    else:
        log(f"  ℹ️ 无显著共振主题", module=MODULE)

    log(f"  💾 保存: {alert_file}", module=MODULE)
    return {'alerts': alerts, 'delta_count': len(delta_news)}


# ═══════════════════════════════════════════════════════════════
# 盘后新闻快采 (线路2)
# ═══════════════════════════════════════════════════════════════
def run_post_market_news(date_str=None):
    """
    16:00 盘后新闻快采。
    只采集+共振检测，不做 AI 摘要/预判（节省成本）。
    输出供 19:05 FinBERT 和 19:10 叙事推演消费。
    """
    today = date_str or get_today_str()
    log(f"📰 盘后新闻快采启动 | {today}", module=MODULE)

    try:
        from jaeger_news_multi_source import fetch_all_sources, filter_recent, enrich_news
    except ImportError as e:
        log_error(f"多源模块导入失败: {e}", module=MODULE)
        return {}

    # 采集全量
    raw_news = fetch_all_sources(eastmoney_limit=50, sina_limit=50, wallstreet_limit=100)
    recent = filter_recent(raw_news, hours=6)  # 最近6小时（覆盖盘中）

    # 信号提纯
    enriched, resonance = enrich_news(recent)

    # 与隔夜新闻去重
    overnight_file = os.path.join(TRACK_PATH, f'overnight_news_{today}.json')
    overnight = safe_json_load(overnight_file, {})
    overnight_titles = set(n.get('title', '')[:20] for n in overnight.get('news', []))
    delta = [n for n in enriched if n.get('title', '')[:20] not in overnight_titles]

    log(f"  📰 采集: {len(raw_news)}条 → 6h内: {len(recent)}条 → 增量: {len(delta)}条", module=MODULE)

    if resonance:
        top3 = resonance[:3]
        desc = ' | '.join(f"{s['keyword']}({s['source_count']}源/{s['total_hits']}次)" for s in top3)
        log(f"  🔥 共振: {len(resonance)}个信号 → {desc}", module=MODULE)

    # 保存
    output = {
        'date': today,
        'collected_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'total': len(delta),
        'resonance_signals': [
            {'keyword': s['keyword'], 'sources': s['source_count'], 'hits': s['total_hits']}
            for s in resonance[:10]
        ] if resonance else [],
        'news': delta,
    }
    out_file = os.path.join(TRACK_PATH, f'post_market_news_{today}.json')
    safe_json_save(out_file, output)
    log(f"  💾 保存: {out_file}", module=MODULE)

    return output


# ═══════════════════════════════════════════════════════════════
# CLI 入口
# ═══════════════════════════════════════════════════════════════
if __name__ == '__main__':
    if '--test' in sys.argv:
        print("=" * 60)
        print("盘中快讯雷达测试")
        print("=" * 60)
        result = run_intraday_radar(test_mode=True)
        if result:
            print(f"\n增量新闻: {result.get('delta_count', 0)}条")
            print(f"共振主题: {len(result.get('alerts', []))}个")
            for a in result.get('alerts', [])[:5]:
                tag = "🆕新兴" if a.get('is_new_theme') else "📌已知"
                print(f"  [{tag}] {a['keyword']}({a['source_count']}源/{a['total_hits']}次)"
                      f" → {', '.join(a['sectors'][:2])}")
        else:
            print("无显著主题")

    elif '--post-market' in sys.argv:
        print("=" * 60)
        print("盘后新闻快采测试")
        print("=" * 60)
        run_post_market_news()

    else:
        # 默认：盘中快讯雷达
        run_intraday_radar()
