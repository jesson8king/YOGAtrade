#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🤖 yoga_copilot_push.py — YOGA V20 Copilot 主动推送引擎
============================================================
Phase 2 核心模块：将 Sentinel 异动、盘中摘要、收盘复盘
通过三概率预测格式化后主动推送。

功能:
  1. push_sentinel_event()   — 消费 Sentinel 异动事件，AI 生成三概率分析
  2. push_intraday_summary() — 盘中定时推送盯盘摘要
  3. push_evening_copilot()  — 收盘复盘 + 次日预览
  4. format_three_probability() — 三概率预测格式化引擎

数据流:
  Sentinel/State/Evening → copilot_events.jsonl / JSON files
    → 本模块读取 → Qwen-Max 三概率格式化 → 方糖推送

调度:
  10:32 / 11:32 / 13:32 / 14:32 → push_intraday_summary()
  20:20 → push_evening_copilot()

用法:
  python3 yoga_copilot_push.py --test summary   # 测试盯盘摘要
  python3 yoga_copilot_push.py --test evening    # 测试收盘复盘
  python3 yoga_copilot_push.py --test event      # 测试事件消费
============================================================
"""

import os
import sys
import json
import time
import datetime
import glob

BASE_PATH = os.environ.get('YOGA_BASE_PATH',
                           os.path.dirname(os.path.abspath(__file__)))
TRACK_PATH = os.path.join(BASE_PATH, 'track')
OUTPUT_PATH = os.path.join(BASE_PATH, 'output')
CHART_DIR = os.path.join(BASE_PATH, 'charts')
sys.path.insert(0, BASE_PATH)

MODULE = 'CopilotPush'
COPILOT_EVENTS_FILE = os.path.join(TRACK_PATH, 'copilot_events.jsonl')

# ── 依赖导入 ──────────────────────────────────────────────
try:
    from jaeger_core import (
        log, log_error, push_wechat, safe_json_load,
        call_ai_chain_fast, CFG,
    )
except ImportError:
    def log(msg, **kw): print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    def log_error(msg, **kw): log(f"❌ {msg}")
    def push_wechat(t, c, **kw): print(f"[PUSH] {t}\n{c}")
    def safe_json_load(f, d=None):
        try:
            with open(f, encoding='utf-8') as fh: return json.load(fh)
        except Exception: return d
    def call_ai_chain_fast(prompt, **kw): return "AI不可用"
    class CFG:
        WECHAT_SCT_KEY = ''


def _today():
    return datetime.datetime.now().strftime('%Y%m%d')


def _now_str():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _limit_push_text(text: str, report_path: str, max_chars: int = 1600) -> str:
    if len(text) <= max_chars:
        return f"{text}\n\n完整报告: {report_path}"
    head = text[: max_chars - 120].rstrip()
    return f"{head}\n\n...内容已收起\n完整报告: {report_path}"


# ══════════════════════════════════════════════════════════════
# 1. 三概率预测格式化引擎
# ══════════════════════════════════════════════════════════════

THREE_PROB_PROMPT = """你是"yoga"，A股短线操盘搭档，胜率90%的短线之神。
请基于以下实时数据，给出三种概率预测。

{context}

输出格式要求（严格遵守，不要加多余废话）：
📈 高概率(X%): [具体走势预判，含价位和时间窗口]
  依据: [2-3条核心数据支撑]
  行动: [明确操作建议]

⚖️ 中概率(X%): [具体走势预判]
  观察: [关键观察指标]
  行动: [操作建议]

⚠️ 低概率(X%): [风险场景]
  触发: [什么条件下发生]
  行动: [应对方案，含止损价位]

以上仅为分析参考，一切交易由您最终决定，我不会执行任何下单操作。"""


def format_three_probability(stock_data: dict, extra_context: str = '') -> str:
    """
    核心格式化引擎：将股票数据 + 上下文 → 三概率预测文本

    Args:
        stock_data: {"code": "300265", "name": "通裕重工", "price": 5.82, ...}
        extra_context: 补充的大盘/新闻/资金上下文

    Returns:
        三概率预测文本（已格式化）
    """
    # 构建数据上下文
    lines = []
    if stock_data:
        name = stock_data.get('name', '?')
        code = stock_data.get('code', '?')
        price = stock_data.get('price', 0)
        pct = stock_data.get('pct_change', 0)
        volume = stock_data.get('volume', 0)
        main_net = stock_data.get('main_net', 0)

        lines.append(f"📊 {name}({code})")
        lines.append(f"现价: {price:.2f} | 涨跌: {pct:+.2f}%")
        if volume:
            lines.append(f"成交量: {volume}")
        if main_net:
            mn_dir = '净流入' if main_net > 0 else '净流出'
            lines.append(f"主力: {mn_dir}{abs(main_net):.0f}万")

    if extra_context:
        lines.append(f"\n补充信息:\n{extra_context}")

    context = '\n'.join(lines)
    prompt = THREE_PROB_PROMPT.format(context=context)

    try:
        result = call_ai_chain_fast(prompt, module=MODULE)
        if result and len(result) > 50:
            # 记录预测（Phase 3 数据飞轮）
            _try_record_prediction(stock_data, result)
            return result
    except Exception as e:
        log_error(f"三概率格式化失败: {e}", module=MODULE)

    # 兜底：无AI时返回纯数据摘要
    return '\n'.join(lines) + '\n\n⚠️ AI推理暂时不可用，以上为原始数据'


def _try_record_prediction(stock_data: dict, prediction_text: str):
    """尝试记录预测到 predictions 目录（静默失败）"""
    try:
        from yoga_prediction_tracker import record_prediction
        record_prediction(stock_data, prediction_text)
    except Exception:
        pass  # 不影响主流程


# ══════════════════════════════════════════════════════════════
# 2. Sentinel 异动事件消费
# ══════════════════════════════════════════════════════════════

def _read_recent_events(max_age_min: int = 10, max_count: int = 5) -> list:
    """
    读取最近 N 分钟内的 Sentinel 事件

    Returns:
        list of event dicts, 按时间倒序
    """
    if not os.path.exists(COPILOT_EVENTS_FILE):
        return []

    events = []
    cutoff = time.time() - max_age_min * 60

    try:
        with open(COPILOT_EVENTS_FILE, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                    ts = evt.get('ts_epoch', 0)
                    if ts >= cutoff:
                        events.append(evt)
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []

    # 按时间倒序，取最近的
    events.sort(key=lambda x: x.get('ts_epoch', 0), reverse=True)
    return events[:max_count]


def push_sentinel_event(test_mode: bool = False):
    """
    消费 Sentinel 异动事件，生成 Copilot 风格推送

    只处理 RED/YELLOW 级别的高优先级事件
    """
    events = _read_recent_events(max_age_min=5, max_count=3)
    if not events:
        log("无新异动事件", module=MODULE)
        return

    high_priority = [e for e in events if e.get('level') in ('RED', 'YELLOW')]
    if not high_priority:
        return

    for evt in high_priority[:2]:  # 最多处理2个
        title = evt.get('title', '异动')
        body = evt.get('body', '')

        # 用 AI 增强分析
        prompt = f"""你是"yoga"，短线之神。以下是实时异动告警，请用三概率框架快速分析应对策略。

异动告警: {title}
详情: {body[:500]}

要求：简洁、果断，50字以内的快速判断 + 操作建议。不要长篇大论。"""

        try:
            analysis = call_ai_chain_fast(prompt, module=MODULE)
        except Exception:
            analysis = body[:200]

        push_title = f"🤖 yoga | {title[:25]}"
        push_body = f"{analysis}\n\n---\n以上仅为分析参考，一切交易由您最终决定。"

        if not test_mode:
            push_wechat(push_title, push_body, module=MODULE)
        else:
            print(f"\n{'='*50}")
            print(f"[TEST] {push_title}")
            print(push_body)
            print(f"{'='*50}")

    log(f"Copilot 异动推送: {len(high_priority)}条", module=MODULE)


# ══════════════════════════════════════════════════════════════
# 3. 盘中定时盯盘摘要
# ══════════════════════════════════════════════════════════════

def push_intraday_summary(test_mode: bool = False):
    """
    盘中盯盘摘要推送

    数据源:
      - track/yoga_state.json → 持仓、Top10
      - regime_today.json → 大盘环境
      - track/copilot_events.jsonl → 最近异动
    """
    log("📝 Copilot 盘中摘要生成中...", module=MODULE)

    # 1. 读取持仓状态
    positions = []
    pos_data = safe_json_load(os.path.join(TRACK_PATH, 'positions.json'), {})
    if pos_data:
        positions = pos_data.get('positions', [])

    # 2. 读取大盘环境
    regime = safe_json_load(os.path.join(TRACK_PATH, 'regime_today.json'), {})
    regime_type = regime.get('regime_type', '?') if regime else '?'
    regime_score = regime.get('regime_score', '?') if regime else '?'

    # 盘中 live 数据
    live = regime.get('intraday_live', {}) if regime else {}
    live_desc = live.get('live_desc', '') if live else ''

    # 3. 读取最近异动事件
    recent_events = _read_recent_events(max_age_min=60, max_count=5)

    # 4. 尝试获取持仓实时行情
    pos_snapshots = []
    if positions:
        try:
            from jaeger_core import fetch_snapshots, fetch_fund_flow_batch
            codes = [p['ts_code'][:6] for p in positions]
            snaps = fetch_snapshots(codes)
            flows = fetch_fund_flow_batch(codes) or {}

            for snap in snaps:
                raw_c = snap.get('code', '')
                c = raw_c[2:] if raw_c.startswith(('sh', 'sz')) else raw_c
                price = float(snap.get('price', 0) or 0)
                pre = float(snap.get('pre_close', 0) or 0)
                pct = (price - pre) / pre * 100 if pre > 0 else 0

                # 匹配持仓信息
                pos_info = next((p for p in positions if p['ts_code'][:6] == c), {})
                buy_price = float(pos_info.get('buy_price', 0) or 0)
                pos_pnl = (price - buy_price) / buy_price * 100 if buy_price > 0 else 0

                ff = flows.get(c, {}) or {}
                main_net = float(ff.get('main_net', 0) or 0)

                pos_snapshots.append({
                    'code': c,
                    'name': snap.get('name', pos_info.get('name', c)),
                    'price': price,
                    'pct_change': pct,
                    'pos_pnl': pos_pnl,
                    'main_net': main_net,
                    'buy_price': buy_price,
                    'stop_loss': float(pos_info.get('stop_loss', 0) or 0),
                    'target': float(pos_info.get('target', 0) or 0),
                })
        except Exception as e:
            log_error(f"获取持仓行情失败: {e}", module=MODULE)

    # 5. 构建 AI prompt
    now_str = datetime.datetime.now().strftime('%H:%M')
    context_lines = [
        f"⏰ 时间: {now_str}",
        f"🌡 大盘: {regime_type}({regime_score}分) {live_desc}",
    ]

    if pos_snapshots:
        context_lines.append(f"\n📌 持仓({len(pos_snapshots)}只):")
        for ps in pos_snapshots:
            mn_str = f"主力{'+'if ps['main_net']>0 else ''}{ps['main_net']:.0f}万" if ps['main_net'] else ''
            context_lines.append(
                f"  {ps['name']}({ps['code']}) "
                f"现价{ps['price']:.2f}({ps['pct_change']:+.1f}%) "
                f"持仓盈亏{ps['pos_pnl']:+.1f}% "
                f"止损{ps['stop_loss']:.2f} 目标{ps['target']:.2f} "
                f"{mn_str}"
            )
    else:
        context_lines.append("\n📌 当前空仓")

    if recent_events:
        context_lines.append(f"\n⚡ 最近异动({len(recent_events)}条):")
        for evt in recent_events[:3]:
            context_lines.append(f"  [{evt.get('level','')}] {evt.get('title','')}")

    context = '\n'.join(context_lines)

    prompt = f"""你是"yoga"，A股短线之神。请生成一条简洁的盘中盯盘摘要。

{context}

输出要求：
1. 用 emoji + 简洁中文，不超过 200 字
2. 对每只持仓给出一句话操作建议（持有/加仓/减仓/止损）
3. 如果空仓，给出大盘观点和关注方向
4. 末尾加：以上仅为分析参考，一切交易由您最终决定。"""

    try:
        summary = call_ai_chain_fast(prompt, module=MODULE)
    except Exception as e:
        log_error(f"AI摘要生成失败: {e}", module=MODULE)
        summary = context + '\n\n⚠️ AI推理暂不可用'

    push_title = f"🤖 yoga盯盘 | {now_str} | {regime_type}({regime_score})"

    if not test_mode:
        push_wechat(push_title, summary, module=MODULE)
        log(f"📱 盘中摘要已推送 ({now_str})", module=MODULE)
    else:
        print(f"\n{'='*60}")
        print(f"[TEST] {push_title}")
        print(summary)
        print(f"{'='*60}")


# ══════════════════════════════════════════════════════════════
# 4. 收盘复盘 + 次日预览
# ══════════════════════════════════════════════════════════════

def push_evening_copilot(test_mode: bool = False):
    """
    收盘复盘推送：整合晚间战报 + 隔夜预判 → Copilot 风格输出

    数据源:
      - output/evening_report_YYYYMMDD.txt → 晚间战报
      - track/overnight_prediction_YYYYMMDD.json → 次日预判
      - track/yoga_state.json → 当前状态
      - track/predictions/ → 今日预测准确率
    """
    log("📋 Copilot 收盘复盘生成中...", module=MODULE)

    ds = _today()

    # 1. 读取晚间战报
    evening_file = os.path.join(OUTPUT_PATH, f'evening_report_{ds}.txt')
    evening_text = ''
    if os.path.exists(evening_file):
        try:
            with open(evening_file, encoding='utf-8') as f:
                evening_text = f.read()
        except Exception:
            pass

    if not evening_text:
        # 尝试即时生成
        try:
            from yoga_evening_report import generate_evening_report
            evening_text = generate_evening_report(ds)
        except Exception as e:
            log_error(f"晚间战报获取失败: {e}", module=MODULE)
            evening_text = '晚间战报数据暂不可用'

    # 2. 读取次日预判
    pred_file = os.path.join(TRACK_PATH, f'overnight_prediction_{ds}.json')
    prediction = safe_json_load(pred_file, {})
    pred_text = ''
    if prediction:
        bulls = prediction.get('bullish_sectors', [])
        bears = prediction.get('bearish_sectors', [])
        bias = prediction.get('overall_bias', 0)

        pred_lines = ['🔮 次日预判:']
        if bulls:
            sectors = ', '.join(b['sector'] for b in bulls[:3])
            pred_lines.append(f"  🟢 利好: {sectors}")
        if bears:
            sectors = ', '.join(b['sector'] for b in bears[:3])
            pred_lines.append(f"  🔴 承压: {sectors}")
        pred_lines.append(f"  总体偏向: {'偏多' if bias > 10 else '偏空' if bias < -10 else '中性'}({bias:+.0f})")
        pred_text = '\n'.join(pred_lines)

    # 3. 读取今日预测准确率
    accuracy_text = ''
    try:
        from yoga_prediction_tracker import get_prediction_stats
        stats = get_prediction_stats(days=7)
        if stats and stats.get('total', 0) > 0:
            accuracy_text = f"\n📊 近7日预测: {stats['accuracy']:.0f}%准确率 ({stats['correct']}/{stats['total']})"
    except Exception:
        pass

    # 4. AI 综合分析
    combined = f"""今日战报:
{evening_text}

{pred_text}
{accuracy_text}"""

    prompt = f"""你是"yoga"，A股短线之神。请基于以下今日战报和次日预判，生成一条收盘复盘推送。

{combined}

输出要求：
1. 用 emoji + 简洁中文，不超过 300 字
2. 先总结今日表现（1-2句话）
3. 对持仓给出次日操作预案
4. 给出明日关注方向（基于预判数据）
5. 末尾加：以上仅为分析参考，一切交易由您最终决定。"""

    try:
        review = call_ai_chain_fast(prompt, module=MODULE)
    except Exception as e:
        log_error(f"AI复盘生成失败: {e}", module=MODULE)
        review = combined

    # 5. K线视觉读盘（V20 Phase3 — Gemini Vision）
    vision_text = ''
    today_charts = glob.glob(os.path.join(CHART_DIR, f'kline_*_{datetime.datetime.now().strftime("%Y-%m-%d")}.png'))
    if today_charts:
        try:
            from yoga_vision_analyst import get_visual_summary
            vision_text = get_visual_summary()
            if vision_text:
                log(f"👁️ 视觉读盘完成: {len(today_charts)} 张K线图", module=MODULE)
        except Exception as e:
            log_error(f"视觉读盘失败: {e}", module=MODULE)

        if not vision_text:
            vision_text = f'\n\n📊 今日K线图已生成 {len(today_charts)} 张（视觉分析暂不可用）'

    push_title = f"🤖 yoga收盘复盘 | {ds}"
    full_body = review + vision_text
    os.makedirs(OUTPUT_PATH, exist_ok=True)
    report_path = os.path.join(OUTPUT_PATH, f'copilot_evening_push_{ds}.md')
    try:
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(full_body)
            f.write('\n')
    except Exception as e:
        log_error(f"收盘复盘完整报告写入失败: {e}", module=MODULE)
        report_path = os.path.join(OUTPUT_PATH, f'evening_report_{ds}.txt')
    push_body = _limit_push_text(full_body, report_path)

    if not test_mode:
        push_wechat(push_title, push_body, module=MODULE, short=f"收盘复盘 {ds}: {review[:60]}")
        log(f"📱 收盘复盘已推送", module=MODULE)
    else:
        print(f"\n{'='*60}")
        print(f"[TEST] {push_title}")
        print(push_body)
        print(f"{'='*60}")


# ══════════════════════════════════════════════════════════════
# 事件日志写入工具（供 jaeger_sentinel 调用）
# ══════════════════════════════════════════════════════════════

def append_copilot_event(title: str, body: str, level: str = 'GREEN'):
    """
    将 Sentinel 事件追加到 copilot_events.jsonl

    由 jaeger_sentinel.py 的 push_wechat() 旁路调用。
    """
    evt = {
        'ts': _now_str(),
        'ts_epoch': time.time(),
        'title': title[:100],
        'body': body[:500],
        'level': level,
    }
    try:
        os.makedirs(os.path.dirname(COPILOT_EVENTS_FILE), exist_ok=True)
        with open(COPILOT_EVENTS_FILE, 'a', encoding='utf-8') as f:
            f.write(json.dumps(evt, ensure_ascii=False) + '\n')
    except Exception:
        pass  # 静默失败，不影响 Sentinel 主流程


def cleanup_old_events(max_age_hours: int = 24):
    """清理超过 N 小时的旧事件"""
    if not os.path.exists(COPILOT_EVENTS_FILE):
        return

    cutoff = time.time() - max_age_hours * 3600
    kept = []
    try:
        with open(COPILOT_EVENTS_FILE, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                    if evt.get('ts_epoch', 0) >= cutoff:
                        kept.append(line)
                except json.JSONDecodeError:
                    continue

        with open(COPILOT_EVENTS_FILE, 'w', encoding='utf-8') as f:
            f.write('\n'.join(kept) + '\n' if kept else '')
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════
# 调度器入口（由 yoga_engine_intel.py 调用）
# ══════════════════════════════════════════════════════════════

def run_intraday_summary():
    """scheduler 入口：盯盘摘要"""
    cleanup_old_events(max_age_hours=24)
    push_intraday_summary(test_mode=False)

def run_evening_review():
    """scheduler 入口：收盘复盘"""
    cleanup_old_events(max_age_hours=24)
    push_evening_copilot(test_mode=False)


# ══════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("用法:")
        print("  python3 yoga_copilot_push.py summary          # 推送盯盘摘要")
        print("  python3 yoga_copilot_push.py evening          # 推送收盘复盘")
        print("  python3 yoga_copilot_push.py event            # 消费异动事件")
        print("  python3 yoga_copilot_push.py cleanup          # 清理旧事件")
        print("  python3 yoga_copilot_push.py --test summary   # 测试模式")
        print("  python3 yoga_copilot_push.py --test evening   # 测试模式")
        sys.exit(0)

    test_mode = '--test' in sys.argv
    cmd = [a for a in sys.argv[1:] if not a.startswith('--')]
    cmd = cmd[0] if cmd else ''

    if cmd == 'summary':
        push_intraday_summary(test_mode=test_mode)
    elif cmd == 'evening':
        push_evening_copilot(test_mode=test_mode)
    elif cmd == 'event':
        push_sentinel_event(test_mode=test_mode)
    elif cmd == 'cleanup':
        cleanup_old_events()
        print("✅ 旧事件已清理")
    else:
        print(f"未知命令: {cmd}")
